import hashlib
import io
import json
import unittest
from datetime import UTC, datetime
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import urlsplit

from nexkit import autopilot, state
from nexkit.github import LOG_CUT, GitHub, GitHubError, Usage, counting, request_kind
from tests.support import make_config


def editors(nodes, more=False, events=()):
    """`issue_editors` with GitHub answering `nodes` and the issue's `events`."""
    gh = GitHub(repository="acme/app", token="t")
    edits = {"nodes": nodes, "pageInfo": {"hasNextPage": more}}
    data = {"repository": {"issue": {"userContentEdits": edits}}}
    with (
        mock.patch.object(gh, "graphql", return_value=data) as query,
        mock.patch.object(gh, "paginate", return_value=list(events)),
    ):
        found = gh.issue_editors(5)
    query.assert_called_once()
    return found


class IssueEditorsTests(unittest.TestCase):
    def test_a_bot_is_named_as_rest_names_it(self):
        nodes = [
            {"editor": {"__typename": "Bot", "login": "github-actions"}},
            {"editor": {"__typename": "User", "login": "alice"}},
        ]
        self.assertEqual(editors(nodes), ["alice", "github-actions[bot]"])

    def test_someone_github_cannot_name_counts(self):
        self.assertEqual(editors([{"editor": None}]), [""])
        self.assertEqual(editors([], more=True), [""])

    def test_a_new_title_counts_as_an_edit(self):
        events = [
            {"event": "renamed", "actor": {"login": "bob"}},
            {"event": "labeled", "actor": {"login": "carol"}},
        ]
        self.assertEqual(editors([], events=events), ["bob"])


class IssueEditsTests(unittest.TestCase):
    def edits(self, nodes, more=False, events=()):
        gh = GitHub(repository="acme/app", token="t")
        data = {
            "repository": {
                "issue": {"userContentEdits": {"nodes": nodes, "pageInfo": {"hasNextPage": more}}}
            }
        }
        with (
            mock.patch.object(gh, "graphql", return_value=data),
            mock.patch.object(gh, "paginate", return_value=list(events)),
        ):
            return gh.issue_edits(5)

    def test_each_edit_has_its_time(self):
        nodes = [
            {"editedAt": "2026-01-02T00:00:00Z", "editor": {"__typename": "User", "login": "bob"}},
            {"editedAt": "2026-01-01T00:00:00Z", "editor": {"__typename": "Bot", "login": "ci"}},
        ]
        self.assertEqual(
            self.edits(nodes),
            [("bob", "2026-01-02T00:00:00Z"), ("ci[bot]", "2026-01-01T00:00:00Z")],
        )

    def test_a_new_title_has_its_time(self):
        events = [
            {"event": "renamed", "actor": {"login": "bob"}, "created_at": "2026-01-03T00:00:00Z"},
            {"event": "labeled", "actor": {"login": "carol"}, "created_at": "2026-01-04T00:00:00Z"},
        ]
        self.assertEqual(self.edits([], events=events), [("bob", "2026-01-03T00:00:00Z")])

    def test_edits_past_what_github_lists_have_no_time(self):
        self.assertEqual(self.edits([], more=True), [("", None)])


class IssueCloserTests(unittest.TestCase):
    def closer(self, nodes):
        gh = GitHub(repository="acme/app", token="t")
        data = {"repository": {"issue": {"timelineItems": {"nodes": nodes}}}}
        with mock.patch.object(gh, "graphql", return_value=data):
            return gh.issue_closer(5)

    def test_a_commit_that_closed_the_issue_is_its_closer(self):
        node = {"closer": {"__typename": "Commit", "oid": "a" * 40}}
        self.assertEqual(self.closer([node]), "a" * 40)

    def test_a_pull_request_that_closed_the_issue_gives_its_merge_commit(self):
        merged = {"closer": {"__typename": "PullRequest", "mergeCommit": {"oid": "b" * 40}}}
        unmerged = {"closer": {"__typename": "PullRequest", "mergeCommit": None}}
        self.assertEqual(self.closer([merged]), "b" * 40)
        self.assertIsNone(self.closer([unmerged]))

    def test_an_issue_closed_by_a_person_has_no_closer(self):
        self.assertIsNone(self.closer([{"closer": None}]))
        self.assertIsNone(self.closer([]))


