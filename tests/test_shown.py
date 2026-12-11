"""How NexKit shows a text that an agent, GitHub or a person wrote, whole and inert:
`textutil.shown`, `ended` and `autopilot.unmentioned`."""

import ast
import inspect
import json
import pathlib
import re
import unittest
from collections import Counter

import nexkit.status
from nexkit import autopilot, progress, state, textutil
from nexkit.textutil import clip, ended, shown
from tests.support import make_config


def outside_code(text):
    """`text` without its fenced blocks and code spans."""
    # An unclosed fence runs to the end.
    fenced = r"^ {0,3}(`{3,})[^`\n]*$.*?(?:^ {0,3}\1`*[ \t]*$|\Z)"
    text = re.sub(fenced, "", text, flags=re.DOTALL | re.MULTILINE)
    return re.sub(r"(`+).+?\1", "", text, flags=re.DOTALL)


ROOT = pathlib.Path(__file__).resolve().parents[1]

HELPERS = {"clip", "clip_text", "_key_text", "truncate", "_short"}
MARKERS = ("…", "...", "truncated")
SIZED_QUOTED = "quoted with a size"
SLICE_MARKER = "slice + marker"
DEFS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _call_name(call):
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _is_marker(node):
    """A text that marks a cut: a constant that holds a marker, a name that ends in CUT, or a
    conditional with one in either branch."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        value = node.value
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
        return any(marker in value for marker in MARKERS)
    if isinstance(node, ast.Name):
        return node.id.endswith("CUT")
    if isinstance(node, ast.Attribute):
        return node.attr.endswith("CUT")
    if isinstance(node, ast.IfExp):
        return _is_marker(node.body) or _is_marker(node.orelse)
    return False


def _has_slice(node):
    return any(
        isinstance(sub, ast.Subscript) and isinstance(sub.slice, ast.Slice)
        for sub in ast.walk(node)
    )


def _is_sliced(node, sliced_names):
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        node = node.func.value
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
        return True
    return isinstance(node, ast.Name) and node.id in sliced_names


def _operands(node):
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _operands(node.left) + _operands(node.right)
    return [node]


def _sliced_names(scope):
    """The names that `scope` assigns from a value holding a slice."""
    names = set()
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign) and _has_slice(node.value):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and node.value and _has_slice(node.value):
            if isinstance(node.target, ast.Name):
                names.add(node.target.id)
    return names


def cuts(tree, path):
    """The cuts that `tree` makes, as a Counter of (path, enclosing defs, kind)."""
    found = Counter()

    def visit(node, chain, sliced_names, in_chain):
        if isinstance(node, DEFS):
            chain = chain + (node.name,)
            if not isinstance(node, ast.ClassDef):
                sliced_names = _sliced_names(node)
        where = ".".join(chain) or "<module>"
        is_add = isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in HELPERS:
                found[(path, where, name)] += 1
            elif name == "quoted":
                extra = [k for k in node.keywords if k.arg != "indent"]
                if len(node.args) > 1 or extra:
                    found[(path, where, SIZED_QUOTED)] += 1
        elif is_add and not in_chain:
            parts = _operands(node)
            if any(_is_marker(p) for p in parts) and any(
                _is_sliced(p, sliced_names) for p in parts
            ):
                found[(path, where, SLICE_MARKER)] += 1
        elif isinstance(node, ast.JoinedStr):
            texts = [v for v in node.values if isinstance(v, ast.Constant)]
            values = [v.value for v in node.values if isinstance(v, ast.FormattedValue)]
            if any(_is_marker(t) for t in texts) and any(
                _is_sliced(v, sliced_names) for v in values
            ):
                found[(path, where, SLICE_MARKER)] += 1
        for child in ast.iter_child_nodes(node):
            visit(child, chain, sliced_names, is_add)

    visit(tree, (), _sliced_names(tree), False)
    return found


def scan_tree(replaced=None):
    """The cuts of every module in `nexkit/`; `replaced` maps a path to a parsed tree to use."""
    found = Counter()
    for file in sorted(pathlib.Path(ROOT, "nexkit").rglob("*.py")):
        path = file.relative_to(ROOT).as_posix()
        tree = (replaced or {}).get(path) or ast.parse(file.read_text(encoding="utf-8"))
        found.update(cuts(tree, path))
    return found


PROMPT = "what an agent reads, not a person"
ENGINE = "the engine's bounds in protocol/size.py (LONGEST, HISTORY): a frozen protocol"
STORED = (
    "a stored copy in a record, a marker or the state that feeds later prompts: the comment "
    "shows the text whole"
)
FIT_STATE = "keeps the state comment within GitHub's comment limit"
KEYS = "a CI identity key, so that open issues still match the same failure"
COMMENT_LIMIT = "cuts only past GitHub's comment limit, and says so (#1375)"
TITLE_LIMIT = "GitHub's 256-character issue title"
STATUS_LIMIT = "GitHub's 140-character commit status description"
LOG_EXCERPT = "a log excerpt that says it is one"
ACTIONS_LOG = "the Actions log and transcript.md under `log.tool_output`: not a comment"
ENGINE_CRASH = "the engine program's crash line, which may quote the whole 1 MiB request"

# (module, enclosing classes and defs, kind of cut): (how many, why the cut is allowed).
ALLOWED = {
    ("nexkit/autopilot.py", "_annotated", "_key_text"): (3, KEYS),
    ("nexkit/autopilot.py", "_first_error", "_key_text"): (1, KEYS),
    ("nexkit/autopilot.py", "_job_failure", "_key_text"): (4, KEYS),
    ("nexkit/autopilot.py", "_key_text", SLICE_MARKER): (1, KEYS),
    ("nexkit/autopilot.py", "_fit", SLICE_MARKER): (1, TITLE_LIMIT),
    ("nexkit/autopilot.py", "_line_tail", SLICE_MARKER): (1, LOG_EXCERPT),
    ("nexkit/context.py", "_fix", "clip"): (2, ENGINE),
    ("nexkit/context.py", "_history_text", "clip_text"): (1, ENGINE),
    ("nexkit/context.py", "_last_review", "clip"): (1, ENGINE),
    ("nexkit/engine/common.py", "_question", "clip"): (2, ENGINE),
    ("nexkit/engine/plans.py", "Plans.take_plan", "clip"): (2, PROMPT),
    ("nexkit/engine/plumbing.py", "Plumbing.need", "clip"): (1, PROMPT),
    ("nexkit/engine/plumbing.py", "Plumbing.run", "clip_text"): (1, PROMPT),
    ("nexkit/engine/prompt.py", "_failing_text", "clip"): (1, PROMPT),
    ("nexkit/engine/prompt.py", "_required_text", "clip"): (2, PROMPT),
    ("nexkit/engine/prompt.py", "clip_diff", SLICE_MARKER): (1, PROMPT),
    ("nexkit/engine/prompt.py", "earlier_fixes", "clip"): (3, PROMPT),
    ("nexkit/engine/prompt.py", "earlier_parts", "clip"): (2, PROMPT),
    ("nexkit/engine/prompt.py", "current_parts", "clip"): (1, PROMPT),
    ("nexkit/engine/prompt.py", "outside_plan", "clip"): (1, PROMPT),
    ("nexkit/engine/prompt.py", "previous_review", "clip"): (4, PROMPT),
    ("nexkit/engine/rounds.py", "Rounds.blocked", "clip"): (1, ENGINE),
    ("nexkit/engine/rounds.py", "Rounds.finished_review", "clip"): (1, ENGINE),
    ("nexkit/engine/rounds.py", "Rounds.fixed_checks", "clip"): (1, ENGINE),
    ("nexkit/engine/rounds.py", "Rounds.fixed_checks", "clip_text"): (1, ENGINE),
    ("nexkit/engine/rounds.py", "Rounds.keep_review", "clip"): (1, ENGINE),
    ("nexkit/engine/rounds.py", "Rounds.keep_review", "clip_text"): (1, ENGINE),
    ("nexkit/engine/rounds.py", "Rounds.record_fix", "clip_text"): (2, ENGINE),
    ("nexkit/engine/rounds.py", "Rounds.repeats", "clip"): (1, ENGINE),
    ("nexkit/github.py", "log_end", SLICE_MARKER): (1, LOG_EXCERPT),
    ("nexkit/program.py", "call", "clip"): (1, ENGINE_CRASH),
    ("nexkit/progress.py", "_fitted", SLICE_MARKER): (1, FIT_STATE),
    ("nexkit/protocol/size.py", "_cut", SLICE_MARKER): (1, ENGINE),
    ("nexkit/protocol/size.py", "clip", SLICE_MARKER): (1, ENGINE),
    ("nexkit/publish.py", "_render_plan", "clip"): (1, TITLE_LIMIT),
    ("nexkit/report.py", "_listed", SLICE_MARKER): (1, COMMENT_LIMIT),
    ("nexkit/report.py", "_record", "clip"): (4, STORED),
    ("nexkit/report.py", "_stored_finding", "clip"): (1, STORED),
    ("nexkit/report.py", "status_text", SLICE_MARKER): (1, STATUS_LIMIT),
    ("nexkit/runlog.py", "RunLog._finish", "truncate"): (1, ACTIONS_LOG),
    ("nexkit/runlog.py", "input_text", "truncate"): (2, ACTIONS_LOG),
    ("nexkit/runlog.py", "truncate", SLICE_MARKER): (1, ACTIONS_LOG),
    ("nexkit/state.py", "plan_record", "clip"): (1, TITLE_LIMIT),
    ("nexkit/state.py", "stored_questions", "clip"): (1, STORED),
    ("nexkit/state.py", "stored_questions.cut", "clip"): (1, STORED),
    ("nexkit/textutil.py", "clip", SLICE_MARKER): (1, PROMPT),
    ("nexkit/textutil.py", "failing_lines", SLICE_MARKER): (1, PROMPT),
}


def problems(found):
    """What is wrong with the cuts `found`: one that ALLOWED does not name, a count that
    differs, and an entry that matches nothing."""
    advice = (
        "show the text whole with `textutil.shown` or `inline`, or allow the cut only at a "
        "GitHub field limit"
    )
    found = dict(found)
    out = []
    for key in sorted(set(found) | set(ALLOWED)):
        count = found.get(key, 0)
        if key not in ALLOWED:
            out.append(f"{key} cuts a text {count} time(s) and is not allowed: {advice}")
        elif count == 0:
            out.append(f"{key} is allowed but matches no cut: remove the entry")
        elif count != ALLOWED[key][0]:
            out.append(f"{key} cuts {count} time(s), and ALLOWED says {ALLOWED[key][0]}: {advice}")
    return out


def with_inserted(path, function, source):
    """The tree of `path` with the statement `source` at the start of `function`."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == function:
            node.body.insert(0, ast.parse(source).body[0])
            return tree
    raise AssertionError(f"{function} is not in {path}")


