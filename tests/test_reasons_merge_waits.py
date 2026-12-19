"""Each other wait of a merge in report.py names a step that clears it. `report.py` stores a refused
merge's step in `target["found"]["refused"]`, which becomes the `merge_refused` mention.
`reasons.stored_refusals` finds each place that stores one from the code. The steps that come from
`host.refused_parts` are the engine refusals that tests/test_reasons_engine_merge.py follows, and
the one that comes from `refusal.explain_safely` is a rule that tests/test_reasons_merge_rules.py
follows. This module follows the others, which `LOCAL` lists as cases: NexKit could not read the
issue, the requirements changed since the review, no conflict round started, required checks
that have not passed on an issue that autopilot's sweeps do not look at, a conflict or a branch
that is behind with `conflicts.auto_resolve` off or a conflict that GitHub could not report, a
moved head that could not be read, and a branch that NexKit did not update.

Each case sets up its cause on the fake GitHub, runs the round's report, which gives the
`merge_refused` mention, and checks that the mention starts with the step of its site. It then
follows the step as a person does (`tests.reasons.follow`): each command that it names must start
its run through `route`, and a merge must remove the mention's reason from `nexkit status`.

`SITES` maps each stored site to the origins of its value: a case of this module, a call of
`host.refused_parts` or `refusal.explain_safely`, or a pair of `_not_up_to_date`. The test fails
for a stored site with no entry, and for an entry, a call, a pair or a case that the code or the
table no longer has.
"""

import contextlib
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from nexkit import item_state, report, status
from nexkit.github import GitHubError
from tests import reasons
from tests.support import store_fields
from tests.test_reasons_engine_merge import CASES as ENGINE_CASES
from tests.test_reasons_merge_rules import CASES as RULE_CASES
from tests.test_reasons_outcomes import NO_REASON, OutcomeCase, Stop, config, config_off
from tests.test_report import HEAD, decision

PULL = 6
MOVED = "d" * 40


def covers(site):
    """Whether this module covers the site of `reasons.found`: none. Its sites are the values
    that report.py stores under "refused", which `reasons.found()` does not report, so no site
    that it reports is its own. The `person(` and `*_DO` reasons of the code that these values
    reach belong to the modules that cover them."""
    return False


def _pair(function, n):
    return ("report", function, "pair", n)


def _call(function, name, n):
    return ("report", function, "call", name, n)


