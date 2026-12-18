"""The one sender of every dispatch of NexKit's own workflow.

Each `workflow_dispatch` that NexKit sends to its own workflow goes through `send`. It always
asks GitHub for the run it started, keeps a record of what it sent, and names the kind of the
dispatch from the table `KINDS`. `tests/test_dispatches.py` fails on a call in `nexkit/` that
dispatches without it, unless the function holding the call is in `OUTSIDE`.

`watch` is the other half. At the end of its work, a job that sent a sweep, a `step` run or a
waiting run checks each of them for about 3 minutes. GitHub sometimes ends a dispatch as a
completed run that lists no job at all. Every run that started lists the workflow's `item` job
at once, even while it waits in a queue, so such a run never started. The job sends it once
more with the same inputs. `SECOND_LOSS` decides what follows a second loss, kind by kind.

`never_started` is that test, and it is public: the sweep also uses it for the command that each
of its `step` runs started (`maintain.watch_starts`), and `autopilot.assess` for the command
whose run a sweep finds ended (`_lost`), which then starts only once more.
"""

from __future__ import annotations

import time
from contextlib import contextmanager

from .github import GitHubError

SWEEP = "sweep"
STEP = "step"
WAITING = "waiting run"
RESUME = "resume"
START = "command start"
ROUND = "automatic round"
CONFLICTS = "conflict round"
UPDATE_REVIEW = "review after a branch update"
PUSH_REVIEW = "review after a push"
REFUSED_SWEEP = "refused-command sweep"
FINISH_SWEEP = "finish sweep"

KINDS = (
    SWEEP,
    STEP,
    WAITING,
    RESUME,
    START,
    ROUND,
    CONFLICTS,
    UPDATE_REVIEW,
    PUSH_REVIEW,
    REFUSED_SWEEP,
    FINISH_SWEEP,
)

# Functions that dispatch a workflow that is not NexKit's own, with the reason.
OUTSIDE = {
    "report.after_merge": "the workflows of merge.after_workflows, which are not NexKit's",
}

# How long `watch` looks: `WATCH_TRIES` looks, `WATCH_POLL` seconds apart, about 3 minutes.
WATCH_TRIES = 12
WATCH_POLL = 15


class Lost(Exception):
    """A watched run that GitHub never started, sent twice. `lines` is what the watch logged."""

    lines: list[str] = []


# What this process sent, oldest first. It lives in the job's memory only (D1).
_SENT: list[dict] = []


def send(gh, workflow, ref, inputs, kind):
    """Dispatch `workflow` on `ref` with `inputs` as a `kind` of dispatch. Returns
    `{run_id, url}` of the run GitHub started: both are None when GitHub says nothing, as on
    older GitHub Enterprise Server. A `GitHubError` goes through and records nothing."""
    if kind not in KINDS:
        raise ValueError(kind)
    found = gh.dispatch(workflow, ref, inputs, run_details=True) or {}
    run = {"run_id": found.get("workflow_run_id"), "url": found.get("html_url")}
    _SENT.append({"kind": kind, "workflow": workflow, "ref": ref, "inputs": dict(inputs), **run})
    return run


def sent():
    """A copy of the record of what this process sent."""
    return [dict(entry) for entry in _SENT]


def forget():
    """Clear the record."""
    _SENT.clear()


@contextmanager
def scope():
    """Run a job with a record of its own: it hides the outer record and puts it back after."""
    saved = _SENT[:]
    _SENT.clear()
    try:
        yield
    finally:
        _SENT[:] = saved


def _outage(gh, cfg, entry):
    return (
        f"GitHub never started the {entry['kind']} it was sent twice, as in an outage of "
        f"GitHub Actions: {entry['url'] or 'no link'}"
    )


def left(entry):
    """The line for a step lost twice that a later sweep sends again."""
    number = entry["inputs"].get("number")
    return f"GitHub never started the step for #{number} twice: a later sweep handles it"


def _step_lost(gh, cfg, entry):
    """A step lost twice makes its issue wait for a person (`autopilot.step_lost`) when there is
    a configuration, and otherwise is left to the next sweep. Returns lines."""
    if cfg is None:
        return [left(entry)]
    from . import autopilot  # autopilot imports this module

    return autopilot.step_lost(gh, cfg, entry)


# What follows a kind's second loss: a function of the configuration, which is None when the job
# has none, and of the lost run's record, that returns a line or a list of lines.
# `_outage` also fails the job. Kinds outside the table are never watched.
SECOND_LOSS = {
    SWEEP: _outage,
    REFUSED_SWEEP: _outage,
    FINISH_SWEEP: _outage,
    WAITING: _outage,
    STEP: _step_lost,
}


def never_started(gh, run_id):
    """None while the run may still start, False when it started, True when it never did.
    The status is read before the jobs: the jobs of a completed run do not change, so a run
    that finished between the two reads cannot look lost."""
    run = gh.workflow_run(run_id)
    if gh.attempt_jobs(run_id, 1):
        return False
    return True if (run or {}).get("status") == "completed" else None


def watch(gh, tries=WATCH_TRIES, delay=WATCH_POLL, cfg=None):
    """Check each sweep, step and waiting run this process sent, and send a lost one once
    more. Returns the lines to print. Raises `Lost` when a run whose `SECOND_LOSS` entry is
    `_outage` was lost twice. A run still queued after the last look is left to a later sweep."""
    lines, failed = [], []
    watching = [(e, True) for e in sent() if e["kind"] in SECOND_LOSS and e["run_id"]]
    for look in range(tries):
        if not watching:
            break
        if look:
            time.sleep(delay)
        still = []
        for entry, first in watching:
            kind, run_id = entry["kind"], entry["run_id"]
            try:
                lost = never_started(gh, run_id)
            except GitHubError as exc:
                lines.append(f"Could not read the {kind} run {run_id}: {exc}")
                continue
            if lost is None:
                still.append((entry, first))
            elif lost and first:
                try:
                    run = send(gh, entry["workflow"], entry["ref"], entry["inputs"], kind)
                except GitHubError as exc:
                    lines.append(f"Could not send the {kind} run {run_id} again: {exc}")
                    continue
                lines.append(f"GitHub never started the {kind} run {run_id}: sent it once more.")
                if run["run_id"]:
                    still.append(({**entry, **run}, False))
            elif lost:
                handler = SECOND_LOSS[kind]
                found = handler(gh, cfg, entry)
                lines.extend([found] if isinstance(found, str) else found)
                if handler is _outage:
                    failed.append(entry)
        watching = still
    for entry, _ in watching:
        lines.append(
            f"The {entry['kind']} run {entry['run_id']} has not started: a later sweep handles it."
        )
    if failed:
        kinds = ", ".join(sorted({e["kind"] for e in failed}))
        exc = Lost(
            f"GitHub never started the {kinds} that this job sent twice, as in an outage of "
            "GitHub Actions. The hourly run sends the next sweep."
        )
        exc.lines = lines
        raise exc
    return lines
