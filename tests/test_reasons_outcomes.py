"""Each mention of a run's outcome that needs a person names a step that clears it. Each case sets
up one outcome of `report.NEEDS_PERSON`, or a variant that `report.needs_person` builds from one,
through `report.report` on the fake GitHub, and follows each step that the mention names on a new
setup of it (`tests.reasons.follow`). A command passes when `route` starts its run. A merge or a
close passes when the mention's reason, listed by `nexkit status` before the step, is gone after it.
A cause outside GitHub, which the fake injects for the setup, is cleared before the step is played.
The test fails when `NEEDS_PERSON` has an outcome with no case, and when a case names an outcome
that it no longer has.
"""

import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from nexkit import autopilot, host, item_state, progress, refusal, report, status
from nexkit.github import GitHubError
from nexkit.state import empty_state, render_state
from tests import reasons
from tests.support import FIX_OUTPUT, FakeGitHub, make_config, store_fields
from tests.test_report import (
    HEAD,
    TOKENS,
    WORKFLOW,
    ReportCase,
    decision,
    review_result,
)

FINDING = {"severity": "blocking", "file": "calc.py", "line": 2, "body": "Wrong sign"}
QUESTION = {"question": "Which port?", "options": ["80", "8080"], "recommended": 0}
OWN = {"number": 5, "pull": 6}


class Stop:
    """An outcome as `report` left it: its record (`outcome`), the `decision` of the run that
    stopped, the configuration, the pull request that is open for it or None, and what clears a
    cause that the setup injected on the fake GitHub, called before a step is played."""

    def __init__(self, outcome, d, cfg, pull=None, clear=None):
        self.outcome, self.decision, self.cfg = outcome, d, cfg
        self.pull, self.clear = pull, clear

    @property
    def reply(self):
        return self.outcome["attention"]


def config(**settings):
    """A configuration whose autopilot takes every issue and answers no question, so that the
    stored state of a stopped run is settled as a repository that uses NexKit leaves it
    (`autopilot.carries_on`), and a person is still needed."""
    autopilot_settings = {"enabled": True, "scope": None, "answer": "never"}
    autopilot_settings.update(settings.pop("autopilot", {}))
    return make_config(autopilot=autopilot_settings, **settings)


def config_off(**settings):
    """A configuration without autopilot, which takes no item: no sweep lets a stored run go."""
    return config(autopilot={"enabled": False}, **settings)


