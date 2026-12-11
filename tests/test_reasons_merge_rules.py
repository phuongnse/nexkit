"""Each rule that makes GitHub refuse NexKit's merge names a step that merges the pull request.
`reasons.pairs` finds each (do, why) pair that `refusal.py` returns from the code. `CASES` holds
one case for each: it sets up the rule on the fake GitHub, runs the round's report with
`merge.auto` on, which gives the `merge_refused` mention, and follows the step it names as a person
does, once for each way the step offers. The pull request must then merge, and `nexkit status` must
no longer list the mention's reason. An approval runs through NexKit's `maintain` job. A step that
changes a setting or a rule is followed by clearing the cause and one autopilot sweep.

The test fails for a pair with no case and for a case whose pair the code no longer has, and each
case checks that its mention starts with the step of its own pair.
"""

import unittest
from unittest import mock

from nexkit import refusal
from nexkit.github import GitHubError
from nexkit.maintain import maintain
from tests import reasons
from tests.support import play_steps, play_sweep
from tests.test_reasons_outcomes import OutcomeCase, Stop, config
from tests.test_refusal import OWNER_REFUSAL
from tests.test_report import HEAD, decision

PLAIN = GitHubError(405, "Merge was refused")
CODE_OWNER = {"type": "pull_request", "parameters": {"require_code_owner_review": True}}
THREADS = {"type": "pull_request", "parameters": {"required_review_thread_resolution": True}}
APPROVALS = {
    "type": "pull_request",
    "parameters": {"required_approving_review_count": 2, "require_code_owner_review": False},
}
DEPLOYMENTS = {
    "type": "required_deployments",
    "parameters": {"required_deployment_environments": ["staging"]},
}


def refuse(gh, error=PLAIN, rules=(), state=None, mergeable=None):
    """The refusal of the merge by GitHub: `error`, on a base branch with `rules`, and a pull
    request whose review state is `state`, which GitHub calls `mergeable` (its `mergeable_state`)
    when that is given."""
    gh.merge_error = error
    gh.rules = list(rules)
    gh.review_states[6] = dict(state or {})
    if mergeable:
        gh.pulls[6]["mergeable_state"] = mergeable


def cleared(gh):
    """The cause is gone, as the person's step removes it: no rule, a pull request that is ready,
    approved and has no open conversation, and a repository that allows squash merges."""
    gh.merge_error = None
    gh.rules = []
    gh.review_states[6] = {"draft": False, "decision": "APPROVED", "unresolved": 0}
    gh.repo_settings["allow_squash_merge"] = True


def draft(gh):
    refuse(gh, state={"draft": True})


def changes_requested(gh):
    refuse(gh, state={"decision": "CHANGES_REQUESTED"})
    gh.pr_reviews[6] = [{"user": {"login": "olivia"}, "state": "CHANGES_REQUESTED"}]


def owner_unnamed(gh):
    # No CODEOWNERS file: NexKit cannot name the files, so the step names no owner.
    refuse(gh, OWNER_REFUSAL, [CODE_OWNER], {"decision": "REVIEW_REQUIRED"})


def owner_files(gh):
    refuse(gh, OWNER_REFUSAL, [CODE_OWNER], {"decision": "REVIEW_REQUIRED"})
    gh.files[".github/CODEOWNERS"] = "/docs/ @olivia\n"
    gh.pr_files[6] = [{"filename": "docs/a.md", "additions": 6, "deletions": 0}]


def approvals(gh):
    error = GitHubError(405, "At least 2 approving reviews are required.")
    refuse(gh, error, [APPROVALS], {"decision": "REVIEW_REQUIRED"})


def conversations(gh):
    refuse(gh, rules=[THREADS], state={"unresolved": 2})


def queue(gh):
    refuse(gh, rules=[{"type": "merge_queue"}])


def signatures(gh):
    refuse(gh, rules=[{"type": "required_signatures"}])


def deployment(gh):
    refuse(gh, rules=[DEPLOYMENTS])


def squash(gh):
    # GitHub calls the pull request mergeable: only the merge method is refused, so the engine
    # keeps this head as one that GitHub refused, and no sweep tries it again.
    refuse(gh, mergeable="clean")
    gh.repo_settings["allow_squash_merge"] = False


