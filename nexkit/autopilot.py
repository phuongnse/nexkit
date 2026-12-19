"""Autopilot: work through the open issues in scope without commands.

A sweep looks at every open issue in scope and finds the one step that moves it on:
`/nexkit plan` for a ready issue, `/nexkit go` for a plan that needs nobody. It carries
out no issue's step itself: for each issue whose step writes, it sends a `step` dispatch,
which carries the step out in the issue's own concurrency group (see `step`). It still
labels NexKit's own issues, reports CI failures and Dependabot alerts, posts done notices
and, in the same job, writes conflict rounds on pull requests (see `resolve_conflicts`).
Sweeps run in the `maintain` job, one at a time in the `nexkit-autopilot` concurrency group,
and send steps with `workflow_dispatch`, like automatic rounds. They hold no agent credential and
never check out repository code. Events start them: the end of a run, an issue that opens,
closes or comes into scope, a closed milestone, a finished run on the default branch of a
workflow in `merge.after_workflows` or `autopilot.watch_workflows`; the hourly schedule
catches the rest.

Everything a sweep knows comes from GitHub: the issues in scope, their dependencies and
sub-issues, and NexKit's own markers. One record comment per issue says which command
autopilot started last, and for which state of the issue, so a command starts only once.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import posixpath
import re
import string
import sys
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import dispatches, item_state, pauses, textutil
from .checks import same_test, test_name
from .config import SEVERITIES, after_workflow_names, autopilot_labels, watched_workflows
from .github import (
    DOWNLOAD_LIMIT,
    LOG_CUT,
    TRUSTED_ASSOCIATIONS,
    GitHubError,
    alerts_off,
    run_url,
)
from .progress import COMMANDS, STATUS_CONTEXTS, StateMoved, edit_run, save_state
from .redact import Redactor
from .route import (
    AFTER_RUN,
    RUN_ID,
    SPLIT,
    STEP,
    TRUST,
    branch_for,
    comment_command_line,
    implementing,
    issue_from_branch,
    parse_command,
    retry_kind,
    split_numbers,
)
from .runlog import write_summary
from .state import (
    ACTIONS_BOT,
    BOT_LOGINS,
    CONTINUED,
    FAILURE,
    NEEDS_A_PERSON,
    NOTHING_DONE,
    PAUSED,
    PLAN_MARKER,
    RUNNING,
    SUCCESS,
    TEXT_LIMIT,
    _plan_part,
    answers_marker,
    answers_record,
    answers_text,
    bot_record,
    by_bot,
    changed_by,
    ci_wait_reason,
    closes_issue,
    find_run,
    formatting_only,
    inert_markers,
    is_bot,
    latest_plan,
    part_change_marker,
    part_change_record,
    plan_data,
    planned_parts,
    protected_of,
    questions,
    read_state,
    recommended_option,
    replans_issue,
    round_questions,
    run_action,
    run_body,
    run_comments,
    run_kinds,
    unticked,
    waiting_options,
)
from .textutil import MAX_PARTS
from .usage import PAUSE_WINDOW, iso, parse_iso, shown

# The dispatch that starts a sweep. Its `number` input is not a number, so `nexkit item`
# names it `autopilot`, which gives every sweep the group `nexkit-autopilot`: one runs at a
# time, and GitHub keeps only the latest waiting one, which sees everything the others would.
# The calls of GitHub's API that the App needs for one round. A sweep starts no command while
# the App has fewer left (`calls_wait`). An estimate, not a measurement.
ROUND_CALLS = 500
SWEEP = {"command": "autopilot", "number": "autopilot", "note": "", "auto": "false"}
# The `auto` input of the commands autopilot starts.
AUTO = "autopilot"
# The dispatch that carries out one issue's step. `nexkit item` names it by the issue, so it
# joins the group of the issue's commands and of its pull request's rounds.
STEP_INPUTS = {"command": STEP, "number": "", "note": "", "auto": AUTO}
RECORD_PREFIX = "<!-- nexkit:autopilot "
RECORD_PATTERN = re.compile(r"<!-- nexkit:autopilot ([A-Za-z0-9+/=]+) -->\s*\Z")
DONE = "<!-- nexkit:autopilot-done -->"
# The reply to a writer's change after the merge or the close. Its record holds the names of
# the changes it answered, so that each gets one reply (`after_close`).
AFTER_CLOSE_PREFIX = "<!-- nexkit:after-close "
AFTER_CLOSE_PATTERN = re.compile(r"<!-- nexkit:after-close ([A-Za-z0-9+/=]+) -->")
# How long after its merge or close an issue is looked at for such changes.
AFTER_CLOSE_DAYS = 7
# A run in these states carries on by itself, or a run is on its way.
ACTIVE = {RUNNING, PAUSED, CONTINUED}
# A run that continues a paused one and has not started after this long did not start, nor
# did the round that a round started next by itself. A command that autopilot started is
# lost sooner: once its own run ended, or after `autopilot.lost_after_minutes` when that run
# cannot be read.
LOST = timedelta(hours=6)
# How many times in a row one command waits for a GitHub rate limit's record within `LOST`; the
# next one is a lost run (`_limited_in_a_row`).
MAX_LIMITED = 2
# What the comment of a run that ended without a report says once a sweep finds it.
REPORTLESS = "the run ended without a report"
# How long after the last start autopilot starts a command again whose run GitHub never
# started, or that ended without a report: at once, then later and later, so a few runs
# lost to GitHub, or an outage of GitHub Actions, cost no person's time; then a person
# decides. These tries run no agent unless the run gets that far.
AGAIN = (
    timedelta(0),
    timedelta(minutes=30),
    timedelta(minutes=60),
    timedelta(minutes=120),
)
# What the record keeps from one start to the next.
# The time of the latest split or revision is kept too: `unfiled` tells a plan posted after it, a
# new plan of the split, from a split cut short.
STICKY = ("split_asked", "titles_asked", "parts_asked", "fewer_asked", "split_at")
# The note on the plan that autopilot asks for after an agent ran out of time.
SPLIT_NOTE = (
    "The last implement or fix round did not finish within its time limit. Split this issue: "
    "return `too_large` with parts that can each be done and tested in one session. Say in "
    "the summary why the round did not finish: too much work, or a failure whose cause it "
    "did not find. For too much work, put slow, mechanical work, such as test fixtures or "
    "settings in every environment, in its own part, apart from the change in behaviour. "
    "For a failure whose cause was not found, make the first part a diagnosis that finds the "
    "cause, with evidence, before any part changes code for it. Title each part by its own "
    "behaviour, never by this issue's title, and order the parts so that each leaves the "
    "default branch working."
)
# The note on the plan that autopilot asks for again when parts are titled like the issue.
TITLE_NOTE = (
    "NexKit autopilot did not create the parts of the last plan, because these titles repeat "
    "this issue's title: {titles}. Return the split again, with each part titled by its own "
    "behaviour."
)
# The note on the plan that autopilot asks for again when a plan is too large and suggests
# no parts.
PARTS_NOTE = (
    "NexKit autopilot could not split this issue, because the last plan says it is too large "
    "for one session but suggests no parts. Return `too_large` with parts that can each be "
    "done and tested in one session, each titled by its own behaviour, and order them so "
    "that each leaves the default branch working. If the work fits one session after all, "
    "return a plan that is not too large."
)
# The note on the plan that autopilot asks for again when a plan has more parts than it
# files.
FEWER_NOTE = (
    "NexKit autopilot did not split this issue, because the last plan has {parts} parts and "
    "NexKit files at most {most}. Return the split again with at most {most} parts: make "
    "fewer, larger parts, each titled by its own behaviour. A part still too large for one "
    "session is split again when it is planned."
)
PART = re.compile(r"\A<!-- nexkit:part (\d+) -->")
# How deep parts go: the issue first split is at depth 0, its parts at 1, their parts at 2.
# An issue at `autopilot.max_depth` is not split again; a person decides. The reason is
# filled in with that setting.
DEPTH_REASON = "it is a part {depth} levels deep, which autopilot splits no further"
# What a person does with an issue at `autopilot.max_depth` whose plan is too large.
DEPTH_DO = (
    "split it by hand into sub-issues that each fit one session, with the `request` skill "
    "(each reads every issue above it, as NexKit's parts do), or implement it by hand"
)
# The most parent issues that a sweep walks up from an issue: GitHub's own nesting limit.
LINEAGE = 8
# The most open issues that the work of one issue may wait for as its named prerequisites.
MAX_PREREQUISITES = 10
# A bug issue that autopilot opened because a workflow failed twice on the default branch,
# and the commit each of its reports is about.
# The workflow file and the run that opened an issue, at the start of its text, where
# nothing the workflow quotes can be.
WORKFLOW_ISSUE = re.compile(r"\A<!-- nexkit:workflow ([A-Za-z0-9_.-]+) (\d+) -->")
# What may start a run whose issue autopilot takes; a dispatch only by a writer or NexKit.
WORKFLOW_EVENTS = ("schedule", "push", "workflow_dispatch")
CI_BUG_PREFIX = "<!-- nexkit:ci "
CI_BUG = re.compile(r"\A<!-- nexkit:ci ([A-Za-z0-9_.-]+) -->")
CI_SHA_PREFIX = "<!-- nexkit:ci-sha "
# Only in the markers that end a report, after its log excerpts and the tests it names:
# the commit, then since NexKit 5.0 the failed attempt, then since 4.3 the run attempts.
CI_SHA = re.compile(
    r"<!-- nexkit:ci-sha ([0-9a-f]+) -->"
    r"(?=(?:\s*<!-- nexkit:ci-failed [A-Za-z0-9+/=]+ -->)?"
    r"(?:\s*<!-- nexkit:ci-runs [0-9. ]+ -->)?\s*\Z)"
)
# What a red branch's report records of the latest failed attempt of its run: the run, and
# for each failed job the commands of its `run` steps that failed, from the job's log, and
# the tests its error annotations name (see `checks.test_name`). A pull request whose
# failing checks run only those commands, and fail only those tests, waits for the bug
# issue instead of a fix round. A report from before NexKit names no tests. Only on the
# line before the run attempts' marker that ends the report.
CI_FAILED_PREFIX = "<!-- nexkit:ci-failed "
CI_FAILED = re.compile(
    r"<!-- nexkit:ci-failed ([A-Za-z0-9+/=]+) -->(?=\s*<!-- nexkit:ci-runs [0-9. ]+ -->\s*\Z)"
)
# How a job's log starts a step, with the first line of the step's command, and how it ends
# a step whose command failed or ran out of time.
LOG_STEP = re.compile(r"##\[group\]Run (.*)")
LOG_FAILED = re.compile(
    r"##\[error\](?:Process completed with exit code [1-9]|The action .* has timed out)"
)
# An issue that autopilot opened for one failure in the runs of a workflow on the default
# branch that passed only when run again, or that failed and a newer run overtook. Its
# marker names the workflow and a key for the failure, and for a test, a key for the test
# after it, which a test's JUnit name and its annotation share. One from NexKit 4.3.0 names
# only the workflow and holds every failure of its runs; it gets no new records.
CI_FLAKY_PREFIX = "<!-- nexkit:ci-flaky "
CI_FLAKY = re.compile(
    r"\A<!-- nexkit:ci-flaky ([A-Za-z0-9_.-]+)(?: ([0-9a-f]{16})(?: ([0-9a-f]{16}))?)? -->"
)
# Error annotations of a failed job name its failures: test reporters title them with the
# test's name and point them at its file and line. The runner's own annotation, such as
# this one, points at the workflow and names nothing.
CI_GENERIC = re.compile(r"Process completed with exit code \d+")
# A run whose failures would open more issues than this records those failures on one issue
# for the run instead: so many at once have one cause, such as a broken runner.
CI_NEW_ISSUES = 5
# GitHub's longest issue title. A CI failure's title keeps its whole name and is cut, at a
# word boundary, only past this.
CI_TITLE = 256
CI_TITLE_CUT = " (cut: the issue's first line holds it whole)"
# A test reporter's annotation title names a test by its path of describe blocks, such as
# "OrderHistory > pages through more than twenty orders"; the last segment is the test.
CI_TEST_SEGMENT = re.compile(r" (?:›|>) ")
# The most failures a red branch's title names one by one.
CI_TITLE_FAILURES = 3
# The run attempts that a bug or flaky-run report records, where it ends the text, so each
# run and attempt is recorded once.
CI_RUNS_PREFIX = "<!-- nexkit:ci-runs "
CI_RUNS = re.compile(r"<!-- nexkit:ci-runs ([0-9. ]+) -->\s*\Z")
# The runs of each workflow a sweep looks at: one page, newest first, of which the latest
# run, those created in the last day and those a bug issue reports. Sweeps run at least
# hourly, so the day covers missed sweeps; the records say what is new.
CI_RUNS_LIMIT = 100
CI_LOOK_BACK = timedelta(days=1)
# How long before the previous hourly run was created a run may have finished and still be
# read for flaky tests: it may have finished while that run started, and so not be in its
# window.
CI_EVIDENCE_MARGIN = timedelta(minutes=10)
# The most issues autopilot opened that a sweep reads at once: the open ones, and those
# updated within `CI_LOOK_BACK`.
ISSUES_LIMIT = 1000
# An issue that autopilot opened for a Dependabot advisory: at the start of its text, the
# advisory's id and the numbers of the alerts the issue covers.
DEPENDABOT_PREFIX = "<!-- nexkit:dependabot "
DEPENDABOT = re.compile(r"\A<!-- nexkit:dependabot (GHSA[a-z0-9-]+) ([0-9,]+) -->")
# A part of a split of such an issue: on the line after its part marker, so that it stays in
# scope without a milestone, as the issue does. No text of an agent comes before it.
DEPENDABOT_PART_PREFIX = "<!-- nexkit:dependabot-part "
DEPENDABOT_PART = re.compile(
    r"\A<!-- nexkit:part \d+ -->\n<!-- nexkit:dependabot-part (GHSA[a-z0-9-]+) -->"
)
GHSA_ID = re.compile(r"GHSA(?:-[a-z0-9]{4}){3}")
# The most issues for advisories that a sweep opens, so that the first sweep on a repository
# with old alerts stays short: the next sweeps open the rest.
DEPENDABOT_NEW_ISSUES = 5
# What marks the comment on a closed issue whose advisory still has open alerts, and how long
# after it closed that comment waits: an alert closes some time after the fix merges.
DEPENDABOT_STILL_OPEN = "<!-- nexkit:dependabot-open -->"
DEPENDABOT_SETTLE = timedelta(days=1)
# Why a sweep could not read alerts stays on the default branch's tip, where `nexkit status`
# and `nexkit doctor` read it: only the sweep's token can tell, and it holds nothing else.
DEPENDABOT_CONTEXT = "nexkit/dependabot"
NO_ALERTS_PERMISSION = "The App may not read alerts: grant it Dependabot alerts: read"
ALERTS_TURNED_OFF = "Dependabot alerts are turned off for this repository"
FAILED = {"failure", "timed_out"}
# Events whose runs test a pull request rather than the branch they name.
PULL_REQUEST_EVENTS = {"pull_request", "pull_request_target"}
# Outcomes after which a run already started the next one by itself.
# A round NexKit started, or a merge, stopped because someone without write access edited a
# vouched issue. A new vouch starts it again.
UNTRUSTED_ROUND = "agent_untrusted"
UNTRUSTED_MERGE = "merge_untrusted"
CHAINED = {"auto_fix", "conflict_fix", "retry", "branch_updated", "head_moved", "superseded"}
# The outcome of a run that stopped on a transient error and whose command runs again after
# the next wait of `retry.wait_minutes`: paused until then, with a resume record, as at a
# usage limit (see `maintain.resume_paused`).
RETRY_WAITING = "retry_waiting"
# The outcome of a round whose checks fail as the default branch does while a bug issue
# for that failure is open: no fix round starts until the default branch passes again.
CI_WAITING = "ci_waiting"
# The outcome of a round whose issue a label holds (see `held`): its `held_back` says what
# it did not start, "fix", "merge" or "conflicts", which a sweep starts once no label holds
# the issue.
HELD = "held"
# The outcome of a round whose merge waits because an issue above its part is being planned
# again or revised, or has a writer's change that no plan holds yet (see `split_above`). A sweep
# tries the merge again once nothing above moves.
SPLIT_WAITING = "split_waiting"
# The `mergeable_state` of a pull request that GitHub would merge: a check that it does not
# require may fail (`unstable`), or hooks may run (`has_hooks`).
MERGEABLE_STATES = ("clean", "unstable", "has_hooks")


def takes(cfg):
    return bool(cfg.get("autopilot", {}).get("enabled"))


def sweeps(cfg):
    """Whether NexKit sweeps at all: for autopilot, or to start the conflict rounds of
    `conflicts.auto_resolve` (see `maintain.resolve_conflicts`)."""
    return takes(cfg) or bool(cfg.get("conflicts", {}).get("auto_resolve"))


def request(gh, workflow, ref, closed=None, after=None, sent_as=dispatches.SWEEP):
    """Start a sweep. `closed` is the issue whose closing started it, for the log; every
    sweep says when a milestone is done (see `done`). `after` is a workflow run that the
    sweep waits for to end first. `sent_as` names its kind for `dispatches.send`."""
    note = str(closed) if closed else AFTER_RUN.format(after) if after else ""
    dispatches.send(gh, workflow, ref, {**SWEEP, "note": note}, sent_as)


def request_step(gh, workflow, ref, number, note="", auto=AUTO):
    """Send a `step` dispatch for issue `number`, with `note` (a writer's approval, see
    `route.APPROVAL`) and the `auto` input. Returns the id of the run it starts, or None
    when GitHub does not say."""
    inputs = {**STEP_INPUTS, "number": str(number), "note": note, "auto": auto}
    return dispatches.send(gh, workflow, ref, inputs, dispatches.STEP)["run_id"]


def request_safely(
    gh, cfg, workflow, ref, closed=None, after=None, gate=takes, sent_as=dispatches.SWEEP
):
    """`request` for a run that must not fail because of it: errors become a line. Only
    when `gate(cfg)`: autopilot is on, or with `sweeps`, conflict rounds start by themselves
    too."""
    if not gate(cfg):
        return []
    try:
        request(gh, workflow, ref, closed, after, sent_as)
    except GitHubError as exc:
        return [f"Could not start an autopilot sweep: {exc}"]
    return ["Started an autopilot sweep."]


def after_run(gh, cfg, decision, outcome, workflow, ref):
    """Start a sweep after a run, unless it waits for a usage limit or to run again after a
    transient error, or it already started
    the next one itself and no finished run on the default branch `ref` needs a sweep. A
    merge closed the issue, which may empty the scope. With `conflicts.auto_resolve`, the
    sweep also starts the conflict rounds that were held back while a round ran."""
    if not sweeps(cfg) or outcome in ("paused", RETRY_WAITING):
        return []
    if outcome in CHAINED and not (takes(cfg) and ci_due(gh, cfg, ref)):
        return []
    closed = decision["issue"] if outcome in ("merged", "no_change", "already_on_base") else None
    return request_safely(gh, cfg, workflow, ref, closed, gate=sweeps)


def after_unreported(gh, cfg, workflow, ref, run_id):
    """Start a sweep at the end of a run whose `report` did not finish, for example
    because its runner was lost or the run was cancelled: the sweep waits for the run to
    end, then handles its comment that still says running, as for any run that ended
    without a report, and starts the conflict round held back while it ran."""
    return request_safely(
        gh, cfg, workflow, ref, after=run_id, gate=sweeps, sent_as=dispatches.FINISH_SWEEP
    )


def after_ci_run(gh, cfg, decision, workflow, ref):
    """Request a sweep after a run of another workflow finished, whatever its conclusion,
    when it is a run of a workflow that sweeps watch (`watched_workflows`) on the default
    branch `ref`. A workflow may open issues with the Actions token, which sends no
    `issues` event, so a run that passed needs a sweep too. The `nexkit-autopilot` group
    merges the requests that wait. A run whose event never came is noticed at the end of
    the next NexKit run (`after_run`)."""
    name = decision.get("workflow")
    if name not in watched_workflows(cfg):
        return [f"`{name}` is in neither merge.after_workflows nor autopilot.watch_workflows."]
    try:
        run = gh.workflow_run(int(decision["run"]))
        if run.get("head_branch") != ref or not on_default_branch(gh, run):
            return [f"The run of `{name}` did not test `{ref}`."]
    except (GitHubError, KeyError, TypeError, ValueError) as exc:
        return [f"Could not read the run of `{name}`: {exc}"]
    return request_safely(gh, cfg, workflow, ref)


# -- scope -------------------------------------------------------------------------


def milestones(gh):
    """The open milestones in the order autopilot takes them: by due date, then the
    oldest."""
    found = list(gh.milestones())
    found.sort(key=lambda m: (m.get("due_on") is None, m.get("due_on") or "", m["number"]))
    return found


def current_milestone(gh):
    """The earliest open milestone that has issues, in the order of `milestones`. Empty
    milestones are skipped; one whose issues are all closed stays current until a person
    closes it, so autopilot never moves on to the next milestone by itself."""
    found = [
        m for m in milestones(gh) if (m.get("open_issues") or 0) + (m.get("closed_issues") or 0)
    ]
    return found[0] if found else None


def locate(gh, cfg):
    """The scope's name for people and its milestone. `every` is the `null` scope, which
    holds every open issue of this repository, with `milestones` for its order. Without an
    open milestone, the milestone scope holds nothing but the issues for advisories, which
    have no milestone: with `dependabot`, they are in scope anyway."""
    alerts = bool(cfg["autopilot"]["dependabot"])
    return {
        **_located(gh, cfg),
        "dependabot": alerts,
        "repository": gh.repository,
        "priority": list(cfg["autopilot"]["priority"]),
    }


def _located(gh, cfg):
    if cfg["autopilot"]["scope"] is None:
        return {
            "name": "every open issue",
            "every": True,
            "milestone": None,
            "milestones": milestones(gh),
        }
    milestone = current_milestone(gh)
    if not milestone:
        return {"name": "no open milestone", "every": False, "milestone": None}
    return {
        "name": f"milestone {milestone['title']}",
        "every": False,
        "milestone": milestone["number"],
        "milestones": [milestone],
    }


def scope(gh, cfg):
    """`locate` with the open issues in scope, in order: those with a label of
    `autopilot.priority` first, in its order, by the highest such label each has; then,
    with `null`, the issues of each open milestone in the order of `milestones`, then the
    others; each group oldest first. With the milestone scope, an issue with a label of
    `autopilot.priority` is in scope wherever it is."""
    where = locate(gh, cfg)
    if where["every"]:
        items = gh.scoped_issues()
    elif where["milestone"] is not None:
        items = gh.scoped_issues(milestone=where["milestone"])
    else:
        items = []
    issues = [i for i in items if "pull_request" not in i]
    if not where["every"]:
        known = {issue["number"] for issue in issues}
        # GitHub finds labels whatever their case; NexKit compares them exactly.
        extra = [
            item
            for label in where["priority"]
            for item in gh.labeled_issues(label)
            if _labeled(item, label)
        ]
        if where["dependabot"]:
            extra += [issue for issue in nexkit_issues(gh, "open") if advisory_work(issue)]
        for issue in extra:
            if "pull_request" not in issue and issue["number"] not in known:
                known.add(issue["number"])
                issues.append(issue)
    # An issue whose milestone is closed goes with those without one.
    order = {m["number"]: index for index, m in enumerate(where.get("milestones") or [])}
    issues.sort(
        key=lambda i: (
            priority_rank(where["priority"], i),
            order.get((i.get("milestone") or {}).get("number"), len(order)),
            i["number"],
        )
    )
    return {**where, "issues": issues}


# The labels of the issues NexKit opens: for a CI failure on the default branch, for a
# Dependabot advisory, and for a failure of flaky runs. `autopilot.priority` lists them by
# default, so these issues go first, in this order.
CI_LABEL, DEPENDABOT_LABEL, FLAKY_LABEL = "nexkit:ci", "nexkit:dependabot", "nexkit:flaky"
OWN_LABELS = (CI_LABEL, DEPENDABOT_LABEL, FLAKY_LABEL)


def own_label(issue):
    """The label of an issue that NexKit opened for a CI failure, an advisory or flaky
    runs, by its marker, or None. Its marker, not the label, makes NexKit trust it."""
    if ci_workflow(issue) is not None:
        return CI_LABEL
    if dependabot_advisory(issue) is not None:
        return DEPENDABOT_LABEL
    return FLAKY_LABEL if flaky_workflow(issue) is not None else None


def labels_of(issue):
    """The names of an issue's labels, with the label its marker gives it (`own_label`),
    which a sweep adds when the issue lacks it."""
    names = {item.get("name") for item in issue.get("labels") or [] if item.get("name")}
    own = own_label(issue)
    return names | {own} if own else names


def priority_rank(priority, issue):
    """Where an issue goes in `autopilot.priority`, `priority`: the place of its highest
    label there, or after every listed label."""
    names = labels_of(issue)
    return next((index for index, label in enumerate(priority) if label in names), len(priority))


def taken(gh, cfg, issue):
    """Whether autopilot works on an issue: in scope, from someone it trusts."""
    return in_scope(locate(gh, cfg), issue) and trusted(gh, issue, cfg)


def in_scope(where, issue):
    """Whether an issue, open or closed, belongs to the scope. With `null` every issue of
    this repository does; a blocker can be in another repository. The issues for advisories
    and their parts, and those with a label of `autopilot.priority`, are in every scope."""
    url = issue.get("repository_url")
    here = not url or url.lower().endswith(f"/repos/{where['repository']}".lower())
    if where["every"]:
        return here
    if where["dependabot"] and here and advisory_work(issue):
        return True
    if here and labels_of(issue) & set(where.get("priority") or ()):
        return True
    milestone = issue.get("milestone") or {}
    return where["milestone"] is not None and milestone.get("number") == where["milestone"]


def author(issue):
    return (issue.get("user") or {}).get("login") or ""


def trusted(gh, issue, cfg=None):
    return distrust(gh, issue, cfg) is None


def distrust(gh, issue, cfg=None, level=0):
    """Why autopilot leaves an issue alone, or None. It skips a person's approval of the
    plan, so issue text drives an implement session. It takes issues opened by someone with
    write access, since only they and other writers can edit them, the issues NexKit opened
    as its App, those a trusted workflow opened as the App or the Actions bot, and any other
    that a writer vouched for. `level` counts the parents that `_trusted_part` walked up."""
    problem = _source_problem(gh, issue, cfg, level)
    return problem and _vouch_problem(gh, issue, problem)


def vouch(gh, issue):
    """The latest `/nexkit trust` comment on an issue by someone who can write now, or None.
    The comment itself is the record: only its author and writers can change it, and no
    workflow can post it as a person, so what the Actions bot or text inside another
    comment says counts for nothing."""
    for comment in reversed(gh.comments(issue["number"])):
        user = comment.get("user") or {}
        login = user.get("login") or ""
        if not login or user.get("type") == "Bot" or by_bot(comment):
            continue
        if parse_command(comment.get("body")) == (TRUST, "") and gh.can_write(login):
            return comment
    return None


def split_parts(gh, subs, numbers):
    """(parts, problem) of a `/nexkit split` that names `numbers`, as issue numbers, among the
    sub-issues `subs` of an issue: the numbers as strings, in the order named. With no numbers
    it takes every sub-issue of this repository. The problem, which quotes nothing of the
    comment, says why nothing counts: no sub-issues, a number that is not one of them (another
    repository's sub-issue is not), or more than `MAX_PARTS`."""
    held = {sub["number"] for sub in subs if in_repository(gh, sub)}
    if not held:
        return [], "the issue has no sub-issues in this repository"
    named = list(numbers) or sorted(held)
    missing = [number for number in named if number not in held]
    if missing:
        listed = ", ".join(f"#{number}" for number in missing)
        if len(missing) == 1:
            return [], f"{listed} is not a sub-issue of this issue in this repository"
        return [], f"{listed} are not sub-issues of this issue in this repository"
    if len(named) > MAX_PARTS:
        return [], f"it names {len(named)} parts, and a split holds at most {MAX_PARTS}"
    return [str(number) for number in named], ""


def stated_split(gh, number, subs):
    """(parts, problem) of the split that a writer stated on issue `number` with `/nexkit
    split`, whose sub-issues are `subs`: the latest such comment by someone who can write now,
    filtered as `vouch` does, and read again at each part's end. The comment itself is the
    record, and only the issue numbers on the command's own line are read from it, never the
    lines below it. With no such comment it gives ([], ""); a
    latest comment that is not valid gives ([], problem), and an earlier one never takes its
    place, so a wrong statement only keeps the parent open."""
    for comment in reversed(gh.comments(number)):
        user = comment.get("user") or {}
        login = user.get("login") or ""
        if not login or user.get("type") == "Bot" or by_bot(comment):
            continue
        command, line, _ = comment_command_line(comment.get("body"))
        if command != SPLIT or not gh.can_write(login):
            continue
        numbers, problem = split_numbers(line)
        if problem:
            return [], problem
        return split_parts(gh, subs, numbers)
    return [], ""


def _vouch_problem(gh, issue, problem):
    """`problem`, why autopilot leaves an issue alone, without a writer's vouch; with one,
    who changed the issue's title or text since who may not, or None. What the writer read
    is what they vouched for, so an earlier edit counts for nothing, and only writers and
    NexKit's App may change it after: a bot here is any workflow of the repository."""
    comment = vouch(gh, issue)
    return _edit_since(gh, issue, comment) if comment else problem


def edited_after_vouch(gh, issue):
    """Who changed an issue after a writer vouched for it who may not, or None, also without
    a vouch. A sweep decides only when a command starts, and the author of a vouched issue
    can still edit it, so what acts on its text later asks again: a round started by NexKit
    just after it read the text (`context.gather`), and a merge."""
    comment = vouch(gh, issue)
    return _edit_since(gh, issue, comment) if comment else None


def _vouched_again(gh, issue, comment):
    """Whether a writer vouched for `issue` after the comment of the round that stopped."""
    latest = vouch(gh, issue)
    return latest is not None and latest["id"] > comment["id"]


def _edit_since(gh, issue, comment):
    """Who changed the issue since the vouch `comment` who may not, or None."""
    since = parse_iso(comment.get("created_at"))
    writer = comment["user"]["login"]
    for login, at in gh.issue_edits(issue["number"], stamp=issue.get("updated_at")):
        edited = parse_iso(at)
        if edited is not None and since is not None and edited < since:
            continue
        if is_bot(login) or (login and gh.can_write(login)):
            continue
        who = f"@{login}" if login else "someone GitHub cannot name"
        return f"{who} edited it without write access after @{writer} vouched for it"
    return None


def _source_problem(gh, issue, cfg, level):
    """Why who opened an issue does not make autopilot take it, or None."""
    login = author(issue)
    if is_bot(login) and (own_label(issue) or _trusted_part(gh, issue, cfg, level)):
        return None
    if is_bot(login) or login == ACTIONS_BOT:
        return workflow_problem(gh, issue, cfg)
    return None if login and gh.can_write(login) else _no_writer(login)


def _no_writer(login):
    return f"opened by @{login or 'an unknown user'}, who cannot write to the repository"


def workflow_problem(gh, issue, cfg):
    """Why an issue that a bot opened is not one that autopilot.trusted_workflows vouches
    for, or None. Its marker names the run that opened it; GitHub's record of that run
    proves the claim, and `github-actions[bot]` alone proves nothing, since any workflow of
    the repository, also on a pull request's branch, can write as it."""
    listed = cfg["autopilot"]["trusted_workflows"] if cfg else []
    if not listed:
        return _no_writer(author(issue))
    match = WORKFLOW_ISSUE.match(issue.get("body") or "")
    if not match:
        return f"opened by @{author(issue)}, without the marker of a trusted workflow"
    name, run_id = match.group(1), int(match.group(2))
    if name not in listed:
        return f"its marker names `{name}`, which autopilot.trusted_workflows does not list"
    try:
        run = gh.workflow_run(run_id)
    except GitHubError as exc:
        if exc.status != 404:
            raise
        return f"its marker names run {run_id}, which does not exist"
    return _run_problem(gh, cfg, issue, name, run) or _edit_problem(gh, issue)


def _run_problem(gh, cfg, issue, name, run):
    """Why the run `run` did not open this issue as a trusted workflow, or None."""
    number = run.get("id")
    found = posixpath.basename(str(run.get("path") or "").split("@")[0])
    if found != name:
        return f"its marker names `{name}`, but run {number} is a run of `{found}`"
    branch = gh.default_branch()
    if run.get("head_branch") != branch or not on_default_branch(gh, run):
        return f"run {number} of `{name}` did not run on `{branch}`"
    event = run.get("event")
    if event not in WORKFLOW_EVENTS:
        return f"run {number} of `{name}` was started by `{event}`"
    actor = (run.get("triggering_actor") or run.get("actor") or {}).get("login") or ""
    if event == "workflow_dispatch" and not _may_dispatch(gh, cfg, actor, name):
        return f"run {number} of `{name}` was started by @{actor or 'an unknown user'}"
    started, opened = parse_iso(run.get("created_at")), parse_iso(issue.get("created_at"))
    ended = parse_iso(run.get("updated_at")) if run.get("status") == "completed" else None
    if not started or not opened or opened < started or (ended and opened > ended):
        return f"run {number} of `{name}` was not running when this issue was opened"
    return None


def _may_dispatch(gh, cfg, actor, name):
    """Whether a dispatch by `actor` can start a run whose issue autopilot takes: a writer's,
    or NexKit's own of a workflow in `merge.after_workflows`."""
    if is_bot(actor):
        return name in after_workflow_names(cfg)
    return bool(actor) and gh.can_write(actor)


def _edit_problem(gh, issue):
    """Who changed the issue who may not, or None. A bot is the workflow that opened it, or
    another of the repository's workflows, which nothing tells apart."""
    for login in gh.issue_editors(issue["number"], stamp=issue.get("updated_at")):
        bot = is_bot(login) or login == ACTIONS_BOT
        if not bot and not (login and gh.can_write(login)):
            who = f"@{login}" if login else "someone GitHub cannot name"
            return f"{who} edited it without write access to the repository"
    return None


def _trusted_part(gh, issue, cfg=None, level=0):
    """A part that autopilot created: it starts with the part marker, and the issue it
    names is its parent, which autopilot takes itself. So a part inherits a writer's vouch
    for its parent, and loses it with its parent."""
    match = PART.match(issue.get("body") or "")
    if not match or level > 5:
        return False
    parent = gh.parent_issue(issue["number"])
    if not parent or parent["number"] != int(match.group(1)) or not in_repository(gh, parent):
        return False
    return distrust(gh, parent, cfg, level + 1) is None


def part_of_parent(gh, issue, parent):
    """Whether the sub-issue `issue` of `parent` is a part of it whose round reads it: one
    that NexKit's App opened, which as a part of a split names `parent` in its marker, or
    one that someone who can write opened, such as a part a person split by hand. Text that
    only claims to be a part counts for nothing."""
    match = PART.match(issue.get("body") or "")
    if is_bot(author(issue)):
        return not match or int(match.group(1)) == parent["number"]
    login = author(issue)
    return bool(login) and gh.can_write(login)


def _part_of(issue, number):
    """Whether autopilot created `issue` as a part of the issue `number`."""
    match = PART.match(issue.get("body") or "")
    return bool(match) and int(match.group(1)) == number and is_bot(author(issue))


def filed_split(gh, number):
    """Whether any sub-issue of `number` in this repository is one of autopilot's parts, open or
    closed. It tells a split that autopilot filed from one made by hand with `/nexkit split`."""
    return any(in_repository(gh, sub) and _part_of(sub, number) for sub in gh.sub_issues(number))


def in_repository(gh, issue):
    """Whether an issue from the sub-issues API belongs to this repository: a parent can be
    in another repository of the same owner, with a number that means another issue here."""
    url = issue.get("repository_url")
    return not url or url.lower().endswith(f"/repos/{gh.repository}".lower())


def lineage(gh, issue):
    """The issues above an issue in this repository, nearest first: its parent, the
    parent's parent, and so on."""
    found, seen, number = [], {issue["number"]}, issue["number"]
    for _ in range(LINEAGE):
        parent = gh.parent_issue(number)
        if not parent or not in_repository(gh, parent) or parent["number"] in seen:
            break
        found.append(parent)
        seen.add(parent["number"])
        number = parent["number"]
    return found


def prerequisites(gh, issue, numbers, exclude=()):
    """(kept, left): the open issues of this repository among `numbers` that the work of `issue`
    may wait for, at most 10, in order, and a log line for each number left out. Never `issue`,
    an issue above it (`lineage`), anything in `exclude`, a pull request, a closed issue, one in
    another repository (`in_repository`), or one blocked by `issue` or an issue above it, which
    would make them wait for each other. A 404 leaves a number out, and any other GitHubError is
    raised, so that a transient error never lets work start too early. `numbers` come from an
    agent: they are untrusted, and the lines print only integers."""
    if not numbers:
        return [], []
    number = issue["number"]
    related = {number, *(above["number"] for above in lineage(gh, issue))}
    kept, left = [], []

    def leave(found, why):
        left.append(f"Left out #{found} as a prerequisite of #{number}: {why}.")

    for found in dict.fromkeys(numbers):
        if not isinstance(found, int) or isinstance(found, bool) or found < 1:
            continue
        if found in related:
            leave(found, "it is the issue itself or an issue above it")
            continue
        if found in exclude:
            leave(found, "it is a part of the same split")
            continue
        try:
            other = gh.issue(found)
        except GitHubError as exc:
            if exc.status != 404:
                raise
            leave(found, "it does not exist")
            continue
        if other.get("pull_request") is not None:
            leave(found, "it is a pull request")
        elif other.get("state") != "open":
            leave(found, "it is closed")
        elif not in_repository(gh, other):
            leave(found, "it is in another repository")
        elif len(kept) >= MAX_PREREQUISITES:
            leave(found, f"the work waits for at most {MAX_PREREQUISITES} issues")
        elif any(blocker["number"] in related for blocker in gh.blocked_by(found)):
            leave(found, "it waits for the issue or one above it, so they would wait in a circle")
        else:
            kept.append(found)
    return kept, left


def mark_prerequisites(gh, issue, numbers):
    """Mark `issue` *blocked by* each open issue among `numbers` that `prerequisites` keeps and
    that does not block it yet, and print a line for each number left out. Returns the numbers
    kept. Raises GitHubError."""
    kept, left = prerequisites(gh, issue, numbers)
    for line in left:
        print(line)
    marked = {blocker["number"] for blocker in gh.blocked_by(issue["number"])}
    for number in kept:
        if number not in marked:
            gh.add_blocked_by(issue["number"], gh.issue(number)["id"])
    return kept


def answer_waits(items):
    """The numbers of the open issues, in order and each once, that the recommended options of
    the stored questions `items` wait for (`state.waiting_options`). Empty when any question
    recommends an option that only a new plan carries out or that only closes the issue: that
    answer is not the same round again, and waits for no issue. Only numbers: `mark_prerequisites`
    checks them against GitHub."""
    found = questions(items)
    if any(replans_issue(item) or closes_issue(item) for item in found):
        return []
    numbers = []
    for item in found:
        recommended = recommended_option(item)
        for waiting in waiting_options(item):
            if waiting["option"] == recommended and waiting["issue"] not in numbers:
                numbers.append(waiting["issue"])
    return numbers


def depth(issue, above):
    """How many levels of parts an issue is below the issue first split, given its
    `lineage`: 0 for an issue that is not a part that autopilot created."""
    level, child = 0, issue
    for parent in above:
        if not _part_of(child, parent["number"]):
            break
        level, child = level + 1, parent
    return level


def part_end(issue):
    """How a closed sub-issue ended, as the engine's `partEnded` takes it: None while it is open,
    `dropped` when GitHub closed it with a reason other than completed, else `accepted`."""
    if issue.get("state") != "closed":
        return None
    return "dropped" if issue.get("state_reason") not in (None, "completed") else "accepted"


def _bare(title):
    return (title or "").strip().rstrip(string.punctuation + string.whitespace).casefold()


def repeated_titles(issue, parts):
    """The titles of parts that are the issue's own title or start with it, ignoring case,
    spaces and trailing punctuation. A part is titled by its own behaviour."""
    own = _bare(issue.get("title"))
    if not own:
        return []
    return [part.get("title") or "" for part in parts if _bare(part.get("title")).startswith(own)]


def waits_for(gh, issue, where=None):
    """(why an issue is not ready yet, whether a person must act), or None: open issues
    that block it on GitHub. The order of sub-issues does not count; a part that needs
    another says so with a *blocked by* relationship. Autopilot works on the blockers in
    its scope by itself; one outside it waits for a person."""
    # By number: GitHub's REST and GraphQL list them in different orders.
    blockers = sorted(
        (b for b in gh.blocked_by(issue["number"]) if b.get("state") == "open"),
        key=lambda b: b["number"],
    )
    if not blockers:
        return None
    reason = "waits for " + ", ".join(f"#{b['number']}" for b in blockers)
    outside = [b for b in blockers if where is not None and not in_scope(where, b)]
    if outside:
        listed = ", ".join(f"#{b['number']}" for b in outside)
        it, verb = ("it", "is") if len(outside) == 1 else ("them", "are")
        why = f"it {reason}, and {listed} {verb} outside autopilot's scope, where it does no work"
        do = f"finish {listed}, bring {it} into the scope, or remove the *blocked by* mark"
        return person(do, why), True
    return reason, False


def _labeled(issue, label):
    return any(item.get("name") == label for item in issue.get("labels") or [])


def wave(cfg, issue):
    """(the issue's wave, the label that sets it): the highest `wave` of its labels in
    `autopilot.labels`, or (0, None) when none sets one."""
    found = [
        (does["wave"], name)
        for name, does in autopilot_labels(cfg).items()
        if "wave" in does and _labeled(issue, name)
    ]
    return max(found, default=(0, None))


def hold_label(cfg, issue):
    """The label of `autopilot.labels` that holds the issue, or None."""
    return next(
        (
            name
            for name, does in autopilot_labels(cfg).items()
            if does.get("hold") and _labeled(issue, name)
        ),
        None,
    )


def held(gh, cfg, number):
    """The label that holds issue `number` back, when autopilot takes it, so that its
    sweeps start what was held back once the label is removed; otherwise None."""
    if not takes(cfg) or not any(d.get("hold") for d in autopilot_labels(cfg).values()):
        return None
    issue = gh.issue(number)
    label = hold_label(cfg, issue)
    return label if label and taken(gh, cfg, issue) else None


def held_reason(label):
    return f"on hold (`{label}`): autopilot starts nothing for it until the label is removed"


def _no_milestone(level, label):
    return person(
        f"give it a milestone, or take the label `{label}` off",
        f"it runs in wave {level} of its milestone (`{label}`), but has no milestone",
    )


def _ancestors(gh, number):
    """The issues above `number` in its sub-issues, nearest first. A part has the labels of
    the issue it came from, and that issue stays open until the part closes."""
    found = []
    parent = gh.parent_issue(number)
    while parent and parent["number"] not in found:
        found.append(parent["number"])
        parent = gh.parent_issue(parent["number"])
    return found


def _needing(gh, numbers):
    """The open issues that wait for `numbers` through *blocked by* marks, at any depth."""
    found, todo = set(), list(numbers)
    while todo:
        for issue in gh.blocking(todo.pop()):
            if issue.get("state") == "open" and issue["number"] not in found:
                found.add(issue["number"])
                todo.append(issue["number"])
    return found


def waited_waves(gh, cfg, issue):
    """What an issue of a wave above 0 waits for, or None when it has no wave: `(level,
    label, numbers)`. `numbers` is None when it has no milestone, and otherwise the numbers
    of the open issues of a lower wave in its milestone that it waits for, read now, so an
    issue opened later and the parts of a split count without a mark; issues of its own
    wave run beside it. So that nothing waits in a circle, it does not wait for an issue
    above it, or for one that a person marked as needing it or an issue above it."""
    level, label = wave(cfg, issue)
    if not level:
        return None
    milestone = (issue.get("milestone") or {}).get("number")
    if milestone is None:
        return level, label, None
    number = issue["number"]
    lower = [
        other
        for other in gh.scoped_issues(milestone=milestone)
        if "pull_request" not in other and other["number"] != number and wave(cfg, other)[0] < level
    ]
    if not lower:
        return level, label, []
    above = _ancestors(gh, number)
    # So that nothing waits in a circle, no issue waits for a lower wave that waits, through
    # *blocked by* marks, for it, an issue above it, or any issue of its wave or a higher
    # one in its milestone, which itself waits for that lower wave.
    level_up = [
        other["number"]
        for other in gh.scoped_issues(milestone=milestone)
        if "pull_request" not in other and wave(cfg, other)[0] >= level
    ]
    exempt = {*above, *_needing(gh, [number, *above, *level_up])}
    return level, label, [other["number"] for other in lower if other["number"] not in exempt]


def lower_waves(gh, cfg, issue):
    """(why an issue of a wave above 0 is not ready yet, whether a person must act), or
    None, from `waited_waves`."""
    found = waited_waves(gh, cfg, issue)
    if found is None:
        return None
    level, label, numbers = found
    if numbers is None:
        return _no_milestone(level, label), True
    if not numbers:
        return None
    listed = ", ".join(f"#{number}" for number in numbers)
    return f"it is in wave {level} (`{label}`), so it waits for {listed} of lower waves", False


def left_out(gh, cfg):
    """Steps for the open issues with a wave that have no milestone and that the milestone
    scope does not reach, so `nexkit status` can say why nothing happens."""
    if cfg["autopilot"]["scope"] is None:
        return []
    where, found = locate(gh, cfg), {}
    for name, does in autopilot_labels(cfg).items():
        if not does.get("wave"):
            continue
        for issue in gh.labeled_without_milestone(name):
            if not in_scope(where, issue):
                found.setdefault(issue["number"], issue)
    steps = []
    for issue in sorted(found.values(), key=lambda i: i["number"]):
        reason = _no_milestone(*wave(cfg, issue))
        steps.append(_step(issue, "waits", reason, person=False))
    return steps


# -- the record of what autopilot started -------------------------------------------


def find_record(comments):
    """(comment, record) for autopilot's record comment on an issue, or (None, {})."""
    for comment in reversed(comments):
        if bot_record(comment):
            match = RECORD_PATTERN.search(comment.get("body") or "")
            if match:
                return comment, json.loads(base64.b64decode(match.group(1)))
    return None, {}


def record_marker(record):
    data = base64.b64encode(json.dumps(record, sort_keys=True).encode()).decode()
    return f"{RECORD_PREFIX}{data} -->"


def basis(issue_comments, pull_comments=()):
    """The state a command starts from: the latest NexKit run comment on the issue and on
    its pull request. A run that starts posts a new one, so a command that autopilot
    started is not started again until it ran."""
    latest = [
        max((c["id"] for c, _ in run_comments(found)), default=0)
        for found in (issue_comments, pull_comments)
    ]
    return latest


def _commented_after(comments, since):
    """Collaborators' comments after the comment `since`, such as the latest plan or the
    run comment of a round, other than commands: changes that the plan or the round did
    not hold."""
    at = next(i for i, c in enumerate(comments) if c["id"] == since["id"])
    return [
        c
        for c in comments[at + 1 :]
        if c.get("author_association") in TRUSTED_ASSOCIATIONS
        and not by_bot(c)
        and parse_command(c.get("body"))[0] is None
    ]


def issue_url(gh, number):
    """The link to issue `number` on this GitHub server."""
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    return f"{server}/{gh.repository}/issues/{number}"


def _counts(gh, login):
    """Whether a change by `login` counts as a person's: they can write now, and are neither
    NexKit's App nor another bot."""
    return bool(login) and not is_bot(login) and not login.endswith("[bot]") and gh.can_write(login)


def issue_changes(gh, number, after=None):
    """The changes to issue `number`'s title or text that count, oldest first, as dicts
    {name, at, login, what, before, after}. `what` is "text" or "title", `before` and `after`
    are the texts around the change, and None for a text GitHub did not give. A text change is
    named `edit-<Unix seconds of its time>`, a title change by its issue event, as
    `issue-event-<id>`. A change counts when its editor can write now and is no bot (the App
    included), and it changes more than whitespace, Markdown formatting and checkbox states
    (`state.formatting_only`): a change whose text is unknown counts, as a gap in an edit
    history does (`state.record_editors`). With `after`, a time, only changes at or after it
    count: one in the second that a comment was posted in is not told apart from one just after
    it, and a change that plans again once too often costs less than one that is missed."""
    limit = parse_iso(after) if after else None
    found = []
    revisions = gh.issue_revisions(number)
    for (_, before, _), (login, text, at) in zip(revisions, revisions[1:], strict=False):
        when = parse_iso(at)
        if when is None or (limit and when < limit) or not _counts(gh, login):
            continue
        if before is not None and text is not None and formatting_only(before, text):
            continue
        name = f"edit-{int(when.timestamp())}"
        found.append(
            {
                "name": name,
                "at": at,
                "login": login,
                "what": "text",
                "before": before,
                "after": text,
            }
        )
    for event in gh.issue_events(number):
        if event.get("event") != "renamed":
            continue
        login = (event.get("actor") or {}).get("login") or ""
        at, rename = event.get("created_at"), event.get("rename") or {}
        when, old, new = parse_iso(at), rename.get("from"), rename.get("to")
        if when is None or (limit and when < limit) or not _counts(gh, login):
            continue
        if not isinstance(event.get("id"), int) or event["id"] <= 0:
            continue
        if isinstance(old, str) and isinstance(new, str) and formatting_only(old, new):
            continue
        name = f"issue-event-{event['id']}"
        found.append(
            {"name": name, "at": at, "login": login, "what": "title", "before": old, "after": new}
        )
    return sorted(found, key=lambda change: (parse_iso(change["at"]), change["name"]))


def comment_changes(gh, comments, after=None):
    """The edits that count of the comments `comments` of an issue, oldest first, as dicts
    {name, at, login, what, comment, url, before, after}. `what` is "comment", `comment` the
    comment's id, and `before` and `after` the texts around the edit, None for one that GitHub
    did not give. An edit is named `comment-edit-<Unix seconds of its time>`. It counts as a new
    comment when the comment's author made it, who can write now and is no bot (`_counts`),
    beyond whitespace, Markdown formatting and checkbox states (`state.formatting_only`), on a
    comment of a collaborator that is no bot's and no `/nexkit` command, before or after the
    edit. With `after`, a time, only edits at or after it count, and only of comments posted
    then or before: one posted later is taken as a comment, with the text it has now. A comment
    whose whole edit history GitHub does not give is skipped, since without it no one can tell
    who edited it; one revision with no text counts as a gap does (`issue_changes`). It reads a
    history only for a comment that changed after `after`, which its `updated_at` shows."""
    limit = parse_iso(after) if after else None
    found = {}
    for comment in comments:
        author = (comment.get("user") or {}).get("login") or ""
        if (
            by_bot(comment)
            or (comment.get("user") or {}).get("type") == "Bot"
            or not author
            or comment.get("author_association") not in TRUSTED_ASSOCIATIONS
            or not comment.get("updated_at")
            or comment["updated_at"] == comment.get("created_at")
        ):
            continue
        if limit:
            changed, posted = parse_iso(comment["updated_at"]), parse_iso(comment.get("created_at"))
            if changed is None or changed < limit or (posted is not None and posted > limit):
                continue
        revisions = gh.comment_revisions(comment)
        if revisions is None:
            print(
                f"::warning::The edit history of comment {comment['id']} is incomplete, "
                "so its edits count for nothing."
            )
            continue
        for (_, before, _), (login, text, at) in zip(revisions, revisions[1:], strict=False):
            when = parse_iso(at)
            if when is None or (limit and when < limit) or login != author:
                continue
            if not _counts(gh, login):
                continue
            if before is not None and text is not None and formatting_only(before, text):
                continue
            if any(parse_command(known)[0] for known in (before, text) if known is not None):
                continue
            name = f"comment-edit-{int(when.timestamp())}"
            found[name] = {
                "name": name,
                "at": at,
                "login": login,
                "what": "comment",
                "comment": comment["id"],
                "url": comment.get("html_url") or "",
                "before": before,
                "after": text,
            }
    return sorted(found.values(), key=lambda change: (parse_iso(change["at"]), change["name"]))


def part_changes(gh, number, comments, after=None, since_id=None):
    """The changes that a revised split made to issue `number`, a part, which count: one for each
    comment of `comments` that is the App's own record (`state.part_change_record`) of a part that
    a writer's change of its parent led to, oldest first, as dicts {name, at, login, what, issue,
    parent, cause, chain, url, comment, fields, before, after}. `what` is "part", `login` the
    writer whose change of the parent `parent` it was, `cause` the link to that change or "",
    `issue` the part `number`, `chain` the changes above `parent`, top first, as {issue, link}
    pairs (empty at the first level, `state.part_change_marker`), `url` the link to the comment,
    `comment` its id, `fields` what the App rewrote ("title", "text"), and `before` and `after`
    the part's text around the App's rewrite, None for one that GitHub did not give. A change is
    named `part-change-<comment id>`. It counts when `number` is a part that autopilot filed of
    `parent` and the writer can write now and is no bot (`_counts`), as for any writer's change.
    With `since_id`, only a comment with a higher id counts, as `_commented_after` reads comments
    after one, and with `after`, a time, only a comment posted then or later."""
    limit = parse_iso(after) if after else None
    found = []
    issue = None
    for comment in comments:
        record = part_change_record(comment)
        when = parse_iso(comment.get("created_at"))
        if record is None or when is None or (limit and when < limit):
            continue
        if since_id is not None and comment["id"] <= since_id:
            continue
        if not _counts(gh, record["writer"]):
            continue
        issue = issue or gh.issue(number)
        if not _part_of(issue, record["parent"]):
            continue
        before = text = None
        if "text" in record["what"]:
            before, text = _rewrite_texts(gh.issue_revisions(number), when)
        found.append(
            {
                "name": f"part-change-{comment['id']}",
                "at": comment["created_at"],
                "login": record["writer"],
                "what": "part",
                "issue": number,
                "parent": record["parent"],
                "cause": record["cause"],
                "chain": [dict(step) for step in record.get("chain", [])],
                "url": comment.get("html_url") or "",
                "comment": comment["id"],
                "fields": record["what"],
                "before": before,
                "after": text,
            }
        )
    return sorted(found, key=lambda change: (parse_iso(change["at"]), change["name"]))


def _rewrite_texts(revisions, when):
    """(before, after) of the App's newest revision of an issue's text at or before the time
    `when`, from `revisions`, (login, text, time) oldest first, or (None, None) when there is
    none or one has no text."""
    for at in range(len(revisions) - 1, 0, -1):
        login, text, edited = revisions[at]
        stamp = parse_iso(edited)
        if is_bot(login) and stamp is not None and stamp <= when:
            before = revisions[at - 1][1]
            return (before, text) if before is not None and text is not None else (None, None)
    return None, None


def changed_after(gh, number, comments, since):
    """The changes that count (`issue_changes`, `comment_changes`, `part_changes`) after the
    comment `since`: those of issue `number`'s title or text, which it reads only when GitHub
    lists an edit by a person after the comment (`edited_after`), edits of the comments
    `comments`, and a revised split's rewrite of the part `number`, oldest first."""
    after = since.get("created_at")
    found = [
        *edited_after(gh, number, since),
        *comment_changes(gh, comments, after),
        *part_changes(gh, number, comments, None if "id" in since else after, since.get("id")),
    ]
    return sorted(found, key=lambda change: (parse_iso(change["at"]), change["name"]))


def _plan_shaped(comment):
    """Whether `comment` has the shape of a plan comment of the App, judged by its author and
    its first line alone: it reads no marker, so a changed comment is judged the same."""
    return by_bot(comment) and (comment.get("body") or "").startswith(PLAN_MARKER)


def writer_plan_edit(gh, comment):
    """The change that writers made to the plan comment `comment` of the App, as a dict
    {name, at, login, what, before, after, comment}, or None when it is not one that a re-plan
    may follow. `what` is "plan", `before` is the text the App wrote, `after` the text now, and
    `at` and `login` belong to the newest revision of someone else that changed more than
    checkbox states. The name is `plan-edit-<Unix seconds of that time>`.

    It is one only when GitHub's whole edit history shows it: everyone who changed the comment
    beyond its checkboxes can write now and is no bot (`_counts`); no revision lacks its text;
    the first revision is the App's; every revision before the first change of someone else is
    the App's, and the last revision is the comment's text now. The App's text is the revision
    just before that first change, and it is used as prompt text only: no marker is read from
    the comment or from any revision of it, so the edited comment stays no record of NexKit's
    (`state.bot_record`)."""
    editors = changed_by(comment)
    if not editors or not all(_counts(gh, login) for login in editors):
        return None
    revisions = gh.comment_revisions(comment)
    if not revisions or any(text is None for _, text, _ in revisions):
        return None
    if not is_bot(revisions[0][0]) or revisions[-1][1] is None:
        return None
    if unticked(revisions[-1][1]) != unticked(comment.get("body") or ""):
        return None
    first = next(
        (
            at
            for at in range(1, len(revisions))
            if not is_bot(revisions[at][0])
            and unticked(revisions[at][1]) != unticked(revisions[at - 1][1])
        ),
        None,
    )
    if first is None or any(not is_bot(login) for login, _, _ in revisions[:first]):
        return None
    newest = max(
        at
        for at in range(first, len(revisions))
        if not is_bot(revisions[at][0])
        and unticked(revisions[at][1]) != unticked(revisions[at - 1][1])
    )
    login, _, at = revisions[newest]
    when = parse_iso(at)
    if when is None:
        return None
    return {
        "name": f"plan-edit-{int(when.timestamp())}",
        "at": at,
        "login": login,
        "what": "plan",
        "before": revisions[first - 1][1],
        "after": comment.get("body") or "",
        "comment": comment,
    }


def plan_edit(gh, comments):
    """The change that writers made to the newest plan comment of the App among `comments`
    (`writer_plan_edit`), or None: when that comment is whole as the App wrote it, when
    someone who cannot write or a bot changed it, when its edit history is incomplete, or when
    the plan continues in more comments, which only the comment's own record, never read here,
    tells apart from a plan of one. Only the newest counts: a newer plan replaces an edited
    one."""
    plans = [c for c in comments if _plan_shaped(c)]
    newest = max(plans, key=lambda c: c["id"], default=None)
    if newest is None or not changed_by(newest) or _continued(comments, newest):
        return None
    return writer_plan_edit(gh, newest)


def pull_plan_edit(gh, comments, pull):
    """The change that writers made to the newest plan comment (`plan_edit`) while the pull
    request `pull` is open, or None: when there is none, or when it was made before the pull
    request opened. Such an edit stays one for a person: a `/nexkit go` after it implemented the
    older plan, and the state that `go` stored never takes it. It is None too when GitHub gives
    no time for the edit or the pull request, or one that cannot be read."""
    edit = plan_edit(gh, comments)
    if edit is None:
        return None
    opened = parse_iso((gh.pull(pull) or {}).get("created_at"))
    at = parse_iso(edit["at"])
    return edit if opened and at and at >= opened else None


def _continued(comments, plan):
    """Whether the plan comment `plan` continues in more comments among `comments`, as the
    records of their parts name it."""
    for comment in comments:
        part = _plan_part(comment)
        if part and part[0].get("plan") == plan["id"]:
            return True
    return False


def replaced_plan_edits(gh, comments, pull=None):
    """The ids of the plan comments of the App among `comments` that a writer changed
    (`writer_plan_edit`), so that `changed_comment` leaves them out: without `pull`, any of them,
    since the issue is planned again from the newest, and with it only those that a newer whole
    plan replaced."""
    found = [c for c in comments if _plan_shaped(c) and changed_by(c)]
    newest = latest_plan(comments) if pull else None
    if pull and not newest:
        return set()
    return {
        c["id"]
        for c in found
        if (not pull or c["id"] < newest["id"])
        and not _continued(comments, c)
        and writer_plan_edit(gh, c) is not None
    }


def edited_after(gh, number, since):
    """The changes to issue `number`'s title or text that count (`issue_changes`) after the
    comment `since`, oldest first. It reads the texts only when GitHub lists an edit by a
    person after the comment, which `issue_edits` shows without them."""
    at = parse_iso(since.get("created_at"))
    for login, edited in gh.issue_edits(number):
        when = parse_iso(edited)
        if when is None or (login and not is_bot(login) and (at is None or when > at)):
            return issue_changes(gh, number, since.get("created_at"))
    return []


# -- one issue -------------------------------------------------------------------


def _step(issue, state, reason="", **fields):
    """One issue's step. A step that waits waits for a person, unless `person` is False:
    for another issue, or for a place within `max_parallel`."""
    if state == "waits":
        fields.setdefault("person", True)
    if state == "start" and not str(reason or "").strip():
        # The run's comment says why it started: the reason is what it shows.
        raise ValueError("A start step needs a reason")
    return {
        "number": issue["number"],
        "title": issue.get("title", ""),
        "state": state,
        "reason": reason,
        **fields,
    }


def _lost(gh, cfg, record, now):
    """Whether a command that autopilot started, which has posted no run comment since,
    never ran: its workflow run, which the dispatch named, ended, as when `route` refused
    it or a newer run in its concurrency group replaced it in the queue; or, when that run
    cannot be read, it started more than `autopilot.lost_after_minutes` ago. A record with no
    link, because its dispatch failed or GitHub gave none, is such a command. A run that is
    queued or running is on its way."""
    at = parse_iso(record.get("at"))
    if at is None:
        return False
    status = _run_status(gh, record.get("url"))
    if status == "completed":
        return True
    wait = timedelta(minutes=cfg["autopilot"]["lost_after_minutes"])
    return status is None and now - at > wait


def _run_status(gh, url):
    """The status of the workflow run at `url`, such as `queued` or `completed`, or None
    when there is no such run or it cannot be read."""
    match = RUN_ID.search(url or "")
    if not match:
        return None
    try:
        return gh.workflow_run(int(match.group(1))).get("status")
    except GitHubError:
        return None


def answers(cfg, items):
    """[{question, answer}] when `autopilot.answer` is "recommended" and every question
    has a recommended option, otherwise None."""
    if cfg["autopilot"]["answer"] != "recommended":
        return None
    found = questions(items)
    if not found or not all(item["recommended"] for item in found):
        return None
    return [{"question": item["question"], "answer": item["recommended"]} for item in found]


# The note on the fix round that follows a revised plan after a round ran out of time.
REPLANNED_NOTE = (
    "The last round did not finish within its time limit, and the plan was revised since. "
    "Follow the revised plan."
)
# Outcomes of runs that changed nothing about an issue: they only ran a command once more,
# found nothing to merge, or ended without a report.
UNCHANGED = {"retry", RETRY_WAITING, "lost", *NOTHING_DONE}
# What every comment that mentions the people in `notify` says before its reason.
NEEDED = "a person is needed: "
# A mention of `notify` starts with the people it mentions, then `NEEDED`: only there, so
# agent text in a plan or answers comment does not pass for one.
MENTION_START = re.compile(r"(?:@\S+ )+" + re.escape(NEEDED))


CHANGED_ENTRY = f"{NEEDS_A_PERSON}#a-comment-of-nexkit-was-changed-by-someone-else"


def person(do, why):
    """Why a person is needed, as a mention and `nexkit status` say it: what to do, then
    why NexKit does not do it itself, each in plain words."""
    do, why = do.strip(), why.strip()
    do = do if textutil.ends_in_block(do) else do.rstrip(".")
    why = why if textutil.ends_in_block(why) else why.rstrip(".")
    return textutil.followed(do, f"{why[:1].upper()}{why[1:]}")


# The latest round of a pull request that is open again found it merged or closed by a
# person when it was to merge it (`pull_closed`).
PULL_CLOSED = "pull_closed"
REOPENED = (
    "push a new commit to the pull request's branch, even an empty one, then comment "
    "`/nexkit review` on it",
    "it was closed when its round was to merge it, and reopening it starts nothing by itself",
)


def quoted(text, indent=0):
    """Text that an agent, GitHub or a person wrote, for a reason, shown whole in a code
    span or a fenced block, where it can mention nobody and close no comment (see
    `textutil.shown`). A block ends the sentence that holds it: close that sentence with
    `textutil.ended` or `textutil.followed`. `indent` is for a block in a list item."""
    return textutil.shown(text, indent)


def logged(text):
    """Text that an agent, GitHub or a person wrote, whole on one line for a log line or a
    `::warning::` print, which a workflow command may not start on a second line. A marker
    opening shows as `‹!--`."""
    return textutil.MARKER_OPENING.sub("‹!--", " ".join(str(text or "").split()))


# What ends the wait of an issue that autopilot leaves alone.
TRUST_DO = f"read the issue, and comment `/nexkit {TRUST}` on it if you trust it"
UNTRUSTED_REASON = person(
    TRUST_DO,
    "someone without write access edited it after a writer vouched for it, so NexKit does "
    "not act on its text",
)
# What ends the wait of an issue or pull request with a comment of the App that someone else
# changed (see `changed_comment`). Without an open NexKit pull request, a writer's `/nexkit plan`
# or `/nexkit go` sets the comment aside.
CHANGED_DO = (
    "read the comment, then carry the issue on with `/nexkit plan` or `/nexkit go` on it, which "
    "set the comment aside, or delete the comment to hand the issue back to autopilot "
    f"({CHANGED_ENTRY})"
)
# With an open NexKit pull request, whose number `{pull}` stands for, no command sets the
# comment aside, so only deleting it ends the wait.
CHANGED_PULL_DO = (
    "read the comment, then delete it, since no command sets a changed comment aside while "
    f"NexKit pull request #{{pull}} is open ({CHANGED_ENTRY})"
)
REPEATED = person(
    "answer the questions in a comment, with what is new in them rather than the same option",
    "the round after autopilot's answers asked again, and nobody commented since",
)
# The same for a run that continues another and has no record of what it started (`next`): the
# stored state still holds that run as not started, and `route` refuses its command until the
# state lets it go, which only these steps do.
UNSTARTED_DO = (
    "read the workflow run in the Actions tab for why, delete the `### NexKit state` comment "
    "of the issue, then post the command once more"
)
UNSTARTED_PULL_DO = (
    "read the workflow run in the Actions tab for why, push a commit to pull request "
    "#{pull}'s branch, then comment `/nexkit review`"
)
# After an outage the engine moved the item to `failed`, which takes `plan`, and with a change
# `fix` and `review`, but never `go` (`engine/events.py`).
OUTAGE_DO = (
    "check githubstatus.com for an outage of GitHub Actions, and the dispatched runs for "
    "why they did not run or report, then, once Actions works again, comment `/nexkit plan` "
    "on the issue, which plans it again"
)
OUTAGE_PULL_DO = (
    "check githubstatus.com for an outage of GitHub Actions, and the dispatched runs for "
    "why they did not run or report, then, once Actions works again, comment "
    "`/nexkit fix <instructions>` or `/nexkit review` on pull request #{pull}"
)
# A start that `route` refused twice is no outage: waiting does not change its refusal. The
# item is `failed` all the same, so the steps are the same ones, worded from the refusal.
REFUSED_START_DO = (
    "read the refusal, then comment `/nexkit plan` on the issue, which plans it again"
)
REFUSED_START_PULL_DO = (
    "read the refusal, then comment `/nexkit fix <instructions>` or `/nexkit review` on "
    "pull request #{pull}"
)
SPLIT_DO = (
    "split the issue by hand into parts that each fit one session, with the `request` skill, "
    "then comment `/nexkit split` on it, or make it smaller and comment the change on it"
)
TIMED_OUT_DO = (
    "read the plan, the run log and the result files for why the round did not finish, then "
    "comment `/nexkit plan <the cause, with the evidence, and the smallest change that "
    "removes it>`"
)
CLOSE_UNFOUNDED = person(
    "answer the questions: an answer that is the option to close the issue closes it as not "
    "planned",
    "the agent recommends closing the issue, and NexKit closes it by itself only when that "
    "is a round's one recommendation, with its finding that no change is needed",
)
REPLAN_IN_PULL_DO = "answer with `/nexkit plan <answers>` on the issue to plan it anew"
REPLAN_IN_PULL = person(
    REPLAN_IN_PULL_DO,
    "the round recommends changing the issue's scope, which only a new plan carries out, and "
    "a new plan would leave the open pull request behind",
)
# The note before the answers on the plan that autopilot starts after a blocked round
# recommended an option that only a new plan carries out.
REPLAN_NOTE = (
    "The last `/nexkit go` stopped as blocked, and its recommended answer below changes this "
    "issue's scope, which another `/nexkit go` cannot do. Plan the issue again to carry it "
    "out. When the answer splits the issue or needs other work first, return `too_large` "
    "with parts in `split`: the other work first, then the rest of this issue, each titled "
    "by its own behaviour, with `depends_on` naming the parts it needs."
)
QUESTIONS_REASON = person(
    "answer the plan's questions with `/nexkit plan <answers>`",
    "the plan asks for decisions that are the owner's to make",
)


def failed_reason(command):
    """Why an issue waits after its `/nexkit <command>` failed, when the run said no more. The
    engine leaves an issue whose `/nexkit go` failed `failed`, which refuses another `/nexkit go`
    until `/nexkit plan` plans the issue again."""
    again = "comment `/nexkit plan`" if command == "go" else "post it again"
    return person(
        f"read the run's comment and log for why `/nexkit {command}` failed, then {again}",
        f"the last `/nexkit {command}` failed",
    )


def protected_reason(paths):
    """Why an issue waits when its change needs protected paths, which only a person
    changes. Once the person made it, `/nexkit plan` plans what is left."""
    # The paths come from an agent: quoted, so they mention nobody and fake no marker.
    listed = ", ".join(textutil.inline(path) for path in paths[:5])
    more = f" and {len(paths) - 5} more" if len(paths) > 5 else ""
    return person(
        f"make the change in the protected paths ({listed}{more}) by hand, as the plan says, then "
        "comment `/nexkit plan` to plan what is left",
        "only a person changes protected paths",
    )


def _by_person(comment):
    return comment.get("author_association") in TRUSTED_ASSOCIATIONS and not by_bot(comment)


def asked_again(target_comments, other_comments=()):
    """Whether the latest run on a target, the issue or the pull request a command ran on,
    is the first run after autopilot answered there, with no comment by a person since that
    answer on the issue or its pull request. Its questions then follow from autopilot's own
    answers: another answer would only change the wording of the note, so a person decides.
    After answers that only a new plan carries out, the plan they started does not count:
    the `/nexkit go` of that plan is the round they started.
    """
    found = [(comment["id"], run) for comment, run in run_comments(target_comments)]
    if not found:
        return False
    latest = found[-1][0]
    answered = [c for c in target_comments if answers_text(c) is not None and c["id"] < latest]
    if not answered:
        return False
    since = answered[-1]["id"]
    replan = bool((answers_record(answered[-1]) or {}).get("replan"))
    between = [run for at, run in found if since < at < latest]
    if any(not _unchanged(run, replan) for run in between):
        return False
    return not any(_by_person(c) and c["id"] > since for c in [*target_comments, *other_comments])


def _unchanged(run, replan):
    """Whether a run between autopilot's answers and the round they started changed
    nothing about the issue: after answers that only a new plan carries out, that plan
    is part of the round they started."""
    if run.get("outcome") in UNCHANGED:
        return True
    return replan and run.get("command") == "plan" and run.get("outcome") == "planned"


def replans(run):
    """Whether a blocked round recommends an option that only a new plan carries out, such
    as splitting the issue, doing other work first or widening it."""
    return any(item.get("replans") for item in questions(run.get("questions")))


def answer_note(found):
    lines = ["Answers for the owner, each the option NexKit recommended:"]
    for number, item in enumerate(found, 1):
        lines.append(f"{number}. {item['question']} Answer: {item['answer']}")
    return "\n".join(lines)


def split_refused(gh, issue, most_depth):
    """Why autopilot does not ask for a split after an agent of this issue ran out of time,
    although the issue itself did not ask before, or None. A part inherits the time-outs of
    the issues above it: once one of them asked, a part that runs out of time again waits
    for a person, however deep it is. A part at level `most_depth` (`autopilot.max_depth`) is
    not split at all."""
    above = lineage(gh, issue)
    for parent in above:
        if find_record(gh.comments(parent["number"]))[1].get("split_asked"):
            number = parent["number"]
            why = f"a part of a split ran out of time again, after #{number} asked for a split"
            return person(TIMED_OUT_DO, why)
    if depth(issue, above) >= most_depth:
        return person(TIMED_OUT_DO, DEPTH_REASON.format(depth=most_depth))
    return None


def _later(text, since):
    """Whether the time `text` is known and after `since`."""
    at = parse_iso(text)
    return at is not None and since is not None and at > since


def engine_round(run):
    """Whether the engine decides what follows the `/nexkit go` whose marker is `run` on a
    pull request's round, as `_pull_step` asks: one that stopped as blocked with questions or
    with protected paths its change needs. The sweep of an issue sends every blocked
    `/nexkit go` to the engine (`_assess`)."""
    blocked = run.get("outcome") == "agent_blocked"
    return blocked and bool(run.get("questions") or protected_of(run))


def _meaningful(rounds):
    """(comment, round) for the latest round that says something about the pull request:
    a round that found nothing to merge does not."""
    for comment, run in reversed(rounds):
        if run.get("outcome") not in NOTHING_DONE:
            return comment, run
    return rounds[-1] if rounds else (None, None)


def _ended(gh, run):
    """Whether the workflow run of a run comment that still says running has ended, so its
    report never wrote the outcome."""
    match = RUN_ID.search(run.get("url") or "")
    if not match:
        return False
    try:
        return gh.workflow_run(int(match.group(1))).get("status") == "completed"
    except GitHubError:
        return False


def _automatic(run):
    """Whether NexKit started a run by itself: a command autopilot started, or an automatic
    round. A person's command may carry a note that a new start would not have."""
    return bool(run.get("autopilot")) or bool(run_kinds(run) & {"auto", "autopilot"})


def _auto_input(run):
    """The `auto` input that starts a run's kind of automatic round again, from its
    trigger, or "" for a command that autopilot started."""
    kinds = run_kinds(run)
    retry = run.get("retry")
    if "conflicts" in kinds:
        found = ["conflicts"]
    elif "auto" in kinds:
        found = ["true"]
    elif not retry:
        return ""
    else:
        found = []
    found += [AUTO] if AUTO in kinds or not found else []
    # A run again after a transient error keeps its number, so it gets only the waits left.
    found += [retry_kind(retry if type(retry) is int else 1)] if retry else []
    return ",".join(found)


def _not_resumed(comment, run, now):
    """Why a run paused at the usage limit waits for a person, or None while NexKit
    resumes it by itself."""
    if retry_waits(run):
        return _retry_overdue(run, now)
    do = "post the command again once the usage limit has reset"
    if not isinstance(run.get("resume"), dict):
        return run.get("attention") or person(
            do, "the agent hit its usage limit, and NexKit does not resume this run"
        )
    at = parse_iso(comment.get("created_at"))
    if at and now - at > PAUSE_WINDOW:
        return person(do, "it paused at the usage limit longer ago than NexKit resumes runs")
    return None


def in_pull_request(run):
    """Whether an issue's run carries on in its pull request: it continued there, or it
    paused, at the usage limit or to run again after a transient error, at the pull
    request's review, whose round holds the record that resumes it."""
    if run.get("status") == CONTINUED:
        return True
    return run.get("status") == PAUSED and not isinstance(run.get("resume"), dict)


def retry_waits(run):
    """What a run that waits to run its command again after a transient error says, or ""
    for any other run (see `RETRY_WAITING`)."""
    resume = run.get("resume")
    if run.get("status") != PAUSED or not isinstance(resume, dict) or not resume.get("retry"):
        return ""
    command = f"`/nexkit {resume.get('command') or run.get('command') or 'review'}`"
    return f"{command} runs again after {shown(resume.get('at'))}, after a transient error"


def _retry_overdue(run, now):
    """Why a run that waits to run its command again after a transient error waits for a
    person, or None while its time has not long passed: the run that waits for it, or the
    hourly schedule, starts it (see `maintain.resume_paused`)."""
    resume = run["resume"]
    at = parse_iso(resume.get("at"))
    if at is None or now - at <= LOST:
        return None
    command = f"`/nexkit {resume.get('command') or run.get('command') or 'review'}`"
    return person(
        f"post {command} again, and check that NexKit's workflow has its `schedule` trigger",
        f"it was to run again after a transient error at {shown(resume.get('at'))}, and no run "
        "started it",
    )


def _tries(record):
    """How many times autopilot started the command of `record` again after it did not
    run. Records from before NexKit counted them hold `retried`."""
    tries = record.get("tries")
    if isinstance(tries, int) and not isinstance(tries, bool):
        return tries
    return 1 if record.get("retried") else 0


def _again(
    gh, cfg, issue, record, now, what, fields, extra=None, person=False, write=False, limit=None
):
    """The step for a command whose run GitHub never started, or that ended without a
    report (`what` says which): start it again, as `fields` says, `AGAIN[n]` after the
    last start, for its n-th time; wait meanwhile, with the run on its way as far as
    `max_parallel` goes; and once the tries are used up, wait for a person. `record` is
    autopilot's record of the last start of the same command, or {} when there is none. A
    start that `record` names `once` was the one more start of a round that started the
    next by itself, which waits for a person when it does not run either. With `person`,
    the command is a person's, which waits for them. The engine decides each of these
    (`host.lost_again`) on the item's stored state, which counts the losses, and with `write`,
    which only the step run of the item's group passes, stores its answer. `record` only says
    whether the start may run once more. With `limit`, the time a GitHub rate limit that stopped
    the run's report resets, the engine waits for it and counts no loss (`host.lost_again`)."""
    from .host import Refused, lost_again, refused_reason

    try:
        return lost_again(
            gh, cfg, issue, record, now, what, fields, extra, person, write=write, limit=limit
        )
    except Refused as exc:
        return _step(issue, "waits", refused_reason(exc), **(extra or {}))


def _resume_overdue(cfg, run, now):
    """The time a paused command was due, when it is more than `maintain.OVERDUE` ago and the
    run still shows it paused, so that no waiting run carries it: a live one resumes it within
    its poll. None for any other run, and for a repository whose settings leave the resume to
    the hourly schedule (`usage_limit.wait_minutes` 0 with no `retry.wait_minutes`, or
    `usage_limit.resume` off for a pause that is no retry)."""
    # `maintain` imports this module.
    from .maintain import OVERDUE, is_retry, longest_reach, waited_for

    resume = run.get("resume")
    if not cfg or run.get("status") != PAUSED or not isinstance(resume, dict):
        return None
    at = parse_iso(resume.get("at"))
    if at is None or not (cfg["usage_limit"]["resume"] or is_retry(run)):
        return None
    if not longest_reach(cfg) or not waited_for(cfg, run, at, now):
        return None
    return at if now - at > OVERDUE else None


def _stalled(gh, issue, comment, run, record, start, target, now, cfg=None, write=False):
    """The step for a run whose comment says it is running, paused or continued, when that
    no longer carries the issue on, or None. A run that ended without a report starts
    again when NexKit started it by itself (see `_reportless`); a continued run whose new
    run has not started after `autopilot.lost_after_minutes` starts once more (see
    `_handed_on`); anything else waits for a person."""
    status = run.get("status")
    if status == PAUSED:
        reason = _not_resumed(comment, run, now)
        if reason:
            return _step(issue, "waits", reason)
        at = _resume_overdue(cfg, run, now)
        if at is None:
            return None
        command = (run.get("resume") or {}).get("command") or run.get("command") or "review"
        due = (
            f"`/nexkit {command}` was due at {at:%H:%M} UTC and no run has resumed it, so the "
            "sweep starts the run that waits for paused commands"
        )
        return _step(issue, "active", due, resume_overdue=True)
    if status == CONTINUED:
        what = "the run that continues it"
        pull = target if target != issue["number"] else None
        return _handed_on(gh, issue, comment, run, start, now, cfg, what, write, pull)
    if status != RUNNING or not _ended(gh, run):
        return None
    return _reportless(
        gh, cfg, issue, comment, run, record, start, target, now, stale=True, write=write
    )


# The jobs of a run whose agent session spends agent time.
AGENT_JOBS = {"agent", "review"}
# The artifact, and the folder `report` writes it from, that holds the reset of a GitHub
# rate limit that stopped `report`.
RATE_LIMIT = "nexkit-rate-limit"
# The record in it: {"reset": "<ISO time>" | null}.
RATE_LIMIT_FILE = "limit.json"
# The latest reset a record may give, after its artifact was created: GitHub's primary
# limit resets each hour, and a record is outside data.
RATE_LIMIT_CAP = timedelta(minutes=65)
# The largest artifact zip, and the largest record in it, that a sweep reads.
RATE_LIMIT_SIZE = 64_000
RATE_LIMIT_RECORD_SIZE = 4096


def record_rate_limit(error, root="."):
    """Write the record of a GitHub rate limit that stopped `report` (a `GitHubError` with
    `rate_limited`): its reset, or null when GitHub's answer gave none. The job's next step
    uploads it as the artifact `RATE_LIMIT`, which `_rate_limit` reads. Prints nothing."""
    folder = Path(root) / RATE_LIMIT
    folder.mkdir(parents=True, exist_ok=True)
    reset = iso(error.reset) if error.reset else None
    (folder / RATE_LIMIT_FILE).write_text(json.dumps({"reset": reset}) + "\n")


def waits_in_job(reset, now):
    """Whether a job waits for a GitHub rate limit that resets at `reset` (None when GitHub gave
    none): when it is known and at most `RATE_LIMIT_CAP` after `now`. Farther or unknown, a
    sweep pauses the run."""
    return reset is not None and reset - now <= RATE_LIMIT_CAP


def show_rate_limit(gh, decision, error, now=None):
    """Try once to show, on this run's comment, the ⏸️ line that the table of limits has for
    GitHub's API rate limit, while the job waits for it (`wait_for_rate_limit`). Only for a
    rate-limit `error` that the job waits for, and for a comment that still shows a running
    round without that line. The run's status stays running, so a sweep still finds the run
    when the wait fails. A write that GitHub refuses only prints a warning. See
    docs/usage-limits.md#what-the-comment-shows."""
    now = now or datetime.now(UTC)
    if not error.rate_limited or not waits_in_job(error.reset, now):
        return
    number = decision.get("pr") or decision.get("issue")
    command = COMMANDS.get(decision.get("action"))
    if not number or not command:
        return
    gh.waits = ()  # one try: the job fails into its wait whatever happens
    try:
        comments = gh.comments(number)
        comment_id, run = find_run(comments, run_url())
        if not comment_id or run.get("status") != RUNNING:
            return
        comment = next(c for c in comments if c["id"] == comment_id)
        if pauses.PAUSES["githubLimit"].opening in run_body(comments, comment):
            return
        note = " with the same note" if decision.get("note") else ""
        shown_command = f"`/nexkit {command}`{note}"
        line = pauses.paused_line("githubLimit", shown_command, iso(error.reset), True)
        edit_run(gh, number, comment, run, line, comments)
    except GitHubError as exc:
        print(
            f"warning: could not show GitHub's rate limit on the run's comment: {logged(str(exc))}",
            file=sys.stderr,
        )


def wait_for_rate_limit(root=".", now=datetime.now, sleep=time.sleep):
    """Wait for the reset that `record_rate_limit` wrote in this job, when it is known and at
    most `RATE_LIMIT_CAP` away. True when it waited. It always leaves the record: when `report`
    fails again after the wait, for any reason, the job still uploads the record of the first
    stop, so that a sweep waits for its reset (`_rate_limit`); a retry that is rate limited again
    writes its own. A missing or unreadable record, a null reset or one past the cap returns
    False. Makes no GitHub call: the job holds no token while it waits."""
    path = Path(root) / RATE_LIMIT / RATE_LIMIT_FILE
    try:
        with open(path, "rb") as handle:
            record = json.loads(handle.read(RATE_LIMIT_RECORD_SIZE + 1))
    except (ValueError, OSError):
        # UnicodeDecodeError and JSONDecodeError are ValueErrors.
        return False
    if not isinstance(record, dict) or not isinstance(record.get("reset"), str):
        return False
    reset = parse_iso(record["reset"])
    if reset is None:
        return False
    current = now(UTC)
    if not waits_in_job(reset, current):
        return False
    delay = (reset - current).total_seconds()
    text = (
        f"Waiting for GitHub's API rate limit to reset at {reset:%H:%M:%S} UTC, "
        "then reporting again."
    )
    print(text, flush=True)
    write_summary(f"### NexKit report: waiting\n\n{text}\n", Redactor())
    sleep(max(0, delay) + 1)
    return True


def _agent_ran(gh, run):
    """Whether the workflow run of a run comment ran its agent or review job to its end,
    so that a start again spends agent time. True when that cannot be read."""
    match = RUN_ID.search(run.get("url") or "")
    if not match:
        return True
    try:
        found = gh.workflow_run(int(match.group(1)))
        jobs = gh.attempt_jobs(int(match.group(1)), found.get("run_attempt") or 1)
    except GitHubError:
        return True
    return any(
        AGENT_JOBS & set(str(job.get("name") or "").split(" / "))
        and job.get("conclusion") == "success"
        for job in jobs
    )


def _rate_limit(gh, run):
    """(True, reset or None) when a GitHub rate limit stopped the `report` job of the
    workflow run of a run comment, from the record that job uploaded, else (False, None).
    For a sweep, which then waits for the reset instead of counting a lost run.

    The record is outside data, so it counts only from the run's latest attempt, when its
    `report` job failed and the artifact was created after that job started: every job that
    runs repository code or an agent, `agent`, the `verify` jobs and `review`, ends before
    `report` starts, since `report` needs them all. That code may still keep the job's
    credential for artifacts and upload a record later, so a record must buy no more than a
    bounded wait: its caller limits how often one command waits for it. A reset later than
    `RATE_LIMIT_CAP` after the artifact was created counts as that. Anything that cannot be
    read is no record, and the run is a lost run."""
    match = RUN_ID.search(run.get("url") or "")
    if not match:
        return False, None
    run_id = int(match.group(1))
    try:
        found = gh.workflow_run(run_id)
        jobs = gh.attempt_jobs(run_id, found.get("run_attempt") or 1)
        reports = [job for job in jobs if str(job.get("name") or "").split(" / ")[-1] == "report"]
        started = parse_iso(reports[0].get("started_at")) if len(reports) == 1 else None
        if started is None or reports[0].get("conclusion") != "failure":
            return False, None
        records = [
            (created, artifact)
            for artifact in gh.run_artifacts(run_id)
            if artifact.get("name") == RATE_LIMIT
            and not artifact.get("expired")
            and isinstance(artifact.get("size_in_bytes"), int)
            and artifact["size_in_bytes"] <= RATE_LIMIT_SIZE
            and (created := parse_iso(artifact.get("created_at"))) is not None
            and created >= started
        ]
        if not records:
            return False, None
        created, artifact = max(records, key=lambda pair: pair[0])
        data = gh.artifact_zip(artifact["id"], RATE_LIMIT_SIZE)
        if len(data) > RATE_LIMIT_SIZE:
            return False, None
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo(RATE_LIMIT_FILE)
            if info.file_size > RATE_LIMIT_RECORD_SIZE:
                return False, None
            record = json.loads(archive.read(info))
    except (GitHubError, KeyError, zipfile.BadZipFile, ValueError, OSError):
        # UnicodeDecodeError is a ValueError.
        return False, None
    if not isinstance(record, dict) or "reset" not in record:
        return False, None
    if record["reset"] is None:
        return True, None
    reset = parse_iso(record["reset"]) if isinstance(record["reset"], str) else None
    if reset is None:
        return False, None
    return True, min(reset, created + RATE_LIMIT_CAP)


def _limit_of(gh, cfg, issue, comment, run, target, now):
    """(the time a GitHub rate limit that stopped the report of `run` resets, whether the record
    gave it) or None: with
    `usage_limit.resume` off, with no valid record (`_rate_limit`), or when the command waited
    for a rate limit twice in a row already (`_limited_in_a_row`), the run is a lost run. A
    record with no reset gives the time `usage_limit.retry_minutes` from `now`."""
    if cfg is None or not cfg["usage_limit"]["resume"]:
        return None
    if _limited_in_a_row(gh, issue, target, comment, now) >= MAX_LIMITED:
        return None
    found, reset = _rate_limit(gh, run)
    if not found:
        return None
    if reset:
        return reset, True
    return pauses.unknown_reset(cfg, now), False


def _limited_in_a_row(gh, issue, target, comment, now):
    """How many runs in a row, the newest first, a GitHub rate limit stopped and NexKit paused or
    started again (`limited` in their run comments), among the run comments of the issue and its
    pull request `target`, other than `comment`, within `LOST`. It stops at the first run that
    was not so, and at one older than `LOST`. Only the App writes run comments, so repository
    code cannot raise or lower it."""
    numbers = {issue["number"], target}
    found = []
    for number in numbers:
        found += [
            ((at, other["id"]), run)
            for other, run in run_comments(gh.comments(number))
            if other["id"] != comment["id"]
            and (at := parse_iso(other.get("created_at"))) is not None
        ]
    count = 0
    # Comment ids only grow, so they order two comments that were created in the same second.
    for (at, _), run in sorted(found, key=lambda pair: pair[0], reverse=True):
        if not run.get("limited") or now - at > LOST:
            break
        count += 1
    return count


def _reportless(gh, cfg, issue, comment, run, record, start, target, now, stale=False, write=False):
    """The step for a run that ended without a report: it starts again when NexKit started
    it by itself, later each time (see `_again`), or once more only when its agent ran,
    since those starts count toward no budget; a person's command waits for them. Tries
    count from the last start of the same command within `LOST`, so an earlier outage
    leaves none behind. With `stale`, its comment still says running, and the step shows
    it as ended. Without, it shows so already, and a person's command gives None: what
    follows a failed run. A stale run that a GitHub rate limit stopped (`_limit_of`) is
    paused until the reset instead, as a person's command too, and counts as no lost run."""
    command = run.get("command") or ("fix" if run_action(run) == "fix" else "review")
    extra = {"stale": {"number": target, "comment": comment["id"]}} if stale else {}
    automatic = _automatic(run)
    at = parse_iso(record.get("at"))
    same = (record.get("command"), record.get("target")) == (command, target)
    record = record if same and at is not None and now - at <= LOST else {}
    fields = {**start, "target": target, "command": command}
    auto = _auto_input(run)
    if auto:
        # The same kind of round: one after failing checks merges the base branch first.
        fields["auto"] = auto
    found = _limit_of(gh, cfg, issue, comment, run, target, now) if stale else None
    if found:
        limit, known = found
        # A GitHub rate limit stopped its report: the engine waits for the reset, which counts
        # no lost try and no budget, so what ran before is of no matter.
        return _again(
            gh,
            cfg,
            issue,
            record,
            now,
            REPORTLESS,
            fields,
            {**extra, **({} if known else {"reset_unknown": True})},
            person=not automatic,
            write=write,
            limit=limit,
        )
    if automatic and _agent_ran(gh, run):
        record = {**record, "once": True}
    return _again(
        gh, cfg, issue, record, now, REPORTLESS, fields, extra, person=not automatic, write=write
    )


# What a paused run comment's `limited` holds when GitHub's rate limit stopped the command in
# `route`, before its round began (`maintain.limited_command`).
LIMITED_IN_ROUTE = "route"


def _handed_on(gh, issue, comment, run, start, now, cfg, what, write=False, pull=None):
    """The step for a run that handed the work on to a run it started, when that run has
    not started: a continued run, or a round that started the next one by itself. One
    that recorded what it started (`next`) starts it once more after
    `autopilot.lost_after_minutes`, and waits for a person when that one does not start
    either; without the record, it waits for a person after `LOST`, with the step that lets
    the stored run go, since nothing else does (`UNSTARTED_DO`, or `UNSTARTED_PULL_DO` with
    the number `pull` of the pull request that the round is in). None while the run may still
    be on its way."""
    at = parse_iso(comment.get("updated_at") or comment.get("created_at"))
    found = run.get("next") if isinstance(run.get("next"), dict) else None
    wait = timedelta(minutes=cfg["autopilot"]["lost_after_minutes"]) if cfg and found else LOST
    if at is None or now - at <= wait:
        return None
    do = UNSTARTED_PULL_DO.format(pull=pull) if pull else UNSTARTED_DO
    if run.get("limited") == LIMITED_IN_ROUTE:
        # The writer's command that a rate limit stopped in `route` starts once more, and only
        # once (`maintain.limited_command`): when that start never ran either, the writer is told
        # to comment it again, as the reply to a refused start says.
        from .host import UNREAD_DO, UNREAD_PULL_DO  # host imports this module

        why = (
            f"{pauses.PAUSES['githubLimit'].name} stopped the command again after NexKit "
            "started it once"
        )
        return _step(
            issue, "waits", person(UNREAD_PULL_DO.format(pull=pull) if pull else UNREAD_DO, why)
        )
    if not found:
        why = f"{what} did not start within six hours"
        return _step(issue, "waits", person(do, why))
    command = str(found.get("command") or "")
    number = str(found.get("number") or "")
    if not command or not number.isdigit():
        return _step(issue, "waits", person(do, f"{what} did not start"))
    auto = [kind for kind in str(found.get("auto") or "").split(",") if kind]
    auto += [AUTO] if AUTO not in auto else []
    fields = {
        **start,
        "command": command,
        "target": int(number),
        "note": str(found.get("note") or ""),
        "auto": ",".join(auto),
    }
    minutes = cfg["autopilot"]["lost_after_minutes"]
    reason = f"{what} did not start within {minutes} minutes"
    return _again(gh, cfg, issue, {"once": True}, now, reason, fields, write=write)


def settle_ended(gh, number, comment, run):
    """Show a run comment on `number` that still says running as ended without a report,
    when its workflow run has ended. Returns whether it did. Sweeps do this for the issues
    autopilot takes (see `_stalled`); conflict rounds without autopilot do it here, so the
    ended round's end is shown. The stored state still holds that round on its way until the
    sweep's lost-run detection stores its end, and a base-branch move waits for it."""
    if run.get("status") != RUNNING or not _ended(gh, run):
        return False
    settle(gh, {"stale": {"number": number, "comment": comment["id"]}})
    return True


def settle_earlier(gh, number, own_url):
    """Show each earlier round comment on pull request `number` that still says running, and
    whose workflow run has completed, as lost, and return how many. A pull request's runs take
    turns in one group, so when a later round reports, an earlier run that completed lost its
    report. The comment of the run at `own_url` is skipped. The settled round mentions no one
    and sets no status: the later run owns the current head."""
    settled = 0
    for comment, run in run_comments(gh.comments(number)):
        if "round" not in run or run.get("url") == own_url:
            continue
        if run.get("status") == RUNNING and _ended(gh, run):
            settle(gh, {"stale": {"number": number, "comment": comment["id"]}, "carried_on": True})
            settled += 1
    return settled


def settle(gh, step):
    """Show the run of a stale step as ended without a report, with its pending statuses
    as errors, so it no longer shows as running. A step that `carried_on` is the round that a
    later run of the pull request replaced: it shows as lost, mentions no one and sets no
    status, since the later run owns the head."""
    stale = step.get("stale")
    if not stale:
        return
    comments = gh.comments(stale["number"])
    for comment, run in run_comments(comments):
        if comment["id"] != stale["comment"] or run.get("status") != RUNNING:
            continue
        if step.get("carried_on"):
            run.update(status=FAILURE, outcome="lost")
            line = (
                "The run ended without a report, and a later run carried the pull request on. "
                "Its job log has what happened."
            )
            edit_run(gh, stale["number"], comment, run, line, comments)
            continue
        run.update(status=FAILURE, outcome="lost", attention=REPORTLESS)
        line = "The run ended without a report. Its job log has what happened."
        if step.get("limited"):
            # The record of a rate limit is not a loss: the command starts again at once.
            run["limited"] = True
            line = (
                f"{pauses.PAUSES['githubLimit'].opening}, and it has reset. NexKit starts the "
                "command again."
            )
        edit_run(gh, stale["number"], comment, run, line, comments)
        if run.get("head"):
            for context in STATUS_CONTEXTS:
                gh.set_status(
                    run["head"], context, "error", "The NexKit round did not finish", run.get("url")
                )


def pause_limited(gh, cfg, step, workflow, ref, now=None):
    """Show the run of a stale step that a GitHub rate limit stopped as paused until the reset,
    which `step["pause"]` holds as a resume record: the sweep of the waiting run, or the hourly
    one, starts the command then, as for any limit wait (`maintain.resume_one`). Its statuses
    stay pending. It counts as no lost run, and mentions no one. Starts the run that waits for
    the reset, however far away it is, unless `usage_limit.wait_minutes` is 0."""
    now = now or datetime.now(UTC)
    stale, pause = step["stale"], step["pause"]
    comments = gh.comments(stale["number"])
    for comment, run in run_comments(comments):
        if comment["id"] != stale["comment"] or run.get("status") != RUNNING:
            continue
        run.update(status=PAUSED, outcome="paused", limited=True, resume=pause)
        key = pauses.of_run(run)
        number = int(pause["number"])
        on = "" if number == stale["number"] else f" on #{number}"
        line = pauses.paused_line(
            key,
            f"`/nexkit {pause['command']}`{on}",
            pause["at"],
            not step.get("reset_unknown"),
        )
        edit_run(gh, stale["number"], comment, run, line, comments)
        if run.get("head"):
            for context in STATUS_CONTEXTS:
                gh.set_status(
                    run["head"],
                    context,
                    "pending",
                    pauses.status(key, pause["at"]),
                    run.get("url"),
                )
        break
    return wait_for_resume(gh, cfg, parse_iso(pause["at"]), now, workflow, ref)


def wait_for_resume(gh, cfg, at, now, workflow, ref):
    """Start the run that waits for paused commands when the resume at `at` falls within
    `PAUSE_WINDOW` of `now` and `usage_limit.wait_minutes` is not 0: the one rule of every pause
    that a GitHub rate limit causes (`pause_limited`, `maintain.limited_command`), so that the
    hourly schedule carries what it does not start. Returns a line for the log when GitHub
    refuses the dispatch, else None."""
    # `maintain` imports this module.
    from .maintain import reach, start_waiting

    if at and reach(cfg) and at <= now + PAUSE_WINDOW:
        try:
            start_waiting(gh, workflow, ref)
        except GitHubError as exc:
            return f"Could not start the run that waits for the reset: {exc}"
    return None


def _conflict_wait(gh, cfg, number, pull, details=None):
    """Why a pull request that conflicts with its base branch waits for a person, or None:
    without `conflicts.auto_resolve`, when the stored `rounds.conflicts` of issue `number`
    reached `conflicts.max_rounds`, or when that state cannot be read, since no round starts
    then. `details` is the pull request as already read, else it is read now."""
    from .host import Refused, stored  # host imports this module

    details = details if details is not None else gh.pull(pull)
    if details.get("mergeable") is not False:
        return None
    base = (details.get("base") or {}).get("ref") or "its base branch"
    do = f"comment `/nexkit fix` on pull request #{pull}, with any rule the conflict needs"
    if not cfg["conflicts"]["auto_resolve"]:
        why = "with `conflicts.auto_resolve` off, NexKit starts no round to resolve conflicts"
        return person(do, f"it conflicts with `{base}`, and {why}")
    try:
        doc = stored(gh, cfg, number)[1]
    except Refused:
        doc = None
    if doc is None:
        why = (
            f"it conflicts with `{base}`, and NexKit cannot read its stored state, "
            "so it starts no round"
        )
    elif int((doc.get("rounds") or {}).get("conflicts") or 0) >= cfg["conflicts"]["max_rounds"]:
        why = f"it conflicts with `{base}`, and its automatic conflict rounds are used up"
    else:
        return None
    return person(do, why)


# The event of a dispatch that no comment or review gave (`host._dispatch_id`).
DISPATCH_EVENT = re.compile(r"dispatch-(\d+)")
# The command that carries an item on after the agent run of a stage that never started.
UNRUN_COMMAND = {"plan": "plan", "implement": "go", "fix": "fix", "review": "review"}


def _dispatch_ended(gh, doc):
    """Whether the newest `dispatch-<run id>` event of the stored state `doc` names a workflow
    run that ended or that GitHub does not know, or the state holds none: a run that is queued
    or running may still carry the item's pending action out."""
    found = [m for m in map(DISPATCH_EVENT.fullmatch, map(str, doc.get("recentEvents") or [])) if m]
    if not found:
        return True
    try:
        return gh.workflow_run(int(found[-1].group(1))).get("status") in (None, "completed")
    except GitHubError:
        return True


def _unrun(gh, cfg, issue, pull, comments, rounds, start, now, standing, write=False):
    """The step for an item whose stored state holds an agent run that never started and that
    no run will carry out, or None: a pending `runAgent` with no `started` mark, whose state
    comment, which `comments` of the issue hold, has not changed for `autopilot.lost_after_minutes`,
    while the newest dispatch in the state names an ended run. The callers ask only when no round
    comment says running, no run is on its way and autopilot's own command is not in flight.
    The engine ends that run (`host.not_run`) and decides what follows: `merge` tries the
    merge again, while the pull request's head is still the action's version, and `/nexkit
    review` starts for one that moved; `round` starts the conflict round that it asks for; `ready`
    waits for the approval that the latest round names; `waits` waits for a person, with the
    action and the command that carries the item on, which `carry_out` writes on the latest
    round's comment (`unrun`) and mentions once. The step with a wait carries `stores`, so
    `writes` has the `step` run of the item's group store the answer even when `notify` is empty.
    With `write`, which only that run passes, the answer is stored; the sweep only previews it. An
    answer that the engine refuses waits for a person, alone. `rounds` are the (comment, run)
    pairs of the pull request's rounds, or of the issue's runs when it has no pull request.
    `standing()` gives the step that the callers would give without this check, as a preview:
    a stored run that waits for the sweep to start it, as the autopilot-approved implement run
    of a planned issue does, or for another issue or a place within `max_parallel`, is not lost."""
    from .host import Refused, not_run, refused_reason

    try:
        stored, doc = item_state.find(comments)
    except (item_state.Edited, item_state.StateError):
        return None
    pending = [a for a in (doc or {}).get("pending") or [] if _unstarted_run(a)]
    since = parse_iso((stored or {}).get("updated_at"))
    wait = timedelta(minutes=cfg["autopilot"]["lost_after_minutes"])
    if not pending or since is None or now - since <= wait or not _dispatch_ended(gh, doc):
        return None
    ahead = standing()
    if ahead["state"] in ("start", "split", "revise", "close", "merge") or (
        ahead["state"] == "waits" and not ahead["person"]
    ):
        # The sweep carries the stored run out itself, or waits for another issue or a place to
        # start it: it is not lost.
        return None
    try:
        found = not_run(gh, cfg, issue["number"], pull, write=write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull))
    if found is None:
        return None
    word, action, _ = found
    comment, run = _meaningful(rounds)
    details = gh.pull(pull) if pull else {}
    head = (details.get("head") or {}).get("sha")
    base = (details.get("base") or {}).get("ref") or ""
    done = f"The {action['stage']} run `{action['id']}` never started, so NexKit let it go"
    if word == "merge" and pull and comment is not None:
        if head != action.get("changeVersion"):
            return {
                **_moved_head(gh, cfg, issue, pull, head, "meanwhile", start, write),
                "stores": True,
            }
        reason = f"{done}, and tries the merge of pull request #{pull} again"
        return _step(issue, "merge", reason, round_comment=comment["id"], base=base)
    if word == "round" and pull:
        from .maintain import conflict_note  # maintain imports this module

        fields = {**start, "target": pull, "auto": "conflicts", "note": conflict_note(base)}
        reason = f"{done}, and pull request #{pull} gets the round that resolves its conflicts"
        return _step(issue, "start", reason, command="fix", **fields)
    if word != "waits" and pull:
        accept = person(
            f"approve pull request #{pull}, or comment `/nexkit review` on it",
            f"{done}, and the pull request waits for an accept",
        )
        conflict = _conflict_wait(gh, cfg, issue["number"], pull)
        reason = (run or {}).get("attention") or conflict
        return _step(issue, "waits", reason or accept, stores=True)
    stage = action["stage"]
    where = f"pull request #{pull}" if pull and stage in ("fix", "review") else "the issue"
    do = f"comment `/nexkit {UNRUN_COMMAND.get(stage, 'plan')}` on {where}"
    minutes = cfg["autopilot"]["lost_after_minutes"]
    why = (
        f"its {stage} run `{action['id']}` was stored more than {minutes} minutes ago and never "
        "started, and no run will carry it out"
    )
    fields = {"unrun": action["id"], "unrun_comment": comment["id"] if comment else None}
    return _step(issue, "waits", person(do, why), stores=True, **fields)


