"""Random walks of the GitHub host against its rules.

usage: python3 tests/host_walk.py [--walks N] [--seed S] [--steps M] [--walk W] [--show]

Each walk starts two or three issues in one milestone, with autopilot on, a hold label, automatic
merges, and small limits for automatic fix rounds and conflict rounds. It plays up to `--steps`
events through the scenarios' `Pipeline`, the real `route`, `maintain`, `report` and autopilot on
an in-memory GitHub: a writer's command (`plan`, `go`, `fix`, `review`, `split`, `trust`) on an
issue or its pull request, a person's push to a NexKit branch, a move of the base branch that makes
a pull request conflict, a merge, a closed issue, a hold label added or removed, a blocker marked
or unmarked, and an autopilot sweep. Time also moves on an hour, and the scheduled run plays after
it (`schedule`), or GitHub never runs that scheduled run (`schedule-lost`). `dispatch-lost` makes
GitHub drop the next dispatch of a resume, a step or an autopilot sweep that the following event
queues. Each run's agent, checks and review give a scripted result: done, blocked, an error,
questions, failing checks or findings. A run's agent or review can also stop at the usage limit,
with a known reset (`paused-reset`) or without one (`paused-no-reset`). A command run that the
pipeline dispatched may end in one of GitHub's faults: it never starts (`lost`), a newer run in the
issue's queue replaces it before it starts (`replaced`) or cancels it after its round comment
(`cancelled-after-start`), it ends without its report (`unreported`), or GitHub's rate limit stops
its report (`rate-limited-report`). The `rate-limit` event leaves the App too few API calls until a
reset, 10 to 60 minutes away.
After each event it plays the runs that the event started and checks `RULES`: the rules that
`Pipeline.check` asserts (an issue in scope is carried on or waits for a person, listed and
mentioned, and the fix budget counts right), a loop of dispatches, a crash, and `step`. When a sweep
ran, or a scheduled run did, and nothing is left to run, it checks that nothing is stuck. A sweep
leaves a paused run alone, since its resume is still on its way. A scheduled run checks even while
runs are paused. Each walk ends with a scheduled run, and then time moves on (`Pipeline.play`).
A walk stops at its first broken rule: the state after it is already wrong.

The walk also follows the steps that a person is asked for, as `tests.reasons.follow` plays them:
the step that a mention names for an issue that waits for a person, and the step that a reply names
to a writer's command that started nothing. It does so at a rate of `FOLLOW`, from its own random
generator. A step is followed only when it can be played: a command, a deletion, or an action on
the fake GitHub, such as a merge or a push. A pull request that a person closes is not followed,
and neither is a step that a person does by hand first. The `step` rule fails when a followed
command starts nothing, or when the issue still waits for the same reason with its stored state
unchanged after the step and the runs that it started. A push, a blocker mark and a lapse of time
reach NexKit only at its next sweep, so no mention is checked until a sweep runs (`UNSEEN`). A
followed push does the same.

Walk W of seed S plays the same events whatever else runs. Every walk reads one fixed clock
(`frozen_clock`), so the same seed also plays the same events in every run. A broken rule prints
`--walk W --seed S`, and `--show` prints its steps, which can become a scenario in
`tests/test_scenarios.py`. It prints how often each rule broke, with one example, and exits 1 when
one broke that `KNOWN` does not list.

`tests/test_host_walk.py` plays a fixed sample of walks in the unit tests, and shows that a broken
autopilot is seen. `tests/walk.py` plays the engine in the same way.
"""

import argparse
import collections
import contextlib
import io
import random
import re
import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nexkit import autopilot, item_state  # noqa: E402
from nexkit.maintain import maintain, paused_runs  # noqa: E402
from nexkit.route import route, work_item  # noqa: E402
from tests import reasons  # noqa: E402
from tests import test_scenarios as scenarios  # noqa: E402
from tests.support import make_config  # noqa: E402

RULES = {
    "stuck": "an issue in scope is carried on by a run that exists, or waits for a person",
    "not-listed": "an issue that waits for a person is listed under Needs a person with its reason",
    "not-mentioned": "an issue that waits for a person is mentioned to `notify`",
    "budget": "automatic fix rounds count only rounds that ran or published, within the limit",
    "loop": "one event starts a bounded number of runs",
    "crash": "the host raises no exception",
    "step": "a step that a person is asked for starts its command, or changes the issue's wait or "
    "stored state",
}
# What `Pipeline.check` says first in the message of each rule that it asserts.
PREFIXES = {
    "stuck with nothing running:": "stuck",
    "not listed:": "not-listed",
    "nobody mentioned:": "not-mentioned",
    "budget:": "budget",
}

