"""Each work item's state document in a comment of NexKit's App
(docs/engine.md#the-state-document): written only as the next revision of the one read, and
never past GitHub's comment size."""

import base64
import copy
import json
import re
import unittest
from pathlib import Path
from unittest import mock

from nexkit import engine, item_state, protocol, publish
from nexkit.engine.machine import blank
from nexkit.protocol.size import (
    DIAGNOSES,
    HISTORY,
    KEY,
    LONGEST,
    MOST,
    SHORTENED,
    STATE_LIMIT,
    dump,
    encoded,
    fit,
    size,
)
from nexkit.state import (
    TEXT_LIMIT,
    confirmed_criteria,
    criteria_boxes,
    formatting_only,
    latest_plan,
    plan_comments,
    record_editors,
    unticked,
    with_ticks,
)
from tests.support import BOT_LOGIN, FakeGitHub

ROOT = Path(__file__).resolve().parent.parent
PERSON = {"id": "octocat", "role": "decides"}
NOW = "2026-11-23T15:01:11Z"


def event(kind, number, **fields):
    return {"protocol": 1, "kind": kind, "id": f"e{number}", "item": "42", "at": NOW, **fields}


CREATED = event(
    "created",
    1,
    itemKind="change",
    title="A work item",
    text={"name": "body", "ref": "42"},
    actors={"plan": "engine", "change": "engine", "review": "engine"},
    plan=None,
    change=None,
)
PLAN = event("requested", 2, what="plan", by=PERSON, note="", plan=None)
HELD = event("held", 3, reason="on-hold")
RELEASED = event("released", 4)


def step(state, event):
    """The engine's answer, as (state, actions, changed)."""
    answer = engine.answer(
        {"protocol": 1, "call": "step", "state": state, "event": event, "policies": {}}
    )
    assert "error" not in answer, answer
    return answer["state"], answer["actions"], answer["changed"]


def created(gh):
    state, _, _ = step(None, CREATED)
    assert item_state.write(gh, 42, state, (None, None))
    return state


class Sleeps:
    def __init__(self):
        self.waits = []

    def __call__(self, seconds):
        self.waits.append(seconds)


