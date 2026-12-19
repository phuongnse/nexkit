"""Mutation check of the engine: break one rule in a copy of the tree, and see the conformance
suite or the walker report it. A check that reports nothing for a broken rule does not check that
rule. It needs no other checkout.

usage: python3 tests/mutants.py [--walks N] [--jobs J] [NAME ...]

Each mutant replaces one piece of code under `nexkit/engine/` or `nexkit/protocol/`, which must
occur exactly once. For each, it plays the conformance suite (`tests.test_conformance` and
`tests.test_sweep`) and `tests/walk.py` on the copy, prints what each saw, and exits 1 when
neither saw the mutant. A change to an engine rule adds mutants of its rules here. It takes a
few minutes, so no CI job runs it.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MACHINE = "nexkit/engine/machine.py"
PLUMBING = "nexkit/engine/plumbing.py"
EVENTS = "nexkit/engine/events.py"
PLANS = "nexkit/engine/plans.py"
ROUNDS = "nexkit/engine/rounds.py"
ACCEPTS = "nexkit/engine/accepts.py"
COMMON = "nexkit/engine/common.py"
AGAIN_RULES = "nexkit/engine/again.py"
SIZE = "nexkit/protocol/size.py"
SWEEP = "nexkit/engine/sweep.py"
FOLDERS = ("nexkit/engine/", "nexkit/protocol/")
SUITE = ["tests.test_conformance", "tests.test_sweep"]

MUTANTS = {
    # The end of a wait for the base branch's failure issues the due fix round again, which
    # counts when it ends, instead of checking the item (`base-end`). The conformance suite and
    # the walker see it.
    "base-failure-end-issues-the-fix-round": {
        "path": ROUNDS,
        "old": """any(wait["for"] == "baseFailure" for wait in ended)""",
        "new": """False""",
    },
    # A base failure waits only while a fix round is left, so with none left it asks a person to
    # fix the base branch's failure (`base-end`). The conformance suite sees it.
    "base-failure-needs-a-person-when-no-round-is-left": {
        "path": ROUNDS,
        "old": """        if base:
            # The failure""",
        "new": """        if base and rounds["counted"] < self.p["fixRounds"]:
            # The failure""",
    },
    # A fix round that carried a change and published the version it found sets a recheck, so a
    # failing review waits for a person instead of starting an automatic round
    # (`carried-recheck`). The conformance suite and the walker see it.
    "carried-round-sets-recheck": {
        "path": ROUNDS,
        "old": """self.version == before and not carried:""",
        "new": """self.version == before:""",
    },
    # An automatic fix round marks a waiting change of requirements as carrying, though its note
    # does not show the change, so a person's round never carries it (`carrying`). The walker
    # sees it.
    "automatic-round-carries-the-change": {
        "path": PLUMBING,
        "old": """ and not again and record and by is not None:""",
        "new": """ and not again and record:""",
    },
    # A change that comes before the carrying round begins is kept for a second round, whose note
    # shows it again (`carrying`). The conformance suite and the walker see it.
    "change-before-the-round-begins-starts-a-second-round": {
        "path": EVENTS,
        "old": """ and "next" not in record and not self.round_unstarted():""",
        "new": """ and "next" not in record:""",
    },
    # A fix round whose comments ask for no change keeps the change it carried, so the item waits
    # for a person with nothing to carry (`no-change-asked`). The conformance suite and the walker
    # see it.
    "no-change-keeps-carried-change": {
        "path": ACCEPTS,
        "old": """        else:
            del self.s["requirementsChanged"]
        if self.review_passed():
            self.ready()
""",
        "new": """        else:
            pass
        if self.review_passed():
            self.ready()
""",
    },
    # A fix round whose comments ask for no change drops the later change that came meanwhile too
    # (`no-change-asked`). The conformance suite and the walker see it.
    "no-change-drops-next-change": {
        "path": ACCEPTS,
        "old": """        if "next" in record:
            self.s["requirementsChanged"] = {"since": record["next"]}
        else:
            del self.s["requirementsChanged"]
        if self.review_passed():""",
        "new": """        del self.s["requirementsChanged"]
        if self.review_passed():""",
    },
    # A fix round whose comments ask for no change keeps its automatic count
    # (`no-change-asked`). The walker sees it.
    "no-change-keeps-the-count": {
        "path": ACCEPTS,
        "old": """        rounds.pop("fixRound", None)
        # Before any `move`, which drops `automatic` and keeps the count.
        self.give_back(action)
        if "next" in record:""",
        "new": """        rounds.pop("fixRound", None)
        if "next" in record:""",
    },
    # The stored plan of a split item, taken again, is decided afresh and files its parts again
    # (`no-change-asked`). The conformance suite and the walker see it.
    "stored-plan-files-its-parts-again": {
        "path": PLANS,
        "old": """        if self.s["parts"] and output is None:
            self.back_to_parts()
            return
""",
        "new": "",
    },
    # A review that waits to run again refuses a person's fix or review request, as the wait of a
    # plan or implement run did not. The four conformance cases of a review's replaced wait and the
    # walker see it.
    "review-wait-not-replaced-by-a-request": {
        "path": EVENTS,
        "old": """ or self.waits_to_run_again(("reviewing",))""",
        "new": "",
    },
    # A go whose run has begun (`actionStarted`) stays, so a person's comment cannot cancel it.
    # The conformance suite and the walker see it.
    "comment-cancels-a-started-go": {
        "path": EVENTS,
        "old": """                and not action.get("started")
""",
        "new": "",
    },
    # A plan run leaves the change that waited in place, so the field stands after a plan runs
    # (`waiting`). The conformance suite and the walker see it.
    "plan-run-keeps-waiting-change": {
        "path": PLUMBING,
        "old": """        if stage == "plan":
            # The plan run reads the item as it is now, so it holds the change that waited.
            self.s.pop("waitingChange", None)
""",
        "new": "",
    },
    # A later change moves the time of the first. The conformance suite and the walker see it.
    "later-change-moves-since": {
        "path": EVENTS,
        "old": """        if "waitingChange" in self.s:
            return False
""",
        "new": "",
    },
    # A plan result that arrives while a change waits is acted on, so the outdated plan is approved
    # (`waiting`). The conformance suite and the walker see it.
    "plan-result-ignores-waiting-change": {
        "path": PLANS,
        "old": "        if self.change_waits():\n",
        "new": "        if False:\n",
    },
    # A change that would plan an item during a hold plans it, instead of waiting for the release
    # (`waiting`). The conformance suite and the walker see it.
    "hold-plans-instead-of-recording": {
        "path": EVENTS,
        "old": """        if self.s["hold"]:
            return self.hold_change()
        self.start_plan()
""",
        "new": """        self.start_plan()
""",
    },
    # The end of a hold resumes an item whose change waited, with no plan. The conformance suite
    # and the walker see it.
    "release-ignores-waiting-change": {
        "path": EVENTS,
        "old": "        if not self.plan_on_release() and not (",
        "new": "        if True and not (",
    },
    # An implement round that fails with an error ends as before, while a change waits. The
    # conformance suite sees it.
    "implement-error-ignores-waiting-change": {
        "path": AGAIN_RULES,
        "old": """            if stage == "implement" and self.follow_change():
                return
""",
        "new": "",
    },
    # A fix round held back, or waiting for the base branch, starts only while `fixRounds`
    # allows it. The conformance suite and the walker see it.
    "held-round-ignores-fixRounds": {
        "path": ROUNDS,
        "old": """        if rounds["counted"] >= self.p["fixRounds"]:
            self.used_up()
            return
        if self.stop_for_budget():""",
        "new": """        if self.stop_for_budget():""",
    },
    # A round whose checks or review judged it stays marked `toCount` and is never counted, so a
    # later stop could end it as one that did not run. The conformance suite and the walker
    # see it.
    "judged-round-keeps-automatic": {
        "path": ROUNDS,
        "old": """        rounds = self.s["rounds"]
        # The round's checks or review judged it, so its count stands.
        self.end_round(True)
""",
        "new": """        rounds = self.s["rounds"]
""",
    },
    # A person's push after a fix round published keeps that round's count. The conformance
    # suite sees it.
    "push-gives-back-a-published-round": {
        "path": ACCEPTS,
        "old": """            if self.state not in ("working", "fixing"):
""",
        "new": """            if False:
""",
    },
    # Only a stored `automatic` fix round that stopped gives its count back, not any stopped
    # work: with a count of any round, it takes one off for a round that did not run. The
    # conformance suite and the walker see it.
    "give-back-any": {
        "path": PLUMBING,
        "old": """        if rounds.pop("automatic", None) and not ran:""",
        "new": """        if (rounds.pop("automatic", None) or rounds["counted"]) and not ran:""",
    },
    # Checks compare with the round before only when a fix round came between them. The
    # conformance suite and the walker see it.
    "compare-without-a-fix-round": {
        "path": ROUNDS,
        "old": """after_fix = rounds.pop("fixed", None) == self.version""",
        "new": """rounds.pop("fixed", None); after_fix = True""",
    },
    # Checks that follow no fix round drop every repeated check, so a review that ran again and
    # failed its checks diagnoses nothing. The conformance suite and the walker see it.
    "checks-after-no-fix-round-drop-repeated-checks": {
        "path": ROUNDS,
        "old": """            if key in before and (after_fix or clipped[name] in kept)""",
        "new": """            if key in before and after_fix""",
    },
    # A review that runs again runs its review at once, so the round is decided on the paused
    # round's checks (`usage-limit`, `retry`, `lost`). The conformance suite and the walker see it.
    "a-review-that-runs-again-skips-its-checks": {
        "path": AGAIN_RULES,
        "old": """        if stage == "review" and not self.s.get("again", {}).get("lost"):""",
        "new": """        if False:""",
    },
    # A review restarted after a lost run asks for its checks again, which clear the count of
    # losses, so a review whose run is always lost never reaches a person (`lost`). The
    # conformance suite and the walker see it.
    "a-lost-review-asks-for-its-checks-again": {
        "path": AGAIN_RULES,
        "old": """        if stage == "review" and not self.s.get("again", {}).get("lost"):""",
        "new": """        if stage == "review":""",
    },
    # Only an automatic fix round diagnoses what repeated; a person's and a conflict round do
    # not. The conformance suite and the walker see it.
    "every-fix-round-diagnoses": {
        "path": PLUMBING,
        "old": """fields = {"diagnose": repeated[:DIAGNOSES] if diagnose else []}""",
        "new": """fields = {"diagnose": repeated[:DIAGNOSES]}""",
    },
    # A hold keeps a conflict round back until the hold ends. The conformance suite and the
    # walker see it.
    "hold-ignored-on-conflict": {
        "path": ACCEPTS,
        "old": """        if self.s["hold"] and policy != "person":
            return self.conflict_held()
""",
        "new": "",
    },
    # Each of the following came from an independent review.
    # A stopped fix round that a state stored before version 7 marks `automatic` gives its count
    # back. The engine never sets `automatic` now, so only the conformance cases that seed it see
    # it, and the walker does not.
    "no-give-back": {
        "path": PLUMBING,
        "old": """if rounds.pop("automatic", None) and not ran:""",
        "new": """if rounds.pop("automatic", None) and False:""",
    },
    # A round marked `toCount` that ran is not counted. The conformance suite sees it.
    "to-count-never-counts": {
        "path": PLUMBING,
        "old": """if rounds.pop("toCount", None) and ran:""",
        "new": """if rounds.pop("toCount", None) and False:""",
    },
    # A round marked `toCount` that never ran is counted. The conformance suite sees it.
    "lost-to-count-counts": {
        "path": PLUMBING,
        "old": """if rounds.pop("toCount", None) and ran:""",
        "new": """if rounds.pop("toCount", None) and True:""",
    },
    # A fix round is counted when its run is issued, as before version 7. The `counts` rule of
    # the walker and the conformance suite see it.
    "issue-fix-counts-at-start": {
        "path": ROUNDS,
        "old": """        rounds["toCount"] = True
        self.run("fix", diagnose=True)""",
        "new": """        rounds["counted"] += 1
        rounds["toCount"] = True
        self.run("fix", diagnose=True)""",
    },
    # A fix round that is issued is not marked, so it is never counted when it ends. The
    # conformance suite and the walker see it.
    "issue-fix-marks-nothing": {
        "path": ROUNDS,
        "old": """        rounds["toCount"] = True
        self.run("fix", diagnose=True)""",
        "new": """        self.run("fix", diagnose=True)""",
    },
    # A round marked `toCount` is no automatic round: it diagnoses nothing when it restarts.
    "automatic-round-ignores-to-count": {
        "path": PLUMBING,
        "old": """return bool(rounds.get("toCount") or rounds.get("automatic"))""",
        "new": """return bool(rounds.get("automatic"))""",
    },
    # A round lost until `outage` keeps its count. The conformance suite and the walker see it.
    "lost-outage-keeps-the-count": {
        "path": AGAIN_RULES,
        "old": """        if count >= (min(1, len(waits)) if once else len(waits)):
            self.give_back(action)
""",
        "new": """        if count >= (min(1, len(waits)) if once else len(waits)):
""",
    },
    # An action lost with no restart (`outage`) keeps the round's count. The conformance suite
    # and the walker see it.
    "lost-for-good-keeps-the-count": {
        "path": AGAIN_RULES,
        "old": """            # Lost for good, so never judged: it is not counted.
            self.give_back(action)
""",
        "new": "",
    },
    # A round that stopped on transient errors after its last wait keeps its count. The
    # conformance suite and the walker see it.
    "transient-last-keeps-the-count": {
        "path": AGAIN_RULES,
        "old": """            if stage in ("implement", "fix", "review"):
                self.end_round(False)
            self.move("failed")
            self.need(
                reason,""",
        "new": """            self.move("failed")
            self.need(
                reason,""",
    },
    # A round at a usage limit with no reset keeps its count. The conformance suite and the
    # walker see it.
    "limit-no-reset-keeps-the-count": {
        "path": AGAIN_RULES,
        "old": """            if stage in ("implement", "fix", "review"):
                self.end_round(False)
            self.move("failed")
            self.need("failed", limit""",
        "new": """            self.move("failed")
            self.need("failed", limit""",
    },
    # A conflict round is counted when it starts, as before. The conformance suite and the
    # walker (`counts`) see it.
    "conflict-round-counts-at-start": {
        "path": ACCEPTS,
        "old": """        if policy == "redo" and left:
            self.move("working")""",
        "new": """        if policy == "redo" and left:
            rounds["conflicts"] += 1
            self.move("working")""",
    },
    # A conflict round is never counted: its agent's result ends the marker with no count. The
    # conformance suite sees it.
    "conflict-round-never-counts": {
        "path": PLUMBING,
        "old": """if rounds.pop("conflictRound", None) and ran:""",
        "new": """if rounds.pop("conflictRound", None) and False:""",
    },
    # A conflict round that did not run is counted too, as a lost one used to be. The
    # conformance suite and the walker (`counts`) see it.
    "lost-conflict-round-counts": {
        "path": PLUMBING,
        "old": """if rounds.pop("conflictRound", None) and ran:""",
        "new": """if rounds.pop("conflictRound", None) and True:""",
    },
    # The engine's cancel of a round under `redo` (its implement run, or its replace) ends it
    # as if it ran. The conformance suite sees it, and the walker (`counts`) now and then.
    "give-back-ignores-a-redo-round": {
        "path": PLUMBING,
        "old": """        work = action["kind"] in ("runChecks", "publish", "replaceChange") or (
            action["kind"] == "runAgent" and action["stage"] in ("implement", "fix", "review")
        )
""",
        "new": """        work = action["kind"] in ("runChecks", "publish") or (
            action["kind"] == "runAgent" and action["stage"] in ("fix", "review")
        )
""",
    },
    # A move that finds a conflict round still marked counts it, as a round that ran. The
    # conformance suite sees it (a person's push or the host's stop while it waits to run again).
    "moved-conflict-round-counts": {
        "path": PLUMBING,
        "old": """                if "conflictRound" in self.s["rounds"]:
                    self.end_round(False)""",
        "new": """                if "conflictRound" in self.s["rounds"]:
                    self.end_round(True)""",
    },
    # A person's fix or review request counts the conflict round that waits to run again. The
    # conformance suite sees it.
    "request-counts-a-waiting-conflict-round": {
        "path": EVENTS,
        "old": """        waits = rounds.get("toCount") or rounds.get("conflictRound")""",
        "new": """        waits = rounds.get("toCount")""",
    },
    # A go counts the conflict round that waits to run again, which it replaces. The
    # conformance suite sees it.
    "go-counts-a-waiting-conflict-round": {
        "path": EVENTS,
        "old": """            self.end_round(not again)
            self.start_change()""",
        "new": """            self.end_round(True)
            self.start_change()""",
    },
    # A plan counts the conflict round that waits to run again, which it replaces. The
    # conformance suite sees it.
    "plan-counts-a-waiting-conflict-round": {
        "path": EVENTS,
        "old": """            self.end_round(not self.waits_to_run_again())
            self.start_plan()""",
        "new": """            self.end_round(True)
            self.start_plan()""",
    },
    # An automatic fix round that ends as `upToDate` gives its count back. The conformance suite
    # and the walker see it.
    "up-to-date-keeps-the-count": {
        "path": ACCEPTS,
        "old": """        self.give_back(action)
        rounds.pop("fixRound", None)
""",
        "new": """        rounds.pop("fixRound", None)
""",
    },
    # Cancelling the wait of a round that waits to run again, after a transient stop or at a
    # limit, ends the round as one that ran. The conformance suite and the walker see it.
    "cancelled-wait-counts-its-round": {
        "path": PLUMBING,
        "old": """            action["kind"] == "wait"
            and self.state in ROUND
""",
        "new": """            False
            and self.state in ROUND
""",
    },
    # A conflict round starts only while fewer than `conflictRounds` have run. The conformance
    # suite and the walker see it.
    "conflict-rounds-plus-one": {
        "path": ACCEPTS,
        "old": """return self.s["rounds"]["conflicts"] < self.p["conflictRounds"]""",
        "new": """return self.s["rounds"]["conflicts"] <= self.p["conflictRounds"]""",
    },
    # A conflict at the merge under `resolve` or `redo` starts a conflict round, not a wait for
    # a person. The conformance suite and the walker see it.
    "conflict-at-the-accept-always-a-person": {
        "path": ACCEPTS,
        "old": """        elif result["refusal"] == "conflict":
            self.on_conflict_found()
""",
        "new": """        elif result["refusal"] == "conflict":
            self.move("ready")
            self.need("acceptRefused", result["text"] or "The accept was refused.")
""",
    },
    # An update is counted apart from the conflict rounds. The conformance suite and the walker
    # see it.
    "updates-counted-as-conflict-rounds": {
        "path": PLUMBING,
        "old": """                rounds["updates"] = rounds.get("updates", 0) + 1
""",
        "new": """                rounds["conflicts"] += 1
""",
    },
    # A branch behind its base is exempt from the six hours of a merge that waits for required
    # checks, so it keeps being tried. The conformance suite sees it.
    "behind-exception-to-the-six-hours-dropped": {
        "path": EVENTS,
        "old": """if checks and self.checks_waited() and not self.behind_exempt():""",
        "new": """if checks and self.checks_waited():""",
    },
    # Under `person`, a branch behind its base waits for a person, not an update. The
    # conformance suite and the walker see it.
    "person-updates-a-branch-behind": {
        "path": ACCEPTS,
        "old": """            if self.p["conflicts"] == "person":
                self.move("ready")
                self.need("acceptRefused", result["text"] or "The accept was refused.")
            elif self.update_left():""",
        "new": """            if self.update_left():""",
    },
    # An automatic fix request starts as an automatic round: marked `toCount` and diagnosed. The
    # conformance suite and the walker see it.
    "automatic-request-counts-nothing": {
        "path": EVENTS,
        "old": """            if event.get("automatic"):""",
        "new": """            if False:""",
    },
    # A judged round's next fix round waits under a hold. The conformance suite and the walker
    # see it.
    "hold-ignored-on-fix": {
        "path": ROUNDS,
        "old": """            if not self.s["hold"]:
                self.issue_fix()""",
        "new": """            if True:
                self.issue_fix()""",
    },
    # A diagnosis round includes the first check that repeated. The conformance suite sees it.
    "diagnosis-skips-the-first": {
        "path": PLUMBING,
        "old": """fields = {"diagnose": repeated[:DIAGNOSES] if diagnose else []}""",
        "new": """fields = {"diagnose": repeated[1:DIAGNOSES] if diagnose else []}""",
    },
    # A failed check's key includes the text of its failure, not only its name. The conformance
    # suite sees it.
    "failure-key-name-only": {
        "path": SIZE,
        "old": """found = f"{name}\\n{text}".encode("utf-8", "surrogatepass")""",
        "new": """found = f"{name}".encode("utf-8", "surrogatepass")""",
    },
    # The wait for required checks ends after six hours. The conformance suite and the walker
    # see it.
    "required-checks-never-end": {
        "path": PLUMBING,
        "old": """return (self.moment - began).total_seconds() > CHECKS_END""",
        "new": """return False""",
    },
    # The wait ends only once more than six hours have passed. The conformance suite and the
    # walker see it.
    "required-checks-end-at-six-hours": {
        "path": PLUMBING,
        "old": """.total_seconds() > CHECKS_END""",
        "new": """.total_seconds() >= CHECKS_END""",
    },
    # Only the first refusal on a version starts the six hours. The conformance suite and the
    # walker see it.
    "required-checks-start-again-at-each-refusal": {
        "path": ACCEPTS,
        "old": """            if not since or since["version"] != self.version:
                self.s["checksSince"]""",
        "new": """            if True:
                self.s["checksSince"]""",
    },
    # The start ends when the item leaves `accepting`, so a new version starts the six hours
    # afresh. Only the walker sees it.
    "required-checks-start-kept-across-a-new-version": {
        "path": COMMON,
        "old": """    ("checksSince",): (("accepting",), None),""",
        "new": """    ("checksSince",): (None, None),""",
    },
    # A new run starts the count of runs after a transient stop afresh. Only the walker sees it.
    "transient-count-never-resets": {
        "path": PLUMBING,
        "old": """            self.forget_retries()
        self.s["rounds"]["started"]""",
        "new": """            pass
        self.s["rounds"]["started"]""",
    },
    # Every wait of `retryWaits` is used before the item waits for a person. The conformance
    # suite and the walker see it.
    "transient-one-wait-short": {
        "path": AGAIN_RULES,
        "old": """        if count >= len(waits):""",
        "new": """        if count >= len(waits) - 1:""",
    },
    # A hold does not keep back a run paused at a time or a usage limit: it runs again at its
    # tick. The conformance suite and the walker see it.
    "tick-under-hold-waits": {
        "path": EVENTS,
        "old": """        self.resume(hold=not paused)""",
        "new": """        self.resume()""",
    },
    # A run again after a transient stop does not count as a new round. The conformance suite
    # and the walker see it.
    "transient-run-again-counts": {
        "path": AGAIN_RULES,
        "old": """        return self.run(stage, again=True, diagnose=automatic)""",
        "new": """        return self.run(stage, again=False, diagnose=automatic)""",
    },
    # A merge refused because the head moved waits for a person, not a new accept. The
    # conformance suite and the walker see it.
    "head-moved-tries-again": {
        "path": ACCEPTS,
        "old": """        elif result["refusal"] in ("transient", "headMoved", "needsPerson"):""",
        "new": """        elif result["refusal"] == "headMoved":
            self.do("accept", changeVersion=self.version, by="engine")
        elif result["refusal"] in ("transient", "needsPerson"):""",
    },
    # A refusal after the base branch kept moving needs a person, not a wait for the required
    # checks. The conformance suite and the walker see it.
    "transient-waits-for-checks": {
        "path": ACCEPTS,
        "old": """        elif result["refusal"] == "waitingForChecks":""",
        "new": """        elif result["refusal"] in ("waitingForChecks", "transient"):""",
    },
    # A refusal only a person clears waits for that person, not a failed item. The conformance
    # suite and the walker see it.
    "needs-person-fails": {
        "path": ACCEPTS,
        "old": """        elif result["refusal"] == "notAccepted":""",
        "new": """        elif result["refusal"] in ("notAccepted", "needsPerson"):""",
    },
    # The count of lost work starts afresh when work finishes, so a later loss gets its waits
    # again. The conformance suite and the walker see it.
    "lost-count-never-resets": {
        "path": EVENTS,
        "old": """                self.forget_lost(person=action["kind"] != "updateChange")
        # The round of a person's work""",
        "new": """                pass
        # The round of a person's work""",
    },
    # A hold keeps back the restart of lost work at its tick. The conformance suite sees it.
    "lost-restart-ignores-hold": {
        "path": EVENTS,
        "old": """            and not restart
""",
        "new": "",
    },
    # A lost run whose agent ran starts once more, not as often as the waits allow. The
    # conformance suite sees it.
    "lost-once-ignored": {
        "path": AGAIN_RULES,
        "old": """        if count >= (min(1, len(waits)) if once else len(waits)):""",
        "new": """        if count >= len(waits):""",
    },
    # A person's lost work waits for a person, not a new start, unless the host says
    # `startAgain`. The conformance suite and the walker see it.
    "lost-person-restarts": {
        "path": AGAIN_RULES,
        "old": """        return self.runs_here(action) and not waits""",
        "new": """        return self.runs_here(action)""",
    },
    # A host's `startAgain` changes nothing: a person's lost work waits for a person. The
    # conformance suite and the walker see it.
    "lost-person-start-again-ignored": {
        "path": AGAIN_RULES,
        "old": """ and not event.get("startAgain")""",
        "new": "",
    },
    # A person's work that starts again after `startAgain` runs as the engine's, not theirs.
    # The conformance suite and the walker see it.
    "lost-person-restart-not-theirs": {
        "path": AGAIN_RULES,
        "old": """        if action.get("by") == "person":
            # The host asked for it to start again: it is still the person's, so it runs as theirs.
            again["person"] = True
""",
        "new": "",
    },
    # Lost work that a limit stopped waits for its reset, counting no loss, not as lost work
    # does. The conformance suite and the walker see it.
    "lost-limit-ignored": {
        "path": AGAIN_RULES,
        "old": """        elif (
            event.get("limit")
            and action["kind"] in ("runAgent", "runChecks")
            and self.runs_here(action)
        ):""",
        "new": """        elif False:""",
    },
    # Lost work waits for the next wait, not the last. The conformance suite sees it.
    "lost-waits-shifted": {
        "path": AGAIN_RULES,
        "old": """        if waits[count] == 0:
            self.resume()
            return
        until = self.later(waits[count] * 60)""",
        "new": """        if waits[count] == 0:
            self.resume()
            return
        until = self.later(waits[-1] * 60)""",
    },
    # A transient stop waits for the next wait, not the last. The conformance suite and the
    # walker see it.
    "transient-waits-shifted": {
        "path": AGAIN_RULES,
        "old": """            self.run_again(stage)
            return
        until = self.later(waits[count] * 60)""",
        "new": """            self.run_again(stage)
            return
        until = self.later(waits[-1] * 60)""",
    },
    # A fraction of a second of an event's time reaches the state. The conformance suite sees it.
    "times-keep-their-fraction": {
        "path": MACHINE,
        "old": """    work.at = write_time(moment)""",
        "new": """    work.at = event["at"]""",
    },
    # A split parent ends only as `parentEnd` says. The conformance suite and the walker see it.
    "parent-end-ignores-the-policy": {
        "path": PLANS,
        "old": """        elif self.p["parentEnd"] == "whenPartAccepted":""",
        "new": """        elif True:""",
    },
    # A split of an item with a change withdraws that change, so no pull request stays open for
    # it. The conformance suite sees it.
    "split-keeps-the-change": {
        "path": PLUMBING,
        "old": """            self.do(
                "withdrawChange",
                changeId=change["id"],
                reason="The parts of the split carry the work.",
            )""",
        "new": """            pass""",
    },
    # A change that became empty ends the item as `noChange`, not as accepted, since the change
    # landed another way. The conformance suite sees it.
    "an-emptied-change-is-accepted": {
        "path": ACCEPTS,
        "old": """        elif observed["empty"]:
            self.move("noChange")""",
        "new": """        elif observed["empty"]:
            self.move("accepted")""",
    },
    # A person's comment plans again an item that failed for nothing. The conformance suite and
    # the walker see it.
    "failure-comment-ignored": {
        "path": EVENTS,
        "old": """        if self.fails_for_nothing():
            return self.plan_or_hold() or answered
        if self.unstarted_go(person_go) is not None:""",
        "new": """        if self.unstarted_go(person_go) is not None:""",
    },
    # An edit by a reader plans an item again as a writer's does. The conformance suite and the
    # walker see it.
    "edit-ignores-role": {
        "path": EVENTS,
        "old": """        if event["by"]["role"] not in WRITERS:
            return False
        # The change of requirements first: a round that `follow_person` starts then carries it.
        return self.requirements_changed(event) | self.follow_person(True, True)""",
        "new": """        return (
            self.requirements_changed(event) | self.follow_person(True, True)
        )""",
    },
    # An edit leaves a go that a person asked for, as a comment does. The conformance suite and
    # the walker see it.
    "edit-keeps-person-go": {
        "path": EVENTS,
        "old": """                and (person_go or "by" not in action)""",
        "new": """                and "by" not in action""",
    },
    # An item with a change is not planned again by a comment after it failed for nothing. The
    # conformance suite and the walker see it.
    "failure-ignores-change": {
        "path": EVENTS,
        "old": """            and not self.s["change"]
            and (self.s["attention"] or {}).get("reason") in (""",
        "new": """            and (self.s["attention"] or {}).get("reason") in (""",
    },
    # An implement round that failed on an error is planned again by a comment or a blocker's
    # close. The conformance suite and the walker see it.
    "failure-round-failed-ignored": {
        "path": EVENTS,
        "old": """.get("reason") in ("blocked", "roundFailed")""",
        "new": """.get("reason") == "blocked\"""",
    },
    # A refused accept is not tried again for a version that was refused while observed
    # acceptable. The conformance suite and the walker see it.
    "refused-acceptable-version-is-tried-again": {
        "path": ACCEPTS,
        "old": """            and self.s.get("refusedAcceptable") != self.version
""",
        "new": "",
    },
    # Only a writer's trust vouches for an untrusted stop. The conformance suite and the walker
    # see it.
    "vouch-ignores-the-role": {
        "path": EVENTS,
        "old": """            or by["role"] not in WRITERS
""",
        "new": "",
    },
    # A writer's trust vouches only for an untrusted stop, not for any stop. The conformance
    # suite and the walker see it.
    "vouch-ignores-the-attention": {
        "path": EVENTS,
        "old": """            or (self.s["attention"] or {}).get("reason") != "untrusted"
""",
        "new": "",
    },
    # A vouched fix round is issued through `issue_fix`, so it is marked and does not go past
    # `fixRounds`. The conformance suite and the walker see it.
    "vouch-fix-round-is-not-counted": {
        "path": EVENTS,
        "old": """            if not self.s["hold"]:
                self.issue_fix(fresh=True)
        elif self.state == "ready":""",
        "new": """            if not self.s["hold"]:
                self.s["rounds"].pop("due", None)
                self.by = None
                self.run("fix")
        elif self.state == "ready":""",
    },
    # A writer's trust plans again an item that failed with no change. The conformance suite
    # sees it.
    "vouch-plans-nothing-for-an-item-with-no-change": {
        "path": EVENTS,
        "old": """        if self.state == "failed" and not self.s["change"]:
            self.start_plan()
        elif self.state == "failed":
            # The round that stopped""",
        "new": """        if self.state == "failed" and not self.s["change"]:
            return False
        elif self.state == "failed":
            # The round that stopped""",
    },
    # A stopped merge runs its checks again after a writer's vouch, not a fix round. The
    # conformance suite and the walker see it.
    "vouch-starts-a-fix-for-a-stopped-merge": {
        "path": EVENTS,
        "old": """            self.move("checking")
            self.check()
        else:
            return False
        return True

    def takes_request""",
        "new": """            self.move("fixing")
            self.run("fix")
        else:
            return False
        return True

    def takes_request""",
    },
    # A start of a free new item plans it. The conformance suite and the walker see it.
    "new-start-plans-nothing": {
        "path": EVENTS,
        "old": """            if state == "new" and not self.s["hold"]:
                self.start_plan()""",
        "new": """            if state == "new" and not self.s["hold"]:
                return False""",
    },
    # A held new item does not start. The conformance suite and the walker see it.
    "held-new-item-starts": {
        "path": EVENTS,
        "old": """if state == "new" and not self.s["hold"]:""",
        "new": """if state == "new":""",
    },
    # A start waits for each blocker to close, so a blocked new item does not plan. The
    # conformance suite and the walker see it.
    "start-ignores-a-blocker-wait": {
        "path": EVENTS,
        "old": """ or not self.waiting("start") or self.waiting("blocker"):""",
        "new": """ or not self.waiting("start"):""",
    },
    # The sweep starts items by priority before group, so a priority tag goes first. The
    # conformance suite and the walker see it.
    "sweep-key-group-before-priority": {
        "path": SWEEP,
        "old": "return (rank, group is None, group or 0, wave, position)",
        "new": "return (group is None, group or 0, rank, wave, position)",
    },
    # An awaited item starts beyond `max_parallel`, so the issue that pull requests wait for is
    # not held back. The conformance suite and the walker see it.
    "sweep-awaited-waits-at-the-limit": {
        "path": SWEEP,
        "old": 'elif full and not item.get("awaited", False):',
        "new": "elif full:",
    },
    # Checks on a branch behind its base stop and update it only while updates are left under
    # `conflictRounds`. The conformance suite and the walker see it.
    "behind-in-checks-ignores-the-updates-left": {
        "path": ACCEPTS,
        "old": """            and self.update_left()
            and any(a["kind"] == "runChecks" for a in self.s["pending"])""",
        "new": """            and any(a["kind"] == "runChecks" for a in self.s["pending"])""",
    },
    # Checks on a branch behind its base do not stop and update it under `person`. The
    # conformance suite sees it.
    "behind-in-checks-ignores-person": {
        "path": ACCEPTS,
        "old": """            and self.p["conflicts"] != "person"
            and self.update_left()""",
        "new": """            and self.update_left()""",
    },
    # A run's budget is capped by what is left of the item's budget. The conformance suite and
    # the walker see it.
    "item-budget-uncapped": {
        "path": PLUMBING,
        "old": """                if left is not None and (budget[key] is None or left < budget[key]):""",  # noqa: E501
        "new": """                if False:""",
    },
    # No agent run other than a plan starts on an item whose own budget is spent. Only the
    # walker sees it.
    "item-budget-spent-run-starts": {
        "path": PLUMBING,
        "old": """        if stage != "plan" and self.stop_for_budget():
            return False
""",
        "new": "",
    },
    # An approval under `person` does not change a change that waits for its accept. The
    # conformance suite and the walker see it.
    "approval-accepts-under-person": {
        "path": EVENTS,
        "old": """            or self.p["accept"] != "autoWhenPassed"
""",
        "new": "",
    },
    # Each open blocker of a new item adds a wait. The conformance suite sees it.
    "created-drops-blockers": {
        "path": EVENTS,
        "old": """        for blocker in dict.fromkeys(event.get("blockers") or []):
            self.wait("blocker", on=blocker)
""",
        "new": "",
    },
    # A new part keeps the split that its item above asked for. The conformance suite sees it.
    "created-drops-splitAsked": {
        "path": EVENTS,
        "old": """        if event.get("splitAsked") and "split" not in self.s["asked"]:
            self.s["asked"].append("split")
""",
        "new": "",
    },
    # An approval of another version does not accept a change that waits for its accept. The
    # conformance suite sees it.
    "approval-of-another-version-accepts": {
        "path": EVENTS,
        "old": """            or (reason == "accept" and event["changeVersion"] != self.version)
""",
        "new": "",
    },
    # A person's fix or review request is taken on a ready item. The conformance suite sees
    # it.
    "request-refused-on-a-ready-item": {
        "path": EVENTS,
        "old": """        if self.state in states or self""",
        "new": """        if self.state in states and self.state != "ready" or self""",
    },
    # A person's fix request is refused on a new item that has a change. The conformance suite
    # sees it, in the case
    # `a-person-s-fix-request-on-a-new-item-with-its-change-starts-a-fix-round`.
    "fix-refused-on-a-new-item-with-a-change": {
        "path": EVENTS,
        "old": """if self.review_only or not change or not self.takes_request(("new", """,
        "new": """if self.review_only or not change or not self.takes_request((""",
    },
    # A blocker keeps a start waiting whatever the change shows, even a conflict. The
    # conformance suite sees it, in the case
    # `a-start-keeps-a-blocked-item-waiting-whatever-its-change-shows`.
    "start-resumes-a-blocked-item-on-a-conflict": {
        "path": EVENTS,
        "old": """or not self.waiting("start") or self.waiting("blocker"):
                return False""",
        "new": """or not self.waiting("start"):
                return False
            if self.waiting("blocker") and not (self.observed() or {}).get("conflicts"):
                return False""",
    },
    # A round that ran out of time asks for a plan that supersedes its change, so a split
    # withdraws it. The conformance suite sees it, in the cases that name a timed-out fix round.
    "timed-out-change-asks-no-supersede": {
        "path": AGAIN_RULES,
        "old": """            if self.s["change"] and "supersede" not in self.s["asked"]:""",
        "new": """            if False:""",
    },
    # A fix run that never started goes back to `ready` whatever the last review said. The
    # conformance suite sees it.
    "not-run-fix-ignores-the-review": {
        "path": ACCEPTS,
        "old": """        if stage == "fix" and self.review_passed():
            self.ready()
            return
""",
        "new": """        if stage == "fix":
            self.ready()
            return
""",
    },
    # A run that never started keeps its round counted as started. The conformance suite sees it.
    "not-run-keeps-the-round-started": {
        "path": ACCEPTS,
        "old": """            rounds["started"] = max(rounds["started"] - 1, 0)
        if stage == "fix":
            rounds.pop("fixRound", None)
""",
        "new": """            pass
        if stage == "fix":
            rounds.pop("fixRound", None)
""",
    },
    # A fix run's `setup` stop is answered with an update under the conflict policy `person`.
    # The conformance suite and the walker see it.
    "setup-update-under-person": {
        "path": ACCEPTS,
        "old": """        if self.p["conflicts"] == "person":
            return "conflictPolicy"
""",
        "new": "",
    },
    # A fix run's `setup` stop is answered with an update after a run again was used. The
    # conformance suite and the walker see it.
    "setup-update-after-a-run-again": {
        "path": ACCEPTS,
        "old": """        if self.s.get("again", {}).get("transient", 0) > 0:
            return "ranAgain"
""",
        "new": "",
    },
    # The step's answer to a `setup` stop leaves out why no update starts (`updateWithheld`). The
    # conformance suite sees it.
    "setup-update-withheld-unnamed": {
        "path": MACHINE,
        "old": """    if work.withheld:
""",
        "new": """    if False:
""",
    },
    # A `setup` stop that is not observed behind names a reason too. The conformance suite sees it.
    "setup-update-withheld-without-a-behind-observation": {
        "path": AGAIN_RULES,
        "old": """                if withheld != NOT_BEHIND:
                    self.withheld = withheld""",
        "new": """                self.withheld = withheld""",
    },
    # The fix that runs again after its update counts no run again, so a second `setup` stop
    # would be updated again. The conformance suite and the walker see it.
    "setup-update-counts-no-run-again": {
        "path": ACCEPTS,
        "old": """            self.s.setdefault("again", {})["transient"] = 1
            self.run_again("fix")""",
        "new": """            self.run_again("fix")""",
    },
    # The fix that runs again after its update forgets that a person started it. The
    # conformance suite and the walker see it.
    "setup-update-forgets-the-person": {
        "path": ACCEPTS,
        "old": """        if self.s.get("again", {}).get("person"):
            self.by = "person"
        self.forget_again("person")
""",
        "new": """        self.forget_again("person")
""",
    },
    # A refused update after a `setup` stop counts an update. The conformance suite and the
    # walker see it.
    "setup-update-refusal-counts": {
        "path": ACCEPTS,
        "old": """                # again.
                self.transient("fix")
                return""",
        "new": """                # again.
                self.s["rounds"]["updates"] = self.s["rounds"].get("updates", 0) + 1
                self.transient("fix")
                return""",
    },
    # Finishing an update in `fixing` forgets the person's mark of the stopped fix, as other
    # finished work does. The conformance suite and the walker see it.
    "setup-update-forgets-the-mark-when-it-ends": {
        "path": EVENTS,
        "old": """            if not (action["kind"] == "updateChange" and self.state == "fixing"):
                self.forget_lost(person=action["kind"] != "updateChange")""",
        "new": """            self.forget_lost()""",
    },
    # Finishing an update outside `fixing` forgets the person's mark, so the checks that follow
    # it are no longer the person's. The conformance suite sees it.
    "update-forgets-the-persons-mark": {
        "path": EVENTS,
        "old": """self.forget_lost(person=action["kind"] != "updateChange")""",
        "new": """self.forget_lost()""",
    },
    # The branch update of checks that a person started leaves no mark of theirs. The
    # conformance suite sees it.
    "branch-update-forgets-the-person": {
        "path": ACCEPTS,
        "old": """if any(a.get("by") == "person" for a in stopped):""",
        "new": """if False:""",
    },
    # A refused branch update leaves its version to be tried for an accept at once. The walker
    # sees it.
    "refused-update-is-tried-for-an-accept": {
        "path": ACCEPTS,
        "old": """            self.refused_acceptable()
            self.move("ready")
            self.need(
                "acceptRefused", result["refused"] or "The change could not""",
        "new": """            self.move("ready")
            self.need(
                "acceptRefused", result["refused"] or "The change could not""",
    },
    # An item with a change of requirements asks for its accept as if none stood
    # (`requirements`). The conformance suite and the walker see it.
    "requirements-do-not-hold-the-accept": {
        "path": ACCEPTS,
        "old": """        if self.requirements_wait():
            return
        self.move("ready")""",
        "new": """        self.move("ready")""",
    },
    # A person's approval accepts an item whose change of requirements stands. The walker sees it.
    "approval-accepts-over-a-change-of-requirements": {
        "path": EVENTS,
        "old": """            or "requirementsChanged" in self.s
            or self.p["accept"]""",
        "new": """            or self.p["accept"]""",
    },
    # The round that carries a change of requirements is the engine's own, so it counts. The
    # walker sees it.
    "requirements-round-is-the-engine-s": {
        "path": ACCEPTS,
        "old": """        self.run("fix", by="person")
        return True""",
        "new": """        self.issue_fix()
        return True""",
    },
    # A round's publish leaves the change of requirements it carried standing, so the accept
    # stays held. The conformance suite and the walker see it.
    "requirements-stay-after-the-round-published": {
        "path": ROUNDS,
        "old": """        if "next" in record:
            self.s["requirementsChanged"] = {"since": record["next"]}
        else:
            del self.s["requirementsChanged"]""",
        "new": """        return""",
    },
    # A tick in `accepting` asks for the accept while a change of requirements stands. The
    # conformance suite and the walker see it.
    "tick-accepts-over-a-change-of-requirements": {
        "path": AGAIN_RULES,
        "old": """            if self.requirements_wait():
                return
""",
        "new": "",
    },
    # A reader's comment plans a split item again, since the writer check is dropped. The
    # conformance suite sees it (the case's first step).
    "reader-replans-a-split": {
        "path": PLANS,
        "old": """        if not (writer and self.revises_splits()):
""",
        "new": """        if not self.revises_splits():
""",
    },
    # A split that a writer stated is planned again by a writer's comment, since the mark that
    # `take_stated` leaves is ignored. The conformance suite sees it (the case's third step).
    "stated-split-is-replanned": {
        "path": PLANS,
        "old": """            and not self.s.get("partsStated")
""",
        "new": "",
    },
    # A new plan of a split item skips the revision and its fallback, so it files its parts
    # again as new ones. The conformance suite sees it (the case's third step).
    "replan-of-split-files-parts": {
        "path": PLANS,
        "old": """        if self.s["parts"] and self.revises_splits():
            # A plan of an item that lists parts revises""",
        "new": """        if False:
            # A plan of an item that lists parts revises""",
    },
    # A revision drops an ended part too. The engine tests see it (an ended part is never
    # changed or dropped), and so does the walks' `revise` check.
    "revision-drops-an-ended-part": {
        "path": PLANS,
        "old": """            if part["state"] is None and item not in kept.values()""",
        "new": """            if item not in kept.values()""",
    },
    # An end of an unlisted part during a revision is kept like one during a first split. The
    # conformance suite sees it (the case of a revision that adds more parts than are listed).
    "revision-keeps-an-unlisted-end": {
        "path": EVENTS,
        "old": """            if not creating or "drop" in creating[-1]:""",
        "new": """            if not creating:""",
    },
    # A revision's result replaces the list of parts, so it loses the parts the plan kept. The
    # conformance case sees it (its parts list).
    "revision-result-replaces-the-parts": {
        "path": PLANS,
        "old": """        revision = "drop" in action""",
        "new": """        revision = False""",
    },
    # A refused close that comes while the `closeRefused` attention stands sends its notice
    # again, so each retry of the close notifies people once more. The conformance suite sees it
    # (the case of a refused close asks a person).
    "refused-close-notifies-again-on-each-refusal": {
        "path": AGAIN_RULES,
        "old": """            if not stands:
                self.need("failed", result["refused"], cause="closeRefused")""",
        "new": """            if True:
                self.need("failed", result["refused"], cause="closeRefused")""",
    },
    # A close result without `refused` never clears the `closeRefused` wait, so the item keeps
    # asking a person after it is closed. The conformance suite sees it (the case of a close
    # after a refused one).
    "close-after-a-refused-one-keeps-its-wait": {
        "path": AGAIN_RULES,
        "old": """        elif stands:
            self.retract_notices()""",
        "new": """        elif False:
            self.retract_notices()""",
    },
    # A lost run's restart may take the lost run's own id when a host left the item at an older
    # revision, so the host's loss event, named after that id, is dropped as one it has seen
    # (`lost`). The conformance suite sees it; the walker's states always sit at their own revision,
    # so its invariant only guards the rule.
    "lost-run-restarts-under-its-own-id": {
        "path": PLUMBING,
        "old": """        taken = self.held | {""",
        "new": """        taken = set() | {""",
    },
}


