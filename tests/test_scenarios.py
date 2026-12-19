"""Autopilot played over many rounds.

Each scenario scripts what each run's agent, checks and review return, and plays the
dispatches through the real `route`, `progress`, `report` and autopilot sweeps against an
in-memory GitHub, with NexKit's real comments and markers. After every sweep, and once
nothing is left to run, it checks the invariant: every issue in scope is either carried
on by a run, or waits for a person, listed under *Needs a person* with the same reason and
mentioned to `notify`; and automatic rounds count only rounds that ran their agent to its
end or published.
"""

from __future__ import annotations

import base64
import collections
import contextlib
import copy
import io
import itertools
import json
import os
import re
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from nexkit import (
    agent,
    autopilot,
    change_check,
    cli,
    dispatches,
    github,
    host,
    item_state,
    pauses,
    progress,
    state,
)
from nexkit.agent import head_moved_result
from nexkit.checks import check_matrix
from nexkit.context import pull_head
from nexkit.github import GitHubError
from nexkit.maintain import (
    held_action,
    limited_command,
    longest_reach,
    maintain,
    paused_runs,
    start_conflict_round,
    waited_for,
)
from nexkit.publish import issue_closed, publish_plan, revise_plan, store_round
from nexkit.report import report
from nexkit.route import (
    CALLS,
    CALLS_PATTERN,
    EARLIER_RUN,
    auto_kinds,
    issue_from_branch,
    queue_item,
    route,
    skip_unaffected,
)
from nexkit.route import (
    HELD as HELD_TASK,
)
from nexkit.runlog import add_tokens
from nexkit.state import (
    ACTIONS_BOT,
    FAILURE,
    PLAN_MARKER,
    STATE_PREFIX,
    SUCCESS,
    UNCOUNTED,
    check_fingerprint,
    latest_plan,
    read_state,
    render_run,
    run_comments,
    with_run,
)
from nexkit.status import collect
from tests import support
from tests.support import BOT_LOGIN, FIX_OUTPUT, FakeGitHub, Stopping, counted, make_config
from tests.test_host import round_stored, split_stored
from tests.test_item_state import CREATED, HELD, RELEASED
from tests.test_item_state import step as engine_step

WORKFLOW = "acme/app/.github/workflows/nexkit.yml@refs/heads/main"
# The jobs of a run in each stage, as GitHub lists them while it runs there.
STAGES = ["route", "agent", "publish", "verify", "review", "report"]
# A time as NexKit writes it, and a marker that holds base64 JSON.
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
MARKER = re.compile(r"(<!-- nexkit:[a-z-]+ )([A-Za-z0-9+/=]+)( -->)")


def timeless(body):
    """`body` with every ISO time, in its text and in NexKit's base64 JSON markers, replaced:
    two items played in different seconds then read the same."""

    def walk(value):
        if isinstance(value, str):
            return "<time>" if TIME.fullmatch(value) else value
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        return value

    def marker(match):
        try:
            data = json.loads(base64.b64decode(match.group(2), validate=True))
        except ValueError:
            return match.group(0)
        text = json.dumps(walk(data), sort_keys=True).encode()
        return f"{match.group(1)}{base64.b64encode(text).decode()}{match.group(3)}"

    return TIME.sub("<time>", MARKER.sub(marker, body))


def people_read(pipe, numbers=(5, 6)):
    """The comments on `numbers` that are not state comments, with times set aside."""
    found = [c["body"] for n in numbers for c in pipe.gh.comments(n)]
    return [timeless(t) for t in found if not t.startswith("### NexKit state")]


def jobs_in(stage):
    jobs = [{"name": f"nexkit / {job}", "status": "completed"} for job in STAGES]
    return [*jobs[: STAGES.index(stage)], {"name": f"nexkit / {stage}", "status": "in_progress"}]


def ended_jobs(*names):
    """The jobs of a run that ended, each of `names` successful but `report`, which failed."""
    return [
        {
            "name": f"nexkit / {name}",
            "status": "completed",
            "conclusion": "failure" if name == "report" else "success",
        }
        for name in names
    ]


# How long GitHub's rate limit lasts where `Pipeline.report_stopped` plays it.
RATE_LIMITED_FOR = timedelta(minutes=30)

# More dispatches than this in one scenario is a loop. `step` runs count apart: each writing
# issue gets one in every sweep.
MAX_DISPATCHES = 60
MAX_STEPS = 200
TOKENS = {"input": 10, "cached": 0, "output": 10}
ZERO_TOKENS = {"input": 0, "cached": 0, "output": 0}


def plan(questions=(), too_large=False, split=(), **fields):
    output = {
        "summary": "Fix it.",
        "changes": ["It is fixed."],
        "decisions": [],
        "risks": [],
        "acceptance_criteria": ["A test shows it."],
        "implementation_notes": ["Edit app.py."],
        "questions": list(questions),
        "too_large": too_large,
        "split": list(split),
        "revision": {"started_over": False, "changes": []},
        "protected_paths": [],
        "no_change": "",
    }
    agent = {"status": "done", "output": output, "tokens": TOKENS}
    for key, value in fields.items():
        (output if key in output else agent)[key] = value
    return {"agent": agent}


def done(checks=True, verdict="approve"):
    findings = (
        []
        if verdict == "approve"
        else [{"severity": "blocking", "file": "", "line": 0, "body": "No."}]
    )
    review = {
        "status": "done",
        "tokens": TOKENS,
        "output": {"verdict": verdict, "summary": "Read it.", "criteria": [], "findings": findings},
    }
    check = {"name": "test", "run": "make test", "exit_code": 0 if checks else 1, "passed": checks}
    check["output"] = "" if checks else "AssertionError: same failure"
    return {
        "agent": {"status": "done", "summary": "Fixed.", "tokens": TOKENS},
        "checks": [check],
        "review": review,
    }


def blocked(recommended=1):
    question = {
        "question": "Who downloads the artifacts?",
        "options": ["Someone with gh downloads them", "Skip"],
        "recommended": recommended,
    }
    output = {"status": "blocked", "blocker": "No artifacts.", "questions": [question]}
    return {"agent": {"status": "blocked", "error": "No artifacts.", "output": output}}


def error(**fields):
    return {"agent": {"status": "error", "error": "Claude stopped.", **fields}}


class StoppedAfterState(Stopping):
    """A `FakeGitHub` whose calls of NexKit's code all fail with `error` after a write of an
    item's state, as GitHub's rate limit stops a `report` that already stored the round's
    answer. Reads and writes of the test itself never count."""

    def __init__(self, fake, error):
        super().__init__(fake, error=error)
        object.__setattr__(self, "written", False)
        object.__setattr__(self, "raised", False)

    def __getattr__(self, name):
        target = getattr(self.fake, name)
        if name not in support.API:
            return target

        def call(*args, **kwargs):
            ours = sys._getframe(1).f_globals.get("__name__", "").startswith("nexkit.")
            if ours and self.written:
                object.__setattr__(self, "raised", True)
                raise self.error
            found = target(*args, **kwargs)
            if ours and name == "update_comment" and item_state.PREFIX in str(args[1]):
                object.__setattr__(self, "written", True)
            return found

        return call


class Pipeline:
    """The in-memory GitHub, the dispatches still to run, and the scripted outcomes."""

    def __init__(self, test, cfg, script, workflow=None):
        self.test = test
        self.gh = FakeGitHub()
        self.cfg = cfg
        self.script = script
        # What a dispatch of another workflow, such as CI after a merge, leads to.
        self.workflow = workflow
        self.handled = 0
        self.step_dispatches = 0  # `step` dispatches handled, which MAX_DISPATCHES leaves out
        self.steps = 0  # `step` runs played
        # The places in `gh.dispatches` of the sweeps that a `step` run started after a split.
        self.split_sweeps = set()
        # How many dispatches of each command (`step`, `autopilot` or `resume`) GitHub drops
        # when they are sent: each ends as a completed run that lists no job. `lost_dispatches`
        # holds the dispatches it dropped, and `watched` the lines of every job's check.
        self.lose = collections.Counter()
        # The seconds that each `maintain` job slept for a held action (`held_sleep`), and what a
        # test does at each sleep, such as clearing the fault that GitHub answers with.
        self.slept = []
        self.on_sleep = None
        self.lost_dispatches = []
        self.watched = []
        # When on, a newer `autopilot` dispatch replaces each earlier one that still waits to
        # start, as GitHub does in the concurrency group `nexkit-autopilot`: the replaced run
        # ends cancelled and still lists its `item` job. Off, every sweep that was asked for runs.
        self.queue_sweeps = False
        # The ids of the runs that played as sweeps, which `played` does not list.
        self.swept = []
        # Set by a walk while NexKit has not seen a change that GitHub sends it no event for, so
        # that no mention is due until a sweep runs, which clears it in `drain_one`
        # (`tests/host_walk.py`).
        self.unseen = False
        self.runs = itertools.count(100)
        self.heads = itertools.count(1)
        self.played = []  # (command, number, outcome) for each run
        # The commands that each run that waits for paused commands dispatched, in its order.
        self.waits = []
        self.paused = []  # the ⏸️ lines that `stop_split` showed
        # A GitHub error that stops the read of the next approval's or confirmation's `step` run
        # (`play_step`): a pair of the note's prefix, `approval ` or `criteria `, and the error.
        # `stopped_step` says whether that read raised it; `stopped_edit` says the same for the
        # edit's own run (`tick`).
        self.stop_step = None
        self.stopped_step = False
        self.stopped_edit = False
        self.reviews = 0  # review agents that ran
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/app"})
        env.start()
        test.addCleanup(env.stop)
        dispatches.forget()
        test.addCleanup(dispatches.forget)
        for patched in (
            "nexkit.report.time.sleep",
            "nexkit.maintain.time.sleep",
            "nexkit.dispatches.time.sleep",
        ):
            sleep = mock.patch(patched)
            sleep.start()
            test.addCleanup(sleep.stop)
        # The sweep job waits for the `step` runs it sent: they run, in the issue's queue.
        waits = mock.patch("nexkit.maintain.wait_for_ends", self.wait_for_ends)
        waits.start()
        test.addCleanup(waits.stop)
        self.gh.add_milestone(1)
        self.dispatch = self.gh.dispatch
        self.gh.dispatch = self.dispatched
        self.merge = self.gh.merge
        self.gh.merge = self.merged
        self.post = self.gh.comment
        self.gh.comment = self.posted
        # `publish` merges a base branch that moved while the agent worked, when the rules
        # want pull requests up to date (`publish.catch_up`); off, it publishes as before.
        self.catch_up = True
        # What may read Dependabot alerts in a sweep, when the App may.
        self.alerts = None
        # How much time `later` let pass, and how much of it moved the stored times back.
        self.elapsed = timedelta(0)
        self.shifted = timedelta(0)
        self.moves = 0
        # The clock that `nexkit` reads: the one a walk installed, or the real time, which a
        # scenario reads as it always did, moved on by `later`.
        self.clock = support.installed_clock() or test.enterContext(support.clock())

    def posted(self, number, body):
        """A comment, posted now: how recent a round's comment is tells whether the round
        it started is still on its way."""
        comment = self.post(number, body)
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        # As GitHub does, a new comment was last updated when it was posted.
        comment["created_at"] = comment["updated_at"] = now
        return comment

    def merged(self, number, sha, method="squash"):
        """GitHub refuses to merge a branch behind its base when the rules want it up to
        date."""
        if self.gh.strict and self.gh.pulls[number].get("mergeable_state") == "behind":
            raise GitHubError(405, "Head branch is out of date. Review and try again.")
        return self.merge(number, sha, method)

    def dispatched(self, workflow, ref, inputs, run_details=False):
        """A dispatch of NexKit's workflow queues a run of its own, which GitHub names."""
        found = self.dispatch(workflow, ref, inputs, run_details)
        if workflow != "nexkit.yml":
            return found
        run_id = next(self.runs)
        self.gh.dispatches[-1]["run_id"] = run_id
        self.gh.runs[run_id] = {"status": "queued"}
        command = inputs.get("command")
        if command in ("step", "autopilot", "resume"):
            if self.lose[command] > 0:
                # GitHub ends the run without starting it: no job is listed.
                self.lose[command] -= 1
                self.gh.runs[run_id] = {"status": "completed", "conclusion": "cancelled"}
                self.lost_dispatches.append(self.gh.dispatches[-1])
            else:
                # A run that started lists the workflow's `item` job at once, queued or not.
                self.gh.jobs[run_id] = [
                    {
                        "name": "item",
                        "status": "completed",
                        "conclusion": "success",
                        "started_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                ]
            if command == "autopilot" and self.queue_sweeps:
                self.replace_queued_sweeps()
        url = f"https://github.com/acme/app/actions/runs/{run_id}"
        return {"workflow_run_id": run_id, "html_url": url} if run_details else None

    def replace_queued_sweeps(self):
        """The newest sweep takes the place of each earlier one that waits to start: that run
        ends cancelled, and still lists its `item` job, as GitHub shows a replaced run."""
        for earlier in self.gh.dispatches[:-1]:
            run_id = earlier.get("run_id")
            if (
                earlier["workflow"] == "nexkit.yml"
                and earlier["inputs"].get("command") == "autopilot"
                and self.gh.runs[run_id]["status"] == "queued"
            ):
                self.gh.runs[run_id] = {"status": "completed", "conclusion": "cancelled"}
                self.gh.jobs[run_id] = [
                    {"name": "item", "status": "completed", "conclusion": "cancelled"}
                ]

    def held_sleep(self, seconds):
        """The sleep of a `maintain` job that waits for GitHub (`held_action`): it records the
        seconds, lets the test change GitHub, and moves the clock by them. It never sleeps."""
        self.slept.append(seconds)
        if self.on_sleep:
            self.on_sleep(seconds)
        self.clock.move(timedelta(seconds=seconds))

    def maintained_by(self, decision):
        """The `maintain` job of `decision`, as a job that checks what it sent (`job`): a held
        action sleeps through `held_sleep`."""
        if decision.get("task") == HELD_TASK:
            return self.job(
                lambda: held_action(
                    self.gh, self.cfg, decision, "nexkit.yml", "main", sleep=self.held_sleep
                )
            )
        return self.job(
            lambda: maintain(
                self.gh, decision, self.cfg, workflow="nexkit.yml", ref="main", alerts=self.alerts
            )
        )

    def job(self, work):
        """Play the end of a job that sent dispatches: `work` runs with a record of its own,
        then the job checks what it sent (`dispatches.watch`) and sends a lost run once more.
        Returns what `work` returned. The lines of the check go to `watched`."""
        with dispatches.scope():
            out = work()
            self.watched.extend(dispatches.watch(self.gh, cfg=self.cfg))
        return out

    def issue(self, number, **kw):
        return self.gh.add_issue(number, title=f"Issue {number}", milestone=1, **kw)

    # -- playing ------------------------------------------------------------------

    def take_run(self, number):
        """The start of a run in item `number`'s group, as `nexkit route` makes it
        (`cli._take`): it stores the item's first state when there is none, then takes its
        events. Returns what it printed."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._take(self.gh, self.cfg, "workflow_dispatch", {"inputs": {"number": str(number)}})
        return out.getvalue()

    def take_group_run(self, inputs):
        """The start of a run of an item's group, which `nexkit route` makes before it routes
        (`take_run`), for a dispatch that names an item by its number. A command decides on the
        stored state, which the item's first run stores before anything is decided."""
        number = str(inputs.get("number") or "")
        if number.isdigit():
            self.take_run(int(number))

    def state_comments(self, number):
        """The state comments of item `number`, which the App posted."""
        return [c for c in self.gh.comments(number) if c["body"].startswith("### NexKit state")]

    def play(self):
        """Run every dispatch, and the ones they start, then the hourly sweeps that time
        brings, until nothing changes. Returns the commands that ran."""
        autopilot.request(self.gh, "nexkit.yml", "main")
        self.drain()
        for _ in range(6):
            # Seven hours each time: what only time moves on, such as a lost command.
            self.later(timedelta(hours=7))
            before = len(self.gh.dispatches)
            autopilot.request(self.gh, "nexkit.yml", "main")
            self.drain()
            if len(self.gh.dispatches) == before + 1:
                break
        self.check(quiet=True)
        return [(command, number) for command, number, _ in self.played]

    def drain(self):
        while self.handled < len(self.gh.dispatches):
            self.drain_one()

    def drain_one(self):
        """Run the next dispatch."""
        dispatch = self.gh.dispatches[self.handled]
        inputs = dispatch["inputs"]
        self.handled += 1
        if dispatch["workflow"] == "nexkit.yml" and inputs["command"] == "step":
            self.step_dispatches += 1
            self.play_step(dispatch)
            return
        handled = self.handled - self.step_dispatches
        self.test.assertLess(handled, MAX_DISPATCHES, f"a loop: {self.played}")
        if dispatch["workflow"] != "nexkit.yml":
            if self.workflow:
                self.workflow(self, dispatch["workflow"])
        elif self.gh.runs.get(dispatch["run_id"], {}).get("status") == "completed":
            # GitHub dropped the run when it was sent, or a newer sweep replaced it in the
            # queue: the job that sent it sends a dropped run again.
            return
        elif inputs["command"] == "resume":
            self.waited(inputs)
        elif inputs["command"] == "autopilot":
            # A run that started is no longer queued, so a newer sweep leaves it running.
            self.gh.runs[dispatch["run_id"]] = {"status": "in_progress"}
            self.swept.append(dispatch["run_id"])
            decision = route(self.gh, "workflow_dispatch", {}, inputs)
            self.job(
                lambda: maintain(
                    self.gh,
                    decision,
                    self.cfg,
                    workflow="nexkit.yml",
                    ref="main",
                    alerts=self.alerts,
                )
            )
            self.gh.runs[dispatch["run_id"]] = {"status": "completed"}
            # The sweep that runs has seen every change that GitHub sent it no event for.
            self.unseen = False
            self.check()
        else:
            self.run(dispatch)

    def play_step(self, dispatch):
        """A `step` run, in the issue's queue: it runs the issue's step, unless a sweep's wait
        played it already, or GitHub dropped it (`lose`)."""
        run_id = dispatch["run_id"]
        if self.gh.runs[run_id]["status"] == "completed":
            return
        self.steps += 1
        self.test.assertLess(self.steps, MAX_STEPS, f"a loop: {self.played}")
        before = len(self.gh.dispatches)
        self.take_group_run(dispatch["inputs"])
        decision = self.route_step(dispatch["inputs"])
        if decision["action"] == "none":
            # As `nexkit route` ends it: a step with nothing to do, such as an approval of a
            # commit that is no longer the head. It replies where the decision names a place.
            if decision.get("reply_to"):
                self.gh.comment(decision["reply_to"], decision["reason"])
            self.gh.runs[run_id] = {"status": "completed"}
            return
        lines = self.maintained_by(decision)
        # A split that GitHub refused in part still starts the sweep, and so does a revised one.
        starts = ("Split #", "Could not split #", "Revised the split of #")
        if any(line.startswith(starts) for line in lines):
            self.split_sweeps.update(
                place
                for place in range(before, len(self.gh.dispatches))
                if self.gh.dispatches[place]["inputs"].get("command") == "autopilot"
            )
        self.gh.runs[run_id] = {"status": "completed"}

    def route_step(self, inputs):
        """The decision of a `step` run's `route`. When `stop_step` names the prefix of this
        step's note, GitHub's error stops its first read, the pull request's, once: both
        `_approval_step` and `_criteria_step` read it first."""
        if self.stop_step and inputs.get("note", "").startswith(self.stop_step[0]):
            stopper = support.Stopping(self.gh, at=("pull", 0), error=self.stop_step[1])
            self.stop_step = None
            decision = route(stopper, "workflow_dispatch", {}, inputs)
            self.stopped_step = stopper.calls.count("pull") > 0
            return decision
        return route(self.gh, "workflow_dispatch", {}, inputs)

    def wait_for_ends(self, gh, run_ids, tries=0, delay=0):
        """The sweep job's wait for its `step` runs: they run while it waits."""
        for dispatch in self.gh.dispatches:
            if dispatch.get("run_id") in run_ids:
                self.play_step(dispatch)
        return f"The {len(run_ids)} step runs ended."

    def sweep(self):
        """A sweep and its `step` runs, in the order the sweep job plays them."""
        sent = []

        def work():
            lines = autopilot.sweep(self.gh, self.cfg, "nexkit.yml", "main", sent=sent)
            return lines + [self.wait_for_ends(self.gh, sent)]

        return self.job(work)

    def approve(self, commit=None, login="olivia", at=None, pull=6):
        """A writer's approval of pull request `pull` (6 by default) on `commit` (its head by
        default): the review GitHub
        holds, submitted at `at` when given, and the run of the approval, which sends a `step`
        into the issue's queue. Returns the lines of that run."""
        number, pull = pull, self.gh.pulls[pull]
        review = {
            # Numbered by the approvals alone: the App's own reviews are listed too.
            "id": 9000 + sum(1 for r in self.gh.pr_reviews[number] if r["id"] >= 9000),
            "state": "APPROVED",
            "user": {"login": login},
            "commit_id": commit or pull["head"]["sha"],
        }
        if at:
            review["submitted_at"] = at
        self.gh.pr_reviews[number].append(review)
        event = {
            "action": "submitted",
            "review": {**review, "state": "approved"},
            "pull_request": {**pull, "base": {"ref": "main", "repo": {"full_name": "acme/app"}}},
        }
        decision = route(self.gh, "pull_request_review", event)
        return self.job(
            lambda: maintain(self.gh, decision, self.cfg, workflow="nexkit.yml", ref="main")
        )

    def tick(self, *indexes, login="olivia", at=None, issue=5, pull=6, stop=None):
        """A writer's tick of the criteria `indexes` (0-based) in the latest plan comment of issue
        `issue` (5 by default), whose pull request is `pull` (6 by default), made at `at`, a
        minute after the pull request's latest round comment by default: the comment as GitHub
        holds it, with the two revisions of its edit history, the `edited` event, and the run of
        the edit (`maintain`). With `stop`, a GitHub error that stops the edit's own run at its
        first read of the issue's comments; `stopped_edit` says whether it did. Returns the lines
        of that run."""
        if at is None:
            round_comment = self.gh.comments_matching(pull, "NexKit round ")[-1]
            started = datetime.fromisoformat(round_comment["created_at"].replace("Z", "+00:00"))
            at = (started + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        latest = state.latest_plan(self.gh.comments(issue))["id"]
        [comment] = [c for c in self.gh.comments(issue) if c["id"] == latest]
        before = comment["body"]
        lines = {
            box[1]: True for i, box in enumerate(state.criteria_boxes([before])) if i in indexes
        }
        comment["body"] = state.with_ticks(before, lines)
        comment["revisions"] = [
            *(comment.get("revisions") or [(BOT_LOGIN, before, "2026-01-01T00:00:00Z")]),
            (login, comment["body"], at),
        ]
        comment["editors"] = state.record_editors(
            [(who, text) for who, text, _ in comment["revisions"]]
        )
        event = {
            "action": "edited",
            "issue": {"number": issue},
            "comment": comment,
            "sender": {"login": login, "type": "User"},
        }
        gh = self.gh
        if stop:
            gh = support.Stopping(self.gh, at=("comments", 0), error=stop)
        decision = route(gh, "issue_comment", event, cfg=self.cfg)
        if stop:
            self.stopped_edit = gh.calls.count("comments") > 0
        if decision["action"] != "maintain":
            # `nexkit route` replies where the decision names a place.
            if decision.get("reply_to"):
                self.gh.comment(decision["reply_to"], decision["reason"])
            return [decision["reason"]]
        return self.maintained_by(decision)

    def waited(self, inputs):
        """The waiting run, as a job that checks what it sent (`job`)."""
        self.job(lambda: self._waited(inputs))

    def _waited(self, inputs):
        """The run that waits for paused commands, and for the reset of the App's calls that a
        sweep gave it: it routes first, as the run does once it has its group, then time
        passes until the first of them comes due, then it starts what is due."""
        now = datetime.now(UTC)
        decision = route(self.gh, "workflow_dispatch", {}, inputs)
        due = [
            at
            for _, _, run, at in paused_runs(self.gh, now, self.cfg)
            if waited_for(self.cfg, run, at, now)
        ]
        calls = autopilot.parse_iso(decision.get("calls"))
        if calls:
            due.append(calls)
        if due and min(due) > now:
            before = self.shifted
            # It waits until the first comes due, or until its own deadline.
            self.later(min(min(due), now + timedelta(minutes=longest_reach(self.cfg))) - now)
            if calls:
                decision["calls"] = autopilot.iso(calls - (self.shifted - before))
        before = len(self.gh.dispatches)
        maintain(self.gh, decision, self.cfg, workflow="nexkit.yml", ref="main")
        self.waits.append([d["inputs"]["command"] for d in self.gh.dispatches[before:]])

    def run(self, dispatch):
        """The run of a dispatch, by the outcome that the script gives: `lost` (GitHub never
        started it), `stall`, `stall_after_agent`, `cancelled` (a newer run in the item's group
        cancelled it after its round comment), a result with `unreported`, or one that reports."""
        inputs, run_id = dispatch["inputs"], dispatch["run_id"]
        outcome = self.script(self, inputs)
        if outcome == "lost":
            # GitHub dropped it from the queue: its run never started, and no comment.
            self.gh.runs[run_id] = {"status": "completed", "conclusion": "cancelled"}
            self.played.append((inputs["command"], int(inputs["number"]), "lost"))
            return
        os.environ["GITHUB_RUN_ID"] = str(run_id)
        self.gh.runs[run_id] = {"status": "in_progress"}
        self.take_group_run(inputs)
        decision = route(
            self.gh, "workflow_dispatch", {"sender": {"login": BOT_LOGIN}}, inputs, cfg=self.cfg
        )
        # As `nexkit route` does once it read the configuration.
        decision = skip_unaffected(self.gh, decision, self.cfg)
        if outcome == "refused":
            decision = {"action": "none", "reason": "refused"}
        elif isinstance(outcome, dict) and outcome.get("refused"):
            decision = {"action": "none", "reason": outcome["refused"]}
        if decision["action"] == "none":
            # `route` refused it. `nexkit route` replies where the decision names a place.
            if decision.get("reply_to"):
                self.gh.comment(decision["reply_to"], decision["reason"])
            # For a command NexKit started by itself, the run starts a sweep that waits for it
            # to end (`cli._refused_dispatch`).
            if auto_kinds(inputs.get("auto")) - {"false"}:
                lost = {
                    "action": "maintain",
                    "task": "lost",
                    "after": run_id,
                    "number": int(inputs["number"]),
                    "reason": decision["reason"],
                }
                self.job(
                    lambda: maintain(self.gh, lost, self.cfg, workflow="nexkit.yml", ref="main")
                )
            self.gh.runs[run_id] = {"status": "completed"}
            self.played.append((inputs["command"], int(inputs["number"]), decision["reason"]))
            return
        if decision["action"] == "maintain":
            # `route` handed the command to the `maintain` job, such as for a pull request
            # whose base branch already holds its change; no agent runs.
            self.job(
                lambda: maintain(self.gh, decision, self.cfg, workflow="nexkit.yml", ref="main")
            )
            self.gh.runs[run_id] = {"status": "completed"}
            self.played.append((inputs["command"], int(inputs["number"]), decision["task"]))
            return
        progress.start(self.gh, decision)
        if outcome == "stall":
            # The runner was lost: report never ran, and the run's `finish` job starts a
            # sweep that waits for the run to end.
            self.job(
                lambda: autopilot.after_unreported(self.gh, self.cfg, "nexkit.yml", "main", run_id)
            )
            self.gh.runs[run_id] = {"status": "completed", "conclusion": "failure"}
            self.played.append((inputs["command"], int(inputs["number"]), "stall"))
            return
        if outcome == "stall_after_agent":
            # The agent job ran to its end and published nothing, then the run lost its report.
            self.gh.jobs[run_id] = ended_jobs("agent")
            self.job(
                lambda: autopilot.after_unreported(self.gh, self.cfg, "nexkit.yml", "main", run_id)
            )
            self.gh.runs[run_id] = {"status": "completed", "conclusion": "failure"}
            self.played.append((inputs["command"], int(inputs["number"]), "unreported"))
            return
        if outcome == "cancelled":
            # A newer run in the item's group cancelled it after it began: GitHub runs neither its
            # `report` nor its `finish` job, so no sweep starts after it.
            self.gh.runs[run_id] = {"status": "completed", "conclusion": "cancelled"}
            self.played.append((inputs["command"], int(inputs["number"]), "cancelled"))
            return
        artifacts = Path(self.tmp.name) / str(run_id)
        needs = self.stages(decision, outcome, artifacts)
        if run_id in self.gh.cancelled:
            # NexKit stopped the run in its checks: no `report` or `finish` job runs.
            self.played.append((inputs["command"], decision["target"], "superseded"))
            return
        if outcome.get("unreported"):
            number = int(inputs["number"])
            self.unreported(run_id, inputs["command"], number, outcome, decision, needs, artifacts)
            return
        if outcome.get("report_stopped"):
            self.stop_report(decision, needs, artifacts)
        split_error = outcome.get("split_stopped")
        if split_error == "rate_limit":
            self.stop_split(decision, needs, artifacts)
            split_error = None
        with (
            contextlib.redirect_stdout(io.StringIO()),
            # An error that does not end by itself is met by the one try of `report`.
            mock.patch.object(autopilot, "split_above", side_effect=split_error)
            if split_error
            else contextlib.nullcontext(),
        ):
            result = self.job(
                lambda: report(
                    self.gh,
                    decision,
                    self.cfg,
                    needs,
                    artifacts,
                    workflow_ref=WORKFLOW,
                    default_branch="main",
                )
            )
        self.gh.runs[run_id] = {"status": "completed"}
        self.played.append((inputs["command"], decision["target"], result["outcome"]))

    def stop_report(self, decision, needs, artifacts):
        """The first try of a run's `report`, which GitHub's rate limit stops right after it
        stored the round's answer, and a sweep that runs before the job's second try, which the
        caller plays (`report-wait` runs `report` again in the same run)."""
        reset = datetime.now(UTC) + RATE_LIMITED_FOR
        error = GitHubError(403, "API rate limit exceeded for installation ID 1.", reset)
        stopping = StoppedAfterState(self.gh, error)
        with self.test.assertRaises(GitHubError), contextlib.redirect_stdout(io.StringIO()):
            report(
                stopping,
                decision,
                self.cfg,
                needs,
                artifacts,
                workflow_ref=WORKFLOW,
                default_branch="main",
            )
        self.test.assertTrue(stopping.raised)
        self.sweep()

    def stop_split(self, decision, needs, artifacts):
        """The first try of a round's `report`, which GitHub's rate limit stops at the read of the
        issues above the part, and the job's steps that follow (`cmd_report`, `report-wait`): the
        record of the limit, the ⏸️ line, and the wait for the reset. The caller's `report` is the
        second try."""
        reset = datetime.now(UTC) + RATE_LIMITED_FOR
        error = GitHubError(403, "API rate limit exceeded for installation ID 1.", reset)
        root = Path(self.tmp.name) / f"job-split-{decision['issue']}"
        slept = []
        with (
            mock.patch.object(autopilot, "split_above", side_effect=error),
            self.test.assertRaises(GitHubError),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            report(
                self.gh,
                decision,
                self.cfg,
                needs,
                artifacts,
                workflow_ref=WORKFLOW,
                default_branch="main",
            )
        autopilot.record_rate_limit(error, root)
        autopilot.show_rate_limit(self.gh, decision, error)
        # The merge that follows ends the round's comment, so what it showed is kept here.
        opening = pauses.PAUSES["githubLimit"].opening
        shown_on = decision.get("pr") or decision["issue"]
        self.paused = [c["body"] for c in self.gh.comments(shown_on) if opening in c["body"]]
        self.test.assertTrue(autopilot.wait_for_rate_limit(root, sleep=slept.append))
        self.test.assertEqual(len(slept), 1)

    def unreported(self, run_id, command, number, outcome, decision, needs, artifacts):
        """The end of a run whose `report` failed, though every job up to the review succeeded,
        as the round published and stored its pull request: the run ended without a report.
        `rate_limit` leaves the record of a rate limit that stopped it (`rate_limited`), and
        `report_stops` plays the job's own steps around two tries of `report`
        (`report_stopped`)."""
        self.gh.jobs[run_id] = ended_jobs("agent", "publish", "verify", "review", "report")
        if outcome.get("stored_wait"):
            # An earlier job of the run stored a wait to run the stage again, after a transient
            # error, before the report failed.
            host.stage_transient(
                self.gh, self.cfg, decision, datetime.now(UTC), "Overloaded.", write=True
            )
        if "rate_limit" in outcome:
            self.rate_limited(run_id, outcome["rate_limit"])
        if outcome.get("report_stops"):
            self.report_stopped(run_id, decision, needs, artifacts)
        self.job(
            lambda: autopilot.after_unreported(self.gh, self.cfg, "nexkit.yml", "main", run_id)
        )
        self.gh.runs[run_id] = {"status": "completed", "conclusion": "failure"}
        self.played.append((command, number, "unreported"))

    def report_stopped(self, run_id, decision, needs, artifacts):
        """The steps of the `report` job (`pipeline.yml`) when GitHub's rate limit stops its
        first try, and its try after the wait fails with a server error: `report` fails at its
        first `set_status`, which is before it stores the round's results, so the item stays
        `checking`. The job's own `record_rate_limit` writes the record, `wait_for_rate_limit`
        waits for the reset, `report` runs again and fails, and the record the job still
        holds is uploaded, as the job's last step does for a failed job."""
        root = Path(self.tmp.name) / f"job-{run_id}"
        reset = datetime.now(UTC) + RATE_LIMITED_FOR
        # A real clock gives each limit its own reset, as `rate_limited` does.
        reset += timedelta(seconds=len(self.gh.run_artifact_list))
        errors = (
            GitHubError(403, "API rate limit exceeded for installation ID 1.", reset),
            GitHubError(500, "Server Error"),
        )
        slept = []
        for number, error in enumerate(errors):
            stopping = Stopping(self.gh, at=("set_status", 0), error=error)
            with self.test.assertRaises(GitHubError), contextlib.redirect_stdout(io.StringIO()):
                report(
                    stopping,
                    decision,
                    self.cfg,
                    needs,
                    artifacts,
                    workflow_ref=WORKFLOW,
                    default_branch="main",
                )
            if number == 0:
                autopilot.record_rate_limit(error, root)
                waited = autopilot.wait_for_rate_limit(root, sleep=slept.append)
                self.test.assertTrue(waited)
                self.test.assertEqual(len(slept), 1)
        record = root / autopilot.RATE_LIMIT / autopilot.RATE_LIMIT_FILE
        if record.exists():
            # The step ignores a job with no record, as `if-no-files-found: ignore` says.
            self.upload_record(run_id, record.read_text())

    def rate_limited(self, run_id, reset):
        """GitHub's rate limit stopped the run's `report`, which left its record: the job
        started now, and the artifact was created a second after, with the reset `reset` after
        now, or null for None. `later` moves neither, so a sweep reads the record before time
        moves."""
        # A real clock gives each limit its own reset, and the engine ignores the event of
        # a reset that it has seen, so each record is a second later than the one before.
        at = datetime.now(UTC) + (reset or timedelta(0))
        at += timedelta(seconds=len(self.gh.run_artifact_list))
        record = {"reset": None if reset is None else autopilot.iso(at)}
        self.upload_record(run_id, json.dumps(record))

    def upload_record(self, run_id, record):
        """Upload the text `record` of a rate limit as the job's artifact. The `report` job
        started now, and the artifact was created a second after, as a sweep needs
        (`autopilot._rate_limit`)."""
        now = datetime.now(UTC)
        for job in self.gh.jobs[run_id]:
            if job["name"] == "nexkit / report":
                job["started_at"] = autopilot.iso(now)
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("limit.json", record)
        artifact = {
            "id": 9000 + run_id,
            "name": "nexkit-rate-limit",
            "expired": False,
            "size_in_bytes": len(data.getvalue()),
            "created_at": autopilot.iso(now + timedelta(seconds=1)),
        }
        self.gh.run_artifact_list.setdefault(run_id, []).append(artifact)
        self.gh.zips[artifact["id"]] = data.getvalue()

    def carry_out(self, decision):
        """The run of a command that a person's comment started, which `route` decided
        (`decision`): the script's outcome for its command, then the stages and the report, as
        `run` plays a dispatch."""
        run_id = next(self.runs)
        command = {"implement": "go"}.get(decision["action"], decision["action"])
        inputs = {"command": command, "number": str(decision["issue"])}
        outcome = self.script(self, inputs)
        os.environ["GITHUB_RUN_ID"] = str(run_id)
        self.gh.runs[run_id] = {"status": "in_progress"}
        progress.start(self.gh, decision)
        artifacts = Path(self.tmp.name) / str(run_id)
        needs = self.stages(decision, outcome, artifacts)
        if outcome.get("unreported"):
            target = decision["target"]
            self.unreported(run_id, command, target, outcome, decision, needs, artifacts)
            return
        with contextlib.redirect_stdout(io.StringIO()):
            result = self.job(
                lambda: report(
                    self.gh,
                    decision,
                    self.cfg,
                    needs,
                    artifacts,
                    workflow_ref=WORKFLOW,
                    default_branch="main",
                )
            )
        self.gh.runs[run_id] = {"status": "completed"}
        self.played.append((command, decision["target"], result["outcome"]))

    def stages(self, decision, outcome, artifacts):
        """Write what the agent, checks and review jobs leave, and publish a plan, a pull
        request or a new head as `publish` would. Returns `needs`."""

        def write(name, data):
            (artifacts / name).mkdir(parents=True, exist_ok=True)
            (
                artifacts / name / "result.json"
                if name != "nexkit-checks"
                else artifacts / name / "checks.json"
            ).write_text(json.dumps(data))

        start = self.gh.branch_sha("main")
        run_id = int(os.environ["GITHUB_RUN_ID"])
        self.gh.jobs[run_id] = jobs_in("agent")
        if outcome.get("working"):
            # What happens elsewhere while the agent works, before anything is published.
            outcome["working"](self)
        if outcome.get("meanwhile") and decision["action"] != "implement":
            # What happens elsewhere while the round runs on its pull request.
            outcome["meanwhile"](self, decision["pr"])
        agent = outcome.get("agent")
        if agent is not None and decision["action"] != "review":
            written = {"stage": decision["action"], **agent}
            if decision["action"] in ("implement", "fix") and agent["status"] == "done":
                # What the agent job leaves after it checked its output against the stage's
                # schema (`results/<stage>.schema.json`), which `report` stores for the engine.
                written.setdefault(
                    "output",
                    {
                        "status": "done",
                        "summary": agent.get("summary", ""),
                        "checks_run": [],
                        "changes": [],
                        "testing": "",
                    },
                )
            write("nexkit-agent", written)
        needs = {}
        published = {"published": False}
        issue_round = decision["action"] in ("plan", "implement")
        if issue_round and agent and agent["status"] == "done":
            closed = issue_closed(self.gh, decision["issue"])
        else:
            closed = False
        if closed:
            published = {"published": False, "issue_closed": True}
        elif decision["action"] == "plan" and agent and agent["status"] == "done":
            context = {"title": "x"}
            published = publish_plan(self.gh, decision, agent, context, self.cfg)
        elif decision["action"] == "implement" and agent and agent.get("no_change"):
            published = {"published": False, "no_change": True}
        elif decision["action"] == "implement" and agent and outcome.get("publish_stopped"):
            # GitHub stopped `publish` after the agent finished: it opened no pull request.
            published = {"published": False, "transient": True, "error": outcome["publish_stopped"]}
        elif decision["action"] == "implement" and agent and agent["status"] == "done":
            pull = self.gh.create_pull("x", decision["branch"], "main", "Closes it.")
            published = {"published": True, "pr": pull["number"], "head": self.head(pull["number"])}
            if outcome.get("meanwhile"):
                # What happens elsewhere while the round checks and reviews its pull request.
                outcome["meanwhile"](self, pull["number"])
        elif decision["action"] == "fix" and agent and agent.get("already_done"):
            # The publish job revises the plan's criteria and pushes nothing.
            revise_plan(self.gh, decision, written)
            published = {"published": False, "recheck": True, "already_done": True}
            published.update(pr=decision["pr"], head=decision["head"])
        elif decision["action"] == "fix" and agent and agent.get("recheck"):
            published = {"published": False, "recheck": True, "pr": decision["pr"]}
            published["head"] = decision["head"]
        elif decision["action"] == "fix" and agent and agent["status"] == "done":
            published = {"published": True, "pr": decision["pr"], "head": self.head(decision["pr"])}
            # The publish job revises the plan's criteria right after it pushes the commit.
            revise_plan(self.gh, decision, written)
        published.update(outcome.get("publish") or {})
        tip = self.gh.branch_sha("main")
        if published.get("head") and tip != start and not published.get("conflicts"):
            # The base branch moved while the agent worked, without a conflict.
            if self.gh.strict and self.catch_up:
                published["updated"] = tip
            elif self.gh.strict:
                self.gh.pulls[published["pr"]]["mergeable_state"] = "behind"
        needs["publish"] = {"outputs": {"result": json.dumps(published)}}
        publish_stopped = decision["action"] == "implement" and outcome.get("publish_stopped")
        if (
            decision["action"] in ("implement", "fix")
            and agent
            and agent["status"] == "done"
            and not publish_stopped
        ):
            # The publish job stores the round right after it pushes its commit, so the stored
            # state waits for the round's checks while they run.
            store_round(self.gh, self.cfg, decision, written, published, artifacts / "nexkit-agent")
        # A head that conflicts with the base branch's tip gets no checks or review.
        reviewing = decision["action"] == "review" or (
            published.get("head") and not published.get("conflicts")
        )
        if reviewing and outcome.get("checking"):
            # What happens elsewhere while the round runs its checks.
            self.gh.jobs[run_id] = jobs_in("verify")
            outcome["checking"](self, published.get("pr") or decision["pr"])
            if run_id in self.gh.cancelled:
                return needs
        self.gh.jobs[run_id] = jobs_in("review")
        if reviewing and "checks" in outcome:
            write("nexkit-checks", outcome["checks"])
        if reviewing and not decision.get("carry_from"):
            # The review job's context step reads the pull request's head before its agent step
            # starts, and that step runs no agent on a head that is not the checkout.
            pr = published.get("pr") or decision["pr"]
            moved = head_moved_result(
                published.get("head") or decision["head"], pull_head(self.gh, self.gh.pull(pr))
            )
            if moved:
                write("nexkit-review", moved)
                return needs
        if reviewing and outcome.get("reviewing"):
            # What happens elsewhere while the round runs its review.
            outcome["reviewing"](self, published.get("pr") or decision["pr"])
            if run_id in self.gh.cancelled:
                return needs
        if decision.get("carry_from"):
            # The review job compares the change with the approved one before any agent.
            carried = not outcome.get("changed")
            record = {"from": decision["carry_from"], "carried": carried, "why": ""}
            if not carried:
                record["why"] = "the change against `main` differs from the one the review approved"
            (artifacts / "nexkit-review").mkdir(parents=True, exist_ok=True)
            (artifacts / "nexkit-review" / "carry.json").write_text(json.dumps(record))
            if carried:
                write(
                    "nexkit-review",
                    {"stage": "review", "status": "carried", "carried": record["from"]},
                )
                return needs
        if reviewing and "review" in outcome:
            self.reviews += 1
            write("nexkit-review", outcome["review"])
        return needs

    def head(self, pull):
        sha = f"{next(self.heads):040x}"
        self.gh.pulls[pull]["head"]["sha"] = sha
        return sha

    def later(self, step):
        """Let `step` pass: move every record and comment of NexKit, and the time each issue closed,
        back by `step`, and move the clock that NexKit reads on by a little more. Each call moves
        the clock two seconds more than the one before. So a time that NexKit takes from its clock
        after a wait is later than any it took before, as on GitHub, even when the waits fall in
        the same real second: the engine names a resume by its time and ignores a time that it has
        seen."""
        self.moves += 1
        extra = timedelta(seconds=2 * self.moves)
        self.clock.move(extra)
        self.elapsed += step + extra
        self.shifted += step
        for issue in self.gh.issues.values():
            if issue.get("closed_at"):
                at = datetime.fromisoformat(issue["closed_at"].replace("Z", "+00:00"))
                issue["closed_at"] = (at - step).strftime("%Y-%m-%dT%H:%M:%SZ")
        for comments in self.gh.issue_comments.values():
            for comment in comments:
                for key in ("created_at", "updated_at"):
                    at = datetime.fromisoformat(
                        (comment.get(key) or "2026-01-01T00:00:00Z").replace("Z", "+00:00")
                    )
                    comment[key] = (at - step).strftime("%Y-%m-%dT%H:%M:%SZ")
                found = next(run_comments([comment]), None)
                resume = found[1].get("resume") if found else None
                if isinstance(resume, dict) and resume.get("at"):
                    # When a paused run resumes, or one runs again after a transient error.
                    at = datetime.fromisoformat(resume["at"].replace("Z", "+00:00")) - step
                    resume["at"] = autopilot.iso(at)
                    comment["body"] = with_run(comment["body"], found[1])
                match = autopilot.RECORD_PATTERN.search(comment["body"])
                if match and comment["user"]["login"] == BOT_LOGIN:
                    record = json.loads(base64.b64decode(match.group(1)))
                    for key in ("at", "split_at"):
                        if record.get(key):
                            at = datetime.fromisoformat(record[key].replace("Z", "+00:00")) - step
                            record[key] = autopilot.iso(at)
                    comment["body"] = autopilot.RECORD_PATTERN.sub(
                        autopilot.record_marker(record), comment["body"]
                    )
                self.shift_state(comment, step)
        # The waiting runs that are still to run: when the calls reset that their note names.
        for dispatch in self.gh.dispatches[self.handled :]:
            inputs = dispatch["inputs"]
            found = CALLS_PATTERN.fullmatch(inputs.get("note") or "")
            if inputs.get("command") == "resume" and found:
                at = datetime.fromisoformat(found.group(1).replace("Z", "+00:00")) - step
                inputs["note"] = CALLS.format(autopilot.iso(at))
        if self.gh.rate:
            left, reset = self.gh.rate
            now = datetime.now(UTC)
            # The reset gives the calls back.
            reset -= step
            self.gh.rate = (5000, now + timedelta(hours=1)) if reset <= now else (left, reset)

    @staticmethod
    def shift_state(comment, step):
        """Move the times that the state document in `comment`, if it is one, holds back by
        `step`, such as the time a wait ends, and keep its revision and its cursor."""
        if not comment["body"].startswith("### NexKit state"):
            return
        held = item_state.find([comment])[1]
        if held is None:
            return

        def moved(value):
            if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value):
                at = datetime.fromisoformat(value.replace("Z", "+00:00")) - step
                return at.strftime("%Y-%m-%dT%H:%M:%SZ")
            if isinstance(value, dict):
                return {key: moved(item) for key, item in value.items()}
            if isinstance(value, list):
                return [moved(item) for item in value]
            return value

        comment["body"] = item_state.render(moved(held), item_state.since(comment))

    # -- the invariant --------------------------------------------------------------

    def check(self, quiet=False):
        """Every issue in scope is carried on, or waits for a person, listed and mentioned;
        when nothing is left to run, none is carried on by a run that does not exist."""
        _, steps = autopilot.preview(self.gh, self.cfg)
        data = collect(self.gh, self.cfg, workers=1)
        listed = {(item["number"], item["reason"]) for item in data["needs_person"]}
        people = {s["number"] for s in steps if s["state"] == "waits" and s.get("person")}
        # A `step` run that splits an issue starts a sweep, which sends the mention.
        sweeping = any(place >= self.handled for place in self.split_sweeps)
        for step in steps:
            where = f"#{step['number']} {step['state']}: {step['reason']} after {self.played}"
            if step["state"] == "waits" and step.get("person"):
                numbers = {step["number"], step.get("pull")}
                self.test.assertTrue(
                    any((n, step["reason"]) in listed for n in numbers), f"not listed: {where}"
                )
                if self.cfg["notify"] and not sweeping and not self.unseen:
                    self.test.assertTrue(step.get("mentioned"), f"nobody mentioned: {where}")
            if quiet:
                # Or it waits for an issue that waits for a person, who hears about that one.
                awaited = {int(n) for n in re.findall(r"#(\d+)", step["reason"])}
                # A parent that waits for its sub-issues awaits each, one of which may wait
                # for a person. Another issue that has sub-issues does not wait for them.
                # A part that is itself split waits for its own, and so on down the levels.
                if step["reason"] == "a parent issue: autopilot works on its sub-issues":
                    below = [step["number"]]
                    while below:
                        found = {part["number"] for part in self.gh.sub_issues(below.pop())}
                        below += sorted(found - awaited)
                        awaited |= found
                # A label that holds an issue is a person's own choice.
                self.test.assertTrue(
                    step["state"] == "held"
                    or (step["state"] == "waits" and (step.get("person") or awaited & people)),
                    f"stuck with nothing running: {where}",
                )
        for pull in self.gh.pulls.values():
            self.budget(pull["number"])

    def budget(self, pull):
        """The item's stored `rounds.counted` counts the automatic fix rounds that ran to their
        end, each once when it ends: none that is still running, paused, waiting to run again,
        lost, never run by GitHub or stopped outside the agent's work, and not the one more try
        of a retried or resumed run, which counts in place of the run it carries on. It stays
        within the limit."""
        comments = self.gh.comments(pull)
        _, state = read_state(comments)
        if not state or state.get("person"):
            return
        issue = state["issue"]
        # The engine counts per issue, and the comments per pull request: an issue with a second
        # pull request is checked on its latest one.
        latest = max(
            number
            for number in self.gh.pulls
            if (read_state(self.gh.comments(number))[1] or {}).get("issue") == issue
        )
        doc = item_state.read(self.gh, issue)[1]
        if doc is None or latest != pull:
            return
        rows = [run for _, run in run_comments(comments) if "round" in run]
        # A round's runs: a resumed or retried run carries on the run before it, and counts in
        # its place.
        last = []
        for before, run in zip([None, *rows], rows, strict=False):
            if (run.get("retry") or run.get("resumed")) and last and before is last[-1]:
                last[-1] = run
            elif (
                run["trigger"].startswith("fix (")
                and "auto" in run["trigger"][5:-1].split(", ")
                and not run.get("conflicts")
            ):
                last.append(run)
        ran = []
        for run in last:
            ended = run.get("status") in (SUCCESS, FAILURE)
            # A run whose report was lost counts nothing: the run that carries it on does.
            ended = ended and run.get("outcome") not in {
                *UNCOUNTED,
                autopilot.RETRY_WAITING,
                "lost",
            }
            if ended:
                ran.append(run)
        limit = self.cfg["fix"]["max_auto_rounds"]
        counted = doc["rounds"]["counted"]
        self.test.assertLessEqual(
            counted, limit, f"budget: #{pull} counts more rounds than {limit}"
        )
        self.test.assertEqual(counted, len(ran), f"budget: #{pull}: {self.played}")


def routed(gh, cfg, event):
    """The run of a comment, as `nexkit route` makes it: `cli._take`, then `route` on what
    it took. Returns the decision and the events that reached the engine."""
    real, sent = host.step, []

    def spy(state, one, found):
        sent.append(one)
        return real(state, one, found)

    with mock.patch.object(host, "step", spy), contextlib.redirect_stdout(io.StringIO()):
        taken = cli._take(gh, cfg, "issue_comment", event)
        decision = route(gh, "issue_comment", event, cfg=cfg, taken=taken)
    return decision, sent


class ItemGroup:
    """One work item's concurrency group, as GitHub keeps it: one run runs and one waits, and a
    run queued while another waits replaces it, so its event is never answered by its own run.
    Each run takes the item's events from their sources as `nexkit route` does at its start
    (`cli._take`, docs/github-host.md#take-and-store-events-one-at-a-time), on a state comment
    that is already stored, or, with `stored` off, with none, so that the first run stores the
    item's first state. With
    `routes`, a run that is queued with the comment of its event also routes it (`route`) on what
    it took, as `nexkit route` does, and `decisions` holds each run's decision."""

    NUMBER = 5

    def __init__(self, test, stored=True, routes=False):
        self.test = test
        self.routes = routes
        self.comments = {}  # the comment that gave a run its event
        self.decisions = {}  # what each run that routed decided
        self.gh = FakeGitHub()
        self.cfg = make_config(autopilot={"enabled": True})
        self.gh.add_issue(self.NUMBER)
        if stored:
            first, _, _ = engine_step(None, {**CREATED, "item": str(self.NUMBER)})
            test.assertTrue(item_state.write(self.gh, self.NUMBER, first, (None, None)))
        self.running = None
        self.waiting = None
        self.replaced = []  # the runs that a newer one replaced, which never ran
        self.failed = []  # the runs that failed because every write lost
        self.answered = []  # the id of each event that a run sent to the engine, in order
        self.clock = itertools.count(1)

    def post(self, body, login="alice"):
        """A person's comment on the item, one second after the one before."""
        at = f"2026-01-02T00:00:{next(self.clock):02d}Z"
        return self.gh.human_comment(self.NUMBER, body, login=login, at=at)

    def queue(self, run, comment=None):
        """A run of the item's group, whose event is the posted `comment`, starts when none
        runs, and otherwise waits, replacing the one that waits."""
        if comment is not None:
            self.comments[run] = comment
        if self.running is None:
            self._start(run)
            return
        if self.waiting is not None:
            self.replaced.append(self.waiting)
        self.waiting = run

    def finish(self):
        """The run that runs ends, and the one that waits starts."""
        self.running, run, self.waiting = None, self.waiting, None
        if run is not None:
            self._start(run)

    def _start(self, run):
        """A run starts by taking the item's events, and fails when every try to store an
        answer lost."""
        self.running = run
        real, take = host.step, host.take

        def spy(state, event, found):
            self.answered.append(event["id"])
            return real(state, event, found)

        def quick(gh, cfg, number):
            return take(gh, cfg, number, sleep=lambda seconds: None)

        # The event of a run in the item's group: a comment on the item.
        comment = self.comments.get(run) if self.routes else None
        event = {
            "action": "created",
            "issue": {"number": self.NUMBER},
            "comment": comment or {"id": 1},
        }
        with (
            mock.patch.object(host, "step", spy),
            mock.patch.object(host, "take", quick),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            try:
                taken = cli._take(self.gh, self.cfg, "issue_comment", event)
                if comment is not None:
                    self.decisions[run] = route(
                        self.gh, "issue_comment", event, cfg=self.cfg, taken=taken
                    )
            except item_state.Moved:
                self.failed.append(run)
                self.finish()

    def state(self):
        return item_state.read(self.gh, self.NUMBER)[1]

    def cursor(self):
        return item_state.since(item_state.read(self.gh, self.NUMBER)[0])

    def losing(self):
        """Every write of a run loses: another job stores its answer to a hold, as the
        group's other writers would, between a write's read and its edit."""
        return mock.patch.object(self.gh, "issue_comment", self._other_first(self.gh.issue_comment))

    def _other_first(self, real):
        busy = []

        def read(comment_id):
            if not busy:
                busy.append(True)
                found = item_state.read(self.gh, self.NUMBER)
                other = {**(RELEASED if found[1]["hold"] else HELD), "item": str(self.NUMBER)}
                other["id"] = f"other-{found[1]['revision']}"
                new, _, _ = engine_step(found[1], other)
                self.test.assertTrue(item_state.write(self.gh, self.NUMBER, new, found))
                busy.clear()
            return real(comment_id)

        return read


def review_state(gh, head):
    """The state of `nexkit/review` on `head`."""
    return {s["context"]: s for s in gh.commit_statuses(head)}["nexkit/review"]["state"]


def red_main(gh):
    """`ci.yml` failed on `main` twice, in the step that runs `make test`, where its test
    reporter names the failing test."""
    gh.workflow_history["ci.yml"] = [
        {
            "id": 50,
            "head_branch": "main",
            "head_repository": {"full_name": "acme/app"},
            "event": "push",
            "head_sha": "e" * 40,
            "status": "completed",
            "conclusion": "failure",
            "run_attempt": 2,
            "html_url": "https://github.com/acme/app/actions/runs/50",
            "created_at": autopilot.iso(datetime.now(autopilot.UTC)),
        }
    ]
    gh.jobs[50] = [{"id": 501, "name": "Unit tests", "conclusion": "failure"}]
    gh.logs[501] = (
        b"##[group]Run make test\n##[endgroup]\nFAIL\n"
        b"##[error]Process completed with exit code 1.\n"
    )
    gh.annotations[501] = [
        {
            "annotation_level": "failure",
            "title": "Orders > adds tax",
            "path": "web/src/orders.test.ts",
            "message": "expected 2 to be 3",
        }
    ]


def alert(number=1, ghsa="GHSA-aaaa-bbbb-cccc", severity="high", package="lodash"):
    """A Dependabot alert, as GitHub lists it."""
    return {
        "number": number,
        "html_url": f"https://github.com/acme/app/security/dependabot/{number}",
        "dependency": {
            "package": {"ecosystem": "npm", "name": package},
            "manifest_path": "web/package-lock.json",
        },
        "security_advisory": {
            "ghsa_id": ghsa,
            "cve_id": "CVE-2026-1",
            "summary": "Prototype pollution",
            "severity": severity,
        },
        "security_vulnerability": {
            "vulnerable_version_range": "< 4.17.21",
            "first_patched_version": {"identifier": "4.17.21"},
        },
    }


def issues(pipe):
    """The numbers of the issues, without pull requests."""
    return sorted(n for n, issue in pipe.gh.issues.items() if "pull_request" not in issue)


def config(**kw):
    autopilot_settings = {"enabled": True, "answer": "recommended", **kw.pop("autopilot", {})}
    return make_config(
        autopilot=autopilot_settings,
        merge={"auto": True, **kw.pop("merge", {})},
        conflicts={"auto_resolve": True},
        notify=["olivia"],
        **kw,
    )


def reviewed_with(test, statuses, **kw):
    """A pipeline in which issue 5 is planned with one criterion for each of `statuses`, and
    implemented, and each review gives the criterion that status. Played until it waits."""
    names = ("A test shows it.", "Another shows it.", "A third shows it.")[: len(statuses)]

    def script(pipe, inputs):
        if inputs["command"] == "plan":
            return plan(acceptance_criteria=list(names))
        found = done()
        found["review"]["output"]["criteria"] = [
            {"criterion": name, "status": status, "evidence": "It does."}
            for name, status in zip(names, statuses, strict=True)
        ]
        return found

    pipe = Pipeline(test, config(**kw), script)
    pipe.issue(5)
    pipe.play()
    return pipe


class ScenarioTests(unittest.TestCase):
    def test_an_issue_is_planned_implemented_reviewed_and_merged(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertTrue(pipe.gh.comments_matching(5, "NexKit autopilot finished milestone M1"))

    def test_a_sweep_and_its_step_runs_take_a_plan_that_needs_nobody_to_its_merge(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual(pipe.gh.merged, [(6, pipe.gh.pulls[6]["head"]["sha"], "squash")])
        # The sweeps wrote none of it: each start and the close came from a `step` run.
        steps = [d["inputs"] for d in pipe.gh.dispatches if d["inputs"]["command"] == "step"]
        self.assertTrue(steps)
        self.assertEqual({step["number"] for step in steps}, {"5"})
        self.assertTrue(pipe.gh.comments_matching(5, "NexKit autopilot finished milestone M1"))

    def test_a_writers_comment_after_the_merge_gets_one_reply_and_starts_nothing(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        # The fake merges at a fixed past time: the window of the reply runs from now.
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        pipe.gh.pulls[6]["merged_at"] = pipe.gh.issues[5]["closed_at"]
        pipe.gh.human_comment(5, "also allow 300 characters", at=now)
        played, dispatched = list(pipe.played), len(pipe.gh.dispatches)
        pipe.sweep()
        [reply] = pipe.gh.comments_matching(5, "nexkit:after-close")
        self.assertIn("[#6](https://github.com/acme/app/pull/6) had already merged", reply["body"])
        self.assertIn("by `alice`", reply["body"])
        self.assertNotIn("300 characters", reply["body"])
        # It started no run, plan, round or merge, and the issue stays closed.
        self.assertEqual(pipe.played, played)
        self.assertEqual(len(pipe.gh.merged), 1)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual([d["inputs"]["command"] for d in pipe.gh.dispatches[dispatched:]], [])
        pipe.sweep()
        self.assertEqual(len(pipe.gh.comments_matching(5, "nexkit:after-close")), 1)

    def edit_plan_after_it_was_posted(self, edit, login="olivia", script=None, history=None):
        """A pipeline in which `login` edits the plan comment of issue 5 as `edit` says, right
        after NexKit posted it and before anything went on. `script` is the agents' script, and
        `history` the edit history that GitHub keeps, as `GitHub.comment_revisions` gives it,
        from the text the App wrote and the edited text (by default the two revisions). Returns
        the pipeline."""

        def agents(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script or agents)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while not pipe.played:
            pipe.drain_one()
        self.assertEqual(pipe.played[0][:2], ("plan", 5))
        # Only the sweep that follows the plan is waiting: no `go` has been sent yet.
        waiting = [d["inputs"]["command"] for d in pipe.gh.dispatches[pipe.handled :]]
        self.assertEqual(waiting, ["autopilot"])
        return self.rewrite_plan(pipe, edit, login, history)

    def rewrite_plan(self, pipe, edit, login="olivia", history=None, criterion="A test shows it."):
        """`login` edits the newest plan comment of issue 5, which lists `criterion`, as `edit`
        says, now, and GitHub keeps the history (see `edit_plan_after_it_was_posted`). Returns
        the pipeline."""
        [comment] = pipe.gh.comments_matching(5, "nexkit:plan")[-1:]
        written = comment["body"]
        self.assertIn(f"- [ ] {criterion}", written)
        comment["body"] = edit(written)
        at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        comment["updated_at"] = at
        revisions = [(BOT_LOGIN, written, comment["created_at"]), (login, comment["body"], at)]
        # As `GitHub.comment_editors` reads the whole history, whatever `history` makes of the
        # revisions that `comment_revisions` gives later.
        comment["editors"] = state.record_editors([(who, text) for who, text, _ in revisions])
        comment["revisions"] = history(revisions) if history else revisions
        return pipe

    def test_the_ticks_of_the_reviews_start_and_change_nothing_autopilot_would_not_do(self):
        def play(statuses, ticking):
            def script(pipe, inputs):
                if inputs["command"] == "plan":
                    return plan(acceptance_criteria=["A test shows it.", "Another shows it."])
                found = done()
                found["review"]["output"]["criteria"] = [
                    {"criterion": name, "status": status, "evidence": "It does."}
                    for name, status in zip(
                        ("A test shows it.", "Another shows it."), statuses, strict=True
                    )
                ]
                return found

            pipe = Pipeline(self, config(), script)
            pipe.issue(5)
            with contextlib.nullcontext() if ticking else mock.patch("nexkit.report.tick_plan"):
                pipe.play()
            [plan_comment] = pipe.gh.comments_matching(5, "nexkit:plan")
            boxes = state.criteria_boxes([plan_comment["body"]])
            runs = [(d["workflow"], d["inputs"]) for d in pipe.gh.dispatches]
            return pipe, [ticked for _, _, ticked, _ in boxes], runs

        for statuses, merged in ((("met", "met"), True), (("met", "unverifiable"), False)):
            with self.subTest(statuses):
                pipe, ticks, runs = play(statuses, ticking=True)
                plain, unticked, plain_runs = play(statuses, ticking=False)
                self.assertEqual(ticks, [status == "met" for status in statuses])
                self.assertEqual(unticked, [False, False])
                self.assertEqual(pipe.played, plain.played)
                self.assertEqual(pipe.gh.merged, plain.gh.merged)
                self.assertEqual(runs, plain_runs)
                self.assertEqual(bool(pipe.gh.merged), merged)
                # The edit of the plan comment was the App's own.
                [plan_comment] = pipe.gh.comments_matching(5, "nexkit:plan")
                self.assertTrue(state.bot_record(plan_comment))

    def reviewed_with(self, statuses, **kw):
        return reviewed_with(self, statuses, **kw)

    def test_a_writers_tick_of_the_one_unverified_criterion_merges_the_pull_request(self):
        pipe = self.reviewed_with(("met", "unverifiable"))
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        self.assertEqual(
            pipe.tick(1), ["#6: sent the confirmations of the criteria to #5's queue."]
        )
        # The edit's own run writes nothing but its step, and merges nothing.
        self.assertEqual(pipe.gh.merged, [])
        [step] = [
            d for d in pipe.gh.dispatches if d["inputs"].get("note", "").startswith("criteria")
        ]
        self.assertEqual(step["inputs"]["command"], "step")
        self.assertEqual(
            (step["inputs"]["number"], step["inputs"]["note"]),
            ("5", f"criteria 6 {pipe.gh.pulls[6]['head']['sha']}"),
        )
        pipe.drain()
        self.assertEqual(len(pipe.gh.merged), 1)
        self.assertIn("merged `", pipe.gh.run_comments(6)[-1]["body"])
        pipe.play()
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_writers_tick_that_leaves_an_unverified_criterion_unconfirmed_merges_nothing(self):
        pipe = self.reviewed_with(("unverifiable", "unverifiable"))
        sent = len(pipe.gh.dispatches)
        self.assertEqual(
            pipe.tick(0), ["#6: a criterion the review could not verify is still not confirmed."]
        )
        self.assertEqual(len(pipe.gh.dispatches), sent)
        pipe.drain()
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        # The second tick confirms the rest: now it merges.
        self.assertEqual(pipe.tick(0, 1)[0][:14], "#6: sent the c")
        pipe.drain()
        self.assertEqual(len(pipe.gh.merged), 1)

    def test_a_writers_tick_made_before_the_round_or_by_a_reader_merges_nothing(self):
        for login, at, why in (
            ("olivia", "2025-12-31T00:00:00Z", "still not confirmed"),
            ("bob", None, "needs write access"),
        ):
            with self.subTest(login=login, at=at):
                pipe = self.reviewed_with(("met", "unverifiable"))
                self.assertIn(why, pipe.tick(1, login=login, at=at)[0])
                pipe.drain()
                self.assertEqual(pipe.gh.merged, [])

    def test_a_writer_ticking_a_criterion_of_the_plan_leaves_autopilot_going(self):
        pipe = self.edit_plan_after_it_was_posted(
            lambda text: text.replace("- [ ] A test shows it.", "- [x] A test shows it.")
        )
        self.assertEqual(pipe.gh.comments_matching(5, "nexkit:plan")[0]["editors"], [BOT_LOGIN])
        pipe.drain()
        for _ in range(6):
            pipe.later(timedelta(hours=7))
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_writer_changing_a_criterion_of_the_plan_plans_it_again_with_the_diff(self):
        prompts, criteria = [], []

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            texts = support.prompt_texts(pipe.gh, {"action": "plan", "issue": 5, "note": ""})
            prompts.append(texts)
            # The re-plan holds the criterion that the diff's `+` line shows.
            lines = texts.get("since_plan", "").splitlines()
            added = [line[len("+- [ ] ") :] for line in lines if line.startswith("+- [ ] ")]
            criteria.append(added[0] if added else "A test shows it.")
            return plan(acceptance_criteria=[criteria[-1]])

        with mock.patch.object(autopilot, "start", wraps=autopilot.start) as started:
            pipe = self.edit_plan_after_it_was_posted(
                lambda text: text.replace("- [ ] A test shows it.", "- [ ] A test shows more."),
                script=script,
            )
            pipe.drain()
            for _ in range(6):
                pipe.later(timedelta(hours=7))
                autopilot.request(pipe.gh, "nexkit.yml", "main")
                pipe.drain()
        self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5), ("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        # The first plan was written before the edit; the re-plan's prompt holds the change.
        self.assertEqual(criteria, ["A test shows it.", "A test shows more."])
        self.assertNotIn("since_plan", prompts[0])
        self.assertIn("-- [ ] A test shows it.", prompts[1]["since_plan"])
        self.assertIn("+- [ ] A test shows more.", prompts[1]["since_plan"])
        self.assertIn("@olivia", prompts[1]["since_plan"])
        # The newest plan holds the edited criterion.
        found = pipe.gh.comments_matching(5, "nexkit:plan")
        self.assertIn("- [ ] A test shows more.", found[-1]["body"])
        self.assertTrue(state.bot_record(found[-1]))
        # The edited comment counts for nothing, before and after the new plan replaced it.
        self.assertFalse(state.bot_record(found[0]))
        self.assertIsNone(state.plan_data(found[0]))
        # The re-plan starts for the editor's change, and its run comment links the plan.
        replan = [c.args[1] for c in started.call_args_list if c.args[1]["command"] == "plan"][-1]
        self.assertEqual(replan["reason"], "`@olivia` edited the plan")
        self.assertEqual(replan["cause"], found[0]["html_url"])

    def test_an_edit_of_the_plan_before_the_go_begins_plans_again_and_the_first_go_runs_no_agent(
        self,
    ):
        gos = []

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            gos.append(inputs)
            if len(gos) == 1:
                # A writer edits the plan comment after the plan, before the first go's run begins.
                self.rewrite_plan(
                    pipe, lambda text: text.replace("A test shows it.", "A test shows more.")
                )
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("plan", 5), ("go", 5)])
        # The edit replaced the go with a plan, so the first go was refused and ran no agent.
        self.assertIn("starts nothing", pipe.played[1][2])
        self.assertEqual(len(pipe.gh.pulls), 1)
        self.assertEqual(pipe.played[3][2], "merged")
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_marker_that_a_writer_adds_to_the_plan_comment_counts_for_nothing(self):
        part = {"title": "Part", "summary": "A part.", "needs": []}
        record = state.plan_data_record(
            {"too_large": True, "split": [part], "questions": [], "acceptance_criteria": []}
        )

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = self.edit_plan_after_it_was_posted(lambda text: f"{text}\n\n{record}", script=script)
        [comment] = pipe.gh.comments_matching(5, "nexkit:plan")
        self.assertIsNone(state.plan_data(comment))
        self.assertFalse(state.bot_record(comment))
        pipe.drain()
        for _ in range(6):
            pipe.later(timedelta(hours=7))
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        # No part was filed from the marker: the plan was made again and went on to its merge.
        self.assertEqual(pipe.gh.sub_issues(5), [])
        self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5), ("plan", 5), ("go", 5)])

    def test_a_change_of_the_plan_that_is_not_a_whole_writers_one_leaves_autopilot_waiting(self):
        def edit(text):
            return text.replace("- [ ] A test shows it.", "- [x] A test shows nothing.")

        def blank(revisions):
            return [revisions[0], (revisions[1][0], None, revisions[1][2])]

        for why, login, history in (
            ("a revision without text", "olivia", blank),
            ("an editor who cannot write", "bob", None),
            ("a history that stops short", "olivia", lambda revisions: revisions[:1]),
            (
                "someone else's first revision",
                "olivia",
                lambda revisions: [("olivia", revisions[0][1], revisions[0][2]), revisions[1]],
            ),
        ):
            with self.subTest(why):
                pipe = self.edit_plan_after_it_was_posted(edit, login=login, history=history)
                pipe.drain()
                for _ in range(3):
                    pipe.later(timedelta(hours=7))
                    autopilot.request(pipe.gh, "nexkit.yml", "main")
                    pipe.drain()
                self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5)])
                self.assertEqual(pipe.gh.issues[5]["state"], "open")
                self.assertTrue(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_step_dispatch_that_never_ran_is_sent_again_by_the_job_that_sent_it(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.lose["step"] = 1
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(len(pipe.lost_dispatches), 1)
        kinds = [d["inputs"]["command"] for d in pipe.gh.dispatches]
        place = pipe.gh.dispatches.index(pipe.lost_dispatches[0])
        lost, again = pipe.gh.dispatches[place : place + 2]
        # The sweep that sent the step sent it again at once: no sweep came between.
        self.assertEqual(kinds[place : place + 2], ["step", "step"])
        self.assertEqual(lost["inputs"], again["inputs"])
        self.assertEqual(pipe.gh.runs[lost["run_id"]]["conclusion"], "cancelled")
        self.assertNotEqual(lost["run_id"], again["run_id"])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_step_that_github_never_starts_twice_makes_its_issue_wait_for_a_person(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                # The sweep after the plan sends the step that starts `go`: lose it and its resend.
                pipe.lose["step"] = 2
                return plan()
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5)])
        lost = [d for d in pipe.lost_dispatches if d["inputs"]["command"] == "step"]
        self.assertEqual(len(lost), 2)
        self.assertEqual(lost[0]["inputs"], lost[1]["inputs"])
        self.assertEqual(lost[0]["inputs"]["number"], "5")
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(stored["state"], "failed")
        self.assertEqual(stored["attention"]["reason"], "outage")
        [mention] = pipe.gh.comments_matching(5, "@olivia")
        self.assertIn("githubstatus.com", mention["body"])
        self.assertIn("`/nexkit plan`", mention["body"])
        self.assertTrue(any("waits for a person" in line for line in pipe.watched))
        # Later sweeps send no step and mention no one again: it waits for a person.
        steps = len([d for d in pipe.gh.dispatches if d["inputs"]["command"] == "step"])
        for _ in range(2):
            pipe.later(timedelta(hours=7))
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        self.assertEqual(
            len([d for d in pipe.gh.dispatches if d["inputs"]["command"] == "step"]), steps
        )
        self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5)])
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia")), 1)
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        pipe.check(quiet=True)

    def test_a_sweep_that_report_sends_and_github_never_ran_is_sent_again(self):
        ends = []
        for lose in (0, 1):
            armed = {"lose": lose}

            def script(pipe, inputs, armed=armed):
                if armed.pop("lose", 0):
                    pipe.lose["autopilot"] = 1
                return plan() if inputs["command"] == "plan" else done()

            pipe = Pipeline(self, config(), script)
            pipe.issue(5)
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
            ends.append(pipe)
        clean, lost = ends
        self.assertEqual(len(lost.lost_dispatches), 1)
        self.assertEqual(lost.lost_dispatches[0]["inputs"]["command"], "autopilot")
        self.assertEqual(lost.played, clean.played)
        self.assertEqual(lost.gh.issues[5]["state"], clean.gh.issues[5]["state"])
        self.assertEqual(lost.gh.issues[5]["state"], "closed")
        sweeps = [d for d in lost.gh.dispatches if d["inputs"]["command"] == "autopilot"]
        [dropped] = lost.lost_dispatches
        # The job that sent the sweep sent it once more with the same inputs.
        again = sweeps[sweeps.index(dropped) + 1]
        self.assertEqual(again["inputs"], dropped["inputs"])
        self.assertNotEqual(again["run_id"], dropped["run_id"])

    def test_sweeps_asked_for_while_one_is_queued_lead_to_one_more_sweep(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        for queue in (True, False):
            with self.subTest(queue=queue):
                pipe = Pipeline(self, config(), script)
                pipe.queue_sweeps = queue
                pipe.issue(5)
                before = len(pipe.gh.dispatches)
                # One job asks for four sweeps while none has started.
                pipe.job(
                    lambda pipe=pipe: [
                        autopilot.request(pipe.gh, "nexkit.yml", "main") for _ in range(4)
                    ]
                )
                requested = pipe.gh.dispatches[before : before + 4]
                self.assertEqual([d["inputs"]["command"] for d in requested], ["autopilot"] * 4)
                ids = [d["run_id"] for d in requested]
                pipe.drain()
                if not queue:
                    self.assertTrue(set(ids) <= set(pipe.swept))
                    continue
                self.assertEqual([i for i in ids if i in pipe.swept], [ids[3]])
                for replaced in ids[:3]:
                    self.assertEqual(pipe.gh.runs[replaced]["status"], "completed")
                    self.assertEqual(pipe.gh.runs[replaced]["conclusion"], "cancelled")
                    self.assertTrue(pipe.gh.jobs[replaced])
                self.assertEqual(pipe.lost_dispatches, [])
                self.assertFalse([line for line in pipe.watched if "never started" in line])
                # The job's check sent no sweep again: the next dispatch after the four is the
                # played sweep's own `step`.
                after = pipe.gh.dispatches[before + 4]
                self.assertEqual(after["inputs"]["command"], "step")
                self.assertEqual(pipe.played[0][:2], ("plan", 5))

    def test_a_round_that_blocks_after_autopilots_answer_waits(self):
        # Every go blocks, recommending that a person download the artifacts.
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else blocked()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("go", 5)])
        self.assertEqual(len(pipe.gh.comments_matching(5, "answers for the owner")), 1)
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia a person is needed")), 1)

    def test_an_issue_of_a_trusted_workflow_runs_like_a_persons(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        cfg = config(autopilot={"trusted_workflows": ["audit.yml"]})
        pipe = Pipeline(self, cfg, script)
        pipe.gh.runs[900] = {
            "id": 900,
            "path": ".github/workflows/audit.yml",
            "head_branch": "main",
            "head_repository": {"full_name": "acme/app"},
            "event": "schedule",
            "status": "completed",
            "created_at": "2026-11-01T10:00:00Z",
            "updated_at": "2026-11-01T10:10:00Z",
        }
        body = "<!-- nexkit:workflow audit.yml 900 -->\nStale docs."
        pipe.issue(5, body=body, user=ACTIONS_BOT)["created_at"] = "2026-11-01T10:05:00Z"
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_an_issue_a_watched_workflow_opened_is_planned_after_its_run_passes(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        cfg = config(
            autopilot={"trusted_workflows": ["audit.yml"], "watch_workflows": ["audit.yml"]}
        )
        pipe = Pipeline(self, cfg, script)
        run = {
            "id": 900,
            "path": ".github/workflows/audit.yml",
            "head_branch": "main",
            "head_repository": {"full_name": "acme/app"},
            "event": "schedule",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "head_sha": "e" * 40,
            "html_url": "https://github.com/acme/app/actions/runs/900",
            "created_at": "2026-11-01T10:00:00Z",
            "updated_at": "2026-11-01T10:10:00Z",
        }
        pipe.gh.runs[900] = run
        pipe.gh.workflow_history["audit.yml"] = [run]
        body = "<!-- nexkit:workflow audit.yml 900 -->\nStale docs."
        # The Actions token sends no issues event, so nothing starts a sweep yet.
        pipe.issue(5, body=body, user=ACTIONS_BOT)["created_at"] = "2026-11-01T10:05:00Z"
        self.assertEqual(pipe.gh.dispatches, [])
        # The end of the audit's run does.
        event = {
            "action": "completed",
            "workflow_run": {"id": 900, "path": ".github/workflows/audit.yml"},
        }
        decision = route(pipe.gh, "workflow_run", event)
        lines = pipe.job(
            lambda: maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")
        )
        self.assertEqual(lines, ["Started an autopilot sweep."])
        pipe.drain()
        self.assertEqual(pipe.played[0][:2], ("plan", 5))
        pipe.play()
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_an_issue_whose_marker_fails_waits_for_a_person_and_says_why(self):
        cfg = config(autopilot={"trusted_workflows": ["audit.yml"]})
        pipe = Pipeline(self, cfg, lambda pipe, inputs: plan())
        body = "<!-- nexkit:workflow audit.yml 404 -->\nStale docs."
        pipe.issue(5, body=body, user=ACTIONS_BOT)
        self.assertEqual(pipe.play(), [])
        [mention] = pipe.gh.comments_matching(5, "@olivia a person is needed")
        self.assertIn("its marker names run 404, which does not exist", mention["body"])

    def test_a_part_of_an_earlier_release_runs_once_a_writer_vouches_for_it(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5, body="<!-- nexkit:part 4 -->\nThe part.", user=ACTIONS_BOT)
        self.assertEqual(pipe.play(), [])
        [mention] = pipe.gh.comments_matching(5, "@olivia a person is needed")
        self.assertIn("comment `/nexkit trust` on it", mention["body"])
        # Someone without write access changes nothing, and nobody is mentioned again.
        pipe.gh.human_comment(5, "/nexkit trust", "bob", "NONE")
        self.assertEqual(pipe.play(), [])
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia a person is needed")), 1)
        comment = pipe.gh.human_comment(5, "/nexkit trust", "olivia", "OWNER")
        comment["created_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        decision = {"task": "trust", "issue": 5, "actor": "olivia", "comment_id": comment["id"]}
        maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_an_edit_after_the_vouch_stops_the_issue_until_a_writer_vouches_again(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                # While the plan runs, someone without write access edits the issue.
                edited = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                pipe.gh.edits[5] = [("bob", edited)]
                return plan()
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5, user="bob")
        pipe.gh.human_comment(5, "/nexkit trust", "olivia", "OWNER")
        self.assertEqual(pipe.play(), [("plan", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        [mention] = pipe.gh.comments_matching(5, "@olivia a person is needed")
        # It names who edited it in a code span, which mentions nobody.
        self.assertIn("`@bob` edited it without write access", mention["body"])

    def test_an_advisory_is_planned_fixed_and_merged_once(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(autopilot={"dependabot": "high"}), script)
        pipe.alerts = pipe.gh
        pipe.gh.alerts = [alert()]
        pipe.issue(4)
        played = pipe.play()
        # In the milestone scope too, though it has no milestone, and before other issues.
        self.assertEqual(played, [("plan", 5), ("plan", 4), ("go", 5), ("go", 4)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertIsNone(pipe.gh.issues[5]["milestone"])

    def test_an_alert_that_outlives_its_issue_starts_no_more_work(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(autopilot={"dependabot": "high"}), script)
        pipe.alerts = pipe.gh
        pipe.gh.alerts = [alert()]
        # The alert stays open after the merge: more sweeps open no second issue.
        played = pipe.play()
        self.assertEqual(played, [("plan", 1), ("go", 1)])
        pipe.later(timedelta(days=2))
        self.assertEqual(pipe.play(), played)
        self.assertEqual(len(pipe.gh.issues), 2)  # the issue and its pull request
        [word] = pipe.gh.comments_matching(1, autopilot.DEPENDABOT_STILL_OPEN)
        self.assertIn("@olivia", word["body"])
        pipe.later(timedelta(days=2))
        pipe.play()
        self.assertEqual(len(pipe.gh.comments_matching(1, autopilot.DEPENDABOT_STILL_OPEN)), 1)

    def test_the_parts_of_an_advisory_run_in_the_milestone_scope(self):
        parts = [{"title": "First part", "body": "A."}, {"title": "Second part", "body": "B."}]

        def script(pipe, inputs):
            if inputs["command"] == "plan" and int(inputs["number"]) == 1:
                return plan(too_large=True, split=parts)
            return plan() if inputs["command"] == "plan" else done()

        cfg = config(autopilot={"dependabot": "high"}, close_parent_issues=True)
        pipe = Pipeline(self, cfg, script)
        pipe.alerts = pipe.gh
        pipe.gh.alerts = [alert()]
        played = pipe.play()
        self.assertIn(("go", 2), played)
        self.assertIn(("go", 3), played)
        self.assertEqual(pipe.gh.issues[1]["state"], "closed")

    def test_an_edit_while_a_round_runs_stops_it_until_a_writer_vouches_again(self):
        def at(days):
            return (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if not pipe.gh.edits.get(5):
                # The author edits the issue just after this `/nexkit go` started.
                pipe.gh.edits[5] = [("bob", at(1))]
            if autopilot.edited_after_vouch(pipe.gh, pipe.gh.issues[5]):
                # What `context.gather` and the agent job make of it.
                return {"agent": {"status": "untrusted", "error": "@bob edited it"}}
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5, user="bob")
        pipe.gh.human_comment(5, "/nexkit trust", "olivia", "OWNER")
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "agent_untrusted")
        self.assertEqual(pipe.gh.pulls, {})
        comment = pipe.gh.human_comment(5, "/nexkit trust", "olivia", "OWNER")
        comment["created_at"] = at(2)
        played = pipe.play()
        self.assertEqual(played[2:], [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_comment_before_the_go_begins_plans_again_and_the_first_go_runs_no_agent(self):
        gos = []

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            gos.append(inputs)
            if len(gos) == 1:
                # A collaborator comments after the plan, before the first go's run begins.
                pipe.gh.human_comment(5, "Use port 8080.", at=now())
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("plan", 5), ("go", 5)])
        # The comment replaced the go with a plan, so the first go was refused and ran no agent.
        self.assertIn("starts nothing", pipe.played[1][2])
        self.assertEqual(len(pipe.gh.pulls), 1)
        self.assertEqual(pipe.played[3][2], "merged")
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def question_before_go(self, asks_change):
        """A writer's question after the plan, before the first go's run begins, as in
        `test_a_comment_before_the_go_begins_plans_again_and_the_first_go_runs_no_agent`. The
        change check of the plan that the question starts is faked at its result: the agent
        job builds its result with `change_check.outcome`, as `cli._agent` does. Returns
        (pipe, the plan runs' inputs, the played commands)."""
        plans, gos = [], []

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                plans.append(inputs)
                if len(plans) == 1:
                    return plan()
                checked = {
                    "status": "done",
                    "output": {"asks_change": asks_change, "reason": "It asks about the port."},
                    "attempts": [],
                }
                found = change_check.outcome(checked, "plan")
                return {"agent": found} if found else plan()
            gos.append(inputs)
            if len(gos) == 1:
                # A collaborator comments after the plan, before the first go's run begins.
                pipe.gh.human_comment(5, "Why port 8080?", at=now())
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        return pipe, plans, pipe.play()

    def test_a_question_before_the_go_begins_runs_no_plan_agent_and_the_old_plan_goes_on(self):
        pipe, plans, played = self.question_before_go(asks_change=False)
        self.assertEqual(played, [("plan", 5), ("go", 5), ("plan", 5), ("go", 5)])
        # The question replaced the first go with a plan whose comments only commented.
        self.assertIn("starts nothing", pipe.played[1][2])
        self.assertEqual(plans[1]["auto"], "autopilot,commented")
        self.assertEqual(plans[0]["auto"], "autopilot")
        # The check found no change: no plan comment came, and the go ran on the old plan.
        self.assertEqual(pipe.played[2][2], "no_change_asked")
        self.assertEqual(len(pipe.gh.comments_matching(5, "nexkit:plan")), 1)
        rows = [r for r in pipe.gh.run_comments(5) if r["run"]["command"] == "plan"]
        self.assertIn("The comment asked for no change:", rows[-1]["body"])
        self.assertIn("It asks about the port.", rows[-1]["body"])
        self.assertIn("starts `/nexkit go` on the plan", rows[-1]["body"])
        self.assertEqual(pipe.played[3][2], "merged")
        self.assertEqual(len(pipe.gh.pulls), 1)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_comment_before_the_go_that_asks_for_a_change_still_plans_again(self):
        pipe, plans, played = self.question_before_go(asks_change=True)
        self.assertEqual(played, [("plan", 5), ("go", 5), ("plan", 5), ("go", 5)])
        self.assertEqual(plans[1]["auto"], "autopilot,commented")
        self.assertEqual(pipe.played[2][2], "planned")
        self.assertEqual(len(pipe.gh.comments_matching(5, "nexkit:plan")), 2)
        self.assertEqual(pipe.played[3][2], "merged")
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_writer_s_edit_of_the_issue_plans_again_with_its_diff_before_any_go(self):
        prompts = []
        asked = [{"question": "Which port?", "options": ["80", "8080"], "recommended": 0}]

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            prompts.append(
                support.prompt_texts(pipe.gh, {"action": "plan", "issue": 5, "note": ""})
            )
            # The first plan waits for a person: no question has a recommended option.
            return plan(questions=asked) if len(prompts) == 1 else plan()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5)])
        pipe.gh.edit_issue(5, "Please add it.\nUse port 8080.", at=now())
        with mock.patch.object(autopilot, "start", wraps=autopilot.start) as started:
            played = pipe.play()
        self.assertEqual(played, [("plan", 5), ("plan", 5), ("go", 5)])
        self.assertNotIn("since_plan", prompts[0])
        self.assertIn("+Use port 8080.", prompts[1]["since_plan"])
        self.assertIn("@alice", prompts[1]["since_plan"])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        # The re-plan starts for the editor's change, and its run comment links the issue.
        first = started.call_args_list[0].args[1]
        self.assertEqual(first["command"], "plan")
        self.assertEqual(first["reason"], "`@alice` edited the issue after the plan")
        self.assertEqual(first["cause"], "https://github.com/acme/app/issues/5")

    def test_a_writer_s_edit_of_their_earlier_comment_plans_again_with_the_new_rule(self):
        prompts = []
        asked = [{"question": "Which port?", "options": ["80", "8080"], "recommended": 0}]

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            prompts.append(
                support.prompt_texts(pipe.gh, {"action": "plan", "issue": 5, "note": ""})
            )
            # The first plan waits for a person: no question has a recommended option.
            if len(prompts) == 1:
                return plan(questions=asked, acceptance_criteria=["A name has at most 200."])
            # The next plan holds the rule that the edit's diff shows.
            rule = "300" if "+Names have at most 300" in prompts[-1]["since_plan"] else "200"
            return plan(acceptance_criteria=[f"A name has at most {rule} characters."])

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        remark = pipe.gh.human_comment(5, "Names have at most 200 characters.")
        self.assertEqual(pipe.play(), [("plan", 5)])
        pipe.gh.edit_comment(remark, "Names have at most 300 characters.", at=now())
        with mock.patch.object(autopilot, "start", wraps=autopilot.start) as started:
            played = pipe.play()
        self.assertEqual(played, [("plan", 5), ("plan", 5), ("go", 5)])
        self.assertIn("-Names have at most 200", prompts[1]["since_plan"])
        plans = [c["body"] for c in pipe.gh.issue_comments[5] if "A name has at most" in c["body"]]
        self.assertIn("at most 300 characters", plans[-1])
        # The re-plan starts for the author's edit, and its run comment links the comment.
        first = started.call_args_list[0].args[1]
        self.assertEqual(first["reason"], "`@alice` edited their comment after the plan")
        self.assertEqual(first["cause"], remark["html_url"])
        # The edited comment is one that NexKit took as a change, so it has 👀.
        self.assertIn((remark["id"], "eyes"), pipe.gh.reactions)

    def test_an_edit_before_the_go_begins_plans_again_and_the_first_go_runs_no_agent(self):
        gos = []

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            gos.append(inputs)
            if len(gos) == 1:
                # A writer edits the issue after the plan, before the first go's run begins.
                pipe.gh.edit_issue(5, "Please add it, with port 8080.", at=now())
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("plan", 5), ("go", 5)])
        # The edit replaced the go with a plan, so the first go was refused and ran no agent.
        self.assertIn("starts nothing", pipe.played[1][2])
        self.assertEqual(len(pipe.gh.pulls), 1)
        self.assertEqual(pipe.played[3][2], "merged")
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_three_edits_while_a_plan_round_runs_plan_again_once_after_it(self):
        def at(seconds):
            when = datetime.now(UTC) + timedelta(seconds=seconds)
            return when.strftime("%Y-%m-%dT%H:%M:%SZ")

        def working(pipe):
            # The agent works on the first plan, whose run comment is ten seconds old, and a
            # writer edits the issue three times before the plan comment is posted. The next
            # run in the item's group takes the newest edit, which holds the earlier ones.
            for comment in pipe.gh.comments(5):
                comment["created_at"] = at(-10)
            for seconds in (-3, -2, -1):
                pipe.gh.edit_issue(5, f"Please add it, version {seconds}.", at=at(seconds))
            pipe.take_run(5)

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            return {**plan(), "working": working} if not pipe.played else plan()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        with mock.patch.object(autopilot, "start", wraps=autopilot.start) as started:
            played = pipe.play()
        # Three changes during one round start one more plan, and the go follows that plan.
        self.assertEqual(played, [("plan", 5), ("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        # The first plan's run comment says that a change waits for the round to end.
        [first, second, _] = [found["run"] for found in pipe.gh.run_comments(5)]
        self.assertEqual(
            first["changed"],
            "`@alice` edited the issue while this round ran "
            "([what changed](https://github.com/acme/app/issues/5)). The change waits for the "
            "round to end, then autopilot plans the issue again with it.",
        )
        self.assertNotIn("changed", second)
        # The re-plan says that the issue changed while the plan ran: no comment or edit shows
        # after the plan comment.
        steps = [call.args[1] for call in started.call_args_list]
        plans = [step for step in steps if step["command"] == "plan"]
        self.assertEqual(len(plans), 2)
        self.assertEqual(
            plans[1]["reason"], "the issue changed while its plan ran, so autopilot plans again"
        )

    def test_changes_during_a_hold_start_nothing_and_one_plan_when_it_ends(self):
        asked = [{"question": "Which port?", "options": ["80", "8080"], "recommended": 0}]
        prompts = []

        def at(seconds):
            when = datetime.now(UTC) + timedelta(seconds=seconds)
            return when.strftime("%Y-%m-%dT%H:%M:%SZ")

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            prompts.append(inputs)
            # The first plan waits for a person: no question has a recommended option.
            return plan(questions=asked) if len(prompts) == 1 else plan()

        settings = {"labels": {"on-hold": {"hold": True}}}
        pipe = Pipeline(self, config(autopilot=settings), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5)])
        pipe.gh.issues[5]["labels"] = [{"name": "on-hold"}]
        pipe.gh.label_event(5, "on-hold", at=at(1))
        pipe.gh.edit_issue(5, "Please add it.\nUse port 8080.", at=at(2))
        pipe.gh.edit_issue(5, "Please add it.\nUse port 8081.", at=at(3))
        pipe.take_run(5)
        # The changes wait for the hold, which starts nothing.
        self.assertEqual(pipe.play(), [("plan", 5)])
        self.assertIn("waitingChange", item_state.read(pipe.gh, 5)[1])
        pipe.gh.issues[5]["labels"] = []
        pipe.gh.label_event(5, "on-hold", "unlabeled", at=at(4))
        # The run of the `unlabeled` event takes it, and the one waiting change starts one plan.
        pipe.take_run(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_comment_while_the_go_runs_leaves_the_go_running_to_its_merge(self):
        during = []

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def working(pipe):
            # The agent works: the stored state holds the run as started, and a collaborator
            # comments. The comment is taken in the item's group at once.
            pipe.gh.human_comment(5, "Use port 8080.", at=now())
            pipe.take_run(5)
            doc = item_state.read(pipe.gh, 5)[1]
            during.append(
                (
                    doc["state"],
                    [(a["stage"], a.get("started")) for a in doc["pending"] if "stage" in a],
                )
            )

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else {**done(), "working": working}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(during, [("working", [("implement", True)])])
        self.assertEqual(pipe.gh.merged, [(6, pipe.gh.pulls[6]["head"]["sha"], "squash")])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_an_untrusted_edit_that_stops_a_go_is_stored_as_the_next_revision(self):
        during = []

        def at(days):
            return (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def working(pipe):
            # The agent works: the stored state has its stage pending, and the author edits.
            doc = item_state.read(pipe.gh, 5)[1]
            during.append((doc["state"], [a["stage"] for a in doc["pending"] if "stage" in a]))
            during.append(doc["revision"])
            pipe.gh.edits[5] = [("bob", at(1))]

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            agent = {"status": "untrusted", "error": "@bob edited it"}
            return {"agent": agent, "working": working}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5, user="bob")
        pipe.gh.human_comment(5, "/nexkit trust", "olivia", "OWNER")
        pipe.take_run(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "agent_untrusted")
        self.assertEqual(during[0], ("working", ["implement"]))
        state = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["attention"]["reason"], "untrusted")
        self.assertEqual(state["revision"], during[1] + 1)
        self.assertEqual(pipe.gh.pulls, {})

    def test_a_writers_vouch_after_an_untrusted_stop_is_taken_and_the_plan_runs_once(self):
        def at(days):
            return (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def working(pipe):
            pipe.gh.edits[5] = [("bob", at(1))]

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if not pipe.gh.edits.get(5):
                agent = {"status": "untrusted", "error": "@bob edited it"}
                return {"agent": agent, "working": working}
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5, user="bob")
        pipe.gh.human_comment(5, "/nexkit trust", "olivia", "OWNER")
        pipe.take_run(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "agent_untrusted")
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "failed")
        comment = pipe.gh.human_comment(5, "/nexkit trust", "olivia", "OWNER")
        comment["created_at"] = at(2)
        with mock.patch.object(host.program, "call", wraps=host.program.call) as answer:
            pipe.take_run(5)
            stored = item_state.read(pipe.gh, 5)[1]
            self.assertEqual(stored["state"], "planning")
            stages = [a["stage"] for a in stored["pending"] if a["kind"] == "runAgent"]
            self.assertEqual(stages, ["plan"])
            played = pipe.play()
        self.assertEqual(played[2:], [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        events = [call.args[1].get("event") or {} for call in answer.call_args_list]
        vouches = [e for e in events if e.get("kind") == "requested" and e.get("what") == "trust"]
        self.assertEqual(len(vouches), 1)

    def test_the_engine_gets_a_clean_plan_s_result_once_and_the_go_starts_from_the_stored_outbox(
        self,
    ):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        with mock.patch.object(host.program, "call", wraps=host.program.call) as answer:
            self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        [run] = [r["run"] for r in pipe.gh.run_comments(5) if r["run"]["command"] == "plan"]
        named = host._run_event_id(run["url"])
        events = [call.args[1].get("event") or {} for call in answer.call_args_list]
        results = [e for e in events if e.get("kind") == "actionFinished" and e["id"] == named]
        # The plan's report stores the engine's answer, so the sweep and the step run send the
        # result no more, and the go starts from the outbox with no `requested` event of its own.
        self.assertEqual(len(results), 1)
        starts = [e for e in events if e.get("kind") == "requested" and e.get("what") == "go"]
        self.assertEqual(starts, [])

    def test_a_plan_without_autopilot_reaches_the_engine_once_and_a_writers_go_starts_the_round(
        self,
    ):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(autopilot={"enabled": False}), script)
        pipe.issue(5)
        pipe.take_run(5)
        with mock.patch.object(host.program, "call", wraps=host.program.call) as answer:
            asked = pipe.gh.human_comment(5, "/nexkit plan", "olivia", at="2026-01-02T00:00:01Z")
            event = {"action": "created", "issue": {"number": 5}, "comment": asked}
            decision, _ = self.routed(pipe.gh, pipe.cfg, event)
            self.assertEqual(decision["action"], "plan")
            pipe.carry_out(decision)
            named = host._run_event_id()
            # The plan's report sent the result once, and the item moved on from `planning`.
            state = item_state.read(pipe.gh, 5)[1]
            self.assertEqual(state["state"], "awaitingApproval")
            self.assertIn(named, state["recentEvents"])
            # A writer's go, after the plan comment.
            later = (datetime.now(UTC) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            went = pipe.gh.human_comment(5, "/nexkit go", "olivia", at=later)
            event = {"action": "created", "issue": {"number": 5}, "comment": went}
            decision, _ = self.routed(pipe.gh, pipe.cfg, event)
            self.assertEqual(decision["action"], "implement", decision)
        events = [call.args[1].get("event") or {} for call in answer.call_args_list]
        results = [e for e in events if e.get("kind") == "actionFinished" and e["id"] == named]
        self.assertEqual(len(results), 1)
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "working")

    def test_an_untrusted_edit_that_stops_a_merge_is_stored_as_ready_for_a_person(self):
        def at(days):
            return (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def working(pipe):
            pipe.gh.edits[5] = [("bob", at(1))]

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else {**done(), "working": working}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5, user="bob")
        pipe.gh.human_comment(5, "/nexkit trust", "olivia", "OWNER")
        pipe.take_run(5)
        pipe.play()
        self.assertEqual(pipe.gh.merged, [])
        self.assertIn("merge_untrusted", [outcome for _, _, outcome in pipe.played])
        self.assertEqual(pipe.played[-1][2], "merge_untrusted")
        state = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(state["state"], "ready")
        self.assertEqual(state["attention"]["reason"], "untrusted")

    def test_an_app_that_may_not_read_alerts_opens_nothing_and_the_other_work_goes_on(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(autopilot={"dependabot": "high"}), script)
        pipe.gh.alerts = [alert()]
        pipe.issue(4)
        self.assertEqual(pipe.play(), [("plan", 4), ("go", 4)])
        self.assertEqual(sorted(pipe.gh.issues), [4, 5])  # the issue and its pull request

    def persons_pull_request(self, pipe):
        pull = pipe.gh.add_pull(9, 0, branch="upgrade/nexkit")
        pipe.head(9)
        inputs = {"command": "review", "number": "9", "note": "", "auto": "false"}
        pipe.gh.dispatch("nexkit.yml", "main", inputs)
        return pull

    def test_a_writers_review_of_a_persons_pull_request_changes_nothing_on_it(self):
        for checks, verdict in ((True, "approve"), (False, "request_changes")):
            outcome = done(checks, verdict)
            pipe = Pipeline(self, config(), lambda pipe, inputs, found=outcome: found)
            pull = self.persons_pull_request(pipe)
            head = pull["head"]["sha"]
            pipe.play()
            self.assertEqual(pipe.played, [("review", 9, "person_reviewed")])
            self.assertEqual(pipe.reviews, 1)
            self.assertEqual(pipe.gh.merged, [])
            self.assertEqual((pull["state"], pull["head"]["sha"]), ("open", head))
            states = {
                s["context"]: s["state"]
                for s in pipe.gh.statuses
                if s["sha"] == head and s["context"].startswith("nexkit/")
            }
            good = "success" if checks else "failure"
            self.assertEqual(states["nexkit/checks"], good)
            self.assertEqual(states["nexkit/review"], good)

    def test_a_second_review_after_a_push_checks_and_reviews_the_new_head(self):
        pipe = Pipeline(self, config(), lambda pipe, inputs: done())
        pull = self.persons_pull_request(pipe)
        pipe.play()
        first = pull["head"]["sha"]
        new = pipe.head(9)
        inputs = {"command": "review", "number": "9", "note": "", "auto": "false"}
        pipe.gh.dispatch("nexkit.yml", "main", inputs)
        pipe.play()
        self.assertEqual(pipe.played, [("review", 9, "person_reviewed")] * 2)
        self.assertEqual(pipe.reviews, 2)
        for sha in (first, new):
            states = {
                s["context"]: s["state"]
                for s in pipe.gh.statuses
                if s["sha"] == sha and s["context"].startswith("nexkit/")
            }
            self.assertEqual(
                (states["nexkit/checks"], states["nexkit/review"]), ("success", "success")
            )
        self.assertEqual(pipe.gh.comments_matching(9, "a person is needed"), [])
        state = item_state.read(pipe.gh, 9)[1]
        self.assertEqual((state["state"], state["change"]["version"]), ("ready", new))
        self.assertFalse([a for a in state["pending"] if a["kind"] == "runChecks"])

    def test_a_writers_review_comment_after_a_push_starts_the_checks_of_the_new_head(self):
        pipe = Pipeline(self, config(), lambda pipe, inputs: done())
        self.persons_pull_request(pipe)
        pipe.play()
        new = pipe.head(9)
        asked = pipe.gh.human_comment(9, "/nexkit review", at="2026-01-02T00:00:01Z")
        event = {"action": "created", "issue": {"number": 9, "pull_request": {}}, "comment": asked}
        decision, sent = self.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual((decision["action"], decision["head"]), ("review", new))
        self.assertEqual(
            [(one["kind"], one["id"]) for one in sent],
            [
                ("changeObserved", f"comment-{asked['id']}-moved"),
                ("requested", f"comment-{asked['id']}"),
            ],
        )
        state = item_state.read(pipe.gh, 9)[1]
        checks = [a["changeVersion"] for a in state["pending"] if a["kind"] == "runChecks"]
        self.assertEqual(
            (state["state"], state["change"]["version"], checks), ("checking", new, [new])
        )
        # A later run of the group finds the command answered and sends nothing more.
        again, resent = self.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual(again["action"], "none")
        self.assertEqual(resent, [])

    def test_a_review_after_a_writer_pushed_to_a_nexkit_pull_request_checks_the_new_head(self):
        accepted = "The change adds no exception to a check and loosens none"
        undecided = done()
        undecided["review"]["output"]["verdict"] = "request_changes"
        undecided["review"]["output"]["checklist"] = [
            {"number": 1, "answer": "not_met", "evidence": "scan.json:3", "item": accepted}
            | {"person": True}
        ]

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else undecided

        checklist = [{"text": accepted, "person": True}]
        pipe = Pipeline(self, config(review={"checklist": checklist}), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "ready")
        new = pipe.head(6)
        pipe.gh.dispatch(
            "nexkit.yml", "main", {"command": "review", "number": "6", "note": "", "auto": "false"}
        )
        played = pipe.play()
        self.assertEqual(played[-1], ("review", 6))
        self.assertEqual(pipe.gh.comments_matching(5, "refused to decide"), [])
        self.assertEqual(pipe.gh.comments_matching(6, "refused to decide"), [])
        state = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(state["change"]["version"], new)
        self.assertFalse([a for a in state["pending"] if a["kind"] == "runChecks"])
        self.assertEqual(review_state(pipe.gh, new), "failure")

    def test_a_writers_review_after_a_persons_push_to_a_failed_item_is_carried_out(self):
        runs = []

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            runs.append(inputs["command"])
            found = done()
            if len(runs) == 1:
                found["review"] = {"status": "error", "error": "Claude stopped.", "tokens": TOKENS}
            return found

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "failed")
        new = pipe.head(6)
        # The run of the first comment was replaced before it routed anything, so the run of
        # the second one takes it: the observation of the new head and the request are two
        # events, stored as one write.
        now = datetime.now(UTC)
        first = pipe.gh.human_comment(
            6, "/nexkit review", at=(now + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        second = pipe.gh.human_comment(
            6, "/nexkit review", at=(now + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        event = {"action": "created", "issue": {"number": 6, "pull_request": {}}, "comment": second}
        before = item_state.read(pipe.gh, 5)[1]["revision"]
        decision, sent = self.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual((decision["action"], decision["comment_id"]), ("review", first["id"]))
        self.assertEqual(
            [(one["kind"], one["id"]) for one in sent[:2]],
            [
                ("changeObserved", f"comment-{first['id']}-moved"),
                ("requested", f"comment-{first['id']}"),
            ],
        )
        state = item_state.read(pipe.gh, 5)[1]
        checks = [a["changeVersion"] for a in state["pending"] if a["kind"] == "runChecks"]
        self.assertEqual(
            (state["state"], state["change"]["version"], checks), ("checking", new, [new])
        )
        self.assertEqual(state["revision"], before + 1)
        pipe.carry_out(decision)
        self.assertEqual(pipe.played[-1][:2], ("review", 6))
        self.assertEqual(review_state(pipe.gh, new), "success")
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["change"]["version"], new)

    def test_a_second_review_comment_after_one_no_run_routed_starts_one_round_and_no_refusal(self):
        accepted = "The change adds no exception to a check and loosens none"
        undecided = done()
        undecided["review"]["output"]["verdict"] = "request_changes"
        undecided["review"]["output"]["checklist"] = [
            {"number": 1, "answer": "not_met", "evidence": "scan.json:3", "item": accepted}
            | {"person": True}
        ]

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else undecided

        checklist = [{"text": accepted, "person": True}]
        pipe = Pipeline(self, config(review={"checklist": checklist}), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "ready")
        pipe.head(6)
        rounds = len([one for one in pipe.played if one[:2] == ("review", 6)])
        # The run of the first comment ended before it routed anything. The second one is routed.
        now = datetime.now(UTC)
        first = pipe.gh.human_comment(
            6, "/nexkit review", at=(now + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        second = pipe.gh.human_comment(
            6, "/nexkit review", at=(now + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        event = {
            "action": "created",
            "issue": {"number": 6, "pull_request": {}},
            "comment": second,
        }
        decision, _ = self.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual((decision["action"], decision["comment_id"]), ("review", first["id"]))
        self.assertNotIn("also_reply", decision)
        self.assertNotIn("reply_to", decision)
        pipe.carry_out(decision)
        self.assertEqual([one[:2] for one in pipe.played[-1:]], [("review", 6)])
        self.assertEqual(len([one for one in pipe.played if one[:2] == ("review", 6)]) - rounds, 1)
        self.assertEqual(pipe.gh.comments_matching(6, "refused to decide"), [])
        self.assertEqual(pipe.gh.comments_matching(5, "refused to decide"), [])

    def test_a_persons_fix_after_the_base_moved_shows_the_suggestions_still_open(self):
        hints = ["Rename the helper.", "Add a docstring."]

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            found = done()
            if inputs["command"] == "fix":
                # The round that merges the base: its review stops with an error, so the
                # last review is still the one of the earlier head.
                found["review"] = {"status": "error", "error": "Claude stopped.", "tokens": TOKENS}
                return found
            output = found["review"]["output"]
            if pipe.reviews == 0:
                output["findings"] = [
                    {"severity": "suggestion", "file": "app.py", "line": 3, "body": text}
                    for text in hints
                ]
            else:
                # The next review finds nothing new and lists both as still open.
                output["previous_findings"] = [
                    {
                        "finding": text,
                        "severity": "suggestion",
                        "resolution": "unresolved",
                        "evidence": "app.py:3 is as before.",
                    }
                    for text in hints
                ]
            return found

        pipe = Pipeline(self, config(merge={"auto": False}, fix={"max_auto_rounds": 0}), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "ready")

        def command(text, at):
            asked = pipe.gh.human_comment(6, text, at=at)
            event = {
                "action": "created",
                "issue": {"number": 6, "pull_request": {}},
                "comment": asked,
            }
            return self.routed(pipe.gh, pipe.cfg, event)[0]

        pipe.head(6)
        decision = command("/nexkit review", "2026-01-02T00:00:01Z")
        self.assertEqual(decision["action"], "review")
        pipe.carry_out(decision)
        _, record = read_state(pipe.gh.comments(6))
        self.assertEqual([f["body"] for f in record["last_review"]["findings"]], hints)
        # A round merges the base into the branch: its head moves, and no review follows.
        decision = command("/nexkit fix Merge main", "2026-01-02T00:00:02Z")
        pipe.carry_out(decision)
        _, record = read_state(pipe.gh.comments(6))
        self.assertNotEqual(record["last_review"]["head"], pipe.gh.pulls[6]["head"]["sha"])
        text = "/nexkit fix Fix the two open review suggestions"
        decision = command(text, "2026-01-02T00:00:03Z")
        self.assertEqual((decision["action"], decision.get("reason")), ("fix", None))
        feedback = support.prompt_texts(pipe.gh, decision, "fix")["feedback"]
        self.assertIn("Open findings from the NexKit review of an earlier version", feedback)
        for text in hints:
            self.assertIn(f"- suggestion, `general`: {text}", feedback)

    def test_a_writers_fix_note_that_changes_a_criterion_revises_the_plan_the_review_reads(self):
        revised = "A name has at most 200 characters."

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(acceptance_criteria=["A name has at most 100 characters."])
            found = done()
            if inputs["command"] == "fix":
                found["agent"]["output"] = {
                    "status": "done",
                    "summary": "Allowed 200.",
                    "checks_run": [],
                    "changes": [],
                    "testing": "",
                    "acceptance_criteria": [revised],
                }
            return found

        pipe = Pipeline(self, config(merge={"auto": False}), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "ready")
        asked = pipe.gh.human_comment(
            6, "/nexkit fix Allow names up to 200 characters", at="2026-01-02T00:00:01Z"
        )
        event = {
            "action": "created",
            "issue": {"number": 6, "pull_request": {}},
            "comment": asked,
        }
        pipe.head(6)
        decision = self.routed(pipe.gh, pipe.cfg, event)[0]
        self.assertEqual((decision["action"], decision.get("reason")), ("fix", None))
        pipe.carry_out(decision)
        plan_comment = latest_plan(pipe.gh.comments(5))
        self.assertIn(f"- [ ] {revised}", plan_comment["body"])
        self.assertNotIn("at most 100 characters", plan_comment["body"])
        self.assertIn(
            f"`@alice`'s [request]({asked['html_url']}): 1 changed.", plan_comment["body"]
        )
        review = {**decision, "action": "review"}
        self.assertIn(revised, support.prompt_texts(pipe.gh, review, "review")["plan"])

    def carried_change(self, change):
        """A writer's change while pull request 6 of issue 5 is open, made by `change(pipe)`: the
        plan lists one criterion, the fix round that carries the change returns `revised`. Returns
        (pipe, the fix runs' inputs, the played commands, the calls of `_end_wait`, the stored
        `rounds.counted` before and after the change)."""
        revised = "A name has at most 200 characters."
        fixes = []

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(acceptance_criteria=["A name has at most 100 characters."])
            found = done()
            if inputs["command"] == "fix":
                fixes.append(inputs)
                found["agent"]["output"] = {
                    "status": "done",
                    "summary": "Allowed 200.",
                    "checks_run": [],
                    "changes": [],
                    "testing": "",
                    "acceptance_criteria": [revised],
                }
            return found

        pipe = Pipeline(self, config(merge={"auto": False}), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "ready")
        before = item_state.read(pipe.gh, 5)[1]["rounds"]["counted"]
        change(pipe)
        with mock.patch.object(autopilot, "_end_wait", wraps=autopilot._end_wait) as ended:
            played = pipe.play()
        after = item_state.read(pipe.gh, 5)[1]["rounds"]["counted"]
        return pipe, fixes, played, ended.call_args_list, (before, after)

    def test_a_writers_edit_of_the_issue_while_its_pull_request_is_open_revises_the_plan(self):
        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def edit(pipe):
            pipe.gh.edit_issue(5, "Please add it.\nA name has at most 200 characters.", at=now())

        revised = "A name has at most 200 characters."
        pipe, fixes, played, ended, (before, after) = self.carried_change(edit)
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6)])
        [fix] = fixes
        self.assertEqual(fix["auto"], "autopilot,requirements")
        self.assertIn("+A name has at most 200 characters.", fix["note"])
        self.assertIn("`@alice`", fix["note"])
        plan_comment = latest_plan(pipe.gh.comments(5))
        self.assertIn(f"- [ ] {revised}", plan_comment["body"])
        self.assertNotIn("at most 100 characters", plan_comment["body"])
        issue_link = "https://github.com/acme/app/issues/5"
        self.assertIn(f"`@alice`'s [change]({issue_link}): 1 changed.", plan_comment["body"])
        review = {"action": "review", "issue": 5, "pr": 6, "note": ""}
        self.assertIn(revised, support.prompt_texts(pipe.gh, review, "review")["plan"])
        # A person's round: no automatic round is used up or counted.
        self.assertEqual(before, after)
        self.assertEqual(ended, [])
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "ready")
        self.assertNotIn("requirementsChanged", item_state.read(pipe.gh, 5)[1])

    def test_a_writers_edit_of_the_plan_while_its_pull_request_is_open_posts_a_new_plan(self):
        revised = "A name has at most 200 characters."

        def edit(pipe):
            self.rewrite_plan(
                pipe,
                lambda text: text.replace("at most 100", "at most 200"),
                criterion="A name has at most 100 characters.",
            )

        pipe, fixes, played, ended, (before, after) = self.carried_change(edit)
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6)])
        [fix] = fixes
        self.assertEqual(fix["auto"], "autopilot,requirements")
        self.assertIn("+- [ ] A name has at most 200 characters.", fix["note"])
        self.assertIn("`@olivia` Edited NexKit's plan comment", fix["note"])
        plans = pipe.gh.comments_matching(5, "nexkit:plan")
        self.assertEqual(len(plans), 2)
        # The new comment is the App's own text, with the round's criteria and the writer named.
        plan_comment = latest_plan(pipe.gh.comments(5))
        self.assertEqual(plan_comment["id"], plans[-1]["id"])
        self.assertTrue(state.bot_record(plan_comment))
        self.assertIn(f"- [ ] {revised}", plan_comment["body"])
        self.assertNotIn("at most 100 characters", plan_comment["body"])
        link = plans[0]["html_url"]
        self.assertIn(f"`@olivia`'s [change]({link}): 1 changed.", plan_comment["body"])
        review = {"action": "review", "issue": 5, "pr": 6, "note": ""}
        self.assertIn(revised, support.prompt_texts(pipe.gh, review, "review")["plan"])
        [started] = pipe.gh.comments_matching(5, "NexKit autopilot started `/nexkit fix`")
        self.assertIn("`@olivia` edited the plan while pull request #6 is open", started["body"])
        self.assertEqual(pipe.gh.comments_matching(5, "a person is needed"), [])
        self.assertEqual((before, after, ended), (before, before, []))
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "ready")

    def test_a_writers_comment_on_the_pull_request_carries_its_text_into_a_fix_round(self):
        text = "Allow names up to 200 characters, not 100."
        comments = []

        def comment(pipe):
            at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            comments.append(pipe.gh.human_comment(6, text, login="olivia", at=at))

        revised = "A name has at most 200 characters."
        pipe, fixes, played, ended, (before, after) = self.carried_change(comment)
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6)])
        [fix] = fixes
        self.assertEqual(fix["auto"], "autopilot,requirements")
        self.assertIn(f"`@olivia` commented {comments[0]['html_url']}", fix["note"])
        self.assertIn(text, fix["note"])
        plan_comment = latest_plan(pipe.gh.comments(5))
        self.assertIn(f"- [ ] {revised}", plan_comment["body"])
        self.assertIn(f"`@olivia`'s [change]({comments[0]['html_url']})", plan_comment["body"])
        self.assertEqual((before, after, ended), (before, before, []))
        # NexKit marked the comment as taken.
        self.assertIn((comments[0]["id"], "eyes"), pipe.gh.reactions)
        # The run comment says who changed what, links it and says that the criteria are revised.
        # Autopilot's record says who changed what, links it and says that the criteria are revised.
        [started] = pipe.gh.comments_matching(5, "NexKit autopilot started `/nexkit fix`")
        self.assertIn("`@olivia` commented while pull request #6 is open", started["body"])
        self.assertIn("revises the plan's criteria", started["body"])

    def test_a_writers_edit_while_the_go_round_reviews_stops_its_merge_until_a_fix_round_carries_it(
        self,
    ):
        revised = "A name has at most 200 characters."
        fixes = []

        def edit(pipe, pull):
            at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            pipe.gh.edit_issue(5, "Please add it.\nA name has at most 200 characters.", at=at)

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(acceptance_criteria=["A name has at most 100 characters."])
            if inputs["command"] == "go":
                return {**done(), "meanwhile": edit}
            fixes.append(inputs)
            found = done()
            found["agent"]["output"] = {
                "status": "done",
                "summary": "Allowed 200.",
                "checks_run": [],
                "changes": [],
                "testing": "",
                "acceptance_criteria": [revised],
            }
            return found

        pipe = Pipeline(self, config(merge={"auto": True}), script)
        pipe.issue(5)
        played = pipe.play()
        # The go round did not merge: the fix round carried the change on, and then 6 merged once.
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6)])
        [fix] = fixes
        self.assertEqual(fix["auto"], "autopilot,requirements")
        self.assertEqual(len(pipe.gh.merged), 1)
        self.assertEqual(pipe.gh.merged[0][0], 6)
        self.assertIn(f"- [ ] {revised}", latest_plan(pipe.gh.comments(5))["body"])
        # The report took the edit before the go round's end, so the round ended as `carry_on`
        # and said that the fix round carries the change on, not that a merge was refused.
        [go_round] = pipe.gh.comments_matching(6, "A change of requirements that this round did")
        self.assertIn("starts a fix round next", go_round["body"])
        self.assertEqual(pipe.gh.comments_matching(6, "NexKit did not merge it"), [])
        self.assertNotIn("requirementsChanged", item_state.read(pipe.gh, 5)[1])

    def test_a_carry_round_whose_agent_finds_the_branch_already_does_the_change_carries_it(self):
        revised = "A name has at most 200 characters."
        found_by_agent = "The branch already does it: round 2 added the test."
        fixes = []

        def edit(pipe, pull):
            at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            pipe.gh.edit_issue(5, "Please add it.\nA name has at most 200 characters.", at=at)

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(acceptance_criteria=["A name has at most 100 characters."])
            if inputs["command"] == "go":
                return {**done(), "meanwhile": edit}
            fixes.append(inputs)
            found = done()
            found["agent"]["already_done"] = True
            found["agent"]["output"] = {
                "status": "done",
                "summary": found_by_agent,
                "checks_run": [],
                "acceptance_criteria": [revised],
                "already_done": True,
            }
            return found

        pipe = Pipeline(self, config(merge={"auto": True}), script)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual(len(fixes), 1)
        self.assertEqual([m[0] for m in pipe.gh.merged], [6])
        self.assertIn(f"- [ ] {revised}", latest_plan(pipe.gh.comments(5))["body"])
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertNotIn("requirementsChanged", stored)
        self.assertEqual(stored["rounds"]["counted"], 0)
        self.assertNotIn("recheck", stored["rounds"])
        self.assertIsNone(stored.get("attention"))
        self.assertNotEqual(stored["state"], "failed")
        rounds = [c for c in pipe.gh.comments(6) if "### NexKit round" in c["body"]]
        self.assertIn(found_by_agent, rounds[-1]["body"])
        self.assertIn("the branch already does what the change asks", rounds[-1]["body"])
        self.assertNotIn("finished without changing any files", rounds[-1]["body"])

    def question_during_go(self, asks_change, fix_agent_asks_no_change=False, conflict=False):
        """A writer's question on pull request 6 while the go round of issue 5 reviews it, with
        `merge.auto` on. The check of the fix round that carries it is faked at its result: the
        agent job builds its result with `change_check.outcome`, as `cli._agent` does. Returns
        (pipe, the fix runs' inputs, the played commands, the comment, the stored `rounds.counted`
        before the question). With `fix_agent_asks_no_change`, the fix agent runs, changes no files
        and answers the question, as the agent job's `agent.asked_no_change` ends such a round.
        With `conflict`, another pull request merges into `main` while the fix round runs, so
        GitHub refuses the merge of the round that changed nothing for a conflict, and a conflict
        round merges `main`."""
        revised = "A name has at most 200 characters."
        fixes, asked = [], []

        def move_base(pipe, pull):
            pipe.gh.branches["main"] = "e" * 40
            pipe.gh.pulls[pull]["mergeable"] = False
            pipe.gh.merge_error = [GitHubError(405, "Pull Request has merge conflicts")]

        def question(pipe, pull):
            at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            asked.append(pipe.gh.human_comment(6, "Why 100?", login="olivia", at=at))

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(acceptance_criteria=["A name has at most 100 characters."])
            if inputs["command"] == "go":
                return {**done(), "meanwhile": question}
            if inputs["auto"] == "conflicts":
                pipe.gh.pulls[int(inputs["number"])]["mergeable"] = True
                return done()
            fixes.append(inputs)
            checked = {
                "status": "done",
                "output": {"asks_change": asks_change, "reason": "It asks about the limit."},
                "attempts": [],
            }
            found = change_check.outcome(checked)
            if found:
                return {"agent": found, **({"meanwhile": move_base} if conflict else {})}
            found = done()
            if fix_agent_asks_no_change:
                found["agent"] = agent.asked_no_change(
                    {
                        "stage": "fix",
                        "status": "done",
                        "tokens": TOKENS,
                        "output": {
                            "status": "done",
                            "summary": "Changed no code. The note is a question.",
                            "checks_run": [],
                            "no_change_asked": True,
                        },
                    }
                )
                return found
            found["agent"]["output"] = {
                "status": "done",
                "summary": "Allowed 200.",
                "checks_run": [],
                "changes": [],
                "testing": "",
                "acceptance_criteria": [revised],
            }
            return found

        pipe = Pipeline(self, config(merge={"auto": True}), script)
        pipe.issue(5)
        played = pipe.play()
        return pipe, fixes, played, asked[0]

    def test_a_writers_question_on_the_pull_request_runs_no_fix_agent_and_lets_it_merge(self):
        pipe, fixes, played, asked = self.question_during_go(asks_change=False)
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6)])
        [fix] = fixes
        self.assertEqual(fix["auto"], "autopilot,requirements")
        # No fix agent output was published: the criteria stand, and no automatic round counts.
        plan_comment = latest_plan(pipe.gh.comments(5))
        self.assertIn("- [ ] A name has at most 100 characters.", plan_comment["body"])
        self.assertNotIn("200", plan_comment["body"])
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(stored["rounds"]["counted"], 0)
        self.assertNotIn("requirementsChanged", stored)
        self.assertEqual([m[0] for m in pipe.gh.merged], [6])
        self.assertEqual(pipe.played[-1][2], "merged")
        rounds = [c for c in pipe.gh.comments(6) if "### NexKit round" in c["body"]]
        self.assertIn("The comment asked for no change:", rounds[-1]["body"])
        self.assertIn("It asks about the limit.", rounds[-1]["body"])
        self.assertIn("No fix agent ran", rounds[-1]["body"])
        self.assertIn((asked["id"], "eyes"), pipe.gh.reactions)

    def test_a_carry_round_that_asks_for_no_change_starts_the_conflict_round_at_a_refused_merge(
        self,
    ):
        pipe, fixes, played, _ = self.question_during_go(asks_change=False, conflict=True)
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6), ("fix", 6)])
        self.assertEqual([outcome for *_, outcome in pipe.played[2:]], ["conflict_fix", "merged"])
        conflicts = [d for d in pipe.gh.dispatches if d["inputs"]["auto"] == "conflicts"]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(len(fixes), 1)
        self.assertEqual([m[0] for m in pipe.gh.merged], [6])
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))
        self.assertIsNone(item_state.read(pipe.gh, 5)[1].get("attention"))
        rounds = [r for _, r in run_comments(pipe.gh.comments(6)) if "round" in r]
        [carry] = [r for r in rounds if r["outcome"] == "conflict_fix"]
        self.assertEqual(carry["conflicts_started"], "e" * 40)
        self.assertEqual(carry["next"]["auto"], "conflicts")
        body = "".join(c["body"] for c in pipe.gh.comments(6))
        self.assertNotIn("started no round to resolve it", body)

    def test_a_conflict_round_that_is_used_up_posts_no_reply_for_nexkits_own_dispatch(self):
        pipe = Pipeline(self, config(), lambda pipe, inputs: done())
        pipe.issue(5)
        pipe.gh.add_pull(6, 5)
        pipe.gh.pulls[6]["mergeable"] = False
        limit = pipe.cfg["conflicts"]["max_rounds"]
        round_stored(
            pipe.gh,
            pipe.cfg,
            5,
            6,
            state="ready",
            pending=[],
            attention={"reason": "accept", "text": "A person decides.", "ref": None},
            rounds={"conflicts": limit},
        )
        before = [c["body"] for c in pipe.gh.comments(6)]
        inputs = {"command": "fix", "number": "6", "note": "Merge", "auto": "conflicts"}
        pipe.gh.dispatch("nexkit.yml", "main", inputs)
        pipe.drain()
        [(command, number, reason)] = pipe.played
        self.assertEqual((command, number), ("fix", 6))
        self.assertIn(f"its {limit} automatic conflict rounds are used up", reason)
        # No App comment on the pull request or its issue: no reply, and no mention.
        self.assertEqual([c["body"] for c in pipe.gh.comments(6)], before)
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        self.assertFalse(pipe.gh.comments_matching(6, "a person is needed"))
        self.assertFalse(pipe.gh.comments_matching(6, "merge"))

    def test_a_fix_agent_that_finds_no_change_asked_lets_the_pull_request_merge(self):
        pipe, fixes, played, _ = self.question_during_go(
            asks_change=True, fix_agent_asks_no_change=True
        )
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual(len(fixes), 1)
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(stored["rounds"]["counted"], 0)
        self.assertNotIn("requirementsChanged", stored)
        self.assertIsNone(stored["attention"])
        self.assertNotEqual(stored["state"], "failed")
        self.assertEqual([m[0] for m in pipe.gh.merged], [6])
        rounds = [c for c in pipe.gh.comments(6) if "### NexKit round" in c["body"]]
        body = rounds[-1]["body"]
        self.assertIn("The fix agent found that the comment asks for no change:", body)
        self.assertIn("Changed no code. The note is a question.", body)
        self.assertIn("changed no files", body)
        self.assertNotIn("finished without changing any files", body)

    def test_a_writers_comment_that_asks_for_a_change_still_runs_its_fix_round(self):
        pipe, fixes, played, _ = self.question_during_go(asks_change=True)
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual(len(fixes), 1)
        plan_comment = latest_plan(pipe.gh.comments(5))
        self.assertIn("- [ ] A name has at most 200 characters.", plan_comment["body"])
        self.assertNotIn("at most 100 characters", plan_comment["body"])
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(stored["rounds"]["counted"], 0)
        self.assertNotIn("requirementsChanged", stored)
        self.assertEqual([m[0] for m in pipe.gh.merged], [6])
        rounds = [c for c in pipe.gh.comments(6) if "### NexKit round" in c["body"]]
        self.assertNotIn("asked for no change", "".join(c["body"] for c in rounds))

    def test_a_comment_of_a_reader_and_an_edit_of_the_app_start_no_fix_round(self):
        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def reader(pipe):
            pipe.gh.human_comment(6, "Allow 200 characters.", login="bob", at=now())

        def app(pipe):
            pipe.gh.edit_issue(5, "Please add it.\nAllow 200.", login=BOT_LOGIN, at=now())

        for change in (reader, app):
            pipe, fixes, played, ended, _ = self.carried_change(change)
            self.assertEqual((played, fixes, ended), ([("plan", 5), ("go", 5)], [], []))
            self.assertNotIn("requirementsChanged", item_state.read(pipe.gh, 5)[1])
            self.assertEqual(pipe.gh.reactions, [])

    def test_comments_that_come_while_a_carrying_round_runs_get_eyes_and_one_round_after_it(self):
        late, fixes = [], []

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def comment(pipe, pull):
            # The first comment starts a round of its own. The second comes while that round
            # waits or runs, adds nothing to the state, and is carried on by one round after it.
            for text in ("And 300 for admins.", "And 400 for owners."):
                late.append(pipe.gh.human_comment(6, text, login="olivia", at=now()))

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(acceptance_criteria=["A name has at most 100 characters."])
            found = done()
            if inputs["command"] == "fix":
                fixes.append(inputs)
                if not late:
                    found["meanwhile"] = comment
            return found

        pipe = Pipeline(self, config(merge={"auto": False}), script)
        pipe.issue(5)
        pipe.play()
        pipe.gh.human_comment(6, "Allow 200 characters.", login="olivia", at=now())
        played = pipe.play()
        # The second round carries both late comments, which came after the first round began.
        # A third round for them would show the same note again.
        self.assertEqual(played[2:], [("fix", 6)] * 2)
        for comment in late:
            self.assertEqual(pipe.gh.reactions.count((comment["id"], "eyes")), 1)
        # Each round is a person's, started as the change it carries: no automatic round counts.
        self.assertEqual([f["auto"] for f in fixes], ["autopilot,requirements"] * 2)
        self.assertIn("And 300 for admins.", fixes[-1]["note"])
        self.assertIn("And 400 for owners.", fixes[-1]["note"])
        self.assertNotIn("requirementsChanged", item_state.read(pipe.gh, 5)[1])
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["rounds"]["counted"], 0)
        # The first round's comment on the pull request says who changed what while it ran, links
        # it, and says that one fix round carries the change on and revises the plan's criteria.
        rounds = [c for c in pipe.gh.comments(6) if "### NexKit round" in c["body"]]
        first = rounds[1]
        self.assertIn("round 2: fix", first["body"])
        line = (
            f"**Change:** `@olivia` commented while this round ran "
            f"([what changed]({late[-1]['html_url']})). The change waits for the round to end, "
            "then one fix round carries it on and revises the plan's criteria."
        )
        self.assertIn(line, first["body"])
        bodies = [c["body"] for c in pipe.gh.comments(6)]
        self.assertTrue(all("Starting automatic fix round" not in body for body in bodies))
        self.assertTrue(all("Automatic fix rounds used" not in body for body in bodies))

    def change_during_go_and_question_during_fix(self):
        """A writer's comment on issue 5 while the go round runs, whose review asks for changes,
        and a writer's question on pull request 6 while the automatic fix round runs, with
        `merge.auto` on. Returns (pipe, the played commands, the fix runs' inputs)."""
        fixes = []
        # The comments carry the real time to the second, and the last round's note counts the
        # comments from the second of the change it carries. A turn of the second between the two
        # comments would drop the first from that note, so the play starts early in a second,
        # which leaves it well over half a second to end in.
        late = datetime.now(UTC).microsecond
        if late > 400_000:
            time.sleep((1_000_000 - late) / 1_000_000 + 0.01)

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def requirement(pipe, pull):
            pipe.gh.human_comment(5, "And 300 for admins.", login="olivia", at=now())

        def question(pipe, pull):
            pipe.gh.human_comment(6, "Why 300?", login="olivia", at=now())

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(acceptance_criteria=["A name has at most 100 characters."])
            if inputs["command"] == "go":
                return {**done(verdict="request_changes"), "meanwhile": requirement}
            fixes.append(inputs)
            found = done()
            if len(fixes) == 1:
                found["meanwhile"] = question
            return found

        pipe = Pipeline(self, config(merge={"auto": True}), script)
        pipe.issue(5)
        return pipe, pipe.play(), fixes

    def test_a_change_that_came_during_the_go_round_is_carried_by_the_round_that_follows_it(
        self,
    ):
        """The go round's end counts the change that came while it ran, so the fix round that
        follows it carries that change. A question that comes while that round runs is counted at
        its end, and one more round, which shows both comments, carries it. No round follows
        that one."""
        pipe, played, fixes = self.change_during_go_and_question_during_fix()
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6), ("fix", 6)])
        first, last = fixes
        self.assertEqual(first["auto"], "autopilot,requirements")
        self.assertIn("And 300 for admins.", first["note"])
        self.assertNotIn("Why 300?", first["note"])
        self.assertEqual(last["auto"], "autopilot,requirements")
        self.assertIn("And 300 for admins.", last["note"])
        self.assertIn("Why 300?", last["note"])
        self.assertNotIn("requirementsChanged", item_state.read(pipe.gh, 5)[1])
        self.assertEqual([m[0] for m in pipe.gh.merged], [6])
        # Each round's comment says what its end carries on: the go round says the change that
        # came during it starts a fix round, and the first fix round says so of the question.
        # No change came while the last round ran.
        rounds = [c["body"] for c in pipe.gh.comments(6) if "### NexKit round" in c["body"]]
        said = ["requirements changed while this round ran" in body for body in rounds]
        self.assertEqual(said, [False, True, False])
        self.assertIn("A change of requirements that this round did not carry", rounds[0])
        self.assertIn("round 2: fix", rounds[1])

    def test_a_comment_during_a_persons_fix_round_is_carried_by_one_round_after_it(self):
        """A person's `/nexkit fix` round carries a change that waited under a hold. Its run
        begins, which the host reports as it does for a dispatch, so a writer's comment made
        while it runs is not in its note: one round after it carries that comment."""
        fixes = []

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def question(pipe, pull):
            # The run of the item's group takes it while the round runs.
            pipe.gh.human_comment(6, "Why 300?", login="olivia", at=now())
            pipe.take_run(5)

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(acceptance_criteria=["A name has at most 100 characters."])
            if inputs["command"] == "go":
                return done()
            fixes.append(inputs)
            found = done()
            if len(fixes) == 1:
                found["meanwhile"] = question
            return found

        settings = {"labels": {"on-hold": {"hold": True}}}
        pipe = Pipeline(self, config(merge={"auto": False}, autopilot=settings), script)
        pipe.issue(5)
        pipe.play()
        pipe.gh.issues[5]["labels"] = [{"name": "on-hold"}]
        early = (datetime.now(UTC) - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        pipe.gh.label_event(5, "on-hold", at=early)
        pipe.gh.human_comment(6, "And 300 for admins.", login="olivia", at=now())
        pipe.take_run(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertIn("requirementsChanged", item_state.read(pipe.gh, 5)[1])
        asked = pipe.gh.human_comment(6, "/nexkit fix Allow 300.", at=now())
        event = {"action": "created", "issue": {"number": 6, "pull_request": {}}, "comment": asked}
        pipe.head(6)
        decision = self.routed(pipe.gh, pipe.cfg, event)[0]
        self.assertEqual((decision["action"], decision.get("reason")), ("fix", None))
        [fix] = [a for a in item_state.read(pipe.gh, 5)[1]["pending"] if a.get("stage") == "fix"]
        self.assertTrue(fix["started"])
        pipe.carry_out(decision)
        # The person's round did not carry the question, which came after it began.
        record = item_state.read(pipe.gh, 5)[1].get("requirementsChanged")
        self.assertIsNotNone(record)
        pipe.gh.issues[5]["labels"] = []
        pipe.gh.label_event(5, "on-hold", "unlabeled", at=now())
        pipe.take_run(5)
        played = pipe.play()
        # The person's round, then exactly one round that carries the question.
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6), ("fix", 6)])
        self.assertEqual(len(fixes), 2)
        self.assertEqual(fixes[-1]["auto"], "autopilot,requirements")
        self.assertIn("Why 300?", fixes[-1]["note"])
        self.assertNotIn("requirementsChanged", item_state.read(pipe.gh, 5)[1])

    def a_change_during_a_fix_round(self, review, auto_merge):
        """A pipeline whose go round asks for changes, so that an automatic fix round follows,
        and a writer's plain comment that comes while that fix round runs. `review` is what the
        fix round's review gives (`done()` for a pass). What the script saw when the round that
        carries the change on started is kept in `seen`. Returns (pipe, seen, fixes)."""
        seen, fixes = {}, []

        def comment(pipe, pull):
            at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            pipe.gh.human_comment(6, "Allow 300 for admins.", login="olivia", at=at)

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return review("request_changes")
            fixes.append(inputs)
            found = review("approve")
            if len(fixes) == 1:
                found["meanwhile"] = comment
            else:
                seen["merged"] = list(pipe.gh.merged)
                seen["needed"] = [
                    c["body"]
                    for number in (5, 6)
                    for c in pipe.gh.comments(number)
                    if autopilot.NEEDED in c["body"]
                ]
            return found

        accepted = "The change adds no exception to a check and loosens none"
        checklist = [{"text": accepted, "person": True}]
        cfg = config(review={"checklist": checklist}, merge={"auto": auto_merge})
        pipe = Pipeline(self, cfg, script)
        pipe.issue(5)
        pipe.play()
        return pipe, seen, fixes

    def test_a_comment_during_a_fix_round_with_a_persons_item_unmet_starts_a_carrying_round(
        self,
    ):
        """The round's end counts the writer's comment, so the engine starts the fix round that
        carries it on, and NexKit asks nobody to decide the checklist item or to approve before."""
        accepted = "The change adds no exception to a check and loosens none"

        def review(verdict):
            found = done(verdict=verdict)
            found["review"]["output"]["checklist"] = [
                {"number": 1, "answer": "not_met", "evidence": "scan.json:3", "item": accepted}
                | {"person": True}
            ]
            return found

        pipe, seen, fixes = self.a_change_during_a_fix_round(review, True)
        self.assertEqual(
            [(run[0], run[2]) for run in pipe.played],
            [("plan", "planned"), ("go", "auto_fix"), ("fix", "carry_on"), ("fix", "ready")],
        )
        self.assertEqual([f["auto"] for f in fixes], ["true", "autopilot,requirements"])
        self.assertIn("Allow 300 for admins.", fixes[-1]["note"])
        # When the carrying round started, nobody had been asked, and nothing had merged.
        self.assertEqual(seen, {"merged": [], "needed": []})
        self.assertEqual(pipe.gh.merged, [])
        self.assertNotIn("requirementsChanged", item_state.read(pipe.gh, 5)[1])
        # The checklist item is a person's decision once the change is carried on.
        self.assertEqual(len(pipe.gh.comments_matching(6, "a person is needed")), 1)

    def test_a_comment_during_a_passing_fix_round_merges_nothing_before_the_carrying_round(self):
        pipe, seen, fixes = self.a_change_during_a_fix_round(
            lambda verdict: done(verdict=verdict), True
        )
        self.assertEqual(
            [(run[0], run[2]) for run in pipe.played],
            [("plan", "planned"), ("go", "auto_fix"), ("fix", "carry_on"), ("fix", "merged")],
        )
        self.assertEqual([f["auto"] for f in fixes], ["true", "autopilot,requirements"])
        self.assertEqual(seen, {"merged": [], "needed": []})
        self.assertEqual([m[0] for m in pipe.gh.merged], [6])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_command_that_comes_during_a_round_is_left_for_its_own_run(self):
        """The round's end takes the plain comment and stops at the command after it. The command's
        own run then starts its fix round once, and the command gets one 👀."""
        fixes, posted = [], {}

        def now(seconds=0):
            return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def meanwhile(pipe, pull):
            posted["plain"] = pipe.gh.human_comment(6, "Allow 300.", login="olivia", at=now())
            posted["command"] = pipe.gh.human_comment(
                6, "/nexkit fix Allow 300 for admins.", login="olivia", at=now(1)
            )

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            found = done()
            if inputs["command"] == "fix":
                fixes.append(inputs)
                if len(fixes) == 1:
                    found["meanwhile"] = meanwhile
            return found

        settings = {"labels": {"on-hold": {"hold": True}}}
        pipe = Pipeline(self, config(merge={"auto": False}, autopilot=settings), script)
        pipe.issue(5)
        pipe.play()
        # A hold keeps the engine from carrying a change on, so the round's end waits for a person.
        pipe.gh.issues[5]["labels"] = [{"name": "on-hold"}]
        early = (datetime.now(UTC) - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        pipe.gh.label_event(5, "on-hold", at=early)
        pipe.take_run(5)
        first = pipe.gh.human_comment(6, "/nexkit fix Tighten it.", at=now())
        event = {"action": "created", "issue": {"number": 6, "pull_request": {}}, "comment": first}
        pipe.head(6)
        pipe.carry_out(self.routed(pipe.gh, pipe.cfg, event)[0])
        comment, doc = item_state.read(pipe.gh, 5)
        self.assertEqual(pipe.played[-1][2], "ready")
        # The plain comment was taken before the round's end. The command was not.
        self.assertIn("requirementsChanged", doc)
        self.assertEqual(doc["attention"]["cause"], "requirementsUncarried")
        self.assertEqual(item_state.since(comment)[1], f"comment-{posted['plain']['id']}")
        self.assertIn((posted["plain"]["id"], "eyes"), pipe.gh.reactions)
        self.assertNotIn((posted["command"]["id"], "eyes"), pipe.gh.reactions)
        self.assertEqual(len(fixes), 1)
        # The command's own run takes it and starts one fix round.
        event = {
            "action": "created",
            "issue": {"number": 6, "pull_request": {}},
            "comment": posted["command"],
        }
        decision = self.routed(pipe.gh, pipe.cfg, event)[0]
        self.assertEqual((decision["action"], decision.get("reason")), ("fix", None))
        pipe.carry_out(decision)
        self.assertEqual(len(fixes), 2)
        self.assertIn("Allow 300 for admins.", decision["note"])
        self.assertEqual(pipe.gh.reactions.count((posted["command"]["id"], "eyes")), 1)

    def test_an_approval_while_a_change_of_requirements_waits_gets_one_reply_and_merges_nothing(
        self,
    ):
        """A writer's comment while the review round runs is a change of requirements that
        no round carries, since approval is a person's. The round passes and the engine's `accept`
        names the cause, so the round's comment gives the fix step. A writer's approval then gets
        one reply that says why it starts nothing, and nothing merges."""

        def now():
            return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        def change(pipe, pull):
            # Autopilot started the round, and no longer takes the item when it ends: approval
            # is a person's, so no round carries the change on.
            pipe.cfg["autopilot"]["enabled"] = False
            pipe.gh.human_comment(6, "Allow 300 for admins.", login="olivia", at=now())
            pipe.take_run(5)

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(acceptance_criteria=["A name has at most 100 characters."])
            return {**done(), "meanwhile": change}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        # The comment comes after the report took the round's changes, so that the merge's own
        # take is the first to answer it, with autopilot off by then. A change that the round's
        # end takes is decided with the policies that the round started with, as the scenarios of
        # `a_change_during_a_fix_round` show.
        with mock.patch("nexkit.report._take_changes"):
            pipe.play()
        doc = item_state.read(pipe.gh, 5)[1]
        self.assertEqual((doc["state"], doc["attention"]["reason"]), ("ready", "accept"))
        self.assertEqual(doc["attention"]["cause"], "requirementsUncarried")
        [notice] = [a for a in doc["pending"] if a["kind"] == "needPerson"]
        self.assertEqual(notice["cause"], "requirementsUncarried")
        [round_comment] = pipe.gh.comments_matching(6, "the requirements changed since")
        self.assertIn("`/nexkit fix <the change>`", round_comment["body"])
        self.assertNotIn("approve the pull request", round_comment["body"])
        before = len(pipe.gh.comments(6))
        dispatched = len(pipe.gh.dispatches)
        [line] = pipe.approve()
        self.assertEqual(
            line,
            "#6: @olivia's approval starts nothing while the change waits for a fix; replied.",
        )
        replies = pipe.gh.comments(6)[before:]
        self.assertEqual(len(replies), 1)
        self.assertIn("`/nexkit fix <the change>`", replies[0]["body"])
        self.assertEqual((pipe.gh.merged, len(pipe.gh.dispatches)), ([], dispatched))

    def test_a_round_no_change_came_after_does_not_say_the_requirements_changed_meanwhile(self):
        with mock.patch("nexkit.report._changed_during_round", return_value=False):
            pipe, played, _ = self.change_during_go_and_question_during_fix()
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6), ("fix", 6)])
        rounds = [c["body"] for c in pipe.gh.comments(6) if "### NexKit round" in c["body"]]
        self.assertNotIn("requirements changed while this round ran", "".join(rounds))
        self.assertIn(
            "A change of requirements that this round did not carry starts a fix round next.",
            rounds[1],
        )

    def test_a_base_branch_move_starts_no_round_on_a_persons_pull_request(self):
        pipe = Pipeline(self, config(), lambda pipe, inputs: done())
        pull = self.persons_pull_request(pipe)
        pipe.play()
        pull["mergeable"] = False
        pipe.play()
        self.assertEqual(pipe.played, [("review", 9, "person_reviewed")])

    def test_an_issue_marked_to_run_last_runs_after_the_rest_of_its_milestone(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["number"] == "6":
                # Opened while the milestone runs, with no mark on either issue.
                pipe.issue(8)
            return done()

        pipe = Pipeline(self, config(autopilot={"labels": {"last": {"wave": 1}}}), script)
        pipe.issue(5, labels=("last",))
        pipe.issue(6)
        played = pipe.play()
        self.assertLess(played.index(("go", 8)), played.index(("plan", 5)))
        self.assertEqual(played[-2:], [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_the_parts_of_a_split_hold_an_issue_marked_to_run_last_back(self):
        parts = [
            {"title": "One", "body": "Do one.", "depends_on": []},
            {"title": "Two", "body": "Do two.", "depends_on": []},
        ]

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            big = inputs["number"] == "6"
            return plan(too_large=big, split=parts if big else [])

        settings = {"labels": {"last": {"wave": 1}}}
        pipe = Pipeline(self, config(autopilot=settings, close_parent_issues=True), script)
        pipe.issue(5, labels=("last",))
        pipe.issue(6)
        played = pipe.play()
        self.assertEqual(played[-2:], [("plan", 5), ("go", 5)])
        self.assertEqual(len(played), 7)  # `#6` plans, each part plans and goes, then `#5`

    def test_an_issue_that_runs_last_waits_for_a_person_with_the_rest(self):
        def script(pipe, inputs):
            if inputs["number"] == "6":
                return plan(questions=[{"question": "Which?", "options": ["a", "b"]}])
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(autopilot={"labels": {"last": {"wave": 1}}}), script)
        pipe.issue(5, labels=("last",))
        pipe.issue(6)
        self.assertEqual(pipe.play(), [("plan", 6)])
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        self.assertTrue(pipe.gh.comments_matching(6, "a person is needed"))

    def test_a_checklist_item_not_met_leads_to_a_fix_round(self):
        def reviewed(answer):
            found = done()
            entry = {"item": "Docs change with the code", "answer": answer, "evidence": "x:1"}
            found["review"]["output"]["checklist"] = [entry]
            return found

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return reviewed("not_met" if inputs["command"] == "go" else "met")

        pipe = Pipeline(self, config(review={"checklist": ["Docs change with the code"]}), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual(counted(pipe.gh, 5), 1)

    def test_a_checklist_item_a_person_decides_waits_for_their_approval_then_merges(self):
        accepted = "The change adds no exception to a check and loosens none"

        def reviewed(*answers, verdict="request_changes"):
            found = done()
            found["review"]["output"]["verdict"] = verdict
            found["review"]["output"]["checklist"] = [
                {"number": number, "answer": answer, "evidence": "scan.json:3", "item": item}
                | ({"person": True} if item == accepted else {})
                for number, (item, answer) in enumerate(answers, 1)
            ]
            return found

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                # Another item fails too: the fix round is for that one alone.
                return reviewed((accepted, "not_met"), ("Docs change with the code", "not_met"))
            return reviewed((accepted, "not_met"), ("Docs change with the code", "met"))

        checklist = [{"text": accepted, "person": True}, "Docs change with the code"]
        pipe = Pipeline(self, config(review={"checklist": checklist}), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual(pipe.played[-1][2], "ready")
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(counted(pipe.gh, 5), 1)
        head = pipe.gh.pulls[6]["head"]["sha"]
        self.assertEqual(review_state(pipe.gh, head), "failure")
        [mention] = pipe.gh.comments_matching(6, "a person is needed")
        self.assertIn("decide the checklist items", mention["body"])
        self.assertNotIn("remove its cause", mention["body"])
        [round_] = [run for _, run in run_comments(pipe.gh.comments(6)) if "round" in run][-1:]
        self.assertEqual(round_["decide"], [accepted])

        # An approval of an older head accepts nothing.
        sent = len(pipe.gh.dispatches)
        self.assertIn("it starts nothing", pipe.approve("0" * 40)[0])
        self.assertEqual(len(pipe.gh.dispatches), sent)
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(review_state(pipe.gh, head), "failure")
        # The approval of the head only sends a step, which accepts and merges in the queue.
        self.assertEqual(pipe.approve(head), ["#6: sent @olivia's approval to #5's queue."])
        self.assertEqual(review_state(pipe.gh, head), "failure")
        self.assertEqual(pipe.gh.merged, [])
        pipe.drain()
        self.assertEqual(pipe.gh.merged, [(6, head, "squash")])
        self.assertEqual(review_state(pipe.gh, head), "success")
        pipe.play()
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual(len(pipe.gh.comments_matching(6, "a person is needed")), 1)

    def test_a_checklist_item_a_person_decides_alone_starts_no_fix_round(self):
        accepted = "The change adds no exception to a check and loosens none"

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            found = done(verdict="request_changes")
            found["review"]["output"]["findings"] = []
            entry = {"number": 1, "answer": "not_met", "evidence": "x", "item": accepted}
            found["review"]["output"]["checklist"] = [{**entry, "person": True}]
            return found

        checklist = [{"text": accepted, "person": True}]
        pipe = Pipeline(self, config(review={"checklist": checklist}), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "ready")
        self.assertEqual(counted(pipe.gh, 5), 0)
        self.assertEqual(len(pipe.gh.comments_matching(6, "a person is needed")), 1)
        needs = collect(pipe.gh, pipe.cfg, workers=1)["needs_person"]
        self.assertTrue(any("Only a person decides" in item["reason"] for item in needs), needs)

    def test_two_issues_that_run_last_and_a_split_never_wait_in_a_circle(self):
        parts = [{"title": "One", "body": "Do one.", "depends_on": []}]

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            big = inputs["number"] == "5"
            return plan(too_large=big, split=parts if big else [])

        settings = {"labels": {"last": {"wave": 1}}}
        pipe = Pipeline(self, config(autopilot=settings, close_parent_issues=True), script)
        pipe.issue(5, labels=("last",))
        pipe.issue(6, labels=("last",))
        played = pipe.play()
        # One wave runs side by side: `#5` splits into `#7`, which runs beside `#6`.
        self.assertEqual(
            sorted(played), [("go", 6), ("go", 7), ("plan", 5), ("plan", 6), ("plan", 7)]
        )
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6, 7)))

    def test_a_persons_bug_issue_runs_before_a_ready_milestone_issue(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        priority = ["nexkit:ci", "nexkit:dependabot", "bug", "nexkit:flaky"]
        pipe = Pipeline(self, config(autopilot={"priority": priority, "max_parallel": 1}), script)
        pipe.issue(5)
        # A red dependency scan that the owner opened, in no milestone.
        pipe.gh.add_issue(6, title="Scan fails", labels=("bug",))
        self.assertEqual(pipe.play(), [("plan", 6), ("go", 6), ("plan", 5), ("go", 5)])
        # Without `bug` in the list, the milestone scope never reaches it.
        pipe = Pipeline(self, config(autopilot={"max_parallel": 1}), script)
        pipe.issue(5)
        pipe.gh.add_issue(6, title="Scan fails", labels=("bug",))
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])

    def test_waves_run_in_order_whatever_the_age_of_their_issues(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["number"] == "7":
                pipe.issue(9)  # opened while the milestone runs, with no label
            return done()

        labels = {"journey": {"wave": 1}, "docs": {"wave": 2}}
        pipe = Pipeline(self, config(autopilot={"labels": labels}), script)
        pipe.issue(5, labels=("docs",))
        pipe.issue(6, labels=("journey",))
        pipe.issue(7)
        pipe.issue(8, labels=("journey",))
        played = pipe.play()
        index = played.index
        self.assertLess(index(("go", 9)), index(("plan", 6)))
        self.assertLess(index(("go", 7)), index(("plan", 8)))
        self.assertLess(max(index(("go", 6)), index(("go", 8))), index(("plan", 5)))
        self.assertEqual(played[-2:], [("plan", 5), ("go", 5)])

    def test_a_wave_never_waits_in_a_circle_with_blocked_by_marks(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        labels = {"journey": {"wave": 1}, "docs": {"wave": 2}}
        pipe = Pipeline(self, config(autopilot={"labels": labels}), script)
        pipe.issue(5, labels=("journey",))
        pipe.issue(6)  # a follow-up that a person marked blocked by the docs sweep
        pipe.issue(7, labels=("docs",))
        pipe.gh.blockers[6] = [7]
        played = pipe.play()
        self.assertEqual([n for c, n in played if c == "go"], [5, 7, 6])
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6, 7)))

    def test_a_held_issue_starts_nothing_until_its_label_is_removed(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go" and inputs["number"] == "6":
                # A person holds it while its round runs: the round finishes, and starts
                # neither its fix round nor, later, its merge.
                pipe.gh.issues[6]["labels"] = [{"name": "on-hold"}]
                return done(checks=False)
            return done()

        settings = {"labels": {"on-hold": {"hold": True}}}
        pipe = Pipeline(self, config(autopilot=settings), script)
        pipe.issue(5, labels=("on-hold",))
        pipe.issue(6)
        self.assertEqual(pipe.play(), [("plan", 6), ("go", 6)])
        self.assertEqual(pipe.played[-1][2], "held")
        steps = {s["number"]: s for s in autopilot.preview(pipe.gh, pipe.cfg)[1]}
        self.assertEqual((steps[5]["state"], steps[6]["state"]), ("held", "held"))
        data = collect(pipe.gh, pipe.cfg, workers=1)
        self.assertEqual(data["needs_person"], [])
        [pull] = data["pull_requests"]
        self.assertTrue(pull["hold"])
        # Without the label, the next sweep starts what it held back, and `#5` runs.
        pipe.gh.issues[5]["labels"] = pipe.gh.issues[6]["labels"] = []
        self.assertEqual(pipe.play(), [("plan", 6), ("go", 6), ("plan", 5), ("fix", 7), ("go", 5)])
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6)))
        self.assertEqual(counted(pipe.gh, 6), 1)

    def test_a_merge_waiting_for_a_code_owner_merges_after_the_approval(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        pipe.gh.files["CODEOWNERS"] = "* @olivia\n"
        pipe.gh.pr_files[6] = [{"filename": "app.py", "additions": 3, "deletions": 1}]
        pipe.gh.merge_error = GitHubError(405, "Waiting on code owner review from olivia.")
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        [mention] = pipe.gh.comments_matching(6, "a person is needed")
        self.assertIn("approve the pull request as a code owner (`@olivia`)", mention["body"])
        # The owner approves; the approval's own run writes nothing, and the merge runs
        # in the issue's queue, once its step is played.
        pipe.gh.merge_error = None
        written = len(pipe.gh.comments(6)), len(pipe.gh.comments(5))
        self.assertEqual(pipe.approve(), ["#6: sent @olivia's approval to #5's queue."])
        self.assertEqual((len(pipe.gh.comments(6)), len(pipe.gh.comments(5))), written)
        self.assertEqual((pipe.gh.merged, pipe.gh.issues[5]["state"]), ([], "open"))
        [step] = [
            d for d in pipe.gh.dispatches if d["inputs"].get("note", "").startswith("approval")
        ]
        self.assertEqual(step["inputs"]["command"], "step")
        self.assertEqual(
            (step["inputs"]["number"], step["inputs"]["note"]), ("5", "approval 6 9000")
        )
        pipe.drain()
        self.assertEqual(len(pipe.gh.merged), 1)
        pipe.play()
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual(len(pipe.gh.comments_matching(6, "a person is needed")), 1)

    def test_an_approval_that_the_items_run_took_merges_once_and_reaches_the_engine_once(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        pipe.gh.files["CODEOWNERS"] = "* @olivia\n"
        pipe.gh.pr_files[6] = [{"filename": "app.py", "additions": 3, "deletions": 1}]
        pipe.gh.merge_error = GitHubError(405, "Waiting on code owner review from olivia.")
        pipe.play()
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        # The item's group stores the state comment before the review, which comes after it.
        pipe.take_run(5)
        pipe.gh.merge_error = None
        written = item_state.read(pipe.gh, 5)[0]["created_at"]
        submitted = datetime.fromisoformat(written.replace("Z", "+00:00")) + timedelta(minutes=1)
        self.assertEqual(
            pipe.approve(at=submitted.strftime("%Y-%m-%dT%H:%M:%SZ")),
            ["#6: sent @olivia's approval to #5's queue."],
        )
        with mock.patch.object(host.program, "call", wraps=host.program.call) as answer:
            # The run takes the review before its step: the engine hears it here.
            pipe.take_run(5)
            stored = item_state.read(pipe.gh, 5)[1]
            self.assertIn("review-9000", stored["recentEvents"])
            # The plan's `show` that nothing answered stays. The refused merge stored a
            # `needPerson` in the item's group, and the approval cancels it before the engine's
            # accept.
            self.assertEqual(
                [action["kind"] for action in stored["pending"]], ["show", "cancel", "accept"]
            )
            pipe.drain()
        self.assertEqual(len(pipe.gh.merged), 1)
        heard = [
            call.args[1]["event"]["kind"]
            for call in answer.call_args_list
            if call.args[1]["call"] == "step"
        ]
        self.assertEqual(heard.count("changeApproved"), 1)
        self.assertEqual(
            [
                call.args[1]["event"]["id"]
                for call in answer.call_args_list
                if call.args[1]["call"] == "step"
                and call.args[1]["event"]["kind"] == "changeApproved"
            ],
            ["review-9000"],
        )

    def test_an_approval_stores_its_answer_only_from_the_items_group(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        pipe.gh.files["CODEOWNERS"] = "* @olivia\n"
        pipe.gh.pr_files[6] = [{"filename": "app.py", "additions": 3, "deletions": 1}]
        pipe.gh.merge_error = GitHubError(405, "Waiting on code owner review from olivia.")
        pipe.play()
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        # The item's group stores the state comment, as the run that took it did.
        pipe.take_run(5)
        [comment] = copy.deepcopy(pipe.state_comments(5))
        pipe.gh.merge_error = None
        # The approval's own run, in its group `approved-N`, only previews: nothing is stored.
        self.assertEqual(pipe.approve(), ["#6: sent @olivia's approval to #5's queue."])
        self.assertEqual(pipe.state_comments(5), [comment])
        # The step run in the item's group stores the engine's answer, at the next revision.
        pipe.drain()
        self.assertEqual(len(pipe.gh.merged), 1)
        # The approval, the merge's `accepted` and the result of the issue's `close`.
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(stored["revision"], item_state.find([comment])[1]["revision"] + 3)
        # Nothing but notices that no one answers is left: the plan's `show` and the `cancel` of
        # the merge's `needPerson`. The `accept` and the `close` have their results.
        self.assertEqual(
            (stored["state"], [action["kind"] for action in stored["pending"]]),
            ("accepted", ["show", "cancel"]),
        )
        # The approval is named after its review, as `take` names it.
        self.assertIn("review-9000", stored["recentEvents"])

    def test_an_approval_of_a_commit_that_is_no_longer_the_head_merges_nothing(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        pipe.gh.files["CODEOWNERS"] = "* @olivia\n"
        pipe.gh.pr_files[6] = [{"filename": "app.py", "additions": 3, "deletions": 1}]
        pipe.gh.merge_error = GitHubError(405, "Waiting on code owner review from olivia.")
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        # The owner approves the head, then a round ahead of the step moves the head and
        # ends on a commit the owner never saw.
        pipe.gh.merge_error = None
        self.assertEqual(pipe.approve(), ["#6: sent @olivia's approval to #5's queue."])
        pipe.gh.pulls[6]["head"]["sha"] = "e" * 40
        pipe.gh.round_comment(6, 9, "e" * 40, "passed", outcome="merge_refused")
        pipe.drain()
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        # The approval of the new head merges it.
        self.assertEqual(pipe.approve(), ["#6: sent @olivia's approval to #5's queue."])
        pipe.drain()
        self.assertEqual(pipe.gh.merged, [(6, "e" * 40, "squash")])

    def test_an_approval_that_a_github_error_stops_gets_a_reply_and_the_next_approval_merges(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        pipe.gh.files["CODEOWNERS"] = "* @olivia\n"
        pipe.gh.pr_files[6] = [{"filename": "app.py", "additions": 3, "deletions": 1}]
        pipe.gh.merge_error = GitHubError(405, "Waiting on code owner review from olivia.")
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        pipe.gh.merge_error = None
        # GitHub answers 404 when the approval's `step` run reads the review back.
        pipe.gh.reviews_errors[6] = GitHubError(404, "Not Found")
        before = len(pipe.gh.comments(6))
        self.assertEqual(pipe.approve(), ["#6: sent @olivia's approval to #5's queue."])
        pipe.drain()
        [reply] = pipe.gh.comments(6)[before:]
        self.assertIn("Not Found", reply["body"])
        self.assertIn("Approve pull request #6 again", reply["body"])
        self.assertNotIn("@olivia", reply["body"])
        self.assertEqual(pipe.gh.merged, [])
        # Approving again, once GitHub answers, merges the pull request.
        del pipe.gh.reviews_errors[6]
        self.assertEqual(pipe.approve(), ["#6: sent @olivia's approval to #5's queue."])
        pipe.drain()
        self.assertEqual(len(pipe.gh.merged), 1)

    def held_pipe(self):
        """Issue 5 planned and implemented, with its pull request 6 waiting for an approval."""

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        pipe.gh.files["CODEOWNERS"] = "* @olivia\n"
        pipe.gh.pr_files[6] = [{"filename": "app.py", "additions": 3, "deletions": 1}]
        pipe.gh.merge_error = GitHubError(405, "Waiting on code owner review from olivia.")
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        pipe.gh.merge_error = None
        return pipe

    @staticmethod
    def stopped_by_the_limit(minutes=5):
        reset = datetime.now(UTC) + timedelta(minutes=minutes)
        return GitHubError(403, "API rate limit exceeded for installation", reset)

    @staticmethod
    def comment_counts(pipe):
        return {number: len(pipe.gh.comments(number)) for number in (5, 6)}

    def assert_nobody_asked(self, pipe, before, waiting, place=6):
        """The waiting line shows once at `place`, and no comment written since `before` (the
        counts of `comment_counts`) on the issue or the pull request mentions the writer or asks
        for an approval."""
        lines = [c["body"] for c in pipe.gh.comments(place) if "Nothing to do." in c["body"]]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(waiting, lines[0])
        self.assertIn("GitHub's API rate limit, which resets at", lines[0])
        for number in (5, 6):
            for comment in pipe.gh.comments(number)[before[number] :]:
                body = comment["body"]
                self.assertIsNone(re.search(r"(?<!`)@olivia", body), body)
                self.assertNotIn("Approve pull request", body)
                self.assertNotIn("Approve the NexKit pull request", body)

    def test_an_approval_that_the_rate_limit_stops_waits_and_merges_with_no_new_approval(self):
        pipe = self.held_pipe()
        pipe.gh.reviews_errors[6] = self.stopped_by_the_limit()
        seen = []

        def sleep(seconds):
            # The waiting line is on the pull request before the job sleeps.
            seen.append([c["body"] for c in pipe.gh.comments(6) if "Nothing to do." in c["body"]])
            del pipe.gh.reviews_errors[6]

        pipe.on_sleep = sleep
        before = self.comment_counts(pipe)
        self.assertEqual(pipe.approve(), ["#6: sent @olivia's approval to #5's queue."])
        pipe.drain()
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(seen[0]), 1)
        self.assertEqual(len(pipe.slept), 1)
        self.assertGreater(pipe.slept[0], 4 * 60)
        self.assertEqual(len(pipe.gh.merged), 1)
        self.assert_nobody_asked(pipe, before, "An approval of pull request #6 waits for")

    def test_a_confirmation_that_the_rate_limit_stops_waits_and_merges(self):
        pipe = reviewed_with(self, ("met", "unverifiable"))
        self.assertEqual(
            pipe.tick(1), ["#6: sent the confirmations of the criteria to #5's queue."]
        )
        pipe.gh.pull_errors[6] = self.stopped_by_the_limit()
        pipe.on_sleep = lambda seconds: pipe.gh.pull_errors.clear()
        before = self.comment_counts(pipe)
        pipe.drain()
        self.assertEqual(len(pipe.slept), 1)
        self.assertGreater(pipe.slept[0], 4 * 60)
        self.assertEqual(len(pipe.gh.merged), 1)
        self.assert_nobody_asked(
            pipe, before, "A confirmation of criteria on pull request #6 waits for"
        )

    def test_a_plan_edit_that_the_rate_limit_stops_waits_and_merges(self):
        pipe = reviewed_with(self, ("met", "unverifiable"))
        before = self.comment_counts(pipe)
        # The limit stops NexKit's own first read of the issue's comments, as the edit's run.
        # The edit's own run waits for the reset and sends the step, which merges.
        pipe.tick(1, stop=self.stopped_by_the_limit())
        self.assertEqual(len(pipe.slept), 1)
        self.assertGreater(pipe.slept[0], 4 * 60)
        # The line shows where the person edited: on the issue.
        [line] = [c["body"] for c in pipe.gh.comments(5) if "Nothing to do." in c["body"]]
        self.assertIn("An edit of the plan of #5 waits for GitHub's API rate limit", line)
        pipe.drain()
        self.assertEqual(len(pipe.gh.merged), 1)
        self.assert_nobody_asked(pipe, before, "An edit of the plan of #5 waits for", place=5)

    def test_a_stop_of_the_retry_gets_the_reply_with_the_reset_and_runs_no_third_time(self):
        pipe = self.held_pipe()
        error = self.stopped_by_the_limit()
        pipe.gh.reviews_errors[6] = error
        before = len(pipe.gh.comments(6))
        pipe.approve()
        pipe.drain()
        # The fault stays: the limit stops the retry again.
        self.assertEqual(len(pipe.slept), 1)
        self.assertEqual(pipe.gh.merged, [])
        written = [c["body"] for c in pipe.gh.comments(6)[before:]]
        [waiting] = [b for b in written if "Nothing to do." in b]
        self.assertIn("An approval of pull request #6 waits for", waiting)
        [reply] = [b for b in written if "Approve pull request #6 again" in b]
        self.assertIn(f"resets at {error.reset:%H:%M} UTC", reply)
        self.assertNotIn("@olivia", reply)
        self.assertEqual(len(written), 2)
        self.assertEqual(len(pipe.slept), 1)

    def test_an_owner_who_approves_and_merges_at_once_gets_no_mention(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        pipe.gh.files["CODEOWNERS"] = "* @olivia\n"
        pipe.gh.pr_files[6] = [{"filename": "app.py", "additions": 3, "deletions": 1}]
        pipe.gh.merge_error = GitHubError(405, "Waiting on code owner review from olivia.")
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(len(pipe.gh.comments_matching(6, "a person is needed")), 1)
        # The owner approves and merges in the same minute, before NexKit's merge reads
        # the issue, which the merge closed through the `Closes` line.
        pipe.take_run(5)
        pipe.gh.pulls[6].update(state="closed", merged=True, merged_by={"login": "olivia"})
        pipe.gh.issues[5].update(state="closed", state_reason="completed")
        self.assertEqual(pipe.approve(), ["#6: sent @olivia's approval to #5's queue."])
        pipe.drain()
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])  # nothing more ran
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(len(pipe.gh.comments_matching(6, "a person is needed")), 1)
        self.assertEqual(collect(pipe.gh, pipe.cfg, workers=1)["needs_person"], [])

    def test_a_pull_request_closed_while_its_round_ran_and_reopened_waits_for_a_person(self):
        def close(pipe, pull):
            # A person closes the pull request while its round checks and reviews it.
            pipe.gh.pulls[pull]["state"] = "closed"

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else {**done(), "meanwhile": close}

        pipe = Pipeline(self, config(merge={"auto": True}), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual((pipe.played[-1][2], pipe.gh.merged), ("pull_closed", []))
        self.assertEqual(pipe.gh.comments_matching(6, "a person is needed"), [])
        # Closed, it waits for a person, who is mentioned once since the round.
        [mention] = pipe.gh.comments_matching(5, "a person is needed")
        self.assertIn("Its pull request was closed", mention["body"])
        # Reopened, it still waits for a person, with what to do now.
        pipe.gh.pulls[6]["state"] = "open"
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])  # nothing more ran
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(len(pipe.gh.comments_matching(5, "a person is needed")), 1)
        reason = autopilot.person(*autopilot.REOPENED)
        needs = collect(pipe.gh, pipe.cfg, workers=1)["needs_person"]
        # Autopilot's wait names the reopening, on the issue: the stored state names no reason.
        self.assertEqual(needs, [{"number": 5, "kind": "issue", "reason": reason}])

    def test_a_held_merge_merges_once_the_label_is_removed(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            pipe.gh.issues[5]["labels"] = [{"name": "on-hold"}]
            return done()

        settings = {"labels": {"on-hold": {"hold": True}}}
        pipe = Pipeline(self, config(autopilot=settings), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual((pipe.gh.merged, pipe.played[-1][2]), ([], "held"))
        pipe.gh.issues[5]["labels"] = []
        pipe.play()
        self.assertEqual(len(pipe.gh.merged), 1)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_label_added_while_the_agent_works_holds_a_round_decided_on_the_stored_state(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            # Added after `route` took the item's events, so the stored state is not held yet.
            pipe.gh.issues[5]["labels"] = [{"name": "on-hold"}]
            return done()

        settings = {"labels": {"on-hold": {"hold": True}}}
        pipe = Pipeline(self, config(autopilot=settings), script)
        pipe.issue(5)
        pipe.take_run(5)
        entries = self.round_ends()
        pipe.play()
        [(_, _, before)] = entries
        self.assertFalse(before["hold"])
        self.assertEqual((pipe.gh.merged, pipe.played[-1][2]), ([], "held"))
        self.assertTrue(item_state.read(pipe.gh, 5)[1]["hold"])
        pipe.gh.issues[5]["labels"] = []
        pipe.play()
        self.assertEqual(len(pipe.gh.merged), 1)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_label_added_again_while_the_next_round_works_holds_that_round_too(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            # Each round's agent works while the label is added, after `route` took the events.
            pipe.gh.issues[5]["labels"] = [{"name": "on-hold"}]
            return done(checks=inputs["command"] == "fix")

        settings = {"labels": {"on-hold": {"hold": True}}}
        pipe = Pipeline(self, config(autopilot=settings), script)
        pipe.issue(5)
        pipe.take_run(5)
        pipe.play()
        self.assertEqual([command for command, _, _ in pipe.played], ["plan", "go"])
        self.assertEqual(pipe.played[-1][2], "held")
        self.assertTrue(item_state.read(pipe.gh, 5)[1]["hold"])
        # The label goes, the item is released and the next round starts; it is added again.
        pipe.gh.issues[5]["labels"] = []
        pipe.play()
        self.assertEqual([command for command, _, _ in pipe.played][-1], "fix")
        self.assertEqual((pipe.gh.merged, pipe.played[-1][2]), ([], "held"))
        self.assertTrue(item_state.read(pipe.gh, 5)[1]["hold"])
        pipe.gh.issues[5]["labels"] = []
        pipe.play()
        self.assertEqual(len(pipe.gh.merged), 1)

    def test_checks_that_keep_failing_use_their_rounds_then_wait(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done(checks=False)

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6), ("fix", 6)])

    def test_a_transient_error_runs_again_after_growing_waits_then_waits_for_a_person(self):
        tries = itertools.count()
        started = []

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            # The clock moves on by part of what `later` lets pass: the rest is in `shifted`.
            started.append(datetime.now(UTC) + pipe.shifted)
            return error(transient=True) if next(tries) < 2 else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), *[("go", 5)] * 3])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        # The second run waited 15 minutes, the third 30; no sweep started either sooner.
        waits = [round((b - a).total_seconds() / 60) for a, b in itertools.pairwise(started)]
        self.assertEqual(waits, [15, 30])
        self.assertIn("`/nexkit go` (autopilot, retry 2)", pipe.gh.run_comments(5)[-1]["body"])
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

        def always(pipe, inputs):
            return plan() if inputs["command"] == "plan" else error(transient=True)

        # The fourth stop waits for a person, with every error listed.
        pipe = Pipeline(self, config(), always)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), *[("go", 5)] * 4])
        last = pipe.gh.run_comments(5)[-1]
        self.assertEqual(last["run"]["outcome"], "retry_failed")
        self.assertIn("Transient errors so far:\n\n1. `Claude stopped.`", last["body"])
        self.assertIn("\n4. `Claude stopped.`", last["body"])
        [mention] = pipe.gh.comments_matching(5, "a person is needed")
        self.assertIn("stopped on a transient error 4 times", mention["body"])

        # `[0]` keeps a single run again at once, and `[]` none.
        for waits, runs in (([0], 2), ([], 1)):
            pipe = Pipeline(self, config(retry={"wait_minutes": waits}), always)
            pipe.issue(5)
            self.assertEqual(pipe.play(), [("plan", 5), *[("go", 5)] * runs], waits)
            self.assertEqual(pipe.gh.run_comments(5)[-1]["run"]["outcome"], "retry_failed")
            self.assertTrue(pipe.gh.comments_matching(5, "a person is needed"))
            self.assertFalse(
                [d for d in pipe.gh.dispatches if d["inputs"]["command"] == "resume"], waits
            )

    def test_a_publish_and_its_report_stopped_by_the_rate_limit_run_go_again_after_the_wait(self):
        tries = itertools.count()
        limit = "GitHub API 403: API rate limit exceeded for installation ID 1"

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if next(tries):
                return done()
            # The rate limit stops `publish`, and then the `report` that stores the wait, which
            # `report-wait` runs again in the same run after a sweep ran.
            return {**done(), "publish_stopped": limit, "report_stopped": True}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual([c for c, n, _ in pipe.played if n == 5].count("go"), 2)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))
            for comment in pipe.gh.comments(number):
                self.assertNotIn(host.UNFIT_DO, comment["body"])
        [stopped] = [c for c in pipe.gh.run_comments(5) if c["run"]["outcome"] == "retry_waiting"]
        self.assertIn("runs the command", stopped["body"])

    def test_a_go_whose_setup_always_fails_the_same_way_runs_twice_then_asks_a_person(self):
        tries = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            try_ = next(tries)
            path = f"/runner/_work/{try_}/x/A.csproj"
            output = f"{9 + try_}:00:01 restoring in {try_}.5s\n{path}: NU1903"
            found = error(transient=True)
            found["agent"]["error"] = f"Setup command `dotnet restore` failed:\n```\n{output}\n```"
            found["agent"]["setup"] = {"run": "dotnet restore", "exit_code": 1, "output": output}
            return found

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), *[("go", 5)] * 2])
        last = pipe.gh.run_comments(5)[-1]
        self.assertEqual(last["run"]["outcome"], "agent_error")
        [mention] = pipe.gh.comments_matching(5, "a person is needed")
        self.assertIn("`setup` fails the same way on each try", mention["body"])
        self.assertIn("`dotnet restore`", mention["body"])

    def test_a_fix_round_whose_setup_fails_on_a_head_behind_its_base_updates_it_and_runs_again(
        self,
    ):
        fixes, seen = itertools.count(), []

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(checks=False)
            seen.append(inputs)
            if next(fixes):
                return done()
            # The base branch moved on, and its change fixes what `setup` needs.
            head = pipe.gh.pulls[6]["head"]["sha"]
            pipe.gh.compares[(pipe.gh.branch_sha("main"), head)] = {"behind_by": 2}
            output = "09:00:01 restoring in 3.5s\n/runner/_work/x/x/A.csproj: NU1903"
            found = error(transient=True)
            found["agent"]["error"] = f"Setup command `dotnet restore` failed:\n```\n{output}\n```"
            found["agent"]["setup"] = {"run": "dotnet restore", "exit_code": 1, "output": output}
            return found

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.play()
        [(pull, old)] = pipe.gh.updated
        self.assertEqual(pull, 6)
        [first, again] = seen
        self.assertEqual(first["command"], again["command"])
        self.assertNotIn("retry", first["auto"])
        self.assertIn("retry", again["auto"])
        rounds = [run["run"] for run in pipe.gh.run_comments(6) if run["run"]["action"] == "fix"]
        self.assertEqual(rounds[0]["outcome"], "retry")
        self.assertTrue(rounds[0]["updated_branch"])
        body = next(r["body"] for r in pipe.gh.run_comments(6) if r["run"]["outcome"] == "retry")
        self.assertIn(
            f"`setup` failed on `{old[:7]}`, which is behind `main`: NexKit merged `main` into "
            "the branch through GitHub's update-branch call and runs `/nexkit fix` again on "
            f"`{'e' * 7}`.",
            body,
        )
        state = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(state["rounds"]["updates"], 1)
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_go_whose_review_waits_to_run_again_needs_nobody_meanwhile(self):
        # The review job leaves no result, as on 2026-11-09: the review runs again on the
        # pull request after the first wait, and the issue's `/nexkit go` waits for it.
        reviews = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            found = done()
            if inputs["command"] == "go" and next(reviews) < 1:
                del found["review"]
            return found

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while pipe.gh.dispatches[pipe.handled]["inputs"]["command"] != "resume":
            pipe.drain_one()
        self.assertEqual(pipe.played[-1], ("go", 5, "retry_waiting"))
        # A sweep while it waits, such as the hourly one, mentions nobody.
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.gh.dispatches.append(pipe.gh.dispatches.pop(pipe.handled))
        while pipe.gh.dispatches[pipe.handled]["inputs"]["command"] != "resume":
            pipe.drain_one()
        data = collect(pipe.gh, pipe.cfg)
        self.assertEqual(data["needs_person"], [])
        [issue] = data["issues"]
        self.assertEqual((issue["state"], issue["pull"]), ("reviewing", 6))
        [pull] = data["pull_requests"]
        self.assertEqual(pull["state"], "reviewing")
        [wait] = pull["waits"]
        self.assertEqual(wait["for"], "time")
        self.assertTrue(wait["until"])
        self.assertEqual(issue["waits"], pull["waits"])
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        pipe.play()
        self.assertEqual(pipe.played[-1][::2], ("review", "merged"))
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_new_command_replaces_a_run_that_waits_to_run_again(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return error(transient=True) if inputs["auto"] == "autopilot" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        # The waiting run is not drained: the go waits to run again.
        while pipe.handled < len(pipe.gh.dispatches):
            if pipe.gh.dispatches[pipe.handled]["inputs"]["command"] == "resume":
                break
            pipe.drain_one()
        self.assertEqual(pipe.gh.run_comments(5)[-1]["run"]["status"], "paused")
        steps = {s["number"]: s for s in collect(pipe.gh, pipe.cfg)["autopilot"]["issues"]}
        self.assertEqual(steps[5]["state"], "active")
        self.assertIn("runs again after", steps[5]["reason"])
        # A person posts the command while the waiting run waits: it replaces the wait, so
        # that run starts nothing once the time comes.
        waiting = pipe.gh.dispatches[pipe.handled]
        pipe.handled += 1
        go = {"command": "go", "number": "5", "note": "", "auto": ""}
        pipe.dispatch("nexkit.yml", "main", go)
        pipe.gh.dispatches[-1]["run_id"] = next(pipe.runs)
        pipe.drain()
        pipe.later(timedelta(minutes=15))
        pipe.waited(waiting["inputs"])
        pipe.drain()
        played = [(c, o) for c, _, o in pipe.played]
        expected = [("plan", "planned"), ("go", "retry_waiting"), ("go", "merged")]
        self.assertEqual(played[:3], expected)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        replaced = pipe.gh.run_comments(5)[1]["run"]
        self.assertEqual(replaced["status"], "continued")
        self.assertNotIn("resume", replaced)
        self.assertEqual([c for c, _ in played].count("go"), 2, played)

    def test_a_review_command_replaces_a_review_that_waits_to_run_again(self):
        # The review leaves no result the first time, so the go waits to run again. A writer's
        # `/nexkit review` on the pull request replaces that wait: the waiting run starts nothing.
        reviews = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            found = done()
            if inputs["command"] == "go" and next(reviews) < 1:
                del found["review"]
            return found

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while pipe.gh.dispatches[pipe.handled]["inputs"]["command"] != "resume":
            pipe.drain_one()
        self.assertEqual(pipe.played[-1], ("go", 5, "retry_waiting"))
        waiting = pipe.gh.dispatches[pipe.handled]
        pipe.handled += 1
        review = {"command": "review", "number": "6", "note": "", "auto": ""}
        pipe.dispatch("nexkit.yml", "main", review)
        pipe.gh.dispatches[-1]["run_id"] = next(pipe.runs)
        pipe.drain()
        pipe.later(timedelta(minutes=15))
        pipe.waited(waiting["inputs"])
        pipe.drain()
        played = [(c, o) for c, _, o in pipe.played]
        expected = [("plan", "planned"), ("go", "retry_waiting"), ("review", "merged")]
        self.assertEqual(played[:3], expected)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        replaced = pipe.gh.run_comments(5)[1]["run"]
        self.assertEqual(replaced["status"], "continued")
        self.assertNotIn("resume", replaced)
        self.assertEqual([c for c, _ in played].count("go"), 1, played)

    def test_waiting_runs_hand_over_to_each_other_until_a_far_reset_with_no_schedule(self):
        # The reset is 8 hours away, further than a waiting run waits (330 minutes). The first
        # waiting run waits to its deadline and starts the next, which waits for the reset and
        # sends the step. Nothing else runs: no sweep, no schedule.
        pauses = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go" and next(pauses) < 1:
                at = autopilot.iso(datetime.now(UTC) + timedelta(hours=8))
                limit = "You've hit your weekly limit"
                return {
                    "agent": {
                        "status": "paused",
                        "error": f"Claude hit the account's usage limit: {limit}",
                        "limit": limit,
                        "resume_at": at,
                        "reset_known": True,
                    }
                }
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(pipe.waits, [["resume"], ["step"]])
        self.assertEqual([c for c, _, _ in pipe.played].count("go"), 2, pipe.played)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertGreaterEqual(pipe.elapsed, timedelta(hours=8))
        self.assertLess(pipe.elapsed, timedelta(hours=8, minutes=10))
        pipe.check(quiet=True)

    def test_a_sweep_starts_the_waiting_run_that_died_and_the_command_resumes_once(self):
        # The waiting run dies, as when GitHub's rate limit stops its job, and no schedule runs.
        # A sweep more than 15 minutes after the due time starts the waiting run, which resumes
        # the command. Nobody is mentioned.
        pauses = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go" and next(pauses) < 1:
                at = autopilot.iso(datetime.now(UTC) + timedelta(minutes=30))
                limit = "You've hit your session limit"
                return {
                    "agent": {
                        "status": "paused",
                        "error": f"Claude hit the account's usage limit: {limit}",
                        "limit": limit,
                        "resume_at": at,
                        "reset_known": True,
                    }
                }
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while pipe.gh.dispatches[pipe.handled]["inputs"]["command"] != "resume":
            pipe.drain_one()
        # The waiting run never carries out its task.
        pipe.handled += 1
        pipe.drain()
        self.assertEqual(pipe.gh.run_comments(5)[-1]["run"]["status"], "paused")
        self.assertEqual([c for c, _, _ in pipe.played].count("go"), 1)
        # A sweep 10 minutes after the time starts nothing: a waiting run may still carry it.
        before = len(pipe.gh.dispatches)
        pipe.later(timedelta(minutes=40))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(
            [d["inputs"]["command"] for d in pipe.gh.dispatches[before:]], ["autopilot"]
        )
        self.assertEqual([c for c, _, _ in pipe.played].count("go"), 1)
        # A sweep 20 minutes after the time starts the waiting run, which resumes the command.
        pipe.later(timedelta(minutes=10))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(pipe.waits, [["step"]])
        self.assertEqual([c for c, _, _ in pipe.played].count("go"), 2, pipe.played)
        self.assertEqual(pipe.gh.run_comments(5)[1]["run"]["status"], "continued")
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        # Only the notice that the milestone is done mentions the owner.
        mentions = [c["body"] for c in pipe.gh.comments(5) if "@" in c["body"]]
        self.assertEqual(len(mentions), 1)
        self.assertIn("nexkit:autopilot-done", mentions[0])
        pipe.check(quiet=True)

    def test_a_new_command_ends_the_chain_of_waiting_runs_for_a_far_reset(self):
        pauses = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go" and next(pauses) < 1:
                at = autopilot.iso(datetime.now(UTC) + timedelta(hours=8))
                limit = "You've hit your weekly limit"
                return {
                    "agent": {
                        "status": "paused",
                        "error": f"Claude hit the account's usage limit: {limit}",
                        "limit": limit,
                        "resume_at": at,
                        "reset_known": True,
                    }
                }
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while pipe.gh.dispatches[pipe.handled]["inputs"]["command"] != "resume":
            pipe.drain_one()
        waiting = pipe.gh.dispatches[pipe.handled]
        pipe.handled += 1
        # A person's command replaces the paused run while the first waiting run waits.
        again = {"command": "go", "number": "5", "note": "", "auto": ""}
        pipe.dispatch("nexkit.yml", "main", again)
        pipe.gh.dispatches[-1]["run_id"] = next(pipe.runs)
        pipe.drain()
        pipe.waited(waiting["inputs"])
        pipe.drain()
        # That waiting run found nothing paused: it started no next one.
        self.assertEqual(pipe.waits, [[]])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual([c for c, _, _ in pipe.played].count("go"), 2, pipe.played)

    def test_a_resume_is_started_by_a_step_in_the_items_queue_and_the_waiting_run_writes_nothing(
        self,
    ):
        pauses = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go" and next(pauses) < 1:
                at = autopilot.iso(datetime.now(UTC) + timedelta(minutes=30))
                limit = "You've hit your session limit"
                return {
                    "agent": {
                        "status": "paused",
                        "error": f"Claude hit the account's usage limit: {limit}",
                        "limit": limit,
                        "resume_at": at,
                        "reset_known": True,
                    }
                }
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while pipe.gh.dispatches[pipe.handled]["inputs"]["command"] != "resume":
            pipe.drain_one()
        paused = pipe.gh.run_comments(5)[-1]
        self.assertEqual(paused["run"]["status"], "paused")
        self.assertEqual(paused["run"]["resume"]["command"], "go")
        waiting = pipe.gh.dispatches[pipe.handled]
        pipe.handled += 1
        # Time passes until the resume is due, and then the waiting run starts.
        pipe.later(timedelta(minutes=31))
        comments = copy.deepcopy(pipe.gh.issue_comments)
        sent = len(pipe.gh.dispatches)
        pipe.waited(waiting["inputs"])
        # It changed no comment, and sent a step into the item's group and nothing else.
        self.assertEqual(pipe.gh.issue_comments, comments)
        new = pipe.gh.dispatches[sent:]
        self.assertEqual([d["inputs"]["command"] for d in new], ["step"])
        [step] = [d["inputs"] for d in new]
        self.assertEqual(step["note"], f"resume {paused['id']}")
        self.assertEqual(queue_item(pipe.gh, "workflow_dispatch", {"inputs": step}), 5)
        self.assertEqual([c for c, _, _ in pipe.played].count("go"), 1)
        # The step starts the command, once, and marks the paused run as continued.
        pipe.drain()
        self.assertEqual([c for c, _, _ in pipe.played].count("go"), 2)
        self.assertEqual(pipe.gh.run_comments(5)[1]["run"]["status"], "continued")
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_waiting_run_that_github_never_ran_is_sent_again_by_the_report_that_sent_it(self):
        ends = []
        for lose in (0, 1):
            state_ = {"lose": lose, "paused": False}

            def script(pipe, inputs, state_=state_):
                if inputs["command"] == "plan":
                    return plan()
                if inputs["command"] == "go" and not state_["paused"]:
                    state_["paused"] = True
                    if state_.pop("lose"):
                        pipe.lose["resume"] = 1
                    at = autopilot.iso(datetime.now(UTC) + timedelta(minutes=30))
                    limit = "You've hit your session limit"
                    return {
                        "agent": {
                            "status": "paused",
                            "error": f"Claude hit the account's usage limit: {limit}",
                            "limit": limit,
                            "resume_at": at,
                            "reset_known": True,
                        }
                    }
                return done()

            pipe = Pipeline(self, config(), script)
            pipe.issue(5)
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
            ends.append(pipe)
        clean, lost = ends
        [dropped] = lost.lost_dispatches
        self.assertEqual(dropped["inputs"]["command"], "resume")
        waiting = [d for d in lost.gh.dispatches if d["inputs"]["command"] == "resume"]
        again = waiting[waiting.index(dropped) + 1]
        self.assertEqual(again["inputs"], dropped["inputs"])
        self.assertNotEqual(again["run_id"], dropped["run_id"])
        self.assertEqual(lost.played, clean.played)
        self.assertEqual(lost.gh.issues[5]["state"], clean.gh.issues[5]["state"])
        self.assertEqual(lost.gh.issues[5]["state"], "closed")

    def paused_review_pipeline(self, resumed):
        """An item whose first round fails its check and whose review pauses at the usage limit;
        `resumed` is what the run that resumes it leaves, checks and review."""
        runs = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if next(runs) > 0:
                return resumed()
            at = autopilot.iso(datetime.now(UTC) + timedelta(minutes=30))
            limit = "You've hit your session limit"
            paused = {
                "status": "paused",
                "error": f"Claude hit the account's usage limit: {limit}",
                "limit": limit,
                "resume_at": at,
                "reset_known": True,
                "tokens": TOKENS,
            }
            return {**done(checks=False), "review": paused}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while pipe.gh.dispatches[pipe.handled]["inputs"]["command"] != "resume":
            pipe.drain_one()
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(stored["state"], "reviewing")
        self.assertEqual([w["for"] for w in stored["waits"]], ["usageLimit"])
        # The paused round's checks failed, and a fix round has not started.
        self.assertTrue(stored["rounds"]["signatures"])
        self.assertEqual(stored["rounds"]["counted"], 0)
        waiting = pipe.gh.dispatches[pipe.handled]
        pipe.handled += 1
        pipe.later(timedelta(minutes=31))
        pipe.waited(waiting["inputs"])
        return pipe

    def test_a_review_that_resumes_decides_on_the_checks_it_ran_again(self):
        # The resumed run ran every check again and they pass, as the review approves: the item
        # goes on to its merge, and the failed checks of the paused round start no fix round.
        pipe = self.paused_review_pipeline(done)
        pipe.drain()
        played = [(c, o) for c, _, o in pipe.played]
        self.assertNotIn("fix", [c for c, _ in played], played)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(stored["rounds"]["counted"], 0)
        self.assertEqual(stored["rounds"]["signatures"], [])
        self.assertFalse(pipe.gh.comments_matching(5, "automatic fix round"))
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_review_that_resumes_starts_a_fix_round_for_the_failures_it_ran_again(self):
        # The resumed run's check fails, another one than the paused round's: the automatic
        # fix round works on the resumed run's failure.
        def other():
            found = done(checks=False)
            found["checks"][0]["name"] = "lint"
            found["checks"][0]["output"] = "SyntaxError: another failure"
            return found

        pipe = self.paused_review_pipeline(other)
        before = item_state.read(pipe.gh, 5)[1]["rounds"]["signatures"]
        # Play the resumed run, up to the dispatch of the automatic fix round that it starts.
        while not any(d["inputs"]["command"] == "fix" for d in pipe.gh.dispatches[pipe.handled :]):
            self.assertLess(pipe.handled, len(pipe.gh.dispatches), pipe.played)
            pipe.drain_one()
        self.assertNotIn("fix", [c for c, _, _ in pipe.played])
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(stored["state"], "fixing")
        self.assertEqual((stored["rounds"]["counted"], stored["rounds"].get("toCount")), (0, True))
        # What the fix round works on is the resumed run's failure, not the paused round's.
        self.assertEqual(len(stored["rounds"]["signatures"]), 1)
        self.assertNotEqual(stored["rounds"]["signatures"], before)

    def test_a_fix_round_that_pauses_at_the_usage_limit_and_resumes_counts_once(self):
        fixes = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] != "fix":
                return done(checks=False) if inputs["command"] == "go" else done()
            if next(fixes) > 0:
                return done()
            at = autopilot.iso(datetime.now(UTC) + timedelta(minutes=30))
            limit = "You've hit your session limit"
            return {
                "agent": {
                    "status": "paused",
                    "error": f"Claude hit the account's usage limit: {limit}",
                    "limit": limit,
                    "resume_at": at,
                    "reset_known": True,
                    "tokens": TOKENS,
                }
            }

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while pipe.gh.dispatches[pipe.handled]["inputs"]["command"] != "resume":
            pipe.drain_one()
        # The round that paused is not counted while it waits, and its pause counts no round.
        rounds = item_state.read(pipe.gh, 5)[1]["rounds"]
        self.assertEqual((rounds["counted"], rounds.get("toCount")), (0, True))
        waiting = pipe.gh.dispatches[pipe.handled]
        pipe.handled += 1
        pipe.later(timedelta(minutes=31))
        pipe.waited(waiting["inputs"])
        pipe.drain()
        self.assertEqual([c for c, _, _ in pipe.played].count("fix"), 2, pipe.played)
        [resumed] = [r for r in pipe.gh.run_comments(6) if r["run"].get("resumed")]
        self.assertEqual(resumed["run"]["trigger"], "fix (auto, resumed)")
        # The resumed run keeps the one count of the round it carries on, and the pull request
        # merges.
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["rounds"]["counted"], 1)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        pipe.check(quiet=True)

    def test_a_command_that_never_runs_starts_again_later_then_waits_naming_the_outage(self):
        def script(pipe, inputs):
            return "lost"

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5)] * 5)
        [mention] = pipe.gh.comments_matching(5, "a person is needed")
        self.assertIn("did not run, 5 times: GitHub created no job for it", mention["body"])

    def test_a_command_lost_in_an_outage_runs_once_github_starts_runs_again(self):
        # GitHub creates no job for the first two runs, as on 2026-11-09; then it does.
        lost = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return "lost" if next(lost) < 2 else plan()
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        for _ in range(2):
            # The first sweep starts it; the next, such as the hourly one, finds its run
            # ended without a comment and starts it once more, at once.
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        # GitHub lost that one too: the next start waits 30 minutes after it.
        self.assertEqual(pipe.played, [("plan", 5, "lost"), ("plan", 5, "lost")])
        for minutes in (0, 20):
            pipe.later(timedelta(minutes=minutes))
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
            self.assertEqual(len(pipe.played), 2, minutes)
        pipe.later(timedelta(minutes=11))
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5), ("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_retry_that_never_starts_is_started_once_more_after_lost_after_minutes(self):
        # The review job leaves no result, as on 2026-11-09; the one more try it starts is
        # lost, so the round shows a review on its way that never comes.
        reviews = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                found = done()
                del found["review"]
                return found
            return "lost" if next(reviews) < 1 else done()

        pipe = Pipeline(self, config(retry={"wait_minutes": [0]}), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [("plan", 5, "planned"), ("go", 5, "retry"), ("review", 6, "lost")],
        )
        # Within `lost_after_minutes`, the review is still on its way.
        pipe.later(timedelta(minutes=20))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(len(pipe.played), 3)
        pipe.later(timedelta(minutes=11))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(pipe.played[-1], ("review", 6, "merged"))
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertFalse(pipe.gh.comments_matching(6, "a person is needed"))
        pipe.check(quiet=True)

    def test_a_run_that_ends_without_a_report_starts_once_more(self):
        stalls = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return "stall" if next(stalls) < 1 else plan()
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_lost_command_starts_once_more_at_the_end_of_another_run(self):
        # The plan of `#5` never runs. The sweep at the end of the next run, the plan of `#6`,
        # sees that its run ended and starts it once more: no hourly schedule is needed.
        lost = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return "lost" if inputs["number"] == "5" and next(lost) < 1 else plan()
            later = {"meanwhile": lambda pipe, _: pipe.later(timedelta(minutes=31))}
            return {**done(), **(later if inputs["number"] == "6" else {})}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.issue(6)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        played = [(c, n, o) for c, n, o in pipe.played if o in ("lost", "planned", "merged")]
        self.assertEqual(
            played,
            [
                ("plan", 5, "lost"),
                ("plan", 6, "planned"),
                ("plan", 5, "planned"),
                ("go", 6, "merged"),
                ("go", 5, "merged"),
            ],
        )
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        pipe.check(quiet=True)

    def test_an_automatic_fix_round_that_github_never_runs_counts_once_it_runs_and_ends(self):
        # Walk 1 of seed 1657 of tests/host_walk.py: the go's review requests changes, the first
        # fix round's checks fail, and GitHub never runs the next fix round. That round is not
        # counted while it waits, so it leaves a round of `fix.max_auto_rounds` for the one that
        # runs.
        fixes = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(verdict="request_changes")
            number = next(fixes)
            if number == 0:
                return done(checks=False)
            return "lost" if number == 1 else done()

        pipe = Pipeline(self, config(fix={"max_auto_rounds": 3}), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while not any(outcome == "lost" for *_, outcome in pipe.played):
            pipe.drain_one()
        # The first fix round is counted, and the one that never ran is not.
        rounds = item_state.read(pipe.gh, 5)[1]["rounds"]
        self.assertEqual((rounds["counted"], rounds.get("toCount")), (1, True))
        pipe.later(timedelta(minutes=31))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual([c for c, _, _ in pipe.played].count("fix"), 3, pipe.played)
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["rounds"]["counted"], 2)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        pipe.check(quiet=True)

    def test_an_automatic_fix_round_that_github_refuses_to_start_is_sent_again_by_a_sweep(self):
        # The go's review requests changes, and GitHub refuses the dispatch of the fix round after
        # the go's comment stored it. The report does not fail, nobody is asked, and the first
        # sweep after `lost_after_minutes` sends the round again.
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(verdict="request_changes")
            return done()

        pipe = Pipeline(self, config(fix={"max_auto_rounds": 3}), script)
        pipe.issue(5)
        refused, dispatch = [], pipe.gh.dispatch

        def refusing(workflow, ref, inputs, run_details=False):
            if inputs["command"] == "fix" and inputs["auto"] == "true" and not refused:
                held = [row["run"].get("next") for row in pipe.gh.run_comments(6)]
                self.assertIn(inputs, held, "the round was sent before its record was stored")
                refused.append(inputs)
                raise GitHubError(502, "Bad gateway")
            return dispatch(workflow, ref, inputs, run_details)

        pipe.gh.dispatch = refusing
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(len(refused), 1)
        self.assertEqual([c for c, _, _ in pipe.played if c == "fix"], [])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        self.assertFalse(pipe.gh.comments_matching(6, "a person is needed"))
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        pipe.later(timedelta(minutes=31))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual([c for c, _, _ in pipe.played].count("fix"), 1, pipe.played)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        pipe.check(quiet=True)

    def test_a_refused_command_starts_once_more_at_the_end_of_its_own_run(self):
        # `route` refuses the plan that autopilot started on `#5`, and no other run ends
        # after it: its own run starts the sweep that starts it once more, at once.
        refused = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return "refused" if next(refused) < 1 else plan()
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        played = [(c, n, o) for c, n, o in pipe.played if o in ("refused", "planned", "merged")]
        self.assertEqual(
            played, [("plan", 5, "refused"), ("plan", 5, "planned"), ("go", 5, "merged")]
        )
        pipe.check(quiet=True)

    def test_a_command_that_waits_in_the_queue_is_not_started_twice(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                # Hours pass while its run waits in the queue, and the schedule sweeps.
                pipe.later(timedelta(hours=2))
                pipe.sweep()
                return plan()
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])

    def test_a_go_that_lost_only_its_report_after_its_pull_request_opened_reviews_it(self):
        # The go published `#6`, checked and reviewed it, and then lost its report. `route`
        # refuses a go on an issue whose pull request is open, so the start again is a review
        # of the pull request, which merges it, and no person is mentioned.
        goes = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return {**done(), **({"unreported": True} if next(goes) < 1 else {})}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [("plan", 5, "planned"), ("go", 5, "unreported"), ("review", 6, "merged")],
        )
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        self.assertFalse(pipe.gh.comments_matching(6, "a person is needed"))
        # No record of a rate limit: a lost run, as it always was.
        for number in (5, 6):
            self.assertFalse([c for c in pipe.gh.run_comments(number) if c["run"].get("limited")])
        pipe.check(quiet=True)

    def test_a_plan_whose_report_failed_after_it_stored_a_wait_is_planned_again_with_no_person(
        self,
    ):
        # The run stored a wait to run the plan again, and then its report failed with a rate
        # limit: the state holds a wait but no pending run and no counted loss.
        plans = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            if next(plans) < 1:
                return {
                    "unreported": True,
                    "stored_wait": True,
                    "rate_limit": timedelta(minutes=30),
                }
            return plan()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5), ("go", 5)])
        self.assertEqual([outcome for *_, outcome in pipe.played[:2]], ["unreported", "planned"])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        pipe.check(quiet=True)

    @staticmethod
    def lost_count(pipe):
        again = (item_state.read(pipe.gh, 5)[1] or {}).get("again") or {}
        return again.get("lost", 0)

    def rate_limited_go(self, limits, config_=None, **kw):
        """A pipeline whose go, and then the reviews in turn, end without a report as each of
        `limits` says (`Pipeline.rate_limited`: None for a null reset, a time to wait, or
        "no record" for a run that left none); a run past them reports. Returns the pipeline and
        what `again.lost` was whenever a run began."""
        losses, runs = [], itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            losses.append(self.lost_count(pipe))
            limit = limits[n] if (n := next(runs)) < len(limits) else "ok"
            if limit == "ok":
                return done()
            if limit == "no record":
                return {**done(), "unreported": True}
            return {**done(), "unreported": True, "rate_limit": limit}

        pipe = Pipeline(self, config_ or config(**kw), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        return pipe, losses

    def test_a_go_whose_report_a_rate_limit_stopped_pauses_and_reviews_after_the_reset(self):
        # The harness routes a run without `cli`, which sets the Why: do it as `cli` does.
        real_route = route

        def routed(gh, *args, **kwargs):
            decision = real_route(gh, *args, **kwargs)
            if decision.get("resumed"):
                decision["started_by"] = progress.started_by(gh, decision)
            return decision

        with mock.patch("tests.test_scenarios.route", routed):
            pipe, losses = self.rate_limited_go([timedelta(minutes=30)])
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [("plan", 5, "planned"), ("go", 5, "unreported"), ("review", 6, "merged")],
        )
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        [paused] = pipe.gh.comments_matching(5, "GitHub's API rate limit stopped this run")
        self.assertIn("⏸️", paused["body"])
        self.assertIn("`/nexkit review` on #6", paused["body"])
        [go] = [c for c in pipe.gh.run_comments(5) if c["run"].get("command") == "go"]
        self.assertTrue(go["run"]["limited"])
        self.assertEqual(go["run"]["status"], "continued")
        self.assertIn("after GitHub's API rate limit", go["body"])
        self.assertEqual(go["run"]["next"]["command"], "review")
        self.assertIn("resume:githubLimit", go["run"]["next"]["auto"].split(","))
        [review] = [c for c in pipe.gh.run_comments(6) if "resumed" in c["run"].get("kinds", [])]
        self.assertEqual(review["run"]["trigger"], "review (resumed, autopilot)")
        self.assertIn(
            "**Why:** NexKit started it again after GitHub's API rate limit reset", review["body"]
        )
        self.assertNotIn("usage limit", review["body"])
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        self.assertFalse(pipe.gh.comments_matching(6, "a person is needed"))
        for number in (5, 6):
            mentions = [c for c in pipe.gh.comments(number) if "@olivia" in c["body"]]
            # Only the notice of the finished milestone mentions anyone.
            self.assertTrue(all("autopilot-done" in c["body"] for c in mentions))
        self.assertEqual(set(losses), {0})
        self.assertEqual(self.lost_count(pipe), 0)
        pipe.check(quiet=True)

    def test_a_fix_round_whose_report_a_rate_limit_stopped_and_whose_retry_failed_starts_again(
        self,
    ):
        real_route, fixes = route, itertools.count()

        def routed(gh, *args, **kwargs):
            decision = real_route(gh, *args, **kwargs)
            if decision.get("resumed"):
                decision["started_by"] = progress.started_by(gh, decision)
            return decision

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(verdict="request_changes")
            if next(fixes) == 0:
                # The limit stops the first try of `report`, and its retry after the reset
                # fails on a server error: the run ends without a report.
                return {**done(), "unreported": True, "report_stops": True}
            return done()

        with mock.patch("tests.test_scenarios.route", routed):
            pipe = Pipeline(self, config(), script)
            pipe.issue(5)
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            # The go ends, and the fix round it starts loses its report.
            while not any(outcome == "unreported" for *_, outcome in pipe.played):
                pipe.drain_one()
            # The item is `checking`, with nothing stored of the round's results.
            self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "checking")
            pipe.drain()
            pipe.later(RATE_LIMITED_FOR + timedelta(minutes=1))
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [
                ("plan", 5, "planned"),
                ("go", 5, "auto_fix"),
                ("fix", 6, "unreported"),
                # The round pushed its commit and stored the checks it waits for: it goes on
                # as a review of that commit, which `route` accepts where it refuses a fix.
                ("review", 6, "merged"),
            ],
        )
        [stopped] = [c for c in pipe.gh.run_comments(6) if c["run"].get("limited")]
        self.assertIn(pauses.PAUSES["githubLimit"].opening, stopped["body"])
        self.assertNotIn("The run ended without a report", stopped["body"])
        self.assertEqual(self.lost_count(pipe), 0)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        pipe.check(quiet=True)

    def test_a_review_a_person_asked_for_whose_report_a_rate_limit_stopped_starts_again(self):
        real_route, reviews = route, itertools.count()

        def routed(gh, *args, **kwargs):
            decision = real_route(gh, *args, **kwargs)
            if decision.get("resumed"):
                decision["started_by"] = progress.started_by(gh, decision)
            return decision

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done()
            if next(reviews) == 0:
                return {**done(), "unreported": True, "report_stops": True}
            return done()

        with mock.patch("tests.test_scenarios.route", routed):
            pipe = Pipeline(
                self,
                config(merge={"auto": False}, fix={"max_auto_rounds": 0}),
                script,
            )
            pipe.issue(5)
            pipe.play()
            self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "ready")

            def command(text, at):
                asked = pipe.gh.human_comment(6, text, at=at)
                event = {
                    "action": "created",
                    "issue": {"number": 6, "pull_request": {}},
                    "comment": asked,
                }
                return self.routed(pipe.gh, pipe.cfg, event)[0]

            pipe.head(6)
            decision = command("/nexkit review", "2026-01-02T00:00:01Z")
            self.assertEqual(decision["action"], "review")
            pipe.carry_out(decision)
            self.assertEqual(pipe.played[-1], ("review", 6, "unreported"))
            self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "checking")
            pipe.drain()
            pipe.later(RATE_LIMITED_FOR + timedelta(minutes=1))
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        # The limit paused the review, and it started again as the person's, after the reset.
        self.assertEqual([(c, n) for c, n, _ in pipe.played[-2:]], [("review", 6)] * 2)
        self.assertEqual(pipe.played[-2][2], "unreported")
        self.assertNotEqual(pipe.played[-1][2], "unreported")
        self.assertEqual(self.lost_count(pipe), 0)
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "ready")
        [stopped] = [c for c in pipe.gh.run_comments(6) if c["run"].get("limited")]
        [paused] = pipe.gh.comments_matching(6, "⏸️")
        self.assertIn(pauses.PAUSES["githubLimit"].opening, paused["body"])
        self.assertNotIn("The run ended without a report", stopped["body"])
        for number in (5, 6):
            for comment in pipe.gh.comments(number):
                self.assertNotIn("while the item is `checking`", comment["body"])
                self.assertNotIn(host.UNFIT_DO, comment["body"])
                self.assertNotIn("a person is needed: read the workflow run", comment["body"])
        decision = command("/nexkit fix Rename it", "2026-01-02T00:00:09Z")
        self.assertEqual((decision["action"], decision.get("reason")), ("fix", None))
        pipe.check(quiet=True)

    def test_a_review_whose_report_a_rate_limit_stopped_beyond_the_wait_resumes_after_the_reset(
        self,
    ):
        real_route, real_pause = route, autopilot.pause_limited

        def routed(gh, *args, **kwargs):
            decision = real_route(gh, *args, **kwargs)
            if decision.get("resumed"):
                decision["started_by"] = progress.started_by(gh, decision)
            return decision

        stored = []

        def paused(gh, cfg, step, *args, **kwargs):
            # What the engine stored when the pause was decided, before the host shows it.
            stored.append((step["pause"], item_state.read(gh, 5)[1]["waits"]))
            return real_pause(gh, cfg, step, *args, **kwargs)

        # The go waits 30 minutes, and then the review's reset is 90 minutes away, beyond the
        # 65 minutes that a record may buy.
        limits = [timedelta(minutes=30), timedelta(minutes=90)]
        with (
            mock.patch("tests.test_scenarios.route", routed),
            mock.patch.object(autopilot, "pause_limited", paused),
        ):
            pipe, losses = self.rate_limited_go(limits)
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [
                ("plan", 5, "planned"),
                ("go", 5, "unreported"),
                ("review", 6, "unreported"),
                ("review", 6, "merged"),
            ],
        )
        self.assertEqual(len(stored), 2)
        record, waits = stored[1]
        self.assertEqual(record["for"], "githubLimit")
        self.assertEqual([w["for"] for w in waits], ["githubLimit"])
        self.assertEqual(waits[0]["until"], record["at"])
        [paused_line] = pipe.gh.comments_matching(6, pauses.PAUSES["githubLimit"].opening)
        self.assertIn("⏸️", paused_line["body"])
        self.assertIn("`/nexkit review`", paused_line["body"])
        # The go's review and the review that the limit stopped each run again as resumed.
        resumed = [c for c in pipe.gh.run_comments(6) if "resumed" in c["run"].get("kinds", [])]
        self.assertEqual(len(resumed), 2)
        for one in resumed:
            self.assertEqual(one["run"]["trigger"], "review (resumed, autopilot)")
            self.assertIn(
                "**Why:** NexKit started it again after GitHub's API rate limit reset", one["body"]
            )
            self.assertNotIn("usage limit", one["body"])
        for number in (5, 6):
            mentions = [c for c in pipe.gh.comments(number) if "@olivia" in c["body"]]
            self.assertTrue(all("autopilot-done" in c["body"] for c in mentions))
        self.assertEqual(set(losses), {0})
        self.assertEqual(self.lost_count(pipe), 0)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        pipe.check(quiet=True)

    def test_every_limit_stops_a_round_that_resumes_by_itself_with_its_rows_texts(self):
        def usage_stop():
            at = autopilot.iso(datetime.now(UTC) + timedelta(minutes=30))
            limit = "You've hit your session limit"
            return {
                "agent": {
                    "status": "paused",
                    "error": f"Claude hit the account's usage limit: {limit}",
                    "limit": limit,
                    "resume_at": at,
                    "reset_known": True,
                    "tokens": TOKENS,
                }
            }

        def github_stop():
            return {**done(), "unreported": True, "rate_limit": timedelta(minutes=30)}

        # How to stop a round at each limit of the table: a row with no entry fails the test.
        stops = {"usageLimit": usage_stop, "githubLimit": github_stop}
        for key in pauses.PAUSES:
            with self.subTest(limit=key):
                self.check_a_limit_resumes(pauses.PAUSES[key], stops[key])

    def check_a_limit_resumes(self, row, stop):
        """The go that `stop` stops at the limit of table row `row` runs again by itself after
        the reset, with the row's paused line, resume note and Why, and mentions no one."""
        real_route, runs = route, itertools.count()

        def routed(gh, *args, **kwargs):
            decision = real_route(gh, *args, **kwargs)
            if decision.get("resumed"):
                decision["started_by"] = progress.started_by(gh, decision)
            return decision

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return stop() if next(runs) == 0 else done()

        with mock.patch("tests.test_scenarios.route", routed):
            pipe = Pipeline(self, config(), script)
            pipe.issue(5)
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        self.assertEqual(pipe.gh.issues[5]["state"], "closed", pipe.played)
        [paused_line] = [c for c in pipe.gh.comments_matching(5, row.opening) if "⏸️" in c["body"]]
        self.assertIn("A new command here replaces this.", paused_line["body"])
        [continued] = [c for c in pipe.gh.run_comments(5) if c["run"].get("status") == "continued"]
        self.assertIn(f"after {row.name}.", continued["body"])
        [resumed] = [
            c
            for n in (5, 6)
            for c in pipe.gh.run_comments(n)
            if "resumed" in c["run"].get("kinds", [])
        ]
        self.assertIn(progress.KIND_REASONS["resumed"].format(limit=row.name), resumed["body"])
        for number in (5, 6):
            mentions = [c for c in pipe.gh.comments(number) if "@olivia" in c["body"]]
            self.assertTrue(all("autopilot-done" in c["body"] for c in mentions))

    def test_a_rate_limit_with_no_reset_resumes_after_the_retry_minutes(self):
        pipe, _ = self.rate_limited_go([None])
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [("plan", 5, "planned"), ("go", 5, "unreported"), ("review", 6, "merged")],
        )
        [paused] = pipe.gh.comments_matching(5, "NexKit could not read when it resets")
        self.assertIn("⏸️", paused["body"])
        # The pipeline moved on by the 60 minutes of `usage_limit.retry_minutes`, not earlier.
        self.assertGreaterEqual(pipe.elapsed, timedelta(minutes=60))
        self.assertLess(pipe.elapsed, timedelta(minutes=70))
        self.assertEqual(self.lost_count(pipe), 0)
        pipe.check(quiet=True)

    def test_two_rate_limits_in_a_row_with_no_reset_each_wait_and_run_again(self):
        # Under a frozen clock both stops fall in one second. The second stop would get the first
        # one's reset, and the engine would ignore its event, unless `later` moves the clock on.
        with support.frozen_clock(datetime(2026, 12, 17, 12, tzinfo=UTC)):
            pipe, losses = self.rate_limited_go([None, None])
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [
                ("plan", 5, "planned"),
                ("go", 5, "unreported"),
                ("review", 6, "unreported"),
                ("review", 6, "merged"),
            ],
        )
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        paused = [
            c
            for n in (5, 6)
            for c in pipe.gh.comments_matching(n, "NexKit could not read when it resets")
        ]
        self.assertEqual(len(paused), 2)
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))
            mentions = [c for c in pipe.gh.comments(number) if "@" in c["body"]]
            self.assertTrue(all("autopilot-done" in c["body"] for c in mentions))
        self.assertEqual(set(losses), {0})
        self.assertEqual(self.lost_count(pipe), 0)
        pipe.check(quiet=True)

    def test_time_that_later_lets_pass_moves_the_clock_that_nexkit_reads(self):
        with support.frozen_clock(datetime(2026, 12, 17, 12, tzinfo=UTC)):
            pipe = Pipeline(self, config(), lambda pipe, inputs: done())
            before = github._now()
            pipe.later(timedelta(minutes=5))
            self.assertGreater(github._now(), before)

    def test_a_third_rate_limited_run_in_a_row_is_a_lost_run(self):
        limit = timedelta(minutes=30)
        pipe, losses = self.rate_limited_go([limit, limit, limit])
        played = [(c, n, o) for c, n, o in pipe.played]
        self.assertEqual(
            played[:4],
            [
                ("plan", 5, "planned"),
                ("go", 5, "unreported"),
                ("review", 6, "unreported"),
                ("review", 6, "unreported"),
            ],
        )
        # The go and the first review waited for the limit; the second review is a lost run.
        limited = [c for n in (5, 6) for c in pipe.gh.run_comments(n) if c["run"].get("limited")]
        self.assertEqual(len(limited), 2)
        [lost] = [c for c in pipe.gh.run_comments(6) if c["run"].get("outcome") == "lost"]
        self.assertNotIn("limited", lost["run"])
        # No wait counted a loss, and the third run's loss did, as the run that follows began.
        self.assertEqual(losses, [0, 0, 0, 1])
        self.assertEqual(played[4], ("review", 6, "merged"))
        pipe.check(quiet=True)

    def test_a_sweep_starts_no_command_while_few_calls_are_left_and_starts_it_after_the_reset(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        reset = datetime.now(UTC) + timedelta(minutes=30)
        pipe.gh.rate = (autopilot.ROUND_CALLS - 1, reset)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        # The sweep holds back its starts and starts the run that waits for the reset, which
        # starts the next sweep: no request of a `schedule` run, nor any other, comes between.
        pipe.drain()
        commands = [d["inputs"]["command"] for d in pipe.gh.dispatches]
        self.assertEqual(commands[:3], ["autopilot", "resume", "autopilot"])
        self.assertEqual(pipe.gh.dispatches[1]["inputs"]["number"], "resume")
        self.assertRegex(pipe.gh.dispatches[1]["inputs"]["note"], r"calls \d{4}-\d\d-\d\dT")
        self.assertEqual(pipe.waits, [["autopilot"]])
        self.assertEqual([(c, n) for c, n, _ in pipe.played][:1], [("plan", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        # Nothing was written for the wait itself: the first comment came after the reset.
        self.assertGreaterEqual(pipe.elapsed, timedelta(minutes=30))
        pipe.check(quiet=True)

    def test_two_sweeps_that_hold_back_before_the_same_reset_start_one_sweep_after_it(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        reset = datetime.now(UTC) + timedelta(minutes=30)
        pipe.gh.rate = (autopilot.ROUND_CALLS - 1, reset)
        routed = []
        real = route

        def seen(gh, event_name, event, inputs=None, **kwargs):
            decision = real(gh, event_name, event, inputs, **kwargs)
            if (inputs or {}).get("command") == "resume":
                routed.append(decision)
            return decision

        with mock.patch(f"{__name__}.route", seen):
            pipe.sweep()
            pipe.sweep()
            pipe.drain()
        commands = [d["inputs"]["command"] for d in pipe.gh.dispatches]
        self.assertEqual(commands.count("resume"), 2)
        # The first run waits for the reset. The second starts after it, so it neither waits
        # nor starts a sweep.
        self.assertEqual(["calls" in decision for decision in routed], [True, False])
        self.assertEqual(pipe.waits, [["autopilot"], []])
        self.assertEqual([(c, n) for c, n, _ in pipe.played][:1], [("plan", 5)])
        self.assertEqual([c for c, n, _ in pipe.played if (c, n) == ("plan", 5)], ["plan"])
        pipe.check(quiet=True)

    def test_a_persons_command_runs_while_no_calls_are_left(self):
        pipe = Pipeline(self, config(), lambda pipe, inputs: plan())
        pipe.issue(5)
        pipe.gh.rate = (0, datetime.now(UTC) + timedelta(minutes=30))
        asked = pipe.gh.human_comment(5, "/nexkit plan", login="olivia", at="2026-01-02T00:00:02Z")
        event = {"action": "created", "issue": {"number": 5}, "comment": asked}
        decision, _ = self.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual(decision["action"], "plan")
        # The run of the command, as the dispatch of a person's command starts it.
        pipe.gh.dispatch("nexkit.yml", "main", {"command": "plan", "number": "5", "auto": "false"})
        pipe.gh.dispatches[-1]["run_id"] = 99
        pipe.gh.runs[99] = {"status": "queued"}
        pipe.drain()
        self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5)])

    def test_a_run_without_a_report_and_a_record_is_a_lost_run_not_a_pause(self):
        pipe, _ = self.rate_limited_go(["no record"])
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [("plan", 5, "planned"), ("go", 5, "unreported"), ("review", 6, "merged")],
        )
        self.assertFalse(pipe.gh.comments_matching(5, "rate limit"))
        for number in (5, 6):
            self.assertFalse([c for c in pipe.gh.run_comments(number) if c["run"].get("limited")])
        [go] = [c for c in pipe.gh.run_comments(5) if c["run"].get("command") == "go"]
        self.assertEqual(go["run"]["outcome"], "lost")
        pipe.check(quiet=True)

    def test_a_record_is_ignored_while_usage_limit_resume_is_off(self):
        cfg = config(usage_limit={"resume": False})
        pipe, _ = self.rate_limited_go([timedelta(minutes=30)], config_=cfg)
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [("plan", 5, "planned"), ("go", 5, "unreported"), ("review", 6, "merged")],
        )
        self.assertFalse(pipe.gh.comments_matching(5, "rate limit"))
        for number in (5, 6):
            self.assertFalse([c for c in pipe.gh.run_comments(number) if c["run"].get("limited")])
            self.assertFalse(
                [c for c in pipe.gh.run_comments(number) if c["run"].get("status") == "paused"]
            )
        pipe.check(quiet=True)

    def test_a_go_that_lost_its_report_before_any_pull_request_starts_once_more_only(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else "stall_after_agent"

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [("plan", 5, "planned"), ("go", 5, "unreported"), ("go", 5, "unreported")],
        )
        self.assertTrue(pipe.gh.comments_matching(5, "after autopilot started it once more"))
        pipe.check(quiet=True)

    def test_a_start_that_route_refused_twice_waits_with_the_refusal(self):
        text = "Pull request #9 is already open for this issue."

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else {"refused": text}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual([(c, n) for c, n, _ in pipe.played if c == "go"], [("go", 5), ("go", 5)])
        [step] = [s for s in autopilot.preview(pipe.gh, pipe.cfg)[1] if s["number"] == 5]
        self.assertEqual(step["state"], "waits")
        self.assertIn(text, step["reason"])
        self.assertNotIn("did not run", step["reason"])
        self.assertTrue(step["reason"].startswith(autopilot.REFUSED_START_DO), step["reason"])
        self.assertNotIn("githubstatus", step["reason"])
        pipe.check(quiet=True)

    def test_a_run_that_ends_without_a_report_moves_on_at_its_own_end(self):
        stalls = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "go":
                return "stall" if next(stalls) < 1 else done()
            return plan()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()  # no time passes, and no hourly schedule
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [("plan", 5, "planned"), ("go", 5, "stall"), ("go", 5, "merged")],
        )
        [_, stalled, _] = [run for _, run in run_comments(pipe.gh.comments(5)) if "command" in run]
        self.assertEqual((stalled["status"], stalled["outcome"]), ("failure", "lost"))
        pipe.check(quiet=True)

    def test_a_merge_that_waits_for_required_checks_merges_when_they_pass(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        # The rules require `e2e`, which has not reported yet; it passes before the sweep.
        pipe.gh.required = {"e2e"}
        pipe.gh.merge_error = [GitHubError(405, 'Required status check "e2e" is expected.')]
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_required_check_that_fails_while_a_merge_waits_gets_a_fix_round(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.merge_error = [
            GitHubError(405, 'Required status check "e2e" is expected.'),
            GitHubError(405, 'Required status check "e2e" is failing.'),
        ]
        # The rules require `e2e`, which has not reported at the first try of the merge and
        # has failed at the second.
        pipe.gh.required = {"e2e"}
        merge, tries = pipe.gh.merge, []

        def merged(number, sha, method="squash"):
            tries.append(sha)
            if len(tries) == 2:
                pipe.gh.commit_checks[sha] = [{"id": 9, "name": "e2e", "conclusion": "failure"}]
            return merge(number, sha, method)

        pipe.gh.merge = merged
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual([outcome for *_, outcome in pipe.played[1:]], ["merge_waiting", "merged"])
        rounds = [run for _, run in run_comments(pipe.gh.comments(6))]
        self.assertEqual(rounds[0]["outcome"], "auto_fix")
        self.assertEqual(counted(pipe.gh, 5), 1)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_a_state_comment_that_someone_else_changed_waits_for_a_person(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.required = {"e2e"}
        pipe.gh.merge_error = GitHubError(405, 'Required status check "e2e" is expected.')
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual([outcome for *_, outcome in pipe.played], ["planned", "merge_waiting"])
        # Someone else rewrites the pull request's state, so that it reads as fresh, and its
        # required check fails: merging or a fix round would follow from that state.
        [state_comment] = pipe.gh.comments_matching(6, "nexkit:state")
        self.assertEqual(counted(pipe.gh, 5), 0)
        state_comment["body"] = state_comment["body"].replace(
            STATE_PREFIX, "Edited by hand.\n\n" + STATE_PREFIX
        )
        state_comment["editors"] = [BOT_LOGIN, "mallory"]
        pipe.gh.merge_error = GitHubError(405, 'Required status check "e2e" is failing.')
        sha = pipe.gh.pulls[6]["head"]["sha"]
        pipe.gh.commit_checks[sha] = [{"id": 9, "name": "e2e", "conclusion": "failure"}]
        started = len(pipe.gh.dispatches)
        for _ in range(3):
            pipe.later(timedelta(hours=7))
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual([command for command, *_ in pipe.played], ["plan", "go"])
        commands = [d["inputs"]["command"] for d in pipe.gh.dispatches[started:]]
        self.assertEqual([c for c in commands if c != "step"], ["autopilot"] * 3)
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        [mention] = [c for n in (5, 6) for c in pipe.gh.comments_matching(n, "a person is needed")]
        self.assertIn("`@mallory` changed a comment of NexKit's", mention["body"])
        # The status lists it with its reason.
        needs = collect(pipe.gh, pipe.cfg, workers=1)["needs_person"]
        self.assertTrue(any(autopilot.CHANGED_ENTRY in item["reason"] for item in needs), needs)
        # Deleting the comment hands the pull request back to autopilot.
        pipe.gh.issue_comments[6].remove(state_comment)
        pipe.later(timedelta(hours=7))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        needs = collect(pipe.gh, pipe.cfg, workers=1)["needs_person"]
        self.assertFalse(any(autopilot.CHANGED_ENTRY in item["reason"] for item in needs), needs)

    def test_a_new_commit_while_a_merge_waits_is_reviewed_and_merged(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.gh.required = {"e2e"}
        pipe.gh.merge_error = GitHubError(405, 'Required status check "e2e" is expected.')
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual([outcome for *_, outcome in pipe.played], ["planned", "merge_waiting"])
        # A person pushes to the branch, and the checks of the new commit pass.
        pipe.head(6)
        pipe.gh.merge_error = None
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("review", 6)])
        self.assertEqual(pipe.played[-1][2], "merged")
        self.assertEqual(pipe.gh.merged[0][1], pipe.gh.pulls[6]["head"]["sha"])
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_a_merge_waiting_on_a_branch_behind_its_base_is_updated_and_merged(self):
        expected = "Repository rule violations found\n\n2 of 2 required status checks are expected."

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done()
            # The review that the update started: its change is the approved one.
            return {"checks": done()["checks"]}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        # The rules require `e2e` and `lint`, which have not reported yet.
        pipe.gh.required = {"e2e", "lint"}
        pipe.gh.merge_error = GitHubError(405, expected)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual([outcome for *_, outcome in pipe.played], ["planned", "merge_waiting"])
        # `main` moves, and branch protection wants the branch up to date: the checks that
        # passed on its head stay "expected". Hours later, the next sweep updates it.
        pipe.gh.pulls[6]["mergeable_state"] = "behind"
        pipe.gh.merge_error = [GitHubError(405, expected)]
        pipe.later(timedelta(hours=7))
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("review", 6)])
        self.assertEqual(pipe.played[-1][2], "merged")
        self.assertEqual(len(pipe.gh.updated), 1)
        self.assertEqual(pipe.gh.merged[0][1], "e" * 40)
        self.assertEqual(pipe.reviews, 1)
        rounds = [run["outcome"] for _, run in run_comments(pipe.gh.comments(6))]
        self.assertIn("branch_updated", rounds)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_a_base_branch_move_waits_for_the_implement_round(self):
        pushed = []

        def move_base(pipe, pull):
            # A person merges into `main` while the round reviews; the pull request now
            # conflicts, and the push starts NexKit's conflict check.
            pipe.gh.branches["main"] = "e" * 40
            pipe.gh.pulls[pull]["mergeable"] = False
            pipe.gh.merge_error = [GitHubError(405, "Pull Request is not mergeable")]
            event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
            before = len(pipe.gh.dispatches)
            maintain(
                pipe.gh, route(pipe.gh, "push", event), pipe.cfg, workflow="nexkit.yml", ref="main"
            )
            pushed.append(pipe.gh.dispatches[before:])

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return {**done(), "meanwhile": move_base}
            # The conflict round merges `main`.
            pipe.gh.pulls[int(inputs["number"])]["mergeable"] = True
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        # The push started nothing while the implement round ran; its refused merge started
        # the conflict round, which merged.
        self.assertEqual(pushed, [[]])
        self.assertEqual([outcome for *_, outcome in pipe.played[1:]], ["conflict_fix", "merged"])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_a_base_branch_move_during_a_round_that_fails_leaves_the_conflict_to_a_person(self):
        pushed = []

        def move_base(pipe, pull):
            # A merge into `main` while the automatic fix round runs: the pull request now
            # conflicts, and the check that the merge starts holds the conflict round back.
            pipe.gh.branches["main"] = "e" * 40
            pipe.gh.pulls[pull]["mergeable"] = False
            event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
            before = len(pipe.gh.dispatches)
            maintain(
                pipe.gh, route(pipe.gh, "push", event), pipe.cfg, workflow="nexkit.yml", ref="main"
            )
            pushed.append(pipe.gh.dispatches[before:])

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(checks=False)
            if inputs["auto"] == "conflicts":
                # The conflict round merges `main`.
                pipe.gh.pulls[int(inputs["number"])]["mergeable"] = True
                return done()
            # The automatic fix round stops on an error, without trying a merge.
            return {**error(), "meanwhile": move_base}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()  # no time passes, and no hourly schedule
        self.assertEqual(pushed, [[]])
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [
                ("plan", 5, "planned"),
                ("go", 5, "auto_fix"),
                ("fix", 6, "agent_error"),
            ],
        )
        # The round failed: the engine leaves the item to a person, and an agent's error is
        # never retried by a conflict round (D15).
        conflict_rounds = [d for d in pipe.gh.dispatches if d["inputs"].get("auto") == "conflicts"]
        self.assertEqual(conflict_rounds, [])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        pipe.check(quiet=True)

    def test_a_merge_refused_because_the_head_moved_reviews_the_new_head(self):
        def push(pipe, pull):
            # A person pushes to the branch after `report` read its head, the moment before the
            # merge: only the merge, which names the sha it takes, notices it.
            merge = pipe.gh.merge

            def pushing(number, sha, method="squash"):
                pipe.gh.merge = merge
                pipe.head(pull)
                raise GitHubError(409, "Head branch was modified.")

            pipe.gh.merge = pushing

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return {**done(), "meanwhile": push}
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("review", 6)])
        self.assertEqual([outcome for *_, outcome in pipe.played[1:]], ["head_moved", "merged"])
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def behind(self, pipe, pull):
        """Branch protection wants the branch up to date with `main`, which moved while the
        round reviewed: GitHub reports it as behind and refuses the merge, and NexKit merges
        `main` into it."""
        pipe.gh.pulls[pull]["mergeable_state"] = "behind"
        pipe.gh.merge_error = [
            GitHubError(405, "Head branch is out of date. Review and try again.")
        ]

    def test_a_clean_update_from_the_base_keeps_the_approval_and_merges_after_its_checks(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return {**done(), "meanwhile": self.behind}
            # The review that the update started: its change is the approved one.
            return {"checks": done()["checks"]}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("review", 6)])
        self.assertEqual([o for *_, o in pipe.played[1:]], ["branch_updated", "merged"])
        # One review agent ran, for the implement round; the new head merged without one.
        self.assertEqual(pipe.reviews, 1)
        self.assertEqual(pipe.gh.merged[0][1], "e" * 40)
        self.assertEqual(len(pipe.gh.created_reviews), 1)
        last = list(run_comments(pipe.gh.comments(6)))[-1]
        self.assertEqual(last[1]["carried"], pipe.gh.updated[0][1])
        self.assertIn("carried over, so no review agent ran", last[0]["body"])
        review_status = [s for s in pipe.gh.statuses if s["sha"] == "e" * 40]
        self.assertIn("carried over", review_status[-1]["description"])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_a_check_whose_paths_the_update_did_not_change_gets_no_runner(self):
        unit, integration = "make unit", "scripts/integration.sh"

        def result(name, run):
            return {"name": name, "run": run, "exit_code": 0, "passed": True, "output": ""}

        def play(paths):
            def behind(pipe, pull):
                # `main` moved with commits that touch `paths` only.
                self.behind(pipe, pull)
                head = pipe.gh.pulls[pull]["head"]["sha"]
                files = [{"filename": path} for path in paths]
                pipe.gh.compares[(head, "e" * 40)] = {"status": "ahead", "files": files}

            both = [result("unit", unit), result("integration", integration)]

            def script(pipe, inputs):
                if inputs["command"] == "plan":
                    return plan()
                if inputs["command"] == "go":
                    return {**done(), "checks": both, "meanwhile": behind}
                return {"checks": both}

            cfg = config(
                parallel_checks=True,
                checks=[
                    {"name": "unit", "run": unit},
                    {"name": "integration", "run": integration, "unaffected_by": ["docs/**"]},
                ],
            )
            pipe = Pipeline(self, cfg, script)
            decisions, stages = [], pipe.stages

            def recorded(decision, outcome, artifacts):
                # Only the check jobs of the matrix run and leave results.
                decisions.append(decision)
                matrix = check_matrix(cfg, decision.get("skipped_checks"))["include"]
                jobs = {entry["group"] for entry in matrix}
                if "checks" in outcome:
                    outcome["checks"] = [r for r in outcome["checks"] if r["name"] in jobs]
                return stages(decision, outcome, artifacts)

            pipe.stages = recorded
            pipe.issue(5)
            self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("review", 6)])
            self.assertEqual([o for *_, o in pipe.played[1:]], ["branch_updated", "merged"])
            rounds = [run for _, run in run_comments(pipe.gh.comments(6)) if "round" in run]
            return pipe, decisions[-1], rounds

        pipe, review, (go, update) = play(["docs/setup.md", "docs/img/flow.png"])
        self.assertEqual(review["skipped_checks"], [{"name": "integration", "since": go["head"]}])
        matrix = check_matrix(pipe.cfg, review["skipped_checks"])["include"]
        self.assertEqual([entry["group"] for entry in matrix], ["unit"])
        # The round passes on the other check, and records the skipped one on its head.
        self.assertEqual((update["head"], update["checks"]), ("e" * 40, "passed"))
        self.assertEqual(
            update["passed"],
            {"unit": check_fingerprint(unit), "integration": check_fingerprint(integration)},
        )
        self.assertEqual(update["setup"], go["setup"])
        last = list(run_comments(pipe.gh.comments(6)))[-1][0]["body"]
        line = f"`integration` skipped: no path it reads changed since `{go['head'][:7]}`."
        self.assertIn(line, last)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

        # A path the check reads: it runs in its own job.
        pipe, review, (_, update) = play(["docs/setup.md", "src/api.py"])
        self.assertNotIn("skipped_checks", review)
        self.assertEqual(len(check_matrix(pipe.cfg)["include"]), 2)
        self.assertEqual(update["checks"], "passed")

    def test_an_update_that_changes_the_change_or_conflicts_is_reviewed_again(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return {**done(), "meanwhile": self.behind}
            # The merge commit changed the pull request's own change.
            return {**done(), "changed": True}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("review", 6)])
        self.assertEqual([o for *_, o in pipe.played[1:]], ["branch_updated", "merged"])
        self.assertEqual(pipe.reviews, 2)
        last = list(run_comments(pipe.gh.comments(6)))[-1][0]["body"]
        self.assertIn("The AI review ran again rather than carry over the approval", last)

        def conflicting(pipe, pull):
            # `main` moved and now conflicts: a conflict round merges it, then reviews.
            pipe.gh.pulls[pull]["mergeable"] = False
            pipe.gh.merge_error = [GitHubError(405, "Head branch is out of date.")]

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return {**done(), "meanwhile": conflicting}
            pipe.gh.pulls[int(inputs["number"])]["mergeable"] = True
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual([o for *_, o in pipe.played[1:]], ["conflict_fix", "merged"])
        self.assertEqual(pipe.reviews, 2)
        self.assertFalse(pipe.gh.updated)

    def test_failing_checks_after_a_clean_update_start_a_counted_fix_round(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return {**done(), "meanwhile": self.behind}
            if inputs["command"] == "review":
                # The approval carries over, but `main`'s change breaks the checks.
                return {"checks": done(checks=False)["checks"]}
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("review", 6), ("fix", 6)])
        self.assertEqual([o for *_, o in pipe.played[1:]], ["branch_updated", "auto_fix", "merged"])
        # The implement round's review and the fix round's; none for the update.
        self.assertEqual(pipe.reviews, 2)
        self.assertEqual(counted(pipe.gh, 5), 1)
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_a_base_branch_that_moves_during_the_implement_round_is_merged_before_checks(self):
        def moved(pipe):
            # Another pull request merges into `main` while the agent works.
            pipe.gh.branches["main"] = "e" * 40

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return {**done(), "working": moved}

        def play(catch_up):
            pipe = Pipeline(self, config(), script)
            pipe.gh.strict = True
            pipe.catch_up = catch_up
            pipe.issue(5)
            return pipe, pipe.play()

        pipe, played = play(True)
        # `publish` merged the new tip after the round's commit, so the round's checks count
        # and it merges at once: no update of the branch and no second round.
        self.assertEqual(played, [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "merged")
        self.assertEqual(pipe.gh.updated, [])
        rounds = [run for _, run in run_comments(pipe.gh.comments(6)) if "round" in run]
        self.assertEqual([run["outcome"] for run in rounds], ["merged"])
        self.assertTrue(pipe.gh.comments_matching(6, "Merged `main` (`eeeeeee`) after this round"))
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

        # Before: the round checked a head behind `main`, whose merge GitHub refused, and a
        # second round ran every check again.
        pipe, played = play(False)
        self.assertEqual(played, [("plan", 5), ("go", 5), ("review", 6)])
        self.assertEqual([o for *_, o in pipe.played[1:]], ["branch_updated", "merged"])

    def test_a_head_that_conflicts_with_a_moved_base_goes_straight_to_its_conflict_round(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                # `main` moved while the agent worked, and its tip conflicts with the
                # round's commit, which `publish` finds with git.
                moved = {"working": lambda pipe: pipe.gh.branches.update(main="e" * 40)}
                return {**done(), **moved, "publish": {"conflicts": ["app.py"]}}
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.gh.strict = True
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual([o for *_, o in pipe.played[1:]], ["conflict_fix", "merged"])
        # The implement round ran neither checks nor review; the conflict round ran both.
        self.assertEqual(pipe.reviews, 1)
        first, second = [run for _, run in run_comments(pipe.gh.comments(6)) if "round" in run]
        self.assertEqual((first["checks"], first["verdict"]), ("not run", "not run"))
        self.assertTrue(second["conflicts"])
        self.assertEqual(counted(pipe.gh, 5), 0)
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_rounds_in_their_checks_stop_when_the_base_branch_moves_and_one_round_follows(self):
        moves = itertools.count(1)
        seen = set()

        def merged_elsewhere(conflicting):
            def checking(pipe, pull):
                # Another pull request merges into `main` while this round runs its checks,
                # once per pull request; the push starts NexKit's check.
                if pull in seen:
                    return
                seen.add(pull)
                tip = f"{0xE0 + next(moves):040x}"
                pipe.gh.branches["main"] = tip
                head = pipe.gh.pulls[pull]["head"]["sha"]
                pipe.gh.compares[(tip, head)] = {"behind_by": 1}
                pipe.gh.pulls[pull]["mergeable_state"] = "behind"
                if conflicting:
                    pipe.gh.pulls[pull]["mergeable"] = False
                event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
                decision = route(pipe.gh, "push", event)
                maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")

            return checking

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            number = int(inputs["number"])
            if inputs["command"] == "go" and number == 5:
                # Its checks fail, and its automatic fix round is the one stopped.
                return done(checks=False)
            if inputs["command"] == "go":
                # `#7`'s head conflicts once `main` moves.
                return {**done(), "checking": merged_elsewhere(conflicting=number == 7)}
            if inputs["auto"] == "conflicts":
                pipe.gh.pulls[number]["mergeable"] = True
                pipe.gh.pulls[number].pop("mergeable_state", None)
            return {**done(), "checking": merged_elsewhere(conflicting=False)}

        pipe = Pipeline(self, config(), script)
        pipe.gh.strict = True
        for number in (5, 6, 7):
            pipe.issue(number)
        pipe.play()
        stopped = [(c, n) for c, n, o in pipe.played if o == "superseded"]
        self.assertEqual(sorted(stopped), [("fix", 8), ("go", 6), ("go", 7)], pipe.played)
        # No round was started twice, which `route` would have refused.
        self.assertFalse([run for run in pipe.played if "nothing to add" in run[2]], pipe.played)
        for pull in [p["number"] for p in pipe.gh.pulls.values()]:
            rounds = [run for _, run in run_comments(pipe.gh.comments(pull)) if "round" in run]
            stopped = [i for i, run in enumerate(rounds) if run["outcome"] == "superseded"]
            self.assertEqual(len(stopped), 1, f"#{pull}: {rounds}")
            # Exactly one round follows each: an update with a review, or a conflict round.
            follow = rounds[stopped[0] + 1 :]
            self.assertTrue(follow, f"#{pull}")
            self.assertIn(follow[0]["trigger"].split(" ")[0], ("review", "fix"))
            # It shows as stopped by NexKit, not as a run a person cancelled.
            self.assertEqual(rounds[stopped[0]]["status"], "success")
        self.assertEqual({number for number, *_ in pipe.gh.merged}, set(pipe.gh.pulls))
        self.assertEqual(sorted(pipe.gh.cancelled), sorted(set(pipe.gh.cancelled)))
        # The automatic fix round that NexKit stopped gave its round back.
        used = [
            counted(pipe.gh, issue_from_branch(p["head"]["ref"])) for p in pipe.gh.pulls.values()
        ]
        self.assertEqual(used, [0, 0, 0])
        for number in (5, 6, 7):
            self.assertEqual(pipe.gh.issues[number]["state"], "closed")
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_the_number_of_an_automatic_fix_round_is_the_engine_s_count_after_a_stopped_round(self):
        fixes = []

        def moved(pipe, pull):
            # Another pull request merges into `main` while the second fix round runs its checks.
            tip = "e" * 40
            pipe.gh.branches["main"] = tip
            head = pipe.gh.pulls[pull]["head"]["sha"]
            pipe.gh.compares[(tip, head)] = {"behind_by": 1}
            pipe.gh.pulls[pull]["mergeable_state"] = "behind"
            event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
            decision = route(pipe.gh, "push", event)
            maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(checks=False)
            if inputs["command"] == "review":
                # The update's review: the approval carries over, but the checks fail.
                return {"checks": done(checks=False)["checks"]}
            fixes.append(inputs)
            if len(fixes) == 1:
                return done(checks=False)
            return {**done(), "checking": moved} if len(fixes) == 2 else done()

        pipe = Pipeline(self, config(fix={"max_auto_rounds": 3}), script)
        pipe.gh.strict = True
        pipe.issue(5)
        pipe.play()
        outcomes = [outcome for *_, outcome in pipe.played[1:]]
        self.assertEqual(outcomes, ["auto_fix", "auto_fix", "superseded", "auto_fix", "merged"])
        # Each round's comment shows the engine's count after its answer: the stopped round gave
        # its count back, so the round after it has the second number again.
        bodies = " ".join(c["body"] for c in pipe.gh.comments(6))
        said = re.findall(r"Starting automatic fix round (\d+) of 3", bodies)
        self.assertEqual(said, ["1", "2", "2"])
        self.assertEqual(counted(pipe.gh, 5), 2)

    def test_a_round_in_its_review_stops_when_the_base_branch_moves_and_one_round_follows(self):
        fixes = []

        def moved(pipe, pull):
            # Another pull request merges into `main` while the second fix round runs its review.
            tip = "e" * 40
            pipe.gh.branches["main"] = tip
            head = pipe.gh.pulls[pull]["head"]["sha"]
            pipe.gh.compares[(tip, head)] = {"behind_by": 1}
            pipe.gh.pulls[pull]["mergeable_state"] = "behind"
            event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
            decision = route(pipe.gh, "push", event)
            maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(checks=False)
            if inputs["command"] == "review":
                # The update's review: the approval carries over, but the checks fail.
                return {"checks": done(checks=False)["checks"]}
            fixes.append(inputs)
            if len(fixes) == 1:
                return done(checks=False)
            return {**done(), "reviewing": moved} if len(fixes) == 2 else done()

        pipe = Pipeline(self, config(fix={"max_auto_rounds": 3}), script)
        pipe.gh.strict = True
        pipe.issue(5)
        pipe.play()
        outcomes = [outcome for *_, outcome in pipe.played[1:]]
        self.assertEqual(outcomes, ["auto_fix", "auto_fix", "superseded", "auto_fix", "merged"])
        # The stopped round's review was never published.
        [stopped] = [r for r in pipe.gh.run_comments(6) if r["run"].get("outcome") == "superseded"]
        self.assertEqual(stopped["run"]["verdict"], "not run")
        self.assertIn("NexKit stopped this round:", stopped["body"])
        self.assertNotIn("this round's checks", stopped["body"])
        # Its count was given back: the round after it has the second number again.
        bodies = " ".join(c["body"] for c in pipe.gh.comments(6))
        said = re.findall(r"Starting automatic fix round (\d+) of 3", bodies)
        self.assertEqual(said, ["1", "2", "2"])
        self.assertEqual(counted(pipe.gh, 5), 2)

    def pushed_during(self, stage, asks):
        """A scenario of a person's pull request whose branch gets a new commit while its first
        review runs its `stage` (`checking` or `reviewing`). The hook is only the push and, when
        `asks`, the writer's `/nexkit review` after it: it routes no event, runs no `maintain` and
        cancels nothing, since the round notices the push itself, when `report` reads the head.
        A push during the checks stops the round before its review agent starts, so the round
        records no review tokens. Gives (pipe, the first head, [the new head, and the writer's
        comment when `asks`], the tokens that the stopped round records)."""
        pushed = []

        def hook(pipe, pull):
            if pushed:
                return
            pushed.append(pipe.head(pull))
            if asks:
                pushed.append(pipe.gh.human_comment(pull, "/nexkit review"))

        pipe = Pipeline(self, config(), lambda pipe, inputs: {**done(), stage: hook})
        pull = self.persons_pull_request(pipe)
        first = pull["head"]["sha"]
        pipe.play()
        self.assertEqual(pipe.played[0], ("review", 9, "superseded"))
        spent = add_tokens(TOKENS if stage == "reviewing" else ZERO_TOKENS)
        return pipe, first, pushed, spent

    def check_the_stopped_round(self, pipe, first, new, spent):
        """What every stopped round shows: it is `superseded` with its checks and review `not run`,
        the tokens of the agents that ran (`spent`), and the error status on the old head. Its
        comment names the new head and mentions nobody. No review of the old head was published,
        and nothing was cancelled. Gives the round's comment."""
        self.assertEqual(pipe.gh.cancelled, [])
        [stopped] = [r for r in pipe.gh.run_comments(9) if r["run"].get("outcome") == "superseded"]
        run = stopped["run"]
        self.assertEqual(
            (run["status"], run["checks"], run["verdict"]), ("success", "not run", "not run")
        )
        self.assertEqual(run["head"], first)
        # A push during the review comes after its agent started, so its tokens are the round's. A
        # push during the checks leaves the review job no agent to run.
        self.assertEqual(run["tokens"], spent)
        self.assertIn(
            f"NexKit stopped this round: the branch moved to `{new[:7]}`", stopped["body"]
        )
        self.assertNotIn("@", stopped["body"])
        self.assertEqual([r for r in pipe.gh.created_reviews if r["commit_id"] == first], [])
        errors = [
            (s["sha"], s["context"], s["description"])
            for s in pipe.gh.statuses
            if s["state"] == "error"
        ]
        self.assertEqual(
            sorted(errors),
            sorted(
                (first, c, "Stopped: the branch moved") for c in ("nexkit/checks", "nexkit/review")
            ),
        )
        return stopped

    def check_the_stopped_round_and_its_next_round(self, pipe, first, pushed, spent):
        """What both pushes show when the writer asks for the review: the first round is stopped,
        NexKit sent no review of its own, and the writer's command reviews the new head."""
        new, asked = pushed
        stopped = self.check_the_stopped_round(pipe, first, new, spent)
        self.assertIn(f"the branch moved to `{new[:7]}`, and round 2 reviews it.", stopped["body"])
        # NexKit sent no review of its own: the writer's command carries on.
        self.assertEqual(
            [
                d["inputs"]["command"]
                for d in pipe.gh.dispatches
                if d["inputs"]["command"] == "review"
            ],
            ["review"],
        )
        self.assertNotIn("next", stopped["run"])
        event = {"action": "created", "issue": {"number": 9, "pull_request": {}}, "comment": asked}
        decision, _ = routed(pipe.gh, pipe.cfg, event)
        self.assertEqual((decision["action"], decision["head"]), ("review", new))
        # A push during the checks leaves the old head no review agent. One during the review does
        # not: its agent had started.
        during_review = spent == add_tokens(TOKENS)
        self.assertEqual(
            (pipe.played, pipe.reviews), ([("review", 9, "superseded")], int(during_review))
        )
        pipe.script = lambda pipe, inputs: done()
        pipe.carry_out(decision)
        self.assertEqual(pipe.played[-1], ("review", 9, "person_reviewed"))
        self.assertEqual(pipe.reviews, 1 + int(during_review))
        self.assertEqual([r["commit_id"] for r in pipe.gh.created_reviews if r["pr"] == 9], [new])
        states = {
            s["context"]: s["state"]
            for s in pipe.gh.statuses
            if s["sha"] == new and s["context"].startswith("nexkit/")
        }
        self.assertEqual(states, {"nexkit/checks": "success", "nexkit/review": "success"})
        rounds = [run for _, run in run_comments(pipe.gh.comments(9)) if "round" in run]
        self.assertEqual([run["head"] for run in rounds], [first, new])
        state = item_state.read(pipe.gh, 9)[1]
        self.assertEqual((state["state"], state["change"]["version"]), ("ready", new))
        self.assertFalse(pipe.gh.comments_matching(9, "a person is needed"))

    def test_a_push_during_the_checks_stops_the_round_and_the_writers_review_checks_the_new_head(
        self,
    ):
        found = self.pushed_during("checking", asks=True)
        self.check_the_stopped_round_and_its_next_round(*found)

    def test_a_push_during_the_review_stops_the_round_and_publishes_no_review_of_the_old_head(self):
        found = self.pushed_during("reviewing", asks=True)
        self.check_the_stopped_round_and_its_next_round(*found)

    def test_a_push_with_no_writer_comment_starts_the_review_of_the_new_head_by_itself(self):
        pipe, first, pushed, spent = self.pushed_during("checking", asks=False)
        [new] = pushed
        stopped = self.check_the_stopped_round(pipe, first, new, spent)
        self.assertIn(f"the branch moved to `{new[:7]}`, and round 2 reviews it.", stopped["body"])
        # NexKit sent `/nexkit review`, marked as the review after a push.
        [sent] = [d for d in pipe.gh.dispatches if "pushed" in d["inputs"].get("auto", "")]
        self.assertEqual(
            sent["inputs"],
            {"command": "review", "number": "9", "note": "", "auto": "true,pushed"},
        )
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played],
            [("review", 9, "superseded"), ("review", 9, "person_reviewed")],
        )
        # The run stored the observation of the new head once, and checked that head.
        moved = f"dispatch-{sent['run_id']}-moved"
        state = item_state.read(pipe.gh, 9)[1]
        self.assertEqual(state["recentEvents"].count(moved), 1)
        self.assertEqual((state["state"], state["change"]["version"]), ("ready", new))
        # The review job skipped its agent on the old head: only the new head's review ran, and
        # it alone was published.
        self.assertEqual(pipe.reviews, 1)
        self.assertEqual([r["commit_id"] for r in pipe.gh.created_reviews if r["pr"] == 9], [new])
        rounds = [run for _, run in run_comments(pipe.gh.comments(9)) if "round" in run]
        self.assertEqual(
            [(r["outcome"], r["head"]) for r in rounds],
            [("superseded", first), ("person_reviewed", new)],
        )
        self.assertEqual(rounds[0]["next"], sent["inputs"])
        self.assertFalse(pipe.gh.comments_matching(9, "a person is needed"))

    def test_a_report_that_runs_again_on_a_moved_head_sends_the_review_of_the_new_head_once(self):
        again, real_report = [], report

        def twice(*args, **kwargs):
            first = real_report(*args, **kwargs)
            if first["outcome"] != "superseded":
                return first
            # GitHub stopped the report after its writes, and it runs again in the same run.
            again.append(real_report(*args, **kwargs))
            return first

        patch = mock.patch(f"{__name__}.report", twice)
        patch.start()
        self.addCleanup(patch.stop)
        pipe, first, pushed, _ = self.pushed_during("checking", asks=False)
        [new] = pushed
        [second] = again
        self.assertEqual(second["outcome"], "superseded")
        self.assertIn(f"the branch moved to `{new[:7]}`", second["summary"])
        [sent] = [d for d in pipe.gh.dispatches if "pushed" in d["inputs"].get("auto", "")]
        self.assertEqual(sent["inputs"]["number"], "9")
        # One stopped round, and one round that reviews the new head.
        rounds = [run for _, run in run_comments(pipe.gh.comments(9)) if "round" in run]
        self.assertEqual(
            [(r["outcome"], r["head"]) for r in rounds],
            [("superseded", first), ("person_reviewed", new)],
        )
        self.assertEqual(pipe.reviews, 1)

    def test_an_implement_round_that_a_push_stops_shows_on_its_issue_once(self):
        pushed = []

        def push(pipe, pull):
            if not pushed:
                pushed.append(pipe.head(pull))

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return {**done(), "checking": push}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.play()
        [new] = pushed
        self.assertEqual(pipe.played[1], ("go", 5, "superseded"))
        self.assertEqual(pipe.gh.cancelled, [])
        # The round shows on the pull request as stopped, and the issue's comment says it once.
        [stopped] = [r for r in pipe.gh.run_comments(6) if r["run"].get("outcome") == "superseded"]
        # The push came during the checks: the review job ran no agent on the old head.
        self.assertEqual(stopped["run"]["tokens"], add_tokens(TOKENS))
        [issue_run] = [r for r in pipe.gh.run_comments(5) if r["run"].get("command") == "go"]
        self.assertEqual(
            (issue_run["run"]["status"], issue_run["run"]["outcome"]), ("success", "superseded")
        )
        self.assertIn(
            f"Pull request #6: NexKit stopped this round: the branch moved to `{new[:7]}`",
            issue_run["body"],
        )
        self.assertEqual(
            [
                d["inputs"]["auto"]
                for d in pipe.gh.dispatches
                if "pushed" in d["inputs"].get("auto", "")
            ],
            ["true,pushed"],
        )
        self.assertEqual(
            [r["commit_id"] for r in pipe.gh.created_reviews if r["pr"] == 6][-1:], [new]
        )

    def test_an_implement_round_whose_review_dispatch_is_refused_is_sent_again_by_a_sweep(self):
        pushed = []

        def push(pipe, pull):
            if not pushed:
                pushed.append(pipe.head(pull))
                # GitHub refuses the dispatch of the review of the new head, once.
                refused = GitHubError(503, "down")
                real = pipe.gh.dispatch

                def dispatch(workflow, ref, inputs, run_details=False):
                    pipe.gh.dispatch = real
                    raise refused

                pipe.gh.dispatch = dispatch

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return {**done(), "checking": push}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual(pipe.played[1], ("go", 5, "superseded"))
        # The round stays superseded with the review it stored, and nobody is asked.
        [record] = [r["run"] for r in pipe.gh.run_comments(6)]
        self.assertEqual(record["outcome"], "superseded")
        self.assertEqual(record["next"]["auto"], "true,pushed")
        self.assertNotIn("attention", record)
        self.assertEqual([c for c, _, _ in pipe.played if c == "review"], [])
        self.assertFalse(pipe.gh.comments_matching(6, "a person is needed"))
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        # A sweep after `autopilot.lost_after_minutes` sends the review again.
        pipe.later(timedelta(minutes=31))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual([c for c, _, _ in pipe.played].count("review"), 1, pipe.played)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        pipe.check(quiet=True)

    def test_a_fix_round_whose_own_commit_is_the_head_is_not_stopped(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(checks=False)
            return done()

        pipe = Pipeline(self, config(fix={"max_auto_rounds": 3}), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(
            [outcome for *_, outcome in pipe.played], ["planned", "auto_fix", "merged"]
        )
        self.assertEqual(pipe.gh.cancelled, [])
        self.assertFalse([d for d in pipe.gh.dispatches if "pushed" in d["inputs"].get("auto", "")])
        rounds = [run for _, run in run_comments(pipe.gh.comments(6)) if "round" in run]
        self.assertNotIn("superseded", [run["outcome"] for run in rounds])

    def test_checks_that_passed_in_a_stopped_round_get_their_commit_in_the_next_round(self):
        unit, e2e = "scripts/unit.sh", "scripts/e2e.sh"

        def result(name, run, passed, output=""):
            code = 0 if passed else 1
            return {"name": name, "run": run, "exit_code": code, "passed": passed, "output": output}

        def checking(pipe, pull):
            # The check job of `unit` finished: `unit` passed and `types` failed on the
            # head; `e2e` still runs when another merge moves `main`.
            if pipe.gh.cancelled:
                return
            run_id = int(os.environ["GITHUB_RUN_ID"])
            head = pipe.gh.pulls[pull]["head"]["sha"]
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                results = [result("unit", unit, True), result("types", "tsc", False)]
                archive.writestr("checks.json", json.dumps(results))
                archive.writestr("checked.json", json.dumps({"head": head}))
            pipe.gh.zips[run_id] = data.getvalue()
            artifact = {"id": run_id, "name": "nexkit-checks-unit", "size_in_bytes": 100}
            pipe.gh.run_artifact_list[run_id] = [artifact]
            tip = "e" * 40
            pipe.gh.branches["main"] = tip
            pipe.gh.compares[(tip, head)] = {"behind_by": 1}
            pipe.gh.pulls[pull]["mergeable_state"] = "behind"
            event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
            decision = route(pipe.gh, "push", event)
            maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return {**done(), "checking": checking}
            return done()

        cfg = config(
            checks=[{"name": "unit", "run": unit}, {"name": "e2e", "run": e2e}],
            parallel_checks=True,
        )
        pipe = Pipeline(self, cfg, script)
        pipe.gh.strict = True
        decisions = []
        stages = pipe.stages

        def recorded(decision, outcome, artifacts):
            # The check job of the next round: `unit` gets the commit it passed on and
            # skips its work, which still exits 0; `e2e` runs in full.
            decisions.append(decision)
            if "checks" in outcome and decision.get("check_heads"):
                outcome["checks"] = [
                    result("unit", unit, True, "Unchanged since the commit it passed on."),
                    result("e2e", e2e, True),
                ]
            return stages(decision, outcome, artifacts)

        pipe.stages = recorded
        pipe.issue(5)
        pipe.play()
        self.assertEqual(
            [(c, o) for c, _, o in pipe.played],
            [("plan", "planned"), ("go", "superseded"), ("review", "merged")],
        )
        [pull] = pipe.gh.pulls
        rounds = [run for _, run in run_comments(pipe.gh.comments(pull)) if "round" in run]
        stopped, review = rounds
        self.assertEqual(stopped["outcome"], "superseded")
        # Only the check that passed: not the one that failed, nor the one still running.
        self.assertEqual(stopped["passed"], {"unit": check_fingerprint(unit)})
        self.assertEqual(
            decisions[-1]["check_heads"], {"unit": {check_fingerprint(unit): stopped["head"]}}
        )
        # The round passes as it would have without the record.
        self.assertEqual((review["checks"], review["outcome"]), ("passed", "merged"))
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_sharded_check_runs_as_many_shards_as_each_round_counts(self):
        from nexkit import checks

        e2e = "scripts/e2e.sh"
        sharded = {"name": "e2e", "run": e2e, "shards": {"count": "node count.mjs", "max": 6}}
        cfg = config(checks=[sharded], parallel_checks=True)
        # What `count` prints in each round: the go, then two automatic fix rounds.
        counts = iter([3, 3, 4])
        verdicts = iter(["request_changes", "request_changes", "approve"])

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done(verdict=next(verdicts))

        pipe = Pipeline(self, cfg, script)
        stages, seen = pipe.stages, []

        def counted(decision, outcome, artifacts):
            # The `shards` job counts; each shard is a check of its own, with its commit
            # from the rounds that split the check the same way.
            if "checks" not in outcome:
                return stages(decision, outcome, artifacts)
            n = next(counts)
            expanded = checks.expand(pipe.cfg, {"e2e": n})
            heads = decision.get("check_heads") or {}
            seen.append(
                {
                    c["name"]: (heads.get(c["name"]) or {}).get(
                        check_fingerprint(c["run"], c["shard"])
                    )
                    for c in expanded["checks"]
                }
            )
            outcome["checks"] = [
                {
                    "name": c["name"],
                    "run": e2e,
                    "exit_code": 0,
                    "passed": True,
                    "output": "",
                    "shard": c["shard"],
                }
                for c in expanded["checks"]
            ]
            return stages(decision, outcome, artifacts)

        pipe.stages = counted
        pipe.issue(5)
        pipe.play()
        self.assertEqual([len(found) for found in seen], [3, 3, 4])
        first, second, third = seen
        self.assertEqual(set(first.values()), {None})
        # Three shards again: each gets the commit on which it passed.
        self.assertTrue(all(second.values()), second)
        # Four shards: none of them is the shard that passed before.
        self.assertEqual(set(third.values()), {None})
        [pull] = pipe.gh.pulls
        rounds = [run for _, run in run_comments(pipe.gh.comments(pull)) if "round" in run]
        self.assertEqual(sorted(rounds[-1]["passed"]), ["e2e-1", "e2e-2", "e2e-3", "e2e-4"])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_pull_request_whose_change_is_already_on_its_base_branch_closes(self):
        def play(on_base, refusals):
            def landed(pipe, pull):
                # Another pull request lands the same change on `main` while this round
                # reviews; the merge of `main` that NexKit makes then leaves no change.
                pipe.gh.on_base.update(on_base)
                pipe.gh.pulls[pull]["mergeable_state"] = "behind"

            def script(pipe, inputs):
                if inputs["command"] == "plan":
                    return plan()
                if inputs["command"] == "go":
                    return {**done(), "meanwhile": landed}
                return done()

            pipe = Pipeline(self, config(), script)
            pipe.issue(5)
            # `main` moves before each merge, and branch protection wants it up to date.
            pipe.gh.merge_error = [GitHubError(405, "Head branch is out of date")] * refusals
            self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("review", 6)])
            return pipe

        pipe = play({"e" * 40}, 5)
        # NexKit merged `main` into it, after which it changes nothing: no review runs, and
        # it closes without merging, with its issue.
        outcomes = [outcome for *_, outcome in pipe.played[1:]]
        self.assertEqual(outcomes, ["branch_updated", "on_base"])
        self.assertEqual(len(pipe.gh.updated), 1)
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(pipe.gh.pulls[6]["state"], "closed")
        self.assertEqual(pipe.gh.issues[5]["state_reason"], "completed")
        # The round that brought it up to date shows how it ended.
        [latest] = [run for _, run in run_comments(pipe.gh.comments(6)) if "round" in run]
        self.assertEqual((latest["status"], latest["outcome"]), ("success", "already_on_base"))
        self.assertTrue(pipe.gh.comments_matching(5, "`main` already holds its change"))
        data = collect(pipe.gh, pipe.cfg, workers=1)
        self.assertEqual(
            [(item["number"], item["outcome"]) for item in data["recent_closed"]],
            [(6, "already_on_base")],
        )
        self.assertEqual(data["needs_person"], [])
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

        # A pull request whose own change differs from `main`, however small, is reviewed
        # and merged as usual.
        pipe = play(set(), 1)
        outcomes = [outcome for *_, outcome in pipe.played[1:]]
        self.assertEqual(outcomes, ["branch_updated", "merged"])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual(collect(pipe.gh, pipe.cfg, workers=1)["recent_closed"], [])

    def test_a_fix_round_whose_change_is_already_on_its_base_branch_closes(self):
        # The checks fail, and the base branch gets the same change before the automatic fix
        # round starts: its `agent` job finds that before setup and the agent.
        found = {
            "status": "already_on_base",
            "error": "`main` already holds the change of this pull request.",
            "merge_base": "c" * 40,
            "on_base": "b" * 40,
        }

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return done(checks=False) if inputs["command"] == "go" else {"agent": found}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual(pipe.played[-1][2], "already_on_base")
        self.assertEqual(pipe.gh.pulls[6]["state"], "closed")
        self.assertEqual(pipe.gh.issues[5]["state_reason"], "completed")
        self.assertTrue(pipe.gh.comments_matching(5, f"brought by {'b' * 40}"))
        # The round ran no agent, so it gives its automatic round back.
        self.assertEqual(counted(pipe.gh, 5), 0)

    def test_a_fix_round_with_a_cause_outside_the_code_checks_again_once(self):
        cause = "The registry returned 500 Internal Server Error during `docker compose up`."
        # The agent's output fits the fix stage's schema, so that the publish job stores it.
        outside = {**FIX_OUTPUT, "cause": cause, "cause_outside": True}

        def script(passes):
            def play(pipe, inputs):
                if inputs["command"] == "plan":
                    return plan()
                if inputs["command"] == "go":
                    return done(checks=False)
                found = {**done(checks=passes), "recheck": True}
                found["agent"] = {**found["agent"], "recheck": True, "output": outside}
                return found

            return play

        pipe = Pipeline(self, config(), script(passes=True))
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual(counted(pipe.gh, 5), 1)
        # When the checks still fail on the same commit, a person decides, and sees what
        # the agent found.
        pipe = Pipeline(self, config(), script(passes=False))
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertEqual(pipe.played[-1][2], "recheck_failed")
        [mention] = pipe.gh.comments_matching(6, "a person is needed")
        self.assertIn(cause.rstrip("."), mention["body"])

    def round_ends(self):
        """Watch the ends of the rounds that `report` decides: the stored state of the item on
        entry to `host.round_ended`, as (action, head, state) for each round."""
        entries = []
        real = host.round_ended

        def spy(gh, cfg, decision, pr, head, *args, **kwargs):
            state = copy.deepcopy(item_state.read(gh, decision["issue"])[1])
            entries.append((decision["action"], head, state))
            return real(gh, cfg, decision, pr, head, *args, **kwargs)

        patch = mock.patch.object(host, "round_ended", spy)
        patch.start()
        self.addCleanup(patch.stop)
        return entries

    def test_a_go_round_is_stored_before_its_checks_and_they_decide_on_that_state(self):
        working = []

        def during(pipe):
            # The agent works: the stored state has its stage pending, as `/nexkit go` left it.
            doc = item_state.read(pipe.gh, 5)[1]
            working.append((doc["state"], [a["stage"] for a in doc["pending"] if "stage" in a]))

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else {**done(), "working": during}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.take_run(5)
        entries = self.round_ends()
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(working, [("working", ["implement"])])
        [(action, head, state)] = entries
        # The agent's result and the publish result reached the state before the checks did.
        self.assertEqual(action, "implement")
        self.assertEqual(state["state"], "checking")
        self.assertEqual(state["change"], {"id": "6", "version": head})
        checks = [a for a in state["pending"] if a["kind"] == "runChecks"]
        self.assertEqual([a["changeVersion"] for a in checks], [head])
        self.assertFalse([a for a in state["pending"] if a["kind"] == "runAgent"])
        self.assertTrue(any(name.startswith("publish-6-") for name in state["recentEvents"]))
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_go_round_s_publish_stores_it_and_its_report_sends_nothing_again(self):
        waiting, agent_run = [], []

        def working(pipe):
            doc = item_state.read(pipe.gh, 5)[1]
            agent_run.append(host.pending_id(doc, "runAgent", "implement"))

        def checking(pipe, pull):
            # The round's checks run: the publish job stored the round, and no report has yet.
            doc = item_state.read(pipe.gh, 5)[1]
            head = pipe.gh.pulls[pull]["head"]["sha"]
            waiting.append((doc["state"], doc["change"], [dict(a) for a in doc["pending"]], head))

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return {**done(), "working": working, "checking": checking}

        sent, reporting = [], []
        real_step, real_report = host.step, report

        def step(state, event, *args, **kwargs):
            if reporting:
                sent.append(event)
            return real_step(state, event, *args, **kwargs)

        def watched(*args, **kwargs):
            reporting.append(True)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    return real_report(*args, **kwargs)
            finally:
                reporting.pop()

        for patch in (
            mock.patch.object(host, "step", step),
            mock.patch(f"{__name__}.report", watched),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.take_run(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        [(state, change, pending, head)] = waiting
        self.assertEqual(state, "checking")
        self.assertEqual(change, {"id": "6", "version": head})
        [checks] = [a for a in pending if a["kind"] == "runChecks"]
        self.assertEqual((checks["kind"], checks["changeVersion"]), ("runChecks", head))
        # The report found the round stored: no publish result, and no result of the agent.
        ids = [event["id"] for event in sent]
        self.assertTrue(ids)
        self.assertFalse([name for name in ids if name.startswith("publish-")], ids)
        answers = [event["id"] for event in sent if event.get("action") == agent_run[0]]
        self.assertEqual(answers, [])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_fix_round_that_changed_nothing_is_stored_with_its_head_before_its_checks(self):
        outside = {"cause": "The registry failed.", "cause_outside": True}

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(checks=False)
            found = {**done(checks=True), "recheck": True}
            found["agent"] = {
                **found["agent"],
                "recheck": True,
                "output": {
                    "status": "done",
                    "summary": "Nothing to change.",
                    "checks_run": [],
                    **outside,
                },
            }
            return found

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.take_run(5)
        entries = self.round_ends()
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        [(first, head, _), (second, again, state)] = entries
        self.assertEqual((first, second), ("implement", "fix"))
        # The fix round published the head that the round before it checked.
        self.assertEqual(again, head)
        self.assertEqual(state["state"], "checking")
        self.assertEqual(state["rounds"]["recheck"], head)
        self.assertEqual(state["rounds"]["fixed"], head)
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_an_answer_that_only_closes_the_issue_closes_it(self):
        finding = "8b9cb87 already fixed it: the last 20 runs of `e2e` on `main` passed."

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            question = {
                "question": "The failure is already fixed. Close the issue?",
                "options": ["Close it as fixed by 8b9cb87", "Keep it open"],
                "recommended": 1,
                "closes": 1,
            }
            output = {"status": "blocked", "blocker": "Already fixed.", "questions": [question]}
            output["no_change"] = finding
            return {"agent": {"status": "blocked", "error": "Already fixed.", "output": output}}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        [closing] = pipe.gh.comments_matching(5, "NexKit autopilot closes this issue")
        self.assertIn(finding, closing["body"])
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        self.assertFalse(pipe.gh.comments_matching(5, "answers for the owner"))

    def test_a_persons_answer_that_only_closes_the_issue_closes_it_without_a_round(self):
        # As in a real run: the agent cannot reproduce a flaky failure and asks.
        close = "Close the issue as not reproduced, with no code change"

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            question = {
                "question": "The failure does not reproduce. How should this go on?",
                "options": ["Keep the issue open until someone attaches the logs", close],
                "recommended": 0,
                "closes": 2,
            }
            output = {"status": "blocked", "blocker": "No repro.", "questions": [question]}
            return {"agent": {"status": "blocked", "error": "No repro.", "output": output}}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        [mention] = pipe.gh.comments_matching(5, "a person is needed")
        [round_] = pipe.gh.comments_matching(5, "Decisions needed")
        self.assertIn(f"- {close} (NexKit closes the issue as not planned)", round_["body"])
        # The owner picks it, with the command; no agent runs.
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 99, "body": f"/nexkit go {close}", "user": {"login": "olivia"}},
        }
        decision = route(pipe.gh, "issue_comment", event, cfg=pipe.cfg)
        maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual(
            (pipe.gh.issues[5]["state"], pipe.gh.issues[5]["state_reason"]),
            ("closed", "not_planned"),
        )
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])  # nothing more ran
        self.assertEqual(len(pipe.gh.comments_matching(5, "a person is needed")), 1)

    def test_a_blocked_round_whose_recommended_answer_only_closes_the_issue_mentions_the_person(
        self,
    ):
        # The report mentions the person, and the sweep that follows does not mention them again.
        close = "Close the issue as not reproduced, with no code change"
        closing = {
            "question": "The failure does not reproduce. How should this go on?",
            "options": ["Keep the issue open until someone attaches the logs", close],
            "recommended": 2,
            "closes": 2,
        }
        replanning = {
            "question": "The change is wider than planned. How should this go on?",
            "options": ["Narrow it", "Split it"],
            "recommended": 2,
            "closes": 0,
            "replans": [2],
        }
        for questions in ([closing], [closing, replanning]):

            def script(pipe, inputs, questions=questions):
                if inputs["command"] == "plan":
                    return plan()
                output = {"status": "blocked", "blocker": "No repro.", "questions": questions}
                return {"agent": {"status": "blocked", "error": "No repro.", "output": output}}

            with self.subTest(questions=len(questions)):
                pipe = Pipeline(self, config(), script)
                pipe.issue(5)
                self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
                [mention] = pipe.gh.comments_matching(5, "a person is needed")
                self.assertFalse(pipe.gh.comments_matching(5, "carries on from here"))
                self.assertGreater(mention["id"], pipe.gh.run_comments(5)[-1]["id"])
                self.assertEqual(pipe.gh.issues[5]["state"], "open")
                self.assertEqual(
                    collect(pipe.gh, pipe.cfg, workers=1)["needs_person"],
                    [{"number": 5, "kind": "issue", "reason": autopilot.CLOSE_UNFOUNDED}],
                )

    def outside_scope_go(self):
        """A pipeline whose issue 5 has no milestone, so autopilot does not take it, and no plan,
        and whose `/nexkit go` from a writer stopped as blocked with one question. Gives the
        pipeline."""

        def script(pipe, inputs):
            return blocked()

        pipe = Pipeline(self, config(), script)
        pipe.gh.add_issue(5, title="Issue 5")
        asked = pipe.gh.human_comment(5, "/nexkit go", login="olivia")
        event = {"action": "created", "issue": {"number": 5}, "comment": asked}
        decision, _ = self.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual(decision["action"], "implement")
        pipe.carry_out(decision)
        self.assertEqual(pipe.played, [("go", 5, "agent_blocked")])
        return pipe

    def test_a_blocked_go_on_an_issue_autopilot_does_not_take_stores_its_questions(self):
        pipe = self.outside_scope_go()
        state = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(state["state"], "awaitingApproval")
        self.assertEqual(state["attention"]["reason"], "question")
        self.assertEqual(
            [item["question"] for item in state["questions"]["items"]],
            ["Who downloads the artifacts?"],
        )
        self.assertFalse(any(a["kind"] == "runAgent" for a in state["pending"]))
        # Nobody carries it on but a person, who is mentioned once.
        self.assertEqual(len(pipe.gh.comments_matching(5, "a person is needed")), 1)

    def test_a_persons_answers_after_that_blocked_go_start_the_round_again(self):
        pipe = self.outside_scope_go()
        answers = "Someone with gh downloads them"
        asked = pipe.gh.human_comment(5, f"/nexkit go {answers}", login="olivia")
        event = {"action": "created", "issue": {"number": 5}, "comment": asked}
        decision, sent = self.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual(decision["action"], "implement")
        self.assertEqual(decision["note"], answers)
        self.assertFalse(pipe.gh.comments_matching(5, "refused to decide"))
        state = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(state["state"], "working")
        pending = [a["stage"] for a in state["pending"] if a["kind"] == "runAgent"]
        self.assertEqual(pending, ["implement"])

    def test_an_issue_with_that_blocked_go_that_comes_into_scope_is_decided_on_its_stored_result(
        self,
    ):
        pipe = self.outside_scope_go()
        pipe.gh.issues[5]["milestone"] = {"number": 1}
        _, steps = autopilot.preview(pipe.gh, pipe.cfg)
        [step] = [one for one in steps if one["number"] == 5]
        self.assertNotIn("starts no plan", step["reason"])
        # The round stopped under the policies without autopilot, so a person answers it.
        self.assertEqual((step["state"], step["person"]), ("waits", True))
        self.assertIn("Who downloads the artifacts?", step["reason"])
        pipe.sweep()
        self.assertFalse(pipe.gh.comments_matching(5, "starts no plan"))
        pipe.check()

    def test_a_plan_whose_recommended_answer_only_closes_the_issue_mentions_once(self):
        close = "Close the issue as not wanted, with no change"

        def script(pipe, inputs):
            question = {
                "question": "Is this still wanted?",
                "options": ["Add it", close],
                "recommended": 2,
                "closes": 2,
            }
            return plan(questions=[question])

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        self.assertFalse(pipe.gh.comments_matching(5, "NexKit autopilot carries on"))
        [run] = [r for _, r in run_comments(pipe.gh.comments(5)) if r.get("command") == "plan"]
        self.assertIn("answer the plan's questions", run["attention"])
        [mention] = pipe.gh.comments_matching(5, "@olivia a person is needed")
        self.assertIn("(NexKit closes the issue as not planned)", mention["body"])

    def test_a_blocked_round_that_recommends_waiting_does_not_close_the_issue(self):
        # The agent says in `no_change` that it found none, and recommends waiting.
        text = "Not a no-change finding: the issue is blocked on #1848, which is not merged."
        wait = "Wait until #1848 is merged, then run this plan again"

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            question = {
                "question": "The part this needs, #1848, is not on `main`.",
                "options": [wait, "Close the issue"],
                "recommended": 1,
                "closes": 0,
            }
            output = {"status": "blocked", "blocker": "#1848 is not merged.", "no_change": text}
            output["questions"] = [question]
            return {"agent": {"status": "blocked", "error": "Blocked.", "output": output}}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        # Answered as any blocked round, once in a row; then a person decides.
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        self.assertFalse(pipe.gh.comments_matching(5, "NexKit autopilot closes this issue"))
        [answered] = pipe.gh.comments_matching(5, "answers for the owner")
        self.assertIn(wait, answered["body"])
        self.assertTrue(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_plan_whose_change_is_in_protected_paths_waits_for_a_person(self):
        def script(pipe, inputs):
            return plan(protected_paths=[".github/workflows/ci.yml"])

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5)])
        [plan_comment] = pipe.gh.comments_matching(5, "### Needs a hand-made change")
        self.assertIn("#the-plans-change-is-in-protected-paths", plan_comment["body"])
        [mention] = pipe.gh.comments_matching(5, "@olivia a person is needed")
        self.assertIn(
            "make the change in the protected paths (`.github/workflows/ci.yml`)", mention["body"]
        )

    def test_a_split_keeps_a_protected_change_in_its_own_part_and_the_rest_merges(self):
        code = "Write the rate-limit record"
        protected = "Upload the rate-limit record in the report job"
        parts = [
            {"title": code, "body": "Code.", "depends_on": []},
            {"title": protected, "body": "A person adds the step by hand.", "depends_on": []},
        ]
        path = ".github/workflows/pipeline.yml"

        def script(pipe, inputs):
            number = int(inputs["number"])
            if inputs["command"] != "plan":
                return done()
            if number == 5:
                return plan(too_large=True, split=parts)
            if pipe.gh.issues[number]["title"] == protected:
                return plan(protected_paths=[path])
            return plan()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        played = pipe.play()
        numbers = {pipe.gh.issues[i["number"]]["title"]: i["number"] for i in pipe.gh.sub_issues(5)}
        first, second = numbers[code], numbers[protected]
        self.assertIn(("plan", 5), played)
        self.assertIn(("plan", first), played)
        self.assertIn(("go", first), played)
        self.assertIn(("plan", second), played)
        self.assertNotIn(("go", second), played)
        self.assertEqual(pipe.gh.issues[first]["state"], "closed")
        self.assertEqual(pipe.gh.issues[second]["state"], "open")
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        [plan_comment] = pipe.gh.comments_matching(second, "### Needs a hand-made change")
        self.assertIn(path, plan_comment["body"])
        [mention] = pipe.gh.comments_matching(second, "@olivia a person is needed")
        self.assertIn(f"make the change in the protected paths (`{path}`)", mention["body"])
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        self.assertFalse(pipe.gh.comments_matching(first, "a person is needed"))
        self.assertFalse(pipe.gh.comments_matching(5, "### Needs a hand-made change"))

    def test_a_blocked_round_whose_change_is_in_protected_paths_gets_no_answer(self):
        # The round recommends that a person make the workflow change by hand.
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            found = blocked()
            found["agent"]["output"]["protected_paths"] = [".github/workflows/ci.yml"]
            return found

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertFalse(pipe.gh.comments_matching(5, "answers for the owner"))
        [mention] = pipe.gh.comments_matching(5, "@olivia a person is needed")
        self.assertIn("make the change in the protected paths", mention["body"])

    def test_a_plan_that_finds_an_outside_failure_passed_since_closes_the_issue(self):
        finding = "The .NET download host answered 409 in every job of run 50."
        passed = {
            "id": 61,
            "url": "https://github.com/acme/app/actions/runs/61",
            "sha": "c" * 40,
            "workflow": "ci.yml",
            "branch": "main",
        }

        def script(pipe, inputs):
            return plan(no_change=finding, passed_since=[passed])

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        [closing] = pipe.gh.comments_matching(5, "NexKit autopilot closes this issue")
        self.assertIn("with the finding of [its plan]", closing["body"])
        self.assertIn(finding, closing["body"])
        run = "[run 61 of `ci.yml`](https://github.com/acme/app/actions/runs/61)"
        line = f"Passed on `main` since: {run} at ccccccc."
        self.assertIn(line, closing["body"])
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

    def test_an_issue_closed_while_its_round_runs_gets_no_pull_request(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            # A person closes the issue while the agent works.
            return {**done(), "working": lambda pipe: pipe.gh.close_issue(5, "not_planned")}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "issue_closed")
        self.assertEqual(pipe.gh.pulls, {})
        self.assertEqual(pipe.gh.issues[5]["state_reason"], "not_planned")
        [run] = pipe.gh.run_comments(5)[-1:]
        self.assertIn("#5 closed while the implement round ran", run["body"])
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        # Reopened, it waits for a person: nothing changed since `/nexkit go` started.
        pipe.gh.issues[5]["state"] = "open"
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        [mention] = pipe.gh.comments_matching(5, "@olivia a person is needed")
        self.assertIn("It closed while `/nexkit go` ran and was reopened", mention["body"])

    def test_a_plan_whose_no_change_is_only_quotes_goes_on_to_its_change(self):
        # An agent wrote the empty string as `""`: the plan's change is still made.
        def script(pipe, inputs):
            return plan(no_change='""') if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "merged")
        self.assertEqual(pipe.gh.issues[5]["state_reason"], "completed")
        self.assertFalse(pipe.gh.comments_matching(5, "No change needed"))
        self.assertFalse(pipe.gh.comments_matching(5, "no change is needed"))

    def test_a_round_that_finds_no_change_needed_closes_the_issue(self):
        finding = "The page already shows the release: test_release passes on main."

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            output = {"status": "done", "summary": "Nothing to change.", "no_change": finding}
            return {"agent": {"status": "done", "no_change": True, "output": output}}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.played[-1][2], "no_change")
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual(pipe.gh.pulls, {})
        [run] = [
            comment
            for comment, _ in run_comments(pipe.gh.comments(5))
            if finding in comment["body"]
        ]
        self.assertIn("No change is needed, so NexKit closed #5 as completed.", run["body"])

    def test_a_fix_round_out_of_time_replans_then_fixes_then_waits(self):
        fixes = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(checks=False)
            next(fixes)
            return error(timed_out=True)

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(played, [("plan", 5), ("go", 5), ("fix", 6), ("plan", 5), ("fix", 6)])

    def test_a_blocked_go_that_recommends_a_split_plans_again_and_splits(self):
        # As in a real run: the round recommends splitting the work, which another
        # `/nexkit go` cannot do; a new plan with the answer as its note splits the issue.
        split = "Split the work: file an issue for the stack first, then finish this one"
        parts = [
            {
                "title": "Let the eval stack carry an authoring request",
                "body": "A.",
                "depends_on": [],
            },
            {"title": "Script the authoring eval", "body": "B.", "depends_on": [1]},
        ]

        def script(pipe, inputs):
            number = int(inputs["number"])
            if inputs["command"] == "plan":
                if number == 5 and autopilot.REPLAN_NOTE in inputs["note"]:
                    self.assertIn(split, inputs["note"])
                    return plan(too_large=True, split=parts)
                return plan()
            if number != 5:
                return done()
            question = {
                "question": "The eval stack cannot carry an authoring request yet.",
                "options": [split, "Wait for a person to change the stack"],
                "recommended": 1,
                "closes": 0,
                "replans": [1],
            }
            output = {"status": "blocked", "blocker": "Stack.", "questions": [question]}
            return {"agent": {"status": "blocked", "error": "Stack.", "output": output}}

        pipe = Pipeline(self, config(close_parent_issues=True), script)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(played[:3], [("plan", 5), ("go", 5), ("plan", 5)])
        self.assertEqual(played.count(("go", 5)), 1)
        [answered] = pipe.gh.comments_matching(5, "answers for the owner")
        self.assertIn(split, answered["body"])
        self.assertEqual(len(pipe.gh.sub_issues(5)), 2)
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6, 7)), played)
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        # The round's comment tells a person how to answer with that option.
        [round_] = pipe.gh.comments_matching(5, "Decisions needed")
        self.assertIn(f"- {split} (recommended){state.REPLAN_MARK}", round_["body"])

    def test_a_go_that_blocks_again_after_the_plan_autopilots_answer_started_waits(self):
        widen = "Widen the issue to cover the importer too"

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            question = {
                "question": "The importer has the same bug.",
                "options": [widen, "Leave the importer alone"],
                "recommended": 1,
                "closes": 0,
                "replans": [1],
            }
            output = {"status": "blocked", "blocker": "Importer.", "questions": [question]}
            return {"agent": {"status": "blocked", "error": "Importer.", "output": output}}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        # Answered once in a row: the plan it started is part of that answer's round.
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("plan", 5), ("go", 5)])
        self.assertEqual(len(pipe.gh.comments_matching(5, "answers for the owner")), 1)
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia a person is needed")), 1)

    def test_a_fix_round_that_recommends_a_new_plan_waits_for_a_person(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return done(checks=False)
            question = {
                "question": "The failing test belongs to another feature.",
                "options": ["Split that feature into its own issue", "Fix the test here"],
                "recommended": 1,
                "replans": [1],
            }
            output = {"status": "blocked", "blocker": "Scope.", "questions": [question]}
            return {"agent": {"status": "blocked", "error": "Scope.", "output": output}}

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5), ("fix", 6)])
        self.assertFalse(pipe.gh.comments_matching(6, "answers for the owner"))
        [mention] = pipe.gh.comments_matching(6, "@olivia a person is needed")
        self.assertIn(autopilot.REPLAN_IN_PULL_DO, mention["body"])
        self.assertFalse(pipe.gh.comments_matching(5, "@olivia a person is needed"))

    def test_a_plan_that_asks_after_autopilots_answer_waits(self):
        question = {"question": "Which port?", "options": ["8080", "9090"], "recommended": 1}

        def script(pipe, inputs):
            return plan(questions=[question])

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5)])

    def writer_command(self, pipe, text):
        """A writer's comment `text` on the issue, a little later than the one before, routed and
        carried out as `route` and its run do. Returns the decision."""
        pipe.minutes = getattr(pipe, "minutes", 0) + 5
        at = (datetime.now(UTC) + timedelta(minutes=pipe.minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        asked = pipe.gh.human_comment(5, text, login="olivia", at=at)
        event = {"action": "created", "issue": {"number": 5}, "comment": asked}
        decision, _ = routed(pipe.gh, pipe.cfg, event)
        if decision["action"] != "none":
            pipe.carry_out(decision)
        return decision

    def test_autopilot_answers_a_plan_that_blocks_again_and_a_writers_plan_with_answers_starts(
        self,
    ):
        # Walk 29 of the host walks: the plan's questions are answered, the plan that follows
        # blocks, and the item waits for a person, whose `/nexkit plan <answers>` starts at once.
        question = {"question": "Which port?", "options": ["8080", "9090"], "recommended": 1}
        plans = itertools.count()

        def script(pipe, inputs):
            found = next(plans)
            if found == 0:
                return plan(questions=[question])
            return blocked() if found == 1 else plan()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5)])
        self.assertEqual(len(pipe.gh.comments_matching(5, "answers for the owner")), 1)
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia a person is needed")), 1)
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "failed")
        decision = self.writer_command(pipe, "/nexkit plan Use 8080")
        self.assertEqual(decision["action"], "plan")
        self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5)] * 3)
        # The plan that the writer's answers started was clean, so autopilot approves it.
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "working")
        self.assertFalse(pipe.gh.comments_matching(5, "has not started"))

    def test_a_writers_plan_that_stops_leaves_no_run_pending_and_the_next_plan_starts_at_once(self):
        stops = {"agent_blocked": blocked(recommended=0), "agent_error": error()}
        for name, stop in stops.items():
            for pilot in (True, False):
                with self.subTest(outcome=name, autopilot=pilot):
                    runs = itertools.count()

                    def script(pipe, inputs, stop=stop, runs=runs):
                        return stop if next(runs) == 0 else plan()

                    cfg = config() if pilot else config(autopilot={"enabled": False})
                    pipe = Pipeline(self, cfg, script)
                    pipe.issue(5)
                    pipe.take_run(5)
                    self.assertEqual(self.writer_command(pipe, "/nexkit plan")["action"], "plan")
                    state = item_state.read(pipe.gh, 5)[1]
                    self.assertEqual(state["state"], "failed")
                    self.assertEqual([a for a in state["pending"] if a["kind"] == "runAgent"], [])
                    again = self.writer_command(pipe, "/nexkit plan")
                    self.assertEqual(again["action"], "plan")
                    self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5)] * 2)
                    state = item_state.read(pipe.gh, 5)[1]
                    self.assertEqual(state["state"], "working" if pilot else "awaitingApproval")
                    # Nobody is told to wait for a sweep or to report a NexKit issue.
                    for words in ("has not started", "report a NexKit issue", "wait for"):
                        self.assertFalse(pipe.gh.comments_matching(5, words), words)

    def test_autopilots_first_plan_that_errors_waits_for_a_person_and_starts_no_plan(self):
        plans = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return error() if next(plans) == 0 else plan()
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5)])
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia a person is needed")), 1)
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "failed")
        # Later sweeps start nothing and mention nobody again.
        self.assertEqual(pipe.play(), [("plan", 5)])
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia a person is needed")), 1)
        self.assertEqual(self.writer_command(pipe, "/nexkit plan")["action"], "plan")
        self.assertEqual([(c, n) for c, n, _ in pipe.played], [("plan", 5)] * 2)

    def test_a_plan_that_blocks_with_questions_autopilot_answers_gets_one_answer_and_one_new_plan(
        self,
    ):
        plans = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return blocked() if next(plans) == 0 else plan()
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5), ("go", 5)])
        [answered] = pipe.gh.comments_matching(5, "answers for the owner")
        self.assertIn("Someone with gh downloads them", answered["body"])
        self.assertFalse(pipe.gh.comments_matching(5, "@olivia a person is needed"))

    def test_a_plan_that_blocks_again_after_autopilots_answers_waits_for_a_person(self):
        pipe = Pipeline(self, config(), lambda pipe, inputs: blocked())
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5)])
        self.assertEqual(len(pipe.gh.comments_matching(5, "answers for the owner")), 1)
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia a person is needed")), 1)

    def test_parts_of_a_split_plan_are_each_carried_through(self):
        parts = [
            {"title": "First part", "body": "A.", "depends_on": []},
            {"title": "Second part", "body": "B.", "depends_on": [1]},
        ]

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                number = int(inputs["number"])
                return plan(too_large=True, split=parts) if number == 5 else plan()
            return done()

        pipe = Pipeline(self, config(close_parent_issues=True), script)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(played[0], ("plan", 5))
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6, 7)), played)
        # Without `close_parent_issues`, the parent waits for a person to close it.
        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        self.assertTrue(pipe.gh.comments_matching(5, "Every sub-issue of this parent issue"))

    def test_a_part_that_needs_an_outside_issue_waits_for_it_then_is_planned_by_itself(self):
        # Issue 4 asks a question with no recommended option, so it waits for a person. Issue 5
        # is split, and its second part needs issue 4, an open issue outside the split. The
        # first part asks one too, so that the parent, which waits for its parts, is carried
        # by a person.
        parts = [
            {"title": "First part", "body": "A.", "depends_on": []},
            {"title": "Second part", "body": "B.", "depends_on": [], "prerequisites": [4]},
        ]
        asked = [{"question": "Which port?", "options": ["80", "8080"], "recommended": 0}]
        plans = []

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            number = int(inputs["number"])
            plans.append(number)
            if number == 5:
                return plan(too_large=True, split=parts)
            first = number in (4, 6) and plans.count(number) == 1
            return plan(questions=asked) if first else plan()

        pipe = Pipeline(self, config(), script)
        pipe.issue(4)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(pipe.gh.blockers[7], [4])
        self.assertEqual(pipe.gh.blockers[6], [])
        self.assertIn(("plan", 6), played)
        self.assertNotIn(("plan", 7), played)
        self.assertNotIn(("go", 4), played)
        # The person answers issue 4, which goes on and closes. Issue 7 is then planned by itself.
        at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        pipe.gh.human_comment(4, "Use port 8080.", at=at)
        played = pipe.play()
        self.assertIn(("go", 4), played)
        self.assertEqual(pipe.gh.issues[4]["state"], "closed")
        self.assertIn(("plan", 7), played)
        self.assertLess(played.index(("go", 4)), played.index(("plan", 7)))
        self.assertEqual(pipe.gh.issues[7]["state"], "closed")

    def test_a_plan_that_names_an_open_issue_waits_for_it_before_the_go(self):
        # Issue 4 asks a question with no recommended option, so it waits for a person. Issue 5
        # is planned with no questions and names issue 4 as a prerequisite: its go waits.
        asked = [{"question": "Which port?", "options": ["80", "8080"], "recommended": 0}]
        plans = []

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            number = int(inputs["number"])
            plans.append(number)
            if number == 5:
                found = plan()
                found["agent"]["output"]["prerequisites"] = [4]
                return found
            return plan(questions=asked) if plans.count(number) == 1 else plan()

        pipe = Pipeline(self, config(), script)
        pipe.issue(4)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(pipe.gh.blockers[5], [4])
        self.assertIn(("plan", 5), played)
        self.assertNotIn(("go", 5), played)
        self.assertNotIn(("go", 4), played)
        # The person answers issue 4, which goes on and closes. Issue 5's go then starts by itself.
        at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        pipe.gh.human_comment(4, "Use port 8080.", at=at)
        played = pipe.play()
        self.assertIn(("go", 4), played)
        self.assertIn(("go", 5), played)
        self.assertLess(played.index(("go", 4)), played.index(("go", 5)))
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_split_plan_or_one_with_no_change_adds_no_mark_for_its_prerequisites(self):
        asked = [{"question": "Which port?", "options": ["80", "8080"], "recommended": 0}]
        parts = [
            {"title": "First part", "body": "A.", "depends_on": []},
            {"title": "Second part", "body": "B.", "depends_on": [1]},
        ]

        def script_of(own):
            def script(pipe, inputs):
                if inputs["command"] != "plan":
                    return done()
                if inputs["number"] != "5":
                    return plan(questions=asked)
                found = own()
                found["agent"]["output"]["prerequisites"] = [4]
                return found

            return script

        pipe = Pipeline(self, config(), script_of(lambda: plan(too_large=True, split=parts)))
        pipe.issue(4)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(pipe.gh.blockers[5], [])
        titles = [sub["title"] for sub in pipe.gh.sub_issues(5)]
        self.assertEqual(titles, ["First part", "Second part"])
        self.assertIn(("plan", 6), played)

        finding = "The failure came from outside the repository."
        pipe = Pipeline(self, config(), script_of(lambda: plan(no_change=finding)))
        pipe.issue(4)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(pipe.gh.blockers[5], [])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def revised_split(self, revision, merge=True, parts=3, ask=lambda number: True, during=None):
        """A pipeline in which autopilot split `#5` into `parts` parts, whose second plan of `#5` is
        `revision(pipe)`, a list of split entries. The plan of each part whose number `ask` (a
        function) accepts waits for a person, with a question that has no recommended option; the
        others need nobody. Played until it rests; no writer has changed `#5` yet, unless `during`
        (a function of the pipeline and the command's inputs) makes a change, and gives the
        outcome of that other command, while it runs."""
        first = [
            {"title": f"Part {n}", "body": f"Do {n}.", "depends_on": []}
            for n in range(1, parts + 1)
        ]
        asked = [{"question": "Which port?", "options": ["80", "8080"], "recommended": 0}]
        plans = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return during(pipe, inputs) if during else done()
            if inputs["number"] == "5":
                if next(plans) == 0:
                    return plan(too_large=True, split=first)
                return plan(too_large=True, split=revision(pipe))
            return plan(questions=asked) if ask(int(inputs["number"])) else plan()

        pipe = Pipeline(self, config(merge={"auto": merge}), script)
        pipe.issue(5)
        pipe.play()
        return pipe

    def writer_comments(self, pipe, text="Please also rename the second part."):
        """A writer's comment on `#5`, now, which the next play takes as a change."""
        at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return pipe.gh.human_comment(5, text, at=at)

    def test_a_writers_comment_on_a_split_issue_plans_it_again_and_revises_its_parts(self):
        def revision(pipe):
            first, second, third = (sub["number"] for sub in pipe.gh.sub_issues(5))
            return [
                {"title": "Part 1", "body": "Do 1.", "depends_on": [], "part": first},
                {
                    "title": "Renamed part",
                    "body": "Do 2 as the writer asks.",
                    "depends_on": [],
                    "part": second,
                    "changed": True,
                },
                {"title": "Added part", "body": "Do 4.", "depends_on": [], "part": 0},
            ]

        pipe = self.revised_split(revision)
        before = [sub["number"] for sub in pipe.gh.sub_issues(5)]
        self.assertEqual(before, [6, 7, 8])
        self.assertEqual(
            [(c, n) for c, n, _ in pipe.played], [("plan", 5)] + [("plan", n) for n in before]
        )
        comment = self.writer_comments(pipe)
        played = pipe.play()
        # `#5` was planned once more, and the writer's comment got 👀.
        self.assertEqual([found for found in played if found[1] == 5], [("plan", 5), ("plan", 5)])
        # The rewritten part, `#7`, is planned again with its new text, the added part, `#9`, plans
        # like the others, and the parts that stay start nothing.
        self.assertEqual(played[4:], [("plan", 5), ("plan", 7), ("plan", 9)])
        # Only the rewritten part has a comment that carries the writer's change, and it names no
        # one but the writer and the parent.
        self.assertEqual(len(pipe.gh.comments_matching(7, "nexkit:part-change")), 1)
        for untouched in (6, 8):
            self.assertFalse(pipe.gh.comments_matching(untouched, "nexkit:part-change"))
        # The part's plan says why it started: the parent changed, who changed it, and the link
        # to the change, which autopilot's record keeps for the run comment's reason line.
        [started] = pipe.gh.comments_matching(7, "autopilot started `/nexkit plan`")
        for expected in (
            "#5 changed, so this part changed",
            "`@alice`",
            "rewrote the title and text",
        ):
            self.assertIn(expected, started["body"])
        _, record = autopilot.find_record(pipe.gh.comments(7))
        self.assertEqual((record["cause"], record["writer"]), (comment["html_url"], "alice"))
        self.assertIn((comment["id"], "eyes"), pipe.gh.reactions)
        # One part's text changed, a part was added, and the unstarted part closed as not planned.
        self.assertEqual(pipe.gh.issues[7]["title"], "Renamed part")
        self.assertIn("Do 2 as the writer asks.", pipe.gh.issues[7]["body"])
        self.assertTrue(pipe.gh.issues[7]["body"].startswith("<!-- nexkit:part 5 -->"))
        added = [sub["number"] for sub in pipe.gh.sub_issues(5) if sub["number"] not in before]
        self.assertEqual(len(added), 1)
        self.assertEqual(pipe.gh.issues[added[0]]["title"], "Added part")
        self.assertEqual(pipe.gh.issues[8]["state"], "closed")
        self.assertEqual(pipe.gh.issues[8]["state_reason"], "not_planned")
        self.assertEqual(pipe.gh.issues[6]["state"], "open")
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "split")
        pipe.check(quiet=True)

    def test_a_rewritten_part_that_is_itself_split_revises_its_split_and_names_the_chain(self):
        asked = [{"question": "Which port?", "options": ["80", "8080"], "recommended": 0}]
        plans = {}

        def entries(pipe, number, changed):
            """The revision of `number`: each of its parts, the first one changed."""
            subs = [sub["number"] for sub in pipe.gh.sub_issues(number)]
            return [
                {
                    "title": f"Part {part}",
                    "body": f"Do {part}{' as the writer asks' if at == 0 and changed else ''}.",
                    "depends_on": [],
                    "part": part,
                    **({"changed": True} if at == 0 and changed else {}),
                }
                for at, part in enumerate(subs)
            ]

        def two(name):
            return [
                {"title": f"{name} {n}", "body": f"Do {name} {n}.", "depends_on": []}
                for n in (1, 2)
            ]

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return done()
            number = int(inputs["number"])
            again = next(plans.setdefault(number, itertools.count())) > 0
            level = len(autopilot._ancestors(pipe.gh, number))
            if level >= 2:
                return plan(questions=asked)
            if again:
                return plan(too_large=True, split=entries(pipe, number, changed=True))
            return plan(too_large=True, split=two(f"Level {level} part"))

        pipe = Pipeline(self, config(merge={"auto": False}), script)
        pipe.issue(5)
        pipe.play()
        top = [sub["number"] for sub in pipe.gh.sub_issues(5)]
        self.assertEqual(len(top), 2)
        first, second = top
        leaves = {part: [sub["number"] for sub in pipe.gh.sub_issues(part)] for part in top}
        self.assertTrue(all(len(found) == 2 for found in leaves.values()))
        leaf, other_leaf = leaves[first]
        before = len(pipe.played)
        started = {
            n: len(pipe.gh.comments_matching(n, "autopilot started"))
            for n in (second, *leaves[second], other_leaf)
        }
        comment = self.writer_comments(pipe)
        pipe.play()
        played = [(command, number) for command, number, _ in pipe.played[before:]]
        # One re-plan for each level of the changed branch, and nothing in the other branch.
        self.assertEqual(played, [("plan", 5), ("plan", first), ("plan", leaf)])
        for untouched in (second, *leaves[second], other_leaf):
            self.assertFalse(pipe.gh.comments_matching(untouched, "nexkit:part-change"))
            self.assertEqual(
                len(pipe.gh.comments_matching(untouched, "autopilot started")), started[untouched]
            )
        # The first level carries no chain: `#5`'s change led straight to the part.
        [middle] = pipe.gh.comments_matching(first, "nexkit:part-change")
        self.assertEqual(state.part_change_record(middle)["parent"], 5)
        self.assertNotIn("chain", state.part_change_record(middle))
        # The leaf two levels down names the chain, with a link for each step.
        [started] = pipe.gh.comments_matching(leaf, "autopilot started `/nexkit plan`")
        for expected in (
            f"[#5 changed]({comment['html_url']})",
            f"so part [#{first} changed](",
            f"so part [#{leaf} changed](",
            "`@alice`",
        ):
            self.assertIn(expected, started["body"])
        # Each step links the change that it names, and the last one links the leaf's own comment.
        [change] = pipe.gh.comments_matching(leaf, "nexkit:part-change")
        self.assertIn(f"[#{leaf} changed]({change['html_url']})", started["body"])
        record = state.part_change_record(change)
        self.assertEqual(record["parent"], first)
        self.assertEqual([step["issue"] for step in record["chain"]], [5])
        self.assertEqual(record["chain"][0]["link"], comment["html_url"])
        self.assertEqual(record["cause"], middle["html_url"])
        self.assertIn(f"[#{first} changed]({middle['html_url']})", started["body"])
        pipe.check(quiet=True)

    def test_a_writers_change_to_a_split_issue_plans_a_waiting_part_again_and_carries_on_a_pull(
        self,
    ):
        def revision(pipe):
            first, second, third = (sub["number"] for sub in pipe.gh.sub_issues(5))
            return [
                {
                    "title": "Part 1",
                    "body": "Do 1 as the writer asks.",
                    "depends_on": [],
                    "part": first,
                    "changed": True,
                },
                {
                    "title": "Part 2",
                    "body": "Do 2 as the writer asks.",
                    "depends_on": [],
                    "part": second,
                    "changed": True,
                },
                {"title": "Part 3", "body": "Do 3.", "depends_on": [], "part": third},
            ]

        # Part 6 has an open pull request, and parts 7 and 8 wait for a person at their plans.
        pipe = self.revised_split(revision, merge=False, ask=lambda number: number != 6)
        [pull] = pipe.gh.pulls
        self.assertEqual(pipe.gh.pulls[pull]["state"], "open")
        self.writer_comments(pipe)
        # Merging would happen at once if nothing held the pull request back.
        pipe.cfg["merge"]["auto"] = True
        before = len(pipe.played)
        pipe.play()
        played = [(command, number) for command, number, _ in pipe.played[before:]]
        # Part 7 is planned again with its new text, though its plan waited for a person.
        self.assertIn(("plan", 7), played)
        # Part 6's pull request gets a fix round that carries the change on, before its merge.
        fixes = [d["inputs"] for d in pipe.gh.dispatches if d["inputs"]["command"] == "fix"]
        self.assertEqual(
            [(f["number"], f["auto"]) for f in fixes], [(str(pull), "autopilot,requirements")]
        )
        # The round's note names the writer and the parent's change, and shows what changed.
        [fix] = fixes
        self.assertIn("`@alice`", fix["note"])
        self.assertIn("#5 changed, so NexKit rewrote the text of this part", fix["note"])
        self.assertIn("+Do 1 as the writer asks.", fix["note"])
        # The pull request merges only at the end of that round, which carried the change on.
        rounds = [(c, n, outcome) for c, n, outcome in pipe.played[before:] if n == pull]
        self.assertEqual(rounds, [("fix", pull, "merged")])
        self.assertEqual([found[0] for found in pipe.gh.merged], [pull])
        # Part 8, which the revision left as it was, has no change comment and starts nothing.
        self.assertFalse(pipe.gh.comments_matching(8, "nexkit:part-change"))
        self.assertNotIn(("plan", 8), played)
        self.assertEqual(len(pipe.gh.comments_matching(6, "nexkit:part-change")), 1)
        self.assertEqual(len(pipe.gh.comments_matching(7, "nexkit:part-change")), 1)
        self.assertNotIn("requirementsChanged", item_state.read(pipe.gh, 6)[1])
        pipe.check(quiet=True)

    def test_a_part_with_an_open_pull_request_that_the_new_plan_drops_stays_and_waits_for_a_person(
        self,
    ):
        def revision(pipe):
            _, second, third = (sub["number"] for sub in pipe.gh.sub_issues(5))
            return [
                {"title": "Part 2", "body": "Do 2.", "depends_on": [], "part": second},
                {"title": "Part 3", "body": "Do 3.", "depends_on": [], "part": third},
            ]

        # Without `merge.auto`, part 6's pull request waits for a person, and parts 7 and 8 ask.
        pipe = self.revised_split(revision, merge=False, ask=lambda number: number != 6)
        pull = next(iter(pipe.gh.pulls))
        self.assertEqual(pipe.gh.pulls[pull]["state"], "open")
        self.writer_comments(pipe)
        pipe.play()
        # The part and its pull request stay open, and `#5` waits for a person, naming the part.
        self.assertEqual(pipe.gh.issues[6]["state"], "open")
        self.assertEqual(pipe.gh.pulls[pull]["state"], "open")
        self.assertEqual(pipe.gh.issues[7]["state"], "open")
        step = autopilot.assess(
            pipe.gh, pipe.cfg, pipe.gh.issue(5), autopilot.nexkit_pulls(pipe.gh)
        )
        self.assertEqual((step["state"], step["person"]), ("waits", True), step)
        self.assertTrue(step["reason"].startswith(autopilot.KEPT_PART_DO.format(part=6)), step)
        self.assertIn("#6", step["reason"])
        self.assertTrue(step["mentioned"])
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "split")
        pipe.check(quiet=True)
        # Once the part closes, `#5` goes back to waiting on its parts, with no person.
        pipe.gh.close_issue(6, "not_planned")
        step = autopilot.assess(
            pipe.gh, pipe.cfg, pipe.gh.issue(5), autopilot.nexkit_pulls(pipe.gh)
        )
        self.assertEqual(step["reason"], autopilot.PARENT_WAIT)
        self.assertFalse(step["person"])

    def test_a_part_whose_round_ran_while_the_split_changed_merges_after_the_re_plan(self):
        seen = {}
        written = []

        def during(pipe, inputs):
            # A writer changes `#5` while part 6's implement round runs, once its pull request
            # is open.
            found = done()
            if inputs["command"] == "go" and inputs["number"] == "6" and not written:
                found["meanwhile"] = lambda pipe, pull: written.append(self.writer_comments(pipe))
            return found

        def revision(pipe):
            # What the merge and the round of the part's pull request look like while the new
            # plan of `#5` is made: the round ended, its merge waits.
            [pull] = pipe.gh.pulls
            seen["merged"] = list(pipe.gh.merged)
            seen["outcome"] = pipe.gh.run_comments(pull)[-1]["run"]["outcome"]
            seen["checks"] = pipe.gh.run_comments(pull)[-1]["run"].get("verdict")
            first, second, third = (sub["number"] for sub in pipe.gh.sub_issues(5))
            return [
                {"title": f"Part {n}", "body": f"Do {n}.", "depends_on": [], "part": part}
                for n, part in enumerate((first, second, third), 1)
            ]

        pipe = self.revised_split(revision, ask=lambda number: number != 6, during=during)
        self.assertEqual(len(written), 1)
        # The round ended and recorded its review, and only its merge waited.
        self.assertEqual(
            seen, {"merged": [], "outcome": autopilot.SPLIT_WAITING, "checks": "approve"}
        )
        # The re-plan changed no part, and then the unchanged part merged without a new round.
        self.assertEqual(
            [(c, n) for c, n, _ in pipe.played if n == 6],
            [("plan", 6), ("go", 6)],
        )
        self.assertEqual(len(pipe.gh.merged), 1)
        self.assertEqual(
            (pipe.gh.issues[6]["state"], pipe.gh.issues[6]["state_reason"]), ("closed", "completed")
        )
        self.assertEqual([pipe.gh.issues[n]["state"] for n in (7, 8)], ["open", "open"])
        self.assertFalse(pipe.gh.comments_matching(6, "@olivia"))
        pipe.check(quiet=True)

    def part_whose_merge_reads_the_issues_above(self, stop):
        """A pipeline in which autopilot split `#5` into two parts and part 6's round passes and
        is approved, while its merge's read of the issues above meets `stop` (see
        `Pipeline.run`). Played until it rests."""
        parts = [
            {"title": "First part", "body": "A.", "depends_on": []},
            {"title": "Second part", "body": "B.", "depends_on": [1]},
        ]

        def script(pipe, inputs):
            number = inputs["number"]
            if inputs["command"] == "plan":
                return plan(too_large=True, split=parts) if number == "5" else plan()
            if inputs["command"] == "go" and number == "6":
                return {**done(), "split_stopped": stop}
            return done()

        pipe = Pipeline(self, config(merge={"auto": True}), script)
        pipe.issue(5)
        pipe.play()
        return pipe

    def test_a_rate_limit_at_the_read_of_the_issues_above_waits_and_merges_after_it(self):
        pipe = self.part_whose_merge_reads_the_issues_above("rate_limit")
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played if n == 6],
            [("plan", 6, "planned"), ("go", 6, "merged")],
        )
        pull = min(pipe.gh.pulls)
        self.assertEqual([m[0] for m in pipe.gh.merged].count(pull), 1)
        self.assertEqual(
            (pipe.gh.issues[6]["state"], pipe.gh.issues[6]["state_reason"]), ("closed", "completed")
        )
        # The ⏸️ line was shown on the round's comment while the job waited.
        self.assertEqual(len(pipe.paused), 1)
        self.assertIn("API rate limit", pipe.paused[0])
        # Nobody was mentioned, and no command or approval carried it on.
        for number in (6, 7, pull):
            self.assertFalse(pipe.gh.comments_matching(number, "@olivia"), number)
            self.assertFalse(pipe.gh.comments_matching(number, host.UNFIT_DO), number)
        # The only reviews are NexKit's own, one for each part's round, and none repeats it.
        reviews = [r for r in pipe.gh.created_reviews if r["pr"] == pull]
        self.assertEqual(len(reviews), 1)
        self.assertTrue(reviews[0]["body"].startswith("<!-- nexkit:review-run"))
        sent = [d["inputs"] for d in pipe.gh.dispatches if d["inputs"]["number"] == "6"]
        commands = [inputs["command"] for inputs in sent]
        self.assertEqual([c for c in commands if c != "step"], ["plan", "go"])
        pipe.check(quiet=True)

    def test_an_error_that_does_not_end_by_itself_at_that_read_stops_the_merge_for_a_person(self):
        message = "Resource not accessible by integration"
        pipe = self.part_whose_merge_reads_the_issues_above(GitHubError(403, message))
        self.assertEqual(
            [(c, n, o) for c, n, o in pipe.played if n == 6],
            [("plan", 6, "planned"), ("go", 6, "merge_refused")],
        )
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(pipe.gh.issues[6]["state"], "open")
        [pull] = pipe.gh.pulls
        [mention] = pipe.gh.comments_matching(pull, "@olivia")
        self.assertIn(message, mention["body"])
        self.assertIn("/nexkit review", mention["body"])
        self.assertFalse([c for c in pipe.gh.run_comments(pull) if c["run"].get("limited")])

    def test_an_approval_whose_merge_meets_a_rate_limit_waits_and_merges_after_it(self):
        pipe = self.part_whose_merge_reads_the_issues_above(
            GitHubError(403, "Resource not accessible by integration")
        )
        [pull] = pipe.gh.pulls
        # The one request for a person. The approval's own line in the round's comment names
        # the approver, as for every approval, and asks nothing.
        asked = len(pipe.gh.comments_matching(pull, "a person is needed"))
        self.assertEqual(asked, 1)
        reset = datetime(2026, 12, 18, 1, 1, tzinfo=UTC)
        limit = GitHubError(403, "API rate limit exceeded for installation ID 1.", reset)
        with mock.patch.object(autopilot, "split_above", side_effect=limit):
            pipe.approve(pull=pull)
            pipe.drain()
        self.assertEqual(pipe.gh.merged, [])
        self.assertEqual(pipe.gh.run_comments(pull)[-1]["run"]["outcome"], "split_waiting")
        body = pipe.gh.run_comments(pull)[-1]["body"]
        self.assertIn("API rate limit exceeded for installation ID 1.", body)
        self.assertIn(f"{reset:%H:%M} UTC", body)
        self.assertEqual(len(pipe.gh.comments_matching(pull, "a person is needed")), asked)
        self.assertNotIn("attention", pipe.gh.run_comments(pull)[-1]["run"])
        self.assertEqual(len(pipe.gh.comments_matching(6, "@olivia")), 0)
        # The engine heard nothing, so the part's pending `accept` still answers the merge.
        kinds = [a["kind"] for a in item_state.read(pipe.gh, 6)[1]["pending"]]
        self.assertIn("accept", kinds)
        reviews = len(pipe.gh.pr_reviews[pull])
        commands = len(pipe.gh.dispatches)
        pipe.play()
        self.assertEqual([m[0] for m in pipe.gh.merged].count(pull), 1)
        self.assertEqual(
            (pipe.gh.issues[6]["state"], pipe.gh.issues[6]["state_reason"]), ("closed", "completed")
        )
        self.assertEqual(len(pipe.gh.comments_matching(pull, "a person is needed")), asked)
        self.assertEqual(len(pipe.gh.pr_reviews[pull]), reviews)
        sent = [d["inputs"] for d in pipe.gh.dispatches[commands:] if d["inputs"]["number"] == "6"]
        later = [inputs["command"] for inputs in sent]
        self.assertTrue(later)
        self.assertTrue(all(command in ("step", "autopilot") for command in later), later)
        pipe.check(quiet=True)

    def test_a_merged_part_stays_merged_and_untouched_when_the_new_plan_adds_a_part(self):
        def revision(pipe):
            first, second, third = (sub["number"] for sub in pipe.gh.sub_issues(5))
            return [
                {"title": "Part 1", "body": "Do 1.", "depends_on": [], "part": first},
                {"title": "Part 2", "body": "Do 2.", "depends_on": [], "part": second},
                {"title": "Part 3", "body": "Do 3.", "depends_on": [], "part": third},
                {"title": "Added part", "body": "Do 4.", "depends_on": [], "part": 0},
            ]

        # Part 6 runs to its merge, and parts 7 and 8 wait for a person.
        pipe = self.revised_split(revision, ask=lambda number: number != 6)
        self.assertEqual(pipe.gh.issues[6]["state"], "closed")
        self.assertEqual(pipe.gh.issues[6]["state_reason"], "completed")
        merged = [pull for pull in pipe.gh.pulls.values() if pull["merged"]]
        self.assertEqual(len(merged), 1)
        comments = len(pipe.gh.comments(6))
        body = pipe.gh.issues[6]["body"]
        self.writer_comments(pipe)
        pipe.play()
        # The merged part stays merged and closed, with no new comment and its text as it was.
        self.assertEqual(pipe.gh.issues[6]["state"], "closed")
        self.assertEqual(pipe.gh.issues[6]["state_reason"], "completed")
        self.assertEqual(len(pipe.gh.comments(6)), comments)
        self.assertEqual(pipe.gh.issues[6]["body"], body)
        self.assertTrue(all(pull["merged"] for pull in merged))
        # The new part is filed, and the parts that stay are still open.
        added = [sub for sub in pipe.gh.sub_issues(5) if sub["number"] > 8]
        self.assertEqual([sub["title"] for sub in added], ["Added part"])
        self.assertEqual([pipe.gh.issues[n]["state"] for n in (7, 8)], ["open", "open"])
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "split")
        pipe.check(quiet=True)

    def test_a_parent_that_was_not_closed_after_its_last_part_is_closed_by_a_sweep(self):
        parts = [
            {"title": "First part", "body": "A.", "depends_on": []},
            {"title": "Second part", "body": "B.", "depends_on": [1]},
        ]

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                number = int(inputs["number"])
                return plan(too_large=True, split=parts) if number == 5 else plan()
            return done()

        pipe = Pipeline(self, config(close_parent_issues=True), script)
        pipe.issue(5)
        # GitHub refuses the close that follows the last part's merge, once.
        real, refused = pipe.gh.close_issue, []

        def close_issue(number, reason="completed"):
            if number == 5 and not refused:
                refused.append(number)
                raise GitHubError(502, "Bad Gateway")
            return real(number, reason)

        pipe.gh.close_issue = close_issue
        played = pipe.play()
        self.assertEqual(refused, [5])
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6, 7)), played)
        self.assertEqual(len(pipe.gh.comments_matching(5, "<!-- nexkit:parent-closed -->")), 1)
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_plan_too_large_without_parts_plans_once_more_then_waits(self):
        def script(pipe, inputs):
            return plan(too_large=True)

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5)])
        notes = [
            d["inputs"]["note"] for d in pipe.gh.dispatches if d["inputs"]["command"] == "plan"
        ]
        self.assertEqual(notes, ["", autopilot.PARTS_NOTE])
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia a person is needed")), 1)
        # When the plan asked for again suggests parts, each part is carried through.
        parts = [
            {"title": "First part", "body": "A.", "depends_on": []},
            {"title": "Second part", "body": "B.", "depends_on": [1]},
        ]
        plans = itertools.count()

        def splits(pipe, inputs):
            if inputs["command"] == "plan" and inputs["number"] == "5":
                return plan(too_large=True, split=parts if next(plans) else ())
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(close_parent_issues=True), splits)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(played[:3], [("plan", 5), ("plan", 5), ("plan", 6)])
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6, 7)), played)
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))

    def test_a_split_with_too_many_parts_plans_again_for_fewer_and_never_files_it_cut(self):
        many = [
            {"title": f"Part {n}", "body": f"Do {n}.", "depends_on": []}
            for n in range(1, state.MAX_PARTS + 3)
        ]
        fewer = many[:2]
        plans = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] == "plan" and inputs["number"] == "5":
                return plan(too_large=True, split=many if next(plans) == 0 else fewer)
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(close_parent_issues=True), script)
        pipe.issue(5)
        played = pipe.play()
        self.assertEqual(played[:3], [("plan", 5), ("plan", 5), ("plan", 6)])
        notes = [
            d["inputs"]["note"]
            for d in pipe.gh.dispatches
            if d["inputs"]["number"] == "5" and d["inputs"]["command"] != "step"
        ]
        note = autopilot.FEWER_NOTE.format(parts=len(many), most=state.MAX_PARTS)
        self.assertEqual(notes, ["", note])
        self.assertEqual(issues(pipe), [5, 6, 7])  # the long split filed nothing
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6, 7)), played)
        self.assertFalse(pipe.gh.comments_matching(5, "a person is needed"))
        # A plan that has too many parts again waits for a person, once.
        pipe = Pipeline(self, config(), lambda pipe, inputs: plan(too_large=True, split=many))
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("plan", 5)])
        self.assertEqual(issues(pipe), [5])
        self.assertEqual(len(pipe.gh.comments_matching(5, "@olivia a person is needed")), 1)

    def hand_split(self, extra=()):
        """The issues 1, 2, 3 and 4, each a part of the one before as NexKit's App filed them, so
        that 4 is at the deepest level of parts. Its plan is too large, so it waits for a person,
        who files the sub-issues 5, 6 and 7 of it by hand, and the `extra` ones. Gives the
        pipeline, with the sub-issues open."""

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan(too_large=True) if inputs["number"] == "4" else plan()
            return done()

        pipe = Pipeline(self, config(close_parent_issues=True), script)
        pipe.issue(1)
        for child, parent in ((2, 1), (3, 2), (4, 3)):
            body = f"<!-- nexkit:part {parent} -->\nDo."
            pipe.issue(child, user=BOT_LOGIN, body=body)
            pipe.gh.parents[child] = parent
        for parent in (3, 2, 1):
            split_stored(pipe.gh, pipe.cfg, parent)
        # Not `play`, whose check wants every issue above 4 to wait for an issue with a number.
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        self.assertEqual({number for _, number, _ in pipe.played}, {4})
        self.assertEqual(item_state.read(pipe.gh, 4)[1]["state"], "awaitingApproval")
        for number in (5, 6, 7, *extra):
            pipe.gh.add_issue(number, title=f"Part {number}", user="olivia", milestone=1)
            pipe.gh.parents[number] = 4
        return pipe

    def state_split(self, pipe, parts=()):
        body = "/nexkit split " + " ".join(f"#{n}" for n in parts)
        comment = pipe.gh.human_comment(4, body.strip(), "olivia", "OWNER")
        decision = {
            "task": "split",
            "issue": 4,
            "parts": list(parts),
            "actor": "olivia",
            "comment_id": comment["id"],
        }
        maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")

    def test_a_writers_split_at_the_deepest_level_closes_the_parent_after_its_last_part(self):
        pipe = self.hand_split()
        self.state_split(pipe)
        # The parts run as autopilot takes them, and the parent's state holds them after the first.
        played = pipe.play()
        self.assertEqual({number for _, number in played}, {4, 5, 6, 7})
        # Each closed part's own run, which the pipeline does not play, sends its end to 4's queue.
        for number in (5, 6, 7):
            decision = {"task": "parents", "issue": number}
            maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")
        pipe.drain()
        doc = item_state.read(pipe.gh, 4)[1]
        held = [p["item"] for p in doc["parts"]]
        self.assertEqual((doc["state"], held), ("accepted", ["5", "6", "7"]))
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (4, 5, 6, 7)), played)
        self.assertEqual(pipe.gh.issues[4]["state_reason"], "completed")
        self.assertEqual(len(pipe.gh.comments_matching(4, "<!-- nexkit:parent-closed -->")), 1)
        # The parents above it close by the same rules, one after the other.
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (1, 2, 3)))

    def test_an_open_sub_issue_that_the_split_does_not_name_keeps_the_parent_open(self):
        pipe = self.hand_split(extra=(8,))
        self.state_split(pipe, [5, 6, 7])
        for number in (5, 6, 7):
            pipe.gh.issues[number].update(state="closed", state_reason="completed")
            maintain(pipe.gh, {"task": "part_ended", "issue": 4, "part": number}, pipe.cfg)
            decision = {"task": "parents", "issue": number}
            maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")
        # The parts that the comment names are closed, and 8, which it does not, is open.
        self.assertEqual(pipe.gh.issues[4]["state"], "open")
        self.assertFalse(pipe.gh.comments_matching(4, "<!-- nexkit:parent-closed -->"))
        self.assertEqual(item_state.read(pipe.gh, 4)[1]["state"], "awaitingApproval")

    def test_a_parent_missing_parts_of_its_plan_waits_when_its_sub_issues_close(self):
        parts = [{"title": f"Part {n}", "body": f"Do {n}.", "depends_on": []} for n in (1, 2, 3)]

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                number = int(inputs["number"])
                return plan(too_large=True, split=parts) if number == 5 else plan()
            return done()

        pipe = Pipeline(self, config(close_parent_issues=True), script)
        pipe.issue(5)
        # GitHub refuses the third part: the split stops after two.
        real = pipe.gh.create_issue

        def create_issue(title, *args, **kw):
            if title == "Part 3":
                raise GitHubError(422, "Validation Failed")
            return real(title, *args, **kw)

        pipe.gh.create_issue = create_issue
        played = pipe.play()
        self.assertEqual(issues(pipe), [5, 6, 7])
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (6, 7)), played)
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        self.assertFalse(pipe.gh.comments_matching(5, "<!-- nexkit:parent-closed -->"))
        self.assertEqual(len(pipe.gh.comments_matching(5, "<!-- nexkit:parent-unfiled -->")), 1)
        mention = pipe.gh.comments_matching(5, "@olivia a person is needed")
        self.assertEqual(len(mention), 1)
        self.assertIn("Its plan lists 3 parts, but it has 2 sub-issues.", mention[0]["body"])

    def closed_parts_under_a_stored_issue(self, script, grandparent):
        """The issue 5, stored before it had sub-issues, whose sub-issues 6 and 7 are closed as
        completed. With `grandparent`, 5 is a part of the issue 4, which autopilot split. 5 waits
        for a person before its plan, for its stored state holds no split."""
        pipe = Pipeline(self, config(close_parent_issues=True), script)
        pipe.issue(5)
        pipe.issue(6, state="closed", reason="completed")
        pipe.issue(7, state="closed", reason="completed")
        pipe.gh.parents.update({6: 5, 7: 5})
        if grandparent:
            pipe.issue(4)
            pipe.gh.parents[5] = 4
            split_stored(pipe.gh, pipe.cfg, 4)
        _, steps = autopilot.preview(pipe.gh, pipe.cfg)
        [step] = [s for s in steps if s["number"] == 5]
        self.assertEqual(step["state"], "waits")
        self.assertIn("The parent's stored state holds no split", step["reason"])
        return pipe

    def test_a_parent_whose_own_plan_found_no_change_is_closed_by_that_plan(self):
        finding = "The behaviour already exists on main."

        def script(pipe, inputs):
            return plan(no_change=finding)

        pipe = self.closed_parts_under_a_stored_issue(script, True)
        inputs = {"command": "plan", "number": "5", "note": "", "auto": ""}
        pipe.dispatched("nexkit.yml", "main", inputs)
        self.assertEqual(pipe.play(), [("plan", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        self.assertEqual(pipe.gh.issues[5]["state_reason"], "completed")
        [closing] = pipe.gh.comments_matching(5, "NexKit autopilot closes this issue")
        self.assertIn(finding, closing["body"])
        self.assertEqual(pipe.gh.issues[4]["state"], "closed")
        self.assertEqual(len(pipe.gh.comments_matching(4, "<!-- nexkit:parent-closed -->")), 1)

    def test_a_parent_whose_own_plan_needs_a_change_still_waits_for_a_person(self):
        def script(pipe, inputs):
            return plan()

        pipe = self.closed_parts_under_a_stored_issue(script, False)
        inputs = {"command": "plan", "number": "5", "note": "", "auto": ""}
        pipe.dispatched("nexkit.yml", "main", inputs)
        self.assertEqual(pipe.play(), [("plan", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        # The plan needs a change, so the engine does not end the issue, and no `go` ran.
        self.assertNotEqual(item_state.read(pipe.gh, 5)[1]["state"], "noChange")
        mentions = pipe.gh.comments_matching(5, "@olivia a person is needed")
        self.assertIn("The parent's stored state holds no split", mentions[-1]["body"])

    def parts_of_a_parent(self, cfg):
        """The parent 1 with the completed part 2 and the open part 5, stored in its split state,
        and the part 5 closed as completed after it."""
        gh = FakeGitHub()
        gh.add_milestone(1)
        gh.add_issue(1, title="Epic", milestone=1)
        gh.add_issue(2, title="Part", state="closed", reason="completed", milestone=1)
        gh.add_issue(5, title="Part", milestone=1)
        gh.parents.update({2: 1, 5: 1})
        split_stored(gh, cfg, 1)
        self.assertEqual(item_state.read(gh, 1)[1]["state"], "split")
        gh.close_issue(5, "completed")
        return gh

    def close_a_part(self, gh, cfg):
        """The `issues: closed` run of the part 5, as the part's group runs it, and the `step`
        run that it sent into the parent's group. Returns the calls that the first made to
        `item_state.apply` and `item_state.write`, and the lines of both."""
        stored = item_state.read(gh, 1)[1]["revision"]
        calls = []

        def spied(real):
            def spy(client, number, *args, **kwargs):
                calls.append(number)
                return real(client, number, *args, **kwargs)

            return spy

        before = copy.deepcopy(gh.issue_comments)
        decision = {"action": "maintain", "task": "parents", "issue": 5}
        with (
            mock.patch.object(item_state, "apply", spied(item_state.apply)),
            mock.patch.object(item_state, "write", spied(item_state.write)),
        ):
            first = maintain(gh, decision, cfg, workflow="nexkit.yml", ref="main")
        # The part's run never stores the parent's state.
        self.assertNotIn(1, calls)
        self.assertEqual(
            [c for c in gh.issue_comments[1] if "nexkit:item-state" in c["body"]],
            [c for c in before[1] if "nexkit:item-state" in c["body"]],
        )
        [step] = [d["inputs"] for d in gh.dispatches if d["inputs"]["command"] == "step"]
        self.assertEqual((step["number"], step["note"]), ("1", "part 5"))
        self.assertEqual(queue_item(gh, "workflow_dispatch", {"inputs": step}), 1)
        self.assertEqual(item_state.read(gh, 1)[1]["revision"], stored)
        from tests.support import play_steps

        return first, play_steps(gh, cfg)

    def test_the_last_part_s_close_ends_its_parent_through_the_parent_s_stored_state(self):
        cfg = config(close_parent_issues=True)
        gh = self.parts_of_a_parent(cfg)
        stored = item_state.read(gh, 1)[1]["revision"]
        first, played = self.close_a_part(gh, cfg)
        self.assertIn("Closed #1 as completed: all its sub-issues are closed.", first)
        self.assertIn("Sent the end of #5 to #1's queue.", first)
        # The step run of the parent's group stores the end, and writes nothing else on GitHub.
        self.assertEqual(played[0], ["Recorded the end of #5 in #1's state: close."])
        _, doc = item_state.read(gh, 1)
        # The end is the revision after the stored one, and the result of the parent's `close` the
        # one after that: the parent is closed, so no `close` waits in its outbox.
        self.assertEqual((doc["revision"], doc["state"]), (stored + 2, "accepted"))
        self.assertIn("part-1-5", doc["recentEvents"])
        self.assertFalse(any(action["kind"] == "close" for action in doc["pending"]))
        self.assertEqual(doc["pending"], [])
        self.assertEqual(gh.issues[1]["state"], "closed")
        self.assertEqual(len(gh.comments_matching(1, "<!-- nexkit:parent-closed -->")), 1)

    def test_without_close_parent_issues_a_parent_s_stored_end_waits_for_a_person(self):
        cfg = config(close_parent_issues=False)
        gh = self.parts_of_a_parent(cfg)
        stored = item_state.read(gh, 1)[1]["revision"]
        first, played = self.close_a_part(gh, cfg)
        self.assertNotIn("Closed #1", " ".join(first))
        _, doc = item_state.read(gh, 1)
        self.assertEqual((doc["revision"], doc["state"]), (stored + 1, "split"))
        self.assertIn("part-1-5", doc["recentEvents"])
        self.assertEqual(doc["attention"]["reason"], "splitIncomplete")
        self.assertEqual(gh.issues[1]["state"], "open")

    def test_a_stopped_go_plans_again_once_a_person_answers_or_its_blocker_closes(self):
        def script():
            gos = itertools.count()

            def play(pipe, inputs):
                if inputs["command"] == "plan":
                    return plan()
                # The first go of `#5` asks to wait for another issue, with no recommendation.
                if inputs["number"] == "5" and next(gos) < 1:
                    return blocked(recommended=0)
                return done()

            return play

        pipe = Pipeline(self, config(), script())
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        # Nothing changed since the stop: hours of sweeps start nothing.
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        pipe.gh.human_comment(5, "The artifacts are in the release; use those.")
        played = pipe.play()
        self.assertEqual(played, [("plan", 5), ("go", 5), ("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        # The same stop, after which a person marks the issue it waits for as its blocker.
        pipe = Pipeline(self, config(), script())
        comment = pipe.gh.comment

        def stamped(number, body):
            made = comment(number, body)
            made["created_at"] = autopilot.iso(datetime.now(autopilot.UTC))
            return made

        pipe.gh.comment = stamped
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        pipe.issue(7)
        pipe.gh.blockers[5] = [7]
        played = pipe.play()
        self.assertEqual(played[2:], [("plan", 7), ("go", 7), ("plan", 5), ("go", 5)])
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 7)))

    def waiting_go(self, recommended):
        """A pipeline whose issue 4 asks a question with no recommended option, so it waits for a
        person, and whose issue 5's first go blocks with an option that waits for issue 4."""
        asked = [{"question": "Which port?", "options": ["80", "8080"], "recommended": 0}]
        plans, gos = [], itertools.count()

        def script(pipe, inputs):
            number = int(inputs["number"])
            if inputs["command"] == "plan":
                plans.append(number)
                return plan(questions=asked) if number == 4 and plans.count(4) == 1 else plan()
            if number == 5 and next(gos) < 1:
                found = blocked(recommended=recommended)
                question = found["agent"]["output"]["questions"][0]
                question["waits_for"] = [{"option": 1, "issue": 4}]
                return found
            return done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(4)
        pipe.issue(5)
        return pipe

    def test_an_answer_that_waits_for_an_open_issue_holds_the_go_until_it_closes(self):
        pipe = self.waiting_go(recommended=1)
        played = pipe.play()
        self.assertEqual(pipe.gh.blockers[5], [4])
        self.assertEqual(played.count(("go", 5)), 1)
        self.assertNotIn(("go", 4), played)
        # Hours of sweeps start nothing while issue 4 is open.
        self.assertEqual(pipe.play(), played)
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        # The person answers issue 4, which goes on and closes. Issue 5's go then runs again by
        # itself, with autopilot's answers.
        at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        pipe.gh.human_comment(4, "Use port 8080.", at=at)
        played = pipe.play()
        self.assertIn(("go", 4), played)
        self.assertEqual(played.count(("go", 5)), 2)
        self.assertLess(played.index(("go", 4)), len(played) - 1 - played[::-1].index(("go", 5)))
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        bodies = " ".join(c["body"] for c in pipe.gh.comments(5))
        self.assertIn("answers for the owner", bodies)

    def test_a_writer_s_pick_of_an_option_that_waits_for_an_open_issue_holds_the_round(self):
        pipe = self.waiting_go(recommended=0)
        played = pipe.play()
        self.assertEqual(pipe.gh.blockers[5], [])
        self.assertEqual(played.count(("go", 5)), 1)
        at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        # Text that says more than the option is a note for the next round, not a pick.
        other = self.waiting_go(recommended=0)
        other.play()
        other.gh.human_comment(5, "Someone with gh downloads them, please.", at=at)
        other.take_run(5)
        self.assertEqual(other.gh.blockers[5], [])
        pipe.gh.human_comment(5, "Someone with gh downloads them", at=at)
        pipe.take_run(5)
        self.assertEqual(pipe.gh.blockers[5], [4])
        played = pipe.play()
        self.assertEqual(played.count(("plan", 5)), 1)
        self.assertEqual(played.count(("go", 5)), 1)
        self.assertNotIn(("go", 4), played)
        # Issue 4 is answered and closes: issue 5 is planned again with the answer, then goes.
        pipe.gh.human_comment(4, "Use port 8080.", at=at)
        played = pipe.play()
        self.assertEqual(played.count(("plan", 5)), 2)
        self.assertEqual(played.count(("go", 5)), 2)
        self.assertLess(played.index(("go", 4)), played.index(("plan", 5), played.index(("go", 4))))
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_a_part_stored_while_its_blocker_was_open_plans_once_the_blocker_closed(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.issue(6)
        pipe.gh.blockers[6] = [5]
        # The part's first state is stored while `#5` is open, so it waits for it.
        pipe.take_run(6)
        stored = item_state.read(pipe.gh, 6)[1]
        waits = [w["on"] for w in stored["waits"] if w["for"] == "blocker"]
        self.assertEqual(waits, ["5"])
        played = pipe.play()
        self.assertLess(played.index(("go", 5)), played.index(("plan", 6)))
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6)))
        bodies = " ".join(c["body"] for c in pipe.gh.comments(6))
        self.assertNotIn("Report a NexKit issue", bodies)
        self.assertNotIn("The engine starts no plan", bodies)

    def test_a_go_that_ended_in_an_agent_error_plans_again_only_after_a_comment(self):
        def script():
            gos = itertools.count()

            def play(pipe, inputs):
                if inputs["command"] == "plan":
                    return plan()
                # The first go of `#5` ends in an agent error.
                if inputs["number"] == "5" and next(gos) < 1:
                    return error()
                return done()

            return play

        pipe = Pipeline(self, config(), script())
        pipe.issue(5)
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        # Nothing changed since the error: hours of sweeps start nothing, and the issue stays open.
        self.assertEqual(pipe.play(), [("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        pipe.gh.human_comment(5, "The cause is fixed; try again.")
        played = pipe.play()
        self.assertEqual(played, [("plan", 5), ("go", 5), ("plan", 5), ("go", 5)])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")

    def test_the_null_scope_runs_two_milestones_at_once_with_a_blocker_across_them(self):
        # Issue 6 keeps failing its checks, so it waits for a person; the others go on.
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            pull = pipe.gh.pulls.get(int(inputs["number"]))
            number = issue_from_branch(pull["head"]["ref"]) if pull else int(inputs["number"])
            return done(checks=number != 6)

        pipe = Pipeline(self, config(autopilot={"scope": None}), script)
        pipe.gh.add_milestone(2)
        pipe.issue(5)
        pipe.gh.add_issue(6, title="Issue 6", milestone=2)
        pipe.gh.add_issue(7, title="Issue 7", milestone=2)
        pipe.gh.add_issue(8, title="Issue 8")
        pipe.gh.blockers[7] = [5]  # `milestone 2` waits for `milestone 1`
        played = pipe.play()
        self.assertEqual(played[:3], [("plan", 5), ("plan", 6), ("plan", 8)])
        self.assertLess(played.index(("go", 5)), played.index(("plan", 7)))
        states = {n: pipe.gh.issues[n]["state"] for n in (5, 6, 7, 8)}
        self.assertEqual(states, {5: "closed", 6: "open", 7: "closed", 8: "closed"})
        [note] = pipe.gh.comments_matching(5, autopilot.DONE)
        self.assertIn("@olivia NexKit autopilot finished milestone M1", note["body"])
        self.assertFalse(any(pipe.gh.comments_matching(n, autopilot.DONE) for n in (7, 8)))

    def test_a_flaky_run_is_recorded_once_however_many_issues_come_after_it(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(merge={"after_workflows": ["ci.yml"]}), script)
        pipe.issue(5)
        # A run of `ci.yml` on `main` that passed when run again.
        pipe.gh.workflow_history["ci.yml"] = [
            {
                "id": 50,
                "head_branch": "main",
                "head_repository": {"full_name": "acme/app"},
                "event": "push",
                "head_sha": "e" * 40,
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 2,
                "html_url": "https://github.com/acme/app/actions/runs/50",
                "created_at": autopilot.iso(datetime.now(autopilot.UTC)),
            }
        ]
        pipe.gh.attempts[(50, 1)] = "failure"
        pipe.gh.jobs[50] = [
            {
                "id": 501,
                "name": "build",
                "conclusion": "failure",
                "steps": [{"name": "Restore", "conclusion": "failure"}],
            }
        ]
        pipe.gh.jobs[(50, 2)] = [{"id": 502, "name": "build", "conclusion": "success"}]
        pipe.play()
        [flaky] = [i for i in pipe.gh.issues.values() if autopilot.flaky_workflow(i)]
        self.assertEqual(flaky["state"], "closed")
        # Then NexKit opens more than a hundred other issues and pull requests.
        for number in range(110):
            other = pipe.gh.create_issue(f"Part {number}", "A part.")
            pipe.gh.close_issue(other["number"])
            other["updated_at"] = autopilot.iso(datetime.now(autopilot.UTC) - timedelta(days=2))
        for _ in range(10):
            pull = pipe.gh.create_pull("x", "nexkit/issue-1", "main", "")
            pipe.gh.close_pull(pull["number"])
        before = len(pipe.gh.issues)
        records = len(pipe.gh.comments(flaky["number"]))
        pipe.sweep()
        self.assertEqual(len(pipe.gh.issues), before)
        self.assertEqual(len(pipe.gh.comments(flaky["number"])), records)

    def test_a_failure_from_before_a_fix_is_recorded_on_the_closed_issue_and_never_as_flaky(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        pipe = Pipeline(self, config(merge={"after_workflows": ["ci.yml"]}), script)
        old, fix = "e" * 40, "f" * 40
        # The issue for this failure closed with the merge `fix`, whose parent is `old`.
        closed = pipe.gh.create_issue(
            "ci.yml fails on main",
            f"{autopilot.CI_BUG_PREFIX}ci.yml -->\n{autopilot.CI_SHA_PREFIX}{'d' * 40} -->",
            None,
            ["bug", autopilot.CI_LABEL],
        )
        pipe.gh.close_issue(closed["number"])
        pipe.gh.closers[closed["number"]] = fix
        pipe.gh.history[fix] = [old, fix]
        run = {
            "id": 50,
            "head_branch": "main",
            "head_repository": {"full_name": "acme/app"},
            "event": "push",
            "head_sha": old,
            "status": "completed",
            "conclusion": "failure",
            "run_attempt": 2,
            "html_url": "https://github.com/acme/app/actions/runs/50",
            "created_at": autopilot.iso(datetime.now(autopilot.UTC)),
        }
        pipe.gh.workflow_history["ci.yml"] = [run]
        pipe.gh.jobs[50] = [{"id": 501, "name": "build", "conclusion": "failure"}]
        before = set(pipe.gh.issues)
        pipe.sweep()
        self.assertEqual(set(pipe.gh.issues), before)
        [note] = pipe.gh.comments_matching(closed["number"], "It failed on")
        # A newer run on the fix passes and overtakes the failed one.
        newer = {**run, "id": 51, "head_sha": fix, "conclusion": "success", "run_attempt": 1}
        pipe.gh.workflow_history["ci.yml"].append(newer)
        pipe.sweep()
        self.assertEqual(set(pipe.gh.issues), before)
        self.assertEqual(pipe.gh.comments_matching(closed["number"], "It failed on"), [note])
        self.assertEqual(len(pipe.gh.comments(closed["number"])), 1)

    def test_a_round_records_the_flaky_tests_of_its_passing_checks_on_one_issue(self):
        flaky = {
            "test": "checkout.spec.ts::pays",
            "name": "pays",
            "file": "checkout.spec.ts",
            "error": "Timeout 5000ms exceeded",
        }
        question = {"question": "Which?", "options": ["a", "b"]}

        def script(pipe, inputs):
            number = int(inputs["number"])
            if inputs["command"] == "plan":
                # The flaky issue waits for a person, so that it stays open for the second round.
                return plan() if number in (5, 6) else plan(questions=[question])
            found = done()
            # The checks passed on retry; the pull requests' files are not the test's.
            found["checks"] = [
                {**found["checks"][0], "name": "e2e", "flaky_tests": [flaky], "flaky_attempt": 1}
            ]
            return found

        pipe = Pipeline(self, config(), script)
        pipe.issue(5)
        pipe.issue(6)
        played = pipe.play()
        self.assertNotIn("fix", [kind for kind, *_ in played])
        [issue] = [i for i in pipe.gh.issues.values() if autopilot.flaky_workflow(i)]
        self.assertEqual(issue["title"], 'Test "pays" in checkout.spec.ts fails at times on main')
        self.assertEqual([x["name"] for x in issue["labels"]], ["bug", "nexkit:flaky"])
        pulls = sorted(pipe.gh.pulls)
        self.assertEqual(len(pulls), 2)
        records = [issue["body"], *(c["body"] for c in pipe.gh.comments(issue["number"]))]
        records = [text for text in records if "nexkit:ci-runs" in text]
        self.assertEqual(len(records), 2)
        # Each record names the pull request of its round, and the two rounds are two runs.
        for text, pull in zip(records, pulls, strict=True):
            self.assertIn(f"of #{pull}, a pull request into `main`", text)
        self.assertEqual(len({re.search(r"ci-runs (\d+)", t).group(1) for t in records}), 2)
        # The flaky test failed no check and started no fix round.
        self.assertEqual({p["state"] for p in pipe.gh.pulls.values()}, {"closed"})
        # A sweep records nothing more.
        before = len(pipe.gh.comments(issue["number"]))
        pipe.sweep()
        self.assertEqual(len(pipe.gh.comments(issue["number"])), before)

    def test_the_hourly_run_records_a_flaky_test_from_a_passing_runs_artifact_once(self):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        cfg = config(
            merge={"after_workflows": ["ci.yml"]}, evidence={"artifacts": ["test-results*"]}
        )
        pipe = Pipeline(self, cfg, script)
        pipe.issue(5)
        now = datetime.now(autopilot.UTC)
        # A run of `ci.yml` on `main` that passed at once, with a report of a test that passed
        # on a retry.
        pipe.gh.workflow_history["ci.yml"] = [
            {
                "id": 50,
                "head_branch": "main",
                "head_repository": {"full_name": "acme/app"},
                "event": "push",
                "head_sha": "e" * 40,
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
                "html_url": "https://github.com/acme/app/actions/runs/50",
                "created_at": autopilot.iso(now - timedelta(minutes=10)),
                "updated_at": autopilot.iso(now),
            }
        ]
        report_xml = (
            '<testsuite><testcase classname="e2e/checkout.spec.ts" name="pays">'
            '<flakyError message="timeout"/></testcase></testsuite>'
        )
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("junit/results.xml", report_xml)
        pipe.gh.run_artifact_list[50] = [
            {"id": 500, "name": "test-results-e2e", "size_in_bytes": len(data.getvalue())}
        ]
        pipe.gh.zips[500] = data.getvalue()

        def hourly(run_id):
            with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run_id)}):
                lines = maintain(
                    pipe.gh,
                    {"action": "maintain", "task": "schedule"},
                    cfg,
                    workflow="nexkit.yml",
                    ref="main",
                )
            pipe.drain()
            return lines

        hourly(70)
        [flaky] = [i for i in pipe.gh.issues.values() if autopilot.flaky_workflow(i)]
        self.assertEqual([x["name"] for x in flaky["labels"]], ["bug", "nexkit:flaky"])
        self.assertTrue(flaky["body"].endswith("<!-- nexkit:ci-runs 50.1 -->"))
        # The next hourly run starts 5 minutes after the first, so run 50, which finished
        # before it, is inside the margin and is read again. It writes nothing more.
        pipe.gh.workflow_history["nexkit.yml"] = [
            {
                "id": 70,
                "head_branch": "main",
                "event": "schedule",
                "conclusion": "success",
                "created_at": autopilot.iso(now - timedelta(minutes=5)),
            }
        ]

        def records():
            found = [i for i in pipe.gh.issues.values() if autopilot.flaky_workflow(i)]
            return len(found), len(pipe.gh.comments(flaky["number"]))

        before = records()
        downloads = len([c for c in pipe.gh.calls if c[0] == "artifact"])
        hourly(71)
        self.assertEqual(len([c for c in pipe.gh.calls if c[0] == "artifact"]), downloads + 1)
        self.assertEqual(records(), before)

    def test_pull_requests_wait_while_main_fails_the_same_way_and_go_on_once_it_is_fixed(self):
        runs = itertools.count(60)

        def ci(pipe, workflow):
            # CI that NexKit starts after a merge passes: the merge fixed `main`.
            run = {
                "id": next(runs),
                "head_branch": "main",
                "head_repository": {"full_name": "acme/app"},
                "event": "workflow_dispatch",
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
                "created_at": autopilot.iso(datetime.now(autopilot.UTC)),
            }
            pipe.gh.workflow_history[workflow].append(run)

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            # Every implement round fails in `make test`: in the test that fails on `main`,
            # except issue 8's, which fails `main`'s test and one of its own. Once `main` is
            # fixed, the pull requests that waited for it pass on a review; issue 8's fix round
            # passes.
            found = done(checks=inputs["command"] in ("fix", "review"))
            if inputs["command"] == "go":
                tests = ["orders.test.ts::adds tax"]
                if int(inputs["number"]) == 8:
                    tests.append("cart.test.ts::empties the cart")
                found["checks"][0]["failed_tests"] = tests
            return found

        cfg = config(merge={"after_workflows": ["ci.yml"]})
        pipe = Pipeline(self, cfg, script, workflow=ci)
        # NexKit's comments carry the time they are made: issue 8's fix round, which its
        # first round started, is still queued when the bug issue's merge starts a sweep,
        # and only a round queued for hours is lost.
        comment = pipe.gh.comment

        def stamped(number, body):
            made = comment(number, body)
            made["created_at"] = autopilot.iso(datetime.now(autopilot.UTC))
            return made

        pipe.gh.comment = stamped
        for number in (5, 6, 7, 8):
            pipe.issue(number)
        red_main(pipe.gh)
        played = pipe.play()
        [bug] = [n for n, i in pipe.gh.issues.items() if autopilot.ci_workflow(i)]
        pulls = {issue_from_branch(p["head"]["ref"]): n for n, p in pipe.gh.pulls.items()}
        outcomes = {(c, n): o for c, n, o in pipe.played if c != "plan"}
        # The bug issue is planned first, and its own pull request gets the usual round.
        self.assertEqual(played[0], ("plan", bug))
        self.assertEqual(outcomes[("go", bug)], "auto_fix")
        for number in (5, 6, 7):
            # Each waited, used no round while it did, then was checked and reviewed again,
            # with no fix round, and merged.
            self.assertEqual(outcomes[("go", number)], "ci_waiting")
            self.assertEqual(outcomes[("review", pulls[number])], "merged")
            self.assertNotIn(("fix", pulls[number]), outcomes)
            self.assertEqual(counted(pipe.gh, number), 0)
            triggers = [run["trigger"] for _, run in run_comments(pipe.gh.comments(pulls[number]))]
            self.assertEqual(triggers, ["implement (autopilot)", "review (auto)"])
            # The round's comment says briefly that nothing is to be done, and mentions nobody.
            first = pipe.gh.run_comments(pulls[number])[0]["body"]
            self.assertIn(
                f"`test` fails as it does on `main` (#{bug}): NexKit fixes it there, and "
                "reviews this pull request again once `main` passes. Nothing to do.",
                first,
            )
            for where in (number, pulls[number]):
                for note in pipe.gh.comments(where):
                    # The finish of a whole run of issues may mention its owner: not a round's.
                    if not note["body"].startswith(autopilot.DONE):
                        self.assertIsNone(re.search(r"(^|\s)@\w", note["body"]), note["body"])
        self.assertLess(played.index(("fix", pulls[bug])), played.index(("review", pulls[5])))
        # Issue 8's failure is its own, in the same script: it gets its round at once,
        # not after the wait the others get theirs after.
        self.assertEqual(outcomes[("go", 8)], "auto_fix")
        self.assertEqual(outcomes[("fix", pulls[8])], "merged")
        self.assertLess(played.index(("fix", pulls[8])), played.index(("review", pulls[5])))
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, 6, 7, 8, bug)))
        for number in (5, 6, 7, 8, bug, *pulls.values()):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_the_bug_issue_starts_when_pull_requests_waiting_for_it_fill_max_parallel(self):
        self.bug_issue_at_max_parallel(split=False)

    def test_the_parts_of_that_bug_issue_start_too(self):
        self.bug_issue_at_max_parallel(split=True)

    def bug_issue_at_max_parallel(self, split):
        """Three issues fill `max_parallel` and their pull requests wait for the bug issue
        about `main`. It starts all the same, and so do its parts when its plan is split."""
        runs = itertools.count(60)
        parts = [
            {"title": "First part", "body": "A.", "depends_on": []},
            {"title": "Second part", "body": "B.", "depends_on": [1]},
        ]

        def ci(pipe, workflow):
            # CI that NexKit starts after a merge passes: the merge fixed `main`.
            run = {
                "id": next(runs),
                "head_branch": "main",
                "head_repository": {"full_name": "acme/app"},
                "event": "workflow_dispatch",
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
                "created_at": autopilot.iso(datetime.now(autopilot.UTC)),
            }
            pipe.gh.workflow_history[workflow].append(run)

        def turn_main_red(pipe):
            # While the first implement agent works, `ci.yml` fails on `main` and a sweep
            # opens its bug issue. The three issues in progress fill `max_parallel`.
            if "ci.yml" not in pipe.gh.workflow_history:
                red_main(pipe.gh)
                pipe.sweep()

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                bug = autopilot.ci_workflow(pipe.gh.issues[int(inputs["number"])])
                return plan(too_large=True, split=parts) if split and bug else plan()
            # Every implement round fails in the test that fails on `main`; the fix rounds
            # and the reviews after the wait pass.
            found = done(checks=inputs["command"] in ("fix", "review"))
            if inputs["command"] == "go":
                found["checks"][0]["failed_tests"] = ["orders.test.ts::adds tax"]
                found["working"] = turn_main_red
            return found

        cfg = config(
            merge={"after_workflows": ["ci.yml"]},
            autopilot={"max_parallel": 3},
            close_parent_issues=True,
        )
        pipe = Pipeline(self, cfg, script, workflow=ci)
        for number in (5, 6, 7):
            pipe.issue(number)
        played = pipe.play()
        [bug] = [n for n, i in pipe.gh.issues.items() if autopilot.ci_workflow(i)]
        pulls = {issue_from_branch(p["head"]["ref"]): n for n, p in pipe.gh.pulls.items()}
        outcomes = {(c, n): o for c, n, o in pipe.played if c != "plan"}
        for number in (5, 6, 7):
            self.assertEqual(outcomes[("go", number)], "ci_waiting")
        # The pull requests waiting for it hold every place, and the bug issue starts all
        # the same; once it is merged, they get their round.
        self.assertLess(played.index(("plan", bug)), played.index(("review", pulls[5])))
        fixing = [n for n in pipe.gh.issues if pipe.gh.parent_issue(n)] if split else [bug]
        self.assertEqual(len(fixing), 2 if split else 1)
        # The first part, or the bug issue itself, fixes `main`, and that ends the wait.
        self.assertLess(played.index(("go", min(fixing))), played.index(("review", pulls[5])))
        for number in fixing:
            self.assertEqual(outcomes[("fix", pulls[number])], "merged")
        for number in (5, 6, 7):
            # Checked and reviewed again, with no automatic fix round counted.
            self.assertEqual(outcomes[("review", pulls[number])], "merged")
            self.assertEqual(counted(pipe.gh, number), 0)
            triggers = [run["trigger"] for _, run in run_comments(pipe.gh.comments(pulls[number]))]
            self.assertEqual(triggers, ["implement (autopilot)", "review (auto)"])
        done_ = (5, 6, 7, bug, *fixing)
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in done_), played)
        for number in (*done_, *pulls.values()):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))

    def test_a_workflow_that_runs_every_third_merge_starts_at_the_third(self):
        runs = itertools.count(60)

        def ci(pipe, workflow):
            # A run of `ci.yml` tests the tip of `main`, and passes before the next merge.
            run_id = next(runs)
            pipe.gh.workflow_history.setdefault(workflow, []).append(
                {
                    "id": run_id,
                    "head_branch": "main",
                    "head_repository": {"full_name": "acme/app"},
                    "event": "workflow_dispatch",
                    "head_sha": pipe.gh.history["main"][-1],
                    "status": "completed",
                    "conclusion": "success",
                    "run_attempt": 1,
                    "html_url": f"https://github.com/acme/app/actions/runs/{run_id}",
                    "created_at": autopilot.iso(datetime.now(autopilot.UTC)),
                }
            )

        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        cfg = config(merge={"after_workflows": ["smoke.yml", {"workflow": "ci.yml", "every": 3}]})
        pipe = Pipeline(self, cfg, script)
        dispatch = pipe.gh.dispatch

        def dispatched(workflow, ref, inputs, run_details=False):
            found = dispatch(workflow, ref, inputs, run_details)
            if workflow == "ci.yml":
                ci(pipe, workflow)
            return found

        pipe.gh.dispatch = dispatched
        # `ci.yml` last ran on `main` for a person's push, at its tip.
        pipe.gh.history["main"] = ["0" * 40]
        ci(pipe, "ci.yml")
        pipe.gh.workflow_history["ci.yml"][0]["event"] = "push"
        for number in range(5, 12):
            pipe.issue(number)
        pipe.play()
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in range(5, 12)))
        # Seven merges: `smoke.yml` starts after each, `ci.yml` after the third and sixth.
        self.assertEqual(len(pipe.gh.history["main"]), 8)
        merged = [
            [run for _, run in run_comments(pipe.gh.comments(number)) if "round" in run][-1]
            for number, _, _ in pipe.gh.merged
        ]
        started = [[r["workflow"] for r in run.get("after_merge", [])] for run in merged]
        self.assertEqual(
            started,
            [["smoke.yml"], ["smoke.yml"], ["smoke.yml", "ci.yml"]] * 2 + [["smoke.yml"]],
        )
        self.assertEqual(len(pipe.gh.workflow_history["ci.yml"]), 3)
        last = pipe.gh.merged[-1][0]
        self.assertTrue(pipe.gh.comments_matching(last, "`ci.yml` waits: 1 of 3 commits"))

    def test_a_watched_workflow_is_never_started_but_its_failures_on_main_are_handled(self):
        # `ci.yml` runs on `main` on a schedule only: NexKit watches it, never starts it.
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            # Issue 5's implement round fails in the test that fails on `main`; the review
            # after the wait passes.
            found = done(checks=inputs["command"] != "go" or int(inputs["number"]) != 5)
            if not found["checks"][0]["passed"]:
                found["checks"][0]["failed_tests"] = ["orders.test.ts::adds tax"]
            return found

        cfg = config(autopilot={"watch_workflows": ["ci.yml"]})
        self.assertEqual(cfg["merge"]["after_workflows"], [])
        pipe = Pipeline(self, cfg, script)
        pipe.issue(5)
        # The scheduled run failed in the step that runs `make test`.
        run = {
            "id": 50,
            "head_branch": "main",
            "head_repository": {"full_name": "acme/app"},
            "event": "schedule",
            "head_sha": "e" * 40,
            "status": "completed",
            "conclusion": "failure",
            "run_attempt": 1,
            "html_url": "https://github.com/acme/app/actions/runs/50",
            "created_at": autopilot.iso(datetime.now(autopilot.UTC)),
        }
        pipe.gh.workflow_history["ci.yml"] = [run]
        pipe.gh.jobs[50] = [{"id": 501, "name": "Unit tests", "conclusion": "failure"}]
        pipe.gh.logs[501] = (
            b"##[group]Run make test\n##[endgroup]\nFAIL\n"
            b"##[error]Process completed with exit code 1.\n"
        )
        pipe.gh.annotations[501] = [
            {
                "annotation_level": "failure",
                "title": "Orders > adds tax",
                "path": "web/src/orders.test.ts",
                "message": "expected 2 to be 3",
            }
        ]
        rerun = pipe.gh.rerun_failed_jobs

        def failed_again(run_id):
            # The one more try of its failed jobs fails the same way.
            rerun(run_id)
            run["run_attempt"] += 1

        pipe.gh.rerun_failed_jobs = failed_again
        played = pipe.play()
        # One more try of the failed jobs, then a bug issue, planned before the round of
        # issue 5 runs.
        self.assertEqual(pipe.gh.reruns, [50])
        [bug] = [n for n, i in pipe.gh.issues.items() if autopilot.ci_workflow(i)]
        self.assertLess(played.index(("plan", bug)), played.index(("go", 5)))
        pulls = {issue_from_branch(p["head"]["ref"]): n for n, p in pipe.gh.pulls.items()}
        outcomes = {(c, n): o for c, n, o in pipe.played if c != "plan"}
        # Issue 5's pull request waited for the bug issue, then was reviewed again after it.
        self.assertEqual(outcomes[("go", 5)], "ci_waiting")
        self.assertEqual(outcomes[("review", pulls[5])], "merged")
        self.assertEqual(counted(pipe.gh, 5), 0)
        self.assertLess(played.index(("go", bug)), played.index(("review", pulls[5])))
        self.assertTrue(all(pipe.gh.issues[n]["state"] == "closed" for n in (5, bug)))
        # Two merges, and NexKit started no workflow after either.
        self.assertEqual(len(pipe.gh.merged), 2)
        self.assertEqual({d["workflow"] for d in pipe.gh.dispatches}, {"nexkit.yml"})

    def test_a_run_whose_writes_all_lose_fails_and_the_next_run_answers_the_event_once(self):
        group = ItemGroup(self)
        asked = group.post("/nexkit plan Keep it short")
        with group.losing():
            group.queue("first")
        # The run fails, and stores nothing of the event, which stays at its source.
        self.assertEqual(
            (group.failed, group.answered), (["first"], [f"comment-{asked['id']}"] * 4)
        )
        self.assertNotIn(f"comment-{asked['id']}", group.state()["recentEvents"])
        self.assertEqual(group.state()["state"], "new")
        self.assertIsNone(group.cursor())
        # A later comment starts the next run, which answers the event once, and the new one.
        remark = group.post("Thanks, that helps", login="bob")
        group.answered.clear()
        group.queue("second")
        self.assertEqual(group.failed, ["first"])
        self.assertEqual(group.answered, [f"comment-{asked['id']}", f"comment-{remark['id']}"])
        self.assertEqual(group.state()["state"], "planning")
        self.assertEqual(group.state()["recentEvents"].count(f"comment-{asked['id']}"), 1)
        self.assertEqual(group.cursor()[1], f"comment-{remark['id']}")
        # And a third run finds nothing.
        group.finish()
        group.answered.clear()
        group.queue("third")
        self.assertEqual(group.answered, [])

    def test_a_command_whose_run_a_newer_one_replaced_is_answered_by_the_run_that_ran(self):
        group = ItemGroup(self)
        group.queue("running")
        # While it runs, two commands are posted, and the second one's run replaces the first's.
        self.assertEqual(group.answered, [])
        first = group.post("/nexkit plan Start with the tests")
        group.queue("first")
        second = group.post("/nexkit plan Start with the docs")
        group.queue("second")
        self.assertEqual((group.replaced, group.waiting), (["first"], "second"))
        group.finish()
        # The run that came before both took neither, and the one that ran after it answered
        # both, in the order they were posted.
        ids = [f"comment-{first['id']}", f"comment-{second['id']}"]
        self.assertEqual(group.answered, ids)
        # Each command is answered once, and by the run that ran, not by the one replaced.
        self.assertEqual([group.answered.count(i) for i in ids], [1, 1])
        self.assertEqual(group.failed, [])
        state = group.state()
        # The first command's effect is stored: it started the plan, so the second one, a
        # plan while one runs, changed nothing.
        self.assertEqual(state["state"], "planning")
        self.assertEqual(state["recentEvents"][-1], ids[0])
        self.assertEqual(group.cursor()[1], ids[1])

    # -- the first state of an item ------------------------------------------------------

    def test_what_people_read_sets_aside_the_times_of_records(self):
        def body(at, basis):
            record = {"basis": basis, "command": "plan", "at": at}
            return f"Text at 2026-01-01T00:00:00Z\n{autopilot.record_marker(record)}"

        first = body("2026-01-01T00:00:00Z", [1, 0])
        self.assertNotEqual(first, body("2026-01-01T00:00:01Z", [1, 0]))
        self.assertEqual(timeless(first), timeless(body("2026-01-01T00:00:01Z", [1, 0])))
        self.assertNotEqual(timeless(first), timeless(body("2026-01-01T00:00:00Z", [2, 0])))

    def test_an_issue_with_earlier_run_comments_starts_as_new_and_go_is_refused_until_plan(self):
        # Nothing starts the issue on its own: autopilot is off.
        pipe = Pipeline(self, config(autopilot={"enabled": False}), lambda pipe, inputs: {})
        pipe.issue(5)
        run = {"command": "plan", "status": "success", "outcome": "planned"}
        pipe.gh.comment(5, render_run({**run, "url": "https://x/actions/runs/7"}, "Planned."))
        pipe.gh.comment(5, f"{PLAN_MARKER}\n## Plan\n\nAdd it.")
        self.assertIn("Stored the first state of #5 as a new work item.", pipe.take_run(5))
        [comment] = pipe.state_comments(5)
        stored = item_state.find([comment])[1]
        # The issue's earlier run comment and plan set none of it.
        self.assertEqual((stored["state"], stored["revision"]), ("new", 1))
        self.assertIsNone(stored["plan"])
        self.assertEqual([wait["for"] for wait in stored["waits"]], ["start"])
        # The plan comment is not the item's plan, so a writer's `/nexkit go` is refused and the
        # item stays as it was.
        went = pipe.gh.human_comment(5, "/nexkit go", login="olivia", at="2026-01-02T00:00:01Z")
        event = {"action": "created", "issue": {"number": 5}, "comment": went}
        decision, _ = self.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual((decision["action"], decision["reply_to"]), ("none", 5))
        self.assertIn("it starts nothing for `/nexkit go`", decision["reason"])
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "new")
        # A writer's `/nexkit plan` starts the plan.
        asked = pipe.gh.human_comment(5, "/nexkit plan", login="olivia", at="2026-01-02T00:00:02Z")
        event = {"action": "created", "issue": {"number": 5}, "comment": asked}
        decision, _ = self.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual((decision["action"], decision["comment_id"]), ("plan", asked["id"]))
        self.assertEqual(item_state.read(pipe.gh, 5)[1]["state"], "planning")

    def test_the_first_run_stores_the_first_state_and_a_later_run_answers_a_replaced_command(self):
        group = ItemGroup(self, stored=False)
        self.assertEqual(group.gh.comments(group.NUMBER), [])
        group.queue("first")
        # The first run stored the first state at revision 1, before any comment of a person. The
        # engine answered only the `created` event that made it.
        [comment] = group.gh.comments(group.NUMBER)
        self.assertEqual(group.state()["revision"], 1)
        self.assertIsNone(item_state.since(comment))
        self.assertEqual(group.answered, ["created-5"])
        # While it runs, a command is posted and its run waits, and a remark's run replaces it.
        asked = group.post("/nexkit plan Keep it short")
        group.queue("asked")
        group.post("Thanks, that helps", login="bob")
        group.queue("remark")
        self.assertEqual(group.replaced, ["asked"])
        group.finish()
        self.assertIn(f"comment-{asked['id']}", group.answered)
        self.assertEqual(group.state()["state"], "planning")
        self.assertEqual(len(group.gh.comments(group.NUMBER)), 3)
        # The cursor moved past the command's comment.
        at = asked["created_at"]
        self.assertGreaterEqual(
            item_state.order(group.cursor()), item_state.order((at, f"comment-{asked['id']}"))
        )

    def test_a_plan_command_starts_its_plan_once_and_stores_one_revision(self):
        for stored in (True, False):
            with self.subTest(stored=stored):
                group = ItemGroup(self, stored=stored, routes=True)
                if not stored:
                    group.queue("first")
                    group.finish()
                before = group.state()["revision"]
                asked = group.post("/nexkit plan Keep it short")
                name = f"comment-{asked['id']}"
                group.queue("asked", comment=asked)
                decision = group.decisions["asked"]
                found = (decision["action"], decision["comment_id"])
                self.assertEqual(found, ("plan", asked["id"]))
                # The engine answered it once, when `take` stored its answer, and the state
                # comment moved by that revision and by the one that marks the plan run as started.
                self.assertEqual(group.answered.count(name), 1)
                state = group.state()
                self.assertEqual(state["revision"], before + 2)
                [run] = [a for a in state["pending"] if a["kind"] == "runAgent"]
                self.assertTrue(run["started"])
                self.assertEqual(state["recentEvents"].count(name), 1)
                self.assertEqual(state["state"], "planning")
                # A remark's run, and a run again of the command, which an earlier run took,
                # start nothing and reply nothing.
                group.finish()
                remark = group.post("Thanks, that helps", login="bob")
                group.queue("remark", comment=remark)
                self.assertEqual(group.decisions["remark"]["action"], "none")
                group.finish()
                group.queue("again", comment=asked)
                again = group.decisions["again"]
                self.assertEqual((again["action"], again.get("reply_to")), ("none", None))
                self.assertEqual(group.state()["recentEvents"].count(name), 1)

    def test_a_command_whose_run_was_replaced_starts_its_stage_in_the_run_that_ran(self):
        group = ItemGroup(self, routes=True)
        group.queue("running")
        asked = group.post("/nexkit plan Keep it short")
        group.queue("asked", comment=asked)
        remark = group.post("Thanks, that helps", login="bob")
        group.queue("remark", comment=remark)
        self.assertEqual((group.replaced, group.waiting), (["asked"], "remark"))
        group.finish()
        # The remark's run, which ran, starts the plan that the command asked for, and the
        # command's comment is the one that gets 👀 (`progress.start` reacts to `comment_id`).
        decision = group.decisions["remark"]
        self.assertEqual((decision["action"], decision["comment_id"]), ("plan", asked["id"]))
        self.assertNotIn("also_reply", decision)
        self.assertEqual(group.state()["state"], "planning")
        self.assertEqual(group.state()["recentEvents"].count(f"comment-{asked['id']}"), 1)
        self.assertNotIn("asked", group.decisions)

    # -- closed items ----------------------------------------------------------------------

    def routed(self, gh, cfg, event):
        return routed(gh, cfg, event)

    def test_a_plan_command_on_a_closed_issue_is_refused_and_never_reaches_its_state(self):
        group = ItemGroup(self)
        group.gh.close_issue(5)
        before = copy.deepcopy(group.state())
        asked = group.post("/nexkit plan")
        event = {"action": "created", "issue": {"number": 5}, "comment": asked}
        decision, sent = self.routed(group.gh, group.cfg, event)
        # The GitHub host's reply, and nothing to start or dispatch.
        self.assertEqual(
            (decision["action"], decision["reason"], decision["reply_to"]),
            ("none", "The issue is closed", 5),
        )
        self.assertEqual(group.gh.dispatches, [])
        self.assertEqual([one for one in sent if one["kind"] == "requested"], [])
        # The stored state did not hear it: no plan was started, and the cursor moved past it.
        state = group.state()
        self.assertEqual((state["state"], state["pending"]), (before["state"], []))
        self.assertEqual(state["revision"], before["revision"])
        self.assertFalse(any(action["kind"] == "runAgent" for action in state["pending"]))
        self.assertNotIn(f"comment-{asked['id']}", state["recentEvents"])
        self.assertEqual(group.cursor()[1], f"comment-{asked['id']}")

    def test_a_fix_command_on_the_pull_request_of_a_first_state_starts_a_fix_round(self):
        # The state comment was deleted: the next run stores the first state again, which takes
        # the issue's open NexKit pull request as its change.
        gh = FakeGitHub()
        cfg = make_config(autopilot={"enabled": False})
        gh.add_issue(5)
        gh.add_pull(6, 5, head_sha="d" * 40)
        self.assertTrue(host.store_created(gh, cfg, 5))
        before = item_state.read(gh, 5)[1]
        self.assertEqual(before["state"], "new")
        self.assertEqual(before["change"], {"id": "6", "version": "d" * 40})
        asked = gh.human_comment(6, "/nexkit fix Merge main", at="2026-01-02T00:00:01Z")
        event = {"action": "created", "issue": {"number": 6, "pull_request": {}}, "comment": asked}
        decision, _ = self.routed(gh, cfg, event)
        self.assertEqual((decision["action"], decision["pr"], decision["base"]), ("fix", 6, "main"))
        state = item_state.read(gh, 5)[1]
        self.assertEqual(state["state"], "fixing")
        runs = [a for a in state["pending"] if a["kind"] == "runAgent"]
        self.assertEqual([a["stage"] for a in runs], ["fix"])

    def test_a_fix_command_on_a_closed_nexkit_pull_request_is_refused_without_the_engine(self):
        gh = FakeGitHub()
        cfg = make_config(autopilot={"enabled": True})
        gh.add_issue(5)
        gh.add_pull(6, 5)
        round_stored(gh, cfg, 5, 6)
        gh.pulls[6]["state"] = gh.issues[6]["state"] = "closed"
        before = item_state.read(gh, 5)[1]
        self.assertEqual(before["change"]["id"], "6")
        asked = gh.human_comment(6, "/nexkit fix", at="2026-01-02T00:00:01Z")
        event = {"action": "created", "issue": {"number": 6, "pull_request": {}}, "comment": asked}
        decision, sent = self.routed(gh, cfg, event)
        self.assertEqual(
            (decision["action"], decision["reason"], decision["reply_to"]),
            ("none", "The pull request is closed", 6),
        )
        # No `step` call for the command, so nothing of it is stored; the cursor passed it.
        self.assertEqual([one for one in sent if one["kind"] == "requested"], [])
        comment, state = item_state.read(gh, 5)
        self.assertEqual((state["state"], state["pending"]), (before["state"], before["pending"]))
        self.assertEqual(item_state.since(comment)[1], f"comment-{asked['id']}")

    def stored_close(self, cfg=None):
        """An issue 5 whose stored state is `accepted` with its `close` pending: the engine asked
        for it, and GitHub shows the issue closed."""
        cfg = cfg or make_config(close_parent_issues=True)
        gh = FakeGitHub()
        gh.add_issue(5, title="Part")
        self.assertTrue(host.store_created(gh, cfg, 5))
        found = item_state.read(gh, 5)
        close = {"id": "a9.1", "kind": "close", "next": None}
        pending = {**close, "outcome": "completed", "finding": None}
        doc = {**found[1], "state": "accepted", "pending": [pending], "revision": 2}
        self.assertTrue(item_state.write(gh, 5, doc, found))
        return gh, cfg

    def test_the_parents_task_of_a_closed_issue_stores_the_result_of_its_pending_close(self):
        gh, cfg = self.stored_close()
        decision = {"action": "maintain", "task": "parents", "issue": 5}
        # While the issue is open, its `close` has not happened.
        maintain(gh, decision, cfg, workflow="nexkit.yml", ref="main")
        doc = item_state.read(gh, 5)[1]
        self.assertEqual([action["kind"] for action in doc["pending"]], ["close"])
        gh.close_issue(5, "completed")
        maintain(gh, decision, cfg, workflow="nexkit.yml", ref="main")
        doc = item_state.read(gh, 5)[1]
        self.assertEqual((doc["state"], doc["pending"], doc["revision"]), ("accepted", [], 3))
        self.assertIn("closed-5-a9.1", doc["recentEvents"])
        # A second run finds nothing to report and stores nothing.
        maintain(gh, decision, cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual(item_state.read(gh, 5)[1]["revision"], 3)

    def test_close_done_stores_nothing_while_the_issue_is_open_or_when_no_close_waits(self):
        gh, cfg = self.stored_close()
        self.assertFalse(host.close_done(gh, cfg, 5))
        self.assertEqual(item_state.read(gh, 5)[1]["revision"], 2)
        gh.close_issue(5, "completed")
        self.assertTrue(host.close_done(gh, cfg, 5))
        self.assertFalse(host.close_done(gh, cfg, 5))
        # An item with no state comment stores nothing.
        gh.add_issue(7, title="Other", state="closed")
        self.assertFalse(host.close_done(gh, cfg, 7))
        self.assertEqual(gh.comments(7), [])


class DispatchedFixRoundsTest(unittest.TestCase):
    """NexKit's own dispatch of the automatic fix round carries out the stored pending action
    in each round, and is never sent to the engine again as a request."""

    HEAD = "c" * 40
    RED = [{"name": "test", "passed": False, "output": "AssertionError"}]
    REVIEW = ("done", {"verdict": "approve", "criteria": [], "findings": []})

    head = HEAD

    def read(self):
        return item_state.read(self.gh, 5)

    def fail_the_checks(self, run):
        """The round's checks fail, which stores an automatic fix round, as `report` does in
        the workflow run `run`."""
        found = {"action": "fix", "issue": 5, "pr": 6, "target": 6, "head": self.head}
        # The checks that failed the round before are the stored `rounds.failing`: a round that
        # fails the same way again is for a person, so each round fails in its own way.
        # (Numbers do not tell failures apart, so the output holds the letter of the run.)
        way = chr(ord("a") + run - 1001)
        failed = [{**check, "output": f"AssertionError in {way}"} for check in self.RED]
        args = (self.gh, self.cfg, found, 6, self.head, failed, self.REVIEW)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run)}):
            end, _ = host.round_ended(*args, write=True)
        self.assertEqual(end, "auto_fix")
        return host.pending_id(self.read()[1], "runAgent", "fix")

    def publish_the_fix(self, run):
        """The fix round of the workflow run `run` ends: its agent's and publish results reach
        the state, as the publish job stores them, and the next checks follow."""
        found = {"action": "fix", "issue": 5, "pr": 6, "target": 6, "head": self.head}
        output = {"status": "done", "summary": "Fixed.", "checks_run": []}
        agent = {"status": "done", "output": output}
        # The fix commits a new head: a round that leaves its head as it was changed nothing.
        pushed = f"{run:x}".rjust(40, "0")
        args = (self.gh, self.cfg, found, 6, pushed, agent, None, False)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run)}):
            self.assertTrue(host.round_published(*args))
        self.gh.pulls[6]["head"]["sha"] = self.head = pushed

    def dispatch(self, run):
        inputs = {"command": "fix", "number": "6", "note": "", "auto": "true"}
        event = {"inputs": inputs, "sender": {"login": BOT_LOGIN}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run)}):
            return route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)

    def test_the_same_automatic_fix_round_starts_in_two_rounds_from_the_stored_state(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        self.cfg = make_config(fix={"max_auto_rounds": 3})
        round_stored(self.gh, self.cfg, 5, 6)
        ids = []
        for run in (1001, 1002):
            ids.append(self.fail_the_checks(run))
            before = self.read()[1]
            events = []
            real = host.step

            def spy(doc, event, found_policies, real=real, events=events):
                events.append(event["kind"])
                return real(doc, event, found_policies)

            with mock.patch.object(host, "step", spy):
                found = self.dispatch(run)
            self.assertEqual(found["action"], "fix")
            self.assertNotIn("requested", events)
            # The run reports that it began (`actionStarted`) and stores nothing else.
            after = self.read()[1]
            marked = [{**action, "started": True} for action in before["pending"]]
            self.assertEqual(after["pending"], marked)
            self.assertEqual(after["revision"], before["revision"] + 1)
            self.assertEqual(
                after["recentEvents"], [*before["recentEvents"], f"dispatch-{run}-started"]
            )
            self.assertEqual(after["rounds"], before["rounds"])
            self.assertEqual(before["pending"][0]["id"], ids[-1])
            # No dispatch was taken as a request: only earlier runs' starts are stored.
            named = [e for e in before["recentEvents"] if e.startswith("dispatch-")]
            self.assertTrue(all(e.endswith("-started") for e in named), named)
            self.publish_the_fix(run)
        # Each round has its own pending action, which its dispatch carried out.
        self.assertEqual(len(set(ids)), 2, ids)
        # The second round is under way, and counted when it ends: the first was counted when its
        # checks judged it.
        rounds = self.read()[1]["rounds"]
        self.assertEqual((rounds["counted"], rounds.get("toCount")), (1, True))


class ConflictRoundsStoredTest(unittest.TestCase):
    """A conflict round that the push run starts is counted in the item's stored state by the
    run of that round, so `conflicts.max_rounds` stops the third push."""

    HEAD = "c" * 40
    GREEN = [{"name": "test", "passed": True}]
    REVIEW = ("done", {"verdict": "approve", "criteria": [], "findings": []})
    EVENT = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        self.gh.round_comment(6, 1, self.HEAD, "passed")
        self.cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 2})
        # The round on pull request 6 starts and its checks and review pass, so the item is ready
        # on the head of the pull request.
        round_stored(self.gh, self.cfg, 5, 6)
        found = {"action": "fix", "issue": 5, "pr": 6, "target": 6, "head": self.HEAD}
        args = (self.gh, self.cfg, found, 6, self.HEAD, self.GREEN, self.REVIEW)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "3000"}):
            self.assertEqual(host.round_ended(*args, write=True)[0], "ready")
        self.head = self.HEAD

    def read(self):
        return item_state.read(self.gh, 5)[1]

    def push(self, sha):
        """A push to the base branch that leaves the pull request conflicting: the dispatches
        the push run made, and the lines it logged."""
        self.gh.branches["main"] = sha
        self.gh.pulls[6]["mergeable"] = False
        before = len(self.gh.dispatches)
        with mock.patch("nexkit.maintain.time.sleep"):
            lines = maintain(
                self.gh,
                route(self.gh, "push", self.EVENT),
                self.cfg,
                workflow="nexkit.yml",
                ref="main",
            )
        return [d for d in self.gh.dispatches[before:] if d["inputs"]["auto"] == "conflicts"], lines

    def run_round(self, dispatched, run):
        """The run of the dispatched round, in the item's group."""
        event = {"inputs": dispatched["inputs"], "sender": {"login": BOT_LOGIN}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run)}):
            return route(self.gh, "workflow_dispatch", event, dispatched["inputs"], cfg=self.cfg)

    def end_round(self, number, sha):
        """The round merged the base branch into a new head: its results reached the state as
        the publish job stores them, and its checks and review ended as `report` stores them."""
        head = f"{number:x}" * 40
        found = {"action": "fix", "issue": 5, "pr": 6, "target": 6, "head": self.head}
        output = {"status": "done", "summary": "Merged.", "checks_run": []}
        agent = {"status": "done", "output": output}
        args = (self.gh, self.cfg, found, 6, head, agent, None, False)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(3000 + number)}):
            self.assertTrue(host.round_published(*args))
            args = (self.gh, self.cfg, found, 6, head, self.GREEN, self.REVIEW)
            self.assertEqual(host.round_ended(*args, write=True)[0], "ready")
        self.gh.round_comment(6, number + 1, head, "failed", conflicts=True, base_sha=sha)
        self.gh.pulls[6]["head"]["sha"] = self.head = head

    def test_two_pushes_start_two_counted_rounds_and_the_third_starts_none(self):
        for number in (1, 2):
            sha = f"{number}" * 40
            [dispatched], _ = self.push(sha)
            self.assertEqual(self.read()["rounds"]["conflicts"], number - 1)
            self.assertEqual(self.run_round(dispatched, 2000 + number)["action"], "fix")
            # The round under way counts when its agent's result is stored.
            rounds = self.read()["rounds"]
            self.assertEqual((rounds["conflicts"], rounds["conflictRound"]), (number - 1, True))
            self.end_round(number, sha)
            rounds = self.read()["rounds"]
            self.assertEqual(rounds["conflicts"], number)
            self.assertNotIn("conflictRound", rounds)
        dispatched, lines = self.push("3" * 40)
        self.assertEqual(dispatched, [])
        self.assertTrue(any("automatic conflict rounds are used up" in line for line in lines))
        self.assertEqual(self.read()["rounds"]["conflicts"], 2)

    def test_a_resumed_conflict_round_is_not_counted_again(self):
        [dispatched], _ = self.push("1" * 40)
        inputs = {**dispatched["inputs"], "auto": "conflicts,resumed"}
        self.run_round({"inputs": inputs}, 2001)
        self.assertEqual(self.read()["rounds"]["conflicts"], 0)

    def test_a_round_that_a_second_starter_finds_tried_is_not_counted(self):
        [dispatched], _ = self.push("1" * 40)
        self.gh.round_comment(6, 2, self.HEAD, "failed", conflicts=True, base_sha="1" * 40)
        self.assertEqual(self.run_round(dispatched, 2001)["action"], "none")
        self.assertEqual(self.read()["rounds"]["conflicts"], 0)


class UpdatesStoredTest(unittest.TestCase):
    """The push run stops the checks of an automatic fix round under way on a branch that is
    behind its base, and updates the branch and stores nothing. The review it dispatches stores
    the update in the item's state, and the round ends with no count."""

    HEAD = "c" * 40
    TIP = "f" * 40
    NEW = "e" * 40  # the head that `FakeGitHub.update_branch` leaves
    RED = [{"name": "test", "passed": False, "output": "AssertionError"}]
    REVIEW = ("done", {"verdict": "approve", "criteria": [], "findings": []})
    EVENT = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        self.cfg = make_config(
            fix={"max_auto_rounds": 3}, conflicts={"auto_resolve": True, "max_rounds": 2}
        )
        round_stored(self.gh, self.cfg, 5, 6)
        # The round's checks fail: an automatic fix round is stored, to be counted when it ends,
        # as `report` does.
        found = {"action": "fix", "issue": 5, "pr": 6, "target": 6, "head": self.HEAD}
        args = (self.gh, self.cfg, found, 6, self.HEAD, self.RED, self.REVIEW)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "49"}):
            self.assertEqual(host.round_ended(*args, write=True)[0], "auto_fix")
        # The round's publish job stores the round, as it does after it pushes the fix on the
        # same head: the stored state then waits for its checks, which the push run stops.
        decision = {"action": "fix", "issue": 5, "pr": 6, "target": 6, "head": self.HEAD}
        fixed = {"status": "done", "summary": "Fixed.", "checks_run": []}
        agent = {"status": "done", "output": fixed}
        published = {"published": True, "pr": 6, "head": self.HEAD}
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "50"}),
        ):
            self.assertTrue(store_round(self.gh, self.cfg, decision, agent, published, tmp))
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual([a["kind"] for a in stored["pending"]], ["runChecks"])
        self.assertEqual(stored["rounds"]["counted"], 0)
        self.assertTrue(stored["rounds"]["toCount"])
        self.gh.round_comment(6, 1, self.HEAD, "failed", outcome="auto_fix")
        row = {
            "round": 2,
            "trigger": "fix (auto)",
            "action": "fix",
            "kinds": ["auto"],
            "status": "running",
            "url": "https://github.com/acme/app/actions/runs/50",
            "head": self.HEAD,
        }
        self.gh.comment(6, render_run(row))
        order = ["route", "agent", "publish", "shards", "verify", "combine"]
        jobs = [{"name": f"nexkit / {job}", "status": "completed"} for job in order[:4]]
        jobs.append({"name": "nexkit / verify (e2e)", "status": "in_progress"})
        self.gh.jobs[50] = jobs
        self.gh.runs[50] = {"status": "in_progress", "run_attempt": 1}
        self.gh.branches["main"] = self.TIP

    def read(self):
        return item_state.read(self.gh, 5)

    def push(self, conflicting=False):
        """The push run: the dispatches it made, with the state comment it left."""
        if conflicting:
            self.gh.pulls[6]["mergeable"] = False
        else:
            self.gh.strict = True
            self.gh.compares[(self.TIP, self.HEAD)] = {"behind_by": 1}
        comment, doc = self.read()
        before = (comment["body"], doc["revision"])
        with mock.patch("nexkit.maintain.time.sleep"):
            maintain(
                self.gh,
                route(self.gh, "push", self.EVENT),
                self.cfg,
                workflow="nexkit.yml",
                ref="main",
            )
        comment, doc = self.read()
        self.assertEqual((comment["body"], doc["revision"]), before)
        return [d["inputs"] for d in self.gh.dispatches]

    def dispatch(self, inputs, run=2001):
        event = {"inputs": inputs, "sender": {"login": BOT_LOGIN}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run)}):
            return route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)

    def test_the_review_after_the_push_run_s_update_stores_it_and_counts_no_round(self):
        [inputs] = self.push()
        self.assertEqual(inputs["auto"], "true,carry")
        self.assertEqual(self.gh.updated, [(6, self.HEAD)])
        before = self.read()[1]
        self.assertEqual(before["rounds"]["counted"], 0)
        self.assertTrue(before["rounds"]["toCount"])
        self.assertEqual(before["rounds"].get("updates", 0), 0)
        self.assertTrue(before["rounds"]["fixes"])
        self.assertEqual(self.dispatch(inputs)["action"], "review")
        after = self.read()[1]
        self.assertEqual(after["rounds"]["fixes"], before["rounds"]["fixes"])
        self.assertEqual(after["rounds"]["updates"], 1)
        self.assertEqual(after["rounds"]["counted"], 0)
        self.assertNotIn("toCount", after["rounds"])
        self.assertEqual(after["change"]["version"], self.NEW)
        # The old checks are cancelled, and the new head's checks are pending.
        pending = {a["kind"]: a for a in after["pending"]}
        self.assertEqual(sorted(pending), ["cancel", "runChecks"])
        self.assertEqual(pending["runChecks"]["changeVersion"], self.NEW)

    def test_the_conflict_round_after_the_push_run_s_stop_counts_no_fix_round(self):
        [inputs] = self.push(conflicting=True)
        self.assertEqual(inputs["auto"], "conflicts")
        self.assertEqual(self.read()[1]["rounds"]["counted"], 0)
        self.assertEqual(self.dispatch(inputs)["action"], "fix")
        rounds = self.read()[1]["rounds"]
        self.assertEqual((rounds["conflicts"], rounds["counted"]), (0, 0))
        self.assertIs(rounds["conflictRound"], True)
        self.assertNotIn("toCount", rounds)

    def test_a_resumed_review_after_an_update_is_not_counted(self):
        [inputs] = self.push()
        found = self.dispatch({**inputs, "auto": "true,carry,resumed"})
        self.assertEqual(found["action"], "review")
        self.assertEqual(self.read()[1]["rounds"].get("updates", 0), 0)

    def test_the_same_dispatch_run_again_stores_the_update_once(self):
        [inputs] = self.push()
        self.assertEqual(self.dispatch(inputs)["action"], "review")
        revision = self.read()[1]["revision"]
        self.assertEqual(self.dispatch(inputs)["action"], "review")
        after = self.read()[1]
        # The update is stored once. The second dispatch only reports that the checks began.
        self.assertEqual((after["revision"], after["rounds"]["updates"]), (revision + 1, 1))
        checks = next(a for a in after["pending"] if a["kind"] == "runChecks")
        self.assertTrue(checks["started"])


class UpToDateConflictRoundTest(unittest.TestCase):
    """A conflict round whose agent job found that the base branch merges cleanly already
    reports its end to the engine, which leaves the item where its checks and review left it,
    with no automatic fix round counted."""

    EVENT = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}

    def pipeline(self, fix_rounds=0, owner=False):
        """A pipeline with `merge.auto` off, played until its pull request is ready. With
        `owner`, `merge.auto` is on and a code owner's approval is missing, so GitHub refuses the
        merge and the item waits for that approval."""
        goes = []

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if "conflicts" in inputs["auto"]:
                # The base branch merges cleanly by the time the agent job looks.
                pipe.gh.pulls[int(inputs["number"])]["mergeable"] = True
                return {"agent": agent.up_to_date("main")}
            goes.append(inputs["command"])
            return done(checks=len(goes) > fix_rounds)

        pipe = Pipeline(self, config(merge={"auto": owner}), script)
        pipe.issue(5)
        if owner:
            pipe.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
            pipe.gh.files["CODEOWNERS"] = "* @olivia\n"
            pipe.gh.pr_files[6] = [{"filename": "app.py", "additions": 3, "deletions": 1}]
            pipe.gh.merge_error = GitHubError(405, "Waiting on code owner review from olivia.")
        pipe.play()
        return pipe

    def push(self, pipe, sha="e" * 40):
        """A push to the base branch that leaves the pull request conflicting. Gives the
        conflict rounds it dispatched."""
        pipe.gh.branches["main"] = sha
        pipe.gh.pulls[6]["mergeable"] = False
        before = len(pipe.gh.dispatches)
        maintain(
            pipe.gh, route(pipe.gh, "push", self.EVENT), pipe.cfg, workflow="nexkit.yml", ref="main"
        )
        pipe.drain()
        return [d for d in pipe.gh.dispatches[before:] if d["inputs"]["auto"] == "conflicts"]

    def stored(self, pipe):
        return item_state.read(pipe.gh, 5)[1]

    def test_a_round_that_finds_nothing_to_do_leaves_the_item_ready(self):
        pipe = self.pipeline()
        self.assertEqual(self.stored(pipe)["state"], "ready")
        self.assertEqual(len(self.push(pipe)), 1)
        after = self.stored(pipe)
        self.assertEqual(after["state"], "ready")
        self.assertEqual([a for a in after["pending"] if a["kind"] == "runAgent"], [])
        self.assertEqual(pipe.gh.issues[5]["state"], "open")
        pipe.check(quiet=True)

    def test_an_approval_after_that_round_merges_the_pull_request(self):
        pipe = self.pipeline(owner=True)
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        self.assertEqual(len(self.push(pipe)), 1)
        # The engine's answer is the merge, which GitHub refuses again until the owner approves.
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        self.assertEqual(self.stored(pipe)["state"], "ready")
        self.assertEqual(pipe.gh.merged, [])
        pipe.gh.merge_error = None
        pipe.approve()
        pipe.drain()
        self.assertEqual(pipe.gh.merged, [(6, pipe.gh.pulls[6]["head"]["sha"], "squash")])
        self.assertEqual(pipe.gh.issues[5]["state"], "closed")
        pipe.check(quiet=True)

    def test_a_conflict_round_that_github_refuses_to_start_is_sent_again_by_a_sweep(self):
        pipe = self.pipeline()
        refused, dispatch = [], pipe.gh.dispatch

        def refusing(workflow, ref, inputs, run_details=False):
            if inputs["auto"] == "conflicts" and not refused:
                held = [row["run"].get("next") for row in pipe.gh.run_comments(6)]
                self.assertIn(inputs, held, "the round was sent before its record was stored")
                refused.append(inputs)
                raise GitHubError(502, "Bad gateway")
            return dispatch(workflow, ref, inputs, run_details)

        pipe.gh.dispatch = refusing
        # The sweep's conflict step records the round and GitHub refuses its dispatch.
        self.assertEqual(self.push(pipe), [])
        self.assertEqual(len(refused), 1)
        self.assertFalse([c for c, _, o in pipe.played if o == "conflict_fix"])
        pipe.later(timedelta(minutes=31))
        # The base branch stays where it was: only time passed.
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        sent = [d for d in pipe.gh.dispatches if d["inputs"]["auto"] == "conflicts"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(pipe.gh.branches["main"], "e" * 40)
        self.assertIn(("fix", 6), [(c, n) for c, n, _ in pipe.played])
        # Nobody was asked about the refused dispatch: the only person needed is the accept.
        for number in (5, 6):
            for comment in pipe.gh.comments_matching(number, "a person is needed"):
                self.assertIn("with `merge.auto` off a person decides the merge", comment["body"])
        pipe.check(quiet=True)

    def test_a_clean_merge_that_github_reports_as_a_conflict_is_pushed_and_checked(self):
        """Git merges the base branch cleanly where GitHub still sees a conflict: the round
        pushes that merge, and the checks run on the new head instead of the round ending."""
        waiting = []

        def checking(pipe, number):
            doc = item_state.read(pipe.gh, 5)[1]
            checks = [a["changeVersion"] for a in doc["pending"] if a["kind"] == "runChecks"]
            waiting.append((doc["state"], checks, pipe.gh.pulls[number]["head"]["sha"]))

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if "conflicts" in inputs["auto"]:
                merged = {
                    "status": "done",
                    "summary": "Merged `main` alone.",
                    "start_head": pipe.gh.pulls[6]["head"]["sha"],
                    "start_base": "e" * 40,
                    "conflicts": [],
                    "reported_conflict": True,
                }
                return {**done(), "agent": merged, "checking": checking}
            return done()

        pipe = Pipeline(self, config(merge={"auto": False}), script)
        pipe.issue(5)
        pipe.play()
        before = pipe.gh.pulls[6]["head"]["sha"]
        self.assertEqual(len(self.push(pipe)), 1)
        [(state, checks, head)] = waiting
        self.assertNotEqual(head, before)
        self.assertEqual((state, checks), ("checking", [head]))
        self.assertNotEqual(pipe.played[-1][2], "up_to_date")
        pipe.check(quiet=True)

    def test_a_later_conflict_starts_a_new_conflict_round(self):
        pipe = self.pipeline()
        self.assertEqual(len(self.push(pipe, "e" * 40)), 1)
        self.assertEqual(len(self.push(pipe, "f" * 40)), 1)
        self.assertEqual(self.stored(pipe)["state"], "ready")
        pipe.check(quiet=True)

    def test_a_round_after_an_automatic_fix_round_keeps_its_count(self):
        pipe = self.pipeline(fix_rounds=1)
        before = self.stored(pipe)
        self.assertEqual(before["state"], "ready")
        self.assertEqual(before["rounds"]["counted"], 1)
        self.assertEqual(len(self.push(pipe)), 1)
        after = self.stored(pipe)
        self.assertEqual(after["state"], "ready")
        self.assertEqual(after["rounds"]["counted"], 1)
        self.assertEqual(counted(pipe.gh, 5), 1)
        pipe.check(quiet=True)

    def test_a_conflict_round_that_github_starts_twice_counts_one_round(self):
        """The first run resolves the conflict and loses its report. The runs after it find
        nothing to merge, so they count no round: the engine's count and the comments' count
        agree on the one round that ran an agent."""
        ran = []

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if "conflicts" in inputs["auto"]:
                ran.append(inputs["auto"])
                pipe.gh.pulls[int(inputs["number"])]["mergeable"] = True
                if len(ran) == 1:
                    return {**done(), "unreported": True}
                return {"agent": agent.up_to_date("main")}
            return done()

        pipe = Pipeline(self, config(merge={"auto": False}), script)
        pipe.issue(5)
        pipe.play()
        pipe.gh.branches["main"] = "e" * 40
        pipe.gh.pulls[6]["mergeable"] = False
        maintain(
            pipe.gh, route(pipe.gh, "push", self.EVENT), pipe.cfg, workflow="nexkit.yml", ref="main"
        )
        [first] = [d for d in pipe.gh.dispatches if d["inputs"]["auto"] == "conflicts"]
        pipe.dispatched(first["workflow"], first["ref"], dict(first["inputs"]))
        pipe.drain()
        # The lost round's dispatch is sent again, and that run also finds nothing to merge.
        up_to_date = [played for played in pipe.played if played[2] == "up_to_date"]
        self.assertGreaterEqual(len(up_to_date), 1)
        self.assertEqual(pipe.played[-1][2], "up_to_date")
        stored = self.stored(pipe)
        self.assertEqual(stored["rounds"]["conflicts"], 1)
        self.assertEqual(stored["state"], "ready")
        self.assertEqual([a for a in stored["pending"] if a["kind"] == "runAgent"], [])
        pipe.check(quiet=True)

    def test_a_conflict_at_the_merge_of_a_round_that_found_nothing_starts_the_conflict_round(self):
        """A conflict round finds nothing to merge, the engine answers the merge, and GitHub
        refuses it for a conflict: the next conflict round starts, with nobody mentioned."""
        ran = []

        def conflicting(sha):
            def move(pipe, pull):
                pipe.gh.branches["main"] = sha
                pipe.gh.pulls[pull]["mergeable"] = False
                pipe.gh.merge_error = [GitHubError(405, "Pull Request has merge conflicts")]

            return move

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if inputs["command"] == "go":
                return {**done(), "meanwhile": conflicting("e" * 40)}
            ran.append(inputs["auto"])
            if len(ran) == 1:
                # Nothing to merge, and another move of `main` before its merge.
                return {"agent": agent.up_to_date("main"), "meanwhile": conflicting("f" * 40)}
            pipe.gh.pulls[int(inputs["number"])]["mergeable"] = True
            return done()

        pipe = Pipeline(self, config(merge={"auto": True}), script)
        pipe.issue(5)
        pipe.play()
        self.assertEqual(
            [outcome for *_, outcome in pipe.played[1:]], ["conflict_fix", "conflict_fix", "merged"]
        )
        self.assertEqual(ran, ["conflicts", "conflicts"])
        self.assertEqual([m[0] for m in pipe.gh.merged], [6])
        for number in (5, 6):
            self.assertFalse(pipe.gh.comments_matching(number, "a person is needed"))
        self.assertIsNone(self.stored(pipe).get("attention"))
        rounds = [r for _, r in run_comments(pipe.gh.comments(6)) if "round" in r]
        [found] = [r for r in rounds if r.get("up_to_date")]
        self.assertEqual(found["conflicts_started"], "f" * 40)
        self.assertEqual(found["outcome"], "conflict_fix")
        body = "".join(c["body"] for c in pipe.gh.comments(6))
        self.assertNotIn("started no round to resolve it", body)
        pipe.check(quiet=True)

    def test_the_round_comment_of_a_merge_answer_is_marked_up_to_date(self):
        """The engine's answer to the round's end is the merge, which GitHub refuses, so the
        outcome is `merge_refused`. The marker still keeps the round out of the count."""
        pipe = self.pipeline(owner=True)
        self.assertEqual(len(self.push(pipe)), 1)
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        rounds = [r for _, r in run_comments(pipe.gh.comments(6)) if "round" in r]
        last = rounds[-1]
        self.assertTrue(last["conflicts"])
        self.assertEqual(last["outcome"], "merge_refused")
        self.assertIs(last["up_to_date"], True)
        self.assertEqual(self.stored(pipe)["rounds"]["conflicts"], 0)

    def test_no_conflict_round_starts_again_on_the_base_commit_that_one_found_clean(self):
        pipe = self.pipeline()
        [first] = self.push(pipe, "e" * 40)
        self.assertEqual(pipe.played[-1][2], "up_to_date")
        pipe.gh.pulls[6]["mergeable"] = False
        before = item_state.read(pipe.gh, 5)
        dispatches = len(pipe.gh.dispatches)
        started = start_conflict_round(
            pipe.gh, 6, "main", "nexkit.yml", "main", pipe.cfg["conflicts"]["max_rounds"], left=True
        )
        self.assertEqual(started, "")
        self.assertEqual(len(pipe.gh.dispatches), dispatches)
        self.assertEqual(item_state.read(pipe.gh, 5), before)
        # A conflict dispatch that GitHub sends again is dropped by `route`.
        pipe.dispatched(first["workflow"], first["ref"], dict(first["inputs"]))
        pipe.drain()
        self.assertEqual(pipe.played[-1][0], "fix")
        self.assertIn("already ran", pipe.played[-1][2])
        self.assertEqual(item_state.read(pipe.gh, 5), before)


class DuplicateConflictRoundTest(unittest.TestCase):
    """The same conflict round dispatched twice: the second run waits for the first, and
    `route` drops it. It asks the engine nothing, so it leaves no fix action pending and the
    item stays where the first round left it."""

    EVENT = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}

    def pipeline(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            if "conflicts" in inputs["auto"]:
                # The round merges the base branch: the pull request no longer conflicts.
                pipe.gh.pulls[int(inputs["number"])]["mergeable"] = True
            return done()

        pipe = Pipeline(self, config(merge={"auto": True}), script)
        pipe.issue(5)
        pipe.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        pipe.gh.files["CODEOWNERS"] = "* @olivia\n"
        pipe.gh.pr_files[6] = [{"filename": "app.py", "additions": 3, "deletions": 1}]
        pipe.gh.merge_error = GitHubError(405, "Waiting on code owner review from olivia.")
        pipe.play()
        return pipe

    def push(self, pipe, sha="e" * 40):
        """A push to the base branch that leaves the pull request conflicting, with the
        conflict round dispatched but not run. Returns that dispatch."""
        pipe.gh.branches["main"] = sha
        pipe.gh.pulls[6]["mergeable"] = False
        before = len(pipe.gh.dispatches)
        maintain(
            pipe.gh, route(pipe.gh, "push", self.EVENT), pipe.cfg, workflow="nexkit.yml", ref="main"
        )
        [found] = [d for d in pipe.gh.dispatches[before:] if d["inputs"]["auto"] == "conflicts"]
        return found

    def twice(self, pipe):
        """The conflict round, dispatched a second time before either runs."""
        first = self.push(pipe)
        pipe.dispatched(first["workflow"], first["ref"], dict(first["inputs"]))
        return first, pipe.gh.dispatches[-1]

    def stored(self, pipe):
        return item_state.read(pipe.gh, 5)[1]

    def fixes(self, pipe):
        return [a for a in self.stored(pipe)["pending"] if a["kind"] == "runAgent"]

    def test_the_dropped_duplicate_leaves_no_fix_action_and_an_approval_merges(self):
        pipe = self.pipeline()
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        self.twice(pipe)
        pipe.drain()
        self.assertEqual(pipe.played[-2][2], "merge_refused")
        self.assertEqual(pipe.played[-1][0], "fix")
        self.assertIn("already ran", pipe.played[-1][2])
        self.assertEqual(self.stored(pipe)["state"], "ready")
        self.assertEqual(self.fixes(pipe), [])
        pipe.gh.merge_error = None
        pipe.approve()
        pipe.drain()
        self.assertEqual(pipe.gh.merged, [(6, pipe.gh.pulls[6]["head"]["sha"], "squash")])
        pipe.check(quiet=True)

    def test_the_dropped_run_stores_nothing_before_its_sweep_runs(self):
        pipe = self.pipeline()
        _, second = self.twice(pipe)
        while pipe.handled < len(pipe.gh.dispatches):
            pipe.drain_one()
            if pipe.played[-1][0] == "fix" and "already ran" in str(pipe.played[-1][2]):
                break
        self.assertIn("already ran", pipe.played[-1][2])
        stored = self.stored(pipe)
        self.assertEqual(self.fixes(pipe), [])
        events = stored["recentEvents"]
        self.assertNotIn(f"dispatch-{second['run_id']}", [str(e) for e in events])
        self.assertFalse([e for e in events if str(second["run_id"]) in str(e)])
        pipe.drain()
        self.assertEqual(self.fixes(pipe), [])

    def test_a_newer_base_commit_starts_a_round_after_the_duplicate_was_dropped(self):
        pipe = self.pipeline()
        self.twice(pipe)
        pipe.drain()
        self.assertIn("already ran", pipe.played[-1][2])
        before = len(pipe.played)
        newer = self.push(pipe, "f" * 40)
        pipe.drain()
        self.assertEqual(newer["inputs"]["auto"], "conflicts")
        ran = pipe.played[before:]
        self.assertEqual(len(ran), 1)
        self.assertEqual(ran[0][0], "fix")
        self.assertNotIn("already ran", str(ran[0][2]))
        pipe.check(quiet=True)


class LostAgentRunTest(unittest.TestCase):
    """A fix action that the stored state holds as pending, though the run that took its
    dispatch ended and nothing carries it out, as a duplicate dispatch that `route` dropped
    leaves it: one sweep lets it go once the state has not changed for
    `autopilot.lost_after_minutes`, and the item goes where its last review left it."""

    EVENT = DuplicateConflictRoundTest.EVENT
    pipeline = DuplicateConflictRoundTest.pipeline
    push = DuplicateConflictRoundTest.push
    stored = DuplicateConflictRoundTest.stored
    fixes = DuplicateConflictRoundTest.fixes

    def lost(self, pipe, status="completed"):
        """A person's fix request that the item stored with the dispatch of run 999, which is
        `status`, and that no run carries out. Returns the pending action."""
        pipe.gh.runs[999] = {"status": status}
        event = host._event(
            "requested",
            5,
            None,
            "dispatch-999",
            what="fix",
            by=host._person("olivia", "writer"),
            note="",
            plan=None,
        )
        host.decide(pipe.gh, pipe.cfg, 5, event, pull=6, write=True)
        [action] = self.fixes(pipe)
        self.assertFalse(action.get("started"))
        return action

    def wait(self, pipe, minutes):
        pipe.later(timedelta(minutes=minutes))

    def overdue(self, pipe):
        return pipe.cfg["autopilot"]["lost_after_minutes"] + 1

    def refused(self, pipe, text, *, pull=True):
        """A writer's comment `text` on pull request 6 (or issue 5), routed as the run of the
        comment is. Returns the decision."""
        number = 6 if pull else 5
        asked = pipe.gh.human_comment(number, text, login="olivia", at="2026-01-02T00:00:01Z")
        issue = {"number": number, **({"pull_request": {}} if pull else {})}
        event = {"action": "created", "issue": issue, "comment": asked}
        return routed(pipe.gh, pipe.cfg, event)[0]

    def test_a_fix_command_names_the_run_that_waits_and_the_sweep_for_an_item_autopilot_takes(self):
        pipe = self.pipeline()
        action = self.lost(pipe)
        self.assertEqual(self.stored(pipe)["state"], "fixing")
        decision = self.refused(pipe, "/nexkit fix Merge main")
        self.assertEqual((decision["action"], decision["reply_to"]), ("none", 6))
        reason = decision["reason"]
        self.assertIn(action["id"], reason)
        self.assertIn("fix", reason)
        self.assertIn(action["changeVersion"][:7], reason)
        self.assertIn("has not started", reason)
        self.assertIn("autopilot.lost_after_minutes", reason)
        self.assertNotIn("/nexkit plan", reason)
        self.assertNotIn("/nexkit go", reason)

    def test_a_fix_command_names_no_sweep_when_autopilot_does_not_take_the_item(self):
        pipe = self.pipeline()
        action = self.lost(pipe)
        pipe.cfg["autopilot"]["enabled"] = False
        decision = self.refused(pipe, "/nexkit fix Merge main")
        self.assertEqual(decision["action"], "none")
        reason = decision["reason"]
        self.assertIn(action["id"], reason)
        self.assertIn("push a commit", reason)
        self.assertIn("then comment `/nexkit review`", reason)
        self.assertNotIn("lost_after_minutes", reason)
        self.assertNotIn("/nexkit plan", reason)
        self.assertNotIn("/nexkit go", reason)

    def test_a_push_then_a_review_command_leaves_no_pending_fix_run(self):
        pipe = self.pipeline()
        self.lost(pipe)
        new = pipe.head(6)
        decision = self.refused(pipe, "/nexkit review")
        self.assertEqual(decision["action"], "review")
        self.assertEqual(decision["head"], new)
        self.assertEqual(self.fixes(pipe), [])
        self.assertEqual(self.stored(pipe)["state"], "checking")

    def test_a_started_run_is_named_as_running(self):
        pipe = self.pipeline()
        self.lost(pipe)
        doc = self.stored(pipe)
        [action] = [a for a in doc["pending"] if a["kind"] == "runAgent"]
        why = {"reason": "running", "waitFor": {**action, "started": True}}
        reason = host.command_refusal(pipe.gh, pipe.cfg, 5, "fix", pull=6, why=why)
        self.assertIn(action["id"], reason)
        self.assertIn("is running", reason)
        self.assertNotIn("lost_after_minutes", reason)
        self.assertNotIn("/nexkit plan", reason)

    def test_a_refusal_with_nothing_pending_names_the_engines_cause_not_the_state(self):
        pipe = self.pipeline()
        round_stored(pipe.gh, pipe.cfg, 5, 6, state="accepting")
        decision = self.refused(pipe, "/nexkit fix x")
        reason = decision["reason"]
        self.assertIn(host.REFUSAL_WORDS["wrongState"], reason)
        self.assertNotIn("`accepting`", reason)
        # The engine starts no fix while the item is `accepting`. This one waits for a person
        # (`acceptRefused`), so the reply is that wait's step, which is the merge, and says that
        # the command started nothing.
        self.assertIn("merge the pull request yourself", reason)
        self.assertIn("NexKit starts nothing for this command", reason)
        before = reason.split("NexKit starts nothing for this command")[0]
        for command in ("fix", "plan", "go"):
            self.assertNotIn(f"/nexkit {command}", before)

    def test_an_engine_refusal_on_a_nexkit_pull_request_points_to_its_own_commands(self):
        pipe = self.pipeline()
        for text in ("/nexkit fix x", "/nexkit review"):
            with mock.patch.object(host, "command", side_effect=host.Refused("no")):
                decision = self.refused(pipe, text)
            self.assertEqual(decision["action"], "none", text)
            self.assertIn("/nexkit fix", decision["reason"], text)
            self.assertNotIn("/nexkit plan", decision["reason"], text)
            self.assertNotIn("/nexkit go", decision["reason"], text)

    def test_an_engine_refusal_on_an_issue_with_a_nexkit_pull_request_names_the_pull_request(self):
        pipe = self.pipeline()
        with mock.patch.object(host, "command", side_effect=host.Refused("no")):
            decision = self.refused(pipe, "/nexkit plan", pull=False)
        self.assertEqual((decision["action"], decision["reply_to"]), ("none", 5))
        self.assertIn("#6", decision["reason"])
        self.assertNotIn("/nexkit plan", decision["reason"])
        self.assertNotIn("/nexkit go", decision["reason"])

    def test_the_action_is_let_go_then_an_approval_merges_and_a_conflict_starts_one_round(self):
        pipe = self.pipeline()
        self.assertEqual(pipe.played[-1][2], "merge_refused")
        self.lost(pipe)
        self.assertEqual(self.stored(pipe)["state"], "fixing")
        self.wait(pipe, self.overdue(pipe))
        pipe.sweep()
        pipe.drain()
        self.assertEqual(self.fixes(pipe), [])
        self.assertEqual(self.stored(pipe)["state"], "ready")
        pipe.gh.merge_error = None
        pipe.approve()
        pipe.drain()
        self.assertEqual(pipe.gh.merged, [(6, pipe.gh.pulls[6]["head"]["sha"], "squash")])
        pipe.check(quiet=True)

    def test_a_newer_base_commit_starts_one_conflict_round_after_it_was_let_go(self):
        pipe = self.pipeline()
        self.lost(pipe)
        self.wait(pipe, self.overdue(pipe))
        pipe.sweep()
        pipe.drain()
        self.assertEqual(self.stored(pipe)["state"], "ready")
        before = len(pipe.played)
        self.push(pipe, "f" * 40)
        pipe.drain()
        ran = pipe.played[before:]
        self.assertEqual([command for command, *_ in ran], ["fix"])
        pipe.check(quiet=True)

    def test_a_merge_that_is_refused_again_asks_for_the_code_owner(self):
        pipe = self.pipeline()
        self.lost(pipe)
        self.wait(pipe, self.overdue(pipe))
        pipe.sweep()
        pipe.drain()
        needs = collect(pipe.gh, pipe.cfg, workers=1)["needs_person"]
        self.assertTrue(any("code owner" in item["reason"] for item in needs), needs)
        self.assertEqual(self.fixes(pipe), [])

    def test_the_action_stays_while_a_round_comment_says_running(self):
        pipe = self.pipeline()
        action = self.lost(pipe)
        [(comment, run)] = [(c, r) for c, r in run_comments(pipe.gh.comments(6)) if "round" in r][
            -1:
        ]
        # The round's own run is still going.
        pipe.gh.runs[998] = {"status": "in_progress"}
        run.update(status=autopilot.RUNNING, url="https://github.com/acme/app/actions/runs/998")
        pipe.gh.update_comment(comment["id"], with_run(comment["body"], run))
        self.wait(pipe, self.overdue(pipe))
        pipe.sweep()
        pipe.drain()
        self.assertEqual([a["id"] for a in self.fixes(pipe)], [action["id"]])

    def test_the_action_stays_while_the_newest_dispatch_run_is_queued(self):
        pipe = self.pipeline()
        action = self.lost(pipe, "queued")
        self.wait(pipe, self.overdue(pipe))
        pipe.sweep()
        pipe.drain()
        self.assertEqual([a["id"] for a in self.fixes(pipe)], [action["id"]])

    def test_the_action_stays_while_the_state_was_written_within_the_wait(self):
        pipe = self.pipeline()
        action = self.lost(pipe)
        self.wait(pipe, pipe.cfg["autopilot"]["lost_after_minutes"] - 1)
        pipe.sweep()
        pipe.drain()
        self.assertEqual([a["id"] for a in self.fixes(pipe)], [action["id"]])

    def test_after_a_failed_review_a_person_is_mentioned_once_and_status_lists_the_reason(self):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return plan()
            return done(verdict="request_changes")

        pipe = Pipeline(self, config(fix={"max_auto_rounds": 0}), script)
        pipe.issue(5)
        pipe.play()
        # The review requested changes, and no automatic fix round is left.
        self.assertEqual(self.stored(pipe)["rounds"]["lastReview"]["verdict"], "request_changes")
        action = self.lost(pipe)
        self.wait(pipe, self.overdue(pipe))
        pipe.sweep()
        pipe.drain()
        self.assertEqual(self.fixes(pipe), [])
        self.assertEqual(self.stored(pipe)["state"], "failed")
        found = [
            c
            for number in (5, 6)
            for c in pipe.gh.comments_matching(number, "a person is needed")
            if f"`{action['id']}`" in c["body"]
        ]
        self.assertEqual(len(found), 1)
        self.assertIn("`/nexkit fix`", found[0]["body"])
        needs = collect(pipe.gh, pipe.cfg, workers=1)["needs_person"]
        [item] = [n for n in needs if f"`{action['id']}`" in n["reason"]]
        self.assertIn("`/nexkit fix`", item["reason"])
        self.assertEqual(len([n for n in needs if n["number"] == item["number"]]), 1)
        pipe.sweep()
        pipe.drain()
        again = [
            c
            for number in (5, 6)
            for c in pipe.gh.comments_matching(number, "a person is needed")
            if f"`{action['id']}`" in c["body"]
        ]
        self.assertEqual(len(again), 1)
        pipe.check(quiet=True)


class LimitedRouteTest(unittest.TestCase):
    """A writer's command that GitHub's rate limit stops in `route` (docs/failure-handling.md): the
    `route` job writes nothing and hands it to the `maintain` job of its run, which sleeps until
    a near reset, has the engine store the `githubLimit` wait and shows the paused run. It sends
    the `step` that resumes it at once after a sleep. A far or unknown reset (after
    `usage_limit.retry_minutes`) is not slept for: the waiting run starts the command once the wait
    ends, and with `usage_limit.resume` off the writer gets the reply to comment again. The
    command then runs once more, as the writer's `(resumed)` command,
    counting no budget and mentioning no one. If the limit stops that run too, the writer gets the
    reply with the step to comment again, and nothing starts it a third time."""

    RESET = timedelta(minutes=5)

    def setUp(self):
        env = mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "50", "GITHUB_EVENT_NAME": ""})
        env.start()
        self.addCleanup(env.stop)
        # The harness routes a run without `cli`, which sets the Why of a resumed round.
        real = route

        def routed(gh, *args, **kwargs):
            decision = real(gh, *args, **kwargs)
            if decision.get("resumed"):
                decision["started_by"] = progress.started_by(gh, decision)
            return decision

        patched = mock.patch("tests.test_scenarios.route", routed)
        patched.start()
        self.addCleanup(patched.stop)
        self.error = None

    def pipeline(self, **kw):
        def script(pipe, inputs):
            return plan() if inputs["command"] == "plan" else done()

        kw.setdefault("autopilot", {"enabled": False})
        pipe = Pipeline(self, config(**kw), script)
        pipe.gh.add_issue(5, title="Issue 5")
        pipe.gh.add_pull(9, 0, branch="upgrade/nexkit")
        pipe.head(9)
        return pipe

    def limit(self, after=RESET):
        """GitHub's rate limit, which resets `after` from now (never, for None)."""
        reset = None if after is None else datetime.now(UTC) + after
        self.error = GitHubError(403, "API rate limit exceeded for installation", reset)
        return self.error

    @staticmethod
    def comment(pipe, number, text, on_pull=False):
        asked = pipe.gh.human_comment(
            number, text, login="olivia", at=autopilot.iso(datetime.now(UTC))
        )
        issue = {"number": number, **({"pull_request": {}} if on_pull else {})}
        return {"action": "created", "issue": issue, "comment": asked}

    def routed(self, gh, pipe, event, fault=None, after=RESET):
        """The run of the writer's comment as `nexkit route` makes it (`cli.route_event`). With
        `fault`, the number of the item whose comments GitHub refuses to read, from the moment its
        events were taken, or None to leave the rate limit to the caller. Returns the decision."""
        real, out = cli._take, io.StringIO()

        def take(gh_, cfg, name, found):
            taken = real(gh_, cfg, name, found)
            if fault is not None:
                pipe.gh.comments_errors[fault] = self.limit(after)
            return taken

        with mock.patch.object(cli, "_take", take), contextlib.redirect_stdout(out):
            decision, cfg = cli.route_event(gh, pipe.cfg, None, "issue_comment", event)
        return decision

    def maintained(self, pipe, decision, gh=None, recover=None):
        """The `maintain` job of the hand-over: its sleep clears the fault, and the clock moves
        past the reset. Returns the lines of the job and how long it slept."""
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            pipe.gh.comments_errors.clear()
            if recover:
                recover()
            pipe.clock.move(timedelta(seconds=seconds))

        with contextlib.redirect_stdout(io.StringIO()):
            lines = pipe.job(
                lambda: limited_command(
                    gh or pipe.gh, pipe.cfg, decision, "nexkit.yml", "main", sleep=sleep
                )
            )
        return lines, slept

    def assert_resumed(self, pipe, number, command, kind=None, known=True):
        """The paused run and the resumed round of the command on `number`: the table's lines,
        and no one mentioned. Without `known`, GitHub gave no reset, and the line says so."""
        [paused] = [c for c in pipe.gh.run_comments(number) if c["run"].get("limited") == "route"]
        opening = pauses.PAUSES["githubLimit"].opening
        runs = "runs" if known else "could not read when it resets, so it runs"
        self.assertIn(f"⏸️ {opening}. NexKit {runs}", paused["body"])
        self.assertIn(f"`/nexkit {command}` again", paused["body"])
        self.assertIn("A new command here replaces this.", paused["body"])
        self.assertEqual(paused["run"]["status"], "continued")
        self.assertIn("after GitHub's API rate limit", paused["body"])
        self.assertIn("Resumed", paused["body"])
        why = "**Why:** NexKit started it again after GitHub's API rate limit reset"
        [again] = [c for c in pipe.gh.run_comments(number) if why in c["body"]]
        if kind:
            self.assertIn(kind, again["run"]["trigger"])
        for comment in pipe.gh.comments(number):
            # A name in a code span notifies no one: the run comment's Why names the writer so.
            self.assertIsNone(re.search(r"(?<!`)@olivia", comment["body"]), comment["body"])
            self.assertNotIn("a person is needed", comment["body"])
            self.assertNotIn(host.UNFIT_DO, comment["body"])
            self.assertNotIn("comment the command again", comment["body"])
        return again

    def counts(self, pipe, number):
        rounds = (item_state.read(pipe.gh, number)[1] or {}).get("rounds") or {}
        return {key: rounds.get(key) for key in ("counted", "toCount", "conflicts")}

    def test_a_review_of_a_persons_pull_request_that_the_limit_stops_at_the_state_runs_again(self):
        pipe = self.pipeline()
        event = self.comment(pipe, 9, "/nexkit review", on_pull=True)
        before = list(pipe.gh.reactions)
        decision = self.routed(pipe.gh, pipe, event, fault=9)
        # The stop wrote nothing: not a reply, not a reaction.
        self.assertEqual(
            (decision["action"], decision["task"], decision["command"], decision["target"]),
            ("maintain", "limited", "review", 9),
        )
        self.assertEqual(decision["actor"], "olivia")
        # The stop wrote nothing: no reply and no reaction.
        self.assertEqual(pipe.gh.reactions, before)
        pipe.gh.comments_errors.clear()
        written = [c for c in pipe.gh.comments(9) if c["user"]["login"] == BOT_LOGIN]
        self.assertEqual(len(written), len(pipe.state_comments(9)))
        pipe.gh.comments_errors[9] = self.error
        lines, slept = self.maintained(pipe, decision)
        self.assertGreater(slept[0], 4 * 60)
        self.assertEqual(pipe.played, [])
        pipe.drain()
        self.assertEqual(pipe.played, [("review", 9, "person_reviewed")])
        self.assertEqual(pipe.reviews, 1)
        self.assert_resumed(pipe, 9, "review", kind="resumed")
        self.assertEqual(self.counts(pipe, 9), {"counted": 0, "toCount": None, "conflicts": 0})
        pipe.check(quiet=True)

    def test_a_plan_on_an_issue_that_the_limit_stops_at_the_state_runs_again(self):
        pipe = self.pipeline()
        event = self.comment(pipe, 5, "/nexkit plan")
        decision = self.routed(pipe.gh, pipe, event, fault=5)
        self.assertEqual(
            (decision["task"], decision["command"], decision["on_pull"]), ("limited", "plan", False)
        )
        self.maintained(pipe, decision)
        self.assertEqual(self.counts(pipe, 5), {"counted": 0, "toCount": None, "conflicts": 0})
        self.assertEqual(pipe.played, [])
        pipe.drain()
        self.assertEqual(pipe.played, [("plan", 5, "planned")])
        self.assert_resumed(pipe, 5, "plan")
        self.assertEqual(self.counts(pipe, 5), {"counted": 0, "toCount": None, "conflicts": 0})
        pipe.check(quiet=True)

    def test_a_stop_while_the_events_of_a_persons_pull_request_are_taken_ends_the_same_way(self):
        pipe = self.pipeline()
        event = self.comment(pipe, 9, "/nexkit review", on_pull=True)
        # The pull request has no state comment: `route` reads the comments to store the first.
        pipe.gh.comments_errors[9] = self.limit()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            decision, cfg = cli.route_event(pipe.gh, pipe.cfg, None, "issue_comment", event)
        self.assertEqual((decision["task"], decision["command"]), ("limited", "review"))
        self.assertIs(cfg, pipe.cfg)
        pipe.gh.comments_errors.clear()
        self.assertEqual(pipe.state_comments(9), [])
        pipe.gh.comments_errors[9] = self.error
        self.maintained(pipe, decision)
        pipe.drain()
        self.assertEqual(pipe.played, [("review", 9, "person_reviewed")])
        self.assert_resumed(pipe, 9, "review", kind="resumed")
        self.assertEqual(self.counts(pipe, 9), {"counted": 0, "toCount": None, "conflicts": 0})
        pipe.check(quiet=True)

    def test_a_stop_after_the_command_is_stored_starts_it_again_and_not_a_reply(self):
        # A pull request: `route` reads the comments after the engine stored the review.
        pipe = self.pipeline()
        event = self.comment(pipe, 9, "/nexkit review", on_pull=True)
        real = host.command

        def stored(*args, **kwargs):
            answer = real(*args, **kwargs)
            pipe.gh.comments_errors[9] = self.limit()
            return answer

        with mock.patch.object(host, "command", stored), contextlib.redirect_stdout(io.StringIO()):
            decision, _ = cli.route_event(pipe.gh, pipe.cfg, None, "issue_comment", event)
        self.assertEqual((decision["task"], decision["command"]), ("limited", "review"))
        lines, _ = self.maintained(pipe, decision)
        self.assertNotIn(EARLIER_RUN, " ".join(lines))
        self.assertEqual(pipe.played, [])
        pipe.drain()
        self.assertEqual(pipe.played, [("review", 9, "person_reviewed")])
        self.assert_resumed(pipe, 9, "review", kind="resumed")
        self.assertEqual(self.counts(pipe, 9), {"counted": 0, "toCount": None, "conflicts": 0})
        pipe.check(quiet=True)

    def test_an_issue_stop_after_the_command_is_stored_starts_it_again(self):
        # An issue: `route` reads the default branch after the engine stored the plan.
        pipe = self.pipeline()
        event = self.comment(pipe, 5, "/nexkit plan")
        refusing = Stopping(pipe.gh, at=("default_branch", 0), error=self.limit())
        with contextlib.redirect_stdout(io.StringIO()):
            decision, _ = cli.route_event(refusing, pipe.cfg, None, "issue_comment", event)
        self.assertEqual((decision["task"], decision["command"]), ("limited", "plan"))
        self.assertIn("default_branch", refusing.calls)
        lines, _ = self.maintained(pipe, decision)
        self.assertNotIn(EARLIER_RUN, " ".join(lines))
        pipe.drain()
        self.assertEqual(pipe.played, [("plan", 5, "planned")])
        self.assert_resumed(pipe, 5, "plan")
        self.assertEqual(self.counts(pipe, 5), {"counted": 0, "toCount": None, "conflicts": 0})
        pipe.check(quiet=True)

    def test_a_stop_of_every_call_writes_nothing_and_the_command_starts_after_the_reset(self):
        pipe = self.pipeline()
        event = self.comment(pipe, 5, "/nexkit plan")
        before = {n: list(c) for n, c in pipe.gh.issue_comments.items()}
        refusing = Stopping(pipe.gh, error=self.limit(), everything=True)
        with contextlib.redirect_stdout(io.StringIO()):
            decision, _ = cli.route_event(refusing, pipe.cfg, None, "issue_comment", event)
        self.assertEqual(decision["task"], "limited")
        self.assertEqual(pipe.gh.issue_comments, before)
        self.assertEqual((pipe.gh.reactions, pipe.gh.dispatches), ([], []))
        # The job holds no GitHub call before its sleep: every one refuses until it clears.
        calls, asleep = len(refusing.calls), []

        def recover():
            asleep.append(len(refusing.calls))
            refusing.recover()

        lines, slept = self.maintained(pipe, decision, gh=refusing, recover=recover)
        self.assertEqual(asleep, [calls])
        self.assertEqual(pipe.played, [])
        pipe.drain()
        self.assertEqual(pipe.played, [("plan", 5, "planned")])
        self.assert_resumed(pipe, 5, "plan")

    def test_a_far_reset_pauses_the_review_with_no_sleep_and_runs_it_after_the_reset(self):
        pipe = self.pipeline()
        event = self.comment(pipe, 9, "/nexkit review", on_pull=True)
        far = timedelta(minutes=90)
        decision = self.routed(pipe.gh, pipe, event, fault=9, after=far)
        self.assertEqual((decision["task"], decision["command"]), ("limited", "review"))
        # No sleep clears the fault here: GitHub answers again by itself.
        pipe.gh.comments_errors.clear()
        lines, slept = self.maintained(pipe, decision)
        self.assertEqual(slept, [])
        doc = item_state.read(pipe.gh, 9)[1]
        [wait] = [w for w in doc["waits"] if w["for"] == "githubLimit"]
        self.assertEqual(wait["until"], decision["reset"])
        [paused] = [c for c in pipe.gh.run_comments(9) if c["run"].get("limited") == "route"]
        self.assertEqual(paused["run"]["status"], "paused")
        self.assertIn("⏸️ GitHub's API rate limit", paused["body"])
        self.assertIn("A new command here replaces this.", paused["body"])
        self.assertEqual(pipe.played, [])
        self.assertEqual(self.counts(pipe, 9), {"counted": 0, "toCount": None, "conflicts": 0})
        # The waiting run, not a `step`, is what the job sent.
        self.assertEqual([d["inputs"]["command"] for d in pipe.gh.dispatches], ["resume"])
        pipe.drain()
        self.assertGreaterEqual(pipe.elapsed, timedelta(minutes=89))
        self.assertEqual(pipe.played, [("review", 9, "person_reviewed")])
        self.assert_resumed(pipe, 9, "review", kind="resumed")
        self.assertEqual(self.counts(pipe, 9), {"counted": 0, "toCount": None, "conflicts": 0})
        pipe.check(quiet=True)

    def test_an_unknown_reset_pauses_the_plan_for_the_retry_minutes_and_runs_it_after_them(self):
        pipe = self.pipeline()
        event = self.comment(pipe, 5, "/nexkit plan")
        decision = self.routed(pipe.gh, pipe, event, fault=5, after=None)
        self.assertEqual((decision["task"], decision["reset"]), ("limited", None))
        pipe.gh.comments_errors.clear()
        lines, slept = self.maintained(pipe, decision)
        self.assertEqual(slept, [])
        retry = timedelta(minutes=pipe.cfg["usage_limit"]["retry_minutes"])
        doc = item_state.read(pipe.gh, 5)[1]
        [wait] = [w for w in doc["waits"] if w["for"] == "githubLimit"]
        self.assertEqual(
            autopilot.parse_iso(wait["until"]), autopilot.parse_iso(decision["at"]) + retry
        )
        self.assertEqual(pipe.played, [])
        self.assertEqual(self.counts(pipe, 5), {"counted": 0, "toCount": None, "conflicts": 0})
        pipe.drain()
        self.assertGreaterEqual(pipe.elapsed, retry - timedelta(minutes=1))
        self.assertEqual(pipe.played, [("plan", 5, "planned")])
        self.assert_resumed(pipe, 5, "plan", known=False)
        self.assertEqual(self.counts(pipe, 5), {"counted": 0, "toCount": None, "conflicts": 0})
        pipe.check(quiet=True)

    def test_a_far_reset_with_resume_off_gets_the_reply_to_comment_again_and_stores_no_wait(self):
        pipe = self.pipeline(usage_limit={"resume": False})
        event = self.comment(pipe, 9, "/nexkit review", on_pull=True)
        far = timedelta(minutes=90)
        real, out = cli._take, io.StringIO()

        def take(gh_, cfg, name, found):
            taken = real(gh_, cfg, name, found)
            pipe.gh.comments_errors[9] = self.limit(far)
            return taken

        with mock.patch.object(cli, "_take", take), contextlib.redirect_stdout(out):
            decision, _ = cli.route_event(pipe.gh, pipe.cfg, None, "issue_comment", event)
        self.assertEqual(decision["action"], "none")
        self.assertTrue(decision["reason"].startswith(host.UNREAD_PULL_DO.format(pull=9)))
        pipe.gh.comments_errors.clear()
        doc = item_state.read(pipe.gh, 9)[1]
        self.assertEqual([w for w in (doc or {}).get("waits", []) if w["for"] == "githubLimit"], [])
        self.assertEqual(
            [c for c in pipe.gh.run_comments(9) if c["run"].get("limited") == "route"], []
        )
        self.assertEqual(pipe.gh.dispatches, [])

    def test_a_restart_that_the_limit_stops_again_gets_the_reply_and_starts_no_third_time(self):
        pipe = self.pipeline(autopilot={"enabled": True})
        pipe.gh.add_issue(7, title="Issue 7")
        event = self.comment(pipe, 7, "/nexkit plan")
        decision = self.routed(pipe.gh, pipe, event, fault=7)
        self.maintained(pipe, decision)
        # The `step` runs and sends the resumed command, which the limit stops again.
        pipe.drain_one()
        self.assertEqual(pipe.gh.dispatches[-1]["inputs"]["auto"], "resume:githubLimit")
        pipe.gh.comments_errors[7] = self.limit()
        post = pipe.gh.comment

        def reply(number, body):
            # GitHub answers again by the time the writer is told.
            pipe.gh.comments_errors.clear()
            return post(number, body)

        pipe.gh.comment = reply
        pipe.drain()
        [(command, number, outcome)] = pipe.played
        self.assertEqual((command, number), ("plan", 7))
        self.assertIn(host.UNREAD_DO.split(",")[0], outcome)
        replies = pipe.gh.comments_matching(7, host.UNREAD_DO.split(",")[0])
        self.assertEqual(len(replies), 1)
        # Later sweeps, with GitHub answering again, start nothing: the command ran no agent.
        for _ in range(3):
            pipe.later(timedelta(hours=7))
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        self.assertEqual(len(pipe.played), 1)
        self.assertEqual(pipe.reviews, 0)
        self.assertEqual(len(pipe.gh.comments_matching(7, host.UNREAD_DO.split(",")[0])), 1)
        pipe.check(quiet=True)


if __name__ == "__main__":
    unittest.main()
