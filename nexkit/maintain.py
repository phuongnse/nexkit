"""Work that follows from events other than commands, and the closing of a pull request
whose base branch already holds its change, instead of its command. No agent runs here.

`route` turns those events into the `maintain` action, and the `maintain` job runs it. The
job holds write tokens for issues, pull request comments and workflow dispatches, but never
checks out or executes repository code and never receives an agent credential.
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import time
import zipfile
from datetime import UTC, datetime, timedelta

from . import autopilot, dispatches, pauses, progress, route
from .autopilot import in_repository
from .config import DEFAULTS, setting
from .github import GitHubError
from .route import (
    APPROVAL,
    BRANCH_PREFIX,
    CALLS,
    CALLS_PATTERN,
    CRITERIA,
    HELD,
    HELD_WAIT,
    ISSUE_COMMANDS,
    LIMITED,
    NEEDS_WRITE,
    PART_ENDED,
    PR_COMMANDS,
    RESUMED,
    RUN_ID,
    STOPPED,
    implementing,
    issue_from_branch,
    moved_head,
    parse_command,
    resume_kind,
    resume_of,
)
from .runtimes import DEFAULT_AGENT
from .state import (
    CONTINUED,
    FAILURE,
    MAX_PASSED,
    NOTHING_DONE,
    PAUSED,
    RUNNING,
    SUCCESS,
    SUPERSEDED,
    bot_record,
    by_bot,
    confirmed_criteria,
    criteria_boxes,
    latest_plan,
    next_round,
    passed_checks,
    plan_comments,
    read_state,
    render_run,
    run_body,
    run_comments,
    with_run,
)
from .usage import PAUSE_WINDOW, iso, parse_iso

# Each task runs only when one of its configuration keys is on; one without keys always
# runs.
TASKS = {
    "parents": ("close_parent_issues", "autopilot.enabled"),
    # The run of a part's end in its parent's queue: it only stores the end in the parent's
    # state, which no setting gates, since the part's run sent it.
    "part_ended": (),
    "schedule": (
        "usage_limit.resume",
        "retry.wait_minutes",
        "conflicts.auto_resolve",
        "autopilot.enabled",
    ),
    "resume": ("usage_limit.resume", "retry.wait_minutes"),
    # Paused work that came due, started in the item's queue: the `step` that the run above
    # and the schedule send for it.
    "resumed": ("usage_limit.resume", "retry.wait_minutes"),
    "conflicts": ("conflicts.auto_resolve",),
    # An issue opened, reopened or milestoned, or a milestone closed.
    "autopilot": ("autopilot.enabled",),
    # The run that looks at every issue in scope (nexkit/autopilot.py) and at every pull
    # request that conflicts with its base branch.
    "sweep": ("autopilot.enabled", "conflicts.auto_resolve"),
    # One issue's step, in the issue's queue (`autopilot.step`).
    "step": ("autopilot.enabled",),
    # A run of another workflow finished, such as one of merge.after_workflows or
    # autopilot.watch_workflows.
    "ci": ("autopilot.enabled",),
    # `route` refused a command that NexKit started by itself.
    "lost": ("autopilot.enabled",),
    # A round on a pull request whose base branch already holds its change.
    "on_base": (),
    # A writer's `/nexkit plan` or `/nexkit go` that picks the option that only closes
    # the issue.
    "close_answer": (),
    # A writer's `/nexkit trust` on an issue.
    "trust": ("autopilot.enabled",),
    # A writer's `/nexkit split` on an issue: the parts of a split done by hand. No setting
    # gates it, since only the final close depends on `close_parent_issues`.
    "split": (),
    # A writer's approval of a NexKit pull request whose merge GitHub refused, or whose
    # review found checklist items not met that a person decides: the run of the approval
    # itself, which only sends a `step` into the item's queue.
    "approval": ("merge.auto", "review.checklist"),
    # The merge of that approval, in the item's queue: the `step` that carries its note.
    "approved": ("merge.auto", "review.checklist"),
    # A writer's edit of the plan comment: the run of the edit, which only sends a `step` into
    # the item's queue when the ticks confirm every criterion the review could not verify.
    "criteria": ("merge.auto",),
    # The merge of those confirmations, in the item's queue: the `step` that carries its note.
    "confirmed": ("merge.auto",),
    # A writer's command that GitHub's rate limit stopped in `route`: the job of the same run
    # that pauses it until the reset and starts it again (`limited_command`). The setting
    # that gates it, `usage_limit.resume`, is read in `route.limited_stop`, so the task never
    # comes up with the setting off.
    LIMITED: (),
    # A person's approval, confirmation or plan edit that a transient GitHub error stopped in
    # `route`: the job of the same run that shows a waiting line, sleeps and carries the action
    # on once (`held_action`). The settings of the action it carries on gate it there, since
    # `route` stopped before it could read them: `STOPPED` names the task.
    HELD: (),
}
UNDECIDED = "<!-- nexkit:parent-undecided -->"
UNFILED = "<!-- nexkit:parent-unfiled -->"
CLOSED = "<!-- nexkit:parent-closed -->"
HOW = {"completed": "completed", "not_planned": "not planned", "duplicate": "duplicate"}
# The `resume` dispatch: a run that waits for paused commands to come due and sends a `step`
# into the item's queue for each, which starts it. Its `number` input is not a number, so
# `nexkit item` names it `resume`, which gives it a concurrency group of its own, and it never
# holds up a command on an issue or pull request, nor writes an item's state.
WAIT_INPUTS = {"command": "resume", "number": "resume", "note": "", "auto": "false"}
# The log line of a resume's step that was sent, which `tests.support.play_resume` plays.
RESUME_SENT = "Sent a resume step to "
# How often a waiting run looks again for runs that paused while it waits.
POLL = timedelta(minutes=10)
# How long after its resume time a command that is still paused counts as carried by no waiting
# run: a live one resumes it within its `POLL`, and this leaves a margin of five minutes. A sweep
# then starts the waiting run itself (`autopilot._resume_overdue`).
OVERDUE = POLL + timedelta(minutes=5)
# What the log of a waiting run that GitHub stopped twice says comes next.
NEXT_SWEEP = "The next sweep or the schedule resumes what is due."
# How often, and how many times in all, a sweep looks whether a run ended: the run whose
# report did not finish that asked for it, or the `step` runs it sent, before it goes on.
END_POLL = 10
END_TRIES = 30
# How many of a pull request's own commits, and of the files they changed, NexKit reads to
# find the commit of the base branch that brought the same change.
OWN_COMMITS = 10
OWN_FILES = 10
# The jobs of a round's checks.
CHECK_JOBS = {"shards", "verify", "combine"}
# The jobs of a round that a move of the base branch can leave without a purpose: its checks and
# its review, whose agent time goes to a head that cannot merge. A round in any other job goes
# on: its agent time, patch and report are worth more.
STOP_JOBS = CHECK_JOBS | {"review"}
# How long, and how often, an update of a branch waits for GitHub to move its head.
UPDATE_WAIT = 5
UPDATE_TRIES = 6
# The outcome of a round whose next round did not start after NexKit stopped its checks or review
# (`state.SUPERSEDED` is the outcome of one that did).
STOP_FAILED = "stop_failed"
STOP_FAILED_REASON = autopilot.person(
    "merge the base branch into the pull request's branch yourself, resolving any conflict, "
    "then comment `/nexkit review`",
    "NexKit stopped the round after the base branch moved, but could not start the next round",
)
ON_BASE_FAILED_NEED = (
    "close the pull request and its issue yourself",
    "the base branch already holds this change, but GitHub refused NexKit's close",
)
ON_BASE_FAILED = autopilot.person(*ON_BASE_FAILED_NEED)
# The most branches of closed work a sweep deletes, so that the first sweep after a backlog
# stays short, and what marks its comment about a branch it could not delete.
STALE_BRANCHES = 3
BRANCH_KEPT = "<!-- nexkit:branch-kept -->"


def enabled(task, cfg):
    return not TASKS[task] or any(setting(cfg, path) for path in TASKS[task])


def _closed_as(issue):
    return HOW.get(issue.get("state_reason") or "", "closed")


def close_parents(gh, cfg, number):
    """After issue `number` closed: close its parent when every sub-issue of the parent is
    closed and at least one was completed, then do the same for that parent's parent. At each
    level the engine decides (`close_parent`).

    A parent whose sub-issues were all closed as not planned stays open with a note for a
    person. Returns one line per parent that NexKit closed or left a note on."""
    lines, seen = [], {number}
    while True:
        parent = gh.parent_issue(number)
        if not parent or parent["number"] in seen or parent.get("state") != "open":
            return lines
        if not in_repository(gh, parent):
            return lines
        part, number = number, parent["number"]
        seen.add(number)
        found, closed = close_parent(gh, cfg, number, part)
        lines += found
        if not closed:
            return lines


def _last_closed(subs):
    """The closed sub-issue of `subs` that closed last, or the one with the highest number
    when GitHub gives no time."""
    return max(
        (sub for sub in subs if sub.get("state") == "closed"),
        key=lambda sub: (sub.get("closed_at") or "", sub["number"]),
    )["number"]


def close_parent(gh, cfg, number, part=None):
    """Close the parent issue `number` when every sub-issue of it is closed and at least
    one was completed, with one `parent-closed` comment, however many runs and sweeps try
    it. `part` is the sub-issue that ended, or None for the one that closed last. The engine
    decides whether the parent ends (`host.part_ended`), and the parent stays open when it
    answers `stays` or refuses. Returns (lines, whether NexKit closed it now). Without a
    completed sub-issue, or with fewer sub-issues than its latest plan lists parts, the
    parent stays open with a note for a person."""
    from . import host  # host imports this module

    subs = gh.sub_issues(number)
    if not subs:
        return [], False
    if part is None:
        if all(sub.get("state") == "open" for sub in subs):
            return [], False
        part = _last_closed(subs)
    found = next((sub for sub in subs if sub["number"] == part), None)
    if found and found.get("state") == "open":
        return [], False
    # A list that GitHub has not caught up with may miss the part, which has closed.
    state = autopilot.part_end(found or gh.issue(part)) or "accepted"
    try:
        # A preview: only the `step` run of the parent's group stores the parent's state.
        answer = host.part_ended(gh, cfg, number, subs, part, state)
    except host.Refused as error:
        why = autopilot.logged(error)
        return [f"Left #{number} as it is: NexKit's engine refused to decide: {why}"], False
    if answer == "stays":
        return [], False
    listing = "\n".join(f"- #{sub['number']}: {_closed_as(sub)}" for sub in subs)
    missing = autopilot.unfiled(gh, number, subs)
    if missing:
        _note_once(
            gh,
            number,
            UNFILED,
            f"Every sub-issue of this issue is closed:\n\n{listing}\n\nNexKit leaves this "
            f"issue open: {missing}. A person should open the parts that are missing as "
            "sub-issues of it, or close it once its work is done.",
        )
        return [f"Left #{number} open: it has fewer sub-issues than its plan lists parts."], False
    if answer == "person":
        _note_once(
            gh,
            number,
            UNDECIDED,
            f"Every sub-issue of this issue is closed, but none was completed:\n\n{listing}"
            "\n\nNexKit leaves this issue open. A person should decide whether to close it.",
        )
        return [f"Left #{number} open: none of its sub-issues was completed."], False
    # Sub-issues closed together start one run each, and a sweep may try it too; only the
    # first closes the parent.
    if gh.issue(number).get("state") != "open":
        return [], False
    if not close_or_find_closed(gh, number):
        # Another request closed it between the read above and this close: another run,
        # which comments, or a person, about whose close NexKit says nothing.
        return [], False
    # After the close, so that only a run whose close went through comments. The latest
    # comment guards a run whose close went through after another's.
    latest = gh.comments(number)[-1:]
    if not (latest and bot_record(latest[0]) and latest[0]["body"].startswith(CLOSED)):
        gh.comment(
            number,
            f"{CLOSED}\nNexKit closed this issue because all its sub-issues are "
            f"closed:\n\n{listing}",
        )
    return [f"Closed #{number} as completed: all its sub-issues are closed."], True


def send_part_end(gh, number, workflow, ref):
    """After sub-issue `number` closed: send its end to its parent's queue, a `step` whose run
    stores it in the parent's state (`record_part_end`), since only the run of the item's group
    writes that state. Sends nothing for an issue with no parent in this repository. Returns
    lines for the log; a dispatch that fails becomes a line."""
    try:
        parent = gh.parent_issue(number)
        if not parent or not in_repository(gh, parent):
            return []
        note = PART_ENDED.format(number)
        autopilot.request_step(gh, workflow, ref, parent["number"], note=note, auto="false")
    except GitHubError as exc:
        return [f"Could not send the end of #{number} to its parent's queue: {exc}"]
    return [f"Sent the end of #{number} to #{parent['number']}'s queue."]


def record_part_end(gh, cfg, decision):
    """In the queue of the parent issue `decision["issue"]`: decide the end of its sub-issue
    `decision["part"]` on the parent's stored state and store the answer
    (`host.part_ended`). It reads the part back from GitHub, which must be a closed sub-issue
    of the parent, and writes nothing else on GitHub. Returns lines for the log."""
    from . import host  # host imports this module

    parent, part = decision["issue"], decision["part"]
    found, issue = gh.parent_issue(part), gh.issue(part)
    if not found or found["number"] != parent or issue.get("state") != "closed":
        return [f"#{part} is not a closed sub-issue of #{parent}: nothing is recorded."]
    state = autopilot.part_end(issue) or "accepted"
    try:
        subs = gh.sub_issues(parent)
        answer = host.part_ended(gh, cfg, parent, subs, part, state, write=True)
    except host.Refused as error:
        why = autopilot.logged(error)
        return [f"Recorded nothing for #{part}: NexKit's engine refused to decide: {why}"]
    # The part's run closed the parent before it sent this, so the parent's `close` is done.
    _close_done(gh, cfg, parent)
    return [f"Recorded the end of #{part} in #{parent}'s state: {answer}."]


def _close_done(gh, cfg, number):
    """In the queue of issue `number`: store the result of the `close` that its state holds,
    when GitHub shows it closed (`host.close_done`). It adds nothing to the log: a run that
    cannot read or store it leaves the close pending, which the issue's own `issues: closed`
    run reports again."""
    from . import host  # host imports this module

    try:
        host.close_done(gh, cfg, number)
    except (GitHubError, host.Refused):
        pass


def close_or_find_closed(gh, number, reason="completed"):
    """Close issue `number`. Returns True when NexKit closed it, False when the close failed
    but the issue is closed now: mostly another request closed it at the same moment, which
    GitHub answers with `422` ("closed by another request"); rarely NexKit's own close went
    through behind a server error. GitHub closes the issue of a merged
    pull request through its `Closes` line a moment after the merge, and the runs of
    sub-issues closed together each try their parent. Raises the error of any other
    failure."""
    try:
        gh.close_issue(number, reason)
        return True
    except GitHubError as exc:
        error = exc
    try:
        if gh.issue(number).get("state") == "closed":
            return False
    except GitHubError:
        pass
    raise error


def closed_line(number, by_nexkit):
    """The line for a round's comment after `close_or_find_closed` closed an issue as
    completed, or found it closed."""
    if by_nexkit:
        return f"Closed #{number} as completed."
    return f"#{number} is closed: it closed at the same moment as NexKit's close."


def _note_once(gh, number, marker, text):
    """Comment `text` on issue `number` after `marker`, unless NexKit commented that note
    there already: the runs of parts that closed together, and a sweep's mention between
    them, leave one. A note about other sub-issues is a new one."""
    body = f"{marker}\n{text}"
    if not any(bot_record(c) and c.get("body") == body for c in gh.comments(number)):
        gh.comment(number, body)


def close_parents_safely(gh, cfg, number):
    """`close_parents` for a run that must not fail because of it: errors become a line."""
    try:
        return close_parents(gh, cfg, number)
    except GitHubError as exc:
        return [f"Could not check the parent issue of #{number}: {exc}"]


def delete_head_branch(gh, pr):
    """Delete the head branch of a pull request that NexKit merged or closed, when the
    repository deletes head branches on merge, in case GitHub has not done it by itself.
    Only a NexKit branch of this repository goes, never the base branch, nor one that another
    open pull request targets or comes from, which its deletion would close. Returns lines
    for the round's comment. A failure leaves the merge or the close as it is."""
    branch = ""
    try:
        if not gh.deletes_merged_branches():
            return []
        pull = gh.pull(pr)
        head = pull.get("head") or {}
        branch = head.get("ref") or ""
        own = (head.get("repo") or {}).get("full_name") == gh.repository
        base = (pull.get("base") or {}).get("ref")
        if not own or not branch.startswith(BRANCH_PREFIX) or branch == base:
            return []
        targeting = ", ".join(f"#{found['number']}" for found in gh.pulls_into(branch))
        if targeting:
            return [f"Kept branch `{branch}`, the base branch of {targeting}."]
        others = [found["number"] for found in gh.open_pulls(branch) if found["number"] != pr]
        if others:
            listed = ", ".join(f"#{number}" for number in others)
            return [f"Kept branch `{branch}`, the head of {listed}."]
        gh.delete_branch(branch)
    except GitHubError as exc:
        name = f"branch `{branch}`" if branch else "the branch"
        return [f"Could not delete {name}: {exc}. It stays; delete it yourself."]
    return [f"Deleted branch `{branch}`."]


