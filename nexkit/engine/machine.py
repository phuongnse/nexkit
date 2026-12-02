"""The states of a work item and what moves it between them, as docs/engine-states.md#states says.

`step` takes one state document, one event and the host's policies, and answers the new state
and the actions the host carries out. It is pure: it reads no network, no clock and no file.
The time is the event's, and the protocol's schemas come in as `check`, the function that tells
how a value breaks one of them.
"""

from __future__ import annotations

import copy

from ..protocol.size import (
    DIAGNOSES,
    HISTORY,
    LONGEST,
    MOST,
    STATE_LIMIT,
    clip,
    failure_key,
    fit,
    signature,
)
from ..protocol.stages import ACCESS, INPUTS, RUNS
from ..schema import filled
from ..textutil import clip as clip_text

FINAL = ("accepted", "noChange", "dropped")
# The actions that carry an item on (docs/engine.md#conformance). Each belongs to the state
# that asked for it, so the engine cancels the ones that run when the item leaves that state.
# The others stay pending until the host reports them done, whatever the state.
WORK = (
    "runAgent",
    "runChecks",
    "publish",
    "accept",
    "createParts",
    "replaceChange",
    "updateChange",
    "wait",
)
# The actions that the host carries out again under a new id when it lost them: they only
# tell, show or end, so doing one again changes nothing that one done already changed.
AGAIN = ("close", "cancel", "needPerson", "show", "wait", "withdrawChange")
# What a review-only item never gets: it is only checked and reviewed.
WRITES = ("publish", "replaceChange", "updateChange", "accept", "createParts", "withdrawChange")
# The states of a round, which keep the policies that the round started with.
ROUND = ("working", "fixing", "checking", "reviewing")
# The waits that a tick ends: those for a time.
TIMED = ("time", "usageLimit", "requiredChecks")
# The states of a fix round: a count it took stands only once its review ends.
COUNTING = ("fixing", "checking", "reviewing")
# How long after the first refusal for required checks that have not passed the item stops
# trying the accept and waits for a person, since required checks that never pass in that time
# are taken as lost, and how long a refused accept waits before the host's tick tries it again.
CHECKS_END = 6 * 3600
CHECKS_RETRY = 3600
# The reasons a change in `ready` waits for its accept, which a person's approval may start.
ACCEPT_WAITS = ("accept", "acceptRefused", "reopened")
# How many event ids the state keeps, to take each event once.
RECENT = 20
UNTRUSTED = "An edit by someone without write access stopped it, and a writer vouches for it again."
# A host's policies when it leaves one out: the values below, which `policies.schema.json` gives
# as each `default` (docs/engine-hosts.md#what-a-host-decides). Plans, accepts, conflicts and
# failures wait for a person, and splits are off. Two fix rounds and three retries run
# automatically. `parentEnd` ends a split parent once a part was accepted, since nothing is
# left to do then.
DEFAULTS = {
    "planApproval": "person",
    "reviewAfterFailingChecks": "always",
    "accept": "person",
    "fixRounds": 2,
    "whenRoundsRunOut": "person",
    "conflicts": "person",
    "conflictRounds": 3,
    "splits": False,
    "answers": "never",
    "afterFailure": "person",
    "splitParts": 10,
    "splitDepth": 3,
    "retryWaits": [15, 30, 60],
    "lostWaits": [],
    "budgets": {},
    "agents": {},
    "parentEnd": "whenPartAccepted",
}
# The policies read as the host gives them at each step, even in a round that keeps the others
# as it started with them: the state keeps none of the waits, the budgets or the agents, so a
# change to one applies to the next run. A run's budget, agent, model and effort are read the
# same way, so a lowered budget or another model applies to the next run.
NOW = ("lostWaits", "budgets", "agents")
# The policies a round keeps. A round never reads a parent's end: only a split parent does, and a
# parent is never in a round.
KEPT = tuple(name for name in DEFAULTS if name != "parentEnd" and name not in NOW)
# The states a conflict leads to under each conflict policy.
CONFLICTS = {"person": ("ready",), "resolve": ("fixing", "ready"), "redo": ("working", "ready")}
# The states where nothing runs that a conflict must wait for: it acts there at once. Checks of
# a change that conflicts can no longer lead to an accept, so they stop for it too, when a
# conflict round can start (`Step.at_once`).
CONFLICT_AT_ONCE = ("ready", "accepting")
# The fields of a changeObserved event that the state keeps as its `observed`.
OBSERVED = ("changeId", "version", "conflicts", "merged", "empty")
# What a title may end with that does not make it another: ASCII punctuation and whitespace,
# as `string.punctuation` and `string.whitespace` hold them.
ENDS = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~ \t\n\r\x0b\x0c"
# Who may close the item by an answer: closing is a write, so a reader's answer that picks
# the option that only closes it plans it again.
WRITERS = ("decides", "writer")
# What the engine's answers to a round's questions keep in `asked`: that it answered, and that
# its answers started a new plan, whose round they start too.
ANSWERED = ("answers", "replan")
# Why an item fails when its own budget runs out (`Step.stop_for_budget`).
BUDGET_TEXT = {
    "tokens": "The work item spent its token budget.",
    "time": "The work item's time budget ran out.",
}
# What the engine asks a plan once more for, when a plan that is too large is not split, and
# the attention after a second such plan.
AGAIN_FOR = {
    "fewer": ("tooManyParts", "The plan has more parts than a split files, again."),
    "parts": ("noParts", "The plan is too large and names no parts, again."),
    "titles": ("partTitles", "Parts of the plan repeat the work item's title, again."),
}

