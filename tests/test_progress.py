import base64
import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from nexkit import host, item_state, progress
from nexkit.github import GitHub, GitHubError
from nexkit.maintain import (
    CALLS,
    WAIT_INPUTS,
    calls_reset,
    check_paused,
    enabled,
    longest_reach,
    maintain,
    resume_due,
    resume_one,
    resume_paused,
    resume_with_waits,
    wait_for_paused,
    waited_for,
)
from nexkit.report import report
from nexkit.route import route
from nexkit.state import (
    ACTIONS_BOT,
    ANSWERS_PREFIX,
    PLAN_DATA_PREFIX,
    PLAN_MARKER,
    RUN_PREFIX,
    STATE_PATTERN,
    STATE_PREFIX,
    TEXT_LIMIT,
    _encode,
    answers_record,
    answers_text,
    approved_head,
    bot_record,
    changed_by,
    empty_state,
    find_run,
    latest_plan,
    plan_data,
    read_state,
    render_run,
    render_state,
    run_action,
    run_body,
    run_comments,
    run_kinds,
    run_marker,
)
from nexkit.usage import PAUSE_WINDOW
from tests import support
from tests.support import (
    BOT_LOGIN,
    FIX_OUTPUT,
    IMPLEMENT_OUTPUT,
    FakeGitHub,
    make_config,
    play_resume,
)
from tests.test_host import engine_run

HEAD = "c" * 40
NEW_HEAD = "e" * 40
RUN = "https://github.com/acme/app/actions/runs/77"


def decision(action, **kw):
    on_pull = action in ("fix", "review")
    base = {
        "action": action,
        "issue": 5,
        "pr": 6 if on_pull else None,
        "target": 6 if on_pull else 5,
        "branch": "nexkit/issue-5",
        "base": "main",
        "head": HEAD if on_pull else None,
        "note": "",
        "auto": False,
        "comment_id": 9,
    }
    return {**base, **kw}


def review_result(verdict="approve"):
    return {
        "status": "done",
        "tokens": {"input": 48_000, "cached": 40_000, "output": 2_100},
        "output": {"verdict": verdict, "summary": "Ok.", "criteria": [], "findings": []},
    }


