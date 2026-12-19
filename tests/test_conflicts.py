"""Automatic rounds that merge the base branch into NexKit pull requests."""

import ast
import base64
import contextlib
import copy
import io
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from nexkit import agent, autopilot, cli, host, item_state, protocol, status
from nexkit.github import GitHubError, run_url
from nexkit.maintain import (
    _stoppable,
    is_conflicting,
    maintain,
    resolve_conflicts,
    start_conflict_round,
    stop_for_push,
    unstoppable,
    update_branch,
)
from nexkit.report import _not_up_to_date
from nexkit.route import route, skip_unaffected
from nexkit.state import (
    approved_head,
    check_fingerprint,
    empty_state,
    read_state,
    render_run,
    render_state,
    setup_fingerprint,
)
from nexkit.usage import iso
from tests.support import (
    BOT_LOGIN,
    CALC,
    FIX_OUTPUT,
    IMPLEMENT_OUTPUT,
    SUB,
    FakeGitHub,
    GitRepos,
    counted,
    git,
    make_config,
    play_sweep,
    saved_before_dispatch,
    store_fields,
    store_pending,
    under_way,
)
from tests.test_host import ACCEPT_ATTENTION, RoundCase, engine_run, restate, round_stored
from tests.test_report import HEAD, decision
from tests.test_route import comment_event

BASE_SHA = "f" * 40


def rounds_started(gh):
    """The rounds dispatched, without the sweep that the end of a run starts."""
    return [d for d in gh.dispatches if d["inputs"]["command"] != "autopilot"]


class SweepTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        for number, issue in ((6, 5), (7, 4), (8, 3)):
            self.gh.add_issue(issue)
            self.gh.add_pull(number, issue)
        self.gh.pulls[6]["mergeable"] = False
        self.gh.add_pull(9, 2, branch="feature/x")
        self.gh.pulls[9]["mergeable"] = False
        # The item of pull request 6 waits for a person's accept, with its round checked and no
        # round on its way.
        round_stored(
            self.gh, make_config(), 5, 6, state="ready", pending=[], attention=ACCEPT_ATTENTION
        )

    def sweep(self, **kw):
        cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 3})
        return resolve_conflicts(self.gh, "main", "nexkit.yml", "main", 3, delay=0, cfg=cfg, **kw)

    def round(self, number, n, **run):
        row = {"round": n, "trigger": "fix", "url": f"https://x/{number}/{n}", "status": "success"}
        self.gh.comment(number, render_run({**row, **run}))

    def test_the_engine_answers_the_round_a_sweep_starts(self):
        with mock.patch.object(host, "base_moved", return_value="waits") as moved:
            self.sweep()
        self.assertEqual(self.gh.dispatches, [])
        # What the host asks: the pull request conflicts, and no round runs its checks.
        [(_, cfg, issue, number, head, conflicts, behind)] = [
            call.args for call in moved.call_args_list
        ]
        self.assertEqual((issue, number, conflicts, behind), (5, 6, True, False))
        self.assertEqual(cfg["conflicts"], {"auto_resolve": True, "max_rounds": 3})

    def test_a_sweep_starts_nothing_where_the_engine_refuses(self):
        with mock.patch.object(host, "base_moved", side_effect=host.Refused("no")):
            [line] = self.sweep()
        self.assertIn("#6: ", line)
        self.assertIn("refused to decide its next step", line)
        self.assertEqual(self.gh.dispatches, [])

    def test_the_conflict_rounds_used_are_the_stored_ones(self):
        # The sweep passes no count: the engine takes the conflict rounds used from the item's
        # stored `rounds`, and a pull request at the limit gets no conflict round.
        restate(self.gh, 5, rounds={**item_state.read(self.gh, 5)[1]["rounds"], "conflicts": 3})
        [line] = self.sweep()
        self.assertIn("automatic conflict rounds are used up", line)
        self.assertEqual(self.gh.dispatches, [])

    def test_a_round_the_engine_leaves_out_says_the_limit_is_used_up_only_when_it_is(self):
        found = {"left": False}
        line = start_conflict_round(self.gh, 6, "main", "nexkit.yml", "main", 3, **found)
        self.assertIn("so a person decides", line)
        self.assertNotIn("used up", line)
        restate(self.gh, 5, rounds={**item_state.read(self.gh, 5)[1]["rounds"], "conflicts": 3})
        line = start_conflict_round(self.gh, 6, "main", "nexkit.yml", "main", 3, **found)
        self.assertIn("automatic conflict rounds are used up", line)
        self.assertEqual(self.gh.dispatches, [])

    def test_starts_a_round_only_for_conflicting_nexkit_pull_requests(self):
        self.assertEqual(self.sweep(), ["Started an automatic round on #6 to merge `main`."])
        [dispatch] = self.gh.dispatches
        self.assertEqual(dispatch["inputs"]["auto"], "conflicts")
        self.assertEqual(dispatch["inputs"]["number"], "6")
        self.assertIn("Merge `main` into this branch", dispatch["inputs"]["note"])
        self.assertEqual(self.sweep(skip={6}), [])

    def test_the_same_base_commit_is_tried_once(self):
        self.round(6, 1, conflicts=True, base_sha=BASE_SHA, status="failure")
        self.assertEqual(self.sweep(), [])
        self.gh.branches["main"] = "e" * 40
        self.assertEqual(len(self.sweep()), 1)

    def test_rounds_are_limited_per_pull_request(self):
        for n in range(1, 4):
            self.round(6, n, conflicts=True, base_sha=str(n) * 40)
        self.round(6, 9, conflicts=True, resumed=True, base_sha="9" * 40)  # not counted twice
        restate(self.gh, 5, rounds={**item_state.read(self.gh, 5)[1]["rounds"], "conflicts": 3})
        [line] = self.sweep()
        self.assertIn("automatic conflict rounds are used up", line)
        self.assertFalse(self.gh.dispatches)

    def test_a_round_held_up_before_the_app_is_not_counted(self):
        for n in range(1, 3):
            self.round(6, n, conflicts=True, base_sha=str(n) * 40)
        self.round(6, 3, conflicts=True, base_sha="3" * 40, outcome="needs_merge")
        # Its token could not push workflow files; the App's can, so a round starts.
        self.assertEqual(self.sweep(), ["Started an automatic round on #6 to merge `main`."])

    def test_the_round_limit_is_configured(self):
        self.round(6, 1, conflicts=True, base_sha="1" * 40)
        restate(self.gh, 5, rounds={**item_state.read(self.gh, 5)[1]["rounds"], "conflicts": 1})
        cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 1})
        [line] = resolve_conflicts(self.gh, "main", "nexkit.yml", "main", 1, delay=0, cfg=cfg)
        self.assertIn("its 1 automatic conflict rounds are used up", line)

    def test_a_paused_or_running_round_is_not_replaced(self):
        self.round(6, 1, status="paused")
        self.assertEqual(self.sweep(), [])
        self.round(6, 2, status="running")
        self.assertEqual(self.sweep(), [])
        self.round(6, 3, status="continued")  # its command runs again
        self.assertEqual(self.sweep(), [])
        self.assertFalse(self.gh.dispatches)

    def test_a_pull_request_whose_implement_round_runs_gets_no_conflict_round(self):
        go = {"command": "go", "url": "https://github.com/acme/app/actions/runs/40"}
        self.gh.comment(5, render_run({**go, "status": "running"}))
        head = self.gh.pull(6)["head"]["sha"]
        round_stored(
            self.gh,
            make_config(),
            5,
            6,
            state="working",
            pending=[engine_run("implement", head)],
            attention=None,
        )
        self.gh.runs[40] = {"status": "in_progress"}
        self.assertEqual(self.sweep(), [])
        self.assertFalse(self.gh.dispatches)
        # A run that ended without a report stays on its way in the stored state until the
        # sweep's lost-run detection stores its end: the base branch's move waits for it.
        self.gh.runs[40] = {"status": "completed"}
        self.sweep()
        self.assertFalse(self.gh.dispatches)

    def test_unknown_mergeability(self):
        self.gh.pulls[6]["mergeable"] = None
        self.assertIsNone(is_conflicting(self.gh, 6, tries=2, delay=0))
        self.assertEqual(self.sweep(), ["GitHub has not worked out yet whether #6 conflicts."])

    def swept(self, **cfg):
        """One sweep with `conflicts.auto_resolve` and autopilot off. Returns the rounds it
        started."""
        cfg = make_config(conflicts={"auto_resolve": True}, **cfg)
        before = len(self.gh.dispatches)
        with mock.patch("nexkit.maintain.time.sleep"):
            maintain(self.gh, {"task": "sweep"}, cfg, workflow="nexkit.yml", ref="main")
        return [d["inputs"]["number"] for d in self.gh.dispatches[before:]]

    def test_a_sweep_starts_the_round_of_a_conflicting_pull_request_once(self):
        # `main` moved while a fix round ran, which held the conflict round
        # back; the round then ended. Nothing started it until a person did.
        self.round(6, 1, status="running")
        self.assertEqual(self.swept(), [])
        self.round(6, 2, status="success", outcome="ready")
        self.assertEqual(self.swept(), ["6"])
        # The start is recorded on the latest round, so the next sweep, before the
        # conflict round posts its comment, does not start it twice.
        self.assertEqual(self.gh.run_comments(6)[-1]["run"]["conflicts_started"], BASE_SHA)
        self.assertEqual(self.swept(), [])
        # Its comment says it runs, and then that it is blocked on this base commit.
        self.round(6, 3, status="running", conflicts=True, base_sha=BASE_SHA)
        self.assertEqual(self.swept(), [])
        self.gh.issue_comments[6][-1]["body"] = render_run(
            {**self.gh.run_comments(6)[-1]["run"], "status": "success", "outcome": "ready"}
        )
        self.assertEqual(self.swept(), [])
        # The base branch moves: a new round.
        self.gh.branches["main"] = "e" * 40
        self.assertEqual(self.swept(), ["6"])

    def test_a_sweeps_conflict_round_is_sent_only_after_its_comment_holds_it(self):
        self.round(6, 1, status="success", outcome="ready")
        seen = saved_before_dispatch(self.gh, 6)
        self.assertEqual(self.swept(), ["6"])
        [(inputs, recorded)] = seen
        self.assertEqual(inputs["auto"], "conflicts")
        self.assertTrue(recorded)

    def test_a_sweeps_conflict_round_that_github_refuses_is_logged_and_sent_again_once(self):
        self.round(6, 1, status="success", outcome="ready")
        self.gh.dispatch_errors["nexkit.yml"] = GitHubError(503, "Service Unavailable")
        self.assertEqual(self.swept(), [])
        run = self.gh.run_comments(6)[-1]["run"]
        self.assertEqual((run["conflicts_started"], run["next"]["auto"]), (BASE_SHA, "conflicts"))
        del self.gh.dispatch_errors["nexkit.yml"]
        # Within `autopilot.lost_after_minutes` the round may still be on its way.
        self.assertEqual(self.swept(), [])
        self.assertEqual(self.gh.dispatches, [])
        # Once the comment is older, the same base commit is sent again, and only once.
        self.gh.issue_comments[6][-1]["updated_at"] = iso(datetime.now(UTC) - timedelta(minutes=31))
        self.assertEqual(self.swept(), ["6"])
        self.assertEqual(self.gh.run_comments(6)[-1]["run"]["conflicts_resent"], BASE_SHA)
        self.assertEqual(self.gh.branch_sha("main"), BASE_SHA)
        self.gh.issue_comments[6][-1]["updated_at"] = iso(datetime.now(UTC) - timedelta(minutes=31))
        self.assertEqual(self.swept(), [])
        self.assertEqual(len(self.gh.dispatches), 1)

    def test_a_failed_round_gets_no_conflict_round_from_a_sweep(self):
        # The engine's rule: an item whose round failed waits for
        # a person, whatever the base branch does.
        self.round(6, 1, status="failure", outcome="agent_error")
        failed = {"reason": "failed", "text": "The round failed.", "ref": None}
        restate(self.gh, 5, state="failed", pending=[], attention=failed)
        self.assertEqual(self.swept(), [])
        self.gh.branches["main"] = "e" * 40
        self.assertEqual(self.swept(), [])
        self.assertEqual(self.gh.dispatches, [])

    def test_a_round_that_ended_without_a_report_starts_no_conflict_round_of_the_sweep(self):
        # The fix round's runner was lost: its `finish` job starts a sweep, which with
        # autopilot off ends the round's comment itself. The stored state still holds the
        # round on its way, so the engine starts no conflict round for the base branch's move:
        # a lost round is the lost-run detection's, not the move's.
        url = "https://github.com/acme/app/actions/runs/40"
        self.round(6, 1, status="running", url=url, head="b" * 40)
        self.gh.pulls[6]["head"]["sha"] = "b" * 40  # the round ran on the pull request's head
        round_stored(
            self.gh,
            make_config(),
            5,
            6,
            state="fixing",
            pending=[engine_run("fix", "b" * 40)],
            attention=None,
        )
        self.gh.runs[40] = {"status": "in_progress"}
        self.assertEqual(self.swept(), [])
        self.gh.runs[40] = {"status": "completed", "conclusion": "failure"}
        self.assertEqual(self.swept(), [])
        run = self.gh.run_comments(6)[-1]["run"]
        self.assertEqual((run["status"], run["outcome"]), ("failure", "lost"))
        self.assertNotIn("conflicts_started", run)
        self.assertEqual({s["state"] for s in self.gh.statuses}, {"error"})
        # With autopilot, its sweep handles such a round first, and may start it once more.
        self.round(6, 2, status="running", url=url)
        with mock.patch("nexkit.autopilot.sweep", return_value=[]):
            self.assertEqual(self.swept(autopilot={"enabled": True}), [])
        self.assertEqual(self.gh.run_comments(6)[-1]["run"]["status"], "running")

    def test_a_round_that_started_the_next_one_holds_the_sweep_back(self):
        # An automatic fix round is on its way and merges the base branch itself; a
        # dispatch now would replace it in the queue.
        self.round(6, 1, outcome="auto_fix")
        head = self.gh.pull(6)["head"]["sha"]
        round_stored(
            self.gh,
            make_config(),
            5,
            6,
            state="fixing",
            pending=[engine_run("fix", head)],
            attention=None,
            rounds={"automatic": True},
        )
        self.gh.issue_comments[6][-1]["updated_at"] = iso(datetime.now(UTC))
        self.assertEqual(self.swept(), [])
        # One that did not run within hours stays on its way in the stored state: the sweep's
        # lost-run detection ends it, and the base branch's move waits for that.
        self.gh.issue_comments[6][-1]["updated_at"] = "2020-01-01T00:00:00Z"
        self.assertEqual(self.swept(), [])

    def test_a_round_after_the_tried_one_lets_the_same_base_commit_be_tried_again(self):
        self.round(6, 1, conflicts=True, base_sha=BASE_SHA, status="failure")
        self.assertEqual(self.swept(), [])
        self.round(6, 2, trigger="review", status="success", outcome="ready")
        self.assertEqual(self.swept(), ["6"])

    def test_unknown_mergeability_waits_for_the_next_sweep(self):
        self.gh.pulls[6]["mergeable"] = None
        self.assertEqual(self.swept(), [])
        self.gh.pulls[6]["mergeable"] = False
        self.assertEqual(self.swept(), ["6"])

    def test_a_sweep_leaves_alone_a_pull_request_autopilot_started_a_command_on(self):
        busy = {6}
        with mock.patch(
            "nexkit.autopilot.sweep", side_effect=lambda *a, **_: a[-1].update(busy) or []
        ):
            self.assertEqual(self.swept(autopilot={"enabled": True}), [])
        with mock.patch("nexkit.autopilot.sweep", return_value=["Autopilot: nothing."]):
            self.assertEqual(self.swept(autopilot={"enabled": True}), ["6"])

    def test_maintain_tasks(self):
        cfg = make_config(conflicts={"auto_resolve": True})
        with mock.patch("nexkit.maintain.time.sleep"):
            maintain(
                self.gh, {"task": "conflicts", "base": "main"}, cfg, workflow="n.yml", ref="main"
            )
            self.assertEqual(len(self.gh.dispatches), 1)
            self.gh.branches["main"] = "e" * 40
            maintain(self.gh, {"task": "schedule"}, cfg, workflow="n.yml", ref="main")
            self.assertEqual(len(self.gh.dispatches), 2)
            maintain(self.gh, {"task": "schedule"}, make_config(), workflow="n.yml", ref="main")
            self.assertEqual(len(self.gh.dispatches), 2)


