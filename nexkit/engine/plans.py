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
        if self.creating_parts():
            # The host's answer names the parts, and decides the split's end then.
            return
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
        self.decide_plan(again, replan, output)

    def decide_plan(self, again, replan, output):
        """What follows the item's stored plan, whether `finished_plan` took it from the run's
        `output` or `stored_plan_again` takes it again, with no output. A stored plan of an item
        that lists parts goes back to `split` to wait on its parts: it files none again and asks
        no person."""
        plan = self.s["plan"]
        number = plan["text"]["ref"]
        if self.change_waits():
            # The plan did not hold the change that came meanwhile: it is shown, not approved,
            # split or closed. One new plan holds the change, or waits for a person under a
            # hold, which `released` ends. The engine's answers do not carry on to it.
            if self.s["hold"]:
                if self.s["parts"] and output is None:
                    self.back_to_parts()
                elif self.s["parts"] and self.revises_splits():
                    self.split_waits()
                else:
                    self.plan_waits()
            else:
                self.start_plan()
            return
        if self.s["parts"] and output is None:
            self.back_to_parts()
            return
        if self.s["parts"] and self.revises_splits():
            # A plan of an item that lists parts revises them (`revise_split`), or goes back to
            # `split` for a person to decide, which the hold case above does too.
            self.revise_split(output)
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

    def back_to_parts(self):
        """A stored plan of an item that lists parts, taken again, goes back to `split` where the
        item was before the comment: it waits on its parts, files none and asks no person."""
        self.move("split")
        self.wait("parts")
        self.parts_ended()

    def stored_plan_again(self):
        """A plan run whose host found that the comments ask for no change (protocol 1.7) takes
        the stored plan as its result, with no new `show`, and what follows is decided as for a
        new plan (`decide_plan`). An item with no stored plan fails for a person, as after
        `notRun`."""
        if self.s["plan"] is None:
            self.move("failed")
            self.need(
                "failed",
                "The plan run found that the comments ask for no change, and the item has no "
                "plan to go on with.",
            )
            return
        # What follows a plan is the engine's own work, whoever asked for the plan.
        self.by = None
        again = "answers" in self.s["asked"]
        replan = "replan" in self.s["asked"]
        self.forget_answers()
        self.decide_plan(again, replan, None)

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

    def revise_split(self, output):
        """A new plan of an item that lists parts, as one `createParts`: the parts it adds, the
        open parts it marks `changed` and the open parts it leaves out, which it drops. An entry
        is a listed part when its `part` is a listed id not named before, whatever the agent
        says, and any other entry is a new part. Parts that ended are never changed or dropped.
        A plan that is not too large, names no parts, changes nothing, or would leave more than
        `splitParts` parts that are not dropped, or more than `MOST['split']` listed, waits for
        a person in `split` (`split_waits`)."""
        plan = self.s["plan"]
        listed = {part["item"]: part for part in self.s["parts"]}
        raw = output.get("split", [])
        if not plan["tooLarge"] or not raw or len(raw) > MOST["split"]:
            # More entries than the most a split lists could not be listed with the parts.
            self.split_waits()
            return
        ref = plan["text"]["ref"]
        kept, added, change = {}, [], []
        for key, entry in enumerate(raw, 1):
            pid = str(entry.get("part", 0))
            # The plan keeps each title clipped (`take_plan`).
            title = plan["split"][key - 1]["title"]
            body = {"name": f"part-{key}", "ref": ref}
            if pid in listed and pid not in kept.values():
                kept[key] = pid
                if entry.get("changed") and listed[pid]["state"] is None:
                    change.append({"item": pid, "title": title, "body": body})
                continue
            needs = sorted(set(entry.get("depends_on", [])))
            added.append(
                {
                    "key": key,
                    "title": title,
                    "body": body,
                    "needs": [need for need in needs if 0 < need < key and need not in kept],
                    "needsItems": [kept[need] for need in needs if 0 < need < key and need in kept],
                }
            )
        drop = [
            {"item": item}
            for item, part in listed.items()
            if part["state"] is None and item not in kept.values()
        ]
        if (
            not (added or change or drop)
            or len(listed) - len(drop) + len(added) > self.p["splitParts"]
            or len(listed) + len(added) > MOST["split"]
        ):
            self.split_waits()
            return
        plan["approved"] = True
        self.move("split")
        self.do("createParts", parts=added, change=change, drop=drop)

    def finished_createParts(self, result, action):
        revision = "drop" in action
        if revision:
            # A revision keeps the listed parts and adds the new ones.
            parts = self.s["parts"]
            listed = {part["item"] for part in parts}
            for part in result["parts"]:
                if part["item"] not in listed and len(parts) < MOST["split"]:
                    parts.append({"item": part["item"], "state": None})
                    listed.add(part["item"])
        else:
            # The engine's own first split replaces any parts that were stated before.
            self.s.pop("partsStated", None)
            ended = {part["item"]: part["state"] for part in self.s["parts"]}
            self.s["parts"] = [
                {"item": part["item"], "state": ended.get(part["item"])}
                for part in result["parts"][: MOST["split"]]
            ]
        self.wait("parts")
        self.parts_ended()
        if self.state != "split" or not self.waiting("parts"):
            return
        if "waitingChange" in self.s and not self.s["hold"] and self.revises_splits():
            # A change that came while the parts were filed plans the item once.
            self.start_plan()
        elif revision:
            dropped = {drop["item"] for drop in action["drop"]}
            open_ = {part["item"] for part in self.s["parts"] if part["state"] is None}
            kept = list(
                dict.fromkeys(
                    part["item"]
                    for part in result.get("kept", [])
                    if part["item"] in dropped and part["item"] in open_
                )
            )
            if kept:
                self.need(
                    "splitIncomplete",
                    "The new plan drops parts that have an open change: "
                    f"{', '.join(kept)}. A person decides whether to close them.",
                    kept[0],
                )

    def take_stated(self, event):
        """Take the split that a writer stated, when the item can: it waits with no change and
        the ended part is one of the stated parts (docs/engine-splits.md#splits-and-time-outs)."""
        if (
            self.review_only
            or self.s["change"]
            or self.state not in ("new", "awaitingApproval", "failed")
            or event["part"] not in event["stated"]
        ):
            return False
        self.move("split")
        self.s["parts"] = [{"item": p, "state": None} for p in event["stated"][: MOST["split"]]]
        # A split that a writer made is never planned again (`revises_splits`).
        self.s["partsStated"] = True
        self.wait("parts")
        return True

    def revises_splits(self):
        """Whether a writer's change to a split item plans it again: `reviseSplits`, `splits` and
        automatic approval are on, the item is not review-only and its parts were not stated by
        a writer (`partsStated`, set by `take_stated`): a split made by hand has no part that
        NexKit may rewrite."""
        return bool(
            self.p["reviseSplits"]
            and self.p["splits"]
            and self.p["planApproval"] == "autoWhenClean"
            and not self.review_only
            and not self.s.get("partsStated")
        )

    def creating_parts(self):
        """Whether the host is still filing the item's parts."""
        return any(action["kind"] == "createParts" for action in self.s["pending"])

    def split_changed(self, writer):
        """What a change does to a split item that revises splits: a `writer`'s or `decides`
        person's change plans it again while it waits on its parts, with the parts kept. While
        the parts are being filed, or during a hold, it is only recorded (`hold_change`), and
        plans once when the hold is released (`plan_on_release`) or the parts are filed
        (`finished_createParts`). Anyone else's change, or one on an item that waits on no parts,
        changes nothing. Whether the state changed."""
        if not (writer and self.revises_splits()):
            return False
        creating = self.creating_parts()
        if not creating and not self.waiting("parts"):
            return False
        if creating or self.s["hold"]:
            return self.hold_change()
        self.start_plan()
        return True
