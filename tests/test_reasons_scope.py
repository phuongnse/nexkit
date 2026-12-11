"""Every reason in NexKit belongs to a reason test. `reasons.found()` reports each `person(` call,
each `*_DO` step and each construction of `host.Refused` or one of its subclasses in `nexkit/`.
Each reason test module (tests/test_reasons_*.py, besides this one) defines `covers(site)` for the
sites of `reasons.found()`, as `reasons.keyed` keys them, and checks its own cases against its
scope both ways. This test fails when a site is covered by none of them, so a new reason anywhere
fails until a module covers it with a case, and when a reason test module has no `covers`. It has
no list of modules to skip and none of sites to leave out: a module that is added joins by its
file name.
"""

import importlib
import unittest
from pathlib import Path

from tests import answers, reasons

HERE = Path(__file__).parent
NAMES = sorted(
    path.stem for path in HERE.glob("test_reasons_*.py") if path.stem != Path(__file__).stem
)


def modules(names=None):
    """The reason test modules named `names` (the files tests/test_reasons_*.py besides this one by
    default), imported."""
    return [importlib.import_module(f"tests.{name}") for name in (names or NAMES)]


def uncovered(sources=None, tested=None):
    """The keyed sites of `reasons.found(sources)` that no module of `tested` (the reason test
    modules by default) covers."""
    tested = modules() if tested is None else tested
    return [
        site
        for site in reasons.keyed(reasons.found(sources))
        if not any(module.covers(site) for module in tested)
    ]


# A reason that a new module of `nexkit/` could add, of each kind: a `person(` call, a `*_DO` step
# and a construction of `host.Refused`.
MADE_UP = (
    "from . import autopilot, host\n"
    "NEW_DO = 'do it'\n"
    "def f():\n"
    "    return autopilot.person(NEW_DO, 'why')\n"
    "def g():\n"
    "    raise host.Refused('x')\n"
)


class ScopeTests(unittest.TestCase):
    def test_each_reason_test_module_defines_covers(self):
        self.assertGreaterEqual(len(NAMES), 6)
        for module in modules():
            with self.subTest(module=module.__name__):
                self.assertTrue(callable(getattr(module, "covers", None)), "no covers(site)")

    def test_every_reason_in_nexkit_belongs_to_a_reason_test(self):
        self.assertTrue(reasons.found(), "the finder found no reason in nexkit/")
        self.assertEqual(uncovered(), [])

    def test_a_new_reason_in_another_module_is_covered_by_none(self):
        sources = {**answers.real_sources(), "newmod": MADE_UP}
        self.assertEqual(
            uncovered(sources),
            [
                ("newmod", "<module>", "do", "NEW_DO", 0),
                ("newmod", "f", "person", "NEW_DO", 0),
                ("newmod", "g", "refused", "Refused", 0),
            ],
        )

    def test_a_module_left_out_leaves_its_reasons_uncovered(self):
        from tests import test_reasons_command

        rest = [module for module in modules() if module is not test_reasons_command]
        sites = uncovered(tested=rest)
        self.assertEqual(
            {site[:3] for site in sites},
            {
                ("host", "command_refusal", "person"),
                ("host", "refused_reason", "person"),
            },
        )
        self.assertEqual(len(sites), 5)


if __name__ == "__main__":
    unittest.main()
