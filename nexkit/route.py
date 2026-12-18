"""Turn a GitHub event into one pipeline action, or a reasoned no-op."""

from __future__ import annotations

import posixpath
import re
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from . import config as configuration
from . import pauses
from .github import GitHubError
from .globs import unaffected
from .state import (
    FAILURE,
    RUNNING,
    SUCCESS,
    approved_head,
    by_bot,
    check_fingerprint,
    check_heads,
    latest_plan,
    plan_comments,
    plan_profile,
    repeated_failures,
    results_run,
    run_comments,
    setup_fingerprint,
    verified_head,
)
from .textutil import MAX_PARTS, followed, inline, shown
from .usage import iso, parse_iso

BRANCH_PREFIX = "nexkit/issue-"
COMMAND = re.compile(r"^\s*/nexkit\s+([a-z]+)\b[ \t]*(.*)$", re.DOTALL)
ISSUE_COMMANDS = {"plan": "plan", "go": "implement"}
PR_COMMANDS = {"fix": "fix", "review": "review"}
# A writer's word for an issue that autopilot leaves alone (see `autopilot.distrust`). Its
# comment is the record, so only a comment counts, never a dispatch.
TRUST = "trust"
# A writer's list of the sub-issues that make up a split done by hand (see
# `autopilot.stated_split`). Its comment is the record too.
SPLIT = "split"

USAGE = (
    "NexKit commands: on an issue, `/nexkit plan` drafts a plan, `/nexkit go` implements it and "
    "`/nexkit trust` vouches for it, so that autopilot takes it and `/nexkit split [#n ...]` names "
    "the sub-issues that make up a split done by hand; on a NexKit pull request, "
    "`/nexkit fix <instructions>` starts a repair round; on any pull request of this "
    "repository's branches, `/nexkit review` checks and reviews the current commit."
)


# The run id in a run comment's link.
RUN_ID = re.compile(r"/actions/runs/(\d+)")


def branch_for(issue):
    return f"{BRANCH_PREFIX}{issue}"


def implementing(gh, issue):
    """The run of `/nexkit go` that still runs on `issue`, or None. It opened the issue's
    pull request and checks, reviews and merges it before it ends, so it is a round of that
    pull request too. A run whose workflow run ended without a report does not count, nor
    one whose workflow run cannot be read, so a lost run never holds the pull request up."""
    runs = [run for _, run in run_comments(gh.comments(issue)) if run.get("command") == "go"]
    if not runs or runs[-1].get("status") != RUNNING:
        return None
    match = RUN_ID.search(runs[-1].get("url") or "")
    if not match:
        return None
    try:
        if gh.workflow_run(int(match.group(1))).get("status") == "completed":
            return None
    except GitHubError:
        return None
    return runs[-1]


def _one_round(gh, decision):
    """A person's command on a pull request whose implement round still runs: a refusal,
    since a pull request runs one NexKit round at a time; otherwise `decision`."""
    if not decision.get("pr"):
        return decision
    running = implementing(gh, decision["issue"])
    if not running:
        return decision
    run = f"[implement round]({running['url']})" if running.get("url") else "implement round"
    return _none(
        f"The {run} on #{decision['issue']} still checks and reviews this pull request, and "
        "a pull request runs one NexKit round at a time. Comment the command again once it "
        "ends.",
        decision["pr"],
    )


def issue_from_branch(branch):
    if branch and branch.startswith(BRANCH_PREFIX) and branch[len(BRANCH_PREFIX) :].isdigit():
        return int(branch[len(BRANCH_PREFIX) :])
    return None


def work_item(gh, event_name, event):
    """The work item that the run of this event belongs to, as text, or None for an event
    that belongs to none. The installed workflow keys its concurrency group by it, so a
    command on an issue and a round on its NexKit pull request wait in one queue.

    The item of a pull request on `nexkit/issue-<n>` of this repository is the issue `<n>`;
    that of any other issue or pull request is its own number, a fork's included, since a
    fork cannot claim an issue's queue by naming its branch like NexKit's. A dispatch whose
    number names a sweep or the run that waits for paused commands is that word."""
    if event_name == "pull_request_review":
        return _pull_item(gh, event["pull_request"])
    if event_name == "issue_comment":
        number, issue = event["issue"]["number"], event["issue"]
    elif event_name == "issues":
        return str(event["issue"]["number"])
    elif event_name == "workflow_dispatch":
        given = str((event.get("inputs") or {}).get("number") or "").strip()
        if given in (AUTOPILOT, RESUME):
            return given
        if not given.isdigit():
            return None
        number = int(given)
        try:
            issue = gh.issue(number)
        except GitHubError as exc:
            return _unread(number, exc)
    else:
        return None
    if "pull_request" not in issue:
        return str(number)
    try:
        return _pull_item(gh, gh.pull(number))
    except GitHubError as exc:
        return _unread(number, exc)


def queue_item(gh, event_name, event):
    """The number of the work item whose concurrency group (`nexkit-<number>`) the run of
    this event joins, or None for a run in a group of its own: a sweep, the run that waits for
    paused commands, an approval, an edit of a plan comment (`nexkit-criteria-<number>`), a push
    to a pull request's branch (`nexkit-pushed-<number>`), an autopilot event and each other
    event. It follows the group expression of the installed workflow
    (`nexkit/templates/workflow.yml`), which a test checks. A run in an item's group takes the
    item's events (`host.take`)."""
    if event_name == "milestone" or (event_name == "issues" and event.get("action") != "closed"):
        return None
    if event_name == "pull_request_target":
        return None
    if event_name == "issue_comment" and event.get("action") == "edited":
        return None
    review = event.get("review") or {}
    if event_name == "pull_request_review" and review.get("state") == "approved":
        return None
    item = work_item(gh, event_name, event)
    return int(item) if item and item.isdigit() else None


def _pull_item(gh, pull):
    issue = issue_from_branch((pull.get("head") or {}).get("ref"))
    repo = ((pull.get("head") or {}).get("repo") or {}).get("full_name")
    return str(issue if issue is not None and repo == gh.repository else pull["number"])


def _unread(number, exc):
    """The number itself when GitHub's API fails: a failed job would skip the run and lose
    its command, and the number is the group that the run had before it had an item."""
    print(
        f"::warning::GitHub answered {exc.status} reading #{number} for its queue; "
        "it waits by its number"
    )
    return str(number)


# The `auto` dispatch input: `true` for an automatic fix round after failures, `conflicts`
# for an automatic round that merges the base branch, `resume` for a command that NexKit
# runs again after the agent's usage limit reset, `resume:<for>` for one that runs again after
# the limit that a wait's `for` names (`pauses.PAUSES`, as `resume:githubLimit`), `autopilot`
# for a command that autopilot started, `retry` for the first run again after a transient
# error and `retry:N` for the N-th (see `retry.wait_minutes`), `carry` for the review after
# NexKit brought an approved pull request up to date with its base branch, which carries the
# approval over when the change is the same, `requirements` for the fix round that carries a
# writer's change of requirements onto the pull request, and `commented` for the plan that
# autopilot starts again only because collaborators commented after the latest plan. Several
# are joined with commas.
RESUME = "resume"
RETRY = "retry"
RETRY_KIND = re.compile(r"retry(?::(\d{1,2}))?")
RESUME_KIND = re.compile(r"resume(?::([a-z]+))?")
CARRY = "carry"
# The `auto` kind of the review that `maintain` dispatches after a push to a pull request's
# branch stopped the round of the old head (also the `task` of that push's run): the run stores
# the observation of the new head before it carries out the pending action.
PUSHED = "pushed"
# Also the `command` of the dispatch that starts an autopilot sweep.
AUTOPILOT = "autopilot"
# The `auto` kind of the fix round that autopilot starts to carry a writer's change of requirements
# onto a pull request: it is a person's round, and it revises the plan's criteria
# (`publish.revise_criteria`).
REQUIREMENTS = "requirements"
# The `auto` kind of the plan that autopilot starts again only because collaborators' plain
# comments came after the latest plan, with no edit: its agent job may first run the change
# check. Only a dispatch that autopilot started carries it, never a person's command.
COMMENTED = "commented"
# The `command` of the dispatch that carries out one issue's step, sent by a sweep or an approval.
STEP = "step"
# The note of a `step` that carries out a writer's approval, and how route reads it: the
# pull request and the id of the approving review, which the step reads back from GitHub.
APPROVAL = "approval {} {}"
APPROVAL_PATTERN = re.compile(r"approval (\d+) (\d+)")
# The note of a `step` that carries out a writer's confirmation of the criteria the review
# could not verify, and how route reads it: the pull request and the head that the
# confirmations were made on.
CRITERIA = "criteria {} {}"
CRITERIA_PATTERN = re.compile(r"criteria (\d+) ([0-9a-f]{40})")
# The note of a `step` that resumes paused work, and how route reads it: the id of the run
# comment that holds the resume record, which the step reads back from GitHub.
RESUMED = "resume {}"
RESUMED_PATTERN = re.compile(r"resume (\d+)")
# The note of a `step` that a closed sub-issue sends into its parent's queue, and how route
# reads it: the part's number, which the step reads back from GitHub. The step only stores the
# end of the part in the parent's state.
PART_ENDED = "part {}"
PART_ENDED_PATTERN = re.compile(r"part (\d+)")
# The note of a sweep that waits for a workflow run to end first, and how route reads it.
AFTER_RUN = "after run {}"
AFTER_RUN_PATTERN = re.compile(r"after run (\d+)")
# The note of the run that waits for paused commands when a sweep holds back its starts for
# lack of GitHub API calls, and how route reads it: when the calls reset, as a UTC time.
CALLS = "calls {}"
CALLS_PATTERN = re.compile(r"calls (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")
# Issue events after which an issue may have come into autopilot's scope, or a label of
# `autopilot.priority` or `autopilot.labels` may have changed what it does.
AUTOPILOT_EVENTS = ("opened", "reopened", "milestoned", "labeled", "unlabeled")