class CommentEditorsTests(unittest.TestCase):
    def setUp(self):
        self.gh = GitHub(repository="acme/app", token="t")

    def comment(self, number, node_id, user="Bot", edited=True):
        login = "nexkit-acme[bot]" if user == "Bot" else "alice"
        return {
            "id": number,
            "node_id": node_id,
            "user": {"login": login, "type": user},
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-02T00:00:00Z" if edited else "2026-01-01T00:00:00Z",
        }

    def edits(self, *editors, more=None):
        nodes = [{"editor": e} for e in editors]
        info = {"hasNextPage": bool(more), "endCursor": more}
        return {"userContentEdits": {"nodes": nodes, "pageInfo": info}}

    def revisions(self, *revisions, more=None, cursor=...):
        """Edit nodes as GraphQL lists them, newest first, from (editor, diff, editedAt)
        given oldest first."""
        nodes = [
            {"editor": editor, "diff": diff, "editedAt": at}
            for editor, diff, at in reversed(revisions)
        ]
        info = {"hasNextPage": bool(more), "endCursor": more if cursor is ... else cursor}
        return {"userContentEdits": {"nodes": nodes, "pageInfo": info}}

    def read(self, comments, answers):
        with (
            mock.patch.object(self.gh, "paginate", return_value=comments),
            mock.patch.object(self.gh, "graphql", side_effect=answers) as query,
        ):
            return self.gh.comments(5), query

    def test_an_edited_comment_of_a_bot_has_everyone_who_changed_it(self):
        user = {"__typename": "User", "login": "mallory"}
        app = {"__typename": "Bot", "login": "nexkit-acme"}
        comments = [self.comment(1, "IC_1"), self.comment(2, "IC_2")]
        answers = [
            {"nodes": [self.edits(app, user, more="c1"), self.edits(app, None)]},
            {"nodes": [self.edits(user, app)]},
            # Their revisions are read for the two that someone other than the App edited, and
            # nodes without texts leave everyone who edited a comment counting.
            {"nodes": [self.edits(app, user)]},
            {"nodes": [self.edits(app, None)]},
        ]
        found, query = self.read(comments, answers)
        self.assertEqual(found[0]["editors"], ["mallory", "nexkit-acme[bot]"])
        # A deleted account is someone GitHub cannot name.
        self.assertEqual(found[1]["editors"], ["", "nexkit-acme[bot]"])
        self.assertEqual(query.call_args_list[0].args[1], {"ids": ["IC_1", "IC_2"]})
        self.assertEqual(query.call_args_list[1].args[1], {"ids": ["IC_1"], "after": "c1"})
        self.assertEqual(query.call_args_list[2].args[1], {"ids": ["IC_1"], "after": None})
        self.assertEqual(query.call_args_list[3].args[1], {"ids": ["IC_2"], "after": None})

    def test_a_comment_that_was_never_edited_causes_no_request(self):
        comments = [
            self.comment(1, "IC_1", edited=False),
            self.comment(2, "IC_2", user="User"),
            {**self.comment(3, None), "node_id": None},
        ]
        found, query = self.read(comments, [])
        query.assert_not_called()
        self.assertTrue(all("editors" not in c for c in found))

    def test_a_comment_that_github_gives_no_edits_for_is_one_nobody_vouches_for(self):
        found, _ = self.read([self.comment(1, "IC_1")], [{"nodes": [None]}, {"nodes": [None]}])
        self.assertEqual(found[0]["editors"], [""])

    def test_comments_are_asked_in_batches_of_a_hundred(self):
        comments = [self.comment(n, f"IC_{n}") for n in range(101)]
        answers = [
            {"nodes": [self.edits() for _ in range(100)]},
            {"nodes": [self.edits({"__typename": "User", "login": "bob"})]},
            {"nodes": [self.edits({"__typename": "User", "login": "bob"})]},
        ]
        found, query = self.read(comments, answers)
        self.assertEqual(query.call_count, 3)
        self.assertEqual(found[0]["editors"], [])
        self.assertEqual(found[100]["editors"], ["bob"])

    def test_the_recent_comments_of_all_issues_have_their_editors_too(self):
        user = {"__typename": "User", "login": "mallory"}
        with (
            mock.patch.object(self.gh, "paginate", return_value=[self.comment(1, "IC_1")]),
            mock.patch.object(self.gh, "graphql", return_value={"nodes": [self.edits(user)]}),
        ):
            [found] = self.gh.recent_comments("2026-01-01T00:00:00Z")
        self.assertEqual(found["editors"], ["mallory"])

    def test_one_comment_has_its_editors_too(self):
        app = {"__typename": "Bot", "login": "nexkit-acme"}
        with (
            mock.patch.object(self.gh, "request", return_value=self.comment(1, "IC_1")),
            mock.patch.object(self.gh, "graphql", return_value={"nodes": [self.edits(app)]}),
        ):
            self.assertEqual(self.gh.issue_comment(1)["editors"], ["nexkit-acme[bot]"])

    # What a person's revision of an App comment changes, read from the texts of its edit history.
    APP = {"__typename": "Bot", "login": "nexkit-acme"}
    OLIVIA = {"__typename": "User", "login": "olivia"}
    PLAN = "## Plan\n\n- [ ] one\n- [ ] two\n\n<!-- nexkit:plan -->"

    def edited(self, *revisions, later=(), more=None):
        """The editors that `comments` finds for a comment with `revisions` (editor, text),
        oldest first, one second apart. `later` is a second page of revisions."""
        marked = [(e, t, f"2026-01-01T00:00:{n:02d}Z") for n, (e, t) in enumerate(revisions)]
        first = self.revisions(*(marked[len(later) :] if later else marked), more=more)
        answers = [
            {"nodes": [self.edits(*(e for e, _ in revisions))]},
            {"nodes": [first]},
        ]
        if later:
            answers.append({"nodes": [self.revisions(*marked[: len(later)])]})
        found, query = self.read([self.comment(1, "IC_1")], answers)
        return found[0], query

    def test_a_tick_of_a_person_leaves_the_comment_the_record_of_the_app(self):
        ticked = self.PLAN.replace("- [ ] one", "- [x] one")
        found, query = self.edited((self.APP, self.PLAN), (self.OLIVIA, ticked))
        self.assertEqual(found["editors"], ["nexkit-acme[bot]"])
        self.assertTrue(state.bot_record(found))
        self.assertEqual(query.call_args_list[1].args[1], {"ids": ["IC_1"], "after": None})

    def test_a_tick_and_a_later_untick_leave_the_comment_the_record_of_the_app(self):
        ticked = self.PLAN.replace("- [ ] one", "- [x] one")
        found, _ = self.edited(
            (self.APP, self.PLAN), (self.OLIVIA, ticked), (self.OLIVIA, self.PLAN)
        )
        self.assertEqual(found["editors"], ["nexkit-acme[bot]"])
        self.assertTrue(state.bot_record(found))

    def test_a_tick_on_a_later_page_of_revisions_counts_too(self):
        ticked = self.PLAN.replace("- [ ] one", "- [x] one")
        found, query = self.edited(
            (self.APP, self.PLAN), (self.OLIVIA, ticked), later=[1], more="r1"
        )
        self.assertEqual(found["editors"], ["nexkit-acme[bot]"])
        self.assertTrue(state.bot_record(found))
        self.assertEqual(query.call_args_list[-1].args[1], {"ids": ["IC_1"], "after": "r1"})

    def test_a_change_of_line_endings_alone_leaves_the_comment_the_record_of_the_app(self):
        found, _ = self.edited(
            (self.APP, self.PLAN), (self.OLIVIA, self.PLAN.replace("\n", "\r\n"))
        )
        self.assertTrue(state.bot_record(found))

    def test_a_revision_that_changes_more_than_a_box_voids_the_comment(self):
        ticked = self.PLAN.replace("- [ ] one", "- [x] one")
        for name, text in {
            "marker": ticked.replace("<!-- nexkit:plan -->", "<!-- nexkit:plan x -->"),
            "text": ticked.replace("two", "three"),
            "a box inside a line": ticked.replace("two", "two [x]"),
        }.items():
            with self.subTest(name):
                found, _ = self.edited((self.APP, self.PLAN), (self.OLIVIA, text))
                self.assertEqual(found["editors"], ["nexkit-acme[bot]", "olivia"])
                self.assertFalse(state.bot_record(found))

    def test_a_revision_without_text_voids_the_comment(self):
        ticked = self.PLAN.replace("- [ ] one", "- [x] one")
        for revisions in (
            [(self.APP, self.PLAN), (self.OLIVIA, None)],
            # The one after a revision without text counts too.
            [(self.APP, None), (self.OLIVIA, ticked)],
        ):
            found, _ = self.edited(*revisions)
            self.assertIn("olivia", found["editors"])
            self.assertFalse(state.bot_record(found))

    def test_a_person_s_edit_that_follows_a_tick_is_compared_with_the_tick(self):
        ticked = self.PLAN.replace("- [ ] one", "- [x] one")
        found, _ = self.edited(
            (self.APP, self.PLAN), (self.OLIVIA, ticked), (self.APP, ticked.replace("two", "2"))
        )
        # The App's own edit is no one else's change.
        self.assertTrue(state.bot_record(found))

    def test_an_incomplete_history_leaves_everyone_who_edited_the_comment_counting(self):
        for answer in (
            {"nodes": [None]},
            {"nodes": [self.revisions(more="r1")]},
            {"nodes": [{"userContentEdits": {"nodes": [None], "pageInfo": {}}}]},
            # A next page without a cursor to read it by.
            {"nodes": [self.revisions((self.APP, self.PLAN, "t"), more=True, cursor=None)]},
        ):
            found, _ = self.read(
                [self.comment(1, "IC_1")],
                [{"nodes": [self.edits(self.APP, self.OLIVIA)]}, answer],
            )
            self.assertEqual(found[0]["editors"], ["nexkit-acme[bot]", "olivia"])

    def test_a_comment_that_only_the_app_edited_has_its_revisions_unread(self):
        found, query = self.read(
            [self.comment(1, "IC_1")], [{"nodes": [self.edits(self.APP, self.APP)]}]
        )
        self.assertEqual(found[0]["editors"], ["nexkit-acme[bot]"])
        query.assert_called_once()