class ProgressTests(unittest.TestCase):
    """A command shows its run from the start and its outcome where it was given."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.tmp = tempfile.TemporaryDirectory()
        self.artifacts = Path(self.tmp.name)
        env = {"GITHUB_REPOSITORY": "acme/app", "GITHUB_RUN_ID": "77"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, artifact, name, data):
        path = self.artifacts / artifact / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def finish(self, d, publish=None):
        if publish and publish.get("pr") and publish.get("head"):
            # The publish job left the pull request at its commit, which `report` reads.
            self.gh.pulls[publish["pr"]]["head"]["sha"] = publish["head"]
        needs = {"publish": {"outputs": {"result": json.dumps(publish)}}} if publish else {}
        return report(
            self.gh,
            d,
            make_config(),
            needs,
            self.artifacts,
            workflow_ref="acme/app/.github/workflows/nexkit.yml@refs/heads/main",
            default_branch="main",
        )

    def candidate(self, verdict="approve", output=None):
        tokens = {"input": 52_000, "cached": 30_000, "output": 900}
        agent = {"status": "done", "summary": "Done.", "tokens": tokens}
        if output:
            # The result that the publish job stores in the item's state before the checks.
            agent["output"] = output
        self.write("nexkit-agent", "result.json", agent)
        checks = [{"name": "test", "run": "t", "exit_code": 0, "passed": True, "output": ""}]
        self.write("nexkit-checks", "checks.json", checks)
        self.write("nexkit-review", "result.json", review_result(verdict))

    def bot_comments(self, number):
        return [c for c in self.gh.comments(number) if c["user"]["type"] == "Bot"]

    def run_as(self, run_id):
        return mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run_id)})

    def stored_state(self, **fields):
        self.gh.comment(6, render_state({**empty_state(5), **fields}))
        return read_state(self.gh.comments(6))

    def store_round(self, action, head=HEAD, auto=False, **rounds):
        """The state of the round of `action` on its way, as its run stores it before it reports:
        a plan's `planning` (`support.plan_running`), or the state of the round's stage with its
        agent run pending, on the pull request's `head`. The counts in `rounds` replace the ones the
        round starts with, and `auto` marks an automatic round under way (`toCount`). Nothing is
        stored when the item has a state already. `RoundCase.store_round` in tests/test_host.py
        stores the same states."""
        if item_state.read(self.gh, 5)[1] is not None:
            return
        cfg = make_config()
        if action == "plan":
            support.plan_running(self.gh, cfg, 5)
            return
        state, stage = {"implement": ("working", "implement"), "fix": ("fixing", "fix")}[action]
        doc = host.created_state(self.gh, cfg, 5)
        counts = {**doc["rounds"], "started": 1, **rounds}
        if auto:
            counts["toCount"] = True
        doc = {
            **doc,
            "state": state,
            "change": {"id": "6", "version": head},
            "rounds": counts,
            "waits": [],
            "pending": [engine_run(stage, head)],
        }
        assert item_state.write(self.gh, 5, doc, (None, None))

    def store_go(self):
        """The state after a writer's `/nexkit go` on the stored plan, which starts the implement
        run: the engine's answer to the requested go, stored as `support.store_steps` stores it."""
        plan = (item_state.read(self.gh, 5)[1].get("plan") or {}).get("text", {}).get("ref")
        by = {"id": "alice", "role": "writer"}
        request = host._event("requested", 5, None, "go-5-1", what="go", by=by, note="", plan=plan)
        support.store_steps(self.gh, make_config(), 5, [request])

    def test_a_state_write_keeps_what_another_write_stored_since_it_read(self):
        comment_id, state = self.stored_state(last_review={"head": HEAD})
        read = json.loads(json.dumps(state))
        state["feedback"] = {"head": HEAD, "required": []}
        real = self.gh.issue_comment
        moved = []

        def newer(number):
            if not moved:
                moved.append(number)
                stored = read_state(self.gh.comments(6))[1]
                stored.update(ci_wait={"bug": 3})
                self.gh.update_comment(number, render_state(stored))
            return real(number)

        with mock.patch.object(self.gh, "issue_comment", side_effect=newer):
            saved_id, written = progress.save_state(self.gh, 6, comment_id, state, read)
        stored = read_state(self.gh.comments(6))[1]
        self.assertEqual(saved_id, comment_id)
        self.assertEqual(written, stored)
        self.assertEqual(stored["last_review"], {"head": HEAD})
        self.assertEqual(stored["ci_wait"], {"bug": 3})
        self.assertEqual(stored["feedback"], {"head": HEAD, "required": []})

    def test_a_state_that_moves_before_every_try_is_not_overwritten(self):
        comment_id, state = self.stored_state()
        read = json.loads(json.dumps(state))
        state["ci_wait"] = {"bug": 1}
        real = self.gh.issue_comment
        calls = []

        def newer(number):
            calls.append(number)
            stored = read_state(self.gh.comments(6))[1]
            stored["ci_wait"] = {"bug": len(calls) * 10}
            self.gh.update_comment(number, render_state(stored))
            return real(number)

        with mock.patch.object(self.gh, "issue_comment", side_effect=newer):
            with self.assertRaises(progress.StateMoved) as raised:
                progress.save_state(self.gh, 6, comment_id, state, read)
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(len(calls), item_state.TRIES)
        self.assertEqual(read_state(self.gh.comments(6))[1]["ci_wait"], {"bug": len(calls) * 10})

    def test_issue_command_gets_its_own_comment(self):
        d = decision("plan")
        progress.start(self.gh, d)
        self.assertEqual(self.gh.reactions, [(9, "eyes")])
        comments = self.bot_comments(5)
        self.assertEqual(len(comments), 1)
        self.assertIn("### NexKit `/nexkit plan`", comments[0]["body"])
        self.assertIn(f"⏳ [running]({RUN})", comments[0]["body"])

        self.store_round("plan")
        self.write("nexkit-agent", "result.json", {"status": "done"})
        outcome = self.finish(d, {"published": True, "comment": "https://x/plan"})
        self.assertEqual(outcome["outcome"], "planned")
        comments = self.gh.run_comments(5)
        self.assertEqual(len(comments), 1)
        self.assertIn(f"✅ [run log]({RUN})\n\n[Plan](https://x/plan) posted.", comments[0]["body"])
        self.assertEqual(
            comments[0]["run"],
            {"url": RUN, "command": "plan", "status": "success", "outcome": "planned"},
        )
        self.assertEqual(self.gh.reactions, [(9, "eyes"), (9, "rocket")])

    def test_failed_issue_command(self):
        d = decision("implement")
        progress.start(self.gh, d)
        self.write(
            "nexkit-agent", "result.json", {"status": "error", "error": "Setup failed:\nlog"}
        )
        self.assertEqual(self.finish(d)["outcome"], "agent_error")
        comments = self.bot_comments(5)
        self.assertEqual(len(comments), 1)
        self.assertIn("### NexKit `/nexkit go`\n\n❌ [run log]", comments[0]["body"])
        self.assertIn(
            "NexKit stopped during implement:\n\n```\nSetup failed:\nlog\n```", comments[0]["body"]
        )
        self.assertEqual(self.gh.reactions[-1], (9, "confused"))

    def test_each_issue_run_has_its_own_comment(self):
        old_status = "### NexKit\n\n- ✅ run log `/nexkit plan`\n\n<!-- nexkit:status e30= -->"
        self.gh.comment(5, old_status)  # v1.1.0
        first = decision("plan")
        with self.run_as(77):
            progress.start(self.gh, first)
            self.store_round("plan")
            self.write("nexkit-agent", "result.json", {"status": "done"})
            self.finish(first, {"published": True, "comment": "https://x/plan"})
        first_body = self.gh.run_comments(5)[0]["body"]
        self.gh.human_comment(5, "/nexkit go")
        second = decision("implement", comment_id=None)  # started by a dispatch
        with self.run_as(78):
            progress.start(self.gh, second)
            self.assertEqual(self.gh.run_comments(5)[0]["body"], first_body)
            self.assertIn("⏳", self.gh.comments(5)[-1]["body"])  # right after the command
            self.store_go()
            self.candidate(output=IMPLEMENT_OUTPUT)
            outcome = self.finish(second, {"published": True, "pr": 6, "head": HEAD})
        self.assertEqual(outcome["outcome"], "ready")
        comments = self.gh.run_comments(5)
        self.assertEqual(
            [(c["run"]["command"], c["run"]["status"]) for c in comments],
            [("plan", "success"), ("go", "success")],
        )
        self.assertEqual(comments[0]["body"], first_body)
        self.assertIn("Pull request #6: ✅ Checks passed", comments[1]["body"])
        self.assertEqual(self.gh.comments(5)[0]["body"], old_status)

    def test_report_posts_a_new_comment_when_the_run_comment_is_gone(self):
        d = decision("plan")
        progress.start(self.gh, d)
        self.gh.issue_comments[5].clear()
        self.write("nexkit-agent", "result.json", {"status": "done"})
        self.finish(d, {"published": True, "comment": "https://x/plan"})
        comments = self.gh.run_comments(5)
        self.assertEqual([c["run"]["status"] for c in comments], ["success"])

    def test_a_rerun_keeps_its_comment(self):
        progress.start(self.gh, decision("plan"))
        progress.start(self.gh, decision("plan"))
        self.assertEqual(len(self.gh.run_comments(5)), 1)

    def test_a_rerun_on_another_commit_drops_the_checks_that_passed_before(self):
        progress.start(self.gh, decision("fix"))
        [comment] = self.gh.run_comments(6)
        passed = {"test": "0123456789abcdef"}
        self.gh.update_comment(comment["id"], render_run({**comment["run"], "passed": passed}))
        # The same round run again on its commit keeps them; on another commit it does not.
        progress.start(self.gh, decision("fix"))
        self.assertEqual(self.gh.run_comments(6)[0]["run"]["passed"], passed)
        progress.start(self.gh, decision("fix", head=NEW_HEAD))
        self.assertNotIn("passed", self.gh.run_comments(6)[0]["run"])

    def test_pull_request_round_is_shown_while_running(self):
        d = decision("fix")
        progress.start(self.gh, d)
        self.store_round("fix")
        self.assertEqual(self.gh.reactions, [(9, "eyes")])
        self.assertEqual(
            {(s["sha"], s["context"], s["state"], s["target_url"]) for s in self.gh.statuses},
            {(HEAD, "nexkit/checks", "pending", RUN), (HEAD, "nexkit/review", "pending", RUN)},
        )
        [running] = self.gh.run_comments(6)
        self.assertIn("### NexKit round 1: fix\n\n⏳ [running]", running["body"])
        self.assertIn("| ccccccc | N/A | N/A | N/A |", running["body"])

        self.candidate(output=FIX_OUTPUT)
        outcome = self.finish(d, {"published": True, "pr": 6, "head": NEW_HEAD})
        self.assertEqual(outcome["outcome"], "ready")
        [done] = self.gh.run_comments(6)  # the running comment was completed
        self.assertEqual(done["id"], running["id"])
        self.assertEqual(done["run"]["status"], "success")
        self.assertIn(f"✅ [run log]({RUN})", done["body"])
        self.assertIn("| eeeeeee | passed | approve | 100k in (70k cached), 3k out |", done["body"])
        self.assertIn("ready for a human decision", done["body"])
        self.assertEqual(len(self.gh.comments_matching(6, "ready for a human decision")), 1)
        latest = {(s["sha"], s["context"]): s["state"] for s in self.gh.statuses}
        self.assertEqual(latest[(NEW_HEAD, "nexkit/review")], "success")
        self.assertNotEqual(latest[(HEAD, "nexkit/checks")], "pending")
        self.assertEqual(self.gh.reactions[-1], (9, "rocket"))
        self.assertFalse(self.gh.run_comments(5))

    def test_each_round_has_its_own_comment(self):
        self.candidate()
        with self.run_as(77):
            self.finish(decision("implement"), {"published": True, "pr": 6, "head": HEAD})
        [first] = self.gh.run_comments(6)
        self.gh.human_comment(6, "/nexkit review")
        with self.run_as(78):
            progress.start(self.gh, decision("review"))
            self.assertIn("round 2: review\n\n⏳", self.gh.comments(6)[-1]["body"])
            self.finish(decision("review"))
        comments = self.gh.run_comments(6)
        self.assertEqual([c["run"]["round"] for c in comments], [1, 2])
        self.assertEqual(comments[0]["body"], first["body"])
        self.assertEqual(comments[1]["run"]["status"], "success")
        self.assertEqual(len(self.gh.comments_matching(6, "nexkit:state")), 1)

    def test_round_without_its_comment_is_posted_at_the_end(self):
        d = decision("fix")
        progress.start(self.gh, d)
        self.gh.issue_comments[6].clear()
        self.candidate()
        self.finish(d, {"published": True, "pr": 6, "head": NEW_HEAD})
        [done] = self.gh.run_comments(6)
        self.assertEqual((done["run"]["round"], done["run"]["status"]), (1, "success"))

    def test_failed_round_restores_the_previous_statuses(self):
        state = empty_state(5)
        failing = [{"name": "test", "run": "t", "exit_code": 1, "passed": False, "output": "E"}]
        state["feedback"] = {"head": HEAD, "checks": failing, "review": None}
        self.gh.comment(6, render_state(state))
        d = decision("fix", comment_id=None, auto=True)
        progress.start(self.gh, d)
        self.write("nexkit-agent", "result.json", {"status": "blocked", "error": "Unclear"})
        self.assertEqual(self.finish(d)["outcome"], "agent_blocked")
        latest = {s["context"]: s["state"] for s in self.gh.statuses if s["sha"] == HEAD}
        self.assertEqual(latest, {"nexkit/checks": "failure", "nexkit/review": "error"})
        [stopped] = self.gh.run_comments(6)
        self.assertEqual(
            (stopped["run"]["trigger"], stopped["run"]["status"]), ("fix (auto)", "failure")
        )
        self.assertEqual((stopped["run"]["action"], stopped["run"]["kinds"]), ("fix", ["auto"]))
        self.assertIn("Unclear", stopped["body"])
        self.assertEqual(len(self.gh.comments(6)), 2)  # state and round, no extra comment
        self.assertEqual(self.gh.reactions, [])  # dispatched rounds have no comment
        self.assertFalse(self.gh.dispatches)

    def test_a_review_stored_before_criteria_had_a_status_keeps_its_verdict(self):
        # A review from before 4.5.0 approved with a boolean `met: false`. Restoring its
        # statuses keeps that verdict: a stored review is never judged again.
        state = empty_state(5)
        passed = [{"name": "test", "run": "t", "exit_code": 0, "passed": True, "output": ""}]
        criterion = {"criterion": "five runs", "met": False, "test": "", "evidence": "None."}
        review = {"verdict": "approve", "summary": "OK", "criteria": [criterion], "findings": []}
        state["feedback"] = {"head": HEAD, "checks": passed, "review": review}
        self.gh.comment(6, render_state(state))
        d = decision("fix", comment_id=None, auto=True)
        progress.start(self.gh, d)
        self.write("nexkit-agent", "result.json", {"status": "blocked", "error": "Unclear"})
        self.assertEqual(self.finish(d)["outcome"], "agent_blocked")
        latest = {
            s["context"]: (s["state"], s["description"])
            for s in self.gh.statuses
            if s["sha"] == HEAD
        }
        self.assertEqual(
            latest,
            {
                "nexkit/checks": ("success", "Checks passed"),
                "nexkit/review": ("success", "AI review approved"),
            },
        )

    def test_a_state_comment_that_holds_auto_fixes_is_read_without_it(self):
        old = {"version": 2, "issue": 5, "auto_fixes": 5, "feedback": None}
        encoded = base64.b64encode(json.dumps(old).encode()).decode()
        self.gh.comment(6, f"### NexKit\n\n<!-- nexkit:state {encoded} -->")
        comment_id, state = read_state(self.gh.comments(6))
        self.assertEqual(state, {"version": 2, "issue": 5, "feedback": None})
        # Nothing writes it back, and the text it renders names no count.
        read = json.loads(json.dumps(state))
        state["ci_wait"] = {"bug": 3}
        progress.save_state(self.gh, 6, comment_id, state, read)
        [stored] = [c for c in self.gh.comments(6) if "nexkit:state" in c["body"]]
        record = STATE_PATTERN.search(stored["body"]).group(1)
        self.assertNotIn("auto_fixes", json.loads(base64.b64decode(record)))
        self.assertNotIn("Automatic fix rounds used", render_state(state))

    def test_pull_request_from_v1_1_keeps_working(self):
        failing = [{"name": "test", "run": "t", "exit_code": 1, "passed": False, "output": "E"}]
        old = {
            "version": 1,
            "issue": 5,
            "auto_fixes": 1,
            "rounds": [
                {"round": 1, "trigger": "implement", "status": "success", "head": "a" * 40},
                {"round": 2, "trigger": "fix (auto)", "status": "success", "head": HEAD},
            ],
            "feedback": {"head": HEAD, "checks": failing, "review": None},
        }
        encoded = base64.b64encode(json.dumps(old).encode()).decode()
        old_body = f"### NexKit\n\n| Round |\n\n<!-- nexkit:state {encoded} -->"
        self.gh.comment(6, old_body)
        d = decision("fix", comment_id=None, auto=True)
        progress.start(self.gh, d)
        # The round on its way is the third, and it is counted when it ends.
        self.store_round("fix", auto=True, started=3, counted=0)
        self.assertIn("### NexKit round 3: fix (auto)", self.gh.comments(6)[-1]["body"])
        self.candidate("request_changes", output=FIX_OUTPUT)
        self.assertEqual(
            self.finish(d, {"published": True, "pr": 6, "head": NEW_HEAD})["outcome"], "auto_fix"
        )
        self.assertEqual(self.gh.comments(6)[0]["body"], old_body)
        _, state = read_state(self.gh.comments(6))
        self.assertNotIn("rounds", state)
        # The old state comment's `auto_fixes` is read as no field, and the engine's count is the
        # rounds counted.
        self.assertEqual(state["version"], 2)
        self.assertNotIn("auto_fixes", state)
        rounds = item_state.read(self.gh, 5)[1]["rounds"]
        self.assertEqual((rounds["counted"], rounds.get("toCount")), (1, True))
        self.assertEqual(state["feedback"]["head"], NEW_HEAD)
        self.assertEqual(state["fixes"][0]["round"], 3)

    def test_a_state_record_in_a_rounds_agent_text_is_not_the_pull_requests_state(self):
        genuine = {"version": 2, "issue": 5, "ci_wait": {"bug": 2}, "feedback": None}
        state = self.gh.comment(6, render_state(genuine))
        # A fix round's cause, written by its agent, holds text shaped like a state record.
        planted = {**genuine, "ci_wait": {"bug": 0}, "last_review": {"head": "f" * 40}}
        planted["last_review"]["verdict"] = "approve"
        encoded = base64.b64encode(json.dumps(planted).encode()).decode()
        cause = f"Cause the fix agent found:\n\nA flaky test.\n{STATE_PREFIX}{encoded} -->"
        self.gh.round_comment(6, 3, HEAD, "passed", text=cause)
        self.assertEqual(read_state(self.gh.comments(6)), (state["id"], genuine))
        self.assertIsNone(approved_head(self.gh.comments(6)))
        # The record that ends the state comment counts as before.
        approved = {**genuine, "last_review": {"head": NEW_HEAD, "verdict": "approve"}}
        self.gh.update_comment(state["id"], render_state(approved))
        self.assertEqual(approved_head(self.gh.comments(6)), NEW_HEAD)

    def test_progress_failures_do_not_stop_the_run(self):
        self.gh.set_status = mock.Mock(side_effect=GitHubError(403, "forbidden"))
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            progress.start(self.gh, decision("review"))
        self.assertIn("forbidden", stderr.getvalue())

    def test_the_fake_refuses_a_run_marker_with_a_field_outside_run_fields(self):
        known = {"url": "u", "command": "plan", "status": "running"}
        self.gh.comment(5, render_run(known, "text"))
        posted = self.gh.comment(5, render_run(known, "text"))
        self.gh.update_comment(posted["id"], render_run({**known, "outcome": "x"}, ""))
        unknown = render_run({**known, "invented": 1}, "text")
        with self.assertRaisesRegex(AssertionError, "invented"):
            self.gh.comment(5, unknown)
        with self.assertRaisesRegex(AssertionError, "invented"):
            self.gh.update_comment(posted["id"], unknown)