def _stale(gh, name, sha, number):
    """Whether the NexKit branch `name` at `sha` is left over from closed work: issue
    `number` is closed, each of its pull requests is closed or merged and one of them ended
    at `sha`, and no open pull request targets it. A closed pull request keeps its commits,
    so a person can restore such a branch from it; a branch without one, or that moved
    since, may hold work that nothing else keeps."""
    issue = gh.issue(number)
    if issue.get("state") != "closed" or "pull_request" in issue:
        return False
    pulls = [
        pull
        for pull in gh.head_pulls(name)
        if ((pull.get("head") or {}).get("repo") or {}).get("full_name") == gh.repository
    ]
    if any(pull.get("state") == "open" for pull in pulls):
        return False
    return sha in {pull["head"].get("sha") for pull in pulls} and not gh.pulls_into(name)


def _reported(gh, number, name):
    """Whether NexKit said on issue `number` that it could not delete the branch `name`."""
    return any(
        bot_record(c) and (c.get("body") or "").startswith(BRANCH_KEPT) and f"`{name}`" in c["body"]
        for c in gh.comments(number)
    )


def delete_stale_branches(gh, limit=STALE_BRANCHES):
    """Delete up to `limit` NexKit branches left over from closed work (see `_stale`), when
    the repository deletes head branches on merge. A branch NexKit could not delete gets a
    comment on its issue, once, and stays until a person acts. Returns lines for the log."""
    try:
        if not gh.deletes_merged_branches():
            return []
        branches = gh.branches_like(BRANCH_PREFIX)
    except GitHubError as exc:
        return [f"Could not list NexKit's branches: {exc}"]
    lines, tried = [], 0
    for name, sha in branches:
        number = issue_from_branch(name)
        if number is None or tried >= limit:
            continue
        try:
            if not _stale(gh, name, sha, number) or _reported(gh, number, name):
                continue
            tried += 1
            try:
                gh.delete_branch(name)
                lines.append(f"Deleted branch `{name}` of closed #{number}.")
            except GitHubError as exc:
                text = (
                    f"NexKit could not delete branch `{name}`: {exc}. It stays; delete it yourself."
                )
                gh.comment(number, f"{BRANCH_KEPT}\n{text}")
                lines.append(text)
        except GitHubError as exc:
            if exc.status != 404:
                lines.append(f"Could not check branch `{name}`: {exc}")
    return lines


def holding_commit(gh, pr, merge_base):
    """The commit of the base branch that brought the change of pull request `pr`, which
    changes nothing since it merged `merge_base`, or None when NexKit cannot tell one: the
    only commit, among those of the base branch merged into it since it started, that
    changed a file that its own commits changed."""
    try:
        own = [c for c in gh.pull_commits(pr) if len(c.get("parents") or []) == 1]
        if not own:
            return None
        start = own[0]["parents"][0]["sha"]
        merged = {c["sha"] for c in gh.compare(start, merge_base).get("commits") or []}
        files = []
        for commit in own[:OWN_COMMITS]:
            files += [f["filename"] for f in gh.commit(commit["sha"]).get("files") or []]
        found = set()
        for name in list(dict.fromkeys(files))[:OWN_FILES]:
            found |= {c["sha"] for c in gh.path_commits(merge_base, name)} & merged
    except (GitHubError, AttributeError, IndexError, KeyError, TypeError):
        return None
    return found.pop() if len(found) == 1 else None


def close_on_base(gh, cfg, target, commit=None):
    """Close a pull request whose base branch already holds its change without merging it,
    and its issue as completed, as a merge would. `target` names its `pr`, `issue`, `base`
    and `merge_base` (see `route.on_base`); `commit` is the commit that brought the change
    when the caller found it. Returns (outcome, text for the pull request's round, the
    commit that brought the change or None)."""
    pr, issue, base = target["pr"], target["issue"], target["base"]
    commit = commit or holding_commit(gh, pr, target["merge_base"])
    by = f", brought by {commit}" if commit else ""
    held = f"`{base}` already holds the change of this pull request{by}"
    try:
        gh.close_pull(pr)
    except GitHubError as exc:
        return "on_base_failed", f"{held}, but NexKit could not close it: {exc}", commit
    lines = [f"{held}, so it changes no file against `{base}`. NexKit closed it without merging."]
    lines += delete_head_branch(gh, pr)
    try:
        if gh.issue(issue).get("state") == "open":
            closed = f"NexKit closed #{pr} without merging: `{base}` already holds its change"
            gh.comment(issue, f"{closed}{by}.")
            # A push whose commit closes the issue may close it at the same moment.
            lines.append(closed_line(issue, close_or_find_closed(gh, issue)))
            if cfg["close_parent_issues"]:
                # At once, for this comment; the `issues: closed` run finds nothing left.
                lines += close_parents_safely(gh, cfg, issue)
    except GitHubError as exc:
        lines.append(f"Could not close #{issue}: {exc}. Close it yourself.")
        return "on_base_failed", "\n\n".join(lines), commit
    return "already_on_base", "\n\n".join(lines), commit


def on_base_round(gh, cfg, decision, workflow, ref):
    """Close a pull request whose base branch already holds its change, and its issue,
    instead of the round that `route` was asked to start (see `close_on_base`). Its latest
    round shows the outcome. Returns lines for the log."""
    pr = decision["pr"]
    outcome, text, commit = close_on_base(gh, cfg, decision)
    rounds = _rounds(gh, pr)
    if not rounds:
        gh.comment(pr, text)
    else:
        comment, run = rounds[-1]
        run.update(outcome=outcome, status=SUCCESS if outcome == "already_on_base" else FAILURE)
        run.pop("attention", None)
        if outcome != "already_on_base":
            run["attention"] = ON_BASE_FAILED
        if commit:
            run["on_base"] = commit
        progress.edit_run(gh, pr, comment, run, text)
    lines = [f"#{pr}: {outcome}."]
    if outcome == "already_on_base":
        # Issues it blocked may start now, and the scope may be done.
        lines += autopilot.request_safely(gh, cfg, workflow, ref, decision["issue"])
    return lines


def _number(comment):
    match = re.search(r"/issues/(\d+)$", comment.get("issue_url") or "")
    return int(match.group(1)) if match else None


def is_retry(run):
    """Whether a paused run waits to run its command again after a transient error (see
    `retry.wait_minutes`), rather than for a usage limit to reset."""
    resume = run.get("resume")
    return run.get("status") == PAUSED and isinstance(resume, dict) and bool(resume.get("retry"))


def reach(cfg, retry=False):
    """How many minutes one run that waits for paused commands waits at most: for a usage
    limit, `usage_limit.wait_minutes`; for a run again after a transient error, the longest
    wait of `retry.wait_minutes`. A resume that is further away is carried by the next
    waiting run, and 0 leaves that kind to the hourly schedule."""
    if retry:
        return max(cfg["retry"]["wait_minutes"], default=0)
    return cfg["usage_limit"]["wait_minutes"]


def longest_reach(cfg):
    return max(reach(cfg), reach(cfg, retry=True))


def paused_runs(gh, now, cfg=None):
    """(comment, issue or pull request number, run, resume time) for each run paused at the
    usage limit, or waiting to run again after a transient error, that NexKit resumes by
    itself. With `cfg`, runs paused at the usage limit only while `usage_limit.resume` is
    on."""
    for comment in gh.recent_comments(iso(now - PAUSE_WINDOW)):
        number = _number(comment)
        found = next(run_comments([comment]), None)
        if not number or not found:
            continue
        run = found[1]
        resume = run.get("resume")
        if run.get("status") != PAUSED or not isinstance(resume, dict):
            continue
        if cfg and not cfg["usage_limit"]["resume"] and not is_retry(run):
            continue
        at = parse_iso(resume.get("at"))
        if at:
            yield comment, number, run, at


def resume_paused(gh, workflow, ref, now=None, cfg=None):
    """Send a `step` into the item's queue for each command that paused at the usage limit, or
    waits to run again after a transient error, and whose time has passed. The step, a run in
    the item's concurrency group, starts the command (`resume_one`), so that every write of
    the item's state comes from that group; this run writes nothing. A resume whose step has
    not run yet may be sent again, and the step starts the command once. Returns (lines, the
    earliest resume time still to come or None); with `cfg`, only one that a waiting run
    waits for (`waited_for`), at any distance."""
    now = now or datetime.now(UTC)
    lines, upcoming = [], None
    for comment, number, run, at in paused_runs(gh, now, cfg):
        if at > now:
            if not cfg or waited_for(cfg, run, at, now):
                upcoming = min(upcoming or at, at)
            continue
        command = str(run["resume"].get("command") or "")
        try:
            autopilot.request_step(
                gh, workflow, ref, number, note=RESUMED.format(comment["id"]), auto="false"
            )
        except GitHubError as exc:
            # The record stays, so the next scheduled run tries again.
            lines.append(f"Could not resume /nexkit {command} on #{number}: {exc}")
            continue
        lines.append(f"{RESUME_SENT}#{number}: /nexkit {command} is due.")
    return lines, upcoming


