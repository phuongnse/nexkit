"""`nexkit status`: the open NexKit work in a repository and what each item waits for.

Read-only. Each item's state, hold and waits come from the state comment of its issue, as the
engine stored it (`### NexKit state`); status words them and decides nothing. GitHub's own pull
request data adds what the engine cannot hold, such as a conflict. The round and run comments give
only links, round numbers and the after-merge workflows, never a state or a reason.
"""

from __future__ import annotations

import copy
import json
import textwrap
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from . import autopilot, host, item_state, scaffold
from .config import DEFAULTS
from .github import GitHubError
from .route import issue_from_branch
from .snapshot import Snapshot
from .state import is_bot, latest_plan, plan_profile, run_comments
from .usage import parse_iso

MERGES = 5
WORKERS = 8
# The outcome of a pull request closed because its base branch already held its change.
ON_BASE = "already_on_base"


def _runs(comments):
    """[(comment, run)] for NexKit's run comments, oldest first."""
    return list(run_comments(comments))


def _link(comment):
    return comment.get("html_url") or ""


def _shown(doc):
    """The state, hold and waits that the engine stored in `doc`, copied as they are. An item with
    no state document has no state, no hold and no waits."""
    if doc is None:
        return {"state": None, "hold": False, "waits": []}
    return {
        "state": doc["state"],
        "hold": bool(doc.get("hold")),
        "waits": [
            {"for": w["for"], "until": w.get("until"), "on": w.get("on")}
            for w in doc.get("waits") or []
        ],
    }


def issue_item(issue, comments, open_pulls, doc=None):
    """The status of an open issue that NexKit worked on, or None. Its state comes from `doc`,
    the issue's stored state document."""
    number = issue["number"]
    runs = [(c, run) for c, run in _runs(comments) if "command" in run]
    plan = latest_plan(comments)
    item = {"number": number, "title": issue.get("title", ""), "url": issue.get("html_url", "")}
    if plan:
        record = plan_profile(plan) or {}
        item["plan"] = {"url": _link(plan), "profile": record.get("profile")}
    if not runs and not plan:
        return None
    if runs:
        comment, run = runs[-1]
        item.update(link=_link(comment), run=run.get("url"), command=run.get("command"))
    else:
        item["link"] = _link(plan)
    if number in open_pulls:
        item["pull"] = open_pulls[number]
    return {**item, **_shown(doc)}


def pull_item(pull, comments, doc=None):
    """The status of an open NexKit pull request. Its state comes from `doc`, the stored state
    document of its issue, and what it needs from a person from the stored attention
    (`collect`). Its round comment gives the round's number, trigger and links."""
    rounds = [(c, run) for c, run in _runs(comments) if "round" in run]
    item = {
        "number": pull["number"],
        "issue": issue_from_branch(pull["head"]["ref"]),
        "title": pull.get("title", ""),
        "url": pull.get("html_url", ""),
        "conflicting": pull.get("mergeable") is False,
        **_shown(doc),
    }
    if rounds:
        comment, run = rounds[-1]
        item.update(
            round=run.get("round"),
            trigger=run.get("trigger"),
            link=_link(comment),
            run=run.get("url"),
        )
    return item


def _split_waits_for(gh, cfg, item, doc, attended):
    """Names the open issue above whose re-plan the pull request `item` waits for, by the walk
    that the merge makes (`autopilot.split_above`), when its stored state is `ready` or
    `accepting` with no reason for a person (`attended` is false). It sets nothing when nothing
    above moves. A read that fails sets nothing, and without autopilot, which alone retries a
    split wait, nothing is read."""
    if not autopilot.takes(cfg) or doc is None or attended or item.get("issue") is None:
        return
    if doc["state"] not in ("ready", "accepting"):
        return
    try:
        above = autopilot.split_above(gh, cfg, gh.issue(item["issue"]))
    except GitHubError:
        return
    if above is not None:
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


def merge_item(gh, pull, comments, doc=None):
    """A pull request that the App merged, whose issue is stored as `accepted`, with the state of
    each after-merge workflow that its round recorded."""
    if doc is None or doc["state"] != "accepted":
        return None
    if not is_bot((pull.get("merged_by") or {}).get("login")):
        return None
    rounds = [run for _, run in _runs(comments) if "round" in run]
    merged = next((run for run in reversed(rounds) if "after_merge" in run), None)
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


