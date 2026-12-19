"""The checks of the docs, one test each, are those that rule 9 of
docs/writing-docs.md#how-the-docs-stay-correct lists. ChecksListTests compares that list with
the test methods of this file."""

import argparse
import ast
import contextlib
import copy
import importlib.util
import inspect
import io
import json
import re
import tempfile
import textwrap
import tokenize
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import nexkit
from nexkit import (
    agent,
    app,
    autopilot,
    checks,
    cli,
    config,
    context,
    github,
    host,
    maintain,
    progress,
    protocol,
    publish,
    redact,
    refusal,
    report,
    route,
    runlog,
    runtimes,
    scaffold,
    state,
    status,
    sweepreads,
    textutil,
    usage,
)
from nexkit.engine import MAX_DEPTH, accepts, machine, prompt, serve
from nexkit.github import GitHubError
from nexkit.protocol import LIMIT, size
from nexkit.runtimes import claude_code
from tests import test_conformance, walk
from tests.support import FakeGitHub, make_config, with_claude
from tests.test_cli import jobs_of, permissions_of, run_scripts

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
LINK = re.compile(r"\]\(([^)\s]+)\)")
HEADING = re.compile(r"^#{1,6} (.+?)\s*$", re.M)
FENCE = re.compile(r"^```.*?^```", re.M | re.S)
AGENTS = ROOT / "AGENTS.md"
README = ROOT / "README.md"
SETUP_PAGE = DOCS / "setup.md"
COMMANDS_PAGE = DOCS / "commands.md"
SETUP_SKILL = ROOT / "skills" / "setup" / "SKILL.md"
SETUP_AUTOMATION = ROOT / "skills" / "setup" / "automation.md"
VERSIONS_HEADER = "| Dependency | Supported | Tested |"
RELEASE_FILES = re.compile(
    r"^- A release pull request sets the version in (.+?),\s+and adds", re.M | re.S
)
# A runner such as ubuntu-24.04, or a version such as 3.12, 2.1.323 or 3.12 or newer.
VERSION = re.compile(r"ubuntu-\d+\.\d+|\d+\.\d+(?:\.\d+)?(?: or newer)?")
ARCH = DOCS / "architecture.md"
HOW_IT_WORKS_PAGE = DOCS / "how-it-works.md"
STATE_PAGE = DOCS / "state.md"
LOGS_PAGE = DOCS / "logs-and-artifacts.md"
TROUBLESHOOTING_PAGE = DOCS / "troubleshooting.md"
NEEDS_A_PERSON_PAGE = DOCS / "needs-a-person.md"
AUTOPILOT_WAITS_PAGE = DOCS / "autopilot-waits.md"
MENTIONS_HEADER = "| Outcome | `@owner a person is needed: …` | It also names |"
STAGES = DOCS / "stages.md"
SECURITY = DOCS / "security.md"
OUTCOMES_HEADER = "| Outcome | Meaning |"
MARKER_HEADER = "| Field | What it holds |"
DELIVERY = DOCS / "delivery.md"
LABELS_HEADER = "| Label | Kind |"
REPO_CONFIG = ROOT / ".nexkit" / "config.json"
CHECKLIST_TARGET = re.compile(
    r"^The change keeps (?:every rule of |every Agreed decision in )?"
    r"(docs/[\w./-]+?(?:#[\w-]+)?)(?=[:,\s])"
)
CHECKS_EACH_RULE = re.compile(r"\bcheck\b[^.]*?\bagainst (?:each of its rules|it)\b")
# The labels of a kind, from the bullet of the delivery page that names them.
KIND_LABELS = re.compile(r"label of its kind \(((?:`[\w-]+`(?:, | or )?)+)\)")
COMMANDS_HEADER = "| Where | Comment | What happens |"
# The Commands page's *Where* cells, by the place where route.decide reads the command.
PLACES = {"Issue": "issue", "NexKit PR": "pull request", "Your PR": "pull request"}
LOCAL_COMMANDS_HEADER = "| Command | What it does |"
COMMAND = re.compile(r"`nexkit ([\w-]+)`")
CONFIG_PAGE = DOCS / "configuration.md"
WORKFLOW_PAGE = DOCS / "workflow-file.md"
CHECKS_PAGE = DOCS / "checks.md"
AUTOPILOT_PAGE = DOCS / "autopilot.md"
CI_PAGE = DOCS / "ci-on-the-default-branch.md"
# The sentence of the CI page that gives the default order of autopilot.priority, by its labels.
DEFAULT_ORDER = re.compile(r"By default that order is ((?:`[\w:-]+`(?:,? then )?)+)")
# The priority list that the setup skill offers, with bug in it, and the sentence that says the
# default is the same list without bug. The text is searched with its spaces made one each.
OFFERED_PRIORITY = re.compile(
    r'`"priority": (\[[^\]]*\])`\. The default is the same list without `bug`\.'
)
# A field, as the bullets of a field list name it: a check's on the checks page, a cache entry's
# in the configuration reference.
FIELD = re.compile(r"^- `([a-z_]+)`:", re.M)
PERMISSIONS_HEADER = "| Permission | Level | For |"
# GitHub's names on an App's settings page, by the manifest's keys in nexkit/app.py.
PERMISSION_NAMES = {
    "Actions": "actions",
    "Checks": "checks",
    "Contents": "contents",
    "Issues": "issues",
    "Pull requests": "pull_requests",
    "Commit statuses": "statuses",
    "Workflows": "workflows",
    "Dependabot alerts": "vulnerability_alerts",
}
KEYS_HEADER = "| Key | Default | Meaning |"
STAGE_KEYS_HEADER = "| Key | Meaning |"
RENAMED_HEADER = "| Before | Now |"
TRIGGERS_HEADER = "| Trigger | Starts NexKit for |"
WORKFLOW_TEMPLATE = ROOT / "nexkit/templates/workflow.yml"
# Step 5 of the App upgrade: the workflow permissions as names, then their one level.
UPGRADE_PERMISSIONS = re.compile(
    r"`permissions:` may shrink to (.+?), all `(\w+)`, as `nexkit init` writes it", re.S
)
RUNTIMES_HEADER = "| Runtime | Providers | `effort` |"
PROVIDERS_HEADER = "| Provider | Settings | Secret |"
# A field's name in a cell of the provider table, in backticks: `none` and `claude setup-token`
# have no such name.
FIELD_NAME = re.compile(r"`([a-z][a-z0-9_]*)`")
LIMITS = re.compile(r"((?:`[\w-]+`(?:, | and )?)+) reports? usage limits")
# Run on text with its whitespace collapsed, since the sentence wraps across lines.
ONE_BY_ONE = re.compile(r"lists secrets one by one can pass only ((?:`\w+`(?:, | and )?)+)")
DECISIONS = DOCS / "decisions"
DECISIONS_INDEX = DOCS / "decisions.md"
HOW_IT_WORKS = (
    "how-it-works.md",
    "state.md",
    "logs-and-artifacts.md",
    "stages.md",
    "change-a-plan.md",
    "merged-and-closed-work.md",
    "base-branch.md",
    "work-without-a-command.md",
    "events-that-start-work.md",
    "ci-on-the-default-branch.md",
    "agents-and-profiles.md",
    "failure-handling.md",
)
TEST_FILE = re.compile(r"tests/[\w/]+\.py")
TEST_NAME = re.compile(r"`(test_\w+)`")
WORKFLOWS = ("pipeline.yml", "pipeline-agent.yml", "pipeline-review.yml")
JOBS_HEADER = "| Workflow | Job | Job token | App token | Secrets |"
MODULES_HEADER = "| Module | Purpose |"
# A module or folder of nexkit/engine/ that the engine's row names, as `machine.py` or `prompts/`.
ENGINE_MODULE = re.compile(r"`(\w+\.py|\w+/)`")
SCRIPTS_HEADER = "| Script | Purpose |"
RUN_JOBS_HEADER = "| Job | Runs for | Does |"
RUN_HEADING = re.compile(r"^## One run, (\w+) jobs$", re.M)
# The command that each action of `route` answers, so that `implement` is written `go`.
COMMAND_OF_ACTION = {
    action: command for command, action in {**route.ISSUE_COMMANDS, **route.PR_COMMANDS}.items()
}
# Each phrase of the "Runs for" cell of `maintain`, and the tasks of `maintain.TASKS` it covers.
MAINTAIN_RUNS_FOR = {
    "issue and milestone events": ("parents", "autopilot"),
    "pushes to the default branch": ("conflicts",),
    "pushes to a pull request's branch": ("pushed",),
    "finished runs of other workflows": ("ci",),
    "the schedule": ("schedule",),
    "a part's end": ("part_ended",),
    "the `resume`, `autopilot` and `step` dispatches": ("resume", "sweep", "step"),
    "paused work that came due": ("resumed",),
    "`/nexkit trust`": ("trust",),
    "`/nexkit split`": ("split",),
    "a writer's approval of a NexKit pull request and the merge after it": ("approval", "approved"),
    "a writer's edit of the plan comment that confirms its criteria and the merge after it": (
        "criteria",
        "confirmed",
    ),
    "a writer's `/nexkit plan` or `/nexkit go` that picks the option that only closes the issue": (
        "close_answer",
    ),
    "a command on a pull request whose base branch already holds its change": ("on_base",),
    "a command NexKit started that `route` refused": ("lost",),
    "a writer's comment command that GitHub's rate limit stopped in `route`": (route.LIMITED,),
    "an approval, a confirmation of criteria or a plan edit that a transient GitHub error stopped "
    "in `route`": (route.HELD,),
}
REPORT_ARTIFACTS_HEADER = "| Command | Artifacts `report` reads |"
# An `if:` that tests the action, as a list of actions or as one action.
ACTION_TEST = re.compile(
    r"contains\(fromJSON\('(\[[^']*\])'\), needs\.route\.outputs\.action\)"
    r"|needs\.route\.outputs\.action == '(\w+)'"
)
# The values of `route`'s `action` output. A `!contains` test names the complement of its list.
ALL_ACTIONS = (
    set(route.ISSUE_COMMANDS.values()) | set(route.PR_COMMANDS.values()) | {"maintain", "none"}
)
JOB_IF = re.compile(r"^    if: (?:>-\n((?:      .*\n)+)|(.*)\n)", re.M)
NUMBERS = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
)
# The ordinal words of the starts that the pages count, as `last_start()` gives them.
ORDINALS = (
    "zeroth",
    "first",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
)
# The paragraph of docs/state.md that lists the Actions artifacts that hold state.
STATE_ARTIFACTS = re.compile(r"^(\w+) Actions artifacts hold more state(.*?)$", re.M)
STATE_MARKERS_HEADER = "| Record | Where | Markers |"
# A marker as the code writes or matches it: its name follows `<!-- nexkit:` or `<!-- /nexkit:`.
MARKER_NAME = re.compile(r"<!-- /?nexkit:([a-z][a-z-]*)")
DECISIONS_HEADER = "| Decision | Title | Status |"
WORD = re.compile(r"\S*\w\S*")
RULES = re.compile(r"^## Rules\n(.*?)(?=^## |\Z)", re.M | re.S)
PLUGIN_SECTION = re.compile(r"^## The plugin\n(.*?)(?=^## |\Z)", re.M | re.S)
SKILL_BULLET = re.compile(r"^- \[`([\w-]+)`\]\(\.\./skills/([\w-]+)/SKILL\.md\)", re.M)
DECISION_FILE = re.compile(r"d(\d+)-[a-z0-9-]+\.md")
DECISION_TITLE = re.compile(r"# D(\d+)\. (.+)$", re.M)
DECISION_STATUS = re.compile(r"^Status: \*\*(Agreed|Proposed)\*\*$", re.M)
DECISION_LINK = re.compile(r"\[D(\d+)\]\(decisions/([^)]+)\)")
SKILL_NAME = re.compile(r"^name:\s*(\S+)\s*$", re.M)
AUTOPILOT_PAGE = DOCS / "autopilot.md"
CI_TITLES_HEADER = "| Failure | Title |"
CI_TITLES_PAGE = DOCS / "ci-issue-titles.md"
WRITING_DOCS = DOCS / "writing-docs.md"
# An earlier release named by its number, or a rule bounded by a release still to come. The
# brackets keep this source from matching its own pattern.
HISTORY = re.compile(
    r"\bnexkit[ ]6\b|\b(?:before|until)[ ](?:nexkit[ ])?7\.0\b|\bbefore[ ](?:nexkit[ ])?1\.0\b",
    re.I,
)
# Where the repository keeps its history: a whole file, or a `## ` section of a page.
HISTORY_FILES = {"CHANGELOG.md"}
HISTORY_SECTIONS = {
    "docs/roadmap.md": "## Done",
    "docs/configuration.md": "## Upgrading from earlier releases",
}
NOT_THE_TREE = {".git", "__pycache__", ".ruff_cache"}
# Rule 9 of how the docs stay correct, with its indented lines, up to the next unindented line.
RULE_9 = re.compile(r"^9\. \*\*Checks catch what a machine can\.\*\*(.*?)(?=^\S|\Z)", re.M | re.S)
# A milestone named by its number, as `milestone 12`. context.ISSUE_REF covers issues and pulls.
MILESTONE_REFERENCE = re.compile(r"\bmilestone \d+\b", re.I)
TESTING_PAGE = DOCS / "testing.md"
# The names of the walker's invariants on the testing page, after its sentence that introduces them.
WALK_INVARIANTS = re.compile(
    r"`INVARIANTS` in that file says what each one guards, and names them: "
    r"((?:`[\w-]+`(?:, | and )?)+)\."
)
SMOKE_WORKFLOW = ROOT / ".github/workflows/live.yml"
# The paths that start the smoke test, in docs/testing.md#the-smoke-test, with spaces made one each.
SMOKE_PATHS = re.compile(
    r"Run it when changing ((?:`[^`]+`(?:, | or )?)+?)"
    r" or a runtime's pin in `nexkit/__init__\.py`\."
)
ENGINE_PAGE = DOCS / "engine.md"
# The actions that carry an item on, in the conformance rule of docs/engine.md. The page's
# whitespace is collapsed first, since the list wraps across lines.
# The section of docs/engine-events.md that lists the reason codes of the step answer.
REASON_SECTION = re.compile(r"\n## Why the engine starts nothing\n(.*?)(?=\n## |\Z)", re.S)
# The section of docs/engine-events.md that lists why the engine starts no branch update.
WITHHELD_SECTION = re.compile(
    r"\n## Why the engine starts no branch update\n(.*?)(?=\n## |\Z)", re.S
)
ENGINE_WORK = re.compile(
    r"every item that is not final has an action that works on it "
    r"\(((?:`\w+`(?:, | or )?)+)\)"
)


def anchors(path):
    """The anchors GitHub gives the headings of `path`, outside code blocks."""
    found = set()
    for title in HEADING.findall(FENCE.sub("", path.read_text())):
        slug = re.sub(r"[^\w\- ]", "", title.lower().replace("`", "")).replace(" ", "-")
        found.add(slug)
    return found


def links(path):
    """The relative links of `path`, outside code blocks, as (target file, anchor or None)."""
    out = []
    for target in LINK.findall(FENCE.sub("", path.read_text())):
        if re.match(r"[a-z]+:", target):
            continue
        file, _, anchor = target.partition("#")
        out.append(((path.parent / file).resolve() if file else path, anchor or None))
    return out


def words(text):
    """The words of `text`: whitespace-separated tokens that hold a letter or a digit."""
    return len(WORD.findall(text))


ITEM = re.compile(r"^\s*(?:[-*+]|\d+\.)\s")
OPENS_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")


def blocks(text):
    """The blocks of a Markdown file as (line, kind, text), the lines numbered from 1.

    The kind is heading, paragraph, item, table or code. Front matter is skipped. A list
    item or a paragraph runs on until a blank line, a new item, a heading, a fence or a
    table line. A fence may be indented and closes on a line that starts with its marker."""
    lines = text.splitlines()
    index = 0
    if lines and lines[0].strip() == "---":
        index = next((n + 1 for n in range(1, len(lines)) if lines[n].strip() == "---"), 0)

    def starts_other(line):
        return bool(
            ITEM.match(line)
            or OPENS_FENCE.match(line)
            or line.lstrip().startswith("|")
            or re.match(r"^#{1,6}\s", line)
        )

    while index < len(lines):
        line, stripped = lines[index], lines[index].strip()
        start = index
        fence = OPENS_FENCE.match(line)
        if not stripped:
            index += 1
            continue
        if fence:
            marker = fence.group(1)
            index += 1
            while index < len(lines) and not lines[index].strip().startswith(marker):
                index += 1
            index += 1
            kind = "code"
        elif stripped.startswith("|"):
            while index < len(lines) and lines[index].strip().startswith("|"):
                index += 1
            kind = "table"
        elif re.match(r"^#{1,6}\s", line):
            index += 1
            kind = "heading"
        else:
            kind = "item" if ITEM.match(line) else "paragraph"
            index += 1
            while index < len(lines) and lines[index].strip() and not starts_other(lines[index]):
                index += 1
        yield start + 1, kind, "\n".join(row.strip() for row in lines[start:index])


def vague_headings(text, vague):
    """Each heading of `text` that is only one of the `vague` words, as (line, heading).

    Case, backticks and a trailing colon do not matter."""
    found = []
    for line, kind, heading in blocks(text):
        name = heading.lstrip("#").strip().replace("`", "").rstrip(":").strip().lower()
        if kind == "heading" and name in {v.lower() for v in vague}:
            found.append((line, heading))
    return found


def opening_findings(text, limit):
    """What is wrong with how `text` opens, as [(line, what)]: it has no `# ` title, or the
    block after its title is not a paragraph of at most `limit` words."""
    found = list(blocks(text))
    title = next(
        (n for n, (_, kind, text) in enumerate(found) if kind == "heading" and text[:2] == "# "),
        None,
    )
    if title is None:
        return [(1, "no `# ` title")]
    if title + 1 >= len(found):
        return [(found[title][0], "nothing after the title")]
    line, kind, opening = found[title + 1]
    if kind != "paragraph":
        return [(line, f"the block after the title is a {kind}, not a paragraph")]
    if words(opening) > limit:
        return [(line, f"the opening holds {words(opening)} words, more than {limit}")]
    return []


def long_blocks(text, limit):
    """Each paragraph or list item of `text` with more than `limit` words, as (line, count)."""
    return [
        (line, words(block))
        for line, kind, block in blocks(text)
        if kind in ("paragraph", "item") and words(block) > limit
    ]


def shared_passages(files, limit):
    """Each run of at least `limit` words that a paragraph or list item shares with one of an
    earlier file, as (path, line, first path, first line, passage). Words are split on
    whitespace and compared in lower case, and an item's marker is not a word. A passage that
    repeats within one file is not a finding, and each passage is reported once."""
    first = {}
    found = []
    for path, text in files:
        for block_line, kind, block in blocks(text):
            if kind not in ("paragraph", "item"):
                continue
            rows = block.split("\n")
            rows[0] = ITEM.sub("", rows[0], count=1)
            tokens = [
                (block_line + n, word.lower()) for n, row in enumerate(rows) for word in row.split()
            ]
            count = len(tokens) - limit + 1
            if count < 1:
                continue
            seen = []
            for i in range(count):
                window = tuple(word for _, word in tokens[i : i + limit])
                seen.append(first.setdefault(window, (path, tokens[i][0])))
            shared = [entry[0] != path for entry in seen]
            i = 0
            while i < count:
                if not shared[i]:
                    i += 1
                    continue
                j = i
                while j + 1 < count and shared[j + 1]:
                    j += 1
                passage = " ".join(word for _, word in tokens[i : j + limit])
                found.append((path, tokens[i][0], seen[i][0], seen[i][1], passage))
                i = j + 1
    return found


def rule_9_line(test):
    """The line of rule 9 that lists the test `test`."""
    match = RULE_9.search(WRITING_DOCS.read_text())
    lines = [row for row in match.group(1).splitlines() if f"`{test}`" in row]
    assert len(lines) == 1, f"rule 9 has no single line for {test}"
    return lines[0]


def rules(path):
    """Each top-level bullet under `## Rules` of `path`, with its continuation lines."""
    section = RULES.search(path.read_text())
    lines = section.group(1).splitlines() if section else []
    bullets = []
    for line in lines:
        if line.startswith("- "):
            bullets.append(line)
        elif line.startswith("  ") and bullets:
            bullets[-1] += "\n" + line
    return bullets


def docs_tests():
    """The test methods that the classes of tests/test_docs.py define."""
    tree = ast.parse(Path(__file__).read_text())
    return {
        f.name
        for c in tree.body
        if isinstance(c, ast.ClassDef)
        for f in c.body
        if isinstance(f, ast.FunctionDef) and f.name.startswith("test_")
    }


def comments_and_docstrings(path):
    """The comments and the docstrings of the Python file `path`, each as (first line, text)."""
    source = path.read_text()
    found = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            found.append((token.start[0], token.string))
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            doc = ast.get_docstring(node, clean=False)
            if doc is not None:
                found.append((node.body[0].lineno, doc))
    return found


class ChecksListTests(unittest.TestCase):
    def test_rule_9_lists_each_check_of_this_file_and_no_other(self):
        match = RULE_9.search(WRITING_DOCS.read_text())
        self.assertIsNotNone(match, "docs/writing-docs.md has no rule 9 that lists the checks")
        listed = TEST_NAME.findall(match.group(1))
        self.assertTrue(listed, "docs/writing-docs.md rule 9 lists no check")
        for name in sorted({n for n in listed if listed.count(n) > 1}):
            with self.subTest(test=name):
                self.fail(f"docs/writing-docs.md rule 9 lists {name} more than once")
        defined = docs_tests()
        for name in sorted(defined - set(listed)):
            with self.subTest(test=name):
                self.fail(f"docs/writing-docs.md rule 9 does not list {name}")
        for name in sorted(set(listed) - defined):
            with self.subTest(test=name):
                self.fail(
                    f"docs/writing-docs.md rule 9 lists {name}, "
                    "which tests/test_docs.py does not define"
                )


class WalkInvariantsTests(unittest.TestCase):
    def test_the_page_names_each_invariant_of_the_walker_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(TESTING_PAGE.read_text().split())
        page = f"docs/{TESTING_PAGE.name}"
        named = WALK_INVARIANTS.search(text)
        if named is None:
            self.fail(f"{page} does not name the invariants that tests/walk.py's INVARIANTS lists")
        listed = re.findall(r"`([\w-]+)`", named.group(1))
        for name in sorted({n for n in listed if listed.count(n) > 1}):
            with self.subTest(invariant=name):
                self.fail(f"{page} names {name!r} more than once")
        for name in sorted(set(walk.INVARIANTS) - set(listed)):
            with self.subTest(invariant=name):
                self.fail(f"{page} does not name {name!r}, which tests/walk.py's INVARIANTS has")
        for name in sorted(set(listed) - set(walk.INVARIANTS)):
            with self.subTest(invariant=name):
                self.fail(f"{page} names {name!r}, which tests/walk.py's INVARIANTS lacks")


class SmokeTestPathsTests(unittest.TestCase):
    def test_the_page_lists_each_path_that_starts_the_smoke_test_and_no_other(self):
        page = f"docs/{TESTING_PAGE.name}"
        job_name = "the decide-smoke-test job of live.yml"
        job = re.search(
            r"^  decide-smoke-test:\n((?:    .*\n|\n)*)", SMOKE_WORKFLOW.read_text(), re.M
        )
        if job is None:
            self.fail("live.yml has no decide-smoke-test job")
        script = "\n".join(run_scripts(job.group(1)))
        shared = re.search(r"^\s*shared='([^']+)'", script, re.M)
        if shared is None:
            self.fail(f"{job_name} sets no `shared` pattern")
        changed = re.search(r'grep -qE "([^"]+)" <<< "\$changed"', script)
        if changed is None:
            self.fail(f"{job_name} does not grep the changed files for a pattern")
        pattern = changed.group(1).replace("$shared", shared.group(1))
        pins_line = next(
            (n for n in script.splitlines() if "git diff" in n and "nexkit/__init__.py" in n), ""
        )
        watched = set(re.findall(r"\^\[\+-\]([A-Z_]+) =", pins_line))
        pinned = {runtime.pin for runtime in runtimes.RUNTIMES.values()}
        for name in sorted(pinned - watched):
            with self.subTest(pin=name):
                self.fail(f"{job_name} does not watch {name}, which a runtime's pin names")
        for name in sorted(watched - pinned):
            with self.subTest(pin=name):
                self.fail(f"{job_name} watches {name}, which no runtime's pin names")
        files = sorted(
            path.relative_to(ROOT).as_posix()
            for path in ROOT.rglob("*")
            if path.is_file()
            and not any(
                part.startswith(".") or part == "__pycache__"
                for part in path.relative_to(ROOT).parts
            )
        )
        text = " ".join(TESTING_PAGE.read_text().split())
        found = SMOKE_PATHS.search(text)
        if found is None:
            self.fail(f"{page} does not list the paths that start the smoke test")
        listed = re.findall(r"`([^`]+)`", found.group(1))
        for entry in sorted({n for n in listed if listed.count(n) > 1}):
            with self.subTest(path=entry):
                self.fail(f"{page} lists {entry!r} more than once")
        covered = set()
        for entry in dict.fromkeys(listed):
            matches = (
                [f for f in files if f.startswith(entry)]
                if entry.endswith("/")
                else ([entry] if entry in files else [])
            )
            with self.subTest(path=entry):
                if not matches:
                    self.fail(f"{page} lists {entry!r}, which names no file")
            covered.update(matches)
        watching = {f for f in files if re.search(pattern, f)}
        for path in sorted(watching - covered):
            with self.subTest(file=path):
                self.fail(f"{page} does not list {path!r}, which {job_name} watches")
        for path in sorted(covered - watching):
            with self.subTest(file=path):
                self.fail(f"{page} lists {path!r}, which {job_name} does not watch")


