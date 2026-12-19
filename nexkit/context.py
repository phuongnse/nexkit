"""Collect the GitHub material an agent stage needs, before the agent runs.

Gathering happens in its own step so the agent process never holds a GitHub token. This
module only reads: it fetches the texts a stage's prompt needs, as the inputs of the engine's
`prompt` call (docs/engine.md#the-engine). The agent step adds what its round makes and sends
the call, so the engine alone writes the prompt.
"""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path

from . import protocol
from .autopilot import (
    LINEAGE,
    PART,
    comment_changes,
    edited_after_vouch,
    in_repository,
    issue_changes,
    part_changes,
    part_of_parent,
    plan_edit,
    pull_plan_edit,
    vouch,
)
from .checks import RESULTS_DIR, failing_signatures, results_limit
from .config import NAME
from .evidence import EVIDENCE_LIMIT, collect, named_runs, since_text, summary_lines
from .github import TRUSTED_ASSOCIATIONS, GitHubError
from .maintain import is_conflicting, unstoppable
from .protocol.size import HISTORY, MOST, clip
from .redact import Redactor
from .route import branch_for, parse_command
from .runlog import write_summary
from .state import (
    COMMIT,
    PLAN_MARKER,
    answers_text,
    bot_record,
    by_bot,
    criteria_boxes,
    inert_markers,
    joined_plan,
    latest_plan,
    plan_text,
    read_state,
)
from .textutil import clip as clip_text
from .textutil import fence
from .usage import parse_iso

# The section of a NexKit pull request description that `publish.pull_body` writes from the
# implement result's `outside_plan`.
OUTSIDE_PLAN = re.compile(r"^## Outside the plan\n(.*?)(?=^## |^---$|\Z)", re.M | re.S)


# What the GitHub host keeps of the CI runs an issue names, which the prompt reads.
KEEPS = {"ci": EVIDENCE_LIMIT}

# The GitHub host's words about its evidence and its required checks, for the prompts. They
# sit outside the prompt's `<untrusted>` tags, so they hold only fixed text, numbers and the
# runner's own folder, never what anyone wrote on GitHub.
CI_NAME = "the CI runs"
RESULTS_LIMIT_TEXT = (
    f"a check job keeps at most {results_limit(1) // 1_000_000} MB of result files, "
    f"{results_limit(2) // 1_000_000} MB when the checks run in several jobs"
)
REQUIRED_WORDS = {
    "refused": "GitHub refused the merge",
    "about": (
        "NexKit's own checks and review passed on this commit, but this check of the "
        "repository's CI, which branch protection requires, failed."
    ),
}


def ci_about(folder):
    """The GitHub host's paragraph on the CI runs' evidence: where its files are and what
    they hold."""
    return (
        "NexKit downloaded what these runs of this repository left, before this session, to\n"
        f"`{folder}`, outside the working tree: the end of each failed job's log, its error\n"
        "annotations, and the artifacts that the configuration lists. For each run, *Since* says\n"
        "whether a newer run of the same workflow has passed on the default branch. You have no\n"
        "GitHub access in this session, so this folder is all there is of those runs; never ask a\n"
        "person to download them."
    )


def ci_input(found):
    """The CI evidence as the prompt call takes it: the GitHub host's description, and for
    each run one `since` text in place of its workflow, branch and later passing run."""
    runs = [
        {
            "id": run["id"],
            "url": run["url"],
            "files": run["files"],
            "missing": run["missing"],
            **({"since": since_text(run)} if run.get("workflow") else {}),
        }
        for run in found["runs"]
    ]
    return {
        "name": CI_NAME,
        "about": ci_about(found["folder"]),
        "runs": runs,
        "left_out": found["left_out"],
        "skipped": found["skipped"],
        "keeps": KEEPS["ci"],
    }


def required_input(items):
    """The required checks that refused an accept, each with the GitHub host's words for the
    refusal and for what the check is; None stays None."""
    if items is None:
        return None
    return [{**item, **REQUIRED_WORDS} for item in items]


def _trusted(item):
    return item.get("author_association") in TRUSTED_ASSOCIATIONS and not by_bot(item)


def entries(comments):
    """A discussion as the prompt reads it: collaborators' comments, and the answers
    autopilot gave for the owner (`prompt.discussion`). A command's comment counts only
    with a note: the agent that acts on a command gets its note as the round's note."""
    found = []
    for comment in comments:
        entry = {"id": comment["id"], "at": comment["created_at"]}
        answered = answers_text(comment)
        if answered is not None:
            login = (comment.get("user") or {}).get("login") or ""
            found.append({**entry, "author": login, "text": answered, "kind": "answers"})
            continue
        if not _trusted(comment):
            continue
        command, note = parse_command(comment.get("body"))
        if command and not note:
            continue
        found.append(
            {
                **entry,
                "author": comment["user"]["login"],
                "text": comment.get("body") or "",
                "kind": "note" if command else "comment",
            }
        )
    return found


def _line_diff(before, after):
    """The lines that `after` changes in `before`, as a unified diff with one line of context
    and no file header."""
    lines = difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=1)
    return "\n".join(list(lines)[2:])


def edit_changes(gh, number, plan, comments=()):
    """The changes that writers made to issue `number`'s title or text after the plan comment
    `plan` (`autopilot.issue_changes`), the edits that authors made to their own comments
    `comments` (`autopilot.comment_changes`) and the rewrites that a revised split made to the
    issue, a part (`autopilot.part_changes`), oldest first. Only `plan["created_at"]` and
    `plan["id"]`, when it has one, are read: a comment that the plan's own comment is not before
    gives no part change."""
    changes = [
        *issue_changes(gh, number, plan["created_at"]),
        *comment_changes(gh, comments, plan["created_at"]),
        *part_changes(
            gh,
            number,
            comments,
            None if "id" in plan else plan["created_at"],
            plan.get("id"),
        ),
    ]
    return sorted(changes, key=lambda found: (parse_iso(found["at"]), found["name"]))


def edit_notes(gh, number, plan, comments=()):
    """The changes of `edit_changes` as discussion entries of the kind `note`, oldest first. A
    text change shows as a line diff and a title change as the old and the new title. What a
    person wrote is untrusted: each text is redacted and has its marker openings made inert."""
    redact = Redactor()
    return [edit_note(change, redact) for change in edit_changes(gh, number, plan, comments)]


