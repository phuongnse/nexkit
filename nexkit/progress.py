"""Show each run in its own comment, posted where the run was started.

`route` calls `start` once a command is accepted, which posts the run comment; `report`
edits that comment with the outcome. Nothing in between can write to GitHub, because the
agent, verify and review jobs keep read-only tokens.
"""

from __future__ import annotations

import copy
import json
import os
import sys

from . import pauses
from .checks import FAILURE_LINES, PASSED_LEFT_OUT, failing_lines
from .github import GitHubError, run_url
from .item_state import TRIES
from .redact import Redactor
from .route import RUN_ID
from .state import (
    CONTINUED,
    PAUSED,
    RUNNING,
    SUCCESS,
    TEXT_LIMIT,
    find_run,
    inert_markers,
    next_round,
    read_state,
    render_run,
    render_state,
    run_body,
    run_comment_bodies,
    run_comments,
    run_part_body,
    run_parts,
    unused_run_part_body,
    with_run,
)

COMMANDS = {"plan": "plan", "implement": "go", "fix": "fix", "review": "review"}
STATUS_CONTEXTS = ("nexkit/checks", "nexkit/review")


def kinds(decision):
    """The kinds of a round, in order: `auto`, `diagnosis`, `conflicts`, `resumed`, `retry`,
    `autopilot` and `person`, for a person's pull request, each when it applies."""
    return [
        label
        for label, on in (
            ("auto", decision.get("auto")),
            ("diagnosis", decision.get("diagnose")),
            ("conflicts", decision.get("conflicts")),
            ("resumed", decision.get("resumed")),
            ("retry", decision.get("retry")),
            ("autopilot", decision.get("autopilot")),
            ("person", decision.get("person")),
        )
        if on
    ]


def shown_kinds(labels, retry):
    """`labels` as people read them: the `retry` kind with its number, as `retry 2`."""
    number = retry if isinstance(retry, int) and not isinstance(retry, bool) else 1
    return [f"retry {number}" if label == "retry" else label for label in labels]


def trigger(decision):
    """`fix`, `fix (auto)`, `fix (auto, diagnosis)`, `fix (auto, conflicts)`, `review
    (resumed)`, `go (retry 2)`, ...: for people. NexKit reads a round's `action` and `kinds`
    instead."""
    labels = shown_kinds(kinds(decision), decision.get("retry"))
    return decision["action"] + (f" ({', '.join(labels)})" if labels else "")


# Why NexKit started a run that no person and no autopilot step asked for, for each kind of
# round that `kinds` names. The run comment shows it (`started_by`).
KIND_REASONS = {
    "resumed": "NexKit started it again after {limit} reset",
    "retry": "NexKit started it again after a transient error",
    "conflicts": "NexKit started a round to merge the base branch into the pull request",
    "diagnosis": "NexKit started a fix round that looks for why the same checks fail again",
    "auto": "NexKit started a fix round after failed checks or review findings",
    "carry": "NexKit started the review after the pull request's branch was updated",
    "review": "NexKit started this review itself, since the current head has no passing review",
    "autopilot": "autopilot started it",
    "person": "a person started it on their own pull request",
}
# Which kinds, in this order, say why an automatic run started, whatever its action. `auto`
# and `diagnosis` say a fix round started, and so `started_by` tries them after a review.
AUTOMATIC_KINDS = ("resumed", "retry", "conflicts")
FIX_KINDS = ("diagnosis", "auto")


def _one_line(text):
    """`text` on one line, whole."""
    return " ".join(str(text or "").split())


def sanitised(text):
    """`text` as a run comment shows it under its heading: secrets redacted, no one
    mentioned, nothing that opens a NexKit marker, on one line, whole."""
    # `autopilot` imports this module.
    from .autopilot import unmentioned

    text = inert_markers(unmentioned(Redactor()(str(text or ""))))
    return _one_line(text)


def _own_link(gh, url):
    """`url` when it is on this repository's page of its server, else ""."""
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    prefix = f"{server}/{gh.repository}/"
    return url if isinstance(url, str) and url.startswith(prefix) and " " not in url else ""