class EngineWorkTests(unittest.TestCase):
    def test_the_page_lists_each_action_that_carries_an_item_on_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(ENGINE_PAGE.read_text().split())
        page = f"docs/{ENGINE_PAGE.name}"
        found = ENGINE_WORK.search(text)
        if found is None:
            self.fail(f"{page} does not list the actions that carry an item on")
        listed = re.findall(r"`(\w+)`", found.group(1))
        for name in sorted({n for n in listed if listed.count(n) > 1}):
            with self.subTest(action=name):
                self.fail(f"{page} lists {name!r} more than once")
        sources = (
            ("nexkit/engine/common.py's WORK", machine.WORK),
            ("tests/test_conformance.py's WORK", test_conformance.WORK),
        )
        for source, defined in sources:
            for name in sorted(set(defined) - set(listed)):
                with self.subTest(action=name, source=source):
                    self.fail(f"{page} does not list {name!r}, which {source} has")
            for name in sorted(set(listed) - set(defined)):
                with self.subTest(action=name, source=source):
                    self.fail(f"{page} lists {name!r}, which {source} lacks")


class ReasonCodeTests(unittest.TestCase):
    def test_the_page_lists_each_reason_code_of_the_step_answer_and_no_other(self):
        page = DOCS / "engine-events.md"
        found = REASON_SECTION.search(page.read_text())
        if found is None:
            self.fail("docs/engine-events.md has no section on why the engine starts nothing")
        listed = re.findall(r"^\| `(\w+)` \|", found.group(1), re.M)
        schema = protocol.load("calls/step.answer.schema.json")["properties"]
        for name in sorted({n for n in listed if listed.count(n) > 1}):
            with self.subTest(code=name):
                self.fail(f"docs/engine-events.md lists {name!r} more than once")
        for name in sorted(set(schema["reason"]["enum"]) - set(listed)):
            with self.subTest(code=name):
                self.fail(f"docs/engine-events.md does not list {name!r}, which the schema has")
        for name in sorted(set(listed) - set(schema["reason"]["enum"])):
            with self.subTest(code=name):
                self.fail(f"docs/engine-events.md lists {name!r}, which the schema lacks")
        for field in ("`reason`", "`waitFor`"):
            self.assertIn(field, found.group(1))

    def test_the_page_lists_each_update_withheld_code_in_the_code_s_order_and_no_other(self):
        page = DOCS / "engine-events.md"
        found = WITHHELD_SECTION.search(page.read_text())
        if found is None:
            self.fail("docs/engine-events.md has no section on why the engine starts no update")
        # The header row starts with a code too, so only the rows after the separator count.
        table = found.group(1).partition("| --- | --- |")[2]
        listed = re.findall(r"^\| `(\w+)` \|", table, re.M)
        schema_codes = protocol.load("calls/step.answer.schema.json")["properties"][
            "updateWithheld"
        ]["enum"]
        # setup_update returns each code as a string literal, in the order it checks them.
        source = textwrap.dedent(inspect.getsource(accepts.Accepts.setup_update))
        returns = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Return)]
        coded = [
            n.value.value
            for n in sorted(returns, key=lambda n: n.lineno)
            if isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
        ]
        for name in sorted({n for n in listed if listed.count(n) > 1}):
            with self.subTest(code=name):
                self.fail(f"docs/engine-events.md lists {name!r} more than once")
        for name in sorted(set(schema_codes) - set(listed)):
            with self.subTest(code=name):
                self.fail(f"docs/engine-events.md does not list {name!r}, which the schema has")
        for name in sorted(set(listed) - set(schema_codes)):
            with self.subTest(code=name):
                self.fail(f"docs/engine-events.md lists {name!r}, which the schema lacks")
        self.assertEqual(
            coded, schema_codes, "setup_update does not check the codes in the schema's order"
        )
        self.assertEqual(
            listed,
            coded,
            "docs/engine-events.md does not list the updateWithheld codes in the order "
            "setup_update checks them",
        )


class DocsMapTests(unittest.TestCase):
    def test_the_map_lists_every_doc(self):
        listed = {file for file, _ in links(DOCS / "README.md")}
        indexed = {file for file, _ in links(DECISIONS_INDEX)}
        for doc in sorted(DOCS.rglob("*.md")):
            if doc.name == "README.md":
                continue
            if doc.parent == DECISIONS:
                self.assertIn(
                    doc.resolve(), indexed, f"docs/decisions.md has no row for {doc.name}"
                )
            else:
                self.assertIn(doc.resolve(), listed, f"docs/README.md has no row for {doc.name}")

    def test_each_doc_under_docs_holds_at_most_5000_words(self):
        for doc in sorted(DOCS.rglob("*.md")):
            with self.subTest(doc=doc.name):
                count = words(doc.read_text())
                self.assertLessEqual(
                    count, 5000, f"{doc.relative_to(ROOT)} holds {count} words, more than 5,000"
                )

    def test_the_map_names_each_skill_of_the_plugin(self):
        paragraphs = re.split(r"\n\s*\n", (DOCS / "README.md").read_text())
        found = next((p for p in paragraphs if p.startswith("The plugin's skills")), None)
        self.assertTrue(found, "docs/README.md names no skills of the plugin")
        listed = set(re.findall(r"`([\w-]+)`", found))  # `skills/` has a slash, so it is left out
        defined = plugin_skills(self)
        for name in sorted(defined):
            self.assertIn(name, listed, f"docs/README.md does not list the skill {name}")
        for name in sorted(listed):
            self.assertIn(
                name,
                defined,
                f"docs/README.md lists the skill {name}, which skills/ does not define",
            )

    def test_the_architecture_page_names_each_skill_of_the_plugin(self):
        section = PLUGIN_SECTION.search(ARCH.read_text())
        self.assertTrue(section, "docs/architecture.md has no section The plugin")
        bullets = SKILL_BULLET.findall(section.group(1))
        self.assertTrue(bullets, "docs/architecture.md names no skills of the plugin")
        listed = set()
        for name, folder in bullets:
            self.assertEqual(
                name, folder, f"docs/architecture.md links the skill {name} to {folder}"
            )
            listed.add(name)
        defined = plugin_skills(self)
        for name in sorted(defined):
            self.assertIn(name, listed, f"docs/architecture.md does not list the skill {name}")
        for name in sorted(listed):
            self.assertIn(
                name,
                defined,
                f"docs/architecture.md lists the skill {name}, which skills/ does not define",
            )

    def test_the_links_of_the_docs_the_readme_agents_md_and_the_skills_resolve(self):
        pages = [
            *sorted(DOCS.rglob("*.md")),
            ROOT / "README.md",
            AGENTS,
            *sorted((ROOT / "skills").rglob("*.md")),
        ]
        for page in pages:
            where = page.relative_to(ROOT)
            for file, anchor in links(page):
                self.assertTrue(file.exists(), f"{where} links {file}, which does not exist")
                if anchor and file.suffix == ".md":
                    self.assertIn(anchor, anchors(file), f"{where} links #{anchor} of {file.name}")

    def test_each_link_to_how_it_works_and_its_pages_resolves(self):
        pages = {(DOCS / name).resolve() for name in HOW_IT_WORKS}
        sources = [
            *DOCS.rglob("*.md"),
            *(ROOT / "skills").rglob("*.md"),
            *(ROOT / ".claude" / "skills").rglob("*.md"),
            ROOT / "README.md",
            AGENTS,
        ]
        for source in sources:
            for file, anchor in links(source):
                if file not in pages:
                    continue
                self.assertTrue(file.exists(), f"{source.name} links {file}, which does not exist")
                if anchor:
                    self.assertIn(
                        anchor, anchors(file), f"{source.name} links #{anchor} of {file.name}"
                    )


class SecurityTests(unittest.TestCase):
    def test_each_test_the_page_names_exists_in_the_file_it_names(self):
        named = 0
        for line in FENCE.sub("", SECURITY.read_text()).splitlines():
            names = TEST_NAME.findall(line)
            if not names:
                continue
            named += len(names)
            files = TEST_FILE.findall(line)
            self.assertTrue(files, f"docs/security.md names a test and no file: {line[:80]!r}")
            sources = []
            for file in files:
                self.assertTrue((ROOT / file).is_file(), f"docs/security.md names {file}")
                sources.append((ROOT / file).read_text())
            for name in names:
                self.assertTrue(
                    any(f"def {name}(" in source for source in sources),
                    f"docs/security.md names {name}, which {', '.join(files)} does not define",
                )
        self.assertTrue(named, "docs/security.md names no test")

    def test_each_untrusted_input_names_a_rule_and_a_test(self):
        rows = table(SECURITY, "| Input |")
        self.assertTrue(rows, "docs/security.md has no table of untrusted inputs")
        found = anchors(SECURITY)
        for input, _reached, rule, tests in rows:
            self.assertTrue(
                any(a in found for a in re.findall(r"\]\(#([^)]+)\)", rule)),
                f"the rule of {input} links no section of docs/security.md",
            )
            self.assertTrue(TEST_NAME.search(tests), f"{input} names no test")