class StoreTest(unittest.TestCase):
    def test_a_written_state_reads_back(self):
        gh = FakeGitHub()
        self.assertEqual(item_state.read(gh, 42), (None, None))
        state = created(gh)
        comment, stored = item_state.read(gh, 42)
        self.assertEqual(stored, state)
        self.assertTrue(comment["body"].startswith("### NexKit state"))
        self.assertIn("`new`, at revision 1", comment["body"])

    def test_a_state_comment_that_someone_else_changed_raises_and_one_the_app_changed_reads(self):
        gh = FakeGitHub()
        state = created(gh)
        [comment] = gh.comments(42)
        comment["editors"] = [BOT_LOGIN, "mallory"]
        with self.assertRaises(item_state.Edited) as raised:
            item_state.read(gh, 42)
        self.assertEqual(raised.exception.comment["id"], comment["id"])
        # Also when its marker is gone and only the heading is left.
        comment["body"] = "### NexKit state\n\nNothing is left."
        with self.assertRaises(item_state.Edited):
            item_state.read(gh, 42)
        # Or the marker is left and the heading is gone.
        comment["body"] = f"Mine now.\n\n{item_state.PREFIX}AAAA -->"
        with self.assertRaises(item_state.Edited):
            item_state.read(gh, 42)
        # A comment of the App that is no state comment counts as absent, as before.
        comment["body"] = "Another record of the App."
        self.assertEqual(item_state.read(gh, 42), (None, None))
        # A comment that only the App changed reads as before.
        comment["editors"] = [BOT_LOGIN]
        self.assertEqual(item_state.read(gh, 42), (None, None))
        created_again = FakeGitHub()
        created(created_again)
        [again] = created_again.comments(42)
        again["editors"] = [BOT_LOGIN]
        self.assertEqual(item_state.read(created_again, 42)[1], state)

    def test_a_state_comment_of_a_person_who_edited_it_is_not_one_of_the_apps(self):
        gh = FakeGitHub()
        created(gh)
        [comment] = gh.comments(42)
        comment["user"] = {"login": "mallory", "type": "User"}
        comment["editors"] = ["mallory"]
        self.assertEqual(item_state.read(gh, 42), (None, None))

    def test_a_write_on_a_revision_that_moved_is_not_made(self):
        gh = FakeGitHub()
        created(gh)
        read = item_state.read(gh, 42)
        held, _, _ = step(read[1], HELD)
        self.assertTrue(item_state.write(gh, 42, held, read))
        # A second answer to the state of revision 1, which is no longer stored.
        late, _, _ = step(read[1], PLAN)
        self.assertFalse(item_state.write(gh, 42, late, read))
        self.assertEqual(item_state.read(gh, 42)[1], held)
        # And a first write when a state is already stored.
        self.assertFalse(item_state.write(gh, 42, read[1], (None, None)))
        self.assertEqual(item_state.read(gh, 42)[1], held)

    def test_only_the_next_revision_is_written(self):
        gh = FakeGitHub()
        state, _, _ = step(None, CREATED)
        self.assertFalse(item_state.write(gh, 42, {**state, "revision": 0}, (None, None)))
        created(gh)
        read = item_state.read(gh, 42)
        # The same revision again, as a write that read the state before the stored one
        # was written, and one that skips a revision.
        for revision in (1, 3):
            self.assertFalse(item_state.write(gh, 42, {**read[1], "revision": revision}, read))
        held, _, _ = step(read[1], HELD)
        self.assertTrue(item_state.write(gh, 42, held, read))

    def test_the_stored_revision_is_read_again_by_the_comment_s_id(self):
        gh = FakeGitHub()
        created(gh)
        read = item_state.read(gh, 42)
        held, _, _ = step(read[1], HELD)

        def listed(number):
            raise AssertionError("a write of a stored state lists no comments")

        gh.comments = listed
        self.assertTrue(item_state.write(gh, 42, held, read))

    def test_an_event_whose_write_lost_is_sent_again_on_the_stored_state(self):
        gh = FakeGitHub()
        created(gh)
        seen, sleeps = [], Sleeps()

        def answer(state):
            seen.append(state)
            if len(seen) == 1:
                # Another job stores its answer to a hold after this one read the state.
                other, _, _ = step(state, HELD)
                self.assertTrue(item_state.write(gh, 42, other, item_state.read(gh, 42)))
            return step(state, PLAN)

        state, actions = item_state.apply(gh, 42, answer, sleep=sleeps, jitter=lambda: 0.5)
        self.assertEqual([found["revision"] for found in seen], [1, 2])
        self.assertTrue(seen[1]["hold"])
        self.assertEqual((state["state"], state["hold"], state["revision"]), ("planning", True, 3))
        self.assertEqual([action["kind"] for action in actions], ["runAgent"])
        self.assertEqual(item_state.read(gh, 42)[1], state)
        self.assertEqual(len(gh.comments(42)), 1)
        self.assertEqual(sleeps.waits, [1])

    def test_an_answer_that_moved_the_revision_twice_is_stored_one_revision_after_the_read(self):
        gh = FakeGitHub()
        created(gh)

        def answer(state):
            # Two events in one answer, each of which moved the engine's revision.
            first, _, _ = step(state, HELD)
            second, actions, changed = step(first, {**RELEASED, "id": "e20"})
            self.assertEqual(second["revision"], state["revision"] + 2)
            return second, actions, changed

        read = item_state.read(gh, 42)[1]["revision"]
        state, _ = item_state.apply(gh, 42, answer, sleep=Sleeps())
        self.assertEqual(state["revision"], read + 1)
        self.assertEqual(item_state.read(gh, 42)[1], state)

    def test_an_answer_that_moved_the_revision_twice_still_loses_to_a_write_that_came_first(self):
        gh = FakeGitHub()
        created(gh)
        sleeps = Sleeps()

        def answer(state):
            first, _, _ = step(state, HELD)
            second, actions, changed = step(first, {**RELEASED, "id": f"e{state['revision']}0"})
            # Another job stores a state of its own each time, after this one read.
            other = {**(RELEASED if state["hold"] else HELD), "id": f"e{state['revision']}1"}
            other, _, _ = step(state, other)
            self.assertTrue(item_state.write(gh, 42, other, item_state.read(gh, 42)))
            return second, actions, changed

        with self.assertRaises(item_state.Moved):
            item_state.apply(gh, 42, answer, sleep=sleeps, jitter=lambda: 1.0)
        self.assertEqual(item_state.read(gh, 42)[1]["revision"], 5)
        self.assertEqual(sleeps.waits, [1.5, 3.0, 6.0])

    def test_writes_that_keep_coming_first_stop_the_event_for_the_caller_to_send_again(self):
        gh = FakeGitHub()
        created(gh)
        sleeps = Sleeps()

        def answer(state):
            # Another job's answer to an event of its own each time.
            other = {**(RELEASED if state["hold"] else HELD), "id": f"e{state['revision']}0"}
            other, _, _ = step(state, other)
            item_state.write(gh, 42, other, item_state.read(gh, 42))
            return step(state, PLAN)

        with self.assertRaises(item_state.Moved):
            item_state.apply(gh, 42, answer, sleep=sleeps, jitter=lambda: 1.0)
        self.assertEqual(item_state.read(gh, 42)[1]["state"], "new")
        # Each wait longer than the one before, by a random part.
        self.assertEqual(sleeps.waits, [1.5, 3.0, 6.0])

    def test_the_cursor_moves_only_with_a_caller_that_takes_a_source(self):
        gh = FakeGitHub()
        created(gh)
        self.assertIsNone(item_state.since(item_state.read(gh, 42)[0]))
        first = ("2026-11-23T15:00:00Z", "comment-7")
        item_state.apply(gh, 42, lambda state: step(state, PLAN), since=first)
        read = item_state.read(gh, 42)
        self.assertEqual((item_state.since(read[0]), read[1]["revision"]), (first, 2))
        # Another writer's write keeps it.
        held, _, _ = step(read[1], HELD)
        self.assertTrue(item_state.write(gh, 42, held, read))
        self.assertEqual(item_state.since(item_state.read(gh, 42)[0]), first)
        # A source that is not past it leaves it where it is, and a later one moves it.
        older = ("2026-11-23T14:00:00Z", "comment-9")
        later = ("2026-11-23T15:00:00Z", "review-1")
        for since, found in ((older, first), (first, first), (later, later)):
            item_state.apply(gh, 42, lambda state: step(state, RELEASED), since=since)
            self.assertEqual(item_state.since(item_state.read(gh, 42)[0]), found)
            item_state.apply(gh, 42, lambda state: step(state, HELD), since=since)

    def test_an_answer_that_changed_nothing_still_moves_the_cursor_on_the_same_revision(self):
        gh = FakeGitHub()
        state = created(gh)
        tick = event("tick", 9, wait="none")
        since = ("2026-11-23T15:00:00Z", "issue-event-3")
        found, actions = item_state.apply(gh, 42, lambda state: step(state, tick), since=since)
        self.assertEqual((found, actions), (state, []))
        read = item_state.read(gh, 42)
        self.assertEqual((read[1], item_state.since(read[0])), (state, since))
        # Nothing to write the second time.
        before = copy.deepcopy(gh.issue_comments[42])
        item_state.apply(gh, 42, lambda state: step(state, tick), since=since)
        self.assertEqual(gh.issue_comments[42], before)

    def test_a_cursor_that_loses_to_another_write_is_set_again_on_the_stored_state(self):
        gh = FakeGitHub()
        created(gh)
        tick = event("tick", 9, wait="none")
        since = ("2026-11-23T15:00:00Z", "comment-3")
        seen = []

        def answer(state):
            seen.append(state["revision"])
            if len(seen) == 1:
                other, _, _ = step(state, HELD)
                self.assertTrue(item_state.write(gh, 42, other, item_state.read(gh, 42)))
            return step(state, tick)

        item_state.apply(gh, 42, answer, since=since, sleep=Sleeps())
        read = item_state.read(gh, 42)
        self.assertEqual((seen, read[1]["revision"], read[1]["hold"]), ([1, 2], 2, True))
        self.assertEqual(item_state.since(read[0]), since)

    def test_a_cursor_that_names_no_source_is_not_written(self):
        state, _, _ = step(None, CREATED)
        for since in (("yesterday", "comment-1"), ("2026-11-23T15:00:00Z", "comment 1")):
            with self.assertRaises(item_state.StateError):
                item_state.render(state, since)

    def test_an_answer_that_changes_nothing_writes_nothing(self):
        gh = FakeGitHub()
        state = created(gh)
        before = copy.deepcopy(gh.issue_comments[42])
        tick = event("tick", 9, wait="none")
        found, actions = item_state.apply(gh, 42, lambda state: step(state, tick))
        self.assertEqual((found, actions), (state, []))
        self.assertEqual(gh.issue_comments[42], before)

    def test_of_two_first_writes_the_older_comment_is_the_state(self):
        gh = FakeGitHub()
        state, _, _ = step(None, CREATED)
        other = copy.deepcopy(state)
        other["hold"] = True
        posted = gh.comment

        def racing(number, body):
            # The other first write posts between this one's read and its post.
            gh.comment = posted
            posted(number, item_state.render(other))
            return posted(number, body)

        gh.comment = racing
        self.assertFalse(item_state.write(gh, 42, state, (None, None)))
        self.assertEqual(item_state.read(gh, 42)[1], other)
        self.assertEqual(gh.comments(42)[1]["body"], item_state.LOST_TEXT)

    def test_only_a_marker_of_the_app_where_it_ends_the_comment_counts(self):
        gh = FakeGitHub()
        body = item_state.render({**blank("42"), "revision": 1})
        gh.human_comment(42, body)
        gh.comment(42, f"{body}\n\nA quote after the marker.")
        self.assertEqual(item_state.read(gh, 42), (None, None))

    def test_a_marker_that_holds_no_state_document_is_an_error(self):
        gh = FakeGitHub()
        gh.comment(42, f"{item_state.PREFIX}e30= -->")
        with self.assertRaises(item_state.StateError):
            item_state.read(gh, 42)


def most(path):
    """The `maxItems` of a list of the state, by its path in `state.schema.json`."""
    schema = protocol.load("state.schema.json")
    for part in path.split("."):
        # `[]` names a list's items.
        schema = schema["items"] if part == "[]" else schema["properties"][part]
        schema = schema["anyOf"][0] if "anyOf" in schema else schema
    return schema["maxItems"]


