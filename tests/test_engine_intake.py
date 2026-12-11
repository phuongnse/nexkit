"""The engine's rules that a single step shows best: what holds a state's work back from
starting again (docs/engine-states.md#states), and what the state keeps of results and events within
its size (docs/engine.md#the-state-document)."""

import copy
import itertools
import json
import unittest

from nexkit import engine, protocol
from nexkit.protocol.size import LONGEST, MOST
from tests.test_conformance import AGENT, FIXTURES, event_of

EXAMPLES = protocol.ROOT / "examples" / "state"


def example(name, **fields):
    state = json.loads((EXAMPLES / f"{name}.json").read_text())
    state.update(copy.deepcopy(fields))
    return state


def wait(number, kind, on=None):
    return {"id": f"w7.{number}", "for": kind, "until": None, "on": on}


def step(state, short, policies=None):
    event = {**event_of(short, state, 1), "item": state["item"]}
    request = {"protocol": 1, "call": "step", "state": state, "event": event}
    answer = engine.answer({**request, "policies": policies or {}})
    assert "error" not in answer, answer
    return answer["state"], [action["kind"] for action in answer["actions"]]


TICK = {"kind": "tick", "wait": "w7.1"}


class RestartTest(unittest.TestCase):
    def test_a_blocker_does_not_hold_a_round_back(self):
        state = example(
            "fixing", pending=[], waits=[wait(1, "usageLimit"), wait(2, "blocker", "41")]
        )
        self.assertEqual(step(state, TICK)[1], ["runAgent"])

    def test_a_wait_action_is_not_work_that_runs(self):
        # The accepting example has the wait action that asks for the tick still pending.
        self.assertEqual(step(example("accepting"), TICK)[1], ["accept"])

    def test_a_hold_attention_or_work_that_runs_holds_the_round_back(self):
        held = example("fixing", pending=[], waits=[wait(1, "requiredChecks")], hold=True)
        attention = {"reason": "failed", "text": "A person looks.", "ref": None}
        told = example("fixing", pending=[], waits=[wait(1, "usageLimit")], attention=attention)
        running = example("fixing", waits=[wait(1, "usageLimit")])
        for state in (held, told, running):
            new, actions = step(state, TICK)
            self.assertEqual((new["state"], actions), ("fixing", []))

    def test_an_accept_that_starts_again_follows_a_conflict_observed_meanwhile(self):
        observed = {**example("accepting")["observed"], "conflicts": True}
        state = example("accepting", pending=[], waits=[], hold=True, observed=observed)
        new, actions = step(state, {"kind": "released"})
        self.assertEqual((new["state"], actions), ("ready", ["needPerson"]))
        self.assertEqual(new["attention"]["reason"], "acceptRefused")

    def test_a_request_to_start_starts_nothing_that_is_held_back(self):
        attention = {"reason": "failed", "text": "A person looks.", "ref": None}
        for fields in ({"attention": attention}, {"hold": True}, {}):
            pending = [] if fields else None
            state = example("checking", waits=[wait(1, "start")], **fields)
            if pending is not None:
                state["pending"] = pending
            new, actions = step(state, {"kind": "requested", "what": "start"})
            self.assertEqual(actions, [], fields)
            self.assertEqual(new["waits"], state["waits"], fields)


def finished(state, output):
    return {"kind": "actionFinished", "action": "runAgent", "result": {**AGENT, "output": output}}


class IntakeTest(unittest.TestCase):
    def test_a_review_past_the_lists_keeps_what_decides_first(self):
        review = copy.deepcopy(FIXTURES["review"])
        criterion = review["criteria"][0]
        statuses = ["met"] * 60 + ["unverifiable"]
        review["criteria"] = [{**criterion, "status": status} for status in statuses]
        finding = {"severity": "suggestion", "location": "a.py:1", "body": "x" * 1000}
        review["findings"] = [finding] * 40 + [{**finding, "severity": "blocking"}]
        review["verdict"] = "request_changes"
        state = example("reviewing")
        new, _ = step(state, finished(state, review))
        rounds = new["rounds"]
        self.assertEqual(len(rounds["criteria"]), MOST["criteria"])
        self.assertEqual(rounds["criteria"][0], "unverifiable")
        self.assertEqual(len(rounds["findings"]), MOST["findings"])
        self.assertEqual(rounds["findings"][0]["severity"], "blocking")
        self.assertEqual(len(rounds["findings"][1]["text"]), LONGEST["finding"] + 3)

    def test_more_parts_than_a_split_keeps_are_cut(self):
        plan = {"text": {"name": "plan", "ref": "a6.1"}}
        state = example("split")
        action = {"id": "a7.1", "kind": "createParts", "next": None, "parts": []}
        state = {
            **state,
            "pending": [action],
            "plan": {**example("awaitingApproval")["plan"], **plan},
        }
        result = {"parts": [{"key": n, "item": str(100 + n)} for n in range(1, 13)]}
        short = {"kind": "actionFinished", "action": "a7.1", "result": result}
        new, _ = step(state, short)
        self.assertEqual(len(new["parts"]), MOST["split"])

    def test_a_reason_for_a_person_is_clipped(self):
        state = example("fixing")
        new, _ = step(state, {"kind": "stopped", "text": "y" * 5000})
        self.assertEqual(len(new["attention"]["text"]), LONGEST["reason"] + 3)

    def test_a_closing_option_past_the_options_kept_is_none(self):
        output = copy.deepcopy(FIXTURES["planQuestions"])
        output["questions"][0].update(options=[f"Option {n}" for n in range(9)], closes=8)
        state = example("planning")
        new, _ = step(state, finished(state, output))
        self.assertEqual(new["plan"]["questions"][0]["closes"], 0)


