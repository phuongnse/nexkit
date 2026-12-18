"""An engine refusal at a merge names a step that works while the pull request is open. When
NexKit's engine refuses to decide what follows a merge that NexKit tried, the item stays
`accepting`: `/nexkit fix` starts nothing there, and `/nexkit review` starts only after a commit
that a person pushed. So a `Declined` refusal names merging the pull request, or pushing a commit
and commenting `/nexkit review` (`host.DECLINED_MERGE_DO`), never `/nexkit plan` or `/nexkit go`,
which an open pull request refuses. Where the engine refused the failed update of the branch, the
item still holds the update as pending and a pushed commit is not reviewed, so the step names only
the merge (`host.DECLINED_UPDATE_DO`).

Each case sets up one `host.refused_parts` call of the merge paths of report.py, which
`tests.reasons.calls_of` finds from the code, on the fake GitHub. It makes the one host call that
the path asks the engine through refuse, and follows each step of the mention on a new setup of it
(`tests.reasons.follow`): a merge merges, and a push followed by `/nexkit review` starts the review.
`SITES` maps each `person(` call of those functions (`test_reasons_outcomes.MERGE_PATHS`) to the
cases that reach it. The test fails when a `person(` call or a `refused_parts` call has no case,
and when a case or a site names a call that the code no longer has.
"""

import unittest
from unittest import mock

from nexkit import host
from nexkit.github import GitHubError
from tests import reasons
from tests.test_reasons_outcomes import MERGE_PATHS, OutcomeCase, Stop, config, config_off
from tests.test_report import HEAD, decision

# The number of the pull request, which is open when the engine refuses.
PULL = 6


def covers(site):
    """Whether this module covers the site of `reasons.found` (as `reasons.keyed` keys it): each
    `person(` call of `MERGE_PATHS`, and the steps of `host.AT_STEPS`, which this module follows."""
    module, _, kind, key, *_ = site
    if kind == "person":
        return site[:2] in MERGE_PATHS
    at = {step for steps in host.AT_STEPS.values() for step in steps.values()}
    return module == "host" and kind == "do" and getattr(host, key, None) in at


def refusing(real, kinds, cause):
    """`real`, the host's `accept_answer`, that raises `cause` for a result whose refusal is one
    of `kinds` and answers any other request as it does, so that the engine's earlier answers of
    the same round are stored as a real merge leaves them."""

    def call(gh, cfg, issue, pr, result, *args, **kwargs):
        if result.get("refusal") in kinds:
            raise cause("the engine refuses this")
        return real(gh, cfg, issue, pr, result, *args, **kwargs)

    return call


