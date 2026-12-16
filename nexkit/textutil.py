"""Pure text helpers that the prompts and the GitHub host share: how a text is clipped and
fenced, what a prompt shows of a failing check's output, and the limits a prompt names.

The host's modules import them from here, so each rule has one definition and the engine
needs none of the host's code.
"""

from __future__ import annotations

import re

# GitHub keeps at most this many characters in an issue's body or a comment.
TEXT_LIMIT = 65_536
# The most parts any split holds: the ceiling of `autopilot.max_parts` and the limit of
# `/nexkit split`. Autopilot files a split whole or not at all: a plan with more parts
# than `autopilot.max_parts` is asked again for fewer, larger ones, which may split again
# in turn (see `autopilot.max_depth`).
MAX_PARTS = 10
# What a check's result keeps of its output: its last this many characters.
OUTPUT_TAIL = 12_000
# Which shard of a sharded check a job runs, as `k/N`.
SHARD = "NEXKIT_SHARD"
# A line of a check's output that reports a failure, for `failure_signature`.
FAILURE_LINE = re.compile(r"fail|error|✘|✗", re.IGNORECASE)
# A count of zero before a failure word, such as MSBuild's `0 Error(s)`: it reports that
# nothing failed, so `reports_failure` leaves it out before it looks for a failure word.
ZERO_COUNT = re.compile(
    r"(?<![\w.,])0\s+(?:error\(s\)|errors?|fail(?:ed|ures?|ing))(?![\w(])", re.IGNORECASE
)
# What a check's result and a prompt keep of the lines that report a failure before the end
# of its output: this many, each at most this many characters.
FAILURE_LINES = 20
FAILURE_LINE_WIDTH = 300


def clip(text, limit=4000):
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "\n[truncated]"


def fence(text, char="`"):
    """A code fence longer than any run of `char` in the text."""
    runs = re.findall(f"{re.escape(char)}+", text)
    return char * max([3, *(len(run) + 1 for run in runs)])


# What opens a NexKit marker in text that NexKit copies where no position pins its markers:
# agent text on both sides of a plan's profile lines, a part's text after its marker, a
# finding that ends a comment, and every text that `shown` quotes.
MARKER_OPENING = re.compile(r"<!--(?=\s*/?nexkit:)")
# The longest one-line text that `shown` keeps in a code span, and what it collapses in
# `<details>`: more characters or more lines than these.
SPAN_LIMIT = 300
COLLAPSE_CHARS = 1000
COLLAPSE_LINES = 15
# The two lines that `shown` writes around a block it collapses, so that `unmentioned`
# knows them again.
DETAILS_LINE = re.compile(
    r"^\s*(?:<details><summary>[\d,]+ lines?, [\d,]+ characters</summary>|</details>)\s*$"
)
_CLOSING_FENCE = re.compile(r"\s*`{3,}\s*")
_LIST_ITEM = re.compile(r"\s*(?:-|\d+\.) ")