def _unstarted_run(action):
    """Whether `action` of a stored state is an agent run that has not started."""
    return action["kind"] == "runAgent" and not action.get("started")


def _pull_step(
    gh, cfg, issue, pull, rounds, record, start, comments, pull_comments, now, write=False
):
    """The step for an issue whose NexKit pull request is open, from its latest round: a
    round that runs, or started the next one, carries it on; one that stopped is answered
    or split as after `/nexkit go`; anything that needs a person waits for them."""
    comment, latest = _meaningful(rounds)
    if latest is None:
        return _step(issue, "active", f"pull request #{pull} is open")
    newest = rounds[-1][1]
    if newest.get("outcome") in NOTHING_DONE and isinstance(newest.get("next"), dict):
        # A round that found nothing to do and started a review (`report._start_review`): when
        # that review never starts, the latest round would be an earlier one, and nobody would
        # send it again.
        what = f"the review that pull request #{pull} started next"
        lost = _handed_on(gh, issue, rounds[-1][0], newest, start, now, cfg, what, write, pull)
        if lost:
            return lost
    if latest.get("status") in ACTIVE:
        stalled = _stalled(gh, issue, comment, latest, record, start, pull, now, cfg, write)
        reason = retry_waits(latest) or f"pull request #{pull} has a round on its way"
        return stalled or _step(issue, "active", reason)
    if latest.get("outcome") in CHAINED:
        what = f"the round that pull request #{pull} started next"
        lost = _handed_on(gh, issue, comment, latest, start, now, cfg, what, write, pull)
        return lost or _step(issue, "active", f"pull request #{pull} has a round on its way")
    if latest.get("unrun"):
        # A stored run that never started was let go, and the item waits for a person.
        return _step(issue, "waits", latest["attention"], unrun=latest["unrun"])
    if latest.get("outcome") == "lost":
        lost = _reportless(gh, cfg, issue, comment, latest, record, start, pull, now, write=write)
        if lost:
            return lost
    args = (gh, cfg, issue, pull, rounds, record, start, comments, pull_comments, now)

    def standing():
        return _pull_outcome(*args, write=False)

    unrun = _unrun(gh, cfg, issue, pull, comments, rounds, start, now, standing, write=write)
    return unrun or _pull_outcome(*args, write=write)