def edit_note(change, redact):
    """The discussion entry of the kind `note` for the change `change` (`edit_changes`), with
    its texts passed through `redact`, a `Redactor`."""

    def safe(text):
        return inert_markers(redact(text))

    before, after = change["before"], change["after"]
    if change["what"] == "comment":
        link = change["url"]
        if before is None or after is None:
            text = (
                f"Edited their comment {link}. GitHub did not give the text of this edit, so "
                "the comment's text in this prompt is the current one."
            )
        else:
            diff = safe(_line_diff(before, after))
            ticks = fence(diff)
            text = f"Edited their comment {link}:\n\n{ticks}diff\n{diff}\n{ticks}"
    elif change["what"] == "part":
        text = _part_note(change, safe)
    elif change["what"] == "title":
        old = safe(before) if isinstance(before, str) else "an earlier title"
        new = safe(after) if isinstance(after, str) else "another title"
        text = f'Changed the title from "{old}" to "{new}".'
    elif before is None or after is None:
        text = (
            "Edited the issue's text. GitHub did not give the text of this edit, so the "
            "issue's text in this prompt is the current one."
        )
    else:
        diff = safe(_line_diff(before, after))
        ticks = fence(diff)
        text = f"Edited the issue's text:\n\n{ticks}diff\n{diff}\n{ticks}"
    return {
        "id": change["name"],
        "author": change["login"],
        "at": change["at"],
        "kind": "note",
        "text": text,
    }


def _part_note(change, safe):
    """The text of the discussion entry for the change `change` that a revised split made to this
    part: #P changed, and NexKit rewrote the part's text, as a diff when GitHub gave both texts.
    `safe` makes a text redacted and inert."""
    parent, link = change["parent"], change["url"]
    fields = " and ".join(change["fields"])
    head = f"#{parent} changed, so NexKit rewrote the {fields} of this part ({link})"
    before, after = change["before"], change["after"]
    if "text" not in change["fields"]:
        return f"{head}."
    if before is None or after is None:
        return (
            f"{head}. GitHub did not give the text of this edit, so the part's text in this "
            "prompt is the current one."
        )
    diff = safe(_line_diff(before, after))
    ticks = fence(diff)
    return f"{head}:\n\n{ticks}diff\n{diff}\n{ticks}"


def plan_edit_note(edit):
    """The discussion entry of the kind `note` for the change `edit` that writers made to the
    plan comment (`autopilot.plan_edit`): the lines that the edit changed in the text the App
    wrote, as a diff. The App's text and the edited text are untrusted prompt text: markers and
    other HTML comments are left out before the diff, which is redacted and has its marker
    openings made inert. No marker of either text is read."""
    redact = Redactor()
    diff = inert_markers(
        redact(
            _line_diff(HTML_COMMENT.sub("", edit["before"]), HTML_COMMENT.sub("", edit["after"]))
        )
    )
    ticks = fence(diff)
    return {
        "id": edit["name"],
        "author": edit["login"],
        "at": edit["at"],
        "kind": "note",
        "text": f"Edited NexKit's plan comment:\n\n{ticks}diff\n{diff}\n{ticks}",
    }


def _at(entry):
    return entry["at"]


def _saved_feedback(comments):
    """The checks and review that NexKit last recorded on the pull request."""
    _, state = read_state(comments)
    return (state or {}).get("feedback") or {}


def _after_failed_checks(decision, comments):
    """Whether this is an automatic round started after failing checks, NexKit's own or
    required checks that failed when NexKit merged. It merges the base
    branch whenever the base has moved, so a failure that the base branch already fixed
    goes away without an agent change."""
    if not decision.get("auto") or decision.get("conflicts"):
        return False
    feedback = _saved_feedback(comments)
    if feedback.get("required"):
        return True
    return any(not check.get("passed") for check in feedback.get("checks") or [])


def _inside(path):
    """Whether a recorded result path stays inside the folder it is relative to."""
    return (
        isinstance(path, str)
        and bool(path)
        and not path.startswith(("/", "~"))
        and ".." not in path.split("/")
    )


def evidence(feedback, decision, folder):
    """The result files that the failing checks of the run in `results_run` kept, as the
    agent job downloaded them into `folder`, outside the working tree, or None. Says in
    the log why there are none."""
    run_id = decision.get("results_run")
    if not run_id:
        return None
    root = Path(folder).resolve() / RESULTS_DIR if folder else None
    if not root or not root.is_dir():
        print(
            "No result files of the failing checks: the `nexkit-checks` artifact of run "
            f"{run_id} could not be downloaded, for example because it expired. The fix "
            "prompt has no section about them.",
            flush=True,
        )
        return None
    found = []
    for check in feedback.get("checks") or []:
        name = check.get("name")
        if check.get("passed") or not isinstance(name, str) or not NAME.match(name):
            continue
        paths = []
        for path in check.get("results") or []:
            target = root / name / path if _inside(path) else None
            if not target or not target.exists():
                continue
            files = sum(f.is_file() for f in target.rglob("*")) if target.is_dir() else 1
            paths.append({"path": path, "folder": target.is_dir(), "files": files})
        if paths:
            left_out = check.get("results_left_out")
            found.append(
                {
                    "name": name,
                    "run": str(check.get("run") or ""),
                    "folder": str(root / name),
                    "paths": paths,
                    "left_out": left_out if isinstance(left_out, int) else 0,
                }
            )
    if not found:
        print(f"Run {run_id} kept no result files of the failing checks.", flush=True)
        return None
    print(f"Result files of the failing checks are in {root}.", flush=True)
    return {"folder": str(root), "checks": found}


def diagnosis(decision, feedback):
    """The checks that this automatic round diagnoses, each with the failure it repeated,
    or []. `route` named them in the decision."""
    names = decision.get("diagnose") or []
    signatures = failing_signatures(feedback.get("checks"))
    return [{"name": name, "signature": signatures[name]} for name in names if name in signatures]


