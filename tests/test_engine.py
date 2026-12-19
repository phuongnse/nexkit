"""`nexkit-engine`: its program, its refusals and its purity (docs/engine.md#the-engine).

The engine's rules are played by tests/test_conformance.py, which also sends every request of
its cases to the program twice and checks that both answers are the same."""

import ast
import io
import itertools
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import nexkit
from nexkit import engine, protocol
from nexkit.engine import cli, machine
from nexkit.engine.common import BUDGETS, ROUND
from nexkit.protocol import size
from tests.test_conformance import AGENT, event_of, run_program, start_of
from tests.test_conformance import kinds as protocol_kinds
from tests.test_serve import send, server

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = protocol.ROOT / "examples"
# What each module of the engine may import, and the modules of NexKit those import in turn,
# with relative imports resolved. Nothing here reads the network or the clock: `machine` and the
# modules of its rules (`common`, `plumbing`, `events`, `plans`, `rounds`, `accepts` and
# `again`), `nexkit.textutil`, `nexkit.protocol.keys` and `nexkit.protocol.stages` read nothing,
# `prompt` reads only its own templates and `nexkit.protocol` only its own schemas, which ship
# inside the `nexkit` package,
# `nexkit.engine.cli` reads only standard input, and `nexkit.engine.serve`, the program around
# the engine as `cli` is, only the requests that come to its socket. Nothing imports either of
# those two but `cli`. Any other import fails the test. `common` and `plumbing` also read
# `datetime`, whose `fromisoformat` and `timedelta` are pure: `impurities` fails the calls that
# read the clock.
ALLOWED = {
    "nexkit": set(),
    "nexkit.engine.machine": {
        "__future__",
        "copy",
        "nexkit.engine.accepts",
        "nexkit.engine.again",
        "nexkit.engine.common",
        "nexkit.engine.events",
        "nexkit.engine.plans",
        "nexkit.engine.plumbing",
        "nexkit.engine.rounds",
        "nexkit.protocol.size",
    },
    "nexkit.engine.common": {"__future__", "datetime", "nexkit.protocol.size"},
    "nexkit.engine.plumbing": {
        "__future__",
        "copy",
        "datetime",
        "nexkit.engine.common",
        "nexkit.protocol.size",
        "nexkit.protocol.stages",
        "nexkit.textutil",
    },
    "nexkit.engine.events": {
        "__future__",
        "nexkit.engine.common",
        "nexkit.protocol.size",
        "nexkit.protocol.stages",
    },
    "nexkit.engine.plans": {
        "__future__",
        "nexkit.engine.common",
        "nexkit.protocol.size",
        "nexkit.schema",
    },
    "nexkit.engine.rounds": {
        "__future__",
        "nexkit.engine.common",
        "nexkit.protocol.size",
        "nexkit.protocol.stages",
        "nexkit.schema",
        "nexkit.textutil",
    },
    "nexkit.engine.accepts": {"__future__", "nexkit.engine.common"},
    "nexkit.engine.again": {"__future__", "nexkit.engine.common", "nexkit.protocol.stages"},
    "nexkit.protocol.size": {"__future__", "hashlib", "json"},
    "nexkit.engine": {
        "__future__",
        "json",
        "re",
        "nexkit",
        "nexkit.protocol",
        "nexkit.engine.machine",
        "nexkit.engine.prompt",
        "nexkit.engine.sweep",
    },
    "nexkit.engine.sweep": {"__future__", "nexkit.engine.machine"},
    "nexkit.engine.__main__": {"nexkit.engine.cli"},
    # `importlib` only for `importlib.resources`, to read the prompts' own templates, which
    # ship inside the package as the schemas do; `nexkit.protocol` for the checklist stages;
    # `hashlib` to name the files of whole texts, so two ids never share one.
    "nexkit.engine.prompt": {
        "__future__",
        "functools",
        "hashlib",
        "importlib",
        "re",
        "string",
        "nexkit.protocol",
        "nexkit.protocol.keys",
        "nexkit.protocol.stages",
        "nexkit.textutil",
    },
    # Shared with the host, so outside the engine; as pure as the engine's own modules.
    "nexkit.textutil": {"__future__", "re"},
    "nexkit.protocol.keys": {"__future__", "re"},
    "nexkit.protocol.stages": {"__future__", "re"},
    "nexkit.engine.cli": {"__future__", "sys", "nexkit.engine", "nexkit.engine.serve"},
    "nexkit.engine.serve": {
        "__future__",
        "argparse",
        "signal",
        "socket",
        "sys",
        "traceback",
        "http.server",
        "nexkit.engine",
    },
    "nexkit.schema": {"__future__", "string"},
    "nexkit.protocol": {"__future__", "functools", "json", "pathlib", "nexkit.schema"},
}
# Built-ins that read or run something.
IMPURE_CALLS = {"open", "input", "exec", "eval", "compile", "__import__", "breakpoint"}
# The calls that read the clock, by the name they are called with, whatever they are called on.
CLOCK_CALLS = {
    "now",
    "today",
    "utcnow",
    "fromtimestamp",
    "utcfromtimestamp",
    "time",
    "time_ns",
    "monotonic",
    "monotonic_ns",
    "perf_counter",
    "perf_counter_ns",
    "process_time",
    "localtime",
    "gmtime",
    "ctime",
    "mktime",
}
# The calls that read the machine's time zone when they get no argument.
ZONE_CALLS = {"astimezone", "timestamp"}


def created():
    return json.loads((EXAMPLES / "events" / "created.json").read_text())


def request(**fields):
    return {"protocol": 1, "state": None, "event": created(), "policies": {}, **fields}


def source_of(module):
    path = ROOT / Path(*module.split("."))
    return (path / "__init__.py" if path.is_dir() else path.with_suffix(".py")).read_text()


def imports(module, source):
    """The modules `source`, the code of `module`, imports, with relative imports resolved."""
    package = module if (ROOT / Path(*module.split("."))).is_dir() else module.rpartition(".")[0]
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                base = f"{parent}.{base}".rstrip(".")
            for alias in node.names:
                name = f"{base}.{alias.name}"
                path = ROOT / Path(*name.split("."))
                is_module = path.with_suffix(".py").exists() or path.is_dir()
                found.add(name if is_module else base)
    return found


def impurities(module, source=None):
    """What `module` imports beyond `ALLOWED`, and the same for each NexKit module it imports."""
    source = source_of(module) if source is None else source
    found = []
    for name in sorted(imports(module, source)):
        if name not in ALLOWED.get(module, set()):
            found.append(f"{module} imports {name}")
        elif name.startswith("nexkit") and name != module:
            found += impurities(name)
    calls = {
        node.func.id
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    found += [f"{module} calls {name}" for name in sorted(calls & IMPURE_CALLS)]
    clock = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        bare = isinstance(node.func, ast.Attribute) and not node.args and not node.keywords
        if name in CLOCK_CALLS or (name in ZONE_CALLS and bare):
            clock.add(name)
    found += [f"{module} reads the clock with {name}" for name in sorted(clock)]
    return found


def round_count_edits(source):
    """Where `source` ends `rounds.automatic`, `rounds.toCount` or `rounds.conflictRound`, or
    changes a budget of `BUDGETS`, as `(function, line, what)`: a `pop` of a marker, a `del` of
    its key, or an assignment to "counted", or to another budget ("conflicts", "updates") of the
    item's `rounds`, which `observed["conflicts"] = False` is not."""
    found = []
    markers = ("automatic", "toCount", "conflictRound")

    def key(node):
        return isinstance(node, ast.Subscript) and getattr(node.slice, "value", None)

    def of_rounds(node):
        """Whether the subscript `node` is of `rounds` or of `self.s["rounds"]`."""
        value = node.value
        return (isinstance(value, ast.Name) and value.id == "rounds") or (
            isinstance(value, ast.Subscript) and key(value) == "rounds"
        )

    def visit(node, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "pop"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value in markers
        ):
            found.append((function, node.lineno, f"pops {node.args[0].value}"))
        if isinstance(node, ast.Delete):
            for target in node.targets:
                if key(target) in markers:
                    found.append((function, node.lineno, f"deletes {key(target)}"))
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, (ast.AugAssign, ast.AnnAssign))
            else []
        )
        for target in targets:
            if key(target) in BUDGETS and (key(target) == "counted" or of_rounds(target)):
                found.append((function, node.lineno, f"sets {key(target)} ({type(node).__name__})"))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(ast.parse(source), None)
    return found


class RoundCountTest(unittest.TestCase):
    def test_only_end_round_ends_a_round_or_changes_its_count(self):
        # An automatic fix round or a conflict round ends, and is counted or not, in
        # `end_round` alone (docs/engine-rounds.md). `issue_fix` only marks the round
        # `toCount`, and a conflict round is marked `conflictRound`.
        found = []
        for path in sorted((ROOT / "nexkit" / "engine").glob("*.py")):
            for function, line, what in round_count_edits(path.read_text()):
                if function != "end_round":
                    found.append(f"{path.name}:{line} {function} {what}")
        self.assertEqual(found, [])

    def test_the_check_finds_each_way_to_end_a_round(self):
        source = "\n".join(
            [
                "def a(self):",
                '    self.s["rounds"].pop("automatic", None)',
                "def b(self):",
                '    del rounds["automatic"]',
                "def c(self):",
                '    rounds["counted"] -= 1',
                "def d(self):",
                '    rounds["counted"] = 0',
                "def e(self):",
                '    self.s["rounds"].pop("toCount", None)',
                "def f(self):",
                '    del rounds["toCount"]',
                "def g(self):",
                '    self.s["rounds"].pop("conflictRound", None)',
                "def h(self):",
                '    del rounds["conflictRound"]',
                "def i(self):",
                '    rounds["conflicts"] += 1',
                "def j(self):",
                '    self.s["rounds"]["conflicts"] = 0',
                "def k(self):",
                '    observed["conflicts"] = False',
                "def l(self):",
                '    rounds["updates"] = rounds.get("updates", 0) + 1',
                "def m(self):",
                '    used["updates"] = 0',
            ]
        )
        self.assertEqual(
            [function for function, _, _ in round_count_edits(source)],
            ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "l"],
        )


