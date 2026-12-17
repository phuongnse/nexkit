"""Finds the places where the GitHub host decides an item's next step itself, from the code, as
D20 forbids: a read of a decision field of a stored state, a call of the engine with policies that
the host builds or changes, and a round count that the host keeps itself.

`tests/test_host_decisions.py` runs this on every module of `nexkit/` outside `nexkit/engine/`
and `nexkit/protocol/`, and fails on a function with such a place that `ALLOWED` does not name.
Its entries only shrink: a fix removes places, and the count of an entry must match exactly.
"""

import ast
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from tests.answers import Index, _own

ROOT = Path(__file__).resolve().parents[1]

# The fields of a state document that the engine decides. Reading one to show it is not a place
# here, but a read of one to pick a step is.
FIELDS = ("rounds", "attention", "requirementsChanged", "waitingChange", "again")

# The keys of a run comment that count rounds, which the engine counts from its own state.
COUNT_KEYS = ("auto_fixes", "conflicts_started")

# The helpers that count rounds from the comments.
COUNTERS = ("_updates_used", "_conflict_rounds_stored", "_stored_count")

# The functions that build the engine's policies from the configuration.
MAKERS = ("policies", "parent_policies")

# The names of the states of an item, which the protocol's schema gives.
STATES = frozenset(
    json.loads((ROOT / "nexkit/protocol/v1/common.schema.json").read_text(encoding="utf-8"))[
        "$defs"
    ]["state"]["enum"]
)

# The kinds of place that the scan finds, by what the code does.
READS_FIELD = "reads a decision field of a stored state"
COMPARES_STATE = "compares the state with a state name"
KEEPS_COUNT = "keeps or reads a round count"
STEERS = "calls the engine with policies that the host builds or changes"
SETS_AUTO = "sets auto_resolve to something other than False"

# The reasons an entry gives. An entry with more than one kind joins the reasons with `both`.
COUNT = "keeps or reads a round, retry or budget count, which the engine should count and decide on"
POLICY = "calls the engine with policies that the host builds or changes, to steer the answer"
NEXT = (
    "picks the next step from a decision field of the stored state or a run comment's outcome, "
    "a second model beside the engine's"
)
REASON = (
    "words the reason a person is told from a stored field or a run's attention, which the "
    "engine should give"
)
SHOWN = (
    "passes a stored field on to a prompt, a comment or a status line and decides no step on it; "
    "the scan cannot tell a show from a decision"
)
NOT_ITEM = "a false positive: it compares a check's state, not the item's state"
LEGACY = "a false positive: it drops an old `rounds` key when it saves a state, and decides no step"


def both(*reasons):
    """The reasons of a function with more than one kind of place."""
    return "; also, ".join(reasons)


