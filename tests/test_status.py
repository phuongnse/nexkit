import ast
import contextlib
import inspect
import io
import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from nexkit import autopilot, cli, host, item_state, protocol, report, scaffold, status
from nexkit.config import CONFIG_PATH
from nexkit.github import GitHubError
from nexkit.state import PLAN_MARKER, profile_record, render_run
from nexkit.status import collect, render
from nexkit.usage import iso, shown
from tests import reasons
from tests.support import APP, BOT_LOGIN, CLAUDE, FakeGitHub, make_config, store_fields


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        for number in (1, 2, 3, 4, 5, 7, 27):
            self.gh.add_issue(number, title=f"Issue {number}")

    def command(self, number, command, status, **run):
        url = f"https://x/runs/{number}{command}"
        self.gh.comment(
            number, render_run({"url": url, "command": command, "status": status, **run})
        )

    def round(self, number, n, status="success", **run):
        row = {
            "round": n,
            "trigger": "fix",
            "url": f"https://x/runs/{number}/{n}",
            "status": status,
        }
        self.gh.comment(number, render_run({**row, **run}))

    def stored(self, number, attention=None, **fields):
        """Store the state of issue `number` as the engine leaves it, with `attention` and
        `fields` over the first state, or over the state stored before. It has no waits unless
        `fields` gives some."""
        found = item_state.read(self.gh, number)
        doc = found[1] or host.created_state(self.gh, make_config(), number)
        stored = {**doc, "waits": [], **fields, "attention": attention}
        if found[1]:
            stored["revision"] = found[1]["revision"] + 1
        self.assertTrue(item_state.write(self.gh, number, stored, found))
        return stored

    def stored_doc(self, number):
        return item_state.read(self.gh, number)[1]

    def merged(self, number, issue, at, by="nexkit-acme[bot]"):
        self.gh.add_pull(number, issue, state="closed")
        self.gh.pulls[number].update(merged_at=at, merged_by={"login": by}, title=f"PR {number}")

    def test_lists_issues_pull_requests_merges_and_what_needs_a_person(self):
        self.command(1, "plan", "running")
        record = profile_record({"profile": "hard", "chosen_by": "triage"})
        self.gh.comment(2, f"{PLAN_MARKER}\n{record}\n## Plan\n\nDo it.")
        self.command(2, "plan", "success", outcome="planned", attention="the plan has questions")
        self.command(3, "go", "running")
        self.command(
            4, "go", "failure", outcome="agent_error", attention="the run stopped on an error"
        )
        self.command(5, "go", "success", outcome="implemented")
        # `/nexkit go` paused at its pull request's review, which carries on there.
        self.command(7, "go", "continued", outcome="paused", attention="usage limit")
        self.gh.add_pull(18, 7)
        self.round(18, 1, status="continued", outcome="paused")
        self.command(27, "plan", "continued", outcome="paused")  # resumed, not started yet
        self.gh.add_pull(6, 5)
        self.round(
            6, 1, outcome="ready", attention="the pull request is ready for a human decision"
        )
        # Each state and what waits for a person come from the stored states alone.
        ask = {"reason": "question", "text": "The plan has questions.", "ref": None}
        crashed = {"reason": "failed", "text": "The run stopped on an error.", "ref": None}
        self.stored(1, state="planning")
        self.stored(2, ask, state="awaitingApproval")
        self.stored(3, state="working")
        self.stored(4, crashed, state="failed")
        self.stored(
            5, {"reason": "accept", "text": "The change passed.", "ref": None}, state="ready"
        )
        self.stored(7, state="fixing")
        self.stored(27, state="planning")
        for number in (9, 11, 13, 15, 17):
            self.gh.add_issue(number, title=f"Issue {number}")
        self.gh.add_pull(8, 9)
        self.gh.pulls[8]["mergeable"] = False
        self.round(8, 1, outcome="needs_human", attention="checks or review still need attention")
        self.stored(9, state="fixing")
        self.gh.add_pull(10, 11)
        self.round(10, 2, status="running")
        self.stored(11, state="checking")
        self.gh.add_pull(12, 13)
        at = "2026-10-11T04:40:00Z"
        self.round(12, 1, status="paused", outcome="paused", resume={"at": at})
        wait = {"id": "w1", "for": "usageLimit", "until": at, "on": None}
        self.stored(13, state="fixing", waits=[wait])
        self.gh.add_pull(14, 15)
        self.round(14, 1, checks="passed", verdict="approve")  # before outcomes were recorded
        self.gh.add_pull(16, 17)
        self.round(16, 1, outcome="ready")
        self.round(16, 2, outcome="up_to_date")
        self.stored(17, state="reviewing", hold=True)
        self.gh.add_pull(30, 31, branch="feature/x")

        self.merged(20, 21, "2026-10-10T08:00:00Z")
        self.round(20, 1, outcome="merged", after_merge=[{"workflow": "ci.yml", "run_id": 1}])
        self.gh.runs[1] = {"status": "completed", "conclusion": "success"}
        self.merged(22, 23, "2026-10-10T09:00:00Z", by="alice")
        self.merged(24, 25, "2026-10-09T08:00:00Z")
        self.merged(26, 28, "2026-10-08T08:00:00Z")  # the engine did not store it as accepted
        for number in (21, 23, 25):
            self.gh.add_issue(number, title=f"Issue {number}")
            self.stored(number, state="accepted")
        self.gh.add_issue(28, title="Issue 28")
        self.stored(28, state="ready")

        data = collect(self.gh, make_config(), workers=2)
        issues = {i["number"]: i for i in data["issues"]}
        self.assertEqual(
            {n: i["state"] for n, i in issues.items()},
            {
                1: "planning",
                2: "awaitingApproval",
                3: "working",
                4: "failed",
                5: "ready",
                7: "fixing",
                27: "planning",
            },
        )
        self.assertEqual(issues[2]["plan"]["profile"], "hard")
        self.assertEqual(issues[5]["pull"], 6)
        pulls = {p["number"]: p for p in data["pull_requests"]}
        self.assertEqual(
            {n: p["state"] for n, p in pulls.items()},
            {
                6: "ready",
                8: "fixing",
                10: "checking",
                12: "fixing",
                14: None,
                16: "reviewing",
                18: "fixing",
            },
        )
        self.assertEqual([n for n, p in pulls.items() if p["conflicting"]], [8])
        self.assertEqual(pulls[10]["round"], 2)
        self.assertEqual(pulls[12]["waits"], [{"for": "usageLimit", "until": at, "on": None}])
        self.assertTrue(pulls[16]["hold"])
        self.assertEqual(pulls[6]["link"], self.gh.comments(6)[-1]["html_url"])
        self.assertEqual(
            [(m["number"], m["workflows"]) for m in data["recent_merges"]],
            [(20, [{"workflow": "ci.yml", "url": None, "state": "success"}]), (24, [])],
        )
        self.assertEqual(
            [(n["number"], n["kind"], n["reason"]) for n in data["needs_person"]],
            [
                (2, "issue", autopilot.QUESTIONS_REASON),
                (4, "issue", host.attention_words(crashed, self.stored_doc(4))),
                (
                    6,
                    "pull_request",
                    host.attention_words(
                        {"reason": "accept", "text": "The change passed.", "ref": None},
                        self.stored_doc(5),
                        pull=6,
                        base="main",
                    ),
                ),
            ],
        )
        # A pull request whose round comment says something and whose state says nothing is
        # not listed, and the entry of an issue with a pull request goes on the pull request.
        self.assertIn("attention", pulls[6])
        self.assertNotIn("attention", pulls[14])
        self.assertNotIn("attention", issues[5])
        text = render(data, now=datetime(2026, 10, 11, 4, 0, tzinfo=UTC))
        self.assertIn("#2     awaitingApproval Issue 2 (profile hard)", text)
        self.assertIn("#5     ready            Issue 5 (#6)", text)
        self.assertIn("#10    checking", text)
        self.assertIn("round 2 (fix)", text)
        self.assertIn(f"resumes after {at}", text)
        self.assertIn("held by a label", text)
        self.assertIn("conflicts with its base branch", text)
        self.assertIn("#14    no state", text)
        self.assertIn("[ci.yml: success]", text)
        self.assertTrue(text.rstrip().endswith(data["needs_person"][-1]["reason"].split("\n")[-1]))

    def test_the_stored_state_decides_whatever_the_round_comments_say(self):
        self.command(5, "go", "success", outcome="implemented")
        self.gh.add_pull(6, 5)
        self.round(6, 1, outcome="merged", status="failure")
        self.stored(5, state="fixing")
        data = collect(self.gh, make_config(), workers=1)
        [issue] = [i for i in data["issues"] if i["number"] == 5]
        [pull] = data["pull_requests"]
        self.assertEqual((issue["state"], pull["state"]), ("fixing", "fixing"))
        self.assertEqual(issue["pull"], 6)
        self.assertEqual(data["needs_person"], [])
        self.assertIn("#6     fixing", render(data))

    def test_an_issue_with_a_run_comment_and_no_state_comment_has_no_state(self):
        self.command(4, "go", "failure", outcome="agent_error", attention="the run crashed")
        data = collect(self.gh, make_config(), workers=1)
        [issue] = data["issues"]
        self.assertEqual((issue["state"], issue["hold"], issue["waits"]), (None, False, []))
        self.assertIn("#4     no state         Issue 4", render(data))
        self.assertEqual(data["needs_person"], [])

    def test_a_time_wait_is_shown_with_its_time_and_needs_nobody(self):
        at = iso(datetime.now(UTC) + timedelta(minutes=30))
        go = {"command": "go", "number": 3, "auto": "retry:2", "at": at, "retry": 2}
        self.command(3, "go", "paused", outcome="retry_waiting", resume=go)
        self.gh.add_pull(8, 9)
        self.gh.add_issue(9, title="Issue 9")
        resume = {"command": "review", "number": 8, "auto": "retry", "at": at, "retry": 1}
        self.round(8, 1, status="paused", outcome="retry_waiting", resume=resume)
        wait = {"id": "w1", "for": "time", "until": at, "on": None}
        self.stored(3, state="fixing", waits=[wait])
        self.stored(9, state="fixing", waits=[wait])
        cfg = make_config(autopilot={"enabled": True, "scope": None})
        data = collect(self.gh, cfg, workers=1)
        [issue] = [i for i in data["issues"] if i["number"] == 3]
        self.assertEqual(issue["waits"], [{"for": "time", "until": at, "on": None}])
        [pull] = data["pull_requests"]
        self.assertEqual(pull["waits"], issue["waits"])
        self.assertEqual(data["needs_person"], [])
        [step] = [s for s in data["autopilot"]["issues"] if s["number"] == 3]
        self.assertEqual(step["state"], "active")
        self.assertEqual(
            step["reason"], f"`/nexkit go` runs again after {shown(at)}, after a transient error"
        )
        text = render(data)
        self.assertIn(f"#3     fixing           Issue 3 (runs again after {at})", text)
        self.assertIn(f"round 1 (fix), runs again after {at}", text)
        # Long past its time with no run started, it waits for a person.
        late = iso(datetime.now(UTC) - timedelta(hours=7))
        self.command(3, "go", "paused", outcome="retry_waiting", resume={**go, "at": late})
        data = collect(self.gh, cfg, workers=1)
        [need] = [n for n in data["needs_person"] if n["number"] == 3]
        self.assertIn("check that NexKit's workflow has its `schedule` trigger", need["reason"])
        self.assertIn("and no run started it", need["reason"])

    def test_each_kind_of_wait_is_shown_in_words(self):
        at = "2026-10-11T04:40:00Z"
        waits = [
            {"id": "w1", "for": "usageLimit", "until": at, "on": None},
            {"id": "w2", "for": "githubLimit", "until": at, "on": None},
            {"id": "w3", "for": "baseFailure", "until": None, "on": "44"},
            {"id": "w4", "for": "blocker", "until": None, "on": "45"},
            {"id": "w5", "for": "parts", "until": None, "on": None},
            {"id": "w6", "for": "requiredChecks", "until": at, "on": None},
            {"id": "w7", "for": "start", "until": None, "on": None},
        ]
        self.command(3, "go", "success", outcome="implemented")
        self.stored(3, state="fixing", waits=waits)
        data = collect(self.gh, make_config(), workers=1)
        text = render(data, now=datetime(2026, 10, 11, 4, 0, tzinfo=UTC))
        for said in (
            f"resumes after {at}",
            f"waits for GitHub's rate limit until {at}",
            "waits for #44",
            "waits for #45",
            "waits for its parts",
            f"waits for required checks until {at}",
            "waits to start",
        ):
            self.assertIn(said, text)

    def test_a_wait_whose_end_has_passed_is_due_since_then_never_runs_again_after(self):
        at = "2026-10-11T04:40:00Z"
        waits = [
            {"id": "w1", "for": "time", "until": at, "on": None},
            {"id": "w2", "for": "usageLimit", "until": at, "on": None},
            {"id": "w3", "for": "githubLimit", "until": at, "on": None},
        ]
        self.command(3, "go", "success", outcome="implemented")
        self.stored(3, state="fixing", waits=waits)
        data = collect(self.gh, make_config(), workers=1)
        before = render(data, now=datetime(2026, 10, 11, 4, 39, tzinfo=UTC))
        self.assertIn(f"runs again after {at}", before)
        self.assertNotIn("due since", before)
        for now in (
            datetime(2026, 10, 11, 4, 40, tzinfo=UTC),
            datetime(2026, 10, 11, 9, 0, tzinfo=UTC),
        ):
            text = render(data, now=now)
            self.assertIn(f"due since {at}", text)
            self.assertNotIn("runs again after", text)
            self.assertNotIn("resumes after", text)
            self.assertNotIn("until " + at, text)

    def test_status_reads_no_outcome_of_a_round_comment(self):
        tree = ast.parse(inspect.getsource(status))
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
                self.assertNotEqual(node.slice.value, "outcome", f"line {node.lineno}")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant):
                    self.assertNotEqual(node.args[0].value, "outcome", f"line {node.lineno}")

    def test_a_conflicting_pull_request_keeps_its_state_and_gets_the_conflicting_flag(self):
        self.gh.add_issue(9, title="Issue 9")
        self.gh.add_pull(8, 9)
        self.gh.pulls[8]["mergeable"] = False
        self.round(8, 1, outcome="needs_human")
        self.stored(9, state="fixing")
        data = collect(self.gh, make_config(conflicts={"auto_resolve": True}), workers=1)
        [pull] = data["pull_requests"]
        self.assertEqual((pull["state"], pull["conflicting"]), ("fixing", True))
        self.assertEqual(data["needs_person"], [])

    def test_a_pull_request_whose_issue_closed_shows_the_stored_state(self):
        self.gh.add_issue(9, title="Issue 9")
        self.gh.add_pull(8, 9)
        reason = (
            "the issue closed before NexKit merged its pull request; merge or close it yourself"
        )
        self.round(8, 1, outcome="merge_issue_closed", attention=reason)
        self.stored(9, state="ready")
        data = collect(self.gh, make_config(merge={"auto": True}), workers=1)
        self.assertEqual(data["pull_requests"][0]["state"], "ready")
        # The round's own text is no reason: only the stored state names one.
        self.assertEqual(data["needs_person"], [])
        # Release 6.3.0 gave this outcome to a pull request a person merged first.
        self.merged(8, 9, "2026-11-07T07:45:41Z", by="olivia")
        for cfg in (make_config(merge={"auto": True}), make_config(autopilot={"enabled": True})):
            data = collect(self.gh, cfg, workers=1)
            self.assertEqual((data["pull_requests"], data["needs_person"]), ([], []))

    def test_every_reason_of_the_engine_is_listed_with_its_words(self):
        reasons = protocol.load("common.schema.json")["$defs"]["attentionReason"]["enum"]
        self.assertEqual(set(host.ATTENTION_WORDS), set(reasons))
        for number, reason in enumerate(reasons, 100):
            with self.subTest(reason=reason):
                self.gh.add_issue(number, title=f"Issue {number}")
                self.command(number, "plan", "success", outcome="planned")
                attention = {"reason": reason, "text": "The engine's text.", "ref": None}
                doc = self.stored(number, attention)
                data = collect(self.gh, make_config(), workers=1)
                [need] = [n for n in data["needs_person"] if n["number"] == number]
                self.assertEqual(need["kind"], "issue")
                self.assertEqual(need["reason"], host.attention_words(attention, doc))
                self.assertTrue(need["reason"].strip())
                self.assertNotIn("@", need["reason"])

    def test_every_cause_of_the_engine_has_words_of_its_own(self):
        enum = protocol.load("state.schema.json")["properties"]["attention"]["anyOf"][0]
        causes = enum["properties"]["cause"]["enum"]
        # The reason that each cause comes with.
        reasons = {"requirementsUncarried": "accept", "closeRefused": "failed"}
        self.assertEqual(set(reasons), set(causes))
        doc = host.created_state(self.gh, make_config(), 5)
        for pull in (None, 8):
            words = {}
            for cause, reason in reasons.items():
                attention = {"reason": reason, "text": "The engine's text.", "ref": None}
                plain = host.attention_words(attention, doc, pull, "main")
                caused = {**attention, "cause": cause}
                words[cause] = host.attention_words(caused, doc, pull, "main")
                with self.subTest(cause=cause, pull=pull):
                    self.assertTrue(words[cause].strip())
                    if pull:
                        self.assertNotEqual(words[cause], plain)
            with self.subTest(pull=pull):
                self.assertEqual(len(set(words.values())), len(words))

    def test_the_outage_row_names_a_command_the_engine_takes_in_failed(self):
        attention = {
            "reason": "outage",
            "text": "An action the host started never reported.",
            "ref": None,
        }
        doc = host.created_state(self.gh, make_config(), 5)
        plain = host.attention_words(attention, doc)
        self.assertEqual(reasons.steps(plain), ["plan"])
        pulled = host.attention_words(attention, doc, 8)
        self.assertEqual(set(reasons.steps(pulled)), {"fix", "review"})
        self.assertIn("#8", pulled)
        for text in (plain, pulled):
            self.assertNotIn("`/nexkit go`", text)

    def test_a_refused_close_is_listed_with_the_close_step(self):
        refused = {
            "reason": "failed",
            "text": "GitHub refused the close.",
            "ref": None,
            "cause": "closeRefused",
        }
        self.stored(5, refused, state="noChange")
        [need] = collect(self.gh, make_config(), workers=1)["needs_person"]
        self.assertEqual((need["number"], need["kind"]), (5, "issue"))
        self.assertTrue(need["reason"].startswith("close the issue yourself."), need["reason"])
        self.assertIn("GitHub refused NexKit's close", need["reason"])
        self.assertIn("`GitHub refused the close.`", need["reason"])
        self.gh.add_pull(6, 5)
        [need] = collect(self.gh, make_config(), workers=1)["needs_person"]
        self.assertEqual((need["number"], need["kind"]), (6, "pull_request"))
        self.assertTrue(
            need["reason"].startswith("close the pull request and its issue yourself."),
            need["reason"],
        )
        self.assertIn("`GitHub refused the close.`", need["reason"])

    def test_a_pending_action_for_a_person_is_listed_with_its_reasons_words(self):
        self.command(3, "plan", "success", outcome="planned")
        asked = {"id": "a1", "next": None, "kind": "needPerson", "reason": "askedAgain"}
        self.stored(3, None, pending=[{**asked, "text": "Asked again.", "ref": None}])
        data = collect(self.gh, make_config(), workers=1)
        self.assertEqual(
            data["needs_person"], [{"number": 3, "kind": "issue", "reason": autopilot.REPEATED}]
        )

    def test_a_conflicting_pull_request_with_no_stored_reason_needs_nobody(self):
        self.gh.add_issue(9, title="Issue 9")
        self.gh.add_pull(8, 9)
        self.gh.pulls[8]["mergeable"] = False
        self.round(8, 1, outcome="needs_human", attention="checks or review still need attention")
        self.round(8, 2, status="failure", outcome="agent_error", attention="it crashed")
        self.stored(9, None, state="ready")
        for auto_resolve in (True, False):
            with self.subTest(auto_resolve=auto_resolve):
                cfg = make_config(conflicts={"auto_resolve": auto_resolve})
                data = collect(self.gh, cfg, workers=1)
                self.assertEqual(data["pull_requests"][0]["conflicting"], True)
                self.assertEqual(data["needs_person"], [])
                self.assertNotIn("attention", data["pull_requests"][0])

    def test_a_round_comments_attention_with_no_stored_reason_lists_nothing(self):
        self.command(4, "go", "failure", outcome="agent_error", attention="the run crashed")
        self.gh.add_pull(6, 5)
        self.round(6, 1, outcome="ready", attention="a human decides")
        self.stored(5, None, state="ready")
        data = collect(self.gh, make_config(), workers=1)
        self.assertEqual({i["number"]: i["state"] for i in data["issues"]}[4], None)
        self.assertEqual(data["needs_person"], [])

    def test_a_refused_merge_of_a_conflicting_change_gives_the_conflict_step(self):
        self.gh.add_pull(6, 5)
        self.gh.pulls[6]["mergeable"] = False
        self.round(6, 1, outcome="ready")
        seen = {"changeId": "6", "version": "a" * 40, "conflicts": True, "merged": False}
        seen["empty"] = False
        refused = {"reason": "acceptRefused", "text": "The accept was refused.", "ref": None}
        self.stored(5, refused, state="ready", observed=seen)
        data = collect(self.gh, make_config(), workers=1)
        [need] = data["needs_person"]
        self.assertEqual((need["number"], need["kind"]), (6, "pull_request"))
        self.assertTrue(
            need["reason"].startswith(
                "comment `/nexkit fix` on pull request #6, with any rule the conflict needs. "
                "It conflicts with `main`, and NexKit starts no more rounds"
            ),
            need["reason"],
        )
        # With no conflict, a refusal gives the step for a refused merge and the engine's text.
        store_fields(self.gh, 5, observed={**seen, "conflicts": False})
        data = collect(self.gh, make_config(), workers=1)
        self.assertIn("merge the pull request yourself", data["needs_person"][0]["reason"])
        self.assertIn("`The accept was refused.`", data["needs_person"][0]["reason"])

    def test_a_reason_that_names_a_pull_request_never_prints_none_without_one(self):
        reason = {"text": "The engine's text.", "ref": None}
        seen = {"changeId": "6", "version": "a" * 40, "conflicts": True, "merged": False}
        seen["empty"] = False
        for number, name in ((50, "accept"), (51, "acceptRefused")):
            with self.subTest(reason=name):
                self.gh.add_issue(number, title=f"Issue {number}")
                self.stored(number, {**reason, "reason": name}, state="ready", observed=seen)
                data = collect(self.gh, make_config(), workers=1)
                [need] = [n for n in data["needs_person"] if n["number"] == number]
                self.assertEqual(need["kind"], "issue")
                self.assertNotIn("None", need["reason"])
                self.assertNotIn("pull request #", need["reason"])
                self.assertIn("the issue has no open pull request", need["reason"])

    def test_a_blocked_round_is_worded_as_a_stop_of_the_agent_not_as_a_failure(self):
        blocked = {"reason": "blocked", "text": "The agent asked nothing.", "ref": None}
        self.stored(5, blocked, state="ready")
        self.assertEqual(
            collect(self.gh, make_config(), workers=1)["needs_person"][0]["reason"],
            host.attention_words(blocked, self.stored_doc(5)),
        )
        self.gh.add_pull(6, 5)
        [need] = collect(self.gh, make_config(), workers=1)["needs_person"]
        self.assertEqual(need["number"], 6)
        self.assertTrue(need["reason"].startswith(report.BLOCKED_NOTHING_PULL_DO), need["reason"])
        self.assertIn("The agent stopped before it finished", need["reason"])
        self.assertNotIn("failed", need["reason"])

    def test_an_issue_with_no_state_comment_gets_no_entry_from_the_engine(self):
        self.command(4, "go", "failure", outcome="agent_error", attention="the run crashed")
        self.gh.add_pull(6, 5)
        self.round(6, 1, outcome="needs_human", attention="checks or review still fail")
        data = collect(self.gh, make_config(), workers=1)
        self.assertEqual(data["needs_person"], [])

    def split_wait(self, state="accepting"):
        """Pull request 8 is stored as `state`. Its issue 9 is a part that autopilot filed of
        issue 4, whose plan a writer changed."""
        self.gh.add_pull(8, 9)
        self.gh.add_issue(9, title="Part", body="<!-- nexkit:part 4 -->\nDo it.", user=BOT_LOGIN)
        self.gh.parents[9] = 4
        self.gh.comment(4, f"{PLAN_MARKER}\n## Plan\n\nDo it.")
        self.gh.human_comment(4, "Please change the plan.")
        self.round(8, 1, outcome="split_waiting")
        self.stored(9, state=state)

    def test_a_merge_that_waits_for_a_split_above_names_it_and_needs_nobody(self):
        for state in ("ready", "accepting"):
            with self.subTest(state=state):
                self.gh.pulls.clear()
                self.split_wait(state)
                data = collect(self.gh, make_config(autopilot={"enabled": True}), workers=1)
                [pull] = data["pull_requests"]
                self.assertEqual((pull["state"], pull["waits_for"]), (state, 4))
                self.assertIn("re-plan of #4 above it", pull["reason"])
                self.assertEqual(data["needs_person"], [])
                self.assertIn("waits for #4", render(data))
                self.assertNotIn("#None", render(data))

    def test_a_split_wait_names_nothing_once_the_issue_above_is_closed(self):
        self.split_wait()
        self.gh.issues[4]["state"] = "closed"
        data = collect(self.gh, make_config(autopilot={"enabled": True}), workers=1)
        [pull] = data["pull_requests"]
        self.assertNotIn("waits_for", pull)
        self.assertNotIn("#None", render(data))
        self.assertNotIn("waits for", render(data))

    def test_a_split_wait_is_not_looked_for_without_autopilot_or_in_another_state(self):
        self.split_wait()
        data = collect(self.gh, make_config(), workers=1)
        self.assertNotIn("waits_for", data["pull_requests"][0])
        self.stored(9, state="fixing")
        data = collect(self.gh, make_config(autopilot={"enabled": True}), workers=1)
        self.assertNotIn("waits_for", data["pull_requests"][0])

    def test_a_split_wait_is_not_looked_for_when_the_stored_state_needs_a_person(self):
        self.split_wait()
        refused = {"reason": "acceptRefused", "text": "The accept was refused.", "ref": None}
        self.stored(9, refused, state="accepting")
        data = collect(self.gh, make_config(autopilot={"enabled": True}), workers=1)
        self.assertNotIn("waits_for", data["pull_requests"][0])
        self.assertEqual([n["number"] for n in data["needs_person"]], [8])

    def test_a_split_wait_whose_issues_above_cannot_be_read_keeps_the_state(self):
        self.split_wait()
        with mock.patch.object(autopilot, "split_above", side_effect=GitHubError(502, "down")):
            data = collect(self.gh, make_config(autopilot={"enabled": True}), workers=1)
        [pull] = data["pull_requests"]
        self.assertEqual(pull["state"], "accepting")
        self.assertNotIn("waits_for", pull)
        self.assertNotIn("#None", render(data))

    def test_lists_pull_requests_closed_because_the_base_branch_holds_their_change(self):
        for number, issue, state in ((30, 27, "noChange"), (32, 7, "dropped")):
            self.gh.add_pull(number, issue, state="closed")
            self.gh.pulls[number].update(closed_at="2026-10-01T00:00:00Z", title=f"PR {number}")
            self.round(number, 1, outcome="already_on_base", on_base="b" * 40)
            self.stored(issue, state=state)
        data = collect(self.gh, make_config(), workers=1)
        self.assertEqual(
            data["recent_closed"],
            [
                {
                    "number": 30,
                    "issue": 27,
                    "title": "PR 30",
                    "url": "",
                    "closed_at": "2026-10-01T00:00:00Z",
                    "outcome": "already_on_base",
                    "commit": "b" * 40,
                }
            ],
        )
        self.assertEqual(data["recent_merges"], [])
        self.assertIn(
            "#30    already_on_base  PR 30  (the base branch already holds its change, brought "
            "by bbbbbbb)",
            render(data),
        )

    def test_a_long_title_wraps_under_its_column_and_is_never_cut(self):
        words = " ".join(f"word{n:02d}" for n in range(14))
        giant = "g" * 60
        title = f"{words} {giant}"
        self.assertGreater(len(title), 120)
        link = "https://x/runs/9"
        data = {
            "repository": "o/r",
            "issues": [
                {"number": 9, "state": "running", "title": title, "url": "", "link": link},
                {"number": 10, "state": "running", "title": "Short", "url": "", "link": link},
            ],
            "pull_requests": [],
            "recent_merges": [],
            "needs_person": [],
        }
        text = render(data)
        self.assertNotIn("…", text)
        lines = text.split("\n")
        start = next(i for i, line in enumerate(lines) if line.startswith("  #9 "))
        end = next(i for i, line in enumerate(lines) if line.startswith("  #10 "))
        block = lines[start:end]
        self.assertGreater(len(block), 2)
        column = " " * 26
        self.assertTrue(block[0].startswith("  #9     running          "))
        for line in block[1:]:
            self.assertTrue(line.startswith(column))
            self.assertFalse(line[26:].startswith(" "))
        self.assertTrue(block[-1].endswith(f"  {link}"))
        for line in block[:-1]:
            self.assertLessEqual(len(line) - 26, 50)
        self.assertLessEqual(len(block[-1][26:]) - len(f"  {link}"), 50)
        parts = [block[0][26:]] + [line[26:] for line in block[1:]]
        parts[-1] = parts[-1][: -len(f"  {link}")]
        # The long word is split across lines, so compare without spaces: nothing is lost.
        joined = " ".join(parts)
        self.assertIn(words, joined)
        self.assertEqual(joined.replace(" ", ""), title.replace(" ", ""))
        self.assertIn(f"  #10    running          Short  {link}", text)

    def test_nothing_to_show(self):
        text = render(collect(self.gh, {}, workers=1))
        self.assertIn("Issues\n  none", text)
        self.assertIn("Needs a person\n  nothing", text)

    def status(self, *flags, repo="/nonexistent"):
        """(exit code, stdout, stderr) of `nexkit status` against the fake GitHub."""
        stdout, stderr = io.StringIO(), io.StringIO()
        env = {"GITHUB_TOKEN": "t", "GH_TOKEN": ""}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("nexkit.github.GitHub", return_value=self.gh) as client,
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = cli.main(["status", "--repository", "acme/app", "--repo", str(repo), *flags])
        client.assert_called_once_with(repository="acme/app", token="t")
        # Without the lines that say how far it got.
        err = "".join(
            line for line in stderr.getvalue().splitlines(True) if not line.startswith("status: ")
        )
        return code, stdout.getvalue(), err

    def config(self, **overrides):
        return json.dumps({"agents": CLAUDE, "github_app": APP, **overrides}, indent=2)

    def test_command(self):
        self.gh.files[CONFIG_PATH] = self.config()
        self.command(1, "plan", "running")
        self.stored(1, state="planning")
        code, out, err = self.status("--json")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["issues"][0]["state"], "planning")
        self.assertEqual(
            data["configuration"],
            {"path": CONFIG_PATH, "from": "default_branch", "branch": "main"},
        )

    def test_it_judges_with_the_default_branchs_configuration_as_the_pipeline_does(self):
        # The checkout is a branch from before the App: its config names none, and with it
        # status would count nothing that the App wrote as NexKit's.
        self.gh.files[CONFIG_PATH] = self.config(notify=["olivia"])
        self.command(1, "plan", "running")
        self.stored(1, state="planning")
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / ".nexkit").mkdir()
            (Path(root) / CONFIG_PATH).write_text(json.dumps({"agents": CLAUDE}))
            code, out, err = self.status(repo=root)
            self.assertEqual(code, 0)
            self.assertIn("#1     planning", out)
            self.assertIn("Configuration: .nexkit/config.json on `main`", out)
            self.assertEqual(
                err.strip(),
                "warning: .nexkit/config.json in this checkout differs from the one on `main`; "
                "status judges with the one on `main`, as the pipeline does (--local-config "
                "uses this checkout's)",
            )
            # The same settings in another layout differ in nothing.
            (Path(root) / CONFIG_PATH).write_text(
                json.dumps(json.loads(self.config(notify=["olivia"])))
            )
            self.assertEqual(self.status(repo=root)[2], "")
            # --local-config previews the checkout's file, and says so.
            (Path(root) / CONFIG_PATH).write_text(self.config(notify=["bob"]))
            code, out, err = self.status("--local-config", repo=root)
            self.assertEqual((code, err), (0, ""))
            self.assertIn(
                "Configuration: .nexkit/config.json in this checkout (--local-config)", out
            )

    def test_without_a_configuration_it_judges_nothing(self):
        cases = [
            (
                None,
                "status judges nothing without a configuration: .nexkit/config.json is not "
                "on `main`; commit it there, or pass --local-config to use this checkout's",
            ),
            ("{", "the .nexkit/config.json on `main` is not valid JSON"),
            ('{"autopilot": {"scope": 3}}', "the .nexkit/config.json on `main` is not valid: "),
        ]
        for text, said in cases:
            with self.subTest(text):
                self.gh.files.pop(CONFIG_PATH, None)
                if text is not None:
                    self.gh.files[CONFIG_PATH] = text
                code, out, err = self.status()
                self.assertEqual((code, out), (1, ""))
                self.assertIn(said, err)
        code, out, err = self.status("--local-config")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Missing .nexkit/config.json", err)