# The short-lived markers of a round or a plan and where each lives, which `Step.move` reads to
# end the ones that the item's new state does not allow (docs/engine-states.md#states). Each
# entry is `(stays, leaving)`:
#   `stays`: the states that a move may enter and keep the marker, `()` for none, so that every
#   move ends it, or `None` for a marker that no move ends and only an event does.
#   `leaving`: a state whose leaving, for another state, ends the marker, or `None`.
# A rule that ends a marker on an event, before the item moves, keeps its own clear.
MARKERS = {
    # Set after the move into `fixing`; issuing the round ends it (`Step.issue_fix`).
    ("rounds", "due"): ((), None),
    # A fix round's count stands once its checks or review judged it (`Step.ready`).
    ("rounds", "automatic"): (COUNTING, None),
    ("rounds", "fixRound"): (("fixing",), None),
    # The next checks, a base failure or checks that never ran end it (`Step.repeats`).
    ("rounds", "repeated"): (None, None),
    # A plan's own result ends each of these, as do the answers of a person (`Step.finished_plan`).
    ("asked", "split"): (None, None),
    ("asked", "titles"): (None, None),
    ("asked", "parts"): (None, None),
    ("asked", "fewer"): (None, None),
    # A new implement or fix run, or a split, ends it (`Step.run`, `Step.start_split`).
    ("asked", "supersede"): (None, None),
    # The engine's answers count only for the plan they started: a plan that ends without its
    # result, such as one that fails, forgets them, so the next plan's questions can be answered
    # again. The plan's own result carries a re-plan's answers on to the round that follows.
    ("asked", "answers"): (None, "planning"),
    ("asked", "replan"): (None, "planning"),
    # The start of the wait for required checks ends once the item leaves `accepting`.
    ("checksSince",): (("accepting",), None),
    # A round's questions wait only while the item does, after the round that asked.
    ("questions",): ((), None),
    # A new run, or a run that never started, ends each of these counts (`Step.run`).
    ("again", "transient"): (None, None),
    ("again", "lost"): (None, None),
    ("again", "once"): (None, None),
    # A run that waited for a person's request runs again as theirs, once (`Step.resume`).
    ("again", "person"): ((), None),
}
# The records of `rounds` that the item keeps across states: what a version or a checks result
# ends, or that stays for the prompts, and so that no state ends.
RECORDS = (
    "started",
    "counted",
    "conflicts",
    "signatures",
    "findings",
    "criteria",
    "checklist",
    "baseFailure",
    "recheck",
    "failing",
    "fixed",
    "updates",
    "fixes",
    "lastReview",
)


class EngineError(ValueError):
    """A call the engine cannot answer, such as a first event that is not `created`."""


def blank(item):
    """The state document of a work item before its `created` event."""
    return {
        "schemaVersion": 1,
        "revision": 0,
        "item": item,
        "itemKind": "change",
        "state": "new",
        "change": None,
        "observed": None,
        "attention": None,
        "hold": False,
        "waits": [],
        "pending": [],
        "actors": {"plan": "engine", "change": "engine", "review": "engine"},
        "plan": None,
        "rounds": {
            "started": 0,
            "counted": 0,
            "conflicts": 0,
            "signatures": [],
            "findings": [],
            "criteria": [],
            "checklist": [],
        },
        "used": {
            "tokens": {"input": 0, "cached": 0, "output": 0},
            "seconds": 0,
            "since": None,
        },
        "asked": [],
        "parts": [],
        "policies": {},
        "recentEvents": [],
    }


