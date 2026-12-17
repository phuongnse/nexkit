"""What a refused merge's mention says: the rule, the step that unblocks it, and for a code
owner review the files and their owners."""

import json
import re
import unittest
from unittest import mock

from nexkit import autopilot, host, item_state, refusal
from nexkit.engine.common import REQUIREMENTS
from nexkit.github import GitHubError
from nexkit.maintain import maintain
from nexkit.refusal import codeowners, explain, owners_of
from nexkit.state import render_run
from nexkit.status import collect
from tests.support import IMPLEMENT_OUTPUT, FakeGitHub, make_config, play_sweep
from tests.test_host import ACCEPT_ATTENTION, RoundCase, engine_run, restate, round_stored
from tests.test_report import HEAD, review_result

# What GitHub answers when a ruleset refuses a merge for a code owner review.
OWNER_REFUSAL = GitHubError(
    405,
    '{"message":"Repository rule violations found\\n\\nWaiting on code owner review from '
    'olivia.\\n\\n","documentation_url":"https://docs.github.com/rest"}',
)
TARGET = {"pr": 6, "base": "main"}
CAUSE = "requirementsUncarried"


class CodeOwnersTests(unittest.TestCase):
    def owners(self, text, path):
        return owners_of(codeowners(text), path)

    def test_the_last_matching_pattern_names_the_owners(self):
        text = "# Owners\n* @olivia\n*.js @js-team # scripts\n/docs/ @writer @acme/docs\n"
        self.assertEqual(self.owners(text, "app.py"), ["@olivia"])
        self.assertEqual(self.owners(text, "web/app.js"), ["@js-team"])
        self.assertEqual(self.owners(text, "docs/guide/a.md"), ["@writer", "@acme/docs"])
        # Anchored at the root: another folder named docs is not it.
        self.assertEqual(self.owners(text, "web/docs/a.md"), ["@olivia"])

    def test_patterns_follow_githubs_rules(self):
        cases = [
            ("apps/ @a", "src/apps/x.py", ["@a"]),  # a folder anywhere
            ("/build/logs/ @a", "build/logs/x/y.log", ["@a"]),
            ("/build/logs/ @a", "src/build/logs/y.log", []),
            ("docs/* @a", "docs/getting-started.md", ["@a"]),
            ("docs/* @a", "docs/build-app/troubleshooting.md", []),  # not deeper
            ("**/logs @a", "deeply/nested/logs/x.log", ["@a"]),
            ("src/**/test.py @a", "src/a/b/test.py", ["@a"]),
            ("README.md @a", "sub/README.md", ["@a"]),
            ("*.md @a\n/docs/x.md", "docs/x.md", []),  # a pattern without owners
            ("file?.txt @a", "file1.txt", ["@a"]),
        ]
        for text, path, expected in cases:
            with self.subTest(text=text, path=path):
                self.assertEqual(self.owners(text, path), expected)


class ExplainTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_pull(6, 5)

    def test_a_code_owner_review_names_the_files_their_owners_and_the_lines(self):
        self.gh.rules = [
            {"type": "pull_request", "parameters": {"require_code_owner_review": True}}
        ]
        self.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        self.gh.files[".github/CODEOWNERS"] = "/docs/reference/ @olivia\n*.py @alice\n"
        self.gh.pr_files[6] = [
            {"filename": "docs/reference/ui-glossary.json", "additions": 6, "deletions": 0},
            {"filename": "app.py", "additions": 2, "deletions": 1},
            {"filename": "README.md", "additions": 1, "deletions": 1},
        ]
        # Alice approved, so her file needs nothing more.
        self.gh.pr_reviews[6] = [{"user": {"login": "alice"}, "state": "APPROVED"}]
        do, why = explain(self.gh, TARGET, OWNER_REFUSAL)
        self.assertEqual(
            do, "approve the pull request as a code owner (`@olivia`), which NexKit then merges"
        )
        self.assertEqual(
            why,
            "GitHub requires a code owner's review for this file, and NexKit's App cannot "
            "review its own pull request: `docs/reference/ui-glossary.json` (+6 −0, owned by "
            "`@olivia`)",
        )

    def test_githubs_words_name_a_code_owner_review_that_classic_protection_requires(self):
        # NexKit's token may not read classic protection: no rule says it.
        self.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        self.gh.files["CODEOWNERS"] = "* @olivia\n"
        self.gh.pr_files[6] = [{"filename": "app.py", "additions": 1, "deletions": 0}]
        do, _ = explain(self.gh, TARGET, OWNER_REFUSAL)
        self.assertIn("as a code owner (`@olivia`)", do)
        # Without a CODEOWNERS file, NexKit still says whose review it waits for.
        del self.gh.files["CODEOWNERS"]
        do, why = explain(self.gh, TARGET, OWNER_REFUSAL)
        self.assertEqual(do, "a code owner approves the pull request, which NexKit then merges")
        self.assertIn("requires a code owner's review", why)

    def test_many_owned_files_are_counted(self):
        self.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        self.gh.rules = [
            {"type": "pull_request", "parameters": {"require_code_owner_review": True}}
        ]
        self.gh.files["CODEOWNERS"] = "* @olivia @acme/core\n"
        self.gh.pr_files[6] = [{"filename": f"f{n}.py"} for n in range(7)]
        _, why = explain(self.gh, TARGET, OWNER_REFUSAL)
        self.assertTrue(why.endswith("; and 2 more"), why)
        self.assertIn("owned by `@olivia`, `@acme/core`", why)

    def test_required_approvals(self):
        rule = {"required_approving_review_count": 2, "require_code_owner_review": False}
        self.gh.rules = [{"type": "pull_request", "parameters": rule}]
        self.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        self.gh.pr_reviews[6] = [
            {"user": {"login": "alice"}, "state": "CHANGES_REQUESTED"},
            {"user": {"login": "alice"}, "state": "APPROVED"},
            {"user": {"login": "olivia"}, "state": "COMMENTED"},
        ]
        refused = GitHubError(405, "At least 2 approving reviews are required.")
        self.assertEqual(
            explain(self.gh, TARGET, refused),
            (
                "approve the pull request, which NexKit then merges",
                "GitHub requires 2 approving reviews (1 given), and NexKit's App cannot review "
                "its own pull request",
            ),
        )

    def test_a_review_that_requests_changes(self):
        self.gh.review_states[6] = {"decision": "CHANGES_REQUESTED"}
        self.gh.pr_reviews[6] = [{"user": {"login": "olivia"}, "state": "CHANGES_REQUESTED"}]
        do, why = explain(self.gh, TARGET, GitHubError(405, "Changes requested"))
        self.assertEqual(
            do,
            "the reviewer who requested changes (`@olivia`) approves the pull request, which "
            "NexKit then merges, or dismisses the review and merges it",
        )
        self.assertIn("while a review requests changes", why)

    def test_conversations_draft_queue_signatures_deployments_and_squash(self):
        cases = [
            (
                [
                    {
                        "type": "pull_request",
                        "parameters": {"required_review_thread_resolution": True},
                    }
                ],
                {"unresolved": 2},
                {},
                "resolve the pull request's 2 open review conversations, then merge it",
            ),
            ([], {"draft": True}, {}, "mark the pull request ready for review, then merge it"),
            ([{"type": "merge_queue"}], {}, {}, "add the pull request to the merge queue"),
            (
                [{"type": "required_signatures"}],
                {},
                {},
                "merge the pull request yourself, or let NexKit's App bypass the rule",
            ),
            (
                [
                    {
                        "type": "required_deployments",
                        "parameters": {"required_deployment_environments": ["staging"]},
                    }
                ],
                {},
                {},
                "deploy the pull request to `staging`, then merge it",
            ),
            (
                [
                    {
                        "type": "pull_request",
                        "parameters": {"allowed_merge_methods": ["merge", "rebase"]},
                    }
                ],
                {},
                {},
                "allow squash merges in the repository's settings, then approve the pull request, "
                "which NexKit then merges, or merge it yourself",
            ),
            (
                [],
                {},
                {"allow_squash_merge": False},
                "allow squash merges in the repository's settings, then approve the pull request, "
                "which NexKit then merges, or merge it yourself",
            ),
        ]
        for rules, state, settings, do in cases:
            with self.subTest(rules=rules, settings=settings):
                self.gh.rules = rules
                self.gh.review_states[6] = state
                self.gh.repo_settings.update({"allow_squash_merge": True, **settings})
                self.assertEqual(explain(self.gh, TARGET, GitHubError(405, "no"))[0], do)

    def test_any_other_rule_quotes_githubs_answer(self):
        refused = GitHubError(405, '{"message": "Something new\\n@team <!-- x -->"}')
        self.assertEqual(
            explain(self.gh, TARGET, refused),
            (
                refusal.FALLBACK_DO,
                "GitHub refused the merge: `Something new @team <!-- x -->`",
            ),
        )

    def test_a_read_that_fails_leaves_githubs_answer(self):
        with mock.patch.object(self.gh, "reviews", side_effect=GitHubError(502, "down")):
            self.gh.review_states[6] = {"decision": "CHANGES_REQUESTED"}
            do, why = refusal.explain_safely(self.gh, TARGET, OWNER_REFUSAL)
        self.assertEqual(do, refusal.FALLBACK_DO)
        self.assertIn("Waiting on code owner review from olivia.", why)


