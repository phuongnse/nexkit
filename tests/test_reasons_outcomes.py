"""Each mention of a run's outcome that needs a person names a step that clears it. Each case sets
up one outcome of `report.NEEDS_PERSON`, or a variant that `report.needs_person` builds from one,
through `report.report` on the fake GitHub, and follows each step that the mention names on a new
setup of it (`tests.reasons.follow`). A command passes when `route` starts its run. A merge or a
close passes when the item that `nexkit status` lists before the step, from its stored reason, is
gone after it. The mention's words and status's words differ until the mention takes them from the
host's table. A cause outside GitHub, which the fake injects for the setup, is cleared before the
step is played. The test fails when `NEEDS_PERSON` has an outcome with no case, and when a case
names an outcome that it no longer has.

`REASONS` holds the cases of the other reasons of report.py and maintain.py, and of the words of
`nexkit status` (`host.attention_words`), which are followed the same way. A second test reads
those modules for every `person(` call and `*_DO` step, and fails when one has no case in `SITES`
or a case has no reason. The functions of the merge paths are named in `MERGE_PATHS` and left to
tests/test_reasons_engine_merge.py.
"""

import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

from nexkit import agent, autopilot, host, item_state, progress, refusal, report, status
from nexkit import maintain as maintain_module
from nexkit.github import GitHubError
from nexkit.maintain import maintain, resolve_conflicts
from nexkit.state import empty_state, render_run, render_state, setup_fingerprint
from tests import reasons
from tests.support import FIX_OUTPUT, FakeGitHub, make_config, play_steps, store_fields
from tests.test_conflicts import CHECKED, NEW_BASE
from tests.test_host import engine_run, restate, round_stored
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

    def __init__(self, outcome, d, cfg, pull=None, clear=None, reply=None, again=None):
        self.outcome, self.decision, self.cfg = outcome, d, cfg
        self.name = None
        self.pull, self.clear = pull, clear
        self.given = reply
        # The command that "post the command again" posts: the stopped run's own.
        self.again = again or (reasons.COMMAND_OF[d["action"]] if d else None)

    @property
    def reply(self):
        """The reason that the case is about: the mention's, or what `nexkit status` lists."""
        return self.given if self.given is not None else self.outcome["attention"]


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
        """The `Stop` of case `name` of `CASES` or of `REASONS` on a new fake GitHub."""
        self.fresh()
        outcome, method = CASES[name] if name in CASES else (None, REASONS[name])
        stop = getattr(self, method)()
        if outcome:
            self.assertEqual(stop.outcome["outcome"], outcome, name)
        self.assertTrue(stop.reply, name)
        stop.name = name
        return stop

    def without_pull(self):
        """The issue that no round published for has no pull request, as a run that stopped before
        it published leaves it. A second call leaves it so."""
        self.gh.pulls.pop(6, None)
        self.gh.issues.pop(6, None)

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

    def blocked_questions_plan(self):
        found = {"status": "blocked", "error": "Which port?"}
        found["output"] = {"blocker": "Which port?", "questions": [QUESTION]}
        return self.stop(found, decision("plan"))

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
        # A plan that stops reaches the engine, so no run stays pending for a sweep to let go.
        return self.agent_error_in(decision("plan"), config_off())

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
        self.gh.comment(6, render_state(empty_state(5)))
        found = {"status": "untrusted", "error": "@bob edited it"}
        self.write("nexkit-agent", "result.json", found)
        d, cfg = self.fix(auto=True), config()
        # The engine counts the automatic round on its way.
        self.store_round(d, cfg, HEAD, False)
        store_fields(self.gh, 5, rounds={"counted": 1})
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
        self.gh.comment(6, render_state(empty_state(5)))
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
        self.store_round(d, cfg, HEAD, False)
        store_fields(self.gh, 5, rounds={"counted": 1})
        refused = mock.patch.object(self.gh, "close_pull", side_effect=GitHubError(403, "No"))
        with refused, mock.patch.object(self.gh, "close_issue", side_effect=GitHubError(403, "No")):
            outcome = self.run_report(d, cfg, published=False, stored=True)
        return Stop(outcome, d, cfg, pull=6)

    # The other reasons of `report`: a plan, a ready pull request, a pause and a review that
    # could not start.

    def planned(self, plan, cfg=None, comment=1):
        """A plan run whose agent gave `plan`, without autopilot (`config_off`), so that the plan
        waits for a person. The issue has no pull request."""
        cfg = cfg or config_off()
        result = {"status": "done", "tokens": TOKENS, "output": plan}
        self.write("nexkit-agent", "result.json", result)
        posted = {
            "published": True,
            "comment": f"https://github.com/acme/app/issues/5#issuecomment-{comment}",
        }
        needs = {"publish": {"outputs": {"result": json.dumps(posted)}}}
        outcome = self.needing(needs, decision("plan"), cfg)
        self.without_pull()
        # `report` has sent the plan's result to the engine, so that a writer's command decides
        # on the plan and not on the plan run that is pending.
        return Stop(outcome, decision("plan"), cfg)

    def plan_no_change(self):
        stop = self.planned({"no_change": "Done by 8b9cb87."})
        self.assertEqual(stop.reply, report.NO_CHANGE_PLAN)
        return stop

    def plan_too_large(self):
        stop = self.planned({"too_large": True, "split": []})
        self.assertEqual(stop.reply, report.TOO_LARGE)
        # The parts that a person files by hand, as a plan that is too large asks for.
        for part in (7, 8):
            self.gh.add_issue(part)
            self.gh.parents[part] = 5
        return stop

    def plan_questions(self):
        stop = self.planned({"questions": [QUESTION]})
        self.assertTrue(
            stop.reply.startswith("answer the plan's questions with `/nexkit plan <answers>`")
        )
        return stop

    def ready_merge_by_hand(self):
        self.candidate()
        cfg = config()
        stop = Stop(self.run_report(cfg=cfg), decision(), cfg, pull=6)
        self.assertEqual(stop.reply, report.READY)
        return stop

    def ready_requirements(self):
        """A review round that passes while a writer's change of requirements stands that no fix
        round carries."""
        self.candidate()
        cfg = config()
        self.store_round(cfg=cfg)
        change = {"since": "2026-12-17T03:16:08Z", "carrying": True}
        restate(self.gh, 5, requirementsChanged=change)
        stop = Stop(self.run_report(cfg=cfg), decision(), cfg, pull=6)
        self.assertTrue(stop.reply.startswith("comment `/nexkit fix <the change>`"), stop.reply)
        return stop

    def criterion(self, status, name="floats add"):
        review = review_result()
        review["output"]["criteria"].append(
            {"criterion": name, "status": status, "test": "", "evidence": "No float test."}
        )
        return review

    def ready_confirm(self, auto):
        self.candidate(review=self.criterion("unverifiable", "passes five runs in a row"))
        cfg = config(merge={"auto": auto}, notify=["olivia"])
        stop = Stop(self.run_report(cfg=cfg), decision(), cfg, pull=6)
        self.assertTrue(stop.reply.startswith("confirm from the diff and the checks"), stop.reply)
        return stop

    def ready_confirm_auto(self):
        return self.ready_confirm(True)

    def ready_confirm_by_hand(self):
        return self.ready_confirm(False)

    def ready_decide(self, auto, confirm=False):
        """A review that finds a checklist item that only a person decides not met, which no
        fix round takes up."""
        accepted = "The change adds no exception to a check and loosens none"
        review = self.criterion("unverifiable") if confirm else review_result()
        review["output"]["verdict"] = "request_changes"
        review["output"]["findings"] = []
        entry = {"number": 1, "answer": "not_met", "evidence": "scan.json:3", "item": accepted}
        review["output"]["checklist"] = [{**entry, "person": True}]
        self.candidate(review=review)
        checklist = [{"text": accepted, "person": True}]
        cfg = config(merge={"auto": auto}, review={"checklist": checklist}, notify=["olivia"])
        stop = Stop(self.run_report(cfg=cfg), decision(), cfg, pull=6)
        self.assertTrue(stop.reply.startswith("decide the checklist items"), stop.reply)
        return stop

    def ready_decide_auto(self):
        return self.ready_decide(True)

    def ready_decide_by_hand(self):
        return self.ready_decide(False)

    def paused(self):
        """A plan that stopped at the usage limit, which NexKit does not resume."""
        limit = {
            "status": "paused",
            "error": "Claude hit the account's usage limit: You've hit your session limit",
            "limit": "You've hit your session limit · resets 4:40am (UTC)",
            "resume_at": "2026-10-11T04:40:00Z",
            "reset_known": True,
        }
        self.write("nexkit-agent", "result.json", limit)
        cfg, d = config_off(usage_limit={"resume": False}), decision("plan")
        stop = Stop(self.run_report(d=d, cfg=cfg, published=False, start=True), d, cfg)
        self.without_pull()
        self.assertEqual(stop.reply, report.PAUSED_REASON)
        return stop

    def up_to_date_review(self):
        """A conflict round that found nothing to do, whose review of the head could not start:
        the review is of an earlier version, and the dispatch fails."""
        cfg = config(merge={"auto": True})
        last = {"round": 1, "version": "b" * 40, "verdict": "approve", "findings": []}
        rounds = {"lastReview": last, "criteria": ["met"], "conflicts": 1}
        round_stored(
            self.gh,
            cfg,
            5,
            6,
            HEAD,
            state="fixing",
            pending=[engine_run("fix", HEAD)],
            rounds=rounds,
        )
        self.write("nexkit-agent", "result.json", agent.up_to_date("main"))
        d = decision("fix", pr=6, target=6, head=HEAD, auto=True, conflicts=True)
        refused = mock.patch.object(self.gh, "dispatch", side_effect=GitHubError(503, "down"))
        with refused:
            outcome = self.run_report(d=d, cfg=cfg, published=False)
        stop = Stop(outcome, d, cfg, pull=6)
        stop.clear = lambda: None
        self.assertTrue(stop.reply.startswith(report.PUSH_REVIEW))
        return stop

    # The reasons of `maintain`: a stop whose next round could not start, and a close that
    # GitHub refused.

    def superseded(self, **row):
        """A fix round of pull request 6 that is in its checks on `CHECKED` when the base branch
        moves under it, as `SupersededTests.setUp` builds it, with the fields `row` in its run
        comment. Gives the configuration."""
        cfg = config(setup=["npm ci"])
        self.gh = gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5, head_sha=CHECKED)
        gh.comment(6, render_state({"version": 2, "issue": 5}))
        first = {"round": 1, "trigger": "implement", "status": "success", "outcome": "auto_fix"}
        gh.comment(6, render_run({**first, "url": "https://x/runs/1", "head": "a" * 40}))
        fix = {
            "round": 2,
            "trigger": "fix (auto)",
            "status": "running",
            "url": "https://github.com/acme/app/actions/runs/50",
            "head": "a" * 40,
            "setup": setup_fingerprint(cfg["setup"]),
            **row,
        }
        gh.comment(6, render_run(fix))
        round_stored(gh, cfg, 5, 6, head=CHECKED, rounds={"counted": 1, "automatic": True})
        order = ["route", "agent", "publish", "shards", "verify", "combine", "review", "report"]
        jobs = [{"name": f"nexkit / {job}", "status": "completed"} for job in order]
        jobs = jobs[: order.index("verify")]
        jobs.append({"name": "nexkit / verify (unit)", "status": "completed"})
        jobs.append({"name": "nexkit / verify (e2e)", "status": "in_progress"})
        gh.jobs[50] = jobs
        gh.runs[50] = {"status": "in_progress", "run_attempt": 1}
        # `main` moved since the round published `CHECKED`.
        gh.branches["main"] = NEW_BASE
        return cfg

    def stop_sweep(self, cfg):
        """The sweep that stops the round, and the stop that it left on the pull request."""
        with mock.patch("nexkit.maintain.time.sleep"):
            resolve_conflicts(self.gh, "main", "nexkit.yml", "main", 3, delay=0)
        run = self.gh.run_comments(6)[-1]["run"]
        self.assertEqual((run["status"], run["outcome"]), ("failure", "stop_failed"))
        self.assertEqual(run["attention"], maintain_module.STOP_FAILED_REASON)
        return Stop(run, None, cfg, pull=6, reply=run["attention"], again="review")

    def stop_failed_behind(self):
        """The rules want pull requests up to date, the head lacks the base branch, and GitHub
        refuses to update the branch."""
        cfg = self.superseded()
        self.gh.strict = True
        self.gh.compares[(NEW_BASE, CHECKED)] = {"behind_by": 1}
        refused = mock.patch.object(self.gh, "update_branch", side_effect=GitHubError(422, "no"))
        with refused:
            return self.stop_sweep(cfg)

    def stop_failed_conflicting(self):
        """The pull request conflicts with the base branch, and a conflict round started on this
        commit of the base branch already, so none starts again."""
        cfg = self.superseded(conflicts_started=NEW_BASE)
        self.gh.pulls[6]["mergeable"] = False
        return self.stop_sweep(cfg)

    def stop_failed_pushed(self):
        """A push moves the branch of a pull request whose round is in its checks, and GitHub
        refuses the dispatch of the review of the new head."""
        cfg = self.superseded()
        self.gh.pulls[6]["head"]["sha"] = "f" * 40
        refused = mock.patch.object(self.gh, "dispatch", side_effect=GitHubError(503, "down"))
        pull = self.gh.pull(6)
        # As `report` stops its own round: with the round's own record.
        own = {"head": CHECKED, "passed": {}, "fields": {}}
        with refused:
            stoppable = maintain_module._stoppable(self.gh, pull)
            line = maintain_module.stop_for_push(
                self.gh, cfg, pull, stoppable, "nexkit.yml", "main", own
            )[1]
        self.assertTrue(line.startswith("#6: NexKit stopped this round"), line)
        run = self.gh.run_comments(6)[-1]["run"]
        self.assertEqual((run["status"], run["outcome"]), ("failure", "stop_failed"))
        self.assertEqual(run["attention"], maintain_module.PUSH_STOP_FAILED_REASON)
        return Stop(run, None, cfg, pull=6, reply=run["attention"], again="review")

    def base_close_failed(self):
        """A pull request whose base branch already holds its change, that GitHub refuses to
        close, as `OnBaseTests.setUp` builds it."""
        self.gh = gh = FakeGitHub()
        gh.add_issue(5)
        gh.add_pull(6, 5, head_sha="e" * 40)
        gh.on_base.add("e" * 40)
        row = {"round": 1, "trigger": "review (auto)", "url": "https://x/6/1", "status": "success"}
        gh.comment(6, render_run({**row, "outcome": "branch_updated"}))
        found = {"action": "maintain", "task": "on_base", "issue": 5, "pr": 6, "base": "main"}
        found.update(head="e" * 40, merge_base="c" * 40)
        cfg = config()
        refused = mock.patch.object(gh, "close_pull", side_effect=GitHubError(403, "No"))
        with refused:
            lines = maintain(gh, found, cfg, workflow="nexkit.yml", ref="main")
        self.assertEqual(lines, ["#6: on_base_failed."])
        run = gh.run_comments(6)[-1]["run"]
        self.assertEqual(run["attention"], maintain_module.ON_BASE_FAILED)
        return Stop(run, None, cfg, pull=6, reply=run["attention"])

    # The reason that `nexkit status` words from a pull request's stored state.

    def stored_conflict(self):
        """A change that conflicts with its base branch, whose stored state waits for a person
        with `acceptRefused` once its conflict rounds are used up, and the reason that
        `nexkit status` lists for it (`host.attention_words`)."""
        cfg = config(conflicts={"auto_resolve": True, "max_rounds": 1})
        self.gh.pulls[6]["mergeable"] = False
        seen = {"changeId": "6", "version": HEAD, "conflicts": True, "merged": False}
        seen["empty"] = False
        attention = {"reason": "acceptRefused", "text": "The accept was refused.", "ref": None}
        stored = {"attention": attention, "observed": seen, "rounds": {"conflicts": 1}}
        round_stored(self.gh, cfg, 5, 6, HEAD, state="ready", pending=[], **stored)
        found = status.collect(self.gh, cfg, workers=1)["needs_person"]
        [reason] = [item["reason"] for item in found if item["number"] == 6]
        self.assertTrue(reason.startswith("comment `/nexkit fix` on pull request #6"), reason)
        self.assertIn("NexKit starts no more rounds", reason)
        return Stop(None, None, cfg, pull=6, reply=reason, again="fix")

    def entries(self, stop):
        """What `nexkit status` lists under *Needs a person*, for the runs' comments: autopilot's
        own preview, which `status` adds, is left out."""
        cfg = {**stop.cfg, "autopilot": {**stop.cfg["autopilot"], "enabled": False}}
        return status.collect(self.gh, cfg, workers=1)["needs_person"]

    def listed(self, stop):
        """The numbers of the items that `nexkit status` lists under *Needs a person*: the pull
        request of the case, else its issue. Status words the reason from the stored state, so
        the mention's words are not what it lists."""
        return [item["number"] for item in self.entries(stop)]

    def listed_words(self, stop):
        """What `nexkit status` lists for the item of the case, or None."""
        want = stop.pull or 5
        return next((i["reason"] for i in self.entries(stop) if i["number"] == want), None)

    def stored_words(self, stop):
        """What the host's table says for the reason that the stored state of the case's issue
        names: its `attention`, else its pending `needPerson` action. None when it names none."""
        try:
            doc = item_state.find(self.gh.comments(5))[1] or {}
        except (item_state.Edited, item_state.StateError):
            return None
        attention = doc.get("attention") or next(
            (a for a in doc.get("pending") or [] if a.get("kind") == "needPerson"), None
        )
        if attention is None:
            return None
        base = self.gh.pulls[stop.pull]["base"]["ref"] if stop.pull else None
        return host.attention_words(attention, doc, pull=stop.pull, base=base)

    def assert_listed(self, stop):
        """`nexkit status` lists the item of the case, a pull request else its issue, with the
        words of the reason that its stored state names, as `host.attention_words` words it."""
        words = self.stored_words(stop)
        self.assertIsNotNone(words, "the stored state names no reason")
        self.assertEqual(self.listed_words(stop), words, "the item is not listed with its reason")

    def assert_names_no_reason(self, stop):
        """The stored state of the case's issue names no reason for a person, and `nexkit status`
        lists nothing for it: the case is one of `NO_REASON`."""
        try:
            doc = item_state.find(self.gh.comments(5))[1] or {}
        except (item_state.Edited, item_state.StateError):
            doc = {}
        pending = [a for a in doc.get("pending") or [] if a.get("kind") == "needPerson"]
        self.assertEqual((doc.get("attention"), pending), (None, []), NO_REASON[stop.name])
        self.assertEqual(self.listed(stop), [], NO_REASON[stop.name])

    def follow(self, stop, only):
        """Follow the steps `only` of the mention of `stop` and check what each did."""
        again = stop.again
        acts = [s for s in only if s in reasons.ACTIONS and s not in reasons.PREPARE]
        if acts and stop.name not in NO_REASON:
            # Status lists the item, with the words of the reason its stored state names, before
            # the step, and no longer after it.
            self.assert_listed(stop)
        if stop.clear:
            stop.clear()
        followed = reasons.follow(
            self.gh, stop.cfg, 5, stop.reply, stop.pull, only=only, again=again, actions=True
        )
        self.assertCountEqual([step for step, _ in followed], only)
        for step, found in followed:
            if step in reasons.PREPARE:
                continue
            if step == "approve":
                # An approval only sends a step to the item's queue: it accepts, and merges
                # where the repository lets NexKit, when that step runs.
                self.assertEqual(found["action"], "maintain", (step, found))
                maintain(self.gh, found, stop.cfg, workflow="nexkit.yml", ref="main")
                play_steps(self.gh, stop.cfg)
            if step in reasons.ACTIONS and stop.name in NO_REASON:
                self.assert_names_no_reason(stop)
                continue
            if step not in reasons.ACTIONS:
                self.assertEqual(found["action"], reasons.STARTS[step], (step, found))
        if acts:
            self.assertNotIn(stop.pull or 5, self.listed(stop), f"{only}: the item is still listed")


