import ast
import unittest
from pathlib import Path
from unittest import mock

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

    def test_the_kinds_are_eleven_and_distinct(self):
        self.assertEqual(len(dispatches.KINDS), 11)
        self.assertEqual(len(set(dispatches.KINDS)), 11)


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


class Watch(unittest.TestCase):
    def setUp(self):
        dispatches.forget()
        self.addCleanup(dispatches.forget)
        patch = mock.patch("nexkit.dispatches.time.sleep")
        self.sleep = patch.start()
        self.addCleanup(patch.stop)
        self.gh = FakeGitHub()
        self.gh.dispatch_runs["nexkit.yml"] = "https://github.com/o/r/actions/runs/1"
        self.next_run = 0
        plain = self.gh.dispatch

        def dispatch(workflow, ref, inputs, run_details=False):
            found = plain(workflow, ref, inputs, run_details)
            if found:
                self.next_run += 1
                found = {**found, "workflow_run_id": self.next_run}
                self.gh.runs.setdefault(self.next_run, {"status": "queued"})
            return found

        self.gh.dispatch = dispatch

    def send(self, kind, inputs=None):
        inputs = {"command": "autopilot", "note": ""} if inputs is None else inputs
        return dispatches.send(self.gh, "nexkit.yml", "main", inputs, kind)["run_id"]

    def lose(self, run_id):
        self.gh.runs[run_id] = {"status": "completed", "conclusion": "cancelled"}

    def start(self, run_id):
        self.gh.runs[run_id] = {"status": "completed", "conclusion": "success"}
        self.gh.jobs[run_id] = [{"name": "item", "status": "completed"}]

    def test_a_lost_run_is_sent_once_more_with_the_same_inputs_and_kind(self):
        inputs = {"command": "step", "number": "4", "note": "x", "auto": "1"}
        run = self.send(dispatches.STEP, inputs)
        self.lose(run)
        lines = dispatches.watch(self.gh)
        self.assertEqual([d["inputs"] for d in self.gh.dispatches], [inputs, inputs])
        self.assertEqual({d["workflow"] for d in self.gh.dispatches}, {"nexkit.yml"})
        self.assertEqual({d["ref"] for d in self.gh.dispatches}, {"main"})
        self.assertEqual([e["kind"] for e in dispatches.sent()], [dispatches.STEP] * 2)
        self.assertTrue(any("sent it once more" in line for line in lines))

    def test_a_run_that_lists_a_job_is_not_sent_again(self):
        self.start(self.send(dispatches.SWEEP))
        dispatches.watch(self.gh)
        self.assertEqual(len(self.gh.dispatches), 1)

    def test_a_run_that_lists_a_job_while_still_queued_is_not_sent_again(self):
        run = self.send(dispatches.SWEEP)
        self.gh.jobs[run] = [{"name": "item", "status": "queued"}]
        dispatches.watch(self.gh)
        self.assertEqual(len(self.gh.dispatches), 1)

    def test_a_queued_run_with_no_job_is_left_after_the_last_look(self):
        self.send(dispatches.SWEEP)
        lines = dispatches.watch(self.gh, tries=3, delay=7)
        self.assertEqual(len(self.gh.dispatches), 1)
        self.assertEqual(self.sleep.call_args_list, [mock.call(7), mock.call(7)])
        self.assertEqual(len(lines), 1)
        self.assertIn("has not started", lines[0])

    def test_the_watch_sleeps_between_looks_and_not_after_the_last(self):
        self.send(dispatches.SWEEP)
        dispatches.watch(self.gh, tries=4, delay=1)
        self.assertEqual(self.sleep.call_count, 3)

    def test_the_watch_stops_looking_once_nothing_is_left(self):
        self.start(self.send(dispatches.SWEEP))
        dispatches.watch(self.gh)
        self.sleep.assert_not_called()

    def test_a_sweep_lost_twice_raises_and_names_the_outage(self):
        self.lose(self.send(dispatches.SWEEP))
        again = self.next_run + 1
        self.gh.runs[again] = {"status": "completed", "conclusion": "cancelled"}
        with self.assertRaises(dispatches.Lost) as caught:
            dispatches.watch(self.gh)
        self.assertIn("outage of GitHub Actions", str(caught.exception))
        self.assertEqual(len(self.gh.dispatches), 2)
        self.assertTrue(caught.exception.lines)

    def test_a_waiting_run_lost_twice_raises(self):
        self.lose(self.send(dispatches.WAITING))
        self.gh.runs[2] = {"status": "completed", "conclusion": "cancelled"}
        with self.assertRaises(dispatches.Lost) as caught:
            dispatches.watch(self.gh)
        self.assertIn(dispatches.WAITING, str(caught.exception))

    def test_a_step_lost_twice_calls_the_step_entry_and_raises_nothing(self):
        inputs = {"command": "step", "number": "4", "note": "", "auto": "1"}
        self.lose(self.send(dispatches.STEP, inputs))
        self.gh.runs[2] = {"status": "completed", "conclusion": "cancelled"}
        entry = mock.Mock(return_value="left to a sweep")
        with mock.patch.dict(dispatches.SECOND_LOSS, {dispatches.STEP: entry}):
            lines = dispatches.watch(self.gh)
        entry.assert_called_once()
        args = entry.call_args.args
        self.assertIs(args[0], self.gh)
        self.assertEqual(args[1]["kind"], dispatches.STEP)
        self.assertEqual(args[1]["inputs"], inputs)
        self.assertEqual(args[1]["run_id"], 2)
        self.assertIn("left to a sweep", lines)

    def test_a_kind_outside_the_table_is_never_read(self):
        self.send(dispatches.START)
        self.send(dispatches.ROUND)
        self.assertEqual(dispatches.watch(self.gh), [])
        self.assertEqual(self.gh.calls, [])

    def test_a_dispatch_with_no_run_id_is_skipped(self):
        dispatches.send(self.gh, "other.yml", "main", {}, dispatches.SWEEP)
        self.assertEqual(dispatches.watch(self.gh), [])
        self.assertEqual(self.gh.calls, [])

    def test_a_github_error_while_reading_becomes_a_line_and_sends_nothing(self):
        run = self.send(dispatches.SWEEP)
        del self.gh.runs[run]
        lines = dispatches.watch(self.gh)
        self.assertEqual(len(self.gh.dispatches), 1)
        self.assertEqual(len(lines), 1)
        self.assertIn("Could not read", lines[0])

    def test_a_refused_second_send_becomes_a_line_and_raises_nothing(self):
        self.lose(self.send(dispatches.SWEEP))
        self.gh.dispatch_errors["nexkit.yml"] = GitHubError(500, "down")
        lines = dispatches.watch(self.gh)
        self.assertIn("again", lines[0])

    def test_the_scope_hides_an_outer_record_and_puts_it_back(self):
        self.send(dispatches.SWEEP)
        with dispatches.scope():
            self.assertEqual(dispatches.sent(), [])
            self.send(dispatches.STEP)
            self.assertEqual([e["kind"] for e in dispatches.sent()], [dispatches.STEP])
        self.assertEqual([e["kind"] for e in dispatches.sent()], [dispatches.SWEEP])

    def test_the_scope_puts_the_outer_record_back_after_an_error(self):
        self.send(dispatches.SWEEP)
        with self.assertRaises(RuntimeError), dispatches.scope():
            raise RuntimeError("x")
        self.assertEqual(len(dispatches.sent()), 1)


if __name__ == "__main__":
    unittest.main()
