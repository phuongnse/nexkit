"""The reply to a writer's command that started nothing names a step that works, with and without
an open NexKit pull request. `host.command_refusal` builds that reply from the engine's reason
alone, for a run or checks that the engine names as running or not started, and for any other
reason (nothing pending, such as a state that takes no such request). `host.refused_reason` builds
the reply to an engine refusal, which `command_refusal` also gives where the engine started nothing
for a pull request or for an unfit state.

Each case sets up one state on the fake GitHub through the code that leaves it (a report, the
engine's answers or the stored state), plays a writer's command through `route` and takes its
reply. It then follows each step that the reply names on a new setup of the same state
(`tests.reasons.follow`): a command passes when `route` starts its run and does not meet the same
reply again, a merge passes when the pull request merges, and the wait for a sweep of autopilot
passes when the sweep carries the item on. The run that is running ends as its report ends it,
before the command is posted again. An engine refusal is injected by making `host.command` refuse,
so a case shows the step only for the cause that it injects. A GitHub that cannot be read is
injected on the fake GitHub (`comments_errors`), and the person waits for it to answer again. A rate
limit that stops a writer's comment is not one: the run waits for it (`route.limited_handover`),
so only a server error, and a resumed command that the limit stops again, get the reply.

`SITES` maps each `person(` call of `command_refusal` and `refused_reason`, and the
`attention_words(` call of `command_refusal` (the reply on an item that waits for a person), as
`reasons.keyed` keys them, to the cases that reach it. The test fails when such a call has no case,
and when a site or a case names one that the code no longer has. `covers` says which sites of
`reasons.found()` this module is about, for tests/test_reasons_scope.py.
"""

import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from nexkit import autopilot, host, item_state, route
from nexkit.github import GitHubError
from nexkit.state import PLAN_MARKER
from tests import reasons
from tests.support import plan_running, store_fields
from tests.test_host import engine_run, round_stored
from tests.test_reasons_outcomes import OutcomeCase, config, config_off
from tests.test_report import HEAD
from tests.test_route import ready_round, stored_plan

PULL = 6
# The functions whose `person(` calls this module covers, and the call of `command_refusal` that
# words an item's wait for a person.
FUNCTIONS = ("command_refusal", "refused_reason")
ATTENTION = "attention_words"
# A group of steps that is the sweep of autopilot instead of a command: where the item has no pull
# request and autopilot takes it, the sweep carries a stored run that has not started out itself.
SWEEP = "sweep"
LONG_AGO = "2020-01-01T00:00:00Z"
# The case of a pull request with no run pending.
WAITING = ("nothing pending, pull request accepting",)


def covers(site):
    """Whether this module covers the site of `reasons.found` (as `reasons.keyed` keys it): a
    `person(` call of `host.command_refusal` or `host.refused_reason`."""
    module, qualname, kind, *_ = site
    return module == "host" and qualname in FUNCTIONS and kind == "person"


def is_attention(site):
    """Whether `site`, as `reasons.keyed` keys it, is the `attention_words(` call of
    `host.command_refusal`."""
    return site[:2] == ("host", "command_refusal") and site[2:4] == ("call", ATTENTION)


class Reply:
    """What a writer's command got when it started nothing: the configuration, the reply, the
    command that was refused, the pull request that is open (or None), the command that the reply
    says to post again, and what ends the run that it waits for, as the run's own end does."""

    def __init__(self, cfg, text, command, pull=None, again=None, clear=None):
        self.cfg, self.text, self.command, self.pull = cfg, text, command, pull
        self.again, self.clear = again, clear


