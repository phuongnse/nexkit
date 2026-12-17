"""`nexkit status`: the open NexKit work in a repository and what each item waits for.

Read-only. States come from the hidden markers in NexKit's comments (run comments, plan
comments) and from GitHub's own pull request data, never from the text shown to people.
"""

from __future__ import annotations

import copy
import json
import textwrap
from concurrent.futures import ThreadPoolExecutor

from . import autopilot, item_state
from .config import DEFAULTS
from .github import GitHubError
from .maintain import is_retry
from .report import READY
from .route import issue_from_branch
from .snapshot import Snapshot
from .state import (
    CONTINUED,
    FAILURE,
    NOTHING_DONE,
    PAUSED,
    RUNNING,
    SUCCESS,
    ci_wait_reason,
    is_bot,
    latest_plan,
    plan_profile,
    run_comments,
)

MERGES = 5
# Why a pull request waits as `split_waiting`, until `_split_waits_for` finds the issue above.
SPLIT_WAIT = "its merge waits for the re-plan of a split issue above it"
WORKERS = 8
# The outcome of a pull request closed because its base branch already held its change.
ON_BASE = "already_on_base"
# The round started the next one by itself, which is queued or running.
QUEUED = {"auto_fix", "conflict_fix", "retry", "branch_updated", "head_moved", "superseded"}


def _runs(comments):
    """[(comment, run)] for NexKit's run comments, oldest first."""
    return list(run_comments(comments))


def _link(comment):
    return comment.get("html_url") or ""


def issue_item(issue, comments, open_pulls):
    """The status of an open issue that NexKit worked on, or None."""
    number = issue["number"]
    runs = [(c, run) for c, run in _runs(comments) if "command" in run]
    plan = latest_plan(comments)
    item = {"number": number, "title": issue.get("title", ""), "url": issue.get("html_url", "")}
    if plan:
        record = plan_profile(plan) or {}
        item["plan"] = {"url": _link(plan), "profile": record.get("profile")}
    if not runs:
        if not plan:
            return None
        return {**item, "state": "planned", "link": _link(plan)}
    comment, run = runs[-1]
    item.update(link=_link(comment), run=run.get("url"), command=run.get("command"))
    status, command = run.get("status"), run.get("command")
    handed_on = number in open_pulls and autopilot.in_pull_request(run)
    if run.get("attention") and not handed_on and status != CONTINUED:
        item["attention"] = run["attention"]
    if handed_on:
        # `/nexkit go` paused on its pull request's review, or waits to run it again, or
        # carries on there: the pull request's own item says what it needs.
        item.update(state="in_pull_request", pull=open_pulls[number])
    elif status in (RUNNING, CONTINUED):
        # A continued run's command runs again in a run that has not posted yet.
        item["state"] = "planning" if command == "plan" else "implementing"
    elif is_retry(run):
        # Its command runs again after a transient error, once its wait has passed.
        item.update(state="retrying", retry_at=run["resume"].get("at"))
        item.pop("attention", None)
    elif status == PAUSED:
        item["state"] = "paused"
        item["resume_at"] = (run.get("resume") or {}).get("at")
    elif status != SUCCESS:
        item["state"] = "failed"
        item.setdefault("attention", autopilot.failed_reason(command))
    elif command == "plan":
        item.update(state="planned", link=(item.get("plan") or {}).get("url") or item["link"])
    elif number in open_pulls:
        item.update(state="in_pull_request", pull=open_pulls[number])
        item.pop("attention", None)  # the pull request's own item says what it needs
    else:
        item["state"] = "implemented"
    return item


def _meaningful(rounds):
    """The latest round that says something about the pull request: a round that found
    nothing to merge does not."""
    for comment, run in reversed(rounds):
        if run.get("outcome") not in NOTHING_DONE:
            return comment, run
    return rounds[-1]