class LongRunReportTests(unittest.TestCase):
    """A run report too long for one comment continues in more comments of the App."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        env = {"GITHUB_REPOSITORY": "acme/app", "GITHUB_RUN_ID": "77"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.run = {"url": RUN, "command": "plan", "status": "success"}

    def long_text(self, lines=1_800, end=""):
        """About 150,000 characters of lines, with a collapsed block and a code fence in them."""
        found = [f"Line {number}: " + "word " * 15 for number in range(lines)]
        found[300:300] = ["<details><summary>Notes</summary>", ""]
        found[900:900] = ["</details>", "```", "code"]
        found[1_400:1_400] = ["```"]
        return "\n".join(found) + end

    def show(self, text):
        progress.show_command(self.gh, decision("plan"), "success", text)

    def first(self):
        return next(comment for comment, _ in run_comments(self.gh.comments(5)))

    def test_a_long_report_continues_in_more_comments_and_is_read_whole(self):
        text = self.long_text()
        self.assertGreater(len(text), 150_000)
        self.show(text)
        comments = self.gh.comments(5)
        self.assertGreaterEqual(len(comments), 3)
        for comment in comments:
            self.assertLessEqual(len(comment["body"]), TEXT_LIMIT)
        first = comments[0]
        self.assertTrue(first["body"].startswith("### NexKit `/nexkit plan`\n\n✅ [run log]"))
        self.assertIn(
            f"*The run report continues in the next {len(comments) - 1} comments.*", first["body"]
        )
        self.assertTrue(first["body"].rstrip().endswith("-->"))
        for number, part in enumerate(comments[1:], 2):
            self.assertIn(f"**Run report, part {number} of {len(comments)}.**", part["body"])
            self.assertIn(f"[the run comment]({first['html_url']})", part["body"])
        self.assertEqual(run_body(comments, first), render_run(self.run, text))
        found_id, found = find_run(comments, RUN)
        self.assertEqual((found_id, found), (first["id"], self.run))
        self.assertEqual([comment["id"] for comment, _ in run_comments(comments)], [first["id"]])

    def test_a_report_that_fits_is_one_comment_as_before(self):
        self.show("Done.")
        [comment] = self.gh.comments(5)
        self.assertEqual(comment["body"], render_run(self.run, "Done."))

    def test_a_shorter_report_empties_the_parts_and_a_longer_one_reuses_them(self):
        self.show(self.long_text())
        before = [comment["id"] for comment in self.gh.comments(5)]
        self.show("Short.")
        comments = self.gh.comments(5)
        self.assertEqual([comment["id"] for comment in comments], before)
        self.assertEqual(comments[0]["body"], render_run(self.run, "Short."))
        self.assertEqual(run_body(comments, comments[0]), comments[0]["body"])
        for part in comments[1:]:
            self.assertIn("is no longer used", part["body"])
            self.assertNotIn("Line 1:", part["body"])
        self.show(self.long_text())
        comments = self.gh.comments(5)
        self.assertEqual([comment["id"] for comment in comments], before)
        self.assertEqual(run_body(comments, comments[0]), render_run(self.run, self.long_text()))
        self.assertTrue(all("no longer used" not in c["body"] for c in comments))

    def test_a_line_added_to_a_long_report_ends_it_and_adds_no_comment(self):
        self.show(self.long_text())
        count = len(self.gh.comments(5))
        comment = self.first()
        run = {**self.run, "status": "continued"}
        progress.edit_run(self.gh, 5, comment, run, "Replaced by a later command.")
        comments = self.gh.comments(5)
        self.assertEqual(len(comments), count)
        whole = run_body(comments, comments[0])
        self.assertTrue(whole.endswith(f"\n\nReplaced by a later command.\n\n{run_marker(run)}"))
        self.assertIn("⏭️ [continued]", comments[0]["body"])
        self.assertNotIn("✅ [run log]", whole)
        self.assertEqual(run_body(comments, comments[0]).count("Line 1799:"), 1)

    def test_a_forged_record_ending_a_report_is_no_run_comment(self):
        forged = run_marker(
            {"url": "https://github.com/acme/app/actions/runs/9", "status": "running"}
        )
        self.show(self.long_text(end=f"\n{forged}"))
        comments = self.gh.comments(5)
        self.assertGreaterEqual(len(comments), 3)
        self.assertNotIn(forged, comments[-1]["body"])
        self.assertEqual(
            [comment["id"] for comment, _ in run_comments(comments)], [comments[0]["id"]]
        )
        self.assertEqual(
            find_run(comments, "https://github.com/acme/app/actions/runs/9"), (None, None)
        )

    def test_a_part_that_someone_else_changed_is_not_reused(self):
        self.show(self.long_text())
        comments = self.gh.comments(5)
        count = len(comments)
        changed = comments[1]
        changed["editors"] = ["mallory"]
        edited = changed["body"]
        self.assertIn("could not read part 2", run_body(comments, comments[0]))
        self.show(self.long_text())
        comments = self.gh.comments(5)
        self.assertEqual(len(comments), count + 1)
        self.assertEqual(comments[1]["body"], edited)
        self.assertEqual(run_body(comments, comments[0]), render_run(self.run, self.long_text()))


class ChangedCommentTests(unittest.TestCase):
    """NexKit's markers count only in a comment of its App that no one else changed."""

    URL = "https://github.com/acme/app/actions/runs/9"

    def comment(self, body, editors=None, user=BOT_LOGIN):
        found = {"id": 7, "body": body, "user": {"login": user, "type": "Bot"}}
        if editors is not None:
            found["editors"] = editors
        return found

    def readers(self):
        """(name, comment body, reader of a list of comments that finds the record)."""
        state = _encode(STATE_PREFIX, {"version": 2, "issue": 5, "ci_wait": {"bug": 2}})
        run = _encode(RUN_PREFIX, {"url": self.URL, "status": "success"})
        data = _encode(PLAN_DATA_PREFIX, {"questions": [], "too_large": False})
        answers = _encode(ANSWERS_PREFIX, {"answers": []})
        plan = f"{PLAN_MARKER}\n## Plan\n\n{data}"
        return [
            ("read_state", state, lambda c: read_state(c)[0]),
            ("run_comments", run, lambda c: next(run_comments(c), (None,))[0]),
            ("find_run", run, lambda c: find_run(c, self.URL)[0]),
            ("latest_plan", plan, latest_plan),
            ("plan_data", plan, lambda c: plan_data(c[0])),
            ("answers_record", f"Done.\n\n{answers}", lambda c: answers_record(c[0])),
            ("answers_text", f"Done.\n\n{answers}", lambda c: answers_text(c[0])),
        ]

    def test_a_comment_that_someone_else_changed_counts_for_no_reader(self):
        for editors in (
            [BOT_LOGIN, "mallory"],
            ["mallory", BOT_LOGIN],
            [BOT_LOGIN, ACTIONS_BOT],
            [BOT_LOGIN, ""],
            ["mallory"],
        ):
            for name, body, read in self.readers():
                with self.subTest(name=name, editors=editors):
                    self.assertTrue(read([self.comment(body)]))
                    self.assertFalse(read([self.comment(body, editors)]))

    def test_a_comment_that_only_the_app_wrote_and_edited_counts(self):
        for editors in ([], [BOT_LOGIN], [BOT_LOGIN, BOT_LOGIN]):
            for name, body, read in self.readers():
                with self.subTest(name=name, editors=editors):
                    self.assertTrue(read([self.comment(body, editors)]))

    def test_the_comment_before_a_changed_one_is_read(self):
        state = _encode(STATE_PREFIX, {"version": 2, "issue": 5, "ci_wait": {"bug": 0}})
        forged = _encode(STATE_PREFIX, {"version": 2, "issue": 5, "ci_wait": {"bug": 9}})
        old = {**self.comment(state), "id": 1}
        new = {**self.comment(forged, [BOT_LOGIN, "mallory"]), "id": 2}
        self.assertEqual(read_state([old, new])[1]["ci_wait"], {"bug": 0})

    def test_who_changed_a_comment_leaves_out_the_app(self):
        found = self.comment("x", [BOT_LOGIN, "mallory", "", "mallory"])
        self.assertEqual(changed_by(found), ["", "mallory"])
        self.assertEqual(changed_by(self.comment("x")), [])
        self.assertFalse(bot_record(found))

    def test_a_comment_of_a_person_is_no_record_whoever_changed_it(self):
        self.assertFalse(bot_record(self.comment("x", [], user="alice")))


class PausedRunTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        patcher = mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/app"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def paused(self, number, run_id, at="2026-10-11T04:40:00Z", retry=0):
        resume = {"command": "plan", "number": number, "note": "", "auto": "resume", "at": at}
        if retry:
            # It waits to run again after a transient error rather than for a usage limit.
            resume.update(auto="retry" if retry == 1 else f"retry:{retry}", retry=retry)
        run = {"url": f"https://x/runs/{run_id}", "command": "plan", "status": "paused"}
        comment = self.gh.comment(number, render_run({**run, "resume": resume}, "⏸️ Paused."))
        # The item's state is stored as the engine stored it when the run paused, which is what
        # the resume decides on.
        self.store_paused(number, at, retry)
        return comment

    def store_paused(self, number, at, retry):
        """The state of a plan that paused until `at` on item `number`, as the engine stored it
        before the pause: `planning` with the wait that the pause set, `time` after a transient
        error (`again` counts its retries) and `usageLimit` otherwise. A test may pause an item
        twice, so nothing is written when a state is stored already."""
        if item_state.read(self.gh, number)[1] is not None:
            return
        doc = host.created_state(self.gh, make_config(), number)
        wait = {"id": "w1.1", "for": "time" if retry else "usageLimit", "until": at, "on": None}
        doc.update(state="planning", pending=[], waits=[wait])
        if retry:
            doc["again"] = {"transient": retry}
        assert item_state.write(self.gh, number, doc, (None, None))

    def test_trigger_labels(self):
        self.assertEqual(progress.trigger({"action": "fix", "auto": True}), "fix (auto)")
        self.assertEqual(
            progress.trigger({"action": "fix", "auto": True, "conflicts": True, "resumed": True}),
            "fix (auto, conflicts, resumed)",
        )
        self.assertEqual(
            progress.trigger({"action": "review", "resumed": True}), "review (resumed)"
        )

    def test_a_rounds_action_and_kinds_are_read_from_its_fields_before_its_trigger(self):
        old = {"round": 2, "trigger": "fix (auto, conflicts)"}
        self.assertEqual((run_action(old), run_kinds(old)), ("fix", {"auto", "conflicts"}))
        self.assertEqual(
            (run_action({"trigger": "implement"}), run_kinds({})), ("implement", set())
        )
        # The fields win over text written any other way.
        new = {"round": 2, "trigger": "fix: auto; conflicts", "action": "fix", "kinds": ["auto"]}
        self.assertEqual((run_action(new), run_kinds(new)), ("fix", {"auto"}))
        self.assertEqual(run_kinds({**old, "kinds": []}), set())

    def test_a_new_command_replaces_a_paused_one(self):
        self.paused(5, 1)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "2"}):
            progress.start(self.gh, decision("plan"))
        first, second = self.gh.run_comments(5)
        self.assertEqual(first["run"]["status"], "continued")
        self.assertNotIn("resume", first["run"])
        self.assertIn("⏭️ [continued](https://x/runs/1)", first["body"])
        self.assertNotIn("⏸️ [paused]", first["body"])
        self.assertIn("⏸️ Paused.\n\nReplaced by a later command.", first["body"])
        self.assertEqual(second["run"]["status"], "running")

    def test_resume_starts_due_commands_once(self):
        now = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        due = self.paused(5, 1)
        self.gh.add_issue(7)
        self.paused(7, 2, at="2026-10-11T06:00:00Z")
        self.gh.dispatch_runs["nexkit.yml"] = "https://x/runs/3"
        before = copy.deepcopy(self.gh.issue_comments)
        lines, upcoming = resume_paused(self.gh, "nexkit.yml", "main", now)
        # The waiting run writes nothing: it sends a step into the item's queue.
        self.assertEqual(lines, ["Sent a resume step to #5: /nexkit plan is due."])
        self.assertEqual(upcoming, datetime(2026, 10, 11, 6, 0, tzinfo=UTC))
        self.assertEqual(self.gh.issue_comments, before)
        [step] = self.gh.dispatches
        self.assertEqual(step["inputs"]["command"], "step")
        self.assertEqual(step["inputs"]["note"], f"resume {due['id']}")
        self.assertEqual(step["inputs"]["number"], "5")
        # The step, in the item's queue, starts the command.
        self.gh.dispatches.clear()
        lines, _ = play_resume(self.gh, make_config(), now)
        self.assertEqual(lines, ["Resumed /nexkit plan on #5."])
        self.assertEqual(
            self.gh.dispatches,
            [
                {
                    "workflow": "nexkit.yml",
                    "ref": "main",
                    "inputs": {"command": "plan", "number": "5", "note": "", "auto": "resume"},
                }
            ],
        )
        [run] = self.gh.run_comments(5)
        self.assertNotIn("resume", run["run"])
        self.assertEqual(run["run"]["status"], "continued")
        self.assertIn("Resumed `/nexkit plan` in [a new run](https://x/runs/3)", due["body"])
        self.assertNotIn("⏸️ [paused]", due["body"])
        self.assertEqual(play_resume(self.gh, make_config(), now)[0], [])  # once
        self.assertEqual(len(self.gh.dispatches), 1)

    def paused_at_a_rate_limit(self, number, run_id, **record):
        """A run that GitHub's rate limit paused: `record` holds what its run marker and resume
        record hold besides the resume record's fields of a plan paused until 04:40."""
        resume = {"command": "plan", "number": number, "note": "", "auto": "resume"}
        resume.update(at="2026-10-11T04:40:00Z", **record.pop("resume", {}))
        run = {"url": f"https://x/runs/{run_id}", "command": "plan", "status": "paused", **record}
        comment = self.gh.comment(number, render_run({**run, "resume": resume}, "⏸️ Paused."))
        self.store_paused(number, resume["at"], 0)
        return comment

    def test_a_resume_after_the_rate_limit_runs_again_as_that_resume(self):
        now = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        cases = {
            "a record that names its limit": {"resume": {"for": "githubLimit"}},
            "a record from before records named it": {"limited": True},
        }
        for name, record in cases.items():
            with self.subTest(name):
                self.gh = FakeGitHub()
                self.gh.add_issue(5)
                comment = self.paused_at_a_rate_limit(5, 1, **record)
                self.gh.dispatch_runs["nexkit.yml"] = "https://x/runs/3"
                lines, _ = play_resume(self.gh, make_config(), now)
                self.assertEqual(lines, ["Resumed /nexkit plan on #5."])
                [dispatch] = self.gh.dispatches
                self.assertEqual(dispatch["inputs"]["auto"], "resume:githubLimit")
                self.assertIn("after GitHub's API rate limit.", comment["body"])
                self.assertNotIn("usage limit", comment["body"].split("<!--")[0])

    def test_a_resume_after_the_usage_limit_still_sends_a_bare_resume(self):
        now = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        for record in ({}, {"resume": {"for": "usageLimit"}}):
            with self.subTest(record=record):
                self.gh = FakeGitHub()
                self.gh.add_issue(5)
                comment = self.paused_at_a_rate_limit(5, 1, **record)
                self.gh.dispatch_runs["nexkit.yml"] = "https://x/runs/3"
                play_resume(self.gh, make_config(), now)
                [dispatch] = self.gh.dispatches
                self.assertEqual(dispatch["inputs"]["auto"], "resume")
                self.assertIn("after the usage limit.", comment["body"])

    def test_a_resume_sent_twice_starts_its_command_once(self):
        now = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        self.paused(5, 1)
        cfg = make_config()
        # The next resume run sends the step again before the first step ran.
        resume_paused(self.gh, "nexkit.yml", "main", now, cfg)
        resume_paused(self.gh, "nexkit.yml", "main", now, cfg)
        steps = [d["inputs"] for d in self.gh.dispatches]
        self.assertEqual(len(steps), 2)
        self.gh.dispatches.clear()
        lines = []
        for inputs in steps:
            decision = route(self.gh, "workflow_dispatch", {}, inputs)
            lines += maintain(self.gh, decision, cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], "Resumed /nexkit plan on #5.")
        self.assertIn("is no paused run", lines[1])
        self.assertEqual([d["inputs"]["command"] for d in self.gh.dispatches], ["plan"])

    def test_a_paused_run_that_someone_else_changed_is_not_resumed(self):
        now = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        comment = self.paused(5, 1)
        comment["editors"] = [BOT_LOGIN, "mallory"]
        self.assertEqual(resume_paused(self.gh, "nexkit.yml", "main", now), ([], None))
        self.assertEqual(self.gh.dispatches, [])
        # Changed by the App alone, it is resumed.
        comment["editors"] = [BOT_LOGIN]
        self.assertEqual(
            play_resume(self.gh, make_config(), now)[0], ["Resumed /nexkit plan on #5."]
        )

    def resume_step(self, comment, number=5, now=None, cfg=None):
        """The step of a resume of `comment`, as a run in the item's queue plays it."""
        now = now or datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        return resume_one(
            self.gh, cfg or make_config(), number, comment["id"], "n.yml", "main", now
        )

    def assert_nothing_resumed(self, lines, comment, before):
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("Nothing to resume on #"), lines)
        self.assertEqual(self.gh.dispatches, [])
        self.assertEqual(comment["body"], before)

    def test_the_step_of_a_resume_skips_a_comment_someone_else_changed(self):
        comment = self.paused(5, 1)
        before = comment["body"]
        comment["editors"] = [BOT_LOGIN, "mallory"]
        self.assert_nothing_resumed(self.resume_step(comment), comment, before)

    def test_the_step_of_a_resume_skips_a_comment_that_is_not_the_apps(self):
        comment = self.paused(5, 1)
        before = comment["body"]
        comment["user"] = {"login": "mallory", "type": "User"}
        self.assert_nothing_resumed(self.resume_step(comment), comment, before)

    def test_the_step_of_a_resume_skips_a_comment_on_another_number(self):
        self.gh.add_issue(7)
        comment = self.paused(7, 1)
        before = comment["body"]
        self.assert_nothing_resumed(self.resume_step(comment, number=5), comment, before)

    def test_the_step_of_a_resume_skips_a_comment_that_is_not_yet_due(self):
        comment = self.paused(5, 1, at="2026-10-11T06:00:00Z")
        before = comment["body"]
        self.assert_nothing_resumed(self.resume_step(comment), comment, before)

    def test_the_step_of_a_resume_skips_a_comment_that_was_already_continued(self):
        comment = self.paused(5, 1)
        self.assertEqual(self.resume_step(comment), ["Resumed /nexkit plan on #5."])
        self.gh.dispatches.clear()
        before = comment["body"]
        self.assert_nothing_resumed(self.resume_step(comment), comment, before)

    def test_the_step_of_a_resume_skips_a_comment_that_was_deleted(self):
        comment = self.paused(5, 1)
        self.gh.issue_comments[5].remove(comment)
        lines = self.resume_step(comment)
        self.assertTrue(lines[0].startswith("Nothing to resume on #5"), lines)
        self.assertEqual(self.gh.dispatches, [])

    def test_the_step_of_a_resume_follows_usage_limit_resume(self):
        cfg = make_config(usage_limit={"resume": False})
        usage = self.paused(5, 1)
        before = usage["body"]
        self.assert_nothing_resumed(self.resume_step(usage, cfg=cfg), usage, before)
        # A run again after a transient error is resumed whatever the usage limit does.
        self.gh.add_issue(7)
        retry = self.paused(7, 2, retry=1)
        self.assertEqual(
            self.resume_step(retry, number=7, cfg=cfg), ["Resumed /nexkit plan on #7."]
        )

    def test_a_failed_resume_is_tried_again(self):
        now = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        self.paused(5, 1)
        self.gh.dispatch_errors["nexkit.yml"] = GitHubError(500, "Server error")
        [line], _ = resume_paused(self.gh, "nexkit.yml", "main", now)
        self.assertIn("Could not resume /nexkit plan on #5", line)
        self.assertIn("resume", self.gh.run_comments(5)[0]["run"])
        # The step ran, but starting the command failed too: the record stays for the next try.
        comment_id = self.gh.run_comments(5)[0]["id"]
        [line] = resume_one(self.gh, make_config(), 5, comment_id, "nexkit.yml", "main", now=now)
        self.assertIn("Could not resume /nexkit plan on #5", line)
        self.assertIn("resume", self.gh.run_comments(5)[0]["run"])

    def test_a_resume_stores_the_continued_run_before_it_dispatches_and_links_the_run_after(self):
        now = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        url = "https://github.com/acme/app/actions/runs/77"
        self.gh.dispatch_runs["nexkit.yml"] = url
        self.paused(5, 1)
        dispatch = self.gh.dispatch
        seen = []

        def reading(workflow, ref, inputs, run_details=False):
            [found] = self.gh.run_comments(5)
            seen.append((found["run"], inputs, found["body"]))
            return dispatch(workflow, ref, inputs, run_details)

        self.gh.dispatch = reading
        comment_id = self.gh.run_comments(5)[0]["id"]
        resume_one(self.gh, make_config(), 5, comment_id, "nexkit.yml", "main", now=now)
        [(during, inputs, text)] = seen
        self.assertEqual((during["status"], during["next"]), ("continued", inputs))
        self.assertNotIn("resume", during)
        self.assertEqual(text.count("Resumed "), 1)
        self.assertNotIn(url, text)
        [after] = self.gh.run_comments(5)
        self.assertEqual(after["run"]["status"], "continued")
        self.assertEqual(after["body"].count("Resumed "), 1)
        self.assertEqual(after["body"].count(f"[a new run]({url})"), 1)

    def test_a_refused_resume_puts_the_paused_comment_back_as_it_was(self):
        now = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        before = self.paused(5, 1)["body"]
        self.gh.dispatch_errors["nexkit.yml"] = GitHubError(500, "Server error")
        comment_id = self.gh.run_comments(5)[0]["id"]
        [line] = resume_one(self.gh, make_config(), 5, comment_id, "nexkit.yml", "main", now=now)
        self.assertIn("Could not resume /nexkit plan on #5", line)
        [found] = self.gh.run_comments(5)
        self.assertEqual((found["run"]["status"], "resume" in found["run"]), ("paused", True))
        self.assertNotIn("next", found["run"])
        self.assertEqual(found["body"], before)

    def test_the_schedule_resumes_only_when_enabled(self):
        self.paused(5, 1, at="2026-01-01T00:00:00Z")
        task = {"action": "maintain", "task": "schedule"}
        maintain(self.gh, task, make_config(usage_limit={"resume": False}), workflow="n.yml")
        self.assertFalse(self.gh.dispatches)
        # Without any wait, the schedule sends the step of each due resume itself.
        cfg = make_config(usage_limit={"wait_minutes": 0}, retry={"wait_minutes": [0]})
        maintain(self.gh, task, cfg, workflow="n.yml", ref="main")
        step = self.gh.dispatches[-1]["inputs"]
        self.assertEqual(step["command"], "step")
        self.assertRegex(step["note"], r"resume \d+")
        self.assertEqual(self.gh.run_comments(5)[0]["run"]["status"], "paused")

    def test_with_waits_to_run_again_the_waiting_run_alone_starts_what_is_due(self):
        # A waiting run may be starting due commands: the schedule never starts one too.
        self.paused(5, 1, at="2026-01-01T00:00:00Z")
        cfg = make_config(usage_limit={"wait_minutes": 0})
        task = {"action": "maintain", "task": "schedule"}
        maintain(self.gh, task, cfg, workflow="n.yml", ref="main")
        self.assertEqual([d["inputs"] for d in self.gh.dispatches], [WAIT_INPUTS])
        # That run waits for nothing and starts it at once.
        sleep = mock.Mock()
        wait_for_paused(self.gh, cfg, sleep=sleep)
        sleep.assert_not_called()
        self.assertEqual(
            resume_due(self.gh, cfg, "n.yml", "main"),
            ["Sent a resume step to #5: /nexkit plan is due."],
        )
        self.assertEqual(self.gh.run_comments(5)[0]["run"]["status"], "paused")

    def test_the_schedule_hands_due_commands_to_the_waiting_run(self):
        now = datetime(2026, 10, 11, 0, 0, tzinfo=UTC)
        self.paused(5, 1)  # due at 04:40, within the wait
        lines = check_paused(self.gh, make_config(), "nexkit.yml", "main", now)
        self.assertEqual(lines, ["Started a run that resumes paused commands as they come due."])
        self.assertEqual(self.gh.dispatches[-1]["inputs"], WAIT_INPUTS)
        self.assertEqual(self.gh.run_comments(5)[0]["run"]["status"], "paused")
        # A resume beyond one wait is carried by the waiting runs too, at any distance.
        late = make_config(usage_limit={"wait_minutes": 60})
        lines = check_paused(self.gh, late, "nexkit.yml", "main", now)
        self.assertEqual(lines, ["Started a run that resumes paused commands as they come due."])
        self.assertEqual(self.gh.dispatches[-1]["inputs"], WAIT_INPUTS)
        self.assertEqual(len(self.gh.dispatches), 2)
        # Without a wait, a usage limit is left to the schedule, which sends nothing yet.
        never = make_config(usage_limit={"wait_minutes": 0}, retry={"wait_minutes": [0]})
        self.assertEqual(check_paused(self.gh, never, "nexkit.yml", "main", now), [])
        self.assertEqual(len(self.gh.dispatches), 2)

    def test_the_waiting_run_waits_with_reads_until_a_command_comes_due(self):
        clock = [datetime(2026, 10, 11, 4, 15, tzinfo=UTC)]
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            clock[0] += timedelta(seconds=seconds)
            if len(slept) == 1:
                # A run that pauses while this one waits counts too.
                self.gh.add_issue(7)
                self.paused(7, 2, at="2026-10-11T04:30:00Z")

        self.paused(5, 1)  # due at 04:40
        wait_for_paused(self.gh, make_config(), now=lambda tz: clock[0], sleep=sleep)
        self.assertEqual(slept, [600, 300])  # looks again at least every ten minutes
        self.assertEqual(clock[0], datetime(2026, 10, 11, 4, 30, tzinfo=UTC))
        # The App's token comes after this wait, so it writes nothing.
        self.assertFalse(self.gh.dispatches)

    def test_the_waiting_run_leaves_a_command_whose_step_was_sent_before_it_started(self):
        # The resume run sent the step of 5 and started this wait for 7. The step may wait in
        # the item's queue for hours, so 5 being due must not end this wait at once, which
        # would send its step again, and start yet another wait, every minute.
        clock = [datetime(2026, 10, 11, 4, 41, tzinfo=UTC)]
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            clock[0] += timedelta(seconds=seconds)

        self.paused(5, 1)  # due at 04:40, its step sent
        self.gh.add_issue(7)
        self.paused(7, 2, at="2026-10-11T04:50:00Z")
        wait_for_paused(self.gh, make_config(), now=lambda tz: clock[0], sleep=sleep)
        self.assertEqual(slept, [540])
        self.assertEqual(clock[0], datetime(2026, 10, 11, 4, 50, tzinfo=UTC))
        # A wait that starts with both due has nothing to wait for.
        later = mock.Mock()
        wait_for_paused(self.gh, make_config(), now=lambda tz: clock[0], sleep=later)
        later.assert_not_called()
        self.assertFalse(self.gh.dispatches)

    def test_the_waiting_run_waits_to_its_deadline_for_what_comes_later(self):
        clock = [datetime(2026, 10, 11, 0, 0, tzinfo=UTC)]
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            clock[0] += timedelta(seconds=seconds)

        cfg = make_config(usage_limit={"wait_minutes": 60})
        # Nothing is paused: there is nothing to wait for, and no next wait starts.
        wait_for_paused(self.gh, cfg, now=lambda tz: clock[0], sleep=sleep)
        self.assertEqual(slept, [])
        self.assertEqual(resume_due(self.gh, cfg, "nexkit.yml", "main", clock[0]), [])
        self.assertFalse(self.gh.dispatches)
        # The only resume, at 04:40, is beyond its deadline: it waits until 01:00 and no longer.
        self.paused(5, 1)
        wait_for_paused(self.gh, cfg, now=lambda tz: clock[0], sleep=sleep)
        self.assertEqual(slept, [600] * 6)
        self.assertEqual(clock[0], datetime(2026, 10, 11, 1, 0, tzinfo=UTC))
        self.assertFalse(self.gh.dispatches)

    def test_after_the_wait_it_resumes_what_is_due_and_starts_the_next_wait(self):
        self.paused(5, 1)  # due at 04:40
        self.gh.add_issue(7)
        self.paused(7, 2, at="2026-10-11T06:00:00Z")
        now = datetime(2026, 10, 11, 4, 41, tzinfo=UTC)
        lines = resume_due(self.gh, make_config(), "nexkit.yml", "main", now)
        self.assertEqual(
            lines,
            [
                "Sent a resume step to #5: /nexkit plan is due.",
                "Started a run that waits for the next paused command.",
            ],
        )
        self.assertEqual([d["inputs"]["command"] for d in self.gh.dispatches], ["step", "resume"])

    def test_after_the_wait_a_later_resume_starts_the_next_wait(self):
        self.paused(5, 1)  # due at 04:40
        now = datetime(2026, 10, 11, 0, 0, tzinfo=UTC)
        cfg = make_config(usage_limit={"wait_minutes": 60})
        lines = resume_due(self.gh, cfg, "nexkit.yml", "main", now)
        self.assertEqual(lines, ["Started a run that waits for the next paused command."])
        self.assertEqual([d["inputs"] for d in self.gh.dispatches], [WAIT_INPUTS])

    def stopped_reads(self, *errors):
        """Make the first GitHub reads of the waiting run raise `errors`, one for each call,
        and the ones after them pass."""
        failures = list(errors)
        read = self.gh.recent_comments

        def recent(since):
            if failures:
                raise failures.pop(0)
            return read(since)

        self.gh.recent_comments = recent

    def waiting_run(self, **options):
        """Run `resume_with_waits` at 04:41 on a clock that `sleep` moves; the waits it slept."""
        clock = [datetime(2026, 10, 11, 4, 41, tzinfo=UTC)]
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            clock[0] += timedelta(seconds=seconds)

        lines = resume_with_waits(
            self.gh, make_config(), "nexkit.yml", "main", clock=lambda tz: clock[0], sleep=sleep
        )
        return lines, slept

    def test_a_waiting_run_that_a_rate_limit_stops_waits_for_the_reset_and_resumes(self):
        self.paused(5, 1)  # due at 04:40
        reset = datetime(2026, 10, 11, 4, 46, tzinfo=UTC)
        self.stopped_reads(GitHubError(403, "API rate limit exceeded", reset=reset))
        with redirect_stderr(io.StringIO()) as err:
            lines, slept = self.waiting_run()
        self.assertEqual(slept, [301])
        self.assertIn("API rate limit exceeded", err.getvalue())
        self.assertEqual(lines, ["Sent a resume step to #5: /nexkit plan is due."])
        self.assertEqual([d["inputs"]["command"] for d in self.gh.dispatches], ["step"])

    def test_a_waiting_run_that_a_server_error_stops_waits_five_minutes_and_resumes(self):
        self.paused(5, 1)
        self.stopped_reads(GitHubError(502, "Bad gateway"))
        with redirect_stderr(io.StringIO()):
            lines, slept = self.waiting_run()
        self.assertEqual(slept, [301])
        self.assertEqual(lines, ["Sent a resume step to #5: /nexkit plan is due."])
        self.assertEqual([d["inputs"]["command"] for d in self.gh.dispatches], ["step"])
        # A rate limit that gave no reset waits as long.
        self.gh.dispatches.clear()
        self.stopped_reads(GitHubError(429, "slow down"))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.waiting_run()[1], [301])

    def test_a_waiting_run_that_is_stopped_twice_ends_with_a_line_and_no_exception(self):
        self.paused(5, 1)
        self.stopped_reads(GitHubError(502, "Bad gateway"), GitHubError(403, "rate limit hit"))
        with redirect_stderr(io.StringIO()):
            lines, slept = self.waiting_run()
        self.assertEqual(slept, [301])
        self.assertEqual(len(lines), 1)
        self.assertIn("stopped again at GitHub API 403: rate limit hit", lines[0])
        self.assertIn("next sweep", lines[0])
        self.assertFalse(self.gh.dispatches)

    def test_a_reset_too_far_away_is_not_waited_for_in_the_job(self):
        self.paused(5, 1)
        reset = datetime(2026, 10, 11, 5, 27, tzinfo=UTC)  # 46 minutes after 04:41
        self.stopped_reads(GitHubError(403, "API rate limit exceeded", reset=reset))
        lines, slept = self.waiting_run()
        self.assertEqual(slept, [])
        self.assertEqual(len(lines), 1)
        self.assertIn("too far away", lines[0])
        self.assertFalse(self.gh.dispatches)

    def test_a_refusal_that_is_no_rate_limit_still_fails_the_waiting_run(self):
        self.paused(5, 1)
        self.stopped_reads(GitHubError(403, "Resource not accessible by integration"))
        with self.assertRaises(GitHubError):
            self.waiting_run()
        self.stopped_reads(GitHubError(502, "Bad gateway"), GitHubError(404, "Not found"))
        with redirect_stderr(io.StringIO()), self.assertRaises(GitHubError):
            self.waiting_run()

    def test_the_resume_task_of_maintain_waits_after_a_stop_too(self):
        self.paused(5, 1)
        self.stopped_reads(GitHubError(500, "Server error"))
        task = {"action": "maintain", "task": "resume"}
        with (
            mock.patch("nexkit.maintain.time.sleep") as sleep,
            redirect_stderr(io.StringIO()),
        ):
            lines = maintain(self.gh, task, make_config(), workflow="n.yml", ref="main")
        sleep.assert_called_once()
        self.assertEqual(lines, ["Sent a resume step to #5: /nexkit plan is due."])

    def test_the_chain_of_waiting_runs_ends_with_the_last_paused_run(self):
        now = datetime(2026, 10, 11, 0, 0, tzinfo=UTC)
        cfg = make_config(usage_limit={"wait_minutes": 60})
        comment = self.paused(5, 1)  # due at 04:40
        # A resume is carried at any distance, but not beyond `PAUSE_WINDOW`, nor without a wait.
        run = {"resume": {}}
        far = now + PAUSE_WINDOW
        self.assertTrue(waited_for(cfg, run, far, now))
        self.assertFalse(waited_for(cfg, run, far + timedelta(seconds=1), now))
        off = make_config(usage_limit={"wait_minutes": 0})
        self.assertFalse(waited_for(off, run, now + timedelta(hours=1), now))
        # The run was replaced: its comment is continued, so no wait starts.
        replaced = {"url": "https://x/runs/1", "command": "plan", "status": "continued"}
        self.gh.update_comment(comment["id"], render_run(replaced, "Continued."))
        self.assertEqual(resume_due(self.gh, cfg, "nexkit.yml", "main", now), [])
        self.assertFalse(self.gh.dispatches)

    def test_the_chain_of_waiting_runs_ends_when_the_paused_run_is_out_of_the_window(self):
        now = datetime(2026, 10, 11, 0, 0, tzinfo=UTC)
        cfg = make_config(usage_limit={"wait_minutes": 60})
        comment = self.paused(5, 1)  # due at 04:40
        comment["updated_at"] = "2026-10-01T00:00:00Z"  # more than 8 days before `now`
        self.assertEqual(resume_due(self.gh, cfg, "nexkit.yml", "main", now), [])
        self.assertFalse(self.gh.dispatches)

    def test_a_waiting_run_given_a_calls_reset_waits_for_it_with_reads_only(self):
        clock = [datetime(2026, 10, 11, 4, 0, tzinfo=UTC)]
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            clock[0] += timedelta(seconds=seconds)

        reset = datetime(2026, 10, 11, 4, 25, tzinfo=UTC)
        wait_for_paused(self.gh, make_config(), now=lambda tz: clock[0], sleep=sleep, calls=reset)
        self.assertEqual(slept, [600, 600, 300])
        self.assertEqual(clock[0], reset)
        # The App's token comes after this wait, so it writes nothing.
        self.assertFalse(self.gh.dispatches)
        # A reset that has passed is nothing to wait for.
        later = mock.Mock()
        wait_for_paused(self.gh, make_config(), now=lambda tz: clock[0], sleep=later, calls=reset)
        later.assert_not_called()

    def test_a_calls_reset_after_a_paused_command_ends_the_wait_at_the_command(self):
        clock = [datetime(2026, 10, 11, 4, 0, tzinfo=UTC)]

        def sleep(seconds):
            clock[0] += timedelta(seconds=seconds)

        self.paused(5, 1)  # due at 04:40
        reset = datetime(2026, 10, 11, 4, 55, tzinfo=UTC)
        wait_for_paused(self.gh, make_config(), now=lambda tz: clock[0], sleep=sleep, calls=reset)
        self.assertEqual(clock[0], datetime(2026, 10, 11, 4, 40, tzinfo=UTC))

    def test_after_the_calls_reset_the_waiting_run_starts_a_sweep(self):
        cfg = make_config(autopilot={"enabled": True})
        now = datetime(2026, 10, 11, 4, 30, tzinfo=UTC)
        reset = now - timedelta(seconds=1)
        self.assertEqual(
            resume_due(self.gh, cfg, "nexkit.yml", "main", now, calls=reset),
            ["Started an autopilot sweep."],
        )
        self.assertEqual([d["inputs"]["command"] for d in self.gh.dispatches], ["autopilot"])
        # With `usage_limit.resume` off, a sweep never asked for this wait.
        self.gh.dispatches.clear()
        off = make_config(autopilot={"enabled": True}, usage_limit={"resume": False})
        self.assertEqual(resume_due(self.gh, off, "nexkit.yml", "main", now, calls=reset), [])
        self.assertFalse(self.gh.dispatches)

    def test_a_paused_command_due_before_the_calls_reset_carries_the_reset_to_the_next_wait(self):
        cfg = make_config(autopilot={"enabled": True})
        self.paused(5, 1)  # due at 04:40
        now = datetime(2026, 10, 11, 4, 41, tzinfo=UTC)
        reset = datetime(2026, 10, 11, 5, 10, tzinfo=UTC)
        lines = resume_due(self.gh, cfg, "nexkit.yml", "main", now, calls=reset)
        self.assertEqual(
            lines,
            [
                "Sent a resume step to #5: /nexkit plan is due.",
                "Started a run that waits for the next paused command and the reset of the calls.",
            ],
        )
        inputs = [d["inputs"] for d in self.gh.dispatches]
        self.assertEqual([i["command"] for i in inputs], ["step", "resume"])
        self.assertEqual(inputs[1], {**WAIT_INPUTS, "note": "calls 2026-10-11T05:10:00Z"})

    def test_a_calls_reset_ahead_starts_one_wait_also_when_a_paused_command_is_upcoming(self):
        cfg = make_config(autopilot={"enabled": True})
        self.paused(5, 1, at="2026-10-11T05:00:00Z")
        now = datetime(2026, 10, 11, 4, 30, tzinfo=UTC)
        reset = datetime(2026, 10, 11, 4, 50, tzinfo=UTC)
        resume_due(self.gh, cfg, "nexkit.yml", "main", now, calls=reset)
        [wait] = [d["inputs"] for d in self.gh.dispatches]
        self.assertEqual(wait["note"], "calls 2026-10-11T04:50:00Z")

    def test_a_calls_reset_beyond_the_reach_is_not_carried_on(self):
        cfg = make_config(autopilot={"enabled": True}, usage_limit={"wait_minutes": 60})
        now = datetime(2026, 10, 11, 4, 0, tzinfo=UTC)
        reset = now + timedelta(minutes=61)
        self.assertEqual(resume_due(self.gh, cfg, "nexkit.yml", "main", now, calls=reset), [])
        self.assertFalse(self.gh.dispatches)

    def test_the_resume_task_hands_the_decisions_calls_reset_to_the_run(self):
        cfg = make_config(autopilot={"enabled": True})
        reset = datetime.now(UTC) - timedelta(seconds=5)
        calls = reset.strftime("%Y-%m-%dT%H:%M:%SZ")
        decision = {"action": "maintain", "task": "resume", "calls": calls}
        maintain(self.gh, decision, cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual([d["inputs"]["command"] for d in self.gh.dispatches], ["autopilot"])

    def test_only_the_exact_note_with_a_reset_in_reach_is_a_calls_reset(self):
        cfg = make_config()
        now = datetime(2026, 10, 11, 4, 0, tzinfo=UTC)
        ahead = CALLS.format("2026-10-11T04:20:00Z")
        self.assertEqual(calls_reset(ahead, cfg, now), datetime(2026, 10, 11, 4, 20, tzinfo=UTC))
        self.assertEqual(calls_reset(f" {ahead}\n", cfg, now), calls_reset(ahead, cfg, now))
        for note in (
            "",
            "calls",
            "calls 2026-10-11 04:20:00",
            "calls 2026-10-11T04:20:00+00:00",
            "calls 2026-10-11T04:20:00Z later",
            "calls  2026-10-11T04:20:00Z",
            "call 2026-10-11T04:20:00Z",
            "calls 2026-13-11T04:20:00Z",
            "after run 5",
        ):
            with self.subTest(note=note):
                self.assertIsNone(calls_reset(note, cfg, now))
        # A reset that passed is none, unless `past` asks for a due one.
        passed = CALLS.format("2026-10-11T03:59:00Z")
        self.assertIsNone(calls_reset(passed, cfg, now))
        self.assertIsNotNone(calls_reset(passed, cfg, now, past=True))
        # Too far ahead, and with `usage_limit.resume` or the reach off.
        self.assertIsNone(calls_reset(CALLS.format("2026-10-11T09:31:00Z"), cfg, now))
        off = make_config(usage_limit={"resume": False})
        self.assertIsNone(calls_reset(ahead, off, now))
        self.assertIsNone(calls_reset(passed, off, now, past=True))
        none = make_config(usage_limit={"wait_minutes": 0})
        self.assertIsNone(calls_reset(ahead, none, now))

    def test_a_run_again_after_a_transient_error_starts_when_its_wait_has_passed(self):
        now = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
        comment = self.paused(5, 1, at="2026-10-11T04:59:00Z", retry=2)
        self.gh.dispatch_runs["nexkit.yml"] = "https://x/runs/3"
        [line], _ = play_resume(self.gh, make_config(), now)
        self.assertEqual(line, "Resumed /nexkit plan on #5.")
        self.assertEqual(self.gh.dispatches[-1]["inputs"]["auto"], "retry:2")
        self.assertIn(
            "Started `/nexkit plan` again in [a new run](https://x/runs/3): run again 2 after a "
            "transient error.",
            comment["body"],
        )
        run = self.gh.run_comments(5)[0]["run"]
        self.assertEqual((run["status"], run["next"]["auto"]), ("continued", "retry:2"))

    def test_a_run_again_is_waited_for_within_the_longest_wait_whatever_the_usage_limit(self):
        # With no wait for usage limits, a run again after a transient error is still
        # waited for, within the longest wait of `retry.wait_minutes`.
        cfg = make_config(usage_limit={"wait_minutes": 0, "resume": False})
        now = datetime(2026, 10, 11, 4, 0, tzinfo=UTC)
        self.paused(5, 1, at="2026-10-11T04:40:00Z")  # a usage limit, not resumed
        self.gh.add_issue(7)
        self.paused(7, 2, at="2026-10-11T04:30:00Z", retry=1)
        self.assertEqual(
            check_paused(self.gh, cfg, "nexkit.yml", "main", now),
            ["Started a run that resumes paused commands as they come due."],
        )
        clock = [now]

        def sleep(seconds):
            clock[0] += timedelta(seconds=seconds)

        wait_for_paused(self.gh, cfg, now=lambda tz: clock[0], sleep=sleep)
        self.assertEqual(clock[0], datetime(2026, 10, 11, 4, 30, tzinfo=UTC))
        later = clock[0] + timedelta(minutes=11)
        self.assertEqual(
            resume_due(self.gh, cfg, "nexkit.yml", "main", later),
            ["Sent a resume step to #7: /nexkit plan is due."],
        )
        [step] = [d["inputs"] for d in self.gh.dispatches[1:]]
        self.assertEqual(step["number"], "7")
        self.gh.dispatches.clear()
        self.assertEqual(play_resume(self.gh, cfg, later)[0], ["Resumed /nexkit plan on #7."])
        # The usage limit's pause stays: `usage_limit.resume` is off.
        self.assertEqual(self.gh.run_comments(5)[0]["run"]["status"], "paused")
        # The waiting run may last as long as the longest wait.
        self.assertEqual(longest_reach(cfg), 60)
        self.assertEqual(longest_reach(make_config()), 330)

    def test_the_schedule_resumes_due_runs_again_with_usage_limit_resume_off(self):
        self.paused(5, 1, at="2026-01-01T00:00:00Z", retry=1)
        task = {"action": "maintain", "task": "schedule"}
        cfg = make_config(usage_limit={"resume": False})
        maintain(self.gh, task, cfg, workflow="n.yml", ref="main")
        self.assertEqual(self.gh.dispatches[-1]["inputs"], WAIT_INPUTS)
        self.assertTrue(enabled("resume", cfg))
        self.assertFalse(
            enabled(
                "resume", make_config(usage_limit={"resume": False}, retry={"wait_minutes": []})
            )
        )

    def test_a_pull_request_command_continues_the_issues_paused_go(self):
        self.gh.add_pull(6, 5)
        go = {"url": "https://x/runs/1", "command": "go", "status": "paused"}
        self.gh.comment(5, render_run(go, "Pull request #6: ⏸️ Paused."))
        self.paused(5, 2)  # a paused plan on the issue keeps its own record
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "3"}):
            progress.start(self.gh, decision("review", comment_id=None))
        first, second = self.gh.run_comments(5)
        self.assertEqual(first["run"]["status"], "continued")
        self.assertIn("Continued in pull request #6.", first["body"])
        self.assertEqual(second["run"]["status"], "paused")
        self.assertIn("resume", second["run"])


