"""Pipeline state lives in GitHub comments written by the repository's GitHub App.

Every run has its own run comment, posted where the run was started: on the issue for
`plan` and `go`, on the pull request for a round. A hidden marker in it holds the run URL,
so `report` edits the comment its run started. The state that later rounds read lives in
one state comment on the pull request, edited in place.
"""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import re

from .protocol.size import LONGEST
from .runlog import NO_DATA, agent_text, stage_agent, tokens_text
from .schema import filled
from .textutil import MARKER_OPENING as MARKER_OPENING
from .textutil import MAX_PARTS, SPLIT_END, SPLIT_START, clip, join_text, split_text
from .textutil import TEXT_LIMIT as TEXT_LIMIT
from .usage import parse_iso

ACTIONS_BOT = "github-actions[bot]"
# Who writes as NexKit: the App that `use_app` names, and only it. A pull request's own CI
# can write as the Actions bot, and NexKit's App starts that CI on code that an agent wrote,
# so what that bot writes proves nothing.
BOT_LOGINS = {ACTIONS_BOT}
PLAN_MARKER = "<!-- nexkit:plan -->"
STATE_PREFIX = "<!-- nexkit:state "
# Each record that ends a comment counts only there: the text before it can quote agent
# output, which can hold text shaped like a record.
STATE_PATTERN = re.compile(r"<!-- nexkit:state ([A-Za-z0-9+/=]+) -->\s*\Z")
RUN_PREFIX = "<!-- nexkit:run "
RUN_PATTERN = re.compile(r"<!-- nexkit:run ([A-Za-z0-9+/=]+) -->\s*\Z")
COMMIT = re.compile(r"[0-9a-f]{40}")
# A plan's profile: a hidden record on the line after the plan marker, where agent text
# cannot be, and lines for people that the agents do not receive. Agent text stands on both
# sides of those lines, so `publish.render_plan` writes none of it that opens a marker.
PROFILE_PREFIX = "<!-- nexkit:profile "
PROFILE_RECORD = re.compile(r"\n<!-- nexkit:profile ([A-Za-z0-9+/=]+) -->")
PROFILE_TEXT = ("<!-- nexkit:profile-text -->", "<!-- /nexkit:profile-text -->")
PROFILE_TEXT_PATTERN = re.compile(
    r"<!-- nexkit:profile-text -->.*?<!-- /nexkit:profile-text -->\n*", re.S
)

# What autopilot reads from a plan: its questions and its split. A hidden record at the
# end of the plan comment, after everything the agent wrote.
PLAN_DATA_PREFIX = "<!-- nexkit:plan-data "
PLAN_DATA = re.compile(r"\n*<!-- nexkit:plan-data ([A-Za-z0-9+/=]+) -->\s*\Z")
# A plan too long for one comment continues in more comments of NexKit's App. Each starts
# with this hidden marker, which names the plan's first comment and its own number, and a
# line for people. The first comment's record says how many comments the plan has, and a
# line says that it continues.
PLAN_PART_PREFIX = "<!-- nexkit:plan-part "
PLAN_PART = re.compile(r"<!-- nexkit:plan-part ([A-Za-z0-9+/=]+) -->\n")
CONTINUES = re.compile(r"\n*\*The plan continues in the next \d+ comments?\.\*\s*\Z")
# A run report too long for one comment continues the same way, in comments of NexKit's App
# that start with this marker, which names the run comment and the part's number. The run
# comment keeps its heading, its status link and its run marker, which ends it, and a line
# says that it continues. The continuations hold no record.
RUN_PART_PREFIX = "<!-- nexkit:run-part "
RUN_PART = re.compile(r"<!-- nexkit:run-part ([A-Za-z0-9+/=]+) -->\n")
RUN_CONTINUES = re.compile(r"\n*\*The run report continues in the next \d+ comments?\.\*\s*\Z")
# The most comments that a run report takes, the run comment included.
RUN_COMMENTS = 20
# The id and link of a run comment as long as they can be, to size a continuation's header.
RUN_PLACEHOLDER = {"id": 10**20 - 1, "html_url": "https://github.com/" + "x" * 281}
# Answers that autopilot gave for the owner. Only where the marker ends NexKit's comment.
ANSWERS_PREFIX = "<!-- nexkit:answers "
ANSWERS = re.compile(r"\n*<!-- nexkit:answers ([A-Za-z0-9+/=]+) -->\s*\Z")
# The App's comment on a part that a revised split rewrote: the writer's change of the parent that
# led to it counts as that writer's change of the part. Only where the marker ends NexKit's comment.
PART_CHANGE_PREFIX = "<!-- nexkit:part-change "
PART_CHANGE = re.compile(r"\n*<!-- nexkit:part-change ([A-Za-z0-9+/=]+) -->\s*\Z")
# What a part change record names a writer by, and the fields of a part that it lists.
PART_CHANGE_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}")
PART_CHANGE_FIELDS = ("title", "text")
# The longest link that a part change record keeps.
PART_CHANGE_LINK = 300
# The most steps that a part change record's chain holds: `autopilot.max_depth` allows at most 10.
PART_CHANGE_CHAIN = 10
# What a link in a chain may not hold, so it cannot end its Markdown link or open a marker.
PART_CHANGE_UNSAFE = re.compile(r"[<>()\[\]]")

RUNNING, SUCCESS, FAILURE, PAUSED = "running", "success", "failure", "paused"
# A paused run whose command another run carries on: resumed, replaced by a later command,
# or continued on the pull request.
CONTINUED = "continued"
RUN_ICONS = {RUNNING: "⏳", SUCCESS: "✅", FAILURE: "❌", PAUSED: "⏸️", CONTINUED: "⏭️"}
# Outcomes of rounds that found nothing to do before any agent ran for the pull request: the
# base branch merges cleanly (`up_to_date`), or the comments that started it ask for no change
# (`no_change_asked`). They say nothing about the pull request, so what looks for the round
# that does skips them.
NOTHING_DONE = frozenset({"up_to_date", "no_change_asked"})
# Outcomes of rounds that published nothing for a reason outside the agent's work, or that
# NexKit stopped in their checks because the base branch moved, or that found nothing to merge
# before any agent ran (`up_to_date`), or whose comments asked for no change
# (`no_change_asked`). They count against neither `fix.max_auto_rounds` nor
# `conflicts.max_rounds`, which the engine counts in the stored `rounds`. `needs_merge`, of
# rounds whose token may not change workflow files, is only in the comments of releases before
# the GitHub App.
UNCOUNTED = {
    "needs_merge",
    "up_to_date",
    "no_change_asked",
    "already_on_base",
    "on_base_failed",
    "superseded",
    "stop_failed",
    "agent_untrusted",
}


RUN_LABELS = {RUNNING: "running", PAUSED: "paused", CONTINUED: "continued"}
# The troubleshooting page, which says how to fix an agent's secrets.
TROUBLESHOOTING = "https://github.com/phuongnse/nexkit/blob/main/docs/troubleshooting.md"
# Where the docs say what a person does at each stop.
NEEDS_A_PERSON = "https://github.com/phuongnse/nexkit/blob/main/docs/needs-a-person.md"
PLAN_STOPS = "https://github.com/phuongnse/nexkit/blob/main/docs/needs-a-person-plans.md"
PROTECTED_ENTRY = f"{PLAN_STOPS}#the-plans-change-is-in-protected-paths"
MAX_QUESTIONS = 10


def use_app(login):
    """Count what the App's bot `login` writes as NexKit's, and nothing else. `None` means
    no App."""
    if login:
        BOT_LOGINS.clear()
        BOT_LOGINS.add(login)


def is_bot(login):
    return login in BOT_LOGINS


def by_bot(comment):
    return is_bot((comment.get("user") or {}).get("login"))