def auto_kinds(value):
    kinds = {kind.strip() for kind in str(value or "").lower().split(",")}
    return {"resumed" if resume_of(kind) else kind for kind in kinds if kind}


def resume_of(kind):
    """Whether the `auto` kind `kind` is a run again after a limit: a bare `resume`, or
    `resume:<for>` with a `for` that has a row in `pauses.PAUSES`, in any letter case."""
    match = RESUME_KIND.fullmatch(kind.strip().lower())
    return bool(match) and (match.group(1) is None or pauses.known(match.group(1)) is not None)


def resume_kind(key):
    """The `auto` kind of the run again after the limit that the wait's `for` `key` names."""
    return RESUME if key == pauses.DEFAULT else f"{RESUME}:{key}"


def resume_for(value):
    """The `for` of the limit that the first `resume` kind of the `auto` input `value` names:
    the usage limit for a bare `resume`, and when no kind is one."""
    for kind in str(value or "").split(","):
        if resume_of(kind):
            named = RESUME_KIND.fullmatch(kind.strip().lower()).group(1)
            return pauses.known(named) or pauses.DEFAULT
    return pauses.DEFAULT


def retry_number(kinds):
    """Which run again after a transient error the `auto` kinds name: 1 for `retry`, N for
    `retry:N`, 0 for none."""
    for kind in kinds:
        match = RETRY_KIND.fullmatch(kind)
        if match:
            return max(1, int(match.group(1) or 1))
    return 0


def retry_kind(number):
    """The `auto` kind of the `number`-th run again after a transient error."""
    return RETRY if number <= 1 else f"{RETRY}:{number}"


def auto_input(decision, resume=False, retry=0):
    """The `auto` input that starts this decision's command again: with `retry`, as that
    run again after a transient error; otherwise as the run again the decision was."""
    kinds = ["conflicts" if decision.get("conflicts") else "true"] if decision.get("auto") else []
    kinds += [AUTOPILOT] if decision.get(AUTOPILOT) else []
    kinds += [REQUIREMENTS] if decision.get(REQUIREMENTS) else []
    kinds += [COMMENTED] if decision.get(COMMENTED) else []
    kinds += [RESUME] if resume else []
    number = int(retry or decision.get(RETRY) or 0)
    kinds += [retry_kind(number)] if number else []
    kinds += [CARRY] if decision.get("carry_from") else []
    return ",".join(kinds) or "false"


def parse_command(body):
    """Return (command, note) for a comment whose first line is a /nexkit command."""
    match = COMMAND.match(body or "")
    if not match:
        return None, ""
    return match.group(1), match.group(2).strip()


def comment_command_line(body):
    """(command, line, below) of a comment whose first line is a /nexkit command: the text after
    the command on its own line, stripped, and the text of the lines below it, stripped. Unlike
    `parse_command`'s note, the line never holds a later line, even when the command has none."""
    match = COMMAND.match(body or "")
    if not match:
        return None, "", ""
    rest = match.group(2).replace("\r\n", "\n").replace("\r", "\n")
    line, _, below = rest.partition("\n")
    return match.group(1), line.strip(), below.strip()


# Why a run starts nothing for a command that an earlier run of the item already took.
EARLIER_RUN = "An earlier run of this item already took this command"


# The key that marks the engine's generic refusal of a command in a decision that `_route`
# builds. `route` removes it before a decision leaves it.
_GENERIC = "_generic_refusal"


def _none(reason, reply_to=None):
    return {"action": "none", "reason": reason, "reply_to": reply_to}


# What a GitHub error stops, where a person's action other than a command is read back in
# `route`: the text of what NexKit could not read, the step that carries the action on, the
# subject of the waiting line when the stop ends by itself (`held_line`) and the `task` of the
# decision that the retry leads to. Each is filled from the names that `_person_stopped` gets.
# A login is always in a code span (`inline`).
class Stop(NamedTuple):
    what: str
    step: str
    waiting: str
    task: str


_APPROVE_AGAIN = "Approve pull request #{pr} again once GitHub answers, and NexKit merges it."
STOPPED = {
    "approval": Stop(
        "the approval of #{pr}", _APPROVE_AGAIN, "An approval of pull request #{pr}", "approved"
    ),
    "role": Stop(
        "the role of {login}, who approved #{pr}",
        _APPROVE_AGAIN,
        "An approval of pull request #{pr}",
        "approved",
    ),
    "confirmation": Stop(
        "pull request #{pr} for a confirmation of criteria",
        _APPROVE_AGAIN,
        "A confirmation of criteria on pull request #{pr}",
        "confirmed",
    ),
    "edit": Stop(
        "#{issue} for the edit of its plan",
        "Approve the NexKit pull request of #{issue} once GitHub answers, and NexKit merges it.",
        "An edit of the plan of #{issue}",
        "criteria",
    ),
}
# The `task` of the decision that hands a person's action, which a transient GitHub error stopped
# in `route`, to the `maintain` job of the same run (`held_action`): the job says that it waits,
# sleeps and routes the action again once (`held_again`). A reset farther than `LIMITED_WAIT`
# is not slept for, so it gets the reply at once.
HELD = "held"
# How long that job sleeps when GitHub gave no reset, or the error is no rate limit.
HELD_WAIT = timedelta(minutes=5)


def _person_stopped(kind, error, place, retried=False, retry=None, **names):
    """The decision for a person's action that a GitHub error stopped in `route`. An error that
    ends by itself (`GitHubError.transient`) on the first try, with no reset farther than
    `LIMITED_WAIT` away, gives the hand-over to the `maintain` job of this run (`HELD`), which
    shows a waiting line at `place`, sleeps and routes the action again once with `retried`:
    `retry` holds what that needs, and `names` what the texts of `STOPPED` need, both read from
    GitHub's own answers before the stop. Any other stop, and a second one, gives a reply at
    `place`, where the person acted, with what NexKit could not read, GitHub's answer shown
    inert, the reset when GitHub gave one and the step that carries the action on. It mentions
    nobody."""
    now = datetime.now(UTC)
    reset = error.reset
    if error.transient and not retried and (reset is None or reset - now <= LIMITED_WAIT):
        return {
            "action": "maintain",
            "task": HELD,
            "kind": kind,
            "place": place,
            "retry": retry,
            "names": names,
            "reset": iso(reset) if reset is not None else None,
            "rate_limited": error.rate_limited,
            "at": iso(now),
            "error": str(error),
        }
    stop = STOPPED[kind]
    reason = f"NexKit could not read {stop.what.format(**names)}. GitHub answered: " + shown(
        str(error)
    )
    if reset is not None:
        reason += f" GitHub's API rate limit resets at {reset:%H:%M} UTC."
    return _none(followed(reason, stop.step.format(**names)), place)


