"""Plans, answers and splits."""

from __future__ import annotations

from ..protocol.size import MOST, clip
from ..schema import filled
from .common import AGAIN_FOR, ANSWERED, _bare, _question


class Plans:
    def splits(self, plan):
        """Whether `plan` is split into its parts: only an item with no change is, since a
        split would leave the change with nothing to end it, and only as the split's rules
        allow (`unsplit`)."""
        return (
            plan["tooLarge"]
            and self.p["splits"]
            and not self.s["change"]
            and self.unsplit() is None
        )

    def unsplit(self):
        """Why the parts of the plan, which is too large, are not filed, or None: `depth` for
        an item at the deepest level of parts, or what a plan would need for a split: `fewer`
        parts than the most a split files, `parts` at all, or parts that do not repeat the
        item's own `titles`."""
        plan = self.s["plan"]
        if self.s.get("depth", 0) >= self.p["splitDepth"]:
            return "depth"
        if plan["parts"] > self.p["splitParts"]:
            return "fewer"
        if not plan["split"]:
            return "parts"
        if self.repeated_titles():
            return "titles"
        return None

    def repeated_titles(self):
        """Whether a part is titled by the item's own title or starts with it, ignoring case,
        spaces and punctuation at the end: each part is titled by its own behaviour."""
        own = _bare(self.s.get("title", ""))
        return bool(own) and any(
            _bare(part["title"]).startswith(own) for part in self.s["plan"]["split"]
        )

    def parts_ended(self):
        parts = self.s["parts"]
        if not all(part["state"] for part in parts):
            return
        self.s["waits"] = [wait for wait in self.s["waits"] if wait["for"] != "parts"]
        if not any(part["state"] == "accepted" for part in parts):
            self.need("splitIncomplete", "No part of the split was completed.")
        elif self.p["parentEnd"] == "whenPartAccepted":
            self.move("accepted")
            self.close("completed")
        else:
            self.need(
                "splitIncomplete",
                "Every part of the split ended, one completed, and a person decides the end of "
                "the work item.",
            )

    # Results.

    def take_plan(self, output, text):
        """Keep a plan as the state does: each list to MOST and each text to LONGEST
        (`protocol.size`). A split of more parts than MOST keeps none, and `parts` says how
        many it named, so a split is never filed cut; each part needs only earlier parts."""
        questions = [_question(item) for item in output.get("questions", [])[: MOST["questions"]]]
        named = output.get("split", [])
        split = [
            {
                "key": number,
                "title": clip(part["title"], "title"),
                "needs": sorted({need for need in part["depends_on"] if 0 < need < number}),
            }
            for number, part in enumerate(named if len(named) <= MOST["split"] else [], 1)
        ]
        paths = output.get("protected", [])[: MOST["protected"]]
        self.s["plan"] = {
            "text": text,
            "questions": questions,
            "criteria": len(output.get("acceptance_criteria", [])),
            "tooLarge": bool(output.get("too_large")),
            "parts": len(named),
            "noChange": bool(filled(output.get("no_change"))),
            "protected": [clip(path, "path") for path in paths],
            "approved": False,
            "split": split,
        }

    def finished_plan(self, output, number):
        """What follows a plan. A change that came while it ran (`change_waits`) ends it: the plan
        is shown and one new plan holds the change, or waits for a person under a hold. Otherwise,
        with automatic approval: a plan that is too large is split, or planned once more for what
        a split needs; one that finds no change ends the item; one that needs paths only a person
        changes waits; questions are answered by the `answers` policy, at most once in a row,
        or wait; and a clean plan starts the change. Otherwise a person decides every plan,
        one that finds no change too, since the engine closes an item by itself only with
        automatic approval."""
        # What follows a plan is the engine's own work, whoever asked for the plan.
        self.by = None
        # Whether the engine's answers started this plan, with no person acting since. Answers
        # to a round that only a new plan carries out start that plan's round too.
        again = "answers" in self.s["asked"]
        replan = "replan" in self.s["asked"]
        self.forget_answers()
        self.take_plan(output, {"name": "plan", "ref": number})
        plan = self.s["plan"]
        self.do("show", what="plan", text=plan["text"])
        if self.change_waits():
            # The plan did not hold the change that came meanwhile: it is shown, not approved,
            # split or closed. One new plan holds the change, or waits for a person under a
            # hold, which `released` ends. The engine's answers do not carry on to it.
            if self.s["hold"]:
                if self.s["parts"] and self.revises_splits():
                    self.split_waits()
                else:
                    self.plan_waits()
            else:
                self.start_plan()
            return
        if self.s["parts"] and self.revises_splits():
            # A plan of an item that lists parts never files or changes them here: the item goes
            # back to `split` and a person decides what the plan changes.
            self.split_waits()
            return
        if self.p["planApproval"] != "autoWhenClean":
            self.plan_waits()
        elif (
            plan["tooLarge"]
            and self.p["splits"]
            and (not self.s["change"] or "supersede" in self.s["asked"])
        ):
            self.split_or_ask()
        elif plan["tooLarge"]:
            self.ask("approval", "The plan is too large, and a person decides how to go on.")
        elif plan["noChange"]:
            self.move("noChange")
            self.close("completed", {"name": "noChange", "ref": number})
        elif plan["protected"]:
            self.ask("handMadeChange", "The change needs paths that only a person changes.")
        elif plan["questions"]:
            self.answer_or_ask(again)
        else:
            plan["approved"] = True
            self.start_change()
        if replan and self.state != "failed":
            # The answers of a re-plan reach the round that follows, past the move that
            # forgets the engine's answers.
            self.s["asked"] += list(ANSWERED)

    def ask(self, reason, text):
        """The plan waits for a person, for `reason`."""
        self.move("awaitingApproval")
        self.need(reason, text, self.s["plan"]["text"]["ref"])

    def answer_or_ask(self, again):
        """Answer the plan's questions with their recommended options and plan again, when the
        `answers` policy lets the engine and every question has one, at most once in a row:
        when the plan its answers started asks again and no person acted since, a person
        decides. A recommended option that only closes the item is
        a person's to pick."""
        asked = self.s["plan"]["questions"]
        if self.p["answers"] != "recommended" or not all(item["recommended"] for item in asked):
            self.ask("question", "The plan has questions for a person.")
        elif any(item.get("closes", 0) == item["recommended"] for item in asked):
            self.ask("closeRecommended", "A recommended answer only closes the work item.")
        elif again:
            self.ask("askedAgain", "The plan asks again after the engine's answers.")
        else:
            self.s["asked"].append("answers")
            text = {"name": "answers", "ref": self.s["plan"]["text"]["ref"]}
            self.do("show", what="answers", text=text)
            self.start_plan()

    def split_or_ask(self):
        """File the parts of a plan that is too large, all of them, or plan once more for what
        a split needs; after a second such plan, or at the deepest level of parts, a person
        decides."""
        plan = self.s["plan"]
        why = self.unsplit()
        if why is None:
            plan["approved"] = True
            self.start_split()
        elif why == "depth":
            self.ask("splitDepth", "The plan is too large, and the item is at the deepest level.")
        elif why in self.s["asked"]:
            self.ask(*AGAIN_FOR[why])
        else:
            self.s["asked"].append(why)
            self.start_plan()

    def plan_waits(self):
        """The plan waits for a person, for what the engine asks of them first: its
        approval, of a plan that is too large or finds no change; a hand-made change; answers;
        or its approval. A person answers a plan's questions whatever attention says first."""
        plan = self.s["plan"]
        ref = plan["text"]["ref"]
        self.move("awaitingApproval")
        if plan["tooLarge"]:
            self.need("approval", "The plan is too large, and a person decides how to go on.", ref)
        elif plan["noChange"]:
            text = "The plan finds that no change is needed, and a person decides."
            self.need("approval", text, ref)
        elif plan["protected"]:
            self.need("handMadeChange", "The change needs paths that only a person changes.", ref)
        elif plan["questions"]:
            self.need("question", "The plan has questions for a person.", ref)
        else:
            self.need("approval", "The plan waits for its approval.", ref)

    def split_waits(self):
        """A new plan of a split item waits for a person in `split`, where its parts' ends still
        count: the parts stay as they are."""
        self.move("split")
        self.wait("parts")
        self.need(
            "approval",
            "A person decides what the new plan changes in the split.",
            self.s["plan"]["text"]["ref"],
        )
        self.parts_ended()

    def finished_createParts(self, result, action):
        ended = {part["item"]: part["state"] for part in self.s["parts"]}
        self.s["parts"] = [
            {"item": part["item"], "state": ended.get(part["item"])}
            for part in result["parts"][: MOST["split"]]
        ]
        self.wait("parts")
        self.parts_ended()
        if (
            self.state == "split"
            and self.waiting("parts")
            and "waitingChange" in self.s
            and not self.s["hold"]
            and self.revises_splits()
        ):
            # A change that came while the parts were filed plans the item once.
            self.start_plan()