def closed_item(pull, comments, doc=None):
    """A pull request closed without merging whose issue is stored as `noChange`, because its
    base branch already held its change, or None for one closed otherwise."""
    if doc is None or doc["state"] != "noChange":
        return None
    rounds = [run for _, run in _runs(comments) if "round" in run]
    closing = next((run for run in reversed(rounds) if "on_base" in run), None)
    return {
        "number": pull["number"],
        "issue": issue_from_branch(pull["head"]["ref"]),
        "title": pull.get("title", ""),
        "url": pull.get("html_url", ""),
        "closed_at": pull.get("closed_at"),
        "outcome": ON_BASE,
        "commit": (closing or {}).get("on_base"),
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


def _issue_state(comments):
    """The state document among `comments` of an issue, or None when it has none or someone
    but the App changed it."""
    try:
        return item_state.find(comments)[1]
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
        details = list(pool.map(lambda p: {**p, **gh.pull(p["number"])}, pulls))
        pull_comments = pool.map(lambda p: gh.comments(p["number"]), pulls)
        issue_comments = list(pool.map(lambda i: gh.comments(i["number"]), issues))
        pull_states = list(pool.map(lambda p: _stored_state(gh, p), pulls))
        issue_states = [_issue_state(c) for c in issue_comments]
        pull_items = [
            pull_item(p, c, d) for p, c, d in zip(details, pull_comments, pull_states, strict=True)
        ]
        issue_items = [
            issue_item(i, c, open_pulls, d)
            for i, c, d in zip(issues, issue_comments, issue_states, strict=True)
        ]
        # The state document of each item that waits where a person acts: a pull request's
        # issue on the pull request, any other issue on itself.
        documents = [
            (("pull_request", p["number"]), d, p) for p, d in zip(details, pull_states, strict=True)
        ] + [
            (("issue", i["number"]), d, None)
            for i, d in zip(issues, issue_states, strict=True)
            if i["number"] not in open_pulls
        ]
        candidates = closed[: merges * 2]
        if isinstance(gh, Snapshot):
            gh.read_comments(p["number"] for p in [*candidates, *unmerged])
            gh.read_comments(issue_from_branch(p["head"]["ref"]) for p in [*candidates, *unmerged])
        merge_details = pool.map(lambda p: {**p, **gh.pull(p["number"])}, candidates)
        merge_comments = pool.map(lambda p: gh.comments(p["number"]), candidates)
        merge_states = pool.map(lambda p: _stored_state(gh, p), candidates)
        merge_items = [
            merge_item(gh, p, c, d)
            for p, c, d in zip(merge_details, merge_comments, merge_states, strict=True)
        ]
        closed_comments = pool.map(lambda p: gh.comments(p["number"]), unmerged)
        closed_states = pool.map(lambda p: _stored_state(gh, p), unmerged)
        closed_items = [
            closed_item(p, c, d)
            for p, c, d in zip(unmerged, closed_comments, closed_states, strict=True)
        ]
        say(f"read {len(candidates) + len(unmerged)} closed pull requests")
    issue_items = sorted((i for i in issue_items if i), key=lambda i: i["number"])
    pull_items.sort(key=lambda p: p["number"])
    words = {}
    for key, doc, pull in documents:
        if doc is None:
            continue
        # The reason the engine stored, or that of a pending action that waits for a person.
        attention = doc.get("attention") or next(
            (a for a in doc.get("pending") or [] if a.get("kind") == "needPerson"), None
        )
        if attention:
            base = pull["base"]["ref"] if pull else None
            words[key] = host.attention_words(
                attention, doc, pull=pull and pull["number"], base=base
            )
    for kind, items in (("issue", issue_items), ("pull_request", pull_items)):
        for item in items:
            if (kind, item["number"]) in words:
                item["attention"] = words[kind, item["number"]]
    stored = {p["number"]: d for p, d in zip(details, pull_states, strict=True)}
    for item in pull_items:
        _split_waits_for(
            gh, cfg, item, stored[item["number"]], ("pull_request", item["number"]) in words
        )
    needs = [
        {"number": number, "kind": kind, "reason": reason}
        for (kind, number), reason in sorted(
            words.items(), key=lambda w: (w[0][0] != "issue", w[0][1])
        )
    ]
    data = {
        "repository": gh.repository,
        "issues": issue_items,
        "pull_requests": pull_items,
        "recent_merges": [m for m in merge_items if m][:merges],
        "recent_closed": [c for c in closed_items if c][:merges],
        "needs_person": needs,
    }
    schedule = schedule_item(gh)
    if schedule:
        data["schedule"] = schedule
        if schedule["problem"]:
            reason = schedule["problem"]
            data["needs_person"].append({"number": None, "kind": "workflow", "reason": reason})
    if cfg.get("autopilot", {}).get("enabled"):
        say("looking at what the next autopilot sweep does")
        data["autopilot"] = autopilot_item(gh, cfg)
        _autopilot_needs(data)
        problem = data["autopilot"].get("dependabot")
        if problem:
            reason = f"autopilot.dependabot opens no issues: {problem}"
            data["needs_person"].append({"number": None, "kind": "setting", "reason": reason})
    return data


def schedule_item(gh, now=None):
    """The state of the NexKit workflow and of its newest scheduled run, with the problem
    when there is one, or None when GitHub cannot say."""
    name = scaffold.WORKFLOW_NAME
    try:
        found = gh.workflow(name)
        branch = gh.default_branch()
        text = gh.file_text(scaffold.WORKFLOW_PATH, branch)
        runs = gh.workflow_runs(name, branch, 1, event="schedule")
    except GitHubError:
        return None
    if not isinstance(found, dict):
        return None
    last = scaffold.github_time(runs[0].get("created_at")) if runs else None
    ok, message = scaffold.schedule_finding(
        gh.repository,
        found.get("state"),
        last,
        scaffold.github_time(found.get("created_at")),
        scaffold.schedule_every(text or ""),
        now or datetime.now(UTC),
    )
    return {
        "workflow": name,
        "state": found.get("state"),
        "last_scheduled_run": runs[0].get("created_at") if runs else None,
        "problem": None if ok else message,
    }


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


def _wait_details(item, now):
    """What an item's stored waits and hold say, in words. A timed wait whose end has passed
    at `now` is due since then, never one that "runs again after" a time that has passed."""
    found = []
    for wait in item.get("waits") or []:
        kind, until, on = wait["for"], wait.get("until"), wait.get("on")
        ends = parse_iso(until)
        if kind in ("time", "usageLimit", "githubLimit") and ends is not None and ends <= now:
            found.append(f"due since {until}")
        elif kind == "time":
            found.append(f"runs again after {until}" if until else "runs again later")
        elif kind == "usageLimit":
            found.append(f"resumes after {until}" if until else "resumes after the usage limit")
        elif kind == "githubLimit":
            found.append(
                f"waits for GitHub's rate limit until {until}"
                if until
                else "waits for GitHub's rate limit"
            )
        elif kind in ("baseFailure", "blocker"):
            found.append(f"waits for #{on}" if on else "waits for another issue")
        elif kind == "parts":
            found.append("waits for its parts")
        elif kind == "requiredChecks":
            found.append(
                f"waits for required checks until {until}" if until else "waits for required checks"
            )
        else:
            found.append("waits to start")
    if item.get("hold"):
        found.append("held by a label")
    return found


def _in_brackets(details):
    """The details of an issue line, in brackets, or nothing."""
    return f" ({', '.join(details)})" if details else ""


def render(data, now=None):
    """The plain text form: one line per item, then what needs a person. `now` is the clock
    that tells a wait whose end passed (`_wait_details`), the current time when None."""
    now = now or datetime.now(UTC)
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
        details = []
        if item.get("pull"):
            details.append(f"#{item['pull']}")
        if (item.get("plan") or {}).get("profile"):
            details.append(f"profile {item['plan']['profile']}")
        details += _wait_details(item, now)
        lines.append(
            _titled(
                f"  #{item['number']:<5} {item['state'] or 'no state':<16} ",
                item["title"],
                f"{_in_brackets(details)}  {item.get('link') or item['url']}",
            )
        )
    if not data["issues"]:
        lines.append("  none")
    lines += ["", "Pull requests"]
    for item in data["pull_requests"]:
        details = []
        if item.get("round"):
            details.append(f"round {item['round']} ({item['trigger']})")
        details += _wait_details(item, now)
        if item.get("conflicting"):
            details.append("conflicts with its base branch")
        if isinstance(item.get("waits_for"), int):
            details.append(f"waits for #{item['waits_for']}")
        lines.append(
            _titled(
                f"  #{item['number']:<5} {item['state'] or 'no state':<16} ",
                item["title"],
                f"{' ' + ', '.join(details) if details else ''}  {item.get('link') or item['url']}",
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
                    f"  #{item['number']:<5} {ON_BASE:<16} ",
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