class ReactionTests(unittest.TestCase):
    def test_failed_reaction_is_reported(self):
        gh = GitHub(repository="acme/app", token="t")
        stderr = io.StringIO()
        with (
            mock.patch.object(gh, "request", side_effect=GitHubError(403, "denied")),
            redirect_stderr(stderr),
        ):
            gh.react(3)
        self.assertIn("could not add the eyes reaction", stderr.getvalue())
        self.assertIn("denied", stderr.getvalue())


class DispatchTests(unittest.TestCase):
    def test_dispatch_asks_for_the_run_only_when_needed(self):
        gh = GitHub(repository="acme/app", token="t")
        with mock.patch.object(gh, "request", return_value=None) as request:
            gh.dispatch("nexkit.yml", "main", {"command": "fix"})
            gh.dispatch("ci.yml", "main", {}, run_details=True)
        path = "/repos/acme/app/actions/workflows/{}/dispatches"
        self.assertEqual(
            request.call_args_list,
            [
                mock.call(
                    "POST", path.format("nexkit.yml"), {"ref": "main", "inputs": {"command": "fix"}}
                ),
                mock.call(
                    "POST",
                    path.format("ci.yml"),
                    {"ref": "main", "inputs": {}, "return_run_details": True},
                ),
            ],
        )


