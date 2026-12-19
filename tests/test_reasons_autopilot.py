"""Each wait of autopilot names a step that ends it. The test finds the waits from the code
(`reasons.found`): every `person(` call and every `*_DO` step of nexkit/autopilot.py, and the waits
that `nexkit/host.py` builds for autopilot (`HOST_WAITS`). It checks them against its cases both
ways, and follows the step of each case on the fake GitHub: a `/nexkit` command through `route`,
or the change that the wait asks a person to make. A case fails when the step meets the same wait
again.
"""

import itertools
import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from nexkit import autopilot, host, item_state, progress
from nexkit.state import render_run
from nexkit.textutil import MAX_PARTS
from tests import reasons, test_autopilot, test_host, test_scenarios
from tests.support import BOT_LOGIN, FakeGitHub, make_config, plan_running
from tests.test_route import ready_round

PULL = 6

# The functions of `nexkit/host.py` whose waits this test covers besides all of autopilot.py: the
# waits that the host builds for autopilot. The others of host.py stay with the tests of the
# engine's refusals.
HOST_WAITS = {"split_wait", "vouched", "stopped", "_lost_attention"}

# The action that `route` decides for each command that a step names.
STARTS = {
    "plan": "plan",
    "go": "implement",
    "trust": "maintain",
    "split": "maintain",
    "fix": "fix",
    "review": "review",
}

# The wait of each site, as (module, function, key, n): n counts the calls with that key in the
# function, from 1. Each name is a method that sets up one cause, and the options are the ways
# its step can end it. Each option is followed on a new setup of the cause.
CASES = {
    ("autopilot", "_conflict_wait", "do", 1): [
        ("conflict_unresolved", ("fix",)),
    ],
    ("autopilot", "_conflict_wait", "do", 2): [
        ("conflict_rounds_used", ("fix",)),
    ],
    ("autopilot", "_pull_outcome", "*REOPENED", 1): [
        ("reopened", ("push a commit, then review",)),
    ],
    ("autopilot", "_pull_outcome", "<expr>", 1): [
        ("round_failed", ("post its command",)),
    ],
    ("autopilot", "_released", "do", 1): [
        ("released_used_up", ("fix",)),
    ],
    ("autopilot", "_merge_step", "do", 1): [
        ("checks_stuck", ("review",)),
    ],
    ("autopilot", "REPLAN_IN_PULL", "REPLAN_IN_PULL_DO", 1): [
        ("replan_in_pull", ("plan",)),
    ],
    ("host", "stopped", "<expr>", 1): [
        ("stopped_failed", ("plan",)),
    ],
    ("host", "vouched", "do", 1): [
        ("vouched_used_up", ("fix",)),
    ],
    ("autopilot", "waits_for", "do", 1): [
        ("blocked_outside", ("close it", "give it the milestone", "remove the mark")),
    ],
    ("autopilot", "_no_milestone", "<expr>", 1): [
        ("no_milestone", ("give it one", "take the label off")),
    ],
    ("autopilot", "_parent_step", "<expr>", 1): [
        ("parent_without_close", ("open new parts",)),
    ],
    ("autopilot", "_parent_wait", "<expr>", 1): [
        ("kept_part", ("close the part", "merge its pull request")),
    ],
    ("autopilot", "_assess", "TRUST_DO", 1): [
        ("opened_by_a_reader", ("vouch for it",)),
    ],
    ("autopilot", "_assess", "UNFILED_DO", 1): [
        ("parts_missing", ("open the part",)),
    ],
    ("autopilot", "_assess", "do", 1): [
        ("changed_without_pull", ("plan", "go", "delete")),
        ("changed_with_pull", ("delete",)),
    ],
    ("autopilot", "_issue_outcome", "<expr>", 1): [
        ("closed_and_reopened", ("delete the state, then plan",)),
    ],
    ("autopilot", "_issue_outcome", "<expr>", 2): [
        ("pull_request_closed", ("reopen it", "delete the state, then plan")),
    ],
    ("autopilot", "UNTRUSTED_REASON", "TRUST_DO", 1): [
        ("vouch_voided", ("vouch for it",)),
    ],
    ("autopilot", "_not_resumed", "do", 1): [
        ("not_resumed", ("post the command",)),
    ],
    ("autopilot", "_not_resumed", "do", 2): [
        ("paused_too_long", ("post the command",)),
    ],
    ("autopilot", "_retry_overdue", "<expr>", 1): [
        ("retry_overdue", ("post the command",)),
    ],
    ("autopilot", "_handed_on", "do", 1): [
        ("continued_without_next", ("post the command",)),
    ],
    ("autopilot", "_handed_on", "do", 2): [
        ("next_without_command", ("post the command",)),
    ],
    ("autopilot", "_handed_on", "<expr>", 1): [
        ("limited_in_route", ("post the command",)),
    ],
    ("host", "_lost_attention", "do", 1): [
        ("persons_command_lost", ("comment plan",)),
    ],
    ("host", "_lost_attention", "do", 2): [
        ("lost_after_one_more_start", ("fix", "review")),
        ("refused_twice", ("comment plan",)),
        ("refused_twice_on_a_pull_request", ("fix", "review")),
    ],
    ("host", "_lost_attention", "do", 3): [
        ("outage", ("comment plan",)),
        ("go_lost_until_outage", ("comment plan",)),
    ],
    ("autopilot", "step_lost", "<expr>", 1): [
        ("step_lost_twice", ("comment plan",)),
    ],
    ("autopilot", "_unrun", "<expr>", 1): [
        ("unrun_waits_for_an_approval", ("approve it", "review it")),
    ],
    ("autopilot", "_unrun", "do", 1): [
        ("unrun_fix", ("post the command",)),
    ],
    ("autopilot", "REPEATED", "<expr>", 1): [
        ("asked_again", ("comment a new answer",)),
    ],
    ("autopilot", "CLOSE_UNFOUNDED", "<expr>", 1): [
        ("close_recommended", ("another option", "the closing option")),
    ],
    ("autopilot", "QUESTIONS_REASON", "<expr>", 1): [
        ("plan_questions", ("answer with `/nexkit plan`",)),
    ],
    ("autopilot", "failed_reason", "<expr>", 1): [
        ("plan_failed", ("post it again",)),
        ("go_failed", ("post it again",)),
    ],
    ("autopilot", "protected_reason", "<expr>", 1): [
        ("protected_change", ("make it, then plan what is left",)),
    ],
    ("autopilot", "split_refused", "TIMED_OUT_DO", 1): [
        ("timed_out_after_split", ("comment the cause",)),
    ],
    ("autopilot", "split_refused", "TIMED_OUT_DO", 2): [
        ("timed_out_at_depth", ("comment the cause",)),
    ],
    ("host", "split_wait", "autopilot.DEPTH_DO", 1): [
        ("too_deep", ("split it by hand",)),
    ],
    ("host", "split_wait", "autopilot.SPLIT_DO", 1): [
        ("too_many_parts", ("split", "comment a smaller issue")),
    ],
    ("host", "split_wait", "autopilot.SPLIT_DO", 2): [
        ("no_parts", ("split", "comment a smaller issue")),
    ],
    ("host", "split_wait", "autopilot.SPLIT_DO", 3): [
        ("part_titles", ("split", "comment a smaller issue")),
    ],
}


