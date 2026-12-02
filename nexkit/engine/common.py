"""What the engine's rules share: constants, `EngineError`, `blank` and the functions that read no
state."""

from __future__ import annotations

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