def _autopilot_record(gh, decision):
    """The record of the autopilot step that started this run, or None: autopilot's record on
    the issue names the run it dispatched, and the run's id is this one's. Its step ran in the
    same queue, so it saved the record before this run started."""
    from .autopilot import find_record

    run_id = os.environ.get("GITHUB_RUN_ID") or ""
    try:
        _, record = find_record(gh.comments(decision["issue"]))
    except (GitHubError, ValueError, KeyError):
        return None
    found = RUN_ID.search(record.get("url") or "")
    return record if found and found.group(1) == run_id else None


def started_by(gh, decision):
    """One line that says why this run started, for the run comment: the person and the
    comment, review or dispatch that started it, autopilot's reason and what caused it, or the
    kind of round that NexKit started itself. Display only: nothing reads it back."""
    actor = decision.get("actor") or ""
    person = f"`@{actor}`" if actor else "someone"
    command = f"/nexkit {COMMANDS.get(decision.get('action'), decision.get('action'))}"
    found_kinds = kinds(decision)
    if decision.get("autopilot"):
        record = _autopilot_record(gh, decision)
        reason = _one_line((record or {}).get("reason"))
        if reason:
            line = f"autopilot started it: {reason}"
            cause = _own_link(gh, (record or {}).get("cause"))
            if cause:
                line += f" ([what caused it]({cause}))"
            return sanitised(line)
    for kind in AUTOMATIC_KINDS:
        if kind == "resumed" and kind in found_kinds:
            key = pauses.known(decision.get("resumed_for")) or pauses.DEFAULT
            return sanitised(KIND_REASONS[kind].format(limit=pauses.PAUSES[key].name))
        if kind in found_kinds:
            return sanitised(KIND_REASONS[kind])
    # NexKit starts a review with `auto` too (after a branch update, a moved head, or a round
    # that found nothing to merge): it is no fix round.
    if decision.get("carry_from"):
        return sanitised(KIND_REASONS["carry"])
    if decision.get("action") == "review" and decision.get("auto"):
        return sanitised(KIND_REASONS["review"])
    for kind in FIX_KINDS:
        if kind in found_kinds:
            return sanitised(KIND_REASONS[kind])
    if decision.get("autopilot"):
        return sanitised(KIND_REASONS["autopilot"])
    comment_url = _own_link(gh, decision.get("comment_url"))
    if decision.get("comment_id") and actor:
        link = f"[`{command}`]({comment_url})" if comment_url else f"`{command}`"
        return sanitised(f"{person} posted {link}")
    review_url = _own_link(gh, decision.get("review_url"))
    if actor and review_url:
        return sanitised(f"{person} asked for changes in [a review]({review_url})")
    if actor:
        return sanitised(f"{person} started `{command}` from the Actions tab")
    return sanitised(
        KIND_REASONS["person"] if "person" in found_kinds else f"someone started `{command}`"
    )


class StateMoved(GitHubError):
    """Other writes to a state came first, every time a writer tried."""

    def __init__(self, message):
        super().__init__(409, message)


def _save(gh, number, comment_id, body):
    """Edit the comment, or post it. Returns the id of the comment that holds `body`."""
    if comment_id:
        gh.update_comment(comment_id, body)
        return comment_id
    return gh.comment(number, body)["id"]


def find_round(comments, decision):
    """(comment_id, round) for this run's round comment, or (None, a new round)."""
    url = run_url()
    comment_id, row = find_run(comments, url)
    row = row or {"round": next_round(comments), "url": url}
    row["trigger"] = trigger(decision)
    row["action"], row["kinds"] = decision["action"], kinds(decision)
    if decision.get("started_by"):
        row["why"] = decision["started_by"]
    if decision.get("changed"):
        row["changed"] = decision["changed"]
    # `setup`: which setup the round's checks ran, for the next rounds' skips (route).
    for key in ("conflicts", "resumed", "retry", "base_sha", "setup"):
        if decision.get(key):
            row[key] = decision[key]
    return comment_id, row