class CommentRevisionsTests(unittest.TestCase):
    """`comment_revisions` gives a comment's edit history with the time of each revision."""

    comment = CommentEditorsTests.comment
    revisions = CommentEditorsTests.revisions

    BOT = {"__typename": "Bot", "login": "nexkit-acme"}
    USER = {"__typename": "User", "login": "olivia"}

    def setUp(self):
        self.gh = GitHub(repository="acme/app", token="t")

    def revised(self, answers, comment=None):
        with mock.patch.object(self.gh, "graphql", side_effect=answers) as query:
            return self.gh.comment_revisions(comment or self.comment(1, "IC_1")), query

    def test_the_revisions_come_oldest_first_with_bot_suffix_and_time(self):
        found, query = self.revised(
            [
                {
                    "nodes": [
                        self.revisions(
                            (self.BOT, "a", "2026-01-01T00:00:00Z"),
                            (self.USER, "b", "2026-01-02T00:00:00Z"),
                        )
                    ]
                }
            ]
        )
        self.assertEqual(
            found,
            [
                ("nexkit-acme[bot]", "a", "2026-01-01T00:00:00Z"),
                ("olivia", "b", "2026-01-02T00:00:00Z"),
            ],
        )
        query.assert_called_once()

    def test_revisions_on_a_later_page_come_in_order_too(self):
        found, query = self.revised(
            [
                {"nodes": [self.revisions((self.USER, "b", "2026-01-02T00:00:00Z"), more="r1")]},
                {"nodes": [self.revisions((self.BOT, "a", "2026-01-01T00:00:00Z"))]},
            ]
        )
        self.assertEqual([text for _, text, _ in found], ["a", "b"])
        self.assertEqual(query.call_args_list[-1].args[1], {"ids": ["IC_1"], "after": "r1"})

    def test_an_incomplete_history_gives_none(self):
        for answer in (
            {"nodes": [None]},
            {"nodes": [self.revisions(more="r1")]},
            {"nodes": [{"userContentEdits": {"nodes": [None], "pageInfo": {}}}]},
            {"nodes": [self.revisions((self.BOT, "a", "t"), more=True, cursor=None)]},
        ):
            found, _ = self.revised([answer])
            self.assertIsNone(found)

    def test_a_comment_that_was_never_edited_has_one_revision_and_costs_no_call(self):
        comment = self.comment(1, "IC_1", edited=False)
        comment["body"] = "text"
        found, query = self.revised([], comment)
        self.assertEqual(found, [("nexkit-acme[bot]", "text", "2026-01-01T00:00:00Z")])
        query.assert_not_called()


class IssueRevisionsTests(unittest.TestCase):
    """`issue_revisions` gives an issue's edit history as `comment_revisions` gives a comment's."""

    BOT = {"__typename": "Bot", "login": "nexkit-acme"}
    USER = {"__typename": "User", "login": "olivia"}

    def setUp(self):
        self.gh = GitHub(repository="acme/app", token="t")

    def page(self, *edits, more=None):
        nodes = [{"editedAt": at, "diff": text, "editor": who} for who, text, at in edits]
        info = {"hasNextPage": bool(more), "endCursor": more}
        return {"repository": {"issue": {"userContentEdits": {"nodes": nodes, "pageInfo": info}}}}

    def revised(self, answers):
        with mock.patch.object(self.gh, "graphql", side_effect=answers) as query:
            return self.gh.issue_revisions(5), query

    def test_the_revisions_come_oldest_first_with_bot_suffix_and_time(self):
        found, query = self.revised(
            [
                self.page(
                    (self.USER, "b", "2026-01-02T00:00:00Z"),
                    (self.BOT, "a", "2026-01-01T00:00:00Z"),
                )
            ]
        )
        self.assertEqual(
            found,
            [
                ("nexkit-acme[bot]", "a", "2026-01-01T00:00:00Z"),
                ("olivia", "b", "2026-01-02T00:00:00Z"),
            ],
        )
        query.assert_called_once()
        self.assertEqual(
            query.call_args.args[1], {"owner": "acme", "name": "app", "number": 5, "after": None}
        )

    def test_revisions_on_a_later_page_come_in_order_too(self):
        found, query = self.revised(
            [
                self.page((self.USER, "b", "2026-01-02T00:00:00Z"), more="r1"),
                self.page((self.USER, "a", "2026-01-01T00:00:00Z")),
            ]
        )
        self.assertEqual([text for _, text, _ in found], ["a", "b"])
        self.assertEqual(query.call_args_list[-1].args[1]["after"], "r1")

    def test_an_issue_that_was_never_edited_has_none(self):
        found, _ = self.revised([{"repository": {"issue": {"userContentEdits": None}}}])
        self.assertEqual(found, [])

    def test_a_page_that_is_missing_ends_the_history_with_an_unknown_revision(self):
        answer = self.page((self.USER, "a", "2026-01-01T00:00:00Z"))
        answer["repository"]["issue"]["userContentEdits"]["nodes"].append(None)
        found, _ = self.revised([answer])
        self.assertEqual(found[-1], ("", None, None))
        self.assertEqual(len(found), 2)


