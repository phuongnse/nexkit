"""A fixed sample of the GitHub host's random walks (`tests/host_walk.py`), and a check that it
sees an autopilot that leaves an issue stuck. The script plays longer walks."""

import functools
import unittest
from datetime import timedelta
from unittest import mock

from nexkit import autopilot, github
from tests import host_walk, support

# Walks of the fixed seed 1657, about 30 seconds in the unit tests.
WALKS = 30
SEED = 1657


@functools.cache
def sample():
    return host_walk.sample(WALKS, SEED)


def report(found):
    """The problems of a sample, each with the first walk that broke it."""
    lines = []
    for name, count in found["problems"].most_common():
        info = found["examples"][name]
        where = f"walk {info['walk']} step {info['step']}: {info['text']}"
        lines.append(f"{count} × {name}\n  {where}\n  " + "\n  ".join(info["trail"][-20:]))
    return "\n".join(lines)


class SampleTests(unittest.TestCase):
    def test_no_rule_that_known_does_not_list_breaks(self):
        found = sample()
        self.assertEqual(dict(found["problems"]), {}, report(found))

    def test_every_kind_of_event_and_result_is_played_by_some_walk(self):
        played = sample()["counts"]
        for kind in host_walk.KINDS:
            with self.subTest(kind=kind):
                self.assertGreater(played[kind], 0, f"no walk of the sample played {kind}")

    def test_the_sample_plays_every_walk_it_names(self):
        self.assertEqual(sample()["walks"], WALKS)

    def test_walk_67_of_seed_1657_breaks_no_rule(self):
        # GitHub's rate limit stopped its report with no reset. The clock moves on while the wait
        # passes, so the next stop gets its own reset, which the engine takes.
        rule, _, text, _, _ = host_walk.walk(67, SEED, host_walk.STEPS)
        self.assertIsNone(rule, text)

    def test_a_sweep_that_skips_an_issue_with_no_plan_leaves_it_stuck(self):
        # The rule of "every issue is carried on, or waits for a person", broken in this
        # process: a sweep gives an issue that has no plan yet no step and no person.
        def skipped(gh, cfg, issue, *args, **kwargs):
            return autopilot._step(issue, "waits", "skipped", person=False)

        with mock.patch.object(autopilot, "_first_plan", skipped):
            found = host_walk.sample(5, SEED)
        self.assertGreater(found["problems"]["stuck"], 0, report(found))
        self.assertIn("stuck with nothing running", found["examples"]["stuck"]["text"])


# A story of a lost resume. Walk 0 plays it: the plan's run leads autopilot to start `go`, which
# pauses at the usage limit. GitHub never runs the waiting run for that pause, which the job that
# sent it sends again, and a scheduled run follows. The results are the plan, which is done, and
# the paused `go`.
STORY = ["dispatch-lost:resume", "command-plan", "schedule"]
STORY_RESULTS = ["done", "paused-reset"]
STORY_WALK = 0


def lost_resume(trail):
    return any("GitHub never runs resume" in line for line in trail)


class StoryTests(unittest.TestCase):
    def test_a_scheduled_run_that_resumes_nothing_leaves_a_lost_resume_stuck(self):
        # With no check of what a job sent, the job that sent the waiting run does not send it
        # again. The scheduled run starts no waiting run, so the paused command waits with
        # nothing running.
        with (
            mock.patch("nexkit.dispatches.watch", lambda *args, **kwargs: []),
            mock.patch("nexkit.maintain.check_paused", lambda *args, **kwargs: []),
        ):
            rule, _, text, trail, _ = host_walk.walk(
                STORY_WALK, SEED, 10, kinds=STORY, results=STORY_RESULTS
            )
        self.assertTrue(lost_resume(trail), trail)
        self.assertEqual(rule, "stuck", text)
        self.assertIn("stuck with nothing running:", text)

    def test_the_same_story_breaks_no_rule_when_the_job_sends_the_lost_resume_again(self):
        # The scheduled run starts no waiting run, but the job that sent the lost one did.
        with mock.patch("nexkit.maintain.check_paused", lambda *args, **kwargs: []):
            rule, _, text, trail, _ = host_walk.walk(
                STORY_WALK, SEED, 10, kinds=STORY, results=STORY_RESULTS
            )
        self.assertTrue(lost_resume(trail), trail)
        self.assertIsNone(rule, text)

    def test_the_same_story_breaks_no_rule_when_the_scheduled_run_resumes_the_command(self):
        rule, _, text, trail, _ = host_walk.walk(
            STORY_WALK, SEED, 10, kinds=STORY, results=STORY_RESULTS
        )
        self.assertTrue(lost_resume(trail), trail)
        self.assertIsNone(rule, text)