def people(gh, decision):
    """What collaborators said on the pull request's head: their reviews with a text, then
    their review comments on a line."""
    pr, head = decision["pr"], decision["head"]
    found = []
    for review in gh.reviews(pr):
        if _trusted(review) and review.get("commit_id") == head and (review.get("body") or ""):
            found.append(
                {
                    "kind": "review",
                    "id": review.get("id"),
                    "author": review["user"]["login"],
                    "state": review["state"],
                    "text": review["body"],
                }
            )
    for comment in gh.review_comments(pr):
        if _trusted(comment) and comment.get("line") is not None:
            found.append(
                {
                    "kind": "comment",
                    "id": comment.get("id"),
                    "author": comment["user"]["login"],
                    "path": comment["path"],
                    "line": comment["line"],
                    "text": comment["body"],
                }
            )
    return found


def current_fix(decision, fix_result):
    """This run's fix round, which the review after it reads, or None."""
    if not _fixed(decision, fix_result):
        return None
    return {
        "auto": decision.get("auto"),
        "summary": fix_result.get("summary"),
        "cause": (fix_result.get("output") or {}).get("cause"),
        "note": decision.get("note"),
    }


def merged_fix(decision, fix_result):
    """The merge of the base that this run's fix round made, which the review after it
    reads, or None when the round did not fix or merged nothing."""
    if not _fixed(decision, fix_result):
        return None
    head, base = fix_result.get("start_head"), fix_result.get("start_base")
    # What a fix job's result holds reaches the prompt and git: only whole commits do.
    if not all(isinstance(c, str) and COMMIT.fullmatch(c) for c in (head, base)):
        return None
    return {
        "head": head,
        "base": base,
        "conflicts": fix_result.get("conflicts"),
    }


def outside_section(pull):
    """The section of the pull request description that NexKit wrote about what the
    implementation agent did outside the plan, or None."""
    body = ((pull or {}).get("body") or "").replace("\r\n", "\n")
    match = OUTSIDE_PLAN.search(body)
    return match.group(1) if match else None


def pull_head(gh, pull):
    """The head of `pull` that a review job compares with its checkout (`record`'s `pull_head`):
    its sha for an open pull request of the repository, None for a closed one and a fork. `report`
    stops only the rounds of those (`maintain.unstoppable`), so a skipped review of any other
    would be followed by no stop."""
    return None if unstoppable(gh, pull) else pull["head"]["sha"]


def _fixed(decision, fix_result):
    return decision["action"] == "fix" and (fix_result or {}).get("status") == "done"


def ci_evidence(gh, cfg, issue, comments, folder, workflow=""):
    """Download the evidence of the CI runs the issue names into `folder`, before the agent
    runs, and say in the log and the run summary what was kept, missing or skipped. Runs of
    NexKit's own workflow, the file `workflow`, and runs from a fork are skipped. None when
    the issue names no run."""
    runs, skipped = named_runs(gh, issue, comments)
    if not runs and not skipped:
        return None
    redact = Redactor()
    try:
        found = collect(gh, cfg, runs, folder, redact, workflow)
        found["skipped"] = [*skipped, *found["skipped"]]
    except Exception as exc:  # noqa: BLE001 - the round runs without the evidence
        print(redact(f"Could not collect the evidence of CI runs: {exc}"), flush=True)
        return None
    lines = [*summary_lines(found), *(f"Not collected: {reason}." for reason in found["skipped"])]
    for line in lines:
        print(redact(line), flush=True)
    write_summary("\n".join(["### NexKit: evidence from CI runs", "", *lines]) + "\n", redact)
    return found


# The most earlier parts a part's plan reads.
MAX_EARLIER = 6


def _part_of(issue):
    """The number of the issue that a part of a split came from, or None."""
    match = PART.match(issue.get("body") or "")
    return int(match.group(1)) if match else None


def earlier_parts(gh, issue):
    """{parent, parts} for a part of a split that needs earlier parts first: the issues
    that block it and are parts of the same issue, oldest first, each with its title,
    state, text and latest plan, as `prompt.earlier_parts` reads them. None for any other
    issue. A failed read leaves out what it could not read: the plan goes on without it."""
    parent = _part_of(issue)
    if parent is None:
        return None
    found = []
    try:
        blockers = sorted(gh.blocked_by(issue["number"]), key=lambda b: b["number"])
        for blocker in blockers[: MAX_EARLIER * 2]:
            earlier = gh.issue(blocker["number"])
            if _part_of(earlier) != parent:
                continue
            plan = latest_plan(gh.comments(earlier["number"]))
            found.append(
                {
                    "id": earlier["number"],
                    "title": earlier.get("title") or "",
                    "state": earlier.get("state") or "",
                    "body": PART.sub("", earlier["body"]),
                    "plan": plan_text(plan) if plan else None,
                }
            )
    except GitHubError:
        pass
    parts = found[:MAX_EARLIER]
    return {"parent": parent, "parts": parts} if parts else None


def _part_state(gh, part):
    """The state of one part of a split, as the `split` input names it: `open`, `openChange`
    for an open part with an open pull request of its NexKit branch, `merged` for a closed
    part whose NexKit branch has a merged pull request, and `closed` for any other closed
    part."""
    branch = branch_for(part["number"])
    if part.get("state") != "closed":
        return "openChange" if gh.open_pulls(branch) else "open"
    merged = any(p.get("merged_at") or p.get("merged") for p in gh.head_pulls(branch))
    return "merged" if merged else "closed"


def current_parts(gh, issue):
    """The own parts of a split issue, lowest number first and at most `MOST["split"]`: its
    sub-issues that carry NexKit's part marker for this issue, each with its id, title, text
    without the marker and state. None for an issue without such parts. A failed read leaves
    the plan to go on without them."""
    number = issue["number"]
    try:
        subs = sorted(
            (sub for sub in gh.sub_issues(number) if _part_of(sub) == number),
            key=lambda sub: sub["number"],
        )[: MOST["split"]]
        found = [
            {
                "id": sub["number"],
                "title": sub.get("title") or "",
                "body": PART.sub("", sub.get("body") or "").strip(),
                "state": _part_state(gh, sub),
            }
            for sub in subs
        ]
    except GitHubError:
        return None
    return found or None


