import base64
import io
import json
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from nexkit import autopilot, host, item_state, progress
from nexkit import maintain as maintain_module
from nexkit import route as route_module
from nexkit.github import GitHubError
from nexkit.maintain import (
    BRANCH_KEPT,
    CLOSED,
    ON_BASE_FAILED,
    STALE_BRANCHES,
    TASKS,
    UNDECIDED,
    _rounds,
    close_on_base,
    close_parents,
    close_parents_safely,
    delete_stale_branches,
    enabled,
    held_action,
    holding_commit,
    limited_command,
    maintain,
    send_part_end,
)
from nexkit.state import render_run
from tests import support
from tests.support import BOT_LOGIN, FakeGitHub, make_config
from tests.test_host import restate, seed, split_stored
from tests.test_scenarios import reviewed_with

HEAD = "a" * 40
PARENTS = make_config(close_parent_issues=True)


def notes(gh, number):
    """The comments of issue `number` that are not its NexKit state comment."""
    return [
        comment for comment in gh.comments(number) if "nexkit:item-state" not in comment["body"]
    ]


class StaleBranchTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.delete_on_merge = True

    def closed_work(self, number, pull=None, head=HEAD, pull_state="closed", issue_state="closed"):
        """Issue `number`, its branch at `head`, and its pull request."""
        self.gh.add_issue(number, state=issue_state)
        self.gh.branches[f"nexkit/issue-{number}"] = head
        self.gh.add_pull(pull or number + 100, number, HEAD, state=pull_state)

    def test_a_sweep_deletes_the_branch_of_closed_work(self):
        self.closed_work(5)
        lines = delete_stale_branches(self.gh)
        self.assertEqual(self.gh.deleted, ["nexkit/issue-5"])
        self.assertEqual(lines, ["Deleted branch `nexkit/issue-5` of closed #5."])

    def test_it_deletes_a_few_per_sweep_and_the_next_sweep_goes_on(self):
        for number in range(1, STALE_BRANCHES + 3):
            self.closed_work(number)
        delete_stale_branches(self.gh)
        self.assertEqual(len(self.gh.deleted), STALE_BRANCHES)
        delete_stale_branches(self.gh)
        self.assertEqual(len(self.gh.deleted), STALE_BRANCHES + 2)

    def test_it_keeps_the_branch_of_work_that_goes_on(self):
        self.closed_work(5, issue_state="open")
        self.closed_work(6, pull_state="open")
        self.assertEqual(delete_stale_branches(self.gh), [])
        self.assertEqual(self.gh.deleted, [])

    def test_any_open_pull_request_of_the_branch_keeps_it(self):
        self.closed_work(5)
        self.gh.add_pull(106, 5, HEAD, state="open")
        self.assertEqual(delete_stale_branches(self.gh), [])

    def test_it_keeps_a_branch_that_an_open_pull_request_targets(self):
        self.closed_work(5)
        self.gh.add_pull(7, 8)
        self.gh.pulls[7]["base"] = {"ref": "nexkit/issue-5"}
        self.assertEqual(delete_stale_branches(self.gh), [])
        self.assertEqual(self.gh.deleted, [])

    def test_it_keeps_a_branch_that_nothing_else_holds(self):
        # It moved after its pull request ended, or it never had one.
        self.closed_work(5, head="b" * 40)
        self.gh.add_issue(6, state="closed")
        self.gh.branches["nexkit/issue-6"] = HEAD
        self.assertEqual(delete_stale_branches(self.gh), [])
        self.assertEqual(self.gh.deleted, [])

    def test_a_pull_request_from_a_fork_holds_nothing(self):
        self.closed_work(5)
        self.gh.pulls[105]["head"]["repo"] = {"full_name": "fork/app"}
        self.assertEqual(delete_stale_branches(self.gh), [])

    def test_it_leaves_other_branches_and_every_branch_with_the_setting_off(self):
        self.gh.branches["nexkit/issue-5-notes"] = HEAD
        self.assertEqual(delete_stale_branches(self.gh), [])
        self.closed_work(6)
        self.gh.delete_on_merge = False
        self.assertEqual(delete_stale_branches(self.gh), [])
        self.assertEqual(self.gh.deleted, [])

    def test_a_branch_it_could_not_delete_gets_one_comment_on_its_issue(self):
        self.closed_work(5)
        self.gh.delete_error = GitHubError(422, "Cannot delete this protected branch")
        lines = delete_stale_branches(self.gh)
        self.assertIn("could not delete branch `nexkit/issue-5`", lines[0])
        [comment] = self.gh.comments_matching(5, BRANCH_KEPT)
        self.assertIn("Cannot delete this protected branch", comment["body"])
        # It waits for a person, and holds no place of a later branch.
        self.closed_work(6)
        self.gh.delete_error = None
        self.assertEqual(
            delete_stale_branches(self.gh), ["Deleted branch `nexkit/issue-6` of closed #6."]
        )
        self.assertEqual(self.gh.deleted, ["nexkit/issue-6"])
        self.assertEqual(len(self.gh.comments_matching(5, BRANCH_KEPT)), 1)

    def test_a_person_cannot_stop_a_delete_with_the_marker_in_a_comment(self):
        self.closed_work(5)
        self.gh.human_comment(5, f"{BRANCH_KEPT} `nexkit/issue-5`")
        delete_stale_branches(self.gh)
        self.assertEqual(self.gh.deleted, ["nexkit/issue-5"])

    def test_agent_text_in_a_comment_of_nexkits_cannot_stop_a_delete(self):
        self.closed_work(5)
        text = f"Done.\n{BRANCH_KEPT} `nexkit/issue-5`"
        self.gh.comment(5, render_run({"command": "go", "status": "success"}, text))
        delete_stale_branches(self.gh)
        self.assertEqual(self.gh.deleted, ["nexkit/issue-5"])

    def test_a_note_that_someone_else_changed_cannot_stop_a_delete(self):
        self.closed_work(5)
        note = self.gh.comment(5, f"{BRANCH_KEPT} `nexkit/issue-5`\nKept.")
        note["editors"] = [BOT_LOGIN, "mallory"]
        delete_stale_branches(self.gh)
        self.assertEqual(self.gh.deleted, ["nexkit/issue-5"])
        # The same note, changed by the App alone, still does.
        self.gh.deleted.clear()
        note["editors"] = [BOT_LOGIN]
        delete_stale_branches(self.gh)
        self.assertEqual(self.gh.deleted, [])

    def test_an_issue_that_is_gone_or_a_listing_that_fails_stops_nothing(self):
        self.gh.branches["nexkit/issue-9"] = HEAD  # no such issue
        self.closed_work(10)
        with mock.patch.object(self.gh, "issue", wraps=self.gh.issue) as issue:
            issue.side_effect = lambda n: (_ for _ in ()).throw(GitHubError(404, "gone"))
            self.assertEqual(delete_stale_branches(self.gh), [])
        with mock.patch.object(self.gh, "branches_like", side_effect=GitHubError(500, "down")):
            self.assertIn("Could not list", delete_stale_branches(self.gh)[0])

    def test_every_sweep_cleans_up_also_without_autopilot(self):
        self.closed_work(5)
        cfg = make_config(conflicts={"auto_resolve": True})
        lines = maintain(self.gh, {"task": "sweep"}, cfg, workflow="nexkit.yml", ref="main")
        self.assertIn("Deleted branch `nexkit/issue-5` of closed #5.", lines)

    def on_base(self):
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, HEAD)
        target = {"pr": 6, "issue": 5, "base": "main", "merge_base": "c" * 40}
        return close_on_base(self.gh, make_config(), target, commit="d" * 40)

    def test_closing_a_pull_request_the_base_branch_holds_deletes_its_branch(self):
        outcome, text, _ = self.on_base()
        self.assertEqual(outcome, "already_on_base")
        self.assertEqual(self.gh.deleted, ["nexkit/issue-5"])
        self.assertIn("Deleted branch `nexkit/issue-5`.", text)

    def test_with_the_setting_off_that_branch_stays(self):
        self.gh.delete_on_merge = False
        _, text, _ = self.on_base()
        self.assertEqual(self.gh.deleted, [])
        self.assertNotIn("branch `", text)

    def test_the_round_names_a_branch_it_could_not_delete_and_the_close_stays(self):
        self.gh.delete_error = GitHubError(403, "Resource not accessible by integration")
        outcome, text, _ = self.on_base()
        self.assertEqual(outcome, "already_on_base")
        self.assertEqual(self.gh.issues[5]["state"], "closed")
        self.assertIn("Could not delete branch `nexkit/issue-5`", text)
        self.assertIn("Resource not accessible", text)

    def test_a_branch_another_open_pull_request_comes_from_stays(self):
        self.gh.add_pull(7, 5, HEAD)
        self.gh.pulls[7]["base"] = {"ref": "release/1"}
        _, text, _ = self.on_base()
        self.assertEqual(self.gh.deleted, [])
        self.assertIn("Kept branch `nexkit/issue-5`, the head of #7.", text)

    def test_a_branch_an_open_pull_request_targets_stays_there_too(self):
        self.gh.add_pull(7, 8)
        self.gh.pulls[7]["base"] = {"ref": "nexkit/issue-5"}
        _, text, _ = self.on_base()
        self.assertEqual(self.gh.deleted, [])
        self.assertIn("Kept branch `nexkit/issue-5`, the base branch of #7.", text)