# A text in the characters that take the most bytes: four in UTF-8, or two once JSON writes
# a quote or a backslash.
WORST = '\U0001f600"\\'


def worst(characters):
    return (WORST * characters)[:characters]


def clipped(characters):
    """A text of the history as `textutil.clip` keeps it at most: the limit, and the
    line that ends a shortened text."""
    return worst(characters) + "\n[truncated]"


def history():
    """The most that the state keeps of the history that the prompts show: five fix records
    with every text, 30 failing checks and 30 conflicting files, and a last review of 30
    findings with the longest bodies."""
    fixes = [
        {
            "round": 20 + n,
            "auto": bool(n % 2),
            "diagnosis": bool(n % 2),
            "note": clipped(HISTORY["note"]),
            "summary": clipped(HISTORY["summary"]),
            "cause": clipped(HISTORY["cause"]),
            "failing": [
                {
                    "name": worst(LONGEST["check"]) + "...",
                    "signature": clipped(HISTORY["signature"]),
                }
                for _ in range(most("rounds.fixes.[].failing"))
            ],
            "conflicts": [worst(LONGEST["path"])] * most("rounds.fixes.[].conflicts"),
        }
        for n in range(most("rounds.fixes"))
    ]
    review = {
        "round": 25,
        "version": "f" * 40,
        "verdict": "request_changes",
        "findings": [
            {
                "severity": "blocking" if n % 2 else "suggestion",
                "location": worst(LONGEST["location"]),
                "body": clipped(HISTORY["body"]),
            }
            for n in range(most("rounds.lastReview.findings"))
        ],
        "leftOut": 12,
    }
    return fixes, review


def largest(with_history=True):
    """The largest state the schema allows: every list as long as its `maxItems`, each text
    as long as the engine keeps it, in the characters that take the most bytes, and in the
    outbox the actions that hold texts, whole. Without the history of the fix rounds and the
    last review, which is shortened after everything else, the other texts keep their room."""
    state = blank("4" * 20)
    state.update(
        revision=99,
        state="awaitingApproval",
        change={"id": "9" * 20, "version": "f" * 40},
        attention={"reason": "question", "text": worst(LONGEST["reason"]), "ref": "9" * 20},
        hold=True,
        observed={
            "changeId": "9" * 20,
            "version": "e" * 40,
            "conflicts": True,
            "merged": False,
            "empty": False,
        },
    )
    # A round that runs keeps every policy it started with.
    state["policies"] = {
        "planApproval": "autoWhenClean",
        "reviewAfterFailingChecks": "onlyAfterPassing",
        "accept": "autoWhenPassed",
        "fixRounds": 10,
        "whenRoundsRunOut": "person",
        "conflicts": "resolve",
        "conflictRounds": 10,
        "splits": True,
        "answers": "recommended",
        "splitParts": 10,
        "splitDepth": 10,
    }
    state.update(title=worst(LONGEST["title"]), depth=9)
    state["waits"] = [
        {"id": f"w99.{n}", "for": "blocker", "until": None, "on": str(4000 + n)}
        for n in range(most("waits"))
    ]
    questions = most("plan.questions")
    state["plan"] = {
        "text": {"name": "plan", "ref": "9" * 20},
        "questions": [
            {
                "question": worst(LONGEST["question"]),
                "options": [worst(LONGEST["option"])] * MOST["options"],
                "recommended": 1,
                "closes": MOST["options"],
            }
            for _ in range(questions)
        ],
        "criteria": 50,
        "tooLarge": True,
        "parts": 10,
        "noChange": False,
        "protected": [worst(LONGEST["path"])] * most("plan.protected"),
        "approved": True,
        "split": [
            {"key": n, "title": worst(LONGEST["title"]), "needs": list(range(1, n))}
            for n in range(1, most("plan.split") + 1)
        ],
    }
    # The questions of the round that asked, beside the plan's.
    state["questions"] = {
        "ref": "9" * 20,
        "stage": "implement",
        "items": [
            {
                "question": worst(LONGEST["question"]),
                "options": [worst(LONGEST["option"])] * MOST["options"],
                "recommended": 1,
                "closes": MOST["options"],
                "replans": list(range(1, MOST["options"])),
            }
            for _ in range(most("questions.items"))
        ],
        "noChange": True,
    }
    rounds = state["rounds"]
    rounds.update(started=13, counted=10, conflicts=3, baseFailure="9" * 20, recheck="f" * 40)
    rounds.update(due=True, automatic=True, toCount=True, conflictRound=True)
    rounds["signatures"] = ["sha256:" + "f" * 64] * most("rounds.signatures")
    rounds["findings"] = [
        {"severity": "blocking" if n % 2 else "suggestion", "text": worst(LONGEST["finding"])}
        for n in range(most("rounds.findings"))
    ]
    if with_history:
        rounds["fixes"], rounds["lastReview"] = history()
        rounds["fixRound"] = {"auto": True, "diagnosis": True, "note": clipped(HISTORY["note"])}
    rounds["criteria"] = ["unverifiable"] * most("rounds.criteria")
    rounds["checklist"] = ["not_applicable"] * most("rounds.checklist")
    asked = ["split", "titles", "parts", "fewer", "answers", "replan", "supersede"]
    state["asked"] = (asked * 4)[: most("asked")]
    state["parts"] = [{"item": str(4300 + n), "state": None} for n in range(most("parts"))]
    parts = [
        {**part, "body": {"name": f"part-{part['key']}", "ref": "9" * 20}}
        for part in state["plan"]["split"]
    ]
    state["pending"] = [
        {"id": "a99.1", "kind": "createParts", "next": None, "parts": parts},
        {"id": "a99.2", "kind": "needPerson", "next": None, "reason": "roundsUsedUp"},
        {
            "id": "a99.3",
            "kind": "show",
            "next": None,
            "what": "plan",
            "text": {"name": "a", "ref": "b"},
        },
        {"id": "a99.4", "kind": "runChecks", "next": None, "changeVersion": "f" * 40},
    ]
    state["pending"][1].update(text=worst(LONGEST["reason"]), ref="9" * 20)
    # The rest of the outbox: a person is told one thing at a time, since a notice is taken
    # back when attention changes, so what piles up while a host has not reported is cancels.
    state["pending"] += [
        {"id": f"a99.{n}", "kind": "cancel", "next": None, "action": f"a98.{n}"}
        for n in range(5, most("pending") + 1)
    ]
    state["recentEvents"] = [f"event-{n:040}" for n in range(most("recentEvents"))]
    return state