def save_run(gh, number, comment_id, body, comments=None):
    """Edit the run comment `comment_id` of item `number` to `body`, or post it when there is
    none. A report too long for one comment continues in more comments of the App
    (`state.run_comment_bodies`): the parts that the run already has are rewritten in
    place, more are posted only when the report grew, and a part it no longer needs is
    marked unused, so a run never has two sets. `comments` are the comments of `number`, read
    again when None. Returns the id of the run comment."""
    first, chunks = run_comment_bodies(body)
    if comment_id:
        posted = gh.update_comment(comment_id, first)
        comments = gh.comments(number) if comments is None else comments
        existing = run_parts(comments, comment_id)
    else:
        posted = gh.comment(number, first)
        comment_id, existing = posted["id"], {}
    if not chunks and not existing:
        return comment_id
    url = (posted or {}).get("html_url") or next(
        (c.get("html_url") for c in comments or [] if c.get("id") == comment_id), ""
    )
    head = {"id": comment_id, "html_url": url}
    count = len(chunks) + 1
    texts = {part: run_part_body(head, part, count, chunk) for part, chunk in enumerate(chunks, 2)}
    for part in existing.keys() - texts.keys():
        texts[part] = unused_run_part_body(head, part)
    for part, text in sorted(texts.items()):
        old = existing.get(part)
        if old is None:
            gh.comment(number, text)
        elif old.get("body") != text:
            gh.update_comment(old["id"], text)
    return comment_id


def edit_run(gh, number, comment, run, line="", comments=None):
    """Change the run comment `comment` of item `number` to `run`'s marker and status link,
    with `line` added to its report, which is whole even when it continues in more comments.
    `comments` are the comments of `number`, read when None."""
    comments = gh.comments(number) if comments is None else comments
    save_run(gh, number, comment["id"], with_run(run_body(comments, comment), run, line), comments)


def save_round(gh, pr, comment_id, row, text="", comments=None):
    """Edit the round's comment, or post it when there is none (for example, deleted). Returns
    the id of the round's comment."""
    return save_run(gh, pr, comment_id, render_run(row, text), comments)


# What `fit_state` shortens, in this order, until the state comment fits, once it has
# left out the passed checks' output that an older NexKit recorded: each step keeps the
# most it can down to its floor, and only when that is not enough goes on to the next.
# A failing check's output keeps its end, as NexKit stores it; a finding keeps its start.
FIT_STEPS = (
    ("output", 2_000),
    ("suggestions", 300),
    ("failure_lines", 0),
    ("output", 0),
    ("blocking", 300),
    ("suggestions", 0),
    ("blocking", 0),
    ("fixes", 0),
)


def _fit_failing(state):
    """The failing checks of the state's feedback that `fit_state` may shorten: those whose
    failure signature it recorded, so shortening never changes how they compare."""
    checks = (state.get("feedback") or {}).get("checks") or []
    return [
        check
        for check in checks
        if isinstance(check, dict) and not check.get("passed") and check.get("signature")
    ]


def _without_passed_output(state):
    """A copy of `state` whose passed checks keep no output: no prompt reads it, and only
    an older NexKit recorded it (`checks.recorded`)."""
    state = copy.deepcopy(state)
    for check in (state.get("feedback") or {}).get("checks") or []:
        if isinstance(check, dict) and check.get("passed"):
            for key in PASSED_LEFT_OUT:
                check.pop(key, None)
    return state


def _fit_findings(state, blocking):
    """The blocking, or other, findings of the state's feedback and of its last review."""
    found = []
    for review in ((state.get("feedback") or {}).get("review"), state.get("last_review")):
        findings = review.get("findings") if isinstance(review, dict) else None
        for finding in findings or []:
            if isinstance(finding, dict) and (finding.get("severity") == "blocking") == blocking:
                found.append(finding)
    return found


def _fit_most(state, key):
    """How much of what `key` caps the state holds, so no cap above it changes anything."""
    if key == "output":
        return max((len(c.get("output") or "") for c in _fit_failing(state)), default=0)
    if key == "failure_lines":
        return FAILURE_LINES
    if key == "fixes":
        return len(state.get("fixes") or [])
    found = _fit_findings(state, key == "blocking")
    return max((len(str(f.get("body") or "")) for f in found), default=0)