# A broken rule that a person has accepted until its bug is fixed: (rule, seed, walk) -> the
# issue that tracks the bug, or what it is while no issue is filed yet. A walk that ends in a
# listed rule is counted apart and does not fail the run. Drop the entry with the fix.
NOT_FILED_LOST_START = (
    "not filed yet: a command that GitHub never ran, or that a newer run replaced before it "
    "started, waits for the next sweep to start it again, so the check after a sweep finds "
    "nothing running for its issue. A sweep that GitHub never ran starts nothing either. The "
    "hourly run sends one"
)
NOT_FILED_LOST_ROUND = (
    "not filed yet: a fix round that GitHub never ran still counts in the engine's stored "
    "count, while `budget` counts only the rounds that ran or published"
)
NOT_FILED_CANCELLED_ROUND = (
    "not filed yet: a fix round that a newer run cancelled after its round comment counts in "
    "`budget`, which reads the comment, but the engine's stored count does not, since no "
    "report stored it; a person decides which is right"
)
NOT_FILED_UNREPORTED_ROUND = (
    "not filed yet: a fix round whose run ended without its report counts once in the engine's "
    "stored count, but `budget` counts its comment and the fix dispatch that runs it again as "
    "two rounds"
)
NOT_FILED_UNREPORTED_WAIT = (
    "not filed yet: a run that ended without its report waits for the time that autopilot starts "
    "its command again, and the check after a sweep finds nothing running for its issue until "
    "that time passes"
)
NOT_FILED_UNREPORTED_PULL = (
    "not filed yet: a go or fix round pushed its change and then lost its report, so the sweep "
    "that follows finds the pull request open, or its round on its way, and starts no review or "
    "round for it"
)
NOT_FILED_STARTED_RUN = (
    "not filed yet: a run that has ended still holds its agent run as started, so a reply says to "
    "wait for that run to end, and no run is left to end, so the command is refused again"
)
NOT_FILED_GO_PLAN = (
    "not filed yet: a refused `/nexkit go` with nothing pending says to comment `/nexkit plan`, "
    "which the engine refuses as unfit in that state, so the reply's step starts nothing"
)
NOT_FILED_SWEEP_WAIT = (
    "not filed yet: a refused command says an autopilot sweep lets its unstarted run go, but the "
    "sweep leaves that run pending, the wait names another step, and the command is refused again"
)
NOT_FILED_REPLY_PLAN = (
    "not filed yet: a refused `/nexkit go` says to comment `/nexkit plan`, which the engine "
    "refuses in that state, and the reply to that refusal says to report a NexKit issue, so the "
    "step starts nothing"
)
NOT_FILED_WAIT_PLAN = (
    "not filed yet: a wait for a person names `/nexkit plan` on an issue whose pull request is "
    "open, which the engine refuses and answers with `/nexkit fix`, so the step starts nothing"
)
NOT_FILED_RATE_REPORT = (
    "not filed yet: after a run's report that GitHub's rate limit stopped, with no reset, the "
    "issue stays active with its pull request open and nothing running, and a sweep starts nothing"
)
NOT_FILED_RATE_PARENT = (
    "not filed yet: after a run's report that GitHub's rate limit stopped, with no reset, a parent "
    "issue waits for its sub-issues, and none of them waits for a person or runs"
)
# The walks of seed 1657 below 200 that break a rule in today's host, grouped by their cause.
# `--walk W --seed 1657 --show` plays one of them again.
LOST_STARTS = (4, 8, 17, 20, 22, 26, 31, 40, 43, 52, 54, 81, 95, 98, 104, 121, 126, 138, 144)
LOST_STARTS += (148, 151, 163, 172, 173, 182, 187, 199)
UNREPORTED_WAITS = (41, 64, 140, 149)
UNREPORTED_PULLS = (53, 146, 166, 167, 174)
LOST_ROUNDS = (1, 34, 50, 59, 92, 100, 124, 125, 130, 181)
CANCELLED_ROUNDS = (5, 58, 106, 109)
UNREPORTED_ROUNDS = (69, 94, 193)
STARTED_RUNS = (29, 74, 108, 111, 142, 196)
GO_PLANS = (60,)
SWEEP_WAITS = (6, 42)
REPLY_PLANS = (10, 16, 19, 87, 110, 177, 180)
WAIT_PLANS = (195,)
RATE_REPORTS = (67,)
RATE_PARENTS = (192,)
KNOWN = {
    **{("stuck", 1657, w): NOT_FILED_LOST_START for w in LOST_STARTS},
    **{("stuck", 1657, w): NOT_FILED_UNREPORTED_WAIT for w in UNREPORTED_WAITS},
    **{("stuck", 1657, w): NOT_FILED_UNREPORTED_PULL for w in UNREPORTED_PULLS},
    **{("budget", 1657, w): NOT_FILED_LOST_ROUND for w in LOST_ROUNDS},
    **{("budget", 1657, w): NOT_FILED_CANCELLED_ROUND for w in CANCELLED_ROUNDS},
    **{("budget", 1657, w): NOT_FILED_UNREPORTED_ROUND for w in UNREPORTED_ROUNDS},
    **{("step", 1657, w): NOT_FILED_STARTED_RUN for w in STARTED_RUNS},
    **{("step", 1657, w): NOT_FILED_GO_PLAN for w in GO_PLANS},
    **{("step", 1657, w): NOT_FILED_SWEEP_WAIT for w in SWEEP_WAITS},
    **{("step", 1657, w): NOT_FILED_REPLY_PLAN for w in REPLY_PLANS},
    **{("step", 1657, w): NOT_FILED_WAIT_PLAN for w in WAIT_PLANS},
    **{("stuck", 1657, w): NOT_FILED_RATE_REPORT for w in RATE_REPORTS},
    **{("stuck", 1657, w): NOT_FILED_RATE_PARENT for w in RATE_PARENTS},
}

