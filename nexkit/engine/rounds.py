"""Rounds, checks and reviews."""

from __future__ import annotations

from ..protocol.size import HISTORY, MOST, clip, failure_key, signature
from ..protocol.stages import RUNS
from ..schema import filled
from ..textutil import clip as clip_text
from .common import ANSWERED, _closes, _most, _question, newest


class Rounds:
    def next_fix(self):
        """The checks or the review fail: an automatic fix round while one is left.
        A fix round that changed nothing is not run again, since another could only change
        nothing too, unless it carried a change of requirements. The item waits while the base
        branch has the same failure, whether or not a fix round is left, for the item about it
        to close or the base to pass again, since a fix here would only fix that again; its end
        checks the item again and starts no fix round (`on_blockerClosed`). A fix round also
        waits while a hold is on, as nothing new starts by itself (`due`). It is counted when
        it ends (`end_round`)."""
        rounds = self.s["rounds"]
        # The round's checks or review judged it, so its count stands.
        self.end_round(True)
        if self.carry_requirements():
            # The round that carries a change of requirements is a person's, and takes the place
            # of the automatic one.
            return
        if rounds.get("recheck") == self.version:
            if self.conflicted():
                return
            self.move("failed" if self.p["whenRoundsRunOut"] == "failed" else "ready")
            text = "The fix round changed nothing, and the checks or the review still fail."
            self.need("roundsUsedUp", text)
            return
        base = rounds.get("baseFailure")
        if base:
            # The failure is the base branch's, which its own item fixes: the round waits for
            # that, whatever the count, and the wait's end checks the item again instead
            # (`on_blockerClosed`). The checks then look into nothing that repeated.
            self.move("fixing")
            rounds["due"] = True
            rounds.pop("repeated", None)
            self.wait("baseFailure", base)
            return
        if rounds["counted"] < self.p["fixRounds"]:
            self.move("fixing")
            rounds["due"] = True
            if not self.s["hold"]:
                self.issue_fix()
            return
        self.used_up()

    def base_ended(self, ended):
        """The waits `ended` ended. The end of one for the base branch's failure, which its own
        item fixed, does not issue or count the fix round that is due (`on_blockerClosed`): the
        item's checks and review run again on its head instead, after the update that a head
        observed behind its base gets first (`reconcile`). The round was kept back, so it starts
        with the policies the host gives now, as `issue_fix` does. A hold keeps the checks back
        until it is released."""
        if (
            any(wait["for"] == "baseFailure" for wait in ended)
            and self.state == "fixing"
            and self.s["rounds"].get("due")
        ):
            self.s["policies"] = self.kept()
            self.p = self.given
            self.move("checking")

    def issue_fix(self, fresh=False):
        """Issue the automatic fix round that is due, marked `toCount` and counted when it
        ends, while `fixRounds` has one left; otherwise a person decides. `fresh`: the round was
        kept back, so it starts with the policies the host gives now, so a change of `fixRounds`
        while it waited applies."""
        rounds = self.s["rounds"]
        # The round is issued now, so it no longer waits.
        rounds.pop("due", None)
        # An automatic fix round is the engine's own work.
        self.by = None
        if fresh:
            self.s["policies"] = self.kept()
            self.p = self.given
        if rounds["counted"] >= self.p["fixRounds"]:
            self.used_up()
            return
        if self.stop_for_budget():
            return
        rounds["toCount"] = True
        self.run("fix", diagnose=True)

    def used_up(self):
        if self.conflicted():
            return
        self.move("failed" if self.p["whenRoundsRunOut"] == "failed" else "ready")
        self.need("roundsUsedUp", "The checks or the review still fail, and no fix round is left.")

    def round_waits(self, *reasons):
        """Whether the questions of the round that asked wait, for one of `reasons`."""
        attention, round_ = self.s["attention"] or {}, self.s.get("questions")
        return (
            self.state == "awaitingApproval"
            and bool(round_)
            and attention.get("ref") == round_["ref"]
            and attention.get("reason") in reasons
        )

    def finished_implement(self, output, number):
        self.finished_change(output, number, "implement")

    def finished_fix(self, output, number):
        self.finished_change(output, number, "fix")

    def finished_change(self, output, number, stage):
        # Whether the engine's answers started this round, with no person acting since.
        again = "answers" in self.s["asked"]
        self.forget_answers()
        blocked = output["status"] == "blocked"
        found = stage == "implement" and filled(output.get("no_change")) and not self.s["change"]
        if stage == "implement" and (blocked or found) and self.follow_change():
            # A change that came meanwhile plans the item again, whatever this round found.
            return
        if blocked:
            self.blocked(output, number, stage, again)
        elif found:
            self.move("noChange")
            self.close("completed", {"name": "noChange", "ref": number})
        else:
            if stage == "fix":
                self.record_fix(output)
            self.do("publish", stage=stage)

    def record_fix(self, output):
        """Keep the fix round that the agent's result ends, for the prompts of the rounds
        after it: its number, who started it, its note and the agent's summary and cause. Its
        checks add what still failed (`finished_runChecks`). The latest five are kept."""
        rounds = self.s["rounds"]
        # The agent's result ends the round's record, which moves into `fixes`.
        record = rounds.pop("fixRound", None) or {"auto": True, "diagnosis": False, "note": ""}
        fixes = rounds.get("fixes") or []
        fixes.append(
            {
                "round": max(rounds["started"], newest(rounds) + 1),
                **record,
                "summary": clip_text(output.get("summary"), HISTORY["summary"]),
                "cause": clip_text(output.get("cause"), HISTORY["cause"]),
            }
        )
        rounds["fixes"] = fixes[-MOST["fixes"] :]

    def blocked(self, output, number, stage, again):
        """A round that stopped as blocked: one whose change needs paths only a person changes
        waits for that person, whatever it asks; one that asks waits for answers, which the
        engine may give (`answer_round`); one that neither asks nor needs such paths fails."""
        conflicts = [
            {
                **item,
                "question": f"`{clip(item['location'], 'location')}`: {item['question']}",
            }
            for item in output.get("open_conflicts", [])
        ]
        named = [*output.get("questions", []), *conflicts]
        # A question with no text asks nothing.
        asked = [_question(item) for item in named if str(item["question"]).strip()]
        asked = asked[: MOST["questions"]]
        if not asked and not output.get("protected"):
            self.move("failed")
            self.need("blocked", filled(output.get("blocker")) or "The agent was blocked.")
            return
        self.move("awaitingApproval")
        # The round's finding that no change is needed counts only with an implement round's
        # recommendation to close the item.
        found = stage == "implement" and bool(filled(output.get("no_change")))
        self.s["questions"] = {"ref": number, "stage": stage, "items": asked, "noChange": found}
        if output.get("protected"):
            self.need(
                "handMadeChange", "The change needs paths that only a person changes.", number
            )
        else:
            self.answer_round(again)

    def answer_round(self, again):
        """Answer a blocked round's questions with their recommended options, with automatic
        approval when the `answers` policy lets the engine and every question has one, at most
        once in a row, as `answer_or_ask` does for a plan: an implement
        round that found no change is needed and recommends only closing the item ends it, unless
        a change exists, which a person then closes; a
        recommended option that only closes the item is a person's to pick; one that changes
        the item's scope plans it again, which on an item with a change a person decides, as
        the change was made for the scope it had; and the others start the round that asked
        again."""
        self.by = None
        round_ = self.s["questions"]
        ref, asked = round_["ref"], round_["items"]
        answers = self.p["planApproval"] == "autoWhenClean" and self.p["answers"] == "recommended"
        if not answers or not all(item["recommended"] for item in asked):
            self.need("question", "The round has questions for a person.", ref)
        elif again:
            self.need("askedAgain", "The round asks again after the engine's answers.", ref)
        elif len(asked) == 1 and _closes(asked[0]) and round_["noChange"] and not self.s["change"]:
            self.move("noChange")
            self.close("completed", {"name": "noChange", "ref": ref})
        elif any(_closes(item) for item in asked):
            self.need("closeRecommended", "A recommended answer only closes the work item.", ref)
        elif any(item["recommended"] in item.get("replans", []) for item in asked):
            if self.s["change"]:
                text = "A recommended answer changes the scope of an item that has a change."
                self.need("replanRecommended", text, ref)
                return
            self.s["asked"] += list(ANSWERED)
            self.do("show", what="answers", text={"name": "answers", "ref": ref})
            self.start_plan()
        else:
            # The round that asked runs again, on the change it ran on.
            self.s["asked"].append("answers")
            self.do("show", what="answers", text={"name": "answers", "ref": ref})
            stage = round_["stage"]
            self.move(RUNS[stage])
            self.run(stage)

    def finished_review(self, output, number):
        rounds = self.s["rounds"]
        # The round's review ended, so its count stands.
        self.end_round(True)
        self.keep_review(output)
        if self.review_only:
            # A person's own change is only checked and reviewed: it waits for its next request.
            self.move("ready")
            self.do("show", what="review", text={"name": "review", "ref": number})
            self.wait("start")
            return
        criteria = [item["status"] for item in output["criteria"]]
        checklist = [item["answer"] for item in output.get("checklist", [])]
        # Past MOST, what a decision reads first: an unmet or unverifiable criterion and an
        # item not met are kept, and the blocking findings come before the others.
        rounds["criteria"] = _most(criteria, "criteria", ("unmet", "unverifiable"))
        rounds["checklist"] = _most(checklist, "checklist", ("not_met",))
        findings = sorted(output["findings"], key=lambda item: item["severity"] != "blocking")
        rounds["findings"] = [
            {"severity": item["severity"], "text": clip(item["body"], "finding")}
            for item in findings[: MOST["findings"]]
        ]
        # The verdict and the criteria decide: a blocking finding of a review that approves goes
        # to the next fix round only if one runs.
        if (
            output["verdict"] == "request_changes"
            or "unmet" in rounds["criteria"]
            or rounds["signatures"]
        ):
            self.next_fix()
        else:
            self.ready()

    def keep_review(self, output):
        """Keep the review as the last one, for the prompts of the next review and fix
        rounds: its findings and the previous findings it marked still open, with severity,
        location and body. All of them are kept up to the most, else the blocking ones first,
        each group in the reviewer's order. A previous finding has no location, so it is general."""
        rounds = self.s["rounds"]
        found = [
            *output["findings"],
            *(
                {"severity": item["severity"], "location": "", "body": item["finding"]}
                for item in output.get("previous_findings") or []
                if item.get("resolution") == "unresolved"
            ),
        ]
        kept = found
        if len(found) > MOST["findings"]:
            kept = sorted(found, key=lambda item: item["severity"] != "blocking")
            kept = kept[: MOST["findings"]]
        rounds["lastReview"] = {
            "round": max(rounds["started"], newest(rounds), 1),
            "version": self.version,
            "verdict": output["verdict"],
            "findings": [
                {
                    "severity": item["severity"],
                    "location": clip(item["location"], "location"),
                    "body": clip_text(item["body"], HISTORY["body"]),
                }
                for item in kept
            ],
        }
        if len(found) > len(kept):
            rounds["lastReview"]["leftOut"] = len(found) - len(kept)

    def finished_publish(self, result, action):
        if result["change"] is None:
            if action["stage"] == "implement" and self.follow_change():
                return
            reason = self.failure_reason()
            self.move("failed")
            self.need(reason, result["refused"] or "The change could not be published.")
            return
        before = self.version
        self.took_change(result)
        carried = (
            action["stage"] in ("implement", "fix")
            and bool(action.get("by"))
            # Only a round started for a person shows the change, so only it carries it on.
            and self.requirements_carried()
        )
        # A fix round that left the change as it was found the cause outside it: its checks
        # and review run again on the same version, and what still fails is a person's. Not
        # a round that carried a change: it found that the branch already does what the change
        # asks, and a failing review names findings that another round can fix.
        rounds = self.s["rounds"]
        rounds.pop("recheck", None)
        if action["stage"] == "fix" and self.version == before and not carried:
            rounds["recheck"] = self.version
        # The checks of the version a fix round published compare with the checks before it.
        rounds.pop("fixed", None)
        if action["stage"] == "fix":
            rounds["fixed"] = self.version
        # The observation may name a later version: take it before the checks, so that a
        # conflict on it follows the policy once.
        if not self.reconcile():
            self.check()
        if not any(item["kind"] == "runChecks" for item in self.s["pending"]):
            # The change conflicts, so its checks do not run: the checks after the next round
            # have none of this round's to compare with.
            for key in ("failing", "repeated", "fixed"):
                rounds.pop(key, None)

    def requirements_carried(self):
        """The round that started after a change of requirements published its result, whether or
        not it changed the version: the change is carried on. A change that came after the round
        started waits for the next one. Returns whether a change was carried."""
        record = self.s.get("requirementsChanged")
        if not record or "carrying" not in record:
            return False
        if "next" in record:
            self.s["requirementsChanged"] = {"since": record["next"]}
        else:
            del self.s["requirementsChanged"]
        return True

    def check(self):
        if self.conflicted():
            return
        self.move("checking")
        self.do("runChecks", changeVersion=self.version)

    def finished_runChecks(self, result, action):
        failing = [
            check for check in result["checks"] if not check["passed"] and not check["skipped"]
        ]
        self.s["rounds"]["signatures"] = [
            signature(check["signature"] or check["name"]) for check in failing
        ][: MOST["signatures"]]
        # The item about a failure the base branch has, which every failing check matches.
        self.s["rounds"]["baseFailure"] = (result.get("baseFailure") or None) if failing else None
        self.fixed_checks(failing)
        self.repeats(failing)
        if self.review_only or not failing:
            self.review()
        elif self.p["reviewAfterFailingChecks"] == "always":
            self.review()
        else:
            self.next_fix()

    def fixed_checks(self, failing):
        """The checks of the version a fix round published add to its record the checks that
        still failed, each with its failure signature: none when every check passed."""
        rounds = self.s["rounds"]
        if rounds.get("fixed") != self.version or not rounds.get("fixes"):
            return
        found = {
            check["name"]: clip_text(check["signature"], HISTORY["signature"]) for check in failing
        }
        rounds["fixes"][-1]["failing"] = [
            {"name": clip(name, "check"), "signature": text} for name, text in found.items()
        ][: MOST["fixFailing"]]

    def repeats(self, failing):
        """Keep the failing checks, each by the digest of its name and signature, and, for the
        checks of a fix round, which of them failed with the same signature before it: the
        next automatic fix round diagnoses those first. Checks that follow no fix round keep
        the checks that were repeated and fail with the same signature again, as the checks of
        a review that ran again do. A check that fails twice in one result counts by its last
        failing result."""
        rounds = self.s["rounds"]
        before = set(rounds.pop("failing", []))
        kept = set(rounds.get("repeated") or [])
        now = {check["name"]: check["signature"] or check["name"] for check in failing}
        now = {name: failure_key(name, text) for name, text in now.items()}
        after_fix = rounds.pop("fixed", None) == self.version
        clipped = {name: clip(name, "check") for name in now}
        repeated = [
            clipped[name]
            for name, key in now.items()
            if key in before and (after_fix or clipped[name] in kept)
        ]
        # These checks judge afresh which failures repeated.
        rounds.pop("repeated", None)
        if now:
            rounds["failing"] = list(now.values())[: MOST["failing"]]
        if repeated:
            rounds["repeated"] = repeated[: MOST["repeated"]]

    def review(self):
        self.move("reviewing")
        self.run("review")