# A reference such as `#12`, which GitHub links to an issue or pull request of this
# repository, or `acme/app#12`; and a bare anchor such as `(#issuecomment-123)`, which
# names a comment of this repository by its id. GitHub links nothing inside code, so no
# link counts there.
ISSUE_REF = re.compile(r"(?<![\w/&#.-])(?:([\w-]+/[\w.-]+))?#(\d+)\b")
COMMENT_ANCHOR = re.compile(r"(?<![\w/.-])#issuecomment-(\d+)\b")
CODE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]*`|<!--.*?-->", re.S)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
# The most linked comments, and issues or pull requests, one round tries to read, in the
# order they were linked, and the most links the prompt lists as not read.
MAX_LINKED = 20
MAX_LINKED_ISSUES = 10
MAX_SKIPPED = 30
# Why a link was not read, as each line under *Links NexKit did not read* ends. Each value is a
# `str.format` template where it has `{}` fields.
NOT_READ = {
    "repository": "not this repository",
    "review": "NexKit reads no review comments",
    "discussion": "NexKit reads no discussions",
    "outsider": "not written by a collaborator",
    "unvouched": "not written by a collaborator, and no writer vouched for it",
    "plan": "a NexKit plan whose continuation is missing or was changed",
    "no part": "#{child} is no part of it that NexKit or a writer opened",
    "not split": "NexKit did not split this issue from it",
    "limit": "past the {most} a round reads",
    "unread": "could not be read ({status})",
}


def _links():
    """The links to GitHub's pages of a repository, on the server the workflow runs on:
    to a comment, to a review or a review comment of a pull request, to a discussion, and
    to an issue or a pull request as a whole. Each names the repository first."""
    server = os.environ.get("GITHUB_SERVER_URL") or "https://github.com"
    host = re.escape(re.sub(r"^https?://(?:www\.)?", "", server.rstrip("/")))
    base = rf"https?://(?:www\.)?{host}/([\w-]+/[\w.-]+)"
    return [
        ("comment", re.compile(base + r"/(?:issues|pull)/\d+#issuecomment-(\d+)")),
        (
            "review",
            re.compile(base + r"/pull/(\d+)(?:/files)?#(?:discussion_r|pullrequestreview-|r)\d+"),
        ),
        ("discussion", re.compile(base + r"/discussions/(\d+)")),
        ("issue", re.compile(base + r"/(?:issues|pull)/(\d+)(?![\d#])(?!/files#)")),
    ]


def ancestors(gh, issue):
    """(the issues `issue` is part of, nearest first, lines saying what was not read). That
    is its parent on GitHub, the parent's parent, and so on: for a part of a split, the
    issues it was split from, by NexKit or by a person, up to the root. Each step counts
    only when the sub-issue is a part whose round reads its parent
    (`autopilot.part_of_parent`); a part marker without such a parent names no issue."""
    found, child, lines, seen = [], issue, [], {issue["number"]}
    try:
        for _ in range(LINEAGE):
            parent = gh.parent_issue(child["number"])
            if not parent or not in_repository(gh, parent) or parent["number"] in seen:
                break
            if not part_of_parent(gh, child, parent):
                where = f"#{parent['number']}, which #{child['number']} is a sub-issue of"
                lines.append(f"{where}: {NOT_READ['no part'].format(child=child['number'])}")
                break
            found.append(parent)
            seen.add(parent["number"])
            child = parent
    except GitHubError as exc:
        lines.append(
            f"the issue #{child['number']} is a sub-issue of: "
            f"{NOT_READ['unread'].format(status=exc.status)}"
        )
    claimed = _part_of(issue)
    if claimed is not None and not found and not lines:
        lines.append(
            f"#{claimed}, which this issue's text names as the issue it was split from: "
            f"{NOT_READ['not split']}"
        )
    return found, lines


def chain_edited(gh, chain):
    """Who changed an issue of `chain`, the issues a part was split from, after a writer
    vouched for it who may not, or None. A part's round reads their texts too."""
    for issue in chain:
        edited = edited_after_vouch(gh, issue)
        if edited:
            return f"#{issue['number']}, which this issue was split from: {edited}"
    return None


def _references(gh, texts, own, skip):
    """(what `texts` link to, each once and in the order linked: ("comment", id) or
    ("issue", number) of this repository, lines about the links NexKit does not read).
    Comments in `own` and issues in `skip` are shown already, so they are left out."""
    found, skipped = [], []
    this = gh.repository.lower()
    patterns = _links()
    for text in texts:
        plain = CODE.sub(lambda m: " " * len(m.group()), text)
        links = []
        for kind, pattern in patterns:
            links += [(m.start(), m.end(), kind, *m.groups()) for m in pattern.finditer(plain)]
        links += [
            (m.start(), m.end(), "comment", None, m.group(1))
            for m in COMMENT_ANCHOR.finditer(plain)
        ]
        links += [(m.start(), m.end(), "issue", *m.groups()) for m in ISSUE_REF.finditer(plain)]
        end = -1
        for start, stop, kind, repository, number in sorted(links, key=lambda link: link[:2]):
            if start < end:
                continue  # a reference inside a link already counted, such as its `#12`
            end = stop
            number = int(number)
            if repository and repository.lower() != this:
                what = (
                    f"comment {number} of {repository}"
                    if kind == "comment"
                    else (f"{repository}#{number}")
                )
                skipped.append(f"{what}: {NOT_READ['repository']}")
            elif kind == "review":
                skipped.append(f"a review comment on #{number}: {NOT_READ['review']}")
            elif kind == "discussion":
                skipped.append(f"discussion {number}: {NOT_READ['discussion']}")
            elif kind == "comment" and number not in own:
                found.append(("comment", number))
            elif kind == "issue" and number not in skip:
                found.append(("issue", number))
    return list(dict.fromkeys(found)), skipped


def _issue_number(comment):
    """The number of the issue or pull request a comment is on, or None."""
    match = re.search(r"/issues/(\d+)$", comment.get("issue_url") or "")
    return int(match.group(1)) if match else None


def _linked_comment(gh, comment_id):
    """(the linked comment as `prompt.linked` reads it, what people read it as) or (None,
    why it was not read)."""
    try:
        comment = gh.issue_comment(comment_id)
    except GitHubError as exc:
        return None, f"comment {comment_id}: {NOT_READ['unread'].format(status=exc.status)}"
    plan = bot_record(comment) and (comment.get("body") or "").startswith(PLAN_MARKER)
    if not (_trusted(comment) or plan):
        return None, f"comment {comment_id}: {NOT_READ['outsider']}"
    number = _issue_number(comment)
    if plan:
        # A plan that continues in more comments is read whole, or not at all.
        comment = joined_plan(gh.comments(number), comment) if number else comment
        if not comment:
            return None, f"comment {comment_id}: {NOT_READ['plan']}"
    where = f" on #{number}" if number else ""
    found = {
        "kind": "plan" if plan else "comment",
        "id": comment_id,
        "author": comment["user"]["login"],
        "at": comment["created_at"],
        "on": number,
        # NexKit's own plan, as the agents read a plan: without the records for people.
        "text": plan_text(comment) if plan else (comment.get("body") or ""),
    }
    return found, f"{'NexKit plan' if plan else 'comment'} {comment_id}{where}"