def _fitted(state, caps):
    """A copy of `state` with what `caps` names cut to its cap."""
    state = copy.deepcopy(state)
    for check in _fit_failing(state):
        output, most = check.get("output") or "", caps.get("output")
        if most is not None and len(output) > most:
            # Its end, as NexKit stores it: the summary that test runners print last. The
            # lines that report a failure in what goes join those kept from before it.
            cut = len(output) - most
            earlier = list(check.get("failure_lines") or []) + failing_lines(output[:cut])
            check["output"] = output[cut:]
            if earlier:
                check["failure_lines"] = earlier[:FAILURE_LINES]
            check["output_cut"] = True
        lines, most = check.get("failure_lines"), caps.get("failure_lines")
        if most is not None and lines and len(lines) > most:
            check["failure_lines"] = lines[:most]
            check["output_cut"] = True
    for key in ("suggestions", "blocking"):
        most = caps.get(key)
        if most is None:
            continue
        for finding in _fit_findings(state, key == "blocking"):
            body = str(finding.get("body") or "")
            if len(body) > most:
                finding["body"] = body[:most] + " […]"
    most = caps.get("fixes")
    if most is not None:
        state["fixes"] = (state.get("fixes") or [])[len(state.get("fixes") or []) - most :]
    return state


def fit_state(state, limit=TEXT_LIMIT):
    """`state` as its comment can hold it: unchanged when its comment fits in `limit`
    characters, else without passed checks' output and, while it does not fit, with what
    FIT_STEPS names shortened, each step to the most that fits, so that a pull request with
    many failing checks or a long review keeps its state. A shortened check's output says
    so (`output_cut`) to the prompt that shows it."""

    def fits(caps):
        return len(render_state(_fitted(state, caps))) <= limit

    caps = {}
    if fits(caps):
        return state
    state = _without_passed_output(state)
    if fits(caps):
        return state
    for key, floor in FIT_STEPS:
        most = _fit_most(state, key)
        if caps.get(key) is not None:
            most = min(most, caps[key])
        if most <= floor:
            continue
        if fits({**caps, key: floor}):
            low, high = floor, most
            while low < high:
                middle = (low + high + 1) // 2
                low, high = (middle, high) if fits({**caps, key: middle}) else (low, middle - 1)
            return _fitted(state, {**caps, key: low})
        caps[key] = floor
    return _fitted(state, caps)


_UNSET = object()


def rebased(read, mine, stored):
    """`mine`, a writer's state that it made from `read`, applied on top of the newer
    `stored`: each field the writer changed takes its value."""
    state = copy.deepcopy(stored or {})
    read, mine = read or {}, mine or {}
    for key in read.keys() | mine.keys():
        value = mine.get(key, _UNSET)
        if value != read.get(key, _UNSET):
            if value is _UNSET:
                state.pop(key, None)
            else:
                state[key] = copy.deepcopy(value)
    return state


def save_state(gh, pr, comment_id, state, read, tries=TRIES):
    """Edit the state comment, within GitHub's limit on a comment's length (see
    `fit_state`), when it still holds `read`, the state that the writer made `state` from.
    One that moved is read again and gets the writer's changes on top (`rebased`), up to
    `tries` times, then `StateMoved`: a stale copy never replaces a newer one, as D1 says
    and [What NexKit stores](docs/state.md#state) shows. A v1.1.0 state comment is left as
    it is; a new one replaces it. Returns the comment's id and the state it stored.

    GitHub has no compare-and-set, so a write between the last read and the edit is
    overwritten: the check narrows the race and does not close it."""
    for _ in range(tries):
        found = gh.comments(pr) if comment_id is None else [gh.issue_comment(comment_id)]
        if read_state(found)[1] == read:
            break
        comment_id, stored = read_state(gh.comments(pr))
        state, read = rebased(read, state, stored), stored
    else:
        raise StateMoved(f"Other writes to the state of #{pr} came first {tries} times.")
    if "rounds" in state:
        state = {key: value for key, value in state.items() if key != "rounds"}
        state["version"] = 2
        comment_id = None
    written = fit_state(state)
    comment_id = _save(gh, pr, comment_id, render_state(written))
    return comment_id, json.loads(json.dumps(written))