class UpToDateRuleTests(unittest.TestCase):
    def answers(self, rules, protection):
        """A client whose branch rules API returns `rules` and whose classic protection
        returns `protection`, or raises it when it is an error."""
        gh = GitHub(repository="acme/app", token="t")

        def request(method, path, body=None, params=None):
            if "/rules/branches/" in path:
                return rules if params.get("page") == 1 else []
            if isinstance(protection, Exception):
                raise protection
            return protection

        patch = mock.patch.object(gh, "request", side_effect=request)
        patch.start()
        self.addCleanup(patch.stop)
        return gh

    def test_a_ruleset_or_classic_protection_can_want_branches_up_to_date(self):
        strict = {"type": "required_status_checks"}
        strict["parameters"] = {"strict_required_status_checks_policy": True}
        loose = {"type": "required_status_checks", "parameters": {}}
        self.assertTrue(self.answers([strict], GitHubError(404, "")).wants_up_to_date("main"))
        self.assertTrue(self.answers([loose], {"strict": True}).wants_up_to_date("main"))
        self.assertFalse(self.answers([loose], {"strict": False}).wants_up_to_date("main"))
        # The Actions token may not read classic protection: the rule counts as off.
        for status in (403, 404):
            gh = self.answers([], GitHubError(status, "Resource not accessible"))
            self.assertFalse(gh.wants_up_to_date("main"))
        with self.assertRaises(GitHubError):
            self.answers([], GitHubError(500, "down")).wants_up_to_date("main")

    def test_required_checks_come_from_rulesets_and_classic_protection(self):
        rule = {"type": "required_status_checks"}
        rule["parameters"] = {"required_status_checks": [{"context": "e2e"}, {"context": ""}]}
        other = {"type": "pull_request", "parameters": {}}
        classic = {"contexts": ["ci/build"], "checks": [{"context": "lint", "app_id": 15368}]}
        gh = self.answers([rule, other], classic)
        self.assertEqual(gh.required_checks("main"), ({"e2e", "ci/build", "lint"}, True))
        # No classic protection adds no names; one the token may not read leaves some out.
        gh = self.answers([rule], GitHubError(404, "Branch not protected"))
        self.assertEqual(gh.required_checks("main"), ({"e2e"}, True))
        gh = self.answers([rule], GitHubError(403, "Resource not accessible by integration"))
        self.assertEqual(gh.required_checks("main"), ({"e2e"}, False))
        with self.assertRaises(GitHubError):
            self.answers([], GitHubError(500, "down")).required_checks("main")

    def test_commit_statuses_are_the_latest_of_each_context(self):
        gh = GitHub(repository="acme/app", token="t")
        found = {"state": "pending", "statuses": [{"context": "ci/build", "state": "pending"}]}
        with mock.patch.object(gh, "request", return_value=found) as request:
            self.assertEqual(gh.commit_statuses("abc"), found["statuses"])
        self.assertEqual(request.call_args.args[:2], ("GET", "/repos/acme/app/commits/abc/status"))