def other(gh):
    refuse(gh, GitHubError(405, '{"message": "Something new"}'))


def merges(test, stop):
    """The person merges the pull request, as they do on its page."""
    stop.clear()
    reasons.act_on_github(test.gh, stop.cfg, 5, "merge", 6, "olivia")


def approves(test, stop):
    """A writer approves the pull request, and the approval's run merges it."""
    stop.clear()
    found = reasons.approve(test.gh, stop.cfg, 6, "olivia")
    test.assertEqual(found["action"], "maintain", found)
    maintain(test.gh, found, stop.cfg, workflow="nexkit.yml", ref="main")
    play_steps(test.gh, stop.cfg)


def dismisses(test, stop):
    """The reviewer dismisses their review, and merges the pull request."""
    stop.clear()
    test.gh.pr_reviews[6] = [{"user": {"login": "olivia"}, "state": "DISMISSED"}]
    reasons.act_on_github(test.gh, stop.cfg, 5, "merge", 6, "olivia")


def sweeps(test, stop):
    """The person changes a setting or a rule so that GitHub calls the pull request mergeable, and
    waits for autopilot's next sweep."""
    stop.clear()
    test.gh.pulls[6]["mergeable_state"] = "clean"
    play_sweep(test.gh, stop.cfg)


# One case for each pair of refusal.py, by its site (see `reasons.pairs`): how to set the rule
# up, and the ways the step offers, each a list of the actions of `reasons.ACTIONS` that
# `follow` plays or a function of the test and the stop. `explain_safely` is set up by an
# `explain` that cannot read GitHub (`UNREAD`).
CASES = {
    ("refusal", "explain", "pair", 0): (draft, [["merge"]]),
    ("refusal", "_reviews", "pair", 0): (changes_requested, [approves, dismisses]),
    ("refusal", "_code_owners", "pair", 0): (owner_unnamed, [approves]),
    ("refusal", "_code_owners", "pair", 1): (owner_files, [["approve"]]),
    ("refusal", "_approvals", "pair", 0): (approvals, [["approve"]]),
    ("refusal", "_reviews", "pair", 1): (conversations, [["merge"]]),
    ("refusal", "explain", "pair", 1): (queue, [merges]),
    ("refusal", "explain", "pair", 2): (signatures, [["merge"], sweeps]),
    ("refusal", "explain", "pair", 3): (deployment, [["merge"]]),
    ("refusal", "explain", "pair", 4): (squash, [["merge"], ["approve"]]),
    ("refusal", "explain", "pair", 5): (other, [["merge"], sweeps]),
    ("refusal", "explain_safely", "pair", 0): (other, [["merge"]]),
}
UNREAD = {("refusal", "explain_safely", "pair", 0)}
# The reasons of the code that this module covers by name, besides its pairs.
COVERED_DO = {"FALLBACK_DO"}


def covers(site):
    """Whether this module covers the site of `reasons.found`: `refusal.FALLBACK_DO`, which the
    fallback pairs return and a case follows."""
    module, _, kind, key, *_ = site
    return module == "refusal" and kind == "do" and key in COVERED_DO


def problems(table, sources=None):
    """What is wrong between the pairs of the code and the sites of `table`: a pair with no case,
    and a case whose pair the code no longer has."""
    found = set(reasons.pairs(sources))
    return {"no case": found - set(table), "no pair": set(table) - found}