class CloseAnswerTests(unittest.TestCase):
    def test_an_answer_that_only_closes_the_issue_closes_it_as_not_planned(self):
        from nexkit.maintain import maintain

        gh = FakeGitHub()
        gh.add_issue(5)
        decision = {
            "action": "maintain",
            "task": "close_answer",
            "issue": 5,
            "answer": "Close the issue as not reproduced",
            "asked": "https://github.com/acme/app/actions/runs/9",
            "actor": "olivia",
            "comment_id": 7,
        }
        lines = maintain(gh, decision, make_config(), workflow="nexkit.yml", ref="main")
        self.assertEqual(
            lines,
            ["Closed #5 as not planned: @olivia answered Close the issue as not reproduced."],
        )
        self.assertEqual(
            (gh.issues[5]["state"], gh.issues[5]["state_reason"]), ("closed", "not_planned")
        )
        [comment] = gh.comments(5)
        self.assertIn(
            "@olivia answered [the questions NexKit asked]"
            "(https://github.com/acme/app/actions/runs/9) with `Close the issue as not "
            "reproduced`, which only closes this issue",
            comment["body"],
        )
        self.assertIn((7, "rocket"), gh.reactions)
        # Closed meanwhile: nothing more.
        self.assertEqual(
            maintain(gh, decision, make_config(), workflow="nexkit.yml", ref="main"),
            ["#5 is closed already."],
        )
        self.assertEqual(len(gh.comments(5)), 1)


class CloseParentTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(1, title="Epic")
        for number in (2, 3):
            self.gh.add_issue(number, title=f"Part {number}")
            self.gh.parents[number] = 1
        split_stored(self.gh, PARENTS, 1)

    def close(self, number, reason="completed"):
        self.gh.issues[number].update(state="closed", state_reason=reason)

    def test_closes_the_parent_when_the_last_sub_issue_closes(self):
        self.close(2)
        self.assertEqual(close_parents(self.gh, PARENTS, 2), [])
        self.assertEqual(self.gh.issues[1]["state"], "open")
        self.close(3, "not_planned")
        lines = close_parents(self.gh, PARENTS, 3)
        self.assertEqual(lines, ["Closed #1 as completed: all its sub-issues are closed."])
        self.assertEqual(
            (self.gh.issues[1]["state"], self.gh.issues[1]["state_reason"]), ("closed", "completed")
        )
        [note] = notes(self.gh, 1)
        self.assertIn("- #2: completed\n- #3: not planned", note["body"])

    def test_agent_text_in_the_latest_comment_of_nexkits_does_not_pass_for_the_note(self):
        self.close(2)
        self.close(3)
        text = f"Done.\n{CLOSED}"
        self.gh.comment(1, render_run({"command": "go", "status": "success"}, text))
        close_parents(self.gh, PARENTS, 3)
        self.assertEqual(self.gh.issues[1]["state"], "closed")
        [note] = self.gh.comments_matching(1, "because all its sub-issues are closed")
        self.assertTrue(note["body"].startswith(CLOSED))

    def test_a_close_note_that_someone_else_changed_is_not_the_latest_note(self):
        self.close(2)
        self.close(3)
        note = self.gh.comment(1, f"{CLOSED}\nNexKit closed this issue.")
        note["editors"] = ["mallory"]
        close_parents(self.gh, PARENTS, 3)
        self.assertEqual(len(self.gh.comments_matching(1, CLOSED)), 2)
        # One that the App alone wrote counts, as the guard of a run that lost the close.
        self.gh.issues[1].update(state="open")
        note["editors"] = [BOT_LOGIN]
        state = [c for c in self.gh.comments(1) if "nexkit:item-state" in c["body"]]
        self.gh.issue_comments[1][:] = [*state, note]
        close_parents(self.gh, PARENTS, 3)
        self.assertEqual(len(self.gh.comments_matching(1, CLOSED)), 1)

    def test_a_note_that_someone_else_changed_does_not_pass_for_the_once_only_note(self):
        self.close(2, "not_planned")
        self.close(3, "duplicate")
        close_parents(self.gh, PARENTS, 3)
        [note] = self.gh.comments_matching(1, UNDECIDED)
        note["editors"] = [BOT_LOGIN]
        close_parents(self.gh, PARENTS, 3)
        self.assertEqual(len(self.gh.comments_matching(1, UNDECIDED)), 1)
        note["editors"] = [BOT_LOGIN, "mallory"]
        close_parents(self.gh, PARENTS, 3)
        self.assertEqual(len(self.gh.comments_matching(1, UNDECIDED)), 2)

    def test_a_parent_another_run_closes_at_the_same_moment_is_left_to_it(self):
        self.close(2)
        self.close(3)
        self.gh.closed_by_other.add(1)
        self.assertEqual(close_parents(self.gh, PARENTS, 3), [])
        self.assertEqual(self.gh.issues[1]["state"], "closed")
        # The run whose close went through comments; this one, which may have lost to a
        # person, says nothing.
        self.assertEqual(notes(self.gh, 1), [])
        # Any other failure is still an error.
        self.gh.issues[1].update(state="open")
        self.gh.closed_by_other.clear()
        self.gh.close_errors[1] = GitHubError(403, "Forbidden")
        with self.assertRaises(GitHubError):
            close_parents(self.gh, PARENTS, 3)

    def test_a_parent_whose_sub_issues_were_all_not_planned_stays_open(self):
        self.close(2, "not_planned")
        self.close(3, "duplicate")
        lines = close_parents(self.gh, PARENTS, 3)
        self.assertEqual(lines, ["Left #1 open: none of its sub-issues was completed."])
        self.assertEqual(self.gh.issues[1]["state"], "open")
        [note] = notes(self.gh, 1)
        self.assertIn(UNDECIDED, note["body"])
        self.assertIn("A person should decide", note["body"])
        close_parents(self.gh, PARENTS, 3)  # the same event again adds no second note
        self.assertEqual(len(notes(self.gh, 1)), 1)
        # Nor does the run of the other part after a sweep's mention came between them.
        self.gh.comment(1, "@olivia a person is needed: decide whether to close it.")
        close_parents(self.gh, PARENTS, 2)
        self.assertEqual(len(self.gh.comments_matching(1, UNDECIDED)), 1)

    def test_goes_up_the_tree(self):
        self.gh.add_issue(10, title="Roadmap")
        self.gh.add_issue(9, title="Done before", state="closed", reason="completed")
        self.gh.parents.update({1: 10, 9: 10})
        split_stored(self.gh, PARENTS, 10)
        self.close(2)
        self.close(3)
        lines = close_parents(self.gh, PARENTS, 3)
        self.assertEqual(len(lines), 2)
        self.assertEqual(self.gh.issues[10]["state"], "closed")

    def test_untouched_cases(self):
        self.close(2)
        self.close(3)
        self.gh.issues[1].update(state="closed", state_reason="not_planned")
        self.assertEqual(close_parents(self.gh, PARENTS, 3), [])
        self.assertEqual(self.gh.issues[1]["state_reason"], "not_planned")
        self.assertFalse(notes(self.gh, 1))
        self.gh.add_issue(7)
        self.assertEqual(close_parents(self.gh, PARENTS, 7), [])  # no parent

    def test_a_parent_in_another_repository_is_left_alone(self):
        self.close(2)
        self.close(3)
        self.gh.issues[1]["repository_url"] = "https://api.github.com/repos/acme/other"
        self.assertEqual(close_parents(self.gh, PARENTS, 3), [])
        self.assertEqual(self.gh.issues[1]["state"], "open")
        self.gh.issues[1]["repository_url"] = "https://api.github.com/repos/ACME/app"
        self.assertEqual(len(close_parents(self.gh, PARENTS, 3)), 1)

    def test_sub_issues_closed_together_close_the_parent_once(self):
        self.close(2)
        self.close(3)
        close_parents(self.gh, PARENTS, 2)
        self.gh.issues[1]["state"] = "open"  # the second run read it before the first closed it
        close_parents(self.gh, PARENTS, 3)
        self.assertEqual(len(notes(self.gh, 1)), 1)

    def test_errors_become_a_line(self):
        self.close(2)
        self.close(3)
        self.gh.close_errors[1] = GitHubError(403, "Forbidden")
        [line] = close_parents_safely(self.gh, PARENTS, 3)
        self.assertIn("Could not check the parent issue of #3: GitHub API 403", line)

    def test_maintain_runs_the_task(self):
        self.close(2)
        self.close(3)
        decision = {"action": "maintain", "task": "parents", "issue": 3}
        maintain(self.gh, decision, make_config(close_parent_issues=True))
        self.assertEqual(self.gh.issues[1]["state"], "closed")


