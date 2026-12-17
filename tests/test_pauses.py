"""Every wait that a limit ends is shown from one table, `pauses.PAUSES`, keyed by the `for`
of the engine's wait."""

import ast
import inspect
import json
import textwrap
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nexkit import autopilot, pauses, progress
from nexkit.usage import iso, shown

SCHEMA = Path(__file__).resolve().parent.parent / "nexkit" / "protocol" / "v1" / "state.schema.json"
UNTIL = "2026-12-17T17:57:00Z"
RESET = "2026-12-17T16:40:00Z"


def schema_values():
    """Every `for` value that a wait of `state.schema.json` may hold."""
    schema = json.loads(SCHEMA.read_text())
    return set(schema["properties"]["waits"]["items"]["properties"]["for"]["enum"])


class PausesTests(unittest.TestCase):
    def test_every_for_value_of_a_wait_has_a_row_or_a_reason(self):
        values = schema_values()
        self.assertTrue(values, "the state schema lists no `for` value")
        for value in sorted(values):
            self.assertTrue(
                value in pauses.PAUSES or value in pauses.NOT_STOPS,
                f"waits[].for `{value}` has no row in pauses.PAUSES and no reason in "
                "pauses.NOT_STOPS",
            )
        self.assertEqual(set(pauses.PAUSES) & set(pauses.NOT_STOPS), set())
        self.assertEqual(
            (set(pauses.PAUSES) | set(pauses.NOT_STOPS)) - values,
            set(),
            "the table holds a value that the schema does not know",
        )
        for value, reason in pauses.NOT_STOPS.items():
            self.assertTrue(reason, value)

    def test_each_row_shows_its_limit_everywhere(self):
        for key, row in pauses.PAUSES.items():
            with self.subTest(key):
                command = "`/nexkit review` on #6"
                known = pauses.paused_line(key, command, UNTIL, True)
                unknown = pauses.paused_line(key, command, UNTIL, False)
                person = pauses.paused_line(key, command, None, True, reset_at=RESET)
                unread = pauses.paused_line(key, command, None, False)
                for line in (known, unknown):
                    self.assertIn(shown(UNTIL), line)
                    self.assertIn("A new command here replaces this.", line)
                self.assertIn("after it resets, at", known)
                self.assertIn("could not read when it resets", unknown)
                self.assertIn(shown(RESET), person)
                self.assertIn("The reset time is unknown.", unread)
                texts = {
                    "line": known,
                    "unknown reset": unknown,
                    "person": person,
                    "status": pauses.status(key, UNTIL),
                    "note": pauses.resumed_note(key, command, "[a new run](https://x/1)"),
                    "why": progress.started_by(
                        None, {"action": "review", "resumed": True, "resumed_for": key}
                    ),
                }
                self.assertIn(shown(UNTIL), texts["status"])
                for what, text in texts.items():
                    self.assertTrue(text.startswith("⏸️") or what != "line", text)
                    self.assertNotIn("@", text, what)
                for what in ("status", "note", "why"):
                    self.assertIn(row.name if what != "status" else row.term, texts[what], what)
                for what in ("line", "unknown reset", "person"):
                    self.assertIn(row.term, texts[what], what)

    def test_the_usage_limits_texts_read_as_they_did(self):
        command = "`/nexkit review`"
        self.assertEqual(
            pauses.paused_line("usageLimit", command, UNTIL, True, "You hit it"),
            "⏸️ The agent stopped at the account's usage limit: You hit it. NexKit runs "
            "`/nexkit review` again after it resets, at 17:57 UTC on 2026-12-17. "
            "A new command here replaces this.",
        )
        self.assertEqual(
            pauses.paused_line("usageLimit", command, UNTIL, True, every=True),
            "⏸️ Every agent stopped at its usage limit. NexKit runs `/nexkit review` again "
            "after it resets, at 17:57 UTC on 2026-12-17. A new command here replaces this.",
        )
        self.assertEqual(
            pauses.resumed_note("usageLimit", command, "a new run"),
            "Resumed `/nexkit review` in a new run after the usage limit.",
        )
        self.assertEqual(pauses.status("usageLimit"), "Paused at the agent's usage limit")

    def test_the_github_limit_says_what_stopped_the_run(self):
        line = pauses.paused_line("githubLimit", "`/nexkit review` on #6", UNTIL, True)
        self.assertEqual(
            line,
            "⏸️ GitHub's API rate limit stopped this run's report. NexKit runs `/nexkit review` "
            "on #6 again after it resets, at 17:57 UTC on 2026-12-17. "
            "A new command here replaces this.",
        )

    def test_a_run_names_its_limit_from_its_record(self):
        of_run = pauses.of_run
        self.assertEqual(of_run({}), "usageLimit")
        self.assertEqual(of_run({"resume": {"at": UNTIL}}), "usageLimit")
        self.assertEqual(of_run({"limited": True}), "githubLimit")
        self.assertEqual(of_run({"resume": {"for": "githubLimit"}}), "githubLimit")
        self.assertEqual(of_run({"resume": {"for": "githublimit"}}), "githubLimit")
        # A `for` that is no row falls back to the run's flag, and then to the usage limit.
        self.assertEqual(of_run({"resume": {"for": "bogus"}, "limited": True}), "githubLimit")
        self.assertEqual(of_run({"resume": {"for": "bogus"}}), "usageLimit")
        self.assertEqual(of_run({"resume": {"for": "usageLimit"}, "limited": True}), "usageLimit")

    def test_known_matches_in_any_letter_case_and_only_rows(self):
        self.assertEqual(pauses.known("GITHUBLIMIT"), "githubLimit")
        self.assertEqual(pauses.known(" usagelimit "), "usageLimit")
        for value in (None, "", "time", "bogus", 3):
            self.assertIsNone(pauses.known(value))

    def test_an_unknown_reset_runs_again_after_the_retry_minutes(self):
        now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
        cfg = {"usage_limit": {"retry_minutes": 45}}
        self.assertEqual(iso(pauses.unknown_reset(cfg, now)), iso(now + timedelta(minutes=45)))

    def test_no_why_and_no_paused_line_of_the_host_names_a_limit(self):
        names = {text for row in pauses.PAUSES.values() for text in (row.name, row.term)}
        for kind, reason in progress.KIND_REASONS.items():
            for name in names:
                self.assertNotIn(name, reason, kind)
        source = textwrap.dedent(inspect.getsource(autopilot.pause_limited))
        function = ast.parse(source).body[0]
        body = function.body[1:] if ast.get_docstring(function) else function.body
        constants = [
            node.value
            for statement in body
            for node in ast.walk(statement)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        self.assertTrue(constants)
        words = [*names, "rate limit", "usage limit"]
        for text in constants:
            for word in words:
                self.assertNotIn(word.lower(), text.lower(), text)


if __name__ == "__main__":
    unittest.main()