class CutsTests(unittest.TestCase):
    def test_every_cut_is_allowed(self):
        self.assertEqual(problems(scan_tree()), [])

    def test_every_entry_gives_a_reason_and_a_count(self):
        for key, (count, reason) in ALLOWED.items():
            self.assertGreater(count, 0, key)
            self.assertTrue(reason, key)

    def test_the_questions_have_no_entry_and_the_why_line_has_no_size(self):
        for path, function, _ in ALLOWED:
            self.assertFalse(path == "nexkit/state.py" and function == "questions")
        for name in ("WHY_LIMIT", "REASON_LIMIT"):
            self.assertFalse(hasattr(progress, name), name)

    def test_a_clip_added_to_the_run_comment_is_not_allowed(self):
        tree = with_inserted("nexkit/report.py", "_stage_failure", "clip(text, 300)")
        found = problems(scan_tree({"nexkit/report.py": tree}))
        key = ("nexkit/report.py", "_stage_failure", "clip")
        self.assertEqual(len(found), 1, found)
        self.assertIn(str(key), found[0])

    def test_a_quoted_with_a_size_is_not_allowed(self):
        tree = with_inserted("nexkit/autopilot.py", "unmentioned", "autopilot.quoted(x, 300)")
        found = problems(scan_tree({"nexkit/autopilot.py": tree}))
        self.assertEqual(len(found), 1, found)
        self.assertIn(str(("nexkit/autopilot.py", "unmentioned", SIZED_QUOTED)), found[0])
        keyword = ast.parse("quoted(x, size=3)")
        self.assertEqual(sum(cuts(keyword, "m.py").values()), 1)
        self.assertEqual(sum(cuts(ast.parse("quoted(x, indent=3)"), "m.py").values()), 0)

    def test_nexkit_status_has_no_short(self):
        self.assertFalse(hasattr(nexkit.status, "_short"))

    def test_a_count_that_differs_and_a_stale_entry_fail(self):
        found = scan_tree()
        key = ("nexkit/report.py", "_record", "clip")
        found[key] += 1
        self.assertEqual(len(problems(found)), 1)
        found[key] -= 1
        del found[key]
        self.assertEqual(len(problems(found)), 1)


