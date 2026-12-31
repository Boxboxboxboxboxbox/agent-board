"""Tests for the /api/notifications feed.

Run with:
    .venv/bin/python -m unittest tests.test_notifications -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server as board  # noqa: E402
import webui  # noqa: E402
from tests.test_owned import MasterServiceTestCase  # noqa: E402


class FakeMasterService:
    def __init__(self, states):
        self.states = states
        self.closed = False

    def live_state(self, handle):
        state = self.states.get(handle)
        if state is None:
            return {"pending_question": None}
        return state

    def close(self):
        self.closed = True


class NotificationsTest(MasterServiceTestCase):
    def setUp(self):
        super().setUp()
        board.board_join({"room": "room1", "author": "agent-1", "project": "proj"})
        board.board_join({"room": "room1", "author": "group-2", "project": "proj"})
        self.insert_agent("master-1", "master")
        self.insert_agent("worker-1", "worker")

    # -- helpers ---------------------------------------------------------

    def insert_agent(self, handle, role, state="stopped", project="proj", room="room1"):
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, model, "
                "state, spawned_by, created_at) VALUES (?, ?, ?, ?, 'fake', 'fake-model', "
                "?, 'human', ?)",
                (handle, project, room, role, state, board._now_iso()),
            )
        )

    def insert_message(self, author, body, kind="note", reply_to=None, to_author=None):
        def work(con):
            cur = con.execute(
                "INSERT INTO messages (room, author, kind, body, reply_to, to_author, created_at) "
                "VALUES ('room1', ?, ?, ?, ?, ?, ?)",
                (author, kind, body, reply_to, to_author, board._now_iso()),
            )
            return int(cur.lastrowid)

        return board._write(work)

    def insert_turn(self, handle, role, text):
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_turns (handle, at, role, source, text) "
                "VALUES (?, ?, ?, NULL, ?)",
                (handle, board._now_iso(), role, text),
            )
        )

    # -- tests -----------------------------------------------------------

    def test_baseline_returns_cursors_without_old_items(self):
        self.insert_message("agent-1", "old @human mention")
        self.insert_turn("master-1", "assistant", "old master reply")
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/notifications")
            self.assertEqual(status, 200, data)
            self.assertTrue(data["ok"])
            self.assertEqual(data["items"], [])
            self.assertEqual(data["questions"], [])
            self.assertGreaterEqual(data["seq"], 1)
            self.assertGreaterEqual(data["turn"], 1)
            # The state payload no longer carries notifications.
            status, state = self.http_request(base, "GET", "/api/state?room=room1")
            self.assertEqual(status, 200, state)
            self.assertNotIn("notifications", state)
            # Polling from the returned cursors stays empty.
            status, again = self.http_request(
                base,
                "GET",
                f"/api/notifications?since={data['seq']}&turn={data['turn']}",
            )
            self.assertEqual(status, 200, again)
            self.assertEqual(again["items"], [])
            # Invalid cursors fall back to the baseline.
            status, bad = self.http_request(
                base, "GET", "/api/notifications?since=nope&turn=nope"
            )
            self.assertEqual(status, 200, bad)
            self.assertEqual(bad["items"], [])
            status, _ = self.http_request(base, "POST", "/api/notifications", {})
            self.assertEqual(status, 405)

    def test_mention_direct_and_master_reply_reasons(self):
        with self.running_server(with_master=False) as (base, httpd):
            status, baseline = self.http_request(base, "GET", "/api/notifications")
            self.assertEqual(status, 200, baseline)
            since, turn = baseline["seq"], baseline["turn"]

            _, mention = board.board_post(
                {"room": "room1", "author": "agent-1", "kind": "note", "body": "Hey @human check this"}
            )
            board.board_post(
                {"room": "room1", "author": "group-2", "kind": "note", "body": "Only for human"}
            )
            board.board_post(
                {"room": "room1", "author": "agent-1", "kind": "note", "body": "mail a@humanoid.example @humanoid"}
            )
            board.board_post(
                {"room": "room1", "author": "human", "kind": "note", "body": "self @human mention"}
            )
            direct_seq = self.insert_message("group-2", "direct to human", to_author="human")
            _, task = board.board_post(
                {"room": "room1", "author": "human", "kind": "task", "body": "Do the thing"}
            )
            reply_seq = self.insert_message(
                "master-1", "Done, no mention here", kind="answer", reply_to=task["seq"]
            )
            self.insert_message(
                "worker-1", "Worker reply to human", kind="answer", reply_to=task["seq"]
            )
            self.insert_message(
                "master-1", "Worker task", kind="task", to_author="agent-1"
            )

            status, data = self.http_request(
                base, "GET", f"/api/notifications?since={since}&turn={turn}"
            )
            self.assertEqual(status, 200, data)
            mentions = [item for item in data["items"] if item["type"] == "mention"]
            by_seq = {item["seq"]: item for item in mentions}
            self.assertEqual(by_seq[mention["seq"]]["reason"], "mention")
            self.assertEqual(by_seq[mention["seq"]]["author"], "agent-1")
            self.assertEqual(by_seq[mention["seq"]]["room"], "room1")
            self.assertEqual(by_seq[mention["seq"]]["project"], "proj")
            self.assertEqual(by_seq[direct_seq]["reason"], "to")
            self.assertEqual(by_seq[reply_seq]["reason"], "reply")
            self.assertEqual(by_seq[reply_seq]["author"], "master-1")
            self.assertNotIn("humanoid", " ".join(item["body"] for item in mentions))
            self.assertFalse(any(item["author"] == "human" for item in mentions))
            self.assertFalse(any("Worker" in item["body"] for item in mentions))
            # The direct to_author message is included with reason "to".
            direct_items = [item for item in mentions if item["body"] == "direct to human"]
            self.assertEqual(len(direct_items), 1)
            self.assertEqual(direct_items[0]["reason"], "to")
            # Next poll with the new cursors is empty.
            status, empty = self.http_request(
                base,
                "GET",
                f"/api/notifications?since={data['seq']}&turn={data['turn']}",
            )
            self.assertEqual(status, 200, empty)
            self.assertEqual(empty["items"], [])

    def test_master_turns_truncation_and_worker_turns_ignored(self):
        with self.running_server(with_master=False) as (base, httpd):
            status, baseline = self.http_request(base, "GET", "/api/notifications")
            since, turn = baseline["seq"], baseline["turn"]
            self.insert_turn("master-1", "assistant", "M" * 900)
            self.insert_turn("worker-1", "assistant", "worker reply")
            self.insert_turn("master-1", "user", "human prompt")
            board.board_post(
                {"room": "room1", "author": "agent-1", "kind": "note", "body": "@human " + "x" * 900}
            )
            status, data = self.http_request(
                base, "GET", f"/api/notifications?since={since}&turn={turn}"
            )
            self.assertEqual(status, 200, data)
            masters = [item for item in data["items"] if item["type"] == "master"]
            self.assertEqual(len(masters), 1, masters)
            self.assertEqual(masters[0]["handle"], "master-1")
            self.assertEqual(masters[0]["project"], "proj")
            self.assertEqual(len(masters[0]["text"]), 500)
            mentions = [item for item in data["items"] if item["type"] == "mention"]
            self.assertEqual(len(mentions), 1)
            self.assertEqual(len(mentions[0]["body"]), 500)

    def test_pagination_returns_every_item_over_100(self):
        with self.running_server(with_master=False) as (base, httpd):
            status, baseline = self.http_request(base, "GET", "/api/notifications")
            self.assertEqual(status, 200, baseline)
            since, turn = baseline["seq"], baseline["turn"]
            board._write(
                lambda con: con.executemany(
                    "INSERT INTO messages (room, author, kind, body, created_at) VALUES ('room1', 'agent-1', 'note', ?, ?)",
                    [(f"page @human {i}", board._now_iso()) for i in range(130)],
                )
            )
            board._write(
                lambda con: con.executemany(
                    "INSERT INTO owned_turns (handle, at, role, source, text) VALUES ('master-1', ?, 'assistant', NULL, ?)",
                    [(board._now_iso(), f"paged master {i}") for i in range(130)],
                )
            )
            mentions, masters, pages = [], [], 0
            while pages < 10:
                status, data = self.http_request(
                    base, "GET", f"/api/notifications?since={since}&turn={turn}"
                )
                self.assertEqual(status, 200, data)
                pages += 1
                mentions += [item for item in data["items"] if item["type"] == "mention"]
                masters += [item for item in data["items"] if item["type"] == "master"]
                since, turn = data["seq"], data["turn"]
                if not data["items"]:
                    break
            self.assertEqual(len(mentions), 130)
            self.assertEqual(len(masters), 130)
            self.assertEqual(len({item["seq"] for item in mentions}), 130)
            self.assertEqual(len({item["id"] for item in masters}), 130)
            self.assertLessEqual(pages, 6)

    def test_pending_master_questions_from_live_state(self):
        self.insert_agent("master-old", "master", state="retired")
        service = FakeMasterService(
            {
                "master-1": {
                    "pending_question": {
                        "id": "form-1",
                        "title": "Pick a color? " + "y" * 400,
                        "fields": [],
                    }
                },
                "master-old": {"pending_question": {"id": "form-old", "title": "Old"}},
                "worker-1": {"pending_question": {"id": "form-worker", "title": "Worker"}},
            }
        )
        with self.running_server(with_master=True, service=service) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/notifications")
            self.assertEqual(status, 200, data)
            questions = data["questions"]
            self.assertEqual(len(questions), 1, questions)
            self.assertEqual(questions[0]["type"], "question")
            self.assertEqual(questions[0]["handle"], "master-1")
            self.assertEqual(questions[0]["project"], "proj")
            self.assertEqual(questions[0]["form_id"], "form-1")
            self.assertEqual(len(questions[0]["title"]), 300)
            self.assertTrue(questions[0]["title"].startswith("Pick a color?"))
        self.assertTrue(service.closed)

        # A pending question without an id is skipped.
        service = FakeMasterService(
            {"master-1": {"pending_question": {"id": "", "title": "No id"}}}
        )
        with self.running_server(with_master=True, service=service) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/notifications")
            self.assertEqual(status, 200, data)
            self.assertEqual(data["questions"], [])

    def test_mentions_human_helper(self):
        cases = [
            ("@human hi", True),
            ("hi @human.", True),
            ("hi @human, there", True),
            ("@Human hi", True),
            ("foo@humanoid.com", False),
            ("@humanoid hi", False),
            ("mail a@human.example", False),
            ("no mention", False),
            ("", False),
        ]
        for body, want in cases:
            self.assertEqual(webui._mentions_human(body), want, body)
        self.assertTrue(webui._mentions_human("anything", "human"))
        self.assertFalse(webui._mentions_human("anything", "agent"))


if __name__ == "__main__":
    unittest.main()