def _ignored(folder, names):
    """What the copy leaves out: no history or cache."""
    return shutil.ignore_patterns(".git", "__pycache__", ".ruff_cache")(folder, names)


def build(name, folder):
    """A copy of the tree in `folder` with the mutant `name` applied."""
    mutant = MUTANTS[name]
    root = Path(folder) / name
    shutil.copytree(ROOT, root, ignore=_ignored)
    path = root / mutant["path"]
    text = path.read_text()
    count = text.count(mutant["old"])
    if count != 1:
        raise SystemExit(f"{name}: what it replaces occurs {count} times in {mutant['path']}")
    mutated = text.replace(mutant["old"], mutant["new"])
    try:
        compile(mutated, mutant["path"], "exec")
    except SyntaxError as error:
        raise SystemExit(f"{name}: the mutated code is not Python: {error}") from error
    path.write_text(mutated)
    return root


def start_suite(root):
    command = [sys.executable, "-m", "unittest", "-q", *SUITE]
    return subprocess.Popen(
        command, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
    )


def finish_suite(process):
    """Whether the suite failed, and the line that says why."""
    _, errors = process.communicate()
    lines = [line for line in errors.strip().splitlines() if line.strip()]
    failed = [line for line in lines if line.startswith(("FAIL:", "ERROR:"))]
    return process.returncode != 0, (failed or lines[-1:] or [""])[0]