class ParentAsksTheEngineTests(unittest.TestCase):
    """Every caller that closes a parent asks the engine first (`host.part_ended`), at every
    level: the parent stays open when it answers `stays`, whatever the sub-issues say."""

    CFG = make_config(close_parent_issues=True, merge={"auto": True})

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(1, title="Epic")
        self.gh.add_issue(2, title="Part")
        self.gh.parents[2] = 1
        self.gh.add_issue(5, title="Part")
        self.gh.parents[5] = 1
        self.gh.issues[2].update(state="closed", state_reason="completed")

    def stays(self):
        return mock.patch.object(host, "part_ended", return_value="stays")

    def asked_not_closed(self, ended, parent=1):
        ended.assert_called()
        self.assertEqual(self.gh.issues[parent]["state"], "open")
        self.assertFalse(self.gh.comments_matching(parent, CLOSED))

    def test_the_parents_task_leaves_the_parent_open_when_the_engine_says_stays(self):
        self.gh.issues[5].update(state="closed", state_reason="completed")
        decision = {"action": "maintain", "task": "parents", "issue": 5}
        with self.stays() as ended:
            maintain(self.gh, decision, self.CFG)
        self.asked_not_closed(ended)

    def test_a_change_the_base_branch_holds_leaves_the_parent_open_when_the_engine_says_stays(self):
        self.gh.add_pull(6, 5, HEAD)
        target = {"pr": 6, "issue": 5, "base": "main", "merge_base": "c" * 40}
        with self.stays() as ended:
            outcome, _, _ = close_on_base(self.gh, self.CFG, target, commit="d" * 40)
        self.assertEqual(outcome, "already_on_base")
        self.assertEqual(self.gh.issues[5]["state"], "closed")
        self.asked_not_closed(ended)

    def test_a_round_that_finds_no_change_leaves_the_parent_open_when_the_engine_says_stays(self):
        from nexkit import report

        agent = {"output": {"no_change": "Fixed by 8b9cb87."}}
        # The implement round is on its way, which the engine answers to `go`.
        go = host._event(
            "requested", 5, None, "go-5-1", what="go", by=None, note="", plan=None, title="Part"
        )
        support.store_steps(self.gh, self.CFG, 5, [go])
        with self.stays() as ended:
            report._no_change(self.gh, self.CFG, {"issue": 5}, agent)
        self.assertEqual(self.gh.issues[5]["state"], "closed")
        self.asked_not_closed(ended)

    def test_autopilots_close_step_leaves_the_parent_open_when_the_engine_says_stays(self):
        from nexkit import autopilot

        step = {"number": 5, "reason": "it is done", "finding": "Nothing to do.", "plan_url": ""}
        with self.stays() as ended:
            autopilot.close(self.gh, self.CFG, step, "nexkit.yml", "main")
        self.assertEqual(self.gh.issues[5]["state"], "closed")
        self.asked_not_closed(ended)

    def test_autopilots_sweep_of_a_parent_asks_the_engine_for_the_part_that_closed_last(self):
        from nexkit import autopilot

        self.gh.issues[5].update(state="closed", state_reason="not_planned")
        self.gh.issues[2]["closed_at"] = "2026-01-01T00:00:00Z"
        self.gh.issues[5]["closed_at"] = "2026-02-01T00:00:00Z"
        with self.stays() as ended:
            autopilot.close(self.gh, self.CFG, {"number": 1, "parent": True}, "nexkit.yml", "main")
        self.assertEqual(ended.call_args.args[4:], (5, "dropped"))
        self.asked_not_closed(ended)

    def test_the_merge_leaves_the_parent_open_when_the_engine_says_stays(self):
        from nexkit import report

        self.gh.issues[5].update(state="closed", state_reason="completed")
        self.gh.add_pull(6, 5, head_sha=HEAD)
        target = {"issue": 5, "pr": 6, "head": HEAD, "state": {}}
        with self.stays() as ended:
            report._parent_ends(self.gh, self.CFG, target, {"state": "accepted"}, None)
        self.asked_not_closed(ended)

    def test_a_parent_two_levels_up_closes_only_as_the_engine_answers_at_both_levels(self):
        self.gh.add_issue(9, title="Goal")
        self.gh.parents[1] = 9
        self.gh.issues[5].update(state="closed", state_reason="completed")
        # Closed at the first level, kept at the second.
        with mock.patch.object(host, "part_ended", side_effect=["close", "stays"]) as ended:
            close_parents(self.gh, self.CFG, 5)
        self.assertEqual([call.args[2] for call in ended.call_args_list], [1, 9])
        self.assertEqual([call.args[4] for call in ended.call_args_list], [5, 1])
        self.assertEqual(self.gh.issues[1]["state"], "closed")
        self.assertEqual(self.gh.issues[9]["state"], "open")
        # A parent that stays ends the climb.
        self.gh.issues[1].update(state="open")
        with mock.patch.object(host, "part_ended", return_value="stays") as ended:
            close_parents(self.gh, self.CFG, 5)
        self.assertEqual(ended.call_count, 1)
        self.assertEqual(self.gh.issues[9]["state"], "open")
        # Both answer close.
        self.gh.issues[1].update(state="open")
        with mock.patch.object(host, "part_ended", return_value="close"):
            close_parents(self.gh, self.CFG, 5)
        self.assertEqual((self.gh.issues[1]["state"], self.gh.issues[9]["state"]), ("closed",) * 2)

    def test_a_refusal_leaves_the_parent_open_with_a_line_for_the_log(self):
        self.gh.issues[5].update(state="closed", state_reason="completed")
        with mock.patch.object(host, "part_ended", side_effect=host.Refused("no rule")):
            lines = close_parents(self.gh, self.CFG, 5)
        self.assertEqual(lines, ["Left #1 as it is: NexKit's engine refused to decide: no rule"])
        self.assertEqual(self.gh.issues[1]["state"], "open")

    def test_a_parent_with_more_sub_issues_than_a_state_holds_goes_by_the_parts_it_holds(self):
        self.gh.issues[2].update(state_reason="not_planned")
        for number in range(20, 31):
            self.gh.add_issue(number)
            self.gh.parents[number] = 1
        # The split holds the first ten sub-issues, all open when it is stored.
        split_stored(self.gh, self.CFG, 1)
        for number in range(20, 31):
            self.gh.issues[number].update(state="closed", state_reason="not_planned")
        self.gh.issues[5].update(state="closed", state_reason="not_planned")
        none_completed = ["Left #1 open: none of its sub-issues was completed."]
        self.assertEqual(close_parents(self.gh, self.CFG, 5), none_completed)
        # A completed one beyond the ten that a state holds is not sent to the engine, so a
        # person decides.
        self.gh.issues[30].update(state_reason="completed")
        self.assertEqual(close_parents(self.gh, self.CFG, 5), none_completed)
        self.gh.issues[20].update(state_reason="completed")
        self.assertEqual(
            close_parents(self.gh, self.CFG, 5),
            ["Closed #1 as completed: all its sub-issues are closed."],
        )