class Step:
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
        self.issued = 0
        self.waits = 0
        # The time of the event being handled: the engine reads no clock.
        self.at = None
        # "person" while the work that the step starts is a person's, or its round's rest.
        self.by = None

    # What every rule uses.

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
        that a pending action has, which a host that stores several events as one revision can
        leave behind."""
        taken = {action["id"] for action in self.s.get("pending") or []}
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
            if key[0] == "rounds":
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
        self.give_back(action)

    def cancel(self, action):
        self.s["pending"].remove(action)
        self.do("cancel", action=action["id"])
        self.give_back(action)

    def give_back(self, action):
        """An automatic fix round that the engine stops before its review ends gives its count
        back: it can no longer lead to an accept, and its work was not judged."""
        rounds = self.s["rounds"]
        work = action["kind"] in ("runChecks", "publish") or (
            action["kind"] == "runAgent" and action["stage"] in ("fix", "review")
        )
        if work and rounds.pop("automatic", None):
            rounds["counted"] = max(rounds["counted"] - 1, 0)

    def later(self, seconds):
        """The event's time `seconds` later, as the protocol writes a time; the event's own time
        when it is not one."""
        at = _seconds(self.at)
        return _time(at + seconds) if at is not None else self.at

    def checks_waited(self):
        """Whether the required checks have not passed for more than `CHECKS_END` since the
        first refusal on this version, as of the event's time."""
        since = self.s.get("checksSince")
        if not since or since["version"] != self.version:
            return False
        began, now = _seconds(since["at"]), _seconds(self.at)
        return began is not None and now is not None and now - began > CHECKS_END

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

    def need(self, reason, text, ref=None):
        """Ask a person, about `ref` when the decision names what it is on."""
        self.retract_notices()
        text = clip(text, "reason")
        self.s["attention"] = {"reason": reason, "text": text, "ref": ref}
        self.do("needPerson", reason=reason, text=text, ref=ref)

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
        if item.get("seconds") and used["since"] and self.at:
            seconds = _seconds(used["since"]) + item["seconds"] - _seconds(self.at)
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
        self.do(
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

    def forget_lost(self):
        """Start the count of starts again of lost work afresh, with what goes with it."""
        self.forget_again("lost", "once", "person")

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

    def next_fix(self):
        """The checks or the review fail: an automatic fix round while one is left.
        A fix round that changed nothing is not run again, since another
        could only change nothing too. The round waits while the base branch has the same
        failure, for the item about it to close or the base to pass again, since a fix here
        would only fix that again; and while a hold is on, as nothing new starts by itself
        (`due`). It is counted when its run is issued (`issue_fix`)."""
        rounds = self.s["rounds"]
        # The round's checks or review judged it, so its count stands.
        rounds.pop("automatic", None)
        if rounds.get("recheck") == self.version:
            if self.conflicted():
                return
            self.move("failed" if self.p["whenRoundsRunOut"] == "failed" else "ready")
            text = "The fix round changed nothing, and the checks or the review still fail."
            self.need("roundsUsedUp", text)
            return
        if rounds["counted"] < self.p["fixRounds"]:
            base = rounds.get("baseFailure")
            self.move("fixing")
            rounds["due"] = True
            if base:
                # The failure is the base branch's, which its own item fixes: the round after
                # the wait looks into nothing that repeated.
                rounds.pop("repeated", None)
                self.wait("baseFailure", base)
            elif not self.s["hold"]:
                self.issue_fix()
            return
        self.used_up()

    def issue_fix(self, fresh=False):
        """Issue the automatic fix round that is due, counted now, while `fixRounds` has one
        left; otherwise a person decides. `fresh`: the round was kept back, so it starts with
        the policies the host gives now, so a change of `fixRounds` while it waited applies."""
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
        rounds["counted"] += 1
        rounds["automatic"] = True
        self.run("fix", diagnose=True)

    def used_up(self):
        if self.conflicted():
            return
        self.move("failed" if self.p["whenRoundsRunOut"] == "failed" else "ready")
        self.need("roundsUsedUp", "The checks or the review still fail, and no fix round is left.")

    def ready(self):
        # The round's checks or review judged it, so its count stands.
        self.s["rounds"].pop("automatic", None)
        if self.conflicted():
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
            if self.state != "fixing":
                # The round published: its change stays under the new version, and its checks
                # judge it, so its count stands. In `fixing`, `move` still cancels the agent and
                # `give_back` returns the count.
                self.s["rounds"].pop("automatic", None)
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
        )

    def update_behind(self):
        """Stop the checks that run on a branch behind its base, and update it. The checks of
        a round that the engine asked for in this step never started, and the count of an
        automatic fix round whose checks stop is given back."""
        issued = {action["id"] for action in self.actions}
        for action in [a for a in self.s["pending"] if a["kind"] == "runChecks"]:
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

    def conflict_round_left(self):
        """Whether `conflictRounds` allows another round that makes the change again or resolves
        its conflict (docs/engine-states.md#states)."""
        return self.s["rounds"]["conflicts"] < self.p["conflictRounds"]

    def on_conflict_found(self):
        # A conflict round is the engine's own work.
        self.by = None
        policy, rounds = self.p["conflicts"], self.s["rounds"]
        if self.s["hold"] and policy != "person":
            return self.conflict_held()
        left = self.conflict_round_left()
        if policy == "redo" and left:
            rounds["conflicts"] += 1
            self.move("working")
            self.do("replaceChange", reason="The change no longer applies to what it was made on.")
        elif policy == "resolve" and left:
            if self.stop_for_budget():
                return True
            rounds["conflicts"] += 1
            self.move("fixing")
            # The round that resolves the conflict is no automatic fix round: the count of
            # one whose change conflicts stands, since the round published it.
            rounds.pop("automatic", None)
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
            self.s["rounds"].pop("automatic", None)
        if self.state == "checking" and not running:
            return False
        self.move("checking")
        return True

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
        round diagnoses again, as after a usage limit."""
        automatic = stage == "fix" and bool(self.s["rounds"].get("automatic"))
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
            if self.review_only or not self.waiting("start") or self.waiting("blocker"):
                return False
            if state == "new" and not self.s["hold"]:
                self.start_plan()
            elif state in FINAL or state == "new" or self.held_back(ignore=("start",)):
                return False
            else:
                self.s["waits"] = [wait for wait in self.s["waits"] if wait["for"] != "start"]
                self.resume()
        elif what in ("plan", "planFromScratch"):
            if self.review_only or not (
                state in ("new", "awaitingApproval", "failed") or self.waits_to_run_again()
            ):
                return False
            self.start_plan()
        elif what == "go":
            plan = (self.s["plan"] or {}).get("text", {}).get("ref")
            again = state == "working" and self.waits_to_run_again()
            if self.review_only or not (state in ("new", "awaitingApproval") or again):
                return False
            # The plan of a round that waits is approved already: a go replaces the wait whatever
            # plan it names.
            if event["plan"] != plan and not again:
                # A go approves the plan it names: one for another plan arrives late.
                return False
            if self.s["plan"]:
                self.s["plan"]["approved"] = True
            self.start_change()
        elif what == "fix":
            if self.review_only or not change or not self.takes_request(("ready", "failed")):
                return False
            # A round of its own, with the policies given now. An automatic round before it
            # was judged already, or it is a round that waits, whose count stands too.
            self.s["rounds"].pop("automatic", None)
            self.s["policies"], self.p = {}, self.given
            self.move("fixing")
            if event.get("automatic"):
                # NexKit's own automatic fix round, dispatched with nothing pending: counted
                # and marked as the engine's due round.
                self.issue_fix()
            else:
                self.s["used"]["since"] = self.at
                self.run("fix", by=event["by"], note=event["note"])
        elif what == "review":
            if not change or not self.takes_request(("new", "ready", "failed")):
                return False
            self.s["rounds"].pop("automatic", None)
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

    def waits_to_run_again(self):
        """Whether the item's plan or implement run waits to run again, after a transient stop or
        a usage limit: a person's `plan` or `go` replaces that wait, so the run that waits starts
        nothing once its time comes."""
        return (
            self.state in ("planning", "working")
            and any(wait["for"] in ("time", "usageLimit") for wait in self.s["waits"])
            and not any(action["kind"] == "runAgent" for action in self.s["pending"])
        )

    def vouched(self, event):
        """A writer's `/nexkit trust` after an untrusted edit stopped the item
        starts the work that a person's next command would start. A plan on
        an item with no change; on one with a change, an automatic fix round, counted, or a
        person when none is left; the checks and review of an accept that stopped, in `ready`.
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
            # The round that stopped gave its count back; the vouched one counts when it starts,
            # unless a hold keeps it back.
            self.s["policies"], self.p = {}, self.given
            self.move("fixing")
            self.s["rounds"]["due"] = True
            if not self.s["hold"]:
                self.issue_fix(fresh=True)
        elif self.state == "ready":
            self.s["rounds"].pop("automatic", None)
            self.s["policies"], self.p = {}, self.given
            self.move("checking")
            self.check()
        else:
            return False
        return True

    def takes_request(self, states):
        """Whether a person's fix or review request is taken: in `states`, or in `fixing`
        while no run is pending there, as when a fix round waits for a hold or the base
        branch: nothing runs that the request would cancel."""
        if self.state in states:
            return True
        busy = ("runAgent", "publish", "replaceChange")
        return self.state == "fixing" and not any(a["kind"] in busy for a in self.s["pending"])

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

    def round_waits(self, *reasons):
        """Whether the questions of the round that asked wait, for one of `reasons`."""
        attention, round_ = self.s["attention"] or {}, self.s.get("questions")
        return (
            self.state == "awaitingApproval"
            and bool(round_)
            and attention.get("ref") == round_["ref"]
            and attention.get("reason") in reasons
        )

    def picks_closing(self, answers, asked):
        """Whether `answers` pick, for a question of those `asked` that attention waits for,
        the option that only closes the item."""
        return any(
            0 < answer["question"] <= len(asked)
            and 0 < answer["option"] == asked[answer["question"] - 1].get("closes", 0)
            for answer in answers
        )

    def on_changesRequested(self, event):
        if self.state != "ready" or not self.s["change"] or self.review_only:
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

    def approved_accept(self, event, reason):
        """A person's approval of a change that waits for its accept: under `autoWhenPassed` it
        is accepted, and under `person` the approval changes nothing, since that person accepts
        it themselves. After a refused accept or a reopened change, an approval of any
        version of the change starts it, since the accept is tried again on the version that
        passed; only an approval of the change's own version accepts a change that waits for its
        accept. A conflict that the host observed is the conflict policy's, never an approval's."""
        if (
            self.review_only
            or self.p["accept"] != "autoWhenPassed"
            or (reason == "accept" and event["changeVersion"] != self.version)
            or (self.observed() or {}).get("conflicts")
        ):
            return False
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
        self.resume()
        return True

    def on_partEnded(self, event):
        parts = self.s["parts"]
        match = [part for part in parts if part["item"] == event["part"]]
        if self.state != "split" or (match and match[0]["state"] is not None):
            return False
        if not match:
            # A part may end before the result that names the parts arrives: keep its end.
            creating = [action for action in self.s["pending"] if action["kind"] == "createParts"]
            # No more ends than the parts being made, so the list stays within MOST.
            if not creating or len(parts) >= min(len(creating[-1]["parts"]), MOST["split"]):
                return False
            parts.append({"item": event["part"], "state": event["state"]})
            return True
        match[0]["state"] = event["state"]
        self.parts_ended()
        return True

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
        # started: a run paused at a usage limit or after a transient stop runs again at its
        # tick. A fix round that is due, an accept, a conflict round and the restart of lost
        # work (a `time` wait while the count of lost work stands) wait for `released`.
        restart = wait["for"] == "time" and self.s.get("again", {}).get("lost")
        paused = (
            wait["for"] in ("time", "usageLimit")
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
        return False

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

    def unstarted_go(self):
        """The engine's own implement run that a clean plan's automatic approval started and
        whose run the host has not reported begun, or None."""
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
                and "by" not in action
                and not action.get("started")
            ),
            None,
        )

    def on_commented(self, event):
        """A person's comment: the engine may answer the next plan's questions again, and with
        automatic approval a plan that waits for a person on an item with no change is
        planned again, since the plan did not hold what the comment says. So is the engine's
        own go on such an item whose run the host has not reported begun (`actionStarted`): the
        cancelled round counts nothing.
        An item that failed for nothing is planned again
        under `afterFailure` `replan` (`fails_for_nothing`)."""
        if event["by"]["role"] == "outside":
            return False
        answered = "answers" in self.s["asked"]
        self.forget_answers()
        if self.round_commented():
            return True
        if self.fails_for_nothing():
            self.start_plan()
            return True
        if self.unstarted_go() is not None:
            self.start_plan()
            self.s["rounds"]["started"] = max(self.s["rounds"]["started"] - 1, 0)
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
        self.start_plan()
        return True

    def round_commented(self):
        """A person's comment on the questions of a round that wait, with automatic approval.
        On an item with no change, questions the engine could not answer are planned again,
        since the round stopped where the plan did not say what the comment says; questions
        it answered once in a row are answered again, since a person acted.
        Whether it did either."""
        if self.p["planApproval"] != "autoWhenClean":
            return False
        if self.round_waits("question") and not self.s["change"]:
            self.start_plan()
            return True
        if self.round_waits("askedAgain"):
            self.answer_round(False)
            return True
        return False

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
        self.resume()
        return True

    def pending(self, number):
        return next((item for item in self.s["pending"] if item["id"] == number), None)

    def on_actionStarted(self, event):
        action = self.pending(event["action"])
        if action is None or action["kind"] not in ("runAgent", "runChecks"):
            return False
        if action.get("started"):
            return False
        action["started"] = True
        return True

    def on_actionLost(self, event):
        action = self.pending(event["action"])
        if action is None:
            return False
        self.same_version(action, event)
        self.s["pending"].remove(action)
        self.at = event["at"]
        self.spend(event)
        attention = self.s["attention"] or {}
        told = (attention.get("reason"), attention.get("text"), attention.get("ref"))
        # The engine's own states never reach this: `need` and `move` cancel or withdraw a
        # notice whenever attention changes. It guards a state that a host wrote, such as its first
        # state document (docs/engine.md#the-state-document), so that a stale notice is not sent
        # again.
        if action["kind"] == "needPerson" and told != (
            action["reason"],
            action["text"],
            action["ref"],
        ):
            # What the person was to be told no longer stands.
            return True
        if action["kind"] in AGAIN:
            fields = {key: value for key, value in action.items() if key not in ("id", "next")}
            self.do(fields.pop("kind"), **fields)
        elif self.restarts(action):
            self.lost(action, event)
        else:
            self.move("failed")
            self.need("outage", "An action the host started never reported.")
        return True

    def restarts(self, action):
        """Whether lost work starts again: an agent run or checks that the engine started by
        itself, in the state that runs them. A person's work waits for a person, and a lost
        publish, replace, update, accept or parts creation fails, as it writes."""
        if action.get("by") == "person":
            return False
        if action["kind"] == "runAgent":
            return RUNS.get(action["stage"]) == self.state
        return action["kind"] == "runChecks" and self.state == "checking"

    def lost(self, action, event):
        """Lost work starts again after each wait of `lostWaits` in turn, a wait of 0 at once,
        counting nothing again, and a person decides after the last. A run
        whose agent spent tokens ran, so it starts only once more. A hold keeps
        the start back until `released`."""
        waits = self.p["lostWaits"]
        again = self.s.get("again", {})
        count = again.get("lost", 0)
        tokens = event["tokens"] or {}
        ran = action["kind"] == "runAgent" and any(
            tokens.get(name, 0) > 0 for name in ("input", "cached", "output")
        )
        once = bool(again.get("once")) or ran
        if count >= (min(1, len(waits)) if once else len(waits)):
            self.move("failed")
            text = "An action the host started never reported"
            self.need("outage", f"{text}, {count + 1} times in a row." if count else f"{text}.")
            return
        again = self.s.setdefault("again", {})
        again["lost"] = count + 1
        if once:
            again["once"] = True
        if waits[count] == 0:
            self.resume()
            return
        until = _later(self.at, waits[count])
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

    def on_actionFinished(self, event):
        action = self.pending(event["action"])
        if action is None:
            return False
        self.same_version(action, event)
        self.s["pending"].remove(action)
        self.at = event["at"]
        if action["kind"] in WORK and action["kind"] != "wait":
            # Work that ends starts the count of lost work afresh. A `wait` or a notice that
            # ends would end every loss, and the last would never come.
            self.forget_lost()
        # The round of a person's work goes on as the person's.
        self.by = action.get("by")
        handler = getattr(self, f"finished_{action['kind']}", None)
        if handler:
            handler(event["result"], action)
        return True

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
        if result.get("untrusted"):
            # The host stopped the run before its agent started, because someone without write
            # access edited what it reads. An automatic fix round gives its count back, which
            # `move` would not: it drops `automatic` and keeps the count.
            self.give_back(action)
            self.move("failed")
            self.need("untrusted", result["error"] or UNTRUSTED)
            return
        stopped = stage != "plan" and self.stopped_without_result(result, stage)
        if stopped and self.stop_for_budget():
            return
        if result["limit"]:
            self.limited(result["limit"])
            return
        if result["transient"]:
            self.transient(stage)
            return
        if result["timedOut"] and stage in ("implement", "fix"):
            self.timed_out()
            return
        output = result["output"]
        found = [] if output is None else self.misfits(output, stage)
        if result["error"] or result["noResult"] or output is None or found:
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

    def limited(self, limit):
        """The agent stopped at a usage limit: the item waits for its reset, and then the same
        stage runs again at its tick, counting nothing again and even under a hold (`on_tick`).
        A limit whose reset the host does not give, as when it does not resume such runs, waits
        for a person."""
        if limit["reset"] is None:
            self.move("failed")
            self.need("failed", limit["message"] or "The agent stopped at its usage limit.")
            return
        wait = self.wait("usageLimit", until=limit["reset"])
        self.keep_person()
        self.do("wait", wait=wait["id"], until=limit["reset"])

    def transient(self, stage):
        """The agent stopped on a transient error: after each wait of `retryWaits` in turn the
        same stage runs again, counting nothing again, and after the last a person decides.
        A wait of 0 runs it again at once."""
        waits = self.p["retryWaits"]
        count = self.s.get("again", {}).get("transient", 0)
        if count >= len(waits):
            reason = self.failure_reason()
            self.move("failed")
            self.need(
                reason, "The agent stopped on a transient error after every wait to run it again."
            )
            return
        self.s.setdefault("again", {})["transient"] = count + 1
        if waits[count] == 0:
            self.run_again(stage)
            return
        until = _later(self.at, waits[count])
        wait = self.wait("time", until=until)
        self.keep_person()
        self.do("wait", wait=wait["id"], until=until)

    def finished_plan(self, output, number):
        """What follows a plan. With automatic
        approval: a plan that is too large is split, or planned once more for what a split
        needs; one that finds no change ends the item; one that needs paths only a person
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

    def finished_implement(self, output, number):
        self.finished_change(output, number, "implement")

    def finished_fix(self, output, number):
        self.finished_change(output, number, "fix")

    def finished_change(self, output, number, stage):
        # Whether the engine's answers started this round, with no person acting since.
        again = "answers" in self.s["asked"]
        self.forget_answers()
        if output["status"] == "blocked":
            self.blocked(output, number, stage, again)
        elif stage == "implement" and filled(output.get("no_change")) and not self.s["change"]:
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
        rounds.pop("automatic", None)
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
        rounds: its findings with severity, location and body. All of them are kept up to the most,
        else the blocking ones first, each group in the reviewer's order."""
        rounds = self.s["rounds"]
        found = output["findings"]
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
            reason = self.failure_reason()
            self.move("failed")
            self.need(reason, result["refused"] or "The change could not be published.")
            return
        before = self.version
        self.took_change(result)
        # A fix round that left the change as it was found the cause outside it: its checks
        # and review run again on the same version, and what still fails is a person's.
        rounds = self.s["rounds"]
        rounds.pop("recheck", None)
        if action["stage"] == "fix" and self.version == before:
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
        next automatic fix round diagnoses those first. A check that fails twice in one result
        counts by its last failing result."""
        rounds = self.s["rounds"]
        before = set(rounds.pop("failing", []))
        now = {check["name"]: check["signature"] or check["name"] for check in failing}
        now = {name: failure_key(name, text) for name, text in now.items()}
        after_fix = rounds.pop("fixed", None) == self.version
        repeated = [clip(name, "check") for name, key in now.items() if after_fix and key in before]
        # These checks judge afresh which failures repeated.
        rounds.pop("repeated", None)
        if now:
            rounds["failing"] = list(now.values())[: MOST["failing"]]
        if repeated:
            rounds["repeated"] = repeated[: MOST["repeated"]]

    def review(self):
        self.move("reviewing")
        self.run("review")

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
                    "acceptRefused", f"Its {limit} automatic updates of the branch are used up."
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
        if result["change"] is None:
            self.move("ready")
            self.need(
                "acceptRefused", result["refused"] or "The change could not be brought up to date."
            )
            return
        self.took_change(result)
        rounds = self.s["rounds"]
        rounds["updates"] = rounds.get("updates", 0) + 1
        # The observation may name a later version: take it before the checks, as for a publish.
        if not self.reconcile():
            self.check()

    def finished_createParts(self, result, action):
        ended = {part["item"]: part["state"] for part in self.s["parts"]}
        self.s["parts"] = [
            {"item": part["item"], "state": ended.get(part["item"])}
            for part in result["parts"][: MOST["split"]]
        ]
        self.wait("parts")
        self.parts_ended()

    def finished_cancel(self, result, action):
        # The cancelled action's late result changes nothing, so its spending comes here.
        self.spend(result)


def observation(fields):
    """The observation that `fields`, an event or a result's, hold as the state keeps it:
    `behind` and `acceptable` only when they are true."""
    found = {key: fields[key] for key in OBSERVED}
    for key in ("behind", "acceptable"):
        if fields.get(key):
            found[key] = True
    return found


def _seconds(text):
    """Seconds since 1970 of `text`, a time as the protocol writes it, such as
    2026-11-23T15:01:11Z, or None when it is none."""
    if not isinstance(text, str) or len(text) != 20 or not text.isascii():
        return None
    parts = (text[0:4], text[5:7], text[8:10], text[11:13], text[14:16], text[17:19])
    if not all(part.isdigit() for part in parts) or (text[4], text[7], text[10]) != ("-", "-", "T"):
        return None
    if (text[13], text[16], text[19]) != (":", ":", "Z"):
        return None
    year, month, day, hour, minute, second = (int(part) for part in parts)
    if not (1 <= month <= 12 and 1 <= day <= 31 and hour < 24 and minute < 60 and second < 61):
        return None
    return _days(year, month, day) * 86400 + hour * 3600 + minute * 60 + second


def _time(seconds):
    """`seconds` since 1970 as the protocol writes a time."""
    days, rest = divmod(seconds, 86400)
    year, month, day = _civil(days)
    hour, rest = divmod(rest, 3600)
    minute, second = divmod(rest, 60)
    return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}Z"


def _later(at, minutes):
    """The time `minutes` after `at`, an ISO 8601 time such as `2026-11-23T15:01:11Z`, written
    as the protocol writes times. It has an optional fraction of a second, which it drops, and
    an optional `Z` or `+hh:mm` offset, and a time without one is UTC. The engine reads no
    clock and imports no time module, so it counts the days itself (`datetime` is not one of
    its imports)."""
    fail = EngineError(f"The event's time {at!r} is not an ISO 8601 time.")
    date, split, rest = at.partition("T")
    zone = max(rest.rfind("+"), rest.rfind("-"))
    zone = rest.find("Z") if rest.endswith("Z") else zone
    clock, offset = (rest[:zone], rest[zone:]) if zone >= 0 else (rest, "")
    try:
        year, month, day = (int(part) for part in date.split("-"))
        hour, minute, second = (int(part) for part in clock.partition(".")[0].split(":"))
        shift = 0
        if offset not in ("", "Z"):
            sign = 1 if offset[0] == "+" else -1
            hours, colon, minutes_east = offset[1:].partition(":")
            shift = sign * (int(hours) * 60 + int(minutes_east))
    except ValueError:
        raise fail from None
    shaped = len(date) == 10 and split and len(clock.partition(".")[0]) == 8
    if not (shaped and 1 <= year <= 9999 and 1 <= month <= 12 and 1 <= day <= 31) or not (
        hour < 24 and minute < 60 and second < 60 and abs(shift) < 24 * 60
    ):
        raise fail
    days = _days(year, month, day)
    if _civil(days) != (year, month, day):
        raise fail
    total = (days * 24 + hour) * 60 + minute - shift + minutes
    days, minutes_of_day = divmod(total, 24 * 60)
    year, month, day = _civil(days)
    hour, minute = divmod(minutes_of_day, 60)
    return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}Z"


def _days(year, month, day):
    """The days from 1970-01-01 to a date of the proleptic Gregorian calendar."""
    year -= month <= 2
    era = year // 400
    of_year = year - era * 400
    of_march = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5 + day - 1
    of_era = of_year * 365 + of_year // 4 - of_year // 100 + of_march
    return era * 146097 + of_era - 719468


def _civil(days):
    """The date `days` after 1970-01-01, as (year, month, day): the inverse of `_days`."""
    days += 719468
    era = days // 146097
    of_era = days - era * 146097
    of_year = (of_era - of_era // 1460 + of_era // 36524 - of_era // 146096) // 365
    of_march = of_era - (365 * of_year + of_year // 4 - of_year // 100)
    month = (5 * of_march + 2) // 153
    day = of_march - (153 * month + 2) // 5 + 1
    month += 3 if month < 10 else -9
    return of_year + era * 400 + (month <= 2), month, day


def _bare(title):
    return title.strip().rstrip(ENDS).casefold()


def _question(question):
    """A question as the state keeps it: its texts clipped, at most MOST["options"] options,
    and no number that names an option it left out. A round's question keeps the options that
    only a new plan carries out, but the one that only closes the item."""
    options = [clip(option, "option") for option in question["options"][: MOST["options"]]]
    kept = {
        "question": clip(question["question"], "question"),
        "options": options,
        "recommended": _option(question["recommended"], options),
    }
    if "closes" in question:
        kept["closes"] = _option(question["closes"], options)
    if "replans" in question:
        closes = kept.get("closes", 0)
        kept["replans"] = sorted(
            {n for n in question["replans"] if 0 < n <= len(options) and n != closes}
        )
    return kept


def _option(number, options):
    """An option's number from 1 if the question keeps that option, else 0 for none."""
    return number if 0 < number <= len(options) else 0