# A task-list box (`[ ]`, `[x]` or `[X]`) right after a list item's bullet or number, at the
# start of any line: the one thing that ticking or clearing a checkbox changes.
CHECKBOX = re.compile(r"(?m)^([ \t]*(?:[-*+]|\d+[.)])[ \t]+)\[[ xX]\](?=[ \t]|$)")


def unticked(text):
    """`text` with every task-list box at the start of a list item cleared and its line endings
    as `\\n`: two revisions of a comment that differ in nothing else have the same `unticked`
    text, and no marker can form or change in what it ignores."""
    return CHECKBOX.sub(r"\1[ ]", text.replace("\r\n", "\n"))


# What formatting adds at the start of a line (heading, quote and list markers, as often as they
# repeat) and the delimiters of an emphasis or code span, which open a word or close it.
LINE_MARKS = re.compile(r"^(?:#{1,6}[ \t]+|>[ \t]*|(?:[-*+]|\d+[.)])[ \t]+(?:\[ \][ \t]+)?)+")
SPAN_OPEN = re.compile(r"(?<![\w*_~`])[*_~`]+(?=[^\s*_~`])")
SPAN_CLOSE = re.compile(r"(?<=[^\s*_~`])[*_~`]+(?![\w*_~`])")


def _plain(text):
    """`text` without what only formats it: task-list boxes, line-start markers, the delimiters
    that open or close an emphasis or code span, and any run of whitespace. A delimiter inside a
    word, as in `max_rounds`, stays."""
    lines = []
    for line in unticked(text).split("\n"):
        line = LINE_MARKS.sub("", line.strip())
        lines.append(SPAN_CLOSE.sub("", SPAN_OPEN.sub("", line)))
    return " ".join(" ".join(lines).split())


def formatting_only(before, after):
    """Whether `after` differs from `before` in nothing but whitespace, Markdown formatting
    or the state of task-list boxes. It is a heuristic: a change that only adds or drops an
    underscore or an asterisk at a word's edge counts as formatting."""
    return _plain(before) == _plain(after)


def record_editors(revisions):
    """The logins of the revisions of a comment that changed it beyond the state of its
    checkboxes, sorted. `revisions` is a list of (login, text or None), oldest first, as
    GitHub's edit history gives them. A revision counts when it is the first, when it has no
    text, when the revision before it has none, or when its text differs from that
    revision's after `unticked`; whoever wrote the one before, so any gap in the history is a
    change. "" stands for someone GitHub cannot name. It knows nothing of the App: see
    `changed_by`."""
    found = set()
    previous = None
    for at, (login, text) in enumerate(revisions):
        if at == 0 or text is None or previous is None or unticked(text) != unticked(previous):
            found.add(login)
        previous = text
    return sorted(found)


def changed_by(comment):
    """The logins of everyone other than NexKit's App who changed `comment`'s text beyond the
    state of its task-list checkboxes, from its `editors` (see `GitHub.comment_editors` and
    `record_editors`); "" stands for someone GitHub cannot name. A comment without `editors`
    was not read with its edit history: nothing is known to have changed it."""
    return sorted({login for login in comment.get("editors") or () if not is_bot(login)})


def bot_record(comment):
    """Whether `comment` counts as NexKit's own record: the App wrote it and no one else
    ever changed it beyond the state of its checkboxes (see `record_editors`), even if the App
    edited it again afterwards. Its markers count only then (see
    docs/security.md#comments-and-markers)."""
    return by_bot(comment) and not changed_by(comment)