class RefusedMergeReportTests(RoundCase):
    def test_the_round_and_the_mention_say_what_unblocks_the_merge(self):
        self.candidate()
        self.gh.rules = [
            {"type": "pull_request", "parameters": {"require_code_owner_review": True}}
        ]
        self.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        self.gh.files[".github/CODEOWNERS"] = "/docs/ @olivia\n"
        self.gh.pr_files[6] = [{"filename": "docs/a.md", "additions": 6, "deletions": 0}]
        self.gh.merge_error = OWNER_REFUSAL
        outcome = self.run_report(cfg=make_config(merge={"auto": True}, notify=["owner"]))
        self.assertEqual(outcome["outcome"], "merge_refused")
        reason = (
            "approve the pull request as a code owner (`@olivia`), which NexKit then merges. "
            "GitHub requires a code owner's review for this file, and NexKit's App cannot "
            "review its own pull request: `docs/a.md` (+6 −0, owned by `@olivia`)"
        )
        self.assertEqual(outcome["attention"], reason)
        [row] = self.gh.run_comments(6)
        self.assertIn(f"**What unblocks it:** {reason}.", row["body"])
        self.assertEqual(row["run"]["attention"], reason)
        mentions = [c["body"] for c in self.gh.comments(6) if c["body"].startswith("@owner")]
        self.assertEqual(mentions, [f"@owner a person is needed: {reason}."])

    def test_a_long_refusal_is_shown_whole_in_the_comment_and_inert_in_the_mention(self):
        self.candidate()
        said = " ".join(f"word{n}" for n in range(300))
        said += " with ``` and `````` and `ticks`, @someone and <!-- nexkit:state e30= --> <b>"
        self.assertGreater(len(said), 2000)
        self.gh.merge_error = GitHubError(405, json.dumps({"message": said}))
        cfg = make_config(merge={"auto": True}, notify=["owner"])
        outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "merge_refused")
        quoted = said.replace("<!-- nexkit:", "‹!-- nexkit:")
        block = f"\n```````\n{quoted}\n```````\n"
        [row] = self.gh.run_comments(6)
        self.assertIn(
            f"**What unblocks it:** {refusal.FALLBACK_DO}. GitHub refused the merge: ", row["body"]
        )
        self.assertIn(block, row["body"])
        self.assertNotIn("…", outcome["attention"])
        # The comment's marker reads back as it was written.
        self.assertEqual(row["run"]["outcome"], "merge_refused")
        self.assertEqual(row["run"]["attention"], outcome["attention"])
        self.assertIn(block, outcome["attention"])
        [mention] = [c["body"] for c in self.gh.comments(6) if c["body"].startswith("@owner")]
        self.assertIn(block.replace("-->", "--›"), mention)
        self.assertNotIn("<!--", mention)
        self.assertNotIn("-->", mention)
        self.assertEqual(mention, autopilot.mention_text(cfg, outcome["attention"]))
        outside = re.sub(r"^(`{3,}).*?^\1$", "", mention, flags=re.DOTALL | re.MULTILINE)
        self.assertNotIn("@", outside.removeprefix("@owner"))


APPROVED = {"action": "maintain", "task": "approved", "pr": 6, "issue": 5, "actor": "olivia"}


APPROVAL = {
    "action": "maintain",
    "task": "approval",
    "pr": 6,
    "issue": 5,
    "actor": "olivia",
    "review": 77,
}


