"""The GitHub host keeps no decision of its own: every decision place of `nexkit/` outside the
engine and the protocol is in `ALLOWED`, and the scan of `tests/host_decisions.py` finds each
kind of place on synthetic code."""

import unittest
from collections import Counter

from tests.host_decisions import ALLOWED, problems, scan, sources


class RealCode(unittest.TestCase):
    """The modules of `nexkit/` as they are."""

    def test_every_place_is_allowed(self):
        self.assertEqual(problems(scan(sources())), [])

    def test_every_entry_has_a_count_and_a_reason(self):
        for name, (count, reason) in ALLOWED.items():
            self.assertGreater(count, 0, name)
            self.assertTrue(reason, name)

    def test_the_modules_read_are_those_outside_the_engine_and_the_protocol(self):
        modules = sources()
        for name in ("host", "autopilot", "report", "maintain", "route", "status", "github"):
            self.assertIn(name, modules)
        self.assertFalse([name for name in modules if name.split(".")[0] in ("engine", "protocol")])

    def test_a_new_read_of_rounds_in_host_is_reported_until_the_list_names_it(self):
        modules = sources()
        modules["host"] += (
            "\ndef _peek(gh, cfg, n):\n"
            "    _, doc = stored(gh, cfg, n)\n"
            '    return doc["rounds"]["fix"]\n'
        )
        found = scan(modules)
        out = problems(found)
        self.assertEqual(len(out), 1)
        self.assertIn("host._peek", out[0])
        self.assertEqual(problems(found, {**ALLOWED, "host._peek": (1, "x")}), [])

    def test_an_entry_whose_place_is_gone_or_fewer_fails(self):
        found = scan(sources())
        name = next(name for name, (count, _) in ALLOWED.items() if count >= 2)
        gone = dict(found)
        del gone[name]
        out = problems(gone)
        self.assertEqual(len(out), 1)
        self.assertIn(name, out[0])
        self.assertIn("matches no place", out[0])
        fewer = dict(found)
        fewer[name] -= 1
        out = problems(fewer)
        self.assertEqual(len(out), 1)
        self.assertIn(name, out[0])
        self.assertIn("ALLOWED says", out[0])


def scanned(source):
    """The places that the scan finds in a synthetic module `mod`, as {name: count}."""
    return dict(scan({"mod": source}))


class EnginePolicies(unittest.TestCase):
    def test_an_engine_call_with_empty_policies_in_an_unnamed_function_is_reported(self):
        source = "def bad(gh, cfg):\n    decide(gh, cfg, 1, {}, found_policies={})\n"
        found = scan({"mod": source})
        self.assertEqual(found, Counter({"mod.bad": 1}))
        out = problems(found, allowed={})
        self.assertEqual(len(out), 1)
        self.assertIn("mod.bad", out[0])

    def test_policies_built_from_the_configuration_or_passed_on_are_not_steered(self):
        source = (
            "def ok(gh, cfg, found):\n"
            "    decide(gh, cfg, 1, {}, found_policies=policies(cfg))\n"
            "    decide(gh, cfg, 1, {}, found_policies=found)\n"
            "    decide(gh, cfg, 1, {}, found_policies=None)\n"
            "    decide(gh, cfg, 1, {}, found_policies=parent_policies(cfg))\n"
            "    step(state, event, found)\n"
        )
        self.assertEqual(scanned(source), {})

    def test_policies_built_from_a_changed_config_are_steered(self):
        source = (
            "def bad(gh, cfg):\n    decide(gh, cfg, 1, {}, found_policies=policies(_asked(cfg)))\n"
        )
        self.assertEqual(scanned(source), {"mod.bad": 1})

    def test_split_policies_given_to_a_step_are_steered(self):
        source = (
            "def bad(state, event, found):\n"
            "    step(state, event, _split_policies(gh, number, found, state, filed))\n"
        )
        self.assertEqual(scanned(source), {"mod.bad": 1})

    def test_a_dict_that_sets_auto_resolve_is_steered_only_when_true(self):
        steered = "def bad(cfg):\n    return {**cfg, 'conflicts': {'auto_resolve': True}}\n"
        self.assertEqual(scanned(steered), {"mod.bad": 1})
        config = "def ok(cfg):\n    return {'conflicts': {'auto_resolve': False}}\n"
        self.assertEqual(scanned(config), {})


class DecisionFields(unittest.TestCase):
    def test_reading_pending_is_not_a_place(self):
        self.assertEqual(scanned('def ok(state):\n    return state["pending"]\n'), {})

    def test_comparing_an_issue_state_with_open_is_not_a_place(self):
        self.assertEqual(scanned('def ok(issue):\n    return issue.get("state") == "open"\n'), {})

    def test_comparing_a_stored_state_with_a_state_name_is_a_place(self):
        source = 'def bad(doc):\n    return doc["state"] in ("split", "accepted")\n'
        self.assertEqual(scanned(source), {"mod.bad": 1})
        source = 'def bad(doc):\n    return doc["state"] == "ready"\n'
        self.assertEqual(scanned(source), {"mod.bad": 1})

    def test_a_field_tested_for_presence_is_a_place(self):
        self.assertEqual(
            scanned('def bad(state):\n    return "waitingChange" in state\n'), {"mod.bad": 1}
        )

    def test_writing_a_field_is_not_a_place(self):
        self.assertEqual(scanned('def ok(run, x):\n    run["attention"] = x\n'), {})

    def test_reading_a_field_with_get_is_a_place(self):
        self.assertEqual(scanned('def bad(doc):\n    return doc.get("rounds")\n'), {"mod.bad": 1})

    def test_reading_a_field_to_pick_a_step_is_a_place(self):
        self.assertEqual(
            scanned('def bad(doc):\n    return doc["attention"]["reason"]\n'), {"mod.bad": 1}
        )

    def test_a_nested_function_counts_its_own_places(self):
        source = (
            'def outer(gh):\n    def inner(doc):\n        return doc["rounds"]\n    return inner\n'
        )
        self.assertEqual(scanned(source), {"mod.outer.inner": 1})

    def test_code_outside_a_function_is_counted_as_the_module(self):
        self.assertEqual(scanned('ROUNDS = doc["rounds"]\n'), {"mod.<module>": 1})


class OwnCounts(unittest.TestCase):
    def test_an_augmented_count_is_a_place(self):
        self.assertEqual(scanned('def bad(state):\n    state["auto_fixes"] += 1\n'), {"mod.bad": 1})

    def test_a_count_key_in_a_dict_literal_is_a_place(self):
        self.assertEqual(scanned('def bad():\n    return {"auto_fixes": 0}\n'), {"mod.bad": 1})

    def test_a_counting_helper_is_a_place(self):
        self.assertEqual(
            scanned("def bad(gh):\n    return _updates_used(gh, cfg, d)\n"), {"mod.bad": 1}
        )

    def test_a_count_with_a_get_is_a_place(self):
        self.assertEqual(
            scanned('def bad(run):\n    return run.get("conflicts_started")\n'), {"mod.bad": 1}
        )