def sites(found):
    """The keys of the `person` waits of `found` (`reasons.found()`) that this test covers, as
    (module, function, key, n), where n counts the calls with the same key within a function,
    from 1, in line order: each wait of autopilot, and those of the host functions `HOST_WAITS`."""
    keys, counts = [], {}
    for module, function, kind, key, _ in sorted(found, key=lambda site: site[4]):
        if kind != "person":
            continue
        if module != "autopilot" and not (module == "host" and function in HOST_WAITS):
            continue
        place = (module, function, key)
        counts[place] = counts.get(place, 0) + 1
        keys.append((*place, counts[place]))
    return keys


def covers(site):
    """Whether this module covers the site of `reasons.found` (as `reasons.keyed` keys it): each
    `person(` call of autopilot.py and of the host functions `HOST_WAITS`, and each `*_DO` step
    of autopilot.py."""
    module, function, kind, *_ = site
    if kind == "do":
        return module == "autopilot"
    return kind == "person" and (
        module == "autopilot" or (module == "host" and function in HOST_WAITS)
    )


def steps_of(found):
    """The text of each `*_DO` step of nexkit/autopilot.py in `found` (`reasons.found()`)."""
    return [
        getattr(autopilot, key)
        for module, _, kind, key, _ in found
        if kind == "do" and module == "autopilot"
    ]


def uncovered(steps, given):
    """The steps, cut at their first `{` as the wait that formats them gives it, that no wait of
    `given` holds."""
    cut = [step.split("{")[0].strip().rstrip(".") for step in steps]
    return [text for text in cut if not any(text in reason for reason in given)]


def unmatched(waits, cases):
    """([the waits with no case], [the cases with no wait])."""
    return (
        sorted(key for key in waits if key not in cases),
        sorted(key for key in cases if key not in waits),
    )


class CoverageTests(unittest.TestCase):
    def test_every_wait_in_scope_has_a_case_and_every_case_a_wait(self):
        waits = sites(reasons.found())
        self.assertTrue(waits, "the finder found no wait in scope")
        no_case, no_wait = unmatched(waits, CASES)
        self.assertEqual(no_case, [], "a wait with no case")
        self.assertEqual(no_wait, [], "a case whose wait the code no longer has")

    def test_the_check_reports_a_wait_with_no_case_and_a_case_with_no_wait(self):
        sources = {
            "host": "class Refused(Exception): pass\n",
            "autopilot": (
                "def person(do, why): return do\n"
                "def waits_for(do):\n"
                "    person(do, 'a')\n"
                "    person(do, 'b')\n"
            ),
        }
        cases = {
            ("autopilot", "waits_for", "do", 1): [],
            ("autopilot", "_no_milestone", "<expr>", 1): [],
        }
        waits = sites(reasons.found(sources))
        self.assertEqual(
            waits, [("autopilot", "waits_for", "do", 1), ("autopilot", "waits_for", "do", 2)]
        )
        self.assertEqual(
            unmatched(waits, cases),
            ([("autopilot", "waits_for", "do", 2)], [("autopilot", "_no_milestone", "<expr>", 1)]),
        )

    def test_the_scope_takes_each_wait_of_autopilot_and_only_the_named_waits_of_host(self):
        sources = {
            "host": (
                "from . import autopilot\n"
                "class Refused(Exception): pass\n"
                "def vouched(): autopilot.person('a', 'b')\n"
                "def other(): autopilot.person('c', 'd')\n"
            ),
            "autopilot": (
                "def person(do, why): return do\n"
                "def _new_wait(do): person(do, 'x')\n"
                "REASON = person('y', 'z')\n"
            ),
        }
        # A new wait of any autopilot function is in scope, and `other` of host is not.
        self.assertEqual(
            sites(reasons.found(sources)),
            [
                ("autopilot", "_new_wait", "do", 1),
                ("autopilot", "REASON", "<expr>", 1),
                ("host", "vouched", "<expr>", 1),
            ],
        )

    def test_the_step_check_reads_the_steps_from_the_code_and_reports_one_no_wait_holds(self):
        found = reasons.found()
        steps = steps_of(found)
        self.assertIn(autopilot.REPLAN_IN_PULL_DO, steps)
        names = {key for module, _, kind, key, _ in found if kind == "do" and module == "autopilot"}
        self.assertEqual(len(steps), len(names))
        self.assertEqual(
            uncovered(["do this {x}, now.", "do that."], ["Why: do that. And why."]),
            ["do this"],
        )
        self.assertEqual(uncovered(["do this {x}"], ["do this 3, then"]), [])

    def test_the_finder_reports_the_four_waits_of_a_plan_that_is_too_large(self):
        found = [site for site in reasons.found() if site[:3] == ("host", "split_wait", "person")]
        self.assertEqual(
            [site[3] for site in sorted(found, key=lambda site: site[4])],
            [
                "autopilot.DEPTH_DO",
                "autopilot.SPLIT_DO",
                "autopilot.SPLIT_DO",
                "autopilot.SPLIT_DO",
            ],
        )