class AnswerSplitTests(unittest.TestCase):
    """A writer's `/nexkit split` on issue 1, which NexKit planned and a person split by hand
    into the sub-issues 5, 6 and 7 (`maintain.answer_split`)."""

    CFG = PARENTS

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(1, title="Epic")
        for number in (5, 6, 7):
            self.gh.add_issue(number, title=f"Part {number}")
            self.gh.parents[number] = 1
        seed(self.gh, self.CFG, 1)
        restate(self.gh, 1, state="awaitingApproval")

    def close(self, *numbers, reason="completed"):
        for number in numbers:
            self.gh.issues[number].update(state="closed", state_reason=reason)

    def split(self, parts=(), body=None, cfg=None):
        comment = self.gh.human_comment(1, body or "/nexkit split " + " ".join(map(str, parts)))
        decision = {
            "task": "split",
            "issue": 1,
            "parts": list(parts),
            "actor": "alice",
            "comment_id": comment["id"],
        }
        return maintain(self.gh, decision, cfg or self.CFG)

    def routed(self, body):
        """`maintain` of what `route` decides for a writer's comment `body` on issue 1."""
        comment = self.gh.human_comment(1, body)
        event = {
            "action": "created",
            "issue": {"number": 1},
            "comment": {
                "id": comment["id"],
                "body": body,
                "user": {"login": "alice", "type": "User"},
            },
        }
        decision = route_module.route(self.gh, "issue_comment", event)
        self.assertEqual(decision["task"], "split")
        return maintain(self.gh, decision, self.CFG)

    def replies(self):
        return [c["body"] for c in notes(self.gh, 1) if c["user"]["login"] == BOT_LOGIN]

    def doc(self):
        return item_state.read(self.gh, 1)[1]

    def test_a_signature_below_the_command_is_not_read_and_the_reply_says_so(self):
        self.close(5)
        self.routed("/nexkit split #5 #6 #7\n\n🤖 Generated with [a tool](https://example.com)")
        doc = self.doc()
        self.assertEqual(doc["state"], "split")
        self.assertEqual([p["item"] for p in doc["parts"]], ["5", "6", "7"])
        [reply] = self.replies()
        self.assertIn("@alice named #5, #6 and #7 as the parts of this issue", reply)
        self.assertIn("NexKit read only the command's line, not the text below it.", reply)

    def test_a_reply_without_text_below_does_not_mention_it(self):
        self.split([5, 6])
        [reply] = self.replies()
        self.assertNotIn("below", reply)

    def test_no_number_names_every_sub_issue(self):
        self.split([])
        [reply] = self.replies()
        self.assertIn("named every sub-issue of this issue, #5, #6 and #7, as its parts", reply)

    def test_a_refusal_also_says_when_text_below_was_not_read(self):
        self.gh.add_issue(9)
        self.routed("/nexkit split #9\n\nSee #5.")
        [reply] = self.replies()
        self.assertIn("#9 is not a sub-issue", reply)
        self.assertIn("not the text below it.", reply)

    def test_a_number_that_is_not_a_sub_issue_stores_nothing_and_says_why(self):
        self.gh.add_issue(9)
        before = item_state.read(self.gh, 1)
        self.close(5)
        self.split([5, 9])
        self.assertEqual(item_state.read(self.gh, 1), before)
        self.assertEqual(
            self.replies(),
            ["NexKit stored nothing: #9 is not a sub-issue of this issue in this repository."],
        )

    def test_without_a_closed_part_it_replies_with_the_parts_and_stores_nothing(self):
        before = item_state.read(self.gh, 1)
        self.split([5, 6])
        self.assertEqual(item_state.read(self.gh, 1), before)
        [reply] = self.replies()
        self.assertIn("@alice named #5 and #6 as the parts of this issue", reply)
        self.assertIn("records the split when the first of them closes", reply)

    def test_a_closed_part_stores_the_split_with_the_parts_it_names(self):
        self.close(5)
        lines = self.split([5, 6, 7])
        doc = self.doc()
        self.assertEqual(doc["state"], "split")
        self.assertEqual([p["item"] for p in doc["parts"]], ["5", "6", "7"])
        self.assertEqual(self.gh.issues[1]["state"], "open")
        self.assertIn("NexKit stored the split.", self.replies()[0])
        self.assertEqual(lines[0], "Took #5, #6 and #7 as the parts of #1.")

    def test_a_split_by_hand_keeps_ten_parts_whatever_autopilot_max_parts_says(self):
        ten = list(range(5, 15))
        for number in ten[3:]:
            self.gh.add_issue(number, title=f"Part {number}")
            self.gh.parents[number] = 1
        self.close(5)
        cfg = make_config(close_parent_issues=True, autopilot={"max_parts": 4})
        self.split(ten, cfg=cfg)
        doc = self.doc()
        self.assertEqual(doc["state"], "split")
        self.assertEqual([p["item"] for p in doc["parts"]], [str(n) for n in ten])
        self.assertIn("NexKit stored the split.", self.replies()[0])

    def test_every_named_part_closed_closes_the_parent_as_completed(self):
        self.close(5, 6, 7)
        self.split([5, 6, 7])
        self.assertEqual(self.gh.issues[1]["state"], "closed")
        self.assertEqual(self.gh.issues[1]["state_reason"], "completed")
        self.assertEqual(self.doc()["state"], "accepted")
        self.assertTrue(self.gh.comments_matching(1, CLOSED))

    def test_without_close_parent_issues_it_stores_the_split_and_leaves_the_close(self):
        cfg = make_config(close_parent_issues=False)
        self.close(5, 6, 7)
        self.split([5, 6, 7], cfg=cfg)
        self.assertEqual(self.gh.issues[1]["state"], "open")
        self.assertEqual(self.doc()["state"], "split")
        self.assertFalse(self.gh.comments_matching(1, CLOSED))

    def test_an_unnamed_open_sub_issue_stores_nothing_and_the_reply_says_when(self):
        self.close(5, 6)
        before = item_state.read(self.gh, 1)
        self.split([5])
        self.assertEqual(self.gh.issues[1]["state"], "open")
        self.assertEqual(item_state.read(self.gh, 1), before)
        self.assertIn(
            "once the open sub-issues that the comment does not name close", self.replies()[0]
        )

    def test_a_bare_command_takes_every_sub_issue(self):
        self.close(5)
        self.split()
        self.assertEqual([p["item"] for p in self.doc()["parts"]], ["5", "6", "7"])
        self.assertIn("#5, #6 and #7", self.replies()[0])

    def test_a_state_that_holds_a_split_already_decides_and_nothing_is_stored(self):
        self.close(5)
        split_stored(self.gh, self.CFG, 1)
        before = item_state.read(self.gh, 1)
        self.split([5])
        self.assertEqual(item_state.read(self.gh, 1), before)
        self.assertIn("already holds a split", self.replies()[0])

    def test_a_reply_quotes_nothing_of_the_comment(self):
        self.close(5)
        self.split([5], body="/nexkit split #5 @mallory")
        self.assertFalse(any("mallory" in reply for reply in self.replies()))