NEW_BASE = "e" * 40
CHECKED = "d" * 40
NEW_HEAD = "f" * 40


class SupersededTests(unittest.TestCase):
    """A round still in its checks when the base branch moves under it."""

    def setUp(self):
        self.cfg = make_config(setup=["npm ci"])
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=CHECKED)
        self.gh.comment(6, render_state({"version": 2, "issue": 5}))
        first = {"round": 1, "trigger": "implement", "status": "success", "outcome": "auto_fix"}
        self.gh.comment(6, render_run({**first, "url": "https://x/runs/1", "head": "a" * 40}))
        self.fix = {
            "round": 2,
            "trigger": "fix (auto)",
            "status": "running",
            "url": "https://github.com/acme/app/actions/runs/50",
            "head": "a" * 40,
            "setup": setup_fingerprint(self.cfg["setup"]),
        }
        self.gh.comment(6, render_run(self.fix))
        # The fix round is checking `CHECKED`, the head the pull request now holds.
        round_stored(
            self.gh, self.cfg, 5, 6, head=CHECKED, rounds={"counted": 1, "automatic": True}
        )
        self.in_job(50, "verify")
        # `main` moved since the round published `CHECKED`.
        self.gh.branches["main"] = NEW_BASE

    def in_job(self, run_id, stage):
        """Run `run_id` is in `stage`: the jobs before it ended, and it runs."""
        order = ["route", "agent", "publish", "shards", "verify", "combine", "review", "report"]
        jobs = [{"name": f"nexkit / {job}", "status": "completed"} for job in order]
        jobs = jobs[: order.index(stage)]
        if stage == "verify":
            # Of two check jobs, one ended.
            jobs.append({"name": "nexkit / verify (unit)", "status": "completed"})
            jobs.append({"name": "nexkit / verify (e2e)", "status": "in_progress"})
        else:
            jobs.append({"name": f"nexkit / {stage}", "status": "in_progress"})
        self.gh.jobs[run_id] = jobs
        self.gh.runs[run_id] = {"status": "in_progress", "run_attempt": 1}

    def behind(self):
        """The rules want pull requests up to date, and the head lacks `main`'s tip."""
        self.gh.strict = True
        self.gh.compares[(NEW_BASE, CHECKED)] = {"behind_by": 1}

    def sweep(self, max_rounds=3):
        with mock.patch("nexkit.maintain.time.sleep"):
            cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": max_rounds})
            return resolve_conflicts(
                self.gh, "main", "nexkit.yml", "main", max_rounds, delay=0, cfg=cfg
            )

    def latest(self, number=6):
        return self.gh.run_comments(number)[-1]

    def next_round(self):
        """The decision of the automatic review that the stop started, as `nexkit route`
        gives it once it read the configuration."""
        # The stop stored the checks of the review that follows it as pending, which the
        # dispatch carries out.
        host.store_created(self.gh, self.cfg, 5)
        comment, held = item_state.read(self.gh, 5)
        carried = [a for a in held["pending"] if a["kind"] == "runChecks"]
        if not carried:
            checks = {"id": "a2.1", "next": None, "kind": "runChecks", "changeVersion": "a" * 40}
            asked = {**held, "revision": held["revision"] + 1, "state": "checking"}
            asked["pending"] = [checks]
            self.assertTrue(item_state.write(self.gh, 5, asked, (comment, held)))
        inputs = {"command": "review", "number": "6", "auto": "true"}
        decision = route(
            self.gh, "workflow_dispatch", {"sender": {"login": "x"}}, inputs, cfg=self.cfg
        )
        return skip_unaffected(self.gh, decision, self.cfg)

    def test_a_round_checking_a_head_now_behind_stops_and_the_branch_is_updated(self):
        self.behind()
        [line] = self.sweep()
        self.assertIn("NexKit stopped this round's checks: `main` moved to `eeeeeee`", line)
        self.assertEqual(self.gh.cancelled, [50])
        self.assertEqual(self.gh.updated, [(6, CHECKED)])
        [review] = rounds_started(self.gh)
        self.assertEqual(
            (review["inputs"]["command"], review["inputs"]["auto"]), ("review", "true,carry")
        )
        row = self.latest()
        run = row["run"]
        self.assertEqual((run["status"], run["outcome"]), ("success", "superseded"))
        self.assertEqual(
            (run["head"], run["checks"], run["verdict"]), (CHECKED, "not run", "not run")
        )
        self.assertTrue(run["updated_branch"])
        self.assertIn("want pull requests up to date, and `ddddddd` lacks it", row["body"])
        self.assertIn("started `/nexkit review` on the new commit", row["body"])
        # Not a round a person cancelled, nor one of the automatic fix rounds. This run stores
        # nothing of the count: the run that the stop started in the item's group stores the
        # give-back, and the pull request's state comment holds none.
        self.assertEqual(read_state(self.gh.comments(6))[1], {"version": 2, "issue": 5})
        self.assertEqual(counted(self.gh, 5), 1)
        stopped = {(s["sha"], s["state"]) for s in self.gh.statuses}
        self.assertEqual(stopped, {(CHECKED, "error"), ("a" * 40, "error")})
        # Once: the next look finds no round in its checks.
        self.assertEqual(self.sweep(), [])
        self.assertEqual(len(rounds_started(self.gh)), 1)

    def test_the_engine_answers_the_stop_of_a_round_whose_head_is_behind(self):
        self.behind()
        with mock.patch.object(host, "base_moved", return_value="waits") as moved:
            self.assertEqual(self.sweep(), [])
        # Nothing stopped, nothing updated, nothing started.
        nothing = (self.gh.cancelled, self.gh.updated, rounds_started(self.gh))
        self.assertEqual(nothing, ([], [], []))
        self.assertEqual(self.latest()["run"]["status"], "running")
        # What the host asks: behind, with no conflict.
        [(_, _, issue, number, head, conflicts, behind)] = [
            call.args for call in moved.call_args_list
        ]
        self.assertEqual((issue, number, head), (5, 6, CHECKED))
        self.assertEqual((conflicts, behind), (False, True))

    def test_the_engine_answers_the_stop_of_a_round_whose_head_conflicts(self):
        self.gh.pulls[6]["mergeable"] = False
        with mock.patch.object(host, "base_moved", return_value="waits") as moved:
            self.assertEqual(self.sweep(), [])
        self.assertEqual((self.gh.cancelled, rounds_started(self.gh)), ([], []))
        # Asked for the round's stop first, then for the round that no round runs against.
        first, *_ = moved.call_args_list
        self.assertEqual(first.args[5:7], (True, False))

    def test_a_round_is_stopped_for_an_update_only_when_the_engine_answers_one(self):
        self.behind()
        with mock.patch.object(host, "base_moved", return_value="update"):
            [line] = self.sweep()
        self.assertIn("NexKit stopped this round's checks", line)
        self.assertEqual((self.gh.cancelled, self.gh.updated), ([50], [(6, CHECKED)]))

    def test_a_round_is_stopped_for_a_conflict_round_only_when_the_engine_answers_one(self):
        self.gh.pulls[6]["mergeable"] = False
        with mock.patch.object(host, "base_moved", return_value="round"):
            [line] = self.sweep()
        self.assertIn("NexKit stopped this round's checks", line)
        self.assertEqual(self.gh.cancelled, [50])
        [dispatch] = rounds_started(self.gh)
        self.assertEqual(dispatch["inputs"]["auto"], "conflicts")

    def test_a_round_whose_stop_the_engine_refuses_goes_on(self):
        self.behind()
        with mock.patch.object(host, "base_moved", side_effect=host.Refused("no")):
            [line] = self.sweep()
        self.assertIn("refused to decide its next step", line)
        nothing = (self.gh.cancelled, self.gh.updated, rounds_started(self.gh))
        self.assertEqual(nothing, ([], [], []))
        self.assertEqual(self.latest()["run"]["status"], "running")

    def test_a_round_counting_its_shards_is_in_its_checks_too(self):
        self.in_job(50, "shards")
        self.behind()
        [line] = self.sweep()
        self.assertIn("NexKit stopped this round's checks", line)
        self.assertEqual(self.gh.cancelled, [50])

    def part(self, artifact_id, name, results, head=CHECKED, run_id=50):
        """A check job's artifact of run `run_id`: its results and the commit it checked."""
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("checks.json", json.dumps(results))
            if head is not None:
                archive.writestr("checked.json", json.dumps({"head": head}))
            archive.writestr("results/e2e/log.txt", "...")
        self.gh.zips[artifact_id] = data.getvalue()
        artifacts = self.gh.run_artifact_list.setdefault(run_id, [])
        artifacts.append({"id": artifact_id, "name": name, "size_in_bytes": len(data.getvalue())})

    def test_a_stopped_round_records_the_checks_that_passed_on_its_head(self):
        def result(name, passed):
            return {"name": name, "run": f"make {name}", "passed": passed, "output": ""}

        # The finished job of group `unit`: `unit` passed, `types` failed.
        self.part(1, "nexkit-checks-unit", [result("unit", True), result("types", False)])
        # A job of the same run that checked another commit, one without the commit it
        # checked, and the round's joined results, which no stopped round has.
        self.part(2, "nexkit-checks-lint", [result("lint", True)], head="b" * 40)
        self.part(3, "nexkit-checks-docs", [result("docs", True)], head=None)
        self.part(4, "nexkit-checks", [result("e2e", True)])
        self.behind()
        [line] = self.sweep()
        self.assertIn("Before it stopped, `unit` passed on `ddddddd`.", line)
        run = self.latest()["run"]
        self.assertEqual(
            (run["outcome"], run["head"], run["checks"]), ("superseded", CHECKED, "not run")
        )
        self.assertEqual(run["passed"], {"unit": check_fingerprint("make unit")})
        self.assertEqual(run["setup"], self.fix["setup"])
        # The next round of the pull request gets it, when it runs the same setup.
        self.gh.pulls[6]["head"]["sha"] = "f" * 40
        self.assertEqual(
            self.next_round()["check_heads"], {"unit": {check_fingerprint("make unit"): CHECKED}}
        )
        self.cfg = make_config(setup=["pnpm i"])
        self.assertNotIn("check_heads", self.next_round())

    def test_a_stopped_round_without_finished_check_jobs_records_none(self):
        self.gh.run_artifact_list[50] = [{"id": 9, "name": "nexkit-checks-unit"}]
        self.gh.zips[9] = b"not a zip"
        self.behind()
        [line] = self.sweep()
        self.assertNotIn("Before it stopped", line)
        self.assertNotIn("passed", self.latest()["run"])
        self.assertNotIn("check_heads", self.next_round())

    def test_a_round_checking_a_head_that_now_conflicts_starts_the_conflict_round(self):
        self.gh.pulls[6]["mergeable"] = False
        [line] = self.sweep()
        self.assertIn("`ddddddd` conflicts with it", line)
        self.assertEqual(self.gh.cancelled, [50])
        [started] = rounds_started(self.gh)
        self.assertEqual(
            (started["inputs"]["auto"], started["inputs"]["number"]), ("conflicts", "6")
        )
        run = self.latest()["run"]
        self.assertEqual((run["outcome"], run["conflicts_started"]), ("superseded", NEW_BASE))
        self.assertIn("Started an automatic round on #6 to merge `main`.", self.latest()["body"])
        # Without up-to-date rules too: a head that conflicts never merges.
        self.assertFalse(self.gh.strict)
        self.assertEqual(self.sweep(), [])
        self.assertEqual(len(rounds_started(self.gh)), 1)

    def test_a_stopped_round_sends_its_conflict_round_only_after_its_comment_holds_it(self):
        self.gh.pulls[6]["mergeable"] = False
        seen = saved_before_dispatch(self.gh, 6)
        self.sweep()
        [(inputs, recorded)] = seen
        self.assertEqual(inputs["auto"], "conflicts")
        self.assertTrue(recorded)

    def test_a_stopped_round_keeps_its_conflict_round_for_a_sweep_when_github_refuses_it(self):
        self.gh.pulls[6]["mergeable"] = False
        self.gh.dispatch_errors["nexkit.yml"] = GitHubError(503, "Service Unavailable")
        [line] = self.sweep()
        self.assertIn("Started an automatic round on #6", line)
        run = self.latest()["run"]
        self.assertEqual((run["outcome"], run["next"]["auto"]), ("superseded", "conflicts"))
        self.assertNotIn("attention", run)

    def push(self, sha=NEW_HEAD):
        """A push to the pull request's branch, which the round's own `report` stops as it does
        here: with the round's own record, so that nothing is cancelled."""
        self.gh.pulls[6]["head"]["sha"] = sha
        pull = self.gh.pull(6)
        own = {"head": CHECKED, "passed": {}, "fields": {}}
        stoppable = _stoppable(self.gh, pull)
        return [stop_for_push(self.gh, self.cfg, pull, stoppable, "nexkit.yml", "main", own)[1]]

    def test_only_a_round_in_its_checks_or_review_stops(self):
        stops = {"shards", "verify", "combine", "review"}
        stages = ("queued", "agent", "publish", "shards", "verify", "combine", "review", "report")
        for stage in stages:
            for move in ("behind", "conflicts"):
                with self.subTest(stage=stage, move=move):
                    self.setUp()
                    if stage == "queued":
                        self.gh.runs[50] = {"status": "queued"}
                    else:
                        self.in_job(50, stage)
                    if move == "behind":
                        self.behind()
                    elif move == "conflicts":
                        self.gh.pulls[6]["mergeable"] = False
                    lines = self.sweep()
                    if stage in stops:
                        self.assertEqual(len(lines), 1)
                        self.assertEqual(self.gh.cancelled, [50])
                        self.assertEqual(self.latest()["run"]["outcome"], "superseded")
                    else:
                        self.assertEqual(self.gh.cancelled, [])
                        self.assertEqual(rounds_started(self.gh), [])
                        self.assertEqual(self.latest()["run"]["status"], "running")
                        self.assertEqual(lines, [])

    def test_a_round_in_its_review_says_it_stopped_the_round(self):
        self.in_job(50, "review")
        self.behind()
        [line] = self.sweep()
        self.assertIn("NexKit stopped this round: `main` moved to `eeeeeee`", line)
        self.assertNotIn("this round's checks", line)
        self.assertIn("so its review could not lead to a merge", line)
        self.assertEqual(self.gh.cancelled, [50])
        self.assertEqual(self.gh.updated, [(6, CHECKED)])
        [review] = rounds_started(self.gh)
        self.assertEqual(
            (review["inputs"]["command"], review["inputs"]["auto"]), ("review", "true,carry")
        )
        run = self.latest()["run"]
        self.assertEqual((run["status"], run["outcome"]), ("success", "superseded"))
        self.assertEqual(counted(self.gh, 5), 1)

    def test_a_stopped_round_sends_the_review_after_its_update_only_after_its_comment_holds_it(
        self,
    ):
        self.in_job(50, "review")
        self.behind()
        seen = saved_before_dispatch(self.gh, 6)
        self.sweep()
        review = {"command": "review", "number": "6", "note": "", "auto": "true,carry"}
        self.assertEqual(seen, [(review, True)])

    def test_a_push_during_the_checks_stops_the_round_and_starts_the_review_of_the_new_head(self):
        [line] = self.push()
        self.assertIn(
            "NexKit stopped this round: the branch moved to `fffffff`, and round 3 reviews it.",
            line,
        )
        self.assertNotIn("@", line)
        self.assertEqual(self.gh.cancelled, [])
        [review] = rounds_started(self.gh)
        self.assertEqual(
            (review["inputs"]["command"], review["inputs"]["number"], review["inputs"]["auto"]),
            ("review", "6", "true,pushed"),
        )
        run = self.latest()["run"]
        self.assertEqual((run["status"], run["outcome"]), ("success", "superseded"))
        self.assertEqual((run["head"], run["checks"]), (CHECKED, "not run"))
        # The error is on the old head only, in both contexts.
        stopped = [(s["sha"], s["state"], s["description"]) for s in self.gh.statuses]
        self.assertEqual(sorted(stopped), [(CHECKED, "error", "Stopped: the branch moved")] * 2)
        self.assertEqual(counted(self.gh, 5), 1)

    def test_a_push_during_the_review_says_the_same(self):
        self.in_job(50, "review")
        [line] = self.push()
        self.assertIn("the branch moved to `fffffff`, and round 3 reviews it.", line)
        self.assertEqual(self.gh.cancelled, [])

    def test_a_writers_command_that_waits_carries_on_and_nothing_is_dispatched(self):
        self.gh.human_comment(6, "/nexkit review")
        [line] = self.push()
        self.assertIn("the branch moved to `fffffff`, and round 3 reviews it.", line)
        self.assertEqual(self.gh.cancelled, [])
        self.assertEqual(rounds_started(self.gh), [])
        self.assertEqual(self.latest()["run"]["outcome"], "superseded")

    def test_a_command_that_does_not_review_is_named_and_not_called_a_review(self):
        self.gh.human_comment(5, "/nexkit go")
        [line] = self.push()
        self.assertIn("the branch moved to `fffffff`, and the `/nexkit go` posted meanwhile", line)
        self.assertNotIn("reviews it", line)
        self.assertEqual(rounds_started(self.gh), [])

    def test_a_comment_that_cannot_carry_on_leaves_the_review_to_nexkit(self):
        # Before the round, by someone who cannot write, by the App, a plain comment, or taken.
        self.gh.human_comment(6, "/nexkit review", login="bob", association="NONE")
        self.gh.human_comment(6, "please /nexkit review")
        taken = self.gh.human_comment(6, "/nexkit review")
        restate(
            self.gh,
            5,
            recentEvents=[
                *item_state.read(self.gh, 5)[1]["recentEvents"],
                f"comment-{taken['id']}",
            ],
        )
        [line] = self.push()
        self.assertIn("round 3 reviews it", line)
        [review] = rounds_started(self.gh)
        self.assertEqual(review["inputs"]["auto"], "true,pushed")

    def test_a_fix_rounds_own_push_stops_nothing(self):
        # The stored state holds this head: the engine checks it already.
        [line] = self.push(CHECKED)
        self.assertIn("nothing to stop", line)
        self.assertEqual(
            (self.gh.cancelled, rounds_started(self.gh), self.gh.statuses), ([], [], [])
        )
        self.assertEqual(self.latest()["run"]["status"], "running")

    def test_a_push_that_finds_no_review_to_start_keeps_the_round_superseded_for_a_sweep(self):
        with mock.patch.object(self.gh, "dispatch", side_effect=GitHubError(503, "down")):
            [line] = self.push()
        # The review is refused, not raised: the round keeps it as `next`, mentions nobody and a
        # sweep sends it again.
        self.assertIn("round 3 reviews it", line)
        run = self.latest()["run"]
        self.assertEqual((run["status"], run["outcome"]), ("success", "superseded"))
        self.assertEqual(
            run["next"], {"command": "review", "number": "6", "note": "", "auto": "true,pushed"}
        )
        self.assertNotIn("attention", run)
        self.assertEqual(self.gh.cancelled, [])

    def test_a_push_sends_its_review_only_after_its_comment_holds_it(self):
        seen = saved_before_dispatch(self.gh, 6)
        self.push()
        review = {"command": "review", "number": "6", "note": "", "auto": "true,pushed"}
        self.assertEqual(seen, [(review, True)])

    def test_a_closed_pull_request_and_a_fork_stop_nothing(self):
        self.assertEqual(unstoppable(self.gh, self.gh.pull(6)), "")
        self.gh.pulls[6]["state"] = "closed"
        self.assertIn("closed", unstoppable(self.gh, self.gh.pull(6)))
        self.gh.pulls[6]["state"] = "open"
        self.gh.pulls[6]["head"]["repo"] = {"full_name": "someone/app"}
        self.assertIn("fork", unstoppable(self.gh, self.gh.pull(6)))

    def test_checks_that_can_still_lead_to_a_merge_go_on(self):
        # The head holds `main`'s tip.
        self.gh.strict = True
        self.gh.compares[(NEW_BASE, CHECKED)] = {"behind_by": 0}
        self.assertEqual(self.sweep(), [])
        # Or the rules do not want pull requests up to date.
        self.behind()
        self.gh.strict = False
        self.assertEqual(self.sweep(), [])
        self.assertEqual((self.gh.cancelled, rounds_started(self.gh)), ([], []))

    def test_a_round_whose_next_round_has_no_room_left_goes_on(self):
        self.behind()
        for n in (1, 2):
            self.gh.comment(
                6,
                render_run(
                    {
                        "round": 10 + n,
                        "trigger": "review",
                        "updated_branch": True,
                        "status": "success",
                        "url": f"https://x/runs/{n}",
                    }
                ),
            )
        self.gh.comment(6, render_run(self.fix))
        restate(self.gh, 5, rounds={**item_state.read(self.gh, 5)[1]["rounds"], "updates": 2})
        self.assertEqual(self.sweep(max_rounds=2), [])
        self.assertEqual(self.gh.cancelled, [])

    def test_the_implement_round_that_opened_the_pull_request_stops_too(self):
        gh = self.gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5, head_sha=CHECKED)
        gh.branches["main"] = NEW_BASE
        go = {
            "command": "go",
            "status": "running",
            "url": "https://github.com/acme/app/actions/runs/60",
        }
        gh.comment(5, render_run(go))
        self.in_job(60, "combine")
        # The round's publish job stored its commit, so the stored state shows the checks.
        round_stored(gh, self.cfg, 5, 6, head=CHECKED)
        self.behind()
        [line] = self.sweep()
        self.assertEqual(gh.cancelled, [60])
        self.assertEqual(gh.updated, [(6, CHECKED)])
        # The pull request shows the implement round as its first round.
        [row] = gh.run_comments(6)
        self.assertEqual(
            (row["run"]["round"], row["run"]["trigger"], row["run"]["outcome"]),
            (1, "implement", "superseded"),
        )
        issue_run = self.latest(5)
        self.assertEqual(
            (issue_run["run"]["status"], issue_run["run"]["outcome"]), ("success", "superseded")
        )
        self.assertIn("Pull request #6: NexKit stopped this round's checks", issue_run["body"])

    def test_a_next_round_that_cannot_start_waits_for_a_person(self):
        self.behind()
        with mock.patch.object(self.gh, "update_branch", side_effect=GitHubError(422, "no")):
            [line] = self.sweep()
        self.assertIn("NexKit could not update the branch", line)
        run = self.latest()["run"]
        self.assertEqual((run["status"], run["outcome"]), ("failure", "stop_failed"))
        self.assertIn("could not start the next round", run["attention"])

    def test_a_push_to_the_base_branch_stops_the_round(self):
        self.behind()
        cfg = make_config(conflicts={"auto_resolve": True})
        event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
        with mock.patch("nexkit.maintain.time.sleep"):
            maintain(self.gh, route(self.gh, "push", event), cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual(self.gh.cancelled, [50])


class PushRunStoresNothingTest(unittest.TestCase):
    """The push run previews the conflict round and dispatches it: the run of the round counts
    it in the item's group, so the push run leaves the item's state comment as it is."""

    def test_the_push_run_leaves_the_state_comment_as_it_is(self):
        gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5)
        gh.pulls[6]["mergeable"] = False
        cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 2})
        round_stored(gh, cfg, 5, 6, state="ready", pending=[], attention=ACCEPT_ATTENTION)
        comment, doc = item_state.read(gh, 5)
        body = comment["body"]
        event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
        task = route(gh, "push", event)
        self.assertEqual(task["task"], "conflicts")
        with mock.patch("nexkit.maintain.time.sleep"):
            maintain(gh, task, cfg, workflow="nexkit.yml", ref="main")
        [dispatched] = rounds_started(gh)
        self.assertEqual(dispatched["inputs"]["auto"], "conflicts")
        after, found = item_state.read(gh, 5)
        self.assertEqual((after["body"], found["revision"]), (body, doc["revision"]))
        self.assertEqual(found["rounds"]["conflicts"], 0)