def resume_one(gh, cfg, number, comment_id, workflow, ref, now=None):
    """Start the command of the paused run in comment `comment_id` on `number` when its resume
    is still due, as the `step` of `resume_paused` does in the item's queue, and mark the
    comment as continued. It trusts nothing of the dispatch but the id: the comment is read
    again, and only the App's own, unchanged run comment counts. Returns lines for the log."""
    now = now or datetime.now(UTC)
    try:
        comment = gh.issue_comment(comment_id)
    except GitHubError as exc:
        return [f"Nothing to resume on #{number}: could not read comment {comment_id}: {exc}"]
    found = next(run_comments([comment]), None) if _number(comment) == number else None
    run = found[1] if found else {}
    resume = run.get("resume")
    if run.get("status") != PAUSED or not isinstance(resume, dict):
        return [f"Nothing to resume on #{number}: comment {comment_id} is no paused run."]
    if cfg and not cfg["usage_limit"]["resume"] and not is_retry(run):
        return [f"Nothing to resume on #{number}: usage_limit.resume is off."]
    at = parse_iso(resume.get("at"))
    if not at or at > now:
        return [f"Nothing to resume on #{number}: it is not due yet."]
    return _resume(gh, cfg, comment, number, run, now, workflow, ref)


def _resume(gh, cfg, comment, number, run, now, workflow, ref):
    """Start the command of `run`'s resume record, which is due, unless the engine refuses it
    (`host.resumes`), and mark the run comment `comment` as continued. Returns lines."""
    lines = []
    resume = run["resume"]
    key = pauses.of_run(run)
    inputs = {
        "command": str(resume.get("command") or ""),
        "number": str(resume.get("number") or number),
        "note": str(resume.get("note") or ""),
        "auto": ",".join(
            resume_kind(key) if resume_of(kind) else kind.strip()
            for kind in str(resume.get("auto") or "resume").split(",")
            if kind.strip()
        )
        or "resume",
    }
    if not _engine_resumes(gh, cfg, run, number, now, comment, lines, inputs):
        return lines
    # The record comes first: the comment shows the run as continued, with the command it is
    # about to start, so a job that dies before the dispatch leaves it for a sweep (`_handed_on`).
    comments = gh.comments(number)
    base = run_body(comments, comment)
    continued = {k: v for k, v in run.items() if k != "resume"}
    continued.update(status=CONTINUED, next=inputs)
    target = "" if inputs["number"] == str(number) else f" on #{inputs['number']}"

    def note(link):
        if resume.get("retry"):
            return (
                f"Started `/nexkit {inputs['command']}`{target} again in {link}: run again "
                f"{resume['retry']} after a transient error."
            )
        return pauses.resumed_note(key, f"`/nexkit {inputs['command']}`{target}", link)

    unlinked = with_run(base, continued, note("a new run"))
    progress.save_run(gh, number, comment["id"], unlinked, comments)
    try:
        started = dispatches.send(gh, workflow, ref, inputs, dispatches.RESUME)
    except GitHubError as exc:
        lines.append(f"Could not resume /nexkit {inputs['command']} on #{number}: {exc}")
        try:
            # The paused comment goes back as it was, so a later resume tries again.
            progress.save_run(gh, number, comment["id"], base)
        except GitHubError as error:
            lines.append(
                f"Could not put the paused run of #{number} back: {error}. It stays continued "
                "with the command, which a sweep starts again."
            )
        return lines
    run.clear()
    run.update(continued)
    if started.get("url"):
        link = f"[a new run]({started['url']})"
        progress.save_run(gh, number, comment["id"], with_run(base, continued, note(link)))
    lines.append(f"Resumed /nexkit {inputs['command']} on #{inputs['number']}.")
    return lines


def _engine_resumes(gh, cfg, run, number, now, comment, lines, inputs):
    """Whether the engine runs the command of `run`'s resume record again (`host.resumes`).
    One it refuses is not started: its run waits for a person, with the reason."""
    from . import host

    label = None
    if cfg:
        try:
            label = autopilot.held(gh, cfg, number)
        except GitHubError:
            # The engine starts a paused run under a hold too, so this changes nothing.
            label = "a label it could not read"
    try:
        return host.resumes(gh, cfg, run, number, now, label, write=True)
    except host.Refused as error:
        run.pop("resume", None)
        run.update(status=FAILURE, attention=host.refused_reason(error))
        note = f"NexKit did not run `/nexkit {inputs['command']}` again: {error}"
        progress.edit_run(gh, number, comment, run, note)
        lines.append(f"Did not resume /nexkit {inputs['command']} on #{number}: {error}")
        return False


def start_waiting(gh, workflow, ref, calls=None):
    """Dispatch the run that waits for paused commands to come due. A second one waits
    behind the first in its concurrency group and finds little or nothing left to do. With
    `calls`, the time the App's GitHub API calls reset, it also waits for that time and then
    starts a sweep: its note carries the time, so nothing is kept outside the run."""
    if calls is None:
        dispatches.send(gh, workflow, ref, WAIT_INPUTS, dispatches.WAITING)
    else:
        inputs = {**WAIT_INPUTS, "note": CALLS.format(iso(calls))}
        dispatches.send(gh, workflow, ref, inputs, dispatches.WAITING)


def calls_reset(text, cfg, now, past=False):
    """The time in the note `text` of a `resume` dispatch, `calls <UTC time>`, that the run
    waits for: when `usage_limit.resume` is on and it is ahead of `now` by at most the `reach`
    of `usage_limit.wait_minutes`. With `past`, a time that has passed counts too, as one that
    is due. None for anything else, so a note that does not match the exact form, or names a
    time too far ahead, makes the run wait for nothing and start no sweep."""
    found = CALLS_PATTERN.fullmatch(str(text or "").strip())
    at = parse_iso(found.group(1)) if found else None
    if at is None or not cfg["usage_limit"]["resume"]:
        return None
    if at <= now:
        return at if past else None
    minutes = reach(cfg)
    return at if minutes and at <= now + timedelta(minutes=minutes) else None


def waited_for(cfg, run, at, now):
    """Whether the runs that wait for paused commands carry this one: it is due, or its
    kind has a wait (`reach`) and it comes due within `PAUSE_WINDOW`, however far away. One
    run waits up to its `reach`, then starts the next."""
    return at <= now or (bool(reach(cfg, is_retry(run))) and at <= now + PAUSE_WINDOW)


def wait_for_paused(gh, cfg, now=datetime.now, sleep=time.sleep, calls=None):
    """Wait until a paused command comes due, or until `calls`, the time the App's GitHub API
    calls reset, for up to the longest `reach`. It only reads, with the job's own token: the
    App's token lasts an hour, and this can last hours, so the job mints that token after it.
    Looks again every `POLL`, so a run that pauses meanwhile counts too. When the earliest
    resume is further away than its deadline, it waits until the deadline, and the next
    waiting run carries on. Returns at once when nothing is paused that a waiting run waits
    for, and `calls` is None or has passed.

    A command that was already due when this run started does not count: the run that
    started this one sent its step, and that step may wait in the item's queue for hours.
    Waiting on it would return at once and send the step again, once a minute."""
    started = now(UTC)
    deadline = started + timedelta(minutes=longest_reach(cfg))
    while True:
        current = now(UTC)
        upcoming = min(
            (
                at
                for _, _, run, at in paused_runs(gh, current, cfg)
                if at > started and waited_for(cfg, run, at, current)
            ),
            default=None,
        )
        if calls and calls > started:
            upcoming = min(upcoming or calls, calls)
        if upcoming is None or upcoming <= current or current >= deadline:
            return
        until = min(upcoming, deadline)
        sleep(max(0.0, min((until - current).total_seconds(), POLL.total_seconds())))


def resume_due(gh, cfg, workflow, ref, now=None, calls=None):
    """Send a step for what came due (`resume_paused`). When another resume is still to come,
    at any distance, this starts the next wait, so the waiting runs hand over to each other
    until the last paused command is resumed, replaced or out of `PAUSE_WINDOW`.

    `calls` is the time the App's GitHub API calls reset, which a sweep gave the run. Once it
    has passed, this starts a sweep, which starts what the calls held back. While it is still
    ahead, as when a paused command came due first, the next wait carries it on. Only one
    run is started, also when a paused command is upcoming too."""
    now = now or datetime.now(UTC)
    lines, upcoming = resume_paused(gh, workflow, ref, now, cfg)
    ahead = None
    if calls is not None and calls > now:
        ahead = calls if calls_reset(CALLS.format(iso(calls)), cfg, now) else None
    elif calls is not None and cfg["usage_limit"]["resume"]:
        lines += autopilot.request_safely(gh, cfg, workflow, ref)
    if upcoming is not None or ahead is not None:
        start_waiting(gh, workflow, ref, calls=ahead)
        lines.append(
            "Started a run that waits for the next paused command"
            + (" and the reset of the calls." if ahead is not None else ".")
        )
    return lines


def resume_with_waits(gh, cfg, workflow, ref, calls=None, clock=None, sleep=time.sleep):
    """The waiting run's task (`resume_due`) with one second try. When GitHub's rate limit or a
    server error stops it, it waits in the job, until a reset at most `route.LIMITED_WAIT` away
    or `route.HELD_WAIT` when GitHub gave none or the error is no rate limit, and tries once
    more. A second stop, or a reset farther away, ends the job with a line: the next sweep
    (`autopilot.sweep`) or the schedule resumes what is due. A refusal such as a missing
    permission still raises. Sending a step twice is safe: `resume_one` starts a command once.
    Returns lines for the job log. `clock` (`datetime.now` when None) and `sleep` are for the
    tests."""
    clock = clock or datetime.now
    try:
        return resume_due(gh, cfg, workflow, ref, now=clock(UTC), calls=calls)
    except GitHubError as exc:
        if not exc.transient:
            raise
        now = clock(UTC)
        error = f"The waiting run stopped at {autopilot.logged(exc)}"
        if exc.rate_limited and exc.reset is not None:
            until = exc.reset
            if until - now > route.LIMITED_WAIT:
                return [f"{error}, and the reset is too far away to wait for here. {NEXT_SWEEP}"]
        else:
            until = now + HELD_WAIT
        print(f"{error}; waiting until {iso(until)}.", file=sys.stderr)
        sleep(max(0.0, (until + timedelta(seconds=1) - now).total_seconds()))
    try:
        return resume_due(gh, cfg, workflow, ref, now=clock(UTC), calls=calls)
    except GitHubError as exc:
        if not exc.transient:
            raise
        return [f"The waiting run stopped again at {autopilot.logged(exc)}. {NEXT_SWEEP}"]


def check_paused(gh, cfg, workflow, ref, now=None):
    """The scheduled check, the safety net for a waiting run that GitHub never started. When
    a resume is due or to come, at any distance (`waited_for`), it starts the run that waits
    for it, and every resume goes through that run, so two runs never start the same command.
    Without any wait, no such run exists, and it sends the steps for what is due itself."""
    now = now or datetime.now(UTC)
    found = paused_runs(gh, now, cfg)
    if longest_reach(cfg) and any(waited_for(cfg, run, at, now) for _, _, run, at in found):
        start_waiting(gh, workflow, ref)
        return ["Started a run that resumes paused commands as they come due."]
    return resume_paused(gh, workflow, ref, now, cfg)[0]


def wait_for_end(gh, run_id, tries=END_TRIES, delay=END_POLL):
    """Wait until the workflow run `run_id` ended, for at most `tries` looks. The run that
    asked for this sweep is still ending when it asks. Returns a line for the log."""
    for attempt in range(tries):
        try:
            if gh.workflow_run(run_id).get("status") == "completed":
                return f"Run {run_id} ended."
        except GitHubError as exc:
            return f"Could not read run {run_id}: {exc}"
        if attempt < tries - 1:
            time.sleep(delay)
    return f"Run {run_id} has not ended yet; a later sweep handles it."


def wait_for_ends(gh, run_ids, tries=END_TRIES, delay=END_POLL):
    """Wait until every workflow run in `run_ids` ended, for at most `tries` looks in all:
    each look reads the runs that have not ended yet. The sweep waits for the `step` runs it
    sent, so the next sweep sees what they did. Returns a line for the log."""
    waiting = list(run_ids)
    for attempt in range(tries):
        for run_id in list(waiting):
            try:
                if gh.workflow_run(run_id).get("status") == "completed":
                    waiting.remove(run_id)
            except GitHubError as exc:
                return f"Could not read run {run_id}: {exc}"
        if not waiting:
            return f"The {len(run_ids)} step run{'s' * (len(run_ids) != 1)} ended."
        if attempt < tries - 1:
            time.sleep(delay)
    some = f"{len(waiting)} step runs have" if len(waiting) != 1 else "1 step run has"
    return f"{some} not ended yet; a later sweep handles them."


def conflict_note(base):
    return (
        f"Merge `{base}` into this branch and resolve the conflicts. Keep the intent of both "
        "sides; change nothing else."
    )


