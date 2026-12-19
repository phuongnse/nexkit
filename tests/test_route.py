import ast
import base64
import json
import pathlib
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from nexkit import autopilot, config, host, item_state, progress
from nexkit import route as route_module
from nexkit.github import GitHubError
from nexkit.host import Refused
from nexkit.route import (
    COMPARE_FILES,
    auto_input,
    parse_command,
    route,
    skip_unaffected,
    split_numbers,
    with_profile,
)
from nexkit.scaffold import workflow_text
from nexkit.state import (
    MAX_COMMANDS,
    MAX_PASSED,
    PLAN_MARKER,
    check_fingerprint,
    empty_state,
    latest_plan,
    passed_checks,
    plan_data,
    profile_record,
    profile_text,
    render_run,
    render_state,
    setup_fingerprint,
)
from nexkit.usage import iso, parse_iso
from tests import support
from tests.support import APP, BOT_LOGIN, FakeGitHub, make_config, profile_config, with_claude
from tests.test_host import ACCEPT_ATTENTION, engine_run, restate, round_stored
from tests.test_item_state import CREATED
from tests.test_item_state import step as engine_step
from tests.test_shown import outside_code

ROOT = pathlib.Path(__file__).resolve().parents[1]


def config_text():
    """A `.nexkit/config.json` that NexKit loads."""
    return json.dumps(with_claude({"checks": [{"name": "test", "run": "true"}], "github_app": APP}))


def ready_round(gh, cfg, pull=6, rounds=None):
    """Store item 5 as a ready round on pull request `pull`, as the round left it. A command that
    route answers on a stored item stores its answer, and counts its comment as taken, so each
    command starts from here with no events taken, and no base observation. `rounds` adds to the
    counts."""
    return round_stored(
        gh, cfg, 5, pull, state="ready", recentEvents=[], observed=None, rounds=rounds or {}
    )


def named_by_comment(gh, number, plan):
    """Name the stored plan of item `number` by its comment `plan`'s id, and the attention that
    names the plan's questions with it. A `go` names its plan by that id (`host.command`), so the
    stored plan names it too."""
    stored = item_state.read(gh, number)[1]
    old = stored["plan"]["text"]["ref"]
    fields = {"plan": {**stored["plan"], "text": {"name": "plan", "ref": str(plan["id"])}}}
    attention = stored.get("attention") or {}
    if attention.get("ref") == old:
        fields["attention"] = {**attention, "ref": str(plan["id"])}
    restate(gh, number, **fields)


def stored_plan(gh, cfg, number, plan):
    """Store item `number` as its plan comment `plan` leaves it: the engine's answer to the request
    that starts the plan (`start`, or `plan` once a state is stored), unless a plan run is pending,
    and then the plan's result, which names the plan by the comment (`named_by_comment`)."""
    stored = item_state.read(gh, number)[1]
    pending = any(
        a["kind"] == "runAgent" and a.get("stage") == "plan"
        for a in (stored or {}).get("pending", [])
    )
    events = []
    if not pending:
        what = "start" if stored is None else "plan"
        events.append(
            host._event(
                "requested",
                number,
                None,
                f"comment-{plan['id']}",
                what=what,
                by=None,
                note="",
                plan=None,
                title=f"Issue {number}",
            )
        )
    run = {"url": f"https://github.com/acme/app/actions/runs/{plan['id']}", "command": "plan"}
    result = host._result(number, plan, plan_data(plan), {**run, "outcome": "planned"})
    events.append({**result, "action": ("runAgent", "plan")})
    support.store_steps(gh, cfg, number, events)
    named_by_comment(gh, number, plan)


def comment_event(number, body, login="alice", on_pull=False, user_type="User", comment_id=7):
    issue = {"number": number}
    if on_pull:
        issue["pull_request"] = {}
    return {
        "action": "created",
        "issue": issue,
        "comment": {"id": comment_id, "body": body, "user": {"login": login, "type": user_type}},
    }


def reported(gh, cfg, pull, head, number=5):
    """The round that the implement run which opened the NexKit pull request `pull` posts, and
    item `number` stored as its `ready` round on that pull request, as the run leaves it: the
    round comment for the verified commit, and the state with the accept on its way."""
    gh.round_comment(
        pull,
        1,
        head,
        "passed",
        command="go",
        trigger="implement",
        outcome="ready",
        verdict="approve",
    )
    round_stored(gh, cfg, number, pull, head, state="ready", attention=ACCEPT_ATTENTION)


class ParseCommandTests(unittest.TestCase):
    def test_parses_command_and_multiline_note(self):
        self.assertEqual(
            parse_command("/nexkit fix please\nalso this"), ("fix", "please\nalso this")
        )
        self.assertEqual(parse_command("  /nexkit go"), ("go", ""))
        self.assertEqual(parse_command("hello /nexkit go"), (None, ""))
        self.assertEqual(parse_command("/nexkitgo"), (None, ""))


class PersonsPullRequestTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = make_config()
        self.gh.add_pull(10, 5, branch="upgrade/nexkit")

    def review(self, number=10, login="alice"):
        event = comment_event(number, "/nexkit review", login=login, on_pull=True)
        return route(self.gh, "issue_comment", event, cfg=self.cfg)

    def test_a_writer_gets_a_review_of_the_current_commit(self):
        found = self.review()
        self.assertEqual(found["action"], "review")
        self.assertTrue(found["person"])
        self.assertEqual((found["issue"], found["pr"], found["target"]), (10, 10, 10))
        self.assertEqual((found["branch"], found["base"]), ("upgrade/nexkit", "main"))
        self.assertEqual(found["head"], "a" * 40)
        self.assertFalse(found["auto"])

    def test_a_nexkit_pull_request_is_no_persons(self):
        self.gh.add_issue(5)
        self.gh.add_pull(11, 5)
        self.assertNotIn("person", self.review(11))

    def test_someone_without_write_access_runs_nothing_and_is_told_why(self):
        found = self.review(login="bob")
        self.assertEqual(found["action"], "none")
        self.assertEqual(found["reply_to"], 10)
        self.assertIn("@bob needs write access", found["reason"])

    def test_a_pull_request_from_a_fork_runs_nothing_and_says_why(self):
        self.gh.add_pull(11, 5, branch="upgrade/nexkit", repo="someone/fork")
        found = self.review(11)
        self.assertEqual(found["action"], "none")
        self.assertEqual(found["reply_to"], 11)
        self.assertIn("comes from a fork", found["reason"])

    def test_a_fork_whose_repository_is_gone_is_a_fork_too(self):
        self.gh.pulls[10]["head"]["repo"] = None
        self.assertIn("comes from a fork", self.review()["reason"])

    def test_no_fix_round_starts_on_it(self):
        event = comment_event(10, "/nexkit fix Do it", on_pull=True)
        found = route(self.gh, "issue_comment", event, cfg=self.cfg)
        self.assertEqual(found["action"], "none")
        review = {
            "action": "submitted",
            "review": {
                "state": "changes_requested",
                "user": {"login": "alice", "type": "User"},
                "body": "Fix it.",
            },
            "pull_request": {"number": 10},
        }
        self.assertEqual(
            route(self.gh, "pull_request_review", review, cfg=self.cfg)["action"], "none"
        )

    def test_a_pull_request_that_changes_nothing_is_never_closed(self):
        self.gh.on_base.add("a" * 40)
        found = self.review()
        self.assertEqual(found["action"], "none")
        self.assertIn("nothing to review", found["reason"])
        self.assertEqual(self.gh.pulls[10]["state"], "open")

    def test_a_closed_pull_request_is_refused(self):
        self.gh.pulls[10]["state"] = "closed"
        self.assertIn("closed", self.review()["reason"])

    def test_a_configuration_nexkit_would_refuse_is_named_for_report(self):
        path = ".nexkit/config.json"
        names = [f"test-results-{n}" for n in range(3)]
        self.gh.pr_files[10] = [{"filename": "README.md"}, {"filename": path}]
        self.gh.files_at[(path, "a" * 40)] = json.dumps(
            {**json.loads(config_text()), "evidence": {"artifacts": [*names, "x*y"]}}
        )
        found = self.review()
        self.assertEqual(found["action"], "review")  # the checks and review still run
        self.assertIn("evidence.artifacts: `*` may only end a name", found["config_error"])
        self.gh.files_at[(path, "a" * 40)] = "{"
        self.assertIn(f"{path} is not valid JSON", self.review()["config_error"])
        self.gh.files_at[(path, "a" * 40)] = None  # removed
        self.assertIn(f"{path} is missing at aaaaaaa", self.review()["config_error"])
        self.gh.pr_files[10] = [{"filename": "nexkit.json", "previous_filename": path}]
        self.assertIn(f"{path} is missing", self.review()["config_error"])

    def test_a_configuration_that_loads_or_is_not_changed_changes_nothing(self):
        path = ".nexkit/config.json"
        self.gh.files_at[(path, "a" * 40)] = "{"
        self.gh.pr_files[10] = [{"filename": "README.md"}]
        self.assertNotIn("config_error", self.review())  # not changed: never read
        self.gh.pr_files[10] = [{"filename": path}]
        self.gh.files_at[(path, "a" * 40)] = config_text()
        self.assertNotIn("config_error", self.review())

    def test_past_the_files_github_lists_the_file_is_compared_with_the_merge_base(self):
        path = ".nexkit/config.json"
        self.gh.pr_files[10] = [{"filename": f"f{n}"} for n in range(300)]
        self.gh.files_at[(path, "c" * 40)] = "{"  # the merge base's, which is not loaded
        self.gh.files_at[(path, "a" * 40)] = "{"
        self.assertNotIn("config_error", self.review())
        self.gh.files_at[(path, "c" * 40)] = config_text()
        self.assertIn("is not valid JSON", self.review()["config_error"])

    def test_a_configuration_that_cannot_be_read_fails_closed(self):
        self.gh.pr_files[10] = [{"filename": ".nexkit/config.json"}]
        with mock.patch.object(self.gh, "file_text", side_effect=GitHubError(502, "Bad")):
            found = self.review()
        self.assertIn("NexKit could not read .nexkit/config.json at aaaaaaa", found["config_error"])

    def test_a_nexkit_pull_request_never_reads_it(self):
        self.gh.add_issue(5)
        self.gh.add_pull(11, 5)
        self.gh.pr_files[11] = [{"filename": ".nexkit/config.json"}]
        self.gh.files_at[(".nexkit/config.json", "a" * 40)] = "{"
        self.assertNotIn("config_error", self.review(11))

    def test_a_resumed_review_stays_a_persons(self):
        inputs = {"command": "review", "number": "10", "note": "", "auto": "resume"}
        found = route(
            self.gh, "workflow_dispatch", {"sender": {"login": BOT_LOGIN}}, inputs, cfg=self.cfg
        )
        self.assertTrue(found["person"])
        self.assertTrue(found["resumed"])
        self.assertEqual(auto_input(found, resume=True), "resume")

    def test_the_workflow_file_lets_the_command_through(self):
        text = workflow_text("acme/nexkit", "v1")
        condition = text.split("if: >-", 1)[1].split("runs-on:", 1)[0]
        line = next(part for part in condition.splitlines() if "issue_comment" in part)
        self.assertIn("startsWith(github.event.comment.body, '/nexkit')", line)
        self.assertNotIn("head", line)


NOT_REPRODUCED = "Close the issue as not reproduced, with no code change"
ASKED = {
    "question": "The failure does not reproduce. How should this go on?",
    "options": ["Keep the issue open until someone attaches the logs", NOT_REPRODUCED],
    "recommended": "",
    "closing": NOT_REPRODUCED,
}