class BranchTests(unittest.TestCase):
    def setUp(self):
        self.gh = GitHub(repository="acme/app", token="t")

    def test_a_branch_that_is_gone_already_is_no_failure(self):
        for error in (GitHubError(404, "Not Found"), GitHubError(422, "Reference does not exist")):
            with mock.patch.object(self.gh, "request", side_effect=error):
                self.gh.delete_branch("nexkit/issue-5")

    def test_a_branch_that_a_rule_keeps_is_a_failure(self):
        error = GitHubError(422, "Repository rule violations found")
        with mock.patch.object(self.gh, "request", side_effect=error):
            with self.assertRaises(GitHubError):
                self.gh.delete_branch("nexkit/issue-5")

    def test_it_lists_branches_by_prefix_with_their_heads(self):
        refs = [{"ref": "refs/heads/nexkit/issue-5", "object": {"sha": "a" * 40}}]
        with mock.patch.object(self.gh, "paginate", return_value=refs) as paginate:
            found = self.gh.branches_like("nexkit/issue-")
        self.assertEqual(found, [("nexkit/issue-5", "a" * 40)])
        self.assertIn("/git/matching-refs/heads/nexkit/issue-", paginate.call_args.args[0])

    def test_it_lists_the_pull_requests_of_a_branch_in_any_state(self):
        with mock.patch.object(self.gh, "paginate", return_value=[]) as paginate:
            self.gh.head_pulls("nexkit/issue-5")
        self.assertEqual(
            paginate.call_args.args[1], {"state": "all", "head": "acme:nexkit/issue-5"}
        )


class RefusalReadsTests(unittest.TestCase):
    def setUp(self):
        self.gh = GitHub(repository="acme/app", token="t")

    def test_review_state_counts_unresolved_conversations(self):
        threads = {"nodes": [{"isResolved": True}, {"isResolved": False}, None]}
        pull = {"isDraft": False, "reviewDecision": "REVIEW_REQUIRED", "reviewThreads": threads}
        data = {"repository": {"pullRequest": pull}}
        with mock.patch.object(self.gh, "graphql", return_value=data):
            self.assertEqual(
                self.gh.review_state(6),
                {"draft": False, "decision": "REVIEW_REQUIRED", "unresolved": 1},
            )

    def test_file_text_reads_a_file_and_none_for_a_missing_or_large_one(self):
        found = {"encoding": "base64", "content": "KiBAb2xpdmlh\n"}
        with mock.patch.object(self.gh, "request", return_value=found) as request:
            self.assertEqual(self.gh.file_text("CODEOWNERS", "main"), "* @olivia")
        request.assert_called_once_with(
            "GET", "/repos/acme/app/contents/CODEOWNERS", params={"ref": "main"}
        )
        with mock.patch.object(self.gh, "request", return_value={"encoding": "none"}):
            self.assertIsNone(self.gh.file_text("CODEOWNERS", "main"))
        with mock.patch.object(self.gh, "request", side_effect=GitHubError(404, "Not Found")):
            self.assertIsNone(self.gh.file_text("CODEOWNERS", "main"))
        with mock.patch.object(self.gh, "request", side_effect=GitHubError(500, "x")):
            with self.assertRaises(GitHubError):
                self.gh.file_text("CODEOWNERS", "main")

    def test_a_run_s_artifacts_are_read_page_by_page(self):
        pages = [
            {"artifacts": [{"id": n} for n in range(100)]},
            {"artifacts": [{"id": 100}]},
        ]
        with mock.patch.object(self.gh, "request", side_effect=pages) as request:
            self.assertEqual(len(self.gh.run_artifacts(7)), 101)
        self.assertEqual(request.call_args.kwargs["params"], {"per_page": 100, "page": 2})


class TransportTests(unittest.TestCase):
    def test_a_read_that_times_out_is_tried_again_then_fails_as_github(self):
        gh = GitHub(repository="acme/app", token="t")
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = b'{"ok": true}'
        with (
            mock.patch("nexkit.github.urlopen", side_effect=[TimeoutError("timed out"), answer]),
            mock.patch("nexkit.github.time.sleep") as sleep,
        ):
            self.assertEqual(gh.request("GET", "/x"), {"ok": True})
        sleep.assert_called_once()
        with (
            mock.patch("nexkit.github.urlopen", side_effect=ConnectionResetError("reset")),
            mock.patch("nexkit.github.time.sleep"),
            self.assertRaises(GitHubError) as caught,
        ):
            gh.request("GET", "/x")
        self.assertEqual(caught.exception.status, 0)


def http_error(code, body):
    from io import BytesIO
    from urllib.error import HTTPError

    return HTTPError("https://api.github.com/x", code, "error", {}, BytesIO(body.encode()))


def http_error_with(code, body, headers):
    from email.message import Message
    from io import BytesIO

    message = Message()
    for name, value in headers.items():
        message[name] = value
    return HTTPError("https://api.github.com/x", code, "error", message, BytesIO(body.encode()))


NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
LIMITED = "API rate limit exceeded for installation ID 1"