class ReadmeLandingPageTests(unittest.TestCase):
    def test_the_readme_holds_at_most_700_words(self):
        count = words(README.read_text())
        self.assertLessEqual(count, 700, f"README.md has {count} words; the limit is 700")

    def test_the_readme_sections_are_the_landing_page_s(self):
        text = FENCE.sub("", README.read_text())
        self.assertEqual(
            re.findall(r"^## (.+?)\s*$", text, re.M),
            ["Quick start", "Use it", "Where to go", "Built with NexKit", "License"],
            "the sections of README.md are not the landing page's, in this order",
        )

    def test_each_description_of_nexkit_is_the_same(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["description"]
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["description"]
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
        tagline = re.search(r"^\*\*(.+)\*\*$", README.read_text(), re.M)
        self.assertIsNotNone(tagline, "README.md has no tagline in bold")
        descriptions = {
            "pyproject.toml": pyproject,
            ".claude-plugin/plugin.json": plugin,
            ".claude-plugin/marketplace.json": market["description"],
            "the plugin of .claude-plugin/marketplace.json": market["plugins"][0]["description"],
            "the README's tagline": tagline.group(1),
        }
        self.assertNotIn("", descriptions.values())
        for name, description in descriptions.items():
            with self.subTest(description=name):
                self.assertEqual(description, pyproject, f"{name} describes NexKit differently")


class AgentsTests(unittest.TestCase):
    def test_agents_md_holds_at_most_800_words(self):
        count = words(AGENTS.read_text())
        self.assertLessEqual(count, 800, f"AGENTS.md has {count} words; the limit is 800")

    def test_each_rule_holds_at_most_60_words(self):
        found = rules(AGENTS)
        self.assertTrue(found, "AGENTS.md has no rules under ## Rules")
        for rule in found:
            count = words(rule)
            self.assertLessEqual(
                count, 60, f"a rule of AGENTS.md has {count} words; the limit is 60: {rule[:60]!r}"
            )

    def test_each_rule_links_a_doc_section(self):
        for rule in rules(AGENTS):
            targets = LINK.findall(rule)
            self.assertTrue(
                any(target.startswith("docs/") and "#" in target for target in targets),
                f"a rule of AGENTS.md links no doc section: {rule[:60]!r}",
            )


class CodeReferencesTests(unittest.TestCase):
    def test_the_code_names_no_milestone_issue_or_pull_request(self):
        # The Python files of NexKit: the shipped code and the tests, which are code too.
        files = [
            *sorted((ROOT / "nexkit").rglob("*.py")),
            *sorted((ROOT / "scripts").glob("*.py")),
            *sorted((ROOT / "cli").iterdir()),
            *sorted((ROOT / "tests").rglob("*.py")),
        ]
        for path in files:
            for line, text in comments_and_docstrings(path):
                # A reference inside a code span is an example, as `#12` is in this file.
                code = [m.span() for m in context.CODE.finditer(text)]
                for pattern in (context.ISSUE_REF, MILESTONE_REFERENCE):
                    for match in pattern.finditer(text):
                        if any(start <= match.start() < end for start, end in code):
                            continue
                        number = line + text.count("\n", 0, match.start())
                        where = f"{path.relative_to(ROOT)}:{number}"
                        with self.subTest(where=where, reference=match.group(0)):
                            self.fail(
                                f"{where} names {match.group(0)}, which the code does not name: "
                                "a milestone, an issue or a pull request is progress and history "
                                "(docs/writing-docs.md#references-in-the-code)"
                            )


class ReadmeVersionsTests(unittest.TestCase):
    def test_the_supported_versions_table_gives_the_pins_of_the_code(self):
        python = ".".join(map(str, nexkit.PYTHON))
        # The versions each row's Supported and Tested cells name; Claude Code links its pin.
        pins = {
            "Platform": ([], []),
            "Runner": ([nexkit.RUNNER], [nexkit.RUNNER]),
            "Claude Code": ([], []),
            "Python for NexKit in the pipeline": ([python], [python]),
            "Python for the `nexkit` CLI on your machine": ([f"{python} or newer"], [python]),
        }
        rows = {cells[0]: cells for cells in table(SETUP_PAGE, VERSIONS_HEADER)}
        self.assertTrue(rows, "docs/setup.md has no table of supported versions")
        for name in sorted(set(rows) | set(pins)):
            with self.subTest(row=name):
                self.assertIn(
                    name, pins, f"docs/setup.md has a row for {name}, which the test does not know"
                )
                self.assertIn(name, rows, f"docs/setup.md has no row for {name}")
                found = tuple(VERSION.findall(cell) for cell in rows[name][1:3])
                self.assertEqual(
                    found,
                    pins[name],
                    f"the versions of {name} in docs/setup.md differ from the pins",
                )
        claude = " ".join(rows.get("Claude Code", []))
        self.assertIn(
            "(../nexkit/__init__.py)",
            claude,
            "the Claude Code row of docs/setup.md does not link its pin",
        )
        self.assertNotIn(
            nexkit.CLAUDE_CODE,
            claude,
            "the Claude Code row of docs/setup.md repeats the pinned version",
        )

    def test_every_runner_and_python_the_docs_and_skills_name_is_the_pin(self):
        runner = re.compile(r"ubuntu-\d+\.\d+")
        names = set(runner.findall(SETUP_PAGE.read_text()))
        self.assertEqual(
            names, {nexkit.RUNNER}, "docs/setup.md names a runner other than nexkit.RUNNER"
        )
        python = ".".join(map(str, nexkit.PYTHON))
        files = [AGENTS, README, *DOCS.rglob("*.md"), *(ROOT / "skills").rglob("*.md")]
        for path in files:
            name = path.relative_to(ROOT).as_posix()
            body = path.read_text()
            with self.subTest(file=name):
                self.assertLessEqual(
                    set(runner.findall(body)),
                    {nexkit.RUNNER},
                    f"{name} names a runner other than nexkit.RUNNER ({nexkit.RUNNER})",
                )
                self.assertLessEqual(
                    set(re.findall(r"Python (\d+\.\d+)", body)),
                    {python},
                    f"{name} writes a Python version other than nexkit.PYTHON ({python})",
                )


def release_files():
    """The files that the Releases bullet of the delivery page lists as holding the version."""
    found = RELEASE_FILES.search((DOCS / "delivery.md").read_text())
    assert found, (
        "docs/delivery.md has no Releases bullet that lists where a release sets the version "
        "(the test reads the bullet by its opening words, so change it with the bullet)"
    )
    text = " ".join(found.group(1).split())
    files = {t for t in re.findall(r"`([^`]+)`", text) if (ROOT / t).is_file()}
    return files


def files_with_version():
    """The files a release ships that hold nexkit.__version__."""
    pattern = re.compile(rf"(?<![\d.]){re.escape(nexkit.__version__)}(?![\d.])")
    # An action pinned by its commit names its own release in a comment, such as
    # `actions/setup-python@<sha> # v7.0.0`, which is not NexKit's version.
    action_pin = re.compile(r"^\s*(?:-\s+)?uses:\s+\S+@[0-9a-f]{40}\s+#.*$", re.M)
    paths = [ROOT / "pyproject.toml", README, SETUP_PAGE]
    for top in ("nexkit", ".claude-plugin", "skills"):
        paths.extend(sorted((ROOT / top).rglob("*")))
    found = set()
    for path in paths:
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        try:
            body = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if pattern.search(action_pin.sub("", body)):
            found.add(path.relative_to(ROOT).as_posix())
    return found


class ReleaseVersionTests(unittest.TestCase):
    def test_the_release_list_names_each_file_that_holds_the_version(self):
        listed, found = release_files(), files_with_version()
        version = nexkit.__version__
        for name in sorted(listed | found):
            with self.subTest(file=name):
                self.assertIn(
                    name,
                    found,
                    f"docs/delivery.md lists {name}, which does not hold version {version}",
                )
                self.assertIn(
                    name,
                    listed,
                    f"{name} holds version {version}, "
                    "which docs/delivery.md#releases does not list",
                )

    def test_the_setup_page_installs_the_tag_of_the_version(self):
        lines = [
            line for line in SETUP_PAGE.read_text().splitlines() if "pipx install git+" in line
        ]
        self.assertEqual(len(lines), 1, "docs/setup.md needs one `pipx install git+` line")
        self.assertRegex(
            lines[0],
            rf"@v{re.escape(nexkit.__version__)}(?![\d.])",
            "the pipx install line of docs/setup.md does not install the tag of nexkit.__version__",
        )
        example = ROOT / "nexkit/protocol/v1/examples/calls/describe.answer.json"
        self.assertEqual(json.loads(example.read_text())["engine"], nexkit.__version__)


class PinSourcesTests(unittest.TestCase):
    def test_no_doc_repeats_a_pinned_version(self):
        text = (ROOT / "scripts" / "lint.sh").read_text()
        lint = dict(re.findall(r"^(RUFF|ACTIONLINT)_VERSION=(\S+)$", text, re.M))
        self.assertEqual(
            set(lint),
            {"RUFF", "ACTIONLINT"},
            "scripts/lint.sh does not set each tool's version once",
        )
        pins = {runtime.version for runtime in runtimes.RUNTIMES.values()}
        pins |= {nexkit.PYTHON_IMAGE.split("@")[1], *lint.values()}
        self.assertNotIn("", pins)
        files = [AGENTS, README, *DOCS.rglob("*.md"), *(ROOT / "skills").rglob("*.md")]
        for path in files:
            with self.subTest(file=str(path.relative_to(ROOT))):
                body = path.read_text()
                for pin in sorted(pins):
                    self.assertNotIn(
                        pin, body, f"{path.relative_to(ROOT)} repeats the pinned version {pin}"
                    )


def table(path, header):
    """The rows under the table line that starts with `header`, as lists of stripped cells."""
    lines = path.read_text().splitlines()
    start = next((i + 1 for i, line in enumerate(lines) if line.startswith(header)), len(lines))
    return rows_from(lines, start)


def indented_table(path, header):
    """The rows of the table in a list item, whose header line is `header` once stripped."""
    lines = [line.strip() for line in path.read_text().splitlines()]
    start = next((i + 1 for i, line in enumerate(lines) if line == header), len(lines))
    return rows_from(lines, start)


def tables(path, header):
    """The rows of every table whose header line is `header`, as lists of stripped cells."""
    lines = path.read_text().splitlines()
    rows = []
    for i, line in enumerate(lines):
        if line == header:
            rows += rows_from(lines, i + 1)
    return rows


def rows_from(lines, start):
    """The table rows from `lines[start]` on, as lists of stripped cells."""
    rows = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        if not re.fullmatch(r"[|\s:-]+", line):  # the row of dashes under the header
            rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def people_commands():
    """The subcommands of nexkit/cli.py whose help is not marked (pipeline), with their options."""
    sub = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    helps = {action.dest: action.help or "" for action in sub._choices_actions}
    return {
        name: {option for action in parser._actions for option in action.option_strings}
        for name, parser in sub.choices.items()
        if not helps[name].startswith("(pipeline)")
    }


def named_options(text, bare=None):
    """(command, option) for each option that a `nexkit COMMAND ...` code span or code-block line
    of text names, for a command of people_commands(). With bare, each code span that starts with --
    names an option of the command bare, as (bare, option)."""
    commands = people_commands()
    # A code span such as `nexkit init --app-id ID`, and a line of a code block.
    spans = re.findall(r"`nexkit ([\w-]+)([^`]*)`", text) + re.findall(
        r"^nexkit ([\w-]+)(.*)$", text, re.M
    )
    named = set()
    for name, rest in spans:
        if name not in commands:  # a placeholder such as `nexkit COMMAND --help`
            continue
        named |= {(name, option) for option in re.findall(r"--[\w-]+", rest)}
    if bare:
        for span in re.findall(r"`(--[^`]*)`", text):
            named |= {(bare, option) for option in re.findall(r"--[\w-]+", span)}
    return sorted(named)


def init_configuration():
    """The configuration example of the setup page: its first ```json block after
    `## The configuration nexkit init writes`, parsed."""
    text = SETUP_PAGE.read_text()
    start = text.index("```json\n", text.index("## The configuration nexkit init writes"))
    start += len("```json\n")
    return json.loads(text[start : text.index("\n```", start)])


class ReadmeTests(unittest.TestCase):
    def test_the_configuration_example_is_what_nexkit_init_writes(self):
        block = init_configuration()
        settings = app.settings("nexkit-acme")
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(scaffold, "github_app", return_value=(settings, [])),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                status = cli.main(
                    [
                        "init",
                        "--repo",
                        tmp,
                        "--check",
                        "test=npm test",
                        "--check",
                        "lint=npm run lint",
                        "--setup",
                        "npm ci",
                    ]
                )
            written = json.loads(Path(tmp, config.CONFIG_PATH).read_text())
        self.assertEqual(status, 0)
        self.assertEqual(
            written,
            block,
            "docs/setup.md's configuration example differs from what nexkit init writes",
        )

    def test_the_local_commands_table_lists_each_command_for_people_and_no_other(self):
        rows = table(COMMANDS_PAGE, LOCAL_COMMANDS_HEADER)
        self.assertTrue(rows, "docs/commands.md has no table of local commands")
        commands = people_commands()
        listed = {}
        for row in rows:
            match = COMMAND.fullmatch(row[0])
            self.assertIsNotNone(
                match,
                f"docs/commands.md has the cell {row[0]}; each cell names only `nexkit NAME`, "
                "and `nexkit COMMAND --help` lists the options",
            )
            listed[match.group(1)] = row
        for name in sorted(commands):
            with self.subTest(command=name):
                self.assertIn(name, listed, f"docs/commands.md has no row for nexkit {name}")
        for name in sorted(listed):
            with self.subTest(row=name):
                self.assertIn(
                    name,
                    commands,
                    f"docs/commands.md lists nexkit {name}, which the CLI does not define "
                    "for people",
                )
        for name, row in sorted(listed.items()):
            if name not in commands:
                continue
            for option in sorted(set(re.findall(r"--[\w-]+", " ".join(row)))):
                with self.subTest(command=name, option=option):
                    self.assertIn(
                        option,
                        commands[name],
                        f"docs/commands.md's row of nexkit {name} names {option}, which it lacks",
                    )

    def test_each_nexkit_option_the_readme_and_its_pages_name_exists(self):
        commands = people_commands()
        checked = []
        for page in (README, SETUP_PAGE, COMMANDS_PAGE):
            for name, option in named_options(page.read_text()):
                checked.append((name, option))
                with self.subTest(page=page.name, command=name, option=option):
                    self.assertIn(
                        option,
                        commands[name],
                        f"{page.relative_to(ROOT)} names nexkit {name} {option}, which it lacks",
                    )
        self.assertTrue(checked, "the README and its pages name no option of a nexkit command")


class PluginSkillTests(unittest.TestCase):
    def test_each_skill_of_the_plugin_holds_at_most_1000_words(self):
        skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
        self.assertTrue(skills, "skills/ has no skill of the plugin")
        for skill in skills:
            with self.subTest(skill=skill.parent.name):
                count = words(skill.read_text())
                self.assertLessEqual(
                    count,
                    1000,
                    f"{skill.relative_to(ROOT)} holds {count} words, more than 1,000",
                )


class SetupSkillTests(unittest.TestCase):
    def test_each_nexkit_option_the_setup_skill_names_exists(self):
        commands = people_commands()
        # The skill's files, SKILL.md and those beside it. A code span that starts with -- names an
        # option of nexkit init, as the skill's steps do.
        text = "\n".join(page.read_text() for page in sorted(SETUP_SKILL.parent.glob("*.md")))
        checked = named_options(text, bare="init")
        for name, option in checked:
            with self.subTest(command=name, option=option):
                self.assertIn(
                    option,
                    commands[name],
                    f"skills/setup/ names nexkit {name} {option}, which it lacks",
                )
        self.assertTrue(checked, "skills/setup/ names no option of a nexkit command")

    def test_the_setup_skill_names_each_command_of_the_pipeline(self):
        text = SETUP_SKILL.read_text()
        for name in host.COMMANDS:
            with self.subTest(command=name):
                self.assertTrue(
                    f"/nexkit {name}" in text,
                    f"skills/setup/SKILL.md does not name /nexkit {name}, a host.COMMANDS command",
                )

    def test_the_setup_skill_s_priority_list_without_bug_is_the_default_in_the_code_s_order(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(SETUP_AUTOMATION.read_text().split())
        match = OFFERED_PRIORITY.search(text)
        self.assertIsNotNone(
            match,
            "skills/setup/automation.md does not offer a priority list with bug in it and say "
            "the default is the same list without bug",
        )
        offered = json.loads(match.group(1))
        self.assertIn(
            "bug", offered, "skills/setup/automation.md offers a priority list without bug"
        )
        listed = [name for name in offered if name != "bug"]
        code = config.DEFAULTS["autopilot"]["priority"]
        for name in sorted(set(listed) - set(code)):
            with self.subTest(label=name):
                self.fail(
                    f"skills/setup/automation.md lists {name} in the default priority, "
                    "which config.DEFAULTS autopilot.priority does not hold"
                )
        for name in sorted(set(code) - set(listed)):
            with self.subTest(label=name):
                self.fail(
                    f"skills/setup/automation.md does not list {name} of the default "
                    "autopilot.priority in config.DEFAULTS"
                )
        if set(listed) == set(code):
            self.assertEqual(
                listed,
                code,
                "skills/setup/automation.md gives the default priority in another order than "
                "config.DEFAULTS autopilot.priority",
            )


class OutcomesTests(unittest.TestCase):
    def test_the_outcome_table_lists_each_outcome_the_code_defines_and_no_other(self):
        code = (
            set(report.COMPLETED)
            | set(report.NEEDS_PERSON)
            | state.UNCOUNTED
            | autopilot.CHAINED
            | autopilot.UNCHANGED
            | {state.PAUSED}
        )
        rows = table(STATE_PAGE, OUTCOMES_HEADER)
        self.assertTrue(rows, "docs/state.md has no table of outcomes")
        listed = {name for row in rows for name in re.findall(r"`([a-z_]+)`", row[0])}
        for name in sorted(code):
            with self.subTest(outcome=name):
                self.assertIn(name, listed, f"docs/state.md has no row for outcome {name}")
        for name in sorted(listed):
            with self.subTest(row=name):
                self.assertIn(
                    name,
                    code,
                    f"docs/state.md lists {name}, which the code does not define",
                )

    def test_an_uncounted_outcome_never_says_it_counts_against_a_round_limit(self):
        # Lines are wrapped, so each row is searched with its spaces made one each.
        for row in table(STATE_PAGE, OUTCOMES_HEADER):
            text = " ".join(" ".join(row).split())
            for name in re.findall(r"`([a-z_]+)`", row[0]):
                if name not in state.UNCOUNTED:
                    continue
                with self.subTest(outcome=name):
                    self.assertNotRegex(
                        text,
                        r"counts against `(fix\.max_auto_rounds|conflicts\.max_rounds)`",
                        f"docs/state.md says outcome {name} counts against a round limit, "
                        "which the code never counts",
                    )

    def test_the_page_lists_each_run_status_the_code_defines_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(STATE_PAGE.read_text().split())
        match = re.search(r"its status \(([^)]*)\)", text)
        self.assertIsNotNone(match, "docs/state.md does not list a run marker's statuses")
        listed = {n for n in re.split(r",\s*|\s+or\s+", match.group(1).strip()) if n}
        code = set(state.RUN_ICONS)
        for name in sorted(code - listed):
            with self.subTest(status=name):
                self.fail(f"docs/state.md does not list run status {name}")
        for name in sorted(listed - code):
            with self.subTest(status=name):
                self.fail(f"docs/state.md lists run status {name}, which state.RUN_ICONS lacks")

    def test_the_marker_table_lists_each_field_a_run_marker_holds_and_no_other(self):
        rows = table(STATE_PAGE, MARKER_HEADER)
        self.assertTrue(rows, "docs/state.md has no table of marker fields")
        listed = {name for row in rows for name in re.findall(r"`([a-z_]+)`", row[0])}
        for name in sorted(state.RUN_FIELDS - listed):
            with self.subTest(field=name):
                self.fail(f"docs/state.md has no row for marker field {name}")
        for name in sorted(listed - state.RUN_FIELDS):
            with self.subTest(row=name):
                self.fail(f"docs/state.md lists marker field {name}, which state.RUN_FIELDS lacks")
        # The constant names every field once, so it is left out of the search.
        written = set()
        for path in sorted((ROOT / "nexkit").rglob("*.py")):
            tree = ast.parse(path.read_text())
            own = set()
            if path.name == "state.py" and path.parent.name == "nexkit":
                for node in ast.walk(tree):
                    if isinstance(node, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "RUN_FIELDS" for t in node.targets
                    ):
                        own = set(map(id, ast.walk(node)))
            for node in ast.walk(tree):
                if id(node) in own:
                    continue
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    written.add(node.value)
                elif isinstance(node, ast.keyword) and node.arg:
                    written.add(node.arg)
        for name in sorted(state.RUN_FIELDS - written):
            with self.subTest(written=name):
                self.fail(f"nexkit/ never writes marker field {name} apart from state.RUN_FIELDS")


class StateArtifactsTests(unittest.TestCase):
    def test_the_state_page_lists_each_artifact_that_holds_state_and_no_other(self):
        group = checks.artifact_name("<group>")
        self.assertTrue(
            group.startswith(maintain.CHECK_PARTS),
            "the parallel check artifacts no longer start with maintain.CHECK_PARTS",
        )
        code = {autopilot.RATE_LIMIT, sweepreads.ARTIFACT, checks.artifact_name(""), group}
        match = STATE_ARTIFACTS.search(STATE_PAGE.read_text())
        self.assertIsNotNone(
            match,
            "docs/state.md has no paragraph that starts 'Actions artifacts hold more state'",
        )
        listed = set(re.findall(r"`(nexkit-[\w<>-]+)`", match.group(2)))
        self.assertTrue(listed, "docs/state.md names no artifact that holds state")
        for name in sorted(code - listed):
            with self.subTest(artifact=name):
                self.fail(f"docs/state.md does not list artifact {name}, which the code defines")
        for name in sorted(listed - code):
            with self.subTest(artifact=name):
                self.fail(f"docs/state.md lists artifact {name}, which the code does not define")
        self.assertEqual(
            match.group(1).lower(),
            NUMBERS[len(code)],
            f"docs/state.md says {match.group(1)} artifacts hold state, "
            f"the code defines {len(code)}",
        )


class StateMarkersTests(unittest.TestCase):
    def test_the_state_page_lists_each_marker_the_code_defines_and_no_other(self):
        code = {
            name
            for path in sorted((ROOT / "nexkit").rglob("*.py"))
            for name in MARKER_NAME.findall(path.read_text())
        }
        self.assertTrue(code, "nexkit/ defines no marker")
        rows = table(STATE_PAGE, STATE_MARKERS_HEADER)
        self.assertTrue(rows, "docs/state.md has no table of records and their markers")
        # Only the last cell holds markers, so names in the other cells do not count.
        listed = {name for row in rows for name in re.findall(r"`nexkit:([a-z-]+)`", row[-1])}
        for name in sorted(code - listed):
            with self.subTest(marker=name):
                self.fail(f"docs/state.md does not list marker {name}, which the code defines")
        for name in sorted(listed - code):
            with self.subTest(marker=name):
                self.fail(f"docs/state.md lists marker {name}, which the code does not define")


# Loaded as tests/test_docs_audit.py loads it, since that module imports this one.
spec = importlib.util.spec_from_file_location("docs_audit", ROOT / "scripts" / "docs_audit.py")
docs_audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(docs_audit)


SAMPLE = """---
title: Front matter
# Notes
---
# Title

Words.

   ```text
   # Notes
   ```

| Notes | Other |
| --- | --- |
| # Notes | x |

## Notes
"""


class TextReadsTests(unittest.TestCase):
    def test_no_heading_is_only_a_vague_word(self):
        vague = re.findall(r'"([^"]+)"', rule_9_line("test_no_heading_is_only_a_vague_word"))
        self.assertTrue(vague, "rule 9 names no vague word for the headings")
        self.assertEqual(vague_headings(SAMPLE, vague), [(17, "## Notes")])
        sample = "# `General`:\n\n## General settings\n"
        self.assertEqual(vague_headings(sample, vague), [(1, "# `General`:")])
        found = []
        for path in docs_audit.audited(docs_audit.tracked()):
            text = (ROOT / path).read_text(encoding="utf-8")
            found += [
                f"{path}:{line}: rule 9, no heading is only a vague word: {heading}"
                for line, heading in vague_headings(text, vague)
            ]
        self.assertEqual(found, [], "\n".join(found))

    def test_each_page_opens_with_a_short_paragraph(self):
        match = re.search(
            r"at most (\d+) words", rule_9_line("test_each_page_opens_with_a_short_paragraph")
        )
        self.assertIsNotNone(match, "rule 9 states no word limit for an opening")
        limit = int(match.group(1))
        untitled = [(1, "no `# ` title")]
        self.assertEqual(opening_findings(SAMPLE, limit), [])
        self.assertEqual(opening_findings(SAMPLE.replace("Words.", "- Words."), limit)[0][0], 7)
        long = SAMPLE.replace("Words.", "w " * (limit + 1))
        self.assertEqual(len(opening_findings(long, limit)), 1)
        self.assertEqual(opening_findings(SAMPLE.replace("Words.", "w " * limit), limit), [])
        self.assertEqual(opening_findings(SAMPLE.replace("# Title", "## Title"), limit), untitled)
        self.assertEqual(opening_findings("---\n# Title\n---\nWords.\n", limit), untitled)
        found = []
        for path in docs_audit.audited(docs_audit.tracked()):
            text = (ROOT / path).read_text(encoding="utf-8")
            found += [
                f"{path}:{line}: rule 9, each page opens with a short paragraph: {what}"
                for line, what in opening_findings(text, limit)
            ]
        self.assertEqual(found, [], "\n".join(found))

    def test_no_paragraph_is_too_long(self):
        match = re.search(r"at most (\d+) words", rule_9_line("test_no_paragraph_is_too_long"))
        self.assertIsNotNone(match, "rule 9 states no word limit for a paragraph")
        limit = int(match.group(1))

        def w(n):
            return "w " * n

        self.assertEqual(long_blocks(SAMPLE, limit), [])
        self.assertEqual(
            long_blocks(SAMPLE.replace("Words.", "- " + w(limit + 1)), limit), [(7, limit + 1)]
        )
        self.assertEqual(long_blocks(SAMPLE.replace("Words.", "- " + w(limit)), limit), [])
        self.assertEqual(
            long_blocks(SAMPLE.replace("Words.", w(limit + 1)), limit), [(7, limit + 1)]
        )
        wrapped = "- " + w(50) + "\n  " + w(limit - 49)
        self.assertEqual(long_blocks(SAMPLE.replace("Words.", wrapped), limit), [(7, limit + 1)])
        split = "- " + w(limit) + "\n\n  " + w(limit)
        self.assertEqual(long_blocks(SAMPLE.replace("Words.", split), limit), [])
        skipped = {
            "front matter": SAMPLE.replace("title: Front matter", "title: " + w(limit + 1)),
            "fenced code": SAMPLE.replace("   # Notes", "   " + w(limit + 1)),
            "table": SAMPLE.replace("| # Notes | x |", "| " + w(limit + 1) + "| x |"),
        }
        for part, text in skipped.items():
            with self.subTest(part=part):
                self.assertEqual(long_blocks(text, limit), [])
        found = []
        for path in docs_audit.audited(docs_audit.tracked()):
            text = (ROOT / path).read_text(encoding="utf-8")
            found += [
                f"{path}:{line}: rule 9, no paragraph is too long: {count} words, more than {limit}"
                for line, count in long_blocks(text, limit)
            ]
        self.assertEqual(found, [], "\n".join(found))

    def test_no_passage_is_in_two_files(self):
        match = re.search(r"at least (\d+) words", rule_9_line("test_no_passage_is_in_two_files"))
        self.assertIsNotNone(match, "rule 9 states no word limit for a shared passage")
        limit = int(match.group(1))
        shared = " ".join(f"w{n}" for n in range(limit))
        pair = [
            ("a.md", SAMPLE.replace("Words.", f"Start {shared} end.")),
            ("b.md", f"# B\n\n- Other {shared} tail.\n"),
        ]
        self.assertEqual(shared_passages(pair, limit), [("b.md", 3, "a.md", 7, shared)])
        short = " ".join(f"w{n}" for n in range(limit - 1))
        near = [
            ("a.md", SAMPLE.replace("Words.", f"Start {short} end.")),
            ("b.md", f"# B\n\n- Other {short} tail.\n"),
        ]
        self.assertEqual(shared_passages(near, limit), [])
        paragraph = ("a.md", f"# A\n\n{shared}\n")
        skipped = {
            "front matter": SAMPLE.replace("title: Front matter", f"title: {shared}"),
            "fenced code": SAMPLE.replace("   # Notes", f"   {shared}"),
            "table": SAMPLE.replace("| # Notes | x |", f"| {shared} | x |"),
        }
        for part, text in skipped.items():
            with self.subTest(part=part):
                self.assertEqual(shared_passages([paragraph, ("b.md", text)], limit), [])
        twice = ("a.md", f"# A\n\n{shared}\n\nAnd {shared}\n")
        self.assertEqual(shared_passages([twice], limit), [])
        found = []
        files = [
            (path, (ROOT / path).read_text(encoding="utf-8"))
            for path in docs_audit.audited(docs_audit.tracked())
        ]
        for path, line, first, first_line, passage in shared_passages(files, limit):
            found.append(
                f"{path}:{line}: rule 9, no passage is in two files: "
                f"also {first}:{first_line}: {passage}"
            )
        self.assertEqual(found, [], "\n".join(found))


class DeliveryLabelsTests(unittest.TestCase):
    def test_the_label_table_lists_each_label_the_code_creates_and_no_other(self):
        code = {autopilot.CI_LABEL, autopilot.FLAKY_LABEL, autopilot.DEPENDABOT_LABEL}
        code.add(docs_audit.LABEL)
        # The table is indented in a list item, so its lines are stripped first.
        lines = [line.strip() for line in DELIVERY.read_text().splitlines()]
        start = next(
            (i + 1 for i, line in enumerate(lines) if line.startswith(LABELS_HEADER)),
            len(lines),
        )
        rows = rows_from(lines, start)
        self.assertTrue(rows, "docs/delivery.md has no table of labels")
        bullet = KIND_LABELS.search(" ".join(DELIVERY.read_text().split()))
        self.assertIsNotNone(
            bullet, "docs/delivery.md has no bullet that names the labels of a kind"
        )
        kinds = set(re.findall(r"`([\w-]+)`", bullet.group(1)))
        self.assertTrue(kinds, "docs/delivery.md's bullet names no labels of a kind")
        listed = {name for row in rows for name in re.findall(r"`([\w:-]+)`", row[0])}
        for name in sorted(code):
            with self.subTest(label=name):
                self.assertIn(name, listed, f"docs/delivery.md's label table has no row for {name}")
        for name in sorted(listed - kinds):
            with self.subTest(row=name):
                self.assertIn(
                    name,
                    code,
                    f"docs/delivery.md's label table lists {name}, which the code does not create",
                )


class DeliveryChecklistTests(unittest.TestCase):
    def test_each_checklist_item_names_one_doc_and_asks_for_each_of_its_rules(self):
        cfg = config.validate(json.loads(REPO_CONFIG.read_text()))
        items = cfg["review"]["checklist"]
        self.assertTrue(items, "this repository's review.checklist has no item")
        targets = []
        for number, item in enumerate(items, 1):
            text = textutil.checklist_item(item)
            with self.subTest(item=number):
                found = CHECKLIST_TARGET.match(text)
                self.assertIsNotNone(
                    found,
                    f"item {number} of review.checklist must start with 'The change keeps' and "
                    "name its doc, section or the Agreed decisions, as docs/delivery.md says: "
                    + text,
                )
                page, _, anchor = found.group(1).partition("#")
                if page.endswith("/"):
                    self.assertTrue((ROOT / page).is_dir(), f"item {number}: {page} is no folder")
                else:
                    self.assertTrue((ROOT / page).is_file(), f"item {number}: {page} is no file")
                    if anchor:
                        self.assertIn(
                            anchor,
                            anchors(ROOT / page),
                            f"item {number}: {page} has no heading {anchor}",
                        )
                self.assertRegex(
                    text,
                    CHECKS_EACH_RULE,
                    f"item {number} must ask the review to check the diff against each of its "
                    "rules, as docs/delivery.md says",
                )
                if textutil.person_decides(item):
                    self.assertTrue(
                        anchor, f"item {number} is marked person, so it must name a section"
                    )
                targets.append((number, page, anchor))
        seen = {}
        for number, page, anchor in targets:
            with self.subTest(overlap=number):
                key = (page, anchor)
                self.assertNotIn(
                    key,
                    seen,
                    f"items {seen.get(key)} and {number} name the same rule: "
                    f"{page}{'#' + anchor if anchor else ''}",
                )
                seen.setdefault(key, number)
                if anchor:
                    whole = seen.get((page, ""))
                    self.assertIsNone(
                        whole, f"item {whole} names all of {page}, and item {number} a section"
                    )
                else:
                    sections = [n for n, p, a in targets if p == page and a]
                    self.assertFalse(
                        sections,
                        f"item {number} names all of {page}, and items {sections} a section",
                    )


def mention_texts():
    """What the mention table's row for each outcome must say, from the code: the row's exact
    outcome cell, and the fragments its second cell must contain, which are the code's what to
    do and why. The reasons that hold values filled in at run time, such as a retry's count,
    are compared by their outcome name only."""
    cfg = make_config()
    texts = {
        f"`{outcome}`": (do, why[:1].upper() + why[1:])
        for outcome, (do, why) in report.NEEDS_PERSON.items()
    }
    # What the engine says a plan with questions waits for: the reason of its `needPerson`.
    asked = report.needs_person(
        "planned",
        cfg,
        plan={"questions": ["Which?"]},
        answer=[{"kind": "needPerson", "reason": "question"}],
    )
    # A blocked round on a pull request whose recommended option needs a new plan.
    replanned = report.needs_person(
        "agent_blocked",
        cfg,
        found={
            "pull": 6,
            "questions": [
                {"question": "Q?", "options": ["Split", "Keep"], "recommended": 1, "replans": [1]}
            ],
        },
    )
    # After a stopped `/nexkit go` with no pull request, the step is `/nexkit plan`.
    for outcome, step in report.GO_STOPPED.items():
        texts[f"`{outcome}`"] += (step,)
    texts |= {
        "plan with questions": (asked.split(":\n\n")[0],),
        "plan too large": (report.TOO_LARGE,),
        "plan finds no change": (report.NO_CHANGE_PLAN,),
        "plan or round needs protected paths": (
            autopilot.protected_reason(["x"]).split("(")[0],
            autopilot.protected_reason(["x"]).split(")", 1)[1],
        ),
        # What autopilot says of a `/nexkit go` that failed and said no more.
        "failed `/nexkit go`": (autopilot.failed_reason("go"),),
        "a recommended close": (autopilot.CLOSE_UNFOUNDED,),
        "`ready`, with `merge.auto` off": (report.READY,),
        "`paused`, not resumed": (report.PAUSED_REASON,),
        "`pull_closed`, reopened": (autopilot.person(*autopilot.REOPENED),),
        # The second fragment is the reason that autopilot's wait and `nexkit status` give,
        # which the engine's `replanRecommended` wait gives too (`host.ROUND_WAITS`).
        "`agent_blocked`, on a pull request, a new plan recommended": (
            replanned.split(":\n\n")[0],
            autopilot.REPLAN_IN_PULL[len(autopilot.REPLAN_IN_PULL_DO) + 2 :],
        ),
        "`agent_blocked`, nothing to answer": (
            report.BLOCKED_NOTHING[0],
            report.BLOCKED_NOTHING[1][:1].upper() + report.BLOCKED_NOTHING[1][1:],
            report.BLOCKED_NOTHING_PULL_DO,
        ),
        "`agent_error`, out of time": (
            report.needs_person("agent_error", cfg, found={"timed_out": True}),
            report.needs_person("agent_error", cfg, found={"timed_out": True, "go": True}).split(
                ". The agent"
            )[0],
        ),
        "`review_failed`, cannot sign in": (
            report.needs_person("review_failed", cfg, found={"error": "401"}).rsplit(": `", 1)[0],
        ),
        "NexKit's engine refused to decide": (
            host.refused_reason(host.Refused("x")).rsplit(": `", 1)[0],
        ),
    }
    return texts


class MentionsTests(unittest.TestCase):
    def test_the_mention_table_lists_each_outcome_that_needs_a_person_and_no_other(self):
        rows = table(NEEDS_A_PERSON_PAGE, MENTIONS_HEADER)
        self.assertTrue(rows, "docs/needs-a-person.md has no mention table")
        listed = {name for row in rows for name in re.findall(r"`([a-z_]+)`", row[0])}
        # `pull_closed` and `retry_waiting` are reasons that `nexkit status` and autopilot give,
        # which the table lists beside the outcomes `ready` and `paused`.
        code = set(report.NEEDS_PERSON) | {
            "ready",
            "paused",
            autopilot.PULL_CLOSED,
            autopilot.RETRY_WAITING,
        }
        for name in sorted(code):
            with self.subTest(outcome=name):
                self.assertIn(name, listed, f"docs/needs-a-person.md has no row for {name}")
        for name in sorted(listed):
            with self.subTest(row=name):
                self.assertIn(
                    name,
                    code,
                    f"docs/needs-a-person.md lists {name}, which needs no person",
                )

    def test_each_row_says_what_the_code_writes_in_the_mention(self):
        cells = {row[0]: row[1] for row in table(NEEDS_A_PERSON_PAGE, MENTIONS_HEADER)}
        for label, fragments in mention_texts().items():
            with self.subTest(row=label):
                self.assertIn(label, cells, f"docs/needs-a-person.md has no mention row {label}")
                for fragment in fragments:
                    with self.subTest(row=label, text=fragment):
                        self.assertIn(
                            fragment,
                            cells[label],
                            f"the row {label} of docs/needs-a-person.md lacks the code's text",
                        )

    def test_the_engine_refusal_section_quotes_the_step_of_each_cause_with_and_without_a_pull(self):
        heading = "\n### NexKit's engine refused to decide the next step\n"
        section = NEEDS_A_PERSON_PAGE.read_text().split(heading, 1)[1].split("\n### ", 1)[0]
        link = f" ({autopilot.CHANGED_ENTRY})"
        for cause, steps in host.STEPS.items():
            for pulled, step in zip((False, True), steps, strict=True):
                with self.subTest(cause=cause.__name__, pull=pulled):
                    quoted = step.replace(link, "").replace("{pull}", "N")
                    self.assertIn(
                        quoted,
                        section,
                        f"the section of docs/needs-a-person.md lacks the step of {cause.__name__}"
                        f"{' with a pull request' if pulled else ''}",
                    )
        # At a merge or at the update of a branch with the pull request open, the steps of
        # `host.AT_STEPS` replace those of the cause.
        for where, causes in host.AT_STEPS.items():
            for cause, step in causes.items():
                with self.subTest(cause=cause.__name__, at=where):
                    self.assertIn(
                        step.replace("{pull}", "N"),
                        section,
                        f"the section of docs/needs-a-person.md lacks the step of {cause.__name__}"
                        f" at the {where} of a pull request",
                    )


class AutopilotWaitsTests(unittest.TestCase):
    def test_the_waits_page_quotes_the_steps_of_a_continued_run_that_did_not_start(self):
        text = AUTOPILOT_WAITS_PAGE.read_text()
        self.assertIn(f'"{autopilot.UNSTARTED_DO}"', text)
        self.assertIn(f'"{autopilot.UNSTARTED_PULL_DO.format(pull="N")}"', text)


class CommandsTests(unittest.TestCase):
    def test_the_commands_page_lists_each_command_the_code_accepts_and_no_other(self):
        code = {("issue", command) for command in (*route.ISSUE_COMMANDS, route.TRUST, route.SPLIT)}
        code |= {("pull request", command) for command in route.PR_COMMANDS}
        rows = table(COMMANDS_PAGE, COMMANDS_HEADER)
        self.assertTrue(rows, "docs/commands.md has no table of the comment commands")
        listed = set()
        for row in rows:
            commands = re.findall(r"`/nexkit ([a-z]+)", row[1])
            if not commands:
                continue
            with self.subTest(row=row[0]):
                self.assertIn(
                    row[0],
                    PLACES,
                    f"docs/commands.md has a command row under {row[0]}; add it to PLACES in "
                    "tests/test_docs.py",
                )
                listed |= {(PLACES[row[0]], command) for command in commands}
        for place, command in sorted(code):
            with self.subTest(place=place, command=command):
                self.assertIn(
                    (place, command),
                    listed,
                    f"docs/commands.md has no row for /nexkit {command} on the {place}",
                )
        for place, command in sorted(listed):
            with self.subTest(place=place, command=command):
                self.assertIn(
                    (place, command),
                    code,
                    f"docs/commands.md lists /nexkit {command} on the {place}, which "
                    "nexkit/route.py does not accept",
                )


class AppPermissionsTests(unittest.TestCase):
    def test_the_permissions_table_lists_each_permission_the_app_asks_for_at_its_level(self):
        rows = table(CONFIG_PAGE, PERMISSIONS_HEADER)
        self.assertTrue(rows, "docs/configuration.md has no table of the App's permissions")
        listed = {}
        for row in rows:
            with self.subTest(row=row[0]):
                self.assertIn(
                    row[0],
                    PERMISSION_NAMES,
                    f"docs/configuration.md lists {row[0]}; add it to PERMISSION_NAMES in "
                    "tests/test_docs.py",
                )
                key = PERMISSION_NAMES[row[0]]
                listed[key] = row[1]
                self.assertEqual(
                    "autopilot.dependabot" in row[2],
                    key in app.ALERTS_PERMISSION,
                    f"docs/configuration.md and nexkit/app.py disagree on autopilot.dependabot "
                    f"for {key}",
                )
        code = {**app.PERMISSIONS, **app.ALERTS_PERMISSION}
        for key in sorted(code):
            with self.subTest(permission=key):
                self.assertIn(key, listed, f"docs/configuration.md has no row for permission {key}")
                self.assertEqual(
                    listed[key],
                    code[key],
                    f"docs/configuration.md gives {key} as {listed[key]}, "
                    f"but nexkit/app.py asks for {code[key]}",
                )
        for key in sorted(listed):
            with self.subTest(row=key):
                self.assertIn(
                    key,
                    code,
                    f"docs/configuration.md lists {key}, which nexkit/app.py does not ask for",
                )


def complete_configuration():
    """The complete configuration of the configuration reference: its first ```json block
    after 'A complete configuration'."""
    text = CONFIG_PAGE.read_text()
    start = text.index("```json\n", text.index("A complete configuration")) + len("```json\n")
    return json.loads(text[start : text.index("\n```", start)])


def autopilot_block():
    """The autopilot settings of docs/autopilot.md: its first ```json block, under '## Autopilot'.

    The block holds the members of "autopilot" without the braces of a whole object, so they
    are wrapped in braces before they are parsed."""
    text = AUTOPILOT_PAGE.read_text()
    start = text.index("```json\n", text.index("\n## Autopilot\n")) + len("```json\n")
    return json.loads("{" + text[start : text.index("\n```", start)] + "}")["autopilot"]


def key_rows():
    """The rows of the three key tables of the configuration reference, by their key."""
    return {cells[0].strip("`"): cells for cells in tables(CONFIG_PAGE, KEYS_HEADER)}


def stage_key_rows():
    """The rows of the table of a stage's keys under '## Stages' of the configuration reference.

    Empty when that section has no such table, so the test fails rather than skips."""
    parts = CONFIG_PAGE.read_text().split("\n## Stages\n", 1)
    if len(parts) < 2:
        return []
    lines = parts[1].split("\n## ", 1)[0].splitlines()
    for i, line in enumerate(lines):
        if line == STAGE_KEYS_HEADER:
            return rows_from(lines, i + 1)
    return []


def dotted(cell):
    """The dotted key of a table cell: `"fix": {"max_auto_rounds": 2}` gives fix.max_auto_rounds."""
    value, path = json.loads("{" + cell.strip("`") + "}"), []
    while isinstance(value, dict) and len(value) == 1:
        key, value = next(iter(value.items()))
        path.append(key)
    return ".".join(path)


def is_key(key):
    """Whether config.DEFAULTS defines `key`, top-level or `group.sub` of a group."""
    head, _, sub = key.partition(".")
    if head not in config.DEFAULTS:
        return False
    return not sub or (head in config.GROUPS and sub in config.DEFAULTS[head])


def recorded_ranges():
    """The (minimum, maximum) pairs that validate() checks, by the setting each one is for.

    validate() runs on the complete configuration, with a value in each list that may hold
    several. Checks have limits of their own, outside the tables, so the sample has none."""
    seen = {}
    real = config._positive_int

    def record(value, where, maximum, minimum=1):
        key = re.sub(r"\[\d+\].*", "", where.removeprefix("each wait in "))
        seen.setdefault(key, set()).add((minimum, maximum))
        return real(value, where, maximum, minimum)

    sample = complete_configuration()
    sample["checks"] = []
    sample["autopilot"]["max_parallel"] = 1
    sample["merge"]["after_workflows"] = [{"workflow": "ci.yml", "every": 1}]
    with mock.patch.object(config, "_positive_int", record):
        config.validate(sample)
    return seen


def workflow_triggers():
    """The triggers under `on:` of the workflow template, commented ones included: each key
    two spaces in, with or without a `#` before it."""
    lines = WORKFLOW_TEMPLATE.read_text().splitlines()
    start = lines.index("on:")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i][:1] not in ("", " ")), len(lines)
    )
    block = "\n".join(lines[start:end])
    return set(re.findall(r"^  (?:# )?([a-z_]+):\s*$", block, re.M))