def inert_markers(value):
    """`value`, a text or the texts in a dict or list, with nothing that opens a NexKit
    marker: `<!-- nexkit:` shows as `‹!-- nexkit:`, so NexKit never reads it as its own.
    `publish.render_plan` passes a plan's whole output through it, so the plan text the
    agents read, the plan's record and the parts filed from a split show it so too. Only
    marker openings change: a mention escapes more (`autopilot.unmentioned`), since any
    HTML comment there would hide the rest of it."""
    if isinstance(value, dict):
        return {key: inert_markers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [inert_markers(item) for item in value]
    return MARKER_OPENING.sub("‹!--", value) if isinstance(value, str) else value


def plan_part_marker(first_id, part, parts):
    """The hidden marker that starts comment number `part` of the `parts` that a plan has,
    the first comment of which has the id `first_id`."""
    return _encode(PLAN_PART_PREFIX, {"plan": first_id, "part": part, "parts": parts})


def plan_part_body(first, part, parts, chunk):
    """The comment that holds `chunk`, the text of comment number `part` of `parts` of the
    plan whose first comment is `first`."""
    return (
        f"{plan_part_marker(first['id'], part, parts)}\n"
        f"**Plan, part {part} of {parts}.** Continued from [the plan]({first['html_url']}).\n\n"
        f"{chunk}"
    )


def continues_line(more):
    """The line of a plan's first comment that says it continues in `more` comments."""
    return f"*The plan continues in the next {more} comment{'s' if more != 1 else ''}.*"


def _plan_part(comment):
    """(the record of the marker at the start of `comment`, the text after its header) when
    NexKit's App wrote the comment and a plan-part marker starts it, else None. The marker
    counts only at the start: agent text cannot be there."""
    if not by_bot(comment):
        return None
    body = (comment.get("body") or "").replace("\r\n", "\n")
    match = PLAN_PART.match(body)
    if not match:
        return None
    try:
        data = json.loads(base64.b64decode(match.group(1)))
    except ValueError:
        return None
    if not isinstance(data, dict) or type(data.get("part")) is not int:
        return None
    rest = body[match.end() :]
    return data, rest[rest.index("\n\n") + 2 :] if "\n\n" in rest else ""


def joined_plan(comments, first):
    """The plan whose first comment is `first`, in a copy of `first` that holds the whole
    plan: the comments of `comments` that continue it joined in its place, so every reader of
    a plan reads one text. `first` itself when the plan has one comment. None when the
    plan is incomplete: a continuation is missing, or someone other than NexKit's App
    changed one (see `bot_record`), as when someone changed `first`. Line endings count as
    `\\n`: ticking a checkbox can save a comment with `\\r\\n`, which leaves it NexKit's record."""
    body = (first.get("body") or "").replace("\r\n", "\n")
    count = (plan_data(first) or {}).get("comments")
    if type(count) is not int or count < 2:
        return first
    found = {}
    for comment in comments:
        part = _plan_part(comment)
        if not part or part[0].get("plan") != first["id"]:
            continue
        if not bot_record(comment):
            return None
        # A write that was retried can post a part twice: the first copy counts.
        found.setdefault(part[0]["part"], part[1])
    if any(number not in found for number in range(2, count + 1)):
        return None
    record = PLAN_DATA.search(body).group(0).strip()
    head = CONTINUES.sub("", PLAN_DATA.sub("", body))
    text = join_text([head, *(found[number] for number in range(2, count + 1))])
    return {**first, "body": f"{text}\n\n{record}"}


def plan_comments(comments, first):
    """The raw comments of the plan whose first comment is `first`, in order: `first`, then
    its continuations, by the same rules as `joined_plan` (the first copy of each number).
    `[first]` when the plan has one comment, None when a continuation is missing."""
    count = (plan_data(first) or {}).get("comments")
    if type(count) is not int or count < 2:
        return [first]
    found = {}
    for comment in comments:
        part = _plan_part(comment)
        if part and part[0].get("plan") == first["id"]:
            found.setdefault(part[0]["part"], comment)
    if any(number not in found for number in range(2, count + 1)):
        return None
    return [first, *(found[number] for number in range(2, count + 1))]


_CRITERIA_HEADING = "### Acceptance criteria"
_PLAN_CONTINUES = re.compile(r"\*The plan continues in the next \d+ comments?\.\*")
# A line that starts one of these ends the criteria section.
_SECTION_ENDS = ("### ", "<details>", "<!-- nexkit:")


def criteria_boxes(texts):
    """The task-list boxes of a plan's *Acceptance criteria*, in order across the plan's
    comments: a list of (comment index, line index, ticked, text), one for each box line.
    `texts` are the bodies of the plan's comments in order (see `plan_comments`). A line index
    counts the lines of a body split at `\\n`, so `with_ticks` can use it. The section opens at
    its heading and ends at the next heading, `<details>` or marker, but not at the lines
    that only split a plan into comments, so a list that continues in the next comment stays
    one."""
    boxes, inside = [], False
    for at, body in enumerate(texts):
        header = False
        for number, raw in enumerate(body.split("\n")):
            line = raw.rstrip("\r")
            if header:
                # The line for people that follows a plan-part marker, up to a blank line.
                header = line != ""
                continue
            if line.startswith(PLAN_PART_PREFIX):
                header = True
                continue
            if (
                SPLIT_START.fullmatch(line)
                or SPLIT_END.fullmatch(line)
                or _PLAN_CONTINUES.fullmatch(line)
                or line.startswith(PLAN_DATA_PREFIX)
            ):
                continue
            if line == _CRITERIA_HEADING:
                inside = True
            elif not inside:
                continue
            elif line.startswith(_SECTION_ENDS):
                inside = False
            else:
                box = CHECKBOX.match(line)
                if box:
                    boxes.append(
                        (at, number, line[box.end() - 2] in "xX", line[box.end() :].strip())
                    )
    return boxes


def with_ticks(body, ticks):
    """`body` with the box on each line of `ticks`, a dict of line index to the wanted state
    (True ticks it, False clears it). Nothing else changes, not even a `\\r`, so `unticked`
    reads the old and the new text alike."""
    lines = body.split("\n")
    for number, ticked in ticks.items():
        lines[number] = CHECKBOX.sub(r"\1[x]" if ticked else r"\1[ ]", lines[number], count=1)
    return "\n".join(lines)


# The line a revision of a plan's criteria writes under the list, which the next revision replaces.
CRITERIA_REVISED = "*Acceptance criteria revised for "


def revised_criteria(texts, new, line):
    """The plan's comments with the criteria `new`, or None when the plan has no criteria
    boxes: (the new bodies of `texts`, the plan's comments in order; how many criteria it
    (changed, added, dropped)). A criterion that `new` keeps word for word keeps its tick, and
    every other one starts unticked, so the review checks it again. The new list, a blank line
    and `line` stand where the first old box was, and the other old boxes and the line of an
    earlier revision are gone, so a list that spanned comments is in the first one now. A
    changed criterion is a `replace` of the diff of the two lists, matched by their texts."""
    boxes = criteria_boxes(texts)
    if not boxes:
        return None
    old = [box[3] for box in boxes]
    ticks = [False] * len(new)
    changed = added = dropped = 0
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            ticks[j1:j2] = [box[2] for box in boxes[i1:i2]]
            continue
        before, after = i2 - i1, j2 - j1
        changed += min(before, after)
        added += max(after - before, 0)
        dropped += max(before - after, 0)
    first = (boxes[0][0], boxes[0][1])
    gone = {(box[0], box[1]) for box in boxes[1:]}
    bodies = []
    for at, body in enumerate(texts):
        lines = []
        for number, raw in enumerate(body.split("\n")):
            if (at, number) == first:
                end = "\r" if raw.endswith("\r") else ""
                listed = zip(ticks, new, strict=True)
                lines += [f"- [{'x' if ticked else ' '}] {text}{end}" for ticked, text in listed]
                lines += [end, f"{line}{end}"]
            elif raw.startswith(CRITERIA_REVISED):
                # An earlier revision's line goes with the blank line before it.
                if lines and not lines[-1].strip():
                    lines.pop()
            elif (at, number) not in gone:
                lines.append(raw)
        bodies.append("\n".join(lines))
    return bodies, (changed, added, dropped)


def confirmed_criteria(histories, since, writes):
    """Who confirmed each acceptance criterion of a plan, as {criterion index: login}, the
    index counting the boxes across the plan's comments (see `criteria_boxes`).
    `histories` holds one edit history (see `GitHub.comment_revisions`: a list of (login,
    text, edited_at), oldest first, or None) for each comment of the plan, in order. The last
    revision of each is the comment as it is now. `since` is when the head's latest round
    started, an ISO time or None.

    A box counts when it is ticked now and the newest revision that set it, whether by
    adding the box or by changing its state or its text, was made by a login that is not the
    App, that `writes` says may write, at a time after `since`. A box is matched across the
    revisions of its comment by its place there, so a revision that adds or drops a box
    changes every box after it. Nothing is confirmed without a `since` or a time that
    parses, by a comment whose history is missing or has a revision without text, or by
    anyone `writes` refuses. A comment whose current text is unknown leaves the numbering of
    the comments after it unknown, so they confirm nothing either. `writes` is asked only
    for a login that passes the other rules."""
    since_at = parse_iso(since) if since else None
    if since_at is None:
        return {}
    texts = []
    for history in histories:
        if not history or history[-1][1] is None:
            break
        texts.append(history[-1][1])
    counts = [0] * len(texts)
    for box in criteria_boxes(texts):
        counts[box[0]] += 1
    confirmed = {}
    for at, history in enumerate(histories[: len(texts)]):
        if not history or any(text is None for _, text, _ in history):
            continue
        boxes = []
        for _, text, _ in history:
            replaced = [*texts[:at], text, *texts[at + 1 :]]
            boxes.append([(box[2], box[3]) for box in criteria_boxes(replaced) if box[0] == at])
        for place, now in enumerate(boxes[-1]):
            if not now[0]:
                continue
            newest = 0
            for r in range(len(boxes) - 1, 0, -1):
                if place >= len(boxes[r - 1]) or boxes[r - 1][place] != boxes[r][place]:
                    newest = r
                    break
            login, _, edited_at = history[newest]
            when = parse_iso(edited_at)
            if when is None or when <= since_at or is_bot(login) or not writes(login):
                continue
            confirmed[sum(counts[:at]) + place] = login
    return confirmed


def latest_plan(comments):
    """The most recent plan posted by NexKit that is whole, or None. A plan that continues in
    more comments is a copy of its first comment that holds all of its text (`joined_plan`);
    one with a continuation that is missing or that someone else changed is skipped, as one
    whose first comment someone changed is."""
    for comment in reversed(comments):
        if bot_record(comment) and (comment.get("body") or "").startswith(PLAN_MARKER):
            plan = joined_plan(comments, comment)
            if plan:
                return plan
    return None


def _profile_record(comment):
    """The match of the hidden profile record on the line after the plan marker, or None."""
    body = comment["body"]
    return PROFILE_RECORD.match(body, len(PLAN_MARKER)) if body.startswith(PLAN_MARKER) else None


def plan_text(comment):
    """The plan for the agents: without the profile, which is for people, and without the
    record for autopilot."""
    record = _profile_record(comment)
    body = comment["body"][record.end() if record else len(PLAN_MARKER) :]
    return PLAN_DATA.sub("", PROFILE_TEXT_PATTERN.sub("", body)).strip()


def passed_lines(passed):
    """Lines that link the newer runs that passed on the default branch since the CI runs
    an issue names, from the agent result's `passed_since`."""
    lines = []
    for run in passed or []:
        name = f"run {run['id']} of `{run['workflow']}`"
        link = f"[{name}]({run['url']})" if run.get("url") else name
        commit = f" at {run['sha'][:7]}" if run.get("sha") else ""
        lines.append(f"Passed on `{run['branch']}` since: {link}{commit}.")
    return lines


def plan_data_record(output, passed=(), comments=1):
    """The hidden record at the end of a plan comment: its questions, whether it is too
    large and its split, the protected paths its change needs, and its finding when no
    change is needed, and how many comments the plan has when it has more than one."""
    return _encode(PLAN_DATA_PREFIX, plan_record(output, passed, comments))


def protected_of(record):
    """What a result, a plan record or a run marker says only a person changes: `protected`,
    or the `protected_paths` of the results and comments of an earlier NexKit."""
    record = record or {}
    found = record.get("protected") if "protected" in record else record.get("protected_paths")
    return list(found or [])


def plan_record(output, passed=(), comments=1):
    """What the record of a plan comment holds of the plan `output` (`plan_data_record`). Each
    entry of a split keeps `part` and `changed` of the plan's entry when it names an existing
    part (`part_number`), so that a new plan's revision of a split reaches the engine."""
    data = {
        "questions": stored_questions(output.get("questions")),
        "too_large": bool(output.get("too_large")),
    }
    if comments > 1:
        data["comments"] = comments
    protected = [(p or "").strip() for p in protected_of(output)][:20]
    if protected:
        data["protected_paths"] = protected
    if needed := prerequisite_numbers(output):
        data["prerequisites"] = needed
    finding = filled(output.get("no_change"))
    if finding:
        lines = passed_lines(passed)
        data["no_change"] = "\n\n".join([finding, *(["\n".join(lines)] if lines else [])])
    if data["too_large"]:
        split = output.get("split") or []
        # Every part the plan lists, or none when there are more than autopilot files:
        # `parts` says how many it lists, so a split is never filed cut.
        data["parts"] = len(split)
        data["split"] = [
            {
                "title": clip(item.get("title"), 256),
                "body": (item.get("body") or "").strip(),
                "depends_on": depends_on(item, number),
                **_kept_part(item),
                **({"prerequisites": needed} if (needed := prerequisite_numbers(item)) else {}),
            }
            for number, item in enumerate(split if len(split) <= MAX_PARTS else [], 1)
        ]
    return data


def part_number(value):
    """`value` when it names an existing part of a split: an int above 0 and not a bool.
    Otherwise None."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _kept_part(item):
    """What the record adds to the entry of a plan's split `item` when it names an existing part
    (`part`): that part's number, and `"changed": true` when the plan rewrites it."""
    kept = part_number(item.get("part"))
    if kept is None:
        return {}
    return {"part": kept, **({"changed": True} if item.get("changed") is True else {})}


# The plan comment's *Suggested split*, up to the implementation notes or the record: a
# part's body can hold headings and rules of its own. A numbered part: `3. **Title**`.
SPLIT_SECTION = re.compile(
    r"^### Suggested split\n\n(.*?)(?=^<details><summary>Implementation notes|<!-- nexkit:|\Z)",
    re.M | re.S,
)
SPLIT_ITEM = re.compile(r"^(\d+)\. \*\*", re.M)


def planned_parts(comment, data):
    """How many parts the plan comment `comment`, with its record `data`, lists, or 0 when
    it does not split the issue. A record from before NexKit kept the count held at most
    ten parts, so for one that holds ten the comment's own *Suggested split* counts."""
    if not (data or {}).get("too_large"):
        return 0
    split = data.get("split") or []
    if "parts" in data:
        return data["parts"]
    if len(split) < MAX_PARTS:
        return len(split)
    section = SPLIT_SECTION.search(comment.get("body") or "")
    numbers = [int(n) for n in SPLIT_ITEM.findall(section.group(1))] if section else []
    count = 0
    while count + 1 in numbers:
        count += 1
    return max(count, len(split))


def depends_on(part, number):
    """The earlier parts that part `number` of a split needs, as the agent named them.
    Only earlier parts count, so the parts never wait for each other in a cycle."""
    found = part.get("depends_on") or []
    found = found if isinstance(found, list) else []
    valid = {d for d in found if isinstance(d, int) and not isinstance(d, bool) and 0 < d < number}
    return sorted(valid)


def prerequisite_numbers(item):
    """The issue numbers that the plan, or the plan's split `item`, names as `prerequisites`: ints
    above 0 and not bools, each once, in order, at most 10. The agent's numbers are only checked
    as numbers here; `autopilot.prerequisites` checks them against GitHub."""
    found = item.get("prerequisites")
    if not isinstance(found, list):
        return []
    numbers = []
    for value in found:
        if part_number(value) is not None and value not in numbers:
            numbers.append(value)
    return numbers[:10]


def plan_data(comment):
    """The record of a plan comment, or None for a plan from before it was kept."""
    match = PLAN_DATA.search(comment.get("body") or "") if bot_record(comment) else None
    if not match:
        return None
    try:
        data = json.loads(base64.b64decode(match.group(1)))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def options_of(item):
    return [str(o).strip() for o in item.get("options") or [] if str(o).strip()]


def recommended_option(item):
    """The text of a question's recommended option, or "". Agents name it by its number,
    from 1, with 0 for none; records keep its text."""
    options, chosen = options_of(item), item.get("recommended")
    if isinstance(chosen, int) and not isinstance(chosen, bool):
        return options[chosen - 1] if 0 < chosen <= len(options) else ""
    chosen = str(chosen or "").strip()
    return chosen if chosen in options else ""


def closing_option(item):
    """The text of a question's option that only closes the issue, with no change, or "".
    Agents name it by its number in `closes`, from 1, with 0 for none; records keep its
    text in `closing`, and from before 6.4 only `closes: True` when it was recommended."""
    if isinstance(item.get("closing"), str):
        return item["closing"] if item["closing"] in options_of(item) else ""
    closes = item.get("closes")
    if closes is True:
        # A record; an agent's `true` is no number.
        return recommended_option(item) if isinstance(item.get("recommended"), str) else ""
    options = options_of(item)
    number = isinstance(closes, int) and not isinstance(closes, bool)
    return options[closes - 1] if number and 0 < closes <= len(options) else ""


def closes_issue(item):
    """Whether a question's recommended option is the one that only closes the issue."""
    recommended = recommended_option(item)
    return bool(recommended) and closing_option(item) == recommended


def replanning_options(item):
    """The texts of a question's options that change the issue's scope, such as splitting
    it, doing other work first or widening it, which a new plan carries out rather than
    the same round again. Agents name them by their numbers in `replans`, from 1; records
    keep their texts in `replanning`."""
    options = options_of(item)
    if isinstance(item.get("replanning"), list):
        return [o for o in options if o in item["replanning"]]
    found = item.get("replans")
    numbers = found if isinstance(found, list) else []
    valid = {n for n in numbers if isinstance(n, int) and not isinstance(n, bool)}
    closing = closing_option(item)
    return [o for n, o in enumerate(options, 1) if n in valid and o != closing]


def replans_issue(item):
    """Whether a question's recommended option is one that only a new plan carries out."""
    recommended = recommended_option(item)
    return bool(recommended) and recommended in replanning_options(item)


def waiting_options(item):
    """[{option, issue}] for a question's options that wait for an open issue: the option's
    text and the number of the issue that holds the work. Agents name them in `waits_for` by
    the option's number, from 1, and the issue's number; records keep the option's text in
    `waiting`. Never the option that only closes the issue or one that a new plan carries
    out, and one entry for each option: each option means one thing."""
    options = options_of(item)
    found = []
    if isinstance(item.get("waiting"), list):
        for entry in item["waiting"]:
            if isinstance(entry, dict) and entry.get("option") in options:
                found.append((entry["option"], entry.get("issue")))
    else:
        entries = item.get("waits_for")
        for entry in entries if isinstance(entries, list) else []:
            number = entry.get("option") if isinstance(entry, dict) else None
            valid = isinstance(number, int) and not isinstance(number, bool)
            if valid and 0 < number <= len(options):
                found.append((options[number - 1], entry.get("issue")))
    skipped = {closing_option(item), *replanning_options(item)}
    kept = {}
    for option, issue in found:
        valid = isinstance(issue, int) and not isinstance(issue, bool) and issue > 0
        if valid and option not in skipped and option not in kept:
            kept[option] = issue
    return [{"option": option, "issue": issue} for option, issue in kept.items()]


def questions(items):
    """Questions as {question, options, recommended}, with the recommended option's text
    or "", `closing` with the text of the option that only closes the issue, if any, and
    `closes` when that option is the recommended one; `replanning` with the texts of the
    options that only a new plan carries out, if any, and `replans` when the recommended
    one is among them; `waiting` with the text of each option that waits for an open issue
    and that issue's number, if any. Plans from before 4.1 hold plain strings, without options.
    Every text stays whole: comments show them so. Records keep `stored_questions`."""
    found = []
    for item in items or []:
        if isinstance(item, str):
            item = {"question": item}
        if not isinstance(item, dict) or not str(item.get("question") or "").strip():
            continue
        options = options_of(item)[:6]
        recommended = recommended_option(item)
        closing = closing_option(item)
        replanning = replanning_options(item)
        waiting = waiting_options(item)
        found.append(
            {
                "question": str(item["question"]).strip(),
                "options": options,
                "recommended": recommended,
                **({"closing": closing} if closing else {}),
                **({"closes": True} if closes_issue(item) else {}),
                **({"replanning": replanning} if replanning else {}),
                **({"replans": True} if replans_issue(item) else {}),
                **({"waiting": waiting} if waiting else {}),
            }
        )
    return found[:MAX_QUESTIONS]


def stored_questions(items):
    """`questions(items)` as NexKit stores them in a plan record or a run marker: each text
    cut to the protocol's bound (`protocol/size.py` LONGEST). Comments show `questions(items)`
    whole."""

    def cut(text):
        return clip(text, LONGEST["option"])

    return [
        {
            **item,
            "question": clip(item["question"], LONGEST["question"]),
            "options": [cut(o) for o in item["options"]],
            "recommended": cut(item["recommended"]) if item["recommended"] else "",
            **({"closing": cut(item["closing"])} if "closing" in item else {}),
            **(
                {"replanning": [cut(o) for o in item["replanning"]]} if "replanning" in item else {}
            ),
            **(
                {"waiting": [{**w, "option": cut(w["option"])} for w in item["waiting"]]}
                if "waiting" in item
                else {}
            ),
        }
        for item in questions(items)
    ]


# How comments mark the option that only closes the issue, which NexKit carries out.
CLOSING_MARK = " (NexKit closes the issue as not planned)"
# How comments mark an option that changes the issue's scope, which a new plan carries out.
REPLAN_MARK = " (needs a new plan: answer with `/nexkit plan` on the issue)"
# How comments mark an option that waits for an open issue to close.
WAITS_MARK = " (waits for #{} to close)"


def option_marks(item, option):
    """The marks after an option of a question: recommended, the one that closes, those that
    need a new plan, and those that wait for an open issue, with its number."""
    marks = " (recommended)" if option == item.get("recommended") else ""
    marks += CLOSING_MARK if option == item.get("closing") else ""
    marks += REPLAN_MARK if option in (item.get("replanning") or []) else ""
    for waiting in item.get("waiting") or []:
        if isinstance(waiting, dict) and waiting.get("option") == option:
            issue = waiting.get("issue")
            if isinstance(issue, int) and not isinstance(issue, bool):
                marks += WAITS_MARK.format(int(issue))
    return marks


# What an answer may differ by from the option it picks: case, runs of whitespace, quotes
# or backticks around it, and punctuation at its end.
_ANSWER_EDGES = " \t\n\"'`*.!"


def _plain_answer(text):
    return " ".join(str(text or "").split()).strip(_ANSWER_EDGES).casefold()


def _picked_option(text, items, eligible):
    """The option that a person's answer `text` picks among the questions `items`, of those that
    `eligible(item)` lists for a question: its text as it is, give or take case, whitespace,
    quotes and final punctuation, or its number ("2", "option 2") when NexKit asked one question
    only. Otherwise None: anything more or else is a note for the next round. Returns
    (item, option)."""
    asked = questions(items)
    found = [(item, option) for item in asked for option in eligible(item)]
    answer = _plain_answer(text)
    if not answer:
        return None
    for item, option in found:
        if answer == _plain_answer(option):
            return item, option
    number = re.fullmatch(r"(?:option\s*)?#?(\d+)", answer)
    if number and len(asked) == 1:
        for item, option in found:
            if options_of(item).index(option) + 1 == int(number.group(1)):
                return item, option
    return None


def closing_answer(text, items):
    """The option that only closes the issue, among those of the questions `items`, that a
    person's answer `text` picks (`_picked_option`); otherwise None."""
    picked = _picked_option(text, items, lambda item: [o for o in [closing_option(item)] if o])
    return picked[1] if picked else None


def waiting_answer(text, items):
    """(option, issue) of the option that waits for an open issue, among those of the questions
    `items`, that a person's answer `text` picks (`_picked_option`); otherwise None."""

    def eligible(item):
        return [waiting["option"] for waiting in waiting_options(item)]

    picked = _picked_option(text, items, eligible)
    if not picked:
        return None
    item, option = picked
    issue = next(w["issue"] for w in waiting_options(item) if w["option"] == option)
    return option, issue


def asked_last(comments):
    """(link, questions) of what NexKit asked last on an issue: the questions of its latest
    run when that is a `/nexkit go` that stopped as blocked, or of the latest plan when its
    latest run posted one; otherwise None."""
    runs = [(comment, run) for comment, run in run_comments(comments) if "command" in run]
    if not runs:
        return None
    _, run = runs[-1]
    if run.get("command") == "go" and run.get("outcome") == "agent_blocked":
        return (run.get("url") or "", run.get("questions") or [])
    plan = latest_plan(comments) if run.get("command") == "plan" else None
    data = plan_data(plan) if plan else None
    if run.get("outcome") == "planned" and data:
        return (plan.get("html_url") or "", data.get("questions") or [])
    return None


def conflict_names(item):
    """An open conflict of a fix round with `location` and `this_change`, when it has
    `file` and `pr_change` instead, which the result files of an earlier NexKit hold. Any
    other value comes back as it is."""
    if not isinstance(item, dict):
        return item
    renamed = {"file": "location", "pr_change": "this_change"}
    return {
        renamed.get(key, key): value
        for key, value in item.items()
        if key not in renamed or renamed[key] not in item
    }


def round_questions(agent):
    """Every question of a blocked implement or fix round, for the run's marker: the
    decisions, then the conflicts, each with the file it is about."""
    if not agent or agent.get("status") != "blocked":
        return []
    output = agent.get("output") or {}
    conflicts = [
        {**item, "question": f"`{item.get('location') or ''}`: {item.get('question') or ''}"}
        for item in map(conflict_names, output.get("open_conflicts") or [])
        if isinstance(item, dict)
    ]
    return questions([*(output.get("questions") or []), *conflicts])


def answers_marker(record):
    return _encode(ANSWERS_PREFIX, record)


def answers_text(comment):
    """The text of an autopilot answers comment, without its marker, or None for any other
    comment."""
    body = comment.get("body") or ""
    if not bot_record(comment) or not ANSWERS.search(body):
        return None
    return ANSWERS.sub("", body).strip()


def answers_record(comment):
    """The record of an autopilot answers comment, such as {answers, replan}, or None for
    any other comment."""
    match = ANSWERS.search(comment.get("body") or "") if bot_record(comment) else None
    if not match:
        return None
    try:
        data = json.loads(base64.b64decode(match.group(1)))
    except ValueError:
        return None
    return data if isinstance(data, dict) else {}


def _link_fits(link):
    """Whether `link` is "" or a link that has no whitespace, at most `PART_CHANGE_LINK` long."""
    if not isinstance(link, str) or len(link) > PART_CHANGE_LINK or re.search(r"\s", link):
        return False
    return not link or link.startswith(("https://", "http://"))


def _positive(number):
    return isinstance(number, int) and not isinstance(number, bool) and number > 0


def _chain_fits(chain, parent):
    """Whether `chain` is the steps above a part change's parent: a non-empty list of at most
    `PART_CHANGE_CHAIN` {issue, link} pairs, each of an issue that is no other step and not the
    parent, with a link that fits and holds none of `<>()[]`."""
    if not isinstance(chain, list) or not chain or len(chain) > PART_CHANGE_CHAIN:
        return False
    issues = []
    for step in chain:
        if not isinstance(step, dict) or set(step) != {"issue", "link"}:
            return False
        if not _positive(step["issue"]) or not _link_fits(step["link"]):
            return False
        if PART_CHANGE_UNSAFE.search(step["link"]):
            return False
        issues.append(step["issue"])
    return len(set(issues)) == len(issues) and parent not in issues


def _part_change_fits(data):
    """Whether `data` is a part change record: a positive parent number, a writer's login, a link
    that has no whitespace or "", a non-empty list of the fields that changed, each once, and
    optionally a chain of the changes above the parent (`_chain_fits`)."""
    if not isinstance(data, dict) or not {"parent", "writer", "cause", "what"} <= set(data):
        return False
    if set(data) - {"parent", "writer", "cause", "what", "chain"}:
        return False
    parent, writer, cause, what = (data[key] for key in ("parent", "writer", "cause", "what"))
    if not _positive(parent):
        return False
    if not isinstance(writer, str) or not PART_CHANGE_LOGIN.fullmatch(writer):
        return False
    if not _link_fits(cause):
        return False
    if "chain" in data and not _chain_fits(data["chain"], parent):
        return False
    if not isinstance(what, list) or not what or len(set(what)) != len(what):
        return False
    return all(name in PART_CHANGE_FIELDS for name in what)


def part_change_marker(record):
    """The hidden line that ends the App's comment on a part that a revised split rewrote, or None
    when `record` is not a part change record. `record` is {parent, writer, cause, what}: the
    parent's number, the login of the writer whose change led to the revision, the link to that
    change or "", and the fields that changed (`PART_CHANGE_FIELDS`). Below the first level it
    also holds `chain`, the changes above the parent, top first, as {issue, link} pairs, at most
    `PART_CHANGE_CHAIN`. It holds no other text, so no text from outside or from an agent opens
    a marker through it."""
    return _encode(PART_CHANGE_PREFIX, record) if _part_change_fits(record) else None


def part_change_record(comment):
    """The record of a part change comment (`part_change_marker`) as {parent, writer, cause,
    what[, chain]}, or None for any other comment, one that someone else changed, one that the App
    did not write, and one whose record holds anything but numbers, a login, links and field
    names."""
    match = PART_CHANGE.search(comment.get("body") or "") if bot_record(comment) else None
    if not match:
        return None
    try:
        data = json.loads(base64.b64decode(match.group(1)))
    except ValueError:
        return None
    return data if _part_change_fits(data) else None


def profile_record(record):
    """The hidden line after a plan's marker. `record` holds `profile` and `chosen_by`."""
    return _encode(PROFILE_PREFIX, record)


def profile_text(text):
    """The profile lines of a plan comment, marked so the agents do not receive them. They
    hold agent text, the triage's reason or error, so none of it opens a marker."""
    return f"{PROFILE_TEXT[0]}\n\n{inert_markers(text.strip())}\n\n{PROFILE_TEXT[1]}"


def plan_profile(comment):
    """The profile record of a plan comment, or None for a plan without profiles."""
    match = _profile_record(comment)
    if not match:
        return None
    try:
        record = json.loads(base64.b64decode(match.group(1)))
    except ValueError:
        return None
    return record if isinstance(record, dict) and isinstance(record.get("profile"), str) else None


def _marked(comments, pattern):
    """(comment_id, data) for each bot comment with the marker, newest first."""
    for comment in reversed(comments):
        if not bot_record(comment):
            continue
        match = pattern.search(comment.get("body", ""))
        if match:
            yield comment["id"], json.loads(base64.b64decode(match.group(1)))


def _find(comments, pattern):
    return next(_marked(comments, pattern), (None, None))


def _encode(prefix, data):
    return f"{prefix}{base64.b64encode(json.dumps(data, sort_keys=True).encode()).decode()} -->"


def run_link(run):
    """`⏳ [running](url)`, `✅ [run log](url)`, `❌ [run log](url)`, `⏸️ [paused](url)` or
    `⏭️ [continued](url)`."""
    icon = RUN_ICONS.get(run["status"], "❔")
    label = RUN_LABELS.get(run["status"], "run log")
    return f"{icon} [{label}]({run['url']})" if run.get("url") else f"{icon} {label}"


# -- run comments -------------------------------------------------------------------


def find_run(comments, url):
    """Return (comment_id, run) for the run comment of the workflow run at `url`."""
    if url:
        for comment_id, run in _marked(comments, RUN_PATTERN):
            if run.get("url") == url:
                return comment_id, run
    return None, None


def run_comments(comments):
    """(comment, run) for each NexKit run comment, oldest first."""
    for comment in comments:
        if bot_record(comment):
            match = RUN_PATTERN.search(comment.get("body", ""))
            if match:
                yield comment, json.loads(base64.b64decode(match.group(1)))


def run_part_marker(first_id, part, unused=False):
    """The hidden marker that starts comment number `part` of a run report, the run comment
    of which has the id `first_id`. `unused` says that the report no longer needs the part."""
    data = {"run": first_id, "part": part, **({"unused": True} if unused else {})}
    return _encode(RUN_PART_PREFIX, data)


def run_part_body(first, part, parts, chunk):
    """The comment that holds `chunk`, the text of comment number `part` of the `parts` that
    the report of the run comment `first` has."""
    return (
        f"{run_part_marker(first['id'], part)}\n"
        f"**Run report, part {part} of {parts}.** Continued from "
        f"[the run comment]({first['html_url']}).\n\n{chunk}"
    )


def unused_run_part_body(first, part):
    """The comment for part number `part` of the report of `first` when the report no longer
    needs it: kept for a later, longer report to reuse."""
    return (
        f"{run_part_marker(first['id'], part, unused=True)}\n"
        f"*This part of the [run report]({first['html_url']}) is no longer used.*"
    )


def run_continues(more):
    """The line of a run comment that says its report continues in `more` comments."""
    return f"*The run report continues in the next {more} comment{'s' if more != 1 else ''}.*"


def _run_part(comment):
    """(the record of the marker at the start of `comment`, the text after its header) when
    NexKit's App wrote the comment and a run-part marker starts it, else None. The marker
    counts only at the start: agent text cannot be there."""
    if not by_bot(comment):
        return None
    body = (comment.get("body") or "").replace("\r\n", "\n")
    match = RUN_PART.match(body)
    if not match:
        return None
    try:
        data = json.loads(base64.b64decode(match.group(1)))
    except ValueError:
        return None
    if not isinstance(data, dict) or type(data.get("part")) is not int:
        return None
    rest = body[match.end() :]
    return data, rest[rest.index("\n\n") + 2 :] if "\n\n" in rest else ""


def run_parts(comments, first_id):
    """{part number: comment} for the continuations of the run comment with the id
    `first_id`: those that pass `bot_record` and whose marker names it, the first copy of
    each number, since a write that was retried can post one twice. A part that someone else
    changed is not among them."""
    found = {}
    for comment in comments:
        part = _run_part(comment)
        if part and part[0].get("run") == first_id and part[0]["part"] >= 2:
            if bot_record(comment):
                found.setdefault(part[0]["part"], comment)
    return found


def run_comment_bodies(body):
    """(the run comment's body, the texts of the comments that continue it): `body`, a run
    comment, as it is when it fits `TEXT_LIMIT`, else its start, a line that says it
    continues and its run marker, with the rest of its text in as few comments as it takes
    and none of it cut. A report whose status link and heading leave no room, or that would
    take more than `RUN_COMMENTS`, stays as it is. The text is made marker-safe first: a
    part can end with it, and agent text must not pass for a record there."""
    match = RUN_PATTERN.search(body)
    if len(body) <= TEXT_LIMIT or not match:
        return body, []
    marker = match.group(0).strip()
    link = run_link(json.loads(base64.b64decode(match.group(1))))
    content = inert_markers(body[: match.start()].rstrip())
    at = content.find(link)
    needs = max(at + len(link), 1_000) if at >= 0 else 1_000
    count = max(2, -(-len(content) // TEXT_LIMIT))
    while count <= RUN_COMMENTS:
        end = f"\n\n{run_continues(count - 1)}\n\n{marker}"
        room = TEXT_LIMIT - len(end)
        if room < needs:
            break
        later = TEXT_LIMIT - len(run_part_body(RUN_PLACEHOLDER, count, count, ""))
        chunks = split_text(content, later, room)
        if len(chunks) == count:
            return chunks[0] + end, chunks[1:]
        count = max(count + 1, len(chunks))
    return body, []


def run_body(comments, comment):
    """The whole report of the run comment `comment` as one body: its own body when no part
    of `comments` continues it, else its start without the line that says it continues, then
    each part's text in order, and its run marker. A part that is missing, or that someone
    else changed, shows as a line that says so."""
    parts = {
        number: part
        for number, found in run_parts(comments, comment["id"]).items()
        if not (part := _run_part(found))[0].get("unused")
    }
    if not parts:
        return comment["body"]
    body = (comment.get("body") or "").replace("\r\n", "\n")
    match = RUN_PATTERN.search(body)
    head = RUN_CONTINUES.sub("", RUN_PATTERN.sub("", body))
    missing = "*NexKit could not read part {} of this report.*"
    texts = [parts[n][1] if n in parts else missing.format(n) for n in range(2, max(parts) + 1)]
    text = join_text([head, *texts])
    return f"{text}\n\n{match.group(0).strip()}" if match else text


def run_action(run):
    """A round's action, such as `fix` or `review`: its `action`, or the first word of its
    `trigger` in a marker from before NexKit kept the action."""
    action = run.get("action")
    if isinstance(action, str) and action:
        return action
    return str(run.get("trigger") or "").split(" (", 1)[0].strip()


def run_kinds(run):
    """A round's kinds, such as {"auto", "conflicts"}: its `kinds`, or the labels of its
    `trigger`, such as `fix (auto, conflicts)`, in a marker from before NexKit kept them."""
    kinds = run.get("kinds")
    if isinstance(kinds, list):
        return {kind for kind in kinds if isinstance(kind, str)}
    labels = re.search(r"\((.*)\)", str(run.get("trigger") or ""))
    return {kind.strip() for kind in labels.group(1).split(",")} if labels else set()


# The outcome of a round NexKit stopped in its checks or review because the base branch moved
# (`maintain.stop_superseded`).
SUPERSEDED = "superseded"


def counted_fix(run):
    """Whether `run` is an automatic fix round that counts toward `fix.max_auto_rounds`: a
    conflict round, and a retried or resumed one, counts toward no automatic fix round."""
    return (
        run_action(run) == "fix"
        and "auto" in run_kinds(run)
        and not (run.get("conflicts") or run.get("retry") or run.get("resumed"))
    )


# Every top-level field a run comment's marker can hold. The tests' `FakeGitHub` checks each run
# marker it stores against this set, and docs/state.md lists the same fields in a table.
RUN_FIELDS = frozenset(
    {
        "round",
        "url",
        "command",
        "trigger",
        "action",
        "kinds",
        "why",
        "conflicts",
        "resumed",
        "retry",
        "base_sha",
        "setup",
        "status",
        "outcome",
        "head",
        "checks",
        "verdict",
        "tokens",
        "agents",
        "attention",
        "resume",
        "passed",
        "carried",
        "up_to_date",
        "on_base",
        "decided_by",
        "changed",
        "autopilot",
        "after_merge",
        "waiting_since",
        "refused_clean",
        "ci_wait",
        "next",
        "held_back",
        "decide",
        "limited",
        "conflicts_started",
        "conflicts_resent",
        "updated_branch",
        "setup_updated",
        "setup_failure",
        "transient_error",
        "unrun",
        "timed_out",
        "questions",
        "protected_paths",
        "no_change",
    }
)


def run_marker(run):
    return _encode(RUN_PREFIX, run)


def with_run(body, run, line=""):
    """A run comment's `body` with its marker replaced by `run`'s and `line` added to its
    text, for a change after the run ended. The status line follows `run`'s status."""
    match = RUN_PATTERN.search(body)
    text = RUN_PATTERN.sub("", body).rstrip()
    if match:
        old = json.loads(base64.b64decode(match.group(1)))
        text = text.replace(run_link(old), run_link(run), 1)
    if line:
        text += f"\n\n{line}"
    return f"{text}\n\n{run_marker(run)}"


# What a round's marker records of the checks that passed (`passed`): at most this many
# checks, and for each check the latest commits of at most this many of its commands.
MAX_PASSED = 50
MAX_COMMANDS = 3
FINGERPRINT = re.compile(r"[0-9a-f]{16}")


def check_fingerprint(command, shard=None):
    """A check's command as a round's marker records it, so a check whose command changed
    gets no commit from rounds that ran another one. A shard's (`k/N`) counts too, so a
    shard gets no commit from rounds that split the check into another number of shards."""
    text = str(command) if not shard else f"{command}\nNEXKIT_SHARD={shard}"
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def passed_checks(results):
    """{check name: its command's fingerprint} for each check of `results`, the checks
    of one round on its head, that passed: what the round's marker records as `passed`."""
    found = {}
    for result in results or []:
        if not isinstance(result, dict) or result.get("passed") is not True:
            continue
        name, command = result.get("name"), result.get("run")
        if isinstance(name, str) and 0 < len(name) <= 100 and isinstance(command, str):
            found[name] = check_fingerprint(command, result.get("shard"))
    return dict(list(found.items())[:MAX_PASSED])


def setup_fingerprint(commands):
    """A round's `setup` commands as its marker records them, so a check skipped on its
    paths (`unaffected_by`) compares only with rounds whose setup was the same."""
    return check_fingerprint(json.dumps(list(commands)))


def check_heads(comments, setup=None):
    """For each check, the head of the latest round on which it passed, for each command
    it ran with: {name: {fingerprint: head}}, from NexKit's own round comments, for
    NEXKIT_CHECK_VERIFIED_SHA. Rounds stopped as `superseded` count, and so do rounds
    whose other checks failed. With `setup`, from `setup_fingerprint`, only rounds that
    ran that setup count."""
    rounds = [
        run
        for _, run in _marked(comments, RUN_PATTERN)
        if isinstance(run.get("round"), int)
        and COMMIT.fullmatch(str(run.get("head") or ""))
        and isinstance(run.get("passed"), dict)
        and (setup is None or run.get("setup") == setup)
    ]
    found = {}
    for run in sorted(rounds, key=lambda run: run["round"]):
        for name, fingerprint in run["passed"].items():
            if not (isinstance(name, str) and FINGERPRINT.fullmatch(str(fingerprint))):
                continue
            heads = found.setdefault(name, {})
            # Newest last, so the oldest command goes first.
            heads.pop(fingerprint, None)
            heads[fingerprint] = run["head"]
            while len(heads) > MAX_COMMANDS:
                heads.pop(next(iter(heads)))
    return dict(list(found.items())[-MAX_PASSED:])


def verified_head(comments):
    """The head of the latest round whose checks all passed, from NexKit's own round
    comments on the pull request, or None."""
    passed = [
        run
        for _, run in _marked(comments, RUN_PATTERN)
        if run.get("round")
        and run.get("checks") == "passed"
        and COMMIT.fullmatch(str(run.get("head") or ""))
    ]
    return max(passed, key=lambda run: run["round"])["head"] if passed else None


def results_run(comments):
    """The id of the run whose checks the state comment last recorded, when one of those
    checks failed and kept result files in that run's `nexkit-checks` artifact, or None."""
    _, state = read_state(comments)
    feedback = (state or {}).get("feedback") or {}
    run_id = feedback.get("run_id")
    if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id <= 0:
        return None
    kept = [
        check
        for check in feedback.get("checks") or []
        if not check.get("passed") and check.get("results")
    ]
    return run_id if kept else None


def repeated_failures(comments):
    """The checks that failed the same way before and after the last fix round, as the
    state comment recorded them: the next automatic fix round diagnoses them first."""
    _, state = read_state(comments)
    repeated = ((state or {}).get("feedback") or {}).get("repeated")
    if not isinstance(repeated, list):
        return []
    return [name for name in repeated if isinstance(name, str)][:MAX_QUESTIONS]


def next_round(comments):
    """The number for a new pull request round, counting rounds of v1.1.0 state comments."""
    numbers = [run.get("round") or 0 for _, run in _marked(comments, RUN_PATTERN)]
    for _, state in _marked(comments, STATE_PATTERN):
        numbers += [row.get("round") or 0 for row in state.get("rounds") or []]
    return max(numbers, default=0) + 1


def _cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def _known(value):
    # Earlier rounds stored `-` for a value that was not known yet.
    return NO_DATA if value in (None, "", "-") else value


def why_line(run):
    """`**Why:** …`, the line that says why the run started, or None for a run that has no
    reason (an older NexKit wrote none). The reason is one line with nothing that opens a
    marker, even if the marker was edited."""
    why = " ".join(str(run.get("why") or "").split())
    return f"**Why:** {inert_markers(why)}" if why else None


def change_line(run):
    """`**Change:** …`, the line that says a change to the issue waits for the round or came
    after its plan, or None for a run with no such change. Display only, like `why_line`: the
    text is one line with nothing that opens a marker, even if the marker was edited."""
    changed = " ".join(str(run.get("changed") or "").split())
    return f"**Change:** {inert_markers(changed)}" if changed else None


def render_run(run, text=""):
    """A run comment: what started the run, why, its status and link, and the result text."""
    if "round" in run:
        cells = (
            _known((run.get("head") or "")[:7]),
            _known(run.get("checks")),
            _known(run.get("verdict")),
            tokens_text(run.get("tokens")),
        )
        lines = [
            f"### NexKit round {run['round']}: {run['trigger']}",
            "",
            *([why] + [""] if (why := why_line(run)) else []),
            *([change] + [""] if (change := change_line(run)) else []),
            run_link(run),
            "",
            "| Commit | Checks | AI review | Tokens |",
            "|---|---|---|---|",
            "| " + " | ".join(_cell(v) for v in cells) + " |",
        ]
    else:
        labels = ["autopilot"] * bool(run.get("autopilot"))
        if run.get("retry"):
            retry = run["retry"]
            labels.append(f"retry {retry if type(retry) is int else 1}")
        by = f" ({', '.join(labels)})" if labels else ""
        lines = [f"### NexKit `/nexkit {run['command']}`{by}", ""]
        for line in (why_line(run), change_line(run)):
            if line:
                lines += [line, ""]
        lines.append(run_link(run))
    agents = agents_text(run.get("agents") or [])
    if agents:
        lines += ["", agents]
    text = (text or "").strip()
    if text:
        lines += ["", text]
    return "\n".join(lines) + "\n\n" + _encode(RUN_PREFIX, run)


def _names(agents):
    agents = [agent_text(name, model) for name, model in agents]
    return ", ".join(agents[:-1]) + f" and {agents[-1]}" if len(agents) > 1 else agents[0]


def agents_text(entries):
    """Which agent ran each stage, with its model, from `report.agents_ran`:
    `**Agents:** plan `claude` (`claude-opus-5-5`) · implement `claude-api`
    (`claude-sonnet-5-5`) after `claude` (`claude-sonnet-5-5`) hit its usage limit`.
    Runs recorded before models were kept show the agents' names only."""
    parts = []
    for entry in entries:
        names, stage = entry.get("agents") or [], entry.get("stage")
        if not names:
            continue
        models = entry.get("models") or []
        agents = [(name, models[i] if i < len(models) else None) for i, name in enumerate(names)]
        limit = "its usage limit" if len(agents) == 1 else "their usage limits"
        if entry.get("paused"):
            parts.append(f"{stage}: {_names(agents)} hit {limit}")
        elif len(agents) > 1:
            limit = "its usage limit" if len(agents) == 2 else "their usage limits"
            parts.append(
                f"{stage_agent(stage, *agents[-1])} after {_names(agents[:-1])} hit {limit}"
            )
        else:
            parts.append(stage_agent(stage, *agents[0]))
    return "**Agents:** " + " · ".join(parts) if parts else ""


# -- pull request state -------------------------------------------------------------


def empty_state(issue):
    return {"version": 2, "issue": issue, "feedback": None}


def read_state(comments):
    """Return (comment_id, state) for the PR's NexKit state comment, or (None, None).

    Pull requests from v1.1.0 have a state comment with a rounds table. It is read like
    any other, but `progress.save_state` leaves it unchanged and posts a new one.

    An old comment may hold its own count of automatic fix rounds. It is dropped here, so no
    reader uses it and no write carries it on: the count is the item state's
    `rounds.counted`."""
    found, state = _find(comments, STATE_PATTERN)
    if isinstance(state, dict):
        state.pop("auto_fixes", None)
    return found, state


def approved_head(comments):
    """The commit that the pull request's last completed review approved, or None."""
    _, state = read_state(comments)
    last = (state or {}).get("last_review") or {}
    head = last.get("head")
    if last.get("verdict") == "approve" and isinstance(head, str) and len(head) == 40:
        return head
    return None


def ci_wait_reason(wait):
    """Why a pull request's round waits for a bug issue about the default branch, from the
    round's `ci_wait` record."""
    return (
        f"waits for #{wait.get('bug')}: its failing checks fail as "
        f"`{wait.get('workflow')}` does on `{wait.get('branch')}`"
    )


def render_state(state):
    if state.get("person"):
        lines = [
            "### NexKit",
            "",
            "A person's pull request: NexKit changes nothing on it. Comment `/nexkit review` to "
            "check and review the current commit.",
        ]
        return "\n".join(lines) + "\n\n" + _encode(STATE_PREFIX, state)
    lines = [
        "### NexKit",
        "",
        f"Working on #{state['issue']}. "
        "Each round has its own NexKit comment with a link to its run.",
    ]
    wait = state.get("ci_wait")
    if isinstance(wait, dict):
        lines += [
            "",
            f"⏳ This pull request {ci_wait_reason(wait)}. Once `{wait.get('workflow')}` "
            f"passes there again, or #{wait.get('bug')} is closed, NexKit autopilot checks and "
            f"reviews it again, after updating it from `{wait.get('branch')}` when it is behind.",
        ]
    lines += [
        "",
        "Comment `/nexkit fix <instructions>` to request another round, or `/nexkit review` "
        "to re-check the current commit.",
    ]
    return "\n".join(lines) + "\n\n" + _encode(STATE_PREFIX, state)