def pull_state(run, conflicting):
    """A pull request's state from its latest round and GitHub's mergeability."""
    status, outcome = run.get("status"), run.get("outcome")
    if is_retry(run):
        return "retrying"
    if status in (RUNNING, CONTINUED) or outcome in QUEUED:
        return "running"
    if status == PAUSED:
        return "paused"
    if conflicting:
        return "conflicting"
    if status == FAILURE:
        return "blocked" if outcome == "agent_blocked" else "failed"
    if outcome in ("ready", "merge_refused", "merge_waiting"):
        return outcome
    if outcome in ("merge_issue_closed", autopilot.UNTRUSTED_MERGE, autopilot.PULL_CLOSED):
        # Checks and review passed, and a person decides the merge.
        return "ready"
    if outcome in (autopilot.CI_WAITING, autopilot.SPLIT_WAITING):
        return "waiting"
    if outcome == autopilot.HELD:
        return "held"
    if outcome is None:
        # Rounds from releases before outcomes were recorded.
        passed = run.get("checks") == "passed" and run.get("verdict") == "approve"
        return "ready" if passed else "failing"
    return "failing"


def pull_item(pull, comments, cfg, stored=None):
    """The status of an open NexKit pull request. `stored` is the state document of its
    issue, whose `rounds.conflicts` says whether the automatic conflict rounds are used up;
    without one, nothing is counted as used."""
    number = pull["number"]
    rounds = [(c, run) for c, run in _runs(comments) if "round" in run]
    mergeable = pull.get("mergeable")
    item = {
        "number": number,
        "issue": issue_from_branch(pull["head"]["ref"]),
        "title": pull.get("title", ""),
        "url": pull.get("html_url", ""),
        "conflicting": mergeable is False,
    }
    if not rounds:
        item["state"] = "conflicting" if mergeable is False else "failing"
        return item
    comment, run = rounds[-1]
    _, meaningful = _meaningful(rounds)
    state = pull_state(meaningful if run.get("status") == SUCCESS else run, mergeable is False)
    item.update(
        state=state,
        round=run.get("round"),
        trigger=run.get("trigger"),
        link=_link(comment),
        run=run.get("url"),
    )
    if state == "paused":
        item["resume_at"] = (run.get("resume") or {}).get("at")
    if state == "retrying":
        item["retry_at"] = run["resume"].get("at")
    if state == "waiting" and meaningful.get("outcome") == autopilot.SPLIT_WAITING:
        item.update(waits_for=None, reason=SPLIT_WAIT)
    elif state == "waiting":
        wait = meaningful.get("ci_wait") or {}
        item.update(waits_for=wait.get("bug"), reason=ci_wait_reason(wait))
    attention = (meaningful if run.get("status") == SUCCESS else run).get("attention")
    used = (
        int(((stored or {}).get("rounds") or {}).get("conflicts") or 0)
        >= cfg["conflicts"]["max_rounds"]
    )
    base = pull["base"]["ref"]
    fix = "comment `/nexkit fix` on it, with any rule the conflict needs"
    if state == "conflicting" and not cfg["conflicts"]["auto_resolve"]:
        why = "with `conflicts.auto_resolve` off, NexKit starts no round to resolve conflicts"
        attention = autopilot.person(fix, f"it conflicts with `{base}`, and {why}")
    elif state == "conflicting" and used:
        why = f"it conflicts with `{base}`, and its automatic conflict rounds are used up"
        attention = autopilot.person(fix, why)
    elif state in ("running", "retrying", "conflicting"):
        attention = None
    elif meaningful.get("outcome") == autopilot.PULL_CLOSED and run.get("status") == SUCCESS:
        attention = autopilot.person(*autopilot.REOPENED)
    elif not attention and state in ("failed", "blocked"):
        attention = autopilot.person(
            "read the last round's comment for why, then post its command again",
            "the last round failed",
        )
    elif not attention and state == "ready" and not cfg["merge"]["auto"]:
        attention = READY
    if attention:
        item["attention"] = attention
    return item


def _split_waits_for(gh, cfg, item):
    """Names the open issue above whose re-plan the pull request `item` waits for, by the walk
    that the merge makes (`autopilot.split_above`). With none moving, the next sweep merges it.
    A read that fails leaves the reason in words, and without autopilot, which alone retries
    a split wait, nothing is read."""
    if not autopilot.takes(cfg) or item.get("issue") is None:
        return
    try:
        above = autopilot.split_above(gh, cfg, gh.issue(item["issue"]))
    except GitHubError:
        return
    if above is None:
        item["reason"] = "nothing above it moves now, so the next autopilot sweep merges it"
    else:
        why = f"its merge waits until the re-plan of #{above} above it has ended"
        item.update(waits_for=above, reason=why)