class MergeRuleTests(OutcomeCase):
    def refused(self, site):
        """The `Stop` of the merge that the rule of `site` refused, on a new fake GitHub."""
        self.fresh()
        setup, _ = CASES[site]
        cfg = config(merge={"auto": True})
        self.candidate()
        setup(self.gh)
        if site in UNREAD:
            unread = GitHubError(502, "GitHub is down")
            with mock.patch.object(refusal, "explain", side_effect=unread):
                outcome = self.run_report(cfg=cfg)
        else:
            outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "merge_refused", site)
        stop = Stop(outcome, decision(), cfg, pull=6)
        stop.clear = lambda: cleared(self.gh)
        return stop

    def merged(self):
        return [(number, sha) for number, sha, _ in self.gh.merged]

    def test_each_rules_step_merges_the_pull_request(self):
        patterns = reasons.pairs()
        for site, (_, options) in CASES.items():
            for number, option in enumerate(options):
                with self.subTest(site=site, option=number):
                    stop = self.refused(site)
                    self.assertTrue(patterns[site].match(stop.reply), stop.reply)
                    self.assertIn(stop.reply, self.listed(stop), "the reason is not listed")
                    self.assertEqual(self.merged(), [])
                    if callable(option):
                        option(self, stop)
                    else:
                        named = reasons.steps(stop.reply, actions=True)
                        self.assertEqual(set(option) - set(named), set(), stop.reply)
                        self.follow(stop, option)
                    self.assertEqual(self.merged(), [(6, HEAD)], "the pull request did not merge")
                    self.assertNotIn(stop.reply, self.listed(stop), "the reason is still listed")

    def test_each_pair_of_the_code_has_a_case_and_each_case_a_pair(self):
        self.assertEqual(len(reasons.pairs()), 12)
        self.assertEqual(problems(CASES), {"no case": set(), "no pair": set()})
        self.assertEqual(UNREAD - set(CASES), set())

    def test_the_pair_check_reports_a_pair_with_no_case_and_a_case_with_no_pair(self):
        sources = {
            "refusal": (
                "def a(x):\n"
                "    return 'merge it', 'why'\n"
                "def b(x):\n"
                "    return 'stay', 'why'\n"
                "def c(x):\n"
                "    if x:\n"
                "        return 'wait now', 'why'\n"
                "    return 'merge it again', 'why'\n"
            )
        }
        table = {
            ("refusal", "a", "pair", 0): (None, []),
            ("refusal", "c", "pair", 0): (None, []),
            ("refusal", "d", "pair", 0): (None, []),
        }
        self.assertEqual(
            problems(table, sources),
            {
                "no case": {("refusal", "c", "pair", 1)},
                "no pair": {("refusal", "d", "pair", 0)},
            },
        )

    def test_a_pair_is_a_returned_two_tuple_of_a_step_and_a_reason(self):
        sources = {
            "refusal": (
                "FALLBACK_DO = 'read it, then merge it'\n"
                "OTHER = 'not a step'\n"
                "def spaced():\n"
                "    return 'merge it', 'why'\n"
                "def made(one):\n"
                "    return f'merge {one} now', 'why'\n"
                "def named():\n"
                "    return FALLBACK_DO, 'why'\n"
                "def none(one):\n"
                "    return 'one', 'why'\n"
                "def three():\n"
                "    return 'merge it', 'why', 'more'\n"
                "def call(one):\n"
                "    return spaced(), 'why'\n"
                "def plain(one):\n"
                "    return 'merge it'\n"
                "def constant():\n"
                "    return OTHER, 'why'\n"
                "def nested():\n"
                "    def inner():\n"
                "        return 'merge it', 'why'\n"
                "    return inner()\n"
            )
        }
        found = reasons.pairs(sources)
        self.assertEqual(
            set(found),
            {
                ("refusal", "spaced", "pair", 0),
                ("refusal", "made", "pair", 0),
                ("refusal", "named", "pair", 0),
                ("refusal", "nested.inner", "pair", 0),
            },
        )
        self.assertTrue(found[("refusal", "made", "pair", 0)].match("merge it now. Why"))
        self.assertFalse(found[("refusal", "spaced", "pair", 0)].match("merge the rest"))
        self.assertTrue(found[("refusal", "named", "pair", 0)].match("read it, then merge it. W"))

    def test_the_fallback_is_covered_by_name_with_the_other_refusal_sites(self):
        sites = [site for site in reasons.found() if site[0] == "refusal"]
        self.assertIn("FALLBACK_DO", {site[3] for site in sites})
        self.assertEqual([site for site in sites if not covers(site)], [])
        self.assertTrue(covers(("refusal", "<module>", "do", "FALLBACK_DO", 1)))
        # A reason of another kind, or in another module, is not covered here.
        self.assertFalse(covers(("refusal", "_x", "person", "<expr>", 1)))
        self.assertFalse(covers(("report", "<module>", "do", "FALLBACK_DO", 1)))


if __name__ == "__main__":
    unittest.main()