class CommandCase(OutcomeCase):
    """One method for each case of `CASES`, which sets up the state on a new fake GitHub and
    returns the `Reply` to a writer's command."""

    def asked(self, cfg, command, pull=None, again=None, clear=None):
        """The reply of `route` to a writer's `/nexkit {command}`, which starts nothing."""
        found = reasons.play(self.gh, cfg, 5, command, pull)
        self.assertEqual(found["action"], "none", found)
        return Reply(cfg, found["reason"], command, pull, again, clear)

    def started(self):
        """Mark the agent run that the item holds as started, as its job does."""
        pending = item_state.read(self.gh, 5)[1]["pending"]
        marked = [{**a, "started": True} if a["kind"] == "runAgent" else a for a in pending]
        store_fields(self.gh, 5, pending=marked)

    def stored(self, cfg, **fields):
        """The issue with no pull request, stored as `host.store_created` leaves it, with
        `fields` written over it."""
        self.without_pull()
        self.assertTrue(host.store_created(self.gh, cfg, 5))
        if fields:
            store_fields(self.gh, 5, **fields)

    # Nothing pending, and a run that is running.

    def go_nothing(self):
        """A job that failed as a whole leaves the item `failed`, with no run pending."""
        return self.asked(self.retry_failed().cfg, "go")

    def running_plan(self):
        cfg = config_off()
        self.without_pull()
        plan_running(self.gh, cfg, 5)
        self.started()

        def ended():
            stored_plan(self.gh, cfg, 5, self.gh.comment(5, f"{PLAN_MARKER}\n## Plan\n\nAdd it."))

        return self.asked(cfg, "go", again="go", clear=ended)

    def running_review(self):
        cfg = config_off()
        run = {**engine_run("review", HEAD), "started": True}
        round_stored(self.gh, cfg, 5, PULL, state="reviewing", pending=[run])

        def ended():
            self.candidate()
            self.run_report(cfg=cfg)
            self.assertEqual(item_state.read(self.gh, 5)[1]["state"], "ready")

        return self.asked(cfg, "fix", PULL, again="fix", clear=ended)

    # A run that has not started.

    def unstarted_plan(self, cfg):
        """The plan run that the engine left pending and that no job started, as when GitHub never
        ran its dispatch. A plan that stops is sent to the engine and leaves no run pending."""
        self.without_pull()
        plan_running(self.gh, cfg, 5)

    def unstarted_taken(self):
        cfg = config()
        self.unstarted_plan(cfg)
        return self.asked(cfg, "plan", again="plan")

    def unstarted_fix(self, cfg):
        """A fix round whose report ended its run, stored again as the dispatch of a round that
        GitHub never ran: the stop of a round with nothing counted ends its run, so the run is
        put back by hand."""
        stop = self.agent_error_in(self.fix(), cfg)
        store_fields(self.gh, 5, state="fixing", pending=[engine_run("fix", HEAD)], attention=None)
        return stop

    def unstarted_taken_pull(self):
        stop = self.letting_go(self.unstarted_fix(config()))
        return self.asked(stop.cfg, "fix", PULL, again="fix", clear=stop.clear)

    def unstarted_off_pull(self):
        stop = self.unstarted_fix(config_off())
        return self.asked(stop.cfg, "review", PULL)

    def unstarted_off(self):
        cfg = config_off()
        self.unstarted_plan(cfg)
        return self.asked(cfg, "plan")

    # A pull request with no run pending.

    def accepting(self):
        cfg = config()
        round_stored(self.gh, cfg, 5, PULL, state="accepting")
        return self.asked(cfg, "fix", PULL)

    def checking(self):
        """The checks of the pull request's head that no job started: the engine names them as
        the run that has not started, whatever the command, so the reply names a push followed by
        `/nexkit review`, which the checks of the new head follow."""
        cfg = config()
        round_stored(self.gh, cfg, 5, PULL, state="checking")
        return self.asked(cfg, "review", PULL)

    def go_failed_no_attention(self):
        """A `failed` item whose stored state holds no attention waits for no person, so a `go`
        gets `/nexkit plan`, which plans it again."""
        cfg = config()
        self.stored(cfg, state="failed", attention=None, pending=[])
        return self.asked(cfg, "go")

    # An item that waits for a person.

    def split_closed(self, command):
        """A split parent whose parts are all closed: its state is `split`, which takes neither
        `go` nor `plan`, and it waits for a person to close the issue (`splitIncomplete`)."""
        cfg = config()
        attention = {"reason": "splitIncomplete", "text": "A person decides.", "ref": None}
        self.stored(cfg, state="split", attention=attention, pending=[])
        return self.asked(cfg, command)

    def split_go(self):
        return self.split_closed("go")

    def split_plan(self):
        return self.split_closed("plan")

    # An engine refusal.

    def declined(self):
        cfg = config()
        self.stored(cfg)
        with mock.patch.object(host, "command", side_effect=host.Declined("no")):
            return self.asked(cfg, "plan")

    def declined_pull(self):
        cfg = config()
        ready_round(self.gh, cfg, PULL)
        with mock.patch.object(host, "command", side_effect=host.Declined("no")):
            return self.asked(cfg, "review", PULL)

    def unfit(self):
        cfg = config()
        self.stored(cfg, state="noChange", pending=[])
        return self.asked(cfg, "plan")

    def unread(self):
        """GitHub refuses to read the item's comments with a server error, until the person has
        waited for it to answer again. A rate limit never gets this reply for a person's comment
        while `usage_limit.resume` is on: the run hands the command over, pauses it and starts it
        again after the reset (`route.limited_handover`)."""
        cfg = config()
        self.stored(cfg)
        self.gh.comments_errors[5] = GitHubError(502, "Bad Gateway")
        return self.asked(cfg, "plan", clear=lambda: self.gh.comments_errors.pop(5, None))

    def unread_resumed(self):
        """NexKit started the writer's command again after GitHub's rate limit stopped it, and the
        limit stops that start too: a dispatch is never handed over again, so the person gets the
        reply with the step to comment the command again once GitHub answers."""
        cfg = config()
        self.stored(cfg)
        reset = datetime.now(UTC) + timedelta(minutes=5)
        self.gh.comments_errors[5] = GitHubError(403, "API rate limit exceeded", reset)
        inputs = {"command": "plan", "number": "5", "note": "", "auto": "resume:githubLimit"}
        found = route.route(
            self.gh, "workflow_dispatch", {"sender": {"login": "bot"}}, inputs, cfg=cfg
        )
        self.assertEqual(found["action"], "none", found)
        return Reply(
            cfg, found["reason"], "plan", clear=lambda: self.gh.comments_errors.pop(5, None)
        )


