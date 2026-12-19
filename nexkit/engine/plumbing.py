"""The steps every rule uses: moving between states, actions, waits, notices and budgets, and
starting work."""

from __future__ import annotations

import copy
from datetime import timedelta

from ..protocol.size import DIAGNOSES, HISTORY, clip
from ..protocol.stages import ACCESS, INPUTS
from ..textutil import clip as clip_text
from .common import (
    BUDGET_TEXT,
    CHECKS_END,
    DEFAULTS,
    FINAL,
    KEPT,
    LIMITS,
    MARKERS,
    NOW,
    ROUND,
    WORK,
    EngineError,
    read_time,
    write_time,
)


class Plumbing:
    # What every rule uses.

    def __init__(self, state, policies, check):
        self.s = state
        self.problems = check
        # The state keeps only the policies the engine knows (docs/engine.md#versions).
        self.given = {name: policies.get(name, value) for name, value in DEFAULTS.items()}
        # A round that runs keeps the policies it started with (docs/engine.md#the-engine).
        running = state["state"] in ROUND and state["policies"]
        self.p = {**DEFAULTS, **state["policies"]} if running else self.given
        self.p = {**self.p, **{name: self.given[name] for name in NOW}}
        self.actions = []
        # The record of a change of requirements before each round that marked it as carrying
        # it, by the round's action, so that a round the step takes back leaves it as it was.
        self.carried = {}
        self.issued = 0
        # The actions that the item held when the step began, which it never gives again, even
        # when it takes one back (a lost run): a host that stores several events as one revision
        # leaves ids ahead of the revision, and a loss names its event after the action's id.
        self.held = {action["id"] for action in state.get("pending") or []}
        self.waits = 0
        # The time of the event being handled: the engine reads no clock.
        self.at = None
        self.moment = None
        # "person" while the work that the step starts is a person's, or its round's rest.
        self.by = None
        # The code that a refusal point records for a request that starts nothing, which
        # `machine.step` answers as the reason, as docs/engine-events.md says.
        self.why = None
        # Why a fix run's `setup` stop on a head behind its base started no update, which
        # `machine.step` answers as `updateWithheld` (`setup_update`).
        self.withheld = None

    @property
    def state(self):
        return self.s["state"]

    @property
    def version(self):
        return (self.s["change"] or {}).get("version")

    @property
    def review_only(self):
        return self.s["itemKind"] == "reviewOnly"

    def final(self):
        return self.state in FINAL

    def number(self, prefix, count):
        return f"{prefix}{self.s['revision'] + 1}.{count}"

    def next_action(self):
        """The id of the next action: one a withdrawn action had is never given again, nor one
        that a pending action has, nor one that the item held when the step began, which a host
        that stores several events as one revision can leave behind."""
        taken = self.held | {action["id"] for action in self.s.get("pending") or []}
        while True:
            self.issued += 1
            found = self.number("a", self.issued)
            if found not in taken:
                return found

    def kept(self):
        """The policies a round that starts now keeps (`KEPT`)."""
        return {name: self.given[name] for name in KEPT}

    def move(self, name):
        """Go to `name`: stop the work the old state asked for, and end its waits and attention.
        A round's state keeps the policies the round started with."""
        issued = {action["id"] for action in self.actions}
        for action in list(self.s["pending"]):
            if action["kind"] in WORK and action["id"] in issued:
                self.withdraw(action)
            elif action["kind"] in WORK:
                self.cancel(action)
        self.retract_notices()
        if name not in ROUND:
            self.s["policies"] = {}
        elif self.state not in ROUND or not self.s["policies"]:
            self.s["policies"] = self.kept()
            self.p = self.given
        kept = () if name in FINAL else ("blocker",)
        self.s["waits"] = [wait for wait in self.s["waits"] if wait["for"] in kept]
        self.end_markers(name)
        self.s["state"] = name
        self.s["attention"] = None

    def end_markers(self, name):
        """End each marker of `MARKERS` that the item may not keep in the state `name`. Run it
        before the state changes, since a marker may end on leaving the state it is in."""
        for key, (stays, leaving) in MARKERS.items():
            if stays is not None and name in stays:
                continue
            if stays is None and not (leaving == self.state != name):
                continue
            if key in (("rounds", "automatic"), ("rounds", "toCount")):
                self.end_round(True)
            elif key == ("rounds", "conflictRound"):
                # Still set: its agent gave no result (`finished_runAgent` counts that), so the
                # round was taken over, lost or stopped, and counts nothing. Only when it is
                # set: `end_round(False)` also ends the markers of a fix round.
                if "conflictRound" in self.s["rounds"]:
                    self.end_round(False)
            elif key[0] == "rounds":
                self.s["rounds"].pop(key[1], None)
            elif key[0] == "asked":
                if "asked" in self.s:
                    self.s["asked"] = [value for value in self.s["asked"] if value != key[1]]
            elif key[0] == "again":
                self.forget_again(key[1])
            else:
                self.s.pop(key[0], None)

    def do(self, kind, **fields):
        action = {"id": self.next_action(), "kind": kind, "next": None}
        action.update(fields)
        if kind in ("runAgent", "runChecks", "publish") and self.by:
            action["by"] = self.by
        self.actions.append(action)
        self.s["pending"].append(copy.deepcopy(action))
        return action

    def withdraw(self, action):
        """Take back an action asked for earlier in this step: the host never got it."""
        self.s["pending"].remove(action)
        self.actions = [item for item in self.actions if item["id"] != action["id"]]
        if action["kind"] == "runAgent" and action["stage"] in ("implement", "fix"):
            self.s["rounds"]["started"] -= 1
        if action["kind"] == "runAgent" and action["stage"] == "fix":
            # The host never got the round, so it has no record to keep.
            self.s["rounds"].pop("fixRound", None)
        if action["id"] in self.carried:
            # Nor did it carry the change of requirements on.
            self.s["requirementsChanged"] = self.carried.pop(action["id"])
        self.give_back(action)

    def cancel(self, action):
        self.s["pending"].remove(action)
        self.do("cancel", action=action["id"])
        self.give_back(action)

    def give_back(self, action):
        """An automatic fix round or a conflict round that the engine stops before its agent
        gave a result gives its count back, or never takes it: it can no longer lead to an
        accept, and its work was not judged."""
        work = action["kind"] in ("runChecks", "publish", "replaceChange") or (
            action["kind"] == "runAgent" and action["stage"] in ("implement", "fix", "review")
        )
        # The update that a conflict round's fix run waits for (`setup_update`) is its work too.
        work = work or (action["kind"] == "updateChange" and "conflictRound" in self.s["rounds"])
        # So is a round's wait to run again, after a transient stop or at a limit: it is the run it
        # waits for, which no longer comes. `move` cancels it before it ends the item's waits.
        work = work or (
            action["kind"] == "wait"
            and self.state in ROUND
            and any(
                wait["id"] == action.get("wait") and wait["for"] in ("time", *LIMITS)
                for wait in self.s["waits"]
            )
        )
        if work:
            self.end_round(False)

    def end_round(self, ran, update=False):
        """End the automatic fix round and the conflict round under way, if there are any. A
        round marked `toCount` holds no count yet: it counts once when it ran, and nothing when
        it did not. A round marked `automatic` holds its count already: it gives it back when it
        did not run, never below 0. A conflict round, marked `conflictRound`, holds none either:
        it adds one to `conflicts` when it ran. It is the only code that ends these markers,
        raises `conflicts` or lowers `counted` (a test reads the source). A branch update, with
        `update`, ends no marker: it adds one to `updates` when it ran. It is the only code that
        changes any budget of `BUDGETS`."""
        rounds = self.s["rounds"]
        if update:
            if ran:
                rounds["updates"] = rounds.get("updates", 0) + 1
            return
        if rounds.pop("toCount", None) and ran:
            rounds["counted"] += 1
        if rounds.pop("conflictRound", None) and ran:
            rounds["conflicts"] += 1
        if rounds.pop("automatic", None) and not ran:
            rounds["counted"] = max(rounds["counted"] - 1, 0)

    def automatic_round(self):
        """Whether an automatic fix round is under way."""
        rounds = self.s["rounds"]
        return bool(rounds.get("toCount") or rounds.get("automatic"))

    def later(self, seconds):
        """The event's time `seconds` later, as the protocol writes a time."""
        try:
            return write_time(self.moment + timedelta(seconds=seconds))
        except OverflowError:
            raise EngineError(
                f"A wait of {seconds} seconds from {self.at} ends after the year 9999."
            ) from None

    def checks_waited(self):
        """Whether the required checks have not passed for more than `CHECKS_END` since the
        first refusal on this version, as of the event's time."""
        since = self.s.get("checksSince")
        if not since or since["version"] != self.version:
            return False
        began = read_time(since["at"], "state.checksSince.at")
        return (self.moment - began).total_seconds() > CHECKS_END

    def behind_exempt(self):
        """Whether the six hours of a wait for required checks do not end the accept: this
        version is observed behind its base, and the conflict policy updates it. The accept keeps
        being tried then, since an update brings checks that pass."""
        observed = self.s["observed"]
        return bool(
            observed
            and observed.get("behind")
            and observed["version"] == self.version
            and self.p["conflicts"] != "person"
        )

    def wait(self, kind, on=None, until=None):
        self.waits += 1
        wait = {"id": self.number("w", self.waits), "for": kind, "until": until, "on": on}
        self.s["waits"].append(wait)
        return wait

    def waiting(self, kind):
        return any(wait["for"] == kind for wait in self.s["waits"])

    def retract_notices(self):
        """Attention changes: a notice stays pending only while attention says it, so that every
        pending action is one to carry out (docs/engine.md#the-state-document)."""
        issued = {action["id"] for action in self.actions}
        for action in list(self.s["pending"]):
            if action["kind"] == "needPerson" and action["id"] in issued:
                self.withdraw(action)
            elif action["kind"] == "needPerson":
                self.cancel(action)

    def need(self, reason, text, ref=None, cause=None):
        """Ask a person, about `ref` when the decision names what it is on. A `cause` that says
        why, beside the reason, goes in the attention and the notice; without one the field is
        left out."""
        self.retract_notices()
        text = clip(text, "reason")
        extra = {"cause": cause} if cause else {}
        self.s["attention"] = {"reason": reason, "text": text, "ref": ref, **extra}
        self.do("needPerson", reason=reason, text=text, ref=ref, **extra)

    def spend(self, source):
        """Add what an agent or a lost action spent to the item's `used`."""
        used = self.s["used"]
        tokens = source.get("tokens") or {}
        for key in ("input", "cached", "output"):
            used["tokens"][key] += tokens.get(key, 0)
        used["seconds"] += source.get("seconds") or 0

    def item_left(self):
        """What is left of the item's own budget (`budgets.item`) as `(tokens, seconds)`, each
        None when it has no limit. Tokens are input plus output of every run: cached tokens are
        part of the input already. Time counts from `used.since`, which is none before the
        change starts."""
        item = self.p["budgets"].get("item") or {}
        used = self.s["used"]
        tokens = seconds = None
        if item.get("tokens"):
            tokens = item["tokens"] - (used["tokens"]["input"] + used["tokens"]["output"])
        if item.get("seconds") and used["since"]:
            since = read_time(used["since"], "state.used.since")
            seconds = item["seconds"] - int((self.moment - since).total_seconds())
        return tokens, seconds

    def out_of_budget(self):
        """`tokens` or `time` when the item's own budget is used up, otherwise None."""
        tokens, seconds = self.item_left()
        if tokens is not None and tokens <= 0:
            return "tokens"
        if seconds is not None and seconds <= 0:
            return "time"
        return None

    def stop_for_budget(self):
        """Fail the item, keeping its change, when its own budget is used up: whether it is
        true. It is decided where an agent run would start, or stopped without a result."""
        reason = self.out_of_budget()
        if reason is None:
            return False
        self.move("failed")
        self.need("failed", BUDGET_TEXT[reason])
        return True

    def run(self, stage, again=False, diagnose=False, by=None, note=""):
        """Run `stage`'s agent. A fix round names the checks it looks into first: with
        `diagnose`, an automatic fix round, those that failed the same way before and after the
        fix round before it, which makes it a diagnosis round; a person's round,
        a conflict round and the round that the engine's answers run again name none. A new fix
        round keeps who started it (`by`, a person, or the engine when none), whether it
        diagnoses and the request's `note` until its result records it (`finished_change`)."""
        if self.review_only and stage != "review":
            raise EngineError("A review-only item is only checked and reviewed.")
        if stage != "plan" and self.stop_for_budget():
            return False
        if stage == "plan":
            # The plan run reads the item as it is now, so it holds the change that waited.
            self.s.pop("waitingChange", None)
        if not again and stage != "review":
            # New work starts the count of runs again afresh; a review handed on within the
            # round keeps it, since the stages of one run go on from one another.
            self.forget_retries()
        self.s["rounds"]["started"] += stage in ("implement", "fix") and not again
        if stage in ("implement", "fix") and not again and "supersede" in self.s["asked"]:
            # The change goes on, so a later plan no longer replaces it (`timed_out`).
            self.s["asked"].remove("supersede")
        repeated = self.s["rounds"].get("repeated") or []
        fields = {"diagnose": repeated[:DIAGNOSES] if diagnose else []} if stage == "fix" else {}
        if stage == "fix" and not again:
            self.s["rounds"]["fixRound"] = {
                "auto": by is None,
                "diagnosis": bool(fields["diagnose"]),
                "note": clip_text(note, HISTORY["note"]),
            }
        record = self.s.get("requirementsChanged")
        before = copy.deepcopy(record)
        if stage in ("implement", "fix") and not again and record and by is not None:
            # A round started for a person (`by`) shows the change in its note, so it carries
            # every change so far on. The engine's own rounds (findings, checks, a conflict)
            # do not show it, so they leave it waiting.
            record["carrying"] = True
            record.pop("next", None)
        limits = self.p["budgets"].get(stage) or {}
        budget = {"tokens": limits.get("tokens"), "seconds": limits.get("seconds")}
        if stage != "plan":
            # What the item has left caps the stage's budget.
            for key, left in zip(("tokens", "seconds"), self.item_left(), strict=True):
                if left is not None and (budget[key] is None or left < budget[key]):
                    budget[key] = left
        if limits.get("modelCalls") is not None:
            budget["modelCalls"] = limits["modelCalls"]
        chosen = self.p["agents"].get(stage) or {}
        action = self.do(
            "runAgent",
            stage=stage,
            changeVersion=self.version,
            access=ACCESS[stage],
            inputs=INPUTS[stage],
            result=f"results/{stage}.schema.json",
            agent=chosen.get("agent"),
            model=chosen.get("model"),
            effort=chosen.get("effort"),
            budget=budget,
            session=None,
            resume=False,
            **fields,
        )
        if record and record != before:
            self.carried[action["id"]] = before
        return True

    def forget_again(self, *names):
        """Drop `names` of the count of runs again, and the count when nothing stays in it."""
        again = self.s.get("again", {})
        for name in names:
            again.pop(name, None)
        if not again:
            self.s.pop("again", None)

    def forget_retries(self):
        """Start the count of runs again after a transient stop afresh."""
        self.forget_again("transient")

    def forget_lost(self, person=True):
        """Start the count of starts again of lost work afresh, with what goes with it: the
        person's mark too, unless `person` is false."""
        self.forget_again("lost", "once", *(["person"] if person else []))

    def keep_person(self):
        """A person's run that waits keeps its mark, which the action alone would lose across
        the wait: it runs again as the person's (`resume`)."""
        if self.by:
            self.s.setdefault("again", {})["person"] = True

    def close(self, outcome, finding=None):
        if self.review_only:
            # A person's own change stays theirs, accepted, emptied or dropped: the engine
            # never closes it (docs/engine-states.md#states).
            return
        self.do("close", outcome=outcome, finding=finding)

    # Starting work.

    def start_plan(self):
        self.move("planning")
        self.run("plan")

    def start_change(self):
        # The item's time counts from here (`budgets.item`).
        self.s["used"]["since"] = self.at
        if self.s["change"]:
            self.move("fixing")
            self.run("fix")
        else:
            self.move("working")
            self.run("implement")

    def start_split(self):
        self.move("split")
        plan = self.s["plan"]
        parts = [
            {
                "key": part["key"],
                "title": part["title"],
                "body": {"name": f"part-{part['key']}", "ref": plan["text"]["ref"]},
                "needs": part["needs"],
            }
            for part in plan["split"]
        ]
        self.do("createParts", parts=parts)
        change = self.s["change"]
        # The parts carry the requirements, not a change.
        self.s.pop("requirementsChanged", None)
        if change:
            # The parts carry the work of the change, which a split would leave with nothing
            # to end it (`timed_out`).
            self.do(
                "withdrawChange",
                changeId=change["id"],
                reason="The parts of the split carry the work.",
            )
            self.s["change"] = None
            self.s["observed"] = None
        if "supersede" in self.s["asked"]:
            self.s["asked"].remove("supersede")