class RequiredContextTests(unittest.TestCase):
    def contexts(self, nodes, api_url=None):
        gh = GitHub(repository="acme/app", token="t", api_url=api_url)
        data = {
            "repository": {
                "pullRequest": {
                    "commits": {
                        "nodes": [
                            {
                                "commit": {
                                    "oid": "abc",
                                    "statusCheckRollup": {"contexts": {"nodes": nodes}},
                                }
                            }
                        ]
                    }
                }
            }
        }
        with mock.patch.object(gh, "request", return_value={"data": data}) as request:
            found = gh.required_contexts(6)
        return found, request.call_args

    def test_only_checks_github_requires_for_the_pull_request_count(self):
        run = {"__typename": "CheckRun", "name": "e2e", "isRequired": True}
        status = {"__typename": "StatusContext", "context": "ci/build", "isRequired": True}
        found, call = self.contexts(
            [
                {**run, "conclusion": "FAILURE"},
                {**run, "name": "unit", "conclusion": None},
                {**run, "name": "lint", "conclusion": "SUCCESS"},
                {**run, "name": "docs", "conclusion": "FAILURE", "isRequired": False},
                {**status, "state": "ERROR"},
                {**status, "context": "ci/deploy", "state": "EXPECTED"},
                {**status, "context": "ci/size", "state": "SUCCESS"},
            ]
        )
        states = {item["name"]: item["state"] for item in found}
        self.assertEqual(
            states,
            {
                "e2e": "failed",
                "unit": "pending",
                "lint": "passed",
                "ci/build": "failed",
                "ci/deploy": "pending",
                "ci/size": "passed",
            },
        )
        self.assertTrue(all(item["sha"] == "abc" for item in found))
        method, url, body = call.args
        self.assertEqual((method, url), ("POST", "https://api.github.com/graphql"))
        self.assertEqual(body["variables"], {"owner": "acme", "name": "app", "number": 6})

    def test_graphql_on_an_enterprise_server_and_its_errors(self):
        _, call = self.contexts([], api_url="https://ghe.example.com/api/v3")
        self.assertEqual(call.args[1], "https://ghe.example.com/api/graphql")
        gh = GitHub(repository="acme/app", token="t")
        errors = {"errors": [{"message": "Resource not accessible by integration"}]}
        with mock.patch.object(gh, "request", return_value=errors):
            with self.assertRaises(GitHubError) as raised:
                gh.required_contexts(6)
        self.assertIn("Resource not accessible", str(raised.exception))


