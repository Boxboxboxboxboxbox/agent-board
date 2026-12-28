"""Tests for the remote repository link in git status.

Run with:
    .venv/bin/python tests/test_git_remote.py -v
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import git_service  # noqa: E402


class RemoteWebUrlTest(unittest.TestCase):
    def test_converts_common_remotes(self):
        cases = {
            "https://github.com/acme/app.git": "https://github.com/acme/app",
            "https://github.com/acme/app/": "https://github.com/acme/app",
            "git@github.com:acme/app.git": "https://github.com/acme/app",
            "ssh://git@gitlab.com:2222/group/sub/app.git": "https://gitlab.com/group/sub/app",
            "git://example.com/acme/app.git": "https://example.com/acme/app",
            "http://git.local:3000/acme/app.git": "http://git.local:3000/acme/app",
            "git@ssh.dev.azure.com:v3/org/proj/app": "https://dev.azure.com/org/proj/_git/app",
            "ssh://git@ssh.github.com:443/acme/app.git": "https://github.com/acme/app",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(git_service.remote_web_url(raw), expected)

    def test_drops_credentials(self):
        for raw in (
            "https://user:secret@github.com/acme/app.git",
            "https://secret@github.com/acme/app.git",
            "https://github.com/acme/app.git?token=secret",
            "ssh://user:secret@github.com/acme/app.git",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(git_service.remote_web_url(raw), "https://github.com/acme/app")

    def test_ignores_non_web_remotes(self):
        for raw in ("", "/srv/git/app.git", "../app.git", "file:///srv/git/app.git", "C:/repos/app", "javascript://x/y"):
            with self.subTest(raw=raw):
                self.assertEqual(git_service.remote_web_url(raw), "")


class StatusRemoteTest(unittest.TestCase):
    def test_status_reports_remote(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=cwd, check=True)
            self.assertIsNone(git_service.status(cwd)["remote"])
            subprocess.run(["git", "remote", "add", "origin", "https://u:secret@github.com/acme/app.git"], cwd=cwd, check=True)
            data = git_service.status(cwd)
            self.assertEqual(data["remote"], {"name": "origin", "url": "https://github.com/acme/app"})
            self.assertNotIn("secret", repr(data))


if __name__ == "__main__":
    unittest.main()
