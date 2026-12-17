"""A fixed sample of the GitHub host's random walks (`tests/host_walk.py`), and a check that it
sees an autopilot that leaves an issue stuck. The script plays longer walks."""

import functools
import unittest
from unittest import mock

from nexkit import autopilot
from tests import host_walk

# Walks of the fixed seed 1657, about 25 seconds.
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

    def test_a_sweep_that_skips_an_issue_with_no_plan_leaves_it_stuck(self):
        # The rule of "every issue is carried on, or waits for a person", broken in this
        # process: a sweep gives an issue that has no plan yet no step and no person.
        def skipped(gh, cfg, issue, *args, **kwargs):
            return autopilot._step(issue, "waits", "skipped", person=False)

        with mock.patch.object(autopilot, "_first_plan", skipped):
            found = host_walk.sample(5, SEED)
        self.assertGreater(found["problems"]["stuck"], 0, report(found))
        self.assertIn("stuck with nothing running", found["examples"]["stuck"]["text"])


class WalkerTests(unittest.TestCase):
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