# A story of a refused `go`. A hold label keeps autopilot off issue 5, so a writer's plan on issue 5
# that the agent blocks is not planned again, and the item is left `failed`. A writer's `/nexkit go`
# on issue 5 is then refused. Its patched reply names `/nexkit go`, which starts nothing; the real
# reply is the wait of the `blocked` attention, which names `/nexkit plan <changes>`. The walk
# follows `plan`, which starts the plan again.
REFUSAL_STORY = ["hold-add:5", "command-plan:5", "command-go:5"]
REFUSAL_RESULTS = ["blocked:5"]
REFUSAL_WALK = 0
# A story whose refused command gets a reply that names a step the walk can play: `go` opens a
# pull request, and route then answers `/nexkit plan` with the step `/nexkit fix` on that pull
# request. The reply is route's own, not `host.command_refusal`, so the story takes no patch.
REPLY_STORY = ["command-go:5", "command-plan:5"]
REPLY_RESULTS = ["findings:5"]


def named_go(*args, **kwargs):
    """A reply to a refused `/nexkit go` that names the command: the step that starts nothing."""
    return autopilot.person("comment `/nexkit go` on the issue", "the round stopped")


class RefusalStoryTests(unittest.TestCase):
    def test_a_reply_that_names_a_command_the_engine_refuses_breaks_the_step_rule(self):
        with mock.patch("nexkit.host.command_refusal", named_go):
            rule, _, text, trail, _ = host_walk.walk(
                REFUSAL_WALK,
                SEED,
                10,
                kinds=REFUSAL_STORY,
                results=REFUSAL_RESULTS,
                follows={"replies": 1},
            )
        self.assertIn("command /nexkit go on #5: none", trail)
        self.assertEqual(rule, "step", text)
        self.assertIn("/nexkit go", text)

    def test_the_same_story_breaks_no_rule_when_the_reply_is_the_real_one(self):
        rule, _, text, trail, _ = host_walk.walk(
            REFUSAL_WALK,
            SEED,
            10,
            kinds=REFUSAL_STORY,
            results=REFUSAL_RESULTS,
            follows={"replies": 1},
        )
        self.assertIn("command /nexkit go on #5: none", trail, trail)
        # The real reply names `/nexkit plan`, which the walk follows, and which starts a plan.
        followed = [line.strip() for line in trail if "follow #5:" in line]
        self.assertEqual(followed, ["follow #5: plan"], trail)
        self.assertIsNone(rule, text)

    def test_a_real_reply_that_names_a_step_is_followed_and_breaks_no_rule(self):
        rule, _, text, trail, _ = host_walk.walk(
            REFUSAL_WALK,
            SEED,
            10,
            kinds=REPLY_STORY,
            results=REPLY_RESULTS,
            follows={"replies": 1},
        )
        self.assertIn("command /nexkit plan on #5: none", trail, trail)
        followed = [line.strip() for line in trail if line.strip().startswith("follow #5:")]
        self.assertTrue(followed, trail)
        self.assertIsNone(rule, text)


# A story of a writer's approval. Walk 0 plays it: a writer's plan on issue 5 is done, autopilot
# starts `go`, whose review could not verify the plan's criterion, and the pull request waits for a
# person. The writer then approves it, and the approval's `step` run is the one GitHub stops. The
# stopped action waits for the reset, runs once more and merges the pull request.
APPROVAL_RESULTS = ["done:5", "unverified:5"]
APPROVAL_WALK = 0


def person_lines(trail, name):
    """The trail's lines of the person's actions `name`, `approve` or `confirm`."""
    return [line for line in trail if line.startswith(f"{name} #")]


