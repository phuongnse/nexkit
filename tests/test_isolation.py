"""The test run keeps the runner's step files and its log to itself.

On GitHub Actions the step files (`STEP_FILES`) are the ones a step's summary and outputs go to,
and the job log shows what the tests print. `tests/__init__.py` removes the step files from the
environment, and the helpers that run the code under test keep the lines it prints out of the
log. These tests check both, and each fails without the change."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from nexkit.checks import STEP_FILES

REPO = Path(__file__).resolve().parents[1]

# Prints the step files the environment of this process holds, once `tests` is imported.
CHILD = (
    "import os, tests\n"
    "from nexkit.checks import STEP_FILES\n"
    "print([n for n in STEP_FILES if n in os.environ])\n"
)

# A test whose run reaches `autopilot.after_run` through `report.report`, which prints
# "Started an autopilot sweep." when it starts a sweep.
REPORTED = (
    "tests.test_report.ReportTests."
    "test_a_head_that_conflicts_after_the_conflict_rounds_are_used_up_waits"
)


class StepFilesTests(unittest.TestCase):
    def test_a_child_run_of_the_tests_has_no_step_files(self):
        with tempfile.TemporaryDirectory() as folder:
            files = {name: Path(folder) / name for name in STEP_FILES}
            for path in files.values():
                path.write_text("")
            env = {**os.environ, **{name: str(path) for name, path in files.items()}}
            child = subprocess.run(
                [sys.executable, "-c", CHILD],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertEqual(child.stdout.strip(), "[]")
            for path in files.values():
                self.assertEqual(path.read_text(), "", path.name)

    def test_a_test_that_reaches_the_sweep_prints_nothing(self):
        loaded = unittest.defaultTestLoader.loadTestsFromName(REPORTED)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            result = unittest.TextTestRunner(stream=io.StringIO()).run(loaded)
        self.assertTrue(result.wasSuccessful(), (result.failures, result.errors))
        self.assertEqual(printed.getvalue(), "")
