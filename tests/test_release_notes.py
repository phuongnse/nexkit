import contextlib
import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import nexkit

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "release_notes", ROOT / "scripts" / "release_notes.py"
)
release_notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_notes)

CHANGELOG = """# Changelog

## 2.0.0

- New `cache` key. See [Caches](docs/configuration.md#caches) and the
  [README](https://github.com/phuongnse/nexkit#readme).

### Upgrade

- Rename the settings:

  ```json
  "fix": {"max_auto_rounds": 2}
  ```

- Add the `schedule` trigger.

## 1.0.0

- First release.
"""


class ReleaseNotesTests(unittest.TestCase):
    def test_the_upgrade_steps_go_between_the_refs_and_doctor(self):
        text = release_notes.notes("2.0.0", CHANGELOG)
        changes, upgrade = text.split("## Upgrade\n\n")
        upgrade, install = upgrade.split("## Install\n\n")
        self.assertEqual(
            changes,
            "- New `cache` key. See [Caches]"
            "(https://github.com/phuongnse/nexkit/blob/v2.0.0/docs/configuration.md#caches) "
            "and the\n  [README](https://github.com/phuongnse/nexkit#readme).\n\n",
        )
        self.assertEqual(
            upgrade,
            "1. In `.github/workflows/nexkit.yml`, change each ref of NexKit to `v2.0.0`: the "
            "`uses:` refs of the `nexkit` and `item` jobs, and `nexkit_ref`. Or run `nexkit init "
            "--force --kit-ref v2.0.0` and restore your config.\n"
            "2. Rename the settings:\n\n"
            "   ```json\n"
            '   "fix": {"max_auto_rounds": 2}\n'
            "   ```\n"
            "3. Add the `schedule` trigger.\n"
            "4. Run `nexkit doctor`.\n\n",
        )
        self.assertIn("/plugin install nexkit@nexkit", install)
        self.assertIn(
            "https://github.com/phuongnse/nexkit/blob/v2.0.0/docs/setup.md#set-up-by-hand",
            install,
        )
        self.assertNotIn("1.0.0", text)

    def test_a_prerelease_has_its_version_s_entry_at_its_own_tag(self):
        text = release_notes.notes("2.0.0-rc.3", CHANGELOG)
        self.assertEqual(
            text, release_notes.notes("2.0.0", CHANGELOG).replace("v2.0.0", "v2.0.0-rc.3")
        )
        self.assertIn("blob/v2.0.0-rc.3/docs/configuration.md#caches", text)
        self.assertIn("change each ref of NexKit to `v2.0.0-rc.3`", text)
        with self.assertRaisesRegex(release_notes.NotesError, "no entry for 2.0.0-rc.0"):
            release_notes.notes("2.0.0-rc.0", CHANGELOG)

    def test_an_entry_without_upgrade_steps_changes_nothing_else(self):
        text = release_notes.notes("1.0.0", CHANGELOG)
        self.assertIn("2. Run `nexkit doctor`.\n\nThe configuration and the caller's", text)

    def test_errors(self):
        with self.assertRaisesRegex(release_notes.NotesError, "no entry for 9.9.9"):
            release_notes.notes("9.9.9", CHANGELOG)
        broken = CHANGELOG.replace("- Rename the settings:", "Rename the settings:")
        with self.assertRaisesRegex(release_notes.NotesError, "must be a list"):
            release_notes.notes("2.0.0", broken)

    def test_the_current_version_has_notes(self):
        text = release_notes.notes(nexkit.__version__, release_notes.CHANGELOG.read_text())
        self.assertIn("## Upgrade\n", text)
        self.assertIn("## Install\n", text)
        self.assertNotRegex(text, r"\]\((?!https?://|#)")


