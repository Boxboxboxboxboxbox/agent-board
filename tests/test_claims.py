"""Tests for file-claim rules: short leases, auto-release and Freebuff auto-claim."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server as board  # noqa: E402


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def active_claims(project: str) -> list[dict]:
    return board._read(lambda con: board._active_claims(con, project)) or []


class ClaimRulesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ab-claims-")
        self.home = Path(self._tmp.name)
        self._saved = (board.HOME, board.DB_PATH, board.LOG_PATH)
        board.HOME = self.home
        board.DB_PATH = self.home / "board.db"
        board.LOG_PATH = self.home / "server.log"
        board.init_db()
        board.create_project({"id": "proj", "name": "Proj", "root_path": str(self.home)})
        board.create_project({"id": "other", "name": "Other", "root_path": str(self.home)})
        for author in ("human", "worker", "other"):
            board.board_join({"room": "room1", "author": author, "project": "proj"})
        board.board_join({"room": "room2", "author": "worker", "project": "other"})

    def tearDown(self):
        board.HOME, board.DB_PATH, board.LOG_PATH = self._saved
        self._tmp.cleanup()

    def post_task(self) -> int:
        _, payload = board.board_post(
            {"room": "room1", "author": "human", "kind": "task", "body": "fix the bug"}
        )
        return payload["seq"]

    def test_default_ttl_and_prompt_rules(self):
        self.assertEqual(board.CLAIM_TTL_DEFAULT, 600)
        self.assertIn("claim a file only right before you edit it", board.INSTRUCTIONS)
        self.assertIn("claim a file only right before you edit it", board.OWNED_INSTRUCTIONS)
        self.assertIn("never claim files for later work", board.INSTRUCTIONS)
        self.assertIn("answering or releasing a task releases your claims", board.INSTRUCTIONS)
        _, payload = board.board_claim(
            {"room": "room1", "author": "worker", "paths": ["src/a.py"]}
        )
        self.assertTrue(payload["granted"])
        claim = payload["claims"][0]
        self.assertAlmostEqual(
            (parse_iso(claim["expires_at"]) - parse_iso(claim["claimed_at"])).total_seconds(),
            600,
            delta=5,
        )

    def test_answering_task_releases_claims_in_project_only(self):
        task_seq = self.post_task()
        board.board_claim_task({"room": "room1", "author": "worker", "seq": task_seq})
        board.board_claim({"room": "room1", "author": "worker", "paths": ["src/a.py"]})
        board.board_claim({"room": "room2", "author": "worker", "paths": ["src/other.py"]})
        _, payload = board.board_post(
            {
                "room": "room1",
                "author": "worker",
                "kind": "answer",
                "reply_to": task_seq,
                "body": "done",
            }
        )
        self.assertEqual(payload["released_claims"], ["src/a.py"])
        self.assertEqual(active_claims("proj"), [])
        self.assertEqual([c["path"] for c in active_claims("other")], ["src/other.py"])

    def test_human_answer_releases_task_owner_claims(self):
        task_seq = self.post_task()
        board.board_claim_task({"room": "room1", "author": "worker", "seq": task_seq})
        board.board_claim({"room": "room1", "author": "worker", "paths": ["src/a.py"]})
        _, payload = board.board_post(
            {
                "room": "room1",
                "author": "human",
                "kind": "answer",
                "reply_to": task_seq,
                "body": "done by hand",
            }
        )
        self.assertEqual(payload["released_claims"], ["src/a.py"])
        self.assertEqual(active_claims("proj"), [])

    def test_release_task_releases_previous_holder_claims(self):
        task_seq = self.post_task()
        board.board_claim_task({"room": "room1", "author": "worker", "seq": task_seq})
        board.board_claim({"room": "room1", "author": "worker", "paths": ["src/a.py"]})
        board.board_claim({"room": "room1", "author": "other", "paths": ["docs/b.md"]})
        _, payload = board.board_release_task(
            {"room": "room1", "author": "human", "seq": task_seq}
        )
        self.assertTrue(payload["released"])
        self.assertEqual(payload["released_claims"], ["src/a.py"])
        self.assertEqual([c["path"] for c in active_claims("proj")], ["docs/b.md"])

    def test_human_can_release_another_authors_claim(self):
        board.board_claim({"room": "room1", "author": "worker", "paths": ["src/a.py", "docs/b.md"]})
        board.board_claim({"room": "room1", "author": "other", "paths": ["docs/c.md"]})
        text, payload = board.board_release(
            {"room": "room1", "author": "human", "holder": "worker", "paths": ["src/a.py"]}
        )
        self.assertEqual(payload["released"], ["src/a.py"])
        self.assertEqual(payload["holder"], "worker")
        self.assertIn("released 1 claim(s) of worker", text)
        self.assertEqual(
            sorted(c["path"] for c in active_claims("proj")), ["docs/b.md", "docs/c.md"]
        )
        _, payload = board.board_release({"room": "room1", "author": "human", "holder": "worker"})
        self.assertEqual(payload["released"], ["docs/b.md"])
        self.assertEqual([c["path"] for c in active_claims("proj")], ["docs/c.md"])

    def test_agent_cannot_release_another_authors_claim(self):
        board.board_claim({"room": "room1", "author": "worker", "paths": ["src/a.py"]})
        with self.assertRaises(board.BoardError):
            board.board_release({"room": "room1", "author": "other", "holder": "worker", "paths": ["src/a.py"]})
        self.assertEqual([c["path"] for c in active_claims("proj")], ["src/a.py"])

    def test_status_offline_releases_claims(self):
        board.board_claim({"room": "room1", "author": "worker", "paths": ["src/a.py"]})
        board.board_claim({"room": "room1", "author": "other", "paths": ["docs/b.md"]})
        _, payload = board.board_post(
            {"room": "room1", "author": "worker", "kind": "status", "body": "offline"}
        )
        self.assertEqual(payload["released_claims"], ["src/a.py"])
        self.assertEqual([c["path"] for c in active_claims("proj")], ["docs/b.md"])


class FreebuffAutoClaimTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ab-hook-claims-")
        self.home = Path(self._tmp.name)
        self._saved = (board.HOME, board.DB_PATH, board.LOG_PATH)
        board.HOME = self.home
        board.DB_PATH = self.home / "board.db"
        board.LOG_PATH = self.home / "server.log"
        board.init_db()
        self.repo = self.home / "repo"
        self.repo.mkdir()
        (self.repo / ".agent-board.json").write_text(
            json.dumps({"room": "room1", "project": "proj", "author": "me"}),
            encoding="utf-8",
        )
        board.create_project({"id": "proj", "name": "Proj", "root_path": str(self.repo)})
        board.board_join({"room": "room1", "author": "me", "project": "proj"})
        board.board_join({"room": "room1", "author": "other", "project": "proj"})

    def tearDown(self):
        board.HOME, board.DB_PATH, board.LOG_PATH = self._saved
        self._tmp.cleanup()

    def run_hook(self, args, event, cwd=None):
        env = dict(os.environ)
        env["AGENT_BOARD_HOME"] = str(self.home)
        for name in (
            "AGENT_BOARD_DB",
            "AGENT_BOARD_AUTHOR",
            "AGENT_BOARD_ROOM",
            "AGENT_BOARD_PROJECT",
            "AGENT_BOARD_SESSION",
            "AGENT_BOARD_HANDLE",
        ):
            env.pop(name, None)
        return subprocess.run(
            [sys.executable, str(ROOT / "client" / "hook.py"), *args],
            input=json.dumps(event),
            text=True,
            capture_output=True,
            cwd=str(cwd or self.repo),
            env=env,
            timeout=30,
        )

    def edit_event(self, path, tool="Write", event="PreToolUse"):
        return {
            "hook_event_name": event,
            "tool_name": tool,
            "tool_input": {"path": path, "file_path": path},
            "cwd": str(self.repo),
        }

    def test_guard_auto_claims_touched_file_with_short_lease(self):
        result = self.run_hook(
            ["tool", "--client", "freebuff", "--guard"], self.edit_event("src/a.py")
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        claims = active_claims("proj")
        self.assertEqual([(c["path"], c["author"], c["reason"]) for c in claims],
                         [("src/a.py", "me", "editing")])
        self.assertAlmostEqual(
            (parse_iso(claims[0]["expires_at"]) - parse_iso(claims[0]["claimed_at"])).total_seconds(),
            180,
            delta=5,
        )

    def test_guard_blocks_claim_of_another_agent_without_claiming(self):
        board.board_claim(
            {"room": "room1", "author": "other", "paths": ["src/b.py"], "reason": "refactor"}
        )
        result = self.run_hook(
            ["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py")
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("@other", result.stderr)
        self.assertIn("refactor", result.stderr)
        mine = [c for c in active_claims("proj") if c["author"] == "me"]
        self.assertEqual(mine, [])

    def test_guard_off_does_not_auto_claim(self):
        board.update_hook_features({"freebuff_guard": False})
        result = self.run_hook(
            ["tool", "--client", "freebuff", "--guard"], self.edit_event("src/c.py")
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(active_claims("proj"), [])

    def test_touch_renews_edit_claim(self):
        self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/a.py"))
        old = "2000-01-01T00:00:00Z"
        board._write(
            lambda con: con.execute(
                "UPDATE claims SET expires_at = ? WHERE project = 'proj' AND author = 'me'",
                (old,),
            )
        )
        result = self.run_hook(
            ["tool", "--client", "freebuff", "--touch"],
            self.edit_event("src/a.py", event="PostToolUse"),
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        claim = active_claims("proj")[0]
        self.assertGreater(claim["expires_at"], old)
        self.assertAlmostEqual(
            (parse_iso(claim["expires_at"]) - parse_iso(board._now_iso())).total_seconds(),
            180,
            delta=10,
        )

    def test_touch_off_does_not_renew_claim(self):
        self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/a.py"))
        old = "2000-01-01T00:00:00Z"
        board._write(
            lambda con: con.execute(
                "UPDATE claims SET expires_at = ? WHERE project = 'proj' AND author = 'me'",
                (old,),
            )
        )
        board.update_hook_features({"freebuff_touch": False})
        result = self.run_hook(
            ["tool", "--client", "freebuff", "--touch"],
            self.edit_event("src/a.py", event="PostToolUse"),
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        claim = board._read(
            lambda con: con.execute(
                "SELECT expires_at FROM claims WHERE project = 'proj' AND author = 'me'"
            ).fetchone()
        )
        self.assertEqual(claim["expires_at"], old)


class TaskProgressTest(unittest.TestCase):
    """Task todo checklists and percent done reported by the task holder."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ab-progress-")
        self.home = Path(self._tmp.name)
        self._saved = (board.HOME, board.DB_PATH, board.LOG_PATH)
        board.HOME = self.home
        board.DB_PATH = self.home / "board.db"
        board.LOG_PATH = self.home / "server.log"
        board.init_db()
        board.create_project({"id": "proj", "name": "Proj", "root_path": str(self.home)})
        for author in ("human", "worker", "other"):
            board.board_join({"room": "room1", "author": author, "project": "proj"})

    def tearDown(self):
        board.HOME, board.DB_PATH, board.LOG_PATH = self._saved
        self._tmp.cleanup()

    def post_task(self) -> int:
        _, payload = board.board_post(
            {"room": "room1", "author": "human", "kind": "task", "body": "fix the bug"}
        )
        return payload["seq"]

    def task_row(self, seq: int) -> dict:
        _, payload = board.board_tasks({"room": "room1"})
        return next(task for task in payload["tasks"] if task["seq"] == seq)

    def test_claim_with_todos_and_check_items_off(self):
        seq = self.post_task()
        _, claim = board.board_claim_task(
            {
                "room": "room1",
                "author": "worker",
                "seq": seq,
                "todos": ["read the code", "fix the bug", "run the tests"],
            }
        )
        self.assertEqual([todo["text"] for todo in claim["todos"]], ["read the code", "fix the bug", "run the tests"])
        self.assertEqual([todo["done"] for todo in claim["todos"]], [False, False, False])
        self.assertEqual(claim["percent"], 0)

        text, progress = board.board_task_progress(
            {"room": "room1", "author": "worker", "seq": seq, "done": [1]}
        )
        self.assertEqual([todo["done"] for todo in progress["todos"]], [True, False, False])
        self.assertEqual(progress["percent"], 33)
        self.assertIn("[x] 1. read the code", text)
        self.assertIn("[ ] 2. fix the bug", text)
        self.assertTrue(progress["progress_at"])

        _, explicit = board.board_task_progress(
            {"room": "room1", "author": "worker", "seq": seq, "percent": 60}
        )
        self.assertEqual(explicit["percent"], 60)
        self.assertEqual([todo["done"] for todo in explicit["todos"]], [True, False, False])

        _, added = board.board_task_progress(
            {"room": "room1", "author": "worker", "seq": seq, "add": ["update docs"], "done": [2], "undone": [1]}
        )
        self.assertEqual(len(added["todos"]), 4)
        self.assertEqual(added["todos"][0]["done"], False)
        self.assertEqual(added["todos"][1]["done"], True)
        self.assertEqual(added["todos"][3]["text"], "update docs")
        self.assertEqual(added["percent"], 25)  # derived from the checked share when percent is omitted

        task = self.task_row(seq)
        self.assertEqual(task["percent"], 25)
        self.assertEqual(len(task["todos"]), 4)
        text, tasks = board.board_tasks({"room": "room1"})
        self.assertIn("1/4 todos, 25% done", text)
        self.assertIn("[x] 2. fix the bug", text)

    def test_progress_requires_the_holder(self):
        seq = self.post_task()
        with self.assertRaisesRegex(board.BoardError, "not claimed"):
            board.board_task_progress({"room": "room1", "author": "worker", "seq": seq, "percent": 10})
        board.board_claim_task(
            {"room": "room1", "author": "worker", "seq": seq, "todos": ["a", "b"]}
        )
        with self.assertRaisesRegex(board.BoardError, "claimed by worker, not other"):
            board.board_task_progress({"room": "room1", "author": "other", "seq": seq, "done": [1]})
        with self.assertRaisesRegex(board.BoardError, "claimed by worker, not human"):
            board.board_task_progress({"room": "room1", "author": "human", "seq": seq, "percent": 50})
        # claiming again with todos updates progress on your own claim
        _, updated = board.board_claim_task(
            {"room": "room1", "author": "worker", "seq": seq, "todos": ["a", "b", "c"]}
        )
        self.assertEqual(len(updated["todos"]), 3)
        self.assertEqual(updated["percent"], 0)

    def test_progress_argument_checks(self):
        seq = self.post_task()
        board.board_claim_task(
            {"room": "room1", "author": "worker", "seq": seq, "todos": ["a", "b"]}
        )
        with self.assertRaisesRegex(board.BoardError, "todo 3 does not exist"):
            board.board_task_progress({"room": "room1", "author": "worker", "seq": seq, "done": [3]})
        with self.assertRaisesRegex(board.BoardError, "between 0 and 100"):
            board.board_task_progress({"room": "room1", "author": "worker", "seq": seq, "percent": 120})
        with self.assertRaisesRegex(board.BoardError, "nothing to update"):
            board.board_task_progress({"room": "room1", "author": "worker", "seq": seq})

    def test_release_and_unmark_clear_progress(self):
        seq = self.post_task()
        board.board_claim_task(
            {"room": "room1", "author": "worker", "seq": seq, "todos": ["a", "b"]}
        )
        board.board_task_progress({"room": "room1", "author": "worker", "seq": seq, "done": [1], "percent": 50})
        _, released = board.board_release_task({"room": "room1", "author": "worker", "seq": seq})
        self.assertEqual(released["task"]["todos"], [])
        self.assertIsNone(released["task"]["percent"])
        self.assertIsNone(released["task"]["progress_at"])

        board.board_claim_task(
            {"room": "room1", "author": "worker", "seq": seq, "todos": ["a"]}
        )
        board.board_task_progress({"room": "room1", "author": "worker", "seq": seq, "done": [1]})
        board.board_post(
            {"room": "room1", "author": "worker", "kind": "answer", "reply_to": seq, "body": "done"}
        )
        _, reopened = board.board_unmark_task({"room": "room1", "author": "human", "seq": seq})
        self.assertTrue(reopened["unmarked"])
        self.assertEqual(reopened["task"]["todos"], [])
        self.assertIsNone(reopened["task"]["percent"])


if __name__ == "__main__":
    unittest.main()