class MergeWaitCase(OutcomeCase):
    """One method for each case of `LOCAL`, which sets up a merge wait that report.py stores, runs
    the round's report and returns its `Stop`."""

    def waited(self, cfg, clear=None, patched=None):
        """Report the merge of the candidate under `cfg`, inside `patched` when it is given. The
        outcome is `merge_refused`, and its mention is what the case is about. `clear` removes the
        cause that the setup left on the fake GitHub."""
        if patched is None:
            outcome = self.run_report(cfg=cfg)
        else:
            with patched:
                outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "merge_refused", outcome)
        stop = Stop(outcome, decision(), cfg, pull=PULL)
        stop.clear = clear or (lambda: setattr(self.gh, "merge_error", None))
        return stop

    def refuse(self, text, state=None):
        """GitHub refuses the merge, with `text`, on a pull request whose `mergeable_state` is
        `state` when that is given."""
        self.gh.merge_error = GitHubError(405, text)
        if state:
            self.gh.pulls[PULL]["mergeable_state"] = state

    def unreadable(self):
        """NexKit could not read the issue when it came to merge."""
        self.candidate()
        unread = mock.patch(
            "nexkit.autopilot.edited_after_vouch", side_effect=GitHubError(502, "down")
        )
        return self.waited(config(merge={"auto": True}), patched=unread)

    def requirements_changed(self):
        """A writer edited the issue after the review, and no round carried the change on, with no
        autopilot to start one. The edit comes after the report took the round's changes
        (`report._take_changes`), so that the merge is the first to find it."""
        self.candidate()
        at = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.gh.edit_issue(5, "Please add it.\nA name has at most 200 characters.", at=at)
        late = mock.patch("nexkit.report._take_changes")
        return self.waited(config_off(merge={"auto": True}), patched=late)

    def no_round(self):
        """A conflict, with `conflicts.auto_resolve` on and its rounds used up: the engine hands
        the conflict to a person, and no conflict round starts."""
        self.candidate()
        self.refuse("Merge conflict")
        self.gh.pulls[PULL]["mergeable"] = False
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 1})
        self.store_round(decision(), cfg)
        store_fields(self.gh, 5, rounds={"conflicts": 1})
        return self.waited(cfg)

    def checks_pending(self):
        """Required checks that have not passed, on an issue that no autopilot sweep looks at."""
        self.candidate()
        self.gh.required = {"ci"}
        self.gh.contexts[PULL] = [{"name": "ci", "sha": HEAD, "state": "pending"}]
        self.refuse("Required status check is expected")

        def clear():
            self.gh.contexts[PULL] = [{"name": "ci", "sha": HEAD, "state": "success"}]
            self.gh.merge_error = None

        stop = self.waited(config_off(merge={"auto": True}), clear)
        # The engine stores the wait: only a person clears it, since no sweep looks at the issue.
        stored = item_state.find(self.gh.comments(5))[1]
        self.assertEqual(stored["attention"]["reason"], "acceptRefused")
        return stop

    def conflict_off(self):
        """A conflict, with `conflicts.auto_resolve` off."""
        self.candidate()
        self.refuse("Merge conflict", "dirty")
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": False})
        return self.waited(cfg)

    def behind_off(self):
        """A branch that is behind its base, with `conflicts.auto_resolve` off."""
        self.candidate()
        self.refuse("Head branch is out of date", "behind")
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": False})
        return self.waited(cfg)

    def conflict_unsure(self):
        """A conflict that GitHub could not report before the merge, with `conflicts.auto_resolve`
        on."""
        self.candidate()
        self.refuse("Merge conflict", "dirty")
        self.gh.pulls[PULL]["mergeable"] = None
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 1})
        sleeping = mock.patch("nexkit.maintain.time.sleep"), mock.patch("nexkit.report.time.sleep")
        with sleeping[0], sleeping[1]:
            return self.waited(cfg)

    def moved_unread(self):
        """A branch that moved after the checks, whose new head GitHub did not let NexKit read.
        A review that GitHub refuses to dispatch is no case: a sweep sends it again."""
        self.candidate()
        self.gh.merge_error = GitHubError(409, "Head branch was modified.")
        pull, tried = self.gh.pull, []

        def read(number):
            if tried:
                raise GitHubError(502, "Bad Gateway")
            return pull(number)

        def merge(number, sha, method="squash"):
            tried.append(number)
            raise self.gh.merge_error

        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": False})
        with contextlib.ExitStack() as patched:
            patched.enter_context(mock.patch.object(self.gh, "pull", side_effect=read))
            patched.enter_context(mock.patch.object(self.gh, "merge", side_effect=merge))
            return self.waited(cfg, patched=contextlib.nullcontext())

    def moved_not(self):
        """A 409 for a head that did not move."""
        self.candidate()
        self.gh.merge_error = GitHubError(409, "Head branch was modified.")
        return self.waited(config(merge={"auto": True}))

    def update_refused(self):
        """A branch that is behind, which the engine has NexKit update, and GitHub refuses the
        update: the engine then hears it, and a person decides."""
        self.candidate()
        self.refuse("Head branch is out of date", "behind")
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 1})
        refused = mock.patch.object(self.gh, "update_branch", side_effect=GitHubError(422, "no"))
        return self.waited(cfg, patched=refused)

    def update_used_up(self):
        """A branch that is behind, with `conflicts.auto_resolve` on and no update left."""
        self.candidate()
        self.refuse("Head branch is out of date", "behind")
        cfg = config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 1})
        self.store_round(decision(), cfg)
        store_fields(self.gh, 5, rounds={"updates": 1})
        return self.waited(cfg)