def _text(item):
    """The text of an issue or pull request without NexKit's markers and other HTML
    comments, which nobody reading the page sees."""
    return HTML_COMMENT.sub("", item.get("body") or "").strip()


def _linked_issue(gh, number):
    """(the text of a linked issue or pull request as `prompt.linked` reads it, what people
    read it as) or (None, why it was not read)."""
    try:
        item = gh.issue(number)
    except GitHubError as exc:
        return None, f"#{number}: {NOT_READ['unread'].format(status=exc.status)}"
    if not (_trusted(item) or by_bot(item)):
        return None, f"#{number}: {NOT_READ['outsider']}"
    found = {
        "kind": "item",
        "id": number,
        "title": item.get("title") or "",
        "change": bool(item.get("pull_request")),
        "author": (item.get("user") or {}).get("login"),
        "nexkit": by_bot(item),
        "text": _text(item),
    }
    return found, f"#{number}"


def _vouched_text(gh, issue):
    """Whether the text of an issue a part was split from counts: NexKit's own, or written
    by someone who can write, or vouched for by a writer (`autopilot.vouch`)."""
    login = (issue.get("user") or {}).get("login") or ""
    try:
        return by_bot(issue) or (login and gh.can_write(login)) or vouch(gh, issue) is not None
    except GitHubError:
        return False


def linked(gh, issue, comments, chain=(), problems=(), skip=(), own=None):
    """(what the issue refers to and the agent cannot open itself, since it holds no GitHub
    token, as `prompt.linked` reads it, or None when there is nothing; what was read, in
    words). `chain` are the issues it was split from, nearest first (`ancestors`): each
    with its text and its collaborators' discussion. Then the comments and the issues or
    pull requests of this repository that the texts of the issue, of `chain` and of their
    collaborators' comments link to: comments of collaborators and NexKit's plans, texts of
    issues that collaborators or NexKit wrote, the first linked first. Comments in `own`
    (by default all of the issue's) and issues in `skip` are shown elsewhere. Each link that
    was not read is listed with why, as `problems` are, in the log and the run summary too;
    the round goes on."""
    skipped = list(problems)
    talks, counts = {}, {}
    for above in chain:
        number = above["number"]
        try:
            talks[number] = gh.comments(number)
        except GitHubError as exc:
            skipped.append(
                f"the discussion of #{number}: {NOT_READ['unread'].format(status=exc.status)}"
            )
            talks[number] = []
        counts[number] = _vouched_text(gh, above)
        if not counts[number]:
            skipped.append(f"the text of #{number}: {NOT_READ['unvouched']}")
    texts = [issue.get("body") or ""] + [c.get("body") or "" for c in comments if _trusted(c)]
    for above in chain:
        if counts[above["number"]]:
            texts.append(above.get("body") or "")
        texts += [c.get("body") or "" for c in talks[above["number"]] if _trusted(c)]
    shown = {issue["number"], *(above["number"] for above in chain), *skip}
    own = {c["id"] for c in comments} if own is None else own
    refs, outside = _references(gh, texts, own, shown)
    skipped += outside
    found, names = [], []
    tried = {"comment": 0, "issue": 0}
    most = {"comment": MAX_LINKED, "issue": MAX_LINKED_ISSUES}
    for kind, number in refs:
        if tried[kind] >= most[kind]:
            continue
        tried[kind] += 1
        entry, line = (_linked_comment if kind == "comment" else _linked_issue)(gh, number)
        if entry is None:
            skipped.append(line)
            continue
        found.append(entry)
        names.append(line)
    beyond = []
    for kind, label in (("comment", "comments"), ("issue", "issues or pull requests")):
        left_over = sum(1 for ref in refs if ref[0] == kind) - tried[kind]
        if left_over:
            beyond.append(
                f"{left_over} more linked {label}: {NOT_READ['limit'].format(most=most[kind])}"
            )
    above = []
    for issue_above in chain:
        number = issue_above["number"]
        above.append(
            {
                "id": number,
                "title": issue_above.get("title") or "",
                "body": _text(issue_above) if counts[number] else None,
                "discussion": entries(talks[number]),
            }
        )
        names.append(f"#{number} with its discussion")
    skipped = list(dict.fromkeys(skipped))
    if len(skipped) > MAX_SKIPPED:
        more = len(skipped) - MAX_SKIPPED
        skipped = skipped[:MAX_SKIPPED] + [f"{more} more links not read: not listed here"]
    skipped += beyond
    redact = Redactor()
    for name in names:
        print(redact(f"Texts the issue links to: read: {name}."), flush=True)
    for line in skipped:
        print(redact(f"Texts the issue links to: not read: {line}."), flush=True)
    if not names and not skipped:
        return None, []
    lines = [f"- Read: {name}." for name in names] + [f"- Not read: {line}." for line in skipped]
    write_summary("\n".join(["### NexKit: texts the issue links to", "", *lines]) + "\n", redact)
    return {"texts": found, "chain": above, "not_read": skipped}, names


