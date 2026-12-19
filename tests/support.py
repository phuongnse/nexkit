"""Shared fixtures: an in-memory GitHub, temporary git repositories and a fake Claude CLI."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from nexkit import agent, context
from nexkit.agent import interpret
from nexkit.config import validate
from nexkit.engine import prompt
from nexkit.github import DOWNLOAD_LIMIT, GitHub, GitHubError, log_end
from nexkit.runtimes import RUNTIMES
from nexkit.runtimes.base import Launch, Runtime
from nexkit.runtimes.claude_code import ClaudeReader
from nexkit.state import RUN_FIELDS, RUN_PATTERN, render_run, use_app

# The Claude agent that `nexkit init` declares.
CLAUDE = {
    "claude": {
        "runtime": "claude-code",
        "provider": "anthropic",
        "oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN",
    }
}


# The App that `nexkit init` names.
APP = {
    "slug": "nexkit-acme",
    "app_id_secret": "NEXKIT_APP_ID",
    "private_key_secret": "NEXKIT_APP_PRIVATE_KEY",
}


# Who NexKit writes as, in every test.
BOT_LOGIN = f"{APP['slug']}[bot]"
use_app(BOT_LOGIN)


def with_claude(raw):
    """`raw` with the Claude agent declared next to the agents it has."""
    return {**raw, "agents": {**CLAUDE, **raw.get("agents", {})}}


# The prompts' parts as a round writes them, from the engine (`nexkit/engine/prompt.py`) and
# what the GitHub host gives it.


def prompt_texts(
    gh,
    decision,
    stage=None,
    fix_result=None,
    results=None,
    ci=None,
    cfg=None,
    workflow="",
    texts=None,
    printed=None,
):
    """The texts of a stage's prompt that come from GitHub, as the engine writes them
    (`prompt.texts`) from what `context.gather` fetched: the shape that `gather` gave before
    the agent step wrote the prompt. A text the prompt shortens goes whole to the folder
    `texts`, as the agent step writes it. The lines that `gather` prints go to `printed` when a
    test passes one to read them, and nowhere else."""
    out = io.StringIO() if printed is None else printed
    with contextlib.redirect_stdout(out):
        record = context.gather(gh, decision, stage, fix_result, results, ci, cfg, workflow)
    shelf = prompt.Shelf(Path(texts).resolve() if texts else None)
    item = record["inputs"]["item"]
    words = agent.prompt_words(item["id"], item.get("change"))
    # The workspace is the host's, which the round adds beside what `gather` fetched.
    inputs = {
        **record["inputs"],
        "workspace": {"text": agent.WORKSPACE_TEXT, "version_length": 7},
    }
    out = prompt.texts(stage or decision["action"], inputs, shelf, record["state"], words)
    if shelf.folder:
        context.keep_texts(
            ({"path": path, "text": text} for path, text in shelf.files.items()), shelf.folder
        )
    if "ci_evidence" in record:
        # As the host keeps it, not as the prompt call takes it (`context.ci_input`).
        out["ci_evidence"] = record["ci_evidence"]
    if record.get("untrusted"):
        out["untrusted"] = record["untrusted"]
    if out.get("linked") is not None:
        out["linked"]["read"] = record["linked"]["read"]
    if "merge_moved_base" in record:
        out["merge_moved_base"] = record["merge_moved_base"]
    return out


def build_prompt(stage, texts, cfg, extra=None):
    """A stage's prompt from the texts `context.gather` wrote, with the round's own in
    `extra`, as `engine.prompt.finish` builds it."""
    inputs = {"workspace": agent.workspace(cfg)}
    words = prompt.template_words(agent.prompt_words(texts.get("issue"), texts.get("pr")))
    return prompt.build(
        stage, {**words, **texts}, prompt.settings(inputs, agent.policies(cfg, stage)), extra
    )


def previous_round(repo, texts, base):
    """The review prompt's section about the previous review round."""
    since = agent.since_review(repo, texts, base)
    return prompt.previous_round(texts, base, since, agent.WORKSPACE_TEXT)


def evidence_text(found):
    """The fix prompt's section about the failing checks' result files."""
    return prompt.evidence_text(
        {**found, "limit": context.RESULTS_LIMIT_TEXT} if found else found,
        agent.prompt_words(None),
    )


def ci_evidence_text(found):
    """The plan, implement and fix prompts' section about the CI runs the issue names."""
    return prompt.ci_evidence_text(
        context.ci_input(found) if found else found, context.KEEPS["ci"], agent.prompt_words(None)
    )


def feedback(gh, decision, comments):
    """The fix prompt's feedback from what NexKit recorded on the pull request and what
    collaborators said on its head."""
    saved = context._saved_feedback(comments)
    people = context.people(gh, decision)
    return prompt.feedback(
        saved.get("checks"),
        context.required_input(saved.get("required")),
        saved.get("review"),
        people,
        words=agent.prompt_words(decision.get("issue"), decision.get("pr")),
    )


def outside_plan(pull):
    """What the implementation agent did outside the plan, from the pull request's text."""
    return prompt.outside_plan(context.outside_section(pull))


def play_steps(gh, cfg, workflow="nexkit.yml", ref="main", alerts=None, since=0):
    """Run the `step` dispatches in `gh.dispatches[since:]`, as the pipeline runs them: each
    through `route` and `maintain`. They leave `gh.dispatches` once played. Returns the lines
    of each run, in the order of the dispatches."""
    from nexkit.maintain import maintain
    from nexkit.route import route

    sent = [d for d in gh.dispatches[since:] if d["inputs"]["command"] == "step"]
    gh.dispatches[since:] = [d for d in gh.dispatches[since:] if d["inputs"]["command"] != "step"]
    played = []
    for dispatch in sent:
        decision = route(gh, "workflow_dispatch", {}, dispatch["inputs"])
        played.append(maintain(gh, decision, cfg, workflow=workflow, ref=ref, alerts=alerts))
    return played


def play_sweep(gh, cfg, workflow="nexkit.yml", ref="main", closed=None, busy=None, alerts=None):
    """Play a sweep and the `step` runs it sent (see `play_steps`). Returns the sweep's lines,
    with each `Sent a step to #n` line replaced by the lines of that run."""
    from nexkit import autopilot

    before = len(gh.dispatches)
    lines = autopilot.sweep(gh, cfg, workflow, ref, closed, busy, alerts)
    runs = iter(play_steps(gh, cfg, workflow, ref, alerts, before))
    found = []
    for line in lines:
        found += next(runs) if line.startswith("Sent a step to #") else [line]
    return found


