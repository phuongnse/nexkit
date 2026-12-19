"""The GitHub host's calls of the engine: what follows a plan is the engine's answer, which
autopilot and `route` carry out in the GitHub host's words. The decisions store their answer in
the item's group, on the item's stored state
(docs/github-host.md#take-and-store-events-one-at-a-time). A guard on the engine's
answer, active for the whole module, fails any `step` that NexKit's code asks for on another
state: the item's stored one, the state that the row's previous event gave, or the created
state in memory while nothing is stored."""

import base64
import contextlib
import copy
import inspect
import io
import json
import os
import subprocess
import sys
import tempfile
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import TestCase, mock

from nexkit import (
    agent,
    autopilot,
    cli,
    engine,
    host,
    item_state,
    maintain,
    program,
    progress,
    protocol,
    status,
)
from nexkit import config as configuration
from nexkit import report as reports
from nexkit import route as routes
from nexkit.github import GitHubError
from nexkit.protocol.size import LONGEST, MOST
from nexkit.report import NO_CHANGE_PLAN, TOO_LARGE, report
from nexkit.route import route
from nexkit.state import (
    PLAN_MARKER,
    answers_marker,
    empty_state,
    latest_plan,
    part_change_marker,
    part_change_record,
    plan_data,
    plan_data_record,
    plan_record,
    profile_record,
    questions,
    read_state,
    record_editors,
    render_run,
    render_state,
    run_comments,
)
from tests import engine_here, support
from tests.support import (
    BOT_LOGIN,
    FIX_OUTPUT,
    IMPLEMENT_OUTPUT,
    FakeGitHub,
    make_config,
    plan_running,
    play_resume,
    profile_config,
    saved_before_dispatch,
    shown,
    store_fields,
    store_pending,
)
from tests.test_autopilot import AutopilotCase, legacy_plan, pilot, plan_output
from tests.test_conformance import FIXTURES, event_of
from tests.test_engine_intake import example, finished
from tests.test_item_state import CREATED
from tests.test_item_state import step as engine_step
from tests.test_report import (
    HEAD,
    LIMIT,
    ONCE,
    TOKENS,
    WORKFLOW,
    ReportCase,
    decision,
    review_result,
)

# The engine's own answer, which a test that stands in for it calls.
ANSWER = program.call
STOP = {"action": "implement", "issue": 5}
ASKED = {
    "question": "Keep the cache?",
    "options": ["Keep it", "Drop it", "Close the issue"],
    "recommended": 1,
    "closes": 3,
}


# The guard of docs/github-host.md#take-and-store-events-one-at-a-time: a `step` that NexKit's code
# asks for gets only the item's stored state, the state the previous event of its row returned,
# or the created state in memory while nothing is stored.
REAL_REPLY = engine.reply
REAL_CREATED = host.created_state
STEP_CODE = host.step.__code__
FIND = item_state.find
VIOLATIONS = []
# What each item's last `step` returned and what its created state was, by (id of the client, item),
# with the client so that its id is not reused.
RETURNED = {}
FIRST_STATES = {}
PATCHERS = []


class StepGuardError(AssertionError):
    """A `step` that NexKit's code asked for on a state that no decision may send."""


def _guarded_created(gh, cfg, number, now=None):
    state = REAL_CREATED(gh, cfg, number, now)
    FIRST_STATES[(id(gh), str(number))] = (gh, json.loads(json.dumps(state)))
    return state


def _nexkit_stack(frame):
    """The frames from `frame` outward that belong to NexKit's code asking for a `step`: not the
    engine, the program transport or `host.step` itself."""
    stack = []
    while frame is not None:
        name = frame.f_globals.get("__name__", "")
        skipped = (
            not name.startswith("nexkit.")
            or name in ("nexkit.program", "nexkit.engine")
            or name.startswith("nexkit.engine.")
            or frame.f_code is STEP_CODE
        )
        if not skipped:
            stack.append(frame)
        frame = frame.f_back
    return stack


def _test_id(frame):
    while frame is not None:
        test = frame.f_locals.get("self")
        if isinstance(test, TestCase):
            return test.id()
        frame = frame.f_back
    return "outside a test"


def _holder(stack):
    """The first frame of `stack` whose locals hold both `gh` and `number`, or None. A set's
    `issubset` takes any iterable of the names: a dict's, and the list that a function frame's
    `f_locals.keys()` gives since Python 3.13 (PEP 667)."""
    return next((f for f in stack if {"gh", "number"}.issubset(f.f_locals)), None)


def _guarded_reply(call, data):
    if call != "step":
        return REAL_REPLY(call, data)
    frame = sys._getframe(1)
    stack = _nexkit_stack(frame)
    if not stack:
        return REAL_REPLY(call, data)  # A test asks the engine directly.
    request = json.loads(data)
    holder = _holder(stack)
    if holder is None:
        accepted, key = False, None
    else:
        key = (id(holder.f_locals["gh"]), str(holder.f_locals["number"]))
        accepted = False
    if not accepted and holder is not None:
        gh, number = holder.f_locals["gh"], holder.f_locals["number"]
        try:
            stored = FIND(gh.comments(number))[1]
        except Exception:  # A read that fails matches nothing.
            stored = object()
        state = request["state"]
        accepted = (
            state == stored
            or (key in RETURNED and state == RETURNED[key][1])
            or (stored is None and key in FIRST_STATES and state == FIRST_STATES[key][1])
        )
    if not accepted:
        event = request.get("event") or {}
        found = {
            "test": _test_id(frame),
            "event": f"{event.get('kind')} {event.get('id')}",
            "function": holder.f_code.co_name if holder is not None else stack[0].f_code.co_name,
        }
        VIOLATIONS.append(found)
        raise StepGuardError(
            f"{found['test']}: {found['function']} asked for a step on a state that is not the "
            f"item's stored one, the row's previous one, or the created state "
            f"({found['event']})"
        )
    answer = REAL_REPLY(call, data)
    if key is not None and isinstance(answer, dict) and "state" in answer:
        RETURNED[key] = (holder.f_locals["gh"], json.loads(json.dumps(answer["state"])))
    return answer


def setUpModule():
    for target, name, stand_in in (
        (engine, "reply", _guarded_reply),
        (host, "created_state", _guarded_created),
    ):
        patcher = mock.patch.object(target, name, stand_in)
        patcher.start()
        PATCHERS.append(patcher)


def tearDownModule():
    while PATCHERS:
        PATCHERS.pop().stop()
    RETURNED.clear()
    FIRST_STATES.clear()
    found = list(VIOLATIONS)
    VIOLATIONS.clear()
    if found:
        raise AssertionError(f"The guard failed {len(found)} step(s): {found}")


def seed(gh, cfg, number, now=None):
    """Store the first state of item `number` as `nexkit route` does before the item's first
    event (`host.store_created`), so that a decision starts from the stored state, and give
    what `item_state.read` then finds: (comment, state) at revision 1."""
    assert host.store_created(gh, cfg, number, now=now), f"#{number} already has its state"
    return item_state.read(gh, number)


def restate(gh, number, **fields):
    """Store `fields` over the state of item `number` at the next revision, as a decision
    that came before would have left it, and give the state stored."""
    read = item_state.read(gh, number)
    doc = {**copy.deepcopy(read[1]), **fields, "revision": read[1]["revision"] + 1}
    assert item_state.write(gh, number, doc, read), f"#{number}'s state moved"
    return item_state.read(gh, number)[1]


GOLDEN_STATES = {
    "plan": "planning.json",
    "implement": "working.json",
    "fix": "fixing.json",
    "review": "reviewing.json",
}


def engine_run(stage, version, ident="a2.1"):
    """The `runAgent` that the engine leaves pending for `stage`, as its golden state of that
    stage holds it, on the change `version` and named `ident`."""
    golden = ROOT / "tests" / "golden" / "state" / "v1" / GOLDEN_STATES[stage]
    [run] = [a for a in json.loads(golden.read_text())["pending"] if a["kind"] == "runAgent"]
    return {**copy.deepcopy(run), "changeVersion": version, "id": ident}


def stepped(gh, cfg, number, *events, kind="runAgent"):
    """Step the engine through `events` on item `number`, from its stored state or from
    `host.created_state` when none is stored, and store the answer at the next revision (1 when
    nothing was stored). An event that answers an action with no `action` names the pending
    action of `kind`. Gives the stored document."""
    read = item_state.read(gh, number)
    state = read[1] or host.created_state(gh, cfg, number)
    found = host.policies(cfg, host.item_profile(cfg, gh.comments(number)))
    for event in events:
        if event.get("action") is None and event["kind"] in ("actionFinished", "actionLost"):
            event = {**event, "action": host.pending_id(state, kind)}
        state = host.step(state, event, found)["state"]
    doc = {**state, "revision": read[1]["revision"] + 1 if read[1] else 1}
    assert item_state.write(gh, number, doc, read), f"#{number}'s state moved"
    return doc


def stage_untrusted_stop(gh, cfg, number, stage, pull, run, head=None):
    """The untrusted stop of item `number`'s `stage` round, stored as `report` stores it
    (`host.stage_untrusted`), on the state that holds the round's pending run. `run` is the
    number of the workflow run that stopped it, which names the event, as in `report`."""
    decision = {"issue": number, "action": stage, "pr": pull, "head": head}
    with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run)}):
        return host.stage_untrusted(gh, cfg, decision, "An edit stopped it.", write=True)


# The attention of an open pull request whose checks passed and whose accept a person decides.
ACCEPT_ATTENTION = {
    "reason": "accept",
    "text": "The change passed, and a person decides its accept.",
    "ref": None,
}


def round_stored(gh, cfg, number=5, pull=6, head=None, state="checking", pending=None, **fields):
    """Store item `number` with its round on the NexKit pull request `pull`: a change on its
    head (`head`, or the pull request's own head commit), the round started, no waits, and `state`
    (`checking` by default, with its checks pending). The document is the stored state, or
    `host.created_state` when none is stored, and it is written at revision 1 when nothing was
    stored, else at the next revision. `pending` is the outbox, given or set by `state`, and
    `rounds` in `fields` adds to the counts. Gives the document."""
    read = item_state.read(gh, number)
    doc = read[1] or host.created_state(gh, cfg, number)
    head = head or gh.pull(pull)["head"]["sha"]
    if pending is None:
        pending = [action("runChecks", "a2.1", changeVersion=head)] if state == "checking" else []
    rounds = fields.pop("rounds", {})
    doc = {
        **doc,
        "state": state,
        "change": {"id": str(pull), "version": head},
        "pending": pending,
        "waits": [],
        "rounds": {**doc["rounds"], "started": max(doc["rounds"]["started"], 1), **rounds},
        **fields,
        "revision": read[1]["revision"] + 1 if read[1] else 1,
    }
    assert item_state.write(gh, number, doc, read), f"#{number}'s state moved"
    return doc


def conflicting_round(gh, cfg, conflicts=0, number=5, pull=6, version=HEAD):
    """Item `number` after a fix round on `pull` ended on the commit `version`, which conflicts
    with its base branch, as the report leaves it: the agent's result stored
    (`host.round_published`), the `publish` of the stage pending, and `conflicts` conflict rounds
    used. Stores the round on `pull` first when nothing is stored."""
    if item_state.read(gh, number)[1] is None:
        round_stored(gh, cfg, number, pull, version)
    change = {"id": str(pull), "version": version}
    rounds = item_state.read(gh, number)[1]["rounds"]
    restate(
        gh,
        number,
        state="fixing",
        change=change,
        pending=[engine_run("fix", version)],
        rounds={**rounds, "conflicts": 0},
        recentEvents=[],
    )
    found = {"action": "fix", "issue": number, "pr": pull, "target": pull, "head": version}
    output = {"status": "done", "summary": "Fixed.", "checks_run": []}
    agent = {"status": "done", "output": output}
    assert not host.round_published(gh, cfg, found, pull, version, agent, None, True)
    return restate(gh, number, rounds={**rounds, "conflicts": conflicts})


def held_round(gh, cfg, back=None, number=5, pull=6, head=HEAD, ci_wait=None):
    """Store item `number`'s round on `pull`, held back by a label (`back`: 'fix', 'conflicts' or
    'merge') or waiting for the base branch's failure (`ci_wait`), in the shape the engine
    leaves for a round that a hold or a base failure holds back."""
    doc = host.created_state(gh, cfg, number)
    rounds = {**doc["rounds"], "started": 1}
    name = {"merge": "accepting", "conflicts": "checking"}.get(back, "fixing")
    waits = []
    if back is None:
        bug = str((ci_wait or {}).get("bug") or "none")
        waits = [{"id": "w1.1", "for": "baseFailure", "until": None, "on": bug}]
    if name == "fixing":
        rounds["due"] = True
    doc.update(
        state=name,
        change={"id": str(pull), "version": head},
        rounds=rounds,
        waits=waits,
        pending=[],
        hold=back is not None,
    )
    assert item_state.write(gh, number, doc, (None, None))
    return doc


def merging(gh, cfg, number=5, since=None, **fields):
    """Seed item `number` and store a merge that waits for required checks over it: `accepting`
    with its `requiredChecks` wait, and `checksSince` when `since` (a time) is given. `fields`
    replace stored fields, such as `observed` or `attention`. The change is the round's when the
    seeded state has none (`round_stored`)."""
    doc = seed(gh, cfg, number)[1]
    if doc["change"] is None:
        doc = round_stored(gh, cfg, number)
    version = doc["change"]["version"]
    wait = {"id": "w1.1", "for": "requiredChecks", "until": None, "on": None}
    stored = {"state": "accepting", "pending": [], "waits": [wait], "observed": None}
    if since is not None:
        stored["checksSince"] = {"version": version, "at": autopilot.iso(since)}
    return restate(gh, number, **{**stored, **fields})


def refused_merge(gh, cfg, number=5, **fields):
    """Seed item `number` and store a merge that GitHub refused, left to a person: `ready` with
    `acceptRefused`, and the observation of its head. `fields` replace stored fields. The change
    is the round's when the seeded state has none (`round_stored`)."""
    doc = seed(gh, cfg, number)[1]
    if doc["change"] is None:
        doc = round_stored(gh, cfg, number)
    version = doc["change"]["version"]
    seen = {"changeId": doc["change"]["id"], "version": version, "conflicts": False}
    seen.update(merged=False, empty=False)
    text = "The accept was refused."
    attention = {"reason": "acceptRefused", "text": text, "ref": None}
    stored = {"state": "ready", "pending": [], "attention": attention, "observed": seen}
    return restate(gh, number, **{**stored, **fields})


ROOT = Path(__file__).resolve().parent.parent


def action(kind, ident="a2.1", **fields):
    """An action of the outbox, as the engine leaves it: `kind` named `ident`, and `fields`."""
    return {"id": ident, "next": None, "kind": kind, **fields}


def part(key, title, needs=()):
    """A part of a `createParts` action, as the engine files it."""
    body = {"name": f"part-{key}", "ref": "1"}
    return {"key": key, "title": title, "body": body, "needs": list(needs)}


def split_stored(gh, cfg, parent):
    """The state of `parent` after its split filed its sub-issues on GitHub: `split`, waiting for
    its parts, with the end of each part that is already closed. The engine answers the
    `createParts` action with the sub-issues it names, then the end of each closed one. The
    parent's state is stored first, as `host.created_state` gives it, when none is stored."""
    subs = gh.sub_issues(parent)[: MOST["split"]]
    keys = range(1, len(subs) + 1)
    filing = action("createParts", "a2.1", parts=[part(k, f"Part {k}") for k in keys])
    if item_state.read(gh, parent)[1] is None:
        assert item_state.write(gh, parent, host.created_state(gh, cfg, parent), (None, None))
    # The split leaves no wait of its own: the engine adds the `parts` wait when the filing lands.
    restate(gh, parent, state="split", pending=[filing], parts=[], waits=[])
    named = [{"key": k, "item": str(s["number"])} for k, s in zip(keys, subs, strict=True)]
    filed = host._event(
        "actionFinished",
        parent,
        None,
        f"filed-{parent}",
        action=None,
        changeVersion=None,
        result={"parts": named},
    )
    events = [filed]
    for sub in subs:
        if sub["state"] == "closed":
            how = "dropped" if sub.get("state_reason") not in (None, "completed") else "accepted"
            end = f"ended-{parent}-{sub['number']}"
            events.append(
                host._event("partEnded", parent, None, end, part=str(sub["number"]), state=how)
            )
    return stepped(gh, cfg, parent, *events, kind="createParts")


def person_needed(reason, ident="a2.1"):
    """The `needPerson` action that the engine leaves in the outbox for `reason`."""
    return action("needPerson", ident, reason=reason, text="A person decides.", ref=None)


def planning_doc(doc=None):
    """A document of item 5 while its plan runs, which the engine's result of that plan answers:
    `doc`, or the created state of an item with no comments, whose plan is pending as `a1.1`."""
    if doc:
        doc = copy.deepcopy(doc)
    else:
        gh = FakeGitHub()
        gh.add_issue(5)
        doc = host.created_state(gh, make_config(), 5)
    doc.update(state="planning", pending=[engine_run("plan", None, "a1.1")])
    return doc


def runs_of(doc):
    """The stages of the agent runs that the outbox of the state `doc` holds."""
    return [a["stage"] for a in doc["pending"] if a["kind"] == "runAgent"]


def round_requests(answer):
    """The requests that a stand-in for the engine got during a round. The `created` requests
    that come first are the round's setup: `RoundCase.store_round` asks for them to store the
    round's first state before the report. Any later `created` request stays in the list."""
    requests = [call.args[1] for call in answer.call_args_list]
    while requests and requests[0].get("event", {}).get("kind") == "created":
        requests.pop(0)
    return requests


# The reason codes of the engine's step answer, from the protocol's schema.
REASON_CODES = protocol.load("calls/step.answer.schema.json")["properties"]["reason"]["enum"]


def missing(table, codes):
    """The codes of `codes` that the wording `table` has no entry for."""
    return [code for code in codes if code not in table]


def asked_step(answer):
    """The `step` requests that a stand-in for the engine's answer got, in order: a sweep's
    `sweep` request, which the engine gets beside them, has no event."""
    requests = [call.args[1] for call in answer.call_args_list]
    return [request for request in requests if request["call"] == "step"]


def carries_on_after_plan(gh, cfg, number, output):
    """`autopilot.carries_on` after a plan, as `report` runs it: the plan's result is sent once and
    stored (`host.plan_finished`), and `carries_on` reads that one answer. None of it when the
    engine refuses the result."""
    decision = {"issue": number, "pr": None, "action": "plan"}
    try:
        actions = host.plan_finished(gh, cfg, number, output, write=True)
    except host.Refused:
        actions = None
    return autopilot.carries_on(gh, cfg, decision, "planned", {"output": output}, planned=actions)


def comment_event(number, body, login="alice"):
    return {
        "action": "created",
        "issue": {"number": number},
        "comment": {
            "id": 77,
            "body": body,
            "user": {"login": login, "type": "User"},
            "author_association": "COLLABORATOR",
        },
    }


class HostCase(AutopilotCase):
    def setUp(self):
        # Not `AutopilotCase.setUp`: its helpers store the engine's answers to what they post,
        # and a test of this module stores its own states, except the classes that say so. A
        # field that `AutopilotCase.setUp` gains later must be added here too.
        self.gh = FakeGitHub()
        self.cfg = pilot()
        self.runs = 0
        self.stores_steps = False

    def plan(self, number, output=None, **run):
        """A plan run that posted a plan with the record of `output`."""
        self.run_comment(number, "plan", outcome="planned", **run)
        record = plan_data_record(output or {})
        return self.gh.comment(number, f"{PLAN_MARKER}\n## Plan\n\nAdd it.\n\n{record}")

    def plan_taken(self, number, plan, cfg=None, **run):
        """The engine's answers to a plan run whose plan comment `plan` is already posted: to its
        `requested` start, then to its result, which `stepped` stores. `run` is the run's marker
        fields. `cfg` is the configuration the engine answers with, `self.cfg` when none is
        given."""
        fields = {"what": "start", "by": None, "note": "", "plan": None, "title": "x"}
        requested = host._event("requested", number, None, f"start-{number}-1", **fields)
        result = {**host._result(number, plan, plan_data(plan), run), "action": None}
        return stepped(self.gh, cfg or self.cfg, number, requested, result)

    def plan_stored(self, number, output=None, cfg=None, **run):
        """A plan run that posted its plan, and whose result the engine has taken: the stored
        state after the plan (`plan_taken`). `cfg` is the configuration the engine answers with,
        `self.cfg` when none is given."""
        return self.plan_taken(number, self.plan(number, output, **run), cfg, **run)

    def answered(self, number):
        """Autopilot's answers comment, as it posts one before the plan they start."""
        record = {"answers": [{"question": ASKED["question"], "answer": "Keep it"}]}
        self.gh.comment(number, f"NexKit autopilot answers\n\n{answers_marker(record)}")

    def step(self, number, cfg=None):
        _, steps = autopilot.preview(self.gh, cfg or self.cfg)
        return {step["number"]: step for step in steps}[number]

    def requests(self, number, cfg=None):
        """The requests the engine gets while the sweep reads issue `number`."""
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            self.step(number, cfg)
        return asked_step(answer)


class RevisedSplitTest(HostCase):
    """The GitHub host carries out a revised split: the engine's `createParts` with `change` and
    `drop` (`autopilot.revise`), and tells the engine which dropped parts it kept."""

    PLAN_URL = "https://github.com/acme/app/issues/5#issuecomment-900"
    CAUSE = "https://github.com/acme/app/issues/5#issuecomment-800"
    # What the new plan lists: the first part changed, the second one kept as it is, a new one.
    START = {"basis": [0, 0], "target": 5, "note": "", "remember": {}}
    RECORDED = [
        {"title": "New first part", "body": "Do A better.", "depends_on": []},
        {"title": "Second part", "body": "Do B.", "depends_on": []},
        {"title": "Added part", "body": "Do C.\n<!-- nexkit:part 99 -->", "depends_on": [2]},
    ]

    def setUp(self):
        super().setUp()
        self.issue(5, labels=["area"])
        self.gh.issues[5]["id"] = 90005
        # Parts 6, 7 and 8 are autopilot's: 6 changes, 7 is dropped and 8 stays.
        for number in (6, 7, 8):
            self.part(number)
        seed(self.gh, self.cfg, 5)

    def part(self, number, **fields):
        body = f"<!-- nexkit:part 5 -->\nOld text of {number}.\n\nPart {number - 5} of #5."
        issue = self.gh.add_issue(
            number, title=f"Old {number}", body=body, user=BOT_LOGIN, milestone=1
        )
        issue.update(id=90000 + number, **fields)
        self.gh.parents[number] = 5

    def revision(self, change=("6",), drop=("7",), added=True, writer=""):
        """Store the state of the split parent as the new plan's revision leaves it, with its
        parts 6, 7 and 8 listed, and give the step that the host takes from it."""
        create = action(
            "createParts",
            "a2.1",
            parts=[
                {
                    "key": 3,
                    "title": "Added part",
                    "body": {"name": "part-3", "ref": "1"},
                    "needs": [],
                    "needsItems": ["8"],
                }
            ]
            if added
            else [],
            change=[
                {"item": item, "title": "New first part", "body": {"name": "part-1", "ref": "1"}}
                for item in change
            ],
            drop=[{"item": item} for item in drop],
        )
        wait = {"id": "w1.1", "for": "parts", "until": None, "on": None}
        parts = [{"item": str(n), "state": None} for n in (6, 7, 8)]
        doc = restate(
            self.gh, 5, state="split", pending=[create], parts=parts, waits=[wait], attention=None
        )
        plan = {"html_url": self.PLAN_URL}
        view = host._PlanView(
            self.gh.issue(5), plan, {"split": self.RECORDED}, {}, self.START, None, None, []
        )
        view.listed = [held["item"] for held in doc["parts"]]
        view.cause = self.CAUSE
        view.writer = writer
        return view.carry(doc["pending"], [], [])

    def carry_out(self, **kind):
        step = self.revision(**kind)
        self.assertEqual(step["state"], "revise")
        return autopilot.carry_out(self.gh, self.cfg, step, "nexkit.yml", "main")

    def stored_state(self):
        return item_state.read(self.gh, 5)[1]

    def test_it_rewrites_the_changed_part_files_the_added_one_and_closes_the_dropped_one(self):
        before = self.gh.issues[8]["body"]
        lines = self.carry_out()
        self.assertEqual(lines[0], "Revised the split of #5.")
        changed = self.gh.issues[6]
        self.assertEqual(changed["title"], "New first part")
        self.assertTrue(
            changed["body"].startswith("<!-- nexkit:part 5 -->\nDo A better.\n\nPart 1 of #5")
        )
        self.assertIn(f"[its plan]({self.PLAN_URL})", changed["body"])
        [note] = self.gh.comments_matching(6, "rewrote the title and text of this part")
        self.assertIn(f"[the new plan of #5]({self.PLAN_URL})", note["body"])
        self.assertIn(f"[the change of #5]({self.CAUSE})", note["body"])
        # The new part is a sub-issue with the parent's milestone and labels, blocked by part 8.
        added = self.gh.issues[9]
        self.assertEqual(self.gh.parents[9], 5)
        self.assertEqual(added["title"], "Added part")
        self.assertEqual((added["milestone"], added["labels"]), ({"number": 1}, [{"name": "area"}]))
        self.assertEqual(self.gh.blockers[9], [8])
        # The agent's text cannot open another marker.
        self.assertTrue(added["body"].startswith("<!-- nexkit:part 5 -->\nDo C."))
        self.assertEqual(added["body"].count("<!-- nexkit:part"), 1)
        # The dropped part closes as not planned, with a comment that says why.
        self.assertEqual(
            (self.gh.issues[7]["state"], self.gh.issues[7]["state_reason"]),
            ("closed", "not_planned"),
        )
        self.assertTrue(self.gh.comments_matching(7, "closes this part as not planned"))
        self.assertEqual(self.gh.issues[8]["body"], before)
        self.assertEqual(self.gh.comments(8), [])
        # The parent's record lists them, and the engine has the result.
        [record] = self.gh.comments_matching(5, "revised the split of this issue")
        for line in ("Changed: #6", "Added: #9", "Dropped: #7"):
            self.assertIn(line, record["body"])
        doc = self.stored_state()
        self.assertEqual([a["kind"] for a in doc["pending"]], [])
        self.assertEqual([held["item"] for held in doc["parts"]], ["6", "7", "8", "9"])
        self.assertIsNone(doc.get("attention"))

    def test_an_added_part_is_blocked_by_the_outside_issues_it_names_and_the_parts_it_needs(self):
        self.gh.add_issue(3, user="alice")
        self.gh.add_issue(4, state="closed", reason="completed", user="alice")
        # Part 8 is a part of the split: naming it adds no second mark.
        added = {**self.RECORDED[2], "prerequisites": [3, 8, 4, 99]}
        self.RECORDED = [*self.RECORDED[:2], added]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.carry_out()
        self.assertEqual(self.gh.blockers[9], [8, 3])
        printed = out.getvalue()
        for number in (8, 4, 99):
            self.assertIn(f"Left out #{number} as a prerequisite of #5", printed)
        self.assertNotIn("Left out #3 ", printed)

    def test_a_dropped_part_with_an_open_pull_request_stays_open_and_asks_a_person(self):
        self.gh.add_pull(20, 7)
        self.carry_out()
        self.assertEqual(self.gh.issues[7]["state"], "open")
        self.assertEqual(self.gh.pulls[20]["state"], "open")
        self.assertTrue(self.gh.comments_matching(7, "keeps this part open"))
        self.assertIn("Kept: #7", self.gh.comments_matching(5, "revised the split")[0]["body"])
        doc = self.stored_state()
        self.assertEqual(doc["state"], "split")
        self.assertEqual(doc["attention"]["reason"], "splitIncomplete")
        self.assertEqual(doc["attention"]["ref"], "7")

    def test_a_dropped_part_whose_implement_run_is_under_way_stays_open(self):
        self.gh.runs[777] = {"id": 777, "status": "in_progress"}
        url = "https://github.com/acme/app/actions/runs/777"
        self.gh.comment(7, render_run({"url": url, "command": "go", "status": "running"}, "On it."))
        self.carry_out()
        self.assertEqual(self.gh.issues[7]["state"], "open")
        self.assertEqual(self.stored_state()["attention"]["ref"], "7")

    def test_a_part_that_ended_is_never_touched(self):
        for number in (6, 7):
            self.gh.issues[number].update(state="closed", state_reason="completed")
            self.gh.comment(number, "Merged.")
        self.gh.add_pull(20, 6, state="closed")
        self.gh.pulls[20]["merged_at"] = "2026-01-02T00:00:00Z"
        before = copy.deepcopy((self.gh.issues[6], self.gh.issues[7], self.gh.pulls[20]))
        comments = [self.gh.comments(6), self.gh.comments(7)]
        self.carry_out(change=("6",), drop=("6", "7"))
        self.assertEqual(before, (self.gh.issues[6], self.gh.issues[7], self.gh.pulls[20]))
        self.assertEqual(comments, [self.gh.comments(6), self.gh.comments(7)])
        self.assertEqual(self.gh.issues[7]["state_reason"], "completed")
        # The parts that it adds are still filed.
        self.assertEqual(self.gh.parents[21], 5)
        self.assertEqual(self.gh.issues[21]["title"], "Added part")

    def test_a_part_that_autopilot_did_not_file_is_never_touched(self):
        self.gh.issues[6]["body"] = "A person's part."
        self.gh.issues[7]["user"] = {"login": "alice"}
        self.carry_out()
        self.assertEqual(
            (self.gh.issues[6]["title"], self.gh.issues[7]["state"]), ("Old 6", "open")
        )

    def test_the_apps_rewrite_of_a_part_is_no_change_of_a_person(self):
        self.carry_out()
        self.assertEqual(autopilot.issue_changes(self.gh, 6, None), [])
        self.assertEqual(autopilot.issue_changes(self.gh, 9, None), [])
        # Nothing of it reaches the engine as a person's change either.
        seed(self.gh, self.cfg, 6)
        self.assertEqual(self.taken_events(6), [])
        # A person's edit of the same text is taken as one.
        self.gh.edit_issue(6, "Do it another way.", login="alice", at="2026-01-03T00:00:00Z")
        self.assertEqual(self.taken_events(6), ["textChanged"])

    def test_a_part_that_it_rewrites_carries_the_writers_change_in_a_marker_only_it_reads(self):
        # The parts have their state before the revision, as parts that were planned do.
        seed(self.gh, self.cfg, 6)
        seed(self.gh, self.cfg, 8)
        self.carry_out(writer="alice")
        [note] = self.gh.comments_matching(6, "rewrote the title and text of this part")
        record = part_change_record(note)
        self.assertEqual(
            record,
            {"parent": 5, "writer": "alice", "cause": self.CAUSE, "what": ["title", "text"]},
        )
        # The marker ends the comment, and it is the only one: the plan's text opens none.
        self.assertTrue(note["body"].rstrip().endswith("-->"))
        self.assertEqual(note["body"].count("<!-- nexkit:"), 1)
        # Only the part that the revision rewrote has one.
        for untouched in (7, 8):
            self.assertFalse(self.gh.comments_matching(untouched, "nexkit:part-change"))
        # The part's own state takes it as that writer's change of the part, and nothing else.
        self.assertEqual(self.taken_events(6), ["textChanged"])
        self.assertEqual(self.taken_events(8), [])
        # A person's edit of the marker comment, even of one character, voids it.
        note["editors"] = ["mallory"]
        self.assertIsNone(part_change_record(note))

    def test_a_rewrite_with_no_writer_to_name_leaves_the_part_with_no_marker(self):
        seed(self.gh, self.cfg, 6)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.carry_out()
        self.assertIn("::warning::", out.getvalue())
        self.assertEqual(self.gh.issues[6]["title"], "New first part")
        [note] = self.gh.comments_matching(6, "rewrote the title and text of this part")
        self.assertNotIn("nexkit:part-change", note["body"])
        self.assertEqual(self.taken_events(6), [])

    def taken_events(self, number):
        """The kinds of the events that `take` sends to the engine, which stands still."""
        events = []

        def step(state, event, found_policies):
            events.append(event["kind"])
            return {"state": state, "actions": [], "changed": False}

        with mock.patch.object(host, "step", step):
            host.take(self.gh, self.cfg, number)
        return events

    def test_a_revision_that_failed_partway_does_not_file_its_parts_twice(self):
        with mock.patch.object(self.gh, "rewrite_issue", side_effect=GitHubError(500, "no")):
            lines = self.carry_out()
        self.assertEqual(lines, ["Could not revise the split of #5: GitHub API 500: no"])
        self.assertEqual(sorted(self.gh.parents), [6, 7, 8, 9])
        self.carry_out()
        self.assertEqual(sorted(self.gh.parents), [6, 7, 8, 9])
        self.assertEqual(self.gh.issues[6]["title"], "New first part")
        self.assertEqual(
            [held["item"] for held in self.stored_state()["parts"]], ["6", "7", "8", "9"]
        )

    def test_it_keeps_a_dependabot_marker_of_a_part(self):
        marker = "<!-- nexkit:dependabot-part GHSA-aaaa-bbbb-cccc -->"
        self.gh.issues[6]["body"] = f"<!-- nexkit:part 5 -->\n{marker}\nOld text."
        self.gh.issues[5]["body"] = "<!-- nexkit:dependabot GHSA-aaaa-bbbb-cccc 1 -->\nFix it."
        self.gh.issues[5]["user"] = {"login": BOT_LOGIN}
        self.carry_out()
        self.assertTrue(
            self.gh.issues[6]["body"].startswith(f"<!-- nexkit:part 5 -->\n{marker}\nDo A better.")
        )
        self.assertIn(marker, self.gh.issues[9]["body"])


class RoundCase(ReportCase):
    """A NexKit pull request whose round is on its way when `run_report` runs. The state of the
    round is stored first: `checking` with the checks pending after a
    round that published, or the stage that the round runs. The report then runs on that state."""

    STAGE_STATES = {"implement": ("working", "implement"), "fix": ("fixing", "fix")}

    def store_round(self, d=None, cfg=None, head=HEAD, published=True):
        if item_state.read(self.gh, 5)[1] is not None:
            return
        d = d or decision()
        doc = host.created_state(self.gh, cfg or make_config(), 5)
        rounds = {**doc["rounds"], "started": 1}
        if d.get("auto"):
            rounds["automatic"] = True
        if published or d["action"] == "review":
            state = "checking"
            pending = [action("runChecks", "a2.1", changeVersion=head)]
        else:
            name, stage = self.STAGE_STATES[d["action"]]
            state, pending = name, [engine_run(stage, head)]
        doc = {
            **doc,
            "state": state,
            "change": {"id": "6", "version": head},
            "rounds": rounds,
            "waits": [],
            "pending": pending,
        }
        assert item_state.write(self.gh, 5, doc, (None, None))

    def run_report(
        self,
        d=None,
        cfg=None,
        published=True,
        head=HEAD,
        needs_review=None,
        start=False,
        stored=False,
    ):
        if published or stored or start:
            self.store_round(d, cfg, head, published)
        return super().run_report(d, cfg, published, head, needs_review, start, stored)

    def reopened(self, cfg, d=None):
        """`ReportCase.reopened`, with the reopened round stored as its fix round on its way: the
        import of the reopened item held that round, and the created state holds none."""
        super().reopened(cfg, d)
        for comment in list(self.gh.issue_comments[5]):
            if item_state.PREFIX in comment["body"]:
                self.gh.issue_comments[5].remove(comment)
        self.store_round(d, cfg, published=False)


class AfterPlanTest(HostCase):
    def stored(self, number=5, **fields):
        """Store `fields` over the item's state at the next revision, as the engine's answer after
        the plan leaves it: what the sweep carries out. The item's first state is stored first
        when none is."""
        if item_state.read(self.gh, number)[1] is None:
            seed(self.gh, self.cfg, number)
        return restate(self.gh, number, **fields)

    def test_the_engine_hears_the_plan_s_result_or_the_comment_after_it(self):
        self.issue(5)
        self.plan(5, {"questions": [ASKED]})
        plan_running(self.gh, self.cfg, 5)
        # The plan's result is the sweep's last request, and the engine's answer to it is stored
        # before a person comments.
        request = self.requests(5)[-1]
        self.assertEqual(request["event"]["kind"], "actionFinished")
        self.assertEqual(request["state"]["state"], "planning")
        self.assertEqual(request["state"]["title"], "Issue 5")
        self.assertEqual(request["policies"]["planApproval"], "autoWhenClean")
        stepped(self.gh, self.cfg, 5, request["event"])
        self.gh.human_comment(5, "Keep it, but only for a day.")
        [request] = self.requests(5)
        self.assertEqual(request["event"]["kind"], "commented")
        self.assertEqual(request["state"]["state"], "awaitingApproval")
        self.gh.human_comment(5, "Close the issue")
        [request] = self.requests(5)
        self.assertEqual(request["event"]["kind"], "answered")
        self.assertEqual(request["event"]["answers"], [{"question": 1, "option": 3}])
        self.assertEqual(request["event"]["by"]["role"], "writer")
        step = self.step(5)
        self.assertEqual((step["state"], step["answer"]), ("close", "Close the issue"))

    def test_a_reader_s_closing_comment_plans_again_instead_of_closing(self):
        self.issue(5)
        self.plan_stored(5, {"questions": [ASKED]})
        self.gh.human_comment(5, "Close the issue", login="bob")
        [request] = self.requests(5)
        self.assertEqual(request["event"]["kind"], "answered")
        self.assertEqual(request["event"]["by"]["role"], "reader")
        step = self.step(5)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))

    def test_answers_follow_the_answers_policy_once_in_a_row(self):
        self.issue(5)
        self.plan_stored(5, {"questions": [ASKED]})
        self.assertEqual(self.step(5)["reason"], autopilot.QUESTIONS_REASON)
        cfg = pilot(answer="recommended")
        self.issue(6)
        self.plan(6, {"questions": [ASKED]})
        # The sweep plays the plan's result under the policy, as the plan's run leaves it.
        plan_running(self.gh, cfg, 6)
        step = self.step(6, cfg)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(step["answers"], [{"question": ASKED["question"], "answer": "Keep it"}])
        self.answered(6)
        # The answered plan asked again: the engine records the answers as asked, and the
        # policy does not answer a second time.
        plan_running(self.gh, cfg, 6, asked=["answers"])
        self.plan(6, {"questions": [ASKED]})
        self.assertEqual(self.step(6, cfg)["reason"], autopilot.REPEATED)
        self.assertIn("answers", self.requests(6, cfg)[0]["state"]["asked"])

    def test_a_plan_whose_recommended_answer_only_closes_needs_a_person_at_its_report(self):
        cfg = make_config(autopilot={"enabled": True, "answer": "recommended"}, notify=["olivia"])
        self.issue(5)
        output = plan_output(questions=[{**ASKED, "recommended": 3}])
        plan_running(self.gh, cfg, 5)
        result = self.report_plan(cfg, output)
        self.assertIn("answer the plan's questions", result["attention"])
        self.assertNotIn("carries on", result["summary"])
        self.assertEqual(len(self.gh.comments_matching(5, "@olivia a person is needed")), 1)

    def test_the_sweep_waits_with_the_reason_the_plan_s_run_recorded(self):
        cfg = pilot(answer="recommended")
        closing = {"questions": [{**ASKED, "recommended": 3}]}
        self.issue(5)
        self.plan(5, closing, attention="answer the questions")
        plan_running(self.gh, cfg, 5)
        step = self.step(5, cfg)
        self.assertEqual((step["state"], step["reason"]), ("waits", "answer the questions"))
        self.assertTrue(step["person"])
        # A run from before the report named it records none.
        self.issue(6)
        self.plan(6, closing)
        plan_running(self.gh, cfg, 6)
        step = self.step(6, cfg)
        self.assertEqual((step["state"], step["reason"]), ("waits", autopilot.CLOSE_UNFOUNDED))
        self.assertTrue(step["person"])

    def test_a_plan_from_before_its_record_is_read_by_its_run(self):
        self.issue(5)
        self.planned(5, attention="answer the questions")
        plan_running(self.gh, self.cfg, 5)
        self.assertEqual(self.step(5)["reason"], "answer the questions")
        self.issue(6)
        self.planned(6)
        plan_running(self.gh, self.cfg, 6)
        self.assertEqual(self.step(6)["command"], "go")

    def test_the_parts_filed_are_those_the_engine_files(self):
        self.issue(5)
        split = [
            {"title": "First", "body": "One.", "depends_on": []},
            {"title": "Second", "body": "Two.", "depends_on": [1]},
        ]
        self.plan_stored(5, {"too_large": True, "split": split})
        self.assertEqual(self.step(5)["parts"], split)
        # The parts are the ones the engine's createParts names, in its order.
        self.stored(state="split", pending=[action("createParts", parts=[part(2, "Second")])])
        self.assertEqual(self.step(5)["parts"], [split[1]])

    SPLIT = [
        {"title": "First part", "body": "Do A.", "depends_on": []},
        {"title": "Second part", "body": "Do B.", "depends_on": [1]},
    ]

    def timed_out_plan(self):
        """An issue whose pull request's fix round ran out of time, and the too-large plan that
        autopilot asked for after it. The round is stored on its way, and the engine answers its
        time-out, which asks for a split."""
        self.issue(5)
        self.gh.add_pull(9, 5)
        head = self.gh.pulls[9]["head"]["sha"]
        doc = host.created_state(self.gh, self.cfg, 5)
        doc = {
            **doc,
            "state": "fixing",
            "change": {"id": "9", "version": head},
            "pending": [engine_run("fix", head)],
        }
        assert item_state.write(self.gh, 5, doc, (None, None))
        # Autopilot reads the round on pull request 9 to decide whether the pull request is active.
        timed_out = {"round": 2, "trigger": "fix", "status": "failure", "url": "u"}
        self.gh.comment(9, render_run({**timed_out, "outcome": "agent_error", "timed_out": True}))
        timed = {**host._stop_event(5, "run-9", head, None, True), "action": None}
        stored = stepped(self.gh, self.cfg, 5, timed)
        asked = sorted(stored["asked"])
        self.assertEqual((stored["state"], asked), ("planning", ["split", "supersede"]))
        self.sweep()
        self.assertEqual(self.started(), [("plan", 5)])
        self.plan(5, {"too_large": True, "split": self.SPLIT})

    def test_the_plan_after_a_timed_out_round_goes_to_the_engine_with_its_pull_request(self):
        self.timed_out_plan()
        request = self.requests(5)[-1]
        self.assertIn("supersede", request["state"]["asked"])
        head = self.gh.pulls[9]["head"]["sha"]
        self.assertEqual(request["state"]["change"], {"id": "9", "version": head})

    def test_a_split_of_a_pull_request_s_issue_needs_the_engine_to_withdraw_the_change(self):
        self.timed_out_plan()
        parts = [part(1, "First part"), part(2, "Second part", [1])]
        create = action("createParts", parts=parts)
        withdraw = action("withdrawChange", "a2.2", changeId="9", reason="The parts carry it.")
        self.stored(state="split", pending=[create])
        step = self.step(5)
        self.assertEqual(step["state"], "waits")
        self.assertIn("refused to decide", step["reason"])
        self.assertIn("without withdrawing pull request #9", step["reason"])
        # Another change than the issue's pull request is not carried out.
        restate(self.gh, 5, pending=[create, {**withdraw, "changeId": "10"}])
        self.assertIn("refused to decide", self.step(5)["reason"])
        restate(self.gh, 5, pending=[create, withdraw])
        step = self.step(5)
        self.assertEqual((step["state"], step["pull"]), ("split", 9))
        self.sweep()
        self.assertEqual(self.gh.pulls[9]["state"], "closed")
        self.assertTrue(self.gh.comments_matching(9, "Superseded by"))

    def test_each_reason_the_engine_waits_for_is_said_in_the_github_host_s_words(self):
        self.issue(5)
        self.plan(5)
        self.stored()
        for reason, text in (
            ("approval", TOO_LARGE),
            ("askedAgain", autopilot.REPEATED),
            ("closeRecommended", autopilot.CLOSE_UNFOUNDED),
        ):
            with self.subTest(reason=reason):
                restate(self.gh, 5, state="awaitingApproval", pending=[person_needed(reason)])
                self.assertEqual(self.step(5)["reason"], text)
        # A reason the host has no words for is refused, for that issue alone.
        restate(self.gh, 5, pending=[person_needed("accept")])
        self.assertIn("refused to decide", self.step(5)["reason"])

    def test_a_stored_state_with_nothing_to_carry_out_waits_for_a_person_with_the_reason(self):
        self.issue(5)
        self.plan(5)
        self.stored(state="awaitingApproval", pending=[])
        step = self.step(5)
        self.assertEqual((step["state"], step["person"]), ("waits", True))
        self.assertIn("refused to decide", step["reason"])
        self.assertIn("holds nothing to carry out after its plan", step["reason"])

    def test_a_start_past_max_parallel_waits_and_nothing_is_stored(self):
        self.issue(5)
        self.issue(6)
        self.plan_stored(5)
        self.plan_stored(6)
        cfg = pilot(max_parallel=1)
        self.assertEqual(self.step(5, cfg)["command"], "go")
        step = self.step(6, cfg)
        self.assertEqual((step["state"], step["person"]), ("waits", False))
        self.assertIn("max_parallel", step["reason"])
        stored = {number: item_state.read(self.gh, number) for number in (5, 6)}
        self.sweep(cfg)
        self.assertEqual(self.started(), [("go", 5)])
        for number in (5, 6):
            self.assertEqual(item_state.read(self.gh, number), stored[number])


class RequirementsNoteTest(HostCase):
    """The note of the fix round that carries a writer's change of requirements onto an open pull
    request (`host.requirements_note`) holds a writer's edit of the plan comment too."""

    WRITTEN = f"{PLAN_MARKER}\n## Plan\n\n### Acceptance criteria\n\n- [ ] It works."
    EDITED = WRITTEN.replace("It works.", "It works fast.")
    SINCE = "2026-01-01T12:00:00Z"

    def edited(self, opened, at="2026-01-02T00:00:00Z"):
        """Issue 5, its plan comment that `olivia` edited at `at`, and pull request 6 that opened
        at `opened`."""
        self.issue(5)
        self.gh.add_issue(6, title="Fix", user=BOT_LOGIN)
        self.gh.add_pull(6, 5)
        self.gh.pulls[6]["created_at"] = opened
        revisions = [(BOT_LOGIN, self.WRITTEN, "2026-01-01T00:00:00Z"), ("olivia", self.EDITED, at)]
        comment = self.gh.comment(5, self.EDITED)
        comment["editors"] = record_editors([(who, text) for who, text, _ in revisions])
        comment["revisions"] = revisions
        return comment

    def note(self, since=SINCE):
        comments = self.gh.comments(5)
        return host.requirements_note(self.gh, 5, comments, self.gh.comments(6), since, 6)

    def test_the_note_holds_the_diff_and_the_newest_change_names_the_plan_comment(self):
        comment = self.edited(self.SINCE)
        note, newest = self.note()
        self.assertEqual(newest, ("olivia", comment["html_url"], "edited the plan"))
        self.assertIn("`@olivia` Edited NexKit's plan comment", note)
        self.assertIn("-- [ ] It works.\n+- [ ] It works fast.", note)

    def test_an_edit_before_the_pull_request_or_before_the_change_is_no_part_of_it(self):
        self.edited("2026-01-03T00:00:00Z")
        self.assertEqual(self.note(), ("", None))
        self.gh = FakeGitHub()
        self.edited(self.SINCE)
        self.assertEqual(self.note("2026-01-03T00:00:00Z"), ("", None))

    def test_a_part_changes_phrase_names_the_chain_of_changes_above_it(self):
        link = "https://github.com/acme/app/issues/5#issuecomment-31"
        change = {"what": "part", "issue": 8, "parent": 6, "cause": link, "chain": []}
        # A first-level change, or a record of before chains, reads as it did.
        self.assertEqual(host._edited_phrase(change), "changed #6, so this part changed")
        without = {key: value for key, value in change.items() if key != "chain"}
        self.assertEqual(host._edited_phrase(without), "changed #6, so this part changed")
        one = {"issue": 5, "link": link}
        change["chain"] = [one]
        self.assertEqual(
            host._edited_phrase(change), "changed #5, so part #6 changed, so this part changed"
        )
        change.update(parent=7, chain=[one, {"issue": 6, "link": ""}])
        self.assertEqual(
            host._edited_phrase(change),
            "changed #5, so part #6 changed, so part #7 changed, so this part changed",
        )
        self.assertEqual(host._edited_phrase({"what": "text"}), "edited the issue")


class CommentEditTest(HostCase):
    """An author's edit of their own comment on an issue counts as a new comment
    (`autopilot.comment_changes`): `take` and the sweep's step after a plan send it as a
    `commented` event of a writer, and NexKit adds 👀 to each comment it takes as a change."""

    EDITED = "2026-01-02T00:00:00Z"
    OLD, NEW = "Names have at most 200 characters.", "Names have at most 300 characters."

    def setUp(self):
        super().setUp()
        self.cfg = pilot(answer="recommended")

    def after_plan(self, number, **options):
        comments = self.gh.comments(number)
        plan = latest_plan(comments)
        run = {"url": "https://github.com/acme/app/actions/runs/1", "command": "plan"}
        start = {"basis": "b", "target": number, "note": "", "remember": {}}
        return host.after_plan(
            self.gh, self.cfg, self.gh.issues[number], plan, run, {}, start, comments, **options
        )

    def spied(self):
        seen, real = [], host.step

        def spy(state, event, found_policies):
            found = real(state, event, found_policies)
            seen.append(event)
            return found

        return seen, spy

    def planned(self, number, body=None, **comment):
        """An issue with a collaborator's comment, then its plan, whose run is on its way."""
        self.issue(number)
        remark = self.gh.human_comment(number, body or self.OLD, **comment)
        self.plan(number)
        plan_running(self.gh, self.cfg, number)
        return remark

    def sent_after_plan(self, number):
        """The kinds and ids of the events that the step after the plan sends the engine, which
        stores its answers."""
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.after_plan(number, write=True)
        return [(event["kind"], event["id"]) for event in seen if event["kind"] != "actionFinished"]

    def test_an_author_s_own_edit_after_the_plan_plans_again_and_its_comment_gets_eyes(self):
        remark = self.planned(7)
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        seconds = int(datetime.fromisoformat(self.EDITED.replace("Z", "+00:00")).timestamp())
        name = f"comment-edit-{seconds}"
        self.assertEqual(self.sent_after_plan(7), [("commented", name)])
        step = self.after_plan(7, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(step["reason"], "`@alice` edited their comment after the plan")
        self.assertEqual(step["cause"], remark["html_url"])
        self.assertEqual(self.gh.reactions, [(remark["id"], "eyes")])
        # The stored state took it: it is sent once.
        self.assertEqual(self.sent_after_plan(7), [])

    def test_the_reason_of_a_plan_that_replaced_a_lost_go_names_the_comment_s_author(self):
        remark = self.planned(7)
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        reason, fields = host._replaced_reason(self.gh, 7)
        self.assertEqual(reason, "`@alice` edited their comment after the plan")
        self.assertEqual(fields, {"cause": remark["html_url"]})

    def test_a_preview_adds_no_reaction(self):
        remark = self.planned(7)
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        step = self.after_plan(7)
        self.assertEqual(step["reason"], "`@alice` edited their comment after the plan")
        self.assertEqual(self.gh.reactions, [])

    def test_a_newer_comment_is_the_change_that_the_step_names(self):
        remark = self.planned(7)
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        newer = self.gh.human_comment(7, "Make it slow.", login="olivia", at="2026-01-03T00:00:00Z")
        self.assertEqual(self.sent_after_plan(7), [("commented", host.event_id("comment", newer))])

    def test_the_edit_of_a_comment_posted_after_the_plan_is_that_comment_s_text(self):
        self.planned(7)
        later = self.gh.human_comment(7, self.OLD, at=self.EDITED)
        self.gh.edit_comment(later, self.NEW, at="2026-01-03T00:00:00Z")
        # The comment counts with the text it has now, and its edit adds nothing.
        self.assertEqual(self.sent_after_plan(7), [("commented", host.event_id("comment", later))])

    def uncounted(self, **options):
        """The events that the step after the plan sends for an edit that `options` describe,
        of a comment of alice's that she posted before the plan."""
        number = 8 + len(self.gh.issues)
        remark = self.planned(number, options.pop("old", self.OLD))
        self.gh.edit_comment(remark, options.pop("new", self.NEW), **{"at": self.EDITED, **options})
        return self.sent_after_plan(number)

    def test_an_edit_by_someone_else_starts_nothing(self):
        self.assertEqual(self.uncounted(login="olivia"), [])

    def test_an_edit_of_a_comment_whose_author_cannot_write_starts_nothing(self):
        number = 20
        remark = self.planned(number, login="bob")
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        self.assertEqual(self.sent_after_plan(number), [])

    def test_an_edit_of_formatting_whitespace_or_checkboxes_starts_nothing(self):
        self.assertEqual(self.uncounted(new="Names have  at most **200** characters."), [])
        self.assertEqual(
            self.uncounted(
                old="- [ ] Names have at most 200.", new="- [x] Names have at most 200."
            ),
            [],
        )

    def test_an_edit_of_a_command_starts_nothing(self):
        self.assertEqual(
            self.uncounted(old="/nexkit plan Keep it", new="/nexkit plan Keep it, short"), []
        )
        self.assertEqual(self.uncounted(new="/nexkit plan " + self.NEW), [])
        self.assertEqual(self.uncounted(old="/nexkit go", new=self.NEW), [])

    def test_an_edit_of_a_comment_of_a_bot_starts_nothing(self):
        number = 21
        self.issue(number)
        robot = self.gh.human_comment(number, self.OLD, login="some-app[bot]")
        robot["user"]["type"] = "Bot"
        self.plan(number, {"questions": [ASKED]})
        plan_running(self.gh, self.cfg, number)
        self.gh.edit_comment(robot, self.NEW, at=self.EDITED)
        self.assertEqual(self.sent_after_plan(number), [])

    def test_an_edit_of_a_comment_of_a_non_collaborator_starts_nothing(self):
        number = 22
        remark = self.planned(number, association="NONE")
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        self.assertEqual(self.sent_after_plan(number), [])

    def test_an_edit_before_the_plan_starts_nothing(self):
        number = 23
        self.issue(number)
        remark = self.gh.human_comment(number, self.OLD, at="2025-12-01T00:00:00Z")
        self.gh.edit_comment(remark, self.NEW, at="2025-12-02T00:00:00Z")
        self.plan(number, {"questions": [ASKED]})
        plan_running(self.gh, self.cfg, number)
        self.assertEqual(self.sent_after_plan(number), [])

    def test_a_comment_whose_edit_history_is_incomplete_counts_for_nothing(self):
        remark = self.planned(7)
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        out = io.StringIO()
        with mock.patch.object(self.gh, "comment_revisions", return_value=None):
            with contextlib.redirect_stdout(out):
                self.assertEqual(self.sent_after_plan(7), [])
        self.assertIn(f"edit history of comment {remark['id']} is incomplete", out.getvalue())

    def test_an_edit_whose_text_github_did_not_give_counts_as_a_change(self):
        remark = self.planned(7)
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        remark["revisions"][-1] = ("alice", None, self.EDITED)
        [(kind, _)] = self.sent_after_plan(7)
        self.assertEqual(kind, "commented")

    def test_an_edit_by_an_author_who_lost_write_access_starts_nothing(self):
        remark = self.planned(7)
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        self.gh.roles["alice"] = "read"
        self.assertEqual(self.sent_after_plan(7), [])

    def test_eyes_go_on_each_comment_taken_as_a_change_and_on_no_other(self):
        self.issue(5)
        edited = self.gh.human_comment(5, self.OLD)
        outsider = self.gh.human_comment(5, "Why not?", login="eve", association="NONE")
        format_only = self.gh.human_comment(5, "Keep it short.", login="olivia")
        self.plan_stored(5, {"questions": [ASKED]})
        # A comment that arrives after the plan is a change, and so is an edit of an old one.
        added = self.gh.human_comment(5, "Make it slow.", login="olivia")
        self.gh.edit_comment(edited, self.NEW, at=self.EDITED)
        self.gh.edit_comment(format_only, "Keep it  **short**.", at=self.EDITED)
        self.gh.human_comment(5, "Fine.", login="eve", association="NONE")
        host.take(self.gh, self.cfg, 5)
        self.assertEqual(
            sorted(self.gh.reactions), sorted([(added["id"], "eyes"), (edited["id"], "eyes")])
        )
        self.assertNotIn(outsider["id"], [id_ for id_, _ in self.gh.reactions])

    def test_eyes_go_on_a_comment_that_joins_a_change_waiting_for_a_round(self):
        self.issue(5)
        self.plan(5, {"questions": [ASKED]})
        plan_running(self.gh, self.cfg, 5)
        first = self.gh.human_comment(5, "Use port 8080.")
        second = self.gh.human_comment(5, "And log it.", login="olivia")
        host.take(self.gh, self.cfg, 5)
        self.assertIn("waitingChange", item_state.read(self.gh, 5)[1])
        self.assertEqual(
            sorted(self.gh.reactions), sorted([(first["id"], "eyes"), (second["id"], "eyes")])
        )

    def test_a_comment_that_changes_nothing_gets_no_reaction(self):
        cfg = make_config(autopilot={"enabled": False})
        self.issue(5)
        self.plan_stored(5, {"questions": [ASKED]}, cfg=cfg)
        self.gh.human_comment(5, "Make it slow.", login="olivia")
        host.take(self.gh, cfg, 5)
        self.assertEqual(self.gh.reactions, [])

    def test_take_sends_one_event_for_an_authors_own_counted_edit(self):
        self.issue(5)
        remark = self.gh.human_comment(5, self.OLD)
        self.plan_stored(5, {"questions": [ASKED]})
        self.gh.edit_comment(remark, self.NEW, at=self.EDITED)
        events = []
        real = host.step

        def spy(state, event, found_policies):
            events.append(event)
            return real(state, event, found_policies)

        with mock.patch.object(host, "step", spy):
            host.take(self.gh, self.cfg, 5)
        seconds = int(datetime.fromisoformat(self.EDITED.replace("Z", "+00:00")).timestamp())
        [event] = events
        self.assertEqual((event["kind"], event["id"]), ("commented", f"comment-edit-{seconds}"))
        self.assertEqual(event["by"], {"id": "alice", "role": "writer"})
        self.assertEqual(event["text"], {"name": "comment", "ref": str(remark["id"])})
        cursor = item_state.since(item_state.read(self.gh, 5)[0])
        self.assertEqual(cursor, (self.EDITED, f"comment-edit-{seconds}"))
        # Taken once: a later run sends nothing.
        with mock.patch.object(host, "step", spy):
            host.take(self.gh, self.cfg, 5)
        self.assertEqual(len(events), 1)


class EventIdTest(HostCase):
    def test_a_source_gives_the_same_id_each_time_and_no_two_share_one(self):
        comment, review, event = {"id": 7}, {"id": 7, "state": "approved"}, {"id": 9}
        for kind, source in (("comment", comment), ("review", review), ("issue-event", event)):
            self.assertEqual(host.event_id(kind, dict(source)), host.event_id(kind, dict(source)))
        self.assertEqual(host.event_id("dispatch", 123), "dispatch-123")
        self.assertEqual(host.event_id("run", 123), host.event_id("run", 123))
        self.assertNotEqual(host.event_id("comment", comment), host.event_id("review", review))
        self.assertNotEqual(host.event_id("comment", comment), host.event_id("comment", {"id": 8}))
        self.assertNotEqual(host.event_id("dispatch", 123), host.event_id("run", 123))

    def test_only_a_positive_number_of_a_known_kind_names_an_event(self):
        for kind, source in (
            ("label", 1),
            ("comment", {"id": "7"}),
            ("comment", {}),
            ("comment", 0),
            ("comment", True),
            ("comment", -3),
        ):
            with self.assertRaises(ValueError, msg=(kind, source)):
                host.event_id(kind, source)

    def test_the_same_comment_sent_again_on_the_stored_state_changes_nothing(self):
        self.issue(5)
        self.plan_stored(5, {"questions": [ASKED]})
        self.gh.human_comment(5, "Keep it, but only for a day.")
        [request] = self.requests(5)
        event = request["event"]
        self.assertEqual(event["kind"], "commented")
        self.assertRegex(event["id"], r"^comment-\d+$")
        self.assertEqual(self.requests(5)[0]["event"]["id"], event["id"])
        # The sent state is stored at the next revision over the stored one, as the sweep leaves it.
        read = item_state.read(self.gh, 5)
        stored = {**request["state"], "revision": read[1]["revision"] + 1}
        self.assertTrue(item_state.write(self.gh, 5, stored, read))

        def answer(state):
            found = host.step(state, event, request["policies"])
            return found["state"], found["actions"], found["changed"]

        first = []
        item_state.apply(self.gh, 5, lambda state: first.append(answer(state)) or first[-1])
        self.assertTrue(first[0][2])
        again = []
        item_state.apply(self.gh, 5, lambda state: again.append(answer(state)) or again[-1])
        self.assertEqual((again[0][1], again[0][2]), ([], False))

    def test_a_closing_command_is_named_by_its_comment(self):
        self.issue(5)
        self.plan_stored(5, {"questions": [{**ASKED, "recommended": 0}]})
        ids = []
        for number in (77, 78):
            event = comment_event(5, "/nexkit plan Close the issue")
            event["comment"]["id"] = number
            with mock.patch.object(host, "step", wraps=host.step) as step:
                self.assertEqual(
                    route(self.gh, "issue_comment", event, cfg=self.cfg)["task"], "close_answer"
                )
            ids.append(step.call_args.args[1]["id"])
        self.assertEqual(ids, ["comment-77", "comment-78"])

    def test_the_report_job_and_the_sweep_name_one_result_by_its_run(self):
        self.issue(5)
        url = "https://github.com/acme/app/actions/runs/123"
        self.run_comment(5, "plan", status="running", url=url)
        cfg = pilot(answer="recommended")
        plan_running(self.gh, cfg, 5)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "123"}):
            with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
                carries_on_after_plan(self.gh, cfg, 5, {"questions": [ASKED]})
        [reported] = [request["event"]["id"] for request in asked_step(answer)]
        self.plan(5, {"questions": [ASKED]}, url=url)
        # The sweep plays the same plan's result on the planning state again, which the report
        # has moved on from.
        plan_running(self.gh, cfg, 5)
        swept = [request["event"]["id"] for request in self.requests(5)][-1]
        self.assertEqual((reported, swept), ("run-123", "run-123"))

    def test_a_run_outside_github_actions_has_no_source(self):
        with mock.patch.dict(os.environ, clear=True):
            self.assertEqual(host._run_event_id(), "run-local")
            self.assertEqual(host._run_event_id("https://example.com/x"), "run-local")


LATER = "2026-01-02T00:00:00Z"


class TakeTest(TestCase):
    """A run takes its item's events from their sources, after the state comment's cursor
    (docs/github-host.md#take-and-store-events-one-at-a-time)."""

    CFG = make_config(
        autopilot={"enabled": True, "scope": None, "labels": {"on-hold": {"hold": True}}}
    )

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(42)
        self.gh.add_pull(6, 42)
        change = {"id": "6", "version": HEAD}
        state, _, _ = engine_step(None, {**CREATED, "change": change})
        self.assertTrue(item_state.write(self.gh, 42, state, (None, None)))

    def state(self):
        return item_state.read(self.gh, 42)[1]

    def cursor(self):
        return item_state.since(item_state.read(self.gh, 42)[0])

    def review(self, login, state, at=LATER, commit=HEAD):
        review = {
            "id": self.gh._id(),
            "user": {"login": login, "type": "User"},
            "state": state,
            "commit_id": commit,
            "submitted_at": at,
            "body": "Looks right.",
        }
        self.gh.pr_reviews[6].append(review)
        return review

    def taken_events(self):
        """The events that `take` sends to the engine, which stands still, and the cursor."""
        events = []

        def step(state, event, found_policies):
            events.append(event)
            return {"state": state, "actions": [], "changed": False}

        with mock.patch.object(host, "step", step):
            self.assertEqual(host.take(self.gh, self.CFG, 42), [])
        return events

    PART_CAUSE = "https://github.com/acme/app/issues/5#issuecomment-800"

    def part_change(self, writer="olivia", parent=5, what=("text",), **fields):
        """Make issue 42 a part of `parent` that autopilot filed, and the App's comment on it that
        says a revised split rewrote it after `writer`'s change: the comment as GitHub holds it,
        with `fields` set on it."""
        self.gh.issues[42].update(user={"login": BOT_LOGIN}, body="<!-- nexkit:part 5 -->\nText.")
        record = {"parent": parent, "writer": writer, "cause": self.PART_CAUSE, "what": list(what)}
        text = "NexKit autopilot rewrote the text of this part.\n\n" + part_change_marker(record)
        comment = self.gh.comment(42, text)
        comment.update(created_at=LATER, **fields)
        return comment

    def test_the_apps_comment_on_a_rewritten_part_gives_one_text_changed_from_the_writer(self):
        comment = self.part_change()
        [event] = self.taken_events()
        self.assertEqual(
            (event["kind"], event["id"]), ("textChanged", f"part-change-{comment['id']}")
        )
        self.assertEqual(event["by"], {"id": "olivia", "role": "writer"})
        self.assertEqual(event["text"], {"name": "body", "ref": "42"})
        self.assertEqual(event["at"], LATER)
        self.assertEqual(self.cursor(), (LATER, f"part-change-{comment['id']}"))
        # The comment gives no second event as a comment, and nothing the next time.
        self.assertEqual(self.taken_events(), [])

    def test_the_comment_on_a_rewritten_part_starts_nothing_when_it_cannot_count(self):
        def kinds():
            return [event["kind"] for event in self.taken_events()]

        # Someone else changed it beyond its checkboxes.
        self.part_change(editors=["mallory"])
        self.assertEqual(kinds(), [])
        # A person wrote it, with a marker that looks like the App's: it is a plain comment.
        marker = part_change_marker(
            {"parent": 5, "writer": "olivia", "cause": self.PART_CAUSE, "what": ["text"]}
        )
        self.gh.human_comment(42, f"The text changed.\n\n{marker}", login="olivia", at=LATER)
        self.assertEqual(kinds(), ["commented"])
        # The issue is no part of the parent that the comment names.
        self.part_change(parent=9)
        self.assertEqual(kinds(), [])
        # The writer it names can no longer write.
        self.gh.roles["olivia"] = "read"
        self.part_change()
        self.assertEqual(kinds(), [])

    def test_a_writer_that_cannot_write_by_the_time_of_a_later_run_gives_no_event(self):
        self.part_change()
        self.gh.roles["olivia"] = "read"
        self.assertEqual(self.taken_events(), [])
        self.gh.roles["olivia"] = "write"
        self.assertEqual([e["kind"] for e in self.taken_events()], ["textChanged"])

    def test_a_hold_label_added_counts_only_when_autopilot_takes_the_issue(self):
        gh = self.gh
        cfg = make_config(autopilot={"enabled": False, "labels": {"on-hold": {"hold": True}}})
        gh.label_event(42, "on-hold", "labeled", at=LATER)
        freed = gh.label_event(42, "on-hold", "unlabeled", at=LATER)
        events = []

        def step(state, event, found_policies):
            events.append(event)
            return {"state": state, "actions": [], "changed": False}

        with mock.patch.object(host, "step", step):
            self.assertEqual(host.take(gh, cfg, 42), [])
        self.assertEqual(
            [(e["kind"], e["id"]) for e in events], [("released", f"issue-event-{freed['id']}")]
        )
        self.assertFalse(self.state()["hold"])

    def test_a_plain_comment_is_a_writers_when_its_author_can_write_and_a_readers_when_not(self):
        gh = self.gh
        said = gh.human_comment(42, "Allow 200 characters.", at=LATER)
        asked = gh.human_comment(6, "Why not a cache?", login="bob", at=LATER)
        outsider = gh.human_comment(6, "Me too.", login="eve", association="NONE", at=LATER)
        by = {e["id"]: e["by"] for e in self.taken_events()}
        self.assertEqual(by[f"comment-{said['id']}"], {"id": "alice", "role": "writer"})
        self.assertEqual(by[f"comment-{asked['id']}"], {"id": "bob", "role": "reader"})
        self.assertEqual(by[f"comment-{outsider['id']}"], {"id": "eve", "role": "outside"})

    def test_a_writer_s_command_a_remark_a_review_and_a_hold_label_each_give_an_event(self):
        gh = self.gh
        plan = gh.comment(42, f"{PLAN_MARKER}\n## Plan\n\nAdd it.")
        gh.comment(42, "A comment of NexKit's own, which is no event")
        asked = gh.human_comment(42, "/nexkit plan Keep it short", at=LATER)
        gone = gh.human_comment(42, "/nexkit go", at=LATER)
        remark = gh.human_comment(42, "Why not a cache?", login="bob", at=LATER)
        pretend = gh.human_comment(42, "/nexkit go", login="bob", at=LATER)
        fix = gh.human_comment(6, "/nexkit fix the test", at=LATER)
        robot = gh.human_comment(42, "Tests are green", login="some-app[bot]", at=LATER)
        robot["user"]["type"] = "Bot"
        approved = self.review("alice", "APPROVED")
        asked_changes = self.review("alice", "CHANGES_REQUESTED")
        self.review("bob", "APPROVED")
        self.review("alice", "COMMENTED")
        held = gh.label_event(42, "on-hold", "labeled", at=LATER)
        freed = gh.label_event(42, "on-hold", "unlabeled", at=LATER)
        gh.label_event(42, "bug", "labeled", at=LATER)
        events = self.taken_events()
        shown = [(e["kind"], e["id"]) for e in events]
        self.assertEqual(
            shown,
            [
                ("requested", f"comment-{asked['id']}"),
                ("requested", f"comment-{gone['id']}"),
                ("commented", f"comment-{remark['id']}"),
                ("commented", f"comment-{pretend['id']}"),
                ("requested", f"comment-{fix['id']}"),
                ("changeApproved", f"review-{approved['id']}"),
                ("changesRequested", f"review-{asked_changes['id']}"),
                ("held", f"issue-event-{held['id']}"),
                ("released", f"issue-event-{freed['id']}"),
            ],
        )
        by_id = {e["id"]: e for e in events}
        one = by_id[f"comment-{asked['id']}"]
        self.assertEqual((one["what"], one["note"], one["plan"]), ("plan", "Keep it short", None))
        self.assertEqual(one["by"], {"id": "alice", "role": "writer"})
        # A `go` names the plan that came before it, which is what the person saw.
        self.assertEqual(by_id[f"comment-{gone['id']}"]["plan"], str(plan["id"]))
        self.assertEqual(by_id[f"comment-{fix['id']}"]["what"], "fix")
        pretended = by_id[f"comment-{pretend['id']}"]
        # A command that was not taken as one is no collaborator's comment for the engine.
        self.assertEqual(pretended["by"], {"id": "bob", "role": "outside"})
        self.assertEqual(by_id[f"comment-{remark['id']}"]["by"], {"id": "bob", "role": "reader"})
        self.assertEqual(pretended["text"], {"name": "comment", "ref": str(pretend["id"])})
        sure = by_id[f"review-{approved['id']}"]
        self.assertEqual((sure["changeId"], sure["changeVersion"]), ("6", HEAD))
        note = by_id[f"review-{asked_changes['id']}"]["note"]
        self.assertEqual(note, {"name": "review", "ref": str(asked_changes["id"])})
        self.assertEqual(by_id[f"issue-event-{held['id']}"]["reason"], "on-hold")
        # Each is the engine's to check, and each carries its time from the source.
        self.assertEqual({e["at"] for e in events}, {LATER})

    def test_a_writer_s_edit_of_the_text_or_title_gives_one_text_changed_event(self):
        gh = self.gh
        gh.edit_issue(42, "Please add it, with a limit.", login="alice", at=LATER)
        newest = "2026-01-02T00:00:09Z"
        gh.edit_issue(42, "Please add it, with a limit of 10.", login="olivia", at=newest)
        events = self.taken_events()
        # The newest text holds the earlier one, so only it is sent.
        [event] = events
        seconds = int(datetime.fromisoformat(newest.replace("Z", "+00:00")).timestamp())
        self.assertEqual((event["kind"], event["id"]), ("textChanged", f"edit-{seconds}"))
        self.assertEqual(event["by"], {"id": "olivia", "role": "writer"})
        self.assertEqual(event["text"], {"name": "body", "ref": "42"})
        self.assertEqual(event["at"], newest)
        self.assertEqual(self.cursor(), (newest, f"edit-{seconds}"))
        # A rename after it is the newest change, named by its issue event.
        renamed = gh.rename_issue(
            42, "Add it with a limit", login="alice", at="2026-01-02T00:00:20Z"
        )
        [event] = self.taken_events()
        self.assertEqual(
            (event["kind"], event["id"]), ("textChanged", f"issue-event-{renamed['id']}")
        )
        self.assertEqual(event["text"], {"name": "title", "ref": "42"})
        self.assertEqual(self.taken_events(), [])

    def test_a_person_s_pull_request_takes_its_events_with_no_issue_revisions_read(self):
        gh = self.gh
        gh.add_pull(7, 5, head_sha="b" * 40)
        gh.pr_reviews[7] = []
        self.assertTrue(host.store_created(gh, self.CFG, 7))
        gh.pr_reviews[7].append(
            {
                "id": gh._id(),
                "user": {"login": "olivia", "type": "User"},
                "state": "CHANGES_REQUESTED",
                "body": "Please fix.",
                "submitted_at": LATER,
                "commit_id": "b" * 40,
            }
        )
        events = []

        def step(state, event, found_policies):
            events.append(event)
            return {"state": state, "actions": [], "changed": False}

        with mock.patch.object(host, "step", step):
            self.assertEqual(host.take(gh, self.CFG, 7), [])
        self.assertEqual([e["kind"] for e in events], ["changesRequested"])

    def test_an_edit_by_a_reader_a_bot_or_the_app_or_of_formatting_only_gives_no_event(self):
        gh = self.gh
        gh.edit_issue(42, "Please add it, with a limit.", login="bob", at=LATER)
        gh.edit_issue(
            42, "Please add it,   with a **limit**.", login="alice", at="2026-01-02T00:00:01Z"
        )
        gh.edit_issue(
            42, "Please add it, with a limit and more.", login=BOT_LOGIN, at="2026-01-02T00:00:02Z"
        )
        gh.edit_issue(
            42,
            "Please add it, with a limit and even more.",
            login="ci[bot]",
            at="2026-01-02T00:00:03Z",
        )
        gh.edit_issue(
            42,
            "- [ ] Please add it, with a limit and even more.",
            login="alice",
            at="2026-01-02T00:00:04Z",
        )
        gh.edit_issue(
            42,
            "- [x] Please add it, with a limit and even more.",
            login="alice",
            at="2026-01-02T00:00:05Z",
        )
        gh.rename_issue(42, "Add it", login="bob", at="2026-01-02T00:00:06Z")
        gh.rename_issue(42, "**Add it**", login="alice", at="2026-01-02T00:00:07Z")
        # The first of these changes more than formatting, but its editor cannot write.
        events = [e for e in self.taken_events() if e["kind"] == "textChanged"]
        self.assertEqual([(e["id"], e["by"]["id"]) for e in events], [])

    def test_an_edit_with_no_text_from_github_counts_as_a_change_by_its_editor(self):
        gh = self.gh
        gh.edit_issue(42, "Please add it, with a limit.", login="alice", at=LATER)
        gh.revisions[42][-1] = ("alice", None, LATER)
        [event] = self.taken_events()
        self.assertEqual((event["kind"], event["by"]["id"]), ("textChanged", "alice"))

    def test_a_command_is_answered_and_the_cursor_names_the_source_taken(self):
        asked = self.gh.human_comment(42, "/nexkit plan", at=LATER)
        [(event, actions, _)] = host.take(self.gh, self.CFG, 42)
        self.assertEqual(event["id"], f"comment-{asked['id']}")
        self.assertEqual([a["kind"] for a in actions], ["runAgent"])
        self.assertEqual(self.state()["state"], "planning")
        self.assertEqual(self.cursor(), (LATER, f"comment-{asked['id']}"))

    def moved_head(self, state="ready"):
        """The stored state of item 42 as it was after a round on HEAD that waits in `state`,
        and the pull request pushed to a new head, which the state has not seen."""
        restate(self.gh, 42, state=state, pending=[])
        new = "9" * 40
        self.gh.pulls[6]["head"]["sha"] = new
        return new

    def test_a_review_command_after_a_push_is_sent_after_the_observation_of_the_new_head(self):
        new = self.moved_head()
        asked = self.gh.human_comment(6, "/nexkit review", at=LATER)
        events = []
        real = host.step

        def spy(state, event, found_policies):
            events.append(event)
            return real(state, event, found_policies)

        with mock.patch.object(host, "step", spy):
            taken = host.take(self.gh, self.CFG, 42)
        [(event, actions, _)] = taken
        self.assertEqual(event["id"], f"comment-{asked['id']}")
        self.assertEqual([e["kind"] for e in events], ["changeObserved", "requested"])
        self.assertEqual(events[0]["id"], f"comment-{asked['id']}-moved")
        self.assertEqual((events[0]["version"], events[0]["conflicts"]), (new, False))
        checks = [a for a in actions if a["kind"] == "runChecks"]
        self.assertEqual([a["changeVersion"] for a in checks], [new])
        stored = self.state()
        self.assertEqual(stored["change"]["version"], new)
        pending = [a for a in stored["pending"] if a["kind"] == "runChecks"]
        self.assertEqual([a["changeVersion"] for a in pending], [new])
        # The run carries out what the observation started, and a later run finds it answered.
        with mock.patch.object(host.program, "call", side_effect=AssertionError("asked again")):
            answer = host.command(
                self.CFG,
                42,
                "review",
                gh=self.gh,
                taken=taken,
                by="alice",
                change={"id": "6", "version": new},
                source_id=asked["id"],
            )
        self.assertEqual(answer, "review")
        later = host.command(
            self.CFG,
            42,
            "review",
            gh=self.gh,
            by="alice",
            change={"id": "6", "version": new},
            source_id=asked["id"],
        )
        self.assertEqual(later, "answered")

    def test_an_observation_and_a_review_request_are_stored_as_one_revision(self):
        # Each event that changes the state moves the engine's revision. Only a failed item
        # keeps the new head for the request that takes it on, so only there do both change it:
        # the answer is two past the revision read, and is stored at the revision read plus one.
        for state in ("failed", "ready", "reviewing", "fixing", "checking", "working"):
            with self.subTest(state=state):
                self.setUp()
                new = self.moved_head(state=state)
                before = self.state()["revision"]
                asked = self.gh.human_comment(6, "/nexkit review", at=LATER)
                taken = host.take(self.gh, self.CFG, 42, tries=1)
                stored = self.state()
                self.assertEqual(len(taken), 1)
                self.assertEqual(stored["revision"], before + 1)
                self.assertEqual(stored["change"]["version"], new)
                seen = stored["recentEvents"]
                self.assertIn(f"comment-{asked['id']}-moved", seen)
                if state == "failed":
                    self.assertIn(f"comment-{asked['id']}", seen)
                    checks = [a for a in stored["pending"] if a["kind"] == "runChecks"]
                    self.assertEqual([a["changeVersion"] for a in checks], [new])

    def test_a_review_command_on_the_head_the_state_has_sees_no_observation(self):
        self.moved_head()
        self.gh.pulls[6]["head"]["sha"] = HEAD
        self.gh.human_comment(6, "/nexkit review", at=LATER)
        kinds = [e["kind"] for e in self.taken_events()]
        self.assertEqual(kinds, ["requested"])

    def test_a_fix_command_after_a_push_sends_no_observation_of_the_head(self):
        self.moved_head()
        self.gh.human_comment(6, "/nexkit fix", at=LATER)
        events = self.taken_events()
        self.assertEqual([e["kind"] for e in events], ["requested"])
        self.assertEqual(events[0]["what"], "fix")

    def test_a_command_on_a_closed_issue_is_passed_over_and_a_remark_still_counts(self):
        self.gh.close_issue(42)
        asked = self.gh.human_comment(42, "/nexkit plan", at=LATER)
        remark = self.gh.human_comment(42, "Why not a cache?", login="bob", at=LATER)
        before = self.state()
        events = []
        real = host.step

        def spy(state, event, found_policies):
            events.append(event["id"])
            return real(state, event, found_policies)

        with mock.patch.object(host, "step", spy):
            taken = host.take(self.gh, self.CFG, 42)
        # The command never reaches the engine, so the stored state has no stage of it; the
        # remark is taken as before, and the cursor is past both.
        self.assertEqual(events, [f"comment-{remark['id']}"])
        self.assertEqual(taken, [])
        self.assertNotIn(f"comment-{asked['id']}", self.state()["recentEvents"])
        self.assertNotEqual(self.state()["state"], "planning")
        self.assertEqual(self.state()["state"], before["state"])
        self.assertEqual(self.cursor(), (LATER, f"comment-{remark['id']}"))

    def test_a_command_and_a_review_on_a_closed_pull_request_are_passed_over(self):
        self.gh.pulls[6]["state"] = self.gh.issues[6]["state"] = "closed"
        self.gh.human_comment(6, "/nexkit fix", at=LATER)
        asked = self.review("alice", "CHANGES_REQUESTED")
        before = self.state()
        self.assertEqual(self.taken_events(), [])
        after = self.state()
        self.assertEqual((after["state"], after["pending"]), (before["state"], before["pending"]))
        # Both sources are behind the cursor.
        passed = item_state.order((LATER, f"review-{asked['id']}"))
        self.assertGreaterEqual(item_state.order(self.cursor()), passed)
        # The issue is open: a command on it is sent to the engine as before.
        asked = self.gh.human_comment(42, "/nexkit plan", at="2026-01-09T00:00:00Z")
        [event] = self.taken_events()
        self.assertEqual(event["id"], f"comment-{asked['id']}")

    def test_the_stored_run_names_the_model_of_the_plan_s_profile(self):
        cfg = profile_config()
        self.gh.add_issue(43)
        ready = Path(host.protocol.ROOT, "examples", "state", "ready.json")
        state = {**json.loads(ready.read_text()), "item": "43"}
        self.assertTrue(item_state.write(self.gh, 43, state, (None, None)))
        record = profile_record({"profile": "hard", "chosen_by": "triage"})
        self.gh.comment(43, f"{PLAN_MARKER}\n{record}\n## Plan\n\nAdd it.")
        self.gh.human_comment(43, "/nexkit fix", at=LATER)
        [(_, actions, _)] = host.take(self.gh, cfg, 43)
        self.assertEqual([a["kind"] for a in actions], ["runAgent"])
        pending = item_state.read(self.gh, 43)[1]["pending"]
        [stored] = [a for a in pending if a["kind"] == "runAgent"]
        expected = agent.action_for("fix", configuration.with_profile(cfg, "hard"))
        self.assertEqual((stored["agent"], stored["model"]), (expected["agent"], "opus"))
        self.assertNotEqual(stored["model"], agent.action_for("implement", cfg)["model"])

    def test_in_its_changes_only_mode_it_stores_a_writers_comment_and_stops_at_a_command(self):
        restate(self.gh, 42, state="ready", pending=[])
        remark = self.gh.human_comment(6, "Allow 300.", login="alice", at=LATER)
        asked = self.gh.human_comment(6, "/nexkit review", login="alice", at="2026-01-02T00:00:01Z")
        after = self.gh.human_comment(6, "And 400.", login="alice", at="2026-01-02T00:00:02Z")
        [(event, *_)] = host.take(self.gh, self.CFG, 42, changes_only=True)
        self.assertEqual((event["kind"], event["id"]), ("commented", f"comment-{remark['id']}"))
        self.assertIn("requirementsChanged", self.state())
        self.assertEqual(self.cursor(), (LATER, f"comment-{remark['id']}"))
        self.assertIn((remark["id"], "eyes"), self.gh.reactions)
        self.assertEqual([r for r in self.gh.reactions if r[0] in (asked["id"], after["id"])], [])
        # The command and the comment after it are still at their source for the run that follows.
        taken = host.take(self.gh, self.CFG, 42)
        self.assertEqual(
            [e["id"] for e, *_ in taken][:1],
            [f"comment-{asked['id']}"],
            [e["id"] for e, *_ in taken],
        )
        self.assertEqual(self.cursor(), ("2026-01-02T00:00:02Z", f"comment-{after['id']}"))

    def test_in_its_changes_only_mode_it_takes_nothing_while_the_state_holds_questions(self):
        items = [{**ASKED, "replans": []}]
        asked = {"ref": "a1", "stage": "fix", "items": items, "noChange": False}
        restate(self.gh, 42, questions=asked)
        remark = self.gh.human_comment(6, "Allow 300.", login="alice", at=LATER)
        with mock.patch.object(host, "step", side_effect=AssertionError("answered")):
            self.assertEqual(host.take(self.gh, self.CFG, 42, changes_only=True), [])
        self.assertIsNone(self.cursor())
        self.assertNotIn((remark["id"], "eyes"), self.gh.reactions)

    def test_taking_again_after_the_events_were_taken_changes_nothing(self):
        self.gh.human_comment(42, "/nexkit plan", at=LATER)
        self.gh.human_comment(42, "Thanks", login="bob", at=LATER)
        self.gh.label_event(42, "on-hold", "labeled", at=LATER)
        self.assertEqual(len(host.take(self.gh, self.CFG, 42)), 2)
        before = copy.deepcopy(self.gh.issue_comments[42])
        with mock.patch.object(host.program, "call") as answer:
            with mock.patch.object(self.gh, "update_comment") as update:
                self.assertEqual(host.take(self.gh, self.CFG, 42), [])
        answer.assert_not_called()
        update.assert_not_called()
        self.assertEqual(self.gh.issue_comments[42], before)

    def test_another_writer_s_write_keeps_the_cursor(self):
        asked = self.gh.human_comment(42, "/nexkit plan", at=LATER)
        host.take(self.gh, self.CFG, 42)
        read = item_state.read(self.gh, 42)
        other, _, _ = engine_step(read[1], {**CREATED, "kind": "held", "id": "h1", "reason": "x"})
        self.assertTrue(item_state.write(self.gh, 42, other, read))
        self.assertTrue(self.state()["hold"])
        self.assertEqual(self.cursor(), (LATER, f"comment-{asked['id']}"))
        self.assertEqual(host.take(self.gh, self.CFG, 42), [])

    def test_a_source_whose_answer_changed_nothing_is_not_answered_after_the_state_moved(self):
        # A remark on an item that is not waiting for a plan changes nothing.
        remark = self.gh.human_comment(42, "Why not a cache?", login="bob", at=LATER)
        self.assertEqual(host.take(self.gh, self.CFG, 42), [])
        self.assertEqual(self.cursor(), (LATER, f"comment-{remark['id']}"))
        revision = self.state()["revision"]
        # The state moves on, as a plan that waits for a person would take the remark.
        read = item_state.read(self.gh, 42)
        other, _, _ = engine_step(read[1], {**CREATED, "kind": "held", "id": "h1", "reason": "x"})
        self.assertTrue(item_state.write(self.gh, 42, other, read))
        calls = []
        with mock.patch.object(host, "step", side_effect=lambda *a: calls.append(a)):
            self.assertEqual(host.take(self.gh, self.CFG, 42), [])
        self.assertEqual(calls, [])
        self.assertEqual(self.state()["revision"], revision + 1)

    def test_what_is_older_than_the_state_comment_counts_as_taken(self):
        # Of the comment's own second only a later comment is taken.
        gh = FakeGitHub()
        gh.add_issue(42)
        second = "2026-01-01T00:00:00Z"
        before = gh.human_comment(42, "/nexkit plan", at=second)
        state, _, _ = engine_step(None, CREATED)
        self.assertTrue(item_state.write(gh, 42, state, (None, None)))
        after = gh.human_comment(42, "/nexkit plan", at=second)
        # Listed late, though from before: it is not taken either.
        gh.human_comment(42, "/nexkit plan", at="2025-12-31T23:59:59Z")
        [(event, *_)] = host.take(gh, self.CFG, 42)
        self.assertEqual(event["id"], f"comment-{after['id']}")
        self.assertLess(before["id"], after["id"])

    def test_a_work_item_with_no_state_comment_has_nothing_to_take(self):
        gh = FakeGitHub()
        gh.human_comment(7, "/nexkit plan", at=LATER)
        self.assertEqual(host.take(gh, self.CFG, 7), [])

    def test_a_cursor_only_counts_on_the_line_before_the_state_marker(self):
        asked = self.gh.human_comment(42, "/nexkit plan", at=LATER)
        host.take(self.gh, self.CFG, 42)
        [state_comment] = [c for c in self.gh.comments(42) if "nexkit:item-since" in c["body"]]
        line = f"{item_state.SINCE_PREFIX}{LATER} comment-{asked['id']} -->"
        self.assertIn(f"{line}\n{item_state.PREFIX}", state_comment["body"])
        for body in (
            state_comment["body"].replace(f"{line}\n", f"{line}\n\n"),
            f"{line}\n" + state_comment["body"].replace(f"{line}\n", ""),
            state_comment["body"]
            .replace(f"{line}\n", "")
            .replace("### NexKit state", f"### NexKit state\n\n{line}"),
        ):
            changed = {**state_comment, "body": body}
            self.assertIsNone(item_state.since(changed), body)
        edited = {**state_comment, "editors": ["mallory"]}
        self.assertIsNone(item_state.since(edited))


class CreatedStateTest(TestCase):
    """The first state of an item as the engine answers `created` (`host.created_state`): only
    GitHub's facts about the item set it, never the run comments, plan or autopilot record on it."""

    LABELS = {"journey": {"wave": 1}, "docs": {"wave": 2}}

    def part_with_a_timed_out_go(self, parent_asked):
        gh = FakeGitHub()
        gh.add_issue(1)
        gh.add_issue(2, user=BOT_LOGIN, body="<!-- nexkit:part 1 -->\nDo.")
        gh.parents[2] = 1
        if parent_asked:
            gh.comment(1, f"Autopilot.\n\n{autopilot.record_marker({'split_asked': True})}")
        run = {"command": "go", "status": "failure", "url": "https://x/actions/runs/8"}
        gh.comment(2, render_run({**run, "outcome": "agent_error", "timed_out": True}, "Ran."))
        return gh, make_config(autopilot={"enabled": True, "scope": None})

    def test_an_open_nexkit_pull_request_of_the_issue_is_the_change_of_its_first_state(self):
        cfg = make_config(autopilot={"enabled": False})
        gh = FakeGitHub()
        gh.add_issue(5)
        self.assertTrue(host.store_created(gh, cfg, 5))
        self.assertIsNone(item_state.read(gh, 5)[1]["change"])
        gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5, head_sha="d" * 40)
        self.assertTrue(host.store_created(gh, cfg, 5))
        state = item_state.read(gh, 5)[1]
        self.assertEqual(state["change"], {"id": "6", "version": "d" * 40})
        found = (state["itemKind"], state["state"], state["revision"])
        self.assertEqual(found, ("change", "new", 1))

    def test_an_issue_with_earlier_run_comments_is_stored_as_new_and_waits_for_its_blockers(self):
        cfg = make_config(autopilot={"enabled": True, "scope": None, "labels": self.LABELS})
        gh = FakeGitHub()
        gh.add_issue(40, milestone=1, labels=["journey"])
        gh.add_issue(42, milestone=1, labels=["docs"])
        gh.add_issue(43)
        gh.add_issue(44, state="closed")
        gh.blockers[42] = [43, 44]
        run = {"command": "plan", "status": "running", "url": "https://x/actions/runs/7"}
        gh.comment(42, render_run(run, "Planning."))
        record = base64.b64encode(json.dumps({"questions": []}).encode()).decode()
        gh.comment(42, f"{PLAN_MARKER}\n## Plan\n\nAdd it.\n\n<!-- nexkit:plan-data {record} -->")
        gh.comment(42, f"Autopilot.\n\n{autopilot.record_marker({'at': '2026-01-01T00:00:00Z'})}")
        event = {"inputs": {"number": "42"}}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cli._take(gh, cfg, "workflow_dispatch", event)
        self.assertIn("Stored the first state of #42 as a new work item.", out.getvalue())
        state = item_state.read(gh, 42)[1]
        self.assertEqual((state["state"], state["revision"]), ("new", 1))
        self.assertIsNone(state["plan"])
        self.assertIsNone(state["change"])
        self.assertEqual(
            [(wait["for"], wait.get("on")) for wait in state["waits"]],
            [("start", None), ("blocker", "43"), ("blocker", "40")],
        )
        # A second run finds the state and stores nothing.
        before = copy.deepcopy(gh.comments(42))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cli._take(gh, cfg, "workflow_dispatch", event)
        self.assertNotIn("Stored the first state", out.getvalue())
        self.assertEqual(gh.comments(42), before)
        self.assertEqual(item_state.read(gh, 42)[1]["revision"], 1)

    def test_a_part_whose_parent_asked_for_a_split_has_its_depth_and_split_in_asked(self):
        gh, cfg = self.part_with_a_timed_out_go(True)
        state = host.created_state(gh, cfg, 2)
        self.assertEqual((state["state"], state["depth"], state["asked"]), ("new", 1, ["split"]))
        gh, cfg = self.part_with_a_timed_out_go(False)
        state = host.created_state(gh, cfg, 2)
        self.assertEqual((state["depth"], state["asked"]), (1, []))

    def test_a_part_whose_parent_asked_for_a_split_is_stored_with_depth_and_split(self):
        gh, cfg = self.part_with_a_timed_out_go(True)
        self.assertTrue(host.store_created(gh, cfg, 2))
        doc = item_state.read(gh, 2)[1]
        self.assertEqual((doc["revision"], doc["depth"], doc["asked"]), (1, 1, ["split"]))

    def test_a_person_s_pull_request_with_no_state_comment_is_stored_as_review_only(self):
        gh = FakeGitHub()
        gh.add_pull(7, 5, head_sha="b" * 40)
        self.assertTrue(host.store_created(gh, make_config(), 7))
        doc = item_state.read(gh, 7)[1]
        self.assertEqual((doc["itemKind"], doc["revision"]), ("reviewOnly", 1))
        self.assertEqual(doc["change"], {"id": "7", "version": "b" * 40})

    def test_a_person_s_pull_request_is_a_review_only_item_with_its_head_commit(self):
        gh = FakeGitHub()
        gh.add_pull(7, 5, head_sha="b" * 40)
        gh.blockers[7] = [7]
        state = host.created_state(gh, make_config(), 7)
        self.assertEqual(state["itemKind"], "reviewOnly")
        self.assertEqual(state["actors"]["change"], "person")
        self.assertEqual(state["change"], {"id": "7", "version": "b" * 40})
        self.assertEqual(state["revision"], 1)
        self.assertNotIn("blocker", [wait["for"] for wait in state["waits"]])

    def test_a_hold_label_holds_an_issue_that_autopilot_takes(self):
        gh = FakeGitHub()
        gh.add_issue(42, labels=["on-hold"])
        labels = {"on-hold": {"hold": True}}
        cfg = make_config(autopilot={"enabled": True, "scope": None, "labels": labels})
        state = host.created_state(gh, cfg, 42)
        self.assertIs(state["hold"], True)
        self.assertIn("held-42-created", state["recentEvents"])
        self.assertEqual(state["revision"], 1)
        # With autopilot off, the issue is not held.
        off = make_config(autopilot={"enabled": False, "labels": labels})
        self.assertIs(host.created_state(gh, off, 42)["hold"], False)


class StoreCreatedTest(TestCase):
    """The first run of an open item stores its first state as a new work item
    (docs/github-host.md#take-and-store-events-one-at-a-time)."""

    CFG = make_config(autopilot={"enabled": True})

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(42)

    def states(self):
        return [c for c in self.gh.comments(42) if c["body"].startswith("### NexKit state")]

    def test_a_closed_item_stores_nothing(self):
        self.gh.issues[42]["state"] = "closed"
        self.assertFalse(host.store_created(self.gh, self.CFG, 42))
        self.assertEqual(self.gh.comments(42), [])

    def test_a_state_comment_the_schema_refuses_stops_the_item(self):
        # A document in an older shape: a finding at `file` and `line`, the plan's
        # `protectedPaths` and the money spent.
        golden = Path(__file__).resolve().parent / "golden" / "state" / "v1"
        old = json.loads((golden / "reviewing-with-findings.json").read_text())
        old["item"] = "42"
        for finding in old["rounds"]["lastReview"]["findings"]:
            file, _, line = finding.pop("location").partition(":")
            finding.update(file=file, line=int(line or 0))
        old["plan"]["protectedPaths"] = old["plan"].pop("protected")
        old["used"]["usd"] = 2.37
        data = base64.b64encode(json.dumps(old).encode()).decode()
        body = f"### NexKit state\n\n{item_state.PREFIX}{data} -->"
        stale = self.gh.comment(42, body)
        with self.assertRaises(item_state.StateError):
            host.store_created(self.gh, self.CFG, 42)
        event = {"issue": {"number": 42}, "comment": {"id": 1, "body": "/nexkit plan"}}
        with mock.patch("sys.stdout") as out:
            cli._take(self.gh, self.CFG, "issue_comment", event)
        self.assertIn("::warning::", "".join(c.args[0] for c in out.write.call_args_list))
        [only] = self.states()
        self.assertEqual(only["id"], stale["id"])
        self.assertEqual(only["body"], body)
        self.assertEqual(host.stored(self.gh, self.CFG, 42), (None, None))
        fields = {"what": "start", "by": None, "note": "", "plan": None, "title": "x"}
        requested = host._event("requested", 42, None, "start-42-1", **fields)
        with self.assertRaises(host.Refused):
            host.decide(self.gh, self.CFG, 42, requested, write=True)
        self.assertEqual(len(self.states()), 1)

    def test_a_state_comment_that_someone_else_changed_stores_and_takes_nothing(self):
        self.assertTrue(host.store_created(self.gh, self.CFG, 42))
        [comment] = self.states()
        comment["editors"] = [BOT_LOGIN, "mallory"]
        calls = []
        with (
            mock.patch.object(self.gh, "comment", side_effect=lambda *a: calls.append(a)),
            mock.patch.object(self.gh, "update_comment", side_effect=lambda *a: calls.append(a)),
        ):
            for call in (host.store_created, host.take):
                with self.subTest(call=call.__name__):
                    with self.assertRaises(host.Refused) as raised:
                        call(self.gh, self.CFG, 42)
                    self.assertIn("@mallory changed a comment of NexKit's", str(raised.exception))
        self.assertEqual(calls, [])
        self.assertEqual(len(self.states()), 1)

    def test_a_deleted_state_comment_is_stored_again_by_the_next_run(self):
        event = {"issue": {"number": 42}, "comment": {"id": 1, "body": "/nexkit plan"}}
        with mock.patch("sys.stdout"):
            cli._take(self.gh, self.CFG, "issue_comment", event)
            [comment] = self.states()
            self.gh.issue_comments[42].remove(comment)
            cli._take(self.gh, self.CFG, "issue_comment", event)
        [again] = self.states()
        self.assertNotEqual(again["id"], comment["id"])
        self.assertEqual(item_state.read(self.gh, 42)[1]["revision"], 1)

    def test_a_run_that_cannot_store_its_first_state_warns_and_goes_on(self):
        event = {"issue": {"number": 42}, "comment": {"id": 1, "body": "/nexkit plan"}}
        with (
            mock.patch.object(host, "created_state", side_effect=item_state.StateError("x")),
            mock.patch("sys.stdout") as out,
        ):
            cli._take(self.gh, self.CFG, "issue_comment", event)
        self.assertIn("::warning::", "".join(c.args[0] for c in out.write.call_args_list))
        self.assertEqual(self.states(), [])


class StoredReadTest(TestCase):
    """A GitHub error while the stored state is read reaches the caller, never as no state
    (docs/failure-handling.md): `host.stored` raises it from the state comment's read and from
    `created_state`'s reads, and only a document that cannot be read or fit gives no state."""

    CFG = make_config(autopilot={"enabled": True})
    ERRORS = (
        GitHubError(403, "API rate limit exceeded for installation ID 1"),
        GitHubError(502, "Bad Gateway"),
    )

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(42)

    def test_a_github_error_from_the_state_comment_read_reaches_the_caller(self):
        self.assertTrue(host.store_created(self.gh, self.CFG, 42))
        for error in self.ERRORS:
            with self.subTest(status=error.status):
                stopping = support.Stopping(self.gh, ("comments", 0), error)
                with self.assertRaises(GitHubError) as raised:
                    host.stored(stopping, self.CFG, 42)
                self.assertIs(raised.exception, error)

    def test_a_github_error_from_the_created_states_reads_reaches_the_caller(self):
        for at in (("issue", 0), ("comments", 1)):
            for error in self.ERRORS:
                with self.subTest(at=at, status=error.status):
                    stopping = support.Stopping(self.gh, at, error)
                    with self.assertRaises(GitHubError) as raised:
                        host.stored(stopping, self.CFG, 42)
                    self.assertIs(raised.exception, error)
                    self.assertEqual(stopping.calls[-1], at[0])

    def test_a_github_error_is_unread_for_a_caller_whose_answer_goes_to_route(self):
        for error in self.ERRORS:
            with self.subTest(status=error.status):
                stopping = support.Stopping(self.gh, ("comments", 0), error)
                with self.assertRaises(host.Unread) as raised:
                    host.stored_or_unread(stopping, self.CFG, 42)
                self.assertIs(raised.exception.__cause__, error)
                self.assertIn("GitHub could not be read for #42", str(raised.exception))

    def test_a_state_the_schema_refuses_still_reads_as_no_state(self):
        old = copy.deepcopy(host.created_state(self.gh, self.CFG, 42))
        old["used"]["usd"] = 2.37
        data = base64.b64encode(json.dumps(old).encode()).decode()
        self.gh.comment(42, f"### NexKit state\n\n{item_state.PREFIX}{data} -->")
        with self.assertRaises(item_state.StateError):
            item_state.read(self.gh, 42)
        self.assertEqual(host.stored(self.gh, self.CFG, 42), (None, None))

    def test_a_state_that_cannot_be_decoded_still_reads_as_no_state(self):
        data = base64.b64encode(b"not a state document").decode()
        self.gh.comment(42, f"### NexKit state\n\n{item_state.PREFIX}{data} -->")
        self.assertEqual(host.stored(self.gh, self.CFG, 42), (None, None))

    def test_a_refusal_reply_and_a_conflict_log_line_read_no_stored_state(self):
        """They are worded from the engine's reason alone: no read of the state comment is made,
        for any code of the schema or none, with and without a pull request."""
        agent_run = {"id": "a1.1", "kind": "runAgent", "stage": "fix", "changeVersion": "c" * 40}
        checks = {"id": "a2.1", "kind": "runChecks", "changeVersion": "c" * 40}
        refusing = AssertionError("the state was read")
        with (
            mock.patch.object(host, "stored", side_effect=refusing),
            mock.patch.object(host, "stored_or_unread", side_effect=refusing),
            mock.patch.object(item_state, "read", side_effect=refusing),
            mock.patch.object(item_state, "find", side_effect=refusing),
        ):
            for code in (*REASON_CODES, None):
                runs = (agent_run, checks) if code in ("running", "notStarted") else (None,)
                for run in runs:
                    why = None if code is None else {"reason": code}
                    if run:
                        why["waitFor"] = run
                    for pull in (None, 43):
                        for command in ("plan", "go", "fix"):
                            with self.subTest(code=code, run=run, pull=pull, command=command):
                                reply = host.command_refusal(
                                    self.gh, self.CFG, 42, command, pull, why
                                )
                                self.assertTrue(reply)
                                self.assertEqual(
                                    reply,
                                    routes._refusal(
                                        host, self.gh, self.CFG, 42, command, pull, why
                                    ),
                                )
                                if run:
                                    self.assertIn(run["id"], reply)
                        with self.subTest(code=code, run=run, pull=pull, log=True):
                            self.assertTrue(
                                host.conflict_refusal(self.gh, self.CFG, 42, 43, "main", why)
                            )

    def test_a_conflict_log_line_says_used_up_only_for_the_engines_reason(self):
        rounds = self.CFG["conflicts"]["max_rounds"]
        used = host.conflict_refusal(
            self.gh, self.CFG, 42, 43, "main", {"reason": "conflictRoundsUsed"}
        )
        self.assertIn("used up", used)
        self.assertIn(f"{rounds} automatic conflict rounds", used)
        for why in ({"reason": "held"}, {"reason": "conflictsToPerson"}, None):
            with self.subTest(why=why):
                line = host.conflict_refusal(self.gh, self.CFG, 42, 43, "main", why)
                self.assertNotIn("used up", line)
                self.assertIn("a person decides", line)
                self.assertNotIn("could not read", line)

    def test_every_reason_code_of_the_schema_has_words(self):
        self.assertEqual(missing(host.REFUSAL_WORDS, REASON_CODES), [])
        self.assertIn(None, host.REFUSAL_WORDS)

    def test_the_check_of_the_wording_table_fails_on_a_code_it_lacks(self):
        self.assertEqual(missing({"a": "x"}, ["a", "b"]), ["b"])
        self.assertEqual(missing(host.REFUSAL_WORDS, [*REASON_CODES, "brandNew"]), ["brandNew"])


class RefusedTest(HostCase):
    def setUp(self):
        super().setUp()
        for number in (5, 6):
            self.issue(number)
            self.plan_stored(number)

    def test_an_unreadable_state_comment_leaves_its_item_to_a_person_and_holds_up_no_other(self):
        # A state document of a later schema, as an engine rolled back would find: it replaces
        # the stored one, and no second state comment is posted.
        doc = {"schemaVersion": 9, "revision": 3, "item": "5", "newField": 1}
        data = base64.b64encode(json.dumps(doc).encode()).decode()
        stored, _ = item_state.read(self.gh, 5)
        self.gh.update_comment(stored["id"], f"### NexKit state\n\n{item_state.PREFIX}{data} -->")
        step = self.step(5)
        self.assertEqual((step["state"], step["person"]), ("waits", True))
        self.assertIn("The item has no state to decide on.", step["reason"])
        self.sweep()
        self.assertEqual(self.started(), [("go", 6)])

    def test_an_issue_the_engine_refuses_waits_alone(self):
        refused = {"protocol": 1, "error": "The state document passes the limit."}

        def answer(name, request):
            item = (request.get("event") or {}).get("item")
            return refused if item == "5" else ANSWER(name, request)

        output = {"questions": [ASKED]}
        cfg = pilot(answer="recommended")

        def restart():
            # The state stored so far is cleared, so that the plan starts on a new state.
            self.gh.issue_comments[5] = [
                c for c in self.gh.comments(5) if item_state.PREFIX not in c["body"]
            ]

        # The plan's run of item 5 is on its way, and its result waits for the engine.
        self.run_comment(5, "plan", status="running")
        restart()
        plan_running(self.gh, cfg, 5)
        self.assertTrue(carries_on_after_plan(self.gh, cfg, 5, output))
        self.plan(5)
        restart()
        plan_running(self.gh, cfg, 5)
        with mock.patch.object(host.program, "call", side_effect=answer):
            self.assertFalse(carries_on_after_plan(self.gh, cfg, 5, output))
            step = self.step(5)
            self.assertEqual(step["state"], "waits")
            self.assertTrue(step["person"])
            self.assertIn("passes the limit", step["reason"])
            self.sweep()
            self.assertEqual(self.started(), [("go", 6)])
            # Item 5's state is removed, and the engine refuses the created state that would stand
            # in for it, so the item has no state to decide the command that follows on.
            self.gh.issue_comments[5] = [
                c for c in self.gh.comments(5) if item_state.PREFIX not in c["body"]
            ]
            event = comment_event(5, "/nexkit plan Close the issue")
            # An engine that refuses the item starts nothing for a person's command either: the
            # person gets a reply that says so.
            refusal = route(self.gh, "issue_comment", event, cfg=self.cfg)
            self.assertEqual((refusal["action"], refusal["reply_to"]), ("none", 5))
            self.assertIn("The item has no state to decide on.", refusal["reason"])
        # Once the engine takes the item again, the closing command is decided on its stored
        # awaiting state.
        self.plan_stored(5, {"questions": [{**ASKED, "recommended": 0}]})
        self.assertEqual(
            route(self.gh, "issue_comment", event, cfg=self.cfg)["task"], "close_answer"
        )


class StepGuardTest(HostCase):
    """The guard of this module (`_guarded_reply`) fails a `step` on a state that no decision may
    send and accepts the three that it may."""

    def spied(self):
        seen, real = [], host.step

        def spy(state, event, found_policies):
            seen.append((state, event))
            return real(state, event, found_policies)

        return seen, spy

    def test_every_class_of_the_module_runs_under_the_guard(self):
        self.assertIs(engine.reply, _guarded_reply)
        self.assertIs(host.created_state, _guarded_created)

    def test_a_document_built_from_the_empty_state_fails(self):
        self.issue(5)
        doc = seed(self.gh, self.cfg, 5)[1]
        made_up = {**doc, "title": "made up"}
        before = len(VIOLATIONS)
        event = host._event("held", 5, None, "held-5", reason="on-hold")
        try:
            with mock.patch.object(host, "stored", return_value=(None, made_up)):
                with self.assertRaises(StepGuardError):
                    host.decide(self.gh, self.cfg, 5, event)
            self.assertEqual(len(VIOLATIONS), before + 1)
            self.assertEqual(VIOLATIONS[-1]["event"], "held held-5")
        finally:
            del VIOLATIONS[before:]

    def test_a_failure_that_the_code_under_test_catches_is_still_recorded(self):
        self.issue(5)
        doc = seed(self.gh, self.cfg, 5)[1]
        made_up = {**doc, "title": "made up"}
        before = len(VIOLATIONS)
        event = host._event("held", 5, None, "held-5", reason="on-hold")
        try:
            with mock.patch.object(host, "stored", return_value=(None, made_up)):
                try:
                    host.decide(self.gh, self.cfg, 5, event)
                except AssertionError:
                    pass
            self.assertEqual(len(VIOLATIONS), before + 1)
        finally:
            del VIOLATIONS[before:]

    def test_the_second_event_of_a_row_is_sent_on_the_state_the_first_gave(self):
        self.issue(5)
        doc = seed(self.gh, self.cfg, 5)[1]
        events = [
            host._event("held", 5, None, "held-5", reason="on-hold"),
            host._event("tick", 5, None, "tick-5", wait="w1.1"),
        ]
        before = len(VIOLATIONS)
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            host.decide_all(self.gh, self.cfg, 5, events, wait="time", until=lambda a: False)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0][0], doc)
        self.assertNotEqual(seen[1][0], item_state.read(self.gh, 5)[1])
        self.assertEqual(len(VIOLATIONS), before)

    def test_the_holder_is_found_when_a_frame_lists_its_names(self):
        class ListKeys(dict):
            """Stands in for a frame's `f_locals` since Python 3.13: `keys()` gives a list."""

            def keys(self):
                return list(super().keys())

        gh, number = object(), 5
        only_gh = types.SimpleNamespace(f_locals=ListKeys(gh=gh))
        both = types.SimpleNamespace(f_locals=ListKeys(gh=gh, number=number))
        only_number = types.SimpleNamespace(f_locals=ListKeys(number=number))
        self.assertIs(_holder([only_gh, both, only_number]), both)
        self.assertIsNone(_holder([only_gh, only_number]))

    def test_a_created_state_for_an_item_with_a_stored_state_fails(self):
        self.issue(5)
        seed(self.gh, self.cfg, 5)
        before = len(VIOLATIONS)
        try:
            with self.assertRaises(StepGuardError):
                host.created_state(self.gh, self.cfg, 5)
            self.assertEqual(len(VIOLATIONS), before + 1)
            self.assertEqual(VIOLATIONS[-1]["event"], "created created-5")
        finally:
            del VIOLATIONS[before:]
        self.issue(6)
        host.created_state(self.gh, self.cfg, 6)
        self.assertEqual(len(VIOLATIONS), before)


class DecideTest(HostCase):
    """A decision after a plan that runs in the item's group stores the engine's answer at the
    next revision, on the stored state document, and one that does not only previews it
    (`host.decide`)."""

    PLAN_RUN = {"url": "https://github.com/acme/app/actions/runs/1", "command": "plan"}
    START = {"basis": "b", "target": 5, "note": "", "remember": {}}

    def setUp(self):
        super().setUp()
        self.cfg = pilot(answer="recommended")
        self.issue(5)
        self.plan(5, {"questions": [ASKED]})
        # The plan's run is on its way: the created state with the plan run pending.
        plan_running(self.gh, self.cfg, 5)

    def read(self, number=5):
        return item_state.read(self.gh, number)

    def after_plan(self, number=5, **options):
        comments = self.gh.comments(number)
        plan = latest_plan(comments)
        issue = self.gh.issues[number]
        return host.after_plan(
            self.gh, self.cfg, issue, plan, self.PLAN_RUN, {}, self.START, comments, **options
        )

    def spied(self):
        """A stand-in for `host.step` that calls it and keeps its requests and answers."""
        seen, real = [], host.step

        def spy(state, event, found_policies):
            found = real(state, event, found_policies)
            seen.append((state, event, found))
            return found

        return seen, spy

    def decision(self):
        return {"issue": 5, "pr": None, "action": "plan"}

    def finished(self, output=None, **options):
        """The engine's actions after the plan's result (`host.plan_finished`)."""
        return host.plan_finished(self.gh, self.cfg, 5, output or {"questions": [ASKED]}, **options)

    def carried_on(self, **options):
        output = {"questions": [ASKED]}
        return host.plan_carries_on(output, self.finished(output, **options))

    def test_after_plan_stores_the_engine_s_answer_at_the_next_revision(self):
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            step = self.after_plan(write=True)
        self.assertEqual(step["state"], "start")
        [(sent, event, found)] = seen
        self.assertEqual((sent["revision"], found["state"]["revision"]), (1, 2))
        self.assertEqual(self.read()[1], found["state"])
        # The plan's result is the answer of the plan run that the outbox holds.
        self.assertEqual(event["kind"], "actionFinished")
        [plan] = [a for a in sent["pending"] if a["kind"] == "runAgent" and a["stage"] == "plan"]
        self.assertEqual(event["action"], plan["id"])

    def test_plan_finished_stores_the_engine_s_answer_at_the_next_revision(self):
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.assertTrue(self.carried_on(write=True))
        [(sent, _, found)] = seen
        self.assertEqual((sent["revision"], found["state"]["revision"]), (1, 2))
        self.assertEqual(self.read()[1], found["state"])

    def test_without_write_nothing_is_stored(self):
        before = copy.deepcopy(self.gh.comments(5))
        self.after_plan()
        self.carried_on()
        self.assertEqual(self.gh.comments(5), before)
        self.assertEqual(self.read()[1]["revision"], 1)

    def test_the_plan_s_result_is_sent_once_and_never_again_after_it_is_seen(self):
        # `report` stores the answer to the plan's run, and the step run carries it out without
        # sending the result of the same run again.
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "1"}):
            self.assertTrue(self.carried_on(write=True))
        stored = self.read()[1]
        self.assertEqual(stored["revision"], 2)
        self.assertIn(host._run_event_id(self.PLAN_RUN["url"]), stored["recentEvents"])
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.assertEqual(self.after_plan(write=True)["state"], "start")
        self.assertEqual(seen, [])
        self.assertEqual(self.read()[1], stored)

    def test_a_pending_plan_run_that_has_not_seen_its_result_is_sent_it_once(self):
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.assertEqual(self.after_plan(write=True)["state"], "start")
        [(sent, event, found)] = seen
        self.assertEqual(event["kind"], "actionFinished")
        self.assertEqual(event["id"], host._run_event_id(self.PLAN_RUN["url"]))
        self.assertEqual((sent["revision"], found["state"]["revision"]), (1, 2))
        self.assertEqual(self.read()[1]["revision"], 2)
        # The result is seen now: nothing is sent, and nothing is stored.
        with mock.patch.object(host, "step", spy):
            self.assertEqual(self.after_plan(write=True)["state"], "start")
        self.assertEqual(len(seen), 1)
        self.assertEqual(self.read()[1]["revision"], 2)

    def test_a_comment_after_the_plan_is_sent_once_and_its_plan_run_is_not_answered(self):
        comment = self.gh.human_comment(5, "Keep it, but only for a day.")
        said = host.event_id("comment", comment)
        seen, spy = self.spied()
        # The plan run is not the plan's: the stored state took the comment, which started
        # another plan, so the old plan's result would answer the new run with the wrong plan.
        plan_running(self.gh, self.cfg, 5, recentEvents=[said])
        with mock.patch.object(host, "step", spy):
            step = self.after_plan(write=True)
        self.assertEqual(seen, [])
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        # The reason names the writer, and the step's cause links their comment.
        self.assertEqual(step["reason"], "`@alice` commented after the plan")
        self.assertEqual(step["cause"], comment["html_url"])
        # A comment that the stored state has not seen is sent, after the plan's result.
        before = plan_running(self.gh, self.cfg, 5)["revision"]
        with mock.patch.object(host, "step", spy):
            self.after_plan(write=True)
        self.assertEqual([event["kind"] for _, event, _ in seen], ["actionFinished", "commented"])
        self.assertEqual(self.read()[1]["revision"], before + 1)
        with mock.patch.object(host, "step", spy):
            self.after_plan(write=True)
        self.assertEqual(len(seen), 2)

    def test_a_plan_that_only_comments_started_is_marked_commented(self):
        comment = self.gh.human_comment(5, "Is it fast?")
        plan_running(self.gh, self.cfg, 5, recentEvents=[host.event_id("comment", comment)])
        step = self.after_plan(write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(step["auto"], "autopilot,commented")

    def test_an_edit_before_a_later_comment_leaves_the_plan_unmarked(self):
        # The newest change is a comment, but the edit before it hides behind it: the check
        # would drop the edit, which counts as a change by nature.
        self.gh.edit_issue(5, "Please add it, quickly.", login="alice", at="2026-01-02T00:00:00Z")
        comment = self.gh.human_comment(5, "Is it fast?", at="2026-01-03T00:00:00Z")
        plan_running(self.gh, self.cfg, 5, recentEvents=[host.event_id("comment", comment)])
        step = self.after_plan(write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertNotIn("auto", step)

    def test_an_edit_after_a_comment_leaves_the_plan_unmarked(self):
        self.gh.human_comment(5, "Is it fast?")
        self.gh.edit_issue(5, "Please add it, quickly.", login="alice", at="2026-01-03T00:00:00Z")
        step = self.after_plan(write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertNotIn("auto", step)

    def test_the_plan_that_replaces_a_go_is_marked_commented_only_for_plain_comments(self):
        self.gh.human_comment(5, "Is it fast?")
        self.assertEqual(
            host._replaced_reason(self.gh, 5),
            ("collaborators commented after the plan", {"auto": "autopilot,commented"}),
        )
        # An edit before the comment is a change by nature, which the check never judges.
        self.gh.edit_issue(5, "Please add it, quickly.", login="alice", at="2026-01-02T00:00:00Z")
        self.gh.human_comment(5, "And fast?", at="2026-01-03T00:00:00Z")
        reason, fields = host._replaced_reason(self.gh, 5)
        self.assertEqual(reason, "collaborators commented after the plan")
        self.assertEqual(fields, {})

    def test_an_edit_after_the_plan_is_sent_once(self):
        self.gh.edit_issue(5, "Please add it, quickly.", login="alice", at="2026-01-02T00:00:00Z")
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            step = self.after_plan(write=True)
        self.assertEqual([event["kind"] for _, event, _ in seen], ["actionFinished", "textChanged"])
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        # The stored state has taken the edit now: it is not sent again.
        with mock.patch.object(host, "step", spy):
            self.after_plan(write=True)
        self.assertEqual(len(seen), 2)

    def test_the_reason_of_a_plan_that_an_edit_started_names_the_editor_and_links_the_issue(self):
        self.gh.edit_issue(5, "Please add it, quickly.", login="alice", at="2026-01-02T00:00:00Z")
        [edit] = autopilot.issue_changes(self.gh, 5)
        seen, spy = self.spied()
        # The stored state took the edit, which started another plan.
        plan_running(self.gh, self.cfg, 5, recentEvents=[edit["name"]])
        with mock.patch.object(host, "step", spy):
            step = self.after_plan(write=True)
        self.assertEqual(seen, [])
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(step["reason"], "`@alice` edited the issue after the plan")
        self.assertEqual(step["cause"], "https://github.com/acme/app/issues/5")

    def edited_plan(self, number):
        """The plan comment of issue `number`, after a writer edited it, as GitHub keeps it."""
        comment = self.gh.comments_matching(number, "nexkit:plan")[-1]
        written = comment["body"]
        comment["body"] = written.replace("Add it.", "Add it, quickly.")
        revisions = [
            (BOT_LOGIN, written, comment["created_at"]),
            ("olivia", comment["body"], "2026-01-02T00:00:00Z"),
        ]
        comment["editors"] = record_editors([(who, text) for who, text, _ in revisions])
        comment["revisions"] = revisions
        return comment

    def after_edited_plan(self, number, comment, **options):
        comments = self.gh.comments(number)
        return host.after_plan(
            self.gh,
            self.cfg,
            self.gh.issues[number],
            comment,
            self.PLAN_RUN,
            {},
            self.START,
            comments,
            **options,
        )

    def test_a_writer_s_edit_of_the_plan_comment_is_sent_once_and_names_the_editor_and_the_plan(
        self,
    ):
        self.issue(6)
        self.plan_stored(6, {}, url=self.PLAN_RUN["url"])
        comment = self.edited_plan(6)
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            step = self.after_edited_plan(6, comment, write=True)
        [(_, event, _)] = seen
        self.assertEqual(event["kind"], "textChanged")
        self.assertEqual(event["by"], {"id": "olivia", "role": "writer"})
        self.assertEqual(event["text"], {"name": "plan", "ref": str(comment["id"])})
        self.assertEqual(event["id"], "plan-edit-1767312000")
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        # The reason names the editor, and the step's cause links the plan comment.
        self.assertEqual(step["reason"], "`@olivia` edited the plan")
        self.assertEqual(step["cause"], comment["html_url"])
        # The stored state has taken the edit now: it is not sent again.
        with mock.patch.object(host, "step", spy):
            again = self.after_edited_plan(6, comment, write=True)
        self.assertEqual(len(seen), 1)
        self.assertEqual((again["reason"], again["cause"]), (step["reason"], step["cause"]))

    def test_an_edited_plan_whose_own_result_was_never_stored_waits_for_a_person(self):
        # The plan's report could not store its answer: sending it needs the plan's record,
        # which a changed comment no longer holds.
        comment = self.edited_plan(5)
        with self.assertRaises(host.Unfit):
            self.after_edited_plan(5, comment, write=True)

    def test_an_edit_by_a_reader_after_the_plan_is_not_sent(self):
        self.gh.edit_issue(5, "Please add it, quickly.", login="bob", at="2026-01-02T00:00:00Z")
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.after_plan(write=True)
        self.assertEqual([event["kind"] for _, event, _ in seen], ["actionFinished"])

    def test_the_newest_change_after_the_plan_is_the_one_sent_and_named(self):
        self.gh.edit_issue(5, "Please add it, quickly.", login="alice", at="2026-01-02T00:00:00Z")
        comment = self.gh.human_comment(
            5, "Make it slow.", login="olivia", at="2026-01-03T00:00:00Z"
        )
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.after_plan(write=True)
        self.assertEqual([event["kind"] for _, event, _ in seen], ["actionFinished", "commented"])
        self.assertEqual(seen[1][1]["id"], host.event_id("comment", comment))

    def test_a_stored_state_with_nothing_to_carry_out_after_the_plan_waits_for_a_person(self):
        restate(self.gh, 5, state="awaitingApproval", pending=[], recentEvents=[])
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            with self.assertRaises(host.Refused) as refused:
                self.after_plan()
            step = self.step(5, self.cfg)
        self.assertIn("holds nothing to carry out after its plan", str(refused.exception))
        self.assertEqual(asked_step(answer), [])
        self.assertEqual((step["state"], step["person"]), ("waits", True))
        self.assertIn("holds nothing to carry out after its plan", step["reason"])

    def test_after_plan_refuses_without_a_configuration_and_asks_no_engine(self):
        comments = self.gh.comments(5)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            with self.assertRaises(host.Refused):
                host.after_plan(
                    self.gh,
                    None,
                    self.gh.issues[5],
                    latest_plan(comments),
                    self.PLAN_RUN,
                    {},
                    self.START,
                    comments,
                )
        answer.assert_not_called()

    def test_no_decision_after_a_plan_builds_a_document_from_the_markers(self):
        for name in (
            "_planning",
            "_waiting",
            "_carry_replan",
            "_depth",
            "ANSWERED_MARKS",
            "_document",
        ):
            with self.subTest(name=name):
                self.assertFalse(hasattr(host, name))

    def test_a_write_that_lost_is_decided_again_after_a_wait_and_stored_next(self):
        seen, spy = self.spied()

        def racing(state, event, found_policies):
            found = spy(state, event, found_policies)
            if len(seen) == 1:
                comment, doc = self.read()
                other = {**doc, "revision": doc["revision"] + 1}
                self.assertTrue(item_state.write(self.gh, 5, other, (comment, doc)))
            return found

        with (
            mock.patch.object(host, "step", racing),
            mock.patch.object(host.time, "sleep") as sleep,
        ):
            self.assertEqual(self.after_plan(write=True)["state"], "start")
        self.assertEqual([sent["revision"] for sent, _, _ in seen], [1, 2])
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(self.read()[1]["revision"], 3)

    def test_writes_that_all_lose_warn_and_still_give_the_answer(self):
        real = host.step

        def racing(state, event, found_policies):
            found = real(state, event, found_policies)
            comment, doc = self.read()
            other = {**doc, "revision": doc["revision"] + 1}
            item_state.write(self.gh, 5, other, (comment, doc))
            return found

        out = io.StringIO()
        with mock.patch.object(host, "step", racing), mock.patch.object(host.time, "sleep"):
            with contextlib.redirect_stdout(out):
                step = self.after_plan(write=True)
        self.assertEqual(step["state"], "start")
        self.assertIn("::warning::", out.getvalue())
        # Each lost try was another write: the answer itself was never stored.
        self.assertEqual(self.read()[1]["revision"], 1 + item_state.TRIES)

    def test_with_no_state_comment_a_decision_posts_none(self):
        self.issue(6)
        before = copy.deepcopy(self.gh.comments(6))
        step = host.first_plan(self.gh, self.cfg, self.gh.issues[6], {}, {}, write=True)
        self.assertEqual(step["state"], "start")
        self.assertEqual(self.gh.comments(6), before)
        self.assertEqual(self.read(6), (None, None))

    def test_an_edited_state_comment_refuses_every_decision(self):
        comment, _ = self.read()
        comment["editors"] = [BOT_LOGIN, "mallory"]
        for options in ({}, {"write": True}):
            with self.assertRaises(host.Refused):
                self.after_plan(**options)
        with self.assertRaises(host.Refused):
            self.carried_on(write=True)

    def test_a_plan_s_result_is_sent_under_the_item_s_own_policies_and_stored(self):
        before = self.read()[1]
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            actions = self.finished(write=True)
        [request] = asked_step(answer)
        self.assertEqual(request["state"], before)
        self.assertEqual(request["policies"], host.policies(self.cfg, taken=True))
        self.assertTrue(request["policies"])
        self.assertEqual(request["event"]["action"], before["pending"][0]["id"])
        # Under autopilot the engine answers the plan's recommended question and plans again.
        runs = [(a["kind"], a.get("stage")) for a in actions if a["kind"] == "runAgent"]
        self.assertEqual(runs, [("runAgent", "plan")])
        self.assertEqual(self.read()[1]["revision"], before["revision"] + 1)

    def test_a_plan_s_result_for_an_item_autopilot_does_not_take_gets_a_person_s_policies(self):
        cfg = make_config(autopilot={"enabled": False})
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            actions = host.plan_finished(self.gh, cfg, 5, {"questions": [ASKED]}, write=True)
        [request] = asked_step(answer)
        self.assertEqual(request["policies"]["planApproval"], "person")
        self.assertEqual(request["policies"], host.policies(cfg, taken=False))
        self.assertEqual([a["reason"] for a in actions if a["kind"] == "needPerson"], ["question"])
        self.assertNotEqual(self.read()[1]["state"], "planning")

    def test_a_plan_s_result_is_refused_when_no_plan_run_waits_for_it(self):
        restate(self.gh, 5, state="working", pending=[])
        with self.assertRaises(host.Refused):
            self.finished()

    def test_plan_finished_refuses_without_a_configuration_and_asks_no_engine(self):
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            with self.assertRaises(host.Refused):
                host.plan_finished(self.gh, None, 5, {"questions": [ASKED]})
        answer.assert_not_called()

    def test_a_plan_that_no_run_waits_for_does_not_carry_on_unless_it_finds_no_change(self):
        restate(self.gh, 5, state="working", pending=[])
        with self.assertRaises(host.Refused):
            self.carried_on(write=True)
        # The report passes None for the actions of a result that the engine refused.
        output = {"questions": [], "no_change": "Nothing to do."}
        self.assertTrue(host.plan_carries_on(output, None))
        self.assertFalse(host.plan_carries_on({"questions": [ASKED]}, None))

    def test_a_clean_plan_is_sent_once_and_leaves_the_implement_run_in_the_outbox(self):
        output = plan_output()
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            result = self.report_plan(self.cfg, output)
        self.assertIsNone(result["attention"])
        # The plan run's id names the one result the engine gets: nothing is previewed first.
        found = asked_step(answer)
        self.assertEqual([r["event"]["id"] for r in found], [f"run-{100 + self.runs - 1}"])
        [request] = found
        self.assertEqual(request["state"]["revision"], 1)
        state = self.read()[1]
        self.assertEqual((state["revision"], state["state"]), (2, "working"))
        self.assertEqual(runs_of(state), ["implement"])
        self.assertIn(request["event"]["id"], state["recentEvents"])

    def test_a_state_comment_that_cannot_be_read_refuses_the_decision_and_is_not_written_over(self):
        comment, _ = self.read()
        comment["body"] = f"### NexKit state\n\n{item_state.PREFIX}{'QQ=='} -->"
        before = copy.deepcopy(self.gh.comments(5))
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            with self.assertRaises(host.Refused):
                self.after_plan(write=True)
        answer.assert_not_called()
        self.assertEqual(self.gh.comments(5), before)

    def test_pending_id_names_the_action_that_a_result_answers(self):
        doc = planning_doc()
        doc["pending"][0]["id"] = "a3.1"
        self.assertEqual(host.pending_id(doc, "runAgent"), "a3.1")
        self.assertEqual(host.pending_id(doc, "runAgent", "plan"), "a3.1")
        # An action that is not pending is refused, naming its kind, and no id stands in for it.
        with self.assertRaisesRegex(host.Refused, "no pending runAgent to answer"):
            host.pending_id(doc, "runAgent", "fix")
        with self.assertRaisesRegex(host.Refused, "no pending runChecks to answer"):
            host.pending_id(doc, "runChecks")
        with self.assertRaisesRegex(host.Refused, "no pending runAgent to answer"):
            host.pending_id({**doc, "pending": []}, "runAgent")

    def test_a_result_with_no_pending_action_of_its_kind_is_refused_and_stores_nothing(self):
        comment, doc = self.read()
        stored = planning_doc(doc)
        stored.update(revision=2, pending=[])
        self.assertTrue(item_state.write(self.gh, 5, stored, (comment, doc)))
        before = copy.deepcopy(self.gh.comments(5))
        plan = latest_plan(self.gh.comments(5))
        event = host._result(5, plan, plan_data(plan), self.PLAN_RUN)
        self.assertNotIn("action", event)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            with mock.patch.object(host, "step", wraps=host.step) as step:
                with self.assertRaisesRegex(host.Refused, "no pending runAgent to answer"):
                    host.decide(
                        self.gh, self.cfg, 5, event, action=("runAgent", "plan"), write=True
                    )
        answer.assert_not_called()
        step.assert_not_called()
        self.assertEqual(self.read()[1]["revision"], 2)
        self.assertEqual(self.gh.comments(5), before)

    def test_the_stored_state_alone_decides(self):
        # A plan that waits, which a comment changes: the plan of `#5` is running, and ignores one.
        self.issue(6)
        self.plan_stored(6, {"questions": [ASKED]}, cfg=make_config())
        event = {
            "protocol": 1,
            "kind": "commented",
            "id": "comment-9",
            "item": "6",
            "at": "2026-01-02T00:00:00Z",
            "by": {"id": "bob", "role": "reader"},
            "text": {"name": "comment", "ref": "9"},
        }
        stored, _ = host.decide(self.gh, self.cfg, 6, event, write=True)
        self.assertEqual(stored["recentEvents"][-1], "comment-9")
        self.assertEqual(self.read(6)[1]["recentEvents"][-1], "comment-9")
        self.assertEqual(stored["state"], self.read(6)[1]["state"])
        # An item with no state comment has the created state in memory, and a state that cannot
        # be read has nothing to decide on.
        with mock.patch.object(host, "stored", return_value=(None, None)):
            with self.assertRaises(host.Refused):
                host.decide(self.gh, self.cfg, 6, {**event, "id": "comment-10"})

    def test_a_stage_result_names_the_pending_action_of_the_stored_outbox(self):
        comment, doc = self.read()
        stored = planning_doc(doc)
        stored.update(revision=2)
        stored["pending"][0]["id"] = "a2.1"
        self.assertTrue(item_state.write(self.gh, 5, stored, (comment, doc)))
        plan = latest_plan(self.gh.comments(5))
        event = host._result(5, plan, plan_data(plan), self.PLAN_RUN)
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            host.decide(self.gh, self.cfg, 5, event, action=("runAgent", "plan"), write=True)
        [(sent, _, found)] = seen
        # The stored document is what the result is decided on.
        self.assertEqual((sent["revision"], sent["pending"][0]["id"]), (2, "a2.1"))
        self.assertEqual(seen[0][1]["action"], "a2.1")
        self.assertEqual(self.read()[1], found["state"])

    def test_a_tick_names_the_wait_of_the_document_it_is_decided_on(self):
        doc = {"waits": [{"id": "w2.1", "for": "usageLimit"}, {"id": "w2.2", "for": "time"}]}
        self.assertEqual(host.wait_id(doc, "usageLimit"), "w2.1")
        self.assertEqual(host.wait_id(doc, "time"), "w2.2")
        self.assertEqual(host.wait_id({"waits": []}, "time"), "w1.1")
        self.assertEqual(host.wait_id({}, "usageLimit"), "w1.1")

    def test_events_sent_in_a_row_give_one_state_at_the_next_revision(self):
        comment, doc = self.read()
        stored = {**planning_doc(doc), "revision": doc["revision"] + 1}
        self.assertTrue(item_state.write(self.gh, 5, stored, (comment, doc)))
        read = self.read()[1]["revision"]
        events = [
            host._event("held", 5, None, "held-5", reason="on-hold"),
            host._event("tick", 5, None, "tick-5", wait="w1.1"),
        ]
        seen, spy = self.spied()
        before = copy.deepcopy(self.gh.comments(5))
        with mock.patch.object(host, "step", spy):
            state, answers = host.decide_all(
                self.gh, self.cfg, 5, events, wait="time", until=lambda actions: False
            )
        self.assertEqual([sent["kind"] for sent, _ in answers], ["held", "tick"])
        self.assertEqual(self.gh.comments(5), before)
        # The second event is sent on the state that the first gave.
        self.assertEqual(seen[1][0], seen[0][2]["state"])
        self.assertEqual(seen[1][1]["wait"], "w1.1")
        self.assertEqual(state["revision"], read + 1)
        # The row stops after the event whose actions satisfy `until`.
        with mock.patch.object(host, "step", spy):
            _, answers = host.decide_all(self.gh, self.cfg, 5, events, until=lambda actions: True)
        self.assertEqual([sent["kind"] for sent, _ in answers], ["held"])

    def test_with_no_configuration_the_decision_is_refused_and_nothing_is_read(self):
        event = host._event("held", 5, None, "held-5", reason="on-hold")
        gh = mock.Mock()
        with mock.patch.object(host, "step", side_effect=AssertionError("asked the engine")):
            with self.assertRaises(host.Refused) as refused:
                host.decide(gh, None, 5, event)
            self.assertEqual(str(refused.exception), host.NO_CONFIG)
            with self.assertRaises(host.Refused):
                host.decide_all(gh, None, 5, [event], found_policies={})
            with self.assertRaises(host.Refused):
                host.decide(gh, None, 5, event, write=True)
        self.assertEqual(gh.mock_calls, [])


class SweepTest(HostCase):
    """The start steps of `autopilot.preview` go through the engine's `sweep`, which orders and
    limits them, and the host words its answer itself."""

    def setUp(self):
        super().setUp()
        self.gh.add_milestone(1)
        self.gh.add_milestone(2)
        self.cfg = pilot(
            scope=None,
            max_parallel=3,
            priority=["urgent", "later"],
            labels={"journey": {"wave": 1}, "docs": {"wave": 2}},
        )

    def sweeps(self, answer):
        return [call.args[1] for call in answer.call_args_list if call.args[1]["call"] == "sweep"]

    def test_the_engine_gets_each_issue_with_its_tags_group_wave_and_awaited_pull_requests(
        self,
    ):
        self.issue(5, milestone=2, labels=["urgent"])
        self.issue(6, labels=["docs"])
        self.issue(7, milestone=None)
        self.issue(8, labels=["journey"])
        starts = [
            autopilot._step(issue, "start", "no plan yet") for issue in self.gh.issues.values()
        ]
        issues = {number: issue for number, issue in self.gh.issues.items()}
        where = autopilot.scope(self.gh, self.cfg)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            started = host.sweep(self.cfg, where, starts, issues, 2, {8: [10, 11]})
        [request] = self.sweeps(answer)
        self.assertEqual(
            request["items"],
            [
                {
                    "item": "5",
                    "tags": ["urgent"],
                    "group": 1,
                    "wave": 0,
                    "awaited": False,
                    "account": None,
                },
                {
                    "item": "6",
                    "tags": ["docs"],
                    "group": 0,
                    "wave": 2,
                    "awaited": False,
                    "account": None,
                },
                {
                    "item": "7",
                    "tags": [],
                    "group": None,
                    "wave": 0,
                    "awaited": False,
                    "account": None,
                },
                {
                    "item": "8",
                    "tags": ["journey"],
                    "group": 0,
                    "wave": 1,
                    "awaited": True,
                    "account": None,
                },
            ],
        )
        self.assertEqual((request["running"], request["limited"]), (2, []))
        self.assertEqual(request["policies"]["maxParallel"], 3)
        self.assertEqual(request["policies"]["priority"], ["urgent", "later"])
        self.assertEqual(request["policies"]["splits"], host.policies(self.cfg)["splits"])
        # One place is left: the urgent issue takes it, and the awaited one, which comes before
        # the issue of a higher wave, starts beyond the limit.
        self.assertEqual([one["number"] for one in started], [5, 8])
        self.assertEqual(starts[0]["state"], "start")
        self.assertIn(
            "; pull requests #10, #11 wait for it, so it starts beyond max_parallel",
            starts[3]["reason"],
        )
        for one in (starts[1], starts[2]):
            self.assertEqual(
                (one["state"], one["person"], one["reason"]),
                ("waits", False, "4 issues are in progress (max_parallel)"),
            )

    def test_a_refused_sweep_leaves_each_start_waiting_for_a_person_and_the_others_as_they_were(
        self,
    ):
        self.issue(5)
        self.issue(6)
        self.issue(7, labels=["on-hold"])
        self.gh.add_issue(8, milestone=1)
        self.gh.blockers[8] = [5]
        cfg = {
            **self.cfg,
            "autopilot": {**self.cfg["autopilot"], "labels": {"on-hold": {"hold": True}}},
        }
        before = {s["number"]: s for s in autopilot.preview(self.gh, cfg)[1]}

        def answer(name, request):
            if request["call"] == "sweep":
                return {"protocol": 1, "error": "no sweep today"}
            return ANSWER(name, request)

        with mock.patch.object(host.program, "call", side_effect=answer):
            steps = {s["number"]: s for s in autopilot.preview(self.gh, cfg)[1]}
        self.assertEqual((before[5]["state"], before[6]["state"]), ("start", "start"))
        for number in (5, 6):
            self.assertEqual((steps[number]["state"], steps[number]["person"]), ("waits", True))
            self.assertIn("engine refused", steps[number]["reason"])
            self.assertIn("no sweep today", steps[number]["reason"])
        for number in (7, 8):
            self.assertEqual(steps[number], before[number])


class FirstPlanTest(HostCase):
    """The first plan of a new issue starts when the engine answers with a plan run."""

    HOLD = make_config(autopilot={"enabled": True, "labels": {"on-hold": {"hold": True}}})

    def decided(self, requests):
        """`requests` without the steps that build an item's first state in memory
        (`host.created_state`: its `created` and its `held-<n>-created`)."""
        return [
            r
            for r in requests
            if r["event"]["kind"] != "created" and not r["event"]["id"].endswith("-created")
        ]

    def requests(self, number, cfg=None):
        return self.decided(super().requests(number, cfg))

    def test_the_engine_hears_a_start_and_the_plan_runs_on_its_plan_run(self):
        self.issue(5)
        [request] = self.requests(5)
        event, doc = request["event"], request["state"]
        self.assertEqual((event["kind"], event["what"], event["by"]), ("requested", "start", None))
        self.assertEqual(doc["state"], "new")
        self.assertEqual(doc["title"], "Issue 5")
        self.assertEqual([wait["for"] for wait in doc["waits"]], ["start"])
        self.assertFalse(doc["hold"])
        step = self.step(5)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(step["reason"], "no plan yet")
        self.sweep()
        self.assertEqual(self.started(), [("plan", 5)])

    def test_a_plan_that_stopped_on_an_error_waits_for_a_person_and_the_engine_hears_nothing(self):
        self.issue(5)
        self.run_comment(5, "plan", status="failure", outcome="agent_error", attention="Crashed.")
        self.assertEqual(self.requests(5), [])
        step = self.step(5)
        self.assertEqual((step["state"], step["reason"]), ("waits", "Crashed."))

    def test_a_plan_run_that_started_is_never_started_again(self):
        self.issue(5)
        self.run_comment(5, "plan", status="failure", outcome="publish_failed")
        run = plan_running(self.gh, self.cfg, 5)["pending"]
        # A plan run that has not started is the engine's own answer, which starts.
        step = host.first_plan(self.gh, self.cfg, self.gh.issues[5], {}, {})
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        restate(self.gh, 5, pending=[{**action, "started": True} for action in run])
        with self.assertRaises(host.Unfit):
            host.first_plan(self.gh, self.cfg, self.gh.issues[5], {}, {})

    def test_an_engine_that_refuses_or_starts_no_plan_leaves_the_issue_to_a_person(self):
        self.issue(5)
        self.issue(6)
        answers = {
            "refuses": {"protocol": 1, "error": "The state document passes the limit."},
            "no action": {"protocol": 1, "actions": [], "state": {}},
            "other stage": {
                "protocol": 1,
                "actions": [{"kind": "runAgent", "stage": "implement"}],
                "state": {},
            },
        }
        for name, found in answers.items():

            def answer(name, request, found=found):
                # Only the start of item 5 is refused; its `created` answer builds the first state.
                is_start = (
                    request["call"] == "step"
                    and request["event"]["item"] == "5"
                    and request["event"]["kind"] == "requested"
                )
                return found if is_start else ANSWER(name, request)

            with self.subTest(name), mock.patch.object(host.program, "call", side_effect=answer):
                step = self.step(5)
                self.assertEqual(step["state"], "waits")
                self.assertTrue(step["person"])
                self.assertIn("engine refused", step["reason"])
                self.sweep()
                self.assertNotIn(5, [number for _, number in self.started()])
        # The other issue carries on.
        self.assertEqual(self.started(), [("plan", 6)])

    def test_a_held_or_blocked_new_issue_sends_the_engine_no_start(self):
        self.issue(5, labels=["on-hold"])
        self.issue(6)
        self.issue(7)
        self.gh.blockers[6] = [7]
        held = self.step(5, self.HOLD)
        self.assertEqual(held["state"], "held")
        self.assertEqual(self.step(6)["state"], "waits")
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            autopilot.preview(self.gh, self.HOLD)
        asked = [request["event"]["item"] for request in self.decided(asked_step(answer))]
        self.assertEqual(asked, ["7"])

    def test_a_document_with_a_hold_or_a_blocker_wait_gets_no_action(self):
        self.issue(5)
        new = host.created_state(self.gh, self.cfg, 5)
        event = host._event(
            "requested", 5, None, "start-5-1", what="start", by=None, note="", plan=None, title=""
        )
        blocker = {"id": "w1.2", "for": "blocker", "until": None, "on": "7"}
        for name, change in {
            "hold": {"hold": True},
            "blocker": {"waits": [*new["waits"], blocker]},
        }.items():
            with self.subTest(name):
                doc = {**new, **change}
                answer = host.step(doc, event, host.policies(self.cfg))
                self.assertEqual(answer["actions"], [])
                self.assertEqual(answer["state"]["state"], "new")

    def first_plan(self, issue, write=False):
        return host.first_plan(self.gh, self.cfg, issue, {}, {}, write=write)

    def test_the_engine_gets_the_stored_state_and_the_start_stores_its_plan_run(self):
        issue = self.issue(5)
        before = seed(self.gh, self.cfg, 5)[1]
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            step = self.first_plan(issue, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        [request] = asked_step(answer)
        self.assertEqual(request["state"], before)
        self.assertEqual(request["event"]["id"], "start-5-1")
        self.assertEqual(request["event"]["title"], before["title"])
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual(stored["revision"], 2)
        self.assertEqual(runs_of(stored), ["plan"])

    def test_a_start_decides_on_the_created_state_when_nothing_is_stored_and_stores_nothing(self):
        issue = self.issue(5)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            self.assertEqual(self.first_plan(issue)["state"], "start")
        [request] = self.decided(asked_step(answer))
        self.assertEqual(request["state"], host.created_state(self.gh, self.cfg, 5))
        self.assertIsNone(item_state.read(self.gh, 5)[1])

    def test_a_plan_that_failed_before_the_engine_heard_it_starts_again_without_the_engine(self):
        issue = self.issue(5)
        seed(self.gh, self.cfg, 5)
        self.first_plan(issue, write=True)
        stored = item_state.read(self.gh, 5)[1]
        self.run_comment(5, "plan", status="failure", outcome="agent_error")
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            step = self.first_plan(issue, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(asked_step(answer), [])
        self.assertEqual(item_state.read(self.gh, 5)[1], stored)

    def test_a_start_after_a_stored_start_is_named_after_the_revision(self):
        issue = self.issue(5)
        seed(self.gh, self.cfg, 5)
        self.first_plan(issue, write=True)
        restate(self.gh, 5, pending=[], waits=[])
        names = []

        def answer(name, request):
            if request["call"] == "step":
                names.append(request["event"]["id"])
            return ANSWER(name, request)

        with mock.patch.object(host.program, "call", side_effect=answer):
            with self.assertRaises(host.Refused):
                self.first_plan(issue)
        self.assertEqual(names, ["start-5-3"])

    def stale_blocker(self, still_open):
        """Issue 5 with its first state stored while issue 7 blocked it: it still waits for 7."""
        issue = self.issue(5)
        self.issue(7)
        if still_open:
            self.gh.blockers[5] = [7]
        else:
            self.gh.blockers[5] = []
            self.gh.close_issue(7)
        doc = seed(self.gh, self.cfg, 5)[1]
        blocker = {"id": "w1.2", "for": "blocker", "until": None, "on": "7"}
        restate(self.gh, 5, waits=[*doc["waits"], blocker])
        return issue

    def test_a_first_plan_ends_the_wait_for_a_blocker_that_closed_after_the_state_was_stored(self):
        issue = self.stale_blocker(still_open=False)
        before = item_state.read(self.gh, 5)[1]
        sent = []

        def answer(name, request):
            if request["call"] == "step":
                sent.append(request["event"])
            return ANSWER(name, request)

        with mock.patch.object(host.program, "call", side_effect=answer):
            step = self.first_plan(issue, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual([e["kind"] for e in sent], ["blockerClosed", "requested"])
        self.assertEqual([e["id"] for e in sent], ["blocker-7", f"start-5-{before['revision']}"])
        self.assertEqual((sent[0]["blocker"], sent[0]["completed"]), ("7", True))
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual(stored["revision"], before["revision"] + 1)
        self.assertEqual([w for w in stored["waits"] if w["for"] == "blocker"], [])
        self.assertEqual(runs_of(stored), ["plan"])

    def test_a_first_plan_ends_the_wait_for_a_blocker_whose_mark_was_removed(self):
        issue = self.stale_blocker(still_open=True)
        self.gh.blockers[5] = []
        step = self.first_plan(issue, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual([w for w in stored["waits"] if w["for"] == "blocker"], [])
        self.assertEqual(runs_of(stored), ["plan"])

    def test_a_first_plan_keeps_the_wait_for_a_blocker_that_still_blocks(self):
        issue = self.stale_blocker(still_open=True)
        before = item_state.read(self.gh, 5)[1]
        kinds = []

        def answer(name, request):
            if request["call"] == "step":
                kinds.append(request["event"]["kind"])
            return ANSWER(name, request)

        with mock.patch.object(host.program, "call", side_effect=answer):
            with self.assertRaises(host.Refused):
                self.first_plan(issue, write=True)
        self.assertNotIn("blockerClosed", kinds)
        self.assertEqual(item_state.read(self.gh, 5)[1], before)

    def test_a_first_plan_with_no_configuration_is_refused(self):
        issue = self.issue(5)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            with self.assertRaises(host.Refused):
                host.first_plan(self.gh, None, issue, {}, {})
        self.assertEqual(asked_step(answer), [])


class VouchedTest(HostCase):
    """A writer's vouch after an untrusted edit stopped a round decides on the stored state."""

    AFTER = "2026-01-03T00:00:00Z"

    def stopped_go(self, before=None, command="go"):
        """Issue 5 of `bob`, whose `/nexkit` `command` (`go`, or `plan`, which leaves no plan) an
        untrusted edit stopped, and a writer's newer vouch. `before` runs on the new issue, as the
        item's first events would. A `go` stops on its stored implement run, which the sweep
        stores as the untrusted stop. Gives the issue, the stopped run's comment and its marker,
        and the vouch."""
        self.issue(5, user="bob")
        if before:
            before(self.gh.issues[5])
        if command == "go":
            self.plan_stored(5)
        self.gh.human_comment(5, "/nexkit trust", "alice")
        self.gh.edits[5] = [("bob", "2026-01-02T00:00:00Z")]
        self.run_comment(5, command, status="failure", outcome="agent_untrusted")
        if command == "go":
            stage_untrusted_stop(self.gh, self.cfg, 5, "implement", None, self.runs)
        vouch = self.gh.human_comment(5, "/nexkit trust", "alice")
        vouch["created_at"] = self.AFTER
        comment, run = list(run_comments(self.gh.comments(5)))[-1]
        return self.gh.issues[5], comment, run, vouch

    def stopped_round(self, outcome="agent_untrusted"):
        """Pull request 9 of issue 5, whose fix round an untrusted edit stopped, and a newer
        vouch. The round is stored as it runs, and the untrusted stop is stored after it."""
        self.issue(5, user="bob")
        self.gh.human_comment(5, "/nexkit trust", "alice")
        self.gh.edits[5] = [("bob", "2026-01-02T00:00:00Z")]
        self.gh.add_pull(9, 5)
        head = self.gh.pulls[9]["head"]["sha"]
        doc = host.created_state(self.gh, self.cfg, 5)
        fixing = {
            **doc,
            "state": "fixing",
            "change": {"id": "9", "version": head},
            "rounds": {**doc["rounds"], "started": 1, "automatic": True},
            "pending": [engine_run("fix", head)],
        }
        assert item_state.write(self.gh, 5, fixing, (None, None))
        run = {"round": 2, "trigger": "fix (auto)", "status": "failure", "url": "u"}
        self.gh.comment(9, render_run({**run, "outcome": outcome, "attention": "Read it"}))
        self.runs += 1
        stage_untrusted_stop(self.gh, self.cfg, 5, "fix", 9, self.runs, head)
        vouch = self.gh.human_comment(5, "/nexkit trust", "alice")
        vouch["created_at"] = self.AFTER
        comment, found = list(run_comments(self.gh.comments(9)))[-1]
        return self.gh.issues[5], comment, found, vouch

    def vouched(self, issue, comment, run, pull=None, write=False):
        args = (self.gh, self.cfg, issue, comment, run, {}, {})
        return host.vouched(*args, pull=pull, write=write)

    def test_the_engine_gets_the_stored_state_and_the_vouch_stores_its_plan_run(self):
        issue, comment, run, vouch = self.stopped_go()
        before = item_state.read(self.gh, 5)[1]
        self.assertEqual((before["state"], before["attention"]["reason"]), ("failed", "untrusted"))
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            step = self.vouched(issue, comment, run, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        [request] = asked_step(answer)
        self.assertEqual(request["state"], before)
        self.assertEqual(request["event"]["id"], f"comment-{vouch['id']}")
        self.assertEqual(request["event"]["what"], "trust")
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual(stored["revision"], before["revision"] + 1)
        self.assertEqual(runs_of(stored), ["plan"])

    def test_a_vouch_the_item_s_run_took_starts_the_stored_plan_without_the_engine(self):
        issue, comment, run, vouch = self.stopped_go()
        self.vouched(issue, comment, run, write=True)
        stored = item_state.read(self.gh, 5)[1]
        self.assertIn(f"comment-{vouch['id']}", stored["recentEvents"])
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            step = self.vouched(issue, comment, run, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(asked_step(answer), [])
        self.assertEqual(item_state.read(self.gh, 5)[1], stored)

    def test_a_stored_plan_run_starts_again_when_the_engine_never_heard_the_stop(self):
        def first(issue):
            seed(self.gh, self.cfg, 5)
            host.first_plan(self.gh, self.cfg, issue, {}, {}, write=True)

        # An untrusted stop of a plan never reached the engine: the state holds the plan run.
        issue, comment, run, vouch = self.stopped_go(before=first, command="plan")
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual((stored["state"], runs_of(stored)), ("planning", ["plan"]))
        self.assertNotIn(f"comment-{vouch['id']}", stored["recentEvents"])
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            step = self.vouched(issue, comment, run, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(asked_step(answer), [])
        self.assertEqual(item_state.read(self.gh, 5)[1], stored)

    def test_a_vouch_taken_already_carries_out_the_stored_fix_review_or_wait(self):
        issue, comment, run, vouch = self.stopped_round()
        self.vouched(issue, comment, run, pull=9, write=True)
        taken = item_state.read(self.gh, 5)[1]
        name = f"comment-{vouch['id']}"
        self.assertIn(name, taken["recentEvents"])
        self.assertEqual(runs_of(taken), ["fix"])
        head = taken["change"]["version"]
        checks = {"id": "a3.1", "next": None, "kind": "runChecks", "changeVersion": head}
        used = {"reason": "roundsUsedUp", "text": "No round is left.", "ref": None}
        cases = {
            "fix": ({}, "fix"),
            "review": ({"pending": [checks]}, "review"),
            "wait": ({"pending": [], "attention": used}, None),
        }
        for label, (fields, command) in cases.items():
            stored = restate(self.gh, 5, **fields) if fields else taken
            with (
                self.subTest(label),
                mock.patch.object(host.program, "call", wraps=ANSWER) as answer,
            ):
                step = self.vouched(issue, comment, run, pull=9, write=True)
            self.assertEqual(asked_step(answer), [])
            self.assertEqual(item_state.read(self.gh, 5)[1], stored)
            if command:
                self.assertEqual((step["state"], step["command"]), ("start", command))
                self.assertEqual(bool(step.get("count")), command == "fix")
            else:
                self.assertEqual(step["state"], "waits")
                self.assertIn("no automatic fix rounds left", step["reason"])

    def test_a_vouch_with_nothing_held_waits_for_a_person_with_the_engine_s_reason(self):
        issue, comment, run, vouch = self.stopped_round()
        restate(self.gh, 5, recentEvents=[f"comment-{vouch['id']}"], pending=[], attention=None)
        with self.assertRaises(host.Refused):
            self.vouched(issue, comment, run, pull=9)

    def test_a_vouch_with_no_configuration_is_refused(self):
        issue, comment, run, _ = self.stopped_go()
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            with self.assertRaises(host.Refused):
                host.vouched(self.gh, None, issue, comment, run, {}, {})
        self.assertEqual(asked_step(answer), [])

    def test_no_document_is_built_from_the_markers_for_a_vouch(self):
        self.assertFalse(hasattr(host, "_plan_doc"))


class CarriesOnTest(HostCase):
    def carries_on(self, number, output, cfg):
        return carries_on_after_plan(self.gh, cfg, number, output)

    def test_answers_need_a_person_when_asked_again_or_when_one_only_closes(self):
        cfg = pilot(answer="recommended")
        self.issue(5)
        closing = {"questions": [{**ASKED, "recommended": 3}]}
        self.run_comment(5, "plan", status="running")
        # Each answer starts from the plan that runs. An answer that is stored changes the state,
        # so the next one starts from the running plan again.
        plan_running(self.gh, cfg, 5)
        # An answer that only closes the issue needs a person, whom `report` mentions.
        self.assertFalse(self.carries_on(5, closing, cfg))
        plan_running(self.gh, cfg, 5)
        self.assertTrue(self.carries_on(5, {"questions": [ASKED]}, cfg))
        self.plan(5, {"questions": [ASKED]})
        self.answered(5)
        self.run_comment(5, "plan", status="running")
        plan_running(self.gh, cfg, 5, asked=["answers"])
        self.assertFalse(self.carries_on(5, closing, cfg))
        plan_running(self.gh, cfg, 5, asked=["answers"])
        self.assertFalse(self.carries_on(5, {"questions": [ASKED]}, cfg))
        protected = {"protected_paths": [".github/workflows/ci.yml"]}
        self.assertFalse(self.carries_on(5, protected, cfg))

    def test_a_plan_that_finds_no_change_carries_on_before_its_size(self):
        self.issue(1)
        for child, parent in ((2, 1), (3, 2), (4, 3)):
            self.issue(child, user="nexkit-acme[bot]", body=f"<!-- nexkit:part {parent} -->\nDo.")
            self.gh.parents[child] = parent
        self.run_comment(4, "plan", status="running")
        plan_running(self.gh, self.cfg, 4)
        too_large = {"too_large": True, "split": []}
        # At the deepest level a plan that is too large waits for a person.
        self.assertFalse(self.carries_on(4, too_large, self.cfg))
        finding = {**too_large, "no_change": "Run 7 passed."}
        self.assertTrue(self.carries_on(4, finding, self.cfg))


def opened(gh, pull, head=HEAD):
    """The round that the implement run which opened the NexKit pull request `pull` posts. With
    none, the item is in its checks and the engine starts no command on it."""
    gh.round_comment(
        pull,
        1,
        head,
        "passed",
        command="go",
        trigger="implement",
        outcome="ready",
        verdict="approve",
    )


class GoPlanTest(TestCase):
    """The name that a `/nexkit go` gives the plan it approves (`host.go_plan`)."""

    DOC = {"plan": {"text": {"name": "plan", "ref": "a2.1"}}}

    def test_the_plan_the_person_saw_is_named_by_the_stored_plan(self):
        plan = {"id": 1004}
        self.assertEqual(host.go_plan(self.DOC, plan), "a2.1")
        self.assertEqual(host.go_plan(self.DOC, plan, plan), "a2.1")

    def test_an_older_plan_comment_is_named_by_the_comment_so_the_engine_refuses_it(self):
        self.assertEqual(host.go_plan(self.DOC, {"id": 1004}, {"id": 1010}), "1004")

    def test_an_item_with_no_stored_plan_names_the_comment(self):
        self.assertEqual(host.go_plan({"plan": None}, {"id": 1004}), "1004")
        self.assertEqual(host.go_plan(None, {"id": 1004}), "1004")

    def test_a_person_who_saw_no_plan_names_none(self):
        self.assertIsNone(host.go_plan(self.DOC, None))


class ClosingCommandTest(HostCase):
    def setUp(self):
        super().setUp()
        self.issue(5)
        # The plan of an issue that autopilot did not take, as the engine answers it without
        # autopilot: its plan waits for the person's answers. (An issue it takes is decided
        # with the engine's answer to the plan, which refuses a go while the plan's questions
        # are open.)
        self.plan_stored(5, {"questions": [{**ASKED, "recommended": 0}]}, cfg=make_config())
        self.asked = [c for c in self.gh.comments(5) if PLAN_MARKER in c["body"]][-1]

    def decide(self, body, comment=None, taken=None):
        event = comment_event(5, body)
        if comment:
            event["comment"]["id"] = comment["id"]
        return route(self.gh, "issue_comment", event, cfg=self.cfg, taken=taken)

    def revision(self):
        return item_state.read(self.gh, 5)[1]["revision"]

    def test_a_writer_s_closing_answer_to_the_plan_is_the_engine_s_to_close(self):
        decision = self.decide("/nexkit plan Close the issue")
        found = (decision["task"], decision["answer"])
        self.assertEqual(found, ("close_answer", "Close the issue"))
        self.assertEqual(decision["asked"], self.asked["html_url"])

    def test_a_closing_go_that_take_stored_is_carried_out_from_its_answer(self):
        said = self.gh.human_comment(5, "/nexkit go Close the issue", at=LATER)
        taken = host.take(self.gh, self.cfg, 5)
        # The engine closes only on an answer: `take` sends the command as one.
        self.assertEqual([event["kind"] for event, *_ in taken], ["answered"])
        self.assertEqual(self.revision(), 2)
        with mock.patch.object(host.program, "call", side_effect=AssertionError("asked again")):
            decision = self.decide("/nexkit go Close the issue", said, taken)
        found = (decision["task"], decision["answer"], decision["asked"])
        self.assertEqual(found, ("close_answer", "Close the issue", self.asked["html_url"]))
        self.assertEqual(decision["comment_id"], said["id"])
        self.assertEqual(self.revision(), 2)

    def test_a_closing_go_with_no_taken_event_only_previews_the_answer(self):
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            decision = self.decide("/nexkit go Close the issue")
        self.assertEqual(decision["task"], "close_answer")
        self.assertEqual([r["event"]["kind"] for r in asked_step(answer)], ["answered"])
        self.assertEqual(self.revision(), 1)

    def test_a_closing_command_whose_run_was_replaced_is_carried_out_by_the_run_that_ran(self):
        closing = self.gh.human_comment(5, "/nexkit go Close the issue", at=LATER)
        later = self.gh.human_comment(5, "Thanks.", login="bob", at=LATER)
        taken = host.take(self.gh, self.cfg, 5)
        self.assertEqual([event["kind"] for event, *_ in taken][0], "answered")
        # The run of the later comment is the one that ran: it carries out the earlier command.
        decision = self.decide("Thanks.", later, taken)
        self.assertEqual(decision["task"], "close_answer")
        self.assertEqual(decision["comment_id"], closing["id"])
        self.assertEqual(decision["actor"], "alice")

    def test_a_plan_is_decided_on_the_stored_state_not_on_one_built_from_markers(self):
        read = item_state.read(self.gh, 5)
        changed = {**read[1], "revision": 2, "title": "Stored, not built from markers"}
        self.assertTrue(item_state.write(self.gh, 5, changed, read))
        stored = item_state.read(self.gh, 5)[1]
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            self.decide("/nexkit plan Keep it")
        [request] = asked_step(answer)
        self.assertEqual(request["state"], stored)
        self.assertEqual(request["state"]["title"], "Stored, not built from markers")

    def test_an_open_pull_request_keeps_the_issue_for_a_person(self):
        gh = self.gh = FakeGitHub()
        self.issue(5)
        self.plan(5, {"questions": [{**ASKED, "recommended": 0}]})
        gh.add_pull(6, 5)
        opened(gh, 6)
        # The item's state holds pull request 6 as its change, as its merge waits for it.
        store_pending(gh, self.cfg, 5, 6, gh.pulls[6]["head"]["sha"])
        decision = self.decide("/nexkit plan Close the issue")
        self.assertEqual(decision["action"], "none")
        self.assertIn("Pull request #6 is already open for this issue", decision["reason"])

    def test_another_note_goes_to_its_round(self):
        # The plan of this class waits for answers, and the engine refuses a go while they are
        # open. A go on an item with no plan starts its implement round, so the note is decided
        # on such an item.
        self.issue(6)
        comment = self.gh.human_comment(6, "/nexkit go Keep it")
        event = comment_event(6, comment["body"])
        event["comment"]["id"] = comment["id"]
        decision = route(self.gh, "issue_comment", event, cfg=self.cfg)
        self.assertEqual(decision["action"], "implement")


class ReplacedGoTest(HostCase):
    """A person's `/nexkit go` that a writer's edit, taken after it in the same run, replaced
    with a plan starts no agent (`host.command`), and a command after another taken command that
    started a stage starts none either. Both refusals are the host's own and give `notStarted`
    with the run to wait for."""

    def go(self, taken, why=None, source_id=11):
        self.issue(5)
        return host.command(
            make_config(),
            5,
            "go",
            gh=self.gh,
            taken=taken,
            by="alice",
            source_id=source_id,
            why=why,
        )

    @staticmethod
    def request(source_id=11, what="go"):
        return host._event(
            "requested", 5, LATER, f"comment-{source_id}", what=what, by=None, note=""
        )

    @staticmethod
    def edit():
        return host._event("textChanged", 5, LATER, "edit-1767312000", by=None, text={})

    def test_a_go_that_a_later_edit_of_the_same_take_cancelled_is_refused(self):
        run = {"kind": "runAgent", "stage": "implement", "id": "a1"}
        plan = {"kind": "runAgent", "stage": "plan", "id": "a2"}
        replanned = [{"kind": "cancel", "action": "a1"}, plan]
        taken = [(self.request(), [run], None), (self.edit(), replanned, None)]
        why = []
        self.assertEqual(self.go(taken, why), "refused")
        self.assertEqual(why, [{"reason": "notStarted", "waitFor": plan}])

    def test_a_go_whose_cancelling_edit_started_no_run_is_refused_as_wrong_state(self):
        run = {"kind": "runAgent", "stage": "implement", "id": "a1"}
        taken = [
            (self.request(), [run], None),
            (self.edit(), [{"kind": "cancel", "action": "a1"}], None),
        ]
        why = []
        self.assertEqual(self.go(taken, why), "refused")
        self.assertEqual(why, [{"reason": "wrongState"}])

    def test_a_go_that_nothing_cancelled_starts_its_round(self):
        run = {"kind": "runAgent", "stage": "implement", "id": "a1"}
        elsewhere = [{"kind": "cancel", "action": "other"}]
        why = []
        self.assertEqual(self.go([(self.request(), [run], None)], why), "implement")
        self.assertEqual(
            self.go([(self.request(), [run], None), (self.edit(), elsewhere, None)], why),
            "implement",
        )
        # An edit taken before the go cannot cancel what the go started.
        self.assertEqual(
            self.go(
                [
                    (self.edit(), [{"kind": "cancel", "action": "a1"}], None),
                    (self.request(), [run], None),
                ]
            ),
            "implement",
        )
        self.assertEqual(why, [])

    def test_a_command_after_another_taken_command_that_started_a_stage_is_refused(self):
        fix = {"kind": "runAgent", "stage": "fix", "id": "a3"}
        taken = [(self.request(12, "fix"), [fix], None)]
        why = []
        self.assertEqual(self.go(taken, why), "refused")
        self.assertEqual(why, [{"reason": "notStarted", "waitFor": fix}])


class NoConfigurationTest(HostCase):
    """A command is decided with the configuration's policies: without them `command` and
    `closing_command` raise `Refused` and the engine is not asked. `route._decide` gives the
    configuration error before it comes to that."""

    def test_command_refuses_without_the_configuration(self):
        self.issue(5)
        with mock.patch.object(host.program, "call") as answer:
            with self.assertRaises(host.Refused):
                host.command(None, 5, "plan", gh=self.gh, source_id=7, by="alice")
            with self.assertRaises(host.Refused):
                host.command(make_config(), 5, "plan", source_id=7)
        answer.assert_not_called()

    def test_closing_command_refuses_without_the_configuration(self):
        self.issue(5)
        self.plan(5, {"questions": [{**ASKED, "recommended": 0}]})
        with mock.patch.object(host.program, "call") as answer:
            with self.assertRaises(host.Refused):
                host.closing_command(
                    self.gh,
                    None,
                    5,
                    "Close the issue",
                    self.gh.comments(5),
                    7,
                    branch="nexkit/issue-5",
                    by="alice",
                )
        answer.assert_not_called()


class PoliciesTest(HostCase):
    def test_an_issue_that_autopilot_does_not_take_gets_the_policies_without_autopilot(self):
        cfg = pilot(answer="recommended")
        self.assertEqual(host.policies(cfg)["planApproval"], "autoWhenClean")
        found = host.policies(cfg, taken=False)
        self.assertEqual((found["planApproval"], found["afterFailure"]), ("person", "person"))
        self.assertEqual((found["splits"], found["lostWaits"]), (False, []))
        self.gh.add_issue(5)
        self.assertFalse(host.item_taken(self.gh, cfg, 5))
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.gh.add_milestone(1)
        self.assertTrue(host.item_taken(self.gh, cfg, 5))
        self.assertFalse(host.item_taken(self.gh, make_config(), 5))

    def test_a_person_s_command_on_an_issue_that_autopilot_does_not_take_gets_those_policies(self):
        cfg = pilot(answer="recommended")
        self.gh.add_milestone(1)
        for number, milestone, approval in (
            (5, None, "person"),
            (6, {"number": 1}, "autoWhenClean"),
        ):
            with self.subTest(number=number):
                self.gh.add_issue(number)
                self.gh.issues[number]["milestone"] = milestone
                seed(self.gh, cfg, number)
                with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
                    host.command(cfg, number, "go", gh=self.gh, by="alice", source_id=7)
                [request] = asked_step(answer)
                self.assertEqual(request["policies"]["planApproval"], approval)

    def test_the_policies_follow_the_configuration(self):
        found = host.policies(pilot(answer="recommended"))
        self.assertEqual(
            found,
            {
                "planApproval": "autoWhenClean",
                "reviewAfterFailingChecks": "always",
                "accept": "person",
                "fixRounds": 2,
                "whenRoundsRunOut": "person",
                "conflicts": "person",
                "conflictRounds": 3,
                "answers": "recommended",
                "afterFailure": "replan",
                "splits": True,
                "splitParts": 10,
                "splitDepth": 3,
                "reviseSplits": True,
                "retryWaits": [15, 30, 60],
                "lostWaits": [0, 30, 60, 120],
                "budgets": {
                    "plan": {"seconds": 15 * 60},
                    "implement": {"seconds": 45 * 60},
                    "fix": {"seconds": 45 * 60},
                    "review": {"seconds": 20 * 60},
                },
                "agents": {
                    stage: {
                        key: agent.action_for(stage, pilot())[key]
                        for key in ("agent", "model", "effort")
                    }
                    for stage in ("plan", "implement", "fix", "review")
                },
            },
        )
        found = host.policies(self.cfg | {"autopilot": {**self.cfg["autopilot"], "enabled": False}})
        found = (found["planApproval"], found["answers"], found["afterFailure"], found["splits"])
        self.assertEqual(found, ("person", "never", "person", False))
        # An item that autopilot takes is revised when a writer changes it, and one that it does
        # not take never is.
        self.assertIs(host.policies(pilot())["reviseSplits"], True)
        self.assertIs(host.policies(pilot(), taken=False)["reviseSplits"], False)
        self.assertIs(host.policies(make_config())["reviseSplits"], False)
        cfg = make_config(
            merge={"auto": True},
            fix={"max_auto_rounds": 5},
            conflicts={"auto_resolve": True, "max_rounds": 4},
        )
        found = host.policies(cfg)
        found = [found[name] for name in ("accept", "fixRounds", "conflicts", "conflictRounds")]
        self.assertEqual(found, ["autoWhenPassed", 5, "resolve", 4])

    def test_each_stage_s_seconds_are_what_the_runner_gets(self):
        cfg = profile_config(stages={"implement": {"timeout_minutes": 50}})
        found = host.policies(cfg)["budgets"]
        self.assertEqual(
            set(found), {"triage", "plan", "implement", "fix", "review"}, "no `item` key"
        )
        self.assertEqual(found["implement"], {"seconds": 3000})
        self.assertEqual(found["fix"], found["implement"])
        for stage, budget in found.items():
            self.assertEqual(budget, {"seconds": agent.action_for(stage, cfg)["budget"]["seconds"]})

    def stage_runs(self, found_policies):
        """The `runAgent` that the engine answers for each stage it runs, by stage: a plan from
        a new item, an implement round from its go, a fix round from a ready change, and a
        review after the checks passed."""
        runs = {}
        passed = {"name": "test", "passed": True, "skipped": False}
        checks = {"checks": [{**passed, "signature": None, "knownBaseFailure": False}]}
        starts = (
            ("plan", "new", {"kind": "requested", "what": "plan"}),
            ("implement", "new", {"kind": "requested", "what": "go"}),
            ("fix", "ready", {"kind": "requested", "what": "fix"}),
            ("review", "checking", {"kind": "actionFinished", "action": "runChecks"}),
        )
        for stage, state, event in starts:
            example = host.protocol.ROOT / "examples" / "state" / f"{state}.json"
            doc = json.loads(example.read_text())
            event = {
                "protocol": 1,
                "id": "e1",
                "item": "42",
                "at": "2026-11-23T15:01:11Z",
                "by": {"id": "alice", "role": "writer"},
                "note": "",
                "plan": None,
                **event,
            }
            if event["kind"] == "actionFinished":
                pending = next(one for one in doc["pending"] if one["kind"] == event["action"])
                event |= {"action": pending["id"], "changeVersion": None, "result": checks}
                event["changeVersion"] = pending.get("changeVersion")
            found = host.step(doc, event, found_policies)
            [runs[stage]] = [one for one in found["actions"] if one["kind"] == "runAgent"]
            self.assertEqual(runs[stage]["stage"], stage)
        return runs

    def assertNames(self, run, expected):
        found = {key: run[key] for key in ("agent", "model", "effort")}
        self.assertEqual(found, {key: expected[key] for key in found})

    def test_each_stage_s_agent_is_what_its_runner_runs(self):
        cfg = make_config()
        found = host.policies(cfg)
        for stage, run in self.stage_runs(found).items():
            with self.subTest(stage=stage):
                self.assertNames(run, agent.action_for(stage, cfg))
                self.assertNames(run, found["agents"][stage])
        self.assertNotIn("triage", found["agents"], "no profiles, no triage stage")

    def test_with_a_profile_each_stage_names_what_the_profile_s_runner_runs(self):
        cfg = profile_config()
        triage = {key: agent.action_for("triage", cfg)[key] for key in ("agent", "model", "effort")}
        for name in cfg["profiles"]:
            with self.subTest(profile=name):
                found = host.policies(cfg, name)
                self.assertEqual(found["agents"]["triage"], triage, "no profile changes triage")
                self.assertEqual(
                    found["agents"]["plan"], {"agent": None, "model": None, "effort": None}
                )
                variant = configuration.with_profile(cfg, name)
                runs = self.stage_runs(found)
                self.assertNames(runs["plan"], {"agent": None, "model": None, "effort": None})
                for stage in ("implement", "fix", "review"):
                    self.assertNames(runs[stage], agent.action_for(stage, variant))
        # The profiles differ, so the test tells them apart.
        models = {
            host.policies(cfg, name)["agents"]["implement"]["model"] for name in cfg["profiles"]
        }
        self.assertEqual(len(models), 2)
        # A name that is no profile leaves the configuration as it is.
        self.assertEqual(host.policies(cfg, "gone")["agents"], host.policies(cfg)["agents"])

    def test_a_profile_s_time_is_the_runner_s_time(self):
        cfg = profile_config()
        found = host.policies(cfg, "hard")["budgets"]
        variant = configuration.with_profile(cfg, "hard")
        for stage in ("implement", "fix", "review"):
            expected = agent.action_for(stage, variant)["budget"]["seconds"]
            self.assertEqual(found[stage], {"seconds": expected})

    def test_the_item_s_profile_is_its_latest_plan_s_or_the_default(self):
        cfg = profile_config()
        self.assertIsNone(host.item_profile(make_config(), []))
        self.assertEqual(host.item_profile(cfg, []), "standard")

        def plan(name):
            record = profile_record({"profile": name, "chosen_by": "triage"})
            return {
                "id": 1,
                "user": {"login": BOT_LOGIN, "type": "Bot"},
                "body": f"{PLAN_MARKER}\n{record}\n## Plan\n\nAdd it.",
            }

        self.assertEqual(host.item_profile(cfg, [plan("hard")]), "hard")
        self.assertIsNone(host.item_profile(cfg, [plan("gone")]))

    def test_lost_work_starts_again_only_with_autopilot(self):
        off = self.cfg | {"autopilot": {**self.cfg["autopilot"], "enabled": False}}
        self.assertEqual(host.policies(off)["lostWaits"], [])
        self.assertEqual(host.policies(self.cfg)["lostWaits"], [0, 30, 60, 120])


class AfterGoTest(HostCase):
    """What follows a `/nexkit go` that stopped as blocked, with questions, protected paths or
    nothing to answer, is the engine's answer, in the GitHub host's words."""

    def stored(self, number, **run):
        """A `/nexkit go` that was running while the implement run of its item's stored state
        was pending, and then stopped with the marker `run`. The sweep stores the round's result
        when it reads the stop, as `settled` shows. Its run comment, which is the same comment,
        is returned. The round keeps the policies of the plan's stored state (`plan_stored`)."""
        self.runs += 1
        url = f"https://github.com/acme/app/actions/runs/{self.runs}"
        started = {"url": url, "command": "go", "status": "running"}
        comment = self.gh.comment(number, render_run(started, "Running."))
        self.assertEqual(runs_of(item_state.read(self.gh, number)[1]), ["implement"])
        ended = {"url": url, "command": "go", "status": "failure", **run}
        return self.gh.update_comment(comment["id"], render_run(ended, "Done."))

    def settled(self, number, cfg=None):
        """The state after the sweep's answer to the stopped `/nexkit go` of `number`, which
        `after_go` stores as the sweep does: the round's result, or what the engine answers to
        it. Gives the stored state."""
        self.after_go(number, cfg or self.cfg, write=True)
        return item_state.read(self.gh, number)[1]

    def blocked(self, number, cfg=None, **fields):
        """A plan, then a `/nexkit go` that stopped as blocked with nothing to answer."""
        self.issue(number)
        self.plan_stored(number, cfg=cfg)
        run = {"outcome": "agent_blocked", "attention": "It needs a secret.", **fields}
        return self.stored(number, **run)

    def failed(self, number, cfg=None, **fields):
        """A plan, then a `/nexkit go` that failed on an agent error with no pull request."""
        self.issue(number)
        self.plan_stored(number, cfg=cfg)
        run = {"outcome": "agent_error", "attention": "The agent crashed.", **fields}
        return self.stored(number, **run)

    def stopped(self, number, asked=(), cfg=None, **fields):
        """A plan, then a `/nexkit go` that stopped as blocked with the questions `asked`, as
        the round's marker keeps them."""
        self.issue(number)
        self.plan_stored(number, cfg=cfg)
        found = questions([dict(item) for item in asked])
        run = {"outcome": "agent_blocked", "questions": found, "attention": "Answer them."}
        return self.stored(number, **{**run, **fields})

    def after_go(self, number, cfg=..., write=False):
        """`host.after_go` for the item's latest `/nexkit go`, as the sweep reads it, with the
        configuration `cfg`, which is the test's own by default."""
        cfg = self.cfg if cfg is ... else cfg
        comments = self.gh.comments(number)
        comment, run = [(c, r) for c, r in run_comments(comments) if "command" in r][-1]
        issue = self.gh.issues[number]
        found = autopilot.find_record(comments)[1]
        start = {"basis": "b", "target": number, "note": "", "remember": {}}
        return host.after_go(self.gh, cfg, issue, comment, run, found, start, comments, write=write)

    def answering(self, number, asked=(), cfg=None, **fields):
        """A plan, a `/nexkit go` that was blocked with the questions `asked`, which the sweep
        answers under `cfg`, autopilot's answers to it, and the `/nexkit go` they started. That
        go stored its state while it ran: the state asks for `answers`. That round then stopped
        as blocked with the same questions."""
        self.issue(number)
        self.plan_stored(number, cfg=cfg)
        first = questions([dict(item) for item in asked])
        self.run_comment(number, "go", status="failure", outcome="agent_blocked", questions=first)
        self.after_go(number, cfg or self.cfg, write=True)
        self.answered(number)
        run = {"outcome": "agent_blocked", "questions": first, "attention": "Answer them."}
        return self.stored(number, **{**run, **fields})

    def test_the_engine_hears_the_round_s_result_then_a_comment_after_it(self):
        self.stopped(5, [{**ASKED, "recommended": 0}])
        [request] = self.requests(5)
        self.assertEqual(request["event"]["kind"], "actionFinished")
        self.assertEqual(request["state"]["state"], "working")
        self.assertEqual(request["event"]["result"]["output"]["questions"][0]["closes"], 3)
        self.assertEqual(self.step(5)["reason"], "Answer them.")
        self.gh.human_comment(5, "Keep it, but only for a day.")
        kinds = [request["event"]["kind"] for request in self.requests(5)]
        self.assertEqual(kinds, ["actionFinished", "commented"])
        step = self.step(5)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertIn("collaborators commented after the stopped", step["reason"])

    def go_stopped(self, number, agent, ran=None, stage="implement"):
        """`host.stage_stopped` for the `stage` run of run `self.runs` that stopped with `agent`,
        storing its answer, as `report` does. Gives what the engine sent and the actions it
        answered."""
        sent, spy = self.spy()
        with (
            mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(self.runs)}),
            mock.patch.object(host, "step", spy),
        ):
            decision = {"action": stage, "issue": number}
            actions = host.stage_stopped(self.gh, self.cfg, decision, agent, ran, write=True)
        return sent, actions

    def test_a_blocked_round_s_result_is_stored_once_for_an_issue_with_no_plan(self):
        self.issue(5)
        seed(self.gh, self.cfg, 5)
        restate(self.gh, 5, state="working", pending=[engine_run("implement", None)])
        self.stored(5, outcome="agent_blocked")
        agent = {"status": "blocked", "stage": "implement", "output": {"questions": [ASKED]}}
        sent, actions = self.go_stopped(5, agent)
        self.assertEqual(sent, ["actionFinished"])
        stored = item_state.read(self.gh, 5)[1]
        found = (stored["state"], stored["attention"]["reason"])
        self.assertEqual(found, ("awaitingApproval", "question"))
        self.assertEqual(
            [item["question"] for item in stored["questions"]["items"]], [ASKED["question"]]
        )
        self.assertEqual([action["kind"] for action in actions], ["needPerson"])
        # The sweep and a second store find the result in the state and send nothing.
        sent, again = self.go_stopped(5, agent)
        waits = [(a["kind"], a["reason"]) for a in again]
        self.assertEqual((sent, waits), ([], [("needPerson", "question")]))
        self.assertEqual(item_state.read(self.gh, 5)[1], stored)
        self.assertEqual(self.after_go(5)["state"], "waits")

    def test_a_failed_round_s_error_is_stored_as_a_failed_round_once(self):
        self.failed(5)
        # Autopilot does not take the issue: it is in no milestone.
        self.gh.issues[5]["milestone"] = None
        self.assertFalse(autopilot.taken(self.gh, self.cfg, self.gh.issues[5]))
        agent = {"status": "error", "stage": "implement", "error": "Claude stopped."}
        sent, actions = self.go_stopped(5, agent)
        self.assertEqual(sent, ["actionFinished"])
        stored = item_state.read(self.gh, 5)[1]
        found = (stored["state"], stored["attention"]["reason"])
        self.assertEqual(found, ("failed", "roundFailed"))
        self.assertEqual([action["kind"] for action in actions], ["needPerson"])
        sent, again = self.go_stopped(5, agent)
        reason = [("needPerson", "roundFailed")]
        self.assertEqual((sent, [(a["kind"], a["reason"]) for a in again]), ([], reason))
        self.assertEqual(item_state.read(self.gh, 5)[1], stored)

    def test_a_blocked_plan_goes_to_the_engine_as_a_failure_with_its_blocker(self):
        self.issue(5)
        seed(self.gh, self.cfg, 5)
        restate(self.gh, 5, state="planning", pending=[engine_run("plan", None)])
        self.runs += 1
        agent = {"status": "blocked", "stage": "plan", "output": {"blocker": "Which port?"}}
        sent, actions = self.go_stopped(5, agent, stage="plan")
        self.assertEqual(sent, ["actionFinished"])
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual(stored["state"], "failed")
        self.assertEqual(stored["attention"]["reason"], "failed")
        self.assertEqual([action["kind"] for action in actions], ["needPerson"])
        # The text is the blocker's, and a second store sends nothing.
        self.assertEqual(self.events[-1]["result"]["error"], "Which port?")
        sent, _ = self.go_stopped(5, agent, stage="plan")
        self.assertEqual(sent, [])

    def test_a_plan_that_stopped_with_no_text_says_so_and_the_text_is_clipped(self):
        cases = ((5, "", "The plan stopped."), (6, "x" * 5000, "x" * LONGEST["reason"]))
        for number, text, wanted in cases:
            self.issue(number)
            seed(self.gh, self.cfg, number)
            restate(self.gh, number, state="planning", pending=[engine_run("plan", None)])
            self.runs += 1
            self.go_stopped(number, {"status": "error", "error": text}, stage="plan")
            self.assertEqual(self.events[-1]["result"]["error"], wanted)

    def test_a_stopped_round_with_no_state_or_configuration_is_refused(self):
        self.failed(5)
        with self.assertRaises(host.Refused):
            host.stage_stopped(self.gh, None, STOP, {"status": "error"}, write=True)
        with mock.patch.object(host, "stored", return_value=(None, None)):
            with self.assertRaises(host.Refused):
                host.stage_stopped(self.gh, self.cfg, STOP, {"status": "error"}, write=True)

    def test_a_writer_s_closing_comment_is_an_answer_and_a_reader_s_a_comment(self):
        cfg = pilot(answer="recommended")
        self.stopped(5, [ASKED], cfg)
        self.gh.human_comment(5, "close the issue.", login="bob")
        self.assertEqual(self.requests(5, cfg)[-1]["event"]["kind"], "actionFinished")
        step = self.step(5, cfg)
        self.assertEqual((step["state"], step["command"]), ("start", "go"))
        # A writer's closing answer to the questions of a round that waits for a person. Item 5
        # is closed first, since the sweep's requests cover every open item.
        self.gh.close_issue(5, "completed")
        self.stopped(6, [ASKED])
        self.gh.human_comment(6, "close the issue.", login="bob")
        self.gh.human_comment(6, "Close the issue")
        requests = self.requests(6)
        self.assertEqual([r["event"]["kind"] for r in requests], ["actionFinished", "answered"])
        # The answer names the questions that the engine gave the round's result: the round's run.
        [run] = [a for a in requests[0]["state"]["pending"] if a["kind"] == "runAgent"]
        self.assertEqual(requests[1]["event"]["asked"], run["id"])
        self.assertEqual(requests[1]["event"]["answers"], [{"question": 1, "option": 3}])
        step = self.step(6)
        self.assertEqual(
            (step["state"], step["answer"], step["by"]), ("close", "Close the issue", "alice")
        )

    def test_answers_follow_the_answers_policy_once_in_a_row(self):
        cfg = pilot(answer="recommended")
        self.stopped(5, [ASKED], cfg)
        step = self.step(5, cfg)
        self.assertEqual((step["command"], step["target"]), ("go", 5))
        self.assertEqual(step["answers"], [{"question": ASKED["question"], "answer": "Keep it"}])
        self.answering(6, [ASKED], cfg)
        self.assertEqual(self.step(6, cfg)["reason"], autopilot.REPEATED)

    def test_a_comment_on_questions_asked_again_lets_the_engine_answer_them_again(self):
        cfg = pilot(answer="recommended")
        self.answering(5, [ASKED], cfg)
        self.assertEqual(self.step(5, cfg)["reason"], autopilot.REPEATED)
        self.gh.human_comment(5, "Keep it, the other one changed.")
        # A person commented since the answers: the engine answers the questions again.
        first, second = self.requests(5, cfg)
        self.assertIn("answers", first["state"]["asked"])
        self.assertEqual(second["event"]["kind"], "commented")
        self.assertNotIn("answers", second["state"]["asked"])
        step = self.step(5, cfg)
        self.assertEqual((step["state"], step["command"]), ("start", "go"))

    def test_each_answer_the_engine_gives_is_carried_out_in_the_github_host_s_words(self):
        cfg = pilot(answer="recommended")
        replans = {**ASKED, "question": "Split it?", "recommended": 2, "replans": [2]}
        self.stopped(5, [replans], cfg)
        step = self.step(5, cfg)
        self.assertEqual((step["command"], step["replan"]), ("plan", True))
        self.assertTrue(step["note"].startswith(autopilot.REPLAN_NOTE))
        closing = {**ASKED, "recommended": 3}
        self.stopped(6, [closing], cfg, no_change="Run 7 passed.")
        step = self.step(6, cfg)
        self.assertEqual((step["state"], step["finding"]), ("close", "Run 7 passed."))
        self.stopped(7, [closing], cfg)
        self.assertEqual(self.step(7, cfg)["reason"], autopilot.CLOSE_UNFOUNDED)
        self.stopped(8, [ASKED], cfg, protected_paths=["a.yml"])
        self.assertEqual(self.step(8, cfg)["reason"], autopilot.protected_reason(["a.yml"]))

    def test_a_blocker_that_closed_after_the_round_plans_again(self):
        comment = self.stopped(5, [{**ASKED, "recommended": 0}])
        comment["created_at"] = "2026-01-02T00:00:00Z"
        self.issue(7, state="closed", reason="not_planned")
        self.gh.issues[7]["closed_at"] = "2026-01-03T00:00:00Z"
        self.gh.blockers[5] = [7]
        [_, request] = self.requests(5)
        self.assertEqual((request["event"]["blocker"], request["event"]["completed"]), ("7", False))
        step = self.step(5)
        self.assertEqual(step["command"], "plan")
        self.assertIn("#7, which blocked it, closed after the stopped", step["reason"])

    def test_a_go_blocked_with_nothing_to_answer_waits_with_the_run_s_attention(self):
        self.blocked(5)
        [request] = self.requests(5)
        self.assertEqual(request["event"]["kind"], "actionFinished")
        self.assertEqual(request["policies"]["afterFailure"], "replan")
        step = self.step(5)
        self.assertEqual((step["state"], step["reason"]), ("waits", "It needs a secret."))
        self.blocked(6, attention=None)
        self.assertEqual(self.step(6)["reason"], autopilot.failed_reason("go"))

    def test_a_go_blocked_with_nothing_to_answer_plans_again_after_a_comment(self):
        self.blocked(5)
        self.gh.human_comment(5, "The secret is set now.")
        kinds = [request["event"]["kind"] for request in self.requests(5)]
        self.assertEqual(kinds, ["actionFinished", "commented"])
        step = self.step(5)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertIn(
            "collaborators commented after the stopped `/nexkit go`, so autopilot plans again",
            step["reason"],
        )

    def test_a_go_stopped_plans_again_after_an_author_s_edit_of_their_own_comment(self):
        self.issue(5)
        remark = self.gh.human_comment(5, "Names have at most 200 characters.")
        self.plan_stored(5)
        run = {"outcome": "agent_error", "attention": "The agent crashed."}
        self.stored(5, **run)
        edited_at = "2026-01-02T00:00:00Z"
        self.gh.edit_comment(remark, "Names have at most 300 characters.", at=edited_at)
        seconds = int(datetime.fromisoformat("2026-01-02T00:00:00+00:00").timestamp())
        kinds = [(r["event"]["kind"], r["event"]["id"]) for r in self.requests(5)]
        self.assertEqual(kinds[-1], ("commented", f"comment-edit-{seconds}"))
        self.assertEqual(self.gh.reactions, [])
        step = self.after_go(5, write=True)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        who = "`@alice` edited their comment after the stopped `/nexkit go`"
        self.assertEqual(step["reason"], f"{who}, so autopilot plans again")
        self.assertEqual(step["cause"], remark["html_url"])
        # The sweep took the edit, so its comment gets 👀, and the engine hears it once.
        self.assertEqual(self.gh.reactions, [(remark["id"], "eyes")])
        self.assertIn(f"comment-edit-{seconds}", item_state.read(self.gh, 5)[1]["recentEvents"])

    def test_a_go_blocked_with_nothing_to_answer_plans_again_after_a_blocker_closes(self):
        comment = self.blocked(5)
        comment["created_at"] = "2026-01-02T00:00:00Z"
        self.issue(7, state="closed", reason="completed")
        self.gh.issues[7]["closed_at"] = "2026-01-03T00:00:00Z"
        self.gh.blockers[5] = [7]
        step = self.step(5)
        self.assertEqual(step["command"], "plan")
        self.assertIn("#7, which blocked it, closed after the stopped", step["reason"])

    def test_a_blocker_that_closed_before_the_round_leaves_it_waiting(self):
        comment = self.blocked(5)
        comment["created_at"] = "2026-01-04T00:00:00Z"
        self.issue(7, state="closed", reason="completed")
        self.gh.issues[7]["closed_at"] = "2026-01-03T00:00:00Z"
        self.gh.blockers[5] = [7]
        step = self.step(5)
        self.assertEqual((step["state"], step["reason"]), ("waits", "It needs a secret."))

    def test_a_go_that_failed_on_an_error_is_sent_as_an_agent_error(self):
        self.failed(5)
        [request] = self.requests(5)
        event = request["event"]
        self.assertEqual(event["kind"], "actionFinished")
        self.assertEqual(request["state"]["state"], "working")
        self.assertEqual(event["result"]["error"], "The agent crashed.")
        self.assertIsNone(event["result"]["output"])
        step = self.step(5)
        self.assertEqual((step["state"], step["reason"]), ("waits", "The agent crashed."))
        self.failed(6, attention=None)
        self.assertEqual(self.step(6)["reason"], autopilot.failed_reason("go"))

    def test_a_go_that_failed_on_an_error_plans_again_after_a_comment_or_a_blocker_closes(self):
        self.failed(5)
        self.gh.human_comment(5, "The secret is set now.")
        kinds = [request["event"]["kind"] for request in self.requests(5)]
        self.assertEqual(kinds, ["actionFinished", "commented"])
        step = self.step(5)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertIn(
            "collaborators commented after the stopped `/nexkit go`, so autopilot plans again",
            step["reason"],
        )
        comment = self.failed(6)
        comment["created_at"] = "2026-01-02T00:00:00Z"
        self.issue(7, state="closed", reason="completed")
        self.gh.issues[7]["closed_at"] = "2026-01-03T00:00:00Z"
        self.gh.blockers[6] = [7]
        step = self.step(6)
        self.assertEqual(step["command"], "plan")
        self.assertIn("#7, which blocked it, closed after the stopped", step["reason"])

    def imported(self, number, ends, cfg=None, **run):
        """A plan, a `/nexkit go` that stopped with the marker `run`, and the state stored
        for it, which `ends` adds to before the item's first event: a run that
        started before the upgrade, or an issue that no run of the group has seen."""
        self.issue(number)
        self.plan(number)
        ends()
        self.runs += 1
        url = f"https://github.com/acme/app/actions/runs/{self.runs}"
        self.gh.comment(
            number, render_run({"url": url, "command": "go", "status": "failure", **run})
        )
        host.store_created(self.gh, cfg or self.cfg, number)
        return item_state.read(self.gh, number)[1]

    def spy(self):
        """The kinds of event that `step` gets, in a list, and the spy that fills it."""
        sent, real = [], host.step

        def spy(state, event, found_policies):
            sent.append(event["kind"])
            self.events.append(event)
            return real(state, event, found_policies)

        self.events = []
        return sent, spy

    def test_a_collaborator_s_comment_that_take_stored_after_a_failed_round_starts_the_plan(self):
        self.failed(5, attention="Crashed.")
        stored = self.settled(5)
        self.assertEqual(
            (stored["state"], stored["attention"]["reason"]), ("failed", "roundFailed")
        )
        comment = self.gh.human_comment(5, "The secret is set now.")
        self.assertEqual([e["kind"] for e, *_ in host.take(self.gh, self.cfg, 5)], ["commented"])
        taken = item_state.read(self.gh, 5)[1]
        self.assertEqual(runs_of(taken), ["plan"])
        self.assertIn(f"comment-{comment['id']}", taken["recentEvents"])
        sent, spy = self.spy()
        with mock.patch.object(host, "step", spy):
            step = self.after_go(5, write=True)
        # The comment is stored: the engine hears nothing, and the step is the plan it holds.
        self.assertEqual(sent, [])
        self.assertEqual(item_state.read(self.gh, 5)[1], taken)
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertIn("collaborators commented after the stopped `/nexkit go`", step["reason"])

    def test_an_outsider_s_comment_after_a_failed_round_leaves_it_failed(self):
        self.failed(5, attention="Crashed.")
        self.settled(5)
        self.gh.human_comment(5, "Plan it again.", login="eve", association="NONE")
        self.gh.human_comment(5, "/nexkit plan", login="bob")
        sent, spy = self.spy()
        with mock.patch.object(host, "step", spy):
            self.assertEqual(host.take(self.gh, self.cfg, 5), [])
        # Each is the engine's to ignore, since neither is a collaborator's remark.
        self.assertEqual([e["by"]["role"] for e in self.events], ["outside", "outside"])
        taken = item_state.read(self.gh, 5)[1]
        self.assertEqual((taken["state"], runs_of(taken)), ("failed", []))
        sent, spy = self.spy()
        with mock.patch.object(host, "step", spy):
            step = self.after_go(5, write=True)
        self.assertEqual(sent, [])
        self.assertEqual((step["state"], step["reason"]), ("waits", "Crashed."))

    def test_a_blocked_round_asked_again_is_answered_again_after_a_comment_that_take_stored(self):
        cfg = pilot(answer="recommended")
        self.answering(5, [ASKED], cfg)
        stored = self.settled(5, cfg)
        self.assertEqual(stored["attention"]["reason"], "askedAgain")
        self.gh.human_comment(5, "Keep it, the other one changed.")
        host.take(self.gh, cfg, 5)
        taken = item_state.read(self.gh, 5)[1]
        self.assertEqual(runs_of(taken), ["implement"])
        sent, spy = self.spy()
        with mock.patch.object(host, "step", spy):
            step = self.after_go(5, cfg, write=True)
        self.assertEqual(sent, [])
        self.assertEqual((step["state"], step["command"], step["target"]), ("start", "go", 5))
        self.assertEqual(step["answers"], [{"question": ASKED["question"], "answer": "Keep it"}])

    def test_a_writer_s_closing_answer_names_the_questions_that_the_stored_state_holds(self):
        self.stopped(5, [ASKED])
        stored = self.settled(5)
        self.gh.human_comment(5, "Close the issue")
        sent, spy = self.spy()
        with mock.patch.object(host, "step", spy):
            step = self.after_go(5)
        self.assertEqual(sent, ["answered"])
        self.assertEqual((step["state"], step["by"]), ("close", "alice"))
        # The answer names the questions that the stored state holds, the ones the round asked.
        self.assertEqual(self.events[0]["asked"], stored["questions"]["ref"])

    def test_a_writer_s_closing_answer_taken_as_a_comment_during_the_round_plans_again(self):
        self.stopped(5, [ASKED])
        # The go's run began before the comment came: the comment is a change that waits for the
        # round's end, and the round's end plans the item again instead of asking its questions.
        began = host._event("actionStarted", 5, None, "started-5", action=("runAgent", "implement"))
        support.store_steps(self.gh, self.cfg, 5, [began])
        self.gh.human_comment(5, "Close the issue", at=LATER)
        # The run of the item's group takes the comment first, as a plain comment of the state.
        host.take(self.gh, self.cfg, 5)
        sent, spy = self.spy()
        with mock.patch.object(host, "step", spy):
            step = self.after_go(5, write=True)
        self.assertEqual(sent, ["actionFinished"])
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        # What the state holds is carried out again and sends nothing.
        sent.clear()
        with mock.patch.object(host, "step", spy):
            step = self.after_go(5, write=True)
        self.assertEqual((sent, step["state"], step["command"]), ([], "start", "plan"))

    def test_a_writer_s_closing_answer_that_take_stored_on_stored_questions_is_still_an_answer(
        self,
    ):
        comment = self.stopped(5, [ASKED])
        agent = {"status": "blocked", "output": {"questions": [{**ASKED, "closes": 3}]}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(self.runs)}):
            host.round_carried_on(self.gh, self.cfg, self.gh.issues[5], comment, agent, write=True)
        self.gh.human_comment(5, "Close the issue", at=LATER)
        ref = item_state.read(self.gh, 5)[1]["questions"]["ref"]
        [(taken, *_)] = host.take(self.gh, self.cfg, 5)
        # The writer's pick on the questions that the state holds is stored as an answer.
        self.assertEqual((taken["kind"], taken["asked"]), ("answered", ref))
        sent, spy = self.spy()
        with mock.patch.object(host, "step", spy):
            step = self.after_go(5, write=True)
        self.assertEqual(sent, [])
        self.assertEqual((step["state"], step["by"]), ("close", "alice"))

    def test_a_reader_s_comment_that_take_stores_on_stored_questions_stays_a_comment(self):
        comment = self.stopped(5, [ASKED])
        agent = {"status": "blocked", "output": {"questions": [{**ASKED, "closes": 3}]}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(self.runs)}):
            host.round_carried_on(self.gh, self.cfg, self.gh.issues[5], comment, agent, write=True)
        self.gh.human_comment(5, "Close the issue", login="bob", at=LATER)
        [(taken, *_)] = host.take(self.gh, self.cfg, 5)
        self.assertEqual((taken["kind"], taken["by"]["role"]), ("commented", "reader"))

    WAITS = {
        "question": "Who downloads them?",
        "options": ["Wait for the download", "Skip it"],
        "recommended": 0,
        "waits_for": [{"option": 1, "issue": 4}],
    }

    def waiting_pick(self, body, login="alice", cfg=None, answered=True, issue=4):
        """Issue 5's blocked go asks `WAITS`, issue `issue` is open, and `login` comments `body`
        on 5. Gives what `take` stored for the comment and the blockers that 5 has after it."""
        self.issue(issue)
        self.stopped(5, [self.WAITS])
        if answered:
            self.settled(5, cfg)
        self.gh.human_comment(5, body, login=login, at=LATER)
        taken = host.take(self.gh, cfg or self.cfg, 5)
        return taken, self.gh.blockers[5]

    def test_a_writer_s_comment_of_an_option_that_waits_for_an_open_issue_marks_the_issue(self):
        taken, blockers = self.waiting_pick("Wait for the download")
        self.assertEqual([e["kind"] for e, *_ in taken], ["commented"])
        self.assertEqual(blockers, [4])
        # The same pick again adds no second mark.
        self.assertEqual(autopilot.mark_prerequisites(self.gh, self.gh.issues[5], [4]), [4])
        self.assertEqual(self.gh.blockers[5], [4])

    def test_a_comment_that_is_more_than_the_waiting_option_or_not_a_writer_s_adds_no_mark(self):
        for body, login in (
            ("Wait for the download, please", "alice"),
            ("Skip it", "alice"),
            ("Wait for the download", "bob"),
        ):
            with self.subTest(body=body, login=login):
                self.setUp()
                _, blockers = self.waiting_pick(body, login=login)
                self.assertEqual(blockers, [])

    def test_a_pick_of_a_waiting_option_adds_no_mark_for_an_issue_autopilot_does_not_take(self):
        cfg = make_config(autopilot={"enabled": False})
        _, blockers = self.waiting_pick("Wait for the download", cfg=cfg)
        self.assertEqual(blockers, [])

    def test_a_pick_of_a_waiting_option_adds_no_mark_for_an_issue_that_is_closed(self):
        self.issue(4)
        self.gh.issues[4]["state"] = "closed"
        self.stopped(5, [self.WAITS])
        self.settled(5)
        self.gh.human_comment(5, "Wait for the download", at=LATER)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            host.take(self.gh, self.cfg, 5)
        self.assertEqual(self.gh.blockers[5], [])
        self.assertIn("Left out #4 as a prerequisite of #5: it is closed.", out.getvalue())

    def test_a_github_error_while_marking_a_waiting_pick_only_warns(self):
        self.issue(4)
        self.stopped(5, [self.WAITS])
        self.settled(5)
        self.gh.human_comment(5, "Wait for the download", at=LATER)
        out = io.StringIO()
        error = GitHubError(502, "Bad gateway")
        with (
            mock.patch.object(self.gh, "add_blocked_by", side_effect=error),
            contextlib.redirect_stdout(out),
        ):
            taken = host.take(self.gh, self.cfg, 5)
        self.assertEqual([e["kind"] for e, *_ in taken], ["commented"])
        self.assertIn("::warning::Could not mark #5 blocked by the issue", out.getvalue())

    def test_a_blocker_s_close_that_the_stored_state_holds_is_not_sent_again(self):
        comment = self.failed(5, attention="Crashed.")
        comment["created_at"] = "2026-01-02T00:00:00Z"
        self.settled(5)
        self.issue(7, state="closed", reason="completed")
        self.gh.issues[7]["closed_at"] = "2026-01-03T00:00:00Z"
        self.gh.blockers[5] = [7]
        sent, spy = self.spy()
        with mock.patch.object(host, "step", spy):
            step = self.after_go(5, write=True)
        self.assertEqual((sent, step["command"]), (["blockerClosed"], "plan"))
        self.assertIn("#7, which blocked it, closed after the stopped", step["reason"])
        stored = item_state.read(self.gh, 5)[1]
        self.assertIn("blocker-7", stored["recentEvents"])
        sent.clear()
        with mock.patch.object(host, "step", spy):
            step = self.after_go(5, write=True)
        self.assertEqual((sent, step["command"]), ([], "plan"))
        self.assertIn("#7, which blocked it, closed after the stopped", step["reason"])
        self.assertEqual(item_state.read(self.gh, 5)[1], stored)

    def test_a_decision_with_no_configuration_or_no_state_is_refused(self):
        self.failed(5, attention="Crashed.")
        self.settled(5)
        with self.assertRaises(host.Refused):
            self.after_go(5, None)
        with mock.patch.object(host, "stored", return_value=(None, None)):
            with self.assertRaises(host.Refused):
                self.after_go(5)

    def test_a_reason_the_host_has_no_words_for_is_refused_for_that_issue_alone(self):
        self.stopped(5, [ASKED])
        answer = {"actions": [{"kind": "needPerson", "reason": "accept"}], "state": {}}
        with mock.patch.object(host, "step", return_value=answer):
            self.assertIn("refused to decide", self.step(5)["reason"])

    def test_the_round_carries_on_as_the_engine_answers_it(self):
        cfg = pilot(answer="recommended")
        numbers = iter(range(10, 20))

        def carries_on(*asked, on=None, **output):
            # Each round is one run's result on an issue of its own: the engine takes a run's
            # result once, and a second call for the same run finds it stored.
            number = on
            if number is None:
                number = next(numbers)
                self.issue(number)
                self.plan_stored(number, cfg=cfg)
                self.stored(number, outcome="agent_blocked")
            decision = {"issue": number, "pr": None, "action": "implement"}
            agent = {"status": "blocked", "stage": "implement"}
            agent["output"] = {"questions": list(asked), **output}
            # The round's result comes from the run that stopped, not from the plan's.
            with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(self.runs)}):
                return autopilot.carries_on(self.gh, cfg, decision, "agent_blocked", agent)

        self.assertTrue(carries_on(ASKED))
        # A wait for a person, the closing answer included, is mentioned by `report`.
        self.assertFalse(carries_on({**ASKED, "recommended": 3}))
        replan = {**ASKED, "recommended": 2, "closes": 0, "replans": [2]}
        self.assertFalse(carries_on({**ASKED, "recommended": 3}, replan))
        self.assertFalse(carries_on({**ASKED, "recommended": 0}))
        self.assertFalse(carries_on(ASKED, protected_paths=["a.yml"]))
        # The round that autopilot's answers started asks again: only a person's comment helps.
        self.answering(6, [ASKED], cfg)
        decision = {"issue": 6, "pr": None, "action": "implement"}
        self.assertFalse(carries_on(ASKED, on=6))
        self.assertFalse(carries_on({**ASKED, "recommended": 3}, on=6))
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            self.assertFalse(
                autopilot.carries_on(self.gh, cfg, decision, "agent_blocked", {"output": {}})
            )


class RoundClosingCommandTest(HostCase):
    def setUp(self):
        super().setUp()
        self.issue(5)
        self.plan_stored(5)
        run = {"outcome": "agent_blocked", "questions": questions([{**ASKED, "recommended": 0}])}
        self.asked = self.run_comment(5, "go", status="failure", **run)

    def decide(self, body):
        return route(self.gh, "issue_comment", comment_event(5, body), cfg=self.cfg)

    def test_a_writer_s_closing_answer_to_a_round_is_the_engine_s_to_close(self):
        # The blocked go round, as the engine stores it: awaiting a person's answer.
        blocked = {"status": "blocked", "output": {"questions": [{**ASKED, "recommended": 0}]}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77"}):
            host.round_carried_on(
                self.gh, self.cfg, self.gh.issues[5], self.asked, blocked, write=True
            )
        before = item_state.read(self.gh, 5)[1]
        self.assertEqual(before["state"], "awaitingApproval")
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            decision = self.decide("/nexkit go 3")
        self.assertEqual(
            (decision["task"], decision["answer"]), ("close_answer", "Close the issue")
        )
        # The engine is asked only the answer that only closes the issue, and nothing is stored:
        # no `take` stored the command in this run.
        kinds = [call.args[1]["event"]["kind"] for call in answer.call_args_list]
        self.assertEqual(kinds, ["answered"])
        call = answer.call_args_list[-1]
        self.assertEqual(call.args[1]["state"]["questions"]["ref"], before["questions"]["ref"])
        self.assertEqual(item_state.read(self.gh, 5)[1]["revision"], before["revision"])

    def test_an_open_pull_request_keeps_the_issue_for_a_person(self):
        self.gh.add_pull(6, 5)
        opened(self.gh, 6)
        decision = self.decide("/nexkit plan Close the issue")
        self.assertEqual(decision["action"], "none")
        # The item still holds the implement run that no job started, which the engine names
        # before the open change: the reply names that run, and the pull request's own step.
        self.assertNotIn("already open", decision["reason"])
        self.assertIn("the implement run `a3.2`", decision["reason"])
        self.assertIn("push a commit to pull request #6's branch", decision["reason"])


class PlanMentionTest(HostCase):
    """The mention after a plan's report words the reason of the `needPerson` that the engine
    answers with when `report` sends the plan's result once, for an item that autopilot does not
    take."""

    def setUp(self):
        super().setUp()
        self.cfg = make_config(autopilot={"enabled": False}, notify=["olivia"])
        self.issue(5)

    def reported(self, plan, cfg=None):
        """`report` after a plan run with `plan` on the item's plan run that is pending, with the
        engine's step requests, and the revision of the state before and after."""
        cfg = cfg or self.cfg
        plan_running(self.gh, cfg, 5)
        before = self.read()[1]["revision"]
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            result = self.report_plan(cfg, plan)
        return result, asked_step(answer), (before, self.read()[1]["revision"])

    def read(self):
        return item_state.read(self.gh, 5)

    def mentions(self):
        return self.gh.comments_matching(5, "@olivia a person is needed")

    def test_a_plan_s_result_is_sent_once_and_its_answer_stored_before_any_mention(self):
        result, requests, (before, after) = self.reported({"questions": [ASKED], "too_large": True})
        [request] = requests
        self.assertEqual(request["event"]["kind"], "actionFinished")
        self.assertEqual(request["policies"], host.policies(self.cfg, taken=False))
        self.assertTrue(request["policies"])
        self.assertEqual(after, before + 1)
        self.assertEqual(result["attention"], TOO_LARGE)
        self.assertEqual(self.read()[1]["attention"]["reason"], "approval")
        self.assertEqual(len(self.mentions()), 1)

    def test_the_mention_words_what_the_engine_waits_for(self):
        cases = [
            ({"questions": [], "too_large": True, "split": []}, TOO_LARGE),
            ({"questions": [], "no_change": "The base branch has it."}, NO_CHANGE_PLAN),
            (
                {"questions": [ASKED], "protected_paths": ["a.yml"]},
                autopilot.protected_reason(["a.yml"]),
            ),
        ]
        for plan, expected in cases:
            with self.subTest(plan=plan):
                result, requests, (before, after) = self.reported(plan)
                self.assertEqual(len(requests), 1)
                self.assertEqual(after, before + 1)
                self.assertEqual(result["attention"], expected)
        result, requests, _ = self.reported({"questions": [ASKED]})
        self.assertEqual(len(requests), 1)
        self.assertTrue(result["attention"].startswith("answer the plan's questions with "))
        self.assertIn("1. `Keep the cache?`", result["attention"])
        self.assertEqual(self.read()[1]["attention"]["reason"], "question")

    def test_a_clean_plan_mentions_nobody_and_waits_for_a_go(self):
        result, requests, (before, after) = self.reported({"questions": []})
        self.assertIsNone(result["attention"])
        self.assertEqual((len(requests), after), (1, before + 1))
        self.assertEqual(self.mentions(), [])
        self.assertEqual(self.read()[1]["state"], "awaitingApproval")

    def test_a_plan_whose_questions_are_all_blank_is_a_plan_with_no_questions(self):
        result, requests, _ = self.reported({"questions": [{"question": ""}]})
        self.assertIsNone(result["attention"])
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.mentions(), [])

    def test_a_plan_that_no_plan_run_waits_for_is_mentioned_with_the_refusal(self):
        plan_running(self.gh, self.cfg, 5)
        restate(self.gh, 5, state="working", pending=[])
        result = self.report_plan(self.cfg, {"questions": [ASKED]})
        self.assertIn("The item has no pending runAgent to answer", result["attention"])

    def test_a_plan_the_engine_refused_is_worded_as_a_refusal(self):
        reason = reports._planned({"questions": []}, None, self.cfg)
        self.assertIn("did not take the plan's result", reason)


class AfterRoundTest(RoundCase):
    """What follows a round's checks and review on a NexKit pull request is the engine's
    answer, which `report` carries out in the GitHub host's words."""

    def test_the_engine_hears_the_checks_then_the_review(self):
        self.candidate(checks_pass=False)
        self.store_round()
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            outcome = self.run_report()
        self.assertEqual(outcome["outcome"], "auto_fix")
        first, second = [call.args[1] for call in answer.call_args_list]
        self.assertEqual(first["state"]["state"], "checking")
        self.assertEqual(first["event"]["result"]["checks"][0]["passed"], False)
        self.assertEqual(second["event"]["result"]["output"]["verdict"], "approve")
        self.assertEqual(second["policies"]["fixRounds"], 2)
        self.assertEqual(self.gh.dispatches[-1]["inputs"]["command"], "fix")

    def test_a_report_that_the_rate_limit_stopped_after_the_round_was_stored_merges_again(self):
        cfg = make_config(merge={"auto": True})
        self.candidate()
        self.store_round(cfg=cfg)
        # The limit stopped the merge's calls as well, so the stand-in stores nothing.
        limit = GitHubError(403, "API rate limit exceeded for installation ID 1")
        stopped = ("merge_refused", "GitHub's rate limit stopped the merge.")
        with (
            mock.patch.object(reports, "merge_pull", return_value=stopped),
            mock.patch.object(reports.progress, "save_state", side_effect=limit),
            self.assertRaises(GitHubError),
        ):
            self.run_report(cfg=cfg)
        first = item_state.read(self.gh, 5)[1]
        self.assertEqual(first["state"], "accepting")
        self.assertIn("accept", [a["kind"] for a in first["pending"]])
        # `report-wait` runs `report` again in the same run.
        self.started_run = os.environ["GITHUB_RUN_ID"]
        seen, spy = [], host.step

        def spied(state, event, found_policies):
            seen.append(event["id"])
            return spy(state, event, found_policies)

        with mock.patch.object(host, "step", spied):
            outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "merged")
        self.assertIsNone(outcome["attention"])
        second = item_state.read(self.gh, 5)[1]
        self.assertEqual(second["state"], "accepted")
        # Nothing but the merge's own events: its accept, and the close of the item it ends.
        self.assertEqual(seen, ["accept-6-a3.1", "closed-5-a4.1"])
        self.assertEqual(second["revision"], first["revision"] + 2)
        self.assertFalse([i for i in seen if i.startswith(("checks-", "round-review-"))])
        self.assertIsNotNone(reports.progress.read_state(self.gh.comments(6))[1])
        self.assertTrue(self.gh.comments_matching(6, f"merged `{HEAD[:7]}`"))
        for number in (5, 6):
            self.assertEqual(self.gh.comments_matching(number, "a person is needed"), [])

    def test_a_report_stopped_after_its_merge_ends_merged_once(self):
        cfg = make_config(merge={"auto": True, "after_workflows": ["deploy.yml"]})
        self.candidate()
        self.store_round(cfg=cfg)
        limit = GitHubError(403, "API rate limit exceeded for installation ID 1")
        real = reports.progress.save_state
        saves = []

        def save(*args, **kwargs):
            # The first try stops at the pull request's state, after the merge went through.
            saves.append(len(self.gh.merged))
            if len(saves) == 1:
                raise limit
            return real(*args, **kwargs)

        with (
            mock.patch.object(reports.progress, "save_state", save),
            self.assertRaises(GitHubError),
        ):
            self.run_report(cfg=cfg)
        self.assertEqual(saves, [1])
        first = item_state.read(self.gh, 5)[1]
        self.assertEqual(first["state"], "accepted")
        dispatched = len(self.gh.dispatches)
        self.assertEqual([d["workflow"] for d in self.gh.dispatches][-1:], ["deploy.yml"])
        # `report-wait` runs `report` again in the same run.
        self.started_run = os.environ["GITHUB_RUN_ID"]
        seen, spy = [], host.step

        def spied(state, event, found_policies):
            seen.append(event["id"])
            return spy(state, event, found_policies)

        with (
            mock.patch.object(reports.progress, "save_state", save),
            mock.patch.object(host, "step", spied),
        ):
            outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "merged")
        self.assertIsNone(outcome["attention"])
        self.assertEqual(len(self.gh.merged), 1)
        self.assertEqual(len(self.gh.comments_matching(5, "NexKit merged #6")), 1)
        self.assertEqual(len(self.gh.dispatches), dispatched)
        # No event is sent again but the close, which the first try had not stored.
        self.assertFalse([i for i in seen if not i.startswith("closed-")])
        self.assertEqual(item_state.read(self.gh, 5)[1]["state"], "accepted")
        self.assertTrue(self.gh.comments_matching(6, f"merged `{HEAD[:7]}`"))

    def test_a_person_s_fix_round_that_carries_a_change_of_requirements_ends_as_carry_on(self):
        fix = {"kind": "runAgent", "stage": "fix"}
        state = {"state": "fixing", "hold": False, "waits": [], "requirementsChanged": {}}
        own = {"state": state, "actions": [{**fix, "by": "person"}]}
        self.assertEqual(host._round_end(own, False), "carry_on")
        # The engine's own automatic round has no person, and a change that no record names
        # is no change of requirements: both stay automatic rounds.
        self.assertEqual(host._round_end({"state": state, "actions": [fix]}, False), "auto_fix")
        plain = {k: v for k, v in state.items() if k != "requirementsChanged"}
        self.assertEqual(
            host._round_end({"state": plain, "actions": [{**fix, "by": "person"}]}, False),
            "auto_fix",
        )

    def test_a_passing_round_ends_ready_whether_or_not_a_change_of_requirements_stands(self):
        # The engine's cause tells the uncarried change (`round_ended` hands it out as
        # `seen["cause"]`), so the end is `ready` and the host reads nothing in the state.
        accept = {"kind": "needPerson", "reason": "accept"}
        state = {"state": "ready", "hold": False, "waits": [], "pending": []}
        held = {**state, "requirementsChanged": {"since": "2026-12-17T03:16:08Z"}}
        for doc in (state, held):
            with self.subTest(change="requirementsChanged" in doc):
                answer = {"state": doc, "actions": [accept]}
                self.assertEqual(host._round_end(answer, False), "ready")

    def uncarried(self, cfg=None):
        """A passing review round on pull request 6, stored while a change of requirements stands
        that no fix round carries, as a writer's comment after the review leaves it."""
        cfg = cfg or make_config(merge={"auto": True})
        self.candidate(review=review_result())
        self.store_round(cfg=cfg)
        restate(self.gh, 5, requirementsChanged={"since": "2026-12-17T03:16:08Z", "carrying": True})
        return cfg, self.run_report(cfg=cfg)

    def test_a_review_round_that_passes_with_an_uncarried_change_asks_for_a_fix_not_an_approval(
        self,
    ):
        cfg, outcome = self.uncarried()
        self.assertEqual(outcome["outcome"], "ready")
        self.assertIn("/nexkit fix <the change>", outcome["attention"])
        self.assertIn("a review that requests changes", outcome["attention"])
        self.assertNotIn("approve", outcome["attention"])
        self.assertNotIn("decide", outcome)
        [round_comment] = [
            c["body"] for c in self.gh.comments(6) if "requirements changed" in c["body"]
        ]
        self.assertIn("/nexkit fix <the change>", round_comment)
        self.assertNotIn("approve the pull request", round_comment)
        self.assertNotIn("ready for a human decision", round_comment)
        # The row holds no items for an approval to accept.
        self.assertNotIn('"decide"', round_comment)
        doc = item_state.read(self.gh, 5)[1]
        self.assertEqual(doc["attention"]["reason"], "accept")
        self.assertEqual(doc["attention"]["cause"], "requirementsUncarried")
        # `nexkit status` reads the round's stored attention, and gives the same step.
        [item] = [
            i for i in status.collect(self.gh, cfg, workers=1)["needs_person"] if i["number"] == 6
        ]
        self.assertIn("/nexkit fix <the change>", item["reason"])
        self.assertNotIn("approve", item["reason"])

    def reported_cause(self, change):
        """The `cause` that `report` reads in the engine's answer after a passing round, with or
        without a change of requirements stored after the review."""
        self.candidate(review=review_result())
        self.store_round()
        if change:
            restate(self.gh, 5, requirementsChanged={"since": "2026-12-17T03:16:08Z"})
        given = []
        real = host.after_round

        def after(*args, **kwargs):
            end = real(*args, **kwargs)
            given.append(inspect.signature(real).bind(*args, **kwargs).arguments["seen"])
            return end

        with mock.patch.object(host, "after_round", side_effect=after):
            self.assertEqual(self.run_report()["outcome"], "ready")
        [seen] = given
        return seen["cause"]

    def test_the_cause_of_an_uncarried_change_is_read_from_the_engine_s_answer(self):
        self.assertEqual(self.reported_cause(change=True), "requirementsUncarried")

    def test_a_passing_round_with_no_change_of_requirements_has_no_cause(self):
        self.assertIsNone(self.reported_cause(change=False))

    def test_each_end_the_engine_answers_is_carried_out(self):
        for ends, expected in (
            ("needs_human", "needs_human"),
            ("held_fix", "held"),
            ("auto_fix", "auto_fix"),
            ("ready", "ready"),
        ):
            with self.subTest(ends=ends):
                self.candidate(checks_pass=False)

                signature = inspect.signature(host.after_round)

                def answer(*args, ends=ends, signature=signature, **kwargs):
                    # The engine's answer, and the rounds used that it leaves stored (`seen`).
                    bound = signature.bind(*args, **kwargs)
                    bound.arguments["seen"]["counted"] = 1
                    return ends

                with mock.patch.object(host, "after_round", side_effect=answer):
                    self.assertEqual(self.run_report()["outcome"], expected)

    def test_a_blocking_finding_of_a_review_that_approves_starts_no_fix_round(self):
        finding = {"severity": "blocking", "file": "a.py", "line": 3, "body": "Wrong."}
        self.candidate(review=review_result(findings=[finding]))
        self.assertEqual(self.run_report()["outcome"], "ready")

    def test_a_round_whose_next_step_the_engine_refuses_waits_for_a_person(self):
        self.candidate(checks_pass=False)
        # The round is stored before the engine refuses, as `created_state` steps the engine.
        self.store_round()
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            outcome = self.run_report()
        self.assertEqual(outcome["outcome"], "needs_human")
        self.assertIn("refused to decide", outcome["attention"])
        self.assertNotIn("no automatic fix rounds remain", outcome["summary"])
        self.assertEqual(self.gh.dispatches, [])


def not_filed(*causes):
    return "not filed yet: " + "; and ".join(causes)


# The positions of the `merged` round, as (method, n), after its merge, and of the `fix` round
# after the pull request's state was saved, not counting its dispatch, which stops nothing: GitHub's
# refusal is logged and a sweep sends the round again. The take of the writers'
# changes before the round's end (`report._take_changes`) reads three comment lists, calls 2 to 4,
# so the later ones count from 5, and a stop inside it only warns.
MERGED_AFTER_MERGE = (
    ("comments", 20),
    ("comment", 1),
    ("comment", 2),
    ("comments", 22),
    ("comment", 3),
)
FIX_AFTER_SAVE = (("comment", 1), ("comments", 12), ("comment", 2))
KNOWN = {}


class ReportStoppedTest(RoundCase):
    """`report` stopped at any of its GitHub calls, then run again in the same run, as
    `report-wait` runs it, ends as a `report` that nothing stopped. The fake fails a call before it
    has any effect, and no stop tells a person to report a NexKit bug."""

    SCENARIOS = {
        "merged": (make_config(merge={"auto": True}), True),
        "fix": (make_config(), False),
        # Issue 5 is an autopilot part of the open issue 4: the merge reads the issues above.
        "split": (
            make_config(
                autopilot={"enabled": True, "answer": "recommended", "scope": None},
                merge={"auto": True},
            ),
            True,
        ),
    }
    ERRORS = {
        403: lambda: GitHubError(403, "API rate limit exceeded for installation ID 1"),
        502: lambda: GitHubError(502, "Bad Gateway"),
    }
    swept = None

    def play(self, scenario, at=None, error=None):
        """The round of `scenario` on a new fake, with `report` stopped at call `at` (a method
        and the n-th call of it) by `error`, and run again when that stopped it."""
        cfg, checks_pass = self.SCENARIOS[scenario]
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        if scenario == "split":
            self.gh.add_issue(4, title="Split issue")
            self.gh.issues[5].update(
                body="<!-- nexkit:part 4 -->\nDo it.", user={"login": BOT_LOGIN}
            )
            self.gh.parents[5] = 4
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.candidate(checks_pass=checks_pass)
        self.store_round(cfg=cfg)
        published = {"published": True, "pr": 6, "head": HEAD}
        needs = {"publish": {"outputs": {"result": json.dumps(published)}}}
        stopping = support.Stopping(self.gh, at, error)
        # The calls that the read of the issues above makes, as (first, end) in `stopping.calls`.
        span = []
        real = autopilot.split_above

        def watched(gh, *args, **kwargs):
            start = len(stopping.calls)
            try:
                return real(gh, *args, **kwargs)
            finally:
                span.append((start, len(stopping.calls)))

        def run(gh):
            with contextlib.redirect_stdout(io.StringIO()):
                return report(
                    gh,
                    decision(),
                    cfg,
                    needs,
                    self.artifacts,
                    workflow_ref=WORKFLOW,
                    default_branch="main",
                )

        outcome, stopped = None, False
        with (
            mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "4242"}),
            mock.patch.object(autopilot, "split_above", watched),
        ):
            try:
                outcome = run(stopping)
            except Exception:  # The job failed: `report-wait` runs it again in the same run.
                stopped = True
                try:
                    outcome = run(self.gh)
                except Exception as e:  # One position that breaks does not stop the sweep.
                    outcome = f"{type(e).__name__}: {e}"
        return {
            "outcome": outcome,
            "stopped": stopped,
            "state": item_state.read(self.gh, 5)[1],
            "comments": {n: [c["body"] for c in self.gh.comments(n)] for n in (5, 6)},
            "reviews": [r["body"] for r in self.gh.created_reviews],
            "dispatches": self.gh.dispatches,
            "calls": stopping.calls,
            "span": span[:1],
        }

    def sweep(self):
        """Every replay, by (scenario, status, method, n), played once for the class: the
        result of each, whether it differs from the round that was never stopped, and whether a
        comment tells people to report a NexKit bug."""
        if type(self).swept is None:
            found = {}
            for scenario in self.SCENARIOS:
                clean = self.play(scenario)
                again = self.play(scenario)
                for field in again:
                    self.assertEqual(clean[field], again[field], f"{scenario} {field}")
                for index, method in enumerate(clean["calls"]):
                    at = (method, clean["calls"][:index].count(method))
                    for status, make in self.ERRORS.items():
                        replay = self.play(scenario, at, make())
                        bug = any(
                            host.UNFIT_DO in shown(body)
                            for bodies in replay["comments"].values()
                            for body in bodies
                        )
                        differs = [
                            f
                            for f in ("outcome", "state", "comments", "reviews", "dispatches")
                            if replay[f] != clean[f]
                        ]
                        stopped = replay["stopped"]
                        found[(scenario, status, *at)] = {
                            "stopped": stopped,
                            "fails": (stopped and bool(differs)) or bug,
                            "differs": differs,
                            "bug": bug,
                            "replay": replay,
                            "clean": clean,
                        }
            type(self).swept = found
        return type(self).swept

    def test_each_round_does_what_its_scenario_claims(self):
        merged = self.play("merged")
        self.assertEqual(merged["outcome"]["outcome"], "merged")
        self.assertEqual(self.play("split")["outcome"]["outcome"], "merged")
        fix = self.play("fix")
        self.assertEqual(fix["outcome"]["outcome"], "auto_fix")
        [dispatch] = fix["dispatches"]
        self.assertEqual(dispatch["inputs"]["command"], "fix")

    def test_a_report_whose_state_read_the_rate_limit_stops_fails_and_leaves_its_record(self):
        # The state read of the round's end is the fifth `comments` call of a clean round.
        self.assertGreater(self.play("merged")["calls"].count("comments"), 5)
        reset = datetime(2026, 12, 6, 13, 0, 7, tzinfo=UTC)
        error = GitHubError(403, "API rate limit exceeded for installation ID 1", reset=reset)
        cfg, checks_pass = self.SCENARIOS["merged"]
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.candidate(checks_pass=checks_pass)
        self.store_round(cfg=cfg)
        before = item_state.read(self.gh, 5)[1]["revision"]
        published = {"published": True, "pr": 6, "head": HEAD}
        needs = {"publish": {"outputs": {"result": json.dumps(published)}}}
        env = {
            "NEXKIT_NEEDS": json.dumps(needs),
            "NEXKIT_DEFAULT_BRANCH": "main",
            "GITHUB_WORKFLOW_REF": WORKFLOW,
            "GITHUB_RUN_ID": "4242",
        }
        stopping = support.Stopping(self.gh, ("comments", 5), error)
        with tempfile.TemporaryDirectory() as work, contextlib.chdir(work):
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(cli, "_gh", return_value=stopping),
                mock.patch.object(cli, "_decision", return_value=decision()),
                mock.patch.object(cli, "_config", return_value=cfg),
                contextlib.redirect_stdout(io.StringIO()),
                self.assertRaises(GitHubError) as raised,
            ):
                cli.main(["report", "--artifacts", str(self.artifacts)])
            record = json.loads((Path(work) / "nexkit-rate-limit" / "limit.json").read_text())
        self.assertIs(raised.exception, error)
        self.assertEqual(record, {"reset": "2026-12-06T13:00:07Z"})
        self.assertEqual(item_state.read(self.gh, 5)[1]["revision"], before)

    def test_a_report_stopped_at_any_call_ends_as_one_never_stopped(self):
        for key, found in self.sweep().items():
            if key in KNOWN:
                continue
            with self.subTest(key=key):
                self.assertEqual(
                    found["differs"] if found["stopped"] else [],
                    [],
                    "differs from the round that was never stopped",
                )
                self.assertFalse(found["bug"], "a comment tells people to report a NexKit bug")

    def test_a_fix_round_is_counted_and_started_once_after_the_state_was_saved(self):
        """The round's dispatches hold one `fix`, and nothing else differs."""
        for code in self.ERRORS:
            for at in FIX_AFTER_SAVE:
                with self.subTest(code=code, at=at):
                    found = self.sweep()[("fix", code, *at)]
                    self.assertTrue(found["stopped"])
                    started = [
                        d for d in found["replay"]["dispatches"] if d["inputs"]["command"] == "fix"
                    ]
                    self.assertEqual(len(started), 1)
                    self.assertEqual(found["differs"], [])

    def test_a_fix_round_that_github_refuses_to_start_stops_nothing_and_keeps_its_record(self):
        swept = self.sweep()
        for code in self.ERRORS:
            with self.subTest(code=code):
                found = swept[("fix", code, "dispatch", 0)]
                self.assertFalse(found["stopped"])
                self.assertEqual(found["replay"]["outcome"]["outcome"], "auto_fix")
                self.assertEqual(found["replay"]["dispatches"], [])
                self.assertEqual(found["differs"], ["dispatches"])
                # The round's comment holds the round, which a sweep sends again.
                self.assertEqual(
                    found["replay"]["comments"], found["clean"]["comments"], "the record differs"
                )

    def test_a_report_stopped_after_its_merge_ends_merged(self):
        swept = self.sweep()
        for code in self.ERRORS:
            for at in MERGED_AFTER_MERGE:
                key = ("merged", code, *at)
                with self.subTest(key=key):
                    found = swept[key]
                    self.assertTrue(found["stopped"])
                    self.assertEqual(found["replay"]["outcome"]["outcome"], "merged")
                    self.assertEqual(found["differs"], [])
                    self.assertFalse(found["bug"])

    def test_a_report_stopped_while_it_reads_the_issues_above_ends_merged(self):
        """The calls of `autopilot.split_above`, found from the clean round, each stop `report`."""
        clean = self.play("split")
        [(first, end)] = clean["span"]
        positions = [
            (method, clean["calls"][:index].count(method))
            for index, method in enumerate(clean["calls"])
            if first <= index < end
        ]
        self.assertTrue(positions, "the read of the issues above makes no call")
        swept = self.sweep()
        for code in self.ERRORS:
            for at in positions:
                key = ("split", code, *at)
                with self.subTest(key=key):
                    found = swept[key]
                    self.assertTrue(found["stopped"])
                    self.assertEqual(found["replay"]["outcome"]["outcome"], "merged")
                    self.assertEqual(found["differs"], [])
                    self.assertFalse(found["bug"])

    def test_each_listed_position_is_recorded_and_still_fails(self):
        swept = self.sweep()
        for key, reason in KNOWN.items():
            with self.subTest(key=key):
                self.assertTrue(reason.startswith("not filed yet:"))
                self.assertTrue(key in swept, "the round no longer makes this call")
                self.assertTrue(swept[key]["fails"], "this position passes now")


class StoppedTest(HostCase):
    """What follows a fix round that stopped as blocked, and a round that ran out of time, is
    the engine's answer on the item's stored state, in the GitHub host's words. The state is stored
    while the round runs, as `nexkit route` stores it, so that it waits for the round's agent;
    a stored round that waits only to start waits for autopilot's start instead."""

    def planned_run(self, number, cfg):
        """A plan that the engine has taken, under a run id other than this process's, so that
        the round which follows it, in the run of this process, is not a repeat of its result."""
        other = "2" if os.environ.get("GITHUB_RUN_ID") == "1" else "1"
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": other}):
            return self.plan_stored(number, cfg=cfg)

    def fix_on_its_way(self, number, pull):
        """Item `number`'s state while its fix round on `pull` runs, as `nexkit route` stores it:
        `fixing` on the pull request's change, with the run pending and the round started."""
        rounds = item_state.read(self.gh, number)[1]["rounds"]
        restate(
            self.gh,
            number,
            state="fixing",
            change={"id": str(pull), "version": "c" * 40},
            pending=[engine_run("fix", "c" * 40)],
            rounds={**rounds, "started": 1},
        )

    def fix_stopped(self, number, pull, asked=(), cfg=None, **fields):
        """A plan, a pull request, and its fix round that stopped with the questions `asked`.
        With `cfg`, the item's state is stored while the round runs, and the round stops after."""
        self.issue(number)
        if cfg is None:
            self.plan(number)
        else:
            self.planned_run(number, cfg)
        self.gh.add_pull(pull, number, head_sha="c" * 40)
        self.run_comment(number, "go", outcome="pr_opened")
        found = questions([dict(item) for item in asked])
        row = {"round": 2, "trigger": "fix", "url": "https://github.com/acme/app/actions/runs/9"}
        row.update(head="c" * 40, action="fix")
        running = self.gh.comment(pull, render_run({**row, "status": "running"}, "Running."))
        if cfg is not None:
            self.fix_on_its_way(number, pull)
        row.update(status="failure", outcome="agent_blocked", questions=found)
        self.gh.update_comment(running["id"], render_run({**row, **fields}, "Stopped."))

    def timed_out(self, number, cfg=None, **fields):
        """A plan, then a `/nexkit go` that ran out of time. With `cfg`, the item's state is
        stored while the round runs, and the round stops after."""
        self.issue(number)
        if cfg is None:
            self.plan(number)
        else:
            self.planned_run(number, cfg)
        url = f"https://github.com/acme/app/actions/runs/{number}"
        started = {"url": url, "command": "go", "status": "running"}
        comment = self.gh.comment(number, render_run(started, "Running."))
        ended = {"status": "failure", "outcome": "agent_error", "timed_out": True, **fields}
        self.gh.update_comment(comment["id"], render_run({**started, **ended}, "Done."))

    def test_the_engine_answers_a_fix_round_on_its_change(self):
        cfg = pilot(answer="recommended")
        self.fix_stopped(5, 6, [{**ASKED, "closes": 0}], cfg)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            step = self.step(5, cfg)
        # The stored state waits for the fix run, and the result goes to it.
        request = asked_step(answer)[-1]
        self.assertEqual(
            (request["state"]["state"], request["state"]["change"]["id"]), ("fixing", "6")
        )
        self.assertEqual(request["event"]["kind"], "actionFinished")
        self.assertEqual((step["state"], step["command"], step["target"]), ("start", "fix", 6))
        self.assertEqual(step["answers"], [{"question": ASKED["question"], "answer": "Keep it"}])

    def test_each_wait_after_a_fix_round_is_said_in_the_github_host_s_words(self):
        cfg = pilot(answer="recommended")
        replans = {**ASKED, "closes": 0, "recommended": 2, "replans": [2]}
        self.fix_stopped(5, 6, [replans], cfg)
        self.assertEqual(self.step(5, cfg)["reason"], autopilot.REPLAN_IN_PULL)
        self.fix_stopped(7, 8, [{**ASKED, "recommended": 3}], cfg)
        self.assertEqual(self.step(7, cfg)["reason"], autopilot.CLOSE_UNFOUNDED)
        self.fix_stopped(9, 10, [ASKED], cfg, protected_paths=["a.yml"])
        self.assertEqual(self.step(9, cfg)["reason"], autopilot.protected_reason(["a.yml"]))
        self.fix_stopped(11, 12, [{**ASKED, "recommended": 0}], cfg, attention="Answer them.")
        self.assertEqual(self.step(11, cfg)["reason"], "Answer them.")

    def test_a_round_that_ran_out_of_time_asks_once_for_a_split(self):
        self.timed_out(5, self.cfg)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            step = self.step(5)
        request = asked_step(answer)[-1]
        self.assertTrue(request["event"]["result"]["timedOut"])
        self.assertEqual((step["command"], step["remember"]), ("plan", {"split_asked": True}))
        self.assertEqual(step["note"], autopilot.SPLIT_NOTE)
        stub = {"actions": [], "state": {}}
        with mock.patch.object(host, "step", return_value=stub):
            self.assertIn("refused to decide", self.step(5)["reason"])

    def test_a_part_whose_parent_asked_for_a_split_waits_for_a_person(self):
        self.issue(4)
        record = {"split_asked": True, "command": "plan", "basis": [0, 0]}
        self.gh.comment(4, "NexKit autopilot record\n\n" + autopilot.record_marker(record))
        self.issue(5, body="<!-- nexkit:part 4 -->\nPart.", user=BOT_LOGIN)
        self.gh.parents[5] = 4
        self.planned_run(5, self.cfg)
        url = "https://github.com/acme/app/actions/runs/5"
        started = {"url": url, "command": "go", "status": "running"}
        comment = self.gh.comment(5, render_run(started, "Running."))
        ended = {**started, "status": "failure", "outcome": "agent_error", "timed_out": True}
        self.gh.update_comment(comment["id"], render_run(ended, "Done."))
        request = self.requests(5)[-1]
        self.assertIn("split", request["state"]["asked"])
        self.assertIn("after #4 asked for a split", self.step(5)["reason"])

    def running(self, number, action, cfg):
        """The decision of a round of `action`, 'fix' or 'implement', that is running on item
        `number`, whose state is stored while it runs, as `nexkit route` stores it."""
        self.issue(number)
        self.planned_run(number, cfg)
        url = f"https://github.com/acme/app/actions/runs/{number}"
        if action == "implement":
            self.gh.comment(number, render_run({"url": url, "command": "go", "status": "running"}))
            decision = {"issue": number, "pr": None, "action": "implement"}
        else:
            pull = number + 1
            self.gh.add_pull(pull, number, head_sha="c" * 40)
            self.run_comment(number, "go", outcome="pr_opened")
            row = {"round": 2, "trigger": "fix", "url": url, "head": "c" * 40, "action": "fix"}
            self.gh.comment(pull, render_run({**row, "status": "running"}, "Running."))
            self.fix_on_its_way(number, pull)
            decision = {"issue": number, "pr": pull, "action": "fix", "head": "c" * 40}
        return decision

    def test_the_round_carries_on_as_the_engine_answers_it(self):
        cfg = pilot(answer="recommended")
        numbers = iter(range(5, 60, 2))

        def carries_on(action, outcome, decision=None, **agent):
            decision = decision or self.running(next(numbers), action, cfg)
            return autopilot.carries_on(self.gh, cfg, decision, outcome, agent)

        output = {"questions": [{**ASKED, "closes": 0}]}
        self.assertTrue(carries_on("fix", "agent_blocked", status="blocked", output=output))
        replans = {"questions": [{**ASKED, "closes": 0, "recommended": 2, "replans": [2]}]}
        self.assertFalse(carries_on("fix", "agent_blocked", status="blocked", output=replans))
        closes = {"questions": [{**ASKED, "recommended": 3}]}
        self.assertFalse(carries_on("fix", "agent_blocked", status="blocked", output=closes))
        # One answer only closes the issue and another needs a new plan: a person decides.
        both = {"questions": closes["questions"] + replans["questions"]}
        self.assertFalse(carries_on("fix", "agent_blocked", status="blocked", output=both))
        self.assertTrue(carries_on("fix", "agent_error", timed_out=True))
        self.assertTrue(carries_on("implement", "agent_error", timed_out=True))
        # After a `/nexkit go` too, a wait for a person is one `report` mentions.
        self.assertFalse(carries_on("implement", "agent_blocked", status="blocked", output=both))
        self.assertFalse(carries_on("implement", "agent_blocked", status="blocked", output=closes))
        go = self.running(next(numbers), "implement", cfg)
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            self.assertFalse(carries_on("implement", "agent_error", go, timed_out=True))


class WaitEndTest(HostCase):
    """The end of a round's wait for a hold label or for the base branch's failure is the
    engine's answer, which the sweep carries out in the GitHub host's words: a fix round that
    a hold held back is counted only when it ends, and the end of a base failure's wait starts
    none."""

    def waiting(self, used, cfg=None, store=True, labels=(), **fields):
        """Issue 5's pull request 6, its automatic fix rounds `used`, and a round that waits. With
        `store`, the item's state is the one a plan leaves, and it holds that round as the engine
        leaves it: `fixing` on the pull request's change, with `used` rounds counted and due, and
        the wait that `fields` name. The issue carries the `labels` once its plan is stored, and
        the held event that a label makes is stored with `cfg` as the configuration."""
        self.issue(5)
        if store:
            self.plan_stored(5)
        else:
            self.plan(5)
        # The hold label goes on after the plan: the engine starts nothing for a held item.
        self.gh.issues[5]["labels"] = [{"name": name} for name in labels]
        if store and labels:
            held = host._event("held", 5, None, "held-5-created", reason=labels[0])
            stepped(self.gh, cfg or self.cfg, 5, held)
        self.run_comment(5, "go", outcome="pr_opened")
        self.gh.add_pull(6, 5, head_sha="c" * 40)
        state = {"version": 2, "issue": 5, "feedback": None}
        if fields.get("ci_wait"):
            state["ci_wait"] = fields["ci_wait"]
        self.gh.comment(6, render_state(state))
        self.gh.round_comment(6, 1, "c" * 40, "failed", action="fix", kinds=["auto"], **fields)
        if store:
            self.store_waiting(used, outcome=fields.get("outcome"), ci_wait=fields.get("ci_wait"))

    def store_waiting(self, used, outcome=None, ci_wait=None):
        """The state of issue 5 while its fix round waits, written over the state that its plan
        left, as the engine leaves it: `fixing` on pull request 6, with no run pending and `used`
        rounds counted."""
        found = item_state.read(self.gh, 5)
        change = {"id": "6", "version": "c" * 40}
        seen = {"changeId": "6", "version": "c" * 40, "conflicts": False}
        seen.update(merged=False, empty=False)
        doc = {
            **found[1],
            "state": "fixing",
            "change": change,
            "observed": seen,
            "pending": [],
            "hold": outcome == "held",
            "revision": found[1]["revision"] + 1,
        }
        doc["rounds"] = {**doc["rounds"], "counted": used, "due": True}
        if ci_wait is not None:
            wait = {"id": "w1.1", "for": "baseFailure", "until": None, "on": str(ci_wait["bug"])}
            doc["waits"] = [wait]
        assert item_state.write(self.gh, 5, doc, found)

    HOLD = make_config(autopilot={"enabled": True, "labels": {"on-hold": {"hold": True}}})

    def held(self, used, **fields):
        """`waiting`, with the hold label on the issue while its state is stored, and gone
        after, as the sweep finds it once a person removed the label."""
        self.waiting(used, cfg=self.HOLD, labels=["on-hold"], **fields)
        self.gh.issues[5]["labels"] = []
        return self.HOLD

    def test_a_held_fix_round_is_counted_only_when_it_runs(self):
        cfg = self.held(1, outcome="held", held_back="fix")
        [request] = self.requests(5, cfg)
        self.assertEqual(request["event"]["kind"], "released")
        state = request["state"]
        self.assertEqual((state["rounds"]["counted"], state["rounds"]["due"]), (1, True))
        step = self.step(5, cfg)
        self.assertEqual((step["state"], step["command"], step["count"]), ("start", "fix", True))
        # `fix.max_auto_rounds` lowered while it waited: a person decides.
        step = self.step(5, self.lowered(cfg))
        self.assertEqual(step["state"], "waits")
        self.assertIn("it has no automatic fix rounds left", step["reason"])

    def lowered(self, cfg, most=1):
        return make_config(autopilot=cfg["autopilot"], fix={"max_auto_rounds": most})

    def test_a_head_pushed_while_the_label_held_it_is_reviewed(self):
        cfg = self.held(2, outcome="held", held_back="fix")
        self.gh.pulls[6]["head"]["sha"] = "d" * 40
        kinds = [request["event"]["kind"] for request in self.requests(5, cfg)]
        self.assertEqual(kinds, ["changeObserved", "released"])
        step = self.step(5, cfg)
        self.assertEqual((step["state"], step["command"]), ("start", "review"))

    def test_the_base_failure_wait_ends_as_the_engine_answers(self):
        wait = {"bug": 77, "workflow": "ci.yml", "branch": "main", "run": 50}
        self.waiting(0, outcome="ci_waiting", ci_wait=wait)
        with mock.patch.object(autopilot, "ci_wait_over", return_value="#77 is closed"):
            # The head is observed first, then the end of the wait.
            observed, ended = self.requests(5)
            self.assertEqual(observed["event"]["kind"], "changeObserved")
            self.assertEqual(
                (ended["event"]["kind"], ended["event"]["blocker"]), ("blockerClosed", "77")
            )
            # The wait ends in a review of the head, counted as no round, whatever the limit.
            for cfg in (None, pilot_with(fix={"max_auto_rounds": 0})):
                step = self.step(5, cfg)
                self.assertEqual((step["state"], step["command"]), ("start", "review"))
                self.assertEqual((step["auto"], step["end_wait"]), ("true", True))
                self.assertNotIn("count", step)
        # While the wait lasts, nothing ends, and the engine hears nothing.
        with mock.patch.object(autopilot, "ci_wait_over", return_value=None):
            self.assertEqual(self.requests(5), [])

    def test_the_end_of_a_hold_reads_fix_max_auto_rounds_as_it_is_then(self):
        self.waiting(2, outcome="held", held_back="fix")
        # Two rounds are counted, and the limit is two: a person decides.
        step = self.step(5)
        self.assertEqual(step["state"], "waits")
        self.assertIn("no automatic fix rounds left", step["reason"])
        # Raised while it waited: the round starts, counted, with the limit read now.
        raised = pilot_with(fix={"max_auto_rounds": 3})
        step = self.step(5, raised)
        started = (step["state"], step["command"], step["count"])
        self.assertEqual(started, ("start", "fix", True))
        self.assertEqual(self.requests(5, raised)[-1]["policies"]["fixRounds"], 3)
        # Lowered again: the round waits for a person once more.
        step = self.step(5, pilot_with(fix={"max_auto_rounds": 1}))
        self.assertEqual(step["state"], "waits")
        self.assertIn("no automatic fix rounds left", step["reason"])

    def test_a_wait_whose_end_the_engine_refuses_waits_for_a_person(self):
        self.waiting(0, outcome="held", held_back="fix")
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            step = self.step(5)
        self.assertEqual(step["state"], "waits")
        self.assertIn("refused to decide", step["reason"])


def pilot_with(**settings):
    return make_config(autopilot={"enabled": True}, **settings)


class CountTest(RoundCase):
    """Which rounds count is the engine's: required checks that fail at the merge start a
    counted round or wait, and an automatic fix round that NexKit stopped gives its count
    back."""

    def test_required_checks_that_fail_at_the_merge_follow_the_engine(self):
        cfg = make_config(merge={"auto": True}, fix={"max_auto_rounds": 2})
        wait = {"bug": 77, "workflow": "ci.yml", "branch": "main", "run": 50}
        # The rounds used are the stored `rounds.counted`.
        store_pending(self.gh, cfg, 5, 6, "c" * 40, rounds={"counted": 1})
        self.assertEqual(host.required_failed(self.gh, cfg, 5, 6, None), "auto_fix")
        self.assertEqual(host.required_failed(self.gh, cfg, 5, 6, wait), "ci_waiting")
        store_fields(self.gh, 5, rounds={"counted": 2})
        # The base branch's failure waits even when no round is left, and a failure that is not
        # the base branch's asks a person.
        self.assertEqual(host.required_failed(self.gh, cfg, 5, 6, wait), "ci_waiting")
        self.assertEqual(host.required_failed(self.gh, cfg, 5, 6, None), "needs_human")

    def test_required_checks_read_the_base_failure_whatever_the_count(self):
        head = "c" * 40
        cfg = make_config(merge={"auto": True}, fix={"max_auto_rounds": 2})
        wait = {"bug": 77, "workflow": "ci.yml", "branch": "main", "run": 50}
        # Pull request 6 has used both automatic fix rounds, pull request 7 only one. The base
        # branch's failure is looked up for both, and the engine waits for it whatever the count.
        self.gh.add_pull(7, 5, head_sha=head)
        for pull, used, expected in ((6, 2, "ci_waiting"), (7, 1, "ci_waiting")):
            with self.subTest(used=used):
                self.gh.comment(pull, render_state({"version": 2, "issue": 5, "feedback": None}))
                store_pending(self.gh, cfg, 5, pull, head, rounds={"counted": used})
                target = {"issue": 5, "pr": pull, "head": head, "base": "main"}
                with (
                    mock.patch.object(autopilot, "failed_checks", return_value=[]),
                    mock.patch.object(autopilot, "ci_wait", return_value=wait) as seen,
                ):
                    outcome, _ = reports._required_failed(
                        self.gh, cfg, target, {}, "Done.", ["test"], "nexkit.yml", "main"
                    )
                self.assertTrue(seen.called)
                self.assertEqual(outcome, expected)

    def test_the_rounds_used_are_the_stored_count_or_none(self):
        cfg = make_config()
        self.gh.add_issue(5)
        self.assertEqual(host.rounds_used(self.gh, cfg, 5), 0)
        seed(self.gh, cfg, 5)
        self.assertEqual(host.rounds_used(self.gh, cfg, 5), 0)
        store_fields(self.gh, 5, rounds={"counted": 2})
        self.assertEqual(host.rounds_used(self.gh, cfg, 5), 2)
        # An item whose state someone else changed has no count to read.
        with mock.patch.object(host, "stored", side_effect=host.Refused("edited")):
            self.assertEqual(host.rounds_used(self.gh, cfg, 5), 0)

    def test_a_round_nexkit_stopped_gives_its_count_back_only_when_automatic(self):
        head, cfg = "c" * 40, make_config()
        counts = host.stopped_counts
        first = seed(self.gh, cfg, 5)[1]

        def stored(state="fixing", pending="fix", **rounds):
            """Store a round on its way: two automatic fix rounds used, the round's own pending
            run, and `rounds` over the stored ones."""
            run = {"id": "a1.1", "next": None, "kind": "runChecks", "changeVersion": head}
            runs = {None: [], "fix": [engine_run("fix", head)], "checks": [run]}
            rounds = {**first["rounds"], "counted": 2, "automatic": True, **rounds}
            rounds = {key: value for key, value in rounds.items() if value is not None}
            change = {"id": "6", "version": head}
            return restate(
                self.gh, 5, state=state, change=change, pending=runs[pending], rounds=rounds
            )

        # The host stops an automatic round that is on its way, in its agent or its checks.
        stored()
        self.assertEqual(counts(self.gh, cfg, 5, 6, head, True), 1)
        stored("checking", "checks")
        self.assertEqual(counts(self.gh, cfg, 5, 6, head, True), 1)
        # A person's round counts nothing: the stored state does not mark it as automatic.
        stored(automatic=None)
        self.assertEqual(counts(self.gh, cfg, 5, 6, head, True), 2)
        # With no pending run of the round there is nothing to stop, whatever a caller says.
        stored("ready", None)
        self.assertEqual(counts(self.gh, cfg, 5, 6, head, True), 2)
        # An agent that stopped by itself keeps its count, even for an automatic round.
        stored()
        self.assertEqual(counts(self.gh, cfg, 5, 6, head, False), 2)

    def test_a_round_nexkit_stopped_before_it_was_counted_ends_without_a_count(self):
        cfg = make_config()
        first = seed(self.gh, cfg, 5)[1]

        def stored(head, **rounds):
            """Store a round on its way on `head`, which names its stop event."""
            rounds = {**first["rounds"], "counted": 0, **rounds}
            return restate(
                self.gh,
                5,
                state="fixing",
                change={"id": "6", "version": head},
                pending=[engine_run("fix", head)],
                rounds=rounds,
            )

        # The first automatic round under way is marked to count, and nothing is counted yet. The
        # host's stop ends the marker with the count at 0.
        stored("c" * 40, toCount=True)
        self.assertEqual(host.stopped_counts(self.gh, cfg, 5, 6, "c" * 40, True, write=True), 0)
        doc = item_state.read(self.gh, 5)[1]
        self.assertEqual(doc["state"], "failed")
        self.assertEqual(doc["rounds"]["counted"], 0)
        self.assertNotIn("toCount", doc["rounds"])
        self.assertIn("needPerson", [a["kind"] for a in doc["pending"]])
        # The same with a round counted before it: the stop leaves that count as it was.
        stored("d" * 40, toCount=True, counted=1)
        self.assertEqual(host.stopped_counts(self.gh, cfg, 5, 6, "d" * 40, True, write=True), 1)
        self.assertNotIn("toCount", item_state.read(self.gh, 5)[1]["rounds"])
        # An agent that stopped by itself is counted, as the round ran.
        stored("e" * 40, toCount=True, counted=1)
        self.assertEqual(host.stopped_counts(self.gh, cfg, 5, 6, "e" * 40, False, write=True), 2)

    def test_a_pending_fix_run_is_what_a_stop_is_reported_for(self):
        cfg = make_config()
        first = seed(self.gh, cfg, 5)[1]
        self.assertFalse(host.fix_run_pending(self.gh, cfg, 5))
        change = {"id": "6", "version": "c" * 40}
        restate(
            self.gh,
            5,
            state="fixing",
            change=change,
            pending=[engine_run("fix", "c" * 40)],
            rounds={**first["rounds"], "counted": 0, "toCount": True},
        )
        self.assertTrue(host.fix_run_pending(self.gh, cfg, 5))
        with mock.patch.object(host, "stored", side_effect=host.Refused("edited")):
            self.assertFalse(host.fix_run_pending(self.gh, cfg, 5))


class AcceptAnswerTest(RoundCase):
    """The answer of GitHub's merge is the engine's: `accept_answer` carries out what it
    answers for the merge's result, whatever the refusal's kind."""

    HEAD = "c" * 40
    AT = "2026-11-23T15:01:11Z"

    def answer(self, result, cfg=None, seed=None, **fields):
        """`accept_answer` for the refusal `result`, on a stored state that holds a pending
        `accept` of `HEAD` and, over it, the fields of `seed` (`store_pending`)."""
        cfg = cfg or make_config(merge={"auto": True}, fix={"max_auto_rounds": 2})
        refusal = result if isinstance(result, dict) else {"accepted": False, "refusal": result}
        refusal = {"text": "Refused.", **refusal}
        store_pending(self.gh, cfg, 5, 6, self.HEAD, **(seed or {}))
        return host.accept_answer(self.gh, cfg, 5, 6, refusal, at=self.AT, **fields)

    def test_a_merge_that_went_through_is_accepted(self):
        end, state = self.answer({"accepted": True, "refusal": None})
        self.assertEqual((end, state["state"]), ("accepted", "accepted"))

    def test_required_checks_that_have_not_passed_wait_and_keep_their_first_time(self):
        end, state = self.answer("waitingForChecks")
        self.assertEqual((end, state["state"]), ("waiting", "accepting"))
        self.assertEqual(state["checksSince"], {"version": self.HEAD, "at": self.AT})
        self.assertEqual([wait["for"] for wait in state["waits"]], ["requiredChecks"])
        # The first time is the stored one.
        since = "2026-11-23T10:00:00Z"
        seed = {"checksSince": {"version": self.HEAD, "at": since}}
        end, state = self.answer("waitingForChecks", seed=seed)
        self.assertEqual((end, state["checksSince"]["at"]), ("waiting", since))

    def test_a_merge_the_engine_cannot_try_again_waits_for_a_person(self):
        for kind in ("transient", "behind", "headMoved", "needsPerson"):
            with self.subTest(kind=kind):
                end, state = self.answer(kind)
                self.assertEqual((end, state["state"]), ("person", "ready"))
                self.assertEqual(state["attention"]["reason"], "acceptRefused")
                self.assertNotIn("checksSince", state)

    def test_a_branch_behind_its_base_follows_the_conflict_policy(self):
        resolve = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        person = make_config(merge={"auto": True}, conflicts={"auto_resolve": False})
        end, state = self.answer("behind", resolve)
        self.assertEqual((end, state["state"]), ("update", "accepting"))
        self.assertEqual([action["kind"] for action in state["pending"]], ["updateChange"])
        self.assertEqual(state["pending"][0]["changeVersion"], self.HEAD)
        end, state = self.answer("behind", person)
        self.assertEqual((end, state["attention"]["reason"]), ("person", "acceptRefused"))
        self.assertEqual(state["attention"]["text"], "Refused.")

    def test_updates_count_apart_from_conflict_rounds_against_the_limit(self):
        conflicts = {"auto_resolve": True, "max_rounds": 2}
        resolve = make_config(merge={"auto": True}, conflicts=conflicts)
        for used in (0, 1, 2, 3):
            with self.subTest(used=used):
                seed = {"rounds": {"updates": used, "conflicts": 0}}
                with mock.patch.object(host, "step", wraps=host.step) as step:
                    end, state = self.answer("behind", resolve, seed)
                rounds = step.call_args.args[0]["rounds"]
                self.assertEqual(rounds.get("updates", 0), used)
                self.assertEqual(rounds["conflicts"], 0)
                if used < 2:
                    self.assertEqual(end, "update")
                else:
                    reason = state["attention"]["reason"]
                    self.assertEqual((end, reason), ("person", "acceptRefused"))
        # Conflict rounds used up leave the updates their own count.
        seed = {"rounds": {"updates": 0, "conflicts": 2}}
        self.assertEqual(self.answer("behind", resolve, seed)[0], "update")

    def test_an_update_that_failed_answers_the_pending_update_and_is_a_person_s(self):
        resolve = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        store_pending(self.gh, resolve, 5, 6, self.HEAD, "updateChange", rounds={"updates": 1})
        with mock.patch.object(host, "step", wraps=host.step) as step:
            end = host.update_failed(self.gh, resolve, 5, 6, "It failed.", write=True)
        self.assertEqual(end, "person")
        state, event = step.call_args.args[:2]
        self.assertEqual(state["rounds"]["updates"], 1)
        failed = {"change": None, "refused": "It failed.", "observed": None}
        self.assertEqual(event["result"], failed)
        # The result names the pending update, by its id and its change version.
        self.assertEqual((event["action"], event["changeVersion"]), ("a2.1", self.HEAD))
        self.assertEqual(event["id"], "update-6-a2.1")
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual(stored["state"], "ready")
        self.assertNotIn("updateChange", [action["kind"] for action in stored["pending"]])
        self.assertEqual(stored["attention"]["reason"], "acceptRefused")
        store_pending(self.gh, resolve, 5, 6, self.HEAD, "updateChange")
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            with self.assertRaises(host.Refused):
                host.update_failed(self.gh, resolve, 5, 6, "It failed.")

    def test_a_merge_that_was_not_accepted_fails_the_item(self):
        end, state = self.answer("notAccepted")
        self.assertEqual((end, state["state"]), ("person", "failed"))
        self.assertEqual(state["attention"]["reason"], "failed")

    def test_a_required_check_that_failed_follows_the_rounds_left(self):
        wait = {"accepted": False, "refusal": "checkFailed", "baseFailure": "77"}
        once, twice = {"rounds": {"counted": 1}}, {"rounds": {"counted": 2}}
        self.assertEqual(self.answer("checkFailed", seed=once)[0], "fix")
        self.assertEqual(self.answer(wait, seed=once)[0], "base_failure")
        end, state = self.answer("checkFailed", seed=twice)
        self.assertEqual((end, state["attention"]["reason"]), ("person", "roundsUsedUp"))

    def test_a_conflict_follows_the_conflict_policy(self):
        resolve = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        person = make_config(merge={"auto": True}, conflicts={"auto_resolve": False})
        self.assertEqual(self.answer("conflict", resolve)[0], "fix")
        end, state = self.answer("conflict", person)
        self.assertEqual((end, state["attention"]["reason"]), ("person", "acceptRefused"))

    def test_a_conflict_counts_the_conflict_rounds_used_against_the_limit(self):
        conflicts = {"auto_resolve": True, "max_rounds": 2}
        resolve = make_config(merge={"auto": True}, conflicts=conflicts)
        for used in (0, 1, 2, 3):
            with self.subTest(used=used):
                seed = {"rounds": {"conflicts": used}}
                with mock.patch.object(host, "step", wraps=host.step) as step:
                    end, state = self.answer("conflict", resolve, seed)
                self.assertEqual(step.call_args.args[0]["rounds"]["conflicts"], used)
                if used < 2:
                    self.assertEqual(end, "fix")
                else:
                    reason = state["attention"]["reason"]
                    self.assertEqual((end, reason), ("person", "acceptRefused"))

    def test_the_events_before_the_answer_are_heard_first_at_the_given_time(self):
        seen = {"changeId": "6", "version": self.HEAD, "conflicts": False}
        seen.update(merged=False, empty=False)
        event = host._event("changeObserved", 5, "2026-11-23T14:00:00Z", "head-6", **seen)
        cfg = make_config(merge={"auto": True}, fix={"max_auto_rounds": 2})
        # The first state is stored before the answer's events, as `nexkit route` stores it.
        host.store_created(self.gh, cfg, 5)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            end, _ = self.answer("waitingForChecks", cfg=cfg, before=[event])
        self.assertEqual(end, "waiting")
        sent = [call.args[1] for call in step.call_args_list]
        self.assertEqual([event["kind"] for event in sent], ["changeObserved", "actionFinished"])
        self.assertEqual({event["at"] for event in sent}, {self.AT})

    def test_a_newer_head_observed_before_a_moved_head_is_checked(self):
        newer = "d" * 40
        end, state = self.answer("headMoved", before=[host.head_observed(5, 6, newer)])
        self.assertEqual((end, state["state"]), ("review", "checking"))
        self.assertEqual(state["change"]["version"], newer)
        self.assertIsNone(state["attention"])

    def test_a_moved_head_with_no_newer_one_observed_waits_for_a_person(self):
        same = host.head_observed(5, 6, self.HEAD)
        for before in ([], [same]):
            with self.subTest(before=len(before)):
                end, state = self.answer("headMoved", before=before)
                self.assertEqual((end, state["state"]), ("person", "ready"))
                self.assertEqual(state["attention"]["reason"], "acceptRefused")

    def test_an_answer_the_host_cannot_carry_out_is_refused(self):
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            with self.assertRaises(host.Refused):
                self.answer("waitingForChecks")
        failed = {**host.created_state(self.gh, make_config(), 5), "state": "failed", "waits": []}
        answer = {"state": failed, "actions": []}
        with mock.patch.object(host, "step", return_value=answer):
            with self.assertRaises(host.Refused):
                self.answer("waitingForChecks")


class ApprovedTest(TestCase):
    """A writer's approval is the engine's to answer: `host.approved` gives a merge, an
    acceptance of the items a person decides, or nothing, from the round's outcome and
    `merge.auto`, on the item's stored state."""

    HEAD = "c" * 40
    OTHER = "d" * 40

    def start(self, outcome, auto, decide=False):
        """Item 5 with the round of pull request 6 that ended as `outcome` posted and the item's
        state stored, as the item's group stores it before the approval: (gh, cfg, run)."""
        cfg = make_config(
            merge={"auto": auto}, review={"checklist": [{"text": "Rule 1", "person": True}]}
        )
        run = {"outcome": outcome, "head": self.HEAD, "status": "success"}
        row = {
            "round": 1,
            "trigger": "implement (autopilot)",
            "checks": "passed",
            "verdict": "approve",
            "url": "https://github.com/acme/app/actions/runs/3",
            **run,
        }
        if decide:
            row["decide"] = ["Rule 1"]
            run["decide"] = [1]
        gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5, head_sha=self.HEAD)
        gh.comment(6, render_run(row, "Done."))
        # The round's result is stored as the engine leaves it: `ready` on the pull request's head,
        # with the attention that a person's approval answers.
        doc = host.created_state(gh, cfg, 5)
        seen = {"changeId": "6", "version": self.HEAD, "conflicts": False}
        seen.update(merged=False, empty=False)
        attention = {
            "reason": "accept",
            "text": "The change passed, and a person decides its accept.",
            "ref": None,
        }
        if outcome == "merge_refused":
            attention = {"reason": "acceptRefused", "text": "The accept was refused.", "ref": None}
        elif outcome == autopilot.PULL_CLOSED:
            attention = {"reason": "reopened", "text": "The pull request was closed.", "ref": None}
        rounds = {**doc["rounds"], "started": 1}
        if decide:
            attention = {
                "reason": "personChecklistItem",
                "text": "A person decides a checklist item.",
                "ref": None,
            }
            rounds["checklist"] = ["not_met"]
        doc = {
            **doc,
            "state": "ready",
            "change": {"id": "6", "version": self.HEAD},
            "observed": seen,
            "rounds": rounds,
            "attention": attention,
            "waits": [],
        }
        assert item_state.write(gh, 5, doc, (None, None))
        return gh, cfg, run

    def answer(self, outcome, auto, commit=None, decide=False, **options):
        gh, cfg, run = self.start(outcome, auto, decide)
        return host.approved(gh, cfg, 5, 6, run, commit, "olivia", **options)

    def test_an_approval_after_a_refusal_or_a_reopen_merges_only_with_merge_auto(self):
        for outcome in ("merge_refused", autopilot.PULL_CLOSED):
            for commit in (None, self.HEAD, self.OTHER):
                with self.subTest(outcome=outcome, commit=commit):
                    self.assertEqual(self.answer(outcome, True, commit), "merge")
                    self.assertEqual(self.answer(outcome, False, commit), "none")

    def test_an_approval_of_a_ready_round_merges_only_on_its_head_and_with_merge_auto(self):
        self.assertEqual(self.answer("ready", True), "merge")
        self.assertEqual(self.answer("ready", True, self.HEAD), "merge")
        self.assertEqual(self.answer("ready", True, self.OTHER), "none")
        self.assertEqual(self.answer("ready", False, self.HEAD), "none")

    def test_an_approval_of_the_items_a_person_decides_accepts_them_on_the_head_only(self):
        self.assertEqual(self.answer("ready", True, self.HEAD, decide=True), "merge")
        self.assertEqual(self.answer("ready", False, self.HEAD, decide=True), "accept")
        self.assertEqual(self.answer("ready", False, None, decide=True), "accept")
        self.assertEqual(self.answer("ready", False, self.OTHER, decide=True), "none")
        self.assertEqual(self.answer("ready", True, self.OTHER, decide=True), "none")

    def test_an_engine_that_refuses_gives_no_answer(self):
        with mock.patch.object(host.program, "call", return_value={"error": "no"}):
            with self.assertRaises(host.Refused):
                self.answer("merge_refused", True)

    def test_the_engine_gets_the_stored_state_and_the_approval_stores_its_answer(self):
        gh, cfg, run = self.start("ready", True)
        before = item_state.read(gh, 5)[1]
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            found = host.approved(gh, cfg, 5, 6, run, None, "olivia", write=True, review=9000)
        self.assertEqual(found, "merge")
        [request] = asked_step(answer)
        self.assertEqual(request["state"], before)
        self.assertEqual(request["event"]["id"], "review-9000")
        self.assertEqual(request["event"]["kind"], "changeApproved")
        stored = item_state.read(gh, 5)[1]
        self.assertEqual(stored["revision"], 2)
        self.assertIn("review-9000", stored["recentEvents"])
        self.assertEqual([action["kind"] for action in stored["pending"]], ["accept"])

    def test_an_approval_with_no_review_is_named_after_the_pull_request_and_its_version(self):
        gh, cfg, run = self.start("ready", True)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            host.approved(gh, cfg, 5, 6, run, self.HEAD, "olivia")
        [request] = asked_step(answer)
        self.assertEqual(request["event"]["id"], f"approval-6-{self.HEAD}")
        self.assertEqual(item_state.read(gh, 5)[1]["revision"], 1)

    def test_an_approval_that_stored_state_took_carries_out_its_answer_without_the_engine(self):
        gh, cfg, run = self.start("ready", True)
        host.approved(gh, cfg, 5, 6, run, None, "olivia", write=True, review=9000)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            found = host.approved(gh, cfg, 5, 6, run, None, "olivia", write=True, review=9000)
        self.assertEqual(found, "merge")
        self.assertEqual(asked_step(answer), [])
        self.assertEqual(item_state.read(gh, 5)[1]["revision"], 2)

    def test_the_accept_that_stored_state_took_accepts_the_items_a_person_decides(self):
        gh, cfg, run = self.start("ready", False, decide=True)
        self.assertEqual(
            host.approved(gh, cfg, 5, 6, run, None, "olivia", write=True, review=9000), "accept"
        )
        stored = item_state.read(gh, 5)[1]
        self.assertEqual(stored["attention"]["reason"], "accept")
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            found = host.approved(gh, cfg, 5, 6, run, None, "olivia", write=True, review=9000)
            # The items are not a person's to decide in a round that has none.
            plain = {**run, "decide": None}
            plain = host.approved(gh, cfg, 5, 6, plain, None, "olivia", review=9000)
        self.assertEqual((found, plain), ("accept", "none"))
        self.assertEqual(asked_step(answer), [])

    def test_an_approval_that_stored_state_took_with_nothing_left_to_carry_out_is_none(self):
        gh, cfg, run = self.start("ready", True)
        doc = item_state.read(gh, 5)[1]
        restate(gh, 5, recentEvents=[*doc["recentEvents"], "review-9000"])
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            found = host.approved(gh, cfg, 5, 6, run, None, "olivia", write=True, review=9000)
        self.assertEqual(found, "none")
        self.assertEqual(asked_step(answer), [])

    def test_an_approval_with_no_configuration_or_no_state_is_refused(self):
        gh, cfg, run = self.start("ready", True)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            with self.assertRaises(host.Refused):
                host.approved(gh, None, 5, 6, run, None, "olivia", review=9000)
            with mock.patch.object(host, "stored", return_value=(None, None)):
                with self.assertRaises(host.Refused):
                    host.approved(gh, cfg, 5, 6, run, None, "olivia", review=9000)
        self.assertEqual(asked_step(answer), [])


class MergeDecideTest(RoundCase):
    """A merge decision that runs in the item's group stores the engine's answer at the next
    revision, and one that does not only previews it (`host.decide`)."""

    HEAD = "c" * 40
    MOVED = "d" * 40
    AT = "2026-11-23T15:01:11Z"
    CFG = make_config(
        merge={"auto": True}, fix={"max_auto_rounds": 2}, conflicts={"auto_resolve": True}
    )
    WAITS = [{"id": "w1.1", "for": "requiredChecks", "until": None, "on": None}]

    def setUp(self):
        super().setUp()
        seed(self.gh, self.CFG, 5)

    def read(self):
        return item_state.read(self.gh, 5)[1]

    def refused(self, kind):
        return {"accepted": False, "refusal": kind, "text": "Refused."}

    def spied(self):
        """A stand-in for `host.step` that calls it and keeps its requests."""
        seen, real = [], host.step

        def spy(state, event, found_policies):
            found = real(state, event, found_policies)
            seen.append((state, event, found))
            return found

        return seen, spy

    def store(self, kind="accept", **fields):
        """The state of item 5 as the engine's answer leaves it before a merge's result: its
        pull request 6 on `HEAD`, with a `kind` action pending (`store_pending`)."""
        return store_pending(self.gh, self.CFG, 5, 6, self.HEAD, kind, **fields)

    def test_a_branch_behind_its_base_stores_its_update_and_the_updates_used(self):
        base = self.store(rounds={"updates": 1})["revision"]
        refusal = self.refused("behind")
        end, state = host.accept_answer(self.gh, self.CFG, 5, 6, refusal, write=True)
        self.assertEqual(end, "update")
        stored = self.read()
        self.assertEqual(stored, state)
        self.assertEqual(stored["revision"], base + 1)
        self.assertEqual([action["kind"] for action in stored["pending"]], ["updateChange"])
        # The update counts once it is done, so the stored count is what was used before it.
        self.assertEqual(stored["rounds"]["updates"], 1)

    def test_a_branch_whose_updates_are_used_up_stores_the_wait_for_a_person(self):
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 2})
        self.store(rounds={"updates": 2})
        end, _ = host.accept_answer(self.gh, cfg, 5, 6, self.refused("behind"), write=True)
        self.assertEqual(end, "person")
        stored = self.read()
        self.assertEqual(
            (stored["state"], stored["attention"]["reason"]), ("ready", "acceptRefused")
        )
        self.assertEqual(stored["rounds"]["updates"], 2)

    def test_a_conflict_stores_the_conflict_rounds_the_engine_counts(self):
        base = self.store(rounds={"conflicts": 1})["revision"]
        end, state = host.accept_answer(
            self.gh, self.CFG, 5, 6, self.refused("conflict"), write=True
        )
        self.assertEqual(end, "fix")
        stored = self.read()
        self.assertEqual(stored, state)
        self.assertEqual(stored["revision"], base + 1)
        # The round under way counts when its agent gives a result, so the count is as it was.
        self.assertEqual(stored["rounds"]["conflicts"], 1)
        self.assertIs(stored["rounds"]["conflictRound"], True)
        self.assertEqual([action["stage"] for action in stored["pending"]], ["fix"])

    def test_a_conflict_with_no_round_left_stores_the_wait_for_a_person(self):
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 1})
        self.store(rounds={"conflicts": 1})
        end, _ = host.accept_answer(self.gh, cfg, 5, 6, self.refused("conflict"), write=True)
        self.assertEqual(end, "person")
        stored = self.read()
        self.assertEqual(
            (stored["state"], stored["attention"]["reason"]), ("ready", "acceptRefused")
        )
        self.assertEqual(stored["rounds"]["conflicts"], 1)

    def test_conflict_rounds_at_the_limit_hand_the_merge_to_a_person(self):
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True, "max_rounds": 2})
        self.store(rounds={"conflicts": 2})
        end, state = host.accept_answer(self.gh, cfg, 5, 6, self.refused("conflict"), write=True)
        self.assertEqual((end, state["state"]), ("person", "ready"))
        self.assertEqual(state["attention"]["reason"], "acceptRefused")
        self.assertEqual(self.read()["rounds"]["conflicts"], 2)

    def test_the_result_names_the_pending_accept_and_a_second_refusal_is_its_own_answer(self):
        cfg = make_config(merge={"auto": True})
        self.store(action_id="a2.1")
        seen, spy = self.spied()
        waiting = self.refused("waitingForChecks")
        with mock.patch.object(host, "step", spy):
            first = host.accept_answer(self.gh, cfg, 5, 6, waiting, at=self.AT, write=True)
            since = self.read()["checksSince"]
            # The sweep's tick asks for another `accept` of the same commit, which GitHub
            # refuses again: its result is not a repeat of the first.
            self.store(action_id="a3.1", checksSince=since)
            second = host.accept_answer(self.gh, cfg, 5, 6, waiting, at=self.AT, write=True)
        self.assertEqual((first[0], second[0]), ("waiting", "waiting"))
        first_event, second_event = [event for _, event, _ in seen]
        self.assertEqual((first_event["action"], second_event["action"]), ("a2.1", "a3.1"))
        self.assertEqual(
            (first_event["id"], second_event["id"]), ("accept-6-a2.1", "accept-6-a3.1")
        )
        self.assertEqual(first_event["changeVersion"], self.HEAD)
        self.assertEqual(self.read()["checksSince"], since)

    def test_a_result_with_no_pending_accept_is_refused_and_stores_nothing(self):
        base = self.store(kind="updateChange")
        before = copy.deepcopy(self.gh.comments(5))
        for answer in (
            lambda: host.accept_answer(
                self.gh, self.CFG, 5, 6, self.refused("conflict"), write=True
            ),
            lambda: host.required_failed(self.gh, self.CFG, 5, 6, None, write=True),
        ):
            with self.assertRaises(host.Refused) as refused:
                answer()
            self.assertIn("no pending accept", str(refused.exception))
        self.assertEqual(self.gh.comments(5), before)
        self.assertEqual(self.read(), base)
        # An item with no state comment has none either, and an update needs its own action.
        self.store()
        with self.assertRaises(host.Refused) as refused:
            host.update_failed(self.gh, self.CFG, 5, 6, "It failed.", write=True)
        self.assertIn("no pending updateChange", str(refused.exception))

    def test_a_head_that_moved_is_stored_before_the_merge_s_result_is_decided_on_it(self):
        base = self.store()["revision"]
        before = [host.head_observed(5, 6, self.MOVED)]
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            end, state = host.accept_answer(
                self.gh,
                self.CFG,
                5,
                6,
                self.refused("headMoved"),
                before=before,
                at=self.AT,
                write=True,
            )
        self.assertEqual(end, "review")
        # The observation comes first and the result is decided on the state after it, in one
        # row, which is stored as a single write. The result names the `accept` that was
        # pending before the observation cancelled it, which the engine ignores.
        [(first, observed, found), (second, result, _)] = seen
        self.assertEqual(first["revision"], base)
        self.assertEqual(observed["kind"], "changeObserved")
        self.assertEqual(second, found["state"])
        self.assertEqual((result["kind"], result["action"]), ("actionFinished", "a2.1"))
        stored = self.read()
        self.assertEqual(stored["revision"], base + 1)
        self.assertEqual(stored["change"]["version"], self.MOVED)
        self.assertIn(observed["id"], stored["recentEvents"])
        self.assertEqual(state["change"]["version"], self.MOVED)

    def test_a_merge_decision_without_write_stores_nothing(self):
        cfg, now = self.CFG, datetime(2026, 11, 23, 15, 0, 0, tzinfo=UTC)
        seen = {"version": self.HEAD, "merged": False, "empty": True}
        accept = {"id": "a2.1", "next": None, "kind": "accept", "by": "engine"}
        update = {"id": "a2.2", "next": None, "kind": "updateChange"}
        both = [
            {**accept, "changeVersion": self.HEAD},
            {**update, "changeVersion": self.HEAD},
        ]
        base = self.store(pending=both, waits=self.WAITS, observed=None)["revision"]
        before = copy.deepcopy(self.gh.comments(5))
        answers = [
            lambda: host.required_failed(self.gh, cfg, 5, 6, None),
            lambda: host.accept_answer(self.gh, cfg, 5, 6, self.refused("behind")),
            lambda: host.accept_answer(
                self.gh,
                cfg,
                5,
                6,
                self.refused("headMoved"),
                before=[host.head_observed(5, 6, self.MOVED)],
            ),
            lambda: host.update_failed(self.gh, cfg, 5, 6, "It failed."),
        ]
        for answer in answers:
            answer()
        self.assertEqual(self.gh.comments(5), before)
        self.assertEqual(self.read()["revision"], base)
        # The merge waits for required checks, with nothing pending.
        base = restate(self.gh, 5, pending=[])["revision"]
        before = copy.deepcopy(self.gh.comments(5))
        host.checks_waited(self.gh, cfg, 5, 6, self.HEAD, now)
        host.refusal_cleared(self.gh, cfg, 5, 6, self.HEAD, True)
        host.change_seen(self.gh, cfg, 5, 6, seen)
        self.assertEqual(self.gh.comments(5), before)
        self.assertEqual(self.read()["revision"], base)

    def test_each_merge_decision_stores_one_answer_at_the_next_revision(self):
        cfg, now = self.CFG, datetime(2026, 11, 23, 15, 0, 0, tzinfo=UTC)
        seen = {"version": self.HEAD, "merged": False, "empty": True}
        answers = {
            "required_failed": (
                "accept",
                lambda: host.required_failed(self.gh, cfg, 5, 6, None, write=True),
            ),
            "checks_waited": (
                "waits",
                lambda: host.checks_waited(self.gh, cfg, 5, 6, self.HEAD, now, write=True),
            ),
            "update_failed": (
                "updateChange",
                lambda: host.update_failed(self.gh, cfg, 5, 6, "It failed.", write=True),
            ),
            "change_seen": (
                None,
                lambda: host.change_seen(self.gh, cfg, 5, 6, seen, write=True),
            ),
        }
        for name, (kind, answer) in answers.items():
            with self.subTest(name):
                self.gh.issue_comments[5] = [
                    c for c in self.gh.comments(5) if not c["body"].startswith("### NexKit state")
                ]
                if kind == "waits":
                    self.store(pending=[], observed=None, waits=self.WAITS)
                elif kind:
                    self.store(kind)
                else:
                    # A pull request whose round is published: its checks on the head are pending.
                    self.store_round(cfg=cfg)
                base = self.read()["revision"]
                answer()
                self.assertEqual(self.read()["revision"], base + 1)

    def test_a_tick_names_the_wait_of_the_document_it_is_decided_on(self):
        self.store()
        self.assertEqual(host.wait_id(self.read(), "requiredChecks"), "w1.1")
        refusal = self.refused("waitingForChecks")
        host.accept_answer(self.gh, self.CFG, 5, 6, refusal, at=self.AT, write=True)
        waiting = self.read()
        named = host.wait_id(waiting, "requiredChecks")
        self.assertTrue(named and named != "w1.1")
        self.assertEqual(host.wait_id(waiting, "baseFailure"), "w1.1")
        event = host._event("tick", 5, self.AT, "merge-6-x", wait="w1.1")
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            host.decide(self.gh, self.CFG, 5, event, pull=6, wait="requiredChecks")
            host.decide(self.gh, self.CFG, 5, event, pull=6)
        # With `wait`, the tick names the stored document's wait, and without it, its own.
        [(_, with_wait, _), (_, without, _)] = seen
        self.assertEqual(with_wait["wait"], named)
        self.assertEqual(without["wait"], "w1.1")


class ChecksWaitedTest(RoundCase):
    """A sweep's tick of a merge that waits for required checks: the six hours are the
    engine's, counted from the stored `checksSince`."""

    HEAD = "c" * 40
    SINCE = datetime(2026, 11, 23, 15, 0, 0, tzinfo=UTC)

    def cfg(self, resolve=False):
        return make_config(merge={"auto": True}, conflicts={"auto_resolve": resolve})

    def waited(self, hours, **fields):
        merging(self.gh, self.cfg(), since=self.SINCE, **fields)
        return host.checks_waited(self.gh, self.cfg(), 5, 6, self.HEAD, self.SINCE + hours)

    def test_the_merge_is_tried_again_for_six_hours_and_then_a_person_looks(self):
        self.assertEqual(self.waited(timedelta(hours=1)), "merge")
        self.gh.issue_comments[5] = []
        self.assertEqual(self.waited(timedelta(hours=6)), "merge")
        self.gh.issue_comments[5] = []
        self.assertEqual(self.waited(timedelta(hours=6, seconds=1)), "waits")

    def test_a_branch_behind_its_base_keeps_its_merge_when_conflicts_are_resolved(self):
        late = self.SINCE + timedelta(hours=7)
        for resolve, expected in ((True, "merge"), (False, "waits")):
            with self.subTest(resolve=resolve):
                self.gh.issue_comments[5] = []
                cfg = self.cfg(resolve)
                stored = merging(self.gh, cfg, since=self.SINCE)
                # The stored state does not see the branch as behind.
                self.assertIsNone(stored["observed"])
                with mock.patch.object(host, "step", wraps=host.step) as step:
                    end = host.checks_waited(self.gh, cfg, 5, 6, self.HEAD, late, behind=True)
                self.assertEqual(end, expected)
                [observed, tick] = [call.args[1] for call in step.call_args_list]
                self.assertEqual((observed["kind"], observed["behind"]), ("changeObserved", True))
                self.assertEqual(tick["kind"], "tick")
                self.assertTrue(step.call_args.args[0]["observed"]["behind"] or not resolve)
        self.gh.issue_comments[5] = []
        merging(self.gh, self.cfg(True), since=self.SINCE)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            host.checks_waited(self.gh, self.cfg(True), 5, 6, self.HEAD, late)
        self.assertEqual([call.args[1]["kind"] for call in step.call_args_list], ["tick"])
        self.assertNotIn("behind", step.call_args.args[0]["observed"] or {})

    def test_the_start_of_the_wait_is_the_stored_one(self):
        # Within six hours of the stored start, whatever a round's comment says.
        self.assertEqual(self.waited(timedelta(hours=5, minutes=59)), "merge")
        self.gh.issue_comments[5] = []
        # With no start stored the merge is tried, and the engine stores none for a tick.
        merging(self.gh, self.cfg())
        now = self.SINCE + timedelta(days=2)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            end = host.checks_waited(self.gh, self.cfg(), 5, 6, self.HEAD, now)
        self.assertEqual(end, "merge")
        self.assertNotIn("checksSince", step.call_args.args[0])

    def test_a_merge_left_to_a_person_waits_on_every_later_sweep(self):
        cfg = self.cfg()
        late = self.SINCE + timedelta(hours=7)
        merging(self.gh, cfg, since=self.SINCE)
        self.assertEqual(
            host.checks_waited(self.gh, cfg, 5, 6, self.HEAD, late, write=True), "waits"
        )
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual(
            (stored["state"], stored["attention"]["reason"]), ("ready", "acceptRefused")
        )
        for sweep in (1, 2):
            later = late + timedelta(minutes=30 * sweep)
            end = host.checks_waited(self.gh, cfg, 5, 6, self.HEAD, later, write=True)
            self.assertEqual(end, "waits")
        self.assertEqual(item_state.read(self.gh, 5)[1]["state"], "ready")

    def test_a_tick_is_decided_with_no_attention_to_wait_for(self):
        # A merge whose stored state is ready for a person without `acceptRefused` is not waited
        # for: the engine's answer is refused.
        cfg = self.cfg()
        refused_merge(self.gh, cfg, attention={"reason": "accept", "text": "x", "ref": None})
        with self.assertRaises(host.Refused):
            host.checks_waited(self.gh, cfg, 5, 6, self.HEAD, self.SINCE)

    def test_each_sweep_s_tick_is_new_to_the_engine_after_a_write_between_them(self):
        cfg = self.cfg()
        merging(self.gh, cfg, since=self.SINCE)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            first = host.checks_waited(self.gh, cfg, 5, 6, self.HEAD, self.SINCE, write=True)
            # The merge GitHub refused again for checks that wait stores the wait that the next
            # sweep's tick names.
            refusal = {"accepted": False, "refusal": "waitingForChecks", "text": "Wait."}
            at = autopilot.iso(self.SINCE)
            end, _ = host.accept_answer(self.gh, cfg, 5, 6, refusal, at=at, write=True)
            second = host.checks_waited(self.gh, cfg, 5, 6, self.HEAD, self.SINCE, write=True)
        self.assertEqual((first, end, second), ("merge", "waiting", "merge"))
        ticks = [
            call.args[1]["id"] for call in step.call_args_list if call.args[1]["kind"] == "tick"
        ]
        self.assertEqual(len(ticks), 2)
        self.assertEqual(len(set(ticks)), 2)
        self.assertTrue(all(name.startswith(f"merge-6-{self.HEAD}-r") for name in ticks))

    def test_a_tick_the_engine_refuses_is_refused(self):
        merging(self.gh, self.cfg(), since=self.SINCE)
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            with self.assertRaises(host.Refused):
                host.checks_waited(self.gh, self.cfg(), 5, 6, self.HEAD, self.SINCE)


class RefusalClearedTest(RoundCase):
    """A sweep's look at a merge that GitHub refused: the engine accepts it again only for a
    head that GitHub would accept now and did not refuse while it would, which the stored
    state holds as `refusedAcceptable`."""

    HEAD = "c" * 40

    def cleared(self, acceptable, refused_clean=False, auto=True):
        cfg = make_config(merge={"auto": auto})
        fields = {"refusedAcceptable": self.HEAD} if refused_clean else {}
        refused_merge(self.gh, cfg, **fields)
        return host.refusal_cleared(self.gh, cfg, 5, 6, self.HEAD, acceptable)

    def test_an_acceptable_head_is_merged_whatever_merge_auto_says(self):
        for auto in (True, False):
            with self.subTest(auto=auto):
                self.gh.issue_comments[5] = []
                self.assertEqual(self.cleared(True, auto=auto), "merge")

    def test_a_head_that_would_not_be_accepted_waits(self):
        self.assertEqual(self.cleared(False), "waits")

    def test_a_head_refused_while_acceptable_is_not_tried_again(self):
        self.assertEqual(self.cleared(True, refused_clean=True), "waits")

    def test_the_stored_state_alone_says_which_head_was_refused_while_acceptable(self):
        cfg = make_config(merge={"auto": True})
        refused_merge(self.gh, cfg, refusedAcceptable="d" * 40)
        self.assertEqual(host.refusal_cleared(self.gh, cfg, 5, 6, self.HEAD, True), "merge")

    def test_each_sweep_s_observation_is_new_to_the_engine_after_a_write_between_them(self):
        cfg = make_config(merge={"auto": True})
        refused_merge(self.gh, cfg)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            first = host.refusal_cleared(self.gh, cfg, 5, 6, self.HEAD, True, write=True)
            # GitHub refused the merge again, which leaves it to a person once more.
            text = "The accept was refused."
            attention = {"reason": "acceptRefused", "text": text, "ref": None}
            restate(self.gh, 5, state="ready", pending=[], attention=attention)
            second = host.refusal_cleared(self.gh, cfg, 5, 6, self.HEAD, True, write=True)
        self.assertEqual((first, second), ("merge", "merge"))
        names = [call.args[1]["id"] for call in step.call_args_list]
        self.assertEqual(len(set(names)), len(names))

    def test_an_answer_the_engine_refuses_is_refused(self):
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            with self.assertRaises(host.Refused):
                self.cleared(True)


class RoundEndTest(RoundCase):
    """`report` sends every round's checks and review to the engine: a person's own pull
    request, a review that paused, failed or stopped on a transient error, and a round whose
    change conflicts,
    and keeps the checks the engine finds repeated for the next automatic fix round."""

    def answers(self, **kw):
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            outcome = self.run_report(**kw)
        return outcome, round_requests(answer)

    def fix(self, **kw):
        return decision("fix", pr=6, target=6, head=HEAD, **kw)

    def test_a_person_s_own_pull_request_is_a_review_only_item(self):
        self.gh.add_pull(7, 0, head_sha=HEAD, branch="feature/x")
        # The person's pull request is its own item, stored with its change.
        round_stored(self.gh, make_config(), 7, pull=7)
        self.candidate(checks_pass=False)
        d = decision("review", issue=7, pr=7, target=7, head=HEAD, person=True)
        outcome, calls = self.answers(d=d, published=False, start=True)
        self.assertEqual(outcome["outcome"], "person_reviewed")
        self.assertEqual([c["state"]["itemKind"] for c in calls], ["reviewOnly"] * 2)
        self.assertEqual(self.gh.dispatches, [])

    def test_a_paused_review_waits_for_the_reset_the_host_gives_or_for_a_person(self):
        for resume, reset in ((True, "2026-10-11T04:40:00Z"), (False, None)):
            with self.subTest(resume=resume):
                self.candidate(review=LIMIT, output=FIX_OUTPUT)
                cfg = make_config(usage_limit={"resume": resume})
                # Each round starts its own run, as a person's command does.
                self.reopened(cfg, self.fix())
                outcome, calls = self.answers(d=self.fix(), cfg=cfg)
                self.assertEqual(outcome["outcome"], "paused")
                self.assertEqual(calls[-1]["event"]["result"]["limit"]["reset"], reset)

    def test_a_failed_review_waits_for_a_person(self):
        self.candidate(review={"status": "error", "error": "Review crashed", "tokens": TOKENS})
        outcome, calls = self.answers(d=self.fix())
        self.assertEqual(outcome["outcome"], "review_failed")
        self.assertEqual(calls[-1]["event"]["result"]["error"], "Review crashed")
        self.assertFalse(calls[-1]["event"]["result"]["transient"])

    TRANSIENT = {"status": "error", "error": "Overloaded", "transient": True}
    WAITS = make_config(retry={"wait_minutes": [0, 15]})

    def stopped(self, retry, cfg=None, **kw):
        self.candidate(review={**self.TRANSIENT, "tokens": TOKENS})
        d = self.fix(retry=retry)
        self.answered = []

        def answer(name, request):
            self.answered.append(ANSWER(name, request))
            return self.answered[-1]

        with mock.patch.object(host.program, "call", side_effect=answer) as engine_answer:
            outcome = self.run_report(d=d, cfg=cfg or self.WAITS)
        return outcome, round_requests(engine_answer)

    def test_a_review_that_stopped_on_a_transient_error_runs_again_as_the_engine_answers(self):
        now = datetime.now(UTC)
        outcome, calls = self.stopped(0)
        self.assertEqual(outcome["outcome"], "retry")
        [dispatch] = self.gh.dispatches
        self.assertEqual(dispatch["inputs"]["command"], "review")
        self.assertEqual(dispatch["inputs"]["auto"], "retry")
        request = calls[-1]
        self.assertEqual(request["event"]["kind"], "actionFinished")
        result = request["event"]["result"]
        self.assertTrue(result["transient"])
        self.assertEqual(result["error"], "Overloaded")
        self.assertNotIn("transient", request["state"].get("again") or {})
        self.assertEqual(request["event"]["action"], request["state"]["pending"][0]["id"])
        self.assertEqual(request["state"]["pending"][0]["stage"], "review")
        # The checks and then the review: nothing is decided by the host.
        self.assertEqual(len(calls), 2)

        self.gh.dispatches.clear()
        outcome, calls = self.stopped(1)
        self.assertEqual(calls[-1]["state"]["again"], {"transient": 1})
        self.assertEqual(outcome["outcome"], "retry_waiting")
        # What starts it later is `maintain`'s run that waits for the time, not the review.
        self.assertEqual([d["inputs"]["command"] for d in self.gh.dispatches], ["resume"])
        [wait] = [a for a in self.answered[-1]["actions"] if a["kind"] == "wait"]
        self.assertEqual(outcome["resume_at"], wait["until"])
        at = datetime.strptime(wait["until"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        self.assertLess(abs(at - now - timedelta(minutes=15)), timedelta(minutes=1))

    def test_a_review_that_stopped_after_the_last_wait_goes_to_a_person(self):
        # The two runs again that the config gives, the second after its wait, count in the stored
        # state, as the stops that came before.
        for before in (0, 1):
            self.stopped(before)
        play_resume(self.gh, self.WAITS, datetime.now(UTC) + timedelta(hours=1))
        self.gh.dispatches.clear()
        outcome, calls = self.stopped(2)
        self.assertEqual(calls[-1]["state"]["again"], {"transient": 2})
        self.assertEqual(outcome["outcome"], "retry_failed")
        self.assertEqual(self.gh.dispatches, [])
        self.assertNotIn("resume", outcome)
        self.assertIsNotNone(outcome["attention"])

    def test_a_review_that_ended_without_a_result_is_a_transient_stop_too(self):
        self.candidate(review=self.TRANSIENT)
        (self.artifacts / "nexkit-review" / "result.json").unlink()
        with mock.patch.object(host.program, "call", side_effect=ANSWER) as answer:
            outcome = self.run_report(d=self.fix(), cfg=ONCE)
        self.assertEqual(outcome["outcome"], "retry")
        self.assertTrue(answer.call_args.args[1]["event"]["result"]["transient"])

    def test_a_review_the_engine_refuses_to_run_again_waits_for_a_person(self):
        self.candidate(review={**self.TRANSIENT, "tokens": TOKENS})
        with mock.patch.object(host, "_transient_answer", side_effect=host.Refused("No.")):
            outcome = self.run_report(d=self.fix(), cfg=ONCE)
        self.assertEqual(self.gh.dispatches, [])
        self.assertIn("refused", outcome["attention"])
        self.assertNotIn(outcome["outcome"], ("retry", "retry_waiting", "retry_failed"))

    def test_a_review_runs_again_only_after_its_comment_holds_the_run(self):
        self.candidate(review={**self.TRANSIENT, "tokens": TOKENS})
        seen = saved_before_dispatch(self.gh, 6)
        self.assertEqual(self.run_report(d=self.fix(), cfg=ONCE)["outcome"], "retry")
        [(inputs, recorded)] = seen
        self.assertEqual((inputs["command"], inputs["auto"]), ("review", "retry"))
        self.assertTrue(recorded)

    def test_a_review_whose_run_again_could_not_start_keeps_it_for_a_sweep(self):
        self.candidate(review={**self.TRANSIENT, "tokens": TOKENS})
        with mock.patch.object(self.gh, "dispatch", side_effect=GitHubError(500, "no")):
            outcome = self.run_report(d=self.fix(), cfg=ONCE)
        # Nobody is asked: the round's comment holds the run, and a sweep sends it again.
        self.assertEqual(outcome["outcome"], "retry")
        self.assertIsNone(outcome["attention"])
        self.assertEqual(self.gh.dispatches, [])
        [row] = self.gh.run_comments(6)
        self.assertEqual(row["run"]["next"]["command"], "review")
        self.assertEqual(row["run"]["next"]["auto"], "retry")
        self.assertNotIn("attention", row["run"])

    def test_a_refused_review_end_asks_a_person_why(self):
        self.candidate(review=LIMIT)
        with mock.patch.object(host, "_review_end", side_effect=host.Refused("No.")):
            outcome = self.run_report(d=self.fix())
        self.assertIn("refused", outcome["attention"])

    def test_checks_that_failed_the_same_way_after_a_fix_round_are_kept_for_diagnosis(self):
        auto = self.fix(auto=True, autopilot="true")
        # The round before failed the checks, and its end stored them as the checks that the
        # next automatic fix round is asked to fix.
        self.candidate(checks_pass=False, output=FIX_OUTPUT)
        self.run_report(d=auto)
        _, found = read_state(self.gh.comments(6))
        self.assertNotIn("repeated", found["feedback"])
        self.assertEqual(
            [a["kind"] for a in item_state.read(self.gh, 5)[1]["pending"]], ["runAgent"]
        )
        # The fix round's checks fail the same way.
        self.candidate(checks_pass=False, output=FIX_OUTPUT)
        self.run_report(d=auto)
        _, found = read_state(self.gh.comments(6))
        self.assertEqual(found["feedback"]["repeated"], ["test"])
        self.assertIn("run_id", found["feedback"])
        # A review round's checks are no fix round's, so they keep the checks that failed the
        # same way before.
        event = {**comment_event(6, "/nexkit review"), "issue": {"number": 6, "pull_request": {}}}
        found = route(self.gh, "issue_comment", event, cfg=make_config())
        self.assertEqual(found["action"], "review")
        self.candidate(checks_pass=False)
        review = decision("review", pr=6, target=6, head=HEAD)
        self.run_report(d=review, start=True)
        # The review round's end was decided: the failing checks started the next automatic fix,
        # which is counted when it ends.
        rounds = item_state.read(self.gh, 5)[1]["rounds"]
        self.assertEqual((rounds["counted"], rounds.get("toCount")), (1, True))
        _, found = read_state(self.gh.comments(6))
        self.assertEqual(found["feedback"]["repeated"], ["test"])


class ManyChecksTest(RoundCase):
    """The checks that repeat are found however many checks a pull request runs, and a
    diagnosis round looks into the first ten, which the protocol's `DIAGNOSES` sets."""

    def checks(self, failing, count=40):
        return [
            {
                "name": f"c{n:03}",
                "run": f"make c{n}",
                "exit_code": 1 if n in failing else 0,
                "passed": n not in failing,
                "output": f"FAIL test_{chr(97 + n % 26)}{chr(97 + n // 26)}"
                if n in failing
                else "",
            }
            for n in range(count)
        ]

    def play(self, failing, d, count):
        self.write("nexkit-agent", "result.json", {"status": "done", "output": FIX_OUTPUT})
        self.write("nexkit-checks", "checks.json", self.checks(failing, count))
        self.write("nexkit-review", "result.json", review_result())
        self.run_report(d=d)

    def round_with(self, before, after, d, count=40):
        """The round before failed the checks `before`, which the stored state of its end holds;
        then the fix round `d` ends with `after` failing. The pull request's first state is
        stored by the run of the round before, as GitHub does."""
        self.play(before, self.fix(auto=True), count)
        self.play(after, d, count)
        return read_state(self.gh.comments(6))[1]["feedback"].get("repeated")

    def fix(self, **kw):
        return decision("fix", pr=6, target=6, head=HEAD, **kw)

    def test_checks_past_the_thirtieth_that_fail_the_same_way_are_found(self):
        repeated = self.round_with(range(40), (32, 33, 34, 35), self.fix(auto=True))
        self.assertEqual(repeated, ["c032", "c033", "c034", "c035"])
        event = {"inputs": {"command": "fix", "number": "6", "note": "", "auto": "true"}}
        found = route(self.gh, "workflow_dispatch", event, event["inputs"], cfg=make_config())
        self.assertEqual(found["diagnose"], ["c032", "c033", "c034", "c035"])

    def test_a_diagnosis_round_looks_into_the_first_ten_of_more(self):
        repeated = self.round_with(range(40), range(5, 40), self.fix(auto=True))
        self.assertEqual(repeated, [f"c{n:03}" for n in range(5, 40)])
        event = {"inputs": {"command": "fix", "number": "6", "note": "", "auto": "true"}}
        found = route(self.gh, "workflow_dispatch", event, event["inputs"], cfg=make_config())
        self.assertEqual(found["diagnose"], [f"c{n:03}" for n in range(5, 15)])

    def test_a_person_s_fix_round_s_checks_compare_too(self):
        repeated = self.round_with((3,), (3,), self.fix())
        self.assertEqual(repeated, ["c003"])

    def route_diagnoses(self):
        event = {"inputs": {"command": "fix", "number": "6", "note": "", "auto": "true"}}
        return route(self.gh, "workflow_dispatch", event, event["inputs"], cfg=make_config()).get(
            "diagnose"
        )

    def test_a_check_past_the_300th_failing_result_is_not_compared(self):
        # The state compares with the first 300 failing results, so c305 is not compared.
        repeated = self.round_with(range(320), (305,), self.fix(auto=True), count=320)
        self.assertFalse(repeated)
        self.assertFalse(self.route_diagnoses())

    def test_at_most_150_repeated_checks_are_kept(self):
        repeated = self.round_with(range(320), range(320), self.fix(auto=True), count=320)
        self.assertEqual(repeated, [f"c{n:03}" for n in range(MOST["repeated"])])
        self.assertEqual(self.route_diagnoses(), [f"c{n:03}" for n in range(10)])

    def test_the_configuration_names_the_bounds(self):
        text = (ROOT / "docs" / "checks.md").read_text(encoding="utf-8")
        text = text.split("\n## Checks\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn(f"{MOST['failing']} failing", text)
        self.assertIn(f"{MOST['repeated']} checks", text)


class ConflictingTest(RoundCase):
    """A round whose change conflicts with its base branch, and a hold on its conflict
    round, follow the engine."""

    def conflicting(self, cfg, used=0):
        self.write("nexkit-agent", "result.json", {"status": "done", "tokens": TOKENS})
        result = {"published": True, "pr": 6, "head": HEAD, "conflicts": ["a.py"]}
        needs = {"publish": {"outputs": {"result": json.dumps(result)}}}
        conflicting_round(self.gh, cfg, used)
        d = decision("fix", pr=6, target=6, head="b" * 40)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            with contextlib.redirect_stdout(io.StringIO()):
                found = report(
                    self.gh,
                    d,
                    cfg,
                    needs,
                    self.artifacts,
                    workflow_ref=WORKFLOW,
                    default_branch="main",
                )
        return found, [call.args[1] for call in answer.call_args_list]

    def test_the_engine_starts_the_conflict_round_or_leaves_it_to_a_person(self):
        cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 2})
        # The conflict rounds used are the stored `rounds.conflicts` of the round's state.
        for used, want in ((1, "round"), (2, "used_up")):
            conflicting_round(self.gh, cfg, used)
            args = (self.gh, cfg, decision("fix", head="b"), 6, HEAD, None)
            self.assertEqual(host.conflicting(*args), want)

    def test_a_report_after_the_conflict_rounds_are_used_up_starts_none(self):
        cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 2})
        found, calls = self.conflicting(cfg, used=2)
        self.assertEqual(found["outcome"], "conflicting")
        self.assertEqual(calls[-1]["state"]["rounds"]["conflicts"], 2)
        self.assertNotIn("fix", [x["inputs"]["command"] for x in self.gh.dispatches])

    def test_a_refused_conflict_asks_a_person_why(self):
        cfg = make_config(conflicts={"auto_resolve": True})
        with mock.patch.object(host, "conflicting", side_effect=host.Refused("No.")):
            found, _ = self.conflicting(cfg)
        self.assertEqual(found["outcome"], "needs_human")
        self.assertIn("refused", found["attention"])

    HOLD = {"enabled": True, "labels": {"on-hold": {"hold": True}}}

    def held_conflict(self, used):
        """A pull request whose conflict round a label held back, after `used` conflict rounds,
        as a run of the item's group stored it, once the label is gone: `hold` on the round's
        state, which is `checking` with no action pending."""
        gh = FakeGitHub()
        gh.add_issue(5, milestone=1)
        gh.add_milestone(1)
        gh.add_pull(6, 5, head_sha=HEAD)
        gh.issues[5]["labels"] = [{"name": "on-hold"}]
        self.assertTrue(seed(gh, make_config(autopilot=self.HOLD), 5)[1]["hold"])
        rounds = {"started": used + 1, "conflicts": used}
        store_fields(
            gh,
            5,
            state="checking",
            change={"id": "6", "version": HEAD},
            pending=[],
            waits=[],
            rounds=rounds,
        )
        gh.issues[5]["labels"] = []
        return gh

    def test_a_held_conflict_round_released_follows_the_engine(self):
        cfg = make_config(conflicts={"auto_resolve": True, "max_rounds": 2}, autopilot=self.HOLD)
        run = {"head": HEAD, "held_back": "conflicts"}
        released = host.conflicts_released
        # The conflict rounds used are the stored `rounds.conflicts` of the held round.
        gh = self.held_conflict(1)
        self.assertEqual(released(gh, cfg, 5, 6, run, HEAD, True), "round")
        gh = self.held_conflict(2)
        self.assertEqual(released(gh, cfg, 5, 6, run, HEAD, True), "waits")
        self.assertEqual(released(gh, cfg, 5, 6, run, HEAD, False), "review")
        # A head that moved is checked, and the round after it finds any conflict.
        gh = self.held_conflict(0)
        self.assertEqual(released(gh, cfg, 5, 6, run, "d" * 40, True), "review")
        off = make_config(conflicts={"auto_resolve": False}, autopilot=self.HOLD)
        gh = self.held_conflict(0)
        self.assertEqual(released(gh, off, 5, 6, run, HEAD, True), "waits")


class DiagnosisTest(HostCase):
    """The fix round that `route` starts diagnoses what the engine names."""

    def test_only_an_automatic_round_diagnoses_the_repeated_failures(self):
        # It reads nothing from GitHub and asks the engine nothing.
        with mock.patch.object(host, "step", side_effect=AssertionError("asked the engine")):
            self.assertEqual(host.diagnosis(True, ["test"]), ["test"])
            self.assertEqual(host.diagnosis(False, ["test"]), [])
            self.assertEqual(host.diagnosis(True, []), [])
            self.assertEqual(host.diagnosis(True, None), [])
            # As many as the engine diagnoses at most.
            names = [f"check-{n}" for n in range(12)]
            self.assertEqual(host.diagnosis(True, names), names[:10])

    def test_route_takes_the_diagnosis_from_the_engine(self):
        self.issue(5)
        self.gh.add_pull(6, 5, head_sha="c" * 40)
        opened(self.gh, 6, "c" * 40)
        state = {**empty_state(5), "feedback": {"head": "c" * 40, "repeated": ["test"]}}
        self.gh.comment(6, render_state(state))
        found, fixes = {}, {}
        for auto in ("true", "conflicts", "false"):
            # Each command starts from the same round of the open pull request, with the checks
            # that repeat: the engine's fix run takes its diagnosis from them. A command stores
            # the engine's answer, which would leave the next one a pending action, so the item's
            # state is stored again first.
            self.gh.issue_comments[5] = []
            round_stored(
                self.gh,
                self.cfg,
                5,
                head="c" * 40,
                state="ready",
                pending=[],
                attention=ACCEPT_ATTENTION,
                rounds={"repeated": ["test"]},
            )
            event = {"inputs": {"command": "fix", "number": "6", "note": "", "auto": auto}}
            replies = []

            def record(*args, replies=replies):
                replies.append(ANSWER(*args))
                return replies[-1]

            with mock.patch.object(host.program, "call", side_effect=record) as answer:
                found[auto] = route(
                    self.gh, "workflow_dispatch", event, event["inputs"], cfg=self.cfg
                )
            fixes[auto] = [
                action
                for reply in replies
                for action in reply["actions"]
                if action["kind"] == "runAgent" and action.get("stage") == "fix"
            ]
            # The command is the engine's to start, and the engine is asked once: the round that
            # an automatic dispatch starts names the checks it diagnoses, so no event follows. A
            # person's round and a conflict round diagnose nothing. A conflict round is first
            # counted from the observation that the head conflicts.
            kinds = [call.args[1]["event"]["kind"] for call in answer.call_args_list]
            self.assertEqual(len(kinds), 1, kinds)
            self.assertEqual(kinds, ["changeObserved" if auto == "conflicts" else "requested"])
        self.assertEqual(found["true"]["diagnose"], ["test"])
        # It is the list of the fix run that the engine started.
        [fix] = fixes["true"]
        self.assertEqual(found["true"]["diagnose"], fix["diagnose"])
        self.assertNotIn("diagnose", found["conflicts"])
        self.assertNotIn("diagnose", found["false"])


class TimedOutChecksTest(TestCase):
    """The signature the host sends the engine for a check that NexKit stopped."""

    def test_a_check_that_ran_out_of_time_has_that_as_its_signature_not_a_line_of_its_output(self):
        slow = {
            "name": "integration-1",
            "passed": False,
            "exit_code": 124,
            "output": "Build succeeded.\n    0 Error(s)\n[NexKit stopped the command]",
            "timed_out_minutes": 30,
        }
        by_itself = {key: value for key, value in slow.items() if key != "timed_out_minutes"}
        found = {c["name"]: c["signature"] for c in host._checks([slow])}
        self.assertEqual(found, {"integration-1": "timed out after 30 minutes"})
        # A check that exits with 124 by itself is signed by its output, which names no error.
        [other] = host._checks([by_itself])
        self.assertEqual(other["signature"], "[NexKit stopped the command]")
        # The same check in two rounds has the same signature, which the engine diagnoses.
        self.assertEqual(host._checks([slow]), host._checks([{**slow, "seconds": 9}]))


class RoundPublishedTest(HostCase):
    """The end of an implement or fix round reaches the stored state before its checks do
    (`host.round_published`), only while that state waits for the round's agent."""

    NEW = "e" * 40
    RED = [{"name": "test", "passed": False, "output": "AssertionError"}]
    REVIEW = ("done", {"verdict": "approve", "criteria": [], "findings": []})
    OUTPUT = {"status": "done", "summary": "Fixed.", "checks_run": []}

    def setUp(self):
        super().setUp()
        self.cfg = make_config(fix={"max_auto_rounds": 3}, conflicts={"auto_resolve": True})
        self.issue(5)
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.found = {"action": "fix", "issue": 5, "pr": 6, "target": 6, "head": HEAD}

    def read(self):
        return item_state.read(self.gh, 5)

    def publish(self, head, conflicts=False, found=None, agent=None):
        agent = {"status": "done", "output": self.OUTPUT} if agent is None else agent
        args = (self.gh, self.cfg, found or self.found, 6, head, agent, None, conflicts)
        return host.round_published(*args)

    def fail_the_checks(self):
        """The round's checks fail, which stores an automatic fix round with its agent pending."""
        args = (self.gh, self.cfg, self.found, 6, HEAD, self.RED, self.REVIEW)
        self.assertEqual(host.round_ended(*args, write=True)[0], "auto_fix")
        doc = self.read()[1]
        self.assertEqual(doc["state"], "fixing")
        self.assertEqual(runs_of(doc), ["fix"])

    def test_a_round_without_a_checked_result_or_a_state_sends_nothing(self):
        # No state comment: the created state is only in memory, and the engine is asked only
        # for that, which the publish sends nothing for.
        with mock.patch.object(host, "step", wraps=host.step) as step:
            self.assertFalse(self.publish(HEAD))
        self.assertEqual([call.args[1]["kind"] for call in step.call_args_list], ["created"])
        self.assertIsNone(self.read()[1])
        round_stored(self.gh, self.cfg, 5)
        with mock.patch.object(host, "step", side_effect=AssertionError("step was called")):
            for agent in (None, {"status": "done"}, {"status": "done", "output": "text"}):
                self.assertFalse(self.publish(HEAD, agent=agent or {}))
            self.assertFalse(host.round_published(self.gh, None, self.found, 6, HEAD, {}, None, 0))
            review = {**self.found, "action": "review"}
            self.assertFalse(self.publish(HEAD, found=review))
        self.assertEqual(self.read()[1]["revision"], 1)

    def test_a_fix_round_stores_its_results_in_one_write_and_a_call_after_it_sends_none(self):
        round_stored(self.gh, self.cfg, 5)
        self.fail_the_checks()
        before = self.read()[1]
        self.assertTrue(self.publish(self.NEW))
        doc = self.read()[1]
        self.assertEqual(doc["revision"], before["revision"] + 1)
        self.assertEqual(doc["state"], "checking")
        self.assertEqual(doc["change"], {"id": "6", "version": self.NEW})
        self.assertEqual([a["kind"] for a in doc["pending"]], ["runChecks"])
        self.assertEqual(doc["pending"][0]["changeVersion"], self.NEW)
        self.assertEqual(doc["rounds"]["fixed"], self.NEW)
        self.assertNotIn("recheck", doc["rounds"])
        # The report after the publish job: the round waits for its checks on the head that the
        # engine gave an id, so it is found stored and nothing is sent.
        with mock.patch.object(host, "step", side_effect=AssertionError("step was called")):
            self.assertTrue(self.publish(self.NEW))
            # A conflicting commit is never found stored: `conflicting` sends its result.
            self.assertFalse(self.publish(self.NEW, conflicts=True))
            # Nor is a round whose checks wait on another head.
            self.assertFalse(self.publish("f" * 40))
        self.assertEqual(self.read()[1], doc)

    def test_a_fix_round_that_changed_nothing_stores_the_head_it_checks_again(self):
        round_stored(self.gh, self.cfg, 5)
        self.fail_the_checks()
        self.assertTrue(self.publish(HEAD))
        rounds = self.read()[1]["rounds"]
        self.assertEqual((rounds["recheck"], rounds["fixed"]), (HEAD, HEAD))

    def test_a_conflicting_commit_stores_only_the_agent_result_and_conflicting_the_publish(self):
        round_stored(self.gh, self.cfg, 5)
        self.fail_the_checks()
        before = self.read()[1]
        self.assertFalse(self.publish(self.NEW, conflicts=True))
        doc = self.read()[1]
        self.assertEqual(doc["revision"], before["revision"] + 1)
        self.assertEqual([a["kind"] for a in doc["pending"]], ["publish"])
        self.assertEqual(doc["pending"][0]["stage"], "fix")
        self.assertFalse(any(name.startswith("publish-") for name in doc["recentEvents"]))
        # `conflicting` then sends the publish result, which the stored state still waits for.
        args = (self.gh, self.cfg, self.found, 6, self.NEW, None)
        self.assertEqual(host.conflicting(*args, write=True), "round")
        seen = self.read()[1]["recentEvents"]
        self.assertTrue(any(name.startswith("publish-6-") for name in seen))


class ConflictingStoredTest(HostCase):
    """A round whose commit conflicts is decided on the stored state alone
    (`host.conflicting`): the `publish` that the round's report left pending, or the conflict as
    an observation when none is pending, a hold label first, and the conflict rounds used are the
    stored `rounds.conflicts`."""

    HOLD = {"enabled": True, "scope": None, "labels": {"on-hold": {"hold": True}}}

    def setUp(self):
        super().setUp()
        self.cfg = make_config(
            fix={"max_auto_rounds": 3},
            conflicts={"auto_resolve": True, "max_rounds": 2},
            autopilot=self.HOLD,
        )
        self.issue(5)
        self.gh.add_pull(6, 5, head_sha=HEAD)

    def read(self):
        return item_state.read(self.gh, 5)

    def conflicting(self, held=None, **options):
        args = (self.gh, self.cfg, decision("fix", head="b"), 6, HEAD, held)
        return host.conflicting(*args, **options)

    def test_a_hold_label_keeps_the_conflict_round_back_and_the_stored_conflicts_as_they_are(self):
        for used in (0, 1, 2):
            with self.subTest(conflicts=used):
                conflicting_round(self.gh, self.cfg, used)
                self.assertEqual(self.conflicting(held="on-hold", write=True), "held")
                doc = self.read()[1]
                self.assertEqual(doc["rounds"]["conflicts"], used)
                found = (doc["hold"], doc["state"], doc["pending"])
                self.assertEqual(found, (True, "checking", []))

    def test_a_conflict_is_used_up_at_the_limit_and_a_round_starts_below_it(self):
        conflicting_round(self.gh, self.cfg, 2)
        self.assertEqual(self.conflicting(write=True), "used_up")
        self.assertEqual(self.read()[1]["rounds"]["conflicts"], 2)
        conflicting_round(self.gh, self.cfg, 1)
        seen, real = [], host.step

        def spy(state, event, found_policies):
            found = real(state, event, found_policies)
            seen.append(event)
            return found

        with mock.patch.object(host, "step", spy):
            self.assertEqual(self.conflicting(write=True), "round")
        # The publish result answers the stored `publish`, under an id that names the run.
        [event] = seen
        self.assertEqual(event["kind"], "actionFinished")
        self.assertTrue(event["id"].startswith(f"publish-6-{HEAD}-"))
        doc = self.read()[1]
        found = (doc["state"], runs_of(doc), doc["rounds"]["conflicts"])
        # The round under way counts when its agent gives a result.
        self.assertEqual(found, ("fixing", ["fix"], 1))
        self.assertIs(doc["rounds"]["conflictRound"], True)

    def test_a_state_in_its_checks_gets_the_conflict_as_an_observation_and_starts_the_round(self):
        round_stored(self.gh, self.cfg, 5)
        self.assertEqual([a["kind"] for a in self.read()[1]["pending"]], ["runChecks"])
        seen, real = [], host.step

        def spy(state, event, found_policies):
            found = real(state, event, found_policies)
            seen.append(event)
            return found

        with mock.patch.object(host, "step", spy):
            self.assertEqual(self.conflicting(write=True), "round")
        self.assertEqual([event["kind"] for event in seen], ["changeObserved"])
        self.assertTrue(seen[0]["id"].startswith(f"conflict-6-{HEAD}-"))
        doc = self.read()[1]
        self.assertEqual((runs_of(doc), doc["rounds"]["conflicts"]), (["fix"], 0))
        self.assertIs(doc["rounds"]["conflictRound"], True)

    def test_a_conflict_on_a_state_in_its_checks_with_no_round_left_is_refused(self):
        round_stored(self.gh, self.cfg, 5)
        restate(self.gh, 5, rounds={**self.read()[1]["rounds"], "conflicts": 2})
        with self.assertRaises(host.Refused):
            self.conflicting(write=True)


class DispatchedTest(HostCase):
    """NexKit's own dispatch of a command carries out the action that the stored state has
    pending, and is otherwise decided as a new request named by its run
    (`host.command`, `host.diagnosis`)."""

    HEAD = "c" * 40

    def setUp(self):
        super().setUp()
        self.cfg = make_config(fix={"max_auto_rounds": 3})
        self.issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        # The pull request's state comment from an earlier run repeats `test`, which a stored
        # round that diagnoses `lint` must not follow.
        state = {**empty_state(5), "feedback": {"head": self.HEAD, "repeated": ["test"]}}
        self.gh.comment(6, render_state(state))
        opened(self.gh, 6, self.HEAD)
        round_stored(
            self.gh,
            self.cfg,
            5,
            state="ready",
            pending=[],
            attention=ACCEPT_ATTENTION,
            rounds={"repeated": ["test"]},
        )

    def pend(self, action, **fields):
        """Store the state again with `action`, changed by `fields`, as its only pending
        action, at the next revision."""
        comment, doc = item_state.read(self.gh, 5)
        found = {**doc, "revision": doc["revision"] + 1, "pending": [{**action, **fields}]}
        self.assertTrue(item_state.write(self.gh, 5, found, (comment, doc)))
        return found

    def fix_round(self, **fields):
        return self.pend(engine_run("fix", self.HEAD), **fields)

    def dispatch(self, command, auto="true", run="1001", on_pull=True, **options):
        number = "6" if on_pull else "5"
        inputs = {"command": command, "number": number, "note": "", "auto": auto}
        event = {"inputs": inputs, "sender": {"login": "nexkit[bot]"}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": run}):
            return route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg, **options)

    def started_only(self):
        """A spy on the engine, as a context manager, that fails any event but `actionStarted`:
        a dispatch that carries out a pending action reports its start and asks nothing else.
        It gives the events asked."""
        seen, real = [], host.step

        def spy(state, event, found_policies):
            self.assertEqual(event["kind"], "actionStarted", "asked the engine")
            seen.append(event)
            return real(state, event, found_policies)

        patched = mock.patch.object(host, "step", spy)
        patched.seen = seen
        return patched

    def assert_started(self, stored, *runs):
        """The state holds `stored`'s pending action marked `started`, and the events of the
        runs `runs` (`dispatch-<run id>-started`); nothing else of it changed."""
        doc = item_state.read(self.gh, 5)[1]
        for name in (f"dispatch-{run}-started" for run in runs):
            self.assertIn(name, doc["recentEvents"])
        marked = [{**action, "started": True} for action in stored["pending"]]
        self.assertEqual(doc["pending"], marked)
        self.assertEqual(
            {k: v for k, v in doc.items() if k in ("state", "rounds", "plan")},
            {k: v for k, v in stored.items() if k in ("state", "rounds", "plan")},
        )

    def test_an_automatic_fix_round_diagnoses_the_checks_of_its_pending_action(self):
        stored = self.fix_round(diagnose=["lint"])
        spy = self.started_only()
        with spy:
            found = self.dispatch("fix")
            again = self.dispatch("fix", run="1002")
        for each in (found, again):
            self.assertEqual(each["action"], "fix")
            self.assertEqual(each["diagnose"], ["lint"])
        # Each dispatch carries the action out and only reports that its run began.
        self.assertEqual(
            [event["id"] for event in spy.seen], ["dispatch-1001-started", "dispatch-1002-started"]
        )
        # The engine answers the second as unchanged: the action began already, so it is carried
        # out again and the second event is not stored.
        self.assert_started(stored, "1001")
        self.assertNotIn("dispatch-1002-started", item_state.read(self.gh, 5)[1]["recentEvents"])

    def test_a_person_and_a_conflict_round_diagnose_nothing_from_the_pending_action(self):
        self.fix_round(diagnose=["lint"])
        for auto in ("conflicts", "false"):
            self.assertNotIn("diagnose", self.dispatch("fix", auto=auto))

    def test_diagnosis_reads_the_pending_action_alone(self):
        action = {**engine_run("fix", self.HEAD), "diagnose": ["lint"]}
        with mock.patch.object(host, "step", side_effect=AssertionError("asked the engine")):
            self.assertEqual(host.diagnosis(True, ["test"], action), ["lint"])
            self.assertEqual(host.diagnosis(False, [], action), [])
            empty = {**action, "diagnose": []}
            self.assertEqual(host.diagnosis(True, ["test"], empty), [])

    def test_a_pending_action_of_a_persons_command_is_not_the_automatic_rounds(self):
        # A round that a person's command stored and `route` refused leaves its action
        # pending. An automatic dispatch still starts `fix`, and diagnoses what repeated.
        self.fix_round(by="person", diagnose=[])
        with self.started_only():
            found = self.dispatch("fix")
        self.assertEqual((found["action"], found["diagnose"]), ("fix", ["test"]))

    def test_every_dispatched_command_carries_out_its_pending_action(self):
        checks = {"id": "a2.1", "next": None, "kind": "runChecks", "changeVersion": self.HEAD}
        for command, action in (
            ("fix", engine_run("fix", self.HEAD)),
            ("review", checks),
            ("go", engine_run("implement", self.HEAD)),
        ):
            with self.subTest(command):
                stored = self.pend(action, id="a2.1")
                run = f"20{len(command)}"
                with self.started_only():
                    found = self.dispatch(command, on_pull=command != "go", run=run)
                self.assertEqual(found["action"], {"go": "implement"}.get(command, command))
                self.assert_started(stored, run)

    def test_dispatches_with_nothing_pending_are_new_requests_named_by_their_run(self):
        self.gh.add_issue(7)
        seed(self.gh, self.cfg, 7)
        for run in ("1001", "1002"):
            comment, doc = item_state.read(self.gh, 7)
            # Nothing is pending, as after the plan of the run before.
            reset = {**doc, "revision": doc["revision"] + 1, "state": "new", "pending": []}
            self.assertTrue(item_state.write(self.gh, 7, reset, (comment, doc)))
            inputs = {"command": "plan", "number": "7", "note": "", "auto": "true"}
            event = {"inputs": inputs, "sender": {"login": "nexkit[bot]"}}
            with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": run}):
                found = route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
            self.assertEqual(found["action"], "plan", run)
            self.assertIn(f"dispatch-{run}", item_state.read(self.gh, 7)[1]["recentEvents"])
        events = set(item_state.read(self.gh, 7)[1]["recentEvents"])
        self.assertTrue({"dispatch-1001", "dispatch-1002"} <= events)

    def test_a_dispatch_outside_actions_is_named_by_the_next_revision(self):
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77"}):
            self.assertEqual(host._dispatch_id({"revision": 4}), "dispatch-77")
        for run in ("", "x1", "0", "-3"):
            with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": run}):
                self.assertEqual(host._dispatch_id(None), "dispatch-local-1", run)
                self.assertEqual(host._dispatch_id({"revision": 4}), "dispatch-local-5", run)

    def test_a_persons_dispatch_is_decided_as_a_new_request(self):
        # Nothing is pending: the round that opened the pull request is over.
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual((stored["state"], stored["pending"]), ("ready", []))
        with mock.patch.object(host, "step", wraps=host.step) as asked:
            found = self.dispatch("fix", auto="false")
        self.assertEqual(found["action"], "fix")
        self.assertEqual(asked.call_args_list[0].args[1]["kind"], "requested")
        self.assertEqual(asked.call_args_list[0].args[1]["id"], "dispatch-1001")
        self.assertNotIn("diagnose", found)
        self.assertGreaterEqual(item_state.read(self.gh, 5)[1]["revision"], stored["revision"])
        # A person's round counts nothing and is not automatic.
        rounds = item_state.read(self.gh, 5)[1]["rounds"]
        self.assertNotIn("automatic", rounds)
        self.assertEqual(rounds["counted"], stored["rounds"]["counted"])
        self.assertNotIn("automatic", asked.call_args_list[0].args[1])

    def keep_history(self):
        """Store a round history over the state: one fix round and the last review. Give the
        `rounds` stored."""
        fixes = [
            {
                "round": 1,
                "auto": True,
                "diagnosis": False,
                "note": "",
                "summary": "Fixed.",
                "cause": "",
            }
        ]
        finding = {"severity": "blocking", "location": "a.py:1", "body": "x"}
        review = {"round": 1, "version": self.HEAD, "verdict": "request_changes"}
        review["findings"] = [finding]
        doc = item_state.read(self.gh, 5)[1]
        rounds = {**doc["rounds"], "fixes": fixes, "lastReview": review}
        return restate(self.gh, 5, rounds=rounds, state="ready", pending=[])["rounds"]

    def test_a_dispatch_with_nothing_pending_keeps_the_stored_round_history(self):
        # A conflict round and a person's fix are new requests decided on the stored state: the
        # history of the rounds stays what it holds.
        self.cfg = make_config(
            fix={"max_auto_rounds": 3}, conflicts={"auto_resolve": True, "max_rounds": 3}
        )
        for auto, run in (("false", "1001"), ("conflicts", "1002")):
            with self.subTest(auto=auto):
                if auto == "conflicts":
                    self.gh.pulls[6]["mergeable"] = False
                stored = self.keep_history()
                found = self.dispatch("fix", auto=auto, run=run)
                self.assertEqual(found["action"], "fix")
                rounds = item_state.read(self.gh, 5)[1]["rounds"]
                self.assertEqual(rounds["fixes"], stored["fixes"])
                self.assertEqual(rounds["lastReview"], stored["lastReview"])
                if auto == "conflicts":
                    # The round under way counts when its agent gives a result.
                    self.assertEqual(rounds["conflicts"], stored["conflicts"])
                    self.assertIs(rounds["conflictRound"], True)

    def test_an_automatic_dispatch_is_marked_to_count_and_counted_when_it_ends(self):
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual((stored["state"], stored["pending"]), ("ready", []))
        with mock.patch.object(host, "step", wraps=host.step) as asked:
            found = self.dispatch("fix", auto="true")
        self.assertEqual((found["action"], found["diagnose"]), ("fix", ["test"]))
        request = asked.call_args_list[0].args[1]
        self.assertEqual((request["kind"], request["what"]), ("requested", "fix"))
        self.assertTrue(request["automatic"])
        self.assertIsNone(request["by"])
        rounds = item_state.read(self.gh, 5)[1]["rounds"]
        self.assertTrue(rounds["toCount"])
        self.assertNotIn("automatic", rounds)
        self.assertEqual(rounds["counted"], stored["rounds"]["counted"])

    def test_an_automatic_dispatch_with_no_round_left_starts_nothing(self):
        used = restate(self.gh, 5)["rounds"]["counted"]
        self.cfg = make_config(fix={"max_auto_rounds": used})
        found = self.dispatch("fix", auto="true")
        self.assertEqual(found["action"], "none")
        _, doc = item_state.read(self.gh, 5)
        self.assertEqual(doc["rounds"]["counted"], used)
        self.assertNotIn("automatic", doc["rounds"])

    def test_a_round_run_again_or_resumed_is_not_counted_again(self):
        for auto in ("true,retry", "true,retry:2", "true,resume"):
            with self.subTest(auto):
                before = restate(self.gh, 5, state="ready", pending=[])
                with mock.patch.object(host, "step", wraps=host.step) as asked:
                    self.dispatch("fix", auto=auto, run="2002")
                request = asked.call_args_list[0].args[1]
                self.assertEqual(request["kind"], "requested")
                self.assertNotIn("automatic", request)
                rounds = item_state.read(self.gh, 5)[1]["rounds"]
                self.assertNotIn("automatic", rounds)
                self.assertEqual(rounds["counted"], before["rounds"]["counted"])

    def test_a_conflict_round_is_not_sent_as_an_automatic_request(self):
        with mock.patch.object(host, "step", wraps=host.step) as asked:
            self.dispatch("fix", auto="true,conflicts")
        for call in asked.call_args_list:
            self.assertNotIn("automatic", call.args[1])

    def test_a_pending_fix_run_named_a1_1_is_carried_out(self):
        self.fix_round(id="a1.1", diagnose=["lint"])
        carried = host._carried(item_state.read(self.gh, 5)[1], "fix")
        self.assertEqual(carried["id"], "a1.1")
        with self.started_only():
            found = self.dispatch("fix")
        self.assertEqual(found["diagnose"], ["lint"])

    def replacing(self, replaced):
        """A patch of `host.decide` that, when the dispatch sends `actionStarted`, first lets a
        comment's write land (`pend` with a review run, a write at the next revision), as it
        does between the dispatch's read and its own write. `replaced` gets that state, and then
        the state that the start's write stored."""
        real = host.decide

        def decide(gh, cfg, item, event, **options):
            if event["kind"] != "actionStarted":
                return real(gh, cfg, item, event, **options)
            replaced.append(self.pend(engine_run("review", self.HEAD, ident="a9.1")))
            answer = real(gh, cfg, item, event, **options)
            replaced.append(item_state.read(self.gh, 5)[1])
            return answer

        return mock.patch.object(host, "decide", decide)

    def test_a_conflict_round_after_a_replaced_action_decides_on_the_state_the_start_stored(self):
        before = self.fix_round()
        replaced = []
        self.gh.pulls[6]["mergeable"] = False
        change = {"id": "6", "version": self.HEAD}
        with (
            self.replacing(replaced),
            mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "1001"}),
            mock.patch.object(host, "_conflict_round", wraps=host._conflict_round) as asked,
        ):
            host.command(
                self.cfg,
                5,
                "fix",
                gh=self.gh,
                dispatched=True,
                observe_conflict=True,
                change=change,
            )
        self.assertEqual(asked.call_count, 1)
        [one, stored] = replaced
        self.assertEqual(one["revision"], before["revision"] + 1)
        found = asked.call_args.args[4]
        self.assertNotEqual(found["revision"], before["revision"])
        # The state that the start's write read and stored, never the one read before it.
        self.assertEqual(found, stored)
        self.assertGreaterEqual(found["revision"], one["revision"])

    def test_a_request_after_a_replaced_action_is_named_from_the_state_the_start_stored(self):
        before = self.fix_round()
        replaced = []
        with (
            self.replacing(replaced),
            mock.patch.dict(os.environ, {"GITHUB_RUN_ID": ""}),
            mock.patch.object(host, "step", wraps=host.step) as asked,
        ):
            host.command(
                self.cfg,
                5,
                "fix",
                gh=self.gh,
                dispatched=True,
                change={"id": "6", "version": self.HEAD},
            )
        [one, stored] = replaced
        [request] = [c.args[1] for c in asked.call_args_list if c.args[1]["kind"] == "requested"]
        self.assertEqual(request["id"], f"dispatch-local-{stored['revision'] + 1}")
        self.assertNotEqual(request["id"], f"dispatch-local-{before['revision'] + 1}")

    def test_no_event_id_is_built_from_the_command(self):
        self.assertNotRegex(Path(host.__file__).read_text(), r'f"command-\{')


class PushRunUpdateTest(HostCase):
    """`host._branch_updated` after the push run's branch update decides under the
    configuration's `conflicts` policy: with `auto_resolve` off, no update is counted."""

    OLD, NEW = "c" * 40, "d" * 40

    def stored(self, auto_resolve):
        cfg = make_config(conflicts={"auto_resolve": auto_resolve, "max_rounds": 2})
        self.gh = gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5, head_sha=self.OLD)
        opened(gh, 6, self.OLD)
        round_stored(gh, cfg, 5, 6, head=self.OLD)
        gh.comment(
            6,
            render_run(
                {
                    "round": 1,
                    "trigger": "review",
                    "status": "success",
                    "url": "https://x/runs/1",
                    "updated_branch": True,
                    "head": self.OLD,
                }
            ),
        )
        gh.pulls[6]["head"]["sha"] = self.NEW
        return cfg

    def update(self, cfg):
        found = item_state.read(self.gh, 5)[1]
        why = []
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "2001"}):
            answer = host._branch_updated(
                self.gh, cfg, 5, {"id": "6", "version": self.NEW}, found, why=why
            )
        return answer, item_state.read(self.gh, 5)[1]

    def test_with_auto_resolve_off_no_update_is_counted_and_no_fix_round_starts(self):
        cfg = self.stored(False)
        before = item_state.read(self.gh, 5)[1]["rounds"].get("updates", 0)
        answer, doc = self.update(cfg)
        self.assertEqual(doc["rounds"].get("updates", 0), before)
        self.assertEqual(
            [a for a in doc["pending"] if a["kind"] == "runAgent" and a["stage"] == "fix"], []
        )
        self.assertEqual(answer, "review")

    def test_with_auto_resolve_on_the_update_is_counted(self):
        cfg = self.stored(True)
        before = item_state.read(self.gh, 5)[1]["rounds"].get("updates", 0)
        answer, doc = self.update(cfg)
        self.assertEqual(answer, "review")
        self.assertEqual(doc["rounds"].get("updates", 0), before + 1)


class RefusalReasonTest(HostCase):
    """`host.command` gives the engine's reason for a refusal, `{reason, waitFor?}`, in the list
    `why` that the caller passes, and `route._decide` passes it as the last argument of the
    helpers that word the refusal."""

    HEAD = "c" * 40

    def setUp(self):
        super().setUp()
        self.cfg = make_config(
            fix={"max_auto_rounds": 3}, conflicts={"auto_resolve": True, "max_rounds": 2}
        )
        self.issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        opened(self.gh, 6, self.HEAD)
        round_stored(
            self.gh,
            self.cfg,
            5,
            state="ready",
            pending=[],
            attention=ACCEPT_ATTENTION,
        )
        self.change = {"id": "6", "version": self.HEAD}

    def pending(self):
        return item_state.read(self.gh, 5)[1]["pending"]

    def test_a_fix_while_a_started_fix_run_is_pending_is_refused_as_running(self):
        first = host.command(
            self.cfg, 5, "fix", gh=self.gh, by="alice", source_id=11, change=self.change
        )
        self.assertEqual(first, "fix")
        [run] = [a for a in self.pending() if a["kind"] == "runAgent"]
        began = host._event("actionStarted", 5, None, "dispatch-1-started", action=run["id"])
        host.decide(self.gh, self.cfg, 5, began, pull=6, write=True)
        why = []
        second = host.command(
            self.cfg, 5, "fix", gh=self.gh, by="alice", source_id=12, change=self.change, why=why
        )
        self.assertEqual(second, "refused")
        [reason] = why
        self.assertEqual(reason["reason"], "running")
        [stored] = [a for a in self.pending() if a["kind"] == "runAgent"]
        self.assertEqual(reason["waitFor"]["id"], stored["id"])

    def test_a_command_that_take_stored_with_a_reason_is_refused_with_that_reason(self):
        said = self.gh.human_comment(5, "/nexkit plan", at=LATER)
        real = host.step

        def refusing(state, event, found_policies):
            found = real(state, event, found_policies)
            if event["kind"] != "requested":
                return found
            return {**found, "actions": [], "changed": True, "reason": "wrongState"}

        with mock.patch.object(host, "step", refusing):
            taken = host.take(self.gh, self.cfg, 5)
        [(event, actions, reason)] = taken
        self.assertEqual(event["id"], f"comment-{said['id']}")
        self.assertEqual((actions, reason), ([], {"reason": "wrongState"}))
        why = []
        with mock.patch.object(host.program, "call", side_effect=AssertionError("asked again")):
            answer = host.command(
                self.cfg,
                5,
                "plan",
                gh=self.gh,
                by="alice",
                source_id=said["id"],
                taken=taken,
                why=why,
            )
        self.assertEqual(answer, "refused")
        self.assertEqual(why, [{"reason": "wrongState"}])

    def test_a_conflict_dispatch_with_the_rounds_used_up_is_refused_as_such(self):
        doc = item_state.read(self.gh, 5)[1]
        restate(self.gh, 5, rounds={**doc["rounds"], "conflicts": 2})
        self.gh.pulls[6]["mergeable"] = False
        why = []
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "1001"}):
            answer = host.command(
                self.cfg,
                5,
                "fix",
                gh=self.gh,
                dispatched=True,
                observe_conflict=True,
                change=self.change,
                why=why,
            )
        self.assertEqual(answer, "refused")
        self.assertEqual([reason["reason"] for reason in why], ["conflictRoundsUsed"])

    def dispatch_conflict(self, cfg, why=None):
        """A conflict round dispatched on pull request 6, which conflicts with its base."""
        self.gh.pulls[6]["mergeable"] = False
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "1001"}):
            return host.command(
                cfg,
                5,
                "fix",
                gh=self.gh,
                dispatched=True,
                observe_conflict=True,
                change=self.change,
                why=why,
            )

    def test_a_conflict_dispatch_with_auto_resolve_off_is_left_to_a_person(self):
        cfg = make_config(
            fix={"max_auto_rounds": 3}, conflicts={"auto_resolve": False, "max_rounds": 2}
        )
        before = item_state.read(self.gh, 5)[1]["rounds"]["conflicts"]
        why = []
        answer = self.dispatch_conflict(cfg, why)
        self.assertEqual(answer, "refused")
        self.assertEqual([reason["reason"] for reason in why], ["conflictsToPerson"])
        self.assertEqual(
            [a for a in self.pending() if a["kind"] == "runAgent" and a["stage"] == "fix"], []
        )
        self.assertEqual(item_state.read(self.gh, 5)[1]["rounds"]["conflicts"], before)

    def test_a_conflict_dispatch_with_auto_resolve_on_starts_the_round(self):
        why = []
        answer = self.dispatch_conflict(self.cfg, why)
        self.assertEqual((answer, why), ("fix", []))
        doc = item_state.read(self.gh, 5)[1]
        self.assertTrue(doc["rounds"]["conflictRound"])
        self.assertEqual([a["stage"] for a in doc["pending"] if a["kind"] == "runAgent"], ["fix"])

    def test_a_plan_on_an_issue_with_an_open_pull_request_is_refused_as_an_open_change(self):
        why = []
        answer = host.command(
            self.cfg, 5, "plan", gh=self.gh, by="alice", source_id=11, change=self.change, why=why
        )
        self.assertEqual(answer, "refused")
        self.assertEqual([reason["reason"] for reason in why], ["openChange"])

    def test_a_command_that_starts_a_stage_adds_no_reason(self):
        why = []
        answer = host.command(
            self.cfg, 5, "fix", gh=self.gh, by="alice", source_id=11, change=self.change, why=why
        )
        self.assertEqual((answer, why), ("fix", []))

    def test_a_refused_command_passes_the_engines_reason_to_the_reply(self):
        host.command(self.cfg, 5, "fix", gh=self.gh, by="alice", source_id=11, change=self.change)
        [run] = [a for a in self.pending() if a["kind"] == "runAgent"]
        began = host._event("actionStarted", 5, None, "dispatch-1-started", action=run["id"])
        host.decide(self.gh, self.cfg, 5, began, pull=6, write=True)
        event = comment_event(6, "/nexkit fix")
        event["issue"]["pull_request"] = {}
        with mock.patch.object(host, "command_refusal", wraps=host.command_refusal) as asked:
            found = route(self.gh, "issue_comment", event, cfg=self.cfg)
        self.assertEqual(found["action"], "none")
        [call] = asked.call_args_list
        reason = call.args[-1]
        self.assertEqual(reason["reason"], "running")
        self.assertEqual(reason["waitFor"]["id"], run["id"])

    def test_a_refused_conflict_dispatch_passes_the_engines_reason_to_the_log_line(self):
        doc = item_state.read(self.gh, 5)[1]
        restate(self.gh, 5, rounds={**doc["rounds"], "conflicts": 2})
        inputs = {"command": "fix", "number": "6", "note": "", "auto": "true,conflicts"}
        event = {"inputs": inputs, "sender": {"login": "nexkit[bot]"}}
        with (
            mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "1001"}),
            mock.patch.object(host, "conflict_refusal", wraps=host.conflict_refusal) as asked,
        ):
            found = route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        self.assertEqual(found["action"], "none")
        [call] = asked.call_args_list
        self.assertEqual(call.args[-1]["reason"], "conflictRoundsUsed")


class AutomaticGoTest(HostCase):
    """The automatic go that a clean plan left pending (`host.command`, `host.lost_again`): its
    dispatch reports that its run began, and a collaborator's comment taken before replaced it
    with a plan."""

    def setUp(self):
        super().setUp()
        self.stores_steps = True
        self.cfg = pilot()
        self.issue(5)
        self.planned(5)

    def read(self):
        return item_state.read(self.gh, 5)[1]

    def go(self, run):
        """NexKit's own dispatch of `/nexkit go` in workflow run `run`: the answer and what it
        carried out."""
        carried = []
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": run}):
            answer = host.command(self.cfg, 5, "go", gh=self.gh, dispatched=True, carried=carried)
        return answer, carried

    def comment(self):
        """A collaborator's comment after the plan, which the run of the item's group takes."""
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.gh.human_comment(5, "Use port 8080.", at=now)
        host.take(self.gh, self.cfg, 5)

    def test_a_dispatched_go_stores_its_start_and_carries_the_action_out(self):
        [pending] = [a for a in self.read()["pending"] if a.get("stage") == "implement"]
        self.assertNotIn("started", pending)
        answer, carried = self.go("1001")
        self.assertEqual(answer, "implement")
        doc = self.read()
        self.assertIn("dispatch-1001-started", doc["recentEvents"])
        [go] = [a for a in doc["pending"] if a.get("stage") == "implement"]
        self.assertTrue(go["started"])
        self.assertEqual([a["id"] for a in carried], [pending["id"]])
        # A comment after the run began leaves the go as it is.
        self.comment()
        self.assertEqual(self.read()["state"], "working")
        self.assertTrue(
            any(a.get("stage") == "implement" and a["started"] for a in self.read()["pending"])
        )

    def test_a_dispatched_go_that_a_comment_replaced_is_refused_and_started_nothing(self):
        self.comment()
        doc = self.read()
        self.assertEqual(doc["state"], "planning")
        self.assertEqual([a["stage"] for a in doc["pending"] if "stage" in a], ["plan"])
        answer, carried = self.go("1002")
        self.assertEqual((answer, carried), ("refused", []))
        self.assertFalse(any("started" in a for a in self.read()["pending"]))

    def test_a_lost_go_that_a_comment_replaced_starts_the_plan_and_sends_nothing(self):
        self.comment()
        before = self.read()
        record = {"command": "go", "target": 5, "at": "2026-10-11T04:50:00Z", "tries": 1}
        fields = {"command": "go", "target": 5, "note": "", "remember": {}, "basis": "b1"}
        fields["auto"] = "true"
        with mock.patch.object(host, "step", wraps=host.step) as asked:
            step = host.lost_again(
                self.gh,
                self.cfg,
                self.gh.issues[5],
                record,
                datetime(2026, 10, 11, 12, 0, tzinfo=UTC),
                "GitHub never started it",
                fields,
                write=True,
            )
        self.assertEqual(asked.call_count, 0)
        self.assertEqual(step["state"], "start")
        self.assertEqual(step["reason"], "collaborators commented after the plan")
        self.assertEqual(
            (step["command"], step["target"], step["note"], step["remember"], step["basis"]),
            ("plan", 5, "", {}, "b1"),
        )
        # The lost go's own `auto` kind (`true`) is not the plan's: only plain comments after the
        # plan mark it, so that its agent job may first run the change check.
        self.assertEqual(step["auto"], "autopilot,commented")
        self.assertEqual(self.read(), before)

    def test_a_lost_review_or_fix_with_a_pending_plan_is_not_a_replaced_go(self):
        # Only the go that automatic approval started is replaced by a plan (`on_commented`): a
        # lost review or fix goes to the engine as a lost command.
        self.comment()
        before = self.read()
        self.assertEqual(before["state"], "planning")
        for command in ("review", "fix"):
            with self.subTest(command=command):
                record = {"command": command, "target": 5, "at": "2026-10-11T04:50:00Z"}
                fields = {"command": command, "target": 5, "note": "", "remember": {}}
                fields["basis"] = "b1"
                with mock.patch.object(host, "step", wraps=host.step) as asked:
                    step = host.lost_again(
                        self.gh,
                        self.cfg,
                        self.gh.issues[5],
                        record,
                        datetime(2026, 10, 11, 12, 0, tzinfo=UTC),
                        "GitHub never started it",
                        fields,
                    )
                self.assertIn("actionLost", [c.args[1]["kind"] for c in asked.call_args_list])
                self.assertNotEqual(step.get("reason"), "collaborators commented after the plan")
                self.assertEqual(step["state"], "start")
                self.assertEqual(
                    step["reason"],
                    f"GitHub never started it, so autopilot starts `/nexkit {command}` once more",
                )
                self.assertEqual((step["command"], step["target"]), (command, 5))
                # Nothing was written: the stored state still holds the plan run.
                self.assertEqual(self.read(), before)


class RoundStoredStateTest(RoundCase):
    """A round's checks and review are decided on the item's stored state alone
    (`host.round_ended`): the stored state says which result goes next, and its counts, the
    review's runs again included, are the stored ones."""

    GOOD = {"verdict": "approve", "criteria": [], "findings": []}
    GREEN = [{"name": "test", "passed": True}]

    def setUp(self):
        super().setUp()
        self.cfg = make_config(
            retry={"wait_minutes": [0, 0, 15]},
            autopilot={"enabled": True, "scope": None, "labels": {"on-hold": {"hold": True}}},
        )
        self.store_round(cfg=self.cfg)

    def read(self):
        return item_state.read(self.gh, 5)[1]

    def ended(self, run, review, label=None, write=True, **kw):
        """The end of the round's checks and review in workflow run `run`."""
        d = kw.pop("d", decision("fix", pr=6, target=6, head="b" * 40))
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(run)}):
            return host.round_ended(
                self.gh, self.cfg, d, 6, HEAD, self.GREEN, review, label=label, write=write, **kw
            )

    def spied(self):
        """A stand-in for `host.step` that keeps each event it got and what it answered."""
        seen, real = [], host.step

        def spy(state, event, found_policies):
            found = real(state, event, found_policies)
            seen.append((event, found))
            return found

        return seen, spy

    def stop(self, run, **kw):
        """The review stops on a transient error in workflow run `run`."""
        now = datetime.now(UTC)
        return self.ended(run, ("transient", "Overloaded"), now=now, **kw)[0]

    def test_a_review_that_runs_again_sends_its_checks_before_its_review_result(self):
        self.assertEqual(self.stop(1), ("now", 1))
        # The engine asks for the checks again before the review runs again.
        [checks] = [a for a in self.read()["pending"] if a["kind"] == "runChecks"]
        self.assertEqual(self.read()["state"], "checking")
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            end, _ = self.ended(2, ("done", self.GOOD))
        self.assertEqual(end, "ready")
        # The checks that the new run ran go first, then the review that the engine issued.
        [(first, _), (second, found)] = seen
        self.assertEqual((first["kind"], first["action"]), ("actionFinished", checks["id"]))
        self.assertEqual(first["id"], f"checks-6-{HEAD}-run-2-{checks['id']}")
        self.assertEqual(second["kind"], "actionFinished")
        self.assertTrue(second["id"].startswith(f"round-review-6-{HEAD}-run-2-"))
        revision = self.read()["revision"]
        self.assertEqual(self.read(), {**found["state"], "revision": revision})
        self.assertEqual(self.read()["state"], "ready")

    def test_a_round_whose_review_this_run_stored_is_ended_again_with_nothing_sent(self):
        first, _ = self.ended(1, ("done", self.GOOD))
        stored = self.read()
        self.assertTrue(stored["pending"])
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            again, _ = self.ended(1, ("done", self.GOOD))
        self.assertEqual(again, first)
        self.assertEqual(seen, [])
        self.assertEqual(self.read(), stored)
        # Another run has no review event stored, and the state still waits for neither.
        with self.assertRaises(host.Refused):
            self.ended(2, ("done", self.GOOD))

    def test_a_transient_stop_of_a_review_with_no_wait_answers_run_checks(self):
        # The engine's answer to the stop is `runChecks`, not a review `runAgent`, and the
        # host reads it as the run again at once.
        state = {"again": {"transient": 2}}
        checks = [{"kind": "runChecks", "id": "a3"}]
        self.assertEqual(host._transient_answer(state, checks, "review"), ("now", 2))
        # Only a review is asked for its checks first.
        with self.assertRaises(host.Refused):
            host._transient_answer(state, checks, "fix")
        with self.assertRaises(host.Refused):
            host._transient_answer({"again": {}}, checks, "review")

    def test_the_review_result_of_a_state_that_waits_for_its_review_is_stored(self):
        self.stop(1)
        before = self.read()["revision"]
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.ended(2, ("done", self.GOOD), write=False)
        # The preview decides the checks and the review in one row.
        self.assertEqual(len(seen), 2)
        self.assertEqual(self.read()["revision"], before)
        with mock.patch.object(host, "step", spy):
            self.ended(2, ("done", self.GOOD))
        self.assertEqual(self.read()["revision"], before + 2)

    def test_the_runs_again_of_a_transient_review_are_the_stored_ones(self):
        # The round's command says seven runs again, and the stored state none.
        d = decision("fix", pr=6, target=6, head="b" * 40, retry=7)
        self.assertEqual(self.stop(1, d=d), ("now", 1))
        self.assertEqual(self.read()["again"], {"transient": 1})
        # Another stop under a command that says none counts one more, from the stored count.
        d = decision("fix", pr=6, target=6, head="b" * 40, retry=0)
        self.assertEqual(self.stop(2, d=d), ("now", 2))
        self.assertEqual(self.read()["again"], {"transient": 2})
        # The third wait is the config's fifteen minutes.
        later = self.stop(3, d=d)
        self.assertEqual(later[0], "later")
        self.assertEqual(self.read()["again"], {"transient": 3})

    def test_a_state_that_waits_for_neither_the_checks_nor_the_review_is_refused(self):
        doc = restate(self.gh, 5, state="ready", pending=[])
        with self.assertRaises(host.Refused) as refused:
            self.ended(1, ("done", self.GOOD))
        self.assertIn("waits for neither the round's checks nor its review", str(refused.exception))
        self.assertEqual(self.read()["revision"], doc["revision"])
        # The report leaves the round to a person with the reason, and stores nothing.
        self.candidate()
        d = decision("review", pr=6, target=6, head=HEAD)
        outcome = self.run_report(d=d, published=False)
        self.assertEqual(outcome["outcome"], "needs_human")
        self.assertIn("refused", outcome["attention"])
        self.assertIn("waits for neither the round's checks nor its review", outcome["attention"])
        self.assertEqual(self.read()["revision"], doc["revision"])

    def test_a_github_error_while_the_state_is_read_is_raised_and_stores_nothing(self):
        before = self.read()["revision"]
        for error in (GitHubError(403, "API rate limit exceeded"), GitHubError(502, "Bad Gateway")):
            with self.subTest(status=error.status):
                with (
                    mock.patch.object(item_state, "read", side_effect=error),
                    self.assertRaises(GitHubError) as raised,
                ):
                    self.ended(1, ("done", self.GOOD))
                self.assertIs(raised.exception, error)
                self.assertEqual(self.read()["revision"], before)

    def test_a_state_comment_the_schema_refuses_still_ends_the_report_for_a_person(self):
        doc = {"schemaVersion": 9, "revision": 3, "item": "5", "newField": 1}
        data = base64.b64encode(json.dumps(doc).encode()).decode()
        [comment] = [c for c in self.gh.issue_comments[5] if item_state.PREFIX in c["body"]]
        comment["body"] = f"### NexKit state\n\n{item_state.PREFIX}{data} -->"
        # The round is stored already, and the report reads the state that the schema refuses.
        self.candidate()
        d = decision("review", pr=6, target=6, head=HEAD)
        outcome = self.run_report(d=d, published=False)
        self.assertEqual(outcome["outcome"], "needs_human")
        self.assertIn(host.UNFIT_DO, outcome["attention"])
        self.assertEqual(self.gh.dispatches, [])

    def test_a_hold_goes_first_only_while_the_stored_state_is_not_held(self):
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.ended(1, ("done", self.GOOD), label="on-hold")
        kinds = [event["kind"] for event, _ in seen]
        self.assertEqual(kinds, ["held", "actionFinished", "actionFinished"])
        self.assertTrue(self.read()["hold"])
        # Held by the stored state already: no second `held`. A new round of the pull request
        # waits for its checks again.
        checks = {"id": "a9.1", "next": None, "kind": "runChecks", "changeVersion": HEAD}
        restate(self.gh, 5, state="checking", pending=[checks], waits=[], attention=None)
        self.assertTrue(self.read()["hold"])
        seen.clear()
        with mock.patch.object(host, "step", spy):
            self.ended(2, ("done", self.GOOD), label="on-hold")
        self.assertEqual([event["kind"] for event, _ in seen], ["actionFinished"] * 2)

    def test_the_ids_of_a_second_round_on_the_same_head_are_new_to_the_engine(self):
        self.assertEqual(self.stop(1), ("now", 1))
        before = self.read()["recentEvents"]
        self.assertEqual(self.stop(1), ("now", 2))
        # The same run again, but the review run it answers is another one: no duplicate.
        events = self.read()["recentEvents"]
        self.assertEqual(len(set(events)), len(events))
        self.assertGreater(len(events), len(before))


class RoundDecideTest(RoundCase):
    """The decisions about a pull request's rounds read the item's stored state document, and
    those that run in the item's group store the engine's answer at the next revision
    (`host.decide`). The counts are the stored ones."""

    GOOD = {"verdict": "approve", "criteria": [], "findings": []}
    RED = [{"name": "test", "passed": False, "output": "AssertionError"}]
    GREEN = [{"name": "test", "passed": True}]

    def setUp(self):
        super().setUp()
        self.cfg = make_config(
            fix={"max_auto_rounds": 3},
            conflicts={"auto_resolve": True, "max_rounds": 2},
            autopilot={"enabled": True, "scope": None, "labels": {"on-hold": {"hold": True}}},
        )
        self.store_round(cfg=self.cfg)

    def read(self):
        return item_state.read(self.gh, 5)

    def store(self, **rounds):
        """Store the state again at the next revision, with `rounds` changed."""
        comment, doc = self.read()
        found = {**doc, "revision": doc["revision"] + 1}
        found["rounds"] = {**doc["rounds"], **rounds}
        self.assertTrue(item_state.write(self.gh, 5, found, (comment, doc)))
        return found

    def spied(self):
        """A stand-in for `host.step` that keeps a copy of each request and answer."""
        seen, real = [], host.step

        def spy(state, event, found_policies):
            found = real(state, event, found_policies)
            seen.append((copy.deepcopy(state), event, found))
            return found

        return seen, spy

    def waiting(self, **fields):
        """Item 5's state again, stored while the round of pull request 6 is held back by a
        label (`held_back` in `fields`), or waits for the base branch's failure (`ci_wait`)."""
        self.gh.issue_comments[5] = []
        held_round(self.gh, self.cfg, fields.get("held_back"), ci_wait=fields.get("ci_wait"))

    def ended(self, **options):
        review = ("done", self.GOOD)
        d = decision("fix", pr=6, target=6, head="b" * 40)
        return host.round_ended(self.gh, self.cfg, d, 6, HEAD, self.GREEN, review, **options)

    def test_a_rounds_checks_and_review_each_store_a_revision(self):
        seen, spy = self.spied()
        with (
            mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77"}),
            mock.patch.object(host, "step", spy),
        ):
            end, _ = self.ended(write=True)
        self.assertEqual(end, "ready")
        [(_, checks, _), (_, review, _)] = seen
        self.assertEqual((checks["kind"], review["kind"]), ("actionFinished",) * 2)
        _, doc = self.read()
        self.assertEqual(doc["revision"], 3)
        # Each id holds the run and the id of the action that the result answers.
        names = [
            f"checks-6-{HEAD}-run-77-{checks['action']}",
            f"round-review-6-{HEAD}-run-77-{review['action']}",
        ]
        self.assertEqual([checks["id"], review["id"]], names)
        self.assertEqual(doc["recentEvents"][-2:], names)
        # The review's result names the review run that the checks' answer started.
        self.assertEqual(seen[1][0]["revision"], 2)
        self.assertEqual(seen[1][2]["state"], doc)

    def test_without_write_a_rounds_end_stores_nothing(self):
        before = copy.deepcopy(self.gh.comments(5)), copy.deepcopy(self.gh.comments(6))
        self.assertEqual(self.ended()[0], "ready")
        self.assertEqual((self.gh.comments(5), self.gh.comments(6)), before)
        self.assertEqual(self.read()[1]["revision"], 1)

    def test_the_checks_result_names_the_runChecks_id_of_the_stored_outbox(self):
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.ended()
        # The stored outbox holds another id for its checks, which the result names.
        agreeing = copy.deepcopy(seen[0][0])
        agreeing["revision"] = 2
        agreeing["pending"][0]["id"] = "a7.1"
        self.assertTrue(item_state.write(self.gh, 5, agreeing, self.read()))
        seen.clear()
        with mock.patch.object(host, "step", spy):
            self.ended()
        self.assertEqual(seen[0][1]["action"], host.pending_id(self.read()[1], "runChecks"))
        self.assertEqual(seen[0][1]["action"], "a7.1")
        self.assertEqual(seen[0][0]["revision"], 2)

    def test_the_stored_count_alone_stops_the_automatic_fix_rounds(self):
        review = self.GOOD
        d = decision("fix", pr=6, target=6, head="b" * 40)

        def after(**options):
            args = (self.gh, self.cfg, d, 6, HEAD, self.RED, review, False, None, None)
            return host.after_round(*args, **options)

        self.assertEqual(after(), "auto_fix")
        # The count is the stored one, the only count the round's end is decided on.
        self.store(counted=3)
        self.assertEqual(after(), "needs_human")
        self.store(counted=0)
        self.assertEqual(after(), "auto_fix")

    def test_no_count_is_given_when_no_state_can_be_read(self):
        self.assertEqual(host._stored_count(None, "counted"), 0)
        self.assertEqual(host._stored_count(self.read()[1], "counted"), 0)
        self.store(counted=2)
        self.assertEqual(host._stored_count(self.read()[1], "counted"), 2)

    def test_a_rounds_end_keeps_the_stored_counts(self):
        self.store(conflicts=1, counted=2)
        self.assertEqual(self.ended(write=True)[0], "ready")
        rounds = self.read()[1]["rounds"]
        self.assertEqual((rounds["conflicts"], rounds["counted"]), (1, 2))

    def conflicting(self, held=None, **options):
        args = (self.gh, self.cfg, decision("fix", head="b"), 6, HEAD, held)
        return host.conflicting(*args, **options)

    def test_a_conflict_on_a_round_in_its_checks_is_stored_as_an_observation(self):
        # The stored state has no `publish` pending, so the conflict goes as an observation.
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.assertEqual(self.conflicting(write=True), "round")
        [(_, event, found)] = seen
        self.assertEqual(event["kind"], "changeObserved")
        self.assertEqual(self.read()[1], found["state"])
        self.assertEqual(self.read()[1]["revision"], 2)

    def test_a_held_conflict_on_a_round_in_its_checks_is_left_to_a_person(self):
        # The engine cancels the checks that run, so that nothing waits in `checking` for the
        # hold's end, and the host does not decide in its place.
        for used in (0, 2):
            self.store(conflicts=used)
            with self.assertRaises(host.Refused):
                self.conflicting(held="on-hold")

    def test_a_conflict_round_counts_from_the_stored_conflicts(self):
        self.store(conflicts=2)
        with self.assertRaises(host.Refused):
            self.conflicting()
        self.assertEqual(host.base_moved(self.gh, self.cfg, 5, 6, HEAD, True, False), "waits")
        self.waiting(outcome="held", held_back="conflicts")
        self.store(conflicts=2)
        args = (self.gh, self.cfg, 5, 6, {"head": HEAD, "held_back": "conflicts"}, HEAD, True)
        self.assertEqual(host.conflicts_released(*args), "waits")

    def test_a_release_stores_one_revision_for_each_event(self):
        run = {"head": HEAD, "held_back": "fix"}
        self.waiting(outcome="held", held_back="fix")
        self.store(counted=1)
        self.assertEqual(host.released(self.gh, self.cfg, 5, 6, run, HEAD, write=True), "fix")
        _, doc = self.read()
        # The round is under way: it is counted when it ends.
        self.assertEqual((doc["revision"], doc["rounds"]["counted"]), (3, 1))
        self.assertTrue(doc["rounds"]["toCount"])
        self.assertEqual(doc["recentEvents"][-1], f"released-6-{HEAD}")
        # A head pushed meanwhile is a second event.
        self.waiting(outcome="held", held_back="fix")
        self.store(counted=1)
        moved = host.released(self.gh, self.cfg, 5, 6, run, "d" * 40, write=True)
        self.assertEqual(moved, "review")
        self.assertEqual(self.read()[1]["revision"], 4)
        # Previewed, it stores nothing.
        self.waiting(outcome="held", held_back="fix")
        self.assertEqual(host.released(self.gh, self.cfg, 5, 6, run, HEAD), "fix")
        self.assertEqual(self.read()[1]["revision"], 1)

    def test_a_held_fix_round_released_counts_from_the_stored_count(self):
        run = {"head": HEAD, "held_back": "fix"}
        self.waiting(outcome="held", held_back="fix")
        self.store(counted=3)
        self.assertEqual(host.released(self.gh, self.cfg, 5, 6, run, HEAD), "used_up")

    WAIT = {"bug": 77, "workflow": "ci.yml", "branch": "main"}

    def base_ended(self, mergeable=True, behind=False, **options):
        """What follows the end of item 5's pull request 6's wait for the base branch, read as
        `autopilot._ci_step` reads the pull request: its head, base and whether it conflicts."""
        details = {"head": {"sha": HEAD}, "base": {"ref": "main"}, "mergeable": mergeable}
        if behind:
            self.gh.compares[(self.gh.branch_sha("main"), HEAD)] = {"behind_by": 1}
        run = {"head": HEAD, "ci_wait": self.WAIT}
        return host.base_passes(self.gh, self.cfg, 5, 6, run, details, **options)

    def test_the_end_of_a_wait_for_the_base_branch_stores_a_review_and_counts_no_round(self):
        self.waiting(outcome="ci_waiting", ci_wait=self.WAIT)
        self.store(counted=1)
        self.assertEqual(self.base_ended(write=True), "review")
        _, doc = self.read()
        # The observation of the head and the end of the wait are one stored revision.
        self.assertEqual((doc["revision"], doc["rounds"]["counted"]), (3, 1))
        self.assertNotIn("toCount", doc["rounds"])
        self.assertEqual((doc["state"], doc["waits"]), ("checking", []))
        self.assertEqual(runs_of(doc), [])
        self.assertEqual([a["kind"] for a in doc["pending"]], ["runChecks"])

    def test_the_end_of_a_wait_for_the_base_branch_waits_for_no_fix_round_to_be_left(self):
        self.waiting(outcome="ci_waiting", ci_wait=self.WAIT)
        self.store(counted=3)
        self.assertEqual(self.base_ended(), "review")
        self.assertEqual(self.read()[1]["rounds"]["counted"], 3)

    def test_the_end_of_a_wait_for_the_base_branch_updates_a_head_behind_it(self):
        self.waiting(outcome="ci_waiting", ci_wait=self.WAIT)
        self.assertEqual(self.base_ended(behind=True, write=True), "update")
        _, doc = self.read()
        self.assertEqual([a["kind"] for a in doc["pending"]], ["updateChange"])
        self.assertEqual(doc["rounds"]["counted"], 0)
        # With no update left, or with `conflicts.auto_resolve` off, the head is checked as it is.
        self.cfg["conflicts"]["auto_resolve"] = False
        self.waiting(outcome="ci_waiting", ci_wait=self.WAIT)
        self.assertEqual(self.base_ended(behind=True), "review")

    def test_a_head_that_conflicts_at_the_end_of_the_wait_follows_the_conflict_policy(self):
        self.waiting(outcome="ci_waiting", ci_wait=self.WAIT)
        self.assertEqual(self.base_ended(mergeable=False, behind=True, write=True), "round")
        _, doc = self.read()
        self.assertEqual(runs_of(doc), ["fix"])
        self.assertTrue(doc["rounds"]["conflictRound"])
        self.assertEqual(doc["rounds"]["counted"], 0)
        self.cfg["conflicts"]["auto_resolve"] = False
        self.waiting(outcome="ci_waiting", ci_wait=self.WAIT)
        self.assertEqual(self.base_ended(mergeable=False), "waits")

    def test_the_end_of_a_wait_under_a_hold_is_held_until_its_release(self):
        self.waiting(outcome="ci_waiting", ci_wait=self.WAIT)
        comment, doc = self.read()
        held = {**doc, "revision": doc["revision"] + 1, "hold": True}
        self.assertTrue(item_state.write(self.gh, 5, held, (comment, doc)))
        self.assertEqual(self.base_ended(write=True), "held")
        _, doc = self.read()
        self.assertEqual((doc["state"], doc["pending"], doc["waits"]), ("checking", [], []))
        self.assertEqual(doc["rounds"]["counted"], 0)

    def test_the_end_of_a_wait_that_is_stored_already_is_carried_out_from_the_state(self):
        self.waiting(outcome="ci_waiting", ci_wait=self.WAIT)
        self.assertEqual(self.base_ended(behind=True, write=True), "update")
        before = copy.deepcopy(self.gh.comments(5))
        # The engine gets the end of the same wait a second time: it holds the answer already.
        self.assertEqual(self.base_ended(behind=True, write=True), "update")
        self.assertEqual(self.gh.comments(5), before)

    def test_a_held_conflict_round_released_stores_both_events(self):
        run = {"head": HEAD, "held_back": "conflicts"}
        args = (self.gh, self.cfg, 5, 6, run, HEAD, True)
        self.waiting(outcome="held", held_back="conflicts")
        self.store(conflicts=1)
        self.assertEqual(host.conflicts_released(*args, write=True), "round")
        _, doc = self.read()
        self.assertGreater(doc["revision"], 2)
        self.assertEqual(doc["recentEvents"][-1], f"released-6-{HEAD}")
        # The round that started counts when its agent gives a result: it is marked under way.
        self.assertEqual(doc["rounds"]["conflicts"], 1)
        self.assertIs(doc["rounds"]["conflictRound"], True)
        # The release is stored: the round that it started is the one that is carried out.
        before = copy.deepcopy(self.gh.comments(5))
        self.assertEqual(host.conflicts_released(*args), "round")
        self.assertEqual(self.gh.comments(5), before)

    def test_a_release_that_take_stored_is_carried_out_and_stores_nothing(self):
        run = {"head": HEAD, "held_back": "fix"}
        self.waiting(outcome="held", held_back="fix")
        self.gh.label_event(5, "on-hold", "unlabeled", at=LATER)
        taken = host.take(self.gh, self.cfg, 5)
        self.assertEqual([event["kind"] for event, *_ in taken], ["released"])
        _, doc = self.read()
        self.assertFalse(doc["hold"])
        self.assertEqual(runs_of(doc), ["fix"])
        before = copy.deepcopy(self.gh.comments(5))
        revision = doc["revision"]
        self.assertEqual(host.released(self.gh, self.cfg, 5, 6, run, HEAD, write=True), "fix")
        self.assertEqual(self.gh.comments(5), before)
        self.assertEqual(self.read()[1]["revision"], revision)

    def test_a_stopped_round_stores_its_count_given_back(self):
        counts = host.stopped_counts
        args = (self.gh, self.cfg, 5, 6, HEAD, True)

        def store(counted):
            """Store an automatic fix round on its way with `counted` rounds used, a new round
            that no event of an earlier one is seen for."""
            doc = self.read()[1]
            rounds = {**doc["rounds"], "counted": counted, "automatic": True}
            pending = [engine_run("fix", HEAD)]
            change = {"id": "6", "version": HEAD}
            return restate(
                self.gh,
                5,
                state="fixing",
                change=change,
                pending=pending,
                rounds=rounds,
                recentEvents=[],
            )

        revision = store(2)["revision"]
        self.assertEqual(counts(*args, write=True), 1)
        _, doc = self.read()
        self.assertEqual((doc["revision"], doc["rounds"]["counted"]), (revision + 1, 1))
        # The stored count is the one that is given back.
        store(3)
        self.assertEqual(counts(*args), 2)
        # An agent that stopped by itself finishes its round and keeps its count.
        revision = store(3)["revision"]
        self.assertEqual(counts(*args[:-1], False, write=True), 3)
        self.assertGreater(self.read()[1]["revision"], revision)

    def test_a_base_branch_move_and_a_diagnosis_leave_the_state_as_it_is(self):
        before = copy.deepcopy(self.gh.comments(5)), copy.deepcopy(self.gh.comments(6))
        moved = host.base_moved(self.gh, self.cfg, 5, 6, HEAD, True, False)
        self.assertEqual(moved, "round")
        self.assertEqual(host.diagnosis(True, ["test"]), ["test"])
        self.assertEqual((self.gh.comments(5), self.gh.comments(6)), before)
        self.assertEqual(self.read()[1]["revision"], 1)

    def test_a_decision_on_a_state_that_someone_else_changed_is_refused(self):
        comment, _ = self.read()
        comment["editors"] = [BOT_LOGIN, "mallory"]
        with self.assertRaises(host.Refused):
            self.ended(write=True)
        with self.assertRaises(host.Refused):
            self.conflicting()


class BaseMovedStoredTest(RoundCase):
    """A move of the base branch is decided on the item's stored state alone: whether a round's
    checks run is the stored `runChecks`, and the conflict rounds, the updates and the automatic
    fix rounds counted are the stored `rounds` (`host.base_moved`)."""

    def setUp(self):
        super().setUp()
        self.cfg = make_config(
            fix={"max_auto_rounds": 3}, conflicts={"auto_resolve": True, "max_rounds": 2}
        )
        self.store_round(cfg=self.cfg)

    def read(self):
        return item_state.read(self.gh, 5)[1]

    def checking(self, automatic=True, **rounds):
        """Store a round in its checks on `HEAD`, as the publish job leaves it: `checking` with
        one `runChecks` the engine gave an id, and two automatic fix rounds counted, which the
        stored `rounds.automatic` marks as this round's when `automatic`."""
        doc = self.read()
        found = {"counted": 2, **rounds}
        if automatic:
            found["automatic"] = True
        checks = {"id": "a2.1", "next": None, "kind": "runChecks", "changeVersion": HEAD}
        return restate(
            self.gh,
            5,
            state="checking",
            change={"id": "6", "version": HEAD},
            pending=[checks],
            rounds={**doc["rounds"], **found},
        )

    def test_a_conflict_stops_the_checks_of_a_round_and_gives_its_count_back(self):
        before = self.checking()
        self.assertEqual(host.base_moved(self.gh, self.cfg, 5, 6, HEAD, True, False), "round")
        # Only the item's group stores the answer: the preview left the state as it was.
        self.assertEqual(self.read(), before)
        answer = host.base_moved(self.gh, self.cfg, 5, 6, HEAD, True, False, write=True)
        self.assertEqual(answer, "round")
        doc = self.read()
        self.assertEqual(doc["revision"], before["revision"] + 1)
        # The conflict round under way counts when its agent gives a result.
        self.assertEqual((doc["rounds"]["counted"], doc["rounds"]["conflicts"]), (1, 0))
        self.assertIs(doc["rounds"]["conflictRound"], True)

    def test_a_round_that_does_not_count_keeps_its_count(self):
        self.checking(automatic=False)
        self.assertEqual(
            host.base_moved(self.gh, self.cfg, 5, 6, HEAD, True, False, write=True), "round"
        )
        self.assertEqual(self.read()["rounds"]["counted"], 2)

    def test_a_branch_behind_its_base_is_updated_while_its_checks_run(self):
        self.checking()
        self.assertEqual(host.base_moved(self.gh, self.cfg, 5, 6, HEAD, False, True), "update")

    def test_the_updates_used_are_the_stored_ones(self):
        self.checking(updates=2)
        self.assertEqual(host.base_moved(self.gh, self.cfg, 5, 6, HEAD, False, True), "waits")

    def test_the_conflict_rounds_used_are_the_stored_ones(self):
        self.checking(conflicts=2)
        self.assertEqual(host.base_moved(self.gh, self.cfg, 5, 6, HEAD, True, False), "waits")
        self.assertEqual(self.read()["rounds"]["conflicts"], 2)

    def test_a_conflict_on_a_round_waiting_for_the_base_branch_starts_no_conflict_round(self):
        # A base-branch move decides on the stored state alone. The stored state is `fixing` with
        # a wait for the base branch's failure, and a conflict there waits, as the engine's rules
        # say. A fix round that is due merges the base branch itself.
        wait = {"id": "w1.1", "for": "baseFailure", "until": None, "on": "none"}
        doc = self.read()
        rounds = {**doc["rounds"], "due": True}
        restate(self.gh, 5, state="fixing", pending=[], waits=[wait], rounds=rounds)
        self.assertEqual(host.base_moved(self.gh, self.cfg, 5, 6, HEAD, True, False), "waits")
        self.assertEqual(
            host.base_moved(self.gh, self.cfg, 5, 6, HEAD, True, False, write=True), "waits"
        )
        self.assertEqual(self.read()["rounds"]["conflicts"], 0)


class NoConflictRoundAfterAFailedRoundTest(RoundCase):
    """A base-branch move decides on the stored state alone, so a round that failed, one whose
    run was lost and one that started a next round that never ran start no conflict round."""

    def setUp(self):
        super().setUp()
        self.cfg = make_config(
            fix={"max_auto_rounds": 3}, conflicts={"auto_resolve": True, "max_rounds": 2}
        )

    def moved(self, **fields):
        """What the engine answers for a conflict on the stored state of a round that `fields`
        set, and the conflict rounds that the answer counted."""
        self.store_round(cfg=self.cfg)
        restate(self.gh, 5, **fields)
        answer = host.base_moved(self.gh, self.cfg, 5, 6, HEAD, True, False, write=True)
        return answer, item_state.read(self.gh, 5)[1]["rounds"]["conflicts"]

    def test_a_fix_round_that_failed_leaves_the_conflict_to_a_person(self):
        failed = {"reason": "failed", "text": "The round failed.", "ref": None}
        self.assertEqual(self.moved(state="failed", pending=[], attention=failed), ("waits", 0))

    def test_a_round_whose_run_was_lost_holds_the_conflict_round_back(self):
        # Its run is still on its way in the stored state, until the sweep's lost-run detection
        # stores its end.
        pending = [engine_run("implement", HEAD)]
        self.assertEqual(self.moved(state="working", pending=pending), ("waits", 0))

    def test_a_chained_round_that_never_ran_holds_the_conflict_round_back(self):
        pending = [engine_run("fix", HEAD)]
        self.assertEqual(self.moved(state="fixing", pending=pending), ("waits", 0))

    def test_a_round_that_ended_ready_still_gets_its_conflict_round(self):
        accept = {"reason": "accept", "text": "The change is ready.", "ref": None}
        self.assertEqual(self.moved(state="ready", pending=[], attention=accept), ("round", 0))


class HeldConflictReleasedTest(HostCase):
    """A held conflict round released waits for a person by the read the engine decided on,
    though GitHub says otherwise a moment later while it works the conflict out again."""

    def test_the_reason_comes_from_the_same_read(self):
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha="c" * 40)
        self.gh.pulls[6]["mergeable"] = True
        cfg = make_config(conflicts={"auto_resolve": False})
        held_round(self.gh, cfg, "conflicts", head="c" * 40)
        details = {**self.gh.pull(6), "mergeable": False}
        run = {"head": "c" * 40, "held_back": "conflicts"}
        step = autopilot._conflicts_released(
            self.gh, cfg, self.gh.issue(5), 6, run, [], {}, details
        )
        self.assertEqual(step["state"], "waits")
        self.assertIn("auto_resolve", step["reason"])


class StageStopTest(RoundCase):
    """`report` sends a plan, implement or fix stage that stopped at the usage limit or on a
    transient error to the engine, and carries out when it runs again or that a person
    decides. A stop of publish goes as a transient stop of the agent."""

    TRANSIENT = {"status": "error", "error": "Overloaded", "transient": True}
    HOLD = make_config(
        autopilot={"enabled": True, "labels": {"on-hold": {"hold": True}}},
        retry={"wait_minutes": [0, 15]},
    )

    def store_round(self, d=None, cfg=None, head=HEAD, published=True):
        """A plan on its way is stored as `support.plan_running` stores it, and an implement
        round of an issue with no pull request as the engine stores it, with no change. The
        other stages are stored as `RoundCase` stores them."""
        d = d or decision()
        if item_state.read(self.gh, 5)[1] is not None:
            return
        if d["action"] == "plan":
            # A hold label already on the issue would keep the plan from starting, so the plan
            # starts first and the label's `held` answer is stored after it.
            labels = self.gh.issues[5].get("labels") or []
            self.gh.issues[5]["labels"] = []
            support.plan_running(self.gh, cfg or make_config(), 5)
            self.gh.issues[5]["labels"] = labels
            if labels:
                held = host._event("held", 5, None, "held-5", reason=labels[0]["name"])
                support.store_steps(self.gh, cfg or make_config(), 5, [held])
        elif d["action"] == "implement" and d.get("pr") is None:
            doc = host.created_state(self.gh, cfg or make_config(), 5)
            rounds = {**doc["rounds"], "started": 1}
            doc.update(
                state="working", rounds=rounds, waits=[], pending=[engine_run("implement", None)]
            )
            assert item_state.write(self.gh, 5, doc, (None, None))
        else:
            RoundCase.store_round(self, d, cfg, head, published)

    def fresh(self, d, cfg):
        """Store the stage of `d` on its way as a new run's first state. The item's state is
        cleared first, as a run that starts finds none, and `again` holds the command's retry
        count, which the next stop counts from."""
        for comment in list(self.gh.issue_comments[5]):
            if item_state.PREFIX in comment["body"]:
                self.gh.issue_comments[5].remove(comment)
        self.store_round(d, cfg, published=False)
        if (d.get("retry") or 0) >= 1:
            restate(self.gh, 5, again={"transient": d["retry"]})

    def hold(self):
        """Issue 5 is in autopilot's scope with a hold label on it."""
        self.gh.issues[5].update(labels=[{"name": "on-hold"}], milestone={"number": 1})
        self.gh.add_milestone(1)

    def stop(self, result, cfg=None, d=None):
        """(outcome, requests, answers) of the engine's `step` calls for a stage whose agent
        gave `result`."""
        self.fresh(d or decision("plan"), cfg)
        self.write("nexkit-agent", "result.json", result)
        asked, answered = [], []

        def answer(name, request):
            asked.append(request)
            found = ANSWER(name, request)
            answered.append(found)
            return found

        with mock.patch.object(host.program, "call", side_effect=answer):
            outcome = self.run_report(d=d or decision("plan"), cfg=cfg, published=False, start=True)
        return outcome, asked, answered

    def test_a_limit_with_a_known_reset_waits_for_it(self):
        outcome, [request], [found] = self.stop(LIMIT)
        self.assertEqual(request["event"]["kind"], "actionFinished")
        self.assertEqual(request["event"]["result"]["limit"]["reset"], LIMIT["resume_at"])
        [wait] = [a for a in found["actions"] if a["kind"] == "wait"]
        self.assertEqual(outcome["resume"]["at"], wait["until"])
        self.assertEqual(outcome["resume_at"], wait["until"])
        self.assertIsNone(outcome["attention"])

    def test_a_run_resumed_blind_that_stops_again_gets_no_reset(self):
        blind = {**LIMIT, "reset_known": False}
        outcome, [request], [found] = self.stop(blind, d=decision("plan", resumed=True))
        self.assertIsNone(request["event"]["result"]["limit"]["reset"])
        self.assertEqual(found["state"]["attention"]["reason"], "failed")
        self.assertIsNone(outcome["resume"])
        self.assertIsNone(outcome["resume_at"])
        self.assertEqual(outcome["attention"], reports.PAUSED_REASON)
        # The first blind stop waits.
        outcome, [request], _ = self.stop(blind)
        self.assertEqual(outcome["resume"]["at"], LIMIT["resume_at"])

    def test_a_limit_that_is_not_resumed_waits_for_a_person(self):
        cfg = make_config(usage_limit={"resume": False})
        outcome, [request], _ = self.stop(LIMIT, cfg=cfg)
        self.assertIsNone(request["event"]["result"]["limit"]["reset"])
        self.assertIsNone(outcome["resume"])
        self.assertIn("It resets at", outcome["summary"])

    def test_each_wait_of_the_retry_settings_then_a_person(self):
        cfg = make_config(retry={"wait_minutes": [0, 15]})
        now = datetime.now(UTC)
        outcome, [request], _ = self.stop(self.TRANSIENT, cfg=cfg)
        self.assertEqual(outcome["outcome"], "retry")
        self.assertTrue(request["event"]["result"]["transient"])
        self.assertEqual(request["state"].get("again"), None)
        [dispatch] = self.gh.dispatches
        self.assertEqual(dispatch["inputs"]["auto"], "retry")

        # What starts the run again later is `maintain`'s run that waits for the time, not
        # the command.
        def commands():
            return [d for d in self.gh.dispatches if d["inputs"]["command"] != "resume"]

        outcome, [request], [found] = self.stop(self.TRANSIENT, cfg, decision("plan", retry=1))
        self.assertEqual(request["state"]["again"], {"transient": 1})
        self.assertTrue(request["event"]["result"]["transient"])
        [wait] = [a for a in found["actions"] if a["kind"] == "wait"]
        self.assertEqual(outcome["outcome"], "retry_waiting")
        self.assertEqual(outcome["resume"]["at"], wait["until"])
        self.assertEqual(outcome["resume"]["retry"], 2)
        at = datetime.strptime(wait["until"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        self.assertLess(abs(at - now - timedelta(minutes=15)), timedelta(minutes=1))
        self.assertEqual(len(commands()), 1)
        outcome, [request], _ = self.stop(self.TRANSIENT, cfg, decision("plan", retry=2))
        self.assertEqual(request["state"]["again"], {"transient": 2})
        self.assertTrue(request["event"]["result"]["transient"])
        self.assertEqual(outcome["outcome"], "retry_failed")
        self.assertEqual(len(commands()), 1)
        self.assertNotIn("resume", outcome)

    def test_a_job_that_ended_without_a_result_is_a_transient_stop_of_the_agent(self):
        self.write("nexkit-agent", "result.json", {})
        (self.artifacts / "nexkit-agent" / "result.json").unlink()
        self.store_round(decision("plan"), ONCE, published=False)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            outcome = self.run_report(d=decision("plan"), cfg=ONCE, published=False, start=True)
        self.assertEqual(outcome["outcome"], "retry")
        [call] = answer.call_args_list
        self.assertTrue(call.args[1]["event"]["result"]["transient"])

    def publish_stop(self, d, cfg):
        self.write("nexkit-agent", "result.json", {"status": "done", "output": {}})
        error = "git push --quiet origin failed: The requested URL returned error: 500"
        result = {"published": False, "error": error, "transient": True}
        needs = {"publish": {"outputs": {"result": json.dumps(result)}}}
        progress.start(self.gh, d)
        self.fresh(d, cfg)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            outcome = report(
                self.gh,
                d,
                cfg,
                needs,
                self.artifacts,
                workflow_ref=WORKFLOW,
                default_branch="main",
            )
        return outcome, [call.args[1] for call in answer.call_args_list], error

    def test_a_stop_of_publish_goes_to_the_engine_as_a_transient_stop(self):
        outcome, [request], error = self.publish_stop(decision(), ONCE)
        self.assertEqual(request["event"]["kind"], "actionFinished")
        self.assertTrue(request["event"]["result"]["transient"])
        self.assertEqual(request["event"]["result"]["error"], error)
        self.assertEqual(outcome["outcome"], "retry")
        self.assertEqual(len(self.gh.dispatches), 1)

    def test_a_stop_of_publish_after_the_last_wait_goes_to_a_person(self):
        outcome, [request], _ = self.publish_stop(decision(retry=1), ONCE)
        self.assertEqual(request["state"]["again"], {"transient": 1})
        self.assertEqual(outcome["outcome"], "retry_failed")
        self.assertEqual(self.gh.dispatches, [])

    def test_a_hold_the_state_holds_already_is_not_sent_and_changes_nothing_the_engine_answers(
        self,
    ):
        self.hold()
        for result, outcome in ((LIMIT, "paused"), (self.TRANSIENT, "retry")):
            with self.subTest(outcome=outcome):
                found, requests, _ = self.stop(result, cfg=self.HOLD)
                self.assertEqual(found["outcome"], outcome)
                # The stored state of the labelled issue is held already, so no `held` goes first.
                self.assertEqual([r["event"]["kind"] for r in requests], ["actionFinished"])
                self.assertTrue(requests[0]["state"]["hold"])

    def test_a_stop_the_engine_refuses_waits_for_a_person(self):
        with mock.patch.object(host, "stage_limited", side_effect=host.Refused("No.")):
            outcome, _, _ = self.stop(LIMIT)
        self.assertEqual(outcome["outcome"], "paused")
        self.assertIsNone(outcome["resume"])
        self.assertIn("refused to decide", outcome["attention"])
        with mock.patch.object(host, "stage_transient", side_effect=host.Refused("No.")):
            outcome, _, _ = self.stop(self.TRANSIENT, cfg=ONCE)
        self.assertEqual(self.gh.dispatches, [])
        self.assertNotIn(outcome["outcome"], ("retry", "retry_waiting", "retry_failed"))
        self.assertIn("refused to decide", outcome["attention"])

    def test_a_paused_fix_round_the_engine_refuses_names_the_steps_of_its_pull_request(self):
        self.gh.add_pull(6, 5, head_sha=HEAD)
        d = decision("fix", pr=6, target=6, head=HEAD)
        with mock.patch.object(host, "stage_limited", side_effect=host.Declined("No.")):
            outcome, _, _ = self.stop(LIMIT, d=d)
        self.assertEqual(outcome["outcome"], "paused")
        row = progress.find_round(self.gh.comments(6), d)[1]
        self.assertEqual(row["attention"], outcome["attention"])
        for attention in (outcome["attention"], row["attention"]):
            self.assertIn("/nexkit fix", attention)
            self.assertIn("pull request #6", attention)
            self.assertNotIn("/nexkit plan", attention)
            self.assertNotIn("/nexkit go", attention)

    PUBLISH_ERROR = "GitHub API 403: API rate limit exceeded for installation ID 1"

    def report_in_run(self, run, d, cfg, needs):
        """`report` of the stage `d`, run as the workflow run `run`: `report-wait` runs it again
        in the same run."""
        with (
            mock.patch.dict(os.environ, {"GITHUB_RUN_ID": run}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return report(
                self.gh,
                d,
                cfg,
                needs,
                self.artifacts,
                workflow_ref=WORKFLOW,
                default_branch="main",
            )

    def stopped_stage(self, name):
        """(decision, config, needs) of a stage `name` that stopped, on its way and stored: a
        transient stop of a plan, implement or fix agent, a transient stop of an implement
        round's publish and a plan's pause at the usage limit, on the default retry waits."""
        cfg = make_config()
        d = decision("plan" if name in ("plan", "limit") else "implement")
        result = LIMIT if name == "limit" else self.TRANSIENT
        needs = {}
        if name == "fix":
            self.gh.add_pull(6, 5, head_sha=HEAD)
            d = decision("fix", pr=6, target=6, head=HEAD)
        if name == "publish":
            result = {"status": "done", "output": {}}
            stop = {"published": False, "transient": True, "error": self.PUBLISH_ERROR}
            needs = {"publish": {"outputs": {"result": json.dumps(stop)}}}
        self.write("nexkit-agent", "result.json", result)
        progress.start(self.gh, d)
        self.fresh(d, cfg)
        return d, cfg, needs

    def snapshot(self):
        """The item's state, the comments on the issue and the pull request, and the dispatches
        that start a command (a run that only waits for a reset is no start of one)."""
        comments = {
            number: [(c["id"], c["body"]) for c in self.gh.issue_comments.get(number, [])]
            for number in (5, 6)
        }
        started = [d for d in self.gh.dispatches if d["inputs"]["command"] != "resume"]
        return item_state.read(self.gh, 5)[1], comments, copy.deepcopy(started)

    def test_a_report_run_again_in_the_same_run_carries_out_the_stored_stop(self):
        for name in ("plan", "implement", "fix", "publish", "limit"):
            with self.subTest(stage=name):
                self.tearDown()
                self.setUp()
                d, cfg, needs = self.stopped_stage(name)
                first = self.report_in_run("41", d, cfg, needs)
                self.assertIsNone(first["attention"])
                kept = self.snapshot()
                with mock.patch.object(host.program, "call", wraps=ANSWER) as call:
                    second = self.report_in_run("41", d, cfg, needs)
                call.assert_not_called()
                self.assertEqual(second, first)
                self.assertEqual(self.snapshot(), kept)
                self.assertIsNone(second["attention"])
                self.assertTrue(second["resume_at"])
                for comments in kept[1].values():
                    for _, body in comments:
                        self.assertNotIn("@", body)

    def test_a_report_run_again_after_a_later_event_starts_nothing(self):
        for name in ("plan", "publish", "limit"):
            with self.subTest(stage=name):
                self.tearDown()
                self.setUp()
                d, cfg, needs = self.stopped_stage(name)
                first = self.report_in_run("41", d, cfg, needs)
                self.assertTrue(first["resume_at"])
                # The wait ended and a resume ran in another run, before this run's report ran
                # again.
                doc = item_state.read(self.gh, 5)[1]
                kind = "usageLimit" if name == "limit" else "time"
                tick = host._event("tick", 5, first["resume_at"], "resume-5-later", wait="w1.1")
                tick["wait"] = host.wait_id(doc, kind)
                support.store_steps(self.gh, cfg, 5, [tick])
                moved = self.snapshot()
                self.assertEqual(moved[0]["recentEvents"][-1], "resume-5-later")
                with mock.patch.object(host.program, "call", wraps=ANSWER) as call:
                    second = self.report_in_run("41", d, cfg, needs)
                call.assert_not_called()
                self.assertIsNone(second["attention"])
                self.assertIsNone(second["resume_at"])
                self.assertIn(reports.MOVED_ON_LINE, second["summary"])
                self.assertEqual(item_state.read(self.gh, 5)[1], moved[0])
                self.assertEqual(self.snapshot()[2], moved[2])
                for comments in self.snapshot()[1].values():
                    for _, body in comments:
                        self.assertNotIn("@", body)

    def test_a_stop_of_a_state_with_none_of_this_runs_events_is_still_refused(self):
        d, cfg, _ = self.stopped_stage("implement")
        restate(self.gh, 5, pending=[])
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "41"}):
            with self.assertRaises(host.Refused):
                host.stage_transient(self.gh, cfg, d, datetime.now(UTC), "Overloaded", write=True)
            with self.assertRaises(host.Refused):
                host.stage_limited(self.gh, cfg, d, None, write=True)

    def test_a_fix_round_on_a_pull_request_keeps_its_change(self):
        d = decision("fix", pr=6, target=6, head=HEAD)
        _, [request], _ = self.stop(self.TRANSIENT, cfg=ONCE, d=d)
        self.assertEqual(request["state"]["change"], {"id": "6", "version": HEAD})
        self.assertEqual(request["state"]["state"], "fixing")

    def test_an_automatic_fix_round_that_waits_to_run_again_stays_in_its_wait(self):
        # `report` shows the round's stop too, which must not end the item that waits.
        self.gh.add_pull(6, 5, head_sha=HEAD)
        d = decision("fix", pr=6, target=6, head=HEAD, auto=True)
        cfg = make_config(retry={"wait_minutes": [15]})
        self.write("nexkit-agent", "result.json", self.TRANSIENT)
        progress.start(self.gh, d)
        self.fresh(d, cfg)
        doc = item_state.read(self.gh, 5)[1]
        restate(self.gh, 5, rounds={**doc["rounds"], "counted": 1, "automatic": True})
        outcome = self.run_report(d=d, cfg=cfg, published=False)
        self.assertEqual(outcome["outcome"], "retry_waiting")
        doc = item_state.read(self.gh, 5)[1]
        self.assertEqual(doc["state"], "fixing")
        self.assertEqual([w["for"] for w in doc["waits"]], ["time"])
        self.assertIsNone(doc["attention"])


# The positions of the stage-stop rounds that a stop makes fail, as (scenario, status, method, n),
# each with its cause. The plan is that it stays empty.
STAGE_KNOWN = {}


class StageStopStoppedTest(RoundCase):
    """`report` stopped at any of its GitHub calls after a stage stop, then run again in the same
    run, as `report-wait` runs it, leaves a stop that runs its command again once after the wait,
    mentions nobody and, when it was stopped, ends as one that nothing stopped. The resume runs
    are played before and after the wait, as the item's queue runs them."""

    # A frozen clock, so that the stored wait and the round's comment hold the same time in each
    # replay. It is before the usage limit's reset, which `LIMIT` gives.
    AT = datetime(2026, 10, 11, 4, 0, 0, tzinfo=UTC)
    TIME = "%Y-%m-%dT%H:%M:%SZ"
    PUBLISH_ERROR = StageStopTest.PUBLISH_ERROR
    TRANSIENT = StageStopTest.TRANSIENT
    # (stage's decision, the agent's result, whether publish stopped, the command that runs again)
    SCENARIOS = {
        "plan_publish": ("plan", None, True, "plan"),
        "implement_publish": ("implement", None, True, "go"),
        "fix_publish": ("fix", None, True, "fix"),
        "implement_agent": ("implement", TRANSIENT, False, "go"),
        "plan_limit": ("plan", LIMIT, False, "plan"),
    }
    ERRORS = ReportStoppedTest.ERRORS
    swept = None
    store_round = StageStopTest.store_round
    fresh = StageStopTest.fresh

    def stage(self, scenario):
        """(decision, configuration, needs) of the stage of `scenario`, on its way and stored."""
        action, result, publish, _ = self.SCENARIOS[scenario]
        d = decision(action)
        if action == "fix":
            self.gh.add_pull(6, 5, head_sha=HEAD)
            d = decision("fix", pr=6, target=6, head=HEAD)
        needs = {}
        if publish:
            result = {"status": "done", "output": {}}
            stop = {"published": False, "transient": True, "error": self.PUBLISH_ERROR}
            needs = {"publish": {"outputs": {"result": json.dumps(stop)}}}
        cfg = make_config()
        self.write("nexkit-agent", "result.json", result)
        progress.start(self.gh, d)
        self.fresh(d, cfg)
        return d, cfg, needs

    def started(self):
        """The dispatches that start a command: a run that only waits for a reset or sends a step
        starts none."""
        return [
            d["inputs"]
            for d in self.gh.dispatches
            if d["inputs"]["command"] not in ("resume", "step")
        ]

    def bodies(self):
        return {n: [c["body"] for c in self.gh.comments(n)] for n in (5, 6)}

    def play(self, scenario, at=None, error=None):
        """The stage of `scenario` on a new fake, with `report` stopped at call `at` (a method and
        the n-th call of it) by `error` and run again when that stopped it. Then the resume runs
        before and after the wait."""
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        found = {"stopped": False, "error": None}
        with support.frozen_clock(self.AT):
            d, cfg, needs = self.stage(scenario)
            stopping = support.Stopping(self.gh, at, error)

            def run(gh, run_id):
                with (
                    mock.patch.dict(os.environ, {"GITHUB_RUN_ID": run_id}),
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    return report(
                        gh,
                        d,
                        cfg,
                        needs,
                        self.artifacts,
                        workflow_ref=WORKFLOW,
                        default_branch="main",
                    )

            try:
                try:
                    found["outcome"] = run(stopping, "4242")
                except Exception:  # The job failed: `report-wait` runs it again in the same run.
                    found["stopped"] = True
                    found["outcome"] = run(self.gh, "4242")
                found["calls"] = stopping.calls
                found["reported"] = (item_state.read(self.gh, 5)[1], self.bodies())
                found["before_wait"] = self.started()
                until = datetime.strptime(found["outcome"]["resume_at"], self.TIME)
                until = until.replace(tzinfo=UTC)
                with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "4343"}):
                    play_resume(self.gh, cfg, until - timedelta(minutes=1))
                    found["before"] = self.started()
                    play_resume(self.gh, cfg, until + timedelta(minutes=1))
                found["after"] = self.started()
            except Exception as raised:  # One position that breaks does not stop the sweep.
                found["error"] = f"{type(raised).__name__}: {raised}"
        found.setdefault("calls", stopping.calls)
        found["state"] = item_state.read(self.gh, 5)[1]
        found["comments"] = self.bodies()
        return found

    def fails(self, replay, clean, scenario):
        """Why `replay` does not leave a stage stop that runs its command again once after the
        wait, as a list: empty when it does."""
        why = []
        if replay["error"]:
            why.append(replay["error"])
            return why
        command = self.SCENARIOS[scenario][3]
        if replay["before_wait"] or replay["before"]:
            why.append("a command started before the wait ended")
        [expected] = clean["after"]
        if replay["after"] != [expected] or expected["command"] != command:
            why.append(f"the command did not start once after the wait: {replay['after']}")
        for bodies in replay["comments"].values():
            for body in bodies:
                if "@" in body:
                    why.append("a comment mentions someone")
                if host.UNFIT_DO in shown(body):
                    why.append("a comment holds the step to report a NexKit bug")
        if replay["outcome"]["attention"]:
            why.append(f"a person is needed: {replay['outcome']['attention']}")
        if replay["stopped"] and (
            replay["state"] != clean["state"] or replay["comments"] != clean["comments"]
        ):
            why.append("the state or the comments differ from a stop that nothing interrupted")
        return why

    def sweep(self):
        """Every replay, by (scenario, status, method, n), played once for the class: its result
        and why it fails, as a list."""
        if type(self).swept is None:
            found = {}
            for scenario in self.SCENARIOS:
                clean = self.play(scenario)
                again = self.play(scenario)
                for field in again:
                    self.assertEqual(clean[field], again[field], f"{scenario} {field}")
                for index, method in enumerate(clean["calls"]):
                    at = (method, clean["calls"][:index].count(method))
                    for status, make in self.ERRORS.items():
                        replay = self.play(scenario, at, make())
                        found[(scenario, status, *at)] = {
                            "replay": replay,
                            "why": self.fails(replay, clean, scenario),
                        }
            type(self).swept = found
        return type(self).swept

    def test_each_round_waits_and_starts_its_command_after_the_wait(self):
        for scenario, (_, _, _, command) in self.SCENARIOS.items():
            with self.subTest(scenario=scenario):
                clean = self.play(scenario)
                self.assertIsNone(clean["error"])
                self.assertIn(clean["outcome"]["outcome"], ("retry_waiting", "paused"))
                self.assertEqual(clean["before_wait"], [])
                self.assertEqual(clean["before"], [])
                [started] = clean["after"]
                self.assertEqual(started["command"], command)

    @staticmethod
    def failing_first_read(error):
        """A `host.stored_or_unread` that raises `Unread` from `error` on its first call only."""
        read, reads = host.stored_or_unread, []

        def failing(*args, **kwargs):
            reads.append(args)
            if len(reads) == 1:
                raise host.Unread("x") from error
            return read(*args, **kwargs)

        return failing

    def test_a_stop_at_the_state_read_of_a_stage_stop_fails_the_report_and_runs_again(self):
        error = GitHubError(403, "API rate limit exceeded for installation ID 1")
        for scenario in ("implement_publish", "plan_limit"):
            with self.subTest(scenario=scenario):
                clean = self.play(scenario)
                self.gh = FakeGitHub()
                self.gh.add_issue(5)
                with support.frozen_clock(self.AT):
                    d, cfg, needs = self.stage(scenario)
                    failing = self.failing_first_read(error)
                    with mock.patch.object(host, "stored_or_unread", side_effect=failing):
                        with self.assertRaises(GitHubError) as raised:
                            self.report_in_run("4242", d, cfg, needs)
                    self.assertIs(raised.exception, error)
                    again = self.report_in_run("4242", d, cfg, needs)
                self.assertIsNone(again["attention"])
                for bodies in self.bodies().values():
                    for body in bodies:
                        self.assertNotIn("@", body)
                self.assertEqual(again["resume_at"], clean["outcome"]["resume_at"])
                self.assertEqual(item_state.read(self.gh, 5)[1], clean["reported"][0])
                self.assertEqual(self.bodies(), clean["reported"][1])
                until = datetime.strptime(again["resume_at"], self.TIME).replace(tzinfo=UTC)
                with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "4343"}):
                    play_resume(self.gh, cfg, until + timedelta(minutes=1))
                self.assertEqual(self.started(), clean["after"])

    report_in_run = StageStopTest.report_in_run

    def test_a_stop_at_the_state_read_after_the_update_of_a_branch_fails_the_report_and_runs_again(
        self,
    ):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.gh.compares[(self.gh.branch_sha("main"), HEAD)] = {"behind_by": 1}
        error = GitHubError(403, "API rate limit exceeded for installation ID 1")
        output = "09:00:00 restoring in 3s\n"
        self.write(
            "nexkit-agent",
            "result.json",
            {
                "stage": "implement",
                "status": "error",
                "error": f"Setup command `dotnet restore` failed with exit code 1:\n{output}",
                "transient": True,
                "setup": {"run": "dotnet restore", "exit_code": 1, "output": output},
            },
        )
        cfg = make_config(notify=["olivia"], conflicts={"auto_resolve": True})
        d = decision("fix", pr=6, target=6, head=HEAD, auto=True, note="Merge main.")
        progress.start(self.gh, d)
        self.fresh(d, cfg)
        stage_transient, read = host.stage_transient, host.stored_or_unread
        state = {"updating": False}

        def answering(*args, **kwargs):
            answer = stage_transient(*args, **kwargs)
            state["updating"] = answer == ("update",)
            return answer

        def failing(*args, **kwargs):
            # The first read after the stage stop answered "update" is `setup_updated`'s.
            if state["updating"]:
                state["updating"] = False
                raise host.Unread("x") from error
            return read(*args, **kwargs)

        with (
            mock.patch.object(host, "stage_transient", side_effect=answering),
            mock.patch.object(host, "stored_or_unread", side_effect=failing),
        ):
            with self.assertRaises(GitHubError) as raised:
                self.report_in_run("4242", d, cfg, {})
        self.assertIs(raised.exception, error)
        self.assertEqual(self.gh.updated, [(6, HEAD)])
        again = self.report_in_run("4242", d, cfg, {})
        self.assertIsNone(again["attention"])
        # The first try failed before it stored the update's result, so the second try updates
        # the branch again, and starts the fix once.
        [started] = self.started()
        self.assertEqual(started["command"], "fix")
        for bodies in self.bodies().values():
            for body in bodies:
                self.assertNotIn("@", body)
                self.assertNotIn(host.UNFIT_DO, shown(body))

    def test_a_report_stopped_at_any_call_after_a_stage_stop_runs_the_command_after_the_wait(
        self,
    ):
        for key, found in self.sweep().items():
            if key in STAGE_KNOWN:
                continue
            with self.subTest(key=key):
                self.assertEqual(found["why"], [])

    def test_each_listed_stage_position_is_recorded_and_still_fails(self):
        swept = self.sweep()
        for key, reason in STAGE_KNOWN.items():
            with self.subTest(key=key):
                self.assertTrue(reason.startswith("not filed yet:"))
                self.assertTrue(key in swept, "the round no longer makes this call")
                self.assertTrue(swept[key]["why"], "this position passes now")


class ResumeTest(ReportCase):
    """The `step` that `maintain.resume_paused` sends for each due resume sends its tick to the
    engine, a hold on the issue included, and starts the command when the engine runs it."""

    NOW = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
    STATES = {"plan": "planning", "go": "working", "fix": "fixing", "review": "reviewing"}

    def paused(self, command="plan", at="2026-10-11T04:40:00Z", **resume):
        """A run of `command` that paused until `at`, and the resume that it left: the run
        comment that `maintain.resume_paused` reads, and the pause that `resume` stores."""
        self.command, self.at, self.retry = command, at, resume.get("retry")
        record = {"command": command, "number": 5, "note": "", "auto": "resume", "at": at}
        run = {"url": "https://x/runs/1", "command": command, "status": "paused"}
        if command == "review":
            # A round that paused at its review, which is stored as `reviewing`.
            run["verdict"] = "paused"
        run["resume"] = {**record, **resume}
        comment = self.gh.comment(5, render_run(run, "⏸️ Paused."))
        # Paused shortly before `NOW`.
        comment["created_at"] = "2026-10-11T04:30:00Z"
        return comment

    def store_paused(self, cfg):
        """The state of the paused run, as the engine stored it before the pause: the stage
        of its command, with the wait that the pause set, `time` after a transient error and
        `usageLimit` otherwise, and `again` counts its retries. A fix or review keeps its
        change."""
        doc = host.created_state(self.gh, cfg, 5)
        wait = {"id": "w1.1", "for": "time" if self.retry else "usageLimit", "until": self.at}
        doc.update(state=self.STATES[self.command], pending=[], waits=[{**wait, "on": None}])
        if self.retry:
            doc["again"] = {"transient": self.retry}
        if self.command in ("fix", "review"):
            doc["change"] = {"id": "6", "version": HEAD}
        assert item_state.write(self.gh, 5, doc, (None, None))

    def resume(self, cfg=None):
        """The resume run's step, on the state that the item's first run stored before the
        pause, as of `NOW`. A `close` stores nothing: the engine refuses it before it reads a
        state."""
        cfg = cfg or make_config()
        if self.command != "close":
            self.store_paused(cfg)
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            lines, _ = play_resume(self.gh, cfg, self.NOW)
        return lines, [call.args[1] for call in answer.call_args_list]

    def test_a_run_paused_under_a_hold_starts_again_at_its_time(self):
        self.gh.issues[5].update(labels=[{"name": "on-hold"}], milestone={"number": 1})
        self.gh.add_milestone(1)
        cfg = pilot(labels={"on-hold": {"hold": True}})
        self.paused()
        lines, requests = self.resume(cfg)
        self.assertEqual(lines, ["Resumed /nexkit plan on #5."])
        # The stored state already holds the label, so no `held` goes first.
        self.assertEqual([r["event"]["kind"] for r in requests], ["tick"])
        self.assertTrue(requests[0]["state"]["hold"])
        self.assertEqual(requests[0]["state"]["waits"][0]["for"], "usageLimit")
        [dispatch] = self.gh.dispatches
        self.assertEqual(dispatch["inputs"]["command"], "plan")

    def test_each_command_runs_its_stage_again(self):
        for command, state in (
            ("plan", "planning"),
            ("go", "working"),
            ("fix", "fixing"),
            ("review", "reviewing"),
        ):
            with self.subTest(command=command):
                self.setUp()
                self.paused(command)
                _, [request] = self.resume()
                self.assertEqual(request["state"]["state"], state)
                [dispatch] = self.gh.dispatches
                self.assertEqual(dispatch["inputs"]["command"], command)

    def test_a_run_waiting_after_a_transient_error_waits_for_a_time(self):
        self.paused(retry=2, auto="retry:2")
        _, [request] = self.resume()
        self.assertEqual(request["state"]["waits"][0]["for"], "time")
        self.assertEqual(request["state"]["again"], {"transient": 2})
        self.assertEqual(len(self.gh.dispatches), 1)

    def test_a_command_nexkit_never_writes_waits_for_a_person(self):
        self.paused("close")
        lines, requests = self.resume()
        self.assertEqual(requests, [])
        self.assertEqual(self.gh.dispatches, [])
        self.assertIn("Did not resume /nexkit close on #5", lines[0])
        [run] = self.gh.run_comments(5)
        self.assertEqual(run["run"]["status"], "failure")
        self.assertNotIn("resume", run["run"])
        self.assertIn("refused to decide", run["run"]["attention"])


class ChangeSeenTest(RoundCase):
    """What the merge finds about a pull request is an observation the engine ends the item
    with, or checks: `change_seen` sends it and never fakes the merge's result. The stored
    state holds whether the merge waits for required checks or has its accept pending."""

    HEAD = "c" * 40

    def stored(self, waiting=False, cfg=None):
        """Store pull request 6's merge as the engine leaves it: `accepting` with its required
        checks waited for, or with its accept pending. Gives the configuration it is decided on."""
        cfg = cfg or make_config(merge={"auto": True})
        self.gh.issue_comments[5] = []
        self.store_round(cfg=cfg)
        if waiting:
            wait = {"id": "w1.1", "for": "requiredChecks", "until": None, "on": None}
            restate(self.gh, 5, state="accepting", pending=[], waits=[wait], observed=None)
        else:
            version_ = item_state.read(self.gh, 5)[1]["change"]["version"]
            accept = {"id": "a1.1", "next": None, "kind": "accept", "by": "engine"}
            accept["changeVersion"] = version_
            restate(self.gh, 5, state="accepting", pending=[accept])
        return cfg

    def seen(self, merged=False, empty=False, version=None, waiting=False, cfg=None):
        cfg = self.stored(waiting, cfg)
        seen = {"version": version or self.HEAD, "merged": merged, "empty": empty}
        return host.change_seen(self.gh, cfg, 5, 6, seen)

    def each(self, **kwargs):
        """The answers for a merge that waits and for one whose accept is pending."""
        return [self.seen(waiting=waiting, **kwargs) for waiting in (False, True)]

    def test_a_pull_request_a_person_merged_ends_the_item_as_accepted(self):
        self.assertEqual(self.each(merged=True), ["accepted", "accepted"])

    def test_a_change_the_base_branch_holds_ends_the_item_without_a_change(self):
        self.assertEqual(self.each(empty=True), ["noChange", "noChange"])

    def test_a_push_while_the_merge_waits_is_checked(self):
        self.assertEqual(self.each(version="d" * 40), ["review", "review"])

    def test_the_merge_sends_an_observation_and_no_result(self):
        cfg = self.stored()
        seen = {"version": self.HEAD, "merged": True, "empty": False}
        with mock.patch.object(host, "step", wraps=host.step) as step:
            host.change_seen(self.gh, cfg, 5, 6, seen)
        [event] = [call.args[1] for call in step.call_args_list]
        self.assertEqual(event["kind"], "changeObserved")
        self.assertEqual(
            (event["changeId"], event["merged"], event["conflicts"]), ("6", True, False)
        )
        self.assertRegex(event["id"], r"^seen-6-c{40}-r\d+$")

    def test_an_observation_that_ends_nothing_and_changes_nothing_is_refused(self):
        with self.assertRaises(host.Refused):
            self.seen()
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            with self.assertRaises(host.Refused):
                self.seen(merged=True)


class NoChangeFoundTest(RoundCase):
    """An implement round that finds no change is needed, and a fix round whose base branch
    already holds its change, close only when the engine ends the item as `noChange`. Both
    decide on the item's stored state alone, which holds the round that is on its way."""

    def setUp(self):
        super().setUp()
        self.cfg = make_config()

    def start(self, action="implement"):
        """Start the round and store the item's state, as a run in its group does. An implement
        round runs only while no NexKit pull request is open, so pull request 6 is closed for
        it. The round's run is the engine's pending action of its stage (`engine_run`), and an
        implement round has no change yet."""
        os.environ["GITHUB_RUN_ID"] = str(next(self.run_ids))
        if action == "implement":
            self.gh.pulls[6]["state"] = self.gh.issues[6]["state"] = "closed"
            d = decision()
        else:
            d = decision("fix", pr=6, target=6, head=HEAD)
        progress.start(self.gh, d)
        if action == "implement":
            rounds = {**seed(self.gh, self.cfg, 5)[1]["rounds"], "started": 1}
            pending = [engine_run("implement", None)]
            fields = {"state": "working", "change": None, "waits": [], "attention": None}
            doc = restate(self.gh, 5, **fields, pending=pending, rounds=rounds)
        else:
            self.store_round(d, self.cfg, published=False)
            doc = item_state.read(self.gh, 5)[1]
        return doc, d

    def implement(self):
        doc, _ = self.start()
        self.assertEqual(doc["state"], "working")
        self.assertEqual([a["kind"] for a in doc["pending"]], ["runAgent"])
        return doc

    def fix(self):
        doc, d = self.start("fix")
        self.assertEqual(doc["state"], "fixing")
        return doc, {"issue": 5, "pr": 6, "head": HEAD}

    def test_the_implement_round_ends_the_item_on_the_stored_state(self):
        doc = self.implement()
        with mock.patch.object(host, "step", wraps=host.step) as step:
            found = host.no_change_found(
                self.gh, self.cfg, {"issue": 5}, "Fixed by 8b9cb87.", write=True
            )
        self.assertEqual(found, "noChange")
        [call] = step.call_args_list
        self.assertEqual(call.args[0], doc)
        event = call.args[1]
        self.assertEqual(event["kind"], "actionFinished")
        self.assertEqual(event["result"]["output"]["no_change"], "Fixed by 8b9cb87.")
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual((stored["revision"], stored["state"]), (doc["revision"] + 1, "noChange"))
        self.assertIn("close", [action["kind"] for action in stored["pending"]])

    def test_the_fix_round_ends_the_item_on_the_stored_state(self):
        doc, decided = self.fix()
        with mock.patch.object(host, "step", wraps=host.step) as step:
            self.assertEqual(host.on_base_found(self.gh, self.cfg, decided, write=True), "noChange")
        [call] = step.call_args_list
        self.assertEqual(call.args[0], doc)
        self.assertEqual(call.args[0]["state"], "fixing")
        event = call.args[1]
        self.assertEqual(
            (event["kind"], event["changeId"], event["empty"], event["merged"]),
            ("changeObserved", "6", True, False),
        )
        stored = item_state.read(self.gh, 5)[1]
        self.assertEqual((stored["revision"], stored["state"]), (doc["revision"] + 1, "noChange"))
        self.assertIn("close", [action["kind"] for action in stored["pending"]])

    def test_the_implement_round_stores_the_engine_s_answer_only_with_write(self):
        self.implement()
        before = copy.deepcopy(self.gh.comments(5))
        found = host.no_change_found(self.gh, self.cfg, {"issue": 5}, "Fixed by 8b9cb87.")
        self.assertEqual(found, "noChange")
        self.assertEqual(self.gh.comments(5), before)

    def test_the_fix_round_stores_the_engine_s_answer_only_with_write(self):
        _, decided = self.fix()
        before = copy.deepcopy(self.gh.comments(5))
        self.assertEqual(host.on_base_found(self.gh, self.cfg, decided), "noChange")
        self.assertEqual(self.gh.comments(5), before)

    def test_no_configuration_is_refused_before_anything_is_written(self):
        self.implement()
        before = copy.deepcopy(self.gh.comments(5))
        with self.assertRaises(host.Refused):
            host.no_change_found(self.gh, None, {"issue": 5}, "Fixed.")
        with self.assertRaises(host.Refused):
            host.on_base_found(self.gh, None, {"issue": 5, "pr": 6, "head": HEAD})
        self.assertEqual(self.gh.comments(5), before)

    def test_an_answer_that_ends_nothing_is_refused(self):
        self.implement()
        # An empty finding is no finding: the engine publishes the round's change.
        with self.assertRaises(host.Refused):
            host.no_change_found(self.gh, self.cfg, {"issue": 5}, "")

    def test_an_answer_of_the_engine_that_is_no_end_is_refused(self):
        self.implement()
        for call in (
            lambda: host.no_change_found(self.gh, self.cfg, {"issue": 5}, "Fixed."),
            lambda: host.on_base_found(self.gh, self.cfg, {"issue": 5, "pr": 6, "head": HEAD}),
        ):
            with mock.patch.object(host.program, "call", return_value={"error": "no"}):
                with self.assertRaises(host.Refused):
                    call()


class PlanRecordPartsTest(TestCase):
    """What a new plan's `part` and `changed` become in the plan comment's record and in the
    plan result that the host rebuilds from it, so that a revised split reaches the engine."""

    POLICIES = {"planApproval": "autoWhenClean", "splits": True, "reviseSplits": True}
    WRITER = {"id": "w", "role": "writer"}

    def test_the_record_keeps_part_and_changed_only_of_a_valid_part(self):
        entries = [
            {"title": "A", "part": 3, "changed": True},
            {"title": "B", "part": 4},
            {"title": "C", "part": 5, "changed": 1},
            {"title": "D", "part": 0, "changed": True},
            {"title": "E", "part": -1, "changed": True},
            {"title": "F", "part": True, "changed": True},
            {"title": "G", "part": "3", "changed": True},
            {"title": "H", "changed": True},
        ]
        split = plan_record({"too_large": True, "split": entries})["split"]
        self.assertEqual(
            [(e.get("part"), e.get("changed")) for e in split],
            [(3, True), (4, None), (5, None)] + [(None, None)] * 5,
        )

    def test_the_record_keeps_prerequisites_as_distinct_positive_integers_at_most_ten(self):
        entries = [
            {"title": "A", "prerequisites": [3, True, -1, 0, "4", 5.5, 3, 7, None]},
            {"title": "B", "prerequisites": 3},
            {"title": "C", "prerequisites": []},
            {"title": "D"},
            {"title": "E", "prerequisites": list(range(1, 20))},
        ]
        split = plan_record({"too_large": True, "split": entries})["split"]
        self.assertEqual(split[0]["prerequisites"], [3, 7])
        self.assertEqual(split[4]["prerequisites"], list(range(1, 11)))
        # An entry with none keeps no field, so a record from before it stays as it was.
        for entry in split[1:4]:
            self.assertNotIn("prerequisites", entry)

    def test_the_record_keeps_the_plans_own_prerequisites_as_checked_numbers(self):
        record = plan_record({"prerequisites": [3, True, -1, "4", 3, 7]})
        self.assertEqual(record["prerequisites"], [3, 7])
        self.assertEqual(
            plan_record({"prerequisites": list(range(1, 20))})["prerequisites"],
            list(range(1, 11)),
        )
        for output in ({}, {"prerequisites": []}, {"prerequisites": 3}):
            self.assertNotIn("prerequisites", plan_record(output))

    def test_the_result_carries_part_and_changed_of_a_kept_part_only(self):
        record = {
            "too_large": True,
            "split": [
                {"title": "A", "part": 3, "changed": True},
                {"title": "B", "part": 4},
                {"title": "C", "part": 0, "changed": True},
                {"title": "D", "part": True, "changed": True},
                {"title": "E"},
            ],
        }
        parts = host.plan_output({}, record, {})["split"]
        self.assertEqual(
            [(e.get("part"), e.get("changed")) for e in parts],
            [(3, True), (4, False)] + [(None, None)] * 3,
        )
        old = host.plan_output({}, {"too_large": True, "split": [{"title": "A"}]}, {})["split"]
        self.assertNotIn("part", old[0])

    def test_a_revised_plan_reaches_the_engine_with_what_it_adds_changes_and_drops(self):
        parts = [{"item": "43", "state": "accepted"}, {"item": "44", "state": None}]
        state = example("split", parts=[*parts, {"item": "45", "state": None}])
        entries = [
            {"title": "The schemas", "part": 43},
            {"title": "The step, rewritten", "part": 44, "changed": True},
            {"title": "The docs", "depends_on": [2]},
        ]
        plan = {**copy.deepcopy(FIXTURES["planSplit"]), "split": entries}

        def send(state, event, n):
            event = {**event_of(event, state, 1), "id": f"e{n}", "item": state["item"]}
            request = {
                "protocol": 1,
                "call": "step",
                "state": state,
                "event": event,
                "policies": self.POLICIES,
            }
            answer = engine.answer(request)
            self.assertNotIn("error", answer)
            return answer["state"], answer["actions"]

        planning, _ = send(state, {"kind": "commented", "by": self.WRITER}, 1)
        self.assertEqual(planning["state"], "planning")
        for lossy in (False, True):
            output = copy.deepcopy(plan)
            record = plan_record(output)
            if lossy:
                # What the record kept before: no `part`, so every entry is a new part.
                for entry in record["split"]:
                    entry.pop("part", None)
                    entry.pop("changed", None)
            result = host.plan_output({}, record, {})
            new, actions = send(planning, finished(planning, result), 2)
            [create] = [a for a in actions if a["kind"] == "createParts"]
            if lossy:
                self.assertEqual(len(create["parts"]), 3)
                self.assertEqual(create["change"], [])
                continue
            self.assertEqual([part["key"] for part in create["parts"]], [3])
            self.assertEqual([c["item"] for c in create["change"]], ["44"])
            self.assertEqual(create["drop"], [{"item": "45"}])
            self.assertEqual(new["state"], "split")


class PartEndedTest(RoundCase):
    """A part that NexKit merged ends its parent only as the engine decides it on the parent's
    stored state, under `parentEnd`: `close_parent_issues` on gives `whenPartAccepted`, off gives
    `person`. Each test stores the parent's state while its parts are open, as the run that
    split it did, and then closes parts on GitHub."""

    def setUp(self):
        super().setUp()
        self.gh.add_issue(1, title="Epic")
        self.cfg = make_config(close_parent_issues=True)

    def parts(self, *numbers):
        """Sub-issues of the parent 1: issue 5 and each of `numbers`, all open, and the
        parent's state stored as its split leaves it while they are."""
        for number in (5, *numbers):
            if number != 5:
                self.gh.add_issue(number)
            self.gh.parents[number] = 1
        return split_stored(self.gh, self.cfg, 1)

    def close(self, number, reason="completed"):
        self.gh.issues[number].update(state="closed", state_reason=reason)

    def ended(self, part=5, state="accepted", cfg=None, write=False):
        subs = self.gh.sub_issues(1)
        return host.part_ended(self.gh, cfg or self.cfg, 1, subs, part, state, write=write)

    def test_the_parent_closes_when_every_part_ended_and_one_was_completed(self):
        self.parts(20, 21)
        for number, reason in ((5, "not_planned"), (20, "completed"), (21, "not_planned")):
            self.close(number, reason)
        before = item_state.read(self.gh, 1)
        comments = copy.deepcopy(self.gh.comments(1))
        # The end of the part that closed last answers for the earlier ones too, as a preview.
        self.assertEqual(self.ended(21, "dropped"), "close")
        self.assertEqual(item_state.read(self.gh, 1), before)
        self.assertEqual(self.gh.comments(1), comments)

    def test_the_end_of_an_earlier_part_that_never_reached_the_parent_still_counts(self):
        self.parts(20)
        self.close(5)
        self.close(20)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            self.assertEqual(self.ended(20), "close")
        sent = [call.args[1] for call in step.call_args_list]
        ends = [(e["kind"], e["part"]) for e in sent]
        self.assertEqual(ends, [("partEnded", "5"), ("partEnded", "20")])
        self.assertEqual(step.call_args_list[-1].args[2]["parentEnd"], "whenPartAccepted")

    def test_the_parent_stays_while_a_part_is_open(self):
        self.parts(20)
        self.close(5)
        self.assertEqual(self.ended(), "stays")

    def test_a_person_decides_when_no_part_was_completed(self):
        self.parts(20)
        self.close(5, "not_planned")
        self.close(20, "not_planned")
        with mock.patch.object(host, "step", wraps=host.step) as step:
            self.assertEqual(self.ended(20, "dropped"), "person")
        self.assertEqual(step.call_args.args[1]["part"], "20")

    def test_without_close_parent_issues_the_engine_gets_person_and_a_person_decides(self):
        self.parts(20)
        self.close(5)
        self.close(20)
        off = make_config(close_parent_issues=False)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            self.assertEqual(self.ended(20, cfg=off), "person")
            self.assertEqual(step.call_args.args[2]["parentEnd"], "person")
            self.assertEqual(self.ended(20, cfg=self.cfg), "close")
            self.assertEqual(step.call_args.args[2]["parentEnd"], "whenPartAccepted")

    def waiting(self, *numbers, state="awaitingApproval"):
        """The parent 1, stored with no split and waiting for a person, and the sub-issues 5 and
        each of `numbers`, all open: an issue that was split by hand after it was planned."""
        seed(self.gh, self.cfg, 1)
        restate(self.gh, 1, state=state)
        for number in (5, *numbers):
            if number != 5:
                self.gh.add_issue(number)
            self.gh.parents[number] = 1

    def state(self, text="/nexkit split #5 #20 #21"):
        return self.gh.human_comment(1, text)

    def test_a_split_that_a_writer_stated_is_stored_with_its_parts_and_ends_the_parent(self):
        self.waiting(20, 21)
        self.state()
        for number in (5, 20, 21):
            self.close(number)
        self.assertEqual(self.ended(21, write=True), "close")
        _, doc = item_state.read(self.gh, 1)
        self.assertEqual(doc["state"], "accepted")
        self.assertEqual([p["item"] for p in doc["parts"]], ["5", "20", "21"])

    def test_the_first_end_of_the_row_carries_the_stated_parts_and_no_other(self):
        self.waiting(20, 21)
        self.state()
        self.close(5)
        self.close(21)
        with mock.patch.object(host, "step", wraps=host.step) as step:
            self.assertEqual(self.ended(21), "stays")
        sent = [call.args[1] for call in step.call_args_list]
        self.assertEqual([e["part"] for e in sent], ["5", "21"])
        self.assertEqual(sent[0]["stated"], ["5", "20", "21"])
        self.assertNotIn("stated", sent[1])

    def test_an_open_sub_issue_that_the_statement_does_not_name_keeps_the_parent_open(self):
        self.waiting(20, 21)
        self.state("/nexkit split #5 #20")
        self.close(5)
        self.close(20)
        before = item_state.read(self.gh, 1)
        with mock.patch.object(host, "step") as step:
            self.assertEqual(self.ended(20, write=True), "stays")
        step.assert_not_called()
        self.assertEqual(item_state.read(self.gh, 1), before)

    def test_a_stored_split_keeps_its_own_parts_whatever_a_comment_says(self):
        self.parts(20)
        self.state("/nexkit split #5")
        self.close(5)
        self.assertEqual(self.ended(5), "stays")

    def test_a_parent_with_no_valid_statement_is_left_to_a_person(self):
        self.waiting(20)
        self.close(5)
        self.close(20)
        with self.assertRaises(host.Refused) as refused:
            self.ended()
        self.assertTrue(
            str(refused.exception).startswith(
                "The parent's stored state holds no split, so a person decides its end."
            )
        )
        self.assertIn("`/nexkit split`", str(refused.exception))
        self.state("/nexkit split #5 #99")
        with self.assertRaises(host.Refused) as refused:
            self.ended()
        counts = "Its latest `/nexkit split` does not count: #99 is not a sub-issue"
        self.assertIn(counts, str(refused.exception))

    def test_a_statement_of_someone_who_cannot_write_is_not_taken(self):
        self.waiting(20)
        self.gh.human_comment(1, "/nexkit split #5 #20", "bob")
        self.close(5)
        self.close(20)
        with self.assertRaises(host.Refused):
            self.ended()

    def test_a_parent_with_a_change_or_a_final_state_does_not_take_the_statement(self):
        self.waiting(20, state="noChange")
        self.state("/nexkit split #5 #20")
        self.close(5)
        before = item_state.read(self.gh, 1)
        with self.assertRaises(host.Refused) as refused:
            self.ended(write=True)
        found = str(refused.exception)
        self.assertIn("The engine did not take the split that a writer stated", found)
        self.assertIn("`noChange`", found)
        self.assertEqual(item_state.read(self.gh, 1), before)

    def test_a_list_that_misses_the_part_still_counts_it(self):
        self.parts()
        self.close(5)
        found = host.part_ended(self.gh, self.cfg, 1, [], 5, "accepted")
        self.assertEqual(found, "close")

    def test_record_part_end_stores_one_row_in_the_parents_state(self):
        self.parts(20)
        self.close(5)
        self.close(20)
        _, before = item_state.read(self.gh, 1)
        lines = maintain.record_part_end(self.gh, self.cfg, {"issue": 1, "part": 5})
        self.assertIn("close", lines[0])
        _, after = item_state.read(self.gh, 1)
        # Both ends, a sibling's and the part's own, are one write.
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual(
            after["parts"],
            [{"item": "5", "state": "accepted"}, {"item": "20", "state": "accepted"}],
        )

    def test_a_sibling_s_end_after_the_parents_close_was_stored_and_done_still_closes(self):
        self.parts(20)
        self.close(5)
        maintain.record_part_end(self.gh, self.cfg, {"issue": 1, "part": 5})
        self.close(20)
        self.gh.issues[1].update(state="closed", state_reason="completed")
        maintain.record_part_end(self.gh, self.cfg, {"issue": 1, "part": 20})
        _, doc = item_state.read(self.gh, 1)
        self.assertEqual((doc["state"], doc["pending"]), ("accepted", []))
        before = item_state.read(self.gh, 1)
        self.assertEqual(self.ended(5), "close")
        lines = maintain.record_part_end(self.gh, self.cfg, {"issue": 1, "part": 5})
        self.assertIn("close", lines[0])
        self.assertEqual(item_state.read(self.gh, 1), before)

    def test_a_parent_with_an_eleventh_sub_issue_stays_while_it_is_open(self):
        numbers = range(20, 20 + MOST["split"])
        doc = self.parts(*numbers)
        self.assertEqual(len(doc["parts"]), MOST["split"])
        for number in (5, *numbers[:-1]):
            self.close(number)
        before = item_state.read(self.gh, 1)
        self.assertEqual(self.ended(), "stays")
        self.assertEqual(item_state.read(self.gh, 1), before)
        self.assertEqual(self.ended(write=True), "stays")
        self.assertEqual(item_state.read(self.gh, 1), before)
        self.assertEqual(maintain.close_parent(self.gh, self.cfg, 1, 5), ([], False))

    def test_a_parent_whose_only_completed_part_is_beyond_the_ones_a_state_holds_waits_for_a_person(
        self,
    ):
        numbers = range(20, 20 + MOST["split"])
        self.parts(*numbers)
        for number in (5, *numbers[:-1]):
            self.close(number, "not_planned")
        self.close(numbers[-1])
        self.assertEqual(self.ended(5, "dropped"), "person")

    def test_a_sub_issue_added_after_the_split_keeps_the_parent_open(self):
        self.parts(20)
        self.close(5)
        self.close(20)
        self.gh.add_issue(30)
        self.gh.parents[30] = 1
        before = item_state.read(self.gh, 1)
        self.assertEqual(self.ended(20), "stays")
        self.assertEqual(item_state.read(self.gh, 1), before)
        # Once it closes, the parent's own parts decide.
        self.close(30)
        self.assertEqual(self.ended(20), "close")

    def test_a_parent_stored_before_it_had_sub_issues_is_left_to_a_person(self):
        seed(self.gh, self.cfg, 1)
        for number in (5, 20):
            if number != 5:
                self.gh.add_issue(number)
            self.gh.parents[number] = 1
            self.close(number)
        before = item_state.read(self.gh, 1)
        with self.assertRaises(host.Refused) as refused:
            self.ended(20)
        self.assertIn("a person decides", str(refused.exception))
        lines, closed = maintain.close_parent(self.gh, self.cfg, 1, 20)
        self.assertFalse(closed)
        self.assertIn("refused to decide", lines[0])
        self.assertEqual(self.gh.issues[1]["state"], "open")
        self.assertEqual(item_state.read(self.gh, 1), before)

    def test_a_parent_waiting_for_its_parts_to_be_filed_closes_once_the_filed_parts_close(self):
        seed(self.gh, self.cfg, 1)
        body = "<!-- nexkit:part 1 -->\nDo it."
        for number in (20, 21):
            self.gh.add_issue(number, body=body, user=BOT_LOGIN)
            self.gh.parents[number] = 1
        making = [
            {"key": key, "title": f"Part {key}", "needs": [], "body": {"name": "n", "ref": "r"}}
            for key in (1, 2)
        ]
        action = {"id": "a1.1", "kind": "createParts", "next": None, "parts": making}
        wait = {"id": "w1.1", "for": "parts", "until": None, "on": None}
        restate(self.gh, 1, state="split", pending=[action], parts=[], waits=[wait])
        self.assertEqual(self.ended(20), "stays")
        self.close(20, "not_planned")
        self.close(21)
        self.assertEqual(self.ended(21, write=True), "close")
        _, doc = item_state.read(self.gh, 1)
        self.assertEqual(
            doc["parts"],
            [{"item": "20", "state": "dropped"}, {"item": "21", "state": "accepted"}],
        )
        self.assertEqual([a["kind"] for a in doc["pending"]], ["close"])

    def revision_pending(self, record_at=None):
        """Parent 1 with parts 20, 21 and 22 listed and a revision that drops 21 and adds one,
        which is 23, stored as pending after a new plan. With `record_at`, autopilot's split
        record on the parent is saved at that time, as `revise` does after it carried it out."""
        seed(self.gh, self.cfg, 1)
        body = "<!-- nexkit:part 1 -->\nDo it."
        for number in (20, 21, 22, 23):
            self.gh.add_issue(number, body=body, user=BOT_LOGIN)
            self.gh.parents[number] = 1
        added = {"key": 2, "title": "New", "needs": [], "body": {"name": "part-2", "ref": "r"}}
        making = {"id": "a1.1", "kind": "createParts", "next": None, "parts": [added]}
        making.update(change=[], drop=[{"item": "21"}])
        wait = {"id": "w1.1", "for": "parts", "until": None, "on": None}
        listed = [{"item": str(n), "state": None} for n in (20, 21, 22)]
        restate(self.gh, 1, state="split", pending=[making], parts=listed, waits=[wait])
        legacy_plan(self.gh, 1, parts=3)
        if record_at:
            step = {"number": 1, "basis": [0, 0]}
            record = {"command": "split", "target": 1, "parts": [23]}
            autopilot._save_record(self.gh, step, record, "NexKit revised the split.", record_at)
        self.close(22)

    def taking(self):
        """A configuration that autopilot takes issues under, so that its policies revise splits."""
        return make_config(autopilot={"enabled": True, "scope": None})

    def split_stored(self, stated):
        """Parent 1 in `split` with parts 20 and 21 open: a split that a writer made by hand when
        `stated` (`take_stated` leaves `partsStated`), and one that the engine made otherwise."""
        seed(self.gh, self.taking(), 1)
        for number in (20, 21):
            self.gh.add_issue(number, body="Do it.", user=BOT_LOGIN)
            self.gh.parents[number] = 1
        wait = {"id": "w1.1", "for": "parts", "until": None, "on": None}
        parts = [{"item": "20", "state": None}, {"item": "21", "state": None}]
        fields = {"partsStated": True} if stated else {}
        restate(self.gh, 1, state="split", parts=parts, waits=[wait], pending=[], **fields)

    def test_only_a_split_that_the_engine_made_is_revised_by_a_writers_comment(self):
        cfg = self.taking()
        self.assertIs(host.policies(cfg)["reviseSplits"], True)
        event = {
            "protocol": 1,
            "kind": "commented",
            "id": "comment-9",
            "item": "1",
            "at": "2026-01-02T00:00:00Z",
            "by": {"id": "alice", "role": "writer"},
            "text": {"name": "comment", "ref": "9"},
        }
        for stated, state in ((True, "split"), (False, "planning")):
            for how in ("decide_all", "take"):
                with self.subTest(stated=stated, how=how):
                    self.split_stored(stated)
                    if how == "decide_all":
                        found, _ = host.decide_all(self.gh, cfg, 1, [event], write=True)
                    else:
                        self.gh.human_comment(1, "Change it.", at="2026-01-02T00:00:00Z")
                        host.take(self.gh, cfg, 1)
                        found = item_state.read(self.gh, 1)[1]
                    self.assertEqual(found["state"], state)
                    kinds = [a["kind"] for a in found["pending"]]
                    self.assertEqual("runAgent" in kinds, not stated)
                    self.setUp()

    def test_a_split_that_a_writer_stated_with_a_command_is_not_planned_again_by_a_comment(self):
        cfg = self.taking()
        seed(self.gh, cfg, 1)
        restate(self.gh, 1, state="awaitingApproval")
        for number in (5, 20, 21):
            if number != 5:
                self.gh.add_issue(number)
            self.gh.parents[number] = 1
        self.gh.human_comment(1, "/nexkit split #5 #20 #21")
        self.close(5)
        self.assertEqual(self.ended(5, write=True, cfg=cfg), "stays")
        _, doc = item_state.read(self.gh, 1)
        self.assertEqual(doc["state"], "split")
        self.assertIs(doc["partsStated"], True)
        self.gh.human_comment(1, "Change it.", at="2026-01-02T00:00:00Z")
        host.take(self.gh, cfg, 1)
        _, doc = item_state.read(self.gh, 1)
        self.assertEqual(doc["state"], "split")
        self.assertEqual([a["kind"] for a in doc["pending"]], [])

    def test_a_revision_that_is_pending_but_not_carried_out_answers_stays_and_stores_nothing(self):
        # The parent's `revise` step has not run: no record of autopilot's is newer than the plan.
        for record_at in (None, datetime(2025, 1, 1, tzinfo=UTC)):
            with self.subTest(record_at=record_at):
                self.revision_pending(record_at)
                before = item_state.read(self.gh, 1)
                with mock.patch.object(host, "step") as step:
                    self.assertEqual(self.ended(22, write=True), "stays")
                step.assert_not_called()
                self.assertEqual(item_state.read(self.gh, 1), before)
                self.assertEqual([a["kind"] for a in before[1]["pending"]], ["createParts"])
                self.setUp()

    def test_a_revision_still_pending_maps_the_added_keys_to_the_new_sub_issues_and_keeps_open_ones(
        self,
    ):
        # Parts 20, 21 and 22 were listed; the revision drops 21 and adds one, which is 23.
        self.revision_pending(datetime(2030, 1, 1, tzinfo=UTC))
        with mock.patch.object(host, "step", wraps=host.step) as step:
            # The engine asks a person about the kept part (`splitIncomplete`).
            self.assertEqual(self.ended(22, write=True), "person")
        [filed] = [
            e for e in (c.args[1] for c in step.call_args_list) if e["kind"] == "actionFinished"
        ]
        self.assertEqual(filed["result"]["parts"], [{"key": 2, "item": "23"}])
        self.assertEqual(filed["result"]["kept"], [{"item": "21"}])
        _, doc = item_state.read(self.gh, 1)
        self.assertEqual(
            [(held["item"], held["state"]) for held in doc["parts"]],
            [("20", None), ("21", None), ("22", "accepted"), ("23", None)],
        )
        self.assertEqual(doc["attention"]["reason"], "splitIncomplete")
        self.assertEqual(doc["attention"]["ref"], "21")
        self.assertEqual([a["kind"] for a in doc["pending"]], ["needPerson"])

    def test_the_engine_may_refuse_to_decide(self):
        self.parts(20)
        self.close(5)
        self.close(20)
        with mock.patch.object(host, "step", side_effect=host.Refused("no")):
            with self.assertRaises(host.Refused):
                self.ended(20)

    def test_a_round_keeps_the_policies_it_started_with_without_the_parents_end(self):
        self.assertNotIn("parentEnd", host.policies(make_config()))


class MergeFindsTest(RoundCase):
    """`merge_pull` follows the engine's answer to what it finds: a pull request that a person
    merged, a change the base branch holds, and the parent after NexKit's own merge."""

    AUTO = make_config(merge={"auto": True})

    def merge(self, cfg=None):
        # The implement round's result fits its schema, so that the stored round is published.
        self.candidate(output=IMPLEMENT_OUTPUT)
        return self.run_report(cfg=cfg or self.AUTO)

    def merged_by_person(self):
        # The round's state was stored while its issue was open, as the run that started it did.
        self.store_round(cfg=self.AUTO)
        self.gh.issues[5].update(state="closed", state_reason="completed")
        self.gh.pulls[6].update(state="closed", merged=True, merged_by={"login": "olivia"})

    def test_a_pull_request_a_person_merged_ends_the_round_as_the_engine_answers(self):
        self.merged_by_person()
        with mock.patch.object(host, "change_seen", wraps=host.change_seen) as seen:
            outcome = self.merge()
        self.assertEqual(outcome["outcome"], "pull_closed")
        self.assertEqual(seen.call_args.args[4], {"version": HEAD, "merged": True, "empty": False})
        self.reopened(self.AUTO)
        self.merged_by_person()
        with mock.patch.object(host, "change_seen", side_effect=host.Refused("no")):
            outcome = self.merge()
        self.assertEqual(outcome["outcome"], "merge_refused")
        self.assertIn("refused to decide", outcome["attention"])

    def test_a_pull_request_closed_unmerged_is_not_sent_to_the_engine(self):
        self.store_round(cfg=self.AUTO)
        self.gh.issues[5].update(state="closed", state_reason="not_planned")
        self.gh.pulls[6].update(state="closed", merged=False)
        with mock.patch.object(host, "change_seen") as seen:
            outcome = self.merge()
        self.assertEqual(outcome["outcome"], "pull_closed")
        seen.assert_not_called()

    def test_a_merge_found_while_github_refuses_is_the_engines_too(self):
        self.store_round(cfg=self.AUTO)
        self.gh.merge_error = GitHubError(405, "Pull Request is not mergeable")
        self.gh.pulls[6].update(state="closed", merged=True, merged_by={"login": "olivia"})
        with mock.patch.object(host, "change_seen", wraps=host.change_seen) as seen:
            outcome = self.merge()
        self.assertEqual(outcome["outcome"], "pull_closed")
        self.assertTrue(seen.call_args.args[4]["merged"])

    def test_a_change_the_base_branch_holds_is_closed_only_when_the_engine_ends_it(self):
        self.gh.on_base.add(HEAD)
        with mock.patch.object(host, "change_seen", wraps=host.change_seen) as seen:
            outcome = self.merge()
        self.assertEqual(outcome["outcome"], "already_on_base")
        self.assertEqual(seen.call_args.args[4], {"version": HEAD, "merged": False, "empty": True})
        self.assertEqual(self.gh.pulls[6]["state"], "closed")
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.gh.on_base.add(HEAD)
        with mock.patch.object(host, "change_seen", return_value="review"):
            outcome = self.merge()
        self.assertEqual(outcome["outcome"], "merge_refused")
        self.assertEqual(self.gh.pulls[6]["state"], "open")
        self.assertEqual(self.gh.issues[5]["state"], "open")

    def parent(self, *parts, cfg=None):
        """The parent 1 with the merged item 5 and each of `parts`, a closed sub-issue, as its
        split stored them: `split`, with the end of each closed part."""
        self.gh.add_issue(1, title="Epic")
        self.gh.parents[5] = 1
        for number, reason in parts:
            self.gh.add_issue(number, state="closed", reason=reason)
            self.gh.parents[number] = 1
        return split_stored(self.gh, cfg or self.AUTO, 1)

    def test_the_parent_closes_after_the_merge_only_when_the_engine_answers_close(self):
        cfg = make_config(merge={"auto": True}, close_parent_issues=True)
        self.parent((2, "completed"), cfg=cfg)
        with mock.patch.object(host, "part_ended", return_value="stays") as ended:
            self.assertEqual(self.merge(cfg)["outcome"], "merged")
        self.assertEqual(self.gh.issues[1]["state"], "open")
        self.assertEqual(ended.call_args.args[2:], (1, ended.call_args.args[3], 5, "accepted"))
        self.reopened(cfg)
        self.gh.pulls[6]["state"] = "open"
        with mock.patch.object(host, "part_ended", return_value="close"):
            self.assertEqual(self.merge(cfg)["outcome"], "merged")
        self.assertEqual(self.gh.issues[1]["state"], "closed")

    def test_without_close_parent_issues_the_engine_gets_person_and_a_person_decides(self):
        self.parent((2, "completed"))
        with mock.patch.object(host, "step", wraps=host.step) as step:
            self.assertEqual(self.merge()["outcome"], "merged")
        parents = [call.args for call in step.call_args_list if call.args[1]["kind"] == "partEnded"]
        self.assertEqual([args[2]["parentEnd"] for args in parents], ["person"])
        self.assertEqual(self.gh.issues[1]["state"], "open")

    def test_a_parent_that_is_closed_or_has_no_part_to_wait_for_is_left_alone(self):
        cfg = make_config(merge={"auto": True}, close_parent_issues=True)
        self.parent((2, "completed"), cfg=cfg)
        self.gh.issues[1]["state"] = "closed"
        with mock.patch.object(host, "part_ended") as ended:
            self.assertEqual(self.merge(cfg)["outcome"], "merged")
        ended.assert_not_called()

    def test_an_engine_that_refuses_the_parent_closes_none_and_says_so(self):
        cfg = make_config(merge={"auto": True}, close_parent_issues=True)
        self.parent((2, "completed"), cfg=cfg)
        with mock.patch.object(host, "part_ended", side_effect=host.Refused("no")):
            outcome = self.merge(cfg)
        self.assertEqual(outcome["outcome"], "merged")
        self.assertEqual(self.gh.issues[1]["state"], "open")
        [row] = self.gh.run_comments(6)
        self.assertIn("engine refused to decide", row["body"])

    def test_a_parent_with_more_sub_issues_than_a_state_holds_goes_through_the_engine_too(self):
        cfg = make_config(merge={"auto": True}, close_parent_issues=True)
        self.parent(*[(n, "completed") for n in range(20, 20 + MOST["split"])], cfg=cfg)
        with mock.patch.object(host, "part_ended", wraps=host.part_ended) as ended:
            self.assertEqual(self.merge(cfg)["outcome"], "merged")
        ended.assert_called_once()
        self.assertEqual(self.gh.issues[1]["state"], "closed")


class MergeStepTest(RoundCase):
    """The sweep's tick of a merge that waits for required checks reviews a head that a person
    pushed meanwhile only when the engine answers that it checks it."""

    def step(self):
        cfg = make_config(merge={"auto": True})
        now = datetime.now(UTC)
        # The merge waits for required checks in the stored state, and then a person pushes.
        merging(self.gh, cfg, since=now)
        self.gh.pulls[6]["head"]["sha"] = "d" * 40
        comment = {"id": 77}
        run = {"head": HEAD, "waiting_since": autopilot.iso(now)}
        return autopilot._merge_step(self.gh, cfg, {"number": 5}, 6, comment, run, {}, now)

    def test_a_head_pushed_while_the_merge_waited_is_reviewed_when_the_engine_checks_it(self):
        with mock.patch.object(host, "change_seen", wraps=host.change_seen) as seen:
            step = self.step()
        self.assertEqual((step["state"], step["command"]), ("start", "review"))
        self.assertEqual(seen.call_args.args[4]["version"], "d" * 40)

    def test_a_head_the_engine_refuses_waits_for_a_person(self):
        with mock.patch.object(host, "change_seen", side_effect=host.Refused("no")):
            step = self.step()
        self.assertEqual(step["state"], "waits")
        self.assertIn("refused to decide", step["reason"])


class LostAgainTest(TestCase):
    """A command that autopilot started and that was lost starts again, waits, or waits for a
    person as the engine decides on the item's stored state, with the GitHub host's words, due
    times and counts. The count of losses is the stored `again.lost`, never autopilot's record."""

    CFG = make_config(autopilot={"enabled": True})
    NOW = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    AT = "2099-01-01T11:50:00Z"
    ISSUE = {"number": 5, "title": "Add it"}
    WHAT = "the run ended without a report"
    # Each command and the target of its start: the issue, or its pull request.
    COMMANDS = (("plan", 5), ("go", 5), ("fix", 6), ("review", 6))
    # The minutes after the last start that the n-th start waits.
    DUE = (0, 30, 60, 120)
    # The state that each command's round holds while it runs.
    STATES = {"plan": "planning", "go": "working", "fix": "fixing", "review": "checking"}

    def github(self):
        """A repository with the issue and its pull request, which the item's state is read
        from."""
        gh = FakeGitHub()
        gh.add_issue(5, title="Add it")
        gh.add_pull(6, 5)
        return gh

    def stored(self, gh, command, count=0, by=None):
        """Store the state that comes before the loss of `command`: the item waits for the run
        that it started, with `count` earlier losses of it counted, as the engine leaves it. A
        fix or review round is on pull request 6's head, and its agent run is the engine's
        pending action of the command's stage (`engine_run`). With `by`, the pending action
        carries it, as the engine marks a person's work."""
        seed(gh, self.CFG, 5, now=self.NOW)
        stage = {"plan": "plan", "go": "implement", "fix": "fix"}.get(command)
        version = gh.pull(6)["head"]["sha"] if command in ("fix", "review") else None
        fields = {
            "state": self.STATES[command],
            "change": {"id": "6", "version": version} if version else None,
            "attention": None,
            "waits": [],
            "again": {"lost": count} if count else {},
        }
        if stage:
            fields["pending"] = [engine_run(stage, version)]
        else:
            run = {"id": "a2.1", "next": None, "kind": "runChecks"}
            fields["pending"] = [{**run, "changeVersion": version}]
        if by:
            fields["pending"] = [{**a, "by": by} for a in fields["pending"]]
        return restate(gh, 5, **fields)

    def lost(self, command="plan", target=5, tries=0, now=None, at=None, **kwargs):
        """The step of the loss of `command`, after `tries` losses stored, and the (state, event,
        policies) that reached `step`."""
        gh = kwargs.pop("gh", None) or self.github()
        if not kwargs.pop("unstored", False):
            self.stored(gh, command, tries, by=kwargs.pop("by", None))
        record = {"command": command, "target": target, "at": at or self.AT}
        record.update(kwargs.pop("record", {}))
        fields = {"command": command, "target": target, "note": "", "remember": {}}
        fields.update(kwargs.pop("fields", {}))
        now = now or self.NOW
        with mock.patch.object(host, "step", wraps=host.step) as sent:
            found = host.lost_again(
                gh, self.CFG, self.ISSUE, record, now, self.WHAT, fields, **kwargs
            )
        self.gh = gh
        return found, [call.args for call in sent.call_args_list]

    def test_a_lost_command_starts_again_when_it_is_due(self):
        for command, target in self.COMMANDS:
            for tries in range(4):
                with self.subTest(command=command, tries=tries):
                    due = datetime(2099, 1, 1, 11, 50, tzinfo=UTC) + timedelta(
                        minutes=self.DUE[tries]
                    )
                    found, _ = self.lost(command, target, tries, now=due)
                    self.assertEqual((found["state"], found["command"]), ("start", command))
                    self.assertEqual(found["target"], target)
                    self.assertEqual(found["remember"]["tries"], tries + 1)
                    self.assertNotIn("once", found["remember"])
                    again = "again" if tries else "once more"
                    self.assertIn(f"autopilot starts `/nexkit {command}` {again}", found["reason"])

    def test_a_lost_command_waits_until_its_due_time(self):
        for command, target in self.COMMANDS:
            for tries in range(1, 4):
                with self.subTest(command=command, tries=tries):
                    due = datetime(2099, 1, 1, 11, 50, tzinfo=UTC) + timedelta(
                        minutes=self.DUE[tries]
                    )
                    early = due - timedelta(seconds=1)
                    found, requests = self.lost(command, target, tries, now=early)
                    self.assertEqual(found["state"], "active")
                    self.assertEqual([r[1]["kind"] for r in requests], ["actionLost"])
                    self.assertIn(f"again after {due:%H:%M} UTC", found["reason"])
                    self.assertIn(f"`/nexkit {command}`", found["reason"])

    def test_the_loss_is_sent_at_the_last_start_and_its_tick_goes_with_it_as_one_write(self):
        gh = self.github()
        before = self.stored(gh, "fix", 2)
        found, requests = self.lost(
            "fix", 6, 2, now=self.NOW + timedelta(hours=2), gh=gh, unstored=True, write=True
        )
        self.assertEqual(found["state"], "start")
        lost, tick = [event for _, event, _ in requests]
        self.assertEqual((lost["kind"], lost["at"]), ("actionLost", self.AT))
        # The loss names the stored run that it ends, not a stand-in id.
        self.assertEqual((lost["tokens"], lost["action"]), (None, before["pending"][0]["id"]))
        ident = before["pending"][0]["id"]
        self.assertEqual((lost["id"], tick["id"]), (f"lost-5-{ident}", f"lost-tick-5-{ident}"))
        self.assertEqual(tick["kind"], "tick")
        self.assertEqual(tick["at"], autopilot.iso(self.NOW + timedelta(hours=2)))
        # The loss is decided on the stored state: a fix round of the pull request's head.
        stored = requests[0][0]
        self.assertEqual((stored["state"], stored["again"]), ("fixing", {"lost": 2}))
        self.assertEqual(lost["changeVersion"], before["change"]["version"])
        # The loss and its tick are one write, which counts the loss once.
        doc = item_state.read(gh, 5)[1]
        self.assertEqual(doc["revision"], before["revision"] + 1)
        self.assertEqual(doc["again"], {"lost": 3})
        self.assertEqual(doc["waits"], [])

    def test_a_loss_without_a_usable_record_is_sent_at_the_sweeps_time(self):
        found, requests = self.lost("plan", 5, 0, record={"at": "soon"})
        self.assertEqual(found["state"], "start")
        self.assertEqual(requests[0][1]["at"], autopilot.iso(self.NOW))

    def test_a_review_runs_the_checks_again(self):
        gh = self.github()
        before = self.stored(gh, "review", 1)
        _, requests = self.lost(
            "review", 6, 1, now=self.NOW + timedelta(hours=1), gh=gh, unstored=True
        )
        stored = requests[0][0]
        self.assertEqual(stored["state"], "checking")
        self.assertEqual(stored["pending"][0]["kind"], "runChecks")
        self.assertEqual(requests[0][1]["changeVersion"], before["change"]["version"])

    def test_a_review_that_a_branch_update_started_stores_the_update_before_its_loss(self):
        gh = self.github()
        head = gh.pull(6)["head"]["sha"]
        old = "9" * 40
        update = {"id": "a9.1", "kind": "updateChange", "next": None, "changeVersion": old}
        self.stored(gh, "review")
        restate(gh, 5, state="accepting", pending=[update], again={})
        found, requests = self.lost("review", 6, gh=gh, unstored=True, write=True)
        self.assertEqual((found["state"], found["command"]), ("start", "review"))
        self.assertEqual([r[1]["kind"] for r in requests], ["actionFinished", "actionLost"])
        state = item_state.read(gh, 5)[1]
        self.assertEqual(state["again"]["lost"], 1)
        self.assertEqual(state["rounds"]["updates"], 1)
        self.assertEqual([a["kind"] for a in state["pending"]], ["runChecks"])
        self.assertEqual(state["pending"][0]["changeVersion"], head)
        # The review that starts again finds the update stored, and sends nothing for it.
        change = {"id": "6", "version": head}
        self.assertIsNone(host._branch_updated(gh, self.CFG, 5, change, state))

    def test_the_one_run_that_the_state_holds_is_lost_whatever_its_stage(self):
        # A round that holds an implement run is started again as a review.
        gh = self.github()
        self.stored(gh, "go")
        found, requests = self.lost("review", 6, gh=gh, unstored=True, write=True)
        self.assertEqual((found["state"], found["command"]), ("start", "review"))
        self.assertEqual(found["remember"]["tries"], 1)
        self.assertEqual(item_state.read(gh, 5)[1]["again"]["lost"], 1)
        self.assertEqual([r[1]["kind"] for r in requests], ["actionLost"])

    def test_what_a_start_carried_stays(self):
        fields = {"auto": "autopilot", "note": "Mind the cache.", "remember": {"split_asked": 1}}
        found, _ = self.lost("go", 5, 0, fields=fields)
        self.assertEqual(found["auto"], "autopilot")
        self.assertEqual(found["note"], "Mind the cache.")
        self.assertEqual(found["remember"], {"split_asked": 1, "tries": 1})
        stale = {"number": 5, "comment": 9}
        found, _ = self.lost("go", 5, 0, extra={"stale": stale})
        self.assertEqual(found["stale"], stale)

    def test_the_fifth_loss_waits_for_a_person(self):
        for tries in (4, 7):
            with self.subTest(tries=tries):
                found, _ = self.lost("go", 5, tries)
                self.assertEqual(found["state"], "waits")
                self.assertIn(f"{tries + 1} times", found["reason"])
                self.assertTrue(found["reason"].startswith(host.outage_do(None)))
                self.assertNotIn("`/nexkit go`", found["reason"])
                self.assertIn("GitHub created no job for it", found["reason"])

    def test_the_stored_count_decides_and_not_autopilots_record(self):
        # The record says four starts; the stored state counted none, so the loss starts again.
        found, requests = self.lost("go", 5, 0, record={"tries": 4})
        self.assertEqual((found["state"], found["remember"]["tries"]), ("start", 1))
        self.assertEqual(requests[0][1]["id"], "lost-5-a2.1")
        # The record says none; the stored state counted four, so a person decides.
        found, _ = self.lost("go", 5, 4, record={"tries": 0})
        self.assertEqual(found["state"], "waits")

    def test_a_start_that_may_run_once_more_gets_only_the_first_wait(self):
        found, requests = self.lost("fix", 6, 0, record={"once": True})
        self.assertEqual(found["state"], "start")
        self.assertEqual(found["remember"], {"tries": 1, "once": True})
        self.assertEqual(requests[0][2]["lostWaits"], [0])
        self.assertEqual(requests[0][1]["tokens"], None)
        found, requests = self.lost("fix", 6, 1, record={"once": True})
        self.assertEqual(found["state"], "waits")
        self.assertIn("after autopilot started it once more", found["reason"])
        self.assertTrue(found["reason"].startswith(host.outage_do(6)))
        found, requests = self.lost("fix", 6, 0)
        self.assertEqual(requests[0][2]["lostWaits"], [0, 30, 60, 120])

    def test_a_persons_command_waits_for_that_person_at_its_first_loss(self):
        stale = {"number": 6, "comment": 9}
        found, requests = self.lost("fix", 6, 0, extra={"stale": stale}, person=True, by="person")
        self.assertEqual(found["state"], "waits")
        self.assertEqual(found["reason"], autopilot.person(host.outage_do(6), self.WHAT))
        self.assertEqual(found["stale"], stale)
        # The engine fails the person's action itself: the host sends the configuration's waits.
        self.assertEqual(requests[0][2]["lostWaits"], [0, 30, 60, 120])
        found, _ = self.lost("fix", 6, 0, person=True, by="person")
        self.assertIsNone(found)

    def test_a_hold_label_is_sent_and_a_held_restart_answers_held(self):
        found, requests = self.lost("plan", 5, 0, label="on-hold")
        # A restart that is due at once is held back, so the row goes on to a tick that ends no
        # timed wait, which the engine ignores.
        self.assertEqual([r[1]["kind"] for r in requests], ["held", "actionLost", "tick"])
        self.assertEqual(found["state"], "held")
        self.assertIn("`on-hold`", found["reason"])
        due = self.NOW + timedelta(hours=1)
        found, requests = self.lost("plan", 5, 1, now=due, label="on-hold")
        self.assertEqual([r[1]["kind"] for r in requests], ["held", "actionLost", "tick"])
        self.assertEqual(found["state"], "held")

    def test_a_command_nexkit_never_writes_is_refused(self):
        with self.assertRaises(host.Refused):
            self.lost("close", 5, 0, unstored=True)

    def test_with_no_configuration_it_is_refused_and_nothing_is_read_or_written(self):
        gh = self.github()
        self.stored(gh, "go", 1)
        before = copy.deepcopy(gh.comments(5))
        fields = {"command": "go", "target": 5, "note": "", "remember": {}}
        record = {"command": "go", "target": 5, "at": self.AT}
        calls = len(gh.calls)
        with self.assertRaises(host.Refused):
            host.lost_again(gh, None, self.ISSUE, record, self.NOW, self.WHAT, fields, write=True)
        self.assertEqual(gh.comments(5), before)
        self.assertEqual(len(gh.calls), calls)

    def test_an_item_with_no_state_to_decide_on_is_refused(self):
        gh = self.github()
        with mock.patch.object(host, "stored", return_value=(None, None)):
            with self.assertRaises(host.Refused):
                self.lost("go", 5, 0, gh=gh, unstored=True)

    def test_three_losses_count_each_once_and_the_third_waits_for_a_person(self):
        gh = self.github()
        self.stored(gh, "go", 2)
        later = self.NOW + timedelta(hours=5)
        for before, after in ((2, 3), (3, 4)):
            with self.subTest(count=before):
                found, previewed = self.lost("go", 5, gh=gh, unstored=True, now=later)
                self.assertEqual(item_state.read(gh, 5)[1]["again"], {"lost": before})
                ident = host._pending_of(item_state.read(gh, 5)[1], "implement")["id"]
                found, sent = self.lost("go", 5, gh=gh, unstored=True, now=later, write=True)
                self.assertEqual((found["state"], found["remember"]["tries"]), ("start", after))
                self.assertEqual(
                    [event["id"] for _, event, _ in previewed],
                    [event["id"] for _, event, _ in sent],
                )
                self.assertEqual(sent[0][1]["id"], f"lost-5-{ident}")
                self.assertEqual(sent[1][1]["id"], f"lost-tick-5-{ident}")
                self.assertEqual(item_state.read(gh, 5)[1]["again"], {"lost": after})
        found, _ = self.lost("go", 5, gh=gh, unstored=True, now=later)
        self.assertEqual(found["state"], "waits")
        ident = host._pending_of(item_state.read(gh, 5)[1], "implement")["id"]
        found, sent = self.lost("go", 5, gh=gh, unstored=True, now=later, write=True)
        self.assertEqual(found["state"], "waits")
        self.assertIn("5 times", found["reason"])
        doc = item_state.read(gh, 5)[1]
        self.assertEqual((doc["again"], doc["attention"]["reason"]), ({"lost": 4}, "outage"))
        self.assertEqual(sent[-1][1]["id"], f"lost-5-{ident}")
        # The next sweep finds the stored outage and sends nothing more.
        found, sent = self.lost("go", 5, gh=gh, unstored=True, now=later, write=True)
        self.assertEqual((found["state"], sent), ("waits", []))

    def test_a_loss_after_work_ended_is_stored_as_a_new_loss(self):
        gh = self.github()
        self.stored(gh, "go")
        later = self.NOW + timedelta(hours=5)
        ids = []
        for number in (1, 2):
            found, previewed = self.lost("go", 5, gh=gh, unstored=True, now=later)
            found, sent = self.lost("go", 5, gh=gh, unstored=True, now=later, write=True)
            self.assertEqual((found["state"], found["remember"]["tries"]), ("start", 1))
            self.assertEqual(
                [event["id"] for _, event, _ in previewed], [event["id"] for _, event, _ in sent]
            )
            self.assertEqual(item_state.read(gh, 5)[1]["again"], {"lost": 1})
            ids.append(sent[0][1]["id"])
            if number == 1:
                # The restarted run ends, which the engine takes as work that ended: the count
                # of losses starts again, and a person's command later starts a new run.
                result = {**host.AGENT, "error": "It broke.", "output": None}
                end = host._event(
                    "actionFinished", 5, None, "end-5-1", changeVersion=None, result=result
                )
                ended = stepped(gh, self.CFG, 5, end)
                self.assertNotIn("lost", ended.get("again") or {})
                restate(
                    gh,
                    5,
                    state="working",
                    attention=None,
                    pending=[engine_run("implement", None, "a9.1")],
                )
        self.assertNotEqual(*ids)
        recent = item_state.read(gh, 5)[1]["recentEvents"]
        self.assertTrue(all(ident in recent for ident in ids), (ids, recent))

    def test_a_second_loss_waits_for_its_time_and_sends_only_the_tick_once_it_is_due(self):
        gh = self.github()
        # The first loss is counted, and its second start is what the engine leaves waiting.
        self.stored(gh, "go", 1)
        found, sent = self.lost("go", 5, 1, gh=gh, unstored=True, now=self.NOW, write=True)
        self.assertEqual(found["state"], "active")
        self.assertEqual([event["kind"] for _, event, _ in sent], ["actionLost"])
        self.assertIn("again after 12:20 UTC", found["reason"])
        doc = item_state.read(gh, 5)[1]
        self.assertEqual(doc["again"], {"lost": 2})
        [wait] = doc["waits"]
        self.assertEqual((wait["for"], wait["until"]), ("time", "2099-01-01T12:20:00Z"))
        before = item_state.read(gh, 5)[1]
        found, sent = self.lost(
            "go", 5, 1, gh=gh, unstored=True, now=self.NOW + timedelta(minutes=10), write=True
        )
        self.assertEqual(found["state"], "active")
        self.assertEqual(sent, [])
        self.assertEqual(item_state.read(gh, 5)[1], before)
        found, sent = self.lost(
            "go", 5, 1, gh=gh, unstored=True, now=self.NOW + timedelta(minutes=30), write=True
        )
        self.assertEqual((found["state"], found["command"]), ("start", "go"))
        self.assertEqual(found["remember"]["tries"], 2)
        self.assertEqual([event["kind"] for _, event, _ in sent], ["tick"])
        self.assertEqual(sent[0][1]["id"], "lost-wait-tick-5-2099-01-01T12:20:00Z")
        doc = item_state.read(gh, 5)[1]
        self.assertEqual((doc["waits"], doc["again"]), ([], {"lost": 2}))

    def test_a_stored_wait_that_no_counted_loss_made_starts_the_command_when_it_ends(self):
        # A transient error or a usage limit stored the wait, and the run's report never came:
        # the stored state holds the wait but no pending run and no counted loss.
        until = self.NOW + timedelta(minutes=5)
        stamp = until.strftime("%Y-%m-%dT%H:%M:%SZ")
        for kind, again in (("time", {"transient": 1}), ("usageLimit", {})):
            with self.subTest(wait=kind):
                gh = self.github()
                seed(gh, self.CFG, 5, now=self.NOW)
                action = {"id": "a1.2", "next": None, "kind": "wait", "wait": "w1.1"}
                restate(
                    gh,
                    5,
                    state="planning",
                    change=None,
                    pending=[{**action, "until": stamp}],
                    waits=[{"id": "w1.1", "for": kind, "until": stamp, "on": None}],
                    again=again,
                    attention=None,
                )
                before = item_state.read(gh, 5)[1]
                early = self.lost("plan", 5, gh=gh, unstored=True, now=self.NOW, write=True)
                found, sent = early
                self.assertEqual((found["state"], sent), ("active", []))
                self.assertIn(f"again after {until:%H:%M} UTC", found["reason"])
                self.assertNotIn("GitHub", found["reason"])
                self.assertEqual(item_state.read(gh, 5)[1], before)
                late = until + timedelta(seconds=1)
                found, sent = self.lost("plan", 5, gh=gh, unstored=True, now=late, write=True)
                self.assertEqual((found["state"], found["command"]), ("start", "plan"))
                self.assertEqual([event["kind"] for _, event, _ in sent], ["tick"])
                self.assertEqual(sent[0][1]["id"], f"lost-wait-tick-5-{stamp}")
                doc = item_state.read(gh, 5)[1]
                self.assertEqual(doc["waits"], [])
                [run] = [a for a in doc["pending"] if a["kind"] == "runAgent"]
                self.assertEqual(run["stage"], "plan")

    def test_a_stored_outage_is_carried_out_and_nothing_is_sent(self):
        gh = self.github()
        self.stored(gh, "go", 4)
        self.lost("go", 5, gh=gh, unstored=True, write=True)
        found, sent = self.lost("go", 5, gh=gh, unstored=True, write=True)
        self.assertEqual((found["state"], sent), ("waits", []))
        self.assertIn("5 times", found["reason"])

    def test_nexkit_has_no_builder_of_a_lost_run_s_document(self):
        self.assertFalse(hasattr(host, "_lost_doc"))
        self.assertFalse(hasattr(host, "_stage_doc"))

    def test_autopilot_waits_for_a_person_when_the_engine_refuses(self):
        fields = {"command": "close", "target": 5, "note": "", "remember": {}}
        found = autopilot._again(
            self.github(), self.CFG, self.ISSUE, {}, self.NOW, self.WHAT, fields
        )
        self.assertEqual(found["state"], "waits")
        self.assertIn("refused to decide", found["reason"])

    def test_autopilot_waits_for_a_person_when_there_is_no_configuration(self):
        fields = {"command": "go", "target": 5, "note": "", "remember": {}}
        found = autopilot._again(self.github(), None, self.ISSUE, {}, self.NOW, self.WHAT, fields)
        self.assertEqual(found["state"], "waits")
        self.assertIn("refused to decide", found["reason"])


class PersonLostAgainTest(TestCase):
    """A person's command that was lost waits for that person, as the engine's own rule decides:
    the host sends the configuration's `lostWaits`, and the engine fails the lost action since it
    carries `by: "person"` and no `startAgain` comes (`Again.restarts`). Each state is built by
    the engine's events, from a writer's request, so the pending actions carry `by` as they do in a
    real run. A branch update of the round, which carries no `by` of its own, keeps the person's
    mark (`again.person`), so the checks after it are still the person's."""

    CFG = make_config(autopilot={"enabled": True})
    NOW = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    AT = "2099-01-01T11:50:00Z"
    ISSUE = {"number": 5, "title": "Add it"}
    WHAT = "the run ended without a report"
    WRITER = {"id": "octocat", "role": "decides"}
    VERSION = "a" * 40

    @staticmethod
    def example(kind, name):
        return json.loads((host.protocol.ROOT / "examples" / kind / name).read_text())

    def github(self, pull):
        gh = FakeGitHub()
        gh.add_issue(5, title="Add it")
        if pull:
            gh.add_pull(6, 5)
        seed(gh, self.CFG, 5)
        return gh

    def request(self, what):
        return host._event(
            "requested",
            5,
            None,
            f"request-{what}",
            what=what,
            by=self.WRITER,
            note="",
            plan=None,
            automatic=False,
        )

    def finished(self, ident, result, version=None):
        return host._event(
            "actionFinished", 5, None, ident, action=None, changeVersion=version, result=result
        )

    def agent(self, stage, version=None):
        output = self.example("results", f"{stage}.json")
        result = {**host.AGENT, "changeVersion": version, "output": output}
        return self.finished(f"{stage}-done", result, version)

    def published(self, ident, version, acts=None):
        done = self.example("actions", "publish.result.json")
        done["change"] = {"id": "6", "version": version}
        done["observed"] = {**done["observed"], "changeId": "6", "version": version}
        return self.finished(ident, done, acts)

    def passed(self, version):
        checks = self.example("actions", "runChecks.result.json")
        checks["checks"][0].update(passed=True, signature=None)
        return self.finished("checks-done", checks, version)

    def go_published(self):
        """A person's `/nexkit go` whose round published its pull request: its checks are
        pending."""
        gh = self.github(False)
        stepped(gh, self.CFG, 5, self.request("go"))
        stepped(gh, self.CFG, 5, self.agent("implement"))
        gh.add_pull(6, 5)
        stepped(gh, self.CFG, 5, self.published("published", self.VERSION), kind="publish")
        return gh

    def fix_pushed(self):
        """A person's `/nexkit fix` whose round pushed its commit: its checks are pending."""
        gh = self.github(True)
        version = stepped(gh, self.CFG, 5, self.request("fix"))["change"]["version"]
        stepped(gh, self.CFG, 5, self.agent("fix", version))
        stepped(gh, self.CFG, 5, self.published("pushed", version), kind="publish")
        return gh

    def review_run(self):
        """A person's `/nexkit review` whose checks passed: its review run is pending."""
        gh = self.github(True)
        version = stepped(gh, self.CFG, 5, self.request("review"))["change"]["version"]
        stepped(gh, self.CFG, 5, self.passed(version), kind="runChecks")
        return gh

    def pending(self, gh):
        """The pending agent run or checks of item 5, which a loss ends."""
        doc = item_state.read(gh, 5)[1]
        [action] = [a for a in doc["pending"] if a["kind"] in ("runAgent", "runChecks")]
        return action

    def lost(self, gh, command, target, limit=None, now=None, **kwargs):
        """The step of the person's loss of `command`, and the (state, event, policies) that
        reached `step`."""
        record = {"command": command, "target": target, "at": self.AT}
        fields = {"command": command, "target": target, "note": "", "remember": {}}
        with mock.patch.object(host, "step", wraps=host.step) as sent:
            found = host.lost_again(
                gh,
                self.CFG,
                self.ISSUE,
                record,
                now or self.NOW,
                self.WHAT,
                fields,
                person=True,
                write=True,
                limit=limit,
                **kwargs,
            )
        return found, [call.args for call in sent.call_args_list]

    def assert_waits_for_the_person(self, gh, command, target):
        """The pending run carries `by: "person"`, and its loss, decided under the configuration's
        own waits, fails the item with the reason `outage`, so that it waits for the person."""
        self.assertEqual(self.pending(gh).get("by"), "person")
        found, requests = self.lost(gh, command, target, extra={"stale": {"number": 6}})
        waits = host.policies(self.CFG)["lostWaits"]
        self.assertEqual(waits, [0, 30, 60, 120])
        self.assertEqual([sent["lostWaits"] for _, _, sent in requests], [waits])
        self.assertEqual(requests[0][1]["kind"], "actionLost")
        doc = item_state.read(gh, 5)[1]
        self.assertEqual(doc["state"], "failed")
        self.assertEqual(doc["attention"]["reason"], "outage")
        self.assertIsNone(doc.get("again"))
        pull = target if command in ("fix", "review") else None
        self.assertEqual(found["state"], "waits")
        self.assertEqual(found["reason"], autopilot.person(host.outage_do(pull), self.WHAT))

    def test_a_lost_plan_waits_for_the_person(self):
        gh = self.github(False)
        stepped(gh, self.CFG, 5, self.request("plan"))
        self.assert_waits_for_the_person(gh, "plan", 5)

    def test_a_lost_go_waits_for_the_person(self):
        gh = self.github(False)
        stepped(gh, self.CFG, 5, self.request("go"))
        self.assert_waits_for_the_person(gh, "go", 5)

    def test_a_lost_go_whose_checks_wait_waits_for_the_person(self):
        gh = self.go_published()
        self.assertEqual(self.pending(gh)["kind"], "runChecks")
        self.assert_waits_for_the_person(gh, "go", 5)

    def test_a_lost_go_whose_checks_a_rate_limit_stopped_goes_on_as_the_persons_review(self):
        gh = self.go_published()
        reset = self.NOW + timedelta(hours=1)
        found, _ = self.lost(gh, "go", 5, limit=reset)
        self.assertEqual(found["state"], "active")
        self.assertIn("`/nexkit review`", found["reason"])
        doc = item_state.read(gh, 5)[1]
        self.assertEqual(doc["state"], "checking")
        self.assertEqual(doc["again"], {"person": True})
        [wait] = [w for w in doc["waits"] if w["for"] == "githubLimit"]
        self.assertEqual(wait["until"], autopilot.iso(reset))
        # At the reset the review that the pause names starts, and its checks run again as the
        # person's.
        found, _ = self.lost(gh, "review", 6, limit=reset, now=reset + timedelta(minutes=1))
        self.assertEqual((found["state"], found["command"]), ("start", "review"))
        self.assertEqual(self.pending(gh).get("by"), "person")

    def test_a_lost_fix_waits_for_the_person(self):
        gh = self.github(True)
        stepped(gh, self.CFG, 5, self.request("fix"))
        self.assert_waits_for_the_person(gh, "fix", 6)

    def test_a_lost_fix_whose_checks_wait_waits_for_the_person(self):
        gh = self.fix_pushed()
        self.assertEqual(self.pending(gh)["kind"], "runChecks")
        self.assert_waits_for_the_person(gh, "fix", 6)

    def test_a_lost_review_waits_for_the_person(self):
        gh = self.github(True)
        stepped(gh, self.CFG, 5, self.request("review"))
        self.assertEqual(self.pending(gh)["kind"], "runChecks")
        self.assert_waits_for_the_person(gh, "review", 6)

    def test_a_lost_review_run_waits_for_the_person(self):
        gh = self.review_run()
        self.assertEqual(self.pending(gh)["kind"], "runAgent")
        self.assert_waits_for_the_person(gh, "review", 6)

    def test_checks_after_a_branch_update_of_a_persons_go_are_still_the_persons(self):
        self.CFG = make_config(autopilot={"enabled": True}, conflicts={"auto_resolve": True})
        gh = self.go_published()
        behind = host._event(
            "changeObserved",
            5,
            None,
            "behind",
            changeId="6",
            version=self.VERSION,
            conflicts=False,
            merged=False,
            empty=False,
            behind=True,
            base="main",
        )
        stepped(gh, self.CFG, 5, behind, kind="runChecks")
        pending = item_state.read(gh, 5)[1]["pending"]
        [update] = [a for a in pending if a["kind"] == "updateChange"]
        self.assertNotIn("by", update)
        updated = self.published("updated", "b" * 40, self.VERSION)
        stepped(gh, self.CFG, 5, updated, kind="updateChange")
        self.assert_waits_for_the_person(gh, "go", 5)


class StoredStopsTest(HostCase):
    """A blocked or failed `/nexkit go`, a stopped or timed-out round, a usage limit, a transient
    error, a resume that comes due and a lost command store the engine's answer at the next
    revision when they run in the item's group, and only preview it otherwise."""

    NOW = datetime(2026, 10, 11, 5, 0, tzinfo=UTC)
    START = {"basis": "b", "target": 5, "note": "", "remember": {}}
    GO = {"issue": 5, "pr": None, "action": "implement"}
    PLAN = {"issue": 5, "pr": None, "action": "plan"}

    def setUp(self):
        super().setUp()
        self.cfg = pilot(answer="recommended", labels={"on-hold": {"hold": True}})
        self.ends = None
        # A round's own result takes this process's run id, which other tests of the suite set to
        # small numbers. Pin it, so that it never equals the number of a plan run of this class.
        pinned = mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "9000"})
        pinned.start()
        self.addCleanup(pinned.stop)
        # The state that the setup's run stored: the created state, unless a setup says more.
        self.store_state = lambda: seed(self.gh, self.cfg, 5, now=self.NOW)
        self.issue(5)
        self.planned = self.plan(5)
        # The plan run's link, so that its result has the event id of that run.
        self.planned_run = {"url": f"https://github.com/acme/app/actions/runs/{self.runs}"}

    def stored(self):
        """The item has the state that the setup's run stored (`store_state`), at revision 1
        when nothing else was stored. A `/nexkit go` that `going` left running has stopped by
        then (`ends`)."""
        self.store_state()
        if self.ends:
            self.ends()

    def go_stored(self, **fields):
        """The state of a `/nexkit go` round on its way: the plan that `setUp` posted is taken,
        which leaves `working` with the implement run pending, as the engine answers it. `fields`
        are then stored over it at the next revision."""
        doc = self.plan_taken(5, self.planned, **self.planned_run)
        return restate(self.gh, 5, **fields) if fields else doc

    def started(self, **fields):
        """The run of the stage of issue 5 that `fields` name (a plan by default) is on its way,
        as `progress.start` shows it: the stage that a usage limit or a transient error stops.
        Its state is the one the engine stores while that run is pending, with the count of
        transient retries when `fields` give a `retry`."""
        decision = {
            "action": "plan",
            "issue": 5,
            "pr": None,
            "target": 5,
            "branch": "nexkit/issue-5",
            "base": "main",
            "head": None,
            "note": "",
            "auto": False,
            "run_id": "7",
            **fields,
        }
        progress.start(self.gh, decision)
        again = {"again": {"transient": fields["retry"]}} if "retry" in fields else {}
        if decision["action"] == "plan":
            self.store_state = lambda: plan_running(self.gh, self.cfg, 5, waits=[], **again)
        elif decision["action"] == "implement":
            self.store_state = lambda: self.go_stored(**again)
        else:
            self.store_state = lambda: round_stored(
                self.gh,
                self.cfg,
                5,
                decision["pr"],
                decision["head"],
                state="fixing",
                pending=[engine_run("fix", decision["head"])],
                **again,
            )

    def read(self):
        return item_state.read(self.gh, 5)

    def going(self, **run):
        """A `/nexkit go` that runs now and stops with the marker `run` once the item's state is
        stored, as it does in production: the stored state waits for the implement run. Its run
        comment is returned, and `ends` ends it."""
        self.runs += 1
        url = f"https://github.com/acme/app/actions/runs/{self.runs}"
        started = {"url": url, "command": "go", "status": "running"}
        comment = self.gh.comment(5, render_run(started, "Running."))
        ended = {"url": url, "command": "go", "status": "failure", **run}
        self.ends = lambda: self.gh.update_comment(comment["id"], render_run(ended, "Done."))
        self.store_state = self.go_stored
        return comment

    def blocked(self):
        run = {"outcome": "agent_blocked", "questions": questions([{**ASKED, "closes": 0}])}
        return self.going(attention="Answer them.", **run)

    def timed_out(self):
        """A `/nexkit go` that runs now and runs out of time once the item's state is stored."""
        return self.going(outcome="agent_error", timed_out=True)

    def after_go(self, write=False):
        comments = self.gh.comments(5)
        comment, run = [(c, r) for c, r in run_comments(comments) if "command" in r][-1]
        record = autopilot.find_record(comments)[1]
        issue = self.gh.issues[5]
        return host.after_go(
            self.gh, self.cfg, issue, comment, run, record, self.START, comments, write=write
        )

    def stopped(self, write=False, number=5):
        comments = self.gh.comments(number)
        _, run = [(c, r) for c, r in run_comments(comments) if "command" in r][-1]
        record = autopilot.find_record(comments)[1]
        issue = self.gh.issues[number]
        return host.stopped(
            self.gh, self.cfg, issue, run, record, self.START, comments, write=write
        )

    def paused(self, command="plan", at="2026-10-11T04:40:00Z", **resume):
        record = {"command": command, "number": 5, "note": "", "auto": "resume", "at": at}
        run = {"url": "https://x/runs/1", "command": command, "status": "paused"}
        run["resume"] = {**record, **resume}
        comment = self.gh.comment(5, render_run(run, "⏸️ Paused."))
        # Paused shortly before `NOW`, well within the window that `maintain.paused_runs` reads.
        comment["created_at"] = "2026-10-11T04:30:00Z"
        # The plan run is paused at its usage limit: no run is pending, and the limit's wait
        # runs until `at`, as the engine leaves it.
        wait = {"id": "w1.1", "for": "usageLimit", "until": at, "on": None}
        self.store_state = lambda: plan_running(self.gh, self.cfg, 5, pending=[], waits=[wait])
        return run

    def lost(self, write=False, now=None):
        record = {"command": "go", "target": 5, "at": "2026-10-11T04:50:00Z", "tries": 1}
        fields = {"command": "go", "target": 5, "note": "", "remember": {}}
        return host.lost_again(
            self.gh,
            self.cfg,
            self.gh.issues[5],
            record,
            now or self.NOW,
            "the run ended without a report",
            fields,
            write=write,
        )

    def calls(self):
        """(name, setup, call) of each decision, where `call(write)` carries it out."""
        agent = {"status": "blocked", "output": {"questions": [{**ASKED, "closes": 0}]}}
        timed_out = {"timed_out": True}
        return [
            ("after_go", self.blocked, self.after_go),
            (
                "round_carried_on",
                self.blocked,
                lambda write: host.round_carried_on(
                    self.gh, self.cfg, self.gh.issues[5], self.GO, agent, write=write
                ),
            ),
            ("stopped", self.timed_out, self.stopped),
            (
                "stop_carried_on",
                self.timed_out,
                lambda write: host.stop_carried_on(
                    self.gh, self.cfg, self.gh.issues[5], self.GO, timed_out, write=write
                ),
            ),
            (
                "stage_limited",
                self.started,
                lambda write: host.stage_limited(
                    self.gh, self.cfg, self.PLAN, "2026-10-11T04:40:00Z", write=write
                ),
            ),
            (
                "stage_transient",
                self.started,
                lambda write: host.stage_transient(
                    self.gh, self.cfg, self.PLAN, self.NOW, "Overloaded", write=write
                ),
            ),
            (
                "resumes",
                self.paused,
                lambda write: host.resumes(
                    self.gh, self.cfg, {"resume": self.resume_record()}, 5, self.NOW, write=write
                ),
            ),
            ("lost_again", self.going, self.lost),
        ]

    def resume_record(self):
        return {"command": "plan", "number": 5, "at": "2026-10-11T04:40:00Z"}

    def spied(self):
        seen, real = [], host.step

        def spy(state, event, found_policies):
            found = real(state, event, found_policies)
            seen.append(found)
            return found

        return seen, spy

    def test_each_decision_stores_the_engine_s_answer_at_the_next_revision(self):
        for name, setup, call in self.calls():
            with self.subTest(decision=name):
                self.setUp()
                setup()
                self.stored()
                before = self.read()[1]["revision"]
                seen, spy = self.spied()
                with mock.patch.object(host, "step", spy):
                    call(True)
                doc = self.read()[1]
                self.assertEqual(doc["revision"], before + 1)
                # The row of events is one write: the state after the last of them.
                self.assertEqual({**doc, "revision": 0}, {**seen[-1]["state"], "revision": 0})

    def test_without_write_the_comments_and_the_revision_stay(self):
        for name, setup, call in self.calls():
            with self.subTest(decision=name):
                self.setUp()
                setup()
                self.stored()
                before = copy.deepcopy(self.gh.comments(5))
                call(False)
                self.assertEqual(self.gh.comments(5), before)
                self.assertEqual(self.read()[1]["revision"], 1)

    def test_a_due_tick_of_a_lost_command_is_stored_with_the_loss_as_one_write(self):
        self.going()
        self.stored()
        # One start was lost already, so this loss waits, and its tick is due long after.
        before = restate(self.gh, 5, again={"lost": 1})["revision"]
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            step = self.lost(write=True, now=self.NOW + timedelta(hours=5))
        self.assertEqual((step["state"], step["command"]), ("start", "go"))
        # Two events reach the engine, and one write stores the state after the last of them.
        self.assertEqual(len(seen), 2)
        doc = self.read()[1]
        self.assertEqual(doc["revision"], before + 1)
        self.assertEqual({**doc, "revision": 0}, {**seen[-1]["state"], "revision": 0})
        self.assertEqual((doc["waits"], doc["again"]), ([], {"lost": 2}))

    def test_a_decision_with_no_state_comment_stores_nothing(self):
        self.blocked()
        self.ends()
        before = copy.deepcopy(self.gh.comments(5))
        # The created state in memory has no pending action for the stopped run to answer, so the
        # decision is refused, and nothing is posted or stored.
        with self.assertRaises(host.Refused):
            self.after_go(write=True)
        self.assertEqual(self.gh.comments(5), before)
        self.assertEqual(self.read(), (None, None))

    def test_a_comment_after_the_round_is_stored_with_its_result_as_one_answer(self):
        # A round with nothing to answer waits for a person, until the comment plans it again.
        self.going(outcome="agent_blocked", attention="Secret.")
        self.stored()
        self.gh.human_comment(5, "Keep it, but only for a day.")
        before = self.read()[1]["revision"]
        seen, spy = self.spied()
        with mock.patch.object(host, "step", spy):
            self.after_go(write=True)
        self.assertEqual(len(seen), 2)
        self.assertEqual(self.read()[1]["revision"], before + 1)

    def test_the_sweep_does_not_send_the_result_that_report_stored_again(self):
        self.blocked()
        self.stored()
        before = self.read()[1]
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(self.runs)}):
            self.assertTrue(
                host.round_carried_on(
                    self.gh, self.cfg, self.gh.issues[5], self.GO, self.agent(), write=True
                )
            )
        stored = self.read()[1]
        self.assertEqual(stored["revision"], before["revision"] + 1)
        self.assertIn(f"run-{self.runs}", stored["recentEvents"])
        sent = []
        real = host.step

        def spy(state, event, found_policies):
            sent.append(event["kind"])
            return real(state, event, found_policies)

        with mock.patch.object(host, "step", spy):
            step = self.after_go(write=True)
        # Nothing reaches the engine, and the step is the answer that `report` stored.
        self.assertEqual(sent, [])
        self.assertEqual(self.read()[1], stored)
        self.assertEqual((step["state"], step["command"]), ("start", "go"))
        self.assertEqual(step["answers"], [{"question": ASKED["question"], "answer": "Keep it"}])

    def agent(self):
        return {"status": "blocked", "output": {"questions": [{**ASKED, "closes": 0}]}}

    def sent(self):
        """The events that reach `step`, in order, and the patch that records them."""
        sent, real = [], host.step

        def spy(state, event, found_policies):
            sent.append(event["kind"])
            return real(state, event, found_policies)

        return sent, mock.patch.object(host, "step", spy)

    def test_the_sweep_starts_the_split_that_report_stored_with_no_second_result(self):
        self.timed_out()
        self.stored()
        timed_out = {"timed_out": True}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(self.runs)}):
            self.assertTrue(
                host.stop_carried_on(
                    self.gh, self.cfg, self.gh.issues[5], self.GO, timed_out, write=True
                )
            )
        stored = self.read()[1]
        self.assertIn(f"run-{self.runs}", stored["recentEvents"])
        self.assertEqual(stored["state"], "planning")
        sent, spy = self.sent()
        with spy:
            step = self.stopped(write=True)
        # Nothing reaches the engine: the step is the split plan that `report` stored.
        self.assertEqual(sent, [])
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(step["remember"], {"split_asked": True})
        self.assertEqual(self.read()[1], stored)

    def test_the_sweep_sends_the_result_that_report_did_not_store(self):
        self.timed_out()
        self.stored()
        before = self.read()[1]
        sent, spy = self.sent()
        with spy:
            step = self.stopped(write=True)
        self.assertEqual(sent, ["actionFinished"])
        self.assertEqual((step["state"], step["command"]), ("start", "plan"))
        self.assertEqual(self.read()[1]["revision"], before["revision"] + 1)

    def test_a_part_at_the_deepest_level_waits_for_a_person_after_a_time_out(self):
        self.issue(12)
        for number in (13, 14, 15):
            body = f"<!-- nexkit:part {number - 1} -->\nPart."
            self.issue(number, body=body, user=BOT_LOGIN)
            self.gh.parents[number] = number - 1
        plan = self.plan(15)
        url = "https://github.com/acme/app/actions/runs/15"
        started = {"url": url, "command": "go", "status": "running"}
        comment = self.gh.comment(15, render_run(started, "Running."))
        self.plan_taken(15, plan)
        ended = {**started, "status": "failure", "outcome": "agent_error", "timed_out": True}
        self.gh.update_comment(comment["id"], render_run(ended, "Done."))
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            step = self.stopped(write=True, number=15)
        # The depth is the stored one: the sweep reads no parent of the part.
        request = asked_step(answer)[-1]
        self.assertGreaterEqual(request["state"]["depth"], self.cfg["autopilot"]["max_depth"])
        self.assertEqual(step["state"], "waits")
        depth = autopilot.DEPTH_REASON.format(depth=self.cfg["autopilot"]["max_depth"])
        reason = autopilot.person(autopilot.TIMED_OUT_DO, depth)
        self.assertEqual(step["reason"], reason)
        self.assertEqual(item_state.read(self.gh, 15)[1]["state"], "failed")

    def test_a_part_waits_for_a_person_at_the_level_that_max_depth_sets(self):
        self.cfg = pilot(answer="recommended", max_depth=1)
        self.issue(12)
        self.issue(13, body="<!-- nexkit:part 12 -->\nPart.", user=BOT_LOGIN)
        self.gh.parents[13] = 12
        plan = self.plan(13)
        url = "https://github.com/acme/app/actions/runs/13"
        started = {"url": url, "command": "go", "status": "running"}
        comment = self.gh.comment(13, render_run(started, "Running."))
        self.plan_taken(13, plan)
        ended = {**started, "status": "failure", "outcome": "agent_error", "timed_out": True}
        self.gh.update_comment(comment["id"], render_run(ended, "Done."))
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            step = self.stopped(write=True, number=13)
        self.assertEqual(asked_step(answer)[-1]["state"]["depth"], 1)
        self.assertEqual(step["state"], "waits")
        reason = autopilot.person(autopilot.TIMED_OUT_DO, autopilot.DEPTH_REASON.format(depth=1))
        self.assertEqual(step["reason"], reason)
        self.assertIn("1 levels deep", step["reason"])
        self.assertEqual(item_state.read(self.gh, 13)[1]["state"], "failed")

    def fix_running(self):
        """Issue 5's pull request 6, whose fix round is running with its state stored, and the
        decision of that round."""
        self.gh.add_pull(6, 5, head_sha="c" * 40)
        self.run_comment(5, "go", outcome="pr_opened")
        decision = {"action": "fix", "issue": 5, "pr": 6, "head": "c" * 40, "run_id": "7"}
        progress.start(self.gh, {**decision, "target": 6, "branch": "nexkit/issue-5"})
        round_stored(
            self.gh,
            self.cfg,
            5,
            6,
            "c" * 40,
            state="fixing",
            pending=[engine_run("fix", "c" * 40)],
        )
        return decision

    def test_the_count_of_a_blocked_fix_round_sends_nothing_after_report_stored_its_stop(self):
        fix = self.fix_running()
        blocked = {"status": "blocked", "output": {"questions": [{**ASKED, "closes": 0}]}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "7"}):
            self.assertTrue(
                host.stop_carried_on(self.gh, self.cfg, self.gh.issues[5], fix, blocked, write=True)
            )
            stored = self.read()[1]
            self.assertIn("run-7", stored["recentEvents"])
            self.assertIn("answers", stored["asked"])
            sent, spy = self.sent()
            with spy:
                counted = host.stopped_counts(self.gh, self.cfg, 5, 6, "c" * 40, False, write=True)
        self.assertEqual(sent, [])
        self.assertEqual(counted, stored["rounds"]["counted"])
        self.assertEqual(self.read()[1], stored)

    def test_a_stop_carried_on_in_a_report_run_again_in_the_same_run_sends_nothing(self):
        blocked = {"status": "blocked", "output": {"questions": [{**ASKED, "closes": 0}]}}
        timed_out = {"timed_out": True}
        for name, result in (("blocked", blocked), ("timed out", timed_out)):
            with self.subTest(stop=name):
                self.setUp()
                fix = self.fix_running()
                with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "7"}):
                    first = host.stop_carried_on(
                        self.gh, self.cfg, self.gh.issues[5], fix, result, write=True
                    )
                    stored = self.read()[1]
                    self.assertIn("run-7", stored["recentEvents"])
                    comments = copy.deepcopy(self.gh.comments(5))
                    sent, spy = self.sent()
                    with spy:
                        second = host.stop_carried_on(
                            self.gh, self.cfg, self.gh.issues[5], fix, result, write=True
                        )
                self.assertEqual(sent, [])
                self.assertEqual(second, first)
                self.assertEqual(self.read()[1], stored)
                self.assertEqual(self.gh.comments(5), comments)

    def test_the_count_of_a_stopped_round_with_no_pending_fix_run_is_the_stored_one(self):
        self.fix_running()
        comment, doc = self.read()
        emptied = {**doc, "revision": doc["revision"] + 1, "pending": []}
        emptied["rounds"] = {**doc["rounds"], "counted": 2}
        self.assertTrue(item_state.write(self.gh, 5, emptied, (comment, doc)))
        stored = self.read()[1]
        sent, spy = self.sent()
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "7"}), spy:
            counted = host.stopped_counts(self.gh, self.cfg, 5, 6, "c" * 40, False, write=True)
        self.assertEqual(sent, [])
        self.assertEqual(counted, 2)
        self.assertEqual(self.read()[1], stored)

    def test_the_count_of_a_stopped_round_that_report_did_not_store_sends_its_event(self):
        self.fix_running()
        before = self.read()[1]
        sent, spy = self.sent()
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "7"}), spy:
            host.stopped_counts(self.gh, self.cfg, 5, 6, "c" * 40, False, write=True)
        self.assertEqual(sent, ["actionFinished"])
        self.assertEqual(self.read()[1]["revision"], before["revision"] + 1)

    def test_a_blocked_fix_round_that_needs_protected_paths_stores_the_wait_for_a_person(self):
        fix = self.fix_running()
        output = {"questions": [{**ASKED, "closes": 0}], "protected_paths": [".github/x.yml"]}
        blocked = {"status": "blocked", "output": output}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "7"}):
            carried = autopilot.carries_on(self.gh, self.cfg, fix, "agent_blocked", blocked)
        self.assertFalse(carried)
        doc = self.read()[1]
        self.assertEqual(doc["attention"]["reason"], "handMadeChange")
        self.assertIn("run-7", doc["recentEvents"])

    def test_an_edited_state_comment_refuses_each_decision(self):
        for name, setup, call in self.calls():
            with self.subTest(decision=name):
                self.setUp()
                setup()
                self.stored()
                comment, _ = self.read()
                comment["editors"] = [BOT_LOGIN, "mallory"]
                with self.assertRaises(host.Refused):
                    call(True)

    def test_a_run_paused_at_a_usage_limit_that_the_step_starts_clears_its_wait(self):
        self.started()
        self.stored()
        until = host.stage_limited(self.gh, self.cfg, self.PLAN, "2026-10-11T04:40:00Z", write=True)
        self.assertEqual(until, "2026-10-11T04:40:00Z")
        waiting = self.read()[1]
        [wait] = waiting["waits"]
        self.assertEqual(wait["for"], "usageLimit")
        # `report` shows the pause on the run's comment, with the record that resumes it.
        comment, run = [(c, r) for c, r in run_comments(self.gh.comments(5)) if "url" in r][-1]
        run = {**run, "status": "paused", "resume": {**self.resume_record(), "auto": "resume"}}
        self.gh.update_comment(comment["id"], render_run(run, "⏸️ Paused."))
        lines = maintain.resume_one(
            self.gh, self.cfg, 5, comment["id"], "nexkit.yml", "main", now=self.NOW
        )
        self.assertEqual(lines, ["Resumed /nexkit plan on #5."])
        doc = self.read()[1]
        self.assertEqual([w for w in doc["waits"] if w["for"] == "usageLimit"], [])
        # The wait is over; the engine's `wait` notice stays in the outbox, which only a
        # run of work reads. Exactly one agent run is on its way.
        runs = [(a["kind"], a["stage"]) for a in doc["pending"] if a["kind"] == "runAgent"]
        self.assertEqual(runs, [("runAgent", "plan")])
        self.assertEqual(doc["revision"], waiting["revision"] + 1)

    def test_a_run_paused_at_github_s_rate_limit_that_the_step_starts_clears_its_wait(self):
        self.started()
        self.stored()
        host.stage_limited(self.gh, self.cfg, self.PLAN, "2026-10-11T04:40:00Z", write=True)
        [wait] = self.read()[1]["waits"]
        # The engine stored the wait of GitHub's limit: the same one under the other `for`.
        restate(self.gh, 5, waits=[{**wait, "for": "githubLimit"}])
        record = {**self.resume_record(), "for": "githubLimit", "auto": "resume:githubLimit"}
        self.assertTrue(
            host.resumes(self.gh, self.cfg, {"resume": record}, 5, self.NOW, write=True)
        )
        doc = self.read()[1]
        self.assertEqual(doc["waits"], [])
        runs = [(a["kind"], a["stage"]) for a in doc["pending"] if a["kind"] == "runAgent"]
        self.assertEqual(runs, [("runAgent", "plan")])

    def test_a_resume_ticks_the_wait_that_its_record_names(self):
        self.started()
        self.stored()
        cases = [
            ({"for": "githubLimit"}, {}, "githubLimit"),
            ({"for": "usageLimit"}, {}, "usageLimit"),
            ({"for": "GITHUBLIMIT", "retry": 1}, {}, "githubLimit"),
            # A record from before records named their limit, whether or not a rate limit
            # stopped the run.
            ({}, {}, "usageLimit"),
            ({}, {"limited": True}, "usageLimit"),
            ({"retry": 2}, {}, "time"),
            ({"for": "bogus"}, {}, "usageLimit"),
        ]
        for fields, extra, expected in cases:
            with self.subTest(record=fields, run=extra):
                record = {**self.resume_record(), **fields}
                with mock.patch.object(
                    host, "decide_all", return_value=(None, [({}, [{"kind": "runAgent"}])])
                ) as decided:
                    host.resumes(self.gh, self.cfg, {"resume": record, **extra}, 5, self.NOW)
                self.assertEqual(decided.call_args.kwargs["wait"], expected)

    def test_a_record_with_no_limit_still_clears_a_stored_usage_limit_wait_of_a_limited_run(self):
        self.started()
        self.stored()
        host.stage_limited(self.gh, self.cfg, self.PLAN, "2026-10-11T04:40:00Z", write=True)
        self.assertEqual([w["for"] for w in self.read()[1]["waits"]], ["usageLimit"])
        run = {"resume": self.resume_record(), "limited": True}
        self.assertTrue(host.resumes(self.gh, self.cfg, run, 5, self.NOW, write=True))
        self.assertEqual(self.read()[1]["waits"], [])

    def test_a_third_transient_stop_counts_from_the_stored_runs_again(self):
        self.cfg = pilot(answer="recommended", labels={"on-hold": {"hold": True}})
        self.cfg["retry"]["wait_minutes"] = [15, 30]
        self.started(action="implement", retry=2)
        self.stored()
        self.assertEqual(self.read()[1]["again"], {"transient": 2})
        # The run's own input lost its count: the stored one decides.
        self.assertNotIn("retry", self.GO)
        found = host.stage_transient(self.gh, self.cfg, self.GO, self.NOW, "Overloaded", write=True)
        self.assertEqual(found, ("failed",))
        # An implement round with no change ends for a person as a round that failed.
        self.assertEqual(self.read()[1]["attention"]["reason"], "roundFailed")

    def test_a_resume_of_a_round_on_a_pull_request_decides_on_its_issue(self):
        # The paused round's comment is on the pull request, but the state is the issue's.
        self.cfg["retry"]["wait_minutes"] = [15]
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.started(action="fix", pr=6, target=6, head=HEAD)
        self.stored()
        fix = {"issue": 5, "pr": 6, "action": "fix", "head": HEAD}
        found = host.stage_transient(self.gh, self.cfg, fix, self.NOW, "Overloaded", write=True)
        self.assertEqual(found[0], "later")
        waiting = self.read()[1]
        self.assertEqual([w["for"] for w in waiting["waits"]], ["time"])
        record = {"command": "fix", "number": 6, "at": found[1], "retry": 1}
        self.assertTrue(
            host.resumes(self.gh, self.cfg, {"resume": record}, 6, self.NOW, write=True)
        )
        doc = self.read()[1]
        self.assertEqual(doc["waits"], [])
        runs = [(a["kind"], a["stage"]) for a in doc["pending"] if a["kind"] == "runAgent"]
        self.assertEqual(runs, [("runAgent", "fix")])

    def test_a_setup_stop_on_a_head_behind_its_base_hands_out_why_the_engine_starts_no_update(self):
        self.cfg["conflicts"]["auto_resolve"] = True
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.started(action="fix", pr=6, target=6, head=HEAD)
        self.stored()
        fix = {"issue": 5, "pr": 6, "action": "fix", "head": HEAD}
        seen = {}
        found = host.stage_transient(
            self.gh,
            self.cfg,
            fix,
            self.NOW,
            "Setup failed",
            write=True,
            behind={"conflicts": True},
            setup=True,
            seen=seen,
        )
        self.assertEqual(found[0], "later")
        self.assertEqual(seen, {"updateWithheld": "conflicts"})

    def test_a_setup_stop_whose_update_starts_leaves_the_reason_unset(self):
        self.cfg["conflicts"]["auto_resolve"] = True
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.started(action="fix", pr=6, target=6, head=HEAD)
        self.stored()
        fix = {"issue": 5, "pr": 6, "action": "fix", "head": HEAD}
        seen = {}
        found = host.stage_transient(
            self.gh,
            self.cfg,
            fix,
            self.NOW,
            "Setup failed",
            write=True,
            behind={"conflicts": False},
            setup=True,
            seen=seen,
        )
        self.assertEqual(found, ("update",))
        self.assertEqual(seen, {})

    def test_an_untrusted_stop_of_an_automatic_fix_round_gives_its_count_back(self):
        self.gh.add_pull(6, 5, head_sha=HEAD)
        self.started(action="fix", pr=6, target=6, head=HEAD)
        self.stored()
        before = self.read()[1]
        pending = [a["stage"] for a in before["pending"] if a["kind"] == "runAgent"]
        self.assertEqual(pending, ["fix"])
        rounds = {**before["rounds"], "automatic": True, "counted": 2}
        before = restate(self.gh, 5, rounds=rounds)
        fix = {"issue": 5, "pr": 6, "action": "fix", "head": HEAD}
        sent = []
        real = host.program.call

        def spy(name, request):
            sent.append(request)
            return real(name, request)

        with mock.patch.object(host.program, "call", spy):
            state = host.stage_untrusted(self.gh, self.cfg, fix, "@bob edited it", write=True)
        # The engine hears the stored state and the run's untrusted result, once.
        [request] = sent
        self.assertEqual(request["state"], before)
        result = request["event"]["result"]
        self.assertTrue(result["untrusted"])
        self.assertEqual(request["event"]["kind"], "actionFinished")
        stored = self.read()[1]
        self.assertEqual(stored, state)
        self.assertEqual(stored["revision"], before["revision"] + 1)
        self.assertEqual(stored["state"], "failed")
        self.assertEqual(stored["attention"]["reason"], "untrusted")
        self.assertEqual(stored["attention"]["text"], "@bob edited it")
        self.assertEqual(stored["rounds"]["counted"], 1)
        self.assertNotIn("automatic", stored["rounds"])

    def test_an_untrusted_stop_with_no_configuration_raises_and_stores_nothing(self):
        self.started(action="implement")
        self.stored()
        before = copy.deepcopy(self.gh.comments(5))
        with self.assertRaises(host.Refused):
            host.stage_untrusted(self.gh, None, self.GO, "No.", write=True)
        self.assertEqual(self.gh.comments(5), before)

    def test_one_issue_resumes_twice_on_the_stored_state(self):
        # The second wait of an issue gets its own tick: the engine ignores an id that it holds.
        self.cfg["retry"]["wait_minutes"] = [15, 30]
        self.started()
        self.stored()
        stop = host.stage_transient
        first = stop(self.gh, self.cfg, self.PLAN, self.NOW, "Overloaded", write=True)
        self.assertEqual(first[0], "later")
        record = {"command": "plan", "number": 5, "at": first[1], "retry": 1}
        resume = {"resume": record}
        self.assertTrue(host.resumes(self.gh, self.cfg, resume, 5, self.NOW, write=True))
        self.assertEqual(self.read()[1]["waits"], [])
        later = self.NOW + timedelta(minutes=20)
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "8"}):
            second = host.stage_transient(
                self.gh, self.cfg, {**self.PLAN, "retry": 1}, later, "Overloaded", write=True
            )
        self.assertEqual(second[0], "later")
        self.assertNotEqual(second[1], first[1])
        record = {"command": "plan", "number": 5, "at": second[1], "retry": 2}
        self.assertTrue(host.resumes(self.gh, self.cfg, {"resume": record}, 5, later, write=True))
        doc = self.read()[1]
        self.assertEqual(doc["waits"], [])
        runs = [(a["kind"], a["stage"]) for a in doc["pending"] if a["kind"] == "runAgent"]
        self.assertEqual(runs, [("runAgent", "plan")])

    def test_the_resume_run_without_a_configuration_raises_and_stores_nothing(self):
        self.stored()
        self.paused()
        before = copy.deepcopy(self.gh.comments(5))
        with self.assertRaises(host.Refused):
            host.resumes(self.gh, None, {"resume": self.resume_record()}, 5, self.NOW)
        self.assertEqual(self.gh.comments(5), before)

    def hold(self):
        self.gh.issues[5].update(labels=[{"name": "on-hold"}], milestone={"number": 1})
        self.gh.add_milestone(1)

    def hold_kinds(self, seeded_held):
        """The kinds of the events that a usage limit sends, when the item's state is stored
        with the hold label already on the issue, or before the label came. The label that came
        during the plan leaves the stored state held: the engine's answer to `held` is stored
        after the plan, as the host sends it, since a plan never starts on a held item."""
        self.started()
        self.stored()
        self.hold()
        if seeded_held:
            held = host._event("held", 5, None, "held-5", reason="on-hold")
            support.store_steps(self.gh, self.cfg, 5, [held])
        with mock.patch.object(host.program, "call", wraps=ANSWER) as answer:
            host.stage_limited(
                self.gh, self.cfg, self.PLAN, "2026-10-11T04:40:00Z", label="on-hold", write=True
            )
        return [call.args[1]["event"]["kind"] for call in answer.call_args_list]

    def test_a_stored_state_that_is_held_gets_no_held_event_before_the_stop(self):
        self.assertEqual(self.hold_kinds(True), ["actionFinished"])

    def test_a_state_stored_before_the_label_came_gets_held_first(self):
        self.assertEqual(self.hold_kinds(False), ["held", "actionFinished"])
        self.assertTrue(self.read()[1]["hold"])


class ConflictUpToDateTest(HostCase):
    """The end of a conflict round whose agent job found that the base branch merges cleanly:
    the engine's answer, as a name, from the stored state alone."""

    HEAD = "c" * 40
    REVIEW = {"round": 1, "version": HEAD, "verdict": "approve", "findings": []}

    def stored(self, cfg, review=None, pending=True, **rounds):
        """Issue 5 with its fix round on pull request 6 running at `HEAD`, whose last review is
        `review` (an approval of the head by default), under the configuration `cfg`."""
        self.cfg = cfg
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        last = review or self.REVIEW
        rounds = {"lastReview": last, "criteria": ["met"], "conflicts": 1, **rounds}
        round_stored(
            self.gh,
            cfg,
            5,
            6,
            self.HEAD,
            state="fixing",
            pending=[engine_run("fix", self.HEAD)] if pending else [],
            rounds=rounds,
        )

    def end(self, write=False):
        decision = {"issue": 5, "pr": 6, "head": self.HEAD}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "7"}):
            return host.conflict_up_to_date(self.gh, self.cfg, decision, write=write)

    def read(self):
        return item_state.read(self.gh, 5)[1]

    def test_a_review_of_the_head_leaves_the_item_ready_while_a_person_merges(self):
        self.stored(make_config(merge={"auto": False}))
        self.assertEqual(self.end(), "ready")

    def test_a_review_of_the_head_merges_with_automatic_merging_on(self):
        self.stored(make_config(merge={"auto": True}))
        self.assertEqual(self.end(), "merge")

    def test_a_review_of_an_earlier_version_reviews_the_head_again(self):
        self.stored(make_config(merge={"auto": True}), review={**self.REVIEW, "version": "b" * 40})
        self.assertEqual(self.end(), "review")

    def test_a_round_with_no_pending_fix_run_is_refused(self):
        self.stored(make_config(merge={"auto": True}), pending=False)
        before = self.read()
        with self.assertRaises(host.Refused):
            self.end(write=True)
        self.assertEqual(self.read(), before)

    def test_a_missing_state_is_refused(self):
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        self.cfg = make_config()
        with self.assertRaises(host.Refused):
            self.end(write=True)

    def test_the_end_is_stored_once_and_counts_no_automatic_fix_round(self):
        self.stored(make_config(merge={"auto": False}), counted=2)
        before = self.read()
        self.assertEqual(self.end(), "ready")
        self.assertEqual(self.read(), before)  # a preview stores nothing
        self.assertEqual(self.end(write=True), "ready")
        after = self.read()
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual(after["state"], "ready")
        self.assertEqual(after["rounds"]["counted"], 2)
        self.assertEqual([a for a in after["pending"] if a["kind"] == "runAgent"], [])
        self.assertIn(f"uptodate-6-{self.HEAD}-run-7", after["recentEvents"])

    def test_a_second_end_of_the_same_run_is_not_stored_again(self):
        self.stored(make_config(merge={"auto": False}))
        self.assertEqual(self.end(write=True), "ready")
        revision = self.read()["revision"]
        with self.assertRaises(host.Refused):
            self.end(write=True)
        self.assertEqual(self.read()["revision"], revision)


class NoChangeAskedTest(HostCase):
    """The end of a fix round that carried writers' plain comments and whose agent job found
    that they ask for no change (`host.no_change_asked`): the engine's answer, as a name, from the
    stored state alone."""

    HEAD = "c" * 40
    REVIEW = {"round": 1, "version": HEAD, "verdict": "approve", "findings": []}

    def stored(self, cfg, review=None, carrying=True, record=None, **fields):
        """Issue 5 with its fix round on pull request 6 running at `HEAD`, which carries the
        change of requirements `record`, under the configuration `cfg`."""
        self.cfg = cfg
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        last = review or self.REVIEW
        change = {"since": "2026-01-02T00:00:00Z", **({"carrying": True} if carrying else {})}
        round_stored(
            self.gh,
            cfg,
            5,
            6,
            self.HEAD,
            state="fixing",
            pending=[engine_run("fix", self.HEAD)],
            rounds={"lastReview": last, "criteria": ["met"], "started": 1, "counted": 1},
            requirementsChanged=record or change,
            **fields,
        )

    def end(self, ran=None, write=False):
        decision = {"issue": 5, "pr": 6, "head": self.HEAD}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "7"}):
            return host.no_change_asked(self.gh, self.cfg, decision, ran, write=write)

    def read(self):
        return item_state.read(self.gh, 5)[1]

    def test_a_review_of_the_head_leaves_the_item_ready_while_a_person_merges(self):
        self.stored(make_config(merge={"auto": False}))
        self.assertEqual(self.end(), "ready")

    def test_a_review_of_the_head_merges_with_automatic_merging_on(self):
        self.stored(make_config(merge={"auto": True}))
        self.assertEqual(self.end(), "merge")

    def test_a_review_of_an_earlier_version_reviews_the_head_again(self):
        self.stored(make_config(merge={"auto": True}), review={**self.REVIEW, "version": "b" * 40})
        self.assertEqual(self.end(), "review")

    def test_a_held_item_waits(self):
        self.stored(make_config(merge={"auto": True}), hold=True)
        self.assertEqual(self.end(), "waits")

    def test_the_end_is_stored_drops_the_change_and_counts_no_round(self):
        self.stored(make_config(merge={"auto": False}))
        before = self.read()
        self.assertEqual(self.end(), "ready")
        self.assertEqual(self.read(), before)  # a preview stores nothing
        tokens = {"input": 9, "cached": 0, "output": 1}
        spent = {**host.AGENT, "tokens": tokens, "seconds": 4, "output": None}
        self.assertEqual(self.end(spent, write=True), "ready")
        after = self.read()
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertNotIn("requirementsChanged", after)
        self.assertEqual(after["rounds"]["counted"], 1)
        self.assertEqual(after["rounds"]["started"], 0)
        self.assertEqual(after["used"]["tokens"]["input"], 9)
        self.assertIn(f"nochange-6-{self.HEAD}-run-7", after["recentEvents"])

    def test_a_later_change_stays_and_starts_its_own_round(self):
        self.stored(
            make_config(merge={"auto": False}),
            record={
                "since": "2026-01-02T00:00:00Z",
                "carrying": True,
                "next": "2026-01-03T00:00:00Z",
            },
        )
        answer = self.end(write=True)
        self.assertIn(answer, ("carry", "waits", "ready"))
        record = self.read().get("requirementsChanged")
        self.assertEqual((record or {}).get("since"), "2026-01-03T00:00:00Z")
        self.assertNotIn("next", record or {})

    def test_a_fix_round_that_carries_no_change_is_refused(self):
        self.stored(make_config(merge={"auto": True}), carrying=False)
        before = self.read()
        with self.assertRaises(host.Refused):
            self.end(write=True)
        self.assertEqual(self.read(), before)

    def test_a_second_end_of_the_same_run_is_not_stored_again(self):
        self.stored(make_config(merge={"auto": False}))
        self.assertEqual(self.end(write=True), "ready")
        revision = self.read()["revision"]
        with self.assertRaises(host.Refused):
            self.end(write=True)
        self.assertEqual(self.read()["revision"], revision)


class NotRunTest(HostCase):
    """The end of an agent run that the stored state holds as pending and that never started
    (`host.not_run`): None without one, and otherwise the engine's answer, as a name, with the
    run that was let go, from the stored state alone."""

    HEAD = "c" * 40
    REVIEW = {"round": 1, "version": HEAD, "verdict": "approve", "findings": []}

    def stored(self, cfg, review=None, run=None, state="fixing", observed=None):
        """Issue 5 with its fix round on pull request 6 at `HEAD` pending, as `run` (an unstarted
        fix run by default) and last reviewed as `review` (an approval of the head by default)."""
        self.cfg = cfg
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        rounds = {"lastReview": review or self.REVIEW, "criteria": ["met"], "conflicts": 0}
        round_stored(
            self.gh,
            cfg,
            5,
            6,
            self.HEAD,
            state=state,
            pending=[run or engine_run("fix", self.HEAD)],
            rounds=rounds,
            observed=observed,
        )

    def read(self):
        return item_state.read(self.gh, 5)[1]

    def lose(self, write=False):
        return host.not_run(self.gh, self.cfg, 5, 6, write=write)

    def test_a_state_with_no_pending_run_gives_none_and_stores_nothing(self):
        self.stored(
            make_config(), run=action("runChecks", changeVersion=self.HEAD), state="checking"
        )
        before = self.read()
        self.assertIsNone(self.lose(write=True))
        self.assertEqual(self.read(), before)

    def test_a_run_that_started_is_left_alone(self):
        self.stored(make_config(), run={**engine_run("fix", self.HEAD), "started": True})
        before = self.read()
        self.assertIsNone(self.lose(write=True))
        self.assertEqual(self.read(), before)

    def test_a_review_of_the_head_merges_with_automatic_merging_on(self):
        self.stored(make_config(merge={"auto": True}))
        word, found, _ = self.lose()
        self.assertEqual((word, found["id"], found["stage"]), ("merge", "a2.1", "fix"))

    def test_a_review_of_the_head_leaves_the_item_ready_while_a_person_merges(self):
        self.stored(make_config(merge={"auto": False}))
        self.assertEqual(self.lose()[0], "ready")

    def test_a_conflict_observed_on_the_head_starts_the_conflict_round(self):
        observed = {"changeId": "6", "version": self.HEAD, "conflicts": True}
        observed.update(merged=False, empty=False)
        cfg = make_config(merge={"auto": True}, conflicts={"auto_resolve": True})
        self.stored(cfg, observed=observed)
        self.assertEqual(self.lose()[0], "round")

    def test_a_review_that_requested_changes_waits_for_a_person(self):
        review = {**self.REVIEW, "verdict": "request_changes"}
        self.stored(make_config(merge={"auto": True}), review=review)
        word, found, state = self.lose()
        self.assertEqual((word, state["state"]), ("waits", "failed"))
        self.assertEqual(found["id"], "a2.1")

    def test_a_plan_run_that_never_started_waits_for_a_person(self):
        self.cfg = make_config()
        self.gh.add_issue(5)
        plan_running(self.gh, self.cfg, 5)
        word, found, state = self.lose()
        self.assertEqual((word, found["stage"], state["state"]), ("waits", "plan", "failed"))

    def test_the_answer_is_stored_once_and_no_run_stays_pending(self):
        self.stored(make_config(merge={"auto": False}))
        before = self.read()
        self.assertEqual(self.lose()[0], "ready")
        self.assertEqual(self.read(), before)  # a preview stores nothing
        self.assertEqual(self.lose(write=True)[0], "ready")
        after = self.read()
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual([a for a in after["pending"] if a["kind"] == "runAgent"], [])
        self.assertIn("notrun-5-a2.1", after["recentEvents"])
        self.assertIsNone(self.lose(write=True))

    def test_an_item_with_no_stored_state_has_no_pending_run(self):
        self.gh.add_issue(5)
        self.cfg = make_config()
        self.assertIsNone(self.lose(write=True))
        self.assertIsNone(item_state.read(self.gh, 5)[1])


class StepLostTest(HostCase):
    """The answer to a `step` run that GitHub never started twice (`host.step_lost`): the stored
    agent run that has not started is lost with no wait to start it again, so the item fails with
    the reason `outage`. The answer is the engine's `actionLost`, stored by the sending job."""

    HEAD = "c" * 40
    NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    def stored(self, run=None):
        """Issue 5 with its plan run pending, as `run` (an unstarted plan run by default)."""
        self.cfg = make_config()
        self.gh.add_issue(5)
        plan_running(self.gh, self.cfg, 5)
        if run is not None:
            comment, doc = item_state.read(self.gh, 5)
            doc["pending"] = [run]
            self.gh.update_comment(comment["id"], item_state.render(doc))

    def read(self):
        return item_state.read(self.gh, 5)[1]

    def lose(self):
        return host.step_lost(self.gh, self.cfg, 5, self.NOW)

    def test_an_unstarted_run_is_lost_with_no_wait_and_the_item_waits_for_a_person(self):
        self.stored()
        before = self.read()
        action, state = self.lose()
        self.assertEqual(action["stage"], "plan")
        self.assertEqual((state["state"], state["attention"]["reason"]), ("failed", "outage"))
        after = self.read()
        self.assertEqual(after, state)
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual([a for a in after["pending"] if a["kind"] == "runAgent"], [])
        self.assertIn(f"step-lost-5-{action['id']}", after["recentEvents"])
        # No wait to start the run again: a person decides.
        self.assertNotIn("time", {w["for"] for w in after.get("waits") or []})

    def test_the_engine_is_asked_with_an_actionLost_and_no_waits(self):
        self.stored()
        asked = []
        real = host.step

        def step(state, event, found):
            asked.append((event, found))
            return real(state, event, found)

        with mock.patch.object(host, "step", step):
            self.lose()
        [(event, found)] = asked
        self.assertEqual(event["kind"], "actionLost")
        self.assertEqual(found["lostWaits"], [])
        self.assertIsNone(event["tokens"])

    def test_a_second_call_for_the_same_run_changes_nothing(self):
        self.stored()
        self.lose()
        after = self.read()
        self.assertIsNone(self.lose())
        self.assertEqual(self.read(), after)

    def test_a_run_that_started_is_not_lost_and_nothing_is_stored(self):
        self.stored()
        comment, doc = item_state.read(self.gh, 5)
        doc["pending"] = [{**a, "started": True} for a in doc["pending"]]
        self.gh.update_comment(comment["id"], item_state.render(doc))
        before = self.read()
        self.assertIsNone(self.lose())
        self.assertEqual(self.read(), before)

    def test_a_state_with_no_pending_agent_run_stores_nothing(self):
        self.stored()
        comment, doc = item_state.read(self.gh, 5)
        doc["pending"] = []
        self.gh.update_comment(comment["id"], item_state.render(doc))
        before = self.read()
        self.assertIsNone(self.lose())
        self.assertEqual(self.read(), before)

    def test_an_item_with_no_state_comment_stores_nothing(self):
        self.cfg = make_config()
        self.gh.add_issue(5)
        self.assertIsNone(self.lose())
        self.assertIsNone(item_state.read(self.gh, 5)[1])

    def test_with_no_configuration_it_is_refused_before_it_reads_anything(self):
        self.gh.add_issue(5)
        self.gh.calls.clear()
        with self.assertRaises(host.Refused):
            host.step_lost(self.gh, None, 5, self.NOW)
        self.assertEqual(self.gh.calls, [])


class ProgramTransportTest(HostCase):
    """`host.step` and the sweep reach the real `nexkit-engine` program (`nexkit/program.py`),
    which the other tests stand in for in process (`tests/engine_here.py`); a program that fails
    is a refusal."""

    def setUp(self):
        super().setUp()
        real = mock.patch.object(program, "call", engine_here.REAL)
        real.start()
        self.addCleanup(real.stop)
        self.gh.add_milestone(1)
        self.cfg = pilot(scope=None, max_parallel=1, priority=[], labels={})

    def command(self, *code):
        """Patch the program's command for the block of the test: a Python that runs `code`."""
        return mock.patch.object(program, "COMMAND", (sys.executable, "-c", *code))

    def starts(self):
        self.issue(5)
        self.issue(6)
        return [autopilot._step(issue, "start", "no plan yet") for issue in self.gh.issues.values()]

    def swept(self):
        starts = self.starts()
        where = autopilot.scope(self.gh, self.cfg)
        issues = dict(self.gh.issues)
        started = host.sweep(self.cfg, where, starts, issues, 0, {})
        return [one["number"] for one in started], starts

    def test_step_runs_the_engine_program_and_gets_its_answer(self):
        policies = host.policies(self.cfg)
        request = {
            "protocol": 1,
            "call": "step",
            "state": None,
            "event": CREATED,
            "policies": policies,
        }
        with mock.patch("subprocess.run", wraps=subprocess.run) as run:
            found = host.step(None, CREATED, policies)
        [call] = run.call_args_list
        self.assertEqual(call.args[0][1:], ["-P", "-m", "nexkit.engine", "step"])
        self.assertEqual(json.loads(call.kwargs["input"]), request)
        self.assertEqual(found, engine.answer(request))

    def test_the_program_gets_only_what_python_needs_and_none_of_the_jobs_secrets(self):
        secrets = {
            "NEXKIT_APP_KEY": "secret",
            "GITHUB_TOKEN": "token",
            "LANG": "C.UTF-8",
            "PATH": os.environ.get("PATH", "/usr/bin"),
        }
        with (
            mock.patch.dict(os.environ, secrets),
            mock.patch("subprocess.run", wraps=subprocess.run) as run,
        ):
            host.step(None, CREATED, {})
        [call] = run.call_args_list
        self.assertEqual(set(call.kwargs["env"]), {"PATH", "PYTHONPATH", "LANG"})
        self.assertEqual(call.kwargs["env"]["PYTHONPATH"], program.HOME)
        self.assertTrue(Path(program.HOME, "nexkit", "program.py").is_file())

    def test_the_sweep_gets_its_starts_and_waits_from_the_program(self):
        with mock.patch("subprocess.run", wraps=subprocess.run) as run:
            started, starts = self.swept()
        [call] = run.call_args_list
        self.assertEqual(call.args[0][1:], ["-P", "-m", "nexkit.engine", "sweep"])
        with mock.patch.object(program, "call", engine_here.call):
            here_started, here = self.swept()
        self.assertEqual(started, [5])
        self.assertEqual((started, starts), (here_started, here))
        self.assertEqual(
            (starts[1]["state"], starts[1]["person"], starts[1]["reason"]),
            ("waits", False, "1 issues are in progress (max_parallel)"),
        )

    def test_a_program_that_is_missing_is_a_refusal_of_step(self):
        with mock.patch.object(program, "COMMAND", ("/nonexistent/python",)):
            with self.assertRaises(host.Refused) as refused:
                host.step(None, CREATED, {})
        self.assertIn("The engine program failed", str(refused.exception))

    def test_a_program_that_exits_with_no_answer_is_a_refusal_of_step(self):
        with self.command("import sys; print('Traceback: no'); sys.exit(3)"):
            with self.assertRaises(host.Refused) as refused:
                host.step(None, CREATED, {})
        self.assertIn("exit 3", str(refused.exception))

    def test_the_last_line_of_the_error_a_program_printed_is_clipped_not_logged(self):
        with self.command("import sys; sys.stderr.write('x' * 5000); sys.exit(1)"):
            found = program.call("step", {})
        self.assertLess(len(found["error"]), 400)
        self.assertTrue(found["error"].startswith("The engine program failed: exit 1: xxx"))

    def test_a_program_that_runs_past_the_timeout_is_a_refusal_of_step(self):
        with (
            mock.patch.object(program, "TIMEOUT", 0.5),
            self.command("import time; time.sleep(5)"),
            self.assertRaises(host.Refused) as refused,
        ):
            host.step(None, CREATED, {})
        self.assertIn("ran past", str(refused.exception))

    def test_a_program_that_is_missing_leaves_each_start_waiting_for_a_person(self):
        with mock.patch.object(program, "COMMAND", ("/nonexistent/python",)):
            started, starts = self.swept()
        self.assertEqual(started, [])
        for one in starts:
            self.assertEqual((one["state"], one["person"]), ("waits", True))
            self.assertIn("The engine program failed", one["reason"])


class ChangeNoticeTest(HostCase):
    """What NexKit says about a change to an issue after its plan (`host.change_notice`)."""

    def setUp(self):
        super().setUp()
        self.off = make_config()
        self.issue(5)
        self.gh.roles["alice"] = "write"

    def notice(self, cfg=None, **kw):
        return host.change_notice(self.gh, cfg or self.off, 5, self.gh.comments(5), **kw)

    def edited(self, login="alice"):
        text, at = "Please add it, with a cache.", "2026-06-01T00:00:00Z"
        self.gh.edit_issue(5, text, login=login, at=at)

    def test_without_autopilot_a_reply_names_the_edit_and_the_command_that_plans_again(self):
        self.plan(5)
        self.assertEqual(self.notice(reply=True), "")
        self.edited()
        self.assertEqual(
            self.notice(reply=True),
            "`@alice` edited the issue after its plan "
            "([what changed](https://github.com/acme/app/issues/5)). "
            "`/nexkit plan` plans the issue again with the change.",
        )

    def test_a_go_run_comment_says_that_the_round_implements_the_plan_as_it_was(self):
        self.plan(5)
        self.edited()
        found = self.notice()
        self.assertIn("`@alice` edited the issue after its plan", found)
        self.assertIn("this round implements the plan as it was", found)
        self.assertIn("`/nexkit fix <change>`", found)
        self.assertIn("`/nexkit plan`", found)

    def test_a_collaborator_s_comment_after_the_plan_is_named_with_its_link(self):
        self.plan(5)
        said = self.gh.human_comment(5, "Use a cache.", login="bob")
        found = self.notice(reply=True)
        self.assertIn("`@bob` commented on the issue after its plan", found)
        self.assertIn(f"[what changed]({said['html_url']})", found)

    def comment_edited(self, login="alice"):
        said = self.gh.human_comment(5, "Names have at most 200 characters.", login=login)
        self.plan(5)
        self.gh.edit_comment(said, "Names have at most 300 characters.", at="2099-01-01T00:00:00Z")
        return said

    def test_a_writer_s_edit_of_their_own_comment_after_the_plan_is_named_with_its_link(self):
        said = self.comment_edited()
        found = self.notice(reply=True)
        self.assertTrue(found.startswith("`@alice` edited their comment after its plan"), found)
        self.assertIn(f"[what changed]({said['html_url']})", found)
        self.assertIn("`/nexkit plan` plans the issue again with the change.", found)

    def test_a_round_says_that_an_edit_of_a_comment_waits_for_its_end(self):
        said = self.gh.human_comment(5, "Names have at most 200 characters.", login="alice")
        run = self.run_comment(5, "plan")
        self.gh.edit_comment(said, "Names have at most 300 characters.", at="2099-01-01T00:00:00Z")
        for stage in ("plan", "implement"):
            found = self.notice(since=run, stage=stage)
            self.assertTrue(
                found.startswith("`@alice` edited their comment while this round ran ("), found
            )
            self.assertIn(f"[what changed]({said['html_url']})", found)
            self.assertIn("The change waits for the round to end", found)

    def test_an_edit_of_a_comment_by_someone_else_is_no_change_to_name(self):
        said = self.comment_edited()
        said["revisions"][-1] = ("bob", said["body"], "2099-01-01T00:00:00Z")
        self.assertEqual(self.notice(reply=True), "")

    def test_a_waiting_change_that_the_host_cannot_name_still_says_the_issue_changed(self):
        self.plan(5)
        seed(self.gh, self.off, 5)
        restate(self.gh, 5, waitingChange={"since": "2026-06-01T00:00:00Z"})
        self.assertTrue(self.notice(reply=True).startswith("The issue changed after its plan."))

    def test_autopilot_or_no_change_after_the_plan_gives_nothing(self):
        self.plan(5)
        self.assertEqual(self.notice(), "")
        self.edited()
        self.assertEqual(self.notice(pilot()), "")
        self.assertEqual(self.notice(pilot(), reply=True), "")
        # Nor an edit by someone who cannot write, a bot, or an issue with no plan.
        self.gh.issue_comments[5].clear()
        self.assertEqual(self.notice(reply=True), "")
        self.plan(5)
        self.gh.revisions[5][-1] = ("bob", "Another text.", "2026-06-01T00:00:00Z")
        self.assertEqual(self.notice(reply=True), "")

    def test_a_reply_waits_while_a_run_is_pending_or_a_pull_request_is_open(self):
        self.plan(5)
        self.edited()
        holds = ({"change": {"id": "6", "version": "a" * 40}}, {"pending": [{"kind": "runAgent"}]})
        for field in holds:
            with mock.patch.object(host, "stored", return_value=(None, field)):
                self.assertEqual(self.notice(reply=True), "")
                # The run comment of a go says it even then.
                self.assertTrue(self.notice())

    def test_a_round_says_that_a_change_waits_for_its_end(self):
        run = self.run_comment(5, "plan")
        self.edited()
        for stage, auto, then in (
            ("plan", False, "then `/nexkit plan` plans the issue again with it."),
            ("plan", True, "then autopilot plans the issue again with it."),
            ("implement", False, "`/nexkit fix <change>` carries it on there."),
            ("implement", True, "`/nexkit fix <change>` carries it on."),
        ):
            found = self.notice(pilot() if auto else self.off, since=run, stage=stage)
            self.assertTrue(
                found.startswith("`@alice` edited the issue while this round ran ("), found
            )
            self.assertIn("The change waits for the round to end", found)
            self.assertTrue(found.endswith(then), found)

    def test_a_round_with_no_change_after_its_comment_says_nothing(self):
        self.gh.edit_issue(5, "An earlier text.", at="2025-01-01T00:00:00Z")
        run = self.run_comment(5, "plan")
        self.assertEqual(self.notice(since=run, stage="plan"), "")
        self.assertEqual(self.notice(since=run, stage="fix"), "")
        self.gh.human_comment(5, "/nexkit plan")
        self.assertEqual(self.notice(since=run, stage="plan"), "")

    def test_a_github_error_gives_nothing(self):
        self.plan(5)
        self.edited()
        with mock.patch.object(self.gh, "issue_edits", side_effect=GitHubError(500, "down")):
            self.assertEqual(self.notice(reply=True), "")

    def round_on_pull(self, stage="fix"):
        """The run comment of a round of pull request 6, which issue 5's NexKit pull request is
        open, and what `change_notice` needs of it: (the comment, the pull request's comments)."""
        self.gh.add_pull(6, 5)
        self.run_comment(6, stage)
        return self.pull_round()

    def pull_round(self):
        found = self.gh.comments(6)
        return found[-1], found

    def requirements_notice(self, run, pull_comments, cfg=None, stage="fix"):
        return self.notice(cfg, since=run, stage=stage, pull_comments=pull_comments)

    def test_a_fix_or_review_round_says_that_a_change_waits_for_a_round_that_carries_it_on(self):
        self.round_on_pull()
        said = self.gh.human_comment(6, "Allow 200.", login="alice", at="2026-06-01T00:00:00Z")
        edit = "A name has at most 200 characters."
        for stage in ("fix", "review"):
            run, comments = self.pull_round()
            with_pilot = self.requirements_notice(run, comments, pilot(), stage)
            self.assertEqual(
                with_pilot,
                f"`@alice` commented while this round ran ([what changed]({said['html_url']})). "
                "The change waits for the round to end, then one fix round carries it on and "
                "revises the plan's criteria.",
            )
            without = self.requirements_notice(run, comments, self.off, stage)
            self.assertEqual(
                without,
                f"`@alice` commented while this round ran ([what changed]({said['html_url']})). "
                "The change waits for the round to end, then `/nexkit fix <change>` on this "
                "pull request carries it on.",
            )
        # An edit of the issue after the comment is the newest change, named with the issue's link.
        self.gh.edit_issue(5, edit, at="2026-07-01T00:00:00Z")
        run, comments = self.pull_round()
        found = self.requirements_notice(run, comments)
        self.assertTrue(found.startswith("`@alice` edited the issue while this round ran ("), found)
        self.assertIn("[what changed](https://github.com/acme/app/issues/5)", found)

    def test_a_round_on_a_pull_request_names_no_line_for_what_is_no_change_of_requirements(self):
        run, _ = self.round_on_pull()
        for login, body in (
            ("bob", "Allow 200."),  # cannot write
            ("alice", "/nexkit fix Allow 200."),  # a command
            ("alice", "/nexkit review"),
        ):
            self.gh.human_comment(6, body, login=login, at="2026-06-01T00:00:00Z")
        self.gh.edit_issue(5, "Allow 200.", login=BOT_LOGIN, at="2026-06-01T00:00:00Z")
        self.gh.edit_issue(5, "Allow 300.", login="bob", at="2026-06-02T00:00:00Z")
        # A change before the round's comment is no change during it.
        self.gh.human_comment(6, "Allow 400.", login="alice", at="2025-01-01T00:00:00Z")
        _, comments = self.pull_round()
        for stage in ("fix", "review"):
            self.assertEqual(self.requirements_notice(run, comments, stage=stage), "")
            self.assertEqual(self.requirements_notice(run, comments, pilot(), stage), "")
        # A round that is given no pull request's comments says nothing.
        self.assertEqual(self.notice(since=run, stage="fix"), "")

    def test_a_round_tells_whether_a_writer_changed_the_requirements_after_it_began(self):
        run, _ = self.round_on_pull()
        url = f"https://github.com/acme/app/actions/runs/{self.runs}"

        def after():
            """Whether the round, as `report` looks for it, has a change after its comment."""
            with mock.patch.object(reports, "run_url", return_value=url):
                return reports._changed_during_round(self.gh, {"issue": 5}, 6)

        self.assertFalse(after())
        # A change before the round's comment, and one of a reader or of a bot, is no change
        # during the round.
        self.gh.human_comment(6, "Allow 400.", login="alice", at="2025-01-01T00:00:00Z")
        self.gh.human_comment(6, "Allow 500.", login="bob", at="2026-06-01T00:00:00Z")
        self.assertFalse(after())
        self.gh.human_comment(6, "Allow 200.", login="alice", at="2026-06-01T00:00:00Z")
        self.assertTrue(after())
        # A run comment that is not found, or a GitHub that fails, makes no claim.
        with mock.patch.object(reports, "run_url", return_value=url + "0"):
            self.assertFalse(reports._changed_during_round(self.gh, {"issue": 5}, 6))
        with mock.patch.object(self.gh, "comments", side_effect=GitHubError(500, "down")):
            self.assertFalse(after())
        self.assertTrue(
            host.requirements_changed_since(
                self.gh, 5, self.gh.comments(5), self.gh.comments(6), run["created_at"], 6
            )
        )

    def stored_change(self, **fields):
        """Item 5 stored with its pull request 6 open, a change of requirements that began at the
        issue's edit, and no run of an agent, as a writer's edit leaves it without autopilot."""
        self.gh.add_pull(6, 5)
        seed(self.gh, self.off, 5)
        self.gh.edit_issue(5, "Allow 200.", at="2026-06-01T00:00:00Z")
        return restate(
            self.gh,
            5,
            state="ready",
            change={"id": "6", "version": "a" * 40},
            requirementsChanged={"since": "2026-05-01T00:00:00Z"},
            **fields,
        )

    def test_without_autopilot_a_reply_names_the_fix_that_carries_a_change_of_requirements_on(self):
        self.stored_change()
        found = self.notice(reply=True)
        self.assertEqual(
            found,
            "`@alice` edited the issue "
            "([what changed](https://github.com/acme/app/issues/5)) while pull request #6 is "
            "open. `/nexkit fix <change>` on the pull request carries the change on and "
            "revises the plan's criteria.",
        )
        # A plain comment on the pull request is named with its own link.
        said = self.gh.human_comment(6, "Allow 300.", login="olivia", at="2026-07-01T00:00:00Z")
        found = self.notice(reply=True)
        self.assertTrue(found.startswith("`@olivia` commented ("), found)
        self.assertIn(f"[what changed]({said['html_url']})", found)

    def test_a_reply_says_no_more_once_a_fix_round_carried_the_change_on(self):
        self.stored_change()
        self.assertTrue(self.notice(reply=True))
        # The fix round that published has cleared the record (`requirements_carried`).
        read = item_state.read(self.gh, 5)
        doc = {k: v for k, v in read[1].items() if k != "requirementsChanged"}
        doc["revision"] += 1
        self.assertTrue(item_state.write(self.gh, 5, doc, read))
        self.assertEqual(self.notice(reply=True), "")

    def test_a_reply_says_nothing_while_an_agent_run_is_pending_or_with_autopilot(self):
        self.stored_change(pending=[engine_run("fix", "a" * 40)])
        self.assertEqual(self.notice(reply=True), "")
        restate(self.gh, 5, pending=[])
        self.assertTrue(self.notice(reply=True))
        self.assertEqual(self.notice(pilot(), reply=True), "")

    def test_a_reply_names_a_change_that_the_host_cannot_find_as_a_change_of_requirements(self):
        self.stored_change()
        self.gh.revisions[5][-1] = ("bob", "Another text.", "2026-06-01T00:00:00Z")
        self.assertEqual(
            self.notice(reply=True),
            "The requirements changed while pull request #6 is open. `/nexkit fix <change>` on "
            "the pull request carries the change on and revises the plan's criteria.",
        )

    def test_the_lines_of_a_change_of_requirements_are_redacted_unmentioned_and_open_no_marker(
        self,
    ):
        token = "ghp_" + "a" * 30
        hostile = f"@carol <!-- nexkit:run x --> {token} {{who}}{{link}}"
        self.stored_change()
        run, comments = self.round_on_pull()
        self.gh.human_comment(6, "Allow 300.", login="alice", at="2026-07-01T00:00:00Z")
        _, comments = self.pull_round()
        reply = hostile + " {pull}"
        with mock.patch.object(host, "CHANGE_REQUIREMENTS_REPLY", reply):
            lines = [self.notice(reply=True)]
        with mock.patch.dict(host.CHANGE_DURING, {("fix", False): hostile}):
            lines.append(self.notice(since=run, stage="fix", pull_comments=comments))
        for found in lines:
            self.assertTrue(found)
            self.assertNotIn("<!--", found)
            self.assertNotIn(token, found)
            self.assertIn("`@carol`", found)
            self.assertNotIn("\n", found)

    def test_the_line_is_redacted_unmentioned_and_opens_no_marker(self):
        self.plan(5)
        self.gh.human_comment(5, "Use a cache.", login="bob")
        token = "ghp_" + "a" * 30
        hostile = f"@carol <!-- nexkit:run x --> {token} for `@{{login}}`"
        with mock.patch.object(host, "WHO_COMMENTED", hostile):
            found = self.notice(reply=True)
        self.assertNotIn("<!--", found)
        self.assertNotIn(token, found)
        self.assertIn("`@carol`", found)
        self.assertNotIn("\n", found)