class StoredConflictCountTest(unittest.TestCase):
    """The conflict rounds used are the item's stored `rounds.conflicts`: the sweep, the push run,
    `nexkit status` and autopilot read it, and none of them counts round comments."""

    EVENT = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
    LIMIT = 3

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5)
        self.gh.pulls[6]["mergeable"] = False
        self.cfg = make_config(
            conflicts={"auto_resolve": True, "max_rounds": self.LIMIT},
            autopilot={"enabled": True, "scope": None},
        )
        round_stored(self.gh, self.cfg, 5, 6, state="ready", pending=[], attention=None)
        # More conflict round comments than the limit, each on a base commit of its own.
        for n in range(1, self.LIMIT + 2):
            row = {"round": n, "trigger": "fix (auto, conflicts)", "url": f"https://x/6/{n}"}
            self.gh.comment(
                6,
                render_run(
                    {**row, "status": "success", "conflicts": True, "base_sha": f"{n}" * 40}
                ),
            )

    def store(self, conflicts):
        rounds = {**item_state.read(self.gh, 5)[1]["rounds"], "conflicts": conflicts}
        restate(self.gh, 5, rounds=rounds)

    def corrupt(self):
        """The item's state comment, changed to a document that cannot be read."""
        comment, _ = item_state.read(self.gh, 5)
        data = base64.b64encode(b"not a state document").decode()
        self.gh.update_comment(comment["id"], f"### NexKit state\n\n{item_state.PREFIX}{data} -->")
        with self.assertRaises(item_state.StateError):
            item_state.read(self.gh, 5)

    def pull_item(self):
        data = status.collect(self.gh, self.cfg, workers=1, batch=False)
        [item] = [p for p in data["pull_requests"] if p["number"] == 6]
        return item

    def push(self):
        with mock.patch("nexkit.maintain.time.sleep"):
            maintain(
                self.gh,
                route(self.gh, "push", self.EVENT),
                self.cfg,
                workflow="nexkit.yml",
                ref="main",
            )
        return rounds_started(self.gh)

    def sweep(self):
        cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": self.LIMIT})
        return resolve_conflicts(
            self.gh, "main", "nexkit.yml", "main", self.LIMIT, delay=0, cfg=cfg
        )

    def test_one_round_left_by_the_stored_count_is_left_for_every_reader(self):
        self.store(self.LIMIT - 1)
        self.assertIsNone(self.pull_item().get("attention"))
        self.assertIsNone(autopilot._conflict_wait(self.gh, self.cfg, 5, 6))
        [step] = [step for step in autopilot.preview(self.gh, self.cfg)[1] if step["number"] == 5]
        self.assertNotIn("used up", step.get("reason") or "")
        self.assertEqual(self.sweep(), ["Started an automatic round on #6 to merge `main`."])
        [swept] = rounds_started(self.gh)
        self.assertEqual(swept["inputs"]["auto"], "conflicts")

    def test_one_round_left_by_the_stored_count_is_left_for_the_push_run(self):
        self.store(self.LIMIT - 1)
        [pushed] = self.push()
        self.assertEqual((pushed["inputs"]["auto"], pushed["inputs"]["number"]), ("conflicts", "6"))

    def test_the_stored_count_at_the_limit_is_used_up_for_every_reader(self):
        self.store(self.LIMIT)
        self.assertIn("used up", autopilot._conflict_wait(self.gh, self.cfg, 5, 6))
        [step] = [s for s in autopilot.preview(self.gh, self.cfg)[1] if s["number"] == 5]
        self.assertIn("automatic conflict rounds are used up", step["reason"])
        [line] = self.sweep()
        self.assertIn("automatic conflict rounds are used up", line)
        self.assertEqual(self.push(), [])

    def test_a_github_error_while_the_state_is_read_is_no_wait_for_a_person(self):
        from tests.support import Stopping

        error = GitHubError(403, "API rate limit exceeded for installation ID 1")
        stopping = Stopping(self.gh, ("comments", 0), error)
        with self.assertRaises(GitHubError) as raised:
            autopilot._conflict_wait(stopping, self.cfg, 5, 6)
        self.assertIs(raised.exception, error)

    def test_a_state_that_cannot_be_read_gets_no_conflict_round_and_no_count(self):
        self.corrupt()
        self.assertIsNone(self.pull_item().get("attention"))
        wait = autopilot._conflict_wait(self.gh, self.cfg, 5, 6)
        self.assertIn("cannot read its stored state", wait)
        self.assertNotIn("used up", wait)
        self.assertEqual(self.push(), [])
        # The engine has no state to decide on, so the sweep says that and counts nothing.
        for line in self.sweep():
            self.assertNotIn("used up", line)
        self.assertEqual(rounds_started(self.gh), [])
        line = start_conflict_round(
            self.gh, 6, "main", "nexkit.yml", "main", self.LIMIT, left=False
        )
        self.assertIn("so a person decides", line)
        self.assertNotIn("used up", line)

    def test_a_github_error_while_the_count_is_read_starts_no_round_and_is_tried_again(self):
        self.store(self.LIMIT)
        errors = (
            GitHubError(403, "API rate limit exceeded for installation ID 1"),
            GitHubError(502, "Bad Gateway"),
        )
        for error in errors:
            with self.subTest(status=error.status):
                # The engine leaves no round, so only the read of the stored count is left.
                with (
                    mock.patch("nexkit.host.base_moved", return_value="none"),
                    mock.patch.object(item_state, "find", side_effect=error),
                ):
                    lines = self.sweep()
                self.assertEqual(len(lines), 1, lines)
                self.assertTrue(
                    lines[0].startswith("Could not check #6 for conflicts with `main`"), lines
                )
                self.assertNotIn("a person decides", lines[0])
                self.assertEqual(rounds_started(self.gh), [])

    def test_a_round_and_an_update_need_the_engines_answer(self):
        with self.assertRaises(TypeError):
            start_conflict_round(self.gh, 6, "main", "nexkit.yml", "main", self.LIMIT)
        target = {"pr": 6, "head": "a" * 40, "base": "main"}
        with self.assertRaises(TypeError):
            update_branch(self.gh, target, {}, self.LIMIT, "nexkit.yml", "main")


