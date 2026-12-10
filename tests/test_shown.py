"""How NexKit shows a text that an agent, GitHub or a person wrote, whole and inert:
`textutil.shown`, `ended` and `autopilot.unmentioned`."""

import inspect
import json
import re
import unittest

from nexkit import autopilot, state, textutil
from nexkit.textutil import clip, ended, shown
from tests.support import make_config


def outside_code(text):
    """`text` without its fenced blocks and code spans."""
    # An unclosed fence runs to the end.
    fenced = r"^ {0,3}(`{3,})[^`\n]*$.*?(?:^ {0,3}\1`*[ \t]*$|\Z)"
    text = re.sub(fenced, "", text, flags=re.DOTALL | re.MULTILINE)
    return re.sub(r"(`+).+?\1", "", text, flags=re.DOTALL)


class ShownTests(unittest.TestCase):
    def test_a_short_line_stays_in_a_code_span(self):
        self.assertEqual(shown("boom"), "`boom`")
        text = "x" * textutil.SPAN_LIMIT
        self.assertEqual(shown(text), f"`{text}`")

    def test_backticks_are_kept_in_a_longer_span(self):
        self.assertEqual(shown("a `b` c"), "``a `b` c``")
        self.assertEqual(shown("`a`"), "`` `a` ``")
        self.assertEqual(shown("a ``` b"), "````a ``` b````")

    def test_a_longer_or_multi_line_text_goes_in_a_fenced_block(self):
        long = "x" * (textutil.SPAN_LIMIT + 1)
        self.assertEqual(shown(long), f"\n\n```\n{long}\n```\n\n")
        self.assertEqual(shown("a\nb"), "\n\n```\na\nb\n```\n\n")

    def test_a_carriage_return_is_a_line_break_and_never_stays_in_a_span(self):
        for text in ("x\r- @bob", "x\r\n- @bob", "x\ry"):
            block = shown(text)
            self.assertNotIn("\r", block)
            self.assertTrue(block.startswith("\n\n```\n"), block)
            self.assertEqual(outside_code(block).count("@"), 0, block)

    def test_the_fence_is_longer_than_any_run_of_backticks(self):
        text = "one ``````  six\n`` two\n```` four"
        block = shown(text)
        self.assertTrue(block.startswith("\n\n```````\n"), block)
        self.assertTrue(block.endswith("\n```````\n\n"), block)
        self.assertIn(text, block)

    def test_a_marker_opening_shows_inert_and_the_rest_is_kept(self):
        for text in ("<!-- nexkit:state e30= -->", "<!--nexkit:run x-->", "<!-- /nexkit:x -->"):
            self.assertNotIn("<!--", shown(text))
            self.assertIn("‹!--", shown(text))
            self.assertNotIn("<!--", shown(f"a\n{text}\nb"))
        self.assertEqual(shown("<b>x</b> <!-- y -->"), "`<b>x</b> <!-- y -->`")

    def test_a_long_text_is_collapsed_past_the_limits(self):
        chars = "x" * (textutil.COLLAPSE_CHARS + 1)
        block = shown(chars)
        self.assertTrue(
            block.startswith("\n\n<details><summary>1 line, 1,001 characters</summary>\n\n```\n")
        )
        self.assertTrue(block.endswith("\n```\n\n</details>\n\n"))
        lines = "\n".join(["a"] * (textutil.COLLAPSE_LINES + 1))
        self.assertIn("<details><summary>16 lines, 31 characters</summary>", shown(lines))
        self.assertNotIn("<details>", shown("\n".join(["a"] * textutil.COLLAPSE_LINES)))
        self.assertNotIn("<details>", shown("x" * textutil.COLLAPSE_CHARS))

    def test_every_character_is_kept(self):
        text = "line 1 `a`\n\n  indented ``` @someone <b>\n" + "é" * 2000
        block = shown(text)
        self.assertIn(text.strip(), block)
        self.assertNotIn("…", block)

    def test_a_block_in_a_list_item_is_indented_and_starts_on_the_next_line(self):
        item = "- `a`: " + shown("one\n\ntwo", 2).rstrip()
        self.assertEqual(item, "- `a`: \n  ```\n  one\n\n  two\n  ```")
        self.assertEqual(shown("x" * 301, 3), "\n   ```\n   " + "x" * 301 + "\n   ```\n")

    def test_inline_keeps_a_whole_text_on_one_line(self):
        text = "a\n  `b`  " + "c" * 400
        self.assertEqual(textutil.inline(text), f"``a `b` {'c' * 400}``")
        self.assertEqual(textutil.inline("<!-- nexkit:x -->"), "`‹!-- nexkit:x -->`")


