import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

import nexkit
import nexkit.config
from nexkit import (
    app,
    autopilot,
    cli,
    dispatches,
    host,
    item_state,
    maintain,
    pauses,
    progress,
    route,
    scaffold,
    sweepreads,
)
from nexkit.github import GitHub, GitHubError
from nexkit.globs import branch_matches
from nexkit.runtimes import DECLARED_SECRETS, RUNTIMES, SECRET_SLOTS
from nexkit.state import (
    ACTIONS_BOT,
    BOT_LOGINS,
    PLAN_MARKER,
    RUNNING,
    SUCCESS,
    by_bot,
    check_fingerprint,
    empty_state,
    render_state,
    setup_fingerprint,
    with_run,
)
from tests import support
from tests.support import (
    APP,
    BOT_LOGIN,
    CLAUDE,
    PROFILES,
    FakeClaude,
    FakeGitHub,
    GitRepos,
    git,
    make_config,
)
from tests.test_agent import CONTEXT, FIX_DONE
from tests.test_host import ACCEPT_ATTENTION, round_stored
from tests.test_route import stored_plan

ROOT = Path(__file__).resolve().parent.parent


class InitDoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        patcher = mock.patch.object(scaffold, "github_app", return_value=(APP, []))
        self.github_app = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_init_writes_config_and_workflow(self):
        with contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(
                ["init", "--repo", str(self.root), "--check", "test=npm test", "--setup", "npm ci"]
            )
        self.assertEqual(code, 0)
        cfg = json.loads((self.root / ".nexkit/config.json").read_text())
        self.assertEqual(cfg["checks"], [{"name": "test", "run": "npm test"}])
        self.assertEqual(cfg["setup"], ["npm ci"])
        workflow = (self.root / ".github/workflows/nexkit.yml").read_text()
        tag = f"v{nexkit.__version__}"
        self.assertIn(f"uses: phuongnse/nexkit/.github/workflows/pipeline.yml@{tag}", workflow)
        self.assertIn(f"nexkit_ref: {tag}", workflow)
        self.assertNotIn("__KIT", workflow)
        self.assertEqual(cli.main(["init", "--repo", str(self.root)]), 2)  # refuses overwrite
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["init", "--repo", str(self.root), "--force"]), 0)

    def test_init_names_the_people_to_notify(self):
        args = ["init", "--repo", str(self.root), "--notify", "@olivia", "--notify", "alice"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main([*args, "--notify", "olivia"]), 0)
        cfg = json.loads((self.root / ".nexkit/config.json").read_text())
        self.assertEqual(cfg["notify"], ["olivia", "alice"])

    def test_init_names_the_artifacts_of_ci_runs(self):
        args = ["init", "--repo", str(self.root), "--evidence-artifact", "test-results-e2e"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(args), 0)
        cfg = json.loads((self.root / ".nexkit/config.json").read_text())
        self.assertEqual(cfg["evidence"], {"artifacts": ["test-results-e2e"]})

    def test_init_and_doctor_take_any_number_of_artifacts_and_patterns(self):
        names = [f"test-results-e2e-{n}" for n in range(1, 13)] + ["test-results-unit-*"]
        args = ["init", "--repo", str(self.root), "--check", "test=true"]
        for name in names:
            args += ["--evidence-artifact", name]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(args), 0)
        cfg = json.loads((self.root / ".nexkit/config.json").read_text())
        self.assertEqual(cfg["evidence"], {"artifacts": names})
        self.assertIn((True, ".nexkit/config.json is valid"), scaffold.doctor(self.root))
        args = ["init", "--repo", str(self.root), "--force", "--evidence-artifact", "a*b"]
        self.assertEqual(cli.main(args), 2)

    def test_init_rejects_bad_check(self):
        self.assertEqual(cli.main(["init", "--repo", str(self.root), "--check", "npm test"]), 2)
        self.assertFalse((self.root / ".nexkit").exists())

    def test_init_sets_each_field_of_a_check(self):
        with contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(
                [
                    "init",
                    "--repo",
                    str(self.root),
                    "--check",
                    "test=npm test",
                    "--check",
                    "e2e=scripts/e2e.sh",
                    "--check-timeout",
                    "e2e=40",
                    "--check-slow",
                    "e2e",
                    "--check-results",
                    "e2e=test-results",
                    "--check-results",
                    "e2e=artifacts/logs",
                    "--check-unaffected",
                    "e2e=docs/**",
                    "--check-unaffected",
                    "e2e=web/**",
                    "--check-unaffected",
                    "e2e=!web/package.json",
                ]
            )
        self.assertEqual(code, 0)
        cfg = json.loads((self.root / ".nexkit/config.json").read_text())
        self.assertEqual(
            cfg["checks"],
            [
                {"name": "test", "run": "npm test"},
                {
                    "name": "e2e",
                    "run": "scripts/e2e.sh",
                    "timeout_minutes": 40,
                    "slow": True,
                    "results": ["test-results", "artifacts/logs"],
                    "unaffected_by": ["docs/**", "web/**", "!web/package.json"],
                },
            ],
        )

    def test_init_runs_checks_in_parallel_jobs_and_groups(self):
        with contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(
                [
                    "init",
                    "--repo",
                    str(self.root),
                    "--check",
                    "build=make",
                    "--check",
                    "lint=make lint",
                    "--check",
                    "e2e=scripts/e2e.sh",
                    "--parallel-checks",
                    "--check-group",
                    "build=fast",
                    "--check-group",
                    "lint=fast",
                ]
            )
        self.assertEqual(code, 0)
        cfg = json.loads((self.root / ".nexkit/config.json").read_text())
        self.assertTrue(cfg["parallel_checks"])
        self.assertEqual([c.get("group") for c in cfg["checks"]], ["fast", "fast", None])

    def test_init_rejects_a_check_field_without_its_check_or_value(self):
        for flags in (
            ["--check-group", "test=fast"],  # without --parallel-checks
            ["--check-group", "e2e=fast", "--parallel-checks"],
            ["--check-slow", "e2e"],
            ["--check-timeout", "test"],
            ["--check-timeout", "test=soon"],
            ["--check-timeout", "test=0"],
            ["--check-results", "test=../outside"],
            ["--check-unaffected", "e2e=docs/**"],
            ["--check-unaffected", "test"],
            ["--check-unaffected", "test=docs/"],
            ["--check-unaffected", "test=!docs/**"],
        ):
            with self.subTest(flags=flags):
                code = cli.main(["init", "--repo", str(self.root), "--check", "test=x", *flags])
                self.assertEqual(code, 2)
                self.assertFalse((self.root / ".nexkit").exists())

    def test_doctor_without_github(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        git(self.root, "init", "-q")
        findings = scaffold.doctor(self.root)
        self.assertIn((True, ".nexkit/config.json is valid"), findings)
        self.assertTrue(any(f"pipeline at v{nexkit.__version__}" in m for ok, m in findings if ok))
        self.assertIn((False, "The 'origin' remote is not a GitHub repository"), findings)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["doctor", "--repo", str(self.root)]), 1)

    def test_doctor_rejects_a_path_pattern_that_is_not_a_glob(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["checks"][0]["unaffected_by"] = ["docs/**", "web/[a"]
        path.write_text(json.dumps(raw))
        self.assertIn(
            (False, "checks[0].unaffected_by: 'web/[a' has a `[` without its `]`"),
            scaffold.doctor(self.root),
        )

    def test_doctor_checks_the_workflows_to_start_after_a_merge(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["merge"]["after_workflows"] = [
            "ci.yml",
            {"workflow": "lint.yml", "every": 5},
            {"workflow": "e2e.yml", "every": 30},
        ]
        path.write_text(json.dumps(cfg))
        workflows = self.root / ".github/workflows"
        (workflows / "ci.yml").write_text("on:\n  push:\n  workflow_dispatch:\n")
        (workflows / "lint.yml").write_text("# no workflow_dispatch yet\non: [push]\n")
        findings = scaffold.doctor(self.root)
        self.assertIn(
            (True, "merge.after_workflows: ci.yml can be started after a merge"), findings
        )
        self.assertIn(
            (
                False,
                "merge.after_workflows: lint.yml has no workflow_dispatch trigger, "
                "so NexKit cannot start it after a merge",
            ),
            findings,
        )
        self.assertIn(
            (False, "merge.after_workflows: .github/workflows/e2e.yml does not exist"), findings
        )
        # An entry that waits for no positive number of commits is not valid.
        cfg["merge"]["after_workflows"][1]["every"] = 0
        path.write_text(json.dumps(cfg))
        self.assertIn(
            (False, "merge.after_workflows[1].every must be an integer from 1 to 1000"),
            scaffold.doctor(self.root),
        )

    def test_doctor_marks_an_after_merge_workflow_with_a_required_input_without_a_default(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true", "--force"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["merge"]["after_workflows"] = ["ci.yml"]
        path.write_text(json.dumps(cfg))
        started = (True, "merge.after_workflows: ci.yml can be started after a merge")
        for how, text in (
            (
                "block",
                "on:\n  workflow_dispatch:\n    inputs:\n      tag:\n"
                "        required: true\n        type: string\n",
            ),
            ("inline", "on:\n  workflow_dispatch:\n    inputs:\n      tag: {required: true}\n"),
            (
                "quoted",
                "on:\n  workflow_dispatch:\n    inputs:\n      tag:\n        required: 'True'\n",
            ),
        ):
            (self.root / ".github/workflows/ci.yml").write_text(text)
            findings = scaffold.doctor(self.root)
            self.assertNotIn(started, findings, how)
            [found] = [m for ok, m in findings if not ok and "requires the input" in m]
            self.assertIn("ci.yml requires the input `tag` without a default", found, how)
        for how, text in (
            (
                "optional",
                "on:\n  workflow_dispatch:\n    inputs:\n      tag:\n        required: false\n",
            ),
            (
                "default",
                "on:\n  workflow_dispatch:\n    inputs:\n      tag:\n"
                "        required: true\n        default: x\n",
            ),
            (
                "inline default",
                "on:\n  workflow_dispatch:\n    inputs:\n      tag: {required: true, default: x}\n",
            ),
            ("no inputs", "on:\n  workflow_dispatch:\n"),
            ("list", "on: [push, workflow_dispatch]\n"),
            (
                "workflow_call only",
                "on:\n  workflow_call:\n    inputs:\n      tag:\n"
                "        required: true\n  workflow_dispatch:\n",
            ),
            (
                "input after the trigger",
                "on:\n  workflow_dispatch:\n  workflow_call:\n"
                "    inputs:\n      tag:\n        required: true\n",
            ),
        ):
            (self.root / ".github/workflows/ci.yml").write_text(text)
            findings = scaffold.doctor(self.root)
            self.assertIn(started, findings, how)

    def after_merge_findings(self, text, branch="main"):
        """What doctor says about ci.yml with `text`, in merge.after_workflows, about a
        merge also starting it."""
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true", "--force"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["merge"]["after_workflows"] = ["ci.yml"]
        path.write_text(json.dumps(cfg))
        (self.root / ".github/workflows/ci.yml").write_text(text)
        with mock.patch.object(scaffold, "default_branch_of", return_value=branch):
            findings = scaffold.doctor(self.root)
        return [m for ok, m in findings if not ok and "a merge also starts" in m]

    def test_doctor_warns_of_an_after_merge_workflow_that_a_push_also_starts(self):
        dispatch = "  workflow_dispatch:\n"
        for how, text in (
            ("no branch filter", f"on:\n  push:\n{dispatch}"),
            ("no branch filter", "on: push\n"),
            ("no branch filter", "on: [push, workflow_dispatch]\n"),
            ("no branch filter", "on:\n  - push\n  - workflow_dispatch\n"),
            ("no branch filter", "'on':\n    push:\n        paths: ['src/**']\n"),
            ("'branches' include main", "on:\n  push:\n    branches: [main]\n"),
            ("'branches' include main", "on:\n  push:\n    branches:\n      - 'ma*'\n"),
            ("'branches' include main", "on:\n  push:\n    branches:\n    - main\n"),
            ("'branches' include main", "on:\n  push:\n    branches: ['**', '!dev']\n"),
            ("'branches' include main", "on: {push: {branches: [main]}, pull_request: {}}\n"),
            ("'branches' include main", "on:\n  push: {branches: [main]}\n"),
            ("no branch filter", "on: {push: {}, workflow_dispatch: {}}\n"),
            ("no branch filter", "on:\n- push\n- workflow_dispatch\n"),
            ("'branches' include main", "on:\n  push:\n    'branches': [main]\n"),
            ("no branch filter", "on:\n  push: null\n"),
            (
                "'branches-ignore' leaves main out",
                "on:\n  push:\n    branches-ignore: ['nexkit/**', 'design/**']\n",
            ),
        ):
            [found] = self.after_merge_findings(text)
            self.assertIn(how, found)
            self.assertIn("'push' trigger", found)
            self.assertIn("leaves main out", found)

    def test_doctor_says_nothing_of_an_after_merge_workflow_a_merge_does_not_start(self):
        for text in (
            "on:\n  workflow_dispatch:\n  pull_request:\n    branches: [main]\n",
            "on: workflow_dispatch\n",
            "on:\n  push:\n    branches: [develop, 'release/*']\n",
            "on:\n  push:\n    branches: ['**', '!main']\n",
            "on:\n  push:\n    branches-ignore: [main]\n",
            "on:\n  push:\n    branches-ignore:\n      - 'ma*'\n",
            "on:\n  push:\n    tags: ['v*']\n",
            "on: {pull_request: {}, workflow_dispatch: {}}\n",
            "on: {push: {branches-ignore: [main]}}\n",
            "on: { pull_request: { branches: [push] } }\n",
            "on:\n  push: *filters\n",
            "on:\n  push:\n    'branches': [develop]\n",
            # A comment is no trigger.
            "on:\n  # push:\n  workflow_dispatch:\n",
        ):
            self.assertEqual(self.after_merge_findings(text), [], text)

    def test_the_default_branch_decides_whether_a_merge_starts_it(self):
        text = "on:\n  push:\n    branches: [main]\n"
        self.assertEqual(self.after_merge_findings(text, "trunk"), [])

    def test_a_branch_filter_reads_as_github_reads_it(self):
        for pattern, branch, found in (
            ("main", "main", True),
            ("main", "maintenance", False),
            ("re*", "release", True),
            ("re*", "release/1", False),
            ("re**", "release/1", True),
            ("v[12]", "v2", True),
            ("v[12]", "v3", False),
            ("a.b", "axb", False),
            ("[", "main", False),
        ):
            self.assertEqual(branch_matches(pattern, branch), found, pattern)

    def doctor_online(self, answers):
        """`doctor` with `gh` answering as `answers` says, by part of an argument."""

        def fake_gh(*args):
            if args[:2] == ("auth", "status"):
                return "Logged in"
            for key, value in answers.items():
                if any(key in arg for arg in args):
                    return value
            return None

        with (
            mock.patch.object(scaffold, "repository_of", return_value="acme/app"),
            mock.patch.object(scaffold, "_gh", side_effect=fake_gh),
        ):
            return scaffold.doctor(self.root)

    def label_findings(self, autopilot, answers):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true", "--force"])
        path = self.root / ".nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["autopilot"] = autopilot
        path.write_text(json.dumps(raw))
        return [
            (ok, message) for ok, message in self.doctor_online(answers) if "autopilot." in message
        ]

    def test_doctor_warns_of_a_label_that_the_repository_lacks(self):
        settings = {"labels": {"run last": {"wave": 1}}, "priority": ["bug", "nexkit:ci"]}
        found = self.label_findings(settings, {"labels/bug": "bug\n"})
        self.assertEqual(
            found,
            [
                (True, "autopilot.priority: acme/app has the label `bug`"),
                (
                    False,
                    "autopilot.labels names `run last`, which acme/app does not have, so no "
                    "issue can carry it: run 'gh label create 'run last' --repo acme/app'",
                ),
            ],
        )

    def test_doctor_warns_of_a_label_that_differs_in_case_since_nexkit_compares_it_exactly(self):
        [(ok, found)] = self.label_findings(
            {"labels": {"last": {"wave": 1}}}, {"labels/last": "Last\n"}
        )
        self.assertFalse(ok)
        self.assertIn("spells the label `Last`", found)

    def test_doctor_says_nothing_of_the_removed_label_to_run_last(self):
        found = self.label_findings(
            {"last_in_milestone_label": None, "labels": {"last": {"wave": 1}}},
            {"labels/last": "last\n"},
        )
        self.assertEqual(found, [(True, "autopilot.labels: acme/app has the label `last`")])

    def test_doctor_asks_about_no_label_without_the_setting(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        findings = self.doctor_online({})
        self.assertFalse(any("label" in m for _, m in findings))

    def init_with_label(self, label, answers):
        calls = []

        def fake_gh(*args):
            calls.append(args)
            for key, value in answers.items():
                if any(key in arg for arg in args):
                    return value
            return None

        output = io.StringIO()
        with (
            mock.patch.object(scaffold, "repository_of", return_value="acme/app"),
            mock.patch.object(scaffold, "_gh", side_effect=fake_gh),
            contextlib.redirect_stdout(output),
        ):
            flags = ["--last-in-milestone-label", label, "--app-slug", APP["slug"], "--force"]
            with mock.patch.object(scaffold, "_refuse_without_secrets"):
                code = cli.main(["init", "--repo", str(self.root), "--check", "t=true", *flags])
        self.assertEqual(code, 0)
        raw = json.loads((self.root / ".nexkit/config.json").read_text())
        self.assertEqual(raw["autopilot"]["labels"], {label: {"wave": 1}})
        return calls, output.getvalue()

    def test_init_creates_the_label_to_run_last_when_it_is_missing(self):
        calls, output = self.init_with_label("run last", {"create": "ok"})
        self.assertIn(("label", "create", "run last", "--repo", "acme/app"), calls)
        self.assertIn("Created the label `run last` on acme/app.", output)

    def test_init_keeps_a_label_to_run_last_that_exists(self):
        calls, output = self.init_with_label("last", {"labels/last": "last\n"})
        self.assertFalse(any(args[:3] == ("label", "create", "last") for args in calls))
        self.assertNotIn("the label `last`", output)

    def test_init_creates_the_labels_of_nexkits_own_issues(self):
        calls, output = self.init_with_label("last", {"labels/last": "last\n", "create": "ok"})
        created = [args[2] for args in calls if args[:2] == ("label", "create")]
        self.assertEqual(created, ["nexkit:ci", "nexkit:dependabot", "nexkit:flaky"])
        self.assertIn(
            "Created the labels `nexkit:ci`, `nexkit:dependabot`, `nexkit:flaky` on acme/app.",
            output,
        )

    def test_init_says_how_to_create_a_label_it_could_not(self):
        _, output = self.init_with_label("last", {})
        self.assertIn("Could not create the label `last`", output)
        self.assertIn("gh label create last --repo acme/app", output)

    def test_init_says_how_to_create_the_label_without_a_github_remote(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "t=true", "--force"])
        line = scaffold.ensure_label(self.root, "last")
        self.assertIn("gh label create last", line)

    def test_concurrency_group_is_on_the_job(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".github/workflows/nexkit.yml"
        text = path.read_text()
        group = (
            "concurrency:\n      group: nexkit-${{ (github.event_name == 'milestone' || "
            "(github.event_name == 'issues' && github.event.action != 'closed')) && "
            "'autopilot' || (github.event_name == 'pull_request_review' && "
            "github.event.review.state == 'approved') && format('approved-{0}', "
            "github.event.pull_request.number) || (github.event_name == 'issue_comment' && "
            "github.event.action == 'edited') && format('criteria-{0}', "
            "github.event.issue.number) || (github.event_name == 'pull_request_target') && "
            "format('pushed-{0}', github.event.pull_request.number) || "
            "needs.item.outputs.item || github.event_name }}\n"
        )
        self.assertIn("\n    " + group, text.split("\n  nexkit:\n", 1)[1])
        self.assertNotRegex(text, r"(?m)^concurrency:|cancel-in-progress")
        ok = (True, "Commands on an issue and rounds on its pull request run one at a time")
        self.assertIn(ok, scaffold.doctor(self.root))
        # A workflow from NexKit 1.7 or earlier sets it for the whole workflow.
        path.write_text(text.replace("    " + group, "").replace("jobs:", "concurrency: x\njobs:"))
        self.assertNotIn(ok, scaffold.doctor(self.root))

    def test_doctor_reports_a_workflow_without_the_item_job(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".github/workflows/nexkit.yml"
        text = path.read_text()
        self.assertIn("\n  item:\n", text)
        old = (
            "Commands on an issue and rounds on its pull request may run at once: "
            ".github/workflows/nexkit.yml has no 'item' job for the concurrency group; add it "
            "as 'nexkit init' writes it (see docs/troubleshooting.md)"
        )
        self.assertNotIn((False, old), scaffold.doctor(self.root))
        # Workflows that 6.3 and earlier releases wrote: two groups, one for the issue and one for
        # its pull request.
        before = re.sub(r"(?s)\n  item:\n.*?\n  nexkit:\n    needs: item\n", "\n  nexkit:\n", text)
        before = before.replace("needs.item.outputs.item", "github.event.issue.number")
        path.write_text(before)
        self.assertIn((False, old), scaffold.doctor(self.root))
        # The group of the old workflow, with the job left in.
        path.write_text(text.replace("needs.item.outputs.item", "github.event.issue.number"))
        self.assertIn((False, old), scaffold.doctor(self.root))

    def test_doctor_reports_an_item_job_at_another_release(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(
                ["init", "--repo", str(self.root), "--check", "test=true", "--kit-ref", "v7.3.0"]
            )
        path = self.root / ".github/workflows/nexkit.yml"
        self.assertFalse(any("'item' job" in m for _, m in scaffold.doctor(self.root)))
        text = path.read_text()
        self.assertIn("      - id: item\n        uses: phuongnse/nexkit/item@v7.3.0\n", text)
        path.write_text(text.replace("/item@v7.3.0", "/item@v7.2.0"))
        problem = (
            False,
            ".github/workflows/nexkit.yml calls the pipeline at v7.3.0, but its 'item' job uses "
            "the item action at v7.2.0, so it runs another release's code; use the same tag",
        )
        self.assertIn(problem, scaffold.doctor(self.root))

    def test_doctor_reports_an_item_job_without_the_item_action(self):
        """Such as the job of a release whose `item` job checked NexKit out and ran it."""
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(
                ["init", "--repo", str(self.root), "--check", "test=true", "--kit-ref", "v7.3.0"]
            )
        path = self.root / ".github/workflows/nexkit.yml"
        text = path.read_text()
        path.write_text(
            text.replace(
                "      - id: item\n        uses: phuongnse/nexkit/item@v7.3.0\n",
                "      - id: item\n        run: python3 kit/cli/nexkit item\n",
            )
        )
        self.assertEqual(
            [
                ".github/workflows/nexkit.yml calls the pipeline at v7.3.0, but its 'item' job "
                "does not use NexKit's item action; make 'uses: phuongnse/nexkit/item@v7.3.0' "
                "its only step, as 'nexkit init' writes it"
            ],
            [m for ok, m in scaffold.doctor(self.root) if not ok and "'item' job" in m],
        )

    def test_doctor_checks_the_permissions_the_pipeline_needs(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".github/workflows/nexkit.yml"
        text = path.read_text()
        ok = (True, "The workflow gives the pipeline the permissions its jobs need")
        self.assertIn(ok, scaffold.doctor(self.root))
        # A workflow from NexKit 4.3.0 or earlier does not give `checks: read`.
        path.write_text(text.replace("  checks: read\n", ""))
        problem = (
            False,
            ".github/workflows/nexkit.yml does not give the pipeline checks: read, so GitHub "
            "starts none of its runs; add it under 'permissions:' as 'nexkit init' writes it",
        )
        self.assertIn(problem, scaffold.doctor(self.root))
        # Permissions on the job, or all of them, do as well.
        job = "    permissions: write-all\n    uses:"
        path.write_text(text.replace("  checks: read\n", "").replace("    uses:", job))
        self.assertIn(ok, scaffold.doctor(self.root))
        # Reading is all it needs: NexKit writes as its App.
        path.write_text(text.replace("permissions:\n", "permissions: read-all\nunused:\n"))
        self.assertIn(ok, scaffold.doctor(self.root))

    def test_the_permissions_granted_are_those_of_the_job_that_calls_the_pipeline(self):
        text = scaffold.workflow_text("acme/kit", "v1.0.0")
        item = jobs_of(text)["item"]
        self.assertEqual(
            permissions_of(item), {"contents": "read", "issues": "read", "pull-requests": "read"}
        )
        # The `item` job has a block of its own, and the workflow's gives more.
        self.assertEqual(scaffold.granted(text)["checks"], "read")
        self.assertEqual(scaffold.granted(text)["actions"], "read")
        self.assertNotEqual(scaffold.granted(text), permissions_of(item))
        # The job that calls the pipeline has a block of its own too.
        called = text.replace("    uses:", "    permissions:\n      contents: write\n    uses:")
        self.assertEqual(scaffold.granted(called), {"contents": "write"})

    def test_doctor_checks_the_trigger_for_parent_issues(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["close_parent_issues"] = True
        path.write_text(json.dumps(cfg))
        ok = (True, "Closed issues start NexKit, for close_parent_issues")
        self.assertIn(ok, scaffold.doctor(self.root))
        workflow = self.root / ".github/workflows/nexkit.yml"
        text = workflow.read_text()
        workflow.write_text(text.replace("types: [closed, opened,", "types: [opened,"))
        findings = scaffold.doctor(self.root)
        self.assertNotIn(ok, findings)
        self.assertTrue(any("does not listen to 'issues: closed'" in m for _, m in findings))
        cfg["close_parent_issues"] = False
        path.write_text(json.dumps(cfg))
        self.assertFalse(any("issues: closed" in m for _, m in scaffold.doctor(self.root)))

    def test_doctor_checks_that_an_approval_reaches_nexkit_with_merge_auto(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["merge"] = {"auto": True}
        path.write_text(json.dumps(cfg))
        ok = (True, "An approval merges a pull request whose merge GitHub refused")
        self.assertIn(ok, scaffold.doctor(self.root))
        # The condition that 6.1 and earlier releases wrote lets only *Request changes* through.
        workflow = self.root / ".github/workflows/nexkit.yml"
        text = workflow.read_text()
        old = "github.event.review.state == 'changes_requested' &&"
        new = (
            'contains(fromJSON(\'["changes_requested","approved"]\'), github.event.review.state) &&'
        )
        self.assertIn(new, text)
        workflow.write_text(text.replace(new, old))
        findings = scaffold.doctor(self.root)
        self.assertNotIn(ok, findings)
        self.assertTrue(any("does not let an approval through" in m for k, m in findings if not k))
        # Approvals in the pull request's own group would replace a command that waits.
        workflow.write_text(text.replace("format('approved-{0}', ", "format('{0}', "))
        findings = scaffold.doctor(self.root)
        self.assertTrue(any("a group of its own" in m for k, m in findings if not k))
        cfg["merge"] = {"auto": False}
        path.write_text(json.dumps(cfg))
        self.assertFalse(any("approval" in m for _, m in scaffold.doctor(self.root)))

    def test_doctor_checks_that_an_edit_of_the_plan_reaches_nexkit_with_merge_auto(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["merge"] = {"auto": True}
        path.write_text(json.dumps(cfg))
        ok = (True, "A writer's tick of the criteria the review could not verify can merge")
        self.assertIn(ok, scaffold.doctor(self.root))
        workflow = self.root / ".github/workflows/nexkit.yml"
        text = workflow.read_text()
        # A workflow from before the edit run listens to new comments only.
        self.assertIn("types: [created, edited]", text)
        workflow.write_text(text.replace("types: [created, edited]", "types: [created]"))
        findings = scaffold.doctor(self.root)
        self.assertNotIn(ok, findings)
        self.assertTrue(
            any("does not pass an edit of a comment" in m for k, m in findings if not k)
        )
        # Without the group, the edit would replace a command that waits on the issue.
        workflow.write_text(text.replace("format('criteria-{0}', ", "format('{0}', "))
        findings = scaffold.doctor(self.root)
        self.assertNotIn(ok, findings)
        self.assertTrue(any("an edit of a plan comment a group" in m for k, m in findings if not k))
        cfg["merge"] = {"auto": False}
        path.write_text(json.dumps(cfg))
        self.assertFalse(any("edit of a" in m for _, m in scaffold.doctor(self.root)))

    def test_doctor_checks_the_schedule_that_resumes_paused_runs(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        ok = (
            True,
            "A schedule starts runs paused at the agent's usage limit and runs again after a "
            "transient error",
        )
        self.assertIn(ok, scaffold.doctor(self.root))
        workflow = self.root / ".github/workflows/nexkit.yml"
        text = workflow.read_text()
        workflow.write_text(re.sub(r"  schedule:\n.*\n", "", text))
        findings = scaffold.doctor(self.root)
        self.assertTrue(any("has no 'schedule' trigger" in m for ok, m in findings if not ok))
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["usage_limit"] = {"resume": False}
        path.write_text(json.dumps(cfg))
        [missing] = [m for ok, m in scaffold.doctor(self.root) if "schedule" in m]
        self.assertIn("so runs again after a transient error may never start", missing)
        self.assertIn("or set retry.wait_minutes to [0]", missing)
        # Runs again at once need no schedule.
        cfg["retry"] = {"wait_minutes": [0]}
        path.write_text(json.dumps(cfg))
        self.assertFalse(any("schedule" in m for _, m in scaffold.doctor(self.root)))

    def test_doctor_checks_the_triggers_and_group_of_autopilot(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["autopilot"] = {"enabled": True}
        path.write_text(json.dumps(cfg))
        ok = (True, "Issue and milestone events start autopilot sweeps")
        self.assertIn(ok, scaffold.doctor(self.root))
        workflow = self.root / ".github/workflows/nexkit.yml"
        text = workflow.read_text()
        workflow.write_text(text.replace(", milestoned,", ","))
        findings = scaffold.doctor(self.root)
        self.assertTrue(any("does not listen to 'milestoned'" in m for ok, m in findings if not ok))
        # Label events count only for `priority` and `labels` of the repository's own.
        old = text.replace(", labeled, unlabeled]", "]")
        workflow.write_text(old)
        self.assertIn(ok, scaffold.doctor(self.root))
        cfg["autopilot"] = {"enabled": True, "labels": {"on-hold": {"hold": True}}}
        path.write_text(json.dumps(cfg))
        findings = scaffold.doctor(self.root)
        self.assertTrue(
            any("'labeled', 'unlabeled'" in m for ok, m in findings if not ok), findings
        )
        cfg["autopilot"] = {"enabled": True}
        path.write_text(json.dumps(cfg))
        workflow.write_text(re.sub(r"  milestone:\n.*\n", "", text))
        findings = scaffold.doctor(self.root)
        self.assertTrue(any("'milestone: closed'" in m for ok, m in findings if not ok))
        # With null, milestones change nothing: only issues opening and closing count.
        cfg["autopilot"] = {"enabled": True, "scope": None}
        path.write_text(json.dumps(cfg))
        no_milestones = re.sub(r"  milestone:\n.*\n", "", text).replace(", milestoned,", ",")
        workflow.write_text(no_milestones)
        self.assertIn(ok, scaffold.doctor(self.root))
        for needed in ("opened", "reopened", "closed"):
            workflow.write_text(re.sub(rf"\b{needed}, |, {needed}\b", "", no_milestones, count=1))
            findings = scaffold.doctor(self.root)
            failed = [m for ok, m in findings if not ok and "autopilot" in m]
            self.assertEqual(len(failed), 1, needed)
            self.assertIn(f"does not listen to '{needed}'", failed[0])
        workflow.write_text(re.sub(r"  schedule:\n.*\n", "", no_milestones))
        findings = scaffold.doctor(self.root)
        self.assertTrue(any("does not listen to 'schedule'" in m for ok, m in findings if not ok))
        # A workflow from before autopilot: issue events join the issue's group.
        workflow.write_text(text.replace("&& 'autopilot' ", ""))
        findings = scaffold.doctor(self.root)
        self.assertTrue(any("the group 'autopilot'" in m for ok, m in findings if not ok))
        cfg["autopilot"] = {"enabled": False}
        path.write_text(json.dumps(cfg))
        self.assertFalse(any("autopilot" in m for _, m in scaffold.doctor(self.root)))

    def test_doctor_checks_that_runs_of_the_workflows_after_a_merge_start_sweeps(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["merge"]["after_workflows"] = ["ci.yml", "e2e.yml"]
        path.write_text(json.dumps(cfg))
        workflows = self.root / ".github/workflows"
        ci = 'name: "CI tests" # the checks\non: [workflow_dispatch]\n'
        (workflows / "ci.yml").write_text(ci)
        (workflows / "e2e.yml").write_text("on: [workflow_dispatch]\n")
        workflow = workflows / "nexkit.yml"
        text = workflow.read_text()
        # Without autopilot, no sweep acts on those runs.
        self.assertFalse(any("workflow_run" in m for _, m in scaffold.doctor(self.root)))
        cfg["autopilot"] = {"enabled": True}
        path.write_text(json.dumps(cfg))
        # The workflow `nexkit init` writes shows the trigger in a comment only.
        failed = [m for ok, m in scaffold.doctor(self.root) if not ok and "workflow_run" in m]
        self.assertEqual(len(failed), 1)
        self.assertIn("does not name 'CI tests', '.github/workflows/e2e.yml'", failed[0])
        self.assertIn("the end of the next NexKit run or the hourly schedule", failed[0])
        listened = text.replace(
            "  workflow_dispatch:\n",
            "  workflow_run:\n    workflows: [CI tests, .github/workflows/e2e.yml]\n"
            "    types: [completed]\n    branches: [main]\n  workflow_dispatch:\n",
            1,
        )
        workflow.write_text(listened)
        ok = (True, "Finished runs of merge.after_workflows on the default branch start sweeps")
        self.assertIn(ok, scaffold.doctor(self.root))
        workflow.write_text(listened.replace("[completed]", "[requested]"))
        failed = [m for ok, m in scaffold.doctor(self.root) if not ok and "workflow_run" in m]
        self.assertIn("does not listen to 'completed'", failed[0])
        # A workflow from before: the job lets no workflow_run event through.
        workflow.write_text(listened.replace(',"workflow_run"]', "]"))
        failed = [m for ok, m in scaffold.doctor(self.root) if not ok and "workflow_run" in m]
        self.assertIn("does not let 'workflow_run' events through its 'if'", failed[0])

    def test_init_offers_the_trigger_and_the_job_for_workflows_after_a_merge(self):
        workflows = self.root / ".github/workflows"
        workflows.mkdir(parents=True)
        ci = "name: CI tests\non: [push, workflow_dispatch]\njobs:\n  test:\n    runs-on: x\n"
        (workflows / "ci.yml").write_text(ci)
        out = io.StringIO()
        args = ["init", "--repo", str(self.root), "--check", "test=true"]
        with contextlib.redirect_stdout(out):
            cli.main([*args, "--after-workflow", "ci.yml"])
        cfg = json.loads((self.root / ".nexkit/config.json").read_text())
        self.assertEqual(cfg["merge"]["after_workflows"], ["ci.yml"])
        workflow = (workflows / "nexkit.yml").read_text()
        self.assertIn('workflows: ["CI tests"]', scaffold.trigger(workflow, "workflow_run"))
        # A finished run sends `workflow_run`, also one that NexKit's App started.
        self.assertNotIn("nexkit-sweep", out.getvalue())
        cfg["autopilot"] = {"enabled": True}
        (self.root / ".nexkit/config.json").write_text(json.dumps(cfg))
        self.assertIn(
            (True, "Finished runs of merge.after_workflows on the default branch start sweeps"),
            scaffold.doctor(self.root),
        )

    def test_init_and_doctor_with_workflows_that_autopilot_only_watches(self):
        workflows = self.root / ".github/workflows"
        workflows.mkdir(parents=True)
        nightly = (
            "name: Nightly\non:\n  schedule:\n    - cron: '0 3 * * *'\njobs:\n"
            "  test:\n    runs-on: x\n"
        )
        (workflows / "nightly.yml").write_text(nightly)
        (workflows / "codeql.yml").write_text("on: [workflow_call]\njobs: {}\n")
        out = io.StringIO()
        args = ["init", "--repo", str(self.root), "--check", "test=true"]
        with contextlib.redirect_stdout(out):
            cli.main([*args, "--watch-workflow", "nightly.yml", "--watch-workflow", "codeql.yml"])
        cfg = json.loads((self.root / ".nexkit/config.json").read_text())
        self.assertEqual(cfg["autopilot"], {"watch_workflows": ["nightly.yml", "codeql.yml"]})
        self.assertNotIn("after_workflows", cfg["merge"])
        workflow = (workflows / "nexkit.yml").read_text()
        found = scaffold.trigger(workflow, "workflow_run")
        self.assertIn('workflows: ["Nightly", ".github/workflows/codeql.yml"]', found)
        # NexKit starts none of them, so they need no job that starts a sweep.
        self.assertNotIn("add this job", out.getvalue())
        cfg["autopilot"]["enabled"] = True
        (self.root / ".nexkit/config.json").write_text(json.dumps(cfg))
        findings = scaffold.doctor(self.root)
        self.assertIn(
            (True, "autopilot.watch_workflows: autopilot watches the runs of nightly.yml"), findings
        )
        self.assertIn(
            (
                False,
                "autopilot.watch_workflows: codeql.yml has no schedule, push or "
                "workflow_dispatch trigger, so nothing runs it on the default branch for "
                "autopilot to watch",
            ),
            findings,
        )
        self.assertIn(
            (
                True,
                "Finished runs of autopilot.watch_workflows on the default branch start sweeps",
            ),
            findings,
        )
        self.assertFalse(any("sweep when" in m or "started after" in m for _, m in findings))
        # Listed in merge.after_workflows too, both name the trigger.
        cfg["merge"]["after_workflows"] = ["ci.yml"]
        (workflows / "ci.yml").write_text("name: CI\non: [workflow_dispatch]\n")
        (self.root / ".nexkit/config.json").write_text(json.dumps(cfg))
        failed = [m for ok, m in scaffold.doctor(self.root) if not ok and "workflow_run" in m]
        self.assertIn(
            "does not name 'CI' of merge.after_workflows and autopilot.watch_workflows", failed[0]
        )
        (workflows / "codeql.yml").unlink()
        self.assertIn(
            (False, "autopilot.watch_workflows: .github/workflows/codeql.yml does not exist"),
            scaffold.doctor(self.root),
        )

    def test_init_listens_to_pushes_to_the_default_branch(self):
        git(self.root, "init", "-q", "-b", "trunk")
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        workflow = (self.root / ".github/workflows/nexkit.yml").read_text()
        self.assertIn("branches: [trunk]", scaffold.trigger(workflow, "push"))
        pushed = scaffold.trigger(workflow, "pull_request_target")
        self.assertIn("types: [synchronize]", pushed)
        self.assertIn("branches: [trunk]", pushed)
        self.assertEqual(scaffold.default_branch_of(self.root / ".nexkit"), "trunk")

    def test_doctor_checks_the_push_trigger_for_conflicts(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["conflicts"] = {"auto_resolve": True}
        path.write_text(json.dumps(cfg))
        ok = (True, "Pushes to the default branch start the conflict check")
        self.assertIn(ok, scaffold.doctor(self.root))
        workflow = self.root / ".github/workflows/nexkit.yml"
        workflow.write_text(re.sub(r"  push:\n.*\n", "", workflow.read_text()))
        findings = scaffold.doctor(self.root)
        self.assertTrue(any("has no 'push' trigger" in m for ok, m in findings if not ok))

    def test_doctor_checks_the_trigger_and_group_of_a_push_to_a_pull_requests_branch(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        ok = (True, "Pushes to pull request branches stop the round of the old head")
        self.assertIn(ok, scaffold.doctor(self.root))
        path = self.root / ".github/workflows/nexkit.yml"
        text = path.read_text()
        without_trigger = re.sub(r"  pull_request_target:\n(?:    .*\n)+", "", text)
        self.assertNotIn("pull_request_target:", without_trigger)
        path.write_text(without_trigger)
        findings = scaffold.doctor(self.root)
        self.assertNotIn(ok, findings)
        self.assertTrue(
            any(
                "no 'pull_request_target' trigger" in m and "leaves the old round running" in m
                for passed, m in findings
                if not passed
            )
        )
        # Only a trigger that passes another action does not count.
        path.write_text(text.replace("types: [synchronize]", "types: [opened]"))
        self.assertNotIn(ok, scaffold.doctor(self.root))
        group = "format('pushed-{0}', github.event.pull_request.number)"
        path.write_text(text.replace(group, "''"))
        findings = scaffold.doctor(self.root)
        self.assertNotIn(ok, findings)
        self.assertTrue(
            any(
                "does not give a push to a pull request's branch a group of its own" in m
                for passed, m in findings
                if not passed
            )
        )

    def test_doctor_checks_that_the_refs_match(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(
                ["init", "--repo", str(self.root), "--check", "test=true", "--kit-ref", "v3.0.0"]
            )
        path = self.root / ".github/workflows/nexkit.yml"
        self.assertFalse(any("nexkit_ref" in m for _, m in scaffold.doctor(self.root)))
        # Only `uses:` was upgraded: the jobs would still check out 3.0.0's code.
        text = path.read_text()
        path.write_text(text.replace("pipeline.yml@v3.0.0", "pipeline.yml@v3.1.0"))
        problem = (
            False,
            ".github/workflows/nexkit.yml calls the pipeline at v3.1.0, but nexkit_ref is "
            "v3.0.0; set them to the same tag",
        )
        self.assertIn(problem, scaffold.doctor(self.root))
        path.write_text(text.replace("      nexkit_ref: v3.0.0\n", ""))
        self.assertTrue(
            any("nexkit_ref is not set" in m for ok, m in scaffold.doctor(self.root) if not ok)
        )

    def test_doctor_mentions_a_newer_release(self):
        latest = {"tag": "v3.1.0"}

        def fake_gh(*args):
            if args[:2] == ("auth", "status"):
                return "Logged in"
            if args[:2] == ("api", "repos/phuongnse/nexkit/releases/latest"):
                return latest["tag"] + "\n"
            return None

        def doctor(ref):
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["init", "--repo", str(self.root), "--force", "--kit-ref", ref])
            with (
                mock.patch.object(scaffold, "repository_of", return_value="acme/app"),
                mock.patch.object(scaffold, "_gh", side_effect=fake_gh),
            ):
                return [(ok, m) for ok, m in scaffold.doctor(self.root) if "is available" in m]

        # Staying on an older release is a choice: a ✓ that does not fail doctor.
        newer = (
            True,
            "NexKit v3.1.0 is available; this repository uses v3.0.0. To upgrade, see "
            "https://github.com/phuongnse/nexkit/releases/tag/v3.1.0",
        )
        self.assertEqual(doctor("v3.0.0"), [newer])
        self.assertEqual(doctor("v3.1.0"), [])
        self.assertEqual(doctor("main"), [])
        latest["tag"] = "v2.9.0"
        self.assertEqual(doctor("v3.0.0"), [])

    def test_doctor_with_github(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        cfg = json.loads(path.read_text())
        cfg["notify"] = ["owner", "reader"]
        path.write_text(json.dumps(cfg))
        answers = {
            ".default_branch": "main\n",
            "owner/permission": "admin\n",
            "reader/permission": "read\n",
        }

        def fake_gh(*args):
            if args[:2] == ("auth", "status"):
                return "Logged in"
            for key, value in answers.items():
                if any(key in arg for arg in args):
                    return value
            return None

        with (
            mock.patch.object(scaffold, "repository_of", return_value="acme/app"),
            mock.patch.object(scaffold, "_gh", side_effect=fake_gh),
        ):
            findings = scaffold.doctor(self.root)
            self.assertIn(
                (
                    False,
                    "Set a secret for the `claude` agent: run "
                    "'gh secret set CLAUDE_CODE_OAUTH_TOKEN --repo acme/app' with the token "
                    "from 'claude setup-token'",
                ),
                findings,
            )
            self.assertIn((True, "notify: @owner has write access"), findings)
            self.assertTrue(any("@reader has no write access" in m for ok, m in findings))
            self.assertFalse(any("does not list the default branch" in m for _, m in findings))
            answers[".default_branch"] = "trunk\n"
            findings = scaffold.doctor(self.root)
            self.assertTrue(any("does not list the default branch trunk" in m for _, m in findings))
            cfg["notify"] = []
            path.write_text(json.dumps(cfg))
            scaffold.doctor(self.root)  # no notify: the rest of the checks still run

    def test_doctor_checks_that_the_workflow_passes_each_agent_secret(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        self.assertFalse(
            any("does not pass it" in m for _, m in scaffold.doctor(self.root)), "init passes all"
        )
        workflow = self.root / ".github/workflows/nexkit.yml"
        inherit = workflow.read_text()
        text = inherit.replace(
            "    secrets: inherit\n",
            "    secrets:\n      NEXKIT_APP_ID: ${{ secrets.NEXKIT_APP_ID }}\n",
        )
        workflow.write_text(text + "# ${{ secrets.ANTHROPIC_API_KEY }} in a comment\n")
        self.assertIn(
            (
                False,
                "The `claude` agent needs CLAUDE_CODE_OAUTH_TOKEN, but "
                ".github/workflows/nexkit.yml does not pass it to the pipeline; add it under "
                "'secrets:' as 'nexkit init' writes it",
            ),
            scaffold.doctor(self.root),
        )
        config = self.root / ".nexkit/config.json"
        team = {"runtime": "claude-code", "provider": "anthropic", "api_key_secret": "TEAM_KEY"}
        raw = {**json.loads(config.read_text()), "agents": {"team": team}}
        config.write_text(json.dumps({**raw, "agent": "team", "model": "sonnet"}))
        passed = "    secrets:\n      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}\n"
        workflow.write_text(inherit.replace("    secrets: inherit\n", passed))
        self.assertIn(
            (
                False,
                "The `team` agent needs TEAM_KEY, but .github/workflows/nexkit.yml does not "
                "pass it to the pipeline; write 'secrets: inherit' as 'nexkit init' writes it",
            ),
            scaffold.doctor(self.root),
        )
        workflow.write_text(inherit)
        self.assertFalse(any("does not pass it" in m for _, m in scaffold.doctor(self.root)))

    def test_doctor_checks_the_workflows_autopilot_trusts(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["autopilot"] = {"trusted_workflows": ["audit.yml"]}
        path.write_text(json.dumps(raw))
        problem = (
            False,
            "autopilot.trusted_workflows: .github/workflows/audit.yml does not exist",
        )
        self.assertIn(problem, scaffold.doctor(self.root))
        (self.root / ".github/workflows/audit.yml").write_text("on: push\n")
        ok = (True, "autopilot.trusted_workflows: autopilot takes the issues audit.yml opens")
        self.assertIn(ok, scaffold.doctor(self.root))

    def test_doctor_says_whether_a_workflow_saves_the_caches(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        raw = json.loads(path.read_text())

        def found():
            return [(ok, m) for ok, m in scaffold.doctor(self.root) if "saves the caches" in m]

        self.assertEqual(found(), [])  # no `cache`, nothing to save
        entry = {"name": "npm", "paths": ["~/.npm"], "key_files": ["package-lock.json"]}
        path.write_text(json.dumps({**raw, "cache": [entry]}))
        [(ok, message)] = [(ok, m) for ok, m in scaffold.doctor(self.root) if "cache is set" in m]
        self.assertFalse(ok)
        self.assertIn("no workflow saves the caches, so runs start cold", message)
        ci = self.root / ".github/workflows/ci.yml"
        ci.write_text("# - uses: phuongnse/nexkit/cache@v1\non: push\n")
        self.assertFalse(any(ok for ok, _ in found()), "a comment saves nothing")
        ci.write_text("key: nexkit-${{ runner.os }}-npm-${{ hashFiles('x') }}\n")
        [(ok, message)] = found()
        self.assertTrue(ok)
        self.assertIn("in step with `cache` by hand", message)
        ci.write_text("jobs:\n  t:\n    steps:\n      - uses: phuongnse/nexkit/cache@v1.2.3\n")
        self.assertEqual(
            found(), [(True, "A workflow saves the caches with NexKit's cache action")]
        )

    def test_doctor_refuses_a_configuration_without_the_app(self):
        self.github_app.return_value = (None, [])
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        [message] = [m for ok, m in scaffold.doctor(self.root) if "github_app" in m and not ok]
        self.assertIn("github_app is not set: NexKit acts on GitHub as a GitHub App", message)

    def test_doctor_refuses_a_push_token_with_the_way_to_the_app(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        path = self.root / ".nexkit/config.json"
        raw = json.loads(path.read_text())
        path.write_text(json.dumps({**raw, "publish": {"push_token_secret": "X"}}))
        self.assertTrue(
            any("publish.push_token_secret is gone" in m for _, m in scaffold.doctor(self.root))
        )

    def app_findings(self, answers=None, key_file=None, inspected=None, app_id=None, cfg=None):
        cfg = cfg or nexkit.config.validate({"agents": CLAUDE, "github_app": APP})
        answers = answers if answers is not None else {}

        def fake_gh(*args):
            return next((v for k, v in answers.items() if any(k in a for a in args)), None)

        with (
            mock.patch.object(scaffold, "_gh", side_effect=fake_gh),
            mock.patch.object(app, "inspect", **(inspected or {})) as inspect,
        ):
            self.inspect = inspect
            return scaffold._app_on_github(cfg, "acme/app", key_file, app_id)

    def test_doctor_checks_the_secrets_of_the_app(self):
        cfg = nexkit.config.validate({"agents": CLAUDE, "github_app": APP})
        with mock.patch.object(scaffold, "_gh", return_value="User\n"):
            found = scaffold._app_secrets(cfg, {"NEXKIT_APP_ID"}, "acme/app")
        self.assertEqual(found[0], (True, "github_app.app_id_secret: NEXKIT_APP_ID is set"))
        self.assertFalse(found[1][0])
        self.assertIn("gh secret set NEXKIT_APP_PRIVATE_KEY --repo acme/app", found[1][1])
        self.assertIn("https://github.com/settings/apps/nexkit-acme", found[1][1])

    def dependabot_findings(self, answer, status=None):
        cfg = nexkit.config.validate(
            {"agents": CLAUDE, "github_app": APP, "autopilot": {"dependabot": "high"}}
        )
        with (
            mock.patch.object(scaffold, "_gh_answer", return_value=answer),
            mock.patch.object(scaffold, "_gh", return_value=status),
        ):
            return scaffold._dependabot(cfg, "acme/app", "main")

    def test_doctor_says_when_alerts_are_turned_off(self):
        said = '{"message":"Dependabot alerts are disabled for this repository."}'
        [(ok, found)] = self.dependabot_findings((False, said))
        self.assertFalse(ok)
        self.assertIn("alerts are off for acme/app", found)
        self.assertIn("https://github.com/acme/app/settings/security_analysis", found)

    def test_doctor_says_what_the_last_sweep_found_missing(self):
        problem = "The App may not read alerts: grant it Dependabot alerts: read"
        on, missing = self.dependabot_findings((True, "[]"), f"{problem}\n")
        self.assertEqual(on, (True, "autopilot.dependabot: Dependabot alerts are on"))
        self.assertFalse(missing[0])
        self.assertIn(problem, missing[1])

    def test_doctor_cannot_always_tell_and_that_is_no_failure(self):
        [(ok, found)] = self.dependabot_findings((False, "HTTP 403: Must have admin rights"))
        self.assertTrue(ok)
        self.assertIn("could not tell", found)

    def schedule_findings(self, state, ago, cron=None, age=timedelta(days=30), created=None):
        """What `doctor` says of the workflow's state, with the newest scheduled run `ago`
        old (None: no run at all), the line about it only."""
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        if cron:
            path = self.root / scaffold.WORKFLOW_PATH
            path.write_text(path.read_text().replace('"23 * * * *"', f'"{cron}"'))
        now = datetime.now(UTC)
        created = created or (now - age).strftime("%Y-%m-%dT%H:%M:%SZ")
        last = (now - ago).strftime("%Y-%m-%dT%H:%M:%SZ") if ago else ""
        answers = {
            ".default_branch": "main\n",
            "contents/.github": "abc123\n",
            "actions/workflows/nexkit.yml/runs": f"{last}\n",
            "actions/workflows/nexkit.yml": json.dumps({"state": state, "created_at": created}),
        }
        return [
            (ok, m)
            for ok, m in self.doctor_online(answers)
            if "nexkit.yml" in m and ("scheduled run" in m or "isabled" in m or "active" in m)
        ]

    def test_doctor_says_when_the_last_scheduled_run_was_for_an_active_workflow(self):
        [(ok, found)] = self.schedule_findings("active", timedelta(minutes=30))
        self.assertTrue(ok)
        self.assertIn("nexkit.yml is active, and its last scheduled run started at", found)

    def test_doctor_reads_the_times_in_the_form_github_writes_them(self):
        created = "2020-01-08T23:48:37.000-08:00"
        self.assertEqual(scaffold.github_time(created), datetime(2020, 1, 9, 7, 48, 37, tzinfo=UTC))
        self.assertEqual(
            scaffold.github_time("2026-10-11T04:40:00Z"), datetime(2026, 10, 11, 4, 40, tzinfo=UTC)
        )
        self.assertIsNone(scaffold.github_time(None))
        self.assertIsNone(scaffold.github_time("soon"))

    def test_doctor_reports_a_workflow_that_never_ran_when_github_gives_an_offset(self):
        now = datetime.now(UTC).astimezone(timezone(timedelta(hours=-8)))
        created = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S.000%z")
        created = created[:-2] + ":" + created[-2:]
        [(ok, found)] = self.schedule_findings("active", None, created=created)
        self.assertFalse(ok)
        self.assertIn("No scheduled run of nexkit.yml since ", found)

    def test_doctor_says_that_no_scheduled_run_has_come_yet(self):
        [(ok, found)] = self.schedule_findings("active", None, age=timedelta(minutes=20))
        self.assertTrue(ok)
        self.assertIn("no scheduled run has come yet", found)

    def test_doctor_counts_from_the_workflows_creation_when_no_scheduled_run_ever_came(self):
        [(ok, found)] = self.schedule_findings("active", None, age=timedelta(days=2))
        self.assertFalse(ok)
        self.assertIn("No scheduled run of nexkit.yml since ", found)

    def test_doctor_fails_for_a_workflow_that_github_disabled_for_inactivity(self):
        [(ok, found)] = self.schedule_findings("disabled_inactivity", timedelta(days=61))
        self.assertFalse(ok)
        start = "GitHub disabled nexkit.yml in acme/app after 60 days without activity"
        self.assertTrue(found.startswith(start))
        self.assertIn("no command, round, sweep or scheduled run starts", found)
        self.assertIn("gh workflow enable nexkit.yml --repo acme/app", found)

    def test_doctor_fails_for_a_workflow_that_someone_disabled(self):
        [(ok, found)] = self.schedule_findings("disabled_manually", timedelta(minutes=30))
        self.assertFalse(ok)
        self.assertTrue(found.startswith("Someone disabled nexkit.yml in acme/app, so "))
        self.assertIn("gh workflow enable nexkit.yml --repo acme/app", found)

    def test_doctor_fails_for_an_hourly_schedule_that_has_been_silent_for_four_hours(self):
        [(ok, found)] = self.schedule_findings("active", timedelta(hours=4))
        self.assertFalse(ok)
        self.assertTrue(found.startswith("No scheduled run of nexkit.yml since "))
        self.assertIn("Sweeps still start at the end of every NexKit run", found)
        self.assertIn("gh workflow run nexkit.yml --repo acme/app -f command=autopilot", found)

    def test_doctor_gives_a_schedule_of_every_three_hours_three_times_as_long(self):
        [(ok, _)] = self.schedule_findings("active", timedelta(hours=4), "23 */3 * * *")
        self.assertTrue(ok)
        [(ok, _)] = self.schedule_findings("active", timedelta(hours=10), "23 */3 * * *")
        self.assertFalse(ok)

    def test_doctor_cannot_always_read_the_workflow_and_that_is_no_failure(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        answers = {".default_branch": "main\n", "contents/.github": "abc123\n"}
        found = self.doctor_online(answers)
        self.assertIn((True, "Could not read the state of nexkit.yml"), found)

    def test_schedule_every_reads_the_hour_field_of_the_cron_lines(self):
        def at(*crons):
            lines = "".join(f'    - cron: "{c}"\n' for c in crons)
            return f"on:\n  push:\n    branches: [main]\n  schedule:\n{lines}"

        cases = [
            (["23 * * * *"], 1),
            (["23 */3 * * *"], 3),
            (["5 4 * * *"], 24),
            (["5 4 * * *", "23 */2 * * *"], 2),
            (["5 1,13 * * *"], 24),
        ]
        for crons, hours in cases:
            with self.subTest(crons):
                self.assertEqual(scaffold.schedule_every(at(*crons)), hours)
        self.assertIsNone(scaffold.schedule_every("on:\n  push:\n    branches: [main]\n"))

    def test_doctor_asks_nothing_about_alerts_without_the_setting(self):
        cfg = nexkit.config.validate({"agents": CLAUDE, "github_app": APP})
        self.assertEqual(scaffold._dependabot(cfg, "acme/app", "main"), [])

    def test_only_the_setting_needs_the_permission_for_alerts(self):
        cfg = nexkit.config.validate(
            {"agents": CLAUDE, "github_app": APP, "autopilot": {"dependabot": "high"}}
        )
        self.assertEqual(app.missing(app.PERMISSIONS), [])
        self.assertEqual(app.missing(app.PERMISSIONS, cfg), ["vulnerability_alerts: read"])
        self.assertEqual(app.missing({**app.PERMISSIONS, **app.ALERTS_PERMISSION}, cfg), [])
        # An App that `nexkit init` creates does without it.
        self.assertNotIn("vulnerability_alerts", app.PERMISSIONS)

    def test_with_its_key_doctor_checks_the_permission_for_alerts(self):
        cfg = nexkit.config.validate(
            {"agents": CLAUDE, "github_app": APP, "autopilot": {"dependabot": "high"}}
        )
        state = {
            "slug": "nexkit-acme",
            "granted": app.PERMISSIONS,
            "installed": True,
            "permissions": app.PERMISSIONS,
        }
        found = self.app_findings({}, "key.pem", {"return_value": state}, app_id="7", cfg=cfg)
        self.assertTrue(any(not ok and "vulnerability_alerts" in m for ok, m in found))

    def test_doctor_says_which_permissions_a_public_app_lacks(self):
        granted = {**app.PERMISSIONS, "workflows": "read"}
        del granted["statuses"]
        answers = {"apps/nexkit-acme": json.dumps({"id": 7, "permissions": granted})}
        [lacking, unknown] = self.app_findings(answers)
        self.assertFalse(lacking[0])
        self.assertIn("lacks statuses: write, workflows: write", lacking[1])
        self.assertIn("https://github.com/settings/apps/nexkit-acme/permissions", lacking[1])
        # Only the App may ask where it is installed, and that is no failure.
        self.assertTrue(unknown[0])
        self.assertIn("pass --app-id ID --app-private-key FILE", unknown[1])
        answers[".owner.type"] = "Organization\n"
        self.assertIn("organizations/acme/settings", self.app_findings(answers)[0][1])

    def test_without_its_key_doctor_cannot_read_a_private_app(self):
        [found] = self.app_findings({})
        self.assertTrue(found[0])
        self.assertIn("GitHub shows a private App to no person's token", found[1])
        self.assertIn("--app-id ID --app-private-key FILE", found[1])

    def test_with_its_key_doctor_reads_a_private_app_and_its_installation(self):
        state = {
            "slug": "nexkit-acme",
            "granted": app.PERMISSIONS,
            "installed": False,
            "permissions": {},
        }
        found = self.app_findings({}, "key.pem", {"return_value": state}, app_id="7")
        self.inspect.assert_called_once_with("acme/app", "7", "key.pem")
        self.assertEqual(found[0], (True, "The App nexkit-acme has the permissions NexKit needs"))
        self.assertFalse(found[1][0])
        self.assertIn("is not installed on acme/app", found[1][1])
        self.assertIn("github.com/apps/nexkit-acme/installations/new", found[1][1])
        state = {**state, "installed": True, "permissions": app.PERMISSIONS}
        found = self.app_findings({}, "key.pem", {"return_value": state}, app_id="7")
        self.assertEqual(found[1], (True, "The App nexkit-acme is installed on acme/app"))
        self.assertEqual(len(found), 2)
        state = {**state, "permissions": {**app.PERMISSIONS, "workflows": "read"}}
        found = self.app_findings({}, "key.pem", {"return_value": state}, app_id="7")
        self.assertFalse(found[2][0])
        self.assertIn("installation on acme/app lacks workflows: write", found[2][1])
        lacking = {**state, "granted": {**app.PERMISSIONS, "checks": "none"}}
        found = self.app_findings({}, "key.pem", {"return_value": lacking}, app_id="7")
        self.assertFalse(found[0][0])
        self.assertIn("lacks checks: read", found[0][1])
        other = {**state, "slug": "someone-else"}
        [found] = self.app_findings({}, "key.pem", {"return_value": other}, app_id="7")
        self.assertFalse(found[0])
        self.assertIn("belong to the App someone-else", found[1])
        wrong = {"side_effect": app.AppError("not an App's private key")}
        found = self.app_findings({}, "key.pem", wrong, app_id="7")
        self.assertEqual(found, [(False, "not an App's private key")])

    def test_doctor_needs_the_id_and_the_key_together(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["doctor", "--repo", str(self.root), "--app-private-key", "k.pem"])
        self.assertEqual(code, 2)
        self.assertIn("go together", err.getvalue())

    def test_init_refuses_before_it_creates_an_app(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        self.github_app.reset_mock()
        self.assertEqual(cli.main(["init", "--repo", str(self.root)]), 2)
        self.github_app.assert_not_called()

    def test_init_says_what_stopped_the_app(self):
        self.github_app.side_effect = app.AppError("not installed")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["init", "--repo", str(self.root)]), 1)
        self.assertIn("not installed", err.getvalue())
        self.assertFalse((self.root / ".nexkit/config.json").exists())

    def test_init_writes_the_app_and_says_what_is_left(self):
        self.github_app.return_value = (APP, ["Install it: https://x"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["init", "--repo", str(self.root), "--check", "test=true"])
        self.assertEqual(
            json.loads((self.root / ".nexkit/config.json").read_text())["github_app"], APP
        )
        self.assertIn("Install it: https://x", out.getvalue())
        workflow = (self.root / ".github/workflows/nexkit.yml").read_text()
        self.assertEqual(scaffold.granted(workflow)["contents"], "read")
        self.assertNotIn("write", scaffold.granted(workflow).values())

    def test_doctor_finds_the_secret_of_each_agent(self):
        cfg = nexkit.config.validate(
            {
                "agents": {
                    **CLAUDE,
                    "backup": {
                        "runtime": "claude-code",
                        "provider": "anthropic",
                        "api_key_secret": "ANTHROPIC_API_KEY",
                    },
                },
                "stages": {"review": {"agent": "backup", "model": "opus"}},
            }
        )
        self.assertEqual(
            scaffold._secrets_set(cfg, {"ANTHROPIC_API_KEY", "OTHER"}, "acme/app"),
            [
                (
                    False,
                    "Set a secret for the `claude` agent: run 'gh secret set "
                    "CLAUDE_CODE_OAUTH_TOKEN --repo acme/app' with the token from "
                    "'claude setup-token'",
                ),
                (True, "Secret for the `backup` agent is set: ANTHROPIC_API_KEY"),
            ],
        )

    def test_trigger(self):
        workflow = (
            "on:\n  push:\n    branches: [main] # x\n  schedule:\n    - cron: '1 * * * *'\njobs:\n"
        )
        self.assertIn("branches: [main]", scaffold.trigger(workflow, "push"))
        self.assertIsNotNone(scaffold.trigger(workflow, "schedule"))
        self.assertIsNone(scaffold.trigger(workflow, "issues"))
        self.assertIsNone(scaffold.trigger("on:\n  # issues:\njobs:\n", "issues"))

    def test_repository_of(self):
        git(self.root, "init", "-q")
        git(self.root, "remote", "add", "origin", "git@github.com:acme/app.git")
        self.assertEqual(scaffold.repository_of(self.root), "acme/app")


class PipelineCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.output = self.root / "output.txt"
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        repo = str(self.root / "repo")
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init", "--repo", repo, "--check", "test=true", "--app-slug", APP["slug"]])
        patcher = mock.patch.object(cli, "_gh", return_value=self.gh)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def config(self):
        return nexkit.config.load(str(self.root / "repo"))

    def round_opened(self, pull, head):
        """The round that the implement run which opened the NexKit pull request `pull` posts,
        and the state the engine stores for it: the change passed, and a person decides its
        accept. `route` reads the round comment; the engine decides on the stored state."""
        self.gh.round_comment(
            pull, 1, head, "passed", command="go", trigger="implement", outcome="ready"
        )
        round_stored(
            self.gh,
            self.config(),
            5,
            pull,
            head,
            state="ready",
            attention=ACCEPT_ATTENTION,
            recentEvents=[],
            observed=None,
        )

    def start_over(self):
        """Issue 5 as it was before the last command: no comment of NexKit's, so that the run of
        the next command stores its first state again. A command that started a stage is stored
        as that stage, and a second command on the same item is the engine's to refuse."""
        self.gh.issue_comments[5] = []

    def outputs(self):
        text = self.output.read_text()
        pattern = r"^(\w+)<<(EOF_\w+)\n(.*?)\n\2$"
        return {key: value for key, _, value in re.findall(pattern, text, re.M | re.S)}

    def run_route(self, event_name, event):
        path = self.root / "event.json"
        path.write_text(json.dumps(event))
        env = {
            "GITHUB_EVENT_NAME": event_name,
            "GITHUB_EVENT_PATH": str(path),
            "GITHUB_OUTPUT": str(self.output),
        }
        # The lines `route` prints are kept in `self.printed`, out of the test log.
        self.printed = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(self.printed):
            self.assertEqual(cli.main(["route", "--repo", str(self.root / "repo")]), 0)
        return self.outputs()

    def test_route_outputs(self):
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit go", "user": {"login": "alice", "type": "User"}},
        }
        out = self.run_route("issue_comment", event)
        self.assertEqual(out["action"], "implement")
        self.assertNotIn("claude_version", out)
        claude = ["CLAUDE_CODE_OAUTH_TOKEN"]
        self.assertEqual(json.loads(out["agent_secrets"]), claude)
        self.assertEqual(json.loads(out["review_secrets"]), claude)
        self.assertEqual(json.loads(out["decision"])["issue"], 5)
        self.assertEqual(json.loads(out["config"])["checks"][0]["name"], "test")
        self.assertEqual(out["agent_ref"], "main")
        self.assertEqual(out["agent_timeout"], "75")

        self.assertEqual(self.gh.reactions, [(3, "eyes")])
        self.assertEqual(len(self.gh.run_comments(5)), 1)

    def planned(self):
        """Issue 5 as its plan run left it: the plan comment and the stored state after it."""
        plan = self.gh.comment(5, f"{PLAN_MARKER}\n## Plan\n\nAdd it.")
        stored_plan(self.gh, self.config(), 5, plan)

    def plan_then_edit(self):
        """A plan of issue 5, and a writer's edit of the issue after it."""
        self.planned()
        self.gh.edit_issue(5, "Please add it, with a cache.", at="2099-01-01T00:00:00Z")

    def limit(self, minutes=5):
        """GitHub's rate limit, which resets `minutes` from now (never, for None)."""
        reset = None if minutes is None else datetime.now(UTC) + timedelta(minutes=minutes)
        return GitHubError(403, "API rate limit exceeded for installation", reset)

    def writer_comment(self, body="/nexkit plan", number=5):
        return {
            "action": "created",
            "issue": {"number": number},
            "comment": {"id": 3, "body": body, "user": {"login": "alice", "type": "User"}},
        }

    def test_a_writers_command_that_the_rate_limit_stops_goes_to_the_maintain_job(self):
        self.gh.comments_errors[5] = self.limit(5)
        out = self.run_route("issue_comment", self.writer_comment())
        decision = json.loads(out["decision"])
        self.assertEqual(out["action"], "maintain")
        self.assertEqual(
            (decision["task"], decision["command"], decision["target"], decision["actor"]),
            ("limited", "plan", 5, "alice"),
        )
        # The job sleeps until the reset, which is up to five minutes away, and a minute more.
        wait = cli.limited_minutes(decision)
        self.assertIn(wait, (4, 5))
        self.assertEqual(out["maintain_timeout"], str(cli.MAINTAIN_MINUTES + wait + 1))
        self.assertEqual(json.loads(out["config"])["checks"][0]["name"], "test")
        # `route` wrote nothing: no reply, no reaction, no run comment, no state.
        self.assertEqual((self.gh.reactions, self.gh.issue_comments[5]), ([], []))
        self.assertEqual(self.gh.dispatches, [])

    def test_a_held_approval_gets_a_maintain_timeout_that_covers_its_sleep(self):
        self.gh.add_pull(9, 5)
        event = {
            "inputs": {"command": "step", "number": "5", "note": "approval 9 77", "auto": "false"}
        }
        cases = (
            ("a reset in 5 minutes", self.limit(5), (4, 5)),
            ("an unknown reset", self.limit(None), (5,)),
            ("a server error", GitHubError(503, "Service Unavailable"), (5,)),
        )
        for name, error, minutes in cases:
            with self.subTest(name):
                self.gh.reviews_errors[9] = error
                out = self.run_route("workflow_dispatch", event)
                decision = json.loads(out["decision"])
                self.assertEqual((out["action"], decision["task"]), ("maintain", "held"))
                wait = cli.held_minutes(decision)
                self.assertIn(wait, minutes)
                # The job sleeps for `wait` minutes, and a minute more is its margin.
                self.assertEqual(out["maintain_timeout"], str(cli.MAINTAIN_MINUTES + wait + 1))
                # `route` wrote nothing: the waiting line is the `maintain` job's.
                self.assertEqual(self.gh.issue_comments.get(9, []), [])

    def test_a_stop_of_every_call_ends_the_route_job_without_an_error_and_writes_nothing(self):
        refusing = support.Stopping(self.gh, error=self.limit(5), everything=True)
        before = {number: list(found) for number, found in self.gh.issue_comments.items()}
        with mock.patch.object(cli, "_gh", return_value=refusing):
            out = self.run_route("issue_comment", self.writer_comment("/nexkit go with port 80"))
        decision = json.loads(out["decision"])
        self.assertEqual(
            (out["action"], decision["task"], decision["note"]),
            ("maintain", "limited", "with port 80"),
        )
        self.assertEqual(self.gh.issue_comments, before)
        self.assertEqual((self.gh.reactions, self.gh.dispatches), ([], []))

    def test_a_rate_limit_with_a_far_or_unknown_reset_goes_to_the_maintain_job_with_no_wait(self):
        for name, error in (("far", self.limit(120)), ("unknown", self.limit(None))):
            with self.subTest(name):
                self.gh.issue_comments[5] = []
                self.gh.comments_errors[5] = error
                out = self.run_route("issue_comment", self.writer_comment())
                decision = json.loads(out["decision"])
                self.assertEqual((out["action"], decision["task"]), ("maintain", "limited"))
                self.assertEqual(decision["reset"] is None, name == "unknown")
                # The job does not sleep, so its timeout holds no wait minutes.
                self.assertEqual(cli.limited_minutes(decision), 0)
                self.assertEqual(out["maintain_timeout"], str(cli.MAINTAIN_MINUTES + 1))
                self.assertEqual(self.gh.issue_comments[5], [])

    def test_limited_minutes_counts_only_the_reset_that_the_job_sleeps_for(self):
        at = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

        def minutes(reset_in):
            reset = None if reset_in is None else at + timedelta(minutes=reset_in)
            decision = {"reset": reset and reset.strftime("%Y-%m-%dT%H:%M:%SZ")}
            return cli.limited_minutes({**decision, "at": "2026-12-18T09:00:00Z"})

        self.assertEqual([minutes(5), minutes(45), minutes(-3)], [5, 45, 0])
        self.assertEqual([minutes(46), minutes(120), minutes(None)], [0, 0, 0])

    def test_a_rate_limit_with_resume_off_keeps_the_reply_to_comment_again(self):
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw.update(usage_limit={"resume": False})
        path.write_text(json.dumps(raw))
        for name, error in (("near", 5), ("far", 120), ("unknown", None)):
            with self.subTest(name):
                self.gh.issue_comments[5] = []
                self.gh.comments_errors[5] = self.limit(error)
                out = self.run_route("issue_comment", self.writer_comment())
                self.assertEqual(out["action"], "none")
                [reply] = [c for c in self.gh.issue_comments[5] if c["user"]["login"] == BOT_LOGIN]
                self.assertTrue(reply["body"].startswith(host.UNREAD_DO), reply["body"])

    def test_a_rate_limit_stops_a_command_that_is_not_a_comment_as_it_did_before(self):
        self.gh.comments_errors[5] = self.limit(5)
        inputs = {"command": "plan", "number": "5", "note": "", "auto": "resume:githubLimit"}
        out = self.run_route("workflow_dispatch", {"inputs": inputs})
        self.assertEqual(out["action"], "none")
        self.assertTrue(self.gh.issue_comments[5][-1]["body"].startswith(host.UNREAD_DO))

    def test_take_raises_only_the_rate_limit_that_the_run_hands_over(self):
        cfg = self.config()
        comment = self.writer_comment()
        for name, error, event_name, event, raises in (
            ("near", self.limit(5), "issue_comment", comment, True),
            ("far", self.limit(120), "issue_comment", comment, True),
            ("unknown", self.limit(None), "issue_comment", comment, True),
            ("a server error", GitHubError(502, "Bad Gateway"), "issue_comment", comment, False),
            ("not a command", self.limit(5), "issue_comment", self.writer_comment("Thanks"), False),
            (
                "a dispatch",
                self.limit(5),
                "workflow_dispatch",
                {"inputs": {"command": "plan", "number": "5"}},
                False,
            ),
        ):
            for place in ("store_created", "take"):
                with (
                    self.subTest(name, place=place),
                    mock.patch.object(host, "store_created", return_value=False),
                    mock.patch.object(host, "take", return_value=[]),
                    mock.patch.object(host, place, side_effect=error),
                    contextlib.redirect_stdout(io.StringIO()) as printed,
                ):
                    if raises:
                        with self.assertRaises(GitHubError):
                            cli._take(self.gh, cfg, event_name, event)
                    else:
                        self.assertIsNone(cli._take(self.gh, cfg, event_name, event))
                        self.assertIn("::warning::Could not take the events", printed.getvalue())

    def test_a_go_after_an_edit_says_in_its_run_comment_that_the_issue_changed_since_its_plan(self):
        self.plan_then_edit()
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit go", "user": {"login": "alice", "type": "User"}},
        }
        out = self.run_route("issue_comment", event)
        self.assertEqual(out["action"], "implement")
        [comment] = self.gh.run_comments(5)
        self.assertIn("**Change:** `@alice` edited the issue after its plan", comment["body"])
        self.assertIn("this round implements the plan as it was", comment["body"])
        self.assertIn("`/nexkit plan`", comment["body"])
        self.assertEqual(comment["run"]["changed"][:19], "`@alice` edited the")

    def test_a_go_on_an_issue_that_did_not_change_has_no_change_line(self):
        self.planned()
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit go", "user": {"login": "alice", "type": "User"}},
        }
        self.run_route("issue_comment", event)
        [comment] = self.gh.run_comments(5)
        self.assertNotIn("Change:", comment["body"])
        self.assertNotIn("changed", comment["run"])

    def test_a_reply_after_an_edit_says_that_the_issue_changed_and_how_to_plan_again(self):
        self.plan_then_edit()
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit fix x", "user": {"login": "alice"}},
        }
        self.run_route("issue_comment", event)
        [reply] = [c for c in self.gh.comments(5) if c["user"]["login"] == BOT_LOGIN][-1:]
        self.assertIn("\n\n`@alice` edited the issue after its plan", reply["body"])
        self.assertTrue(
            reply["body"].endswith("`/nexkit plan` plans the issue again with the change.")
        )

    def reply_to(self, login, command):
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": command, "user": {"login": login}},
        }
        self.run_route("issue_comment", event)
        return [c for c in self.gh.comments(5) if c["user"]["login"] == BOT_LOGIN][-1]["body"]

    def reply_on_pull(self, command, login="alice"):
        event = {
            "action": "created",
            "issue": {"number": 6, "pull_request": {}},
            "comment": {"id": 30, "body": command, "user": {"login": login}},
        }
        self.run_route("issue_comment", event)
        return [c for c in self.gh.comments(6) if c["user"]["login"] == BOT_LOGIN][-1]["body"]

    def edited_while_pull_request_is_open(self):
        """Pull request 6 of issue 5 is open, and a writer edits the issue: the run of the next
        event takes the edit and stores it as a change of requirements."""
        self.gh.add_pull(6, 5, head_sha="b" * 40)
        self.round_opened(6, "b" * 40)
        self.gh.edit_issue(5, "Please add it, with a cache.", at="2099-01-01T00:00:00Z")

    def test_a_reply_on_the_pull_request_names_the_fix_that_carries_a_changed_issue_on(self):
        self.edited_while_pull_request_is_open()
        body = self.reply_on_pull("/nexkit plan")
        self.assertIn("\n\n`@alice` edited the issue", body)
        self.assertIn("while pull request #6 is open", body)
        self.assertTrue(
            body.endswith(
                "`/nexkit fix <change>` on the pull request carries the "
                "change on and revises the plan's criteria."
            )
        )
        self.assertIn("requirementsChanged", item_state.read(self.gh, 5)[1])
        # A fix round that published has carried the change on: the same reply says no more.
        read = item_state.read(self.gh, 5)
        doc = {k: v for k, v in read[1].items() if k != "requirementsChanged"}
        doc["revision"] += 1
        self.assertTrue(item_state.write(self.gh, 5, doc, read))
        self.assertNotIn("requirements changed", self.reply_on_pull("/nexkit plan"))
        self.assertNotIn("`/nexkit fix <change>`", self.reply_on_pull("/nexkit plan"))

    def test_a_reply_to_a_fix_on_the_pull_request_does_not_name_the_command_it_answers(self):
        self.edited_while_pull_request_is_open()
        # The first run in the item's group takes the edit and stores the change.
        self.reply_on_pull("/nexkit plan")
        self.assertIn("requirementsChanged", item_state.read(self.gh, 5)[1])
        # The reply to the writer's `/nexkit fix` on pull request 6 would tell them to post it.
        asked = {"reply": True, "actor": "alice", "item": 5}
        for command, line in (("plan", True), ("fix", False)):
            found = cli._change_notice(self.gh, self.config(), 6, command=command, **asked)
            self.assertEqual("carries the change on" in found, line, command)
        # On the issue, which `/nexkit fix` is not posted on, the line says where to post it.
        found = cli._change_notice(self.gh, self.config(), 5, command="fix", **asked)
        self.assertIn("`/nexkit fix <change>` on the pull request", found)

    def test_a_reply_to_a_reader_on_the_pull_request_does_not_name_the_fix(self):
        self.edited_while_pull_request_is_open()
        body = self.reply_on_pull("/nexkit plan", login="bob")
        self.assertNotIn("while pull request #6 is open", body)

    def test_a_reply_on_a_closed_issue_does_not_name_a_plan_that_is_refused(self):
        self.plan_then_edit()
        self.gh.close_issue(5)
        body = self.reply_to("alice", "/nexkit go")
        self.assertIn("The issue is closed", body)
        self.assertNotIn("after its plan", body)
        self.assertNotIn("/nexkit plan", body)

    def test_a_reply_to_a_reader_does_not_name_a_plan_that_is_refused(self):
        self.plan_then_edit()
        body = self.reply_to("bob", "/nexkit go")
        self.assertIn("needs write access", body)
        self.assertNotIn("after its plan", body)
        self.assertNotIn("/nexkit plan", body)

    def test_route_allows_for_the_setup_timeout(self):
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit go", "user": {"login": "alice"}},
        }
        out = self.run_route("issue_comment", event)
        self.assertEqual(json.loads(out["check_matrix"])["include"][0]["timeout"], 15 + 30 + 10)
        # The setup timeout counts toward the jobs that run setup.
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["limits"] = {"setup_timeout_minutes": 10}
        path.write_text(json.dumps(raw))
        # Another comment: an earlier run took the first, and a command starts only once.
        self.start_over()
        event["comment"]["id"] = 4
        out = self.run_route("issue_comment", event)
        timeout = json.loads(out["check_matrix"])["include"][0]["timeout"]
        self.assertEqual((out["agent_timeout"], timeout), ("55", 15 + 10 + 10))

    def test_route_runs_the_checks_in_one_verify_job_without_parallel_checks(self):
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit go", "user": {"login": "alice"}},
        }
        out = self.run_route("issue_comment", event)
        self.assertEqual(
            json.loads(out["check_matrix"]), {"include": [{"group": "", "timeout": 55}]}
        )
        self.assertEqual(out["parallel_checks"], "false")

    def test_route_gives_each_group_and_each_other_check_a_verify_job(self):
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["parallel_checks"] = True
        raw["checks"] = [
            {"name": "build", "run": "make build", "timeout_minutes": 5, "group": "fast"},
            {"name": "e2e", "run": "make e2e", "timeout_minutes": 40},
            {"name": "lint", "run": "make lint", "timeout_minutes": 5, "group": "fast"},
        ]
        path.write_text(json.dumps(raw))
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit go", "user": {"login": "alice"}},
        }
        out = self.run_route("issue_comment", event)
        matrix = json.loads(out["check_matrix"])["include"]
        # Each job allows for setup and its own checks, not for the others'.
        self.assertEqual(
            matrix,
            [
                {"group": "fast", "timeout": 5 + 5 + 30 + 10},
                {"group": "e2e", "timeout": 40 + 30 + 10},
            ],
        )
        self.assertEqual(out["parallel_checks"], "true")

    def test_route_leaves_out_and_shows_the_checks_whose_paths_did_not_change(self):
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["parallel_checks"] = True
        raw["checks"] = [
            {"name": "unit", "run": "make unit"},
            {"name": "e2e", "run": "make e2e", "unaffected_by": ["docs/**"]},
        ]
        path.write_text(json.dumps(raw))
        passed, head = "a" * 40, "e" * 40
        self.gh.add_pull(6, 5, head_sha=head)
        fingerprints = {name: check_fingerprint(f"make {name}") for name in ("unit", "e2e")}
        self.gh.round_comment(
            6, 1, passed, "passed", passed=fingerprints, setup=setup_fingerprint(raw["setup"])
        )
        round_stored(
            self.gh,
            self.config(),
            5,
            6,
            passed,
            state="ready",
            attention=ACCEPT_ATTENTION,
            recentEvents=[],
            observed=None,
        )
        self.gh.compares[(passed, head)] = {"status": "ahead", "files": [{"filename": "docs/a"}]}
        inputs = {"command": "review", "number": "6", "note": "", "auto": "true,carry"}
        event = {"inputs": inputs, "sender": {"login": "nexkit-acme[bot]"}}
        summary = self.root / "summary.md"
        env = {
            "GITHUB_REPOSITORY": "acme/app",
            "GITHUB_STEP_SUMMARY": str(summary),
            "GITHUB_RUN_ID": "99",
        }
        with mock.patch.dict(os.environ, env):
            out = self.run_route("workflow_dispatch", event)
        line = "`e2e` skipped: no path it reads changed since `aaaaaaa`."
        self.assertEqual(json.loads(out["check_matrix"])["include"][0]["group"], "unit")
        self.assertEqual(len(json.loads(out["check_matrix"])["include"]), 1)
        self.assertEqual(out["skip_verify"], "false")
        self.assertEqual(
            json.loads(out["decision"])["skipped_checks"], [{"name": "e2e", "since": passed}]
        )
        self.assertIn(f"::notice title=NexKit skipped a check::{line}", self.printed.getvalue())
        self.assertIn(f"### NexKit checks: skipped\n\n- {line}", summary.read_text())
        # Every check unchanged: no verify job runs.
        self.gh.compares[(passed, head)] = {"status": "identical", "files": []}
        raw["checks"][0]["unaffected_by"] = ["**"]
        path.write_text(json.dumps(raw))
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            out = self.run_route("workflow_dispatch", event)
        self.assertEqual(out["skip_verify"], "true")
        self.assertEqual(len(json.loads(out["check_matrix"])["include"]), 2)

    def test_route_allows_for_triage_and_the_longest_plan(self):
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw.update(profiles=PROFILES, default_profile="standard")
        path.write_text(json.dumps(raw))
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit plan", "user": {"login": "alice"}},
        }
        out = self.run_route("issue_comment", event)
        self.assertEqual(out["agent_timeout"], str(5 + 40 + 30))
        self.assertIsNone(json.loads(out["decision"])["previous_profile"])
        # Other runs get the profile's settings in the configuration they pass on.
        self.start_over()
        event["comment"].update(id=4, body="/nexkit go")
        out = self.run_route("issue_comment", event)
        self.assertEqual(json.loads(out["decision"])["profile"], "standard")
        cfg = json.loads(out["config"])
        self.assertEqual(nexkit.config.stage(cfg, "implement")["model"], "sonnet")

    def test_route_allows_for_and_passes_the_secrets_of_fallback_agents(self):
        from tests.test_fallback import AGENTS

        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw.update(agents=AGENTS, stages={"implement": {"timeout_minutes": 40}})
        path.write_text(json.dumps(raw))
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit go", "user": {"login": "alice"}},
        }
        out = self.run_route("issue_comment", event)
        # Each of the three agents may take the stage's timeout, then setup.
        self.assertEqual(out["agent_timeout"], str(3 * 40 + 30))
        self.assertEqual(
            json.loads(out["agent_secrets"]),
            ["CLAUDE_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_SPARE_TOKEN"],
        )

    def test_route_passes_each_job_the_secrets_of_its_agents(self):
        from tests.test_runtimes import MultiAgentTests

        path = self.root / "repo/.nexkit/config.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **MultiAgentTests.RAW}))
        claude = ["CLAUDE_CODE_OAUTH_TOKEN"]
        team = ["TEAM_KEY"]
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {"id": 3, "body": "/nexkit plan", "user": {"login": "alice"}},
        }
        out = self.run_route("issue_comment", event)
        self.assertEqual(json.loads(out["agent_secrets"]), sorted([*claude, *team]))
        # Without a plan, go runs on default_profile: implement and review on Claude.
        self.start_over()
        event["comment"].update(id=4, body="/nexkit go")
        out = self.run_route("issue_comment", event)
        self.assertEqual(json.loads(out["agent_secrets"]), claude)
        self.assertEqual(json.loads(out["review_secrets"]), claude)

    def requirements_round(self, auto):
        """The route output of a `fix` dispatch on pull request 6 whose `auto` is `auto`."""
        head = "e" * 40
        self.gh.add_pull(6, 5, head_sha=head)
        self.gh.round_comment(6, 1, head, "passed")
        round_stored(
            self.gh,
            self.config(),
            5,
            6,
            head,
            state="ready",
            attention=ACCEPT_ATTENTION,
            recentEvents=[],
            observed=None,
        )
        inputs = {"command": "fix", "number": "6", "note": "", "auto": auto}
        event = {"inputs": inputs, "sender": {"login": "nexkit-acme[bot]"}}
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/app", "GITHUB_RUN_ID": "99"}):
            return self.run_route("workflow_dispatch", event)

    def multi_agent_round(self, auto):
        """(route output, fix minutes, check minutes, setup minutes) of a `fix` round whose `auto`
        is `auto`, under the configuration with a triage agent of its own."""
        from tests.test_runtimes import MultiAgentTests

        path = self.root / "repo/.nexkit/config.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **MultiAgentTests.RAW}))
        out = self.requirements_round(auto)
        cfg = nexkit.config.validate(json.loads(path.read_text()))
        return (
            out,
            nexkit.config.stage_minutes(cfg, "fix"),
            nexkit.config.stage_minutes(cfg, "triage"),
            cfg["limits"]["setup_timeout_minutes"],
        )

    def test_route_gives_a_requirements_fix_round_the_secrets_and_minutes_of_its_check(self):
        out, fix, check, setup = self.multi_agent_round("autopilot,requirements")
        self.assertTrue(json.loads(out["decision"])["requirements"])
        # The implement agent is Claude, and triage's, which the check runs, is `team`.
        self.assertEqual(
            json.loads(out["agent_secrets"]), sorted(["CLAUDE_CODE_OAUTH_TOKEN", "TEAM_KEY"])
        )
        self.assertGreater(check, 0)
        self.assertEqual(out["agent_timeout"], str(fix + check + setup))

    def test_route_gives_a_fix_round_without_the_requirements_kind_nothing_for_a_check(self):
        out, fix, _, setup = self.multi_agent_round("autopilot")
        self.assertNotIn("requirements", json.loads(out["decision"]))
        self.assertEqual(json.loads(out["agent_secrets"]), ["CLAUDE_CODE_OAUTH_TOKEN"])
        self.assertEqual(out["agent_timeout"], str(fix + setup))

    def test_a_requirements_round_without_profiles_checks_by_the_top_level_agent(self):
        out = self.requirements_round("autopilot,requirements")
        cfg = nexkit.config.validate(
            json.loads((self.root / "repo/.nexkit/config.json").read_text())
        )
        fix = nexkit.config.stage_minutes(cfg, "fix")
        check = nexkit.config.TRIAGE_DEFAULTS["timeout_minutes"]
        setup = cfg["limits"]["setup_timeout_minutes"]
        self.assertEqual(out["agent_timeout"], str(fix + check + setup))
        self.assertEqual(json.loads(out["agent_secrets"]), ["CLAUDE_CODE_OAUTH_TOKEN"])

    def plan_dispatch(self, auto):
        """(route output, plan minutes, check minutes, setup minutes) of a `plan` dispatch on
        issue 5 whose `auto` is `auto`, under a configuration with no profiles whose plan
        stage runs by an agent other than the top-level one."""
        from tests.test_runtimes import CLAUDE, TEAM

        path = self.root / "repo/.nexkit/config.json"
        raw = {
            "agents": {**CLAUDE, "team": TEAM},
            "stages": {"plan": {"agent": "team", "model": "sonnet"}},
        }
        path.write_text(json.dumps({**json.loads(path.read_text()), **raw}))
        inputs = {"command": "plan", "number": "5", "note": "", "auto": auto}
        event = {"inputs": inputs, "sender": {"login": "nexkit-acme[bot]"}}
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/app", "GITHUB_RUN_ID": "99"}):
            out = self.run_route("workflow_dispatch", event)
        cfg = nexkit.config.validate(json.loads(path.read_text()))
        return (
            out,
            nexkit.config.stage_minutes(cfg, "plan"),
            nexkit.config.TRIAGE_DEFAULTS["timeout_minutes"],
            cfg["limits"]["setup_timeout_minutes"],
        )

    def test_route_gives_a_plan_that_comments_started_the_secrets_and_minutes_of_its_check(self):
        out, plan, check, setup = self.plan_dispatch("autopilot,commented")
        self.assertEqual(out["action"], "plan")
        self.assertTrue(json.loads(out["decision"])["commented"])
        # The plan agent is `team`, and the check runs by the top-level agent, Claude.
        self.assertEqual(
            json.loads(out["agent_secrets"]), sorted(["CLAUDE_CODE_OAUTH_TOKEN", "TEAM_KEY"])
        )
        self.assertEqual(out["agent_timeout"], str(plan + check + setup))

    def test_route_gives_a_plan_without_the_commented_kind_nothing_for_a_check(self):
        out, plan, _, setup = self.plan_dispatch("autopilot")
        self.assertNotIn("commented", json.loads(out["decision"]))
        self.assertEqual(json.loads(out["agent_secrets"]), ["TEAM_KEY"])
        self.assertEqual(out["agent_timeout"], str(plan + setup))

    def test_the_commented_kind_marks_only_a_plan_that_autopilot_started(self):
        # A kind of someone else's dispatch, or of another command, never marks a plan.
        out, *_ = self.plan_dispatch("commented")
        self.assertNotIn("commented", json.loads(out["decision"]))

    def test_route_on_pull_request_marks_the_round_running(self):
        self.gh.add_pull(6, 5, head_sha="b" * 40)
        self.round_opened(6, "b" * 40)
        event = {
            "action": "created",
            "issue": {"number": 6, "pull_request": {}},
            "comment": {"id": 4, "body": "/nexkit review", "user": {"login": "alice"}},
        }
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/app", "GITHUB_RUN_ID": "9"}):
            out = self.run_route("issue_comment", event)
        self.assertEqual(out["action"], "review")
        self.assertEqual(self.gh.reactions, [(4, "eyes")])
        self.assertEqual({s["state"] for s in self.gh.statuses}, {"pending"})
        self.assertTrue(self.gh.comments_matching(6, "actions/runs/9"))

    def test_a_vouch_with_autopilot_off_says_so(self):
        self.gh.add_issue(7, user="bob")
        event = {
            "action": "created",
            "issue": {"number": 7},
            "comment": {"id": 9, "body": "/nexkit trust", "user": {"login": "alice"}},
        }
        # Storing the item's first state is not what this test is about.
        with mock.patch.object(host, "store_created", return_value=False):
            self.assertEqual(self.run_route("issue_comment", event)["action"], "none")
        [reply] = self.gh.comments(7)
        self.assertIn("autopilot.enabled off", reply["body"])

    def test_the_run_that_follows_a_close_stores_no_state_comment_and_an_open_one_does(self):
        # Every closed issue starts a run in its group, also one that NexKit never touched.
        self.gh.issues[5]["state"] = "closed"
        self.run_route("issues", {"action": "closed", "issue": {"number": 5}})
        self.assertEqual(self.gh.issue_comments[5], [])
        self.gh.issues[5]["state"] = "open"
        self.run_route("issues", {"action": "closed", "issue": {"number": 5}})
        [state] = self.gh.issue_comments[5]
        self.assertEqual(item_state.find([state])[1]["revision"], 1)

    def test_route_hands_closed_issues_to_maintain_only_when_enabled(self):
        event = {"action": "closed", "issue": {"number": 5}}
        # Storing the item's first state is not what this test is about.
        with mock.patch.object(host, "store_created", return_value=False):
            out = self.run_route("issues", event)
        self.assertEqual(out["action"], "none")
        self.assertFalse(self.gh.issue_comments[5])
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["close_parent_issues"] = True
        path.write_text(json.dumps(raw))
        with mock.patch.object(host, "store_created", return_value=False):
            out = self.run_route("issues", event)
        self.assertEqual(out["action"], "maintain")
        self.assertEqual(json.loads(out["decision"])["task"], "parents")
        self.assertEqual(out["maintain_timeout"], "15")
        self.assertFalse(self.gh.issue_comments[5])  # no run comment, no reaction

    def test_a_refused_command_that_autopilot_started_starts_a_sweep_after_the_run(self):
        # `route` refuses a `/nexkit go` that autopilot started: the issue's pull request
        # is open. A sweep that waits for this run to end finds the command lost.
        self.gh.add_pull(6, 5)
        # `ready` holds no run, so the engine refuses the go for the open change.
        round_stored(self.gh, self.config(), 5, 6, state="ready")
        inputs = {"command": "go", "number": "5", "note": "", "auto": "autopilot"}
        event = {"inputs": inputs, "sender": {"login": "nexkit-acme[bot]"}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "81"}):
            out = self.run_route("workflow_dispatch", event)
        self.assertEqual(out["action"], "none")
        self.assertTrue(self.gh.comments_matching(5, "Pull request #6 is already open"))
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["autopilot"] = {"enabled": True}
        path.write_text(json.dumps(raw))
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "81"}):
            out = self.run_route("workflow_dispatch", event)
        decision = json.loads(out["decision"])
        self.assertEqual(out["action"], "maintain")
        self.assertEqual((decision["task"], decision["after"]), ("lost", 81))
        # The task stores the refusal in autopilot's record, so it carries the issue and the text.
        self.assertEqual(decision["number"], 5)
        self.assertIn("Pull request #6 is already open", decision["reason"])
        cfg = json.loads(out["config"])
        lines = maintain.maintain(self.gh, decision, cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual(lines, ["Started an autopilot sweep."])
        [sweep] = [d["inputs"] for d in self.gh.dispatches]
        self.assertEqual(sweep["note"], "after run 81")
        # A person's command that route refuses starts nothing.
        self.gh.dispatches.clear()
        event = {"inputs": {**inputs, "auto": "false"}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "82"}):
            self.assertEqual(self.run_route("workflow_dispatch", event)["action"], "none")

    def test_route_hands_autopilot_events_to_maintain_only_when_enabled(self):
        events = [
            ("issues", {"action": "opened", "issue": {"number": 5}}),
            ("issues", {"action": "milestoned", "issue": {"number": 5}}),
            ("milestone", {"action": "closed", "milestone": {"number": 1}}),
            ("workflow_dispatch", {"inputs": {"command": "autopilot", "number": "autopilot"}}),
        ]
        for name, event in events:
            self.assertEqual(self.run_route(name, event)["action"], "none")
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["autopilot"] = {"enabled": True}
        path.write_text(json.dumps(raw))
        decisions = [json.loads(self.run_route(name, event)["decision"]) for name, event in events]
        self.assertEqual(
            decisions,
            [
                {"action": "maintain", "task": "autopilot", "event": "opened"},
                {"action": "maintain", "task": "autopilot", "event": "milestoned"},
                {"action": "maintain", "task": "autopilot", "event": "milestone_closed"},
                {"action": "maintain", "task": "sweep"},
            ],
        )
        event = {"inputs": {"command": "autopilot", "number": "autopilot", "note": "7"}}
        decision = json.loads(self.run_route("workflow_dispatch", event)["decision"])
        self.assertEqual(decision, {"action": "maintain", "task": "sweep", "closed": 7})
        self.assertFalse(self.gh.issue_comments[5])  # no run comment, no reaction

    def test_route_hands_finished_runs_and_sweeps_after_a_run_to_maintain(self):
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw["autopilot"] = {"enabled": True}
        path.write_text(json.dumps(raw))
        run = {"id": 31, "path": ".github/workflows/ci.yml"}
        decision = json.loads(
            self.run_route("workflow_run", {"action": "completed", "workflow_run": run})["decision"]
        )
        self.assertEqual(
            decision, {"action": "maintain", "task": "ci", "workflow": "ci.yml", "run": 31}
        )
        out = self.run_route("workflow_run", {"action": "requested", "workflow_run": run})
        self.assertEqual(out["action"], "none")
        event = {"inputs": {"command": "autopilot", "number": "autopilot", "note": "after run 9"}}
        decision = json.loads(self.run_route("workflow_dispatch", event)["decision"])
        self.assertEqual(decision, {"action": "maintain", "task": "sweep", "after": 9})

    def test_route_gives_the_waiting_run_its_wait(self):
        event = {"inputs": {"command": "resume", "number": "resume"}}
        out = self.run_route("workflow_dispatch", event)
        self.assertEqual(json.loads(out["decision"]), {"action": "maintain", "task": "resume"})
        self.assertEqual(out["maintain_timeout"], str(330 + 15))
        # It may wait as long as the longest wait before a run again after a transient error.
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        raw.update(usage_limit={"wait_minutes": 0}, retry={"wait_minutes": [15, 90]})
        path.write_text(json.dumps(raw))
        out = self.run_route("workflow_dispatch", event)
        self.assertEqual(out["maintain_timeout"], str(90 + 15))

    def test_route_stops_when_the_key_belongs_to_another_app(self):
        with mock.patch.dict(os.environ, {"NEXKIT_APP_SLUG": "someone-else"}):
            with self.assertRaises(AssertionError):
                self.run_route("schedule", {})
        self.assertIn("::error::github_app.slug is nexkit-acme", self.printed.getvalue())
        self.assertIn("belongs to someone-else", self.printed.getvalue())

    def test_route_counts_only_the_comments_of_the_app_as_nexkits(self):
        self.addCleanup(BOT_LOGINS.update, set(BOT_LOGINS))
        self.addCleanup(BOT_LOGINS.clear)
        BOT_LOGINS.clear()
        BOT_LOGINS.add(ACTIONS_BOT)
        self.run_route("schedule", {})
        self.assertTrue(by_bot({"user": {"login": "nexkit-acme[bot]"}}))
        self.assertFalse(by_bot({"user": {"login": ACTIONS_BOT}}))
        self.assertFalse(by_bot({"user": {"login": "other[bot]"}}))

    def test_a_run_without_the_app_stops_at_its_start_and_says_why(self):
        path = self.root / "repo/.nexkit/config.json"
        raw = json.loads(path.read_text())
        del raw["github_app"]
        path.write_text(json.dumps(raw))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["app", "--repo", str(self.root / "repo")])
        self.assertEqual(code, 1)
        self.assertIn("::error::github_app is not set", out.getvalue())

    def test_a_run_names_the_secrets_of_the_app(self):
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(self.output)}):
            self.assertEqual(cli.main(["app", "--repo", str(self.root / "repo")]), 0)
        text = self.output.read_text()
        self.assertIn("app_id_secret<<", text)
        self.assertIn("NEXKIT_APP_PRIVATE_KEY", text)

    def test_a_run_that_got_no_token_says_what_to_check(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["app", "--no-token"]), 1)
        self.assertIn("::error::NexKit could not get a token", out.getvalue())

    def test_the_wait_for_paused_commands_only_waits(self):
        env = {
            "NEXKIT_CONFIG": json.dumps({"agents": CLAUDE, "github_app": APP}),
            "NEXKIT_DECISION": "{}",
        }
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(maintain, "wait_for_paused") as wait,
            mock.patch.object(maintain, "maintain") as work,
        ):
            os.environ.pop("GITHUB_EVENT_PATH", None)
            self.assertEqual(cli.main(["maintain", "--wait"]), 0)
        [(gh, cfg)] = [call.args for call in wait.call_args_list]
        self.assertIs(gh, self.gh)
        self.assertEqual(cfg["retry"]["wait_minutes"], [15, 30, 60])
        self.assertIsNone(wait.call_args.kwargs["calls"])
        work.assert_not_called()

    def test_the_wait_reads_the_calls_reset_from_the_note_of_the_dispatch(self):
        reset = (datetime.now(UTC) + timedelta(minutes=20)).replace(microsecond=0)
        cases = (
            (f"calls {reset:%Y-%m-%dT%H:%M:%SZ}", reset),
            ("calls soon", None),
            (f"calls {reset:%Y-%m-%dT%H:%M:%SZ} x", None),
            ("", None),
        )
        for note, expected in cases:
            with self.subTest(note=note), tempfile.TemporaryDirectory() as tmp:
                event = Path(tmp, "event.json")
                event.write_text(json.dumps({"inputs": {"command": "resume", "note": note}}))
                env = {
                    "NEXKIT_CONFIG": json.dumps({"agents": CLAUDE, "github_app": APP}),
                    "GITHUB_EVENT_PATH": str(event),
                }
                with (
                    mock.patch.dict(os.environ, env),
                    mock.patch.object(maintain, "wait_for_paused") as wait,
                ):
                    self.assertEqual(cli.main(["maintain", "--wait"]), 0)
                self.assertEqual(wait.call_args.kwargs["calls"], expected)

    def run_report_failing(self, error, decision=None):
        """`nexkit report` in a fresh working directory, its report failing with `error`:
        the error it raised, and that directory."""
        work = self.root / "work"
        work.mkdir()
        env = {
            "NEXKIT_DEFAULT_BRANCH": "main",
            "NEXKIT_NEEDS": "{}",
            "GITHUB_REPOSITORY": "acme/app",
            "GITHUB_RUN_ID": "77",
        }
        with (
            contextlib.chdir(work),
            mock.patch.dict(os.environ, env),
            mock.patch.object(cli, "_decision", return_value=decision or {}),
            mock.patch.object(cli, "_config", return_value={}),
            mock.patch("nexkit.report.report", side_effect=error),
            self.assertRaises(GitHubError) as raised,
        ):
            cli.main(["report", "--artifacts", "artifacts"])
        return raised.exception, work

    def test_a_rate_limit_that_stops_report_leaves_its_reset(self):
        reset = datetime(2026, 12, 6, 13, 0, 7, tzinfo=UTC)
        error = GitHubError(403, "API rate limit exceeded for installation ID 1", reset=reset)
        raised, work = self.run_report_failing(error)
        self.assertIs(raised, error)  # the job still fails
        record = json.loads((work / "nexkit-rate-limit" / "limit.json").read_text())
        self.assertEqual(record, {"reset": "2026-12-06T13:00:07Z"})

    def test_a_rate_limit_without_a_reset_leaves_a_null_one(self):
        self.run_report_failing(GitHubError(429, "Too Many Requests"))
        record = json.loads((self.root / "work/nexkit-rate-limit/limit.json").read_text())
        self.assertEqual(record, {"reset": None})

    def test_another_error_of_report_leaves_no_record(self):
        for error in (GitHubError(404, "Not Found"), GitHubError(502, "Bad Gateway")):
            with self.subTest(status=error.status):
                self.run_report_failing(error)
                self.assertFalse((self.root / "work/nexkit-rate-limit").exists())
                shutil.rmtree(self.root / "work")

    def running_round(self):
        """Issue 5 with the comment of this run's `plan` round, running, as `start` posts it."""
        decision = {"action": "plan", "issue": 5}
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/app", "GITHUB_RUN_ID": "77"}):
            progress.start(self.gh, decision)
        return decision

    def rate_limit_in(self, minutes):
        now = datetime.now(UTC).replace(microsecond=0)
        return GitHubError(403, "API rate limit exceeded", reset=now + timedelta(minutes=minutes))

    def test_report_waiting_for_a_rate_limit_shows_its_paused_line(self):
        decision = self.running_round()
        error = self.rate_limit_in(10)
        raised, work = self.run_report_failing(error, decision)
        self.assertIs(raised, error)
        (comment,) = self.gh.run_comments(5)
        line = pauses.paused_line("githubLimit", "`/nexkit plan`", autopilot.iso(error.reset), True)
        self.assertIn(line, comment["body"])
        self.assertEqual(comment["run"]["status"], "running")
        record = json.loads((work / "nexkit-rate-limit" / "limit.json").read_text())
        self.assertEqual(record, {"reset": autopilot.iso(error.reset)})
        self.assertEqual(self.gh.waits, ())  # one try

    def test_the_paused_line_is_written_once(self):
        decision = self.running_round()
        error = self.rate_limit_in(10)
        self.run_report_failing(error, decision)
        shutil.rmtree(self.root / "work")
        with mock.patch.object(self.gh, "update_comment") as update:
            self.run_report_failing(error, decision)
        update.assert_not_called()

    def test_a_refused_paused_line_leaves_the_record_and_the_error(self):
        decision = self.running_round()
        before = self.gh.run_comments(5)[0]["body"]
        error = self.rate_limit_in(10)
        refused = GitHubError(403, "Resource not accessible by integration")
        warned = io.StringIO()
        with (
            mock.patch.object(self.gh, "update_comment", side_effect=refused),
            contextlib.redirect_stderr(warned),
        ):
            raised, work = self.run_report_failing(error, decision)
        self.assertIs(raised, error)
        self.assertIn("could not show GitHub's rate limit", warned.getvalue())
        record = json.loads((work / "nexkit-rate-limit" / "limit.json").read_text())
        self.assertEqual(record, {"reset": autopilot.iso(error.reset)})
        self.assertEqual(self.gh.run_comments(5)[0]["body"], before)

    def test_no_paused_line_for_a_reset_a_sweep_pauses_or_a_round_that_is_over(self):
        decision = self.running_round()
        ended = self.rate_limit_in(10)
        cases = (
            ("an unknown reset", GitHubError(429, "Too Many Requests"), RUNNING),
            ("a reset beyond the cap", self.rate_limit_in(90), RUNNING),
            ("a round that is over", ended, SUCCESS),
        )
        for name, error, status in cases:
            with self.subTest(name):
                comment = self.gh.run_comments(5)[0]
                run = {**comment["run"], "status": status}
                self.gh.update_comment(comment["id"], with_run(comment["body"], run))
                with mock.patch.object(self.gh, "update_comment") as update:
                    self.run_report_failing(error, decision)
                update.assert_not_called()
                shutil.rmtree(self.root / "work")

    def test_route_replies_with_configuration_errors(self):
        (self.root / "repo/.nexkit/config.json").write_text('{"model": 1}')
        event = {
            "action": "created",
            "issue": {"number": 5},
            "comment": {
                "id": 3,
                "body": "/nexkit plan",
                "user": {"login": "alice", "type": "User"},
            },
        }
        out = self.run_route("issue_comment", event)
        self.assertEqual(out["action"], "none")
        self.assertTrue(self.gh.comments_matching(5, "configuration error"))

    def test_agent_setup_failure_is_redacted_and_summarised(self):
        setup = 'echo "key $DEPLOY_TOKEN, agent [$ANTHROPIC_API_KEY]"; exit 4'
        cfg = nexkit.config.validate({"agents": CLAUDE, "setup": [setup]})
        out = self.root / "out"
        out.mkdir()
        (out / "context.json").write_text("{}")
        summary = self.root / "summary.md"
        env = {
            "NEXKIT_DECISION": json.dumps({"action": "implement", "base": "main"}),
            "NEXKIT_CONFIG": json.dumps(cfg),
            "DEPLOY_TOKEN": "fake-deploy-token-0123456789",
            "ANTHROPIC_API_KEY": "fake-api-key-0123456789",
            "GITHUB_STEP_SUMMARY": str(summary),
        }
        stdout = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(stdout):
            code = cli.main(["agent", "--repo", str(self.root), "--out", str(out)])
        self.assertEqual(code, 0)
        result = (out / "result.json").read_text()
        self.assertIn("exit code 4", result)
        for text in (stdout.getvalue(), result, summary.read_text()):
            self.assertNotIn("fake-deploy-token-0123456789", text)
            # Setup never sees the agent's credential.
            self.assertIn("key ***, agent []", text)
        self.assertIn("### NexKit implement: error", summary.read_text())

    def test_a_round_on_an_edited_issue_runs_no_setup_and_no_agent(self):
        out = self.root / "out"
        out.mkdir()
        (out / "context.json").write_text(json.dumps({"untrusted": "@bob edited it"}))
        env = {"NEXKIT_DECISION": json.dumps({"action": "implement", "base": "main"})}
        env["NEXKIT_CONFIG"] = (self.root / "repo/.nexkit/config.json").read_text()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("nexkit.checks.setup") as setup,
            mock.patch("nexkit.agent.run_stage") as run_stage,
            mock.patch("builtins.print"),
        ):
            code = cli.main(["agent", "--repo", str(self.root / "repo"), "--out", str(out)])
        self.assertEqual(code, 0)
        setup.assert_not_called()
        run_stage.assert_not_called()
        result = json.loads((out / "result.json").read_text())
        self.assertEqual((result["status"], result["error"]), ("untrusted", "@bob edited it"))

    def test_agent_that_raises_leaves_a_redacted_error(self):
        out = self.root / "out"
        out.mkdir()
        (out / "context.json").write_text("{}")
        summary = self.root / "summary.md"
        env = {
            "NEXKIT_DECISION": json.dumps({"action": "review", "base": "main"}),
            "NEXKIT_CONFIG": json.dumps(nexkit.config.validate({"agents": CLAUDE})),
            "CLAUDE_CODE_OAUTH_TOKEN": "fake-oauth-token-0123456789",
            "GITHUB_STEP_SUMMARY": str(summary),
        }
        error = RuntimeError("git fetch failed for fake-oauth-token-0123456789@github.com")
        stdout = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("nexkit.agent.run_stage", side_effect=error),
            contextlib.redirect_stdout(stdout),
        ):
            code = cli.main(
                ["agent", "--stage", "review", "--repo", str(self.root), "--out", str(out)]
            )
        self.assertEqual(code, 0)
        result = json.loads((out / "result.json").read_text())
        self.assertEqual(result["status"], "error")
        self.assertEqual(
            result["error"], "NexKit stopped on RuntimeError: git fetch failed for ***@github.com"
        )
        for text in (stdout.getvalue(), summary.read_text()):
            self.assertNotIn("fake-oauth-token-0123456789", text)
        self.assertIn("### NexKit review: error", summary.read_text())

    def test_agent_setup_gets_the_base_commit(self):
        repos = GitRepos()
        self.addCleanup(repos.cleanup)
        repo = repos.clone("agent")  # implement starts on the base branch itself
        cfg = nexkit.config.validate(
            {"agents": CLAUDE, "setup": ['echo "base=$NEXKIT_BASE_SHA"; exit 4']}
        )
        out = self.root / "out"
        out.mkdir()
        (out / "context.json").write_text("{}")
        env = {
            "NEXKIT_DECISION": json.dumps({"action": "implement", "base": "main"}),
            "NEXKIT_CONFIG": json.dumps(cfg),
            "GITHUB_STEP_SUMMARY": str(self.root / "summary.md"),
        }
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            cli.main(["agent", "--repo", str(repo), "--out", str(out)])
        result = json.loads((out / "result.json").read_text())
        self.assertIn(f"base={git(repo, 'rev-parse', 'HEAD')}", result["error"])

    def test_carry_says_whether_the_approved_review_holds_for_the_new_head(self):
        repos = GitRepos()
        self.addCleanup(repos.cleanup)
        approved = repos.push_commit("dev", "nexkit/issue-5", {"calc.py": "x\n"}, "Fix").strip()
        repos.push_commit("base", "main", {"other.py": "y\n"}, "Move main")
        repo = repos.clone("review")
        git(repo, "checkout", "-q", "nexkit/issue-5")
        git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "origin/main")
        out = self.root / "out"
        for approval, carried in ((approved, "true"), ("f" * 40, "false")):
            self.output.unlink(missing_ok=True)
            env = {
                "NEXKIT_DECISION": json.dumps({"base": "main", "carry_from": approval}),
                "GITHUB_OUTPUT": str(self.output),
            }
            shutil.rmtree(out, ignore_errors=True)
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["carry", "--repo", str(repo), "--out", str(out)]), 0)
            self.assertEqual(self.outputs()["carried"], carried)
            record = json.loads((out / "carry.json").read_text())
            self.assertEqual((record["from"], record["carried"]), (approval, carried == "true"))
            if carried == "true":
                result = json.loads((out / "result.json").read_text())
                self.assertEqual((result["status"], result["carried"]), ("carried", approved))
            else:
                # The review agent writes this round's result.
                self.assertFalse((out / "result.json").exists())
                self.assertIn("is not a merge of `main`", record["why"])

    def test_checks_get_the_merge_base_only_when_it_is_known(self):
        repos = GitRepos()
        self.addCleanup(repos.cleanup)
        fork = git(repos.root / "seed", "rev-parse", "HEAD")
        repos.push_commit("dev", "nexkit/issue-5", {"a.txt": "a\n"}, "A")
        repos.push_commit("dev", "main", {"b.txt": "b\n"}, "B")
        repo = repos.clone("verify")
        git(repo, "checkout", "-q", "nexkit/issue-5")
        cfg = nexkit.config.validate(
            {
                "agents": CLAUDE,
                "checks": [{"name": "base", "run": 'echo "${NEXKIT_BASE_SHA-unset}"'}],
            }
        )
        for base, seen in (("main", fork), ("gone", "unset")):
            env = {
                "NEXKIT_DECISION": json.dumps({"action": "review", "base": base}),
                "NEXKIT_CONFIG": json.dumps(cfg),
                "NEXKIT_BASE_SHA": "stale",
            }
            stdout = io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(stdout):
                cli.main(["checks", "--repo", str(repo), "--out", str(self.root / "out")])
            checks = json.loads((self.root / "out" / "checks.json").read_text())
            self.assertEqual(checks[0]["output"].strip(), seen)
        self.assertIn("NEXKIT_BASE_SHA is not set", stdout.getvalue())

    def test_a_fix_round_gets_the_last_commit_whose_checks_passed(self):
        repos = GitRepos()
        self.addCleanup(repos.cleanup)
        passed = repos.push_commit("dev", "nexkit/issue-5", {"a.txt": "a\n"}, "Round 1")
        failed = repos.push_commit("dev", "nexkit/issue-5", {"b.txt": "b\n"}, "Round 2")
        self.gh.add_pull(6, 5, head_sha=failed)
        self.gh.round_comment(6, 1, passed, "passed")
        self.gh.round_comment(6, 2, failed, "failed")
        round_stored(
            self.gh,
            self.config(),
            5,
            6,
            failed,
            state="ready",
            attention=ACCEPT_ATTENTION,
            recentEvents=[],
            observed=None,
            rounds={"started": 2},
        )
        event = {
            "action": "created",
            "issue": {"number": 6, "pull_request": {}},
            "comment": {"id": 3, "body": "/nexkit fix", "user": {"login": "alice"}},
        }
        decision = self.run_route("issue_comment", event)["decision"]
        self.assertEqual(json.loads(decision)["verified_sha"], passed)

        seen = 'echo "${NEXKIT_VERIFIED_SHA-unset}"'
        cfg = nexkit.config.validate(
            {
                "agents": CLAUDE,
                "setup": [f"{seen} > setup.txt"],
                "checks": [{"name": n, "run": f"cat setup.txt; {seen}"} for n in ("unit", "e2e")],
            }
        )
        env = {
            "NEXKIT_DECISION": decision,
            "NEXKIT_CONFIG": json.dumps(cfg),
            "NEXKIT_VERIFIED_SHA": "stale",
            "GITHUB_STEP_SUMMARY": str(self.root / "summary.md"),
        }
        # The agent job: setup, then the agent, which may run the checks itself.
        agent_repo = repos.clone("agent")
        git(agent_repo, "checkout", "-q", "nexkit/issue-5")
        out = self.root / "agent-out"
        out.mkdir()
        (out / "context.json").write_text(json.dumps(CONTEXT))
        claude = FakeClaude(self.tmp.name)
        self.addCleanup(claude.restore)
        claude.configure(result=FIX_DONE, write={"calc.py": "# fixed\n"})
        path = f"{claude.dir}{os.pathsep}{os.environ['PATH']}"
        with (
            mock.patch.dict(os.environ, {**env, "PATH": path}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.main(["agent", "--repo", str(agent_repo), "--out", str(out)])
        self.assertEqual(json.loads((out / "result.json").read_text())["status"], "done")
        self.assertEqual((agent_repo / "setup.txt").read_text().strip(), passed)
        self.assertEqual(claude.call()["verified_sha"], passed)

        # The verify job, on the round's new commit.
        verify_repo = repos.clone("verify")
        git(verify_repo, "checkout", "-q", "nexkit/issue-5")
        stdout = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(stdout):
            cli.main(["checks", "--repo", str(verify_repo), "--out", str(self.root / "out")])
        checks = json.loads((self.root / "out" / "checks.json").read_text())
        self.assertEqual([c["output"].split() for c in checks], [[passed, passed]] * 2)
        self.assertIn(f"NEXKIT_VERIFIED_SHA={passed}", stdout.getvalue())

    def test_a_fix_round_gets_the_result_files_of_the_failing_checks(self):
        repos = GitRepos()
        self.addCleanup(repos.cleanup)
        head = repos.push_commit("dev", "nexkit/issue-5", {"a.txt": "a\n"}, "Round 1")
        self.gh.add_pull(6, 5, head_sha=head)
        run = (
            "mkdir -p test-results && printf 'select failed ghp_%036d\\n' 0 "
            "> test-results/e2e.log; exit 1"
        )
        cfg = nexkit.config.validate(
            {
                "agents": CLAUDE,
                "checks": [{"name": "e2e", "run": run, "results": ["test-results", "missing"]}],
            }
        )
        quiet = contextlib.redirect_stdout(io.StringIO())
        # The verify job of the round whose checks failed.
        verify_repo = repos.clone("verify")
        git(verify_repo, "checkout", "-q", "nexkit/issue-5")
        artifact = self.root / "verify-out"
        env = {
            "NEXKIT_DECISION": json.dumps({"action": "review", "base": "main"}),
            "NEXKIT_CONFIG": json.dumps(cfg),
            "GITHUB_STEP_SUMMARY": str(self.root / "verify-summary.md"),
        }
        with mock.patch.dict(os.environ, env), quiet:
            cli.main(["checks", "--repo", str(verify_repo), "--out", str(artifact)])
        self.assertIn("e2e: missing", (self.root / "verify-summary.md").read_text())
        # Its report keeps the checks and the run that holds their files in the state.
        state = empty_state(5)
        checks = json.loads((artifact / "checks.json").read_text())
        state["feedback"] = {"head": head, "checks": checks, "run_id": 4242}
        self.gh.comment(6, render_state(state))
        self.round_opened(6, head)

        event = {
            "action": "created",
            "issue": {"number": 6, "pull_request": {}},
            "comment": {"id": 3, "body": "/nexkit fix", "user": {"login": "alice"}},
        }
        decision = self.run_route("issue_comment", event)["decision"]
        self.assertEqual(json.loads(decision)["results_run"], 4242)
        # The agent job downloads that run's artifact into RUNNER_TEMP, outside the checkout.
        downloaded = self.root / "runner-temp" / "nexkit-checks"
        shutil.copytree(artifact, downloaded)
        out = self.root / "agent-out"
        env = {
            "NEXKIT_DECISION": decision,
            "NEXKIT_CONFIG": json.dumps(cfg),
            "GITHUB_STEP_SUMMARY": str(self.root / "summary.md"),
        }
        with mock.patch.dict(os.environ, env), quiet:
            cli.main(["context", "--out", str(out), "--results", str(downloaded)])
        agent_repo = repos.clone("agent")
        git(agent_repo, "checkout", "-q", "nexkit/issue-5")
        claude = FakeClaude(self.tmp.name)
        self.addCleanup(claude.restore)
        claude.configure(result=FIX_DONE, write={"calc.py": "# fixed\n"})
        path = f"{claude.dir}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {**env, "PATH": path}), quiet:
            cli.main(["agent", "--repo", str(agent_repo), "--out", str(out)])
        self.assertEqual(json.loads((out / "result.json").read_text())["status"], "done")

        prompt = claude.call()["prompt"]
        folder = (downloaded / "results").resolve()
        self.assertIn(f"NexKit downloaded them to `{folder}`, outside the working tree", prompt)
        self.assertIn(f"- Failing check `e2e` (`{run}`): `{folder}/e2e/`", prompt)
        self.assertIn("  - `test-results/`: a folder with 1 file\n", prompt)
        self.assertNotIn("`missing`", prompt)
        kept = folder / "e2e/test-results/e2e.log"
        self.assertEqual(kept.read_text(), "select failed ***\n")
        self.assertFalse(kept.is_relative_to(agent_repo.resolve()))
        self.assertNotIn("test-results", claude.call()["files"])


class WatchOfSentRunsTests(unittest.TestCase):
    """The jobs that send dispatches check what they sent, and a run lost twice fails them."""

    COMMANDS = (
        ("maintain", ["maintain"], "nexkit.maintain.maintain", []),
        ("report", ["report", "--artifacts", "artifacts"], "nexkit.report.report", {}),
        ("finish", ["finish"], "nexkit.autopilot.after_unreported", []),
    )

    def setUp(self):
        self.gh = FakeGitHub()
        env = {"NEXKIT_DEFAULT_BRANCH": "main", "NEXKIT_NEEDS": "{}", "GITHUB_RUN_ID": "9"}
        for patcher in (
            mock.patch.object(cli, "_gh", return_value=self.gh),
            mock.patch.object(cli, "_decision", return_value={}),
            mock.patch.object(cli, "_config", return_value={}),
            mock.patch.dict(os.environ, env),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_command(self, argv, target, result, watch):
        out = io.StringIO()
        with (
            mock.patch(target, return_value=result),
            mock.patch("nexkit.dispatches.watch", watch),
            contextlib.redirect_stdout(out),
        ):
            try:
                code = cli.main(argv)
            except dispatches.Lost:
                code = "lost"
        return out.getvalue(), code

    def test_each_job_that_sends_runs_the_check_after_its_work(self):
        for name, argv, target, result in self.COMMANDS:
            with self.subTest(command=name):
                watch = mock.Mock(return_value=["a run was sent once more"])
                out, code = self.run_command(argv, target, result, watch)
                self.assertEqual(code, 0)
                watch.assert_called_once_with(self.gh, cfg={})
                self.assertIn("a run was sent once more", out)

    def test_a_run_lost_twice_fails_the_job_and_prints_what_the_check_logged(self):
        for name, argv, target, result in self.COMMANDS:
            with self.subTest(command=name):
                error = dispatches.Lost("an outage of GitHub Actions")
                error.lines = ["a line of the check"]
                out, code = self.run_command(argv, target, result, mock.Mock(side_effect=error))
                self.assertEqual(code, "lost")
                self.assertIn("a line of the check", out)

    def test_the_wait_of_a_waiting_run_runs_no_check(self):
        watch = mock.Mock(return_value=[])
        with (
            mock.patch("nexkit.maintain.wait_for_paused"),
            mock.patch("nexkit.dispatches.watch", watch),
            mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": ""}),
        ):
            self.assertEqual(cli.main(["maintain", "--wait"]), 0)
        watch.assert_not_called()


class ReportWaitCommandTests(unittest.TestCase):
    """`nexkit report-wait`, the step that waits for the rate limit that stopped `report`."""

    NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "output.txt"
        self.summary = self.root / "summary.md"
        self.slept = []
        real = autopilot.wait_for_rate_limit
        for patcher in (
            mock.patch.dict(
                os.environ,
                {"GITHUB_OUTPUT": str(self.output), "GITHUB_STEP_SUMMARY": str(self.summary)},
            ),
            mock.patch.object(
                autopilot,
                "wait_for_rate_limit",
                lambda: real(now=lambda tz: self.NOW, sleep=self.slept.append),
            ),
            mock.patch.object(cli, "_gh", side_effect=AssertionError("no GitHub client")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)

    def record(self, reset):
        autopilot.record_rate_limit(GitHubError(403, "API rate limit exceeded", reset), ".")

    def run_command(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["report-wait"])
        return code, out.getvalue()

    def test_it_is_a_pipeline_command(self):
        parser = cli.build_parser()
        action = next(a for a in parser._actions if a.dest == "command")
        helps = {choice.dest: choice.help for choice in action._choices_actions}
        self.assertTrue(helps["report-wait"].startswith("(pipeline)"))

    def test_a_reset_within_the_cap_waits_and_reports_it(self):
        self.record(self.NOW + timedelta(minutes=30))
        code, printed = self.run_command()
        self.assertEqual(code, 0)
        self.assertEqual(self.slept, [30 * 60 + 1])
        self.assertIn("GitHub's API rate limit", printed)
        self.assertIn("12:30:00 UTC", printed)
        self.assertIn("12:30:00 UTC", self.summary.read_text())
        self.assertRegex(self.output.read_text(), r"waited<<(\w+)\ntrue\n\1\n")
        self.assertTrue((self.root / "nexkit-rate-limit" / "limit.json").exists())

    def test_a_reset_past_the_cap_fails_and_keeps_the_record(self):
        self.record(self.NOW + timedelta(minutes=70))
        code, printed = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("a sweep handles", printed)
        self.assertEqual(self.slept, [])
        self.assertFalse(self.output.exists())
        self.assertTrue((self.root / "nexkit-rate-limit" / "limit.json").exists())

    def test_no_reset_and_no_record_fail_without_waiting(self):
        self.assertEqual(self.run_command()[0], 1)
        self.record(None)
        self.assertEqual(self.run_command()[0], 1)
        self.assertEqual(self.slept, [])
        self.assertFalse(self.output.exists())
        self.assertTrue((self.root / "nexkit-rate-limit" / "limit.json").exists())


class UsageLineTests(unittest.TestCase):
    """The line that a pipeline command prints of what it spent of GitHub's rate limit."""

    HEADERS = {
        "x-ratelimit-resource": "core",
        "x-ratelimit-remaining": "4999",
        "x-ratelimit-reset": "1796565720",
    }

    def run_command(self, name, spend=True, fail=False, flags=()):
        """The output and code of `cli.main([name])`, whose command makes one read."""

        def command(args):
            if spend:
                GitHub(repository="acme/app", token="t").request("GET", "/x")
            if fail:
                raise RuntimeError("boom")
            return 0

        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = b"{}"
        answer.__enter__.return_value.headers = self.HEADERS
        out = io.StringIO()
        with (
            mock.patch(f"nexkit.cli.cmd_{name}", command),
            mock.patch("nexkit.github.urlopen", return_value=answer),
            contextlib.redirect_stdout(out),
        ):
            try:
                code = cli.main([name, *flags])
            except RuntimeError:
                code = "raised"
        return out.getvalue(), code

    def test_a_pipeline_command_ends_with_its_calls_between_stop_commands_markers(self):
        out, code = self.run_command("finish")
        self.assertEqual(code, 0)
        match = re.fullmatch(r"::stop-commands::(\w+)\n(.+)\n::\1::\n", out, re.DOTALL)
        self.assertTrue(match, out)
        self.assertEqual(
            match.group(2),
            "GitHub API: 1 call spent; core: 4999 left, resets 14:02 UTC."
            "\nGitHub API calls by kind: 1 GET x.",
        )

    def test_the_line_is_printed_when_the_command_fails(self):
        out, code = self.run_command("finish", fail=True)
        self.assertEqual(code, "raised")
        self.assertIn("1 call spent", out)

    def test_a_command_that_called_nothing_prints_no_line(self):
        self.assertEqual(self.run_command("finish", spend=False), ("", 0))

    LOADED = "Loaded the saved reads of sweep run 900."

    def run_sweep(self, answers):
        """The output of a `maintain` sweep over a real client, whose work reads one URL twice
        and sends a GraphQL query when there are more than two `answers`, which `urlopen`
        gives in order."""
        queue = list(answers)

        def opened(req, timeout=None):
            answer = queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        def work(gh, decision, cfg, **kwargs):
            gh.request("GET", "/repos/acme/app/issues/5/comments")
            gh.request("GET", "/repos/acme/app/issues/5/comments")
            if len(answers) > 2:
                gh.graphql("query OpenWork { x }", {})
            return []

        out = io.StringIO()
        with (
            mock.patch("nexkit.cli._gh", lambda: GitHub(repository="acme/app", token="t")),
            mock.patch(
                "nexkit.cli._decision", return_value={"action": "maintain", "task": "sweep"}
            ),
            mock.patch("nexkit.cli._config", return_value={}),
            mock.patch("nexkit.dispatches.watch", return_value=[]),
            mock.patch("nexkit.maintain.maintain", work),
            # The artifact lookup has its own tests, and makes calls of its own.
            mock.patch("nexkit.sweepreads.load", return_value=self.LOADED),
            mock.patch.dict(os.environ, {"NEXKIT_DEFAULT_BRANCH": "main"}),
            mock.patch("nexkit.github.urlopen", side_effect=opened),
            contextlib.redirect_stdout(out),
        ):
            code = cli.main(["maintain"])
        self.assertEqual(code, 0)
        # The line of the lookup comes first, between stop-commands markers of its own.
        first = rf"::stop-commands::(\w+)\n{re.escape(self.LOADED)}\n::\1::\n"
        found = re.match(first, out.getvalue())
        self.assertTrue(found, out.getvalue())
        return out.getvalue()[found.end() :]

    def test_a_maintain_sweep_prints_its_calls_by_kind_after_the_usage_line(self):
        def answer(body, headers=()):
            found = mock.MagicMock()
            found.__enter__.return_value.read.return_value = body
            found.__enter__.return_value.headers = {**self.HEADERS, **dict(headers)}
            found.__enter__.return_value.status = 200
            return found

        out = self.run_sweep(
            [
                answer(b"[]", {"ETag": '"a"'}),
                answer(b"[]", {"ETag": '"b"'}),
                answer(b'{"data": {}}'),
            ]
        )
        match = re.fullmatch(r"::stop-commands::(\w+)\n(.+)\n::\1::\n", out, re.DOTALL)
        self.assertTrue(match, out)
        self.assertEqual(
            match.group(2),
            "GitHub API: 3 calls spent; core: 4999 left, resets 14:02 UTC."
            "\nGitHub API calls by kind: 2 GET issues/{n}/comments, 1 POST graphql OpenWork.",
        )

    def sweep_with_file(self, work, task="sweep", load=None, alerts=False, urlopen=None):
        """(code or the error, the output, the file's JSON or None, the requests sent) of a
        `maintain` command whose `work` runs in place of `maintain.maintain`, with
        NEXKIT_SWEEP_READS set. `load` is the lookup's answer; without one the real lookup runs."""
        sent = []

        def answer(req, timeout=None):
            sent.append(req.full_url)
            if urlopen:
                return urlopen(req)
            found = mock.MagicMock()
            found.__enter__.return_value.read.return_value = b"[]"
            found.__enter__.return_value.headers = {**self.HEADERS, "ETag": f'"{len(sent)}"'}
            found.__enter__.return_value.status = 200
            return found

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "reads.json"
            env = {"NEXKIT_DEFAULT_BRANCH": "main", "NEXKIT_SWEEP_READS": str(path)}
            if alerts:
                env["NEXKIT_ALERTS_TOKEN"] = "alerts"
            patches = [
                mock.patch("nexkit.cli._gh", lambda: GitHub(repository="acme/app", token="t")),
                mock.patch("nexkit.cli._decision", return_value={"task": task}),
                mock.patch("nexkit.cli._config", return_value={}),
                mock.patch("nexkit.dispatches.watch", return_value=[]),
                mock.patch("nexkit.maintain.maintain", work),
                mock.patch.dict(os.environ, env),
                mock.patch("nexkit.github.urlopen", side_effect=answer),
                contextlib.redirect_stdout(out),
            ]
            if load:
                patches.append(mock.patch("nexkit.sweepreads.load", return_value=load))
            with contextlib.ExitStack() as stack:
                for patch in patches:
                    stack.enter_context(patch)
                try:
                    code = cli.main(["maintain"])
                except RuntimeError as exc:
                    code = exc
            saved = json.loads(path.read_text()) if path.exists() else None
        return code, out.getvalue(), saved, sent

    def test_a_maintain_sweep_saves_its_reads_when_the_variable_is_set(self):
        def work(gh, decision, cfg, **kwargs):
            gh.request("GET", "/repos/acme/app/issues/5/comments")
            return []

        code, out, saved, _ = self.sweep_with_file(work, load=self.LOADED)
        self.assertEqual(code, 0)
        self.assertEqual(
            list(saved["reads"]), ["https://api.github.com/repos/acme/app/issues/5/comments"]
        )
        self.assertIn("Saved the sweep's reads for the next sweep.", out)

    def test_a_maintain_sweep_that_fails_still_saves_its_reads_and_raises_its_error(self):
        def work(gh, decision, cfg, **kwargs):
            gh.request("GET", "/repos/acme/app/issues/5/comments")
            raise RuntimeError("boom")

        code, out, saved, _ = self.sweep_with_file(work, load=self.LOADED)
        self.assertEqual(str(code), "boom")
        self.assertEqual(len(saved["reads"]), 1)
        self.assertIn("Saved the sweep's reads", out)

    def test_the_alerts_client_reads_are_never_saved(self):
        def work(gh, decision, cfg, **kwargs):
            gh.request("GET", "/repos/acme/app/issues/5/comments")
            kwargs["alerts"].request("GET", "/repos/acme/app/issues/7")
            return []

        code, _, saved, _ = self.sweep_with_file(work, load=self.LOADED, alerts=True)
        self.assertEqual(code, 0)
        self.assertEqual(
            list(saved["reads"]), ["https://api.github.com/repos/acme/app/issues/5/comments"]
        )

    def test_a_failed_save_is_a_line_and_keeps_the_sweeps_result(self):
        def work(gh, decision, cfg, **kwargs):
            return ["swept"]

        with mock.patch("nexkit.github.GitHub.save_reads", side_effect=OSError("disk full")):
            code, out, _, _ = self.sweep_with_file(work, load=self.LOADED)
        self.assertEqual(code, 0)
        self.assertIn("swept", out)
        self.assertIn("Could not save the sweep's reads: disk full", out)

    def test_a_failed_save_does_not_hide_the_error_of_the_sweep(self):
        def work(gh, decision, cfg, **kwargs):
            raise RuntimeError("boom")

        with mock.patch("nexkit.github.GitHub.save_reads", side_effect=OSError("disk full")):
            code, out, _, _ = self.sweep_with_file(work, load=self.LOADED)
        self.assertEqual(str(code), "boom")
        self.assertIn("disk full", out)

    def test_a_sweep_still_runs_when_the_artifact_lookup_fails(self):
        ran = []

        def work(gh, decision, cfg, **kwargs):
            ran.append(decision["task"])
            return ["swept"]

        def refuse(req):
            raise HTTPError(req.full_url, 404, "Not Found", self.HEADERS, io.BytesIO(b"{}"))

        code, out, saved, sent = self.sweep_with_file(work, urlopen=refuse)
        self.assertEqual(code, 0)
        self.assertEqual(ran, ["sweep"])
        self.assertEqual(len(sent), 1)
        self.assertIn("/actions/artifacts?", sent[0])
        self.assertIn("Could not load the saved reads of an earlier sweep", out)
        self.assertIn("swept", out)
        self.assertIsNotNone(saved)

    def test_a_task_other_than_a_sweep_neither_looks_for_the_artifact_nor_saves(self):
        def work(gh, decision, cfg, **kwargs):
            gh.request("GET", "/repos/acme/app/issues/5/comments")
            return []

        code, out, saved, sent = self.sweep_with_file(work, task="step")
        self.assertEqual(code, 0)
        self.assertIsNone(saved)
        self.assertEqual(len(sent), 1)
        self.assertNotIn("actions/artifacts", sent[0])
        self.assertNotIn("saved reads", out)

    def test_a_job_whose_only_calls_were_answered_304_prints_no_kinds_line(self):
        def command(args):
            gh = GitHub(repository="acme/app", token="t")
            # What an earlier read of the same URL left, so that this one is conditional.
            gh._etags[f"{gh.api_url}/x"] = ('"a"', b"{}")
            gh.request("GET", "/x")
            return 0

        unchanged = HTTPError(
            "https://api.github.com/x", 304, "Not Modified", self.HEADERS, io.BytesIO()
        )
        out = io.StringIO()
        with (
            mock.patch("nexkit.cli.cmd_finish", command),
            mock.patch("nexkit.github.urlopen", side_effect=unchanged),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(cli.main(["finish"]), 0)
        self.assertIn("0 calls spent, 1 more answered 304", out.getvalue())
        self.assertNotIn("by kind", out.getvalue())

    def test_a_local_command_prints_no_line(self):
        self.assertEqual(self.run_command("status", flags=("--own-release",)), ("", 0))


class InstallAgentsTests(unittest.TestCase):
    def test_installs_each_runtime_the_config_uses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "path"
            env = {
                "NEXKIT_CONFIG": json.dumps(nexkit.config.validate({"agents": CLAUDE})),
                "GITHUB_PATH": str(path),
            }
            with (
                mock.patch.dict(os.environ, env),
                mock.patch("subprocess.run") as run,
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(cli.main(["install-agents"]), 0)
            commands, bin_dir = RUNTIMES["claude-code"].install()
            self.assertEqual([c.args[0] for c in run.call_args_list], commands)
            self.assertEqual(run.call_args.kwargs, {"cwd": Path.home(), "check": True})
            self.assertEqual(path.read_text(), f"{bin_dir}\n")
        self.assertIn(f"Installing claude-code {nexkit.CLAUDE_CODE}", stdout.getvalue())
        self.assertEqual(commands[0][-1], nexkit.CLAUDE_CODE)

    def _install_with(self, side_effect):
        env = {"NEXKIT_CONFIG": json.dumps(nexkit.config.validate({"agents": CLAUDE}))}
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("subprocess.run", side_effect=side_effect) as run,
            mock.patch("time.sleep") as sleep,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            try:
                result = cli.main(["install-agents", "--runtime", "claude-code"])
            except subprocess.CalledProcessError:
                result = "failed"
        return result, run, sleep, stderr.getvalue()

    def test_tries_a_failed_install_again(self):
        failure = subprocess.CalledProcessError(1, "x")
        result, run, sleep, stderr = self._install_with([failure, mock.DEFAULT])
        self.assertEqual(result, 0)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(sleep.call_args_list, [mock.call(10)])
        self.assertIn("exit status 1", stderr)
        self.assertIn("in 10 seconds", stderr)

    def test_fails_when_every_install_fails(self):
        failure = subprocess.CalledProcessError(1, "x")
        result, run, sleep, _ = self._install_with(failure)
        self.assertEqual(result, "failed")
        self.assertEqual(run.call_count, 3)
        self.assertEqual(sleep.call_args_list, [mock.call(10), mock.call(30)])


class SupportedVersionTests(unittest.TestCase):
    """The workflows, NexKit's composite actions and the caller template use the tested versions.
    The workflows and actions repeat the runner and Python as copies of the pins. The caller
    template repeats only the runner: its `item` job gets Python from the `item` action. The
    Claude Code pin has one source. Comments count too: any runner or Python version written in
    a file must be the pin."""

    def test_workflows_use_the_tested_versions(self):
        wanted_python = ".".join(map(str, nexkit.PYTHON))
        template = ROOT / "nexkit/templates/workflow.yml"
        # cache/action.yml runs in users' own workflows, so its Python is a copy of the pin too.
        actions = sorted({*ROOT.glob("*/action.yml"), *ROOT.glob(".github/actions/*/action.yml")})
        self.assertIn(ROOT / "cache/action.yml", actions)
        paths = [*sorted((ROOT / ".github/workflows").glob("*.yml")), *actions, template]
        for path in paths:
            text = path.read_text()
            name = path.relative_to(ROOT)
            # nexkit.yml, NexKit's own caller, only calls pipeline.yml, so it has no runner.
            self.assertLessEqual(set(re.findall(r"runs-on: (\S+)", text)), {nexkit.RUNNER}, name)
            self.assertLessEqual(
                set(re.findall(r'python-version: "([^"]+)"', text)), {wanted_python}, name
            )
            # Comments name the runner and Python too, so every written version is checked.
            self.assertLessEqual(set(re.findall(r"ubuntu-\d+\.\d+", text)), {nexkit.RUNNER}, name)
            self.assertLessEqual(set(re.findall(r"Python (\d+\.\d+)", text)), {wanted_python}, name)
            # Every setup-python step names the pinned Python, so no step falls back to another.
            self.assertEqual(
                text.count("actions/setup-python@"),
                len(re.findall(rf'python-version: "{re.escape(wanted_python)}"', text)),
                name,
            )
            self.assertNotIn("python3 ", text, name)
            # Runtime versions are read from nexkit/__init__.py, never repeated.
            for runtime in RUNTIMES.values():
                self.assertNotIn(runtime.version, text, name)
        # The template is what `nexkit init` installs, so it must name the runner.
        text = template.read_text()
        self.assertEqual(set(re.findall(r"runs-on: (\S+)", text)), {nexkit.RUNNER})
        # Its `item` job runs NexKit through the item action, which names the Python.
        self.assertNotIn("python-version", text)
        action = (ROOT / "item/action.yml").read_text()
        self.assertEqual(set(re.findall(r'python-version: "([^"]+)"', action)), {wanted_python})

    def test_pyproject_declares_the_minimum_python(self):
        text = (ROOT / "pyproject.toml").read_text()
        major, minor = nexkit.PYTHON
        self.assertIn(f'requires-python = ">={major}.{minor}"', text)
        self.assertIn(f'target-version = "py{major}{minor}"', text)

    def test_older_python_versions_are_refused(self):
        self.assertTrue(nexkit.python_supported((*nexkit.PYTHON, 7, "final", 0)))
        self.assertTrue(nexkit.python_supported((3, 14, 0, "final", 0)))
        self.assertFalse(nexkit.python_supported((3, 11, 9, "final", 0)))
        with mock.patch.object(cli.sys, "version_info", (3, 11, 9, "final", 0)):
            self.assertEqual(cli.main(["--version"]), 2)


def jobs_of(text):
    """Each job of a workflow's text, by name, with its lines."""
    body = text.split("\njobs:\n", 1)[1]
    return dict(re.findall(r"^  ([\w-]+):\n((?:    .*\n|\n)*)", body, re.M))


def permissions_of(job):
    block = re.search(r"^    permissions:\n((?:      .*\n)+)", job, re.M)
    return dict(re.findall(r"^      ([\w-]+): (\w+)", block.group(1), re.M))


class WorkflowSafetyTests(unittest.TestCase):
    """Credential separation is the pipeline's core safety property; keep it explicit."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github/workflows/pipeline.yml").read_text()
        cls.jobs = jobs_of(cls.text)
        # What pipeline.yml says in the call of these two, and the job that runs.
        cls.calls = {name: cls.jobs[name] for name in ("agent", "review")}
        for name in cls.calls:
            nested = (ROOT / f".github/workflows/pipeline-{name}.yml").read_text()
            cls.jobs[name] = nested.split("\njobs:\n", 1)[1]

    def test_every_job_waits_for_route_which_takes_the_items_events(self):
        # `nexkit route` calls `host.take` before anything else (`cli._take`), so a job that
        # needs `route`, directly or through other jobs, runs only after a run took the events.
        text_jobs = jobs_of(self.text)
        needs = {}
        for name, body in text_jobs.items():
            found = re.search(r"^    needs: (\[.*\]|\w+)$", body, re.M)
            needs[name] = set(re.findall(r"\w+", found.group(1))) if found else set()
        self.assertEqual(needs["route"], set())

        def reaches(name, seen=()):
            return "route" in needs[name] or any(
                reaches(other, (*seen, name)) for other in needs[name] if other not in seen
            )

        for name in text_jobs:
            if name != "route":
                self.assertTrue(reaches(name), f"{name} does not need route")

    def test_jobs(self):
        self.assertEqual(
            list(self.jobs),
            [
                "route",
                "agent",
                "publish",
                "shards",
                "verify",
                "combine",
                "review",
                "report",
                "maintain",
                "finish",
            ],
        )

    def test_a_push_to_a_pull_requests_branch_checks_out_nothing_of_it(self):
        """The `pull_request_target` event runs with the repository's secrets, so no job that
        it starts may check out or run what was pushed: only `route` and `maintain` run, and
        they check out NexKit's code and the default branch's `.nexkit`."""
        jobs = jobs_of(self.text)
        for action, expected in (("maintain", {"route", "maintain"}), ("none", {"route"})):
            with self.subTest(action):
                outputs = {
                    "route": {
                        "action": action,
                        "head": "",
                        "skip_verify": "",
                        "count_shards": "",
                        "parallel_checks": "",
                    }
                }
                needs = {}
                ran = set()
                for name, body in jobs.items():
                    found = re.search(r"^    needs: (\[.*\]|\w+)$", body, re.M)
                    needs[name] = re.findall(r"\w+", found.group(1)) if found else []
                    given = re.search(r"^    if: (?:>-\n((?:      .*\n)+)|(.*)\n)", body, re.M)
                    condition = given and (given.group(1) or given.group(2))
                    context = {
                        "needs": {
                            need: {
                                "result": "success" if need in ran else "skipped",
                                "outputs": outputs.get(need, {}),
                            }
                            for need in needs[name]
                        }
                    }
                    waits = all(need in ran for need in needs[name])
                    if condition is None:
                        runs = waits
                    elif "always()" in condition:
                        runs = bool(evaluate(condition, context))
                    else:
                        runs = waits and bool(evaluate(condition, context))
                    if runs:
                        ran.add(name)
                self.assertEqual(ran, expected)
                for name in ran:
                    for step in jobs[name].split("\n      - ")[1:]:
                        if "actions/checkout@" not in step:
                            continue
                        self.assertNotIn("persist-credentials: true", step, name)
                        nexkits = "repository: ${{ inputs.nexkit_repository }}" in step
                        base = (
                            "ref: ${{ github.event.repository.default_branch }}" in step
                            and "sparse-checkout: .nexkit\n" in step
                        )
                        self.assertTrue(nexkits or base, (name, step))

    def test_route_hands_a_push_only_to_maintain_or_nothing(self):
        gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(11, 5)
        gh.add_pull(12, 5, repo="someone/fork")
        closed = {**gh.pulls[11], "state": "closed"}
        for pull, action in (
            (gh.pulls[11], "synchronize"),
            (gh.pulls[12], "synchronize"),
            (closed, "synchronize"),
            (gh.pulls[11], "opened"),
        ):
            event = {"action": action, "pull_request": pull}
            decision = route.route(gh, "pull_request_target", event)
            self.assertIn(decision["action"], ("maintain", "none"))

    def test_jobs_that_run_agents_or_repository_code_cannot_write(self):
        for name in ("agent", "shards", "verify", "combine", "review"):
            self.assertNotIn(": write", self.jobs[name], name)
            self.assertNotIn("persist-credentials: true", self.jobs[name], name)
            self.assertNotIn("create-github-app-token", self.jobs[name], name)
            self.assertNotIn("github_app", self.jobs[name], name)
            self.assertNotIn("private-key", self.jobs[name], name)

    def permissions(self, name):
        return permissions_of(self.jobs[name])

    def test_jobs_that_run_agents_or_repository_code_hold_only_read_permissions(self):
        read = {"contents": "read", "issues": "read", "pull-requests": "read"}
        # `actions: read` downloads the result files of an earlier run's failing checks and
        # the evidence of the CI runs an issue names, `checks: read` their annotations.
        self.assertEqual(self.permissions("agent"), {"actions": "read", "checks": "read", **read})
        self.assertEqual(self.permissions("verify"), {"contents": "read"})
        self.assertEqual(self.permissions("shards"), {"contents": "read"})
        # `actions: read`: the times of the run and of its check jobs, for the run summary.
        self.assertEqual(self.permissions("combine"), {"actions": "read", "contents": "read"})
        self.assertEqual(self.permissions("review"), read)

    def test_a_fix_round_downloads_the_result_files_outside_the_checkout(self):
        agent = self.jobs["agent"]
        step = agent.split("- name: Download check results\n", 1)[1].split("\n      - ", 1)[0]
        decision = "fromJSON(inputs.decision).results_run"
        self.assertIn(f"if: {decision}\n", step)
        self.assertIn("continue-on-error: true", step)  # an expired artifact never fails
        self.assertIn("name: nexkit-checks\n", step)
        self.assertIn("path: ${{ runner.temp }}/nexkit-checks\n", step)
        self.assertIn(f"run-id: ${{{{ {decision} }}}}\n", step)
        context = agent.split("- name: Collect issue context\n", 1)[1].split("\n      - ", 1)[0]
        self.assertIn('--results "$RUNNER_TEMP/nexkit-checks"', context)
        # The evidence of CI runs goes outside the checkout too, before the agent runs.
        self.assertIn('--evidence "$RUNNER_TEMP/nexkit-evidence"', context)
        self.assertLess(agent.index("Download check results"), agent.index("Run agent"))

    def test_a_head_that_conflicts_with_its_base_gets_no_checks_or_review(self):
        self.assertIn("conflicts: ${{ steps.publish.outputs.conflicts }}", self.jobs["publish"])
        self.assertIn("needs.publish.outputs.conflicts != 'true'", self.jobs["verify"])
        # The review runs only after verify succeeded, so it is skipped with it.
        self.assertIn("needs.verify.result == 'success'", self.calls["review"])
        with mock.patch("nexkit.cli._output") as output, mock.patch("builtins.print"):
            self.publish_outcome({"published": True, "pr": 6, "head": "c" * 40, "conflicts": ["a"]})
        self.assertEqual(output.call_args.kwargs["conflicts"], "true")
        with mock.patch("nexkit.cli._output") as output, mock.patch("builtins.print"):
            self.publish_outcome({"published": True, "pr": 6, "head": "c" * 40})
        self.assertEqual(output.call_args.kwargs["conflicts"], "")

    def publish_outcome(self, outcome):
        """Run `nexkit publish` with `publish` returning `outcome`, or raising it. Returns
        the GitHub client that `publish` got."""
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("result.json", "context.json"):
                Path(tmp, name).write_text("{}")
            env = {"NEXKIT_DECISION": "{}", "GITHUB_REPOSITORY": "acme/app"}
            given = {"side_effect": outcome} if isinstance(outcome, Exception) else {}
            with (
                mock.patch.dict(os.environ, env),
                mock.patch("nexkit.cli._config", return_value={}),
                mock.patch("nexkit.publish.publish", return_value=outcome, **given) as run,
            ):
                cli.main(["publish", "--repo", tmp, "--artifacts", tmp])
        return run.call_args.args[0]

    def test_publish_waits_longer_and_says_when_every_try_failed_on_a_server_error(self):
        from nexkit.github import GitHubError
        from nexkit.gitutil import GitError
        from nexkit.publish import WAITS

        failed = GitError("git push --quiet origin failed: HTTP 503")
        failed.transient = True
        for error, transient in (
            (failed, True),
            (GitHubError(502, "Bad Gateway"), True),
            (GitError("git push failed: [rejected] (non-fast-forward)"), False),
            (GitHubError(403, "Resource not accessible by integration"), False),
        ):
            with mock.patch("nexkit.cli._output") as output, mock.patch("builtins.print"):
                gh = self.publish_outcome(error)
            result = output.call_args.kwargs["result"]
            self.assertEqual(gh.waits, WAITS)
            self.assertFalse(result["published"])
            self.assertEqual(result.get("transient", False), transient, error)

    def test_verify_holds_no_secrets(self):
        for name in ("verify", "combine"):
            self.assertNotIn("secrets", self.jobs[name], name)
        # Verify's read-only token reaches only the fetch of the base branch's history, which
        # runs before restore and setup and leaves the token in no file or later step.
        verify = self.jobs["verify"]
        fetch = "uses: ./kit/.github/actions/fetch-history\n"
        self.assertEqual(verify.count("github.token"), 1)
        step = verify.split(fetch, 1)[1].split("\n      - ", 1)[0]
        self.assertIn("token: ${{ github.token }}", step)
        self.assertLess(verify.index(fetch), verify.index("- name: Restore caches"))
        self.assertLess(verify.index(fetch), verify.index("- name: Run setup and checks"))
        # Combine runs no repository code: its read-only token reads only the run's job
        # times, in the step that joins the results.
        combine = self.jobs["combine"]
        self.assertEqual(combine.count("github.token"), 1)
        step = combine.split("- name: Combine check results\n", 1)[1].split("\n      - ", 1)[0]
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", step)

    def test_parallel_checks_run_in_jobs_of_one_verify_matrix_on_the_published_commit(self):
        verify = self.jobs["verify"]
        # Every job of the matrix checks out the commit publish pushed, or the round's head.
        self.assertIn(
            "matrix: ${{ fromJSON(needs.shards.outputs.check_matrix || "
            "needs.route.outputs.check_matrix ||",
            verify,
        )
        self.assertIn("fail-fast: false", verify)
        self.assertIn("timeout-minutes: ${{ matrix.timeout }}", verify)
        self.assertIn("ref: ${{ needs.publish.outputs.head || needs.route.outputs.head }}", verify)
        self.assertIn('kit/cli/nexkit checks --repo repo --out out --group "$GROUP"', verify)
        self.assertIn("GROUP: ${{ matrix.group }}", verify)
        # Without parallel checks, the one job is `verify`, and its artifact `nexkit-checks`.
        self.assertIn(
            "name: ${{ matrix.group && format('verify ({0})', matrix.group) || 'verify' }}", verify
        )
        upload = verify.split("actions/upload-artifact@", 1)[1]
        self.assertIn(
            "matrix.group && format('nexkit-checks-{0}', matrix.group) || 'nexkit-checks'", upload
        )

    def test_sharded_checks_are_counted_on_the_head_without_secrets(self):
        shards = self.jobs["shards"]
        # Repository code: the head, with no token kept and no secret.
        self.assertIn("ref: ${{ needs.publish.outputs.head || needs.route.outputs.head }}", shards)
        self.assertIn("persist-credentials: false", shards)
        self.assertNotIn("secrets", shards)
        self.assertIn("needs.route.outputs.count_shards == 'true'", shards)
        self.assertIn("kit/cli/nexkit shards --repo repo", shards)
        self.assertIn("count_shards: ${{ steps.route.outputs.count_shards }}", self.jobs["route"])
        # Every job after it reads the counts; verify runs on no guess when it failed.
        for name in ("verify", "combine", "report"):
            self.assertIn(
                "NEXKIT_SHARDS: ${{ needs.shards.outputs.shards }}", self.jobs[name], name
            )
        self.assertIn("shards: ${{ needs.shards.outputs.shards }}", self.calls["review"])
        self.assertIn(
            "(needs.route.outputs.count_shards != 'true' || needs.shards.result == 'success')",
            self.jobs["verify"],
        )

    def test_only_shards_are_skipped_by_what_the_shards_job_says(self):
        from nexkit import cli

        sharded = {"name": "e2e", "run": "x", "shards": {"count": "echo 2", "max": 3}}
        cfg = {"parallel_checks": True, "checks": [{"name": "unit", "run": "y"}, sharded]}
        skipped = [{"name": "e2e-2", "since": "a" * 40}, {"name": "unit", "since": "a" * 40}]
        env = {
            "NEXKIT_DECISION": json.dumps({"action": "review"}),
            "NEXKIT_CONFIG": json.dumps(cfg),
            "NEXKIT_SHARDS": json.dumps({"counts": {"e2e": 2}, "skipped": skipped}),
        }
        with mock.patch.dict(os.environ, env):
            self.assertEqual(cli._decision()["skipped_checks"], skipped[:1])

    def test_no_verify_job_runs_when_route_skipped_every_check(self):
        self.assertIn("needs.route.outputs.skip_verify != 'true'", self.jobs["verify"])
        self.assertIn("skip_verify: ${{ steps.route.outputs.skip_verify }}", self.jobs["route"])
        # The review still runs, and reads the skipped checks from the decision.
        review = self.jobs["review"]
        self.assertIn("needs.route.outputs.skip_verify == 'true'", self.calls["review"])
        download = review.split("name: nexkit-checks", 1)[0].rsplit("- uses:", 1)[1]
        self.assertIn("inputs.verify_result != 'skipped'", download)
        self.assertIn("verify_result: ${{ needs.verify.result }}", self.calls["review"])
        # Combine passes the checks of the jobs that route left out.
        self.assertIn("NEXKIT_DECISION: ${{ needs.route.outputs.decision }}", self.jobs["combine"])

    def test_combine_joins_the_check_jobs_only_with_parallel_checks(self):
        combine = self.jobs["combine"]
        self.assertIn("needs: [route, shards, verify]", combine)
        self.assertIn(
            "(needs.shards.outputs.parallel_checks || "
            "needs.route.outputs.parallel_checks) == 'true'",
            combine,
        )
        self.assertIn("always() && needs.verify.result != 'skipped'", combine)
        self.assertIn("pattern: nexkit-checks-*\n          path: parts\n", combine)
        self.assertIn("kit/cli/nexkit combine-checks --parts parts --out out", combine)
        # It reads the run's job times with the job's read-only token.
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", combine)
        self.assertIn("name: nexkit-checks\n", combine.split("actions/upload-artifact@", 1)[1])
        # Nothing of the repository: NexKit's own code only.
        self.assertEqual(combine.count("actions/checkout@"), 1)
        self.assertIn("path: kit", combine)
        runs = re.findall(r"^\s+run: (.*)$", combine, re.M)
        for run in runs:
            self.assertTrue(
                run.startswith("${{ steps.python.outputs.python-path }} kit/cli/nexkit ")
            )
        # The review and report wait for it; the review only when it did not fail.
        self.assertIn("needs: [route, publish, shards, verify, combine]", self.calls["review"])
        self.assertIn(
            'contains(fromJSON(\'["success","skipped"]\'), needs.combine.result)',
            self.calls["review"],
        )
        self.assertIn(
            "needs: [route, agent, publish, shards, verify, combine, review]", self.jobs["report"]
        )

    def test_jobs_with_write_tokens_never_receive_model_credentials(self):
        for name in ("publish", "report", "route", "maintain", "finish"):
            job = re.sub(
                r"secrets\[(?:fromJSON\(needs\.route\.outputs\.config\)\.github_app|"
                r"steps\.app\.outputs)\.(?:app_id|private_key)_secret\]",
                "",
                self.jobs[name],
            )
            for text in (
                "CLAUDE_CODE_OAUTH_TOKEN",
                "ANTHROPIC_API_KEY",
                "secrets[",
                "NEXKIT_AGENT_SECRET",
            ):
                self.assertNotIn(text, job, name)
            self.assertNotIn("secrets.", job, name)

    def test_the_runner_of_an_agent_job_holds_only_its_slots(self):
        # An index known only at run time gets the job every secret, the App's key too.
        for name, call in self.calls.items():
            job = self.jobs[name]
            self.assertNotIn("secrets[", job, name)
            self.assertEqual(
                re.findall(r"\bsecrets\.(\w+)", job),
                [f"AGENT_SECRET_{n}" for n in range(1, SECRET_SLOTS + 1)],
            )
            self.assertNotIn("github_app", call, name)
            self.assertEqual(call.count("secrets["), SECRET_SLOTS, name)
            self.assertIn(f"uses: ./.github/workflows/pipeline-{name}.yml", call)
            self.assertNotIn("inherit", call, name)
        self.assertIn("needs.route.outputs.agent_secrets)[7]", self.calls["agent"])
        self.assertIn("needs.route.outputs.review_secrets)[7]", self.calls["review"])

    def test_verify_and_combine_reference_no_secret(self):
        for name in ("verify", "combine"):
            self.assertNotIn("secrets", self.jobs[name].replace("NEXKIT", ""), name)

    def test_each_job_that_writes_mints_its_token_with_only_what_it_needs(self):
        for name in ("route", "publish", "report", "maintain", "finish"):
            step = self.token_step(name)
            asked = dict(re.findall(r"permission-([a-z-]+): (read|write)", step))
            for permission, level in asked.items():
                needed = app.PERMISSIONS[permission.replace("-", "_")]
                self.assertGreaterEqual(app.LEVELS[needed], app.LEVELS[level], permission)
            # The key goes to the action, and only the token it mints to NexKit.
            uses = [s for s in self.jobs[name].split("\n      - ") if "nexkit " in s]
            for later in uses:
                self.assertNotIn("private_key_secret\n", later, name)
        self.assertEqual(self.minted("publish")["workflows"], "write")
        self.assertEqual(self.minted("finish"), {"actions": "write"})
        self.assertEqual(self.minted("route")["contents"], "read")

    def token_step(self, name):
        """The step of job `name` that mints the token the job writes with."""
        [step] = [
            s
            for s in self.jobs[name].split("\n      - ")
            if "app-token@" in s and s.startswith("id: token\n")
        ]
        return step

    def minted(self, name):
        return dict(re.findall(r"permission-([a-z-]+): (read|write)", self.token_step(name)))

    def test_only_a_sweep_with_the_setting_asks_for_alerts_and_it_may_fail(self):
        # A token request for a permission the App lacks fails, which must not stop a sweep.
        self.assertNotIn("vulnerability-alerts", self.token_step("maintain"))
        [step] = [
            s for s in self.jobs["maintain"].split("\n      - ") if s.startswith("id: alerts")
        ]
        self.assertIn("continue-on-error: true", step)
        self.assertIn("decision).task == 'sweep'", step)
        self.assertIn("config).autopilot.dependabot", step)
        found = dict(re.findall(r"permission-([a-z-]+): (read|write)", step))
        self.assertEqual(found, {"vulnerability-alerts": "read"})
        self.assertEqual(app.ALERTS_PERMISSION, {"vulnerability_alerts": "read"})
        self.assertIn(
            "NEXKIT_ALERTS_TOKEN: ${{ steps.alerts.outputs.token }}", self.jobs["maintain"]
        )

    def test_nothing_writes_with_the_actions_token(self):
        for name, job in self.jobs.items():
            self.assertNotIn(
                ": write", re.sub(r"permission-[a-z-]+: write", "", job), f"{name} permissions"
            )
        for name in ("route", "publish", "report", "finish"):
            self.assertNotIn("github.token", self.jobs[name], name)
        # The wait for paused commands reads with it, since the App's token lasts an hour.
        [wait] = [
            step for step in self.jobs["maintain"].split("\n      - ") if "github.token" in step
        ]
        self.assertIn("nexkit maintain --wait", wait)
        steps = self.jobs["maintain"].split("\n      - ")
        self.assertLess(
            next(i for i, s in enumerate(steps) if "--wait" in s),
            next(i for i, s in enumerate(steps) if "app-token@" in s),
        )
        self.assertIn("steps.token.outputs.token", self.jobs["publish"].split("repository: ")[-1])

    def test_the_pipeline_declares_the_secrets_a_workflow_may_pass_one_by_one(self):
        declared = self.text.split("    secrets:\n", 1)[1].split("\npermissions:", 1)[0]
        names = re.findall(r"^      (\w+):$", declared, re.M)
        self.assertEqual(names, [*DECLARED_SECRETS, *nexkit.config.APP_SECRETS.values()])
        # A new workflow passes every secret, so agents can use secrets of any name.
        template = (ROOT / "nexkit/templates/workflow.yml").read_text()
        self.assertIn("\n    secrets: inherit\n", template)

    def test_only_the_steps_that_run_an_agent_receive_agent_secrets(self):
        steps = [(n, s) for n, job in self.jobs.items() for s in job.split("\n      - ")]
        receiving = [(n, s) for n, s in steps if "NEXKIT_AGENT_SECRET" in s]
        self.assertEqual([n for n, _ in receiving], ["agent", "review"])
        for (job, step), needed in zip(receiving, ("agent_secrets", "review_secrets"), strict=True):
            self.assertIn("kit/cli/nexkit agent ", step)
            self.assertIn("NEXKIT_AGENT_SECRETS: ${{ inputs.secret_names }}\n", step)
            slots = re.findall(
                r"NEXKIT_AGENT_SECRET_(\d+): \$\{\{ secrets\.AGENT_SECRET_(\d+) \}\}", step
            )
            numbers = [str(i + 1) for i in range(SECRET_SLOTS)]
            self.assertEqual(slots, list(zip(numbers, numbers, strict=True)), job)
            # Only the names route lists for the job's stages, each read into a slot.
            names = f"needs.route.outputs.{needed}"
            self.assertIn(f"secret_names: ${{{{ {names} }}}}\n", self.calls[job])
            read = re.findall(
                r"AGENT_SECRET_(\d+): \$\{\{ secrets\[fromJSON\((.*?)\)\[(\d+)\]\] \}\}",
                self.calls[job],
            )
            self.assertEqual(read, [(str(i + 1), names, str(i)) for i in range(SECRET_SLOTS)], job)

    def test_agent_jobs_install_the_runtimes_with_nexkit(self):
        for name in ("agent", "review"):
            self.assertIn("kit/cli/nexkit install-agents\n", self.jobs[name])
            self.assertNotIn("curl ", self.jobs[name])

    def test_jobs_with_write_tokens_run_only_nexkit(self):
        for name in ("route", "publish", "report", "maintain", "finish"):
            runs = re.findall(r"^\s+run: (.*)$", self.jobs[name], re.M)
            self.assertTrue(runs, name)
            for run in runs:
                self.assertTrue(
                    run.startswith("${{ steps.python.outputs.python-path }} kit/cli/nexkit "),
                    f"{name}: {run}",
                )

    def test_only_publish_and_report_may_write_contents(self):
        writers = [name for name, job in self.jobs.items() if "contents: write" in job]
        # publish pushes; report and maintain only merge, with nothing of the repository.
        self.assertEqual(writers, ["publish", "report", "maintain"])

    def test_report_merges_without_checking_out_the_repository(self):
        # `contents: write` lets report merge; it has nothing of the repository to run or push.
        report = self.jobs["report"]
        self.assertIn("permission-contents: write", report)
        self.assertIn("permission-actions: write", report)  # workflow_dispatch after the merge
        self.assertEqual(report.count("actions/checkout@"), 1)
        self.assertIn("path: kit", report)
        self.assertNotIn("persist-credentials: true", report)

    def test_maintain_never_checks_out_the_repository(self):
        maintain = self.jobs["maintain"]
        self.assertIn("if: needs.route.outputs.action == 'maintain'", maintain)
        self.assertIn("fromJSON(needs.route.outputs.maintain_timeout)", maintain)
        self.assertEqual(maintain.count("actions/checkout@"), 1)
        self.assertIn("path: kit", maintain)
        # `contents: write` lets a sweep merge a pull request whose required checks passed
        # since; it has nothing of the repository to run or push.
        self.assertNotIn("persist-credentials: true", maintain)
        self.assertNotIn("secrets.", maintain)
        self.assertIn('["none","maintain"]', self.jobs["report"])

    SWEEP = "fromJSON(needs.route.outputs.decision).task == 'sweep'"
    SWEEP_READS = f"${{{{ runner.temp }}}}/{sweepreads.FILE}"

    def test_only_a_sweep_saves_its_reads_to_a_file_of_the_runner(self):
        [step] = [s for s in self.jobs["maintain"].split("\n      - ") if "name: Maintain\n" in s]
        path = f"format('{{0}}/{sweepreads.FILE}', runner.temp)"
        self.assertIn(f"NEXKIT_SWEEP_READS: ${{{{ {self.SWEEP} && {path} || '' }}}}\n", step + "\n")
        self.assertEqual(self.jobs["maintain"].count("NEXKIT_SWEEP_READS"), 1)

    def test_a_sweep_uploads_its_reads_last_with_no_token_and_never_fails_on_it(self):
        steps = self.jobs["maintain"].split("\n      - ")
        uploads = [i for i, step in enumerate(steps) if "actions/upload-artifact@" in step]
        # After `Maintain`, which saves the file also when the sweep fails.
        self.assertEqual(uploads, [len(steps) - 1])
        self.assertIn("name: Maintain\n", steps[-2])
        upload = steps[-1]
        # The one pin of the action in the pipeline.
        pins = set(re.findall(r"actions/upload-artifact@\S+ # \S+", self.text))
        self.assertEqual(len(pins), 1)
        self.assertIn(next(iter(pins)), upload)
        self.assertIn(f"\n        if: always() && {self.SWEEP}\n", upload)
        self.assertIn("\n        continue-on-error: true\n", upload)
        self.assertIn(f"name: {sweepreads.ARTIFACT}\n", upload)
        self.assertIn(f"path: {self.SWEEP_READS}\n", upload)
        self.assertIn("if-no-files-found: ignore", upload)
        self.assertIn("retention-days: 1", upload)
        for text in ("token", "secrets", "env:"):
            self.assertNotIn(text, upload)

    def test_maintain_holds_only_its_permissions_tokens_and_secrets(self):
        maintain = self.jobs["maintain"]
        self.assertEqual(
            self.permissions("maintain"),
            {"contents": "read", "issues": "read", "pull-requests": "read"},
        )
        writes = ("actions", "contents", "issues", "pull-requests", "statuses", "workflows")
        self.assertEqual(
            self.minted("maintain"), {"checks": "read", **dict.fromkeys(writes, "write")}
        )
        self.assertEqual(maintain.count("app-token@"), 2)
        found = set(re.findall(r"secrets\[[^\]]+\]", maintain))
        config = "fromJSON(needs.route.outputs.config).github_app"
        self.assertEqual(
            found,
            {f"secrets[{config}.app_id_secret]", f"secrets[{config}.private_key_secret]"},
        )

    def test_finish_starts_a_sweep_only_after_a_command_whose_report_did_not_finish(self):
        finish = self.jobs["finish"]
        self.assertIn("needs: [route, report]", finish)
        # Also after a cancelled run, and only for a command that report did not finish.
        self.assertIn("always() && needs.route.result == 'success'", finish)
        self.assertIn('["plan","implement","fix","review"]', finish)
        self.assertIn("needs.report.result != 'success'", finish)
        self.assertEqual(self.permissions("finish"), {"contents": "read"})
        self.assertEqual(finish.count("actions/checkout@"), 1)
        self.assertIn("path: kit", finish)
        self.assertNotIn("persist-credentials: true", finish)

    def test_the_workflow_init_writes_gives_every_permission_a_job_asks_for(self):
        # GitHub starts no run of a workflow whose called jobs ask for more than it gives.
        given = scaffold.granted(scaffold.workflow_text("acme/kit", "v1.0.0"))
        levels = scaffold.LEVELS
        for name, job in self.jobs.items():
            block = re.search(r"^    permissions:\n((?:      .*\n)*)", job, re.M).group(1)
            for permission, level in re.findall(r"^      ([a-z-]+): (read|write)", block, re.M):
                self.assertGreaterEqual(
                    levels[given.get(permission, "none")], levels[level], f"{name}: {permission}"
                )
        self.assertIn("permission-checks: read", self.jobs["maintain"])

    def test_route_acknowledges_commands_without_repository_code(self):
        route = self.jobs["route"]
        for permission in (
            "permission-issues: write",
            "permission-pull-requests: write",
            "permission-statuses: write",
            "permission-actions: read",
        ):
            self.assertIn(permission, route)
        self.assertNotIn("contents: write", route)
        self.assertIn("sparse-checkout: .nexkit", route)
        # It checks out only the default branch: a person's pull request's configuration is
        # read through the API and loaded by NexKit (`route.head_config_error`), never run.
        refs = [line.strip() for line in route.splitlines() if line.strip().startswith("ref:")]
        self.assertEqual(
            refs,
            ["ref: ${{ inputs.nexkit_ref }}", "ref: ${{ github.event.repository.default_branch }}"],
        )

    def test_review_carries_an_approval_over_before_any_agent_or_credential_use(self):
        review = self.jobs["review"]
        steps = review.split("\n      - ")
        [carry] = [step for step in steps if "name: Carry over the approved review" in step]
        self.assertIn("if: fromJSON(inputs.decision).carry_from\n", carry)
        self.assertIn("kit/cli/nexkit carry --repo repo --out out", carry)
        self.assertNotIn("SECRET", carry)
        self.assertNotIn("GITHUB_TOKEN", carry)
        # Everything for the agent is skipped once the approval carried over.
        skipped = "if: steps.carry.outputs.carried != 'true'\n"
        for name in ("Install agents", "Collect issue context", "Run agent review"):
            [step] = [step for step in steps if f"name: {name}" in step]
            self.assertIn(skipped, step, name)
            self.assertLess(review.index("id: carry"), review.index(f"name: {name}"))
        # Its result still reaches report.
        upload = review.split("actions/upload-artifact@", 1)[1]
        self.assertIn("if: always()", upload)

    def test_review_reads_the_fix_result(self):
        review = self.jobs["review"]
        self.assertIn("name: nexkit-agent\n          path: agent\n", review)
        self.assertIn("--stage review --fix-result agent/result.json", review)

    def test_agent_step_has_no_github_token(self):
        step = self.jobs["agent"].split("- name: Run agent\n", 1)[1].split("- uses:", 1)[0]
        self.assertNotIn("GITHUB_TOKEN", step)
        review = self.jobs["review"].split("- name: Run agent review", 1)[1]
        self.assertNotIn("GITHUB_TOKEN", review.split("- uses:", 1)[0])

    def test_report_downloads_each_artifact_into_its_own_directory(self):
        # With `pattern`, a single match is extracted without its directory.
        self.assertNotIn("pattern:", self.jobs["report"])
        for name in ("nexkit-agent", "nexkit-checks", "nexkit-review"):
            self.assertIn(f"name: {name}\n          path: artifacts/{name}\n", self.jobs["report"])

    def test_report_uploads_the_record_of_a_rate_limit_only_when_it_failed(self):
        steps = self.jobs["report"].split("\n      - ")
        uploads = [i for i, step in enumerate(steps) if "actions/upload-artifact@" in step]
        # Last, after the report that runs again: its record is the one a sweep reads.
        self.assertEqual(uploads, [len(steps) - 1])
        upload = steps[uploads[0]]
        self.assertIn("\n        if: failure()", upload)
        self.assertIn("name: nexkit-rate-limit\n          path: nexkit-rate-limit\n", upload)
        self.assertIn("if-no-files-found: ignore", upload)
        self.assertIn("retention-days: 2", upload)
        self.assertNotIn("token", upload)

    def _report_steps(self):
        """The report job's steps without their comments, and {step id: step text} of those
        that have an id."""
        lines = [
            line.split(" # ", 1)[0].rstrip()
            for line in self.jobs["report"].splitlines()
            if not line.lstrip().startswith("#")
        ]
        steps = "\n".join(lines).split("\n      - ")
        found = {}
        for step in steps:
            named = re.search(r"^\s*id: (\w+)$", step, re.M)
            if named:
                found[named.group(1)] = step
        return steps, found

    def test_a_failed_report_goes_on_to_the_wait_for_a_rate_limit(self):
        steps, found = self._report_steps()
        report = found["report"]
        self.assertIn("name: Report\n", report)
        self.assertIn("\n        continue-on-error: true\n", report)
        self.assertIn("\n        timeout-minutes: 10\n", report)
        wait = found["wait"]
        self.assertIn("name: Wait for GitHub's rate limit\n", wait)
        self.assertIn("\n        if: steps.report.outcome == 'failure'\n", wait)
        self.assertIn("kit/cli/nexkit report-wait", wait)
        # It holds no token and no secret: it waits, and calls nothing.
        for text in ("token", "secrets", "GITHUB_TOKEN", "env:"):
            self.assertNotIn(text, wait)
        order = [steps.index(found[name]) for name in ("token", "report", "wait")]
        self.assertEqual(order, sorted(order))

    def test_report_runs_again_after_the_wait_with_a_token_minted_after_it(self):
        steps, found = self._report_steps()
        waited = "\n        if: steps.wait.outputs.waited == 'true'\n"
        again, token = found["again"], found["token_again"]
        self.assertIn("name: Report again\n", again)
        self.assertIn(waited, again)
        self.assertIn(waited, token)
        self.assertIn("\n        timeout-minutes: 10\n", again)
        self.assertIn("GITHUB_TOKEN: ${{ steps.token_again.outputs.token }}", again)
        self.assertNotIn("steps.token.outputs", again)
        order = [steps.index(found[name]) for name in ("wait", "token_again", "again")]
        self.assertEqual(order, sorted(order))

        # The same command, environment and token as the first report, but the token.
        def body(step, key):
            return step.split(f"\n        {key}", 1)[1]

        self.assertEqual(
            body(again, "run:").replace("steps.token_again.", "steps.token."),
            body(found["report"], "run:"),
        )
        self.assertEqual(body(token, "uses:"), body(found["token"], "uses:"))

    def test_the_wait_outlasts_the_rate_limit_cap_and_the_job_holds_every_step(self):
        from nexkit.autopilot import RATE_LIMIT_CAP

        _, found = self._report_steps()

        def minutes(step):
            return int(re.search(r"^\s+timeout-minutes: (\d+)$", step, re.M).group(1))

        cap = RATE_LIMIT_CAP.total_seconds() / 60
        self.assertGreater(minutes(found["wait"]), cap)
        job = int(re.search(r"^    timeout-minutes: (\d+)$", self.jobs["report"], re.M).group(1))
        steps = sum(minutes(found[name]) for name in ("report", "wait", "again"))
        self.assertGreaterEqual(job, steps)

    def test_report_downloads_only_artifacts_of_stages_that_ran(self):
        # A download of an artifact that cannot exist adds an error annotation to every run.
        producers = {"nexkit-agent": "agent", "nexkit-checks": "verify", "nexkit-review": "review"}
        steps = self.jobs["report"].split("\n      - ")
        downloads = [step for step in steps if "actions/download-artifact@" in step]
        self.assertEqual(len(downloads), len(producers))
        for step in downloads:
            name = re.search(r"^\s+name: (\S+)$", step, re.M).group(1)
            self.assertIn(f"\n        if: needs.{producers[name]}.result != 'skipped'\n", step)
        for name, job in producers.items():
            upload = self.jobs[job].split("actions/upload-artifact@", 1)[1]
            self.assertIn("\n        if: always()\n", upload.split("\n      - ", 1)[0], job)
            self.assertIn(f"'{name}' }}}}\n" if job == "verify" else f"name: {name}\n", upload, job)

    def test_fix_rounds_check_out_the_history_they_merge(self):
        # Each job that reads history fetches its checkout's and the base branch's, and no
        # other branch or tag: fetch-depth: 0 fetched them all. It does so right after the
        # checkout, before any repository code or agent runs.
        uses = "uses: ./kit/.github/actions/fetch-history\n"
        bases = {
            "publish": "${{ needs.route.outputs.base }}",
            "shards": "${{ needs.route.outputs.base }}",
            "verify": "${{ needs.route.outputs.base }}",
            "review": "${{ fromJSON(inputs.decision).base }}",
            "agent": "${{ fromJSON(inputs.decision).base }}",
        }
        for name, job in self.jobs.items():
            self.assertNotIn("fetch-depth", job, name)
            if name not in bases:
                self.assertNotIn("fetch-history", job, name)
                continue
            self.assertEqual(job.count(uses), 1, name)
            step = job.split(uses, 1)[1].split("\n      - ", 1)[0]
            self.assertIn("repo: repo\n", step, name)
            self.assertIn(f"base: {bases[name]}", [line.strip() for line in step.splitlines()])
            # The checkout of repository code keeps no token; the fetch gets a read token.
            # Publish's checkout kept the App's, and runs no repository code.
            token = "token: ${{ github.token }}"
            self.assertEqual(token in step, name != "publish", name)
            # The step right after the checkout of the repository.
            after = job.split("path: repo\n", 1)[1].split("\n      - ", 1)[1]
            # A plan and an implement round read no history beyond their commit.
            fix = "if: inputs.action == 'fix'\n        "
            self.assertTrue(after.startswith((fix if name == "agent" else "") + uses), name)
        checks = self.jobs["verify"].split("- name: Run setup and checks", 1)[1]
        self.assertIn("NEXKIT_DECISION: ${{ needs.route.outputs.decision }}", checks)

    def test_the_history_fetch_names_only_the_base_branch_and_keeps_no_token(self):
        action = (ROOT / ".github/actions/fetch-history/action.yml").read_text()
        run = action.split("      run: |\n", 1)[1]
        fetch = [line for line in run.splitlines() if "git -C" in line and " fetch " in line]
        self.assertEqual(len(fetch), 1, fetch)
        self.assertIn("--no-tags", fetch[0])
        self.assertIn('origin "$refspec"', fetch[0])
        self.assertIn('refspec="+refs/heads/$NEXKIT_BASE:refs/remotes/origin/$NEXKIT_BASE"', run)
        # The token reaches git through this step's environment only, never its config,
        # GITHUB_ENV or a command's arguments.
        self.assertNotIn("git config", run)
        self.assertNotIn("GITHUB_ENV", run)
        self.assertIn('GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $auth"', run)
        self.assertNotIn("${{", run)
        self.assertNotIn("secrets.", action)

    def test_agent_and_verify_restore_caches_but_never_save(self):
        # Both jobs run code the agent wrote; a cache they saved would reach the base branch.
        uses = "uses: ./kit/.github/actions/restore-caches\n"
        setup = {"agent": "kit/cli/nexkit agent --repo", "verify": "kit/cli/nexkit checks --repo"}
        for name, job in self.jobs.items():
            if name not in setup:
                self.assertNotIn("restore-caches", job, name)
                continue
            self.assertEqual(job.count(uses), 1, name)
            self.assertLess(job.index(uses), job.index(setup[name]), name)
            step = job.split("- name: Restore caches\n", 1)[1].split("\n      - ", 1)[0]
            self.assertIn("continue-on-error: true", step, name)
            self.assertIn(".config).cache[0]", step, name)
        # A plan runs no setup.
        self.assertIn("if: inputs.action != 'plan' &&", self.jobs["agent"])

        action = (ROOT / ".github/actions/restore-caches/action.yml").read_text()
        for text in (self.text, action):
            self.assertNotRegex(text, r"actions/cache(/save)?@")
            self.assertNotIn("save-always", text)
        self.assertNotIn("secrets.", action)
        self.assertNotIn("github.token", action)
        steps = action.split("\n    - ")[1:]
        restores = [step for step in steps if "uses: actions/cache/restore@" in step]
        # One step for each entry that `cache` may have.
        self.assertEqual(len(restores), nexkit.config.MAX_CACHES)
        for number, step in enumerate(restores, 1):
            self.assertTrue(step.startswith(f"id: cache{number}\n"), step)
            self.assertIn(f"if: steps.plan.outputs.name{number}\n", step)
            self.assertIn("continue-on-error: true", step)
            self.assertIn(f"hashFiles(steps.plan.outputs.files{number})", step)
        self.assertIn("cache --report", steps[-1])

    def test_config_comes_from_default_branch(self):
        self.assertIn("ref: ${{ github.event.repository.default_branch }}", self.jobs["route"])


def _format(template, *arguments):
    return re.sub(r"\{(\d+)\}", lambda m: str(arguments[int(m.group(1))]), template)


def _contains(haystack, needle):
    if isinstance(haystack, list):
        return needle in haystack
    return str(needle) in str(haystack or "")


FUNCTIONS = {
    "format": _format,
    "contains": _contains,
    "fromJSON": json.loads,
    "startsWith": lambda text, prefix: str(text or "").startswith(str(prefix)),
    "always": lambda: True,
}


def evaluate(expression, context):
    """The value of a GitHub Actions expression of the kind the workflow template uses:
    `||`, `&&`, `==`, `!=`, `!`, parentheses, quoted strings, dotted names and the functions
    `format`, `contains`, `fromJSON`, `startsWith` and `always` (true). As in GitHub, `||` and
    `&&` give one of their operands, and '' and null are false."""
    tokens = re.findall(r"'[^']*'|\|\||&&|==|!=|[(),!]|[\w.-]+", expression)
    position = 0

    def peek():
        return tokens[position] if position < len(tokens) else None

    def take(expected=None):
        nonlocal position
        token = tokens[position]
        assert expected is None or token == expected, (token, expected)
        position += 1
        return token

    def truthy(value):
        return value not in (None, "", 0, False)

    def either():
        value = both()
        while peek() == "||":
            take()
            other = both()
            value = value if truthy(value) else other
        return value

    def both():
        value = equal()
        while peek() == "&&":
            take()
            other = equal()
            value = other if truthy(value) else value
        return value

    def equal():
        value = primary()
        while peek() in ("==", "!="):
            operator = take()
            other = primary()
            value = (value == other) if operator == "==" else (value != other)
        return value

    def primary():
        token = take()
        if token == "(":
            value = either()
            take(")")
            return value
        if token.startswith("'"):
            return token[1:-1]
        if token == "!":
            return not truthy(primary())
        if token in FUNCTIONS and peek() == "(":
            take("(")
            arguments = []
            while peek() != ")":
                arguments.append(either())
                if peek() == ",":
                    take()
            take(")")
            return FUNCTIONS[token](*arguments)
        value = context
        for part in token.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    value = either()
    assert position == len(tokens), tokens[position:]
    return value


class WorkItemGroupTests(unittest.TestCase):
    """The concurrency group of the installed workflow, with the item that `nexkit item`
    names for the event. GitHub's own queueing is not shown here, only the group."""

    @classmethod
    def setUpClass(cls):
        text = scaffold.workflow_text("acme/kit", "v1.0.0")
        job = jobs_of(text)["nexkit"]
        cls.group = re.search(r"^      group: nexkit-\$\{\{ (.*) \}\}$", job, re.M).group(1)

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(11, 5)
        self.gh.add_pull(10, 5, branch="upgrade/nexkit")
        self.gh.add_pull(12, 5, repo="someone/fork")

    def group_of(self, event_name, event):
        """The group GitHub gives the `nexkit` job for the event: `item` runs first."""
        item = route.work_item(self.gh, event_name, event)
        context = {
            "github": {"event_name": event_name, "event": event},
            "needs": {"item": {"outputs": {"item": item or ""}}},
        }
        return "nexkit-" + str(evaluate(self.group, context) or "")

    def comment(self, number, body="/nexkit go", on_pull=False):
        issue = {"number": number, **({"pull_request": {}} if on_pull else {})}
        return self.group_of(
            "issue_comment",
            {"action": "created", "issue": issue, "comment": {"id": 1, "body": body}},
        )

    def review(self, number, state="changes_requested"):
        event = {
            "action": "submitted",
            "pull_request": self.gh.pulls[number],
            "review": {"state": state},
        }
        return self.group_of("pull_request_review", event)

    def dispatch(self, number, command="fix"):
        inputs = {"command": command, "number": str(number), "note": "", "auto": "false"}
        return self.group_of("workflow_dispatch", {"inputs": inputs})

    def test_a_step_dispatch_joins_its_issues_group(self):
        self.assertEqual(self.dispatch(5, "step"), "nexkit-5")

    def test_an_issue_and_its_pull_request_share_one_group(self):
        self.assertEqual(self.comment(5), "nexkit-5")
        self.assertEqual(self.comment(5, "/nexkit plan"), "nexkit-5")
        self.assertEqual(self.comment(11, "/nexkit fix", on_pull=True), "nexkit-5")
        self.assertEqual(self.review(11), "nexkit-5")
        self.assertEqual(self.dispatch(11), "nexkit-5")
        self.assertEqual(self.dispatch(5, "go"), "nexkit-5")
        self.assertEqual(
            self.group_of("issues", {"action": "closed", "issue": {"number": 5}}), "nexkit-5"
        )

    def test_a_persons_pull_request_and_a_forks_have_a_group_of_their_own(self):
        self.assertEqual(self.comment(10, "/nexkit review", on_pull=True), "nexkit-10")
        self.assertEqual(self.dispatch(10, "review"), "nexkit-10")
        # A fork cannot join an issue's queue by naming its branch like NexKit's.
        self.assertEqual(self.comment(12, "/nexkit review", on_pull=True), "nexkit-12")
        self.assertEqual(self.dispatch(12, "review"), "nexkit-12")
        self.assertEqual(self.review(12), "nexkit-12")

    def test_sweeps_the_waiting_run_and_approvals_keep_their_groups(self):
        self.assertEqual(self.dispatch("autopilot", "autopilot"), "nexkit-autopilot")
        self.assertEqual(self.dispatch("resume", "resume"), "nexkit-resume")
        self.assertEqual(self.review(11, "approved"), "nexkit-approved-11")
        for event_name, event in (
            ("issues", {"action": "opened", "issue": {"number": 5}}),
            ("milestone", {"action": "closed"}),
        ):
            self.assertEqual(self.group_of(event_name, event), "nexkit-autopilot")

    def test_other_events_form_a_group_per_event(self):
        for event_name in ("schedule", "push", "workflow_run"):
            self.assertEqual(self.group_of(event_name, {}), f"nexkit-{event_name}")

    def test_the_group_is_the_number_when_github_cannot_be_read(self):
        del self.gh.pulls[11]  # GitHub answers 404 for the pull request
        self.gh.pull = mock.Mock(side_effect=nexkit.github.GitHubError(502, "Bad Gateway"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.comment(11, "/nexkit fix", on_pull=True), "nexkit-11")
        self.assertIn("::warning::GitHub answered 502 reading #11", out.getvalue())

    def test_an_edit_of_a_plan_comment_has_a_group_of_its_own(self):
        edited = {
            "action": "edited",
            "issue": {"number": 5},
            "comment": {"id": 1, "body": "<!-- nexkit:plan -->\n- [x] a"},
            "sender": {"login": "olivia", "type": "User"},
        }
        # Never the issue's group, where it would replace a command that waits.
        self.assertEqual(self.group_of("issue_comment", edited), "nexkit-criteria-5")
        self.assertIsNone(route.queue_item(self.gh, "issue_comment", edited))
        self.assertEqual(
            route.queue_item(self.gh, "issue_comment", {**edited, "action": "created"}), 5
        )
        # The step that merges the confirmation runs in the issue's queue.
        inputs = {
            "command": "step",
            "number": "5",
            "note": "criteria 11 " + "a" * 40,
            "auto": "false",
        }
        self.assertEqual(self.group_of("workflow_dispatch", {"inputs": inputs}), "nexkit-5")

    def test_a_push_to_a_pull_requests_branch_has_a_group_of_its_own(self):
        for number in (10, 11):
            event = {"action": "synchronize", "pull_request": self.gh.pulls[number]}
            # Never the item's group, where it would replace a command that waits.
            self.assertEqual(self.group_of("pull_request_target", event), f"nexkit-pushed-{number}")
            self.assertIsNone(route.queue_item(self.gh, "pull_request_target", event))
            self.assertIsNone(route.work_item(self.gh, "pull_request_target", event))

    def test_the_item_job_lets_through_a_push_to_a_branch_of_this_repository_only(self):
        text = scaffold.workflow_text("acme/kit", "v1.0.0")
        condition = re.search(r"^    if: >-\n((?:      .*\n)+)", jobs_of(text)["item"], re.M)
        for number, runs in ((11, True), (10, True), (12, False)):
            event = {"action": "synchronize", "pull_request": self.gh.pulls[number]}
            context = {
                "github": {
                    "event_name": "pull_request_target",
                    "event": event,
                    "repository": "acme/app",
                }
            }
            self.assertEqual(bool(evaluate(condition.group(1), context)), runs, number)
        trigger = scaffold.trigger(text, "pull_request_target")
        self.assertEqual(
            [line.strip() for line in trigger.splitlines() if line.strip()],
            ["types: [synchronize]", "branches: [main]"],
        )

    def test_nexkits_own_workflow_passes_comments_in_the_templates_groups(self):
        """This repository's caller passes the same comments, edits and pushes to a pull
        request's branch, in the same groups, as the workflow `nexkit init` installs, so a
        writer's edit of a plan comment and a push reach it."""
        own = (ROOT / ".github/workflows/nexkit.yml").read_text()
        template = (ROOT / "nexkit/templates/workflow.yml").read_text()

        def pieces(text):
            jobs = jobs_of(text)
            trigger = re.search(r"^  issue_comment:\n    types: .*$", text, re.M).group(0)
            condition = re.search(r"^    if: >-\n(?:.*\n)*?(?=    runs-on:)", jobs["item"], re.M)
            group = re.search(r"^      group: .*$", jobs["nexkit"], re.M).group(0)
            text = text.replace("__DEFAULT_BRANCH__", "main")
            block = scaffold.trigger(text, "pull_request_target")
            pushed = [line.strip() for line in (block or "").splitlines() if line.strip()]
            return trigger, condition.group(0), group, pushed

        names = ("trigger", "item condition", "group", "push trigger")
        for name, mine, theirs in zip(names, pieces(own), pieces(template), strict=True):
            with self.subTest(name):
                self.assertEqual(mine, theirs)

    def test_a_resume_step_joins_the_group_of_its_item(self):
        inputs = {"command": "step", "number": "11", "note": "resume 99", "auto": "false"}
        self.assertEqual(self.group_of("workflow_dispatch", {"inputs": inputs}), "nexkit-5")

    def route_events(self):
        """Each kind of event the pipeline starts on, as (name, event name, event)."""
        gh = self.gh
        pull = gh.pulls[11]
        step = {"command": "step", "number": "5", "note": "", "auto": "false"}
        comment = {"id": 1, "body": "/nexkit go", "user": {"login": "alice", "type": "User"}}
        return [
            (
                "a comment on an issue",
                "issue_comment",
                {"issue": {"number": 5}, "comment": comment},
            ),
            (
                "a command on a pull request",
                "issue_comment",
                {
                    "issue": {"number": 11, "pull_request": {}},
                    "comment": {**comment, "body": "/nexkit fix"},
                },
            ),
            (
                "a review that asks for changes",
                "pull_request_review",
                {"pull_request": pull, "review": {"state": "changes_requested"}},
            ),
            (
                "an approval",
                "pull_request_review",
                {"pull_request": pull, "review": {"state": "approved"}},
            ),
            ("a command dispatch", "workflow_dispatch", {"inputs": {**step, "command": "fix"}}),
            ("a step dispatch", "workflow_dispatch", {"inputs": step}),
            (
                "a step that resumes",
                "workflow_dispatch",
                {"inputs": {**step, "number": "11", "note": "resume 9"}},
            ),
            (
                "a step of an approval",
                "workflow_dispatch",
                {"inputs": {**step, "number": "11", "note": "approval 11 3"}},
            ),
            (
                "a step of a confirmation of criteria",
                "workflow_dispatch",
                {"inputs": {**step, "number": "5", "note": "criteria 11 " + "a" * 40}},
            ),
            (
                "an edit of a plan comment",
                "issue_comment",
                {
                    "action": "edited",
                    "issue": {"number": 5},
                    "comment": {**comment, "body": "<!-- nexkit:plan -->"},
                    "sender": {"login": "alice", "type": "User"},
                },
            ),
            (
                "a sweep",
                "workflow_dispatch",
                {"inputs": {**step, "command": "autopilot", "number": "autopilot"}},
            ),
            (
                "the wait for resumes",
                "workflow_dispatch",
                {"inputs": {**step, "command": "resume", "number": "resume"}},
            ),
            ("a closed issue", "issues", {"action": "closed", "issue": {"number": 5}}),
            ("an opened issue", "issues", {"action": "opened", "issue": {"number": 5}}),
            ("a closed milestone", "milestone", {"action": "closed"}),
            (
                "a command on a person's pull request",
                "issue_comment",
                {
                    "issue": {"number": 10, "pull_request": {}},
                    "comment": {**comment, "body": "/nexkit review"},
                },
            ),
            ("a schedule", "schedule", {}),
            ("a push", "push", {}),
            (
                "a push to a pull request's branch",
                "pull_request_target",
                {"action": "synchronize", "pull_request": pull},
            ),
            ("a finished workflow run", "workflow_run", {"action": "completed"}),
        ]

    def test_every_run_in_an_items_group_takes_its_events_before_it_routes(self):
        calls = []

        def stored_first(gh, cfg, number, **kwargs):
            calls.append(("store", number))
            return False

        def take(gh, cfg, number, **kwargs):
            calls.append(("take", number))
            return []

        def routed(gh, event_name, event, inputs=None, cfg=None, taken=None, problem=None):
            calls.append(("route", None))
            return {"action": "none", "reason": "test"}

        cfg = make_config()
        events = self.route_events()
        self.assertGreater(len(events), 12)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "event.json")
            output = Path(tmp, "output")
            for name, event_name, event in events:
                with self.subTest(name):
                    calls.clear()
                    group = self.group_of(event_name, event)
                    path.write_text(json.dumps(event))
                    env = {
                        "GITHUB_EVENT_NAME": event_name,
                        "GITHUB_EVENT_PATH": str(path),
                        "GITHUB_OUTPUT": str(output),
                    }
                    with (
                        mock.patch.object(cli, "_gh", return_value=self.gh),
                        mock.patch.object(cli.configuration, "load", return_value=cfg),
                        mock.patch.object(route, "route", routed),
                        mock.patch.object(host, "store_created", stored_first),
                        mock.patch.object(host, "take", take),
                        mock.patch.dict(os.environ, env),
                        contextlib.redirect_stdout(io.StringIO()),
                    ):
                        self.assertEqual(cli.main(["route", "--repo", tmp]), 0)
                    item = re.fullmatch(r"nexkit-(\d+)", group)
                    if item:
                        # The run is in an item's group: it stores the item's first state, then
                        # takes the item's events, then routes.
                        number = int(item[1])
                        expected = [("store", number), ("take", number), ("route", None)]
                        self.assertEqual(calls, expected, group)
                    else:
                        self.assertEqual(calls, [("route", None)], group)

    def test_a_run_whose_every_write_lost_fails_and_one_the_engine_refuses_goes_on(self):
        event = {"issue": {"number": 5}, "comment": {"id": 1, "body": "/nexkit go"}}
        cfg = make_config()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "event.json")
            path.write_text(json.dumps(event))
            env = {
                "GITHUB_EVENT_NAME": "issue_comment",
                "GITHUB_EVENT_PATH": str(path),
                "GITHUB_OUTPUT": str(Path(tmp, "output")),
            }
            routed = mock.Mock(return_value={"action": "none", "reason": "test"})
            for raised, code in (
                (item_state.Moved(), 1),
                (host.Refused("a state it refuses"), 0),
                (item_state.StateError("a state that cannot be stored"), 0),
                (nexkit.github.GitHubError(502, "Bad Gateway"), 0),
            ):
                with self.subTest(raised=type(raised).__name__):
                    routed.reset_mock()
                    out = io.StringIO()
                    with (
                        mock.patch.object(cli, "_gh", return_value=self.gh),
                        mock.patch.object(cli.configuration, "load", return_value=cfg),
                        mock.patch.object(route, "route", routed),
                        mock.patch.object(host, "store_created", return_value=False),
                        mock.patch.object(host, "take", side_effect=raised),
                        mock.patch.dict(os.environ, env),
                        contextlib.redirect_stdout(out),
                    ):
                        self.assertEqual(cli.main(["route", "--repo", tmp]), code)
                    self.assertEqual(routed.called, code == 0)
                    self.assertIn("::error::" if code else "::warning::", out.getvalue())

    def test_a_run_with_a_configuration_error_takes_nothing(self):
        event = {"issue": {"number": 5}, "comment": {"id": 1, "body": "/nexkit go"}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "event.json")
            path.write_text(json.dumps(event))
            env = {
                "GITHUB_EVENT_NAME": "issue_comment",
                "GITHUB_EVENT_PATH": str(path),
                "GITHUB_OUTPUT": str(Path(tmp, "output")),
            }
            take = mock.Mock()
            error = nexkit.config.ConfigError("broken")
            with (
                mock.patch.object(cli, "_gh", return_value=self.gh),
                mock.patch.object(cli.configuration, "load", side_effect=error),
                mock.patch.object(host, "take", take),
                mock.patch.dict(os.environ, env),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(cli.main(["route", "--repo", tmp]), 0)
            take.assert_not_called()

    def test_a_dispatch_with_a_number_that_is_no_item_names_none(self):
        self.assertIsNone(
            route.work_item(self.gh, "workflow_dispatch", {"inputs": {"number": "x"}})
        )
        self.assertIsNone(route.work_item(self.gh, "workflow_dispatch", {}))

    def test_the_item_command_writes_the_item_to_the_step_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            event, output = Path(tmp, "event.json"), Path(tmp, "output")
            event.write_text(json.dumps({"action": "created", "issue": {"number": 7}}))
            env = {"GITHUB_EVENT_PATH": str(event), "GITHUB_OUTPUT": str(output)}
            with (
                mock.patch.object(cli, "_gh", return_value=self.gh),
                mock.patch.dict(os.environ, {**env, "GITHUB_EVENT_NAME": "issue_comment"}),
            ):
                self.assertEqual(cli.main(["item"]), 0)
                self.assertRegex(output.read_text(), r"^item<<(EOF_\w+)\n7\n\1\n$")
                output.unlink()
                event.write_text("{}")
                with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
                    self.assertEqual(cli.main(["item"]), 0)
                self.assertFalse(output.exists())


class PluginIconTests(unittest.TestCase):
    def test_the_plugin_has_a_square_png_icon_the_directory_takes(self):
        """The plugin directory takes a square PNG of 512 to 2048 px a side, under 2 MB, at
        .claude-plugin/icon.png, and only once: the pinned Claude Code may not check it."""
        icon = ROOT / ".claude-plugin" / "icon.png"
        data = icon.read_bytes()
        self.assertLess(len(data), 2 * 1024 * 1024)
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(data[12:16], b"IHDR")
        width, height = int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
        self.assertEqual(width, height)
        self.assertTrue(512 <= width <= 2048, width)


class ItemJobTests(unittest.TestCase):
    """The template's `item` job runs NexKit's item action with a token that only reads, and
    the action runs NexKit's code from its own copy, so the job checks nothing out."""

    @classmethod
    def setUpClass(cls):
        text = scaffold.workflow_text("acme/kit", "v7.2.0")
        cls.item = jobs_of(text)["item"]
        cls.nexkit = jobs_of(text)["nexkit"]
        cls.route = jobs_of((ROOT / ".github/workflows/pipeline.yml").read_text())["route"]
        cls.action = (ROOT / "item/action.yml").read_text()

    def test_it_holds_only_read_permissions_and_no_secrets(self):
        self.assertEqual(
            permissions_of(self.item),
            {"contents": "read", "issues": "read", "pull-requests": "read"},
        )
        for text in ("secrets", "create-github-app-token", "private-key", "github_app", "write"):
            self.assertNotIn(text, self.item)
            self.assertNotIn(text, self.action)
        # The action reads with the job's token unless the caller gives another.
        self.assertIn("    default: ${{ github.token }}\n", self.action)
        self.assertIn("GITHUB_TOKEN: ${{ inputs.token }}", self.action)

    def test_its_only_step_is_the_item_action_at_the_pipelines_ref(self):
        steps = self.item.split("    steps:\n", 1)[1]
        self.assertEqual(steps.strip(), "- id: item\n        uses: acme/kit/item@v7.2.0")
        self.assertIn("      item: ${{ steps.item.outputs.item }}\n", self.item)
        self.assertIn("    uses: acme/kit/.github/workflows/pipeline.yml@v7.2.0\n", self.nexkit)

    def test_the_action_runs_the_launcher_beside_it_and_gives_the_item(self):
        self.assertIn("  using: composite\n", self.action)
        self.assertNotIn("actions/checkout@", self.action)
        self.assertIn('"$NEXKIT_PYTHON" "$GITHUB_ACTION_PATH/../cli/nexkit" item', self.action)
        self.assertIn("    value: ${{ steps.item.outputs.item }}\n", self.action)

    def test_its_actions_are_those_of_the_pipelines_route_job(self):
        pinned = re.search(r"uses: actions/setup-python@.*", self.route).group(0)
        self.assertIn(pinned, self.action)

    def test_init_writes_the_item_action_at_any_release(self):
        # Also at a release before 7.2.0, which had no item action: NexKit no longer writes
        # the item job of such a release.
        for ref in ("v7.1.1", "v7.3.0", "main"):
            with self.subTest(ref=ref):
                item = jobs_of(scaffold.workflow_text("acme/kit", ref))["item"]
                steps = item.split("    steps:\n", 1)[1].rstrip("\n") + "\n"
                self.assertEqual(f"      - id: item\n        uses: acme/kit/item@{ref}\n", steps)

    def test_the_job_that_calls_the_pipeline_waits_for_it_and_has_no_condition_of_its_own(self):
        self.assertIn("    needs: item\n", self.nexkit)
        self.assertNotIn("    if:", self.nexkit)
        self.assertIn("    if: >-\n", self.item)

    def test_no_launcher_is_left_in_the_plugins_bin_folder(self):
        # claude.ai refuses a plugin with files in its bin/ folder.
        self.assertFalse((ROOT / "bin").exists())
        self.assertTrue((ROOT / "cli" / "nexkit").is_file())
        self.assertTrue((ROOT / "cli" / "nexkit-engine").is_file())


class UpdateImageWorkflowTests(unittest.TestCase):
    """update-image.yml proposes the base image's current digest with the least it needs, and
    the image's build and check run on its pull request. It runs once a week, as
    update-agents.yml does, and autopilot watches the runs of both."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github/workflows/update-image.yml").read_text()
        cls.jobs = jobs_of(cls.text)

    def test_the_updates_run_every_week_with_the_least_permissions(self):
        """Both workflows that propose a pin run once a week, not after merges, since they check
        no behaviour; autopilot watches their runs, and they hold only what they need to push
        and open a pull request. Each pull request they open carries `dependencies` and takes
        the *Releases and upkeep* milestone, as docs/delivery.md says of one that updates a
        pin."""
        cfg = nexkit.config.load(ROOT)
        after = {
            entry["workflow"] if isinstance(entry, dict) else entry
            for entry in cfg["merge"]["after_workflows"]
        }
        cron = re.compile(r'^  schedule:\n    - cron: "\d+ \d+ \* \* [0-6]"\n  workflow_dispatch:$')
        nexkit_yml = (ROOT / ".github/workflows/nexkit.yml").read_text()
        watched = re.search(r"\n  workflow_run:.*\n    workflows: \[([^]\n]*)\]", nexkit_yml)
        milestone = "Releases and upkeep"
        self.assertIn(f"*{milestone}*", (ROOT / "docs/delivery.md").read_text())
        for file, name in (
            ("update-image.yml", "Update base image"),
            ("update-agents.yml", "Update agents"),
        ):
            with self.subTest(workflow=file):
                text = (ROOT / ".github/workflows" / file).read_text()
                triggers = text.split("\non:\n", 1)[1].split("\n\n", 1)[0]
                self.assertRegex(triggers, cron)
                self.assertIn(f"\nname: {name}\n", text)
                self.assertNotIn(file, after)
                self.assertIn(file, cfg["autopilot"]["watch_workflows"])
                # A finished run on main starts a sweep, which watches its failures as CI's.
                self.assertIn(name, [n.strip() for n in watched.group(1).split(",")])
                self.assertIn("\npermissions: {}\n", text)
                jobs = jobs_of(text)
                # The job that runs scripts/ only reads; the one that pushes runs none of it
                # (WriteJobsTests) and applies only a patch that moves one pin.
                self.assertEqual(list(jobs), ["propose", "update"])
                self.assertEqual(permissions_of(jobs["propose"]), {"contents": "read"})
                self.assertIn("persist-credentials: false", jobs["propose"])
                self.assertIn("scripts/", jobs["propose"])
                self.assertEqual(
                    permissions_of(jobs["update"]),
                    {"contents": "write", "pull-requests": "write", "actions": "write"},
                )
                self.assertIn("    needs: propose\n", jobs["update"])
                self.assertIn("git apply --numstat", jobs["update"])
                self.assertIn("$'1\\t1\\tnexkit/__init__.py'", jobs["update"])
                self.assertNotIn("secrets.", text)
                self.assertNotIn("gh issue", text)
                creates = re.findall(r"gh pr create\b[^\n]*", jobs["update"])
                self.assertTrue(creates)
                for create in creates:
                    self.assertIn("--label dependencies", create)
                    self.assertIn(f'--milestone "{milestone}"', create)

    def test_proposes_only_a_moved_digest_on_one_branch(self):
        propose, job = self.jobs["propose"], self.jobs["update"]
        self.assertIn("image=$(python scripts/image_digest.py update)", propose)
        self.assertIn('if [ -z "$image" ]; then', propose)
        self.assertIn("    if: needs.propose.outputs.image\n", job)
        self.assertIn("BRANCH: update/python-image\n", self.text)
        # What the reading job proposed is checked as an image by digest, and the patch must
        # move PYTHON_IMAGE to exactly that image.
        self.assertIn("@sha256:[0-9a-f]{64}$ ]]; then", job)
        self.assertIn('grep -qxF "+    \\"$IMAGE\\"" "$patch"', job)
        # An open pull request that already pins this digest gets no new push.
        self.assertIn('grep -qF "\\"$IMAGE\\""', job)
        self.assertIn("commit -qam", job)
        self.assertIn('gh pr create --head "$BRANCH" --label dependencies', job)

    def test_starts_the_images_build_and_check_on_its_branch(self):
        job = self.jobs["update"]
        # The image's check, and live.yml with no runtime, so that the smoke test that `main`
        # requires reports as skipped; NexKit's checks run on `/nexkit review`.
        self.assertEqual(
            re.findall(r"gh workflow run \S+", job),
            ["gh workflow run release.yml", "gh workflow run live.yml"],
        )
        self.assertIn('gh workflow run release.yml --ref "$BRANCH"', job)
        self.assertIn('gh workflow run live.yml --ref "$BRANCH" -f runtime=none', job)
        self.assertIn("/nexkit review", job)
        release = (ROOT / ".github/workflows/release.yml").read_text()
        self.assertIn("\n  workflow_dispatch:\n", release.split("\njobs:\n", 1)[0])
        # A dispatched run builds and checks the image; only a release publishes it.
        publish = jobs_of(release)["publish"]
        self.assertIn("    if: github.event_name == 'release'\n", publish)

    def test_the_runtime_update_starts_only_the_smoke_test_of_its_runtime(self):
        """update-agents.yml dispatches live.yml, whose smoke test the dispatch's `runtime`
        selects; NexKit's checks run on `/nexkit review`, not in a dispatched CI."""
        update = jobs_of((ROOT / ".github/workflows/update-agents.yml").read_text())["update"]
        self.assertEqual(re.findall(r"gh workflow run \S+", update), ["gh workflow run live.yml"])
        self.assertIn('gh workflow run live.yml --ref "$branch" -f runtime="$runtime"', update)
        self.assertIn("/nexkit review", update)
        live = (ROOT / ".github/workflows/live.yml").read_text()
        self.assertIn("options: [all, claude-code, none]", live)
        self.assertIn("""contains(fromJSON('["all","claude-code"]'), inputs.runtime)""", live)


class PullRequestWorkflowTests(unittest.TestCase):
    """NexKit's checks run once on a pull request, as `nexkit/checks`: ci.yml runs them on a
    pull request only when it changes ci.yml, and live.yml runs there only what no check job
    can, with no command of a check."""

    def test_ci_runs_on_a_pull_request_only_when_it_changes(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text()
        triggers = ci.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("  pull_request:\n    paths: [.github/workflows/ci.yml]\n", triggers)
        self.assertIn("  push:\n    branches: [main]\n", triggers)

    def test_live_runs_no_command_of_a_check(self):
        cfg = nexkit.config.load(ROOT)
        live = (ROOT / ".github/workflows/live.yml").read_text()
        self.assertIn("\n  pull_request:\n", live)
        commands = {check["run"] for check in cfg["checks"]}
        scripts = [line for job in jobs_of(live).values() for line in run_scripts(job)]
        self.assertTrue(scripts)
        for script in scripts:
            for command in commands:
                self.assertNotIn(command, script)
        self.assertEqual(
            set(jobs_of(live)),
            {"plugin", "cache-save", "cache-restore", "decide-smoke-test", "smoke-claude-code"},
        )
        # Autopilot watches live.yml as it watches ci.yml: by its file, and by its name in the
        # `workflow_run` trigger, so a failure on `main` starts a sweep at once.
        self.assertIn("live.yml", cfg["autopilot"]["watch_workflows"])
        self.assertIn("\nname: Live\n", "\n" + live)
        nexkit_yml = (ROOT / ".github/workflows/nexkit.yml").read_text()
        watched = re.search(r"\n  workflow_run:.*\n    workflows: \[([^]\n]*)\]", nexkit_yml)
        self.assertIn("Live", [n.strip() for n in watched.group(1).split(",")])


def run_scripts(job):
    """The shell of each `run:` step of a job's text."""
    scripts, lines = [], job.splitlines()
    for index, line in enumerate(lines):
        found = re.match(r"^( *)(?:- )?run: ?(.*)$", line)
        if not found:
            continue
        if found.group(2) not in ("|", ">", "|-", ">-"):
            scripts.append(found.group(2))
            continue
        indent, block = len(found.group(1)), []
        for following in lines[index + 1 :]:
            if following.strip() and len(following) - len(following.lstrip()) <= indent:
                break
            block.append(following)
        scripts.append("\n".join(block))
    return scripts


# What runs a file of the repository from a step's shell.
REPOSITORY_CODE = re.compile(
    r"\b(?:python3?|pip3?|node|npm|npx|make|bash|sh|source)\b|(?<![\w/.$-])(?:\./|scripts/|bin/|tests/)"
)


def can_write(text, job):
    """Whether the job's `github.token` can write: its own permissions, or else the
    workflow's."""
    own = re.search(r"^    permissions:(.*(?:\n      .*)*)", job, re.M)
    if own:
        return "write" in own.group(1)
    workflow = re.search(r"^permissions:(.*(?:\n  .*)*)", text, re.M)
    # A workflow without `permissions` gets the repository's default, which may write.
    return workflow is None or "write" in workflow.group(1)


class WriteJobsTests(unittest.TestCase):
    """AGENTS.md: jobs with write tokens never run repository code, in every workflow, and only
    the jobs that maintain NexKit's own repository write with github.token (D13)."""

    def test_no_job_that_can_write_runs_repository_code(self):
        checked = 0
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            text = path.read_text()
            for name, job in jobs_of(text).items():
                if not can_write(text, job):
                    continue
                checked += 1
                with self.subTest(job=f"{path.name}:{name}"):
                    self.assertNotIn("uses: ./", job)
                    for script in run_scripts(job):
                        self.assertNotRegex(script, REPOSITORY_CODE)
        # The jobs that write today, so the test cannot pass by reading nothing.
        self.assertGreaterEqual(checked, 4)

    def test_only_maintenance_jobs_write_with_the_actions_token(self):
        """D13: the pipeline writes only as the App; a job whose github.token writes maintains
        NexKit's own repository and holds no secret and no App token."""
        paths = [
            *sorted((ROOT / ".github/workflows").glob("*.yml")),
            ROOT / "nexkit/templates/workflow.yml",
        ]
        pipeline, checked = 0, 0
        for path in paths:
            text = path.read_text()
            shipped = "\n  workflow_call:" in text or "/.github/workflows/pipeline.yml@" in text
            pipeline += shipped
            for name, job in jobs_of(text).items():
                if not can_write(text, job):
                    continue
                checked += 1
                with self.subTest(job=f"{path.name}:{name}"):
                    self.assertFalse(shipped)
                    # `secrets.NAME`, `secrets[...]` and `secrets: inherit` alike.
                    self.assertNotRegex(job, r"\bsecrets\b")
                    self.assertNotIn("app-token", job)
        # The pipeline's three workflows, this repository's caller and the template's.
        self.assertGreaterEqual(pipeline, 5)
        self.assertGreaterEqual(checked, 4)

    def test_the_check_sees_a_job_that_runs_repository_code(self):
        job = (
            "    permissions:\n      contents: write\n    steps:\n"
            "      - run: |\n          echo start\n          python scripts/agent_version.py x\n"
        )
        self.assertTrue(can_write("permissions: {}\n", job))
        self.assertRegex(run_scripts(job)[0], REPOSITORY_CODE)
        self.assertFalse(can_write("", "    permissions:\n      contents: read\n"))
        self.assertTrue(can_write("on: push\n", "    steps:\n"))
        for safe in (
            'gh issue create --body "$(jq -r .body <<< "$x")"',
            "git push origin x",
            "sha256",
        ):
            self.assertNotRegex(safe, REPOSITORY_CODE)


class ReleaseWorkflowTests(unittest.TestCase):
    """release.yml builds the engine's image with a read-only token and plays the conformance
    suite against it; only the jobs that publish the image and attach the suite write, with
    github.token, running no repository code (AGENTS.md)."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github/workflows/release.yml").read_text()
        cls.jobs = jobs_of(cls.text)

    def test_jobs_and_triggers(self):
        self.assertEqual(list(self.jobs), ["build", "publish", "attach"])
        self.assertIn("permissions: {}\n", self.text)
        # Every pull request builds and checks the image; only a release publishes it.
        self.assertIn("\n  pull_request:\n", self.text)
        self.assertIn("\n  release:\n    types: [published]\n", self.text)
        self.assertIn("    if: github.event_name == 'release'\n", self.jobs["publish"])
        self.assertIn("    if: github.event_name == 'release'\n", self.jobs["attach"])
        self.assertIn("IMAGE: ghcr.io/phuongnse/nexkit-engine\n", self.text)

    def test_the_job_that_runs_repository_code_only_reads(self):
        build = self.jobs["build"]
        self.assertEqual(permissions_of(build), {"contents": "read"})
        self.assertIn("persist-credentials: false", build)
        self.assertNotIn("secrets", build)
        self.assertNotIn("github.token", build)

    def test_the_job_that_publishes_runs_no_repository_code(self):
        publish = self.jobs["publish"]
        # Pushing the image and its attestation, and signing it with the workflow's identity.
        self.assertEqual(
            permissions_of(publish),
            {"packages": "write", "id-token": "write", "attestations": "write"},
        )
        self.assertEqual(
            re.findall(r"uses: (\S+)@", publish),
            ["actions/download-artifact", "actions/attest"],
            "only the image and its attestation",
        )
        for text in (
            "uses: ./",
            "actions/checkout",
            "python",
            "bin/",
            "docker build",
            "docker run",
        ):
            self.assertNotIn(text, publish)
        self.assertNotIn("secrets", publish)
        self.assertIn('docker push "$IMAGE:$VERSION"', publish)

    def test_a_release_never_replaces_a_published_image(self):
        """The version's tag in the registry fails the release before anything is
        pushed, and so does an answer that does not say whether it is there."""
        publish = self.jobs["publish"]
        steps = publish.split("\n      - ")[1:]
        refuse = next(i for i, step in enumerate(steps) if "Refuse a version" in step)
        push = next(i for i, step in enumerate(steps) if "docker push" in step)
        self.assertEqual(refuse, 0, "before the image is even downloaded")
        self.assertLess(refuse, push)
        step = steps[refuse]
        self.assertIn("scope=repository:$name:pull,push", step)
        self.assertIn('echo "::add-mask::$token"', step)
        self.assertIn('"https://ghcr.io/v2/$name/manifests/$VERSION"', step)
        self.assertIn("--head", step)
        answers = re.search(r'case "\$status" in\n(.*?)\n +esac', step, re.S).group(1)
        self.assertRegex(answers, r"404\) echo [^\n]*not published yet")
        self.assertRegex(answers, r"200\)\n +echo \"::error::[^\n]*\n +exit 1")
        self.assertRegex(answers, r"\*\)\n +echo \"::error::[^\n]*\n +exit 1")
        self.assertNotIn("exit 0", step)

    def test_the_pushed_image_carries_its_build_provenance(self):
        publish = self.jobs["publish"]
        steps = publish.split("\n      - ")[1:]
        push = next(i for i, step in enumerate(steps) if "docker push" in step)
        attest = next(i for i, step in enumerate(steps) if "uses: actions/attest@" in step)
        logout = next(i for i, step in enumerate(steps) if "docker logout" in step)
        # The attestation goes to the registry with the push's login, then the job logs out.
        self.assertLess(push, attest)
        self.assertLess(attest, logout)
        self.assertIn("if: always()", steps[logout])
        self.assertIn("id: push", steps[push])
        self.assertIn('echo "digest=${pushed#*@}" >> "$GITHUB_OUTPUT"', steps[push])
        self.assertRegex(steps[attest], r"actions/attest@[0-9a-f]{40} # v\d")
        self.assertIn("subject-name: ${{ env.IMAGE }}", steps[attest])
        self.assertIn("subject-digest: ${{ steps.push.outputs.digest }}", steps[attest])
        self.assertIn("push-to-registry: true", steps[attest])
        self.assertIn("create-storage-record: false", steps[attest])

    def test_a_release_is_the_package_version_on_main(self):
        build = self.jobs["build"]
        self.assertIn("PRERELEASE: ${{ github.event.release.prerelease }}", build)
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" origin/main', build)
        # Quoted: the number 0 is falsy, so `&& 0 || 1` gives a shallow checkout for a
        # release, without origin/main, and every release fails (v6.13.0).
        self.assertIn("fetch-depth: ${{ github.event_name == 'release' && '0' || '1' }}", build)
        self.assertNotRegex(build, r"&& 0 \|\|")
        self.assertIn("print(nexkit.PYTHON_IMAGE)", build)
        self.assertIn('--build-arg PYTHON_IMAGE="$base"', build)
        self.assertIn('--tag "$IMAGE:$VERSION" .', build)

    def run_version_step(self, tag, prerelease, event="release", version="7.5.0"):
        """(exit code, the step's outputs, its error line) of the `version` step of `build`,
        run by bash with a `python` that gives `version` and a `git` that finds every commit on
        main, for a release of `tag`."""
        step = next(
            s for s in self.jobs["build"].split("\n      - ") if s.startswith("id: version")
        )
        script = textwrap.dedent(step.split("        run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, body in (("python", f"echo {version}"), ("git", "exit 0")):
                (folder / name).write_text(f"#!/bin/sh\n{body}\n")
                (folder / name).chmod(0o755)
            output = folder / "output"
            output.write_text("")
            env = {
                "PATH": f"{folder}:{os.environ['PATH']}",
                "EVENT": event,
                "TAG": tag,
                "PRERELEASE": prerelease,
                "GITHUB_OUTPUT": str(output),
                "GITHUB_SHA": "0" * 40,
            }
            proc = subprocess.run(
                ["bash", "-e", "-c", script], env=env, capture_output=True, text=True
            )
            return proc.returncode, output.read_text(), proc.stdout.strip()

    def test_a_release_is_the_version_and_a_prerelease_of_it_is_marked_one(self):
        """A release's tag is `v<version>` and a prerelease's `v<version>-rc.<N>`, and GitHub
        marks exactly the prerelease as one. The image takes the tag's version."""
        for tag, prerelease, version in (
            ("v7.5.0", "false", "7.5.0"),
            ("v7.5.0-rc.1", "true", "7.5.0-rc.1"),
            ("v7.5.0-rc.12", "true", "7.5.0-rc.12"),
        ):
            with self.subTest(tag=tag):
                self.assertEqual(
                    self.run_version_step(tag, prerelease), (0, f"version={version}\n", "")
                )
        for tag, prerelease in (
            ("v7.5.0", "true"),
            ("v7.5.0-rc.1", "false"),
            ("v7.5.1", "false"),
            ("v7.5.1-rc.1", "true"),
            ("v7.5.0-rc.0", "true"),
            ("v7.5.0-rc.01", "true"),
            ("v7.5.0-beta.1", "true"),
            ("v7.5.0rc1", "true"),
            ("v7x5x0", "false"),
            ("7.5.0", "false"),
            ("v7.5.0-rc.1 ", "true"),
        ):
            with self.subTest(tag=tag, prerelease=prerelease):
                code, output, error = self.run_version_step(tag, prerelease)
                self.assertEqual((code, output), (1, ""))
                self.assertTrue(error.startswith(f"::error::The release {tag} "), error)
        # Any other event builds the version in the code.
        self.assertEqual(self.run_version_step("", "", event="push"), (0, "version=7.5.0\n", ""))

    def test_the_image_passes_the_whole_conformance_suite_over_http(self):
        """Every build plays each request of the suite against the running image, and a
        difference fails the job before the image is saved, so nothing is published."""
        build = self.jobs["build"]
        steps = build.split("\n      - ")[1:]
        play = next(i for i, step in enumerate(steps) if "conformance.py check" in step)
        save = next(i for i, step in enumerate(steps) if "docker image save" in step)
        self.assertLess(play, save)
        step = steps[play]
        self.assertNotIn("if:", step.split("\n        run:", 1)[0], "on every event")
        self.assertIn('suite="$RUNNER_TEMP/nexkit-engine-conformance-$VERSION.json"', step)
        self.assertIn('python scripts/conformance.py build "$suite"', step)
        self.assertIn(
            'python scripts/conformance.py check --url http://127.0.0.1:8080 "$suite"', step
        )
        self.assertIn('--publish 127.0.0.1:8080:8080 "$IMAGE:$VERSION"', step)
        self.assertNotIn("|| true", step)
        self.assertIn("name: nexkit-engine-conformance\n", build)
        self.assertIn(
            "path: ${{ runner.temp }}/nexkit-engine-conformance-"
            "${{ steps.version.outputs.version }}.json",
            build,
        )

    def test_a_release_attaches_the_suite_and_writes_nothing_else(self):
        """Once the image is published, the release gets the suite it passed as
        nexkit-engine-conformance-<version>.json, by a job that only uploads it."""
        attach = self.jobs["attach"]
        self.assertEqual(permissions_of(attach), {"contents": "write"})
        self.assertIn("    needs: [build, publish]\n", attach)
        self.assertEqual(re.findall(r"uses: (\S+)@", attach), ["actions/download-artifact"])
        self.assertIn("name: nexkit-engine-conformance\n", attach)
        for text in ("uses: ./", "actions/checkout", "python", "bin/", "docker", "secrets"):
            self.assertNotIn(text, attach)
        self.assertEqual(re.findall(r"^ +(gh [\w-]+ [\w-]+)", attach, re.M), ["gh release upload"])
        self.assertIn(
            'gh release upload "$TAG" "$RUNNER_TEMP/nexkit-engine-conformance-$VERSION.json"',
            attach,
        )
        self.assertIn("TAG: ${{ github.event.release.tag_name }}", attach)
        # An asset of the same name fails the upload, so a release never replaces its suite.
        self.assertNotIn("--clobber", "\n".join(run_scripts(attach)))


class TestFilesTests(unittest.TestCase):
    """Each test file runs all of its tests when it is run directly: no test comes after its
    `unittest.main()`."""

    def test_unittest_main_comes_last(self):
        main = '\nif __name__ == "__main__":\n    unittest.main()\n'
        for path in sorted((ROOT / "tests").rglob("test_*.py")):
            text = path.read_text()
            if main in text:
                with self.subTest(path=path.relative_to(ROOT)):
                    self.assertTrue(text.endswith(main))


class RepeatedChecksTests(unittest.TestCase):
    """Doctor warns of a workflow that runs the commands of `checks` on a person's branch,
    which `/nexkit review` checks too."""

    CHECKS = [
        {"name": "unit", "run": "python3 -m unittest discover -s tests"},
        {"name": "lint", "run": "make lint\nmake typecheck"},
    ]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / ".github/workflows").mkdir(parents=True)
        branch = mock.patch.object(scaffold, "default_branch_of", return_value="main")
        branch.start()
        self.addCleanup(branch.stop)

    def findings(self, triggers, steps="      - run: python3 -m unittest discover -s tests\n"):
        job = "  test:\n    runs-on: ubuntu-latest\n    steps:\n"
        text = f"name: CI\non:\n{triggers}jobs:\n{job}{steps}"
        (self.root / ".github/workflows/ci.yml").write_text(text)
        return scaffold._repeated_checks(self.root, {"checks": self.CHECKS})

    def test_a_workflow_on_every_branch_runs_the_checks_twice(self):
        [(ok, message)] = self.findings("  push:\n  pull_request:\n")
        self.assertFalse(ok)
        self.assertIn("ci.yml runs the commands of checks `unit`", message)
        self.assertIn("through its 'push' trigger: it has no branch filter", message)
        self.assertIn("with a 'paths' filter of .github/workflows/ci.yml", message)
        self.assertIn("require `nexkit/checks` instead", message)

    def test_each_trigger_that_reaches_a_persons_branch_counts(self):
        cases = {
            "  push:\n    branches-ignore: [main]\n": "its 'branches-ignore' does not cover",
            "  push:\n    branches: ['release/*']\n": "its 'branches' include `release/",
            "  pull_request:\n    branches: [main]\n": "'pull_request' trigger: a pull request",
            "on_list": "'push' trigger",
        }
        for triggers, said in cases.items():
            with self.subTest(triggers):
                if triggers == "on_list":
                    steps = "jobs:\n  t:\n    steps:\n      - run: make lint\n"
                    text = f"on: [push, pull_request]\n{steps}"
                    (self.root / ".github/workflows/ci.yml").write_text(text)
                    found = scaffold._repeated_checks(self.root, {"checks": self.CHECKS})
                else:
                    found = self.findings(triggers)
                self.assertEqual(len(found), 1, found)
                self.assertIn(said, found[0][1])

    def test_a_workflow_on_the_default_branch_or_its_own_file_only_is_fine(self):
        for triggers in (
            "  push:\n    branches: [main]\n",
            "  push:\n    branches: [main, 'nexkit/**']\n",
            "  push:\n    branches: [main]\n"
            "  pull_request:\n    paths: ['.github/workflows/ci.yml']\n",
            "  push:\n    paths: [.github/workflows/ci.yml]\n",
            "  pull_request:\n    branches: [develop]\n",
            "  schedule:\n    - cron: '0 0 * * *'\n",
        ):
            with self.subTest(triggers):
                self.assertEqual(self.findings(triggers), [])

    def test_only_a_command_of_checks_counts_as_a_whole(self):
        triggers = "  push:\n"
        self.assertEqual(self.findings(triggers, "      - run: make lint-docs\n"), [])
        block = "      - name: Test\n        run: |\n          cd app\n          make lint\n"
        [(_, message)] = self.findings(triggers, block)
        self.assertIn("`lint` (`make lint`)", message)
        quoted = '      - run: "cd app && python3 -m unittest discover -s tests"\n'
        self.assertEqual(len(self.findings(triggers, quoted)), 1)

    def test_a_code_scan_that_builds_the_code_is_left_out(self):
        steps = (
            "      - uses: github/codeql-action/init@v3\n"
            "      - run: python3 -m unittest discover -s tests\n"
        )
        self.assertEqual(self.findings("  pull_request:\n", steps), [])

    def test_nexkits_own_workflow_and_a_repository_without_checks_are_left_out(self):
        (self.root / ".github/workflows/nexkit.yml").write_text(
            "on: [push]\njobs:\n  t:\n    steps:\n      - run: make lint\n"
        )
        self.assertEqual(scaffold._repeated_checks(self.root, {"checks": self.CHECKS}), [])
        self.findings("  push:\n")
        self.assertEqual(scaffold._repeated_checks(self.root, {"checks": []}), [])

    def test_doctor_reports_it(self):
        with mock.patch.object(scaffold, "github_app", return_value=(APP, [])):
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["init", "--repo", str(self.root), "--check", "test=make test", "--force"])
        (self.root / ".github/workflows/ci.yml").write_text(
            "on: [push]\njobs:\n  t:\n    steps:\n      - run: make test\n"
        )
        failed = [m for ok, m in scaffold.doctor(self.root) if not ok]
        self.assertTrue(any("ci.yml runs the commands of checks `test`" in m for m in failed))


class DocsAuditWorkflowTests(unittest.TestCase):
    """docs-audit.yml: the job that runs the agent holds no token that writes, and the job
    that writes runs no model and no repository code."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github/workflows/docs-audit.yml").read_text()
        cls.jobs = jobs_of(cls.text)

    def test_nexkit_starts_it_every_few_merges_and_takes_its_issues(self):
        triggers = self.text.split("\non:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(triggers, "  workflow_dispatch:")
        self.assertIn("\nname: Docs audit\n", self.text)
        self.assertIn("\npermissions: {}\n", self.text)
        cfg = nexkit.config.load(ROOT)
        listed = {
            entry["workflow"] if isinstance(entry, dict) else entry
            for entry in cfg["merge"]["after_workflows"]
        }
        self.assertIn("docs-audit.yml", listed)
        self.assertEqual(cfg["autopilot"]["trusted_workflows"], ["docs-audit.yml"])
        nexkit_yml = (ROOT / ".github/workflows/nexkit.yml").read_text()
        watched = re.search(r"\n  workflow_run:.*\n    workflows: \[([^]\n]*)\]", nexkit_yml)
        self.assertIn("Docs audit", [n.strip() for n in watched.group(1).split(",")])

    def test_the_job_that_runs_the_agent_only_reads(self):
        job = self.jobs["audit"]
        self.assertEqual(permissions_of(job), {"contents": "read", "issues": "read"})
        self.assertIn("persist-credentials: false", job)
        # Only the configured agent's secret, by name, never `secrets` as a whole.
        self.assertEqual(set(re.findall(r"secrets\.(\w+)", job)), {"CLAUDE_CODE_OAUTH_TOKEN"})
        self.assertNotRegex(job, r"secrets\[|toJSON\(secrets")
        self.assertEqual(cfg_secret(), "CLAUDE_CODE_OAUTH_TOKEN")
        steps = job.split("\n      - ")[1:]

        def step(text):
            return next(i for i, s in enumerate(steps) if text in s)

        links, read, homes = step("docs_audit.py links"), step("docs_audit.py read"), step("homes")
        guard, plan = step("Refuse files"), step("docs_audit.py plan")
        self.assertEqual(
            sorted([links, read, homes, guard, plan]), [links, read, homes, guard, plan]
        )
        # Every file the agent's steps wrote is checked before anything is planned from it.
        self.assertIn('for file in "$RUNNER_TEMP"/docs-audit/*; do', steps[guard])
        self.assertIn('grep -qF -- "$CLAUDE_CODE_OAUTH_TOKEN" "$file"', steps[guard])
        self.assertIn('exit "$leaked"', steps[guard])
        # The steps that read GitHub hold no agent credential, and the agent's no GitHub token.
        for index in (read, homes):
            self.assertNotIn("GH_TOKEN", steps[index])
            self.assertIn("secrets.CLAUDE_CODE_OAUTH_TOKEN", steps[index])
        for index in (links, plan):
            self.assertIn("GH_TOKEN: ${{ github.token }}", steps[index])
            self.assertNotIn("secrets.", steps[index])
        # The links step and the homes step may fail without losing the findings.
        self.assertIn("continue-on-error: true", steps[links])
        self.assertIn("if: steps.links.outcome == 'success'", steps[homes])
        self.assertIn("continue-on-error: true", steps[homes])
        self.assertNotIn("continue-on-error", steps[read] + steps[guard] + steps[plan])

    def test_the_job_that_writes_runs_no_model_and_no_repository_code(self):
        job = self.jobs["file"]
        self.assertEqual(permissions_of(job), {"issues": "write"})
        self.assertIn("needs: audit", job)
        self.assertEqual(re.findall(r"uses: (\S+)@", job), ["actions/download-artifact"])
        for text in ("actions/checkout", "python", "bin/", "scripts/", "claude", "secrets"):
            self.assertNotIn(text, job)
        self.assertIn('gh issue create "${args[@]}"', job)
        # An issue's text is replaced only while it is still the text the audit read.
        self.assertIn("jq -e --argjson r \"$relink\" '.body == $r.before'", job)
        self.assertIn('gh issue edit "$number" --body-file -', job)


def cfg_secret():
    cfg = nexkit.config.load(ROOT)
    agent = cfg["agents"][nexkit.config.stage(cfg, "review")["agent"]]
    return agent["oauth_token_secret"]


if __name__ == "__main__":
    unittest.main()
