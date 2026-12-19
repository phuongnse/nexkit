"""The step of an engine refusal fits its cause (`host.STEPS`): each refusal in the code has a
cause, and the commands or the deletion that a reply names carry the item on instead of meeting the
same refusal again."""

import ast
import re
import unittest
from pathlib import Path
from unittest import mock

from nexkit import autopilot, host, item_state
from tests import reasons
from tests.support import BOT_LOGIN, FakeGitHub, make_config
from tests.test_route import ready_round

PULL = 6
STARTS = reasons.STARTS
# What a reply never holds for a cause that no command clears: a command in a code span.
COMMAND = re.compile(r"`/nexkit \w+")


def commands(reply):
    return COMMAND.findall(reply)


def covers(site):
    """Whether this module covers the site of `reasons.found` (as `reasons.keyed` keys it): each
    construction of a cause that `host.STEPS` gives a step, and each step of `host.py` that
    `host.STEPS` holds. The steps at a merge are covered by tests/test_reasons_engine_merge.py."""
    module, _, kind, key, *_ = site
    if kind == "refused":
        return key in {cause.__name__ for cause in host.STEPS}
    steps = {step for pair in host.STEPS.values() for step in pair}
    return module == "host" and kind == "do" and getattr(host, key, None) in steps


class CauseTests(unittest.TestCase):
    def test_no_construction_in_the_code_is_a_plain_refused(self):
        sites = [site for site in reasons.found() if site[2] == "refused"]
        self.assertTrue(sites, "the finder found no refusal in nexkit/")
        causes = {cls.__name__ for cls in host.STEPS}
        for module, function, _, key, line in sites:
            with self.subTest(site=f"{module}.{function}:{line}"):
                self.assertNotEqual(key, "Refused", "a refusal names its cause")
                self.assertIn(key, causes)

    def test_each_cause_has_a_step_with_and_without_a_pull_request(self):
        for cause, steps in host.STEPS.items():
            for pull in (None, PULL):
                with self.subTest(cause=cause.__name__, pull=pull):
                    do, why = host.refused_parts(cause("x"), pull)
                    self.assertTrue(do)
                    self.assertEqual(do, steps[1 if pull else 0].format(pull=pull))
                    self.assertIn("refused to decide its next step", why)
                    self.assertTrue(issubclass(cause, host.Refused))

    def test_the_causes_the_code_defines_are_the_ones_with_a_step(self):
        defined = reasons.refused_classes(reasons.answers.real_sources()) - {"Refused"}
        self.assertEqual(defined, {cls.__name__ for cls in host.STEPS})

    def test_a_refusal_with_no_cause_gets_the_step_of_the_engine_refusing(self):
        for pull in (None, PULL):
            for error in ("x", host.Refused("x")):
                with self.subTest(pull=pull, error=error):
                    self.assertEqual(
                        host.refused_parts(error, pull)[0],
                        host.refused_parts(host.Declined("x"), pull)[0],
                    )

    def test_the_finder_reads_a_plain_refused_a_person_reason_and_a_step(self):
        sources = {
            "host": (
                "class Refused(Exception): pass\n"
                "class Unfit(Refused): pass\n"
                "def f():\n"
                "    raise Refused('x')\n"
                "def g():\n"
                "    raise Unfit('y')\n"
            ),
            "autopilot": (
                "def person(do, why): return do\n"
                "SOME_DO = 'x'\n"
                "def h(): return person(SOME_DO, 'why')\n"
            ),
        }
        found = {(m, q, kind, key) for m, q, kind, key, _ in reasons.found(sources)}
        self.assertIn(("host", "f", "refused", "Refused"), found)
        self.assertIn(("host", "g", "refused", "Unfit"), found)
        self.assertIn(("autopilot", "<module>", "do", "SOME_DO"), found)
        self.assertIn(("autopilot", "h", "person", "SOME_DO"), found)


class Case(unittest.TestCase):
    """An item with a state comment, and with an open NexKit pull request when `pull` says so."""

    def setUp(self):
        self.cfg = make_config()

    def item(self, pull=None):
        gh = FakeGitHub()
        gh.add_issue(5)
        if pull:
            gh.add_pull(pull, 5)
            ready_round(gh, self.cfg, pull)
        else:
            self.assertTrue(host.store_created(gh, self.cfg, 5))
        return gh

    def change(self, gh):
        item_state.read(gh, 5)[0]["editors"] = [BOT_LOGIN, "mallory"]

    def each_step(self, make, reply, pull):
        """[(step, result)] of following each step of `reply` on its own item, as `make(pull)`
        builds it again for each."""
        found = []
        for step in reasons.steps(reply):
            gh = make(pull)
            found += reasons.follow(gh, self.cfg, 5, reply, pull, only=step)
        return found

    def assertStarts(self, followed, steps):
        self.assertEqual([step for step, _ in followed], steps)
        for step, decision in followed:
            self.assertEqual(decision["action"], STARTS[step], (step, decision))