def decisions(state):
    """What the engine decides from, which fitting a state must keep."""
    plan = state["plan"]
    return (
        state["state"],
        state["title"],
        state["depth"],
        state["attention"]["reason"],
        [(q["recommended"], q.get("closes"), len(q["options"])) for q in plan["questions"]],
        [
            (q["recommended"], q["closes"], q["replans"], len(q["options"]))
            for q in state["questions"]["items"]
        ],
        state["questions"]["noChange"],
        plan["split"],
        len(plan["protected"]),
        [item["severity"] for item in state["rounds"]["findings"]],
        [
            (record["round"], record["auto"], record["diagnosis"], len(record["failing"]))
            for record in state["rounds"].get("fixes", [])
        ],
        state["rounds"].get("fixRound"),
        [item["severity"] for item in state["rounds"].get("lastReview", {}).get("findings", [])],
        {
            key: state["rounds"].get("lastReview", {}).get(key)
            for key in ("round", "version", "verdict", "leftOut")
        },
        state["rounds"]["signatures"],
        state["rounds"]["baseFailure"],
        state["rounds"]["recheck"],
        state["rounds"]["due"],
        state["rounds"]["automatic"],
        state["rounds"]["toCount"],
        state["rounds"]["conflictRound"],
        state["rounds"]["criteria"],
        state["rounds"]["checklist"],
        state["parts"],
        state["pending"],
    )


# What the state-document bullet of docs/engine.md says of each bound the code sets, by its name
# here: the page's phrase, with `{}` where it writes the value.
BOUNDS = {
    "STATE_LIMIT": "{} bytes as JSON",
    "TEXT_LIMIT": "a text field of {} characters",
    "MOST.questions": "{} questions of",
    "MOST.options": "of {} options each",
    "MOST.protected": "{} protected paths",
    "MOST.split": "{} split parts",
    "MOST.findings": "{} findings with the blocking ones first",
    "MOST.signatures": "{} failure signatures",
    "MOST.failing": "{} failing checks, each",
    "KEY": "{}-digit digest",
    "MOST.repeated": "{} checks that repeated",
    "MOST.criteria": "{} criteria and",
    "MOST.checklist": "{} checklist answers",
    "LONGEST.question": "a question at {} characters",
    "LONGEST.option": "an option at {}",
    "LONGEST.title": "a part's at {}",
    "LONGEST.path": "a path at {}",
    "LONGEST.finding": "a finding at {}",
    "LONGEST.location": "a finding's location at {}",
    "LONGEST.reason": "a reason for a person at {}",
    "LONGEST.check": "a check's name at {}",
    "HISTORY.note": "a note at {} characters",
    "HISTORY.summary": "a summary at {}",
    "HISTORY.cause": "a cause at {}",
    "HISTORY.body": "body at {}",
    "HISTORY.signature": "fix record at {}",
    "MOST.fixes": "the latest {} fix records",
    "MOST.fixFailing": "at most {} failing checks",
    "lastReview": "the last review's {} findings",
    "DIAGNOSES": "past the {} that a diagnosis round",
}


def bound(name):
    """The value the code sets for a name of BOUNDS."""
    if name == "lastReview":
        return most("rounds.lastReview.findings")
    table, _, key = name.partition(".")
    if key:
        return {"MOST": MOST, "LONGEST": LONGEST, "HISTORY": HISTORY}[table][key]
    return {
        "STATE_LIMIT": STATE_LIMIT,
        "TEXT_LIMIT": TEXT_LIMIT,
        "KEY": KEY,
        "DIAGNOSES": DIAGNOSES,
    }[name]


class FormattingOnlyTest(unittest.TestCase):
    """An edit that changes only whitespace, Markdown formatting or checkbox states."""

    def test_these_changes_are_formatting_only(self):
        for before, after in (
            ("a  b\n\n\nc", "a b\nc"),
            ("a b\r\nc", "a b\nc"),
            ("- [ ] one\n- [ ] two", "- [x] one\n- [ ] two"),
            ("bold and code", "**bold** and `code`"),
            ("an idea", "an _idea_"),
            ("Title\nitem\nquote", "# Title\n- item\n> quote"),
            ("one\ntwo", "1. one\n2) two"),
            ("same", "same"),
        ):
            with self.subTest(before=before, after=after):
                self.assertTrue(formatting_only(before, after))

    def test_these_changes_are_not(self):
        for before, after in (
            ("snake_case", "snakecase"),
            ("max_rounds 3", "max_rounds 4"),
            ("use port 80", "use port 8080"),
            ("", "a new line"),
            ("a b", "ab"),
            ("- [ ] one", "- [ ] two"),
        ):
            with self.subTest(before=before, after=after):
                self.assertFalse(formatting_only(before, after))


class RecordEditorsTest(unittest.TestCase):
    """Which revisions of a comment change it beyond the state of its checkboxes."""

    TEXT = "- [ ] one\n- [ ] two\n"

    def test_a_box_at_the_start_of_a_list_item_is_ignored(self):
        for text in (
            "- [x] a",
            "* [X] a",
            "+ [ ] a",
            "1. [x] a",
            "2) [x] a",
            "  - [x] a",
            "\t- [x] a",
        ):
            with self.subTest(text):
                self.assertTrue(unticked(text).endswith("[ ] a"))
                self.assertEqual(unticked(text), unticked(text.replace("[x]", "[ ]")))

    def test_a_box_anywhere_else_is_text(self):
        for text in ("a [x] b", "[x] a", "- a [x]", "-[x] a", "- [xx] a", "- [] a", "> - [x] a"):
            with self.subTest(text):
                self.assertEqual(unticked(text), text)

    def test_every_box_is_ignored_even_inside_a_fenced_block(self):
        self.assertEqual(unticked("```\n- [x] a\n```"), "```\n- [ ] a\n```")

    def test_line_endings_are_ignored(self):
        self.assertEqual(unticked("a\r\nb"), "a\nb")

    def test_the_first_revision_counts(self):
        self.assertEqual(record_editors([("nexkit-acme[bot]", self.TEXT)]), ["nexkit-acme[bot]"])
        self.assertEqual(record_editors([]), [])

    def test_a_tick_an_untick_and_line_endings_count_for_nothing(self):
        ticked = self.TEXT.replace("[ ] one", "[x] one")
        revisions = [
            ("app", self.TEXT),
            ("olivia", ticked),
            ("olivia", self.TEXT.replace("\n", "\r\n")),
        ]
        self.assertEqual(record_editors(revisions), ["app"])

    def test_another_change_counts_for_its_editor(self):
        revisions = [("app", self.TEXT), ("olivia", self.TEXT + "x"), ("bob", self.TEXT + "x [x]")]
        self.assertEqual(record_editors(revisions), ["app", "bob", "olivia"])

    def test_a_revision_without_text_and_the_one_after_it_count(self):
        self.assertEqual(record_editors([("app", self.TEXT), ("olivia", None)]), ["app", "olivia"])
        self.assertEqual(
            record_editors([("app", None), ("olivia", self.TEXT), ("bob", self.TEXT)]),
            ["app", "olivia"],
        )

    def test_someone_unnamed_counts_as_the_empty_login(self):
        self.assertEqual(record_editors([("app", self.TEXT), ("", self.TEXT + "x")]), ["", "app"])