NO_AGENT = (
    "An update runs no agent: it never starts again, waits to run again or ends with the "
    "result of an agent."
)
NO_REQUIREMENTS = (
    "Only a fix round that carries a change of requirements ends as `noChangeAsked`, and "
    "that is a person's round (`carry_requirements`): it counts no automatic round or "
    "conflict round."
)
NO_UPDATE = "Only the result of an update has `change: null`."


class BudgetTest(unittest.TestCase):
    """Every budget of `BUDGETS`, with every way that a round can end without running, counts
    nothing (docs/engine-rounds.md). `RoundCountTest` keeps the count in `end_round`; this test
    plays what `end_round` is called with."""

    FAIL = {
        "checks": [
            {
                "name": "test",
                "passed": False,
                "skipped": False,
                "signature": "fail test_x",
                "knownBaseFailure": False,
            }
        ]
    }
    RESET = "2026-11-23T16:00:00Z"
    # The policies a round keeps, with the checks that fail leading straight to a fix round.
    STORED = {
        "planApproval": "person",
        "reviewAfterFailingChecks": "onlyAfterPassing",
        "accept": "person",
        "fixRounds": 3,
        "whenRoundsRunOut": "person",
        "conflicts": "resolve",
        "conflictRounds": 3,
        "splits": False,
    }
    CONFLICT = {"kind": "changeObserved", "conflicts": True}
    REPLACED = {
        "kind": "actionFinished",
        "action": "replaceChange",
        "result": {"change": {"id": "308", "version": "v2"}, "refused": None},
    }
    # What each start provides: `any` work of a round that can be lost, cancelled or stopped,
    # `agent` an agent run, `fix` a fix run and `update` a branch update.
    STARTS = {
        "counted": {
            "fix round after failing checks": {
                "example": "checking",
                "counted": 1,
                "policies": {},
                "events": [
                    {"kind": "actionFinished", "action": "runChecks", "result": FAIL},
                ],
                "work": "runAgent",
                "marker": "toCount",
                "provides": {"any", "agent", "fix"},
            }
        },
        "conflicts": {
            "conflict round under resolve": {
                "example": "ready",
                "policies": {"conflicts": "resolve"},
                "events": [CONFLICT],
                "work": "runAgent",
                "marker": "conflictRound",
                "provides": {"any", "agent", "fix"},
            },
            "implement run under redo": {
                "example": "ready",
                "policies": {"conflicts": "redo"},
                "events": [CONFLICT, REPLACED],
                "work": "runAgent",
                "marker": "conflictRound",
                "provides": {"any", "agent"},
            },
            "replace under redo": {
                "example": "ready",
                "policies": {"conflicts": "redo"},
                "events": [CONFLICT],
                "work": "replaceChange",
                "marker": "conflictRound",
                "provides": {"any"},
            },
        },
        "updates": {
            "update of a branch behind": {
                "example": "accepting",
                "policies": {"conflicts": "resolve"},
                "events": [
                    {"kind": "tick", "wait": "w7.1"},
                    {
                        "kind": "actionFinished",
                        "action": "accept",
                        "result": {"accepted": False, "refusal": "behind", "text": "Behind."},
                    },
                ],
                "work": "updateChange",
                "marker": None,
                "provides": {"any", "update"},
            }
        },
    }
    LIMIT = {"message": "A limit.", "reset": RESET}
    # Each way a round ends without running: the policies it needs, its events (`$work` is the
    # start's work) and what the start must provide.
    ENDINGS = {
        "lostOutage": ("any", {"lostWaits": []}, [{"kind": "actionLost", "action": "$work"}]),
        "lostRestart": ("agent", {"lostWaits": [0]}, [{"kind": "actionLost", "action": "$work"}]),
        "lostLimit": (
            "any",
            {},
            [{"kind": "actionLost", "action": "$work", "limit": {"reset": RESET}}],
        ),
        "push": ("any", {}, [{"kind": "changeObserved", "version": "v9"}]),
        "drop": ("any", {}, [{"kind": "dropRequested"}]),
        "stopped": ("any", {}, [{"kind": "stopped"}]),
        "request": (
            "fix",
            {"retryWaits": [15]},
            [
                {"kind": "actionFinished", "action": "$work", "result": "@transient"},
                {"kind": "requested", "what": "fix"},
            ],
        ),
        "transient": (
            "agent",
            {"retryWaits": [15]},
            [{"kind": "actionFinished", "action": "$work", "result": "@transient"}],
        ),
        # The last wait of `retryWaits` ends at once, so the second stop is the one after it.
        "transientLast": (
            "agent",
            {"retryWaits": [0]},
            [
                {"kind": "actionFinished", "action": "$work", "result": "@transient"},
                {"kind": "actionFinished", "action": "$work", "result": "@transient"},
            ],
        ),
        "setup": (
            "agent",
            {"retryWaits": [15]},
            [{"kind": "actionFinished", "action": "$work", "result": "@setup"}],
        ),
        "limitReset": (
            "agent",
            {},
            [
                {
                    "kind": "actionFinished",
                    "action": "$work",
                    "result": {**AGENT, "output": None, "limit": LIMIT},
                }
            ],
        ),
        "limitNoReset": (
            "agent",
            {},
            [
                {
                    "kind": "actionFinished",
                    "action": "$work",
                    "result": {
                        **AGENT,
                        "output": None,
                        "limit": {"message": "A limit.", "reset": None},
                    },
                }
            ],
        ),
        "notRun": (
            "agent",
            {},
            [{"kind": "actionFinished", "action": "$work", "result": "@notrun"}],
        ),
        "upToDate": (
            "fix",
            {},
            [{"kind": "actionFinished", "action": "$work", "result": "@uptodate"}],
        ),
        "noChangeAsked": (
            "requirements",
            {},
            [{"kind": "actionFinished", "action": "$work", "result": "@nochange"}],
        ),
        "untrusted": (
            "agent",
            {},
            [{"kind": "actionFinished", "action": "$work", "result": "@untrusted"}],
        ),
        "stoppedWhileWaiting": (
            "agent",
            {"retryWaits": [15]},
            [
                {"kind": "actionFinished", "action": "$work", "result": "@transient"},
                {"kind": "stopped"},
            ],
        ),
        "pushWhileWaiting": (
            "agent",
            {"retryWaits": [15]},
            [
                {"kind": "actionFinished", "action": "$work", "result": "@transient"},
                {"kind": "changeObserved", "version": "v9"},
            ],
        ),
        "refused": (
            "update",
            {},
            [
                {
                    "kind": "actionFinished",
                    "action": "$work",
                    "result": {"change": None, "refused": "The branch was not updated."},
                }
            ],
        ),
    }
    # A pair that no start of the budget can play, with its reason.
    NOT_APPLICABLE = {
        **{
            ("updates", ending): NO_AGENT
            for ending in (
                "lostRestart",
                "request",
                "transient",
                "transientLast",
                "setup",
                "limitReset",
                "limitNoReset",
                "notRun",
                "upToDate",
                "noChangeAsked",
                "untrusted",
                "stoppedWhileWaiting",
                "pushWhileWaiting",
            )
        },
        ("counted", "noChangeAsked"): NO_REQUIREMENTS,
        ("conflicts", "noChangeAsked"): NO_REQUIREMENTS,
        ("counted", "refused"): NO_UPDATE,
        ("conflicts", "refused"): NO_UPDATE,
    }
    # Each flag of an agent result that stops a run without a result, with the ending that plays it.
    UNCOUNTED_FLAGS = {
        "limit": "limitReset",
        "transient": "transient",
        "untrusted": "untrusted",
        "upToDate": "upToDate",
        "notRun": "notRun",
        "setup": "setup",
        "noChangeAsked": "noChangeAsked",
    }
    # An agent that stopped by itself with a result: the round was judged or taken as one that ran
    # (docs/engine-rounds.md), so it counts.
    COUNTED_STOPS = {"error", "noResult", "timedOut"}
    # What an agent result holds besides: no stop of its own.
    NOT_A_STOP = {"output", "tokens", "session", "changeVersion", "seconds"}
    # The events that end work of a round that is pending or waits to run again, with the ending
    # that plays them.
    ENDING_EVENTS = {
        "actionFinished": "notRun",
        "actionLost": "lostOutage",
        "stopped": "stopped",
        "changeObserved": "push",
        "requested": "request",
        "dropRequested": "drop",
    }
    # The endings after which the round waits to run again, with its marker.
    KEEPS = {"lostRestart", "lostLimit", "transient", "setup", "limitReset"}
    NO_ENDING = {
        "actionStarted": "It marks a run begun and moves nothing.",
        "tick": "It ends a wait and runs the work again: the round goes on.",
        "held": "It sets the hold and moves nothing.",
        "released": "It ends the hold and starts the work held back: the round goes on.",
        "blockerClosed": "It ends a wait for a blocker and resumes, or plans an item that failed.",
        "commented": "It records a change of requirements, which starts a round only from a state "
        "that rests (`resting`), with no run pending.",
        "textChanged": "It acts as a comment does.",
        "created": "An item has one, and a second changes nothing.",
        "planApproved": "It acts only in `awaitingApproval`, which has no round's work.",
        "answered": "It acts only in `awaitingApproval`, which has no round's work.",
        "changesRequested": "It acts only in `ready`, which has no round's work pending.",
        "changeApproved": "It acts only in `ready`, which has no round's work pending.",
        "partEnded": "It moves only an item that waits with no change, or on its parts.",
        "reopened": "It acts only on a final item, which has no round.",
    }

    def setUp(self):
        # Each event of a play has an id of its own, or the engine takes it for one it saw.
        self.numbers = itertools.count(1)

    def begin(self, start, policies):
        """The state after a start's events."""
        state = start_of({"state": {"example": start["example"]}})
        if start["example"] == "checking":
            state["policies"] = {**self.STORED, **start["policies"]}
        state["rounds"]["counted"] = start.get("counted", state["rounds"]["counted"])
        return self.send(state, policies, start["events"], start["work"])

    def send(self, state, policies, events, work):
        """The state after `events`, in which `$work` names the work of the start."""
        for event in events:
            event = {key: work if value == "$work" else value for key, value in event.items()}
            request = {
                "protocol": 1,
                "call": "step",
                "state": state,
                "event": event_of(event, state, next(self.numbers)),
                "policies": policies,
            }
            answer = json.loads(run_program(request))
            self.assertNotIn("error", answer, event)
            state = answer["state"]
        return state

    def test_no_way_to_end_a_round_without_running_it_counts_a_budget(self):
        for budget, starts in self.STARTS.items():
            for ending, (needs, extra, events) in self.ENDINGS.items():
                for label, start in starts.items():
                    if needs not in start["provides"]:
                        continue
                    with self.subTest(budget=budget, ending=ending, start=label):
                        policies = {**self.STORED, **start["policies"]}
                        state = self.begin(start, policies)
                        before = state["rounds"].get(budget, 0)
                        marker = start["marker"]
                        self.assertTrue(marker is None or state["rounds"].get(marker))
                        state = self.send(state, {**policies, **extra}, events, start["work"])
                        self.assertEqual(state["rounds"].get(budget, 0), before)
                        if marker and state["state"] not in ROUND:
                            self.assertNotIn(marker, state["rounds"])
                        elif marker and ending in self.KEEPS:
                            self.assertIn(marker, state["rounds"])

    def test_every_budget_is_a_count_of_rounds_that_the_test_starts(self):
        rounds = protocol.load("state.schema.json")["properties"]["rounds"]["properties"]
        counts = {name for name, node in rounds.items() if node.get("type") == "integer"}
        self.assertEqual(set(BUDGETS), counts - {"started"})
        self.assertEqual(set(self.STARTS), set(BUDGETS))

    def test_every_pair_of_budget_and_ending_is_played_or_has_a_reason(self):
        every = {(budget, ending) for budget in BUDGETS for ending in self.ENDINGS}
        played = {
            (budget, ending)
            for budget, starts in self.STARTS.items()
            for ending, (needs, _, _) in self.ENDINGS.items()
            if any(needs in start["provides"] for start in starts.values())
        }
        self.assertEqual(set(self.NOT_APPLICABLE), every - played)
        self.assertTrue(all(self.NOT_APPLICABLE.values()))

    def test_every_flag_of_an_agent_result_is_classified(self):
        schema = protocol.load("actions/runAgent.result.schema.json")["properties"]
        lists = (set(self.UNCOUNTED_FLAGS), self.COUNTED_STOPS, self.NOT_A_STOP)
        self.assertEqual(set(schema), set().union(*lists))
        self.assertEqual(sum(len(each) for each in lists), len(set().union(*lists)))
        self.assertLessEqual(set(self.UNCOUNTED_FLAGS.values()), set(self.ENDINGS))

    def test_every_kind_of_event_is_an_ending_or_has_a_reason(self):
        every = protocol_kinds("event.schema.json")
        self.assertEqual(every, set(self.ENDING_EVENTS) | set(self.NO_ENDING))
        self.assertFalse(set(self.ENDING_EVENTS) & set(self.NO_ENDING))
        for kind, ending in self.ENDING_EVENTS.items():
            self.assertIn(kind, {event["kind"] for event in self.ENDINGS[ending][2]})
        self.assertTrue(all(self.NO_ENDING.values()))