# The cases, by name: the method that sets each up, and the groups of steps that a person takes
# together, each followed on a new setup. A group is a list of the steps of `reasons.steps` (the
# stopped run's own command is its `again`), or `SWEEP`.
CASES = {
    "a go with nothing pending": ("go_nothing", [["plan"]]),
    "a go on a failed item that waits for no person": ("go_failed_no_attention", [["plan"]]),
    "a split whose parts all closed, go": ("split_go", [["close-issue"]]),
    "a split whose parts all closed, plan": ("split_plan", [["close-issue"]]),
    "a run is running, no pull request": ("running_plan", [["go"]]),
    "a run is running, pull request": ("running_review", [["fix"]]),
    "a run has not started, taken, no pull request": ("unstarted_taken", [SWEEP]),
    "a run has not started, taken, pull request": (
        "unstarted_taken_pull",
        [["fix"], ["push", "review"]],
    ),
    "a run has not started, not taken, pull request": ("unstarted_off_pull", [["push", "review"]]),
    "a run has not started, not taken, no pull request": ("unstarted_off", []),
    "nothing pending, pull request accepting": ("accepting", [["merge"], ["push", "review"]]),
    "checks have not started, pull request": ("checking", [["push", "review"]]),
    "the engine refuses, no pull request": ("declined", [["plan"], ["go"]]),
    "the engine refuses, pull request": ("declined_pull", [["fix"], ["review"]]),
    "the engine refuses an unfit state": ("unfit", []),
    "GitHub cannot be read, no pull request": ("unread", [["plan"], ["go"]]),
    "GitHub's rate limit stops a resumed command again": ("unread_resumed", [["plan"], ["go"]]),
}
# Each `person(` call of `command_refusal` and `refused_reason`, as `reasons.keyed` keys it, with
# the cases that reach it.
REFUSED = ("host", "refused_reason", "person", "*refused_parts(error, pull, at)", 0)
ATTENTION_SITE = ("host", "command_refusal", "call", ATTENTION, 0)
SITES = {
    ("host", "command_refusal", "person", "do", 0): [
        "a go on a failed item that waits for no person"
    ],
    ATTENTION_SITE: [
        "a go with nothing pending",
        "a split whose parts all closed, go",
        "a split whose parts all closed, plan",
    ],
    ("host", "command_refusal", "person", "do", 1): [
        "a run is running, no pull request",
        "a run is running, pull request",
    ],
    ("host", "command_refusal", "person", "wait", 0): [
        "a run has not started, taken, no pull request"
    ],
    ("host", "command_refusal", "person", "<expr>", 0): [
        "a run has not started, taken, pull request",
        "a run has not started, not taken, pull request",
        "checks have not started, pull request",
    ],
    REFUSED: [
        "a run has not started, not taken, no pull request",
        "nothing pending, pull request accepting",
        "the engine refuses, no pull request",
        "the engine refuses, pull request",
        "the engine refuses an unfit state",
        "GitHub cannot be read, no pull request",
        "GitHub's rate limit stops a resumed command again",
    ],
}