class ApprovalStoryTests(unittest.TestCase):
    def play(self, *events):
        return host_walk.walk(
            APPROVAL_WALK, SEED, 10, kinds=["command-plan:5", *events], results=APPROVAL_RESULTS
        )

    def test_a_rate_limit_that_stops_an_approvals_step_run_waits_and_merges_the_pull_request(self):
        rule, _, text, trail, counts = self.play("approve:5:rate-limit")
        self.assertIn("  result of go #5: unverified", trail)
        self.assertEqual(
            person_lines(trail, "approve"), ["approve #7 of #5: rate-limit stop, #7 merged"]
        )
        self.assertEqual((counts["approve"], counts["stopped-approval"]), (1, 1))
        self.assertEqual(counts["unverified"], 1)
        self.assertIsNone(rule, text)

    def test_a_server_error_stops_the_same_run_the_same_way(self):
        _, _, _, trail, counts = self.play("approve:5:server-error")
        self.assertEqual(
            person_lines(trail, "approve"), ["approve #7 of #5: server-error stop, #7 merged"]
        )
        self.assertEqual(counts["stopped-approval"], 1)

    def test_the_same_story_with_no_stop_merges_the_pull_request(self):
        rule, _, text, trail, counts = self.play("approve:5")
        self.assertEqual(person_lines(trail, "approve"), ["approve #7 of #5: no stop, #7 merged"])
        self.assertEqual((counts["approve"], counts["stopped-approval"]), (1, 0))
        self.assertIsNone(rule, text)

    def test_a_writers_tick_of_the_unverified_criterion_merges_the_pull_request(self):
        rule, _, text, trail, counts = self.play("confirm:5")
        self.assertEqual(person_lines(trail, "confirm"), ["confirm #7 of #5: no stop, #7 merged"])
        self.assertEqual(counts["confirm"], 1)
        self.assertEqual(sum(counts[kind] for kind in host_walk.STOPS), 0)
        self.assertIsNone(rule, text)

    def test_a_stop_of_the_edit_or_of_the_confirmations_step_run_waits_and_merges_it(self):
        for event, stop in (
            ("confirm:5:edit", "stopped-plan-edit"),
            ("confirm:5:step", "stopped-confirmation"),
            ("confirm:5:step:server-error", "stopped-confirmation"),
        ):
            with self.subTest(event=event):
                rule, _, text, trail, counts = self.play(event)
                [line] = person_lines(trail, "confirm")
                self.assertTrue(line.endswith("stop, #7 merged"), trail)
                self.assertEqual([kind for kind in host_walk.STOPS if counts[kind]], [stop], counts)
                self.assertIsNone(rule, text)

    def test_a_stop_that_is_never_reached_is_not_counted(self):
        # An approval of a pull request whose review found problems sends no `step` run, so GitHub
        # has no run to stop.
        _, _, _, trail, counts = host_walk.walk(
            APPROVAL_WALK,
            SEED,
            10,
            kinds=["command-plan:5", "approve:5:rate-limit"],
            results=["done:5", "findings:5"],
        )
        self.assertEqual(
            person_lines(trail, "approve"), ["approve #7 of #5: stop not reached, #7 open"]
        )
        self.assertEqual((counts["approve"], counts["stopped-approval"]), (1, 0))

    def test_a_story_names_its_action_and_its_stop(self):
        one = host_walk.Walk(self, 0, SEED)
        self.assertEqual(one.story_of("approve", "5"), (5, None, None))
        self.assertEqual(one.story_of("approve", "5:server-error"), (5, "step", "server-error"))
        self.assertEqual(one.story_of("confirm", "5:edit"), (5, "edit", "rate-limit"))
        self.assertEqual(one.story_of("confirm", "5:server-error"), (5, "step", "server-error"))
        self.assertEqual(
            one.story_of("confirm", "5:edit:server-error"), (5, "edit", "server-error")
        )
        for name, target in (("approve", "5:edit"), ("confirm", "x"), ("confirm", "5:soon")):
            with self.subTest(target=target), self.assertRaises(ValueError):
                one.story_of(name, target)

    def test_a_walk_with_no_person_acting_plays_no_person_action(self):
        _, _, _, trail, counts = host_walk.walk(3, SEED, 12, kinds=["sweep", "command-plan:5"])
        self.assertEqual(person_lines(trail, "approve") + person_lines(trail, "confirm"), [])
        self.assertEqual((counts["approve"], counts["confirm"]), (0, 0))