def held_line(decision):
    """The waiting line that the `maintain` job posts where the person acted, for the hand-over
    `decision` (`_person_stopped`): what waits, why and when it goes on. GitHub's answer is
    shown inert, and it mentions nobody."""
    subject = STOPPED[decision["kind"]].waiting.format(**decision["names"])
    reset = parse_iso(decision["reset"]) if decision["rate_limited"] else None
    if reset is not None:
        return (
            f"{subject} waits for GitHub's API rate limit, which resets at {reset:%H:%M} UTC. "
            "NexKit carries it on then. Nothing to do."
        )
    again = parse_iso(decision["at"]) + HELD_WAIT
    return (
        f"{subject} waits for GitHub, which answered: {shown(decision['error'])}. "
        f"NexKit tries it again at {again:%H:%M} UTC. Nothing to do."
    )


def held_again(gh, decision):
    """The decision for the action that the hand-over `decision` holds (`_person_stopped`), made
    again once: a second stop gets the reply and never a hand-over (`retried`). The plan edit's
    event is rebuilt from the hand-over alone, as `maintain.limited_event` does for a command."""
    retry, kind = decision["retry"], decision["kind"]
    if kind in ("approval", "role"):
        return _approval_step(gh, retry["issue"], retry["pr"], retry["review"], retried=True)
    if kind == "confirmation":
        return _criteria_step(gh, retry["issue"], retry["pr"], retry["head"], retried=True)
    event = {
        "action": "edited",
        "issue": {"number": retry["issue"]},
        "comment": {"id": retry["comment"], "user": {"login": retry["author"]}},
        "sender": {"login": retry["actor"], "type": "User"},
    }
    return _criteria_edit(gh, event, retried=True)


# The reply to a person without write access who comments a command.
NEEDS_WRITE = "@{actor} needs write access to run NexKit commands"
# The `task` of the decision that hands a writer's command to the `maintain` job of the same
# run, when GitHub's rate limit stopped `route`: the job stores the engine's wait and pauses the
# command, which `route` cannot do, since GitHub refuses its calls (`limited_handover`).
LIMITED = "limited"
# How long that job sleeps for a reset at most: its App token lasts an hour from before the wait.
# A reset farther away, or unknown, is not slept for: the engine's wait carries it.
LIMITED_WAIT = timedelta(minutes=45)


def limited_stop(error, cfg, now):
    """Whether `error` is a GitHub rate limit, whatever its reset (near, far or unknown), with
    `usage_limit.resume` on in `cfg`: a stop that the run hands to its `maintain` job, which
    sleeps for a reset at most `LIMITED_WAIT` away and pauses the command through the engine's
    wait for any other. `now` is the time of the stop. It reads the failed call's own status,
    message and headers (`GitHubError.rate_limited`), never the core count. With the setting off,
    no paused run resumes (`maintain.resume_one`), so a hand-over would lose the command."""
    return (
        isinstance(error, GitHubError)
        and error.rate_limited
        and bool(cfg)
        and cfg["usage_limit"]["resume"]
    )


def limited_handover(event_name, event, error, cfg, now):
    """The decision that hands a writer's comment command to the `maintain` job of this run,
    when GitHub's rate limit `error` stopped `route` (`limited_stop`), or None. Its `reset` is
    None when GitHub gave none. It reads the
    event alone and makes no GitHub call, since GitHub refuses them. Only a new comment whose
    first line is `/nexkit review`, `plan`, `go` or `fix` counts: a *Request changes* review and
    NexKit's own dispatches keep their handling, and the restart is itself a dispatch, so it is
    handed over once. The job checks that the author can write before it stores anything."""
    if event_name != "issue_comment" or event.get("action") != "created":
        return None
    comment = event.get("comment") or {}
    if by_bot(comment) or (comment.get("user") or {}).get("type") == "Bot":
        return None
    command, note = parse_command(comment.get("body"))
    login = (comment.get("user") or {}).get("login")
    issue = event.get("issue") or {}
    on_pull = "pull_request" in issue
    # A command that the item's kind refuses gets the reply that says so, not a restart.
    if command not in (PR_COMMANDS if on_pull else ISSUE_COMMANDS) or not login:
        return None
    if not limited_stop(error, cfg, now):
        return None
    if not isinstance(comment.get("id"), int) or not isinstance(issue.get("number"), int):
        return None
    return {
        "action": "maintain",
        "task": LIMITED,
        "target": issue["number"],
        "on_pull": on_pull,
        "command": command,
        "note": note,
        "comment_id": comment["id"],
        "actor": login,
        "reset": iso(error.reset) if error.reset is not None else None,
        "at": iso(now),
    }


# What the reply says when the configuration did not load and no message is at hand.
CONFIG_NOT_LOADED = ".nexkit/config.json did not load"


def config_error(problem):
    """The reply when `.nexkit/config.json` did not load. `problem` is the loader's message."""
    return f"NexKit configuration error: {problem or CONFIG_NOT_LOADED}"


def route(
    gh,
    event_name,
    event,
    inputs=None,
    cfg=None,
    taken=None,
    again=False,
    problem=None,
    stored=False,
):
    """Decide the action. The result is a JSON-serialisable dict. `cfg` is the configuration,
    when it loaded; a person's command goes to the engine with it (`_decide`). When it did
    not load, `problem` says why, and a command, a *Request changes* review or a dispatch
    gets the configuration error before the engine is asked. `taken` is what
    `host.take` stored in this run, [(event, actions)]: the run's own command is carried out
    from its answer. When the run's own event starts nothing, the first other taken command
    that started a stage starts it here, since the run that was to start it was replaced by
    this one (docs/github-host.md#take-and-store-events-one-at-a-time). `again` marks that
    second routing. `stored` says that the run's own comment is routed again after a GitHub rate
    limit stopped its first routing, which may have stored the command already
    (`maintain.limited_command`): the engine's `answered` then is the command's own, so the
    decision goes on with the action that the command asks for, and no reply says that an
    earlier run took it.

    Every action needs a trusted actor: a user with write access, or a dispatch, which
    GitHub already restricts to writers and to this repository's own workflows.
    """
    decision = _route(gh, event_name, event, inputs or {}, cfg, taken, problem, stored)
    generic = decision.pop(_GENERIC, False)
    if again or not taken or decision["action"] != "none":
        return decision
    return _taken_start(gh, cfg, taken, decision, event_name, event, generic)


def _own_id(event_name, event):
    """The id of the event that the run's own comment or review gives, or None."""
    from .host import event_id

    try:
        if event_name == "issue_comment":
            return event_id("comment", event["comment"])
        if event_name == "pull_request_review":
            return event_id("review", event["review"])
    except (KeyError, ValueError):
        pass
    return None


def _taken_start(gh, cfg, taken, decision, event_name, event, generic=False):
    """`decision`, which starts nothing, or the decision that the first command taken in this
    run starts, other than the run's own: its comment or review is routed as its own run
    would have routed it, and the run that ran gives it 👀 and starts its stage. A writer's
    closing command that `take` stored as an answer whose actions hold a `close` counts too: its
    run carries out the close (`host.closing_command`). A reply that
    `decision` had stays as `also_reply`, except the engine's generic refusal of an own comment
    that asks for the same stage on the same item (`_asks_the_same`), which `_route` marks
    with `generic`: the round's comment answers both."""
    from .host import starts

    own = _own_id(event_name, event)
    for taken_event, actions, _ in taken:
        name = taken_event["id"]
        closes = taken_event["kind"] == "answered" and any(a["kind"] == "close" for a in actions)
        if name == own or not (closes or taken_event["kind"] in ("requested", "changesRequested")):
            continue
        if not (closes or starts(actions)):
            continue
        try:
            found = _again(gh, cfg, taken, name, taken_event)
        except (GitHubError, KeyError, ValueError):
            continue
        if found is None or (closes and found.get("task") != "close_answer"):
            # A plain comment that closed the issue is a comment, which no command carries out.
            continue
        if decision.get("reply_to") and not _asks_the_same(event_name, event, generic, found):
            found["also_reply"] = {"to": decision["reply_to"], "reason": decision["reason"]}
        return found
    return decision