def is_conflicting(gh, number, tries=6, delay=5):
    """Whether GitHub says the pull request conflicts with its base branch. GitHub works
    this out in the background after the base branch moves; None when it has not yet."""
    for attempt in range(tries):
        mergeable = gh.pull(number).get("mergeable")
        if mergeable is not None:
            return mergeable is False
        if attempt < tries - 1:
            time.sleep(delay)
    return None


def _queued(comment, run, now):
    """Whether the round `run` started the next one by itself, which has not posted its
    comment yet. One that did not run within `autopilot.LOST` is no longer on its way here,
    though the stored state holds it until the lost-run detection ends it."""
    if run.get("outcome") not in autopilot.CHAINED:
        return False
    at = parse_iso(comment.get("updated_at") or comment.get("created_at"))
    return at is None or now - at <= autopilot.LOST


def _tried(rounds):
    """(index into `rounds`, base commit) of the latest conflict round started: a conflict
    round itself, or the start that a round recorded as it ended (`conflicts_started`)."""
    found = None
    for index, (_, run) in enumerate(rounds):
        if run.get("conflicts"):
            found = (index, run.get("base_sha"))
        if run.get("conflicts_started"):
            found = (index, run["conflicts_started"])
    return found


def _rounds(gh, number):
    return [(c, run) for c, run in run_comments(gh.comments(number)) if "round" in run]


def _conflict_rounds_stored(gh, issue):
    """How many conflict rounds the item's stored `rounds` count, which is what the engine's
    answer rests on: 0 for an item with no state comment, the first state the engine builds, and
    None when there is no issue or its state cannot be read or was edited. Nothing is counted
    from comments. A GitHub error while it reads raises, so a sweep does not take a rate limit
    for no round used."""
    from . import item_state

    if not issue:
        return None
    try:
        _, doc = item_state.read(gh, issue)
    except (item_state.StateError, item_state.Edited):
        return None
    return int(((doc or {}).get("rounds") or {}).get("conflicts") or 0)


def start_conflict_round(
    gh,
    number,
    base,
    workflow,
    ref,
    max_rounds,
    *,
    left,
    row=None,
    now=None,
    settle=False,
    sends=None,
    lost_after=None,
    cfg=None,
):
    """Start an automatic fix round that merges `base` into the pull request, unless one
    started since the base branch last moved and since the pull request's last round
    ended, its limit is used up, or a round is on its way: its latest round, or the
    implement round that opened it, is paused or still running, or started the next round
    by itself. `row` is the round that calls this while it reports: its comment still says
    running, but it is ending, and it records the start as it saves. With `sends`, that
    round does not dispatch: it adds `(inputs, kind)` to the list, and its caller sends it once
    the row is saved with `next` (`send_queued`). Any other start saves the start on the latest
    round first and dispatches after, and a dispatch that GitHub refuses is logged, not raised.

    A start is recorded on the pull request's latest round (`conflicts_started`, with the
    round as its `next`) before it is dispatched, so a sweep that looks before the new round
    posts its comment does not start it twice. A recorded start that never ran, which
    `lost_after` (a `timedelta`) tells, is sent once more for the same base commit: the round's
    comment is older than `lost_after`, no round followed it, and it was not sent again before
    (`conflicts_resent`). `cfg` is the configuration, which says whether an autopilot sweep sends
    that round itself (`autopilot._handed_on`), so this does not.
    With `settle`, when autopilot does not, a latest round whose run ended without a
    report is shown as ended first (the stored state still holds it on its way until the
    lost-run detection stores its end, and the engine decides on that). Whether a conflict
    round is left is the engine's answer `left` (`host.conflicting`), not counted here: a
    round it does not leave says the limit is used up only when the stored `rounds.conflicts`
    reached it, and otherwise, also when no state can be read, that a person decides. A GitHub
    error while the count is read raises, and the sweep tries the pull request again. Returns a
    line saying what happened, or "" when nothing was started for a known reason that needs no
    line."""
    now = now or datetime.now(UTC)
    own = (row or {}).get("url")
    rounds = _rounds(gh, number)
    if settle and rounds and autopilot.settle_ended(gh, number, *rounds[-1]):
        rounds = _rounds(gh, number)
    if own and not any(run.get("url") == own for _, run in rounds):
        # The implement round posts its round comment on the pull request as it reports.
        rounds.append(({}, row))
    sha = gh.branch_sha(base)
    last = _tried(rounds)
    comment, latest = rounds[-1] if rounds else ({}, {})
    lost = False
    if last and last == (len(rounds) - 1, sha):
        # Tried on this base commit, and no round ended since: a blocked round waits for a
        # person or the next move of the base branch, unless the start never ran.
        lost = not row and _never_ran(gh, number, comment, latest, sha, now, lost_after, cfg)
        if not lost:
            return ""
    ending = bool(own) and latest.get("url") == own
    if latest.get("status") in (PAUSED, RUNNING, CONTINUED) and not ending:
        # A running round merges the base branch itself when it conflicts, and a dispatch
        # now would replace a command waiting behind it. Its end starts the round.
        # A continued round has a run on its way.
        return ""
    if not ending and not lost and _queued(comment, latest, now):
        # The round it started next merges the base branch itself when it conflicts.
        return ""
    issue = issue_from_branch(gh.pull(number)["head"]["ref"])
    running = implementing(gh, issue) if issue else None
    if running and running.get("url") != own:
        # The implement round still checks, reviews and merges the pull request; a round
        # that pushed now would make its merge fail. Its report, or a later check, starts
        # this round with the branch as that round left it.
        return ""
    if not left:
        if (_conflict_rounds_stored(gh, issue) or 0) >= max_rounds:
            return (
                f"#{number} conflicts with `{base}`, but its {max_rounds} automatic "
                "conflict rounds are used up."
            )
        return (
            f"#{number} conflicts with `{base}`. NexKit starts no automatic round for it "
            "now, so a person decides."
        )
    inputs = {"command": "fix", "number": str(number), "note": conflict_note(base)}
    inputs["auto"] = "conflicts"
    if ending:
        sends.append((inputs, dispatches.CONFLICTS))
        row.update(conflicts_started=sha, next=inputs)
        return f"Started an automatic round on #{number} to merge `{base}`."
    if not comment.get("id"):
        # No round comment holds the record, so the round is sent without one.
        dispatches.send(gh, workflow, ref, inputs, dispatches.CONFLICTS)
        return f"Started an automatic round on #{number} to merge `{base}`."
    latest.update(conflicts_started=sha, next=inputs)
    if lost:
        latest["conflicts_resent"] = sha
    progress.edit_run(gh, number, comment, latest)
    try:
        dispatches.send(gh, workflow, ref, inputs, dispatches.CONFLICTS)
    except GitHubError as exc:
        print(
            f"::warning::Could not start the automatic round on #{number}: "
            f"{autopilot.logged(exc)}. Its record stays, and a sweep sends it again after "
            "autopilot.lost_after_minutes."
        )
        return (
            f"Recorded an automatic round on #{number} to merge `{base}`; GitHub did not start "
            "it, so a later sweep sends it again."
        )
    return f"Started an automatic round on #{number} to merge `{base}`."


def _never_ran(gh, number, comment, latest, sha, now, lost_after, cfg):
    """Whether the conflict round that the pull request's latest round recorded for the base
    commit `sha` (found by `_tried`) never ran, so the conflict step sends it once more: the
    record holds that round as its `next` and was not sent again for `sha`, no round followed it,
    and its comment has not changed for `lost_after`. An autopilot sweep sends the round itself
    when its outcome is chained or found nothing to do, on an issue that autopilot takes
    (`autopilot._handed_on`)."""
    sent = latest.get("next")
    if not lost_after or latest.get("conflicts"):
        # A conflict round itself ended; only a start that a round recorded never ran.
        return False
    if not isinstance(sent, dict) or sent.get("auto") != "conflicts":
        return False
    if latest.get("conflicts_resent") == sha:
        return False
    at = parse_iso(comment.get("updated_at") or comment.get("created_at"))
    if at is None or now - at <= lost_after:
        return False
    if cfg and autopilot.takes(cfg) and (latest.get("outcome") in autopilot.CHAINED | NOTHING_DONE):
        issue = issue_from_branch(gh.pull(number)["head"]["ref"])
        if issue and autopilot.taken(gh, cfg, gh.issue(issue)):
            return False
    return True


def send_queued(gh, workflow, ref, sends):
    """Send the rounds that a sender queued as `(inputs, kind)`, once the comment that records
    each as its `next` is saved: the one mechanism for every round that a run's comment holds
    before its dispatch (D25). A dispatch that GitHub refuses is logged, not raised: the round
    keeps its `next`, and the first sweep after `autopilot.lost_after_minutes` sends it again,
    or for a conflict round the sweep's conflict step does."""
    for inputs, kind in sends:
        try:
            dispatches.send(gh, workflow, ref, inputs, kind)
        except GitHubError as exc:
            print(
                f"::warning::Could not start {kind} for #{inputs['number']}: "
                f"{autopilot.logged(exc)}. Its round keeps `next`, and a sweep sends it again "
                "after autopilot.lost_after_minutes."
            )


def update_branch(gh, target, row, limit, workflow, ref, *, left, sends, before_review=None):
    """Bring the branch of pull request `target["pr"]`, at `target["head"]`, up to date
    with its base branch on GitHub, and queue `/nexkit review` on the new commit, which
    carries an earlier approval over when the pull request's own change is the same. At
    most `limit` updates per pull request (`conflicts.max_rounds`): `row`, the round that
    asks, records this one. `before_review` runs once the branch is updated. Whether an
    update is left is the engine's answer `left` (`host.accept_answer`), not counted here. It
    never dispatches: the review is added to `sends` as `(inputs, kind)` and recorded in
    `row["next"]`, and the caller sends it once the round's comment holds it (`send_queued`).
    Returns None, or why nothing started."""
    pr, head, base = target["pr"], target["head"], target["base"]
    if not left:
        return f"Its {limit} automatic updates of the branch from `{base}` are used up."
    try:
        gh.update_branch(pr, head)
        if before_review:
            before_review()
        for _ in range(UPDATE_TRIES):
            if gh.pull(pr)["head"]["sha"] != head:
                break
            time.sleep(UPDATE_WAIT)
    except GitHubError as error:
        return f"NexKit could not update the branch: {error}"
    # The review carries an earlier approval over when the change is the same.
    inputs = {"command": "review", "number": str(pr), "note": "", "auto": "true,carry"}
    sends.append((inputs, dispatches.UPDATE_REVIEW))
    row.update(updated_branch=True, next=inputs)
    return None


def _job(name):
    """`verify` for `nexkit / verify (unit)`: a job of the pipeline, as the workflow that
    calls it names it, without its check group."""
    return re.sub(r" \(.*\)$", "", (name or "").rsplit(" / ", 1)[-1]).strip()


def checking_or_reviewing(gh, url):
    """(the id of the workflow run at `url`, "checks" or "review") while it runs only its
    checks (`CHECK_JOBS`) or only its review, or None: in any other job, queued, ended, or
    unreadable."""
    match = RUN_ID.search(url or "")
    if not match:
        return None
    run_id = int(match.group(1))
    try:
        run = gh.workflow_run(run_id)
        if run.get("status") != "in_progress":
            return None
        jobs = gh.attempt_jobs(run_id, run.get("run_attempt") or 1)
    except GitHubError:
        return None
    active = {_job(job.get("name")) for job in jobs if job.get("status") != "completed"}
    if not active or not active <= STOP_JOBS:
        return None
    return run_id, "review" if active == {"review"} else "checks"


def _running_round(gh, number, issue):
    """(the issue or pull request whose comment shows it, comment, run) for the round of
    pull request `number` that runs: its latest round, or the implement round that opened
    it. None without one."""
    rounds = _rounds(gh, number)
    if rounds:
        comment, run = rounds[-1]
        return (number, comment, run) if run.get("status") == RUNNING else None
    if issue is None:
        return None
    runs = [(c, run) for c, run in run_comments(gh.comments(issue)) if run.get("command") == "go"]
    if runs and runs[-1][1].get("status") == RUNNING:
        return issue, *runs[-1]
    return None


def is_behind(gh, tip, head):
    """Whether `head` lacks the base branch's tip. False when GitHub cannot say."""
    try:
        return (gh.compare(tip, head).get("behind_by") or 0) > 0
    except (GitHubError, AttributeError):
        return False


# The check jobs' artifacts of a round that NexKit stops, which hold what passed: their
# names, and the largest one read.
CHECK_PARTS = "nexkit-checks-"
PARTS_LIMIT = 20_000_000


def passed_before_stop(gh, run_id, head):
    """{check name: its command's fingerprint} for the checks of the run `run_id` that
    passed on `head`, the pull request's head, as the check jobs that finished recorded
    them in their `nexkit-checks-<group>` artifacts. Only with `parallel_checks` does a
    check job finish before the others; the one job without it records nothing until it
    ends. An artifact that checked another commit, or cannot be read, adds nothing."""
    try:
        artifacts = gh.run_artifacts(run_id)
    except GitHubError:
        return {}
    passed = {}
    for artifact in artifacts:
        if not str(artifact.get("name") or "").startswith(CHECK_PARTS):
            continue
        if artifact.get("expired") or (artifact.get("size_in_bytes") or 0) > PARTS_LIMIT:
            continue
        try:
            data = gh.artifact_zip(artifact["id"], PARTS_LIMIT)
        except (GitHubError, KeyError):
            continue
        results, checked = _check_part(data)
        if checked == head:
            passed.update(passed_checks(results))
    return dict(list(passed.items())[:MAX_PASSED])