class ApprovedMergeTests(RoundCase):
    """A writer's approval, or GitHub's `clean`, merges a pull request it refused."""

    def setUp(self):
        super().setUp()
        self.cfg = make_config(merge={"auto": True}, notify=["owner"])
        self.candidate()
        self.gh.review_states[6] = {"decision": "REVIEW_REQUIRED"}
        self.gh.files["CODEOWNERS"] = "* @olivia\n"
        self.gh.pr_files[6] = [{"filename": "app.py", "additions": 1, "deletions": 0}]
        self.gh.merge_error = OWNER_REFUSAL
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "merge_refused")
        self.gh.merge_error = None

    def approve(self, cfg=None, approval=APPROVED):
        return maintain(self.gh, approval, cfg or self.cfg, workflow="nexkit.yml", ref="main")

    def latest(self):
        return self.gh.run_comments(6)[-1]["run"]

    @staticmethod
    def later(review):
        """The approval in review `review`, a review of its own, which the item's state has not
        taken, as a second approval of the same pull request is."""
        return {**APPROVED, "review": review}

    def send(self, cfg=None, **fields):
        """The run of an approval, which only sends a `step` into the issue's queue."""
        approval = {**APPROVAL, **fields}
        return maintain(self.gh, approval, cfg or self.cfg, workflow="nexkit.yml", ref="main")

    def world(self):
        """Everything on GitHub that an approval run must leave as it is."""
        gh = self.gh
        return (
            {n: list(c) for n, c in gh.issue_comments.items()},
            list(gh.statuses),
            {n: i.get("labels") for n, i in gh.issues.items()},
            list(gh.merged),
            {n: i["state"] for n, i in gh.issues.items()},
            {n: p["state"] for n, p in gh.pulls.items()},
        )

    def test_an_approval_run_writes_nothing_and_sends_one_step_for_the_issue(self):
        before = self.world()
        self.assertEqual(self.send(), ["#6: sent @olivia's approval to #5's queue."])
        self.assertEqual(self.world(), before)
        [step] = self.gh.dispatches
        self.assertEqual(
            step["inputs"],
            {"command": "step", "number": "5", "note": "approval 6 77", "auto": "false"},
        )

    def test_an_approval_on_a_stored_round_sends_only_what_would_merge(self):
        # A round on its way, another outcome, another commit than the head of a ready
        # round, and a head that moved. The stored round is ready on HEAD, with no refusal to
        # answer, as the round that stored it left it.
        row = {"round": 2, "trigger": "fix", "url": "u", "status": "success", "head": HEAD}
        refused = item_state.read(self.gh, 5)[1]
        self.gh.round_comment(6, 3, HEAD, "failed", outcome="needs_human")
        self.assertIn("its latest round is `needs_human`", self.send()[0])
        self.gh.comment(6, render_run({**row, "outcome": "ready"}, "Ready."))
        restate(
            self.gh,
            5,
            state="ready",
            pending=[],
            change={"id": "6", "version": HEAD},
            attention=None,
        )
        self.assertIn("it starts nothing", self.send(commit="f" * 40)[0])
        self.gh.comment(6, render_run({**row, "round": 4, "status": "running"}, "Running."))
        self.assertIn("its latest round is `running`", self.send()[0])
        self.assertEqual(self.gh.dispatches, [])
        self.gh.round_comment(6, 5, HEAD, "passed", outcome="merge_refused")
        # The refusal that the round records is the item's attention again.
        restate(self.gh, 5, attention=refused["attention"])
        self.assertEqual(self.send(commit=HEAD), ["#6: sent @olivia's approval to #5's queue."])

    def test_an_approval_run_whose_dispatch_fails_only_says_so(self):
        with mock.patch.object(self.gh, "dispatch", side_effect=GitHubError(500, "down")):
            [line] = self.send()
        self.assertIn("Could not send @olivia's approval of #6 to #5's queue", line)
        self.assertEqual(self.gh.merged, [])

    def test_an_approval_of_a_commit_that_is_no_longer_the_head_sends_no_step(self):
        self.gh.pulls[6]["head"]["sha"] = "e" * 40
        self.assertEqual(
            self.send(commit=HEAD),
            [
                f"#6: the approval is of `{HEAD[:7]}`, but its head is now `eeeeeee`; "
                "it merges nothing."
            ],
        )
        self.assertEqual((self.gh.merged, self.gh.dispatches), ([], []))

    def test_an_approval_merges_the_pull_request_on_the_head_that_passed(self):
        self.assertEqual(self.approve(), ["#6: merged."])
        self.assertEqual(self.gh.merged, [(6, HEAD, "squash")])
        self.assertEqual(self.gh.issues[5]["state"], "closed")
        run = self.latest()
        self.assertEqual((run["outcome"], run["status"]), ("merged", "success"))
        self.assertNotIn("attention", run)

    def decided(self, merge_auto=True):
        """A ready round whose review found an item not met that a person decides."""
        cfg = make_config(
            merge={"auto": merge_auto},
            notify=["owner"],
            review={"checklist": [{"text": "Rule 1", "person": True}]},
        )
        review = review_result()
        review["output"]["checklist"] = [
            {"number": 1, "item": "Rule 1", "answer": "not_met", "evidence": "x", "person": True}
        ]
        self.gh.statuses.clear()
        self.reopened(cfg)  # a new round starts after the one whose merge was refused
        self.candidate(review=review, output=IMPLEMENT_OUTPUT)
        self.assertEqual(self.run_report(cfg=cfg)["outcome"], "ready")
        return cfg

    def review_status(self):
        return {s["context"]: s for s in self.gh.commit_statuses(HEAD)}["nexkit/review"]["state"]

    def test_an_approval_accepts_the_items_a_person_decides_with_merge_auto_off(self):
        cfg = self.decided(merge_auto=False)
        self.assertEqual(self.review_status(), "failure")
        other = {**APPROVED, "commit": "f" * 40}
        self.assertIn("it starts nothing", self.approve(cfg, other)[0])
        self.assertEqual(self.review_status(), "failure")
        lines = self.approve(cfg, {**APPROVED, "commit": HEAD})
        self.assertEqual(lines, ["#6: @olivia accepted the checklist items a person decides."])
        self.assertEqual(self.review_status(), "success")
        self.assertEqual(self.gh.merged, [])
        run = self.latest()
        self.assertEqual((run["decided_by"], "decide" in run), ("olivia", False))
        self.assertIn("merge it", run["attention"])

    def test_an_approval_does_nothing_when_the_engine_refuses_to_answer(self):
        refusing = mock.patch("nexkit.program.call", return_value={"error": "refused"})
        for merge_auto in (True, False):
            with self.subTest(merge_auto=merge_auto):
                cfg = self.decided(merge_auto=merge_auto)
                before, merged = self.world(), list(self.gh.merged)
                with refusing:
                    [line] = self.approve(cfg)
                    [sent] = self.send(cfg)
                self.assertIn("NexKit could not decide what the approval does", line)
                self.assertIn("refused", line)
                self.assertIn("NexKit could not decide what the approval does", sent)
                # No merge, no status, no comment edited and no dispatch.
                self.assertEqual((self.world(), self.gh.merged), (before, merged))
                self.assertEqual(self.gh.dispatches, [])
                self.assertEqual(self.review_status(), "failure")

    def test_an_approval_after_a_refused_merge_does_nothing_when_the_engine_refuses(self):
        before = self.world()
        with mock.patch("nexkit.program.call", return_value={"error": "refused"}):
            [line] = self.approve()
            [sent] = self.send()
        self.assertIn("NexKit could not decide what the approval does", line + sent)
        self.assertEqual((self.world(), self.gh.merged, self.gh.dispatches), (before, [], []))

    def test_an_approval_with_merge_auto_off_after_a_refused_merge_starts_nothing(self):
        cfg = make_config(merge={"auto": False}, notify=["owner"])
        self.assertEqual(
            self.send(cfg),
            ["#6: nothing waits for an approval here, so it starts nothing."],
        )
        self.assertEqual(self.approve(cfg), self.send(cfg))
        self.assertEqual((self.gh.merged, self.gh.dispatches), ([], []))

    def uncarried(self, carrying=False):
        """The item as a writer's change of requirements after the review leaves it: ready, with
        attention `accept` and the engine's cause `requirementsUncarried`, which its pending
        notice holds too, and no fix round pending, or with the round that carries it, which
        leaves no cause."""
        change = {"since": "2026-12-17T03:16:08Z", "carrying": True}
        if carrying:
            pending, attention = [engine_run("fix", HEAD)], ACCEPT_ATTENTION
        else:
            attention = {**ACCEPT_ATTENTION, "text": REQUIREMENTS, "cause": CAUSE}
            notice = {"id": "a9.1", "kind": "needPerson", "next": None, **attention}
            pending = [notice]
        return restate(
            self.gh,
            5,
            state="ready",
            pending=pending,
            attention=attention,
            requirementsChanged=change,
        )

    def test_an_approval_while_an_uncarried_change_of_requirements_stands_gets_one_reply(self):
        self.uncarried()
        before = self.world()
        [line] = self.send(commit=HEAD)
        self.assertEqual(
            line,
            "#6: @olivia's approval starts nothing while the change waits for a fix; replied.",
        )
        [reply] = self.gh.comments(6)[len(before[0].get(6, [])) :]
        text = reply["body"]
        self.assertIn("`@olivia` approved `" + HEAD[:7] + "`, and that starts nothing", text)
        self.assertIn("`/nexkit fix <the change>`", text)
        self.assertIn("request changes in a review", text)
        self.assertNotIn(" @olivia", text)
        # Nothing else: no merge, no dispatch, no status, no state.
        self.assertEqual((self.gh.merged, self.gh.dispatches), ([], []))
        after = self.world()
        self.assertEqual(after[1:], before[1:])
        # The run in the item's group takes the approval as nothing too, and replies no second time.
        self.assertEqual(
            self.approve(), ["#6: nothing waits for an approval here, so it starts nothing."]
        )
        self.assertEqual((self.gh.merged, self.gh.dispatches), ([], []))

    def test_an_approval_while_a_fix_round_carries_the_change_of_requirements_gets_no_reply(self):
        self.uncarried(carrying=True)
        before = self.world()
        [line] = self.send(commit=HEAD)
        self.assertEqual(line, "#6: nothing waits for an approval here, so it starts nothing.")
        self.assertEqual((self.world(), self.gh.merged, self.gh.dispatches), (before, [], []))

    def test_an_approval_the_state_already_holds_accepts_no_item_while_a_change_stands(self):
        doc = self.uncarried()
        run = {"decide": ["The change adds no exception to a check"], "head": HEAD}
        held = restate(self.gh, 5, recentEvents=[*doc["recentEvents"], "review-77"])
        args = (self.gh, self.cfg, 5, 6, run, HEAD, "olivia")
        self.assertEqual(host.approved(*args, review=77), "none")
        # With the change carried, the same stored approval accepts the items, as before.
        rest = {k: v for k, v in held.items() if k != "requirementsChanged"}
        restate_all = {**rest, "revision": held["revision"] + 1}
        read = item_state.read(self.gh, 5)
        self.assertTrue(item_state.write(self.gh, 5, restate_all, read))
        self.assertEqual(host.approved(*args, review=77), "accept")

    def test_an_approval_under_a_hold_still_accepts_the_items_with_merge_auto_off(self):
        self.decided(merge_auto=False)
        held = make_config(
            merge={"auto": False},
            autopilot={"enabled": True, "labels": {"on-hold": {"hold": True}}},
            review={"checklist": [{"text": "Rule 1", "person": True}]},
        )
        self.gh.issues[5]["labels"] = [{"name": "on-hold"}]
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        lines = self.approve(held)
        self.assertEqual(lines, ["#6: @olivia accepted the checklist items a person decides."])
        self.assertEqual(self.review_status(), "success")

    def test_an_approval_after_the_head_moved_reviews_the_new_head(self):
        self.gh.pulls[6]["head"]["sha"] = "e" * 40
        self.gh.merge_error = GitHubError(409, "Head branch was modified.")
        self.assertEqual(self.approve(), ["#6: head_moved."])
        self.assertEqual(self.gh.merged, [])
        [review] = [d for d in self.gh.dispatches if d["inputs"]["command"] == "review"]
        self.assertEqual(review["inputs"]["number"], "6")

    def test_an_approval_of_a_pull_request_a_person_merged_first_changes_nothing(self):
        # The owner approved and merged in the same minute; the merge closed the issue.
        ready = item_state.read(self.gh, 5)[1]
        self.gh.pulls[6].update(state="closed", merged=True, merged_by={"login": "olivia"})
        self.gh.issues[5].update(state="closed", state_reason="completed")
        before = list(self.gh.comments(6))
        self.assertEqual(
            self.approve(approval=self.later(1)), ["#6: pull_closed; its round stays as it was."]
        )
        self.assertEqual((self.gh.merged, self.gh.dispatches), ([], []))
        # No mention, and the round's comment stays as it was.
        self.assertEqual(self.gh.comments(6), before)
        self.assertEqual(self.latest()["outcome"], "merge_refused")
        # A pull request a person closed without merging is left alone too.
        self.gh.pulls[6].update(merged=False, merged_by=None)
        self.gh.issues[5]["state"] = "open"
        # The item's state is as it was before the first approval, which a person's merge
        # outran, and a review of its own approves again.
        restate(self.gh, 5, **ready)
        self.assertEqual(
            self.approve(approval=self.later(2)), ["#6: pull_closed; its round stays as it was."]
        )
        self.assertEqual(self.gh.comments(6), before)

    def test_a_merge_a_person_or_a_sweep_made_while_nexkit_tried_mentions_nobody(self):
        merge = self.gh.merge
        ready = item_state.read(self.gh, 5)[1]
        for review, login in enumerate(("olivia", "nexkit-acme[bot]"), 1):
            with self.subTest(by=login):
                self.gh.reopen(6, 5)
                restate(self.gh, 5, **ready)
                before = list(self.gh.comments(6))

                def first(number, sha, method="squash", login=login):
                    # The other merge lands just before NexKit's, which GitHub refuses.
                    merge(number, sha, method)
                    self.gh.pulls[number]["merged_by"] = {"login": login}
                    raise GitHubError(405, "Pull Request is not mergeable")

                with mock.patch.object(self.gh, "merge", side_effect=first):
                    self.assertEqual(
                        self.approve(approval=self.later(review)),
                        ["#6: pull_closed; its round stays as it was."],
                    )
                self.assertEqual(self.gh.comments(6), before)

    def test_a_pull_request_reopened_after_its_round_found_it_closed_waits_for_a_person(self):
        self.gh.round_comment(6, 2, HEAD, "passed", outcome="pull_closed")
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        reason = autopilot.person(*autopilot.REOPENED)
        cfg = make_config(merge={"auto": True}, autopilot={"enabled": True})
        data = collect(self.gh, cfg, workers=1)
        self.assertEqual(data["pull_requests"][0]["state"], "ready")
        # Status words the pull request's stored reason, and autopilot's wait names the reopening.
        stored = item_state.read(self.gh, 5)[1]
        words = host.attention_words(stored["attention"], stored, pull=6, base="main")
        self.assertIn({"number": 6, "kind": "pull_request", "reason": words}, data["needs_person"])
        self.assertIn({"number": 5, "kind": "issue", "reason": reason}, data["needs_person"])
        [step] = [s for s in autopilot.preview(self.gh, cfg)[1] if s["number"] == 5]
        self.assertEqual((step["state"], step["reason"], step["person"]), ("waits", reason, True))
        # The item still waits for its merge, so an approval merges it.
        self.assertEqual(self.approve(), ["#6: merged."])
        self.assertEqual(self.gh.merged, [(6, HEAD, "squash")])

    def test_an_approval_merges_nothing_for_a_closed_issue_or_an_untrusted_edit(self):
        ready = item_state.read(self.gh, 5)[1]
        self.gh.issues[5]["state"] = "closed"
        mentions = len(self.gh.comments_matching(6, "@owner"))
        self.assertEqual(self.approve(), ["#6: merge_issue_closed."])
        # The pull request is still open, so a person decides it.
        mention = self.gh.comments_matching(6, "@owner")[mentions:]
        self.assertEqual(len(mention), 1)
        self.assertIn("merge the pull request or close it", mention[0]["body"])
        self.gh.issues[5]["state"] = "open"
        self.gh.round_comment(6, 2, HEAD, "passed", outcome="merge_refused")
        self.gh.human_comment(5, "/nexkit trust")
        self.gh.edits[5] = [("bob", "2026-02-01T00:00:00Z")]
        restate(self.gh, 5, **ready)
        self.assertEqual(
            self.approve(approval=self.later(2)), [f"#6: {autopilot.UNTRUSTED_MERGE}."]
        )
        self.assertEqual(self.gh.merged, [])

    def test_an_approval_starts_nothing_after_another_outcome_or_on_hold(self):
        self.gh.round_comment(6, 2, HEAD, "failed", outcome="needs_human")
        self.assertEqual(
            self.approve(),
            ["#6: its latest round is `needs_human`, so the approval starts nothing."],
        )
        self.gh.round_comment(6, 3, HEAD, "passed", outcome="merge_refused")
        self.gh.issues[5]["labels"] = [{"name": "on-hold"}]
        held = make_config(
            merge={"auto": True}, autopilot={"enabled": True, "labels": {"on-hold": {"hold": True}}}
        )
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.assertEqual(
            self.approve(held), ["#6: #5 is on hold (`on-hold`), so NexKit does not merge it."]
        )
        self.assertEqual(self.gh.merged, [])

    def test_an_approval_confirms_criteria_the_review_could_not_verify(self):
        row = {"round": 2, "trigger": "fix", "url": "u", "status": "success", "head": HEAD}
        self.gh.comment(6, render_run({**row, "outcome": "ready"}, "Ready."))
        self.assertEqual(self.approve(), ["#6: merged."])

    def test_a_refusal_for_another_reason_stays_and_says_why(self):
        self.gh.merge_error = GitHubError(
            405, '{"message": "Commits must have verified signatures."}'
        )
        self.gh.rules = [{"type": "required_signatures"}]
        self.gh.review_states[6] = {"decision": "APPROVED"}
        self.assertEqual(self.approve(), ["#6: merge_refused."])
        self.assertIn("requires signed commits", self.latest()["attention"])
        mentions = [c["body"] for c in self.gh.comments(6) if c["body"].startswith("@owner")]
        self.assertIn("requires signed commits", mentions[-1])
        self.assertIn("@olivia approved the pull request.", self.gh.run_comments(6)[-1]["body"])