class RateLimitResetTests(unittest.TestCase):
    def answer(self, data):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = json.dumps(data).encode()
        return answer

    def limited(self, remaining="0", at=None):
        at = NOW.timestamp() + 90 if at is None else at
        headers = {"x-ratelimit-remaining": remaining, "x-ratelimit-reset": str(int(at))}
        return http_error_with(403, LIMITED, headers)

    def run_call(self, answers, call):
        gh = GitHub(repository="acme/app", token="t")
        with (
            mock.patch("nexkit.github._now", return_value=NOW),
            mock.patch("nexkit.github.urlopen", side_effect=answers) as opened,
            mock.patch("nexkit.github.time.sleep") as sleep,
        ):
            try:
                found = call(gh)
            except GitHubError as exc:
                found = exc
        return found, sleep, opened

    def test_a_403_rate_limit_carries_the_reset_of_x_ratelimit_reset(self):
        found, sleep, _ = self.run_call(
            [self.limited() for _ in range(3)], lambda gh: gh.request("GET", "/x", waits=())
        )
        self.assertIsInstance(found, GitHubError)
        self.assertEqual(found.reset, datetime(2026, 12, 6, 12, 1, 30, tzinfo=UTC))
        sleep.assert_called_once_with(91.0)

    def test_a_429_carries_the_reset_of_retry_after(self):
        errors = [http_error_with(429, "x", {"retry-after": "60"}) for _ in range(2)]
        found, _, _ = self.run_call(errors, lambda gh: gh.request("GET", "/x"))
        self.assertEqual(found.reset, datetime(2026, 12, 6, 12, 1, tzinfo=UTC))

    def test_a_near_reset_is_waited_for_and_the_request_tried_again(self):
        error = http_error_with(429, "slow down", {"retry-after": "60"})
        found, sleep, opened = self.run_call(
            [error, self.answer({"number": 7})], lambda gh: gh.request("GET", "/x")
        )
        self.assertEqual(found, {"number": 7})
        sleep.assert_called_once_with(61.0)
        self.assertEqual(opened.call_count, 2)

    def test_only_one_wait_for_a_reset_happens_in_a_call(self):
        errors = [http_error_with(429, "x", {"retry-after": "60"}) for _ in range(3)]
        found, sleep, opened = self.run_call(errors, lambda gh: gh.request("GET", "/x"))
        self.assertIsInstance(found, GitHubError)
        self.assertEqual(found.reset, datetime(2026, 12, 6, 12, 1, tzinfo=UTC))
        sleep.assert_called_once_with(61.0)
        self.assertEqual(opened.call_count, 2)

    def test_a_reset_already_past_waits_one_second(self):
        found, sleep, _ = self.run_call(
            [self.limited(at=NOW.timestamp() - 30), self.answer({"ok": 1})],
            lambda gh: gh.request("GET", "/x"),
        )
        self.assertEqual(found, {"ok": 1})
        sleep.assert_called_once_with(1.0)

    def test_a_far_reset_raises_at_once(self):
        errors = [self.limited(at=NOW.timestamp() + 3600) for _ in range(3)]
        found, sleep, opened = self.run_call(errors, lambda gh: gh.request("GET", "/x"))
        self.assertIsInstance(found, GitHubError)
        self.assertEqual(found.reset, datetime(2026, 12, 6, 13, 0, tzinfo=UTC))
        sleep.assert_not_called()
        self.assertEqual(opened.call_count, 1)

    def test_a_reset_with_requests_left_is_no_reset_and_the_short_waits_apply(self):
        found, sleep, opened = self.run_call(
            [self.limited(remaining="1") for _ in range(3)], lambda gh: gh.request("GET", "/x")
        )
        self.assertIsInstance(found, GitHubError)
        self.assertIsNone(found.reset)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 4])
        self.assertEqual(opened.call_count, 3)

    def test_a_header_that_is_no_number_gives_no_reset(self):
        error = http_error_with(429, "slow down", {"retry-after": "soon"})
        found, _, _ = self.run_call([error], lambda gh: gh.request("GET", "/x", waits=()))
        self.assertIsNone(found.reset)

    def test_a_download_records_the_reset_and_does_not_wait(self):
        gh = GitHub(repository="acme/app", token="t")
        error = http_error_with(429, "slow down", {"retry-after": "60"})
        with (
            mock.patch("nexkit.github._now", return_value=NOW),
            mock.patch("nexkit.github.build_opener") as opener,
            mock.patch("nexkit.github.time.sleep") as sleep,
        ):
            opener.return_value.open.side_effect = error
            with self.assertRaises(GitHubError) as caught:
                gh.download("/x")
        self.assertEqual(caught.exception.reset, datetime(2026, 12, 6, 12, 1, tzinfo=UTC))
        sleep.assert_not_called()

    def test_a_comment_waits_for_a_near_reset_and_posts_it(self):
        error = http_error_with(429, "slow down", {"retry-after": "60"})
        posted = {"id": 9, "body": "## Plan"}
        found, sleep, opened = self.run_call(
            [error, self.answer(posted)], lambda gh: gh.comment(5, "## Plan")
        )
        self.assertEqual(found, posted)
        sleep.assert_called_once_with(61.0)
        self.assertEqual([c.args[0].get_method() for c in opened.call_args_list], ["POST", "POST"])

    def test_a_comment_raises_at_once_on_a_far_reset(self):
        errors = [self.limited(at=NOW.timestamp() + 3600) for _ in range(3)]
        found, sleep, opened = self.run_call(errors, lambda gh: gh.comment(5, "## Plan"))
        self.assertIsInstance(found, GitHubError)
        sleep.assert_not_called()
        self.assertEqual([c.args[0].get_method() for c in opened.call_args_list], ["POST"])


class RetryTests(unittest.TestCase):
    def answer(self):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = b'{"number": 7}'
        return answer

    def test_a_server_error_or_rate_limit_is_tried_again_after_each_wait(self):
        gh = GitHub(repository="acme/app", token="t")
        gh.waits = (10, 30, 60)
        errors = [
            http_error(502, "Bad Gateway"),
            http_error(429, "Too Many Requests"),
            http_error(403, "You have exceeded a secondary rate limit."),
            self.answer(),
        ]
        with (
            mock.patch("nexkit.github.urlopen", side_effect=errors),
            mock.patch("nexkit.github.time.sleep") as sleep,
        ):
            self.assertEqual(gh.request("POST", "/x", {}), {"number": 7})
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [10, 30, 60])

    def test_every_try_failing_is_a_transient_error(self):
        gh = GitHub(repository="acme/app", token="t")
        with (
            mock.patch("nexkit.github.urlopen", side_effect=[http_error(500, "x")] * 3),
            mock.patch("nexkit.github.time.sleep") as sleep,
            self.assertRaises(GitHubError) as caught,
        ):
            gh.request("POST", "/x", {})
        self.assertEqual((caught.exception.status, caught.exception.transient), (500, True))
        self.assertEqual(sleep.call_count, 2)

    def test_a_refusal_fails_at_once(self):
        gh = GitHub(repository="acme/app", token="t")
        for code, body in ((403, "Resource not accessible by integration"), (422, "exists")):
            with (
                mock.patch("nexkit.github.urlopen", side_effect=[http_error(code, body)]),
                mock.patch("nexkit.github.time.sleep") as sleep,
                self.assertRaises(GitHubError) as caught,
            ):
                gh.request("POST", "/x", {})
            self.assertFalse(caught.exception.transient)
            sleep.assert_not_called()


