"""What the engine's rules share: constants, `EngineError`, `blank` and the functions that read no
state."""

from __future__ import annotations

from datetime import UTC, datetime

from ..protocol.size import MOST, clip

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
# The waits for a limit's reset: an agent's usage limit and GitHub's API rate limit.
LIMITS = ("usageLimit", "githubLimit")
# The waits that a tick ends: those for a time.
TIMED = ("time", *LIMITS, "requiredChecks")
# The states that are not final: a marker that only a final state ends stays in each of them.
OPEN = (
    "new",
    "planning",
    "awaitingApproval",
    "working",
    "fixing",
    "checking",
    "reviewing",
    "ready",
    "accepting",
    "failed",
    "split",
)
# The states of a fix round: the marker of an automatic round under way stands only until its
# checks or review judge it.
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
# left to do then. `reviseSplits` is off. When on, a writer's change to a split item plans it
# again, and the new plan adds, changes and drops its parts, or waits for a person in `split`
# when it cannot.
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
    "reviseSplits": False,
}
# The policies read as the host gives them at each step, even in a round that keeps the others
# as it started with them: the state keeps none of the waits, the budgets or the agents, so a
# change to one applies to the next run. A run's budget, agent, model and effort are read the
# same way, so a lowered budget or another model applies to the next run.
NOW = ("lostWaits", "budgets", "agents")
# The policies a round keeps. A round never reads a parent's end or `reviseSplits`: only a split
# parent does, and a parent is never in a round.
KEPT = tuple(
    name for name in DEFAULTS if name not in ("parentEnd", "reviseSplits") and name not in NOW
)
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
# What a change waits for that has a writer's change of requirements no round carried onto it
# yet: the accept does not run, and a fix round carries the change on first.
REQUIREMENTS = (
    "The requirements changed, and a fix round carries them onto the change before its accept."
)
# What `Step.setup_update` gives for a fix run's `setup` stop that is not observed behind its base:
# no reason for the step's answer to name (`updateWithheld`), so it is never sent.
NOT_BEHIND = "notBehind"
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
    # A conflict round is under way that `conflicts` does not hold yet. `Step.finished_runAgent`
    # counts it when its agent gave a result (`Step.end_round`). Every move ends it, and one
    # that finds it still set ends a round whose agent gave no result, which counts nothing.
    # It comes before the markers of fix rounds, whose ending counts whatever round is under way.
    ("rounds", "conflictRound"): ((), None),
    # Stored before state schema 7: the round under way is counted already, and gives its count
    # back when it did not run. The engine no longer sets it (`Step.end_round`).
    ("rounds", "automatic"): (COUNTING, None),
    # The round is counted when it ends (`Step.end_round`).
    ("rounds", "toCount"): (COUNTING, None),
    ("rounds", "fixRound"): (("fixing",), None),
    # The next checks, a base failure or checks that never ran end it (`Step.repeats`).
    ("rounds", "repeated"): (None, None),
    # Nothing removes these four: they stay for the item's whole life, so that a second plan
    # that is too large goes to a person (`Step.split_or_ask`).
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
    # A new run, through `Step.forget_retries`, ends the count of transient stops (`Step.run`).
    ("again", "transient"): (None, None),
    # Finished work, or a person's request, ends each of these (`Step.forget_lost`).
    ("again", "lost"): (None, None),
    ("again", "once"): (None, None),
    # A run that waited for a person's request runs again as theirs, once (`Step.resume`).
    ("again", "person"): ((), None),
    # The first change that came during a plan or implement round on an item with no change.
    # A plan run clears it (`Step.run`); only a final state ends it, `failed` and `split` too.
    ("waitingChange",): (OPEN, None),
    # A writer's change of requirements on an item with a change, which no round carried onto it
    # yet. A round that started after it clears it when it publishes (`Step.finished_publish`),
    # a split drops it with the change (`Step.start_split`), and only a final state ends it
    # otherwise, `failed` too.
    ("requirementsChanged",): (OPEN, None),
}
# Each budget in `rounds`, with the policy that limits it. Only `Step.end_round` raises one, when
# a round ended and ran.
BUDGETS = {"counted": "fixRounds", "conflicts": "conflictRounds", "updates": "conflictRounds"}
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
        "schemaVersion": 9,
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


def observation(fields):
    """The observation that `fields`, an event or a result's, hold as the state keeps it:
    `behind` and `acceptable` only when they are true."""
    found = {key: fields[key] for key in OBSERVED}
    for key in ("behind", "acceptable"):
        if fields.get(key):
            found[key] = True
    return found


def read_time(text, field):
    """`text`, the time of `field`, as an aware UTC `datetime` of whole seconds. The one form is
    `YYYY-MM-DDTHH:MM:SS(.d{1,9})?Z` in UTC: a fraction of a second is cut off, never rounded.
    Any other text is refused with an error that names `field`."""
    fail = EngineError(
        f"{field} {text!r} is not a time of the form YYYY-MM-DDTHH:MM:SSZ in UTC, "
        "with an optional fraction of a second that the engine cuts off."
    )
    if not isinstance(text, str) or not text.isascii() or len(text) < 20:
        raise fail
    digits = (0, 1, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18)
    marks = {4: "-", 7: "-", 10: "T", 13: ":", 16: ":"}
    rest = text[19:]
    fraction = rest[1:-1]
    if (
        not all(text[i].isdigit() for i in digits)
        or any(text[i] != mark for i, mark in marks.items())
        or not rest.endswith("Z")
        or (rest != "Z" and not (rest[0] == "." and fraction.isdigit() and len(fraction) <= 9))
    ):
        raise fail
    try:
        return datetime.fromisoformat(text[:19]).replace(tzinfo=UTC)
    except ValueError:
        raise fail from None


def write_time(moment):
    """`moment`, an aware UTC `datetime`, as the protocol writes a time: whole seconds and `Z`.
    It does not use `strftime`, which does not pad a year below 1000."""
    return moment.replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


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
