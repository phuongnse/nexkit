"""Accepts and conflicts with the base branch."""

from __future__ import annotations

from .common import (
    CHECKS_RETRY,
    CONFLICT_AT_ONCE,
    NOT_BEHIND,
    REQUIREMENTS,
    UNTRUSTED,
    WORK,
    EngineError,
    observation,
)


class Accepts:
    def ready(self):
        # The round's checks or review judged it, so its count stands.
        self.end_round(True)
        if self.conflicted():
            return
        if self.requirements_wait():
            return
        self.move("ready")
        if "unverifiable" in self.s["rounds"]["criteria"]:
            self.need(
                "unverifiableCriterion",
                "A person confirms the criteria the review could not verify.",
            )
        elif "not_met" in self.s["rounds"]["checklist"]:
            self.need("personChecklistItem", "A person decides a checklist item.")
        else:
            self.accept_or_ask()

    def accept_or_ask(self):
        """Accept the change by the accept policy, or ask a person. A hold keeps the engine's
        accept back until it ends."""
        if self.p["accept"] == "autoWhenPassed":
            self.move("accepting")
            if not self.s["hold"]:
                self.do("accept", changeVersion=self.version, by="engine")
        else:
            self.need("accept", "The change passed, and a person decides its accept.")

    def carry_requirements(self):
        """Start the one fix round that carries a writer's change of requirements onto the item's
        change, when it may: the change of requirements has no round that carries it yet
        (`requirementsChanged` has no `carrying`, or has a `next` that came after the carrying
        round started), approval is automatic, no hold is on, and no untrusted edit stopped the
        item. It is a person's round, so it counts no automatic round, and it replaces a due one.
        Whether it started."""
        record = self.s.get("requirementsChanged")
        if (
            not record
            or ("carrying" in record and "next" not in record)
            or not self.s["change"]
            or self.review_only
            or self.p["planApproval"] != "autoWhenClean"
            or self.s["hold"]
            or (self.s["attention"] or {}).get("reason") == "untrusted"
        ):
            return False
        self.s["rounds"].pop("recheck", None)
        self.by = "person"
        self.s["used"]["since"] = self.at
        # A round of its own, with the policies given now, as a person's fix request starts one.
        self.s["policies"], self.p = {}, self.given
        self.move("fixing")
        self.run("fix", by="person")
        return True

    def requirements_wait(self):
        """Keep the accept back while a change of requirements stands: a fix round that carries
        it starts when it may (`carry_requirements`), and otherwise the item waits in `ready`
        for a person's fix request, with attention `accept` and the cause
        `requirementsUncarried`, which tells a host that no approval ends the wait. Whether a
        change of requirements stands, which is whether the accept is kept back."""
        if "requirementsChanged" not in self.s:
            return False
        if self.carry_requirements():
            return True
        attention = self.s["attention"] or {}
        if self.state != "ready" or (
            attention.get("reason"),
            attention.get("text"),
            attention.get("cause"),
        ) != ("accept", REQUIREMENTS, "requirementsUncarried"):
            self.move("ready")
            self.need("accept", REQUIREMENTS, cause="requirementsUncarried")
        return True

    def conflicted(self):
        """Apply the conflict policy when the item would go on to its checks or be ready and the
        latest observation says this version of the change conflicts (docs/engine-states.md#states).
        Whether it did."""
        observed = self.observed()
        if self.review_only or not observed or not observed["conflicts"]:
            return False
        self.on_conflict_found()
        return True

    def observed(self):
        """The latest observation, always of the change the item has: `on_changeObserved` keeps
        only those, `took_change` refuses a result that observes another change, and a reopen
        that drops the change drops it too."""
        return self.s["observed"]

    def coming(self):
        """Whether a publish, a replace or an update is on its way, which sets the change."""
        return any(
            a["kind"] in ("publish", "replaceChange", "updateChange") for a in self.s["pending"]
        )

    def reconcile(self, whole=True):
        """Bring the item in line with the latest observation of its change; doing so again
        changes nothing (docs/engine-states.md#states). Not `whole`, only an accepted or an emptied
        change acts. Whether it did anything."""
        observed = self.observed()
        if self.final() or self.coming() or not observed:
            return False
        # A failed item waits for a person whatever is observed, and so does one in `new`, but a
        # review-only item that waits to start: a newer version waits for the request that takes
        # it on. A split parent waits for its parts whatever its change shows, since its parts
        # decide it before its change does (docs/engine-states.md#states).
        starting = self.review_only and self.waiting("start")
        whole = whole and self.state not in ("failed", "split")
        whole = whole and (self.state != "new" or starting)
        if observed["merged"]:
            self.move("accepted")
            self.close("completed")
        elif observed["empty"]:
            self.move("noChange")
            self.close("completed")
        elif not whole:
            return False
        elif observed["version"] != self.version:
            # A person's new version: what acts on the old one stops, and the new one is checked.
            self.s["change"] = {**self.s["change"], "version": observed["version"]}
            # A person's new version is checked as the engine's own work.
            self.by = None
            # A new version starts the wait for required checks afresh.
            self.s.pop("checksSince", None)
            self.s.pop("refusedAcceptable", None)
            if self.state not in ("working", "fixing"):
                # The round published: its change stays under the new version, and its checks
                # judge it, so its count stands. In `working` and `fixing`, `move` still cancels
                # the agent and `give_back` ends the round without a count.
                self.end_round(True)
            self.check()
            if self.behind_in_checks():
                self.update_behind()
        elif observed["conflicts"] and not self.review_only and self.at_once():
            if not self.on_conflict_found():
                return False
        elif self.refusal_cleared():
            # What refused the accept is gone, as far as the host can tell: try it again once.
            self.move("accepting")
            self.do("accept", changeVersion=self.version, by="engine")
        elif self.behind_in_checks():
            self.update_behind()
        else:
            return False
        return True

    def refusal_cleared(self):
        """Whether an accept that was refused and waits for a person is tried again: the latest
        observation says that this version would be accepted now and does not conflict, and
        this version was not refused while an observation said so already, so that it is tried
        once. It reads no `accept` policy: a writer's approval of a refused accept lets the engine
        try it again whatever `accept` says."""
        observed = self.s["observed"]
        attention = self.s["attention"] or {}
        return bool(
            self.state == "ready"
            and attention.get("reason") == "acceptRefused"
            and not self.review_only
            and not self.s["hold"]
            and observed.get("acceptable")
            and not observed["conflicts"]
            and observed["version"] == self.version
            and self.s.get("refusedAcceptable") != self.version
            and "requirementsChanged" not in self.s
        )

    def update_behind(self):
        """Stop the checks that run on a branch behind its base, and update it. The checks of
        a round that the engine asked for in this step never started, and the count of an
        automatic fix round whose checks stop is given back."""
        issued = {action["id"] for action in self.actions}
        stopped = [a for a in self.s["pending"] if a["kind"] == "runChecks"]
        if any(a.get("by") == "person" for a in stopped):
            # The update carries no mark of its own, so the person's round keeps theirs across
            # it, and its checks run again as theirs (`finished_updateChange`). Only the stopped
            # checks' own mark counts: `self.by` is a request's, which may be refused.
            self.s.setdefault("again", {})["person"] = True
        for action in stopped:
            if action["id"] in issued:
                self.withdraw(action)
            else:
                self.cancel(action)
        self.do("updateChange", changeVersion=self.version)

    def behind_in_checks(self):
        """Whether the checks of this version run while it is observed behind its base and an
        update is left: under any conflict policy but `person`, with no hold, and while
        `rounds.updates` is below `conflictRounds`. A conflict is the conflict rounds' to answer
        instead."""
        observed = self.s["observed"]
        return bool(
            self.state == "checking"
            and observed.get("behind")
            and not observed["conflicts"]
            and not self.review_only
            and not self.s["hold"]
            and self.p["conflicts"] != "person"
            and self.update_left()
            and any(a["kind"] == "runChecks" for a in self.s["pending"])
        )

    def setup_update(self):
        """Why a fix run's `setup` stop is not answered with an update of the branch from its base
        (docs/engine-states.md#states), or None when it is. The update starts when this version
        is observed behind its base with no conflict, under any conflict policy but `person`, with
        no hold, while an update is left and no run again after a transient stop was used yet
        while one is left. `NOT_BEHIND` (never sent) is the answer when the version is not
        observed behind, or the observation is a merged, empty or stale one. Otherwise the first
        that applies of `conflicts`, `conflictPolicy`, `updatesUsedUp`, `hold`, `ranAgain` and
        `noRetry`, which the step's answer names as `updateWithheld`."""
        observed = self.s["observed"]
        if (
            not observed
            or not observed.get("behind")
            or observed["merged"]
            or observed["empty"]
            or observed["version"] != self.version
        ):
            return NOT_BEHIND
        if observed["conflicts"]:
            return "conflicts"
        if self.p["conflicts"] == "person":
            return "conflictPolicy"
        if not self.update_left():
            return "updatesUsedUp"
        if self.s["hold"]:
            return "hold"
        if self.s.get("again", {}).get("transient", 0) > 0:
            return "ranAgain"
        if not self.p["retryWaits"]:
            return "noRetry"
        return None

    def update_left(self):
        """Whether `conflictRounds` allows another update of the branch from its base, which
        counts apart from conflict rounds (docs/engine-states.md#states)."""
        return self.s["rounds"].get("updates", 0) < self.p["conflictRounds"]

    def took_change(self, result):
        """A publish, a replace or an update set the change. It changed the change outside the
        order of the item's events, so the observation its result carries, read when the host
        handled the result, replaces the latest one; `step` reconciles with it after the
        handler."""
        observed = result["observed"]
        if observed and observed["changeId"] != result["change"]["id"]:
            raise EngineError(
                f"The result of a {result['change']['id']!r} change observes "
                f"{observed['changeId']!r}; the host reports the action lost instead."
            )
        self.s["change"] = result["change"]
        self.s["observed"] = observation(observed) if observed else None

    def at_once(self):
        """Whether a conflict acts now: where nothing runs that it must wait for, and in checks
        when a conflict round can start, since those checks can no longer lead to an accept;
        otherwise they run to their end."""
        if self.state in CONFLICT_AT_ONCE:
            return True
        return (
            self.state == "checking"
            and self.p["conflicts"] in ("resolve", "redo")
            and self.conflict_round_left()
        )

    def conflict_why(self):
        """Why a conflict observation starts no round, for the step's answer: a hold keeps it
        back unless the policy is `person`, which starts none; else the rounds are used up.
        None when none of them applies. It is worked out here, not recorded in
        `on_conflict_found`, which many observations never reach."""
        if self.p["conflicts"] == "person":
            return "conflictsToPerson"
        if self.s["hold"]:
            return "held"
        return None if self.conflict_round_left() else "conflictRoundsUsed"

    def conflict_round_left(self):
        """Whether `conflictRounds` allows another round that makes the change again or resolves
        its conflict (docs/engine-states.md#states)."""
        return self.s["rounds"]["conflicts"] < self.p["conflictRounds"]

    def up_to_date(self, action):
        """End a fix round whose host found that the change merges cleanly into its base: it
        had nothing to do. Clear the conflict observed on this version and the round's record,
        and count no round: an automatic fix round is not counted, as `not_run` does, a
        conflict round is not counted either, and a person's fix round never took a count. Go
        to `ready` when the last review was of
        this version, did not request changes and left no criterion unmet and no check failing,
        otherwise to the checks of this version."""
        rounds, observed = self.s["rounds"], self.s["observed"]
        if observed and observed["version"] == self.version:
            observed["conflicts"] = False
        # Before any `move`, which counts a round that ends: the round never ran its agent.
        self.give_back(action)
        rounds.pop("fixRound", None)
        if self.review_passed():
            self.ready()
        else:
            self.check()

    def review_passed(self):
        """Whether the last review was of this version, did not request changes and left no
        criterion unmet and no check failing."""
        rounds = self.s["rounds"]
        review = rounds.get("lastReview")
        return bool(
            review
            and review["version"] == self.version
            and review["verdict"] != "request_changes"
            and "unmet" not in rounds["criteria"]
            and not rounds["signatures"]
        )

    def not_run(self, action):
        """End an agent run that the host found never started and that no run will carry out
        (protocol 1.2): undo the round's start, its fix-round record and an automatic fix
        round's count. A fix goes to `ready` when the last review passed this version,
        where the conflict policy and the accept apply as usual; otherwise a person decides."""
        if action.get("started"):
            raise EngineError(
                f"{action['id']} has started, so it cannot be a run that never started."
            )
        stage, rounds = action["stage"], self.s["rounds"]
        if stage in ("implement", "fix"):
            rounds["started"] = max(rounds["started"] - 1, 0)
        if stage == "fix":
            rounds.pop("fixRound", None)
        # Before any `move`, which drops `automatic` and keeps the count.
        self.give_back(action)
        if stage == "fix" and self.review_passed():
            self.ready()
            return
        self.move("failed")
        self.need("failed", f"The {stage} run never started, and no run will carry it out.")

    def no_change_asked(self, action):
        """End a round whose host found, before its agent ran or from the fix agent's own
        result, that the comments that started it ask for no change (protocol 1.7). A plan run
        takes the stored plan again (`stored_plan_again`). A fix round that carries a change of
        requirements is undone as `not_run` undoes it, and the change it carried is dropped: a
        later change (`next`) is kept and starts its own round. The item goes to `ready` when
        the last review passed this version, and otherwise to its checks, as `up_to_date` does.
        It counts no round. Any other run is an engine error. Unlike `notRun`, it is valid for a
        run that has started."""
        stage, rounds = action["stage"], self.s["rounds"]
        if stage == "plan":
            self.stored_plan_again()
            return
        record = self.s.get("requirementsChanged") or {}
        if stage != "fix" or not record.get("carrying"):
            raise EngineError(
                f"{action['id']} runs {stage}, and noChangeAsked ends only a plan run or a fix "
                "round that carries a change of requirements."
            )
        rounds["started"] = max(rounds["started"] - 1, 0)
        rounds.pop("fixRound", None)
        # Before any `move`, which drops `automatic` and keeps the count.
        self.give_back(action)
        if "next" in record:
            self.s["requirementsChanged"] = {"since": record["next"]}
        else:
            del self.s["requirementsChanged"]
        if self.review_passed():
            self.ready()
        else:
            self.check()

    def on_conflict_found(self):
        # A conflict round is the engine's own work. When none starts, `conflict_why` tells why
        # for the step's answer.
        self.by = None
        policy, rounds = self.p["conflicts"], self.s["rounds"]
        if self.s["hold"] and policy != "person":
            return self.conflict_held()
        left = self.conflict_round_left()
        if policy == "redo" and left:
            self.move("working")
            # Counted when its implement run gives a result (`end_round`).
            rounds["conflictRound"] = True
            self.do("replaceChange", reason="The change no longer applies to what it was made on.")
        elif policy == "resolve" and left:
            if self.stop_for_budget():
                return True
            self.move("fixing")
            # The round that resolves the conflict is no automatic fix round: the count of
            # one whose change conflicts stands, since the round published it.
            self.end_round(True)
            # Counted when its fix run gives a result (`end_round`).
            rounds["conflictRound"] = True
            self.run("fix")
        else:
            attention = self.s["attention"] or {}
            if self.state == "ready" and (attention.get("reason"), attention.get("ref")) == (
                "acceptRefused",
                self.version,
            ):
                # A person was told already: reconciling again changes nothing.
                return False
            self.move("ready")
            self.need(
                "acceptRefused", "The change conflicts with what it was made on.", self.version
            )
        return True

    def conflict_held(self):
        """A hold keeps the round that the conflict policy would start back, whatever rounds
        are left, since nothing new starts by itself under a hold: the item waits
        in `checking`, with nothing running, and the policy applies with its count once the
        hold ends (`resume`). In `ready` and `accepting`, it applies when the hold ends, as
        the reconcile after `released` finds the conflict. Whether it did anything."""
        if self.state in CONFLICT_AT_ONCE:
            return False
        running = any(a["kind"] in WORK for a in self.s["pending"])
        if not running:
            # Nothing of an automatic fix round stops: its count stands, as when a conflict
            # round takes over, while a stop of its checks gives it back (`move`).
            self.end_round(True)
        if self.state == "checking" and not running:
            return False
        self.move("checking")
        return True

    def refused_acceptable(self):
        """Keep that the accept of this version was refused while the latest observation said it
        would be accepted: the engine does not try that observation's accept again."""
        observed = self.s["observed"]
        if observed and observed["version"] == self.version and observed.get("acceptable"):
            self.s["refusedAcceptable"] = self.version

    def finished_accept(self, result, action):
        if not result["accepted"] and result["refusal"] != "untrusted":
            self.refused_acceptable()
        if result["accepted"]:
            self.move("accepted")
            self.close("completed")
        elif result["refusal"] == "conflict":
            self.on_conflict_found()
        elif result["refusal"] == "checkFailed":
            # A required check failed at the accept: a fix round, as after the round's own
            # checks, which waits while that failure is the base branch's. Not a recheck: those
            # checks are not the round's.
            rounds = self.s["rounds"]
            rounds["baseFailure"] = result.get("baseFailure") or None
            rounds.pop("recheck", None)
            self.next_fix()
        elif result["refusal"] == "behind":
            # The branch is behind its base: an update brings it up to date without an agent,
            # while `conflictRounds` has one left, counted apart from conflict rounds. Under
            # `person`, or with none left, a person decides.
            limit = self.p["conflictRounds"]
            if self.p["conflicts"] == "person":
                self.move("ready")
                self.need("acceptRefused", result["text"] or "The accept was refused.")
            elif self.update_left():
                self.do("updateChange", changeVersion=self.version)
            else:
                self.move("ready")
                self.need(
                    "acceptRefused", f"Its {limit} automatic updates of the change are used up."
                )
        elif result["refusal"] == "notAccepted":
            self.move("failed")
            self.need("failed", result["text"] or "The accept failed.")
        elif result["refusal"] == "waitingForChecks":
            # Required checks have not passed yet: the item stays and the accept is tried again
            # at the wait's tick. The six hours count from the first refusal on this version.
            since = self.s.get("checksSince")
            if not since or since["version"] != self.version:
                self.s["checksSince"] = {"version": self.version, "at": self.at}
            until = self.later(CHECKS_RETRY)
            wait = self.wait("requiredChecks", until=until)
            self.do("wait", wait=wait["id"], until=until)
        elif result["refusal"] == "untrusted":
            # The host did not try the accept: an edit by someone without write access stopped
            # it, and a writer's vouch ends the attention (`vouched`).
            self.move("ready")
            self.need("untrusted", result["text"] or UNTRUSTED)
        elif result["refusal"] in ("transient", "headMoved", "needsPerson"):
            # A newer version observed first was already checked by the reconcile, which
            # cancelled this accept: what is left waits for a person.
            self.move("ready")
            self.need("acceptRefused", result["text"] or "The accept was refused.")
        else:
            self.move("ready")
            self.need("acceptRefused", result["text"] or "The accept was refused.")

    def finished_replaceChange(self, result, action):
        self.took_change(result)
        self.run("implement")

    def finished_updateChange(self, result, action):
        """An update of the branch ended. In `fixing` it follows a fix run's `setup` stop
        (`setup_update`): the stopped fix runs again on the new version, as the person's when it
        was theirs, counting one update and its first run again. A refused update gives the first
        wait of `retryWaits` and counts no update. Elsewhere a new version goes to its checks, and
        a refusal to a person. A person's round goes on as theirs after the update."""
        fixing = self.state == "fixing"
        if self.s.get("again", {}).get("person"):
            self.by = "person"
        self.forget_again("person")
        if result["change"] is None:
            if fixing:
                # No update ran, so this is the first transient stop, which marks a person's run
                # again.
                self.transient("fix")
                return
            # The version that could not be updated is not tried for an accept again, as one
            # whose accept was refused (`refusal_cleared`): that would leave `checking` for
            # `accepting` in one step.
            self.refused_acceptable()
            self.move("ready")
            self.need(
                "acceptRefused", result["refused"] or "The change could not be brought up to date."
            )
            return
        self.took_change(result)
        self.end_round(True, update=True)
        # The observation may name a later version: take it before the checks or the fix, as for
        # a publish.
        if self.reconcile():
            return
        if fixing:
            self.s.setdefault("again", {})["transient"] = 1
            self.run_again("fix")
        else:
            self.check()