class LargeRequestTest(unittest.TestCase):
    def test_a_large_request_that_breaks_the_protocol_is_refused_fast_and_briefly(self):
        # About 1 MiB, the most serve reads: a crowded outbox, and a long array of wrong items.
        start = json.loads((EXAMPLES / "state" / "planning.json").read_text())
        for field, items in (("pending", [{}] * 340_000), ("parts", [{}] * 250_000)):
            with self.subTest(field=field):
                state = {**start, field: items}
                held = json.loads((EXAMPLES / "events" / "held.json").read_text())
                held["item"] = state["item"]
                data = json.dumps(request(state=state, event=held))
                began = time.monotonic()
                answer = engine.reply("step", data.encode())
                self.assertLess(time.monotonic() - began, 5)
                self.assertLess(len(answer["error"]), 2000)
                self.assertIn(f"request.state.{field}", answer["error"])


class ProgramTest(unittest.TestCase):
    def run_program(self, text):
        out = io.StringIO()
        code = cli.main(["step"], io.BytesIO(text.encode()), out)
        return code, json.loads(out.getvalue())

    def test_the_same_request_gives_the_same_answer(self):
        text = json.dumps(request())
        first, second = self.run_program(text), self.run_program(text)
        self.assertEqual(first, second)
        self.assertEqual(first[0], 0)
        self.assertEqual(first[1]["state"]["state"], "new")

    def test_the_program_in_cli_reads_standard_input(self):
        done = subprocess.run(
            [sys.executable, str(ROOT / "cli" / "nexkit-engine"), "step"],
            input=json.dumps(request()),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(json.loads(done.stdout)["state"]["revision"], 1)

    def test_a_request_that_is_not_json_or_breaks_the_protocol_is_refused(self):
        code, answer = self.run_program("{")
        self.assertEqual(code, 1)
        self.assertEqual(protocol.check(answer, "calls/error.schema.json"), [])
        code, answer = self.run_program(json.dumps(request(policies={"fixRounds": "two"})))
        self.assertEqual(code, 1)
        self.assertIn("request.policies.fixRounds must be an integer", answer["error"])
        code, answer = self.run_program(json.dumps(request(policies={"fixRounds": -1})))
        self.assertIn("request.policies.fixRounds must be at least 0", answer["error"])

    def test_an_answer_names_the_protocol_version(self):
        with mock.patch.object(protocol, "VERSION", 9):
            self.assertEqual(self.run_program("{")[1]["protocol"], 9)
            self.assertEqual(self.run_program('{"call": "sweep"}')[1]["protocol"], 9)

    def test_a_first_event_that_is_not_created_is_refused(self):
        tick = {**json.loads((EXAMPLES / "events" / "tick.json").read_text()), "item": "42"}
        answer = engine.answer({**request(event=tick), "call": "step"})
        self.assertIn("first event", answer["error"])

    def test_describe_says_which_protocol_the_engine_speaks(self):
        out = io.StringIO()
        code = cli.main(["describe"], io.BytesIO(b'{"protocol": 1}'), out)
        answer = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(protocol.check(answer, "calls/describe.answer.schema.json"), [])
        self.assertEqual(answer["protocol"], {"major": 1, "minor": protocol.MINOR})
        self.assertEqual(answer["engine"], nexkit.__version__)
        self.assertEqual(answer["calls"], list(engine.CALLS))
        self.assertIn("describe", engine.CALLS)
        with mock.patch.object(protocol, "MINOR", 4):
            self.assertEqual(
                engine.answer({"protocol": 1, "call": "describe"})["protocol"]["minor"], 4
            )
        self.assertIn("error", engine.answer({"protocol": 2, "call": "describe"}))

    def test_a_state_of_version_1_is_read_as_version_9_by_step_and_prompt(self):
        gold = Path(__file__).parent / "golden" / "state" / "v1"
        old = json.loads((gold / "awaitingApproval.json").read_text())
        tick = {
            **json.loads((EXAMPLES / "events" / "tick.json").read_text()),
            "item": old["item"],
            "id": "d-v1-tick",
        }
        stepped = engine.answer({**request(event=tick), "call": "step", "state": old})
        self.assertNotIn("error", stepped)
        self.assertEqual(stepped["state"]["schemaVersion"], 9)
        self.assertEqual(old["schemaVersion"], 1)
        asked = json.loads((EXAMPLES / "calls" / "prompt.json").read_text())
        with mock.patch.object(engine.prompt, "answer", return_value={}) as answer:
            engine.answer({**asked, "state": old})
        self.assertEqual(answer.call_args.args[0]["state"], {**old, "schemaVersion": 9})

    def test_a_broken_state_of_version_1_is_refused_by_step_and_prompt(self):
        gold = Path(__file__).parent / "golden" / "state" / "v1"
        old = json.loads((gold / "planning.json").read_text())
        asked = json.loads((EXAMPLES / "calls" / "prompt.json").read_text())
        for name, change in (
            ("a field of the old schema broken", {"revision": "one"}),
            ("a field it does not know", {"waitingChange": {"since": "2026-11-23T15:00:00Z"}}),
        ):
            state = {**old, **change}
            with self.subTest(name):
                answers = (
                    engine.answer({**request(), "call": "step", "state": state}),
                    engine.answer({**asked, "state": state}),
                )
                for answer in answers:
                    self.assertEqual(protocol.check(answer, "calls/error.schema.json"), [])
                    self.assertIn("request.state", answer["error"])

    def test_an_unknown_call_is_refused(self):
        self.assertIn("error", engine.answer({**request(), "call": "dance"}))

    def test_a_failure_of_the_engine_is_an_error_answer(self):
        with mock.patch.object(engine, "step", side_effect=KeyError("status")):
            code, answer = self.run_program(json.dumps(request()))
        self.assertEqual(code, 1)
        self.assertEqual(protocol.check(answer, "calls/error.schema.json"), [])
        self.assertIn("KeyError", answer["error"])

    def test_a_review_only_item_is_never_changed_whatever_its_state_says(self):
        state = json.loads((EXAMPLES / "state" / "awaitingApproval.json").read_text())
        state["itemKind"] = "reviewOnly"
        state["plan"]["questions"] = []
        event = json.loads((EXAMPLES / "events" / "planApproved.json").read_text())
        event["plan"] = state["plan"]["text"]["ref"]
        answer = engine.answer({**request(state=state, event=event), "call": "step"})
        self.assertIn("review-only", answer["error"])

    def test_a_state_that_would_accept_a_review_only_item_is_refused(self):
        # No rule leads a review-only item to wait for a person in ready; a state built by
        # hand that does meets the last check of `step`.
        state = json.loads((EXAMPLES / "state" / "ready.json").read_text())
        state["itemKind"] = "reviewOnly"
        event = json.loads((EXAMPLES / "events" / "changeApproved.json").read_text())
        event["changeVersion"] = state["change"]["version"]
        policies = {"accept": "autoWhenPassed"}
        answer = engine.answer(
            {**request(state=state, event=event, policies=policies), "call": "step"}
        )
        self.assertIn("review-only", answer.get("error", ""), answer)

    def test_an_answer_that_writes_to_a_review_only_item_is_refused(self):
        # Rules guard each path; this is the last check before an answer leaves.
        for action in (
            {"kind": "publish", "stage": "fix"},
            {"kind": "accept"},
            {"kind": "runAgent", "stage": "plan"},
        ):
            with self.assertRaisesRegex(machine.EngineError, "review-only"):
                machine._never_writes([action])
        machine._never_writes([{"kind": "runAgent", "stage": "review"}, {"kind": "show"}])

    def test_a_review_only_item_is_never_closed_even_by_a_lost_close(self):
        # A state built by hand can hold a close that `actionLost` would issue again.
        state = json.loads((EXAMPLES / "state" / "dropped.json").read_text())
        state["itemKind"] = "reviewOnly"
        event = json.loads((EXAMPLES / "events" / "actionLost.json").read_text())
        event["action"] = "a7.1"
        event["changeVersion"] = None
        answer = engine.answer({**request(state=state, event=event), "call": "step"})
        self.assertIn("review-only", answer.get("error", ""), answer)
        with self.assertRaisesRegex(machine.EngineError, "review-only"):
            machine._never_writes([{"kind": "close"}])

    def test_an_action_withdrawn_in_a_step_leaves_its_id_unused(self):
        work = machine.Step(machine.blank("42"), {}, protocol.check)
        first = work.do("runChecks", changeVersion="v1")
        work.do("show", what="plan", text={"name": "plan", "ref": "a1.1"})
        work.withdraw(work.s["pending"][0])
        work.do("runChecks", changeVersion="v2")
        ids = [action["id"] for action in work.actions]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn(first["id"], ids)

    def test_a_move_withdraws_a_notice_given_earlier_in_the_step(self):
        # No rule moves on after a notice in the same step today; `move` keeps it so.
        work = machine.Step(machine.blank("42"), {}, protocol.check)
        work.need("approval", "The plan waits for its approval.", "a1.1")
        work.move("checking")
        self.assertEqual([a for a in work.actions if a["kind"] == "needPerson"], [])
        self.assertEqual(work.s["pending"], [])

    def test_the_defaults_are_the_protocol_s(self):
        properties = protocol.load("policies.schema.json")["properties"]
        defaults = {name: policy["default"] for name, policy in properties.items()}
        self.assertEqual(machine.DEFAULTS, defaults)
        self.assertFalse(machine.DEFAULTS["splits"])
        self.assertIs(machine.DEFAULTS["reviseSplits"], False)
        self.assertNotIn("reviseSplits", machine.KEPT)
        self.assertNotIn("parentEnd", machine.KEPT)

    def test_the_answers_and_split_policies_are_refused_outside_their_values(self):
        cases = [
            ({"answers": "always"}, "request.policies.answers must be one of"),
            ({"splitParts": 11}, "request.policies.splitParts must be at most 10"),
            ({"splitParts": 0}, "request.policies.splitParts must be at least 1"),
            ({"splitDepth": 0}, "request.policies.splitDepth must be at least 1"),
        ]
        for policies, found in cases:
            with self.subTest(policies=policies):
                answer = engine.answer({**request(policies=policies), "call": "step"})
                self.assertIn(found, answer["error"])

    def test_created_gives_the_title_and_depth_and_a_request_gives_them_again(self):
        event = {**created(), "title": "T" * 300, "depth": 2}
        state = engine.answer({**request(event=event), "call": "step"})["state"]
        self.assertEqual((state["title"], state["depth"]), ("T" * 256, 2))
        again = {
            **json.loads((EXAMPLES / "events" / "requested.json").read_text()),
            "item": state["item"],
            "what": "plan",
            "title": "Another title",
            "depth": 1,
        }
        found = engine.answer({**request(state=state, event=again), "call": "step"})
        self.assertEqual((found["state"]["title"], found["state"]["depth"]), ("Another title", 1))
        # The state keeps no more of a title than GitHub allows, and no depth below 0.
        for name, value, problem in (
            ("title", "T" * 257, "value.title has more than 256 characters"),
            ("depth", -1, "value.depth must be at least 0"),
        ):
            with self.subTest(name=name):
                broken = {**state, name: value}
                self.assertIn(problem, protocol.check(broken, "state.schema.json"))
        answer = engine.answer({**request(event={**created(), "depth": -1}), "call": "step"})
        self.assertIn("request.event.depth must be at least 0", answer["error"])


class LastReviewTest(unittest.TestCase):
    def review(self, output):
        """The answer to the end of the review that the `reviewing` example waits for."""
        state = json.loads((EXAMPLES / "state" / "reviewing.json").read_text())
        event = json.loads((EXAMPLES / "events" / "actionFinished.json").read_text())
        run = state["pending"][0]
        result = {
            "tokens": None,
            "limit": None,
            "transient": False,
            "noResult": False,
            "error": None,
            "session": None,
            "changeVersion": None,
            "timedOut": False,
            "seconds": None,
            "output": output,
        }
        event.update(item=state["item"], action=run["id"], result=result)
        event["changeVersion"] = run["changeVersion"]
        policies = json.loads((EXAMPLES / "policies" / "github.json").read_text())
        answer = engine.answer(
            {"protocol": 1, "call": "step", "state": state, "event": event, "policies": policies}
        )
        self.assertNotIn("error", answer)
        return answer["state"]["rounds"]["lastReview"]

    def test_the_last_review_keeps_the_previous_findings_it_marked_still_open(self):
        output = json.loads((EXAMPLES / "results" / "review.json").read_text())
        output["verdict"] = "request_changes"
        output["findings"] = [{"severity": "blocking", "location": "a.py:3", "body": "New"}]
        output["previous_findings"] = [
            {"finding": text, "severity": severity, "resolution": resolution, "evidence": ""}
            for text, severity, resolution in (
                ("Open", "suggestion", "unresolved"),
                ("Done", "blocking", "resolved"),
                ("Kept", "blocking", "rejection_accepted"),
            )
        ]
        last = self.review(output)
        self.assertEqual(
            last["findings"],
            [
                {"severity": "blocking", "location": "a.py:3", "body": "New"},
                {"severity": "suggestion", "location": "", "body": "Open"},
            ],
        )
        self.assertNotIn("leftOut", last)


class CreatedBlockersTest(unittest.TestCase):
    def test_created_takes_at_most_size_blockers_and_refuses_them_on_a_review_only_item(self):
        event = {**created(), "item": "42"}
        ids = [str(number) for number in range(size.BLOCKERS + 1)]
        answer = engine.answer({**request(event={**event, "blockers": ids}), "call": "step"})
        self.assertIn("blockers", answer["error"])
        answer = engine.answer({**request(event={**event, "blockers": ids[:-1]}), "call": "step"})
        waits = [wait for wait in answer["state"]["waits"] if wait["for"] == "blocker"]
        self.assertEqual(len(waits), size.BLOCKERS)
        change = json.loads((EXAMPLES / "state" / "ready.json").read_text())["change"]
        review = {**event, "itemKind": "reviewOnly", "change": change}
        answer = engine.answer({**request(event={**review, "blockers": ["7"]}), "call": "step"})
        self.assertIn("A review-only item has no blockers.", answer["error"])
        answer = engine.answer({**request(event=review), "call": "step"})
        self.assertIn("state", answer)

    def test_the_schema_bound_of_blockers_is_size_blockers(self):
        path = protocol.ROOT / "events" / "created.schema.json"
        schema = json.loads(path.read_text())
        self.assertEqual(schema["properties"]["blockers"]["maxItems"], size.BLOCKERS)


class OldDocumentTest(unittest.TestCase):
    def test_a_state_with_used_usd_is_refused(self):
        state = json.loads((EXAMPLES / "state" / "planning.json").read_text())
        state["used"]["usd"] = 2.37
        event = json.loads((EXAMPLES / "events" / "commented.json").read_text())
        event["item"] = state["item"]
        answer = engine.answer({**request(state=state, event=event), "call": "step"})
        self.assertIn("request.state.used", answer.get("error", ""), answer)

    def test_a_state_with_a_finding_at_a_file_and_a_line_is_refused(self):
        path = ROOT / "tests" / "golden" / "state" / "v1" / "reviewing-with-findings.json"
        state = json.loads(path.read_text())
        finding = state["rounds"]["lastReview"]["findings"][0]
        placed = {"severity": "blocking", "file": "a.py", "line": 3, "body": finding["body"]}
        state["rounds"]["lastReview"]["findings"][0] = placed
        event = json.loads((EXAMPLES / "events" / "commented.json").read_text())
        event["item"] = state["item"]
        answer = engine.answer({**request(state=state, event=event), "call": "step"})
        where = "request.state.rounds.lastReview.findings[0]"
        self.assertIn(where, answer.get("error", ""), answer)

    def test_a_state_with_another_field_in_used_is_still_refused(self):
        state = json.loads((EXAMPLES / "state" / "planning.json").read_text())
        state["used"]["eur"] = 1
        event = json.loads((EXAMPLES / "events" / "commented.json").read_text())
        event["item"] = state["item"]
        answer = engine.answer({**request(state=state, event=event), "call": "step"})
        self.assertIn("request.state.used", answer.get("error", ""), answer)


class TimeTest(unittest.TestCase):
    def test_a_wait_is_added_to_the_time_of_the_event(self):
        for at, minutes, found in (
            ("2026-11-23T15:01:11Z", 15, "2026-11-23T15:16:11Z"),
            ("2026-12-31T23:59:59Z", 2, "2027-01-01T00:01:59Z"),
            ("2024-02-28T23:30:00Z", 60, "2024-02-29T00:30:00Z"),
            ("2100-02-28T23:59:00Z", 1, "2100-03-01T00:00:00Z"),
            ("2026-11-23T15:01:11.5Z", 30, "2026-11-23T15:31:11Z"),
            ("2026-11-23T23:59:59.999999999Z", 0, "2026-11-23T23:59:59Z"),
            ("2026-11-23T23:59:59.999999999Z", 1, "2026-11-24T00:00:59Z"),
            ("0999-12-31T23:59:59Z", 1, "1000-01-01T00:00:59Z"),
        ):
            with self.subTest(at=at):
                work = machine.Step.__new__(machine.Step)
                work.moment = machine.read_time(at, "event.at")
                self.assertEqual(work.later(minutes * 60), found)

    def test_a_time_is_cut_off_at_the_second_never_rounded(self):
        for at, found in (
            ("2026-11-23T15:01:11Z", "2026-11-23T15:01:11Z"),
            ("2026-11-23T15:01:11.250Z", "2026-11-23T15:01:11Z"),
            ("2026-11-23T15:01:11.999999999Z", "2026-11-23T15:01:11Z"),
            ("2026-11-23T23:59:59.999Z", "2026-11-23T23:59:59Z"),
        ):
            with self.subTest(at=at):
                moment = machine.read_time(at, "event.at")
                self.assertEqual(machine.write_time(moment), found)

    def test_a_time_in_another_form_is_refused(self):
        for at in (
            "2026-11-23T15:01:11+02:00",
            "2026-11-23T15:01:11.5+02:00",
            "2026-11-23T01:00:00-05:30",
            "2026-11-23T15:01:11",
            "2026-11-23T15:01:11z",
            "2026-11-23 15:01:11Z",
            "2026-11-23",
            "2026-11-23T25:00:00Z",
            "2026-11-23T15:01:60Z",
            "2026-02-30T00:00:00Z",
            "2026-11-23T15:01:11.Z",
            "2026-11-23T15:01:11.1234567890Z",
            "2026-11-23T15:01:11,5Z",
            "２０２６-11-23T15:01:11Z",
            "2026-11-23T15:01:11Z ",
            "",
            "soon",
            "garbage",
            None,
            20261123,
        ):
            with self.subTest(at=at):
                with self.assertRaisesRegex(machine.EngineError, "^event.at .* is not a time of"):
                    machine.read_time(at, "event.at")

    def test_a_wait_that_ends_after_the_year_9999_is_refused(self):
        work = machine.Step.__new__(machine.Step)
        work.at = "9999-12-31T23:59:59Z"
        work.moment = machine.read_time(work.at, "event.at")
        with self.assertRaisesRegex(machine.EngineError, "after the year 9999"):
            work.later(3600)

    def test_a_transient_stop_at_an_unreadable_time_is_refused(self):
        state = json.loads((EXAMPLES / "state" / "planning.json").read_text())
        event = json.loads((EXAMPLES / "events" / "actionFinished.json").read_text())
        event.update(item=state["item"], action=state["pending"][0]["id"], at="soon")
        event["changeVersion"] = state["pending"][0].get("changeVersion")
        event["result"] = {**AGENT, "output": None, "transient": True, "error": "Overloaded."}
        answer = engine.answer({**request(state=state, event=event), "call": "step"})
        self.assertIn("event.at 'soon' is not a time of the form", answer.get("error", ""), answer)


def go(state, short, policies, number):
    """The engine's answer to the event that `short` names, as the conformance suite writes it."""
    event = event_of(short, state, number)
    return engine.answer(
        {"protocol": 1, "call": "step", "state": state, "event": event, "policies": policies}
    )


class EventTimeTest(unittest.TestCase):
    def test_an_item_with_a_time_budget_moves_on_events_with_a_fraction_of_a_second(self):
        policies = {"retryWaits": [0], "budgets": {"item": {"seconds": 3600}}}
        steps = (
            ({"kind": "created"}, "2026-11-23T15:00:00.125Z"),
            ({"kind": "requested", "what": "plan"}, "2026-11-23T15:01:00.5Z"),
            ({"kind": "actionFinished", "action": "runAgent", "result": "@agent:plan"}, None),
            ({"kind": "planApproved"}, "2026-11-23T15:01:11.250Z"),
            (
                {"kind": "actionFinished", "action": "runAgent", "result": "@transient"},
                "2026-11-23T15:51:11.999999999Z",
            ),
        )
        state = None
        for number, (short, at) in enumerate(steps, 1):
            with self.subTest(number=number):
                short = {**short, "at": at} if at else short
                answer = go(state, short, policies, number)
                self.assertNotIn("error", answer)
                self.assertTrue(answer["actions"] or number < 3, answer)
                state = answer["state"]
        self.assertEqual(state["used"]["since"], "2026-11-23T15:01:11Z")
        # 3600 seconds from the cut-off start, less the 50 minutes that have passed.
        self.assertEqual(state["pending"][-1]["budget"]["seconds"], 600)

    def test_a_budget_of_a_huge_number_of_seconds_does_not_overflow(self):
        policies = {"retryWaits": [0], "budgets": {"item": {"seconds": 10**12}}}
        steps = (
            ({"kind": "created"}, "2026-11-23T15:00:00Z"),
            ({"kind": "requested", "what": "plan"}, "2026-11-23T15:01:00Z"),
            ({"kind": "actionFinished", "action": "runAgent", "result": "@agent:plan"}, None),
            ({"kind": "planApproved"}, "2026-11-23T15:01:11Z"),
            (
                {"kind": "actionFinished", "action": "runAgent", "result": "@transient"},
                "2026-11-23T15:51:11Z",
            ),
        )
        state = None
        for number, (short, at) in enumerate(steps, 1):
            with self.subTest(number=number):
                short = {**short, "at": at} if at else short
                answer = go(state, short, policies, number)
                self.assertNotIn("error", answer)
                state = answer["state"]
        self.assertEqual(state["pending"][-1]["budget"]["seconds"], 10**12 - 3000)

    def test_an_event_time_in_another_form_is_an_error_answer_and_a_400(self):
        for at in ("2026-11-23T22:01:11+07:00", "2026-11-23", "2026-11-23T15:01:60Z", "garbage"):
            event = {**event_of({"kind": "created"}, None, 1), "at": at}
            data = {"protocol": 1, "call": "step", "state": None, "event": event, "policies": {}}
            with self.subTest(at=at):
                answer = json.loads(run_program(data))
                self.assertIn("event.at", answer["error"])
                self.assertIn(repr(at), answer["error"])
                with server() as port:
                    status, body = send(port, "/step", json.dumps(data).encode())
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body), answer)

    def test_an_event_time_is_refused_in_every_state_even_for_an_event_already_taken(self):
        state = None
        for number, short in enumerate(
            ({"kind": "created"}, {"kind": "requested", "what": "plan"}), 1
        ):
            state = go(state, short, {}, number)["state"]
        event = {**event_of({"kind": "requested", "what": "plan"}, state, 2), "at": "soon"}
        data = {"protocol": 1, "call": "step", "state": state, "event": event, "policies": {}}
        self.assertIn("event.at", engine.answer(data)["error"])

    def test_a_refusal_for_required_checks_at_a_time_with_a_fraction_waits_an_hour(self):
        state = json.loads((EXAMPLES / "state" / "accepting.json").read_text())
        state["pending"] = []
        policies = {"accept": "autoWhenPassed"}
        state = go(
            state, {"kind": "tick", "wait": "w7.1", "at": "2026-11-23T15:01:00Z"}, policies, 1
        )["state"]
        refused = {
            "kind": "actionFinished",
            "action": "accept",
            "result": {
                "accepted": False,
                "refusal": "waitingForChecks",
                "text": "Required checks have not passed yet.",
            },
            "at": "2026-11-23T15:01:11.250Z",
        }
        answer = go(state, refused, policies, 2)
        state = answer["state"]
        self.assertEqual([action["kind"] for action in answer["actions"]], ["wait"])
        self.assertEqual(state["checksSince"]["at"], "2026-11-23T15:01:11Z")
        wait = state["waits"][-1]
        self.assertEqual(wait["for"], "requiredChecks")
        self.assertEqual(wait["until"], "2026-11-23T16:01:11Z")
        self.assertEqual(answer["actions"][0]["until"], "2026-11-23T16:01:11Z")
        state = go(state, {"kind": "actionFinished", "action": "wait", "result": {}}, policies, 3)[
            "state"
        ]
        # The six hours count from the cut-off start: one second more than they end the accept.
        late = go(
            state, {"kind": "tick", "wait": wait["id"], "at": "2026-11-23T21:01:11.5Z"}, policies, 4
        )
        self.assertEqual([action["kind"] for action in late["actions"]], ["accept"])
        late = go(
            state, {"kind": "tick", "wait": wait["id"], "at": "2026-11-23T21:01:12.5Z"}, policies, 4
        )
        self.assertEqual([action["kind"] for action in late["actions"]], ["needPerson"])
        self.assertEqual(late["state"]["attention"]["reason"], "acceptRefused")

    def test_a_time_the_state_holds_in_another_form_is_refused_naming_its_field(self):
        accepting = json.loads((EXAMPLES / "state" / "accepting.json").read_text())
        accepting["pending"] = []
        accepting["checksSince"] = {"version": accepting["change"]["version"], "at": "soon"}
        working = json.loads((EXAMPLES / "state" / "working.json").read_text())
        working["used"]["since"] = "soon"
        budget = {"retryWaits": [0], "budgets": {"item": {"seconds": 3600}}}
        for field, state, short, policies in (
            ("state.checksSince.at", accepting, {"kind": "tick", "wait": "w7.1"}, {}),
            (
                "state.used.since",
                working,
                {"kind": "actionFinished", "action": "runAgent", "result": "@transient"},
                budget,
            ),
        ):
            with self.subTest(field=field):
                answer = go(state, short, policies, 1)
                self.assertIn(field, answer.get("error", ""), answer)