def _pull_outcome(
    gh, cfg, issue, pull, rounds, record, start, comments, pull_comments, now, write=False
):
    """The step for an issue whose NexKit pull request is open, from the outcome of its latest
    round that none of `_pull_step`'s first checks answered."""
    comment, latest = _meaningful(rounds)
    carried = _requirements_step(gh, cfg, issue, pull, comments, pull_comments, start, write)
    if carried:
        return carried
    if latest.get("outcome") in (UNTRUSTED_ROUND, UNTRUSTED_MERGE):
        if not _vouched_again(gh, issue, comment):
            return _step(issue, "waits", latest.get("attention") or UNTRUSTED_REASON)
        # A round that stopped gave its automatic round back; a merge needs a new review.
        return _vouched(gh, cfg, issue, comment, latest, record, start, pull, write)
    if latest.get("outcome") == HELD:
        return _released(
            gh, cfg, issue, pull, comment, latest, pull_comments, start, now, write=write
        )
    if latest.get("outcome") == "merge_waiting":
        return _merge_step(gh, cfg, issue, pull, comment, latest, start, now, write=write)
    if latest.get("outcome") == SPLIT_WAITING:
        return _split_wait_step(gh, cfg, issue, pull, comment, latest, start, write=write)
    if latest.get("outcome") == PULL_CLOSED:
        return _step(issue, "waits", person(*REOPENED))
    if latest.get("outcome") == "merge_refused":
        step = _refused_step(gh, cfg, issue, pull, comment, latest, write=write)
        if step:
            return step
    if latest.get("outcome") == CI_WAITING:
        return _ci_step(gh, cfg, issue, pull, latest, start, write)
    if latest.get("status") == FAILURE and (engine_round(latest) or latest.get("timed_out")):
        fields = {"pull": pull, "pull_comments": pull_comments}
        return _after_stop(gh, cfg, issue, latest, record, start, comments, write=write, **fields)
    if latest.get("status") == FAILURE:
        failed = person(
            f"read the last round's comment on #{pull} for why, then post its command again",
            f"the last round of #{pull} failed",
        )
        return _step(issue, "waits", latest.get("attention") or failed)
    if latest.get("attention"):
        return _step(issue, "waits", latest["attention"])
    conflict = _conflict_wait(gh, cfg, issue["number"], pull)
    if conflict:
        return _step(issue, "waits", conflict)
    return _step(issue, "active", f"pull request #{pull} is open")


