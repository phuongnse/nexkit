"""The states of a work item and what moves it between them, as docs/engine-states.md#states says.

`step` takes one state document, one event and the host's policies, and answers the new state
and the actions the host carries out. It is pure: it reads no network, no clock and no file.
The time is the event's, and the protocol's schemas come in as `check`, the function that tells
how a value breaks one of them.
"""

from __future__ import annotations

import copy

from ..protocol.size import STATE_LIMIT, fit
from .accepts import Accepts
from .again import Again
from .common import (
    ACCEPT_WAITS,
    AGAIN,
    AGAIN_FOR,
    ANSWERED,
    BUDGET_TEXT,
    CHECKS_END,
    CHECKS_RETRY,
    CONFLICT_AT_ONCE,
    CONFLICTS,
    COUNTING,
    DEFAULTS,
    ENDS,
    FINAL,
    KEPT,
    MARKERS,
    NOW,
    OBSERVED,
    RECENT,
    RECORDS,
    ROUND,
    TIMED,
    UNTRUSTED,
    WORK,
    WRITERS,
    WRITES,
    EngineError,
    _bare,
    _closes,
    _most,
    _option,
    _question,
    blank,
    newest,
    observation,
    read_time,
    write_time,
)
from .events import Events
from .plans import Plans
from .plumbing import Plumbing
from .rounds import Rounds

# Every name this module held before its rules moved out, which callers still import from it.
__all__ = [
    "FINAL",
    "WORK",
    "AGAIN",
    "WRITES",
    "ROUND",
    "TIMED",
    "COUNTING",
    "CHECKS_END",
    "CHECKS_RETRY",
    "ACCEPT_WAITS",
    "RECENT",
    "UNTRUSTED",
    "DEFAULTS",
    "NOW",
    "KEPT",
    "CONFLICTS",
    "CONFLICT_AT_ONCE",
    "OBSERVED",
    "ENDS",
    "WRITERS",
    "ANSWERED",
    "BUDGET_TEXT",
    "AGAIN_FOR",
    "MARKERS",
    "RECORDS",
    "EngineError",
    "blank",
    "observation",
    "read_time",
    "write_time",
    "_bare",
    "_question",
    "_option",
    "_closes",
    "newest",
    "_most",
    "AFTER_END",
    "Step",
    "step",
    "_never_writes",
]


# Each part is one concern. The rules call each other as `self.<name>`, so the parts make up one
# object, and no two parts define the same name.
class Step(Plumbing, Events, Plans, Rounds, Accepts, Again):
    pass


# The events that a final item still takes: a reopen, and the results of what it asked for.
AFTER_END = ("reopened", "actionFinished", "actionLost")


def step(state, event, policies, check):
    """The new state and actions after `event`, whether anything changed, and why a request or
    a conflict observation started nothing: None, or `{reason, waitFor?}` (`_why`), or
    `{updateWithheld}` when a fix run's `setup` stop on a head behind its base started no update
    (`Step.setup_update`). `check(value,
    name, where)` tells how `value` breaks the protocol's schema `name`."""
    # The time is read once, before any rule runs: a time in another form is refused the same
    # way in every state.
    moment = read_time(event["at"], "event.at")
    if state is None:
        if event["kind"] != "created":
            raise EngineError("A work item's first event must be created.")
        state = blank(event["item"])
        before = None
    else:
        if event["item"] != state["item"]:
            raise EngineError("The event is about another work item.")
        before = state
        state = copy.deepcopy(state)
    work = Step(state, policies, check)
    work.moment = moment
    work.at = write_time(moment)
    handler = getattr(work, f"on_{event['kind']}", None)
    if handler is None:
        raise EngineError(f"No rule for the event {event['kind']}.")
    if before is not None and (
        event["id"] in before["recentEvents"]
        or event["kind"] == "created"
        or (work.final() and event["kind"] not in AFTER_END)
        or (not work.final() and event["kind"] == "reopened")
    ):
        changed = False
    else:
        changed = handler(event)
        # Even after an event that changed nothing else, so that a repeated observation
        # catches up (docs/engine-states.md#states).
        changed = work.reconcile() or changed
    if not changed:
        return before, [], False, _why(work, before, event, [])
    if work.review_only:
        _never_writes(work.actions)
    work.s["revision"] += 1
    work.s["recentEvents"] = [*work.s["recentEvents"], event["id"]][-RECENT:]
    if fit(work.s) is None:
        raise EngineError(f"The state document passes the limit of {STATE_LIMIT} bytes.")
    # The engine never answers a state its own schema refuses, such as more pending actions
    # than `maxItems` allows when a host never reports them: it refuses the event instead.
    found = check(work.s, "state.schema.json", "state")
    if found:
        raise EngineError(f"The answer would break the state's schema: {'; '.join(found[:3])}")
    why = _why(work, before, event, work.actions)
    if work.withheld:
        why = {**(why or {}), "updateWithheld": work.withheld}
    return work.s, work.actions, True, why


def _why(work, before, event, actions):
    """Why `event` started no agent run or checks, or no conflict round, for the step's answer
    (docs/engine-events.md#why-the-engine-starts-nothing): None for any event that has no
    reason, or that started what it asked for. The codes that describe the item come first, then
    the run that is pending, then the cause that a refusal point recorded."""
    kind = event["kind"]
    conflict = kind == "changeObserved" and event["conflicts"]
    if kind not in ("requested", "changesRequested") and not conflict:
        return None
    given = {action["kind"] for action in actions}
    if given & ({"runAgent", "replaceChange"} if conflict else {"runAgent", "runChecks"}):
        return None
    if before is not None and event["id"] in before["recentEvents"]:
        return {"reason": "duplicate"}
    if work.final():
        return {"reason": "ended"}
    if work.review_only and (
        conflict or kind == "changesRequested" or event["what"] not in ("review", "retry")
    ):
        return {"reason": "reviewOnly"}
    if conflict and work.conflict_why():
        return {"reason": work.conflict_why()}
    run = next((a for a in work.s["pending"] if a["kind"] in ("runAgent", "runChecks")), None)
    if run:
        return {
            "reason": "running" if run.get("started") else "notStarted",
            "waitFor": copy.deepcopy(run),
        }
    return {"reason": work.why or "wrongState"}


def _never_writes(actions):
    """A review-only item is never planned, changed, fixed, accepted or closed
    (docs/engine-states.md#states)."""
    for action in actions:
        if action["kind"] in (*WRITES, "close") or action.get("stage", "review") != "review":
            raise EngineError(f"A review-only item never gets {action['kind']}.")