class PurityTest(unittest.TestCase):
    def test_nothing_in_the_engine_reads_the_world(self):
        modules = ["nexkit", "nexkit.engine"] + [
            f"nexkit.engine.{path.stem}"
            for path in sorted((ROOT / "nexkit" / "engine").glob("*.py"))
            if path.name != "__init__.py"
        ]
        self.assertLessEqual(set(modules), set(ALLOWED))
        for module in modules:
            self.assertEqual(impurities(module), [], module)

    def test_an_import_that_reads_the_world_fails_the_test(self):
        source = source_of("nexkit.engine.machine")
        for line in (
            "import sys",
            "import importlib",
            "from .. import github, gitutil",
            "from ..agent import run_stage",
            "from . import cli",
            "from . import serve",
            "from .serve import Handler",
            "import os.path",
        ):
            with self.subTest(line=line):
                found = impurities("nexkit.engine.machine", f"{line}\n{source}")
                self.assertTrue(found, line)
        found = impurities("nexkit.engine.machine", f"{source}\nopen('x')\n")
        self.assertEqual(found, ["nexkit.engine.machine calls open"])

    def test_a_call_that_reads_the_clock_fails_the_test(self):
        source = source_of("nexkit.engine.machine")
        for line in (
            "datetime.now()",
            "datetime.today()",
            "datetime.utcnow()",
            "datetime.fromtimestamp(0)",
            "x.astimezone()",
            "x.timestamp()",
        ):
            with self.subTest(line=line):
                found = impurities("nexkit.engine.machine", f"{source}\n{line}\n")
                self.assertEqual(len(found), 1, found)
                self.assertIn("reads the clock", found[0])
        for line in (
            "datetime.fromisoformat('2026-11-23T15:01:11')",
            "x + timedelta(hours=1)",
            "x.astimezone(UTC)",
            "x.timestamp",
        ):
            with self.subTest(line=line):
                self.assertEqual(impurities("nexkit.engine.machine", f"{source}\n{line}\n"), [])


