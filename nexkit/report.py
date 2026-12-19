"""Report a finished pipeline run on GitHub and decide what happens next."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from . import autopilot, dispatches, pauses, progress, refusal, textutil
from .checks import (
    failing_signatures,
    recorded,
    setup_signature,
    skipped_line,
    skipped_names,
    timed_out_line,
    with_skipped,
)
from .config import CONFIG_PATH, after_workflows
from .github import GitHubError, dispatched_runs_url, run_url
from .maintain import (
    ON_BASE_FAILED_NEED,
    STOP_FAILED,
    UPDATE_TRIES,
    UPDATE_WAIT,
    close_on_base,
    close_or_find_closed,
    close_parents_safely,
    closed_line,
    delete_head_branch,
    is_behind,
    is_conflicting,
    reach,
    resolve_conflicts,
    start_conflict_round,
    start_waiting,
    update_branch,
)
from .route import auto_input, on_base
from .runlog import add_tokens, one_line
from .schema import filled
from .state import (
    CONTINUED,
    FAILURE,
    PAUSED,
    RUN_PATTERN,
    SUCCESS,
    SUPERSEDED,
    TROUBLESHOOTING,
    UNCOUNTED,
    by_bot,
    clip,
    confirmed_criteria,
    conflict_names,
    criteria_boxes,
    empty_state,
    find_run,
    inert_markers,
    latest_plan,
    option_marks,
    passed_checks,
    passed_lines,
    plan_comments,
    plan_record,
    planned_parts,
    prerequisite_numbers,
    protected_of,
    questions,
    read_state,
    round_questions,
    run_body,
    run_comments,
    stored_questions,
    with_ticks,
)
from .textutil import TEXT_LIMIT, split_text
from .usage import PAUSE_WINDOW, iso, parse_iso, shown

# The most comments that continue a review.
REVIEW_COMMENTS = 20

ICONS = {True: "✅", False: "❌"}
# A check that NexKit did not run: no path it reads changed since it passed.
SKIPPED_ICON = "⏭️"
CRITERION_MARKS = {"met": "✅", "unmet": "❌", "unverifiable": "❔"}
CHECKLIST_MARKS = {"met": "✅ met", "not_met": "❌ not met", "not_applicable": "➖ not applicable"}
# An item not met that a person decides, which no fix round changes.
PERSON_NOT_MET = "⚖️ not met, a person decides"
# 🛑 marks only blocking findings, so an open suggestion keeps its own mark.
RESOLUTIONS = {
    "resolved": "✅ resolved",
    "rejection_accepted": "🤝 rejection accepted",
}
OPEN = {"blocking": "🛑 Blocking, unresolved", "suggestion": "💡 Suggestion, still open"}
# Outcomes in which the run did its work. The others stopped on an error.
COMPLETED = {
    "planned",
    "ready",
    "merged",
    "merge_refused",
    "auto_fix",
    "carry_on",
    "needs_human",
    "up_to_date",
    "no_change_asked",
    "conflict_fix",
    "merge_waiting",
    "branch_updated",
    "head_moved",
    "recheck_failed",
    "no_change",
    "already_on_base",
    "issue_closed",
    "merge_issue_closed",
    "conflicting",
    SUPERSEDED,
    autopilot.PULL_CLOSED,
    "person_reviewed",
    autopilot.UNTRUSTED_MERGE,
    autopilot.CI_WAITING,
    autopilot.HELD,
    autopilot.SPLIT_WAITING,
}
# What a person does after a run with this outcome, and why NexKit does not, without what
# the run found (see `needs_person`). The other outcomes need nobody: NexKit continues by
# itself (`auto_fix`, `conflict_fix`, a resumed pause, a sweep after `ci_waiting`) or is
# done.
# A blocked run that holds no question to answer: its `blocker` says why it stopped. The item
# fails with no change, which takes a new plan and no `/nexkit go`.
BLOCKED_NOTHING = (
    "read why the agent stopped in the run's comment, then answer with `/nexkit plan <changes>`",
    "the agent stopped before it finished and asked no question, and NexKit never runs a "
    "blocked round again by itself",
)
BLOCKED_NOTHING_PULL_DO = (
    "read why the agent stopped in the round's comment, then comment `/nexkit fix "
    "<instructions>` on the pull request, or `/nexkit plan <changes>` on the issue to plan it "
    "anew"
)
# What a person does after a `/nexkit go` with no pull request stopped, which leaves its item with
# no change: the item takes a new plan and no `/nexkit go`. A run whose result no one gave the
# engine stays in the item's stored state as pending, and a command starts nothing until
# autopilot's sweep has let that run go.
LET_GO = "once autopilot's sweep lets the run go"
# Where autopilot does not take the item, no sweep lets that run go, so a person does: on an issue
# by deleting the state comment that holds it, on a pull request by pushing a commit, after which
# `/nexkit review` ends it (`host.command_refusal`).
CLEAR_STATE = "delete the `### NexKit state` comment of the issue"
PUSH_REVIEW = "push a commit to the pull request's branch, then comment `/nexkit review`"
PLAN_AGAIN = "comment `/nexkit plan`, which plans the issue again"
GO_STOPPED = {
    "agent_error": (
        f"read the error in the run's comment and log, remove its cause, then {PLAN_AGAIN}"
    ),
    "agent_failed": f"read the agent job's log for why it ended, then {PLAN_AGAIN} {LET_GO}",
    "publish_failed": f"read the publish job's log, remove the cause, then {PLAN_AGAIN} {LET_GO}",
    "retry_failed": f"once the cause has passed, {PLAN_AGAIN}",
}
# What to do after a plan that stopped as blocked with questions: the engine holds the item as
# `failed`, where only `/nexkit plan` starts work, so `/nexkit go` is not offered.
PLAN_ERROR = (
    "read the error in the run's comment and log, remove its cause, then post the command again"
)
PLAN_BLOCKED = "answer the questions in the run's comment with `/nexkit plan <answers>`"
NEEDS_PERSON = {
    "agent_blocked": (
        "answer the questions in the run's comment with `/nexkit plan <answers>`, or "
        "`/nexkit go <answers>` when they leave the plan as it is",
        "the agent stopped at a decision that is the owner's to make",
    ),
    "agent_error": (
        "read the error in the run's comment and log, remove its cause, then post the "
        f"command again {LET_GO}",
        "the run stopped on an error, and NexKit runs a command again by itself only after "
        "an error of the service, the network or the runner",
    ),
    "agent_failed": (
        f"read the agent job's log for why it ended, then post the command again {LET_GO}",
        "the agent job ended without a result, so NexKit had nothing to go on",
    ),
    "publish_failed": (
        f"read the publish job's log, remove the cause, then post the command again {LET_GO}",
        "NexKit could not publish the result",
    ),
    "review_failed": (
        "comment `/nexkit review` to run the review again",
        "the AI review did not complete, and NexKit runs it again by itself only after an "
        "error of the service, the network or the runner",
    ),
    "needs_human": (
        "comment `/nexkit fix <instructions>` for what still fails, push a commit yourself, "
        "or close the pull request",
        "checks or review still need attention, and no automatic fix rounds remain",
    ),
    "merge_refused": (
        "read GitHub's answer in the round's comment, then merge the pull request yourself or "
        "change the rule",
        "GitHub refused the automatic merge",
    ),
    "merge_issue_closed": (
        "merge the pull request or close it",
        "its issue closed before NexKit merged it, and NexKit leaves the pull request of a "
        "closed issue to a person",
    ),
    "retry_failed": (
        "post the command again once the cause has passed",
        "the run stopped on a transient error again after every wait of `retry.wait_minutes`",
    ),
    autopilot.UNTRUSTED_ROUND: (
        autopilot.TRUST_DO,
        "someone without write access edited it after a writer vouched for it, so NexKit does "
        "not act on its text",
    ),
    autopilot.UNTRUSTED_MERGE: (
        autopilot.TRUST_DO,
        "someone without write access edited it after a writer vouched for it, so NexKit does "
        "not merge its pull request",
    ),
    "close_failed": (
        "close the issue yourself",
        "no change is needed, but GitHub refused NexKit's close",
    ),
    "recheck_failed": (
        "check what the fix agent found outside the code, then comment `/nexkit review` once "
        "it works again, or `/nexkit fix` with evidence that the code is the cause",
        "the checks or review still fail on the same commit after the fix agent found a cause "
        "outside the code",
    ),
    "on_base_failed": ON_BASE_FAILED_NEED,
    "conflicting": (
        "comment `/nexkit fix` on the pull request, with any rule the conflict needs",
        "its commit conflicts with the base branch, and NexKit started no round to resolve it",
    ),
}
NO_CHANGE_PLAN = autopilot.person(
    "check the plan's finding, then close the issue, or comment `/nexkit plan <what still "
    "needs changing>`",
    "the plan finds that no change is needed, and NexKit closes an issue by itself only with "
    "autopilot",
)
# Where autopilot does not carry the item on, a plain comment plans nothing again, so the way to
# make the issue smaller is `/nexkit plan` (autopilot's own waits keep `autopilot.SPLIT_DO`).
TOO_LARGE_DO = (
    "split the issue by hand into parts that each fit one session, with the `request` skill, "
    "then comment `/nexkit split` on it, or make it smaller and comment `/nexkit plan <the "
    "change>`"
)
TOO_LARGE = autopilot.person(TOO_LARGE_DO, "the plan says the issue is too large for one session")
READY = autopilot.person(
    "review the pull request, then merge it, or comment `/nexkit fix <what to change>` on it",
    "checks and the AI review passed, and with `merge.auto` off a person decides the merge",
)
# What carries a writer's change of requirements on when no round does, and why NexKit accepts
# nothing before: the merge guard (`_requirements_guard`), a review round's end (`needs_person`) and
# an approval's reply (`maintain.send_approval`) all say it this way.
CARRY_DO = (
    "comment `/nexkit fix <the change>` on pull request #{pr}, or submit a review that requests "
    "changes and says the change, to carry the change of requirements onto it"
)
CARRY_WHY = (
    "the requirements changed since the review, and NexKit accepts no pull request before a fix "
    "round carries the change on"
)
PAUSED_REASON = autopilot.person(
    "post the command again once the usage limit has reset",
    "the agent hit its usage limit, and NexKit does not resume this run",
)
# Bounds for what the state comment keeps for the next review.
MAX_FINDINGS = 30
MAX_FIXES = 5
# What the review found for a checklist item a person decides, as the state keeps it.
DECIDE_EVIDENCE = 1_000
# The most characters of a reason's list of what a person decides. The reason stays within
# the run marker of a round's first comment, in base64, and within the mention comment.
# Neither continues in more comments, as a run report does (`state.run_comment_bodies`), so
# an uncut list could push either past GitHub's limit (`state.TEXT_LIMIT`).
LISTED_LIMIT = 12_000
# How a failed review's reason fits in a commit status; GitHub allows 140 characters.
STATUS_LIMIT = 140
# The end of a status description that was cut: the linked run holds the whole text.
STATUS_CUT = " (cut: the run holds it whole)"
# An agent's error that another try cannot fix: the credential, endpoint or deployment.
ACCESS_ERROR = re.compile(
    r"\b(?:401|403)\b|unauthori[sz]ed|forbidden|invalid (?:api|subscription) key"
    r"|authentication",
    re.IGNORECASE,
)


def _load(path):
    path = Path(path)
    return json.loads(path.read_text()) if path.is_file() else None


def _ran(path):
    """The runner's result in `run.json` at `path`, or None when it is missing or not JSON;
    `host.spent` checks it against the protocol."""
    try:
        return _load(path)
    except (ValueError, RecursionError):
        return None


def _tokens(*results):
    """The tokens of the stages that ran, or None when one of them has no count."""
    return add_tokens(*(r.get("tokens") for r in results if r))


def agents_ran(*results):
    """Which agents ran each stage of `results`, for the run comment: the agents that ran
    in turn, without those skipped, with the model each ran, and whether the stage paused
    at their limits."""
    entries = []
    for result in results:
        for item in (result or {}).get("triage"), result:
            if not item or not item.get("attempts"):
                continue
            ran = [a for a in item["attempts"] if a.get("status") != "skipped"]
            entries.append(
                {
                    "stage": item["stage"],
                    "agents": [a["agent"] for a in ran],
                    "models": [a.get("model") for a in ran],
                    "paused": item["status"] == "paused",
                }
            )
    return entries


def _show_agents(row, *results):
    """Name the agents in a round's comment, once some agent ran."""
    entries = agents_ran(*results)
    if entries:
        row["agents"] = entries


# A finding's `location` in GitHub's form: a file, then a colon and a line.
FILE_LINE = re.compile(r"^(.+):(\d+)$")


def place(item):
    """The (file, line) that a review finding points at, as GitHub shows it. A finding with a
    `location` gives it: the file and line of `file:line`, otherwise the whole text as the file
    and line 0, as a finding that is not about one line is shown. One with `file` and `line`,
    which stored results and comments hold, gives those."""
    if "location" not in item:
        return item.get("file") or "", item.get("line") or 0
    text = str(item["location"] or "")
    found = FILE_LINE.match(text)
    return (found[1], int(found[2])) if found else (text, 0)


def _stored_finding(item):
    """A finding as the state comment keeps it: its file and line."""
    file, line = place(item)
    return {
        "severity": item["severity"],
        "file": file,
        "line": line,
        "body": clip(item.get("body"), 1500),
    }


def _placed(item):
    """A finding with `file` and `line` in place of its `location`, as markers keep it."""
    file, line = place(item)
    kept = {key: value for key, value in item.items() if key not in ("location", "file", "line")}
    return {**kept, "file": file, "line": line}


def _location(item):
    file, line = place(item)
    if not file:
        return ""
    return f" (`{file}{f':{line}' if line else ''}`)"


def _collapsed(text):
    """Whether `textutil.shown` collapses `text` in `<details>`: it has more characters or
    lines than a quoted text keeps in view."""
    text = text.strip()
    return len(text) > textutil.COLLAPSE_CHARS or len(text.splitlines()) > textutil.COLLAPSE_LINES