class PartEndTests(unittest.TestCase):
    """A part's end reaches its parent's stored state only through a `step` run in the
    parent's group: the part's run never writes the parent's state comment, and that `step` run
    writes nothing on GitHub but the state comment (`maintain.record_part_end`)."""

    CFG = make_config(close_parent_issues=True, merge={"auto": True})

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(1, title="Epic")
        self.gh.add_issue(2, title="Part", state="closed", reason="completed")
        self.gh.add_issue(5, title="Part")
        self.gh.parents.update({2: 1, 5: 1})
        split_stored(self.gh, self.CFG, 1)
        self.stored = [c for c in self.gh.comments(1) if "nexkit:item-state" in c["body"]]

    def spies(self):
        calls = []

        def spied(real):
            def spy(client, number, *args, **kwargs):
                calls.append(number)
                return real(client, number, *args, **kwargs)

            return spy

        patch = mock.patch.multiple(
            item_state, apply=spied(item_state.apply), write=spied(item_state.write)
        )
        return calls, patch

    def state_comments(self, number=1):
        return [c for c in self.gh.comments(number) if "nexkit:item-state" in c["body"]]

    def test_the_run_of_a_part_that_closes_never_writes_the_parent_s_state(self):
        self.gh.issues[5].update(state="closed", state_reason="completed")
        calls, patch = self.spies()
        with patch:
            lines = maintain(
                self.gh,
                {"action": "maintain", "task": "parents", "issue": 5},
                self.CFG,
                workflow="nexkit.yml",
                ref="main",
            )
        self.assertNotIn(1, calls)
        self.assertEqual(self.state_comments(), self.stored)
        self.assertIn("Sent the end of #5 to #1's queue.", lines)
        self.assertEqual(self.gh.issues[1]["state"], "closed")

    def test_the_merge_that_closes_a_part_never_writes_the_parent_s_state(self):
        from nexkit import report

        self.gh.issues[5].update(state="closed", state_reason="completed")
        self.gh.add_pull(6, 5)
        target = {"issue": 5, "pr": 6, "head": HEAD, "state": {}}
        calls, patch = self.spies()
        with patch:
            report._parent_ends(self.gh, self.CFG, target, {"state": "accepted"}, None)
            close_parents(self.gh, self.CFG, 5)
        self.assertNotIn(1, calls)
        self.assertEqual(self.state_comments(), self.stored)

    def test_the_part_sends_its_end_to_its_parent_s_queue_and_nothing_else(self):
        self.gh.issues[5].update(state="closed", state_reason="completed")
        before = list(self.gh.dispatches)
        lines = send_part_end(self.gh, 5, "nexkit.yml", "main")
        self.assertEqual(lines, ["Sent the end of #5 to #1's queue."])
        [sent] = self.gh.dispatches[len(before) :]
        self.assertEqual(sent["inputs"]["command"], "step")
        self.assertEqual((sent["inputs"]["number"], sent["inputs"]["note"]), ("1", "part 5"))
        # An issue with no parent sends nothing, and a failed dispatch is a line.
        self.assertEqual(send_part_end(self.gh, 1, "nexkit.yml", "main"), [])
        self.gh.dispatch_errors["nexkit.yml"] = GitHubError(500, "no")
        [line] = send_part_end(self.gh, 5, "nexkit.yml", "main")
        self.assertIn("Could not send the end of #5", line)

    def test_the_parent_s_step_run_stores_the_end_and_writes_nothing_else(self):
        self.gh.issues[5].update(state="closed", state_reason="completed")
        comments = {n: list(self.gh.comments(n)) for n in (2, 5)}
        issues = {n: dict(issue) for n, issue in self.gh.issues.items()}
        dispatches = list(self.gh.dispatches)
        decision = {"action": "maintain", "task": "part_ended", "issue": 1, "part": 5}
        revision = item_state.read(self.gh, 1)[1]["revision"]
        lines = maintain(self.gh, decision, self.CFG, workflow="nexkit.yml", ref="main")
        self.assertEqual(lines, ["Recorded the end of #5 in #1's state: close."])
        _, doc = item_state.read(self.gh, 1)
        self.assertEqual((doc["revision"], doc["state"]), (revision + 1, "accepted"))
        self.assertIn("part-1-5", doc["recentEvents"])
        self.assertEqual(len(self.state_comments()), 1)
        # Nothing else on GitHub changed: no close, no other comment, no dispatch.
        self.assertEqual(
            [c["body"] for c in self.gh.comments(1) if "nexkit:item-state" not in c["body"]], []
        )
        self.assertEqual({n: list(self.gh.comments(n)) for n in (2, 5)}, comments)
        self.assertEqual(self.gh.issues, issues)
        self.assertEqual(self.gh.dispatches, dispatches)

    def test_a_part_that_is_not_a_closed_sub_issue_of_the_parent_records_nothing(self):
        decision = {"action": "maintain", "task": "part_ended", "issue": 1, "part": 5}
        # Still open.
        [line] = maintain(self.gh, decision, self.CFG, workflow="nexkit.yml", ref="main")
        self.assertIn("#5 is not a closed sub-issue of #1", line)
        # Closed, but another parent's.
        self.gh.add_issue(9, title="Other")
        self.gh.issues[5].update(state="closed", state_reason="completed")
        self.gh.parents[5] = 9
        [line] = maintain(self.gh, decision, self.CFG, workflow="nexkit.yml", ref="main")
        self.assertIn("nothing is recorded", line)
        self.assertEqual(self.state_comments(), self.stored)

    def test_a_parent_with_no_state_comment_stores_nothing(self):
        self.gh.issue_comments[1] = [
            c for c in self.gh.comments(1) if "nexkit:item-state" not in c["body"]
        ]
        self.gh.issues[1].update(state="closed", state_reason="completed")
        self.gh.issues[5].update(state="closed", state_reason="completed")
        decision = {"action": "maintain", "task": "part_ended", "issue": 1, "part": 5}
        maintain(self.gh, decision, self.CFG, workflow="nexkit.yml", ref="main")
        self.assertEqual(self.state_comments(), [])

    def test_the_part_ended_task_runs_without_any_setting(self):
        self.assertTrue(enabled("part_ended", make_config()))


