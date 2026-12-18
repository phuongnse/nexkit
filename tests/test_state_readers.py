"""Every function of `nexkit/` that reads an item's stored state, with that read failing.

The readers are found from the code, with `ast`: a function that calls `stored`,
`stored_or_unread`, or `item_state.read`, `find` or `apply`. Each has one driver in `READERS`,
which sets up a fake and gives the call of the reader. A reader without a driver, and a driver
without a reader, fail the first test. The second fails every read of a stored state, once with
GitHub's rate limit and once with a server error. A reader may raise the GitHub error or
`Unread`, or answer, but it may never end `Unfit` or leave the step to report a NexKit bug, in
what it returns or in a comment it posts: GitHub's failure is transient, never a bug.
"""

import contextlib
import io
import os
import unittest
from datetime import UTC, datetime
from unittest import mock

from nexkit import autopilot, context, host, item_state, maintain, report, status
from nexkit.github import GitHubError
from nexkit.state import render_run
from tests import answers, support
from tests.support import FakeGitHub, make_config, shown
from tests.test_host import HEAD, round_stored
from tests.test_report import decision

# The calls that read an item's stored state, as the dotted names that a call resolves to.
READS = {
    "host.stored",
    "host.stored_or_unread",
    "item_state.read",
    "item_state.find",
    "item_state.apply",
}

ERRORS = {
    403: lambda: GitHubError(403, "API rate limit exceeded for installation ID 1"),
    502: lambda: GitHubError(502, "Bad Gateway"),
}

NOW = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
START = {"basis": "b", "target": 5, "note": "", "remember": {}}
RUN = {"url": "https://github.com/acme/app/actions/runs/1", "command": "go", "status": "failure"}


def readers():
    """The names of the functions of `nexkit/` that read an item's stored state, outside
    `item_state` itself, which is the read that fails."""
    index = answers.Index(answers.real_sources())
    return {
        function.name
        for function in index.functions.values()
        if function.module != "item_state"
        and any(index.target(function, func) in READS for func, _ in function.calls)
    }


def run_comment(gh, **fields):
    """The newest run comment of issue 5, as the sweep reads a `/nexkit go`'s: (comment, run)."""
    comment = gh.comment(5, render_run({**RUN, **fields}, "Done."))
    return comment, {**RUN, **fields}


def comments(gh):
    return gh.comments(5)


def after_go(gh, cfg):
    comment, run = run_comment(gh)
    return lambda: host.after_go(
        gh, cfg, gh.issues[5], comment, run, {}, START, comments(gh), write=True
    )


def after_plan(gh, cfg):
    plan = gh.comment(5, "## Plan\n\nDo it.")
    run = {"url": RUN["url"], "command": "plan"}
    return lambda: host.after_plan(
        gh, cfg, gh.issues[5], plan, run, {}, START, comments(gh), write=True
    )


def stopped(gh, cfg):
    _, run = run_comment(gh)
    return lambda: host.stopped(gh, cfg, gh.issues[5], run, {}, START, comments(gh), write=True)


def vouched(gh, cfg):
    comment, run = run_comment(gh)
    gh.roles["alice"] = "write"
    gh.human_comment(5, "/nexkit trust", "alice")
    return lambda: host.vouched(gh, cfg, gh.issues[5], comment, run, {}, {}, write=True)


def lost_again(gh, cfg):
    record = {"command": "go", "target": 5, "at": "2026-10-11T04:50:00Z", "tries": 1}
    fields = {"command": "go", "target": 5, "note": "", "remember": {}}
    return lambda: host.lost_again(
        gh, cfg, gh.issues[5], record, NOW, "GitHub never started it", fields, write=True
    )


def stage_stop(gh, cfg, action="plan", **fields):
    """The decision of a stage on its way, stored as a new run's first state, for the stop of
    a stage that reads the stored state before it sends anything."""
    d = decision(action, **fields)
    for comment in list(gh.issue_comments[5]):
        if item_state.PREFIX in comment["body"]:
            gh.issue_comments[5].remove(comment)
    support.plan_running(gh, cfg, 5)
    return d


def stage_transient(gh, cfg):
    d = stage_stop(gh, cfg)
    return lambda: host.stage_transient(gh, cfg, d, NOW, "Overloaded", write=True)


def stage_limited(gh, cfg):
    d = stage_stop(gh, cfg)
    return lambda: host.stage_limited(gh, cfg, d, None, write=True)


def setup_updated(gh, cfg):
    d = stage_stop(gh, cfg)
    d.update(action="fix", pr=6)
    return lambda: host.setup_updated(gh, cfg, d, HEAD, write=True)


def stop_carried_on(gh, cfg):
    d = stage_stop(gh, cfg)
    return lambda: host.stop_carried_on(gh, cfg, gh.issues[5], d, {"status": "error"}, write=True)