class CleanMergeSweepTests(RoundCase):
    """Each sweep merges a refused pull request that GitHub now reports as `clean`."""

    def setUp(self):
        super().setUp()
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        self.cfg = make_config(merge={"auto": True}, autopilot={"enabled": True})
        self.candidate()
        self.gh.merge_error = GitHubError(405, "At least 1 approving review is required.")
        self.assertEqual(self.run_report(cfg=self.cfg)["outcome"], "merge_refused")

    def sweep(self):
        return play_sweep(self.gh, self.cfg)

    def test_a_refused_merge_merges_once_github_reports_it_clean(self):
        self.gh.pulls[6]["mergeable_state"] = "blocked"
        self.sweep()
        self.assertEqual(self.gh.merged, [])
        self.gh.pulls[6]["mergeable_state"] = "clean"
        self.gh.merge_error = None
        self.sweep()
        self.assertEqual(self.gh.merged, [(6, HEAD, "squash")])
        self.assertEqual(self.gh.issues[5]["state"], "closed")

    def test_a_clean_head_that_github_still_refuses_is_tried_once(self):
        self.gh.pulls[6]["mergeable_state"] = "clean"
        self.sweep()
        self.assertEqual(self.gh.run_comments(6)[-1]["run"]["refused_clean"], HEAD)
        tried = len(self.gh.comments(6))
        self.sweep()
        self.assertEqual(len(self.gh.comments(6)), tried)
        # A new head or a person's approval still tries it.
        self.assertEqual(
            maintain(self.gh, APPROVED, self.cfg, workflow="nexkit.yml", ref="main"),
            ["#6: merge_refused."],
        )

    def test_a_head_that_moved_is_not_merged(self):
        self.gh.pulls[6]["mergeable_state"] = "clean"
        self.gh.pulls[6]["head"]["sha"] = "e" * 40
        self.gh.merge_error = None
        self.sweep()
        self.assertEqual(self.gh.merged, [])


