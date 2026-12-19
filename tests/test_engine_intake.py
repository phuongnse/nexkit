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

    def test_a_released_review_asks_for_its_checks_first_unless_a_run_was_lost(self):
        # A review that a hold held back starts again with its round's checks, as after a usage
        # limit, unless a run of it was lost: then it runs at once
        # (docs/engine-states.md#stops-and-limits).
        held = example("reviewing", pending=[], waits=[], hold=True)
        new, actions = step(held, {"kind": "released"})
        self.assertEqual((new["state"], actions), ("checking", ["runChecks"]))
        self.assertEqual(new["pending"][-1]["changeVersion"], "5a54e2b")
        lost = example("reviewing", pending=[], waits=[], hold=True, again={"lost": 1})
        new, actions = step(lost, {"kind": "released"})
        self.assertEqual((new["state"], actions), ("reviewing", ["runAgent"]))
        self.assertEqual(new["pending"][-1]["stage"], "review")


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
        # A plan that is not too large cannot revise the split, so it goes back to `split`.
        new, actions = self.go(ended, finished(ended, FIXTURES["plan"]), self.POLICIES)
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
        new, actions = self.go(ended, finished(ended, FIXTURES["plan"]), self.POLICIES)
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

    def plan_of(self, *entries):
        """A plan that is too large, whose `split` is `entries` (each a title, with `part`,
        `changed` and `depends_on` as given)."""
        split = [{"body": "Text.", "depends_on": [], **entry} for entry in entries]
        return {**copy.deepcopy(FIXTURES["planSplit"]), "split": split}

    def planned(self, plan, parts=("accepted", None, None), policies=None):
        """Plan the three-part split again with `plan` as the agent's result: the state after
        the result, and the actions."""
        state = example("split", parts=self.parts(*parts))
        policies = policies or self.POLICIES
        planning, _ = self.go(state, self.comment(), policies)
        return self.go(planning, finished(planning, plan), policies)

    def revision(self):
        """The state after a plan that keeps 43 and 44, rewrites 44, drops 45 and adds one
        part."""
        plan = self.plan_of(
            {"title": "The schemas", "part": 43},
            {"title": "The step, rewritten", "part": 44, "changed": True},
            {"title": "The docs", "depends_on": [2]},
        )
        return self.planned(plan)[0]

    def test_a_new_plan_adds_changes_and_drops_the_parts_in_one_create_parts(self):
        plan = self.plan_of(
            {"title": "The schemas", "part": 43},
            {"title": "The step, rewritten", "part": 44, "changed": True},
            {"title": "The docs"},
            {"title": "The tests", "depends_on": [2, 3]},
        )
        new, actions = self.planned(plan)
        self.assertEqual((new["state"], actions), ("split", ["show", "createParts"]))
        action = new["pending"][-1]
        ref = new["plan"]["text"]["ref"]
        self.assertEqual([part["key"] for part in action["parts"]], [3, 4])
        self.assertEqual([part["needs"] for part in action["parts"]], [[], [3]])
        self.assertEqual([part["needsItems"] for part in action["parts"]], [[], ["44"]])
        self.assertEqual(action["parts"][0]["body"], {"name": "part-3", "ref": ref})
        body = {"name": "part-2", "ref": ref}
        self.assertEqual(
            action["change"], [{"item": "44", "title": "The step, rewritten", "body": body}]
        )
        self.assertEqual(action["drop"], [{"item": "45"}])
        self.assertTrue(new["plan"]["approved"])
        self.assertEqual(new["parts"], self.parts("accepted", None, None))

    def test_a_revision_always_names_change_and_drop(self):
        plan = self.plan_of(
            {"title": "The schemas", "part": 43},
            {"title": "The step", "part": 44},
            {"title": "The docs", "part": 45},
            {"title": "The tests"},
        )
        new, actions = self.planned(plan)
        self.assertEqual(actions, ["show", "createParts"])
        action = new["pending"][-1]
        self.assertEqual((action["change"], action["drop"]), ([], []))
        self.assertEqual(len(action["parts"]), 1)

    def test_an_ended_part_is_never_changed_or_dropped(self):
        marked = self.plan_of(
            {"title": "The schemas", "part": 43, "changed": True},
            {"title": "The step", "part": 44},
            {"title": "The docs", "part": 45},
            {"title": "The tests"},
        )
        left_out = self.plan_of(
            {"title": "The step", "part": 44},
            {"title": "The docs", "part": 45},
            {"title": "The tests"},
        )
        for plan in (marked, left_out):
            new, actions = self.planned(plan)
            self.assertEqual(actions, ["show", "createParts"])
            action = new["pending"][-1]
            for group in (action["change"], action["drop"]):
                self.assertNotIn("43", [entry["item"] for entry in group])
            self.assertEqual((action["change"], action["drop"]), ([], []))

    def test_a_part_named_twice_or_unknown_is_a_new_part(self):
        plan = self.plan_of(
            {"title": "The schemas", "part": 43},
            {"title": "Again", "part": 43, "changed": True, "depends_on": [1]},
            {"title": "Unknown", "part": 99, "depends_on": [2]},
            {"title": "The step", "part": 44},
        )
        new, _ = self.planned(plan)
        action = new["pending"][-1]
        self.assertEqual([part["key"] for part in action["parts"]], [2, 3])
        self.assertEqual(action["parts"][0]["needsItems"], ["43"])
        self.assertEqual(action["parts"][1]["needs"], [2])
        self.assertEqual(action["drop"], [{"item": "45"}])
        self.assertEqual(action["change"], [])

    def test_a_plan_the_revision_refuses_waits_in_split_with_approval(self):
        keep = [
            {"title": "The schemas", "part": 43},
            {"title": "The step", "part": 44},
            {"title": "The docs", "part": 45},
        ]
        many = [{"title": f"Part {n}"} for n in range(11)]
        refused = (
            (FIXTURES["plan"], None),
            (self.plan_of(), None),
            (self.plan_of(*keep), None),
            (self.plan_of(*keep, {"title": "One more"}), {**self.POLICIES, "splitParts": 3}),
            (self.plan_of(*keep[:1], *many[:9]), None),
        )
        for plan, policies in refused:
            new, actions = self.planned(plan, policies=policies)
            self.assertEqual((new["state"], actions), ("split", ["show", "needPerson"]), plan)
            self.assertEqual(new["attention"]["reason"], "approval")
            self.assertEqual(new["parts"], self.parts("accepted", None, None))
            self.assertNotIn("createParts", [action["kind"] for action in new["pending"]])
            self.assertEqual([wait["for"] for wait in new["waits"]], ["parts"])

    def test_a_kept_part_asks_a_person_and_the_split_stays(self):
        state = self.revision()
        result = {"parts": [{"key": 3, "item": "46"}], "kept": [{"item": "45"}]}
        short = {"kind": "actionFinished", "action": "createParts", "result": result}
        new, actions = self.go(state, short, self.POLICIES)
        self.assertEqual((new["state"], actions), ("split", ["needPerson"]))
        self.assertEqual(new["attention"]["reason"], "splitIncomplete")
        self.assertEqual(new["attention"]["ref"], "45")
        self.assertEqual(
            new["parts"], self.parts("accepted", None, None) + [{"item": "46", "state": None}]
        )
        self.assertEqual([wait["for"] for wait in new["waits"]], ["parts"])

    def test_a_notice_names_every_kept_part_and_only_a_dropped_open_one(self):
        plan = self.plan_of({"title": "The schemas", "part": 43}, {"title": "The docs"})
        state = self.planned(plan)[0]
        kept = [{"item": "99"}, {"item": "45"}, {"item": "44"}, {"item": "45"}, {"item": "43"}]
        result = {"parts": [{"key": 2, "item": "46"}], "kept": kept}
        short = {"kind": "actionFinished", "action": "createParts", "result": result}
        new, _ = self.go(state, short, self.POLICIES)
        self.assertEqual(new["attention"]["ref"], "45")
        self.assertIn("45, 44", new["attention"]["text"])
        self.assertNotIn("43", new["attention"]["text"])
        self.assertNotIn("99", new["attention"]["text"])
        # A kept part that ended meanwhile gives no notice.
        ended, _ = self.go(state, {"kind": "partEnded", "part": "45", "state": "dropped"})
        result = {"parts": [{"key": 2, "item": "46"}], "kept": [{"item": "45"}]}
        short = {"kind": "actionFinished", "action": "createParts", "result": result}
        done, actions = self.go(ended, short, self.POLICIES)
        self.assertIsNone(done["attention"])
        self.assertNotIn("needPerson", actions)

    def test_a_change_that_waited_for_a_revision_plans_before_the_notice(self):
        state = self.revision()
        noted, _ = self.go(state, self.comment(), self.POLICIES)
        self.assertIn("waitingChange", noted)
        result = {"parts": [{"key": 3, "item": "46"}], "kept": [{"item": "45"}]}
        short = {"kind": "actionFinished", "action": "createParts", "result": result}
        new, actions = self.go(noted, short, self.POLICIES)
        self.assertEqual((new["state"], actions), ("planning", ["runAgent"]))
        self.assertNotIn("waitingChange", new)
        self.assertEqual(new["parts"][-1], {"item": "46", "state": None})

    def test_an_unlisted_part_that_ends_during_a_revision_is_not_kept(self):
        # Two parts are listed and the revision adds three, so that only the revision's own rule
        # refuses the end: the count of the parts being made would let it in.
        plan = self.plan_of(
            {"title": "The schemas", "part": 43},
            {"title": "The step", "part": 44},
            {"title": "The tests"},
            {"title": "The docs"},
            {"title": "The more"},
        )
        state = self.planned(plan, parts=("accepted", None))[0]
        self.assertEqual(len(state["pending"][-1]["parts"]), 3)
        new, actions = self.go(state, {"kind": "partEnded", "part": "99", "state": "accepted"})
        self.assertEqual(actions, [])
        self.assertEqual(new["parts"], state["parts"])

    def test_the_end_of_the_last_open_part_waits_for_a_revision_s_result(self):
        plan = self.plan_of(
            {"title": "The schemas", "part": 43},
            {"title": "The step", "part": 44},
            {"title": "The docs", "part": 45},
            {"title": "The tests"},
        )
        state = self.planned(plan)[0]
        one, _ = self.go(state, {"kind": "partEnded", "part": "44", "state": "accepted"})
        two, actions = self.go(one, {"kind": "partEnded", "part": "45", "state": "accepted"})
        self.assertEqual((two["state"], actions), ("split", []))
        self.assertEqual([part["state"] for part in two["parts"]], ["accepted"] * 3)
        result = {"parts": [{"key": 4, "item": "46"}], "kept": []}
        short = {"kind": "actionFinished", "action": "createParts", "result": result}
        done, actions = self.go(two, short, self.POLICIES)
        # The added part is still open, so the split goes on waiting for it.
        self.assertEqual((done["state"], actions), ("split", []))
        self.assertEqual([wait["for"] for wait in done["waits"]], ["parts"])
        ended, actions = self.go(done, {"kind": "partEnded", "part": "46", "state": "accepted"})
        self.assertEqual((ended["state"], actions), ("accepted", ["close"]))

    def test_a_reopened_split_item_has_no_parts_and_its_next_plan_files_its_own(self):
        ended = self.parts("accepted", "accepted")
        state = example("split", state="accepted", waits=[], parts=ended)
        new, _ = self.go(state, {"kind": "reopened"})
        self.assertEqual((new["state"], new["parts"]), ("new", []))
        planning, _ = self.go(new, {"kind": "requested", "what": "plan"}, self.POLICIES)
        split, actions = self.go(planning, finished(planning, FIXTURES["planSplit"]), self.POLICIES)
        self.assertEqual((split["state"], actions), ("split", ["show", "createParts"]))

    def stated(self):
        """A new item that a writer split by hand: the end of part 20, which `/nexkit split`
        stated with 21, takes the split."""
        new = example("new")
        short = {"kind": "partEnded", "part": "20", "stated": ["20", "21"], "state": "accepted"}
        split, actions = self.go(new, short)
        self.assertEqual((split["state"], actions), ("split", []))
        return split

    def test_a_writer_s_change_leaves_a_split_that_a_writer_stated_in_split(self):
        split = self.stated()
        self.assertIs(split["partsStated"], True)
        for short in (self.comment(), {"kind": "textChanged", "by": self.WRITER}):
            new, actions = self.go(split, short, self.POLICIES)
            self.assertEqual((new["state"], actions), ("split", []), short)
            self.assertEqual(new["parts"], split["parts"])
            self.assertEqual(new["pending"], split["pending"])
            self.assertNotIn("runAgent", [action["kind"] for action in new["pending"]])

    def test_a_writer_s_change_plans_a_split_that_the_engine_made_again_under_the_same_policies(
        self,
    ):
        result = {"parts": [{"key": 1, "item": "43"}, {"key": 2, "item": "44"}], "kept": []}
        short = {"kind": "actionFinished", "action": "createParts", "result": result}
        split, actions = self.go(self.creating(), short, self.POLICIES)
        self.assertEqual((split["state"], actions), ("split", []))
        self.assertNotIn("partsStated", split)
        new, actions = self.go(split, self.comment(), self.POLICIES)
        self.assertEqual((new["state"], actions), ("planning", ["runAgent"]))
        self.assertEqual(new["parts"], split["parts"])

    def test_the_engine_s_own_first_split_replaces_the_mark_of_an_earlier_stated_one(self):
        state = {**self.creating(), "partsStated": True}
        result = {"parts": [{"key": 1, "item": "43"}], "kept": []}
        short = {"kind": "actionFinished", "action": "createParts", "result": result}
        split, _ = self.go(state, short, self.POLICIES)
        self.assertNotIn("partsStated", split)

    def test_a_reopened_split_that_a_writer_stated_no_longer_holds_the_mark(self):
        split = self.stated()
        ended = {**split, "state": "accepted", "waits": []}
        new, _ = self.go(ended, {"kind": "reopened"})
        self.assertEqual((new["state"], new["parts"]), ("new", []))
        self.assertNotIn("partsStated", new)


if __name__ == "__main__":
    unittest.main()