def long_modules(folder, most=800):
    """The names of the modules in `folder` over `most` lines, but `prompt.py`, which holds the
    prompts' texts and not rules."""
    return [
        path.name
        for path in sorted(Path(folder).glob("*.py"))
        if path.name != "prompt.py" and len(path.read_text().splitlines()) > most
    ]


class ModulesTest(unittest.TestCase):
    def test_no_module_of_the_engine_holds_more_than_800_lines(self):
        self.assertEqual(long_modules(ROOT / "nexkit" / "engine"), [])

    def test_a_module_over_the_limit_fails_the_test_but_prompt_does_not(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "x.py").write_text("pass\n" * 801)
            (Path(folder) / "y.py").write_text("pass\n" * 800)
            (Path(folder) / "prompt.py").write_text("pass\n" * 900)
            self.assertEqual(long_modules(folder), ["x.py"])

    def test_no_two_parts_of_step_define_the_same_name(self):
        parts = machine.Step.__mro__[1:-1]
        self.assertEqual(len(parts), 6)
        seen = {}
        for part in parts:
            for name in vars(part):
                if name.startswith("__") and name.endswith("__"):
                    continue
                self.assertNotIn(name, seen, f"{part.__name__} and {seen.get(name)} define {name}")
                seen[name] = part.__name__