def _span(text):
    """`text` in a code span whose ticks are one more than the longest run in it."""
    runs = re.findall(r"`+", text)
    ticks = "`" * (max((len(run) for run in runs), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def details_summary(text):
    """The opening of the `<details>` that collapses `text`: `DETAILS_LINE` knows it again."""
    lines = str(text).splitlines()
    count = f"{len(lines):,} line{'s' if len(lines) != 1 else ''}"
    return f"<details><summary>{count}, {len(str(text)):,} characters</summary>"


def shown(text, indent=0):
    """Text that an agent, GitHub or a person wrote, shown whole in a comment, where it can
    mention nobody and close no comment. One line of at most SPAN_LIMIT characters goes in a
    code span. Anything else goes in a fenced block on lines of its own, longer than any run
    of backticks in the text, and inside `<details>` past COLLAPSE_CHARS characters or
    COLLAPSE_LINES lines. A marker opening shows as `‹!--`. Every line of a block starts with
    `indent` spaces, for a list item. A block has a line break before and after it (a blank
    line, outside a list item), so the words around it stay outside it (see `ended`)."""
    text = MARKER_OPENING.sub("‹!--", str(text or "")).strip()
    # GitHub reads a lone carriage return as a line break, so it must not stay in a span.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if "\n" not in text and len(text) <= SPAN_LIMIT:
        return _span(text)
    lines = text.splitlines()
    block = [fence(text), *lines, fence(text)]
    if len(text) > COLLAPSE_CHARS or len(lines) > COLLAPSE_LINES:
        block = [details_summary(text), "", *block, "", "</details>"]
    pad = " " * indent
    # In a list item (`indent`) the block starts on the line after the item's marker, and a
    # blank line before it would end the item.
    edge = "\n" if indent else "\n\n"
    return edge + "\n".join(pad + line if line else line for line in block) + edge


def inline(text):
    """`text` whole on one line in a code span, however long, for a name or a path in the
    middle of a sentence, where a block would break the sentence. A marker opening shows as
    `‹!--`."""
    return _span(" ".join(MARKER_OPENING.sub("‹!--", str(text or "")).split()))


def ends_in_block(text):
    """Whether `text` ends in a fenced block, `<details>` or a list item: what follows it on
    the same line would be read as part of it (after a closing fence, as code)."""
    last = next((line for line in reversed(text.splitlines()) if line.strip()), "")
    return bool(
        _CLOSING_FENCE.fullmatch(last) or DETAILS_LINE.match(last) or _LIST_ITEM.match(last)
    )


def ended(text, end="."):
    """`text` with `end` after it, unless it ends in a fenced block, `<details>` or a list
    item (see `ends_in_block`), which ends the sentence by itself."""
    text = text.rstrip()
    return text if ends_in_block(text) else text + end


def followed(text, more):
    """`text` as a sentence, then `more`: on the same line, or after a blank line when
    `text` ends in a block (see `ended`)."""
    text = ended(text)
    return f"{text}{chr(10) * 2 if ends_in_block(text) else ' '}{more}"


def checklist_item(item):
    """The text of a `review.checklist` item: a string, or {"text", "person"}."""
    return item["text"] if isinstance(item, dict) else item


def person_decides(item):
    """Whether only a person decides a `review.checklist` item that is not met, such as one
    that accepts a risk: NexKit starts no fix round for it, and merges on their approval."""
    return isinstance(item, dict) and item.get("person") is True


def shown_command(check):
    """A check's command as prompts show it: a shard's with its NEXKIT_SHARD, so an agent
    runs that shard alone."""
    return f"{SHARD}={check['shard']} {check['run']}" if check.get("shard") else check["run"]


def _fenced(text):
    return f"{fence(text)}\n{text}\n{fence(text)}"


def reports_failure(line):
    """Whether `line` reports a failure: it has a failure word (FAILURE_LINE) outside a
    count of zero, so `0 Error(s)` does not report one, while `Build FAILED. 0 Error(s)`
    and `10 errors` do."""
    return bool(FAILURE_LINE.search(ZERO_COUNT.sub("", line)))


def failing_lines(text):
    """The lines of `text` that report a failure (`reports_failure`), stripped, each at
    most FAILURE_LINE_WIDTH characters."""
    return [
        line if len(line) <= FAILURE_LINE_WIDTH else line[:FAILURE_LINE_WIDTH] + " […]"
        for line in (raw.strip() for raw in text.splitlines())
        if reports_failure(line)
    ]


def output_text(check, tail, lines, keep=None, *, system):
    """What a prompt shows of a failing `check`'s output: the whole output when it has at
    most `tail` characters and no earlier `failure_lines`; else the first `lines` lines
    that report a failure, those its result recorded from before the output it kept, then
    those of the kept output before its last `tail` characters, then that end, from the
    start of a line. `keep(text)` keeps what `system` kept of the output whole, in a file
    outside the working tree, and returns its path, or "": the prompt names the file. A
    result without `failure_lines`, such as one an older run saved, shows the same way."""
    raw = check.get("output") or ""
    output = raw.rstrip()
    earlier = [str(line) for line in check.get("failure_lines") or []]
    # The state comment kept less of it, to fit GitHub's limit (`state.fit_state`).
    cut = bool(check.get("output_cut"))
    if len(output) <= tail and not earlier and not cut:
        return f"Output:\n\n{_fenced(output)}"
    if cut and not output and not earlier:
        return (
            f"{system} left its output out of the state comment, to fit GitHub's limit on a "
            "comment's length; the run's links lead to it."
        )
    end = output[-tail:]
    if len(output) > tail and output[-tail - 1] != "\n" and "\n" in end:
        end = end[end.index("\n") + 1 :]
    found = earlier + failing_lines(output[: len(output) - len(end)])
    shown = found[:lines]
    text = output
    if earlier:
        text = (
            f"Lines before the output that {system} kept that report a failure or an error:\n\n"
            + "\n".join(earlier)
            + f"\n\nThe output {system} kept, its last {len(raw):,} characters:\n\n{output}"
        )
    path = keep(text) if keep else ""
    where = ""
    if path and (earlier or cut or len(raw) >= OUTPUT_TAIL):
        also = ", with the lines before them that report a failure" if earlier else ""
        kept = f"the output {system} kept (its last {len(raw):,} characters{also})"
        where = f"; {kept} is in `{path}`"
    elif path:
        where = f"; the whole output is in `{path}`"
    parts = []
    if shown:
        partly = cut or len(found) > len(shown) or len(earlier) >= FAILURE_LINES
        which = f"the first {len(shown)}" if partly else "all"
        parts.append(
            f"Lines that report a failure or an error ({which}):\n\n" + _fenced("\n".join(shown))
        )
    parts.append(
        f"End of output (the last {len(end):,} of {len(output):,} characters{where}):\n\n"
        + _fenced(end)
    )
    return "\n\n".join(parts)


# -- text in several comments --------------------------------------------------------

# A comment that continues another opens with a hidden line that says how many lines
# NexKit added after it to reopen the blocks the text was in. One that is continued ends
# with a hidden line that says how many lines before it close those blocks, and whether
# the break fell inside a line. `join_text` removes what they name, so only what NexKit
# added goes.
SPLIT_START = re.compile(r"<!-- nexkit:split-start (\d+) -->")
SPLIT_END = re.compile(r"<!-- nexkit:split-end (\d+) ([01]) -->")
_FENCE_OPEN = re.compile(r"^( *)(`{3,}|~{3,})")
_DETAILS_OPEN = re.compile(r"^\s*<details[\s>]", re.I)
_DETAILS_CLOSE = re.compile(r"^\s*</details>", re.I)
_CLOSE_DETAILS = "</details>"


def _after(stack, line):
    """The blocks that stay open after the whole line `line`, given those open before it:
    a list of (the line that opened the block, the line that closes it), outermost first."""
    if stack and stack[-1][1] != _CLOSE_DETAILS:
        # Inside a fence only its own closing line counts: the same character, at least as
        # long, and nothing else on the line.
        closing = stack[-1][1].strip()
        same = re.fullmatch(f"{re.escape(closing[0])}{{{len(closing)},}}", line.strip())
        return stack[:-1] if same else stack
    fence = _FENCE_OPEN.match(line)
    if fence:
        return [*stack, (line, fence.group(1) + fence.group(2))]
    if _DETAILS_CLOSE.match(line):
        return stack[:-1] if stack else stack
    if _DETAILS_OPEN.match(line) and _CLOSE_DETAILS not in line.lower():
        return [*stack, (line, _CLOSE_DETAILS)]
    return stack


def _reopening(stack):
    """The lines that open again the blocks in `stack` at the start of a chunk."""
    lines = []
    for opening, closing in stack:
        lines.append(opening)
        if closing == _CLOSE_DETAILS:
            lines.append("")  # GitHub renders Markdown inside <details> only after a blank line
    return lines


def _head(stack):
    """What starts a chunk that continues a text that was inside `stack`: the hidden line,
    then the lines that reopen it, each with its line end."""
    lines = _reopening(stack)
    return "".join(f"{line}\n" for line in [f"<!-- nexkit:split-start {len(lines)} -->", *lines])


def _tail(stack, inside):
    """What ends a chunk that is continued: the lines that close `stack`, innermost first,
    then the hidden line, each after a line end. `inside` says that the chunk ends in a line."""
    lines = [closing for _, closing in reversed(stack)]
    return "".join(
        f"\n{line}" for line in [*lines, f"<!-- nexkit:split-end {len(lines)} {int(inside)} -->"]
    )


def split_text(text, room, first=None):
    """`text` in chunks of at most `room` characters, the first of at most `first` (`room`
    when None), that `join_text` puts back. Chunks end at line ends, and inside a line only
    when it is longer than a chunk can hold. A chunk that ends inside a `<details>` block
    or a code fence closes it, and the next chunk opens it again, so each renders on its
    own. Each chunk but the first starts with a hidden line and the lines that reopen, and
    each but the last ends with the lines that close and a hidden line, all within its
    room."""
    lines = text.split("\n")
    chunks, stack, at, rest = [], [], 0, None
    while True:
        limit = first if first is not None and not chunks else room
        head = _head(stack) if chunks else ""
        # The rest of the text fits: this is the last chunk.
        left = lines[at:] if rest is None else [rest, *lines[at + 1 :]]
        whole = head + "\n".join(left)
        if len(whole) <= limit:
            chunks.append(whole)
            return chunks
        body, inside = [], False
        size = len(head)
        while at < len(lines):
            line = lines[at] if rest is None else rest
            now = _after(stack, lines[at]) if rest is None else stack
            joined = size + len(line) + (1 if body else 0)
            # The chunk ends here, so it also holds what closes the blocks open after it.
            if joined + len(_tail(now, False)) <= limit:
                body.append(line)
                size = joined
                stack, at, rest = now, at + 1, None
                continue
            if not body:
                # A line longer than a chunk can hold: break it as far as the chunk goes.
                room_left = limit - size - len(_tail(stack, True))
                if room_left < 1:
                    raise ValueError("the room is too small to split the text in")
                body.append(line[:room_left])
                rest, inside = line[room_left:], True
            break
        chunks.append(head + "\n".join(body) + _tail(stack, inside))


def join_text(chunks):
    """The text that `split_text` split into `chunks`: without the lines it added."""
    text = ""
    for number, chunk in enumerate(chunks):
        lines = chunk.split("\n")
        start = SPLIT_START.fullmatch(lines[0]) if number else None
        if start:
            lines = lines[1 + int(start.group(1)) :]
        end = SPLIT_END.fullmatch(lines[-1])
        inside = False
        if end and number < len(chunks) - 1:
            lines = lines[: -1 - int(end.group(1))]
            inside = end.group(2) == "1"
        text += "\n".join(lines) + ("" if inside or number == len(chunks) - 1 else "\n")
    return text