class OutcomeCase(ReportCase):
    """One method for each case of `CASES`, which sets up the outcome and returns its `Stop`."""

    def fresh(self):
        """A new fake GitHub, as `setUp` builds it."""
        self.tearDown()
        self.setUp()

    def stopped(self, name):
        """The `Stop` of case `name` on a new fake GitHub."""
        self.fresh()
        outcome, method = CASES[name]
        stop = getattr(self, method)()
        self.assertEqual(stop.outcome["outcome"], outcome, name)
        self.assertTrue(stop.reply, name)
        return stop

    def without_pull(self):
        """The issue that no round published for has no pull request, as a run that stopped before
        it published leaves it."""
        del self.gh.pulls[6]
        del self.gh.issues[6]

    def needing(self, needs, d, cfg, head=HEAD, published=False, before=None):
        """Report a run whose jobs ended as `needs`, as `report` is called after them. `before`
        changes the stored state first."""
        os.environ["GITHUB_RUN_ID"] = str(next(self.run_ids))
        progress.start(self.gh, d)
        self.forget_state()
        self.store_round(d, cfg, head=head, published=published)
        if before:
            before()
        return report.report(
            self.gh,
            d,
            cfg,
            needs,
            self.artifacts,
            workflow_ref=WORKFLOW,
            default_branch="main",
        )

    def stop(self, result, d=None, cfg=None, **run):
        """A run whose agent ended with `result`, on its decision `d` (default `/nexkit go`). A
        run on the issue leaves no pull request."""
        d = d or decision()
        cfg = cfg or config()
        self.write("nexkit-agent", "result.json", result)
        outcome = self.run_report(d=d, cfg=cfg, published=False, start=True, **run)
        if d["action"] != "fix":
            self.without_pull()
        return Stop(outcome, d, cfg, pull=6 if d["action"] == "fix" else None)

    def fix(self, **kw):
        return decision("fix", pr=6, target=6, head=HEAD, **kw)

    # The blocked round and its variants.

    def blocked_questions(self):
        found = {"status": "blocked", "error": "Which port?"}
        found["output"] = {"blocker": "", "questions": [QUESTION]}
        return self.stop(found)

    def blocked_nothing(self):
        return self.stop({"status": "blocked", "error": "Need API key"})

    def blocked_nothing_on_pull(self):
        return self.stop({"status": "blocked", "error": "Need API key"}, self.fix())

    def blocked_questions_on_pull(self):
        found = {"status": "blocked", "error": "Which port?"}
        found["output"] = {"blocker": "", "questions": [QUESTION]}
        return self.stop(found, self.fix())

    def blocked_replan_on_pull(self):
        found = {"status": "blocked", "error": "Split it?"}
        asked = {"question": "Split it?", "options": ["Split", "Keep"], "recommended": 1}
        asked["replans"] = [1]
        found["output"] = {"blocker": "", "questions": [asked]}
        return self.stop(found, self.fix())

    # An agent or a job that stopped.

    def agent_error(self):
        return self.stop({"status": "error", "error": "Claude stopped (error_max_turns)."})

    def timed_out(self, d=None, pull=None):
        """An agent that ran out of time, after autopilot asked for a split once already, so that
        a person decides."""
        error = "Claude did not finish within 30 minutes."
        found = {"status": "error", "error": error, "timed_out": True}
        self.write("nexkit-agent", "result.json", found)
        d, cfg = d or decision(), config()
        asked = lambda: store_fields(self.gh, 5, asked=["split"])  # noqa: E731
        outcome = self.needing({}, d, cfg, before=asked)
        if not pull:
            self.without_pull()
        stop = Stop(outcome, d, cfg, pull=pull)
        stop.clear = lambda: stop.cfg["stages"]["implement"].update(timeout_minutes=90)
        return stop

    def timed_out_on_pull(self):
        return self.timed_out(self.fix(), pull=6)

    def agent_error_on_pull(self):
        return self.letting_go(self.agent_error_in(self.fix()))

    def agent_error_in(self, d, cfg=None):
        found = {"status": "error", "error": "Claude stopped (error_max_turns)."}
        return self.stop(found, d, cfg)

    def letting_go(self, stop):
        """`stop`, whose run stays pending in the item's state until autopilot's sweep lets it
        go, which is the cause that a person clears before the command. Where autopilot does not
        take the item, no sweep does: the mention names the step that a person takes instead."""
        if stop.cfg["autopilot"]["enabled"]:
            stop.clear = lambda: self.let_go(stop)
        return stop

    def agent_error_off(self):
        return self.letting_go(self.agent_error_in(decision("plan"), config_off()))

    def agent_error_on_pull_off(self):
        return self.letting_go(self.agent_error_in(self.fix(), config_off()))

    def let_go(self, stop):
        """Autopilot's sweep, once the stored run has not started for `autopilot.lost_after_minutes`
        and no run will carry it out: the engine ends that run (`autopilot._unrun`)."""
        item_state.read(self.gh, 5)[0]["updated_at"] = "2020-01-01T00:00:00Z"
        later = datetime.now(UTC) + timedelta(hours=1)
        pulls = {5: stop.pull} if stop.pull else {}
        found = autopilot._assess(self.gh, stop.cfg, self.gh.issue(5), pulls, now=later, write=True)
        self.assertIn(found["state"], ("waits", "start"))

    def agent_failed(self, d=None, cfg=None):
        d, cfg = d or decision(), cfg or config()
        outcome = self.needing({"agent": {"result": "cancelled"}}, d, cfg)
        pull = 6 if d["action"] == "fix" else None
        if not pull:
            self.without_pull()
        return self.letting_go(Stop(outcome, d, cfg, pull=pull))

    def agent_failed_on_pull(self):
        return self.agent_failed(self.fix())

    def agent_failed_off(self):
        return self.agent_failed(cfg=config_off())

    def agent_failed_on_pull_off(self):
        return self.agent_failed(self.fix(), config_off())

    def publish_failed(self, d=None, cfg=None):
        d, cfg = d or decision(), cfg or config(retry={"wait_minutes": [0]})
        self.write("nexkit-agent", "result.json", {"status": "done", "output": {}})
        result = {"published": False, "error": "protected branch hook declined"}
        needs = {"publish": {"outputs": {"result": json.dumps(result)}}}
        outcome = self.needing(needs, d, cfg)
        pull = 6 if d["action"] == "fix" else None
        if not pull:
            self.without_pull()
        return self.letting_go(Stop(outcome, d, cfg, pull=pull))

    def publish_failed_on_pull(self):
        return self.publish_failed(self.fix())

    def publish_failed_off(self):
        return self.publish_failed(cfg=config_off(retry={"wait_minutes": [0]}))

    def publish_failed_on_pull_off(self):
        return self.publish_failed(self.fix(), config_off(retry={"wait_minutes": [0]}))

    def retry_failed(self, d=None):
        """A job that failed as a whole, after the last wait of `retry.wait_minutes`."""
        d, cfg = d or decision(retry=3), config()
        outcome = self.run_report(d=d, cfg=cfg, published=False, start=True)
        pull = 6 if d["action"] == "fix" else None
        if not pull:
            self.without_pull()
        return Stop(outcome, d, cfg, pull=pull)

    def retry_failed_on_pull(self):
        return self.retry_failed(self.fix(retry=3))

    def retry_failed_once(self):
        found = {"status": "error", "error": "API 529", "transient": True}
        return self.stop(found, cfg=config(retry={"wait_minutes": []}))

    # A review, checks and a merge.

    def review_failed(self):
        error = "Claude did not finish within 25 minutes."
        self.candidate(review={"status": "error", "error": error})
        return Stop(self.run_report(), decision(), config(), pull=6)

    def review_failed_sign_in(self):
        error = "Claude stopped (error_during_execution). API Error: 401 authentication_error"
        self.candidate(review={"status": "error", "error": error})
        return Stop(self.run_report(), decision(), config(), pull=6)

    def needs_human(self):
        cfg = config(fix={"max_auto_rounds": 1})
        self.candidate(checks_pass=False, review=review_result("request_changes", [FINDING]))
        self.assertEqual(self.run_report(cfg=cfg)["outcome"], "auto_fix")
        d = self.fix(auto=True)
        # The fix round's publish job stores its commit before the checks run.
        agent = {"status": "done", "output": FIX_OUTPUT}
        self.assertTrue(host.round_published(self.gh, cfg, d, 6, HEAD, agent, None, False))
        return Stop(self.run_report(d=d, cfg=cfg), d, cfg, pull=6)

    def merge_refused(self):
        self.candidate()
        cfg = config(merge={"auto": True})
        self.gh.merge_error = GitHubError(405, "Required approving review")
        # No rule explains the refusal, so the mention says what it says when the round
        # recorded none (`refusal.FALLBACK_DO`, the same words as the table's).
        fallback = report.NEEDS_PERSON["merge_refused"]
        with mock.patch.object(report.refusal, "explain_safely", return_value=fallback):
            stop = Stop(self.run_report(cfg=cfg), decision(), cfg, pull=6)
        stop.clear = lambda: setattr(self.gh, "merge_error", None)
        return stop

    def merge_issue_closed(self):
        self.candidate()
        cfg = config(merge={"auto": True, "after_workflows": ["ci.yml"]}, notify=["olivia"])
        self.store_round(cfg=cfg)
        self.gh.issues[5].update(state="closed", state_reason="not_planned")
        return Stop(self.run_report(cfg=cfg), decision(), cfg, pull=6)

    def untrusted(self):
        self.gh.issues[5]["user"] = {"login": "bob"}
        self.gh.human_comment(5, "/nexkit trust", "alice")
        self.gh.edits[5] = [("bob", "2026-01-02T00:00:00Z")]

    def agent_untrusted(self):
        self.untrusted()
        state = {**empty_state(5), "auto_fixes": 1}
        self.gh.comment(6, render_state(state))
        found = {"status": "untrusted", "error": "@bob edited it"}
        self.write("nexkit-agent", "result.json", found)
        d, cfg = self.fix(auto=True), config()
        outcome = self.run_report(d, cfg, published=False, stored=True)
        return Stop(outcome, d, cfg, pull=6)

    def merge_untrusted(self):
        self.untrusted()
        self.candidate()
        cfg = config(merge={"auto": True})
        return Stop(self.run_report(cfg=cfg), decision(), cfg, pull=6)

    def conflicting(self):
        cfg = config(conflicts={"auto_resolve": True, "max_rounds": 1}, notify=["olivia"])
        conflicts = {"published": True, "pr": 6, "head": HEAD, "conflicts": ["calc.py"]}
        d = decision("fix", pr=6, target=6, head="a" * 40, auto=True)
        self.store_round(d, cfg, head=HEAD, published=False)
        store_fields(self.gh, 5, rounds={"conflicts": 1})
        agent = {"status": "done", "output": FIX_OUTPUT}
        host.round_published(self.gh, cfg, d, 6, HEAD, agent, None, True)
        outcome = self.report_published(conflicts, d=d, cfg=cfg)
        return Stop(outcome, d, cfg, pull=6)

    def report_published(self, published, d, cfg):
        """Report a round whose `publish` returned `published`, with no checks or review."""
        self.write("nexkit-agent", "result.json", {"status": "done", "tokens": TOKENS})
        return self.reporting({"publish": {"outputs": {"result": json.dumps(published)}}}, d, cfg)

    def reporting(self, needs, d, cfg):
        """The report of a round that is stored as it is, whose jobs ended as `needs`."""
        os.environ["GITHUB_RUN_ID"] = str(next(self.run_ids))
        return report.report(
            self.gh, d, cfg, needs, self.artifacts, workflow_ref=WORKFLOW, default_branch="main"
        )

    def recheck_failed(self):
        """A fix round whose agent found a cause outside the code, after which the checks and
        the review ran again on the same commit and still failed."""
        cfg = config()
        self.candidate(checks_pass=False, review=review_result("request_changes", [FINDING]))
        self.assertEqual(self.run_report(cfg=cfg)["outcome"], "auto_fix")
        d = self.fix(auto=True)
        cause = "The registry returned 500 Internal Server Error during `docker compose up`."
        agent = {"status": "done", "tokens": TOKENS, "recheck": True}
        agent["output"] = {**FIX_OUTPUT, "cause": cause, "cause_outside": True}
        self.write("nexkit-agent", "result.json", {**agent, "stage": "fix"})
        self.assertTrue(host.round_published(self.gh, cfg, d, 6, HEAD, agent, None, False))
        published = {"published": False, "recheck": True, "pr": 6, "head": HEAD}
        needs = {"publish": {"outputs": {"result": json.dumps(published)}}}
        return Stop(self.reporting(needs, d, cfg), d, cfg, pull=6)

    # An issue or a pull request that NexKit could not close.

    def close_failed(self):
        output = {
            "status": "done",
            "summary": "Nothing to change.",
            "no_change": "Done by 8b9cb87.",
        }
        found = {"status": "done", "no_change": True, "output": output}
        self.write("nexkit-agent", "result.json", found)
        result = json.dumps({"published": False, "no_change": True})
        needs = {"publish": {"outputs": {"result": result}}}
        self.gh.pulls[6]["state"] = self.gh.issues[6]["state"] = "closed"
        self.gh.close_errors[5] = GitHubError(403, "Forbidden")
        d, cfg = decision(), config()
        outcome = self.needing(needs, d, cfg)
        self.without_pull()
        return Stop(outcome, d, cfg, clear=self.gh.close_errors.clear)

    def on_base_failed(self):
        state = {"version": 2, "issue": 5, "auto_fixes": 1, "feedback": None}
        self.gh.comment(6, render_state(state))
        found = {
            "stage": "fix",
            "status": "already_on_base",
            "summary": "",
            "error": "`main` already holds the change of this pull request.",
            "merge_base": "c" * 40,
            "on_base": "b" * 40,
        }
        self.write("nexkit-agent", "result.json", found)
        d, cfg = self.fix(auto=True), config()
        refused = mock.patch.object(self.gh, "close_pull", side_effect=GitHubError(403, "No"))
        with refused, mock.patch.object(self.gh, "close_issue", side_effect=GitHubError(403, "No")):
            outcome = self.run_report(d, cfg, published=False, stored=True)
        return Stop(outcome, d, cfg, pull=6)


