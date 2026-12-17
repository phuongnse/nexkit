import ast
import unittest
from pathlib import Path

from nexkit import dispatches
from nexkit.github import GitHubError
from tests.support import FakeGitHub

ROOT = Path(__file__).resolve().parent.parent / "nexkit"
# The modules that define the dispatch and the sender itself.
SKIPPED = (("github",), ("dispatches",))


def sources():
    """The text of every module of `nexkit/` that this checks, by module name."""
    found = {}
    for path in sorted(ROOT.rglob("*.py")):
        parts = path.relative_to(ROOT).with_suffix("").parts
        if parts in SKIPPED:
            continue
        if parts[-1] == "__init__" and len(parts) > 1:
            parts = parts[:-1]
        found[".".join(parts)] = path.read_text(encoding="utf-8")
    return found


def holders(modules):
    """The `module.function` holding each `.dispatch(` call of `modules`, nested functions
    counted in the one around them; a call outside any function is `module.<module>`."""
    found = set()

    def visit(name, node, function):
        for child in ast.iter_child_nodes(node):
            inner = function
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and not function:
                inner = child.name
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "dispatch"
            ):
                found.add(f"{name}.{function or '<module>'}")
            visit(name, child, inner)

    for name, text in modules.items():
        visit(name, ast.parse(text), None)
    return found


def bypassing(modules):
    """The functions of `modules` that dispatch with no entry in `OUTSIDE`."""
    return sorted(holders(modules) - set(dispatches.OUTSIDE))


def kinds_named(modules):
    """The values of the `dispatches.<NAME>` kinds that `modules` use."""
    found = set()
    for text in modules.values():
        for node in ast.walk(ast.parse(text)):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "dispatches"
                and node.attr.isupper()
            ):
                found.add(getattr(dispatches, node.attr))
    return found


class EveryDispatchGoesThroughTheSender(unittest.TestCase):
    def test_no_call_of_nexkit_bypasses_the_sender(self):
        self.assertEqual(bypassing(sources()), [])

    def test_a_synthetic_call_that_bypasses_the_sender_is_reported(self):
        source = "def bad(gh):\n    gh.dispatch('w', 'main', {})\n"
        self.assertEqual(bypassing({"mod": source}), ["mod.bad"])
        nested = "def bad(gh):\n    def inner():\n        gh.dispatch('w', 'main', {})\n"
        self.assertEqual(bypassing({"mod": nested}), ["mod.bad"])

    def test_a_call_through_the_sender_is_not_reported(self):
        source = "def good(gh):\n    dispatches.send(gh, 'w', 'main', {}, dispatches.SWEEP)\n"
        self.assertEqual(bypassing({"mod": source}), [])

    def test_an_outside_function_is_not_reported(self):
        source = "def after_merge(gh):\n    gh.dispatch('w', 'main', {})\n"
        self.assertEqual(bypassing({"report": source}), [])

    def test_each_outside_entry_still_holds_a_dispatch_with_a_reason(self):
        held = holders(sources())
        for name, reason in dispatches.OUTSIDE.items():
            self.assertIn(name, held)
            self.assertTrue(reason)

    def test_every_kind_is_named_by_a_call_site(self):
        self.assertEqual(kinds_named(sources()), set(dispatches.KINDS))

    def test_the_kinds_are_ten_and_distinct(self):
        self.assertEqual(len(dispatches.KINDS), 10)
        self.assertEqual(len(set(dispatches.KINDS)), 10)


class Send(unittest.TestCase):
    def setUp(self):
        dispatches.forget()
        self.addCleanup(dispatches.forget)
        self.gh = FakeGitHub()
        self.gh.dispatch_runs["nexkit.yml"] = "https://github.com/o/r/actions/runs/1"

    def test_each_kind_returns_the_run_and_records_it(self):
        for kind in dispatches.KINDS:
            with self.subTest(kind=kind):
                inputs = {"command": "go", "number": "3", "note": kind}
                run = dispatches.send(self.gh, "nexkit.yml", "main", inputs, kind)
                self.assertEqual(run, {"run_id": 1, "url": "https://github.com/o/r/actions/runs/1"})
                self.assertEqual(
                    dispatches.sent()[-1],
                    {
                        "kind": kind,
                        "workflow": "nexkit.yml",
                        "ref": "main",
                        "inputs": inputs,
                        **run,
                    },
                )
                self.assertEqual(self.gh.dispatches[-1]["inputs"], inputs)
        self.assertEqual([entry["kind"] for entry in dispatches.sent()], list(dispatches.KINDS))

    def test_an_unknown_kind_raises_and_sends_nothing(self):
        with self.assertRaises(ValueError):
            dispatches.send(self.gh, "nexkit.yml", "main", {}, "other")
        self.assertEqual(self.gh.dispatches, [])
        self.assertEqual(dispatches.sent(), [])

    def test_a_failed_dispatch_records_nothing(self):
        self.gh.dispatch_errors["nexkit.yml"] = GitHubError(500, "down")
        with self.assertRaises(GitHubError):
            dispatches.send(self.gh, "nexkit.yml", "main", {}, dispatches.SWEEP)
        self.assertEqual(dispatches.sent(), [])

    def test_a_dispatch_with_no_run_details_returns_none_values(self):
        run = dispatches.send(self.gh, "other.yml", "main", {}, dispatches.STEP)
        self.assertEqual(run, {"run_id": None, "url": None})
        self.assertEqual(dispatches.sent()[-1]["run_id"], None)

    def test_the_record_is_a_copy_and_forget_clears_it(self):
        dispatches.send(self.gh, "nexkit.yml", "main", {}, dispatches.SWEEP)
        dispatches.sent().clear()
        self.assertEqual(len(dispatches.sent()), 1)
        dispatches.forget()
        self.assertEqual(dispatches.sent(), [])

    def test_the_record_holds_a_copy_of_the_inputs(self):
        inputs = {"note": "a"}
        dispatches.send(self.gh, "nexkit.yml", "main", inputs, dispatches.SWEEP)
        inputs["note"] = "b"
        self.assertEqual(dispatches.sent()[0]["inputs"], {"note": "a"})


if __name__ == "__main__":
    unittest.main()