class CleanRefusalStoreTests(RoundCase):
    """A merge that GitHub refuses while it calls the pull request mergeable (`clean`, `unstable`
    or `has_hooks`) is stored as refused while acceptable, so that the engine does not try that
    head again."""

    def refused_while(self, mergeable_state):
        self.cfg = make_config(merge={"auto": True})
        self.candidate()
        self.gh.merge_error = GitHubError(405, "At least 1 approving review is required.")
        self.gh.pulls[6]["mergeable_state"] = mergeable_state
        outcome = self.run_report(cfg=self.cfg)
        self.assertEqual(outcome["outcome"], "merge_refused")
        return item_state.read(self.gh, 5)[1]

    def test_a_merge_refused_while_clean_keeps_that_head_as_refused(self):
        stored = self.refused_while("clean")
        self.assertEqual(stored["refusedAcceptable"], HEAD)
        # The sweep's look at the same head does not accept it again.
        self.assertEqual(host.refusal_cleared(self.gh, self.cfg, 5, 6, HEAD, True), "waits")

    def test_a_merge_refused_while_unstable_keeps_that_head_as_refused(self):
        stored = self.refused_while("unstable")
        self.assertEqual(stored["refusedAcceptable"], HEAD)
        self.assertEqual(host.refusal_cleared(self.gh, self.cfg, 5, 6, HEAD, True), "waits")

    def test_a_merge_refused_while_has_hooks_keeps_that_head_as_refused(self):
        stored = self.refused_while("has_hooks")
        self.assertEqual(stored["refusedAcceptable"], HEAD)
        self.assertEqual(host.refusal_cleared(self.gh, self.cfg, 5, 6, HEAD, True), "waits")

    def test_a_merge_refused_while_blocked_is_tried_again_once_it_is_clean(self):
        stored = self.refused_while("blocked")
        self.assertNotIn("refusedAcceptable", stored)
        self.assertEqual(host.refusal_cleared(self.gh, self.cfg, 5, 6, HEAD, True), "merge")