def fetch(gh, decision, stage, fix_result=None, results=None, ci=None, cfg=None, workflow=""):
    """(the inputs of `stage`'s prompt, by kind, as the engine's `prompt` reads them; what
    only the GitHub host keeps of the round: an edit nobody vouched for, the names of the
    texts the issue links to that were read, whether a fix round merges a moved base, and the
    state document that the prompt reads the earlier rounds from, built from the pull request's
    state comment).
    See `gather` for the arguments."""
    issue = gh.issue(decision["issue"])
    comments = gh.comments(decision["issue"])
    plan = latest_plan(comments)
    # A plan comment that a writer edited, newer than the latest whole plan: the new plan holds
    # the edit, and the text the App wrote stands for the plan before it.
    rewritten = plan_edit(gh, comments) if stage == "plan" and not decision.get("pr") else None
    on_item = entries(comments)
    inputs = {
        "item": {
            "id": decision["issue"],
            "title": issue["title"],
            "body": issue.get("body") or "",
            "change": decision.get("pr") or None,
            "person": bool(decision.get("person")),
        },
        "notes": decision.get("note") or "",
        "discussion": {"item": on_item, "change": []},
    }
    host = {}
    # A fix round that carries a writer's edit of the plan comment, made after the pull request
    # opened, sees the plan as the App wrote it: its note holds the edit as a diff.
    carried = (
        pull_plan_edit(gh, comments, decision["pr"])
        if stage == "fix" and decision.get("requirements") and decision.get("pr")
        else None
    )
    if carried:
        plan = {**carried["comment"], "body": carried["before"]}
    if stage != "plan":
        inputs["plan"] = plan_text(plan) if plan else None
    if stage == "fix" and plan:
        # The criteria as the plan comment holds them now: a round with a note may revise them.
        inputs["item"]["criteria"] = [box[3] for box in criteria_boxes([plan["body"]])]
    reads = stage in ("plan", "implement", "fix", "review")
    chain, problems = ancestors(gh, issue) if reads else ([], [])
    if stage in ("plan", "implement", "fix") and (
        decision.get("auto") or decision.get("autopilot")
    ):
        # After the issue's text was read, so this round acts on no edit it does not see. A
        # person who starts a round answers for the text themselves. A part's round also
        # reads the issues it was split from.
        edited = edited_after_vouch(gh, issue) or chain_edited(gh, chain)
        if edited:
            host["untrusted"] = edited
    evidence_found = {}
    if stage in ("plan", "implement", "fix") and ci and cfg:
        found = ci_evidence(gh, cfg, issue, comments, ci, workflow)
        evidence_found["ci"] = ci_input(found) if found else None
        host["ci"] = found
    if reads:
        pull = [decision["pr"]] if decision.get("pr") else []
        # Links to the issue's own comments that its discussion shows are not read again.
        # The fix prompt shows no discussion, and a command's comment shows only with a note.
        own = (
            set()
            if stage == "fix"
            else {c["id"] for c in comments if _trusted(c) and not parse_command(c.get("body"))[0]}
        )
        inputs["linked"], host["read"] = linked(gh, issue, comments, chain, problems, pull, own)
    if stage == "plan":
        earlier = earlier_parts(gh, issue)
        if earlier:
            inputs["parts"] = earlier
        split = current_parts(gh, issue)
        if split:
            inputs["split"] = split
        previous = {}
        if rewritten:
            plan = rewritten["comment"]
        if plan:
            at = next(i for i, c in enumerate(comments) if c["id"] == plan["id"])
            before = len(entries(comments[:at]))
            text = plan_text({"body": rewritten["before"]}) if rewritten else plan_text(plan)
            previous.update(text=text, before=before)
            # What writers changed in the issue's title or text, in their comments or in the
            # plan comment itself, among what was said since it.
            notes = edit_notes(gh, decision["issue"], plan, comments)
            notes += [plan_edit_note(rewritten)] if rewritten else []
            since = sorted([*on_item[before:], *notes], key=_at)
            inputs["discussion"]["item"] = [*on_item[:before], *since]
            if decision.get("commented") and not decision.get("pr") and not rewritten:
                asked = plan_check_input(gh, decision, issue, comments, plan)
                if asked:
                    host["change_check"] = asked
        if decision.get("previous_profile"):
            previous["profile"] = decision["previous_profile"]
        if previous:
            inputs["previous_plan"] = previous
    if decision.get("person") or (stage == "review" and decision.get("pr")):
        _, state = read_state(gh.comments(decision["pr"]))
        change = {"id": str(decision["pr"]), "version": str(decision.get("head") or "")}
        host["state"] = for_prompt(
            decision["issue"], change, state, current_fix(decision, fix_result)
        )
        merged = merged_fix(decision, fix_result)
        if merged:
            inputs["diff"] = {"merged": merged}
        if not decision.get("person"):
            inputs["discussion"]["change"] = entries(gh.comments(decision["pr"]))
        if stage == "review":
            # One read of the pull request serves the outside-plan section and the head that the
            # agent step compares with its checkout.
            pull = None
            try:
                pull = gh.pull(decision["pr"])
            except GitHubError as exc:
                if not decision.get("person"):
                    raise
                print(
                    f"::warning::Could not read the head of #{decision['pr']}, so the review "
                    f"does not check it before its agent starts: {exc}"
                )
            if not decision.get("person"):
                inputs["item"]["outside_plan"] = outside_section(pull)
            head = pull_head(gh, pull) if pull else None
            if head:
                host["pull_head"] = head
    elif stage == "fix":
        pr_comments = gh.comments(decision["pr"])
        saved = _saved_feedback(pr_comments)
        _, state = read_state(pr_comments)
        inputs["checks"] = {
            "results": saved.get("checks"),
            "required": required_input(saved.get("required")),
        }
        inputs["discussion"]["said"] = people(gh, decision)
        host["merge_moved_base"] = _after_failed_checks(decision, pr_comments)
        if decision.get("conflicts"):
            # GitHub's view: git's merge may be clean where GitHub still sees a conflict.
            host["reported_conflict"] = is_conflicting(gh, decision["pr"]) is True
        kept = evidence(saved, decision, results)
        evidence_found["results"] = {**kept, "limit": RESULTS_LIMIT_TEXT} if kept else None
        change = {
            "id": str(decision["pr"]),
            "version": str(saved.get("head") or decision.get("head") or ""),
        }
        inputs["checks"]["diagnose"] = diagnosis(decision, saved)
        host["state"] = for_prompt(
            decision["issue"],
            change,
            state,
            under_way={
                "auto": bool(decision.get("auto")),
                "diagnosis": bool(inputs["checks"]["diagnose"]),
                "note": decision.get("note") or "",
            },
        )
        inputs["discussion"]["change"] = entries(pr_comments)
        if decision.get("requirements") and decision.get("pr"):
            # The host marks the round, not the agent: only here may `already_done` count.
            host["carries_change"] = True
            asked = change_check_input(gh, decision, issue, comments, pr_comments, inputs)
            if asked:
                host["change_check"] = asked
    if evidence_found:
        inputs["evidence"] = evidence_found
    return inputs, host