class ReviewAfterMergeUpdateTest(unittest.TestCase):
    """A merge that GitHub refused as behind stores the update that it asks for (`accept_answer`),
    and the review that follows the update stores the update's result for that pending action."""

    NEW = "e" * 40

    def test_the_review_stores_the_result_of_the_pending_update_and_starts(self):
        gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5)
        cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 2})
        store_pending(gh, cfg, 5, 6, HEAD)
        refusal = {"accepted": False, "refusal": "behind", "text": "x"}
        answer = host.accept_answer(gh, cfg, 5, 6, refusal, write=True)
        self.assertEqual(answer[0], "update")
        found = item_state.read(gh, 5)[1]
        self.assertEqual([a["kind"] for a in found["pending"]], ["updateChange"])
        # The update moved the head, and its review is dispatched.
        gh.pulls[6]["head"]["sha"] = self.NEW
        inputs = {"command": "review", "number": "6", "note": "", "auto": "true,carry"}
        event = {"inputs": inputs, "sender": {"login": BOT_LOGIN}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "2001"}):
            decision = route(gh, "workflow_dispatch", event, inputs, cfg=cfg)
        self.assertEqual(decision["action"], "review")
        after = item_state.read(gh, 5)[1]
        self.assertEqual(after["rounds"]["updates"], 1)
        self.assertEqual([a["kind"] for a in after["pending"]], ["runChecks"])
        self.assertEqual(after["pending"][0]["changeVersion"], self.NEW)
        self.assertEqual(after["change"]["version"], self.NEW)


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5)
        self.cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 3})

    def test_pushes_to_the_default_branch(self):
        event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
        self.assertEqual(
            route(self.gh, "push", event),
            {"action": "maintain", "task": "conflicts", "base": "main"},
        )
        event["ref"] = "refs/heads/feature"
        self.assertEqual(route(self.gh, "push", event)["action"], "none")

    def test_a_persons_command_waits_while_the_implement_round_runs(self):
        go = {"command": "go", "url": "https://github.com/acme/app/actions/runs/40"}
        self.gh.comment(5, render_run({**go, "status": "running"}))
        self.gh.runs[40] = {"status": "in_progress"}
        round_stored(
            self.gh,
            self.cfg,
            5,
            6,
            state="working",
            pending=[engine_run("implement", "a" * 40)],
            attention=None,
        )
        for event_name, event in (
            ("issue_comment", comment_event(6, "/nexkit fix Tidy it", on_pull=True)),
            (
                "pull_request_review",
                {
                    "action": "submitted",
                    "pull_request": {"number": 6},
                    "review": {"state": "changes_requested", "user": {"login": "alice"}},
                },
            ),
        ):
            decision = route(self.gh, event_name, event, cfg=self.cfg)
            self.assertEqual((decision["action"], decision["reply_to"]), ("none", 6))
            self.assertIn(
                "[implement round](https://github.com/acme/app/actions/runs/40)", decision["reason"]
            )
            self.assertIn("one NexKit round at a time", decision["reason"])
        # The rounds that the implement round starts itself as it ends go on: its stored state
        # holds the checks that it asked for, which the dispatch carries out.
        round_stored(self.gh, self.cfg, 5, 6, head="a" * 40)
        inputs = {"command": "review", "number": "6", "note": "", "auto": "retry"}
        dispatch = route(
            self.gh, "workflow_dispatch", {"sender": {"login": BOT_LOGIN}}, inputs, cfg=self.cfg
        )
        self.assertEqual(dispatch["action"], "review")
        # Once it ended, its report left the pull request ready for a person, and the command runs.
        self.gh.comment(5, render_run({**go, "status": "success"}))
        comment, held = item_state.read(self.gh, 5)
        ready = {**held, "revision": held["revision"] + 1, "state": "ready", "pending": []}
        self.assertTrue(item_state.write(self.gh, 5, ready, (comment, held)))
        fix = route(
            self.gh, "issue_comment", comment_event(6, "/nexkit fix", on_pull=True), cfg=self.cfg
        )
        self.assertEqual(fix["action"], "fix")

    def test_a_conflict_round_records_the_base_commit(self):
        round_stored(self.gh, self.cfg, 5, 6, state="ready", pending=[], attention=ACCEPT_ATTENTION)
        self.gh.branches["main"] = "e" * 40
        inputs = {"command": "fix", "number": "6", "note": "Merge", "auto": "conflicts"}
        decision = route(
            self.gh, "workflow_dispatch", {"sender": {"login": BOT_LOGIN}}, inputs, cfg=self.cfg
        )
        self.assertEqual(decision["base_sha"], "e" * 40)
        self.assertTrue(decision["conflicts"])

    def used_up(self):
        """A `ready` pull request that conflicts, whose conflict rounds are all used."""
        limit = self.cfg["conflicts"]["max_rounds"]
        round_stored(
            self.gh,
            self.cfg,
            5,
            6,
            state="ready",
            pending=[],
            attention=ACCEPT_ATTENTION,
            rounds={"conflicts": limit},
        )
        self.gh.pulls[6]["mergeable"] = False
        return limit

    def test_a_conflict_round_that_is_used_up_ends_quietly_for_nexkits_own_dispatch(self):
        limit = self.used_up()
        inputs = {"command": "fix", "number": "6", "note": "Merge", "auto": "conflicts"}
        decision = route(
            self.gh, "workflow_dispatch", {"sender": {"login": BOT_LOGIN}}, inputs, cfg=self.cfg
        )
        self.assertEqual((decision["action"], decision["reply_to"]), ("none", None))
        self.assertIn(f"its {limit} automatic conflict rounds are used up", decision["reason"])
        self.assertNotIn(host.DECLINED_MERGE_DO.format(pull=6), decision["reason"])
        self.assertNotIn("merge", decision["reason"].replace("conflict", "").lower())

    def test_a_persons_fix_that_the_engine_refuses_still_gets_a_reply(self):
        self.used_up()
        # An `accepting` item takes no `/nexkit fix`: the person who asked gets the reply.
        restate(self.gh, 5, state="accepting", pending=[], attention=None)
        decision = route(
            self.gh, "issue_comment", comment_event(6, "/nexkit fix", on_pull=True), cfg=self.cfg
        )
        self.assertEqual(decision["action"], "none")
        self.assertEqual(decision["reply_to"], 6)


class ConcurrentStartTests(unittest.TestCase):
    """A push to the default branch and a sweep look at a conflicting pull request at the
    same moment, before either records its start: both start a conflict round."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5)
        self.gh.pulls[6]["mergeable"] = False
        self.cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 3})
        row = {"round": 1, "trigger": "fix", "url": "https://x/6/1", "status": "success"}
        self.gh.comment(6, render_run(row))
        round_stored(self.gh, self.cfg, 5, 6, state="ready", pending=[], attention=ACCEPT_ATTENTION)

    def test_the_second_conflict_round_started_at_the_same_time_runs_nothing(self):
        read, seen = self.gh.comments, {}

        def stale(number):
            # Each starter reads the comments before the other one writes its start.
            return copy.deepcopy(seen.setdefault(number, copy.deepcopy(read(number))))

        with mock.patch.object(self.gh, "comments", side_effect=stale):
            for _ in range(2):
                resolve_conflicts(self.gh, "main", "nexkit.yml", "main", 3, delay=0, cfg=self.cfg)
        started = [d["inputs"] for d in rounds_started(self.gh)]
        self.assertEqual(len(started), 2)
        # The first runs and ends on this base commit.
        sender = {"sender": {"login": BOT_LOGIN}}
        first = route(self.gh, "workflow_dispatch", sender, started[0], cfg=self.cfg)
        self.assertEqual(first["action"], "fix")
        row = {"round": 2, "url": "https://x/6/2", "status": "failure", "outcome": "agent_blocked"}
        row.update(trigger="fix (auto, conflicts)", conflicts=True, base_sha=first["base_sha"])
        self.gh.comment(6, render_run(row))
        # The second, which waited behind it in the pull request's group, runs nothing, and
        # asks the engine nothing: the item's stored state stays as it was.
        stored = item_state.read(self.gh, 5)
        second = route(self.gh, "workflow_dispatch", sender, started[1], cfg=self.cfg)
        after = item_state.read(self.gh, 5)
        self.assertEqual(after[1]["revision"], stored[1]["revision"])
        self.assertEqual(after[1]["pending"], stored[1]["pending"])
        self.assertEqual((second["action"], second["reply_to"]), ("none", None))
        self.assertIn("A conflict round already ran on `main`", second["reason"])
        # A round that resumes or retries it, or starts once more after it ended without a
        # report, goes on.
        for auto in ("conflicts,resume", "conflicts,retry"):
            again = route(
                self.gh, "workflow_dispatch", sender, {**started[1], "auto": auto}, cfg=self.cfg
            )
            self.assertEqual(again["action"], "fix", auto)
        # The stored state holds the round the reports and the resumes left, which the sweep's
        # lost-run detection ends; here that end is stored by hand.
        self.gh.issue_comments[6][-1]["body"] = render_run({**row, "outcome": "lost"})
        restate(self.gh, 5, state="ready", pending=[], waits=[], recentEvents=[])
        self.assertEqual(
            route(self.gh, "workflow_dispatch", sender, started[1], cfg=self.cfg)["action"], "fix"
        )
        # After the base branch moves, a new round goes on too.
        self.gh.issue_comments[6][-1]["body"] = render_run(row)
        restate(self.gh, 5, state="ready", pending=[], waits=[], recentEvents=[])
        self.gh.branches["main"] = "e" * 40
        self.assertEqual(
            route(self.gh, "workflow_dispatch", sender, started[1], cfg=self.cfg)["action"], "fix"
        )


MUL_TOP = "def mul(a, b):\n    return a * b\n\n\n"
DIV = "\n\ndef div(a, b):\n    return a / b\n"
DIV_TOP = "def div(a, b):\n    return a / b\n\n\n"


class UpToDateTests(unittest.TestCase):
    def setUp(self):
        self.repos = GitRepos()
        self.repo = self.repos.clone("work")
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()
        self.repos.cleanup()

    def test_conflicts_with_base(self):
        self.repos.diverge()
        git(self.repo, "fetch", "-q", "origin")
        git(self.repo, "checkout", "-q", "-B", "nexkit/issue-5", "origin/nexkit/issue-5")
        self.assertTrue(agent.conflicts_with_base(self.repo, "main"))
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "reset", "-q", "--hard", "origin/main")
        self.assertFalse(agent.conflicts_with_base(self.repo, "main"))

    def checkout(self, branch="nexkit/issue-5"):
        git(self.repo, "fetch", "-q", "origin")
        git(self.repo, "checkout", "-q", "-B", branch, f"origin/{branch}")

    def run_agent(self, context=None, **fields):
        (self.out / "context.json").write_text(json.dumps(context or {}))
        d = decision("fix", pr=6, target=6, head=HEAD, auto=True, **fields)
        env = {"NEXKIT_DECISION": json.dumps(d), "NEXKIT_CONFIG": json.dumps(make_config())}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            cli.main(["agent", "--repo", str(self.repo), "--out", str(self.out)])
        return json.loads((self.out / "result.json").read_text())

    def test_a_conflict_round_without_a_conflict_runs_nothing(self):
        self.repos.push_commit("dev", "nexkit/issue-5", {"calc.py": CALC + SUB}, "Add sub")
        self.checkout()
        self.assertEqual(self.run_agent(conflicts=True)["status"], "up_to_date")

    def moved_file(self):
        """Both sides move `calc.py` to `lib/calc.py` and edit it differently. Git follows the
        renames and merges cleanly, while a merge that does not follow them sees an add/add
        conflict at the new path, as GitHub's mergeability check does. Return the base commit."""
        body = "".join(f"def f{n}(a, b):\n    return a + {n}\n\n\n" for n in range(20))
        self.repos.push_commit("dev", "main", {"calc.py": body}, "Grow calc")
        self.repos.push_commit(
            "dev", "nexkit/issue-5", {"calc.py": None, "lib/calc.py": body + SUB}, "Move, sub"
        )
        base = self.repos.push_commit(
            "dev", "main", {"calc.py": None, "lib/calc.py": MUL_TOP + body}, "Move, mul"
        )
        self.checkout()
        git(self.repo, "fetch", "-q", "origin")
        merged = git(self.repo, "merge-tree", "--write-tree", "HEAD", base)
        self.assertEqual(len(merged.split()), 1)  # clean: a tree id alone
        plain = subprocess.run(
            ["git", "-c", "merge.renames=false", "merge-tree", "--write-tree", "HEAD", base],
            cwd=self.repo,
            capture_output=True,
            text=True,
        )
        self.assertEqual(plain.returncode, 1)
        self.assertIn("CONFLICT (add/add)", plain.stdout)
        return base

    def test_a_clean_merge_that_github_reports_as_a_conflict_is_merged_alone(self):
        base = self.moved_file()
        result = self.run_agent({"reported_conflict": True}, conflicts=True)
        self.assertEqual(
            {key: result[key] for key in ("status", "start_base", "conflicts")},
            {"status": "done", "start_base": base, "conflicts": []},
        )
        self.assertEqual(result["changed_files"], ["lib/calc.py"])
        self.assertTrue((self.out / "changes.patch").read_bytes())
        self.assertEqual(
            protocol.check(
                json.loads((self.out / "run.json").read_text()),
                "actions/runAgent.result.schema.json",
                "run",
            ),
            [],
        )

    def test_a_clean_merge_that_github_does_not_report_runs_nothing(self):
        self.moved_file()
        for context in ({}, {"reported_conflict": False}):
            with self.subTest(context=context):
                self.assertEqual(self.run_agent(context, conflicts=True)["status"], "up_to_date")
                self.assertEqual(git(self.repo, "status", "--porcelain"), "")  # nothing merged

    def test_a_branch_that_holds_the_base_runs_nothing_whatever_github_reports(self):
        self.repos.push_commit("dev", "nexkit/issue-5", {"calc.py": CALC + SUB}, "Add sub")
        self.checkout()
        result = self.run_agent({"reported_conflict": True}, conflicts=True)
        self.assertEqual(result["status"], "up_to_date")

    def test_a_change_the_base_branch_already_holds_runs_nothing(self):
        self.repos.push_commit("dev", "nexkit/issue-5", {"calc.py": CALC + SUB}, "Add sub")
        self.repos.push_commit("dev", "main", {"README.md": "Calc\n"}, "Readme")
        # Another pull request makes the same change while it adds `mul` to the same file.
        brought = self.repos.push_commit("dev", "main", {"calc.py": MUL_TOP + CALC + SUB}, "Both")
        base = self.repos.push_commit(
            "dev", "main", {"calc.py": DIV_TOP + MUL_TOP + CALC + SUB}, "Add div"
        )
        self.checkout()
        result = self.run_agent()
        self.assertEqual(
            {key: result[key] for key in ("status", "merge_base", "on_base")},
            {"status": "already_on_base", "merge_base": base, "on_base": brought},
        )
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")  # nothing merged

    def test_a_change_of_its_own_goes_on(self):
        self.repos.push_commit("dev", "nexkit/issue-5", {"calc.py": CALC + SUB + DIV}, "Sub, div")
        both = self.repos.push_commit("dev", "main", {"calc.py": MUL_TOP + CALC + SUB}, "Both")
        self.checkout()
        self.assertIsNone(agent.on_base(self.repo, "main"))
        # Once its own commits drop what `main` lacks, `main` holds all of it.
        self.repos.push_commit("dev", "nexkit/issue-5", {"calc.py": CALC + SUB}, "Drop div")
        self.checkout()
        self.assertEqual(agent.on_base(self.repo, "main")["on_base"], both)