class EngineMergeCase(OutcomeCase):
    """One method for each case of `CASES`, which sets up a merge whose engine call refuses, runs
    the round's report and returns its `Stop`. `cause` is the class of the refusal."""

    cause = host.Declined

    def refused(self, cfg, patched):
        """Report the merge of the candidate under `cfg`, with the host call that `patched` makes
        refuse. The outcome is `merge_refused`, and its mention is what the case is about."""
        with patched:
            outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "merge_refused", outcome)
        stop = Stop(outcome, decision(), cfg, pull=PULL)
        # What GitHub refused is a cause outside NexKit, which a person clears before they act.
        stop.clear = lambda: setattr(self.gh, "merge_error", None)
        return stop

    def accept_refusing(self, *kinds):
        return mock.patch(
            "nexkit.host.accept_answer",
            side_effect=refusing(host.accept_answer, kinds, self.cause),
        )

    def on_base(self):
        """The change of the pull request is already on its base branch."""
        self.candidate()
        self.gh.on_base.add(HEAD)
        patched = mock.patch("nexkit.host.change_seen", side_effect=self.cause("x"))
        return self.refused(config(merge={"auto": True}), patched)

    def refused_by_github(self):
        """GitHub refused the merge for a reason of its own, in a state that is neither a conflict
        nor behind."""
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Merge blocked")
        return self.refused(config(merge={"auto": True}), self.accept_refusing("needsPerson"))

    def conflict_resolved(self):
        """A conflict, with `conflicts.auto_resolve` on."""
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Merge conflict")
        self.gh.pulls[PULL]["mergeable"] = False
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 1})
        return self.refused(cfg, self.accept_refusing("conflict"))

    def conflict_off(self):
        """A conflict, with `conflicts.auto_resolve` off."""
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Merge conflict")
        self.gh.pulls[PULL]["mergeable_state"] = "dirty"
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": False})
        return self.refused(cfg, self.accept_refusing("conflict"))

    def behind_off(self):
        """A branch that is behind its base, with `conflicts.auto_resolve` off."""
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Head branch is out of date")
        self.gh.pulls[PULL]["mergeable_state"] = "behind"
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": False})
        return self.refused(cfg, self.accept_refusing("behind"))

    def behind_on(self):
        """A branch that is behind its base, with `conflicts.auto_resolve` on."""
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Head branch is out of date")
        self.gh.pulls[PULL]["mergeable_state"] = "behind"
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 1})
        return self.refused(cfg, self.accept_refusing("behind"))

    def update_refused(self):
        """A branch that is behind, which the engine has NexKit update, and GitHub refuses the
        update: the engine then refuses to decide what follows the failed update."""
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Head branch is out of date")
        self.gh.pulls[PULL]["mergeable_state"] = "behind"
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 1})
        patched = mock.patch("nexkit.host.update_failed", side_effect=self.cause("x"))
        with mock.patch.object(self.gh, "update_branch", side_effect=GitHubError(422, "no")):
            return self.refused(cfg, patched)

    def required_failed(self):
        """A required check that failed on the head."""
        self.candidate()
        self.gh.required = {"ci"}
        self.gh.commit_checks[HEAD] = [
            {"id": 77, "name": "ci", "conclusion": "failure", "html_url": "https://job/77"},
        ]
        self.gh.logs[77] = b"##[group]Run make ci\n##[error]Process completed with exit code 1.\n"
        self.gh.merge_error = GitHubError(405, 'Required status check "ci" is failing.')
        patched = mock.patch("nexkit.host.required_failed", side_effect=self.cause("x"))
        return self.refused(config(merge={"auto": True}), patched)

    def waiting_for_checks(self):
        """Required checks that have not passed yet, on an issue that autopilot's sweeps look at.
        It reaches `_engine_refused` as `refused_by_github` does."""
        self.candidate()
        self.gh.required = {"ci"}
        self.gh.contexts[PULL] = [{"name": "ci", "sha": HEAD, "state": "pending"}]
        self.gh.merge_error = GitHubError(405, "Required status check is expected")
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        return self.refused(config(merge={"auto": True}), self.accept_refusing("waitingForChecks"))

    def checks_unswept(self):
        """Required checks that have not passed yet, on an issue that no autopilot sweep looks
        at. It reaches `_engine_refused` as `refused_by_github` does."""
        self.candidate()
        self.gh.required = {"ci"}
        self.gh.contexts[PULL] = [{"name": "ci", "sha": HEAD, "state": "pending"}]
        self.gh.merge_error = GitHubError(405, "Required status check is expected")
        return self.refused(config_off(merge={"auto": True}), self.accept_refusing("needsPerson"))


# The cases, by name: the method that sets each up, and the `refused_parts` call of report.py that
# it reaches, as (function, n) of `reasons.calls_of`.
CASES = {
    "the change is already on the base branch": ("on_base", ("_seen", 0)),
    "GitHub refused the merge": ("refused_by_github", ("_engine_refused", 0)),
    "a conflict, resolved by NexKit": ("conflict_resolved", ("_refused", 0)),
    "a conflict, left to a person": ("conflict_off", ("_refused", 1)),
    "a branch behind, left to a person": ("behind_off", ("_refused", 2)),
    "a required check failed": ("required_failed", ("_required_failed", 0)),
    "a branch behind, updated by NexKit": ("behind_on", ("_update_branch", 0)),
    "the update of a branch behind was refused": ("update_refused", ("_update_branch", 1)),
}
# The cases whose item holds the update of its branch as pending (`host.DECLINED_UPDATE_DO`).
UPDATING = {"the update of a branch behind was refused"}
# Each `person(` call of the merge-path functions of report.py, as `reasons.keyed` keys it, with
# the cases that reach it. `_engine_refused`'s call is reached through the merge that GitHub
# refused for another reason: its other callers pass the same pull request through it.
SITES = {
    ("report", "_seen", "person", "do", 0): ["the change is already on the base branch"],
    ("report", "_engine_refused", "person", "do", 0): ["GitHub refused the merge"],
    ("report", "_refused", "person", "do", 0): ["a conflict, resolved by NexKit"],
    ("report", "_refused", "person", "do", 1): [
        "a conflict, left to a person",
        "a branch behind, left to a person",
    ],
    ("report", "_update_branch", "person", "do", 0): ["a branch behind, updated by NexKit"],
    ("report", "_update_branch", "person", "do", 1): ["the update of a branch behind was refused"],
}
# What `problems` finds for a table that fits the code. A case may have no site: `_required_failed`
# has a `refused_parts` call and no `person(` call.
CLEAN = {
    "person without a case": set(),
    "call without a case": set(),
    "site without a person": set(),
    "case without a call": set(),
    "site that names no case": set(),
}