# The cases of this module: the method that sets each up, the text that its mention starts with,
# each step that is followed on a new setup, as the list of the steps that `reasons.follow` plays
# together, and the pair of `_not_up_to_date` that the step is, when it is one.
FIX = "comment `/nexkit fix` on the pull request, with any rule the conflict needs"
UPDATE = "merge `main` into the pull request's branch, then comment `/nexkit review`"
LOCAL = {
    "the issue could not be read": (
        "unreadable",
        "comment `/nexkit review` on the pull request to try the merge again",
        [["review"]],
        None,
    ),
    "the requirements changed since the review": (
        "requirements_changed",
        "comment `/nexkit fix <the change>` on pull request #6, or submit a review that requests "
        "changes and says the change, to carry the change of requirements onto it",
        [["fix"]],
        None,
    ),
    "no conflict round started": (
        "no_round",
        FIX,
        [["fix"]],
        None,
    ),
    "required checks wait on an issue the sweeps do not look at": (
        "checks_pending",
        "merge the pull request once its required checks pass",
        [["merge"]],
        None,
    ),
    "a conflict, with auto_resolve off": (
        "conflict_off",
        FIX,
        [["fix"]],
        _pair("_not_up_to_date", 0),
    ),
    "a branch behind, with auto_resolve off": (
        "behind_off",
        UPDATE,
        [["merge-base", "review"]],
        _pair("_not_up_to_date", 1),
    ),
    "a conflict that GitHub could not report, with auto_resolve on": (
        "conflict_unsure",
        FIX,
        [["fix"]],
        _pair("_not_up_to_date", 0),
    ),
    "a moved head that could not be read": (
        "moved_unread",
        report.PUSH_REVIEW,
        [["push", "review"]],
        None,
    ),
    "a 409 for a head that did not move": (
        "moved_not",
        report.PUSH_REVIEW,
        [["push", "review"]],
        None,
    ),
    "an update that GitHub refused": (
        "update_refused",
        UPDATE,
        [["merge-base", "review"]],
        None,
    ),
    "no update left": (
        "update_used_up",
        UPDATE,
        [["merge-base", "review"]],
        None,
    ),
}

# What the reason of each case says after its step, which tells it from the case whose step is
# the same words.
WHY = {
    "the issue could not be read": "NexKit could not read #5",
    "the requirements changed since the review": "NexKit accepts no pull request before a fix",
    "no conflict round started": "NexKit started no round to resolve it: ",
    "required checks wait on an issue the sweeps do not look at": "autopilot's sweeps",
    "a conflict, with auto_resolve off": "with `conflicts.auto_resolve` off NexKit starts no",
    "a branch behind, with auto_resolve off": "NexKit does not update the branch",
    "a conflict that GitHub could not report, with auto_resolve on": "could not say before",
    "a moved head that could not be read": "NexKit could not start a review: ",
    "a 409 for a head that did not move": "its head did not move",
    "an update that GitHub refused": "NexKit did not update it: ",
    "no update left": "NexKit did not update it: ",
}

# Each stored site of report.py, as `reasons.stored_refusals` keys it, with the origins of its
# value: the cases of `LOCAL`, the `host.refused_parts` and `refusal.explain_safely` calls that
# give it (`calls`), and the pairs of `_not_up_to_date` (`pairs`). `_refused`'s last site stores
# whatever its dirty, behind and rule branches give, which are all of these.
_STORED = "stored", "refused"
SITES = {
    ("report", "_seen", *_STORED, 0): {"calls": [_call("_seen", "refused_parts", 0)]},
    ("report", "_guarded", *_STORED, 0): {"cases": ["the issue could not be read"]},
    ("report", "_requirements_guard", *_STORED, 0): {
        "cases": ["the requirements changed since the review"]
    },
    ("report", "_engine_refused", *_STORED, 0): {
        "calls": [_call("_engine_refused", "refused_parts", 0)]
    },
    ("report", "_refused", *_STORED, 0): {"calls": [_call("_refused", "refused_parts", 0)]},
    ("report", "_refused", *_STORED, 1): {"cases": ["no conflict round started"]},
    ("report", "_refused", *_STORED, 2): {
        "cases": ["required checks wait on an issue the sweeps do not look at"]
    },
    ("report", "_refused", *_STORED, 3): {
        "calls": [
            _call("_refused", "refused_parts", 1),
            _call("_refused", "refused_parts", 2),
            _call("_refused", "explain_safely", 0),
        ],
        "pairs": [_pair("_not_up_to_date", 0), _pair("_not_up_to_date", 1)],
        "cases": [
            "a conflict, with auto_resolve off",
            "a branch behind, with auto_resolve off",
            "a conflict that GitHub could not report, with auto_resolve on",
        ],
    },
    ("report", "_required_failed", *_STORED, 0): {
        "calls": [_call("_required_failed", "refused_parts", 0)]
    },
    ("report", "_head_moved", *_STORED, 0): {
        "cases": ["a moved head that could not be read", "a 409 for a head that did not move"]
    },
    ("report", "_update_branch", *_STORED, 0): {
        "calls": [_call("_update_branch", "refused_parts", 0)]
    },
    ("report", "_update_branch", *_STORED, 1): {
        "calls": [_call("_update_branch", "refused_parts", 1)]
    },
    ("report", "_update_branch", *_STORED, 2): {
        "cases": ["an update that GitHub refused", "no update left"]
    },
}
CLEAN = {
    "stored site without an entry": set(),
    "entry without a stored site": set(),
    "call without a site": set(),
    "origin call that the code lacks": set(),
    "pair without a case": set(),
    "origin pair that the code lacks": set(),
    "case without a site": set(),
    "name that is no case": set(),
}
CALLS = ("refused_parts", "explain_safely")