class OnBaseTests(unittest.TestCase):
    """A pull request whose base branch already holds its change."""

    BROUGHT = "b" * 40

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha="e" * 40)
        self.gh.on_base.add("e" * 40)
        row = {"round": 1, "trigger": "review (auto)", "url": "https://x/6/1", "status": "success"}
        self.gh.comment(6, render_run({**row, "outcome": "branch_updated"}))
        self.decision = {
            "action": "maintain",
            "task": "on_base",
            "issue": 5,
            "pr": 6,
            "base": "main",
            "head": "e" * 40,
            "merge_base": "c" * 40,
        }

    def history(self):
        """The pull request started at `0…`; its own commit changed one file, which `main`
        changed in a commit it merged since, and in one before it started."""
        start, own = "0" * 40, "1" * 40
        self.gh.own_commits[6] = [
            {"sha": own, "parents": [{"sha": start}]},
            {"sha": "2" * 40, "parents": [{"sha": own}, {"sha": "c" * 40}]},
        ]
        self.gh.commit_files[own] = ["scripts/compose.test.mjs"]
        commits = [{"sha": "a" * 40}, {"sha": self.BROUGHT}, {"sha": "c" * 40}]
        self.gh.compares[(start, "c" * 40)] = {"commits": commits}
        self.gh.path_history["scripts/compose.test.mjs"] = [self.BROUGHT, "9" * 40]

    def maintain(self, cfg=None):
        return maintain(self.gh, self.decision, cfg or make_config(), workflow="n.yml", ref="main")

    def test_names_the_commit_that_brought_the_change(self):
        self.history()
        self.assertEqual(holding_commit(self.gh, 6, "c" * 40), self.BROUGHT)
        # Two commits that changed its files since it started: NexKit names neither.
        self.gh.path_history["scripts/compose.test.mjs"].append("a" * 40)
        self.assertIsNone(holding_commit(self.gh, 6, "c" * 40))
        self.gh.pull_commits = mock.Mock(side_effect=GitHubError(500, "Server Error"))
        self.assertIsNone(holding_commit(self.gh, 6, "c" * 40))

    def test_closes_the_pull_request_and_its_issue_with_the_commit(self):
        self.history()
        self.assertEqual(self.maintain(), ["#6: already_on_base."])
        self.assertEqual(self.gh.pulls[6]["state"], "closed")
        self.assertEqual(
            (self.gh.issues[5]["state"], self.gh.issues[5]["state_reason"]), ("closed", "completed")
        )
        [note] = self.gh.comments(5)
        self.assertEqual(
            note["body"],
            f"NexKit closed #6 without merging: `main` already holds its change, brought by "
            f"{self.BROUGHT}.",
        )
        [row] = self.gh.run_comments(6)
        self.assertEqual(
            (row["run"]["status"], row["run"]["outcome"], row["run"]["on_base"]),
            ("success", "already_on_base", self.BROUGHT),
        )
        self.assertIn(
            f"`main` already holds the change of this pull request, brought by {self.BROUGHT}, "
            "so it changes no file against `main`. NexKit closed it without merging.\n\n"
            "Closed #5 as completed.",
            row["body"],
        )

    def test_without_a_commit_it_says_so_without_one(self):
        cfg = make_config(autopilot={"enabled": True})
        self.assertEqual(
            self.maintain(cfg), ["#6: already_on_base.", "Started an autopilot sweep."]
        )
        [note] = self.gh.comments(5)
        self.assertEqual(
            note["body"], "NexKit closed #6 without merging: `main` already holds its change."
        )
        self.assertNotIn("on_base", self.gh.run_comments(6)[0]["run"])

    def test_an_issue_its_commit_closes_at_the_same_moment_counts_as_closed(self):
        self.gh.add_issue(1, title="Epic")
        self.gh.parents[5] = 1
        self.gh.closed_by_other.add(5)
        cfg = make_config(close_parent_issues=True)
        split_stored(self.gh, cfg, 1)
        self.assertEqual(self.maintain(cfg), ["#6: already_on_base."])
        self.assertEqual(self.gh.issues[1]["state"], "closed")
        [row] = self.gh.run_comments(6)
        self.assertEqual(row["run"]["status"], "success")
        self.assertNotIn("attention", row["run"])
        self.assertIn(
            "#5 is closed: it closed at the same moment as NexKit's close.\n\n"
            "Closed #1 as completed",
            row["body"],
        )
        self.assertNotIn("Close it yourself", row["body"])

    def test_an_issue_it_cannot_close_waits_for_a_person(self):
        self.gh.close_errors[5] = GitHubError(403, "Resource not accessible by integration")
        self.assertEqual(self.maintain(), ["#6: on_base_failed."])
        self.assertEqual(self.gh.pulls[6]["state"], "closed")
        [row] = self.gh.run_comments(6)
        self.assertEqual(
            (row["run"]["status"], row["run"]["attention"]), ("failure", ON_BASE_FAILED)
        )
        self.assertIn("Could not close #5: GitHub API 403", row["body"])

    def test_runs_with_every_setting_off(self):
        self.assertTrue(enabled("on_base", make_config()))


class LostTaskTests(unittest.TestCase):
    def test_the_lost_task_stores_the_refusal_and_starts_the_sweep_even_when_it_cannot(self):
        gh = FakeGitHub()
        decision = {
            "action": "maintain",
            "task": "lost",
            "after": 81,
            "number": 5,
            "reason": "Refused.",
        }
        with (
            mock.patch("nexkit.autopilot.note_refused") as note,
            mock.patch("nexkit.autopilot.request_safely", return_value=["Sweep."]) as sweep,
        ):
            lines = maintain(gh, decision, make_config(), workflow="nexkit.yml", ref="main")
            note.assert_called_once_with(gh, 5, 81, "Refused.")
            self.assertEqual(lines, ["Sweep."])
            note.side_effect = GitHubError(500, "no")
            lines = maintain(gh, decision, make_config(), workflow="nexkit.yml", ref="main")
            self.assertEqual((lines, sweep.call_count), (["Sweep."], 2))
            # A decision of an older run names no issue: there is nothing to store.
            note.reset_mock()
            maintain(
                gh,
                {"action": "maintain", "task": "lost", "after": 81},
                make_config(),
                workflow="nexkit.yml",
                ref="main",
            )
            note.assert_not_called()


class ConfirmationTests(unittest.TestCase):
    """The run of a writer's edit of the plan comment sends a step only when the ticks confirm
    every criterion the review could not verify, on the head that its round ended on."""

    def reviewed(self, statuses=("met", "unverifiable")):
        pipe = reviewed_with(self, statuses)
        self.assertEqual(pipe.gh.merged, [])
        return pipe

    def sent(self, pipe):
        return [d for d in pipe.gh.dispatches if d["inputs"].get("note", "").startswith("criteria")]

    def test_it_sends_the_step_of_the_head_when_every_unverified_criterion_is_confirmed(self):
        pipe = self.reviewed()
        self.assertEqual(
            pipe.tick(1), ["#6: sent the confirmations of the criteria to #5's queue."]
        )
        [step] = self.sent(pipe)
        self.assertEqual(step["inputs"]["note"], f"criteria 6 {pipe.gh.pulls[6]['head']['sha']}")

    def test_it_sends_no_step_for_a_tick_made_before_the_round_started(self):
        pipe = self.reviewed()
        lines = pipe.tick(1, at="2025-12-31T00:00:00Z")
        self.assertIn("still not confirmed", lines[0])
        self.assertEqual(self.sent(pipe), [])

    def test_it_sends_no_step_when_the_head_moved_since_the_round(self):
        pipe = self.reviewed()
        pipe.gh.pulls[6]["head"]["sha"] = "e" * 40
        lines = pipe.tick(1)
        self.assertIn("the head moved", lines[0])
        self.assertEqual(self.sent(pipe), [])

    def test_it_sends_no_step_for_a_round_with_items_a_person_decides(self):
        pipe = self.reviewed()
        comment, run = _rounds(pipe.gh, 6)[-1]
        run["decide"] = ["Is the wording right?"]
        progress.edit_run(pipe.gh, 6, comment, run, "Waits.")
        lines = pipe.tick(1)
        self.assertIn("nothing for a person to decide", lines[0])
        self.assertEqual(self.sent(pipe), [])

    def test_it_sends_no_step_when_the_plan_and_the_review_differ_in_criteria(self):
        pipe = self.reviewed()
        [plan_comment] = pipe.gh.comments_matching(5, "nexkit:plan")
        plan_comment["body"] = plan_comment["body"].replace("- [ ] Another shows it.\n", "")
        plan_comment["revisions"] = [(BOT_LOGIN, plan_comment["body"], "2026-01-01T00:00:00Z")]
        decision = {"action": "maintain", "task": "criteria", "issue": 5, "pr": 6}
        lines = maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual(lines, ["#5: the plan and the review have different criteria."])

    def test_the_merge_names_every_writer_who_confirmed_and_asks_the_engine_by_its_own_name(self):
        pipe = self.reviewed(("unverifiable", "unverifiable"))
        pipe.tick(0)
        pipe.tick(1, login="alice")
        head = pipe.gh.pulls[6]["head"]["sha"]
        decision = {"action": "maintain", "task": "confirmed", "issue": 5, "pr": 6, "head": head}
        with mock.patch("nexkit.report.merge_waiting", return_value="merged.") as merge:
            lines = maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual(lines, ["merged."])
        step = merge.call_args.args[2]
        self.assertEqual(
            step["intro"], "@olivia and @alice confirmed the criteria the review could not verify."
        )
        doc = host.stored(pipe.gh, pipe.cfg, 5)[1]
        self.assertIn(f"criteria-6-{head}", doc["recentEvents"])

    def test_a_step_whose_confirmation_was_withdrawn_meanwhile_merges_nothing(self):
        pipe = self.reviewed()
        pipe.tick(1)
        [plan_comment] = pipe.gh.comments_matching(5, "nexkit:plan")
        cleared = plan_comment["body"].replace("- [x] Another shows it.", "- [ ] Another shows it.")
        plan_comment["body"] = cleared
        plan_comment["revisions"] = [
            *plan_comment["revisions"],
            ("olivia", cleared, "2099-01-01T00:00:00Z"),
        ]
        head = pipe.gh.pulls[6]["head"]["sha"]
        decision = {"action": "maintain", "task": "confirmed", "issue": 5, "pr": 6, "head": head}
        lines = maintain(pipe.gh, decision, pipe.cfg, workflow="nexkit.yml", ref="main")
        self.assertIn("still not confirmed", lines[0])
        pipe.drain()
        self.assertEqual(pipe.gh.merged, [])

    def test_the_tasks_run_only_with_merge_auto(self):
        for task in ("criteria", "confirmed"):
            self.assertTrue(enabled(task, make_config(merge={"auto": True})))
            self.assertFalse(enabled(task, make_config(merge={"auto": False})))