# The functions with a decision place that the host is still allowed to have, each with its
# number of places and the reason. The list only shrinks: a fix removes places and their entry.
ALLOWED = {
    "autopilot._assess": (1, REASON),
    "autopilot._conflict_wait": (1, COUNT),
    "autopilot._count_round": (2, COUNT),
    "autopilot._issue_outcome": (2, REASON),
    "autopilot._not_resumed": (1, REASON),
    "autopilot._pull_outcome": (4, both(NEXT, REASON)),
    "autopilot._pull_step": (1, REASON),
    "autopilot._replanned": (1, REASON),
    "autopilot._requirements_step": (1, NEXT),
    "autopilot._unrun": (1, REASON),
    "context.change_check_input": (1, SHOWN),
    "context.for_prompt": (2, SHOWN),
    "context.record": (1, SHOWN),
    "host._PlanView.waits": (2, REASON),
    "host._RoundView.waits": (1, REASON),
    "host._asked": (1, POLICY),
    "host._branch_updated": (1, POLICY),
    "host._conflict_round": (1, POLICY),
    "host._first_split_result": (2, NEXT),
    "host._held": (3, both(NEXT, REASON)),
    "host._on_base": (1, NEXT),
    "host._repeated": (1, REASON),
    "host._requirements_reply": (1, REASON),
    "host._restart": (1, NEXT),
    "host._review_end": (1, NEXT),
    "host._round_end": (4, NEXT),
    "host._round_result": (1, REASON),
    "host._stored_count": (1, COUNT),
    "host._take": (2, NEXT),
    "host._take.answer": (2, POLICY),
    "host._transient_answer": (1, COUNT),
    "host._updated_end": (1, NEXT),
    "host._vouch_held": (2, both(NEXT, REASON)),
    "host._waiting_asked": (2, NEXT),
    "host.accept_answer": (2, NEXT),
    "host.after_plan": (3, NEXT),
    "host.after_plan.row": (2, NEXT),
    "host.approved": (5, NEXT),
    "host.change_notice": (2, NEXT),
    "host.change_seen": (2, NEXT),
    "host.checks_waited": (3, NEXT),
    "host.conflict_refusal": (1, COUNT),
    "host.conflicting": (1, NEXT),
    "host.decide_all.answer": (1, POLICY),
    "host.ends_without_change": (1, NEXT),
    "host.lost_again": (3, COUNT),
    "host.lost_again.row": (1, COUNT),
    "host.no_change_asked": (1, NEXT),
    "host.no_change_found": (1, NEXT),
    "host.on_base_found": (1, NEXT),
    "host.part_ended": (7, NEXT),
    "host.part_ended.row": (1, NEXT),
    "host.plan_no_change_asked": (1, NEXT),
    "host.plan_output": (1, NEXT),
    "host.plan_waits_for": (2, both(POLICY, REASON)),
    "host.requirements_round": (2, NEXT),
    "host.requirements_uncarried": (1, NEXT),
    "host.split_kept": (2, NEXT),
    "host.split_moving": (1, NEXT),
    "host.stage_untrusted": (2, NEXT),
    "host.stopped": (2, REASON),
    "host.stopped_counts": (4, both(COUNT, POLICY)),
    "maintain._conflict_rounds_stored": (1, COUNT),
    "maintain._give_back": (3, COUNT),
    "maintain._tried": (2, COUNT),
    "maintain.answer_split": (2, NEXT),
    "maintain.resolve_conflicts": (1, POLICY),
    "maintain.start_conflict_round": (3, COUNT),
    "progress.rebased": (6, COUNT),
    "progress.save_state": (1, LEGACY),
    "report._not_updated": (1, COUNT),
    "report._report": (2, COUNT),
    "report._required_failed": (3, COUNT),
    "report._requirements_guard": (1, NEXT),
    "report._stop_round": (4, COUNT),
    "report._updates_used": (1, COUNT),
    "report.report": (1, REASON),
    "report.required_checks": (1, NOT_ITEM),
    "state.empty_state": (1, COUNT),
    "state.next_round": (1, COUNT),
    "state.render_state": (1, SHOWN),
    "status.collect": (2, REASON),
    "status.issue_item": (2, REASON),
    "status.pull_item": (2, both(COUNT, REASON)),
}


def _text(node, names):
    """Whether `node` is a string constant that is one of `names`."""
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in names


def _call_name(call):
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _constants(node):
    """The values of a constant, or of a tuple, list or set of constants, or None."""
    if isinstance(node, ast.Constant):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and all(
        isinstance(item, ast.Constant) for item in node.elts
    ):
        return [item.value for item in node.elts]
    return None


def _state_read(node):
    """Whether `node` reads the key "state": `x["state"]` or `x.get("state")`."""
    if isinstance(node, ast.Subscript):
        return _text(node.slice, ("state",))
    if isinstance(node, ast.Call) and _call_name(node) == "get" and node.args:
        return _text(node.args[0], ("state",))
    return False


def _steered(node):
    """Whether a value given as `found_policies`, or as the third argument of a step, is policies
    that the host built or changed: a literal, or a call of anything but `policies(cfg…)` or
    `parent_policies(cfg)` with a plain name. None and a bare name are not steered."""
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return True
    if isinstance(node, ast.Call):
        if _call_name(node) not in MAKERS:
            return True
        return not (node.args and isinstance(node.args[0], ast.Name))
    return False


