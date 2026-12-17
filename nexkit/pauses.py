"""The waits that end by themselves because a limit reset, and every text that shows one.

One table, keyed by the `for` of the engine's wait (`waits[].for` of the state schema), holds
the name of each limit for people, the opening of the paused line, the pending status and how
its reset is read. The paused line, the pending status, the "Resumed ..." note and the Why of
the resumed round are all built from a row, so a new limit is one new `for` value and one new
row. Standard library only, apart from the time format of `usage`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from .usage import shown


@dataclass(frozen=True)
class Pause:
    """One limit. `name` is how a sentence names it, `term` the words every text of it holds,
    `opening` starts the paused line, `every` is its opening when several agents stopped (or
    None), `status` the pending status, and `reset` where its reset time is read from: `cli`
    (the CLI's own message) or `github` (the record of GitHub's reset)."""

    name: str
    term: str
    opening: str
    every: str | None
    status: str
    reset: str


PAUSES = {
    "usageLimit": Pause(
        "the usage limit",
        "usage limit",
        "The agent stopped at the account's usage limit",
        "Every agent stopped at its usage limit",
        "Paused at the agent's usage limit",
        "cli",
    ),
    "githubLimit": Pause(
        "GitHub's API rate limit",
        "GitHub's API rate limit",
        "GitHub's API rate limit stopped this run's report",
        None,
        "Paused at GitHub's API rate limit",
        "github",
    ),
}
# What a bare `resume` and a record without `for` mean.
DEFAULT = "usageLimit"

# The other `for` values of a wait, none of which is a stop that shows as paused until a limit
# resets, each with the reason.
NOT_STOPS = {
    "start": "a command held back until its start time, which no limit set",
    "time": "a run again after a transient error, which `report.RETRY_LINE` shows and "
    "`retry N` labels",
    "blocker": "a wait for another issue to finish, which autopilot shows as its reason",
    "parts": "a wait for the sub-issues of an issue, which autopilot shows as its reason",
    "baseFailure": "a wait for the base branch's own failing checks, which a fix round shows",
    "requiredChecks": "a wait for the required checks of the pull request to pass",
}


def known(value) -> str | None:
    """The key of `PAUSES` that `value` names, in any letter case, or None."""
    text = str(value or "").strip().lower()
    return next((key for key in PAUSES if key.lower() == text), None)


def of_run(run) -> str:
    """The limit that stopped a run: its resume record's `for` when that is a row, else
    `githubLimit` for a run that a rate limit stopped before records named their limit, else
    the usage limit."""
    resume = run.get("resume")
    key = known(resume.get("for")) if isinstance(resume, dict) else None
    if key:
        return key
    return "githubLimit" if run.get("limited") else DEFAULT


def paused_line(key, command, until, known_reset, detail="", every=False, reset_at=None) -> str:
    """The ⏸️ line of a run that stopped at limit `key`. `command` is the command that runs
    again, as the caller shows it. With `until`, NexKit runs it again then, and says so when
    the reset is not `known_reset`. Without, a person comments it after the reset at `reset_at`.
    `detail` is the CLI's own message and `every` says that every agent stopped."""
    row = PAUSES[key]
    message = f"⏸️ {(every and row.every) or row.opening}"
    if detail:
        message += f": {detail}"
    message = message.rstrip(": ") + "."
    if not until:
        known = known_reset and reset_at
        reset = f"It resets at {shown(reset_at)}." if known else "The reset time is unknown."
        return f"{message} {reset} Comment {command} after the reset to continue."
    if known_reset:
        message += f" NexKit runs {command} again after it resets, at {shown(until)}."
    else:
        message += (
            f" NexKit could not read when it resets, so it runs {command} again after "
            f"{shown(until)}."
        )
    return f"{message} A new command here replaces this."


def status(key, until=None) -> str:
    """The pending status description of a round that waits for limit `key` to reset."""
    return PAUSES[key].status + (f"; resumes after {shown(until)}" if until else "")


def resumed_note(key, command, link) -> str:
    """What the paused run's comment says once `command` runs again in `link`."""
    return f"Resumed {command} in {link} after {PAUSES[key].name}."


def unknown_reset(cfg, now):
    """When to run a command again after a limit whose reset NexKit could not read."""
    return now + timedelta(minutes=cfg["usage_limit"]["retry_minutes"])