def conflict_wait(gh, cfg):
    gh.pulls[6]["mergeable"] = False
    return lambda: autopilot._conflict_wait(gh, cfg, 5, 6)


def engine_wait(gh, cfg):
    return lambda: autopilot._engine_wait(gh, cfg, 5, 6, gh.pull(6))


def unrun(gh, cfg):
    return lambda: autopilot._unrun(
        gh, cfg, gh.issues[5], 6, comments(gh), [], START, NOW, lambda: {"state": "waits"}
    )


def round_ended(gh, cfg):
    d = decision("fix", pr=6, target=6, head="b" * 40)
    checks = {"conclusion": "success", "checks": []}
    review = ("done", {"verdict": "approve", "findings": []})
    return lambda: host.round_ended(gh, cfg, d, 6, HEAD, checks, review)


def round_published(gh, cfg):
    d = {"action": "implement", "issue": 5}
    return lambda: host.round_published(gh, cfg, d, 6, HEAD, {"output": {}}, None, True)


def approved(gh, cfg):
    run = {"url": RUN["url"], "outcome": "success"}
    return lambda: host.approved(gh, cfg, 5, 6, run, HEAD, "olivia")


def part_ended(gh, cfg):
    gh.add_issue(1)
    gh.parents[5] = 1
    return lambda: host.part_ended(gh, cfg, 1, gh.sub_issues(1), 5, "accepted")


def command(gh, cfg):
    return lambda: host.command(cfg, 5, "review", gh=gh, by="alice", source_id=7)


def closing_command(gh, cfg):
    return lambda: host.closing_command(
        gh, cfg, 5, "Close the issue", comments(gh), 7, branch="nexkit/issue-5", by="alice"
    )


def answer_split(gh, cfg):
    gh.add_issue(7)
    gh.parents[7] = 5
    d = {"issue": 5, "actor": "alice", "comment_id": 1, "parts": []}
    return lambda: maintain.answer_split(gh, cfg, d)


def uncarried_reply(gh, cfg):
    d = {"issue": 5, "pr": 6, "actor": "alice", "comment_id": 1, "head": HEAD}
    return lambda: maintain._uncarried_reply(gh, cfg, d)


def merged_again(gh, cfg):
    target = {"issue": 5, "pr": 6, "head": HEAD, "base": "main", "branch": "nexkit/issue-5"}
    row = {"round": 1, "url": RUN["url"]}
    return lambda: report._merged_again(
        gh, cfg, target, row, gh.pulls[6], False, "nexkit.yml", "main"
    )


def requirements_guard(gh, cfg):
    target = {"issue": 5, "pr": 6, "head": HEAD, "base": "main"}
    return lambda: report._requirements_guard(gh, cfg, target, "text")


def change_check_input(gh, cfg):
    d = decision("fix", pr=6, target=6)
    inputs = {"item": {"criteria": []}}
    return lambda: context.change_check_input(
        gh, d, gh.issues[5], comments(gh), gh.comments(6), inputs
    )