def _requirements_step(gh, cfg, issue, pull, comments, pull_comments, start, write=False):
    """The step that starts the fix round carrying a writer's change of requirements onto the
    open pull request `pull`, or None when none is to start. The engine decides it: it stores the
    round for a writer's edit or plain comment (`host.requirements_round`), which the sweep
    previews from the changes that the stored state has not taken yet and the step run reads from
    what `take` stored. The round is `/nexkit fix` with the `auto` input `autopilot,requirements`,
    and no `count`: it is a person's round, so `fix.max_auto_rounds` is not used up. Its note
    holds what changed since the change began, and the record names its newest author and links
    it."""
    from .host import requirements_note, requirements_round

    found = requirements_round(gh, cfg, issue["number"], comments, write=write)
    if found is None:
        return None
    state, _ = found
    since = state["requirementsChanged"]["since"]
    note, newest = requirements_note(gh, issue["number"], comments, pull_comments, since, pull)
    login, link, what = newest or ("", "", "")
    who = f"`@{login}` {what}" if login else "a writer changed the requirements"
    reason = (
        f"{who} while pull request #{pull} is open, so a fix round carries the change on and "
        "revises the plan's criteria"
    )
    note = note or (
        "A writer changed the issue or commented on it after the plan. Read the issue and its "
        "discussion for what changed."
    )
    fields = {**start, "target": pull, "auto": f"{AUTO},requirements", "note": note}
    if link:
        fields["cause"] = link
    if login:
        fields["writer"] = login
    return _step(issue, "start", reason, command="fix", **fields)


def _released(gh, cfg, issue, pull, comment, run, pull_comments, start, now, write=False):
    """The step once no label holds an issue any more whose pull request's round held
    back its merge, its automatic fix round or its conflict round (`HELD`): that, now, for
    what is still so. A head that moved meanwhile, such as by a person's own commit, gets
    `/nexkit review` instead, as does a conflict that is gone. The engine decides what
    follows a held merge or fix round (`host.released`): the fix round is issued only now,
    while `fix.max_auto_rounds` has one left, and counted when it ends. An issue whose next step
    the engine refuses to decide waits for a person, alone. With `write`, which only the step run
    of the item's group passes, the engine's answer is stored."""
    from .host import AT_MERGE, Refused, refused_reason

    back = run.get("held_back")
    gone = "the label that held it is gone"
    if back == "merge":
        try:
            # `_merge_step` reads the head, and reviews one that moved.
            _held_end(gh, cfg, issue, pull, run, run.get("head"), write)
        except Refused as error:
            return _step(issue, "waits", refused_reason(error, pull, at=AT_MERGE))
        step = _merge_step(gh, cfg, issue, pull, comment, run, start, now, write=write)
        if step["state"] == "merge":
            step["reason"] = f"{gone}, so autopilot merges pull request #{pull}"
        return step
    details = gh.pull(pull)
    head = (details.get("head") or {}).get("sha")
    review = {**start, "target": pull, "auto": "true"}
    moved = f"{gone}, and pull request #{pull} got the new commit `{str(head)[:7]}`"
    if back == "conflicts":
        return _conflicts_released(gh, cfg, issue, pull, run, pull_comments, start, details, write)
    try:
        ends = _held_end(gh, cfg, issue, pull, run, head, write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull))
    if ends == "review":
        return _step(issue, "start", moved, command="review", **review)
    if ends == "used_up":
        do = f"comment `/nexkit fix` on pull request #{pull} for what still fails"
        return _step(issue, "waits", person(do, f"{gone}, but it has no automatic fix rounds left"))
    fields = {**start, "target": pull, "auto": "true", "count": True}
    reason = f"{gone}, so pull request #{pull} gets the automatic fix round it held back"
    return _step(issue, "start", reason, command="fix", **fields)


def _conflicts_released(gh, cfg, issue, pull, run, pull_comments, start, details, write=False):
    """The step once no label holds an issue whose pull request's round held back its
    conflict round: the round, now, while the pull request still conflicts and a conflict
    round is left; `/nexkit review` of a head that moved or that no longer conflicts, as the
    engine decides (`host.conflicts_released`). An issue whose next step the engine refuses
    to decide waits for a person. With `write`, the engine's answer is stored."""
    # `maintain` imports this module.
    from .host import Refused, conflicts_released, refused_reason
    from .maintain import conflict_note

    gone = "the label that held it is gone"
    head = (details.get("head") or {}).get("sha")
    review = {**start, "target": pull, "auto": "true"}
    conflicts = details.get("mergeable") is False
    try:
        ends = conflicts_released(
            gh,
            cfg,
            issue["number"],
            pull,
            run,
            head,
            conflicts,
            write=write,
        )
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull))
    if ends == "review" and head != run.get("head"):
        reason = f"{gone}, and pull request #{pull} got the new commit `{str(head)[:7]}`"
        return _step(issue, "start", reason, command="review", **review)
    if ends == "review":
        reason = f"{gone}, and pull request #{pull} no longer conflicts, so it is checked"
        return _step(issue, "start", reason, command="review", **review)
    if ends == "waits":
        # Why, from the same read of the pull request that the engine decided on: GitHub may
        # say otherwise a moment later while it works out the conflict again.
        return _step(issue, "waits", _conflict_wait(gh, cfg, issue["number"], pull, details))
    base = (details.get("base") or {}).get("ref") or ""
    fields = {**start, "target": pull, "auto": "conflicts", "note": conflict_note(base)}
    reason = f"{gone}, so pull request #{pull} gets the round that resolves its conflicts"
    return _step(issue, "start", reason, command="fix", **fields)


def _held_end(gh, cfg, issue, pull, run, head, write=False):
    """What the engine answers once the label that held back the merge or the automatic fix
    round of `pull` is gone (`host.released`). `head` is the pull request's head now, which
    a held merge reads in `_merge_step` instead. With `write`, the answer is stored. Raises
    `host.Refused`."""
    from .host import released

    return released(gh, cfg, issue["number"], pull, run, head, write=write)


def _refused_step(gh, cfg, issue, pull, comment, run, write=False):
    """The merge of a pull request whose merge GitHub refused, once GitHub reports it as
    mergeable (`clean`, `unstable` or `has_hooks`) on the head that its checks and review
    passed, such as after an owner approved it while no run could, or a rule changed; or
    None. The engine decides (`host.refusal_cleared`), on the item's stored state: a head
    that GitHub called mergeable and still refused is not tried again. A pull request whose
    head moved is not this round's to merge."""
    from .host import AT_MERGE, Refused, refusal_cleared, refused_reason

    details = gh.pull(pull)
    head = (details.get("head") or {}).get("sha")
    if head != run.get("head"):
        return None
    acceptable = details.get("mergeable_state") in MERGEABLE_STATES
    try:
        number = issue["number"]
        answer = refusal_cleared(gh, cfg, number, pull, head, acceptable, write=write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull, at=AT_MERGE))
    if answer != "merge":
        return None
    base = (details.get("base") or {}).get("ref") or ""
    reason = f"GitHub now accepts the merge of pull request #{pull}, which it refused"
    return _step(issue, "merge", reason, round_comment=comment["id"], base=base, clean=True)


def _moved_head(gh, cfg, issue, pull, head, why, start, write=False):
    """The step for a pull request whose merge NexKit was to try, when its head `head` is not
    the version that its round approved: `/nexkit review` of the new commit, after the engine
    looked at it (`host.change_seen`), which waits for a person when it refuses. `why` says
    when the commit came."""
    from .host import Refused, change_seen, refused_reason

    seen = {"version": head, "merged": False, "empty": False}
    try:
        change_seen(gh, cfg, issue["number"], pull, seen, write=write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull))
    reason = f"pull request #{pull} got the new commit `{head[:7]}` {why}"
    fields = {**start, "target": pull, "auto": "true"}
    return _step(issue, "start", reason, command="review", **fields)


def _merge_step(gh, cfg, issue, pull, comment, run, start, now, write=False):
    """The step for a pull request whose merge waits for required checks: try the merge
    again while its head is the one approved, for at most `LOST`. A new commit on its
    branch gets `/nexkit review`, as a merge refused because the branch moved does. A
    required check that failed gets an automatic fix round when the sweep tries the merge
    (see `report.merge_waiting`), and a branch behind its base, however long it waited,
    an update from it when `conflicts.auto_resolve` is on: the engine makes that exception
    (`host.checks_waited`). Both and the look at a pushed head (`host.change_seen`) decide on
    the stored state, which holds the start of the wait."""
    details = gh.pull(pull)
    head = details["head"]["sha"]
    if head != run.get("head"):
        why = "while its merge waited for required checks"
        return _moved_head(gh, cfg, issue, pull, head, why, start, write=write)
    # The six hours are the engine's (`host.checks_waited`), and so is the exception of a
    # branch behind its base, and the merge of a round with no start of its wait recorded.
    from .host import AT_MERGE, Refused, checks_waited, refused_reason

    behind = details.get("mergeable_state") == "behind"
    try:
        number = issue["number"]
        waited = checks_waited(gh, cfg, number, pull, head, now, behind=behind, write=write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull, at=AT_MERGE))
    if waited == "waits":
        do = (
            "find out from their runs why the checks neither passed nor failed, remove the "
            f"cause, push a new commit to the branch of #{pull}, even an empty one, and "
            "comment `/nexkit review` on it"
        )
        why = f"the required checks of pull request #{pull} have not passed for six hours"
        return _step(issue, "waits", person(do, why))
    base = (details.get("base") or {}).get("ref") or ""
    reason = f"pull request #{pull} waits for its required checks"
    return _step(issue, "merge", reason, round_comment=comment["id"], base=base)


def _split_wait_step(gh, cfg, issue, pull, comment, run, start, write=False):
    """The step for a pull request whose merge waits for the re-plan of a split issue above its
    part (`split_above`): another issue's run carries it on, so it waits for no person while an
    issue above moves, and the merge is tried again once none does, however long it waited. A
    new commit on its branch gets `/nexkit review`, as for a merge that waits for checks. The six
    hours of required checks do not count. A read that fails waits for the next sweep. While it
    waits it takes no place within `autopilot.max_parallel` (`split_wait`), since the re-plan that
    it waits for may need that place."""
    try:
        details = gh.pull(pull)
        head = details["head"]["sha"]
        if head != run.get("head"):
            why = "while its merge waited for the split above it"
            return _moved_head(gh, cfg, issue, pull, head, why, start, write=write)
        above = split_above(gh, cfg, issue)
    except GitHubError as exc:
        reason = f"NexKit could not read what is above #{issue['number']}: {quoted(exc)}"
        return _step(issue, "waits", reason, person=False)
    if above is not None:
        reason = f"its merge waits until the re-plan of #{above} above it has ended"
        return _step(issue, "waits", reason, person=False, split_wait=True)
    base = (details.get("base") or {}).get("ref") or ""
    reason = f"nothing above pull request #{pull} is being planned again, so autopilot merges it"
    return _step(issue, "merge", reason, round_comment=comment["id"], base=base)


def _replanned(gh, cfg, issue, plan, last, record, start, comments, pull, write=False):
    """The step after the plan autopilot asked for when a round of the pull request ran out
    of time, which the engine decides (`host.after_plan`): split the issue and close the pull
    request as superseded, plan once more for what a split needs, answer its questions, or,
    when it needs nobody, start a fix round on the pull request that follows the revised plan."""
    if last.get("status") != SUCCESS:
        return _step(issue, "waits", last.get("attention") or failed_reason("plan"))
    return _after_plan(gh, cfg, issue, plan, last, record, start, comments, pull, write)


def _after_go(gh, cfg, issue, comment, last, record, start, comments, write=False):
    """The step after a `/nexkit go` that stopped as blocked, with questions, protected paths
    or nothing to answer, or that failed on an error and not on time, which the engine decides
    (`host.after_go`). An issue whose next step
    the engine refuses to decide waits for a person, alone."""
    from .host import Refused, after_go, refused_reason

    try:
        return after_go(gh, cfg, issue, comment, last, record, start, comments, write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error))


def _vouched(gh, cfg, issue, comment, run, record, start, pull=None, write=False):
    """The step after a writer vouched for an issue again once an untrusted edit stopped its
    round, which the engine decides (`host.vouched`). An issue whose next step the engine
    refuses to decide waits for a person, alone."""
    from .host import Refused, refused_reason, vouched

    try:
        return vouched(gh, cfg, issue, comment, run, record, start, pull, write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull))


def _after_stop(
    gh, cfg, issue, run, record, start, comments, pull=None, pull_comments=(), write=False
):
    """The step after a fix round that stopped as blocked with questions or protected paths,
    or a round that ran out of time, which the engine decides (`host.stopped`). An issue whose
    next step the engine refuses to decide waits for a person, alone."""
    from .host import Refused, refused_reason, stopped

    try:
        return stopped(gh, cfg, issue, run, record, start, comments, pull, pull_comments, write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull))


def _first_plan(gh, cfg, issue, record, start, write=False):
    """The step that starts the plan of an issue that has none, which the engine decides
    (`host.first_plan`). An issue whose start the engine refuses waits for a person, alone."""
    from .host import Refused, first_plan, refused_reason

    try:
        return first_plan(gh, cfg, issue, record, start, write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error))


# The outcomes of a plan run that stopped. `report` sent each to the engine as a failure of the
# plan (`host.stage_stopped`), which waits for a person, so none starts a plan by itself (D15).
STOPPED_PLAN = ("agent_blocked", "agent_error", "retry_failed")


def _plan_answered(gh, cfg, issue, last, start, comments, write=False):
    """The step that answers the questions of a plan run `last` that stopped as blocked, when
    autopilot may (`carries_on`): its answers and one new plan, as the engine decides it
    (`host.plan_answered`), unless it answered the plan's questions just before (`asked_again`).
    None for a plan that stopped on an error or with questions that a person decides, which waits
    for that person. An issue whose start the engine refuses waits for a person, alone."""
    from .host import Refused, plan_answered, refused_reason

    found = answers(cfg, last.get("questions"))
    if (
        last.get("outcome") != "agent_blocked"
        or found is None
        or replans(last)
        or protected_of(last)
        or asked_again(comments)
    ):
        return None
    try:
        return plan_answered(gh, cfg, issue, found, start, write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error))


def _after_plan(gh, cfg, issue, plan, last, record, start, comments, pull=None, write=False):
    """The step after the latest plan, which the engine decides (`host.after_plan`). An
    issue whose next step the engine refuses to decide waits for a person, alone."""
    from .host import Refused, after_plan, refused_reason

    try:
        return after_plan(gh, cfg, issue, plan, last, record, start, comments, pull, write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull))


def assess(gh, cfg, issue, open_pulls, now=None, where=None, write=False):
    """What autopilot does for one open issue in scope:

    - `active`: a run or pull request carries it on, or a command autopilot started has
      not run yet. It counts toward `autopilot.max_parallel`.
    - `start`: start `command` on `target`, after posting `answers` when there are any.
    - `split`: create the `parts` of a plan that is too large as sub-issues.
    - `waits`: nothing to start, for `reason`. With `person`, a person decides, and
      `mentioned` says whether `notify` was mentioned since the latest run; otherwise it
      waits for another issue or for a place within `max_parallel`.
    - `held`: a label of `autopilot.labels` with `hold` holds it: nothing starts, its pull
      request gets no automatic round or merge, and it takes no place unless a run on it
      is still `running`.

    `where` is the scope, from `locate`. `write`, which only the `step` run of the issue's
    concurrency group passes, lets the decisions after a plan, for a first plan, after a
    writer's vouch and at a merge store the engine's answer in the issue's state comment; any
    other call, the sweep's and `nexkit status`'s, only previews them.
    """
    step = _assess(gh, cfg, issue, open_pulls, now, where, write)
    if step.get("person"):
        pull = step.get("pull")
        found = [gh.comments(issue["number"]), gh.comments(pull) if pull else []]
        if step.get("unrun"):
            step["mentioned"] = mentioned_for(step["unrun"], *found)
        else:
            step["mentioned"] = mentioned(*found)
    return step


def mentioned(*groups):
    """Whether NexKit mentioned a person in these comments since the latest run comment
    in any of them."""
    latest = max((c["id"] for found in groups for c, _ in run_comments(found)), default=0)
    return any(
        bot_record(c) and MENTION_START.match(c.get("body") or "") and c["id"] > latest
        for found in groups
        for c in found
    )


def mentioned_for(action, *groups):
    """Whether NexKit mentioned a person about the lost agent run `action` in these comments
    since the latest run comment in any of them: an earlier mention for another reason does not
    count, since each lost action has a reason of its own (see `_unrun`)."""
    latest = max((c["id"] for found in groups for c, _ in run_comments(found)), default=0)
    return any(
        bot_record(c)
        and MENTION_START.match(c.get("body") or "")
        and c["id"] > latest
        and f"`{action}`" in c["body"]
        for found in groups
        for c in found
    )


def mention_text(cfg, reason):
    """The comment that mentions the people in `notify`, or None without any: what to do,
    why NexKit does not, and where to look (see `person`)."""
    if not cfg["notify"]:
        return None
    people = " ".join(f"@{login}" for login in cfg["notify"])
    # A reason that ends with a block or a list of what a person decides ends without a
    # period.
    text = textutil.ended(unmentioned(reason).rstrip().rstrip("."))
    return f"{people} {NEEDED}{text}"


# A line of a Markdown list, as a reason lists what a person decides.
LIST_ITEM = re.compile(r"\s*(?:-|\d+\.) ")
MENTION = re.compile(r"@[A-Za-z0-9][A-Za-z0-9-]*(?:/[A-Za-z0-9._-]+|\[bot\])?")
# A line that opens a fenced block, and one that closes it: up to three spaces, then a run of
# backticks (CommonMark). The line that opens it holds no backtick after the run.
_FENCE_OPEN = re.compile(r" {0,3}(`{3,})[^`]*$")
_FENCE_CLOSE = re.compile(r" {0,3}(`{3,})[ \t]*$")
_BACKTICK_RUN = re.compile(r"`+")


def unmentioned(reason):
    """`reason` as it may stand in a comment that mentions `notify`: outside its code
    spans and fenced blocks, a login such as the author of an issue goes in a code span of
    its own, so that nobody outside `notify` is mentioned, and `<` and `>` are not HTML.
    Nothing opens or closes an HTML comment, in a span or a block either. A fenced block
    (`textutil.shown`) and the lines around a collapsed one stay as they are."""
    # NexKit's markers are HTML comments: none may start or end here.
    lines = reason.replace("<!--", "‹!--").replace("-->", "--›").split("\n")
    out, prose, index = [], [], 0

    def flush():
        if prose:
            out.append(_unmentioned_prose("\n".join(prose)))
            prose.clear()

    while index < len(lines):
        line = lines[index]
        opening = _FENCE_OPEN.match(line)
        if opening:
            flush()
            size, end = len(opening.group(1)), index + 1
            while end < len(lines):
                closing = _FENCE_CLOSE.match(lines[end])
                if closing and len(closing.group(1)) >= size:
                    end += 1
                    break
                end += 1
            # An unclosed fence runs to the end, as in Markdown.
            out.append("\n".join(lines[index:end]))
            index = end
        elif textutil.DETAILS_LINE.match(line):
            flush()
            out.append(line)
            index += 1
        else:
            prose.append(line)
            index += 1
    flush()
    return "\n".join(out)


def _unmentioned_prose(text):
    """Prose outside fenced blocks, one paragraph at a time, since a code span ends with its
    paragraph: its code spans stay (a run of backticks up to the next run of as many, and a
    backslash before a backtick outside a span makes it plain text), an unmatched run turns
    into `'`, and elsewhere `<` and `>` are not HTML and a login is in a code span of its
    own."""
    parts = re.split(r"(\n[ \t]*\n)", text)
    for index in range(0, len(parts), 2):
        parts[index] = _unmentioned_paragraph(parts[index])
    return "".join(parts)


def _unmentioned_paragraph(text):
    def plain(chunk):
        chunk = chunk.replace("<", "‹").replace(">", "›")
        return MENTION.sub(lambda m: f"`{m.group(0)}`", chunk)

    runs = [(m.start(), m.end()) for m in _BACKTICK_RUN.finditer(text)]
    out, buffer, at = [], [], 0
    while at < len(text):
        char = text[at]
        if char == "\\" and text[at + 1 : at + 2] in ("`", "\\"):
            buffer.append("'" if text[at + 1] == "`" else "\\\\")
            at += 2
        elif char != "`":
            buffer.append(char)
            at += 1
        else:
            end = _BACKTICK_RUN.match(text, at).end()
            size = end - at
            close = next((r for r in runs if r[0] >= end and r[1] - r[0] == size), None)
            if close is None:
                buffer.append("'" * size)
                at = end
            else:
                out.append(plain("".join(buffer)))
                buffer.clear()
                out.append(text[at : close[1]])
                at = close[1]
    out.append(plain("".join(buffer)))
    return "".join(out)


UNFILED_DO = (
    "open the parts that are missing as sub-issues of it, or close the issue yourself once its "
    "work is done"
)


# What a person does for a part that a revised split drops while its work is under way.
KEPT_PART_DO = "close part #{part}, or let its pull request merge to keep it"
PARENT_WAIT = "a parent issue: autopilot works on its sub-issues"


def _parent_wait(gh, cfg, issue, parts):
    """The step of a parent issue that waits on its sub-issues `parts`: for a person, when the
    stored state of the parent is in `split` with a part that a revision dropped but kept open
    (`host.split_kept`), and that part is still open; otherwise for its parts, which needs no
    person. Once the part closes or merges, the parent goes back to its usual wait."""
    from .host import split_kept

    kept = split_kept(gh, cfg, issue["number"])
    part = next(
        (
            sub["number"]
            for sub in parts
            if kept and str(sub["number"]) == kept and sub.get("state") == "open"
        ),
        None,
    )
    if part is None:
        return _step(issue, "waits", PARENT_WAIT, person=False)
    why = f"the new plan of this split issue drops part #{part}, whose work is under way"
    return _step(issue, "waits", person(KEPT_PART_DO.format(part=part), why))


def _writer_changed(gh, number):
    """Whether a writer changed the issue `number` after its latest plan: a comment, other than a
    command, of someone who can write now and is no bot, an edit of the issue's title or text or
    of a comment of its author's that counts (`changed_after`), or an edit of the plan comment
    beyond its checkboxes (`plan_edit`, read first, as `_assess` does)."""
    comments = gh.comments(number)
    edited = plan_edit(gh, comments)
    plan = edited["comment"] if edited else latest_plan(comments)
    if plan is None:
        return False
    if edited or changed_after(gh, number, comments, plan):
        return True
    return any(
        _counts(gh, (comment.get("user") or {}).get("login"))
        for comment in _commented_after(comments, plan)
    )


def split_above(gh, cfg, issue):
    """The number of the nearest open issue above `issue` that is being planned again or revised
    (`host.split_moving`) or that a writer changed after its latest plan (`_writer_changed`),
    walking up only while each link is one of autopilot's parts; None when nothing moves, or
    when autopilot is off, since only autopilot plans a split again and retries the merge. The
    walk ends at the first closed issue, which holds nothing: autopilot never plans a closed
    issue again. Raises GitHubError."""
    from .host import split_moving

    if not takes(cfg):
        return None
    child = issue
    for parent in lineage(gh, issue):
        if parent.get("state") != "open" or not _part_of(child, parent["number"]):
            return None
        number = parent["number"]
        if split_moving(gh, cfg, number) or _writer_changed(gh, number):
            return number
        child = parent
    return None


def unfiled(gh, number, subs):
    """Why the sub-issues `subs` of the parent issue `number` are not all its work, or "":
    autopilot filed parts of it, and its latest plan lists more parts than it has
    sub-issues in this repository, such as a split cut short. A plan posted after autopilot's
    latest split or revision (`split_at` of its record, or `at` of a record that a person's
    `/nexkit split` made) is a new plan of the split, whose parts the engine files (`revise`),
    so it never reads as a split cut short, whatever record autopilot saved since. A parent that
    a person split by hand, with none of autopilot's parts, has the parts that person chose."""
    subs = [sub for sub in subs if in_repository(gh, sub)]
    if not any(_part_of(sub, number) for sub in subs):
        return ""
    comments = gh.comments(number)
    plan = latest_plan(comments)
    record = find_record(comments)[1]
    if plan:
        posted = parse_iso(plan.get("created_at"))
        filed = parse_iso(record.get("split_at"))
        if record.get("command") == "split":
            filed = filed or parse_iso(record.get("at"))
        if posted and filed and posted > filed:
            return ""
    planned = planned_parts(plan, plan_data(plan)) if plan else 0
    if planned <= len(subs):
        return ""
    return f"its plan lists {planned} parts, but it has {len(subs)} sub-issues"


