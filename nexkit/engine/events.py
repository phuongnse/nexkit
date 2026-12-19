"""The events that start or steer work, and the helpers that only they use."""

from __future__ import annotations

from ..protocol.size import LONGEST, MOST
from ..protocol.stages import RUNS
from .common import (
    ACCEPT_WAITS,
    ANSWERED,
    FINAL,
    LIMITS,
    TIMED,
    WORK,
    WRITERS,
    EngineError,
    blank,
    observation,
)


class Events:
    # Events. Each answers False when it changes nothing.

    def on_created(self, event):
        self.s["itemKind"] = event["itemKind"]
        self.s["actors"] = event["actors"]
        self.s["change"] = event["change"]
        self.take_place(event)
        if self.review_only and not event["change"]:
            raise EngineError("A review-only item comes with its change.")
        if self.review_only and event.get("blockers"):
            raise EngineError("A review-only item has no blockers.")
        if event["plan"] is not None and not self.review_only:
            self.take_plan(event["plan"], {"name": "plan", "ref": "created"})
            self.plan_waits()
        else:
            self.wait("start")
        # A host names what blocks a new item, one wait for each, and a part whose item above
        # already asked for a split does not ask again.
        for blocker in dict.fromkeys(event.get("blockers") or []):
            self.wait("blocker", on=blocker)
        if event.get("splitAsked") and "split" not in self.s["asked"]:
            self.s["asked"].append("split")
        return True

    def on_requested(self, event):
        observed = self.observed()
        if observed and observed["version"] != self.version:
            # Only a failed or reopened item keeps a version observed meanwhile, for the request
            # that takes it on: the work it asks for starts on that version
            # (docs/engine-states.md#states). A refused request changes nothing, as `step` keeps the
            # state it got unless reconciling acts, which an accepted or an emptied change alone do.
            self.s["change"] = {**self.s["change"], "version": observed["version"]}
        self.take_place(event)
        # A request with a person starts a person's work, and a sweep's the engine's own.
        self.by = "person" if event["by"] is not None else None
        if event["by"] is not None:
            # A person acted, so the engine may answer the next plan's questions again.
            self.forget_answers()
        if not self.requested(event):
            return False
        self.forget_retries()
        self.forget_lost()
        # A request starts work anew: what a fix round that changed nothing left is no longer
        # the last word on its version (`next_fix` reads `recheck` of a fix round only),
        # and checks it asks for are not a fix round's, whatever ran last.
        self.s["rounds"].pop("recheck", None)
        self.s["rounds"].pop("fixed", None)
        return True

    def on_planApproved(self, event):
        plan = self.s["plan"]
        if (
            self.state != "awaitingApproval"
            or plan is None
            or plan["questions"]
            or event["plan"] != plan["text"]["ref"]
        ):
            return False
        plan["approved"] = True
        self.by = "person"
        # A person approved the plan, so the engine may answer the next plan's questions again.
        self.forget_answers()
        # A split that its rules refuse goes on as one change, as a person's go on such a plan
        # does.
        if self.splits(plan):
            self.start_split()
        else:
            self.start_change()
        return True

    def on_answered(self, event):
        attention = self.s["attention"] or {}
        asked = self.waiting_questions()
        if self.state != "awaitingApproval" or not asked or attention.get("ref") != event["asked"]:
            return False
        if (
            event["by"]["role"] in WRITERS
            and not self.s["change"]
            and self.picks_closing(event["answers"], asked)
        ):
            # Another plan could only stop at the same place, so no agent runs. A change that
            # exists stays with its item: its answer goes to the next plan.
            self.move("dropped")
            self.close("notPlanned")
            return True
        self.by = "person"
        # A person started a new plan, so the engine may answer its questions again.
        self.forget_answers()
        self.start_plan()
        return True

    def on_changesRequested(self, event):
        if self.state != "ready" or not self.s["change"] or self.review_only:
            self.why = None if self.s["change"] else "changeMissing"
            return False
        self.s["rounds"].pop("recheck", None)
        self.by = "person"
        self.s["used"]["since"] = self.at
        self.move("fixing")
        self.run("fix", by=event["by"])
        return True

    def on_changeApproved(self, event):
        attention = self.s["attention"] or {}
        reason = attention.get("reason")
        if self.state != "ready" or event["changeId"] != (self.s["change"] or {}).get("id"):
            return False
        if reason in ACCEPT_WAITS:
            return self.approved_accept(event, reason)
        if event["changeVersion"] != self.version or reason not in (
            "unverifiableCriterion",
            "personChecklistItem",
        ):
            return False
        self.s["rounds"]["criteria"] = [
            "met" if status == "unverifiable" else status for status in self.s["rounds"]["criteria"]
        ]
        self.s["rounds"]["checklist"] = [
            "met" if answer == "not_met" else answer for answer in self.s["rounds"]["checklist"]
        ]
        self.ready()
        return True

    def on_dropRequested(self, event):
        self.move("dropped")
        # A person's own change stays theirs: `close` leaves a review-only item open.
        self.close("notPlanned")
        return True

    def on_stopped(self, event):
        if self.state == "failed":
            return False
        self.move("failed")
        self.need("failed", event["text"])
        return True

    def on_held(self, event):
        if self.s["hold"]:
            return False
        self.s["hold"] = True
        return True

    def on_released(self, event):
        if not self.s["hold"]:
            return False
        self.s["hold"] = False
        if not self.plan_on_release() and not (self.resting() and self.carry_requirements()):
            self.resume()
        return True

    def plan_on_release(self):
        """A change that waited during the hold starts its one plan, on an item with no change
        under automatic approval: it replaces the engine's own go that has not begun and plans
        an item that waits for a person's approval or answers, or that failed for nothing
        (`fails_for_nothing`) or, after a blocked or failed implement round, under automatic
        approval. A go that a person asked for runs, and any other failure waits for a person.
        A split item plans again when it revises splits (`revises_splits`) and waits on its parts.
        Whether it planned."""
        if "waitingChange" not in self.s or self.s["change"]:
            return False
        if self.state == "split":
            # A split item plans again only while it waits on its parts and none are being filed.
            if self.revises_splits() and self.waiting("parts") and not self.creating_parts():
                self.start_plan()
                return True
            return False
        auto = self.p["planApproval"] == "autoWhenClean"
        if self.unstarted_go() is not None:
            self.start_plan()
            self.s["rounds"]["started"] = max(self.s["rounds"]["started"] - 1, 0)
            return True
        reason = (self.s["attention"] or {}).get("reason")
        if (self.state == "awaitingApproval" and auto) or (
            self.state == "failed"
            and (self.fails_for_nothing() or (auto and reason in ("blocked", "roundFailed")))
        ):
            self.start_plan()
            return True
        return False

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
        self.wait("parts")
        return True

    def on_partEnded(self, event):
        parts = self.s["parts"]
        match = [part for part in parts if part["item"] == event["part"]]
        open_part = bool(match) and match[0]["state"] is None
        if self.state != "split" and self.state not in FINAL and open_part:
            # A part ends while its parent is planned again, or in another state that is not the
            # split: the end is kept, and the split's end is decided once it is back in `split`.
            match[0]["state"] = event["state"]
            return True
        if self.state != "split" and event.get("stated") and not self.take_stated(event):
            return False
        # `take_stated` may have listed the parts.
        parts = self.s["parts"]
        match = [part for part in parts if part["item"] == event["part"]]
        if self.state != "split" or (match and match[0]["state"] is not None):
            return False
        if not match:
            # A part may end before the result that names the parts arrives: keep its end.
            creating = [action for action in self.s["pending"] if action["kind"] == "createParts"]
            # No more ends than the parts being made, so the list stays within MOST.
            if not creating or "drop" in creating[-1]:
                # A revision's answer lists its own added parts: an end of any other is not kept.
                return False
            if len(parts) >= min(len(creating[-1]["parts"]), MOST["split"]):
                return False
            parts.append({"item": event["part"], "state": event["state"]})
            return True
        match[0]["state"] = event["state"]
        self.parts_ended()
        return True

    def on_reopened(self, event):
        observed = self.observed() or {}
        gone = observed.get("merged") or observed.get("empty")
        if self.state in ("accepted", "noChange") or gone:
            # Its change went in or became empty, as its final state or the latest observation
            # says, even after a drop: the work starts again without it, and with its rounds
            # counted afresh.
            self.s["change"] = None
            self.s["observed"] = None
            self.s["rounds"] = blank(self.s["item"])["rounds"]
        # A close asked for before the reopen no longer stands.
        for action in list(self.s["pending"]):
            if action["kind"] == "close":
                self.cancel(action)
        # The parts of an earlier split are gone with it, so that a later plan of the item is not
        # taken for a plan of that split (`finished_plan`).
        self.s["parts"] = []
        self.move("new")
        self.need("reopened", "The work item was opened again.")
        return True

    def on_tick(self, event):
        waits = [
            wait for wait in self.s["waits"] if wait["id"] == event["wait"] and wait["for"] in TIMED
        ]
        if not waits:
            return False
        wait = waits[0]
        self.s["waits"].remove(wait)
        checks = wait["for"] == "requiredChecks" and self.state == "accepting"
        if checks and self.checks_waited() and not self.behind_exempt():
            # Required checks that neither pass nor fail are a person's to look into, and the
            # accept is not tried again.
            self.move("ready")
            self.need("acceptRefused", "The required checks have not passed for six hours.")
            return True
        # A step that runs goes on under a hold, since a pause only delays work that already
        # started: a run paused at a usage limit, at GitHub's rate limit or after a transient stop
        # runs again at its tick. A fix round that is due, an accept, a conflict round and the
        # restart of lost work (a `time` wait, or a limit's reset, while the count of lost work
        # stands) wait for `released`.
        restart = wait["for"] in ("time", *LIMITS) and self.s.get("again", {}).get("lost")
        paused = (
            wait["for"] in ("time", *LIMITS)
            and self.state in RUNS.values()
            and not self.s["rounds"].get("due")
            and not restart
        )
        self.resume(hold=not paused)
        return True

    def on_changeObserved(self, event):
        observed = observation(event)
        change = self.s["change"]
        # Only the item's change: one a publish or a replace sets comes with its result.
        if not change or observed["changeId"] != change["id"] or observed == self.s["observed"]:
            return False
        self.s["observed"] = observed
        return True

    def on_textChanged(self, event):
        """An edit of an item's text by a person who writes (`writer` or `decides`) acts as a
        comment does (`follow_person`), and also replaces a go that a person asked for whose
        run the host has not reported begun. An edit by anyone else changes nothing."""
        if event["by"]["role"] not in WRITERS:
            return False
        # The change of requirements first: a round that `follow_person` starts then carries it.
        return self.requirements_changed(event) | self.follow_person(True, True)

    def on_commented(self, event):
        """A person's comment: the engine may answer the next plan's questions again, and with
        automatic approval a plan that waits for a person on an item with no change is
        planned again, since the plan did not hold what the comment says. So is the engine's
        own go on such an item whose run the host has not reported begun (`actionStarted`): the
        cancelled round counts nothing. A go that a person asked for stays.
        An item that failed for nothing is planned again
        under `afterFailure` `replan` (`fails_for_nothing`)."""
        if event["by"]["role"] == "outside":
            return False
        writer = event["by"]["role"] in WRITERS
        return self.requirements_changed(event) | self.follow_person(False, writer)

    def requirements_changed(self, event):
        """A writer's edit or comment on an item that has a change is a change of requirements,
        which a fix round carries onto it: it is kept as `requirementsChanged`, with the time of
        the first that no round carries yet, or as `next` when a round that carries it has begun
        its run. A change that comes before that is in the round's note. An item that rests
        starts the round at once under automatic approval with no hold (`carry_requirements`),
        and one that waits to accept stops waiting for it. Anyone else's change, a review-only
        item's and a merged or emptied change's start nothing. Whether the state changed."""
        observed = self.observed() or {}
        if (
            self.review_only
            or not self.s["change"]
            or event["by"]["role"] not in WRITERS
            or observed.get("merged")
            or observed.get("empty")
        ):
            return False
        record, recorded = self.s.get("requirementsChanged"), True
        if record is None:
            self.s["requirementsChanged"] = {"since": self.at}
        elif "carrying" in record and "next" not in record and not self.round_unstarted():
            record["next"] = self.at
        else:
            # A change that comes before the carrying round starts is in that round's note, which
            # the host builds when it starts the round, so it makes no second round.
            recorded = False
        if not self.resting():
            return recorded
        if self.carry_requirements():
            return True
        if self.state == "accepting":
            # The accept that waits or is asked for stops: the change waits for a person.
            self.requirements_wait()
            return True
        return recorded

    def round_unstarted(self):
        """Whether an implement or fix round is issued and its run has not begun
        (`actionStarted`)."""
        return any(
            action["kind"] == "runAgent"
            and action["stage"] in ("implement", "fix")
            and not action.get("started")
            for action in self.s["pending"]
        )

    def resting(self):
        """Whether the item waits for the next step of its change with nothing running: in
        `ready` or `accepting`, or in `fixing` with a fix round that is due and not yet
        issued."""
        if self.state in ("ready", "accepting"):
            return True
        busy = ("runAgent", "publish", "replaceChange", "updateChange")
        return (
            self.state == "fixing"
            and bool(self.s["rounds"].get("due"))
            and not any(action["kind"] in busy for action in self.s["pending"])
        )

    def record_change(self):
        """A change during a plan or implement round on an item with no change waits, once, with
        the time of the first (`waitingChange`). Whether it recorded: the plan it asks for starts
        when the round ends (`follow_change`) or the hold is released (`plan_on_release`)."""
        if self.state not in ("planning", "working") or self.s["change"]:
            return False
        return self.hold_change()

    def hold_change(self):
        """Record a change that waits, once, with the time of the first. Whether it was new."""
        if "waitingChange" in self.s:
            return False
        self.s["waitingChange"] = {"since": self.at}
        return True

    def change_waits(self):
        """Whether a waiting change plans its item, once a plan result or a round's end, or a
        hold's release, lets it: automatic approval, and no change that the item has."""
        return (
            "waitingChange" in self.s
            and self.p["planApproval"] == "autoWhenClean"
            and not self.s["change"]
        )

    def follow_change(self):
        """A waiting change starts its one plan, which clears it, unless a hold is on. Whether it
        did. The plan comes from a person's change, never from the round's error or block."""
        if not self.change_waits() or self.s["hold"]:
            return False
        self.start_plan()
        return True

    def plan_or_hold(self):
        """What a change that asks for a plan does: with a hold on it only waits, and `released`
        plans it (`plan_on_release`). Whether the state changed."""
        if self.s["hold"]:
            return self.hold_change()
        self.start_plan()
        return True

    def revises_splits(self):
        """Whether a writer's change to a split item plans it again: `reviseSplits`, `splits` and
        automatic approval are on, and the item is not review-only."""
        return bool(
            self.p["reviseSplits"]
            and self.p["splits"]
            and self.p["planApproval"] == "autoWhenClean"
            and not self.review_only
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

    def follow_person(self, person_go, writer):
        """What a comment or a writer's edit does (`on_commented`). With `person_go`, an edit
        also replaces a go that a person asked for, not only the engine's own. A change that
        cancels nothing during a plan or implement round is recorded (`record_change`). A change
        that would plan the item during a hold is recorded too (`plan_or_hold`), and a go that
        it would cancel runs on. A split item follows only a change by a `writer`
        (`split_changed`)."""
        answered = "answers" in self.s["asked"]
        self.forget_answers()
        if self.state == "split":
            return self.split_changed(writer) or answered
        done = self.round_commented()
        if done is not None:
            return done or answered
        if self.fails_for_nothing():
            return self.plan_or_hold() or answered
        if self.unstarted_go(person_go) is not None:
            if self.s["hold"]:
                return self.hold_change() or answered
            self.start_plan()
            self.s["rounds"]["started"] = max(self.s["rounds"]["started"] - 1, 0)
            return True
        if self.record_change():
            return True
        plan = self.s["plan"]
        if (
            self.state != "awaitingApproval"
            or self.p["planApproval"] != "autoWhenClean"
            or self.s["change"]
            or plan is None
            or plan["approved"]
        ):
            return answered
        return self.plan_or_hold() or answered

    def on_blockerClosed(self, event):
        """An item that blocks this one ended, or the blocker for a failure of the
        base branch: the waits on it end. With automatic approval, the questions of a round on
        an item with no change, which the engine could not answer, are planned again: the
        round may have stopped for that work. An item that failed for
        nothing is planned again whether or not it waited on that blocker
        (`fails_for_nothing`)."""
        ends = ("blocker", "baseFailure")
        waits = [w for w in self.s["waits"] if w["for"] in ends and w["on"] == event["blocker"]]
        if self.fails_for_nothing():
            self.s["waits"] = [wait for wait in self.s["waits"] if wait not in waits]
            self.start_plan()
            return True
        if not waits and self.p["planApproval"] == "autoWhenClean" and not self.s["change"]:
            if self.round_waits("question"):
                self.start_plan()
                return True
        if not waits:
            return False
        self.s["waits"] = [wait for wait in self.s["waits"] if wait not in waits]
        self.base_ended(waits)
        self.resume()
        return True

    def on_actionStarted(self, event):
        action = self.pending(event["action"])
        if action is None or action["kind"] not in ("runAgent", "runChecks"):
            return False
        if action.get("started"):
            return False
        action["started"] = True
        return True

    def on_actionFinished(self, event):
        action = self.pending(event["action"])
        if action is None:
            return False
        self.same_version(action, event)
        self.s["pending"].remove(action)
        if action["kind"] in WORK and action["kind"] != "wait":
            # Work that ends starts the count of lost work afresh. A `wait` or a notice that
            # ends would end every loss, and the last would never come. An update in `fixing`
            # pauses the stopped fix as a `wait` does, and any update keeps the person's mark.
            if not (action["kind"] == "updateChange" and self.state == "fixing"):
                self.forget_lost(person=action["kind"] != "updateChange")
        # The round of a person's work goes on as the person's.
        self.by = action.get("by")
        handler = getattr(self, f"finished_{action['kind']}", None)
        if handler:
            handler(event["result"], action)
        return True

    def pending(self, number):
        return next((item for item in self.s["pending"] if item["id"] == number), None)

    def take_place(self, event):
        """The item's title and how deep a part it is, as `created` gives them and a request
        gives them again: the parts of a split may not repeat the title, and an item at the
        deepest level is not split."""
        if "title" in event:
            self.s["title"] = event["title"][: LONGEST["title"]]
        if "depth" in event:
            self.s["depth"] = event["depth"]

    def forget_answers(self):
        self.s["asked"] = [name for name in self.s["asked"] if name not in ANSWERED]

    def requested(self, event):
        what, state, change = event["what"], self.state, self.s["change"]
        if what == "start":
            # Only an item that waits to start starts, and a hold or a blocker keeps it
            # waiting. One that waits in a later state, as a host's first state document may
            # leave a round that a hold kept back, starts that state's work again.
            self.why = "blocked" if self.waiting("start") and self.waiting("blocker") else None
            if self.review_only or not self.waiting("start") or self.waiting("blocker"):
                return False
            if state == "new" and not self.s["hold"]:
                self.start_plan()
            elif state in FINAL or state == "new" or self.held_back(ignore=("start",)):
                self.why = "held" if self.s["hold"] else None
                return False
            else:
                self.s["waits"] = [wait for wait in self.s["waits"] if wait["for"] != "start"]
                self.resume()
        elif what in ("plan", "planFromScratch"):
            if self.review_only or not (
                state in ("new", "awaitingApproval", "failed") or self.waits_to_run_again()
            ):
                self.why = "openChange" if change and not self.review_only else None
                return False
            # A conflict round that waits to run again never ran its agent to a result.
            self.end_round(not self.waits_to_run_again())
            self.start_plan()
        elif what == "go":
            plan = (self.s["plan"] or {}).get("text", {}).get("ref")
            again = state == "working" and self.waits_to_run_again()
            if self.review_only or not (state in ("new", "awaitingApproval") or again):
                self.why = "openChange" if change and not self.review_only else None
                return False
            # The plan of a round that waits is approved already: a go replaces the wait whatever
            # plan it names.
            if event["plan"] != plan and not again:
                # A go approves the plan it names: one for another plan arrives late.
                self.why = "otherPlan"
                return False
            if self.s["plan"]:
                self.s["plan"]["approved"] = True
            self.end_round(not again)
            self.start_change()
        elif what == "fix":
            if self.review_only or not change or not self.takes_request(("new", "ready", "failed")):
                self.why = None if change else "changeMissing"
                return False
            # A round of its own, with the policies given now. An automatic round before it
            # was judged already, and a legacy round that waits keeps its count. A round that
            # waits to run, marked `toCount`, never ran to its end: it counts nothing.
            self.end_taken_round()
            self.s["policies"], self.p = {}, self.given
            self.move("fixing")
            if event.get("automatic"):
                # NexKit's own automatic fix round, dispatched with nothing pending: marked
                # `toCount`, counted when it ends.
                self.issue_fix()
            else:
                self.s["used"]["since"] = self.at
                self.run("fix", by=event["by"], note=event["note"])
        elif what == "review":
            if not change or not self.takes_request(("new", "ready", "failed")):
                self.why = None if change else "changeMissing"
                return False
            self.end_taken_round()
            # Its checks, and a conflict found before them, follow the policies given now. It
            # leaves `ready` and its attention even when a hold keeps the conflict policy back.
            self.s["policies"], self.p = {}, self.given
            self.move("checking")
            self.check()
        elif what == "retry" and state == "failed":
            if self.review_only and not change:
                return False
            self.s["used"]["since"] = self.at
            if self.review_only:
                self.check()
            elif change:
                self.move("fixing")
                self.run("fix", by=event["by"], note=event["note"])
            else:
                self.start_plan()
        elif what == "trust":
            return self.vouched(event)
        else:
            return False
        return True

    def vouched(self, event):
        """A writer's `/nexkit trust` after an untrusted edit stopped the item
        starts the work that a person's next command would start. A plan on
        an item with no change; on one with a change, an automatic fix round, counted when it
        ends, or a person when none is left; the checks and review of an accept that stopped,
        in `ready`.
        A request from anyone else, or on any other stop, changes nothing."""
        by = event["by"]
        if (
            self.review_only
            or by is None
            or by["role"] not in WRITERS
            or (self.s["attention"] or {}).get("reason") != "untrusted"
        ):
            return False
        if self.state == "failed" and not self.s["change"]:
            self.start_plan()
        elif self.state == "failed":
            # The round that stopped was not counted; the vouched one is issued now and counted
            # when it ends, unless a hold keeps it back.
            self.s["policies"], self.p = {}, self.given
            self.move("fixing")
            self.s["rounds"]["due"] = True
            if not self.s["hold"]:
                self.issue_fix(fresh=True)
        elif self.state == "ready":
            self.end_round(True)
            self.s["policies"], self.p = {}, self.given
            self.move("checking")
            self.check()
        else:
            return False
        return True

    def takes_request(self, states):
        """Whether a person's fix or review request is taken: in `states`, or in `fixing`
        while no run is pending there, as when a fix round waits for a hold or the base
        branch: nothing runs that the request would cancel. It is taken also in `reviewing`
        while its review waits to run again after a usage limit or a transient stop."""
        if self.state in states or self.waits_to_run_again(("reviewing",)):
            return True
        busy = ("runAgent", "publish", "replaceChange")
        return self.state == "fixing" and not any(a["kind"] in busy for a in self.s["pending"])

    def end_taken_round(self):
        """End the automatic round that a person's or NexKit's own request takes over. One
        that waits in `fixing` to run, marked `toCount` or `conflictRound`, never ran to its
        end and counts nothing. Any other counts, as it was judged or published."""
        rounds = self.s["rounds"]
        waits = rounds.get("toCount") or rounds.get("conflictRound")
        self.end_round(not (self.state == "fixing" and waits))

    def failure_reason(self):
        """`roundFailed` for an implement round on an item with no change, else `failed`. Call
        it before the item moves to `failed`."""
        return "roundFailed" if self.state == "working" and not self.s["change"] else "failed"

    def fails_for_nothing(self):
        """Whether the item failed because its round was blocked with nothing to answer, or
        failed on an error, on no change, and `afterFailure` plans it again: the item waits in
        `failed` with attention `blocked` or `roundFailed`, which only those rounds give. A
        time-out, a usage limit and a failed plan keep `failed`, and an untrusted stop has its
        own attention, `untrusted`, which a writer's vouch ends (`vouched`). The host reports
        it, as a run's `untrusted` result or an accept refused as `untrusted`: a comment does
        not plan any of them again."""
        return (
            self.state == "failed"
            and not self.s["change"]
            and (self.s["attention"] or {}).get("reason") in ("blocked", "roundFailed")
            and self.p["afterFailure"] == "replan"
        )

    def unstarted_go(self, person_go=False):
        """The engine's own implement run that a clean plan's automatic approval started and
        whose run the host has not reported begun, or None. With `person_go`, a run that a
        person asked for counts too."""
        plan = self.s["plan"]
        if (
            self.state != "working"
            or self.s["change"]
            or self.p["planApproval"] != "autoWhenClean"
            or self.s.get("again")
            or not plan
            or not plan["approved"]
        ):
            return None
        return next(
            (
                action
                for action in self.s["pending"]
                if action["kind"] == "runAgent"
                and action["stage"] == "implement"
                and (person_go or "by" not in action)
                and not action.get("started")
            ),
            None,
        )

    def round_commented(self):
        """A person's comment on the questions of a round that wait, with automatic approval.
        On an item with no change, questions the engine could not answer are planned again,
        since the round stopped where the plan did not say what the comment says; questions
        it answered once in a row are answered again, since a person acted. During a hold the
        plan only waits (`plan_or_hold`). None when it did neither, else whether the state
        changed."""
        if self.p["planApproval"] != "autoWhenClean":
            return None
        if self.round_waits("question") and not self.s["change"]:
            return self.plan_or_hold()
        if self.round_waits("askedAgain"):
            self.answer_round(False)
            return True
        return None

    def approved_accept(self, event, reason):
        """A person's approval of a change that waits for its accept: under `autoWhenPassed` it
        is accepted, and under `person` the approval changes nothing, since that person accepts
        it themselves. After a refused accept or a reopened change, an approval of any
        version of the change starts it, since the accept is tried again on the version that
        passed; only an approval of the change's own version accepts a change that waits for its
        accept. A conflict that the host observed is the conflict policy's, never an approval's."""
        if (
            self.review_only
            or "requirementsChanged" in self.s
            or self.p["accept"] != "autoWhenPassed"
            or (reason == "accept" and event["changeVersion"] != self.version)
            or (self.observed() or {}).get("conflicts")
        ):
            return False
        self.ready()
        return True

    def waiting_questions(self):
        """The questions that attention waits for answers to, whatever its reason: the plan's,
        or those of the round that asked, as attention names them by their ref; or none."""
        ref = (self.s["attention"] or {}).get("ref")
        plan, round_ = self.s["plan"], self.s.get("questions")
        if ref is None:
            return []
        if round_ and round_["ref"] == ref:
            return round_["items"]
        if plan and plan["text"]["ref"] == ref:
            return plan["questions"]
        return []

    def picks_closing(self, answers, asked):
        """Whether `answers` pick, for a question of those `asked` that attention waits for,
        the option that only closes the item."""
        return any(
            0 < answer["question"] <= len(asked)
            and 0 < answer["option"] == asked[answer["question"] - 1].get("closes", 0)
            for answer in answers
        )