# The events of a walk, which the sample of the unit tests must play at least once each.
COMMANDS = ("plan", "go", "fix", "review", "split", "trust")
EVENTS = (
    *(f"command-{name}" for name in COMMANDS),
    "push",
    "base-move",
    "merge",
    "close",
    "hold-add",
    "hold-remove",
    "blocker-add",
    "blocker-remove",
    "sweep",
    "schedule",
    "schedule-lost",
    "dispatch-lost",
    "rate-limit",
)
RESULTS = (
    "done",
    "blocked",
    "error",
    "questions",
    "failing-checks",
    "findings",
    "lost",
    "replaced",
    "cancelled-after-start",
    "unreported",
    "rate-limited-report",
    "paused-reset",
    "paused-no-reset",
)
KINDS = (*EVENTS, *RESULTS, "follow")
# The dispatches that `dispatch-lost` may make GitHub drop, and the commands that run an agent.
LOSABLE = ("resume", "step", "autopilot")
AGENT_COMMANDS = ("plan", "go", "fix", "review")
# The results that only a run which the pipeline dispatched may have, each up to its draw's bound.
# A person's own command is never lost, replaced, cancelled or unreported.
DISPATCHED = (
    ("lost", 0.04),
    ("replaced", 0.07),
    ("cancelled-after-start", 0.10),
    ("unreported", 0.14),
    ("rate-limited-report", 0.17),
)
# The minutes until a usage limit's reset, when a run's pause names one: some are further away than
# `usage_limit.wait_minutes`, which is 330 by default.
RESETS = (20, 50, 200, 400, 600)
# How likely a person's step is followed: a wait that a mention names, and a reply to a command that
# started nothing. Each draw comes from the walk's own generator, which the walk's events never use.
# A followed step still changes the state that later events see, so following one changes the
# events that the walk plays after it.
FOLLOW = 0.3
# The actions of `reasons.ACTIONS` that need a pull request, and the commands that act on one. A
# step that needs a pull request is followed only when the item has an open one.
NEEDS_PULL = ("merge", "close-pull", "approve", "push", "merge-base", "fix", "review")
# The steps that the walk does not follow. A person closes a pull request without any event that
# NexKit gets (its workflow takes no `pull_request` event), so the mention of what that leaves
# waits for the next hourly schedule, as `Walk.play` plays it, and a check at once would fail.
UNFOLLOWED = ("close-pull",)
# The wait that a reply names for an autopilot sweep to let a run that has not started go, once
# the item's state has not changed for a while. The walk plays it as time passing and a sweep.
SWEEP_WAIT = re.compile(r"an autopilot sweep lets the run go\b")
# A reply that asks a person to do a step by hand first, such as splitting the issue, is not
# followed: the walk cannot do that work, and the command that follows it would fail for that.
BY_HAND = re.compile(r"\bby hand\b")
# The events that GitHub sends NexKit no event for: the workflow takes no push, no blocker and no
# time that passes alone. NexKit sees them at its next sweep, so no mention is due before it.
UNSEEN = ("push", "blocker-add", "blocker-remove", "schedule-lost")

# How likely each kind is against the others: a sweep and a close are rarer than the rest, so that
# a walk keeps its issues for a while, and what needs a pull request is likelier, since a pull
# request lives only for a few events, as does a blocker mark. A scheduled run is as likely as a
# sweep, and a lost one, a lost dispatch or a rate limit half as likely.
WEIGHTS = {
    "sweep": 1.5,
    "close": 0.4,
    "merge": 2,
    "push": 3,
    "base-move": 2,
    "blocker-add": 2,
    "blocker-remove": 3,
    "command-fix": 3,
    "command-review": 3,
    "schedule": 1,
    "schedule-lost": 0.5,
    "dispatch-lost": 0.5,
    "rate-limit": 0.5,
}
# The walks of the script and the sample play this many events at most.
STEPS = 30
# More non-step dispatches than this, from one event, are a loop.
LOOP = 40
HOLD = "on-hold"
QUESTION = {"question": "Which one?", "options": ["This", "That"], "recommended": 1}
PARTS = [{"title": "First part", "body": "A."}, {"title": "Second part", "body": "B."}]


class Loop(Exception):
    """One event started more dispatches than `LOOP`."""


class Step(Exception):
    """A step that a person is asked for starts nothing, or leaves the issue's wait and stored
    state as they were."""


# The time that every walk sees. NexKit and the scenarios read the clock with `datetime.now`, so a
# walk that read the wall clock could break a rule in one run and not in the next, with its seed the
# same. `Pipeline.later` still moves the stored times, as it always did.
CLOCK = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)


class Clock(datetime):
    """`datetime`, whose `now` is the walk's clock."""

    @classmethod
    def now(cls, tz=None):
        return CLOCK.astimezone(tz) if tz else CLOCK.replace(tzinfo=None)


@contextlib.contextmanager
def frozen_clock():
    """While it runs, every module of `nexkit` and `tests`, and this one as a script, reads
    `Clock` for `datetime`."""
    names = [
        name
        for name, module in list(sys.modules.items())
        if (name.split(".")[0] in ("nexkit", "tests") or name == __name__)
        and getattr(module, "datetime", None) is datetime
    ]
    with contextlib.ExitStack() as stack:
        for name in names:
            stack.enter_context(mock.patch.object(sys.modules[name], "datetime", Clock))
        yield


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def rule_of(exc):
    """The rule that a failed assertion of `Pipeline` names, or `crash`."""
    if isinstance(exc, Loop):
        return "loop"
    if isinstance(exc, Step):
        return "step"
    if isinstance(exc, AssertionError):
        message = str(exc)
        for prefix, rule in PREFIXES.items():
            if prefix in message:
                return rule
        if "a loop" in message:
            return "loop"
    return "crash"