def _check_part(data):
    """(results, commit checked) from a check job's artifact zip, or ([], None)."""
    if len(data) > PARTS_LIMIT:
        return [], None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files = {info.filename: info for info in archive.infolist()}
            wanted = [files.get("checks.json"), files.get("checked.json")]
            if not all(wanted) or any(info.file_size > 5_000_000 for info in wanted):
                return [], None
            results, checked = (json.loads(archive.read(info)) for info in wanted)
    except (zipfile.BadZipFile, ValueError, OSError):
        return [], None
    if not isinstance(results, list) or not isinstance(checked, dict):
        return [], None
    return results, checked.get("head")


def _waiting_command(gh, cfg, item, number, issue, after):
    """The command of the first `/nexkit` comment that waits, or None: one on pull request
    `number`, or on `issue` when it has one, posted after the comment `after` (an id, which GitHub
    gives in the order of posting), by a person who can write, that the stored state of `item` does
    not hold yet. A dispatch of NexKit's own in the item's group would replace the run that waits
    for it, so that command carries on instead (D22). Only the command line counts."""
    from . import host

    taken = set((host.stored_or_unread(gh, cfg, item)[1] or {}).get("recentEvents") or [])
    for thread, commands in ((number, PR_COMMANDS), (issue, ISSUE_COMMANDS)):
        for one in gh.comments(thread) if thread else []:
            name = f"comment-{one.get('id')}"
            command, _ = parse_command(one.get("body"))
            if (
                command not in commands
                or not isinstance(one.get("id"), int)
                or one["id"] <= after
                or by_bot(one)
                or {name, f"{name}-moved"} & taken
                or not gh.can_write((one.get("user") or {}).get("login") or "")
            ):
                continue
            return command
    return None


def _stoppable(gh, pull):
    """(the issue or pull request whose comment shows the round, its comment, its record, its
    workflow run id, "checks" or "review") for the round of `pull` that runs only its checks or its
    review, or None."""
    found = _running_round(gh, pull["number"], issue_from_branch(pull["head"]["ref"]))
    stoppable = found and checking_or_reviewing(gh, found[2].get("url"))
    return (*found, *stoppable) if stoppable else None


def _cancel_round(gh, pull, stoppable, head, only=False, own=None):
    """Cancel the workflow run of the round `stoppable` (`_stoppable`) that checked `head`, with
    the jobs that would follow a cancellation, so no `report` or `finish` runs for it. Returns
    ((the round's record as the pull request shows it, the implement round's record that opened
    it or None, the shas that its statuses are set on, the checks that passed), "") or (None, the
    line that says why it did not stop). With `only`, the statuses are set on `head` alone. The
    caller has asked the engine first. With `own`, the round is the caller's own, which `report`
    ends: nothing is cancelled, since that would stop the caller, and the checks that passed are
    `own["passed"]`, the ones it read itself."""
    where, comment, run, run_id, _ = stoppable
    number = pull["number"]
    comments = gh.comments(number)
    if own:
        passed = own["passed"]
    else:
        # Before the stop, so only check jobs that finished count.
        passed = passed_before_stop(gh, run_id, head)
        try:
            gh.cancel_run(run_id)
        except GitHubError as exc:
            return None, f"Could not stop the round of #{number}: {exc}"
    issue_run, checked = None, {head} if only else {head, run.get("head") or head}
    if where != number:
        # The implement round that opened the pull request: its round shows here too.
        issue_run = run
        run = {
            "round": next_round(comments),
            "url": run.get("url"),
            "trigger": "implement",
            "action": "implement",
            "kinds": [],
            # Its checks' setup, so the checks that passed count for the next rounds.
            **({"setup": run["setup"]} if run.get("setup") else {}),
        }
    run.update(head=head, checks="not run", verdict="not run", tokens=None)
    run.pop("attention", None)
    return (run, issue_run, checked, passed), ""


def _end_round(
    gh,
    pull,
    stoppable,
    cancelled,
    head,
    stopped,
    started,
    failed,
    reason,
    status,
    own=False,
    saved=None,
):
    """Show the stopped round: its record `cancelled` (`_cancel_round`) saved as `superseded`, or
    as `stop_failed` with `reason` when `failed` says why nothing carries the pull request on,
    the comment `stopped` + `started`, and `status` as the error status on its shas. Returns (the
    line for the log, the id of the pull request's round comment that it saved). A caller that
    ends the same round again passes that id as `saved`, so the second record replaces the first
    instead of standing beside it. The comment of the implement round that opened the pull
    request is written too, unless the round is the caller's `own`: its `report` writes that
    comment once, when it finishes (`progress.finish`)."""
    where, comment, _, _, _ = stoppable
    run, issue_run, checked, passed = cancelled
    number = pull["number"]
    if passed:
        # The next rounds give each its commit in NEXKIT_CHECK_VERIFIED_SHA.
        run["passed"] = passed
        names = ", ".join(f"`{name}`" for name in passed)
        stopped += f" Before it stopped, {names} passed on `{head[:7]}`."
    else:
        run.pop("passed", None)
    if failed:
        # Stopped, and nothing carries the pull request on: a person starts the next round.
        run.update(status=FAILURE, outcome=STOP_FAILED, attention=reason)
        started = failed
    else:
        run.update(status=SUCCESS, outcome=SUPERSEDED)
    text = f"{stopped} {started}" if started else stopped
    for sha in checked:
        for context in progress.STATUS_CONTEXTS:
            gh.set_status(sha, context, "error", status, run.get("url"))
    comment_id = saved or (None if issue_run else comment["id"])
    saved = progress.save_round(gh, number, comment_id, run, text)
    if issue_run and not own:
        issue_run.update({key: run[key] for key in ("status", "outcome")})
        if failed:
            issue_run["attention"] = reason
        progress.save_run(
            gh, where, comment["id"], render_run(issue_run, f"Pull request #{number}: {text}")
        )
    return f"#{number}: {text}", saved


def stop_superseded(gh, pull, base, conflicting, strict, workflow, ref, max_rounds, cfg):
    """Stop the round of `pull` that runs only its checks or its review when the base branch
    moved under it so that it cannot lead to a merge, and start the round that can, at once:

    - its head conflicts with `base` (`conflicting`): the conflict round;
    - the rules of `base` want pull requests up to date (`strict()`), and the head lacks
      its tip: an update of the branch and `/nexkit review`, which carries an approval
      over when the change is the same.

    A push to the pull request's branch stops a round the same way (`stop_for_push`, which `report`
    calls), through the same steps (`_cancel_round`, `_end_round`). The stopped round's
    outcome is `superseded`: it counts against neither `fix.max_auto_rounds` nor
    `conflicts.max_rounds`, and its run is cancelled with the jobs that would follow a
    cancellation, so no `report` or `finish` runs for it. The round it starts counts as usual; when
    none can start, nothing is stopped. Returns a line, or "" when the round goes on."""
    number, head = pull["number"], pull["head"]["sha"]
    stoppable = _stoppable(gh, pull)
    if not stoppable:
        return ""
    stage = stoppable[4]
    tip = gh.branch_sha(base)
    if conflicting:
        why = f"`{head[:7]}` conflicts with it"
    elif strict() and is_behind(gh, tip, head):
        why = f"the rules of `{base}` want pull requests up to date, and `{head[:7]}` lacks it"
    else:
        return ""
    from . import host

    try:
        # The engine decides what the base branch's move leaves: the conflict round, the
        # update, or checks that go on to their end.
        answer = host.base_moved(
            gh,
            cfg,
            issue_from_branch(pull["head"]["ref"]),
            number,
            head,
            bool(conflicting),
            not conflicting,
        )
    except host.Refused as error:
        return f"#{number}: {host.refused_reason(error, number)}"
    if answer == "waits":
        return ""
    cancelled, line = _cancel_round(gh, pull, stoppable, head)
    if line:
        return line
    run = cancelled[0]
    if stage == "review":
        stopped = (
            f"NexKit stopped this round: `{base}` moved to `{tip[:7]}`, and {why}, so its "
            "review could not lead to a merge."
        )
    else:
        stopped = (
            f"NexKit stopped this round's checks: `{base}` moved to `{tip[:7]}`, and {why}, so "
            "they could not lead to a merge."
        )
    sends = []
    if conflicting:
        started = start_conflict_round(
            gh,
            number,
            base,
            workflow,
            ref,
            max_rounds,
            row=run,
            left=answer == "round",
            sends=sends,
        )
        failed = "" if started.startswith("Started") else started or "No round started."
    else:
        target = {"pr": number, "head": head, "base": base}
        failed = (
            update_branch(
                gh, target, run, max_rounds, workflow, ref, left=answer == "update", sends=sends
            )
            or ""
        )
        started = failed or (
            f"NexKit merged `{base}` into it and started `/nexkit review` on the new commit, "
            "which checks it and keeps an earlier approval when the pull request's own change "
            "is the same."
        )
    status = f"Stopped: {base} moved"
    line = _end_round(
        gh, pull, stoppable, cancelled, head, stopped, started, failed, STOP_FAILED_REASON, status
    )[0]
    # The stopped round's comment holds the round now, so a refused dispatch leaves it for a sweep.
    send_queued(gh, workflow, ref, sends)
    return line


def unstoppable(gh, pull):
    """The line that says why no round of `pull` stops for a new head, or "": a closed pull
    request and a fork start nothing."""
    if pull["state"] != "open":
        return f"#{pull['number']} is closed; nothing to stop."
    if (pull["head"].get("repo") or {}).get("full_name") != gh.repository:
        return f"#{pull['number']} comes from a fork; nothing to stop."
    return ""


def stop_for_push(gh, cfg, pull, stoppable, workflow, ref, own):
    """Stop the round `stoppable` (`_stoppable`) of `pull` when its head moved on from what the
    round checks, and let the review of the new head follow: the steps that `report` uses. The
    engine is asked first, and the round stops only when it cancels the work on the old version
    (`host.head_moved`): a fix round's own push, whose head the stored state holds already, stops
    nothing. A writer's `/nexkit` comment that waits for its run carries on, since
    a dispatch of NexKit's own would replace that run (`_waiting_command`); otherwise `/nexkit
    review` is dispatched, whose run stores the observation of the head.

    The stopped round's record, with the review it sends as `next`, is saved before that dispatch,
    so a caller that runs again in the same run sends it once, and the sweep sends it when no run
    does (D25). A dispatch that GitHub refuses is logged (`send_queued`): the round stays
    `superseded` with its `next`, and a sweep sends the review after `autopilot.lost_after_minutes`.

    `own` is the round of the caller, which ends it itself: `{"head": the round's head, "passed":
    the checks that passed on it, "fields": what its record holds besides, such as its tokens}`.
    Nothing is ever cancelled (`_cancel_round`). Returns (the stopped round's record, the line for
    the log) or (None, the line that says why nothing stopped). A GitHub error goes through."""
    from . import host

    pr, new = pull["number"], pull["head"]["sha"]
    issue = issue_from_branch(pull["head"]["ref"])
    try:
        old = host.head_moved(gh, cfg, issue or pr, pr, new)
    except host.Refused as error:
        return None, f"#{pr}: {host.refused_reason(error, pr)}"
    if old is None:
        return None, f"#{pr}: the round checks this head already; nothing to stop."
    try:
        # Read before the stop, so that an unreadable state leaves the round as it is.
        waiting = _waiting_command(gh, cfg, issue or pr, pr, issue, stoppable[1]["id"])
    except host.Refused as error:
        return None, f"#{pr}: {host.refused_reason(error, pr)}"
    # The version that the engine stores is the head that the round checks.
    head = own["head"]
    cancelled, line = _cancel_round(gh, pull, stoppable, head, only=True, own=own)
    if line:
        return None, line
    run = cancelled[0]
    run.update(own["fields"])
    seen = new[:7]
    inputs = None
    if not waiting:
        inputs = {"command": "review", "number": str(pr), "note": "", "auto": "true,pushed"}
        run["next"] = inputs
    if waiting and waiting != "review":
        stopped = (
            f"NexKit stopped this round: the branch moved to `{seen}`, and the "
            f"`/nexkit {waiting}` posted meanwhile runs next."
        )
    else:
        stopped = (
            f"NexKit stopped this round: the branch moved to `{seen}`, and round "
            f"{run['round'] + 1} reviews it."
        )
    status = "Stopped: the branch moved"

    text, _ = _end_round(
        gh,
        pull,
        stoppable,
        cancelled,
        head,
        stopped,
        "",
        "",
        STOP_FAILED_REASON,
        status,
        own=True,
    )
    if inputs:
        send_queued(gh, workflow, ref, [(inputs, dispatches.PUSH_REVIEW)])
    return run, text