def engine_imports(module, source):
    """The engine modules that `source`, the code of `module`, imports."""
    return {
        n for n in imports(module, source) if n == "nexkit.engine" or n.startswith("nexkit.engine.")
    }


def host_modules():
    """(module name, source) of each module outside the engine, and of `cli/nexkit`."""
    for path in sorted((ROOT / "nexkit").rglob("*.py")):
        rel = path.relative_to(ROOT).with_suffix("")
        if rel.parts[1] == "engine":
            continue
        yield ".".join(rel.parts).removesuffix(".__init__"), path.read_text()
    yield "cli.nexkit", (ROOT / "cli" / "nexkit").read_text()


class ImportsOutsideTheEngineTest(unittest.TestCase):
    def test_no_module_outside_the_engine_imports_it(self):
        read = set()
        for module, source in host_modules():
            read.add(module)
            with self.subTest(module=module):
                found = engine_imports(module, source)
                self.assertFalse(found, f"{module} imports {sorted(found)}")
        self.assertLessEqual({"nexkit.host", "nexkit.agent", "nexkit.context", "cli.nexkit"}, read)

    def test_an_import_of_the_engine_fails_the_test(self):
        for module, source in (
            ("nexkit.host", "from .engine import prompt"),
            ("nexkit.host", "from . import engine, protocol"),
            ("nexkit.runlog", "from .engine.textutil import fence"),
            ("nexkit.runtimes.claude_code", "from ..engine import prompt"),
            ("nexkit.runtimes.claude_code", "from .. import engine"),
            ("nexkit.autopilot", "def f():\n    from .engine import sweep\n"),
            ("cli.nexkit", "import nexkit.engine"),
            ("cli.nexkit", "from nexkit.engine.cli import main"),
            ("nexkit.agent", "from nexkit import engine"),
        ):
            with self.subTest(module=module, source=source):
                self.assertTrue(engine_imports(module, f"{source}\n"))

    def test_other_imports_do_not_fail_the_test(self):
        for module, source in (
            ("nexkit.agent", "from . import program as engine_program"),
            ("nexkit.agent", "from .host import sweep as engine_sweep"),
            ("nexkit.agent", "from .protocol import stages"),
            ("cli.nexkit", "from nexkit.cli import main"),
        ):
            with self.subTest(module=module, source=source):
                self.assertFalse(engine_imports(module, f"{source}\n"))