def revision_carried_out(gh, number):
    """Whether autopilot carried out the revision of the split of `number` that its latest plan
    asks for: its split record on the parent, which `revise` saves after the edits, the new
    parts and the closes, is not older than that plan. Without a plan or such a record, the
    revision still waits for the parent's own `revise` step."""
    comments = gh.comments(number)
    plan = latest_plan(comments)
    record = find_record(comments)[1]
    if not plan or record.get("command") != "split":
        return False
    posted, filed = parse_iso(plan.get("created_at")), parse_iso(record.get("at"))
    return bool(posted and filed and filed >= posted)


def changed_comment(comments):
    """Why NexKit stops acting on an item whose newest changed comment of the App is in
    `comments`, or "" when none is: who changed it, and where. A comment that lost its
    marker counts too, since a pull request's state would start again without it."""
    found = [c for c in comments if by_bot(c) and changed_by(c)]
    if not found:
        return ""
    comment = max(found, key=lambda c: c["id"])
    who = [f"@{login}" if login else "someone GitHub cannot name" for login in changed_by(comment)]
    where = comment.get("html_url") or f"comment {comment['id']}"
    return (
        f"{', '.join(who)} changed a comment of NexKit's ({where}), so NexKit no longer "
        "reads its records there"
    )


def _parent_step(gh, cfg, issue, parts, write=False):
    """The step for a parent issue whose sub-issues `parts` are all closed, which the engine
    decides (`host.part_ended`, as `maintain.close_parent` asks it after the part that closed
    last): close it, as that does after the last part closed, which may not have run, or may
    close it while this sweep runs, whichever comes first; or wait for a person, without
    `close_parent_issues` or a completed part. An issue whose next step the engine refuses to
    decide waits for a person, alone. With `write`, which the step run of the parent's group
    passes, the engine's answer is stored in the parent's state; a sweep only previews it. The
    step of a parent whose own stored state is `noChange` with a pending `close` never gets here
    (`_assess`): its own plan's close is carried out as for an issue with no sub-issues. A
    sub-issue's close still asks `part_ended` about such a parent, which refuses."""
    from .host import Refused, part_ended, refused_reason
    from .maintain import _last_closed  # maintain imports this module

    last = _last_closed(parts)
    found = next(part for part in parts if part["number"] == last)
    try:
        state = part_end(found)
        answer = part_ended(gh, cfg, issue["number"], parts, last, state, write=write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error))
    if answer == "close":
        reason = "every sub-issue of this parent issue is closed, and one was completed"
        return _step(issue, "close", reason, parent=True)
    # Without `close_parent_issues`, or without a completed part, a person decides.
    reason = person(
        "close it, or open new parts for what is left",
        "every sub-issue of this parent issue is closed, and NexKit closes a parent only "
        "with `close_parent_issues` on and a part completed",
    )
    return _step(issue, "waits", reason)


def _assess(gh, cfg, issue, open_pulls, now=None, where=None, write=False):
    number = issue["number"]
    label = hold_label(cfg, issue)
    if label:
        pull = open_pulls.get(number)
        found = [gh.comments(number), gh.comments(pull) if pull else []]
        # A run that is under way finishes, and keeps its place within max_parallel.
        running = any(
            run.get("status") in ACTIVE
            for comments in found
            for run in [r for _, r in run_comments(comments)][-1:]
        )
        fields = {"pull": pull} if pull else {}
        return _step(issue, "held", held_reason(label), running=running, **fields)
    left_alone = distrust(gh, issue, cfg)
    if left_alone:
        return _step(issue, "waits", person(TRUST_DO, f"autopilot leaves it alone: {left_alone}"))
    parts = gh.sub_issues(number)
    missing = unfiled(gh, number, parts) if parts else ""
    if missing:
        return _step(issue, "waits", person(UNFILED_DO, missing))
    if parts and all(part.get("state") == "closed" for part in parts):
        from .host import ends_without_change

        # A parent whose own plan found no change is closed by that plan, as an issue with no
        # sub-issues is: the step goes on to `_after_plan`, which carries out the stored `close`.
        if not ends_without_change(gh, cfg, number):
            return _parent_step(gh, cfg, issue, parts, write=write)
    elif parts:
        from .host import split_moving

        # A parent waits on its parts, unless the engine is planning its split again or revising
        # it, or a writer changed it after its latest plan: then the usual flow below goes on.
        filed = [part for part in parts if in_repository(gh, part) and _part_of(part, number)]
        open_parts = [part for part in filed if part.get("state") == "open"]
        if not open_parts or not (split_moving(gh, cfg, number) or _writer_changed(gh, number)):
            return _parent_wait(gh, cfg, issue, parts)
    comments = gh.comments(number)
    pull = open_pulls.get(number)
    pull_comments = gh.comments(pull) if pull else []
    # A plan comment that a writer edited, whose edit history is whole, is a change to plan
    # again with, not a comment to stop at: the newest plan comment then takes its place.
    replaced = replaced_plan_edits(gh, comments, pull)
    if pull:
        # One that was made after the pull request opened is carried onto it as any change of
        # requirements (`_requirements_step`), so it stops nothing either.
        carried = pull_plan_edit(gh, comments, pull)
        replaced |= {carried["comment"]["id"]} if carried else set()
    changed = changed_comment([*(c for c in comments if c["id"] not in replaced), *pull_comments])
    if changed:
        do = CHANGED_PULL_DO.format(pull=pull) if pull else CHANGED_DO
        return _step(issue, "waits", person(do, changed), **({"pull": pull} if pull else {}))
    current = basis(comments, pull_comments)
    _, record = find_record(comments)
    now = now or datetime.now(UTC)
    if record.get("basis") == current and record.get("command") != "split":
        command = f"`/nexkit {record['command']}`"
        if not _lost(gh, cfg, record, now):
            return _step(issue, "active", f"waits for the {command} that autopilot started")
        fields = {
            "command": record["command"],
            "target": record.get("target") or number,
            "note": record.get("note") or "",
            "basis": current,
            **({"auto": record["auto"]} if record.get("auto") else {}),
            # A round that carries a change of requirements keeps who changed what.
            **{key: record[key] for key in ("writer", "cause", "chain") if record.get(key)},
        }
        what = f"the {record['command']} command that autopilot started did not run"
        if record.get("refused"):
            # `route` refused it, which waiting does not change: it starts once more only.
            what = (
                f"autopilot started the {record['command']} command, and `route` refused it: "
                f"{record['refused']}"
            )
            record = {**record, "once": True, "open_pull": pull}
        return _again(gh, cfg, issue, record, now, what, fields, write=write)
    start = {"basis": current, "target": number, "note": "", "remember": {}}
    found = [(c, run) for c, run in run_comments(comments) if "command" in run]
    last = found[-1][1] if found else None
    handed_on = pull and last and in_pull_request(last)
    if last and last.get("status") in ACTIVE and not handed_on:
        stalled = _stalled(gh, issue, *found[-1], record, start, number, now, cfg, write)
        reason = retry_waits(last) or f"`/nexkit {last['command']}` is {last['status']}"
        return stalled or _step(issue, "active", reason)
    if last and last.get("unrun") and not pull:
        return _step(issue, "waits", last["attention"], unrun=last["unrun"])
    if last and last.get("outcome") == "lost" and not pull:
        lost = _reportless(
            gh, cfg, issue, found[-1][0], last, record, start, number, now, write=write
        )
        if lost:
            return lost
    plan = latest_plan(comments)
    edited = None if pull else plan_edit(gh, comments)
    if edited:
        # The edited plan comment stands for the plan, whose record is never read from it.
        plan = edited["comment"]
    if pull:
        # The plan autopilot asked for after the pull request's agent ran out of time. A
        # plan that is too large but that a person chose to implement anyway is not one.
        asked = record.get("split_asked") and record.get("command") == "plan"
        if asked and last and last.get("command") == "plan":
            step = _replanned(gh, cfg, issue, plan, last, record, start, comments, pull, write)
        else:
            rounds = [(c, run) for c, run in run_comments(pull_comments) if "round" in run]
            step = _pull_step(
                gh, cfg, issue, pull, rounds, record, start, comments, pull_comments, now, write
            )
        return {**step, "pull": pull}
    args = (gh, cfg, issue, where, found, last, plan, record, start, comments)

    def standing():
        return _issue_outcome(*args, write=False)

    unrun = _unrun(gh, cfg, issue, None, comments, found, start, now, standing, write=write)
    return unrun or _issue_outcome(*args, write=write)


def _issue_outcome(gh, cfg, issue, where, found, last, plan, record, start, comments, write=False):
    """The step for an issue with no pull request, from its latest run `last`, one of the
    command runs `found` of its comments, and its latest `plan`, once `_assess` checked that no
    run is on its way."""
    blocked = waits_for(gh, issue, where) or lower_waves(gh, cfg, issue)
    if blocked:
        return _step(issue, "waits", blocked[0], person=blocked[1])
    if last and last.get("outcome") == UNTRUSTED_ROUND:
        if _vouched_again(gh, issue, found[-1][0]):
            return _vouched(gh, cfg, issue, *found[-1], record, start, write=write)
        return _step(issue, "waits", last.get("attention") or UNTRUSTED_REASON)
    if last and last["command"] == "plan" and last.get("outcome") in STOPPED_PLAN:
        # The engine holds the stopped plan as failed. It starts no plan by itself (D15): a
        # person decides, unless autopilot answers the plan's questions, which starts one new plan.
        answered = _plan_answered(gh, cfg, issue, last, start, comments, write)
        if answered:
            return answered
    elif last is None or (plan is None and last["command"] != "go"):
        return _first_plan(gh, cfg, issue, record, start, write)
    if last["command"] == "go":
        if last.get("outcome") == "issue_closed":
            # Reopened after it closed while the round ran: nothing changed for the plan.
            # The engine never heard that the round ended, so it still holds the round as
            # running and refuses both `/nexkit go` and `/nexkit plan`. Once the state comment is
            # gone, the item's next run stores its state again, and `/nexkit plan` starts.
            reason = person(
                "delete the `### NexKit state` comment of the issue, then comment `/nexkit plan` "
                "to plan it anew",
                "it closed while `/nexkit go` ran and was reopened, which changes nothing for "
                "its plan, but NexKit still holds that round as running and starts no command "
                "while it does",
            )
            return _step(issue, "waits", reason)
        if last.get("status") == SUCCESS:
            # The engine never heard that the pull request closed, so it still holds the item as
            # ready and refuses `/nexkit go` and `/nexkit plan`, until the state comment is gone.
            reason = person(
                "reopen the pull request, or delete the `### NexKit state` comment of the issue "
                "and comment `/nexkit plan` to plan it anew, or close the issue",
                "its pull request was closed, and autopilot opens no other by itself",
            )
            return _step(issue, "waits", reason)
        if last.get("outcome") == "agent_blocked":
            return _after_go(gh, cfg, issue, *found[-1], record, start, comments, write)
        if last.get("timed_out"):
            return _after_stop(gh, cfg, issue, last, record, start, comments, write=write)
        return _after_go(gh, cfg, issue, *found[-1], record, start, comments, write)
    if last.get("status") != SUCCESS:
        return _step(issue, "waits", last.get("attention") or failed_reason("plan"))
    return _after_plan(gh, cfg, issue, plan, last, record, start, comments, write=write)


def carries_on(gh, cfg, decision, outcome, agent, ran=None, planned=None):
    """Whether autopilot takes over after a run that would otherwise need a person, so
    `report` mentions nobody: it answers a plan's or a blocked round's questions, splits a
    plan that is too large or plans it again for its parts, or asks for a split after the
    agent ran out of time. After a plan, `planned` holds the engine's actions after the plan's
    result, which `report` sent once (`host.plan_finished`), or None when the engine refused
    it: nothing is sent here."""
    if not takes(cfg):
        return False
    agent = agent or {}
    output = agent.get("output") or {}
    if outcome == "planned":
        return _plan_carried_on(gh, cfg, decision, output, planned)
    if outcome == "agent_blocked" and decision["action"] == "implement":
        return _round_carried_on(gh, cfg, decision, agent, ran)
    if outcome == "agent_blocked" and decision["action"] == "fix":
        # Stored before the protected-paths answer, which the engine gives as a wait for a person.
        return _stop_carried_on(gh, cfg, decision, agent, ran)
    if protected_of(output):
        # Only a person changes protected paths.
        return False
    timed_out = outcome == "agent_error" and agent.get("timed_out")
    if timed_out and decision["action"] in ("implement", "fix"):
        return _stop_carried_on(gh, cfg, decision, agent, ran)
    if outcome != "agent_blocked":
        return False
    # The blocked plan, which the engine holds as failed. Autopilot answers it as the sweep does
    # (`_plan_answered`), with one new plan.
    found = {"questions": round_questions(agent)}
    if answers(cfg, found["questions"]) is None or replans(found):
        return False
    try:
        issue = gh.issue(decision["issue"])
        if not taken(gh, cfg, issue):
            return False
        # Questions again right after autopilot's answers: a person decides.
        pr = decision.get("pr")
        target = gh.comments(pr or issue["number"])
        return not asked_again(target, gh.comments(issue["number"]) if pr else ())
    except GitHubError:
        return False


def _round_carried_on(gh, cfg, decision, agent, ran=None):
    """Whether autopilot carries on after a `/nexkit go` that stopped as blocked, as the
    engine decides what follows it (`host.round_carried_on`). One whose next step the
    engine refuses to decide needs a person."""
    from .host import Refused, round_carried_on

    try:
        issue = gh.issue(decision["issue"])
        return taken(gh, cfg, issue) and round_carried_on(
            gh, cfg, issue, decision, agent, ran, write=True
        )
    except (GitHubError, Refused):
        return False


def _stop_carried_on(gh, cfg, decision, agent, ran=None):
    """Whether autopilot carries on after a fix round that stopped as blocked, or a round
    that ran out of time, as the engine decides what follows it (`host.stop_carried_on`).
    One whose next step the engine refuses to decide needs a person."""
    from .host import Refused, stop_carried_on

    try:
        issue = gh.issue(decision["issue"])
        return taken(gh, cfg, issue) and stop_carried_on(
            gh, cfg, issue, decision, agent, ran, write=True
        )
    except (GitHubError, Refused):
        return False


def _plan_carried_on(gh, cfg, decision, output, planned):
    """Whether autopilot carries on after a plan, as the engine's answer after it decides
    (`host.plan_carries_on`), which `report` stored once. One whose next step the engine refused
    to decide (`planned` None) needs a person. Sends nothing."""
    from .host import plan_carries_on

    try:
        return taken(gh, cfg, gh.issue(decision["issue"])) and plan_carries_on(output, planned)
    except GitHubError:
        return False


# -- a sweep -----------------------------------------------------------------------


def nexkit_pulls(gh):
    """{issue number: pull request number} for NexKit's open pull requests."""
    found = {}
    for pull in gh.list_pulls("open"):
        issue = issue_from_branch(pull["head"]["ref"])
        if issue is not None and pull["head"]["repo"]["full_name"] == gh.repository:
            found[issue] = pull["number"]
    return found


def calls_wait(gh):
    """When the App's calls of GitHub's API reset, as an aware UTC time, if fewer than
    `ROUND_CALLS` are left; None when enough are left or the answer is unusable, which
    prints one warning."""
    try:
        found = gh.rate_limit()
    except GitHubError as exc:
        found = None
        print(f"Could not read the calls left of GitHub's API: {exc}", file=sys.stderr)
    if found is None or found[0] >= ROUND_CALLS:
        return None
    return found[1]


def _wait_for_calls(steps, reset):
    """`steps` with each start replaced by a wait until `reset` that needs no person. A fresh
    step, so nothing a start carried, such as `stale`, makes it write."""
    reason = (
        f"GitHub's API has fewer than {ROUND_CALLS} calls left for a round, "
        f"so it starts after the reset at {reset:%H:%M} UTC"
    )
    waits = []
    for one in steps:
        if one["state"] != "start":
            waits.append(one)
            continue
        extra = {"pull": one["pull"]} if one.get("pull") else {}
        waits.append(_step(one, "waits", reason, person=False, calls=iso(reset), **extra))
    return waits


def preview(gh, cfg):
    """(scope, one step per open issue in scope) for what a sweep would do now. The
    engine's sweep (`host.sweep`) orders the starts and keeps them within
    `autopilot.max_parallel`; each takes a slot of a start in `scope`'s order."""
    where = scope(gh, cfg)
    if not where["issues"]:
        return where, []
    pulls = nexkit_pulls(gh)
    steps = [assess(gh, cfg, issue, pulls, where=where) for issue in where["issues"]]
    # With too few calls left a round could spend its agent time and then not publish.
    if any(step["state"] == "start" for step in steps) and (reset := calls_wait(gh)):
        steps = _wait_for_calls(steps, reset)
    # An issue whose pull request autopilot carries on is in progress already, also while
    # the pull request waits for another issue. One that waits for a person leaves its
    # place to the others.
    busy = sum(
        step["state"] == "active"
        or bool(step.get("running"))
        or (
            bool(step.get("pull"))
            and step["state"] != "held"
            and (step["state"] != "waits" or not step["person"])
            # Its merge waits for a re-plan above it, which needs a place to start.
            and not step.get("split_wait")
        )
        for step in steps
    )
    # A bug issue about the default branch whose failure pull requests wait for
    # (`ci_waiting`) ends their wait, so neither it nor its parts, once it is split, wait
    # for the places they hold. Each counts once it started, so nothing else starts
    # beyond the limit.
    awaited = {}
    for step in steps:
        if step.get("ci_bug"):
            awaited.setdefault(step["ci_bug"], []).append(step["pull"])
    issues = {issue["number"]: issue for issue in where["issues"]}
    starts = [step for step in steps if step["state"] == "start" and not step.get("pull")]
    if starts:
        from .host import sweep

        waiting = {s["number"]: _awaited_by(gh, issues.get(s["number"]), awaited) for s in starts}
        started = sweep(cfg, where, starts, issues, busy, waiting)
        _read_mentions(gh, starts)
        # Each start keeps its slot among the other steps, and takes them in the engine's order.
        slots = [i for i, step in enumerate(steps) if any(step is one for one in started)]
        for slot, step in zip(slots, started, strict=False):
            steps[slot] = step
    return where, steps


def _read_mentions(gh, steps):
    """A start that the engine refused waits for a person, but `assess` did not know it
    would: read whether `notify` was mentioned, so it is mentioned once."""
    for one in steps:
        if one["state"] == "waits" and one.get("person") and "mentioned" not in one:
            one["mentioned"] = mentioned(gh.comments(one["number"]))


def _awaited_by(gh, issue, awaited):
    """The pull requests that wait for `issue`, or for an issue above it, as a bug issue
    about the default branch: [] when none do. `awaited` maps each such bug issue to the
    pull requests that wait for it."""
    if not issue or not awaited:
        return []
    for found in (issue, *lineage(gh, issue)):
        if found["number"] in awaited:
            return awaited[found["number"]]
    return []


def mention(gh, cfg, step):
    """Mention the people in `notify` on an issue that started to wait for a person, once
    for its latest run, whether or not that run's `report` did. Returns a line or None.
    An issue that closed since the sweep read it, such as a parent that `close_parents`
    closed meanwhile, gets nothing."""
    text = mention_text(cfg, step["reason"])
    if not text or not step.get("person") or step.get("mentioned"):
        return None
    if gh.issue(step["number"]).get("state") != "open":
        return None
    gh.comment(step["number"], text)
    step["mentioned"] = True
    return f"#{step['number']} waits for a person: {logged(step['reason'])}."


def writes(cfg, step):
    """Whether a step writes on GitHub when it is carried out: a start, split, revision of a
    split, close or merge, a run that ended without a report to show as ended, or a wait for a
    person that `notify` has not mentioned yet (see `mention`)."""
    if step["state"] in ("start", "split", "revise", "close", "merge") or step.get("stale"):
        return True
    if step.get("stores"):
        return True
    return bool(
        step["state"] == "waits"
        and step.get("person")
        and not step.get("mentioned")
        and mention_text(cfg, step["reason"])
    )


def _save_record(gh, step, record, text, now=None):
    """Edit the issue's record comment, or post it. Flags such as `split_asked` stay."""
    for _ in range(item_state.TRIES):
        comment, previous = find_record(gh.comments(step["number"]))
        stored = {
            **{key: previous[key] for key in STICKY if key in previous},
            **step.get("remember", {}),
            **record,
            "basis": step["basis"],
            "at": iso(now or datetime.now(UTC)),
        }
        body = f"{text}\n\n{record_marker(stored)}"
        if not comment:
            gh.comment(step["number"], body)
            return stored
        # Read again just before the edit: a flag that another write stored since stays.
        if find_record([gh.issue_comment(comment["id"])])[1] == previous:
            gh.update_comment(comment["id"], body)
            return stored
    raise StateMoved(
        f"Other writes to the record of #{step['number']} came first {item_state.TRIES} times."
    )


def _link_record(gh, number, stored, text, url):
    """Add the run's link `url` to the record `stored` on the issue `number`, and show `text`
    as its text. It edits only when the record is still that start (the same `at`, command and
    target): a later start may have replaced it, and an old run's link never goes on a newer
    start. Fields stored since, such as `split_asked`, stay."""
    same = ("at", "command", "target")
    for _ in range(item_state.TRIES):
        comment, current = find_record(gh.comments(number))
        if not comment or any(current.get(key) != stored.get(key) for key in same):
            return
        # Read again just before the edit: a write that came since stays.
        if find_record([gh.issue_comment(comment["id"])])[1] != current:
            continue
        body = f"{text}\n\n{record_marker({**current, 'url': url})}"
        gh.update_comment(comment["id"], body)
        return
    raise StateMoved(
        f"Other writes to the record of #{number} came first {item_state.TRIES} times."
    )


def note_refused(gh, number, run_id, reason):
    """Store in autopilot's record on the issue that `number` names, or on the issue that the
    NexKit pull request `number` belongs to, that `route` refused the command of the run
    `run_id` with `reason`, so that the wait of the start again quotes it (`_assess`).
    `route`'s own reply is a plain comment that autopilot may not read. It writes only when the
    record names that run, keeps the record's other fields, and does nothing otherwise."""
    found = gh.issue(number)
    issue = number
    if "pull_request" in found:
        # A command on a pull request of NexKit's: its issue holds the record.
        issue = issue_from_branch(gh.pull(number)["head"]["ref"])
        if issue is None:
            return
    for _ in range(item_state.TRIES):
        comment, record = find_record(gh.comments(issue))
        match = RUN_ID.search(record.get("url") or "")
        if not comment or not match or int(match.group(1)) != run_id:
            return
        if record.get("refused") == quoted(reason):
            return
        # Read again just before the edit: a write that came since stays.
        if find_record([gh.issue_comment(comment["id"])])[1] != record:
            continue
        body = comment["body"]
        marker = RECORD_PATTERN.search(body)
        stored = {**record, "refused": quoted(reason)}
        gh.update_comment(comment["id"], body[: marker.start()] + record_marker(stored))
        return
    raise StateMoved(f"Other writes to the record of #{issue} came first {item_state.TRIES} times.")


def post_answers(gh, number, found, replan=False):
    """Answer for the owner in a comment that the agents read as the owner's discussion.
    `replan` marks answers that only a new plan carries out (see `asked_again`)."""
    lines = ["NexKit autopilot answers for the owner, with the option NexKit recommended:", ""]
    for index, item in enumerate(found, 1):
        lines += [f"{index}. {item['question']}", f"   **{item['answer']}**"]
    record = {"answers": found, **({"replan": True} if replan else {})}
    gh.comment(number, "\n".join(lines) + "\n\n" + answers_marker(record))


def _cause(gh, step):
    """The link to what caused a start step: its own `cause`, else the latest NexKit run
    comment on the issue that the step followed (the first of its `basis`), else the issue."""
    if step.get("cause"):
        return step["cause"]
    issue = issue_url(gh, step["number"])
    latest = (step.get("basis") or [0])[0]
    return f"{issue}#issuecomment-{latest}" if latest else issue


def _start_record(gh, step):
    """The record of the command that the step `step` starts, without its run's link."""
    command, target = step["command"], step["target"]
    record = {"command": command, "target": target}
    if step.get("auto"):
        # A command that never ran starts once more as the same kind of round.
        record["auto"] = step["auto"]
    if step["note"]:
        # A command that never ran starts once more with the same note.
        record["note"] = step["note"]
    # What the run's comment shows as why the run started, read by its run id (`started_by`).
    record["reason"] = step["reason"]
    cause = _cause(gh, step)
    if cause:
        record["cause"] = cause
    if step.get("writer"):
        # Whose change a round carries on, for the line under its revised criteria.
        record["writer"] = step["writer"]
    if step.get("chain"):
        # The changes above a part's re-plan, which its revision passes on to the parts it rewrites.
        record["chain"] = step["chain"]
    return record


def _start_text(step, url=None):
    """The text of a started command's record comment, with the run's link when there is one."""
    command, target = step["command"], step["target"]
    run = f" in [a new run]({url})" if url else ""
    on = "" if target == step["number"] else f" on #{target}"
    return textutil.ended(
        f"NexKit autopilot started `/nexkit {command}`{on}{run}: {unmentioned(step['reason'])}"
    )


def start(gh, step, workflow, ref, now=None, cfg=None):
    """Start a step's command, after posting its answers, and record it on the issue.
    Returns a line for the log. The record comes before the dispatch and the run's link is
    added after it, so a dispatch that fails, or a job that dies before it, leaves a record
    that a later sweep sends again (`_lost`) once `autopilot.lost_after_minutes` have passed.
    A step of an `update` brings the pull request's branch up to date with its base on GitHub
    first, which starts the review (`_update_then_review`), and records it after; `cfg` is the
    configuration for the engine, which it asks only then."""
    command, target = step["command"], step["target"]
    if step.get("answers"):
        post_answers(gh, target, step["answers"], step.get("replan", False))
    settle(gh, step)
    auto = step.get("auto") or AUTO
    inputs = {"command": command, "number": str(target), "note": step["note"], "auto": auto}
    # The wait ends before the record, so a failure between the two never starts a round that
    # the next sweep starts again; a failure to store the record takes the end back. The engine
    # counts a round when it ends, so nothing is counted here.
    undo = _end_wait(gh, target) if step.get("count") or step.get("end_wait") else None
    record = _start_record(gh, step)
    sends = [(inputs, dispatches.START)]
    if step.get("update"):
        try:
            sends, failed = _update_then_review(gh, cfg, step, workflow, ref, undo)
        except GitHubError:
            if undo:
                undo()
            raise
        if failed:
            return failed
        # The record holds the review, which a sweep sends again when it never ran.
        record["auto"] = sends[0][0]["auto"]
    try:
        stored = _save_record(gh, step, record, _start_text(step), now)
    except GitHubError:
        # Nothing records the work, so the wait stands for the next sweep.
        if undo:
            undo()
        raise
    for sent, kind in sends:
        try:
            started = dispatches.send(gh, workflow, ref, sent, kind)
        except GitHubError as exc:
            # The record carries the work, so the end of the wait stays and a sweep sends it again.
            return (
                f"Could not start /nexkit {command} on #{target}: {logged(str(exc))}. "
                "Its record stays, so a sweep starts it again after "
                "`autopilot.lost_after_minutes`."
            )
        if started.get("url"):
            text = _start_text(step, started["url"])
            _link_record(gh, step["number"], stored, text, started["url"])
    return f"Started /nexkit {command} on #{target}: {logged(step['reason'])}."


def _update_then_review(gh, cfg, step, workflow, ref, undo):
    """Bring the branch of the pull request that `step` targets up to date with its base on
    GitHub and start `/nexkit review` on the new commit, as the engine asked (`updateChange`),
    which `maintain.update_branch` carries out; the latest round's comment stores the review as
    its `next`. An update that GitHub refuses takes the end of the wait back and goes to the
    engine, which hands the pull request to a person (`host.update_failed`). It sends nothing:
    it returns (the review to send as `(inputs, kind)` once the records hold it, the line for
    the log saying why nothing started, or None)."""
    # `maintain` and `host` import this module.
    from .host import Refused, update_failed
    from .maintain import update_branch

    pull = step["target"]
    comments = gh.comments(pull)
    rounds = [(comment, run) for comment, run in run_comments(comments) if "round" in run]
    comment, row = rounds[-1] if rounds else (None, {})
    target = {"pr": pull, "head": step["head"], "base": step["base"]}
    sends = []
    why = update_branch(
        gh, target, row, cfg["conflicts"]["max_rounds"], workflow, ref, left=True, sends=sends
    )
    if why:
        if undo:
            undo()
        try:
            update_failed(gh, cfg, step["number"], pull, why, write=True)
        except Refused as error:
            why = f"{why} {error}"
        return [], f"Could not update pull request #{pull} from `{step['base']}`: {logged(why)}"
    if comment is not None:
        # The latest round holds the review as its `next` before it is sent.
        edit_run(gh, pull, comment, row, comments=comments)
    return sends, None


def close_pull(gh, pull, text):
    """Close NexKit's pull request `pull` without merging it, delete its branch when the
    repository deletes head branches on merge, and say so in a comment."""
    # `maintain` imports this module.
    from .maintain import delete_head_branch

    gh.close_pull(pull)
    gh.comment(pull, "\n\n".join([text, *delete_head_branch(gh, pull)]))


def answer_text(by, asked, answer, who):
    """The comment on an issue whose questions a person answered with `answer`, which only
    closes it (`who` closes it as not planned, with no change and no other round)."""
    said = f"{by} answered {asked} with {quoted(answer)}"
    ending = f"{who} closes it as not planned, with no change and no other round."
    if said.endswith("\n"):
        return f"{said.rstrip()}\n\nThat answer only closes this issue, so {ending}"
    return f"{said}, which only closes this issue, so {ending}"


def close(gh, cfg, step, workflow, ref):
    """Close an issue as completed with the finding of its last round, which found no
    change is needed and recommended closing it, or a parent issue whose sub-issues are all
    closed (`parent`). Returns lines for the log."""
    number = step["number"]
    # `maintain` imports this module.
    from .maintain import close_parent, close_parents_safely

    if step.get("parent"):
        lines, closed = close_parent(gh, cfg, number)
        if not closed:
            return lines
        # Its own parent may be done now, issues it blocked may start, and the scope may
        # be done.
        lines += close_parents_safely(gh, cfg, number)
        return lines + request_safely(gh, cfg, workflow, ref, number)
    if "answer" in step:
        asked = (
            f"[the questions NexKit asked]({step['asked']})"
            if step.get("asked")
            else ("the questions NexKit asked")
        )
        gh.comment(number, answer_text(f"@{step['by']}", asked, step["answer"], "NexKit autopilot"))
        gh.close_issue(number, "not_planned")
        # Issues it blocked may start now, and the scope may be done.
        return [f"Closed #{number}: {logged(step['reason'])}."] + request_safely(
            gh, cfg, workflow, ref, number
        )
    if "plan_url" in step:
        url = step["plan_url"]
        plan = f"[its plan]({url})" if url else "its plan"
        intro = f"NexKit autopilot closes this issue with the finding of {plan}"
    else:
        url = step.get("run_url")
        round_ = f"[the last round]({url})" if url else "the last round"
        intro = f"NexKit autopilot closes this issue with the answer {round_} recommended"
    # The finding ends the comment, where NexKit's records stand.
    gh.comment(number, f"{intro}: no change is needed.\n\n{inert_markers(step['finding'])}")
    gh.close_issue(number, "completed")
    lines = [f"Closed #{number}: {logged(step['reason'])}."]
    if step.get("pull"):
        # The plan after a round that ran out of time found no change is needed.
        try:
            close_pull(gh, step["pull"], f"#{number} closed: its plan found no change is needed.")
            lines.append(f"Closed #{step['pull']} with it.")
        except GitHubError as exc:
            lines.append(f"Could not close #{step['pull']}: {exc}")
    if cfg["close_parent_issues"]:
        # Here it runs at once; the `issues: closed` run that follows finds nothing left.
        lines += close_parents_safely(gh, cfg, number)
    # Issues it blocked may start now, and the scope may be done.
    return lines + request_safely(gh, cfg, workflow, ref, number)


def _part_text(number, mark, key, text, plan):
    """The text of part `key` of the issue `number`: NexKit's part marker, `mark` after it, the
    agent's `text` made inert, and the line that says where the part comes from."""
    return (
        f"<!-- nexkit:part {number} -->\n{mark}{inert_markers(text.strip())}\n\n"
        f"Part {key} of #{number}{plan}, which was too large for one session."
    )


def _file_parts(gh, number, parts, mark, milestone, labels, plan):
    """File `parts` as sub-issues of the issue `number`, in order, with `milestone` and `labels`,
    and give the issues made by key. Each part is a dict {key, title, body, needs, needs_items}:
    its *blocked by* marks go to the parts made here that `needs` names by key, which come
    before it, and to the issues `needs_items` names by number. `mark` follows the part marker,
    and `plan` is the text that links the plan."""
    made = {}
    for part in parts:
        # The agent's text follows the part marker, where the advisory's marker stands, and
        # the record of a plan published before `render_plan` escaped it holds it as the
        # agent wrote it.
        body = _part_text(number, mark, part["key"], part["body"], plan)
        issue = gh.create_issue(part["title"].strip(), body, milestone, labels)
        gh.add_sub_issue(number, issue["id"])
        made[part["key"]] = issue
        for need in part["needs"]:
            if need in made:
                gh.add_blocked_by(issue["number"], made[need]["id"])
        for item in part.get("needs_items") or []:
            gh.add_blocked_by(issue["number"], gh.issue(item)["id"])
    return made