def _asks_the_same(event_name, event, generic, found):
    """Whether the run's own decision is the engine's generic refusal (`generic`, which `_route`
    marks when it builds the refusal) of a comment that asks for the stage that `found` starts,
    on the same issue or pull request."""
    if event_name != "issue_comment" or not generic:
        return False
    command, _ = parse_command((event.get("comment") or {}).get("body"))
    on_pull = "pull_request" in event.get("issue", {})
    asks = (PR_COMMANDS if on_pull else ISSUE_COMMANDS).get(command)
    return (
        asks is not None
        and asks == found.get("action")
        and found.get("target") == event["issue"]["number"]
    )


def _again(gh, cfg, taken, name, taken_event):
    """The decision for the taken command `name`, routed as the event of its own run, or None
    for a source that cannot be read."""
    kind, _, given = name.partition("-")
    if kind == "comment":
        raw = gh.issue_comment(int(given))
        number = int(raw["issue_url"].rstrip("/").rsplit("/", 1)[1])
        issue = {"number": number}
        if "pull_request" in gh.issue(number):
            issue["pull_request"] = {}
        ev = {"action": "created", "issue": issue, "comment": raw}
        return route(gh, "issue_comment", ev, cfg=cfg, taken=taken, again=True)
    if kind == "review":
        item = int(taken_event["item"])
        pulls = [one["number"] for one in gh.open_pulls(branch_for(item))] + [item]
        for number in pulls:
            try:
                reviews = gh.reviews(number)
            except GitHubError:
                continue
            for review in reviews:
                if review.get("id") == int(given):
                    ev = {
                        "action": "submitted",
                        "review": {**review, "state": "changes_requested"},
                        "pull_request": gh.pull(number),
                    }
                    return route(gh, "pull_request_review", ev, cfg=cfg, taken=taken, again=True)
    return None


def _route(gh, event_name, event, inputs, cfg, taken, problem=None, stored=False):
    """`route`'s decision for this event alone."""
    if event_name == "issue_comment":
        if event.get("action") == "edited":
            return _criteria_edit(gh, event)
        if event.get("action") != "created" or by_bot(event["comment"]):
            return _none("Not a new human comment")
        if (event["comment"].get("user") or {}).get("type") == "Bot":
            return _none("Comments from bots are ignored")
        command, note = parse_command(event["comment"]["body"])
        if command is None:
            return _none("Comment is not a NexKit command")
        number = event["issue"]["number"]
        actor = event["comment"]["user"]["login"]
        if not gh.can_write(actor):
            return _none(NEEDS_WRITE.format(actor=actor), number)
        on_pull = "pull_request" in event["issue"]
        if command == TRUST and not on_pull:
            decision = _trust(event["issue"], note)
        elif command == SPLIT and not on_pull:
            decision = _split(event["issue"], event["comment"]["body"])
        else:
            decision = _decide(
                gh,
                command,
                number,
                on_pull,
                note,
                auto=False,
                cfg=cfg,
                by=actor,
                source_id=event["comment"]["id"],
                taken=taken,
                problem=problem,
                asked=True,
                stored=stored,
            )
            decision = _one_round(gh, decision)
        decision.update(actor=actor, comment_id=event["comment"]["id"])
        if event["comment"].get("html_url"):
            # Where the run's comment links the command that started it.
            decision["comment_url"] = event["comment"]["html_url"]
        return decision

    if event_name == "pull_request_review":
        review = event["review"]
        state = review.get("state")
        if event.get("action") != "submitted" or state not in ("changes_requested", "approved"):
            return _none("Only 'Request changes' reviews and approvals start anything")
        actor = review["user"]["login"]
        if review["user"].get("type") == "Bot" or not gh.can_write(actor):
            return _none(f"Review by @{actor} cannot start anything")
        if state == "approved":
            return _approved(
                event["pull_request"], actor, review.get("commit_id"), review.get("id")
            )
        decision = _decide(
            gh,
            "fix",
            event["pull_request"]["number"],
            True,
            review.get("body") or "",
            auto=False,
            cfg=cfg,
            by=actor,
            review_id=review.get("id"),
            taken=taken,
            problem=problem,
            asked=True,
        )
        decision = _one_round(gh, decision)
        decision["actor"] = actor
        if review.get("html_url"):
            decision["review_url"] = review["html_url"]
        return decision

    if event_name == "issues":
        # Anyone who may close the issue starts this; it only closes parents whose
        # sub-issues are all closed, with `close_parent_issues` on, and starts an
        # autopilot sweep, with `autopilot.enabled` on.
        action = event.get("action")
        if action == "closed":
            return {"action": "maintain", "task": "parents", "issue": event["issue"]["number"]}
        if action in AUTOPILOT_EVENTS:
            # Anyone who may open an issue starts this, so it only starts a sweep, which
            # takes only issues from people with write access.
            return {"action": "maintain", "task": "autopilot", "event": action}
        return _none(f"Issue event '{action}' is not handled")

    if event_name == "milestone":
        if event.get("action") != "closed":
            return _none("Only closed milestones are handled")
        return {"action": "maintain", "task": "autopilot", "event": "milestone_closed"}

    if event_name == "schedule":
        return {"action": "maintain", "task": "schedule"}

    if event_name == "pull_request_target":
        # A push to the branch of a pull request: `maintain` stops the round that checks or
        # reviews the old head, and the review of the new head follows. The workflow that
        # `nexkit init` installs sends it through its `pull_request_target` trigger, in the
        # group `nexkit-pushed-<number>`.
        pull = event.get("pull_request") or {}
        if event.get("action") != "synchronize":
            return _none("Only a push to a pull request's branch (`synchronize`) is handled")
        if ((pull.get("head") or {}).get("repo") or {}).get("full_name") != gh.repository:
            return _none(
                "This pull request comes from a fork, so NexKit runs nothing on it: its checks "
                "would run code that nobody with write access pushed."
            )
        if pull.get("state") != "open":
            return _none("The pull request is closed")
        return {"action": "maintain", "task": PUSHED, "pr": pull["number"]}

    if event_name == "push":
        # A person or NexKit pushed or merged into a branch.
        branch = (event.get("ref") or "").removeprefix("refs/heads/")
        if branch != (event.get("repository") or {}).get("default_branch"):
            return _none("Only pushes to the default branch are handled")
        return {"action": "maintain", "task": "conflicts", "base": branch}

    if event_name == "workflow_run":
        # A run of another workflow finished. Maintain starts a sweep when it is a run of a
        # workflow in merge.after_workflows or autopilot.watch_workflows on the default
        # branch that a sweep acts on.
        run = event.get("workflow_run") or {}
        if event.get("action") != "completed" or not isinstance(run.get("id"), int):
            return _none("Only finished workflow runs are handled")
        workflow = posixpath.basename(str(run.get("path") or ""))
        return {"action": "maintain", "task": "ci", "workflow": workflow, "run": run["id"]}

    if event_name == "workflow_dispatch":
        command = (inputs.get("command") or "").strip()
        number = str(inputs.get("number") or "").strip()
        if command == "resume":
            # NexKit's own run that waits for commands paused at the usage limit. A sweep that
            # held back its starts for lack of calls gave it the reset in its note. Route runs
            # once the run has its group, so a run that starts after the reset gets none.
            decision = {"action": "maintain", "task": "resume"}
            calls = CALLS_PATTERN.fullmatch(str(inputs.get("note") or "").strip())
            reset = parse_iso(calls.group(1)) if calls else None
            if reset and reset > datetime.now(UTC):
                decision["calls"] = calls.group(1)
            return decision
        if command == AUTOPILOT:
            # A sweep over the issues in scope. Its note names the issue whose closing
            # started it, or the run whose report did not finish, if any.
            decision = {"action": "maintain", "task": "sweep"}
            note = str(inputs.get("note") or "").strip()
            after = AFTER_RUN_PATTERN.fullmatch(note)
            if note.isdigit():
                decision["closed"] = int(note)
            elif after:
                decision["after"] = int(after.group(1))
            return decision
        if not number.isdigit():
            return _none("Dispatch input 'number' must be an issue or PR number")
        if command == STEP:
            note = str(inputs.get("note") or "").strip()
            approval = APPROVAL_PATTERN.fullmatch(note)
            if approval:
                # A writer's approval, carried out in the issue's queue.
                return _approval_step(gh, int(number), int(approval[1]), int(approval[2]))
            confirmed = CRITERIA_PATTERN.fullmatch(note)
            if confirmed:
                # A writer's confirmation of the criteria, carried out in the issue's queue.
                return _criteria_step(gh, int(number), int(confirmed[1]), confirmed[2])
            resumed = RESUMED_PATTERN.fullmatch(note)
            if resumed:
                # Paused work that came due, started in the issue's queue.
                return {
                    "action": "maintain",
                    "task": "resumed",
                    "number": int(number),
                    "comment": int(resumed[1]),
                }
            ended = PART_ENDED_PATTERN.fullmatch(note)
            if ended:
                # A sub-issue that closed, stored in its parent's state in the parent's queue.
                return {
                    "action": "maintain",
                    "task": "part_ended",
                    "issue": int(number),
                    "part": int(ended[1]),
                }
            # One issue's step, in the issue's queue (`autopilot.step`).
            return {"action": "maintain", "task": "step", "issue": int(number)}
        issue = gh.issue(int(number))
        on_pull = "pull_request" in issue
        kinds = auto_kinds(inputs.get("auto"))
        auto = bool(kinds & {"true", "conflicts"})
        note = inputs.get("note") or ""
        conflicts = "conflicts" in kinds
        sender = event.get("sender", {}).get("login")
        decision = _decide(
            gh,
            command,
            int(number),
            on_pull,
            note,
            auto=auto,
            conflicts=conflicts,
            cfg=cfg,
            by=sender,
            taken=taken,
            dispatched=bool(kinds - {"false"}),
            # Only NexKit's own first automatic fix round is marked to count: a conflict round, a
            # run again and a resume do not (`state.counted_fix`).
            automatic=(
                "true" in kinds
                and not conflicts
                and "resumed" not in kinds
                and not retry_number(kinds)
            ),
            problem=problem,
            # Only the first dispatch of a conflict round is marked under way: a resumed or
            # retried one is under way already, and counted when its agent gives a result.
            observe_conflict=conflicts and "resumed" not in kinds and not retry_number(kinds),
            # Only the first dispatch of the review after a branch update stores the update.
            updated=(
                command == "review"
                and CARRY in kinds
                and "resumed" not in kinds
                and not retry_number(kinds)
            ),
            # Only the first dispatch of the review after a push stores the head's observation.
            moved=(
                command == "review"
                and PUSHED in kinds
                and "resumed" not in kinds
                and not retry_number(kinds)
            ),
        )
        decision["actor"] = sender
        if decision["action"] not in ("none", "maintain"):
            decision.update(
                {
                    kind: True
                    for kind in ("conflicts", "resumed", AUTOPILOT, REQUIREMENTS, COMMENTED)
                    if kind in kinds
                }
            )
            if retry_number(kinds):
                # Which run again after a transient error this is, for the next wait.
                decision[RETRY] = retry_number(kinds)
            if decision.get("resumed"):
                # Which limit the run follows, for the Why of the round.
                decision["resumed_for"] = resume_for(inputs.get("auto"))
        if decision["action"] != "plan" or AUTOPILOT not in kinds:
            decision.pop(COMMENTED, None)
        if decision["action"] == "review" and CARRY in kinds:
            approved = approved_head(gh.comments(decision["pr"]))
            if approved and approved != decision["head"]:
                # The review job carries this approval over when the change is the same.
                decision["carry_from"] = approved
        if decision.get("conflicts"):
            # Which base commit this round resolves, so the same conflict is tried once.
            # (`_decide` dropped a repeat of the latest round before it asked the engine.)
            decision["base_sha"] = gh.branch_sha(decision["base"])
        return decision

    return _none(f"Event '{event_name}' is not handled")