def _workflow_state(gh, record):
    if record.get("error"):
        return "not started"
    if not record.get("run_id"):
        return "unknown"
    try:
        run = gh.workflow_run(record["run_id"])
    except Exception:  # noqa: BLE001 - a missing run must not stop the listing
        return "unknown"
    return run.get("conclusion") or run.get("status") or "unknown"


def merge_item(gh, pull, comments):
    """A pull request NexKit merged, with the state of each after-merge workflow."""
    rounds = [run for _, run in _runs(comments) if "round" in run]
    merged = next((run for run in reversed(rounds) if run.get("outcome") == "merged"), None)
    by_nexkit = merged is not None or is_bot((pull.get("merged_by") or {}).get("login"))
    if not by_nexkit:
        return None
    workflows = [
        {"workflow": r.get("workflow"), "url": r.get("url"), "state": _workflow_state(gh, r)}
        for r in (merged or {}).get("after_merge") or []
    ]
    return {
        "number": pull["number"],
        "issue": issue_from_branch(pull["head"]["ref"]),
        "title": pull.get("title", ""),
        "url": pull.get("html_url", ""),
        "merged_at": pull.get("merged_at"),
        "workflows": workflows,
    }


def closed_item(pull, comments):
    """A pull request NexKit closed without merging because its base branch already held
    its change, or None for one closed otherwise."""
    rounds = [run for _, run in _runs(comments) if "round" in run]
    closing = next((run for run in reversed(rounds) if run.get("outcome") == ON_BASE), None)
    if closing is None:
        return None
    return {
        "number": pull["number"],
        "issue": issue_from_branch(pull["head"]["ref"]),
        "title": pull.get("title", ""),
        "url": pull.get("html_url", ""),
        "closed_at": pull.get("closed_at"),
        "outcome": ON_BASE,
        "commit": closing.get("on_base"),
    }


def _nexkit_pull(gh, pull):
    head = pull.get("head") or {}
    repo = (head.get("repo") or {}).get("full_name")
    return issue_from_branch(head.get("ref")) is not None and repo == gh.repository


def _stored_state(gh, pull):
    """The state document of the issue that pull request `pull` belongs to, or None when it has
    none or it cannot be read."""
    issue = issue_from_branch(pull["head"]["ref"])
    if issue is None:
        return None
    try:
        return item_state.find(gh.comments(issue))[1]
    except (item_state.Edited, item_state.StateError):
        return None