def problems(sites, local, sources=None):
    """What is wrong between the code and `sites` and `local`: a stored site with no entry, an
    entry for a site that the code lacks, a `refused_parts` or `explain_safely` call of report.py
    that no site names, a call or a pair that an entry names and the code lacks, a pair of
    `_not_up_to_date` that no case follows, a case that no site names, and a name that is no
    case."""
    stored = set(reasons.stored_refusals(sources))
    calls = {call for name in CALLS for call in reasons.calls_of(name, sources=sources)}
    pairs = {
        site for site in reasons.pairs(sources, modules=("report",)) if site[1] == "_not_up_to_date"
    }
    named_calls = {call for entry in sites.values() for call in entry.get("calls", [])}
    named_pairs = {pair for entry in sites.values() for pair in entry.get("pairs", [])}
    named_cases = {case for entry in sites.values() for case in entry.get("cases", [])}
    followed = {pair for _, _, _, pair in local.values() if pair}
    return {
        "stored site without an entry": stored - set(sites),
        "entry without a stored site": set(sites) - stored,
        "call without a site": calls - named_calls,
        "origin call that the code lacks": named_calls - calls,
        "pair without a case": pairs - followed,
        "origin pair that the code lacks": (named_pairs | followed) - pairs,
        "case without a site": set(local) - named_cases,
        "name that is no case": named_cases - set(local),
    }