def _approved(pull, actor, commit=None, review=None):
    """A writer's approval of the commit `commit` of a NexKit pull request, in the review
    `review`: the `maintain` job sends a `step` dispatch for its issue (see
    `maintain.send_approval`), where `_approval_step` routes the merge. It writes no state and
    starts no agent, and runs in a concurrency group of its own, so it never replaces a command
    that waits and is no second writer of the item's state. Only an approval that starts nothing
    while a change of requirements waits for a fix round gets a reply on the pull request."""
    issue = issue_from_branch((pull.get("head") or {}).get("ref"))
    repo = ((pull.get("head") or {}).get("repo") or {}).get("full_name")
    base = (pull.get("base") or {}).get("repo") or {}
    if issue is None or (base.get("full_name") and repo != base["full_name"]):
        return _none("Only an approval of a NexKit pull request starts a merge")
    if not isinstance(review, int) or isinstance(review, bool):
        return _none("An approval without a review id starts nothing")
    return {
        "action": "maintain",
        "task": "approval",
        "pr": pull["number"],
        "issue": issue,
        "actor": actor,
        "commit": commit,
        "review": review,
    }


def moved_head(pr, commit, head):
    """The line for an approval of `commit` of pull request `pr`, whose head is `head` now."""
    return (
        f"#{pr}: the approval is of `{commit[:7]}`, but its head is now `{head[:7]}`; "
        "it merges nothing."
    )


def _approval_step(gh, issue, pr, review_id, retried=False):
    """The `step` dispatch of a writer's approval, which runs in the issue's queue: read the
    approving review back from GitHub, and check again that a writer approved a NexKit pull
    request of this issue. The dispatch's text is two numbers; the approved commit comes from
    the review. The `maintain` job merges it (see `maintain.merge_approved`), unless the pull
    request's head is another commit by now. A GitHub error that stops a read waits and runs
    again once when it ends by itself, and gets a reply on the pull request when it does not or
    when `retried` (`_person_stopped`)."""
    retry = {"issue": issue, "pr": pr, "review": review_id}
    try:
        pull = gh.pull(pr)
        found = [r for r in gh.reviews(pr) if r.get("id") == review_id]
    except GitHubError as exc:
        return _person_stopped("approval", exc, pr, retried, retry, pr=pr)
    head = pull.get("head") or {}
    if issue_from_branch(head.get("ref")) != issue or (
        (head.get("repo") or {}).get("full_name") != gh.repository
    ):
        return _none(f"#{pr} is not a NexKit pull request of #{issue}")
    if not found:
        return _none(f"#{pr} has no review {review_id}")
    review = found[0]
    user = review.get("user") or {}
    login = user.get("login")
    if str(review.get("state")).upper() != "APPROVED":
        return _none(f"Review {review_id} of #{pr} is not an approval")
    if not login or user.get("type") == "Bot" or by_bot(review):
        return _none(f"A review by {login or 'a bot'} cannot start a merge")
    try:
        writes = gh.can_write(login)
    except GitHubError as exc:
        return _person_stopped("role", exc, pr, retried, retry, pr=pr, login=inline(login))
    if not writes:
        return _none(f"Review by @{login} cannot start anything")
    commit, now = review.get("commit_id"), head.get("sha")
    if commit and now and commit != now:
        # A round ahead of this step may have pushed a commit that the person never saw.
        return _none(moved_head(pr, commit, now))
    return {
        "action": "maintain",
        "task": "approved",
        "pr": pr,
        "issue": issue,
        "actor": login,
        "commit": commit,
        "review": review_id,
    }


def _criteria_edit(gh, event, retried=False):
    """A person's edit of a comment of an issue's latest plan, while the issue's NexKit pull
    request is open: the `maintain` job checks whether the edit confirms the criteria that the
    review could not verify, and sends a `step` into the issue's queue when it does (see
    `maintain.send_confirmation`). It runs in a group of its own (`nexkit-criteria-<issue>`),
    so it never replaces a command that waits. Anything else starts nothing and gets no reply,
    since most edits are not meant for NexKit: the App's own, one by someone without write
    access, one of an older plan or of a comment that is not a plan's, and one with no open
    NexKit pull request. The event's body is outside text and is not read: who ticked what
    comes from the comment's edit history on GitHub (`maintain`). The sender and the comment's
    id are a first filter, and the plan is read from GitHub. A GitHub error that stops a read waits
    and runs again once when it ends by itself, and gets a reply on the issue when it does not or
    when `retried` (`_person_stopped`)."""
    sender = event.get("sender") or {}
    actor = sender.get("login")
    comment = event.get("comment") or {}
    issue = event.get("issue") or {}
    if sender.get("type") == "Bot" or not actor:
        return _none("Edits by bots start nothing")
    if "pull_request" in issue or not comment.get("id") or not by_bot(comment):
        return _none("Only an edit of a plan comment of an issue can confirm criteria")
    number = issue["number"]
    retry = {
        "issue": number,
        "comment": comment["id"],
        "author": (comment.get("user") or {}).get("login"),
        "actor": actor,
    }
    try:
        if not gh.can_write(actor):
            return _none(f"@{actor} needs write access to confirm criteria")
        comments = gh.comments(number)
        plan = latest_plan(comments)
        first = next((c for c in comments if plan and c["id"] == plan["id"]), None)
        ordered = plan_comments(comments, first) if first else None
        if not ordered or comment["id"] not in [c["id"] for c in ordered]:
            return _none(f"The comment is not part of the latest plan of #{number}")
        pulls = [
            pull
            for pull in gh.open_pulls(branch_for(number))
            if ((pull.get("head") or {}).get("repo") or {}).get("full_name") == gh.repository
        ]
    except GitHubError as exc:
        return _person_stopped("edit", exc, number, retried, retry, issue=number)
    if not pulls:
        return _none(f"#{number} has no open NexKit pull request")
    return {
        "action": "maintain",
        "task": "criteria",
        "issue": number,
        "pr": pulls[0]["number"],
        "actor": actor,
    }