def _long_item(head, text, tail="", collapse=True):
    """The list item `head: text tail` of a review, as the review's own prose: the whole text,
    inert (a marker opening shows as `‹!--`), with every line after the first indented under
    the item, so a blank line or a list in it stays inside. A text that `_collapsed` goes in
    `<details>` after `head tail:` when `collapse` is true. A text of several lines, or a
    collapsed one, has `tail` right after `head`, since text after the last line could land
    in a list or a block that ends the text."""
    text = textutil.MARKER_OPENING.sub("‹!--", str(text or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return f"{head}{tail}"
    pad = " " * (head.index(" ") + 1)
    lines = text.split("\n")
    rest = [pad + line if line.strip() else "" for line in lines[1:]]
    if collapse and _collapsed(text):
        body = [pad + line if line.strip() else "" for line in lines]
        return "\n".join(
            [
                f"{head}{tail}:",
                pad + textutil.details_summary(text),
                "",
                *body,
                "",
                pad + "</details>",
            ]
        )
    if not rest:
        return f"{head}: {text}{tail}"
    return "\n".join([f"{head}{tail}: {lines[0]}", *rest])


def _said(intro, text):
    """`intro` and then `text` whole and inert: in a code span after it, or in a block of its
    own when the text is long or has several lines (see `textutil.shown`). Nothing follows a
    block on its line; join what comes next with a blank line."""
    if not str(text or "").strip():
        return intro
    found = textutil.shown(text)
    return f"{intro}{found}".rstrip() if found.startswith("\n") else f"{intro} {found}"


def _part(title, lines):
    return ["", f"**{title}**", "", *lines] if lines else []


def criterion_status(item):
    """`met`, `unmet` or `unverifiable`. Reviews stored before criteria had a status have a
    boolean `met`."""
    if "status" in item:
        return item["status"]
    return "met" if item.get("met") else "unmet"


def _criteria(review, status):
    return [c for c in (review or {}).get("criteria") or [] if criterion_status(c) == status]


def _not_met(review, person=False):
    """The checklist items the review found not met: those NexKit acts on, or with `person`
    those that a person decides."""
    return [
        c
        for c in (review or {}).get("checklist") or []
        if c["answer"] == "not_met" and bool(c.get("person")) == person
    ]


def _unmet_findings(review, numbered=False):
    """The blocking findings for the criteria unmet and the checklist items not met of
    `review`. Each body holds the item's whole text for a fix round, or with `numbered`
    names the item by its number in the review and gives only its evidence."""
    findings = []
    for n, c in enumerate((review or {}).get("criteria") or [], 1):
        if criterion_status(c) != "unmet":
            continue
        if numbered:
            evidence = str(c.get("evidence") or "").strip()
            body = f"Acceptance criterion {n} not met" + (f": {evidence}" if evidence else "")
        else:
            body = f"Acceptance criterion not met: {c['criterion']}. {c.get('evidence') or ''}"
        findings.append({"severity": "blocking", "file": "", "line": 0, "body": body.strip()})
    for n, c in enumerate((review or {}).get("checklist") or [], 1):
        if c["answer"] != "not_met" or c.get("person"):
            continue
        if numbered:
            evidence = str(c.get("evidence") or "").strip()
            body = f"Checklist item {n} not met" + (f": {evidence}" if evidence else "")
        else:
            body = f"Checklist item not met: {c['item']}. {c.get('evidence') or ''}"
        findings.append({"severity": "blocking", "file": "", "line": 0, "body": body.strip()})
    return findings


def apply_criteria(review):
    """The review NexKit acts on. Each unmet criterion and each checklist item not met is a
    blocking finding and requests changes, whatever verdict the reviewer returned. An item
    not met that a person decides is no finding: it goes to `decide`, and when nothing else
    blocks, the review approves, so that no fix round starts and a person's approval
    merges (see `to_decide`), with what the review found for each in `decide_evidence`."""
    if isinstance(review.get("findings"), list):
        # Markers and comments keep a finding's `file` and `line`, whatever the result gave.
        review = {**review, "findings": [_placed(item) for item in review["findings"]]}
    unmet = _criteria(review, "unmet")
    not_met = _not_met(review)
    decided = [
        (str(c["item"]).strip(), str(c.get("evidence") or "").strip())
        for c in _not_met(review, person=True)
    ]
    decide = [item for item, _ in decided]
    # Only the checklist decides which items wait for a person.
    review = {k: v for k, v in review.items() if k not in ("decide", "decide_evidence")}
    if decide:
        review["decide"] = decide
        review["decide_evidence"] = {item: found for item, found in decided if found}
        blocking = any(f.get("severity") == "blocking" for f in review.get("findings") or [])
        if not unmet and not not_met and not blocking:
            # The reviewer may have requested changes for these items alone.
            review["verdict"] = "approve"
    if not unmet and not not_met:
        return review
    findings = _unmet_findings(review)
    return {
        **review,
        "verdict": "request_changes",
        "findings": [*(review.get("findings") or []), *findings],
    }


def unverified(review):
    """The criteria of an approving review that a person must confirm before a merge."""
    if not review or review["verdict"] != "approve":
        return []
    return [c["criterion"] for c in _criteria(review, "unverifiable")]


def to_decide(review):
    """The checklist items, not met, that a person decides before an approving review's
    pull request merges: their approval accepts them (see `maintain.merge_approved`)."""
    if not review or review["verdict"] != "approve":
        return []
    return list(review.get("decide") or [])


def decide_evidence(review):
    """What the review found for each checklist item a person decides, by the item."""
    return dict((review or {}).get("decide_evidence") or {})


def _decide_lines(review, decide):
    """The checklist items a person decides, one line each with what the review found."""
    evidence = decide_evidence(review)
    return "\n".join(
        f"- {item}" + (f": {evidence[item]}" if evidence.get(item) else "") for item in decide
    )


def _for_person(cfg, review, confirm, decide):
    """What a ready round's comment says when a person must act before the merge: the
    checklist items they decide, with the review's evidence, and the criteria the review
    could not verify."""
    text = " NexKit does not merge it by itself." if cfg["merge"]["auto"] else ""
    if decide:
        items = _decide_lines(review, decide)
        accept = (
            "Approve the pull request to accept them, and NexKit merges it"
            if cfg["merge"]["auto"]
            else "Approve the pull request to accept them, which turns `nexkit/review` green, "
            "then merge it"
        )
        text += (
            "\n\nOnly a person decides these checklist items, which the review found not "
            f"met:\n\n{items}\n\n{accept}. To change the code instead, comment `/nexkit fix "
            "<what to change>`."
        )
    if confirm:
        items = "\n".join(f"- {criterion}" for criterion in confirm)
        text += (
            "\n\nThe review could not verify these acceptance criteria. Confirm them before "
            f"merging:\n\n{items}"
        )
    return text


PERSON_LINE = (
    "NexKit changes nothing on this pull request: a person makes any change, then comments "
    "`/nexkit review` again."
)


def review_body(review, checks, person=False):
    """What a person acts on comes first: verdict, findings, criteria. Evidence is collapsed.
    With `person`, it says who makes any change."""
    given = review["output"]
    output = apply_criteria(given)
    approved = output["verdict"] == "approve"
    own = [_placed(f) for f in given["findings"]] if isinstance(given.get("findings"), list) else []
    shown_findings = [*own, *_unmet_findings(given, numbered=True)]
    findings = []
    for item in sorted(shown_findings, key=lambda f: f["severity"] != "blocking"):
        mark = "🛑 Blocking" if item["severity"] == "blocking" else "💡 Suggestion"
        findings.append(
            _long_item(
                f"- {mark}", item["body"], _location(item), collapse=item["severity"] != "blocking"
            )
        )
    previous, previous_evidence = [], []
    for item in output.get("previous_findings") or []:
        if item["resolution"] == "unresolved":
            mark = OPEN.get(item.get("severity"), "unresolved")
        else:
            mark = RESOLUTIONS.get(item["resolution"], item["resolution"])
        previous.append(f"- {mark}: {item['finding']}")
        if item.get("evidence"):
            previous_evidence.append(_long_item(f"- {mark}: {item['finding']}", item["evidence"]))
    criteria, criteria_evidence = [], []
    for n, item in enumerate(output.get("criteria") or [], 1):
        mark = CRITERION_MARKS[criterion_status(item)]
        test = f"`{item['test']}`" if item.get("test") else "no test"
        criteria.append(f"{n}. {mark} {item['criterion']} ({test})")
        criteria_evidence.append(
            _long_item(f"{n}. {mark} {item['criterion']}", item.get("evidence") or "")
        )
    checklist, checklist_evidence = [], []
    for n, item in enumerate(output.get("checklist") or [], 1):
        mark = CHECKLIST_MARKS[item["answer"]]
        if item.get("person") and item["answer"] == "not_met":
            mark = PERSON_NOT_MET
        checklist.append(f"{n}. {mark}: {item['item']}")
        checklist_evidence.append(
            _long_item(f"{n}. {mark}: {item['item']}", item.get("evidence") or "")
        )
    # GitHub numbers an ordered list from its first number, so a list under Evidence keeps
    # every item once one has evidence.
    if not any(i.get("evidence") for i in output.get("criteria") or []):
        criteria_evidence = []
    if not any(i.get("evidence") for i in output.get("checklist") or []):
        checklist_evidence = []

    lines = [
        f"### NexKit review: {'approve' if approved else 'changes requested'}",
        "",
        output["summary"].strip(),
    ]
    if person:
        lines += ["", PERSON_LINE]
    if given["verdict"] == "approve" and not approved:
        what = "an acceptance criterion" if _criteria(given, "unmet") else "a checklist item"
        lines += ["", f"NexKit requests changes because {what} is not met."]
    if output.get("decide") and not person:
        lines += [
            "",
            "A person decides the checklist items that are not met here (⚖️), such as one "
            "that accepts a risk. NexKit starts no fix round for them, and merges only once a "
            "person with write access approves this commit.",
        ]
    confirm = unverified(output)
    if confirm:
        lines += [
            "",
            "The review could not verify every acceptance criterion (❔). A person confirms "
            "them before the merge.",
        ]
    lines += _part("Things to look at", findings)
    lines += _part("Previous findings", previous)
    lines += _part("Acceptance criteria", criteria)
    lines += _part("Checklist", checklist)
    if checks:
        lines += [
            "",
            "**Checks**: "
            + ", ".join(
                f"{SKIPPED_ICON if c.get('skipped') else ICONS[c['passed']]} `{c['name']}`"
                for c in checks
            ),
        ]
    evidence = _part("Acceptance criteria", criteria_evidence)
    evidence += _part("Checklist", checklist_evidence)
    evidence += _part("Previous findings", previous_evidence)
    if evidence:
        # GitHub renders Markdown inside <details> only after a blank line.
        lines += ["", "<details><summary>Evidence</summary>", *evidence, "", "</details>"]
    return "\n".join(lines)


def review_continues(more):
    """The line that ends a review's start when it continues in `more` comments."""
    return f"*The review continues in the next {more} comment{'s' if more != 1 else ''}.*"


def review_part_body(url, part, parts, chunk):
    """The comment that holds `chunk`, the text of part number `part` of the `parts` that a
    review has, linking the review at `url`. It holds no marker: nothing reads it back."""
    return f"**Review, part {part} of {parts}.** Continued from [the review]({url}).\n\n{chunk}"


# The hidden first line of a review of NexKit's App: it names the workflow run that posted
# the review, so a `report` run again in the same run finds it (`post_review`).
REVIEW_RUN_PREFIX = "<!-- nexkit:review-run "


def review_run_marker(run_id):
    """The hidden line that starts a review posted by the run `run_id`."""
    return f"{REVIEW_RUN_PREFIX}{run_id} -->\n"


def review_comments(body, lead=""):
    """(the start of the review, the texts of the comments that continue it): `body` as one
    review when it fits `TEXT_LIMIT`, else its start, a line that says it continues and,
    in as few comments as it takes, the rest, with no text cut. The start begins with
    `lead`, which counts in the limit. The continuation is a comment of NexKit's App,
    where agent text must open no marker (`inert_markers`); `lead` is added after that."""
    if len(lead) + len(body) <= TEXT_LIMIT:
        return lead + body, []
    text = inert_markers(body)
    # The header of a further comment, as long as it can be.
    link = "https://github.com/" + "x" * 281
    count = max(2, -(-len(text) // TEXT_LIMIT))
    while count <= REVIEW_COMMENTS:
        end = f"\n\n{review_continues(count - 1)}"
        later = TEXT_LIMIT - len(review_part_body(link, count, count, ""))
        chunks = split_text(text, later, TEXT_LIMIT - len(end) - len(lead))
        if len(chunks) == count:
            return lead + chunks[0] + end, chunks[1:]
        count = max(count + 1, len(chunks))
    raise ValueError(f"The review would need more than {REVIEW_COMMENTS} comments.")


def _posted(gh, pr, head, first):
    """Whether NexKit's App already posted `first` as a review of `pr` at `head`. Only its
    whole text counts, so a review that anyone edited or copied never does."""
    return any(
        by_bot(review)
        and review.get("commit_id") == head
        and (review.get("body") or "").replace("\r\n", "\n") == first
        for review in gh.reviews(pr)
    )


def post_review(gh, pr, head, body):
    """Post `body` as a review of `pr` at `head`. A review longer than GitHub keeps in one
    is posted as its start, and the rest follows in comments on the pull request. A
    comment that cannot be posted stops the rest and warns: the round still ends.

    The review starts with a hidden line that names the run (`GITHUB_RUN_ID`). A review that
    the App already posted at `head` with that same text, from a `report` that GitHub
    stopped before it ended, is not posted again. A `GitHubError` from reading the reviews
    propagates: posting without looking could post the review twice."""
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    lead = review_run_marker(run_id) if run_id.isdigit() else ""
    first, chunks = review_comments(body, lead)
    if lead and _posted(gh, pr, head, first):
        print(f"The review of this run is already on #{pr}.")
        return
    review = gh.create_review(pr, head, first) or {}
    if not chunks:
        return
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    url = review.get("html_url") or f"{server}/{os.environ.get('GITHUB_REPOSITORY', '')}/pull/{pr}"
    for number, chunk in enumerate(chunks, 2):
        try:
            gh.comment(pr, review_part_body(url, number, len(chunks) + 1, chunk))
        except GitHubError as exc:
            print(
                f"::warning::Part {number} of the review could not be posted: "
                f"{autopilot.logged(exc)}"
            )
            return


def tick_plan(gh, issue, criteria, keep=(), since=None):
    """Edit the boxes of the *Acceptance criteria* in the plan comments of `issue`'s latest
    plan, so that each shows what the review verified: ticked for a criterion the review
    marked `met` or whose index is in `keep`, cleared for every other. Criteria and boxes
    match by position. With a different count no box changes. Only box states change, so the
    comments stay NexKit's record (`state.bot_record`) and the edit starts nothing.

    A writer's tick of a criterion the review marked `unverifiable` stays when it was made
    after `since`, the start of the head's latest round (see `state.confirmed_criteria`).
    The edit history of the plan's comments is read only when `since` is set and a box is
    ticked that the review did not mark `met`. A history that does not show the comment as it
    is now confirms nothing. Only the issue's latest plan is read."""
    comments = gh.comments(issue)
    plan = latest_plan(comments)
    first = next((c for c in comments if plan and c["id"] == plan["id"]), None)
    ordered = plan_comments(comments, first) if first else None
    if not ordered:
        return
    boxes = criteria_boxes([c.get("body") or "" for c in ordered])
    if len(boxes) != len(criteria):
        print(
            f"The plan of #{issue} has {len(boxes)} acceptance criteria and the review "
            f"{len(criteria)}, so no box changed."
        )
        return
    want = {i for i, c in enumerate(criteria) if criterion_status(c) == "met"} | set(keep)
    if since and any(
        ticked and criterion_status(criteria[i]) != "met"
        for i, (_, _, ticked, _) in enumerate(boxes)
    ):
        bodies = [c.get("body") or "" for c in ordered]
        now = [(box[0], box[2], box[3]) for box in boxes]
        histories = []
        for at, comment in enumerate(ordered):
            history = gh.comment_revisions(comment)
            # The history must end where the comment stands, or who ticked is unknown.
            if history and history[-1][1] is not None:
                last = [*bodies[:at], history[-1][1], *bodies[at + 1 :]]
                if [(b[0], b[2], b[3]) for b in criteria_boxes(last)] != now:
                    history = None
            histories.append(history)
        unverifiable = {i for i, c in enumerate(criteria) if criterion_status(c) == "unverifiable"}
        want |= set(confirmed_criteria(histories, since, gh.can_write)) & unverifiable
    changes = {}
    for i, (at, line, ticked, _) in enumerate(boxes):
        if ticked != (i in want):
            changes.setdefault(at, {})[line] = i in want
    for at, ticks in changes.items():
        gh.update_comment(ordered[at]["id"], with_ticks(ordered[at].get("body") or "", ticks))


def workflow_file(workflow_ref):
    """`owner/repo/.github/workflows/nexkit.yml@refs/heads/main` -> `nexkit.yml`."""
    return workflow_ref.split("@", 1)[0].rsplit("/", 1)[-1]


def config_check(error):
    """The failed check of a person's pull request whose `.nexkit/config.json` NexKit would
    refuse (see `route.head_config_error`)."""
    return {
        "name": CONFIG_PATH,
        "run": "nexkit doctor",
        "exit_code": 1,
        "passed": False,
        "seconds": 0,
        "output": error,
    }


def status_text(text):
    """`text` as it is, or cut at the last word boundary to end, with a note that says so,
    within a commit status's limit."""
    if len(text) <= STATUS_LIMIT:
        return text
    room = STATUS_LIMIT - len(STATUS_CUT)
    cut = text[: room + 1].rsplit(" ", 1)[0] or text[:room]
    return cut[:room].rstrip() + STATUS_CUT


def config_status(error):
    """The `nexkit/checks` description for that pull request."""
    text = f"NexKit would refuse {CONFIG_PATH}: {one_line(error)}"
    return status_text(text)


def config_line(error, head):
    """What the round's comment says of it."""
    return (
        _said(f"❌ NexKit would refuse the `{CONFIG_PATH}` of `{head[:7]}`:", error)
        + "\n\nNexKit reads its configuration from the default branch, so once this merged it "
        "would refuse every command, the one on the pull request that corrects it included. "
        "`nexkit doctor` shows the same error; correct the file, then comment `/nexkit review` "
        "again."
    )


def _set_statuses(gh, head, checks, review, url, review_error="", config_error=""):
    """Set both commit statuses from check results and a review output (None: not run).
    `review_error` says why a review that did not complete stopped; `config_error` why
    NexKit would refuse the configuration the pull request brings."""
    checks_ok = checks is not None and all(c["passed"] for c in checks)
    if config_error:
        text = config_status(config_error)
    elif checks_ok:
        text = "Checks passed"
    else:
        text = "Checks did not run" if checks is None else "Some checks failed"
    gh.set_status(head, "nexkit/checks", "success" if checks_ok else "failure", text, url)
    verdict = review["verdict"] if review else None
    if verdict:
        if verdict != "approve":
            text = "AI review requested changes"
        elif to_decide(review):
            count = len(to_decide(review))
            items = "item" if count == 1 else "items"
            text = f"A person decides {count} checklist {items} that the review found not met"
        elif review.get("carried"):
            text = f"AI review of {review['carried'][:7]} carried over; the change is the same"
        elif unverified(review):
            text = "AI review approved; a person confirms the criteria it could not verify"
        else:
            text = "AI review approved"
        # Items a person decides hold the merge until their approval, which turns it green.
        passed = verdict == "approve" and not to_decide(review)
        gh.set_status(head, "nexkit/review", "success" if passed else "failure", text, url)
    else:
        text = "AI review did not complete"
        if review_error:
            text = f"{text}: {review_error}"
        gh.set_status(head, "nexkit/review", "error", status_text(text), url)
    return checks_ok, verdict


MOVED_UNCONFIRMED = (
    "the review job read another head than the one it checked out and ran no agent, but the "
    "pull request's head had not moved when NexKit reported"
)


def unconfirmed_move(reviewed):
    """The review result `reviewed`, with a `moved` one (`agent.head_moved_result`) turned into a
    transient review error, so the review runs again after its wait. The result is untrusted, as
    the agent step could rewrite the artifact: `report` decides a move only from its own read of
    the head (`_stopped_by_push`), and what is left here is a move it could not confirm, such as
    a force-push that moved the head back. Its text is `MOVED_UNCONFIRMED`, never the artifact's."""
    if not reviewed or reviewed.get("status") != "moved":
        return reviewed
    return {
        "stage": "review",
        "status": "error",
        "transient": True,
        "error": MOVED_UNCONFIRMED,
        "tokens": {"input": 0, "cached": 0, "output": 0},
    }


def review_failure(reviewed):
    """(reason, message) for a round whose review gave no verdict: why it stopped, from the
    review's result, and what a person can do about it."""
    if not reviewed:
        reason = "the review job left no result"
    elif reviewed.get("error"):
        reason = one_line(reviewed["error"])
    else:
        reason = "the review agent returned no verdict"
    # A transient error, such as a 403 from a page in front of the API, runs again by itself.
    if reviewed and not reviewed.get("transient") and ACCESS_ERROR.search(reason):
        advice = (
            "Another try will stop the same way until the review agent's secrets are fixed: "
            f"see [Troubleshooting]({TROUBLESHOOTING}). Then comment `/nexkit review`."
        )
    else:
        advice = "Comment `/nexkit review` to try again."
    if reviewed and reviewed.get("error"):
        said = _said("The AI review did not complete:", reviewed["error"])
    else:
        said = f"The AI review did not complete: {reason}"
    return reason, f"{said}\n\n{advice}"


def _restore_statuses(gh, sha, feedback, url):
    """Replace the pending statuses `route` set on a commit this run did not check."""
    feedback = feedback or {}
    if feedback.get("head") == sha:
        _set_statuses(gh, sha, feedback.get("checks"), feedback.get("review"), url)
        return
    for context in progress.STATUS_CONTEXTS:
        gh.set_status(sha, context, "error", "The NexKit round did not finish", url)


def _text(item, key):
    return str(item.get(key) or "").strip()


def open_conflicts(agent, base):
    """The conflicts with the base branch that a blocked fix round left for a person."""
    found = (agent.get("output") or {}).get("open_conflicts") or []
    items = [conflict_names(i) for i in found if i]
    if agent.get("status") != "blocked" or not items:
        return ""
    lines = [f"**Conflicts with `{base}` that need your decision**", ""]
    for item in items:
        lines += [
            f"- `{_text(item, 'location')}`",
            f"  - `{base}`: {_text(item, 'base_change')}",
            f"  - This pull request: {_text(item, 'this_change')}",
            f"  - **Question:** {_text(item, 'question')}",
            *_options(item),
        ]
    lines += [
        "",
        "Answer in one comment on the issue: `/nexkit plan` followed by your decisions, for "
        f"example `/nexkit plan Keep the check from {base} and add this pull request's "
        "endpoint after it.` `/nexkit fix` is refused while the round waits for answers. "
        f"The next round merges `{base}` again, follows your note and resolves the "
        "other conflicts itself.",
    ]
    return "\n".join(lines)


def _options(item, indent="    "):
    """An agent's question's options, with their marks."""
    found = questions([item])
    if not found:
        return []
    return [f"{indent}- {option}{option_marks(found[0], option)}" for option in found[0]["options"]]


def blocked_questions(agent):
    """The decisions a blocked round asks of a person, other than conflicts."""
    items = questions((agent.get("output") or {}).get("questions"))
    if agent.get("status") != "blocked" or not items:
        return ""
    lines = ["**Decisions needed**", ""]
    for item in items:
        lines += [f"- {item['question']}", *_options(item, "  ")]
    return "\n".join(lines)


def _autopilot_fields(agent):
    """What autopilot reads from a run that stopped: the questions of a blocked round,
    whether the agent ran out of time, and the protected paths its change needs, which
    only a person changes."""
    fields = {}
    if agent and agent.get("timed_out"):
        fields["timed_out"] = True
    found = round_questions(agent)
    if found:
        fields["questions"] = stored_questions(found)
    protected = protected_paths(agent)
    if protected and agent.get("status") == "blocked":
        fields["protected_paths"] = protected
    finding = no_change_finding(agent)
    if finding and agent.get("stage") == "implement" and any(q.get("closes") for q in found):
        # The round recommends closing the issue with this finding.
        fields["no_change"] = finding
    return fields


def protected_paths(agent):
    """The protected paths a plan or round says its change needs, as the agent job kept
    them: only paths that are protected."""
    found = protected_of((agent or {}).get("output"))
    return [path for path in found if isinstance(path, str)][:20]


def no_change_finding(agent):
    """What an agent found when it says no change is needed, with the runs that passed on
    the default branch since the CI runs the issue names, or ""."""
    finding = filled(((agent or {}).get("output") or {}).get("no_change"))
    if not finding:
        return ""
    passed = passed_lines((agent or {}).get("passed_since"))
    return "\n\n".join([finding, *(["\n".join(passed)] if passed else [])])


def _no_change(gh, cfg, decision, agent):
    """An implement round that found no change is needed, where the issue or its plan says
    to stop then: close the issue as completed, with the agent's finding."""
    from .host import Refused, no_change_found, refused_reason

    issue = decision["issue"]
    finding = no_change_finding(agent)
    try:
        # The issue closes only as the engine ends the item, on the agent's own finding.
        found = filled(((agent or {}).get("output") or {}).get("no_change"))
        no_change_found(gh, cfg, decision, found, write=True)
    except Refused as exc:
        message = f"No change is needed, but NexKit did not close #{issue}: the engine refused"
        return {
            "outcome": "close_failed",
            "summary": f"{message} to decide.\n\n{finding}",
            "attention": refused_reason(exc, decision.get("pr")),
            "agents": agents_ran(agent),
        }
    try:
        gh.close_issue(issue, "completed")
    except GitHubError as exc:
        message = f"No change is needed, but NexKit could not close #{issue}: {exc}"
        return {
            "outcome": "close_failed",
            "summary": f"{message}\n\n{finding}",
            "attention": needs_person("close_failed", cfg, found={"error": str(exc)}),
            "agents": agents_ran(agent),
        }
    lines = [f"No change is needed, so NexKit closed #{issue} as completed.", "", finding]
    if cfg["close_parent_issues"]:
        # At once, for this round's comment; the `issues: closed` run finds nothing left.
        lines += ["", *close_parents_safely(gh, cfg, issue)]
    return {
        "outcome": "no_change",
        "summary": "\n".join(lines).strip(),
        "agents": agents_ran(agent),
    }


def _already_on_base(gh, cfg, decision, agent):
    """A fix round that found, before its agent, that the base branch already holds the
    pull request's change: close it and its issue (see `maintain.close_on_base`)."""
    from .host import Refused, on_base_found, refused_reason

    target = {**decision, "merge_base": agent.get("merge_base") or decision["base"]}
    try:
        # The pull request and its issue close only as the engine ends the item.
        on_base_found(gh, cfg, decision, write=True)
    except Refused as exc:
        outcome, commit = "on_base_failed", agent.get("on_base")
        reason = refused_reason(exc, decision.get("pr"))
        by = f", brought by {commit}" if commit else ""
        text = (
            f"`{decision['base']}` already holds the change of this pull request{by}, but "
            "NexKit's engine refused to decide, so NexKit did not close it."
        )
    else:
        outcome, text, commit = close_on_base(gh, cfg, target, agent.get("on_base"))
        reason = needs_person(outcome, cfg)
    fields = {"on_base": commit} if commit else {}
    _stop_round(gh, cfg, decision, agent, outcome, text, reason, **fields)
    return {"outcome": outcome, "summary": text, "attention": reason}


def _stage_failure(decision, agent, publish):
    """(outcome, message) when the agent or publish stage stopped, otherwise None."""
    action = decision["action"]
    if agent is None:
        return "agent_failed", f"NexKit could not run the {action} agent."
    if publish.get("issue_closed"):
        return "issue_closed", (
            f"#{decision['issue']} closed while the {action} round ran, so NexKit published "
            "nothing."
        )
    if agent["status"] != "done":
        message = _said(f"NexKit stopped during {action}:", agent["error"])
        extra = [blocked_questions(agent), open_conflicts(agent, decision["base"])]
        return "agent_" + agent["status"], "\n\n".join([message, *filter(None, extra)])
    if not publish.get("published") and not publish.get("recheck") and not publish.get("no_change"):
        reason = publish.get("error") or "the publish job failed"
        return "publish_failed", _said(f"NexKit could not publish the {action} result:", reason)
    return None


def _failure_error(agent, publish):
    """The error of the agent or publish stage that stopped, or ""."""
    if agent and agent.get("status") not in ("done", "blocked"):
        return str(agent.get("error") or "")
    return str(publish.get("error") or "") if agent else ""


def _with_finding(reason, agent):
    """`reason` with what the fix agent found when it changed nothing, so that a person
    sees it in the mention and in `nexkit status`."""
    output = (agent or {}).get("output") or {}
    found = str(output.get("cause") or output.get("summary") or "").strip()
    if not reason or not found:
        return reason
    found = autopilot.quoted(found)
    if "\n" in reason:
        # After a list, as a paragraph of its own.
        return f"{reason}\n\nThe agent found: {found}"
    if found.startswith("\n"):
        # A block of its own, after a sentence.
        return f"{textutil.ended(reason)}\n\nThe agent found: {found}"
    return f"{reason.rstrip('.')}; the agent found: {found}"


def _listed(intro, lines, where, room=LISTED_LIMIT):
    """`intro`, then `lines` as a Markdown list, each whole, so that a person decides from
    the mention alone. Only a list longer than `room` characters ends early, at the end of
    a word, and `intro` then says so and that `where` lists everything."""
    text = "\n".join(lines)
    if len(text) <= room:
        return f"{intro}:\n\n{text}"
    kept = []
    for line in lines:
        left = room - sum(len(k) + 1 for k in kept)
        if len(line) <= left:
            kept.append(line)
            continue
        cut = line[: max(left - 2, 0)]
        cut = cut[: cut.rfind(" ")].rstrip() if " " in cut.strip() else ""
        if cut:
            # A cut within a code span closes it.
            kept.append(cut + ("…`" if cut.count("`") % 2 else "…"))
        break
    return (
        f"{intro} (NexKit cut this list to fit GitHub's limit on a comment; {where} has it "
        "whole):\n\n" + "\n".join(kept)
    )


def _quoted_lines(items):
    """One list line per item, in a code span, whole."""
    return [f"- {textutil.inline(item)}" for item in items]


def _decided_line(item, evidence):
    """The list line of a checklist item that a person decides, with the evidence for it
    whole: in a code span after it, or in a block under it."""
    line = f"- {textutil.inline(item)}"
    if not evidence:
        return line
    found = autopilot.quoted(evidence, indent=2)
    return f"{line}:{'' if found.startswith(chr(10)) else ' '}{found}".rstrip()


def _question_lines(items):
    """The questions, numbered, each with its options and the marks on them, whole: what a
    person answers with."""
    lines = []
    for number, item in enumerate(questions(items), 1):
        lines.append(f"{number}. {textutil.inline(item['question'])}")
        lines += [
            f"   - {textutil.inline(option)}{option_marks(item, option)}"
            for option in item["options"]
        ]
    return lines


def _take_changes(gh, cfg, issue):
    """Take the writers' comments and edits of work item `issue` that arrived while the round
    ran (`host.take` with `changes_only`), so that the engine decides the round's end with a
    change of requirements that the host already knows about. A command, a review or a label
    change stays at its source for its own run. A take that fails only warns: the round ends
    as it would without it."""
    from . import host, item_state

    try:
        taken = host.take(gh, cfg, issue, changes_only=True)
    except (host.Refused, item_state.StateError, item_state.Moved, GitHubError) as exc:
        print(
            f"::warning::Could not take the events of #{issue} before the round's end: "
            f"{autopilot.logged(exc)}"
        )
        return
    print(f"Took {len(taken)} event(s) of #{issue} before the round's end.")


def _mark_answer_waits(gh, decision, agent):
    """After autopilot's answers to a blocked `/nexkit go` are stored, mark the issue *blocked by*
    each open issue that its recommended options wait for (`autopilot.answer_waits`), so that no
    run starts until they close. A failure leaves the issue unmarked, and its round may run again
    before the issue closes: the job log says so."""
    waits = autopilot.answer_waits(round_questions(agent))
    if not waits:
        return
    number = decision["issue"]
    try:
        autopilot.mark_prerequisites(gh, gh.issue(number), waits)
    except GitHubError as exc:
        print(
            f"::warning::Could not mark #{number} blocked by the issue its answer waits for, so "
            f"its round may run again early: {autopilot.logged(exc)}"
        )


def _taken(gh, cfg, number):
    """Whether autopilot takes issue `number` (`host.item_taken`)."""
    from .host import item_taken

    return item_taken(gh, cfg, number)


def _without_sweep(do, pull):
    """`do`, which waits for autopilot's sweep to let the run go (`LET_GO`), for an item that
    autopilot does not take: the person ends the run's stored state instead (`CLEAR_STATE`,
    `PUSH_REVIEW`)."""
    read, _, then = do.removesuffix(f" {LET_GO}").rpartition(", then ")
    if pull:
        return f"{read}, {PUSH_REVIEW}"
    return f"{read}, {CLEAR_STATE}, then {then}"


def needs_person(
    outcome,
    cfg,
    plan=None,
    resume=None,
    confirm=(),
    decide=(),
    evidence=None,
    found=None,
    answer=None,
    gh=None,
    number=None,
):
    """The reason a person is needed after a run, or None: what to do, then why NexKit does
    not, with what the run found that shows where to look (see `autopilot.person`). It
    follows only the outcome and the run's structured output, never a judgment by the
    agent. `confirm` holds the criteria a ready round's review could not verify, and
    `decide` the checklist items not met that a person decides, with what the review found
    for each in `evidence`. Each of them, and each question, is listed whole. `found`
    may name `questions` (a blocked round's), `pull` (the run is a pull request's round),
    `go` (the run is a `/nexkit go` with no pull request, which leaves the item to a new plan),
    `error`, `failing` (the names of checks that still fail), `findings` (the review's
    blocking findings), `refused` (`refusal.explain` for a refused merge) and
    `timed_out`. For a plan, `answer` holds the engine's actions after the plan's result
    (`host.plan_finished`), whose `needPerson` this words, and None when it refused it."""
    found = found or {}
    if outcome == "planned":
        return _planned(plan or {}, answer, cfg)
    if outcome in ("merge_waiting", autopilot.SPLIT_WAITING):
        # Only a round whose issue autopilot's sweeps look at waits like this.
        return None
    if outcome == "ready":
        if found.get("requirements"):
            # A change of requirements that no round carries: no approval ends it, and nothing
            # here is left for one to accept (the engine's cause `requirementsUncarried`).
            return autopilot.person(CARRY_DO.format(pr=found["requirements"]), CARRY_WHY)
        if decide:
            accept = (
                "approve the pull request to accept them, which NexKit then merges"
                if cfg["merge"]["auto"]
                else "approve the pull request to accept them, then merge it"
            )
            confirmed = " and confirm the criteria the review could not verify" * bool(confirm)
            evidence = evidence or {}
            lines = [_decided_line(item, evidence.get(item)) for item in decide]
            if confirm:
                lines += ["", "The review could not verify these acceptance criteria:", ""]
                lines += _quoted_lines(confirm)
            return autopilot.person(
                f"decide the checklist items in the round's comment{confirmed}: {accept}, or "
                "comment `/nexkit fix <what to change>`",
                _listed(
                    "only a person decides these checklist items, which the review found not met",
                    lines,
                    "the round's comment",
                ),
            )
        if confirm:
            then = (
                "approve the pull request, which NexKit then merges"
                if cfg["merge"]["auto"]
                else "merge the pull request"
            )
            return autopilot.person(
                "confirm from the diff and the checks the acceptance criteria that the review "
                f"could not verify, then {then}",
                _listed(
                    "the review could not verify these acceptance criteria",
                    _quoted_lines(confirm),
                    "the round's comment",
                ),
            )
        return None if cfg["merge"]["auto"] else READY
    if outcome == "paused":
        return None if resume else PAUSED_REASON
    if outcome not in NEEDS_PERSON:
        return None
    do, why = NEEDS_PERSON[outcome]
    if found.get("go"):
        do = GO_STOPPED.get(outcome, do)
    elif found.get("plan") and outcome == "agent_error":
        # The plan's stop reached the engine, so the command starts at once, with no sweep.
        do = PLAN_ERROR
    if LET_GO in do and not found.get("taken", True):
        do = _without_sweep(do, bool(found.get("pull")))
    if outcome == "retry_failed" and found.get("stops") == 1:
        why = (
            "the run stopped on a transient error, and with `retry.wait_minutes` empty NexKit "
            "does not run a command again"
        )
    elif outcome == "retry_failed" and found.get("stops"):
        why = (
            f"the run stopped on a transient error {_times(found['stops'])}, the last after "
            "every wait of `retry.wait_minutes`"
        )
    if outcome == "agent_blocked" and not questions(found.get("questions")):
        do, why = BLOCKED_NOTHING
        if found.get("pull"):
            do = BLOCKED_NOTHING_PULL_DO
    elif outcome == "agent_blocked" and found.get("plan"):
        # A plan that stopped leaves the item `failed`, which only a new plan starts from.
        do = PLAN_BLOCKED
    elif outcome == "agent_blocked" and found.get("pull") and autopilot.replans(found):
        do = autopilot.REPLAN_IN_PULL_DO
    elif outcome == "agent_blocked" and found.get("pull"):
        do = "answer the questions in the round's comment with `/nexkit plan <answers>`"
    if outcome == "agent_blocked" and questions(found.get("questions")):
        where = "the round's comment" if found.get("pull") else "the run's comment"
        why = _listed(why, _question_lines(found["questions"]), where)
    if outcome == "agent_error" and found.get("setup_repeated"):
        why = (
            f"`setup` fails the same way on each try: {textutil.inline(found['setup_repeated'])} "
            "stopped with the same error as the run before, so the base branch may need a fix "
            "before any run can pass"
        )
    if outcome == "agent_error" and found.get("timed_out"):
        do = (
            "comment `/nexkit plan` to split the issue into parts that each fit one session, "
            "or raise the stage's `timeout_minutes`, then post the command again"
        )
        if found.get("go"):
            do = (
                "comment `/nexkit plan` to split the issue into parts that each fit one session, "
                "or to plan it again once you raised the stage's `timeout_minutes`"
            )
        why = "the agent ran out of time before it finished"
    elif outcome in ("agent_error", "publish_failed", "close_failed", "retry_failed"):
        if found.get("error"):
            why += ": " + autopilot.quoted(found["error"])
    if outcome == "review_failed" and found.get("error"):
        if ACCESS_ERROR.search(found["error"]):
            do = "fix the review agent's secret, then comment `/nexkit review`"
            why = "the AI review could not sign in, and another try stops the same way"
        why += ": " + autopilot.quoted(found["error"])
    if outcome == "needs_human":
        failing = [textutil.inline(name) for name in found.get("failing") or []]
        what = []
        if failing:
            what.append(f"check{'s' if len(failing) > 1 else ''} {', '.join(failing[:5])} fail")
        findings = found.get("findings") or []
        if findings:
            plural = "s" if len(findings) > 1 else ""
            first = findings[0]
            where, line = place(first)
            where += f":{line}" if where and line else ""
            at = f", the first at {textutil.inline(where)}" if where else ""
            what.append(f"the review has {len(findings)} blocking finding{plural}{at}")
        if what:
            why = " and ".join(what) + ", and no automatic fix rounds remain"
    if outcome == "merge_refused" and found.get("refused"):
        do, why = found["refused"]
    return autopilot.person(do, why)


def _planned(plan, actions, cfg):
    """Why a person is needed after the plan `plan`, in the GitHub host's own words: the reason of
    the `needPerson` that the engine answered with when it took the plan's result (`actions`, from
    `host.plan_finished`), under the item's own policies. No `needPerson` means the engine carries
    on, and a clean plan that waits for the `/nexkit go` of whoever asked for it mentions nobody.
    `actions` None, when the engine refused the result, gives the refusal's reason."""
    from .host import SPLIT_WAITS, Unfit, refused_reason, split_wait

    if actions is None:
        return refused_reason(Unfit("The engine did not take the plan's result."))
    found = [action["reason"] for action in actions if action["kind"] == "needPerson"]
    if not found:
        return None
    reason = found[0]
    if reason == "approval":
        if plan.get("too_large"):
            return TOO_LARGE
        return NO_CHANGE_PLAN if filled(plan.get("no_change")) else None
    if reason == "handMadeChange":
        return autopilot.protected_reason(protected_of(plan))
    if reason == "askedAgain":
        return autopilot.REPEATED
    if reason in ("question", "closeRecommended"):
        why = "the plan asks for decisions that are the owner's to make"
        if questions(plan.get("questions")):
            why = _listed(why, _question_lines(plan["questions"]), "the plan comment")
        return autopilot.person("answer the plan's questions with `/nexkit plan <answers>`", why)
    if reason in SPLIT_WAITS:
        parts = planned_parts({}, plan_record(plan))
        limits = cfg["autopilot"]
        return split_wait(reason, parts, limits["max_parts"], limits["max_depth"])
    return refused_reason(Unfit(f"The engine waits for a person for {reason!r} after a plan."))


def notify(gh, cfg, number, reason):
    """Mention the people in `notify` once, in a new comment: GitHub notifies people
    mentioned in a new comment, not in an edited one."""
    text = autopilot.mention_text(cfg, reason) if reason else None
    if not text:
        return
    try:
        gh.comment(number, text)
    except GitHubError as exc:
        print(f"warning: could not mention {', '.join(cfg['notify'])}: {exc}", file=sys.stderr)


def _times(count):
    return "once" if count == 1 else "twice" if count == 2 else f"{count} times"


def run_status(outcome):
    if outcome in ("paused", autopilot.RETRY_WAITING):
        # It runs again after the reset, or after the wait of `retry.wait_minutes`.
        return PAUSED
    if outcome == "retry":
        # The command runs once more in a run of its own.
        return CONTINUED
    return SUCCESS if outcome in COMPLETED else FAILURE


def _transient(decision, agent, publish, needs, stage="agent"):
    """The error of a stage that stopped for a reason another try may pass, or None: a
    transient error of the agent or of GitHub while `publish` wrote, a job that failed as a
    whole, or, in a round NexKit started itself, a branch that moved while the agent
    worked. A job a person cancelled is never one."""
    result = (needs.get(stage) or {}).get("result")
    if result == "cancelled":
        return None
    if result == "skipped":
        # The review runs only after the checks: when their job failed as a whole, that
        # job is what another try may pass.
        for job in ("shards", "verify", "combine"):
            if (needs.get(job) or {}).get("result") == "failure":
                return f"the {job} job ended without a result"
        return None
    if agent is None:
        return f"the {stage} job ended without a result"
    if agent.get("status") == "error" and agent.get("transient"):
        return agent.get("error") or "a transient error"
    if stage == "agent" and publish.get("moved") and _automatic(decision):
        return publish.get("error")
    if stage == "agent" and not publish and (needs.get("publish") or {}).get("result") == "failure":
        # The publish job ended without its outcome, as when it ran out of time while GitHub
        # failed, or lost its runner.
        return "the publish job ended without a result"
    if stage == "agent" and publish.get("transient"):
        # Every try of a push or a GitHub write failed on a server error, a rate limit or
        # a dropped connection (see `publish.WAITS`).
        return publish.get("error") or "a transient error of GitHub"
    return None


def _automatic(decision):
    return bool(decision.get("auto") or decision.get("autopilot"))


def _retry(gh, decision, command, number, workflow_ref, default_branch, answer, sends=None):
    """Start `command` again after a transient error, with the same note for the same
    command, as the engine answers (`answer`, from `host.stage_transient` or
    `host.round_ended`, never `("failed",)`): at once, or later after the next wait of
    `retry.wait_minutes`, by `maintain.resume_paused`. Returns the inputs of the run it
    starts, for the run's `next` (see `autopilot._handed_on`), or for one that waits, its
    resume record with `at` and `retry`, its number. A run at once is not sent here: its inputs
    go on `sends`, which `report` sends once the round's comment holds them as `next`. With no
    `sends`, a run at once is not started: the inputs say what the first try started."""
    count, until = answer[-1], answer[1] if answer[0] == "later" else None
    same = command == progress.COMMANDS[decision["action"]]
    note = (decision.get("note") or "") if same else ""
    if same:
        auto = auto_input(decision, retry=count)
    else:
        auto = auto_input({"autopilot": decision.get("autopilot")}, retry=count)
    inputs = {"command": command, "number": str(number), "note": note, "auto": auto}
    if until:
        return {**inputs, "at": until, "retry": count}
    if sends is not None:
        sends.append((inputs, dispatches.ROUND))
    return inputs


def _earlier_runs(gh, decision):
    """The markers of the runs before this run again that stopped on a transient error,
    oldest first: one for each run since the person's or NexKit's command they repeat. A
    review that a stage of `/nexkit go` handed on keeps that stage's runs on the issue."""
    count = int(decision.get("retry") or 0)
    if not count:
        return []
    numbers = [decision.get("pr"), decision["issue"]] if decision.get("pr") else [decision["issue"]]
    found = []
    for number in dict.fromkeys(n for n in numbers if n):
        for comment, run in run_comments(gh.comments(number)):
            if run.get("transient_error") and run.get("url") != run_url():
                found.append((comment.get("created_at") or "", comment["id"], run))
    found.sort(key=lambda item: item[:2])
    runs = []
    for _, _, run in found:
        # A `/nexkit go` that went on in its pull request shows its error in both places.
        if not runs or runs[-1].get("url") != run.get("url"):
            runs.append(run)
    return runs[-count:]


def _earlier_errors(gh, decision):
    """The transient errors that the runs before this run again stopped on, oldest first."""
    return [run["transient_error"] for run in _earlier_runs(gh, decision)]


def _setup_signature(agent):
    """The signature of the `setup` failure that `agent` stopped on (`checks.setup_signature`),
    or None when it stopped on anything else or on output that reads like an outage."""
    failed = (agent or {}).get("setup")
    if not isinstance(failed, dict) or (agent or {}).get("status") != "error":
        return None
    return setup_signature(failed)


def _repeated_setup(gh, decision, signature):
    """Whether the run before this run again stopped on a `setup` failure with `signature`,
    the same command, exit code and error output, so that another try fails the same way
    (see docs/merges-and-waits.md#transient-errors)."""
    if not signature or not int(decision.get("retry") or 0):
        return False
    earlier = _earlier_runs(gh, decision)
    return bool(earlier) and earlier[-1].get("setup_failure") == signature


def errors_text(errors):
    """The transient errors of a command's runs so far, numbered, for its comment."""
    lines = []
    for i, error in enumerate(errors, 1):
        found = textutil.shown(error, indent=3)
        lines.append(f"{i}.{'' if found.startswith(chr(10)) else ' '}{found}".rstrip())
    return "Transient errors so far:\n\n" + "\n".join(lines)


# An implement round that changed files and also filled `no_change` (see
# `agent.set_aside_finding`): the text is a note, and the issue stays open.
NO_CHANGE_NOTE = "**Note from the implement agent:** "
NO_CHANGE_KEPT = (
    "The agent wrote this note as a finding that no change is needed, but it changed files, "
    "so NexKit published the change and keeps the issue open."
)


# What a report that runs again says when the item has moved on since its first try stored this
# run's stop: a later event, such as a resume or a person's command, owns the item now.
MOVED_ON_LINE = (
    "NexKit's stored state had already moved on past this stop, so this report starts nothing."
)
RETRY_LINE = (
    "The error looks transient, from the service, the network or the runner rather than the "
    "work, so NexKit runs the command {when}."
)
# A `setup` command that failed (`cli._agent` marks it transient): NexKit never reads its
# output to judge that, so the line says only why it counts as transient.
SETUP_RETRY_LINE = (
    "A registry or mirror may have been down, so NexKit counts a `setup` failure as "
    "transient and runs the command {when}."
)
# A session that gave no result that fits (`agent.unfit`), even when asked for it alone.
UNFIT_RETRY_LINE = (
    "The agent gave no result that fits{asked}. Another run may give one, so NexKit runs "
    "the command {when}."
)


def retry_line(result, again=None, total=1):
    """Why NexKit runs a stage's command again after `result`, and when: `again` is what
    `_retry` returned, and `total` how many runs again `retry.wait_minutes` allows. A
    session that gave no fitting result, or a `setup` failure, has its own line."""
    result, again = result or {}, again or {}
    number = again.get("retry") or 1
    if again.get("at"):
        when = f"again after {shown(again['at'])}: run again {number} of {total}"
    elif total > 1:
        when = f"again now: run again {number} of {total}"
    else:
        when = "once more"
    if result.get("unfit"):
        asked = ", even when asked for it alone" * bool(result.get("asked_again"))
        line = UNFIT_RETRY_LINE.format(asked=asked, when=when)
    elif isinstance(result.get("setup"), dict):
        line = SETUP_RETRY_LINE.format(when=when)
    else:
        line = RETRY_LINE.format(when=when)
    if again.get("at"):
        line += " A new command here replaces this."
    return line


def _retrying(gh, cfg, decision, result, error, again, message, line=None, before=None):
    """(outcome, message, fields) of a run whose command runs again after a transient
    error, as `_retry` started it or made it wait. The fields go into its marker: its
    error, for the next run's list, and what it started or waits to start. `line` replaces the
    line that says why it runs again (the update of a head behind its base, `_setup_line`), and
    `before` goes in front of it (why the head was not updated, `_not_updated`)."""
    total = len(cfg["retry"]["wait_minutes"])
    line = line or retry_line(result, again, total)
    message = f"{message}\n\n{textutil.followed(before, line) if before else line}"
    errors = [*_earlier_errors(gh, decision), error]
    if len(errors) > 1:
        message += f"\n\n{errors_text(errors)}"
    fields = {"transient_error": str(error)}
    signature = _setup_signature(result)
    if signature:
        fields["setup_failure"] = signature
    if again.get("at"):
        return autopilot.RETRY_WAITING, message, {**fields, "resume": again}
    return "retry", message, {**fields, "next": again}


def _retried(gh, decision, error, message, before=None):
    """The message of a run that stopped on a transient error with no run again left, with
    every error of the command's runs so far, and `before`, why a head behind its base was not
    updated."""
    if before:
        message += f"\n\n{before}"
    errors = [*_earlier_errors(gh, decision), error]
    if len(errors) > 1:
        message += f"\n\n{errors_text(errors)}"
    return message


def _setup_behind(gh, decision):
    """`{"conflicts": bool}` when the head of the pull request of a fix round whose `setup`
    stopped is behind its base branch, with whether GitHub shows it conflicting, else None: a
    head that is not behind, or that GitHub cannot say about. One read, no wait: an unknown
    state counts as no conflict, and GitHub refuses the update of a head that conflicts."""
    pr, head = decision["pr"], decision.get("head")
    if not head:
        return None
    try:
        if not is_behind(gh, gh.branch_sha(decision["base"]), head):
            return None
        pull = gh.pull(pr)
    except GitHubError:
        return None
    dirty = pull.get("mergeable") is False or pull.get("mergeable_state") == "dirty"
    return {"conflicts": dirty}


def _setup_update(gh, decision):
    """(new head, None) after GitHub's update-branch call brought the head of the pull request
    of `decision` up to date with its base, or (None, why) when GitHub refused or the head did
    not move. No review starts: the fix round runs again."""
    pr, old = decision["pr"], decision["head"]
    try:
        gh.update_branch(pr, old)
        for _ in range(UPDATE_TRIES):
            head = gh.pull(pr)["head"]["sha"]
            if head != old:
                return head, None
            time.sleep(UPDATE_WAIT)
    except GitHubError as error:
        return None, str(error)
    return None, "the head did not move"


def _updated_head(gh, decision):
    """What this run's update of the head of the pull request of `decision` did, read from the
    pull request for a `report` run again, as `_setup_update` gives it: (new head, None), or
    (None, why) when the head did not move."""
    head = gh.pull(decision["pr"])["head"]["sha"]
    if head != decision["head"]:
        return head, None
    return None, "the head did not move"


def _setup_line(decision, new):
    """What NexKit did after a `setup` failure on a head behind its base: it updated the head
    and runs the fix again on the new one."""
    old, base, command = decision["head"][:7], decision["base"], progress.COMMANDS["fix"]
    return (
        f"`setup` failed on `{old}`, which is behind `{base}`: NexKit merged `{base}` into the "
        "branch through GitHub's update-branch call and runs "
        f"`/nexkit {command}` again on `{new[:7]}`."
    )


def _not_updated(decision, why, withheld, label):
    """Why NexKit did not update a head behind its base after a `setup` failure, for the round's
    comment. The engine says why it started no update (`withheld`, its `updateWithheld`, from
    `host.stage_transient`), and the comment only words it. GitHub's refusal of an update that
    started (`why`), the host's own result, comes first. `label` is only read for the words of a
    hold. With no reason, because the engine refused, or this is a run again that stored the stop
    before, the comment says the engine asked for no update."""
    old, base = decision["head"][:7], decision["base"]
    if why:
        reason = f"GitHub refused the update: {autopilot.quoted(why)}"
    elif withheld == "conflicts":
        reason = f"it conflicts with `{base}`"
    elif withheld == "conflictPolicy":
        reason = "`conflicts.auto_resolve` is off"
    elif withheld == "updatesUsedUp":
        reason = "its `conflicts.max_rounds` updates are used up"
    elif withheld == "hold" and label == UNREAD_HOLD:
        reason = "it could not read whether a label holds the issue"
    elif withheld == "hold":
        reason = f"a label holds the issue (`{label}`)" if label else "a label holds the issue"
    elif withheld == "ranAgain":
        reason = "the command already ran again after an error"
    elif withheld == "noRetry":
        reason = "`retry.wait_minutes` lists no run again"
    else:
        reason = "the engine asked for no update"
    return textutil.ended(f"`{old}` is behind `{base}`, but NexKit did not update it: {reason}")


def _untrusted_stop(gh, cfg, decision, reason):
    """Send the engine the stop of an implement or fix round that an untrusted edit stopped
    before its agent started, and store its answer (`host.stage_untrusted`): `failed` with
    attention `untrusted`, so that a writer's vouch ends it. The round's comment, outcome and
    mention keep their words. A run that cannot read GitHub or store the answer, or whose
    engine refuses to decide, only prints a warning: a person is needed either way."""
    from .host import Refused, stage_untrusted

    try:
        stage_untrusted(gh, cfg, decision, reason, write=True)
    except (GitHubError, Refused) as error:
        why = autopilot.logged(error)
        number = decision["issue"]
        print(f"::warning::The state of #{number} does not hold the untrusted stop: {why}")


def _stop_round(gh, cfg, decision, agent, outcome, message, reason=None, **fields):
    """Show a pull request round that published nothing, with the reason. An automatic
    fix round that NexKit stopped, for a reason outside the agent's work, gives its round
    back, or never counts it, as the engine decides (`host.stopped_counts`), whenever the item's
    stored state holds its pending fix run. A round that found the base branch
    merges cleanly (`up_to_date`) reports its end through `host.conflict_up_to_date` and keeps
    the count as it is, whatever its outcome became. It counts no conflict round either: the
    engine gives it back, and its row's `up_to_date` field stays when a merge attempt changed
    the outcome."""
    comments = gh.comments(decision["pr"])
    state = read_state(comments)[1]
    _restore_statuses(gh, decision["head"], (state or {}).get("feedback"), run_url())
    # A round that waits to run again, or runs again at once, has not stopped: the engine decided
    # its transient stop (`host.stage_transient`), and its state holds the run that comes next.
    waiting = outcome in (autopilot.RETRY_WAITING, "retry")
    found_base = (agent or {}).get("status") in ("up_to_date", "no_change_asked")
    if not waiting and not found_base:
        from .host import Refused, fix_run_pending, stopped_counts

        # The stop is sent whenever the stored state holds the fix run it ends: a round under
        # way is not counted yet, and the engine ends its marker without counting it. With no
        # fix run pending, there is nothing to stop, and sending it would move the item to
        # `failed`.
        if fix_run_pending(gh, cfg, decision["issue"]):
            try:
                stopped_counts(
                    gh,
                    cfg,
                    decision["issue"],
                    decision["pr"],
                    decision["head"],
                    outcome in UNCOUNTED,
                    write=True,
                )
            except Refused:
                # The count stays as it is: a person reads the round's comment.
                pass
    comment_id, row = progress.find_round(comments, decision)
    status = run_status(outcome)
    row.update(status=status, head=decision["head"], tokens=_tokens(agent), outcome=outcome)
    _show_agents(row, agent)
    row.update(_autopilot_fields(agent))
    row.update(fields)
    if reason:
        row["attention"] = reason
    progress.save_round(gh, decision["pr"], comment_id, row, message)


def _start_review(decision, fields, message, sends):
    """The message after a round that found nothing to do while the last checks and review did
    not pass its head: `/nexkit review` starts on the same head, as after a head that moved
    (`_head_moved`). The start is recorded in `fields["next"]` and queued on `sends`, which
    `report` sends once the round's comment holds it. When GitHub refuses the dispatch, nobody
    is asked: the round keeps `next`, and a sweep sends the review again."""
    head = str(decision["head"])
    inputs = {"command": "review", "number": str(decision["pr"]), "note": "", "auto": "true"}
    fields["next"] = inputs
    sends.append((inputs, dispatches.UPDATE_REVIEW))
    return message + (
        f"\n\nNexKit started `/nexkit review` on `{head[:7]}`, since its last checks "
        "and review did not pass on it."
    )


def _merge_ending(gh, cfg, decision, target, fields, message, workflow_ref, default_branch, sends):
    """`merge_pull` for a round that ends without a change of its own (`_up_to_date`,
    `_no_change_asked`). It gets the ending round's row, so that a conflict round started by a
    refused merge sees that round as ending (`start_conflict_round`), and what the merge writes
    on the row (`on_base`, `after_merge`, `conflicts_started`, `next`) is copied into `fields`,
    which `_stop_round` saves. The rounds it starts go on `sends`. Returns (outcome, message)."""
    _, row = progress.find_round(gh.comments(decision["pr"]), decision)
    before = dict(row)
    target["sends"] = sends
    outcome, text = merge_pull(
        gh, cfg, target, row, message, workflow_file(workflow_ref), default_branch
    )
    fields.update({k: v for k, v in row.items() if before.get(k) != v})
    return outcome, text


def _up_to_date(gh, cfg, decision, agent, message, workflow_ref, default_branch, sends):
    """End a conflict round whose agent job found that the base branch merges cleanly into the
    pull request already. The engine hears it as the pending fix run's result and decides what
    follows (`host.conflict_up_to_date`), and the round carries it out: nothing for `ready`, the
    merge for `merge` (a conflict at that merge starts the conflict round, recorded on the
    round's row), and `/nexkit review` on the same head for `review`, as after a head that
    moved (`_head_moved`). The review is queued on `sends`, as `_start_review` says. When the
    engine refuses, a person is needed. The round counts no automatic fix round and no conflict
    round: the engine gives the conflict round back, and the row keeps `up_to_date` whatever the
    outcome becomes (`_stop_round`)."""
    from . import host

    outcome, reason, fields = "up_to_date", None, {"up_to_date": True}
    try:
        answer = host.conflict_up_to_date(gh, cfg, decision, write=True)
    except host.Refused as error:
        number = decision["issue"]
        why = autopilot.logged(error)
        print(f"::warning::The state of #{number} does not hold the end of the round: {why}")
        answer, reason = None, host.refused_reason(error, decision.get("pr"))
    if answer == "merge":
        target = {k: decision[k] for k in ("pr", "head", "issue", "base")}
        outcome, message = _merge_ending(
            gh, cfg, decision, target, fields, message, workflow_ref, default_branch, sends
        )
        found = {"pull": True, **target.get("found", {})}
        reason = needs_person(outcome, cfg, found=found)
    elif answer == "review":
        message = _start_review(decision, fields, message, sends)
    _stop_round(gh, cfg, decision, agent, outcome, message, reason, **fields)
    return {
        "outcome": outcome,
        "pr": decision["pr"],
        "head": decision["head"],
        "summary": message,
        "attention": reason,
    }


def _no_change_asked(gh, cfg, decision, agent, ran, workflow_ref, default_branch, sends):
    """End a fix round whose agent job found that the comments it carries ask for no change: the
    change check before setup and any fix agent (`change_check`), or the fix agent, which changed
    no files and said so (`agent.asked_no_change`, `fix_agent`). The engine hears it as the
    pending fix run's result and decides what follows (`host.no_change_asked`), and the round
    carries it out: the merge for `merge` (a conflict at it starts the conflict round, recorded
    on the round's row), `/nexkit review` on the same head for `review`, the
    conflict round for `round`, and nothing for the others, which only say what waits: `carry`,
    where the sweep starts the round that carries a later change, `ready` and `waits`. The
    message says that the comment asked for no change and quotes the check's reason or the fix
    agent's summary, which is redacted agent text. When the engine refuses, a person is needed.
    The round counts no automatic fix round: the engine ends it without a count (`_stop_round`)."""
    from . import host

    pr = decision["pr"]
    if agent.get("fix_agent"):
        message = "\n\n".join(
            [
                _said(
                    "**The fix agent found that the comment asks for no change:**",
                    agent.get("reason"),
                ),
                "It changed no files, and the round counts against no limit.",
            ]
        )
    else:
        message = "\n\n".join(
            [
                _said("**The comment asked for no change:**", agent.get("reason")),
                "No fix agent ran, and the round counts against no limit.",
            ]
        )
    outcome, reason, fields = "no_change_asked", None, {}
    try:
        answer = host.no_change_asked(gh, cfg, decision, ran, write=True)
    except host.Refused as error:
        number = decision["issue"]
        why = autopilot.logged(error)
        print(f"::warning::The state of #{number} does not hold the end of the round: {why}")
        answer, reason = None, host.refused_reason(error, decision.get("pr"))
    if answer == "merge":
        target = {k: decision[k] for k in ("pr", "head", "issue", "base")}
        outcome, merged = _merge_ending(
            gh, cfg, decision, target, fields, message, workflow_ref, default_branch, sends
        )
        # A merge that went through starts its text over: the reason stays above it.
        message = merged if message in merged else f"{message}\n\n{merged}"
        found = {"pull": True, **target.get("found", {})}
        reason = needs_person(outcome, cfg, found=found)
    elif answer == "review":
        message = _start_review(decision, fields, message, sends)
    elif answer == "round":
        base = decision["base"]
        try:
            _, row = progress.find_round(gh.comments(pr), decision)
            started = start_conflict_round(
                gh,
                pr,
                base,
                workflow_file(workflow_ref),
                default_branch,
                cfg["conflicts"]["max_rounds"],
                row=row,
                left=True,
                sends=sends,
            )
            # The start is recorded on the round's row, which `_stop_round` saves.
            fields.update({k: row[k] for k in ("conflicts_started", "next") if k in row})
        except GitHubError as error:
            started = f"NexKit could not start a round to merge `{base}`: {error}"
        if started.startswith("Started"):
            outcome = "conflict_fix"
        if started:
            message += f"\n\n{started}"
    elif answer == "carry":
        message += (
            "\n\nA later change of requirements is still not carried on, so a fix round "
            "carries it, which the next autopilot sweep starts."
        )
    elif answer == "ready":
        message += "\n\nThe pull request waits for a person to accept it."
    elif answer == "waits":
        message += "\n\nThe pull request waits for what its latest reply says."
    _stop_round(gh, cfg, decision, agent, outcome, message, reason, **fields)
    return {
        "outcome": outcome,
        "pr": pr,
        "head": decision["head"],
        "summary": message,
        "attention": reason,
    }


# What follows a plan run that found its comments ask for no change, by the word of
# `host.plan_no_change_asked`: the plan stands, and the sweep carries on from it.
PLAN_STANDS = {
    "go": "Autopilot starts `/nexkit go` on the plan.",
    "plan": "A later change plans it again.",
    "split": "The issue waits on its parts.",
    "close": "The issue closes as its plan says.",
    "waits": "The plan waits for a person as before.",
}


def _plan_no_change_asked(gh, cfg, decision, agent, ran):
    """End a plan run whose agent job found, before triage and any plan agent, that the
    comments that started it ask for no change (`change_check`). The engine hears it as the
    pending plan run's result and takes the stored plan again (`host.plan_no_change_asked`):
    nothing is posted and nothing is started here, so the next sweep carries on from the plan
    as it does after any plan. The message says that the comment asked for no change, quotes the
    check's reason, which is redacted agent text, and says what follows. When the engine
    refuses, a person is needed."""
    from . import host

    reason = None
    try:
        answer = host.plan_no_change_asked(gh, cfg, decision, ran, write=True)
    except host.Refused as error:
        number = decision["issue"]
        why = autopilot.logged(error)
        print(f"::warning::The state of #{number} does not hold the end of the plan run: {why}")
        answer, reason = None, host.refused_reason(error, decision.get("pr"))
    lines = [
        _said("**The comment asked for no change:**", agent.get("reason")),
        "No plan agent ran, and the plan stands.",
    ]
    lines += [PLAN_STANDS[answer]] if answer else []
    return {
        "outcome": "no_change_asked",
        "summary": "\n\n".join(lines),
        "attention": reason,
        "agents": agents_ran(agent),
    }


# What `pause` reads the time to run again from, when it is not given.
FROM_RESULT = object()


def limit_reset(result, cfg, resumed=False):
    """The time to give the engine as the reset of a stage that stopped at the usage limit, or
    None when NexKit does not resume it: `usage_limit.resume` is off, or a run that was resumed
    without a known reset time stopped at the limit again, since a limit that never resets
    must not start a run every hour."""
    if resumed and not result.get("reset_known"):
        return None
    return (result.get("resume_at") or None) if cfg["usage_limit"]["resume"] else None


def pause(result, cfg, command, number, note="", auto="resume", resumed=False, until=FROM_RESULT):
    """(message, resume record or None) for a stage that stopped at the usage limit.

    The resume record goes into the run comment's marker; `maintain` starts the command
    again once its time has passed. It runs again at `until`, which the engine decides for a
    plan, implement or fix stage, and which is `limit_reset` otherwise, or never when None."""
    at = result.get("resume_at")
    known = result.get("reset_known")
    if until is FROM_RESULT:
        until = limit_reset(result, cfg, resumed)
    shown_command = f"`/nexkit {command}`" + (" with the same note" if note else "")
    # A plan that paused in triage has the attempts of its triage.
    attempts = result.get("attempts") or (result.get("triage") or {}).get("attempts") or []
    limited = [a for a in attempts if a.get("status") == "paused"]
    message = pauses.paused_line(
        "usageLimit",
        shown_command,
        until,
        known,
        result.get("limit") or "",
        every=len(limited) > 1,
        reset_at=at,
    )
    if not until:
        return message, None
    resume = {
        "command": command,
        "number": number,
        "note": note or "",
        "auto": auto,
        "at": until,
        "for": "usageLimit",
    }
    return message, resume


def _pause_statuses(gh, head, resume, url):
    """Keep both statuses pending while the round waits for the usage limit to reset."""
    key = pauses.of_run({"resume": resume}) if resume else pauses.DEFAULT
    description = status_text(pauses.status(key, resume and resume["at"]))
    for context in progress.STATUS_CONTEXTS:
        gh.set_status(head, context, "pending", description, url)


def _paused_agent(gh, decision, cfg, agent):
    """The outcome of a plan, implement or fix stage that stopped at the usage limit."""
    from . import host

    command = progress.COMMANDS[decision["action"]]
    resumed = bool(decision.get("resumed"))
    refused = None
    try:
        until = host.stage_limited(
            gh,
            cfg,
            decision,
            limit_reset(agent, cfg, resumed),
            _held(gh, cfg, decision["issue"]),
            write=True,
        )
    except host.Refused as error:
        until, refused = None, host.refused_reason(error, decision.get("pr"))
    moved = until == host.MOVED_ON
    if moved:
        until = None
    message, resume = pause(
        agent,
        cfg,
        command,
        decision["target"],
        decision.get("note"),
        auto_input(decision, resume=True),
        resumed=resumed,
        until=until,
    )
    reason = refused or needs_person("paused", cfg, resume=resume)
    if moved:
        reason = None
        message += f"\n\n{MOVED_ON_LINE}"
    at = resume and resume["at"]
    if not decision.get("pr"):
        return {
            "outcome": "paused",
            "summary": message,
            "resume": resume,
            "resume_at": at,
            "attention": reason,
            "agents": agents_ran(agent),
        }
    _pause_statuses(gh, decision["head"], resume, run_url())
    comment_id, row = progress.find_round(gh.comments(decision["pr"]), decision)
    row.update(status=PAUSED, head=decision["head"], tokens=_tokens(agent), outcome="paused")
    _show_agents(row, agent)
    row.update({key: value for key, value in (("resume", resume), ("attention", reason)) if value})
    progress.save_round(gh, decision["pr"], comment_id, row, message)
    return {"outcome": "paused", "summary": message, "resume_at": at, "attention": reason}


def after_merge(gh, workflows, base, records=None):
    """Start each workflow of `workflows`, entries as `config.after_workflows` gives them,
    on the base branch after NexKit merged into it, when it is due (see `_due`).

    The merge's push starts the workflows that listen to it by themselves; these are the
    ones a repository starts only every few merges, to save runners. A dispatch that fails
    is reported; the merge stays, and the next merge starts the workflow, which is still
    due then. Each start is added to `records`, for the round's marker.
    """
    lines = []
    records = [] if records is None else records
    for entry in workflows:
        workflow, every = entry["workflow"], entry["every"]
        waits = _due(gh, workflow, every, base)
        if waits:
            lines.append(f"- `{workflow}` waits: {waits}")
            continue
        try:
            run = gh.dispatch(workflow, base, {}, run_details=True) or {}
            url = run.get("html_url") or dispatched_runs_url(workflow, base)
            lines.append(f"- Started [`{workflow}`]({url})")
            records.append({"workflow": workflow, "run_id": run.get("workflow_run_id"), "url": url})
        except GitHubError as exc:
            lines.append(f"- Could not start `{workflow}`: {exc}")
            records.append({"workflow": workflow, "error": str(exc)[:300]})
    return "\n".join([f"After the merge, on `{base}`:", *lines]) if lines else ""


# The runs of a workflow on the base branch that `_due` reads: runs of pull requests from
# forks whose branch has the same name may be among them.
AFTER_MERGE_RUNS = 20
# A run in one of these hasn't finished. One that waits for a person, such as for the
# approval of a deployment, does not hold the next start back.
UNFINISHED = {"requested", "queued", "pending", "in_progress"}


def _due(gh, workflow, every, base):
    """None when `workflow` should start on `base` after a merge, or why it waits.

    A workflow with `every` 1 starts after every merge. Otherwise NexKit keeps no count of
    its own: it counts the commits on the base branch since the head of the workflow's
    latest run there, whatever started it, so a person's push resets the count. It starts
    once the count reaches `every`, and also when in doubt: without a run on the base
    branch, when that run's head is no longer on it, or when GitHub could not tell. A run
    on the base branch that is queued or in progress holds every start back."""
    if every == 1:
        return None
    try:
        runs = [
            run
            for run in gh.workflow_runs(workflow, base, AFTER_MERGE_RUNS)
            if autopilot.on_default_branch(gh, run)
        ]
    except GitHubError:
        return None
    if any(run.get("status") in UNFINISHED for run in runs):
        return f"a run on `{base}` has not finished yet."
    if not runs or not runs[0].get("head_sha"):
        return None
    try:
        comparison = gh.compare(runs[0]["head_sha"], base)
    except GitHubError:
        return None
    if comparison.get("behind_by", 0) or comparison.get("status") not in ("ahead", "identical"):
        return None
    count = comparison.get("ahead_by", 0)
    if count >= every:
        return None
    return f"{count} of {every} commits since its [latest run]({runs[0].get('html_url', '')})."


# What GitHub says when it refuses a merge for required checks that have not reported yet.
# NexKit reads this sentence, which GitHub does not document, only when its data cannot
# say: the token may not read classic branch protection, which names the required checks,
# and GitHub lists a required check for a pull request only once it has reported.
CHECKS_PENDING = re.compile(
    r"required status checks? .*\b(?:is|are) (?:expected|pending|in progress|queued)", re.I
)
# How often a merge refused because the base branch was modified is tried, and the seconds
# before the first try again; each later try waits that much longer.
MERGE_TRIES = 3
MERGE_DELAY = 10


def merge_pull(gh, cfg, target, row, message, workflow, default_branch):
    """Merge a pull request that checks and review approved: `target` names its `pr`,
    `head`, `issue` and `base`. Returns (outcome, message), `message` being the round's
    text so far. A merge refused because the base branch was modified meanwhile is tried
    again a few times; other refusals that pass are handed on (see `_refused`). A pull
    request whose base branch already holds its change is closed instead, with its issue
    (see `maintain.close_on_base`). One that a person merged or closed first ends the round
    as `pull_closed`, before its issue counts, since that merge closes the issue too. The
    engine decides what a merge by a person and an emptied change end (`host.change_seen`), and
    whether a parent ends once its part ended (`host.part_ended`). `target["sends"]` is the list
    that the rounds it starts go on, as `(inputs, kind)`, each also recorded in the row's `next`:
    the caller sends them once it saved the row (`_send_queued`). It runs only in the issue's
    concurrency group (the round's `report`, the `step` run, the approval's merge), so each
    answer of the engine that it asks for is stored (`write`)."""
    pr, head = target["pr"], target["head"]
    number = pr
    try:
        pull = gh.pull(pr)
        ended = _ended(pull)
        number = target["issue"]
        issue = gh.issue(number)
        closed = issue.get("state") != "open"
        edited = autopilot.edited_after_vouch(gh, issue)
    except GitHubError as exc:
        message += f" NexKit did not merge it: it could not read #{number}: {exc}"
        found = (
            "comment `/nexkit review` on the pull request to try the merge again",
            f"NexKit could not read #{number}: {autopilot.quoted(exc)}",
        )
        return _guarded(gh, cfg, target, "merge_refused", message.strip(), found)
    if ended:
        # A person merged or closed it first, which may also have closed its issue: there
        # is nothing left to merge, and nobody to ask. A merge is the engine's to end.
        if _merged(pull) and target.get("merged"):
            return _merged_again(gh, cfg, target, row, pull, closed, workflow, default_branch)
        if _merged(pull):
            refused = _seen(gh, cfg, target, message, _seen_by(pull, head, merged=True), "accepted")
            if refused:
                return refused
        return autopilot.PULL_CLOSED, _passed_but(head, ended)
    if closed:
        # A person closed the issue while the pull request waited: they decide its fate.
        message += (
            f" NexKit did not merge it: #{target['issue']} is closed. Merge the pull request "
            "or close it yourself."
        )
        return _guarded(gh, cfg, target, "merge_issue_closed", message.strip())
    if edited:
        message += (
            f" NexKit did not merge it: {edited}. Read #{target['issue']}, and comment "
            f"`/nexkit trust` there if you trust it; NexKit then reviews this pull request again."
        )
        person = needs_person(autopilot.UNTRUSTED_MERGE, cfg, found={"pull": True})
        return _guarded(
            gh,
            cfg,
            target,
            autopilot.UNTRUSTED_MERGE,
            message.strip(),
            refusal="untrusted",
            text=person,
        )
    merge_base = on_base(gh, target["base"], head)
    if merge_base:
        empty = {"version": head, "merged": False, "empty": True}
        refused = _seen(gh, cfg, target, message, empty, "noChange")
        if refused:
            return refused
        outcome, text, commit = close_on_base(gh, cfg, {**target, "merge_base": merge_base})
        if commit:
            row["on_base"] = commit
        return outcome, f"✅ Checks and AI review passed on `{head[:7]}`.\n\n{text}"
    # Last, since a sweep notices a writer's change only when it runs: the events not taken yet
    # are taken here, and a change of requirements that no round carried on stops the merge.
    stopped = _requirements_guard(gh, cfg, target, message)
    if stopped:
        return stopped
    # The part's own change started its fix round above. This only holds the merge back while an
    # issue above is planned again or revised.
    split = _split_guard(gh, cfg, target, issue, message)
    if split:
        return split
    for attempt in range(MERGE_TRIES):
        tip = _tip(gh, target["base"])
        try:
            merge = gh.merge(pr, head) or {}
            break
        except GitHubError as exc:
            # Another merge into the base branch at the same moment: the next try may pass.
            moved = tip is not None and _tip(gh, target["base"]) not in (None, tip)
            if attempt + 1 < MERGE_TRIES and moved:
                time.sleep(MERGE_DELAY * (attempt + 1))
                continue
            return _refused(gh, cfg, target, row, message, exc, workflow, default_branch, moved)
    message = f"✅ Checks and AI review passed; merged `{head[:7]}`."
    if attempt:
        message += f" GitHub took it at try {attempt + 1}, after the base branch moved."
    closed, lines = close_merged_issue(gh, target["issue"], pr, merge.get("sha"))
    # The merge went through, so the item's state says so, whether or not the issue closed or has
    # a parent. A refusal changes nothing on GitHub: it only leaves the state as it was.
    state, refused = _merge_stored(gh, cfg, target)
    return _after_merge(
        gh, cfg, target, row, message, closed, lines, state, refused, workflow, default_branch
    )


def _after_merge(
    gh,
    cfg,
    target,
    row,
    message,
    closed,
    lines,
    state,
    refused,
    workflow,
    default_branch,
    start=True,
):
    """What follows NexKit's merge of `target`'s pull request, which went through: ("merged", the
    round's text), `message` being its text so far and `lines` what the close of the issue said.
    `closed` says that the issue is closed, and `state` and `refused` are `_merge_stored`'s. The
    close that the state holds is stored, the parents end, the head branch goes, the runs of
    `merge.after_workflows` start when `start`, and the conflict sweep runs. A merge that a
    report already carried out, which `report-wait` ran again, starts no `after_workflows` run
    again, since its first try finished that step. The sweep runs again safely: `route` drops a
    second round on one base commit."""
    pr = target["pr"]
    _close_stored(gh, cfg, target["issue"])
    if closed:
        # At once, for this round's comment; the `issues: closed` run finds nothing left.
        lines += _parent_ends(gh, cfg, target, state, refused)
    lines += delete_head_branch(gh, pr)
    runs, started = [], ""
    if start:
        started = after_merge(gh, after_workflows(cfg), target["base"], runs)
    if runs:
        row["after_merge"] = runs
    if cfg["conflicts"]["auto_resolve"]:
        # At once, and also without a `push` trigger. A `push` run that starts the same
        # round adds nothing: `route` drops a second round on one base commit.
        swept = resolve_conflicts(
            gh,
            target["base"],
            workflow,
            default_branch,
            cfg["conflicts"]["max_rounds"],
            {pr},
            cfg=cfg,
        )
        started = "\n".join(filter(None, [started, *swept]))
    parts = ["\n".join(lines), started]
    return "merged", message + "".join(f"\n\n{part}" for part in parts if part)


def _merged_again(gh, cfg, target, row, pull, closed, workflow, default_branch):
    """("merged", the round's text) for a pull request that NexKit's own merge merged, which a
    `report` that `report-wait` ran again finds merged: the stored state holds the merge's
    `accepted` result (`host.round_ended`), so nothing is sent to the engine again, and only what
    the merge left to do is carried out (`_after_merge`). An issue still open is closed here. One
    that is closed was closed by NexKit's merge, through its own close or GitHub's `Closes`
    line, which GitHub shows alike. The runs of `merge.after_workflows` are not started again."""
    pr, head = target["pr"], target["head"]
    message = f"✅ Checks and AI review passed; merged `{head[:7]}`."
    if closed:
        closed, lines = True, [closed_line(target["issue"], True)]
    else:
        closed, lines = close_merged_issue(gh, target["issue"], pr, pull.get("merge_commit_sha"))
    from .host import Refused, Unfit, stored

    refused = None
    try:
        state = stored(gh, cfg, target["issue"])[1]
        if state is None:
            raise Unfit("The item has no state to decide on.")
    except (GitHubError, Refused) as error:
        state, refused = None, error
    return _after_merge(
        gh,
        cfg,
        target,
        row,
        message,
        closed,
        lines,
        state,
        refused,
        workflow,
        default_branch,
        start=False,
    )


def _requirements_guard(gh, cfg, target, message):
    """None when the merge of `target`'s pull request may go on, else (outcome, message) of a merge
    that a change of requirements stops. It takes the events of the issue that its stored state
    has not taken yet (`host.take`), which the engine answers: a writer's edit of the issue or of
    their own comment, or a plain comment, after the review, cancels the pending `accept` and
    stores `requirementsChanged`. Nothing here tells the engine a refusal, since its answer is what
    stopped the accept. With a person's fix round stored, autopilot's sweep starts it and the
    pull request merges after its next review (`carry_on`); otherwise a person comments
    `/nexkit fix <the change>` (`merge_refused`). A take that fails only warns, and the merge
    decides on the state as stored, as every run does (`cli._take`): the sweep and the next run
    still find a change that was not taken."""
    from . import item_state
    from .host import Refused, stored, take

    issue, pr = target["issue"], target["pr"]
    try:
        take(gh, cfg, issue)
    except (Refused, item_state.StateError, GitHubError) as exc:
        why = autopilot.logged(exc)
        print(f"::warning::Could not take the events of #{issue} before the merge: {why}")
    try:
        doc = stored(gh, cfg, issue)[1]
    except Refused as exc:
        why = autopilot.logged(exc)
        print(f"::warning::Could not read the state of #{issue} before the merge: {why}")
        return None
    if not doc or "requirementsChanged" not in doc:
        return None
    stop = " NexKit did not merge it: the requirements changed since the review"
    carried = any(
        action["kind"] == "runAgent" and action.get("stage") == "fix" and not action.get("started")
        for action in doc.get("pending") or []
    )
    if carried:
        text = (
            f"{stop}. A fix round carries the change on and revises the plan's criteria, then "
            "the checks and the review run again."
        )
        return "carry_on", (message + text).strip()
    do, why = CARRY_DO.format(pr=pr), CARRY_WHY
    target["found"] = {"refused": (do, why)}
    text = (
        f"{stop}, and no round carries the change on yet. Comment `/nexkit fix <the change>` "
        "on this pull request to carry it on."
    )
    return "merge_refused", (message + text).strip()


def _split_guard(gh, cfg, target, issue, message):
    """None when the merge of `target`'s pull request may go on, else (outcome, message) of a merge
    that waits for a split above its part: an issue above, reached through autopilot's parts only,
    is being planned again or revised, or has a writer's change that no plan holds yet
    (`autopilot.split_above`). The round that reached the merge ran to its end; only the merge
    waits, as `split_waiting`, and autopilot's sweep tries it again once nothing above moves. The
    engine hears nothing: its pending `accept` stays, and the merge answers it. The merge never
    goes on blind, since it could land a part that the re-plan is about to change. A transient
    stop of the round's own read fails `report`, which `cli.cmd_report` records and `report-wait`
    runs again. On a later try (`tried_again`, set by `merge_waiting`) a transient stop waits as
    `split_waiting` too, with no person asked, since autopilot's sweep
    (`autopilot._split_wait_step`) reads again and sends the merge. Any other error stops the
    merge as `merge_refused`."""
    try:
        above = autopilot.split_above(gh, cfg, issue)
    except GitHubError as exc:
        if exc.transient and not target.get("tried_again"):
            raise
        number = target["issue"]
        if exc.transient:
            after = f" after {exc.reset:%H:%M} UTC" if exc.reset else ""
            message += (
                f" NexKit did not merge it yet, and autopilot's next sweep tries the merge "
                f"again{after}. GitHub stopped its read of the issues above #{number}: "
                + textutil.ended(autopilot.quoted(exc))
            )
            return autopilot.SPLIT_WAITING, message.strip()
        message += f" NexKit did not merge it: it could not read the issues above #{number}: {exc}"
        found = (
            "comment `/nexkit review` on the pull request to try the merge again",
            f"NexKit could not read the issues above #{number}: {autopilot.quoted(exc)}",
        )
        return _guarded(gh, cfg, target, "merge_refused", message.strip(), found)
    if above is None:
        return None
    message += (
        f" NexKit did not merge it: #{above} above it is being planned again, so the merge "
        "waits until that re-plan has ended. Autopilot's sweep merges it then."
    )
    return autopilot.SPLIT_WAITING, message.strip()


def _ended(pull):
    """What happened to a pull request that is no longer open, as a sentence for its round,
    or None for an open one."""
    if pull.get("state", "open") == "open":
        return None
    login = (pull.get("merged_by") or {}).get("login")
    by = f" by `{login}`" if login else ""
    if pull.get("merged") or pull.get("merged_at"):
        return f"It was already merged{by}, so NexKit had nothing to merge."
    return "It was already closed, so NexKit did not merge it."


def _merged(pull):
    """Whether the pull request `pull` was merged."""
    return bool(pull.get("merged") or pull.get("merged_at"))


def _seen_by(pull, head, merged):
    """What the host found about the pull request `pull` at its merge, for `host.change_seen`:
    its head now, or `head`, and whether a person `merged` it, else that it is empty."""
    version = (pull.get("head") or {}).get("sha") or head
    return {"version": version, "merged": merged, "empty": not merged}


def _seen(gh, cfg, target, message, seen, expect):
    """None when the engine ends the item as `expect` after the observation `seen` that the
    host made at the merge (`host.change_seen`); otherwise (outcome, message) for a person,
    since the engine refused to decide. The step names the pull request's commands unless a
    person merged it (`seen["merged"]`), since it is open otherwise."""
    from .host import Refused, Unfit, change_seen, refused_parts

    try:
        issue, pr = target["issue"], target["pr"]
        end = change_seen(gh, cfg, issue, pr, seen, write=True)
        if end != expect:
            raise Unfit(f"The engine answers {end!r}, not {expect!r}, to what the merge found.")
    except Refused as error:
        do, why = refused_parts(error, None if seen["merged"] else target["pr"], at="merge")
        target["found"] = {"refused": (do, why)}
        unblocks = autopilot.person(do, why)
        return (
            "merge_refused",
            f"{message}\n\n**What unblocks it:** {textutil.ended(unblocks)}".strip(),
        )
    return None


def _merge_stored(gh, cfg, target):
    """(state, refused) of the engine's answer to the merge of `target`'s pull request, which
    went through: the `accept`'s `accepted` result, stored in the item's state
    (`host.accept_answer`). `refused` is the error when the engine refuses to decide or its end is
    not `accepted`, and `state` is None then. A run that cannot read GitHub meanwhile counts as
    refused too. Nothing here changes what the merge did, so the run prints a warning."""
    from .host import Refused, Unfit, accept_answer

    accepted = {"accepted": True, "refusal": None, "text": ""}
    try:
        end, state = accept_answer(gh, cfg, target["issue"], target["pr"], accepted, write=True)
        if end != "accepted":
            raise Unfit(f"The engine answers {end!r} to a merge that went through.")
    except (GitHubError, Refused) as error:
        why = autopilot.logged(error)
        print(f"::warning::The state of #{target['issue']} does not hold the merge: {why}")
        return None, error
    return state, None


def _close_stored(gh, cfg, issue):
    """Store the result of the `close` that issue `issue`'s state holds, once GitHub shows it
    closed (`host.close_done`). A run that cannot read or store it only prints a warning, since
    the `issues: closed` run of the issue reports it again."""
    from .host import Refused, close_done

    try:
        close_done(gh, cfg, issue)
    except (GitHubError, Refused) as error:
        why = autopilot.logged(error)
        print(f"::warning::The close of #{issue} is not stored in its state: {why}")


def _parent_ends(gh, cfg, target, state, refused):
    """Lines for the round's comment about the parent issue of `target`'s issue, which NexKit
    merged and closed. `state` is the item's state after the merge's `accepted` result, or None
    with the error `refused` when the engine refused to decide (`_merge_stored`). With
    `close_parent_issues` on, `maintain.close_parents` asks the engine about every parent, from
    the direct one up (`host.part_ended`), and closes those it ends, with the facts only GitHub
    knows. Without it the engine still hears the end of the part, as `person`, and NexKit writes
    nothing on the parent. The parent of an issue that merges stays as it is when the engine
    refuses to decide."""
    from .host import Refused, part_ended

    issue = target["issue"]
    try:
        parent = gh.parent_issue(issue)
        if not parent or parent.get("state") != "open" or not autopilot.in_repository(gh, parent):
            return []
        if refused is not None:
            raise refused
        if cfg["close_parent_issues"]:
            return close_parents_safely(gh, cfg, issue)
        subs = gh.sub_issues(parent["number"])
        part_ended(gh, cfg, parent["number"], subs, issue, state["state"])
    except GitHubError as exc:
        return [f"Could not check the parent issue of #{issue}: {exc}"]
    except Refused as error:
        why = autopilot.quoted(error)
        line = (
            f"Left the parent issue of #{issue} as it is: NexKit's engine refused to decide: {why}"
        )
        return [line]
    return []


def _passed_but(head, ended):
    return f"✅ Checks and AI review passed on `{head[:7]}`. {ended}"


def _guarded(
    gh,
    cfg,
    target,
    outcome,
    message,
    found=None,
    refusal="needsPerson",
    text="NexKit did not try the merge.",
):
    """`(outcome, message)` of a merge that one of its guards stopped: a closed issue, one
    edited after a writer vouched for it, or one NexKit could not read. A person decides each.
    The engine hears it as a refusal only a person clears (`needsPerson`), and an issue edited
    after a vouch as `untrusted`, which a writer's vouch ends, with `text` as its words. `found`
    is what the round's comment says a person does, when it says one."""
    from .host import Refused, Unfit

    try:
        end = _engine_accept(gh, cfg, target, refusal, text)
        if end != "person":
            raise Unfit(f"The engine answers {end!r} to a merge that a guard stopped.")
    except Refused as error:
        return _engine_refused(target, message, error)
    if found:
        target["found"] = {"refused": found}
    return outcome, message


def _engine_accept(gh, cfg, target, kind, text, before=(), at=None):
    """What the engine decides after the accept of `target`'s pull request ended with the
    refusal `kind`, and `text` for a person, once it has heard the events `before`
    (`host.accept_answer`'s end), all at the time `at`, which defaults to now. Raises
    `host.Refused`."""
    from .host import accept_answer

    result = {"accepted": False, "refusal": kind, "text": text}
    end, _ = accept_answer(
        gh,
        cfg,
        target["issue"],
        target["pr"],
        result,
        before=before,
        at=at or iso(datetime.now(UTC)),
        write=True,
    )
    return end


def _engine_refused(target, message, error):
    """The merge outcome when the engine refuses to decide what follows: a person does. The pull
    request is open or not known to be closed, so the step names its commands."""
    from .host import refused_parts

    do, why = refused_parts(error, target["pr"], at="merge")
    target["found"] = {"refused": (do, why)}
    unblocks = autopilot.person(do, why)
    return "merge_refused", f"{message}\n\n**What unblocks it:** {textutil.ended(unblocks)}"


UNSWEPT_CHECKS_TEXT = (
    "Required checks have not passed yet, and no autopilot sweep looks at this issue to merge "
    "the pull request once they pass."
)


def _refused(gh, cfg, target, row, message, exc, workflow, default_branch, after_move=False):
    """(outcome, message) after GitHub refused the merge: a conflict round for a conflict,
    or a person once the rounds are used up, as the engine decides (`host.accept_answer`),
    a review of a head that moved, an automatic fix round for required checks that failed,
    at the first try or while the merge waits (see `_required_failed`), an update of a
    branch that is behind with a review of the new commit, `merge_waiting` for required
    checks that have not passed yet on a head that is not behind, which autopilot's next
    sweeps merge, or a person as the engine decides when no sweep looks at the issue, and
    otherwise `merge_refused` for a person, also for a branch that is behind with
    `conflicts.auto_resolve` off. GitHub's data decides: the response's status, the pull
    request, the base branch's required checks and the head's checks. The error's text
    counts only for required checks that have not reported on a `blocked` pull request, when
    the data cannot say. What
    follows a head that moved, a refusal after the base branch kept moving (`after_move`) and
    any other refusal only a person clears is the engine's (`host.accept_answer`). A refusal
    while GitHub calls the pull request mergeable (`clean`, `unstable` or `has_hooks`), or while
    the sweep's retry found the head mergeable (`target["clean"]`), is sent after the
    observation that GitHub would accept the head (`host.acceptable_observed`), so that the
    engine does not try that head again, and `refused_clean` stays for the people and the
    readers of the round's comment."""
    pr, base, head = target["pr"], target["base"], target["head"]
    try:
        pull = gh.pull(pr)
        ended = _ended(pull)
    except GitHubError:
        pull, ended = None, None
    if ended:
        # A person merged or closed it while NexKit tried, which GitHub then refused. A merge
        # is the engine's to end.
        if _merged(pull):
            refused = _seen(gh, cfg, target, message, _seen_by(pull, head, merged=True), "accepted")
            if refused:
                return refused
        return autopilot.PULL_CLOSED, _passed_but(head, ended)
    message += f" Automatic merge was not possible: {exc}"
    auto_resolve, limit = cfg["conflicts"]["auto_resolve"], cfg["conflicts"]["max_rounds"]
    if auto_resolve and is_conflicting(gh, pr):
        # Whether a round is left, or a person decides, is the engine's (`host.accept_answer`).
        from .host import Refused, Unfit, accept_answer, refused_parts

        result = {"accepted": False, "refusal": "conflict", "text": f"It conflicts with `{base}`."}
        try:
            end, _ = accept_answer(gh, cfg, target["issue"], pr, result, write=True)
            if end not in ("fix", "person"):
                raise Unfit(f"The engine answers {end!r} to a conflict at the merge.")
        except Refused as error:
            do, why = refused_parts(error, pr, at="merge")
            target["found"] = {"refused": (do, why)}
            unblocks = autopilot.person(do, why)
            return "merge_refused", f"{message}\n\n**What unblocks it:** {textutil.ended(unblocks)}"
        started = start_conflict_round(
            gh,
            pr,
            base,
            workflow,
            default_branch,
            limit,
            row=row,
            left=end == "fix",
            sends=target["sends"],
        )
        if started.startswith("Started"):
            return "conflict_fix", f"{message}\n\nIt conflicts with `{base}`. {started}"
        target["found"] = {
            "refused": (
                "comment `/nexkit fix` on the pull request, with any rule the conflict needs",
                f"it conflicts with `{base}`, and NexKit started no round to resolve it"
                + (f": {autopilot.quoted(started)}" if started else ""),
            )
        }
        return "merge_refused", f"{message}\n\n{started}" if started else message
    if exc.status == 409 or _head(gh, pr) not in (None, head):
        # GitHub answers 409 when the head is no longer the commit the round checked.
        return _head_moved(gh, cfg, target, row, message, workflow, default_branch)
    failed, pending, complete = required_checks(gh, base, pr, head)
    if failed:
        return _required_failed(gh, cfg, target, row, message, failed, workflow, default_branch)
    state = merge_state(gh, pr)
    # A head that GitHub called mergeable and still refused is sent as acceptable before the
    # refusal, so that the engine keeps it as refused and no sweep tries it again.
    from .host import acceptable_observed

    at = iso(datetime.now(UTC))
    mergeable = state in autopilot.MERGEABLE_STATES or target.get("clean")
    before = [acceptable_observed(target["issue"], pr, head, at)] if mergeable else []
    if auto_resolve and state == "behind":
        # Checks that passed on a head behind its base count as "expected" when branch
        # protection wants it up to date: they never pass without an update.
        return _update_branch(gh, cfg, target, row, message, limit, workflow, default_branch)
    # A head that is behind never waits for checks, which cannot pass until it is updated: with
    # `conflicts.auto_resolve` off, the `behind` refusal below hands it to a person.
    unreported = not complete and state == "blocked" and CHECKS_PENDING.search(str(exc))
    if state != "behind" and (pending or unreported):
        if not _swept(gh, cfg, target["issue"]):
            # Only a person clears this wait, and the engine stores it (`acceptRefused`).
            from .host import Refused, Unfit

            try:
                end = _engine_accept(
                    gh, cfg, target, "needsPerson", UNSWEPT_CHECKS_TEXT, before, at
                )
                if end != "person":
                    raise Unfit(
                        f"The engine answers {end!r} to required checks that no sweep looks at."
                    )
            except Refused as error:
                return _engine_refused(target, message, error)
            line = "Required checks have not passed yet. Merge it once they pass."
            names = ", ".join(textutil.inline(name) for name in pending[:5])
            target["found"] = {
                "refused": (
                    "merge the pull request once its required checks pass",
                    f"its required checks{f' ({names})' if names else ''} had not passed "
                    "yet, and autopilot's sweeps, which merge it then, do not look at its issue",
                )
            }
            return "merge_refused", f"{message}\n\n{line}"
        # What follows is the engine's (`host.accept_answer`).
        from .host import Refused, Unfit, accept_answer

        result = {
            "accepted": False,
            "refusal": "waitingForChecks",
            "text": "Required checks have not passed yet.",
        }
        try:
            ends, answer = accept_answer(
                gh,
                cfg,
                target["issue"],
                pr,
                result,
                at=iso(datetime.now(UTC)),
                write=True,
            )
            if ends != "waiting":
                raise Unfit(f"The engine answers {ends!r} to required checks that wait.")
        except Refused as error:
            return _engine_refused(target, message, error)
        row["waiting_since"] = answer["checksSince"]["at"]
        line = (
            "Required checks have not passed yet. The next autopilot sweep merges it once "
            "they pass."
        )
        return "merge_waiting", f"{message}\n\n{line}"
    if state in autopilot.MERGEABLE_STATES:
        # GitHub calls it mergeable and still refuses it: sweeps do not try this head again.
        row["refused_clean"] = head
    if state == "dirty":
        # With `conflicts.auto_resolve` on, GitHub could not say before whether it conflicts,
        # so a person decides (`needsPerson`); with it off, a conflict is the engine's.
        from .host import Refused, Unfit, accept_answer, refused_parts

        refusal_kind = "needsPerson" if auto_resolve else "conflict"
        text = f"It conflicts with `{base}`."
        result = {"accepted": False, "refusal": refusal_kind, "text": text}
        try:
            end, _ = accept_answer(
                gh, cfg, target["issue"], pr, result, before=before, at=at, write=True
            )
            if end != "person":
                raise Unfit(f"The engine answers {end!r} to a conflict at the merge.")
            do, why = _not_up_to_date("dirty", base, auto_resolve)
        except Refused as error:
            do, why = refused_parts(error, pr, at="merge")
    elif state == "behind":
        # Only without `conflicts.auto_resolve` does a refusal for this get here, whatever its
        # required checks report, and a person decides it (`host.accept_answer`).
        from .host import Refused, Unfit, accept_answer, refused_parts

        result = {"accepted": False, "refusal": "behind", "text": f"It is behind `{base}`."}
        try:
            end, _ = accept_answer(
                gh, cfg, target["issue"], pr, result, before=before, at=at, write=True
            )
            if end != "person":
                raise Unfit(f"The engine answers {end!r} to a branch that is behind.")
            do, why = _not_up_to_date("behind", base)
        except Refused as error:
            do, why = refused_parts(error, pr, at="merge")
    else:
        from .host import Refused, Unfit

        kind = "transient" if after_move else "needsPerson"
        try:
            end = _engine_accept(gh, cfg, target, kind, "GitHub refused the merge.", before, at)
            if end != "person":
                raise Unfit(f"The engine answers {end!r} to a merge that GitHub refused.")
        except Refused as error:
            return _engine_refused(target, message, error)
        do, why = refusal.explain_safely(gh, target, exc)
    target["found"] = {"refused": (do, why)}
    return (
        "merge_refused",
        f"{message}\n\n**What unblocks it:** {textutil.ended(autopilot.person(do, why))}",
    )


def _not_up_to_date(state, base, auto_resolve=False):
    """(do, why) for a pull request that conflicts with its base branch (`dirty`), or is
    behind it where the rules want it up to date (`behind`), with `conflicts.auto_resolve`
    off. A conflict that GitHub could not report before the merge (`dirty` with
    `conflicts.auto_resolve` on) says that NexKit started no round, not that the setting is off."""
    if state == "dirty":
        cause = (
            "GitHub could not say before the merge whether it conflicts, so NexKit started "
            "no round to resolve it"
            if auto_resolve
            else "with `conflicts.auto_resolve` off NexKit starts no round to resolve it"
        )
        return (
            "comment `/nexkit fix` on the pull request, with any rule the conflict needs",
            f"it conflicts with `{base}`, and {cause}",
        )
    return (
        f"merge `{base}` into the pull request's branch, then comment `/nexkit review`",
        f"the rules of `{base}` want pull requests up to date, and with "
        "`conflicts.auto_resolve` off NexKit does not update the branch",
    )


def required_checks(gh, base, pr, head):
    """(failed, pending, complete): the names of the checks that the merge of pull request
    `pr` needs and that failed on `head`, of those that have not reported on it or still
    run, and whether the names are all of them. The names come from the base branch's
    rulesets and classic branch protection, checked against the head's check runs and
    commit statuses, and from the checks GitHub marks as required on the pull request,
    which it lists only once they reported."""
    failed, pending = set(), set()
    try:
        names, complete = gh.required_checks(base)
    except GitHubError:
        names, complete = set(), False
    if names:
        try:
            runs = {run.get("name"): run for run in gh.check_runs(head)}
            statuses = {item.get("context"): item for item in gh.commit_statuses(head)}
        except GitHubError:
            names, complete = set(), False
        for name in names:
            run, status = runs.get(name), statuses.get(name)
            if run:
                # A check run has a conclusion once it completed.
                if not run.get("conclusion"):
                    pending.add(name)
                elif run["conclusion"] in autopilot.FAILED:
                    failed.add(name)
            elif status:
                if status.get("state") == "pending":
                    pending.add(name)
                elif status.get("state") in ("failure", "error"):
                    failed.add(name)
            else:
                pending.add(name)
    try:
        contexts = [c for c in gh.required_contexts(pr) if c.get("sha") == head]
    except GitHubError:
        contexts = []
    failed |= {c["name"] for c in contexts if c["state"] == "failed"}
    pending |= {c["name"] for c in contexts if c["state"] == "pending"}
    return sorted(failed), sorted(pending - failed), complete


def merge_state(gh, pr, tries=6, delay=5):
    """The pull request's `mergeable_state`, such as "behind" or "blocked", or None. GitHub
    works it out in the background after a branch moves and says "unknown" until then."""
    for attempt in range(tries):
        try:
            state = gh.pull(pr).get("mergeable_state")
        except GitHubError:
            return None
        if state != "unknown":
            return state
        if attempt < tries - 1:
            time.sleep(delay)
    return None


def _tip(gh, branch):
    try:
        return gh.branch_sha(branch)
    except GitHubError:
        return None


def _head(gh, pr):
    try:
        return gh.pull(pr)["head"]["sha"]
    except (GitHubError, KeyError, TypeError):
        return None


def _required_failed(gh, cfg, target, row, message, names, workflow, default_branch):
    """(outcome, message) after required checks failed, at the round's first try of the
    merge or while it waited for them: an automatic fix round within
    `fix.max_auto_rounds`, as after failing checks of a round, unless they fail as the
    default branch does while autopilot's bug issue about that is open (`ci_waiting`, see
    `autopilot.ci_wait`). The state comment keeps the failed checks for the fix round,
    which merges a base branch that has moved first.

    At the first try, `target["state"]` is the state that the reporting round saves, and
    the round starts the fix round for the `auto_fix` outcome; here it is only updated."""
    pr, head = target["pr"], target["head"]
    failed = autopilot.failed_checks(gh, head, names)
    reporting = target.get("state")
    if reporting is None:
        comment_id, state = read_state(gh.comments(pr))
        read = json.loads(json.dumps(state))
        state = state or empty_state(target["issue"])
    else:
        comment_id, state = None, reporting

    def save():
        if reporting is None:
            progress.save_state(gh, pr, comment_id, state, read)

    state["feedback"] = {**(state.get("feedback") or {"head": head}), "required": failed}
    what = _failed_line(failed, head, bool(target.get("waiting")))
    limit = cfg["fix"]["max_auto_rounds"]
    decision = {"base": target["base"], "issue": target["issue"]}
    # Whether the base branch fails the same way is looked up whatever the count: the engine
    # decides whether it matters, and ignores it when no fix round is left.
    wait = _ci_wait(gh, cfg, decision, autopilot.as_checks(failed), default_branch)
    # What follows is the engine's (`host.required_failed`).
    from .host import Refused, refused_parts, required_failed

    seen = {}
    try:
        ends = required_failed(gh, cfg, target["issue"], pr, wait, seen, write=True)
    except Refused as error:
        save()
        target["found"] = {"refused": refused_parts(error, pr, at="merge")}
        return "merge_refused", f"{message}\n\n{what}"
    if ends == "needs_human":
        save()
        target["found"] = {"failing": [item["name"] for item in failed]}
        line = (
            "No automatic fix rounds remain. Comment `/nexkit fix <instructions>`, push a "
            "commit yourself, or close the PR."
        )
        return "needs_human", f"{message}\n\n{what} {line}"
    if ends == "ci_waiting":
        state["ci_wait"] = row["ci_wait"] = wait
        save()
        line = autopilot.ci_wait_message(wait, [item["name"] for item in failed])
        return autopilot.CI_WAITING, f"{message}\n\n{what} {line}"
    if reporting is None:
        # The round that waited for its checks sends the fix round once its comment holds it.
        inputs = {"command": "fix", "number": str(pr), "note": "", "auto": "true"}
        row["next"] = inputs
        target["sends"].append((inputs, dispatches.ROUND))
    save()
    line = f"Starting automatic fix round {seen['counted']} of {limit}."
    return "auto_fix", f"{message}\n\n{what} {line}"


def _failed_line(failed, head, waited):
    """What the round's comment says of the required checks that failed on `head`, while
    the merge `waited` for them or at its first try."""
    when = " while the merge waited for {}." if waited else ", so GitHub refused the merge."
    if not failed:
        return f"A required check failed on `{head[:7]}`" + when.format("it")
    names = ", ".join(f"`{item['name']}`" for item in failed)
    if len(failed) == 1:
        return f"Required check {names} failed on `{head[:7]}`" + when.format("it")
    return f"Required checks {names} failed on `{head[:7]}`" + when.format("them")


def _head_moved(gh, cfg, target, row, message, workflow, default_branch):
    """Check and review the new head of a pull request whose branch moved after the round
    checked it: the round's approval is for a commit that is no longer its head. The engine
    hears the new head as an observation first and checks it (`host.accept_answer`); with
    none read, or none newer, a person decides. The review is queued on `target["sends"]` and
    recorded in the round's `next`, as `_start_review` does."""
    from .host import Refused, Unfit, head_observed

    pr = target["pr"]
    head, unread = None, None
    try:
        head = gh.pull(pr)["head"]["sha"]
    except GitHubError as error:
        unread = str(error)
    before = [head_observed(target["issue"], pr, head)] if head else []
    try:
        text = "The change moved after its checks."
        end = _engine_accept(gh, cfg, target, "headMoved", text, before)
        if end not in ("review", "person"):
            raise Unfit(f"The engine answers {end!r} to a change that moved.")
    except Refused as error:
        return _engine_refused(target, message, error)
    if end == "review":
        # Sent once the round's comment holds it. When GitHub refuses it, nobody is asked: a
        # sweep sends the review again.
        inputs = {"command": "review", "number": str(pr), "note": "", "auto": "true"}
        row["next"] = inputs
        target["sends"].append((inputs, dispatches.UPDATE_REVIEW))
    elif unread is None:
        unread = "its head did not move"
    if unread is not None:
        target["found"] = {
            "refused": (
                PUSH_REVIEW,
                "its branch moved after the round checked it, and NexKit could not start a "
                f"review: {autopilot.quoted(unread)}",
            )
        }
        return "merge_refused", f"{message}\n\nNexKit could not start a review: {unread}"
    line = (
        f"The branch moved to `{head[:7]}` after this round checked it, so NexKit started "
        "`/nexkit review` on the new commit."
    )
    return "head_moved", f"{message}\n\n{line}"


def _swept(gh, cfg, number):
    """Whether autopilot's sweeps look at this issue, so they can merge its pull request."""
    if not autopilot.takes(cfg):
        return False
    try:
        return autopilot.taken(gh, cfg, gh.issue(number))
    except GitHubError:
        return False


def _update_branch(gh, cfg, target, row, message, limit, workflow, default_branch):
    """Bring a branch that branch protection wants up to date with its base branch, and
    check and review the new commit, within `conflicts.max_rounds` per pull request. Whether
    an update is left, or a person decides, is the engine's (`host.accept_answer`), and so is
    what follows an update that GitHub refused (`host.update_failed`)."""
    from .host import Refused, Unfit, accept_answer, refused_parts, update_failed

    pr, base = target["pr"], target["base"]

    def save():
        if target.get("state") is not None:
            # The reporting round's approval, before the review it starts reads it: an
            # implement round's report runs beside that review, in the issue's queue.
            target["state_comment"], target["state"] = progress.save_state(
                gh, pr, target.get("state_comment"), target["state"], target.get("state_read")
            )
            target["state_read"] = json.loads(json.dumps(target["state"]))

    result = {"accepted": False, "refusal": "behind", "text": f"It is behind `{base}`."}
    try:
        end, _ = accept_answer(gh, cfg, target["issue"], pr, result, write=True)
        if end not in ("update", "person"):
            raise Unfit(f"The engine answers {end!r} to a branch that is behind.")
    except Refused as error:
        do, why = refused_parts(error, pr, at="merge")
        target["found"] = {"refused": (do, why)}
        return (
            "merge_refused",
            f"{message}\n\n**What unblocks it:** {textutil.ended(autopilot.person(do, why))}",
        )
    updating = end == "update"
    why = update_branch(
        gh,
        target,
        row,
        limit,
        workflow,
        default_branch,
        before_review=save,
        left=updating,
        sends=target["sends"],
    )
    if why and updating:
        # An update that GitHub refused goes back to the engine, which hands it to a person.
        try:
            update_failed(gh, cfg, target["issue"], pr, why, write=True)
        except Refused as error:
            do, why = refused_parts(error, pr, at="update")
            target["found"] = {"refused": (do, why)}
            unblocks = autopilot.person(do, why)
            return "merge_refused", f"{message}\n\n**What unblocks it:** {textutil.ended(unblocks)}"
    if why:
        target["found"] = {
            "refused": (
                f"merge `{base}` into the pull request's branch, then comment `/nexkit review`",
                f"`{base}` wants pull requests up to date, and NexKit did not update it: "
                + autopilot.quoted(why),
            )
        }
        return "merge_refused", f"{message}\n\n{why}"
    line = (
        f"It is behind `{base}`, which branch protection does not allow: NexKit merged `{base}` "
        "into it and started `/nexkit review` on the new commit, which checks it and keeps "
        "this approval when the pull request's own change is the same."
    )
    return "branch_updated", f"{message}\n\n{line}"


def _held(gh, cfg, number):
    """The label that holds issue `number`, or None (see `autopilot.held`), for a round that
    must not fail because of it."""
    try:
        return autopilot.held(gh, cfg, number)
    except GitHubError as exc:
        # Held, to be safe: the next sweep starts what this held back once it can read
        # that no label holds the issue.
        print(f"warning: could not read whether #{number} is on hold: {exc}", file=sys.stderr)
        return UNREAD_HOLD


# What `_held` gives when it could not read whether a label holds an issue.
UNREAD_HOLD = "a label it could not read"


def _held_line(issue, label, held, later):
    if label == UNREAD_HOLD:
        return (
            f"NexKit could not read whether a label holds #{issue}, so it {held}. The next "
            f"autopilot sweep {later} once it can read that none does."
        )
    return (
        f"#{issue} is on hold (`{label}`), so NexKit {held}. Once the label is removed, the "
        f"next autopilot sweep {later}."
    )


def _skipped_conflicting(
    gh, cfg, decision, pr, head, files, row, workflow_ref, default_branch, sends
):
    """(outcome, message) for a round whose commit conflicts with the base branch's tip as
    `publish` saw it: such a head cannot merge, so its checks and review did not run, and
    the conflict round starts at once, within `conflicts.max_rounds`, unless a label holds
    its issue, as the engine decides (`host.conflicting`). The round goes on `sends` and into
    the row's `next`, as `start_conflict_round` does for the round that reports. Raises
    `host.Refused`."""
    base = decision["base"]
    listed = ", ".join(f"`{name}`" for name in files)
    message = (
        f"`{head[:7]}` conflicts with `{base}` in {listed}, so NexKit skipped its checks and "
        f"AI review: the pull request cannot merge until the conflict is resolved."
    )
    from .host import conflicting

    label = _held(gh, cfg, decision["issue"])
    try:
        ends = conflicting(gh, cfg, decision, pr, head, label, write=True)
        if ends == "held":
            row["held_back"] = "conflicts"
            later = "starts the round that resolves it"
            held = "starts no round to resolve it"
            return autopilot.HELD, f"{message} {_held_line(decision['issue'], label, held, later)}"
        started = start_conflict_round(
            gh,
            pr,
            base,
            workflow_file(workflow_ref),
            default_branch,
            cfg["conflicts"]["max_rounds"],
            row=row,
            left=ends == "round",
            sends=sends,
        )
    except GitHubError as exc:
        started = f"NexKit could not start a round to merge `{base}`: {exc}"
    if started.startswith("Started"):
        return "conflict_fix", f"{message} {started}"
    started = started or f"No round to merge `{base}` started."
    return "conflicting", f"{message} {started} Comment `/nexkit fix` to resolve it."


# Outcomes of an implement round that leave its pull request as it is, with no round on
# its way. The engine decides from the stored state whether a conflict round skipped while it
# ran starts when it ends: it does after `ready`, not after a failed or waiting item.
IMPLEMENT_LEFT = {"ready", "needs_human", "review_failed", "retry_failed", autopilot.CI_WAITING}


def _conflicts_after(gh, cfg, decision, pr, row, workflow, default_branch, sends):
    """Start the conflict round that NexKit left out while this implement round ran, when
    the pull request conflicts with its base branch now and no label holds its issue. The round
    goes on `sends`. Returns text for the round."""
    if _held(gh, cfg, decision["issue"]):
        return ""
    from .host import Refused, base_moved, refused_reason

    try:
        if not is_conflicting(gh, pr):
            return ""
        # The engine decides whether a conflict round is left, while the host's other
        # reasons not to start one stay `start_conflict_round`'s.
        answer = base_moved(
            gh,
            cfg,
            decision["issue"],
            pr,
            row.get("head"),
            True,
            False,
        )
        started = start_conflict_round(
            gh,
            pr,
            decision["base"],
            workflow,
            default_branch,
            cfg["conflicts"]["max_rounds"],
            row=row,
            left=answer == "round",
            sends=sends,
        )
    except Refused as error:
        return f"\n\n#{pr}: {refused_reason(error, pr)}"
    except GitHubError as exc:
        return f"\n\nCould not check #{pr} for conflicts with `{decision['base']}`: {exc}"
    return f"\n\nIt conflicts with `{decision['base']}`. {started}" if started else ""


def merge_waiting(gh, cfg, step, workflow, default_branch, now=None):
    """Try the merge again for a pull request whose round approved it but did not merge it:
    from an autopilot sweep, once required checks that had not passed may have
    (`merge_waiting`), or once GitHub reports a refused one as mergeable (`clean`); or
    after a writer approved it (see `maintain.merge_approved`), whose `intro` then starts
    the text. A required check that failed meanwhile gets an automatic fix round (see
    `_required_failed`). The round's comment shows what happened, unless the pull request
    was merged or closed first. Returns a line for the log."""
    pr = step["pull"]
    for comment, run in run_comments(gh.comments(pr)):
        if comment["id"] != step["round_comment"]:
            continue
        waited = run.get("outcome") == "merge_waiting"
        target = {"pr": pr, "head": run["head"], "issue": step["number"], "base": step["base"]}
        target["waiting"] = waited
        target["clean"] = bool(step.get("clean"))
        target["tried_again"] = True
        # The rounds the merge starts, sent once the round's comment holds them.
        target["sends"] = []
        intro = step.get("intro", "")
        outcome, text = merge_pull(gh, cfg, target, run, intro, workflow, default_branch)
        if outcome == "merge_waiting" and waited:
            return f"#{pr} still waits for its required checks."
        if outcome == autopilot.SPLIT_WAITING and run.get("outcome") == outcome:
            return f"#{pr} still waits for the re-plan above it."
        if outcome == autopilot.PULL_CLOSED:
            # Its round stays as it was, as after any merge by a person, and NexKit's own
            # merge that got there first keeps its text.
            return f"#{pr}: pull_closed; its round stays as it was."
        if outcome == "merge_refused" and step.get("clean"):
            # GitHub called it mergeable and still refused: sweeps leave this head alone.
            run["refused_clean"] = run["head"]
        run.update(outcome=outcome, status=run_status(outcome))
        reason = needs_person(outcome, cfg, found={"pull": True, **target.get("found", {})})
        if reason:
            run["attention"] = reason
        else:
            run.pop("attention", None)
        progress.edit_run(gh, pr, comment, run, text.strip())
        _send_queued(gh, workflow, default_branch, target["sends"])
        notify(gh, cfg, pr, reason)
        return f"#{pr}: {outcome}."
    return f"#{pr}: its round comment is gone."


def close_merged_issue(gh, issue, pr, sha):
    """Close the issue a pull request implements after NexKit merged it.

    GitHub closes it too, through the pull request's `Closes` line, but not at once and not
    when a person edited that line away; when its close lands between NexKit's read and
    NexKit's close, the issue counts as closed here. Returns (closed, lines for the round's
    comment). A failure leaves the merge as it is."""
    try:
        if gh.issue(issue).get("state") != "open":
            return False, []
        commit = f" in {sha}" if sha else ""
        gh.comment(issue, f"NexKit merged #{pr}{commit}, which implements this issue.")
        by_nexkit = close_or_find_closed(gh, issue)
    except GitHubError as exc:
        return False, [f"Could not close #{issue}: {exc}. Close it yourself."]
    return True, [closed_line(issue, by_nexkit)]


def _open_previous(review):
    """The previous findings that the review marked still open, as findings. A previous
    finding has only a short restatement, so its location is left empty (general)."""
    return [
        {"severity": item["severity"], "location": "", "body": item["finding"]}
        for item in review.get("previous_findings") or []
        if item.get("resolution") == "unresolved"
    ]


def _kept_findings(findings):
    """The findings that the state comment keeps, the review's own and the previous ones it
    marked still open (the new ones first): all of them up to
    `MAX_FINDINGS`, else the blocking ones first and then the others, each group in the
    reviewer's order, so that no blocking finding is lost to suggestions written before it.
    The cut list leads with them, as the pull request review does."""
    if len(findings) <= MAX_FINDINGS:
        return findings
    return sorted(findings, key=lambda f: f.get("severity") != "blocking")[:MAX_FINDINGS]


def _record(state, decision, row, agent, review, checks):
    """Keep what the next review and the next fix rounds need: the last review's findings
    and the previous findings it marked still open, and the recent fix rounds, each with
    the checks that still failed after it."""
    # What the state keeps of a text bounds a copy that only feeds later prompts, as the
    # engine's HISTORY does (docs/state.md#state): the comments show each text whole.
    if decision["action"] == "fix":
        fixes = (state.get("fixes") or [])[-(MAX_FIXES - 1) :]
        fixes.append(
            {
                "round": row["round"],
                "head": row["head"],
                "auto": bool(decision.get("auto")),
                "summary": clip(agent.get("summary")),
                "note": clip(decision.get("note"), 2000),
            }
        )
        cause = str((agent.get("output") or {}).get("cause") or "").strip()
        if cause:
            fixes[-1]["cause"] = clip(cause, 2000)
        if decision.get("diagnose"):
            fixes[-1]["diagnosis"] = True
        if checks is not None:
            # Left out when the checks did not run.
            fixes[-1]["failing"] = [
                {"name": name, "signature": signature}
                for name, signature in failing_signatures(checks).items()
            ][:MAX_FINDINGS]
        if agent.get("start_base"):
            fixes[-1]["conflicts"] = (agent.get("conflicts") or [])[:MAX_FINDINGS]
        state["fixes"] = fixes
    if review:
        findings = [*(review.get("findings") or []), *_open_previous(review)]
        kept = _kept_findings(findings)
        state["last_review"] = {
            "round": row["round"],
            "head": row["head"],
            "verdict": review["verdict"],
            "findings": [_stored_finding(f) for f in kept],
        }
        if len(findings) > len(kept):
            # How many the next review's prompt is told were left out; older records lack it.
            state["last_review"]["left_out"] = len(findings) - len(kept)
        if to_decide(review):
            state["last_review"]["decide"] = list(to_decide(review))
            # What the review found for each, for a round that carries the approval over.
            state["last_review"]["decide_evidence"] = {
                item: clip(found, DECIDE_EVIDENCE)
                for item, found in decide_evidence(review).items()
            }


def _with_repeated(feedback, repeated):
    """The state comment's `feedback` with the checks that failed the same way before and
    after a fix round, which the engine names: the next automatic fix round diagnoses them
    first (`route`)."""
    found = {key: value for key, value in feedback.items() if key not in ("repeated", "run_id")}
    if repeated:
        found["repeated"] = repeated
    if "run_id" in feedback:
        found["run_id"] = feedback["run_id"]
    return found


def _flaky_records(checks, run_id):
    """[(check name, flaky tests, attempt)] for each passed check of `checks.json` whose
    `flaky_tests` has the shape `checks.find_flaky` writes. The file comes from repository
    code, so each field is checked, and a test that does not fit is left out."""
    if not isinstance(checks, list) or not run_id.isdigit():
        return []
    found = []
    for check in checks:
        if not isinstance(check, dict) or check.get("passed") is not True:
            continue
        name, listed = check.get("name"), check.get("flaky_tests")
        if not isinstance(name, str) or not isinstance(listed, list):
            continue
        fields = ("test", "name", "file", "error")
        tests = [
            {key: test[key] for key in fields}
            for test in listed
            if isinstance(test, dict)
            and all(isinstance(test.get(key), str) for key in fields)
            and test["test"]
        ]
        attempt = check.get("flaky_attempt")
        valid = isinstance(attempt, int) and not isinstance(attempt, bool) and attempt > 0
        if tests:
            found.append((name, tests, attempt if valid else 1))
    return found


def _record_flaky_tests(gh, cfg, decision, pr, head, checks):
    """Record the tests that failed and then passed when a passed check ran them again
    (`checks.find_flaky`), on the issues of `autopilot.record_flaky_tests`, when autopilot
    is on. A record is written once for each test, run and attempt of the `verify` job, so
    running this again writes nothing new. A failure to write is logged, never raised: a
    flaky test does not change the round's outcome. Returns lines for the log."""
    run_id = os.environ.get("GITHUB_RUN_ID") or ""
    records = _flaky_records(checks, run_id) if autopilot.takes(cfg) else []
    if not records:
        return []
    lines = []
    try:
        since = datetime.now(UTC) - autopilot.CI_LOOK_BACK
        where = autopilot.locate(gh, cfg)
        run = {"id": int(run_id), "html_url": run_url(), "head_sha": head}
        for name, tests, attempt in records:
            # Fetched again for each check: an earlier check may have opened the issue.
            known = autopilot._ci_records(gh, name, autopilot.ci_issues(gh, since))
            lines += autopilot.record_flaky_tests(
                gh, cfg, where, name, decision["base"], known, tests, run, attempt, pull=pr
            )
    except GitHubError as exc:
        print(f"::warning::Could not record flaky tests: {autopilot.logged(exc)}")
    for line in lines:
        print(one_line(line))
    return lines


def _ci_wait(gh, cfg, decision, checks, default_branch):
    """`autopilot.ci_wait` for a round that must not fail because of it: without what it
    reads, the round gets the usual fix round."""
    try:
        return autopilot.ci_wait(gh, cfg, decision, checks, default_branch)
    except GitHubError as exc:
        print(
            f"warning: could not compare the checks with the default branch: {exc}", file=sys.stderr
        )
        return None


def _changed_during_round(gh, decision, pull):
    """Whether a writer changed the requirements after this round started, which is after its
    run comment on the pull request `pull` (`host.requirements_changed_since`). A round whose run
    comment cannot be found or read, or whose GitHub reads fail, counts as having none, so its
    comment makes no claim about the time of the change."""
    from . import host

    try:
        number = decision["issue"]
        pull_comments = gh.comments(pull)
        found = find_run(pull_comments, run_url())[0]
        comment = next((c for c in pull_comments if c["id"] == found), None)
        if comment is None or not comment.get("created_at"):
            return False
        return host.requirements_changed_since(
            gh, number, gh.comments(number), pull_comments, comment["created_at"], pull
        )
    except (GitHubError, KeyError) as exc:
        print(f"::warning::Could not look for a change during the round: {autopilot.logged(exc)}")
        return False


def _say_change_waits(gh, decision, cfg):
    """Let the run comment of a round say that a writer's edit or a collaborator's comment came
    while the round ran, and what follows (`host.change_notice`). The change waits for the round
    to end: only the next run of the item takes it. A plan or implement round of an issue looks
    at the issue's changes. A fix or review round of the issue's pull request that no person
    started looks at writers' changes of requirements on the issue and the pull request, after
    its comment. A GitHub error only warns, and a round with no change leaves the comment as it
    is."""
    from . import host

    action, pull = decision.get("action"), decision.get("pr")
    if cfg is None or (pull and (action not in ("fix", "review") or decision.get("person"))):
        return
    if not pull and action not in ("plan", "implement"):
        return
    try:
        number = decision["issue"]
        comments = gh.comments(number)
        pull_comments = gh.comments(pull) if pull else None
        round_comments = pull_comments if pull else comments
        comment = next(
            (c for c in round_comments if c["id"] == find_run(round_comments, run_url())[0]), None
        )
        if comment is None:
            return
        notice = host.change_notice(
            gh,
            cfg,
            number,
            comments,
            since=comment,
            stage=action,
            pull_comments=pull_comments,
            pull=pull,
        )
    except (GitHubError, KeyError) as exc:
        print(f"::warning::Could not look for a change during the round: {autopilot.logged(exc)}")
        return
    if notice:
        decision["changed"] = notice


def _send_queued(gh, workflow, ref, sends):
    """Send the rounds that a report queued as `(inputs, kind)`, once the comment that records
    each as its `next` is saved. A dispatch that GitHub refuses is logged, not raised: the round
    keeps its `next`, and the first sweep after `autopilot.lost_after_minutes` sends it again."""
    for inputs, kind in sends:
        try:
            dispatches.send(gh, workflow, ref, inputs, kind)
        except GitHubError as exc:
            print(
                f"::warning::Could not start {kind} for #{inputs['number']}: "
                f"{autopilot.logged(exc)}. Its round keeps `next`, and a sweep sends it again "
                "after autopilot.lost_after_minutes."
            )


def report(gh, decision, cfg, needs, artifacts, *, workflow_ref, default_branch):
    """Post the outcome. Returns a short machine-readable summary for logs and tests. A round
    of a pull request first marks each earlier round of it that ended without a report as lost
    (`autopilot.settle_earlier`); a GitHub error there is logged and never stops the report.
    The rounds it starts as it ends (the automatic fix round, a run again after a transient
    error, a review, a conflict round, the review after a branch update) are queued on `sends`
    with their inputs, which each round also stores as its `next`. They are sent after every
    other write that can stop the report, so a report that GitHub stops and that runs again in
    the same run starts each once. A dispatch that GitHub refuses is logged and does not stop the
    report: the round keeps its `next`, and a sweep sends it again (`autopilot._handed_on`).
    Before it sets a status or posts a review, a round whose pull request's head moved on is
    stopped (`_stopped_by_push`): no review of the old head is posted. A review result of
    `moved`, which the review job writes when it skipped its agent for a moved head, is untrusted:
    `report` decides only from its own read of the head, and shows a move it cannot confirm as a
    transient review error (`unconfirmed_move`)."""
    if decision.get("pr"):
        try:
            autopilot.settle_earlier(gh, decision["pr"], run_url())
        except GitHubError as exc:
            print(f"::warning::Could not mark earlier runs as lost: {autopilot.logged(exc)}")
    if decision.get("pr"):
        # The round's report saves the round's comment, which says what changed meanwhile.
        _say_change_waits(gh, decision, cfg)
    sends = []
    result = _report(gh, decision, cfg, needs, Path(artifacts), workflow_ref, default_branch, sends)
    fields = {"outcome": result["outcome"]}
    kept = (
        "resume",
        "attention",
        "agents",
        "timed_out",
        "questions",
        "transient_error",
        "setup_failure",
        "updated_branch",
        "setup_updated",
        "next",
        "no_change",
        "protected_paths",
    )
    for key in kept:
        if result.get(key):
            fields[key] = result[key]
    if not decision.get("pr"):
        _say_change_waits(gh, decision, cfg)
    progress.finish(gh, decision, run_status(result["outcome"]), result["summary"], **fields)
    # The last writes that can stop the report: a report run again in the same run starts each
    # round once.
    _send_queued(gh, workflow_file(workflow_ref), default_branch, sends)
    retry = result["outcome"] == autopilot.RETRY_WAITING
    wait_for_reset(gh, cfg, result.get("resume_at"), workflow_ref, default_branch, retry=retry)
    notify(
        gh,
        cfg,
        result.get("pr") or decision.get("pr") or decision["issue"],
        result.get("attention"),
    )
    for line in autopilot.after_run(
        gh, cfg, decision, result["outcome"], workflow_file(workflow_ref), default_branch
    ):
        print(line)
    return result


def wait_for_reset(gh, cfg, at, workflow_ref, default_branch, retry=False):
    """Start the run that waits for a paused command's reset, however far away it is: the
    waiting runs hand over to each other until then. Not when `usage_limit.wait_minutes` is 0,
    or, with `retry`, the longest wait of `retry.wait_minutes`, which leave it to the
    scheduled check, nor when the reset is beyond `PAUSE_WINDOW`."""
    when = parse_iso(at)
    wait = reach(cfg, retry)
    if not when or not wait or when > datetime.now(UTC) + PAUSE_WINDOW:
        return
    try:
        start_waiting(gh, workflow_file(workflow_ref), default_branch)
    except GitHubError as exc:
        print(f"warning: could not start waiting for the reset: {exc}", file=sys.stderr)


def carried_over(state, reviewed):
    """The review a round carried over from the approved commit its head merged the base
    branch into, with that review's findings, as the state comment kept them."""
    sha = reviewed["carried"]
    last = state.get("last_review") or {}
    findings = (last.get("findings") or []) if last.get("head") == sha else []
    carried = {
        "verdict": "approve",
        "summary": f"The review of `{sha[:7]}` carried over.",
        "criteria": [],
        "findings": findings,
        "carried": sha,
    }
    decide = (last.get("decide") or []) if last.get("head") == sha else []
    if decide:
        # The items a person decides wait for their approval of the new head too.
        carried["decide"] = decide
        carried["decide_evidence"] = dict(last.get("decide_evidence") or {})
    return carried


def _carry_line(decision, base, carry):
    """What the round's comment says about carrying the approval over, or ""."""
    sha = decision.get("carry_from") or ""
    if not sha or "carried" not in carry:
        # No comparison: the review job did not run, or stopped before it compared.
        return ""
    if carry.get("carried"):
        return (
            f"The AI review of `{sha[:7]}` carried over, so no review agent ran: NexKit merged "
            f"`{base}` into it without a conflict, and the pull request's own change is the "
            "one the review approved."
        )
    why = carry.get("why") or "the changes differ"
    return f"The AI review ran again rather than carry over the approval of `{sha[:7]}`: {why}."


def shortened_line(*results):
    """What the round's comment says about the texts that an agent's prompt kept only the
    start of or left out, from the results of the round's agents, or "". A person who
    answers the agent then knows that NexKit shortened them, and that the agent had each
    whole."""
    found = {}
    for result in results:
        for item in (result or {}).get("shortened") or []:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                found.setdefault(one_line(item["name"]), item)
    if not found:
        return ""
    parts = []
    for name, item in list(found.items())[:10]:
        kept, length = item.get("kept"), item.get("length")
        if isinstance(item.get("left_out"), int):
            parts.append(f"{name} (left out)")
            continue
        sizes = isinstance(kept, int) and isinstance(length, int)
        parts.append(name + (f" ({kept:,} of {length:,} characters)" if sizes else ""))
    more = f", and {len(found) - 10} more" if len(found) > 10 else ""
    left_out = any(isinstance(item.get("left_out"), int) for item in found.values())
    had = "had only their start or left them out," if left_out else "had only their start"
    return (
        "**Shortened for the agent:** these texts are longer than a prompt keeps, so its "
        f"prompt {had} and the agent read each whole from a file: " + "; ".join(parts) + more + "."
    )


def linked_line(*results):
    """What the round's comment says about the texts NexKit read for the round's agents
    because the issue, or the issues it was split from, refer to them, and those it could
    not read, from the results of the round's agents, or "". A person who reads the plan or
    the change then knows what the agents worked from, and what they did not have."""
    read, skipped = {}, {}
    for result in results:
        found = (result or {}).get("linked")
        if not isinstance(found, dict):
            continue
        for into, key in ((read, "read"), (skipped, "skipped")):
            for item in found.get(key) or []:
                if isinstance(item, str):
                    # In code, so that GitHub links no `#12` and mentions no issue each round.
                    into.setdefault(textutil.inline(one_line(item)), None)

    def listed(items):
        names = list(items)
        more = f", and {len(names) - 10} more" if len(names) > 10 else ""
        return "; ".join(names[:10]) + more

    lines = []
    if read:
        lines.append(f"**Read for the agent:** {listed(read)}.")
    if skipped:
        lines.append(
            f"**Linked but not read:** {listed(skipped)}. The agents were told to ask rather "
            "than guess when the work depends on one of these."
        )
    return "\n".join(lines)


def _saved_text(comments, comment):
    """The text of the round comment `comment` of `comments` as a round saved it: what follows its
    table and its line of agents, without the marker. "" when it has none."""
    lines = RUN_PATTERN.sub("", run_body(comments, comment)).strip().splitlines()
    rule = next((i for i, line in enumerate(lines) if line.startswith("|---")), None)
    if rule is None:
        return ""
    paragraphs = "\n".join(lines[rule + 2 :]).strip().split("\n\n", 1)
    if paragraphs[0].startswith("**Agents:**"):
        paragraphs = paragraphs[1:]
    return "\n\n".join(paragraphs).strip()


def _stopped_by_push(gh, cfg, decision, found, saved, ran, workflow):
    """The result of a round that a push stopped, or None when it goes on to report.

    The pull request's head is read before `report` sets a status or posts a review, and no
    event is needed to notice a push (D25). When it moved on from the round's head, the round
    stops as `maintain.pushed` stops one (`maintain.stop_for_push`, which asks the engine first),
    but ends its own record and cancels nothing: no review of the old head is posted, and one
    review of the new head follows. A fix round's own commit is the head, so it stops nothing. A
    head that cannot be read, a closed pull request or a fork, a round that cannot be found, and
    an engine that refuses or answers no cancel leave the report as it is.

    A report that runs again in the same run finds its round `superseded` or `stop_failed`, and
    returns that without a write: the review of the new head is sent once.

    `found` is (the pull request, the round's head, the publish result), `saved` the comments of
    the pull request, the id of this run's round comment and its record, `ran` the checks, the
    agent's result and what it spent, the review's and what that spent, and `workflow` the workflow
    and the default branch that the review is dispatched on."""
    from .maintain import stop_for_push, unstoppable

    pr, head, publish = found
    comments, round_id, row = saved
    checks, agent, agent_ran, reviewed, review_ran = ran
    workflow_ref, default_branch = workflow
    action = decision["action"]

    def result(record, text):
        return {
            "outcome": record["outcome"],
            "summary": f"Pull request #{pr}: {text}" if action == "implement" else text,
            # What the stopped round's record shows of it.
            **{key: record.get(key) for key in ("attention", "agents")},
            "pr": pr,
            "head": head,
        }

    if row.get("outcome") in (SUPERSEDED, STOP_FAILED) and round_id:
        comment = next((c for c in comments if c["id"] == round_id), None)
        return result(row, _saved_text(comments, comment) if comment else "")
    run_id = os.environ.get("GITHUB_RUN_ID") or ""
    if cfg is None or not pr or not run_id.isdigit():
        return None
    try:
        pull = gh.pull(pr)
    except GitHubError as exc:
        print(f"::warning::Could not read the head of #{pr}: {autopilot.logged(exc)}")
        return None
    if pull["head"]["sha"] == head or unstoppable(gh, pull):
        return None
    from .host import Refused, round_published

    if action in ("implement", "fix"):
        # So the stored version is the round's head, which the push is then compared with.
        try:
            round_published(gh, cfg, decision, pr, head, agent, agent_ran, False)
        except Refused as error:
            why = autopilot.logged(error)
            print(f"::warning::The state of #{decision['issue']} does not hold the round: {why}")
    stage = "review" if reviewed or review_ran else "checks"
    fields = {"tokens": _tokens(agent if action != "review" else None, reviewed)}
    _show_agents(fields, agent if action != "review" else None, reviewed)
    if decision.get("pr"):
        if not round_id:
            return None
        stoppable = (pr, {"id": round_id}, row, int(run_id), stage)
    else:
        # The implement round that opened the pull request shows on its issue.
        issue = decision["issue"]
        where, record = find_run(gh.comments(issue), run_url())
        if not where:
            return None
        stoppable = (issue, {"id": where}, record, int(run_id), stage)
        # What the round's own record holds, which the pull request's has not got yet.
        keys = ("trigger", "action", "kinds", "why", "changed", "conflicts", "resumed", "retry")
        fields.update({key: row[key] for key in keys if key in row})
    own = {"head": head, "passed": passed_checks(checks), "fields": fields}
    record, line = stop_for_push(
        gh, cfg, pull, stoppable, workflow_file(workflow_ref), default_branch, own
    )
    if record is None:
        print(autopilot.logged(line))
        return None
    return result(record, line.removeprefix(f"#{pr}: "))


def _report(gh, decision, cfg, needs, artifacts, workflow_ref, default_branch, sends):
    action = decision["action"]
    agent = _load(artifacts / "nexkit-agent" / "result.json")
    agent_ran = _ran(artifacts / "nexkit-agent" / "run.json")
    review_result = _load(artifacts / "nexkit-review" / "result.json")
    shortened = "\n\n".join(
        line
        for line in (linked_line(agent, review_result), shortened_line(agent, review_result))
        if line
    )
    publish = json.loads(((needs.get("publish") or {}).get("outputs") or {}).get("result") or "{}")

    if action in ("plan", "implement", "fix"):
        if agent and agent.get("status") == "paused":
            return _paused_agent(gh, decision, cfg, agent)
        if agent and agent.get("status") == "up_to_date":
            message = (
                f"`{decision['base']}` merges cleanly into this pull request now; nothing to do."
            )
            return _up_to_date(
                gh, cfg, decision, agent, message, workflow_ref, default_branch, sends
            )
        if agent and agent.get("status") == "no_change_asked":
            ran = _ran(artifacts / "nexkit-agent" / "run.json")
            if action == "plan":
                return _plan_no_change_asked(gh, cfg, decision, agent, ran)
            return _no_change_asked(
                gh, cfg, decision, agent, ran, workflow_ref, default_branch, sends
            )
        if agent and agent.get("status") == "already_on_base":
            return _already_on_base(gh, cfg, decision, agent)
        failure = _stage_failure(decision, agent, publish)
        if failure:
            outcome, message = failure
            fields = {}
            repeated, signature = False, None
            if action in ("implement", "fix"):
                signature = _setup_signature(agent)
                repeated = _repeated_setup(gh, decision, signature)
            if repeated:
                # `setup` failed the same way on the run before: another try cannot pass, so
                # the engine hears an error that is no transient one.
                agent = {**agent, "transient": False}
            error = _transient(decision, agent, publish, needs)
            command = progress.COMMANDS[action]
            now, refused, failed, again = datetime.now(UTC), None, False, None
            behind, label, updated, why, moved = None, None, None, None, False
            seen = {}
            replayed = False
            if error and action == "fix" and decision.get("pr") and signature and not repeated:
                # A `setup` failure on a head behind its base: the engine hears it and may ask
                # for the update of the branch, which the base may have fixed the failure in.
                behind = _setup_behind(gh, decision)
            if error:
                # The engine decides when the stage runs again, and when a person does, after a
                # stop of the agent or of publish alike.
                from . import host

                try:
                    label = _held(gh, cfg, decision["issue"])
                    answer = host.stage_transient(
                        gh,
                        cfg,
                        decision,
                        now,
                        error,
                        label,
                        write=True,
                        behind=behind,
                        setup=behind is not None,
                        seen=seen,
                    )
                    if answer in (("update",), host.UPDATED):
                        if answer == host.UPDATED:
                            # The first try updated the branch and stored the answer: the fix
                            # may be started already, so this try starts nothing.
                            updated, why = _updated_head(gh, decision)
                            replayed = True
                        else:
                            updated, why = _setup_update(gh, decision)
                        answer = host.setup_updated(gh, cfg, decision, updated, why, write=True)
                except host.Refused as exc:
                    refused = host.refused_reason(exc, decision.get("pr"))
                else:
                    moved = answer == host.MOVED_ON
                    failed = answer == ("failed",)
                    if answer and not failed and not moved:
                        again = _retry(
                            gh,
                            decision,
                            command,
                            decision["target"],
                            workflow_ref,
                            default_branch,
                            answer,
                            # A first try that stored the update started the run already.
                            None if replayed else sends,
                        )
            before = None
            if behind is not None and not moved and not (again and updated):
                before = _not_updated(decision, why, seen.get("updateWithheld"), label)
            if again:
                line = _setup_line(decision, updated) if updated else None
                outcome, message, fields = _retrying(
                    gh, cfg, decision, agent, error, again, message, line, before
                )
                if updated:
                    fields = {**fields, "updated_branch": True, "setup_updated": updated}
            elif failed:
                outcome = "retry_failed"
                message = _retried(gh, decision, error, message, before)
            elif repeated:
                message += (
                    "\n\n`setup` failed the same way as on the run before, so NexKit does not run "
                    "the command again."
                )
                message = _retried(gh, decision, agent["error"], message)
            found = {
                "pull": bool(decision.get("pr")),
                "go": action == "implement" and not decision.get("pr"),
                "plan": action == "plan",
                "taken": _taken(gh, cfg, decision["issue"]),
                "questions": round_questions(agent),
                "timed_out": bool((agent or {}).get("timed_out")),
                "error": error if outcome == "retry_failed" else _failure_error(agent, publish),
                "stops": int(decision.get("retry") or 0) + 1,
                "setup_repeated": agent["setup"]["run"] if repeated else "",
            }
            reason = needs_person(outcome, cfg, found=found)
            if agent and agent.get("unchanged"):
                reason = _with_finding(reason, agent)
            protected = protected_paths(agent)
            if outcome == "agent_blocked" and protected:
                reason = autopilot.protected_reason(protected)
            if refused:
                reason = refused
            if moved:
                reason = None
                message += f"\n\n{MOVED_ON_LINE}"
            if outcome == autopilot.UNTRUSTED_ROUND and action in ("implement", "fix"):
                _untrusted_stop(gh, cfg, decision, reason)
            if (
                action in ("plan", "implement")
                and not decision.get("pr")
                and agent
                and not error
                # A time-out of a `/nexkit go` goes through `_stop_carried_on`; a plan's has no
                # other path to the engine, so it is sent here as an agent error.
                and (action == "plan" or not agent.get("timed_out"))
                and outcome in ("agent_blocked", "agent_error")
            ):
                # The result of a stopped plan or `/nexkit go` reaches the item's state for every
                # issue, so that a writer's next command starts at once and the sweep decides on it.
                from . import host

                try:
                    host.stage_stopped(gh, cfg, decision, agent, agent_ran, write=True)
                except (host.Refused, GitHubError) as exc:
                    why = host.refused_reason(exc, decision.get("pr"))
                    print(f"::warning::{autopilot.logged(why)}")
            if reason and autopilot.carries_on(gh, cfg, decision, outcome, agent, ran=agent_ran):
                reason = None
                message += "\n\nNexKit autopilot carries on from here."
                if action == "implement" and outcome == "agent_blocked" and not decision.get("pr"):
                    _mark_answer_waits(gh, decision, agent)
            if shortened:
                message = f"{message}\n\n{shortened}"
            if decision.get("pr"):
                _stop_round(gh, cfg, decision, agent, outcome, message, reason, **fields)
            return {
                "outcome": outcome,
                "summary": message,
                "attention": reason,
                "agents": agents_ran(agent),
                "resume_at": (fields.get("resume") or {}).get("at"),
                **fields,
                **_autopilot_fields(agent),
            }
        if action == "implement" and publish.get("no_change"):
            return _no_change(gh, cfg, decision, agent)
        if action == "plan":
            plan = publish.get("comment")
            output = agent.get("output") or {}
            summary = f"[Plan]({plan}) posted." if plan else ""
            # The plan's result goes to the engine once, for every item with a stored state, under
            # the item's own policies, and its answer is stored whether or not the plan needs a
            # person. The mention and autopilot's carry-on both read that one answer.
            from . import host

            # A plan that is not split and finds a change is needed may name open issues that
            # must close first: the issue is marked *blocked by* them before the engine's stored
            # go, which the sweep's gate then holds. A failure leaves the issue unmarked.
            needed = prerequisite_numbers(output)
            try:
                if (
                    needed
                    and not output.get("too_large")
                    and not filled(output.get("no_change"))
                    and not decision.get("pr")
                    and _taken(gh, cfg, decision["issue"])
                ):
                    autopilot.mark_prerequisites(gh, gh.issue(decision["issue"]), needed)
            except GitHubError as exc:
                print(
                    f"::warning::Could not mark #{decision['issue']} blocked by the issues "
                    f"its plan names, so it may start early: {autopilot.logged(exc)}"
                )
            try:
                actions = host.plan_finished(
                    gh, cfg, decision["issue"], output, agent_ran, write=True
                )
            except host.Refused as error:
                actions = None
                reason = host.refused_reason(error, decision.get("pr"))
            else:
                reason = needs_person("planned", cfg, plan=output, answer=actions)
            carried = autopilot.carries_on(
                gh, cfg, decision, "planned", agent, ran=agent_ran, planned=actions
            )
            if carried:
                reason = None
                summary += " NexKit autopilot carries on from here."
            if shortened:
                summary = f"{summary}\n\n{shortened}"
            return {
                "outcome": "planned",
                "summary": summary.strip(),
                "attention": reason,
                "agents": agents_ran(agent),
            }

    pr = publish.get("pr") or decision["pr"]
    head = publish.get("head") or decision["head"]
    already_done = action == "fix" and bool(publish.get("already_done"))
    # A round that found the branch already does what the change asks is no recheck of a cause
    # outside the code: a review that still fails starts an automatic fix round.
    recheck = action == "fix" and bool(publish.get("recheck")) and not already_done
    # The round's commit conflicts with the base branch's tip: no checks or review ran.
    conflicting = action in ("implement", "fix") and bool(publish.get("conflicts"))
    # With the checks that route skipped, which ran on no runner.
    skipped = decision.get("skipped_checks")
    checks = with_skipped(cfg, _load(artifacts / "nexkit-checks" / "checks.json"), skipped)
    # A person's pull request whose configuration NexKit would refuse fails its checks.
    config_error = decision.get("config_error") or ""
    if config_error:
        checks = [config_check(config_error), *(checks or [])]
    reviewed = unconfirmed_move(_load(artifacts / "nexkit-review" / "result.json"))
    review_ran = _ran(artifacts / "nexkit-review" / "run.json")
    given = reviewed["output"] if reviewed and reviewed.get("status") == "done" else None
    review = apply_criteria(given) if given else None
    confirm = unverified(review)
    review_paused = bool(reviewed) and reviewed.get("status") == "paused"
    url = run_url()

    comments = gh.comments(pr)
    comment_id, state = read_state(comments)
    read = json.loads(json.dumps(state))
    state = state or empty_state(decision["issue"])
    person = bool(decision.get("person"))
    if person:
        state["person"] = True
    # Only the review this round's decision named carries over.
    carried = (
        bool(reviewed)
        and reviewed.get("status") == "carried"
        and bool(decision.get("carry_from"))
        and reviewed.get("carried") == decision["carry_from"]
    )
    if carried:
        review = carried_over(state, reviewed)
    # Checklist items not met that a person decides: their approval merges.
    decide = to_decide(review)
    carry = _load(artifacts / "nexkit-review" / "carry.json") or {}
    # A round that waited for the default branch is over once another round reports.
    state.pop("ci_wait", None)
    round_id, row = progress.find_round(comments, decision)
    if decision.get("head") and decision["head"] != head:
        _restore_statuses(gh, decision["head"], state.get("feedback"), url)
    if not conflicting:
        # Before any status or review of this head: a push that came meanwhile stops the round.
        stopped = _stopped_by_push(
            gh,
            cfg,
            decision,
            (pr, head, publish),
            (comments, round_id, row),
            (checks, agent, agent_ran, reviewed, review_ran),
            (workflow_ref, default_branch),
        )
        if stopped:
            return stopped
    resume = None
    if review_paused:
        # The commit is published; the run again after the reset runs the checks and the review.
        if action == "review":
            again = auto_input(decision, resume=True)
        else:
            # The review stage of `/nexkit go` or a fix round resumes as `/nexkit review`.
            kept = {"autopilot": decision.get("autopilot"), "retry": decision.get("retry")}
            again = auto_input(kept, resume=True)
        message, resume = pause(
            reviewed, cfg, "review", pr, auto=again, resumed=bool(decision.get("resumed"))
        )
        _pause_statuses(gh, head, resume, url)
        if config_error:
            gh.set_status(head, "nexkit/checks", "failure", config_status(config_error), url)
        checks_ok, verdict = checks is not None and all(c["passed"] for c in checks), None
    elif conflicting:
        skipped = status_text(f"Not run: {head[:7]} conflicts with {decision['base']}")
        for context in progress.STATUS_CONTEXTS:
            gh.set_status(head, context, "error", skipped, url)
        checks_ok, verdict = False, None
    else:
        failed = "" if review else review_failure(reviewed)[0]
        checks_ok, verdict = _set_statuses(gh, head, checks, review, url, failed, config_error)
    if given:
        post_review(gh, pr, head, review_body({"output": given}, checks, person))
    # The plan's boxes show what the review verified. A carried-over review shows what the
    # review of the commit it carries verified.
    ticking = (review or {}).get("criteria") if given else None
    if carried:
        before = state.get("feedback") or {}
        if before.get("head") == reviewed["carried"]:
            ticking = (before.get("review") or {}).get("criteria")
    if ticking and not person and decision.get("issue"):
        try:
            # A writer's tick counts from the start of this head's latest round.
            since = next(
                (c.get("created_at") for c in comments if round_id and c["id"] == round_id),
                None,
            )
            tick_plan(gh, decision["issue"], ticking, since=since)
        except GitHubError as exc:
            print(
                "::warning::The plan's acceptance criteria could not be ticked: "
                f"{autopilot.logged(exc)}"
            )

    row.update(
        head=head,
        checks="not run" if checks is None else ("passed" if checks_ok else "failed"),
        verdict=verdict or "not run",
        tokens=_tokens(agent if action != "review" else None, reviewed),
    )
    # The checks that passed on this head, also when others failed, for the next rounds'
    # NEXKIT_CHECK_VERIFIED_SHA.
    passed = {} if conflicting else passed_checks(checks)
    if passed:
        row["passed"] = passed
    else:
        row.pop("passed", None)
    _show_agents(row, agent if action != "review" else None, reviewed)
    if carried:
        row["carried"] = reviewed["carried"]
    _record(state, decision, row, agent or {}, review, checks)
    state["feedback"] = {"head": head, "checks": recorded(checks), "review": review}
    run_id = os.environ.get("GITHUB_RUN_ID") or ""
    if checks is not None and run_id.isdigit():
        # The run whose `nexkit-checks` artifact holds the failing checks' result files.
        state["feedback"]["run_id"] = int(run_id)
    if checks is not None and not conflicting:
        _record_flaky_tests(gh, cfg, decision, pr, head, checks)

    from .host import Refused, after_round, round_ended, round_published

    # The publish job stored the round's agent and publish results before its checks ran. This
    # call finds them stored and sends nothing, or stores them when that job could not.
    if action in ("implement", "fix"):
        try:
            round_published(gh, cfg, decision, pr, head, agent, agent_ran, conflicting)
        except Refused as error:
            why = autopilot.logged(error)
            print(f"::warning::The state of #{decision['issue']} does not hold the round: {why}")

    if not person and decision.get("issue"):
        _take_changes(gh, cfg, decision["issue"])

    def ended(given, now=None):
        """What the engine answers to this round's checks and a review that is not a
        verdict on a NexKit pull request (`host.round_ended`), with the checks that failed
        the same way before and after a fix round, which the next automatic fix round
        diagnoses first, kept in the state comment. `now` is when a review stopped on a
        transient error."""
        found_end, repeated = round_ended(
            gh,
            cfg,
            decision,
            pr,
            head,
            checks,
            given,
            recheck,
            ran=review_ran,
            now=now,
            write=True,
        )
        state["feedback"] = _with_repeated(state["feedback"], repeated)
        return found_end

    found, refused = {}, None
    if conflicting:
        try:
            outcome, message = _skipped_conflicting(
                gh,
                cfg,
                decision,
                pr,
                head,
                publish["conflicts"],
                row,
                workflow_ref,
                default_branch,
                sends,
            )
        except Refused as error:
            outcome, refused = "needs_human", error
            message = (
                f"`{head[:7]}` conflicts with `{decision['base']}`, so NexKit skipped its "
                "checks and AI review."
            )
    elif review_paused:
        # The review waits for the usage limit's reset, or for a person when NexKit does not
        # run it again (`pause`).
        outcome = "paused"
        row["verdict"] = "paused"
        if resume:
            row["resume"] = resume
        try:
            outcome = ended(("paused", resume and resume["at"]))
        except Refused as error:
            refused = error
    elif person and verdict:
        # A person's pull request: nothing here pushes, starts a fix round or merges.
        outcome = "person_reviewed"
        try:
            outcome = ended(("done", review))
        except Refused as error:
            refused = error
        if checks_ok and verdict == "approve" and not decide:
            message = f"✅ Checks passed and the AI review approved `{head[:7]}`."
        else:
            message = f"Checks or review need attention on `{head[:7]}`."
        message += f" {PERSON_LINE}"
        if decide:
            items = _decide_lines(review, decide)
            message += (
                "\n\nOnly a person decides these checklist items, which the review found not "
                f"met:\n\n{items}"
            )
    elif verdict is None:
        outcome = "review_failed"
        found["error"], message = review_failure(reviewed)
        error = _transient(decision, reviewed, {}, needs, "review")
        again, failed = None, False
        try:
            if error:
                # The engine decides when the review runs again, and when a person does.
                answer = ended(("transient", error), datetime.now(UTC))
                failed = answer == ("failed",)
                if not failed:
                    again = _retry(
                        gh, decision, "review", pr, workflow_ref, default_branch, answer, sends
                    )
            else:
                # A review that failed otherwise waits for a person.
                ended(("failed", found["error"]))
        except Refused as error_:
            refused = error_
        if again:
            outcome, message, fields = _retrying(gh, cfg, decision, reviewed, error, again, message)
            row.update(fields)
            resume = fields.get("resume") or resume
            if resume:
                # The review runs again later; until then it is neither passed nor failed.
                waits = f"Runs again after {shown(resume['at'])} after a transient error"
                gh.set_status(head, "nexkit/review", "pending", status_text(waits), url)
        elif failed:
            outcome, message = "retry_failed", _retried(gh, decision, error, message)
            found.update(error=error, stops=int(decision.get("retry") or 0) + 1)
    else:
        # What follows the checks and the review is the engine's (`host.after_round`).
        wait = _ci_wait(gh, cfg, decision, checks, default_branch)
        label = _held(gh, cfg, decision["issue"])
        seen = {}
        try:
            ends = after_round(
                gh,
                cfg,
                decision,
                pr,
                head,
                checks,
                review,
                recheck,
                wait,
                label,
                seen,
                ran=review_ran,
                write=True,
            )
        except Refused as error:
            ends, refused = "needs_human", error
        state["feedback"] = _with_repeated(state["feedback"], seen.get("repeated"))
        uncarried = ends == "ready" and seen.get("cause") == "requirementsUncarried"
        if ends in ("ready", "merge", "held_merge"):
            outcome = "ready"
            approved = f"the AI review approved `{head[:7]}`"
            if carried:
                approved = f"the AI review's approval carried over to `{head[:7]}`"
            message = (
                f"✅ Checks passed and {approved}. This pull request is ready for a human decision."
            )
        if uncarried:
            # The requirements changed after the review and no round carries the change on, so
            # nothing is left to accept by an approval: the fix round's review judges the
            # checklist items again on its commit.
            found["requirements"] = pr
            message = (
                f"✅ Checks passed and {approved}. The requirements changed since then, and no "
                "round carries the change on yet, so NexKit does not accept this pull request. "
                "Comment `/nexkit fix <the change>` here, or request changes in a review that "
                "says the change, to carry it on. An approval starts nothing until then."
            )
        elif ends == "ready" and (confirm or decide):
            message += _for_person(cfg, review, confirm, decide)
            if decide:
                # A person's approval of this head accepts them (`maintain.merge_approved`).
                row["decide"] = decide
        elif ends == "held_merge":
            outcome, row["held_back"] = autopilot.HELD, "merge"
            message += " " + _held_line(decision["issue"], label, "does not merge it", "merges it")
        elif ends == "merge":
            target = {"pr": pr, "head": head, "issue": decision["issue"], "base": decision["base"]}
            # A required check that failed gets its fix round through this round's state.
            target.update(state=state, state_comment=comment_id, state_read=read, sends=sends)
            # A report that ran again after NexKit's merge went through: the merge is not new.
            target["merged"] = bool(seen.get("merged"))
            outcome, message = merge_pull(
                gh, cfg, target, row, message, workflow_file(workflow_ref), default_branch
            )
            comment_id, state = target["state_comment"], target["state"]
            read = target["state_read"]
            found = target.get("found", {})
        elif ends == "recheck_failed":
            # The fix agent found nothing to change for a cause outside the code, and the
            # checks and the review ran once more: what still fails waits for a person.
            outcome = "recheck_failed"
            message = (
                "Checks or review still fail on the same commit. Comment `/nexkit fix "
                "<instructions>` or `/nexkit review`, push a commit yourself, or close the PR."
            )
        elif ends == "ci_waiting":
            # The checks fail as the default branch does: the bug issue about it fixes that,
            # and a fix round here would only fix it again, or change nothing.
            outcome = autopilot.CI_WAITING
            state["ci_wait"] = row["ci_wait"] = wait
            message = autopilot.ci_wait_message(
                wait,
                [c["name"] for c in checks or [] if isinstance(c, dict) and not c.get("passed")],
            )
        elif ends == "held_fix":
            outcome, row["held_back"] = autopilot.HELD, "fix"
            message = _held_line(
                decision["issue"], label, "starts no automatic fix round", "starts the fix round"
            )
        elif ends == "auto_fix":
            outcome = "auto_fix"
            message = (
                f"Starting automatic fix round {seen['counted']} of "
                f"{cfg['fix']['max_auto_rounds']} for the failing checks and blocking findings."
            )
        elif ends == "carry_on":
            # The engine stored the fix round that carries the change of requirements which came
            # while this round ran. It is a person's round: nothing is counted, and autopilot's
            # sweep starts it with the change as its note (`autopilot._requirements_step`).
            outcome = "carry_on"
            if _changed_during_round(gh, decision, pr):
                message = (
                    "The requirements changed while this round ran, so a fix round that carries "
                    "the change on and revises the plan's criteria starts next."
                )
            else:
                # The change came before this round began, and this round did not carry it.
                message = (
                    "A change of requirements that this round did not carry starts a fix round "
                    "next. That round carries it on and revises the plan's criteria."
                )
        elif ends == "needs_human":
            outcome = "needs_human"
            # A round the engine refused to decide may still have rounds left.
            remain = "" if refused else ", and no automatic fix rounds remain"
            message = (
                f"Checks or review still need attention{remain}. "
                "Comment `/nexkit fix <instructions>`, push a commit yourself, or close the PR."
            )

    cause = str(((agent or {}).get("output") or {}).get("cause") or "").strip()
    if already_done:
        said = str(((agent or {}).get("output") or {}).get("summary") or "").strip()
        intro = "The fix agent changed no files: the branch already does what the change asks."
        message = (
            f"{_said(intro, said)}\n\nNexKit carried the change on and ran the checks and "
            f"the review again on `{head[:7]}`.\n\n{message}"
        )
    if recheck:
        message = (
            "The fix agent changed nothing: the cause lies outside the code. NexKit ran the "
            f"checks and the review again on `{head[:7]}`.\n\n{message}"
        )
    if action == "fix" and cause:
        message = f"{_said('**Cause found by the fix agent:**', cause)}\n\n{message}"
    note = str((agent or {}).get("no_change_note") or "").strip()
    if action == "implement" and note:
        message = f"{_said(NO_CHANGE_NOTE.rstrip(), note)}\n\n{NO_CHANGE_KEPT}\n\n{message}"
    if action == "fix" and agent and agent.get("start_base"):
        files = ", ".join(f"`{name}`" for name in agent.get("conflicts") or [])
        merged = f"Merged `{decision['base']}` (`{agent['start_base'][:7]}`) into the branch"
        if files:
            done = f" and resolved conflicts in {files}."
        elif agent.get("reported_conflict"):
            done = (
                ". Git merged it cleanly, but GitHub reported a conflict, for example over a "
                "file that both sides moved."
            )
        else:
            done = ", which was behind it."
        message = f"{merged}{done}\n\n{message}"
    if publish.get("updated"):
        message = (
            f"Merged `{decision['base']}` (`{publish['updated'][:7]}`) after this round's "
            "commit: its rules want pull requests up to date, so the checks ran on a head that "
            f"contains it.\n\n{message}"
        )
    if checks is not None and skipped_names(skipped):
        lines = [skipped_line(name, since) for name, since in skipped_names(skipped).items()]
        message = "\n".join(lines) + f"\n\n{message}"
    if checks is not None:
        slow = [
            timed_out_line(c.get("name"), c["timed_out_minutes"])
            for c in checks
            if isinstance(c, dict) and not c.get("passed") and c.get("timed_out_minutes")
        ]
        if slow:
            message = "\n".join(slow) + f"\n\n{message}"
    carry_line = _carry_line(decision, decision["base"], carry)
    if carry_line:
        message = f"{carry_line}\n\n{message}"
    if config_error:
        message = f"{config_line(config_error, head)}\n\n{message}"
    if action == "implement" and outcome in IMPLEMENT_LEFT and cfg["conflicts"]["auto_resolve"]:
        message += _conflicts_after(
            gh, cfg, decision, pr, row, workflow_file(workflow_ref), default_branch, sends
        )
    if shortened:
        message = f"{message}\n\n{shortened}"
    row.update(status=run_status(outcome), outcome=outcome)
    failing = [c["name"] for c in checks or [] if not c.get("passed")]
    blocking = [f for f in (review or {}).get("findings") or [] if f.get("severity") == "blocking"]
    found = {"pull": True, "failing": failing, "findings": blocking, **found}
    reason = needs_person(
        outcome,
        cfg,
        resume=resume,
        confirm=confirm,
        decide=decide,
        evidence=decide_evidence(review),
        found=found,
    )
    if outcome == "recheck_failed":
        reason = _with_finding(reason, agent)
    if refused:
        from .host import refused_reason

        reason = refused_reason(refused, pr)
    if reason:
        row["attention"] = reason
    if outcome == "auto_fix":
        # The round this one starts, so a sweep starts it once more when it never runs.
        fix = {"command": "fix", "number": str(pr), "note": "", "auto": "true"}
        row["next"] = fix
        sends.append((fix, dispatches.ROUND))
    progress.save_state(gh, pr, comment_id, state, read)
    progress.save_round(gh, pr, round_id, row, message)
    summary = f"Pull request #{pr}: {message}" if action == "implement" else message
    return {
        "outcome": outcome,
        "pr": pr,
        "head": head,
        "summary": summary,
        "attention": reason,
        "resume_at": resume and resume["at"],
        "agents": row.get("agents"),
    }