# The cases whose mention asks for every one of its steps, not for any one of them.
TOGETHER = {
    "on base, close failed",
    "agent error, no autopilot",
    "agent error, on a pull request, no autopilot",
    "agent failed, no autopilot",
    "agent failed, on a pull request, no autopilot",
    "publish failed, no autopilot",
    "publish failed, on a pull request, no autopilot",
}
CASES = {
    "blocked, with questions": ("agent_blocked", "blocked_questions"),
    "blocked, nothing to answer": ("agent_blocked", "blocked_nothing"),
    "blocked, nothing to answer, on a pull request": ("agent_blocked", "blocked_nothing_on_pull"),
    "blocked, questions, on a pull request": ("agent_blocked", "blocked_questions_on_pull"),
    "blocked, a new plan, on a pull request": ("agent_blocked", "blocked_replan_on_pull"),
    "agent error": ("agent_error", "agent_error"),
    "agent error, out of time": ("agent_error", "timed_out"),
    "agent error, out of time, on a pull request": ("agent_error", "timed_out_on_pull"),
    "agent error, on a pull request": ("agent_error", "agent_error_on_pull"),
    "agent error, no autopilot": ("agent_error", "agent_error_off"),
    "agent error, on a pull request, no autopilot": ("agent_error", "agent_error_on_pull_off"),
    "agent failed": ("agent_failed", "agent_failed"),
    "agent failed, on a pull request": ("agent_failed", "agent_failed_on_pull"),
    "agent failed, no autopilot": ("agent_failed", "agent_failed_off"),
    "agent failed, on a pull request, no autopilot": ("agent_failed", "agent_failed_on_pull_off"),
    "publish failed": ("publish_failed", "publish_failed"),
    "publish failed, on a pull request": ("publish_failed", "publish_failed_on_pull"),
    "publish failed, no autopilot": ("publish_failed", "publish_failed_off"),
    "publish failed, on a pull request, no autopilot": (
        "publish_failed",
        "publish_failed_on_pull_off",
    ),
    "retries used up": ("retry_failed", "retry_failed"),
    "retries used up, on a pull request": ("retry_failed", "retry_failed_on_pull"),
    "one stop, no waits": ("retry_failed", "retry_failed_once"),
    "review failed": ("review_failed", "review_failed"),
    "review failed, cannot sign in": ("review_failed", "review_failed_sign_in"),
    "checks still fail": ("needs_human", "needs_human"),
    "merge refused": ("merge_refused", "merge_refused"),
    "issue closed before the merge": ("merge_issue_closed", "merge_issue_closed"),
    "untrusted edit in a round": (autopilot.UNTRUSTED_ROUND, "agent_untrusted"),
    "untrusted edit before the merge": (autopilot.UNTRUSTED_MERGE, "merge_untrusted"),
    "close failed": ("close_failed", "close_failed"),
    "on base, close failed": ("on_base_failed", "on_base_failed"),
    "conflicts": ("conflicting", "conflicting"),
    "recheck failed": ("recheck_failed", "recheck_failed"),
}