class PlanBoxesTest(unittest.TestCase):
    """The boxes of a plan's acceptance criteria, also when the plan continues in more
    comments, and the ticks that change only their states."""

    ITEMS = [f"criterion number {i} holds for the whole thing here" for i in range(30)]

    def plan(self, items=None):
        """The raw comments of a plan whose criteria list is split between its first comment
        and a plan-part comment, with the hidden split lines between them."""
        gh = FakeGitHub()
        gh.add_issue(5)
        output = {
            "summary": "A plan.",
            "acceptance_criteria": items or self.ITEMS,
            "implementation_notes": ["Edit it."],
        }
        with mock.patch("nexkit.publish.TEXT_LIMIT", 1400):
            publish.post_plan(gh, 5, output)
        comments = gh.comments(5)
        ordered = plan_comments(comments, comments[0])
        return comments, ordered

    def test_a_plan_in_one_comment_has_its_boxes_numbered_with_their_lines(self):
        body = "### Acceptance criteria\n\n- [ ] one\n- [x] two\r\n\n### Checklist\n\n- [ ] no"
        self.assertEqual(criteria_boxes([body]), [(0, 2, False, "one"), (0, 3, True, "two")])

    def test_the_section_ends_at_a_heading_a_details_block_or_a_marker(self):
        for end in ("### Checklist", "<details>", "<!-- nexkit:plan x -->"):
            with self.subTest(end):
                body = f"### Acceptance criteria\n\n- [ ] one\n{end}\n- [ ] other"
                self.assertEqual(criteria_boxes([body]), [(0, 2, False, "one")])

    def test_boxes_outside_the_section_and_other_items_are_not_criteria(self):
        body = "- [ ] before\n### Acceptance criteria\n- a note\n  - [ ] nested?\n- [x] one"
        self.assertEqual(criteria_boxes([body]), [(0, 3, False, "nested?"), (0, 4, True, "one")])

    def test_a_list_that_continues_in_the_next_comment_is_numbered_across_them(self):
        _, ordered = self.plan()
        self.assertEqual(len(ordered), 2)
        self.assertIn("<!-- nexkit:split-end 0 0 -->", ordered[0]["body"])
        self.assertIn("<!-- nexkit:split-start 0 -->", ordered[1]["body"])
        self.assertIn("*The plan continues in the next 1 comment.*", ordered[0]["body"])
        boxes = criteria_boxes([c["body"] for c in ordered])
        self.assertEqual([text for *_, text in boxes], self.ITEMS)
        self.assertEqual({at for at, *_ in boxes}, {0, 1})
        lines = [ordered[at]["body"].split("\n")[line] for at, line, *_ in boxes]
        self.assertEqual(lines, [f"- [ ] {item}" for item in self.ITEMS])

    def test_with_ticks_changes_only_the_named_boxes_and_keeps_the_record(self):
        comments, ordered = self.plan()
        boxes = criteria_boxes([c["body"] for c in ordered])
        before = [c["body"] for c in ordered]
        ticks = [{}, {}]
        for i in (0, 20):
            at, line, *_ = boxes[i]
            ticks[at][line] = True
        after = [with_ticks(body, t) for body, t in zip(before, ticks, strict=True)]
        after_boxes = criteria_boxes(after)
        self.assertEqual([b[2] for b in after_boxes], [i in (0, 20) for i in range(30)])
        for old, new in zip(before, after, strict=True):
            self.assertEqual(unticked(old), unticked(new))
            self.assertEqual(len(old), len(new))
        self.assertEqual(with_ticks(after[0], {boxes[0][1]: False}), before[0])
        # The plan is whole and the App's record still.
        for comment, body in zip(ordered, after, strict=True):
            comment["body"] = body
        self.assertEqual(latest_plan(comments)["id"], ordered[0]["id"])

    def test_with_ticks_keeps_carriage_returns_and_other_text(self):
        body = "a\r\n### Acceptance criteria\r\n- [ ] one\r\n- [x] two [x]\r\nend"
        [(_, one, *_), (_, two, *_)] = criteria_boxes([body])
        self.assertEqual(
            with_ticks(body, {one: True, two: False}),
            "a\r\n### Acceptance criteria\r\n- [x] one\r\n- [ ] two [x]\r\nend",
        )
        self.assertEqual(with_ticks(body, {}), body)

    def test_a_plan_with_a_missing_part_has_no_comments(self):
        comments, ordered = self.plan()
        self.assertIsNone(plan_comments(comments[:1], comments[0]))
        self.assertEqual(plan_comments(comments, ordered[0]), ordered)
        one = {"id": 9, "body": "<!-- nexkit:plan -->\n## Plan", "user": comments[0]["user"]}
        self.assertEqual(plan_comments([one], one), [one])