def _criteria_step(gh, issue, pr, head, retried=False):
    """The `step` dispatch of a writer's confirmation of criteria, which runs in the issue's
    queue: check again that `pr` is a NexKit pull request of this issue whose head is still
    `head`. The `maintain` job checks the confirmations again and merges it (see
    `maintain.merge_confirmed`). A GitHub error that stops a read waits and runs again once when it
    ends by itself, and gets a reply on the pull request when it does not or when `retried`
    (`_person_stopped`)."""
    try:
        pull = gh.pull(pr)
    except GitHubError as exc:
        retry = {"issue": issue, "pr": pr, "head": head}
        return _person_stopped("confirmation", exc, pr, retried, retry, pr=pr)
    now = pull.get("head") or {}
    if issue_from_branch(now.get("ref")) != issue or (
        (now.get("repo") or {}).get("full_name") != gh.repository
    ):
        return _none(f"#{pr} is not a NexKit pull request of #{issue}")
    if now.get("sha") != head:
        return _none(f"#{pr}: the confirmations are of `{head[:7]}`, but its head has moved.")
    return {"action": "maintain", "task": "confirmed", "issue": issue, "pr": pr, "head": head}


def _trust(issue, note):
    """A writer's `/nexkit trust` on `issue`: the `maintain` job answers it and starts a
    sweep, which reads the comment. With a note, on the command's line or below it, it vouches
    for nothing, since words after the command can say the opposite, and the reply shows that
    text whole and inert."""
    number = issue["number"]
    if issue.get("state", "open") != "open":
        return _none("The issue is closed", number)
    if note:
        reason = followed(
            "NexKit vouched for nothing: text after `/nexkit trust` keeps the comment from "
            "counting, since it could say the opposite. The text was: " + shown(note),
            "Comment `/nexkit trust` alone, with nothing after it, once you have read the issue.",
        )
        return _none(reason, number)
    return {"action": "maintain", "task": "trust", "issue": number, "reply_to": number}


def _issue_number(token):
    """The issue number that `token` writes, as `#12` or `12`, or None when it is not one."""
    digits = token[1:] if token.startswith("#") else token
    if not (digits.isascii() and digits.isdigit()) or int(digits) < 1:
        return None
    return int(digits)


def not_number(line):
    """The first word of `line`, a split's command line, that is not an issue number
    (`split_numbers` refuses it), or None."""
    for token in re.split(r"[\s,]+", line or ""):
        if token and _issue_number(token) is None:
            return token
    return None


def split_numbers(note):
    """(numbers, problem) of the command line of a `/nexkit split`: the issue numbers it lists,
    as `#12` or `12`, separated by spaces or commas, in order. An empty line gives ([], ""),
    which names every sub-issue. Any other text, a repeated number or more than `MAX_PARTS`
    gives ([], problem). The problem quotes nothing of the line."""
    tokens = [token for token in re.split(r"[\s,]+", note or "") if token]
    numbers = []
    for token in tokens:
        found = _issue_number(token)
        if found is None:
            return [], "the comment holds more than issue numbers"
        numbers.append(found)
    if len(set(numbers)) != len(numbers):
        return [], "an issue is named twice"
    if len(numbers) > MAX_PARTS:
        return [], f"it names {len(numbers)} parts, and a split holds at most {MAX_PARTS}"
    return numbers, ""


def _split(issue, body):
    """A writer's `/nexkit split` on `issue`, whose comment is `body`: the `maintain` job checks
    its numbers against the issue's sub-issues, answers it and stores the split once a named
    part has closed. Only the numbers on the command's own line count; the lines below it are
    a free comment, which the decision notes as `below`. A word on the line that is not an
    issue number is refused, and the reply shows the first one inert."""
    number = issue["number"]
    if issue.get("state", "open") != "open":
        return _none("The issue is closed", number)
    _, line, below = comment_command_line(body)
    word = not_number(line)
    if word is not None:
        reason = followed(
            f"NexKit stored nothing: {shown(word)} is not an issue number.",
            "Put only issue numbers on the command's line, such as `/nexkit split #12 #13`. "
            "NexKit does not read the lines below it.",
        )
        return _none(reason, number)
    numbers, problem = split_numbers(line)
    if problem:
        return _none(f"NexKit stored nothing: {problem}. {USAGE}", number)
    decision = {
        "action": "maintain",
        "task": "split",
        "issue": number,
        "parts": numbers,
        "reply_to": number,
    }
    if below:
        decision["below"] = True
    return decision


def _conflicts_tried(gh, decision):
    """Whether this conflict round repeats the pull request's latest round: a conflict
    round on the same base commit that ended. Two starters that looked at the same time,
    such as a push to the default branch and a sweep, can each start one; the second
    waits in the work item's concurrency group and then has nothing to add. A round
    that resumes or retries one, or starts once more after one ended without a report,
    goes on."""
    if decision.get("resumed") or decision.get(RETRY):
        return False
    rounds = [run for _, run in run_comments(gh.comments(decision["pr"])) if "round" in run]
    latest = rounds[-1] if rounds else {}
    return (
        bool(latest.get("conflicts"))
        and latest.get("base_sha") == decision["base_sha"]
        and latest.get("status") in (SUCCESS, FAILURE)
        and latest.get("outcome") != "lost"
    )


def on_base(gh, base, head):
    """The merge base of a pull request at `head` that changes no file against `base` any
    more, such as after a merge of `base` that brought the same change; otherwise None,
    also when GitHub cannot say."""
    try:
        found = gh.compare(base, head)
    except GitHubError:
        return None
    files = found.get("files") if isinstance(found, dict) else None
    if not isinstance(files, list) or files:
        return None
    return (found.get("merge_base_commit") or {}).get("sha") or head


# The most files GitHub lists for a pull request (see `GitHub.pull_files`).
PULL_FILES_LIMIT = 300


def head_config_error(gh, number, base, head):
    """Why NexKit would refuse the configuration that the pull request `number` brings at
    `head`, or "" when it leaves `.nexkit/config.json` as it is or the file loads. NexKit
    reads its configuration from the default branch, so a file it refuses would stop every
    command once it merged, its fix included. The file is read through the API and loaded
    by NexKit's own validation, as `nexkit doctor` loads it: nothing of the head runs, and
    the round's checks still come from the default branch's configuration."""
    path = configuration.CONFIG_PATH
    try:
        files = gh.pull_files(number)
        names = {f.get("filename") for f in files} | {f.get("previous_filename") for f in files}
        if path not in names:
            if len(files) < PULL_FILES_LIMIT:
                return ""
            # GitHub lists only the first files: compare the file with the merge base's.
            found = gh.compare(base, head)
            merge_base = (found.get("merge_base_commit") or {}).get("sha") or base
            if gh.file_text(path, merge_base) == gh.file_text(path, head):
                return ""
        text = gh.file_text(path, head)
    except GitHubError as exc:
        return f"NexKit could not read {path} at {head[:7]}: {exc}"
    if text is None:
        return f"{path} is missing at {head[:7]}, or larger than the 1 MB NexKit reads"
    try:
        configuration.validate(configuration.parse(text))
    except configuration.ConfigError as exc:
        return str(exc)
    return ""