# The cases whose stop the engine stores with no reason for a person, and why. The engine has
# already decided the end of each, and only GitHub's refusal, or a wait, is left. A host that
# listed them would decide a step of its own (D20), so `nexkit status` lists no engine reason for
# them. The mention names the step, and following it checks what the step does. A person who
# wants status to list these files an issue for the engine to store a reason.
NO_REASON = {
    "close failed": "the engine ended the item as `noChange`, and the close that GitHub refused "
    "is a pending `close` action",
    "on base, close failed": "the engine ended the item as `noChange`, and the close that GitHub "
    "refused is a pending `close` action",
    "close of a pull request refused": "NexKit closes the pull request without asking the "
    "engine, so the issue has no state comment",
    "required checks wait on an issue the sweeps do not look at": "the engine accepts the "
    "change, and the required checks that wait are a wait, not a reason",
}
# The cases whose mention asks for every one of its steps, not for any one of them.
TOGETHER = {
    "on base, close failed",
    "agent error, on a pull request, no autopilot",
    "agent failed, no autopilot",
    "agent failed, on a pull request, no autopilot",
    "publish failed, no autopilot",
    "publish failed, on a pull request, no autopilot",
}
CASES = {
    "blocked, with questions": ("agent_blocked", "blocked_questions"),
    "blocked, with questions, after a plan": ("agent_blocked", "blocked_questions_plan"),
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

# The other reasons of `report`, `maintain` and `status` that ask a person to act, by the name of
# the case. The case of a reason whose steps are not each followed alone has its `GROUPS`.
REASONS = {
    "plan finds no change": "plan_no_change",
    "plan too large": "plan_too_large",
    "plan with questions": "plan_questions",
    "ready, merge.auto off": "ready_merge_by_hand",
    "ready, change of requirements no round carries": "ready_requirements",
    "ready, criteria to confirm, merge.auto on": "ready_confirm_auto",
    "ready, criteria to confirm, merge.auto off": "ready_confirm_by_hand",
    "ready, items to decide, merge.auto on": "ready_decide_auto",
    "ready, items to decide, merge.auto off": "ready_decide_by_hand",
    "paused, not resumed": "paused",
    "up to date, review not started": "up_to_date_review",
    "stop failed, behind the base branch": "stop_failed_behind",
    "stop failed, conflicting": "stop_failed_conflicting",
    "stop failed, branch moved": "stop_failed_pushed",
    "close of a pull request refused": "base_close_failed",
    "status: stored conflict, no round left": "stored_conflict",
}
GROUPS = {
    # With `merge.auto` off, an approval accepts the items and the person merges after it.
    "ready, items to decide, merge.auto off": [["approve", "merge"], ["fix"]],
    # `/nexkit review` checks the commit that a person pushed, and starts nothing before it.
    "up to date, review not started": [["push", "review"]],
    # `/nexkit fix` is refused while the stopped round's checks are pending, so the reply names the
    # merge of the base branch, which a person pushes, and then the review of that head.
    "stop failed, behind the base branch": [["merge-base", "review"]],
    "stop failed, conflicting": [["merge-base", "review"]],
    "close of a pull request refused": [["close-pull", "close-issue"]],
}


# Each reason of report.py, maintain.py and status.py that asks a person to act, as `reasons.keyed`
# keys its site, with the cases that follow it. `needs_person`'s one `person(do, why)` call gives
# every outcome of `report.NEEDS_PERSON`, so each case of `CASES` follows it.
READY_ITEMS = ("ready, items to decide, merge.auto on", "ready, items to decide, merge.auto off")
READY_CRITERIA = (
    "ready, criteria to confirm, merge.auto on",
    "ready, criteria to confirm, merge.auto off",
)
STOP_FAILED = ("stop failed, behind the base branch", "stop failed, conflicting")
SITES = {
    ("maintain", "ON_BASE_FAILED", "person", "*ON_BASE_FAILED_NEED", 0): [
        "close of a pull request refused"
    ],
    ("maintain", "STOP_FAILED_REASON", "person", "<expr>", 0): list(STOP_FAILED),
    ("maintain", "PUSH_STOP_FAILED_REASON", "person", "<expr>", 0): ["stop failed, branch moved"],
    ("report", "<module>", "do", "BLOCKED_NOTHING_PULL_DO", 0): [
        "blocked, nothing to answer, on a pull request"
    ],
    ("report", "<module>", "do", "CARRY_DO", 0): ["ready, change of requirements no round carries"],
    ("report", "<module>", "do", "TOO_LARGE_DO", 0): ["plan too large"],
    ("report", "NO_CHANGE_PLAN", "person", "<expr>", 0): ["plan finds no change"],
    ("report", "PAUSED_REASON", "person", "<expr>", 0): ["paused, not resumed"],
    ("report", "READY", "person", "<expr>", 0): ["ready, merge.auto off"],
    ("report", "TOO_LARGE", "person", "TOO_LARGE_DO", 0): ["plan too large"],
    ("report", "_planned", "person", "<expr>", 0): ["plan with questions"],
    ("report", "_start_review", "person", "PUSH_REVIEW", 0): ["up to date, review not started"],
    ("report", "needs_person", "person", "<expr>", 0): list(READY_ITEMS),
    ("report", "needs_person", "person", "<expr>", 1): list(READY_CRITERIA),
    ("report", "needs_person", "person", "<expr>", 2): [
        "ready, change of requirements no round carries"
    ],
    ("report", "needs_person", "person", "do", 0): list(CASES),
    ("host", "attention_words", "person", "*do", 0): ["status: stored conflict, no round left"],
}
# The modules whose reasons the cases cover, and the kinds of site that count as a reason.
MODULES = ("report", "maintain")
# The one function of the host whose reason this module covers: the words of `nexkit status`.
HOSTED = {("host", "attention_words")}
KINDS = ("person", "do")
# The functions of the merge paths of report.py, whose engine refusals
# tests/test_reasons_engine_merge.py covers, so that no case here does. Each must still hold a
# reason, so that this list cannot go stale.
MERGE_PATHS = {
    ("report", "_seen"),
    ("report", "_engine_refused"),
    ("report", "_refused"),
    ("report", "_update_branch"),
}


def covers(site):
    """Whether this module covers the site of `reasons.found` (as `reasons.keyed` keys it): a
    reason of `MODULES` outside `MERGE_PATHS`, which `scope` finds."""
    return (
        (site[0] in MODULES or site[:2] in HOSTED)
        and site[2] in KINDS
        and (site[:2] not in MERGE_PATHS)
    )


def scope(sources=None):
    """(the keyed reason sites of `MODULES` outside `MERGE_PATHS`, the functions of `MERGE_PATHS`
    that hold a reason), from `sources` (the modules of `nexkit/` by default)."""
    sites = [
        site
        for site in reasons.keyed(reasons.found(sources))
        if (site[0] in MODULES or site[:2] in HOSTED) and site[2] in KINDS
    ]
    held = {(module, function) for module, function, *_ in sites} & MERGE_PATHS
    return {site for site in sites if covers(site)}, held


def problems(table, sources=None):
    """What is wrong between the reasons of the code and the sites of `table`: a reason with no
    case, a case for a site the code no longer has, and a merge-path function with no reason."""
    found, held = scope(sources)
    return {
        "no case": found - set(table),
        "no reason": set(table) - found,
        "merge path without a reason": MERGE_PATHS - held,
    }


class OutcomeTests(OutcomeCase):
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

    def test_each_step_of_each_other_reason_gets_the_item_out_of_it(self):
        for name in REASONS:
            probe = self.stopped(name)
            named = reasons.steps(probe.reply, probe.again, actions=True)
            self.assertTrue(named, f"{name}: the reason names no step to follow")
            groups = GROUPS.get(name) or [[step] for step in named]
            self.assertEqual({step for group in groups for step in group} - set(named), set(), name)
            for group in groups:
                with self.subTest(case=name, steps=group):
                    self.follow(self.stopped(name), group)

    def test_each_reason_of_the_code_has_a_case_and_each_case_a_reason(self):
        self.assertEqual(
            problems(SITES),
            {"no case": set(), "no reason": set(), "merge path without a reason": set()},
        )
        named = {name for names in SITES.values() for name in names}
        self.assertEqual(named - set(CASES) - set(REASONS), set(), "a site names no case")
        self.assertEqual(set(REASONS) - named, set(), "a case that no site names")
        self.assertEqual(set(CASES) - named, set(), "a case that no site names")

    def test_the_scope_check_reports_a_reason_with_no_case_and_a_case_with_no_reason(self):
        sources = {
            "host": "class Refused(Exception): pass\n",
            "autopilot": "def person(do, why): return do\n",
            "report": (
                "from . import autopilot\n"
                "READY = autopilot.person('merge it', 'why')\n"
                "PAUSED = autopilot.person('post it again', 'why')\n"
                "TOO_LARGE_DO = 'split it'\n"
                "def _seen(do):\n"
                "    return autopilot.person(do, 'why')\n"
                "def _refused(do):\n"
                "    return autopilot.person(do, 'why')\n"
            ),
            "maintain": (
                "from . import autopilot\ndef f():\n    return autopilot.person('x', 'y')\n"
            ),
        }
        table = {
            ("report", "READY", "person", "<expr>", 0): ["a case"],
            ("report", "TOO_LARGE_DO", "person", "<expr>", 0): ["a case of a reason that is gone"],
            ("maintain", "f", "person", "<expr>", 0): ["a case"],
        }
        found = problems(table, sources)
        # The merge paths are left out: `_seen` and `_refused` need no case.
        self.assertEqual(
            found["no case"],
            {
                ("report", "PAUSED", "person", "<expr>", 0),
                ("report", "<module>", "do", "TOO_LARGE_DO", 0),
            },
        )
        self.assertEqual(found["no reason"], {("report", "TOO_LARGE_DO", "person", "<expr>", 0)})
        # Two of the four merge-path functions hold no reason here.
        self.assertEqual(
            found["merge path without a reason"],
            {("report", "_engine_refused"), ("report", "_update_branch")},
        )
        sites, held = scope(sources)
        self.assertNotIn(("report", "_seen", "person", "do", 0), sites)
        self.assertEqual(held, {("report", "_seen"), ("report", "_refused")})

    def test_a_criterion_that_a_person_confirms_by_approving_is_merged_when_the_queue_runs(self):
        stop = self.stopped("ready, criteria to confirm, merge.auto on")
        self.assert_listed(stop)
        [(step, found)] = reasons.follow(self.gh, stop.cfg, 5, stop.reply, 6, actions=True)
        self.assertEqual((step, found["action"]), ("approve", "maintain"))
        # The approval only sends a step to the item's queue: nothing merges before it runs.
        self.assertEqual(self.gh.merged, [])
        maintain(self.gh, found, stop.cfg, workflow="nexkit.yml", ref="main")
        play_steps(self.gh, stop.cfg)
        self.assertEqual([(number, sha) for number, sha, _ in self.gh.merged], [(6, HEAD)])
        self.assertNotIn(6, self.listed(stop))

    def test_the_mention_of_a_plan_that_is_too_large_names_the_command_that_plans_it_again(self):
        stop = self.stopped("plan too large")
        self.assertIn("comment `/nexkit plan <the change>`", stop.reply)
        self.assertNotIn("comment the change on it", stop.reply)
        self.assertEqual(reasons.steps(stop.reply), ["split", "plan"])
        [(_, split)] = reasons.follow(self.gh, stop.cfg, 5, stop.reply, only="split")
        self.assertEqual((split["action"], split["task"]), ("maintain", "split"))
        self.gh.issues[5]["body"] = "Only the parser."
        [(_, plan)] = reasons.follow(self.gh, stop.cfg, 5, stop.reply, only="plan")
        self.assertEqual(plan["action"], "plan")

    def test_the_cases_are_the_outcomes_that_need_a_person(self):
        cases = {outcome for outcome, _ in CASES.values()}
        outcomes = set(report.NEEDS_PERSON)
        self.assertEqual(outcomes - cases, set(), "an outcome with no case")
        self.assertEqual(cases - outcomes, set(), "a case whose outcome is no longer there")

    def test_the_mention_of_each_variant_says_what_it_should(self):
        wanted = {
            "blocked, nothing to answer": report.BLOCKED_NOTHING[0],
            "blocked, with questions, after a plan": report.PLAN_BLOCKED,
            "blocked, nothing to answer, on a pull request": report.BLOCKED_NOTHING_PULL_DO,
            "blocked, questions, on a pull request": (
                "answer the questions in the round's comment with `/nexkit plan <answers>`"
            ),
            "blocked, a new plan, on a pull request": autopilot.REPLAN_IN_PULL_DO,
            "agent error, no autopilot": report.PLAN_ERROR,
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
                self.assertNotIn(report.CLEAR_STATE, taken)
                if kind == "agent error":
                    # The plan's stop reached the engine: its command starts at once.
                    self.assertNotIn(report.LET_GO, taken)
                    self.assertNotIn(report.CLEAR_STATE, off)
                else:
                    self.assertIn(report.CLEAR_STATE, off)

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
                self.assert_listed(stop)
                reasons.follow(self.gh, stop.cfg, 5, stop.reply, 6, only=step, actions=True)
                self.assertNotIn(6, self.listed(stop))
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