def workflow_permissions():
    """The workflow-level `permissions:` of the workflow template, by name."""
    block = re.search(r"^permissions:\n((?:  .*\n)+)", WORKFLOW_TEMPLATE.read_text(), re.M)
    return dict(re.findall(r"^  ([\w-]+): (\w+)", block.group(1), re.M)) if block else {}


class ConfigurationTests(unittest.TestCase):
    def test_the_runtime_table_lists_each_runtime_the_code_defines_and_no_other(self):
        rows = {cells[0].strip("`"): cells for cells in table(CONFIG_PAGE, RUNTIMES_HEADER)}
        self.assertTrue(rows, "docs/configuration.md has no runtime table")
        for name in sorted(set(rows) | set(runtimes.RUNTIMES)):
            with self.subTest(runtime=name):
                self.assertIn(
                    name,
                    runtimes.RUNTIMES,
                    f"docs/configuration.md has a row for {name}, which the code does not define",
                )
                self.assertIn(name, rows, f"docs/configuration.md has no row for runtime {name}")
                runtime, cells = runtimes.RUNTIMES[name], rows[name]
                self.assertEqual(
                    set(re.findall(r"`([^`]+)`", cells[1])),
                    set(runtime.providers),
                    f"the providers of {name} in docs/configuration.md differ from the code",
                )
                self.assertEqual(
                    re.findall(r"`([^`]+)`", cells[2]),
                    list(runtime.efforts),
                    f"the effort levels of {name} in docs/configuration.md differ from the code",
                )

    def test_the_provider_table_lists_each_provider_the_code_defines_and_no_other(self):
        rows = {cells[0].strip("`"): cells for cells in table(CONFIG_PAGE, PROVIDERS_HEADER)}
        self.assertTrue(rows, "docs/configuration.md has no provider table")
        for name in sorted(set(rows) | set(runtimes.PROVIDERS)):
            with self.subTest(provider=name):
                self.assertIn(
                    name,
                    runtimes.PROVIDERS,
                    f"docs/configuration.md has a row for {name}, which the code does not define",
                )
                self.assertIn(name, rows, f"docs/configuration.md has no row for provider {name}")
                fields = runtimes.PROVIDERS[name].fields
                self.assertEqual(
                    set(FIELD_NAME.findall(rows[name][1])),
                    {key for key, f in fields.items() if f.kind != "secret"},
                    f"the settings of {name} in docs/configuration.md differ from the code",
                )
                self.assertEqual(
                    set(FIELD_NAME.findall(rows[name][2])),
                    {key for key, f in fields.items() if f.kind == "secret"},
                    f"the secret fields of {name} in docs/configuration.md differ from the code",
                )

    def test_the_page_names_each_runtime_that_reports_usage_limits(self):
        text = " ".join(CONFIG_PAGE.read_text().split())  # the sentence wraps across lines
        match = LIMITS.search(text)
        self.assertIsNotNone(
            match, "docs/configuration.md does not name the runtimes that report usage limits"
        )
        named = set(re.findall(r"`([\w-]+)`", match.group(1)))
        reporting = {name for name, runtime in runtimes.RUNTIMES.items() if runtime.reports_limits}
        self.assertEqual(
            named,
            reporting,
            "the runtimes that docs/configuration.md says report usage limits differ from the code",
        )

    def test_the_key_tables_list_each_key_the_code_defines_and_no_other(self):
        rows = key_rows()
        self.assertTrue(rows, "docs/configuration.md has no key tables")
        for key in sorted(rows):
            with self.subTest(row=key):
                self.assertTrue(
                    is_key(key),
                    f"docs/configuration.md has a row for {key}, which the code does not define",
                )
        listed = set(rows)
        for key, value in config.DEFAULTS.items():
            if key in listed:  # a table may list an object whole, as it lists `log`
                continue
            names = [f"{key}.{sub}" for sub in value] if key in config.GROUPS else [key]
            for name in names:
                with self.subTest(key=name):
                    self.assertIn(name, listed, f"docs/configuration.md has no row for {name}")

    def test_the_stage_table_lists_each_stage_key_the_code_defines_and_no_other(self):
        rows = stage_key_rows()
        self.assertTrue(
            rows, "docs/configuration.md has no table of a stage's keys under ## Stages"
        )
        listed = {cells[0].strip("`") for cells in rows}
        for key in sorted(config.STAGE_KEYS - listed):
            with self.subTest(key=key):
                self.fail(f"docs/configuration.md does not list the stage key {key}")
        for key in sorted(listed - config.STAGE_KEYS):
            with self.subTest(key=key):
                self.fail(f"docs/configuration.md lists {key}, which STAGE_KEYS does not define")

    def test_the_cache_field_list_names_each_cache_key_the_code_defines_and_no_other(self):
        section = CONFIG_PAGE.read_text().split("\n## Caches\n", 1)[1].split("\n## ", 1)[0]
        listed = set(FIELD.findall(section))
        self.assertTrue(listed, "docs/configuration.md has no list of a cache entry's fields")
        for key in sorted(config.CACHE_KEYS - listed):
            with self.subTest(key=key):
                self.fail(f"docs/configuration.md does not list the cache field {key}")
        for key in sorted(listed - config.CACHE_KEYS):
            with self.subTest(key=key):
                self.fail(f"docs/configuration.md lists {key}, which CACHE_KEYS does not define")

    def test_the_renamed_table_lists_each_key_the_code_renames_and_no_other(self):
        rows = table(CONFIG_PAGE, RENAMED_HEADER)
        self.assertTrue(rows, "docs/configuration.md has no table of the keys renamed in 2.0")
        listed = {dotted(row[0]): dotted(row[1]) for row in rows}
        for key in sorted(set(config.RENAMED) - set(listed)):
            with self.subTest(key=key):
                self.fail(f"docs/configuration.md does not list the renamed key {key}")
        for key in sorted(set(listed) - set(config.RENAMED)):
            with self.subTest(key=key):
                self.fail(f"docs/configuration.md lists {key}, which RENAMED does not define")
        for key in sorted(set(listed) & set(config.RENAMED)):
            with self.subTest(key=key):
                self.assertEqual(
                    listed[key],
                    config.RENAMED[key],
                    f"docs/configuration.md moves {key} to {listed[key]}, "
                    f"but RENAMED moves it to {config.RENAMED[key]}",
                )

    def test_the_pages_list_each_secret_an_older_workflow_can_pass_and_no_other(self):
        code = {*runtimes.DECLARED_SECRETS, *config.APP_SECRETS.values()}
        for page in (CONFIG_PAGE, TROUBLESHOOTING_PAGE):
            with self.subTest(page=page.name):
                text = " ".join(page.read_text().split())
                match = ONE_BY_ONE.search(text)
                self.assertIsNotNone(
                    match,
                    f"{page.name} does not list the secrets an older workflow can pass one by one",
                )
                listed = set(re.findall(r"`(\w+)`", match.group(1)))
                for name in sorted(listed - code):
                    with self.subTest(secret=name):
                        self.fail(
                            f"{page.name} lists {name}, which DECLARED_SECRETS and APP_SECRETS "
                            "do not define"
                        )
                for name in sorted(code - listed):
                    with self.subTest(secret=name):
                        self.fail(f"{page.name} does not list the secret {name}")

    def test_each_key_row_gives_the_code_default_and_range(self):
        seen = recorded_ranges()
        rows = key_rows()
        for key, cells in sorted(rows.items()):
            if not is_key(key):  # the test above names it
                continue
            with self.subTest(row=key):
                code = config.setting(config.DEFAULTS, key)
                span = re.fullmatch(r"`([^`]+)`", cells[1])
                if span:
                    self.assertEqual(
                        json.loads(span.group(1)),
                        code,
                        f"the default of {key} in docs/configuration.md differs from the code",
                    )
                else:  # `agents`, `stages` and `github_app` have no single default
                    self.assertIsInstance(code, dict, f"the default of {key} is not an object")
                found = {(int(a), int(b)) for a, b in re.findall(r"(\d+) to (\d+)", cells[2])}
                self.assertEqual(
                    found,
                    seen.get(key, set()),
                    f"the range of {key} in docs/configuration.md differs from validate()",
                )
        retry = rows["retry.wait_minutes"][2]
        self.assertIn(
            f"at most {config.MAX_RETRIES} waits",
            retry,
            "the retry.wait_minutes row differs from validate()",
        )

    def test_the_complete_configuration_lists_each_key_the_code_defines_and_no_other(self):
        block = complete_configuration()
        sections = [("", config.DEFAULTS, block)]
        sections += [(f"{g}.", config.DEFAULTS[g], block.get(g, {})) for g in config.GROUPS]
        for where, defined, listed in sections:
            for key in sorted(set(defined) | set(listed)):
                with self.subTest(key=where + key):
                    if key in defined:
                        self.assertIn(
                            key, listed, f"the complete configuration has no {where}{key}"
                        )
                    else:
                        self.fail(
                            f"the complete configuration lists {where}{key}, "
                            "which the code does not define"
                        )

    def test_the_complete_configuration_holds_each_default_it_says_it_does(self):
        block = complete_configuration()
        full = config.validate(copy.deepcopy(block))
        # `agents` and `github_app` are the block's own, as `nexkit init` writes them.
        base = config.validate({"agents": block["agents"], "github_app": block["github_app"]})
        for key in config.DEFAULTS:
            if key in ("setup", "checks"):  # `nexkit init` writes these too
                continue
            with self.subTest(key=key):
                self.assertEqual(
                    full[key],
                    base[key],
                    f"the complete configuration sets {key} to something but its default",
                )

    def test_the_workflow_file_table_lists_each_trigger_of_the_template(self):
        listed = {cells[0].strip("`") for cells in table(WORKFLOW_PAGE, TRIGGERS_HEADER)}
        self.assertTrue(listed, "docs/workflow-file.md has no trigger table")
        for trigger in sorted(listed - workflow_triggers()):
            with self.subTest(trigger=trigger):
                self.fail(
                    f"the trigger table of docs/workflow-file.md lists {trigger}, "
                    "which nexkit/templates/workflow.yml lacks"
                )
        for trigger in sorted(workflow_triggers() - listed):
            with self.subTest(trigger=trigger):
                self.fail(f"the trigger table of docs/workflow-file.md has no row for {trigger}")

    def test_the_app_upgrade_lists_each_workflow_permission_of_the_template(self):
        match = UPGRADE_PERMISSIONS.search(CONFIG_PAGE.read_text())
        self.assertIsNotNone(
            match,
            "docs/configuration.md has no list of workflow permissions in step 5 "
            "of the App upgrade",
        )
        template = workflow_permissions()
        self.assertTrue(
            template, "nexkit/templates/workflow.yml has no top-level permissions block"
        )
        listed = set(re.findall(r"`([\w-]+)`", match.group(1)))
        level = match.group(2)
        for name in sorted(listed - set(template)):
            with self.subTest(permission=name):
                self.fail(
                    f"step 5 of the App upgrade lists {name}, which nexkit/templates/workflow.yml "
                    "does not set"
                )
        for name in sorted(set(template) - listed):
            with self.subTest(permission=name):
                self.fail(
                    f"nexkit/templates/workflow.yml sets {name}, which step 5 of the App upgrade "
                    "does not list"
                )
        for name in sorted(listed & set(template)):
            with self.subTest(permission=name):
                self.assertEqual(
                    template[name],
                    level,
                    f"nexkit/templates/workflow.yml gives {name} as {template[name]}, "
                    f"but step 5 of the App upgrade says {level}",
                )


REFUSALS_LEAD = "- NexKit refuses, and `nexkit doctor` says why:"
# Each refusal of a check's `unaffected_by` as docs/checks.md words it, a fragment of the code's
# message, and a list of patterns that the code refuses with that message.
REFUSALS = [
    ("a pattern that is empty", "is empty", [""]),
    ("a pattern that is only `!`", "is only `!`", ["!"]),
    ("a pattern that starts with `/`", "starts with `/`", ["/docs/**"]),
    ("a pattern that ends with `/`", "ends with `/`", ["docs/"]),
    ("`**` inside a segment", "inside a segment", ["docs/a**"]),
    ("an empty, `.` or `..` segment", "empty, `.` or `..` segment", ["docs//a"]),
    ("a `[` without its `]`", "without its `]`", ["a[bc"]),
    ("a `]` without its `[`", "without its `[`", ["a]"]),
    ("an empty `[]`", "empty `[]`", ["a[]"]),
    ("a range that runs backwards, such as `[z-a]`", "is not a valid glob", ["[z-a]"]),
    ("a pattern longer than 200 characters", "at most 200 characters", ["a" * 201]),
    ("a list whose first pattern starts with `!`", "starts with `!` but is first", ["!docs/**"]),
    ("a list that names a pattern twice", "lists a pattern twice", ["docs/**", "docs/**"]),
    (
        "a list of more than 50 patterns",
        "must be a list of at most",
        [f"d{i}/**" for i in range(config.MAX_UNAFFECTED + 1)],
    ),
]


def refusal_entries():
    """The entries under the refusal lead-in of docs/checks.md, one nested line each."""
    lines = CHECKS_PAGE.read_text().splitlines()
    start = next((i + 1 for i, line in enumerate(lines) if line == REFUSALS_LEAD), len(lines))
    entries = []
    for line in lines[start:]:
        if not line.startswith("  - "):
            break
        entries.append(line[4:])
    return entries