class ConflictReportTests(RoundCase):
    def test_a_round_whose_change_is_already_on_base_closes_and_gives_its_round_back(self):
        self.gh.comment(6, render_state(empty_state(5)))
        found = {
            "stage": "fix",
            "status": "already_on_base",
            "summary": "",
            "error": "`main` already holds the change of this pull request.",
            "merge_base": "c" * 40,
            "on_base": "b" * 40,
        }
        self.write("nexkit-agent", "result.json", found)
        d = decision("fix", pr=6, target=6, head=HEAD, auto=True)
        # The engine counts the automatic round on its way.
        self.store_round(d, None, HEAD, False)
        store_fields(self.gh, 5, rounds={"counted": 1})
        outcome = self.run_report(d=d, stored=True)
        self.assertEqual(outcome["outcome"], "already_on_base")
        self.assertEqual(self.gh.pulls[6]["state"], "closed")
        self.assertEqual(self.gh.issues[5]["state_reason"], "completed")
        self.assertFalse(self.gh.merged)
        [row] = self.gh.run_comments(6)
        self.assertEqual(
            (row["run"]["status"], row["run"]["outcome"], row["run"]["on_base"]),
            ("success", "already_on_base", "b" * 40),
        )
        self.assertIn(
            f"already holds the change of this pull request, brought by {'b' * 40}", row["body"]
        )
        self.assertEqual(counted(self.gh, 5), 0)

    def up_to_date(self, cfg, review="same", **rounds):
        """A conflict round on pull request 6 whose agent job found nothing to do, reported
        under `cfg` with the item's fix round stored as pending and its last review of the head
        (`same`), of an earlier version (`earlier`) or `rounds`' own."""
        version = HEAD if review == "same" else "b" * 40
        last = {"round": 1, "version": version, "verdict": "approve", "findings": []}
        round_stored(
            self.gh,
            cfg,
            5,
            6,
            HEAD,
            state="fixing",
            pending=[engine_run("fix", HEAD)],
            rounds={"lastReview": last, "criteria": ["met"], "conflicts": 1, **rounds},
        )
        self.write("nexkit-agent", "result.json", agent.up_to_date("main"))
        d = decision("fix", pr=6, target=6, head=HEAD, auto=True, conflicts=True)
        return self.run_report(d=d, cfg=cfg, published=False)

    def test_an_up_to_date_round_succeeds_without_changes(self):
        cfg = make_config(merge={"auto": False})
        outcome = self.up_to_date(cfg)
        self.assertEqual(outcome["outcome"], "up_to_date")
        self.assertIsNone(outcome["attention"])
        [row] = self.gh.run_comments(6)
        self.assertEqual(row["run"]["status"], "success")
        self.assertEqual(row["run"]["trigger"], "fix (auto, conflicts)")
        self.assertNotIn("attention", row["run"])
        self.assertIn("merges cleanly into this pull request now", row["body"])
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual(stored["state"], "ready")
        self.assertEqual([a for a in stored["pending"] if a["kind"] == "runAgent"], [])
        self.assertEqual(rounds_started(self.gh), [])

    def test_an_up_to_date_round_with_a_review_of_another_commit_starts_a_review(self):
        outcome = self.up_to_date(make_config(merge={"auto": True}), review="earlier")
        self.assertEqual(outcome["outcome"], "up_to_date")
        self.assertIsNone(outcome["attention"])
        [dispatch] = rounds_started(self.gh)
        inputs = {"command": "review", "number": "6", "note": "", "auto": "true"}
        self.assertEqual(dispatch["inputs"], inputs)
        [row] = self.gh.run_comments(6)
        self.assertEqual(row["run"]["next"], inputs)
        self.assertIn(f"started `/nexkit review` on `{HEAD[:7]}`", row["body"])
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual(stored["state"], "checking")
        self.assertEqual(self.gh.merged, [])

    def test_an_up_to_date_round_sends_its_review_only_after_its_comment_holds_it(self):
        seen = saved_before_dispatch(self.gh, 6)
        self.up_to_date(make_config(merge={"auto": True}), review="earlier")
        inputs = {"command": "review", "number": "6", "note": "", "auto": "true"}
        self.assertEqual(seen, [(inputs, True)])

    def test_an_up_to_date_round_keeps_its_review_for_a_sweep_when_github_refuses_it(self):
        def refuse(*args, **kwargs):
            raise GitHubError(422, "Workflow does not have 'workflow_dispatch'")

        self.gh.dispatch = refuse
        outcome = self.up_to_date(make_config(merge={"auto": True}), review="earlier")
        # The report raises nothing and mentions nobody: a sweep sends the review again.
        self.assertEqual(outcome["outcome"], "up_to_date")
        self.assertIsNone(outcome["attention"])
        [row] = self.gh.run_comments(6)
        self.assertEqual(
            row["run"]["next"], {"command": "review", "number": "6", "note": "", "auto": "true"}
        )
        self.assertNotIn("attention", row["run"])
        self.assertIn(f"started `/nexkit review` on `{HEAD[:7]}`", row["body"])

    def test_an_up_to_date_round_merges_a_pull_request_that_passed_with_automatic_merging(self):
        outcome = self.up_to_date(make_config(merge={"auto": True}))
        self.assertEqual(outcome["outcome"], "merged")
        self.assertEqual(self.gh.merged, [(6, HEAD, "squash")])
        [row] = self.gh.run_comments(6)
        self.assertEqual(row["run"]["outcome"], "merged")

    def test_an_up_to_date_round_with_no_pending_fix_run_asks_a_person(self):
        cfg = make_config(merge={"auto": True})
        round_stored(self.gh, cfg, 5, 6, HEAD, state="ready", pending=[])
        self.write("nexkit-agent", "result.json", agent.up_to_date("main"))
        d = decision("fix", pr=6, target=6, head=HEAD, auto=True, conflicts=True)
        outcome = self.run_report(d=d, cfg=cfg, published=False)
        self.assertEqual(outcome["outcome"], "up_to_date")
        self.assertIn("refused to decide", outcome["attention"])
        [row] = self.gh.run_comments(6)
        self.assertEqual(row["run"]["attention"], outcome["attention"])
        self.assertEqual(self.gh.merged, [])

    def test_an_up_to_date_round_keeps_the_count_of_automatic_fix_rounds(self):
        cfg = make_config(merge={"auto": False})
        self.up_to_date(cfg, counted=1)
        self.assertEqual(counted(self.gh, 5), 1)
        self.assertEqual(item_state.read(self.gh, 5)[1]["state"], "ready")

    def test_a_merge_refused_for_a_conflict_starts_a_conflict_round(self):
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Pull Request is not mergeable")
        self.gh.pulls[6]["mergeable"] = False
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        self.assertEqual(self.run_report(cfg=cfg)["outcome"], "conflict_fix")
        [dispatch] = rounds_started(self.gh)
        self.assertEqual(dispatch["inputs"]["auto"], "conflicts")
        [row] = self.gh.run_comments(6)
        self.assertIn("It conflicts with `main`. Started an automatic round on #6", row["body"])

    def test_a_conflict_round_of_a_reporting_round_is_sent_after_its_comment_holds_it(self):
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Pull Request is not mergeable")
        self.gh.pulls[6]["mergeable"] = False
        seen = saved_before_dispatch(self.gh, 6)
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        self.assertEqual(self.run_report(cfg=cfg)["outcome"], "conflict_fix")
        [(inputs, recorded)] = seen
        self.assertEqual(inputs["auto"], "conflicts")
        self.assertTrue(recorded)

    def test_a_conflict_round_that_github_refuses_to_start_stays_recorded_for_a_sweep(self):
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Pull Request is not mergeable")
        self.gh.pulls[6]["mergeable"] = False
        self.gh.dispatch_errors["nexkit.yml"] = GitHubError(503, "Service Unavailable")
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "conflict_fix")
        self.assertIsNone(outcome.get("attention"))
        [row] = self.gh.run_comments(6)
        self.assertEqual(row["run"]["next"]["auto"], "conflicts")
        self.assertTrue(row["run"]["conflicts_started"])

    def refused_while_running(self, *runs, max_rounds=3, d=None):
        """A merge refused for a conflict, reported by a round whose own comment still says
        running."""
        os.environ["GITHUB_RUN_ID"] = "1"  # the id the next report runs as
        for run in runs:
            self.gh.comment(6, render_run(run))
        own = {"round": len(runs) + 1, "trigger": "review", "url": run_url(), "status": "running"}
        if d and d.get("conflicts"):
            own.update(trigger="fix (auto, conflicts)", conflicts=True, base_sha=d["base_sha"])
        self.gh.comment(6, render_run(own))
        # A fix round's result fits its schema, so that the round is stored as published.
        self.candidate(output=FIX_OUTPUT if d else None)
        self.gh.merge_error = GitHubError(405, "Pull Request has merge conflicts")
        self.gh.pulls[6]["mergeable"] = False
        conflicts = {"auto_resolve": True, "max_rounds": max_rounds}
        cfg = make_config(merge={"auto": True}, conflicts=conflicts)
        return self.run_report(cfg=cfg, **({"d": d} if d else {}))["outcome"]

    def tried(self, sha):
        return {
            "round": 1,
            "trigger": "fix (auto, conflicts)",
            "url": "https://x/1",
            "status": "failure",
            "conflicts": True,
            "base_sha": sha,
        }

    def test_the_reporting_round_does_not_block_its_own_conflict_round(self):
        self.assertEqual(self.refused_while_running(), "conflict_fix")
        [dispatch] = rounds_started(self.gh)
        self.assertEqual(dispatch["inputs"]["auto"], "conflicts")

    def test_a_refused_merge_tries_each_base_commit_once(self):
        # The conflict round itself reports: the base branch did not move since it started.
        d = decision("fix", pr=6, target=6, head=HEAD, auto=True, conflicts=True)
        d["base_sha"] = BASE_SHA
        self.assertEqual(self.refused_while_running(d=d), "merge_refused")
        self.assertFalse(rounds_started(self.gh))

    def test_a_refused_merge_tries_again_after_another_round_ended(self):
        # A review round ran after the conflict round on the same base commit.
        self.assertEqual(self.refused_while_running(self.tried(BASE_SHA)), "conflict_fix")
        [row] = [r for r in self.gh.run_comments(6) if r["run"]["url"] == run_url()]
        self.assertEqual(row["run"]["conflicts_started"], BASE_SHA)

    def test_a_refused_merge_keeps_the_round_limit(self):
        # The conflict round that the comment records is one the stored state counts.
        self.store_round()
        restate(self.gh, 5, rounds={**item_state.read(self.gh, 5)[1]["rounds"], "conflicts": 1})
        outcome = self.refused_while_running(self.tried("e" * 40), max_rounds=1)
        self.assertEqual(outcome, "merge_refused")
        self.assertFalse(rounds_started(self.gh))
        self.assertIn("conflict rounds are used up", self.gh.run_comments(6)[-1]["body"])

    def test_a_round_that_stopped_on_an_error_leaves_its_conflict_to_a_person(self):
        # `main` moved while a fix round ran, and the round stopped on an error without trying
        # a merge. Its end sweeps, also without autopilot, but the item failed, and the engine
        # leaves a failed item to a person, so the sweep starts no conflict round.
        self.gh.pulls[6]["mergeable"] = False
        self.write("nexkit-agent", "result.json", {"status": "error", "error": "No change."})
        d = decision("fix", pr=6, target=6, head=HEAD, auto=True)
        cfg = make_config(conflicts={"auto_resolve": True})
        self.assertEqual(self.run_report(d=d, cfg=cfg, published=False)["outcome"], "agent_error")
        [sweep] = self.gh.dispatches
        with mock.patch("nexkit.maintain.time.sleep"):
            maintain(
                self.gh,
                route(self.gh, "workflow_dispatch", {}, sweep["inputs"]),
                cfg,
                workflow="nexkit.yml",
                ref="main",
            )
        self.assertEqual(rounds_started(self.gh), [])

    def test_the_end_of_a_run_sweeps_for_conflicts_unless_a_round_is_on_its_way(self):
        from nexkit import autopilot

        cfg = make_config(conflicts={"auto_resolve": True})

        def sweeps(outcome):
            self.gh.dispatches.clear()
            autopilot.after_run(self.gh, cfg, {"issue": 5}, outcome, "nexkit.yml", "main")
            return len(self.gh.dispatches)

        self.assertEqual([sweeps(o) for o in ("ready", "agent_error", "needs_human")], [1, 1, 1])
        self.assertEqual([sweeps(o) for o in ("auto_fix", "conflict_fix", "paused")], [0, 0, 0])
        # A run whose report did not finish sweeps too, after it ended.
        self.gh.dispatches.clear()
        autopilot.after_unreported(self.gh, cfg, "nexkit.yml", "main", 40)
        self.assertEqual(self.gh.dispatches[0]["inputs"]["note"], "after run 40")
        self.gh.dispatches.clear()
        autopilot.after_run(self.gh, make_config(), {"issue": 5}, "ready", "nexkit.yml", "main")
        self.assertFalse(self.gh.dispatches)

    def test_a_merge_refused_for_another_reason_waits_for_a_person(self):
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Required approving review")
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        self.assertNotEqual(self.run_report(cfg=cfg)["outcome"], "conflict_fix")
        self.assertFalse(rounds_started(self.gh))

    def test_a_merge_checks_the_other_pull_requests(self):
        self.gh.add_issue(4)
        self.gh.add_pull(7, 4)
        self.gh.pulls[7]["mergeable"] = False
        round_stored(
            self.gh, make_config(), 4, 7, state="ready", pending=[], attention=ACCEPT_ATTENTION
        )
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.run_report(cfg=make_config(merge={"auto": True}))
        self.assertFalse(rounds_started(self.gh))  # off by default
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        self.reopened(cfg)  # the first merge closed it
        self.run_report(cfg=cfg)
        self.assertEqual([d["inputs"]["number"] for d in rounds_started(self.gh)], ["7"])
        row = self.gh.run_comments(6)[-1]
        self.assertIn("Started an automatic round on #7 to merge `main`.", row["body"])

    def test_a_merge_skips_another_pull_request_whose_round_is_running(self):
        self.gh.add_issue(4)
        self.gh.add_pull(7, 4)
        self.gh.pulls[7]["mergeable"] = False
        self.gh.comment(
            7,
            render_run({"round": 1, "trigger": "fix", "url": "https://x/7/1", "status": "running"}),
        )
        head = self.gh.pull(7)["head"]["sha"]
        round_stored(
            self.gh,
            make_config(),
            4,
            7,
            state="fixing",
            pending=[engine_run("fix", head)],
            attention=None,
        )
        self.candidate()
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        self.assertEqual(self.run_report(cfg=cfg)["outcome"], "merged")
        self.assertFalse(rounds_started(self.gh))


# A refusal in words NexKit does not read, so only GitHub's data can say why.
UNKNOWN_REFUSAL = GitHubError(405, "Merge refused.")