class ReviseSplitTest(unittest.TestCase):
    """A writer's change to a split item plans it again, and the new plan waits for a person
    (docs/engine-splits.md#splits-and-time-outs)."""

    POLICIES = {"planApproval": "autoWhenClean", "splits": True, "reviseSplits": True}
    WRITER = {"id": "w", "role": "writer"}
    READER = {"id": "r", "role": "reader"}
    OUTSIDE = {"id": "o", "role": "outside"}

    ids = itertools.count(1)

    def go(self, state, short, policies=None):
        """`step` with an event id of its own, since each step of a chain must be a new event."""
        short = {**short, "id": f"r{next(self.ids)}"}
        return step(state, short, policies)

    def comment(self, by=None):
        return {"kind": "commented", "by": by or self.WRITER}

    def parts(self, *states):
        return [{"item": str(43 + n), "state": s} for n, s in enumerate(states)]

    def creating(self):
        action = {"id": "a7.1", "kind": "createParts", "next": None, "parts": []}
        return example("split", waits=[], pending=[action])

    def test_a_writer_s_comment_or_edit_plans_a_split_item_again(self):
        for short in (self.comment(), {"kind": "textChanged", "by": self.WRITER}):
            state = example("split")
            new, actions = self.go(state, short, self.POLICIES)
            self.assertEqual((new["state"], actions), ("planning", ["runAgent"]), short)
            self.assertEqual(new["parts"], state["parts"])

    def test_a_split_item_is_not_planned_again_off_the_policy_or_by_a_reader(self):
        state = example("split")
        off = {**self.POLICIES, "reviseSplits": False}
        shorts = (
            (self.comment(), off),
            (self.comment(self.READER), self.POLICIES),
            (self.comment(self.OUTSIDE), self.POLICIES),
            ({"kind": "textChanged", "by": self.READER}, self.POLICIES),
            (self.comment(), {**self.POLICIES, "planApproval": "person"}),
            (self.comment(), {**self.POLICIES, "splits": False}),
        )
        for short, policies in shorts:
            new, actions = self.go(state, short, policies)
            self.assertEqual(actions, [], short)
            for key in ("state", "waits", "parts", "attention", "pending"):
                self.assertEqual(new[key], state[key], (short, key))
            self.assertNotIn("waitingChange", new, short)

    def test_a_change_during_a_hold_plans_once_when_it_is_released(self):
        state = example("split", hold=True)
        new, actions = self.go(state, self.comment(), self.POLICIES)
        self.assertEqual((new["state"], actions), ("split", []))
        self.assertIn("waitingChange", new)
        again, actions = self.go(new, self.comment(), self.POLICIES)
        self.assertEqual(actions, [])
        released, actions = self.go(new, {"kind": "released"}, self.POLICIES)
        self.assertEqual((released["state"], actions), ("planning", ["runAgent"]))
        self.assertNotIn("waitingChange", released)
        self.assertEqual(released["parts"], state["parts"])

    def test_a_change_with_parts_being_filed_plans_once_when_they_are_filed(self):
        state = self.creating()
        new, actions = self.go(state, self.comment(), self.POLICIES)
        self.assertEqual((new["state"], actions), ("split", []))
        self.assertIn("waitingChange", new)
        self.assertEqual(new["pending"], state["pending"])
        result = {"parts": [{"key": 1, "item": "43"}, {"key": 2, "item": "44"}]}
        short = {"kind": "actionFinished", "action": "createParts", "result": result}
        done, actions = self.go(new, short, self.POLICIES)
        self.assertEqual((done["state"], actions), ("planning", ["runAgent"]))
        self.assertEqual([part["item"] for part in done["parts"]], ["43", "44"])
        self.assertNotIn("waitingChange", done)

    def test_a_change_with_parts_being_filed_under_a_hold_waits_for_the_release(self):
        state = {**self.creating(), "hold": True}
        new, _ = self.go(state, self.comment(), self.POLICIES)
        result = {"parts": [{"key": 1, "item": "43"}, {"key": 2, "item": "44"}]}
        short = {"kind": "actionFinished", "action": "createParts", "result": result}
        done, actions = self.go(new, short, self.POLICIES)
        self.assertEqual((done["state"], actions), ("split", []))
        self.assertIn("waitingChange", done)
        released, actions = self.go(done, {"kind": "released"}, self.POLICIES)
        self.assertEqual((released["state"], actions), ("planning", ["runAgent"]))

    def test_a_change_with_nothing_waited_on_is_not_recorded(self):
        # The parts all ended and a person decides: a hold must not leave a change that no
        # release plans.
        state = example("split", hold=True, waits=[], parts=self.parts("accepted", "dropped"))
        new, actions = self.go(state, self.comment(), self.POLICIES)
        self.assertEqual(actions, [])
        self.assertNotIn("waitingChange", new)

    def test_a_part_that_ends_in_planning_is_kept_and_the_plan_returns_to_split(self):
        state = example("split", parts=self.parts("accepted", None, None))
        planning, _ = self.go(state, self.comment(), self.POLICIES)
        ended, actions = self.go(planning, {"kind": "partEnded", "part": "44", "state": "accepted"})
        self.assertEqual((ended["state"], actions), ("planning", []))
        self.assertEqual([part["state"] for part in ended["parts"]], ["accepted"] * 2 + [None])
        new, actions = self.go(ended, finished(ended, FIXTURES["planSplit"]), self.POLICIES)
        self.assertEqual((new["state"], actions), ("split", ["show", "needPerson"]))
        self.assertEqual(new["attention"]["reason"], "approval")
        self.assertEqual(new["attention"]["ref"], new["plan"]["text"]["ref"])
        self.assertEqual(new["parts"], ended["parts"])
        self.assertEqual([wait["for"] for wait in new["waits"]], ["parts"])
        self.assertNotIn("createParts", [action["kind"] for action in new["pending"]])

    def test_a_split_whose_parts_all_ended_during_the_plan_ends_by_its_rule(self):
        state = example("split")
        planning, _ = self.go(state, self.comment(), self.POLICIES)
        ended, _ = self.go(planning, {"kind": "partEnded", "part": "44", "state": "accepted"})
        self.assertEqual(ended["state"], "planning")
        new, actions = self.go(ended, finished(ended, FIXTURES["planSplit"]), self.POLICIES)
        self.assertEqual((new["state"], actions), ("accepted", ["show", "close"]))
        self.assertEqual(new["parts"], ended["parts"])

    def test_a_change_during_the_new_plan_plans_once_more_or_waits_for_the_release(self):
        state = example("split")
        planning, _ = self.go(state, self.comment(), self.POLICIES)
        noted, _ = self.go(planning, self.comment(), self.POLICIES)
        self.assertIn("waitingChange", noted)
        plan = finished(noted, FIXTURES["planSplit"])
        more, actions = self.go(noted, plan, self.POLICIES)
        self.assertEqual((more["state"], actions), ("planning", ["show", "runAgent"]))
        held, _ = self.go({**noted, "hold": True}, plan, self.POLICIES)
        self.assertEqual(held["state"], "split")
        self.assertIn("waitingChange", held)
        self.assertEqual(held["attention"]["reason"], "approval")
        released, actions = self.go(held, {"kind": "released"}, self.POLICIES)
        self.assertEqual((released["state"], actions), ("planning", ["cancel", "runAgent"]))

    def test_a_reopened_split_item_has_no_parts_and_its_next_plan_files_its_own(self):
        ended = self.parts("accepted", "accepted")
        state = example("split", state="accepted", waits=[], parts=ended)
        new, _ = self.go(state, {"kind": "reopened"})
        self.assertEqual((new["state"], new["parts"]), ("new", []))
        planning, _ = self.go(new, {"kind": "requested", "what": "plan"}, self.POLICIES)
        split, actions = self.go(planning, finished(planning, FIXTURES["planSplit"]), self.POLICIES)
        self.assertEqual((split["state"], actions), ("split", ["show", "createParts"]))


if __name__ == "__main__":
    unittest.main()