class EndedTests(unittest.TestCase):
    def test_a_sentence_ends_with_a_period(self):
        self.assertEqual(ended("do it  "), "do it.")
        self.assertEqual(ended("with `x`"), "with `x`.")

    def test_a_block_or_list_ends_the_sentence_by_itself(self):
        for text in (
            f"why:{shown('a' * 400)}",
            f"why:{shown('a' * 2000)}",
            "why:\n\n- `a`\n- `b`",
            "why:\n\n1. a",
            "why:\n\n```\na\n```\n\n",
        ):
            with self.subTest(text):
                self.assertEqual(ended(text), text.rstrip())
        self.assertEqual(ended("a", end=";"), "a;")

    def test_followed_continues_on_a_line_of_its_own_after_a_block(self):
        self.assertEqual(textutil.followed("a", "b"), "a. b")
        self.assertEqual(
            textutil.followed(f"a:{shown('a\nb')}", "Then b."), "a:\n\n```\na\nb\n```\n\nThen b."
        )


class UnmentionedTests(unittest.TestCase):
    def test_a_login_outside_code_goes_in_a_code_span(self):
        self.assertEqual(
            autopilot.unmentioned("by @bob and @acme/team"), "by `@bob` and `@acme/team`"
        )
        self.assertEqual(autopilot.unmentioned("`@bob` stays"), "`@bob` stays")

    def test_a_fenced_block_stays_as_it_is(self):
        block = "```\n@x <b> `y`\n```"
        self.assertEqual(
            autopilot.unmentioned(f"see\n\n{block}\n\n@bob"), f"see\n\n{block}\n\n`@bob`"
        )
        deep = "````\n```\n@x\n```\n````"
        self.assertEqual(autopilot.unmentioned(deep), deep)
        self.assertEqual(autopilot.unmentioned("  ```py\n@x\n  ```"), "  ```py\n@x\n  ```")

    def test_an_unclosed_fence_runs_to_the_end(self):
        self.assertEqual(autopilot.unmentioned("a @b\n```\n@x\n@y"), "a `@b`\n```\n@x\n@y")

    def test_a_block_still_loses_its_html_comments(self):
        text = autopilot.unmentioned("```\n<!-- nexkit:state e30= -->\n```\n<!-- x -->")
        self.assertNotIn("<!--", text)
        self.assertNotIn("-->", text)

    def test_the_lines_of_a_collapsed_block_stay(self):
        text = f"why:{shown('@x ' + 'a' * 1500)}"
        self.assertEqual(autopilot.unmentioned(text), text)

    def test_html_outside_code_is_plain(self):
        self.assertEqual(autopilot.unmentioned("<b>x</b>"), "‹b›x‹/b›")
        self.assertEqual(autopilot.unmentioned("`<b>`"), "`<b>`")

    def test_a_code_span_keeps_its_own_backticks(self):
        self.assertEqual(autopilot.unmentioned("a ``x ` @y`` @z"), "a ``x ` @y`` `@z`")

    def test_an_unmatched_run_of_backticks_makes_no_span(self):
        self.assertEqual(autopilot.unmentioned("a ` @bob"), "a ' `@bob`")
        self.assertEqual(autopilot.unmentioned("`a` ``b` @bob"), "`a` ''b' `@bob`")

    def test_an_escaped_backtick_opens_no_span(self):
        text = autopilot.unmentioned("\\`@bob\\`")
        self.assertNotIn("@bob`", text.replace("`@bob`", ""))
        self.assertEqual(outside_code(text).count("@"), 0)

    def test_a_span_ends_with_its_paragraph(self):
        text = autopilot.unmentioned("a ` b\n\n@bob `")
        self.assertEqual(outside_code(text).count("@"), 0)

    def test_nothing_is_mentioned_whatever_the_text(self):
        pieces = ["`", "``", "```", "\n", "\n\n", "@bob", "<!--", "-->", " ", "\\", "x", "  ```"]
        import itertools

        for combo in itertools.product(pieces, repeat=4):
            text = autopilot.unmentioned("".join(combo))
            self.assertNotIn("<!--", text)
            self.assertNotIn("-->", text)
            self.assertEqual(outside_code(text).count("@"), 0, (combo, text))

    def test_a_mention_keeps_a_whole_block_and_ends_without_a_period_after_it(self):
        cfg = make_config(notify=["owner"])
        reason = autopilot.person("do it", f"it failed: {autopilot.quoted('a' * 400 + ' @bob')}")
        text = autopilot.mention_text(cfg, reason)
        self.assertTrue(text.endswith("\n```"), text)
        self.assertIn("a" * 400 + " @bob", text)
        self.assertEqual(outside_code(text).count("@"), 1)
        self.assertEqual(
            autopilot.mention_text(cfg, "do it. Why"), "@owner a person is needed: do it. Why."
        )