class ConfirmedCriteriaTests(unittest.TestCase):
    """Who confirmed each acceptance criterion, from the edit history of a plan's comments."""

    SINCE = "2026-01-02T00:00:00Z"
    BEFORE, AFTER = "2026-01-01T12:00:00Z", "2026-01-03T00:00:00Z"
    WRITERS = {"olivia", "alice"}

    @staticmethod
    def plan(*ticks, texts=("one", "two", "three")):
        boxes = "\n".join(
            f"- [{'x' if t else ' '}] {text}" for t, text in zip(ticks, texts, strict=False)
        )
        return f"<!-- nexkit:plan -->\n### Acceptance criteria\n\n{boxes}\n\n### Notes\n"

    def confirmed(self, *histories, since=SINCE):
        return confirmed_criteria(list(histories), since, lambda login: login in self.WRITERS)

    def test_a_writers_tick_after_the_start_is_confirmed(self):
        history = [
            (BOT_LOGIN, self.plan(False, False, False), self.BEFORE),
            ("olivia", self.plan(False, False, True), self.AFTER),
        ]
        self.assertEqual(self.confirmed(history), {2: "olivia"})

    def test_the_app_ticking_another_box_leaves_the_writers_tick_confirmed(self):
        history = [
            (BOT_LOGIN, self.plan(False, False, False), self.BEFORE),
            ("olivia", self.plan(False, False, True), self.AFTER),
            (BOT_LOGIN, self.plan(True, False, True), self.AFTER),
        ]
        self.assertEqual(self.confirmed(history), {2: "olivia"})

    def test_a_tick_of_someone_without_write_access_confirms_nothing(self):
        history = [
            (BOT_LOGIN, self.plan(False, False, False), self.BEFORE),
            ("bob", self.plan(False, False, True), self.AFTER),
        ]
        self.assertEqual(self.confirmed(history), {})

    def test_a_tick_before_the_start_confirms_nothing(self):
        history = [
            (BOT_LOGIN, self.plan(False, False, False), self.BEFORE),
            ("olivia", self.plan(False, False, True), self.BEFORE),
        ]
        self.assertEqual(self.confirmed(history), {})
        # Neither does one at the very start, or with no start or time that reads.
        history[1] = ("olivia", history[1][1], self.SINCE)
        self.assertEqual(self.confirmed(history), {})
        history[1] = ("olivia", history[1][1], self.AFTER)
        self.assertEqual(self.confirmed(history, since=None), {})
        self.assertEqual(self.confirmed(history, since="soon"), {})
        history[1] = ("olivia", history[1][1], "later")
        self.assertEqual(self.confirmed(history), {})

    def test_the_apps_own_tick_confirms_nothing(self):
        history = [
            (BOT_LOGIN, self.plan(False, False, False), self.BEFORE),
            (BOT_LOGIN, self.plan(False, False, True), self.AFTER),
        ]
        self.assertEqual(self.confirmed(history), {})

    def test_a_tick_whose_criterion_text_changed_afterwards_confirms_nothing(self):
        history = [
            (BOT_LOGIN, self.plan(False, False, False), self.BEFORE),
            ("olivia", self.plan(False, False, True), self.AFTER),
            (BOT_LOGIN, self.plan(False, False, True, texts=("one", "two", "3")), self.AFTER),
        ]
        self.assertEqual(self.confirmed(history), {})

    def test_a_cleared_tick_confirms_nothing(self):
        history = [
            (BOT_LOGIN, self.plan(False, False, False), self.BEFORE),
            ("olivia", self.plan(False, False, True), self.AFTER),
            ("olivia", self.plan(False, False, False), self.AFTER),
        ]
        self.assertEqual(self.confirmed(history), {})

    def test_a_tick_that_a_writer_set_again_after_another_cleared_it_is_the_last_ones(self):
        history = [
            (BOT_LOGIN, self.plan(False, False, False), self.BEFORE),
            ("olivia", self.plan(False, False, True), self.AFTER),
            ("bob", self.plan(False, False, False), self.AFTER),
            ("alice", self.plan(False, False, True), self.AFTER),
        ]
        self.assertEqual(self.confirmed(history), {2: "alice"})

    def test_a_criterion_added_before_a_box_moves_every_box_after_it(self):
        history = [
            (BOT_LOGIN, self.plan(False, True, texts=("one", "two")), self.BEFORE),
            ("olivia", self.plan(False, False, True, texts=("one", "new", "two")), self.AFTER),
        ]
        # The tick is on the box that "two" moved to, which the writer's revision moved.
        self.assertEqual(self.confirmed(history), {2: "olivia"})
        history = [
            ("olivia", self.plan(False, True, texts=("one", "two")), self.AFTER),
            (BOT_LOGIN, self.plan(False, False, True, texts=("one", "new", "two")), self.AFTER),
        ]
        self.assertEqual(self.confirmed(history), {})

    def test_a_history_that_is_missing_or_has_no_text_confirms_nothing(self):
        ticked = (
            [(BOT_LOGIN, self.plan(False), self.BEFORE), ("olivia", self.plan(True), self.AFTER)],
        )
        self.assertEqual(self.confirmed(*ticked), {0: "olivia"})
        self.assertEqual(self.confirmed(None), {})
        self.assertEqual(self.confirmed([]), {})
        self.assertEqual(
            self.confirmed(
                [(BOT_LOGIN, None, self.BEFORE), ("olivia", self.plan(True), self.AFTER)]
            ),
            {},
        )

    def test_writes_is_asked_only_for_a_login_that_passes_the_other_rules(self):
        asked = []
        history = [
            (BOT_LOGIN, self.plan(False), self.BEFORE),
            ("early", self.plan(True), self.BEFORE),
        ]
        confirmed_criteria([history], self.SINCE, lambda login: asked.append(login) or True)
        history = [
            (BOT_LOGIN, self.plan(False), self.BEFORE),
            (BOT_LOGIN, self.plan(True), self.AFTER),
        ]
        confirmed_criteria([history], self.SINCE, lambda login: asked.append(login) or True)
        self.assertEqual(asked, [])

    def test_the_criteria_are_numbered_across_a_plan_that_continues(self):
        gh = FakeGitHub()
        gh.add_issue(5)
        items = [f"criterion number {i} holds for the whole thing here" for i in range(30)]
        output = {"summary": "A plan.", "acceptance_criteria": items, "implementation_notes": []}
        with mock.patch("nexkit.publish.TEXT_LIMIT", 1400):
            publish.post_plan(gh, 5, output)
        comments = gh.comments(5)
        ordered = plan_comments(comments, comments[0])
        old = [c["body"] for c in ordered]
        boxes = criteria_boxes(old)
        # olivia ticks the first box of each comment, alice the last, after the start.
        first = next(i for i, b in enumerate(boxes) if b[0] == 1)
        new = list(old)
        for index in (0, first, 29):
            at, line, *_ = boxes[index]
            new[at] = with_ticks(new[at], {line: True})
        histories = [
            [
                (BOT_LOGIN, old[at], self.BEFORE),
                ("olivia" if at == 0 else "alice", new[at], self.AFTER),
            ]
            for at in (0, 1)
        ]
        self.assertEqual(self.confirmed(*histories), {0: "olivia", first: "alice", 29: "alice"})
        # A second comment with no history leaves the first's numbering alone.
        self.assertEqual(self.confirmed(histories[0], None), {0: "olivia"})
        # A first comment with none leaves the numbering of the second unknown.
        self.assertEqual(self.confirmed(None, histories[1]), {})


def step_name(group):
    """The name of a step of `size.SHORTENED`: its function and the value that a closure holds,
    such as `_findings:suggestion`."""
    name = group.__qualname__.split(".")[0]
    return name + "".join(f":{cell.cell_contents}" for cell in group.__closure__ or ())


# Each step of `size.SHORTENED` with the words that docs/engine.md gives it, in the page's order.
SHORTENING = (
    ("_findings:suggestion", "the suggestions"),
    ("_findings:blocking", "the blocking findings"),
    ("_questions", "the questions and their options"),
    ("_paths", "the protected paths"),
    ("_attention", "the attention's text"),
    (
        "_repeated",
        f"the names of repeated checks past the {DIAGNOSES} that a diagnosis round looks into",
    ),
    ("_review:suggestion", "the last review's suggestions"),
    ("_review:blocking", "its blocking findings"),
    (
        "_fix_texts",
        "the fix records' notes, summaries and causes and the note of the round under way",
    ),
    ("_fix_checks", "the check names, failure signatures and conflicting files of the fix records"),
    ("_review_files", "the locations of the last review's findings"),
)


