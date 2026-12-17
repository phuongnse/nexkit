"""The one sender of every dispatch of NexKit's own workflow.

Each `workflow_dispatch` that NexKit sends to its own workflow goes through `send`. It always
asks GitHub for the run it started, keeps a record of what it sent, and names the kind of the
dispatch from the table `KINDS`. `tests/test_dispatches.py` fails on a call in `nexkit/` that
dispatches without it, unless the function holding the call is in `OUTSIDE`.
"""

from __future__ import annotations

SWEEP = "sweep"
STEP = "step"
WAITING = "waiting run"
RESUME = "resume"
START = "command start"
ROUND = "automatic round"
CONFLICTS = "conflict round"
UPDATE_REVIEW = "review after a branch update"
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
    REFUSED_SWEEP,
    FINISH_SWEEP,
)

# Functions that dispatch a workflow that is not NexKit's own, with the reason.
OUTSIDE = {
    "report.after_merge": "the workflows of merge.after_workflows, which are not NexKit's",
}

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