class ScannerTests(unittest.TestCase):
    def cuts(self, source):
        return cuts(ast.parse(source), "m.py")

    def test_a_slice_joined_to_a_marker_is_found_once(self):
        for source in (
            'x[:5] + "…"',
            'f"{x[:5]}…"',
            "a + b[:3] + CUT",
            "a + b[:3].rstrip() + TITLE_CUT",
            'text = y[:3]\ntext + "[truncated]"',
            'x[:5] + (" ..." if y else "")',
        ):
            self.assertEqual(sum(self.cuts(source).values()), 1, source)

    def test_a_marker_with_no_slice_is_not_a_cut(self):
        for source in ('x + "…"', 'f"{x}…"', "x[:5] + y", "x[1] + CUT"):
            self.assertEqual(sum(self.cuts(source).values()), 0, source)

    def test_a_helper_is_found_by_its_name_and_the_function_that_calls_it(self):
        found = self.cuts(
            "class A:\n    def f(self):\n        return state.clip(x, 3) + clip_text(y)"
        )
        self.assertEqual(
            found, Counter({("m.py", "A.f", "clip"): 1, ("m.py", "A.f", "clip_text"): 1})
        )
        self.assertEqual(self.cuts("clip(x)"), Counter({("m.py", "<module>", "clip"): 1}))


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