# One driver per reader: `driver(gh, cfg)` sets up the fake and gives the call of the reader.
READERS = {
    "autopilot._conflict_wait": conflict_wait,
    "autopilot._engine_wait": engine_wait,
    "autopilot._unrun": unrun,
    "context.change_check_input": change_check_input,
    "host.conflict_refusal": lambda gh, cfg: lambda: host.conflict_refusal(gh, cfg, 5, 6, "main"),
    "host.command_refusal": lambda gh, cfg: lambda: host.command_refusal(gh, cfg, 5, "review", 6),
    "host.store_created": lambda gh, cfg: lambda: host.store_created(gh, cfg, 5),
    "host.set_aside_state": lambda gh, cfg: lambda: host.set_aside_state(gh, cfg, 5, "alice", "go"),
    "host._take": lambda gh, cfg: lambda: host._take(gh, cfg, 5, 1, lambda _: None),
    "host.stored": lambda gh, cfg: lambda: host.stored(gh, cfg, 5),
    "host.stored_or_unread": lambda gh, cfg: lambda: host.stored_or_unread(gh, cfg, 5),
    "host.rounds_used": lambda gh, cfg: lambda: host.rounds_used(gh, cfg, 5),
    "host.fix_run_pending": lambda gh, cfg: lambda: host.fix_run_pending(gh, cfg, 5),
    "host.decide_all": lambda gh, cfg: lambda: host.decide_all(gh, cfg, 5, []),
    "host.requirements_round": lambda gh, cfg: lambda: host.requirements_round(
        gh, cfg, 5, comments(gh)
    ),
    "host.ends_without_change": lambda gh, cfg: lambda: host.ends_without_change(gh, cfg, 5),
    "host.split_moving": lambda gh, cfg: lambda: host.split_moving(gh, cfg, 5),
    "host.split_kept": lambda gh, cfg: lambda: host.split_kept(gh, cfg, 5),
    "host.close_done": lambda gh, cfg: lambda: host.close_done(gh, cfg, 5),
    "host.after_plan": after_plan,
    "host.change_notice": lambda gh, cfg: lambda: host.change_notice(gh, cfg, 5, comments(gh)),
    "host._plan_version": lambda gh, cfg: lambda: host._plan_version(gh, cfg, 5),
    "host.first_plan": lambda gh, cfg: lambda: host.first_plan(
        gh, cfg, gh.issues[5], {}, {}, write=True
    ),
    "host.vouched": vouched,
    "host.after_go": after_go,
    "host.stage_stopped": lambda gh, cfg: lambda: host.stage_stopped(
        gh, cfg, {"action": "implement", "issue": 5}, {"status": "error"}, write=True
    ),
    "host.plan_answered": lambda gh, cfg: lambda: host.plan_answered(
        gh, cfg, gh.issues[5], [], {}, write=True
    ),
    "host.stopped": stopped,
    "host.stage_transient": stage_transient,
    "host.stage_limited": stage_limited,
    "host.setup_updated": setup_updated,
    "host.stop_carried_on": stop_carried_on,
    "host.closing_command": closing_command,
    "host.command": command,
    "host.round_published": round_published,
    "host.round_ended": round_ended,
    "host._decided": lambda gh, cfg: lambda: host._decided(gh, cfg, 5, 6, [], False),
    "host.approved": approved,
    "host.part_ended": part_ended,
    "host.head_moved": lambda gh, cfg: lambda: host.head_moved(gh, cfg, 5, 6, "b" * 40),
    "host.stopped_counts": lambda gh, cfg: lambda: host.stopped_counts(
        gh, cfg, 5, 6, HEAD, False, write=True
    ),
    "host.lost_again": lost_again,
    "maintain._conflict_rounds_stored": lambda gh, cfg: lambda: maintain._conflict_rounds_stored(
        gh, 5
    ),
    "maintain._waiting_command": lambda gh, cfg: lambda: maintain._waiting_command(
        gh, cfg, 5, 6, 5, 0
    ),
    "maintain.answer_split": answer_split,
    "maintain._uncarried_reply": uncarried_reply,
    "report._updates_used": lambda gh, cfg: lambda: report._updates_used(gh, cfg, {"issue": 5}),
    "report._merged_again": merged_again,
    "report._requirements_guard": requirements_guard,
    "status._issue_state": lambda gh, cfg: lambda: status._issue_state(comments(gh)),
    "status._stored_state": lambda gh, cfg: lambda: status._stored_state(gh, gh.pulls[6]),
}


def texts(value):
    """Every string within `value`, which may be nested in dicts, lists and tuples."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in (*value.keys(), *value.values()):
            yield from texts(item)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from texts(item)


def fixture():
    """A fake with issue 5, its pull request 6 and a stored state, and a configuration."""
    gh = FakeGitHub()
    gh.add_issue(5)
    gh.add_pull(6, 5, head_sha=HEAD)
    cfg = make_config(conflicts={"auto_resolve": True}, autopilot={"enabled": True})
    round_stored(gh, cfg, 5, 6)
    return gh, cfg


class StateReadersTest(unittest.TestCase):
    def test_every_reader_has_a_driver(self):
        found, driven = readers(), set(READERS)
        self.assertEqual(
            (sorted(found - driven), sorted(driven - found)),
            ([], []),
            "the first list reads an item's stored state and has no driver in READERS, "
            "the second has a driver and no longer reads it",
        )

    def test_a_github_error_while_the_state_is_read_never_asks_for_a_bug_report(self):
        for name, driver in sorted(READERS.items()):
            for status_code, make in ERRORS.items():
                with self.subTest(reader=name, status=status_code):
                    self.run_reader(name, driver, make)

    def run_reader(self, name, driver, make):
        gh, cfg = fixture()
        call = driver(gh, cfg)
        reads = []

        def failing(*args, **kwargs):
            reads.append(args)
            raise make()

        returned = None
        with (
            mock.patch.object(item_state, "find", side_effect=failing),
            mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "4242"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            try:
                returned = call()
            except (GitHubError, host.Unread):
                pass
            except host.Unfit as raised:
                self.fail(f"{name} ended Unfit on GitHub's error: {raised}")
            except Exception as raised:
                self.fail(f"{name} raised {type(raised).__name__} before its read: {raised}")
        self.assertTrue(reads, f"{name} never reached the read of the stored state")
        for text in texts(returned):
            self.assertNotIn(host.UNFIT_DO, shown(text), f"{name} returned the bug report step")
        for comment in gh.issue_comments.values():
            for one in comment:
                self.assertNotIn(
                    host.UNFIT_DO, shown(one["body"]), f"{name} left the bug report step"
                )


if __name__ == "__main__":
    unittest.main()
