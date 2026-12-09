"""Git publication touches only the dashboard JSON."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.publish import ALLOWED_PUBLISH, PublishError, publish


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


class PublishTests(unittest.TestCase):
    def test_commit_is_a_no_op_when_nothing_changed_and_never_adds_other_files(self) -> None:
        with TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.email", "poller@example.com")
            _git(repo, "config", "user.name", "H66 poller test")
            _git(repo, "config", "commit.gpgsign", "false")
            data = repo / "docs" / "data"
            data.mkdir(parents=True)
            for relative in ALLOWED_PUBLISH:
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}\n", encoding="utf-8")
            (repo / "README.md").write_text("leave me alone\n", encoding="utf-8")
            _git(repo, "add", "--", ".")
            _git(repo, "commit", "-m", "base")

            self.assertEqual(publish(repo, remote="origin", branch="main", push=False), "unchanged")

            (data / "latest.json").write_text(json.dumps({"schema": 1}) + "\n", encoding="utf-8")
            (repo / "README.md").write_text("still leave me alone\n", encoding="utf-8")
            # A staged unrelated edit must not ride along.
            _git(repo, "add", "--", "README.md")
            result = publish(repo, remote="origin", branch="main", push=False)
            self.assertEqual(result, "committed")
            show = subprocess.run(
                ["git", "-C", str(repo), "show", "--name-only", "--pretty=format:", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
            )
            names = [line for line in show.stdout.splitlines() if line.strip()]
            self.assertEqual(names, ["docs/data/latest.json"])
            readme = subprocess.run(
                ["git", "-C", str(repo), "show", "HEAD:README.md"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(readme.stdout, "leave me alone\n")
            status = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("README.md", status.stdout)

            again = publish(repo, remote="origin", branch="main", push=False)
            self.assertEqual(again, "unchanged")

    def test_published_json_is_not_gitignored(self) -> None:
        repo = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            ["git", "-C", str(repo), "check-ignore", "docs/data/latest.json"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_refuses_a_path_outside_the_json(self) -> None:
        with TemporaryDirectory() as tmp:
            repo = Path(tmp)
            with self.assertRaises(PublishError):
                # Call the guard via a push attempt's path check by importing the helper
                from poller.publish import _ensure_allowlist

                _ensure_allowlist(["README.md"])


if __name__ == "__main__":
    unittest.main()