def collect(gh, cfg=None, merges=MERGES, workers=WORKERS, progress=None, batch=True):
    """Everything `nexkit status` shows, as a JSON-serialisable dict. It reads GitHub once
    through a `Snapshot`, the open issues and pull requests in batches, saying how far it
    got through `progress(text)`; `batch=False` reads it all as sweeps do, item by item."""
    # Without a valid configuration, the defaults: status reads only what NexKit does itself.
    cfg = cfg or copy.deepcopy(DEFAULTS)
    if batch and not isinstance(gh, Snapshot):
        gh = Snapshot(gh).load(progress)
    say = progress or (lambda text: None)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        listed = list(gh.open_issues())
        pulls = [p for p in gh.list_pulls("open") if _nexkit_pull(gh, p)]
        ended = [p for p in gh.list_pulls("closed", limit=100) if _nexkit_pull(gh, p)]
        closed = sorted(
            (p for p in ended if p.get("merged_at")), key=lambda p: p["merged_at"], reverse=True
        )
        unmerged = sorted(
            (p for p in ended if not p.get("merged_at")),
            key=lambda p: p.get("closed_at") or "",
            reverse=True,
        )[: merges * 2]
        pull_numbers = {p["number"] for p in pulls}
        issues = [
            i
            for i in listed
            if "pull_request" not in i and i["number"] not in pull_numbers and i.get("comments", 1)
        ]
        open_pulls = {issue_from_branch(p["head"]["ref"]): p["number"] for p in pulls}
        # Pull details hold `mergeable`; GitHub may still be working it out (null).
        details = pool.map(lambda p: {**p, **gh.pull(p["number"])}, pulls)
        pull_comments = pool.map(lambda p: gh.comments(p["number"]), pulls)
        issue_comments = pool.map(lambda i: gh.comments(i["number"]), issues)
        pull_states = pool.map(lambda p: _stored_state(gh, p), pulls)
        pull_items = [
            pull_item(p, c, cfg, stored=s)
            for p, c, s in zip(details, pull_comments, pull_states, strict=True)
        ]
        issue_items = [
            issue_item(i, c, open_pulls) for i, c in zip(issues, issue_comments, strict=True)
        ]
        candidates = closed[: merges * 2]
        if isinstance(gh, Snapshot):
            gh.read_comments(p["number"] for p in [*candidates, *unmerged])
        merge_details = pool.map(lambda p: {**p, **gh.pull(p["number"])}, candidates)
        merge_comments = pool.map(lambda p: gh.comments(p["number"]), candidates)
        merge_items = [
            merge_item(gh, p, c) for p, c in zip(merge_details, merge_comments, strict=True)
        ]
        closed_comments = pool.map(lambda p: gh.comments(p["number"]), unmerged)
        closed_items = [closed_item(p, c) for p, c in zip(unmerged, closed_comments, strict=True)]
        say(f"read {len(candidates) + len(unmerged)} closed pull requests")
    for item in pull_items:
        if item["state"] == "waiting" and item.get("reason") == SPLIT_WAIT:
            _split_waits_for(gh, cfg, item)
    issue_items = sorted((i for i in issue_items if i), key=lambda i: i["number"])
    pull_items.sort(key=lambda p: p["number"])
    needs = [
        {"number": item["number"], "kind": kind, "reason": item["attention"]}
        for kind, items in (("issue", issue_items), ("pull_request", pull_items))
        for item in items
        if item.get("attention")
    ]
    data = {
        "repository": gh.repository,
        "issues": issue_items,
        "pull_requests": pull_items,
        "recent_merges": [m for m in merge_items if m][:merges],
        "recent_closed": [c for c in closed_items if c][:merges],
        "needs_person": needs,
    }
    if cfg.get("autopilot", {}).get("enabled"):
        say("looking at what the next autopilot sweep does")
        data["autopilot"] = autopilot_item(gh, cfg)
        _autopilot_needs(data)
        problem = data["autopilot"].get("dependabot")
        if problem:
            reason = f"autopilot.dependabot opens no issues: {problem}"
            data["needs_person"].append({"number": None, "kind": "setting", "reason": reason})
    return data


def _autopilot_needs(data):
    """List every issue that autopilot says waits for a person under what needs a person,
    with autopilot's reason, unless its pull request is listed there for the same one."""
    needs = data["needs_person"]
    for step in data["autopilot"]["issues"]:
        if step["state"] != "waits" or not step.get("person"):
            continue
        if any(
            item["number"] == step.get("pull") and item["reason"] == step["reason"]
            for item in needs
        ):
            continue
        entry = {"number": step["number"], "kind": "issue", "reason": step["reason"]}
        found = [
            i
            for i, item in enumerate(needs)
            if (item["kind"], item["number"]) == ("issue", step["number"])
        ]
        if found:
            needs[found[0]] = entry
        else:
            needs.append(entry)


def autopilot_item(gh, cfg):
    """What the next autopilot sweep would do with each issue in scope."""
    where, steps = autopilot.preview(gh, cfg)
    item = {
        "scope": where["name"],
        "max_parallel": cfg["autopilot"]["max_parallel"],
        "issues": [
            {
                key: step[key]
                for key in ("number", "title", "state", "reason", "command", "person", "pull")
                if key in step
            }
            for step in [*steps, *autopilot.left_out(gh, cfg)]
        ],
    }
    if cfg["autopilot"]["dependabot"]:
        # What is missing, as the last sweep found: only its token can tell.
        item["dependabot"] = autopilot.alerts_problem(gh, gh.default_branch())
    return item


def _lines(text, indent):
    """A reason as plain text shows it: a list it ends with goes on lines of their own,
    each indented to its item, without blank lines."""
    return f"\n{' ' * indent}".join(line for line in str(text).split("\n") if line.strip())