def walker(root, walks, jobs):
    """How many invariants broke in the walks, and the first lines that name them."""
    command = [sys.executable, str(HERE / "walk.py"), "--tree", str(root)]
    command += ["--walks", str(walks), "--jobs", str(jobs)]
    found = subprocess.run(command, capture_output=True, text=True)
    lines = found.stdout.strip().splitlines()
    match = re.search(r"(\d+) broken invariants", lines[-1] if lines else "")
    broken = [line.strip() for line in lines if " × " in line and "listed:" not in line]
    return (int(match.group(1)) if match else -1), broken[:3] or [found.stderr[-300:]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--walks", type=int, default=1000)
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 2)
    parser.add_argument("names", nargs="*", metavar="NAME", help=", ".join(MUTANTS))
    args = parser.parse_args(argv)
    unknown = [name for name in args.names if name not in MUTANTS]
    if unknown:
        parser.error(f"no mutant {', '.join(unknown)}")
    missed = []
    with tempfile.TemporaryDirectory(prefix="nexkit-mutants-") as folder:
        for name in args.names or list(MUTANTS):
            root = build(name, folder)
            suite = start_suite(root)
            broken, examples = walker(root, args.walks, args.jobs)
            failed, line = finish_suite(suite)
            print(
                f"{name}: conformance {'sees it' if failed else 'does not'}"
                f" ({line}); {broken} invariants broke"
            )
            for example in examples if broken > 0 else []:
                print(f"    {example}")
            if not failed and broken <= 0:
                missed.append(name)
            shutil.rmtree(root)
    for name in missed:
        print(f"not seen: {name}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