class WaitCases(test_autopilot.AnswerAndSplitCase):
    """One method for each case of `CASES`. It sets up the cause on a new fake GitHub and returns
    (the wait's reason, the step it names, what following the step gave) for an option."""

    # The helpers of `SweepTests` that store a run's state, as the run stores it.
    latest_url = test_autopilot.SweepTests.latest_url
    plan_request = test_autopilot.SweepTests.plan_request
    plan_started = test_autopilot.SweepTests.plan_started
    paused = test_autopilot.SweepTests.paused
    went = test_autopilot.SweepTests.went
    checked = test_autopilot.SweepTests.checked
    reviewing = test_autopilot.SweepTests.reviewing
    fixing = test_autopilot.SweepTests.fixing

    def fresh(self):
        test_autopilot.AutopilotCase.setUp(self)

    def where(self):
        return autopilot.locate(self.gh, self.cfg)

    def follow(self, reply, only=None, act=None, pull=None, number=5):
        return reasons.follow(
            self.gh, self.cfg, number, reply, pull, only=only, act=act, where=self.where()
        )

    # -- the waits of the issue's gate ------------------------------------------------

    def blocked_outside(self, option):
        self.fresh()
        self.issue(5)
        self.gh.add_issue(9, title="Elsewhere", milestone=None)
        self.gh.blockers[5] = [9]
        step = autopilot._assess(self.gh, self.cfg, self.gh.issue(5), {}, where=self.where())
        acts = {
            "close it": lambda gh: gh.close_issue(9, "completed"),
            "give it the milestone": lambda gh: gh.issues[9].update(milestone={"number": 1}),
            "remove the mark": lambda gh: gh.blockers.update({5: []}),
        }
        do = "finish #9, bring it into the scope, or remove the *blocked by* mark"
        return step["reason"], do, self.follow(step["reason"], act=acts[option])

    def no_milestone(self, option):
        self.fresh()
        labels = {"journey": {"wave": 1}, "docs": {"wave": 2}}
        self.cfg = make_config(autopilot={"enabled": True, "scope": None, "labels": labels})
        self.gh.add_milestone(1)
        self.gh.add_issue(5, title="Issue 5", labels=("docs",))
        step = autopilot._assess(self.gh, self.cfg, self.gh.issue(5), {}, where=self.where())
        acts = {
            "give it one": lambda gh: gh.issues[5].update(milestone={"number": 1}),
            "take the label off": lambda gh: gh.issues[5].update(labels=[]),
        }
        do = "give it a milestone, or take the label `docs` off"
        return step["reason"], do, self.follow(step["reason"], act=acts[option])

    def parent_without_close(self, option):
        self.fresh()
        self.issue(5)
        for number, reason in ((6, "completed"), (7, "not_planned")):
            self.issue(number, user=BOT_LOGIN, body="<!-- nexkit:part 5 -->\nDo it.")
            self.gh.parents[number] = 5
            self.gh.close_issue(number, reason)
        # The engine knows the split of the parent's plan, as `ParentTests` stores it.
        self.run_comment(5, "plan", outcome="planned")
        plan = test_autopilot.legacy_plan(self.gh, 5, parts=2)
        test_autopilot.ParentTests.split_by(self, plan, filed=(6, 7))

        def open_new(gh):
            self.issue(8)
            gh.parents[8] = 5

        step = autopilot._assess(self.gh, self.cfg, self.gh.issue(5), {}, where=self.where())
        do = "close it, or open new parts for what is left"
        return step["reason"], do, self.follow(step["reason"], act=open_new)

    def kept_part(self, option):
        self.fresh()
        self.issue(5)
        for number in (6, 7):
            self.issue(number, user=BOT_LOGIN, body="<!-- nexkit:part 5 -->\nDo it.")
            self.gh.parents[number] = 5
        self.run_comment(5, "plan", outcome="planned")
        plan = test_autopilot.legacy_plan(self.gh, 5, parts=2)
        test_autopilot.ParentTests.split_by(self, plan, filed=(6, 7))
        # The new plan of the split dropped part 6, whose pull request is open, and it stays.
        self.gh.add_pull(9, 6)
        kept = {"reason": "splitIncomplete", "text": "A person decides.", "ref": "6"}
        test_host.restate(self.gh, 5, attention=kept)
        step = autopilot._assess(self.gh, self.cfg, self.gh.issue(5), {}, where=self.where())

        def merge_it(gh):
            gh.pulls[9]["merged"] = True
            gh.close_issue(6, "completed")

        acts = {
            "close the part": lambda gh: gh.close_issue(6, "not_planned"),
            "merge its pull request": merge_it,
        }
        do = "close part #6, or let its pull request merge to keep it"
        return step["reason"], do, self.follow(step["reason"], act=acts[option])

    def opened_by_a_reader(self, option):
        self.fresh()
        self.issue(5, user="bob")
        step = autopilot._assess(self.gh, self.cfg, self.gh.issue(5), {}, where=self.where())
        followed = self.follow(step["reason"], only="trust", act=lambda gh: None)
        return step["reason"], autopilot.TRUST_DO, followed

    def parts_missing(self, option):
        self.fresh()
        self.issue(5)
        for number in (6, 7):
            self.issue(number, user=BOT_LOGIN, body="<!-- nexkit:part 5 -->\nDo it.")
            self.gh.parents[number] = 5
        test_autopilot.legacy_plan(self.gh, 5, parts=3)
        step = autopilot._assess(self.gh, self.cfg, self.gh.issue(5), {}, where=self.where())

        def open_part(gh):
            self.issue(8, user=BOT_LOGIN, body="<!-- nexkit:part 5 -->\nDo it.")
            gh.parents[8] = 5

        return step["reason"], autopilot.UNFILED_DO, self.follow(step["reason"], act=open_part)

    # -- a comment of NexKit's that someone changed -------------------------------------

    def changed(self, pull):
        """The item of `test_reasons_refused.ChangedTests`: a state comment that `mallory`
        changed, with an open NexKit pull request when `pull` is given."""
        self.fresh()
        self.cfg = make_config()
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        if pull:
            self.gh.add_pull(pull, 5)
            ready_round(self.gh, self.cfg, pull)
        else:
            self.assertTrue(host.store_created(self.gh, self.cfg, 5))
        item_state.read(self.gh, 5)[0]["editors"] = [BOT_LOGIN, "mallory"]
        pulls = {5: pull} if pull else {}
        return autopilot._assess(self.gh, self.cfg, self.gh.issue(5), pulls)

    def changed_without_pull(self, option):
        step = self.changed(None)
        followed = self.follow(step["reason"], only=option)
        return step["reason"], autopilot.CHANGED_DO, followed

    def changed_with_pull(self, option):
        step = self.changed(PULL)
        followed = self.follow(step["reason"], only=option, pull=PULL)
        return step["reason"], autopilot.CHANGED_PULL_DO.format(pull=PULL), followed

    # -- the waits of an issue with no pull request -------------------------------------

    def pipeline(self, **settings):
        """A pipeline that plans an issue, and implements it with a round that opens a pull
        request, and the pipeline after it played."""

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return test_scenarios.plan()
            return test_scenarios.done()

        return test_scenarios.Pipeline(self, test_scenarios.config(**settings), script)

    def delete_state(self, gh):
        """Delete the state comment of NexKit on issue 5, as the step of the wait says."""
        gh.issue_comments[5] = [
            c for c in gh.issue_comments[5] if not c["body"].startswith("### NexKit state")
        ]

    def reassessed(self, pipe, act):
        """[("act", autopilot's step for issue 5)] after `act`, with the open pull requests that
        autopilot finds."""
        act(pipe.gh)
        pulls = autopilot.nexkit_pulls(pipe.gh)
        return [("act", autopilot._assess(pipe.gh, pipe.cfg, pipe.gh.issue(5), pulls))]

    def closed_and_reopened(self, option):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return test_scenarios.plan()
            # A person closes the issue while the agent works.
            return {
                **test_scenarios.done(),
                "working": lambda pipe: pipe.gh.close_issue(5, "not_planned"),
            }

        pipe = test_scenarios.Pipeline(self, test_scenarios.config(), script)
        pipe.issue(5)
        pipe.play()
        pipe.gh.issues[5]["state"] = "open"
        step = autopilot._assess(pipe.gh, pipe.cfg, pipe.gh.issue(5), {})
        do = "delete the `### NexKit state` comment of the issue, then comment `/nexkit plan`"

        # The deletion comes first, as the step says: the engine holds the round as running.
        self.delete_state(pipe.gh)
        followed = reasons.follow(pipe.gh, pipe.cfg, 5, step["reason"], only="plan")
        return step["reason"], do, followed

    def pull_request_closed(self, option):
        pipe = self.pipeline(merge={"auto": False})
        pipe.issue(5)
        pipe.play()
        pipe.gh.pulls[6]["state"] = "closed"
        step = autopilot._assess(pipe.gh, pipe.cfg, pipe.gh.issue(5), {})
        do = "reopen the pull request, or delete the `### NexKit state` comment of the issue"
        if option == "reopen it":
            reopen = lambda gh: gh.pulls[6].update(state="open")  # noqa: E731
            return step["reason"], do, self.reassessed(pipe, reopen)
        self.delete_state(pipe.gh)
        followed = reasons.follow(pipe.gh, pipe.cfg, 5, step["reason"], only="plan")
        return step["reason"], do, followed

    # -- the wait after a round that an untrusted edit stopped --------------------------

    def vouch_voided(self, option):
        """A writer's issue whose `/nexkit go` stopped as untrusted, as `report` leaves it, with
        the engine's state of that stop."""

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return test_scenarios.plan()
            return {"agent": {"status": "untrusted", "error": "@bob edited it"}}

        pipe = test_scenarios.Pipeline(self, test_scenarios.config(), script)
        pipe.issue(5)
        pipe.play()
        step = autopilot._assess(pipe.gh, pipe.cfg, pipe.gh.issue(5), {})
        self.assertEqual(step["reason"], autopilot.UNTRUSTED_REASON)
        followed = reasons.follow(
            pipe.gh, pipe.cfg, 5, step["reason"], only="trust", act=lambda gh: None
        )
        return step["reason"], autopilot.TRUST_DO, followed

    # -- the waits of runs that did not start, did not report, or were not resumed ----------

    def complete_runs(self):
        """Mark each workflow run of the fake as ended, as it is when a person reads the wait."""
        for number in {*self.gh.runs, *range(1, self.runs + 1)}:
            self.gh.runs[number] = {**self.gh.runs.get(number, {}), "status": "completed"}

    def assessed_at(self, number, now, pulls=None, write=False):
        """Autopilot's step for item `number` at `now`, once its workflow runs have ended."""
        self.complete_runs()
        pulls = pulls or {}
        issue = self.gh.issue(number)
        return autopilot._assess(
            self.gh, self.cfg, issue, pulls, now=now, where=self.where(), write=write
        )

    def posted(self, command, number=5, pull=None):
        """[(command, route's decision)] for a person who posts `command` again on the item
        that the wait is about."""
        return [(command, reasons.play(self.gh, self.cfg, number, command, pull))]

    def not_resumed(self, option):
        self.fresh()
        self.issue(5)
        # No `attention`, since that text replaces the wait's own.
        self.run_comment(5, "plan", status="paused")
        self.paused(5, None)
        step = self.assessed_at(5, datetime(2026, 1, 3, tzinfo=UTC))
        do = "post the command again once the usage limit has reset"
        return step["reason"], do, self.posted("plan")

    def paused_too_long(self, option):
        self.fresh()
        self.issue(5)
        resume = {"command": "plan", "number": 5, "at": "2026-01-01T05:00:00Z"}
        self.run_comment(5, "plan", status="paused", resume=resume)
        self.paused(5, resume["at"])
        step = self.assessed_at(5, datetime(2026, 1, 20, tzinfo=UTC))
        do = "post the command again once the usage limit has reset"
        return step["reason"], do, self.posted("plan")

    def retry_overdue(self, option):
        self.fresh()
        self.issue(5)
        at = "2026-01-01T05:00:00Z"
        resume = {"command": "plan", "number": 5, "at": at, "retry": 1}
        self.run_comment(5, "plan", status="paused", outcome="retry_waiting", resume=resume)
        self.paused(5, at)
        step = self.assessed_at(5, datetime(2026, 1, 1, 12, tzinfo=UTC))
        do = (
            "post `/nexkit plan` again, and check that NexKit's workflow has its `schedule` trigger"
        )
        return step["reason"], do, self.follow(step["reason"], only="plan")

    def use(self, pipe):
        """Take the fake GitHub and the configuration of a scenario pipeline."""
        self.gh, self.cfg = pipe.gh, pipe.cfg
        return pipe

    def swept(self, pipe):
        """The sweep that mentions the wait also stores the engine's answer to the lost run,
        as the item's `step` run does, so the item no longer holds that run as pending."""
        self.complete_runs()
        pipe.sweep()
        pipe.drain()

    def started_once_more(self, command):
        """A pipeline in which the review of pull request 6 never runs, with autopilot's second
        start of it lost too (`command` is "review"), after the go that opened it."""

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return test_scenarios.plan()
            if inputs["command"] == "go":
                found = test_scenarios.done()
                del found["review"]
                return found
            return "lost"

        settings = test_scenarios.config(retry={"wait_minutes": [0]})
        pipe = self.use(test_scenarios.Pipeline(self, settings, script))
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        return pipe

    def without_next(self, pipe, number, status):
        """Take the record of what a run started (`next`) off the latest run comment of item
        `number` that has `status`, as a run from before NexKit kept it left it."""
        comments = test_scenarios.run_comments(pipe.gh.comments(number))
        [(comment, run)] = [(c, r) for c, r in comments if r.get("status") == status]
        run.pop("next")
        pipe.gh.update_comment(comment["id"], test_scenarios.with_run(comment["body"], run))

    def continued_without_next(self, option):
        pauses = itertools.count()

        def script(pipe, inputs):
            if inputs["command"] != "plan":
                return test_scenarios.done()
            if next(pauses) < 1:
                at = autopilot.iso(datetime.now(UTC) + timedelta(minutes=30))
                limit = "You've hit your session limit"
                error = f"Claude hit the account's usage limit: {limit}"
                paused = {"status": "paused", "error": error, "limit": limit, "resume_at": at}
                return {"agent": {**paused, "reset_known": True}}
            return "lost"

        pipe = self.use(test_scenarios.Pipeline(self, test_scenarios.config(), script))
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        while pipe.gh.dispatches[pipe.handled]["inputs"]["command"] != "resume":
            pipe.drain_one()
        waiting = pipe.gh.dispatches[pipe.handled]
        pipe.handled += 1
        pipe.later(timedelta(minutes=31))
        pipe.waited(waiting["inputs"])
        pipe.drain()
        self.without_next(pipe, 5, "continued")
        pipe.later(timedelta(hours=7))
        step = self.assessed_at(5, datetime.now(UTC))
        self.swept(pipe)
        # The step deletes the state comment, which holds the run as not started.
        self.delete_state(pipe.gh)
        return step["reason"], autopilot.UNSTARTED_DO, self.posted("plan")

    def limited_in_route(self, option):
        """A writer's `/nexkit plan` that GitHub's rate limit stopped in `route`: NexKit started it
        once more (`maintain.limited_command`), and that start never ran. It starts no third time,
        and the writer is told to comment the command again."""
        self.fresh()
        self.issue(5)
        resume = {"command": "plan", "number": "5", "auto": "resume:githubLimit", "note": ""}
        run = {"outcome": "paused", "next": resume, "limited": autopilot.LIMITED_IN_ROUTE}
        comment = self.run_comment(5, "plan", status="continued", **run)
        comment["updated_at"] = "2026-01-01T00:00:00Z"
        step = self.assessed_at(5, datetime(2026, 1, 1, 7, tzinfo=UTC))
        self.assertEqual(step["state"], "waits")
        return step["reason"], host.UNREAD_DO, self.posted("plan")

    def next_without_command(self, option):
        pipe = self.started_once_more("review")
        # The next round that the record names is not valid, as a record NexKit did not write.
        comments = test_scenarios.run_comments(pipe.gh.comments(6))
        [(comment, run)] = [(c, r) for c, r in comments if r.get("status") == "continued"]
        run["next"] = {"command": "", "number": "6"}
        pipe.gh.update_comment(comment["id"], test_scenarios.with_run(comment["body"], run))
        pipe.later(timedelta(hours=7))
        step = self.assessed_at(5, datetime.now(UTC), {5: 6})
        self.swept(pipe)
        do = autopilot.UNSTARTED_PULL_DO.format(pull=6)
        # The step pushes a commit to the pull request's branch, then posts the command.
        pipe.head(6)
        return step["reason"], do, self.posted("review", pull=6)

    def persons_command_lost(self, option):
        """A writer's `/nexkit plan` whose run ended without a report."""
        pipe = self.use(test_scenarios.Pipeline(self, test_scenarios.config(), lambda *_: "lost"))
        pipe.issue(5)
        asked = pipe.gh.human_comment(5, "/nexkit plan", login="olivia")
        event = {"action": "created", "issue": {"number": 5}, "comment": asked}
        decision, _ = test_scenarios.routed(pipe.gh, pipe.cfg, event)
        self.assertEqual(decision["action"], "plan")
        run_id = next(pipe.runs)
        os.environ["GITHUB_RUN_ID"] = str(run_id)
        pipe.gh.runs[run_id] = {"status": "completed", "conclusion": "failure"}
        progress.start(pipe.gh, decision)
        pipe.later(timedelta(hours=1))
        step = self.assessed_at(5, datetime.now(UTC))
        do = host.outage_do(None)
        self.assertEqual(step["reason"], autopilot.person(do, autopilot.REPORTLESS))
        self.swept(pipe)
        # The engine moved the item to `failed`: a person follows what the wait names.
        return step["reason"], do, self.follow(step["reason"])

    def lost_after_one_more_start(self, option):
        pipe = self.started_once_more("review")
        pipe.later(timedelta(minutes=31))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        pipe.later(timedelta(minutes=31))
        step = self.assessed_at(5, datetime.now(UTC), {5: 6})
        self.assertIn("after autopilot started it once more", step["reason"])
        self.swept(pipe)
        return step["reason"], host.outage_do(6), self.follow(step["reason"], only=option, pull=6)

    def refused_twice(self, option):
        """A start that `route` refused twice is no outage: the wait names plan, as no pull
        request is open, and no githubstatus.com step."""
        text = "NexKit cannot start this."

        def script(pipe, inputs):
            return test_scenarios.plan() if inputs["command"] == "plan" else {"refused": text}

        pipe = self.use(test_scenarios.Pipeline(self, test_scenarios.config(), script))
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        step = self.assessed_at(5, datetime.now(UTC))
        self.assertIn(text, step["reason"])
        self.assertNotIn("githubstatus", step["reason"])
        return step["reason"], autopilot.REFUSED_START_DO, self.follow(step["reason"])

    def refused_twice_on_a_pull_request(self, option):
        """The same with pull request 6 open: the wait names its steps, never `/nexkit plan`."""
        text = "NexKit cannot start this."

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return test_scenarios.plan()
            if inputs["command"] == "go":
                found = test_scenarios.done()
                del found["review"]
                return found
            return {"refused": text}

        settings = test_scenarios.config(retry={"wait_minutes": [0]})
        pipe = self.use(test_scenarios.Pipeline(self, settings, script))
        pipe.issue(5)
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        pipe.later(timedelta(minutes=31))
        autopilot.request(pipe.gh, "nexkit.yml", "main")
        pipe.drain()
        pipe.later(timedelta(minutes=31))
        step = self.assessed_at(5, datetime.now(UTC), {5: 6})
        self.assertIn(text, step["reason"])
        self.assertNotIn("githubstatus", step["reason"])
        self.assertNotIn("/nexkit plan", step["reason"])
        do = autopilot.REFUSED_START_PULL_DO.format(pull=6)
        return step["reason"], do, self.follow(step["reason"], only=option, pull=6)

    def outage(self, option):
        pipe = self.use(test_scenarios.Pipeline(self, test_scenarios.config(), lambda *_: "lost"))
        pipe.issue(5)
        pipe.play()
        step = self.assessed_at(5, datetime.now(UTC))
        # Actions works again: the runs of the fake are ended, then a person follows the wait.
        return step["reason"], host.outage_do(None), self.follow(step["reason"])

    def go_lost_until_outage(self, option):
        """A `/nexkit go` that autopilot started and GitHub never ran, until the engine stores
        the attention `outage`. The wait does not name `/nexkit go`, which the item's state
        `failed` refuses."""

        def script(pipe, inputs):
            return test_scenarios.plan() if inputs["command"] == "plan" else "lost"

        pipe = self.use(test_scenarios.Pipeline(self, test_scenarios.config(), script))
        pipe.issue(5)
        pipe.play()
        step = self.assessed_at(5, datetime.now(UTC))
        stored = item_state.read(pipe.gh, 5)[1]
        self.assertEqual(stored["state"], "failed")
        self.assertEqual(stored["attention"]["reason"], "outage")
        self.assertNotIn("`/nexkit go`", step["reason"])
        return step["reason"], host.outage_do(None), self.follow(step["reason"])

    def step_lost_twice(self, option):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                # The sweep after the plan loses the step that starts `go`, and its resend.
                pipe.lose["step"] = 2
                return test_scenarios.plan()
            return test_scenarios.done()

        pipe = self.use(test_scenarios.Pipeline(self, test_scenarios.config(), script))
        pipe.issue(5)
        waits, carry_out = [], autopilot.carry_out

        def carrying(gh, cfg, step, *rest):
            waits.append(step)
            return carry_out(gh, cfg, step, *rest)

        with mock.patch.object(autopilot, "carry_out", carrying):
            autopilot.request(pipe.gh, "nexkit.yml", "main")
            pipe.drain()
        [step] = [one for one in waits if one["state"] == "waits"]
        # The item is `failed`, which takes no `/nexkit go`: a person plans it again.
        return step["reason"], host.outage_do(None), self.follow(step["reason"])

    # The helpers of `LostAgentRunTest` that leave a fix run that never started.
    lost = test_scenarios.LostAgentRunTest.lost
    overdue = test_scenarios.LostAgentRunTest.overdue
    fixes = test_scenarios.LostAgentRunTest.fixes
    stored = test_scenarios.DuplicateConflictRoundTest.stored

    def unrun_step(self, pipe):
        """A fix run of pull request 6 that never started, long enough ago. Gives autopilot's
        preview of issue 5, then a sweep stores the answer, as the item's step run does."""
        self.lost(pipe)
        pipe.later(timedelta(minutes=self.overdue(pipe)))
        step = autopilot._assess(
            pipe.gh, pipe.cfg, pipe.gh.issue(5), {5: 6}, now=datetime.now(UTC), where=None
        )
        pipe.sweep()
        pipe.drain()
        return step

    def unrun_fix(self, option):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return test_scenarios.plan()
            return test_scenarios.done(verdict="request_changes")

        pipe = test_scenarios.Pipeline(
            self, test_scenarios.config(fix={"max_auto_rounds": 0}), script
        )
        pipe.issue(5)
        pipe.play()
        step = self.unrun_step(pipe)
        do = "comment `/nexkit fix` on pull request #6"
        followed = reasons.follow(pipe.gh, pipe.cfg, 5, step["reason"], 6, only="fix")
        return step["reason"], do, followed

    def unrun_waits_for_an_approval(self, option):
        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return test_scenarios.plan()
            return test_scenarios.done()

        pipe = test_scenarios.Pipeline(self, test_scenarios.config(merge={"auto": False}), script)
        pipe.issue(5)
        pipe.play()
        # The round's own text asks for the merge, and replaces the wait of the lost run.
        comment, run = list(test_scenarios.run_comments(pipe.gh.comments(6)))[-1]
        run.pop("attention", None)
        pipe.gh.update_comment(comment["id"], test_scenarios.with_run(comment["body"], run))
        step = self.unrun_step(pipe)
        do = "approve pull request #6, or comment `/nexkit review` on it"
        if option == "review it":
            followed = reasons.follow(pipe.gh, pipe.cfg, 5, step["reason"], 6, only="review")
            return step["reason"], do, followed
        pipe.approve()
        pipe.drain()
        again = autopilot._assess(pipe.gh, pipe.cfg, pipe.gh.issue(5), {5: 6})
        return step["reason"], do, [("act", again)]

    # -- the waits after a plan ---------------------------------------------------------

    # The plan run's helpers of `test_host.HostCase`, which store the engine's answer to a plan.
    plan = test_host.HostCase.plan
    plan_stored = test_host.HostCase.plan_stored
    part = test_autopilot.SplitTests.part
    timed_out = test_autopilot.SplitTests.timed_out

    def assess(self, number=5, write=False):
        """Autopilot's step for issue `number`. With `write`, as a sweep does, the engine's answer
        to what it read is stored."""
        issue = self.gh.issue(number)
        return autopilot._assess(self.gh, self.cfg, issue, {}, where=self.where(), write=write)

    def plan_taken(self, number, plan, cfg=None, **run):
        """As `test_host.HostCase.plan_taken`, with the issue's own title, so that the engine sees
        parts that repeat it."""
        fields = {"what": "start", "by": None, "note": "", "plan": None}
        fields["title"] = self.gh.issue(number)["title"]
        requested = host._event("requested", number, None, f"start-{number}-1", **fields)
        result = {**host._result(number, plan, host.plan_data(plan), run), "action": None}
        return test_host.stepped(self.gh, cfg or self.cfg, number, requested, result)

    def stored_wait(self, reason, output=None, cfg=None):
        """Issue 5 after a plan with the record `output`, whose stored state the engine left
        waiting with `reason` (`test_host.person_needed`), and autopilot's step for it. The
        engine keeps what it asked of an earlier plan (`asked`) from the plan."""
        self.fresh()
        self.cfg = cfg or self.cfg
        self.issue(5)
        self.plan_stored(5, output)
        pending = [test_host.person_needed(reason)]
        test_host.restate(self.gh, 5, state="awaitingApproval", pending=pending)
        return self.assess()

    def plan_questions(self, option):
        step = self.stored_wait("question", {"questions": [test_host.ASKED]})
        self.assertEqual(step["reason"], autopilot.QUESTIONS_REASON)
        do = "answer the plan's questions with `/nexkit plan <answers>`"
        return step["reason"], do, self.follow(step["reason"], only="plan")

    def asked_again(self, option):
        step = self.stored_wait("askedAgain", {"questions": [test_host.ASKED]})
        self.assertEqual(step["reason"], autopilot.REPEATED)
        do = "answer the questions in a comment, with what is new in them"

        def answer(gh):
            gh.human_comment(5, "Keep it, but only for a day.")

        followed = self.follow(step["reason"], act=answer)
        self.assertEqual(followed[-1][1]["state"], "start")
        return step["reason"], do, followed

    def close_recommended(self, option):
        plan = {"questions": [{**test_host.ASKED, "recommended": 3}]}
        step = self.stored_wait("closeRecommended", plan)
        self.assertEqual(step["reason"], autopilot.CLOSE_UNFOUNDED)
        do = "answer the questions: an answer that is the option to close the issue closes it"
        answers = {"another option": "Keep it", "the closing option": "Close the issue"}
        followed = self.follow(step["reason"], act=lambda gh: gh.human_comment(5, answers[option]))
        ends = {"another option": "start", "the closing option": "close"}
        self.assertEqual(followed[-1][1]["state"], ends[option])
        return step["reason"], do, followed

    def go_blocked(self, number):
        """A plan, then a `/nexkit go` that stopped as blocked with nothing to answer and no
        attention, as `test_host.AfterGoTest.blocked` leaves it."""
        self.issue(number)
        self.plan_stored(number)
        self.runs += 1
        url = f"https://github.com/acme/app/actions/runs/{self.runs}"
        started = {"url": url, "command": "go", "status": "running"}
        comment = self.gh.comment(number, render_run(started, "Running."))
        ended = {**started, "status": "failure", "outcome": "agent_blocked"}
        self.gh.update_comment(comment["id"], render_run(ended, "Done."))

    def plan_failed(self, option):
        # A plan that asks questions, then a `/nexkit plan` for the answers that failed.
        self.stored_wait("question", {"questions": [test_host.ASKED]})
        plan_running(self.gh, self.cfg, 5)
        self.run_comment(5, "plan", status="failure", outcome="agent_error")
        # The engine leaves a plan that failed `failed`, with no run pending.
        test_host.restate(self.gh, 5, state="failed", pending=[])
        step = self.assess()
        self.assertEqual(step["reason"], autopilot.failed_reason("plan"))
        do = "read the run's comment and log for why `/nexkit plan` failed, then post it again"
        return step["reason"], do, self.follow(step["reason"], only="plan")

    def go_failed(self, option):
        self.fresh()
        self.go_blocked(5)
        # The sweep stores the engine's answer to the stop, which a command then needs.
        self.assess(write=True)
        step = self.assess()
        self.assertEqual(step["reason"], autopilot.failed_reason("go"))
        do = "read the run's comment and log for why `/nexkit go` failed, then comment"
        return step["reason"], do, self.follow(step["reason"], only="plan")

    def protected_change(self, option):
        plan = {"questions": [test_host.ASKED], "protected_paths": ["a.yml"]}
        step = self.stored_wait("handMadeChange", plan)
        self.assertEqual(step["reason"], autopilot.protected_reason(["a.yml"]))
        do = "make the change in the protected paths (`a.yml`) by hand, as the plan says, then"
        return step["reason"], do, self.follow(step["reason"], only="plan")

    # -- the waits after a plan that is too large ---------------------------------------

    def too_deep(self, option):
        step = self.stored_wait(
            "splitDepth", {"too_large": True}, test_autopilot.pilot(max_depth=1)
        )
        depth = autopilot.DEPTH_REASON.format(depth=1)
        self.assertEqual(step["reason"], autopilot.person(autopilot.DEPTH_DO, depth))

        def split_by_hand(gh):
            self.file_parts(gh, 6, 7)

        followed = self.follow(step["reason"], act=split_by_hand)
        return step["reason"], autopilot.DEPTH_DO, followed

    def file_parts(self, gh, *numbers):
        """Sub-issues of issue 5 that a writer filed by hand, with no marker of NexKit's."""
        for number in numbers:
            self.issue(number)
            gh.parents[number] = 5

    def split_wait(self, reason, why, plan, option):
        """The wait of `reason` after a plan, and what the two ways out of `SPLIT_DO` give: the
        parts filed by hand, then `/nexkit split`, or a comment that makes the issue smaller."""
        step = self.stored_wait(reason, {"too_large": True, **plan})
        self.assertEqual(step["reason"], autopilot.person(autopilot.SPLIT_DO, why))
        if option == "split":
            self.file_parts(self.gh, 6, 7)
            followed = self.follow(step["reason"], only="split", act=lambda gh: None)
        else:

            def smaller(gh):
                gh.issues[5]["body"] = "Only the parser."
                gh.human_comment(5, "Made it smaller: only the parser.")

            followed = self.follow(step["reason"], only="comment", act=smaller)
        return step["reason"], autopilot.SPLIT_DO, followed

    def too_many_parts(self, option):
        many = [
            {"title": f"Part {n}", "body": f"Do {n}.", "depends_on": []}
            for n in range(1, MAX_PARTS + 2)
        ]
        most = self.cfg["autopilot"]["max_parts"]
        why = f"its plan has {len(many)} parts again, and autopilot files at most {most}"
        return self.split_wait("tooManyParts", why, {"split": many}, option)

    def no_parts(self, option):
        why = "its plan is too large for one session and suggests no parts again"
        return self.split_wait("noParts", why, {}, option)

    def part_titles(self, option):
        same = [{"title": "Issue 5.", "body": "Do it.", "depends_on": []}]
        why = "the parts of its plan are titled like the issue again"
        return self.split_wait("partTitles", why, {"split": same}, option)

    # -- the waits after a round that ran out of time -----------------------------------

    def part_timed_out(self, number):
        """The `/nexkit go` of issue `number` ran out of time, and its answer is stored as the
        report stores it."""
        self.timed_out(number, store=False)
        decision = {"action": "implement", "issue": number}
        agent = {"timed_out": True}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(self.runs)}):
            self.assertFalse(
                autopilot.carries_on(self.gh, self.cfg, decision, "agent_error", agent)
            )

    def timed_out_after_split(self, option):
        """Issue 5 asked for a split after its own time-out, and its part 6 ran out of time."""
        self.fresh()
        self.cfg = test_autopilot.pilot(answer="recommended")
        self.issue(5)
        self.posted_plan(5)
        self.timed_out(5)
        self.sweep()
        self.posted_plan(5, too_large=True, split=test_autopilot.SplitTests.PARTS)
        self.sweep()
        self.sweep()
        self.posted_plan(6)
        self.part_timed_out(6)
        self.sweep()
        step = self.assess(6)
        why = "a part of a split ran out of time again, after #5 asked for a split"
        self.assertEqual(step["reason"], autopilot.person(autopilot.TIMED_OUT_DO, why))
        followed = self.follow(step["reason"], only="plan", number=6)
        return step["reason"], autopilot.TIMED_OUT_DO, followed

    def timed_out_at_depth(self, option):
        self.fresh()
        self.cfg = test_autopilot.pilot(answer="recommended", max_depth=1)
        self.issue(5)
        self.part(6, 5)
        self.posted_plan(6)
        self.part_timed_out(6)
        step = self.assess(6)
        depth = autopilot.DEPTH_REASON.format(depth=1)
        self.assertEqual(step["reason"], autopilot.person(autopilot.TIMED_OUT_DO, depth))
        return (
            step["reason"],
            autopilot.TIMED_OUT_DO,
            self.follow(step["reason"], only="plan", number=6),
        )

    # -- the waits on an open pull request ---------------------------------------------

    def approved_pull(self, **settings):
        """A pipeline in which issue 5 was planned and implemented, and its pull request 6 was
        reviewed and approved, with the merge left to a person: its round left no attention."""

        def script(pipe, inputs):
            return test_scenarios.plan() if inputs["command"] == "plan" else test_scenarios.done()

        settings = {"merge": {"auto": False}, **settings}
        pipe = self.use(test_scenarios.Pipeline(self, self.pilot_config(**settings), script))
        pipe.issue(5)
        pipe.play()
        self.gh, self.cfg = pipe.gh, pipe.cfg
        return pipe

    @staticmethod
    def pilot_config(**settings):
        """As `test_scenarios.config`, with the settings of `conflicts` and `fix` given."""
        merge = {"auto": True, **settings.pop("merge", {})}
        conflicts = {"auto_resolve": True, **settings.pop("conflicts", {})}
        return make_config(
            autopilot={"enabled": True, "answer": "recommended"},
            merge=merge,
            conflicts=conflicts,
            notify=["olivia"],
            **settings,
        )

    def drop_attention(self, pipe):
        comment, run = list(test_scenarios.run_comments(pipe.gh.comments(6)))[-1]
        run.pop("attention", None)
        pipe.gh.update_comment(comment["id"], test_scenarios.with_run(comment["body"], run))

    def conflict_wait(self, pipe, rounds=0):
        """Autopilot's step for issue 5 once its pull request conflicts with its base branch
        after `rounds` automatic conflict rounds. The round's own wait for the merge is dropped, as
        `unrun_waits_for_an_approval` drops it, so that the conflict is what the item waits for."""
        self.drop_attention(pipe)
        for number in range(rounds):
            row = {"round": number + 9, "trigger": "fix (auto, conflicts)", "url": f"c{number}"}
            pipe.gh.comment(6, render_run({**row, "status": "success", "conflicts": True}))
        # The count is the stored one: the engine's, which the round comments do not decide.
        stored = item_state.read(pipe.gh, 5)[1]["rounds"]
        test_host.restate(pipe.gh, 5, rounds={**stored, "conflicts": rounds})
        pipe.gh.pulls[6]["mergeable"] = False
        return autopilot._assess(pipe.gh, pipe.cfg, pipe.gh.issue(5), {5: 6}, where=self.where())

    def conflict_unresolved(self, option):
        pipe = self.approved_pull(conflicts={"auto_resolve": False})
        step = self.conflict_wait(pipe)
        do = "comment `/nexkit fix` on pull request #6, with any rule the conflict needs"
        self.assertEqual(step["state"], "waits", step)
        return step["reason"], do, self.follow(step["reason"], only="fix", pull=6)

    def conflict_rounds_used(self, option):
        pipe = self.approved_pull(conflicts={"max_rounds": 1})
        step = self.conflict_wait(pipe, rounds=1)
        do = "comment `/nexkit fix` on pull request #6, with any rule the conflict needs"
        self.assertEqual(step["state"], "waits", step)
        return step["reason"], do, self.follow(step["reason"], only="fix", pull=6)

    def reopened(self, option):
        """A pull request closed when its round was to merge it, then reopened."""

        def close(pipe, pull):
            # A person closes the pull request while its round checks and reviews it.
            pipe.gh.pulls[pull]["state"] = "closed"

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return test_scenarios.plan()
            return {**test_scenarios.done(), "meanwhile": close}

        pipe = self.use(
            test_scenarios.Pipeline(self, self.pilot_config(merge={"auto": True}), script)
        )
        pipe.issue(5)
        pipe.play()
        pipe.gh.pulls[6]["state"] = "open"
        pipe.play()
        step = autopilot._assess(pipe.gh, pipe.cfg, pipe.gh.issue(5), {5: 6}, where=self.where())
        do = autopilot.REOPENED[0]
        # The step pushes a commit to the pull request's branch, then posts the command: the
        # engine still waits to accept the change, and it starts a review only for a new commit.
        pipe.head(6)
        followed = reasons.follow(pipe.gh, pipe.cfg, 5, step["reason"], 6, only="review")
        return step["reason"], do, followed

    def round_failed(self, option):
        """A fix round whose review did not complete, with no wait of its own recorded, so that
        the wait names the round's command, `/nexkit fix`."""

        def script(pipe, inputs):
            if inputs["command"] == "plan":
                return test_scenarios.plan()
            if inputs["command"] == "go":
                return test_scenarios.done(checks=False)
            tokens = test_scenarios.TOKENS
            review = {"status": "error", "error": "Claude stopped.", "tokens": tokens}
            return {**test_scenarios.done(), "review": review}

        pipe = self.use(test_scenarios.Pipeline(self, self.pilot_config(), script))
        pipe.issue(5)
        pipe.play()
        self.assertEqual(pipe.played[-1], ("fix", 6, "review_failed"))
        self.drop_attention(pipe)
        step = autopilot._assess(pipe.gh, pipe.cfg, pipe.gh.issue(5), {5: 6}, where=self.where())
        do = "read the last round's comment on #6 for why, then post its command again"
        return step["reason"], do, self.posted("fix", pull=6)

    # The helpers of `WaitEndTest` that leave a round that waits for a hold label or for the base
    # branch's failure, as the engine leaves it.
    waiting = test_host.WaitEndTest.waiting
    store_waiting = test_host.WaitEndTest.store_waiting
    held = test_host.WaitEndTest.held
    lowered = test_host.WaitEndTest.lowered
    HOLD = test_host.WaitEndTest.HOLD
    step = test_host.HostCase.step

    def released_used_up(self, option):
        """A fix round that a hold label held back, once the label is gone, with
        `fix.max_auto_rounds` lowered to the rounds used."""
        self.fresh()
        self.stores_steps = False
        self.cfg = self.lowered(self.held(2, outcome="held", held_back="fix"))
        step = self.step(5)
        do = "comment `/nexkit fix` on pull request #6 for what still fails"
        self.assertEqual(step["state"], "waits", step)
        return step["reason"], do, self.follow(step["reason"], only="fix", pull=6)

    def checks_stuck(self, option):
        """An approved round whose merge waits for a required check that neither passes nor
        fails, seen seven hours later. The setup is that of `MergeRefusalTests`, run on an
        instance of its own."""
        from tests import test_conflicts

        setup = test_conflicts.MergeRefusalTests("waiting_merge")
        setup.setUp()
        self.addCleanup(setup.doCleanups)
        self.addCleanup(setup.tearDown)
        setup.waiting_merge()
        self.gh, self.cfg = setup.gh, setup.cfg
        later = datetime.now(UTC) + timedelta(hours=7)
        step = autopilot._assess(self.gh, self.cfg, self.gh.issue(5), {5: 6}, now=later)
        do = (
            "find out from their runs why the checks neither passed nor failed, remove the cause, "
            "push a new commit to the branch of #6, even an empty one, and comment "
            "`/nexkit review` on it"
        )
        self.assertEqual(step["state"], "waits", step)
        # The step pushes a commit to the pull request's branch, then posts the command: the
        # engine starts a review only for a commit that it has not checked.
        self.gh.pulls[6]["head"]["sha"] = "d" * 40
        followed = reasons.follow(self.gh, self.cfg, 5, step["reason"], 6, only="review", now=later)
        return step["reason"], do, followed

    # The helpers of `StoppedTest` that leave a fix round of a pull request that stopped as
    # blocked, with its state stored while the round ran.
    planned_run = test_host.StoppedTest.planned_run
    fix_on_its_way = test_host.StoppedTest.fix_on_its_way
    fix_stopped = test_host.StoppedTest.fix_stopped

    def stopped_fix(self, asked, **fields):
        """Issue 5's pull request 6, whose fix round stopped as blocked with the questions `asked`
        and the round's fields `fields`, and autopilot's step for the issue, which answers the
        questions that it recommends."""
        self.fresh()
        self.stores_steps = False
        self.cfg = test_autopilot.pilot(answer="recommended")
        self.fix_stopped(5, 6, asked, self.cfg, **fields)
        # The sweep stores the engine's answer to the stop, which a command then needs.
        autopilot._assess(self.gh, self.cfg, self.gh.issue(5), {5: 6}, write=True)
        return autopilot._assess(self.gh, self.cfg, self.gh.issue(5), {5: 6})

    def replan_in_pull(self, option):
        replans = {**test_host.ASKED, "closes": 0, "recommended": 2, "replans": [2]}
        step = self.stopped_fix([replans])
        self.assertEqual(step["reason"], autopilot.REPLAN_IN_PULL)
        do = autopilot.REPLAN_IN_PULL_DO
        return step["reason"], do, self.follow(step["reason"], only=option, pull=6)

    def stopped_failed(self, option):
        """A fix round that stopped as blocked with a question that autopilot does not answer, and
        no wait of its own recorded: the engine waits for answers, which `/nexkit fix` is refused
        in, so the wait names `/nexkit plan`."""
        step = self.stopped_fix([{**test_host.ASKED, "recommended": 0}])
        do = "read the last round's comment on #6 for why, then comment `/nexkit plan <changes>`"
        return step["reason"], do, self.follow(step["reason"], only="plan", pull=6)

    # The helpers of `VouchedTest` that leave a pull request whose fix round an untrusted edit
    # stopped, and a writer's newer vouch.
    AFTER = test_host.VouchedTest.AFTER
    stopped_round = test_host.VouchedTest.stopped_round
    host_vouched = test_host.VouchedTest.vouched

    def vouched_used_up(self, option):
        """A writer vouched again for an issue whose pull request's round an untrusted edit
        stopped, with no automatic fix round left."""
        self.fresh()
        self.stores_steps = False
        self.cfg = test_autopilot.pilot()
        issue, comment, run, _ = self.stopped_round()
        # The item's run took the vouch, and the engine's state now waits for a person.
        self.host_vouched(issue, comment, run, pull=9, write=True)
        used = {"reason": "roundsUsedUp", "text": "No round is left.", "ref": None}
        test_host.restate(self.gh, 5, pending=[], attention=used)
        step = self.host_vouched(issue, comment, run, pull=9, write=True)
        do = "comment `/nexkit fix` on pull request #9 for what still fails"
        self.assertEqual(step["state"], "waits", step)
        return step["reason"], do, self.follow(step["reason"], only="fix", pull=9)

    # -- the check ---------------------------------------------------------------------

    def test_each_step_of_each_wait_ends_it(self):
        given = []
        for key, cases in CASES.items():
            for name, options in cases:
                for option in options:
                    with self.subTest(wait=key, case=name, option=option):
                        given.append(self.follow_option(name, option))
        # Each `*_DO` step of autopilot.py is the text of at least one case's wait.
        self.assertEqual(uncovered(steps_of(reasons.found()), given), [], "no case gives it")

    def follow_option(self, name, option):
        """Follow the step of a case for `option`, and give the case's wait."""
        reason, do, followed = getattr(self, name)(option)
        do = do.strip().rstrip(".")
        self.assertTrue(reason.startswith(do), (reason, do))
        self.assertTrue(followed, "the step names nothing to follow")
        for step, result in followed:
            if "action" in result:
                # A command starts the work it asks for.
                self.assertEqual(result["action"], STARTS[step], (step, result))
            else:
                again = result["state"] == "waits" and result["reason"].startswith(do)
                self.assertFalse(again, (step, result))
        return reason


if __name__ == "__main__":
    unittest.main()