class Walk:
    """One walk: its pipeline, its random draws and the trail of its events."""

    def __init__(self, test, w, seed, show=False):
        self.w, self.seed, self.show = w, seed, show
        self.rng = random.Random(seed * 100003 + w)
        # Its own generator for following a step, so that the draw of whether to follow uses none of
        # `rng`. The walk's later events still change with a followed step (see `FOLLOW`).
        self.follow_rng = random.Random(seed * 100003 + w + 7919)
        self.follows = {"waits": FOLLOW, "replies": FOLLOW}
        self.counts = collections.Counter()
        self.trail = []
        # What `dispatch-lost` armed for the next event's drain: a dispatch's command, or None.
        self.lose = None
        # A `schedule` event that ran, which the quiet check follows.
        self.scheduled = False
        # The fixed kinds and results of a story (`play`), or None for the walk's own draws.
        self.forced_kinds, self.forced_results = None, []
        for name in ("MAX_DISPATCHES", "MAX_STEPS"):
            test.enterContext(mock.patch.object(scenarios, name, 10**9))
        cfg = make_config(
            autopilot={
                "enabled": True,
                "answer": "recommended",
                "labels": {HOLD: {"hold": True}},
            },
            merge={"auto": True},
            conflicts={"auto_resolve": True, "max_rounds": self.rng.choice([1, 2])},
            fix={"max_auto_rounds": self.rng.choice([0, 1, 2])},
            notify=["olivia"],
        )
        self.pipe = scenarios.Pipeline(test, cfg, self.result)
        self.gh = self.pipe.gh
        self.issues = []
        # The pairs (parent, part) that a writer's split names: no blocker joins such a pair.
        self.named = set()
        for number in range(5, 5 + self.rng.choice([2, 3])):
            self.pipe.issue(number)
            self.issues.append(number)

    # -- what each run's agent, checks and review return -------------------------------

    def result(self, pipe, inputs):
        """The scripted outcome of a run: the next forced one of a story, `done` once a story has
        no more, or one drawn from the walk's generator."""
        command = inputs["command"]
        taken = self.take_forced(str(inputs.get("number") or ""))
        if taken is not None:
            kind = taken
        elif self.forced_kinds is not None:
            kind = "done"
        else:
            kind = self.draw_kind(command, inputs)
        self.counts[kind] += 1
        self.note(f"  result of {command} #{inputs['number']}: {kind}")
        return self.outcome(kind, command, inputs)

    def take_forced(self, number):
        """The first forced result that the run of issue `number` takes, removed from the story's
        list, or None. A result `kind:N` is for the run of issue N only; a plain one for any run."""
        for index, entry in enumerate(self.forced_results):
            kind, _, target = entry.partition(":")
            if not target or target == number:
                self.forced_results.pop(index)
                return kind
        return None

    def draw_kind(self, command, inputs):
        """The kind of a run's outcome, by the walk's generator. `DISPATCHED` kinds are drawn only
        for a run that the pipeline dispatched, which has `auto`: a person's own command never
        has one."""
        fault = self.rng.random()
        low = 0.04
        if "auto" in inputs:
            for kind, bound in DISPATCHED:
                if fault < bound:
                    return kind
            low = DISPATCHED[-1][1]
        if command in AGENT_COMMANDS and low <= fault < low + 0.08:
            return "paused-reset" if fault < low + 0.04 else "paused-no-reset"
        draw = self.rng.random()
        if command == "plan":
            if draw < 0.12:
                return "questions"
            if draw < 0.2 and len(self.gh.issues) < 14 and not self.waited_for(inputs):
                return "too-large"
            if draw < 0.25:
                return "blocked"
            if draw < 0.3:
                return "error"
            return "done"
        if draw < 0.08:
            return "blocked"
        if draw < 0.16:
            return "error"
        if draw < 0.3:
            return "failing-checks"
        if draw < 0.42:
            return "findings"
        return "done"

    def outcome(self, kind, command, inputs):
        """What a run's agent, checks and review return for `kind`."""
        if kind == "lost":
            return "lost"
        if kind == "replaced":
            # A newer run in the item's group takes its place before it starts.
            self.newer_run(inputs)
            return "lost"
        if kind == "cancelled-after-start":
            self.newer_run(inputs)
            return "cancelled"
        if kind == "unreported":
            return self.unreported(command)
        if kind == "rate-limited-report":
            reset = self.rng.choice([None, timedelta(minutes=self.rng.randint(10, 60))])
            self.note("  GitHub's rate limit stopped the report" + self.reset_text(reset))
            return {**self.usual("done", command), "unreported": True, "rate_limit": reset}
        if kind.startswith("paused"):
            return self.paused(kind, command)
        return self.usual(kind, command)

    @staticmethod
    def reset_text(reset):
        return f", reset in {int(reset.total_seconds() // 60)} minutes" if reset else ", no reset"

    def unreported(self, command):
        """A run that ends without its report: its runner is lost, or its agent ends and the
        report is lost, or every job ends and the report fails, one time in three after the run
        stored a wait to run again."""
        form = self.rng.choice(["stall", "stall_after_agent", "report"])
        self.note(f"  unreported as {form}")
        if form != "report":
            return form
        if self.rng.random() < 1 / 3:
            # The agent job ended on a transient error and stored a wait to run the stage again,
            # so the round published nothing before its report failed.
            self.note("  with a stored wait")
            return {"unreported": True, "stored_wait": True}
        return {**self.usual("done", command), "unreported": True}

    def newer_run(self, inputs):
        """Make sure a newer run waits in the queue of the run's issue: one already queued, or a
        `step`, the run that sweeps and approvals send into an issue's queue."""
        event = {"inputs": inputs}
        item = work_item(self.gh, "workflow_dispatch", event)
        if item is None or not item.isdigit():
            return
        for dispatch in self.gh.dispatches[self.pipe.handled :]:
            queued = self.gh.runs[dispatch["run_id"]].get("status") != "completed"
            same = work_item(self.gh, "workflow_dispatch", {"inputs": dispatch["inputs"]}) == item
            if dispatch["workflow"] == "nexkit.yml" and queued and same:
                return
        autopilot.request_step(self.gh, "nexkit.yml", "main", int(item))
        self.note(f"  a newer run in #{item}'s queue")

    def usual(self, kind, command):
        """What a run's agent, checks and review return for `kind`, when the run reports."""
        if command == "plan":
            if kind == "questions":
                return scenarios.plan(questions=[QUESTION])
            if kind == "too-large":
                return scenarios.plan(too_large=True, split=PARTS)
            if kind == "blocked":
                return scenarios.blocked()
            if kind == "error":
                return scenarios.error()
            return scenarios.plan()
        if kind == "blocked":
            found = scenarios.blocked()
        elif kind == "error":
            found = scenarios.error()
        elif kind == "failing-checks":
            found = scenarios.done(checks=False)
        elif kind == "findings":
            found = scenarios.done(verdict="request_changes")
        else:
            found = scenarios.done()
        if command == "review" and kind in ("blocked", "error"):
            # A review has no agent of its own to stop: its reviewer stops.
            found = scenarios.done()
            found["review"] = {"status": "error", "error": "Claude stopped.", "tokens": {}}
        return found

    def paused(self, kind, command):
        """A run whose agent stops at the usage limit: with a reset that `resume_at` names, or
        with none. A review pauses after its checks, as `paused_review_pipeline` plays it."""
        limit = "You've hit your session limit"
        minutes = self.rng.choice(RESETS) if kind == "paused-reset" else 60
        paused = {
            "status": "paused",
            "error": f"Claude hit the account's usage limit: {limit}",
            "limit": limit,
            "resume_at": autopilot.iso(datetime.now(UTC) + timedelta(minutes=minutes)),
            "reset_known": kind == "paused-reset",
            "tokens": scenarios.TOKENS,
        }
        if command == "plan" or (command != "review" and self.rng.random() < 0.5):
            return {"agent": paused}
        return {**scenarios.done(), "review": paused}

    # -- the state that decides which events apply -------------------------------------

    def open_issues(self):
        return [
            n
            for n, one in sorted(self.gh.issues.items())
            if "pull_request" not in one and one["state"] == "open"
        ]

    def open_pulls(self):
        """(pull request number, its issue's number) of each open pull request."""
        found = []
        for n, pull in sorted(self.gh.pulls.items()):
            match = re.fullmatch(r"nexkit/issue-(\d+)", pull["head"]["ref"])
            if pull["state"] == "open" and match:
                found.append((n, int(match[1])))
        return found

    def labeled(self, number):
        return HOLD in [one["name"] for one in self.gh.issues[number].get("labels") or []]

    def blocking(self):
        """The issues that another open issue is blocked by."""
        return {m for n in self.open_issues() for m in self.gh.blockers[n]}

    def waited_for(self, inputs):
        """Whether the issue of a run is one that another issue is blocked by. `Pipeline.check`
        follows one hop only: an issue that waits for an issue that waits for a person, such as a
        parent whose part needs one, counts as stuck. So a split does not make a blocking issue a
        parent."""
        return int(inputs["number"]) in self.blocking()

    def holdable(self):
        """The issues that a hold label may go on: an issue that no other issue waits for, as a
        part's parent or a blocked issue does. `Pipeline.check` takes a hold as a person's own
        choice for the held issue only, not for the issues that wait for it."""
        return [
            n
            for n in self.open_issues()
            if n not in self.gh.parents and n not in self.blocking() and not self.labeled(n)
        ]

    def blockable(self):
        """(issue, blocker) pairs that a blocker mark may add: between the walk's first issues
        only, and only from a higher number to a lower, so that no cycle forms and no part is
        blocked by the issue it is split from."""
        open_ = set(self.open_issues())
        return [
            (n, m)
            for n in self.issues
            for m in self.issues
            if m < n
            and {n, m} <= open_
            and m not in self.gh.blockers[n]
            and not self.labeled(m)
            and m not in self.gh.parents.values()
            and (n, m) not in self.named
            and (m, n) not in self.named
        ]

    def applicable(self):
        issues, pulls = self.open_issues(), self.open_pulls()
        found = []
        if issues:
            found += [f"command-{name}" for name in ("plan", "go", "split", "trust")]
            found.append("close")
            if self.holdable():
                found.append("hold-add")
            if any(self.labeled(n) for n in issues):
                found.append("hold-remove")
            if self.blockable():
                found.append("blocker-add")
            if any(self.gh.blockers[n] for n in issues):
                found.append("blocker-remove")
        if pulls:
            found += ["command-fix", "command-review", "push", "base-move", "merge"]
        return [*found, "sweep", "schedule", "schedule-lost", "dispatch-lost", "rate-limit"]

    def draw(self):
        """The kind of the next event, by `WEIGHTS`, or the next fixed kind of a story."""
        if self.forced_kinds is not None:
            return self.forced_kinds.pop(0)
        kinds = self.applicable()
        weights = [WEIGHTS.get(kind, 1) for kind in kinds]
        return self.rng.choices(kinds, weights)[0]

    # -- the events ---------------------------------------------------------------------

    def note(self, text):
        self.trail.append(text)
        if self.show:
            print(text)

    def command(self, name, number=None):
        """A writer's command on `number`, or on a number that the walk draws. When the reply to
        a command that started nothing names a step, the walk sometimes follows it."""
        on_pull = name in ("fix", "review")
        if number is None:
            if on_pull:
                number, _ = self.rng.choice(self.open_pulls())
            else:
                number = self.rng.choice(self.open_issues())
        text = f"/nexkit {name}"
        if name == "split":
            blockers = self.gh.blockers
            blocks = {*blockers[number], *(n for n in self.issues if number in blockers[n])}
            others = [n for n in self.issues if n != number and n not in blocks]
            if others:
                part = self.rng.choice(others)
                self.named.add((number, part))
                text += f" #{part}"
        shown = text
        if name == "fix":
            text += " Fix it."
        comment = self.gh.human_comment(number, text, login="olivia", at=now())
        issue = {"number": number, **({"pull_request": {}} if on_pull else {})}
        event = {"action": "created", "issue": issue, "comment": comment}
        decision, _ = scenarios.routed(self.gh, self.pipe.cfg, event)
        self.note(f"command {shown} on #{number}: {decision['action']}")
        self.carry_out(decision)
        if decision["action"] == "none" and decision.get("reply_to"):
            self.follow_reply(number, on_pull, decision)

    def follow_reply(self, number, on_pull, decision):
        """Sometimes follow the steps that the reply to a refused command names, on the item of
        the command: its issue, and the pull request it names (`number`) or the issue's own."""
        if not self.follows.get("replies") or self.follow_rng.random() >= self.follows["replies"]:
            return
        pulls = self.open_pulls()
        if on_pull:
            item, pull = dict(pulls).get(number, number), number
        else:
            item = number
            pull = next((pull for pull, issue in pulls if issue == number), None)
        self.follow(item, decision["reason"], pull)

    def carry_out(self, decision):
        """What the run of a decision does, as `Pipeline.run` plays it."""
        action = decision["action"]
        if action == "none":
            if decision.get("reply_to"):
                self.gh.comment(decision["reply_to"], decision["reason"])
        elif action == "maintain":
            maintain(self.gh, decision, self.pipe.cfg, workflow="nexkit.yml", ref="main")
        else:
            self.pipe.carry_out(decision)

    def route(self, name, event):
        """The run of an event that is not a comment: its decision, carried out."""
        self.carry_out(route(self.gh, name, event, cfg=self.pipe.cfg))

    def issue_event(self, number, action):
        self.route("issues", {"action": action, "issue": {"number": number}})

    def push_to_base(self):
        event = {"ref": "refs/heads/main", "repository": {"default_branch": "main"}}
        self.route("push", event)

    def sweep(self):
        """An autopilot sweep is requested, as a sweep of the hourly schedule or a person's request
        does. It sees the changes that GitHub sent NexKit no event for once it runs, which
        `Pipeline.drain_one` records. If GitHub never runs it, they stay unseen."""
        autopilot.request(self.gh, "nexkit.yml", "main")

    def event(self, kind):
        """Play one event of `kind`, and count it. `dispatch-lost` names its target after a colon,
        or draws one: it arms the next event's drain, which GitHub then drops the dispatch of. A
        command may name its issue after a colon too, as `command-go:5` does."""
        gh, rng = self.gh, self.rng
        name, _, target = kind.partition(":")
        if name == "dispatch-lost":
            self.lose = target or rng.choice(LOSABLE)
            self.note(f"  the next {self.lose} dispatch is lost")
            self.counts[name] += 1
            return
        if name.startswith("command-"):
            # A story may name the issue of its command, as `command-go:5` does.
            self.command(name.removeprefix("command-"), int(target) if target else None)
            self.counts[name] += 1
            return
        kind = name
        if kind == "sweep":
            self.sweep()
        elif kind == "rate-limit":
            # The App has too few calls for a round until a reset, 10 to 60 minutes away.
            left = rng.choice([autopilot.ROUND_CALLS - 1, 0])
            minutes = rng.randint(10, 60)
            gh.rate = (left, datetime.now(UTC) + timedelta(minutes=minutes))
            self.note(f"GitHub's API has {left} calls left until its reset in {minutes} minutes")
        elif kind == "schedule":
            # An hour passes, and then the scheduled run plays. It requests the sweep that sees
            # every change, which clears `unseen` once it runs.
            self.pipe.later(timedelta(hours=1))
            self.route("schedule", {})
            self.scheduled = True
        elif kind == "schedule-lost":
            # An hour passes and GitHub never runs the scheduled run.
            self.pipe.later(timedelta(hours=1))
        elif kind == "push":
            pull, _ = rng.choice(self.open_pulls())
            self.pipe.head(pull)
            self.note(f"push to #{pull}")
        elif kind == "base-move":
            pull, _ = rng.choice(self.open_pulls())
            gh.branches["main"] = f"{rng.getrandbits(160):040x}"
            gh.pulls[pull]["mergeable"] = False
            self.note(f"base moves, #{pull} conflicts")
            self.push_to_base()
        elif kind == "merge":
            pull, issue = rng.choice(self.open_pulls())
            gh.merge(pull, gh.pulls[pull]["head"]["sha"])
            self.note(f"a person merges #{pull}, which closes #{issue}")
            self.push_to_base()
            if gh.issues[issue]["state"] == "open":
                gh.close_issue(issue)
            self.issue_event(issue, "closed")
        elif kind == "close":
            number = rng.choice(self.open_issues())
            gh.close_issue(number)
            self.note(f"a person closes #{number}")
            self.issue_event(number, "closed")
        elif kind == "hold-add":
            number = int(target) if target else rng.choice(self.holdable())
            gh.add_labels(number, [HOLD])
            gh.label_event(number, HOLD, "labeled", at=now())
            self.note(f"a person labels #{number} {HOLD}")
            self.issue_event(number, "labeled")
        elif kind == "hold-remove":
            number = rng.choice([n for n in self.open_issues() if self.labeled(n)])
            gh.issues[number]["labels"] = [
                one for one in gh.issues[number]["labels"] if one["name"] != HOLD
            ]
            gh.label_event(number, HOLD, "unlabeled", at=now())
            self.note(f"a person removes {HOLD} from #{number}")
            self.issue_event(number, "unlabeled")
        elif kind == "blocker-add":
            number, blocker = rng.choice(self.blockable())
            gh.blockers[number].append(blocker)
            self.note(f"#{number} is blocked by #{blocker}")
        elif kind == "blocker-remove":
            number = rng.choice([n for n in self.open_issues() if gh.blockers[n]])
            blocker = rng.choice(gh.blockers[number])
            gh.blockers[number].remove(blocker)
            self.note(f"#{number} is no longer blocked by #{blocker}")
        self.counts[kind] += 1

    # -- the steps that a person is asked for --------------------------------------------

    def seen(self, number):
        """(the state, the reason and the stored state) of issue `number`: the state and the
        reason of its step in autopilot's preview, or None for both when it has none."""
        steps = autopilot.preview(self.gh, self.pipe.cfg)[1]
        step = next((one for one in steps if one["number"] == number), None)
        stored = item_state.read(self.gh, number)[1]
        if step is None:
            return None, None, stored
        return step["state"], step["reason"], stored

    def follow_wait(self):
        """Sometimes follow the step that a mention names for an issue that waits for a person."""
        if not self.follows.get("waits"):
            return
        waiting = [
            step
            for step in autopilot.preview(self.gh, self.pipe.cfg)[1]
            if step["state"] == "waits"
            and step.get("person")
            and step.get("mentioned")
            and reasons.steps(step["reason"], actions=True)
        ]
        if waiting and self.follow_rng.random() < self.follows["waits"]:
            step = self.follow_rng.choice(waiting)
            self.follow(step["number"], step["reason"], step.get("pull"))

    def follow(self, number, text, pull):
        """Follow the steps that `text` names for issue `number` and its pull request `pull`, as
        `reasons.follow` plays them on the fake GitHub, then run what they start. A reply names
        alternatives, so the walk follows the steps that prepare the item and one other, drawn at
        random. Raises `Step` when a command it plays starts nothing, or when the issue still waits
        for the same reason with its stored state unchanged."""
        named = [step for step in reasons.steps(text, actions=True) if step not in UNFOLLOWED]
        if not named or (pull is None and any(step in NEEDS_PULL for step in named)):
            return
        if BY_HAND.search(text):
            return
        preparing = [step for step in named if step in reasons.PREPARE]
        others = [step for step in named if step not in reasons.PREPARE]
        chosen = preparing + ([self.follow_rng.choice(others)] if others else [])
        before = self.seen(number)
        self.counts["follow"] += 1
        self.note(f"  follow #{number}: {', '.join(chosen)}")
        if SWEEP_WAIT.search(text):
            # The wait ends when a sweep finds the state unchanged for a while: time passes first.
            minutes = self.pipe.cfg["autopilot"]["lost_after_minutes"]
            self.pipe.later(timedelta(minutes=minutes))
            self.sweep()
            self.drain()
        followed = reasons.follow(
            self.gh,
            self.pipe.cfg,
            number,
            text,
            pull,
            actions=True,
            only=chosen,
            where=autopilot.locate(self.gh, self.pipe.cfg),
            push=self.pipe.head,
        )
        if "push" in chosen or "merge-base" in chosen:
            # A followed push reaches NexKit only at its next sweep, as a person's push does.
            self.pipe.unseen = True
        for step, result in followed:
            if step in reasons.STARTS and result["action"] == "none":
                raise Step(
                    f"step: `/nexkit {step}` for #{number} starts nothing: {result['reason'][:200]}"
                )
        for step, result in followed:
            if step == "merge":
                self.push_to_base()
                if self.gh.issues[number]["state"] == "closed":
                    self.issue_event(number, "closed")
            elif step == "close-issue":
                self.issue_event(number, "closed")
            elif isinstance(result, dict) and "action" in result:
                self.carry_out(result)
        self.drain()
        self.pipe.check()
        if (
            self.gh.issues[number]["state"] == "open"
            and before[0] == "waits"
            and self.seen(number) == before
        ):
            raise Step(
                f"step: #{number} waits for the same reason after {chosen}, its state "
                f"unchanged: {before[1]}"
            )

    # -- the walk ---------------------------------------------------------------------------

    def drain(self):
        """Run what is queued, and what that queues. Raises `Loop` for more than `LOOP`
        dispatches that are not steps."""
        pipe = self.pipe
        start = pipe.handled - pipe.step_dispatches
        while pipe.handled < len(self.gh.dispatches):
            if not self.lose_next():
                pipe.drain_one()
            if pipe.handled - pipe.step_dispatches - start > LOOP:
                raise Loop(f"one event started more than {LOOP} dispatches")

    def lose_next(self):
        """Whether GitHub drops the next dispatch, as `lose` arms it: its run ends `cancelled`
        without a comment, and nothing runs. A run that already ended, such as a step that a sweep
        played in its wait, is never dropped."""
        pipe = self.pipe
        dispatch = self.gh.dispatches[pipe.handled]
        command = dispatch["inputs"].get("command")
        if self.lose is None or dispatch["workflow"] != "nexkit.yml" or command != self.lose:
            return False
        if self.gh.runs[dispatch["run_id"]].get("status") == "completed":
            return False
        pipe.handled += 1
        if command == "step":
            pipe.step_dispatches += 1
        self.gh.runs[dispatch["run_id"]] = {"status": "completed", "conclusion": "cancelled"}
        self.lose = None
        self.counts["lost-dispatch"] += 1
        self.note(f"  GitHub never runs {command}")
        return True

    def sweeps(self, since):
        """Whether a sweep started since the dispatch `since`."""
        return any(d["inputs"].get("command") == "autopilot" for d in self.gh.dispatches[since:])

    def scheduled_run(self):
        """The scheduled run, after an hour: as a `schedule` event plays it, but not counted."""
        self.pipe.later(timedelta(hours=1))
        self.route("schedule", {})
        self.drain()
        self.pipe.check()
        self.pipe.check(quiet=True)

    def play(self, steps, kinds=None, results=None, follows=None):
        """Play the walk, or a story: the fixed `kinds` of events, whose runs take the fixed
        `results` in turn, and then `done`. A result `kind:N` is for the next run of issue N only.
        A walk follows the steps it meets at `FOLLOW`. A story follows none, unless `follows` says
        so, as `{"replies": 1}` does. Returns (the rule it broke, its step, its failure), or
        None."""
        self.forced_kinds = None if kinds is None else list(kinds)
        self.forced_results = list(results or [])
        if follows is None:
            follows = {} if kinds is not None else {"waits": FOLLOW, "replies": FOLLOW}
        self.follows = follows
        pipe, step = self.pipe, 0
        try:
            for step in range(1, steps + 1):
                if not self.open_issues():
                    break
                if self.forced_kinds is not None and not self.forced_kinds:
                    break
                kind = self.draw()
                self.note(f"step {step}: {kind}")
                before = len(self.gh.dispatches)
                self.event(kind)
                if kind in UNSEEN:
                    pipe.unseen = True
                self.drain()
                if not kind.startswith("dispatch-lost"):
                    # An armed loss meets the drain of the event after it, and no other.
                    self.lose = None
                pipe.check()
                scheduled, self.scheduled = self.scheduled, False
                if pipe.handled == len(self.gh.dispatches):
                    # After a scheduled run, nothing may be stuck, even with runs paused: the
                    # scheduled run is what resumes them. After a sweep, a paused run is still on
                    # its way, so it does not count as stuck.
                    paused = list(paused_runs(self.gh, datetime.now(UTC), pipe.cfg))
                    if scheduled or (self.sweeps(before) and not paused):
                        pipe.check(quiet=True)
                self.follow_wait()
            step += 1
            self.note("the end: a scheduled run, then time moves on")
            self.lose = None
            self.scheduled_run()
            pipe.play()
        except Exception as exc:  # noqa: BLE001
            first = (str(exc).splitlines() or [""])[0][:300]
            return rule_of(exc), step, f"{type(exc).__name__}: {first}"
        return None