def split(gh, step, now=None):
    """Create the parts of a plan that is too large as sub-issues of the issue, in order,
    with its milestone and labels, and close its superseded pull request."""
    number = step["number"]
    parent = gh.issue(number)
    milestone = (parent.get("milestone") or {}).get("number")
    labels = [label["name"] for label in parent.get("labels") or [] if label.get("name")]
    plan = f" from [its plan]({step['plan_url']})" if step.get("plan_url") else ""
    ghsa = advisory_work(parent)
    mark = f"{DEPENDABOT_PART_PREFIX}{ghsa} -->\n" if ghsa else ""
    filing = []
    for index, part in enumerate(step["parts"], 1):
        # A plan from before parts named their dependencies: each part needs the one before.
        needs = part["depends_on"] if "depends_on" in part else [index - 1] if index > 1 else []
        # Every part's prerequisites are checked before any part is filed, so an error leaves
        # nothing filed. The parts of this split do not exist yet, so GitHub finds no issue for
        # a number that names one.
        items, left = prerequisites(gh, parent, part.get("prerequisites") or [])
        for line in left:
            print(line)
        filing.append(
            {
                "key": index,
                "title": part["title"],
                "body": part["body"],
                "needs": [earlier for earlier in needs if 0 < earlier < index],
                "needs_items": items,
            }
        )
    created = list(_file_parts(gh, number, filing, mark, milestone, labels, plan).values())
    listing = ", ".join(f"#{issue['number']}" for issue in created)
    if step.get("pull"):
        close_pull(gh, step["pull"], f"Superseded by {listing}, the parts of #{number}.")
    text = f"NexKit autopilot split this issue as its plan suggests: {listing}."
    parts = [issue["number"] for issue in created]
    record = {"command": "split", "target": number, "parts": parts}
    _save_record(gh, step, {**record, "split_at": iso(now or datetime.now(UTC))}, text, now)
    return f"Split #{number} into {listing}."


def _revised_part(gh, number, change, plan, why, writer="", cause="", chain=()):
    """Rewrite the part that `change` names, {number, key, title, body}, of the issue `number`, as
    the new plan has it, and say so on the part. A part that is closed, such as a merged one,
    or is not a part that autopilot filed of this issue, is never touched. `why` names the new
    plan and the change that led to it. The comment ends with a part change marker that names
    `number`, `writer`, whose change led to the revision, and the link `cause` to it, which the
    part's own state reads as that writer's change of the part (`part_changes`); without a writer
    it carries no marker, and the part follows nothing. `chain`, the changes that led to the
    re-plan of `number`, top first, as {issue, link} pairs and ending with that re-plan's own
    step, makes the marker carry the steps above `number` and takes `cause` from the last one.
    Returns whether the part changed."""
    part = gh.issue(change["number"])
    if part.get("state") != "open" or not _part_of(part, number):
        return False
    title = change["title"].strip()
    # The part's own markers stay first, then the agent's text, which `inert_markers` keeps from
    # opening any other marker.
    body = _part_text(number, advisory_mark(part), change["key"], change["body"], plan)
    what = [
        name
        for name, found in (("title", title != part["title"]), ("text", body != part.get("body")))
        if found
    ]
    if not what:
        return False
    gh.rewrite_issue(part["number"], title, body)
    text = (
        f"NexKit autopilot rewrote the {' and '.join(what)} of this part: the new plan "
        f"changes it ({why})."
    )
    record = {"parent": number, "writer": writer or "", "cause": cause or "", "what": what}
    chained = None
    if len(chain) >= 2 and chain[-1].get("issue") == number:
        chained = {**record, "cause": chain[-1].get("link") or "", "chain": list(chain[:-1])}
    marker = (
        (chained and part_change_marker(chained))
        or part_change_marker(record)
        or part_change_marker({**record, "cause": ""})
    )
    if marker:
        text += "\n\n" + marker
    else:
        print(
            f"::warning::The change of #{number} that led to the revision names no writer, so "
            f"part #{part['number']} follows no change of it."
        )
    gh.comment(part["number"], text)
    return True


def advisory_mark(issue):
    """The Dependabot marker line that a part of `issue`'s kind keeps after its part marker, or
    ""."""
    ghsa = advisory_work(issue)
    return f"{DEPENDABOT_PART_PREFIX}{ghsa} -->\n" if ghsa else ""


def _dropped_part(gh, number, dropped, why):
    """Close the part `dropped` of the issue `number`, a number, as not planned, unless it has an
    open pull request or an implement run under way, which a person decides. A part that is
    closed, or is not a part that autopilot filed of this issue, is never touched. `why` names the
    new plan and the change that led to it. Returns (kept, closed): whether the part stays open
    for a person, and whether it was closed."""
    part = gh.issue(dropped)
    if part.get("state") != "open" or not _part_of(part, number):
        return False, False
    if gh.open_pulls(branch_for(dropped)) or implementing(gh, dropped):
        gh.comment(
            dropped,
            f"NexKit autopilot keeps this part open: the new plan drops it ({why}), but work "
            "on it is under way. A person decides whether to close it.",
        )
        return True, False
    gh.comment(
        dropped, f"NexKit autopilot closes this part as not planned: the new plan drops it ({why})."
    )
    gh.close_issue(dropped, "not_planned")
    return False, True


def revise(gh, cfg, step, now=None):
    """Carry out a revised split that the engine asked for (`step`, from `host._PlanView.split`):
    rewrite the parts that the new plan changes, file the parts it adds, close the parts it drops
    that have no work under way, and keep the others open. A part that ended is never touched.
    The parent gets a record comment, and the engine is told which parts were filed and which
    kept (`host.parts_revised`). A step that failed partway runs again: a part filed before is
    found by its marker, not filed twice. Returns lines for the job log."""
    from .host import Refused, parts_revised

    number = step["number"]
    parent = gh.issue(number)
    milestone = (parent.get("milestone") or {}).get("number")
    labels = [label["name"] for label in parent.get("labels") or [] if label.get("name")]
    plan = f" from [its plan]({step['plan_url']})" if step.get("plan_url") else ""
    mark = advisory_mark(parent)
    why = _linked(f"the new plan of #{number}", step.get("plan_url"))
    if step.get("cause"):
        why += f", which followed {_linked(f'the change of #{number}', step['cause'])}"
    # The parts that an earlier try filed take the first added keys, in order.
    listed = set(step.get("listed") or [])
    subs = [sub for sub in gh.sub_issues(number) if in_repository(gh, sub)]
    filed = sorted(
        sub["number"] for sub in subs if _part_of(sub, number) and str(sub["number"]) not in listed
    )
    added = step["parts"]
    made = {part["key"]: item for part, item in zip(added, filed, strict=False)}
    siblings = {sub["number"] for sub in subs}
    todo = []
    for part in added[len(made) :]:
        # The issues outside the split that the part names, checked before any part is filed.
        named, left = prerequisites(gh, parent, part.get("prerequisites") or [], siblings)
        for line in left:
            print(line)
        # A part that needs one that an earlier try filed is blocked by it as by any other issue.
        items = [*(part.get("needs_items") or []), *(made[k] for k in part["needs"] if k in made)]
        items += [found for found in named if found not in items]
        needs = [key for key in part["needs"] if key not in made]
        todo.append({**part, "needs": needs, "needs_items": items})
    for key, issue in _file_parts(gh, number, todo, mark, milestone, labels, plan).items():
        made[key] = issue["number"]
    changed = [
        change["number"]
        for change in step["change"]
        if _revised_part(
            gh,
            number,
            change,
            plan,
            why,
            step.get("writer") or "",
            step.get("cause") or "",
            step.get("chain") or [],
        )
    ]
    kept, closed = [], []
    for dropped in step["drop"]:
        stays, ended = _dropped_part(gh, number, dropped, why)
        if stays:
            kept.append(dropped)
        elif ended:
            closed.append(dropped)
    groups = {"changed": changed, "added": sorted(made.values()), "dropped": closed, "kept": kept}
    text = "NexKit autopilot revised the split of this issue as its new plan says."
    for group, numbers in groups.items():
        if numbers:
            text += f"\n- {group.capitalize()}: {', '.join(f'#{n}' for n in numbers)}"
    record = {"command": "split", "target": number, "parts": groups.pop("added"), **groups}
    _save_record(gh, step, {**record, "split_at": iso(now or datetime.now(UTC))}, text, now)
    lines = [f"Revised the split of #{number}."]
    try:
        parts_revised(gh, cfg, number, step["action"], made, kept, write=True)
    except Refused as error:
        lines.append(f"Could not tell the engine about the revised split of #{number}: {error}")
    return lines


def done(gh, cfg, where):
    """Say once that a milestone is done: each open milestone in scope that has issues, all
    of them closed, gets a done notice on its most recently closed issue, mentioning
    `notify`, unless that issue has one from NexKit already. For the milestone scope
    that is the current milestone, which stays current until a person closes it; with
    `null`, any open milestone, while the others go on. It comes from what GitHub shows,
    not from the note of the sweep that a closed issue started, so a sweep that replaced
    that one in the queue says it as well."""
    lines = []
    for milestone in where.get("milestones") or []:
        number = milestone["number"]
        if not milestone.get("closed_issues") or any(
            (issue.get("milestone") or {}).get("number") == number for issue in where["issues"]
        ):
            continue
        try:
            issue = gh.latest_closed_issue(number)
            if not issue or any(
                bot_record(c) and (c.get("body") or "").startswith(DONE)
                for c in gh.comments(issue["number"])
            ):
                continue
            name = f"milestone {milestone.get('title') or number}"
            people = "".join(f"@{login} " for login in cfg["notify"])
            text = f"{DONE}\n{people}NexKit autopilot finished {name}: every issue in it is closed."
            if not where["every"]:
                text += " Close the milestone to let autopilot start on the next one."
            gh.comment(issue["number"], text)
        except GitHubError as exc:
            lines.append(f"Could not say whether milestone {number} is done: {exc}")
            continue
        lines.append(f"Autopilot finished {name}.")
    return lines


# -- changes after the merge or the close ---------------------------------------------


def _pull_url(gh, pull):
    """The link to the pull request `pull` on this GitHub server."""
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    return pull.get("html_url") or f"{server}/{gh.repository}/pull/{pull['number']}"


def _after_close_candidates(gh, now):
    """The issues that closed in the last `AFTER_CLOSE_DAYS` days and that a change after the
    merge or the close may concern, as a list of dicts {number, pull, cutoff}, oldest number
    first. `pull` is the merged pull request of NexKit's branch for the issue, as `list_pulls`
    shows it, or None. `cutoff` is the earlier of the merge and the close: a change at or after
    it was not carried on. An issue and a pull request that were last updated at or before the
    later of the two have no change to read, so a sweep reads no comment of them. It reads one
    page of the pull requests that changed last and one of the issues, so on a busy repository
    it can miss an older one."""
    since = now - timedelta(days=AFTER_CLOSE_DAYS)
    pulls = {}
    for pull in gh.list_pulls("closed", limit=100):
        number = issue_from_branch((pull.get("head") or {}).get("ref"))
        merged = parse_iso(pull.get("merged_at"))
        repo = ((pull.get("head") or {}).get("repo") or {}).get("full_name")
        if number is None or repo != gh.repository or merged is None or merged < since:
            continue
        if number not in pulls or merged > parse_iso(pulls[number]["merged_at"]):
            pulls[number] = pull
    issues = {i["number"]: i for i in gh.closed_issues(iso(since)) if i.get("closed_at")}
    issues = {
        n: i
        for n, i in issues.items()
        if (closed := parse_iso(i["closed_at"])) is not None and closed >= since
    }
    for number in pulls:
        if number not in issues:
            issue = gh.issue(number)
            if issue.get("state") == "closed":
                issues[number] = issue
    found = []
    for number, issue in sorted(issues.items()):
        pull = pulls.get(number)
        times = [parse_iso(pull["merged_at"])] if pull else []
        times += [parse_iso(issue["closed_at"])] if issue.get("closed_at") else []
        times = [t for t in times if t is not None]
        if not times:
            continue
        cutoff, settled = min(times), max(times)
        updated = [parse_iso(i.get("updated_at")) for i in (issue, pull) if i]
        if all(u is not None and u <= settled for u in updated):
            continue
        found.append({"number": number, "pull": pull, "cutoff": cutoff})
    return found


def _linked(text, url):
    return f"[{text}]({url})" if url else text


def after_close_changes(gh, comments, cutoff, number=None):
    """The changes of writers on a thread, whose comments are `comments`, at or after
    `cutoff`, a time: the work was merged or closed by then, so nothing carried them on. They
    are dicts {name, at, login, text}, `text` being how the reply names the change: a link and
    the writer's login, none of the change's own words. They are the comments of someone who
    can write and is no bot, other than `/nexkit` commands, whose own run answers them, the
    edits of those comments (`comment_changes`) and, with `number`, the issue's number, the
    edits of its title and text (`issue_changes`) and of its plan (`plan_edit`)."""
    after = iso(cutoff)
    found = []
    for comment in comments:
        login = (comment.get("user") or {}).get("login") or ""
        posted = parse_iso(comment.get("created_at"))
        if (
            posted is None
            or posted < cutoff
            or by_bot(comment)
            or (comment.get("user") or {}).get("type") == "Bot"
            or parse_command(comment.get("body"))[0] is not None
            or not _counts(gh, login)
        ):
            continue
        text = _linked("a comment", comment.get("html_url")) + f" by `{login}`"
        found.append(
            {
                "name": f"comment-{comment['id']}",
                "at": comment["created_at"],
                "login": login,
                "text": text,
            }
        )
    for change in comment_changes(gh, comments, after):
        text = _linked("an edit of a comment", change["url"]) + f" by `{change['login']}`"
        found.append({**{k: change[k] for k in ("name", "at", "login")}, "text": text})
    if number is not None:
        for change in issue_changes(gh, number, after):
            what = "text" if change["what"] == "text" else "title"
            text = f"an edit of the issue's {what} by `{change['login']}`"
            found.append({**{k: change[k] for k in ("name", "at", "login")}, "text": text})
        change = plan_edit(gh, comments)
        if change and (parse_iso(change["at"]) or cutoff) >= cutoff:
            text = _linked("an edit of the plan", change["comment"].get("html_url"))
            text += f" by `{change['login']}`"
            found.append({**{k: change[k] for k in ("name", "at", "login")}, "text": text})
    return sorted(found, key=lambda change: (parse_iso(change["at"]), change["name"]))


def _answered(comments):
    """The names of the changes that the after-close replies among `comments` answered. Only a
    reply that no one changed counts (`bot_record`), so a person's edit of one voids it."""
    names = set()
    for comment in comments:
        body = comment.get("body") or ""
        match = AFTER_CLOSE_PATTERN.match(body)
        if not bot_record(comment) or not match:
            continue
        try:
            listed = json.loads(base64.b64decode(match.group(1)))
        except ValueError:
            continue
        if isinstance(listed, list):
            names.update(n for n in listed if isinstance(n, str))
    return names


def _after_close_text(changes, pull_url):
    """The reply to the `changes` after the work merged in the pull request at `pull_url`, or
    closed without a merge when it is None. It holds links and logins only."""
    names = [c["text"] for c in changes]
    listing = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    marker = (
        AFTER_CLOSE_PREFIX
        + base64.b64encode(json.dumps(sorted(c["name"] for c in changes)).encode()).decode()
        + " -->"
    )
    when = (
        f"{pull_url} had already merged before it."
        if pull_url
        else "This issue had already closed before it."
    )
    return (
        f"{marker}\nNexKit did not carry on {listing}. {when} If it asks for a change, "
        "open a new issue for it and link this one. NexKit carries a change on only while "
        "the work is open."
    )


def after_close(gh, cfg, now=None):
    """Reply once to each change that a writer made to an issue, its plan or its pull request
    after the pull request merged or the issue closed, on an issue that closed in the last
    `AFTER_CLOSE_DAYS` days and that NexKit worked on: a merged pull request of its branch or
    a run comment. The reply goes on the thread of the change, says that the work had merged
    or closed and that a new issue should carry the change, and starts nothing. A sweep posts
    at most one reply for a thread, which names every change not answered yet, and its record
    names them, so that each gets one reply. Someone who cannot write and a bot make no
    change that counts (`after_close_changes`). Returns lines for the log."""
    now = now or datetime.now(UTC)
    lines = []
    try:
        candidates = _after_close_candidates(gh, now)
    except GitHubError as exc:
        return [f"Could not look for changes after a merge or a close: {exc}"]
    for candidate in candidates:
        number, pull = candidate["number"], candidate["pull"]
        try:
            issue_thread = gh.comments(number)
            if not pull and not any(True for _ in run_comments(issue_thread)):
                continue
            threads = [(number, issue_thread, number)]
            if pull:
                threads.append((pull["number"], gh.comments(pull["number"]), None))
            for thread, comments, issue in threads:
                changes = after_close_changes(gh, comments, candidate["cutoff"], issue)
                answered = _answered(comments)
                changes = [c for c in changes if c["name"] not in answered]
                if not changes:
                    continue
                url = _pull_url(gh, pull) if pull else None
                if url:
                    url = _linked(f"#{pull['number']}", url)
                gh.comment(thread, _after_close_text(changes, url))
                lines.append(
                    f"Told #{thread} that its {len(changes)} change(s) after the "
                    f"{'merge' if pull else 'close'} were not carried on."
                )
        except GitHubError as exc:
            lines.append(f"Could not look for changes to #{number} after its merge or close: {exc}")
    return lines


# -- the default branch's CI ----------------------------------------------------------


def ci_workflow(issue):
    """The workflow a bug issue that autopilot opened for a CI failure is about, or None."""
    match = CI_BUG.match(issue.get("body") or "")
    return match.group(1) if match and is_bot(author(issue)) else None


def flaky_workflow(issue):
    """The workflow an issue that autopilot opened for flaky runs is about, or None."""
    match = CI_FLAKY.match(issue.get("body") or "")
    return match.group(1) if match and is_bot(author(issue)) else None


def flaky_failure(issue):
    """The key of the failure an issue that autopilot opened for flaky runs is about; None
    for one from NexKit 4.3.0, which holds every failure of its workflow, and for others."""
    match = CI_FLAKY.match(issue.get("body") or "")
    return match.group(2) if match and is_bot(author(issue)) else None


def flaky_test_key(issue):
    """The key of the test an issue that autopilot opened for flaky runs is about, built from
    the test's name and file; None for one whose marker holds no test key, and for others."""
    match = CI_FLAKY.match(issue.get("body") or "")
    return match.group(3) if match and is_bot(author(issue)) else None


def dependabot_advisory(issue):
    """The id of the Dependabot advisory an issue that autopilot opened is about, or None."""
    match = DEPENDABOT.match(issue.get("body") or "")
    return match.group(1) if match and is_bot(author(issue)) else None


def advisory_work(issue):
    """The id of the advisory that an issue autopilot opened, or a part of it, is about, or
    None."""
    match = DEPENDABOT_PART.match(issue.get("body") or "")
    part = match.group(1) if match and is_bot(author(issue)) else None
    return dependabot_advisory(issue) or part


def label_own(gh):
    """Add its label (`own_label`) to each open issue that NexKit opened for a CI failure,
    an advisory or flaky runs and that lacks it, such as one from before NexKit labelled
    them. Returns lines for the log."""
    lines = []
    try:
        for issue in nexkit_issues(gh, "open"):
            label = own_label(issue)
            if label and not _labeled(issue, label):
                gh.add_labels(issue["number"], [label])
                lines.append(f"Labelled #{issue['number']} `{label}`.")
    except GitHubError as exc:
        lines.append(f"Could not label NexKit's issues: {exc}")
    return lines


def nexkit_issues(gh, state="all", since=None):
    """The issues NexKit opened as its App, newest first."""
    found = {
        issue["number"]: issue
        for login in sorted(BOT_LOGINS)
        for issue in gh.issues_by(login, ISSUES_LIMIT, state, since)
    }
    return sorted(found.values(), key=lambda issue: -issue["number"])


def ci_issues(gh, since):
    """The issues autopilot opened that can hold a record a sweep needs, newest first:
    every open one, and every one updated since `since`. A record of a run created since
    then was written after the run started, so its issue was updated since then too,
    however many issues and pull requests NexKit opened after it."""
    found = {i["number"]: i for i in nexkit_issues(gh, "open")}
    for issue in nexkit_issues(gh, since=iso(since)):
        found.setdefault(issue["number"], issue)
    return sorted(found.values(), key=lambda issue: -issue["number"])


def _ci_records(gh, workflow, issues):
    """What the issues that autopilot opened for `workflow`, open or closed, hold: the
    open bug issue, the latest closed bug issue, the open and the latest closed issue of each
    flaky failure, the commits
    bug issues report, the attempts recorded for each run, and for each run a bug issue
    reports, that issue's number. `issues` comes from `ci_issues`."""
    found = {"bug": None, "open": {}, "closed": {}, "shas": set(), "seen": {}, "reporter": {}}
    found["closed_bug"] = None
    # A failed step's issue, whichever workflow opened it (see `_issue_of`).
    found.update(any_open={}, any_closed={})
    # A test's issue, whichever workflow or check opened it, and the "run.attempt" of the runs
    # recorded on each issue whose texts are read, by its number.
    found.update(any_test_open={}, any_test_closed={}, runs_of={})
    # Newest first, so the first issue found for a failure is its latest.
    for issue in issues:
        state = "open" if issue.get("state") == "open" else "closed"
        if flaky_failure(issue):
            found["any_" + state].setdefault(flaky_failure(issue), issue)
        if flaky_test_key(issue):
            found["any_test_" + state].setdefault(flaky_test_key(issue), issue)
        bug = ci_workflow(issue) == workflow
        if not bug and flaky_workflow(issue) != workflow:
            continue
        if bug and state == "open" and found["bug"] is None:
            found["bug"] = issue
        elif bug and state == "closed" and found["closed_bug"] is None:
            found["closed_bug"] = issue
        elif not bug and flaky_failure(issue):
            found[state].setdefault(flaky_failure(issue), issue)
        texts = [issue.get("body") or ""]
        texts += [c.get("body") or "" for c in gh.comments(issue["number"]) if bot_record(c)]
        runs = found["runs_of"].setdefault(issue["number"], set())
        for text in texts:
            if bug:
                found["shas"].update(CI_SHA.findall(text))
            match = CI_RUNS.search(text)
            for item in match.group(1).split() if match else ():
                run_id, _, attempt = item.partition(".")
                if not (run_id.isdigit() and attempt.isdigit()):
                    continue
                found["seen"].setdefault(int(run_id), set()).add(int(attempt))
                runs.add(f"{int(run_id)}.{int(attempt)}")
                if bug:
                    found["reporter"].setdefault(int(run_id), issue["number"])
    return found


def _runs_marker(run, attempts):
    items = " ".join(f"{run['id']}.{attempt}" for attempt in sorted(attempts))
    return f"{CI_RUNS_PREFIX}{items} -->"


def _failed_jobs(gh, run, attempt, failed_jobs=None, known=None):
    """Each failed job of an attempt, so the issue holds what an agent needs: its line, with
    its link and failed steps, a line for each failure its error annotations name, and the
    excerpt of its log (see `_log_excerpt`). With `failed_jobs`, each failed job's name,
    failed commands and the tests its error annotations name are added to it."""
    jobs = []
    for job in gh.attempt_jobs(run["id"], attempt):
        if job.get("conclusion") not in FAILED:
            continue
        steps = [s.get("name") for s in job.get("steps") or [] if s.get("conclusion") in FAILED]
        names = ", ".join(textutil.inline(name) for name in steps if name)
        failed = f": {names}" if steps else ""
        link = f"[{job.get('name')}]({job['html_url']})" if job.get("html_url") else job.get("name")
        notes = gh.check_run_annotations(job["id"]) if job.get("id") else []
        named = [found for found in (_annotated(link, note) for note in notes) if found]
        log = _job_log(gh, job)
        if failed_jobs is not None:
            tests = [name for name in map(_annotated_test, notes) if name]
            failed_jobs.append(
                {
                    "job": job.get("name"),
                    "commands": failed_commands(log),
                    "tests": list(dict.fromkeys(tests)),
                }
            )
        excerpt = _log_excerpt(log)
        if excerpt and job.get("html_url"):
            excerpt["url"] = job["html_url"]
        jobs.append(
            {
                "line": f"- {link}{failed}",
                "notes": [
                    _indented(found["line"].replace(f"- {link}: ", "- ", 1)) for found in named
                ],
                "log": excerpt,
            }
        )
    return jobs


def _indented(text):
    """`text` with every line, not only the first, two spaces deeper: a note under its job."""
    return "\n".join("  " + line if line else line for line in text.split("\n"))


# The lines of a failed job's log that a CI bug issue shows, at most this many characters.
LOG_LINES = 30
LOG_CHARS = 4000
# Starts a log line that is longer than the room for its excerpt, so it is shown by its end.
LOG_LINE_CUT = "[the start of this line is cut; the job's whole log holds it] "
TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")
# A job's log in steps, as the runner writes it: each of the job's steps starts with a group
# `Run` and its command or action, which a composite action's own steps do too; then come
# the post steps, the first starting with `Post job cleanup.`, or else the job's cleanup.
# Each line may start with its time.
LOG_STAMP = r"^(?:\d{4}-\d\d-\d\dT[\d:.]+Z )?"
LOG_STARTS = re.compile(LOG_STAMP + r"##\[group\]Run ", re.M)
LOG_POST = re.compile(
    LOG_STAMP + r"(?:Post job cleanup\.|Cleaning up orphan processes)[ \t\r]*$", re.M
)
# What a failed step ends with: its command failed or ran out of time, else any error.
LOG_ERRORS = (
    re.compile(LOG_STAMP + LOG_FAILED.pattern, re.M),
    re.compile(LOG_STAMP + r"##\[error\]", re.M),
)
# What a CI bug issue says it shows of a job's log, by what `_failed_output` found.
LOG_SHOWN = {
    "step": "The end of its failed step's output",
    "post": "Its failed step is not found in its log, so this is the end of its log before "
    "the post steps",
    "none": "Its failed step is not found in its log, so this is the end of its log",
    "log": "The end of its log",
}


def _job_log(gh, job):
    """A failed job's log as text, or "" when GitHub has none."""
    if not job.get("id"):
        return ""
    try:
        raw = gh.job_log(job["id"])
    except GitHubError:
        return ""
    return raw.decode("utf-8", errors="replace")


def command_line(command):
    """The first line of a command, on one line: what a job's log names a step by, and
    what a check is compared by."""
    lines = [line for line in str(command or "").splitlines() if line.strip()]
    return " ".join(lines[0].split()) if lines else ""


def failed_commands(log):
    """The command of each `run` step whose process failed or ran out of time, from a
    job's log, by the first line of the command, as the log starts the step with it."""
    found, current = [], ""
    for raw in log.lstrip("\ufeff").splitlines():
        line = TIMESTAMP.sub("", raw).strip()
        step = LOG_STEP.match(line)
        if step:
            current = command_line(step.group(1))
        elif current and LOG_FAILED.match(line) and current not in found:
            found.append(current)
    return found


def _failed_output(log):
    """The part of a failed job's log that its issue shows the end of, and which part it is
    (a key of `LOG_SHOWN`). From the log's steps: the first step whose command failed or ran
    out of time, else the first with an error; without either, the log before the post
    steps. A log without steps is shown whole. The end of a log that `LOG_CUT` starts is
    the end of a step whose start was cut."""
    cut = log.startswith(LOG_CUT.decode())
    log = log.removeprefix(LOG_CUT.decode()).lstrip("\ufeff")
    starts = [found.start() for found in LOG_STARTS.finditer(log)]
    if cut and starts[:1] != [0]:
        starts.insert(0, 0)
    if not starts:
        return log, "log"
    post = LOG_POST.search(log, starts[0])
    end = post.start() if post else len(log)
    bounds = [start for start in starts if start < end] + [end]
    for error in LOG_ERRORS:
        for start, stop in zip(bounds, bounds[1:], strict=False):
            if error.search(log, start, stop):
                return log[start:stop], "step"
    return log[:end], "post" if post else "none"


def _log_excerpt(log):
    """What a CI bug issue shows of a failed job's log: {"what": what it is, "text": the end
    of the output of its failed step (see `_failed_output`), redacted}, or None."""
    part, shown = _failed_output(log)
    text = _log_tail(part)
    if not text:
        return None
    cut = ""
    if log.startswith(LOG_CUT.decode()):
        cut = f", from the last {DOWNLOAD_LIMIT // 1_000_000} MB of its log, which NexKit cut"
    return {"what": f"{LOG_SHOWN[shown]}{cut}", "text": text}


def _line_tail(text, chars):
    """The end of `text`, at most `chars` characters, starting at a line: whole lines, or
    else, when even the last line is longer than `chars`, its end after `LOG_LINE_CUT`. The
    length never decreases as `chars` grows."""
    if chars <= 0:
        return ""
    if len(text) <= chars:
        return text
    if text[-chars - 1] == "\n":
        return text[-chars:]
    tail = text[-chars:]
    if "\n" in tail:
        return tail.split("\n", 1)[1]
    room = chars - len(LOG_LINE_CUT)
    return LOG_LINE_CUT + text[-room:] if room >= 1 else ""


def _log_tail(log):
    """The last lines of a failed job's log, whole, at most `LOG_CHARS` characters, redacted.
    A line longer than that shows its end (see `_line_tail`)."""
    text = log[-LOG_CHARS * 4 :]
    lines = text.splitlines()
    if len(text) < len(log) and len(lines) > 1:
        # The slice began inside a line.
        lines = lines[1:]
    lines = [TIMESTAMP.sub("", line).rstrip() for line in lines]
    lines = [line for line in lines if line.strip()][-LOG_LINES:]
    return _line_tail(Redactor()("\n".join(lines)), LOG_CHARS)


def _excerpt_lines(excerpt, chars=LOG_CHARS):
    """A log's excerpt, at most its last `chars` characters, indented under its job, and the
    link to the job's whole log; none without an excerpt or `chars`."""
    shown = _line_tail(excerpt["text"], chars) if excerpt else ""
    if not shown.strip():
        return []
    # A line of the log that holds backticks stays whole inside a longer fence.
    fence = textutil.fence(shown)
    lines = [f"  {line}" for line in shown.splitlines()]
    out = ["", f"  {excerpt['what']}:", "", f"  {fence}text", *lines, f"  {fence}", ""]
    if excerpt.get("url"):
        out += [f"  [The job's whole log]({excerpt['url']})", ""]
    return out


def _failed_attempts(gh, run, attempts):
    """The attempts among `attempts` that failed. The latest attempt is the run itself."""
    latest = run.get("run_attempt") or 1
    failed = []
    for attempt in attempts:
        found = run if attempt == latest else gh.run_attempt(run["id"], attempt) or {}
        if found.get("conclusion") in FAILED:
            failed.append(attempt)
    return failed


def _failures(gh, run, failed, failed_jobs=None, known=None):
    """Each failed attempt: its linked line and its failed jobs (see `_failed_jobs`), else
    what its jobless line says. With `failed_jobs`, the failed jobs of the latest failed
    attempt and their failed commands are added to it."""
    attempts = []
    for attempt in failed:
        url = f"{run.get('html_url')}/attempts/{attempt}"
        found = failed_jobs if attempt == failed[-1] else None
        jobs = _failed_jobs(gh, run, attempt, found, known)
        none = "" if jobs else _jobless_line(gh, known, run, attempt)
        attempts.append({"line": f"Attempt [{attempt}]({url}):", "jobs": jobs, "none": none})
    return attempts


def _failure_lines(attempts, chars=LOG_CHARS, notes=None, jobs=None):
    """The lines of each failed attempt and its failed jobs: each job's log excerpt at most
    `chars` characters, and with `notes` and `jobs`, at most that many error annotations
    for each job and failed jobs for each attempt."""
    lines = []
    for attempt in attempts:
        lines += ["", attempt["line"]]
        shown = attempt["jobs"][:jobs] if jobs is not None else attempt["jobs"]
        for job in shown:
            kept = job["notes"][:notes] if notes is not None else job["notes"]
            lines += [job["line"], *kept]
            if len(kept) < len(job["notes"]):
                more = len(job["notes"]) - len(kept)
                lines.append(f"  - {more} more error annotations; see the job.")
            lines += _excerpt_lines(job["log"], chars)
        if len(shown) < len(attempt["jobs"]):
            more = len(attempt["jobs"]) - len(shown)
            lines.append(f"- {more} more failed jobs; see the attempt.")
        if attempt["none"]:
            lines.append(attempt["none"])
    return lines


def _most(fits, low, high):
    """The largest value from `low` to `high` that `fits`, or None when `low` does not."""
    if not fits(low):
        return None
    while low < high:
        middle = (low + high + 1) // 2
        low, high = (middle, high) if fits(middle) else (low, middle - 1)
    return low


def _failed_marker(run, failed_jobs):
    record = {"run": run["id"], "jobs": failed_jobs}
    data = base64.b64encode(json.dumps(record, sort_keys=True).encode()).decode()
    return f"{CI_FAILED_PREFIX}{data} -->"