class OutcomeTests(OutcomeCase):
    def entries(self, stop):
        """What `nexkit status` lists under *Needs a person*, for the runs' comments: autopilot's
        own preview, which `status` adds, is left out."""
        cfg = {**stop.cfg, "autopilot": {**stop.cfg["autopilot"], "enabled": False}}
        return status.collect(self.gh, cfg, workers=1)["needs_person"]

    def listed(self, stop):
        """The reasons that `nexkit status` lists under *Needs a person*."""
        return [item["reason"] for item in self.entries(stop)]

    def follow(self, stop, only):
        """Follow the steps `only` of the mention of `stop` and check what each did."""
        again = reasons.COMMAND_OF[stop.decision["action"]]
        before = self.listed(stop)
        if stop.clear:
            stop.clear()
        followed = reasons.follow(
            self.gh, stop.cfg, 5, stop.reply, stop.pull, only=only, again=again, actions=True
        )
        self.assertCountEqual([step for step, _ in followed], only)
        for step, found in followed:
            if step in reasons.PREPARE:
                continue
            if step in reasons.ACTIONS:
                self.assertIn(stop.reply, before, f"{step}: the reason was not listed before")
            else:
                self.assertEqual(found["action"], reasons.STARTS[step], (step, found))
        if any(step in reasons.ACTIONS and step not in reasons.PREPARE for step in only):
            self.assertNotIn(stop.reply, self.listed(stop), f"{only}: the reason is still listed")

    def test_each_step_of_each_mention_gets_the_item_out_of_its_stop(self):
        for name in CASES:
            probe = self.stopped(name)
            again = reasons.COMMAND_OF[probe.decision["action"]]
            named = reasons.steps(probe.reply, again, actions=True)
            self.assertTrue(named, f"{name}: the mention names no step to follow")
            groups = [named] if name in TOGETHER else [[step] for step in named]
            for group in groups:
                with self.subTest(case=name, steps=group):
                    self.follow(self.stopped(name), group)

    def test_the_cases_are_the_outcomes_that_need_a_person(self):
        cases = {outcome for outcome, _ in CASES.values()}
        outcomes = set(report.NEEDS_PERSON)
        self.assertEqual(outcomes - cases, set(), "an outcome with no case")
        self.assertEqual(cases - outcomes, set(), "a case whose outcome is no longer there")

    def test_the_mention_of_each_variant_says_what_it_should(self):
        wanted = {
            "blocked, nothing to answer": report.BLOCKED_NOTHING[0],
            "blocked, nothing to answer, on a pull request": report.BLOCKED_NOTHING_PULL_DO,
            "blocked, questions, on a pull request": (
                "answer the questions in the round's comment with `/nexkit plan <answers>`"
            ),
            "blocked, a new plan, on a pull request": autopilot.REPLAN_IN_PULL_DO,
            "agent error, out of time": "comment `/nexkit plan` to split the issue",
            "agent error, out of time, on a pull request": "then post the command again",
            "review failed, cannot sign in": "fix the review agent's secret",
            "retries used up": "once the cause has passed, comment `/nexkit plan`",
            "one stop, no waits": "with `retry.wait_minutes` empty NexKit does not run",
        }
        for name, text in wanted.items():
            with self.subTest(case=name):
                self.assertIn(text, self.stopped(name).reply)
        self.assertIn("4 times, the last after every wait", self.stopped("retries used up").reply)

    def test_a_stored_run_is_let_go_by_autopilots_sweep_only_where_autopilot_takes_the_item(self):
        for kind in ("agent error", "agent failed", "publish failed"):
            taken, off = self.stopped(kind).reply, self.stopped(f"{kind}, no autopilot").reply
            on_pull = self.stopped(f"{kind}, on a pull request").reply
            pull_off = self.stopped(f"{kind}, on a pull request, no autopilot").reply
            with self.subTest(kind=kind):
                self.assertIn(report.LET_GO, on_pull)
                self.assertNotIn(report.LET_GO, pull_off)
                self.assertIn(report.PUSH_REVIEW, pull_off)
                self.assertNotIn(report.LET_GO, off)
                self.assertIn(report.CLEAR_STATE, off)
                self.assertNotIn(report.CLEAR_STATE, taken)

    def test_post_the_command_again_is_the_command_of_the_run_that_stopped(self):
        stop = self.stopped("agent error, on a pull request")
        self.assertIn("post the command again", stop.reply)
        self.assertEqual(reasons.steps(stop.reply), [])
        self.assertEqual(reasons.steps(stop.reply, "fix"), ["fix"])
        self.assertEqual(reasons.COMMAND_OF[stop.decision["action"]], "fix")
        stop.clear()
        [(step, found)] = reasons.follow(
            self.gh, stop.cfg, 5, stop.reply, stop.pull, again="fix", actions=True
        )
        self.assertEqual((step, found["action"]), ("fix", "fix"))

    def test_a_go_that_is_posted_again_starts_the_implement_run(self):
        gh, cfg = FakeGitHub(), config()
        gh.add_issue(5)
        self.assertTrue(host.store_created(gh, cfg, 5))
        reply = "read the log, then post the command again"
        self.assertEqual(reasons.steps(reply, "go"), ["go"])
        [(step, found)] = reasons.follow(gh, cfg, 5, reply, None, again="go")
        self.assertEqual((step, found["action"]), ("go", "implement"))
        for action, command in reasons.COMMAND_OF.items():
            self.assertEqual(reasons.STARTS[command], action)

    def test_merging_and_closing_the_pull_request_remove_its_reason_from_status(self):
        for name, step in (
            ("issue closed before the merge", "merge"),
            ("issue closed before the merge", "close-pull"),
            ("checks still fail", "close-pull"),
        ):
            with self.subTest(case=name, step=step):
                stop = self.stopped(name)
                before = [(i["number"], i["reason"]) for i in self.entries(stop)]
                self.assertIn((6, stop.reply), before)
                reasons.follow(self.gh, stop.cfg, 5, stop.reply, 6, only=step, actions=True)
                self.assertNotIn(
                    (6, stop.reply), [(i["number"], i["reason"]) for i in self.entries(stop)]
                )
                self.assertNotEqual(self.gh.pulls[6]["state"], "open")

    def test_the_mention_of_a_refused_merge_says_what_the_fallback_of_the_refusal_says(self):
        self.assertEqual(report.NEEDS_PERSON["merge_refused"][0], refusal.FALLBACK_DO)

    def test_the_finder_keys_a_constant_by_its_name_and_numbers_the_sites_that_share_a_key(self):
        sources = {
            "host": "class Refused(Exception): pass\n",
            "report": (
                "from . import autopilot\n"
                "READY = autopilot.person('review it', 'why')\n"
                "NEED = ('a', 'b')\n"
                "BOTH = autopilot.person(*NEED)\n"
                "def f(do):\n"
                "    autopilot.person(do, 'a')\n"
                "    autopilot.person(do, 'b')\n"
                "    return autopilot.person('x', 'c')\n"
            ),
            "autopilot": "def person(do, why): return do\n",
        }
        found = reasons.found(sources)
        sites = {(m, q, kind, key) for m, q, kind, key, _ in found if kind == "person"}
        self.assertEqual(
            sites,
            {
                ("report", "READY", "person", "<expr>"),
                ("report", "BOTH", "person", "*NEED"),
                ("report", "f", "person", "do"),
                ("report", "f", "person", "<expr>"),
            },
        )
        keyed = reasons.keyed(found)
        self.assertEqual(
            [site for site in keyed if site[1] == "f"],
            [
                ("report", "f", "person", "<expr>", 0),
                ("report", "f", "person", "do", 0),
                ("report", "f", "person", "do", 1),
            ],
        )
        self.assertIn(("report", "READY", "person", "<expr>", 0), keyed)


if __name__ == "__main__":
    unittest.main()