def command_run(comments, decision, status, **fields):
    """(comment_id, run) of this run's comment for an issue command, from the issue's `comments`:
    the id of the comment it already has, or None, and the run's marker with `fields`, such as
    the outcome."""
    url = run_url()
    comment_id, previous = find_run(comments, url)
    run = {"url": url, "command": COMMANDS[decision["action"]], "status": status, **fields}
    why = decision.get("started_by") or (previous or {}).get("why")
    if why:
        run["why"] = why
    # A change that waits for the round or came after the plan, which only the run's start and
    # its report know: the report's, when it has one, else the start's.
    changed = decision.get("changed") or (previous or {}).get("changed")
    if changed:
        run["changed"] = changed
    if decision.get("autopilot"):
        run["autopilot"] = True
    if decision.get("retry"):
        # Which run again after a transient error this is, shown with the command.
        run["retry"] = decision["retry"]
    if decision.get("setup"):
        # Which setup an implement round's checks ran, for a round stopped in its checks.
        run["setup"] = decision["setup"]
    return comment_id, run


def show_command(gh, decision, status, text="", comments=None, **fields):
    """Post or edit the comment for this run of an issue command. `fields` go into its
    marker, such as the outcome."""
    issue = decision["issue"]
    comments = gh.comments(issue) if comments is None else comments
    comment_id, run = command_run(comments, decision, status, **fields)
    save_run(gh, issue, comment_id, render_run(run, text), comments)


def replace_paused(gh, number, comments, why="Replaced by a later command.", recorded=True):
    """Stop paused runs in `comments` from resuming and from showing ⏸️: a new command
    carries on from them. With `recorded` false, only runs without a resume record."""
    for comment, run in run_comments(comments):
        if run.get("status") != PAUSED or (not recorded and run.get("resume")):
            continue
        run.pop("resume", None)
        run["status"] = CONTINUED
        edit_run(gh, number, comment, run, why, comments)


def start(gh, decision):
    """Acknowledge an accepted command and link the run. Never stops the run."""
    if decision.get("comment_id"):
        gh.react(decision["comment_id"], "eyes")
    try:
        number = decision.get("pr") or decision["issue"]
        comments = gh.comments(number)
        replace_paused(gh, number, comments)
        if decision.get("pr"):
            # `/nexkit go` shows a pause of its pull request's review on the issue too; the
            # pull request's record resumes it. Paused issue commands keep their own record.
            why = f"Continued in pull request #{decision['pr']}."
            replace_paused(
                gh, decision["issue"], gh.comments(decision["issue"]), why, recorded=False
            )
            description = f"NexKit {decision['action']} round in progress"
            for context in STATUS_CONTEXTS:
                gh.set_status(decision["head"], context, "pending", description, run_url())
            comment_id, row = find_round(comments, decision)
            if row.get("head") != decision["head"]:
                # What passed on another commit is no record of this one.
                row.pop("passed", None)
            row.update(
                status=RUNNING, head=decision["head"], checks=None, verdict=None, tokens=None
            )
            save_round(gh, decision["pr"], comment_id, row, comments=comments)
        else:
            show_command(gh, decision, RUNNING, comments=comments)
    except GitHubError as exc:
        print(f"warning: could not show the run's progress: {exc}", file=sys.stderr)


def finish(gh, decision, status, text, **fields):
    """Show the outcome of an issue command and react to the command comment. A paused
    run, or one that runs once more, keeps 👀: it has not finished."""
    if not decision.get("pr"):
        show_command(gh, decision, status, text, **fields)
    if decision.get("comment_id") and status not in (PAUSED, CONTINUED):
        gh.react(decision["comment_id"], "rocket" if status == SUCCESS else "confused")
