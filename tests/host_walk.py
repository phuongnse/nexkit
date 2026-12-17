"""Random walks of the GitHub host against its rules.

usage: python3 tests/host_walk.py [--walks N] [--seed S] [--steps M] [--walk W] [--show]

Each walk starts two or three issues in one milestone, with autopilot on, a hold label, automatic
merges, and small limits for automatic fix rounds and conflict rounds. It plays up to `--steps`
events through the scenarios' `Pipeline`, the real `route`, `maintain`, `report` and autopilot on
an in-memory GitHub: a writer's command (`plan`, `go`, `fix`, `review`, `split`, `trust`) on an
issue or its pull request, a person's push to a NexKit branch, a move of the base branch that makes
a pull request conflict, a merge, a closed issue, a hold label added or removed, a blocker marked
or unmarked, and an autopilot sweep. Each run's agent, checks and review give a scripted result:
done, blocked, an error, questions, failing checks or findings.
After each event it plays the runs that the event started and checks `RULES`: the rules that
`Pipeline.check` asserts (an issue in scope is carried on or waits for a person, listed and
mentioned, and the fix budget counts right), a loop of dispatches, and a crash. When a sweep ran
and nothing is left to run, it checks that nothing is stuck. At the end of a walk, time moves on
and it checks that again (`Pipeline.play`).
A walk stops at its first broken rule: the state after it is already wrong.

Walk W of seed S plays the same events whatever else runs, so a broken rule prints
`--walk W --seed S`, and `--show` prints its steps, which can become a scenario in
`tests/test_scenarios.py`. Not played: what GitHub itself does wrong (dispatches it never runs,
cancelled runs, lost reports, rate limits), and following the step that a person is asked for.
It prints how often each rule broke, with one example, and exits 1 when one broke that `KNOWN` does
not list.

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
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nexkit import autopilot  # noqa: E402
from nexkit.maintain import maintain, paused_runs  # noqa: E402
from nexkit.route import route  # noqa: E402
from tests import test_scenarios as scenarios  # noqa: E402
from tests.support import make_config  # noqa: E402

RULES = {
    "stuck": "an issue in scope is carried on by a run that exists, or waits for a person",
    "not-listed": "an issue that waits for a person is listed under Needs a person with its reason",
    "not-mentioned": "an issue that waits for a person is mentioned to `notify`",
    "budget": "automatic fix rounds count only rounds that ran or published, within the limit",
    "loop": "one event starts a bounded number of runs",
    "crash": "the host raises no exception",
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
REVIEW_AFTER_PUSH = (
    "not filed yet: a writer's `/nexkit review` on a failed item whose pull request got a "
    "person's push stores no answer. `host._take` sends the moved head and the request in one "
    "answer, and both change the state, so its revision is two past the stored one and "
    "`item_state.write` refuses it, until `Moved` ends the run"
)
KNOWN = {("crash", 1657, w): REVIEW_AFTER_PUSH for w in (232, 519, 592, 629, 719)}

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
)
RESULTS = ("done", "blocked", "error", "questions", "failing-checks", "findings")
KINDS = (*EVENTS, *RESULTS)

# How likely each kind is against the others: a sweep and a close are rarer than the rest, so that
# a walk keeps its issues for a while, and what needs a pull request is likelier, since a pull
# request lives only for a few events, as does a blocker mark.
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


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def rule_of(exc):
    """The rule that a failed assertion of `Pipeline` names, or `crash`."""
    if isinstance(exc, Loop):
        return "loop"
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
        self.counts = collections.Counter()
        self.trail = []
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
        """The scripted outcome of a run, drawn from the walk's generator."""
        command = inputs["command"]
        draw = self.rng.random()
        if command == "plan":
            if draw < 0.12:
                kind, found = "questions", scenarios.plan(questions=[QUESTION])
            elif draw < 0.2 and len(self.gh.issues) < 14 and not self.waited_for(inputs):
                found = scenarios.plan(too_large=True, split=PARTS)
                kind = "done"
            elif draw < 0.25:
                kind, found = "blocked", scenarios.blocked()
            elif draw < 0.3:
                kind, found = "error", scenarios.error()
            else:
                kind, found = "done", scenarios.plan()
        elif draw < 0.08:
            kind, found = "blocked", scenarios.blocked()
        elif draw < 0.16:
            kind, found = "error", scenarios.error()
        elif draw < 0.3:
            kind, found = "failing-checks", scenarios.done(checks=False)
        elif draw < 0.42:
            kind, found = "findings", scenarios.done(verdict="request_changes")
        else:
            kind, found = "done", scenarios.done()
        if command == "review" and kind in ("blocked", "error"):
            # A review has no agent of its own to stop: its reviewer stops.
            found = scenarios.done()
            found["review"] = {"status": "error", "error": "Claude stopped.", "tokens": {}}
        self.counts[kind] += 1
        self.note(f"  result of {command} #{inputs['number']}: {kind}")
        return found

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
        return [*found, "sweep"]

    def draw(self):
        """The kind of the next event, by `WEIGHTS`."""
        kinds = self.applicable()
        weights = [WEIGHTS.get(kind, 1) for kind in kinds]
        return self.rng.choices(kinds, weights)[0]

    # -- the events ---------------------------------------------------------------------

    def note(self, text):
        self.trail.append(text)
        if self.show:
            print(text)

    def command(self, name):
        on_pull = name in ("fix", "review")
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

    def event(self, kind):
        """Play one event of `kind`, and count it."""
        gh, rng = self.gh, self.rng
        if kind.startswith("command-"):
            self.command(kind.removeprefix("command-"))
            self.counts[kind] += 1
            return
        if kind == "sweep":
            autopilot.request(gh, "nexkit.yml", "main")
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
            number = rng.choice(self.holdable())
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

    # -- the walk ---------------------------------------------------------------------------

    def drain(self):
        """Run what is queued, and what that queues. Raises `Loop` for more than `LOOP`
        dispatches that are not steps."""
        pipe = self.pipe
        start = pipe.handled - pipe.step_dispatches
        while pipe.handled < len(self.gh.dispatches):
            pipe.drain_one()
            if pipe.handled - pipe.step_dispatches - start > LOOP:
                raise Loop(f"one event started more than {LOOP} dispatches")

    def sweeps(self, since):
        """Whether a sweep started since the dispatch `since`."""
        return any(d["inputs"].get("command") == "autopilot" for d in self.gh.dispatches[since:])

    def play(self, steps):
        """Play the walk. Returns (the rule it broke, its step, its failure), or None."""
        pipe, step = self.pipe, 0
        try:
            for step in range(1, steps + 1):
                if not self.open_issues():
                    break
                kind = self.draw()
                self.note(f"step {step}: {kind}")
                before = len(self.gh.dispatches)
                self.event(kind)
                self.drain()
                pipe.check()
                quiet = not list(paused_runs(self.gh, datetime.now(UTC), pipe.cfg))
                if self.sweeps(before) and quiet and pipe.handled == len(self.gh.dispatches):
                    pipe.check(quiet=True)
            step += 1
            self.note("the end: time moves on")
            pipe.play()
        except Exception as exc:  # noqa: BLE001
            first = (str(exc).splitlines() or [""])[0][:300]
            return rule_of(exc), step, f"{type(exc).__name__}: {first}"
        return None


def walk(w, seed, steps, show=False):
    """Walk `w` of `seed`: (the rule it broke, its step, its failure, its trail, its counts), the
    rule None for a walk that broke none."""
    test = unittest.TestCase()
    try:
        with contextlib.redirect_stdout(io.StringIO() if not show else sys.stdout):
            one = Walk(test, w, seed, show)
            broke = one.play(steps)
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