def walk(w, seed, steps, show=False, kinds=None, results=None, follows=None):
    """Walk `w` of `seed`: (the rule it broke, its step, its failure, its trail, its counts), the
    rule None for a walk that broke none. `kinds`, `results` and `follows` play a story, as
    `Walk.play`."""
    test = unittest.TestCase()
    try:
        with frozen_clock(), contextlib.redirect_stdout(io.StringIO() if not show else sys.stdout):
            one = Walk(test, w, seed, show)
            broke = one.play(steps, kinds, results, follows)
    finally:
        test.doCleanups()
    rule, at, text = broke or (None, 0, "")
    return rule, at, text, one.trail, one.counts


def sample(walks, seed=1657, steps=STEPS, show=False):
    """`walks` walks of `seed`, in this process. Returns the broken rules with how often each
    broke, one example of each (the first walk that broke it), the known ones, the number of walks
    and how often each event and result was played."""
    problems, known = collections.Counter(), collections.Counter()
    examples, counts = {}, collections.Counter()
    for w in range(walks):
        rule, at, text, trail, played = walk(w, seed, steps, show)
        counts.update(played)
        if rule is None:
            continue
        found = known if (rule, seed, w) in KNOWN else problems
        found[rule] += 1
        examples.setdefault(rule, {"walk": w, "step": at, "text": text, "trail": trail})
    return {
        "problems": problems,
        "examples": examples,
        "known": known,
        "walks": walks,
        "counts": counts,
    }


