import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.backfill_policy_created_at import backfill, git_created_at, insert_created_at


def _manifest(name: str) -> str:
    data = {"name": name, "version": "v1", "body": "B" * 400, "metadata": {"grades": "k8"}}
    return json.dumps(data, indent=2) + "\n"


@unittest.skipUnless(shutil.which("git"), "git not installed")
class GitCreatedAtTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        self._git("init", "-q")
        (self.repo / "layer1").mkdir()
        (self.repo / "layer2").mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _git(self, *args: str, date: str = "") -> None:
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        if date:
            env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        subprocess.run(["git", *args], cwd=self.repo, env=env, check=True, capture_output=True)

    def _commit(self, date: str) -> None:
        self._git("add", "-A")
        self._git("-c", "commit.gpgsign=false", "commit", "-qm", date, date=date)

    def _write(self, rel: str, name: str) -> None:
        (self.repo / rel).write_text(_manifest(name), encoding="utf-8")

    def test_rename_and_move_keep_original_date(self) -> None:
        self._write("layer1/orig.json", "orig")
        self._commit("2026-01-01T00:00:00Z")
        self._git("mv", "layer1/orig.json", "layer1/renamed.json")
        self._commit("2026-02-01T00:00:00Z")
        self._git("mv", "layer1/renamed.json", "layer2/renamed.json")
        self._commit("2026-03-01T00:00:00Z")

        self.assertEqual(git_created_at(self.repo / "layer2/renamed.json"), "2026-01-01T00:00:00+00:00")

    def test_copy_starts_a_new_policy(self) -> None:
        self._write("layer1/source.json", "source")
        self._commit("2026-01-01T00:00:00Z")
        shutil.copy(self.repo / "layer1/source.json", self.repo / "layer1/copy.json")
        self._commit("2026-04-01T00:00:00Z")

        self.assertEqual(git_created_at(self.repo / "layer1/copy.json"), "2026-04-01T00:00:00+00:00")

    def test_recreated_after_delete_uses_recreation(self) -> None:
        self._write("layer1/other.json", "other")
        self._write("layer1/gone.json", "gone")
        self._commit("2026-01-01T00:00:00Z")
        self._git("rm", "-q", "layer1/gone.json")
        self._commit("2026-05-01T00:00:00Z")
        self._write("layer1/gone.json", "gone")
        self._commit("2026-06-01T00:00:00Z")

        self.assertEqual(git_created_at(self.repo / "layer1/gone.json"), "2026-06-01T00:00:00+00:00")

    def test_untracked_manifest_is_reported_not_guessed(self) -> None:
        self._write("layer1/tracked.json", "tracked")
        self._commit("2026-01-01T00:00:00Z")
        self._write("layer1/new.json", "new")

        with contextlib.redirect_stdout(io.StringIO()):
            problems = backfill([self.repo], dry_run=True)

        self.assertEqual(len(problems), 1)
        self.assertIn("new.json", problems[0])


class InsertCreatedAtTests(unittest.TestCase):
    def test_keeps_hand_formatting(self) -> None:
        text = '{\n  "name": "x",\n  "metadata": {\n    "m": {"a": 1}\n  }\n}\n'
        updated = insert_created_at(text, "2026-01-01T00:00:00+00:00")

        self.assertEqual(
            updated,
            '{\n  "name": "x",\n  "metadata": {\n    "created_at": "2026-01-01T00:00:00+00:00",\n'
            '    "m": {"a": 1}\n  }\n}\n',
        )

    def test_empty_metadata(self) -> None:
        updated = insert_created_at('{\n  "metadata": {}\n}\n', "2026-01-01T00:00:00+00:00")

        self.assertEqual(json.loads(updated), {"metadata": {"created_at": "2026-01-01T00:00:00+00:00"}})


if __name__ == "__main__":
    unittest.main()