class Played:
    """One item played through the engine's `step` call, event by event, as a host sends them."""

    def __init__(self, policies, state=None):
        self.policies, self.state, self.number, self.answer = policies, state, 0, None

    def send(self, short):
        self.number += 1
        self.answer = go(self.state, short, self.policies, self.number)
        assert "error" not in self.answer, self.answer
        self.before, self.state = self.state, self.answer["state"]
        return self

    def kinds(self):
        return [action["kind"] for action in self.answer["actions"]]

    def run(self, stage):
        """The agent run of `stage` that the last answer asked for."""
        runs = [a for a in self.answer["actions"] if a["kind"] == "runAgent"]
        assert [a["stage"] for a in runs] == [stage], self.answer["actions"]
        return runs[0]

    def finish(self, kind, result):
        return self.send({"kind": "actionFinished", "action": kind, "result": result})

    def publish(self, version):
        change = {"id": "308", "version": version}
        observed = {"changeId": "308", "version": version, "conflicts": False}
        observed |= {"merged": False, "empty": False}
        return self.finish("publish", {"change": change, "refused": None, "observed": observed})

    def checks(self):
        check = {"name": "t", "passed": True, "skipped": False, "signature": None}
        return self.finish("runChecks", {"checks": [{**check, "knownBaseFailure": False}]})

    def to_ready(self):
        """The item with its change published, checked and reviewed with no finding."""
        self.send({"kind": "created"}).send({"kind": "requested", "what": "go"})
        self.finish("runAgent", "@agent:implement").publish("v1").checks()
        return self.finish("runAgent", "@agent:review")

    def round(self, version):
        """A fix round that has just been issued, run to its review's end with no finding."""
        self.finish("runAgent", "@agent:fix").publish(version).checks()
        return self.finish("runAgent", "@agent:review")


WRITER = {"id": "octocat", "role": "writer"}


def changed(by=WRITER, kind="textChanged"):
    return {"kind": kind, "by": by}


class RequirementsTest(unittest.TestCase):
    """A writer's change on an item with a change (docs/engine-states.md#accepts)."""

    auto = {"planApproval": "autoWhenClean"}

    def test_a_writers_change_on_a_ready_item_starts_a_fix_round_that_a_person_asked_for(self):
        item = Played(self.auto).to_ready()
        self.assertEqual(item.state["state"], "ready")
        for kind in ("textChanged", "commented"):
            with self.subTest(kind=kind):
                again = Played(self.auto, item.state)
                again.number = item.number
                again.send(changed(kind=kind))
                run = again.run("fix")
                self.assertEqual(run["by"], "person")
                self.assertEqual(again.state["state"], "fixing")
                self.assertEqual(again.state["rounds"]["counted"], item.state["rounds"]["counted"])
                self.assertFalse(again.state["rounds"]["fixRound"]["auto"])
                self.assertNotIn("automatic", again.state["rounds"])
                self.assertEqual(again.state["requirementsChanged"].get("carrying"), True)
                self.assertEqual(protocol.check(again.state, "state.schema.json"), [])

    def test_the_round_clears_the_change_when_it_publishes_and_keeps_the_count(self):
        item = Played(self.auto).to_ready().send(changed())
        counted = item.state["rounds"]["counted"]
        item.finish("runAgent", "@agent:fix")
        self.assertIn("requirementsChanged", item.state)
        item.publish("v2")
        self.assertNotIn("requirementsChanged", item.state)
        item.checks().finish("runAgent", "@agent:review")
        self.assertEqual(item.state["state"], "ready")
        self.assertEqual(item.state["rounds"]["counted"], counted)
        self.assertEqual(item.kinds(), ["needPerson"])

    def test_a_round_that_leaves_the_version_as_it_was_clears_the_change_too(self):
        item = Played(self.auto).to_ready().send(changed())
        item.finish("runAgent", "@agent:fix").publish("v1")
        self.assertNotIn("requirementsChanged", item.state)

    def test_three_changes_during_a_running_round_start_one_fix_round_after_its_review(self):
        item = Played(self.auto).to_ready()
        item.send({"kind": "changesRequested"})
        item.run("fix")
        for _ in range(3):
            item.send(changed(kind="commented"))
            self.assertEqual(item.answer["actions"], [])
        self.assertEqual(list(item.state["requirementsChanged"]), ["since"])
        item.finish("runAgent", "@agent:fix").publish("v2").checks()
        self.assertEqual(item.answer["actions"][0]["stage"], "review")
        item.finish("runAgent", "@agent:review")
        self.assertEqual(item.run("fix")["by"], "person")
        self.assertEqual(item.state["rounds"]["counted"], 0)
        # That round carries every change, and nothing else is left to run after it.
        item.round("v3")
        self.assertNotIn("requirementsChanged", item.state)
        self.assertEqual(item.kinds(), ["needPerson"])

    def test_a_change_during_the_carrying_round_waits_for_one_more_round_after_it(self):
        item = Played(self.auto).to_ready().send(changed())
        # The round has begun (`actionStarted`): the change after it is for the round after.
        item.send({"kind": "actionStarted", "action": "runAgent"})
        item.send(changed())
        record = item.state["requirementsChanged"]
        self.assertEqual(sorted(record), ["carrying", "next", "since"])
        item.send(changed())
        self.assertEqual(item.state["requirementsChanged"], record)
        self.assertEqual(item.answer["actions"], [])
        item.finish("runAgent", "@agent:fix").publish("v2")
        self.assertEqual(item.state["requirementsChanged"], {"since": record["next"]})
        item.checks().finish("runAgent", "@agent:review")
        self.assertEqual(item.run("fix")["by"], "person")

    def test_a_change_before_the_carrying_round_begins_makes_no_second_round(self):
        # The round is issued, and its note is built when it begins, so it shows this change.
        item = Played(self.auto).to_ready().send(changed())
        record = dict(item.state["requirementsChanged"])
        item.send(changed())
        self.assertFalse(item.answer["changed"])
        self.assertEqual(item.state["requirementsChanged"], record)
        item.finish("runAgent", "@agent:fix").publish("v2")
        self.assertNotIn("requirementsChanged", item.state)
        item.checks().finish("runAgent", "@agent:review")
        self.assertNotIn("runAgent", item.kinds())

    def test_an_automatic_round_leaves_a_waiting_change_for_a_persons_round(self):
        # Without automatic approval the change waits, and a conflict starts the engine's own
        # round, whose note does not show it.
        policies = {"accept": "autoWhenPassed", "conflicts": "resolve"}
        item = Played(policies)
        item.send({"kind": "created"}).send({"kind": "requested", "what": "go"})
        item.finish("runAgent", "@agent:implement").publish("v1").checks().send(changed())
        item.finish("runAgent", "@agent:review")
        record = dict(item.state["requirementsChanged"])
        conflict = {"kind": "changeObserved", "changeId": "308", "version": "v1"}
        item.send({**conflict, "conflicts": True, "merged": False, "empty": False})
        self.assertIsNone(item.run("fix").get("by"))
        self.assertEqual(item.state["requirementsChanged"], record)
        item.send({"kind": "actionStarted", "action": "runAgent"})
        item.send(changed())
        self.assertEqual(item.state["requirementsChanged"], record)
        item.round("v2")
        self.assertEqual(item.state["requirementsChanged"], record)
        # A person's round carries the change, and it starts from the first change.
        item.send({"kind": "changesRequested", "by": WRITER})
        self.assertEqual(item.run("fix")["by"], "person")
        self.assertEqual(item.state["requirementsChanged"], {**record, "carrying": True})
        item.round("v3")
        self.assertNotIn("requirementsChanged", item.state)

    def test_an_automatic_round_does_not_clear_a_change_that_an_earlier_round_left_carrying(self):
        policies = {"accept": "autoWhenPassed", "conflicts": "resolve"}
        item = Played(policies)
        item.send({"kind": "created"}).send({"kind": "requested", "what": "go"})
        item.finish("runAgent", "@agent:implement").publish("v1").checks().send(changed())
        item.finish("runAgent", "@agent:review")
        # A person's round that stopped without a publish left the mark.
        item.state["requirementsChanged"]["carrying"] = True
        record = dict(item.state["requirementsChanged"])
        conflict = {"kind": "changeObserved", "changeId": "308", "version": "v1"}
        item.send({**conflict, "conflicts": True, "merged": False, "empty": False})
        self.assertIsNone(item.run("fix").get("by"))
        item.finish("runAgent", "@agent:fix").publish("v2")
        # The round showed no change, so it carried none.
        self.assertEqual(item.state["requirementsChanged"], record)

    def test_a_persons_fix_request_and_retry_carry_the_change(self):
        for short in ({"kind": "changesRequested"}, {"kind": "requested", "what": "fix"}):
            with self.subTest(kind=short["kind"]):
                policies = {"accept": "autoWhenPassed", "conflicts": "resolve"}
                item = Played(policies)
                item.send({"kind": "created"}).send({"kind": "requested", "what": "go"})
                item.finish("runAgent", "@agent:implement").publish("v1").checks().send(changed())
                item.finish("runAgent", "@agent:review")
                item.send({**short, "by": WRITER})
                self.assertEqual(item.run("fix")["by"], "person")
                self.assertTrue(item.state["requirementsChanged"]["carrying"])

    def test_changes_during_a_hold_start_one_fix_round_when_it_ends(self):
        item = Played(self.auto).to_ready().send({"kind": "held"})
        for _ in range(3):
            item.send(changed())
            self.assertEqual(item.answer["actions"], [])
        self.assertEqual(item.state["state"], "ready")
        item.send({"kind": "released"})
        self.assertEqual(item.run("fix")["by"], "person")
        self.assertEqual(item.state["rounds"]["counted"], 0)

    def test_a_change_that_a_hold_kept_back_replaces_the_due_automatic_round(self):
        item = Played({**self.auto, "reviewAfterFailingChecks": "onlyAfterPassing"})
        item.send({"kind": "created"}).send({"kind": "requested", "what": "go"})
        item.finish("runAgent", "@agent:implement").publish("v1").send({"kind": "held"})
        failing = {"name": "t", "passed": False, "skipped": False, "signature": "x"}
        item.finish("runChecks", {"checks": [{**failing, "knownBaseFailure": False}]})
        self.assertTrue(item.state["rounds"]["due"])
        item.send(changed())
        self.assertEqual(item.answer["actions"], [])
        item.send({"kind": "released"})
        self.assertEqual(item.run("fix")["by"], "person")
        self.assertEqual(item.state["rounds"]["counted"], 0)

    def test_a_failing_review_after_a_change_starts_the_persons_round_not_a_counted_one(self):
        item = Played(self.auto)
        item.send({"kind": "created"}).send({"kind": "requested", "what": "go"})
        item.finish("runAgent", "@agent:implement").publish("v1").checks().send(changed())
        self.assertEqual(item.answer["actions"], [])
        item.finish("runAgent", "@agent:reviewChanges")
        self.assertEqual(item.run("fix")["by"], "person")
        self.assertEqual(item.state["rounds"]["counted"], 0)

    def test_without_automatic_approval_the_change_blocks_the_accept_and_starts_nothing(self):
        policies = {"accept": "autoWhenPassed"}
        item = Played(policies)
        item.send({"kind": "created"}).send({"kind": "requested", "what": "go"})
        item.finish("runAgent", "@agent:implement").publish("v1").checks().send(changed())
        self.assertEqual(item.answer["actions"], [])
        item.finish("runAgent", "@agent:review")
        self.assertEqual(item.state["state"], "ready")
        self.assertEqual(item.state["attention"]["reason"], "accept")
        self.assertNotIn("accept", item.kinds())
        approved = {"kind": "changeApproved", "changeVersion": "v1"}
        item.send({**approved, "by": WRITER})
        self.assertEqual(item.answer["actions"], [])
        self.assertEqual(item.state["state"], "ready")
        # A person's fix request carries the change on, and the item then accepts as usual.
        item.send({"kind": "changesRequested", "by": WRITER})
        item.run("fix")
        item.round("v2")
        self.assertEqual(item.kinds(), ["accept"])

    def test_a_tick_in_accepting_asks_for_no_accept_while_a_change_stands(self):
        accepting = json.loads((EXAMPLES / "state" / "accepting.json").read_text())
        accepting["pending"] = []
        accepting["requirementsChanged"] = {"since": "2026-11-23T15:00:00Z"}
        tick = {"kind": "tick", "wait": accepting["waits"][0]["id"]}
        item = Played({"accept": "autoWhenPassed"}, accepting).send(tick)
        self.assertEqual(item.answer["actions"][0]["kind"], "needPerson")
        self.assertNotIn("accept", item.kinds())
        self.assertEqual(item.state["state"], "ready")
        self.assertEqual(item.state["attention"]["reason"], "accept")

    def test_a_change_cancels_the_accept_that_waits_and_a_writer_starts_a_round_for_it(self):
        accepting = json.loads((EXAMPLES / "state" / "accepting.json").read_text())
        for policies, kinds in (({"accept": "autoWhenPassed"}, ["cancel", "needPerson"]),):
            with self.subTest(policies=policies):
                item = Played(policies, accepting).send(changed())
                self.assertEqual(item.kinds(), kinds)
                self.assertEqual(item.state["state"], "ready")
        item = Played({**self.auto, "accept": "autoWhenPassed"}, accepting).send(changed())
        self.assertEqual(item.kinds(), ["cancel", "runAgent"])
        self.assertEqual(item.state["state"], "fixing")

    def test_a_round_that_ends_without_publishing_leaves_the_accept_to_a_person(self):
        for result in ("@uptodate", "@notrun"):
            with self.subTest(result=result):
                item = Played({**self.auto, "accept": "autoWhenPassed"}).to_ready()
                item.send(changed())
                item.finish("runAgent", result)
                self.assertEqual(item.kinds()[-1:], ["needPerson"])
                self.assertIn("requirementsChanged", item.state)
                self.assertNotIn("accept", item.kinds())
                self.assertEqual(item.state["state"], "ready")
                item.send({"kind": "changesRequested"})
                self.assertEqual(item.run("fix")["by"], "person")

    def test_a_change_by_anyone_else_or_on_a_closed_item_changes_nothing(self):
        ready = Played(self.auto).to_ready().state
        merged = json.loads((EXAMPLES / "state" / "accepted.json").read_text())
        dropped = json.loads((EXAMPLES / "state" / "dropped.json").read_text())
        reader = {"id": "octocat", "role": "reader"}
        outside = {"id": "octocat", "role": "outside"}
        for name, state, short in (
            ("outside edit", ready, changed(outside)),
            ("reader edit", ready, changed(reader)),
            ("reader comment", ready, changed(reader, "commented")),
            ("outside comment", ready, changed(outside, "commented")),
            ("merged", merged, changed()),
            ("merged comment", merged, changed(kind="commented")),
            ("dropped", dropped, changed()),
        ):
            with self.subTest(name):
                item = Played(self.auto, state).send(short)
                self.assertEqual(item.answer["actions"], [])
                self.assertFalse(item.answer["changed"])
                self.assertEqual(item.state, state)

    def test_a_change_to_an_item_with_no_change_or_a_review_only_item_records_nothing(self):
        planning = json.loads((EXAMPLES / "state" / "planning.json").read_text())
        self.assertIsNone(planning["change"])
        item = Played(self.auto, planning).send(changed())
        self.assertNotIn("requirementsChanged", item.state)
        only = Played(self.auto)
        change = {"id": "308", "version": "v1"}
        only.send({"kind": "created", "itemKind": "reviewOnly", "change": change})
        only.send(changed())
        self.assertNotIn("requirementsChanged", only.state)

    def test_a_change_in_a_state_that_rests_for_a_person_is_recorded_and_waits(self):
        failed = json.loads((EXAMPLES / "state" / "failed.json").read_text())
        self.assertIsNotNone(failed["change"])
        item = Played(self.auto, failed).send(changed())
        self.assertEqual(item.answer["actions"], [])
        self.assertEqual(item.state["state"], "failed")
        self.assertIn("since", item.state["requirementsChanged"])
        # The next round that starts carries it on.
        # A person's retry: the engine's own rounds show no change, so only a person's carries.
        item.send({"kind": "requested", "what": "retry", "by": WRITER})
        self.assertEqual(item.state["requirementsChanged"].get("carrying"), True)