class CommentRetryTests(unittest.TestCase):
    def answer(self, data):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = json.dumps(data).encode()
        return answer

    def post(self, *answers):
        gh = GitHub(repository="acme/app", token="t")
        with (
            mock.patch("nexkit.github.urlopen", side_effect=list(answers)) as opened,
            mock.patch("nexkit.github.time.sleep"),
        ):
            found = gh.comment(5, "## Plan")
        return found, [call.args[0].get_method() for call in opened.call_args_list]

    def test_a_comment_github_posted_on_a_failed_try_is_not_posted_again(self):
        mine = {"id": 9, "body": "## Plan"}
        listed = self.answer([{"id": 8, "body": "Other"}, mine])
        found, methods = self.post(http_error(502, "Bad Gateway"), listed)
        self.assertEqual(found, mine)
        self.assertEqual(methods, ["POST", "GET"])

    def test_a_comment_github_did_not_post_is_tried_again(self):
        posted = {"id": 9, "body": "## Plan"}
        found, methods = self.post(
            http_error(503, "Unavailable"), self.answer([]), self.answer(posted)
        )
        self.assertEqual(found, posted)
        self.assertEqual(methods, ["POST", "GET", "POST"])

    def test_a_refused_comment_fails_at_once(self):
        with self.assertRaises(GitHubError):
            self.post(http_error(403, "Resource not accessible by integration"))


class DownloadTests(unittest.TestCase):
    def download(self, data, call):
        """What `call` returns when the storage a download goes to answers `data`."""
        gh = GitHub(repository="acme/app", token="t")
        with mock.patch("nexkit.github.build_opener") as opener:
            answer = io.BytesIO(data)
            answer.headers = {}
            opener.return_value.open.return_value = answer
            return call(gh)

    def test_a_job_log_longer_than_nexkit_reads_keeps_its_end_and_says_it_was_cut(self):
        lines = [f"2026-10-23T03:30:00.0Z line {n}\n".encode() for n in range(100_000)]
        data = b"".join(lines) + b"2026-10-23T03:30:09.0Z ##[error]Process completed\n"
        # Read in parts, more than one of which is longer than what is kept.
        limit = 1_500_000
        self.assertGreater(len(data), 2 * limit)
        log = self.download(data, lambda gh: gh.job_log(7, limit))
        self.assertTrue(log.startswith(LOG_CUT))
        end = log.removeprefix(LOG_CUT)
        self.assertLessEqual(len(end), limit)
        self.assertTrue(data.endswith(end))
        self.assertTrue(end.startswith(b"2026-10-23T03:30:00.0Z line "))
        self.assertGreater(len(end), limit - 100)
        # A log within the limit is whole, and an artifact's zip keeps its start.
        self.assertEqual(self.download(data, lambda gh: gh.job_log(7)), data)
        zipped = self.download(data, lambda gh: gh.artifact_zip(8, 100))
        self.assertEqual(zipped, data[:101])


class Answer:
    """What `urlopen` gives: a body, headers and a status, as a context manager."""

    status = 200

    def __init__(self, data, headers=None):
        self.raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.headers = headers or {}

    def read(self):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def not_modified(headers=None):
    return HTTPError("https://api.github.com/x", 304, "Not Modified", headers or {}, io.BytesIO())