def problems(cases, sites, sources=None):
    """What is wrong between the code and `cases` and `sites`: a `person(` call of `MERGE_PATHS`,
    or a `refused_parts` call of report.py, with no case, and a site or a case that names a call,
    or a case, that the code no longer has."""
    found = reasons.keyed(reasons.found(sources))
    persons = {site for site in found if covers(site) and site[2] == "person"}
    calls = set(reasons.calls_of("refused_parts", sources=sources))
    reached = {
        ("report", function, "call", "refused_parts", n) for _, (function, n) in cases.values()
    }
    named = {name for names in sites.values() for name in names}
    return {
        "person without a case": persons - set(sites),
        "call without a case": calls - reached,
        "site without a person": set(sites) - persons,
        "case without a call": reached - calls,
        "site that names no case": named - set(cases),
    }


class EngineMergeTests(EngineMergeCase):
    def stopped_by(self, name):
        """The `Stop` of the case `name`, on a new fake GitHub."""
        self.fresh()
        stop = getattr(self, CASES[name][0])()
        self.assertTrue(stop.reply, name)
        return stop

    def test_a_declined_refusal_at_a_merge_names_the_pull_requests_own_steps(self):
        for name in CASES:
            with self.subTest(case=name):
                stop = self.stopped_by(name)
                step = host.DECLINED_UPDATE_DO if name in UPDATING else host.DECLINED_MERGE_DO
                self.assertIn(step.format(pull=PULL), stop.reply)
                steps = ["merge"] if name in UPDATING else ["review", "merge", "push"]
                self.assertEqual(reasons.steps(stop.reply, actions=True), steps, stop.reply)
                before = stop.reply.split(reasons.REFUSAL_WHY)[0]
                for command in ("plan", "go", "fix"):
                    self.assertNotIn(f"`/nexkit {command}", before)
                # The reason that the engine gave is quoted after the step.
                self.assertIn(reasons.REFUSAL_WHY, stop.reply)

    def test_each_step_of_each_case_merges_the_pull_request_or_starts_the_review(self):
        for name in CASES:
            with self.subTest(case=name, step="merge"):
                stop = self.stopped_by(name)
                stop.clear()
                [(step, found)] = reasons.follow(
                    self.gh, stop.cfg, 5, stop.reply, PULL, only="merge", actions=True
                )
                self.assertEqual((step, found), ("merge", None))
                self.assertEqual([(n, sha) for n, sha, _ in self.gh.merged], [(PULL, HEAD)])
            if name in UPDATING:
                continue
            with self.subTest(case=name, step="push, then review"):
                stop = self.stopped_by(name)
                stop.clear()
                followed = reasons.follow(
                    self.gh, stop.cfg, 5, stop.reply, PULL, only=("push", "review"), actions=True
                )
                self.assertEqual([step for step, _ in followed], ["push", "review"])
                self.assertEqual(followed[1][1]["action"], reasons.STARTS["review"], followed)

    def test_a_review_of_a_pushed_commit_starts_nothing_while_the_item_holds_a_failed_update(self):
        # Why `host.DECLINED_UPDATE_DO` names only the merge.
        stop = self.stopped_by("the update of a branch behind was refused")
        stop.clear()
        followed = reasons.follow(
            self.gh,
            stop.cfg,
            5,
            host.DECLINED_MERGE_DO.format(pull=PULL),
            PULL,
            only=("push", "review"),
            actions=True,
        )
        self.assertEqual([step for step, _ in followed], ["push", "review"])
        self.assertEqual(followed[1][1]["action"], "none")

    def test_a_go_is_refused_while_the_pull_request_is_open(self):
        # What the step named before, which a pull request that is open does not carry on.
        stop = self.stopped_by("GitHub refused the merge")
        found = reasons.play(self.gh, stop.cfg, 5, "go", PULL)
        self.assertEqual(found["action"], "none")
        self.assertIn("is already open", found["reason"])

    def test_an_unfit_refusal_at_a_merge_names_no_command(self):
        self.cause = host.Unfit
        for name in CASES:
            with self.subTest(case=name):
                stop = self.stopped_by(name)
                self.assertEqual(reasons.steps(stop.reply, actions=True), [], stop.reply)
                self.assertTrue(stop.reply.startswith(host.UNFIT_DO), stop.reply)

    def test_a_pull_request_that_a_person_merged_first_keeps_the_step_without_one(self):
        self.candidate()
        self.gh.merge_error = GitHubError(405, "Merge blocked")
        self.gh.pulls[PULL].update(state="closed", merged=True)
        self.gh.issues[PULL].update(state="closed")
        with mock.patch("nexkit.host.change_seen", side_effect=host.Declined("x")):
            outcome = self.run_report(cfg=config(merge={"auto": True}))
        self.assertEqual(outcome["outcome"], "merge_refused", outcome)
        self.assertTrue(outcome["attention"].startswith(host.DECLINED_DO), outcome["attention"])

    def test_the_merge_that_waits_for_checks_names_the_same_step_as_any_other_merge(self):
        stop = self.waiting_for_checks()
        self.assertTrue(stop.reply.startswith(host.DECLINED_MERGE_DO.format(pull=PULL)))

    def test_the_merge_that_waits_for_checks_no_sweep_looks_at_names_the_step_of_a_refusal(self):
        stop = self.checks_unswept()
        self.assertTrue(stop.reply.startswith(host.DECLINED_MERGE_DO.format(pull=PULL)), stop.reply)

    def test_the_step_at_a_merge_differs_from_the_step_of_its_cause_only_for_a_declined_one(self):
        self.assertEqual(
            host.refused_parts(host.Declined("x"), PULL, host.AT_MERGE)[0],
            host.DECLINED_MERGE_DO.format(pull=PULL),
        )
        self.assertEqual(
            host.refused_parts(host.Declined("x"), PULL, host.AT_UPDATE)[0],
            host.DECLINED_UPDATE_DO.format(pull=PULL),
        )
        for cause in (host.Changed, host.Unread, host.Unfit):
            for at in (host.AT_MERGE, host.AT_UPDATE):
                self.assertEqual(
                    host.refused_parts(cause("x"), PULL, at), host.refused_parts(cause("x"), PULL)
                )
        # Without a pull request, nothing names the pull request's steps.
        self.assertEqual(host.refused_parts("x", None, host.AT_MERGE), host.refused_parts("x"))

    def test_each_call_of_the_merge_paths_has_a_case_and_each_case_a_call(self):
        self.assertEqual(problems(CASES, SITES), CLEAN)

    def test_the_check_reports_a_call_with_no_case_and_a_case_with_no_call(self):
        sources = {
            "host": "class Refused(Exception): pass\n",
            "autopilot": "def person(do, why): return do\n",
            "report": (
                "from . import autopilot\n"
                "from .host import refused_parts\n"
                "def _seen(error):\n"
                "    do, why = refused_parts(error)\n"
                "    return autopilot.person(do, why)\n"
                "def _refused(error):\n"
                "    do, why = refused_parts(error)\n"
                "    return autopilot.person(do, why)\n"
                "def _required_failed(error):\n"
                "    return refused_parts(error)\n"
                "def elsewhere(error):\n"
                "    return refused_parts(error)\n"
            ),
        }
        cases = {"seen": ("on_base", ("_seen", 0)), "gone": ("gone", ("_update_branch", 0))}
        sites = {
            ("report", "_seen", "person", "do", 0): ["seen"],
            ("report", "_update_branch", "person", "do", 0): ["gone"],
            ("report", "_engine_refused", "person", "do", 0): ["a missing case"],
        }
        self.assertEqual(
            problems(cases, sites, sources),
            {
                "person without a case": {("report", "_refused", "person", "do", 0)},
                # Each `refused_parts` call of report.py needs a case, in a merge path or not.
                "call without a case": {
                    ("report", "_refused", "call", "refused_parts", 0),
                    ("report", "_required_failed", "call", "refused_parts", 0),
                    ("report", "elsewhere", "call", "refused_parts", 0),
                },
                "site without a person": {
                    ("report", "_update_branch", "person", "do", 0),
                    ("report", "_engine_refused", "person", "do", 0),
                },
                "case without a call": {("report", "_update_branch", "call", "refused_parts", 0)},
                "site that names no case": {"a missing case"},
            },
        )


if __name__ == "__main__":
    unittest.main()