class LatestClosedIssueTests(unittest.TestCase):
    def test_the_issue_that_closed_last_not_a_pull_request_or_the_latest_updated(self):
        gh = GitHub(repository="acme/app", token="t")
        found = [
            {"number": 4, "closed_at": "2026-10-20T00:00:00Z"},  # commented on since
            {"number": 9, "closed_at": "2026-10-24T00:00:00Z", "pull_request": {}},
            {"number": 5, "closed_at": "2026-10-22T00:00:00Z"},
        ]
        with mock.patch.object(gh, "request", return_value=found) as request:
            self.assertEqual(gh.latest_closed_issue(1)["number"], 5)
        params = request.call_args.kwargs["params"]
        self.assertEqual((params["state"], params["milestone"]), ("closed", "1"))
        with mock.patch.object(gh, "request", return_value=[]):
            self.assertIsNone(gh.latest_closed_issue(1))


class FitStateTests(unittest.TestCase):
    def failing(self, name, output, signature="FAIL x"):
        return {
            "name": name,
            "run": "make",
            "passed": False,
            "output": output,
            "signature": signature,
        }

    def test_a_state_that_fits_is_the_same_object(self):
        state = {**empty_state(5), "feedback": {"checks": [self.failing("e2e", "FAIL x")]}}
        self.assertIs(progress.fit_state(state), state)

    def test_blocking_findings_are_shortened_only_after_every_other_finding(self):
        review = {
            "findings": [
                {"severity": "suggestion", "file": "a.py", "line": 1, "body": "s" * 20_000},
                {"severity": "blocking", "file": "b.py", "line": 2, "body": "b" * 60_000},
            ]
        }
        state = {**empty_state(5), "feedback": {"review": review}}
        fitted = progress.fit_state(state)
        self.assertLessEqual(len(render_state(fitted)), progress.TEXT_LIMIT)
        suggestion, blocking = fitted["feedback"]["review"]["findings"]
        self.assertEqual(suggestion["body"], "s" * 300 + " […]")
        self.assertTrue(blocking["body"].endswith(" […]"))
        self.assertGreater(len(blocking["body"]), 40_000)
        self.assertEqual(len(state["feedback"]["review"]["findings"][1]["body"]), 60_000)

    def test_a_cut_output_keeps_its_end_and_its_failure_lines(self):
        output = "FAIL early one\nFAIL early two\n" + "x" * 70_000 + "\nend"
        state = {**empty_state(5), "feedback": {"checks": [self.failing("e2e", output)]}}
        [check] = progress.fit_state(state)["feedback"]["checks"]
        self.assertTrue(check["output_cut"])
        self.assertTrue(check["output"].endswith("x\nend"))
        self.assertEqual(check["failure_lines"], ["FAIL early one", "FAIL early two"])
        self.assertEqual(check["signature"], "FAIL x")

    def test_passed_checks_output_an_older_nexkit_recorded_goes_first(self):
        passed = [
            {"name": f"unit-{n}", "run": "make", "passed": True, "output": "ok\n" * 4_000}
            for n in range(1, 14)
        ]
        failing = self.failing("e2e", "FAIL x\n" + "y" * 10_000)
        blocking = {"severity": "blocking", "file": "b.py", "line": 2, "body": "b" * 1_500}
        feedback = {"checks": [*passed, failing], "review": {"findings": [blocking]}}
        state = {**empty_state(5), "feedback": feedback}
        fitted = progress.fit_state(state)
        self.assertLessEqual(len(render_state(fitted)), progress.TEXT_LIMIT)
        checks = fitted["feedback"]["checks"]
        for check in checks[:13]:
            self.assertEqual(check, {"name": check["name"], "run": "make", "passed": True})
        self.assertEqual(checks[13], failing)  # whole: nothing else had to go
        self.assertEqual(fitted["feedback"]["review"]["findings"], [blocking])
        self.assertEqual(len(state["feedback"]["checks"][0]["output"]), 12_000)

    def test_a_check_without_a_recorded_signature_keeps_its_output(self):
        # Saved by an older NexKit: shortening it would change how it compares.
        old = {"name": "e2e", "passed": False, "output": "x" * 70_000}
        state = {**empty_state(5), "feedback": {"checks": [old]}}
        self.assertEqual(progress.fit_state(state)["feedback"]["checks"][0], old)


if __name__ == "__main__":
    unittest.main()