def change_check_input(gh, decision, issue, comments, pr_comments, inputs):
    """What the change check of a fix round that carries a change of requirements reads
    (`change_check.prompt`), or None when the round may not run it: the issue's number and
    title, the plan's current criteria and each comment that the round carries, with its login
    and link. The round carries the changes from `requirementsChanged.since` up to its `next`,
    when it has one, which is what the engine drops on `noChangeAsked`. The check runs only when
    every one of them is a writer's plain comment: an edit of the issue, of the plan or of a
    comment is a change by nature. The texts are redacted, hold no marker opening and mention no
    one (`host._requirement_entries`). An item state or GitHub that cannot be read gives None,
    which counts the comments as a change, so the round runs."""
    from . import item_state
    from .host import _requirement_entries

    number = decision["issue"]
    try:
        _, doc = item_state.read(gh, number)
        record = (doc or {}).get("requirementsChanged") or {}
        if not record.get("since"):
            return None
        found = _requirement_entries(
            gh, number, comments, pr_comments, record["since"], decision["pr"]
        )
    except (GitHubError, item_state.StateError, item_state.Edited):
        return None
    limit = parse_iso(record.get("next"))
    if record.get("next") and limit is None:
        return None
    found = [entry for entry in found if limit is None or entry[0] < limit]
    if not found or any(entry[4] != "commented" for entry in found):
        return None
    redact = Redactor()
    comments_found = []
    for _, _, login, link, _, text in found:
        body = text.removeprefix(f"commented {link}:").strip()
        comments_found.append({"login": login, "link": link, "text": body})
    return {
        "number": number,
        "title": inert_markers(redact(issue["title"])),
        "criteria": inert_markers([redact(item) for item in inputs["item"].get("criteria") or []]),
        "comments": comments_found,
    }


def plan_check_input(gh, decision, issue, comments, plan):
    """What the change check of a plan that autopilot starts again only because of comments
    reads (`change_check.prompt`), or None when the plan may not run it: `stage` is `plan`, and
    the issue's number and title, the criteria of the latest plan `plan` and each comment since
    the run comment of the plan run that posted it, with its login and link. That run comment is
    the newest one of a plan before `plan`, and `plan` itself when none is found. It starts
    there, not at the plan, since a comment made while that plan ran, which that plan never
    held, can start this re-plan too.

    It runs only when every one of them is a collaborator's plain comment: an edit of the issue
    or of a comment in that span is a change by nature, and so is one of the plan. The texts are
    redacted, hold no marker opening and mention no one. A comment of someone who cannot write
    now, or that GitHub cannot read, gives None, which lets the plan run."""
    from .autopilot import _commented_after, _counts, changed_after, unmentioned
    from .state import run_comments

    number = decision["issue"]
    since = next(
        (
            comment
            for comment, run in reversed(list(run_comments(comments)))
            if comment["id"] < plan["id"] and run.get("command") == "plan"
        ),
        plan,
    )
    try:
        if plan_edit(gh, comments) or changed_after(gh, number, comments, since):
            return None
        said = _commented_after(comments, since)
        if not said or not all(_counts(gh, (c.get("user") or {}).get("login")) for c in said):
            return None
    except GitHubError:
        return None
    redact = Redactor()
    found = [
        {
            "login": (comment.get("user") or {}).get("login") or "",
            "link": comment.get("html_url") or "",
            "text": unmentioned(inert_markers(redact(comment.get("body") or ""))),
        }
        for comment in said
    ]
    return {
        "stage": "plan",
        "number": number,
        "title": inert_markers(redact(issue["title"])),
        "criteria": inert_markers([redact(box[3]) for box in criteria_boxes([plan["body"]])]),
        "comments": found,
    }


def _empty(item):
    """The state document of an item before anything happened to it, at revision 1: the
    document that the prompt call carries the earlier rounds in."""
    return {
        "schemaVersion": 8,
        "revision": 1,
        "item": item,
        "itemKind": "change",
        "state": "new",
        "change": None,
        "observed": None,
        "attention": None,
        "hold": False,
        "waits": [],
        "pending": [],
        "actors": {"plan": "engine", "change": "engine", "review": "engine"},
        "plan": None,
        "rounds": {
            "started": 0,
            "counted": 0,
            "conflicts": 0,
            "signatures": [],
            "findings": [],
            "criteria": [],
            "checklist": [],
        },
        "used": {
            "tokens": {"input": 0, "cached": 0, "output": 0},
            "seconds": 0,
            "since": None,
        },
        "asked": [],
        "parts": [],
        "policies": {},
        "recentEvents": [],
    }


def history(record):
    """The fix rounds and the last review of the pull request's state comment `record`, as the
    engine keeps them in `rounds`: {fixes, lastReview}, each only when the record holds one."""
    found = {}
    fixes = [fix for fix in map(_fix, record.get("fixes") or []) if fix]
    if fixes:
        found["fixes"] = fixes[-MOST["fixes"] :]
    last = _last_review(record.get("last_review"))
    if last:
        found["lastReview"] = last
    return found


def for_prompt(item, change, record, fix=None, under_way=None):
    """The state document that the prompt call reads the earlier rounds from, for the work
    item `item` whose change is `change`, {id, version} or None, on the pull request's state
    comment `record`. It holds the change and the history only. With `fix`, this run's fix
    round, in the state comment's form {auto, summary, note, cause}, the history ends with it as
    the newest record: the round that a review after it follows. With `under_way`, the fix
    round that the prompt is for, {auto, diagnosis, note}, the state holds it as `rounds.fixRound`
    in the state `fixing`, as the engine keeps a round until its agent returns."""
    doc = _empty(str(item))
    doc["change"] = change
    record = record if isinstance(record, dict) else {}
    if fix:
        rounds = [
            entry.get("round")
            for entry in [*(record.get("fixes") or []), record.get("last_review")]
            if isinstance(entry, dict)
        ]
        number = max([n for n in map(_number, rounds) if n is not None], default=0) + 1
        record = {**record, "fixes": [*(record.get("fixes") or []), {**fix, "round": number}]}
    doc["rounds"].update(history(record))
    if under_way:
        doc["state"] = "fixing"
        doc["rounds"]["fixRound"] = {
            "auto": bool(under_way["auto"]),
            "diagnosis": bool(under_way["diagnosis"]),
            "note": _history_text(under_way.get("note"), "note"),
        }
    return doc