def _places(nodes):
    """The decision places among `nodes`, as (kind, line) pairs."""
    found = []
    for node in nodes:
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Subscript):
            if isinstance(node.ctx, ast.Load) and _text(node.slice, FIELDS):
                found.append((READS_FIELD, line))
            elif _text(node.slice, COUNT_KEYS):
                found.append((KEEPS_COUNT, line))
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if name == "get" and node.args:
                if _text(node.args[0], FIELDS):
                    found.append((READS_FIELD, line))
                elif _text(node.args[0], COUNT_KEYS):
                    found.append((KEEPS_COUNT, line))
            if name in COUNTERS:
                found.append((KEEPS_COUNT, line))
            if name == "step" and len(node.args) >= 3 and _steered(node.args[2]):
                found.append((STEERS, line))
        elif isinstance(node, ast.Compare):
            for op, comparator in zip(node.ops, node.comparators, strict=False):
                if isinstance(op, (ast.In, ast.NotIn)) and _text(node.left, FIELDS):
                    found.append((READS_FIELD, line))
                elif isinstance(op, (ast.In, ast.NotIn)) and _text(node.left, COUNT_KEYS):
                    found.append((KEEPS_COUNT, line))
                values = _constants(comparator)
                if _state_read(node.left) and values and all(v in STATES for v in values):
                    found.append((COMPARES_STATE, line))
                    break
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=False):
                if _text(key, COUNT_KEYS):
                    found.append((KEEPS_COUNT, line))
                elif _text(key, ("auto_resolve",)) and not (
                    isinstance(value, ast.Constant) and value.value is False
                ):
                    found.append((SETS_AUTO, line))
        elif isinstance(node, ast.keyword):
            if node.arg in COUNT_KEYS:
                found.append((KEEPS_COUNT, line))
            elif node.arg == "found_policies" and _steered(node.value):
                found.append((STEERS, line))
    return found


def found_places(sources):
    """The functions of `sources` with a decision place, as {name: [(kind, line), ...]}. A
    function is named by its module and qualified name, as `host._RoundView.step`; the code
    outside any function is `<module>` of its module."""
    index = Index(sources)
    found = {}
    for function in index.functions.values():
        places = _places(function.nodes)
        if places:
            found[function.name] = places
    for module, tree in index.trees.items():
        places = _places(_own(SimpleNamespace(body=tree.body)))
        if places:
            found[f"{module}.<module>"] = places
    return found


def scan(sources):
    """How many decision places each function of `sources` has, for those with any."""
    return Counter({name: len(places) for name, places in found_places(sources).items()})


def sources(root=None):
    """The text of every module of `nexkit/` that this checks, by module name: all but the
    engine and the protocol, which decide. `github.py` is read too."""
    root = Path(root or ROOT / "nexkit")
    found = {}
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        if parts[0] in ("engine", "protocol"):
            continue
        if parts[-1] == "__init__" and len(parts) > 1:
            parts = parts[:-1]
        found[".".join(parts)] = path.read_text(encoding="utf-8")
    return found


def problems(found, allowed=None):
    """What is wrong with the places `found`: a function that `allowed` does not name, an entry
    that matches no place, and a count that differs from the entry's. `allowed` is ALLOWED."""
    allowed = ALLOWED if allowed is None else allowed
    advice = (
        "move the decision into the engine, as D20 says, or name the function in ALLOWED with "
        "its reason and its number of places"
    )
    found = dict(found)
    out = []
    for name in sorted(set(found) | set(allowed)):
        count = found.get(name, 0)
        if name not in allowed:
            out.append(f"{name} has {count} decision place(s) and is not allowed: {advice}")
        elif count == 0:
            out.append(f"{name} is allowed but matches no place: remove the entry")
        elif count != allowed[name][0]:
            out.append(
                f"{name} has {count} place(s), and ALLOWED says {allowed[name][0]}: {advice}"
            )
    return out