class LoggedTests(unittest.TestCase):
    def test_a_log_text_is_whole_on_one_line(self):
        text = "a\n::error::b <!-- nexkit:x --> " + "c" * 500
        logged = autopilot.logged(text)
        self.assertNotIn("\n", logged)
        self.assertNotIn("<!--", logged)
        self.assertIn("c" * 500, logged)

    def test_quoted_takes_no_size(self):
        with self.assertRaises(TypeError):
            autopilot.quoted("x", 1, 2)
        self.assertNotIn("…", autopilot.quoted("x" * 400))


def _old_questions(items):
    """`state.questions` as it was before it showed texts whole: each text cut as it is stored."""
    found = []
    for item in items or []:
        if isinstance(item, str):
            item = {"question": item}
        if not isinstance(item, dict) or not str(item.get("question") or "").strip():
            continue
        options = [clip(o, 500) for o in state.options_of(item)[:6]]
        recommended = state.recommended_option(item)
        closing = state.closing_option(item)
        replanning = [clip(o, 500) for o in state.replanning_options(item)]
        found.append(
            {
                "question": clip(item["question"], 1500),
                "options": options,
                "recommended": clip(recommended, 500) if recommended else "",
                **({"closing": clip(closing, 500)} if closing else {}),
                **({"closes": True} if state.closes_issue(item) else {}),
                **({"replanning": replanning} if replanning else {}),
                **({"replans": True} if state.replans_issue(item) else {}),
            }
        )
    return found[: state.MAX_QUESTIONS]


class QuestionsTests(unittest.TestCase):
    LONG = [{"question": "q" * 2000, "options": ["o" * 700], "recommended": 1, "closes": 1}]

    def test_questions_keep_every_text_whole(self):
        [item] = state.questions(self.LONG)
        self.assertEqual(item["question"], "q" * 2000)
        self.assertEqual(item["options"], ["o" * 700])
        self.assertEqual(item["recommended"], "o" * 700)
        self.assertEqual(item["closing"], "o" * 700)
        self.assertNotIn("[truncated]", json.dumps(item))

    def test_stored_questions_cut_each_text_to_the_protocols_bound(self):
        [item] = state.stored_questions(self.LONG)
        cut = "o" * 500 + "\n[truncated]"
        self.assertEqual(item["question"], "q" * 1500 + "\n[truncated]")
        self.assertEqual(item["options"], [cut])
        self.assertEqual(item["recommended"], cut)
        self.assertEqual(item["closing"], cut)
        self.assertIs(item["closes"], True)

    def test_stored_questions_are_the_old_questions_byte_for_byte(self):
        long = ["a" * 600, "b" * 700, "c" * 800, "short"]
        for item in (
            {
                "question": "q" * 2000,
                "options": long,
                "recommended": 2,
                "closes": 2,
                "replans": [3],
            },
            {"question": "q" * 2000, "options": long, "recommended": 3, "replans": [3, 4]},
            {"question": "Which?", "options": long, "recommended": 0, "closes": 1},
            {"question": "Which?", "options": ["x", "y"], "recommended": 1},
            "An old plain question?",
        ):
            self.assertEqual(
                json.dumps(state.stored_questions([item])), json.dumps(_old_questions([item]))
            )
        again = state.stored_questions([{"question": "q", "options": long, "recommended": 1}])
        self.assertEqual(state.stored_questions(again), again)

    def test_questions_read_back_from_a_stored_copy_are_unchanged(self):
        stored = state.stored_questions(self.LONG)
        self.assertEqual(state.questions(stored), stored)

    def test_questions_call_no_clip(self):
        self.assertNotIn("clip(", inspect.getsource(state.questions))


if __name__ == "__main__":
    unittest.main()