def fixed_text(node):
    """The text of a message argument: a string, or an f-string with `{}` for each value."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value if isinstance(part, ast.Constant) else "{}" for part in node.values
        )
    return None


def refusal_messages():
    """The messages of the refusals the code makes: the first argument of each GlobError in
    nexkit/globs.py and each _fail in config._unaffected_by. A re-raise such as "'{}' {}" holds
    no text of its own, so it is left out."""
    sources = [
        (ast.parse((ROOT / "nexkit/globs.py").read_text()), "GlobError"),
        (ast.parse(inspect.getsource(config._unaffected_by)), "_fail"),
    ]
    found = []
    for tree, name in sources:
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == name
                and node.args
            ):
                continue
            text = fixed_text(node.args[0])
            if text is None:  # not a string the test can read: it names the expression
                found.append(ast.unparse(node.args[0]))
            elif text.replace("{}", "").strip(" '\":"):
                found.append(text)
    return found


class UnaffectedByTests(unittest.TestCase):
    def test_the_page_lists_each_refusal_of_the_code_and_no_other(self):
        entries = refusal_entries()
        self.assertTrue(entries, f"docs/checks.md has no list under {REFUSALS_LEAD!r}")
        tabled = [entry for entry, _, _ in REFUSALS]
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertIn(
                    entry, tabled, f"docs/checks.md lists {entry}, which the code does not refuse"
                )
        for entry in tabled:
            with self.subTest(entry=entry):
                self.assertIn(entry, entries, f"docs/checks.md has no entry for {entry}")
        for message in refusal_messages():
            with self.subTest(message=message):
                self.assertTrue(
                    any(fragment in message for _, fragment, _ in REFUSALS),
                    f'the code refuses "{message}", which docs/checks.md does not list',
                )

    def test_the_code_refuses_each_listed_pattern(self):
        for entry, fragment, patterns in REFUSALS:
            with self.subTest(entry=entry):
                raw = {"checks": [{"name": "e2e", "run": "x", "unaffected_by": patterns}]}
                with self.assertRaisesRegex(config.ConfigError, re.escape(fragment)):
                    config.validate(with_claude(raw))


# The phrase that opens the list of step files on docs/checks.md. Only that list has it.
STEP_FILES_LEAD = "run without the files of the step that runs them ("


class ChecksPageTests(unittest.TestCase):
    def test_the_page_lists_each_step_file_the_code_drops_and_no_other(self):
        text = " ".join(CHECKS_PAGE.read_text().split())
        parts = text.split(STEP_FILES_LEAD, 1)
        self.assertEqual(len(parts), 2, "docs/checks.md does not list the step files")
        listed = re.findall(r"`(\w+)`", parts[1].split(")", 1)[0])
        self.assertTrue(listed, "docs/checks.md lists no step file")
        for name in sorted({n for n in listed if listed.count(n) > 1}):
            with self.subTest(name=name):
                self.fail(f"docs/checks.md lists the step file {name} more than once")
        for name in sorted(set(checks.STEP_FILES) - set(listed)):
            with self.subTest(name=name):
                self.fail(f"docs/checks.md does not list the step file {name}")
        for name in sorted(set(listed) - set(checks.STEP_FILES)):
            with self.subTest(name=name):
                self.fail(f"docs/checks.md lists {name}, which checks.STEP_FILES does not hold")

    def test_the_field_list_names_each_check_key_the_code_defines_and_no_other(self):
        section = CHECKS_PAGE.read_text().split("\n## Checks\n", 1)[1].split("\n### ", 1)[0]
        listed = set(FIELD.findall(section))
        self.assertTrue(listed, "docs/checks.md has no list of a check's fields")
        for key in sorted(config.CHECK_KEYS - listed):
            with self.subTest(key=key):
                self.fail(f"docs/checks.md does not list the check field {key}")
        for key in sorted(listed - config.CHECK_KEYS):
            with self.subTest(key=key):
                self.fail(f"docs/checks.md lists {key}, which CHECK_KEYS does not define")

    def test_the_page_names_the_limits_of_check_heads(self):
        # The list under NEXKIT_CHECK_VERIFIED_SHA, up to the next section.
        parts = CHECKS_PAGE.read_text().split("Each check also gets `NEXKIT_CHECK_VERIFIED_SHA`", 1)
        self.assertEqual(
            len(parts), 2, "docs/checks.md does not describe NEXKIT_CHECK_VERIFIED_SHA"
        )
        section = parts[1].split("\n### ", 1)[0]
        self.assertIn(f"{state.MAX_PASSED} checks", section)
        self.assertIn(f"{state.MAX_COMMANDS} commands", section)


class AutopilotPageTests(unittest.TestCase):
    def test_the_settings_block_lists_each_autopilot_key_the_code_defines_and_no_other(self):
        listed = autopilot_block()
        defined = config.DEFAULTS["autopilot"]
        for key in sorted(set(defined) - set(listed)):
            with self.subTest(key=key):
                self.fail(f"docs/autopilot.md does not list autopilot.{key}")
        for key in sorted(set(listed) - set(defined)):
            with self.subTest(key=key):
                self.fail(
                    f"docs/autopilot.md lists autopilot.{key}, "
                    "which config.DEFAULTS does not define"
                )

    def test_the_settings_block_holds_each_default_but_enabled(self):
        listed = autopilot_block()
        defined = config.DEFAULTS["autopilot"]
        # The block turns autopilot on to show it, so `enabled` differs from its default on purpose.
        for key in sorted((set(listed) & set(defined)) - {"enabled"}):
            with self.subTest(key=key):
                self.assertEqual(
                    listed[key],
                    defined[key],
                    f"docs/autopilot.md shows autopilot.{key} as {listed[key]!r}, "
                    f"but config.DEFAULTS defaults it to {defined[key]!r}",
                )


class CiPageTests(unittest.TestCase):
    def test_the_page_lists_each_default_priority_label_in_the_code_s_order_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(CI_PAGE.read_text().split())
        match = DEFAULT_ORDER.search(text)
        self.assertIsNotNone(
            match,
            "docs/ci-on-the-default-branch.md does not give the default order "
            "of autopilot.priority",
        )
        listed = re.findall(r"`([\w:-]+)`", match.group(1))
        code = config.DEFAULTS["autopilot"]["priority"]
        for name in sorted(set(listed) - set(code)):
            with self.subTest(label=name):
                self.fail(
                    f"docs/ci-on-the-default-branch.md lists {name}, "
                    "which the default autopilot.priority does not hold"
                )
        for name in sorted(set(code) - set(listed)):
            with self.subTest(label=name):
                self.fail(
                    f"docs/ci-on-the-default-branch.md does not list {name} "
                    "of the default autopilot.priority"
                )
        if set(listed) == set(code):
            self.assertEqual(
                listed,
                code,
                "docs/ci-on-the-default-branch.md gives the default priority in another order "
                "than config.DEFAULTS does",
            )


class ArchitectureTests(unittest.TestCase):
    def test_the_page_has_a_section_for_each_part(self):
        for part in (
            "the-package",
            "the-workflows-and-their-jobs",
            "tokens-and-secrets",
            "state",
            "the-engine-and-its-hosts",
            "the-plugin",
        ):
            self.assertIn(part, anchors(ARCH), f"docs/architecture.md has no section {part}")

    def test_each_job_has_a_row_with_its_tokens_and_secrets(self):
        rows = {(row[0], row[1]): row for row in table(ARCH, JOBS_HEADER)}
        self.assertTrue(rows, "docs/architecture.md has no job table")
        jobs = set()
        for file in WORKFLOWS:
            text = (ROOT / ".github/workflows" / file).read_text()
            for name, job in jobs_of(text).items():
                key = (f"`{file}`", f"`{name}`")
                jobs.add(key)
                self.assertIn(key, rows, f"docs/architecture.md has no row for {file} job {name}")
                row = rows[key]
                self.assertEqual(
                    dict(re.findall(r"([\w-]+): (read|write)", row[2])),
                    permissions_of(job),
                    f"the job token of {file} job {name} differs from its workflow",
                )
                self.assertEqual(
                    dict(re.findall(r"([\w-]+): (read|write)", row[3])),
                    dict(re.findall(r"^\s+permission-([\w-]+): (\w+)", job, re.M)),
                    f"the App token of {file} job {name} differs from its workflow",
                )
                self.assertEqual(
                    row[4] == "none",
                    re.search(r"secrets[.\[]", job) is None,
                    f"the secrets of {file} job {name} differ from its workflow",
                )
        for key in rows:
            self.assertIn(
                key, jobs, f"docs/architecture.md has a row for {key[0]} {key[1]}, no job"
            )

    def test_each_module_has_a_row(self):
        firsts = [row[0] for row in table(ARCH, MODULES_HEADER)]
        self.assertTrue(firsts, "docs/architecture.md has no module table")
        for p in sorted((ROOT / "nexkit").iterdir()):
            if p.is_dir() and p.name != "__pycache__":
                name = f"{p.name}/"
            elif p.suffix == ".py":
                name = p.name
            else:
                continue
            self.assertTrue(
                any(f"`{name}`" in cell for cell in firsts),
                f"docs/architecture.md has no row for nexkit/{name}",
            )

    def test_each_folder_row_names_each_module_of_its_folder_and_no_other(self):
        compared = 0
        for row in table(ARCH, MODULES_HEADER):
            match = re.fullmatch(r"`(\w+)/`", row[0])
            if match is None:
                continue
            folder = match.group(1)
            listed = set(re.findall(r"`(\w+\.py)`", row[1])) - {"__init__.py"}
            if not listed:
                continue
            compared += 1
            files = {p.name for p in (ROOT / "nexkit" / folder).glob("*.py")} - {"__init__.py"}
            for name in sorted(files - listed):
                with self.subTest(module=f"{folder}/{name}"):
                    self.fail(
                        f"docs/architecture.md's {folder}/ row does not name nexkit/{folder}/{name}"
                    )
            for name in sorted(listed - files):
                with self.subTest(module=f"{folder}/{name}"):
                    self.fail(
                        f"docs/architecture.md's {folder}/ row names {name}, "
                        f"which nexkit/{folder}/ does not hold"
                    )
        self.assertGreater(compared, 0, "docs/architecture.md names no module in a folder row")

    def test_the_engine_row_names_each_module_of_the_engine_and_no_other(self):
        row = next((r for r in table(ARCH, MODULES_HEADER) if r[0] == "`engine/`"), None)
        self.assertIsNotNone(row, "docs/architecture.md has no row for nexkit/engine/")
        listed = ENGINE_MODULE.findall(row[1])
        for name in sorted({n for n in listed if listed.count(n) > 1}):
            with self.subTest(module=name):
                self.fail(f"docs/architecture.md's engine row names {name} more than once")
        engine = ROOT / "nexkit" / "engine"
        files = {
            f"{p.name}/" if p.is_dir() else p.name
            for p in engine.iterdir()
            if (p.is_dir() and p.name != "__pycache__") or p.suffix == ".py"
        }
        for name in sorted(files - set(listed)):
            with self.subTest(module=name):
                self.fail(f"docs/architecture.md's engine row does not name nexkit/engine/{name}")
        for name in sorted(set(listed) - files):
            with self.subTest(module=name):
                self.fail(
                    f"docs/architecture.md's engine row names nexkit/engine/{name}, "
                    "which does not exist"
                )

    def test_the_script_table_lists_each_file_of_scripts_and_no_other(self):
        rows = table(ARCH, SCRIPTS_HEADER)
        self.assertTrue(rows, "docs/architecture.md has no script table")
        bare = [row[0] for row in rows if not re.fullmatch(r"`[^`]+`", row[0])]
        self.assertEqual(bare, [], "docs/architecture.md's script table names no file in backticks")
        listed = {row[0].strip("`") for row in rows}
        files = {p.name for p in (ROOT / "scripts").iterdir() if p.is_file()}
        for name in sorted(files - listed):
            with self.subTest(script=name):
                self.fail(f"docs/architecture.md has no row for scripts/{name}")
        for name in sorted(listed - files):
            with self.subTest(script=name):
                self.fail(f"docs/architecture.md has a row for scripts/{name}, which is not a file")

    def test_the_job_diagram_shows_each_job_of_the_pipeline_and_the_order_it_waits_in(self):
        lines = job_diagram(ARCH)
        self.assertIsNotNone(lines, "docs/architecture.md has no mermaid diagram of its jobs")
        self.assertEqual(lines[0], "flowchart LR", "the job diagram is not a flowchart LR")
        edges = set()
        for line in lines[1:]:
            self.assertIsNotNone(
                re.fullmatch(r"\w+(?:\s*-->\s*\w+)+", line),
                f"the job diagram line `{line}` is not a plain chain of arrows",
            )
            names = [name.strip() for name in line.split("-->")]
            edges.update(zip(names, names[1:], strict=False))
        nodes = {name for edge in edges for name in edge}
        jobs = jobs_of((ROOT / ".github/workflows/pipeline.yml").read_text())
        needs = {}
        for name, body in jobs.items():
            self.assertIsNone(
                re.search(r"^    needs:\s*$", body, re.M),
                f"pipeline.yml job {name} sets its needs: over several lines, which the test "
                "does not read",
            )
            found = re.search(r"^    needs: (\[.*\]|\w+)$", body, re.M)
            needs[name] = set(re.findall(r"\w+", found.group(1))) if found else set()
        for name in sorted(jobs):
            with self.subTest(job=name):
                self.assertIn(
                    name, nodes, f"the job diagram has no entry for pipeline.yml job {name}"
                )
        for name in sorted(nodes - set(jobs)):
            with self.subTest(job=name):
                self.fail(f"the job diagram names {name}, which pipeline.yml does not define")
        for before, after in sorted(edges):
            with self.subTest(arrow=f"{before} --> {after}"):
                self.assertIn(
                    before,
                    needs.get(after, set()),
                    f"the job diagram's arrow {before} --> {after} is not in the needs: "
                    f"of {after} in pipeline.yml",
                )
        waits = {}
        for before, after in edges:
            waits.setdefault(after, set()).add(before)
        for name in sorted(nodes | set(jobs)):
            shown, wanted = waited_for(waits, name), waited_for(needs, name)
            for other in sorted(shown ^ wanted):
                with self.subTest(job=name, waits_for=other):
                    side = "the job diagram" if other in shown else "pipeline.yml"
                    self.fail(f"{name} waits for {other} in {side} only, not in the other")


def job_if(job):
    """The `if:` of a job's text, one line or folded over lines, with its words joined by spaces."""
    match = JOB_IF.search(job)
    return " ".join((match.group(1) or match.group(2) or "").split()) if match else ""


def actions_named(text):
    """The actions that the `if:` text `text` tests as `needs.route.outputs.action`. A test
    negated with `!` names the other actions of ALL_ACTIONS."""
    named = set()
    for match in ACTION_TEST.finditer(text):
        tested = set(json.loads(match.group(1))) if match.group(1) else {match.group(2)}
        if text[: match.start()].endswith("!"):
            tested = ALL_ACTIONS - tested
        named |= tested
    return named


def job_actions(jobs, name, seen):
    """The actions that run the job `name`: those its `if:` tests, or, when it tests none, those of
    the jobs its `if:` reads, other than route."""
    seen.add(name)
    text = job_if(jobs[name])
    named = actions_named(text)
    if named:
        return named
    actions = set()
    for other in re.findall(r"needs\.(\w+)\.", text):
        if other != "route" and other not in seen:
            actions |= job_actions(jobs, other, seen)
    return actions


def always_runs(jobs, name):
    """Whether the job `name` runs for each action it runs for: its `if:` tests nothing else."""
    rest = ACTION_TEST.sub("", job_if(jobs[name]))
    return not re.sub(r"always\(\)|&&|\|\||[()!\s]", "", rest)


class HowItWorksTests(unittest.TestCase):
    def test_the_run_table_has_a_row_for_each_job_of_the_pipeline(self):
        rows = {row[0]: row for row in table(HOW_IT_WORKS_PAGE, RUN_JOBS_HEADER)}
        self.assertTrue(rows, "docs/how-it-works.md has no job table")
        jobs = jobs_of((ROOT / ".github/workflows/pipeline.yml").read_text())
        for name, job in sorted(jobs.items()):
            self.assertIn(
                f"`{name}`", rows, f"docs/how-it-works.md has no row for pipeline.yml job {name}"
            )
            named = dict(re.findall(r"`([\w-]+): (read|write)`", rows[f"`{name}`"][2]))
            for permission, level in named.items():
                self.assertEqual(
                    level,
                    permissions_of(job).get(permission),
                    f"the row of {name} in docs/how-it-works.md differs from its workflow "
                    f"on {permission}",
                )
        for key in rows:
            self.assertIn(
                key.strip("`"),
                jobs,
                f"docs/how-it-works.md has a row for {key}, which pipeline.yml does not define",
            )
        match = RUN_HEADING.search(HOW_IT_WORKS_PAGE.read_text())
        self.assertIsNotNone(match, "docs/how-it-works.md has no heading 'One run, <number> jobs'")
        self.assertEqual(
            match.group(1),
            NUMBERS[len(jobs)],
            f"the heading of docs/how-it-works.md says {match.group(1)} jobs; "
            f"pipeline.yml has {len(jobs)}",
        )

    def test_the_run_table_gives_the_commands_that_run_each_job(self):
        rows = {row[0]: row for row in table(HOW_IT_WORKS_PAGE, RUN_JOBS_HEADER)}
        jobs = jobs_of((ROOT / ".github/workflows/pipeline.yml").read_text())
        # The row of maintain is read against maintain.TASKS by the next test.
        self.assertEqual(job_actions(jobs, "maintain", set()), {"maintain"})
        for name in sorted(set(jobs) - {"maintain"}):
            with self.subTest(job=name):
                self.assertIn(f"`{name}`", rows, f"docs/how-it-works.md has no row for {name}")
                cell = rows[f"`{name}`"][1]
                if not job_if(jobs[name]):
                    self.assertEqual(cell, "every event", f"the row of {name} runs for every event")
                    continue
                ran = {
                    COMMAND_OF_ACTION[action]
                    for action in job_actions(jobs, name, set())
                    if action in COMMAND_OF_ACTION
                }
                # The commands that lead the cell, before a qualifier such as "with sharded checks".
                listed = set()
                for item in cell.split(", "):
                    if item not in COMMAND_OF_ACTION.values():
                        break
                    listed.add(item)
                for command in sorted(ran - listed):
                    with self.subTest(command=command):
                        self.fail(
                            f"the row of {name} in docs/how-it-works.md does not list {command}, "
                            "which pipeline.yml runs the job for"
                        )
                for command in sorted(listed - ran):
                    with self.subTest(command=command):
                        self.fail(
                            f"the row of {name} in docs/how-it-works.md lists {command}, which "
                            "pipeline.yml does not run the job for"
                        )

    def test_the_maintain_row_lists_each_task_of_maintain_and_no_other(self):
        rows = {row[0]: row for row in table(HOW_IT_WORKS_PAGE, RUN_JOBS_HEADER)}
        self.assertIn("`maintain`", rows, "docs/how-it-works.md has no row for maintain")
        cell = rows["`maintain`"][1]
        covered = {task for tasks in MAINTAIN_RUNS_FOR.values() for task in tasks}
        for task in sorted(set(maintain.TASKS) - covered):
            with self.subTest(task=task):
                self.fail(
                    f"no phrase of the maintain row in docs/how-it-works.md covers {task}, "
                    "which maintain.TASKS defines"
                )
        for task in sorted(covered - set(maintain.TASKS)):
            with self.subTest(task=task):
                self.fail(f"MAINTAIN_RUNS_FOR maps to {task}, which maintain.TASKS does not define")
        for phrase in MAINTAIN_RUNS_FOR:
            if phrase not in cell:
                with self.subTest(phrase=phrase):
                    self.fail(f"the maintain row in docs/how-it-works.md does not say {phrase!r}")
        # Each phrase goes, longest first, so that a phrase inside another is taken with it.
        rest = cell
        for phrase in sorted(MAINTAIN_RUNS_FOR, key=len, reverse=True):
            rest = rest.replace(phrase, "")
        if not re.fullmatch(r"[\s,]*(?:\band\b[\s,]*)*", rest):
            entry = " ".join(re.sub(r"\band\b|,", " ", rest).split())
            self.fail(
                f"the maintain row in docs/how-it-works.md lists {entry!r}, which no task "
                "of maintain.TASKS handles"
            )

    def test_the_artifact_table_lists_what_report_downloads_for_each_command(self):
        commands = {**route.ISSUE_COMMANDS, **route.PR_COMMANDS}
        rows = table(LOGS_PAGE, REPORT_ARTIFACTS_HEADER)
        self.assertTrue(
            rows, "docs/logs-and-artifacts.md has no table of the artifacts report reads"
        )
        # {(action, artifact): True when the page says the artifact is read under a condition}
        page = {}
        for row in rows:
            for command in re.findall(r"`(\w+)`", row[0]):
                if command not in commands:
                    self.fail(f"docs/logs-and-artifacts.md lists {command}, which is no command")
                for part in row[1].split(";"):
                    conditional = bool(re.sub(r"`[^`]*`|\band\b|,", "", part).strip())
                    for artifact in re.findall(r"`(nexkit-[\w-]+)`", part):
                        page[(commands[command], artifact)] = conditional
        jobs = jobs_of((ROOT / ".github/workflows/pipeline.yml").read_text())
        downloads = [
            step
            for step in jobs["report"].split("\n      - ")
            if "actions/download-artifact@" in step
        ]
        self.assertTrue(downloads, "the report job of pipeline.yml downloads no artifact")
        # {(action, artifact): True when the job that report waits for may not run for it}
        code = {}
        for step in downloads:
            artifact = re.search(r"^\s+name: (\S+)$", step, re.M)
            producer = re.search(r"if: needs\.(\w+)\.result != 'skipped'", step)
            if not artifact or not producer:
                self.fail(f"a download step of the report job names no artifact or no job:\n{step}")
            for action in job_actions(jobs, producer.group(1), set()):
                pair = (action, artifact.group(1))
                code[pair] = not always_runs(jobs, producer.group(1))
        for key in sorted(set(code) - set(page)):
            with self.subTest(pair=key):
                self.fail(
                    f"docs/logs-and-artifacts.md does not list {key[1]} for {key[0]}, "
                    "which report downloads"
                )
        for key in sorted(set(page) - set(code)):
            with self.subTest(pair=key):
                self.fail(
                    f"docs/logs-and-artifacts.md lists {key[1]} for {key[0]}, "
                    "which report never downloads"
                )
        when = {True: "under a condition", False: "always"}
        for key in sorted(set(code) & set(page)):
            if code[key] != page[key]:
                with self.subTest(pair=key):
                    self.fail(
                        f"docs/logs-and-artifacts.md has {key[1]} read "
                        f"{when[page[key]]} for {key[0]}, "
                        f"but the job that report waits for has it read {when[code[key]]}"
                    )


def decision(path):
    """The number, title and status of the decision file `path`, or None if a line is missing."""
    text = path.read_text()
    title = DECISION_TITLE.match(text)
    status = DECISION_STATUS.search(text)
    if not title or not status:
        return None
    return title.group(1), title.group(2), status.group(1)


class DecisionsTests(unittest.TestCase):
    def test_each_decision_file_follows_the_template(self):
        files = sorted(DECISIONS.glob("*.md"))
        self.assertTrue(files, "docs/decisions/ has no decision")
        for file in files:
            match = DECISION_FILE.fullmatch(file.name)
            self.assertIsNotNone(match, f"docs/decisions/{file.name} is not d<n>-<slug>.md")
            text = file.read_text()
            title = DECISION_TITLE.match(text)
            self.assertIsNotNone(title, f"{file.name} has no title '# D<n>. <title>'")
            self.assertEqual(title.group(1), match.group(1), f"{file.name} has another number")
            self.assertRegex(text, DECISION_STATUS, f"{file.name} has no status Agreed or Proposed")
            for heading in ("Context", "Decision", "Consequences"):
                section = re.compile(rf"^## {heading}$", re.M)
                self.assertRegex(text, section, f"{file.name} has no {heading} section")

    def test_the_index_has_one_row_for_each_decision_file(self):
        rows = table(DECISIONS_INDEX, DECISIONS_HEADER)
        self.assertTrue(rows, "docs/decisions.md has no table of decisions")
        listed = set()
        for cells in rows:
            if len(cells) == 3 and cells[2].startswith("Superseded by"):
                # A superseded decision has no file: its row names the live decisions that
                # replaced it and links its last text in git (docs/writing-docs.md#decisions).
                self.assertRegex(cells[0], r"^D\d+$", f"a superseded row links its file: {cells}")
                for _, name in DECISION_LINK.findall(cells[2]) or [(None, None)]:
                    self.assertIsNotNone(name, f"a superseded row names no decision: {cells}")
                    self.assertTrue((DECISIONS / name).exists(), f"{cells[0]} names {name}")
                self.assertRegex(
                    cells[2],
                    rf"\[last text\]\(https://github\.com/phuongnse/nexkit/blob/[0-9a-f]{{40}}/"
                    rf"docs/decisions/d{cells[0][1:]}-[a-z0-9-]+\.md\)$",
                )
                continue
            link = DECISION_LINK.fullmatch(cells[0]) if len(cells) == 3 else None
            self.assertIsNotNone(link, f"a row of docs/decisions.md links no decision: {cells}")
            number, name = link.groups()
            listed.add(name)
            file = DECISIONS / name
            self.assertTrue(file.exists(), f"docs/decisions.md links {name}, which does not exist")
            self.assertEqual(
                decision(file),
                (number, cells[1], cells[2]),
                f"the row of docs/decisions.md for {name} differs from the file",
            )
        for file in sorted(DECISIONS.glob("*.md")):
            self.assertIn(file.name, listed, f"docs/decisions.md has no row for {file.name}")

    def test_each_decision_is_linked_from_a_rule_or_a_page(self):
        linked = set()
        for page in (AGENTS, *DOCS.rglob("*.md")):
            if page != DECISIONS_INDEX:
                linked.update(file for file, _ in links(page))
        for file in sorted(DECISIONS.glob("*.md")):
            self.assertIn(
                file.resolve(), linked, f"no rule of AGENTS.md and no page links {file.name}"
            )


class MaintenanceSkillsTests(unittest.TestCase):
    SKILLS = ROOT / ".claude" / "skills"
    MAINTAIN = SKILLS / "nexkit-maintain"

    def test_the_links_of_the_maintenance_skills_resolve(self):
        pages = sorted(self.SKILLS.rglob("*.md"))
        self.assertTrue(pages, "there is no maintenance skill under .claude/skills/")
        for page in pages:
            for file, anchor in links(page):
                where = page.relative_to(ROOT)
                self.assertTrue(file.exists(), f"{where} links {file}, which does not exist")
                if anchor and file.suffix == ".md":
                    self.assertIn(anchor, anchors(file), f"{where} links #{anchor} of {file.name}")

    def test_each_task_of_nexkit_maintain_links_a_delivery_section(self):
        home = self.MAINTAIN.resolve()
        tasks = sorted(
            file.resolve() for file in self.MAINTAIN.glob("*.md") if file.name != "SKILL.md"
        )
        self.assertTrue(tasks, "nexkit-maintain has no task file beside SKILL.md")
        linked = {
            file
            for file, _ in links(self.MAINTAIN / "SKILL.md")
            if file.suffix == ".md" and file.parent == home
        }
        for task in tasks:
            self.assertIn(task, linked, f"SKILL.md does not link the task file {task.name}")
        delivery = anchors(DOCS / "delivery.md")
        for task in tasks:
            sections = [
                anchor
                for file, anchor in links(task)
                if file == (DOCS / "delivery.md").resolve() and anchor in delivery
            ]
            self.assertTrue(sections, f"{task.name} links no section of docs/delivery.md")


def plugin_skills(test):
    """The names that `skills/*/SKILL.md` define, each read from its `name:` field."""
    defined = set()
    for skill in sorted((ROOT / "skills").glob("*/SKILL.md")):
        match = SKILL_NAME.search(skill.read_text())
        test.assertIsNotNone(match, f"{skill.relative_to(ROOT)} has no name: field")
        defined.add(match.group(1))
    return defined