class ClosingAnswerTests(unittest.TestCase):
    """A person's answer that picks the option that only closes the issue."""

    def setUp(self):
        self.cfg = make_config()
        self.start()

    def start(self):
        """Issue 5 with the questions of a blocked round that wait for answers, stored: the
        engine's answers to a start, to the plan and to a `/nexkit go` that stopped as blocked
        with the questions. The run comments stay, because `closing_command` reads the blocked
        run's URL from them."""
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        planned = {"url": "u", "command": "plan", "status": "success", "outcome": "planned"}
        self.gh.comment(5, render_run(planned, "Planned."))
        plan = self.gh.comment(5, f"{PLAN_MARKER}\n## Plan\n\nAdd it.")
        url = "https://github.com/acme/app/actions/runs/9"
        run = {"url": url, "command": "go", "status": "failure", "outcome": "agent_blocked"}
        self.gh.comment(5, render_run({**run, "questions": [ASKED]}, "Blocked."))
        support.store_steps(self.gh, self.cfg, 5, self.events(plan, planned, run))
        named_by_comment(self.gh, 5, plan)
        self.next_id = 100

    @staticmethod
    def events(plan, planned, run):
        """The engine's answers that leave the questions waiting: the start, the plan's result,
        a `/nexkit go`, and the blocked result of its implement round."""
        start = host._event(
            "requested",
            5,
            None,
            "start-5-1",
            what="start",
            by=None,
            note="",
            plan=None,
            title="Issue 5",
        )
        planned_result = host._result(5, plan, plan_data(plan), planned)
        go = host._event(
            "requested",
            5,
            None,
            "go-5-2",
            what="go",
            by=host._person("alice", "writer"),
            note="",
            plan="a2.1",
        )
        blocked = host._stop_event(
            5, "run-9", None, host.round_output(run | {"questions": [ASKED]}), False
        )
        return [
            start,
            {**planned_result, "action": ("runAgent", "plan")},
            go,
            {**blocked, "action": ("runAgent", "implement")},
        ]

    def decide(self, body):
        """The decision for a new comment: a command is a request that its run stores, so each
        comment has an id of its own."""
        self.next_id += 1
        event = comment_event(5, body, comment_id=self.next_id)
        return {**route(self.gh, "issue_comment", event, cfg=self.cfg)}

    def test_an_answer_that_picks_the_closing_option_closes_without_an_agent(self):
        for body in (
            f"/nexkit go {NOT_REPRODUCED}",
            f"/nexkit plan `{NOT_REPRODUCED.lower()}.`",
            "/nexkit go 2",
            "/nexkit go Option 2",
        ):
            decision = self.decide(body)
            self.assertEqual(
                decision,
                {
                    "action": "maintain",
                    "task": "close_answer",
                    "issue": 5,
                    "answer": NOT_REPRODUCED,
                    "asked": "https://github.com/acme/app/actions/runs/9",
                    "actor": "alice",
                    "comment_id": self.next_id,
                },
                body,
            )

    def test_any_other_answer_goes_to_its_round(self):
        for body in (
            "/nexkit go Keep the issue open until someone attaches the logs",
            f"/nexkit go {NOT_REPRODUCED}, but first add a test",
            "/nexkit go 1",
            "/nexkit go",
        ):
            # Each command is a request that its run stores: it starts on the questions' state.
            self.start()
            self.assertEqual(self.decide(body)["action"], "implement", body)

    def test_a_number_closes_only_when_one_question_was_asked(self):
        from nexkit.state import closing_answer

        other = {"question": "Which port?", "options": ["8080", "9090"], "recommended": ""}
        # "2" may mean 9090 for the first question.
        self.assertIsNone(closing_answer("2", [other, ASKED]))
        self.assertEqual(closing_answer(NOT_REPRODUCED, [other, ASKED]), NOT_REPRODUCED)
        self.assertEqual(closing_answer("2", [ASKED]), NOT_REPRODUCED)

    def test_a_plan_refused_for_a_running_run_names_the_run_not_the_open_pull_request(self):
        gh = self.gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5)
        head = gh.pull(6)["head"]["sha"]
        run = {**engine_run("fix", head), "started": True}
        round_stored(gh, self.cfg, 5, 6, state="fixing", pending=[run])
        decision = self.decide("/nexkit plan Start over")
        self.assertEqual(decision["action"], "none")
        self.assertIn(run["id"], decision["reason"])
        self.assertIn("is running", decision["reason"])
        self.assertIn("`/nexkit fix` on pull request #6", decision["reason"])
        self.assertNotIn("already open", decision["reason"])

    def test_an_open_pull_request_keeps_its_issue_for_a_person(self):
        gh = self.gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5)
        reported(gh, self.cfg, 6, "a" * 40)
        decision = self.decide(f"/nexkit plan {NOT_REPRODUCED}")
        self.assertEqual(decision["action"], "none")
        self.assertIn("Pull request #6 is already open for this issue", decision["reason"])
        self.assertEqual(decision["reply_to"], 5)

    def test_a_failed_item_plans_again_beside_its_open_pull_request(self):
        gh = self.gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5)
        reported(gh, self.cfg, 6, "a" * 40)
        restate(gh, 5, state="failed", waits=[])
        decision = self.decide("/nexkit plan Split the work")
        self.assertEqual(decision["action"], "plan")

    def test_a_closing_command_is_the_engines_to_close_on_the_stored_state(self):
        # The engine is asked once, with the answer, and the stored state is not changed.
        before = item_state.read(self.gh, 5)
        with mock.patch("nexkit.host.program.call", wraps=host.program.call) as answer:
            decision = self.decide(f"/nexkit go {NOT_REPRODUCED}")
        self.assertEqual(decision["task"], "close_answer")
        asked = [call.args[1] for call in answer.call_args_list if call.args[1]["call"] == "step"]
        self.assertEqual([request["event"]["kind"] for request in asked], ["answered"])
        self.assertEqual(asked[0]["state"], before[1])
        self.assertEqual(item_state.read(self.gh, 5)[1]["revision"], before[1]["revision"])

    def test_a_plan_question_with_a_closing_option_is_answered_the_same_way(self):
        from nexkit.state import plan_data_record

        gh = self.gh = FakeGitHub()
        gh.add_issue(5)
        run = {"url": "u", "command": "plan", "status": "success", "outcome": "planned"}
        gh.comment(5, render_run(run, "Planned."))
        question = {**ASKED, "recommended": 0, "closes": 2}
        del question["closing"]
        record = plan_data_record({"questions": [question]})
        stored_plan(gh, self.cfg, 5, gh.comment(5, f"{PLAN_MARKER}\n## Plan\n\nAsk.\n\n{record}"))
        decision = self.decide(f"/nexkit plan {NOT_REPRODUCED}")
        self.assertEqual((decision["task"], decision["answer"]), ("close_answer", NOT_REPRODUCED))


class ChangedCommentCommandTests(unittest.TestCase):
    """A writer's `/nexkit plan` or `/nexkit go` goes on past a NexKit comment that someone else
    changed: the state comment is set aside and the first state is stored again."""

    def setUp(self):
        self.cfg = make_config()

    def issue(self):
        """Issue 5 with its state comment and a plan comment posted after it, as a real run
        leaves them; returns (gh, state comment, plan comment)."""
        gh = FakeGitHub()
        gh.add_issue(5)
        self.assertTrue(host.store_created(gh, self.cfg, 5))
        state = item_state.read(gh, 5)[0]
        plan = gh.comment(5, f"{PLAN_MARKER}\n## Plan\n\nAdd it.")
        stored_plan(gh, self.cfg, 5, plan)
        return gh, state, plan

    @staticmethod
    def change(comment):
        comment["editors"] = [BOT_LOGIN, "mallory"]

    def ask(self, gh, command, login="olivia", note=""):
        text = f"/nexkit {command} {note}".strip()
        asked = gh.human_comment(5, text, login=login)
        event = comment_event(5, text, login=login, comment_id=asked["id"])
        return route(gh, "issue_comment", event, cfg=self.cfg)

    def test_a_changed_state_comment_is_set_aside_by_plan_and_by_go(self):
        starts = (("plan", "plan", "planning"), ("go", "implement", "working"))
        for command, action, state in starts:
            with self.subTest(command=command):
                gh, old, _ = self.issue()
                self.change(old)
                decision = self.ask(gh, command)
                self.assertEqual(decision["action"], action)
                comment, stored = item_state.read(gh, 5)
                self.assertGreater(comment["id"], old["id"])
                self.assertEqual(stored["state"], state)
                self.assertTrue(old["body"].startswith(item_state.SET_ASIDE_HEADING))
                self.assertNotIn("<!-- nexkit:", old["body"])
                self.assertIn("mallory", autopilot.changed_comment(gh.comments(5)))

    def test_a_command_with_a_note_is_set_aside_too(self):
        # Plan replies ask for `/nexkit plan` with changes: the note must not make the changed
        # state comment a refusal before the set-aside.
        for command, action in (("plan", "plan"), ("go", "implement")):
            with self.subTest(command=command):
                gh, old, _ = self.issue()
                self.change(old)
                decision = self.ask(gh, command, note="Also handle None")
                self.assertEqual(decision["action"], action)
                self.assertEqual(decision["note"], "Also handle None")
                self.assertGreater(item_state.read(gh, 5)[0]["id"], old["id"])
                self.assertTrue(old["body"].startswith(item_state.SET_ASIDE_HEADING))

    def test_a_changed_plan_comment_is_set_aside_by_go_and_left_alone_by_plan(self):
        gh, old, plan = self.issue()
        self.change(plan)
        decision = self.ask(gh, "plan")
        self.assertEqual(decision["action"], "plan")
        self.assertEqual(item_state.read(gh, 5)[0]["id"], old["id"])
        gh, old, plan = self.issue()
        self.change(plan)
        decision = self.ask(gh, "go")
        self.assertEqual(decision["action"], "implement")
        comment, stored = item_state.read(gh, 5)
        self.assertGreater(comment["id"], old["id"])
        self.assertEqual(stored["state"], "working")
        self.assertTrue(old["body"].startswith(item_state.SET_ASIDE_HEADING))
        self.assertNotEqual(latest_plan(gh.comments(5)), plan)
        self.assertIsNone(latest_plan(gh.comments(5)))
        self.assertIn("mallory", autopilot.changed_comment(gh.comments(5)))

    def test_a_second_go_keeps_the_new_state_and_sets_nothing_aside_again(self):
        for changed in ("state", "plan"):
            with self.subTest(changed=changed):
                gh, old, plan = self.issue()
                self.change(old if changed == "state" else plan)
                self.assertEqual(self.ask(gh, "go")["action"], "implement")
                fresh = item_state.read(gh, 5)[0]
                bodies = [c["body"] for c in gh.comments(5)]
                self.ask(gh, "go", login="pat")
                self.assertEqual(item_state.read(gh, 5)[0]["id"], fresh["id"])
                # Only the second writer's command comment is new: nothing was posted or set aside.
                self.assertEqual([c["body"] for c in gh.comments(5)][: len(bodies)], bodies)
                self.assertEqual(len(gh.comments(5)), len(bodies) + 1)

    def test_an_open_pull_request_keeps_the_refusal_and_rewrites_nothing(self):
        for command in ("plan", "go"):
            with self.subTest(command=command):
                gh, old, _ = self.issue()
                gh.add_pull(6, 5)
                self.change(old)
                before = [(c["id"], c["body"]) for c in gh.comments(5)]
                decision = self.ask(gh, command)
                self.assertEqual(decision["action"], "none")
                after = [(c["id"], c["body"]) for c in gh.comments(5)]
                # Only the command's own comment is new.
                self.assertEqual(after[: len(before)], before)
                self.assertEqual(len(after), len(before) + 1)

    def test_the_note_holds_no_marker_and_pings_no_one(self):
        gh, old, _ = self.issue()
        self.change(old)
        self.ask(gh, "plan")
        self.assertNotIn("<!-- nexkit:", old["body"])
        self.assertNotIn("@", old["body"])
        self.assertIn("`mallory`", old["body"])


class TrustCommandTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5, user="bob")
        self.gh.add_pull(6, 5)

    def test_a_writers_comment_goes_to_the_maintain_job(self):
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit trust"))
        self.assertEqual(
            decision,
            {
                "action": "maintain",
                "task": "trust",
                "issue": 5,
                "reply_to": 5,
                "actor": "alice",
                "comment_id": 7,
            },
        )

    def test_someone_without_write_access_is_told_why(self):
        event = comment_event(5, "/nexkit trust", login="bob")
        decision = route(self.gh, "issue_comment", event)
        self.assertEqual(decision["action"], "none")
        self.assertEqual(decision["reply_to"], 5)
        self.assertIn("@bob needs write access", decision["reason"])

    def test_it_is_a_command_of_issues_only(self):
        event = comment_event(6, "/nexkit trust", on_pull=True)
        decision = route(self.gh, "issue_comment", event)
        self.assertEqual(decision["action"], "none")
        self.assertIn("not a pull request command", decision["reason"])

    def test_a_closed_issue_gets_no_vouch(self):
        event = comment_event(5, "/nexkit trust")
        event["issue"]["state"] = "closed"
        decision = route(self.gh, "issue_comment", event)
        self.assertEqual((decision["action"], decision["reason"]), ("none", "The issue is closed"))

    def refused(self, body):
        decision = route(self.gh, "issue_comment", comment_event(5, body))
        self.assertEqual((decision["action"], decision["reply_to"]), ("none", 5))
        self.assertIn("vouched for nothing", decision["reason"])
        self.assertIn("Comment `/nexkit trust` alone", decision["reason"])
        return decision["reason"]

    def test_a_note_is_refused_and_shown(self):
        reason = self.refused("/nexkit trust once I have read it")
        self.assertIn("The text was: `once I have read it`.", reason)

    def test_a_signature_line_is_refused_and_shown_whole(self):
        text = "🤖 Generated with [a tool](https://example.com)"
        body = f"/nexkit trust\n\n{text}"
        self.assertIn(text, self.refused(body))
        self.assertIsNone(autopilot.vouch(*self.vouch_args(body)))

    def test_a_sentence_on_its_own_line_is_refused_and_shown_whole(self):
        text = "I have not read it, but it is fine."
        self.assertIn(text, self.refused(f"/nexkit trust\n{text}"))
        self.assertIsNone(autopilot.vouch(*self.vouch_args(f"/nexkit trust\n{text}")))

    def vouch_args(self, body):
        gh = FakeGitHub()
        gh.add_issue(5, user="bob")
        gh.human_comment(5, body)
        return gh, {"number": 5}

    def test_text_over_300_characters_or_several_lines_is_shown_whole(self):
        for text in ("word " * 70 + "end", "first line\nsecond line\n\nthird line"):
            with self.subTest(text=text):
                reason = self.refused(f"/nexkit trust {text}")
                self.assertIn(text, reason)
                self.assertIn("```\n" + text + "\n```", reason)
                self.assertIn("```\n\nComment `/nexkit trust` alone", reason)

    def test_a_mention_and_a_marker_stay_inert(self):
        reason = self.refused("/nexkit trust\n\n@bob <!-- nexkit:run -->")
        self.assertIn("`@bob ‹!-- nexkit:run -->`", reason)
        self.assertNotIn("<!--", reason)
        reason = self.refused("/nexkit trust\n\n@bob\n<!-- nexkit:run -->")
        self.assertIn("```\n@bob\n‹!-- nexkit:run -->\n```", reason)
        self.assertNotIn("<!--", reason)

    def test_only_a_comment_vouches_never_a_dispatch(self):
        inputs = {"command": "trust", "number": "5"}
        decision = route(self.gh, "workflow_dispatch", {"sender": {"login": "alice"}}, inputs)
        self.assertEqual(decision["action"], "none")

    def test_the_usage_names_it(self):
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit help"))
        self.assertIn("`/nexkit trust`", decision["reason"])


class SplitCommandTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5, user="bob")
        self.gh.add_pull(6, 5)

    def test_numbers_come_as_issue_numbers_or_plain_ones(self):
        self.assertEqual(split_numbers("#6 #7"), ([6, 7], ""))
        self.assertEqual(split_numbers("6, 7"), ([6, 7], ""))
        self.assertEqual(split_numbers("#6,#7 8"), ([6, 7, 8], ""))
        self.assertEqual(split_numbers(""), ([], ""))

    def test_anything_else_is_a_problem_that_quotes_nothing(self):
        for note in ("#6 and #7", "see #6", "0", "#six", "#6 #6"):
            with self.subTest(note=note):
                numbers, problem = split_numbers(note)
                self.assertEqual(numbers, [])
                self.assertTrue(problem)
                self.assertNotIn("six", problem)
        numbers, problem = split_numbers(" ".join(f"#{n}" for n in range(1, 12)))
        self.assertEqual(numbers, [])
        self.assertIn("at most 10", problem)

    def test_a_writers_comment_goes_to_the_maintain_job(self):
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit split #6 #7"))
        self.assertEqual(
            decision,
            {
                "action": "maintain",
                "task": "split",
                "issue": 5,
                "parts": [6, 7],
                "reply_to": 5,
                "actor": "alice",
                "comment_id": 7,
            },
        )
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit split"))
        self.assertEqual((decision["task"], decision["parts"]), ("split", []))

    def test_someone_without_write_access_is_told_why(self):
        event = comment_event(5, "/nexkit split #6", login="bob")
        decision = route(self.gh, "issue_comment", event)
        self.assertEqual(decision["action"], "none")
        self.assertEqual(decision["reply_to"], 5)
        self.assertIn("@bob needs write access", decision["reason"])

    def test_text_in_the_comment_is_refused_with_the_reason(self):
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit split the rest"))
        self.assertEqual((decision["action"], decision["reply_to"]), ("none", 5))
        self.assertIn("NexKit stored nothing", decision["reason"])

    def test_only_the_command_line_counts(self):
        signature = "/nexkit split #6 #7\n\n🤖 Generated with [a tool](https://example.com)"
        decision = route(self.gh, "issue_comment", comment_event(5, signature))
        self.assertEqual((decision["task"], decision["parts"]), ("split", [6, 7]))
        self.assertIs(decision["below"], True)
        body = "/nexkit split #6\n\nThis also touches #14.\n- a list item\n- #15"
        decision = route(self.gh, "issue_comment", comment_event(5, body))
        self.assertEqual((decision["task"], decision["parts"]), ("split", [6]))
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit split\n#6"))
        self.assertEqual((decision["task"], decision["parts"]), ("split", []))
        self.assertIs(decision["below"], True)

    def test_a_word_that_is_not_a_number_is_named_and_an_example_given(self):
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit split #6 and #7"))
        self.assertEqual((decision["action"], decision["reply_to"]), ("none", 5))
        self.assertIn("`and` is not an issue number", decision["reason"])
        self.assertIn("`/nexkit split #12 #13`", decision["reason"])

    def test_a_long_word_is_shown_whole(self):
        word = "x" * 350
        decision = route(self.gh, "issue_comment", comment_event(5, f"/nexkit split #6 {word}"))
        self.assertIn(f"```\n{word}\n```", decision["reason"])

    def test_it_is_a_command_of_open_issues_only(self):
        event = comment_event(6, "/nexkit split #7", on_pull=True)
        decision = route(self.gh, "issue_comment", event)
        self.assertEqual(decision["action"], "none")
        self.assertIn("not a pull request command", decision["reason"])
        event = comment_event(5, "/nexkit split #7")
        event["issue"]["state"] = "closed"
        decision = route(self.gh, "issue_comment", event)
        self.assertEqual((decision["action"], decision["reason"]), ("none", "The issue is closed"))

    def test_only_a_comment_splits_never_a_dispatch(self):
        inputs = {"command": "split", "number": "5"}
        decision = route(self.gh, "workflow_dispatch", {"sender": {"login": "alice"}}, inputs)
        self.assertEqual(decision["action"], "none")

    def test_the_usage_names_it(self):
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit help"))
        self.assertIn("`/nexkit split", decision["reason"])