def resolve_conflicts(
    gh, base, workflow, ref, max_rounds, skip=(), delay=5, settle=False, cfg=None
):
    """Start a conflict round for each open NexKit pull request into `base` that conflicts
    with it, unless a label holds its issue (see `autopilot.held`; `cfg` is the
    configuration). A round that runs only its checks or its review on a head that can no
    longer merge stops first (see `stop_superseded`). With `settle`, a latest round whose run
    ended without a report is shown as ended first and then counts as failed, so no conflict round
    follows and a person decides (see `start_conflict_round`). Returns lines for a log
    or comment."""
    lines, rules = [], []

    # What the engine is asked, whatever the caller read: the round it starts is automatic
    # and within `max_rounds`, so it decides with those policies. The defaults declare no agent,
    # and the engine's budgets read each stage's agent.
    asked = {
        **(cfg or {**DEFAULTS, "agents": {"claude": DEFAULT_AGENT}}),
        "conflicts": {"auto_resolve": True, "max_rounds": max_rounds},
    }

    def strict():
        # The rule of `base`, read once, and only for a round in its checks or review.
        if not rules:
            try:
                rules.append(gh.wants_up_to_date(base))
            except GitHubError as exc:
                print(f"warning: could not read the rules of `{base}`: {exc}", file=sys.stderr)
                rules.append(False)
        return rules[0]

    for pull in gh.pulls_into(base):
        number = pull["number"]
        issue = issue_from_branch(pull["head"]["ref"])
        if number in skip or issue is None or pull["head"]["repo"]["full_name"] != gh.repository:
            continue
        try:
            label = cfg and autopilot.held(gh, cfg, issue)
            if label:
                lines.append(f"#{number}: #{issue} is on hold (`{label}`); no conflict round.")
                continue
            conflicting = is_conflicting(gh, number, delay=delay)
            stopped = stop_superseded(
                gh, pull, base, conflicting, strict, workflow, ref, max_rounds, asked
            )
            if stopped:
                lines.append(stopped)
            elif conflicting is None:
                lines.append(f"GitHub has not worked out yet whether #{number} conflicts.")
            elif conflicting:
                lines.append(moved_round(gh, asked, pull, base, workflow, ref, max_rounds, settle))
        except GitHubError as exc:
            lines.append(f"Could not check #{number} for conflicts with `{base}`: {exc}")
    return [line for line in lines if line]


def moved_round(gh, cfg, pull, base, workflow, ref, max_rounds, settle):
    """The line for `pull`, which conflicts with `base` after it moved, when no round of it
    runs only its checks or its review: the conflict round that the engine answers
    (`host.base_moved`), while the host's other reasons not to start one stay
    `start_conflict_round`'s. `cfg` is the configuration for the engine's policies."""
    from . import host

    number = pull["number"]
    try:
        answer = host.base_moved(
            gh,
            cfg,
            issue_from_branch(pull["head"]["ref"]),
            number,
            pull["head"]["sha"],
            True,
            False,
        )
    except host.Refused as error:
        return f"#{number}: {host.refused_reason(error, number)}"
    return start_conflict_round(
        gh,
        number,
        base,
        workflow,
        ref,
        max_rounds,
        settle=settle,
        left=answer == "round",
        lost_after=timedelta(minutes=cfg["autopilot"]["lost_after_minutes"]),
        cfg=cfg,
    )


def close_answered(gh, decision):
    """Close an issue as not planned, as a writer's answer to NexKit's questions picked the
    option that only closes it: the route took the decision from the engine's `close`
    (`host.closing_command`), and this carries it out, storing no state document. The issues
    event that the close starts closes parents and starts a sweep. Returns lines for the
    log."""
    number, actor = decision["issue"], decision.get("actor") or "someone"
    if decision.get("comment_id"):
        gh.react(decision["comment_id"], "rocket")
    if gh.issue(number).get("state") != "open":
        return [f"#{number} is closed already."]
    asked = (
        f"[the questions NexKit asked]({decision['asked']})"
        if decision.get("asked")
        else ("the questions NexKit asked")
    )
    gh.comment(number, autopilot.answer_text(f"@{actor}", asked, decision["answer"], "NexKit"))
    gh.close_issue(number, "not_planned")
    answer = autopilot.logged(decision["answer"])
    return [f"Closed #{number} as not planned: @{actor} answered {answer}."]


def answer_trust(gh, cfg, decision, workflow, ref):
    """Answer a writer's `/nexkit trust`, which `route` let through, and start a sweep, which
    reads that comment (see `autopilot.vouch`). Returns lines for the log."""
    number, actor = decision["issue"], decision["actor"]
    gh.react(decision["comment_id"], "rocket")
    problem = autopilot.distrust(gh, gh.issue(number), cfg)
    if problem:
        gh.comment(number, f"NexKit autopilot still leaves this issue alone: {problem}.")
        return [f"#{number} stays alone: {problem}."]
    gh.comment(
        number,
        f"@{actor} vouched for this issue, so NexKit autopilot takes it like a writer's when it "
        "is in scope, with the parts of its split. An edit of its title or text by someone "
        "without write access ends that, until a writer comments the command again.",
    )
    return [f"@{actor} vouched for #{number}.", *autopilot.request_safely(gh, cfg, workflow, ref)]


# What a reply to a split says when the comment had text below its command line.
BELOW = "NexKit read only the command's line, not the text below it."


def _numbers(parts):
    """`parts`, issue numbers as strings, as a list of `#n` for a reply."""
    listed = [f"#{part}" for part in parts]
    if len(listed) < 2:
        return "".join(listed)
    return f"{', '.join(listed[:-1])} and {listed[-1]}"


def answer_split(gh, cfg, decision):
    """Answer a writer's `/nexkit split`, which `route` let through: check that the parts it names
    are sub-issues of this issue (`autopilot.split_parts`), reply with the parts it took, and
    store the split in the issue's state when a named part has closed already, as that part's
    end does (`host.part_ended`), then close the issue when the engine decides so and
    `close_parent_issues` is on. It runs in the issue's own queue, which may store its state.
    The reply names only issue numbers, or every sub-issue, and quotes nothing of the comment;
    when the comment had text below its command line, it says that text was not read. Returns
    lines for the log."""
    from . import host  # host imports this module

    number, actor = decision["issue"], decision["actor"]
    gh.react(decision["comment_id"], "rocket")

    def say(text):
        return f"{text} {BELOW}" if decision.get("below") else text

    subs = gh.sub_issues(number)
    parts, problem = autopilot.split_parts(gh, subs, decision["parts"])
    if problem:
        gh.comment(number, say(f"NexKit stored nothing: {problem}."))
        return [f"Stored nothing for #{number}: {problem}."]
    try:
        _, doc = host.stored(gh, cfg, number)
    except host.Refused as error:
        gh.comment(number, say(f"NexKit stored nothing: {autopilot.quoted(error)}"))
        return [f"Stored nothing for #{number}: {autopilot.logged(error)}"]
    if doc is not None and doc["state"] in ("split", "accepted"):
        gh.comment(
            number,
            say(
                "NexKit stored nothing: this issue's state already holds a split whose parts "
                "decide its end, so a `/nexkit split` does not change it."
            ),
        )
        return [f"Stored nothing for #{number}: its state already holds a split."]
    named = _numbers(parts)
    # With no number on the command's line, NexKit took every sub-issue.
    took = (
        f"@{actor} named every sub-issue of this issue, {named}, as its parts."
        if not decision["parts"]
        else f"@{actor} named {named} as the parts of this issue."
    )
    by_number = {str(sub["number"]): sub for sub in subs}
    closed = [by_number[part] for part in parts if by_number[part].get("state") == "closed"]
    if not closed:
        gh.comment(
            number,
            say(
                f"{took} NexKit records the split when "
                "the first of them closes, and closes this issue by the rules of closing parent "
                "issues once all are closed and one was completed."
            ),
        )
        return [f"Took {named} as the parts of #{number}: none is closed yet."]
    part = _last_closed(closed)
    state = autopilot.part_end(by_number[str(part)]) or "accepted"
    try:
        answer = host.part_ended(gh, cfg, number, subs, part, state, write=True)
    except host.Refused as error:
        gh.comment(number, say(f"NexKit stored nothing: {autopilot.quoted(error)}"))
        return [f"Stored nothing for #{number}: {autopilot.logged(error)}"]
    _, now = host.stored(gh, cfg, number)
    lines = [f"Took {named} as the parts of #{number}."]
    if now is not None and now["state"] in ("split", "accepted"):
        text = f"{took} NexKit stored the split."
    else:
        text = (
            f"{took} NexKit stores the split once the open sub-issues that the comment does not "
            "name close."
        )
    gh.comment(number, say(text))
    if answer == "close" and cfg["close_parent_issues"]:
        lines += close_parent(gh, cfg, number, part)[0]
        _close_done(gh, cfg, number)
    return lines


# The outcomes of a round after which a person's approval may let the merge through: one
# that GitHub refused, and a ready one that NexKit left to a person, such as for criteria
# the review could not verify, which the approval confirms.
# `pull_closed`: a pull request reopened after its round found it closed at the merge, which an
# approval merges only while the engine still holds the item as waiting for that merge.
APPROVABLE = ("merge_refused", "ready", autopilot.PULL_CLOSED)


def accept_decided(gh, pr, comment, run, actor):
    """Accept the checklist items that a person decides, which the review of the round
    `run` found not met, with a writer's approval of its head: `nexkit/review` turns green
    there, and the round's comment says who accepted them."""
    items = run.pop("decide")
    count = f"{len(items)} checklist item{'s' if len(items) > 1 else ''}"
    gh.set_status(
        run["head"],
        "nexkit/review",
        "success",
        f"@{actor} approved this commit, which accepts the {count} a person decides",
        run.get("url"),
    )
    run["decided_by"] = actor
    line = f"@{actor} approved `{run['head'][:7]}`, which accepts the {count} a person decides."
    progress.edit_run(gh, pr, comment, run, line)


def _unapprovable(gh, decision):
    """Why a writer's approval starts nothing without asking the engine, from what GitHub holds
    and without a write: `(line, comment, run)`, where `line` is None when the approval goes to
    the engine, and `comment` and `run` are the latest round's comment and record. A pull
    request with no round, and a round that did not end as `merge_refused`, `ready` or
    `pull_closed` on a success, have no state that the engine holds, so the host's own lines and
    texts stay here."""
    pr = decision["pr"]
    rounds = _rounds(gh, pr)
    found = [(c, run) for c, run in rounds if run.get("outcome") not in NOTHING_DONE]
    if not found:
        return f"#{pr} has no round to merge after the approval.", None, None
    comment, run = found[-1]
    if run.get("status") != SUCCESS or run.get("outcome") not in APPROVABLE:
        state = run.get("outcome") or run.get("status")
        return (
            f"#{pr}: its latest round is `{state}`, so the approval starts nothing.",
            comment,
            run,
        )
    return None, comment, run


def _approval(gh, cfg, decision, run, write=False):
    """What the engine says a writer's approval does after the round `run` (`host.approved`):
    `(answer, line)`, `answer` being `merge`, `accept` or `none`, and `line` the log line that
    says why nothing starts, or None. When the engine refuses to answer, the approval starts
    nothing and `line` says so. The texts are the GitHub host's own. The answer is a preview in
    the approval's own group `approved-N` (`send_approval`), and `write`, which only the `step` run
    in the item's group passes (`merge_approved`), stores it."""
    # `report` and `host` import this module.
    from . import host

    pr, issue = decision["pr"], decision["issue"]
    commit, review = decision.get("commit"), decision.get("review")
    try:
        answer = host.approved(
            gh, cfg, issue, pr, run, commit, decision.get("actor"), write=write, review=review
        )
    except host.Refused as exc:
        return None, f"#{pr}: NexKit could not decide what the approval does: {exc}"
    if answer != "none":
        return answer, None
    waits = run.get("outcome") == "ready" or run.get("decide")
    if waits and commit and commit != run.get("head"):
        # A person confirms the criteria of the commit they approved, and no other.
        return answer, (
            f"#{pr}: the approval is of `{commit[:7]}`, not of `{str(run.get('head'))[:7]}`, "
            "whose review waits for a person; it starts nothing."
        )
    return answer, f"#{pr}: nothing waits for an approval here, so it starts nothing."


def send_approval(gh, cfg, decision, workflow, ref):
    """The run of a writer's approval of a NexKit pull request, in its own group
    `approved-N`: it writes no state, and on GitHub only a `step` dispatch for the pull
    request's issue, so the merge runs in the issue's queue behind the rounds and commands
    already there (`merge_approved`), or, when the engine names a change of requirements that no
    fix round carries (its cause `requirementsUncarried`) and the approval starts nothing, one
    reply on the pull request that says why and what carries the change on (`_uncarried_reply`).
    It sends the step only when the engine answers that the approval merges or accepts
    (`host.approved`) and the read-only checks of `merge_approved` pass, since GitHub keeps one
    waiting run for the queue and a needless step could replace a command that waits. Returns
    lines for the log."""
    line, _, run = _unapprovable(gh, decision)
    if line:
        return [line]
    answer, line = _approval(gh, cfg, decision, run)
    if line:
        return [_uncarried_reply(gh, cfg, decision) or line] if answer == "none" else [line]
    pr, issue = decision["pr"], decision["issue"]
    actor = decision.get("actor") or "someone"
    commit = decision.get("commit")
    head = (gh.pull(pr).get("head") or {}).get("sha")
    if commit and head and head != commit:
        return [moved_head(pr, commit, head)]
    note = APPROVAL.format(pr, decision["review"])
    try:
        autopilot.request_step(gh, workflow, ref, issue, note=note, auto="false")
    except GitHubError as exc:
        return [f"Could not send @{actor}'s approval of #{pr} to #{issue}'s queue: {exc}"]
    return [f"#{pr}: sent @{actor}'s approval to #{issue}'s queue."]