class MergeWaitTests(MergeWaitCase):
    def stopped_by(self, name):
        """The `Stop` of the case `name`, on a new fake GitHub."""
        self.fresh()
        stop = getattr(self, LOCAL[name][0])()
        self.assertTrue(stop.reply, name)
        stop.name = name
        return stop

    def test_each_case_names_the_step_of_its_site(self):
        for name, (_, step, _, pair) in LOCAL.items():
            with self.subTest(case=name):
                stop = self.stopped_by(name)
                self.assertTrue(stop.reply.startswith(step), stop.reply)
                self.assertIn(WHY[name], stop.reply)
                shown = status.collect(self.gh, stop.cfg, workers=1)["needs_person"]
                # Status lists the item for the reason that its stored state names, in its own
                # words, or autopilot's section words it as the mention does.
                words = [item["reason"] for item in shown]
                if name in NO_REASON:
                    self.assert_names_no_reason(stop)
                else:
                    stored = self.stored_words(stop)
                    listed = stored is not None and self.listed_words(stop) == stored
                    listed = listed or stop.reply in words
                    self.assertTrue(listed, "the item is not listed")
                if pair:
                    self.assertTrue(reasons.pairs(modules=("report",))[pair].match(stop.reply))

    def test_each_step_of_each_case_clears_the_reason(self):
        for name, (_, _, follows, _) in LOCAL.items():
            for steps in follows:
                with self.subTest(case=name, steps=steps):
                    stop = self.stopped_by(name)
                    named = reasons.steps(stop.reply, actions=True)
                    self.assertEqual(set(steps) - set(named), set(), stop.reply)
                    self.follow(stop, steps)
                    if "merge" in steps:
                        self.assertEqual([n for n, _, _ in self.gh.merged], [PULL])

    def test_each_stored_site_has_an_entry_and_each_entry_a_site(self):
        self.assertEqual(set(WHY), set(LOCAL))
        self.assertEqual(len(reasons.stored_refusals()), 13)
        self.assertEqual(problems(SITES, LOCAL), CLEAN)

    def test_each_call_of_an_entry_is_followed_by_a_case_of_its_own_test(self):
        reached = {
            _call(function, "refused_parts", n) for _, (function, n) in ENGINE_CASES.values()
        }
        wanted = {call for entry in SITES.values() for call in entry.get("calls", [])}
        self.assertEqual({call for call in wanted if call[3] == "refused_parts"} - reached, set())
        # The one that comes from a rule is followed by the rule that GitHub could not explain.
        self.assertIn(("refusal", "explain_safely", "pair", 0), RULE_CASES)
        self.assertIn(_call("_refused", "explain_safely", 0), wanted)

    def test_the_check_reports_a_site_with_no_case_and_an_entry_with_no_site(self):
        sources = {
            "host": "class Refused(Exception): pass\n",
            "refusal": "def explain_safely(a): return a\n",
            "report": (
                "from .refusal import explain_safely\n"
                "def _guarded(target):\n"
                "    target['found'] = {'refused': ('a step', 'why')}\n"
                "def _refused(target, error):\n"
                "    target['found'] = {'refused': refused_parts(error)}\n"
                "    target['found'] = {'other': 1}\n"
                "    found = {}\n"
                "    found.get('refused')\n"
                "    explain_safely(error)\n"
                "def _not_up_to_date(state):\n"
                "    return 'merge it in', 'why'\n"
            ),
        }
        stored = reasons.stored_refusals(sources)
        self.assertEqual(
            stored,
            [
                ("report", "_guarded", "stored", "refused", 0),
                ("report", "_refused", "stored", "refused", 0),
            ],
        )
        sites = {
            ("report", "_guarded", "stored", "refused", 0): {"cases": ["gone"]},
            ("report", "_head_moved", "stored", "refused", 0): {"cases": ["gone"]},
        }
        local = {"alone": ("alone", "x", [], None)}
        self.assertEqual(
            problems(sites, local, sources),
            {
                "stored site without an entry": {("report", "_refused", "stored", "refused", 0)},
                "entry without a stored site": {("report", "_head_moved", "stored", "refused", 0)},
                "call without a site": {
                    ("report", "_refused", "call", "explain_safely", 0),
                    ("report", "_refused", "call", "refused_parts", 0),
                },
                "origin call that the code lacks": set(),
                "pair without a case": {_pair("_not_up_to_date", 0)},
                "origin pair that the code lacks": set(),
                "case without a site": {"alone"},
                "name that is no case": {"gone"},
            },
        )

    def test_a_dict_without_the_key_and_a_read_of_it_are_no_stored_site(self):
        sources = {
            "report": (
                "def a(found):\n"
                "    found.get('refused')\n"
                "    return {'attention': 1, 'other': {'refusal': 2}}\n"
                "def b():\n"
                "    return {'refused': 1, 'x': 2}\n"
            )
        }
        self.assertEqual(
            reasons.stored_refusals(sources), [("report", "b", "stored", "refused", 0)]
        )

    def test_a_step_that_merges_a_base_branch_by_name_is_read_as_a_merge_of_the_base_branch(self):
        do, _ = report._not_up_to_date("behind", "main")
        self.assertEqual(reasons.steps(do, actions=True), ["review", "merge-base"])
        self.assertEqual(
            reasons.steps("merge the base branch into it", actions=True), ["merge-base"]
        )

    def test_a_conflict_found_only_at_the_merge_does_not_say_auto_resolve_is_off(self):
        stop = self.stopped_by("a conflict that GitHub could not report, with auto_resolve on")
        self.assertNotIn("`conflicts.auto_resolve` off", stop.reply)
        self.assertIn("could not say before the merge whether it conflicts", stop.reply)
        off = self.stopped_by("a conflict, with auto_resolve off")
        self.assertIn("with `conflicts.auto_resolve` off", off.reply)


if __name__ == "__main__":
    unittest.main()