def block_after(path, marker):
    """The first ```markdown block of `path` after the text `marker`, without its fences."""
    text = path.read_text()
    opening = text.index("```markdown\n", text.index(marker)) + len("```markdown\n")
    return text[opening : text.index("\n```", opening)]


def job_diagram(path):
    """The lines of the first mermaid block under `## The workflows and their jobs`, stripped and
    without blank lines, or None when the section has no mermaid block."""
    section = re.search(
        r"^## The workflows and their jobs\n(.*?)(?=^## |\Z)", path.read_text(), re.M | re.S
    )
    block = re.search(r"```mermaid\n(.*?)```", section.group(1), re.S) if section else None
    if block is None:
        return None
    return [line.strip() for line in block.group(1).splitlines() if line.strip()]


def waited_for(waits, job):
    """Every job `job` waits for, directly or through others, given the direct waits."""
    found, todo = set(), list(waits.get(job, ()))
    while todo:
        other = todo.pop()
        if other not in found:
            found.add(other)
            todo.extend(waits.get(other, ()))
    return found


def parts(text):
    """The bold parts that start a line of `text`, except **Checks**, which a review writes last."""
    return [part for part in re.findall(r"^\*\*([^*]+)\*\*", text, re.M) if part != "Checks"]


def restart_delays():
    """The restart delays of a command that did not run, as the pages word them: 30, 60 and 120
    minutes."""
    minutes = [int(delay.total_seconds() // 60) for delay in autopilot.AGAIN[1:]]
    return ", ".join(str(m) for m in minutes[:-1]) + f" and {minutes[-1]} minutes"


def last_start():
    """The start after which a command that never ran waits for a person, as the pages word
    it: the first start and one more for each wait of autopilot.AGAIN, so 'fifth'."""
    return ORDINALS[len(autopilot.AGAIN) + 1]


# The artifacts kept for a shorter time than the stages' ones, each with a phrase of its own.
SHORTER_KEPT = (autopilot.RATE_LIMIT, sweepreads.ARTIFACT)


def artifact_days(name=None):
    """The `retention-days` of the pipeline workflows' artifacts, as the page words them: one
    value, or all of them when they differ, which no page says. With `name`, of that
    artifact's uploads only; without, of the stages' artifacts, every upload but the record
    of a rate limit that stopped `report` and a sweep's reads, which their jobs keep for a
    shorter time."""
    days = set()
    for path in sorted((ROOT / ".github/workflows").glob("pipeline*.yml")):
        for step in path.read_text().split("\n      - ")[1:]:
            found = re.search(r"^\s+name: (\S+)$", step, re.M)
            artifact = found and found.group(1)
            if artifact == name if name else artifact not in SHORTER_KEPT:
                days |= set(re.findall(r"retention-days: (\d+)", step))
    return ", ".join(sorted(days))


def retry_delays():
    """The retry delays of the failure handling row that starts with PUBLISH_ROW, as
    (publish's delays, its word for tries in all, the other calls' word for tries more, their
    delays). Change tests/test_docs.py together with that row when its wording changes."""
    rows = [row for row in table(FAILURE_PAGE, FAILURE_HEADER) if row[0].startswith(PUBLISH_ROW)]
    assert len(rows) == 1, (
        f"docs/failure-handling.md needs one row that starts with {PUBLISH_ROW!r}; "
        "change tests/test_docs.py with that row"
    )
    cell = " ".join(rows[0][1].split())
    publish_match = PUBLISH_DELAYS.search(cell)
    assert publish_match, (
        "the publish row of docs/failure-handling.md must say 'Tries again after N, N and N "
        "seconds, WORD tries in all'; change tests/test_docs.py with the row"
    )
    other_match = OTHER_DELAYS.search(cell)
    assert other_match, (
        "the publish row of docs/failure-handling.md must say 'every other GitHub API call ... "
        "tries WORD more ... after N and N seconds'; change tests/test_docs.py with the row"
    )
    return (
        numbers(publish_match.group(1)),
        publish_match.group(2),
        other_match.group(1),
        numbers(other_match.group(2)),
    )


def install_delays():
    """The retry delays of the failure handling row that starts with INSTALL_ROW, as (the
    install's delays, its word for tries in all). Change tests/test_docs.py together with that row
    when its wording changes."""
    rows = [row for row in table(FAILURE_PAGE, FAILURE_HEADER) if row[0].startswith(INSTALL_ROW)]
    assert len(rows) == 1, (
        f"docs/failure-handling.md needs one row that starts with {INSTALL_ROW!r}; "
        "change tests/test_docs.py with that row"
    )
    cell = " ".join(rows[0][1].split())
    match = INSTALL_DELAYS.search(cell)
    assert match, (
        "the install row of docs/failure-handling.md must say 'Tries the install again after N and "
        "N seconds, WORD tries in all'; change tests/test_docs.py with the row"
    )
    return numbers(match.group(1)), match.group(2)


def numbers(text):
    """The numbers in `text`, as ints."""
    return [int(n) for n in re.findall(r"\d+", text)]


def full_plan():
    """A plan that fills every field its layout shows, as a re-plan that split its issue."""
    return {
        "summary": "add() returns the sum of its arguments.",
        "changes": ["add(a, b) returns a + b."],
        "decisions": [{"decision": "add() keeps its name.", "reason": "Callers use it today."}],
        "risks": ["Floats are out of scope."],
        "acceptance_criteria": ["add(2, 3) returns 5."],
        "checklist": [
            {"number": 1, "item": "Docs change with the code", "how": "It updates the page."}
        ],
        "questions": [
            {"question": "Which name?", "options": ["Keep add.", "Rename it."], "recommended": 1}
        ],
        "no_change": "The host answered 409, and a retry went through.",
        "protected_paths": [".github/workflows/ci.yml"],
        "too_large": True,
        "split": [{"title": "Add the sum", "body": "Changes add().", "depends_on": []}],
        "implementation_notes": ["Edit `calc.py`: `return a + b`."],
        "revision": {"started_over": False, "changes": ["Added a question."]},
    }


def full_review():
    """A review that fills every part its layout shows."""
    return {
        "status": "done",
        "output": {
            "verdict": "request_changes",
            "summary": "One finding is blocking.",
            "criteria": [
                {"criterion": "add works", "status": "met", "test": "test_add", "evidence": "e"},
                {"criterion": "floats add", "status": "unmet", "test": "", "evidence": "No test."},
            ],
            "findings": [
                {"severity": "blocking", "file": "calc.py", "line": 2, "body": "Floats are cut."}
            ],
            "previous_findings": [
                {"finding": "Add a docstring.", "resolution": "resolved", "evidence": "calc.py:1"},
                {"finding": "Keep the name.", "resolution": "unresolved", "severity": "blocking"},
            ],
            "checklist": [
                {"item": "Docs change", "answer": "met", "evidence": "docs/calc.md"},
                {"item": "No dependency", "answer": "not_met", "person": True, "evidence": "e"},
            ],
        },
    }


# The autopilot limits on a split, as the docs say them: the defaults, in words.
WORD_PARTS = NUMBERS[config.DEFAULTS["autopilot"]["max_parts"]]
WORD_DEPTH = NUMBERS[config.DEFAULTS["autopilot"]["max_depth"]]
VALUES = (
    ("agents-and-profiles.md", f"latest {prompt.MAX_COMMENTS} comments"),
    ("agents-and-profiles.md", f"{prompt.BLOCK_LIMIT:,} characters"),
    ("agents-and-profiles.md", f"first {prompt.SHORT:,} characters"),
    (
        "agents-and-profiles.md",
        f"at most {context.MAX_LINKED} linked comments and "
        f"{context.MAX_LINKED_ISSUES} linked issues",
    ),
    ("agents-and-profiles.md", f"up to {context.MAX_SKIPPED} of them"),
    ("agents-and-profiles.md", f"last {textutil.OUTPUT_TAIL:,}"),
    ("agents-and-profiles.md", f"last {prompt.FIX_OUTPUT_TAIL:,} characters"),
    ("agents-and-profiles.md", f"last {prompt.REVIEW_OUTPUT_TAIL:,}"),
    ("agents-and-profiles.md", f"one of {runtimes.SECRET_SLOTS} slots"),
    ("agents-and-profiles.md", f"at most {config.MAX_STAGE_MINUTES} minutes"),
    ("logs-and-artifacts.md", f"last {textutil.OUTPUT_TAIL:,} characters"),
    ("security.md", f"at most {textutil.SPAN_LIMIT} characters"),
    (
        "security.md",
        f"past {textutil.COLLAPSE_CHARS:,} characters or {textutil.COLLAPSE_LINES} lines",
    ),
    ("logs-and-artifacts.md", f"at most {checks.RESULTS_LIMIT // 1_000_000} MB per round"),
    ("logs-and-artifacts.md", f"{checks.JOB_RESULTS_FLOOR // 1_000_000} MB per job"),
    ("logs-and-artifacts.md", f"values of {redact.MIN_LENGTH} characters or more"),
    ("logs-and-artifacts.md", f"(first {runlog.MESSAGE_CHARS} characters)"),
    (
        "logs-and-artifacts.md",
        f"first and last {runlog.HEAD_LINES} lines of the output, at most {runlog.MAX_CHARS:,} "
        "characters",
    ),
    ("logs-and-artifacts.md", f"(`▸ Tool detail`, {runlog.CALL_CHARS} characters)"),
    ("logs-and-artifacts.md", f"kept {artifact_days()} days"),
    ("logs-and-artifacts.md", f"kept {artifact_days(autopilot.RATE_LIMIT)} days"),
    ("logs-and-artifacts.md", f"kept {artifact_days(sweepreads.ARTIFACT)} day."),
    ("logs-and-artifacts.md", f"first {textutil.FAILURE_LINES} lines before them"),
    (
        "state.md",
        f"up to {report.MAX_FINDINGS} of its findings: past {report.MAX_FINDINGS},",
    ),
    ("state.md", f"last {NUMBERS[report.MAX_FIXES]} fix rounds"),
    ("state.md", f"GitHub's {textutil.TEXT_LIMIT:,} characters"),
    ("state.md", f"down to {progress.FIT_STEPS[0][1]:,} characters each"),
    (
        "state.md",
        f"blocking ones (keeping their start, down to {progress.FIT_STEPS[1][1]} characters)",
    ),
    (
        "state.md",
        "the blocking findings (keeping their start, down to "
        f"{progress.FIT_STEPS[4][1]} characters)",
    ),
    ("how-it-works.md", "fewer parts when it has over `autopilot.max_parts`"),
    ("ci-on-the-default-branch.md", f"last {github.DOWNLOAD_LIMIT // 1_000_000} MB"),
    ("work-without-a-command.md", f"at most {NUMBERS[context.MAX_EARLIER]} of those parts"),
    ("work-without-a-command.md", f"{NUMBERS[context.MAX_EARLIER * 2]} oldest blockers"),
    ("ci-on-the-default-branch.md", f"at most {autopilot.ISSUES_LIMIT:,} of each"),
    (
        "events-that-start-work.md",
        f"has not run within {NUMBERS[int(autopilot.LOST.total_seconds() // 3600)]} hours",
    ),
    (
        "work-without-a-command.md",
        f"waits for a person after {NUMBERS[int(autopilot.LOST.total_seconds() // 3600)]} hours",
    ),
    (
        "work-without-a-command.md",
        f"paused more than {NUMBERS[usage.PAUSE_WINDOW.days]} days ago",
    ),
    ("usage-limits.md", f"in the last {NUMBERS[usage.PAUSE_WINDOW.days]} days"),
    (
        "work-without-a-command.md",
        f"at most `autopilot.max_depth` levels deep, {WORD_DEPTH} by default",
    ),
    (
        "autopilot.md",
        f"at most `autopilot.max_depth` levels deep, {WORD_DEPTH} by default",
    ),
    ("ci-on-the-default-branch.md", f"among the newest {autopilot.CI_RUNS_LIMIT}"),
    ("ci-on-the-default-branch.md", f"GitHub's {textutil.TEXT_LIMIT:,} characters"),
    (
        "ci-on-the-default-branch.md",
        f"more than {NUMBERS[autopilot.CI_NEW_ISSUES]} issues",
    ),
    ("usage-limits.md", f"at most {config.MAX_WAIT}"),
    ("usage-limits.md", f"plus {cli.MAINTAIN_MINUTES} minutes"),
    (
        "usage-limits.md",
        f"every {NUMBERS[int(maintain.POLL.total_seconds() // 60)]} minutes",
    ),
    (
        "work-without-a-command.md",
        f"A split has at most `autopilot.max_parts` parts, {WORD_PARTS} by default",
    ),
    (
        "work-without-a-command.md",
        f"`/nexkit split` by hand keeps {NUMBERS[textutil.MAX_PARTS]} parts",
    ),
    ("engine-prompt.md", f"the most parts it asks for, or {prompt.MAX_PARTS} without it"),
    ("engine-hosts.md", f"which is {prompt.MAX_PARTS} when the host sends none"),
    ("work-without-a-command.md", f"then {restart_delays()} after its last start"),
    ("work-without-a-command.md", f"When the {last_start()} start does not run either"),
    ("failure-handling.md", f"then {restart_delays()} after its last start"),
    ("failure-handling.md", f"The {last_start()} that does not run waits for a person"),
    ("failure-handling.md", f"its first {checks.SIGNATURE_LIMIT} characters"),
    (
        "autopilot.md",
        f"more than `autopilot.max_parts` parts, {WORD_PARTS} by default",
    ),
    ("autopilot.md", f"within {NUMBERS[machine.CHECKS_END // 3600]} hours"),
    ("autopilot.md", f"more than {NUMBERS[autopilot.CI_NEW_ISSUES]} issues"),
    ("ci-issue-titles.md", f"GitHub's {autopilot.CI_TITLE} characters"),
    ("ci-issue-titles.md", f"up to {NUMBERS[autopilot.CI_TITLE_FAILURES]} of one kind"),
    (
        "dependabot-advisories.md",
        f"A sweep opens at most {NUMBERS[autopilot.DEPENDABOT_NEW_ISSUES]}",
    ),
    ("dependabot-advisories.md", f"oldest {github.DEPENDABOT_ALERTS} alerts"),
    (
        "stages.md",
        f"at most `autopilot.max_parts` parts, {WORD_PARTS} by default",
    ),
    ("base-branch.md", f"more than {checks.FAILED_TESTS_LIMIT} failing tests"),
    ("merged-and-closed-work.md", f"deletes up to {NUMBERS[maintain.STALE_BRANCHES]}"),
    ("configuration.md", f"At most {config.MAX_CACHES} entries"),
    (
        "configuration.md",
        f"in at most {config.MAX_CHECKLIST_ITEM} characters; a list holds at most "
        f"{config.MAX_CHECKLIST}",
    ),
    (
        "configuration.md",
        f"plan {config.DEFAULTS['stages']['plan']['timeout_minutes']}, "
        f"implement {config.DEFAULTS['stages']['implement']['timeout_minutes']}, "
        f"review {config.DEFAULTS['stages']['review']['timeout_minutes']} and "
        f"triage {config.TRIAGE_DEFAULTS['timeout_minutes']} by default; "
        f"triage at most {config.MAX_TRIAGE_MINUTES}, other stages at most "
        f"{config.MAX_STAGE_MINUTES}",
    ),
    ("configuration.md", f"up to {config.MAX_STAGE_MINUTES} minutes for a stage"),
    ("configuration.md", f"toward the {runtimes.SECRET_SLOTS} per job"),
    ("configuration.md", f"at most {runtimes.SECRET_SLOTS} per job"),
    ("configuration.md", f"download artifacts for {artifact_days()} days"),
    ("configuration.md", f"first and last {runlog.HEAD_LINES} lines of its output"),
    ("engine-rounds.md", f"at most {size.MOST['failing']} of them"),
    ("engine-rounds.md", f"the first {NUMBERS[size.DIAGNOSES]} of them"),
    ("engine-events.md", f"`blockers`, at most {size.BLOCKERS}"),
    ("engine-states.md", f"ticks {NUMBERS[machine.CHECKS_RETRY // 3600]} hour later"),
    ("engine-states.md", f"more than {NUMBERS[machine.CHECKS_END // 3600]} hours (`CHECKS_END`)"),
    ("engine.md", f"deeper than {MAX_DEPTH} arrays and objects"),
    ("engine.md", f"names at most {LIMIT} ways"),
    ("engine.md", f"listens on `{serve.HOST}:{serve.PORT}`"),
    ("engine-duties.md", f"the ids of the {machine.RECENT} latest events"),
)
# The values that pages outside docs/ repeat, by their path from the repository root.
ROOT_VALUES = (
    ("skills/setup/automation.md", f"then {restart_delays()} after its last start"),
    ("skills/setup/automation.md", f"After the {last_start()} start, the issue waits for a person"),
    (
        "skills/setup/automation.md",
        f'`"lost_after_minutes"`, {config.DEFAULTS["autopilot"]["lost_after_minutes"]} by default',
    ),
)
# The redaction list of the logs page: its heading, and the regex that finds the words of its first
# bullet. Its other bullets name the token shapes and the passwords, each in a code span.
REDACTED_HEADING = "## What is redacted"
SECRET_WORDS_LIST = re.compile(r"whose name contains ((?:`\w+`(?:, |,? or )?)+)")
# Each shape the list names, as its code span, with a sample that redact.PATTERNS redacts. Where
# tests/test_redact.py has a sample of a shape, this uses the same one.
SHAPES = {
    "sk-ant-…": "sk-ant-api03-AbCdEf_123-456",
    "sk-…": "sk-" + "a1B2c3D4" * 4,
    "sk-proj-…": "sk-proj-" + "Ab1_" * 12,
    "sk-svcacct-…": "sk-svcacct-" + "Zx9-" * 10,
    "sk-admin-…": "sk-admin-" + "Qw8_" * 10,
    "ghp_": "ghp_" + "a1B2" * 9,
    "gho_": "gho_" + "Z9" * 18,
    "ghu_": "ghu_" + "x" * 36,
    "ghs_": "ghs_" + "y" * 36,
    "ghr_": "ghr_" + "z" * 36,
    "github_pat_": "github_pat_11ABCDEFG0_" + "q" * 40,
    "eyJ…": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n",
    "Authorization:": "Authorization: token opaque-value-99",
    "Bearer": "Bearer abc.def-123456",
    "-----BEGIN … PRIVATE KEY-----": (
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nIBAAK\n-----END RSA PRIVATE KEY-----"
    ),
    "password=": "Server=db;Password=S3cret!;",
    "pwd=": "host=db PWD=abc dbname=x",
    "scheme://user:password@host": "postgres://app:s3cret@db:5432/app",
}


def redacted_bullets():
    """The three top-level bullets of the redaction list, each on one line with spaces one each."""
    text = LOGS_PAGE.read_text()
    start = text.find(REDACTED_HEADING)
    if start < 0:
        raise AssertionError(f"docs/logs-and-artifacts.md has no {REDACTED_HEADING!r} section")
    lines = text[start:].split("\n#", 1)[0].splitlines()[1:]
    bullets, open_bullet = [], False
    for line in lines:
        if line.startswith("- "):
            bullets.append(line)
            open_bullet = True
        elif line.startswith("  ") and open_bullet:
            bullets[-1] += " " + line
        else:
            open_bullet = False
    if len(bullets) != 3:
        raise AssertionError(
            f"docs/logs-and-artifacts.md has {len(bullets)} bullets "
            f"under {REDACTED_HEADING!r}, not 3"
        )
    return [" ".join(bullet.split()) for bullet in bullets]


# The pages that list the words which mark a failing line, and the regex that finds each list.
FAILURE_WORDS_PAGES = ("agents-and-profiles.md", "failure-handling.md")
FAILURE_WORDS = re.compile(r"contains? (`[^`]+`(?:(?:, | or )`[^`]+`)*), in any case")
# The autopilot page, and the regexes that find its two job lists: the jobs in which a round can
# be stopped, and those in which it never is.
STOP_PAGE = DOCS / "events-that-start-work.md"
STOPPED_JOBS = re.compile(r"so that only ((?:`[\w-]+`(?:, |,? or )?)+) jobs still run")
KEPT_JOBS = re.compile(r"A round in ((?:`[\w-]+`(?:, |,? or )?)+) is never stopped")
# The page and the row of its access table that give the tools of the plan and review stages.
ACCESS_PAGE = DOCS / "agents-and-profiles.md"
# The sentence of the agents page that lists the fields of a result that take their empty value
# when the result leaves them out.
OPTIONAL_FIELDS = re.compile(r"takes that empty value instead: ((?:`\w+`(?:, |,? or )?)+)")
# The sentence of the agents page that lists the keys NexKit leaves out of the result schema it
# gives a runtime: protocol.ANNOTATIONS.
ANNOTATION_LIST = re.compile(r"result schema without ((?:`[^`]+`(?:, |,? and )?)+)")
READ_ACCESS_ROW = "| plan, review |"
# The status skill's list of issue states: the `issues` bullet names them after "a `state` (". The
# lookahead keeps the match inside that bullet, so a bullet without the list is not read as another.
STATUS_SKILL = ROOT / "skills" / "status" / "SKILL.md"
ISSUE_STATES = re.compile(r"- `issues`: (?:(?!- `).)*?a `state` \(([^)]*)\)")
# The status skill's list of pull request states, in its `pull_requests` bullet, read the same way.
PULL_STATES = re.compile(r"- `pull_requests`: (?:(?!- `).)*?a `state` \(([^)]*)\)")
LISTED_STATE = re.compile(r"(?:^|, )`(\w+)`")
# The status skill's list of autopilot states: the `autopilot` bullet names them after
# "a `state` (".
AUTOPILOT_STATES = re.compile(r"- `autopilot`(?:(?!- `).)*?a `state` \(([^)]*)\)")
# The keys that the status skill says `nexkit status --json` returns: the bullets between "It
# returns:" and "Rely on these states". The page wraps "It returns:", and its bullets are told apart
# by their line starts, so the text is searched as it is, not with its whitespace collapsed.
STATUS_KEYS = re.compile(r"It\s+returns:\n(.*?)\n\s*Rely on these states", re.S)
LISTED_KEY = re.compile(r"^\s*- `(\w+)`[:,]", re.M)
# The page and the sentence that list the outcomes after which a writer's approval merges. The
# group keeps the word `as` before the first outcome, which the outcomes are found after.
APPROVAL_PAGE = DOCS / "events-that-start-work.md"
APPROVAL_OUTCOMES = re.compile(r"latest round ended (as .+?), merges it on the head")
# The table of Work without a command, and the task of `maintain.TASKS` that `route` gives
# each event.
EVENTS_PAGE = DOCS / "events-that-start-work.md"
EVENTS_HEADER = "| Event | NexKit starts | Setting |"
EVENT_TASKS = {
    "An issue closes": "parents",
    "A writer approves a NexKit pull request": "approval",
    "The base branch moves": "conflicts",
    "A push to a pull request's branch": "pushed",
    "A sweep runs": "sweep",
    "A usage limit or a transient error pauses a command": "resume",
}
# The states in which GitHub reports a pull request as mergeable, in the brackets of the sentence
# of Automatic merge. The text is searched with its whitespace collapsed, since the sentence wraps.
MERGE_PAGE = DOCS / "merges-and-waits.md"
MERGEABLE_LIST = re.compile(r"reports the pull request as mergeable \(([^)]*)\)")
# The bullets after "These rules block every automatic merge:", up to the next heading. Each
# bullet is "- " and its text, which ends at a semicolon or at the period of the last one.
EVERY_MERGE_LIST = re.compile(r"These rules block every automatic merge: (.+?)(?: ###|$)")
EVERY_MERGE_BULLET = re.compile(r"- (.+?);?(?= - |\.?$)")
# Each listed rule: a word that its bullet holds, then its entry in refusal.EVERY_MERGE and the
# branch rules and repository settings of a GitHub that has only that rule.
EVERY_MERGE_SAMPLES = {
    "merge queue": ("merge_queue", [{"type": "merge_queue"}], {}),
    "signed commits": ("required_signatures", [{"type": "required_signatures"}], {}),
    "squash merging": ("squash", [], {"allow_squash_merge": False}),
}
# The rows of failure handling that give the retry delays of `publish`, of every other GitHub API
# call and of the agent CLI's install. Each row's first cell starts with its ROW; its second cell is
# the one the regexes read.
FAILURE_PAGE = DOCS / "failure-handling.md"
FAILURE_HEADER = "| What happened | NexKit does |"
PUBLISH_ROW = "GitHub answers `publish`"
PUBLISH_DELAYS = re.compile(r"Tries again after ([\d, and]+?) seconds, (\w+) tries in all")
OTHER_DELAYS = re.compile(
    r"[Ee]very other GitHub API call .*?tries (\w+) more .*?after ([\d, and]+?) seconds"
)
# What failure handling lists as removed from a failure signature, after "none does. ". Each item
# has a sample, in the order of checks.VOLATILE, that its pattern removes and no earlier one does.
VOLATILE_LIST = re.compile(r"the last non-empty line when none does\. (.+?) are removed")
VOLATILE_SAMPLES = {
    "UUIDs": "123e4567-e89b-12d3-a456-426614174000",
    "hex numbers with `0x`": "0x7ffe0a",
    "hex ids": "3f9c2a1",
    "durations": "250ms",
    "other numbers": "42",
}
INSTALL_ROW = "Installing the agent's CLI fails"
INSTALL_DELAYS = re.compile(
    r"Tries the install again after ([\d, and]+?) seconds, (\w+) tries in all"
)


# The header of the table of resolutions on the stages page, whose first cells are marks.
MARKS_HEADER = "| Mark | Meaning |"


class LayoutTests(unittest.TestCase):
    def test_the_plan_layout_lists_the_sections_the_code_writes(self):
        block = block_after(STAGES, "\n## Plan\n")
        listed = [
            re.split(r"\s{2,}", line[4:])[0]
            for line in block.splitlines()
            if line.startswith("### ")
        ]
        written = [
            line[4:]
            for line in publish.render_plan(full_plan(), replan=True).splitlines()
            if line.startswith("### ")
        ]
        self.assertEqual(
            listed,
            written,
            f"docs/stages.md says the plan's sections are {listed}; "
            f"publish.render_plan writes {written}",
        )

    def test_the_review_layout_lists_the_parts_the_code_writes(self):
        listed = parts(block_after(STAGES, "The pull request review starts with"))
        body = report.review_body(full_review(), [{"name": "test", "passed": True}])
        written = parts(body.split("<details>", 1)[0])  # the evidence repeats some parts
        self.assertEqual(
            listed,
            written,
            f"docs/stages.md says the review's parts are {listed}; "
            f"report.review_body writes {written}",
        )

    def test_the_resolution_table_lists_each_mark_the_code_writes_and_no_other(self):
        listed = [row[0] for row in table(STAGES, MARKS_HEADER)]
        defined = [*report.OPEN.values(), *report.RESOLUTIONS.values()]
        for mark in sorted({m for m in listed if listed.count(m) > 1}):
            with self.subTest(mark=mark):
                self.fail(f"docs/stages.md lists {mark!r} more than once")
        for mark in defined:
            with self.subTest(mark=mark):
                self.assertIn(
                    mark,
                    listed,
                    f"docs/stages.md does not list {mark!r}, which report.RESOLUTIONS "
                    "or report.OPEN has",
                )
        for mark in listed:
            with self.subTest(mark=mark):
                self.assertIn(
                    mark,
                    defined,
                    f"docs/stages.md lists {mark!r}, which report.RESOLUTIONS "
                    "and report.OPEN do not have",
                )

    def test_the_review_layout_gives_each_mark_the_code_writes_and_no_other(self):
        block = block_after(STAGES, "The pull request review starts with")
        code = {
            "Acceptance criteria": [
                f"{mark} {status}" for status, mark in report.CRITERION_MARKS.items()
            ],
            "Checklist": [*report.CHECKLIST_MARKS.values(), report.PERSON_NOT_MET],
        }
        for part, entries in code.items():
            with self.subTest(part=part):
                line = next((x for x in block.splitlines() if x.startswith(f"**{part}**")), None)
                self.assertIsNotNone(line, f"docs/stages.md's review layout has no **{part}** line")
                for entry in entries:
                    with self.subTest(entry=entry):
                        self.assertIn(
                            entry,
                            line,
                            f"docs/stages.md's review layout does not give {entry!r}, "
                            "which report writes",
                        )
                # Each run of non-ASCII characters on the line is a mark, emoji with its variation.
                marks = re.findall(r"[^\x00-\x7F]+", line)
                written = [entry.split(" ", 1)[0] for entry in entries]
                for mark in sorted(set(marks) - set(written)):
                    with self.subTest(mark=mark):
                        self.fail(
                            f"docs/stages.md's review layout gives {mark!r} to {part}, "
                            "which report does not write"
                        )
                for mark in sorted({m for m in marks if marks.count(m) > 1}):
                    with self.subTest(mark=mark):
                        self.fail(f"docs/stages.md's review layout gives {mark!r} twice to {part}")


class ValuesTests(unittest.TestCase):
    def test_each_value_a_page_repeats_is_its_constant(self):
        pages = [(f"docs/{name}", DOCS / name, phrase) for name, phrase in VALUES]
        pages += [(name, ROOT / name, phrase) for name, phrase in ROOT_VALUES]
        for shown, path, phrase in pages:
            with self.subTest(page=shown, phrase=phrase):
                # Lines are wrapped, so the page is compared with its spaces made one each.
                text = " ".join(path.read_text().split())
                self.assertIn(phrase, text, f"{shown} does not say {phrase!r}, the code's value")


class RedactionTests(unittest.TestCase):
    def test_the_page_lists_the_secret_words_and_names_the_code_has(self):
        first = redacted_bullets()[0]
        match = SECRET_WORDS_LIST.search(first)
        self.assertIsNotNone(
            match, "docs/logs-and-artifacts.md has no list after 'whose name contains'"
        )
        listed_words = set(re.findall(r"`([^`]+)`", match.group(1)))
        named = set(re.findall(r"`([^`]+)`", first)) - listed_words
        for word in sorted(set(redact.SECRET_WORDS) - listed_words):
            with self.subTest(word=word):
                self.fail(
                    f"docs/logs-and-artifacts.md does not list {word!r}, "
                    "which redact.SECRET_WORDS has"
                )
        for word in sorted(listed_words - set(redact.SECRET_WORDS)):
            with self.subTest(word=word):
                self.fail(
                    f"docs/logs-and-artifacts.md lists {word!r}, "
                    "which redact.SECRET_WORDS does not have"
                )
        for name in sorted(set(redact.SECRET_NAMES) - named):
            with self.subTest(name=name):
                self.fail(
                    f"docs/logs-and-artifacts.md does not name {name!r}, "
                    "which redact.SECRET_NAMES has"
                )
        for name in sorted(named - set(redact.SECRET_NAMES)):
            with self.subTest(name=name):
                self.fail(
                    f"docs/logs-and-artifacts.md names {name!r}, "
                    "which redact.SECRET_NAMES does not have"
                )

    def test_the_page_lists_each_token_shape_the_code_redacts_and_no_other(self):
        listed = set()
        for bullet in redacted_bullets()[1:]:
            listed |= set(re.findall(r"`([^`]+)`", bullet))
        for shape in sorted(listed - set(SHAPES)):
            with self.subTest(shape=shape):
                self.fail(
                    f"docs/logs-and-artifacts.md lists {shape!r}, "
                    "which the test has no sample for: "
                    "add one that redact.PATTERNS redacts"
                )
        for shape in sorted(set(SHAPES) - listed):
            with self.subTest(shape=shape):
                self.fail(
                    f"docs/logs-and-artifacts.md does not list {shape!r}, "
                    "which the test has a sample for"
                )

    def test_the_code_redacts_each_listed_shape_and_each_pattern_has_one(self):
        redactor = redact.Redactor({})
        for shape, sample in SHAPES.items():
            with self.subTest(shape=shape):
                redacted = redactor(sample)
                self.assertNotEqual(redacted, sample, f"redact.Redactor leaves {shape!r} as it is")
                self.assertIn(redact.MASK, redacted)
        for pattern, _ in redact.PATTERNS:
            with self.subTest(pattern=pattern.pattern):
                self.assertTrue(
                    any(pattern.search(sample) for sample in SHAPES.values()),
                    f"redact.PATTERNS has {pattern.pattern!r}, which redacts no shape that "
                    "docs/logs-and-artifacts.md lists",
                )


class FailureWordsTests(unittest.TestCase):
    def test_each_page_lists_the_words_of_failure_line_and_no_other(self):
        code = sorted(textutil.FAILURE_LINE.pattern.split("|"))
        for word in code:
            self.assertEqual(
                re.escape(word),
                word,
                f"FAILURE_LINE's word {word!r} has regex syntax; this test reads plain words",
            )
        for name in FAILURE_WORDS_PAGES:
            # Lines are wrapped, so the page is searched with its spaces made one each.
            text = " ".join((DOCS / name).read_text().split())
            match = FAILURE_WORDS.search(text)
            if match is None:
                with self.subTest(page=name):
                    self.fail(f"docs/{name} has no list of the words that mark a failing line")
                continue
            self.assertTrue(
                bool(textutil.FAILURE_LINE.flags & re.IGNORECASE),
                f"docs/{name} says the words match in any case; FAILURE_LINE does not ignore case",
            )
            listed = sorted(re.findall(r"`([^`]+)`", match.group(1)))
            for word in sorted(set(code) - set(listed)):
                with self.subTest(page=name, word=word):
                    self.fail(f"docs/{name} does not list {word!r}, which FAILURE_LINE matches")
            for word in sorted(set(listed) - set(code)):
                with self.subTest(page=name, word=word):
                    self.fail(f"docs/{name} lists {word!r}, which FAILURE_LINE does not match")


class FailureSignatureTests(unittest.TestCase):
    def test_the_page_lists_what_a_failure_signature_removes_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(FAILURE_PAGE.read_text().split())
        page = f"docs/{FAILURE_PAGE.name}"
        match = VOLATILE_LIST.search(text)
        if match is None:
            self.fail(f"{page} does not list what a failure signature removes")
        listed = re.split(r", | and ", match.group(1))
        for item in listed:
            if item not in VOLATILE_SAMPLES:
                with self.subTest(item=item):
                    self.fail(f"{page} lists {item!r}, and the test has no sample for it")
        for item in VOLATILE_SAMPLES:
            if item not in listed:
                with self.subTest(item=item):
                    self.fail(f"{page} does not list {item!r}, which checks.VOLATILE removes")
        self.assertEqual(
            listed,
            list(VOLATILE_SAMPLES),
            f"{page} lists what a failure signature removes in another order than checks.VOLATILE",
        )
        self.assertEqual(
            len(VOLATILE_SAMPLES),
            len(checks.VOLATILE),
            f"checks.VOLATILE has {len(checks.VOLATILE)} patterns and the test has "
            f"{len(VOLATILE_SAMPLES)} samples; each pattern needs one listed item and a sample",
        )
        for index, (item, sample) in enumerate(VOLATILE_SAMPLES.items()):
            with self.subTest(item=item):
                self.assertIsNotNone(
                    checks.VOLATILE[index].search(sample),
                    f"checks.VOLATILE[{index}] does not remove {sample!r}, the sample of {item!r}",
                )
                for earlier in checks.VOLATILE[:index]:
                    self.assertIsNone(
                        earlier.search(sample),
                        f"an earlier pattern of checks.VOLATILE removes {sample!r}, "
                        f"the sample of {item!r}, before its own pattern does",
                    )
                self.assertEqual(
                    checks.failure_signature(f"Error: step {sample} failed"),
                    "Error: step failed",
                    f"a failure signature keeps {sample!r}, the sample of {item!r}",
                )
        text_phrase = "runs of whitespace become one space"
        self.assertIn(text_phrase, text, f"{page} does not say {text_phrase!r}")
        self.assertEqual(
            checks.failure_signature("Error:  a\t b"),
            "Error: a b",
            "a failure signature does not turn each run of whitespace into one space",
        )


class StopJobsTests(unittest.TestCase):
    def test_the_page_lists_the_check_jobs_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(STOP_PAGE.read_text().split())
        page = f"docs/{STOP_PAGE.name}"
        stopped = STOPPED_JOBS.search(text)
        if stopped is None:
            self.fail(f"{page} has no list of the jobs in which a round can be stopped")
        kept = KEPT_JOBS.search(text)
        if kept is None:
            self.fail(f"{page} has no list of the jobs in which a round is never stopped")
        listed = set(re.findall(r"`([^`]+)`", stopped.group(1)))
        never = set(re.findall(r"`([^`]+)`", kept.group(1)))
        jobs = jobs_of((ROOT / ".github/workflows/pipeline.yml").read_text())
        for job in sorted(listed - maintain.STOP_JOBS):
            with self.subTest(job=job):
                self.fail(f"{page} lists {job!r}, which maintain.STOP_JOBS lacks")
        for job in sorted(maintain.STOP_JOBS - listed):
            with self.subTest(job=job):
                self.fail(f"{page} does not list {job!r}, which maintain.STOP_JOBS has")
        for job in sorted(never & maintain.STOP_JOBS):
            with self.subTest(job=job):
                self.fail(f"{page} lists {job!r} as never stopped, but it is in STOP_JOBS")
        for job in sorted((never | maintain.STOP_JOBS) - set(jobs)):
            with self.subTest(job=job):
                self.fail(f"pipeline.yml has no job {job!r}, which {page} or STOP_JOBS names")


class RetryDelayTests(unittest.TestCase):
    def test_the_failure_table_lists_the_retry_delays_the_code_has(self):
        publish_delays, _, _, other_delays = retry_delays()
        install_listed, _ = install_delays()
        waits = (
            ("publish", publish_delays, list(publish.WAITS), "publish.WAITS"),
            (
                "every other GitHub API call",
                other_delays,
                list(github.GitHub.waits),
                "github.GitHub.waits",
            ),
            (
                "the agent CLI's install",
                install_listed,
                list(cli.INSTALL_WAITS),
                "cli.INSTALL_WAITS",
            ),
        )
        for calls, listed, code, name in waits:
            for delay in sorted(set(listed) | set(code)):
                with self.subTest(calls=calls, delay=delay):
                    self.assertIn(
                        delay,
                        code,
                        f"docs/failure-handling.md says {calls} waits {delay} seconds, "
                        f"which {name} lacks",
                    )
                    self.assertIn(
                        delay,
                        listed,
                        f"{name} waits {delay} seconds, which docs/failure-handling.md "
                        f"does not say for {calls}",
                    )
            self.assertEqual(
                listed,
                code,
                f"docs/failure-handling.md lists the waits of {calls} as {listed}; "
                f"{name} has {code}, in order",
            )

    def test_the_failure_table_counts_the_tries_the_code_makes(self):
        _, publish_tries, other_tries, _ = retry_delays()
        # The waits are the tries after the first one, so a call makes one try more than its waits.
        publish_expected = NUMBERS[len(publish.WAITS) + 1]
        self.assertEqual(
            publish_tries,
            publish_expected,
            f"docs/failure-handling.md says publish makes {publish_tries!r} tries in all; "
            f"publish.WAITS allows {publish_expected!r}",
        )
        count = len(github.GitHub.waits)
        other_expected = {1: "once", 2: "twice"}.get(count, f"{NUMBERS[count]} times")
        self.assertEqual(
            other_tries,
            other_expected,
            f"docs/failure-handling.md says other GitHub API calls try {other_tries!r} more; "
            f"github.GitHub.waits allows {other_expected!r}",
        )
        _, install_tries = install_delays()
        install_expected = NUMBERS[len(cli.INSTALL_WAITS) + 1]
        self.assertEqual(
            install_tries,
            install_expected,
            f"docs/failure-handling.md says the install of the agent's CLI makes {install_tries!r} "
            f"tries in all; cli.INSTALL_WAITS allows {install_expected!r}",
        )


class ReadOnlyToolsTests(unittest.TestCase):
    def test_the_access_table_lists_the_read_only_tools_and_no_other(self):
        code = sorted(claude_code.READ_ONLY_TOOLS.split(","))
        lines = ACCESS_PAGE.read_text().splitlines()
        rows = [line for line in lines if line.startswith(READ_ACCESS_ROW)]
        if len(rows) != 1:
            self.fail("docs/agents-and-profiles.md has no single `plan, review` row in its table")
        # The Claude Code column is the last cell of the row.
        cells = rows[0].strip().strip("|").split("|")
        listed = sorted(re.findall(r"`([^`]+)`", cells[-1]))
        for tool in sorted(set(code) - set(listed)):
            with self.subTest(tool=tool):
                self.fail(
                    f"docs/agents-and-profiles.md does not list {tool!r}, "
                    "which READ_ONLY_TOOLS gives Claude Code"
                )
        for tool in sorted(set(listed) - set(code)):
            with self.subTest(tool=tool):
                self.fail(
                    f"docs/agents-and-profiles.md lists {tool!r}, "
                    "which READ_ONLY_TOOLS does not give Claude Code"
                )


# The lead-in of the list on the agents page of the reasons a link is not read. Each reason as the
# page words it, with its key in context.NOT_READ, which the code words for the log.
NOT_READ_LEAD = "NexKit gives one of these reasons:"
NOT_READ_REASONS = [
    ("a link to another repository", "repository"),
    ("a review comment, which NexKit does not read", "review"),
    ("a discussion, which NexKit does not read", "discussion"),
    ("a comment, issue or pull request that no collaborator wrote", "outsider"),
    (
        "an issue above this one whose text no collaborator wrote and no writer vouched for",
        "unvouched",
    ),
    ("a NexKit plan whose continuation is missing or was changed", "plan"),
    (
        "a parent issue that does not have this issue as a part that NexKit or a writer opened",
        "no part",
    ),
    (
        "an issue that this issue's text names as the one it was split from, "
        "when NexKit did not make that split",
        "not split",
    ),
    ("a link past the limits", "limit"),
    ("a text that could not be read", "unread"),
]
# The functions of nexkit/context.py that write a line of *Links NexKit did not read*, and the
# lists they write to. Each line they add, and each reason they return, takes its text from
# context.NOT_READ.
NOT_READ_FUNCTIONS = ("ancestors", "_references", "_linked_comment", "_linked_issue", "linked")
NOT_READ_LISTS = ("skipped", "lines", "beyond")


def not_read_entries():
    """The entries of the list under NOT_READ_LEAD on docs/agents-and-profiles.md, without `- `."""
    lines = ACCESS_PAGE.read_text().splitlines()
    start = next((i + 1 for i, line in enumerate(lines) if line == NOT_READ_LEAD), len(lines))
    entries = []
    for line in lines[start:]:
        if not entries and not line:
            continue  # the blank line that comes between the lead-in and the list
        if not line.startswith("- "):
            break
        entries.append(line[2:])
    return entries


def not_read_arguments(function):
    """The arguments of the lines a function of nexkit/context.py adds to a list of
    NOT_READ_LISTS, and the reasons it returns with `None`."""
    tree = ast.parse(inspect.getsource(function))
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "append"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in NOT_READ_LISTS
            and len(node.args) == 1
        ):
            found.append(node.args[0])
        elif (
            isinstance(node, ast.Return)
            and isinstance(node.value, ast.Tuple)
            and len(node.value.elts) == 2
            and isinstance(node.value.elts[0], ast.Constant)
            and node.value.elts[0].value is None
        ):
            reason = node.value.elts[1]
            # `return None, []` says that nothing was read, which is no reason.
            if not (isinstance(reason, ast.List) and not reason.elts):
                found.append(reason)
    return found


class OptionalFieldsTests(unittest.TestCase):
    def test_the_page_lists_each_optional_result_field_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(ACCESS_PAGE.read_text().split())
        page = f"docs/{ACCESS_PAGE.name}"
        match = OPTIONAL_FIELDS.search(text)
        if match is None:
            self.fail(f"{page} has no list of the fields that take their empty value")
        listed = re.findall(r"`(\w+)`", match.group(1))
        code = {field for fields in agent.OPTIONAL.values() for field in fields}
        for field in sorted({f for f in listed if listed.count(f) > 1}):
            with self.subTest(field=field):
                self.fail(f"{page} lists {field!r} more than once")
        for field in sorted(code - set(listed)):
            with self.subTest(field=field):
                self.fail(f"{page} does not list {field!r}, which agent.OPTIONAL defines")
        for field in sorted(set(listed) - code):
            with self.subTest(field=field):
                self.fail(f"{page} lists {field!r}, which agent.OPTIONAL does not define")

    def test_the_page_lists_each_reason_a_link_is_not_read_and_no_other(self):
        page = f"docs/{ACCESS_PAGE.name}"
        entries = not_read_entries()
        if not entries:
            self.fail(f"{page} has no list under {NOT_READ_LEAD!r}")
        pairs = [words for words, _ in NOT_READ_REASONS]
        keys = [key for _, key in NOT_READ_REASONS]
        for entry in sorted({e for e in entries if entries.count(e) > 1}):
            with self.subTest(entry=entry):
                self.fail(f"{page} lists {entry!r} more than once")
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertIn(entry, pairs, f"{page} lists {entry!r}, which NOT_READ_REASONS lacks")
        for entry in pairs:
            with self.subTest(entry=entry):
                self.assertIn(entry, entries, f"{page} does not list {entry!r}")
        for key in sorted(set(context.NOT_READ) - set(keys)):
            with self.subTest(key=key):
                self.fail(f"context.NOT_READ has {key!r}, which NOT_READ_REASONS does not pair")
        for key in sorted(set(keys) - set(context.NOT_READ)):
            with self.subTest(key=key):
                self.fail(f"NOT_READ_REASONS pairs {key!r}, which context.NOT_READ does not have")
        # Each line that the code writes as not read takes its reason from context.NOT_READ, so
        # a new reason cannot skip the list above.
        for name in NOT_READ_FUNCTIONS:
            for arg in not_read_arguments(getattr(context, name)):
                source = ast.unparse(arg)
                with self.subTest(function=name, argument=source):
                    self.assertTrue(
                        isinstance(arg, ast.Name) or "NOT_READ[" in source,
                        f"context.{name} gives {source} as a reason a link is not read, "
                        "which context.NOT_READ does not give",
                    )


class AnnotationsTests(unittest.TestCase):
    def test_the_page_lists_each_key_the_runtime_schema_drops_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(ACCESS_PAGE.read_text().split())
        page = f"docs/{ACCESS_PAGE.name}"
        match = ANNOTATION_LIST.search(text)
        if match is None:
            self.fail(f"{page} has no list of the keys left out of the result schema")
        listed = re.findall(r"`([^`]+)`", match.group(1))
        for key in sorted({k for k in listed if listed.count(k) > 1}):
            with self.subTest(key=key):
                self.fail(f"{page} lists {key!r} more than once")
        for key in sorted(set(protocol.ANNOTATIONS) - set(listed)):
            with self.subTest(key=key):
                self.fail(f"{page} does not list {key!r}, which protocol.ANNOTATIONS holds")
        for key in sorted(set(listed) - set(protocol.ANNOTATIONS)):
            with self.subTest(key=key):
                self.fail(f"{page} lists {key!r}, which protocol.ANNOTATIONS does not hold")


def state_values(node):
    """The strings that a value can be: the branches of a conditional, or the string itself.
    The test of a conditional is not a value, so its strings do not count."""
    if isinstance(node, ast.IfExp):
        return state_values(node.body) + state_values(node.orelse)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    return []


def states_set_in(function):
    """The states that a function sets: the value of each `state` key, subscript assignment or
    keyword in its source."""
    states = set()
    for node in ast.walk(ast.parse(inspect.getsource(function))):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "state"
                ):
                    states.update(state_values(node.value))
        elif isinstance(node, ast.keyword) and node.arg == "state":
            states.update(state_values(node.value))
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "state":
                    states.update(state_values(value))
    return states