def _titled(prefix, title, tail="", width=50):
    """An item's prefix and title wrapped under the title's column, with `tail` after its end."""
    parts = textwrap.wrap(" ".join(str(title or "").split()), width) or [""]
    indent = " " * len(prefix)
    lines = [prefix + parts[0]] + [indent + part for part in parts[1:]]
    lines[-1] += tail
    return "\n".join(lines)


def render(data):
    """The plain text form: one line per item, then what needs a person."""
    lines = [f"NexKit status for {data['repository']}"]
    source = data.get("configuration")
    if source:
        where = (
            f"on `{source['branch']}`"
            if source["from"] == "default_branch"
            else "in this checkout (--local-config)"
        )
        lines.append(f"Configuration: {source['path']} {where}")
    lines += ["", "Issues"]
    for item in data["issues"]:
        detail = ""
        if item["state"] == "planned" and (item.get("plan") or {}).get("profile"):
            detail = f" (profile {item['plan']['profile']})"
        elif item["state"] == "in_pull_request":
            detail = f" (#{item['pull']})"
        elif item["state"] == "paused" and item.get("resume_at"):
            detail = f" (resumes after {item['resume_at']})"
        elif item["state"] == "retrying" and item.get("retry_at"):
            detail = f" (runs again after {item['retry_at']})"
        lines.append(
            _titled(
                f"  #{item['number']:<5} {item['state']:<16} ",
                item["title"],
                f"{detail}  {item.get('link') or item['url']}",
            )
        )
    if not data["issues"]:
        lines.append("  none")
    lines += ["", "Pull requests"]
    for item in data["pull_requests"]:
        detail = f" round {item['round']} ({item['trigger']})" if item.get("round") else ""
        if item["state"] == "paused" and item.get("resume_at"):
            detail += f", resumes after {item['resume_at']}"
        if item["state"] == "retrying" and item.get("retry_at"):
            detail += f", runs again after {item['retry_at']}"
        if item["state"] == "waiting" and isinstance(item.get("waits_for"), int):
            detail += f", waits for #{item['waits_for']}"
        elif item["state"] == "waiting" and item.get("reason"):
            detail += f", {item['reason']}"
        lines.append(
            _titled(
                f"  #{item['number']:<5} {item['state']:<16} ",
                item["title"],
                f"{detail}  {item.get('link') or item['url']}",
            )
        )
    if not data["pull_requests"]:
        lines.append("  none")
    lines += ["", "Recent merges by NexKit"]
    for item in data["recent_merges"]:
        workflows = ", ".join(f"{w['workflow']}: {w['state']}" for w in item["workflows"])
        lines.append(
            _titled(
                f"  #{item['number']:<5} {item['merged_at']}  ",
                item["title"],
                f"  [{workflows}]" if workflows else "",
            )
        )
    if not data["recent_merges"]:
        lines.append("  none")
    if data.get("recent_closed"):
        lines += ["", "Recently closed by NexKit without merging"]
        for item in data["recent_closed"]:
            commit = f", brought by {item['commit'][:7]}" if item.get("commit") else ""
            lines.append(
                _titled(
                    f"  #{item['number']:<5} {item['outcome']:<16} ",
                    item["title"],
                    f"  (the base branch already holds its change{commit})  {item['url']}",
                )
            )
    if "autopilot" in data:
        pilot = data["autopilot"]
        limit = pilot["max_parallel"]
        limit = f", at most {limit} at once" if limit else ""
        lines += ["", f"Autopilot: {pilot['scope']}{limit}"]
        for item in pilot["issues"]:
            action = (
                f"start /nexkit {item['command']}" if item["state"] == "start" else item["state"]
            )
            lines.append(
                _titled(
                    f"  #{item['number']:<5} {action:<16} ",
                    item["title"],
                    "  " + _lines(item["reason"], 9),
                )
            )
        if not pilot["issues"]:
            lines.append("  no open issues")
    lines += ["", "Needs a person"]
    for item in data["needs_person"]:
        number = f"#{item['number']:<5}" if item["number"] else " " * 6
        lines.append(f"  {number} {_lines(item['reason'], 9)}")
    if not data["needs_person"]:
        lines.append("  nothing")
    return "\n".join(lines)


def to_json(data):
    return json.dumps(data, indent=2)
