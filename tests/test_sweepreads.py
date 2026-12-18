"""A sweep loads the saved reads of an earlier sweep only from a run that ran no repository code."""

import io
import json
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from nexkit import sweepreads
from nexkit.github import GitHubError

from .support import FakeGitHub

WORKFLOW = "nexkit.yml"
READS = {"version": 1, "repository": "acme/app", "reads": {}, "memo": {}}


def zipped(members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return out.getvalue()


def job(name, conclusion):
    return {"name": name, "conclusion": conclusion}


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeGitHub()
        self.fake.named_artifacts[sweepreads.ARTIFACT] = [
            {
                "id": 7,
                "expired": False,
                "created_at": "2026-12-18T01:00:00Z",
                "size_in_bytes": 100,
                "workflow_run": {"id": 900, "head_branch": "main"},
            }
        ]
        self.fake.runs[900] = {
            "id": 900,
            "path": f".github/workflows/{WORKFLOW}",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_repository": {"full_name": "acme/app"},
            "run_attempt": 1,
        }
        self.fake.jobs[900] = [
            job("item", "success"),
            job("nexkit / route", "success"),
            job("nexkit / maintain", "success"),
            job("nexkit / agent", "skipped"),
            job("nexkit / finish", "success"),
        ]
        self.fake.zips[7] = zipped({sweepreads.FILE: json.dumps(READS)})

    def artifact(self):
        return self.fake.named_artifacts[sweepreads.ARTIFACT][0]

    def load(self):
        return sweepreads.load(self.fake, WORKFLOW, "main")

    def refused(self, why=None):
        line = self.load()
        self.assertEqual(self.fake.loaded_reads, [], line)
        self.assertIn("Did not load the saved reads of run 900", line)
        self.assertIn("The sweep reads everything.", line)
        if why:
            self.assertIn(why, line)
        return line

    def test_an_accepted_artifact_is_downloaded_and_loaded(self):
        line = self.load()
        self.assertEqual(self.fake.loaded_reads, [READS])
        self.assertEqual(line, "Loaded the saved reads of sweep run 900.")

    def test_the_newest_unexpired_artifact_is_the_one_considered(self):
        old = {**self.artifact(), "id": 5, "created_at": "2026-12-17T01:00:00Z"}
        gone = {**self.artifact(), "id": 9, "created_at": "2026-12-19T01:00:00Z", "expired": True}
        self.fake.named_artifacts[sweepreads.ARTIFACT] = [old, gone, self.artifact()]
        self.fake.zips[5] = zipped({sweepreads.FILE: "{}"})
        self.load()
        self.assertEqual(self.fake.loaded_reads, [READS])

    def test_no_artifact_is_a_line(self):
        self.fake.named_artifacts.clear()
        self.assertIn("No saved reads", self.load())
        self.assertEqual(self.fake.loaded_reads, [])

    def test_an_expired_artifact_is_not_loaded(self):
        self.artifact()["expired"] = True
        self.assertIn("No saved reads", self.load())
        self.assertEqual(self.fake.loaded_reads, [])

    def test_a_run_of_another_workflow_is_refused(self):
        self.fake.runs[900]["path"] = ".github/workflows/other.yml@refs/heads/main"
        self.refused("other.yml")

    def test_no_workflow_name_is_refused(self):
        self.assertIn("Did not load", sweepreads.load(self.fake, "", "main"))
        self.assertEqual(self.fake.loaded_reads, [])

    def test_the_workflow_ref_suffix_of_the_path_is_ignored(self):
        self.fake.runs[900]["path"] = f".github/workflows/{WORKFLOW}@refs/heads/main"
        self.load()
        self.assertEqual(len(self.fake.loaded_reads), 1)

    def test_an_artifact_of_another_branch_is_refused(self):
        self.artifact()["workflow_run"]["head_branch"] = "feature"
        self.refused("not made on `main`")

    def test_a_run_of_another_branch_is_refused(self):
        self.fake.runs[900]["head_branch"] = "feature"
        self.refused("did not run on `main`")

    def test_a_run_of_a_fork_is_refused(self):
        self.fake.runs[900]["head_repository"] = {"full_name": "fork/app"}
        self.refused("did not run on `main`")

    def test_a_run_started_by_another_event_is_refused(self):
        self.fake.runs[900]["event"] = "push"
        self.refused("`push`")

    def test_a_job_outside_the_trusted_ones_that_ran_is_refused(self):
        self.fake.jobs[900][3] = job("nexkit / agent", "success")
        self.refused("`agent`")

    def test_a_job_that_is_still_running_is_refused(self):
        self.fake.jobs[900][3] = job("nexkit / verify", None)
        self.refused("`verify`")

    def test_a_job_of_an_earlier_attempt_that_ran_is_refused(self):
        self.fake.runs[900]["run_attempt"] = 2
        self.fake.jobs[(900, 1)] = [job("nexkit / verify", "success")]
        self.fake.jobs[(900, 2)] = [job("nexkit / verify", "skipped")]
        self.refused("`verify`")

    def test_every_attempt_is_read(self):
        self.fake.runs[900]["run_attempt"] = 2
        self.fake.jobs[(900, 1)] = [job("nexkit / verify", "skipped")]
        self.fake.jobs[(900, 2)] = [job("nexkit / verify", "skipped")]
        self.load()
        self.assertEqual(len(self.fake.loaded_reads), 1)

    def test_a_run_of_many_attempts_is_refused(self):
        self.fake.runs[900]["run_attempt"] = sweepreads.MAX_ATTEMPTS + 1
        self.refused("attempts")

    def test_a_size_that_is_not_a_number_is_refused(self):
        self.artifact()["size_in_bytes"] = "big"
        self.refused("size")

    def test_a_zip_without_the_member_is_refused_with_a_line(self):
        self.fake.zips[7] = zipped({"other.json": "{}"})
        line = self.load()
        self.assertIn("Could not load", line)
        self.assertEqual(self.fake.loaded_reads, [])

    def test_a_member_over_the_limit_is_not_read(self):
        self.fake.zips[7] = zipped({sweepreads.FILE: "{}" + " " * 5000})
        with mock.patch("nexkit.github.DOWNLOAD_LIMIT", 1000):
            line = self.load()
        self.assertLess(len(self.fake.zips[7]), 1000)
        self.assertIn("too long", line)
        self.assertEqual(self.fake.loaded_reads, [])

    def test_a_bad_zip_is_a_line(self):
        self.fake.zips[7] = b"not a zip"
        self.assertIn("Could not load", self.load())
        self.assertEqual(self.fake.loaded_reads, [])

    def test_a_file_the_client_refuses_is_a_line(self):
        with mock.patch.object(self.fake, "load_reads", return_value=False):
            self.assertIn("not one this version reads", self.load())

    def test_the_file_is_given_to_the_client_as_a_file_that_is_removed_after(self):
        seen = []
        self.fake.load_reads = lambda path: seen.append(Path(path)) or True
        self.load()
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0].exists())

    def test_a_failed_list_is_a_line(self):
        with mock.patch.object(self.fake, "artifacts", side_effect=GitHubError(500, "boom")):
            line = self.load()
        self.assertIn("Could not load", line)
        self.assertIn("reads everything", line)

    def test_a_failed_download_is_a_line(self):
        with mock.patch.object(self.fake, "artifact_zip", side_effect=GitHubError(410, "Gone")):
            self.assertIn("Could not load", self.load())
        self.assertEqual(self.fake.loaded_reads, [])

    def test_a_missing_run_is_a_line(self):
        del self.fake.runs[900]
        self.assertIn("Could not load", self.load())


class SaveTests(unittest.TestCase):
    def test_a_saved_file_is_a_line(self):
        fake = FakeGitHub()
        with mock.patch.object(fake, "save_reads", return_value=True):
            self.assertIn("Saved", sweepreads.save(fake, "x"))

    def test_a_file_over_the_limit_is_a_line(self):
        fake = FakeGitHub()
        with mock.patch.object(fake, "save_reads", return_value=False):
            self.assertIn("longer than the limit", sweepreads.save(fake, "x"))

    def test_a_failed_write_is_a_line(self):
        fake = FakeGitHub()
        with mock.patch.object(fake, "save_reads", side_effect=OSError("disk full")):
            self.assertIn("disk full", sweepreads.save(fake, "x"))


if __name__ == "__main__":
    unittest.main()