def _number(value):
    """`value` when it is an integer that is not a boolean, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _history_text(value, kind):
    """A text of the state comment's record as the engine keeps it of the history."""
    return clip_text(value if isinstance(value, str) else "", HISTORY[kind])


def _fix(item):
    """One fix round of the state comment's record as the engine keeps it (`rounds.fixes`), or
    None for one that names no round."""
    if not isinstance(item, dict) or _number(item.get("round")) is None:
        return None
    fix = {
        "round": item["round"],
        "auto": item.get("auto") is True,
        "diagnosis": item.get("diagnosis") is True,
        "note": _history_text(item.get("note"), "note"),
        "summary": _history_text(item.get("summary"), "summary"),
        "cause": _history_text(item.get("cause"), "cause"),
    }
    if isinstance(item.get("failing"), list):
        fix["failing"] = [
            {
                "name": clip(entry.get("name") or "", "check"),
                "signature": _history_text(entry.get("signature"), "signature"),
            }
            for entry in item["failing"]
            if isinstance(entry, dict)
        ][: MOST["fixFailing"]]
    if isinstance(item.get("conflicts"), list):
        fix["conflicts"] = [
            clip(name, "path") for name in item["conflicts"] if isinstance(name, str)
        ][: MOST["fixFailing"]]
    return fix


def _last_review(item):
    """The last review of the state comment's record as the engine keeps it
    (`rounds.lastReview`), or None for one that names no round, version or verdict the protocol
    knows."""
    if not isinstance(item, dict) or _number(item.get("round")) is None:
        return None
    head, verdict = item.get("head"), item.get("verdict")
    if not isinstance(head, str) or verdict not in ("approve", "request_changes"):
        return None
    found = [
        entry
        for entry in item.get("findings") or []
        if isinstance(entry, dict) and entry.get("severity") in ("blocking", "suggestion")
    ]
    review = {
        "round": item["round"],
        "version": head,
        "verdict": verdict,
        "findings": [
            {
                "severity": entry["severity"],
                "location": clip(
                    protocol.finding_location(
                        entry["file"] if isinstance(entry.get("file"), str) else "",
                        _number(entry.get("line")) or 0,
                    ),
                    "location",
                ),
                "body": _history_text(entry.get("body"), "body"),
            }
            for entry in found[: MOST["findings"]]
        ],
    }
    left_out = _number(item.get("left_out"))
    if left_out and left_out > 0:
        review["leftOut"] = left_out
    return review


def keep_texts(files, folder):
    """Write the whole texts that a prompt names, each `{path, text}`, before the agent
    reads them. Each path must be inside `folder`, the prompt's folder for texts, or none is
    written (docs/engine-prompt.md#the-prompt)."""
    files = list(files)
    root = Path(folder).resolve()
    for item in files:
        if not Path(item["path"]).resolve().is_relative_to(root):
            raise ValueError(f"{item['path']} is not in {folder}")
    for item in files:
        path = Path(item["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(item["text"], encoding="utf-8")


def gather(
    gh,
    decision,
    stage=None,
    fix_result=None,
    results=None,
    ci=None,
    cfg=None,
    workflow="",
):
    """Context for an agent stage, as `record` gives it. `stage` defaults to the decision's
    action; the review stage also gets the previous review round, with `fix_result` from
    this run's fix. A fix round also gets the failing checks' result files, which the agent
    job downloaded into the folder `results`. With `ci` and `cfg`, a plan, implement or fix
    round also gets the evidence of the CI runs the issue names, downloaded into the folder
    `ci`, other than runs of NexKit's own workflow, the file `workflow`.

    The agent step writes the prompt from this record with one `prompt` call."""
    stage = stage or decision["action"]
    inputs, host = fetch(gh, decision, stage, fix_result, results, ci, cfg, workflow)
    return record(stage, inputs, host)


def record(stage, inputs, host):
    """What the context step hands the agent step: what `fetch` fetched (`inputs`, and the
    `state` document) and the fields that the agent and publish steps read: `title`,
    `person`, `replan` (a plan that revises an earlier one), `untrusted`, `change_check` (the
    comments that a fix round or a re-plan carries, when every one is a plain comment),
    `carries_change` (a fix round that autopilot started to carry a writer's change of
    requirements onto the pull request), `merge_moved_base`,
    `reported_conflict` (a conflict round: whether GitHub reports the pull request as conflicting),
    `linked.read`, `ci_evidence`, `diagnose`, `previous_head` (the version the last review
    read, for a person's pull request or a review of one), `merged` (a review's merge of
    the base branch) and `pull_head` (the review's read of the pull request's head, for an open
    pull request of the repository, which the agent step compares with its checkout)."""
    item = inputs["item"]
    state = host.get("state")
    found = {
        "inputs": inputs,
        "state": state,
        "title": item.get("title") or "",
        "person": bool(item.get("person")),
        "replan": stage == "plan" and (inputs.get("previous_plan") or {}).get("text") is not None,
    }
    if host.get("untrusted"):
        found["untrusted"] = host["untrusted"]
    if host.get("change_check"):
        found["change_check"] = host["change_check"]
    if host.get("carries_change"):
        found["carries_change"] = True
    if "merge_moved_base" in host:
        found["merge_moved_base"] = host["merge_moved_base"]
    if "reported_conflict" in host:
        found["reported_conflict"] = host["reported_conflict"]
    if "read" in host:
        found["linked"] = {"read": host["read"]}
    if stage in ("plan", "implement", "fix") and "ci" in host:
        # The raw record, with each run's `passed_since` and the folder, which the agent and
        # publish steps read; the prompt gets `ci_input` of it.
        found["ci_evidence"] = host["ci"]
    if stage == "fix":
        found["diagnose"] = list((inputs.get("checks") or {}).get("diagnose") or [])
    last = ((state or {}).get("rounds") or {}).get("lastReview")
    if last and (item.get("person") or (stage == "review" and item.get("change"))):
        found["previous_head"] = last["version"]
    if host.get("pull_head"):
        found["pull_head"] = host["pull_head"]
    merged = (inputs.get("diff") or {}).get("merged") or {}
    if stage == "review" and item.get("change") and not item.get("person") and merged.get("base"):
        found["merged"] = {
            "head": merged.get("head"),
            "base": merged["base"],
            "conflicts": merged.get("conflicts") or [],
        }
    return found