def play_resume(gh, cfg, now=None, workflow="nexkit.yml", ref="main"):
    """Play the run that resumes paused commands and the `step` runs it sent: each through
    `route` and `maintain`, as the item's queue runs them. They leave `gh.dispatches` once
    played. Returns (lines, upcoming) of `resume_paused`, with each `Sent a resume step to`
    line replaced by the lines of that run."""
    from nexkit.maintain import RESUME_SENT, resume_one, resume_paused
    from nexkit.route import route

    before = len(gh.dispatches)
    lines, upcoming = resume_paused(gh, workflow, ref, now, cfg)
    sent = [d for d in gh.dispatches[before:] if d["inputs"]["command"] == "step"]
    gh.dispatches[before:] = [d for d in gh.dispatches[before:] if d["inputs"]["command"] != "step"]
    runs = []
    for dispatch in sent:
        decision = route(gh, "workflow_dispatch", {}, dispatch["inputs"])
        runs.append(
            resume_one(gh, cfg, decision["number"], decision["comment"], workflow, ref, now=now)
        )
    runs = iter(runs)
    found = []
    for line in lines:
        found += next(runs) if line.startswith(RESUME_SENT) else [line]
    return found, upcoming


# The real `datetime` class. `clock` patches the name `datetime` in the modules, so its own base
# time must not read the patched name.
REAL_DATETIME = datetime


@contextlib.contextmanager
def clock(at=None, *modules):
    """While it runs, every module of `nexkit` and `tests`, and the modules named in `modules`
    (a script is `__main__`), read one clock for `datetime.now`. It yields the `Clock` class, whose
    `move` lets time pass: the time that `now` gives moves on by what `move` adds. Its base is `at`,
    or the real time when `at` is None, so that the same events play the same in every run when a
    test gives `at`."""

    class Clock(REAL_DATETIME):
        """`datetime`, whose `now` is its base time plus what `move` has added."""

        moved = timedelta(0)

        @classmethod
        def move(cls, step):
            cls.moved += step

        @classmethod
        def now(cls, tz=None):
            if at is None:
                return REAL_DATETIME.now(tz) + cls.moved
            base = at + cls.moved
            return base.astimezone(tz) if tz else base.replace(tzinfo=None)

    names = [
        name
        for name, module in list(sys.modules.items())
        if (name.split(".")[0] in ("nexkit", "tests") or name in modules)
        and getattr(module, "datetime", None) is REAL_DATETIME
    ]
    with contextlib.ExitStack() as stack:
        for name in names:
            stack.enter_context(mock.patch.object(sys.modules[name], "datetime", Clock))
        yield Clock


def frozen_clock(at, *modules):
    """`clock` with a base time `at`: the time moves on only as the test moves it."""
    return clock(at, *modules)


def installed_clock():
    """The Clock that a `clock` patched in, or None."""
    found = getattr(sys.modules.get("nexkit.autopilot"), "datetime", None)
    return found if hasattr(found, "move") else None


# What a stage's agent gives that fits its result schema, so that the host stores the round's
# agent result, as GitHub's publish job does (`host.round_published`).
FIX_OUTPUT = {"status": "done", "summary": "Fixed.", "checks_run": []}
IMPLEMENT_OUTPUT = {**FIX_OUTPUT, "changes": ["Add it."], "testing": "Ran make test."}


def make_config(**overrides):
    raw = {"checks": [{"name": "test", "run": "true"}], "github_app": APP, **overrides}
    return validate(with_claude(raw))


PROFILES = {
    "standard": {
        "when": "Clear spec, one layer.",
        "stages": {"plan": {"model": "opus"}, "implement": {"model": "sonnet"}},
    },
    "hard": {
        "when": "Touches security or storage.",
        "stages": {
            "plan": {"model": "fable", "timeout_minutes": 40},
            "implement": {"model": "opus"},
            "review": {"model": "fable", "effort": "max"},
        },
    },
}


def profile_config(**overrides):
    """A configuration with the `standard` and `hard` profiles."""
    return make_config(profiles=PROFILES, default_profile="standard", **overrides)


def interpret_claude(
    stage,
    event=None,
    *,
    minutes=5,
    timed_out=False,
    stderr="",
    last_text="",
    returncode=0,
    stream=(),
    **kw,
):
    """Interpret a Claude Code run that ended with the result `event` (None: no result) and
    whose last message from Claude Code itself was `last_text`. `stream` holds the events
    that came before."""
    reader = ClaudeReader()
    for raw in stream:
        reader.events(raw)
    if last_text:
        content = [{"type": "text", "text": last_text}]
        reader.events(
            {"type": "assistant", "message": {"model": "<synthetic>", "content": content}}
        )
    if event is not None:
        reader.events({"type": "result", **event})
    run = {"seconds": 1.0, "timed_out": timed_out}
    outcome = reader.outcome(returncode, stderr)
    return interpret(stage, run, outcome, minutes, label="Claude", **kw)


# The calls of `nexkit.github.GitHub`: every public method it defines.
API = frozenset(n for n, v in vars(GitHub).items() if callable(v) and not n.startswith("_"))


class Stopping:
    """A `FakeGitHub` that fails one call of NexKit's code. `at` is `(method, n)`: the n-th call
    (from 0) of that `GitHub` method that a module of `nexkit` makes raises `error`, before it has
    any effect on the fake. With `everything`, every call of a module of `nexkit` raises `error`,
    until `recover` is called, as GitHub refuses every call while its rate limit holds. `calls`
    lists the names of those calls in order. A test's own reads never count or fail, and any
    other attribute, set or read, goes to the fake."""

    def __init__(self, fake, at=None, error=None, everything=False):
        values = (("fake", fake), ("at", at), ("error", error), ("calls", []))
        for name, value in (*values, ("everything", everything)):
            object.__setattr__(self, name, value)

    def recover(self):
        """GitHub answers again: no call fails any more."""
        object.__setattr__(self, "everything", False)

    def __getattr__(self, name):
        target = getattr(self.fake, name)
        if name not in API:
            return target

        def call(*args, **kwargs):
            caller = sys._getframe(1).f_globals.get("__name__", "")
            if caller.startswith("nexkit."):
                self.calls.append(name)
                if self.everything or (name, self.calls.count(name) - 1) == self.at:
                    raise self.error
            return target(*args, **kwargs)

        return call

    def __setattr__(self, name, value):
        setattr(self.fake, name, value)