class WalkerTests(unittest.TestCase):
    def test_a_walks_clock_starts_fixed_and_moves_on_when_later_lets_time_pass(self):
        with support.frozen_clock(host_walk.CLOCK, host_walk.__name__):
            one = host_walk.Walk(self, 0, SEED)
            before = github._now()
            self.assertEqual(before, host_walk.CLOCK)
            one.pipe.later(timedelta(minutes=5))
            self.assertGreater(github._now(), before)

    def test_a_walk_plays_the_same_events_for_the_same_seed_and_walk(self):
        first, second = host_walk.walk(3, SEED, 12), host_walk.walk(3, SEED, 12)
        self.assertEqual(first[3], second[3])
        self.assertEqual(first[4], second[4])
        self.assertNotEqual(first[3], host_walk.walk(4, SEED, 12)[3])

    def test_each_rule_the_walker_names_is_known_to_the_rules_table(self):
        for rule in host_walk.PREFIXES.values():
            self.assertIn(rule, host_walk.RULES)
        for rule, seed, _ in host_walk.KNOWN:
            self.assertIn(rule, host_walk.RULES)
            self.assertIsInstance(seed, int)

    def test_each_listed_walk_still_breaks_its_rule(self):
        # Once the bug is fixed, the walk breaks nothing: its entry goes with the fix.
        for (rule, seed, w), why in host_walk.KNOWN.items():
            with self.subTest(rule=rule, seed=seed, walk=w):
                found = host_walk.walk(w, seed, host_walk.STEPS)
                self.assertEqual(found[0], rule, why)

    def test_a_failed_assertion_is_named_by_the_rule_in_its_message(self):
        for prefix, rule in host_walk.PREFIXES.items():
            found = AssertionError(f"False is not true : {prefix} #5 waits: skipped")
            self.assertEqual(host_walk.rule_of(found), rule)
        self.assertEqual(host_walk.rule_of(AssertionError("a loop: []")), "loop")
        self.assertEqual(host_walk.rule_of(host_walk.Loop("many")), "loop")
        found = host_walk.Step("step: `/nexkit go` starts nothing")
        self.assertEqual(host_walk.rule_of(found), "step")
        self.assertEqual(host_walk.rule_of(KeyError("x")), "crash")

    def broke(self, walks, known):
        """What `main` exits with when every walk ends in a `crash`, which `known` lists or not."""
        ended = ("crash", 3, "Moved: x", ["step 1: sweep"], host_walk.collections.Counter())
        with (
            mock.patch.object(host_walk, "walk", return_value=ended),
            mock.patch.dict(host_walk.KNOWN, known, clear=True),
            mock.patch("sys.stdout", new=host_walk.io.StringIO()) as out,
        ):
            code = host_walk.main(walks)
        return code, out.getvalue()

    def test_the_sample_takes_a_rules_example_only_from_a_walk_that_known_does_not_list(self):
        def ended(w, seed, steps, show):
            return ("step", 2, f"Step: {w}", [f"walk {w}"], host_walk.collections.Counter())

        with (
            mock.patch.object(host_walk, "walk", side_effect=ended),
            mock.patch.dict(host_walk.KNOWN, {("step", 5, 0): "#1"}, clear=True),
        ):
            info = host_walk.sample(2, seed=5)
        self.assertEqual(info["examples"]["step"]["walk"], 1)
        self.assertEqual((info["problems"]["step"], info["known"]["step"]), (1, 1))

    def test_main_exits_one_and_prints_an_example_for_a_rule_that_known_does_not_list(self):
        code, out = self.broke(["--walks", "2", "--seed", "5"], {})
        self.assertEqual(code, 1)
        self.assertIn("2 × crash", out)
        self.assertIn("--walk 0 --seed 5 --steps 30, step 3", out)
        self.assertIn("step 1: sweep", out)

    def test_main_exits_zero_for_a_rule_that_known_lists(self):
        known = {("crash", 5, 0): "#1", ("crash", 5, 1): "#1"}
        code, out = self.broke(["--walks", "2", "--seed", "5"], known)
        self.assertEqual(code, 0)
        self.assertIn("listed: 2 × crash", out)
        code, _ = self.broke(["--walk", "0", "--seed", "5"], known)
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