def _failure_text(gh, workflow, run, branch, known=None, room=None):
    """A red branch's report of a run: each failed attempt with its failed jobs, then the
    markers NexKit reads back. With `room`, at most that many characters, the markers kept
    whole: what does not fit shortens first the jobs' log excerpts, each to the same length
    at most, then each job's list of error annotations, then each attempt's list of failed
    jobs, and the report says so."""
    sha = run.get("head_sha") or ""
    attempts = range(1, (run.get("run_attempt") or 1) + 1)
    failed_jobs = []
    failures = _failures(gh, run, _failed_attempts(gh, run, attempts), failed_jobs, known)
    markers = [
        f"{CI_SHA_PREFIX}{sha} -->",
        _failed_marker(run, failed_jobs),
        _runs_marker(run, attempts),
    ]
    intro = (
        f"[`{workflow}` failed]({run.get('html_url')}) on `{branch}` at {sha}, also when "
        "run again. Failed jobs and steps of each failed attempt:"
    )

    def text(chars=LOG_CHARS, notes=None, jobs=None):
        lines = _failure_lines(failures, chars, notes, jobs)
        note = _shortened(chars, notes, jobs)
        return "\n".join([intro, *lines, *(["", note] if note else []), "", *markers])

    def fits(**shortened):
        return len(text(**shortened)) <= room

    if room is None or fits():
        return text()
    chars = _most(lambda chars: fits(chars=chars), 0, LOG_CHARS - 1)
    if chars is not None:
        return text(chars)
    jobs = [job for attempt in failures for job in attempt["jobs"]]
    most = max((len(job["notes"]) for job in jobs), default=0)
    notes = _most(lambda notes: fits(chars=0, notes=notes), 0, max(most - 1, 0))
    if notes is not None:
        return text(0, notes)
    most = max((len(attempt["jobs"]) for attempt in failures), default=0)
    jobs = _most(lambda jobs: fits(chars=0, notes=0, jobs=jobs), 0, max(most - 1, 0))
    return text(0, 0, jobs or 0)


def _shortened(chars, notes, jobs):
    """What a red branch's report says it shortened (see `_failure_text`), or "" when it is
    whole."""
    if (chars, notes, jobs) == (LOG_CHARS, None, None):
        return ""
    cuts = [
        f"each log excerpt shows at most its last {chars:,} characters"
        if chars
        else "the log excerpts are left out"
    ]
    if notes is not None:
        cuts.append(
            f"each job lists at most {notes} error annotations"
            if notes
            else "the error annotations are left out"
        )
    if jobs is not None:
        cuts.append(
            f"each attempt lists at most {jobs} failed jobs" if jobs else "the jobs are left out"
        )
    return (
        f"This report is shortened to fit GitHub's limit on a text's length: {'; '.join(cuts)}. "
        "The links of the run, its attempts and its jobs lead to all of it, with the jobs' "
        "whole logs."
    )


def _key_text(text, size=200):
    """`text` on one line, without backticks, at most `size` characters: only for the identity
    keys of CI failures, which stay the same so an open issue still matches its failure, and
    for what is compared with them. What a person reads is shown whole (`textutil.inline`,
    `textutil.shown`)."""
    text = " ".join(str(text or "").split()).replace("`", "'")
    return text if size is None or len(text) <= size else text[: size - 1] + "…"


def _quoted(text):
    """A whole name in double quotes, on one line, for an issue title."""
    text = " ".join(str(text or "").split()).replace("`", "'").replace('"', "'")
    return f'"{text}"'


def _test_subject(title, path, place):
    """What an annotation's title or place names in an issue title: the test, by the last
    segment of its title and its file name, else the file and line."""
    if title:
        name = CI_TEST_SEGMENT.split(" ".join(title.split()))[-1]
        where = f" in {posixpath.basename(path)}" if path else ""
        return {"kind": "test", "name": name, "subject": f"Test {_quoted(name)}{where}"}
    line = place.removeprefix(path).removeprefix(":")
    subject = f"Line {line} of {path}" if line else path
    return {"kind": "place", "name": place, "subject": subject}


def ci_title(failure, branch, whole=False):
    """The title of a flaky failure's issue: what fails, where, and how often."""
    if failure["kind"] == "start":
        return _fit(f"{failure['subject']} does not start at times on {branch}", whole)
    if failure["kind"] == "run":
        return _fit(f"{failure['subject']} on {branch}", whole)
    return _fit(f"{failure['subject']} fails at times on {branch}", whole)


def red_title(workflow, failures, branch, whole=False):
    """The title of a red branch's bug issue, from the failures of its latest attempt."""
    failures = list({failure["key"]: failure for failure in failures}.values())
    if len(failures) == 1:
        [failure] = failures
        verb = "does not start" if failure["kind"] == "start" else "fails"
        return _fit(f"{failure['subject']} {verb} on {branch}", whole)
    kinds = {failure["kind"] for failure in failures}
    if len(failures) > CI_TITLE_FAILURES or len(kinds) > 1 or kinds & {"place", "start"}:
        return _fit(f"{workflow} fails in {len(failures)} ways on {branch}", whole)
    names = [_quoted(failure["name"]) for failure in failures]
    listed = f"{', '.join(names[:-1])} and {names[-1]}"
    return _fit(f"{kinds.pop().capitalize()}s {listed} in {workflow} fail on {branch}", whole)


def _fit(title, whole=False):
    """`title` as it is, or cut at the last word boundary to end, with a note that says so,
    within GitHub's limit. With `whole`, never cut."""
    if whole or len(title) <= CI_TITLE:
        return title
    room = CI_TITLE - len(CI_TITLE_CUT)
    cut = title[: room + 1].rsplit(" ", 1)[0] or title[:room]
    return cut[:room].rstrip() + CI_TITLE_CUT


def _title_lead(title, whole):
    """The lines that open the body of an issue whose `title` was cut: the `whole` title,
    quoted so that it mentions nobody and opens no marker. Nothing when it fits."""
    if title == whole:
        return ""
    quoted = textutil.shown(whole)
    if quoted.startswith("\n"):
        # A fence must start a line, so a block never follows the colon on its line.
        return "The whole title:" + quoted.rstrip() + "\n\n"
    return f"The whole title: {quoted}\n\n"


def _key(*parts):
    """The key of a failure in its issue's marker."""
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def _then(span):
    """What follows `: ` or `:` in a list item for a text that `textutil.shown` made with
    indent 2: a code span after `: `, a block on the lines after the colon."""
    return f":{span.rstrip(chr(10))}" if span.startswith("\n") else f": {span}"


def _annotated(link, note):
    """The failure an error annotation of a failed job names: its title, such as a test's
    name, else its file and line; None for an annotation of the workflow itself. Only its key
    comes from `_key_text`, so an open issue still matches; its subject and its line show the
    title, the path, the place and the message whole."""
    message = _key_text(note.get("message"))
    if note.get("annotation_level") != "failure" or CI_GENERIC.match(message):
        return None
    path = _key_text(note.get("path"))
    if path == ".github" or path.startswith(".github/workflows/"):
        path = ""
    place = f"{path}:{note['start_line']}" if path and note.get("start_line") else path
    name = _key_text(note.get("title")) or place
    if not name:
        return None
    # What a person reads, whole: only the key keeps the cut `name` and `place`.
    whole_path = " ".join(str(note.get("path") or "").split()) if path else ""
    whole_place = whole_path
    if whole_path and note.get("start_line"):
        whole_place = f"{whole_path}:{note['start_line']}"
    whole_name = " ".join(str(note.get("title") or "").split()) or whole_place
    shown_names = dict.fromkeys((whole_name, whole_place))
    names = ", ".join(textutil.inline(text) for text in shown_names if text)
    title = " ".join(str(note.get("title") or "").split()).replace("`", "'")
    title_path = whole_path.replace("`", "'")
    title_place = whole_place.replace("`", "'")
    raw = str(note.get("message") or "").strip()
    failure = {
        "key": _key("annotation", name),
        **_test_subject(title, title_path, title_place),
        "about": f"{textutil.inline(whole_name)} failed",
        "line": f"- {link}: {names}" + (_then(textutil.shown(raw, 2)) if raw else ""),
    }
    if test := _annotated_test(note):
        failure["test_key"] = _key("test", test)
    return failure


def _annotated_test(note):
    """The test an error annotation of a failed job names, as `checks.test_name` names it
    for comparing with a pull request's JUnit results, or "": its title, with its file."""
    message = " ".join(str(note.get("message") or "").split())
    if note.get("annotation_level") != "failure" or CI_GENERIC.match(message):
        return ""
    path = str(note.get("path") or "")
    if path == ".github" or path.startswith(".github/workflows/"):
        path = ""
    return test_name(note.get("title"), path)


def _job_failure(workflow, job, link, error=""):
    """The failure of a failed job without an annotation that names one: its job and its
    first failed step. A failed step is keyed by the step and `error`, the message of the
    job's first error annotation, not by the job: the same step failing the same way in
    several jobs or workflows, such as a download that a host refused, is one failure."""
    name = _key_text(job.get("name"))
    shown_name = textutil.inline(job.get("name"))
    failed = [s.get("name") for s in job.get("steps") or [] if s.get("conclusion") in FAILED]
    failed = [step for step in failed if _key_text(step)]
    steps = [_key_text(step) for step in failed]
    as_job = {
        "kind": "job",
        "name": job.get("name"),
        "subject": f"Job {_quoted(job.get('name'))} in {workflow}",
    }
    if not steps:
        return {
            "key": _key("job", name),
            **as_job,
            "about": f"job {shown_name} failed",
            "line": f"- {link}",
        }
    # A step named like its job, such as the only step of a job, is named as the job.
    if steps[0].casefold() == name.casefold():
        subject = as_job
    else:
        what = f"Step {_quoted(failed[0])} of job {_quoted(job.get('name'))} in {workflow}"
        subject = {"kind": "step", "name": failed[0], "subject": what}
    about = f"step {textutil.inline(failed[0])} failed"
    about += f" with {textutil.inline(error)}" if error else ""
    return {
        "key": _key("step", steps[0], _key_text(error)),
        "shared": True,
        "step": failed[0],
        "jobs": [job.get("name")],
        **subject,
        "about": about,
        "line": f"- {link}: {', '.join(textutil.inline(step) for step in failed)}",
    }


def _first_error(notes):
    """The message of a failed job's first error annotation, as it is, or "". The runner's
    own "Process completed with exit code" says nothing about the failure."""
    for note in notes:
        message = _key_text(note.get("message"))
        if note.get("annotation_level") == "failure" and not CI_GENERIC.match(message):
            return str(note.get("message") or "")
    return ""


def _merged(found, item, workflow):
    """Add `item` to `found`, {key: failure}: a failed step already there from another job
    gets the job's lines, and names the step and how many jobs it failed in."""
    failure = found.get(item["key"])
    if failure is None:
        found[item["key"]] = {**item, "jobs": list(item.get("jobs") or [])}
        return found[item["key"]]
    for job in item.get("jobs") or []:
        if job not in failure["jobs"]:
            failure["jobs"].append(job)
    if failure.get("shared") and len(failure["jobs"]) > 1:
        count = len(failure["jobs"])
        what = f"Step {_quoted(failure['step'])} in {count} jobs of {workflow}"
        failure.update(kind="step", name=failure["step"], subject=what)
    return failure


def _attempt_failures(gh, workflow, run, attempt, known=None):
    """The failures of one failed attempt, in the order of its jobs. A step that failed the
    same way in several jobs is one failure, with a line for each job."""
    found = {}
    for job in gh.attempt_jobs(run["id"], attempt):
        if job.get("conclusion") not in FAILED:
            continue
        link = f"[{job.get('name')}]({job['html_url']})" if job.get("html_url") else job.get("name")
        notes = gh.check_run_annotations(job["id"]) if job.get("id") else []
        named = [failure for failure in (_annotated(link, note) for note in notes) if failure]
        for item in named or [_job_failure(workflow, job, link, _first_error(notes))]:
            failure = _merged(found, {**item, "lines": []}, workflow)
            if item["line"] not in failure["lines"]:
                failure["lines"].append(item["line"])
    if found:
        return list(found.values())
    line = _jobless_line(gh, known, run, attempt)
    return [
        {
            "key": _key("start"),
            "kind": "start",
            "name": workflow,
            "subject": workflow,
            "about": (
                "no job failed, because GitHub never created some of the jobs or the run "
                "failed before any job did, also when NexKit ran it again"
            ),
            "line": line,
            "lines": [line],
        }
    ]


def _flaky_failures(gh, workflow, run, unseen, known=None):
    """The failures of the attempts among `unseen` that failed, each once, with its lines
    for each attempt it failed in; empty when none of them failed."""
    found = {}
    for attempt in _failed_attempts(gh, run, unseen):
        for item in _attempt_failures(gh, workflow, run, attempt, known):
            failure = _merged(found, {**item, "attempts": {}}, workflow)
            lines = failure["attempts"].setdefault(attempt, [])
            lines += [line for line in item["lines"] if line not in lines]
    return list(found.values())


def _run_failure(workflow, run, failures):
    """The failures of one run that would open too many issues, as one failure of the run."""
    attempts = {}
    for failure in failures:
        for attempt, lines in failure["attempts"].items():
            attempts.setdefault(attempt, []).extend(lines)
    count = len(failures)
    return {
        "key": _key("run", str(run["id"])),
        "kind": "run",
        "name": str(run["id"]),
        "subject": f"Run {run['id']} of {workflow} failed in {count} ways at once",
        "about": (
            f"{count} failures without an issue showed at once, more than NexKit opens issues "
            "for, so they likely have one cause, such as the runner or a service"
        ),
        "attempts": dict(sorted(attempts.items())),
    }


def _flaky_run_failure(source, run, branch, new):
    """The new flaky tests of one run that would open too many issues, as one failure of the run."""
    count = len(new)
    return {
        **_run_failure(source, run, new),
        "subject": f"Run {run['id']} of {source} ran {count} flaky tests again at once",
        "about": f"{count} tests failed and then passed when run again",
        "intro": (
            f"Tests of `{source}` on `{branch}` that failed and then passed when it ran "
            f"them again: {count} new ones showed in one run, more than NexKit opens "
            "issues for, so they likely have one cause, such as the runner or a "
            "service. Each record names the commit, the run and each test with its "
            "first error; later records follow as comments."
        ),
    }


def _flaky_text(workflow, run, branch, failure, unseen):
    """The record of a failure in a run that passed only when run again, or that failed and
    a newer run overtook, for the run's attempts in `unseen`."""
    link = f"[A run of `{workflow}`]({run.get('html_url')}) on `{branch}` at {run.get('head_sha')}"
    if run.get("conclusion") in FAILED:
        what = f"{link} failed, and a newer run overtook it."
    else:
        what = f"{link} passed in attempt {run.get('run_attempt') or 1} after failing."
    lines = [f"{what} Where this failure showed in each failed attempt:"]
    for attempt, found in failure["attempts"].items():
        url = f"{run.get('html_url')}/attempts/{attempt}"
        lines += ["", f"Attempt [{attempt}]({url}):", *found]
    return "\n".join([*lines, "", _runs_marker(run, unseen)])


def _issue_of(known, failure, state):
    """The `state` ("open" or "closed") issue of a failure: by its key among the issues of
    its workflow; for a failed step, also among those of every other workflow."""
    key = failure["key"]
    issue = known[state].get(key)
    if issue is None and failure.get("shared"):
        issue = known["any_" + state].get(key)
    if issue is None and failure.get("test_key"):
        found = known["any_test_" + state].get(failure["test_key"])
        # A JUnit record takes the issue of its test from any workflow or check; an
        # annotation record only one that a JUnit record opened.
        if found and (failure.get("junit") or flaky_failure(found) == failure["test_key"]):
            issue = found
    return issue


def _record_flaky(gh, cfg, where, workflow, branch, known, failure, text):
    """Add a record to the open issue of its failure, or open one that links the latest
    closed one."""
    key, title = failure["key"], ci_title(failure, branch)
    test_key = failure.get("test_key")
    issue = _issue_of(known, failure, "open")
    if issue:
        known["open"][key] = issue
        if test_key:
            known["any_test_open"].setdefault(test_key, issue)
        gh.comment(issue["number"], text)
        return f"{title}: recorded on #{issue['number']}."
    people = "".join(f"@{login} " for login in cfg["notify"])
    closed = _issue_of(known, failure, "closed")
    earlier = f" #{closed['number']}, now closed, was about the same failure." if closed else ""
    where_ = f"on `{branch}`" if failure.get("shared") else f"of `{workflow}` on `{branch}`"
    anywhere = ", in any job and workflow" if failure.get("shared") else ""
    intro = failure.get("intro") or (
        f"Runs {where_} in which {failure['about']}{anywhere}: runs that passed only when "
        "run again, or that failed and a newer run overtook. Each record names the "
        "commit, the run, and where this failure showed in each failed attempt; later "
        f"records follow as comments.{earlier}"
    )
    marker = f"{CI_FLAKY_PREFIX}{workflow} {key}{f' {test_key}' if test_key else ''} -->"
    lead = _title_lead(title, ci_title(failure, branch, whole=True))
    body = f"{marker}\n{lead}{people}{intro}\n\n{text}"
    labels = ["bug", FLAKY_LABEL]
    issue = known["open"][key] = gh.create_issue(title, body, where.get("milestone"), labels)
    if test_key:
        known["any_test_open"][test_key] = issue
    return f"{title}: opened #{issue['number']}."


def _record_flaky_run(gh, cfg, where, workflow, branch, known, run, unseen):
    """Record a run that passed only when run again, or that failed and a newer run
    overtook, on the issue of each failure in its attempts among `unseen`. Returns lines for
    the log, none when none of those attempts failed."""
    failures = _flaky_failures(gh, workflow, run, unseen, known)
    new = [failure for failure in failures if not _issue_of(known, failure, "open")]
    if len(new) > CI_NEW_ISSUES:
        failures = [f for f in failures if _issue_of(known, f, "open")]
        failures.append(_run_failure(workflow, run, new))
    covered = {f"{run['id']}.{attempt}" for attempt in unseen}
    lines = []
    for failure in failures:
        issue = _issue_of(known, failure, "open")
        # An issue of another workflow or check, such as a JUnit record opened for the
        # test, holds the attempts it covers where this workflow's records do not show.
        if issue and covered <= _issue_runs(gh, known, issue):
            continue
        text = _flaky_text(workflow, run, branch, failure, unseen)
        lines.append(_record_flaky(gh, cfg, where, workflow, branch, known, failure, text))
        _covers(known, failure, covered)
    return lines


def _issue_runs(gh, known, issue):
    """The runs, as "run.attempt", that records on `issue` cover. `_ci_records` read the texts
    of the issues of its own workflow; those of another one are read here, once."""
    runs = known["runs_of"].get(issue["number"])
    if runs is None:
        runs = known["runs_of"][issue["number"]] = set()
        texts = [issue.get("body") or ""]
        texts += [c.get("body") or "" for c in gh.comments(issue["number"]) if bot_record(c)]
        for text in texts:
            match = CI_RUNS.search(text)
            for item in match.group(1).split() if match else ():
                run_id, _, attempt = item.partition(".")
                if run_id.isdigit() and attempt.isdigit():
                    runs.add(f"{int(run_id)}.{int(attempt)}")
    return runs


def _covers(known, failure, runs):
    """Note that the records on the open issue of `failure` now cover `runs`."""
    number = _issue_of(known, failure, "open")["number"]
    known["runs_of"].setdefault(number, set()).update(runs)


def _flaky_test(branch, test, attempt, pull=None):
    """The failure of a test that failed and then passed when its check ran it again. With
    `pull`, the number of a pull request whose round ran the check, the intro says the test
    may be on a pull request into `branch`."""
    anywhere = f"on `{branch}` or a pull request into it" if pull else f"on `{branch}`"
    name, file = test["name"], test["file"]
    line = f"- {textutil.inline(name)}"
    line += f" in {textutil.inline(file)}" if file else ""
    line += _then(textutil.shown(test["error"], 2)) if str(test["error"] or "").strip() else ""
    key = _key("test", test["test"])
    return {
        "key": key,
        "test_key": key,
        "junit": True,
        **_test_subject(name, file, ""),
        "about": f"test {textutil.inline(name)} failed and then passed when run again",
        "attempts": {attempt: [line]},
        "intro": (
            f"A test that failed and then passed when its check ran it again, in any workflow "
            f"or check {anywhere}. Each record names the commit, the run, the check or "
            f"workflow, and the first error of the failed try; later records follow as comments."
        ),
    }


def record_flaky_tests(gh, cfg, where, source, branch, known, tests, run, attempt, pull=None):
    """Record the tests that failed and then passed when the check or workflow `source` ran
    them again (see `checks.junit_flaky`), in attempt `attempt` of `run`, {"id",
    "html_url", "head_sha"}, on the issue of each test: the open one, in any workflow or
    check, else a new one. A test, run and attempt are recorded once, on an open or a closed
    issue, and more new tests than `CI_NEW_ISSUES` go on one issue for the run. `known` comes
    from `_ci_records`. With `pull`, the number of a pull request into `branch` whose round
    ran the check, each record links the pull request and the round's run attempt instead of
    naming `branch` at the commit. Returns lines for the log."""
    done = f"{run['id']}.{attempt}"

    def recorded(failure):
        # Also on a closed issue: a read again of a run whose test was fixed meanwhile.
        for state in ("open", "closed"):
            issue = _issue_of(known, failure, state)
            if issue and done in _issue_runs(gh, known, issue):
                return True
        return False

    failures = [_flaky_test(branch, test, attempt, pull) for test in tests]
    failures = [failure for failure in failures if not recorded(failure)]
    new = [failure for failure in failures if not _issue_of(known, failure, "open")]
    if len(new) > CI_NEW_ISSUES:
        failures = [f for f in failures if _issue_of(known, f, "open")]
        failures.append(_flaky_run_failure(source, run, branch, new))
    lines = []
    for failure in failures:
        if recorded(failure):
            continue
        what = "this test" if failure.get("junit") else "these tests"
        if pull:
            link = f"[attempt {attempt} of a round]({run.get('html_url')}/attempts/{attempt})"
            first = (
                f"`{source}` passed in {link} of #{pull}, a pull request into `{branch}`, at "
                f"{run.get('head_sha')}, after it ran {what} again:"
            )
        else:
            link = f"[attempt {attempt} of a run]({run.get('html_url')})"
            first = (
                f"`{source}` passed in {link} on `{branch}` at {run.get('head_sha')} after it "
                f"ran {what} again:"
            )
        text = "\n".join(
            [
                first,
                "",
                *failure["attempts"][attempt],
                "",
                _runs_marker(run, [attempt]),
            ]
        )
        lines.append(_record_flaky(gh, cfg, where, source, branch, known, failure, text))
        _covers(known, failure, {done})
    return lines


def _fixed_by(gh, known, run):
    """The latest closed bug issue of the workflow and the commit that closed it, when that
    commit comes strictly after the run's commit, so a merge already fixed the failure; else
    None. A 404 or 422 from GitHub, which cannot name or compare the commits, gives None."""
    issue = known.get("closed_bug")
    sha = run.get("head_sha") or ""
    if not issue or not sha:
        return None
    try:
        closer = gh.issue_closer(issue["number"])
        if not closer or closer == sha:
            return None
        found = gh.compare(sha, closer)
    except GitHubError as exc:
        if exc.status in (404, 422):
            return None
        raise
    if found.get("status") == "ahead" and not found.get("behind_by"):
        return issue, closer
    return None


def _report_failure(gh, cfg, where, workflow, branch, known, run):
    """Report a red branch's run: open its bug issue, or comment on the open one, within
    GitHub's limit on a text's length. With no open issue, a run on a commit from before the
    commit that closed the workflow's latest closed issue is commented on that closed issue,
    as the merge already fixed it."""
    issue = known["bug"]
    fixed = None if issue else _fixed_by(gh, known, run)
    if fixed:
        issue, closer = fixed
        start = (
            f"It failed on {run.get('head_sha')}, a commit from before {closer}, which closed "
            "this issue, so NexKit opens no new issue. A failure on a commit with that fix "
            "opens one.\n\n"
        )
        text = _failure_text(gh, workflow, run, branch, known, TEXT_LIMIT - len(start))
        gh.comment(issue["number"], f"{start}{text}")
        line = (
            f"`{workflow}` failed on a commit from before the fix; commented on #{issue['number']}."
        )
    elif issue:
        start = "It fails again on a newer commit.\n\n"
        text = _failure_text(gh, workflow, run, branch, known, TEXT_LIMIT - len(start))
        gh.comment(issue["number"], f"{start}{text}")
        line = f"`{workflow}` fails again; commented on #{issue['number']}."
    else:
        people = "".join(f"@{login} " for login in cfg["notify"])
        failures = _attempt_failures(gh, workflow, run, run.get("run_attempt") or 1, known)
        title = red_title(workflow, failures, branch)
        lead = _title_lead(title, red_title(workflow, failures, branch, whole=True))
        start = f"{CI_BUG_PREFIX}{workflow} -->\n{lead}{people}"
        text = _failure_text(gh, workflow, run, branch, known, TEXT_LIMIT - len(start))
        body = f"{start}{text}"
        labels = ["bug", CI_LABEL]
        issue = known["bug"] = gh.create_issue(title, body, where.get("milestone"), labels)
        line = f"{title}; opened #{issue['number']}."
    known["shas"].add(run.get("head_sha") or "")
    known["reporter"][run["id"]] = issue["number"]
    return line


def _passed_later(gh, workflow, run, number, unseen):
    """Say on the bug issue that reported a run that a later attempt of it passed."""
    attempt = run.get("run_attempt") or 1
    text = (
        f"Attempt {attempt} of [the run of `{workflow}`]({run.get('html_url')}) at "
        f"{run.get('head_sha')} passed: the failure did not repeat when run again."
    )
    gh.comment(number, f"{text}\n\n{_runs_marker(run, unseen)}")
    return f"`{workflow}` passed in attempt {attempt}; commented on #{number}."


def _unseen(known, run):
    """The attempts of a run that no record covers yet."""
    seen = known["seen"].get(run["id"], set())
    return [n for n in range(1, (run.get("run_attempt") or 1) + 1) if n not in seen]


def jobless(gh, run, attempt):
    """Whether a failed attempt of a run failed with no failed job: GitHub created none of
    its jobs, or only some, none of which failed, as in an outage of GitHub Actions. No
    code of the repository explains such a failure."""
    return not any(job.get("conclusion") in FAILED for job in gh.attempt_jobs(run["id"], attempt))


def missing_jobs(gh, known, run, attempt):
    """The jobs of the newest run of the workflow that passed (`known["passing"]`) that an
    attempt lacks: those GitHub never created. None when no run passed to compare with."""
    passing = known.get("passing")
    if not passing:
        return None
    if "passing_jobs" not in known:
        jobs = gh.attempt_jobs(passing["id"], passing.get("run_attempt") or 1)
        known["passing_jobs"] = list(dict.fromkeys(j.get("name") for j in jobs if j.get("name")))
    have = {job.get("name") for job in gh.attempt_jobs(run["id"], attempt)}
    return [name for name in known["passing_jobs"] if name not in have]


def _jobless_line(gh, known, run, attempt):
    """What a bug or flaky-run record says of an attempt that failed with no failed job."""
    missing = missing_jobs(gh, known, run, attempt) if known else None
    if missing:
        listed = ", ".join(textutil.inline(name) for name in missing)
        what = f"GitHub never created {listed}, which the last run that passed had"
    else:
        what = "GitHub created no job that failed, or the run failed before any job did"
    return (
        f"- No job failed: {what}. Look for an outage of GitHub Actions at that time "
        "(githubstatus.com) before a cause in the repository; open the attempt for GitHub's "
        "reason."
    )


def _only_jobless(gh, run, unseen):
    """Whether each attempt among `unseen` that failed failed with no failed job, and one
    did."""
    failed = _failed_attempts(gh, run, unseen)
    return bool(failed) and all(jobless(gh, run, attempt) for attempt in failed)


def _check_run(gh, cfg, where, workflow, branch, known, run, latest):
    """What one completed run on the default branch leads to: lines for the log. The latest
    run's failed jobs run once more, also those GitHub never created; a run that GitHub
    refuses to run again is recorded at once. A run whose failures all came with no failed
    job, which passed when run again or which a newer run overtook, is recorded only when
    another run of the workflow did the same within `CI_LOOK_BACK` (`known["quiet"]`)."""
    attempt = run.get("run_attempt") or 1
    seen = known["seen"].get(run["id"], set())
    unseen = [n for n in range(1, attempt + 1) if n not in seen]
    lines = []
    quiet = (
        f"Run {run['id']} of `{workflow}` on `{branch}` failed with no failed job, and no other "
        "run did so within a day; nothing is recorded."
    )
    if run.get("conclusion") in FAILED:
        if latest and attempt < 2:
            # Failed or never created: GitHub runs again every job that did not pass.
            try:
                gh.rerun_failed_jobs(run["id"])
                return [f"Running the failed jobs of `{workflow}` on `{branch}` again."]
            except GitHubError as exc:
                lines = [f"GitHub refused to run `{workflow}` on `{branch}` again: {exc}"]
        if not unseen or (run.get("head_sha") or "") in known["shas"]:
            return lines
        if run["id"] in known.get("quiet", ()):
            return [quiet]
        if latest:
            lines += [_report_failure(gh, cfg, where, workflow, branch, known, run)]
        else:
            lines += _record_flaky_run(gh, cfg, where, workflow, branch, known, run, unseen)
    elif run.get("conclusion") == "success" and attempt > 1 and unseen:
        reporter = known["reporter"].get(run["id"])
        if reporter:
            lines = [_passed_later(gh, workflow, run, reporter, unseen)]
        elif run["id"] in known.get("quiet", ()):
            # GitHub created the missing jobs when run again, and this happened once.
            return [quiet]
        else:
            lines = _record_flaky_run(gh, cfg, where, workflow, branch, known, run, unseen)
    if lines:
        known["seen"].setdefault(run["id"], set()).update(unseen)
    return lines


def open_bugs(gh):
    """{workflow: the open bug issue about it} for the bug issues that autopilot opened for
    a CI failure on the default branch: the newest open one of each, which reports go to."""
    bugs = {}
    for found in nexkit_issues(gh, "open"):
        if found.get("state") == "open" and ci_workflow(found):
            bugs.setdefault(ci_workflow(found), found)
    return bugs


def _acts_on(run, bug_open):
    """Whether a sweep acts on a finished run on the default branch: one that failed or
    was run again, or one that passed while `bug_open()` says a bug issue about its
    workflow is open, since pull requests may wait for that workflow to pass again."""
    if run.get("conclusion") in FAILED or (run.get("run_attempt") or 1) > 1:
        return True
    return run.get("conclusion") == "success" and bug_open()


# The runs of each workflow that `ci_due` looks at.
CI_DUE_RUNS = 5


def ci_due(gh, cfg, branch):
    """Whether the newest finished run, on the default branch `branch`, of a workflow that
    sweeps watch is one a sweep acts on. A run that cannot be read is left to a sweep."""
    bugs = None
    for workflow in watched_workflows(cfg):
        try:
            runs = [
                run
                for run in gh.workflow_runs(workflow, branch, CI_DUE_RUNS)
                if run.get("status") == "completed" and on_default_branch(gh, run)
            ]
            if not runs:
                continue

            def bug_open(workflow=workflow):
                nonlocal bugs
                bugs = open_bugs(gh) if bugs is None else bugs
                return workflow in bugs

            if _acts_on(runs[0], bug_open):
                return True
        except GitHubError:
            return True
    return False


def on_default_branch(gh, run):
    """Whether a run tested this repository's default branch. GitHub matches the branch by
    the name of a run's head branch alone, which a pull request from a fork can share, and
    such a run's job and step names come from the fork."""
    repo = (run.get("head_repository") or {}).get("full_name")
    return repo == gh.repository and run.get("event") not in PULL_REQUEST_EVENTS


def check_ci(gh, cfg, where, branch, now=None):
    """For each workflow that sweeps watch (`watched_workflows`), whatever started its
    runs, its completed runs on the default branch that a sweep has not looked at. When
    the latest run fails, its failed jobs run once more, and a second failure opens a bug
    issue in scope, or comments on the one still open; a failure on a commit from before the
    one that closed the workflow's latest closed issue is a comment on that closed issue, with
    no new one. A later attempt that passes says so there. A run that passed only when run
    again, or that failed and a newer run overtook, is recorded on an issue for each of its
    failures, as its failed jobs' error annotations name them. Markers in those issues record
    each run and attempt once.
    Returns lines for the job log."""
    since = (now or datetime.now(UTC)) - CI_LOOK_BACK
    lines = []
    for workflow in watched_workflows(cfg):
        try:
            runs = [
                run
                for run in gh.workflow_runs(workflow, branch, CI_RUNS_LIMIT)
                if on_default_branch(gh, run)
            ]
            # Only a run that failed, or that was run again, can lead to anything, so a
            # sweep after runs that passed at once reads no issue.
            candidates = [
                run
                for run in runs
                if run.get("status") == "completed"
                and (run.get("conclusion") in FAILED or (run.get("run_attempt") or 1) > 1)
            ]
            known = _ci_records(gh, workflow, ci_issues(gh, since)) if candidates else None
            if known is not None:
                # What a run that failed with no failed job is compared with.
                known["passing"] = next((r for r in runs if r.get("conclusion") == "success"), None)

            def recent(run, runs=runs):
                created = parse_iso(run.get("created_at"))
                return run is runs[0] or created is None or created >= since

            if known is not None:
                # Runs whose failures all came with no failed job, and that passed when run
                # again or that a newer run overtook, which is never run again: one alone
                # records nothing, two or more within the look-back do.
                found = {
                    run["id"]
                    for run in candidates
                    if recent(run)
                    and (run is not runs[0] or run.get("conclusion") == "success")
                    and run["id"] not in known["reporter"]
                    and _unseen(known, run)
                    and _only_jobless(gh, run, _unseen(known, run))
                }
                known["quiet"] = found if len(found) < 2 else set()
            # Oldest first, so records follow the order of the runs.
            for run in reversed(candidates):
                latest = run is runs[0]
                if not recent(run) and run["id"] not in known["reporter"]:
                    continue
                lines += _check_run(gh, cfg, where, workflow, branch, known, run, latest)
        except GitHubError as exc:
            lines.append(f"Could not check `{workflow}` on `{branch}`: {exc}")
    return lines