def git(cwd, *args):
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class MissingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "a@example.com")
        git(self.repo, "config", "user.name", "A")
        self.shas = {}
        for name, subject, tag in [
            ("a", "a (#1)", "v1.0.0"),
            ("b", "b (#2)", "v1.1.0"),
            ("c", "c (#10)", None),
            ("d", "d (#12) (#15)", None),
            ("e", "e no number", None),
            ("f", "f (#30)", None),
            ("g", "g (#40)", "v2.0.0"),
        ]:
            git(self.repo, "commit", "--allow-empty", "-q", "-m", subject)
            self.shas[name] = git(self.repo, "rev-parse", "--short", "HEAD")
            if tag:
                git(self.repo, "tag", tag)
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    def line(self, name, subject):
        return f"{self.shas[name]} {subject}"

    def text(self, cites, version="1.2.0"):
        return f"# Changelog\n\n## {version}\n\n- Changes {cites}.\n\n## 1.0.0\n\n- First.\n"

    def test_it_lists_the_commits_the_entry_leaves_out_oldest_first(self):
        found = release_notes.missing("1.2.0", self.text("(#15, #10 to #20)"), cwd=self.repo)
        self.assertEqual(
            found,
            [self.line("e", "e no number"), self.line("f", "f (#30)"), self.line("g", "g (#40)")],
        )

    def test_a_commit_with_two_numbers_is_covered_by_either(self):
        for cites in ("#12", "#15"):
            found = release_notes.missing("1.2.0", self.text(cites), cwd=self.repo)
            self.assertNotIn(self.line("d", "d (#12) (#15)"), found)
        found = release_notes.missing("1.2.0", self.text("#13"), cwd=self.repo)
        self.assertIn(self.line("d", "d (#12) (#15)"), found)

    def test_a_number_strictly_inside_a_range_counts_as_cited(self):
        # `#10` and `#12` are written nowhere in the entry, only between its range's ends.
        found = release_notes.missing("1.2.0", self.text("(#9 to #13)"), cwd=self.repo)
        self.assertNotIn(self.line("c", "c (#10)"), found)
        self.assertNotIn(self.line("d", "d (#12) (#15)"), found)
        found = release_notes.missing("1.2.0", self.text("(#11 to #13)"), cwd=self.repo)
        self.assertIn(self.line("c", "c (#10)"), found)
        self.assertNotIn(self.line("d", "d (#12) (#15)"), found)

    def test_nothing_is_missing_when_the_entry_cites_every_commit(self):
        git(self.repo, "commit", "--allow-empty", "-q", "-m", "h (#50)")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        found = release_notes.missing("2.1.0", self.text("#50", "2.1.0"), cwd=self.repo)
        self.assertEqual(found, [])
        self.assertEqual(release_notes.previous_tag("2.1.0", self.repo), "v2.0.0")

    def test_a_number_in_the_body_counts_as_cited(self):
        # A squash merge names its issue only in the body; the subject names the pull request.
        git(
            self.repo,
            "commit",
            "--allow-empty",
            "-q",
            "-m",
            "h (#50)",
            "-m",
            "* h (#45)\n* Address feedback on #50",
        )
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.shas["h"] = git(self.repo, "rev-parse", "--short", "HEAD")
        for cites in ("#50", "#45"):
            found = release_notes.missing("2.1.0", self.text(cites, "2.1.0"), cwd=self.repo)
            self.assertNotIn(self.line("h", "h (#50)"), found)
        found = release_notes.missing("2.1.0", self.text("#46", "2.1.0"), cwd=self.repo)
        self.assertEqual(found, [self.line("h", "h (#50)")])

    def test_the_tag_below_the_version_is_chosen_and_higher_tags_are_ignored(self):
        self.assertEqual(release_notes.previous_tag("1.2.0", self.repo), "v1.1.0")
        found = release_notes.missing("1.1.0", self.text("", "1.1.0"), cwd=self.repo)
        self.assertEqual(found[0], self.line("b", "b (#2)"))
        self.assertEqual(len(found), 6)

    def test_errors_name_what_is_missing(self):
        with self.assertRaisesRegex(release_notes.NotesError, "no entry for 1.3.0"):
            release_notes.missing("1.3.0", self.text("#1"), cwd=self.repo)
        with self.assertRaisesRegex(release_notes.NotesError, "No release tag vA.B.C below v1.0.0"):
            release_notes.missing("1.0.0", self.text("#1", "1.0.0"), cwd=self.repo)

    def test_a_repository_with_only_a_higher_tag_has_no_tag_below(self):
        git(self.repo, "tag", "-d", "v1.0.0", "v1.1.0", "v2.0.0")
        git(self.repo, "tag", "v3.0.0")
        with self.assertRaisesRegex(release_notes.NotesError, "No release tag vA.B.C below v1.2.0"):
            release_notes.missing("1.2.0", self.text("#1"), cwd=self.repo)

    def test_main_turns_an_error_into_an_exit(self):
        with mock.patch.object(release_notes, "missing", side_effect=release_notes.NotesError("x")):
            with self.assertRaises(SystemExit):
                release_notes.main(["--missing", "1.2.0"])