class ConditionalTests(unittest.TestCase):
    def setUp(self):
        self.gh = GitHub(repository="acme/app", token="t")
        self.sent = []

    def run_with(self, *answers):
        """`urlopen` giving `answers` in order, raising an exception among them, and keeping
        the requests in `self.sent`."""
        queue = list(answers)

        def opened(req, timeout=None):
            self.sent.append(req)
            answer = queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return mock.patch("nexkit.github.urlopen", side_effect=opened)

    def etag(self, req):
        return req.get_header("If-none-match")

    def test_requests_are_counted_by_kind_and_a_304_answer_is_left_out(self):
        with self.run_with(
            Answer({"n": 1}, {"ETag": '"a"'}),
            not_modified(),
            Answer({"data": {}}),
        ):
            self.gh.request("GET", "/issues/5/comments")
            self.gh.request("GET", "/issues/5/comments")
            self.gh.graphql("query OpenWork { x }", {})
        self.assertEqual(
            self.gh.usage.kinds,
            {"GET issues/{n}/comments": 1, "POST graphql OpenWork": 1},
        )
        self.assertEqual(self.gh.usage.calls, 3)

    def test_a_second_read_is_conditional_and_a_304_returns_the_first_body(self):
        with self.run_with(Answer({"n": 1}, {"ETag": '"a"'}), not_modified()):
            first = self.gh.request("GET", "/x")
            second = self.gh.request("GET", "/x")
        self.assertEqual((first, second), ({"n": 1}, {"n": 1}))
        self.assertEqual([self.etag(r) for r in self.sent], [None, '"a"'])

    def test_a_changed_answer_replaces_what_is_remembered(self):
        answers = (Answer({"n": 1}, {"ETag": '"a"'}), Answer({"n": 2}, {"ETag": '"b"'}))
        with self.run_with(*answers, not_modified()):
            self.gh.request("GET", "/x")
            self.assertEqual(self.gh.request("GET", "/x"), {"n": 2})
            self.assertEqual(self.gh.request("GET", "/x"), {"n": 2})
        self.assertEqual([self.etag(r) for r in self.sent], [None, '"a"', '"b"'])

    def test_each_url_is_remembered_on_its_own(self):
        with self.run_with(Answer({"n": 1}, {"ETag": '"a"'}), Answer({"n": 2})):
            self.gh.request("GET", "/x")
            self.gh.request("GET", "/y")
        self.assertEqual([self.etag(r) for r in self.sent], [None, None])

    def test_an_answer_without_an_etag_is_never_asked_about(self):
        with self.run_with(Answer({"n": 1}), Answer({"n": 2})):
            self.gh.request("GET", "/x")
            self.assertEqual(self.gh.request("GET", "/x"), {"n": 2})
        self.assertEqual([self.etag(r) for r in self.sent], [None, None])

    def test_a_write_is_never_conditional_nor_answered_from_memory(self):
        for method in ("POST", "PATCH", "PUT", "DELETE"):
            self.sent.clear()
            gh = GitHub(repository="acme/app", token="t")
            with self.run_with(
                Answer({"n": 1}, {"ETag": '"a"'}),
                Answer({"w": 1}, {"ETag": '"w"'}),
                Answer({"w": 2}, {"ETag": '"w"'}),
            ):
                gh.request("GET", "/x")
                self.assertEqual(gh.request(method, "/x", {}), {"w": 1})
                self.assertEqual(gh.request(method, "/x", {}), {"w": 2})
            self.assertEqual([self.etag(r) for r in self.sent], [None, None, None], method)

    def test_a_read_after_a_write_sends_no_etag_from_before_it(self):
        with self.run_with(
            Answer({"n": 1}, {"ETag": '"a"'}), Answer({}), Answer({"n": 2}, {"ETag": '"b"'})
        ):
            self.gh.request("GET", "/x")
            self.gh.request("PATCH", "/y", {"state": "closed"})
            self.assertEqual(self.gh.request("GET", "/x"), {"n": 2})
        self.assertEqual([self.etag(r) for r in self.sent], [None, None, None])

    def test_a_write_that_fails_also_forgets(self):
        refused = HTTPError("u", 422, "x", {}, io.BytesIO(b"no"))
        with self.run_with(Answer({"n": 1}, {"ETag": '"a"'}), refused, Answer({"n": 1})):
            self.gh.request("GET", "/x")
            with self.assertRaises(GitHubError):
                self.gh.request("POST", "/x", {})
            self.gh.request("GET", "/x")
        self.assertIsNone(self.etag(self.sent[2]))

    def test_a_graphql_query_is_a_read_that_is_never_remembered_and_forgets_nothing(self):
        with self.run_with(
            Answer({"n": 1}, {"ETag": '"a"'}),
            Answer({"data": {}}, {"ETag": '"g"'}),
            Answer({"data": {}}, {"ETag": '"g"'}),
            not_modified(),
        ):
            self.gh.request("GET", "/x")
            self.gh.graphql("query { viewer { login } }", {})
            self.gh.graphql("query { viewer { login } }", {})
            self.assertEqual(self.gh.request("GET", "/x"), {"n": 1})
        self.assertEqual([self.etag(r) for r in self.sent], [None, None, None, '"a"'])

    def test_a_body_from_memory_is_a_fresh_copy(self):
        with self.run_with(Answer({"items": [1]}, {"ETag": '"a"'}), not_modified(), not_modified()):
            first = self.gh.request("GET", "/x")
            first["items"].append(2)
            second = self.gh.request("GET", "/x")
            second["editors"] = ["mallory"]
            self.assertEqual(self.gh.request("GET", "/x"), {"items": [1]})

    def test_the_usage_counts_calls_and_the_answers_that_cost_nothing(self):
        gh = GitHub(repository="acme/app", token="t")
        core = {
            "ETag": '"a"',
            "x-ratelimit-resource": "core",
            "x-ratelimit-remaining": "4999",
            "x-ratelimit-reset": "1796565720",
        }
        with self.run_with(Answer({}, core), not_modified(core)):
            gh.request("GET", "/x")
            gh.request("GET", "/x")
        self.assertEqual((gh.usage.calls, gh.usage.free), (2, 1))
        self.assertEqual(
            gh.usage.line(),
            "GitHub API: 1 call spent, 1 more answered 304 at no cost;"
            " core: 4999 left, resets 14:02 UTC.",
        )

    def test_the_rate_limit_reads_the_core_calls_left_and_its_reset(self):
        gh = GitHub(repository="acme/app", token="t")
        answer = {
            "resources": {
                "core": {"remaining": 120, "reset": 1796565720},
                "graphql": {"remaining": 1},
            },
            "rate": {"remaining": 7, "reset": 1},
        }
        with self.run_with(Answer(answer)):
            left, reset = gh.rate_limit()
        self.assertEqual(left, 120)
        self.assertEqual(reset, datetime.fromtimestamp(1796565720, UTC))
        self.assertEqual(self.sent[0].full_url, "https://api.github.com/rate_limit")
        # Without `resources`, the top-level `rate` is the core limit.
        with self.run_with(Answer({"rate": {"remaining": 0, "reset": 1796565720}})):
            self.assertEqual(gh.rate_limit()[0], 0)

    def test_the_rate_limit_gives_none_for_an_answer_it_cannot_read(self):
        gh = GitHub(repository="acme/app", token="t")
        for answer in (
            [],
            {},
            {"resources": {"core": {"remaining": "12", "reset": 1796565720}}},
            {"resources": {"core": {"remaining": 12, "reset": "soon"}}},
            {"resources": {"core": {"remaining": True, "reset": 1796565720}}},
            {"resources": {"core": {"remaining": -1, "reset": 1796565720}}},
            {"resources": {"core": {"remaining": 12, "reset": 10**30}}},
            {"resources": {"core": "many"}},
        ):
            with self.subTest(answer=answer), self.run_with(Answer(answer)):
                self.assertIsNone(gh.rate_limit())

    def test_the_limits_of_each_resource_are_kept_apart_and_only_digits_count(self):
        usage = Usage()
        usage.record({"x-ratelimit-remaining": "10", "x-ratelimit-reset": "0"})
        usage.record(
            {
                "x-ratelimit-resource": "graphql",
                "x-ratelimit-remaining": "20",
                "x-ratelimit-reset": "60",
            }
        )
        usage.record({"x-ratelimit-remaining": "::set-output", "x-ratelimit-reset": "5"})
        usage.record(mock.MagicMock())
        self.assertEqual(usage.calls, 4)
        self.assertEqual(
            usage.line(),
            "GitHub API: 4 calls spent; core: 10 left, resets 00:00 UTC;"
            " graphql: 20 left, resets 00:01 UTC.",
        )

    def test_a_request_kind_templates_what_names_one_item(self):
        sha = "a" * 40
        api = "https://api.github.com/repos/acme/app"
        table = [
            ("GET", f"{api}/issues/5/comments", "GET issues/{n}/comments"),
            ("PATCH", f"{api}/issues/comments/123", "PATCH issues/comments/{n}"),
            ("GET", f"{api}/commits/{sha}/check-runs", "GET commits/{sha}/check-runs"),
            ("GET", f"{api}/git/ref/heads/nexkit/issue-12", "GET git/ref/heads/{ref}"),
            ("GET", f"{api}/git/matching-refs/heads/nexkit/", "GET git/matching-refs/heads/{ref}"),
            (
                "GET",
                f"{api}/branches/main/protection/required_status_checks",
                "GET branches/{ref}/protection/required_status_checks",
            ),
            ("GET", f"{api}/branches/feat/x", "GET branches/{ref}"),
            ("GET", f"{api}/rules/branches/main", "GET rules/branches/{ref}"),
            ("GET", f"{api}/compare/main...nexkit/issue-3", "GET compare/{ref}...{ref}"),
            (
                "POST",
                f"{api}/actions/workflows/nexkit.yml/dispatches",
                "POST actions/workflows/{workflow}/dispatches",
            ),
            ("GET", f"{api}/contents/.nexkit/config.json?ref=main", "GET contents/{path}"),
            ("GET", f"{api}/collaborators/alice/permission", "GET collaborators/{user}/permission"),
            ("GET", "https://api.github.com/users/alice", "GET users/{user}"),
            ("GET", "https://api.github.com/rate_limit", "GET rate_limit"),
            ("GET", api, "GET repository"),
            (
                "GET",
                "https://ghe.example/api/v3/repos/acme/app/pulls/7",
                "GET pulls/{n}",
            ),
            (
                "GET",
                f"{api}/issues?state=open&per_page=100&page=2",
                "GET issues",
            ),
        ]
        for method, url, kind in table:
            with self.subTest(url=url):
                self.assertEqual(request_kind(method, url), kind)

    def test_a_graphql_request_kind_has_the_operation_name_when_there_is_one(self):
        url = "https://api.github.com/graphql"
        for query, kind in (
            ("query OpenWork($a: Int) { x }", "POST graphql OpenWork"),
            ("  mutation Foo { x }", "POST graphql Foo"),
            ("query($ids: [ID!]!) { x }", "POST graphql"),
            ("{ viewer { login } }", "POST graphql"),
        ):
            with self.subTest(query=query):
                self.assertEqual(request_kind("POST", url, query), kind)

    def test_the_usage_counts_charged_calls_by_kind(self):
        usage = Usage()
        self.assertIsNone(usage.kinds_line())
        usage.record({}, kind="GET b")
        usage.record({}, kind="GET a")
        usage.record({}, kind="GET b")
        usage.record({}, kind="POST graphql OpenWork")
        usage.record({}, kind="GET a")
        usage.record({}, free=True, kind="GET free")
        usage.record({})
        self.assertEqual(usage.calls, 7)
        self.assertEqual(
            usage.kinds,
            {"GET a": 2, "GET b": 2, "POST graphql OpenWork": 1},
        )
        self.assertEqual(
            usage.kinds_line(),
            "GitHub API calls by kind: 2 GET a, 2 GET b, 1 POST graphql OpenWork.",
        )

    def test_the_usage_has_no_kinds_line_when_only_free_calls_were_made(self):
        usage = Usage()
        usage.record({}, free=True, kind="GET a")
        self.assertIsNone(usage.kinds_line())

    def test_clients_made_while_counting_share_one_usage(self):
        with counting() as usage:
            one, two = GitHub(repository="a/b"), GitHub(repository="a/c")
        self.assertIs(one.usage, usage)
        self.assertIs(two.usage, usage)
        self.assertIsNot(GitHub(repository="a/b").usage, usage)