def _previous_schedule(gh, workflow, branch, run_id):
    """When the latest scheduled run of `workflow` on `branch` other than `run_id` was
    created, or None: a run that was cancelled or skipped read nothing, so it does not
    count."""
    for run in gh.workflow_runs(workflow, branch, 10, event="schedule"):
        if str(run.get("id")) == str(run_id) or run.get("conclusion") in ("cancelled", "skipped"):
            continue
        return parse_iso(run.get("created_at"))
    return None


def check_flaky_tests(gh, cfg, where, branch, workflow, run_id, now=None):
    """Record the flaky tests that the artifacts of passing runs hold: for each workflow
    that sweeps watch (`watched_workflows`), its runs on the default branch that passed and
    finished since the previous scheduled run of `workflow` was created, less
    `CI_EVIDENCE_MARGIN` and at most `CI_LOOK_BACK` back. `run_id` is the run that does
    this, the hourly scheduled run: it reads each run's artifacts once, and a run that it
    missed is not read again. Only the artifacts that `evidence.artifacts` names are read
    (see `evidence.junit_flaky_tests`), and the issues only when a test is flaky. Returns
    lines for the job log."""
    if not workflow or not cfg["evidence"]["artifacts"]:
        return []
    # `evidence` imports this module.
    from . import evidence

    now = now or datetime.now(UTC)
    since = now - CI_LOOK_BACK
    try:
        previous = _previous_schedule(gh, workflow, branch, run_id)
    except GitHubError as exc:
        return [f"Could not read the scheduled runs of `{workflow}`: {exc}"]
    if previous is not None:
        since = max(since, previous - CI_EVIDENCE_MARGIN)
    redact = Redactor()
    lines = []
    for watched in watched_workflows(cfg):
        try:
            runs = [
                run
                for run in gh.workflow_runs(watched, branch, CI_RUNS_LIMIT)
                if on_default_branch(gh, run)
                and run.get("status") == "completed"
                and run.get("conclusion") == "success"
                and (parse_iso(run.get("updated_at")) or since) >= since
            ]
            known = None
            # Oldest first, so records follow the order of the runs.
            for run in reversed(runs):
                tests, notes = evidence.junit_flaky_tests(gh, cfg, run, redact)
                lines += notes
                if not tests:
                    continue
                if known is None:
                    known = _ci_records(gh, watched, ci_issues(gh, now - CI_LOOK_BACK))
                attempt = run.get("run_attempt") or 1
                lines += record_flaky_tests(
                    gh, cfg, where, watched, branch, known, tests, run, attempt
                )
        except GitHubError as exc:
            lines.append(f"Could not read the flaky tests of `{watched}` on `{branch}`: {exc}")
    return lines


# -- Dependabot alerts -----------------------------------------------------------------


def _read_alerts(alerts, wanted):
    """(the open alerts of the severities `wanted`, why they cannot be read), through
    `alerts`, the client that holds the token for them, or None when the App gave none.
    (None, None) when GitHub failed for a reason that passes."""
    if alerts is None:
        return None, NO_ALERTS_PERMISSION
    try:
        return alerts.dependabot_alerts(wanted), None
    except GitHubError as exc:
        if alerts_off(exc):
            return None, ALERTS_TURNED_OFF
        limited = "rate limit" in str(exc).lower()
        return None, NO_ALERTS_PERMISSION if exc.status in (401, 403, 404) and not limited else None


def _show_problem(gh, branch, problem):
    """Keep why a sweep cannot read alerts on the tip of `branch`, as a status that says what
    is missing, and take it back once it can. Only a change writes anything."""
    tip = gh.branch_sha(branch)
    found = next((s for s in gh.commit_statuses(tip) if s.get("context") == DEPENDABOT_CONTEXT), {})
    if problem and (found.get("state") != "error" or found.get("description") != problem):
        gh.set_status(tip, DEPENDABOT_CONTEXT, "error", problem)
    elif not problem and found.get("state") == "error":
        gh.set_status(tip, DEPENDABOT_CONTEXT, "success", "Autopilot reads Dependabot alerts")


def alerts_problem(gh, branch):
    """What the last sweep on the tip of `branch` said was missing, or None."""
    statuses = gh.commit_statuses(gh.branch_sha(branch))
    found = next((s for s in statuses if s.get("context") == DEPENDABOT_CONTEXT), {})
    return found.get("description") if found.get("state") == "error" else None


def _advisories(alerts):
    """{advisory id: {"advisory", "alerts"}} for open alerts, in their order. An alert
    without a well-formed id cannot be marked, so it gets no issue."""
    found = {}
    for alert in alerts:
        advisory = alert.get("security_advisory") or {}
        ghsa = str(advisory.get("ghsa_id") or "")
        if GHSA_ID.fullmatch(ghsa) and isinstance(alert.get("number"), int):
            found.setdefault(ghsa, {"advisory": advisory, "alerts": []})["alerts"].append(alert)
    return found


def _advisory_issues(gh):
    """{advisory id: its issues that autopilot opened, newest first}."""
    found = {}
    for issue in nexkit_issues(gh):
        ghsa = dependabot_advisory(issue)
        if ghsa:
            found.setdefault(ghsa, []).append(issue)
    return found


def _covered(issue):
    """The numbers of the alerts that an advisory's issue covers."""
    match = DEPENDABOT.match(issue.get("body") or "")
    return {int(number) for number in match.group(2).split(",") if number} if match else set()


def _inert(text):
    """`text` from an advisory or a manifest, for an issue that drives an agent without a
    person's approval: whole, on one line, and with nothing that closes a tag or a comment."""
    return " ".join(str(text or "").split()).replace("<", "‹").replace(">", "›")


def _title_text(text):
    """`text` of an advisory for its issue's title, which holds no backtick."""
    return _inert(text).replace("`", "'")


def _shown(text):
    """`text` of an advisory or a manifest, whole and inert, in a code span on one line."""
    return textutil.inline(_inert(text))


def _package(alert):
    return ((alert.get("dependency") or {}).get("package") or {}).get("name") or "a package"


def _alert_line(alert):
    """One alert of an advisory's issue, in words that come from GitHub's own fields."""
    dependency = alert.get("dependency") or {}
    package = dependency.get("package") or {}
    vulnerability = alert.get("security_vulnerability") or {}
    number = alert["number"]
    link = f"[#{number}]({alert['html_url']})" if alert.get("html_url") else f"#{number}"
    line = f"- {link}: {_shown(package.get('name'))} ({_inert(package.get('ecosystem'))})"
    line += f" in {_shown(dependency.get('manifest_path'))}"
    versions = _inert(vulnerability.get("vulnerable_version_range"))
    patched = _inert((vulnerability.get("first_patched_version") or {}).get("identifier"))
    if versions:
        line += f", affected: {textutil.inline(versions)}"
    if patched:
        return f"{line}, patched in {textutil.inline(patched)}"
    return f"{line}, no patched version yet"


def _advisory_title(ghsa, found, whole=False):
    """The title: prompts hold it outside their untrusted text, so it holds no words of the
    advisory, only what names the packages and the advisory."""
    names = list(dict.fromkeys(_title_text(_package(alert)) for alert in found["alerts"]))
    packages = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    severity = _title_text(found["advisory"].get("severity"))
    return _fit(f"Dependabot: {packages} ({ghsa}, {severity})", whole)


def _open_advisory(gh, cfg, ghsa, found, earlier):
    """Open the issue of an advisory. Its text holds only what GitHub's advisory database
    and the repository's manifests say, whole, in a code span, or for a long summary a block,
    where it can mention nobody, since it drives an agent."""
    advisory, alerts = found["advisory"], found["alerts"]
    numbers = ",".join(str(alert["number"]) for alert in alerts)
    people = "".join(f"@{login} " for login in cfg["notify"])
    cve = _inert(advisory.get("cve_id"))
    named = f"[{ghsa}](https://github.com/advisories/{ghsa})" + (f", {cve}" if cve else "")
    closed = f"\n\n#{earlier['number']}, now closed, was about it too." if earlier else ""
    title = _advisory_title(ghsa, found)
    lead = _title_lead(title, _advisory_title(ghsa, found, whole=True))
    summary = textutil.shown(_inert(advisory.get("summary")))
    # A block starts on a line of its own, so it follows the colon without a space.
    colon = ":" if summary.startswith("\n") else ": "
    body = (
        f"{DEPENDABOT_PREFIX}{ghsa} {numbers} -->\n{lead}{people}Dependabot reports {named} "
        f"({_inert(advisory.get('severity'))}){colon}{summary.rstrip(chr(10))}\n\n"
        + "\n".join(_alert_line(alert) for alert in alerts)
        + "\n\nUpdate each package to a patched version. For a package without one, ask a "
        f"person how to go on.{closed}"
    )
    return gh.create_issue(title, body, None, ["bug", DEPENDABOT_LABEL])


def _still_open(gh, cfg, ghsa, issue, now):
    """Say once on the closed `issue` of an advisory that its alerts stayed open, a while
    after it closed, so a person decides. Returns lines for the log."""
    closed = parse_iso(issue.get("closed_at"))
    if closed is None or now - closed < DEPENDABOT_SETTLE:
        return []
    number = issue["number"]
    if any(
        bot_record(c) and (c.get("body") or "").startswith(DEPENDABOT_STILL_OPEN)
        for c in gh.comments(number)
    ):
        return []
    people = "".join(f"@{login} " for login in cfg["notify"])
    gh.comment(
        number,
        f"{DEPENDABOT_STILL_OPEN}\n{people}Dependabot still reports {ghsa} after this issue "
        "closed, and NexKit opens no second issue for the same alerts. Reopen this one, or "
        "dismiss the alerts.",
    )
    return [f"{ghsa} is still open after #{number} closed; said so there."]


def check_dependabot(gh, alerts, cfg, branch, now=None):
    """With `autopilot.dependabot`, open one issue for each advisory of an open alert at or
    above that severity, in no milestone, with a marker of the advisory. An open issue with
    that marker is enough. So that a fix an alert outlives never repeats, an advisory whose
    closed issue covers its alerts gets no second issue, only a word on that one; an alert
    no issue covered does. `alerts` is the client that holds the token for reading alerts,
    or None. Without it, or with alerts turned off, it opens nothing and leaves what is
    missing on the tip of `branch`. Returns lines for the job log."""
    level = cfg["autopilot"]["dependabot"]
    if not level:
        return []
    now = now or datetime.now(UTC)
    found, problem = _read_alerts(alerts, list(SEVERITIES[SEVERITIES.index(level) :]))
    lines = []
    try:
        if found is not None or problem:
            _show_problem(gh, branch, problem)
        if found is None:
            return [problem or "Could not read Dependabot alerts; the next sweep tries again."]
        issues = _advisory_issues(gh) if found else {}
        opened = 0
        for ghsa, advisory in _advisories(found).items():
            known = issues.get(ghsa, [])
            if any(issue.get("state") == "open" for issue in known):
                continue
            covered = set().union(*(_covered(issue) for issue in known))
            if known and {alert["number"] for alert in advisory["alerts"]} <= covered:
                lines += _still_open(gh, cfg, ghsa, known[0], now)
                continue
            if opened < DEPENDABOT_NEW_ISSUES:
                issue = _open_advisory(gh, cfg, ghsa, advisory, known[0] if known else None)
                opened += 1
                lines.append(f"{ghsa}: opened #{issue['number']}.")
    except GitHubError as exc:
        lines.append(f"Could not go through Dependabot alerts: {exc}")
    return lines


# -- pull requests that wait for the default branch -----------------------------------

# The runs of a workflow on the default branch that show whether it passes again.
CI_WAIT_RUNS = 20


def _recorded_failure(gh, issue):
    """What the latest report on a red branch's bug issue records of its failed attempt:
    the run, the failed commands of its failed jobs, and for each command the tests that
    failed in the jobs that ran it, or None when no report does. A job without recorded
    tests, as in reports from before NexKit recorded them, adds none."""
    texts = [issue.get("body") or ""]
    texts += [c.get("body") or "" for c in gh.comments(issue["number"]) if bot_record(c)]
    for text in reversed(texts):
        match = CI_FAILED.search(text)
        if not match:
            continue
        try:
            record = json.loads(base64.b64decode(match.group(1)))
        except ValueError:
            return None
        run = record.get("run") if isinstance(record, dict) else None
        if not isinstance(run, int) or isinstance(run, bool):
            return None
        jobs = [job for job in record.get("jobs") or [] if isinstance(job, dict)]
        commands, tests = set(), {}
        for job in jobs:
            names = {t for t in _strings(job.get("tests")) if t}
            for command in _strings(job.get("commands")):
                if command:
                    commands.add(command)
                    tests.setdefault(command, set()).update(names)
        return {"run": run, "commands": commands, "tests": tests}
    return None


def _strings(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def same_failure(check, recorded):
    """Whether a pull request's failing check fails as the default branch's latest failed
    attempt in `recorded` does: it runs a command that failed there, by its first line,
    and the failing tests match. When both sides name failing tests (its JUnit
    `failed_tests`, the failed jobs' error annotations), every test failing in the check
    failed there too. When only one side names tests, the failures differ. When neither
    does, as for a build or lint step, the command decides."""
    command = command_line(check.get("run"))
    if not command or command not in recorded["commands"]:
        return False
    ours = {name for name in _strings(check.get("failed_tests")) if name}
    theirs = recorded["tests"].get(command) or set()
    if not ours and not theirs:
        return True
    if not ours or not theirs:
        return False
    return all(any(same_test(name, other) for other in theirs) for name in ours)


def passes_again(gh, workflow, branch, since):
    """Whether `workflow` passes on the default branch `branch` again: its newest run
    there that passed or failed passed, and is run `since` or a newer one. A run that is
    still running does not count, so neither does an older run while `since` runs again."""
    for run in gh.workflow_runs(workflow, branch, CI_WAIT_RUNS):
        if run.get("status") != "completed" or not on_default_branch(gh, run):
            continue
        if run.get("conclusion") not in (*FAILED, "success"):
            continue
        return run["id"] >= since and run.get("conclusion") == "success"
    return False


def ci_wait(gh, cfg, decision, checks, branch):
    """What a pull request's round waits for instead of an automatic fix round, or None:
    an open bug issue for a workflow that sweeps watch, which still fails on the default
    branch `branch`, when every failing check fails as the latest failed attempt the issue
    records does (see `same_failure`). A pull request's checks are NexKit's own,
    not jobs and steps of that workflow, so a check and a step are the same when they run
    the same command, by its first line, and fail the same tests. Only for a pull request
    into the default branch whose issue autopilot takes, since sweeps end the wait, and
    never for the bug issue or its parts."""
    failing = [
        check for check in checks or [] if isinstance(check, dict) and not check.get("passed")
    ]
    workflows = watched_workflows(cfg)
    if not failing or not workflows or not takes(cfg):
        return None
    if decision.get("base") != branch:
        return None
    bugs = {name: bug for name, bug in open_bugs(gh).items() if name in workflows}
    if not bugs:
        return None
    issue = gh.issue(decision["issue"])
    if not taken(gh, cfg, issue):
        return None
    own = {issue["number"], *(parent["number"] for parent in lineage(gh, issue))}
    for workflow in workflows:
        bug = bugs.get(workflow)
        if not bug or bug["number"] in own:
            continue
        recorded = _recorded_failure(gh, bug)
        if not recorded or not all(same_failure(check, recorded) for check in failing):
            continue
        if passes_again(gh, workflow, branch, recorded["run"]):
            continue
        return {
            "bug": bug["number"],
            "workflow": workflow,
            "branch": branch,
            "run": recorded["run"],
        }
    return None


def ci_wait_message(wait, names):
    """What the round that waits says, in one short line: the failing checks `names` fail as
    they do on the default branch, the bug issue fixes that there, and nothing is to be done.
    It mentions nobody: each name is in a code span."""
    bug, branch = wait["bug"], wait["branch"]
    shown = [textutil.inline(name) for name in dict.fromkeys(str(n) for n in names or []) if name]
    if not shown:
        subject, verb = "The failing checks", "fail as they do"
    elif len(shown) == 1:
        subject, verb = shown[0], "fails as it does"
    else:
        subject, verb = f"{', '.join(shown[:-1])} and {shown[-1]}", "fail as they do"
    return (
        f"{subject} {verb} on `{branch}` (#{bug}): NexKit fixes it there, and reviews this pull "
        f"request again once `{branch}` passes. Nothing to do."
    )


def failed_checks(gh, head, names):
    """The required checks that failed on the commit `head` while its merge waited for
    them: [{name, url, commands, tests}]. `names` are the checks GitHub's refusal names;
    without them, every check run of the commit that failed. The check run of a GitHub
    Actions job is that job, so its log and error annotations give the commands of its
    `run` steps that failed and the tests the annotations name, as for a red default
    branch (see `_failed_jobs`). A check that is no check run, such as a commit status,
    has neither, nor has one that cannot be read."""
    try:
        runs = [run for run in gh.check_runs(head) if run.get("conclusion") in FAILED]
    except GitHubError:
        runs = []
    wanted = list(dict.fromkeys(names)) or list(
        dict.fromkeys(run["name"] for run in runs if run.get("name"))
    )
    found = []
    for name in wanted:
        item = {"name": name, "url": "", "commands": [], "tests": []}
        run = next((run for run in runs if run.get("name") == name), None)
        if run and run.get("id"):
            item["url"] = run.get("html_url") or ""
            item["commands"] = failed_commands(_job_log(gh, run))
            try:
                notes = gh.check_run_annotations(run["id"])
            except GitHubError:
                notes = []
            item["tests"] = list(dict.fromkeys(filter(None, map(_annotated_test, notes))))
        found.append(item)
    return found


def as_checks(failed):
    """The required checks of `failed_checks` as the checks `ci_wait` compares: one for
    each failed command, and one without a command, which fails as nothing on the default
    branch does, for a check whose commands are not known."""
    return [
        {"name": item["name"], "passed": False, "run": command, "failed_tests": item["tests"]}
        for item in failed
        for command in item["commands"] or [""]
    ]


def ci_wait_over(gh, wait):
    """Why a pull request's wait for a bug issue is over, or None while it lasts: the
    issue is closed, or its workflow passes on the default branch again."""
    bug, workflow, branch = wait.get("bug"), wait.get("workflow"), wait.get("branch")
    if not (isinstance(bug, int) and workflow and branch):
        return "the round that waits names no bug issue"
    if gh.issue(bug).get("state") != "open":
        return f"#{bug} is closed"
    if passes_again(gh, workflow, branch, wait.get("run") or 0):
        return f"`{workflow}` passes on `{branch}` again"
    return None


def _ci_step(gh, cfg, issue, pull, run, start, write=False):
    """The step for a pull request whose round waits for a bug issue about the default
    branch: it waits while the wait lasts, then its checks and review run again on its head,
    counting no fix round, as the engine decides once the wait ends (`host.base_passes`):
    `/nexkit review`, or the update of a head that lacks the base branch's tip, which starts
    that review; or, for a head that conflicts with its base, what the conflict policy says,
    a conflict round or a wait for a person. An issue whose next step the engine refuses to
    decide waits for a person, alone. With `write`, the engine's answer is stored."""
    # `maintain` imports this module.
    from .host import Refused, base_passes, refused_reason
    from .maintain import conflict_note

    wait = run.get("ci_wait") or {}
    over = ci_wait_over(gh, wait)
    if over is None:
        reason = f"pull request #{pull} {ci_wait_reason(wait)}"
        return _step(issue, "waits", reason, person=False, ci_bug=wait["bug"])
    details = gh.pull(pull)
    try:
        ends = base_passes(gh, cfg, issue["number"], pull, run, details, write=write)
    except Refused as error:
        return _step(issue, "waits", refused_reason(error, pull))
    fields = {**start, "target": pull, "auto": "true", "end_wait": True}
    if ends == "review":
        reason = f"{over}, so pull request #{pull} is checked and reviewed again"
        return _step(issue, "start", reason, command="review", **fields)
    if ends == "update":
        head = (details.get("head") or {}).get("sha")
        base = (details.get("base") or {}).get("ref") or ""
        reason = f"{over}, so pull request #{pull} is updated from `{base}` and then reviewed"
        fields.update(update=True, head=head, base=base)
        return _step(issue, "start", reason, command="review", **fields)
    if ends == "round":
        base = (details.get("base") or {}).get("ref") or ""
        fields.update(auto="conflicts", note=conflict_note(base))
        reason = f"{over}, so pull request #{pull} gets the round that resolves its conflicts"
        return _step(issue, "start", reason, command="fix", **fields)
    if ends == "held":
        reason = f"{over}, and its checks start once the label that holds this issue is gone"
        return _step(issue, "waits", reason, person=False)
    # Why, from the same read of the pull request that the engine decided on, else from the
    # engine's own attention, such as an update that GitHub refused.
    why = _conflict_wait(gh, cfg, issue["number"], pull, details)
    return _step(issue, "waits", why or _engine_wait(gh, cfg, issue["number"], pull, details))


def _engine_wait(gh, cfg, number, pull, details):
    """Why the stored state of issue `number` waits for a person, in `nexkit status`'s words
    (`host.attention_words`), for a pull request whose end of a base-branch wait gave no
    conflict: the update of its branch that GitHub refused, or whatever else the engine
    asks of a person in its pending `needPerson`. A state with none gets the words of an
    unknown reason."""
    from .host import Refused, attention_words, stored  # host imports this module

    try:
        doc = stored(gh, cfg, number)[1]
    except Refused:
        doc = None
    doc = doc or {}
    attention = next((a for a in doc.get("pending") or [] if a.get("kind") == "needPerson"), None)
    base = (details.get("base") or {}).get("ref")
    return attention_words(attention or {"reason": "none"}, doc, pull=pull, base=base)


def _end_wait(gh, pull):
    """End the base-branch wait of a pull request in its state comment before the round that
    follows it starts: the review of its head, or the conflict round. The engine counts a
    conflict round when it ends (`host.base_passes`), so nothing is counted here. Returns what
    takes the end back, or None when there is no state comment or no wait."""
    comment_id, state = read_state(gh.comments(pull))
    if not state or "ci_wait" not in state:
        return None
    before = json.loads(json.dumps(state))
    state.pop("ci_wait", None)
    saved = save_state(gh, pull, comment_id, state, before)
    return lambda: save_state(gh, pull, saved[0], before, saved[1])


def note_unrun(gh, step):
    """Write on the latest round's comment, or the issue's latest run's, why the item waits
    after the stored agent run that never started was let go (`_unrun`): the reason as its
    `attention` and the action as its `unrun`, so that later sweeps and `nexkit status` show
    this reason in place of the round's old one. Only the `step` run of the item's group gets
    here. The edit is the App's own comment's, as `settle` makes."""
    if not step.get("unrun_comment"):
        return
    number = step.get("pull") or step["number"]
    comments = gh.comments(number)
    for comment, run in run_comments(comments):
        if comment["id"] != step["unrun_comment"] or run.get("unrun") == step["unrun"]:
            continue
        run.update(attention=step["reason"], unrun=step["unrun"])
        edit_run(gh, number, comment, run, comments=comments)


def carry_out(gh, cfg, step, workflow, ref):
    """Do what one step of `assess` says, as a sweep does for each issue: start, split,
    close or merge, show a run that ended without a report as ended, or mention who is
    needed once. Returns lines for the job log; a step that does nothing gives none.
    Errors from GitHub become a line."""
    state = step["state"]
    if state in ("split", "revise", "close", "start", "merge"):
        try:
            if state == "split":
                return [split(gh, step)]
            if state == "revise":
                return revise(gh, cfg, step)
            if state == "close":
                return close(gh, cfg, step, workflow, ref)
            if state == "start":
                return [start(gh, step, workflow, ref, cfg=cfg)]
            # `report` holds what a merge leads to; it imports this module.
            from .report import merge_waiting

            return [merge_waiting(gh, cfg, step, workflow, ref)]
        except GitHubError as exc:
            what = {
                "split": "split",
                "revise": "revise the split of",
                "merge": "merge the pull request of",
                "close": "close",
            }.get(state, f"start /nexkit {step.get('command')} on")
            target = step.get("target") or step.get("pull") or step["number"]
            return [f"Could not {what} #{target}: {exc}"]
    if state == "active" and step.get("stale"):
        # A run that ended without a report, which starts again later.
        try:
            if step.get("pause"):
                line = pause_limited(gh, cfg, step, workflow, ref)
                return [line] if line else []
            settle(gh, step)
        except GitHubError as exc:
            return [f"Could not show the run on #{step['number']} as ended: {exc}"]
    if state == "waits":
        try:
            settle(gh, step)
            note_unrun(gh, step)
            line = mention(gh, cfg, step)
        except GitHubError as exc:
            line = f"Could not mention anyone on #{step['number']}: {exc}"
        return [line] if line else []
    return []


def step(gh, cfg, number, workflow, ref):
    """Carry out one issue's step as a sweep did before it sent steps, in the issue's own
    queue and without `autopilot.max_parallel`, which only a sweep that sees every issue can
    keep. An issue that is closed, is a pull request or is out of scope, and a step that has
    nothing to write, change nothing. A start with no pull request still goes through the
    engine's sweep, with nothing in progress, so an engine that refuses it leaves the issue
    waiting for a person. After a split, starts a sweep so that the parts start."""
    issue = gh.issue(number)
    where = locate(gh, cfg)
    if issue.get("state") != "open" or "pull_request" in issue or not in_scope(where, issue):
        return [f"Autopilot: #{number} is closed, a pull request or out of scope; nothing to do."]
    one = assess(gh, cfg, issue, nexkit_pulls(gh), where=where, write=True)
    if one["state"] == "start" and not one.get("pull"):
        # `host` imports this module.
        from .host import sweep as engine_sweep

        engine_sweep(cfg, where, [one], {number: issue}, 0, {})
        _read_mentions(gh, [one])
    lines = carry_out(gh, cfg, one, workflow, ref)
    if one["state"] in ("split", "revise"):
        lines += request_safely(gh, cfg, workflow, ref)
    if lines:
        return lines
    return [f"Autopilot: #{number} {one['state']}: {one.get('reason', '')}; nothing to do."]


def step_lost(gh, cfg, entry):
    """Lines for the job log, after GitHub never started a `step` run twice in a row. The job
    that sent it calls this from outside the issue's queue, where nothing runs in an outage
    (`dispatches.SECOND_LOSS`). A step that a sweep sent, which has no `note` and the `auto` of
    autopilot, for an issue whose stored state holds an agent run that never started, makes the
    issue wait for a person: the engine answers that this run is lost for good
    (`host.step_lost`), the job stores that answer, and the wait is carried out as a sweep
    carries out any: it names the outage and the command to post, and `notify` is mentioned
    once for this run (`carry_out`). Any other step is left to the next sweep, with the line of
    `dispatches.left`: one with a note, which approves, ends a part or resumes something other
    than an agent run; one for an issue with no state comment or no run that never started,
    which the engine has no action to lose for; and one that the engine or GitHub refuses."""
    from .host import Refused, outage_do
    from .host import step_lost as engine_step_lost

    inputs = entry["inputs"]
    left = [dispatches.left(entry)]
    if inputs.get("note") or inputs.get("auto") != AUTO or not str(inputs.get("number")).isdigit():
        return left
    number = int(inputs["number"])
    try:
        found = engine_step_lost(gh, cfg, number, datetime.now(UTC))
        if found is None:
            return left
        action, _ = found
        issue = gh.issue(number)
        pull = nexkit_pulls(gh).get(number)
        stage = action["stage"]
        why = (
            f"GitHub never started the step that carries out the {stage} run `{action['id']}`, "
            "twice in a row, as in an outage of GitHub Actions"
        )
        step = _step(
            issue,
            "waits",
            person(outage_do(pull), why),
            **({"pull": pull} if pull else {}),
        )
        step["mentioned"] = mentioned_for(
            action["id"], gh.comments(number), gh.comments(pull) if pull else []
        )
        lines = carry_out(gh, cfg, step, entry["workflow"], entry["ref"])
    except (Refused, GitHubError) as exc:
        return [*left, f"Could not make #{number} wait for a person: {exc}"]
    return [
        f"GitHub never started the step for #{number} twice, as in an outage of GitHub Actions: "
        "the issue waits for a person.",
        *lines,
    ]


def send_step(gh, step, workflow, ref, sent):
    """Send a `step` dispatch for the issue of `step`, and add the id of its run to `sent`.
    Returns a line for the log; an error from GitHub becomes a line."""
    number = step["number"]
    try:
        run_id = request_step(gh, workflow, ref, number)
    except GitHubError as exc:
        return f"Could not send a step to #{number}: {exc}"
    if run_id is not None and sent is not None:
        sent.append(run_id)
    return f"Sent a step to #{number}: {step['state']}: {logged(step.get('reason', ''))}."


def calls_reset(cfg, steps, now=None):
    """The reset of the App's calls that a waiting run waits for (`wait_for_reset`), or None:
    `steps` hold a start back for lack of calls, `usage_limit.resume` is on and the reset is
    within the reach of `usage_limit.wait_minutes`."""
    # `maintain` imports this module.
    from .maintain import reach

    reset = parse_iso(next((one["calls"] for one in steps if one.get("calls")), None))
    if reset is None or not cfg["usage_limit"]["resume"]:
        return None
    minutes = reach(cfg)
    if not minutes or reset > (now or datetime.now(UTC)) + timedelta(minutes=minutes):
        return None
    return reset


def wait_for_reset(gh, cfg, steps, workflow, ref, now=None):
    """Lines for the job log. When `steps` hold back a start for lack of calls (`calls_wait`),
    starts the run that waits for the reset and then starts a sweep, so the start does not wait
    for the hourly schedule. It does so only with `usage_limit.resume` on and a reset within the
    reach of `usage_limit.wait_minutes`; a later reset is left to the schedule. Several sweeps
    before one reset start several such runs, and each that starts after the reset does
    nothing. It reads and writes nothing else, which costs the calls that are scarce."""
    # `maintain` imports this module.
    from .maintain import start_waiting

    reset = calls_reset(cfg, steps, now)
    if reset is None:
        return []
    try:
        start_waiting(gh, workflow, ref, calls=reset)
    except GitHubError as exc:
        return [f"Could not start the run that waits for the calls to reset: {exc}"]
    return [f"Started a run that waits for the calls to reset at {reset:%H:%M} UTC."]


def wait_for_overdue(gh, steps, workflow, ref, started=False):
    """Lines for the job log. When `steps` hold a paused command that is more than
    `maintain.OVERDUE` past its resume time (`_resume_overdue`), no waiting run carries it, so
    this starts one, once for all of them: its `resume_due` sends the step of every command that
    is due. `started` is whether `wait_for_reset` started a waiting run in this sweep, which
    resumes them too, so this starts none then. It reads and writes nothing else."""
    # `maintain` imports this module.
    from .maintain import start_waiting

    found = [step for step in steps if step.get("resume_overdue")]
    if not found or started:
        return []
    why = " ".join(f"#{step['number']}: {logged(step['reason'])}." for step in found)
    try:
        start_waiting(gh, workflow, ref)
    except GitHubError as exc:
        return [f"Could not start the run that resumes paused commands: {logged(exc)}. {why}"]
    return [f"Started a run that resumes paused commands. {why}"]


def sweep(gh, cfg, workflow, ref, closed=None, busy=None, alerts=None, sent=None):
    """Send the step of each issue in scope whose step writes: a start, split, close or merge,
    a run to show as ended, a person to mention. A sweep carries out none of
    these steps itself, and still writes NexKit's own labels, CI and Dependabot bug issues and
    done notices. Each `step` run carries its step out in the issue's queue, so the parts of a split
    get their steps from the sweep that the splitting `step` run starts. A step that GitHub
    drops leaves the issue as it was, and the next sweep sends it again. A CI failure on the
    default branch comes first, so its bug issue is planned first, and then each Dependabot
    advisory; `alerts` is the client that may read them (see `check_dependabot`). Returns lines
    for the job log. Adds each pull request it sent work to, or a merge, to `busy`, and the
    ids of the runs it started to `sent`. `closed`, the issue whose closing started the
    sweep, changes nothing: `done` reads what is done from GitHub, so a sweep that replaced
    this one loses nothing."""
    busy = set() if busy is None else busy
    lines = check_ci(gh, cfg, locate(gh, cfg), ref)
    lines += check_dependabot(gh, alerts, cfg, ref)
    lines += label_own(gh)
    where, steps = preview(gh, cfg)
    lines += wait_for_reset(gh, cfg, steps, workflow, ref)
    lines += wait_for_overdue(gh, steps, workflow, ref, calls_reset(cfg, steps) is not None)
    for step in steps:
        if step["state"] in ("start", "merge", "close"):
            busy.update(n for n in (step.get("target"), step.get("pull")) if n)
        if step["state"] in ("split", "revise", "close", "start", "merge"):
            lines.append(send_step(gh, step, workflow, ref, sent))
    for step in steps:
        if step["state"] == "waits" or (step["state"] == "active" and step.get("stale")):
            if writes(cfg, step):
                lines.append(send_step(gh, step, workflow, ref, sent))
    # A sweep that a closed issue started names it in its note, but what it says comes
    # from what GitHub shows, so a sweep that replaced it in the queue says it too.
    lines += after_close(gh, cfg)
    lines += done(gh, cfg, where)
    return lines or [f"Autopilot: nothing to start in {where['name']}."]