class SizeTest(unittest.TestCase):
    def test_the_page_lists_the_shortening_order_of_the_code(self):
        text = (ROOT / "docs" / "engine.md").read_text(encoding="utf-8")
        bullet = text.split("\n- **It has a size.**", 1)[1].split("\n- ", 1)[0]
        bullet = " ".join(bullet.split())
        _, lead, after = bullet.partition("in this order: ")
        listed, kept, _ = after.partition(", which only the host keeps")
        _, history_lead, after = bullet.partition("Only then does it shorten the history: ")
        history, end, _ = after.partition(". ")
        self.assertTrue(
            lead and kept and history_lead and end,
            "the shortening lists in docs/engine.md lost a marker that this test reads",
        )
        page = f"{listed}, {history}"

        code = [step_name(group) for group in SHORTENED]
        named = [name for name, _ in SHORTENING]
        for name in code:
            with self.subTest(name):
                self.assertIn(name, named, f"SHORTENING has no row for the code's step {name}")
        for name in named:
            with self.subTest(name):
                self.assertIn(name, code, f"the code has no step {name}")
        self.assertEqual(code, named)

        spans, position = [], 0
        for name, phrase in SHORTENING:
            with self.subTest(name):
                index = page.find(phrase, position)
                self.assertNotEqual(
                    index, -1, f"the page does not list {phrase!r} after the steps before it"
                )
                spans.append((index, index + len(phrase)))
                position = index + len(phrase)
        pieces, last = [], 0
        for start, stop in spans:
            pieces.append(page[last:start])
            last = stop
        pieces.append(page[last:])
        leftover = " ".join(" ".join(pieces).split()).strip(" ,")
        if not re.fullmatch(r"[\s,]*(?:(?:and|then)[\s,]*)*", leftover):
            self.fail(f"the page lists text that no step of the code gives: {leftover!r}")

    def test_the_page_names_the_bounds_of_the_code(self):
        text = (ROOT / "docs" / "engine.md").read_text(encoding="utf-8")
        bullet = text.split("\n- **It has a size.**", 1)[1].split("\n- ", 1)[0]
        bullet = " ".join(bullet.split())
        for group, table in (("MOST", MOST), ("LONGEST", LONGEST), ("HISTORY", HISTORY)):
            named = {name.split(".")[1] for name in BOUNDS if name.startswith(f"{group}.")}
            self.assertEqual(named, set(table))
        for name in BOUNDS:
            with self.subTest(name):
                self.assertIn(BOUNDS[name].format(f"{bound(name):,}"), bullet)
        # NexKit's own name and the names of encodings hold digits that are not limits.
        rest = re.sub(r"NexKit \d+|UTF-8|base64", "", bullet)
        numbers = re.findall(r"(?<![\w-])\d+(?:,\d{3})*", rest)
        self.assertEqual(
            sorted(int(number.replace(",", "")) for number in numbers),
            sorted(bound(name) for name in BOUNDS),
        )

    def test_a_document_at_the_limit_fits_one_comment(self):
        state = {**blank("42"), "revision": 1}
        state["attention"] = {"reason": "failed", "text": "", "ref": None}
        state["attention"]["text"] = "x" * (STATE_LIMIT - size(state))
        self.assertEqual(size(state), STATE_LIMIT)
        body = item_state.render(state)
        self.assertLessEqual(len(body), TEXT_LIMIT)
        comment = {"id": 1, "body": body, "user": {"login": BOT_LOGIN}}
        self.assertEqual(item_state.find([comment])[1], state)

    def test_a_state_comment_whose_document_the_schema_refuses_stops_the_item(self):
        state = {**blank("42"), "revision": 1}
        old = {**copy.deepcopy(state), "schemaVersion": 1}
        old["used"]["usd"] = 2.37
        self.assertNotEqual(protocol.check(old, "state.1.json"), [])
        self.assertNotEqual(protocol.check(old, "state.schema.json"), [])
        data = base64.b64encode(encoded(old)).decode()
        body = f"### NexKit state\n\n{item_state.PREFIX}{data} -->"
        comment = {"id": 1, "body": body, "user": {"login": BOT_LOGIN}}
        with self.assertRaisesRegex(item_state.StateError, "broken state document"):
            item_state.find([comment])
        # A later comment does not count over it.
        data = base64.b64encode(encoded(state)).decode()
        body = f"### NexKit state\n\n{item_state.PREFIX}{data} -->"
        newer = {"id": 2, "body": body, "user": {"login": BOT_LOGIN}}
        with self.assertRaises(item_state.StateError):
            item_state.find([comment, newer])

    def test_a_state_comment_of_version_1_is_read_as_version_7(self):
        state = {**blank("42"), "revision": 3}
        old = {**state, "schemaVersion": 1}
        self.assertEqual(protocol.check(old, "state.1.json"), [])
        data = base64.b64encode(encoded(old)).decode()
        body = f"### NexKit state\n\n{item_state.PREFIX}{data} -->"
        comment = {"id": 1, "body": body, "user": {"login": BOT_LOGIN}}
        self.assertEqual(item_state.find([comment]), (comment, state))
        self.assertEqual(state["schemaVersion"], 7)
        # A version 1 document that holds a field of version 2 is refused.
        later = {**old, "waitingChange": {"since": "2026-11-23T15:00:00Z"}}
        data = base64.b64encode(encoded(later)).decode()
        body = f"### NexKit state\n\n{item_state.PREFIX}{data} -->"
        with self.assertRaisesRegex(item_state.StateError, "broken state document"):
            item_state.find([{**comment, "body": body}])

    def test_a_state_comment_of_a_later_schema_version_stops_the_item(self):
        later = protocol.load("state.schema.json")["properties"]["schemaVersion"]["const"] + 1
        state = {**blank("42"), "revision": 1, "schemaVersion": later}
        data = base64.b64encode(encoded(state)).decode()
        body = f"### NexKit state\n\n{item_state.PREFIX}{data} -->"
        comment = {"id": 1, "body": body, "user": {"login": BOT_LOGIN}}
        with self.assertRaisesRegex(item_state.StateError, "broken state document"):
            item_state.find([comment])
        for value in ([], "x", None, {"schemaVersion": True}):
            data = base64.b64encode(encoded(value)).decode()
            body = f"### NexKit state\n\n{item_state.PREFIX}{data} -->"
            with self.subTest(value=value), self.assertRaises(item_state.StateError):
                item_state.find([{"id": 1, "body": body, "user": {"login": BOT_LOGIN}}])

    def test_the_largest_state_the_schema_allows_is_shortened_to_fit(self):
        state = largest()
        self.assertEqual(protocol.check(state, "state.schema.json"), [])
        before = decisions(state)
        self.assertGreater(size(state), STATE_LIMIT)
        fitted = fit(state)
        self.assertIsNotNone(fitted)
        self.assertLessEqual(size(fitted), STATE_LIMIT)
        self.assertEqual(protocol.check(fitted, "state.schema.json"), [])
        self.assertEqual(decisions(fitted), before)
        self.assertLessEqual(len(item_state.render(fitted)), TEXT_LIMIT)
        # The history that the prompts show was shortened last: five fix records and 30
        # findings are all still there, and so are the checks that still failed after each.
        rounds = fitted["rounds"]
        self.assertEqual(len(rounds["fixes"]), MOST["fixes"])
        self.assertEqual(len(rounds["lastReview"]["findings"]), MOST["findings"])
        self.assertEqual(
            [len(record["failing"]) for record in rounds["fixes"]], [MOST["fixFailing"]] * 5
        )

    def test_the_other_texts_are_shortened_before_the_history_of_the_rounds(self):
        state = largest(with_history=False)
        before = decisions(state)
        fitted = fit(state)
        self.assertLessEqual(size(fitted), STATE_LIMIT)
        # The findings went first: what fits of the attention's text was kept.
        self.assertTrue(all(len(item["text"]) <= 3 for item in fitted["rounds"]["findings"]))
        self.assertGreater(len(fitted["attention"]["text"]), 3)
        self.assertEqual(decisions(fitted), before)
        # With the history as long as it can be, they are cut to nothing before it is cut.
        state = largest()
        found = fit(state)
        self.assertEqual(len(found["attention"]["text"]), 3)
        self.assertTrue(all(item["text"] == "..." for item in found["rounds"]["findings"]))

    def test_long_round_texts_are_shortened_after_the_others_and_keep_what_decides(self):
        state = {**blank("42"), "revision": 1}
        rounds = state["rounds"]
        rounds.update(started=9, counted=2, conflicts=1, signatures=["sha256:" + "a" * 64] * 3)
        rounds.update(criteria=["unmet"], checklist=["not_met"], failing=["f" * 12] * 3)
        failing = [{"name": "test", "signature": "g" * HISTORY["signature"]}] * 3
        rounds["fixes"] = [
            {
                "round": number,
                "auto": bool(number % 2),
                "diagnosis": False,
                "note": "n" * HISTORY["note"],
                "summary": "s" * HISTORY["summary"],
                "cause": "c" * HISTORY["cause"],
                "failing": copy.deepcopy(failing),
            }
            for number in range(5, 10)
        ]
        rounds["lastReview"] = {
            "round": 9,
            "version": "f" * 40,
            "verdict": "request_changes",
            "findings": [
                {
                    "severity": "blocking" if number % 2 else "suggestion",
                    "location": f"file{number}.py:{number}",
                    "body": "b" * HISTORY["body"],
                }
                for number in range(MOST["findings"])
            ],
            "leftOut": 4,
        }

        def kept(found):
            rounds = found["rounds"]
            review = rounds["lastReview"]
            return (
                {key: value for key, value in rounds.items() if key not in ("fixes", "lastReview")},
                [
                    {
                        key: value
                        for key, value in fix.items()
                        if key in ("round", "auto", "diagnosis", "failing")
                    }
                    for fix in rounds["fixes"]
                ],
                {key: value for key, value in review.items() if key != "findings"},
                [(item["severity"], item["location"]) for item in review["findings"]],
            )

        self.assertEqual(protocol.check(state, "state.schema.json"), [])
        before = kept(state)
        self.assertGreater(size(state), STATE_LIMIT)
        fitted = fit(state)
        self.assertIsNotNone(fitted)
        self.assertLessEqual(size(fitted), STATE_LIMIT)
        self.assertEqual(protocol.check(fitted, "state.schema.json"), [])
        # Counts, the signatures that rounds compare and each record's checks are unchanged.
        self.assertEqual(kept(fitted), before)
        self.assertEqual(fitted["rounds"]["signatures"], ["sha256:" + "a" * 64] * 3)
        # The last review's findings were shortened first, and the fix texts stayed whole.
        bodies = [item["body"] for item in fitted["rounds"]["lastReview"]["findings"]]
        self.assertTrue(all(len(body) < HISTORY["body"] for body in bodies))
        self.assertEqual(
            {len(fix["summary"]) for fix in fitted["rounds"]["fixes"]}, {HISTORY["summary"]}
        )

    def test_a_state_that_fits_is_left_as_it_is(self):
        state = blank("42")
        self.assertEqual(dump(fit(copy.deepcopy(state))), dump(state))

    def test_what_an_agent_returns_never_takes_the_state_past_the_limit(self):
        long = "\U0001f600" * 20_000
        output = json.loads((protocol.ROOT / "examples" / "results" / "plan.json").read_text())
        many = [{"question": long, "options": [long] * 9, "recommended": 8, "closes": 2}] * 12
        split = [{"title": long, "body": "A part.", "depends_on": list(range(20_000))}] * 10
        output.update(questions=many, protected=[long] * 25, split=split, too_large=True)
        state, actions, _ = step(None, CREATED)
        state, actions, _ = step(state, PLAN)
        agent = {
            "tokens": None,
            "limit": None,
            "transient": False,
            "noResult": False,
            "error": None,
            "session": None,
            "changeVersion": None,
            "timedOut": False,
            "seconds": None,
        }
        finished = event(
            "actionFinished",
            5,
            action=actions[0]["id"],
            changeVersion=None,
            result={**agent, "output": output},
        )
        state, _, _ = step(state, finished)
        self.assertLessEqual(size(state), STATE_LIMIT)
        self.assertEqual(protocol.check(state, "state.schema.json"), [])
        plan = state["plan"]
        self.assertEqual(len(plan["questions"]), MOST["questions"])
        self.assertEqual(len(plan["protected"]), MOST["protected"])
        # Each part needs only the earlier parts, and its title is clipped, never cut further.
        self.assertEqual([part["needs"] for part in plan["split"]][:3], [[], [1], [1, 2]])
        self.assertEqual({len(part["title"]) for part in plan["split"]}, {LONGEST["title"] + 3})
        # The recommended option was past the options kept, so the state names none.
        self.assertEqual({(q["recommended"], q["closes"]) for q in plan["questions"]}, {(0, 2)})
        # A split of more parts than the state keeps is kept as its count alone.
        output.update(split=[{"title": "A part", "body": "A part.", "depends_on": []}] * 3000)
        state, actions, _ = step(None, CREATED)
        state, actions, _ = step(state, PLAN)
        finished["result"] = {**agent, "output": output}
        finished["action"] = actions[0]["id"]
        state, _, _ = step(state, finished)
        self.assertEqual((state["plan"]["parts"], state["plan"]["split"]), (3000, []))

    def test_a_review_and_checks_past_the_lists_keep_what_decides(self):
        state = json.loads((protocol.ROOT / "examples" / "state" / "checking.json").read_text())
        action = state["pending"][0]
        checks = [
            {
                "name": f"check {n}",
                "passed": False,
                "skipped": False,
                "signature": "x" * 10_000,
                "knownBaseFailure": False,
            }
            for n in range(100)
        ]
        finished = event(
            "actionFinished",
            6,
            item=state["item"],
            action=action["id"],
            changeVersion=action["changeVersion"],
            result={"checks": checks},
        )
        state, actions, _ = step(state, finished)
        signatures = state["rounds"]["signatures"]
        self.assertEqual(len(signatures), MOST["signatures"])
        # A long signature is named by its hash: the same signature, the same name.
        self.assertEqual(len(set(signatures)), 1)
        self.assertTrue(signatures[0].startswith("sha256:"))
        self.assertLessEqual(size(state), STATE_LIMIT)

    def test_a_state_past_the_limit_is_never_stored_cut(self):
        state = {**blank("42"), "revision": 1}
        state["attention"] = {"reason": "failed", "text": "x" * STATE_LIMIT, "ref": None}
        with self.assertRaises(item_state.StateError):
            item_state.render(state)