def _decide(
    gh,
    command,
    number,
    on_pull,
    note,
    *,
    auto,
    conflicts=False,
    cfg=None,
    by=None,
    source_id=None,
    review_id=None,
    taken=None,
    dispatched=False,
    problem=None,
    observe_conflict=False,
    updated=False,
    asked=False,
    automatic=False,
    moved=False,
    stored=False,
):
    """The decision for a person's command, or NexKit's own dispatch of one. A command starts
    its stage only as the engine answers it (`host.command`), on the item's stored state alone;
    a writer's note that picks the option that only closes the issue is carried out before as
    the engine's close of the issue (`host.closing_command`), with no stage; what stays here are
    the facts that only GitHub shows: an unknown command, a fork, a person's pull request, which
    takes no `/nexkit fix`, and a closed issue or pull request, which gets the GitHub host's reply
    before the engine is asked, so that the item's stored state never hears a command on it.
    `cfg` is the configuration, or None when it did not load: then `problem` says why, and
    the reply is the configuration error, in place of the engine's answer, which needs the
    configuration for its policies. `taken` is what `host.take` stored in this run,
    [(event, actions, why)]: the answer to the run's own command is carried out from it, and a
    command that an earlier run took starts nothing and gets no reply. `dispatched` says that
    NexKit's own run sent the command (its `auto` input names a kind), which carries out the
    action the stored state has pending.
    `observe_conflict` says that this is the first dispatch of a conflict round, which its own
    run counts in the item's state (`host.command`), unless the same conflict was tried
    already: then the answer is `none` before the engine is asked, and the stored state stays.
    When the engine then starts no round, the answer is `none` with no reply, since no person
    waits for it (`host.conflict_refusal` gives the reason for the run's log); a person's own
    command that the engine refuses gets its reply.
    `updated` says that this is the first dispatch of the review after NexKit updated a
    pull request's branch (`maintain.update_branch`), which its own run stores in the item's
    state (`host.command`), except for a person's pull request. `moved` says that this is the first
    dispatch of the review after a push stopped a round (its `auto` input names `pushed`): the run
    stores the observation of the pull request's new head before it carries out a pending action
    (`host.command`). `automatic` says that this is
    NexKit's own first automatic fix round (its `auto` input names `true`, and not `conflicts`,
    `retry` or `resumed`), which the engine marks `toCount`, and counts when it ends, when nothing
    is pending for it (`host.command`). `asked` says that a person's
    comment or *Request changes* review gave the command: on a pull request whose implement round
    still runs it is refused in the GitHub host's words, before the engine, which refuses it too.
    It also lets a writer's `/nexkit plan` or `/nexkit go` on an issue with no open NexKit pull
    request set aside a state comment that someone else changed, or, for `go`, the state that
    stands before a plan comment that someone else changed, and store the first state again
    (`host.set_aside_state`); that `go` names no plan, and its agent reads the latest plan that no
    one changed. `stored` says that the comment is routed again after a GitHub rate limit stopped
    its first routing (`maintain.limited_command`), which may have stored the command in the
    item's state already: the engine's `answered` then goes on with the command's own action."""
    from . import host

    carried = []
    why = []
    given = {
        "cfg": cfg,
        "by": by,
        "note": note,
        "source_id": source_id,
        "gh": gh,
        "taken": taken,
        "dispatched": dispatched,
        "carried": carried,
        "automatic": automatic,
        "why": why,
    }
    if on_pull:
        if command not in PR_COMMANDS:
            return _none(f"`/nexkit {command}` is not a pull request command. {USAGE}", number)
        pull = gh.pull(number)
        if (pull["head"].get("repo") or {}).get("full_name") != gh.repository:
            return _none(
                "This pull request comes from a fork, so NexKit runs nothing on it: its checks "
                "would run code that nobody with write access pushed.",
                number,
            )
        issue = issue_from_branch(pull["head"]["ref"])
        # A person's pull request: NexKit checks and reviews it on request, and no more.
        person = issue is None
        if person and command != "review":
            return _none(
                f"`/nexkit {command}` acts only on NexKit's pull requests, and a person makes "
                "any change here. `/nexkit review` checks and reviews this one.",
                number,
            )
        item = number if person else issue
        if pull["state"] != "open":
            return _none("The pull request is closed", number)
        if cfg is None:
            return _none(config_error(problem), number)
        merged = on_base(gh, pull["base"]["ref"], pull["head"]["sha"])
        change = {"id": str(number), "version": pull["head"]["sha"]}
        observe_conflict = observe_conflict and not person
        updated = updated and not person
        if asked and not person:
            # A person's command while the implement round still checks the pull request: the
            # engine refuses it too, but only this says why (`_one_round`).
            stub = {"issue": item, "pr": number}
            busy = _one_round(gh, stub)
            if busy is not stub:
                return busy
        if observe_conflict:
            # Before the engine is asked: a second starter on the same base commit has
            # nothing to add. It must not use up a round, and it must leave the item's stored
            # state as the first round left it, or its fix request would stay pending with
            # no run to carry it out (`_conflicts_tried`).
            base = pull["base"]["ref"]
            base_sha = gh.branch_sha(base)
            if _conflicts_tried(gh, {"pr": number, "base_sha": base_sha}):
                return _none(
                    f"A conflict round already ran on `{base}` at `{base_sha[:7]}`; this "
                    "one, started at the same time, has nothing to add"
                )
        try:
            answer = host.command(
                item=item,
                what=command,
                change=change,
                empty=bool(merged),
                review_id=review_id,
                observe_conflict=observe_conflict,
                updated=updated,
                moved=moved,
                **given,
            )
        except host.Refused as exc:
            _hand_over_limit(exc, asked, source_id, cfg)
            # `/nexkit review` is the command that a person's pull request takes, so an
            # unread GitHub names it; other refusals there keep the issue's steps.
            named = not person or isinstance(exc, host.Unread)
            return _none(host.refused_reason(exc, number if named else None), number)
        if answer == "answered" and stored:
            answer = PR_COMMANDS[command]
        if answer == "answered":
            return _none(EARLIER_RUN)
        if answer == "noChange":
            if person:
                return _none(
                    f"This pull request changes no file against `{pull['base']['ref']}`, so "
                    "there is nothing to review.",
                    number,
                )
            # Its base branch already holds its change: no round, review or merge would
            # change anything, so the `maintain` job closes it and its issue.
            return {
                "action": "maintain",
                "task": "on_base",
                "issue": issue,
                "pr": number,
                "base": pull["base"]["ref"],
                "head": pull["head"]["sha"],
                "merge_base": merged,
            }
        if answer != PR_COMMANDS[command] and observe_conflict:
            # NexKit's own first dispatch of a conflict round, which the engine refuses: no
            # person waits for a reply, and the step for used-up rounds is `nexkit status`'s and
            # the sweep's. The run ends quietly and its log says why.
            return _none(
                host.conflict_refusal(
                    gh, cfg, item, number, pull["base"]["ref"], why[-1] if why else None
                )
            )
        if answer != PR_COMMANDS[command]:
            reason = why[-1] if why else None
            return {
                **_none(
                    _refusal(host, gh, cfg, item, command, None if person else number, reason),
                    number,
                ),
                _GENERIC: True,
            }
        decision = {
            "action": PR_COMMANDS[command],
            # GitHub keeps a pull request's text and comments as an issue's.
            "issue": item,
            "pr": number,
            "target": number,
            "branch": pull["head"]["ref"],
            "base": pull["base"]["ref"],
            "head": pull["head"]["sha"],
            "note": note,
            "auto": auto,
        }
        if person:
            decision["person"] = True
            error = head_config_error(gh, number, pull["base"]["ref"], pull["head"]["sha"])
            if error:
                # `report` fails `nexkit/checks` with it, so the change cannot merge.
                decision["config_error"] = error
        comments = gh.comments(number)
        # The last commit whose checks passed, for NEXKIT_VERIFIED_SHA.
        verified = verified_head(comments)
        if verified:
            decision["verified_sha"] = verified
        run_id = results_run(comments)
        if run_id and decision["action"] == "fix":
            # The agent job downloads that run's `nexkit-checks` artifact for the prompt.
            decision["results_run"] = run_id
        repeated = repeated_failures(comments)
        if repeated and decision["action"] == "fix":
            # Checks that failed the same way before and after the last fix round: an
            # automatic round looks for their cause first, as the engine runs it; a person's
            # round and a conflict round, which merges the base branch, do not.
            found = host.diagnosis(
                auto and not conflicts, repeated, pending=carried[0] if carried else None
            )
            if found:
                decision["diagnose"] = found
        return decision

    if command not in ISSUE_COMMANDS:
        return _none(f"`/nexkit {command}` is not an issue command. {USAGE}", number)
    issue = gh.issue(number)
    if issue["state"] != "open":
        return _none("The issue is closed", number)
    if cfg is None:
        return _none(config_error(problem), number)
    branch = branch_for(number)
    action = ISSUE_COMMANDS[command]
    change = plan = None
    # An open NexKit pull request of the issue, which the engine's refusals name.
    existing = gh.open_pulls(branch)
    other = existing[0]["number"] if existing else None
    fresh = False
    name = host.event_id("comment", source_id) if source_id is not None else None
    if (
        asked
        and action in ("plan", "implement")
        and not existing
        and not any(event["id"] == name for event, *_ in taken or [])
    ):
        # A writer's command goes on past a state that someone else changed: it is set aside
        # and the item's first state is stored again, as deleting the comment does.
        try:
            fresh = host.set_aside_state(gh, cfg, number, by, command)
        except host.Refused as exc:
            _hand_over_limit(exc, asked, source_id, cfg)
            return _none(host.refused_reason(exc, other), number)
    if source_id is not None and action in ("plan", "implement") and note:
        # A writer's note that picks the option that only closes the issue, among the questions
        # that the stored state waits for, closes it as not planned, and no agent runs.
        try:
            closing = host.closing_command(
                gh,
                cfg,
                number,
                note,
                gh.comments(number),
                source_id,
                branch=branch,
                by=by,
                taken=taken,
            )
        except host.Refused as exc:
            _hand_over_limit(exc, asked, source_id, cfg)
            return _none(host.refused_reason(exc, other), number)
        if closing is not None:
            return {"action": "maintain", "task": "close_answer", "issue": number, **closing}
    if action == "implement":
        if existing:
            change = {"id": str(existing[0]["number"]), "version": existing[0]["head"]["sha"]}
        # A fresh state holds no plan, so a go that named one would be refused.
        try:
            plan = None if fresh else latest_plan(gh.comments(number))
        except GitHubError as error:
            unread = host.Unread(f"GitHub could not be read for #{number}: {error}")
            unread.__cause__ = error
            _hand_over_limit(unread, asked, source_id, cfg)
            return _none(host.refused_reason(unread, other), number)
    try:
        answer = host.command(item=number, what=command, change=change, plan=plan, **given)
    except host.Refused as exc:
        _hand_over_limit(exc, asked, source_id, cfg)
        return _none(host.refused_reason(exc, other), number)
    if answer == "answered" and stored:
        answer = action
    if answer == "answered":
        return _none(EARLIER_RUN)
    if answer != action:
        reason = why[-1] if why else None
        if existing and (reason or {}).get("reason") == "openChange":
            pr = existing[0]["number"]
            return _none(
                f"Pull request #{pr} is already open for this issue. Use `/nexkit fix` there, "
                "or close it to start over.",
                number,
            )
        return {
            **_none(_refusal(host, gh, cfg, number, command, other, reason), number),
            _GENERIC: True,
        }
    return {
        "action": action,
        "issue": number,
        "pr": None,
        "target": number,
        "branch": branch,
        "base": gh.default_branch(),
        "head": None,
        "note": note,
        "auto": False,
    }