class ChangedTests(Case):
    def changed(self, pull):
        gh = self.item(pull)
        self.change(gh)
        return gh

    def refusal(self, pull):
        with self.assertRaises(host.Changed) as caught:
            host.stored(self.changed(pull), self.cfg, 5)
        return caught.exception

    def test_without_a_pull_request_the_commands_and_the_deletion_carry_the_item_on(self):
        reply = host.refused_reason(self.refusal(None))
        self.assertEqual(reasons.steps(reply), ["plan", "go", "delete"])
        followed = self.each_step(self.changed, reply, None)
        self.assertStarts(followed[:2], ["plan", "go"])
        step, found = followed[2]
        self.assertEqual(step, "delete")
        self.assertNotIn(autopilot.CHANGED_DO, found["reason"])
        self.assertNotIn("changed a comment of NexKit's", found["reason"])

    def test_autopilot_names_the_same_step_without_a_pull_request(self):
        gh = self.changed(None)
        waits = autopilot._assess(gh, self.cfg, gh.issue(5), {})
        self.assertIn(autopilot.CHANGED_DO, waits["reason"])
        self.assertEqual(reasons.steps(waits["reason"]), ["plan", "go", "delete"])

    def test_with_a_pull_request_only_the_deletion_is_named(self):
        gh = self.changed(PULL)
        waits = autopilot._assess(gh, self.cfg, gh.issue(5), {5: PULL})
        reply = host.refused_reason(self.refusal(PULL), PULL)
        for text in (reply, waits["reason"]):
            self.assertEqual(reasons.steps(text), ["delete"])
            self.assertEqual(commands(text), [])
            self.assertIn(f"pull request #{PULL}", text)
        found = self.each_step(self.changed, reply, PULL)
        [(_, after)] = found
        self.assertNotIn("changed a comment of NexKit's", after["reason"])

    def test_with_a_pull_request_the_old_steps_meet_the_same_refusal_and_the_new_one_does_not(self):
        for command in ("fix", "review"):
            with self.subTest(command=command):
                gh = self.changed(PULL)
                decision = reasons.play(gh, self.cfg, 5, command, PULL)
                self.assertEqual(decision["action"], "none")
                self.assertIn("changed a comment of NexKit's", decision["reason"])
                reasons.delete_changed(gh, 5, PULL)
                self.assertEqual(reasons.play(gh, self.cfg, 5, command, PULL)["action"], command)

    def test_a_writers_plan_and_go_with_a_pull_request_name_deleting_the_comment(self):
        for command in ("plan", "go"):
            with self.subTest(command=command):
                gh = self.changed(PULL)
                decision = reasons.play(gh, self.cfg, 5, command)
                self.assertEqual(decision["action"], "none")
                reply = decision["reason"]
                self.assertIn("delete", reply)
                self.assertEqual(commands(reply), [])
                self.assertEqual(reasons.steps(reply), ["delete"])


class UnreadTests(Case):
    def reply(self, pull):
        with self.assertRaises(host.Unread) as caught:
            host.decide_all(self.item(pull), None, 5, lambda state: [])
        return host.refused_reason(caught.exception, pull)

    def test_the_command_that_the_reply_names_starts_once_the_configuration_loads(self):
        reply = self.reply(None)
        self.assertEqual(reasons.steps(reply), ["plan", "go"])
        self.assertStarts(self.each_step(self.item, reply, None), ["plan", "go"])

    def test_with_a_pull_request_the_review_that_the_reply_names_starts(self):
        reply = self.reply(PULL)
        self.assertEqual(reasons.steps(reply), ["review"])
        self.assertStarts(self.each_step(self.item, reply, PULL), ["review"])

    def test_github_that_could_not_be_read_is_the_same_cause(self):
        gh = self.item()
        with mock.patch.object(gh, "issue", side_effect=host.GitHubError(502, "Bad Gateway")):
            with self.assertRaises(host.Unread):
                host._pull_item(gh, 5)


