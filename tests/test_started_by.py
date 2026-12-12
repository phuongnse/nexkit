"""Every run comment says why the run started, under its heading (`progress.started_by`)."""

import ast
import os
import unittest
from pathlib import Path
from unittest import mock

from nexkit import autopilot, host, progress
from nexkit.publish import post_plan, revise_criteria
from nexkit.route import route
from nexkit.state import empty_state, latest_plan, render_run, render_state, run_comments
from tests.support import BOT_LOGIN, FakeGitHub, make_config
from tests.test_publish import PLAN
from tests.test_route import comment_event, ready_round, reported

ROOT = Path(__file__).resolve().parent.parent
RUN = "https://github.com/acme/app/actions/runs/77"
ENV = {"GITHUB_RUN_ID": "77", "GITHUB_REPOSITORY": "acme/app"}
STEP_FUNCTIONS = ("_step", "step", "_stored_step")


def start_calls(path):
    """(line, reason) of each call in the file at `path` that builds a `start` step: the
    argument that follows the constant `'start'`, or None when there is none."""
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name not in STEP_FUNCTIONS:
            continue
        for index, arg in enumerate(node.args):
            if isinstance(arg, ast.Constant) and arg.value == "start":
                reason = node.args[index + 1] if index + 1 < len(node.args) else None
                found.append((node.lineno, reason))
                break
    return found


class EveryStartGivesAReasonTests(unittest.TestCase):
    def test_every_call_that_builds_a_start_step_passes_a_reason(self):
        calls = [
            (path.name, line, reason)
            for path in (ROOT / "nexkit" / "autopilot.py", ROOT / "nexkit" / "host.py")
            for line, reason in start_calls(path)
        ]
        # A scan that finds nothing proves nothing.
        self.assertGreaterEqual(len(calls), 10)
        for name, line, reason in calls:
            with self.subTest(file=name, line=line):
                self.assertIsNotNone(reason, "a start step passes no reason")
                if isinstance(reason, ast.Constant):
                    self.assertTrue(str(reason.value).strip(), "a start step's reason is empty")

    def test_a_start_step_with_an_empty_reason_raises(self):
        issue = {"number": 5, "title": "Add a feature"}
        for reason in ("", "  ", None):
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                autopilot._step(issue, "start", reason, command="plan")
        self.assertEqual(autopilot._step(issue, "start", "why")["reason"], "why")
        # Only a start step shows a reason in a run comment.
        self.assertEqual(autopilot._step(issue, "active")["reason"], "")


class AutopilotReasonTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.dispatch_runs["nexkit.yml"] = RUN
        patch = mock.patch.dict(os.environ, ENV)
        patch.start()
        self.addCleanup(patch.stop)

    def started(self, reason, **extra):
        fields = {"command": "plan", "target": 5, "note": "", "basis": [0, 0], "remember": {}}
        step = autopilot._step(self.gh.issues[5], "start", reason, **{**fields, **extra})
        autopilot.start(self.gh, step, "nexkit.yml", "main")
        return step

    def comment(self, decision):
        decision = {"action": "plan", "issue": 5, "autopilot": True, **decision}
        decision["started_by"] = progress.started_by(self.gh, decision)
        progress.show_command(self.gh, decision, "running")
        [(comment, run)] = run_comments(self.gh.comments(5))
        return comment["body"], run

    def test_a_requirements_round_names_the_writer_and_links_the_change_in_its_two_lines(self):
        change = "https://github.com/acme/app/issues/6#issuecomment-31"
        reason = (
            "`@olivia` commented while pull request #6 is open, so a fix round carries the "
            "change on and revises the plan's criteria"
        )
        fields = {"command": "fix", "target": 6, "auto": "autopilot,requirements"}
        self.started(reason, cause=change, writer="olivia", **fields)
        post_plan(self.gh, 5, {**PLAN, "acceptance_criteria": ["A name has at most 100."]})
        decision = {
            "action": "fix",
            "issue": 5,
            "pr": 6,
            "note": "`@olivia` commented: allow 200.",
            "autopilot": True,
            "requirements": True,
            "actor": BOT_LOGIN,
        }
        line = progress.started_by(self.gh, decision)
        self.assertEqual(line, f"autopilot started it: {reason} ([what caused it]({change}))")
        output = {"status": "done", "acceptance_criteria": ["A name has at most 200."]}
        self.assertTrue(revise_criteria(self.gh, decision, {"status": "done", "output": output}))
        body = latest_plan(self.gh.comments(5))["body"]
        # The writer, not the App that dispatched the round, and the writer's change.
        self.assertIn(f"`@olivia`'s [change]({change}): 1 changed.*", body)
        self.assertNotIn(BOT_LOGIN, body)

    def test_a_rewritten_parts_plan_says_the_parent_changed_names_the_writer_and_links_the_change(
        self,
    ):
        change = "https://github.com/acme/app/issues/6#issuecomment-31"
        edit = {
            "name": "part-change-40",
            "at": "2026-01-02T00:00:00Z",
            "login": "alice",
            "what": "part",
            "parent": 6,
            "cause": change,
            "url": "https://github.com/acme/app/issues/5#issuecomment-40",
            "comment": 40,
            "fields": ["title", "text"],
            "before": None,
            "after": None,
        }
        reason = host.edit_reason(edit)
        self.started(reason, cause=host._change_link(self.gh, 5, edit), writer="alice")
        decision = {"action": "plan", "issue": 5, "autopilot": True, "actor": BOT_LOGIN}
        line = progress.started_by(self.gh, decision)
        self.assertEqual(line, f"autopilot started it: {reason} ([what caused it]({change}))")
        for expected in ("#6 changed, so this part changed", "`@alice`", "title and text"):
            self.assertIn(expected, line)
        # A change that is not on this repository's page links the part's own comment instead.
        edit["cause"] = "https://example.com/elsewhere"
        self.assertEqual(host._change_link(self.gh, 5, edit), edit["url"])

    def chained_edit(self, **fields):
        """The App's comment on part 8 of 6, a part of 5, which a writer changed."""
        base = "https://github.com/acme/app/issues"
        return {
            "name": "part-change-41",
            "at": "2026-01-02T00:00:00Z",
            "login": "alice",
            "what": "part",
            "issue": 8,
            "parent": 6,
            "cause": f"{base}/6#issuecomment-40",
            "chain": [{"issue": 5, "link": f"{base}/5#issuecomment-31"}],
            "url": f"{base}/8#issuecomment-41",
            "comment": 41,
            "fields": ["text"],
            "before": None,
            "after": None,
            **fields,
        }

    def test_a_part_two_levels_down_names_the_chain_with_a_link_for_each_step(self):
        base = "https://github.com/acme/app/issues"
        edit = self.chained_edit()
        reason = host.edit_reason(edit, self.gh)
        self.assertEqual(
            reason,
            f"[#5 changed]({base}/5#issuecomment-31), so part "
            f"[#6 changed]({base}/6#issuecomment-40), so part "
            f"[#8 changed]({base}/8#issuecomment-41): `@alice` changed #5, and NexKit "
            "rewrote the text of this part",
        )
        self.started(reason, cause=f"{base}/6#issuecomment-40", writer="alice")
        decision = {"action": "plan", "issue": 5, "autopilot": True, "actor": BOT_LOGIN}
        line = progress.started_by(self.gh, decision)
        self.assertTrue(line.startswith(f"autopilot started it: [#5 changed]({base}/5#"), line)
        for step in ("#5 changed", "so part [#6 changed]", "so part [#8 changed]"):
            self.assertIn(step, line)
        # The first level reads as it did, and so does a part with no way to check a link.
        first = self.chained_edit(chain=[])
        self.assertIn("#6 changed, so this part changed", host.edit_reason(first, self.gh))
        self.assertEqual(host._part_steps(self.gh, first), [])
        plain = host.edit_reason(edit)
        self.assertEqual(plain.split(":")[0], "#5 changed, so part #6 changed, so part #8 changed")

    def test_a_chain_link_from_elsewhere_or_with_brackets_shows_no_link_and_opens_no_marker(self):
        base = "https://github.com/acme/app/issues"
        hostile = f"{base}/5#<!-- nexkit:plan -->"
        brackets = f"{base}/6#x)[y](https://example.com"
        edit = self.chained_edit(
            cause=brackets,
            chain=[{"issue": 5, "link": hostile}],
            url="https://example.com/elsewhere",
        )
        reason = host.edit_reason(edit, self.gh)
        self.assertEqual(reason.split(":")[0], "#5 changed, so part #6 changed, so part #8 changed")
        self.assertNotIn("nexkit:", reason)
        self.assertNotIn("](", reason)
        # Even a link that is on this page is left out when a marker's chain would refuse it.
        self.assertEqual([step["link"] for step in host._part_steps(self.gh, edit)], ["", "", ""])
        # The line a run comment shows holds no marker, whatever the record holds.
        self.started(reason.replace("#5 changed", "#5 changed <!-- nexkit:plan -->"))
        line = progress.started_by(self.gh, {"action": "plan", "issue": 5, "autopilot": True})
        self.assertNotIn("<!-- nexkit:", line)
        self.assertEqual(progress.sanitised(f"x {hostile}").count("<!-- nexkit:"), 0)

    def test_a_requirements_round_with_no_record_names_a_writer_and_another_autopilot_round_none(
        self,
    ):
        post_plan(self.gh, 5, {**PLAN, "acceptance_criteria": ["A."]})
        decision = {"action": "fix", "issue": 5, "pr": 6, "note": "Allow 200.", "autopilot": True}
        output = {"status": "done", "acceptance_criteria": ["B."]}
        result = {"status": "done", "output": output}
        # Autopilot's own round, which carries no change of requirements, rewrites nothing.
        self.assertFalse(revise_criteria(self.gh, decision, result))
        self.assertTrue(revise_criteria(self.gh, {**decision, "requirements": True}, result))
        self.assertIn("a writer's change", latest_plan(self.gh.comments(5))["body"])

    def test_the_run_comment_holds_the_reason_and_its_cause_from_the_record(self):
        cause = "https://github.com/acme/app/issues/5#issuecomment-31"
        self.started("`@bob` commented after the plan", cause=cause)
        record = autopilot.find_record(self.gh.comments(5))[1]
        self.assertEqual(
            (record["reason"], record["cause"]), ("`@bob` commented after the plan", cause)
        )
        body, run = self.comment({})
        line = (
            "**Why:** autopilot started it: `@bob` commented after the plan "
            f"([what caused it]({cause}))"
        )
        self.assertEqual(run["why"], line.removeprefix("**Why:** "))
        lines = body.splitlines()
        self.assertEqual(lines[0], "### NexKit `/nexkit plan` (autopilot)")
        self.assertEqual(lines[2], line)
        self.assertIn("[running]", lines[4])

    def test_the_reason_of_a_plan_that_an_edit_started_names_the_editor_and_links_the_issue(self):
        cause = "https://github.com/acme/app/issues/5"
        self.started("`@alice` edited the issue after the plan", cause=cause)
        body, run = self.comment({})
        reason = "`@alice` edited the issue after the plan"
        line = f"autopilot started it: {reason} ([what caused it]({cause}))"
        self.assertEqual(run["why"], line)
        self.assertIn(line, body)

    def test_the_reason_of_a_plan_that_a_comment_edit_started_names_the_author_and_links_it(self):
        cause = "https://github.com/acme/app/issues/5#issuecomment-31"
        self.started("`@alice` edited their comment after the plan", cause=cause)
        body, run = self.comment({})
        reason = "`@alice` edited their comment after the plan"
        line = f"autopilot started it: {reason} ([what caused it]({cause}))"
        self.assertEqual(run["why"], line)
        self.assertIn(line, body)

    def test_a_step_without_a_cause_links_the_run_comment_it_followed_or_the_issue(self):
        self.started("the plan needs nobody", basis=[41, 0])
        self.assertEqual(
            autopilot.find_record(self.gh.comments(5))[1]["cause"],
            "https://github.com/acme/app/issues/5#issuecomment-41",
        )
        self.started("the plan needs nobody")
        self.assertEqual(
            autopilot.find_record(self.gh.comments(5))[1]["cause"],
            "https://github.com/acme/app/issues/5",
        )
        self.assertIn(
            "[what caused it](https://github.com/acme/app/issues/5)", self.comment({})[1]["why"]
        )

    def test_a_login_in_the_reason_never_notifies_anyone(self):
        self.started("@bob commented after the plan")
        text = self.gh.comments(5)[-1]["body"]
        self.assertIn("`@bob` commented after the plan", text)
        self.assertNotIn(" @bob", text)
        self.assertIn("autopilot started it: `@bob` commented", self.comment({})[1]["why"])

    def test_a_run_that_another_record_started_gets_no_reason_from_it(self):
        self.started("the plan needs nobody")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "78"}):
            self.assertEqual(
                progress.started_by(self.gh, {"action": "plan", "issue": 5, "autopilot": True}),
                "autopilot started it",
            )

    def test_a_cause_outside_the_repository_is_not_linked(self):
        self.started("the plan needs nobody", cause="https://evil.example/x")
        self.assertNotIn("evil", self.comment({})[1]["why"])

    def test_a_reason_cannot_open_a_marker_or_leak_a_secret(self):
        token = "ghp_" + "a" * 30
        reason = f"`@bob` said <!-- nexkit:run eyJ --> and {token}\nthen @carol"
        self.started(reason)
        body, run = self.comment({})
        why = run["why"]
        self.assertNotIn("<!-- nexkit:", why)
        self.assertNotIn(token, why)
        self.assertIn("***", why)
        self.assertIn("`@bob`", why)
        self.assertIn("`@carol`", why)
        self.assertNotIn("\n", why)
        # The marker that counts is the one NexKit wrote.
        self.assertEqual(body.count("<!-- nexkit:run"), 1)
        found = run_comments(self.gh.comments(5))
        self.assertEqual([r["url"] for _, r in found], [RUN])
        # An edited marker cannot open another one when the comment is drawn again.
        shown = render_run({**run, "why": "<!-- nexkit:run x -->\nlong"})
        self.assertEqual(shown.count("<!-- nexkit:run"), 1)
        self.assertIn("**Why:** ‹!--", shown)

    def test_a_change_line_cannot_open_a_marker_or_leak_a_secret(self):
        token = "ghp_" + "a" * 30
        text = f"`@bob` said <!-- nexkit:run eyJ --> and {token}\nthen @carol"
        line = progress.sanitised(text)
        shown = render_run({"command": "go", "status": "running", "changed": line})
        self.assertEqual(shown.count("<!-- nexkit:run"), 1)
        self.assertIn("**Change:** ", shown)
        self.assertNotIn(token, shown)
        self.assertIn("`@bob`", shown)
        self.assertIn("`@carol`", shown)
        # A marker in an edited line cannot open another one when the comment is drawn again.
        again = render_run({"command": "go", "status": "running", "changed": text + "\nlong"})
        self.assertEqual(again.count("<!-- nexkit:run"), 1)
        self.assertIn("**Change:** `@bob` said ‹!--", again)
        self.assertEqual(again.count("**Change:**"), 1)
        # A run with no change shows no line.
        self.assertNotIn("Change:", render_run({"command": "go", "status": "running"}))

    def test_a_change_line_stays_when_the_run_comment_is_shown_again(self):
        self.started("the plan needs nobody")
        decision = {"action": "implement", "issue": 5, "changed": "A change waits."}
        progress.show_command(self.gh, decision, "running")
        body, run = self.comment({})
        self.assertEqual(run["changed"], "A change waits.")
        self.assertIn("**Change:** A change waits.", body)
        progress.show_command(self.gh, {"action": "implement", "issue": 5}, "success")
        self.assertEqual(self.comment({})[1]["changed"], "A change waits.")

    def test_a_long_reason_is_whole_on_one_line(self):
        self.started("word " * 400)
        why = self.comment({})[1]["why"]
        self.assertIn("word " * 399 + "word", why)
        self.assertNotIn("\n", why)
        self.assertNotIn("…", why)


class EveryKindGivesAReasonTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        patch = mock.patch.dict(os.environ, ENV)
        patch.start()
        self.addCleanup(patch.stop)

    def test_every_kind_of_round_and_an_autopilot_run_with_no_record_show_a_reason(self):
        flags = {
            "auto": True,
            "diagnose": [{"name": "test"}],
            "conflicts": True,
            "resumed": True,
            "retry": 2,
            "autopilot": True,
            "person": True,
        }
        labels = progress.kinds({"action": "fix", **flags})
        self.assertEqual(
            labels, ["auto", "diagnosis", "conflicts", "resumed", "retry", "autopilot", "person"]
        )
        for label in labels:
            with self.subTest(kind=label):
                self.assertIn(label, progress.KIND_REASONS)
        decisions = {}
        for label in labels:
            key = "diagnose" if label == "diagnosis" else label
            decisions[label] = {"action": "fix", "issue": 5, key: flags[key]}
        for kind, decision in {**decisions, **self.automatic_reviews()}.items():
            with self.subTest(kind=kind):
                run = {"url": RUN, "command": "fix", "status": "running"}
                why = progress.started_by(self.gh, decision)
                self.assertTrue(why)
                self.assertNotIn("\n", why)
                lines = render_run({**run, "why": why}).splitlines()
                self.assertEqual(lines[2], f"**Why:** {why}")
                # The same on a round's comment.
                row = {**run, "round": 3, "trigger": "fix"}
                self.assertEqual(render_run({**row, "why": why}).splitlines()[2], f"**Why:** {why}")
        # A run with no reason at all still has the line.
        self.assertTrue(progress.started_by(self.gh, {"action": "plan", "issue": 5}))
        none = progress.started_by(self.gh, {"action": "fix", "issue": 5, "autopilot": True})
        self.assertEqual(none, "autopilot started it")

    def automatic_reviews(self):
        """The decisions that `route` builds from the dispatch inputs of the reviews that NexKit
        starts itself: after a branch update, with an approval to carry over and without, and
        after a moved head or a round that found nothing to merge."""
        gh, cfg = FakeGitHub(), make_config()
        gh.add_issue(5)
        gh.add_pull(9, 5, head_sha="e" * 40)
        reported(gh, cfg, 9, "e" * 40)
        event = {"sender": {"login": BOT_LOGIN}}
        found = {}
        for name, auto, approved in (
            ("carry", "true,carry", True),
            ("carry without an approval", "true,carry", False),
            ("review", "true", False),
        ):
            state = empty_state(5)
            if approved:
                state["last_review"] = {
                    "round": 1,
                    "head": "a" * 40,
                    "verdict": "approve",
                    "findings": [],
                }
            gh.comment(9, render_state(state))
            ready_round(gh, cfg, 9)
            inputs = {"command": "review", "number": "9", "note": "", "auto": auto}
            found[name] = route(gh, "workflow_dispatch", event, inputs, cfg=cfg)
        self.assertEqual(found["carry"]["carry_from"], "a" * 40)
        self.assertNotIn("carry_from", found["review"])
        return found

    def test_an_automatic_review_is_no_fix_round(self):
        for name, decision in self.automatic_reviews().items():
            with self.subTest(name=name):
                self.assertTrue(decision["auto"])
                why = progress.started_by(self.gh, decision)
                self.assertNotIn("fix round", why)
                self.assertIn("review", why)
        found = self.automatic_reviews()
        self.assertEqual(
            progress.started_by(self.gh, found["carry"]), progress.KIND_REASONS["carry"]
        )

    def test_a_run_comment_of_an_older_nexkit_has_no_line(self):
        run = {"url": RUN, "command": "plan", "status": "running"}
        self.assertEqual(
            render_run(run).splitlines()[:3],
            ["### NexKit `/nexkit plan`", "", "⏳ [running](" + RUN + ")"],
        )

    def test_the_round_of_an_automatic_kind_says_its_kind(self):
        for flag, text in (
            ("conflicts", "base branch"),
            ("resumed", "usage limit"),
            ("retry", "transient error"),
        ):
            with self.subTest(flag=flag):
                why = progress.started_by(
                    self.gh, {"action": "fix", "issue": 5, "auto": True, flag: True}
                )
                self.assertIn(text, why)


class PersonsCommandTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.cfg = make_config()
        patch = mock.patch.dict(os.environ, ENV)
        patch.start()
        self.addCleanup(patch.stop)

    def event(self, number, body, on_pull=False, login="alice"):
        event = comment_event(number, body, login=login, on_pull=on_pull)
        url = f"https://github.com/acme/app/issues/{number}#issuecomment-7"
        event["comment"]["html_url"] = url
        return event, url

    def test_a_writers_plan_comment_names_the_writer_and_links_the_comment(self):
        event, url = self.event(5, "/nexkit plan")
        decision = route(self.gh, "issue_comment", event, cfg=self.cfg)
        self.assertEqual(decision["action"], "plan")
        self.assertEqual(
            progress.started_by(self.gh, decision), f"`@alice` posted [`/nexkit plan`]({url})"
        )

    def test_a_writers_fix_comment_on_a_pull_request_does_the_same(self):
        self.gh.add_pull(6, 5)
        ready_round(self.gh, self.cfg, 6)
        event, url = self.event(6, "/nexkit fix rename it", on_pull=True)
        decision = route(self.gh, "issue_comment", event, cfg=self.cfg)
        self.assertEqual(decision["action"], "fix")
        why = progress.started_by(self.gh, decision)
        self.assertEqual(why, f"`@alice` posted [`/nexkit fix`]({url})")
        # The round comment of the pull request shows it under its heading.
        decision["started_by"] = why
        comment_id, row = progress.find_round([], decision)
        self.assertEqual(row["why"], why)
        self.assertEqual(
            render_run({**row, "status": "running"}).splitlines()[2], f"**Why:** {why}"
        )

    def test_a_rounds_change_line_shows_under_its_reason_and_stays_when_it_is_saved_again(self):
        decision = {"action": "fix", "issue": 5, "pr": 6, "started_by": "A reason"}
        decision["changed"] = progress.sanitised("`@bob` commented <!-- nexkit:run x --> @carol")
        _, row = progress.find_round([], decision)
        self.assertEqual(row["changed"], decision["changed"])
        lines = render_run({**row, "status": "running"}).splitlines()
        self.assertEqual(lines[2], "**Why:** A reason")
        self.assertTrue(lines[4].startswith("**Change:** `@bob` commented ‹!--"), lines[4])
        self.assertEqual(lines[5], "")
        self.assertEqual(render_run({**row, "status": "running"}).count("<!-- nexkit:run"), 1)
        # A round with no change shows no line.
        _, plain = progress.find_round([], {"action": "fix", "issue": 5, "pr": 6})
        self.assertNotIn("Change:", render_run({**plain, "status": "running"}))

    def test_a_request_for_changes_names_the_reviewer_and_links_the_review(self):
        decision = {
            "action": "fix",
            "issue": 5,
            "actor": "bob",
            "review_url": "https://github.com/acme/app/pull/6#pullrequestreview-9",
        }
        self.assertEqual(
            progress.started_by(self.gh, decision),
            "`@bob` asked for changes in [a review](https://github.com/acme/app/pull/6#pullrequestreview-9)",
        )

    def test_a_dispatch_from_the_actions_tab_names_the_person(self):
        decision = {"action": "implement", "issue": 5, "actor": "bob"}
        self.assertEqual(
            progress.started_by(self.gh, decision),
            "`@bob` started `/nexkit go` from the Actions tab",
        )

    def test_a_link_to_another_server_is_left_out(self):
        decision = {
            "action": "plan",
            "issue": 5,
            "actor": "bob",
            "comment_id": 1,
            "comment_url": "https://evil.example/x",
        }
        self.assertEqual(progress.started_by(self.gh, decision), "`@bob` posted `/nexkit plan`")

    def test_a_run_comment_posted_by_show_command_carries_the_line_through_its_end(self):
        decision = {"action": "plan", "issue": 5, "actor": "bob", "comment_id": 1}
        decision["started_by"] = progress.started_by(self.gh, decision)
        progress.show_command(self.gh, decision, "running")
        # `report` shows the outcome from a decision that may no longer hold the line.
        progress.show_command(self.gh, {"action": "plan", "issue": 5}, "success", "Done.")
        [(comment, run)] = run_comments(self.gh.comments(5))
        self.assertEqual(run["why"], "`@bob` posted `/nexkit plan`")
        self.assertEqual(comment["body"].splitlines()[2], "**Why:** `@bob` posted `/nexkit plan`")


if __name__ == "__main__":
    unittest.main()
