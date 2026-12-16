"""Run the configured setup and check commands. These jobs hold no secrets."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import signal
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

from .gitutil import TRANSIENT, GitError, git, has_commit, is_ancestor
from .gitutil import names as file_names
from .globs import unaffected
from .redact import Redactor
from .runlog import NO_DATA, code, duration, fence, one_line, write_summary
from .runtimes import NAMES_VAR, secret_names
from .state import COMMIT, check_fingerprint

# What a prompt shows of a check is the engine's, as the prompts are.
from .textutil import FAILURE_LINES, OUTPUT_TAIL, SHARD, failing_lines, reports_failure
from .usage import parse_iso

# How long NexKit still reads a command's output after its shell exited or was killed,
# while a process it started holds the pipe.
STOP_GRACE_SECONDS = 5
BASE_SHA = "NEXKIT_BASE_SHA"
VERIFIED_SHA = "NEXKIT_VERIFIED_SHA"
# Set in each check's own environment: the last commit on which that check passed.
CHECK_VERIFIED_SHA = "NEXKIT_CHECK_VERIFIED_SHA"
# The time a sharded check's `count` may take; it runs before setup, in a job of its own.
COUNT_SECONDS = 300
# The end of a failed `count`'s output that its check shows.
COUNT_TAIL = 4000
# What repository commands may not inherit: the files through which a step sets its outputs,
# its summary and the environment of later steps. They hold the counts and results that every
# later job trusts. This stops accidental writes only: the runner's temp folder still holds
# the files, and a command that looks for them can write to them.
STEP_FILES = ("GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_PATH", "GITHUB_STATE", "GITHUB_STEP_SUMMARY")
# The commit that a `verify` job checked, next to its `checks.json`, so a round that NexKit
# stops in its checks records only checks that passed on the pull request's head.
CHECKED_FILE = "checked.json"
# The files that failing checks name in `results` go into the round's `nexkit-checks`
# artifact under `results/<check>/`: at most RESULTS_LIMIT bytes when the round's checks
# run in one job; with several, each keeps the larger of its even share of RESULTS_LIMIT
# and JOB_RESULTS_FLOOR, room for one end-to-end trace, however many jobs pass.
RESULTS_DIR = "results"
RESULTS_LIMIT = 50_000_000
JOB_RESULTS_FLOOR = 25_000_000
# How much of a file decides whether it is text, which is redacted, or binary.
SNIFF = 8192
# What differs between two runs of the same failure, removed in this order: UUIDs, hex ids,
# durations, then any other number.
VOLATILE = (
    re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE),
    re.compile(r"\b0x[0-9a-f]+\b", re.IGNORECASE),
    re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b", re.IGNORECASE),
    re.compile(
        r"\d+(?:\.\d+)?\s*(?:ms|s|secs?|seconds?|m|mins?|minutes?|h|hours?)\b", re.IGNORECASE
    ),
    re.compile(r"\d+"),
)
SIGNATURE_LIMIT = 200
# What a check's failure signature says when NexKit stopped it at its time limit.
TIMED_OUT = "timed out after {minutes} minutes"
# How many of its last non-blank lines of output tell one failed `setup` from another.
SETUP_LINES = 20
# What differs between two runs of the same `setup` failure. Unlike VOLATILE, the other
# numbers stay, so that `HTTP 404` and `HTTP 500` differ.
SETUP_VOLATILE = (
    re.compile(r"\x1b\[[0-9;]*[A-Za-z]"),
    re.compile(
        r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    ),
    re.compile(r"\b\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\b"),
    re.compile(r"(?:[A-Za-z]:)?[\\/](?:[^\s\\/:'\"]+[\\/])+"),
    *VOLATILE[:4],
)
# Output that reads like an outage, which a repeat does not change: another try may pass.
OUTAGE = re.compile(
    r"ETIMEDOUT|ECONNRESET|ECONNREFUSED|EAI_AGAIN|ENOTFOUND|ENETUNREACH|socket hang up"
    r"|timed? ?out|temporarily unavailable|Name or service not known|\b(?:50[0-4]|429)\b",
    re.IGNORECASE,
)
# A test reporter names a test by its path of describe blocks, such as
# "OrderHistory > pages through more than twenty orders"; the last segment is the test.
TEST_SEGMENT = re.compile(r"\s+(?:›|>)\s+")
# The arguments of a test named as code, such as `Totals(count: 2)`, and the line and
# column after a file, such as `orders.test.ts:12:3`.
TEST_ARGUMENTS = re.compile(r"\s*\(.*\)\Z")
TEST_LINE = re.compile(r"(?::\d+){1,2}\Z")
# A JUnit `classname` that names the test's file rather than its class.
TEST_FILE = re.compile(r"[/\\]|\.(?:[cm]?[jt]sx?|py|rb|go|java|kt|cs|fs|vb|php|rs|swift|exs?)\Z")
# The most failing tests a check records from its JUnit files. A check with more records
# none, and is compared as a check that names no test (see `autopilot.same_failure`).
FAILED_TESTS_LIMIT = 200
# The most flaky tests (see `junit_flaky`) that a passing check records from its JUnit
# files; a pull request's round writes one record for each.
FLAKY_TESTS_LIMIT = 50


def environment(commits=None):
    """The environment for repository commands: without any agent credential or step file
    (see STEP_FILES), and with NEXKIT_BASE_SHA and NEXKIT_VERIFIED_SHA only when they are
    known. `commits` maps those names to commits, or to None."""
    drop = {BASE_SHA, VERIFIED_SHA, CHECK_VERIFIED_SHA, NAMES_VAR, *STEP_FILES, *secret_names()}
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update({name: sha for name, sha in (commits or {}).items() if sha})
    return env


def _known(repo, name, sha, why):
    """`sha` when the checkout has that commit, else None. Say which in the log."""
    if sha and has_commit(repo, sha):
        print(f"{name}={sha}", flush=True)
        return sha
    print(f"{name} is not set: {why}, so checks should run in full.", flush=True)
    return None


def known_base(repo, sha):
    """`sha` when the checkout has that commit, for NEXKIT_BASE_SHA, else None."""
    return _known(repo, BASE_SHA, sha, "the merge base with the base branch is unknown")


def find_base(repo, base):
    """The merge base of HEAD and `origin/<base>`, for NEXKIT_BASE_SHA. The checkout needs
    the history of both."""
    try:
        sha = git(repo, "merge-base", "HEAD", f"origin/{base}").strip()
    except GitError as exc:
        print(f"Could not find the merge base with `{base}`: {exc}", flush=True)
        sha = None
    return known_base(repo, sha)


def known_verified(repo, sha):
    """The decision's `verified_sha` when the checkout has that commit, for
    NEXKIT_VERIFIED_SHA, else None. `route` read it from NexKit's own round comments."""
    if not sha:
        print(
            f"{VERIFIED_SHA} is not set: no earlier round of this pull request passed its "
            "checks, so checks should run in full.",
            flush=True,
        )
        return None
    why = f"the checkout does not have {sha[:7]}, the last commit whose checks passed"
    return _known(repo, VERIFIED_SHA, sha, why)