class ReviewFixTests(RoundCase):
    """What an independent review found."""

    def test_a_protected_path_from_an_agent_mentions_nobody_and_fakes_no_state(self):
        from nexkit.state import STATE_PREFIX, read_state

        path = ".github/x` @victim `y <!-- nexkit:state e30= -->"
        reason = autopilot.protected_reason([path])
        self.assertNotIn("<!--", reason)
        text = autopilot.mention_text(make_config(notify=["owner"]), reason)
        self.assertNotIn(STATE_PREFIX, text)
        outside = "".join(text.removeprefix("@owner").split("`")[::2])
        self.assertNotIn("@", outside)
        self.gh.comment(6, text)
        self.assertEqual(read_state(self.gh.comments(6)), (None, None))

    def test_a_mention_names_logins_in_code_spans(self):
        reason = autopilot.person("do it", "opened by @bob, after @acme/team and @ci[bot]")
        text = autopilot.mention_text(make_config(notify=["owner"]), reason)
        self.assertEqual(
            text,
            "@owner a person is needed: do it. Opened by `@bob`, after `@acme/team` and "
            "`@ci[bot]`.",
        )

    def test_quoted_text_is_shown_whole(self):
        text = "x" * 500
        quoted = autopilot.quoted(text)
        self.assertIn(text, quoted)
        self.assertNotIn("…", quoted)
        self.assertEqual(autopilot.quoted("a `b` <c>"), "``a `b` <c>``")

    def test_an_approval_of_another_commit_confirms_nothing(self):
        self.candidate()
        row = {"round": 1, "trigger": "fix", "url": "u", "status": "success", "head": HEAD}
        self.gh.comment(6, render_run({**row, "outcome": "ready"}, "Ready."))
        cfg = make_config(merge={"auto": True})
        # The ready round that the comment records, with its accept for a person to decide.
        round_stored(self.gh, cfg, 5, 6, HEAD, state="ready", attention=ACCEPT_ATTENTION)
        approval = {**APPROVED, "commit": "b" * 40}
        lines = maintain(self.gh, approval, cfg, workflow="nexkit.yml", ref="main")
        self.assertIn("the approval is of `bbbbbbb`", lines[0])
        self.assertEqual(self.gh.merged, [])
        lines = maintain(self.gh, {**APPROVED, "commit": HEAD}, cfg, workflow="w", ref="main")
        self.assertEqual(lines, ["#6: merged."])

    def test_a_conflict_without_auto_resolve_says_to_comment_fix(self):
        self.candidate(output=IMPLEMENT_OUTPUT)
        self.gh.pulls[6]["mergeable_state"] = "dirty"
        self.gh.merge_error = GitHubError(405, "Pull Request is not mergeable")
        outcome = self.run_report(cfg=make_config(merge={"auto": True}))
        self.assertTrue(outcome["attention"].startswith("comment `/nexkit fix` on the pull"))
        self.reopened(make_config(merge={"auto": True}))  # the next round that ends
        self.gh.pulls[6]["mergeable_state"] = "behind"
        outcome = self.run_report(cfg=make_config(merge={"auto": True}))
        self.assertTrue(outcome["attention"].startswith("merge `main` into the pull request"))

    def test_a_refusal_while_github_calls_it_mergeable_is_not_swept_again(self):
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        cfg = make_config(merge={"auto": True}, autopilot={"enabled": True})
        self.candidate()
        self.gh.pulls[6]["mergeable_state"] = "clean"
        self.gh.repo_settings["allow_squash_merge"] = False
        self.gh.merge_error = GitHubError(405, "Squash merges are not allowed on this repository.")
        self.assertEqual(self.run_report(cfg=cfg)["outcome"], "merge_refused")
        self.assertEqual(self.gh.run_comments(6)[-1]["run"]["refused_clean"], HEAD)
        before = len(self.gh.comments(6))
        play_sweep(self.gh, cfg)
        self.assertEqual(len(self.gh.comments(6)), before)

    def test_a_refusal_while_unstable_is_not_swept_again(self):
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        cfg = make_config(merge={"auto": True}, autopilot={"enabled": True})
        self.candidate()
        self.gh.pulls[6]["mergeable_state"] = "unstable"
        self.gh.merge_error = GitHubError(405, "At least 1 approving review is required.")
        self.assertEqual(self.run_report(cfg=cfg)["outcome"], "merge_refused")
        self.assertEqual(self.gh.run_comments(6)[-1]["run"]["refused_clean"], HEAD)
        before = len(self.gh.comments(6))
        play_sweep(self.gh, cfg)
        self.assertEqual(len(self.gh.comments(6)), before)
        self.assertEqual(self.gh.merged, [])

    def test_a_pull_request_github_would_merge_with_a_check_it_does_not_require_is_swept(self):
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        cfg = make_config(merge={"auto": True}, autopilot={"enabled": True})
        self.candidate()
        self.gh.merge_error = GitHubError(405, "At least 1 approving review is required.")
        self.run_report(cfg=cfg)
        self.gh.pulls[6]["mergeable_state"] = "unstable"
        self.gh.merge_error = None
        play_sweep(self.gh, cfg)
        self.assertEqual(self.gh.merged, [(6, HEAD, "squash")])