class HeldActionTests(unittest.TestCase):
    """A person's action that a transient GitHub error stopped in `route` (`held_action`)."""

    NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = make_config(merge={"auto": True})
        self.gh.add_issue(5)
        self.gh.add_pull(9, 5)
        self.slept = []

    def decision(self, reset_in=5, rate_limited=True, kind="approval", **fields):
        reset = None if reset_in is None else self.NOW + timedelta(minutes=reset_in)
        return {
            "action": "maintain",
            "task": "held",
            "kind": kind,
            "place": 9,
            "retry": {"issue": 5, "pr": 9, "review": 77},
            "names": {"pr": 9},
            "reset": reset and autopilot.iso(reset),
            "rate_limited": rate_limited,
            "at": autopilot.iso(self.NOW),
            "error": "GitHub API 503: Service Unavailable",
            **fields,
        }

    def run_job(self, decision=None, cfg=None, again=None, sleep=None):
        again = again or {"action": "none", "reason": "nothing", "reply_to": None}
        with (
            mock.patch("sys.stderr", io.StringIO()) as err,
            mock.patch.object(maintain_module.route, "held_again", return_value=again) as route,
        ):
            lines = held_action(
                self.gh,
                cfg or self.cfg,
                decision or self.decision(),
                "nexkit.yml",
                "main",
                now=lambda tz=None: self.NOW,
                sleep=sleep or self.slept.append,
            )
        return lines, err.getvalue(), route

    def test_it_posts_the_waiting_line_before_it_sleeps_and_routes_the_action_again(self):
        seen = []

        def sleep(seconds):
            seen.append((seconds, [c["body"] for c in self.gh.comments(9)]))

        _, _, route = self.run_job(sleep=sleep)
        [(seconds, bodies)] = seen
        self.assertEqual(seconds, 301.0)
        self.assertEqual(len(bodies), 1)
        self.assertIn("An approval of pull request #9 waits for GitHub's API rate limit", bodies[0])
        self.assertNotIn("@", bodies[0])
        route.assert_called_once()

    def test_a_waiting_line_that_github_refuses_is_logged_and_the_action_still_runs_again(self):
        with mock.patch.object(self.gh, "comment", side_effect=GitHubError(403, "rate limit")):
            _, err, route = self.run_job()
        self.assertIn("Could not post the waiting line", err)
        self.assertEqual(self.slept, [301.0])
        route.assert_called_once()

    def test_it_sleeps_until_the_reset_or_five_minutes_after_the_stop(self):
        cases = (
            ("a reset in 2 minutes", self.decision(reset_in=2), 121.0),
            ("a reset that has passed", self.decision(reset_in=-3), 0.0),
            ("a reset it does not know", self.decision(reset_in=None), 301.0),
            ("a server error", self.decision(reset_in=None, rate_limited=False), 301.0),
        )
        for name, decision, seconds in cases:
            with self.subTest(name):
                self.slept.clear()
                self.run_job(decision=decision)
                self.assertEqual(self.slept, [seconds])

    def test_a_second_stop_posts_its_reply_and_a_decision_to_maintain_runs(self):
        again = {"action": "none", "reason": "NexKit could not read it", "reply_to": 9}
        lines, _, _ = self.run_job(again=again)
        self.assertEqual(self.gh.comments(9)[-1]["body"], "NexKit could not read it")
        self.assertIn("NexKit could not read it", lines[0])
        found = {"action": "maintain", "task": "approved", "pr": 9}
        with mock.patch.object(maintain_module, "maintain", return_value=["merged"]) as ran:
            lines, _, _ = self.run_job(again=found)
        self.assertEqual(lines, ["merged"])
        ran.assert_called_once()

    def test_it_posts_and_sleeps_nothing_when_the_setting_of_its_action_is_off(self):
        off = make_config(merge={"auto": False})
        for kind in ("approval", "role", "confirmation", "edit"):
            with self.subTest(kind):
                lines, _, route = self.run_job(decision=self.decision(kind=kind), cfg=off)
                self.assertEqual((self.slept, self.gh.comments(9)), ([], []))
                route.assert_not_called()
                self.assertTrue(lines[0].startswith("Nothing to carry on"))

    def test_the_task_has_no_setting_and_the_maintain_job_runs_it(self):
        self.assertEqual(TASKS["held"], ())
        decision = self.decision()
        with mock.patch.object(maintain_module, "held_action", return_value=["ran"]) as ran:
            self.assertEqual(
                maintain(self.gh, decision, self.cfg, workflow="w", ref="main"), ["ran"]
            )
        ran.assert_called_once_with(self.gh, self.cfg, decision, "w", "main")