def _uncarried_reply(gh, cfg, decision):
    """The log line of the one reply that `decision`'s approval gets on its pull request when the
    engine's `needPerson` notice in the item's stored state names a change of requirements that no
    fix round carries as its cause (`requirementsUncarried`), since the approval starts nothing
    then and would look dropped; None, with nothing written, otherwise. The host decides nothing
    here: the notice is the engine's own answer, which stays pending while attention says it.
    It reads the stored state and writes no state, so it is no second writer of the item. The
    text holds only the approver's login in a code span, so it mentions no one again, a short
    commit id and fixed text."""
    # `report` and `host` import this module.
    from . import host

    pr, issue = decision["pr"], decision["issue"]
    try:
        doc = host.stored(gh, cfg, issue)[1]
    except host.Refused:
        return None
    except GitHubError as error:
        print(f"::warning::Could not read the stored state of #{issue} for a reply: {error}")
        return None
    notices = (doc or {}).get("pending") or []
    if not any(
        a["kind"] == "needPerson" and a.get("cause") == "requirementsUncarried" for a in notices
    ):
        return None
    # Only what GitHub allows in a login and a commit id gets into the text.
    actor = decision.get("actor") or ""
    actor = actor if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\[\]-]*", actor) else "someone"
    commit = decision.get("commit") or ""
    of = f" `{commit[:7]}`" if re.fullmatch(r"[0-9a-f]{7,64}", commit) else ""
    gh.comment(
        pr,
        f"`@{actor}` approved{of}, and that starts nothing: the requirements changed since the "
        "review, and no round carries the change on yet. Comment `/nexkit fix <the change>` on "
        "this pull request, or request changes in a review that says the change, to carry it on. "
        "The checks and the review then run again.",
    )
    return f"#{pr}: @{actor}'s approval starts nothing while the change waits for a fix; replied."


def merge_approved(gh, cfg, decision, workflow, ref):
    """Merge a NexKit pull request that a writer approved, in the issue's queue (the `step`
    that `send_approval` sent), as the engine answers (`host.approved`), whose answer it stores
    in the item's state, as the item's group is the one writer of it: its latest round ended
    as `merge_refused`, `ready`, or `pull_closed` before it was reopened (while the item still
    waits for its merge), on the head that its checks and review passed, with the guards of
    every merge (see `report.merge_pull`): a head that moved since gets a review instead. A
    round on its way, any other outcome, or, for
    a `ready` round, an approval of another commit than its head starts nothing, and neither
    does `merge.auto` off for a round with nothing a person decides. A label that holds its
    issue keeps the merge back, which the host reads after the engine answered a merge. A round
    whose review found checklist items not met that a person decides takes the approval as their
    decision, on its head only: `nexkit/review` turns green, and the pull request merges with
    `merge.auto`. An engine that refuses to answer leaves GitHub as it is. Returns lines for the
    log."""
    # `report` imports this module.
    from .report import READY

    pr, issue, actor = decision["pr"], decision["issue"], decision.get("actor") or "someone"
    line, comment, run = _unapprovable(gh, decision)
    if line:
        return [line]
    answer, line = _approval(gh, cfg, decision, run, write=True)
    if line:
        return [line]
    if answer == "accept":
        # With `merge.auto` off, a person merges it now.
        run["attention"] = READY
        accept_decided(gh, pr, comment, run, actor)
        return [f"#{pr}: @{actor} accepted the checklist items a person decides."]
    intro = f"@{actor} approved the pull request."
    return _merge_after(gh, cfg, issue, pr, comment, run, actor, intro, workflow, ref)


def _merge_after(gh, cfg, issue, pr, comment, run, actor, intro, workflow, ref):
    """What follows the engine's answer `merge` for the NexKit pull request `pr` of `issue`,
    whose latest round is `run`, in `comment`: nothing while the implement round still runs or
    the issue is held, otherwise the items a person decides are accepted for `actor`, if any,
    and the merge is tried, with `intro` as the first line of the round's comment. Returns
    lines for the log."""
    from .report import merge_waiting

    if implementing(gh, issue):
        return [f"#{pr}: the implement round on #{issue} still runs; it merges by itself."]
    label = autopilot.held(gh, cfg, issue)
    if label:
        return [f"#{pr}: #{issue} is on hold (`{label}`), so NexKit does not merge it."]
    if run.get("decide"):
        accept_decided(gh, pr, comment, run, actor)
    base = (gh.pull(pr).get("base") or {}).get("ref") or ref
    step = {"pull": pr, "number": issue, "round_comment": comment["id"], "base": base}
    return [merge_waiting(gh, cfg, {**step, "intro": intro}, workflow, ref)]


def _confirmations(gh, decision):
    """Whether a writer's ticks confirm every criterion that the review of the NexKit pull
    request `decision["pr"]` could not verify, from what GitHub holds and without a write:
    `(line, comment, run, head, logins)`. `line` is None when they do, and then `comment` and
    `run` are the latest round's comment and record, `head` the pull request's head and
    `logins` who confirmed, each once, in the order of the criteria. Otherwise `line` says why
    nothing starts. The round must be `ready` on the pull request's head (and on
    `decision["head"]`, when it names one), with no checklist item that a person decides, and
    with criteria that the review could not verify. A tick counts when a writer made it after
    the round's comment was posted (`state.confirmed_criteria`), on the plan's latest comments
    whose edit history ends where the comment stands. The plan's boxes and the review's
    criteria must match by position, as `report.tick_plan` matches them."""
    from .report import criterion_status, unverified

    def no(line):
        return line, None, None, None, None

    pr, issue = decision["pr"], decision["issue"]
    line, comment, run = _unapprovable(gh, decision)
    if line:
        return no(line)
    if run.get("outcome") != "ready" or run.get("decide"):
        return no(
            f"#{pr}: its latest round is not `ready` with nothing for a person to decide, so "
            "the ticks start nothing."
        )
    head = (gh.pull(pr).get("head") or {}).get("sha")
    if not head or head != run.get("head") or head != decision.get("head", head):
        return no(f"#{pr}: the head moved since its round, so the ticks start nothing.")
    _, state = read_state(gh.comments(pr))
    feedback = (state or {}).get("feedback") or {}
    review = feedback.get("review")
    if feedback.get("head") != head or not unverified(review):
        return no(f"#{pr}: its review has no criterion to confirm.")
    criteria = review.get("criteria") or []
    comments = gh.comments(issue)
    plan = latest_plan(comments)
    first = next((c for c in comments if plan and c["id"] == plan["id"]), None)
    ordered = plan_comments(comments, first) if first else None
    if not ordered:
        return no(f"#{issue} has no whole plan to read the ticks of.")
    bodies = [c.get("body") or "" for c in ordered]
    boxes = criteria_boxes(bodies)
    if len(boxes) != len(criteria):
        return no(f"#{issue}: the plan and the review have different criteria.")
    now = [(box[0], box[2], box[3]) for box in boxes]
    histories = []
    for at, one in enumerate(ordered):
        history = gh.comment_revisions(one)
        # The history must end where the comment stands, or who ticked is unknown.
        if history and history[-1][1] is not None:
            last = [*bodies[:at], history[-1][1], *bodies[at + 1 :]]
            if [(b[0], b[2], b[3]) for b in criteria_boxes(last)] != now:
                history = None
        histories.append(history)
    confirmed = confirmed_criteria(histories, comment.get("created_at"), gh.can_write)
    wanted = [i for i, c in enumerate(criteria) if criterion_status(c) == "unverifiable"]
    if any(i not in confirmed for i in wanted):
        return no(f"#{pr}: a criterion the review could not verify is still not confirmed.")
    logins = list(dict.fromkeys(confirmed[i] for i in wanted))
    return None, comment, run, head, logins


def send_confirmation(gh, cfg, decision, workflow, ref):
    """The run of a writer's edit of the plan comment, in its own group `criteria-N`: it writes
    nothing on GitHub, and no state, but a `step` dispatch for the issue, so the merge runs in
    the issue's queue behind the rounds and commands already there (`merge_confirmed`). It
    sends the step only when the ticks confirm every criterion the review could not verify
    (`_confirmations`) and the engine would merge (`host.approved`, which only previews),
    since GitHub keeps one waiting run for the queue and a needless step could replace a
    command that waits. Returns lines for the log."""
    from . import host

    pr, issue = decision["pr"], decision["issue"]
    line, _, run, head, logins = _confirmations(gh, decision)
    if line:
        return [line]
    try:
        answer = host.approved(
            gh, cfg, issue, pr, run, head, logins[0], name=f"criteria-{pr}-{head}"
        )
    except host.Refused as exc:
        return [f"#{pr}: NexKit could not decide what the ticks do: {exc}"]
    if answer != "merge":
        return [f"#{pr}: nothing waits for the ticks here, so they start nothing."]
    try:
        autopilot.request_step(
            gh, workflow, ref, issue, note=CRITERIA.format(pr, head), auto="false"
        )
    except GitHubError as exc:
        return [f"Could not send the confirmations of #{pr} to #{issue}'s queue: {exc}"]
    return [f"#{pr}: sent the confirmations of the criteria to #{issue}'s queue."]


def merge_confirmed(gh, cfg, decision, workflow, ref):
    """Merge a NexKit pull request whose unverified criteria a writer's ticks confirmed, in the
    issue's queue (the `step` that `send_confirmation` sent): check everything again, since a
    writer may have cleared a tick or a round moved the head while the step waited, then ask the
    engine as for an approval of the head, named `criteria-<pr>-<head>` so that it never clashes
    with a review's, and store its answer. Then it does what `merge_approved` does after the
    answer, with the writers who confirmed as the intro. Returns lines for the log."""
    from . import host

    pr, issue = decision["pr"], decision["issue"]
    line, comment, run, head, logins = _confirmations(gh, decision)
    if line:
        return [line]
    try:
        answer = host.approved(
            gh, cfg, issue, pr, run, head, logins[0], write=True, name=f"criteria-{pr}-{head}"
        )
    except host.Refused as exc:
        return [f"#{pr}: NexKit could not decide what the ticks do: {exc}"]
    if answer != "merge":
        return [f"#{pr}: nothing waits for the ticks here, so they start nothing."]
    who = " and ".join(f"@{login}" for login in logins)
    intro = f"{who} confirmed the criteria the review could not verify."
    return _merge_after(gh, cfg, issue, pr, comment, run, logins[0], intro, workflow, ref)