def describe(info, seed, steps):
    """One broken rule's example: the options that play its walk again, and its trail."""
    again = f"--walk {info['walk']} --seed {seed} --steps {steps}"
    lines = [f"    e.g. {again}, step {info['step']}: {info['text']}"]
    lines += [f"      {line}" for line in info["trail"][-30:]]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--walks", type=int, default=200)
    parser.add_argument("--seed", type=int, default=1657)
    parser.add_argument("--steps", type=int, default=STEPS)
    parser.add_argument("--walk", type=int, help="play only this walk")
    parser.add_argument("--show", action="store_true", help="print each step of the walk")
    args = parser.parse_args(argv)
    if args.walk is not None:
        rule, at, text, _, _ = walk(args.walk, args.seed, args.steps, args.show)
        where = f"{rule} at step {at}: {text}" if rule else "no rule broke"
        print(f"walk {args.walk}, seed {args.seed}: {where}")
        return 1 if rule and (rule, args.seed, args.walk) not in KNOWN else 0
    found = sample(args.walks, args.seed, args.steps)
    print(f"{args.walks} walks, seed {args.seed}, up to {args.steps} steps")
    print("  played: " + ", ".join(f"{found['counts'][kind]} × {kind}" for kind in KINDS))
    for rule, count in sorted(found["known"].items()):
        print(f"  listed: {count} × {rule}")
    for rule, count in found["problems"].most_common():
        print(f"  {count} × {rule}: {RULES[rule]}")
        print(describe(found["examples"][rule], args.seed, args.steps))
    print(f"{sum(found['problems'].values())} broken rules not listed")
    return 1 if found["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