class MergeRefusalTests(RoundCase):
    """Refusals of the automatic merge that pass by themselves or by NexKit's own rounds."""

    def setUp(self):
        super().setUp()
        sleep = mock.patch("nexkit.report.time.sleep")
        self.sleeps = sleep.start()
        self.addCleanup(sleep.stop)
        # The base branch's rules require `e2e`, a job of the repository's CI that has not
        # reported on the approved head yet.
        self.gh.required = {"e2e"}
        self.cfg = make_config(
            merge={"auto": True},
            conflicts={"auto_resolve": True, "max_rounds": 1},
            autopilot={"enabled": True},
            notify=["olivia"],
        )

    def test_a_merge_refused_because_the_base_branch_moved_is_tried_again(self):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.required = set()
        modified = GitHubError(405, "Base branch was modified. Review and try the merge again.")
        merge = self.gh.merge

        def refuse(times):
            """`gh.merge` that refuses `times` times, while another merge moves `main`."""
            left = [times]

            def merged(number, sha, method="squash"):
                if not left[0]:
                    return merge(number, sha, method)
                left[0] -= 1
                self.gh.branches["main"] = f"{left[0]}" * 40
                raise modified

            return merged

        with mock.patch.object(self.gh, "merge", side_effect=refuse(2)):
            outcome = self.run_report(cfg=self.cfg)
        self.assertEqual(outcome["outcome"], "merged")
        self.assertIn("at try 3", outcome["summary"])
        self.assertEqual(self.gh.issues[5]["state"], "closed")
        # Three refusals in a row: a person decides.
        self.reopened(self.cfg)
        with mock.patch.object(self.gh, "merge", side_effect=refuse(3)):
            self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "merge_refused")
        # The same words while the base branch stays where it was: no other try.
        self.reopened(self.cfg)
        self.gh.merge_error = [modified]
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "merge_refused")
        self.assertEqual(len(self.sleeps.call_args_list), 4)

    def test_a_merge_refused_because_the_head_moved_reviews_the_new_head(self):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.merge_error = GitHubError(
            409, "Head branch was modified. Review and try the merge again."
        )
        # The round checked `b`, which the item's state holds; then the branch moved on.
        self.gh.pulls[6]["head"]["sha"] = "b" * 40
        round_stored(self.gh, self.cfg, 5, 6, head="b" * 40)
        self.gh.pulls[6]["head"]["sha"] = "c" * 40
        outcome = self.run_report(cfg=self.cfg, head="b" * 40)
        self.assertEqual(outcome["outcome"], "head_moved")
        self.assertIsNone(outcome.get("attention"))
        self.assertIn(
            "The branch moved to `ccccccc` after this round checked it", outcome["summary"]
        )
        # The review is the next round; no sweep starts, and nobody is mentioned.
        [dispatch] = self.gh.dispatches
        self.assertEqual(
            dispatch["inputs"], {"command": "review", "number": "6", "note": "", "auto": "true"}
        )
        self.assertFalse(self.gh.comments_matching(5, "@olivia"))
        self.assertFalse(self.gh.comments_matching(6, "@olivia"))

    def merge(self, head="c" * 40):
        """`merge_pull` for the pull request that checked `head`: its outcome, text and the
        events the engine heard."""
        from nexkit import host
        from nexkit.report import merge_pull
        from tests.test_report import WORKFLOW

        self.target = {"pr": 6, "head": head, "issue": 5, "base": "main", "sends": []}
        store_pending(self.gh, self.cfg, 5, 6, head)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            outcome, text = merge_pull(self.gh, self.cfg, self.target, {}, "", WORKFLOW, "main")
        return outcome, text, [call.args[1] for call in step.call_args_list]

    def refusals(self, events):
        return [event["result"]["refusal"] for event in events if event["kind"] == "actionFinished"]

    def test_the_new_head_is_sent_to_the_engine_before_a_moved_head_is_reviewed(self):
        self.gh.merge_error = GitHubError(409, "Head branch was modified.")
        self.gh.pulls[6]["head"]["sha"] = "d" * 40
        outcome, _, events = self.merge(head="b" * 40)
        self.assertEqual(outcome, "head_moved")
        self.assertEqual([event["kind"] for event in events], ["changeObserved", "actionFinished"])
        self.assertEqual(events[0]["version"], "d" * 40)
        self.assertEqual(self.refusals(events), ["headMoved"])
        # The round that called it sends the review once its comment holds it.
        [(inputs, kind)] = self.target["sends"]
        self.assertEqual(inputs["command"], "review")
        self.assertEqual(kind, "review after a branch update")
        self.assertEqual(self.gh.dispatches, [])

    def test_a_moved_head_that_could_not_be_read_is_a_person_s(self):
        self.cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": False})
        self.gh.merge_error = GitHubError(409, "Head branch was modified.")
        pull = self.gh.pull
        refused = []

        def read(number):
            if refused:
                raise GitHubError(502, "down")
            return pull(number)

        def merge(number, sha, method="squash"):
            refused.append(number)
            raise self.gh.merge_error

        with mock.patch.object(self.gh, "pull", side_effect=read):
            with mock.patch.object(self.gh, "merge", side_effect=merge):
                outcome, text, events = self.merge(head="b" * 40)
        self.assertEqual(outcome, "merge_refused")
        self.assertEqual(self.refusals(events), ["headMoved"])
        self.assertEqual([event["kind"] for event in events], ["actionFinished"])
        self.assertIn("NexKit could not start a review: GitHub API 502: down", text)
        self.assertEqual(self.gh.dispatches, [])

    def test_a_409_on_the_head_that_was_checked_is_a_person_s(self):
        self.gh.merge_error = GitHubError(409, "Head branch was modified.")
        outcome, text, events = self.merge()
        self.assertEqual(outcome, "merge_refused")
        self.assertEqual(self.refusals(events), ["headMoved"])
        self.assertIn("its head did not move", self.target["found"]["refused"][1])
        self.assertEqual(self.gh.dispatches, [])

    def test_a_moved_head_is_reviewed_after_its_comment_holds_the_review(self):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.merge_error = GitHubError(409, "Head branch was modified.")
        round_stored(self.gh, self.cfg, 5, 6, head="b" * 40)
        self.gh.pulls[6]["head"]["sha"] = "c" * 40
        seen = saved_before_dispatch(self.gh, 6)
        self.assertEqual(self.run_report(cfg=self.cfg, head="b" * 40)["outcome"], "head_moved")
        inputs = {"command": "review", "number": "6", "note": "", "auto": "true"}
        self.assertEqual(seen, [(inputs, True)])

    def test_a_review_of_a_moved_head_that_could_not_be_started_asks_nobody(self):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.merge_error = GitHubError(409, "Head branch was modified.")
        round_stored(self.gh, self.cfg, 5, 6, head="b" * 40)
        self.gh.pulls[6]["head"]["sha"] = "c" * 40
        self.gh.dispatch_errors["nexkit.yml"] = GitHubError(503, "Service Unavailable")
        outcome = self.run_report(cfg=self.cfg, head="b" * 40)
        self.assertEqual(outcome["outcome"], "head_moved")
        self.assertIsNone(outcome.get("attention"))
        [row] = self.gh.run_comments(6)
        self.assertEqual(
            row["run"]["next"], {"command": "review", "number": "6", "note": "", "auto": "true"}
        )
        self.assertNotIn("attention", row["run"])
        self.assertFalse(self.gh.comments_matching(5, "@olivia"))
        self.assertFalse(self.gh.comments_matching(6, "@olivia"))

    def test_the_outcome_of_a_moved_head_follows_the_engine(self):
        from nexkit import host

        self.gh.merge_error = GitHubError(409, "Head branch was modified.")
        self.gh.pulls[6]["head"]["sha"] = "d" * 40
        with mock.patch.object(host, "accept_answer", side_effect=host.Refused("no")):
            outcome, text, _ = self.merge()
        self.assertEqual(outcome, "merge_refused")
        self.assertIn("refused to decide its next step", text)
        self.assertEqual(self.gh.dispatches, [])
        with mock.patch.object(host, "accept_answer", return_value=("person", {})):
            self.assertEqual(self.merge()[0], "merge_refused")
        self.assertEqual(self.gh.dispatches, [])

    def test_the_last_refusal_after_the_base_branch_kept_moving_is_transient(self):
        self.gh.required = set()
        modified = GitHubError(405, "Base branch was modified. Review and try the merge again.")
        left = [3]

        def merge(number, sha, method="squash"):
            left[0] -= 1
            self.gh.branches["main"] = f"{left[0]}" * 40
            raise modified

        with mock.patch.object(self.gh, "merge", side_effect=merge):
            outcome, _, events = self.merge()
        self.assertEqual(outcome, "merge_refused")
        self.assertEqual(self.refusals(events), ["transient"])

    def test_another_refusal_is_one_only_a_person_clears(self):
        self.gh.required = set()
        self.gh.merge_error = UNKNOWN_REFUSAL
        outcome, text, events = self.merge()
        self.assertEqual(outcome, "merge_refused")
        self.assertEqual(self.refusals(events), ["needsPerson"])
        self.assertIn("**What unblocks it:**", text)
        self.assertIn("refused", self.target["found"])

    def test_the_outcome_of_a_refusal_only_a_person_clears_follows_the_engine(self):
        from nexkit import host

        self.gh.required = set()
        self.gh.merge_error = UNKNOWN_REFUSAL
        _, plain, _ = self.merge()
        with mock.patch.object(host, "accept_answer", side_effect=host.Refused("no")):
            outcome, text, _ = self.merge()
        self.assertEqual(outcome, "merge_refused")
        self.assertIn("refused to decide its next step", text)
        self.assertNotIn("refused to decide its next step", plain)

    def test_an_implement_round_whose_review_failed_leaves_its_conflict_to_a_person(self):
        # The engine starts no conflict round for a failed item, though no conflict round was
        # used: the round's comment says a person decides, not that the rounds are used up.
        os.environ["GITHUB_RUN_ID"] = "1"  # the id the next report runs as
        self.gh.comment(5, render_run({"command": "go", "url": run_url(), "status": "running"}))
        self.candidate(review={"status": "error", "error": "Claude stopped (error_max_turns)."})
        self.gh.pulls[6]["mergeable"] = False
        cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 3})
        outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "review_failed")
        self.assertEqual(rounds_started(self.gh), [])
        text = self.gh.run_comments(6)[-1]["body"]
        self.assertIn("It conflicts with `main`.", text)
        self.assertIn("so a person decides", text)
        self.assertNotIn("are used up", text)

    def test_an_implement_round_that_ends_with_a_conflict_starts_its_conflict_round(self):
        os.environ["GITHUB_RUN_ID"] = "1"  # the id the next report runs as
        self.gh.comment(5, render_run({"command": "go", "url": run_url(), "status": "running"}))
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.pulls[6]["mergeable"] = False
        cfg = make_config(conflicts={"auto_resolve": True})
        outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "ready")
        [dispatch] = rounds_started(self.gh)
        self.assertEqual(
            (dispatch["inputs"]["number"], dispatch["inputs"]["auto"]), ("6", "conflicts")
        )
        self.assertIn(
            "It conflicts with `main`. Started an automatic round on #6", outcome["summary"]
        )
        # Its round comment, posted as it reports, records the start, so the sweep at its
        # end does not start the round twice.
        self.assertEqual(self.gh.run_comments(6)[-1]["run"]["conflicts_started"], "f" * 40)
        # The comment was posted just now: the fake dates a new comment long ago.
        self.gh.issue_comments[6][-1]["updated_at"] = iso(datetime.now(UTC))
        [sweep] = [d for d in self.gh.dispatches if d["inputs"]["command"] == "autopilot"]
        with mock.patch("nexkit.maintain.time.sleep"):
            maintain(
                self.gh,
                route(self.gh, "workflow_dispatch", {}, sweep["inputs"]),
                cfg,
                workflow="nexkit.yml",
                ref="main",
            )
        self.assertEqual(len(rounds_started(self.gh)), 1)
        # Without a conflict, nothing more starts.
        self.gh.dispatches.clear()
        self.gh.pulls[6]["mergeable"] = True
        self.run_report(cfg=cfg)
        self.assertFalse(rounds_started(self.gh))

    def test_an_implement_round_starts_its_conflict_round_only_when_the_engine_answers_one(self):
        os.environ["GITHUB_RUN_ID"] = "1"  # the id the next report runs as
        self.gh.comment(5, render_run({"command": "go", "url": run_url(), "status": "running"}))
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.pulls[6]["mergeable"] = False
        cfg = make_config(conflicts={"auto_resolve": True})
        with mock.patch.object(host, "base_moved", return_value="waits") as moved:
            outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "ready")
        self.assertFalse(rounds_started(self.gh))
        self.assertEqual(self.gh.cancelled, [])
        args = moved.call_args.args
        self.assertEqual((args[2], *args[5:]), (5, True, False))
        self.assertNotIn("Started an automatic round", outcome["summary"])

    def test_an_implement_round_whose_conflict_round_the_engine_refuses_starts_none(self):
        os.environ["GITHUB_RUN_ID"] = "1"  # the id the next report runs as
        self.gh.comment(5, render_run({"command": "go", "url": run_url(), "status": "running"}))
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.pulls[6]["mergeable"] = False
        cfg = make_config(conflicts={"auto_resolve": True})
        with mock.patch.object(host, "base_moved", side_effect=host.Refused("no")):
            outcome = self.run_report(cfg=cfg)
        self.assertFalse(rounds_started(self.gh))
        self.assertIn("refused to decide its next step", outcome["summary"])

    def test_a_merge_waiting_for_required_checks_is_merged_by_a_later_sweep(self):
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.candidate(output=IMPLEMENT_OUTPUT)
        pending = GitHubError(405, 'Required status check "e2e" is expected.')
        self.gh.merge_error = [pending]
        outcome = self.run_report(cfg=self.cfg)
        self.assertEqual(outcome["outcome"], "merge_waiting")
        self.assertIsNone(outcome.get("attention"))
        self.assertIn("The next autopilot sweep merges it", outcome["summary"])
        # The checks pass: the next sweep merges and closes the issue.
        self.gh.merge_error = None
        lines = play_sweep(self.gh, self.cfg)
        self.assertIn("#6: merged.", lines)
        self.assertEqual(self.gh.issues[5]["state"], "closed")
        row = self.gh.run_comments(6)[-1]
        self.assertEqual((row["run"]["outcome"], row["run"]["status"]), ("merged", "success"))

    def test_a_merge_waiting_for_checks_without_a_sweep_to_merge_it_waits_for_a_person(self):
        self.gh.add_milestone(1)
        pending = GitHubError(405, 'Required status check "e2e" is expected.')
        # Without autopilot, or outside its scope, a person merges it.
        manual = make_config(merge={"auto": True})
        for cfg in (manual, make_config(merge={"auto": True}, autopilot={"enabled": True})):
            self.gh.merge_error = [pending]
            self.candidate(output=IMPLEMENT_OUTPUT)
            if cfg is not manual:
                self.gh.issues[5]["milestone"] = None
                self.reopened(cfg)  # the second round starts after the first one ended
            outcome = self.run_report(cfg=cfg)
            self.assertEqual(outcome["outcome"], "merge_refused")
            self.assertIn("Merge it once they pass.", outcome["summary"])
            self.assertTrue(outcome["attention"])

    def test_a_failed_merge_step_says_so_and_the_sweep_goes_on(self):
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.merge_error = [GitHubError(405, 'Required status check "e2e" is expected.')]
        self.run_report(cfg=self.cfg)
        with mock.patch("nexkit.report.merge_pull", side_effect=GitHubError(502, "Bad")):
            lines = play_sweep(self.gh, self.cfg)
        self.assertIn("Could not merge the pull request of #6: GitHub API 502: Bad", lines)

    def waiting_merge(self):
        """An approved round of `#6` whose merge waits for the required check `e2e`."""
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.merge_error = [GitHubError(405, 'Required status check "e2e" is in progress.')]
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "merge_waiting")
        self.gh.dispatches.clear()

    def e2e_fails(self):
        """`e2e`, a job of the repository's CI, fails on the approved head in `make e2e`."""
        self.gh.commit_checks[HEAD] = [
            {"id": 77, "name": "e2e", "conclusion": "failure", "html_url": "https://job/77"},
            {"id": 78, "name": "lint", "conclusion": "success", "html_url": "https://job/78"},
        ]
        self.gh.logs[77] = b"##[group]Run make e2e\n##[error]Process completed with exit code 1.\n"
        self.gh.annotations[77] = [
            {"annotation_level": "failure", "title": "Cart > empties", "path": "e2e/cart.spec.ts"}
        ]
        self.gh.merge_error = GitHubError(405, 'Required status check "e2e" is failing.')

    def test_a_merge_waiting_whose_required_check_fails_gets_an_automatic_fix_round(self):
        from nexkit.context import _after_failed_checks
        from nexkit.state import read_state
        from tests.support import feedback as _feedback

        self.waiting_merge()
        self.e2e_fails()
        lines = play_sweep(self.gh, self.cfg)
        self.assertIn("#6: auto_fix.", lines)
        row = self.gh.run_comments(6)[-1]
        self.assertEqual((row["run"]["outcome"], row["run"]["status"]), ("auto_fix", "success"))
        self.assertIn(
            "Required check `e2e` failed on `ccccccc` while the merge waited for it. "
            "Starting automatic fix round 1 of 2.",
            row["body"],
        )
        [fix] = rounds_started(self.gh)
        self.assertEqual(
            fix["inputs"], {"command": "fix", "number": "6", "note": "", "auto": "true"}
        )
        # The round counts toward `fix.max_auto_rounds` when it ends, and its feedback names the
        # check.
        state = read_state(self.gh.comments(6))[1]
        self.assertEqual((counted(self.gh, 5), under_way(self.gh, 5)), (0, True))
        required = {
            "name": "e2e",
            "url": "https://job/77",
            "commands": ["make e2e"],
            "tests": ["cart.spec.ts::empties"],
        }
        self.assertEqual(state["feedback"]["required"], [required])
        decision = {"pr": 6, "head": HEAD, "auto": True}
        text = _feedback(self.gh, decision, self.gh.comments(6))
        self.assertIn("### Required check `e2e` failed, so GitHub refused the merge", text)
        self.assertIn("Commands that failed in it: `make e2e`.", text)
        # Like any automatic round after failing checks, it merges a base that moved first.
        self.assertTrue(_after_failed_checks(decision, self.gh.comments(6)))
        self.assertFalse(self.gh.comments_matching(6, "@olivia"))
        self.assertFalse(self.gh.comments_matching(5, "@olivia"))

    def test_a_merge_waiting_sends_its_fix_round_only_after_its_comment_holds_it(self):
        self.waiting_merge()
        self.e2e_fails()
        seen = saved_before_dispatch(self.gh, 6)
        self.assertIn("#6: auto_fix.", play_sweep(self.gh, self.cfg))
        fix = {"command": "fix", "number": "6", "note": "", "auto": "true"}
        self.assertEqual(seen, [(fix, True)])

    def test_a_merge_waiting_whose_fix_round_github_refuses_to_start_keeps_it_recorded(self):
        self.waiting_merge()
        self.e2e_fails()
        dispatch = self.gh.dispatch

        def refuse_the_round(workflow, ref, inputs, run_details=False):
            if inputs["command"] == "fix":
                raise GitHubError(502, "Bad gateway")
            return dispatch(workflow, ref, inputs, run_details=run_details)

        self.gh.dispatch = refuse_the_round
        self.assertIn("#6: auto_fix.", play_sweep(self.gh, self.cfg))
        self.assertEqual(rounds_started(self.gh), [])
        row = self.gh.run_comments(6)[-1]["run"]
        self.assertEqual(row["outcome"], "auto_fix")
        self.assertEqual(row["next"], {"command": "fix", "number": "6", "note": "", "auto": "true"})
        self.assertNotIn("attention", row)

    def test_a_required_check_that_failed_at_the_first_merge_sends_its_round_after_its_comment(
        self,
    ):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.e2e_fails()
        self.gh.merge_error = [self.gh.merge_error]
        seen = saved_before_dispatch(self.gh, 6)
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "auto_fix")
        fix = {"command": "fix", "number": "6", "note": "", "auto": "true"}
        self.assertEqual(seen, [(fix, True)])

    def test_a_branch_update_sends_its_review_only_after_its_comment_holds_it(self):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.pulls[6]["mergeable_state"] = "behind"
        self.gh.merge_error = GitHubError(405, "Head branch is out of date. Review and try again.")
        seen = saved_before_dispatch(self.gh, 6)
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "branch_updated")
        review = {"command": "review", "number": "6", "note": "", "auto": "true,carry"}
        self.assertEqual(seen, [(review, True)])

    def test_a_required_check_that_failed_before_the_first_merge_gets_a_fix_round(self):
        # CI failed before NexKit's review ended: the round's own merge is refused.
        from nexkit.context import _after_failed_checks
        from nexkit.state import read_state

        self.candidate(output=IMPLEMENT_OUTPUT)
        self.e2e_fails()
        self.gh.merge_error = [self.gh.merge_error]
        outcome = self.run_report(cfg=self.cfg)
        self.assertEqual((outcome["outcome"], outcome["attention"]), ("auto_fix", None))
        self.assertIn(
            "Required check `e2e` failed on `ccccccc`, so GitHub refused the merge. "
            "Starting automatic fix round 1 of 2.",
            outcome["summary"],
        )
        # One fix round, counted once, with the failed check in its feedback.
        [fix] = rounds_started(self.gh)
        self.assertEqual(
            fix["inputs"], {"command": "fix", "number": "6", "note": "", "auto": "true"}
        )
        state = read_state(self.gh.comments(6))[1]
        self.assertEqual((counted(self.gh, 5), under_way(self.gh, 5)), (0, True))
        self.assertEqual([item["name"] for item in state["feedback"]["required"]], ["e2e"])
        decision = {"pr": 6, "head": HEAD, "auto": True}
        self.assertTrue(_after_failed_checks(decision, self.gh.comments(6)))
        self.assertFalse(self.gh.comments_matching(6, "@olivia"))
        # With no automatic round left, a person decides.
        self.gh.dispatches.clear()
        store_pending(self.gh, self.cfg, 5, 6, HEAD, rounds={"counted": 2})
        self.gh.merge_error = [GitHubError(405, 'Required status check "e2e" is failing.')]
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "needs_human")
        self.assertFalse(rounds_started(self.gh))

    def test_a_merge_waiting_whose_required_check_fails_without_rounds_left_waits(self):
        self.waiting_merge()
        store_fields(self.gh, 5, rounds={"counted": 2})
        self.e2e_fails()
        play_sweep(self.gh, self.cfg)
        row = self.gh.run_comments(6)[-1]["run"]
        self.assertEqual(row["outcome"], "needs_human")
        self.assertIn("no automatic fix rounds remain", row["attention"])
        self.assertFalse(rounds_started(self.gh))
        self.assertEqual(counted(self.gh, 5), 2)
        self.assertTrue(self.gh.comments_matching(6, "@olivia a person is needed"))

    def test_a_merge_waiting_whose_checks_never_pass_waits_for_a_person_after_hours(self):
        from datetime import timedelta

        from nexkit import autopilot

        self.waiting_merge()
        later = datetime.now(UTC) + timedelta(hours=7)
        [step] = [s for s in autopilot.preview(self.gh, self.cfg)[1] if s["number"] == 5]
        self.assertEqual(step["state"], "merge")
        step = autopilot.assess(self.gh, self.cfg, self.gh.issues[5], {5: 6}, now=later)
        self.assertEqual((step["state"], step["person"]), ("waits", True))
        self.assertIn("have not passed for six hours", step["reason"])

    def test_the_six_hours_of_a_merge_waiting_for_checks_end_as_the_engine_answers(self):
        from datetime import timedelta

        from nexkit import autopilot, host

        self.waiting_merge()
        # The sweep decides on the stored state, which holds the start of the wait.
        self.assertTrue(item_state.read(self.gh, 5)[1]["checksSince"])
        later = datetime.now(UTC) + timedelta(hours=7)
        real = host.step

        def early(state, event, policies):
            """The engine's answer to the tick as if it came when the wait began."""
            return real(state, {**event, "at": state["checksSince"]["at"]}, policies)

        with mock.patch.object(host, "step", side_effect=early) as step:
            step_ = autopilot.assess(self.gh, self.cfg, self.gh.issues[5], {5: 6}, now=later)
        self.assertEqual(step_["state"], "merge")
        [(state, event, _)] = [call.args for call in step.call_args_list]
        self.assertEqual((event["kind"], event["at"]), ("tick", iso(later)))
        self.assertEqual(state["waits"][0]["id"], event["wait"])
        # An answer the host cannot carry out leaves that issue to a person, alone.
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            step_ = autopilot.assess(self.gh, self.cfg, self.gh.issues[5], {5: 6}, now=later)
        self.assertEqual((step_["state"], step_["person"]), ("waits", True))
        self.assertIn("refused to decide", step_["reason"])
        # A branch behind its base is sent as observed so, and the engine keeps its merge going
        # when `conflicts.auto_resolve` updates it, past the six hours.
        self.gh.pulls[6]["mergeable_state"] = "behind"
        with mock.patch.object(host, "step", wraps=host.step) as step:
            step_ = autopilot.assess(self.gh, self.cfg, self.gh.issues[5], {5: 6}, now=later)
        self.assertEqual(step_["state"], "merge")
        [(_, observed, _), (state, tick, _)] = [call.args for call in step.call_args_list]
        self.assertEqual((observed["kind"], observed["behind"]), ("changeObserved", True))
        self.assertEqual((tick["kind"], state["observed"]["behind"]), ("tick", True))
        # Without it, a person looks into the checks, as for any other branch.
        with mock.patch.dict(self.cfg["conflicts"], {"auto_resolve": False}):
            step_ = autopilot.assess(self.gh, self.cfg, self.gh.issues[5], {5: 6}, now=later)
        self.assertEqual((step_["state"], step_["person"]), ("waits", True))
        self.assertIn("have not passed for six hours", step_["reason"])

    def test_a_new_commit_on_a_merge_waiting_pull_request_is_reviewed(self):
        self.waiting_merge()
        self.gh.pulls[6]["head"]["sha"] = "e" * 40
        lines = play_sweep(self.gh, self.cfg)
        self.assertIn(
            "Started /nexkit review on #6: pull request #6 got the new commit `eeeeeee` while "
            "its merge waited for required checks.",
            lines,
        )
        [review] = rounds_started(self.gh)
        self.assertEqual(
            review["inputs"], {"command": "review", "number": "6", "note": "", "auto": "true"}
        )
        self.assertFalse(self.gh.merged)
        # It starts once: the next sweep waits for it, and nobody is mentioned.
        play_sweep(self.gh, self.cfg)
        self.assertEqual(len(rounds_started(self.gh)), 1)
        self.assertFalse(self.gh.comments_matching(5, "@olivia"))
        self.assertFalse(self.gh.comments_matching(6, "@olivia"))

    def test_a_branch_behind_its_base_is_updated_and_reviewed_again(self):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.pulls[6]["mergeable_state"] = "behind"
        self.gh.merge_error = GitHubError(405, "Head branch is out of date. Review and try again.")
        outcome = self.run_report(cfg=self.cfg)
        self.assertEqual(outcome["outcome"], "branch_updated")
        self.assertEqual(self.gh.updated, [(6, HEAD)])
        [dispatch] = self.gh.dispatches
        self.assertEqual(dispatch["inputs"]["command"], "review")
        self.assertTrue(self.gh.run_comments(6)[-1]["run"]["updated_branch"])
        # Once per `conflicts.max_rounds`: a person decides after that.
        # The review that follows the update stores it as used (`command`), and a later merge
        # of the same head is refused again.
        self.gh.pulls[6]["head"]["sha"] = HEAD
        self.gh.pulls[6]["mergeable_state"] = "behind"
        self.reopened(self.cfg)  # the review round that follows the update
        store_fields(self.gh, 5, rounds={"updates": 1})
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "merge_refused")
        self.assertEqual(len(self.gh.updated), 1)

    def test_required_checks_expected_on_a_branch_behind_its_base_update_it(self):
        # Branch protection wants the branch up to date: GitHub reports the checks that
        # passed on its head as "expected", and the pull request as behind.
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.pulls[6]["mergeable_state"] = "behind"
        expected = "Repository rule violations found\n\n2 of 2 required status checks are expected."
        self.gh.merge_error = [GitHubError(405, expected)]
        outcome = self.run_report(cfg=self.cfg)
        self.assertEqual(outcome["outcome"], "branch_updated")
        self.assertIn("NexKit merged `main` into it", outcome["summary"])
        self.assertEqual(self.gh.updated, [(6, HEAD)])
        [review] = rounds_started(self.gh)
        self.assertEqual(
            review["inputs"], {"command": "review", "number": "6", "note": "", "auto": "true,carry"}
        )
        self.assertTrue(self.gh.run_comments(6)[-1]["run"]["updated_branch"])

    def test_required_checks_expected_on_a_branch_not_behind_wait(self):
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.candidate(output=IMPLEMENT_OUTPUT)
        expected = "Repository rule violations found\n\n2 of 2 required status checks are expected."
        for state in (None, "blocked"):
            self.reopened(self.cfg)  # each report is the end of a round that started
            if state:
                self.gh.pulls[6]["mergeable_state"] = state
            self.gh.merge_error = [GitHubError(405, expected)]
            self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "merge_waiting")
            self.assertFalse(self.gh.updated)

    def behind_without_auto_resolve(self, in_scope):
        """The sent refusals and the outcome of a merge on a `behind` pull request, with
        `conflicts.auto_resolve` off, for an issue inside autopilot's scope or outside it."""
        if in_scope:
            self.gh.add_milestone(1)
            self.gh.issues[5]["milestone"] = {"number": 1}
        self.candidate(output=IMPLEMENT_OUTPUT)
        cfg = make_config(merge={"auto": True}, autopilot={"enabled": True})
        self.reopened(cfg)
        self.gh.pulls[6]["mergeable_state"] = "behind"
        with mock.patch.object(host, "step", wraps=host.step) as step:
            outcome = self.run_report(cfg=cfg)
        sent = [
            call.args[1]["result"]["refusal"]
            for call in step.call_args_list
            if call.args[1]["kind"] == "actionFinished" and "refusal" in call.args[1]["result"]
        ]
        return sent, outcome

    def assert_a_person_decides_a_branch_behind(self, sent, outcome):
        self.assertEqual(sent, ["behind"])
        self.assertEqual(outcome["outcome"], "merge_refused")
        do, why = _not_up_to_date("behind", "main")
        self.assertIn(f"**What unblocks it:** {autopilot.person(do, why)}.", outcome["summary"])
        self.assertNotIn("waiting_since", self.gh.run_comments(6)[-1]["run"])
        self.assertEqual((self.gh.updated, rounds_started(self.gh)), ([], []))

    def test_required_checks_expected_on_a_branch_behind_without_auto_resolve_are_a_person_s(self):
        # The checks cannot pass until the branch is updated, so nothing waits for them.
        expected = "Repository rule violations found\n\n2 of 2 required status checks are expected."
        self.gh.merge_error = [GitHubError(405, expected)]
        sent, outcome = self.behind_without_auto_resolve(True)
        self.assert_a_person_decides_a_branch_behind(sent, outcome)

    def test_required_checks_expected_on_a_branch_behind_outside_autopilot_are_a_person_s(self):
        expected = "Repository rule violations found\n\n2 of 2 required status checks are expected."
        self.gh.merge_error = [GitHubError(405, expected)]
        sent, outcome = self.behind_without_auto_resolve(False)
        self.assert_a_person_decides_a_branch_behind(sent, outcome)
        self.assertNotIn("once they pass", outcome["summary"])

    def test_a_pending_required_check_on_a_branch_behind_without_auto_resolve_is_a_person_s(self):
        self.gh.required = {"e2e"}
        self.gh.contexts[6] = [{"name": "e2e", "sha": HEAD, "state": "pending"}]
        self.gh.merge_error = [UNKNOWN_REFUSAL]
        sent, outcome = self.behind_without_auto_resolve(True)
        self.assert_a_person_decides_a_branch_behind(sent, outcome)

    def test_a_merge_waiting_on_a_branch_behind_its_base_is_updated_by_the_sweep(self):
        from datetime import timedelta

        from nexkit import autopilot

        # Hours in `merge_waiting`, behind `main`, as before NexKit counted it as behind.
        self.waiting_merge()
        self.gh.pulls[6]["mergeable_state"] = "behind"
        later = datetime.now(UTC) + timedelta(hours=7)
        step = autopilot.assess(self.gh, self.cfg, self.gh.issues[5], {5: 6}, now=later)
        self.assertEqual(step["state"], "merge")
        expected = "2 of 2 required status checks are expected."
        self.gh.merge_error = [GitHubError(405, expected)]
        lines = play_sweep(self.gh, self.cfg)
        self.assertIn("#6: branch_updated.", lines)
        self.assertEqual(self.gh.updated, [(6, HEAD)])
        [review] = rounds_started(self.gh)
        self.assertEqual(review["inputs"]["auto"], "true,carry")
        row = self.gh.run_comments(6)[-1]["run"]
        self.assertEqual((row["outcome"], row.get("attention")), ("branch_updated", None))
        self.assertFalse(self.gh.comments_matching(6, "@olivia"))

    def test_the_review_after_an_update_finds_the_approval_it_carries_over(self):
        # An implement round's report runs beside the review it starts, which reads the
        # approval from the state comment: it is saved before the review is started.
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.pulls[6]["mergeable_state"] = "behind"
        self.gh.merge_error = GitHubError(405, "Head branch is out of date. Review and try again.")
        seen, dispatch = [], self.gh.dispatch

        def dispatched(workflow, ref, inputs, run_details=False):
            if inputs.get("command") == "review":
                seen.append((inputs["auto"], approved_head(self.gh.comments(6))))
            return dispatch(workflow, ref, inputs, run_details)

        self.gh.dispatch = dispatched
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "branch_updated")
        self.assertEqual(seen, [("true,carry", HEAD)])
        # One state comment, edited in place afterwards.
        self.assertEqual(len(self.gh.comments_matching(6, "nexkit:state")), 1)

    def test_a_required_check_that_failed_is_found_from_githubs_data(self):
        # Words NexKit does not know: the base branch's rules and the head's checks decide.
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.e2e_fails()
        self.gh.required = {"e2e", "lint"}
        self.gh.merge_error = [UNKNOWN_REFUSAL]
        outcome = self.run_report(cfg=self.cfg)
        self.assertEqual(outcome["outcome"], "auto_fix")
        self.assertIn("Required check `e2e` failed on `ccccccc`", outcome["summary"])
        state = read_state(self.gh.comments(6))[1]
        self.assertEqual([item["name"] for item in state["feedback"]["required"]], ["e2e"])
        self.assertEqual(state["feedback"]["required"][0]["commands"], ["make e2e"])

    def test_required_checks_that_have_not_reported_are_found_from_githubs_data(self):
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.candidate(output=IMPLEMENT_OUTPUT)
        # A check run still in progress, a commit status still pending, a check not seen yet.
        for required, checks, statuses in (
            ({"e2e"}, [{"name": "e2e", "status": "in_progress", "conclusion": None}], []),
            ({"ci/build"}, [], [("ci/build", "pending")]),
            ({"deploy-preview"}, [], []),
        ):
            with self.subTest(required=required):
                self.reopened(self.cfg)  # each report is the end of a round that started
                self.gh.required = required
                self.gh.commit_checks[HEAD] = checks
                for context, state in statuses:
                    self.gh.set_status(HEAD, context, state, "")
                self.gh.merge_error = [UNKNOWN_REFUSAL]
                self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "merge_waiting")
        # A failed commit status is a failed check, as a check run is.
        self.reopened(self.cfg)
        self.gh.required = {"ci/build"}
        self.gh.set_status(HEAD, "ci/build", "failure", "")
        self.gh.merge_error = [UNKNOWN_REFUSAL]
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "auto_fix")

    def test_a_branch_behind_or_a_moved_head_is_found_from_githubs_data(self):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.pulls[6]["mergeable_state"] = "behind"
        self.gh.merge_error = [UNKNOWN_REFUSAL]
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "branch_updated")
        # GitHub answers 409 when the head is not the commit it was asked to merge, and the
        # pull request names its new head.
        for moved, error in (("9", GitHubError(409, "Conflict")), ("8", UNKNOWN_REFUSAL)):
            with self.subTest(error=error):
                # Each refusal ends a round that checked `HEAD`, before the branch moved.
                self.gh.pulls[6]["head"]["sha"] = HEAD
                self.reopened(self.cfg)
                self.gh.pulls[6].pop("mergeable_state", None)

                def refusing(number, sha, method="squash", moved=moved, error=error):
                    # The branch moves after `report` read its head, the moment before the merge.
                    self.gh.pulls[6]["head"]["sha"] = moved * 40
                    raise error

                with mock.patch.object(self.gh, "merge", refusing):
                    self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "head_moved")

    def test_required_checks_that_github_marks_on_the_pull_request_count(self):
        # Classic protection the token may not read: GitHub still marks the checks that
        # reported on the head as required for this pull request.
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.required, self.gh.required_complete = set(), False
        for state, outcome in (("pending", "merge_waiting"), ("failed", "auto_fix")):
            with self.subTest(state=state):
                self.reopened(self.cfg)  # each report is the end of a round that started
                self.gh.contexts[6] = [{"name": "Unit tests", "sha": HEAD, "state": state}]
                self.gh.merge_error = [UNKNOWN_REFUSAL]
                self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], outcome)
        state = read_state(self.gh.comments(6))[1]
        self.assertEqual([item["name"] for item in state["feedback"]["required"]], ["Unit tests"])
        # A check of another commit, or one that passed, says nothing about this head.
        for found in ({"sha": "9" * 40, "state": "failed"}, {"sha": HEAD, "state": "passed"}):
            self.reopened(self.cfg)
            self.gh.contexts[6] = [{"name": "Unit tests", **found}]
            self.gh.merge_error = [UNKNOWN_REFUSAL]
            self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "merge_refused")

    def test_githubs_words_count_only_for_checks_its_data_cannot_name(self):
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.required = set()
        expected = GitHubError(405, 'Required status check "deploy-preview" is expected.')
        failing = GitHubError(405, 'Required status check "deploy-preview" is failing.')
        # The words count when the token may not read every required check, and GitHub
        # holds the pull request back (`blocked`; a `behind` one counts as behind first);
        # never for a failed check, which GitHub marks.
        for complete, state, error, outcome in (
            (False, "blocked", expected, "merge_waiting"),
            (False, "behind", expected, "merge_refused"),
            (True, "blocked", expected, "merge_refused"),
            (False, "clean", expected, "merge_refused"),
            (False, "blocked", failing, "merge_refused"),
        ):
            with self.subTest(complete=complete, state=state, error=str(error)):
                cfg = make_config(merge={"auto": True}, autopilot={"enabled": True})
                self.reopened(cfg)  # each report is the end of a round that started
                self.gh.required_complete = complete
                self.gh.pulls[6]["mergeable_state"] = state
                self.gh.merge_error = [error]
                self.assertEqual(self.run_report(cfg=cfg)["outcome"], outcome)

    def test_a_mergeable_state_github_has_not_worked_out_is_asked_again(self):
        from nexkit.report import merge_state

        self.candidate(output=IMPLEMENT_OUTPUT)
        answers = iter(["unknown", "unknown", "behind"])
        with mock.patch.object(
            self.gh, "pull", side_effect=lambda n: {"mergeable_state": next(answers)}
        ):
            self.assertEqual(merge_state(self.gh, 6), "behind")
        self.assertEqual(len(self.sleeps.call_args_list), 2)
        with mock.patch.object(self.gh, "pull", return_value={"mergeable_state": "unknown"}):
            self.assertIsNone(merge_state(self.gh, 6))
        with mock.patch.object(self.gh, "pull", side_effect=GitHubError(502, "Bad")):
            self.assertIsNone(merge_state(self.gh, 6))

    def test_a_refusal_that_needs_a_person_names_githubs_reason(self):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.required = set()
        self.gh.merge_error = GitHubError(405, "At least 1 approving review is required.")
        outcome = self.run_report(cfg=self.cfg)
        self.assertEqual(outcome["outcome"], "merge_refused")
        self.assertIn("At least 1 approving review is required", outcome["summary"])
        self.assertFalse(self.gh.dispatches[:-1])  # only the autopilot sweep after the run
        self.assertEqual(self.gh.updated, [])