class FailingChecksSizeTest(unittest.TestCase):
    """The failing checks that rounds compare, and those that repeated, fit the limit too."""

    def test_the_largest_state_with_the_failing_checks_is_shortened_to_fit(self):
        state = largest()
        rounds = state["rounds"]
        rounds["failing"] = ["f" * 12] * MOST["failing"]
        rounds["repeated"] = [worst(LONGEST["check"])] * MOST["repeated"]
        rounds["fixed"] = "f" * 40
        self.assertEqual(protocol.check(state, "state.schema.json"), [])
        found = fit(copy.deepcopy(state))
        self.assertIsNotNone(found)
        self.assertLessEqual(size(found), STATE_LIMIT)
        self.assertEqual(found["rounds"]["failing"], rounds["failing"])
        self.assertEqual(found["rounds"]["fixed"], rounds["fixed"])
        # What still does not fit once every history text is cut: the oldest fix records leave
        # out which checks still failed after them, one after the other, as unknown.
        failing = ["failing" in record for record in found["rounds"]["fixes"]]
        self.assertEqual(failing, sorted(failing))
        self.assertTrue(failing[-1])
        self.assertFalse(failing[0])
        # Only the names past those a diagnosis round looks into are shortened.
        self.assertEqual(found["rounds"]["repeated"][:10], rounds["repeated"][:10])

    def test_nexkit_s_own_names_of_repeated_checks_are_kept_whole(self):
        state = largest(with_history=False)
        rounds = state["rounds"]
        rounds["failing"] = ["f" * 12] * MOST["failing"]
        rounds["repeated"] = ["c" * 40] * MOST["repeated"]
        found = fit(copy.deepcopy(state))
        self.assertEqual(found["rounds"]["repeated"], rounds["repeated"])


if __name__ == "__main__":
    unittest.main()