def problems(sites, cases=None, sources=None):
    """What is wrong between the `person(` calls of `command_refusal` and `refused_reason`, and the
    `attention_words(` call of `command_refusal`, in `sources` (the modules of `nexkit/` by
    default) and the table `sites`: a call with no case, a site that the code no longer has, and a
    site that names a case which is not in `cases`."""
    cases = CASES if cases is None else cases
    found = {
        site
        for site in reasons.keyed(reasons.found(sources))
        if site[2] == "person" and site[0] == "host" and site[1] in FUNCTIONS
    }
    found |= {
        site for site in reasons.calls_of(ATTENTION, ("host",), sources) if site[1] in FUNCTIONS
    }
    named = {name for names in sites.values() for name in names}
    return {
        "no case": found - set(sites),
        "no site": set(sites) - found,
        "names no case": named - set(cases),
        "case no site names": set(cases) - named,
    }


CLEAN = {"no case": set(), "no site": set(), "names no case": set(), "case no site names": set()}


class CommandTests(CommandCase):
    def stopped(self, name):
        """The `Reply` of case `name` on a new fake GitHub."""
        self.fresh()
        found = getattr(self, CASES[name][0])()
        self.assertTrue(found.text, name)
        return found

    def sweep_starts(self, found):
        """Autopilot's sweep, once the stored run has not started for `lost_after_minutes`: for an
        item that it takes, it starts the stored run itself (`start`), so no command is needed."""
        item_state.read(self.gh, 5)[0]["updated_at"] = LONG_AGO
        later = datetime.now(UTC) + timedelta(hours=1)
        step = autopilot._assess(self.gh, found.cfg, self.gh.issue(5), {}, now=later, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", found.command))

    def follow(self, name, group):
        """Follow the steps `group` of the reply of case `name` and check what each did."""
        found = self.stopped(name)
        if group == SWEEP:
            return self.sweep_starts(found)
        # A reply that names no command of the stopped run (`again` is None) is cleared for each
        # group: the fault that stopped the command is one that a person waits out.
        if found.clear and (found.again in group or found.again is None):
            found.clear()
        followed = reasons.follow(
            self.gh,
            found.cfg,
            5,
            found.text,
            found.pull,
            only=group,
            again=found.again,
            actions=True,
        )
        self.assertCountEqual([step for step, _ in followed], group)
        for step, result in followed:
            if step in reasons.PREPARE:
                continue
            if step == "merge":
                self.assertEqual([(n, sha) for n, sha, _ in self.gh.merged], [(PULL, HEAD)])
                continue
            if step == "close-issue":
                self.assertEqual(self.gh.issues[5]["state"], "closed")
                continue
            self.assertEqual(result["action"], reasons.STARTS[step], (name, step, result))
            self.assertNotEqual(result.get("reason"), found.text, "the same reply again")

    def test_each_step_of_each_reply_carries_the_item_on(self):
        for name, (_, groups) in CASES.items():
            found = self.stopped(name)
            named = reasons.steps(found.text, found.again, actions=True)
            covered = {s for g in groups for s in ([found.again] if g == SWEEP else g)}
            self.assertEqual(set(named), covered, f"{name}: {found.text}")
            for group in groups:
                with self.subTest(case=name, steps=group):
                    self.follow(name, group)

    def test_a_reply_that_names_no_step_says_to_report_a_nexkit_issue(self):
        for name, (_, groups) in CASES.items():
            if groups:
                continue
            with self.subTest(case=name):
                found = self.stopped(name)
                self.assertEqual(reasons.steps(found.text, found.again, actions=True), [])
                self.assertTrue(found.text.startswith(host.UNFIT_DO), found.text)

    def test_a_writers_fix_on_a_pull_request_that_is_accepting_does_not_name_fix(self):
        for name in WAITING:
            with self.subTest(case=name):
                found = self.stopped(name)
                self.assertIn("starts nothing", found.text)
                self.assertNotIn("`accepting`", found.text)
                self.assertTrue(found.text.startswith(host.DECLINED_MERGE_DO.format(pull=PULL)))
                before = found.text.split(reasons.REFUSAL_WHY)[0]
                self.assertNotIn("/nexkit fix", before)
                self.assertNotIn("/nexkit plan", before)
                self.assertNotIn("/nexkit go", before)

    def test_the_old_step_met_the_same_reply_again(self):
        # What the reply named before: `/nexkit fix` and `/nexkit review` on the pull request, of
        # which the engine starts nothing while the item is `accepting`.
        for name in WAITING:
            for command in ("fix", "review"):
                with self.subTest(case=name, command=command):
                    found = self.stopped(name)
                    again = reasons.play(self.gh, found.cfg, 5, command, PULL)
                    self.assertEqual(again["action"], "none")
                    self.assertIn("starts nothing", again["reason"])
                    self.assertIn(host.REFUSAL_WORDS["wrongState"], again["reason"])

    def test_each_call_of_the_code_has_a_case_and_each_case_a_call(self):
        self.assertEqual(problems(SITES), CLEAN)
        for name, (method, _) in CASES.items():
            self.assertTrue(callable(getattr(self, method)), name)

    def test_the_check_reports_a_call_with_no_case_and_a_case_with_no_call(self):
        sources = {
            "host": (
                "from . import autopilot\n"
                "def command_refusal(do, wait):\n"
                "    if do:\n"
                "        return autopilot.person(do, 'why')\n"
                "    return autopilot.person(wait, 'why')\n"
                "def refused_reason(error):\n"
                "    return autopilot.person(*error)\n"
                "def elsewhere(do):\n"
                "    return autopilot.person(do, 'why')\n"
            ),
            "autopilot": "def person(do, why): return do\n",
        }
        cases = {"one": ("a", []), "two": ("b", []), "unreached": ("c", [])}
        sites = {
            ("host", "command_refusal", "person", "do", 0): ["one"],
            ("host", "command_refusal", "person", "gone", 0): ["two", "a missing case"],
        }
        self.assertEqual(
            problems(sites, cases, sources),
            {
                "no case": {
                    ("host", "command_refusal", "person", "wait", 0),
                    ("host", "refused_reason", "person", "*error", 0),
                },
                "no site": {("host", "command_refusal", "person", "gone", 0)},
                "names no case": {"a missing case"},
                "case no site names": {"unreached"},
            },
        )

    def test_the_covered_sites_are_the_person_calls_of_the_two_functions(self):
        sites = reasons.keyed(reasons.found())
        covered = {site for site in sites if covers(site)}
        persons = {site for site in SITES if site[2] == "person"}
        self.assertEqual(covered, persons)
        self.assertEqual({site for site in SITES if is_attention(site)}, {ATTENTION_SITE})
        self.assertFalse(covers(("host", "refused_parts", "person", "do", 0)))
        self.assertFalse(covers(("host", "command_refusal", "do", "UNFIT_DO", 0)))
        self.assertFalse(covers(("report", "command_refusal", "person", "do", 0)))


if __name__ == "__main__":
    unittest.main()