class MergeConflictEngineTests(RoundCase):
    """A merge refused for a conflict, or because the branch is behind its base, is the
    engine's to decide (`host.accept_answer`): the host sends the refusal with the conflict
    rounds or the updates used, and carries out the answer."""

    def setUp(self):
        super().setUp()
        for target in ("nexkit.report.time.sleep", "nexkit.maintain.time.sleep"):
            patch = mock.patch(target)
            patch.start()
            self.addCleanup(patch.stop)
        self.gh.required = set()
        self.gh.merge_error = GitHubError(405, "Pull Request is not mergeable")
        self.candidate(output=IMPLEMENT_OUTPUT)

    def config(self, auto_resolve=True, max_rounds=3):
        conflicts = {"auto_resolve": auto_resolve, "max_rounds": max_rounds}
        return make_config(merge={"auto": True}, conflicts=conflicts)

    def counted(self, cfg, **counts):
        """The round of the merge stored, as `sent` finds it, with the rounds `counts` add to
        the stored counts: the conflict rounds or the updates that the comments record."""
        self.store_round(cfg=cfg)
        restate(self.gh, 5, rounds={**item_state.read(self.gh, 5)[1]["rounds"], **counts})

    def sent(self, cfg, **mutate):
        """The accept results that the engine received for the merge, and the report's
        outcome, after the pull request is as `mutate` says."""
        self.gh.pulls[6].update(mutate)
        # The report's own round is on its way in the item's stored state, with the rounds
        # that came before it counted.
        self.store_round(cfg=cfg)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            outcome = self.run_report(cfg=cfg)
        sent = [
            (call.args[0], call.args[1])
            for call in step.call_args_list
            if call.args[1]["kind"] == "actionFinished" and "refusal" in call.args[1]["result"]
        ]
        return sent, outcome

    def test_a_conflict_goes_to_the_engine_with_the_rounds_used(self):
        [(doc, event)], outcome = self.sent(self.config(), mergeable=False)
        self.assertEqual(event["result"]["refusal"], "conflict")
        self.assertEqual(doc["rounds"]["conflicts"], 0)
        self.assertEqual(outcome["outcome"], "conflict_fix")
        self.assertEqual(len(rounds_started(self.gh)), 1)

    def test_a_conflict_with_the_rounds_used_up_waits_for_a_person(self):
        self.gh.comment(6, render_run(self.tried_round()))
        cfg = self.config(max_rounds=1)
        self.counted(cfg, conflicts=1)
        [(doc, event)], outcome = self.sent(cfg, mergeable=False)
        self.assertEqual(event["result"]["refusal"], "conflict")
        self.assertEqual(doc["rounds"]["conflicts"], 1)
        self.assertEqual(outcome["outcome"], "merge_refused")
        self.assertIn("conflict rounds are used up", outcome["summary"])
        self.assertFalse(rounds_started(self.gh))

    def tried_round(self):
        return {
            "round": 1,
            "trigger": "fix (auto, conflicts)",
            "url": "https://x/1",
            "status": "failure",
            "conflicts": True,
            "base_sha": "e" * 40,
        }

    def test_a_dirty_pull_request_is_a_conflict_without_auto_resolve(self):
        sent, outcome = self.sent(self.config(False), mergeable_state="dirty")
        [(doc, event)] = sent
        self.assertEqual(event["result"]["refusal"], "conflict")
        self.assertEqual(outcome["outcome"], "merge_refused")
        do, why = _not_up_to_date("dirty", "main")
        self.assertIn(f"**What unblocks it:** {autopilot.person(do, why)}.", outcome["summary"])
        self.assertFalse(rounds_started(self.gh))

    def test_a_dirty_pull_request_found_only_at_the_end_needs_a_person(self):
        sent, outcome = self.sent(self.config(), mergeable=None, mergeable_state="dirty")
        [(doc, event)] = sent
        self.assertEqual(event["result"]["refusal"], "needsPerson")
        self.assertEqual(outcome["outcome"], "merge_refused")
        # `conflicts.auto_resolve` is on here, so the reason does not say that it is off.
        do, why = _not_up_to_date("dirty", "main", True)
        self.assertNotIn("`conflicts.auto_resolve` off", why)
        self.assertIn(f"**What unblocks it:** {autopilot.person(do, why)}.", outcome["summary"])
        self.assertFalse(rounds_started(self.gh))

    def updated_round(self, n):
        return render_run(
            {
                "round": 10 + n,
                "trigger": "review",
                "updated_branch": True,
                "status": "success",
                "url": f"https://x/runs/{n}",
            }
        )

    def sent_all(self, cfg, **mutate):
        """Every result that the engine received for the merge, in order, and the outcome."""
        self.gh.pulls[6].update(mutate)
        # The report's own round is on its way in the item's stored state, with the rounds
        # that came before it counted.
        self.store_round(cfg=cfg)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            outcome = self.run_report(cfg=cfg)
        sent = [
            (call.args[0], call.args[1])
            for call in step.call_args_list
            if call.args[1]["kind"] == "actionFinished"
            # The refusals, not the publish result that says it refused nothing.
            and ("refusal" in call.args[1]["result"] or call.args[1]["result"].get("refused"))
        ]
        return sent, outcome

    def test_a_branch_behind_its_base_goes_to_the_engine_and_is_updated(self):
        [(doc, event)], outcome = self.sent_all(self.config(), mergeable_state="behind")
        self.assertEqual(event["result"]["refusal"], "behind")
        self.assertNotIn("updates", doc["rounds"])
        self.assertEqual(doc["rounds"]["conflicts"], 0)
        self.assertEqual(outcome["outcome"], "branch_updated")
        self.assertIn("It is behind `main`", outcome["summary"])
        self.assertEqual(self.gh.updated, [(6, HEAD)])
        self.assertTrue(self.gh.run_comments(6)[-1]["run"]["updated_branch"])

    def test_the_updates_used_go_to_the_engine_apart_from_the_conflict_rounds(self):
        self.gh.comment(6, self.updated_round(1))
        cfg = self.config(max_rounds=2)
        self.counted(cfg, updates=1)
        [(doc, event)], outcome = self.sent_all(cfg, mergeable_state="behind")
        self.assertEqual((doc["rounds"]["updates"], doc["rounds"]["conflicts"]), (1, 0))
        self.assertEqual(outcome["outcome"], "branch_updated")
        self.assertEqual(len(self.gh.updated), 1)

    def test_a_branch_behind_with_its_updates_used_up_waits_for_a_person(self):
        self.gh.comment(6, self.updated_round(1))
        cfg = self.config(max_rounds=1)
        self.counted(cfg, updates=1)
        [(doc, event)], outcome = self.sent_all(cfg, mergeable_state="behind")
        self.assertEqual((event["result"]["refusal"], doc["rounds"]["updates"]), ("behind", 1))
        self.assertEqual(outcome["outcome"], "merge_refused")
        used = "Its 1 automatic updates of the branch from `main` are used up."
        self.assertIn(used, outcome["summary"])
        self.assertEqual((self.gh.updated, rounds_started(self.gh)), ([], []))

    def test_an_update_that_github_refuses_goes_back_to_the_engine_and_waits_for_a_person(self):
        error = GitHubError(422, "Merge conflict")
        with mock.patch.object(self.gh, "update_branch", side_effect=error):
            [(_, first), (doc, second)], outcome = self.sent_all(
                self.config(), mergeable_state="behind"
            )
        self.assertEqual(first["result"]["refusal"], "behind")
        self.assertEqual(second["result"]["change"], None)
        self.assertIn("could not update the branch", second["result"]["refused"])
        self.assertEqual([action["kind"] for action in doc["pending"]], ["updateChange"])
        self.assertEqual(outcome["outcome"], "merge_refused")
        self.assertIn("NexKit could not update the branch: ", outcome["summary"])
        self.assertFalse(rounds_started(self.gh))

    def test_a_branch_behind_without_auto_resolve_is_a_person_s(self):
        [(doc, event)], outcome = self.sent_all(self.config(False), mergeable_state="behind")
        self.assertEqual(event["result"]["refusal"], "behind")
        self.assertEqual(outcome["outcome"], "merge_refused")
        do, why = _not_up_to_date("behind", "main")
        self.assertIn(f"**What unblocks it:** {autopilot.person(do, why)}.", outcome["summary"])
        self.assertEqual((self.gh.updated, rounds_started(self.gh)), ([], []))

    def test_an_answer_the_host_cannot_carry_out_waits_for_a_person_and_says_why(self):
        for kwargs in (
            {"mergeable": False},
            {"mergeable": None, "mergeable_state": "dirty"},
            {"mergeable_state": "behind"},
        ):
            with self.subTest(**kwargs):
                self.reopened(self.config())  # each report is the end of a round that started
                self.gh.pulls[6].update(kwargs)
                with mock.patch.object(host, "accept_answer", side_effect=host.Refused("No.")):
                    outcome = self.run_report(cfg=self.config())
                self.assertEqual(outcome["outcome"], "merge_refused")
                said = "NexKit's engine refused to decide its next step: `No.`"
                self.assertIn(said, outcome["summary"])
                self.assertFalse(rounds_started(self.gh))


class MergeCallSitesTests(unittest.TestCase):
    """Every merge that `report` makes gets the ending round's row, so that a conflict round it
    starts sees the round as ending, and the start lands on that row."""

    def test_each_merge_pull_call_passes_the_rounds_row_never_fields(self):
        source = Path(__file__).resolve().parent.parent / "nexkit" / "report.py"
        calls = [
            node
            for node in ast.walk(ast.parse(source.read_text()))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "merge_pull"
        ]
        self.assertGreaterEqual(len(calls), 3)
        for call in calls:
            keyword = [k.value for k in call.keywords if k.arg == "row"]
            row = keyword[0] if keyword else call.args[3]
            self.assertIsInstance(row, ast.Name, f"line {call.lineno}")
            self.assertIn(row.id, {"row", "run"}, f"line {call.lineno}")


if __name__ == "__main__":
    unittest.main()