class MarkersTest(unittest.TestCase):
    """`machine.MARKERS` says where each short-lived marker lives, and `Step.move` reads it."""

    def schema_markers(self):
        state = protocol.load("state.schema.json")["properties"]
        found = {("checksSince",), ("questions",), ("waitingChange",), ("requirementsChanged",)}
        found |= {("rounds", key) for key in state["rounds"]["properties"]}
        found |= {("asked", value) for value in state["asked"]["items"]["enum"]}
        found |= {("again", key) for key in state["again"]["properties"]}
        return found

    def test_every_marker_of_the_schema_is_in_the_table_or_the_records(self):
        records = {("rounds", name) for name in machine.RECORDS}
        for marker in sorted(self.schema_markers()):
            with self.subTest(marker=marker):
                self.assertIn(marker, set(machine.MARKERS) | records)

    def test_the_table_and_the_records_hold_only_markers_of_the_schema(self):
        records = {("rounds", name) for name in machine.RECORDS}
        self.assertEqual(set(machine.MARKERS) - self.schema_markers(), set())
        self.assertEqual(records - self.schema_markers(), set())
        self.assertEqual(set(machine.MARKERS) & records, set())

    def set_marker(self, state, marker):
        if marker[0] == "rounds":
            state["rounds"][marker[1]] = True
        elif marker[0] == "asked":
            state["asked"].append(marker[1])
        elif marker[0] == "again":
            state["again"] = {marker[1]: 1}
        elif marker == ("checksSince",):
            state["checksSince"] = {"version": "v1", "at": "2026-01-01T00:00:00Z"}
        elif marker == ("waitingChange",):
            state["waitingChange"] = {"since": "2026-01-01T00:00:00Z"}
        elif marker == ("requirementsChanged",):
            state["requirementsChanged"] = {"since": "2026-01-01T00:00:00Z"}
        else:
            state["questions"] = {}

    def has_marker(self, state, marker):
        if marker[0] == "rounds":
            return marker[1] in state["rounds"]
        if marker[0] == "asked":
            return marker[1] in state["asked"]
        if marker[0] == "again":
            return marker[1] in state.get("again", {})
        return marker[0] in state

    def test_a_move_keeps_a_marker_exactly_where_the_table_allows(self):
        states = protocol.load("common.schema.json")["$defs"]["state"]["enum"]
        for marker, (stays, leaving) in machine.MARKERS.items():
            for origin in states:
                for target in states:
                    with self.subTest(marker=marker, origin=origin, target=target):
                        work = machine.Step(machine.blank("42"), {}, protocol.check)
                        work.s["state"] = origin
                        self.set_marker(work.s, marker)
                        work.move(target)
                        kept = (stays is None or target in stays) and not (
                            leaving == origin != target
                        )
                        self.assertEqual(self.has_marker(work.s, marker), kept)
                        self.assertEqual(work.s["state"], target)


if __name__ == "__main__":
    unittest.main()
