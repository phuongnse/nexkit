#!/usr/bin/env python3
"""Run every agent stage, and the change check, against a real agent runtime on a tiny repository.

This is the check that a runtime version works with NexKit: it exercises the real CLI
flags, event stream and structured results that unit tests replace with a fake. It costs
a few cents.

- claude-code: model `haiku`. Needs a Claude login or credential.

A runtime added to nexkit/runtimes/ adds its settings to SETTINGS here.

    scripts/smoke.py [--runtime claude-code] [--program PATH]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nexkit import agent, change_check, protocol  # noqa: E402
from nexkit.agent import action_for, run_action  # noqa: E402
from nexkit.config import validate  # noqa: E402
from nexkit.context import current_fix, for_prompt  # noqa: E402
from nexkit.publish import pull_body, render_plan  # noqa: E402
from nexkit.report import review_body  # noqa: E402
from nexkit.runtimes import RUNTIMES  # noqa: E402
from nexkit.runtimes.base import TOKENS  # noqa: E402
from nexkit.state import PLAN_MARKER, empty_state  # noqa: E402

CHECKS = [{"name": "test", "run": "python3 -m unittest -v"}]
CHECKLIST = [
    "A changed function has a test that calls it",
    # One that a person decides, as `review.checklist` allows.
    {"text": "The change adds no exception to a check and loosens none", "person": True},
]
CONFIG = {}  # set by main() for the runtime under test


# The configuration keys that run every stage on each runtime.
SETTINGS = {
    "claude-code": {
        "agents": {
            "claude": {
                "runtime": "claude-code",
                "provider": "anthropic",
                "oauth_token_secret": "CLAUDE_CODE_OAUTH_TOKEN",
            }
        },
        "model": "haiku",
    },
}


# What the context step hands the agent step: what it fetched from GitHub, and the fields that
# later steps read (`context.record`). The agent step writes each prompt from it.
CONTEXT = {
    "inputs": {
        "item": {
            "id": 1,
            "title": "add() returns the wrong result",
            "body": "calc.add(2, 3) returns -1. It should return 5.",
            "change": None,
            "person": False,
        },
        "notes": "",
        "discussion": {"item": [], "change": []},
        "plan": None,
    },
    "state": None,
    "title": "add() returns the wrong result",
    "person": False,
    "replan": False,
}


def context_with(inputs=None, item=None, **fields):
    """`CONTEXT` with `inputs` added to what it fetched, `item` to its item, and `fields`
    set in the record."""
    fetched = {**CONTEXT["inputs"], **(inputs or {})}
    fetched["item"] = {**fetched["item"], **(item or {})}
    found = {**CONTEXT, **fields, "inputs": fetched}
    if item and "title" in item:
        found["title"] = item["title"]
    return found


def said(author, text, number=1):
    """A collaborator's comment on the issue, as the context step fetches it."""
    return {
        "id": number,
        "at": "2026-11-01T00:00:00Z",
        "author": author,
        "text": text,
        "kind": "comment",
    }


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def make_repo(root):
    origin = root / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (origin / "test_calc.py").write_text(
        "import unittest\n\nfrom calc import add\n\n\n"
        "class CalcTests(unittest.TestCase):\n"
        "    def test_add_zero(self):\n"
        "        self.assertEqual(add(0, 0), 0)\n"
    )
    git(origin, "add", "-A")
    git(origin, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    work = root / "work"
    git(root, "clone", "-q", str(origin), str(work))
    return work


def stage(name, work, out, program, context=None, *, want="done", **kw):
    cfg = CONFIG["cfg"]
    version = git(work, "rev-parse", "HEAD").strip() if name in ("fix", "review") else None
    action = action_for(name, cfg, version)
    result, ran = run_action(action, context or CONTEXT, cfg, work, out, program=program, **kw)
    keys = ("status", "error", "tokens", "changed_files", "conflicts")
    summary = {k: result.get(k) for k in keys}
    print(f"{name}: {json.dumps(summary)}", flush=True)
    if result["status"] != want:
        raise SystemExit(f"{name} stage failed: {result.get('error')}")
    counted(name, result)
    conforms(name, ran, name)
    # The readable transcript pairs every tool call with its result. Planning, implementing
    # and fixing cannot be done without reading or changing the code, so those stages must
    # call tools; a review may judge from the diff and check results in its prompt.
    transcript = (Path(out) / "transcript.md").read_text()
    if "Result: no result" in transcript:
        raise SystemExit(f"{name}: transcript.md has a tool call without its result")
    if name != "review" and "\n### [" not in transcript:
        raise SystemExit(f"{name}: transcript.md has no tool calls; could the agent read the code?")
    return result


def triage(root, program):
    """Triage picks a profile from the issue text, and a collaborator's request wins."""
    cfg = validate(
        {
            **CONFIG["settings"],
            "default_profile": "standard",
            "profiles": {
                "standard": {"when": "A small, clear change to one function."},
                "hard": {"when": "Changes authentication, permissions or the storage format."},
            },
        }
    )
    cases = [
        (CONTEXT, "standard"),
        (
            context_with(
                {"discussion": {"item": [said("olivia", "Plan this with the hard profile.")]}}
            ),
            "hard",
        ),
    ]
    for number, (context, want) in enumerate(cases, 1):
        action = action_for("triage", cfg)
        out = root / f"triage-{number}"
        result, ran = run_action(action, context, cfg, None, out, previous=None, program=program)
        keys = ("status", "profile", "chosen_by", "reason", "error", "tokens")
        print(f"triage: {json.dumps({k: result.get(k) for k in keys})}", flush=True)
        if result["chosen_by"] != "triage" or result["profile"] != want or not result["reason"]:
            raise SystemExit(f"triage: wanted {want}, got {result}")
        counted("triage", result)
        conforms("triage", ran, "triage")


def result_again(root, program):
    """A session without a result that fits is asked for its result alone and goes on where
    it stopped: it still knows what the issue said. NexKit's own check turns the first
    result down here, as it turns down one that leaves out a required field."""
    cfg = validate(
        {
            **CONFIG["settings"],
            "default_profile": "standard",
            "profiles": {"standard": {"when": "Any change."}, "hard": {"when": "Never."}},
        }
    )
    real, seen = agent.problems, []

    def first_refused(value, schema, where="result"):
        seen.append(value)
        if len(seen) == 1:
            return ["result.reason must quote the code word that the issue gives"]
        return real(value, schema, where)

    body = f"{CONTEXT['inputs']['item']['body']} The code word for this issue is PELICAN."
    context = context_with(item={"body": body})
    with mock.patch.object(agent, "problems", first_refused):
        action = action_for("triage", cfg)
        out = root / "result-again"
        result, ran = run_action(action, context, cfg, None, out, previous=None, program=program)
    keys = ("status", "profile", "reason", "asked_again", "error", "tokens")
    print(f"result again: {json.dumps({k: result.get(k) for k in keys})}", flush=True)
    if not RUNTIMES[CONFIG["runtime"]].resumes:
        if not result.get("transient") or result.get("asked_again"):
            raise SystemExit(f"result again: wanted a transient stop, got {result}")
        return
    if not result.get("asked_again") or result.get("chosen_by") != "triage":
        raise SystemExit(f"result again: the session gave no result when asked: {result}")
    if "PELICAN" not in result["reason"].upper():
        raise SystemExit(f"result again: the session did not go on where it stopped: {result}")
    counted("result again", result)
    conforms("result again", ran, "triage")


def change_check_answers(root, program):
    """The change check says that a question asks for no change, and that a request asks for one."""
    cases = [
        ("Thanks! Which Python versions did you run the tests on?", False),
        ("Please also make add() accept an optional third number c, default 0, with a test.", True),
    ]
    for number, (text, want) in enumerate(cases, 1):
        comment = {
            "login": "olivia",
            "link": "https://github.com/acme/app/pull/2#issuecomment-1",
            "text": text,
        }
        check = {
            "number": 1,
            "stage": "fix",
            "title": CONTEXT["title"],
            "criteria": ["add(2, 3) returns 5"],
            "comments": [comment],
        }
        out = root / f"change-check-{number}"
        result = change_check.ask(check, CONFIG["cfg"], out, program=program)
        keys = ("status", "output", "error", "tokens")
        print(f"change check: {json.dumps({k: result.get(k) for k in keys})}", flush=True)
        if result["status"] != "done":
            raise SystemExit(f"change check: the check stopped: {result.get('error')}")
        output = result["output"]
        found = agent.problems(output, change_check.SCHEMA)
        if found:
            raise SystemExit(f"change check: the result does not fit its schema: {found}")
        if output["asks_change"] != want or not output["reason"]:
            raise SystemExit(f"change check: wanted asks_change {want} with a reason, got {output}")
        counted("change check", result)
        outcome = change_check.outcome(result)
        if want and outcome is not None:
            raise SystemExit(f"change check: a request ended the round: {outcome}")
        if not want and (outcome or {}).get("status") != change_check.STATUS:
            raise SystemExit(f"change check: a question did not end the round: {outcome}")


def conforms(name, ran, stage):
    """The runner's result and its output fit the protocol's schemas."""
    found = protocol.check(ran, "actions/runAgent.result.schema.json", "run")
    if ran["output"] is not None:
        found += protocol.check(ran["output"], f"results/{stage}.schema.json", "output")
    if found:
        raise SystemExit(f"{name}: the runner's result does not fit the protocol: {found}")


def counted(name, result):
    """The runtime reported the run's tokens, in the form every runtime shares."""
    tokens = result.get("tokens") or {}
    if set(tokens) != set(TOKENS) or not tokens["input"] or not tokens["output"]:
        raise SystemExit(f"{name}: the runtime reported no tokens: {tokens}")


def conflicted(root, name, path, start, base, pull):
    """A checkout of branch nexkit/issue-1 whose change to `path` conflicts with main's.
    `base` and `pull` are (content, commit message)."""
    origin = root / name
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    commit = ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam"]
    (origin / path).write_text(start)
    git(origin, "add", "-A")
    git(origin, *commit, "init")
    git(origin, "checkout", "-q", "-b", "nexkit/issue-1")
    (origin / path).write_text(pull[0])
    git(origin, *commit, pull[1])
    git(origin, "checkout", "-q", "main")
    (origin / path).write_text(base[0])
    git(origin, *commit, base[1])
    work = root / f"{name}-work"
    git(root, "clone", "-q", "-b", "nexkit/issue-1", str(origin), str(work))
    return work


def fixing(item, plan=None, results=(), **fields):
    """The record of a fix round on pull request 2, after the checks `results`."""
    checks = {"results": list(results), "required": None, "diagnose": []}
    inputs = {"checks": checks, "discussion": {"item": [], "change": [], "said": []}}
    if plan is not None:
        inputs["plan"] = plan
    return context_with(inputs, item={"change": 2, **item}, **fields)


def conflicts(root, program):
    """Fix rounds on pull requests that conflict with main: one conflict has one right
    answer, the other needs a person's decision, which a note then gives."""
    context = fixing(
        {
            "title": "Add small helper functions",
            "body": "Add the helper functions this project needs.",
        }
    )
    calc = "def add(a, b):\n    return a + b\n"
    work = conflicted(
        root,
        "trivial",
        "calc.py",
        calc,
        (calc + "\n\ndef mul(a, b):\n    return a * b\n", "Add mul()"),
        (calc + "\n\ndef sub(a, b):\n    return a - b\n", "Add sub()"),
    )
    fix = stage("fix", work, root / "fix-trivial", program, context, base="main")
    merged = (work / "calc.py").read_text()
    if fix["conflicts"] != ["calc.py"] or "def mul" not in merged or "def sub" not in merged:
        raise SystemExit(f"fix: both sides were not kept:\n{merged}")

    greet = "def greeting(name):\n    return {}\n"
    choice = (
        root,
        "choice",
        "greet.py",
        greet.format('"Hello " + name'),
        (greet.format('"Welcome, " + name + "!"'), "Greet visitors with Welcome"),
        (greet.format('"Hi " + name'), "Greet visitors with Hi"),
    )
    work = conflicted(*choice)
    blocked = stage("fix", work, root / "fix-choice", program, context, base="main", want="blocked")
    questions = blocked["output"]["open_conflicts"]
    print(f"open conflicts: {json.dumps(questions)}", flush=True)
    if not any(
        re.fullmatch(r"greet\.py(:\d+)?", item.get("location", "")) and item["question"]
        for item in questions
    ):
        raise SystemExit("fix: the open conflict in greet.py was not listed")
    asked(questions, "fix")

    shutil.rmtree(root / "choice")
    shutil.rmtree(root / "choice-work")
    work = conflicted(*choice)
    note = 'In greet.py, keep this pull request\'s greeting: "Hi " + name.'
    noted = {**context, "inputs": {**context["inputs"], "notes": note}}
    stage("fix", work, root / "fix-note", program, noted, base="main")
    if (work / "greet.py").read_text() != greet.format('"Hi " + name'):
        raise SystemExit("fix: the note's decision was not followed")


def moved_base(root, program):
    """An automatic fix round after failing checks, on a branch behind a base branch that
    has since fixed the failure: it merges the base branch, and the agent changes nothing
    else."""
    origin = root / "moved"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    commit = ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm"]
    test = (
        "import unittest\n\nfrom calc import add\n\n\nclass T(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
    )
    files = {"calc.py": "def add(a, b):\n    return a - b\n", "test_calc.py": test}
    for name, text in files.items():
        (origin / name).write_text(text)
    git(origin, "add", "-A")
    git(origin, *commit, "init")
    git(origin, "checkout", "-q", "-b", "nexkit/issue-1")
    (origin / "greet.py").write_text('def greeting(name):\n    return "Hi " + name\n')
    git(origin, "add", "-A")
    git(origin, *commit, "Add greeting()")
    git(origin, "checkout", "-q", "main")
    fixed = "def add(a, b):\n    return a + b\n"
    (origin / "calc.py").write_text(fixed)
    git(origin, *commit, "Fix add()", "-a")
    work = root / "moved-work"
    git(root, "clone", "-q", "-b", "nexkit/issue-1", str(origin), str(work))
    failed = {
        "name": "test",
        "run": "python3 -m unittest -v",
        "exit_code": 1,
        "passed": False,
        "output": "FAIL: test_add (test_calc.T.test_add)\nAssertionError: -1 != 5\n",
    }
    context = fixing(
        {"title": "Add greeting()", "body": "Add a greeting(name) function."},
        plan="Add greeting() in greet.py.",
        results=[failed],
        merge_moved_base=True,
    )
    fix = stage("fix", work, root / "fix-moved", program, context, base="main")
    if not fix["start_base"] or fix["conflicts"] or (work / "calc.py").read_text() != fixed:
        raise SystemExit(f"fix: the moved base branch was not merged: {fix}")
    if fix["changed_files"] != ["calc.py"]:
        raise SystemExit(f"fix: the agent changed files the merge had fixed: {fix}")


def asked(questions, name):
    """Each question has options, and names the recommended one by its number, or 0."""
    for item in questions:
        if not item["options"] or not 0 <= item["recommended"] <= len(item["options"]):
            raise SystemExit(f"{name}: a question without options or with a stray choice: {item}")


def plan_questions(root, work, program):
    """A plan of an issue that leaves a choice open asks about it, with options, and may
    recommend one."""
    body = (
        "Add calc.round_price(x), which rounds a price to two decimals. We have not "
        "decided whether halves round up or to even: ask us, and say which you recommend."
    )
    context = context_with(item={"title": "Add round_price()", "body": body})
    plan = stage("plan", work, root / "plan-questions", program, context)
    questions = plan["output"]["questions"]
    print(f"plan questions: {json.dumps(questions)}", flush=True)
    if not questions:
        raise SystemExit("plan: the open choice was not asked")
    asked(questions, "plan")
    if "(recommended)" not in render_plan(plan["output"]) and any(
        q["recommended"] for q in questions
    ):
        raise SystemExit("plan: the rendered plan does not mark the recommended option")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runtime", choices=list(RUNTIMES), default="claude-code")
    parser.add_argument("--program", help="The runtime's executable (default: on PATH)")
    args = parser.parse_args()
    runtime = RUNTIMES[args.runtime]
    args.program = args.program or runtime.program
    CONFIG["settings"] = SETTINGS[args.runtime]
    CONFIG["runtime"] = args.runtime
    CONFIG["cfg"] = validate(
        {**CONFIG["settings"], "checks": CHECKS, "review": {"checklist": CHECKLIST}}
    )

    version_output = subprocess.run(
        [args.program, "--version"], capture_output=True, text=True, check=True
    ).stdout
    version = re.search(r"\d+\.\d+\.\d+", version_output).group(0)
    print(f"{args.runtime} {version}; NexKit pins {runtime.version}", flush=True)
    if version != runtime.version:
        raise SystemExit(f"The installed {args.runtime} is not the pinned version.")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work = make_repo(root)

        triage(root, args.program)
        result_again(root, args.program)
        change_check_answers(root, args.program)
        plan = stage("plan", work, root / "plan", args.program)
        for field in ("changes", "acceptance_criteria", "implementation_notes"):
            if not plan["output"][field]:
                raise SystemExit(f"plan: no {field}")
        plan_questions(root, work, args.program)
        approved = render_plan(plan["output"]).removeprefix(PLAN_MARKER).strip()
        CONTEXT["inputs"]["plan"] = approved
        if "<summary>Implementation notes</summary>" not in approved:
            raise SystemExit("plan: the rendered plan lacks the implementation notes")
        print(approved, flush=True)

        # A re-plan revises that plan with what was asked since it.
        # A change of scope that no first plan contains, so the re-plan must say what changed.
        since = said("olivia", "Also let add() take an optional third number c, default 0.", 2)
        note = "Add the optional third argument, and test that add(1, 2, 3) returns 6."
        context = context_with(
            {
                "notes": note,
                "discussion": {"item": [since], "change": []},
                "previous_plan": {"text": approved, "before": 0},
            },
            replan=True,
        )
        replan = stage("plan", work, root / "replan", args.program, context)
        revision = replan["output"]["revision"]
        print(render_plan(replan["output"], replan=True), flush=True)
        if revision["started_over"] or not revision["changes"]:
            raise SystemExit(f"replan: wanted a revision with changes, got {revision}")

        implement = stage("implement", work, root / "implement", args.program)
        if "calc.py" not in implement["changed_files"]:
            raise SystemExit("implement: calc.py was not changed")
        body = pull_body({"issue": 1}, implement)
        if "## What changed" not in body or "## How it is tested" not in body:
            raise SystemExit(f"implement: incomplete pull request description:\n{body}")
        print(body, flush=True)

        # Publish from a fresh checkout, as the pipeline's publish job does, then review it.
        published = root / "published"
        git(root, "clone", "-q", str(root / "origin"), str(published))
        git(published, "checkout", "-q", "-b", "nexkit/issue-1")
        git(published, "apply", "--index", str(root / "implement" / "changes.patch"))
        git(published, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "fix")
        work = published
        test = subprocess.run(
            [sys.executable, "-m", "unittest"], cwd=work, capture_output=True, text=True
        )
        checks = [
            {
                "name": "test",
                "run": "python3 -m unittest -v",
                "exit_code": test.returncode,
                "passed": test.returncode == 0,
                "output": test.stderr[-2000:],
            }
        ]
        if not checks[0]["passed"]:
            raise SystemExit("implement: the published change fails its tests")
        review = stage("review", work, root / "review", args.program, checks=checks, base="main")
        if review["output"]["verdict"] not in ("approve", "request_changes"):
            raise SystemExit("review: no verdict")
        if not review["output"]["criteria"]:
            raise SystemExit("review: no acceptance criteria assessed")
        print(review_body(review, checks), flush=True)
        texts = [item if isinstance(item, str) else item["text"] for item in CHECKLIST]
        if [entry["item"] for entry in review["output"]["checklist"]] != texts:
            raise SystemExit(f"review: the checklist is not answered: {review['output']}")

        # A fix round, then a second review that gets the previous round as input.
        reviewed = git(work, "rev-parse", "HEAD")
        (work / "test_calc.py").write_text(
            (work / "test_calc.py").read_text()
            + "\n    def test_add_negative(self):\n        self.assertEqual(add(-2, -3), -5)\n"
        )
        git(work, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "fix")
        state = empty_state(1)
        state["last_review"] = {
            "round": 1,
            "head": reviewed,
            "verdict": "request_changes",
            "findings": [
                {
                    "severity": "blocking",
                    "file": "test_calc.py",
                    "line": 0,
                    "body": "No test covers negative numbers.",
                },
                {
                    "severity": "suggestion",
                    "file": "calc.py",
                    "line": 1,
                    "body": "Rename add() to add_numbers().",
                },
            ],
        }
        decision = {"action": "fix", "pr": 2, "auto": False, "note": "Keep the name add()."}
        fix = {
            "status": "done",
            "summary": "Added test_add_negative. Kept the name add(), as the note asks.",
        }
        # No fix round was recorded since that review; this run's fix is the one it reads, as
        # the newest record, numbered after the review's round.
        current = current_fix(decision, fix)
        head = git(work, "rev-parse", "HEAD")
        kept = for_prompt(1, {"id": "2", "version": head}, state, current)
        item = {"change": 2}
        context = context_with(item=item, state=kept, previous_head=reviewed)
        second = stage(
            "review", work, root / "second", args.program, context, checks=checks, base="main"
        )
        previous = second["output"]["previous_findings"]
        print(f"previous findings: {json.dumps(previous)}", flush=True)
        if not previous:
            raise SystemExit("second review: previous findings were not assessed")
        resolutions = {"resolved", "unresolved", "rejection_accepted"}
        if any(item["resolution"] not in resolutions for item in previous):
            raise SystemExit(f"second review: bad resolution in {previous}")
        if {item["severity"] for item in previous} != {"blocking", "suggestion"}:
            raise SystemExit(f"second review: severities not kept in {previous}")
        # A person's pull request: no plan, so no criteria, and no limit on protected paths.
        context = context_with(item={"id": 3, "change": 3, "person": True}, person=True)
        person = stage(
            "review", work, root / "person", args.program, context, checks=checks, base="main"
        )
        if person["output"]["verdict"] not in ("approve", "request_changes"):
            raise SystemExit("person's review: no verdict")
        if person["output"]["criteria"]:
            raise SystemExit(f"person's review: criteria without a plan: {person['output']}")
        print(review_body(person, checks, person=True), flush=True)
        conflicts(root, args.program)
        moved_base(root, args.program)
    print("Smoke test passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