def _closes(question):
    """Whether a question's recommended option only closes the item."""
    return 0 < question["recommended"] == question.get("closes", 0)


def newest(rounds):
    """The number of the newest round that the state keeps a record of, or 0: a host's first
    state document may carry round numbers that count more runs than the engine's, so the
    numbers that the engine gives go on after them."""
    found = [record["round"] for record in rounds.get("fixes") or []]
    if rounds.get("lastReview"):
        found.append(rounds["lastReview"]["round"])
    return max(found, default=0)


def _most(answers, kind, first):
    """`answers` as the state keeps them: all of them, or past MOST[kind] the ones in
    `first` before the others, so that a decision reads the same."""
    if len(answers) <= MOST[kind]:
        return answers
    return sorted(answers, key=lambda answer: answer not in first)[: MOST[kind]]


# The events that a final item still takes: a reopen, and the results of what it asked for.
AFTER_END = ("reopened", "actionFinished", "actionLost")


def step(state, event, policies, check):
    """The new state and actions after `event`, and whether anything changed. `check(value,
    name, where)` tells how `value` breaks the protocol's schema `name`."""
    if state is None:
        if event["kind"] != "created":
            raise EngineError("A work item's first event must be created.")
        state = blank(event["item"])
        before = None
    else:
        if event["item"] != state["item"]:
            raise EngineError("The event is about another work item.")
        before = state
        state = copy.deepcopy(state)
    work = Step(state, policies, check)
    work.at = event.get("at")
    handler = getattr(work, f"on_{event['kind']}", None)
    if handler is None:
        raise EngineError(f"No rule for the event {event['kind']}.")
    if before is not None and (
        event["id"] in before["recentEvents"]
        or event["kind"] == "created"
        or (work.final() and event["kind"] not in AFTER_END)
        or (not work.final() and event["kind"] == "reopened")
    ):
        changed = False
    else:
        changed = handler(event)
        # Even after an event that changed nothing else, so that a repeated observation
        # catches up (docs/engine-states.md#states).
        changed = work.reconcile() or changed
    if not changed:
        return before, [], False
    if work.review_only:
        _never_writes(work.actions)
    work.s["revision"] += 1
    work.s["recentEvents"] = [*work.s["recentEvents"], event["id"]][-RECENT:]
    if fit(work.s) is None:
        raise EngineError(f"The state document passes the limit of {STATE_LIMIT} bytes.")
    # The engine never answers a state its own schema refuses, such as more pending actions
    # than `maxItems` allows when a host never reports them: it refuses the event instead.
    found = check(work.s, "state.schema.json", "state")
    if found:
        raise EngineError(f"The answer would break the state's schema: {'; '.join(found[:3])}")
    return work.s, work.actions, True


def _never_writes(actions):
    """A review-only item is never planned, changed, fixed, accepted or closed
    (docs/engine-states.md#states)."""
    for action in actions:
        if action["kind"] in (*WRITES, "close") or action.get("stage", "review") != "review":
            raise EngineError(f"A review-only item never gets {action['kind']}.")