class LimitedCommandTests(unittest.TestCase):
    """A writer's command that GitHub's rate limit stopped in `route` (`limited_command`)."""

    NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = make_config()
        self.gh.add_issue(7)
        self.slept = []

    def decision(self, actor="olivia", command="plan", reset_in=5, target=7, **fields):
        reset = None if reset_in is None else self.NOW + timedelta(minutes=reset_in)
        return {
            "action": "maintain",
            "task": "limited",
            "target": target,
            "on_pull": False,
            "command": command,
            "note": "",
            "comment_id": 31,
            "actor": actor,
            "reset": reset and autopilot.iso(reset),
            "at": autopilot.iso(self.NOW),
            **fields,
        }

    def sleep(self, seconds):
        self.slept.append(seconds)

    def run_job(self, gh=None, decision=None, **kw):
        with mock.patch("sys.stderr", io.StringIO()):
            return limited_command(
                gh or self.gh,
                self.cfg,
                decision or self.decision(),
                "nexkit.yml",
                "main",
                now=lambda tz=None: self.NOW,
                sleep=self.sleep,
                **kw,
            )

    def test_it_sleeps_until_a_second_after_the_reset_and_calls_github_before_it_never(self):
        refusing = support.Stopping(
            self.gh, error=GitHubError(403, "API rate limit exceeded"), everything=True
        )

        def sleep(seconds):
            self.slept.append((seconds, len(refusing.calls)))
            refusing.recover()

        with mock.patch("sys.stderr", io.StringIO()):
            limited_command(
                refusing,
                self.cfg,
                self.decision(),
                "nexkit.yml",
                "main",
                now=lambda tz=None: self.NOW,
                sleep=sleep,
            )
        self.assertEqual(self.slept, [(301.0, 0)])

    def test_a_reset_that_has_passed_sleeps_no_time(self):
        self.run_job(decision=self.decision(reset_in=-3))
        self.assertEqual(self.slept, [0.0])

    def test_a_writer_stores_the_command_and_the_engines_wait_and_a_resume_step_follows(self):
        lines = self.run_job()
        self.assertEqual(len(lines), 1)
        doc = item_state.read(self.gh, 7)[1]
        [wait] = [w for w in doc["waits"] if w["for"] == "githubLimit"]
        self.assertEqual(wait["until"], "2026-12-18T09:05:00Z")
        # The writer's command was stored (`comment-31`), and the wait holds it back: the engine
        # counts no loss, and the writer's command stays theirs.
        self.assertIn("comment-31", doc["recentEvents"])
        self.assertEqual(doc["state"], "planning")
        self.assertEqual(
            [(a["kind"], a["until"]) for a in doc["pending"]], [("wait", "2026-12-18T09:05:00Z")]
        )
        self.assertEqual((doc["rounds"]["counted"], doc["again"].get("lost", 0)), (0, 0))
        self.assertTrue(doc["again"]["person"])
        [paused] = self.gh.run_comments(7)
        self.assertEqual(paused["run"]["status"], "paused")
        self.assertEqual(paused["run"]["limited"], "route")
        self.assertEqual(paused["run"]["resume"]["for"], "githubLimit")
        self.assertEqual(paused["run"]["resume"]["at"], "2026-12-18T09:05:00Z")
        [step] = self.gh.dispatches
        self.assertEqual(
            step["inputs"],
            {
                "command": "step",
                "number": "7",
                "note": f"resume {paused['id']}",
                "auto": "false",
            },
        )

    def test_a_far_reset_is_not_slept_for_and_the_waiting_run_starts_not_a_step(self):
        lines = self.run_job(decision=self.decision(reset_in=90))
        self.assertEqual(self.slept, [])
        doc = item_state.read(self.gh, 7)[1]
        [wait] = [w for w in doc["waits"] if w["for"] == "githubLimit"]
        self.assertEqual(wait["until"], "2026-12-18T10:30:00Z")
        self.assertEqual((doc["rounds"]["counted"], doc["again"].get("lost", 0)), (0, 0))
        [paused] = self.gh.run_comments(7)
        self.assertEqual(paused["run"]["status"], "paused")
        self.assertEqual(paused["run"]["resume"]["at"], "2026-12-18T10:30:00Z")
        self.assertIn("GitHub's API rate limit", paused["body"])
        self.assertNotIn("could not read when it resets", paused["body"])
        self.assertNotIn("@olivia", paused["body"].replace("`@olivia`", ""))
        [waiting] = self.gh.dispatches
        self.assertEqual(waiting["inputs"]["command"], "resume")
        self.assertNotEqual(waiting["inputs"]["command"], "step")
        self.assertEqual(len(lines), 1)
        self.assertIn("until 2026-12-18T10:30:00Z", lines[0])

    def test_an_unknown_reset_waits_for_the_retry_minutes_and_says_it_could_not_be_read(self):
        self.run_job(decision=self.decision(reset_in=None))
        self.assertEqual(self.slept, [])
        until = "2026-12-18T10:00:00Z"
        self.assertEqual(self.cfg["usage_limit"]["retry_minutes"], 60)
        doc = item_state.read(self.gh, 7)[1]
        [wait] = [w for w in doc["waits"] if w["for"] == "githubLimit"]
        self.assertEqual(wait["until"], until)
        [paused] = self.gh.run_comments(7)
        self.assertEqual(paused["run"]["resume"]["at"], until)
        self.assertIn("could not read when it resets", paused["body"])
        [waiting] = self.gh.dispatches
        self.assertEqual(waiting["inputs"]["command"], "resume")

    def test_a_wait_beyond_the_waiting_runs_reach_is_left_to_the_hourly_schedule(self):
        for name, cfg, reset_in in (
            ("no wait", make_config(usage_limit={"wait_minutes": 0}), 90),
            ("a reset past the window", self.cfg, 24 * 60 * 9),
        ):
            with self.subTest(name):
                self.gh.dispatches.clear()
                self.cfg = cfg
                self.run_job(decision=self.decision(reset_in=reset_in, target=7))
                self.assertEqual(self.gh.dispatches, [])
                self.assertEqual(self.slept, [])
                self.gh.issue_comments[7] = []

    def test_a_refused_waiting_run_leaves_the_paused_comment_and_is_logged(self):
        refusing = support.Stopping(self.gh, at=("dispatch", 0), error=GitHubError(502, "Bad"))
        lines = self.run_job(gh=refusing, decision=self.decision(reset_in=90))
        self.assertEqual(len(self.gh.run_comments(7)), 1)
        self.assertTrue(any("Could not start the run that waits" in line for line in lines), lines)

    def test_a_person_who_cannot_write_gets_the_reply_and_nothing_is_stored_or_sent(self):
        self.run_job(decision=self.decision(actor="bob"))
        [reply] = self.gh.comments(7)
        self.assertEqual(reply["body"], "@bob needs write access to run NexKit commands")
        self.assertEqual((item_state.read(self.gh, 7), self.gh.dispatches), ((None, None), []))

    def test_a_command_that_the_engine_refuses_gets_the_reply_route_gives(self):
        self.gh.close_issue(7)
        self.run_job()
        [reply] = self.gh.comments(7)
        self.assertEqual(reply["body"], "The issue is closed")
        self.assertEqual(self.gh.dispatches, [])

    def test_a_state_that_the_schema_refuses_gets_the_report_a_nexkit_issue_reply(self):
        doc = {"schemaVersion": 9, "revision": 3, "item": "7", "newField": 1}
        data = base64.b64encode(json.dumps(doc).encode()).decode()
        self.gh.comment(7, f"### NexKit state\n\n{item_state.PREFIX}{data} -->")
        self.run_job()
        [_, reply] = self.gh.comments(7)
        self.assertTrue(reply["body"].startswith(host.UNFIT_DO), reply["body"])
        self.assertEqual(self.gh.dispatches, [])

    def test_github_that_still_refuses_after_the_wait_gets_the_reply_to_comment_again(self):
        self.gh.comments_errors[7] = GitHubError(403, "API rate limit exceeded for installation")
        self.run_job()
        [reply] = self.gh.issue_comments[7]
        self.assertTrue(reply["body"].startswith(host.UNREAD_DO), reply["body"])
        self.assertEqual(self.gh.dispatches, [])
        # A reply that GitHub refuses too fails the job, with the error that stopped it.
        stopping = support.Stopping(self.gh, at=("comment", 0), error=GitHubError(502, "Bad"))
        self.gh.issue_comments[7].clear()
        with self.assertRaises(GitHubError) as raised:
            self.run_job(gh=stopping)
        self.assertEqual(raised.exception.status, 403)

    def test_the_task_has_no_setting_and_the_maintain_job_runs_it(self):
        self.assertEqual(TASKS["limited"], ())
        self.assertTrue(enabled("limited", make_config(usage_limit={"resume": False})))
        decision = self.decision(reset_in=-3)
        with mock.patch.object(maintain_module, "limited_command", return_value=["ran"]) as ran:
            self.assertEqual(
                maintain(self.gh, decision, self.cfg, workflow="w", ref="main"), ["ran"]
            )
        ran.assert_called_once_with(self.gh, self.cfg, decision, "w", "main")


if __name__ == "__main__":
    unittest.main()