class ScheduleTests(unittest.TestCase):
    """What `status` says of the workflow's state and its newest scheduled run."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.now = datetime.now(UTC)

    def workflow(self, state, ago, cron=None):
        """The workflow in `state`, its newest scheduled run `ago` old (None: no run)."""
        text = scaffold.workflow_text("acme/kit", "v1.0.0", "main")
        if cron:
            text = text.replace('"23 * * * *"', f'"{cron}"')
        self.gh.files[scaffold.WORKFLOW_PATH] = text
        created = iso(self.now - timedelta(days=30))
        self.gh.workflow_states["nexkit.yml"] = {"state": state, "created_at": created}
        runs = []
        if ago is not None:
            runs.append(
                {
                    "id": 1,
                    "head_branch": "main",
                    "event": "schedule",
                    "created_at": iso(self.now - ago),
                }
            )
        self.gh.workflow_history["nexkit.yml"] = runs

    def needs(self):
        data = collect(self.gh, make_config())
        return data, [n for n in data["needs_person"] if n["kind"] == "workflow"]

    def test_an_active_workflow_with_a_recent_scheduled_run_needs_nobody(self):
        self.workflow("active", timedelta(minutes=30))
        data, needs = self.needs()
        self.assertEqual(needs, [])
        self.assertEqual(
            data["schedule"],
            {
                "workflow": "nexkit.yml",
                "state": "active",
                "last_scheduled_run": iso(self.now - timedelta(minutes=30)),
                "problem": None,
            },
        )

    def test_each_disabled_state_needs_a_person(self):
        for state, start in (
            ("disabled_inactivity", "GitHub disabled nexkit.yml"),
            ("disabled_manually", "Someone disabled nexkit.yml"),
        ):
            with self.subTest(state):
                self.workflow(state, timedelta(minutes=30))
                data, [need] = self.needs()
                self.assertIsNone(need["number"])
                self.assertTrue(need["reason"].startswith(start))
                self.assertIn("gh workflow enable nexkit.yml", need["reason"])
                self.assertEqual(data["schedule"]["state"], state)
                self.assertEqual(data["schedule"]["problem"], need["reason"])
                self.assertIn(need["reason"], render(data))

    def test_a_schedule_silent_for_four_hours_needs_a_person(self):
        self.workflow("active", timedelta(hours=4))
        data, [need] = self.needs()
        self.assertTrue(need["reason"].startswith("No scheduled run of nexkit.yml since "))
        self.assertIn("-f command=autopilot", need["reason"])

    def test_a_schedule_every_three_hours_is_not_silent_after_four(self):
        self.workflow("active", timedelta(hours=4), "23 */3 * * *")
        _, needs = self.needs()
        self.assertEqual(needs, [])

    def test_status_reads_the_times_in_the_form_github_writes_them(self):
        self.workflow("active", None)
        old = (self.now - timedelta(days=2)).astimezone(timezone(timedelta(hours=-8)))
        stamp = old.strftime("%Y-%m-%dT%H:%M:%S.000-08:00")
        self.gh.workflow_states["nexkit.yml"]["created_at"] = stamp
        _, [need] = self.needs()
        self.assertTrue(need["reason"].startswith("No scheduled run of nexkit.yml since "))
        self.workflow("active", timedelta(minutes=30))
        recent = (self.now - timedelta(minutes=30)).astimezone(timezone(timedelta(hours=5)))
        self.gh.workflow_history["nexkit.yml"][0]["created_at"] = recent.strftime(
            "%Y-%m-%dT%H:%M:%S.000+05:00"
        )
        _, needs = self.needs()
        self.assertEqual(needs, [])

    def test_a_workflow_without_a_scheduled_run_counts_from_its_creation(self):
        self.workflow("active", None)
        data, needs = self.needs()
        self.assertEqual(needs[0]["kind"], "workflow")
        self.assertIsNone(data["schedule"]["last_scheduled_run"])

    def test_without_the_workflows_state_status_says_nothing_of_the_schedule(self):
        data = collect(self.gh, make_config())
        self.assertNotIn("schedule", data)
        self.assertEqual(data["needs_person"], [])


if __name__ == "__main__":
    unittest.main()