class FakeHTTP:
    """GitHub's HTTP answers for a sweep: JSON for the paths it is given, `[]` for another
    collection and an ETag from each body's hash. With `conditional`, a read that carries a
    matching `If-None-Match` is answered `304`."""

    def __init__(self, routes, conditional):
        self.routes, self.conditional = routes, conditional
        self.reads, self.full, self.writes = 0, 0, []

    def __call__(self, req, timeout=None):
        url = urlsplit(req.full_url)
        if url.path.endswith("/graphql"):
            return Answer({"data": {}})
        if req.get_method() != "GET":
            body = json.loads(req.data) if req.data else None
            self.writes.append((req.get_method(), url.path, body))
            return Answer({"id": 1, "number": 1, "html_url": "https://github.com/x"})
        self.reads += 1
        raw = json.dumps(self.routes.get(url.path, [])).encode()
        etag = '"' + hashlib.sha256(raw + url.query.encode()).hexdigest()[:16] + '"'
        if self.conditional and req.get_header("If-none-match") == etag:
            raise not_modified({"ETag": etag})
        self.full += 1
        return Answer(raw, {"ETag": etag})


class SweepOverHTTPTests(unittest.TestCase):
    ROUTES = {
        "/repos/acme/app/milestones": [
            {"number": 1, "title": "Now", "open_issues": 0, "closed_issues": 0, "due_on": None}
        ],
        "/repos/acme/app": {"default_branch": "main", "full_name": "acme/app"},
    }

    def sweep(self, conditional):
        fake = FakeHTTP(self.ROUTES, conditional)
        cfg = make_config(autopilot={"enabled": True})
        with (
            mock.patch("nexkit.github.urlopen", side_effect=fake),
            mock.patch("nexkit.github.time.sleep"),
        ):
            lines = autopilot.sweep(GitHub("acme/app", token="t"), cfg, "nexkit.yml", "main")
        return lines, fake

    def test_unchanged_reads_come_back_as_304_and_the_sweep_decides_the_same(self):
        plain, without = self.sweep(False)
        lines, fake = self.sweep(True)
        self.assertEqual(lines, plain)
        self.assertEqual(fake.writes, without.writes)
        self.assertEqual(fake.reads, without.reads)
        self.assertEqual(without.full, without.reads)
        self.assertLess(fake.full, fake.reads)
