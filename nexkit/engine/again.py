"""Lost actions and runs again, and the result of an agent run."""

from __future__ import annotations

from ..protocol.stages import RUNS
from .common import AGAIN, LIMITS, NOT_BEHIND, UNTRUSTED, WORK, EngineError


class Again:
    def held_back(self, ignore=(), hold=True):
        """Whether something holds back the work of the item's state: a hold unless `hold` is
        false, attention, a wait other than for a blocker or of the kinds in `ignore`, or its
        work that runs."""
        waits = [w for w in self.s["waits"] if w["for"] not in ("blocker", *ignore)]
        # A `wait` action only asks for the tick, which has come or will.
        running = any(a["kind"] in WORK and a["kind"] != "wait" for a in self.s["pending"])
        return bool((hold and self.s["hold"]) or self.s["attention"] or waits or running)

    def run_again(self, stage):
        """Run `stage` again in the same round, so it counts nothing again. An automatic fix
        round diagnoses again, as after a usage limit. A review that runs again asks for the
        round's checks first, which the new run runs again, so the round is decided on them and
        not on the paused round's. A review restarted after a lost run is the exception: a
        finished checks result clears the count of losses, so a review whose run is always lost
        would loop instead of reaching a person."""
        if stage == "review" and not self.s.get("again", {}).get("lost"):
            self.check()
            return True
        automatic = stage == "fix" and self.automatic_round()
        return self.run(stage, again=True, diagnose=automatic)

    def resume(self, hold=True):
        """Start the work of the item's state again once nothing holds it back, as after a
        wait for a time, a usage limit, required checks or the base branch, or a hold
        (docs/engine-states.md#states), which holds it back only while `hold` is true. It is
        the same round, so it counts nothing again. Checks and an accept follow what the latest
        observation of the change says first: `check` before its checks, and the reconcile
        after the step for an accept."""
        if self.held_back(hold=hold):
            return
        if self.s.get("again", {}).get("person"):
            # The run that waited was a person's: it runs again as theirs.
            self.by = "person"
        # The run that waited starts again now, so the person's mark has done its work.
        self.forget_again("person")
        stage = next((stage for stage, name in RUNS.items() if name == self.state), None)
        if stage == "fix" and self.s["rounds"].get("due"):
            self.issue_fix(fresh=True)
        elif stage:
            self.run_again(stage)
        elif self.state == "checking":
            self.check()
        elif self.state == "accepting":
            if self.requirements_wait():
                return
            # A conflict observed meanwhile acts at once in `accepting`: `step` reconciles
            # after this and takes the accept back.
            self.do("accept", changeVersion=self.version, by="engine")

    def timed_out(self):
        """An implement or fix agent ran out of time. With splits on, the
        item asks once for a plan that splits it; otherwise, the second time, or for an item
        at the deepest level of parts, which is not split, a person decides
        (a split that is refused or not allowed ends in `failed`). An item with a change
        marks that plan `supersede`: if it is too large, its split withdraws the change."""
        self.by = None
        deepest = self.s.get("depth", 0) >= self.p["splitDepth"]
        if self.p["splits"] and "split" not in self.s["asked"] and not deepest:
            # A fix round that ran out of time asks too. The plan of an item with a change is split
            # only while this mark stands; otherwise it goes on as one change, revised.
            self.s["asked"].append("split")
            if self.s["change"] and "supersede" not in self.s["asked"]:
                self.s["asked"].append("supersede")
            self.start_plan()
        else:
            self.move("failed")
            self.need("failed", "The agent ran out of time.")

    def waits_to_run_again(self, states=("planning", "working")):
        """Whether the item's run in `states` waits to run again, after a transient stop or a
        limit (usage or GitHub's API rate limit): a person's `plan` or `go` replaces that wait of
        a plan or implement run, and a `fix` or `review` request that of a review run, so the run
        that waits starts nothing once its time comes."""
        return (
            self.state in states
            and any(wait["for"] in ("time", *LIMITS) for wait in self.s["waits"])
            and not any(action["kind"] == "runAgent" for action in self.s["pending"])
        )

    def on_actionLost(self, event):
        action = self.pending(event["action"])
        if action is None:
            return False
        self.same_version(action, event)
        self.s["pending"].remove(action)
        self.spend(event)
        attention = self.s["attention"] or {}
        told = (
            attention.get("reason"),
            attention.get("text"),
            attention.get("ref"),
            attention.get("cause"),
        )
        # The engine's own states never reach this: `need` and `move` cancel or withdraw a
        # notice whenever attention changes. It guards a state that a host wrote, such as its first
        # state document (docs/engine.md#the-state-document), so that a stale notice is not sent
        # again.
        if action["kind"] == "needPerson" and told != (
            action["reason"],
            action["text"],
            action["ref"],
            action.get("cause"),
        ):
            # What the person was to be told no longer stands.
            return True
        if action["kind"] in AGAIN:
            fields = {key: value for key, value in action.items() if key not in ("id", "next")}
            self.do(fields.pop("kind"), **fields)
        elif (
            event.get("limit")
            and action["kind"] in ("runAgent", "runChecks")
            and self.runs_here(action)
        ):
            self.lost_at_limit(action, event["limit"])
        elif self.restarts(action, event):
            self.lost(action, event)
        else:
            # Lost for good, so never judged: it is not counted.
            self.give_back(action)
            self.move("failed")
            self.need("outage", "An action the host started never reported.")
        return True

    def runs_here(self, action):
        """Whether the action is an agent run or checks of the item's current state."""
        if action["kind"] == "runAgent":
            return RUNS.get(action["stage"]) == self.state
        return action["kind"] == "runChecks" and self.state == "checking"

    def restarts(self, action, event):
        """Whether lost work starts again: an agent run or checks of the item's current state
        that the engine started by itself. A person's work waits for a person, unless the host
        sends `startAgain` (protocol 1.4). A lost publish, replace, update, accept or parts
        creation fails, as it writes."""
        waits = action.get("by") == "person" and not event.get("startAgain")
        return self.runs_here(action) and not waits

    def lost_at_limit(self, action, limit):
        """Lost work that a limit stopped (protocol 1.3) waits for its reset, as after a usage
        limit, counting no loss, and a person's runs again as theirs
        (docs/engine-duties.md#events-and-actions-arrive-more-than-once). The wait is for the
        limit that `limit.for` names (protocol 1.10), `usageLimit` when it is missing."""
        reset = limit["reset"]
        wait = self.wait(limit.get("for", "usageLimit"), until=reset)
        if action.get("by") == "person":
            self.s.setdefault("again", {})["person"] = True
        self.do("wait", wait=wait["id"], until=reset)

    def lost(self, action, event):
        """Lost work starts again after each wait of `lostWaits` in turn, a wait of 0 at once,
        counting nothing again, and a person decides after the last. A person's work, which the
        host's `startAgain` lets start again, stays the person's. A run
        whose agent spent tokens ran, so it starts only once more. A hold keeps
        the start back until `released`. The round lost until a person decides (`outage`)
        gives back an automatic fix round's count, whatever the tokens: it was not judged."""
        waits = self.p["lostWaits"]
        again = self.s.get("again", {})
        count = again.get("lost", 0)
        tokens = event["tokens"] or {}
        ran = action["kind"] == "runAgent" and any(
            tokens.get(name, 0) > 0 for name in ("input", "cached", "output")
        )
        once = bool(again.get("once")) or ran
        if count >= (min(1, len(waits)) if once else len(waits)):
            self.give_back(action)
            self.move("failed")
            text = "An action the host started never reported"
            self.need("outage", f"{text}, {count + 1} times in a row." if count else f"{text}.")
            return
        again = self.s.setdefault("again", {})
        again["lost"] = count + 1
        if once:
            again["once"] = True
        if action.get("by") == "person":
            # The host asked for it to start again: it is still the person's, so it runs as theirs.
            again["person"] = True
        if waits[count] == 0:
            self.resume()
            return
        until = self.later(waits[count] * 60)
        wait = self.wait("time", until=until)
        self.do("wait", wait=wait["id"], until=until)

    def same_version(self, action, event):
        """A result echoes the version its action acts on, or null for one with none: one that
        names another cannot be this action's
        (docs/engine-duties.md#events-and-actions-arrive-more-than-once)."""
        if event["changeVersion"] != action.get("changeVersion"):
            raise EngineError(
                f"The result of {action['id']} is for the change version "
                f"{event['changeVersion']!r}, but the action acts on "
                f"{action.get('changeVersion')!r}."
            )

    def misfits(self, output, stage):
        """How an agent's output breaks its stage's result schema: agent output is untrusted."""
        found = self.problems(output, f"results/{stage}.schema.json", "result")
        checklist = output.get("checklist", []) if isinstance(output, dict) else []
        if stage == "review" and not isinstance(checklist, list):
            found.append("result.checklist must be an array")
        elif stage == "review":
            for index, entry in enumerate(checklist):
                name = "results/checklist.schema.json#/$defs/review"
                found += self.problems(entry, name, f"result.checklist[{index}]")
        return found

    def finished_runAgent(self, result, action):
        self.spend(result)
        stage = action["stage"]
        if self.state != RUNS[stage]:
            # `move` cancels the agent of a state the item leaves, so this is a state that a
            # host changed by hand.
            raise EngineError(f"{action['id']} runs {stage}, which {self.state} does not run.")
        if result.get("notRun"):
            self.not_run(action)
            return
        if result.get("noChangeAsked"):
            self.no_change_asked(action)
            return
        if stage == "fix" and result.get("upToDate"):
            self.up_to_date(action)
            return
        if result.get("untrusted"):
            # The host stopped the run before its agent started, because someone without write
            # access edited what it reads. An automatic fix round is not counted, which
            # `move` would not: it counts a round that ended.
            self.give_back(action)
            self.move("failed")
            self.need("untrusted", result["error"] or UNTRUSTED)
            return
        stopped = stage != "plan" and self.stopped_without_result(result, stage)
        if stopped and self.s["rounds"].get("conflictRound") and self.out_of_budget():
            # The conflict round's agent spent the item's budget: it ran, so it counts before
            # `move` fails the item.
            self.end_round(True)
        if stopped and self.stop_for_budget():
            return
        if result["limit"]:
            self.limited(result["limit"], stage)
            return
        if result["transient"]:
            if stage == "fix" and result.get("setup"):
                withheld = self.setup_update()
                if withheld is None:
                    # A fix run that stopped in `setup` on a branch behind its base gets the
                    # update before its run again, whose count is the first of `retryWaits`.
                    self.keep_person()
                    self.do("updateChange", changeVersion=self.version)
                    return
                if withheld != NOT_BEHIND:
                    self.withheld = withheld
            self.transient(stage)
            return
        if self.s["rounds"].get("conflictRound"):
            # The conflict round's agent gave its own result: it counts now.
            self.end_round(True)
        if result["timedOut"] and stage in ("implement", "fix"):
            self.timed_out()
            return
        output = result["output"]
        found = [] if output is None else self.misfits(output, stage)
        if result["error"] or result["noResult"] or output is None or found:
            if stage == "implement" and self.follow_change():
                return
            reason = self.failure_reason()
            self.move("failed")
            text = "; ".join(found[:3])
            self.need(reason, result["error"] or f"The agent gave no result that fits. {text}")
            return
        getattr(self, f"finished_{stage}")(output, action["id"])

    def stopped_without_result(self, result, stage):
        """Whether the run gave no output that fits: a usage limit, a transient stop, a
        time-out, an error, or output that is none or misfits its schema."""
        output = result["output"]
        return bool(
            result["limit"]
            or result["transient"]
            or result["timedOut"]
            or result["error"]
            or result["noResult"]
            or output is None
            or self.misfits(output, stage)
        )

    def limited(self, limit, stage):
        """The agent stopped at a usage limit: the item waits for its reset, and then the same
        stage runs again at its tick, counting nothing again and even under a hold (`on_tick`).
        A limit whose reset the host does not give, as when it does not resume such runs, waits
        for a person, and an automatic fix round's fix or review ends uncounted first: nothing
        judged it."""
        if limit["reset"] is None:
            if stage in ("implement", "fix", "review"):
                self.end_round(False)
            self.move("failed")
            self.need("failed", limit["message"] or "The agent stopped at its usage limit.")
            return
        wait = self.wait("usageLimit", until=limit["reset"])
        self.keep_person()
        self.do("wait", wait=wait["id"], until=limit["reset"])

    def transient(self, stage):
        """The agent stopped on a transient error: after each wait of `retryWaits` in turn the
        same stage runs again, counting nothing again, and after the last a person decides. An
        automatic fix round's fix or review ends uncounted first: nothing judged it.
        A wait of 0 runs it again at once. A fix run's `setup` stop on a branch behind its base
        is the exception (`setup_update`): it is answered with an update when none of the reasons
        applies, and otherwise the step's answer names the first as `updateWithheld`."""
        waits = self.p["retryWaits"]
        count = self.s.get("again", {}).get("transient", 0)
        if count >= len(waits):
            reason = self.failure_reason()
            if stage in ("implement", "fix", "review"):
                self.end_round(False)
            self.move("failed")
            self.need(
                reason, "The agent stopped on a transient error after every wait to run it again."
            )
            return
        self.s.setdefault("again", {})["transient"] = count + 1
        if waits[count] == 0:
            self.run_again(stage)
            return
        until = self.later(waits[count] * 60)
        wait = self.wait("time", until=until)
        self.keep_person()
        self.do("wait", wait=wait["id"], until=until)

    def finished_close(self, result, action):
        """A close the host reports refused (`refused`, protocol 1.10) leaves the item final. The
        engine asks for the same close again and stores attention `failed` with cause
        `closeRefused`, with one notice: a refusal that comes while that attention stands asks
        for the close again and sends no second one. A close result without `refused` clears that
        attention and its notice. The item never leaves its final state (no `move`)."""
        stands = (self.s["attention"] or {}).get("cause") == "closeRefused"
        if result.get("refused"):
            self.do("close", outcome=action["outcome"], finding=action["finding"])
            if not stands:
                self.need("failed", result["refused"], cause="closeRefused")
        elif stands:
            self.retract_notices()
            self.s["attention"] = None

    def finished_cancel(self, result, action):
        # The cancelled action's late result changes nothing, so its spending comes here.
        self.spend(result)