class RulesetTests(unittest.TestCase):
    def test_rules_of_one_type_from_several_rulesets_are_joined(self):
        gh = FakeGitHub()
        gh.add_pull(6, 5)
        gh.rules = [
            {
                "type": "pull_request",
                "parameters": {
                    "require_code_owner_review": True,
                    "required_approving_review_count": 1,
                    "allowed_merge_methods": ["merge", "squash"],
                },
            },
            {
                "type": "pull_request",
                "parameters": {
                    "require_code_owner_review": False,
                    "required_approving_review_count": 2,
                    "allowed_merge_methods": ["squash", "rebase"],
                },
            },
        ]
        rules = refusal._rules(gh, "main")
        self.assertEqual(
            rules["pull_request"],
            {
                "require_code_owner_review": True,
                "required_approving_review_count": 2,
                "allowed_merge_methods": ["squash"],
            },
        )

    def test_classic_protection_names_its_count_in_githubs_words(self):
        gh = FakeGitHub()
        gh.add_pull(6, 5)
        refused = GitHubError(
            405, "At least 2 approving reviews are required by reviewers with write access."
        )
        _, why = explain(gh, TARGET, refused)
        self.assertTrue(why.startswith("GitHub requires 2 approving reviews (0 given)"), why)


class UnreadHoldTests(RoundCase):
    def test_a_round_that_cannot_read_the_hold_merges_nothing(self):
        self.gh.add_milestone(1)
        self.gh.issues[5]["milestone"] = {"number": 1}
        cfg = make_config(
            merge={"auto": True},
            autopilot={"enabled": True, "labels": {"on-hold": {"hold": True}}},
        )
        self.candidate()
        with mock.patch.object(autopilot, "held", side_effect=GitHubError(502, "down")):
            outcome = self.run_report(cfg=cfg)
        self.assertEqual(outcome["outcome"], "held")
        self.assertEqual(self.gh.merged, [])
        self.assertIn("could not read whether a label holds #5", outcome["summary"])
        # The next sweep reads that no label holds it, and merges.
        play_sweep(self.gh, cfg)
        self.assertEqual(self.gh.merged, [(6, HEAD, "squash")])


if __name__ == "__main__":
    unittest.main()