def find_commits(repo, decision):
    """NEXKIT_BASE_SHA and NEXKIT_VERIFIED_SHA for a run's setup and checks."""
    return {
        BASE_SHA: find_base(repo, decision["base"]),
        VERIFIED_SHA: known_verified(repo, decision.get("verified_sha")),
    }


def check_commit(repo, check, heads):
    """The last commit of the pull request on which `check` passed with its command and
    the run's setup, for NEXKIT_CHECK_VERIFIED_SHA, when the checkout has it, else None.
    `heads` is the decision's `check_heads`, which `route` read from NexKit's own round
    comments of rounds that ran this setup."""
    found = (heads or {}).get(check["name"])
    fingerprint = check_fingerprint(check["run"], check.get("shard"))
    sha = found.get(fingerprint) if isinstance(found, dict) else None
    name = check["name"]
    if not (isinstance(sha, str) and COMMIT.fullmatch(sha)):
        print(
            f"{CHECK_VERIFIED_SHA} is not set for `{name}`: no earlier round of this pull "
            "request passed it with this command and setup, so it should run in full.",
            flush=True,
        )
        return None
    if not has_commit(repo, sha):
        print(
            f"{CHECK_VERIFIED_SHA} is not set for `{name}`: the checkout does not have "
            f"{sha[:7]}, the last commit on which it passed, so it should run in full.",
            flush=True,
        )
        return None
    print(f"{CHECK_VERIFIED_SHA}={sha} for `{name}`", flush=True)
    return sha