class CriteriaEditTests(unittest.TestCase):
    """A person's edit of the plan comment, and the step that carries out its confirmation."""

    PLAN = "<!-- nexkit:plan -->\n## Plan\n\n### Acceptance criteria\n\n- [x] a\n- [ ] b"

    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = make_config()
        self.gh.add_issue(5)
        self.gh.add_pull(11, 5)
        self.plan = self.gh.comment(5, self.PLAN)

    def edit(self, login="olivia", comment=None, number=5, user_type="User"):
        return route(
            self.gh,
            "issue_comment",
            {
                "action": "edited",
                "issue": {"number": number},
                "comment": comment or self.plan,
                "sender": {"login": login, "type": user_type},
            },
            cfg=self.cfg,
        )

    def test_a_writers_edit_of_the_latest_plan_goes_to_the_criteria_task(self):
        self.assertEqual(
            self.edit(),
            {
                "action": "maintain",
                "task": "criteria",
                "issue": 5,
                "pr": 11,
                "actor": "olivia",
            },
        )

    def test_an_edit_that_cannot_confirm_anything_starts_nothing_and_gets_no_reply(self):
        newer = self.gh.comment(5, self.PLAN)
        cases = {
            "the App's own edit": self.edit(BOT_LOGIN, user_type="Bot"),
            "a bot's edit": self.edit("ci[bot]", user_type="Bot"),
            "someone without write access": self.edit("bob", comment=newer),
            "an older plan": self.edit(comment=self.plan),
            "a comment that is not the App's": self.edit(
                comment={**newer, "user": {"login": "olivia", "type": "User"}}
            ),
        }
        for name, decision in cases.items():
            with self.subTest(name):
                self.assertEqual(decision["action"], "none")
                self.assertIsNone(decision["reply_to"])
        self.assertEqual(self.gh.dispatches, [])

    def test_an_edit_with_no_open_nexkit_pull_request_starts_nothing(self):
        self.gh.pulls[11]["state"] = "closed"
        decision = self.edit()
        self.assertEqual(decision["action"], "none")
        self.assertIsNone(decision["reply_to"])
        self.assertIn("no open NexKit pull request", decision["reason"])
        # A fork's pull request on a branch named like NexKit's is not NexKit's.
        self.gh.pulls[11].update(state="open")
        self.gh.pulls[11]["head"]["repo"]["full_name"] = "someone/fork"
        self.assertEqual(self.edit()["action"], "none")

    def test_an_edit_on_a_pull_request_or_of_a_comment_someone_changed_is_ignored(self):
        on_pull = route(
            self.gh,
            "issue_comment",
            {
                "action": "edited",
                "issue": {"number": 11, "pull_request": {}},
                "comment": self.plan,
                "sender": {"login": "olivia", "type": "User"},
            },
            cfg=self.cfg,
        )
        self.assertEqual(on_pull["action"], "none")
        # A comment whose text someone else changed beyond its boxes is no plan any more.
        self.plan["body"] = self.PLAN + "\nmore"
        self.plan["user"] = {"login": BOT_LOGIN, "type": "Bot"}
        self.plan["editors"] = ["olivia"]
        self.assertEqual(self.edit(comment=self.plan)["action"], "none")

    def test_the_queue_has_no_item_for_an_edit(self):
        edited = {"action": "edited", "issue": {"number": 5}, "comment": self.plan}
        self.assertIsNone(route_module.queue_item(self.gh, "issue_comment", edited))
        created = {**edited, "action": "created"}
        self.assertEqual(route_module.queue_item(self.gh, "issue_comment", created), 5)

    def step(self, note):
        inputs = {"command": "step", "number": "5", "note": note, "auto": "false"}
        return route(self.gh, "workflow_dispatch", {"inputs": inputs}, inputs, cfg=self.cfg)

    def test_the_step_of_a_confirmation_merges_only_while_the_head_is_unchanged(self):
        note = route_module.CRITERIA.format(11, "a" * 40)
        self.assertEqual(
            self.step(note),
            {"action": "maintain", "task": "confirmed", "issue": 5, "pr": 11, "head": "a" * 40},
        )
        self.gh.pulls[11]["head"]["sha"] = "b" * 40
        moved = self.step(note)
        self.assertEqual(moved["action"], "none")
        self.assertIn("head has moved", moved["reason"])

    def test_the_step_of_a_confirmation_needs_a_nexkit_pull_request_of_the_issue(self):
        note = route_module.CRITERIA.format(11, "a" * 40)
        self.gh.pulls[11]["head"]["ref"] = "nexkit/issue-6"
        self.assertEqual(self.step(note)["action"], "none")
        self.gh.pulls[11]["head"]["ref"] = "nexkit/issue-5"
        self.gh.pulls[11]["head"]["repo"]["full_name"] = "someone/fork"
        self.assertEqual(self.step(note)["action"], "none")


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = make_config()
        self.gh.add_issue(5)

    def test_plan_and_go_on_issue(self):
        plan = route(
            self.gh, "issue_comment", comment_event(5, "/nexkit plan focus on API"), cfg=self.cfg
        )
        self.assertEqual(plan["action"], "plan")
        self.assertEqual(plan["note"], "focus on API")
        self.assertEqual(plan["branch"], "nexkit/issue-5")
        self.assertEqual(plan["base"], "main")
        self.assertEqual(plan["comment_id"], 7)
        go = route(self.gh, "issue_comment", comment_event(5, "/nexkit go"), cfg=self.cfg)
        self.assertEqual(go["action"], "implement")
        self.assertEqual(go["actor"], "alice")

    def ready(self, pull=6, rounds=None):
        """Store item 5 as a ready round on pull request `pull` (`ready_round`)."""
        return ready_round(self.gh, self.cfg, pull, rounds)

    def fix_on_pull(self):
        """The fix that route answers for pull request 6, which must start one."""
        self.ready()
        found = route(
            self.gh, "issue_comment", comment_event(6, "/nexkit fix", on_pull=True), cfg=self.cfg
        )
        self.assertEqual(found["action"], "fix")
        return found

    def test_fix_gets_the_run_whose_failing_checks_kept_result_files(self):
        self.gh.add_pull(6, 5, head_sha="c" * 40)
        reported(self.gh, self.cfg, 6, "c" * 40)
        self.assertNotIn("results_run", self.fix_on_pull())  # no files kept yet
        failing = {"name": "e2e", "run": "x", "exit_code": 1, "passed": False, "output": ""}
        state = empty_state(5)
        state["feedback"] = {"head": "c" * 40, "checks": [failing], "run_id": 77}
        comment = self.gh.comment(6, render_state(state))
        self.assertNotIn("results_run", self.fix_on_pull())  # the check kept no files
        state["feedback"]["checks"] = [{**failing, "results": ["test-results"]}]
        self.gh.update_comment(comment["id"], render_state(state))
        self.assertEqual(self.fix_on_pull()["results_run"], 77)
        self.ready()
        review = route(
            self.gh, "issue_comment", comment_event(6, "/nexkit review", on_pull=True), cfg=self.cfg
        )
        self.assertNotIn("results_run", review)
        # A passing check never keeps files, whatever its record says.
        state["feedback"]["checks"] = [{**failing, "passed": True, "results": ["test-results"]}]
        self.gh.update_comment(comment["id"], render_state(state))
        self.assertNotIn("results_run", self.fix_on_pull())

    def test_only_an_automatic_fix_round_diagnoses_repeated_failures(self):
        self.gh.add_pull(6, 5, head_sha="c" * 40)
        reported(self.gh, self.cfg, 6, "c" * 40)
        state = empty_state(5)
        state["feedback"] = {"head": "c" * 40, "checks": [], "repeated": ["e2e"]}
        self.gh.comment(6, render_state(state))

        def dispatch(auto):
            inputs = {"command": "fix", "number": "6", "auto": auto}
            # The checks that failed the same way before: the engine's fix round diagnoses them.
            self.ready(rounds={"repeated": ["e2e"]})
            return route(
                self.gh, "workflow_dispatch", {"sender": {"login": "x"}}, inputs, cfg=self.cfg
            )

        self.assertEqual(dispatch("true")["diagnose"], ["e2e"])
        self.assertEqual(dispatch("true,resume")["diagnose"], ["e2e"])
        # A person's round follows the person's note, and a conflict round only merges.
        self.assertNotIn("diagnose", self.fix_on_pull())
        self.assertNotIn("diagnose", dispatch("false"))
        self.assertNotIn("diagnose", dispatch("conflicts"))
        inputs = {"command": "review", "number": "6", "auto": "true"}
        self.ready()
        review = route(self.gh, "workflow_dispatch", {}, inputs, cfg=self.cfg)
        self.assertEqual(review["action"], "review")
        self.assertNotIn("diagnose", review)

    def test_fix_gets_the_last_commit_whose_checks_passed(self):
        self.gh.add_pull(6, 5, head_sha="c" * 40)
        self.assertNotIn("verified_sha", self.fix_on_pull())  # no earlier round
        self.gh.round_comment(6, 1, "a" * 40, "passed")
        self.gh.round_comment(6, 2, "b" * 40, "failed")
        self.assertEqual(self.fix_on_pull()["verified_sha"], "a" * 40)
        self.gh.round_comment(6, 3, "c" * 40, "passed")
        self.gh.round_comment(6, 4, "d" * 40, "not run")
        self.assertEqual(self.fix_on_pull()["verified_sha"], "c" * 40)
        # Issue commands start before there is a pull request.
        self.assertNotIn(
            "verified_sha",
            route(self.gh, "issue_comment", comment_event(5, "/nexkit plan"), cfg=self.cfg),
        )

    def test_each_check_gets_the_last_commit_on_which_it_passed(self):
        self.gh.add_pull(6, 5, head_sha="d" * 40)
        cfg = make_config(setup=["npm ci"])
        setup = setup_fingerprint(cfg["setup"])

        def decide(command="fix"):
            # As `nexkit route` does once it read the configuration.
            self.ready()
            event = comment_event(6, f"/nexkit {command}", on_pull=True)
            return skip_unaffected(
                self.gh, route(self.gh, "issue_comment", event, cfg=self.cfg), cfg
            )

        self.assertNotIn("check_heads", decide())  # no earlier round
        unit, e2e, lint = (check_fingerprint(c) for c in ("make unit", "make e2e", "make lint"))
        # Round 1 passed every check; round 2 failed e2e; round 3 stopped as superseded
        # after only lint had passed; round 4, an older marker, records no checks.
        self.gh.round_comment(
            6, 1, "a" * 40, "passed", passed={"unit": unit, "e2e": e2e}, setup=setup
        )
        self.gh.round_comment(
            6, 2, "b" * 40, "failed", passed={"unit": unit, "lint": lint}, setup=setup
        )
        self.gh.round_comment(
            6, 3, "c" * 40, "not run", passed={"lint": lint}, outcome="superseded", setup=setup
        )
        self.gh.round_comment(6, 4, "d" * 40, "passed")
        decision = decide()
        self.assertEqual(
            decision["check_heads"],
            {"unit": {unit: "b" * 40}, "e2e": {e2e: "a" * 40}, "lint": {lint: "c" * 40}},
        )
        # NEXKIT_VERIFIED_SHA stays the last round whose checks all passed.
        self.assertEqual(decision["verified_sha"], "d" * 40)
        # A check whose command changed keeps the commit of each command it ran with.
        changed = check_fingerprint("make unit -x")
        self.gh.round_comment(6, 5, "e" * 40, "failed", passed={"unit": changed}, setup=setup)
        self.assertEqual(decide()["check_heads"]["unit"], {unit: "b" * 40, changed: "e" * 40})
        self.assertEqual(decide("review")["check_heads"]["lint"], {lint: "c" * 40})
        # Rounds that ran another setup, or recorded none, count for nothing.
        other = setup_fingerprint(["pnpm i"])
        self.gh.round_comment(6, 6, "f" * 40, "passed", passed={"e2e": e2e}, setup=other)
        self.gh.round_comment(6, 7, "9" * 40, "passed", passed={"lint": lint})
        heads = decide()["check_heads"]
        self.assertEqual((heads["e2e"], heads["lint"]), ({e2e: "a" * 40}, {lint: "c" * 40}))
        # A round of another setup gives no check a commit.
        cfg = make_config(setup=["yarn"])
        self.assertNotIn("check_heads", decide())
        # Route alone, before it reads the configuration, gives none.
        self.assertNotIn("check_heads", self.fix_on_pull())

    def test_a_round_records_at_most_50_passed_checks_and_3_commands_of_each(self):
        # The first 50 checks that passed, in result order; a failed result is left out.
        results = [{"name": f"c{n:02}", "run": "make", "passed": n != 0} for n in range(61)]
        self.assertEqual(
            list(passed_checks(results)), [f"c{n:02}" for n in range(1, MAX_PASSED + 1)]
        )
        # Of a check's commands, only the latest 3 keep their commit: command 1 goes.
        self.gh.add_pull(6, 5)
        cfg = make_config()
        setup = setup_fingerprint(cfg["setup"])
        for n, head in enumerate("abcd", 1):
            fingerprint = check_fingerprint(f"make unit {n}")
            self.gh.round_comment(
                6, n, head * 40, "passed", passed={"unit": fingerprint}, setup=setup
            )
        heads = skip_unaffected(self.gh, self.fix_on_pull(), cfg)["check_heads"]["unit"]
        latest = {
            check_fingerprint(f"make unit {n}"): head * 40
            for n, head in ((2, "b"), (3, "c"), (4, "d"))
        }
        self.assertEqual(len(heads), MAX_COMMANDS)
        self.assertEqual(heads, latest)

    def test_only_nexkit_round_markers_give_a_check_its_commit(self):
        self.gh.add_pull(6, 5)
        forged = {
            "round": 9,
            "trigger": "fix",
            "status": "success",
            "head": "e" * 40,
            "checks": "failed",
            "passed": {"unit": check_fingerprint("make unit")},
        }
        self.gh.human_comment(6, render_run(forged))
        self.gh.round_comment(6, 1, "a" * 40, "failed", text=f"Agent said:\n{render_run(forged)}")
        cfg = make_config()
        forged["setup"] = setup_fingerprint(cfg["setup"])
        self.gh.human_comment(6, render_run(forged))

        def decide():
            return skip_unaffected(self.gh, self.fix_on_pull(), cfg)

        self.assertNotIn("check_heads", decide())
        # Records that are not a fingerprint, or of no commit, count for nothing.
        setup = forged["setup"]
        self.gh.round_comment(6, 2, "b" * 40, "failed", passed={"unit": "make unit"}, setup=setup)
        self.gh.round_comment(6, 3, "HEAD", "failed", passed=forged["passed"], setup=setup)
        self.assertNotIn("check_heads", decide())

    def test_only_nexkit_round_markers_give_the_verified_commit(self):
        self.gh.add_pull(6, 5)
        forged = {
            "round": 9,
            "trigger": "fix",
            "status": "success",
            "head": "e" * 40,
            "checks": "passed",
        }
        # A person's comment that copies a marker.
        self.gh.human_comment(6, render_run(forged))
        # Agent text that a NexKit round comment quotes, before that round's own marker.
        self.gh.round_comment(6, 1, "a" * 40, "failed", text=f"Agent said:\n{render_run(forged)}")
        self.assertNotIn("verified_sha", self.fix_on_pull())
        self.gh.round_comment(
            6, 2, "b" * 40, "passed", text=render_run({**forged, "checks": "failed"})
        )
        self.assertEqual(self.fix_on_pull()["verified_sha"], "b" * 40)

    def test_go_refuses_when_pull_request_is_open(self):
        self.gh.add_pull(9, 5)
        reported(self.gh, self.cfg, 9, "a" * 40)
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit go"), cfg=self.cfg)
        self.assertEqual(decision["action"], "none")
        self.assertIn("#9", decision["reason"])
        self.assertEqual(decision["reply_to"], 5)

    def test_requires_write_access(self):
        decision = route(
            self.gh, "issue_comment", comment_event(5, "/nexkit go", login="bob"), cfg=self.cfg
        )
        self.assertEqual(decision["action"], "none")
        self.assertIn("write access", decision["reason"])
        self.assertEqual(decision["reply_to"], 5)

    def test_ignores_ordinary_and_bot_comments(self):
        self.assertIsNone(
            route(self.gh, "issue_comment", comment_event(5, "thanks"), cfg=self.cfg)["reply_to"]
        )
        bot = comment_event(5, "/nexkit go", login=BOT_LOGIN, user_type="Bot")
        self.assertEqual(route(self.gh, "issue_comment", bot, cfg=self.cfg)["action"], "none")
        other_bot = comment_event(5, "/nexkit go", login="ci[bot]", user_type="Bot")
        self.assertEqual(route(self.gh, "issue_comment", other_bot, cfg=self.cfg)["action"], "none")

    def test_the_apps_edit_of_the_plan_comment_routes_to_no_action(self):
        # NexKit's ticks of the plan's criteria edit its own comment: nothing may start.
        plan = self.gh.comment(
            5, "<!-- nexkit:plan -->\n## Plan\n\n### Acceptance criteria\n\n- [x] a"
        )
        event = {
            "action": "edited",
            "issue": {"number": 5},
            "comment": {**plan, "user": {"login": BOT_LOGIN, "type": "Bot"}},
            "sender": {"login": BOT_LOGIN, "type": "Bot"},
        }
        decision = route(self.gh, "issue_comment", event, cfg=self.cfg)
        self.assertEqual(decision["action"], "none")
        self.assertEqual(self.gh.dispatches, [])

    def test_closed_issue_and_unknown_command(self):
        self.gh.add_issue(6, state="closed")
        self.assertIn(
            "closed",
            route(self.gh, "issue_comment", comment_event(6, "/nexkit go"), cfg=self.cfg)["reason"],
        )
        unknown = route(self.gh, "issue_comment", comment_event(5, "/nexkit deploy"), cfg=self.cfg)
        self.assertEqual(unknown["action"], "none")
        self.assertIn("not an issue command", unknown["reason"])

    def test_fix_and_review_on_nexkit_pull_request(self):
        self.gh.add_pull(9, 5, head_sha="b" * 40)
        reported(self.gh, self.cfg, 9, "b" * 40)
        fix = route(
            self.gh,
            "issue_comment",
            comment_event(9, "/nexkit fix rename it", on_pull=True),
            cfg=self.cfg,
        )
        self.assertEqual(fix["action"], "fix")
        self.assertEqual((fix["issue"], fix["pr"], fix["target"]), (5, 9, 9))
        self.assertEqual(fix["head"], "b" * 40)
        self.assertEqual(fix["branch"], "nexkit/issue-5")
        self.assertEqual(fix["note"], "rename it")
        self.ready(9)
        review = route(
            self.gh, "issue_comment", comment_event(9, "/nexkit review", on_pull=True), cfg=self.cfg
        )
        self.assertEqual(review["action"], "review")

    def test_rejects_foreign_and_closed_pull_requests(self):
        self.gh.add_pull(10, 5, branch="feature/x")
        self.gh.add_pull(11, 5, repo="someone/fork")
        self.gh.add_pull(12, 5, state="closed")
        person = route(
            self.gh, "issue_comment", comment_event(10, "/nexkit fix", on_pull=True), cfg=self.cfg
        )
        self.assertIn("acts only on NexKit's pull requests", person["reason"])
        self.assertIn("`/nexkit review` checks and reviews this one", person["reason"])
        fork = route(
            self.gh, "issue_comment", comment_event(11, "/nexkit fix", on_pull=True), cfg=self.cfg
        )
        self.assertIn("comes from a fork", fork["reason"])
        closed = route(
            self.gh, "issue_comment", comment_event(12, "/nexkit fix", on_pull=True), cfg=self.cfg
        )
        self.assertIn("closed", closed["reason"])
        plan = route(
            self.gh, "issue_comment", comment_event(10, "/nexkit plan", on_pull=True), cfg=self.cfg
        )
        self.assertIn("not a pull request command", plan["reason"])

    def test_changes_requested_review_starts_fix(self):
        self.gh.add_pull(9, 5)
        reported(self.gh, self.cfg, 9, "a" * 40)
        event = {
            "action": "submitted",
            "review": {
                "state": "changes_requested",
                "body": "Handle None",
                "user": {"login": "olivia"},
            },
            "pull_request": {"number": 9},
        }
        decision = route(self.gh, "pull_request_review", event, cfg=self.cfg)
        self.assertEqual(decision["action"], "fix")
        self.assertEqual(decision["note"], "Handle None")
        event["review"]["state"] = "approved"
        self.assertEqual(
            route(self.gh, "pull_request_review", event, cfg=self.cfg)["action"], "none"
        )
        event["review"].update(state="changes_requested", user={"login": "bob"})
        self.assertEqual(
            route(self.gh, "pull_request_review", event, cfg=self.cfg)["action"], "none"
        )

    def test_a_label_added_or_removed_starts_a_sweep(self):
        for action in ("labeled", "unlabeled"):
            event = {"action": action, "issue": {"number": 5}, "label": {"name": "on-hold"}}
            self.assertEqual(
                route(self.gh, "issues", event),
                {"action": "maintain", "task": "autopilot", "event": action},
            )

    def test_an_approval_of_a_nexkit_pull_request_sends_its_step(self):
        pull = self.gh.add_pull(9, 5)
        event = {
            "action": "submitted",
            "review": {
                "id": 77,
                "state": "approved",
                "body": "",
                "user": {"login": "olivia"},
                "commit_id": "a" * 40,
            },
            "pull_request": {**pull, "base": {"ref": "main", "repo": {"full_name": "acme/app"}}},
        }
        self.assertEqual(
            route(self.gh, "pull_request_review", event, cfg=self.cfg),
            {
                "action": "maintain",
                "task": "approval",
                "pr": 9,
                "issue": 5,
                "actor": "olivia",
                "commit": "a" * 40,
                "review": 77,
            },
        )
        # Not from a person with write access, a bot, or on a pull request NexKit did not open.
        for review in ({"login": "bob"}, {"login": "ci[bot]", "type": "Bot"}):
            event["review"]["user"] = review
            self.assertEqual(
                route(self.gh, "pull_request_review", event, cfg=self.cfg)["action"], "none"
            )
        event["review"]["user"] = {"login": "olivia"}
        event["pull_request"]["head"] = {"ref": "feature", "repo": {"full_name": "acme/app"}}
        self.assertEqual(
            route(self.gh, "pull_request_review", event, cfg=self.cfg)["action"], "none"
        )
        event["pull_request"]["head"] = {"ref": "nexkit/issue-5", "repo": {"full_name": "x/app"}}
        self.assertEqual(
            route(self.gh, "pull_request_review", event, cfg=self.cfg)["action"], "none"
        )
        event["pull_request"] = {**pull, "base": {"ref": "main", "repo": {"full_name": "acme/app"}}}
        del event["review"]["id"]
        self.assertEqual(
            route(self.gh, "pull_request_review", event, cfg=self.cfg)["action"], "none"
        )
        event["review"].update(id=77, state="commented")
        self.assertEqual(
            route(self.gh, "pull_request_review", event, cfg=self.cfg)["action"], "none"
        )

    def test_a_step_with_an_approval_note_becomes_the_merge_of_that_approval(self):
        pull = self.gh.add_pull(9, 5)
        self.gh.roles["olivia"] = "write"
        review = {
            "id": 77,
            "state": "APPROVED",
            "user": {"login": "olivia"},
            "commit_id": "a" * 40,
        }
        self.gh.pr_reviews[9] = [{"id": 1, "state": "COMMENTED"}, review]

        def step(note="approval 9 77", number="5"):
            inputs = {"command": "step", "number": number, "note": note, "auto": "false"}
            return route(self.gh, "workflow_dispatch", {}, inputs, cfg=self.cfg)

        self.assertEqual(
            step(),
            {
                "action": "maintain",
                "task": "approved",
                "pr": 9,
                "issue": 5,
                "actor": "olivia",
                "commit": "a" * 40,
                "review": 77,
            },
        )
        # A step with no approval note is a sweep's step.
        self.assertEqual(step(""), {"action": "maintain", "task": "step", "issue": 5})
        # A missing review, a review that is not an approval, a person without write access,
        # a bot, and a pull request of another issue give nothing.
        self.assertEqual(step("approval 9 78")["action"], "none")
        self.gh.pr_reviews[9][1] = {**review, "state": "CHANGES_REQUESTED"}
        self.assertEqual(step()["action"], "none")
        self.gh.pr_reviews[9][1] = {**review, "state": "approved"}
        self.assertEqual(step()["action"], "maintain")
        self.gh.pr_reviews[9][1] = {**review, "user": {"login": "bob"}}
        self.assertEqual(step()["action"], "none")
        self.gh.pr_reviews[9][1] = {**review, "user": {"login": "olivia", "type": "Bot"}}
        self.assertEqual(step()["action"], "none")
        self.gh.pr_reviews[9][1] = review
        self.assertEqual(step(number="6")["action"], "none")
        # A pull request whose head is not the approved commit any more merges nothing.
        pull["head"]["sha"] = "b" * 40
        moved = step()
        self.assertEqual(moved["action"], "none")
        self.assertIn("its head is now `bbbbbbb`", moved["reason"])
        pull["head"]["sha"] = "a" * 40
        pull["head"]["repo"] = {"full_name": "x/app"}
        self.assertEqual(step()["action"], "none")
        # A note that is not the pattern is no approval.
        pull["head"]["repo"] = {"full_name": "acme/app"}
        self.assertEqual(step("approval 9")["task"], "step")

    def test_a_step_with_a_resume_note_becomes_the_start_of_that_paused_run(self):
        def step(note, number="5"):
            inputs = {"command": "step", "number": number, "note": note, "auto": "false"}
            return route(self.gh, "workflow_dispatch", {}, inputs, cfg=self.cfg)

        self.assertEqual(
            step("resume 1234"),
            {"action": "maintain", "task": "resumed", "number": 5, "comment": 1234},
        )
        # A note that is not the pattern is a sweep's step, and routes nothing of its own.
        for note in ("resume", "resume x", "resume 12 3", "resumed 12", "approval 1234"):
            self.assertEqual(step(note)["task"], "step", note)

    def test_a_step_with_a_part_note_becomes_the_storing_of_that_part_s_end(self):
        def step(note, number="1"):
            inputs = {"command": "step", "number": number, "note": note, "auto": "false"}
            return route(self.gh, "workflow_dispatch", {}, inputs, cfg=self.cfg)

        self.assertEqual(
            step("part 5"),
            {"action": "maintain", "task": "part_ended", "issue": 1, "part": 5},
        )
        # A note that is not the pattern is a sweep's step, and routes nothing of its own.
        for note in ("part", "part x", "part 5 6", "parts 5", "part 5\n6", "resume 5"):
            self.assertNotEqual(step(note).get("task"), "part_ended", note)
        self.assertEqual(step("part").get("task"), "step")

    def test_dispatch(self):
        self.gh.add_pull(9, 5)
        reported(self.gh, self.cfg, 9, "a" * 40)
        event = {"sender": {"login": BOT_LOGIN}}
        decision = route(
            self.gh,
            "workflow_dispatch",
            event,
            {"command": "fix", "number": "9", "auto": "true"},
            cfg=self.cfg,
        )
        self.assertEqual(decision["action"], "fix")
        self.assertTrue(decision["auto"])
        self.gh.add_issue(6)
        manual = route(
            self.gh, "workflow_dispatch", event, {"command": "go", "number": "6"}, cfg=self.cfg
        )
        self.assertEqual(manual["action"], "implement")
        self.assertFalse(manual["auto"])
        bad = route(
            self.gh, "workflow_dispatch", event, {"command": "go", "number": "x"}, cfg=self.cfg
        )
        self.assertEqual(bad["action"], "none")
        wait = route(
            self.gh,
            "workflow_dispatch",
            event,
            {"command": "resume", "number": "resume"},
            cfg=self.cfg,
        )
        self.assertEqual(wait, {"action": "maintain", "task": "resume"})

    def test_a_resume_dispatch_keeps_a_calls_reset_that_is_still_ahead(self):
        reset = (datetime.now(UTC) + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        inputs = {"command": "resume", "number": "resume", "note": f"calls {reset}"}
        decision = route(self.gh, "workflow_dispatch", {}, inputs, cfg=self.cfg)
        self.assertEqual(decision, {"action": "maintain", "task": "resume", "calls": reset})

    def test_a_resume_dispatch_drops_a_calls_reset_that_has_passed_or_does_not_match(self):
        passed = (datetime.now(UTC) - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ahead = (datetime.now(UTC) + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for note in (
            f"calls {passed}",
            f"calls {ahead} now",
            f"calls  {ahead}",
            f"Calls {ahead}",
            ahead,
            "calls 2026-13-40T99:00:00Z",
            "calls",
        ):
            with self.subTest(note=note):
                inputs = {"command": "resume", "number": "resume", "note": note}
                decision = route(self.gh, "workflow_dispatch", {}, inputs, cfg=self.cfg)
                self.assertEqual(decision, {"action": "maintain", "task": "resume"})

    def test_a_pull_request_that_changes_nothing_goes_to_maintain(self):
        self.gh.add_pull(9, 5, head_sha="c" * 40)
        reported(self.gh, self.cfg, 9, "c" * 40)
        self.gh.on_base.add("c" * 40)
        event = {"sender": {"login": BOT_LOGIN}}
        inputs = {"command": "review", "number": "9", "auto": "true"}
        self.assertEqual(
            route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg),
            {
                "action": "maintain",
                "task": "on_base",
                "issue": 5,
                "pr": 9,
                "base": "main",
                "head": "c" * 40,
                "merge_base": "c" * 40,
                "actor": BOT_LOGIN,
            },
        )
        fix = route(
            self.gh, "issue_comment", comment_event(9, "/nexkit fix", on_pull=True), cfg=self.cfg
        )
        self.assertEqual((fix["action"], fix["task"]), ("maintain", "on_base"))
        # A change of its own, however small, or a comparison GitHub cannot make, is
        # handled as usual.
        self.gh.on_base.clear()
        self.ready(9)
        self.assertEqual(
            route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)["action"], "review"
        )
        self.gh.compare = mock.Mock(side_effect=GitHubError(500, "Server Error"))
        self.ready(9)
        self.assertEqual(
            route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)["action"], "review"
        )

    def test_dispatch_marks_resumed_and_conflict_rounds(self):
        self.gh.add_pull(9, 5)
        reported(self.gh, self.cfg, 9, "a" * 40)
        event = {"sender": {"login": BOT_LOGIN}}
        inputs = {"command": "fix", "number": "9", "auto": "true,resume"}
        decision = route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        self.assertEqual((decision["auto"], decision["resumed"]), (True, True))
        self.assertNotIn("conflicts", decision)
        self.assertEqual(auto_input(decision, resume=True), "true,resume")
        inputs["auto"] = "resume"
        decision = route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        self.assertEqual((decision["auto"], decision["resumed"]), (False, True))
        self.assertEqual(auto_input(decision), "false")
        inputs["auto"] = "conflicts"
        decision = route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        self.assertEqual((decision["auto"], decision["conflicts"]), (True, True))
        self.assertEqual(auto_input(decision, resume=True), "conflicts,resume")
        inputs["auto"] = "autopilot,requirements"
        decision = route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        # A person's round: never automatic, so nothing counts it, and it carries on as it began.
        kinds = (decision["auto"], decision["autopilot"], decision["requirements"])
        self.assertEqual(kinds, (False, True, True))
        self.assertEqual(auto_input(decision), "autopilot,requirements")
        self.assertEqual(auto_input(decision, resume=True), "autopilot,requirements,resume")
        self.assertEqual(auto_input(decision, retry=1), "autopilot,requirements,retry")
        inputs["auto"] = "true,retry"
        decision = route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        self.assertEqual((decision["auto"], decision["retry"]), (True, True))
        # A retry that pauses at the usage limit resumes as the retry it was.
        self.assertEqual(auto_input(decision, resume=True), "true,resume,retry")
        # Each run again after a transient error knows its number, for the next wait.
        self.assertEqual(decision["retry"], 1)
        self.assertEqual(auto_input(decision, retry=2), "true,retry:2")
        inputs["auto"] = "true,autopilot,retry:3"
        decision = route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        self.assertEqual((decision["retry"], decision["autopilot"]), (3, True))
        self.assertEqual(auto_input(decision, resume=True), "true,autopilot,resume,retry:3")

    def test_a_dispatch_after_a_limit_names_the_limit_it_follows(self):
        self.gh.add_pull(9, 5)
        reported(self.gh, self.cfg, 9, "a" * 40)
        event = {"sender": {"login": BOT_LOGIN}}
        inputs = {"command": "review", "number": "9"}
        for auto, resumed_for in (
            ("resume", "usageLimit"),
            ("resume:githubLimit", "githubLimit"),
            ("resume:githublimit", "githubLimit"),
            ("true,RESUME:GITHUBLIMIT", "githubLimit"),
            ("resume:usageLimit", "usageLimit"),
        ):
            with self.subTest(auto=auto):
                decision = route(
                    self.gh, "workflow_dispatch", event, {**inputs, "auto": auto}, cfg=self.cfg
                )
                self.assertTrue(decision["resumed"])
                self.assertEqual(decision["resumed_for"], resumed_for)
                self.assertIn("resumed", progress.kinds(decision))
                if auto.startswith(("resume", "RESUME")):
                    self.assertEqual(progress.trigger(decision), "review (resumed)")
        # A value that names no limit is no resume.
        decision = route(
            self.gh,
            "workflow_dispatch",
            event,
            {**inputs, "auto": "resume:bogus"},
            cfg=self.cfg,
        )
        self.assertNotIn("resumed", decision)
        self.assertNotIn("resumed_for", decision)
        self.assertEqual(progress.trigger(decision), "review")

    def test_the_review_after_a_branch_update_may_carry_the_approval_over(self):
        self.gh.add_pull(9, 5, head_sha="e" * 40)
        reported(self.gh, self.cfg, 9, "e" * 40)
        event = {"sender": {"login": BOT_LOGIN}}
        inputs = {"command": "review", "number": "9", "note": "", "auto": "true,carry"}
        # Without an approving review there is nothing to carry over.
        self.ready(9)
        self.assertNotIn(
            "carry_from", route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        )
        state = empty_state(5)
        state["last_review"] = {"round": 1, "head": "a" * 40, "verdict": "approve", "findings": []}
        self.gh.comment(9, render_state(state))
        self.ready(9)
        decision = route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        self.assertEqual(decision["carry_from"], "a" * 40)
        self.assertTrue(decision["auto"])
        # The one more try after a transient error may carry it over too.
        self.assertEqual(auto_input(decision, retry=True), "true,retry,carry")
        # Only that review: not one the branch update did not start, nor a fix round.
        inputs["auto"] = "true"
        self.ready(9)
        self.assertNotIn(
            "carry_from", route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        )
        inputs.update(auto="true,carry", command="fix")
        self.ready(9)
        self.assertNotIn(
            "carry_from", route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
        )
        # Not a review that requested changes, nor one of the head itself.
        for verdict, head in (("request_changes", "a" * 40), ("approve", "e" * 40)):
            state["last_review"].update(verdict=verdict, head=head)
            self.gh.comment(9, render_state(state))
            inputs["command"] = "review"
            self.ready(9)
            self.assertNotIn(
                "carry_from", route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg)
            )

    def test_schedule_is_maintenance(self):
        self.assertEqual(route(self.gh, "schedule", {}), {"action": "maintain", "task": "schedule"})

    def pushed(self, action="synchronize", repo="acme/app", state="open"):
        self.gh.add_pull(9, 5, head_sha="e" * 40)
        pull = {**self.gh.pulls[9], "state": state}
        pull["head"] = {**pull["head"], "repo": {"full_name": repo}}
        return route(self.gh, "pull_request_target", {"action": action, "pull_request": pull})

    def test_a_push_to_the_branch_of_an_open_pull_request_of_the_repository_is_maintenance(self):
        self.assertEqual(self.pushed(), {"action": "maintain", "task": "pushed", "pr": 9})

    def test_a_push_to_a_fork_a_closed_pull_request_or_another_action_starts_nothing(self):
        for found, reason in (
            (self.pushed(repo="someone/app"), "comes from a fork"),
            (self.pushed(state="closed"), "The pull request is closed"),
            (self.pushed(action="opened"), "Only a push to a pull request's branch"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(found["action"], "none")
                self.assertIn(reason, found["reason"])

    def test_other_events_are_ignored(self):
        self.assertEqual(route(self.gh, "push", {})["action"], "none")


class NoConfigurationTests(unittest.TestCase):
    """A command, a *Request changes* review and a dispatch need the configuration that
    `nexkit route` loads: without it the reply is the configuration error, and the engine is
    not asked (`route._decide`)."""

    PROBLEM = "agents is required"

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5)
        patched = mock.patch.object(host.program, "call", mock.Mock())
        self.answer = patched.start()
        self.addCleanup(patched.stop)

    def route(self, event_name, event, inputs=None):
        return route(self.gh, event_name, event, inputs, problem=self.PROBLEM)

    def refused(self, found, item):
        self.assertEqual(found["action"], "none")
        self.assertEqual(found["reason"], f"NexKit configuration error: {self.PROBLEM}")
        self.assertEqual(found["reply_to"], item)
        self.answer.assert_not_called()

    def test_a_plan_command_gets_the_configuration_error(self):
        self.refused(self.route("issue_comment", comment_event(5, "/nexkit plan")), 5)

    def test_a_fix_command_on_a_nexkit_pull_request_gets_the_configuration_error(self):
        event = comment_event(6, "/nexkit fix", on_pull=True)
        self.refused(self.route("issue_comment", event), 6)

    def test_a_request_changes_review_gets_the_configuration_error(self):
        event = {
            "action": "submitted",
            "review": {
                "state": "changes_requested",
                "body": "Handle None",
                "user": {"login": "olivia"},
            },
            "pull_request": {"number": 6},
        }
        self.refused(self.route("pull_request_review", event), 6)

    def test_a_dispatch_of_a_command_gets_the_configuration_error(self):
        inputs = {"command": "fix", "number": "6", "auto": "true"}
        event = {"sender": {"login": BOT_LOGIN}}
        self.refused(self.route("workflow_dispatch", event, inputs), 6)

    def test_a_missing_message_still_says_the_configuration_did_not_load(self):
        found = route(self.gh, "issue_comment", comment_event(5, "/nexkit plan"))
        self.assertEqual(
            found["reason"], "NexKit configuration error: .nexkit/config.json did not load"
        )

    def test_what_only_github_shows_is_answered_first(self):
        self.gh.add_issue(8, state="closed")
        for number, body, reason in (
            (5, "/nexkit deploy", "not an issue command"),
            (8, "/nexkit plan", "The issue is closed"),
        ):
            found = self.route("issue_comment", comment_event(number, body))
            self.assertIn(reason, found["reason"])
        self.answer.assert_not_called()


class TakenCommandTests(unittest.TestCase):
    """A command is carried out from the answer that `host.take` stored for it, and from the
    item's stored state, not by sending its event to the engine a second time."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(7)
        self.cfg = make_config()
        self.first, _, _ = engine_step(None, {**CREATED, "item": "7"})
        self.asked = host._event(
            "requested",
            7,
            None,
            "comment-7",
            what="plan",
            by=host._person("alice", "writer"),
            note="",
            plan=None,
        )

    def store(self, doc):
        self.assertTrue(item_state.write(self.gh, 7, doc, (None, None)))

    def route(self, taken, body="/nexkit plan", event=None):
        return route(
            self.gh, "issue_comment", event or comment_event(7, body), cfg=self.cfg, taken=taken
        )

    def test_a_command_that_an_earlier_run_took_starts_nothing_and_gets_no_reply(self):
        planning, _, _ = engine_step(self.first, self.asked)
        self.store(planning)
        found = self.route([])
        self.assertEqual(found["action"], "none")
        self.assertIsNone(found["reply_to"])
        self.assertEqual(found["reason"], "An earlier run of this item already took this command")
        # Nothing was sent to the engine again: the state is as stored.
        self.assertEqual(item_state.read(self.gh, 7)[1], planning)

    def test_a_command_that_this_run_took_starts_the_stage_its_answer_names(self):
        planning, actions, _ = engine_step(self.first, self.asked)
        self.store(planning)
        real, sent = host.step, []

        def only_began(state, event, found_policies):
            # The command is not sent again: only the plan run's start is marked.
            sent.append(event["kind"])
            self.assertEqual(event["kind"], "actionStarted")
            return real(state, event, found_policies)

        with mock.patch("nexkit.host.step", only_began):
            found = self.route([(self.asked, actions, None)])
        self.assertEqual((found["action"], found["issue"]), ("plan", 7))
        self.assertEqual(found["comment_id"], 7)
        self.assertEqual(sent, ["actionStarted"])
        stored = item_state.read(self.gh, 7)[1]
        runs = [a for a in stored["pending"] if a["kind"] == "runAgent"]
        self.assertEqual([(a["stage"], a["started"]) for a in runs], [("plan", True)])
        self.assertEqual(stored["state"], planning["state"])

    def test_a_command_on_a_closed_issue_is_answered_closed_whatever_was_stored(self):
        waiting = {**self.first, "state": "awaitingApproval"}
        waiting["attention"] = {
            "reason": "approval",
            "text": "The plan waits for its approval.",
            "ref": None,
        }
        self.store(waiting)
        planning, actions, _ = engine_step(waiting, self.asked)
        self.assertTrue(any(a["kind"] == "runAgent" for a in actions))
        self.gh.issues[7]["state"] = "closed"
        found = self.route([(self.asked, actions, None)])
        self.assertEqual((found["action"], found["reason"]), ("none", "The issue is closed"))
        self.assertEqual(found["reply_to"], 7)

    def test_a_replaced_command_starts_in_this_run_and_keeps_the_reply_to_its_own(self):
        asked = self.gh.human_comment(7, "/nexkit plan")
        event = host._event(
            "requested",
            7,
            None,
            f"comment-{asked['id']}",
            what="plan",
            by=host._person("alice", "writer"),
            note="",
            plan=None,
        )
        planning, actions, _ = engine_step(self.first, event)
        self.store(planning)
        # This run's own comment is a command that an issue does not take.
        own = comment_event(7, "/nexkit fix")
        found = self.route([(event, actions, None)], event=own)
        self.assertEqual((found["action"], found["comment_id"]), ("plan", asked["id"]))
        self.assertEqual(found["also_reply"]["to"], 7)
        self.assertIn("is not an issue command", found["also_reply"]["reason"])

    def test_a_dispatch_of_a_command_starts_each_time_it_is_sent(self):
        self.store(self.first)

        def dispatch(auto):
            inputs = {"command": "plan", "number": "7", "auto": auto}
            event = {"sender": {"login": "bot"}}
            return route(self.gh, "workflow_dispatch", event, inputs, cfg=self.cfg, taken=[])

        # NexKit's own dispatch: the first stores the plan run, the second carries it out again.
        for _ in range(2):
            self.assertEqual(dispatch("true")["action"], "plan")
        # A person's dispatch is a new request on the stored state, where the plan runs already.
        self.assertEqual(dispatch("false")["action"], "none")


class EngineStartsTests(unittest.TestCase):
    """A person's command, a *Request changes* review and NexKit's own dispatch start a stage
    only as the engine answers it (`host.command`); route keeps the facts only GitHub shows."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = make_config()
        # Issue 7 has no pull request, issue 5 has the open one, number 6.
        self.gh.add_issue(5)
        self.gh.add_issue(7)
        self.gh.add_pull(6, 5)
        reported(self.gh, self.cfg, 6, "a" * 40)
        self.gh.add_pull(10, 8, branch="upgrade/nexkit")
        self.gh.add_issue(8)

    def comment(self, number, command, on_pull=False):
        return route(
            self.gh, "issue_comment", comment_event(number, command, on_pull=on_pull), cfg=self.cfg
        )

    def review(self, number=6):
        event = {
            "action": "submitted",
            "review": {
                "id": 31,
                "state": "changes_requested",
                "body": "Handle None",
                "user": {"login": "olivia"},
            },
            "pull_request": {"number": number},
        }
        return route(self.gh, "pull_request_review", event, cfg=self.cfg)

    def dispatch(self, command, number, auto="false"):
        inputs = {"command": command, "number": str(number), "auto": auto}
        return route(
            self.gh, "workflow_dispatch", {"sender": {"login": "bot"}}, inputs, cfg=self.cfg
        )

    def every_start(self):
        """(name, how to ask, the action it starts) for each way a command starts a stage."""
        return [
            ("plan", lambda: self.comment(7, "/nexkit plan"), "plan"),
            ("go", lambda: self.comment(7, "/nexkit go"), "implement"),
            ("fix", lambda: self.comment(6, "/nexkit fix", on_pull=True), "fix"),
            ("review", lambda: self.comment(6, "/nexkit review", on_pull=True), "review"),
            ("a person's review", lambda: self.comment(10, "/nexkit review", True), "review"),
            ("a request for changes", self.review, "fix"),
            ("a plan dispatch", lambda: self.dispatch("plan", 7), "plan"),
            ("a go dispatch", lambda: self.dispatch("go", 7), "implement"),
            ("a fix dispatch", lambda: self.dispatch("fix", 6, "true"), "fix"),
            ("a conflicts dispatch", lambda: self.dispatch("fix", 6, "conflicts"), "fix"),
            ("a review dispatch", lambda: self.dispatch("review", 6, "true,carry"), "review"),
            ("a person's review dispatch", lambda: self.dispatch("review", 10), "review"),
        ]

    @staticmethod
    def engine(actions, final=None):
        """An engine that answers `actions` to every event and keeps the state as it got it,
        or ends it in `final`. The first state of an item is the engine's own answer to
        `created`, which is not stubbed."""
        real = host.step

        def step(state, event, policies):
            if state is None:
                return real(state, event, policies)
            found = {**state, "state": final or state["state"]}
            return {"state": found, "actions": actions, "changed": True}

        return mock.patch("nexkit.host.step", side_effect=step)

    def test_each_command_starts_the_stage_the_engine_names(self):
        for name, ask, action in self.every_start():
            with self.subTest(name):
                ready_round(self.gh, self.cfg)
                self.assertEqual(ask()["action"], action)

    def test_a_taken_command_and_an_own_one_for_the_same_stage_get_one_answer(self):
        for command in ("review", "fix"):
            with self.subTest(command):
                ready_round(self.gh, self.cfg)
                asked = self.gh.human_comment(6, f"/nexkit {command}")
                event = host._event(
                    "requested",
                    5,
                    None,
                    f"comment-{asked['id']}",
                    what=command,
                    by=host._person("alice", "writer"),
                    note="",
                    plan=None,
                )
                read = item_state.read(self.gh, 5)
                state, actions, _ = engine_step(read[1], event)
                self.assertTrue(host.starts(actions))
                self.assertTrue(item_state.write(self.gh, 5, state, read))
                own = comment_event(6, f"/nexkit {command}", on_pull=True, comment_id=99)
                found = route(
                    self.gh,
                    "issue_comment",
                    own,
                    cfg=self.cfg,
                    taken=[(event, actions, None)],
                )
                self.assertEqual((found["action"], found["comment_id"]), (command, asked["id"]))
                self.assertNotIn("also_reply", found)

    def test_an_own_command_for_another_stage_keeps_its_reply_beside_a_taken_one(self):
        ready_round(self.gh, self.cfg)
        asked = self.gh.human_comment(6, "/nexkit review")
        event = host._event(
            "requested",
            5,
            None,
            f"comment-{asked['id']}",
            what="review",
            by=host._person("alice", "writer"),
            note="",
            plan=None,
        )
        read = item_state.read(self.gh, 5)
        state, actions, _ = engine_step(read[1], event)
        self.assertTrue(item_state.write(self.gh, 5, state, read))
        own = comment_event(6, "/nexkit fix", on_pull=True, comment_id=99)
        found = route(self.gh, "issue_comment", own, cfg=self.cfg, taken=[(event, actions, None)])
        self.assertEqual((found["action"], found["comment_id"]), ("review", asked["id"]))
        self.assertEqual(found["also_reply"]["to"], 6)

    def test_an_engine_that_runs_nothing_gives_a_reply_and_no_start(self):
        for name, ask, _ in self.every_start():
            with self.subTest(name):
                ready_round(self.gh, self.cfg)
            with self.subTest(name), self.engine([]):
                found = ask()
                self.assertEqual(found["action"], "none")
                # NexKit's own conflict round gets no reply: no person waits for it.
                quiet = name == "a conflicts dispatch"
                self.assertEqual(found["reply_to"] is None, quiet)
                self.assertIn("engine", found["reason"])

    def test_an_engine_that_names_another_stage_gives_a_reply_and_no_start(self):
        other = {
            "plan": {"kind": "runAgent", "stage": "implement"},
            "implement": {"kind": "runAgent", "stage": "plan"},
            "fix": {"kind": "runChecks"},
            "review": {"kind": "runAgent", "stage": "fix"},
        }
        for name, ask, action in self.every_start():
            with self.subTest(name):
                ready_round(self.gh, self.cfg)
            with self.subTest(name), self.engine([other[action]]):
                found = ask()
                self.assertEqual((found["action"], found["reply_to"] is None), ("none", False))

    def test_an_engine_that_refuses_gives_a_reply_and_no_start(self):
        real = host.step

        def step(state, event, policies):
            # The first state of an item is the engine's own answer to `created`.
            if state is None:
                return real(state, event, policies)
            raise Refused("No.")

        for name, ask, _ in self.every_start():
            with self.subTest(name), mock.patch("nexkit.host.step", side_effect=step):
                found = ask()
                self.assertEqual(found["action"], "none")
                self.assertIsNotNone(found["reply_to"])
                self.assertIn("No.", found["reason"])

    def test_a_routed_generic_refusal_leaves_no_mark_in_the_decision(self):
        real = host.step

        def step(state, event, policies):
            if state is None:
                return real(state, event, policies)
            return {"state": state, "actions": [], "changed": False}

        for command in ("review", "fix"):
            with self.subTest(command), mock.patch("nexkit.host.step", side_effect=step):
                found = self.comment(6, f"/nexkit {command}", on_pull=True)
                self.assertEqual(found["action"], "none")
                self.assertIn("starts nothing for", found["reason"])
                self.assertNotIn(route_module._GENERIC, found)

    def test_a_rate_limit_that_stops_the_read_of_a_persons_pull_request_says_to_review_again(self):
        # GitHub refused the read of the stored state, so the engine was not asked. With
        # `usage_limit.resume` off the run hands nothing over, so the reply is the step.
        self.cfg = make_config(usage_limit={"resume": False})
        limit = GitHubError(403, "API rate limit exceeded for installation ID 1")
        self.gh.comments_errors[10] = limit
        found = self.comment(10, "/nexkit review", on_pull=True)
        self.assertEqual((found["action"], found["reply_to"]), ("none", 10))
        self.assertTrue(found["reason"].startswith(host.UNREAD_PULL_DO.format(pull=10)), found)
        self.assertNotIn(host.UNFIT_DO, found["reason"])
        self.assertIn("API rate limit exceeded", found["reason"])

    def test_a_rate_limit_that_stops_the_read_of_an_issue_says_to_comment_again(self):
        self.cfg = make_config(usage_limit={"resume": False})
        self.gh.comments_errors[7] = GitHubError(403, "API rate limit exceeded for installation")
        for command in ("plan", "go"):
            with self.subTest(command):
                found = self.comment(7, f"/nexkit {command}")
                self.assertEqual((found["action"], found["reply_to"]), ("none", 7))
                self.assertTrue(found["reason"].startswith(host.UNREAD_DO), found)
                self.assertNotIn(host.UNFIT_DO, found["reason"])

    def test_a_state_the_schema_refuses_still_says_to_report_a_nexkit_issue(self):
        doc = {"schemaVersion": 9, "revision": 3, "item": "7", "newField": 1}
        data = base64.b64encode(json.dumps(doc).encode()).decode()
        self.gh.comment(7, f"### NexKit state\n\n{item_state.PREFIX}{data} -->")
        for command in ("plan", "go"):
            with self.subTest(command):
                found = self.comment(7, f"/nexkit {command}")
                self.assertEqual(found["action"], "none")
                self.assertTrue(found["reason"].startswith(host.UNFIT_DO), found)

    def test_the_engine_is_asked_what_the_person_asked(self):
        asked = []

        real = host.step

        def step(state, event, policies):
            if state is None:
                return real(state, event, policies)
            asked.append((event["kind"], event.get("what"), state["state"], state["itemKind"]))
            return {"state": state, "actions": [], "changed": False}

        with mock.patch("nexkit.host.step", side_effect=step):
            self.comment(7, "/nexkit go")
            self.comment(6, "/nexkit fix", on_pull=True)
            self.comment(10, "/nexkit review", on_pull=True)
            self.review()
        self.assertEqual(
            asked,
            [
                ("requested", "go", "new", "change"),
                ("requested", "fix", "ready", "change"),
                ("requested", "review", "new", "reviewOnly"),
                ("changesRequested", None, "ready", "change"),
            ],
        )

    def test_the_engine_refuses_a_closed_issue_or_pull_request_in_the_github_host_s_words(self):
        self.gh.close_issue(7)
        for command in ("plan", "go"):
            found = self.comment(7, f"/nexkit {command}")
            self.assertEqual((found["action"], found["reason"]), ("none", "The issue is closed"))
            self.assertEqual(found["reply_to"], 7)
        self.gh.close_pull(6)
        for command in ("fix", "review"):
            found = self.comment(6, f"/nexkit {command}", on_pull=True)
            self.assertEqual(found["reason"], "The pull request is closed")
        self.assertEqual(self.review()["reason"], "The pull request is closed")

    def test_the_engine_refuses_a_go_while_the_pull_request_is_open(self):
        # A failed item: the engine refuses a go on it, and takes a plan beside its pull request.
        restate(self.gh, 5, state="failed", waits=[])
        self.assertEqual(self.comment(7, "/nexkit go")["action"], "implement")
        found = self.comment(5, "/nexkit go")
        self.assertEqual(found["action"], "none")
        self.assertIn("Pull request #6 is already open for this issue", found["reason"])
        # A plan starts over beside the pull request.
        self.assertEqual(self.comment(5, "/nexkit plan")["action"], "plan")

    def test_a_pull_request_the_base_holds_ends_only_as_the_engine_ends_the_item(self):
        self.gh.on_base.add("a" * 40)
        for command in ("fix", "review"):
            ready_round(self.gh, self.cfg)
            found = self.comment(6, f"/nexkit {command}", on_pull=True)
            self.assertEqual((found["action"], found["task"]), ("maintain", "on_base"), command)
            self.assertEqual((found["issue"], found["pr"]), (5, 6))
            self.assertEqual(found["merge_base"], "c" * 40)
            ready_round(self.gh, self.cfg)
            with self.engine([]):
                found = self.comment(6, f"/nexkit {command}", on_pull=True)
            self.assertEqual(found["action"], "none")
            self.assertEqual(found["reply_to"], 6)

    def test_a_persons_pull_request_the_base_holds_has_nothing_to_review(self):
        self.gh.on_base.add("a" * 40)
        found = self.comment(10, "/nexkit review", on_pull=True)
        self.assertEqual(found["action"], "none")
        self.assertIn("changes no file against `main`", found["reason"])
        with self.engine([]):
            found = self.comment(10, "/nexkit review", on_pull=True)
        self.assertEqual(found["action"], "none")
        self.assertIn("engine", found["reason"])

    def test_a_fork_a_persons_pull_request_and_an_unknown_command_stay_host_checks(self):
        self.gh.add_pull(11, 5, repo="mallory/app")
        self.gh.add_pull(12, 9, branch="upgrade/two")
        with mock.patch("nexkit.host.step", side_effect=AssertionError("asked")):
            self.assertIn("fork", self.comment(11, "/nexkit review", on_pull=True)["reason"])
            self.assertIn("acts only", self.comment(12, "/nexkit fix", on_pull=True)["reason"])
            self.assertIn("not an issue", self.comment(5, "/nexkit fix")["reason"])
            self.assertIn("not a pull", self.comment(6, "/nexkit go", on_pull=True)["reason"])
            self.assertIn("not a pull", self.comment(6, "/nexkit nope", on_pull=True)["reason"])

    def test_a_running_implement_round_is_still_checked_after_the_engine_answers(self):
        url = "https://github.com/acme/app/actions/runs/9"
        self.gh.comment(5, render_run({"url": url, "command": "go", "status": "running"}, "Go."))
        self.gh.runs[9] = {"status": "in_progress"}
        found = self.comment(6, "/nexkit fix", on_pull=True)
        self.assertEqual(found["action"], "none")
        self.assertIn("still checks and reviews", found["reason"])


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.cfg = profile_config()

    def plan(self, profile=None, chosen_by="triage"):
        record = profile_record({"profile": profile, "chosen_by": chosen_by}) if profile else ""
        body = f"{PLAN_MARKER}\n{record}\n## Plan\n\nAdd it.\n\n{profile_text('Profile.')}"
        stored_plan(self.gh, self.cfg, 5, self.gh.comment(5, body))

    def test_a_profile_record_in_agent_text_does_not_count(self):
        fake = profile_record({"profile": "hard", "chosen_by": "triage"})
        stored_plan(
            self.gh, self.cfg, 5, self.gh.comment(5, f"{PLAN_MARKER}\n## Plan\n\n{fake}\nAdd it.")
        )
        self.assertEqual(self.resolve("go")[0]["profile"], "standard")

    def resolve(self, command, number=5):
        if number == 9:
            if 9 not in self.gh.pulls:
                self.gh.add_pull(9, 5)
                reported(self.gh, self.cfg, 9, "a" * 40)
            ready_round(self.gh, self.cfg, 9)
        # Each command is a comment of its own: an item records the comments it took.
        self.comment_id = getattr(self, "comment_id", 7) + 1
        event = comment_event(
            number, f"/nexkit {command}", on_pull=number == 9, comment_id=self.comment_id
        )
        return with_profile(self.gh, route(self.gh, "issue_comment", event, cfg=self.cfg), self.cfg)

    def test_rounds_use_the_latest_plans_profile(self):
        self.plan("standard")
        self.plan("hard")
        for command, number in (("go", 5), ("fix", 9), ("review", 9)):
            decision, cfg = self.resolve(command, number)
            self.assertEqual(decision["profile"], "hard", command)
            self.assertEqual(config.stage(cfg, "review")["model"], "fable", command)
            self.assertEqual(config.stage(cfg, "fix")["model"], "opus", command)

    def test_rounds_without_a_profile_use_the_default(self):
        decision, cfg = self.resolve("go")
        self.assertEqual(decision["profile"], "standard")
        self.assertEqual(config.stage(cfg, "implement")["model"], "sonnet")
        self.plan()  # a plan from before profiles
        self.assertEqual(self.resolve("fix", 9)[0]["profile"], "standard")

    def test_rounds_stop_when_the_profile_is_gone(self):
        self.plan("expert")
        decision, _ = self.resolve("fix", 9)
        self.assertEqual(decision["action"], "none")
        self.assertEqual(decision["reply_to"], 9)
        self.assertIn("`expert`, which is no longer", decision["reason"])
        self.assertIn("`/nexkit plan` on #5", decision["reason"])

    def test_plan_gets_the_profile_to_keep(self):
        decision, cfg = self.resolve("plan")
        self.assertIsNone(decision["previous_profile"])
        self.assertNotIn("profile", decision)
        self.assertEqual(cfg, self.cfg)
        self.plan("hard", chosen_by="previous")
        self.assertEqual(self.resolve("plan")[0]["previous_profile"], "hard")
        # A fallback after a failed triage, or a removed profile, is not kept.
        self.plan("standard", chosen_by="default")
        self.assertIsNone(self.resolve("plan")[0]["previous_profile"])
        self.plan("expert")
        self.assertIsNone(self.resolve("plan")[0]["previous_profile"])

    def test_without_profiles_nothing_changes(self):
        self.plan("hard")
        decision = route(self.gh, "issue_comment", comment_event(5, "/nexkit go"), cfg=self.cfg)
        cfg = make_config()
        self.assertEqual(with_profile(self.gh, decision, cfg), (decision, cfg))


class SkipUnaffectedTests(unittest.TestCase):
    """`route` leaves out a check of an automatic review whose paths did not change since
    it passed, and runs it at any doubt."""

    PASSED, HEAD = "a" * 40, "e" * 40

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_issue(5)
        self.gh.add_pull(6, 5, head_sha=self.HEAD)
        self.cfg = make_config(
            setup=["npm ci"],
            checks=[
                {"name": "unit", "run": "make unit"},
                {"name": "e2e", "run": "make e2e", "unaffected_by": ["docs/**", "**/*.md"]},
            ],
        )
        self.setup = setup_fingerprint(["npm ci"])
        passed = {"unit": check_fingerprint("make unit"), "e2e": check_fingerprint("make e2e")}
        self.gh.round_comment(6, 1, self.PASSED, "passed", passed=passed, setup=self.setup)
        self.changed(["docs/guide.md", "README.md"])
        ready_round(self.gh, self.cfg)

    def changed(self, paths, status="ahead", **fields):
        files = [{"filename": path, **fields} for path in paths]
        self.gh.compares[(self.PASSED, self.HEAD)] = {"status": status, "files": files}

    def decide(self, auto="true,carry", cfg=None):
        """The automatic review of pull request 6 that route answers, which must start a review,
        and what `skip_unaffected` leaves of it. The round starts from the ready round again."""
        inputs = {"command": "review", "number": "6", "note": "", "auto": auto}
        ready_round(self.gh, self.cfg)
        decision = route(
            self.gh, "workflow_dispatch", {"sender": {"login": BOT_LOGIN}}, inputs, cfg=self.cfg
        )
        self.assertEqual(decision["action"], "review")
        return skip_unaffected(self.gh, decision, cfg or self.cfg)

    def test_a_check_now_in_shards_is_never_skipped_by_its_own_name(self):
        checks = [
            {"name": "unit", "run": "make unit"},
            {
                "name": "e2e",
                "run": "make e2e",
                "unaffected_by": ["docs/**", "**/*.md"],
                "shards": {"count": "echo 2", "max": 4},
            },
        ]
        cfg = make_config(setup=["npm ci"], parallel_checks=True, checks=checks)
        self.assertNotIn("skipped_checks", self.decide(cfg=cfg))

    def test_a_check_whose_paths_did_not_change_since_it_passed_is_skipped(self):
        decision = self.decide()
        self.assertEqual(decision["skipped_checks"], [{"name": "e2e", "since": self.PASSED}])
        self.assertEqual(decision["setup"], self.setup)
        # Any automatic review: also after a new commit while a merge waits, or a retry.
        self.assertIn("skipped_checks", self.decide(auto="true,retry"))
        # The same head: nothing changed since it passed there.
        self.gh.compares[(self.PASSED, self.HEAD)] = {"status": "identical", "files": []}
        self.assertIn("skipped_checks", self.decide())

    def test_any_doubt_runs_the_check(self):
        cases = [
            ("a path it reads", lambda: self.changed(["docs/a.md", "src/app.py"])),
            (
                "a rename from a path it reads",
                lambda: self.changed(["docs/app.md"], previous_filename="src/app.py"),
            ),
            (
                "a head that does not descend from it",
                lambda: self.changed(["docs/a.md"], status="diverged"),
            ),
            (
                "a comparison that may leave files out",
                lambda: self.changed([f"docs/{i}.md" for i in range(COMPARE_FILES)]),
            ),
            (
                "a comparison without files",
                lambda: self.gh.compares.update({(self.PASSED, self.HEAD): {"status": "ahead"}}),
            ),
            (
                "a comparison that fails",
                lambda: self.gh.compares.update(
                    {(self.PASSED, self.HEAD): GitHubError(404, "No commit found")}
                ),
            ),
        ]
        compare = self.gh.compare

        def failing(base, head):
            found = compare(base, head)
            if isinstance(found, Exception):
                raise found
            return found

        self.gh.compare = failing
        for name, change in cases:
            with self.subTest(name):
                self.changed(["docs/guide.md"])
                change()
                self.assertNotIn("skipped_checks", self.decide())

    def test_a_person_or_another_round_runs_every_check(self):
        self.assertNotIn("skipped_checks", self.decide(auto="false"))
        comment = comment_event(6, "/nexkit review", on_pull=True)
        ready_round(self.gh, self.cfg)
        decision = skip_unaffected(
            self.gh, route(self.gh, "issue_comment", comment, cfg=self.cfg), self.cfg
        )
        self.assertNotIn("skipped_checks", decision)
        inputs = {"command": "fix", "number": "6", "note": "", "auto": "true"}
        ready_round(self.gh, self.cfg)
        fix = route(
            self.gh, "workflow_dispatch", {"sender": {"login": BOT_LOGIN}}, inputs, cfg=self.cfg
        )
        decision = skip_unaffected(self.gh, fix, self.cfg)
        self.assertNotIn("skipped_checks", decision)
        self.assertEqual(decision["setup"], self.setup)

    def test_only_the_checks_own_record_counts(self):
        # Its command changed since it passed: no record of this command.
        cfg = make_config(
            setup=["npm ci"],
            checks=[{"name": "e2e", "run": "make e2e -x", "unaffected_by": ["docs/**"]}],
        )
        self.assertNotIn("skipped_checks", self.decide(cfg=cfg))
        # Another setup ran then.
        cfg = make_config(
            setup=["pnpm i"], checks=[{"name": "e2e", "run": "make e2e", "unaffected_by": ["**"]}]
        )
        self.assertNotIn("skipped_checks", self.decide(cfg=cfg))
        # A check added since, which never passed: rounds whose checks all passed do not
        # count for it.
        cfg = make_config(
            setup=["npm ci"], checks=[{"name": "new", "run": "make new", "unaffected_by": ["**"]}]
        )
        self.assertNotIn("skipped_checks", self.decide(cfg=cfg))

    def test_a_round_from_before_setup_was_recorded_gives_no_record(self):
        gh = self.gh
        gh.issue_comments[6] = []
        passed = {"e2e": check_fingerprint("make e2e")}
        gh.round_comment(6, 1, self.PASSED, "passed", passed=passed)
        self.assertNotIn("skipped_checks", self.decide())
        # The round after it records its setup, so the next one may skip.
        gh.round_comment(6, 2, self.PASSED, "passed", passed=passed, setup=self.setup)
        self.assertIn("skipped_checks", self.decide())

    def test_without_unaffected_by_nothing_is_compared(self):
        cfg = make_config(checks=[{"name": "unit", "run": "make unit"}])
        inputs = {"command": "review", "number": "6", "note": "", "auto": "true"}
        ready_round(self.gh, self.cfg)
        decision = route(
            self.gh, "workflow_dispatch", {"sender": {"login": BOT_LOGIN}}, inputs, cfg=self.cfg
        )
        self.assertEqual(decision["action"], "review")
        self.gh.compare = mock.Mock(side_effect=AssertionError("compared"))
        decision = skip_unaffected(self.gh, decision, cfg)
        self.assertNotIn("skipped_checks", decision)
        self.assertEqual(decision["setup"], setup_fingerprint([]))


class LimitedHandoverTests(unittest.TestCase):
    """A writer's comment command that GitHub's rate limit stops in `route`, with a reset that the
    run waits for, is handed to the `maintain` job of the same run (`route.limited_handover`);
    `_decide` re-raises the limit only for that comment."""

    NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = make_config()
        self.gh.add_issue(5)
        self.gh.add_issue(7)
        self.gh.add_pull(6, 5)
        reported(self.gh, self.cfg, 6, "a" * 40)
        self.gh.add_pull(10, 8, branch="upgrade/nexkit")
        self.gh.add_issue(8)

    def limit(self, minutes=5, status=403):
        reset = None if minutes is None else self.NOW + timedelta(minutes=minutes)
        return GitHubError(status, "API rate limit exceeded for installation", reset)

    def handover(self, event, error=None, cfg=None, name="issue_comment"):
        error = self.limit() if error is None else error
        cfg = self.cfg if cfg is None else cfg
        return route_module.limited_handover(name, event, error, cfg, self.NOW)

    def test_a_rate_limit_with_any_reset_is_a_stop_that_the_run_hands_over(self):
        stop = route_module.limited_stop
        self.assertTrue(stop(self.limit(5), self.cfg, self.NOW))
        self.assertTrue(stop(self.limit(45), self.cfg, self.NOW))
        self.assertTrue(stop(self.limit(5, status=429), self.cfg, self.NOW))
        # A reset past the job's sleep, or unknown, counts as well.
        self.assertTrue(stop(self.limit(46), self.cfg, self.NOW))
        self.assertTrue(stop(self.limit(90), self.cfg, self.NOW))
        self.assertTrue(stop(self.limit(None), self.cfg, self.NOW))
        # One that is not a rate limit, a refusal and a configuration that does not load or does
        # not resume are not.
        self.assertFalse(stop(GitHubError(502, "Bad gateway", self.NOW), self.cfg, self.NOW))
        self.assertFalse(stop(GitHubError(403, "Resource not accessible"), self.cfg, self.NOW))
        self.assertFalse(stop(self.limit(5), None, self.NOW))
        off = make_config(usage_limit={"resume": False})
        self.assertFalse(stop(self.limit(5), off, self.NOW))
        self.assertFalse(stop(ValueError("limit"), self.cfg, self.NOW))

    def test_a_writers_comment_command_is_handed_over_with_what_the_event_holds(self):
        cases = (
            (7, "/nexkit plan", False, "plan", ""),
            (7, "/nexkit go with the cache", False, "go", "with the cache"),
            (6, "/nexkit fix handle None", True, "fix", "handle None"),
            (10, "/nexkit review", True, "review", ""),
        )
        for number, text, on_pull, command, note in cases:
            with self.subTest(text):
                event = comment_event(number, text, login="olivia", on_pull=on_pull, comment_id=31)
                self.assertEqual(
                    self.handover(event),
                    {
                        "action": "maintain",
                        "task": "limited",
                        "target": number,
                        "on_pull": on_pull,
                        "command": command,
                        "note": note,
                        "comment_id": 31,
                        "actor": "olivia",
                        "reset": "2026-12-18T09:05:00Z",
                        "at": "2026-12-18T09:00:00Z",
                    },
                )

    def test_nothing_else_is_handed_over(self):
        ask = comment_event(7, "/nexkit plan")
        self.assertIsNone(self.handover(ask, GitHubError(502, "Bad gateway")))
        self.assertIsNone(self.handover(ask, cfg=make_config(usage_limit={"resume": False})))
        self.assertIsNone(self.handover(comment_event(7, "Thanks, that looks right")))
        self.assertIsNone(self.handover(comment_event(7, "/nexkit trust")))
        self.assertIsNone(self.handover(comment_event(7, "/nexkit plan", user_type="Bot")))
        # A command that the item's kind refuses gets that reply, not a restart.
        self.assertIsNone(self.handover(comment_event(7, "/nexkit review")))
        self.assertIsNone(self.handover(comment_event(6, "/nexkit plan", on_pull=True)))
        edited = {**ask, "action": "edited"}
        self.assertIsNone(self.handover(edited))
        # A *Request changes* review and NexKit's own dispatch keep their handling.
        review = {"action": "submitted", "review": {"state": "changes_requested"}}
        self.assertIsNone(self.handover(review, name="pull_request_review"))
        dispatch = {"inputs": {"command": "plan", "number": "7", "auto": "resume:githubLimit"}}
        self.assertIsNone(self.handover(dispatch, name="workflow_dispatch"))

    def test_a_far_or_unknown_reset_is_handed_over_with_the_reset_or_none(self):
        ask = comment_event(7, "/nexkit plan", login="olivia", comment_id=31)
        far = self.handover(ask, self.limit(90))
        self.assertEqual(far["action"], "maintain")
        self.assertEqual(far["reset"], "2026-12-18T10:30:00Z")
        unknown = self.handover(ask, self.limit(None))
        self.assertEqual((unknown["action"], unknown["reset"]), ("maintain", None))
        self.assertEqual(unknown["at"], "2026-12-18T09:00:00Z")

    def test_the_hand_over_makes_no_call_to_github(self):
        gh = mock.Mock(side_effect=AssertionError("a GitHub call"))
        with mock.patch.object(route_module, "GitHubError", GitHubError):
            self.assertIsNotNone(self.handover(comment_event(7, "/nexkit go")))
        gh.assert_not_called()
        # The function takes no client at all.
        self.assertNotIn("gh", route_module.limited_handover.__code__.co_varnames)

    def test_a_decision_re_raises_the_limit_for_a_comment_with_any_reset(self):
        near = datetime.now(UTC) + timedelta(minutes=5)
        near = GitHubError(403, "API rate limit exceeded for installation", near)
        self.gh.comments_errors[7] = near
        for command in ("plan", "go"):
            with self.subTest(command), self.assertRaises(GitHubError) as raised:
                route(
                    self.gh, "issue_comment", comment_event(7, f"/nexkit {command}"), cfg=self.cfg
                )
            self.assertIs(raised.exception, near)
        self.gh.comments_errors[10] = near
        with self.assertRaises(GitHubError):
            route(
                self.gh,
                "issue_comment",
                comment_event(10, "/nexkit review", on_pull=True),
                cfg=self.cfg,
            )
        for name, error in (
            (
                "far",
                GitHubError(403, "API rate limit exceeded", datetime.now(UTC) + timedelta(hours=2)),
            ),
            ("unknown", GitHubError(403, "API rate limit exceeded for installation")),
        ):
            self.gh.comments_errors[7] = error
            with self.subTest(name), self.assertRaises(GitHubError) as raised:
                route(self.gh, "issue_comment", comment_event(7, "/nexkit plan"), cfg=self.cfg)
            self.assertIs(raised.exception, error)
        for name, error in (("server", GitHubError(502, "Bad gateway")),):
            self.gh.comments_errors[7] = error
            with self.subTest(name):
                found = route(
                    self.gh, "issue_comment", comment_event(7, "/nexkit plan"), cfg=self.cfg
                )
                self.assertEqual((found["action"], found["reply_to"]), ("none", 7))
                self.assertTrue(found["reason"].startswith(host.UNREAD_DO), found)
        self.gh.comments_errors[7] = near
        with self.subTest("resume off"):
            off = make_config(usage_limit={"resume": False})
            found = route(self.gh, "issue_comment", comment_event(7, "/nexkit plan"), cfg=off)
            self.assertTrue(found["reason"].startswith(host.UNREAD_DO), found)
        with self.subTest("a dispatch"):
            inputs = {"command": "plan", "number": "7", "note": "", "auto": "resume:githubLimit"}
            found = route(
                self.gh, "workflow_dispatch", {"sender": {"login": "bot"}}, inputs, cfg=self.cfg
            )
            self.assertEqual((found["action"], found["reply_to"]), ("none", 7))
            self.assertTrue(found["reason"].startswith(host.UNREAD_DO), found)


class PersonStoppedTests(unittest.TestCase):
    """A person's approval, confirmation or plan edit that a GitHub error stops in `route`
    gets a reply where the person acted, with GitHub's answer and the step, and mentions
    nobody."""

    PLAN = "<!-- nexkit:plan -->\n## Plan\n\n### Acceptance criteria\n\n- [x] a\n- [ ] b"

    def setUp(self):
        self.gh = FakeGitHub()
        self.cfg = make_config()
        self.gh.add_issue(5)
        self.gh.add_pull(9, 5)
        self.gh.roles["olivia"] = "write"
        self.gh.pr_reviews[9] = [
            {"id": 77, "state": "APPROVED", "user": {"login": "olivia"}, "commit_id": "a" * 40}
        ]
        # A 404 does not end by itself, so it gets the reply at once.
        self.error = GitHubError(404, "Not Found")

    def step(self, note):
        inputs = {"command": "step", "number": "5", "note": note, "auto": "false"}
        return route(self.gh, "workflow_dispatch", {}, inputs, cfg=self.cfg)

    def check(self, decision, place, *words):
        self.assertEqual(decision["action"], "none")
        self.assertEqual(decision["reply_to"], place)
        for word in ("Not Found", *words):
            self.assertIn(word, decision["reason"])
        self.assertNotIn("@", outside_code(decision["reason"]))

    def test_an_approval_whose_review_cannot_be_read_replies_on_the_pull_request(self):
        self.gh.reviews_errors[9] = self.error
        decision = self.step("approval 9 77")
        self.check(decision, 9, "the approval of #9", "Approve pull request #9 again")

    def test_an_approval_whose_pull_request_cannot_be_read_replies_on_the_pull_request(self):
        self.gh.pull_errors[9] = self.error
        self.check(self.step("approval 9 77"), 9, "the approval of #9", "again")

    def test_an_approval_whose_role_cannot_be_read_names_the_login_in_a_code_span(self):
        with mock.patch.object(self.gh, "can_write", side_effect=self.error):
            decision = self.step("approval 9 77")
        self.check(decision, 9, "the role of `olivia`", "Approve pull request #9 again")

    def test_a_confirmation_whose_pull_request_cannot_be_read_replies_on_the_pull_request(self):
        self.gh.pull_errors[9] = self.error
        note = route_module.CRITERIA.format(9, "a" * 40)
        self.check(self.step(note), 9, "pull request #9", "Approve pull request #9 again")

    def test_an_edit_whose_issue_cannot_be_read_replies_on_the_issue(self):
        plan = self.gh.comment(5, self.PLAN)
        self.gh.comments_errors[5] = self.error
        event = {
            "action": "edited",
            "issue": {"number": 5},
            "comment": plan,
            "sender": {"login": "olivia", "type": "User"},
        }
        decision = route(self.gh, "issue_comment", event, cfg=self.cfg)
        self.check(decision, 5, "#5 for the edit", "Approve the NexKit pull request of #5")

    def stops(self, error):
        """The decision of each of the four exits when `error` stops its first read, by kind."""
        found = {}
        edit = {
            "action": "edited",
            "issue": {"number": 5},
            "comment": self.gh.comment(5, self.PLAN),
            "sender": {"login": "olivia", "type": "User"},
        }
        self.gh.reviews_errors[9] = error
        found["approval"] = self.step("approval 9 77")
        del self.gh.reviews_errors[9]
        with mock.patch.object(self.gh, "can_write", side_effect=error):
            found["role"] = self.step("approval 9 77")
        self.gh.pull_errors[9] = error
        found["confirmation"] = self.step(route_module.CRITERIA.format(9, "a" * 40))
        del self.gh.pull_errors[9]
        self.gh.comments_errors[5] = error
        found["edit"] = route(self.gh, "issue_comment", edit, cfg=self.cfg)
        del self.gh.comments_errors[5]
        return found

    def test_a_rate_limit_hands_each_exit_to_the_maintain_job(self):
        reset = datetime.now(UTC) + timedelta(minutes=5)
        error = GitHubError(403, "API rate limit exceeded for installation", reset)
        places = {"approval": 9, "role": 9, "confirmation": 9, "edit": 5}
        retries = {
            "approval": {"issue": 5, "pr": 9, "review": 77},
            "role": {"issue": 5, "pr": 9, "review": 77},
            "confirmation": {"issue": 5, "pr": 9, "head": "a" * 40},
        }
        for kind, decision in self.stops(error).items():
            with self.subTest(kind):
                self.assertEqual((decision["action"], decision["task"]), ("maintain", "held"))
                self.assertEqual((decision["kind"], decision["place"]), (kind, places[kind]))
                self.assertTrue(decision["rate_limited"])
                self.assertEqual(parse_iso(decision["reset"]), parse_iso(iso(reset)))
                if kind in retries:
                    self.assertEqual(decision["retry"], retries[kind])
                else:
                    self.assertEqual(decision["retry"]["issue"], 5)
                    self.assertEqual(decision["retry"]["actor"], "olivia")
                json.dumps(decision)

    def test_a_server_error_or_a_rate_limit_with_no_reset_hands_over_with_no_reset(self):
        for error in (GitHubError(503, "Service Unavailable"), GitHubError(0, "no connection")):
            for kind, decision in self.stops(error).items():
                with self.subTest(kind, error=str(error)):
                    self.assertEqual(decision["task"], "held")
                    self.assertIsNone(decision["reset"])
                    self.assertFalse(decision["rate_limited"])
        unknown = GitHubError(429, "Too Many Requests")
        for kind, decision in self.stops(unknown).items():
            with self.subTest(kind, error="no reset"):
                self.assertEqual(decision["task"], "held")
                self.assertIsNone(decision["reset"])
                self.assertTrue(decision["rate_limited"])

    def test_a_reset_more_than_45_minutes_away_gets_the_reply_naming_it(self):
        reset = datetime.now(UTC) + timedelta(minutes=60)
        error = GitHubError(403, "API rate limit exceeded for installation", reset)
        for kind, decision in self.stops(error).items():
            with self.subTest(kind):
                self.assertEqual(decision["action"], "none")
                self.assertIn(f"resets at {reset:%H:%M} UTC", decision["reason"])
                self.assertNotIn("@", outside_code(decision["reason"]))

    def test_a_second_stop_always_gets_the_reply(self):
        near = datetime.now(UTC) + timedelta(minutes=5)
        error = GitHubError(403, "API rate limit exceeded for installation", near)
        for kind, decision in self.stops(error).items():
            with self.subTest(kind):
                hand = decision
                self.gh.reviews_errors[9] = error
                self.gh.pull_errors[9] = error
                self.gh.comments_errors[5] = error
                with mock.patch.object(self.gh, "can_write", side_effect=error):
                    again = route_module.held_again(self.gh, hand)
                self.gh.reviews_errors.clear()
                self.gh.pull_errors.clear()
                self.gh.comments_errors.clear()
                self.assertEqual(again["action"], "none")
                self.assertEqual(again["reply_to"], hand["place"])
                self.assertIn(f"resets at {near:%H:%M} UTC", again["reason"])
                self.assertNotIn("@", outside_code(again["reason"]))

    def test_the_waiting_line_says_what_waits_why_and_when_and_mentions_nobody(self):
        reset = datetime.now(UTC) + timedelta(minutes=5)
        self.gh.reviews_errors[9] = GitHubError(403, "API rate limit exceeded", reset)
        decision = self.step("approval 9 77")
        self.assertEqual(
            route_module.held_line(decision),
            "An approval of pull request #9 waits for GitHub's API rate limit, which resets at "
            f"{reset:%H:%M} UTC. NexKit carries it on then. Nothing to do.",
        )
        stopped = datetime(2026, 12, 18, 0, 56, tzinfo=UTC)
        decision.update(reset=None, rate_limited=False, at=iso(stopped))
        decision["error"] = "GitHub API 503: <b>@olivia</b>"
        line = route_module.held_line(decision)
        self.assertIn("waits for GitHub, which answered:", line)
        self.assertIn("NexKit tries it again at 01:01 UTC. Nothing to do.", line)
        self.assertNotIn("@", outside_code(line))

    def test_the_hand_over_is_the_action_routed_again(self):
        near = datetime.now(UTC) + timedelta(minutes=5)
        error = GitHubError(403, "API rate limit exceeded for installation", near)
        self.gh.pull_errors[9] = error
        decision = self.step(route_module.CRITERIA.format(9, "a" * 40))
        del self.gh.pull_errors[9]
        found = route_module.held_again(self.gh, decision)
        self.assertEqual((found["action"], found["task"]), ("maintain", "confirmed"))

    def test_every_github_error_exit_of_route_replies_or_goes_through_the_stop_helper(self):
        tree = ast.parse((ROOT / "nexkit" / "route.py").read_text())
        helper, replied = 0, 0

        def names_github_error(handler):
            node = handler.type
            nodes = node.elts if isinstance(node, ast.Tuple) else [node]
            return any(isinstance(n, ast.Name) and n.id == "GitHubError" for n in nodes)

        def callee(call):
            return call.func.id if isinstance(call.func, ast.Name) else None

        def reply_of(call):
            if len(call.args) > 1:
                return call.args[1]
            return next((k.value for k in call.keywords if k.arg == "reply_to"), None)

        for handler in ast.walk(tree):
            if not isinstance(handler, ast.ExceptHandler) or not names_github_error(handler):
                continue
            for node in ast.walk(handler):
                if not isinstance(node, ast.Return) or not isinstance(node.value, ast.Call):
                    continue
                name = callee(node.value)
                if name == "_person_stopped":
                    helper += 1
                elif name == "_none":
                    reply = reply_of(node.value)
                    self.assertIsNotNone(reply, f"line {node.lineno}: a GitHub error, no reply")
                    self.assertFalse(
                        isinstance(reply, ast.Constant) and reply.value is None,
                        f"line {node.lineno}: a GitHub error replies to None",
                    )
                    replied += 1
        # A walk that found nothing would pass for any code.
        self.assertGreaterEqual(helper, 4)
        self.assertGreaterEqual(replied, 1)


if __name__ == "__main__":
    unittest.main()