def maintain(gh, decision, cfg, *, workflow="", ref="", alerts=None):
    """Run the decision's task. Returns lines for the job log. `alerts` is the client whose
    token may read Dependabot alerts, or None: see `autopilot.check_dependabot`."""
    task = decision["task"]
    if task == LIMITED:
        return limited_command(gh, cfg, decision, workflow, ref)
    if task == HELD:
        return held_action(gh, cfg, decision, workflow, ref)
    if task == "trust":
        return answer_trust(gh, cfg, decision, workflow, ref)
    if task == "split":
        return answer_split(gh, cfg, decision)
    if task == "close_answer":
        return close_answered(gh, decision)
    if task == "approval":
        return send_approval(gh, cfg, decision, workflow, ref)
    if task == "approved":
        return merge_approved(gh, cfg, decision, workflow, ref)
    if task == "criteria":
        return send_confirmation(gh, cfg, decision, workflow, ref)
    if task == "confirmed":
        return merge_confirmed(gh, cfg, decision, workflow, ref)
    if task == "parents":
        issue = decision["issue"]
        # This is the closed issue's own run: its `close` has happened, whoever did it.
        _close_done(gh, cfg, issue)
        lines = close_parents_safely(gh, cfg, issue) if cfg["close_parent_issues"] else []
        lines += send_part_end(gh, issue, workflow, ref)
        return lines + autopilot.request_safely(gh, cfg, workflow, ref, issue)
    if task == "part_ended":
        return record_part_end(gh, cfg, decision)
    if task == "autopilot":
        # Even an event that changes nothing in scope, such as a milestoned issue with
        # `null`, starts a sweep: its run joins the group `nexkit-autopilot`, where it may
        # have replaced a sweep that waited.
        return autopilot.request_safely(gh, cfg, workflow, ref)
    if task == "sweep":
        lines = [wait_for_end(gh, decision["after"])] if decision.get("after") else []
        busy = set()
        if autopilot.takes(cfg):
            closed = decision.get("closed")
            sent = []
            lines += autopilot.sweep(gh, cfg, workflow, ref, closed, busy, alerts=alerts, sent=sent)
            # So the next sweep sees what the steps did, and sends none twice.
            if sent:
                lines.append(wait_for_ends(gh, sent))
        if cfg["conflicts"]["auto_resolve"]:
            # After the commands it started, which merge the base branch themselves.
            max_rounds = cfg["conflicts"]["max_rounds"]
            # Without autopilot, nothing else ends a round whose report did not finish.
            settle = not autopilot.takes(cfg)
            lines += resolve_conflicts(
                gh, ref, workflow, ref, max_rounds, skip=busy, settle=settle, cfg=cfg
            )
        lines += delete_stale_branches(gh)
        return lines or ["Nothing to start."]
    if task == "step":
        return autopilot.step(gh, cfg, decision["issue"], workflow, ref)
    if task == "ci":
        return autopilot.after_ci_run(gh, cfg, decision, workflow, ref)
    if task == "on_base":
        return on_base_round(gh, cfg, decision, workflow, ref)
    if task == "lost":
        # The sweep waits for this run to end, so it sees that the command never ran, and
        # what `route` answered when it refused it.
        if decision.get("number") and decision.get("reason"):
            try:
                autopilot.note_refused(
                    gh, decision["number"], decision["after"], decision["reason"]
                )
            except GitHubError as exc:  # StateMoved is one
                print(f"warning: could not store the refusal: {exc}", file=sys.stderr)
        return autopilot.request_safely(
            gh, cfg, workflow, ref, after=decision["after"], sent_as=dispatches.REFUSED_SWEEP
        )
    if task == "conflicts":
        return resolve_conflicts(
            gh,
            decision["base"],
            workflow,
            ref,
            cfg["conflicts"]["max_rounds"],
            settle=not autopilot.takes(cfg),
            cfg=cfg,
        )
    if task == "resume":
        calls = decision.get("calls")
        reset = parse_iso(calls) if calls else None
        return resume_with_waits(gh, cfg, workflow, ref, calls=reset, sleep=time.sleep)
    if task == "resumed":
        return resume_one(gh, cfg, decision["number"], decision["comment"], workflow, ref)
    if task == "schedule":
        lines = []
        if cfg["usage_limit"]["resume"] or cfg["retry"]["wait_minutes"]:
            try:
                lines += check_paused(gh, cfg, workflow, ref)
            except GitHubError as exc:
                print(f"warning: could not resume paused runs: {exc}", file=sys.stderr)
        if cfg["conflicts"]["auto_resolve"]:
            # Also catches base branch moves whose push started no run.
            settle = not autopilot.takes(cfg)
            max_rounds = cfg["conflicts"]["max_rounds"]
            lines += resolve_conflicts(gh, ref, workflow, ref, max_rounds, settle=settle, cfg=cfg)
        if autopilot.takes(cfg):
            # Only this run reads the artifacts of passing runs, once each: see
            # `autopilot.check_flaky_tests`.
            try:
                where = autopilot.locate(gh, cfg)
                run_id = os.environ.get("GITHUB_RUN_ID", "")
                lines += autopilot.check_flaky_tests(gh, cfg, where, ref, workflow, run_id)
            except GitHubError as exc:
                lines.append(f"Could not record flaky tests: {exc}")
        # Also catches events that started no run, or a run that was lost.
        return lines + autopilot.request_safely(gh, cfg, workflow, ref)
    raise ValueError(f"Unknown maintenance task: {task}")


# The `issue_comment` event of the writer's command, as `limited_command` builds it from the
# hand-over, which holds the event's own command, note, target, comment id and author.
LIMITED_COMMENT = "/nexkit {command}"


def limited_event(decision):
    """The `issue_comment` event of the writer's command that `decision`, the hand-over of
    `route.limited_handover`, holds, for `route.route` to decide again."""
    body = LIMITED_COMMENT.format(command=decision["command"])
    body += f" {decision['note']}" if decision["note"] else ""
    issue = {"number": int(decision["target"])}
    if decision.get("on_pull"):
        issue["pull_request"] = {}
    user = {"login": decision["actor"], "type": "User"}
    return {
        "action": "created",
        "issue": issue,
        "comment": {"id": int(decision["comment_id"]), "body": body, "user": user},
    }


def limited_command(gh, cfg, decision, workflow, ref, now=None, sleep=time.sleep):
    """Pause the writer's command that a GitHub rate limit stopped in `route` (`decision`,
    `route.limited_handover`) until the limit resets, then start it again once, as the writer's
    command: the command is routed again as the writer's comment (`route.route`), which stores it
    in the item's state as it does for any command; the engine then stores a `githubLimit` wait
    that ends at the reset, which counts no budget (`host.lost_again`); and a paused run comment
    shows the table's ⏸️ line with its resume record.

    A reset at most `route.LIMITED_WAIT` away is slept for first, with no GitHub call, since
    GitHub refuses them; then a `step` into the item's queue resumes the command at once
    (`resume_one`), which says "Resumed ..." and starts the round as `(resumed)`. A reset farther
    away is not slept for, and a reset that GitHub gave none ends `usage_limit.retry_minutes`
    after the stop (`pauses.unknown_reset`), with the line that says NexKit could not read it:
    the run that waits for paused commands, or the hourly schedule, starts the command then
    (`autopilot.wait_for_resume`). The author must be able to write
    before anything is stored or sent: `route` could not check it. Nothing runs here but the
    host's own code: no agent, no repository code. Returns lines for the job log. `now` gives the
    clock (`datetime.now` when None) and `sleep` waits, for the tests."""
    from . import host, item_state

    reset, stopped = parse_iso(decision["reset"]), parse_iso(decision["at"])
    target, command, actor = int(decision["target"]), decision["command"], decision["actor"]
    if command not in (*ISSUE_COMMANDS, *PR_COMMANDS) or stopped is None:
        return [f"Nothing to start: the hand-over of #{target} is not a command."]
    clock = now or datetime.now
    slept = reset is not None and reset - stopped <= route.LIMITED_WAIT
    if slept:
        sleep(max(0.0, (reset + timedelta(seconds=1) - clock(UTC)).total_seconds()))
    # The end of the wait that the engine stores: the reset, or `retry_minutes` after the stop.
    until = reset if reset is not None else pauses.unknown_reset(cfg, stopped)
    # The number that a reply names: a person's pull request is named only where its own
    # command, `/nexkit review`, is the step (`route._decide`).
    named = target if decision.get("on_pull") else None
    person = False
    try:
        if not gh.can_write(actor):
            gh.comment(target, NEEDS_WRITE.format(actor=actor))
            return [f"@{actor} cannot write, so /nexkit {command} on #{target} starts nothing."]
        event = limited_event(decision)
        item = route.queue_item(gh, "issue_comment", event)
        host.store_created(gh, cfg, item)
        taken = host.take(gh, cfg, item)
        # The first routing may have stored the command before the limit stopped it, so the
        # engine's `answered` is this command's own (`stored`).
        found = route.route(gh, "issue_comment", event, cfg=cfg, taken=taken, stored=True)
        if found["action"] == "none":
            # The engine refused the command, as it would have in `route`: the same reply.
            if found.get("reply_to"):
                gh.comment(found["reply_to"], found["reason"])
            return [f"Did not start /nexkit {command} on #{target} again: {found['reason']}"]
        if found["action"] == "maintain":
            return maintain(gh, found, cfg, workflow=workflow, ref=ref)
        person = bool(found.get("person"))
        step = host.lost_again(
            gh,
            cfg,
            gh.issue(found["issue"]),
            {},
            now=stopped,
            what=f"GitHub's API rate limit stopped /nexkit {command} in route",
            fields={"command": command, "target": found["target"], "note": decision["note"]},
            person=True,
            limit=until,
            write=True,
        )
        if not step or not step.get("pause"):
            return _unstored(gh, target, step, command, None if person else named)
        return _pause_and_resume(
            gh, found, step, workflow, ref, cfg, reset is not None, slept, clock(UTC)
        )
    except (host.Refused, item_state.StateError) as exc:
        refused = exc if isinstance(exc, host.Refused) else host.Unfit(str(exc))
        pull = named if isinstance(refused, host.Unread) or not person else None
        return _limited_reply(gh, target, host.refused_reason(refused, pull), exc)
    except GitHubError as exc:
        unread = host.Unread(f"GitHub could not be read for #{target}: {exc}")
        return _limited_reply(gh, target, host.refused_reason(unread, named), exc, raises=exc)


def held_action(gh, cfg, decision, workflow, ref, now=None, sleep=time.sleep):
    """Carry on a person's approval, confirmation or plan edit that a transient GitHub error
    stopped in `route` (`decision`, `route._person_stopped`): show the waiting line where the
    person acted, sleep until GitHub's rate limit resets (at most `route.LIMITED_WAIT` away, as
    `route` checked) or `route.HELD_WAIT` when it gave no reset, then route the action again
    once (`route.held_again`) and carry out what it decides. A second stop gets the reply of
    `route`. A line that GitHub refuses is only logged, and the action still runs again. It does
    nothing when the setting of the action it carries on is off, as `cmd_route` would have
    dropped the action. Nothing runs here but the host's own code: no agent, no repository code.
    Returns lines for the job log. `now` gives the clock (`datetime.now` when None) and `sleep`
    waits, for the tests."""
    kind, place = decision["kind"], decision["place"]
    task = STOPPED[kind].task
    if not enabled(task, cfg):
        return [f"Nothing to carry on at #{place}: the settings of the {task} task are off."]
    stopped, reset = parse_iso(decision["at"]), parse_iso(decision["reset"])
    until = reset if decision["rate_limited"] and reset is not None else stopped + HELD_WAIT
    try:
        gh.comment(place, route.held_line(decision))
    except GitHubError as exc:
        print(f"Could not post the waiting line: {exc}", file=sys.stderr)
    clock = now or datetime.now
    sleep(max(0.0, (until + timedelta(seconds=1) - clock(UTC)).total_seconds()))
    found = route.held_again(gh, decision)
    if found["action"] == "none":
        if found.get("reply_to"):
            try:
                gh.comment(found["reply_to"], found["reason"])
            except GitHubError as exc:
                print(f"Could not reply: {exc}", file=sys.stderr)
        return [f"Did not carry on the {kind} at #{place} again: {found['reason']}"]
    if found["action"] == "maintain" and enabled(found["task"], cfg):
        return maintain(gh, found, cfg, workflow=workflow, ref=ref)
    return [f"Nothing to carry on at #{place}: {found['task']} is off."]


def _limited_reply(gh, target, reason, error, raises=None):
    """Post `reason` on `target` as the reply to a command that could not start again, and say so
    in the log. When GitHub refuses the reply and `raises` is given, that error fails the job."""
    try:
        gh.comment(target, reason)
    except GitHubError as exc:
        print(f"Could not reply: {exc}", file=sys.stderr)
        if raises is not None:
            raise raises from None
    return [f"Did not start the command on #{target} again: {error}"]


def _unstored(gh, target, step, command, pull):
    """The log lines, and a reply, for a command whose stored state holds no run that the rate
    limit stopped, so the engine stored no wait: the reply is what the step waits for, or the
    report-a-bug step of a state that holds no run of the command."""
    from . import host

    reason = step.get("reason") if step and step.get("state") == "waits" else None
    if not reason:
        unfit = host.Unfit(f"The item's stored state holds no run of /nexkit {command}.")
        reason = host.refused_reason(unfit, pull)
    return _limited_reply(gh, target, reason, "the engine stored no wait")


def _pause_and_resume(gh, found, step, workflow, ref, cfg, known, slept, now):
    """Show the command that `route` decided (`found`) as paused until the reset, with the resume
    record `step` holds, and have it resume: when the wait has ended, because the job slept for
    it (`slept`) or it ended by `now`, send the `step` that resumes it into the item's queue; else
    start the run that waits for paused commands (`autopilot.wait_for_resume`), which may be the
    hourly schedule alone. `known` is whether GitHub gave the reset. Returns lines for the log."""
    target, pause = found["target"], step["pause"]
    command = pause["command"]
    key = pauses.known(pause.get("for")) or "githubLimit"
    shown = f"`/nexkit {command}`" + (" with the same note" if pause["note"] else "")
    line = pauses.paused_line(key, shown, pause["at"], known)
    stop = {
        "status": PAUSED,
        "outcome": "paused",
        "limited": autopilot.LIMITED_IN_ROUTE,
        "resume": pause,
    }
    found = {**found, "started_by": progress.started_by(gh, found)}
    comments = gh.comments(target)
    if found.get("pr"):
        comment_id, row = progress.find_round(comments, found)
        row.update(stop, head=found["head"], checks=None, verdict=None, tokens=None)
    else:
        comment_id, row = progress.command_run(comments, found, **stop)
    posted = progress.save_run(gh, target, comment_id, render_run(row, line), comments)
    log = f"Paused /nexkit {command} on #{target} until {pause['at']}"
    at = parse_iso(pause["at"])
    if slept or (at is not None and at <= now):
        autopilot.request_step(gh, workflow, ref, target, note=RESUMED.format(posted), auto="false")
        return [f"{log}, and sent its resume."]
    failed = autopilot.wait_for_resume(gh, cfg, at, now, workflow, ref)
    return [f"{log}.", *([failed] if failed else [])]