def autopilot_states_of_code():
    """The states that autopilot's steps take. `_step` takes its state second, in `autopilot`
    and in `host`. The `step` method that `host` wraps `_step` in takes it first. Only
    `host.sweep` gives a step a `state=` keyword; elsewhere the keyword sets an issue's
    document, which is not a step."""
    states = set()
    for module in (autopilot, host):
        for node in ast.walk(ast.parse(inspect.getsource(module))):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name):
                name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                name = node.func.attr
            else:
                continue
            if name == "_step" and len(node.args) >= 2:
                states.update(state_values(node.args[1]))
            elif name == "step" and node.args:
                states.update(state_values(node.args[0]))
    for node in ast.walk(ast.parse(inspect.getsource(host.sweep))):
        if isinstance(node, ast.keyword) and node.arg == "state":
            states.update(state_values(node.value))
    return states


def _allowed_by_enclosing_if(node, name, parents):
    """The strings of the tuple in the nearest `if name in (...)` whose body holds the return
    `node`, or [] when that tuple holds a value the test cannot read."""
    child, parent = node, parents.get(node)
    while parent is not None:
        test = parent.test if isinstance(parent, ast.If) else None
        if (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.In)
            and isinstance(test.left, ast.Name)
            and test.left.id == name
            and isinstance(test.comparators[0], ast.Tuple)
            and child in parent.body
        ):
            elts = test.comparators[0].elts
            if all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in elts):
                return [e.value for e in elts]
            return []
        child, parent = parent, parents.get(parent)
    return []