class DeclinedTests(Case):
    def reply(self, pull):
        gh = self.item(pull)
        event = host._event("tick", 5, None, "t1", wait="w1.1")
        with mock.patch.object(host.program, "call", return_value={"error": "nope"}):
            with self.assertRaises(host.Declined) as caught:
                host.decide(gh, self.cfg, 5, event)
        return host.refused_reason(caught.exception, pull)

    def test_the_commands_that_the_reply_names_start_without_a_pull_request(self):
        reply = self.reply(None)
        self.assertEqual(reasons.steps(reply), ["plan", "go"])
        self.assertIn("report a NexKit issue", reply)
        self.assertStarts(self.each_step(self.item, reply, None), ["plan", "go"])

    def test_the_commands_that_the_reply_names_start_with_a_pull_request(self):
        reply = self.reply(PULL)
        self.assertEqual(reasons.steps(reply), ["fix", "review"])
        self.assertIn("report a NexKit issue", reply)
        self.assertStarts(self.each_step(self.item, reply, PULL), ["fix", "review"])


class UnfitTests(Case):
    def test_the_reply_says_to_report_an_issue_and_names_no_command(self):
        for pull in (None, PULL):
            with self.subTest(pull=pull):
                with self.assertRaises(host.Unfit) as caught:
                    host.pending_id({}, "runAgent")
                reply = host.refused_reason(caught.exception, pull)
                self.assertIn("report a NexKit issue", reply)
                self.assertEqual(commands(reply), [])
                self.assertEqual(reasons.steps(reply), [])
                gh = self.item(pull)
                self.assertEqual(reasons.follow(gh, self.cfg, 5, reply, pull), [])

    def test_a_state_that_does_not_fit_what_the_host_was_asked_is_one(self):
        gh = FakeGitHub()
        gh.add_issue(5)
        with self.assertRaises(host.Unfit):
            host.first_plan(gh, None, gh.issue(5), {}, {})


class CommandRefusalTests(Case):
    """The reply to a command that started nothing, without a pull request, never names the
    command it replies to."""

    def run_named(self, kind="runAgent", **fields):
        """The action that the engine's `waitFor` names: an agent run, or checks."""
        if kind == "runChecks":
            return {"kind": kind, "id": "a2.1", "changeVersion": "c" * 40, **fields}
        return {"kind": kind, "id": "a1.1", "stage": "plan", "changeVersion": None, **fields}

    def why(self, code, run=None):
        return {"reason": code, **({"waitFor": run} if run else {})}

    def refusal(self, command, why=None, taken=False):
        gh = self.item()
        with mock.patch.object(host, "item_taken", lambda *args: taken):
            return host.command_refusal(gh, self.cfg, 5, command, None, why)

    def test_it_never_names_the_command_that_it_replies_to(self):
        cases = {
            "no reason": None,
            "nothing pending": self.why("wrongState"),
            "a run that is running": self.why("running", self.run_named(started=True)),
            "a run that has not started": self.why("notStarted", self.run_named()),
        }
        for command in ("plan", "go"):
            for label, why in cases.items():
                for taken in (False, True):
                    with self.subTest(command=command, case=label, taken=taken):
                        reply = self.refusal(command, why, taken)
                        self.assertNotIn(command, reasons.steps(reply))

    def test_a_go_with_nothing_pending_names_plan_and_plan_starts(self):
        reply = self.refusal("go", self.why("wrongState"))
        self.assertEqual(reasons.steps(reply), ["plan"])
        self.assertStarts(self.each_step(self.item, reply, None), ["plan"])

    def test_a_plan_with_nothing_pending_says_to_report_an_issue(self):
        for why in (None, self.why("wrongState")):
            reply = self.refusal("plan", why)
            self.assertIn("report a NexKit issue", reply)
            self.assertEqual(reasons.steps(reply), [])

    def test_the_cause_is_in_words_and_never_the_name_of_a_state(self):
        reply = self.refusal("plan", self.why("changeMissing"))
        self.assertIn(host.REFUSAL_WORDS["changeMissing"], reply)

    def test_a_run_that_is_running_is_waited_for(self):
        reply = self.refusal("plan", self.why("running", self.run_named(started=True)))
        self.assertIn("wait for the plan run", reply)
        self.assertIn("is running", reply)

    def test_checks_that_are_running_are_named_as_checks_of_their_commit(self):
        run = self.run_named("runChecks", started=True)
        reply = self.refusal("fix", self.why("running", run))
        self.assertIn("wait for the checks `a2.1` of `ccccccc` to end", reply)

    def test_a_run_that_has_not_started_waits_for_the_sweep_of_autopilot_or_is_reported(self):
        why = self.why("notStarted", self.run_named())
        self.assertIn("autopilot sweep", self.refusal("plan", why, taken=True))
        self.assertNotIn("autopilot sweep", self.refusal("plan", why, taken=False))
        self.assertIn("report a NexKit issue", self.refusal("plan", why, taken=False))

    def test_checks_that_have_not_started_are_no_run_for_the_sweep(self):
        why = self.why("notStarted", self.run_named("runChecks"))
        reply = self.refusal("plan", why, taken=True)
        self.assertNotIn("autopilot sweep", reply)
        self.assertIn("report a NexKit issue", reply)
        gh = self.item(PULL)
        with mock.patch.object(host, "item_taken", lambda *args: True):
            reply = host.command_refusal(gh, self.cfg, 5, "review", PULL, why)
        self.assertNotIn("autopilot sweep", reply)
        self.assertIn("push a commit to pull request #6's branch", reply)
        self.assertEqual(reasons.steps(reply, actions=True), ["review", "push"])

    def test_a_running_plan_on_an_issue_with_a_pull_request_points_to_the_pull_request(self):
        gh = self.item(PULL)
        why = self.why("running", self.run_named("runAgent", stage="fix", started=True))
        for command in ("plan", "go"):
            reply = host.command_refusal(gh, self.cfg, 5, command, PULL, why)
            self.assertIn("then use `/nexkit fix` on pull request #6", reply)
            self.assertNotIn("comment the command again", reply)
        reply = host.command_refusal(gh, self.cfg, 5, "fix", PULL, why)
        self.assertIn("then comment the command again", reply)

    def test_with_a_pull_request_the_reply_names_the_steps_of_the_pull_request(self):
        # A pull request with no run named is one where the engine starts no fix: the reply names
        # the merge, or a push followed by a review. The cases that follow these steps are in
        # tests/test_reasons_command.py.
        gh = self.item(PULL)
        reply = host.command_refusal(gh, self.cfg, 5, "fix", PULL, {"reason": "wrongState"})
        self.assertTrue(reply.startswith(host.DECLINED_MERGE_DO.format(pull=PULL)))
        self.assertEqual(reasons.steps(reply), ["review"])
        self.assertEqual(reasons.steps(reply, actions=True), ["review", "merge", "push"])