def _run(command, cwd, timeout_seconds, env=None):
    """Run a Bash command in its own process group: (exit code, output, seconds, timed out).
    The
    command ends when its shell exits, with the shell's exit code. A process it leaves
    behind, such as a service that setup starts for the checks, keeps running; if it still
    holds the output STOP_GRACE_SECONDS later, NexKit keeps what was read and goes on
    without it. At the time-out, NexKit kills the process group and returns 124, with
    "timed out" true; a command that exits with 124 by itself is not timed out."""
    started = time.monotonic()
    timed_out = False
    proc = subprocess.Popen(
        ["bash", "-o", "pipefail", "-c", command],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    reader = _Output(proc.stdout)
    try:
        code = proc.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        # A process that left the group (through `setsid`, `sudo` with a terminal, a
        # daemon) is not killed.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=STOP_GRACE_SECONDS)
        code = None
        timed_out = True
    held = not reader.ended(STOP_GRACE_SECONDS)
    output = reader.text()
    if code is None:
        output += f"\n[NexKit stopped the command after {timeout_seconds} seconds"
        if held:
            output += (
                "; a process it started outside its process group still held its output, "
                "so NexKit stopped reading it"
            )
        output += "]"
        code = 124
    elif held:
        output += (
            f"\n[The command exited with code {code}, but a process it started still held "
            f"its output {STOP_GRACE_SECONDS} seconds later. NexKit stopped reading it and "
            "left that process running.]"
        )
    return code, output, round(time.monotonic() - started, 1), timed_out


class _Output:
    """Reads a command's output pipe on a thread until end of file. After `text`, it reads
    on but drops what it reads, so a process that still holds the pipe, such as a service
    that setup started, can go on writing without a broken pipe."""

    def __init__(self, pipe):
        self.pipe = pipe
        self.chunks = []
        self.kept = True
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        while chunk := os.read(self.pipe.fileno(), 65536):
            with self.lock:
                if self.kept:
                    self.chunks.append(chunk)
        self.pipe.close()

    def ended(self, timeout):
        """Whether the pipe reached end of file, waiting at most `timeout` seconds."""
        self.thread.join(timeout)
        return not self.thread.is_alive()

    def text(self):
        """What was read so far, decoded as text mode would, with universal newlines."""
        with self.lock:
            self.kept = False
            data, self.chunks = b"".join(self.chunks), []
        return io.TextIOWrapper(io.BytesIO(data), errors="replace").read()


def setup(cfg, cwd, redact=str, commits=None):
    """Run setup commands in order. Return None, or a failed result for the first failure.

    In the agent job, pass a redactor: the output may still show other secrets.
    """
    env = environment(commits)
    for command in cfg["setup"]:
        print(f"$ {command}", flush=True)
        timeout = cfg["limits"]["setup_timeout_minutes"] * 60
        code, output, seconds, timed_out = _run(command, cwd, timeout, env)
        output = redact(output)
        print(output[-OUTPUT_TAIL:], flush=True)
        if code != 0:
            return {
                "name": "setup",
                "run": command,
                "exit_code": code,
                "passed": False,
                "seconds": seconds,
                **kept_output(output),
                **(
                    {"timed_out_minutes": cfg["limits"]["setup_timeout_minutes"]}
                    if timed_out
                    else {}
                ),
            }
    return None


def failure_signature(output):
    """What tells one failure of a check from another: the first line of its output that
    reports a failure (FAIL, Error, failed, AssertionError, ✘, but not a count of zero such
    as `0 Error(s)`), or else its last line,
    without ids, durations, numbers and runs of whitespace, which differ between runs, and
    cut to SIGNATURE_LIMIT characters."""
    lines = [line for line in (output or "").splitlines() if line.strip()]
    line = next((x for x in lines if reports_failure(x)), lines[-1] if lines else "")
    for pattern in VOLATILE:
        line = pattern.sub("", line)
    return " ".join(line.split())[:SIGNATURE_LIMIT]


def result_signature(result):
    """The failure signature of a failed `result`: that it timed out after its limit, when
    NexKit stopped it there (`timed_out_minutes`), else that of its output."""
    minutes = result.get("timed_out_minutes")
    if isinstance(minutes, int) and not isinstance(minutes, bool) and minutes > 0:
        return TIMED_OUT.format(minutes=minutes)
    return failure_signature(result.get("output"))


def setup_signature(failed):
    """What tells one failure of a `setup` command from another across runs, or None when a
    repeat proves nothing: a short hash of the command, its exit code and the last
    SETUP_LINES non-blank lines of its output, without color codes, the folder part of
    paths, dates, times, durations, UUIDs and hex ids, which differ between runs, and
    without runs of whitespace. Output that reads like an outage has none, since another
    try may pass it (see docs/merges-and-waits.md#transient-errors)."""
    lines = [x for x in str(failed.get("output") or "").splitlines() if x.strip()]
    lines = lines[-SETUP_LINES:]
    if not lines or OUTAGE.search("\n".join(lines)) or TRANSIENT.search("\n".join(lines)):
        return None
    normal = []
    for line in lines:
        for pattern in SETUP_VOLATILE:
            line = pattern.sub("<dir>/" if pattern is SETUP_VOLATILE[3] else "", line)
        normal.append(" ".join(line.split()))
    text = f"{failed.get('run')}\n{failed.get('exit_code')}\n" + "\n".join(normal)
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def failing_signatures(results):
    """{check name: failure signature} for each failed check of `results`: the signature
    the result recorded (`recorded`), since the state comment may keep less of its output,
    else that of its output."""
    return {
        str(result.get("name")): result.get("signature") or result_signature(result)
        for result in results or []
        if isinstance(result, dict) and not result.get("passed")
    }


# What a passed check's result holds that the state comment does not keep: no prompt reads
# a passed check's output, and fourteen checks of 12,000 characters each would not fit.
PASSED_LEFT_OUT = ("output", "failure_lines", "flaky_tests", "flaky_attempt")


def recorded(results):
    """`results` as the state comment records them: each failed check with its failure
    signature, since the comment may later keep only part of its output
    (`progress.fit_state`), and each passed one without its output (PASSED_LEFT_OUT)."""
    if results is None:
        return None
    return [_recorded(result) for result in results]


def _recorded(result):
    if not isinstance(result, dict):
        return result
    if result.get("passed"):
        return {key: value for key, value in result.items() if key not in PASSED_LEFT_OUT}
    return {**result, "signature": result_signature(result)}


def test_name(title, file=""):
    """The name a failing test is compared by, the same for a JUnit test case and a test
    reporter's error annotation of that test. A test named as code, such as
    `Shop.Tests.OrderTests.Totals(count: 2)`, is its class and method: `ordertests.totals`.
    Any other is the last segment of its title, after its describe blocks, behind the name
    of its file without folders, line or column, or behind nothing when the file is not
    known: `orders.test.ts::adds tax`, `::adds tax`. Case and runs of whitespace do not
    count. "" when there is no title."""
    title = " ".join(str(title or "").split())
    last = TEST_SEGMENT.split(title)[-1] if title else ""
    code = TEST_ARGUMENTS.sub("", last)
    if code and " " not in code and "." in code.strip("."):
        return ".".join(code.strip(".").split(".")[-2:]).casefold()
    if not last:
        return ""
    path = TEST_LINE.sub("", str(file or "").strip().replace("\\", "/"))
    return f"{posixpath.basename(path)}::{last}".casefold()


def same_test(one, other):
    """Whether two names from `test_name` name the same test: the same name, in the same
    file when both say which."""
    if one == other:
        return True
    if "::" not in one or "::" not in other:
        return False
    file, _, name = one.partition("::")
    other_file, _, other_name = other.partition("::")
    return name == other_name and not (file and other_file)


def _case_test(case):
    """The name and file of a JUnit `testcase` for `test_name`. A case's `classname` is its
    class, joined to its name, unless it names a file, as JavaScript reporters do; a `file`
    attribute names the file."""
    name, owner = case.get("name") or "", case.get("classname") or ""
    file = case.get("file") or ""
    if TEST_FILE.search(owner):
        file = file or owner
    elif owner and " " not in TEST_ARGUMENTS.sub("", name) and not name.startswith(f"{owner}."):
        name = f"{owner}.{name}"
    return name, file


def _junit_root(data):
    """The root of a JUnit XML report, or None when `data` is not one."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    return root if root.tag in ("testsuites", "testsuite") else None


def junit_failures(data):
    """The names (see `test_name`) of the test cases that failed or erred in a JUnit XML
    report, or None when `data` is not one. A case's `classname` is its class, joined to
    its name, unless it names a file, as JavaScript reporters do; a `file` attribute names
    the file."""
    root = _junit_root(data)
    if root is None:
        return None
    found = []
    for case in root.iter("testcase"):
        if case.find("failure") is None and case.find("error") is None:
            continue
        found.append(test_name(*_case_test(case)))
    return [name for name in dict.fromkeys(found) if name]


def junit_flaky(data):
    """The test cases of a JUnit XML report that failed and then passed when the check ran
    them again: those with a `flakyFailure` or `flakyError` and no `failure` or `error`, as
    a list of {"test": the name from `test_name`, "name", "file", "error": the first
    error's message, else the first line of its text}. None when `data` is not a report."""
    root = _junit_root(data)
    if root is None:
        return None
    found = {}
    for case in root.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            continue
        first = case.find("flakyFailure")
        if first is None:
            first = case.find("flakyError")
        if first is None:
            continue
        name, file = _case_test(case)
        test = test_name(name, file)
        if not test or test in found:
            continue
        found[test] = {"test": test, "name": name, "file": file, "error": _flaky_error(first)}
    return list(found.values())


def _flaky_error(element):
    """The `message` of a JUnit `flakyFailure` or `flakyError`, else the first line of its
    text or of its `stackTrace`, or ""."""
    message = " ".join((element.get("message") or "").split())
    if message:
        return message
    trace = element.find("stackTrace")
    for text in (element.text, trace.text if trace is not None else None):
        for line in (text or "").splitlines():
            if line.strip():
                return " ".join(line.split())
    return ""


def size_text(size):
    return f"{size / 1_000_000:.1f} MB"


def _is_text(data):
    """Whether a file is text, which is redacted, rather than binary, such as a zip or an
    image, which is kept as it is."""
    if b"\0" in data[:SNIFF]:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _result_files(root, path):
    """The regular files at `path` in the checkout `root`, in path order, without following
    links, or None when the path does not exist or leads out of the checkout."""
    target = root / path
    if target.is_symlink() or not target.exists():
        return None
    try:
        target.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    if target.is_file():
        return [target]
    found = []
    for folder, _, names in os.walk(target):  # does not enter linked folders
        for name in names:
            file = Path(folder) / name
            if file.is_file() and not file.is_symlink():
                found.append(file)
    return sorted(found, key=lambda file: file.relative_to(root).as_posix())


def results_limit(jobs=1):
    """How many bytes of result files one of a round's `jobs` check jobs keeps: all of
    RESULTS_LIMIT with one job; with several, the larger of its even share and
    JOB_RESULTS_FLOOR, since a passing job keeps nothing and a failing one needs room for
    its trace. A job never keeps more than RESULTS_LIMIT."""
    return min(RESULTS_LIMIT, max(RESULTS_LIMIT // jobs, JOB_RESULTS_FLOOR))


def keep_results(cfg, results, cwd, out_dir, redact=None, jobs=1):
    """Copy the files that each failing check names in `results` into
    `out_dir/results/<check>/<path>`, for the next fix round. Text files are redacted;
    binary files are copied as they are. Missing paths are skipped. In check order, then
    path order, files that would take this job past its `results_limit` are left out.

    Each failing check's result gets `results`, the paths of which files were kept, and
    `results_left_out`, the number of its files left out. When kept files are JUnit XML
    reports, it also gets `failed_tests`, the names of their failed test cases (see
    `junit_failures`), which a round compares with the default branch's failing tests;
    none past FAILED_TESTS_LIMIT. Returns the lines for the run summary, or [] when no
    failing check names result files."""
    redact = redact or Redactor()
    limit = results_limit(jobs)
    root = Path(cwd)
    named = {check["name"]: check.get("results") or [] for check in cfg["checks"]}
    used = kept = 0
    missing, left_out = [], []
    for result in results:
        paths = [] if result["passed"] else named.get(result["name"]) or []
        if not paths:
            continue
        result["results"], result["results_left_out"] = [], 0
        tests = None
        for path in paths:
            files = _result_files(root, path)
            if files is None:
                missing.append(f"{result['name']}: {path}")
                print(f"{result['name']}: `{path}` was not found; skipped.", flush=True)
                continue
            count = 0
            for file in files:
                relative = file.relative_to(root).as_posix()
                shown = f"{result['name']}: {one_line(relative)}"
                try:
                    size = file.stat().st_size
                    if used + size > limit:
                        left_out.append(f"{shown} ({size_text(size)})")
                        result["results_left_out"] += 1
                        continue
                    data = file.read_bytes()
                except OSError as exc:  # removed or unreadable since it was listed
                    print(f"{shown} could not be read: {exc}", flush=True)
                    continue
                if _is_text(data):
                    data = redact(data.decode("utf-8")).encode("utf-8")
                    failures = junit_failures(data) if file.suffix == ".xml" else None
                    if failures is not None:
                        tests = [*(tests or []), *failures]
                target = Path(out_dir) / RESULTS_DIR / result["name"] / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                used += len(data)
                count += 1
            if count:
                result["results"].append(path)
            kept += count
            print(f"{result['name']}: kept {count} of {len(files)} files of `{path}`.", flush=True)
        if tests is not None:
            tests = list(dict.fromkeys(tests))
            result["failed_tests"] = tests if len(tests) <= FAILED_TESTS_LIMIT else []
    if not missing and not left_out and not kept:
        return []
    lines = [
        "### NexKit checks: result files",
        "",
        f"Kept {kept} {'file' if kept == 1 else 'files'} ({size_text(used)}) of the failing "
        "checks for the next fix round.",
    ]
    most = f"a round keeps at most {size_text(limit)}"
    if jobs > 1:
        most = f"each of the round's {jobs} check jobs keeps at most {size_text(limit)}"
    for title, items in (
        ("**Not found**", missing),
        (f"**Left out** ({len(left_out)}): {most}", left_out),
    ):
        if items:
            text = "\n".join(items)
            lines += ["", title, "", fence(text), text, fence(text)]
    return lines


def changed_files(repo, base):
    """The paths that changed from the merge base `base` (NEXKIT_BASE_SHA) to HEAD in the
    checkout, or None when there is no `base` or git cannot say."""
    return changed_since(repo, base, "HEAD") if base else None


def _changed_test(file, changed, root):
    """Whether the test file `file`, as a JUnit report names it, is one that the pull
    request changed (`changed`, see `changed_files`), or may be, since a reporter writes a
    path relative to a subfolder, or an absolute one: it matches a changed path when one
    ends with the other at a `/`. A test that names no file is not. When `changed` is None
    every test with a file counts as changed, since the base branch cannot be compared."""
    path = TEST_LINE.sub("", str(file or "").strip().replace("\\", "/"))
    if not path:
        return False
    if changed is None:
        return True
    if path.startswith("/"):
        try:
            path = Path(path).relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            pass
    path = path.removeprefix("./")
    return any(c == path or c.endswith("/" + path) or path.endswith("/" + c) for c in changed)


def find_flaky(cfg, results, cwd, redact, changed, jobs=1):
    """Find the flaky tests of each passing check that names `results` (see
    `junit_flaky`), in the JUnit `.xml` files under them, and set `flaky_tests` on its
    result with the attempt of this job as `flaky_attempt`. The files are read, redacted,
    and not kept. A test whose file the pull request changed (see `_changed_test`) is
    left out, since the base branch may not have it; so are tests past FLAKY_TESTS_LIMIT.
    Reads at most `results_limit(jobs)` bytes."""
    root = Path(cwd)
    named = {check["name"]: check.get("results") or [] for check in cfg["checks"]}
    limit = results_limit(jobs)
    used = 0
    for result in results:
        paths = named.get(result["name"]) or []
        if not result["passed"] or result.get("skipped") or not paths:
            continue
        found = {}
        for path in paths:
            for file in _result_files(root, path) or []:
                if file.suffix != ".xml":
                    continue
                try:
                    if used + file.stat().st_size > limit:
                        break
                    data = file.read_bytes()
                except OSError:
                    continue
                used += len(data)
                if not _is_text(data):
                    continue
                tests = junit_flaky(redact(data.decode("utf-8")).encode("utf-8"))
                for test in tests or []:
                    found.setdefault(test["test"], test)
        tests = []
        for test in found.values():
            if _changed_test(test["file"], changed, root):
                shown = one_line(test["name"])
                print(
                    f"{result['name']}: flaky test `{shown}` is in a file that the pull "
                    "request changed or that cannot be compared; not recorded.",
                    flush=True,
                )
            else:
                tests.append(test)
        if len(tests) > FLAKY_TESTS_LIMIT:
            print(
                f"{result['name']}: {len(tests) - FLAKY_TESTS_LIMIT} flaky tests past "
                f"{FLAKY_TESTS_LIMIT} left out.",
                flush=True,
            )
            tests = tests[:FLAKY_TESTS_LIMIT]
        if tests:
            result["flaky_tests"] = tests
            result["flaky_attempt"] = int(os.environ.get("GITHUB_RUN_ATTEMPT") or 1)
            print(f"{result['name']}: {len(tests)} flaky tests passed when run again.", flush=True)


def check_jobs(cfg):
    """{job: [check, ...]} for checks that run in parallel jobs, in the order of `checks`:
    with `parallel_checks`, the checks of one `group` share a job, and each other check
    has a job of its own, named after it. {} when the checks run in one job: with
    `parallel_checks` off, or when every check would run in the same job."""
    if not cfg.get("parallel_checks"):
        return {}
    jobs = {}
    for check in cfg["checks"]:
        jobs.setdefault(check.get("group") or check["name"], []).append(check)
    return jobs if len(jobs) > 1 else {}


def skipped_names(skipped):
    """{name: commit} for the decision's `skipped_checks`, which `route` found unaffected
    by the paths changed since the commit on which each passed."""
    return {
        item["name"]: item["since"]
        for item in skipped or []
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item.get("since")
    }


def all_skipped(cfg, skipped):
    """Whether `route` skipped every check, so no `verify` job runs."""
    names = skipped_names(skipped)
    return bool(cfg["checks"]) and all(check["name"] in names for check in cfg["checks"])


def check_matrix(cfg, skipped=None):
    """The `verify` job's matrix: one entry per job of `check_jobs`, each with the job's
    name and time-out, or one entry with no name that runs every check, as one job. A job
    whose checks `route` all skipped is left out; when that is every job, the matrix keeps
    them all, since no `verify` job runs (`all_skipped`)."""
    setup = cfg["limits"]["setup_timeout_minutes"]
    names = skipped_names(skipped)

    def entry(group, checks):
        return {"group": group, "timeout": sum(c["timeout_minutes"] for c in checks) + setup + 10}

    jobs = check_jobs(cfg)
    if not jobs:
        return {"include": [entry("", cfg["checks"])]}
    running = {
        group: checks
        for group, checks in jobs.items()
        if not all(check["name"] in names for check in checks)
    }
    return {"include": [entry(group, checks) for group, checks in (running or jobs).items()]}


def skipped_line(name, since):
    """What the job log, the run summary and the round's comment say of a skipped check."""
    return f"`{name}` skipped: no path it reads changed since `{since[:7]}`."


def timed_out_line(name, minutes):
    """What the round's comment says of a check that NexKit stopped at its time limit."""
    return f"`{name}` timed out: NexKit stopped it after its limit of {minutes} minutes."


def skipped_result(check, since):
    """The result of a check that `route` skipped: passed, as on the commit `since`."""
    return {
        "name": check["name"],
        "run": check["run"],
        "exit_code": 0,
        "passed": True,
        "seconds": 0,
        "output": skipped_line(check["name"], since),
        "skipped": since,
        # A shard's fingerprint holds its `k/N` (see `state.passed_checks`).
        **({"shard": check["shard"]} if check.get("shard") else {}),
    }


def with_skipped(cfg, results, skipped):
    """The round's `results` with a passed result for each check that `route` skipped and
    that has none, in the order of `checks`, a failed setup first. None when no check ran
    and not every check was skipped: the checks did not run, or left no result."""
    names = skipped_names(skipped)
    if not names:
        return results
    if results is None:
        if not all_skipped(cfg, skipped):
            return None
        results = []
    found = {result.get("name"): result for result in results if isinstance(result, dict)}
    for check in cfg["checks"]:
        if check["name"] in names and check["name"] not in found:
            found[check["name"]] = skipped_result(check, names[check["name"]])
    ordered = [found.pop("setup")] if "setup" in found else []
    ordered += [found.pop(c["name"]) for c in cfg["checks"] if c["name"] in found]
    return ordered + list(found.values())


def _only(cfg, group):
    """`cfg` with only the checks of the job `group` of `check_jobs`; all of them for ""."""
    if not group:
        return cfg
    jobs = check_jobs(cfg)
    if group not in jobs:
        raise ValueError(f"No check job is named '{group}'")
    return {**cfg, "checks": jobs[group]}


def run_checks(cfg, cwd, out_dir=None, commits=None, group="", heads=None, skipped=None):
    """Run setup, then every check, or with `group` the checks of that job of
    `check_jobs`. A setup failure is reported as a failed check. Each check gets the last
    commit on which it passed, from `heads` (see `check_commit`). A check that `route`
    skipped (`skipped`, the decision's `skipped_checks`) does not run and passes. With
    `out_dir`, the failing checks' result files are kept there too (see `keep_results`),
    and the commit checked; each of several jobs keeps up to its `results_limit`. The
    JUnit files of the passing checks are read, not kept, for their flaky tests (see
    `find_flaky`)."""
    jobs = len(check_jobs(cfg)) if group else 1
    cfg = _only(cfg, group)
    names = skipped_names(skipped)
    uncounted = [check for check in cfg["checks"] if "count_error" in check]
    # A sharded check whose `count` failed runs nothing: setup only for the other checks.
    counted = len(uncounted) < len(cfg["checks"])
    failed_setup = setup(cfg, cwd, commits=commits) if counted else None
    results = [failed_setup] if failed_setup else []
    env = environment(commits)
    for check in [] if failed_setup else cfg["checks"]:
        if check["name"] in names:
            print(skipped_line(check["name"], names[check["name"]]), flush=True)
            results.append(skipped_result(check, names[check["name"]]))
            continue
        if "count_error" in check:
            print(f"{check['name']}: no shard ran. {check['count_error']}", flush=True)
            results.append(
                {
                    "name": check["name"],
                    "run": check["shards"]["count"],
                    "exit_code": None,
                    "passed": False,
                    "seconds": 0,
                    "output": check["count_error"][-OUTPUT_TAIL:],
                }
            )
            continue
        print(f"::group::check {check['name']}: {check['run']}", flush=True)
        sha = check_commit(cwd, check, heads)
        own = {**env, CHECK_VERIFIED_SHA: sha} if sha else dict(env)
        if check.get("shard"):
            own[SHARD] = check["shard"]
        code, output, seconds, timed_out = _run(
            check["run"], cwd, check["timeout_minutes"] * 60, own
        )
        print(output[-OUTPUT_TAIL:], flush=True)
        print("::endgroup::", flush=True)
        results.append(
            {
                "name": check["name"],
                "run": check["run"],
                "exit_code": code,
                "passed": code == 0,
                "seconds": seconds,
                **kept_output(output),
                **({"shard": check["shard"]} if check.get("shard") else {}),
                **({"timed_out_minutes": check["timeout_minutes"]} if timed_out else {}),
            }
        )
        if code == 0:
            print(f"{check['name']}: passed")
        elif timed_out:
            minutes = check["timeout_minutes"]
            print(f"{check['name']}: timed out after {minutes} minutes (exit {code})")
        else:
            print(f"{check['name']}: failed (exit {code})")
    if out_dir:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        redact = Redactor()
        lines = keep_results(cfg, results, cwd, out_dir, redact, jobs)
        find_flaky(
            cfg, results, cwd, redact, changed_files(cwd, (commits or {}).get(BASE_SHA)), jobs
        )
        if lines:
            write_summary("\n".join(lines) + "\n", redact)
        (Path(out_dir) / "checks.json").write_text(json.dumps(results, indent=2))
        try:
            head = git(cwd, "rev-parse", "HEAD").strip()
        except GitError:
            head = None
        (Path(out_dir) / CHECKED_FILE).write_text(json.dumps({"head": head}))
    return results


def kept_output(output):
    """What a check's result keeps of its `output`: the last OUTPUT_TAIL characters, and in
    `failure_lines` the first FAILURE_LINES lines before them that report a failure, which
    that end would lose, such as a failure that a long teardown follows."""
    earlier = failing_lines(output[:-OUTPUT_TAIL])[:FAILURE_LINES]
    return {"output": output[-OUTPUT_TAIL:], **({"failure_lines": earlier} if earlier else {})}


def sharded(cfg):
    """The checks that run in as many shards as their `count` prints."""
    return [check for check in cfg["checks"] if check.get("shards")]


def expand(cfg, counts):
    """`cfg` with each sharded check replaced by its shards, from `counts` ({name: N, or
    {"error": why}}, see `count_shards`): `<name>-1` to `<name>-N`, each a check of its
    own with `shard` `k/N`, which its command gets as NEXKIT_SHARD. A check whose count
    failed stays one check, with `count_error`, which fails without running anything. A
    sharded check without a count, as `route` sees it, stays as it is."""
    if not counts:
        return cfg
    checks = []
    for check in cfg["checks"]:
        found = counts.get(check["name"]) if check.get("shards") else None
        number = isinstance(found, int) and not isinstance(found, bool)
        if found is None:
            checks.append(check)
        elif number and not 1 <= found <= check["shards"]["max"]:
            # The `shards` job never gives this; a count it did not make runs no shard.
            why = f"NexKit got {found} shards for `{check['name']}`, not 1 to its `max`."
            checks.append({**check, "count_error": why})
        elif number:
            own = {key: value for key, value in check.items() if key != "shards"}
            checks += [
                {**own, "name": f"{check['name']}-{k}", "shard": f"{k}/{found}"}
                for k in range(1, found + 1)
            ]
        else:
            checks.append({**check, "count_error": str((found or {}).get("error") or "")})
    return {**cfg, "checks": checks}


def read_count(check, code, output):
    """The number of shards that a sharded check's `count` printed: the last line of its
    output, a whole number from 1 to `max`; or the reason there is none. Returns (N or
    None, why)."""
    command, most = check["shards"]["count"], check["shards"]["max"]
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    # Every later job gets it in its environment, whose variables have a size limit.
    tail = "\n".join(output.splitlines()[-40:])[-COUNT_TAIL:]
    if code != 0:
        return None, f"`{command}` failed with exit code {code}, so no shard ran:\n\n{tail}"
    last = lines[-1] if lines else ""
    if not re.fullmatch(r"\d+", last) or not 1 <= int(last) <= most:
        why = f"`{command}` printed {last[:100]!r} last, not a whole number from 1 to {most}"
        return None, f"{why}, so no shard ran:\n\n{tail}"
    return int(last), ""


def count_shards(cfg, cwd, commits=None):
    """Run the `count` of each sharded check on the checkout, before setup, with the
    checks' environment: {name: N, or {"error": why}}. A count that fails, prints no
    number or one outside 1 to `max` fails its check; nothing guesses a number, so no test
    is left out silently."""
    counts = {}
    env = environment(commits)
    for check in sharded(cfg):
        command = check["shards"]["count"]
        print(f"::group::count the shards of {check['name']}: {command}", flush=True)
        code, output, _, _ = _run(command, cwd, COUNT_SECONDS, env)
        print(output[-OUTPUT_TAIL:], flush=True)
        print("::endgroup::", flush=True)
        number, why = read_count(check, code, output)
        counts[check["name"]] = number if number is not None else {"error": why}
        print(f"{check['name']}: {number} shards" if number else why.split(":\n")[0])
    return counts


def changed_since(repo, since, head):
    """The paths that changed from `since` to `head` in the checkout, both names of a
    renamed file, or None when git cannot say or `head` does not descend from `since`."""
    try:
        if not (has_commit(repo, since) and is_ancestor(repo, since, head)):
            return None
        return set(file_names(git(repo, "diff", "--name-only", "--no-renames", "-z", since, head)))
    except GitError:
        return None


def skip_shards(cfg, decision, repo, head):
    """[{name, since}] for each shard of `cfg`, expanded, that an automatic review needs
    not run: as `route.skip_unaffected` does for other checks, its `unaffected_by` lists
    every path that changed since the head on which it passed, with its command and its
    shard `k/N`. `route` cannot do this itself, since it does not know N."""
    if decision.get("action") != "review" or not decision.get("auto"):
        return []
    heads, found, changed = decision.get("check_heads") or {}, [], {}
    for check in cfg["checks"]:
        if not check.get("shard") or not check.get("unaffected_by"):
            continue
        fingerprint = check_fingerprint(check["run"], check["shard"])
        since = (heads.get(check["name"]) or {}).get(fingerprint)
        if not isinstance(since, str):
            continue
        if since not in changed:
            changed[since] = changed_since(repo, since, head)
        if changed[since] is not None and unaffected(changed[since], check["unaffected_by"]):
            found.append({"name": check["name"], "since": since})
    return found


def artifact_name(group):
    """The artifact of the `verify` job that runs the checks of `group`: `nexkit-checks`
    for the one job that runs them all, which the other jobs read."""
    return f"nexkit-checks-{group}" if group else "nexkit-checks"


def _read_results(path):
    try:
        results = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(results, list):
        return None
    return [result for result in results if isinstance(result, dict)]


def read_parts(cfg, parts, skipped=None):
    """{job: (folder, results)} for each parallel check job of `cfg` that ran, in the
    order of `check_jobs`: the folder its artifact was downloaded to and the results of
    its `checks.json`, None when it left none. A job whose checks `route` all
    skipped (`skipped`) ran on no runner and is left out.

    When only one job left an artifact, the download puts it in `parts` itself; it
    belongs to the job whose checks it names."""
    parts, found = Path(parts), {}
    left_out = skipped_names(skipped)
    flat = _read_results(parts / "checks.json")
    for group, checks in check_jobs(cfg).items():
        if all(check["name"] in left_out for check in checks):
            continue
        folder = parts / artifact_name(group)
        results = _read_results(folder / "checks.json")
        names = {"setup", *(check["name"] for check in checks)}
        if results is None and flat is not None and {r.get("name") for r in flat} <= names:
            folder, results, flat = parts, flat, None
        found[group] = (folder, results)
    return found


def combine(cfg, parts, out_dir, skipped=None):
    """Join the results of the parallel `verify` jobs, each downloaded to
    `parts/<artifact_name>/`, into `out_dir` as one job would have left them: one
    `checks.json` in the order of `checks`, and each job's `results/<check>/` files. A
    setup that failed comes first, once, and the checks of its job are left out, as after
    a setup failure in one job. A job that left no result fails each of its checks, but a
    job whose checks `route` all skipped (`skipped`) ran on no runner: they pass.
    Returns the results (see `read_parts`)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    found, setups = {}, []
    left_out = skipped_names(skipped)
    ran = read_parts(cfg, parts, skipped)
    for group, checks in check_jobs(cfg).items():
        if group not in ran:
            for check in checks:
                found[check["name"]] = skipped_result(check, left_out[check["name"]])
            continue
        folder, results = ran[group]
        names = {"setup", *(check["name"] for check in checks)}
        if results is None:
            print(f"The check job `{group}` left no result.", flush=True)
            results = [
                {
                    "name": check["name"],
                    "run": check["run"],
                    "exit_code": None,
                    "passed": False,
                    "seconds": None,
                    "output": f"The check job `{group}` ended without a result.",
                }
                for check in checks
            ]
        for result in results:
            if result.get("name") == "setup":
                setups.append(result)
            elif result.get("name") in names:
                found[result["name"]] = result
        if (folder / RESULTS_DIR).is_dir():
            shutil.copytree(
                folder / RESULTS_DIR, out / RESULTS_DIR, symlinks=True, dirs_exist_ok=True
            )
    combined = setups[:1] + [found[c["name"]] for c in cfg["checks"] if c["name"] in found]
    (out / "checks.json").write_text(json.dumps(combined, indent=2))
    return combined


# How the run summary says that a check job ended, other than with success.
JOB_ENDS = {"failure": "failed", "cancelled": "cancelled", "timed_out": "timed out"}
# A `verify` job of one check job, as the Actions API names it: `nexkit / verify (unit)`.
CHECK_JOB = re.compile(r"verify \((.+)\)")


def check_job_runs(jobs):
    """{group: job} for the parallel check jobs among the jobs of a run attempt, as the
    Actions API lists them."""
    found = {}
    for job in jobs or []:
        match = CHECK_JOB.fullmatch(str(job.get("name") or "").rsplit(" / ", 1)[-1])
        if match:
            found[match.group(1)] = job
    return found


def _span(job):
    """(start, end) of a job that ran, or (None, None)."""
    job = job or {}
    start, end = parse_iso(job.get("started_at")), parse_iso(job.get("completed_at"))
    return (start, end) if start and end and end >= start else (None, None)


def _job_result(job, results):
    said = []
    conclusion = (job or {}).get("conclusion")
    if conclusion and conclusion != "success":
        said.append(JOB_ENDS.get(conclusion, str(conclusion).replace("_", " ")))
    if results is None:
        said.append("no result")
    else:
        checks = [r for r in results if r.get("name") != "setup"]
        failed = [r for r in checks if not r.get("passed")]
        if any(r.get("name") == "setup" and not r.get("passed") for r in results):
            said.append("setup failed")
        elif failed:
            said.append(f"{len(failed)} of {len(checks)} failed")
        else:
            said.append("passed")
    return ", ".join(said)


def _checks_seconds(results):
    """The seconds a job's checks ran, without its setup, from its `checks.json`."""
    seconds = [
        r.get("seconds")
        for r in results or []
        if r.get("name") != "setup"
        and isinstance(r.get("seconds"), int | float)
        and not isinstance(r.get("seconds"), bool)
    ]
    return sum(seconds) if seconds else None


def jobs_summary(cfg, parts, skipped=None, run=None, jobs=None, now=None, error=None):
    """The `combine` job's section of the run summary, which shows the run as a whole: a
    line with the run's time so far, how long it waited before its first job started and
    the time from the first check job's start to the last one's end; then one row per check
    job that ran (see `read_parts`), longest first, with its result, its time and its
    checks' time. The run waited for the job that ended last, which is the first row
    unless it started later than the others: then it is marked, with how much later.

    `run` is the run attempt and `jobs` its jobs, from the Actions API; without them, or
    with the `error` of reading them, the table has no times."""
    ran = read_parts(cfg, parts, skipped)
    if not ran:
        return ""
    found = check_job_runs(jobs)
    rows = []
    for group, (_, results) in ran.items():
        start, end = _span(found.get(group))
        took = (end - start).total_seconds() if start else None
        rows.append((group, found.get(group), start, end, took, results))
    ended = [row for row in rows if row[3]]
    first = min(row[2] for row in ended) if ended else None
    last = max(ended, key=lambda row: row[3]) if ended else None

    said = []
    begun = parse_iso((run or {}).get("run_started_at") or (run or {}).get("created_at"))
    if begun:
        now = now or datetime.now(UTC)
        said.append(f"The run so far: **{duration((now - begun).total_seconds())}**")
        starts = [
            parse_iso(job.get("started_at"))
            for job in jobs or []
            if job.get("conclusion") != "skipped" and job.get("status") != "queued"
        ]
        starts = [start for start in starts if start]
        if starts:
            wait = max(0, (min(starts) - begun).total_seconds())
            said.append(f"waited **{duration(wait)}** before its first job started")
    if ended:
        span = (last[3] - first).total_seconds()
        said.append(f"check jobs: **{duration(span)}** from the first start to the last end")
    lines = ["### NexKit check jobs", ""]
    if said:
        lines += ["; ".join(said) + ".", ""]
    if error:
        lines += [f"No job times: the Actions API answered {one_line(error)[:300]}", ""]
    lines += ["| Check job | Result | Time | Checks |", "|---|---|---|---|"]
    # Longest first; a job without a time last, in the order of the checks.
    rows.sort(key=lambda row: (row[4] is None, -(row[4] or 0)))
    # A job that waited for a runner can end last without being the longest.
    late = last if last and rows[0][3] != last[3] else None
    for group, job, start, _, took, results in rows:
        name = code(group)
        if late and group == late[0]:
            later = duration((start - first).total_seconds())
            name += f" (ended last: started {later} late)"
        seconds = _checks_seconds(results)
        lines.append(
            f"| {name} | {_job_result(job, results)} "
            f"| {duration(took) if took is not None else NO_DATA} "
            f"| {duration(seconds) if seconds is not None else NO_DATA} |"
        )
    return "\n".join(lines) + "\n"
