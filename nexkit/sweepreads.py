"""The reads of the previous sweep: loaded before a sweep, saved after it.

A sweep reads the same items as the sweep before it. The `maintain` job's sweep keeps what it
read, with each answer's ETag (`GitHub.save_reads`), in a file that a later step uploads as the
artifact `ARTIFACT`. The next sweep loads that file (`GitHub.load_reads`), so that an answer
that did not change comes back as a free `304`.

The artifact is outside data until its run passes `_problem`: the client returns its answers on
a `304` as if GitHub had sent them. Code that runs in a job can get the run's artifact token and
upload a forged file. So only a run of NexKit's own workflow on the default branch, started by
`workflow_dispatch`, counts, and only when no job outside `TRUSTED_JOBS` ran. A missing or
refused file only costs calls: the sweep reads everything.
"""

from __future__ import annotations

import io
import posixpath
import tempfile
import zipfile
from pathlib import Path

from . import github
from .autopilot import on_default_branch
from .github import GitHubError
from .usage import parse_iso

ARTIFACT = "nexkit-sweep-reads"
FILE = "nexkit-sweep-reads.json"
# The jobs of a sweep run that run no repository code and no agent.
TRUSTED_JOBS = {"item", "route", "maintain", "finish"}
# The attempts of a run whose jobs are all read: an artifact belongs to the run.
MAX_ATTEMPTS = 5

EVERYTHING = "The sweep reads everything."


def load(gh, workflow, branch):
    """Load the reads that the newest unexpired `ARTIFACT` holds, when its run passes
    `_problem`. Returns the line for the job log. Never raises for an error of GitHub or of
    the file: the sweep then reads everything."""
    try:
        found = [
            (created, artifact)
            for artifact in gh.artifacts(ARTIFACT)
            if not artifact.get("expired")
            and (created := parse_iso(artifact.get("created_at"))) is not None
        ]
        if not found:
            return "No saved reads of an earlier sweep: the sweep reads everything."
        artifact = max(found, key=lambda pair: pair[0])[1]
        run_id = (artifact.get("workflow_run") or {}).get("id")

        def refused(why):
            return f"Did not load the saved reads of run {run_id}: {why}. {EVERYTHING}"

        reason = _problem(gh, artifact, workflow, branch)
        if reason:
            return refused(reason)
        data = gh.artifact_zip(artifact["id"], github.DOWNLOAD_LIMIT)
        if len(data) > github.DOWNLOAD_LIMIT:
            return refused("the file is too long")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo(FILE)
            if info.file_size > github.DOWNLOAD_LIMIT:
                return refused("the file is too long")
            content = archive.read(info)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / FILE
            path.write_bytes(content)
            loaded = gh.load_reads(path)
        if loaded:
            return f"Loaded the saved reads of sweep run {run_id}."
        return refused("the file is not one this version reads")
    except (GitHubError, KeyError, zipfile.BadZipFile, ValueError, OSError) as exc:
        # UnicodeDecodeError is a ValueError.
        return f"Could not load the saved reads of an earlier sweep: {exc}. {EVERYTHING}"


def _problem(gh, artifact, workflow, branch):
    """Why the artifact's run is not a sweep run in which no job ran repository code, or
    None. Everything it says of the artifact and the run is outside data."""
    made = artifact.get("workflow_run") or {}
    if made.get("head_branch") != branch:
        return f"it was not made on `{branch}`"
    size = artifact.get("size_in_bytes")
    if not isinstance(size, int) or isinstance(size, bool) or size > github.DOWNLOAD_LIMIT:
        return "its size is not one this version reads"
    run_id = made.get("id")
    run = gh.workflow_run(run_id)
    found = posixpath.basename(str(run.get("path") or "").split("@")[0])
    if not workflow or found != workflow:
        return f"it is a run of `{found}`, not of `{workflow}`"
    if run.get("head_branch") != branch or not on_default_branch(gh, run):
        return f"the run did not run on `{branch}`"
    if run.get("event") != "workflow_dispatch":
        return f"the run was started by `{run.get('event')}`, not by `workflow_dispatch`"
    attempts = run.get("run_attempt") or 1
    if not isinstance(attempts, int) or attempts > MAX_ATTEMPTS:
        return f"the run has more than {MAX_ATTEMPTS} attempts"
    for attempt in range(1, attempts + 1):
        for job in gh.attempt_jobs(run_id, attempt):
            name = str(job.get("name") or "").split(" / ")[-1]
            if name not in TRUSTED_JOBS and job.get("conclusion") != "skipped":
                return f"its job `{name}` did not skip"
    return None


def save(gh, path):
    """Save the reads of `gh` to the file `path`, for the next sweep. Returns the line for
    the job log. Never raises for an error of the write."""
    try:
        if gh.save_reads(path):
            return "Saved the sweep's reads for the next sweep."
        return "Did not save the sweep's reads: the file would be longer than the limit."
    except OSError as exc:
        return f"Could not save the sweep's reads: {exc}"