def _hand_over_limit(refused, asked, source_id, cfg):
    """Re-raise the GitHub rate limit that made `refused` an `Unread`, for a person's comment
    (`asked`, with its `source_id`), when the run hands it over (`limited_stop`): `cmd_route`
    hands the command to the `maintain` job. Nothing else is raised, and a dispatch never is, so
    the restart that the limit stops again gets the reply with the step to comment again."""
    cause = refused.__cause__
    if (
        asked
        and source_id is not None
        and isinstance(cause, GitHubError)
        and limited_stop(cause, cfg, datetime.now(UTC))
    ):
        raise cause


def _refusal(host, gh, cfg, item, command, pull=None, why=None):
    """The reply to a command the engine refuses for a reason the host's replies do not cover.
    `pull` is the number of the item's open NexKit pull request, or None, and `why` the engine's
    reason for the refusal, `{reason, waitFor?}` or None, from which `host.command_refusal` words
    it and reads no stored state."""
    return host.command_refusal(gh, cfg, item, command, pull, why)


def with_profile(gh, decision, cfg):
    """Return the decision and configuration for the run's profile, or a refusal.

    The profile comes from the latest plan. `/nexkit plan` gets it as `previous_profile`,
    because triage chooses this plan's profile in the agent job. The other actions use it,
    or `default_profile` when no plan names one. They never fall back from a profile that
    is no longer configured, because that could move a hard issue to a weaker model.
    """
    if not cfg["profiles"] or decision["action"] in ("none", "maintain"):
        return decision, cfg
    issue = decision["issue"]
    plan = latest_plan(gh.comments(issue))
    record = plan_profile(plan) if plan else None
    name = record["profile"] if record else None
    if decision["action"] == "plan":
        # A profile that was only the fallback after a failed triage is not a choice to keep.
        kept = name in cfg["profiles"] and record.get("chosen_by") != "default"
        return {**decision, "previous_profile": name if kept else None}, cfg
    name = name or cfg["default_profile"]
    if name not in cfg["profiles"]:
        reason = (
            f"The plan on #{issue} uses the profile `{name}`, which is no longer in "
            f".nexkit/config.json. Comment `/nexkit plan` on #{issue} to plan it again."
        )
        return _none(reason, decision["target"]), cfg
    return {**decision, "profile": name}, configuration.with_profile(cfg, name)


# The most files GitHub's comparison of two commits lists: one that lists as many may have
# left some out.
COMPARE_FILES = 300


def changed_paths(gh, since, head):
    """The paths that changed from `since` to `head`, both names of a renamed file, or
    None when GitHub cannot list them all: the comparison fails, `head` does not descend
    from `since` (a diff from their merge base would miss changes), or it lists as many
    files as it can."""
    try:
        found = gh.compare(since, head)
    except GitHubError:
        return None
    if not isinstance(found, dict) or found.get("status") not in ("ahead", "identical"):
        return None
    files = found.get("files")
    if not isinstance(files, list) or len(files) >= COMPARE_FILES:
        return None
    paths = set()
    for item in files:
        names = [item.get("filename")] if isinstance(item, dict) else [None]
        if isinstance(item, dict) and "previous_filename" in item:
            names.append(item["previous_filename"])
        if not all(isinstance(name, str) and name for name in names):
            return None
        paths.update(names)
    return paths


def skip_unaffected(gh, decision, cfg):
    """`decision` with `setup`, the round's setup as its marker records it; in a round of
    a pull request, `check_heads`: for each check and command, the head of the latest
    round on which it passed with this setup, for NEXKIT_CHECK_VERIFIED_SHA; and, in an
    automatic `review` round, `skipped_checks`: [{name, since}] for each check whose
    `unaffected_by` lists every path that changed since `since`, its head for its
    command. Those checks run on no runner and pass. Only there does `route` know the
    head the checks run on; a person's `/nexkit review` runs every check. Any doubt runs
    the check (see `changed_paths`)."""
    if decision["action"] not in ("implement", "fix", "review"):
        return decision
    setup = setup_fingerprint(cfg["setup"])
    decision = {**decision, "setup": setup}
    if not decision.get("pr"):
        return decision
    heads = check_heads(gh.comments(decision["pr"]), setup=setup)
    if heads:
        decision["check_heads"] = heads
    # A sharded check runs as shards, which the `shards` job skips by their own heads.
    listed = [
        check for check in cfg["checks"] if check.get("unaffected_by") and not check.get("shards")
    ]
    if decision["action"] != "review" or not decision.get("auto") or not listed:
        return decision
    changed, skipped = {}, []
    for check in listed:
        since = (heads.get(check["name"]) or {}).get(check_fingerprint(check["run"]))
        if not since:
            continue
        if since not in changed:
            changed[since] = changed_paths(gh, since, decision["head"])
        paths = changed[since]
        if paths is not None and unaffected(paths, check["unaffected_by"]):
            skipped.append({"name": check["name"], "since": since})
    if skipped:
        decision["skipped_checks"] = skipped
    return decision