def _returned_states(node, value, parents):
    """The states that a return's value can be: the strings of a conditional's branches, and
    the strings that the `if` around the return allows for a name. Any other value fails."""
    if isinstance(value, ast.IfExp):
        return _returned_states(node, value.body, parents) | _returned_states(
            node, value.orelse, parents
        )
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return {value.value}
    if isinstance(value, ast.Name):
        allowed = _allowed_by_enclosing_if(node, value.id, parents)
        if allowed:
            return set(allowed)
    raise AssertionError(f"pull_state returns something the test cannot read at line {node.lineno}")


def pull_states_of_code():
    """The states that `status.pull_state` returns, and those that `status.pull_item` sets when
    a pull request has no rounds."""
    tree = ast.parse(inspect.getsource(status.pull_state))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    states = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Return):
            states.update(_returned_states(node, node.value, parents))
    return states | states_set_in(status.pull_item)


def status_keys_of_code():
    """The top-level keys of `nexkit status --json`: those of the `data` dict that
    `status.collect` builds, and each `data[KEY] = ...` there and in `cli.cmd_status`."""
    keys = set()
    for fn in (status.collect, cli.cmd_status):
        for node in ast.walk(ast.parse(inspect.getsource(fn))):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "data"
                    and isinstance(node.value, ast.Dict)
                ):
                    keys.update(
                        k.value
                        for k in node.value.keys
                        if isinstance(k, ast.Constant) and isinstance(k.value, str)
                    )
                elif (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "data"
                    and isinstance(target.slice, ast.Constant)
                    and isinstance(target.slice.value, str)
                ):
                    keys.add(target.slice.value)
    return keys


class StatusSkillTests(unittest.TestCase):
    def test_the_skill_lists_each_issue_state_the_code_sets_and_no_other(self):
        # The page wraps its lines, so the regex reads the text with one space between words.
        match = ISSUE_STATES.search(" ".join(STATUS_SKILL.read_text().split()))
        if not match:
            self.fail("skills/status/SKILL.md has no list of issue states in its `issues` bullet")
        listed = set(LISTED_STATE.findall(match.group(1)))
        if not listed:
            self.fail("skills/status/SKILL.md lists no issue state")
        code = states_set_in(status.issue_item)
        if not code:
            self.fail("status.issue_item sets no issue state that the test can read")
        for issue_state in sorted(code - listed):
            with self.subTest(state=issue_state):
                self.fail(
                    f"skills/status/SKILL.md does not list {issue_state!r}, "
                    "which status.issue_item sets"
                )
        for issue_state in sorted(listed - code):
            with self.subTest(state=issue_state):
                self.fail(
                    f"skills/status/SKILL.md lists {issue_state!r}, "
                    "which status.issue_item does not set"
                )

    def test_the_skill_lists_each_autopilot_state_the_code_gives_and_no_other(self):
        # The page wraps its lines, so the regex reads the text with one space between words.
        match = AUTOPILOT_STATES.search(" ".join(STATUS_SKILL.read_text().split()))
        if not match:
            self.fail(
                "skills/status/SKILL.md has no list of autopilot states in its `autopilot` bullet"
            )
        listed = set(LISTED_STATE.findall(match.group(1)))
        if not listed:
            self.fail("skills/status/SKILL.md lists no autopilot state")
        code = autopilot_states_of_code()
        if not code:
            self.fail("autopilot's steps give no state that the test can read")
        for step_state in sorted(code - listed):
            with self.subTest(state=step_state):
                self.fail(
                    f"skills/status/SKILL.md does not list {step_state!r}, "
                    "which autopilot._step gives"
                )
        for step_state in sorted(listed - code):
            with self.subTest(state=step_state):
                self.fail(
                    f"skills/status/SKILL.md lists {step_state!r}, "
                    "which autopilot._step does not give"
                )

    def test_the_skill_lists_each_pull_request_state_the_code_gives_and_no_other(self):
        # The page wraps its lines, so the regex reads the text with one space between words.
        match = PULL_STATES.search(" ".join(STATUS_SKILL.read_text().split()))
        if not match:
            self.fail(
                "skills/status/SKILL.md has no list of pull request states in its "
                "`pull_requests` bullet"
            )
        listed = set(LISTED_STATE.findall(match.group(1)))
        if not listed:
            self.fail("skills/status/SKILL.md lists no pull request state")
        code = pull_states_of_code()
        if not code:
            self.fail("status.pull_state gives no pull request state that the test can read")
        for pull_state in sorted(code - listed):
            with self.subTest(state=pull_state):
                self.fail(
                    f"skills/status/SKILL.md does not list {pull_state!r}, "
                    "which status.pull_state or status.pull_item gives"
                )
        for pull_state in sorted(listed - code):
            with self.subTest(state=pull_state):
                self.fail(
                    f"skills/status/SKILL.md lists {pull_state!r}, "
                    "which status.pull_state or status.pull_item does not give"
                )

    def test_the_skill_lists_each_key_status_returns_and_no_other(self):
        match = STATUS_KEYS.search(STATUS_SKILL.read_text())
        if not match:
            self.fail("skills/status/SKILL.md has no list of keys after its 'It returns:' line")
        listed_keys = LISTED_KEY.findall(match.group(1))
        if not listed_keys:
            self.fail("skills/status/SKILL.md lists no key that `nexkit status --json` returns")
        for key in sorted({k for k in listed_keys if listed_keys.count(k) > 1}):
            with self.subTest(key=key):
                self.fail(f"skills/status/SKILL.md lists {key!r} more than once")
        listed = set(listed_keys)
        code = status_keys_of_code()
        if not code:
            self.fail("status.collect and cli.cmd_status write no key that the test can read")
        for key in sorted(code - listed):
            with self.subTest(key=key):
                self.fail(
                    f"skills/status/SKILL.md does not list {key!r}, "
                    "which status.collect or cli.cmd_status writes"
                )
        for key in sorted(listed - code):
            with self.subTest(key=key):
                self.fail(
                    f"skills/status/SKILL.md lists {key!r}, "
                    "which status.collect and cli.cmd_status do not write"
                )


class ApprovableTests(unittest.TestCase):
    def test_the_page_lists_each_outcome_an_approval_merges_after_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(APPROVAL_PAGE.read_text().split())
        match = APPROVAL_OUTCOMES.search(text)
        if match is None:
            self.fail(
                "docs/events-that-start-work.md has no list of the outcomes after which "
                "an approval merges"
            )
        listed = sorted(set(re.findall(r"\bas `(\w+)`", match.group(1))))
        code = sorted(set(maintain.APPROVABLE))
        for outcome in sorted(set(code) - set(listed)):
            with self.subTest(outcome=outcome):
                self.fail(
                    f"docs/events-that-start-work.md does not list {outcome!r}, after which "
                    "maintain.APPROVABLE lets an approval merge"
                )
        for outcome in sorted(set(listed) - set(code)):
            with self.subTest(outcome=outcome):
                self.fail(
                    f"docs/events-that-start-work.md lists {outcome!r}, which "
                    "maintain.APPROVABLE does not hold"
                )


class EventSettingsTests(unittest.TestCase):
    def test_the_event_table_lists_the_settings_that_gate_each_task_and_no_other(self):
        rows = table(EVENTS_PAGE, EVENTS_HEADER)
        if not rows:
            self.fail("docs/events-that-start-work.md has no table of events and settings")
        for event in sorted(set(EVENT_TASKS) - {cells[0] for cells in rows if cells}):
            with self.subTest(event=event):
                self.fail(
                    f"docs/events-that-start-work.md has no row for {event!r}, "
                    "which EVENT_TASKS maps to a task"
                )
        for cells in rows:
            event = cells[0] if cells else ""
            with self.subTest(event=event):
                if len(cells) != 3:
                    self.fail(f"docs/events-that-start-work.md row {event!r} has no setting cell")
                if event not in EVENT_TASKS:
                    self.fail(
                        f"docs/events-that-start-work.md has a row for {event!r}, which "
                        "EVENT_TASKS does not map to a task"
                    )
                task = EVENT_TASKS[event]
                if task not in maintain.TASKS:
                    self.fail(
                        f"EVENT_TASKS maps {event!r} to {task!r}, which maintain.TASKS "
                        "does not hold"
                    )
                gates = set(maintain.TASKS[task])
                listed = set(re.findall(r"`([^`]+)`", cells[2]))
                for setting in sorted(gates - listed):
                    with self.subTest(setting=setting):
                        self.fail(
                            f"docs/events-that-start-work.md row {event!r} does not list "
                            f"{setting!r}, which maintain.TASKS[{task!r}] gates"
                        )
                for setting in sorted(listed - gates):
                    with self.subTest(setting=setting):
                        self.fail(
                            f"docs/events-that-start-work.md row {event!r} lists {setting!r}, "
                            f"which maintain.TASKS[{task!r}] does not gate"
                        )


class MergeableStatesTests(unittest.TestCase):
    def test_the_page_lists_each_mergeable_state_the_code_accepts_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(MERGE_PAGE.read_text().split())
        match = MERGEABLE_LIST.search(text)
        if match is None:
            self.fail(
                "docs/merges-and-waits.md has no list of the states in which GitHub reports "
                "a pull request as mergeable"
            )
        listed = set(re.findall(r"`([^`]+)`", match.group(1)))
        code = set(autopilot.MERGEABLE_STATES)
        for mergeable in sorted(code - listed):
            with self.subTest(mergeable=mergeable):
                self.fail(
                    f"docs/merges-and-waits.md does not list {mergeable!r}, which "
                    "autopilot.MERGEABLE_STATES has"
                )
        for mergeable in sorted(listed - code):
            with self.subTest(mergeable=mergeable):
                self.fail(
                    f"docs/merges-and-waits.md lists {mergeable!r}, which "
                    "autopilot.MERGEABLE_STATES lacks"
                )


class EveryMergeTests(unittest.TestCase):
    def test_the_page_lists_each_rule_that_blocks_every_merge_and_no_other(self):
        # Lines are wrapped, so the page is searched with its spaces made one each.
        text = " ".join(MERGE_PAGE.read_text().split())
        match = EVERY_MERGE_LIST.search(text)
        if match is None:
            self.fail("docs/merges-and-waits.md has no list of the rules that block every merge")
        listed = set()
        for bullet in EVERY_MERGE_BULLET.findall(match.group(1)):
            words = [word for word in EVERY_MERGE_SAMPLES if word in bullet]
            if not words:
                with self.subTest(bullet=bullet):
                    self.fail(
                        f"docs/merges-and-waits.md lists {bullet!r}, which "
                        "refusal.EVERY_MERGE lacks"
                    )
            listed.update(EVERY_MERGE_SAMPLES[word][0] for word in words)
        code = set(refusal.EVERY_MERGE)
        samples = {entry for entry, _, _ in EVERY_MERGE_SAMPLES.values()}
        for entry in sorted(listed - code):
            with self.subTest(entry=entry):
                self.fail(
                    f"docs/merges-and-waits.md lists {entry!r}, which refusal.EVERY_MERGE lacks"
                )
        for entry in sorted(code - samples):
            with self.subTest(entry=entry):
                self.fail(f"tests/test_docs.py has no sample for {entry!r}, which EVERY_MERGE has")
        for entry in sorted((code & samples) - listed):
            with self.subTest(entry=entry):
                self.fail(
                    f"docs/merges-and-waits.md does not list {entry!r}, which "
                    "refusal.EVERY_MERGE has"
                )
        # Each sample GitHub has only its rule, so the answer must name that rule, not the fallback.
        answers = {}
        for entry, rules, settings in EVERY_MERGE_SAMPLES.values():
            with self.subTest(entry=entry):
                gh = FakeGitHub()
                gh.add_pull(6, 5)
                gh.rules = rules
                gh.repo_settings.update({"allow_squash_merge": True, **settings})
                do, _ = refusal.explain(gh, {"pr": 6, "base": "main"}, GitHubError(405, "no"))
                self.assertNotEqual(
                    do, refusal.FALLBACK_DO, f"refusal.explain has no answer for {entry!r}"
                )
                answers[entry] = do
        self.assertEqual(
            len(set(answers.values())),
            len(answers),
            "refusal.explain gives two rules of refusal.EVERY_MERGE the same answer",
        )


def _ci_note(title="", path="e2e/order-checkout.spec.ts", line=12):
    """An error annotation of a failed job, made by autopilot's own code."""
    note = {"annotation_level": "failure", "title": title, "path": path, "start_line": line}
    return autopilot._annotated("[e2e](https://job)", note)


def _ci_job(name, *steps):
    """A failed job of ci.yml whose steps all failed, made by autopilot's own code."""
    failed = [{"name": step, "conclusion": "failure"} for step in steps]
    return autopilot._job_failure("ci.yml", {"name": name, "steps": failed}, "job")


def _ci_start():
    """The failure of a run in which no job failed, made by autopilot's own code."""
    gh = mock.Mock(attempt_jobs=lambda *_: [])
    [start] = autopilot._attempt_failures(gh, "ci.yml", {"id": 50}, 1)
    return start


def _ci_shared(step, count):
    """The one failure of a step that failed the same way in `count` jobs of ci.yml."""
    found = {}
    for n in range(count):
        autopilot._merged(found, _ci_job(f"Build {n}", step), "ci.yml")
    [failure] = found.values()
    return failure


def _ci_run(count):
    """The failure of a run with `count` new failures, made by autopilot's own code."""
    failures = [{"attempts": {1: [f"- line {n}"]}} for n in range(count)]
    return autopilot._run_failure("ci.yml", {"id": 123}, failures)


def _ci_flaky_run(count):
    """The failure of a run with `count` new flaky tests, made by autopilot's own code."""
    tests = [{"attempts": {1: [f"- line {n}"]}} for n in range(count)]
    return autopilot._flaky_run_failure("ci.yml", {"id": 123}, "main", tests)


def _ci_title(failure):
    """The title `ci_title` writes for a failure, with the kind of the failure."""
    return ("ci_title", {failure["kind"]}, autopilot.ci_title(failure, "main"))


def _red_title(*failures):
    """The title `red_title` writes for a branch's failures, with their kinds."""
    kinds = {failure["kind"] for failure in failures}
    return ("red_title", kinds, autopilot.red_title("ci.yml", list(failures), "main"))


TEST_NOTE = (
    "[chromium] › order-checkout.spec.ts:12:5 › order checkout › "
    "a customer pays for an order and the shop shows the receipt"
)
VITEST_NOTE = "OrderHistory > pages through more than twenty orders"

# The Failure cell of each row of the table, as the page writes it, with a builder of the titles
# that the code writes for its failures: each gives (function, kinds, title), for branch main.
CI_TITLE_ROWS = {
    "A test": lambda: [_ci_title(_ci_note(TEST_NOTE))],
    "A Vitest test": lambda: [
        _ci_title(_ci_note(VITEST_NOTE, "src/x/OrderHistory.test.tsx")),
    ],
    "An annotation with only a file and line": lambda: [
        _ci_title(_ci_note("", "src/orders.ts", 12)),
    ],
    "An annotation with only a file": lambda: [_ci_title(_ci_note("", "src/orders.ts", None))],
    "A job, or a step named like its job": lambda: [
        _ci_title(_ci_job("Integration tests")),
        _ci_title(_ci_job("Integration tests", "Integration tests")),
    ],
    "A step": lambda: [_ci_title(_ci_job("Lint and unit tests", "Unit tests"))],
    "A step that failed the same way in several jobs": lambda: [
        _ci_title(_ci_shared("Run actions/setup-dotnet@v5", 3)),
    ],
    "Runs with no failed job, two within a day": lambda: [_ci_title(_ci_start())],
    "A run with more than five new failures": lambda: [_ci_title(_ci_run(7))],
    "A run with more than five new tests that failed and then passed when run again": lambda: [
        _ci_title(_ci_flaky_run(7)),
    ],
    "A red branch": lambda: [
        _red_title(_ci_job("Static checks", "Lint"), _ci_job("Lint and unit tests", "Unit tests")),
    ],
    "A red branch, failures of several kinds or more than three": lambda: [
        _red_title(*[_ci_job(f"Job {n}", f"Step {n}") for n in range(4)]),
        _red_title(
            _ci_job("Lint and unit tests", "Unit tests"),
            _ci_job("Static checks", "Lint"),
            _ci_note(VITEST_NOTE, "src/x/OrderHistory.test.tsx"),
            _ci_note("", "src/a.ts", 3),
        ),
    ],
    "A red branch, two annotations with only a file and line": lambda: [
        _red_title(_ci_note("", "src/orders.ts", 12), _ci_note("", "src/a.ts", 3)),
    ],
    "A red branch with no failed job, also when run again": lambda: [_red_title(_ci_start())],
}


def ci_kinds():
    """The kinds that autopilot.py gives a failure: the strings of each `"kind"` key and each
    `kind=` keyword in its source."""
    kinds = set()
    for node in ast.walk(ast.parse(inspect.getsource(autopilot))):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "kind":
                    kinds.update(_kind_strings(value))
        elif isinstance(node, ast.keyword) and node.arg == "kind":
            kinds.update(_kind_strings(node.value))
    return kinds


def _kind_strings(value):
    """The strings that a kind can be, which must be readable: a string or conditional strings."""
    strings = state_values(value)
    if not strings:
        raise AssertionError(f"autopilot.py gives a kind the test cannot read at {value.lineno}")
    return strings


def title_forms(function):
    """A pattern for each title that `function` returns as an f-string: its constant text
    as it is, and each `{...}` as any text. Any other return fails."""
    forms = []
    for node in ast.walk(ast.parse(inspect.getsource(function))):
        if not isinstance(node, ast.Return):
            continue
        value = node.value
        if not (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "_fit"
            and len(value.args) == 2
            and isinstance(value.args[0], ast.JoinedStr)
            and isinstance(value.args[1], ast.Name)
            and value.args[1].id == "whole"
        ):
            raise AssertionError(
                f"{function.__name__} returns a title the test cannot read at {node.lineno}"
            )
        forms.append(
            "".join(
                re.escape(part.value) if isinstance(part, ast.Constant) else ".+"
                for part in value.args[0].values
            )
        )
    return forms


def subject_forms():
    """A pattern for each `"subject": f"..."` that autopilot.py writes in a dict, built like
    `title_forms`: its constant text as it is, and each `{...}` as any text."""
    forms = []
    for node in ast.walk(ast.parse(inspect.getsource(autopilot))):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=True):
            if isinstance(key, ast.Constant) and key.value == "subject":
                if isinstance(value, ast.JoinedStr):
                    forms.append(
                        "".join(
                            re.escape(part.value) if isinstance(part, ast.Constant) else ".+"
                            for part in value.values
                        )
                    )
    return forms


class CiTitlesTests(unittest.TestCase):
    def test_the_title_table_lists_each_title_the_code_writes_and_no_other(self):
        rows = indented_table(CI_TITLES_PAGE, CI_TITLES_HEADER)
        self.assertTrue(rows, "docs/ci-issue-titles.md has no table of CI issue titles")
        listed = {"ci_title": [], "red_title": []}  # the Title cells, by the function that wrote
        kinds = set()  # the kinds of the failures that ci_title writes a title for
        for failure, title in rows:
            with self.subTest(row=failure):
                if failure not in CI_TITLE_ROWS:
                    self.fail(
                        f"docs/ci-issue-titles.md has a row {failure!r} the test cannot build"
                    )
                for function, row_kinds, built in CI_TITLE_ROWS[failure]():
                    self.assertEqual(
                        title,
                        built,
                        f"docs/ci-issue-titles.md row {failure!r} says {title!r}, "
                        f"but {function} writes {built!r}",
                    )
                    listed[function].append(title)
                    if function == "ci_title":
                        kinds |= row_kinds
        for failure in sorted(set(CI_TITLE_ROWS) - {row[0] for row in rows}):
            with self.subTest(builder=failure):
                self.fail(
                    f"docs/ci-issue-titles.md has no row for {failure!r}, which the test builds"
                )
        for kind in sorted(ci_kinds()):
            with self.subTest(kind=kind):
                if kind not in kinds:
                    self.fail(
                        f"docs/ci-issue-titles.md has no row for a {kind!r} failure, which "
                        "autopilot.py gives a kind and ci_title writes a title for"
                    )
        for name in ("ci_title", "red_title"):
            for form in title_forms(getattr(autopilot, name)):
                with self.subTest(form=form):
                    if not any(re.fullmatch(form, title) for title in listed[name]):
                        self.fail(
                            f"docs/ci-issue-titles.md has no row for a title of the form {form!r}, "
                            f"which autopilot.{name} writes"
                        )
        titles = listed["ci_title"] + listed["red_title"]
        for form in subject_forms():
            with self.subTest(subject=form):
                if not any(re.match(form + " ", title) for title in titles):
                    self.fail(
                        f"docs/ci-issue-titles.md has no row whose title starts with the "
                        f"subject {form!r}, which autopilot.py writes"
                    )


def blank_section(lines, heading):
    """The lines with the `## ` section that starts at `heading` blanked, so line numbers hold."""
    lines = list(lines)
    start = next((i for i, line in enumerate(lines) if line.rstrip() == heading), None)
    if start is None:
        return lines
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[:start] + [""] * (end - start) + lines[end:]


def history_mentions(relative, text):
    """Each `path:line` of a file that names an earlier release or bounds a rule by one, outside
    the history that HISTORY_FILES and HISTORY_SECTIONS keep."""
    if relative in HISTORY_FILES:
        return []
    lines = text.splitlines()
    if relative in HISTORY_SECTIONS:
        lines = blank_section(lines, HISTORY_SECTIONS[relative])
    return [f"{relative}:{n}" for n, line in enumerate(lines, 1) if HISTORY.search(line)]


def history_in_the_tree():
    """Each `path:line` in the repository, `.git` and the caches aside, that names an earlier
    release outside the history. A file that is not UTF-8 is not a repository file here."""
    found = []
    for path in sorted(ROOT.rglob("*")):
        relative = path.relative_to(ROOT)
        if NOT_THE_TREE.intersection(relative.parts) or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        found += history_mentions(relative.as_posix(), text)
    return found


class HistoryTests(unittest.TestCase):
    def test_no_file_names_an_earlier_release_outside_the_history(self):
        # The helper is checked on samples first, so that a helper which finds nothing cannot
        # pass the tree. The samples are joined from parts, so this file matches none of them.
        self.assertEqual(history_mentions("docs/x.md", "NexKit " + "6.2"), ["docs/x.md:1"])
        self.assertEqual(history_mentions("docs/x.md", "Until " + "7.0"), ["docs/x.md:1"])
        self.assertEqual(history_mentions("docs/x.md", "before NexKit " + "7.0"), ["docs/x.md:1"])
        self.assertEqual(history_mentions("docs/x.md", "Before " + "1.0"), ["docs/x.md:1"])
        roadmap = "## Done\n\nNexKit " + "6.2 shipped.\n\n## Later\n\nNexKit " + "6.2 again.\n"
        self.assertEqual(history_mentions("docs/roadmap.md", roadmap), ["docs/roadmap.md:7"])
        upgrading = "## Upgrading from earlier releases\n\nNexKit " + "6.2 changed.\n"
        self.assertEqual(history_mentions("docs/configuration.md", upgrading), [])
        self.assertEqual(history_mentions("CHANGELOG.md", "NexKit " + "6.2"), [])
        for relative, heading in HISTORY_SECTIONS.items():
            with self.subTest(page=relative):
                text = (ROOT / relative).read_text(encoding="utf-8")
                self.assertIn(f"\n{heading}\n", f"\n{text}", "the history section is renamed")
        for where in history_in_the_tree():
            with self.subTest(where=where):
                self.fail(
                    f"{where} names an earlier release or bounds a rule by one: explain the "
                    "rule by its own reason (D16)"
                )


if __name__ == "__main__":
    unittest.main()