ENTRY = (
    "# Changelog\n\n## 1.1.0\n\n- {item} (#10, #11{more}).\n\n{comment}\n\n## 1.0.0\n\n- First.\n"
)


class NotesAtTests(unittest.TestCase):
    """The notes of a commit that only `origin` has, read through git with the checkout apart."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.upstream = Path(tmp.name) / "upstream"
        self.clone = Path(tmp.name) / "clone"
        self.upstream.mkdir()
        git(self.upstream, "init", "-q", "-b", "main")
        git(self.upstream, "config", "user.email", "a@example.com")
        git(self.upstream, "config", "user.name", "A")
        self.init = self.commit("init (#1)", ENTRY.format(item="Old", more="", comment=""), "1.0.0")
        git(self.upstream, "tag", "v1.0.0")
        self.a = self.commit("a (#10)")
        self.b = self.commit("b (#11)")
        self.e = self.commit("e no number")
        self.left_out = f"<!-- Left out: #99, {self.e[:7]} -->"
        self.rc1 = self.release("1.1.0-rc.1", "First", "")
        git(self.upstream, "tag", "v1.1.0-rc.1")
        git(self.upstream.parent, "clone", "-q", str(self.upstream), str(self.clone))
        git(self.clone, "config", "user.email", "a@example.com")
        git(self.clone, "config", "user.name", "A")
        # Upstream moves on after the clone: only the fetch reaches these commits.
        self.c = self.commit("c (#12)")
        self.rc2 = self.release("1.1.0-rc.2", "Second", ", #12")
        (self.clone / "CHANGELOG.md").write_text("## 1.1.0\n\n- Checkout.\n")

    def commit(self, subject, changelog=None, version=None):
        for path, text in [
            ("CHANGELOG.md", changelog),
            ("nexkit/__init__.py", version and f'__version__ = "{version}"\n'),
        ]:
            if text is not None:
                (self.upstream / path).parent.mkdir(exist_ok=True)
                (self.upstream / path).write_text(text)
                git(self.upstream, "add", path)
        git(self.upstream, "commit", "--allow-empty", "-q", "-m", subject)
        return git(self.upstream, "rev-parse", "HEAD")

    def release(self, name, item, more):
        text = ENTRY.format(item=item, more=more, comment=self.left_out)
        return self.commit(f"release {name} (#20)", text, "1.1.0")

    def test_the_notes_come_from_the_entry_at_the_commit_not_the_checkout(self):
        with self.assertRaises(subprocess.CalledProcessError):
            git(self.clone, "cat-file", "-e", self.rc2)
        text = release_notes.notes_at("1.1.0-rc.2", self.rc2, self.clone)
        self.assertIn("- Second (#10, #11, #12).", text)
        self.assertNotIn("Checkout", text)
        self.assertIn("change each ref of NexKit to `v1.1.0-rc.2`", text)
        first = release_notes.notes_at("1.1.0-rc.1", self.rc1, self.clone)
        self.assertIn("- First (#10, #11).", first)

    def test_without_at_the_tag_of_the_version_is_used(self):
        text = release_notes.notes_at("1.1.0-rc.1", cwd=self.clone)
        self.assertIn("- First (#10, #11).", text)
        self.assertNotIn("Checkout", text)

    def test_without_at_a_version_with_no_tag_asks_for_at(self):
        with self.assertRaisesRegex(release_notes.NotesError, "No tag v1.1.0; pass --at"):
            release_notes.notes_at("1.1.0", cwd=self.clone)

    def test_a_left_out_comment_is_not_in_the_notes(self):
        text = release_notes.notes_at("1.1.0-rc.1", self.rc1, self.clone)
        self.assertNotIn("Left out", text)
        self.assertNotIn("<!--", text)
        self.assertNotIn("\n\n\n", text)

    def test_numbers_and_short_shas_of_a_left_out_comment_clear_commits(self):
        git(self.clone, "fetch", "-q", "origin")
        entry = "## 1.1.0\n\n- Item.\n\n<!-- Left out: {}-->\n\n## 1.0.0\n\n- First.\n"
        text = "# Changelog\n\n" + entry
        listed = lambda cites: release_notes.missing(  # noqa: E731
            "1.1.0", text.format(cites), self.clone, ref=self.c
        )
        self.assertEqual(
            [line.split(" ", 1)[1] for line in listed("")],
            ["a (#10)", "b (#11)", "e no number", "c (#12)"],
        )
        self.assertEqual(
            [line.split(" ", 1)[1] for line in listed(f"#10, #12, {self.e[:7]} ")],
            ["b (#11)"],
        )
        # A hex word outside the comment clears nothing.
        outside = text.format("").replace("- Item.", f"- Item {self.a[:7]}.")
        found = release_notes.missing("1.1.0", outside, self.clone, ref=self.c)
        self.assertIn("a (#10)", found[0])

    def test_a_commit_that_changes_the_changelog_is_never_listed(self):
        git(self.clone, "fetch", "-q", "origin")
        text = ENTRY.format(item="Bare", more="", comment="").replace("#10, #11", "")
        found = release_notes.missing("1.1.0", text, self.clone, ref=self.rc2)
        subjects = [line.split(" ", 1)[1] for line in found]
        self.assertEqual(subjects, ["a (#10)", "b (#11)", "e no number", "c (#12)"])

    def test_notes_are_refused_while_a_commit_is_missing_from_the_entry(self):
        late = self.commit("late (#13)")
        with self.assertRaises(release_notes.NotesError) as raised:
            release_notes.notes_at("1.1.0-rc.2", late, self.clone)
        message = str(raised.exception)
        self.assertIn(f"{late[:7]} late (#13)", message)
        self.assertNotIn("c (#12)", message)
        self.assertIn("Left out", message)

    def test_notes_are_refused_when_the_version_at_the_commit_is_another(self):
        with self.assertRaisesRegex(release_notes.NotesError, "has version 1.0.0, not 1.1.0"):
            release_notes.notes_at("1.1.0-rc.1", self.a, self.clone)

    def test_main_prints_the_notes_and_the_missing_commits_at_a_commit(self):
        late = self.commit("late (#13)")
        with mock.patch.object(release_notes, "ROOT", self.clone):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                release_notes.main(["1.1.0-rc.2", "--at", self.rc2])
            self.assertIn("- Second (#10, #11, #12).", out.getvalue())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                release_notes.main(["--missing", "1.1.0-rc.2", "--at", late])
            self.assertEqual(out.getvalue(), f"{late[:7]} late (#13)\n")
            with self.assertRaisesRegex(SystemExit, "late"):
                release_notes.main(["1.1.0-rc.2", "--at", late])


if __name__ == "__main__":
    unittest.main()
