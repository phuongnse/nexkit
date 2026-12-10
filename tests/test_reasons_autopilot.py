"""Each wait of autopilot on whether to take an issue names a step that ends it. The test finds
the waits from the code (`reasons.found`), checks them against its cases both ways, and follows
the step of each case on the fake GitHub: a `/nexkit` command through `route`, or the change
that the wait asks a person to make. A case fails when the step meets the same wait again.
"""

import unittest

from nexkit import autopilot, host, item_state
from tests import reasons, test_autopilot, test_scenarios
from tests.support import BOT_LOGIN, FakeGitHub, make_config
from tests.test_route import ready_round

PULL = 6

# The functions whose waits this test covers, and the module-level calls of `person` that it
# covers by their first argument. A later part of this work replaces both with all of autopilot.py.
SCOPE = {
    ("autopilot", "waits_for"),
    ("autopilot", "_no_milestone"),
    ("autopilot", "_parent_step"),
    ("autopilot", "_assess"),
    ("autopilot", "_issue_outcome"),
}
MODULE_KEYS = {("autopilot", "TRUST_DO")}

# The action that `route` decides for each command that a step names.
STARTS = {"plan": "plan", "go": "implement", "trust": "maintain"}

# The wait of each site, as (module, function, key, n): n counts the calls with that key in the
# function, from 1. Each name is a method that sets up one cause, and the options are the ways
# its step can end it. Each option is followed on a new setup of the cause.
CASES = {
    ("autopilot", "waits_for", "do", 1): [
        ("blocked_outside", ("close it", "give it the milestone", "remove the mark")),
    ],
    ("autopilot", "_no_milestone", "<expr>", 1): [
        ("no_milestone", ("give it one", "take the label off")),
    ],
    ("autopilot", "_parent_step", "<expr>", 1): [
        ("parent_without_close", ("open new parts",)),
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
    ("autopilot", "<module>", "TRUST_DO", 1): [
        ("vouch_voided", ("vouch for it",)),
    ],
}


def sites(found):
    """The keys of the `person` waits of `found` (`reasons.found()`) that this test covers, as
    (module, function, key, n), where n counts the calls with the same key within a function,
    from 1, in line order."""
    keys, counts = [], {}
    for module, function, kind, key, _ in sorted(found, key=lambda site: site[4]):
        if kind != "person":
            continue
        module_wait = function == "<module>" and (module, key) in MODULE_KEYS
        if (module, function) not in SCOPE and not module_wait:
            continue
        place = (module, function, key)
        counts[place] = counts.get(place, 0) + 1
        keys.append((*place, counts[place]))
    return keys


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

    def test_the_finder_reports_the_four_waits_of_the_plan_view(self):
        found = [
            site for site in reasons.found() if site[:3] == ("host", "_PlanView.waits", "person")
        ]
        self.assertEqual(
            [site[3] for site in sorted(found, key=lambda site: site[4])],
            [
                "autopilot.DEPTH_DO",
                "autopilot.SPLIT_DO",
                "autopilot.SPLIT_DO",
                "autopilot.SPLIT_DO",
            ],
        )


class WaitCases(test_autopilot.AutopilotCase):
    """One method for each case of `CASES`. It sets up the cause on a new fake GitHub and returns
    (the wait's reason, the step it names, what following the step gave) for an option."""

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

    # -- the check ---------------------------------------------------------------------

    def test_each_step_of_each_wait_ends_it(self):
        for key, cases in CASES.items():
            for name, options in cases:
                for option in options:
                    with self.subTest(wait=key, case=name, option=option):
                        self.follow_option(name, option)

    def follow_option(self, name, option):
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


if __name__ == "__main__":
    unittest.main()