# The names that tell a function knows the issue's pull request.
PULL_NAMES = ("pull", "pr", "decision")
# The modules whose refusals of the engine are worded where the pull request is known.
PULL_MODULES = ("report.py", "autopilot.py", "maintain.py")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _own(node):
    """The nodes within `node`, apart from those of the functions and lambdas nested in it."""
    for child in ast.iter_child_nodes(node):
        yield child
        if not isinstance(child, (*FUNCTIONS, ast.Lambda)):
            yield from _own(child)


def _bound(function):
    """The names that `function` binds itself: its arguments and what its body assigns."""
    args = function.args
    given = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    names = {arg.arg for arg in given if arg}
    stored = (n for n in _own(function) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    names |= {n.id for n in stored}
    return names


def _refuses(call):
    func = call.func
    return (isinstance(func, ast.Name) and func.id == "refused_reason") or (
        isinstance(func, ast.Attribute) and func.attr == "refused_reason"
    )


def unpassed(sources):
    """`file:line` of each call of `refused_reason` that gives no pull request, though its own
    function binds `pull`, `pr` or `decision`. `sources` maps a file name to its text. A pull
    request that is `None` is passed too, as a number is: the author chooses."""
    found = []
    for name, text in sources.items():
        for function in ast.walk(ast.parse(text)):
            if not isinstance(function, FUNCTIONS) or not set(PULL_NAMES) & _bound(function):
                continue
            for call in _own(function):
                if isinstance(call, ast.Call) and _refuses(call):
                    if len(call.args) < 2 and not any(k.arg == "pull" for k in call.keywords):
                        found.append(f"{name}:{call.lineno}")
    return sorted(found)


class PullPassedTests(unittest.TestCase):
    def test_a_refusal_where_the_pull_request_is_known_names_its_steps(self):
        root = Path(__file__).resolve().parent.parent / "nexkit"
        sources = {f"nexkit/{name}": (root / name).read_text() for name in PULL_MODULES}
        self.assertEqual(
            unpassed(sources),
            [],
            "these calls of `refused_reason` know the issue's pull request and pass none",
        )

    def test_the_check_reports_a_call_that_passes_no_pull_request(self):
        source = (
            "def bad(pull):\n"
            "    return refused_reason(e)\n"
            "def good(pull):\n"
            "    return host.refused_reason(e, pull)\n"
            "def named(pr):\n"
            "    return host.refused_reason(e, pull=pr)\n"
            "def assigned():\n"
            "    decision = {}\n"
            "    return host.refused_reason(e)\n"
            "def unaware(issue):\n"
            "    return host.refused_reason(e)\n"
            "def outer(issue):\n"
            "    def inner(pull):\n"
            "        return 1\n"
            "    return host.refused_reason(e)\n"
        )
        self.assertEqual(unpassed({"small.py": source}), ["small.py:2", "small.py:9"])


if __name__ == "__main__":
    unittest.main()