class FakeGitHub:
    def __init__(self, repository="acme/app"):
        self.repository = repository
        self.roles = {"alice": "write", "olivia": "admin", "bob": "read"}
        self.editors = {}
        self.alerts = []  # the open Dependabot alerts
        self.alerts_error = None
        self.edits = {}  # issue number -> (login, time) of each change to its text or title
        # issue number -> (login, text, time) of each revision of its text, oldest first, as
        # `issue_revisions` reads them: the first is the text its author wrote.
        self.revisions = {}
        self.issues = {}
        self.issue_comments = defaultdict(list)
        self.pulls = {}
        self.events = defaultdict(list)  # issue number -> its events, as the issue events API lists
        self.pr_reviews = defaultdict(list)
        self.pr_review_comments = defaultdict(list)
        self.created_reviews = []
        self.statuses = []
        self.dispatches = []
        self.merged = []
        self.updated = []  # (number, head) for each update of a branch
        self.reactions = []
        self.merge_error = None
        self.dispatch_errors = {}
        # Errors that reading an item's comments raises, by number.
        self.comments_errors = {}
        # Errors that reading a pull request or its reviews raises, by number.
        self.pull_errors = {}
        self.reviews_errors = {}
        self.close_errors = {}
        # Issues that another request closes as NexKit tries to: GitHub closes them and
        # answers NexKit's close with its 422.
        self.closed_by_other = set()
        self.update_errors = {}
        self.updates = []  # (number, milestone, labels) for each update_issue
        self.parents = {}  # sub-issue number -> parent number
        self.blockers = defaultdict(list)  # issue number -> numbers of issues that block it
        self.open_milestones = []
        self.workflow_history = {}  # workflow file -> its runs, oldest first
        self.workflow_states = {}  # workflow file -> GitHub's workflow object
        self.jobs = {}  # run id, or (run id, attempt) -> jobs
        self.attempts = {}  # (run id, attempt) -> conclusion; others: the run's own
        self.annotations = {}  # job id -> its annotations
        self.commit_checks = {}  # commit sha -> its check runs
        self.logs = {}  # job id -> its log, as bytes
        self.log_limit = DOWNLOAD_LIMIT  # what a job's log keeps of its end, as GitHub's does
        self.run_artifact_list = {}  # run id -> its artifacts
        self.zips = {}  # artifact id -> its zip, as bytes
        self.named_artifacts = {}  # artifact name -> its artifacts of the repository, newest first
        self.loaded_reads = []  # what each `load_reads` read, as JSON
        self.calls = []  # ("attempt" or "jobs", run id, attempt) for each attempt read
        # (calls left, reset) of the App's core rate limit; None: plenty, as nothing set it
        self.rate = None
        self.reruns = []
        self.branches = {}
        self.required = set()  # names of the checks that pull requests must pass
        # Whether those are all of them: False when the token may not read classic protection.
        self.required_complete = True
        self.contexts = {}  # pull request number -> its required checks, as GraphQL lists them
        self.delete_on_merge = False  # the repository's `delete_branch_on_merge`
        self.deleted = []  # each branch deleted
        self.delete_error = None
        self.runs = {}
        self.on_base = set()  # heads of pull requests that change no file against their base
        self.compares = {}  # (base, head) -> GitHub's comparison, for any other
        # branch -> shas of its commits, oldest first, for the branches a test seeds here:
        # each merge into one adds a commit, and a comparison counts them.
        self.history = {}
        self.closers = {}  # issue number -> sha of the commit that closed it
        self.own_commits = {}  # pull request number -> its commits, oldest first
        self.commit_files = {}  # commit sha -> the files it changed
        self.path_history = {}  # path -> shas of the commits that changed it, newest first
        self.dispatch_runs = {}
        self.strict = False  # whether the base branch's rules want pull requests up to date
        self.cancelled = []  # each workflow run cancelled
        self.cancel_error = None
        self.rules = []  # the base branch's ruleset rules, each {type, parameters}
        self.review_states = {}  # pull request number -> {draft, decision, unresolved}
        self.files = {}  # path -> its text on the base branch
        self.files_at = {}  # (path, ref) -> its text at that ref, before `files`
        self.pr_files = {}  # pull request number -> the files it changes
        self.repo_settings = {"default_branch": "main", "allow_squash_merge": True}
        self.labeled = []  # (number, labels) for each add_labels
        self._next = 1000

    def _id(self):
        self._next += 1
        return self._next

    # fixtures -------------------------------------------------------------------

    def add_issue(
        self,
        number,
        title="Add a feature",
        body="Please add it.",
        state="open",
        reason=None,
        user="alice",
        milestone=None,
        labels=(),
    ):
        self.issues[number] = {
            "number": number,
            "title": title,
            "body": body,
            "state": state,
            "state_reason": reason,
            "user": {"login": user},
            "milestone": {"number": milestone} if milestone else None,
            "labels": [{"name": label} for label in labels],
            "id": 90000 + number,
        }
        return self.issues[number]

    def round_comment(self, number, round, head, checks, text="", **fields):
        """A NexKit round comment, as `report` leaves it."""
        run = {
            **fields,
            "round": round,
            "trigger": "fix",
            "status": "success",
            "url": f"https://github.com/acme/app/actions/runs/{round}",
            "head": head,
            "checks": checks,
            "verdict": "approve",
        }
        return self.comment(number, render_run(run, text))

    def human_comment(
        self, number, body, login="alice", association="COLLABORATOR", at="2026-01-01T00:00:00Z"
    ):
        id_ = self._id()
        comment = {
            "id": id_,
            "body": body,
            "user": {"login": login, "type": "User"},
            "author_association": association,
            "created_at": at,
            "html_url": f"https://github.com/{self.repository}/issues/{number}#issuecomment-{id_}",
        }
        self.issue_comments[number].append(comment)
        return comment

    def label_event(self, number, label, action="labeled", at="2026-01-01T00:00:00Z"):
        """A `labeled` or `unlabeled` event of an issue, as the issue events API lists it."""
        event = {
            "id": self._id(),
            "event": action,
            "label": {"name": label},
            "created_at": at,
            "actor": {"login": "alice", "type": "User"},
        }
        self.events[number].append(event)
        return event

    def add_pull(self, number, issue, head_sha="a" * 40, branch=None, state="open", repo=None):
        branch = branch or f"nexkit/issue-{issue}"
        self.pulls[number] = {
            "number": number,
            "state": state,
            "head": {
                "ref": branch,
                "sha": head_sha,
                "repo": {"full_name": repo or self.repository},
            },
            "base": {"ref": "main"},
            "mergeable": True,
        }
        self.issues[number] = {
            "number": number,
            "title": "PR",
            "body": "",
            "state": state,
            "pull_request": {},
        }
        return self.pulls[number]

    # API surface used by nexkit -------------------------------------------------------

    def role(self, user):
        return self.roles.get(user, "none")

    def user(self, login):
        return {"login": login, "id": 4242}

    def can_write(self, user):
        return self.role(user) in {"admin", "maintain", "write"}

    def default_branch(self):
        return "main"

    def issue(self, number):
        if number not in self.issues:
            raise GitHubError(404, "Not Found")
        return self.issues[number]

    def comments(self, number):
        if number in self.comments_errors:
            raise self.comments_errors[number]
        return list(self.issue_comments[number])

    def issue_events(self, number):
        return list(self.events[number])

    def issue_comment(self, comment_id):
        for number, comments in self.issue_comments.items():
            for comment in comments:
                if comment["id"] == comment_id:
                    url = f"https://api.github.com/repos/{self.repository}/issues/{number}"
                    return {**comment, "issue_url": url}
        raise GitHubError(404, "Not Found")

    def parent_issue(self, number):
        parent = self.parents.get(number)
        return self.issues[parent] if parent else None

    def sub_issues(self, number):
        return [self.issues[n] for n, parent in self.parents.items() if parent == number]

    def blocked_by(self, number):
        return [self.issues[n] for n in self.blockers[number]]

    def blocking(self, number):
        return [self.issues[n] for n, found in self.blockers.items() if number in found]

    def labeled_without_milestone(self, label):
        return [
            issue
            for issue in self.issues.values()
            if issue["state"] == "open"
            and not issue.get("milestone")
            and label in [item["name"] for item in issue.get("labels") or []]
        ]

    def labeled_issues(self, label):
        return [
            issue
            for issue in sorted(self.issues.values(), key=lambda i: i["number"])
            if issue["state"] == "open"
            and "pull_request" not in issue
            and label in [item["name"] for item in issue.get("labels") or []]
        ]

    def add_labels(self, number, labels):
        issue = self.issues[number]
        names = [item["name"] for item in issue.get("labels") or []]
        issue["labels"] = [{"name": n} for n in dict.fromkeys([*names, *labels])]
        self.labeled.append((number, list(labels)))

    def add_blocked_by(self, number, blocker_id):
        self.blockers[number].append(blocker_id - 90000)

    def milestones(self):
        found = []
        for milestone in self.open_milestones:
            issues = [
                i
                for i in self.issues.values()
                if (i.get("milestone") or {}).get("number") == milestone["number"]
            ]
            open_issues = sum(i["state"] == "open" for i in issues)
            closed = len(issues) - open_issues
            found.append({**milestone, "open_issues": open_issues, "closed_issues": closed})
        return found

    def add_milestone(self, number, title=None, due_on=None):
        self.open_milestones.append(
            {"number": number, "title": title or f"M{number}", "due_on": due_on}
        )

    def latest_closed_issue(self, milestone):
        closed = [
            i
            for i in self.issues.values()
            if i["state"] == "closed" and (i.get("milestone") or {}).get("number") == milestone
        ]
        return max(closed, key=lambda i: (i.get("closed_at") or "", i["number"]), default=None)

    def scoped_issues(self, milestone=None):
        found = []
        for issue in self.issues.values():
            if issue["state"] != "open":
                continue
            if milestone is not None and (issue.get("milestone") or {}).get("number") != milestone:
                continue
            found.append(issue)
        return sorted(found, key=lambda i: i["number"])

    def create_issue(self, title, body, milestone=None, labels=()):
        number = max([*self.issues, *self.pulls, 0]) + 1
        issue = self.add_issue(
            number, title, body, user=BOT_LOGIN, milestone=milestone, labels=labels
        )
        issue["id"] = 90000 + number
        self._touch(number)
        return issue

    def update_issue(self, number, milestone=None, labels=()):
        if number in self.update_errors:
            raise self.update_errors[number]
        self.updates.append((number, milestone, list(labels)))
        issue = self.issues[number]
        if milestone is not None:
            issue["milestone"] = {"number": milestone}
        if labels:
            issue["labels"] = [{"name": label} for label in labels]
        return issue

    def add_sub_issue(self, number, child_id):
        self.parents[child_id - 90000] = number

    def close_pull(self, number):
        self.pulls[number]["state"] = "closed"
        self.issues[number]["state"] = "closed"

    def close_issue(self, number, reason="completed"):
        if number in self.close_errors:
            raise self.close_errors[number]
        if number in self.closed_by_other and self.issues[number]["state"] == "open":
            self.issues[number].update(state="closed", state_reason="completed")
            self._touch(number)
            raise GitHubError(
                422,
                '{"message":"Validation Failed","errors":[{"message":"This issue was closed '
                'by another request. Reload it and try again."}]}',
            )
        closed_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.issues[number].update(state="closed", state_reason=reason, closed_at=closed_at)
        self._touch(number)
        return self.issues[number]

    def recent_comments(self, since, limit=2000):
        found = []
        for number, comments in self.issue_comments.items():
            for comment in comments:
                # A comment without `updated_at`, as tests add them, counts as updated now.
                if since and comment.get("updated_at", since) < since:
                    continue
                url = f"https://api.github.com/repos/{self.repository}/issues/{number}"
                found.append({**comment, "issue_url": url})
        return found[::-1]

    @staticmethod
    def _check_run_marker(body):
        """Fail on a run marker that holds a field outside `state.RUN_FIELDS`."""
        match = RUN_PATTERN.search(body)
        if match:
            unknown = sorted(set(json.loads(base64.b64decode(match.group(1)))) - RUN_FIELDS)
            if unknown:
                raise AssertionError(f"run marker with fields not in state.RUN_FIELDS: {unknown}")

    def comment(self, number, body):
        self._check_run_marker(body)
        comment = {
            "id": self._id(),
            "body": body,
            "user": {"login": BOT_LOGIN, "type": "Bot"},
            "author_association": "NONE",
            "created_at": "2026-01-01T00:00:00Z",
            "html_url": f"https://github.com/{self.repository}/issues/{number}#c",
        }
        self.issue_comments[number].append(comment)
        self._touch(number)
        return comment

    def comment_revisions(self, comment):
        """The edit history of `comment` as (login, text, edited_at), oldest first: its
        `revisions` when a test sets them, else one revision, as its author wrote it."""
        if "revisions" in comment:
            return list(comment["revisions"])
        return [(comment["user"]["login"], comment["body"], comment.get("created_at"))]

    def update_comment(self, comment_id, body):
        self._check_run_marker(body)
        for comments in self.issue_comments.values():
            for comment in comments:
                if comment["id"] == comment_id:
                    comment["body"] = body
                    # GitHub moves `updated_at` with each edit.
                    comment["updated_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                    return comment
        raise KeyError(comment_id)

    def react(self, comment_id, content="eyes"):
        self.reactions.append((comment_id, content))

    def pull(self, number):
        if number in self.pull_errors:
            raise self.pull_errors[number]
        return self.pulls[number]

    def open_pulls(self, branch):
        return [
            p for p in self.pulls.values() if p["head"]["ref"] == branch and p["state"] == "open"
        ]

    def open_issues(self):
        return [i for i in self.issues.values() if i["state"] == "open"]

    def rate_limit(self):
        return self.rate

    def list_pulls(self, state="open", limit=1000):
        return [p for p in self.pulls.values() if state == "all" or p["state"] == state]

    def issue_editors(self, number, stamp=None):
        return self.editors.get(number, [])

    def dependabot_alerts(self, severities):
        if self.alerts_error:
            raise self.alerts_error
        return [a for a in self.alerts if a["security_advisory"]["severity"] in severities]

    def issue_edits(self, number, stamp=None):
        return list(self.edits.get(number, []))

    def issue_closer(self, number):
        return self.closers.get(number)

    def issue_revisions(self, number):
        if "pull_request" in self.issues.get(number, {}):
            # GraphQL's `issue(number:)` answers a pull request's number with NOT_FOUND.
            raise GitHubError(404, "Could not resolve to an Issue")
        return list(self.revisions.get(number, []))

    def edit_issue(self, number, body, login="alice", at="2026-01-01T00:00:00Z"):
        """`login` changes an issue's text to `body` at `at`, as GitHub keeps the edit: the
        revision of the text before it (the author's, the first time), the new revision, and
        the edit that vouching reads."""
        issue = self.issues[number]
        if number not in self.revisions:
            author = (issue.get("user") or {}).get("login") or "alice"
            self.revisions[number] = [(author, issue.get("body") or "", issue.get("created_at"))]
        self.revisions[number].append((login, body, at))
        self.edits.setdefault(number, []).append((login, at))
        issue["body"] = body
        self._touch(number)

    def rewrite_issue(self, number, title, body):
        """The App changes an issue's title and text, as GitHub keeps it: a `renamed` event when
        the title changes, and the revision of the text (`edit_issue`)."""
        if title != self.issues[number]["title"]:
            self.rename_issue(number, title, login=BOT_LOGIN)
        self.edit_issue(number, body, login=BOT_LOGIN)
        return self.issues[number]

    def edit_comment(self, comment, body, login=None, at="2026-01-01T00:00:00Z"):
        """`login`, the comment's author by default, changes `comment`'s text to `body` at `at`,
        as GitHub keeps the edit: the first time it seeds the comment's `revisions` with the
        text its author wrote, then it adds the new revision, and the comment's `updated_at`
        moves, which `comment_revisions` of the real client reads to find a changed comment."""
        author = comment["user"]["login"]
        if "revisions" not in comment:
            comment["revisions"] = [(author, comment["body"], comment.get("created_at"))]
        comment["revisions"].append((login or author, body, at))
        comment["body"] = body
        comment["updated_at"] = at
        for number, comments in self.issue_comments.items():
            if comment in comments:
                self._touch(number)

    def rename_issue(self, number, title, login="alice", at="2026-01-01T00:00:00Z"):
        """`login` changes an issue's title to `title` at `at`: a `renamed` issue event."""
        issue = self.issues[number]
        event = {
            "id": self._id(),
            "event": "renamed",
            "actor": {"login": login, "type": "User"},
            "created_at": at,
            "rename": {"from": issue["title"], "to": title},
        }
        self.events[number].append(event)
        self.edits.setdefault(number, []).append((login, at))
        issue["title"] = title
        self._touch(number)
        return event

    def workflow_run(self, run_id):
        if run_id not in self.runs:
            raise GitHubError(404, "Not Found")
        return self.runs[run_id]

    def workflow(self, name):
        if name not in self.workflow_states:
            raise GitHubError(404, "Not Found")
        return self.workflow_states[name]

    def workflow_runs(self, workflow, branch, limit=5, event=None):
        found = [r for r in self.workflow_history.get(workflow, []) if r["head_branch"] == branch]
        if event:
            found = [r for r in found if r.get("event") == event]
        return found[::-1][:limit]

    def _run(self, run_id):
        for runs in self.workflow_history.values():
            for run in runs:
                if run["id"] == run_id:
                    return run
        return self.runs[run_id]

    def run_attempt(self, run_id, attempt):
        self.calls.append(("attempt", run_id, attempt))
        run = self._run(run_id)
        conclusion = self.attempts.get((run_id, attempt), run.get("conclusion"))
        return {**run, "run_attempt": attempt, "status": "completed", "conclusion": conclusion}

    def attempt_jobs(self, run_id, attempt):
        self.calls.append(("jobs", run_id, attempt))
        return list(self.jobs.get((run_id, attempt), self.jobs.get(run_id, [])))

    def check_runs(self, sha):
        return list(self.commit_checks.get(sha, []))

    def commit_statuses(self, sha):
        """As GitHub does, the latest status of each context."""
        latest = {s["context"]: s for s in self.statuses if s["sha"] == sha}
        return list(latest.values())

    def check_run_annotations(self, check_run_id):
        self.calls.append(("annotations", check_run_id))
        return list(self.annotations.get(check_run_id, []))

    def job_log(self, job_id):
        if job_id not in self.logs:
            raise GitHubError(410, "Gone")
        return log_end(self.logs[job_id], self.log_limit)

    def run_artifacts(self, run_id):
        return list(self.run_artifact_list.get(run_id, []))

    def artifacts(self, name, limit=10):
        return list(self.named_artifacts.get(name, []))[:limit]

    def load_reads(self, path):
        self.loaded_reads.append(json.loads(Path(path).read_text()))
        return True

    def save_reads(self, path):
        Path(path).write_text("{}")
        return True

    def artifact_zip(self, artifact_id, limit=64_000_000):
        self.calls.append(("artifact", artifact_id))
        return self.zips[artifact_id][: limit + 1]

    def cancel_run(self, run_id):
        if self.cancel_error:
            raise self.cancel_error
        self.cancelled.append(run_id)
        self.runs[run_id] = {"status": "completed", "conclusion": "cancelled"}

    def rerun_failed_jobs(self, run_id):
        self.reruns.append(run_id)

    def issues_by(self, creator, limit=100, state="all", since=None):
        # As GitHub does, the newest `limit` items, pull requests among them, then without
        # them. An issue without `updated_at`, as tests add them, counts as updated now.
        found = [
            i
            for i in self.issues.values()
            if (i.get("user") or {}).get("login") == creator
            and state in ("all", i["state"])
            and (not since or i.get("updated_at", since) >= since)
        ]
        found = sorted(found, key=lambda i: -i["number"])[:limit]
        return [i for i in found if "pull_request" not in i]

    def closed_issues(self, since, limit=100):
        # An issue without `updated_at`, as tests add them, counts as updated now.
        found = [
            i
            for i in self.issues.values()
            if i["state"] == "closed" and i.get("updated_at", since) >= since
        ]
        found = sorted(found, key=lambda i: -i["number"])[:limit]
        return [i for i in found if "pull_request" not in i]

    def _touch(self, number):
        """GitHub moves an issue's `updated_at` with each comment, edit and close."""
        if number in self.issues:
            self.issues[number]["updated_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def pulls_into(self, base):
        return [p for p in self.pulls.values() if p["state"] == "open" and p["base"]["ref"] == base]

    def branch_sha(self, branch):
        return self.branches.get(branch, "f" * 40)

    def required_checks(self, branch):
        return set(self.required), self.required_complete

    def required_contexts(self, number):
        return list(self.contexts.get(number, []))

    def wants_up_to_date(self, branch):
        if isinstance(self.strict, Exception):
            raise self.strict
        return self.strict

    def deletes_merged_branches(self):
        return self.delete_on_merge

    def settings(self):
        return dict(self.repo_settings)

    def file_text(self, path, ref):
        if (path, ref) in self.files_at:
            return self.files_at[(path, ref)]
        return self.files.get(path)

    def branch_rules(self, branch):
        return list(self.rules)

    def review_state(self, number):
        return {
            "draft": False,
            "decision": None,
            "unresolved": 0,
            **self.review_states.get(number, {}),
        }

    def pull_files(self, number):
        return list(self.pr_files.get(number, []))

    def delete_branch(self, branch):
        if self.delete_error:
            raise self.delete_error
        self.deleted.append(branch)
        self.branches.pop(branch, None)

    def branches_like(self, prefix):
        return [(n, sha) for n, sha in sorted(self.branches.items()) if n.startswith(prefix)]

    def head_pulls(self, branch):
        return [p for p in self.pulls.values() if p["head"]["ref"] == branch]

    def create_pull(self, title, head, base, body):
        number = max([*self.issues, *self.pulls, 0]) + 1
        pull = self.add_pull(number, int(head.rsplit("-", 1)[1]), branch=head)
        # As GitHub's pull requests have: a plan edit counts for the pull request when it was made
        # after the pull request opened (`autopilot.pull_plan_edit`).
        opened = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        pull.update(title=title, body=body, base={"ref": base}, created_at=opened)
        # GitHub lists a pull request among its author's issues.
        self.issues[number]["user"] = {"login": BOT_LOGIN}
        return pull

    def reviews(self, number):
        if number in self.reviews_errors:
            raise self.reviews_errors[number]
        return list(self.pr_reviews[number])

    def review_comments(self, number):
        return list(self.pr_review_comments[number])

    def create_review(self, number, commit_id, body):
        id_ = self._id()
        self.created_reviews.append({"id": id_, "pr": number, "commit_id": commit_id, "body": body})
        url = f"https://github.com/{self.repository}/pull/{number}#pullrequestreview-{id_}"
        # GitHub lists the App's own review too.
        self.pr_reviews[number].append(
            {
                "id": id_,
                "user": {"login": BOT_LOGIN, "type": "Bot"},
                "commit_id": commit_id,
                "body": body,
                "state": "COMMENTED",
                "submitted_at": "2026-01-01T00:00:00Z",
                "html_url": url,
            }
        )
        return {"id": id_, "html_url": url}

    def merge(self, number, sha, method="squash"):
        if isinstance(self.merge_error, list):
            # A refusal per try, in order; once none are left, the merge goes through.
            if self.merge_error:
                raise self.merge_error.pop(0)
        elif self.merge_error:
            raise self.merge_error
        pull = self.pulls.get(number)
        if pull is not None and pull["state"] != "open":
            raise GitHubError(405, "Pull Request is not mergeable")
        self.merged.append((number, sha, method))
        if pull is not None:
            # As GitHub does: the merge closes the pull request.
            pull.update(
                state="closed",
                merged=True,
                merged_at="2026-01-01T00:00:00Z",
                merged_by={"login": BOT_LOGIN},
            )
            self.issues[number]["state"] = "closed"
        commits = self.history.get(self.pulls.get(number, {}).get("base", {}).get("ref"))
        if commits is not None:
            commits.append(f"{len(commits) + 1:040x}")
        return {"merged": True, "sha": "d" * 40}

    def reopen(self, pr, issue):
        """Undo a merge of pull request `pr` and the close of `issue`, to merge it again."""
        self.pulls[pr].update(state="open", merged=False, merged_at=None, merged_by=None)
        self.issues[pr]["state"] = "open"
        self.issues[issue]["state"] = "open"

    def compare(self, base, head):
        if (base, head) in self.compares:
            return self.compares[(base, head)]
        if head in self.history:
            commits = self.history[head]
            if base not in commits:
                return {"status": "diverged", "ahead_by": 1, "behind_by": 1}
            ahead = len(commits) - 1 - commits.index(base)
            return {"status": "ahead" if ahead else "identical", "ahead_by": ahead, "behind_by": 0}
        files = [] if head in self.on_base else [{"filename": "app.py"}]
        return {"files": files, "commits": [], "merge_base_commit": {"sha": "c" * 40}}

    def pull_commits(self, number):
        return list(self.own_commits.get(number, []))

    def commit(self, sha):
        return {"sha": sha, "files": [{"filename": f} for f in self.commit_files.get(sha, [])]}

    def path_commits(self, sha, path):
        return [{"sha": found} for found in self.path_history.get(path, [])]

    def update_branch(self, number, sha):
        self.updated.append((number, sha))
        self.pulls[number]["head"]["sha"] = "e" * 40
        self.pulls[number].pop("mergeable_state", None)

    def set_status(self, sha, context, state, description, target_url=None):
        self.statuses.append(
            {
                "sha": sha,
                "context": context,
                "state": state,
                "description": description,
                "target_url": target_url,
            }
        )

    def dispatch(self, workflow, ref, inputs, run_details=False):
        if workflow in self.dispatch_errors:
            raise self.dispatch_errors[workflow]
        self.dispatches.append({"workflow": workflow, "ref": ref, "inputs": inputs})
        if run_details and workflow in self.dispatch_runs:
            return {"workflow_run_id": 1, "html_url": self.dispatch_runs[workflow]}
        return None

    def comments_matching(self, number, text):
        return [c for c in self.issue_comments[number] if text in c["body"]]

    def run_comments(self, number):
        """NexKit run comments, oldest first, each with its decoded marker as `run`."""
        found = []
        for comment in self.issue_comments[number]:
            match = RUN_PATTERN.search(comment["body"])
            if match and comment["user"]["login"] == BOT_LOGIN:
                found.append({**comment, "run": json.loads(base64.b64decode(match.group(1)))})
        return found


def saved_before_dispatch(gh, number):
    """Make each `gh.dispatch` of a round record whether the run comments of `number` already
    hold a `next` equal to its inputs, as D25 wants: the record first. A sweep's or a step's
    dispatch is left out. Returns the list it fills with `(inputs, recorded)`."""
    seen, real = [], gh.dispatch

    def dispatch(workflow, ref, inputs, run_details=False):
        if inputs["command"] not in ("autopilot", "step"):
            held = [row["run"].get("next") for row in gh.run_comments(number)]
            seen.append((dict(inputs), inputs in held))
        return real(workflow, ref, inputs, run_details=run_details)

    gh.dispatch = dispatch
    return seen


def store_fields(gh, number, **fields):
    """Write `fields` over the stored state of item `number`, at the next revision, as a test
    leaves the state that an earlier decision of the run would have stored. `rounds` adds to
    the stored counts instead of replacing them. Gives the stored document."""
    import copy

    from nexkit import item_state

    found = item_state.read(gh, number)
    doc = copy.deepcopy(found[1])
    doc["rounds"] = {**doc["rounds"], **fields.pop("rounds", {})}
    doc = {**doc, **fields, "revision": found[1]["revision"] + 1}
    assert item_state.write(gh, number, doc, found)
    return doc


def counted(gh, number):
    """The automatic fix rounds that count for item `number`: its stored `rounds.counted`, the
    engine's count, which is the only one there is (0 when nothing is stored)."""
    from nexkit import item_state

    doc = item_state.read(gh, number)[1]
    return doc["rounds"]["counted"] if doc else 0


def under_way(gh, number):
    """Whether item `number` has an automatic fix round under way that is not counted yet: its
    stored `rounds.toCount`."""
    from nexkit import item_state

    doc = item_state.read(gh, number)[1]
    return bool(doc and doc["rounds"].get("toCount"))


def store_steps(gh, cfg, number, events, policies=None):
    """Store the state that NexKit's own runs store after `events`, which the engine answers in
    turn on item `number`: the stored state, or the `created` first state (`host.created_state`)
    when none is stored. Each event goes through `host.step`. An `actionFinished`, `actionLost`
    or `actionStarted` whose `action` is a `(kind, stage)` tuple names the first pending action of
    that kind and stage in the state the events before it left; none pending fails the test. The
    result is written once, at the next revision (2 when nothing was stored), and it is given.
    `policies` default to the configuration's for the item."""
    from nexkit import host, item_state

    found = item_state.read(gh, number)
    state = found[1] if found[1] is not None else first_state(gh, cfg, number)
    if policies is None:
        policies = host.policies(cfg, host.item_profile(cfg, gh.comments(number)))
    for event in events:
        named = event.get("action")
        if event["kind"] in ("actionFinished", "actionLost", "actionStarted") and isinstance(
            named, tuple
        ):
            kind, stage = named
            ids = [
                action["id"]
                for action in state["pending"]
                if action["kind"] == kind and action.get("stage") == stage
            ]
            if not ids:
                raise AssertionError(f"#{number} has no pending {kind} of {stage} to answer.")
            event = {**event, "action": ids[0]}
        state = host.step(state, event, policies)["state"]
    doc = {**state, "revision": (found[1] or {"revision": 1})["revision"] + 1}
    assert item_state.write(gh, number, doc, found), f"#{number} cannot store its state"
    return doc


def _plan_started(gh, cfg, number, state):
    """The engine's answer to a request that starts a plan of item `number` on `state`, and the
    plan run that answer leaves. `state` is the stored state, or the `created` first state
    (`host.created_state`) when none is stored. A `new` item takes a `start`, as autopilot sends
    it. An item that waits for a person takes a `plan`, which the engine accepts from there.
    The test steps the engine itself, as `store_steps` does: NexKit's guard refuses a `created`
    step on a stored item. It raises `AssertionError` when the answer is not `planning` with one
    pending plan `runAgent`: an open blocker, a lower wave or a hold label keeps the item from
    planning."""
    from nexkit import host

    found = host.policies(cfg, host.item_profile(cfg, gh.comments(number)))
    what = "start" if state["state"] == "new" else "plan"
    fields = {"what": what, "by": None, "note": "", "plan": None, "title": state["title"]}
    name = f"{what}-{number}-{state['revision']}"
    answer = host.step(state, host._event("requested", number, None, name, **fields), found)
    runs = [
        action
        for action in answer["state"]["pending"]
        if action["kind"] == "runAgent" and action.get("stage") == "plan"
    ]
    assert answer["state"]["state"] == "planning" and len(runs) == 1, (
        f"#{number} does not plan on a start"
    )
    return answer["state"], runs[0]


def first_state(gh, cfg, number):
    """The first state of item `number` as it was before an open NexKit pull request counted as
    its change: with no change, whatever pull requests the fake holds. The helpers that store a
    plan's states start from it."""
    from nexkit import host

    pulls, gh.pulls = gh.pulls, {}
    try:
        return host.created_state(gh, cfg, number)
    finally:
        gh.pulls = pulls


def plan_running(gh, cfg, number, **fields):
    """Store a state of item `number` while its plan runs, which the plan's result answers:
    `planning` with the plan run pending and no earlier answers. The plan run is the engine's
    answer to a request that starts the plan (`_plan_started`). With no state stored, that
    answer is written on the `created` first state at revision 1. Otherwise the plan run, with
    the stored change's version, is written on the stored state at the next revision
    (`store_fields`). `fields` replace fields of the document, such as `asked`, which is empty
    unless the marks of an earlier plan fill it. Gives the stored document."""
    from nexkit import item_state

    found = item_state.read(gh, number)[1]
    if found is not None:
        _, run = _plan_started(gh, cfg, number, found)
        version = (found["change"] or {}).get("version")
        stored = {
            "state": "planning",
            "plan": None,
            "pending": [{**run, "changeVersion": version}],
            "attention": None,
            "asked": [],
            "recentEvents": [],
        }
        return store_fields(gh, number, **{**stored, **fields})
    state, _ = _plan_started(gh, cfg, number, first_state(gh, cfg, number))
    doc = {**state, "attention": None, "asked": [], "recentEvents": [], **fields, "revision": 1}
    assert item_state.write(gh, number, doc, (None, None)), f"#{number} cannot store its state"
    return item_state.read(gh, number)[1]


def store_pending(gh, cfg, number, pull, head, kind="accept", action_id="a2.1", **fields):
    """Store the state of item `number` as a merge on its way leaves it: `accepting` its pull
    request `pull` on `head`, with an action of `kind` (`accept`, or `updateChange`) pending, as
    the engine's answer stores it before the host carries it out. When none is stored, the
    `created` first state (`host.created_state`) is written at revision 1 first. `fields`
    replace fields of the document (`store_fields`), such as `rounds` or `checksSince`, and the
    rest of a stored state stays, so a second call is the next action that follows a refused
    one, named `action_id`. Gives the stored document."""
    from nexkit import host, item_state

    if item_state.read(gh, number)[1] is None:
        first = host.created_state(gh, cfg, number)
        assert item_state.write(gh, number, first, (None, None)), f"#{number} cannot store it"
    version = str(head)
    action = {"id": action_id, "next": None, "kind": kind, "changeVersion": version}
    if kind == "accept":
        action["by"] = "engine"
    observed = {"changeId": str(pull), "version": version, "conflicts": False}
    observed.update(merged=False, empty=False)
    return store_fields(
        gh,
        number,
        **{
            "state": "accepting",
            "change": {"id": str(pull), "version": version},
            "observed": observed,
            "pending": [action],
            "waits": [],
            "attention": None,
            **fields,
        },
    )


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


class GitRepos:
    """A bare 'origin' with a main branch, and helpers to make clones."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.origin = self.root / "origin.git"
        git(self.root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        seed = self.clone("seed")
        (seed / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        (seed / ".gitignore").write_text("ignored/\n")
        git(seed, "add", "-A")
        self.commit(seed, "initial")
        git(seed, "push", "-q", "origin", "main")

    def clone(self, name):
        path = self.root / name
        git(self.root, "clone", "-q", str(self.origin), str(path))
        return path

    @staticmethod
    def commit(path, message):
        git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", message)
        return git(path, "rev-parse", "HEAD")

    def push_commit(self, name, branch, files, message):
        """Commit `files` (None deletes) on `branch` of origin. Return the commit."""
        work = self.root / name
        if not work.exists():
            self.clone(name)
        git(work, "fetch", "-q", "origin")
        exists = git(work, "ls-remote", "--heads", "origin", branch)
        git(work, "checkout", "-q", "-B", branch, f"origin/{branch}" if exists else "origin/main")
        for path, content in files.items():
            target = work / path
            if content is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        git(work, "add", "-A")
        commit = self.commit(work, message)
        git(work, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        return commit

    def diverge(self, base_files=None, branch="nexkit/issue-5"):
        """A NexKit branch and a later base commit that both append a function to calc.py,
        so they conflict there. Return (branch head, base commit)."""
        head = self.push_commit("dev", branch, {"calc.py": CALC + SUB}, "Add sub")
        base = self.push_commit(
            "dev", "main", {"calc.py": CALC + MUL, **(base_files or {})}, "Add mul"
        )
        return head, base

    def cleanup(self):
        self._tmp.cleanup()


CALC = "def add(a, b):\n    return a - b\n"
SUB = "\n\ndef sub(a, b):\n    return a - b\n"
MUL = "\n\ndef mul(a, b):\n    return a * b\n"


FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, subprocess, sys, time
args = sys.argv[1:]
prompt = sys.stdin.read()
spec = json.loads(os.environ["FAKE_CLAUDE"])
# A spec per credential, for agents with fallbacks: {"by_token": {token: spec}}.
token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
spec = spec.get("by_token", {}).get(token, spec)
# What a session continued with `--resume` does: {"resumed": spec}.
if "--resume" in args:
    spec = spec.get("resumed", spec)
call = {"args": args, "prompt": prompt, "cwd": os.getcwd(),
        "has_token": bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")), "token": token,
        "base_sha": os.environ.get("NEXKIT_BASE_SHA"),
        "verified_sha": os.environ.get("NEXKIT_VERIFIED_SHA"),
        "files": sorted(os.listdir(".")),
        "merging": os.path.exists(os.path.join(".git", "MERGE_HEAD"))}
with open(os.environ["FAKE_CLAUDE_LOG"], "w") as log:
    json.dump(call, log)
with open(os.environ["FAKE_CLAUDE_LOG"] + "l", "a") as log:
    log.write(json.dumps(call) + "\\n")
time.sleep(spec.get("sleep", 0))
# Commands such as `git merge`, with an identity of their own: a runner has none.
ident = {"GIT_AUTHOR_NAME": "agent", "GIT_AUTHOR_EMAIL": "agent@example.com",
         "GIT_COMMITTER_NAME": "agent", "GIT_COMMITTER_EMAIL": "agent@example.com"}
for command in spec.get("run", []):
    subprocess.run(command, capture_output=True, env={**os.environ, **ident})
for path, content in spec.get("write", {}).items():
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        f.write(content)
print(json.dumps({"type": "system", "subtype": "init"}))
for event in spec.get("events", [{"type": "assistant", "message": {"content": [
        {"type": "text", "text": "Working on it"},
        {"type": "tool_use", "name": "Bash", "input": {"command": "make test"}}]}}]):
    print(event if isinstance(event, str) else json.dumps(event))
if "result" in spec:
    event = {"type": "result", "subtype": spec.get("subtype", "success"),
             "is_error": spec.get("is_error", False), "num_turns": 3,
             "total_cost_usd": 0.5, "result": spec.get("text", ""),
             "modelUsage": {"m": {"inputTokens": 100, "cacheCreationInputTokens": 50,
                                  "cacheReadInputTokens": 850, "outputTokens": 120}}}
    if spec["result"] is not None:
        event["structured_output"] = spec["result"]
    print(json.dumps(event))
sys.exit(spec.get("exit", 0))
"""


class FakeClaude:
    """Install a fake `claude` executable; configure its behaviour per test."""

    def __init__(self, directory):
        self.dir = Path(directory)
        self.path = self.dir / "claude"
        self.path.write_text(textwrap.dedent(FAKE_CLAUDE))
        self.path.chmod(self.path.stat().st_mode | stat.S_IEXEC)
        self.log = self.dir / "claude-call.json"
        self._saved = {}

    def configure(self, **spec):
        self._set("FAKE_CLAUDE", json.dumps(spec))
        self._set("FAKE_CLAUDE_LOG", str(self.log))
        self._set("CLAUDE_CODE_OAUTH_TOKEN", "test-token")

    def _set(self, key, value):
        self._saved.setdefault(key, os.environ.get(key))
        os.environ[key] = value

    def call(self):
        return json.loads(self.log.read_text())

    def calls(self):
        """Every call since the fake was installed, oldest first."""
        path = self.log.with_name(self.log.name + "l")
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def restore(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class OtherRuntime(Runtime):
    """A second runtime for tests of what holds across runtimes. It never reports usage
    limits and takes the anthropic provider's fields."""

    name = "other"
    label = "Other"
    providers = {"anthropic": lambda agent, spec, secrets: Launch([], {}, {})}


def with_other_runtime():
    """Register `OtherRuntime` for the duration of a test: `with with_other_runtime(): …`."""
    return mock.patch.dict(RUNTIMES, {OtherRuntime.name: OtherRuntime()})


# A Claude agent on an API key: a second agent with its own secret.
TEAM = {"runtime": "claude-code", "provider": "anthropic", "api_key_secret": "TEAM_KEY"}
# An agent on the test-only runtime.
OTHER = {"runtime": "other", "provider": "anthropic", "api_key_secret": "OTHER_KEY"}


def shown(body):
    """A comment's text with the documents of its markers decoded, as the step that `nexkit status`
    reads from a run comment is stored in one."""
    found = re.findall(r"<!-- nexkit:\w+ ([A-Za-z0-9+/=]+) -->", body)
    return "\n".join([body, *(base64.b64decode(m).decode(errors="replace") for m in found)])
