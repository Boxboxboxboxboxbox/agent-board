"""Tests for the Phase 2 step 1b schema and master service skeleton.

Run with:
    .venv/bin/python tests/test_owned.py -v
    .venv/bin/python -m pytest tests/test_owned.py -v

The tests use the deterministic FakeBackend from backends/fake.py (no network,
no provider calls) and patch server.HOME / DB_PATH to a temp directory so the
real ~/.agent-board board is never touched.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
from urllib.parse import urlparse

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server as board  # noqa: E402
import lan_access  # noqa: E402
import master_service as ms  # noqa: E402
import webui  # noqa: E402
from backends import FakeBackend, ModelInfo, RunResult, StreamMessage  # noqa: E402


def make_fake_keyring(*, priority=10, module="keyring.backends.SecretService"):
    mod = types.ModuleType("keyring")
    errors = types.ModuleType("keyring.errors")

    class PasswordDeleteError(Exception):
        pass

    errors.PasswordDeleteError = PasswordDeleteError
    store = {}
    backend = type("Keyring", (), {"priority": priority, "__module__": module})()

    def set_password(service, username, password):
        store[(service, username)] = password

    def get_password(service, username):
        return store.get((service, username))

    def delete_password(service, username):
        if (service, username) not in store:
            raise PasswordDeleteError("not found")
        del store[(service, username)]

    mod.get_keyring = lambda: backend
    mod.set_password = set_password
    mod.get_password = get_password
    mod.delete_password = delete_password
    mod.errors = errors
    mod.store = store
    return mod


class MasterServiceTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ab-owned-")
        self.home = Path(self._tmp.name)
        self._saved = (board.HOME, board.DB_PATH, board.LOG_PATH)
        board.HOME = self.home
        board.DB_PATH = self.home / "board.db"
        board.LOG_PATH = self.home / "server.log"
        board.init_db()
        ms.clear_models_cache()
        board.create_project({"id": "proj", "name": "Proj", "root_path": str(self.home)})
        board.board_join({"room": "room1", "author": "human", "project": "proj"})

    def tearDown(self):
        ms.clear_models_cache()
        board.HOME, board.DB_PATH, board.LOG_PATH = self._saved
        self._tmp.cleanup()

    @contextlib.contextmanager
    def fake_keyring(self, **kwargs):
        fake = make_fake_keyring(**kwargs)
        with mock.patch.dict(
            sys.modules, {"keyring": fake, "keyring.errors": fake.errors}
        ):
            yield fake

    # -- helpers ---------------------------------------------------------

    def enable_fake(self, max_agents=5, allowed_models=None, per_project=8):
        self.write_setting(
            "providers",
            {
                "fake": {
                    "enabled": True,
                    "max_agents": max_agents,
                    "allowed_models": allowed_models if allowed_models is not None else ["fake-model"],
                }
            },
        )
        self.write_setting("per_project_max_agents", per_project)

    def write_setting(self, key, value):
        text = json.dumps(value)

        def work(con):
            con.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, text),
            )

        board._write(work)

    def write_providers(self, text, mode=0o600):
        path = self.home / "providers.toml"
        if path.exists():
            os.chmod(path, 0o600)
        path.write_text(text, encoding="utf-8")
        os.chmod(path, mode)
        return path

    def make_service(self, **kwargs):
        service = ms.MasterService(board, **kwargs)
        self.addCleanup(service.close)
        return service

    def add_project_and_room(self, project="other", room="room2"):
        board.create_project({"id": project, "name": project, "root_path": str(self.home)})
        board.board_join({"room": room, "author": "human", "project": project})

    def query(self, sql, params=()):
        return board._read(lambda con: [dict(row) for row in con.execute(sql, params)])

    def http_request(self, base, method, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(base + path, data=data, method=method, headers=dict(headers or {}))
        if body is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            payload = exc.read().decode("utf-8")
            try:
                return exc.code, json.loads(payload)
            except json.JSONDecodeError:
                return exc.code, {"raw": payload}

    @contextlib.contextmanager
    def running_server(self, with_master=True, service=None):
        httpd = webui.BoardHTTPServer(("127.0.0.1", 0), board)
        if with_master and service is None:
            service = ms.MasterService(board)
        if with_master:
            httpd.master = service
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            yield base, httpd
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
            if service is not None:
                service.close()


class SchemaTest(MasterServiceTestCase):
    def test_tables_and_one_master_per_project_index(self):
        tables = {
            row["name"]
            for row in self.query("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        self.assertTrue({"owned_agents", "token_usage", "settings"} <= tables, tables)
        columns = {row["name"] for row in self.query("PRAGMA table_info(owned_agents)")}
        self.assertEqual(
            columns,
            {
                "handle", "project", "room", "role", "provider", "model", "provider_chat",
                "brief", "state", "stop_reason", "spawned_by", "created_at", "last_run_at",
                "last_error",
            },
        )
        indexes = {row["name"] for row in self.query("PRAGMA index_list(owned_agents)")}
        self.assertIn("one_master_per_project", indexes)

        def insert_master(handle, state="idle"):
            board._write(
                lambda con: con.execute(
                    "INSERT INTO owned_agents (handle, project, room, role, provider, model, "
                    "state, spawned_by, created_at) VALUES (?, 'proj', 'room1', 'master', "
                    "'fake', 'fake-model', ?, 'human', ?)",
                    (handle, state, board._now_iso()),
                )
            )

        insert_master("master-1")
        with self.assertRaises(Exception) as caught:
            insert_master("master-2")
        self.assertIn("UNIQUE", str(caught.exception).upper())
        # Workers are not limited by the partial unique index.
        for index in range(2):
            board._write(
                lambda con: con.execute(
                    "INSERT INTO owned_agents (handle, project, room, role, provider, model, "
                    "state, spawned_by, created_at) VALUES (?, 'proj', 'room1', 'worker', "
                    "'fake', 'fake-model', 'idle', 'human', ?)",
                    (f"worker-{index}", board._now_iso()),
                )
            )
        # Retiring the master frees the slot for another master.
        board._write(
            lambda con: con.execute(
                "UPDATE owned_agents SET state = 'retired' WHERE handle = 'master-1'"
            )
        )
        insert_master("master-2")

    def test_old_database_upgrades_with_the_new_tables(self):
        legacy = self.home / "legacy.db"
        import sqlite3

        con = sqlite3.connect(str(legacy))
        con.execute("CREATE TABLE rooms (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, purpose TEXT)")
        con.commit()
        con.close()
        old_db = board.DB_PATH
        board.DB_PATH = legacy
        try:
            board.init_db()
            tables = {
                row["name"]
                for row in self.query("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            self.assertTrue({"owned_agents", "token_usage", "settings"} <= tables)
        finally:
            board.DB_PATH = old_db


class PresenceTest(MasterServiceTestCase):
    def roster_entry(self, author, room="room1"):
        _, payload = board.board_roster({"room": room})
        for entry in payload.get("roster", []):
            if entry.get("author") == author:
                return entry
        return None

    def test_duplicate_status_posts_are_collapsed(self):
        board.board_join({"room": "room1", "author": "worker-9", "project": "proj"})
        text, payload = board.board_post(
            {"room": "room1", "author": "worker-9", "kind": "status", "body": "offline"}
        )
        self.assertFalse(payload.get("deduped"), payload)
        first_seq = payload["seq"]
        text, payload = board.board_post(
            {"room": "room1", "author": "worker-9", "kind": "status", "body": "offline"}
        )
        self.assertTrue(payload.get("deduped"), payload)
        self.assertEqual(payload["seq"], first_seq, payload)
        self.assertIn("skipped duplicate", text)
        # "<name> status: offline" is stored and treated as the plain status word.
        text, payload = board.board_post(
            {
                "room": "room1",
                "author": "worker-9",
                "kind": "status",
                "body": "worker-9 status: offline",
            }
        )
        self.assertTrue(payload.get("deduped"), payload)
        rows = self.query(
            "SELECT seq, body FROM messages WHERE room = 'room1' AND author = 'worker-9' "
            "AND kind = 'status' ORDER BY seq"
        )
        self.assertEqual([row["body"] for row in rows], ["offline"])
        # After another message, the next offline post shows again, normalized.
        board.board_post(
            {"room": "room1", "author": "human", "kind": "note", "body": "back later"}
        )
        text, payload = board.board_post(
            {
                "room": "room1",
                "author": "worker-9",
                "kind": "status",
                "body": "worker-9 status: offline",
            }
        )
        self.assertFalse(payload.get("deduped"), payload)
        row = self.query("SELECT body FROM messages WHERE seq = ?", (payload["seq"],))[0]
        self.assertEqual(row["body"], "offline")

    def test_legacy_status_body_still_counts_as_the_state(self):
        self.assertEqual(board._status_state("worker-8 status: online"), "online")
        self.assertEqual(board._status_state("@worker-8 status: busy"), "busy")
        self.assertEqual(board._status_state("status: offline"), "offline")
        self.assertEqual(board._status_state("token usage 60%"), "")
        board.board_join({"room": "room1", "author": "worker-8", "project": "proj"})
        board.board_idle_presence({"room": "room1", "author": "worker-8", "token": "idle-legacy-1"})
        board._write(
            lambda con: con.execute(
                "INSERT INTO messages (room, author, kind, body, created_at) "
                "VALUES ('room1', 'worker-8', 'status', 'worker-8 status: online', ?)",
                (board._now_iso(),),
            )
        )
        entry = self.roster_entry("worker-8")
        self.assertEqual(entry["status"], "worker-8 status: online")
        self.assertTrue(entry["online"], entry)
        self.assertEqual(entry["state"], "online")
        board._write(
            lambda con: con.execute(
                "INSERT INTO messages (room, author, kind, body, created_at) "
                "VALUES ('room1', 'worker-8', 'status', 'worker-8 status: offline', ?)",
                (board._now_iso(),),
            )
        )
        entry = self.roster_entry("worker-8")
        self.assertFalse(entry["online"], entry)
        self.assertEqual(entry["state"], "offline")

    def test_online_status_requires_live_idle_listener(self):
        board.board_join({"room": "room1", "author": "worker-1"})
        board.board_post(
            {"room": "room1", "author": "worker-1", "kind": "status", "body": "online"}
        )
        entry = self.roster_entry("worker-1")
        self.assertIsNotNone(entry)
        self.assertFalse(entry["online"], entry)
        self.assertEqual(entry["state"], "offline")

        token = f"idle-{os.getpid()}-first"
        board.board_idle_presence({"room": "room1", "author": "worker-1", "token": token})
        entry = self.roster_entry("worker-1")
        self.assertTrue(entry["online"], entry)
        self.assertTrue(entry["idle_live"], entry)
        self.assertEqual(entry["state"], "online")

        _, wrong = board.board_idle_release(
            {"room": "room1", "author": "worker-1", "token": "idle-wrong"}
        )
        self.assertFalse(wrong["released"])
        self.assertTrue(self.roster_entry("worker-1")["online"])

        _, released = board.board_idle_release(
            {"room": "room1", "author": "worker-1", "token": token}
        )
        self.assertTrue(released["released"])
        entry = self.roster_entry("worker-1")
        self.assertFalse(entry["online"], entry)
        self.assertFalse(entry["idle_live"], entry)
        self.assertEqual(entry["state"], "offline")

        token = f"idle-{os.getpid()}-second"
        board.board_idle_presence({"room": "room1", "author": "worker-1", "token": token})
        stale = board._now_iso(-board.IDLE_PRESENCE_LEASE_S - 1)
        board._write(
            lambda con: con.execute(
                "UPDATE members SET idle_seen_at = ? "
                "WHERE room = 'room1' AND author = 'worker-1'",
                (stale,),
            )
        )
        entry = self.roster_entry("worker-1")
        self.assertFalse(entry["online"], entry)
        self.assertEqual(entry["state"], "offline")

    def test_busy_status_and_stale_session(self):
        board.board_join({"room": "room1", "author": "worker-2", "session": "sess-busy"})
        board.board_post(
            {
                "room": "room1",
                "author": "worker-2",
                "kind": "status",
                "body": "busy",
                "session": "sess-busy",
            }
        )
        entry = self.roster_entry("worker-2")
        self.assertTrue(entry["online"], entry)
        self.assertTrue(entry["busy"], entry)
        self.assertEqual(entry["state"], "busy")

        stale = board._now_iso(-board.SESSION_LEASE_S - 1)
        board._write(
            lambda con: con.execute(
                "UPDATE members SET seen_at = ?, idle_token = NULL, idle_seen_at = NULL "
                "WHERE room = 'room1' AND author = 'worker-2'",
                (stale,),
            )
        )
        entry = self.roster_entry("worker-2")
        self.assertEqual(entry["session_state"], "stale")
        self.assertFalse(entry["online"], entry)
        self.assertFalse(entry["busy"], entry)
        self.assertEqual(entry["state"], "offline")

    def test_owned_agent_roster_exempt_from_idle_listener(self):
        created = board._now_iso()

        def insert_owned(state):
            board._write(
                lambda con: con.execute(
                    "INSERT OR REPLACE INTO owned_agents (handle, project, room, role, provider, "
                    "model, state, stop_reason, spawned_by, created_at) "
                    "VALUES ('owned-1', 'proj', 'room1', 'worker', 'fake', 'fake-model', ?, NULL, "
                    "'human', ?)",
                    (state, created),
                )
            )

        insert_owned("idle")
        entry = self.roster_entry("owned-1")
        self.assertIsNotNone(entry, "owned agent should be listed before its first post")
        self.assertTrue(entry["owned"], entry)
        self.assertTrue(entry["online"], entry)
        self.assertFalse(entry["busy"], entry)
        self.assertEqual(entry["state"], "online")
        self.assertEqual(entry["owned_state"], "idle")

        board._write(
            lambda con: con.execute("UPDATE owned_agents SET state = 'running' WHERE handle = 'owned-1'")
        )
        entry = self.roster_entry("owned-1")
        self.assertTrue(entry["online"], entry)
        self.assertTrue(entry["busy"], entry)
        self.assertEqual(entry["state"], "busy")

        board._write(
            lambda con: con.execute(
                "UPDATE owned_agents SET state = 'stopped', stop_reason = 'error' "
                "WHERE handle = 'owned-1'"
            )
        )
        entry = self.roster_entry("owned-1")
        self.assertFalse(entry["online"], entry)
        self.assertFalse(entry["busy"], entry)
        self.assertEqual(entry["state"], "offline")
        self.assertEqual(entry["owned_stop_reason"], "error")

        board._write(
            lambda con: con.execute("UPDATE owned_agents SET state = 'retired' WHERE handle = 'owned-1'")
        )
        self.assertIsNone(self.roster_entry("owned-1"))

    def test_retired_owned_agent_with_posts_hidden_from_roster(self):
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, "
                "model, state, stop_reason, spawned_by, created_at) "
                "VALUES ('retired-1', 'proj', 'room1', 'worker', 'fake', 'fake-model', "
                "'retired', 'human', 'human', ?)",
                (board._now_iso(),),
            )
        )
        board.board_post(
            {
                "room": "room1",
                "author": "retired-1",
                "kind": "note",
                "body": "old post",
                "session": "sess-retired-1",
            }
        )
        self.assertIsNone(self.roster_entry("retired-1"))

        # The same check applies to a retired handle that posted in another room.
        board.board_post(
            {
                "room": "room1",
                "author": "retired-2",
                "kind": "note",
                "body": "cross-room post",
                "session": "sess-retired-2",
            }
        )
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, "
                "model, state, stop_reason, spawned_by, created_at) "
                "VALUES ('retired-2', 'proj', 'other-room', 'worker', 'fake', 'fake-model', "
                "'retired', 'human', 'human', ?)",
                (board._now_iso(),),
            )
        )
        self.assertIsNone(self.roster_entry("retired-2"))

    def _idle_env(self):
        env = dict(os.environ, AGENT_BOARD_HOME=str(self.home))
        env.pop("AGENT_BOARD_DB", None)
        return env

    @staticmethod
    def _stop_process(proc):
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()

    def _start_idle(self, author, timeout_s):
        board.board_join({"room": "room1", "author": author})
        board._write(
            lambda con: con.execute(
                "UPDATE rooms SET idle_timeout_s = ? WHERE id = 'room1'", (timeout_s,)
            )
        )
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "client" / "idle.py"), "room1", "--as", author],
            cwd=str(ROOT),
            env=self._idle_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self._stop_process, proc)
        return proc

    def _wait_for_online(self, author, want_online, timeout=5.0):
        deadline = time.time() + timeout
        entry = None
        while time.time() < deadline:
            entry = self.roster_entry(author)
            if entry is not None and bool(entry.get("online")) == want_online:
                return entry
            time.sleep(0.05)
        want = "online" if want_online else "offline"
        self.fail(f"{author} did not become {want}: {entry!r}")

    def test_roster_reports_time_left_before_an_idle_agent_logs_off(self):
        board.board_join({"room": "room1", "author": "worker-3"})
        board._write(
            lambda con: con.execute(
                "UPDATE rooms SET idle_timeout_s = 120 WHERE id = 'room1'"
            )
        )
        token = f"idle-{os.getpid()}-timer"
        board.board_idle_presence({"room": "room1", "author": "worker-3", "token": token})
        entry = self.roster_entry("worker-3")
        self.assertTrue(entry["online"], entry)
        self.assertTrue(entry["idle_live"], entry)
        self.assertEqual(entry["idle_timeout_s"], 120)
        self.assertIsNotNone(entry["idle_since"])
        self.assertTrue(
            100 <= entry["idle_remaining_s"] <= 120, entry["idle_remaining_s"]
        )
        # A heartbeat from the same listener keeps the original idle start.
        board._write(
            lambda con: con.execute(
                "UPDATE members SET idle_since = ? "
                "WHERE room = 'room1' AND author = 'worker-3'",
                (board._now_iso(-30),),
            )
        )
        board.board_idle_presence({"room": "room1", "author": "worker-3", "token": token})
        entry = self.roster_entry("worker-3")
        self.assertTrue(
            85 <= entry["idle_remaining_s"] <= 92, entry["idle_remaining_s"]
        )
        # Releasing the listener clears the timer.
        board.board_idle_release({"room": "room1", "author": "worker-3", "token": token})
        entry = self.roster_entry("worker-3")
        self.assertIsNone(entry["idle_remaining_s"])
        self.assertIsNone(entry["idle_since"])
        # An idle timeout of 0 means never log off: no timer.
        board._write(
            lambda con: con.execute(
                "UPDATE rooms SET idle_timeout_s = 0 WHERE id = 'room1'"
            )
        )
        board.board_join({"room": "room1", "author": "worker-4"})
        board.board_idle_presence({"room": "room1", "author": "worker-4", "token": "idle-never"})
        entry = self.roster_entry("worker-4")
        self.assertTrue(entry["online"], entry)
        self.assertIsNone(entry["idle_remaining_s"])

    def test_idle_script_registers_heartbeats_and_releases_listener(self):
        proc = self._start_idle("idler-1", 2)
        entry = self._wait_for_online("idler-1", True)
        self.assertTrue(entry["idle_live"], entry)
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertIn("online in #room1", err)
        self.assertNotIn("human idle timeout", err)
        self.assertNotIn("2s", err)
        entry = self.roster_entry("idler-1")
        self.assertFalse(entry["online"], entry)
        self.assertFalse(entry["idle_live"], entry)
        self.assertEqual(entry["state"], "offline")

    @unittest.skipIf(os.name == "nt", "SIGTERM is not available on Windows")
    def test_idle_script_sigterm_releases_without_posting_offline(self):
        proc = self._start_idle("idler-term", 0)
        self._wait_for_online("idler-term", True)
        proc.terminate()
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 143, (out, err))
        self.assertNotIn("offline", out)
        entry = self.roster_entry("idler-term")
        self.assertFalse(entry["online"], entry)
        self.assertFalse(entry["idle_live"], entry)
        _, data = board.board_read({"room": "room1", "limit": 50})
        statuses = [
            msg.get("body")
            for msg in data.get("messages", [])
            if msg.get("kind") == "status" and msg.get("author") == "idler-term"
        ]
        self.assertEqual(statuses[-1], "online")

    @unittest.skipIf(os.name == "nt", "pid liveness check is skipped on Windows")
    def test_killed_idle_script_drops_online(self):
        proc = self._start_idle("idler-2", 0)
        self._wait_for_online("idler-2", True)
        proc.kill()
        proc.wait(timeout=5)
        entry = self._wait_for_online("idler-2", False, timeout=3.0)
        self.assertEqual(entry["state"], "offline")

    def test_idle_script_skips_unrelated_chatter_and_wakes_on_mail_for_author(self):
        proc = self._start_idle("idler-3", 0)
        self._wait_for_online("idler-3", True)
        board.board_post({"room": "room1", "author": "other", "kind": "status", "body": "online"})
        board.board_post({"room": "room1", "author": "other", "kind": "note", "body": "my own task"})
        board.board_post(
            {"room": "room1", "author": "human", "kind": "task", "body": "for someone else", "to": "other"}
        )
        time.sleep(1.5)
        self.assertIsNone(proc.poll(), "idle.py must not wake for chatter not addressed to the idler")
        board.board_post(
            {"room": "room1", "author": "human", "kind": "note", "body": "hello idler-3", "to": "idler-3"}
        )
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertIn("hello idler-3", out)
        self.assertIn("unrelated message(s)", err)

    def test_idle_script_wake_output_reminds_to_post_busy(self):
        proc = self._start_idle("idler-remind", 0)
        self._wait_for_online("idler-remind", True)
        board.board_post(
            {
                "room": "room1",
                "author": "human",
                "kind": "note",
                "body": "ping idler-remind",
                "to": "idler-remind",
            }
        )
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertIn("ping idler-remind", out)
        self.assertIn('Reminder: post kind=status body="busy" in #room1 when you start working', out)
        self.assertIn("run client/idle.py room1 --as idler-remind again before you finish", out)

    def test_idle_script_wakes_on_mention_without_to(self):
        proc = self._start_idle("idler-4", 0)
        self._wait_for_online("idler-4", True)
        board.board_post(
            {"room": "room1", "author": "other", "kind": "note", "body": "@idler-4 please check"}
        )
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertIn("@idler-4 please check", out)

    def test_idle_script_wakes_on_reply_to_own_message(self):
        board.board_join({"room": "room1", "author": "idler-5"})
        board._write(
            lambda con: con.execute(
                "UPDATE rooms SET idle_timeout_s = ? WHERE id = 'room1'", (0,)
            )
        )
        _, posted = board.board_post(
            {"room": "room1", "author": "idler-5", "kind": "ask", "body": "anyone there?"}
        )
        proc = self._start_idle("idler-5", 0)
        self._wait_for_online("idler-5", True)
        board.board_post(
            {
                "room": "room1",
                "author": "other",
                "kind": "answer",
                "body": "yes, here",
                "reply_to": posted["seq"],
            }
        )
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertIn("yes, here", out)

    def test_idle_timeout_prints_clear_notice(self):
        proc = self._start_idle("idler-6", 1)
        self._wait_for_online("idler-6", True)
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertIn("IDLE TIMEOUT: no message for idler-6", out)
        self.assertNotIn("after 1", out)
        self.assertNotIn("after 1", err)
        self.assertNotIn("1s", err)

    def test_idle_script_watches_multiple_rooms_in_one_process(self):
        board.board_join({"room": "room2", "author": "human", "project": "proj"})
        board.board_join({"room": "room1", "author": "idler-7"})
        board.board_join({"room": "room2", "author": "idler-7"})
        board._write(
            lambda con: con.execute(
                "UPDATE rooms SET idle_timeout_s = ? WHERE id IN ('room1', 'room2')", (0,)
            )
        )
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "client" / "idle.py"), "room1", "room2", "--as", "idler-7"],
            cwd=str(ROOT),
            env=self._idle_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self._stop_process, proc)
        deadline = time.time() + 6.0
        while time.time() < deadline:
            one = self.roster_entry("idler-7", "room1")
            two = self.roster_entry("idler-7", "room2")
            if one and two and one.get("online") and two.get("online"):
                break
            time.sleep(0.05)
        else:
            self.fail("idler-7 did not become online in both rooms")
        self.assertTrue(self.roster_entry("idler-7", "room1")["idle_live"])
        self.assertTrue(self.roster_entry("idler-7", "room2")["idle_live"])
        board.board_post(
            {"room": "room2", "author": "human", "kind": "note", "body": "hello multi-room", "to": "idler-7"}
        )
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertIn("hello multi-room", out)
        self.assertIn("online in #room1, #room2", err)
        self.assertFalse(self.roster_entry("idler-7", "room1")["idle_live"])
        self.assertFalse(self.roster_entry("idler-7", "room2")["idle_live"])

    def test_idle_script_multi_room_retire_and_timeout_post_offline_everywhere(self):
        board.board_join({"room": "room2", "author": "human", "project": "proj"})
        board.board_join({"room": "room1", "author": "idler-8"})
        board.board_join({"room": "room2", "author": "idler-8"})
        board._write(
            lambda con: con.execute(
                "UPDATE rooms SET idle_timeout_s = ? WHERE id IN ('room1', 'room2')", (1,)
            )
        )
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "client" / "idle.py"), "room1", "room2", "--as", "idler-8"],
            cwd=str(ROOT),
            env=self._idle_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self._stop_process, proc)
        out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertIn("IDLE TIMEOUT: no message for idler-8", out)
        self.assertIn("#room1, #room2", out)
        self.assertEqual(self.roster_entry("idler-8", "room1")["state"], "offline")
        self.assertEqual(self.roster_entry("idler-8", "room2")["state"], "offline")


class ProjectToolsTest(MasterServiceTestCase):
    def _git_env(self):
        cfg = self.home / "gitconfig"
        cfg.write_text("[user]\n\tname = Test User\n\temail = test@example.com\n", encoding="utf-8")
        return {
            "GIT_CONFIG_GLOBAL": str(cfg),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        }

    @unittest.skipUnless(shutil.which("git"), "git is required")
    def test_project_git_routes(self):
        repo = self.home / "repo"
        repo.mkdir()
        (repo / "README.md").write_text("# demo\n", encoding="utf-8")
        board.create_project({"id": "gitproj", "name": "Git Project", "root_path": str(repo)})
        with mock.patch.dict(os.environ, self._git_env()), self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/projects/gitproj/git/status")
            self.assertEqual(status, 200, data)
            self.assertFalse(data["repo"])
            self.assertEqual(data["files"], [])

            status, data = self.http_request(base, "GET", "/api/projects/gitproj/git/auth")
            self.assertEqual(status, 200, data)
            self.assertTrue(data["git"]["configured"], data)
            self.assertTrue(data["git"]["name"] == "Test User")

            status, data = self.http_request(
                base, "POST", "/api/projects/gitproj/git/init", {"visibility": "private", "create_remote": False}
            )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["repo"])
            self.assertTrue(data["success"], data)
            branch = data["status"]["branch"]
            self.assertIn(branch, ("main", "master"))

            status, data = self.http_request(base, "GET", "/api/projects/gitproj/git/graph")
            self.assertEqual(status, 200, data)
            self.assertTrue(data["repo"])
            self.assertIsInstance(data["nodes"], list)
            self.assertFalse(data["has_more"])

            (repo / "a.txt").write_text("hello git\n", encoding="utf-8")
            status, data = self.http_request(base, "GET", "/api/projects/gitproj/git/status")
            self.assertEqual(status, 200, data)
            self.assertEqual([item["path"] for item in data["files"]], ["a.txt"])
            self.assertTrue(data["files"][0]["untracked"])
            self.assertEqual(data["files"][0]["additions"], 1)
            self.assertEqual(data["files"][0]["deletions"], 0)

            status, data = self.http_request(
                base, "POST", "/api/projects/gitproj/git/stage", {"paths": ["a.txt"]}
            )
            self.assertEqual(status, 200, data)
            entry = next(item for item in data["status"]["files"] if item["path"] == "a.txt")
            self.assertTrue(entry["staged"])
            self.assertEqual(entry["staged_additions"], 1)
            self.assertEqual(entry["staged_deletions"], 0)

            status, data = self.http_request(
                base, "GET", "/api/projects/gitproj/git/diff?path=a.txt&staged=1"
            )
            self.assertEqual(status, 200, data)
            self.assertIn("hello git", data["diff"])

            status, data = self.http_request(
                base, "POST", "/api/projects/gitproj/git/commit", {"message": "add a"}
            )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["success"])
            self.assertTrue(data["hash"])

            status, data = self.http_request(base, "GET", "/api/projects/gitproj/git/log")
            self.assertEqual(status, 200, data)
            self.assertEqual(data["commits"][0]["subject"], "add a")
            sha = data["commits"][0]["hash"]
            status, data = self.http_request(base, "GET", f"/api/projects/gitproj/git/log/{sha}")
            self.assertEqual(status, 200, data)
            self.assertIn("add a", data["output"])

            status, data = self.http_request(base, "GET", "/api/projects/gitproj/git/graph?limit=50")
            self.assertEqual(status, 200, data)
            self.assertTrue(data["repo"])
            self.assertFalse(data["has_more"])
            nodes_by_hash = {item["hash"]: item for item in data["nodes"]}
            self.assertIn(sha, nodes_by_hash)
            node = nodes_by_hash[sha]
            self.assertEqual(node["subject"], "add a")
            self.assertTrue(node["parents"])
            self.assertTrue(node["head"])
            self.assertTrue(
                any(ref["name"] == branch and ref["kind"] == "local" and ref["current"] for ref in node["refs"])
            )
            self.assertEqual(data["current"], branch)

            status, data = self.http_request(
                base, "POST", "/api/projects/gitproj/git/branch-create", {"name": "feature", "checkout": True}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["status"]["branch"], "feature")
            status, data = self.http_request(
                base, "POST", "/api/projects/gitproj/git/checkout", {"branch": branch}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["status"]["branch"], branch)
            status, data = self.http_request(
                base, "POST", "/api/projects/gitproj/git/branch-delete", {"name": "feature"}
            )
            self.assertEqual(status, 200, data)
            status, data = self.http_request(base, "GET", "/api/projects/gitproj/git/branches")
            self.assertEqual(status, 200, data)
            self.assertEqual([item["name"] for item in data["branches"]], [branch])

            (repo / "a.txt").write_text("changed\n", encoding="utf-8")
            status, data = self.http_request(base, "GET", "/api/projects/gitproj/git/status")
            self.assertEqual(status, 200, data)
            changed = next(item for item in data["files"] if item["path"] == "a.txt")
            self.assertEqual(changed["additions"], 1)
            self.assertEqual(changed["deletions"], 1)
            status, data = self.http_request(
                base, "POST", "/api/projects/gitproj/git/discard", {"path": "a.txt"}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual((repo / "a.txt").read_text(encoding="utf-8"), "hello git\n")

            status, data = self.http_request(
                base, "POST", "/api/projects/gitproj/git/commit", {"message": ""}
            )
            self.assertEqual(status, 400, data)
            self.assertFalse(data["ok"])

    def test_terminal_theme_route_and_gnome_palette(self):
        import terminal_service

        self.assertEqual(terminal_service._normalise_color("'rgb(255,255,255)'"), "#ffffff")
        self.assertEqual(terminal_service._normalise_color("'#D3D7CF'"), "#d3d7cf")
        self.assertEqual(terminal_service._normalise_color("rgb(156,19,0)"), "#9c1300")
        self.assertEqual(terminal_service._normalise_color("#abc"), "#aabbcc")
        self.assertIsNone(terminal_service._normalise_color("not-a-color"))

        def fake_get(schema, key):
            if schema == "org.gnome.Terminal.ProfilesList":
                return ["prof-1"] if key == "list" else "prof-1"
            values = {
                "foreground-color": "'rgb(255,255,255)'",
                "background-color": "'rgb(0,0,0)'",
                "visible-name": "'Default'",
                "use-theme-colors": False,
                "cursor-foreground-color": "'#ffffff'",
                "cursor-background-color": "'#000000'",
                "palette": [f"'rgb({i},{i},{i})'" for i in range(16)],
            }
            return values.get(key)

        with mock.patch.object(terminal_service.shutil, "which", return_value="/usr/bin/gsettings"), mock.patch.object(
            terminal_service, "_gsettings_get", side_effect=fake_get
        ):
            theme = terminal_service.gnome_terminal_theme()
        self.assertIsNotNone(theme)
        self.assertEqual(theme["source"], "gnome-terminal")
        self.assertEqual(theme["foreground"], "#ffffff")
        self.assertEqual(theme["background"], "#000000")
        self.assertEqual(len(theme["palette"]), 16)
        self.assertEqual(theme["palette"][9], "#090909")

        with mock.patch.dict(os.environ, {"AGENT_BOARD_TERMINAL_THEME": "fallback"}):
            with self.running_server(with_master=False) as (base, httpd):
                status, data = self.http_request(base, "GET", "/api/terminal/theme")
                self.assertEqual(status, 200, data)
                self.assertTrue(data["ok"])
                self.assertEqual(data["source"], "fallback")
                self.assertEqual(data["foreground"], "#ffffff")
                self.assertEqual(data["background"], "#000000")
                self.assertEqual(len(data["palette"]), 16)

    def test_terminal_pty_session_routes(self):
        board.board_join({"room": "room1", "author": "ext-1", "project": "proj"})

        def read_until(base, sid, since, needle, timeout=8.0):
            text = b""
            deadline = time.time() + timeout
            while time.time() < deadline:
                status, data = self.http_request(
                    base, "GET", f"/api/projects/proj/terminal/{sid}/output?since={since}&wait=1"
                )
                self.assertEqual(status, 200, data)
                chunk = base64.b64decode(data["data"])
                text += chunk
                since = data["since"]
                if needle in text:
                    return since, text
            self.fail(f"terminal output did not contain {needle!r}: {text[-400:]!r}")

        with mock.patch.dict(os.environ, {"SHELL": "/bin/sh"}):
            with self.running_server(with_master=False) as (base, httpd):
                status, data = self.http_request(
                    base, "POST", "/api/projects/proj/terminal/start", {"cols": 100, "rows": 30}
                )
                self.assertEqual(status, 200, data)
                self.assertTrue(data["ok"])
                sid = data["id"]
                self.assertEqual(data["cwd"], str(self.home.resolve()))
                self.assertTrue(data["running"])
                self.assertEqual(data["cols"], 100)

                since, first = read_until(base, sid, 0, b"$")
                self.assertTrue(first)

                status, data = self.http_request(
                    base,
                    "POST",
                    f"/api/projects/proj/terminal/{sid}/input",
                    {"data": 'echo "result-$(expr 6 \\* 7)"\r'},
                )
                self.assertEqual(status, 200, data)
                since, text = read_until(base, sid, since, b"result-42")
                self.assertIn(b"result-42", text)

                status, data = self.http_request(
                    base, "POST", f"/api/projects/proj/terminal/{sid}/resize", {"cols": 132, "rows": 41}
                )
                self.assertEqual(status, 200, data)
                self.assertEqual((data["cols"], data["rows"]), (132, 41))

                status, data = self.http_request(base, "POST", f"/api/projects/proj/terminal/{sid}/close", {})
                self.assertEqual(status, 200, data)
                self.assertTrue(data["closed"])
                status, data = self.http_request(
                    base, "POST", f"/api/projects/proj/terminal/{sid}/input", {"data": "x"}
                )
                self.assertEqual(status, 404, data)
                status, data = self.http_request(
                    base, "POST", "/api/projects/proj/terminal/missing/input", {"data": "x"}
                )
                self.assertEqual(status, 404, data)
                status, data = self.http_request(base, "GET", "/api/projects/nope/terminal/start")
                self.assertEqual(status, 404, data)

    def test_terminal_runner_and_agent_links_routes(self):
        board.board_join({"room": "room1", "author": "ext-1", "project": "proj"})
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, model, state, spawned_by, created_at) "
                "VALUES ('owned-x', 'proj', 'room1', 'worker', 'fake', 'fake-model', 'idle', 'human', ?)",
                (board._now_iso(),),
            )
        )
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(
                base, "POST", "/api/projects/proj/terminal/run", {"command": "echo hello-terminal"}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["exit_code"], 0)
            self.assertIn("hello-terminal", data["output"])
            self.assertIn("duration_ms", data)
            self.assertEqual(data["cwd"], str(self.home.resolve()))
            status, data = self.http_request(
                base, "POST", "/api/projects/proj/terminal/run", {"command": "   "}
            )
            self.assertEqual(status, 400, data)

            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            self.assertEqual(status, 200, data)
            handles = [item["handle"] for item in data["external"]]
            self.assertIn("ext-1", handles)
            self.assertNotIn("human", handles)
            self.assertNotIn("owned-x", handles)
            self.assertEqual(data["rooms"], ["room1"])
            ext = next(item for item in data["external"] if item["handle"] == "ext-1")
            # Without an explicit link row the checks are seeded from room memberships.
            self.assertEqual(ext["rooms"], ["room1"])
            self.assertEqual(ext["member_rooms"], ["room1"])

            status, data = self.http_request(
                base, "PUT", "/api/projects/proj/agents/ext-1", {"rooms": ["room1"]}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["link"]["rooms"], ["room1"])
            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            ext = next(item for item in data["external"] if item["handle"] == "ext-1")
            self.assertEqual(ext["rooms"], ["room1"])

            status, data = self.http_request(
                base, "PUT", "/api/projects/proj/agents/ext-1", {"rooms": ["nope"]}
            )
            self.assertEqual(status, 400, data)
            status, data = self.http_request(
                base, "PUT", "/api/projects/proj/agents/owned-x", {"rooms": ["room1"]}
            )
            self.assertEqual(status, 400, data)
            status, data = self.http_request(
                base, "PUT", "/api/projects/proj/agents/human", {"rooms": ["room1"]}
            )
            self.assertEqual(status, 400, data)

            status, data = self.http_request(base, "DELETE", "/api/projects/proj/agents/ext-1")
            self.assertEqual(status, 200, data)
            # A disconnected external agent leaves the main external list
            # instead of lingering forever as an offline card with no rooms.
            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            self.assertNotIn("ext-1", [item["handle"] for item in data["external"]])
            gone = next(item for item in data["disconnected"] if item["handle"] == "ext-1")
            self.assertTrue(gone["disconnected"])
            self.assertEqual(gone["rooms"], [])
            self.assertEqual(gone["member_rooms"], [])
            # The old empty link row from earlier versions stays out of the
            # main list too.
            board._write(
                lambda con: con.execute(
                    "INSERT OR REPLACE INTO project_agent_links (project, handle, rooms, updated_at) "
                    "VALUES ('proj', 'ghost-1', '[]', ?)",
                    (board._now_iso(),),
                )
            )
            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            self.assertNotIn("ghost-1", [item["handle"] for item in data["external"]])
            self.assertIn("ghost-1", [item["handle"] for item in data["disconnected"]])

            status, data = self.http_request(base, "GET", "/api/projects/nope/git/status")
            self.assertEqual(status, 404, data)

    def test_disconnected_external_agent_hidden_but_history_kept(self):
        board.board_join({"room": "room1", "author": "ext-r", "project": "proj"})
        board.board_post({"room": "room1", "author": "ext-r", "kind": "note", "body": "keep this history"})
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            self.assertEqual(status, 200, data)
            self.assertIn("ext-r", [item["handle"] for item in data["external"]])
            status, data = self.http_request(base, "DELETE", "/api/projects/proj/agents/ext-r")
            self.assertEqual(status, 200, data)
            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            self.assertEqual(status, 200, data)
            self.assertNotIn("ext-r", [item["handle"] for item in data["external"]])
            self.assertIn("ext-r", [item["handle"] for item in data["disconnected"]])
            # Old messages stay in the room history; the agent leaves Connected.
            status, state = self.http_request(base, "GET", "/api/state?room=room1")
            self.assertEqual(status, 200, state)
            roster = [entry["author"] for entry in state["room"]["roster"]]
            self.assertNotIn("ext-r", roster)
            bodies = [msg.get("body") for msg in state["room"]["messages"]]
            self.assertIn("keep this history", bodies)
            # Revoked access still holds until the human re-grants rooms.
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_post({"room": "room1", "author": "ext-r", "kind": "note", "body": "blocked"})
            status, data = self.http_request(
                base, "PUT", "/api/projects/proj/agents/ext-r", {"rooms": ["room1"]}
            )
            self.assertEqual(status, 200, data)
            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            self.assertIn("ext-r", [item["handle"] for item in data["external"]])
            self.assertNotIn("ext-r", [item["handle"] for item in data["disconnected"]])
            ext = next(item for item in data["external"] if item["handle"] == "ext-r")
            self.assertEqual(ext["rooms"], ["room1"])

    def test_retired_owned_agent_leaves_room_roster(self):
        board.board_join({"room": "room1", "author": "human", "project": "proj"})
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, model, state, spawned_by, created_at) "
                "VALUES ('owned-ret', 'proj', 'room1', 'worker', 'fake', 'fake-model', 'idle', 'human', ?)",
                (board._now_iso(),),
            )
        )
        with self.running_server(with_master=False) as (base, httpd):
            status, state = self.http_request(base, "GET", "/api/state?room=room1")
            self.assertEqual(status, 200, state)
            roster = [entry["author"] for entry in state["room"]["roster"]]
            self.assertIn("owned-ret", roster)
            board._write(
                lambda con: con.execute(
                    "UPDATE owned_agents SET state = 'retired', stop_reason = 'human' WHERE handle = 'owned-ret'"
                )
            )
            status, state = self.http_request(base, "GET", "/api/state?room=room1")
            roster = [entry["author"] for entry in state["room"]["roster"]]
            self.assertNotIn("owned-ret", roster)

    def test_external_agent_room_links_enforce_access(self):
        board.board_join({"room": "room1", "author": "ext-2", "project": "proj"})
        board.board_join({"room": "room2", "author": "human", "project": "proj"})
        board.board_join({"room": "room1", "author": "human"})
        # No explicit link row yet: legacy access is unrestricted.
        board.board_post({"room": "room2", "author": "ext-2", "kind": "note", "body": "room2 note"})
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(
                base, "PUT", "/api/projects/proj/agents/ext-2", {"rooms": []}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["link"]["rooms"], [])
            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            self.assertNotIn("ext-2", [item["handle"] for item in data["external"]])
            gone = next(item for item in data["disconnected"] if item["handle"] == "ext-2")
            self.assertEqual(gone["rooms"], [])
            self.assertEqual(gone["member_rooms"], [])
            self.assertTrue(gone["disconnected"])
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_post({"room": "room1", "author": "ext-2", "kind": "note", "body": "blocked"})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_join({"room": "room2", "author": "ext-2"})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_inbox({"room": "room1", "author": "ext-2"})
            with self.assertRaisesRegex(board.BoardError, "no linked rooms"):
                board.board_inbox({"project": "proj", "author": "ext-2"})
            # The human is never restricted by external agent links.
            board.board_post({"room": "room1", "author": "human", "kind": "note", "body": "human ok"})

            status, data = self.http_request(
                base, "PUT", "/api/projects/proj/agents/ext-2", {"rooms": ["room1"]}
            )
            self.assertEqual(status, 200, data)
            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            ext = next(item for item in data["external"] if item["handle"] == "ext-2")
            self.assertEqual(ext["rooms"], ["room1"])
            self.assertEqual(ext["member_rooms"], ["room1"])
            board.board_post({"room": "room1", "author": "ext-2", "kind": "note", "body": "allowed"})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_post({"room": "room2", "author": "ext-2", "kind": "note", "body": "blocked"})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_inbox({"project": "proj", "room": "room2", "author": "ext-2"})
            status, data = self.http_request(base, "DELETE", "/api/projects/proj/agents/ext-2")
            self.assertEqual(status, 200, data)
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_post({"room": "room1", "author": "ext-2", "kind": "note", "body": "blocked again"})

    def test_owned_agent_room_endpoint(self):
        board.board_join({"room": "room2", "author": "human", "project": "proj"})
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, model, state, spawned_by, created_at) "
                "VALUES ('owned-r', 'proj', 'room1', 'worker', 'fake', 'fake-model', 'idle', 'human', ?)",
                (board._now_iso(),),
            )
        )
        with self.running_server(with_master=True) as (base, httpd):
            status, data = self.http_request(
                base, "POST", "/api/owned/owned-r/room", {"room": "room2"}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["agent"]["room"], "room2")
            status, data = self.http_request(
                base, "POST", "/api/owned/owned-r/room", {"room": "nope"}
            )
            self.assertEqual(status, 404, data)
            status, data = self.http_request(
                base, "POST", "/api/owned/missing/room", {"room": "room1"}
            )
            self.assertEqual(status, 404, data)

    @unittest.skipIf(os.name == "nt", "shell sleep timing differs on Windows")
    def test_terminal_runner_times_out(self):
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(
                base,
                "POST",
                "/api/projects/proj/terminal/run",
                {"command": "sleep 5", "timeout": 0.4},
            )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["timed_out"])
            self.assertIn("timed out", data["output"])
            self.assertLess(data["duration_ms"], 4000)


class ProvidersFileTest(MasterServiceTestCase):
    def test_missing_file_means_no_credentials(self):
        self.assertEqual(ms.load_providers(self.home / "providers.toml"), {})

    def test_insecure_mode_is_refused_without_leaking_secrets(self):
        path = self.write_providers('[providers.fake]\napi_key = "super-secret-xyz"\n', mode=0o644)
        with self.assertRaises(ms.MasterServiceError) as caught:
            ms.load_providers(path)
        self.assertIn("0600", str(caught.exception))
        self.assertNotIn("super-secret-xyz", str(caught.exception))
        os.chmod(path, 0o600)
        with self.fake_keyring() as fake:
            loaded = ms.load_providers(path)
            self.assertNotIn("api_key", loaded["fake"])
            self.assertEqual(
                fake.store[("agent-board", "provider:fake:api_key")],
                "super-secret-xyz",
            )
            self.assertNotIn("super-secret-xyz", path.read_text(encoding="utf-8"))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_legacy_secrets_import_once_and_rewrite_without_them(self):
        path = self.write_providers(
            "[providers.cursor]\n"
            'api_key = "legacy-cursor-key"\n'
            'model = "auto"\n'
            "[providers.opencode]\n"
            'password = "legacy-opencode-password"\n'
            'base_url = "http://127.0.0.1:4096"\n'
        )
        with self.fake_keyring() as fake:
            loaded = ms.load_providers(path)
            self.assertEqual(
                loaded,
                {
                    "cursor": {"model": "auto"},
                    "opencode": {"base_url": "http://127.0.0.1:4096"},
                },
            )
            self.assertEqual(
                fake.store,
                {
                    ("agent-board", "provider:cursor:api_key"): "legacy-cursor-key",
                    ("agent-board", "provider:opencode:password"): "legacy-opencode-password",
                },
            )
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("legacy-cursor-key", text)
            self.assertNotIn("legacy-opencode-password", text)
            self.assertIn('model = "auto"', text)
            self.assertIn('base_url = "http://127.0.0.1:4096"', text)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            # A newer keyring value is not overwritten by a stale file (already rewritten).
            fake.store[("agent-board", "provider:cursor:api_key")] = "newer-key"
            self.assertEqual(ms.load_providers(path), loaded)
            self.assertEqual(
                fake.store[("agent-board", "provider:cursor:api_key")], "newer-key"
            )

    def test_legacy_secrets_refused_without_keyring(self):
        path = self.write_providers(
            '[providers.cursor]\napi_key = "legacy-secret-value"\n'
        )
        with mock.patch.dict(sys.modules, {"keyring": None}):
            with self.assertRaises(ms.MasterServiceError) as caught:
                ms.load_providers(path)
        message = str(caught.exception)
        self.assertIn("keyring", message.lower())
        self.assertNotIn("legacy-secret-value", message)
        # The legacy file is untouched when import is refused.
        self.assertIn("legacy-secret-value", path.read_text(encoding="utf-8"))

    def test_modes_other_than_0600_are_refused(self):
        for mode in (0o640, 0o604, 0o400, 0o700):
            path = self.write_providers("[providers.fake]\n", mode=mode)
            with self.assertRaises(ms.MasterServiceError, msg=oct(mode)):
                ms.load_providers(path)

    def test_table_styles_and_invalid_toml(self):
        path = self.write_providers('[backends.opencode]\nbase_url = "http://x"\n')
        self.assertEqual(ms.load_providers(path), {"opencode": {"base_url": "http://x"}})
        path = self.write_providers('[fake]\nreplies = ["hi"]\n')
        self.assertEqual(ms.load_providers(path), {"fake": {"replies": ["hi"]}})
        path = self.write_providers("this is not = [toml\n")
        with self.assertRaises(ms.MasterServiceError) as caught:
            ms.load_providers(path)
        self.assertIn("TOML", str(caught.exception))

    def test_providers_public_never_returns_secret_values(self):
        self.write_providers('[providers.fake]\napi_key = "very-secret-key"\nreplies = ["hidden"]\n')
        self.enable_fake()
        with self.fake_keyring() as fake:
            service = self.make_service()
            info = service.providers_public()
            text = json.dumps(info)
            self.assertNotIn("very-secret-key", text)
            self.assertNotIn("hidden", text)
            fake_info = info["fake"]
            self.assertTrue(fake_info["configured"])
            self.assertTrue(fake_info["ready"])
            self.assertEqual(fake_info["max_agents"], 5)
            self.assertEqual(fake_info["live_agents"], 0)
            self.assertEqual(fake_info["credential_fields"], [])
            self.assertIsNone(fake_info["installed"])
            self.assertIsNone(fake_info["version"])
            self.assertIsNone(fake_info["path"])
            self.assertIsNone(fake_info["install_command"])
            self.assertIsNone(service.snapshot()["config_error"])
            self.assertEqual(
                fake.store[("agent-board", "provider:fake:api_key")],
                "very-secret-key",
            )

            os.chmod(self.home / "providers.toml", 0o644)
            snap = service.snapshot()
            self.assertIn("0600", snap["config_error"])
            self.assertFalse(snap["providers"]["fake"]["configured"])
            self.assertNotIn("very-secret-key", json.dumps(snap))
            with self.assertRaises(ms.MasterServiceError) as caught:
                service.spawn("proj", "room1", "fake", "fake-model")
            self.assertIn("0600", str(caught.exception))


class LimitsTest(MasterServiceTestCase):
    def test_defaults_and_overrides(self):
        limits = board._read(ms.load_limits)
        self.assertEqual(limits["tokens_per_hour"], 2_000_000)
        self.assertEqual(limits["per_project_max_agents"], 8)
        self.assertTrue(limits["providers"]["opencode"]["enabled"])
        self.assertFalse(limits["providers"]["omniroute"]["enabled"])
        self.assertEqual(
            limits["providers"]["opencode"]["allowed_models"],
            ["opencode/deepseek-v4.1-flash-free", "opencode/big-pickle"],
        )
        self.assertEqual(
            limits["providers"]["cursor"]["allowed_models"], ["default", "composer-2.5"]
        )

        self.write_setting("providers", {"fake": {"enabled": True, "max_agents": 3, "allowed_models": ["a", "b"]}})
        self.write_setting("per_project_max_agents", 2)
        self.write_setting("limits", {"providers": {"fake": {"max_agents": 4}}, "tokens_per_hour": 5000})
        limits = board._read(ms.load_limits)
        self.assertEqual(limits["providers"]["fake"], {"enabled": True, "max_agents": 4, "allowed_models": ["a", "b"]})
        self.assertEqual(limits["per_project_max_agents"], 2)
        self.assertEqual(limits["tokens_per_hour"], 5000)

    def test_invalid_settings_json_is_reported(self):
        board._write(lambda con: con.execute("INSERT INTO settings (key, value) VALUES ('providers', '{bad')"))
        with self.assertRaises(ms.MasterServiceError) as caught:
            board._read(ms.load_limits)
        self.assertIn("valid JSON", str(caught.exception))

    def test_string_allowed_models_is_normalised(self):
        self.write_setting("providers", {"fake": {"enabled": True, "max_agents": 1, "allowed_models": "*"}})
        limits = board._read(ms.load_limits)
        self.assertEqual(limits["providers"]["fake"]["allowed_models"], ["*"])

    def test_cursor_auto_is_read_as_catalogue_default(self):
        self.write_setting(
            "providers",
            {"cursor": {"enabled": True, "max_agents": 2, "allowed_models": ["auto", "default", "composer-2"]}},
        )
        limits = board._read(ms.load_limits)
        self.assertEqual(limits["providers"]["cursor"]["allowed_models"], ["default", "composer-2"])


class SpawnTest(MasterServiceTestCase):
    def test_spawn_and_list_with_fake_backend(self):
        self.write_providers('[providers.fake]\nreplies = ["pong"]\ntotal_tokens = 77\n')
        self.enable_fake()
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model", brief="be brief", spawned_by="human")
        self.assertEqual(agent["handle"], "fake-1")
        self.assertEqual(agent["project"], "proj")
        self.assertEqual(agent["room"], "room1")
        self.assertEqual(agent["role"], "worker")
        self.assertEqual(agent["provider"], "fake")
        self.assertEqual(agent["model"], "fake-model")
        self.assertEqual(agent["state"], "idle")
        self.assertEqual(agent["brief"], "be brief")
        self.assertEqual(agent["spawned_by"], "human")
        self.assertTrue(agent["provider_chat"])
        # The brief is sent as the first prompt during spawn.
        self.assertIsNotNone(agent["last_run_at"])
        self.assertEqual([a["handle"] for a in service.list()], ["fake-1"])
        self.assertEqual([a["handle"] for a in service.list(project="proj")], ["fake-1"])
        self.assertEqual(service.list(project="default"), [])

        second = service.spawn("proj", "room1", "fake", "", brief="uses default model")
        self.assertEqual(second["handle"], "fake-2")
        self.assertEqual(second["model"], "fake-model")
        self.assertEqual([a["handle"] for a in service.list()], ["fake-1", "fake-2"])

    def test_provider_config_gets_credentials_and_agent_board_mcp_server(self):
        self.write_providers('[providers.fake]\nreplies = ["captured"]\n')
        self.enable_fake()
        captured = []

        def factory(provider, settings):
            captured.append((provider, dict(settings)))
            return ms.create_backend(provider, settings)

        service = self.make_service(backend_factory=factory)
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        provider, settings = captured[0]
        self.assertEqual(provider, "fake")
        self.assertEqual(settings["replies"], ["captured"])
        self.assertEqual(settings["handle"], agent["handle"])
        self.assertEqual(settings["room"], "room1")
        server_entry = settings["mcpServers"]["agent-board"]
        self.assertTrue(server_entry["command"])
        self.assertTrue(str(server_entry["args"][0]).endswith("server.py"))
        self.assertEqual(server_entry["env"]["AGENT_BOARD_HANDLE"], agent["handle"])
        self.assertEqual(server_entry["env"]["AGENT_BOARD_ROOM"], "room1")

    def test_mcp_servers_passed_to_create_and_resume(self):
        self.write_providers('[providers.fake]\nreplies = ["one", "two"]\n')
        self.enable_fake()
        calls = []

        class RecordingBackend(FakeBackend):
            def create(self, cwd, *, name=None, model, mcp_servers=None):
                calls.append(("create", name, mcp_servers))
                return super().create(cwd, name=name, model=model, mcp_servers=mcp_servers)

            def resume(self, cwd, agent_id, *, model, mcp_servers=None):
                calls.append(("resume", agent_id, mcp_servers))
                return super().resume(cwd, agent_id, model=model, mcp_servers=mcp_servers)

        service = self.make_service(backend_factory=lambda provider, settings: RecordingBackend())
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        expected = ms.agent_mcp_servers(board, agent["handle"], "room1")
        self.assertEqual(calls[0][0], "create")
        self.assertEqual(calls[0][1], agent["handle"])
        self.assertEqual(calls[0][2], expected)
        entry = expected["agent-board"]
        self.assertTrue(str(entry["args"][0]).endswith("server.py"))
        self.assertEqual(
            entry["env"],
            {
                "AGENT_BOARD_HANDLE": agent["handle"],
                "AGENT_BOARD_ROOM": "room1",
                "AGENT_BOARD_HOME": str(board.HOME),
                "AGENT_BOARD_DB": str(board.DB_PATH),
            },
        )
        service.prompt(agent["handle"], "hello")
        self.assertEqual(calls[1][0], "resume")
        self.assertEqual(calls[1][1], agent["provider_chat"])
        self.assertEqual(calls[1][2], expected)

        # A fresh service resumes the stored provider chat and still passes MCP config.
        calls.clear()
        restarted = self.make_service(backend_factory=lambda provider, settings: RecordingBackend())
        restarted.prompt(agent["handle"], "again")
        self.assertEqual([call[0] for call in calls], ["resume"])
        self.assertEqual(calls[0][2], expected)

    def test_handles_skip_existing_members_and_retired_rows(self):
        self.enable_fake()
        board.board_join({"room": "room1", "author": "fake-1", "project": "proj"})
        service = self.make_service()
        first = service.spawn("proj", "room1", "fake", "fake-model")
        self.assertEqual(first["handle"], "fake-2")
        service.retire(first["handle"])
        second = service.spawn("proj", "room1", "fake", "fake-model")
        self.assertEqual(second["handle"], "fake-3")

    def test_disabled_and_unknown_providers_are_refused(self):
        self.enable_fake(max_agents=2)
        board._write(
            lambda con: con.execute(
                "UPDATE settings SET value = ? WHERE key = 'providers'",
                (json.dumps({"fake": {"enabled": False, "max_agents": 2, "allowed_models": ["*"]}}),),
            )
        )
        service = self.make_service()
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "room1", "fake", "fake-model")
        self.assertIn("disabled", str(caught.exception))
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "room1", "nope", "fake-model")
        self.assertIn("not configured", str(caught.exception))

    def test_optional_requested_handle(self):
        self.enable_fake()
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model", handle="builder-1")
        self.assertEqual(agent["handle"], "builder-1")
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "room1", "fake", "fake-model", handle="builder-1")
        self.assertEqual(caught.exception.status, 409)
        self.assertIn("already taken", str(caught.exception))
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "room1", "fake", "fake-model", handle="human")
        self.assertEqual(caught.exception.status, 409)

    def test_allowed_models_are_enforced(self):
        self.enable_fake(allowed_models=["fake-model", "other-model"])
        service = self.make_service()
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "room1", "fake", "forbidden-model")
        self.assertIn("not allowed", str(caught.exception))
        self.assertEqual(service.list(), [])
        ok = service.spawn("proj", "room1", "fake", "other-model")
        self.assertEqual(ok["model"], "other-model")

    def test_wildcard_model_allows_any_model(self):
        self.enable_fake(allowed_models=["*"])
        service = self.make_service()
        ok = service.spawn("proj", "room1", "fake", "any-model-at-all")
        self.assertEqual(ok["model"], "any-model-at-all")

    def test_provider_max_agents_limit(self):
        self.enable_fake(max_agents=1, per_project=5)
        service = self.make_service()
        first = service.spawn("proj", "room1", "fake", "fake-model")
        second = service.spawn("proj", "room1", "fake", "fake-model")
        self.assertEqual(first["state"], "idle")
        self.assertEqual(second["handle"], "fake-2")
        self.assertEqual(service.snapshot()["providers"]["fake"]["live_agents"], 0)

        board._write(
            lambda con: con.execute(
                "UPDATE owned_agents SET state = 'running' WHERE handle = ?",
                (first["handle"],),
            )
        )
        self.assertEqual(service.snapshot()["providers"]["fake"]["live_agents"], 1)
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.prompt(second["handle"], "start work")
        message = str(caught.exception)
        self.assertIn("Reached max concurrent agents", message)
        self.assertIn("1/1", message)
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(ms.MasterServiceError) as brief_caught:
            service.spawn("proj", "room1", "fake", "fake-model", brief="start now")
        self.assertIn("Reached max concurrent agents", str(brief_caught.exception))

        board._write(
            lambda con: con.execute(
                "UPDATE owned_agents SET state = 'idle' WHERE handle = ?",
                (first["handle"],),
            )
        )
        reply = service.prompt(second["handle"], "start work")
        self.assertEqual(reply["agent"]["state"], "idle")

    def test_per_project_max_agents_limit(self):
        self.enable_fake(max_agents=5, per_project=1)
        service = self.make_service()
        service.spawn("proj", "room1", "fake", "fake-model")
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "room1", "fake", "fake-model")
        self.assertIn("project proj is at its limit", str(caught.exception))
        self.add_project_and_room()
        other = service.spawn("other", "room2", "fake", "fake-model")
        self.assertEqual(other["project"], "other")
        self.assertEqual(other["handle"], "fake-2")

    def test_unknown_project_room_and_wrong_project(self):
        self.enable_fake()
        service = self.make_service()
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("missing", "room1", "fake", "fake-model")
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "missing", "fake", "fake-model")
        self.assertEqual(caught.exception.status, 404)
        self.add_project_and_room()
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "room2", "fake", "fake-model")
        self.assertIn("belongs to project", str(caught.exception))

    def test_brief_and_model_validation(self):
        self.enable_fake(allowed_models=["*"])
        service = self.make_service()
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "room1", "fake", "x", brief="a" * (17 * 1024))
        self.assertIn("brief is too large", str(caught.exception))
        with self.assertRaises(ms.MasterServiceError):
            service.spawn("proj", "room1", "", "x")


class PromptRetireTest(MasterServiceTestCase):
    def test_prompt_uses_scripted_replies_and_records_usage(self):
        self.write_providers('[providers.fake]\nreplies = ["first reply", "second reply"]\ntotal_tokens = [40, 60]\n')
        self.enable_fake()
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        first = service.prompt(agent["handle"], "hello")
        self.assertEqual(first["reply"], "first reply")
        self.assertEqual(first["status"], "finished")
        self.assertEqual(first["tokens"], 40)
        self.assertEqual(first["usage"], {"total_tokens": 40})
        self.assertEqual(first["agent"]["state"], "idle")
        self.assertIsNotNone(first["agent"]["last_run_at"])
        self.assertIsNone(first["agent"]["last_error"])
        second = service.prompt(agent["handle"], "again")
        self.assertEqual(second["reply"], "second reply")
        self.assertEqual(second["tokens"], 60)
        rows = self.query("SELECT handle, project, provider, model, tokens FROM token_usage ORDER BY id")
        self.assertEqual(
            rows,
            [
                {"handle": agent["handle"], "project": "proj", "provider": "fake", "model": "fake-model", "tokens": 40},
                {"handle": agent["handle"], "project": "proj", "provider": "fake", "model": "fake-model", "tokens": 60},
            ],
        )
        snap = service.snapshot(project="proj")
        self.assertEqual(snap["usage"], {"tokens_hour": 100, "tokens_per_hour": 2_000_000})
        self.assertEqual(snap["owned"][0]["tokens_hour"], 100)
        self.assertNotIn("brief", snap["owned"][0])
        self.assertNotIn("provider_chat", snap["owned"][0])

    def test_prompt_validation_and_unknown_handle(self):
        self.enable_fake()
        service = self.make_service()
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.prompt("nobody", "hi")
        self.assertEqual(caught.exception.status, 404)
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.prompt(agent["handle"], "   ")
        self.assertIn("text is required", str(caught.exception))
        with self.assertRaises(ms.MasterServiceError):
            service.prompt(agent["handle"], "x" * (33 * 1024))

    def test_retire_hides_agent_and_blocks_prompts(self):
        self.enable_fake()
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        retired = service.retire(agent["handle"])
        self.assertEqual(retired["state"], "retired")
        self.assertEqual(retired["stop_reason"], "human")
        self.assertEqual(service.list(), [])
        self.assertEqual([a["handle"] for a in service.list(include_retired=True)], [agent["handle"]])
        self.assertEqual(service.retire(agent["handle"])["state"], "retired")
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.prompt(agent["handle"], "hello")
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.retire("missing")
        self.assertEqual(caught.exception.status, 404)

    def test_retire_by_master_sets_stop_reason(self):
        self.enable_fake()
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        retired = service.retire(agent["handle"], by="master-1")
        self.assertEqual(retired["stop_reason"], "master")

    def test_failed_turn_stops_agent_and_records_error(self):
        self.enable_fake()

        class FailingAgent:
            agent_id = "fake-chat"

            def send(self, prompt, *, model=None, on_delta=None):
                return FailingRun()

        class FailingRun:
            id = "run-1"
            status = "error"
            total_tokens = 0

            def messages(self):
                yield StreamMessage(type="status", status="error", text="provider exploded")

            def wait(self):
                return RunResult(status="error", usage=None)

            def cancel(self):
                return None

            def text(self):
                return ""

        class FailingBackend(FakeBackend):
            def resume(self, cwd, agent_id, *, model, mcp_servers=None):
                return FailingAgent()

        service = self.make_service(backend_factory=lambda provider, settings: FailingBackend())
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.prompt(agent["handle"], "hello")
        self.assertIn("provider exploded", str(caught.exception))
        row = service.list(include_retired=True)[0]
        self.assertEqual(row["state"], "stopped")
        self.assertEqual(row["stop_reason"], "error")
        self.assertIn("provider exploded", row["last_error"])
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.prompt(agent["handle"], "again", source="wake")
        self.assertIn("stopped", str(caught.exception))
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.prompt(agent["handle"], "again")
        self.assertIn("provider exploded", str(caught.exception))


class WakeLoopTest(MasterServiceTestCase):
    def setUp(self):
        super().setUp()
        self.enable_fake()
        self.service = self.make_service()
        self.agent = self.service.spawn("proj", "room1", "fake", "fake-model")
        self.handle = self.agent["handle"]
        self.prompts = []
        real_prompt = self.service.prompt

        def recording_prompt(handle, text, **kwargs):
            self.prompts.append((handle, text))
            return real_prompt(handle, text, **kwargs)

        self.service.prompt = recording_prompt
        board.board_join({"room": "room1", "author": "worker-2"})

    def post(self, author, body, kind="note", to=None):
        args = {"room": "room1", "author": author, "kind": kind, "body": body}
        if to:
            args["to"] = to
        board.board_post(args)

    def tick(self):
        return self.service.wake_tick(background=False)

    def test_addressed_mail_wakes_once_then_again_for_new_mail(self):
        self.assertEqual(self.tick(), [])
        self.post("worker-2", "please review api.py", to=self.handle)
        self.assertEqual(self.tick(), [self.handle])
        self.assertEqual(len(self.prompts), 1)
        text = self.prompts[0][1]
        self.assertIn("please review api.py", text)
        self.assertIn("board_inbox", text)
        self.assertIn("never post status", text)
        self.assertIn("already has an answer", text)
        self.assertEqual(self.query("SELECT state FROM owned_agents")[0]["state"], "idle")
        self.assertEqual(self.tick(), [], "same mail must not wake twice")
        self.post("human", "one more thing", to=self.handle)
        self.assertEqual(self.tick(), [self.handle])
        self.assertEqual(len(self.prompts), 2)

    def test_wake_waits_for_a_free_concurrent_slot(self):
        self.enable_fake(max_agents=1, per_project=5)
        other = self.service.spawn("proj", "room1", "fake", "fake-model")
        board._write(
            lambda con: con.execute(
                "UPDATE owned_agents SET state = 'running' WHERE handle = ?",
                (self.handle,),
            )
        )
        self.post("human", "please start", to=other["handle"])
        self.assertEqual(self.tick(), [])
        waiting = self.query(
            "SELECT state, last_error FROM owned_agents WHERE handle = ?",
            (other["handle"],),
        )[0]
        self.assertEqual(waiting["state"], "idle")
        self.assertIn("Reached max concurrent agents", waiting["last_error"] or "")
        self.assertEqual(self.prompts, [])

        board._write(
            lambda con: con.execute(
                "UPDATE owned_agents SET state = 'idle' WHERE handle = ?",
                (self.handle,),
            )
        )
        self.assertEqual(self.tick(), [other["handle"]])
        self.assertEqual(len(self.prompts), 1)
        cleared = self.query(
            "SELECT last_error FROM owned_agents WHERE handle = ?",
            (other["handle"],),
        )[0]
        self.assertFalse(cleared["last_error"])

    def test_quiet_and_unaddressed_agent_notes_do_not_wake(self):
        self.post("worker-2", "busy", kind="status")
        self.post("worker-2", "found the bug in parser.py")
        self.post("worker-2", "note for someone else", to="worker-3")
        self.post("worker-2", "token usage 60%", kind="status", to=self.handle)
        self.assertEqual(self.tick(), [])

    def test_human_posts_and_open_tasks_wake(self):
        self.post("human", "everyone: rebase on main")
        self.assertEqual(self.tick(), [self.handle])
        self.post("worker-2", "write tests for api.py", kind="task")
        self.assertEqual(self.tick(), [self.handle])

    def test_master_wakes_only_when_referenced(self):
        master = self.service.spawn("proj", "room1", "fake", "fake-model", role="master")
        master_handle = master["handle"]
        self.post("human", "hello room", kind="note")
        self.post("human", "question for everyone", kind="ask")
        self.post("worker-2", "open task for someone", kind="task")
        self.post("human", "@everyone status?", kind="ask")
        woken = self.tick()
        self.assertNotIn(master_handle, woken)
        self.post("worker-2", "mail foo@master-agent.example", kind="note")
        self.assertEqual(self.tick(), [])
        self.post("worker-2", "hey @master-agent please check this", kind="note")
        self.assertEqual(self.tick(), [master_handle])
        self.post("human", "direct ping", to=master_handle)
        self.assertEqual(self.tick(), [master_handle])

    def test_master_wakes_on_reply_to_its_post(self):
        master = self.service.spawn("proj", "room1", "fake", "fake-model", role="master")
        master_handle = master["handle"]
        with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": master_handle}):
            board.board_post(
                {
                    "room": "room1",
                    "author": master_handle,
                    "kind": "note",
                    "body": "workers: check the tunnel config",
                }
            )
        self.post("worker-2", "unrelated note")
        self.assertEqual(self.tick(), [])
        board.board_post(
            {
                "room": "room1",
                "author": "worker-2",
                "kind": "note",
                "body": "checked, config looks fine",
                "reply_to": self.query(
                    "SELECT MAX(seq) AS s FROM messages WHERE author = ?",
                    (master_handle,),
                )[0]["s"],
            }
        )
        self.assertEqual(self.tick(), [master_handle])
        worker_seq = self.query(
            "SELECT MAX(seq) AS s FROM messages WHERE author = 'worker-2' AND reply_to IS NULL"
        )[0]["s"]
        board.board_post(
            {
                "room": "room1",
                "author": "human",
                "kind": "note",
                "body": "thanks",
                "reply_to": worker_seq,
            }
        )
        self.assertNotIn(master_handle, self.tick())

    def test_answered_asks_are_not_wake_mail(self):
        master = self.service.spawn("proj", "room1", "fake", "fake-model", role="master")
        master_handle = master["handle"]
        board.board_join({"room": "room1", "author": "worker-3"})
        self.post("worker-2", "hey @master-agent what is the API?", kind="ask")
        ask_seq = self.query("SELECT MAX(seq) AS s FROM messages")[0]["s"]
        board.board_post(
            {
                "room": "room1",
                "author": "worker-3",
                "kind": "answer",
                "body": "use v2",
                "reply_to": ask_seq,
            }
        )
        self.assertEqual(self.tick(), [])

    def test_inbox_cursor_and_spawn_time_bound_due_mail(self):
        self.post("human", "before the second agent existed")
        board._write(
            lambda con: con.execute(
                "UPDATE messages SET created_at = ? WHERE seq = (SELECT MAX(seq) FROM messages)",
                (board._now_iso(-60),),
            )
        )
        board._write(
            lambda con: con.execute(
                "UPDATE owned_agents SET created_at = ? WHERE handle = ?",
                (board._now_iso(-120), self.handle),
            )
        )
        later = self.service.spawn("proj", "room1", "fake", "fake-model")
        woken = self.tick()
        self.assertIn(self.handle, woken)
        self.assertNotIn(later["handle"], woken)

        self.post("worker-2", "read already", to=self.handle)
        max_seq = self.query("SELECT MAX(seq) AS s FROM messages")[0]["s"]
        board._write(
            lambda con: con.execute(
                "INSERT INTO members (room, author, joined_at, seen_at, cursor) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(room, author) DO UPDATE SET cursor = excluded.cursor",
                ("room1", self.handle, board._now_iso(), board._now_iso(), max_seq),
            )
        )
        self.service._wake_seen.clear()
        self.assertEqual(self.tick(), [])

    def test_stopped_agents_and_spent_budget_are_not_woken(self):
        self.write_setting("tokens_per_hour", 100)
        board._write(
            lambda con: con.execute(
                "INSERT INTO token_usage (at, handle, project, provider, model, tokens) VALUES (?, ?, ?, ?, ?, ?)",
                (board._now_iso(), self.handle, "proj", "fake", "fake-model", 150),
            )
        )
        self.post("human", "wake up", to=self.handle)
        self.assertEqual(self.tick(), [])
        self.write_setting("tokens_per_hour", 1_000_000)
        board._write(
            lambda con: con.execute(
                "UPDATE owned_agents SET state = 'stopped', stop_reason = 'error' WHERE handle = ?",
                (self.handle,),
            )
        )
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.prompts, [])

    def test_background_wake_loop_runs_turns(self):
        self.service.start_wake_loop(interval=0.05)
        self.post("human", "ping", to=self.handle)
        deadline = time.time() + 5
        while time.time() < deadline and (not self.prompts or self.service._waking):
            time.sleep(0.05)
        self.service.stop_wake_loop()
        self.assertEqual(self.service._waking, set())
        self.assertEqual(len(self.prompts), 1)

    def test_owned_mcp_server_gets_owned_instructions_without_board_wait(self):
        sent = []
        with mock.patch.object(board, "respond", side_effect=lambda mid, result: sent.append(result)):
            with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": self.handle}):
                board.handle({"method": "initialize", "id": 1, "params": {}})
                board.handle({"method": "tools/list", "id": 2})
            with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": ""}):
                board.handle({"method": "initialize", "id": 3, "params": {}})
                board.handle({"method": "tools/list", "id": 4})
        owned_init, owned_tools, plain_init, plain_tools = sent
        self.assertIn("owned agent", owned_init["instructions"])
        self.assertNotIn("idle.py posts online", owned_init["instructions"])
        self.assertNotIn("board_wait", {tool["name"] for tool in owned_tools["tools"]})
        self.assertIn("board_claim", {tool["name"] for tool in owned_tools["tools"]})
        self.assertEqual(plain_init["instructions"], board.INSTRUCTIONS)
        self.assertIn("board_wait", {tool["name"] for tool in plain_tools["tools"]})


class MasterChatHistoryTest(MasterServiceTestCase):
    def test_master_spawn_one_per_project_with_master_intro(self):
        self.write_providers('[providers.fake]\nreplies = ["hi human"]\ntotal_tokens = 5\n')
        self.enable_fake()
        service = self.make_service()
        master = service.spawn("proj", "room1", "fake", "fake-model", role="master")
        self.assertEqual(master["role"], "master")
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("proj", "room1", "fake", "fake-model", role="master")
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(ms.MasterServiceError):
            service.spawn("proj", "room1", "fake", "fake-model", role="boss")
        service.prompt(master["handle"], "what is going on?")
        turns = service.history(master["handle"])
        self.assertEqual(
            [(turn["role"], turn["source"]) for turn in turns],
            [("user", "intro"), ("user", "human"), ("assistant", None)],
        )
        self.assertIn("master agent of project proj", turns[0]["text"])
        self.assertEqual(turns[1]["text"], "what is going on?")
        self.assertEqual(turns[2]["text"], "hi human")
        self.assertEqual(turns[2]["tokens"], 5)
        service.retire(master["handle"])
        again = service.spawn("proj", "room1", "fake", "fake-model", role="master")
        self.assertNotEqual(again["handle"], master["handle"])

    def test_master_handle_defaults_to_master_agent_and_is_configurable(self):
        self.enable_fake()
        service = self.make_service()
        master = service.spawn("proj", "room1", "fake", "fake-model", role="master")
        self.assertEqual(master["handle"], "master-agent")
        service.retire(master["handle"])
        again = service.spawn("proj", "room1", "fake", "fake-model", role="master")
        self.assertEqual(again["handle"], "master-agent-2")
        service.retire(again["handle"])
        named = service.spawn("proj", "room1", "fake", "fake-model", role="master", handle="boss")
        self.assertEqual(named["handle"], "boss")

    def test_human_prompt_retries_an_error_stopped_agent(self):
        self.write_providers('[providers.fake]\nreplies = ["back again"]\n')
        self.enable_fake()
        service = self.make_service()
        master = service.spawn("proj", "room1", "fake", "fake-model", role="master")
        handle = master["handle"]
        service._mark_error(handle, "provider error: boom")
        self.assertEqual(service._get_agent(handle)["state"], "stopped")
        self.assertEqual([t["role"] for t in service.history(handle)], ["error"])
        with self.assertRaises(ms.MasterServiceError):
            service.prompt(handle, "mail", source="wake")
        self.assertEqual(service.prompt(handle, "try again")["reply"], "back again")
        row = service._get_agent(handle)
        self.assertEqual((row["state"], row["stop_reason"], row["last_error"]), ("idle", None, None))
        self.assertNotIn("error", [t["role"] for t in service.history(handle)])
        board._write(lambda con: con.execute(
            "UPDATE owned_agents SET state = 'stopped', stop_reason = 'budget' WHERE handle = ?", (handle,)
        ))
        with self.assertRaises(ms.MasterServiceError):
            service.prompt(handle, "over budget")

    def test_master_spawn_without_room_uses_project_home_room(self):
        self.enable_fake()
        service = self.make_service()
        master = service.spawn("proj", "", "fake", "fake-model", role="master")
        self.assertEqual(master["room"], "room1")
        with self.assertRaises(ms.MasterServiceError):
            service.spawn("proj", "", "fake", "fake-model")

    def test_master_spawn_creates_home_room_when_project_has_no_rooms(self):
        self.enable_fake()
        board.create_project({"id": "empty", "name": "Empty", "root_path": str(self.home)})
        service = self.make_service()
        master = service.spawn("empty", "", "fake", "fake-model", role="master")
        self.assertEqual(master["room"], "empty-master")
        rooms = self.query("SELECT id, project, purpose FROM rooms WHERE project = 'empty'")
        self.assertEqual(
            [(room["id"], room["project"], room["purpose"]) for room in rooms],
            [("empty-master", "empty", "Master agent home room")],
        )
        # A worker still needs a room to exist to be woken in.
        with self.assertRaises(ms.MasterServiceError):
            service.spawn("empty", "", "fake", "fake-model")
        # An unknown project is still a 404, not a room-creation path.
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.spawn("missing", "", "fake", "fake-model", role="master")
        self.assertEqual(caught.exception.status, 404)

    def test_history_records_brief_wake_and_errors_in_order(self):
        self.write_providers('[providers.fake]\nreplies = ["on it", "done"]\n')
        self.enable_fake()
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model", brief="fix the parser")
        handle = agent["handle"]
        board.board_post({"room": "room1", "author": "human", "kind": "note", "body": "ping", "to": handle})
        self.assertEqual(service.wake_tick(background=False), [handle])
        turns = service.history(handle)
        self.assertEqual([(t["role"], t["source"]) for t in turns], [
            ("user", "intro"), ("user", "brief"), ("assistant", None), ("user", "wake"), ("assistant", None),
        ])
        self.assertEqual(turns[1]["text"], "fix the parser")
        self.assertNotIn("you are", turns[3]["text"].split("\n")[0])
        self.assertEqual(service.history(handle, after=turns[2]["id"]), turns[3:])
        self.assertEqual(service.history(handle, limit=1), turns[-1:])

        def broken_send(*args, **kwargs):
            raise RuntimeError("provider exploded")

        backend = service._backends[handle]
        with mock.patch.object(type(backend), "resume", side_effect=broken_send):
            with self.assertRaises(ms.MasterServiceError):
                service.prompt(handle, "again")
        last = service.history(handle)[-2:]
        self.assertEqual([t["role"] for t in last], ["user", "error"])
        self.assertIn("provider exploded", last[1]["text"])
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.history("nobody")
        self.assertEqual(caught.exception.status, 404)

    def test_tool_calls_are_recorded_once_per_call(self):
        self.enable_fake()
        service = self.make_service()
        run = types.SimpleNamespace(
            messages=lambda: [
                StreamMessage(type="tool_call", name="board_inbox", call_id="a", status="running"),
                StreamMessage(type="tool_call", name="board_inbox", call_id="a", status="completed"),
                StreamMessage(type="tool_call", name="board_post", call_id="b"),
                StreamMessage(type="tool_call", name="Shell", call_id="c", args={"command": "ls"}),
                StreamMessage(type="tool_call", name="StrReplace", call_id="d", args={"path": "a.py"}),
            ],
            wait=lambda: RunResult(status="finished"),
            text=lambda: "ok",
            total_tokens=0,
        )
        tools = service._consume_run(run)["tools"]
        self.assertEqual([t["name"] for t in tools], ["board_inbox", "board_post", "Shell", "StrReplace"])
        self.assertEqual(tools[0]["status"], "completed")
        self.assertEqual((tools[2]["kind"], tools[2]["label"]), ("command", "$ ls"))
        self.assertEqual((tools[3]["kind"], tools[3]["label"]), ("edit", "edit a.py"))

    def test_history_drops_tool_calls_after_turn(self):
        self.enable_fake()
        live_seen = {}

        class ToolsAgent:
            agent_id = "fake-chat"

            def send(self, prompt, *, model=None, on_delta=None):
                return ToolsRun()

        class ToolsRun:
            id = "run-tools"
            status = "finished"
            total_tokens = 0

            def messages(self):
                yield StreamMessage(
                    type="tool_call", name="Shell", call_id="c1", status="running", args={"command": "ls"}
                )
                live_seen["tools"] = service.live_tools(agent["handle"])
                yield StreamMessage(
                    type="tool_call",
                    name="Shell",
                    call_id="c1",
                    status="completed",
                    args={"command": "ls"},
                    result={"content": "a\n"},
                )
                yield StreamMessage(type="assistant", text="done")
                yield StreamMessage(type="status", status="finished")

            def wait(self):
                return RunResult(status="finished", usage=None)

            def cancel(self):
                return None

            def text(self):
                return "done"

        class ToolsBackend(FakeBackend):
            def resume(self, cwd, agent_id, *, model, mcp_servers=None):
                return ToolsAgent()

        service = self.make_service(backend_factory=lambda provider, settings: ToolsBackend())
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        service.prompt(agent["handle"], "hello")
        self.assertEqual([t["name"] for t in live_seen["tools"]], ["Shell"])
        self.assertEqual(service.live_tools(agent["handle"]), [])
        assistant = [t for t in service.history(agent["handle"]) if t["role"] == "assistant"]
        self.assertEqual(assistant[-1]["text"], "done")
        self.assertEqual(assistant[-1]["tools"], [])

    def test_consume_run_streams_live_thinking_and_shell_output(self):
        self.enable_fake()
        service = self.make_service()
        snapshots = {}

        def messages():
            yield StreamMessage(type="thinking", text="Let me ")
            snapshots["thinking1"] = service.live_state("live-test")
            yield StreamMessage(type="thinking", text="think")
            snapshots["thinking2"] = service.live_state("live-test")
            yield StreamMessage(
                type="tool_call", name="Shell", call_id="c1", status="running", args={"command": "echo hi"}
            )
            snapshots["exec1"] = service.live_state("live-test")
            yield StreamMessage(type="exec_output", text="hi\n")
            snapshots["exec2"] = service.live_state("live-test")
            yield StreamMessage(
                type="tool_call",
                name="Shell",
                call_id="c1",
                status="completed",
                args={"command": "echo hi"},
                result={"content": "hi\n"},
            )
            snapshots["done"] = service.live_state("live-test")

        run = types.SimpleNamespace(
            messages=messages,
            wait=lambda: RunResult(status="finished"),
            text=lambda: "done",
            total_tokens=0,
        )
        result = service._consume_run(run, "live-test")
        self.assertEqual(snapshots["thinking1"]["thinking"], "Let me ")
        self.assertEqual(snapshots["thinking2"]["thinking"], "Let me think")
        self.assertEqual(snapshots["exec1"]["thinking"], "")
        self.assertEqual(snapshots["exec1"]["exec"]["command"], "echo hi")
        self.assertEqual(snapshots["exec1"]["exec"]["status"], "running")
        self.assertEqual(snapshots["exec2"]["exec"]["output"], "hi\n")
        self.assertIsNone(snapshots["done"]["exec"])
        self.assertEqual(result["tools"][0]["status"], "completed")
        service._live_state.pop("live-test", None)
        service._live_tools.pop("live-test", None)

    def test_async_prompt_and_history_endpoints(self):
        self.write_providers('[providers.fake]\nreplies = ["async reply"]\n')
        self.enable_fake()
        service = ms.MasterService(board)
        master = service.spawn("proj", "room1", "fake", "fake-model", role="master")
        handle = master["handle"]
        with self.running_server(service=service) as (base, httpd):
            status, data = self.http_request(
                base, "POST", f"/api/owned/{handle}/prompt", {"text": "hello", "wait": False}
            )
            self.assertEqual(status, 202, data)
            self.assertTrue(data["started"])
            deadline = time.time() + 5
            turns = []
            while time.time() < deadline:
                status, data = self.http_request(base, "GET", f"/api/owned/{handle}/history")
                turns = data.get("turns", [])
                if len(turns) >= 3 and not service._waking:
                    break
                time.sleep(0.05)
            self.assertEqual(status, 200, data)
            self.assertEqual([t["role"] for t in turns], ["user", "user", "assistant"])
            self.assertEqual(turns[2]["text"], "async reply")
            self.assertEqual(data["agent"]["role"], "master")
            self.assertIn("live", data)
            self.assertEqual(data["live"]["thinking"], "")
            self.assertIsNone(data["live"]["exec"])
            self.assertIsInstance(data["live"]["tools"], list)
            status, data = self.http_request(
                base, "GET", f"/api/owned/{handle}/history?after={turns[1]['id']}"
            )
            self.assertEqual(len(data["turns"]), 1)
            status, data = self.http_request(
                base, "POST", "/api/owned",
                {"project": "proj", "room": "room1", "provider": "fake", "model": "fake-model", "role": "master"},
            )
            self.assertEqual(status, 409, data)
            status, data = self.http_request(base, "GET", "/api/owned/nobody/history")
            self.assertEqual(status, 404, data)


@unittest.skipIf(shutil.which("git") is None, "git is required")
class MasterGitChatTest(MasterServiceTestCase):
    def _git(self, cwd, *args):
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            env={**os.environ, "GIT_EDITOR": "true"},
        )
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        return proc

    def _setup_repo(self):
        repo = self.home / "work"
        repo.mkdir()
        remote = self.home / "remote.git"
        self._git(self.home, "init", "--bare", str(remote))
        self._git(repo, "init", "-b", "main")
        self._git(repo, "config", "user.email", "test@example.com")
        self._git(repo, "config", "user.name", "Test")
        (repo / "README.md").write_text("hello\n", encoding="utf-8")
        self._git(repo, "add", ".")
        self._git(repo, "commit", "-m", "initial")
        self._git(repo, "remote", "add", "origin", str(remote))
        self._git(repo, "push", "-u", "origin", "main")
        board.create_project({"id": "repo", "name": "Repo", "root_path": str(repo)})
        board.board_join({"room": "repo-room", "author": "human", "project": "repo"})
        return repo, remote

    def test_parse_git_chat_command(self):
        cases = {
            "push": "push",
            "  PULL ": "pull",
            "/push": "push",
            "/Pull": "pull",
            "push it": "",
            "": "",
            "push\npull": "",
        }
        for text, want in cases.items():
            self.assertEqual(ms.parse_git_chat_command(text), want, text)

    def test_push_asks_agent_for_commit_message_commits_and_pushes(self):
        self.write_providers('[providers.fake]\nreplies = ["Add greeting file"]\n')
        self.enable_fake()
        service = self.make_service()
        repo, remote = self._setup_repo()
        master = service.spawn("repo", "repo-room", "fake", "fake-model", role="master")
        handle = master["handle"]
        (repo / "greeting.txt").write_text("hi\n", encoding="utf-8")
        result = service.git_command(handle, "push")
        self.assertTrue(result["ok"], result)
        self.assertIn("commit: Add greeting file", result["text"])
        self.assertIn("pushed", result["text"])
        subject = self._git(repo, "log", "-1", "--pretty=%s").stdout.strip()
        self.assertEqual(subject, "Add greeting file")
        local = self._git(repo, "rev-parse", "HEAD").stdout.strip()
        remote_head = self._git(self.home, "--git-dir", str(remote), "rev-parse", "main").stdout.strip()
        self.assertEqual(local, remote_head)
        history = service.history(handle)
        self.assertEqual(history[-1]["source"], "git")
        self.assertTrue(history[-1]["text"].startswith("$ git push"))
        again = service.git_command(handle, "push")
        self.assertTrue(again["ok"], again)
        self.assertIn("nothing to commit", again["text"])

    def test_pull_fetches_remote_commit(self):
        self.write_providers('[providers.fake]\nreplies = ["unused"]\n')
        self.enable_fake()
        service = self.make_service()
        repo, remote = self._setup_repo()
        master = service.spawn("repo", "repo-room", "fake", "fake-model", role="master")
        other = self.home / "other"
        self._git(self.home, "clone", "-b", "main", str(remote), str(other))
        self._git(other, "config", "user.email", "test@example.com")
        self._git(other, "config", "user.name", "Test")
        (other / "from-remote.txt").write_text("remote\n", encoding="utf-8")
        self._git(other, "add", ".")
        self._git(other, "commit", "-m", "remote change")
        self._git(other, "push", "origin", "main")
        result = service.git_command(master["handle"], "pull")
        self.assertTrue(result["ok"], result)
        self.assertIn("pulled", result["text"])
        self.assertTrue((repo / "from-remote.txt").is_file())

    def test_prompt_endpoint_runs_git_command(self):
        self.write_providers('[providers.fake]\nreplies = ["unused"]\n')
        self.enable_fake()
        service = ms.MasterService(board)
        master = service.spawn("proj", "room1", "fake", "fake-model", role="master")
        handle = master["handle"]
        with self.running_server(service=service) as (base, httpd):
            status, data = self.http_request(
                base, "POST", f"/api/owned/{handle}/prompt", {"text": "pull", "wait": False}
            )
            self.assertEqual(status, 200, data)
            self.assertFalse(data["started"])
            self.assertEqual(data["action"], "pull")
            turns = service.history(handle)
            self.assertEqual(turns[-1]["source"], "git")
            self.assertIn("$ git pull", turns[-1]["text"])


class WebApiTest(MasterServiceTestCase):
    def test_hook_features_endpoint(self):
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/hooks/features")
            self.assertEqual(status, 200, data)
            self.assertFalse(data["features"]["freebuff_mail_alert"])
            self.assertTrue(data["features"]["freebuff_guard"])
            self.assertTrue(data["features"]["freebuff_todos"])
            status, data = self.http_request(
                base, "PATCH", "/api/hooks/features", {"features": {"freebuff_mail_alert": True}}
            )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["features"]["freebuff_mail_alert"])
            status, data = self.http_request(base, "GET", "/api/hooks/features")
            self.assertTrue(data["features"]["freebuff_mail_alert"])
            status, data = self.http_request(
                base, "PATCH", "/api/hooks/features", {"features": {"unknown": True}}
            )
            self.assertEqual(status, 400, data)
            status, data = self.http_request(
                base, "PATCH", "/api/hooks/features", {"features": {"freebuff_guard": "yes"}}
            )
            self.assertEqual(status, 400, data)

    def test_brand_seen_is_shared_across_clients(self):
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/state")
            self.assertEqual(status, 200, data)
            self.assertFalse(data["brand_seen"], data)
            status, data = self.http_request(base, "GET", "/api/brand-seen")
            self.assertEqual(status, 200, data)
            self.assertFalse(data["seen"], data)
            status, data = self.http_request(base, "POST", "/api/brand-seen", {"seen": True})
            self.assertEqual(status, 200, data)
            self.assertTrue(data["seen"], data)
            # A second client sees the shared flag, and marking again is harmless.
            status, data = self.http_request(base, "GET", "/api/brand-seen")
            self.assertEqual(status, 200, data)
            self.assertTrue(data["seen"], data)
            status, data = self.http_request(base, "GET", "/api/state")
            self.assertEqual(status, 200, data)
            self.assertTrue(data["brand_seen"], data)
            status, data = self.http_request(base, "POST", "/api/brand-seen", {"seen": True})
            self.assertEqual(status, 200, data)
            status, data = self.http_request(base, "GET", "/api/brand-seen")
            self.assertTrue(data["seen"], data)

    def test_health_and_state_report_stale_server(self):
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/health")
            self.assertEqual(status, 200, data)
            self.assertFalse(data["restart_needed"], data)
            self.assertEqual(data["stale_files"], [])
            with mock.patch.object(webui, "SERVER_STARTED_AT", 0.0):
                status, data = self.http_request(base, "GET", "/api/health")
                self.assertEqual(status, 200, data)
                self.assertTrue(data["restart_needed"], data)
                stale_files = [
                    "git_service.py",
                    "handoff_service.py",
                    "lan_access.py",
                    "master_service.py",
                    "server.py",
                    "terminal_service.py",
                    "voice_service.py",
                    "voice_setup.py",
                    "webui.py",
                ]
                self.assertEqual(sorted(data["stale_files"]), stale_files)
                status, data = self.http_request(base, "GET", "/api/state")
                self.assertEqual(status, 200, data)
                self.assertTrue(data["restart_needed"], data)
                self.assertEqual(sorted(data["stale_files"]), stale_files)

    def test_webui_directive_edits_work_without_live_human_session(self):
        stale = board._now_iso(-board.SESSION_LEASE_S - 60)

        def expire_human(con):
            con.execute("UPDATE members SET seen_at = ? WHERE author = 'human'", (stale,))

        with self.running_server(with_master=False) as (base, httpd):
            board._write(expire_human)
            status, data = self.http_request(
                base,
                "PATCH",
                "/api/projects/proj",
                {"author": "human", "session": "web-test", "name": "Renamed board"},
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["data"]["project"]["name"], "Renamed board")
            row = self.query(
                "SELECT session, seen_at FROM members WHERE author = 'human' AND room = 'room1'"
            )[0]
            self.assertEqual(row["session"], "web-test")
            self.assertGreater(row["seen_at"], stale)

            board._write(expire_human)
            status, data = self.http_request(
                base,
                "PATCH",
                "/api/rooms/room1",
                {"author": "human", "session": "web-test", "purpose": "new directive"},
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["data"]["purpose"], "new directive")

    def test_room_rename_and_clear_history(self):
        board.board_join({"room": "room1", "author": "worker-1", "project": "proj"})
        board.board_post({"room": "room1", "author": "human", "kind": "note", "body": "first"})
        board.board_post({"room": "room1", "author": "worker-1", "kind": "note", "body": "second"})
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(
                base, "POST", "/api/rooms/room1/rename", {"name": "Renamed Chat"}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["data"]["old"], "room1")
            self.assertEqual(data["data"]["new"], "renamed-chat")
            rooms = self.query("SELECT id FROM rooms WHERE project = 'proj'")
            self.assertEqual([row["id"] for row in rooms], ["renamed-chat"])
            messages = self.query("SELECT room FROM messages ORDER BY seq")
            self.assertEqual({row["room"] for row in messages}, {"renamed-chat"})
            members = self.query("SELECT room FROM members")
            self.assertEqual({row["room"] for row in members}, {"renamed-chat"})
            # same name and existing names are refused
            status, data = self.http_request(
                base, "POST", "/api/rooms/renamed-chat/rename", {"name": "renamed-chat"}
            )
            self.assertEqual(status, 400, data)
            board.board_join({"room": "other-room", "author": "human", "project": "proj"})
            status, data = self.http_request(
                base, "POST", "/api/rooms/renamed-chat/rename", {"name": "other-room"}
            )
            self.assertEqual(status, 400, data)
            # clear history removes the messages but keeps the room and members
            status, data = self.http_request(base, "POST", "/api/rooms/renamed-chat/clear", {})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["data"]["cleared"], 2)
            self.assertEqual(self.query("SELECT COUNT(*) AS n FROM messages WHERE room = 'renamed-chat'")[0]["n"], 0)
            self.assertEqual(self.query("SELECT COUNT(*) AS n FROM rooms WHERE id = 'renamed-chat'")[0]["n"], 1)
            self.assertEqual(self.query("SELECT COUNT(*) AS n FROM members WHERE room = 'renamed-chat'")[0]["n"], 2)
            # posting still works after the clear and the rename can be undone
            posted = board.board_post(
                {"room": "renamed-chat", "author": "human", "kind": "note", "body": "fresh"}
            )
            self.assertEqual(posted[1]["room"], "renamed-chat")
            status, data = self.http_request(
                base, "POST", "/api/rooms/renamed-chat/rename", {"name": "room1"}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(self.query("SELECT COUNT(*) AS n FROM rooms WHERE id = 'room1'")[0]["n"], 1)

    def test_unmark_task_reopens_it_for_human_and_master(self):
        board.board_join({"room": "room1", "author": "worker-1", "project": "proj"})
        board.board_join({"room": "room1", "author": "master-1", "project": "proj"})
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, model, "
                "state, spawned_by, created_at) VALUES ('master-1', 'proj', 'room1', "
                "'master', 'fake', 'fake-model', 'idle', 'human', ?)",
                (board._now_iso(),),
            )
        )
        _, posted = board.board_post(
            {"room": "room1", "author": "human", "kind": "task", "body": "fix it"}
        )
        seq = posted["seq"]
        _, claim = board.board_claim_task(
            {"room": "room1", "author": "worker-1", "seq": seq}
        )
        self.assertTrue(claim["claimed"])
        board.board_post(
            {"room": "room1", "author": "worker-1", "kind": "answer", "reply_to": seq, "body": "done"}
        )
        _, open_tasks = board.board_tasks({"room": "room1"})
        self.assertEqual(open_tasks["tasks"], [])
        # A worker cannot unmark a task.
        with self.assertRaises(board.BoardError):
            board.board_unmark_task({"room": "room1", "author": "worker-1", "seq": seq})
        # The project's master agent can unmark it: Done is removed and the claim cleared.
        with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": "master-1"}):
            text, unmarked = board.board_unmark_task(
                {"room": "room1", "author": "master-1", "seq": seq}
            )
        self.assertIn("unmarked task", text)
        self.assertTrue(unmarked["unmarked"])
        self.assertIsNone(unmarked["task"]["claimed_by"])
        _, open_tasks = board.board_tasks({"room": "room1"})
        self.assertEqual([t["seq"] for t in open_tasks["tasks"]], [seq])
        # A new answer after the unmark closes the task again.
        board.board_claim_task({"room": "room1", "author": "worker-1", "seq": seq})
        board.board_post(
            {"room": "room1", "author": "worker-1", "kind": "answer", "reply_to": seq, "body": "fixed"}
        )
        _, open_tasks = board.board_tasks({"room": "room1"})
        self.assertEqual(open_tasks["tasks"], [])
        # Unmarking an open task changes nothing.
        _, posted2 = board.board_post(
            {"room": "room1", "author": "human", "kind": "task", "body": "second"}
        )
        text, already = board.board_unmark_task(
            {"room": "room1", "author": "human", "seq": posted2["seq"]}
        )
        self.assertIn("already open", text)
        self.assertFalse(already["unmarked"])
        # Web UI endpoint: a worker is refused, the human can unmark.
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(
                base,
                "POST",
                f"/api/rooms/room1/messages/{seq}/unmark",
                {"author": "worker-1", "session": "web-test"},
            )
            self.assertEqual(status, 400, data)
            # The trusted Web UI human works even when another browser session holds human.
            board._write(
                lambda con: con.execute(
                    "UPDATE members SET session = 'other-live', seen_at = ? "
                    "WHERE author = 'human' AND room = 'room1'",
                    (board._now_iso(),),
                )
            )
            status, data = self.http_request(
                base,
                "POST",
                f"/api/rooms/room1/messages/{seq}/unmark",
                {"author": "human", "session": "stale-session"},
            )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["data"]["unmarked"])
            _, open_tasks = board.board_tasks({"room": "room1"})
            self.assertIn(seq, [t["seq"] for t in open_tasks["tasks"]])

    def test_owned_endpoints_lifecycle(self):
        self.write_providers('[providers.fake]\nreplies = ["brief reply", "api reply"]\ntotal_tokens = [20, 31]\n')
        self.enable_fake(max_agents=3, per_project=2)
        with self.running_server(with_master=True) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/owned")
            self.assertEqual(status, 200, data)
            self.assertTrue(data["ok"])
            self.assertEqual(data["service"], {"running": True})
            self.assertEqual(data["usage"], {"tokens_hour": 0, "tokens_per_hour": 2_000_000})
            self.assertIsInstance(data["providers"], dict)
            self.assertEqual(data["providers"]["fake"]["configured"], True)
            self.assertEqual(data["owned"], [])
            self.assertIsNotNone(httpd.master)

            status, data = self.http_request(
                base,
                "POST",
                "/api/owned",
                {"project": "proj", "room": "room1", "provider": "fake", "model": "fake-model", "brief": "api brief"},
            )
            self.assertEqual(status, 201, data)
            handle = data["agent"]["handle"]
            self.assertEqual(handle, "fake-1")
            self.assertEqual(data["agent"]["state"], "idle")
            self.assertEqual(data["agent"]["tokens_hour"], 20)
            self.assertNotIn("brief", data["agent"])

            status, data = self.http_request(base, "GET", "/api/owned?project=proj")
            self.assertEqual(status, 200, data)
            self.assertEqual([a["handle"] for a in data["owned"]], ["fake-1"])
            self.assertTrue(data["providers"]["fake"]["enabled"])
            self.assertEqual(data["providers"]["fake"]["live_agents"], 0)
            self.assertIsNone(data["config_error"])

            status, data = self.http_request(base, "POST", f"/api/owned/{handle}/prompt", {"text": "ping"})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["reply"], "api reply")
            self.assertEqual(data["tokens"], 31)
            self.assertEqual(data["usage"], {"total_tokens": 31})
            self.assertEqual(data["agent"]["state"], "idle")
            self.assertEqual(data["agent"]["tokens_hour"], 51)

            status, data = self.http_request(base, "GET", "/api/owned")
            self.assertEqual(status, 200, data)
            self.assertEqual(data["usage"]["tokens_hour"], 51)
            self.assertEqual(data["owned"][0]["tokens_hour"], 51)

            status, data = self.http_request(base, "POST", f"/api/owned/{handle}/retire", {})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["agent"]["state"], "retired")
            self.assertEqual(data["agent"]["stop_reason"], "human")
            status, data = self.http_request(base, "GET", "/api/owned")
            self.assertEqual(data["owned"], [])
            self.assertEqual(data["providers"]["fake"]["live_agents"], 0)
            status, data = self.http_request(base, "GET", "/api/owned?include_retired=1")
            self.assertEqual([a["handle"] for a in data["owned"]], [handle])

    def test_owned_restart_revives_stopped_agents(self):
        self.enable_fake(max_agents=3, per_project=3)
        with self.running_server(with_master=True) as (base, httpd):
            status, data = self.http_request(
                base, "POST", "/api/owned",
                {"project": "proj", "room": "room1", "provider": "fake", "model": "fake-model"},
            )
            self.assertEqual(status, 201, data)
            handle = data["agent"]["handle"]

            board._write(
                lambda con: con.execute(
                    "UPDATE owned_agents SET state = 'stopped', stop_reason = 'service-down', "
                    "last_error = 'master service restarted' WHERE handle = ?",
                    (handle,),
                )
            )
            status, data = self.http_request(base, "POST", f"/api/owned/{handle}/restart", {})
            self.assertEqual(status, 200, data)
            self.assertTrue(data["restarted"])
            self.assertEqual(data["agent"]["state"], "idle")
            self.assertIsNone(data["agent"]["stop_reason"])
            self.assertFalse(data["agent"].get("last_error"))

            board._write(
                lambda con: con.execute(
                    "UPDATE owned_agents SET state = 'stopped', stop_reason = 'error', "
                    "last_error = 'provider exploded' WHERE handle = ?",
                    (handle,),
                )
            )
            board.board_post({"room": "room1", "author": "human", "kind": "note", "body": "please wake", "to": handle})
            status, data = self.http_request(base, "POST", f"/api/owned/{handle}/resume", {})
            self.assertEqual(status, 200, data)
            deadline = time.time() + 3
            row = None
            while time.time() < deadline:
                row = self.query("SELECT state, stop_reason, last_error FROM owned_agents WHERE handle = ?", (handle,))[0]
                if row["state"] in ("idle", "running") and not row["last_error"]:
                    break
                time.sleep(0.02)
            self.assertIn(row["state"], ("idle", "running"))
            self.assertIsNone(row["stop_reason"])
            self.assertFalse(row["last_error"])

            board._write(
                lambda con: con.execute(
                    "UPDATE owned_agents SET state = 'running', stop_reason = NULL WHERE handle = ?",
                    (handle,),
                )
            )
            status, data = self.http_request(base, "POST", f"/api/owned/{handle}/restart", {})
            self.assertEqual(status, 409, data)
            self.assertIn("already running", data["error"])

            httpd.master.retire(handle)
            status, data = self.http_request(base, "POST", f"/api/owned/{handle}/restart", {})
            self.assertEqual(status, 404, data)
            self.assertIn("retired", data["error"])

    def test_owned_prompt_attachments_become_file_paths(self):
        self.enable_fake(max_agents=3, per_project=2)
        with self.running_server(with_master=True) as (base, httpd):
            status, data = self.http_request(
                base, "POST", "/api/owned", {"project": "proj", "room": "room1", "provider": "fake", "model": "fake-model"}
            )
            self.assertEqual(status, 201, data)
            handle = data["agent"]["handle"]
            uploads = board.HOME / "uploads"
            uploads.mkdir(parents=True, exist_ok=True)
            (uploads / "abc123-shot.png").write_bytes(b"\x89PNG")

            status, data = self.http_request(
                base,
                "POST",
                f"/api/owned/{handle}/prompt",
                {"text": "look", "attachments": [{"kind": "image", "id": "abc123-shot.png", "name": "shot.png"}]},
            )
            self.assertEqual(status, 200, data)
            status, data = self.http_request(base, "GET", f"/api/owned/{handle}/history")
            user_turn = [t for t in data["turns"] if t["role"] == "user"][-1]
            self.assertTrue(user_turn["text"].startswith("look\n\nAttached files"))
            self.assertIn(str((uploads / "abc123-shot.png").resolve()), user_turn["text"])

            for bad in ("../secret", "missing.png"):
                status, data = self.http_request(
                    base, "POST", f"/api/owned/{handle}/prompt", {"text": "x", "attachments": [{"id": bad}]}
                )
                self.assertEqual(status, 400, data)

    def test_owned_endpoint_errors(self):
        self.enable_fake(allowed_models=["fake-model"])
        with self.running_server(with_master=True) as (base, httpd):
            status, data = self.http_request(
                base, "POST", "/api/owned", {"project": "proj", "room": "room1", "provider": "fake", "model": "nope"}
            )
            self.assertEqual(status, 400, data)
            self.assertFalse(data["ok"])
            self.assertIn("not allowed", data["error"])

            status, data = self.http_request(base, "POST", "/api/owned/nobody/prompt", {"text": "hi"})
            self.assertEqual(status, 404, data)
            self.assertIn("does not exist", data["error"])

            status, data = self.http_request(
                base,
                "POST",
                "/api/owned",
                {"project": "proj", "room": "room1", "provider": "fake", "model": "fake-model"},
                headers={"Origin": "http://evil.example"},
            )
            self.assertEqual(status, 403, data)
            self.assertIn("cross-origin", data["error"])

            status, data = self.http_request(base, "GET", "/api/owned/fake-1/prompt")
            self.assertEqual(status, 405, data)

    def test_background_server_reports_service_not_running(self):
        self.write_providers('[providers.fake]\nreplies = ["x"]\n')
        self.enable_fake()
        with self.running_server(with_master=False) as (base, httpd):
            self.assertIsNone(httpd.master)
            status, data = self.http_request(base, "GET", "/api/owned")
            self.assertEqual(status, 200, data)
            self.assertEqual(data["service"], {"running": False})
            self.assertEqual(data["providers"]["fake"]["configured"], True)
            status, data = self.http_request(
                base,
                "POST",
                "/api/owned",
                {"project": "proj", "room": "room1", "provider": "fake", "model": "fake-model"},
            )
            self.assertEqual(status, 503, data)
            self.assertIn("standalone Web UI", data["error"])
            status, data = self.http_request(base, "POST", "/api/owned/fake-1/prompt", {"text": "hi"})
            self.assertEqual(status, 503, data)

    def test_pick_folder_endpoint(self):
        with self.running_server(with_master=True) as (base, httpd):
            with mock.patch.object(webui, "pick_folder", return_value="/home/xavier/picked") as picker:
                status, data = self.http_request(
                    base, "POST", "/api/system/pick-folder", {"start": str(board.HOME)}
                )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["ok"])
            self.assertTrue(data["picked"])
            self.assertEqual(data["path"], "/home/xavier/picked")
            self.assertEqual(data["data"]["path"], "/home/xavier/picked")
            self.assertEqual(picker.call_args[0][0], board.HOME.resolve())

            with mock.patch.object(webui, "pick_folder", return_value=None):
                status, data = self.http_request(base, "POST", "/api/system/pick-folder", {})
            self.assertEqual(status, 200, data)
            self.assertFalse(data["picked"])
            self.assertIsNone(data["path"])

            status, data = self.http_request(base, "GET", "/api/system/pick-folder")
            self.assertEqual(status, 405, data)
            status, data = self.http_request(
                base, "POST", "/api/system/pick-folder", {"start": 123}
            )
            self.assertEqual(status, 400, data)

    def test_pick_folder_helper_linux(self):
        completed = mock.Mock(returncode=0, stdout="/tmp/picked\n", stderr="")
        with (
            mock.patch.object(webui.sys, "platform", "linux"),
            mock.patch.object(
                webui.shutil,
                "which",
                side_effect=lambda name: "/usr/bin/zenity" if name == "zenity" else None,
            ),
            mock.patch.object(webui.subprocess, "run", return_value=completed) as run,
        ):
            self.assertEqual(webui.pick_folder(Path("/tmp")), "/tmp/picked")
        command = run.call_args[0][0]
        self.assertEqual(command[0], "/usr/bin/zenity")
        self.assertIn("--file-selection", command)
        self.assertIn("--directory", command)
        self.assertIn("--filename=/tmp/", command)

        cancelled = mock.Mock(returncode=1, stdout="", stderr="")
        with (
            mock.patch.object(webui.sys, "platform", "linux"),
            mock.patch.object(
                webui.shutil,
                "which",
                side_effect=lambda name: "/usr/bin/zenity" if name == "zenity" else None,
            ),
            mock.patch.object(webui.subprocess, "run", return_value=cancelled),
        ):
            self.assertIsNone(webui.pick_folder(Path("/tmp")))

        failed = mock.Mock(returncode=1, stdout="", stderr="cannot open display")
        with (
            mock.patch.object(webui.sys, "platform", "linux"),
            mock.patch.object(
                webui.shutil,
                "which",
                side_effect=lambda name: "/usr/bin/zenity" if name == "zenity" else None,
            ),
            mock.patch.object(webui.subprocess, "run", return_value=failed),
        ):
            with self.assertRaises(webui.ApiError) as ctx:
                webui.pick_folder(Path("/tmp"))
        self.assertEqual(ctx.exception.status, 503)
        self.assertIn("cannot open display", str(ctx.exception))

    def test_settings_limits_endpoints(self):
        with self.running_server(with_master=True) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/settings/limits")
            self.assertEqual(status, 200, data)
            self.assertTrue(data["providers"]["opencode"]["enabled"])
            self.assertFalse(data["providers"]["omniroute"]["enabled"])
            self.assertEqual(data["providers"]["cursor"]["allowed_models"], ["default", "composer-2.5"])
            self.assertEqual(data["tokens_per_hour"], 2_000_000)
            self.assertEqual(data["per_project_max_agents"], 8)

            status, data = self.http_request(
                base,
                "PATCH",
                "/api/settings/limits",
                {
                    "providers": {
                        "fake": {"enabled": True, "max_agents": 3, "allowed_models": ["fake-model"]}
                    },
                    "tokens_per_hour": 1_000_000,
                },
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(
                data["providers"]["fake"],
                {"enabled": True, "max_agents": 3, "allowed_models": ["fake-model"]},
            )
            self.assertEqual(data["providers"]["opencode"]["enabled"], True)
            self.assertEqual(data["tokens_per_hour"], 1_000_000)
            self.assertEqual(data["per_project_max_agents"], 8)

            status, data = self.http_request(base, "PATCH", "/api/settings/limits", {"per_project_max_agents": 2})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["per_project_max_agents"], 2)
            self.assertEqual(data["tokens_per_hour"], 1_000_000)
            self.assertEqual(data["providers"]["fake"]["max_agents"], 3)

            status, data = self.http_request(base, "GET", "/api/settings/limits")
            self.assertEqual(status, 200, data)
            self.assertEqual(data["providers"]["fake"]["max_agents"], 3)
            self.assertEqual(data["per_project_max_agents"], 2)

            # Saved in the settings table and readable after a fresh load.
            self.assertEqual(board._read(ms.load_limits)["tokens_per_hour"], 1_000_000)
            self.assertEqual(board._read(ms.load_limits)["per_project_max_agents"], 2)

            # Spawn now uses the limits saved through the API.
            status, data = self.http_request(
                base,
                "POST",
                "/api/owned",
                {"project": "proj", "room": "room1", "provider": "fake", "model": "fake-model"},
            )
            self.assertEqual(status, 201, data)

    def test_settings_limits_validation(self):
        with self.running_server(with_master=True) as (base, httpd):
            bad_bodies = [
                {"tokens_per_hour": -5},
                {"per_project_max_agents": "many"},
                {"providers": {"fake": {"enabled": "yes"}}},
                {"providers": {"fake": {"max_agents": -1}}},
                {"providers": {"fake": {"allowed_models": [""]}}},
                {"providers": {"fake": {"bogus": 1}}},
                {"bogus": 1},
            ]
            for body in bad_bodies:
                status, data = self.http_request(base, "PATCH", "/api/settings/limits", body)
                self.assertEqual(status, 400, (body, data))
                self.assertFalse(data["ok"])
                self.assertTrue(data["error"])

            status, data = self.http_request(
                base,
                "PATCH",
                "/api/settings/limits",
                {"providers": {"fake": {"enabled": True}}},
                headers={"Origin": "http://evil.example"},
            )
            self.assertEqual(status, 403, data)
            self.assertIn("cross-origin", data["error"])

            # Failed patches did not change the stored limits.
            limits = board._read(ms.load_limits)
            self.assertEqual(limits["tokens_per_hour"], 2_000_000)
            self.assertNotIn("fake", limits["providers"])

    def test_http_owned_ignores_spawned_by_and_by(self):
        self.write_providers('[providers.fake]\n')
        self.enable_fake()
        with self.running_server(with_master=True) as (base, httpd):
            status, data = self.http_request(
                base,
                "POST",
                "/api/owned",
                {
                    "project": "proj",
                    "room": "room1",
                    "provider": "fake",
                    "model": "fake-model",
                    "spawned_by": "master-1",
                },
            )
            self.assertEqual(status, 201, data)
            self.assertEqual(data["agent"]["spawned_by"], "human")
            handle = data["agent"]["handle"]
            status, data = self.http_request(
                base, "POST", f"/api/owned/{handle}/retire", {"by": "master-1"}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["agent"]["stop_reason"], "human")

    def test_snapshot_without_master_reads_db(self):
        self.write_providers('[providers.fake]\n')
        self.enable_fake(allowed_models=["*"])
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        service.retire(agent["handle"])
        service.spawn("proj", "room1", "fake", "fake-model")
        snap = ms.snapshot(board, None, project="proj")
        self.assertEqual(snap["service"], {"running": False})
        self.assertEqual([a["handle"] for a in snap["owned"]], ["fake-2"])
        self.assertEqual(snap["providers"]["fake"]["live_agents"], 0)
        self.assertEqual(snap["providers"]["fake"]["configured"], True)


class OwnedFixesTest(MasterServiceTestCase):
    def test_running_rows_marked_service_down_at_startup(self):
        self.enable_fake()
        now = board._now_iso()
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, model, "
                "state, stop_reason, spawned_by, created_at) "
                "VALUES ('fake-1', 'proj', 'room1', 'worker', 'fake', 'fake-model', "
                "'running', NULL, 'human', ?)",
                (now,),
            )
        )
        service = self.make_service()
        row = service.list(include_retired=True)[0]
        self.assertEqual(row["state"], "stopped")
        self.assertEqual(row["stop_reason"], "service-down")

    def test_second_master_process_leaves_running_agents_alone(self):
        self.enable_fake()
        service = self.make_service()
        now = board._now_iso()
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, model, "
                "state, stop_reason, spawned_by, created_at) "
                "VALUES ('fake-1', 'proj', 'room1', 'worker', 'fake', 'fake-model', "
                "'running', NULL, 'human', ?)",
                (now,),
            )
        )
        script = (
            "import master_service as ms, server\n"
            "try:\n"
            "    ms.MasterService(server)\n"
            "except ms.MasterServiceError as exc:\n"
            "    print(exc)\n"
            "else:\n"
            "    print('started')\n"
        )
        env = dict(os.environ, AGENT_BOARD_HOME=str(self.home), AGENT_BOARD_DB=str(board.DB_PATH))
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("already running", proc.stdout)
        row = self.query("SELECT state, stop_reason FROM owned_agents WHERE handle = 'fake-1'")[0]
        self.assertEqual(row["state"], "running")
        self.assertIsNone(row["stop_reason"])
        self.assertEqual(service.list(include_retired=True)[0]["state"], "running")

    def test_live_turn_marked_service_down_can_still_be_stopped(self):
        self.write_providers('[providers.fake]\nreplies = ["unused"]\n')
        self.enable_fake()
        entered = threading.Event()
        release = threading.Event()

        class BlockingBackend(FakeBackend):
            def resume(self, cwd, agent_id, *, model, mcp_servers=None):
                class Agent:
                    agent_id = "fake-chat"

                    def send(self, prompt, *, model=None, on_delta=None):
                        entered.set()
                        if not release.wait(5):
                            raise RuntimeError("test did not release the turn")
                        return FakeBackend({"replies": ["done"]}).resume(
                            cwd, agent_id, model=model, mcp_servers=mcp_servers
                        ).send(prompt, model=model)

                return Agent()

        service = self.make_service(backend_factory=lambda provider, settings: BlockingBackend())
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        handle = agent["handle"]
        thread = threading.Thread(target=lambda: service.prompt(handle, "hello"), daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            board._write(
                lambda con: con.execute(
                    "UPDATE owned_agents SET state = 'stopped', stop_reason = 'service-down' "
                    "WHERE handle = ?",
                    (handle,),
                )
            )
            view = service.snapshot()["owned"]
            row = next(item for item in view if item["handle"] == handle)
            self.assertEqual(row["state"], "running")
            stopped = service.cancel(handle)
            self.assertNotEqual(stopped["state"], "running")
        finally:
            release.set()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())

    def test_cursor_hook_uses_owned_handle_and_room_for_owned_chat(self):
        now = board._now_iso()
        board._write(
            lambda con: con.execute(
                "INSERT INTO owned_agents (handle, project, room, role, provider, model, "
                "provider_chat, state, spawned_by, created_at) "
                "VALUES ('master-agent', 'proj', 'room1', 'master', 'cursor', 'default', "
                "'agent-abc123-xyz', 'idle', 'human', ?)",
                (now,),
            )
        )
        from client import hook

        event = {"conversation_id": "agent-abc123-xyz"}
        args = types.SimpleNamespace(
            room=None, project=None, author=None, client="cursor"
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            room, author, config, project = hook.resolve(args, event)
            self.assertEqual(author, "master-agent")
            self.assertEqual(room, "room1")
            self.assertEqual(project, "proj")
            self.assertEqual(os.environ.get("AGENT_BOARD_HANDLE"), "master-agent")
            text, payload = board.board_post(
                {"room": room, "author": author, "kind": "note", "body": "hello from master"}
            )
        self.assertIn("as master-agent", text)
        self.assertEqual(payload["author"], "master-agent")
        self.assertEqual(payload["room"], "room1")

    def test_prompt_does_not_hold_lock_during_turn(self):
        self.enable_fake()
        entered = threading.Event()
        release = threading.Event()

        class SimpleRun:
            id = "run-1"
            status = "finished"
            total_tokens = 0

            def messages(self):
                yield StreamMessage(type="assistant", text="ok")
                yield StreamMessage(type="status", status="finished")

            def wait(self):
                return RunResult(status="finished", usage=None)

            def cancel(self):
                return None

            def text(self):
                return "ok"

        class BlockingAgent:
            agent_id = "fake-chat"

            def send(self, prompt, *, model=None, on_delta=None):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("test did not release the turn")
                return SimpleRun()

        class BlockingBackend(FakeBackend):
            def resume(self, cwd, agent_id, *, model, mcp_servers=None):
                return BlockingAgent()

        service = self.make_service(backend_factory=lambda provider, settings: BlockingBackend())
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        result = {}

        def run_prompt():
            try:
                result["value"] = service.prompt(agent["handle"], "hello")
            except BaseException as exc:  # pragma: no cover - surfaced below
                result["error"] = exc

        thread = threading.Thread(target=run_prompt, daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            self.assertTrue(
                service._lock.acquire(blocking=False),
                "prompt() kept the master-service lock during the provider turn",
            )
            service._lock.release()
            # Other operations can proceed while the turn is running.
            retired_view = service.retire(agent["handle"])
            self.assertEqual(retired_view["state"], "retired")
        finally:
            release.set()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", result)
        # A retired agent must not be resurrected to idle by a late finish.
        final = service.list(include_retired=True)[0]
        self.assertEqual(final["state"], "retired")

    def test_agent_mcp_env_includes_home_and_db(self):
        self.enable_fake()
        prompts = []

        class RecordingAgent:
            def __init__(self, inner):
                self._inner = inner
                self.agent_id = inner.agent_id

            def send(self, prompt, **kwargs):
                prompts.append(prompt)
                return self._inner.send(prompt, **kwargs)

            def list_messages(self):
                return self._inner.list_messages()

            def close(self):
                self._inner.close()

        class RecordingBackend(FakeBackend):
            def resume(self, cwd, agent_id, **kwargs):
                return RecordingAgent(super().resume(cwd, agent_id, **kwargs))

        def factory(provider, settings):
            backend = RecordingBackend()
            backend.configure(settings)
            return backend

        service = self.make_service(backend_factory=factory)
        self.write_providers('[providers.fake]\nreplies = ["done"]\ntotal_tokens = 12\n')
        agent = service.spawn("proj", "room1", "fake", "fake-model", brief="Ship the fix")
        self.assertEqual(len(prompts), 1)
        self.assertIn("Ship the fix", prompts[0])
        self.assertIn("you are fake-1 in #room1, use board_inbox", prompts[0])
        self.assertEqual(agent["state"], "idle")
        self.assertIsNotNone(agent["last_run_at"])
        snap = service.snapshot(project="proj")
        self.assertEqual(snap["usage"]["tokens_hour"], 12)
        entry = ms.agent_mcp_servers(board, agent["handle"], "room1")["agent-board"]
        self.assertEqual(entry["env"]["AGENT_BOARD_HOME"], str(board.HOME))
        self.assertEqual(entry["env"]["AGENT_BOARD_DB"], str(board.DB_PATH))

    def test_server_env_defaults_for_handle_and_room(self):
        with mock.patch.dict(
            os.environ,
            {"AGENT_BOARD_HANDLE": "builder-1", "AGENT_BOARD_ROOM": "room1"},
        ):
            text, _ = board.call_tool("board_join", {})
            self.assertIn("joined as builder-1", text)
            text, payload = board.call_tool(
                "board_post", {"kind": "status", "body": "online"}
            )
            self.assertEqual(payload["author"], "builder-1")
            self.assertEqual(payload["room"], "room1")
            text, payload = board.call_tool("board_inbox", {})
            self.assertIn("inbox for builder-1 in room1", text)
        # Without the env, missing author/room still fails as before.
        with self.assertRaises(board.BoardError):
            board.call_tool("board_join", {})

    def test_board_post_reminds_unowned_agents_to_idle(self):
        expected = (
            "Reminder: before you finish, check board_inbox and run "
            "client/idle.py room1 --as builder-1 so you stay online for new mail."
        )
        with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": ""}):
            text, payload = board.board_post(
                {"room": "room1", "author": "builder-1", "kind": "note", "body": "hi"}
            )
            self.assertEqual(payload["author"], "builder-1")
            self.assertIn(expected, text)
            human_text, _ = board.board_post(
                {"room": "room1", "author": "human", "kind": "note", "body": "hello"}
            )
            self.assertNotIn("Reminder:", human_text)
            cli = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "client" / "board.py"),
                    "post",
                    "room1",
                    "--as",
                    "cli-agent",
                    "--kind",
                    "note",
                    "--body",
                    "from cli",
                ],
                env={
                    **os.environ,
                    "AGENT_BOARD_HANDLE": "",
                    "AGENT_BOARD_DB": str(board.DB_PATH),
                    "AGENT_BOARD_HOME": str(self.home),
                },
                text=True,
                capture_output=True,
                timeout=20,
            )
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertIn("posted [", cli.stdout)
        self.assertIn(
            "Reminder: before you finish, check board_inbox and run "
            "client/idle.py room1 --as cli-agent so you stay online for new mail.",
            cli.stdout,
        )
        with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": "builder-1"}):
            text, _ = board.board_post(
                {"room": "room1", "author": "builder-1", "kind": "note", "body": "owned"}
            )
        self.assertNotIn("Reminder:", text)

    def test_reserved_owned_handle_refused_without_env_then_allowed(self):
        self.enable_fake()
        self.write_providers("[providers.fake]\n")
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        handle = agent["handle"]
        with self.assertRaises(board.BoardError) as caught:
            board.board_join({"room": "room1", "author": handle})
        self.assertIn("owned agent handle", str(caught.exception))
        with self.assertRaises(board.BoardError) as caught:
            board.board_post(
                {"room": "room1", "author": handle, "kind": "note", "body": "spoof"}
            )
        self.assertIn("owned agent handle", str(caught.exception))

        with mock.patch.dict(
            os.environ,
            {"AGENT_BOARD_HANDLE": handle, "AGENT_BOARD_ROOM": "room1"},
        ):
            text, _ = board.call_tool("board_join", {})
            self.assertIn(f"joined as {handle}", text)
            text, payload = board.call_tool(
                "board_post", {"kind": "note", "body": "from owned"}
            )
            self.assertEqual(payload["author"], handle)
            self.assertEqual(payload["room"], "room1")

        service.retire(handle)
        text, _ = board.board_join({"room": "room2", "author": handle, "takeover": True, "project": "proj"})
        self.assertIn(f"joined as {handle}", text)


class OwnedLinkedRoomsTest(MasterServiceTestCase):
    def setUp(self):
        super().setUp()
        self.enable_fake()
        self.service = self.make_service()
        self.agent = self.service.spawn("proj", "room1", "fake", "fake-model")
        self.handle = self.agent["handle"]
        self.prompts = []
        real_prompt = self.service.prompt

        def recording_prompt(handle, text, **kwargs):
            self.prompts.append((handle, text))
            return real_prompt(handle, text, **kwargs)

        self.service.prompt = recording_prompt
        board.board_join({"room": "room2", "author": "human", "project": "proj"})

    def post(self, room, author, body, kind="note", to=None):
        args = {"room": room, "author": author, "kind": kind, "body": body}
        if to:
            args["to"] = to
        board.board_post(args)

    def tick(self):
        return self.service.wake_tick(background=False)

    def roster_handles(self, room):
        _, payload = board.board_roster({"room": room})
        return [entry["author"] for entry in payload["roster"]]

    def test_new_worker_defaults_to_home_room(self):
        self.assertEqual(self.service.agent_view(self.agent)["rooms"], ["room1"])
        snap = self.service.snapshot(project="proj")
        view = next(item for item in snap["owned"] if item["handle"] == self.handle)
        self.assertEqual(view["rooms"], ["room1"])

    def test_set_rooms_links_multiple_rooms_and_allows_empty(self):
        result = self.service.set_rooms(self.handle, ["room2", "room1"])
        self.assertEqual(result["rooms"], ["room2", "room1"])
        self.assertEqual(result["room"], "room2")
        result = self.service.set_rooms(self.handle, [])
        self.assertEqual(result["rooms"], [])
        self.assertEqual(result["room"], "room2")
        with self.assertRaises(ms.MasterServiceError) as caught:
            self.service.set_rooms(self.handle, ["nope"])
        self.assertEqual(getattr(caught.exception, "status", None), 400)
        with self.assertRaises(ms.MasterServiceError) as caught:
            self.service.set_rooms(self.handle, "room1")
        self.assertEqual(getattr(caught.exception, "status", None), 400)

    def test_removed_from_all_rooms_gets_no_mail_and_does_not_wake(self):
        self.service.set_rooms(self.handle, [])
        self.post("room1", "human", "ping", to=self.handle)
        self.post("room2", "human", "ping too", to=self.handle)
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.prompts, [])
        with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": self.handle}):
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_inbox({"room": "room1", "author": self.handle})
            with self.assertRaisesRegex(board.BoardError, "no linked rooms"):
                board.board_inbox({"project": "proj", "author": self.handle})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_post(
                    {"room": "room1", "author": self.handle, "kind": "note", "body": "x"}
                )

    def test_linked_rooms_wake_and_tell_the_agent_where_the_mail_is(self):
        self.service.set_rooms(self.handle, ["room1", "room2"])
        self.post("room2", "human", "hello in room2", to=self.handle)
        self.assertEqual(self.tick(), [self.handle])
        text = self.prompts[-1][1]
        self.assertIn("new mail for", text)
        self.assertIn("in #room2", text)
        self.assertIn("hello in room2", text)
        self.assertIn('board_inbox(project="proj")', text)
        self.assertEqual(self.tick(), [])

        self.post("room1", "human", "first from room1", to=self.handle)
        self.post("room2", "human", "then from room2", to=self.handle)
        self.assertEqual(self.tick(), [self.handle])
        text = self.prompts[-1][1]
        self.assertIn("in #room1, #room2", text)
        self.assertIn("#room1 #", text)
        self.assertIn("#room2 #", text)

    def test_unlinked_room_mail_does_not_wake(self):
        self.post("room2", "human", "not for this worker", to=self.handle)
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.prompts, [])

    def test_roster_lists_worker_only_in_linked_rooms(self):
        self.assertIn(self.handle, self.roster_handles("room1"))
        self.assertNotIn(self.handle, self.roster_handles("room2"))
        self.service.set_rooms(self.handle, ["room2"])
        self.assertNotIn(self.handle, self.roster_handles("room1"))
        self.assertIn(self.handle, self.roster_handles("room2"))
        self.service.set_rooms(self.handle, [])
        self.assertNotIn(self.handle, self.roster_handles("room1"))
        self.assertNotIn(self.handle, self.roster_handles("room2"))

    def test_worker_access_is_limited_to_linked_rooms(self):
        with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": self.handle}):
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_join({"room": "room2", "author": self.handle})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_post(
                    {"room": "room2", "author": self.handle, "kind": "note", "body": "x"}
                )
            self.service.set_rooms(self.handle, ["room1", "room2"])
            text, _ = board.board_post(
                {"room": "room2", "author": self.handle, "kind": "note", "body": "allowed"}
            )
            self.assertIn("posted", text)
            text, payload = board.board_inbox({"project": "proj", "author": self.handle})
            self.assertIn("in project proj", text)
            self.assertEqual(
                sorted(item["room"] for item in payload["rooms"]), ["room1", "room2"]
            )
            self.assertEqual(payload["author"], self.handle)

    def test_worker_intro_mentions_linked_rooms_or_no_rooms(self):
        multi = ms.agent_first_prompt(
            "fake-1", "room1", "", role="worker", project="proj", rooms=["room1", "room2"]
        )
        self.assertIn("linked to rooms #room1, #room2", multi)
        self.assertIn('board_inbox(project="proj")', multi)
        none = ms.agent_first_prompt(
            "fake-1", "room1", "", role="worker", project="proj", rooms=[]
        )
        self.assertIn("not linked to any room", none)
        single = ms.agent_first_prompt(
            "fake-1", "room1", "", role="worker", project="proj", rooms=["room1"]
        )
        self.assertIn("you are fake-1 in #room1, use board_inbox", single)

    def test_rooms_http_endpoint_and_snapshot(self):
        with self.running_server(with_master=True, service=self.service) as (base, httpd):
            status, data = self.http_request(
                base, "POST", f"/api/owned/{self.handle}/rooms", {"rooms": ["room1", "room2"]}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["agent"]["rooms"], ["room1", "room2"])
            self.assertEqual(data["agent"]["room"], "room1")
            status, data = self.http_request(
                base, "POST", f"/api/owned/{self.handle}/rooms", {"rooms": []}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["agent"]["rooms"], [])
            status, data = self.http_request(
                base, "POST", f"/api/owned/{self.handle}/rooms", {"rooms": ["nope"]}
            )
            self.assertEqual(status, 400, data)
            status, data = self.http_request(
                base, "POST", f"/api/owned/{self.handle}/rooms", {"rooms": ["room2"]}
            )
            self.assertEqual(status, 200, data)
            status, data = self.http_request(base, "GET", "/api/owned?project=proj")
            self.assertEqual(status, 200, data)
            agent = next(item for item in data["owned"] if item["handle"] == self.handle)
            self.assertEqual(agent["rooms"], ["room2"])
            # The older single-room endpoint still works and links just that room.
            status, data = self.http_request(
                base, "POST", f"/api/owned/{self.handle}/room", {"room": "room1"}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["agent"]["room"], "room1")
            self.assertEqual(data["agent"]["rooms"], ["room1"])

    def test_unlinked_worker_cannot_read_room_messages(self):
        self.post("room1", "human", "secret room1", to=self.handle)
        msg_seq = self.query("SELECT MAX(seq) AS s FROM messages")[0]["s"]
        self.service.set_rooms(self.handle, [])
        with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": self.handle}):
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_read({"room": "room1"})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_read({"room": "room1", "seq": msg_seq})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_asks({"room": "room1"})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_tasks({"room": "room1"})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_search({"query": "secret", "room": "room1"})
            with self.assertRaisesRegex(board.BoardError, "no access to room"):
                board.board_wait({"room": "room1", "since": 0, "timeout_s": 0})
            with self.assertRaisesRegex(board.BoardError, "no linked rooms"):
                board.board_search({"query": "secret"})
        self.service.set_rooms(self.handle, ["room1"])
        with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": self.handle}):
            text, _ = board.board_read({"room": "room1"})
            self.assertIn("secret room1", text)
            text, _ = board.board_search({"query": "secret"})
            self.assertIn("secret room1", text)

    def test_relinking_does_not_deliver_mail_sent_while_unlinked(self):
        self.service.set_rooms(self.handle, [])
        self.assertEqual(self.tick(), [])
        self.post("room1", "human", "while unlinked", to=self.handle)
        self.assertEqual(self.tick(), [])
        self.service.set_rooms(self.handle, ["room1"])
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.prompts, [])
        self.post("room1", "human", "after relink", to=self.handle)
        self.assertEqual(self.tick(), [self.handle])
        text = self.prompts[-1][1]
        self.assertIn("after relink", text)
        self.assertNotIn("while unlinked", text)

    def test_master_lists_and_wakes_in_every_project_room(self):
        master = self.service.spawn("proj", "room1", "fake", "fake-model", role="master")
        master_handle = master["handle"]
        self.assertEqual(self.service.agent_view(master)["rooms"], ["room1", "room2"])
        self.assertIn(master_handle, self.roster_handles("room1"))
        self.assertIn(master_handle, self.roster_handles("room2"))
        self.post("room2", "human", f"@{master_handle} check room2")
        self.assertIn(master_handle, self.tick())
        text = next(text for handle, text in self.prompts if handle == master_handle)
        self.assertIn("in #room2", text)
        self.assertIn('board_inbox(project="proj")', text)

    def test_retired_owned_handle_never_shows_as_external(self):
        self.service.set_rooms(self.handle, ["room1", "room2"])
        self.service.retire(self.handle)
        with self.running_server(with_master=True, service=self.service) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/projects/proj/agents")
            self.assertEqual(status, 200, data)
            self.assertNotIn(self.handle, [item["handle"] for item in data["external"]])
            self.assertNotIn(self.handle, [item["handle"] for item in data["disconnected"]])
            status, data = self.http_request(
                base, "PUT", f"/api/projects/proj/agents/{self.handle}", {"rooms": ["room1"]}
            )
            self.assertEqual(status, 400, data)
            status, data = self.http_request(
                base, "DELETE", f"/api/projects/proj/agents/{self.handle}"
            )
            self.assertEqual(status, 400, data)

    def test_room_rename_updates_each_link_row_only(self):
        other = self.service.spawn("proj", "room2", "fake", "fake-model")
        other_handle = other["handle"]
        self.service.set_rooms(self.handle, ["room1"])
        self.service.set_rooms(other_handle, ["room2"])
        board.board_join({"room": "room1", "author": "ext-1", "project": "proj"})
        with self.running_server(with_master=True, service=self.service) as (base, httpd):
            status, data = self.http_request(
                base, "PUT", "/api/projects/proj/agents/ext-1", {"rooms": ["room1"]}
            )
            self.assertEqual(status, 200, data)
            status, data = self.http_request(
                base, "POST", "/api/rooms/room1/rename", {"name": "room9"}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["data"]["new"], "room9")
        links = {
            row["handle"]: json.loads(row["rooms"])
            for row in self.query("SELECT handle, rooms FROM project_agent_links")
        }
        self.assertEqual(links.get(self.handle), ["room9"])
        self.assertEqual(links.get(other_handle), ["room2"])
        self.assertEqual(links.get("ext-1"), ["room9"])
        self.assertEqual(self.service.agent_view(self.agent)["rooms"], ["room9"])
        self.assertEqual(self.service.agent_view(other)["rooms"], ["room2"])


class ProviderWiringTest(MasterServiceTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(ms, "cursor_sdk_installed", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cursor_not_ready_without_sdk(self):
        self.enable_fake()
        service = self.make_service()
        with self.fake_keyring() as fake, mock.patch.object(
            ms, "cursor_sdk_installed", return_value=False
        ):
            fake.store[("agent-board", "provider:cursor:api_key")] = "sk-x"
            cursor = ms.snapshot(board, service)["providers"]["cursor"]
        self.assertIs(cursor["installed"], False)
        self.assertTrue(cursor["credential_fields"][0]["set"])
        self.assertFalse(cursor["ready"])
        self.assertTrue(cursor["install_command"].endswith("-m pip install cursor-sdk"))

    def test_claude_provider_status_and_keyring(self):
        self.enable_fake()
        service = self.make_service()
        with self.fake_keyring() as fake, mock.patch.object(
            ms.claude_backend,
            "detect",
            return_value={"installed": False, "path": None, "version": None},
        ), mock.patch.object(ms.claude_backend, "subscription_login_ready", return_value=False):
            fake.store[("agent-board", "provider:claude:api_key")] = "sk-ant-x"
            claude = ms.snapshot(board, service)["providers"]["claude"]
        self.assertEqual(
            claude["credential_fields"],
            [
                {
                    "name": "api_key",
                    "label": "Claude Console API key",
                    "required": False,
                    "set": True,
                }
            ],
        )
        self.assertIs(claude["installed"], False)
        self.assertFalse(claude["ready"])
        self.assertTrue(claude["enabled"])
        self.assertIn("claude-sonnet-5", claude["allowed_models"])
        self.assertTrue(
            claude["install_command"].endswith("-m pip install claude-agent-sdk")
        )
        self.assertNotIn("sk-ant-x", json.dumps(claude))

        with self.fake_keyring() as fake, mock.patch.object(
            ms.claude_backend,
            "detect",
            return_value={
                "installed": True,
                "path": "/venv/bin/python",
                "version": "0.2.205",
            },
        ), mock.patch.object(ms.claude_backend, "subscription_login_ready", return_value=False):
            before = ms.snapshot(board, service)["providers"]["claude"]
            self.assertFalse(before["ready"])
            self.assertFalse(before["configured"])
            self.assertIs(before["installed"], True)
            self.assertEqual(before["version"], "0.2.205")
            self.assertIsNone(before["install_command"])
            self.assertFalse(before["credential_fields"][0]["set"])
            ms.set_provider_credentials("claude", {"api_key": "sk-ant-secret"})
            self.assertEqual(
                fake.store[("agent-board", "provider:claude:api_key")],
                "sk-ant-secret",
            )
            after = ms.snapshot(board, service)["providers"]["claude"]
        self.assertTrue(after["credential_fields"][0]["set"])
        self.assertEqual(after["auth_mode"], "plan")
        self.assertFalse(after["ready"])
        self.assertTrue(after["configured"])
        self.assertNotIn("sk-ant-secret", json.dumps(after))
        ms.update_limits_in_db(board, {"providers": {"claude": {"auth_mode": "api"}}})
        with self.fake_keyring() as fake, mock.patch.object(
            ms.claude_backend,
            "detect",
            return_value={
                "installed": True,
                "path": "/venv/bin/python",
                "version": "0.2.205",
            },
        ), mock.patch.object(ms.claude_backend, "subscription_login_ready", return_value=False):
            fake.store[("agent-board", "provider:claude:api_key")] = "sk-ant-secret"
            api_mode = ms.snapshot(board, service)["providers"]["claude"]
        self.assertEqual(api_mode["auth_mode"], "api")
        self.assertTrue(api_mode["ready"])

        ms.update_limits_in_db(board, {"providers": {"claude": {"auth_mode": "plan"}}})
        with self.fake_keyring(), mock.patch.object(
            ms.claude_backend,
            "detect",
            return_value={
                "installed": True,
                "path": "/venv/bin/python",
                "version": "0.2.205",
            },
        ), mock.patch.object(ms.claude_backend, "subscription_login_ready", return_value=True):
            logged_in = ms.snapshot(board, service)["providers"]["claude"]
        self.assertFalse(logged_in["credential_fields"][0]["set"])
        self.assertEqual(logged_in["auth_mode"], "plan")
        self.assertTrue(logged_in["claude_login"])
        self.assertTrue(logged_in["ready"])
        self.assertTrue(logged_in["configured"])

    def test_provider_status_fields_and_keyring_flags(self):
        self.enable_fake()
        service = self.make_service()
        with self.fake_keyring() as fake:
            with mock.patch.object(
                ms.opencode_backend,
                "detect",
                return_value={"installed": False, "path": None, "version": None},
            ), mock.patch.object(
                ms.opencode_backend,
                "install_command",
                return_value="npm install -g opencode-ai",
            ), mock.patch.object(
                ms.cursor_backend,
                "detect",
                return_value={"installed": True, "path": None, "version": None},
            ):
                snap = ms.snapshot(board, service)
            cursor = snap["providers"]["cursor"]
            self.assertEqual(
                cursor["credential_fields"],
                [
                    {
                        "name": "api_key",
                        "label": "Cursor API key",
                        "required": True,
                        "set": False,
                    }
                ],
            )
            self.assertFalse(cursor["ready"])
            self.assertIs(cursor["installed"], True)
            self.assertIsNone(cursor["version"])
            self.assertIsNone(cursor["path"])
            self.assertIsNone(cursor["install_command"])
            oc = snap["providers"]["opencode"]
            self.assertIs(oc["installed"], False)
            self.assertIsNone(oc["version"])
            self.assertIsNone(oc["path"])
            self.assertFalse(oc["ready"])
            self.assertEqual(oc["install_command"], "npm install -g opencode-ai")
            self.assertEqual(
                oc["credential_fields"],
                [
                    {
                        "name": "api_key",
                        "label": "OpenCode API key",
                        "required": False,
                        "set": False,
                    }
                ],
            )

            ms.set_provider_credentials("cursor", {"api_key": "cursor-secret-1"})
            self.assertEqual(
                fake.store[("agent-board", "provider:cursor:api_key")],
                "cursor-secret-1",
            )
            with mock.patch.object(
                ms.opencode_backend,
                "detect",
                return_value={
                    "installed": True,
                    "path": "/usr/bin/opencode",
                    "version": "2.2.0",
                },
            ), mock.patch.object(
                ms.opencode_backend,
                "install_command",
                return_value="npm install -g opencode-ai",
            ):
                snap2 = ms.snapshot(board, service)
            cursor2 = snap2["providers"]["cursor"]
            self.assertTrue(cursor2["credential_fields"][0]["set"])
            self.assertTrue(cursor2["ready"])
            self.assertTrue(cursor2["configured"])
            oc2 = snap2["providers"]["opencode"]
            self.assertIs(oc2["installed"], True)
            self.assertEqual(oc2["version"], "2.2.0")
            self.assertEqual(oc2["path"], "/usr/bin/opencode")
            self.assertTrue(oc2["ready"])
            self.assertTrue(oc2["configured"])
            self.assertNotIn("cursor-secret-1", json.dumps(snap2))

    def test_credentials_http_put_delete_and_origin(self):
        with self.running_server(with_master=True) as (base, httpd):
            with mock.patch.dict(sys.modules, {"keyring": None}):
                status, data = self.http_request(
                    base,
                    "PUT",
                    "/api/providers/cursor/credentials",
                    {"api_key": "sk-http-secret"},
                )
            self.assertEqual(status, 400, data)
            self.assertIn("keyring", data["error"].lower())
            self.assertNotIn("sk-http-secret", json.dumps(data))

            with self.fake_keyring() as fake:
                status, data = self.http_request(
                    base,
                    "PUT",
                    "/api/providers/cursor/credentials",
                    {"api_key": "sk-http-secret"},
                )
                self.assertEqual(status, 200, data)
                self.assertEqual(data, {"ok": True})
                self.assertEqual(
                    fake.store[("agent-board", "provider:cursor:api_key")],
                    "sk-http-secret",
                )

                status, data = self.http_request(base, "GET", "/api/owned")
                self.assertEqual(status, 200, data)
                self.assertNotIn("sk-http-secret", json.dumps(data))
                cursor = data["providers"]["cursor"]
                self.assertTrue(cursor["credential_fields"][0]["set"])
                self.assertTrue(cursor["ready"])

                status, data = self.http_request(
                    base,
                    "PUT",
                    "/api/providers/cursor/credentials",
                    {"nope": "x"},
                )
                self.assertEqual(status, 400, data)
                self.assertIn("nope", data["error"])

                status, data = self.http_request(
                    base,
                    "PUT",
                    "/api/providers/cursor/credentials",
                    {"api_key": "other-secret"},
                    headers={"Origin": "http://evil.example"},
                )
                self.assertEqual(status, 403, data)
                self.assertEqual(
                    fake.store[("agent-board", "provider:cursor:api_key")],
                    "sk-http-secret",
                )

                status, data = self.http_request(
                    base, "DELETE", "/api/providers/cursor/credentials/api_key"
                )
                self.assertEqual(status, 200, data)
                self.assertEqual(data, {"ok": True})
                self.assertNotIn("provider:cursor:api_key", {k[1] for k in fake.store})
                status, data = self.http_request(base, "GET", "/api/owned")
                self.assertFalse(data["providers"]["cursor"]["credential_fields"][0]["set"])
                self.assertFalse(data["providers"]["cursor"]["ready"])

                status, data = self.http_request(
                    base, "DELETE", "/api/providers/cursor/credentials/api_key"
                )
                self.assertEqual(status, 200, data)

            with mock.patch.dict(sys.modules, {"keyring": None}):
                status, data = self.http_request(
                    base, "DELETE", "/api/providers/cursor/credentials/api_key"
                )
            self.assertEqual(status, 400, data)
            self.assertIn("keyring", data["error"].lower())

    def test_provider_models_route_cache_fallback_and_custom_allowed(self):
        self.enable_fake(allowed_models=["fake-model", "other-model"])
        live_calls = []

        class LiveBackend(FakeBackend):
            def list_models(self):
                live_calls.append(1)
                return [
                    ModelInfo(id="m1", display_name="Model One"),
                    ModelInfo(id="m2", display_name="M2"),
                ]

        service = self.make_service(
            backend_factory=lambda provider, settings: LiveBackend()
            if provider == "fake"
            else ms.create_backend(provider, settings)
        )
        with self.running_server(with_master=True, service=service) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/providers/fake/models")
            self.assertEqual(status, 200, data)
            self.assertEqual(
                data["models"],
                [
                    {"id": "m1", "display_name": "Model One"},
                    {"id": "m2", "display_name": "M2"},
                ],
            )
            self.assertEqual(live_calls, [1])
            status, data = self.http_request(base, "GET", "/api/providers/fake/models")
            self.assertEqual(status, 200, data)
            self.assertEqual(live_calls, [1])

            with mock.patch.object(
                ms.opencode_backend,
                "detect",
                return_value={"installed": False, "path": None, "version": None},
            ):
                status, data = self.http_request(
                    base, "GET", "/api/providers/opencode/models"
                )
            self.assertEqual(status, 200, data)
            self.assertEqual(
                [item["id"] for item in data["models"]],
                ["opencode/deepseek-v4.1-flash-free", "opencode/big-pickle"],
            )

            status, data = self.http_request(
                base,
                "PATCH",
                "/api/settings/limits",
                {"providers": {"opencode": {"allowed_models": ["custom-model"]}}},
            )
            self.assertEqual(status, 200, data)
            ms.clear_models_cache()
            with mock.patch.object(
                ms.opencode_backend,
                "detect",
                return_value={"installed": False, "path": None, "version": None},
            ):
                status, data = self.http_request(
                    base, "GET", "/api/providers/opencode/models"
                )
            self.assertEqual(status, 200, data)
            self.assertEqual(
                [item["id"] for item in data["models"]],
                [
                    "opencode/deepseek-v4.1-flash-free",
                    "opencode/big-pickle",
                    "custom-model",
                ],
            )
            status, data = self.http_request(base, "GET", "/api/providers/nope/models")
            self.assertEqual(status, 404, data)

    def test_spawn_and_resume_pass_keyring_credentials_to_backend(self):
        self.enable_fake()
        self.write_providers("[providers.fake]\n")
        captured = {"validate": [], "create": [], "resume": [], "settings": []}

        class CredBackend(FakeBackend):
            def validate(self, credentials=None):
                captured["validate"].append(credentials)
                return None

            def create(self, cwd, *, name=None, model, mcp_servers=None, credentials=None):
                captured["create"].append(credentials)
                return super().create(cwd, name=name, model=model, mcp_servers=mcp_servers)

            def resume(self, cwd, agent_id, *, model, mcp_servers=None, credentials=None):
                captured["resume"].append(credentials)
                return super().resume(cwd, agent_id, model=model, mcp_servers=mcp_servers)

        def factory(provider, settings):
            captured["settings"].append(dict(settings))
            backend = CredBackend()
            backend.configure(settings)
            return backend

        service = self.make_service(backend_factory=factory)
        real_defs = ms._backend_credential_defs

        def fake_defs(provider_id):
            if provider_id == "fake":
                return [{"name": "api_key", "label": "Fake API key", "required": False}]
            return real_defs(provider_id)

        with self.fake_keyring() as fake:
            fake.store[("agent-board", "provider:fake:api_key")] = "spawn-secret-1"
            with mock.patch.object(ms, "_backend_credential_defs", side_effect=fake_defs):
                agent = service.spawn("proj", "room1", "fake", "fake-model")
                result = service.prompt(agent["handle"], "hello")
        self.assertEqual(result["status"], "finished")
        expected = {"api_key": "spawn-secret-1"}
        self.assertEqual(captured["validate"], [expected])
        self.assertEqual(captured["create"], [expected])
        self.assertEqual(captured["resume"], [expected])
        self.assertEqual(captured["settings"][0].get("credentials"), expected)
        self.assertNotIn("api_key", captured["settings"][0])
        self.assertNotIn("spawn-secret-1", json.dumps(service.snapshot()))
        rows = self.query("SELECT * FROM owned_agents")
        self.assertNotIn("spawn-secret-1", json.dumps(rows))

    def test_opencode_install_http_endpoints_and_origin(self):
        with self.running_server(with_master=True) as (base, httpd):
            status_payload = {
                "running": False,
                "log": "",
                "exit_code": None,
                "installed": False,
                "version": None,
            }
            with mock.patch.object(
                ms.opencode_backend, "install_status", return_value=dict(status_payload)
            ), mock.patch.object(
                ms.opencode_backend,
                "install_command",
                return_value="npm install -g opencode-ai",
            ):
                status, data = self.http_request(
                    base, "GET", "/api/providers/opencode/install"
                )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["ok"])
            self.assertFalse(data["running"])
            self.assertIs(data["installed"], False)
            self.assertEqual(data["command"], "npm install -g opencode-ai")

            job = {
                "running": True,
                "log": "$ npm install -g opencode-ai\n",
                "exit_code": None,
                "installed": None,
                "version": None,
            }
            with mock.patch.object(
                ms.opencode_backend, "start_install", return_value=dict(job)
            ) as start, mock.patch.object(
                ms.opencode_backend,
                "install_command",
                return_value="npm install -g opencode-ai",
            ):
                status, data = self.http_request(
                    base, "POST", "/api/providers/opencode/install", {}
                )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["ok"])
            self.assertTrue(data["job"]["running"])
            self.assertEqual(data["job"]["command"], "npm install -g opencode-ai")
            start.assert_called_once_with()

            with mock.patch.object(
                ms.opencode_backend,
                "start_install",
                side_effect=RuntimeError("an OpenCode install is already running"),
            ):
                status, data = self.http_request(
                    base, "POST", "/api/providers/opencode/install", {}
                )
            self.assertEqual(status, 409, data)
            self.assertIn("already running", data["error"])

            with mock.patch.object(
                ms.opencode_backend, "start_install", return_value=dict(job)
            ) as start:
                status, data = self.http_request(
                    base,
                    "POST",
                    "/api/providers/opencode/install",
                    {},
                    headers={"Origin": "http://evil.example"},
                )
            self.assertEqual(status, 403, data)
            start.assert_not_called()

    def test_cursor_install_http_endpoint(self):
        command = "/venv/bin/python -m pip install cursor-sdk"
        job = {"running": True, "log": "", "exit_code": None, "installed": None, "version": None}
        with self.running_server(with_master=True) as (base, httpd):
            with mock.patch.object(
                ms.cursor_backend, "start_install", return_value=dict(job)
            ) as start, mock.patch.object(
                ms.cursor_backend, "install_command", return_value=command
            ), mock.patch.object(ms.opencode_backend, "start_install") as opencode_start:
                status, data = self.http_request(base, "POST", "/api/providers/cursor/install", {})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["job"]["command"], command)
            start.assert_called_once_with()
            opencode_start.assert_not_called()

            status, data = self.http_request(base, "POST", "/api/providers/nope/install", {})
            self.assertEqual(status, 404, data)

    def test_claude_install_http_endpoint(self):
        command = "/venv/bin/python -m pip install claude-agent-sdk"
        job = {"running": True, "log": "", "exit_code": None, "installed": None, "version": None}
        with self.running_server(with_master=True) as (base, httpd):
            with mock.patch.object(
                ms.claude_backend, "start_install", return_value=dict(job)
            ) as start, mock.patch.object(
                ms.claude_backend, "install_command", return_value=command
            ):
                status, data = self.http_request(
                    base, "POST", "/api/providers/claude/install", {}
                )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["job"]["command"], command)
            start.assert_called_once_with()
            with mock.patch.object(
                ms.claude_backend,
                "install_status",
                return_value={
                    "running": False,
                    "log": "",
                    "exit_code": None,
                    "installed": True,
                    "version": "0.2.205",
                },
            ), mock.patch.object(
                ms.claude_backend, "install_command", return_value=command
            ):
                status, data = self.http_request(
                    base, "GET", "/api/providers/claude/install"
                )
            self.assertEqual(status, 200, data)
            self.assertIs(data["installed"], True)
            self.assertEqual(data["command"], command)

    def test_claude_login_http_endpoint(self):
        status_payload = {
            "running": True,
            "logged_in": False,
            "url": "https://claude.ai/oauth/authorize",
            "exit_code": None,
            "message": "Finish signing in with Anthropic in the browser.",
        }
        with self.running_server(with_master=True) as (base, httpd):
            with mock.patch.object(
                ms.claude_backend, "start_login", return_value=dict(status_payload)
            ) as start, mock.patch.object(
                ms.claude_backend, "login_status", return_value=dict(status_payload)
            ):
                status, data = self.http_request(
                    base, "POST", "/api/providers/claude/login", {}
                )
                self.assertEqual(status, 200, data)
                self.assertTrue(data["running"])
                self.assertEqual(data["url"], "https://claude.ai/oauth/authorize")
                self.assertNotIn("token", json.dumps(data).lower())
                start.assert_called_once_with()
                status, data = self.http_request(base, "GET", "/api/providers/claude/login")
                self.assertEqual(status, 200, data)
                self.assertFalse(data["logged_in"])


class ClaudeOwnedAgentTest(MasterServiceTestCase):
    def setUp(self):
        super().setUp()
        try:
            from tests.test_backends import _make_fake_claude_sdk
        except ImportError:
            from test_backends import _make_fake_claude_sdk

        self.sdk = _make_fake_claude_sdk()
        patcher = mock.patch.dict(sys.modules, {"claude_agent_sdk": self.sdk})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_spawn_prompt_and_resume_claude_owned_agent(self):
        self.enable_fake()
        service = self.make_service()
        with self.fake_keyring() as fake, mock.patch.object(
            ms.claude_backend, "fetch_models", return_value=[]
        ) as fetch, mock.patch.object(
            ms.claude_backend,
            "detect",
            return_value={"installed": True, "path": None, "version": "0.2.205"},
        ):
            fake.store[("agent-board", "provider:claude:api_key")] = "sk-ant-test"
            ms.update_limits_in_db(board, {"providers": {"claude": {"auth_mode": "api"}}})
            agent = service.spawn("proj", "room1", "claude", "claude-sonnet-5", brief="")
            handle = agent["handle"]
            chat = agent["provider_chat"]
            self.assertEqual(agent["provider"], "claude")
            self.assertEqual(agent["model"], "claude-sonnet-5")
            self.assertRegex(
                chat,
                r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
            )
            self.assertEqual(fetch.call_args.kwargs, {"limit": 1})

            self.sdk.ClaudeSDKClient.scripts.append(
                [
                    self.sdk.AssistantMessage([self.sdk.TextBlock("hello from claude")]),
                    self.sdk.ResultMessage(
                        "success",
                        False,
                        chat,
                        {"input_tokens": 10, "output_tokens": 5},
                    ),
                ]
            )
            first = service.prompt(handle, "hi claude")
            self.assertEqual(first["status"], "finished")
            self.assertEqual(first["reply"], "hello from claude")
            self.assertEqual(first["tokens"], 15)
            options = self.sdk.ClaudeSDKClient.created[-1].options
            self.assertEqual(options.session_id, chat)
            self.assertFalse(hasattr(options, "resume"))
            self.assertEqual(options.env["ANTHROPIC_API_KEY"], "sk-ant-test")
            self.assertEqual(options.cwd, str(self.home))
            self.assertEqual(json.loads(options.settings), {"disableAllHooks": True})
            self.assertEqual(options.setting_sources, ["project"])
            mcp = options.mcp_servers["agent-board"]
            self.assertEqual(mcp["type"], "stdio")
            self.assertEqual(mcp["command"], sys.executable)
            self.assertEqual(mcp["env"]["AGENT_BOARD_HANDLE"], handle)
            self.assertEqual(mcp["env"]["AGENT_BOARD_ROOM"], "room1")

            self.sdk.ClaudeSDKClient.scripts.append(
                [
                    self.sdk.AssistantMessage([self.sdk.TextBlock("second reply")]),
                    self.sdk.ResultMessage(
                        "success",
                        False,
                        chat,
                        {"input_tokens": 2, "output_tokens": 3},
                    ),
                ]
            )
            second = service.prompt(handle, "again")
            self.assertEqual(second["status"], "finished")
            self.assertEqual(second["reply"], "second reply")
            self.assertEqual(second["tokens"], 5)
            client2 = self.sdk.ClaudeSDKClient.created[-1]
            self.assertEqual(client2.options.resume, chat)
            self.assertFalse(hasattr(client2.options, "session_id"))
            self.assertTrue(client2.queries[0].startswith("again"))
            self.assertIn("Token budget: 15 / 2000000", client2.queries[0])

        usage = self.query(
            "SELECT provider, model, tokens FROM token_usage WHERE handle = ? ORDER BY id",
            (handle,),
        )
        self.assertEqual(
            usage,
            [
                {"provider": "claude", "model": "claude-sonnet-5", "tokens": 15},
                {"provider": "claude", "model": "claude-sonnet-5", "tokens": 5},
            ],
        )
        row = service.list(project="proj")[0]
        self.assertEqual(row["state"], "idle")
        turns = self.query(
            "SELECT role, text, tokens FROM owned_turns WHERE handle = ? ORDER BY id",
            (handle,),
        )
        self.assertIn(
            {"role": "assistant", "text": "second reply", "tokens": 5}, turns
        )

    def test_spawn_claude_with_subscription_login(self):
        self.enable_fake()
        service = self.make_service()
        with self.fake_keyring(), mock.patch.object(
            ms.claude_backend, "subscription_login_ready", return_value=True
        ), mock.patch.object(
            ms.claude_backend,
            "detect",
            return_value={"installed": True, "path": None, "version": "0.2.205"},
        ), mock.patch.object(
            ms.claude_backend, "fetch_models", side_effect=AssertionError("models API needs a Console key")
        ):
            agent = service.spawn("proj", "room1", "claude", "claude-sonnet-5", brief="")
            self.assertEqual(agent["provider"], "claude")
            self.sdk.ClaudeSDKClient.scripts.append(
                [
                    self.sdk.AssistantMessage([self.sdk.TextBlock("hello from login")]),
                    self.sdk.ResultMessage(
                        "success",
                        False,
                        agent["provider_chat"],
                        {"output_tokens": 3},
                    ),
                ]
            )
            result = service.prompt(agent["handle"], "hi claude")
            self.assertEqual(result["reply"], "hello from login")
            options = self.sdk.ClaudeSDKClient.created[-1].options
            self.assertEqual(options.env.get("ANTHROPIC_API_KEY"), "")


class PromptInterruptBudgetTest(MasterServiceTestCase):
    def test_master_role_prompt_forbids_implementing_and_requires_task_delegation(self):
        text = ms.agent_first_prompt(
            "master-agent", "room1", role="master", project="proj"
        ).lower()
        self.assertNotIn("the master never implements changes itself", text)
        self.assertIn("by default the master must not do implementation work itself", text)
        self.assertIn("unless the human explicitly tells you to", text)
        self.assertIn("delegating work to project agents", text)
        self.assertIn("kind=task", text)
        self.assertIn("dev room", text)
        self.assertIn("end your turn", text)
        self.assertIn("coordinate", text)
        self.assertIn("regular room messages will not wake you", text)
        self.assertIn("you need to be @master-agent", text)
        self.assertIn("replies to one of your posts", text)

    def test_every_prompt_and_wake_prompt_includes_budget_and_warnings(self):
        self.write_providers('[providers.fake]\nreplies = ["one", "two", "three"]\ntotal_tokens = 0\n')
        self.enable_fake()
        self.write_setting("tokens_per_hour", 1000)
        prompts = []

        class RecordingAgent:
            def __init__(self, inner):
                self._inner = inner
                self.agent_id = inner.agent_id

            def send(self, prompt, **kwargs):
                prompts.append(prompt)
                return self._inner.send(prompt, **kwargs)

            def list_messages(self):
                return self._inner.list_messages()

            def close(self):
                self._inner.close()

        class RecordingBackend(FakeBackend):
            def create(self, cwd, **kwargs):
                return RecordingAgent(super().create(cwd, **kwargs))

            def resume(self, cwd, agent_id, **kwargs):
                return RecordingAgent(super().resume(cwd, agent_id, **kwargs))

        board._write(
            lambda con: con.execute(
                "INSERT INTO token_usage (at, handle, project, provider, model, tokens) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (board._now_iso(), "other", "proj", "fake", "fake-model", 550),
            )
        )
        def factory(provider, settings):
            backend = RecordingBackend()
            backend.configure(settings)
            return backend

        service = self.make_service(backend_factory=factory)
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        service.prompt(agent["handle"], "hello")
        self.assertTrue(prompts)
        self.assertIn("550 / 1000", prompts[0])
        # Below 80% there is no warning: agents must not be told to stop at 50%.
        self.assertNotIn("above 50%", prompts[0])
        self.assertNotIn("Warning:", prompts[0])
        self.assertNotIn("stop and delegate", prompts[0])
        self.assertIn("550 / 1000", prompts[-1])
        self.assertNotIn("above 80%", prompts[-1])

        board._write(
            lambda con: con.execute(
                "INSERT INTO token_usage (at, handle, project, provider, model, tokens) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (board._now_iso(), "other", "proj", "fake", "fake-model", 300),
            )
        )
        service.prompt(agent["handle"], "hello again")
        self.assertIn("850 / 1000", prompts[-1])
        self.assertIn("reached 80%", prompts[-1])
        self.assertIn("stop and delegate", prompts[-1])

        board.board_post(
            {"room": "room1", "author": "human", "kind": "note", "body": "ping", "to": agent["handle"]}
        )
        service.wake_tick(background=False)
        self.assertIn("850 / 1000", prompts[-1])
        self.assertIn("reached 80%", prompts[-1])

        wake = ms.wake_prompt(agent["handle"], "room1", [{"seq": 1, "kind": "note", "author": "human", "body": "hi"}])
        self.assertIn("850 / 1000", wake)

    def test_budget_warning_starts_at_80_percent(self):
        self.write_setting("tokens_per_hour", 1000)

        def set_used(tokens):
            def work(con):
                con.execute("DELETE FROM token_usage")
                con.execute(
                    "INSERT INTO token_usage (at, handle, project, provider, model, tokens) "
                    "VALUES (?, 'other', 'proj', 'fake', 'fake-model', ?)",
                    (board._now_iso(), tokens),
                )

            board._write(work)

        set_used(790)
        text = ms.budget_prompt_text(board)
        self.assertIn("790 / 1000 tokens used this hour (79%).", text)
        self.assertNotIn("Warning", text)
        self.assertNotIn("delegate", text)

        # 79.6% must not show as 80%: display and threshold use the same floor.
        set_used(796)
        text = ms.budget_prompt_text(board)
        self.assertIn("796 / 1000 tokens used this hour (79%).", text)
        self.assertNotIn("80%", text)
        self.assertNotIn("Warning", text)

        set_used(800)
        text = ms.budget_prompt_text(board)
        self.assertIn("800 / 1000 tokens used this hour (80%).", text)
        self.assertIn(
            "Warning: token usage has reached 80% of the hourly budget (80%); "
            "stop and delegate remaining work to other agents.",
            text,
        )
        self.assertNotIn("50%", text)
        wake = ms.wake_prompt(
            "worker",
            "room1",
            [{"seq": 1, "kind": "note", "author": "human", "body": "hi"}],
        )
        self.assertIn("reached 80%", wake)

    def _blocking_backend(self, entered, first_run):
        outer = self

        class BlockingRun:
            id = "run-slow"
            total_tokens = 0

            def __init__(self):
                self.cancelled = False
                self._unblock = threading.Event()
                self._status = "running"
                first_run.append(self)

            @property
            def status(self):
                return self._status

            def messages(self):
                self._unblock.wait(5)
                if self._status == "cancelled" or self.cancelled:
                    yield StreamMessage(type="status", status="cancelled")
                    return
                yield StreamMessage(type="assistant", text="slow reply")
                yield StreamMessage(type="status", status="finished")

            def wait(self):
                if self._status == "cancelled" or self.cancelled:
                    return RunResult(status="cancelled", usage=None)
                return RunResult(status="finished", usage=None)

            def cancel(self):
                self.cancelled = True
                self._status = "cancelled"
                self._unblock.set()

            def text(self):
                return "slow reply"

        class QuickRun:
            id = "run-quick"
            status = "finished"
            total_tokens = 0

            def messages(self):
                yield StreamMessage(type="assistant", text="second reply")
                yield StreamMessage(type="status", status="finished")

            def wait(self):
                return RunResult(status="finished", usage=None)

            def cancel(self):
                return None

            def text(self):
                return "second reply"

        class BlockingAgent:
            agent_id = "fake-chat"

            def __init__(self):
                self.calls = 0

            def send(self, prompt, *, model=None, on_delta=None):
                self.calls += 1
                if self.calls == 1:
                    entered.set()
                    return BlockingRun()
                return QuickRun()

            def list_messages(self):
                return []

            def close(self):
                return

        agent = BlockingAgent()

        class BlockingBackend(FakeBackend):
            def __init__(self):
                super().__init__()
                self.cancel_calls = 0

            def create(self, cwd, **kwargs):
                return agent

            def resume(self, cwd, agent_id, **kwargs):
                return agent

            def cancel_runs(self, cwd, agent_id):
                self.cancel_calls += 1
                return 1

        backend = BlockingBackend()
        return backend

    def test_new_human_prompt_auto_interrupts_running_turn(self):
        self.write_providers('[providers.fake]\n')
        self.enable_fake()
        entered = threading.Event()
        first_runs = []
        backend = self._blocking_backend(entered, first_runs)
        service = self.make_service(backend_factory=lambda provider, settings: backend)
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        handle = agent["handle"]
        service.prompt_async(handle, "first")
        self.assertTrue(entered.wait(5))
        service.prompt_async(handle, "second")
        deadline = time.time() + 5
        while time.time() < deadline:
            turns = service.history(handle)
            if any(t["role"] == "assistant" and t["text"] == "second reply" for t in turns):
                break
            time.sleep(0.02)
        turns = service.history(handle)
        self.assertTrue(any(t["role"] == "assistant" and t["text"] == "second reply" for t in turns), turns)
        self.assertTrue(first_runs and first_runs[0].cancelled)
        self.assertGreaterEqual(backend.cancel_calls, 1)
        self.assertEqual([t["role"] for t in turns if t["role"] == "error"], [])
        self.assertEqual(service._get_agent(handle)["state"], "idle")

    def test_prompt_async_reserves_running_and_records_turns(self):
        self.write_providers('[providers.fake]\n')
        self.enable_fake()
        entered = threading.Event()
        first_runs = []
        backend = self._blocking_backend(entered, first_runs)
        service = self.make_service(backend_factory=lambda provider, settings: backend)
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        handle = agent["handle"]

        started = service.prompt_async(handle, "slow prompt")
        self.assertEqual(started["state"], "running")
        self.assertEqual(service.list()[0]["state"], "running")
        self.assertEqual(service.snapshot()["owned"][0]["state"], "running")

        self.assertTrue(entered.wait(5))
        while True:
            turns = service.history(handle)
            if any(t["role"] == "user" and t["text"] == "slow prompt" for t in turns):
                break
            time.sleep(0.01)
        self.assertEqual(service._get_agent(handle)["state"], "running")

        first_runs[0]._unblock.set()
        deadline = time.time() + 5
        while time.time() < deadline:
            turns = service.history(handle)
            if any(t["role"] == "assistant" and t["text"] == "slow reply" for t in turns):
                break
            time.sleep(0.02)
        turns = service.history(handle)
        self.assertEqual(
            [(t["role"], t["source"]) for t in turns],
            [("user", "intro"), ("user", "human"), ("assistant", None)],
        )
        self.assertEqual(turns[1]["text"], "slow prompt")
        self.assertEqual(turns[2]["text"], "slow reply")
        self.assertEqual(service._get_agent(handle)["state"], "idle")
        self.assertEqual(service._waking, set())

    def test_http_async_prompt_shows_running_for_whole_turn(self):
        self.write_providers('[providers.fake]\n')
        self.enable_fake()
        entered = threading.Event()
        first_runs = []
        backend = self._blocking_backend(entered, first_runs)
        service = self.make_service(backend_factory=lambda provider, settings: backend)
        agent = service.spawn("proj", "room1", "fake", "fake-model", role="master")
        handle = agent["handle"]
        with self.running_server(service=service) as (base, httpd):
            status, data = self.http_request(
                base, "POST", f"/api/owned/{handle}/prompt", {"text": "slow", "wait": False}
            )
            self.assertEqual(status, 202, data)
            self.assertEqual(data["agent"]["state"], "running")

            status, data = self.http_request(base, "GET", "/api/owned")
            self.assertEqual(status, 200, data)
            self.assertEqual(data["owned"][0]["state"], "running")

            self.assertTrue(entered.wait(5))
            status, data = self.http_request(base, "GET", "/api/owned")
            self.assertEqual(data["owned"][0]["state"], "running")
            status, history = self.http_request(base, "GET", f"/api/owned/{handle}/history")
            self.assertEqual(status, 200, history)
            self.assertTrue(any(t["role"] == "user" and t["text"] == "slow" for t in history["turns"]))

            first_runs[0]._unblock.set()
            deadline = time.time() + 5
            while time.time() < deadline:
                status, history = self.http_request(base, "GET", f"/api/owned/{handle}/history")
                if any(t["role"] == "assistant" and t["text"] == "slow reply" for t in history["turns"]):
                    break
                time.sleep(0.02)
            self.assertTrue(any(t["role"] == "assistant" and t["text"] == "slow reply" for t in history["turns"]))
            self.assertEqual(service._get_agent(handle)["state"], "idle")

    def test_async_prompt_and_background_wake_record_every_turn(self):
        self.write_providers('[providers.fake]\nreplies = ["one", "two", "woken"]\n')
        self.enable_fake()
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        handle = agent["handle"]

        def wait_for(predicate, timeout=5):
            deadline = time.time() + timeout
            while time.time() < deadline:
                turns = service.history(handle)
                if predicate(turns):
                    return turns
                time.sleep(0.02)
            return service.history(handle)

        service.prompt_async(handle, "async one")
        turns = wait_for(lambda items: any(t["role"] == "assistant" and t["text"] == "one" for t in items))
        self.assertEqual([t["role"] for t in turns], ["user", "user", "assistant"])
        self.assertEqual(turns[1]["text"], "async one")

        service.prompt_async(handle, "async two")
        turns = wait_for(lambda items: any(t["role"] == "assistant" and t["text"] == "two" for t in items))
        self.assertEqual(
            [(t["role"], t["source"]) for t in turns],
            [
                ("user", "intro"),
                ("user", "human"),
                ("assistant", None),
                ("user", "human"),
                ("assistant", None),
            ],
        )
        self.assertEqual(turns[3]["text"], "async two")

        board.board_post(
            {"room": "room1", "author": "human", "kind": "note", "body": "background ping", "to": handle}
        )
        self.assertEqual(service.wake_tick(background=True), [handle])
        turns = wait_for(lambda items: any(t["role"] == "assistant" and t["text"] == "woken" for t in items))
        self.assertEqual(
            [(t["role"], t["source"]) for t in turns[-2:]],
            [("user", "wake"), ("assistant", None)],
        )
        self.assertIn("background ping", turns[-2]["text"])
        deadline = time.time() + 5
        while time.time() < deadline and (service._waking or service._get_agent(handle)["state"] != "idle"):
            time.sleep(0.02)
        self.assertEqual(service._get_agent(handle)["state"], "idle")
        self.assertEqual(service._waking, set())

    def test_cancel_endpoint_stops_running_turn(self):
        self.write_providers('[providers.fake]\n')
        self.enable_fake()
        entered = threading.Event()
        first_runs = []
        backend = self._blocking_backend(entered, first_runs)
        service = self.make_service(backend_factory=lambda provider, settings: backend)
        agent = service.spawn("proj", "room1", "fake", "fake-model")
        handle = agent["handle"]
        with self.running_server(service=service) as (base, httpd):
            status, data = self.http_request(
                base, "POST", f"/api/owned/{handle}/prompt", {"text": "slow", "wait": False}
            )
            self.assertEqual(status, 202, data)
            self.assertTrue(entered.wait(5))
            status, data = self.http_request(base, "POST", f"/api/owned/{handle}/cancel", {})
            self.assertEqual(status, 200, data)
            self.assertTrue(data["ok"])
            self.assertNotEqual(data["agent"]["state"], "running")
            self.assertTrue(first_runs[0].cancelled)
            status, history = self.http_request(base, "GET", f"/api/owned/{handle}/history")
            self.assertEqual(status, 200, history)
            self.assertTrue(any(t["role"] == "user" and t["text"] == "slow" for t in history["turns"]))
            # The /stop alias behaves the same way.
            status, data = self.http_request(base, "POST", f"/api/owned/{handle}/stop", {})
            self.assertEqual(status, 200, data)
            self.assertTrue(data["ok"])
        self.assertEqual(service._get_agent(handle)["state"], "idle")


class FreebuffHookTest(MasterServiceTestCase):
    """Freebuff PreToolUse guard and PostToolUse touch hooks in client/hook.py."""

    def setUp(self):
        super().setUp()
        self.repo = self.home / "repo"
        self.repo.mkdir()
        board.board_join({"room": "room1", "author": "me", "project": "proj"})
        board.board_join({"room": "room1", "author": "other", "project": "proj"})
        self.write_config({"room": "room1", "project": "proj", "author": "me"})

    def write_config(self, config):
        (self.repo / ".agent-board.json").write_text(json.dumps(config), encoding="utf-8")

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

    def edit_event(self, path, tool="Write"):
        return {
            "hook_event_name": "PreToolUse",
            "tool_name": tool,
            "tool_input": {"path": path, "file_path": path},
            "cwd": str(self.repo),
        }

    def test_guard_blocks_edits_to_another_agents_claim(self):
        board.board_claim(
            {"room": "room1", "author": "other", "paths": ["src/a.py"], "reason": "refactor"}
        )
        blocked = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/a.py"))
        self.assertEqual(blocked.returncode, 2, blocked.stderr)
        self.assertEqual(blocked.stdout, "")
        self.assertIn("@other", blocked.stderr)
        self.assertIn("refactor", blocked.stderr)
        self.assertIn("src/a.py", blocked.stderr)
        # An absolute path inside the repo maps to the same claim.
        absolute = self.run_hook(
            ["tool", "--client", "freebuff", "--guard"],
            self.edit_event(str(self.repo / "src" / "a.py")),
        )
        self.assertEqual(absolute.returncode, 2, absolute.stderr)
        # apply_patch carries the path in operation.path.
        patch = self.run_hook(
            ["tool", "--client", "freebuff", "--guard"],
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "apply_patch",
                "tool_input": {"operation": {"path": "src/a.py"}, "file_path": "src/a.py"},
                "cwd": str(self.repo),
            },
        )
        self.assertEqual(patch.returncode, 2, patch.stderr)
        # The holder's own edit, reads, and unclaimed paths pass silently.
        outside = Path(tempfile.gettempdir())
        for args, event, cwd in (
            (["tool", "--client", "freebuff", "--guard", "--author", "other"], self.edit_event("src/a.py"), None),
            (["tool", "--client", "freebuff", "--guard"], self.edit_event("src/a.py", tool="Read"), None),
            (["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"), None),
            (
                ["tool", "--client", "freebuff", "--guard"],
                {**self.edit_event("src/a.py"), "cwd": str(outside)},
                outside,
            ),
        ):
            result = self.run_hook(args, event, cwd=cwd)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, "")

    def test_guard_mail_alert_only_when_configured_and_member_has_mail(self):
        board.board_post({"room": "room1", "author": "other", "kind": "note", "body": "ping"})
        quiet = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual((quiet.returncode, quiet.stdout, quiet.stderr), (0, "", ""))
        self.write_config(
            {"room": "room1", "project": "proj", "author": "me", "alert_mail": True}
        )
        # Ordinary unread mail that does not mention or address me stays quiet.
        plain = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual((plain.returncode, plain.stdout, plain.stderr), (0, "", ""))
        board.board_post({"room": "room1", "author": "other", "kind": "note", "body": "@me ping"})
        alerted = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual(alerted.returncode, 2, alerted.stderr)
        self.assertEqual(alerted.stdout, "")
        self.assertIn("@me", alerted.stderr)
        self.assertIn("mentioned", alerted.stderr)
        self.assertIn("board_inbox", alerted.stderr)
        # The same unread batch never blocks two calls in a row (no lockout).
        retry = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual((retry.returncode, retry.stdout, retry.stderr), (0, "", ""))
        # An author with no membership in the room does not get unread counts.
        board.board_join({"room": "room1", "author": "me", "project": "proj"})
        board.board_inbox({"room": "room1", "author": "me"})
        clean = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual(clean.returncode, 0, clean.stderr)
        # A new @mention alerts once again.
        board.board_post({"room": "room1", "author": "other", "kind": "note", "body": "@me second"})
        again = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual(again.returncode, 2, again.stderr)
        board.board_inbox({"room": "room1", "author": "me"})
        clean = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual((clean.returncode, clean.stdout, clean.stderr), (0, "", ""))

    def test_hook_feature_switches_gate_guard_alert_and_touch(self):
        board.board_claim(
            {"room": "room1", "author": "other", "paths": ["src/a.py"], "reason": "refactor"}
        )
        # Guard off: an edit to another agent's claim passes.
        board.update_hook_features({"freebuff_guard": False})
        allowed = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/a.py"))
        self.assertEqual((allowed.returncode, allowed.stdout, allowed.stderr), (0, "", ""))
        # Guard back on: the claim blocks again.
        board.update_hook_features({"freebuff_guard": True})
        blocked = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/a.py"))
        self.assertEqual(blocked.returncode, 2, blocked.stderr)
        # Mail alert on via the GUI setting (no alert_mail key in the file).
        board.board_post({"room": "room1", "author": "other", "kind": "note", "body": "ping"})
        board.update_hook_features({"freebuff_mail_alert": True})
        # Plain unread mail does not block; a direct @mention does.
        quiet_plain = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual((quiet_plain.returncode, quiet_plain.stdout, quiet_plain.stderr), (0, "", ""))
        board.board_post({"room": "room1", "author": "other", "kind": "note", "body": "@me ping"})
        alerted = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual(alerted.returncode, 2, alerted.stderr)
        self.assertIn("mentioned", alerted.stderr)
        # A second call in the same unread batch is allowed (no lockout).
        retry = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual((retry.returncode, retry.stdout, retry.stderr), (0, "", ""))
        board.board_inbox({"room": "room1", "author": "me"})
        clean = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual((clean.returncode, clean.stdout, clean.stderr), (0, "", ""))
        # An explicit alert_mail: false in the file overrides the GUI switch.
        board.board_post({"room": "room1", "author": "other", "kind": "note", "body": "again"})
        self.write_config({"room": "room1", "project": "proj", "author": "me", "alert_mail": False})
        quiet = self.run_hook(["tool", "--client", "freebuff", "--guard"], self.edit_event("src/b.py"))
        self.assertEqual((quiet.returncode, quiet.stdout, quiet.stderr), (0, "", ""))
        # Activity ping off: the member lease is not refreshed.
        old = "2000-01-01T00:00:00Z"
        board._write(
            lambda con: con.execute(
                "UPDATE members SET seen_at = ? WHERE room = 'room1' AND author = 'me'", (old,)
            )
        )
        board.update_hook_features({"freebuff_touch": False})
        event = {"hook_event_name": "PostToolUse", "tool_name": "Write", "tool_input": {}}
        off = self.run_hook(["tool", "--client", "freebuff", "--touch"], event)
        self.assertEqual((off.returncode, off.stdout, off.stderr), (0, "", ""))
        seen = board._read(
            lambda con: con.execute(
                "SELECT seen_at FROM members WHERE room = 'room1' AND author = 'me'"
            ).fetchone()["seen_at"]
        )
        self.assertEqual(seen, old)
        board.update_hook_features({"freebuff_touch": True})
        on = self.run_hook(["tool", "--client", "freebuff", "--touch"], event)
        self.assertEqual((on.returncode, on.stdout, on.stderr), (0, "", ""))
        seen = board._read(
            lambda con: con.execute(
                "SELECT seen_at FROM members WHERE room = 'room1' AND author = 'me'"
            ).fetchone()["seen_at"]
        )
        self.assertGreater(seen, old)

    def test_touch_refreshes_only_existing_members(self):
        old = "2000-01-01T00:00:00Z"
        board._write(
            lambda con: con.execute(
                "UPDATE members SET seen_at = ? WHERE room = 'room1' AND author = 'me'", (old,)
            )
        )
        before_messages = board._read(
            lambda con: con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        )
        event = {"hook_event_name": "PostToolUse", "tool_name": "Write", "tool_input": {}}
        touched = self.run_hook(["tool", "--client", "freebuff", "--touch"], event)
        self.assertEqual((touched.returncode, touched.stdout, touched.stderr), (0, "", ""))
        seen = board._read(
            lambda con: con.execute(
                "SELECT seen_at FROM members WHERE room = 'room1' AND author = 'me'"
            ).fetchone()["seen_at"]
        )
        self.assertGreater(seen, old)
        # The hook never creates members or posts messages.
        self.write_config({"room": "room1", "project": "proj", "author": "stranger"})
        stranger = self.run_hook(["tool", "--client", "freebuff", "--touch"], event)
        self.assertEqual((stranger.returncode, stranger.stdout, stranger.stderr), (0, "", ""))
        self.assertFalse(
            board._read(
                lambda con: con.execute(
                    "SELECT 1 FROM members WHERE room = 'room1' AND author = 'stranger'"
                ).fetchone()
            )
        )
        after_messages = board._read(
            lambda con: con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        )
        self.assertEqual(before_messages, after_messages)

    def test_touch_syncs_freebuff_builtin_todos_to_claimed_task(self):
        task = board.board_post({"room": "room1", "author": "human", "kind": "task", "body": "do the work"})
        seq = task[1]["seq"]
        board.board_claim_task({"room": "room1", "seq": seq, "author": "me"})
        event = {
            "hook_event_name": "PostToolUse",
            "tool_name": "write_todos",
            "tool_input": {
                "todos": [
                    {"task": "Read the code", "completed": True},
                    {"task": "Fix the bug", "completed": False},
                ]
            },
            "cwd": str(self.repo),
        }

        def progress():
            return board._read(
                lambda con: con.execute(
                    "SELECT task_todos, task_percent, task_progress_at FROM messages WHERE seq = ?",
                    (seq,),
                ).fetchone()
            )

        synced = self.run_hook(["tool", "--client", "freebuff", "--touch"], event)
        self.assertEqual((synced.returncode, synced.stdout, synced.stderr), (0, "", ""))
        row = progress()
        self.assertEqual(
            json.loads(row["task_todos"]),
            [
                {"text": "Read the code", "done": True},
                {"text": "Fix the bug", "done": False},
            ],
        )
        self.assertEqual(row["task_percent"], 50)
        self.assertTrue(row["task_progress_at"])

        # Another author's todo list does not touch my task.
        other = self.run_hook(
            ["tool", "--client", "freebuff", "--touch", "--author", "other"], event
        )
        self.assertEqual((other.returncode, other.stdout, other.stderr), (0, "", ""))
        self.assertEqual(progress()["task_percent"], 50)

        # Feature off: write_todos is ignored.
        board.update_hook_features({"freebuff_todos": False})
        event["tool_input"] = {"todos": [{"task": "Different list", "completed": False}]}
        off = self.run_hook(["tool", "--client", "freebuff", "--touch"], event)
        self.assertEqual((off.returncode, off.stdout, off.stderr), (0, "", ""))
        self.assertEqual(progress()["task_percent"], 50)

        # Todo sync still works when the activity ping is off.
        board.update_hook_features({"freebuff_todos": True, "freebuff_touch": False})
        event["tool_input"] = {
            "todos": [
                {"task": "Read the code", "completed": True},
                {"task": "Fix the bug", "completed": True},
            ]
        }
        done = self.run_hook(["tool", "--client", "freebuff", "--touch"], event)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        row = progress()
        self.assertEqual(row["task_percent"], 100)
        self.assertEqual(len(json.loads(row["task_todos"])), 2)

        # An explicit empty list clears the checklist.
        event["tool_input"] = {"todos": []}
        cleared = self.run_hook(["tool", "--client", "freebuff", "--touch"], event)
        self.assertEqual((cleared.returncode, cleared.stdout, cleared.stderr), (0, "", ""))
        row = progress()
        self.assertIsNone(row["task_todos"])
        self.assertIsNone(row["task_percent"])

    def test_freebuff_author_resolution(self):
        from client import hook

        args = types.SimpleNamespace(room=None, project=None, author=None, client="freebuff")
        with mock.patch.dict(os.environ, {}, clear=True):
            room, author, config, project = hook.resolve(
                args, {"hook_event_name": "PreToolUse", "cwd": str(self.repo)}
            )
        self.assertEqual((room, author, project), ("room1", "me", "proj"))
        self.write_config({"room": "room1", "project": "proj"})
        with mock.patch.dict(os.environ, {}, clear=True):
            _room, author, _config, _project = hook.resolve(
                args, {"hook_event_name": "PreToolUse", "cwd": str(self.repo)}
            )
        self.assertEqual(author, "freebuff")


class HooksHttpTest(MasterServiceTestCase):
    """Hooks section API: status per client and install buttons."""

    def test_hooks_status_and_install_endpoints(self):
        userhome = self.home / "userhome"
        userhome.mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(userhome)}):
            with self.running_server(with_master=True) as (base, httpd):
                status, data = self.http_request(base, "GET", "/api/hooks")
                self.assertEqual(status, 200, data)
                self.assertEqual(
                    [h["client"] for h in data["hooks"]],
                    ["claude", "cursor", "freebuff"],
                )
                self.assertTrue(all(h["installed"] is False for h in data["hooks"]))
                self.assertTrue(data["hooks"][2]["requires_approval"])
                self.assertFalse(data["hooks"][0]["requires_approval"])

                for client, events in (
                    ("claude", ["SessionStart", "Stop", "UserPromptSubmit"]),
                    ("cursor", ["beforeSubmitPrompt", "postToolUse", "sessionStart", "stop"]),
                    ("freebuff", ["PostToolUse", "PreToolUse"]),
                ):
                    status, data = self.http_request(
                        base, "POST", f"/api/hooks/{client}/install", {}
                    )
                    self.assertEqual(status, 200, data)
                    self.assertTrue(data["ok"])
                    self.assertTrue(data["hook"]["installed"], data)
                    self.assertEqual(sorted(data["hook"]["events"]), events)
                    self.assertTrue(data["hook"]["path"].startswith(str(userhome)), data)
                    self.assertTrue(Path(data["hook"]["path"]).exists())

                status, data = self.http_request(base, "GET", "/api/hooks")
                self.assertEqual(status, 200, data)
                self.assertTrue(all(h["installed"] for h in data["hooks"]))

                # Invalid JSON is reported per client and refuses install.
                (userhome / ".claude" / "settings.json").write_text("{bad", encoding="utf-8")
                status, data = self.http_request(base, "GET", "/api/hooks")
                self.assertEqual(status, 200, data)
                claude = data["hooks"][0]
                self.assertFalse(claude["installed"])
                self.assertIn("JSON", claude["error"])
                status, data = self.http_request(
                    base, "POST", "/api/hooks/claude/install", {}
                )
                self.assertEqual(status, 400, data)
                self.assertIn("not valid JSON", data["error"])
                status, data = self.http_request(base, "POST", "/api/hooks/nope/install", {})
                self.assertEqual(status, 404, data)

    def test_hooks_uninstall_endpoint_removes_only_agent_board_entries(self):
        userhome = self.home / "userhome"
        (userhome / ".claude").mkdir(parents=True)
        (userhome / ".claude" / "settings.json").write_text(
            json.dumps({
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo keep"}]}]}
            }),
            encoding="utf-8",
        )
        (userhome / ".agents").mkdir(parents=True)
        (userhome / ".agents" / "hooks.json").write_text(
            json.dumps({
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "*", "hooks": [{"type": "command", "command": "echo other"}]}
                    ]
                }
            }),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"HOME": str(userhome)}):
            with self.running_server(with_master=True) as (base, httpd):
                for client in ("claude", "cursor", "freebuff"):
                    status, data = self.http_request(
                        base, "POST", f"/api/hooks/{client}/install", {}
                    )
                    self.assertEqual(status, 200, data)

                status, data = self.http_request(base, "POST", "/api/hooks/freebuff/uninstall", {})
                self.assertEqual(status, 200, data)
                self.assertTrue(data["ok"], data)
                self.assertFalse(data["hook"]["installed"], data)
                self.assertEqual(data["hook"]["events"], [])
                freebuff_text = (userhome / ".agents" / "hooks.json").read_text(encoding="utf-8")
                self.assertIn("echo other", freebuff_text)
                self.assertNotIn("hook.py", freebuff_text)

                status, data = self.http_request(base, "POST", "/api/hooks/claude/uninstall", {})
                self.assertEqual(status, 200, data)
                self.assertFalse(data["hook"]["installed"], data)
                claude_text = (userhome / ".claude" / "settings.json").read_text(encoding="utf-8")
                self.assertIn("echo keep", claude_text)
                self.assertNotIn("hook.py", claude_text)

                status, data = self.http_request(base, "POST", "/api/hooks/cursor/uninstall", {})
                self.assertEqual(status, 200, data)
                self.assertFalse(data["hook"]["installed"], data)
                cursor_text = (userhome / ".cursor" / "hooks.json").read_text(encoding="utf-8")
                self.assertNotIn("hook.py", cursor_text)

                # Uninstall again is a harmless no-op; unknown clients are 404.
                status, data = self.http_request(base, "POST", "/api/hooks/cursor/uninstall", {})
                self.assertEqual(status, 200, data)
                self.assertFalse(data["hook"]["installed"], data)
                status, data = self.http_request(base, "POST", "/api/hooks/nope/uninstall", {})
                self.assertEqual(status, 404, data)

                # Invalid JSON refuses the uninstall instead of rewriting the file.
                (userhome / ".claude" / "settings.json").write_text("{bad", encoding="utf-8")
                status, data = self.http_request(base, "POST", "/api/hooks/claude/uninstall", {})
                self.assertEqual(status, 400, data)
                self.assertIn("not valid JSON", data["error"])


class AgentStarTest(MasterServiceTestCase):
    """Star/unstar an agent from its card in the Connected agents rail."""

    def test_star_agent_endpoint_and_roster(self):
        board.board_join({"room": "room1", "author": "agent-a", "project": "proj"})
        board.board_post({"room": "room1", "author": "agent-a", "kind": "note", "body": "hi"})

        def roster_entry(author):
            _, payload = board.board_roster({"room": "room1"})
            return next((e for e in payload["roster"] if e["author"] == author), None)

        self.assertIs(roster_entry("agent-a")["starred"], False)
        with self.running_server(with_master=True) as (base, httpd):
            status, data = self.http_request(
                base, "POST", "/api/rooms/room1/agents/agent-a/star", {"starred": True}
            )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["data"]["starred"])
            self.assertIs(roster_entry("agent-a")["starred"], True)

            status, data = self.http_request(
                base, "POST", "/api/rooms/room1/agents/agent-a/star", {"starred": False}
            )
            self.assertEqual(status, 200, data)
            self.assertFalse(data["data"]["starred"])
            self.assertIs(roster_entry("agent-a")["starred"], False)

            status, data = self.http_request(
                base, "POST", "/api/rooms/room1/agents/agent-a/star", {"starred": "yes"}
            )
            self.assertEqual(status, 400, data)
            status, data = self.http_request(
                base, "POST", "/api/rooms/room1/agents/human/star", {"starred": True}
            )
            self.assertEqual(status, 400, data)
            status, data = self.http_request(
                base, "POST", "/api/rooms/room1/agents/nobody/star", {"starred": True}
            )
            self.assertEqual(status, 404, data)
            status, data = self.http_request(
                base, "POST", "/api/rooms/nope/agents/agent-a/star", {"starred": True}
            )
            self.assertEqual(status, 404, data)

            # Removing the agent clears its star too.
            status, data = self.http_request(
                base, "POST", "/api/rooms/room1/agents/agent-a/star", {"starred": True}
            )
            self.assertEqual(status, 200, data)
            status, data = self.http_request(
                base, "DELETE", "/api/rooms/room1/agents/agent-a", {"author": "human"}
            )
            self.assertEqual(status, 200, data)
            rows = self.query(
                "SELECT author FROM room_starred_agents WHERE room = 'room1' AND author = 'agent-a'"
            )
            self.assertEqual(rows, [])


class _VoiceStub:
    """Tiny local stand-in for voice_service.py used by the HTTP route tests."""

    def __init__(self):
        self.requests = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, payload, code=200):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/health":
                    return self._send(
                        {
                            "ok": True,
                            "service": "agent-board-voice",
                            "engine": "cohere",
                            "loading": None,
                            "error": None,
                            "device": "cuda",
                        }
                    )
                return self._send({"ok": False, "error": "not found"}, 404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                stub.requests.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "content_type": self.headers.get("Content-Type"),
                        "body": body,
                    }
                )
                path = urlparse(self.path).path
                if path == "/transcribe":
                    return self._send({"ok": True, "text": "hello there", "engine": "cohere", "ms": 12})
                if path == "/warm":
                    try:
                        engine = json.loads(body.decode("utf-8") or "{}").get("engine", "granite")
                    except Exception:
                        engine = "granite"
                    return self._send({"ok": True, "engine": engine, "ms": 42})
                return self._send({"ok": False, "error": "not found"}, 404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.httpd.server_address[1]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class VoiceEnginesTest(MasterServiceTestCase):
    def test_voice_config_default_and_update(self):
        cfg = board.read_voice_config()
        self.assertEqual(cfg["engine"], "browser")
        self.assertEqual(cfg["default_engine"], "browser")
        self.assertEqual([engine["id"] for engine in cfg["engines"]], ["browser", "granite", "cohere"])
        self.assertTrue(cfg["engines"][0]["packaged"])
        self.assertFalse(cfg["engines"][1]["packaged"])
        updated = board.update_voice_config({"engine": "cohere"})
        self.assertEqual(updated["engine"], "cohere")
        self.assertEqual(board.read_voice_config()["engine"], "cohere")
        self.assertEqual(board.update_voice_config({"engine": "browser"})["engine"], "browser")
        with self.assertRaises(board.BoardError):
            board.update_voice_config({"engine": "nope"})
        with self.assertRaises(board.BoardError):
            board.update_voice_config({})

    def test_voice_routes_default_and_patch(self):
        with mock.patch.object(webui, "voice_installed", return_value=False), mock.patch.object(
            webui.voice_setup, "model_cached", return_value=False
        ), self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/voice")
            self.assertEqual(status, 200, data)
            self.assertEqual(data["engine"], "browser")
            self.assertEqual(data["default_engine"], "browser")
            self.assertFalse(data["service"]["installed"])
            engines = {engine["id"]: engine for engine in data["engines"]}
            self.assertTrue(engines["browser"]["installed"])
            self.assertFalse(engines["granite"]["installed"])
            self.assertFalse(engines["granite"]["installing"])
            status, data = self.http_request(base, "POST", "/api/voice/install", {"engine": "browser"})
            self.assertEqual(status, 400, data)
            status, data = self.http_request(base, "POST", "/api/voice/install", {"engine": "nope"})
            self.assertEqual(status, 400, data)
            status, data = self.http_request(base, "POST", "/api/voice/warm", {"engine": "browser"})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["engine"], "browser")
            status, data = self.http_request(base, "PATCH", "/api/voice", {"engine": "cohere"})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["engine"], "cohere")
            self.assertEqual(data["service"]["installed"], False)
            status, data = self.http_request(base, "GET", "/api/voice")
            self.assertEqual(status, 200, data)
            self.assertEqual(data["engine"], "cohere")
            status, data = self.http_request(base, "PATCH", "/api/voice", {"engine": "nope"})
            self.assertEqual(status, 400, data)
            self.assertFalse(data["ok"])
            status, data = self.http_request(base, "GET", "/api/voice/status")
            self.assertEqual(status, 200, data)
            self.assertFalse(data["service"]["running"])

    def test_voice_transcribe_and_warm_proxy(self):
        stub = _VoiceStub()
        self.addCleanup(stub.close)
        pcm = b"\x01\x02\x03\x04" * 8
        with mock.patch.dict(os.environ, {"AGENT_BOARD_VOICE_PORT": str(stub.port)}), mock.patch.object(
            webui, "voice_installed", return_value=True
        ), mock.patch.object(webui, "ensure_voice_running", return_value={"ok": True}):
            with self.running_server(with_master=False) as (base, httpd):
                req = urllib.request.Request(
                    base + "/api/voice/transcribe?engine=cohere",
                    data=pcm,
                    method="POST",
                    headers={"Content-Type": "audio/pcm"},
                )
                with urllib.request.urlopen(req, timeout=10) as res:
                    data = json.loads(res.read().decode("utf-8"))
                self.assertTrue(data["ok"], data)
                self.assertEqual(data["text"], "hello there")
                self.assertEqual(data["engine"], "cohere")
                self.assertEqual(stub.requests[-1]["path"], "/transcribe?engine=cohere")
                self.assertEqual(stub.requests[-1]["content_type"], "audio/pcm")
                self.assertEqual(stub.requests[-1]["body"], pcm)

                status, data = self.http_request(base, "POST", "/api/voice/warm", {"engine": "granite"})
                self.assertEqual(status, 200, data)
                self.assertEqual(data["engine"], "granite")
                self.assertEqual(stub.requests[-1]["path"], "/warm")
                self.assertEqual(json.loads(stub.requests[-1]["body"].decode("utf-8")), {"engine": "granite"})

                status, data = self.http_request(base, "POST", "/api/voice/warm", {"engine": "nope"})
                self.assertEqual(status, 400, data)
                status, data = self.http_request(base, "GET", "/api/voice/status")
                self.assertEqual(status, 200, data)
                self.assertTrue(data["service"]["running"])
                self.assertEqual(data["service"]["engine"], "cohere")
                self.assertEqual(data["service"]["device"], "cuda")

    def test_voice_transcribe_requires_install(self):
        with mock.patch.object(webui, "voice_installed", return_value=False), self.running_server(with_master=False) as (base, httpd):
            req = urllib.request.Request(
                base + "/api/voice/transcribe?engine=granite",
                data=b"\x00\x00" * 10,
                method="POST",
                headers={"Content-Type": "audio/pcm"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=10)
            self.assertEqual(ctx.exception.code, 503)
            payload = json.loads(ctx.exception.read().decode("utf-8"))
            self.assertIn("voice_setup.py setup", payload["error"])

    def test_voice_uninstall_route(self):
        with mock.patch.object(webui, "voice_installed", return_value=False), mock.patch.object(
            webui, "voice_health", return_value=None
        ), mock.patch.object(webui.voice_setup, "model_cached", return_value=True), mock.patch.object(
            webui.voice_setup,
            "remove_model",
            return_value={"engine": "cohere", "removed": True, "freed_bytes": 2048},
        ) as remove, self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(base, "PATCH", "/api/voice", {"engine": "cohere"})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["engine"], "cohere")
            status, data = self.http_request(base, "POST", "/api/voice/uninstall", {"engine": "cohere"})
            self.assertEqual(status, 200, data)
            self.assertTrue(data["uninstalled"])
            self.assertEqual(data["freed_bytes"], 2048)
            self.assertTrue(data["switched_to_browser"])
            self.assertEqual(data["config"]["engine"], "browser")
            remove.assert_called_once_with("cohere")
            status, data = self.http_request(base, "POST", "/api/voice/uninstall", {"engine": "browser"})
            self.assertEqual(status, 400, data)
            status, data = self.http_request(base, "POST", "/api/voice/uninstall", {"engine": "nope"})
            self.assertEqual(status, 400, data)

    def test_voice_remove_model_deletes_cache_dir(self):
        voice_setup = webui.voice_setup
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "models--ibm-granite--granite-speech-5.0-470m-turboctc"
            (folder / "blobs").mkdir(parents=True)
            (folder / "blobs" / "weights").write_bytes(b"x" * 128)
            with mock.patch.dict(os.environ, {"HF_HUB_CACHE": tmp}):
                self.assertFalse(voice_setup.model_cached("granite"))
                result = voice_setup.remove_model("granite")
                self.assertTrue(result["removed"])
                self.assertEqual(result["freed_bytes"], 128)
                self.assertFalse(folder.exists())
                again = voice_setup.remove_model("granite")
                self.assertFalse(again["removed"])
                self.assertEqual(again["freed_bytes"], 0)


class PortConfigTest(unittest.TestCase):
    def test_default_port_is_8047_and_configurable(self):
        self.assertEqual(webui.DEFAULT_PORT, 8047)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENT_BOARD_PORT", None)
            self.assertEqual(webui.board_port(), 8047)
            self.assertEqual(webui.board_url("0.0.0.0"), "http://127.0.0.1:8047")
        with mock.patch.dict(os.environ, {"AGENT_BOARD_PORT": "9012"}):
            self.assertEqual(webui.board_port(), 9012)
            self.assertEqual(webui.board_url("127.0.0.1"), "http://127.0.0.1:9012")
        for bad in ("", "abc", "0", "70000", "-1"):
            with mock.patch.dict(os.environ, {"AGENT_BOARD_PORT": bad}):
                self.assertEqual(webui.board_port(), 8047)

    def test_restart_script_defaults_to_8047(self):
        script = (ROOT / "restart.sh").read_text(encoding="utf-8")
        self.assertIn('PORT="${1:-${AGENT_BOARD_PORT:-8047}}"', script)

    def test_electron_default_port_is_8047(self):
        source = (ROOT / "electron" / "main.js").read_text(encoding="utf-8")
        self.assertIn("process.env.AGENT_BOARD_ELECTRON_PORT || process.env.AGENT_BOARD_PORT || 8047", source)


class LanAccessTest(MasterServiceTestCase):
    def raw_request(self, base, method, path, headers=None, body=None):
        parsed = urlparse(base)
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
        try:
            payload = None if body is None else json.dumps(body)
            request_headers = dict(headers or {})
            if payload is not None:
                request_headers.setdefault("Content-Type", "application/json")
            conn.request(method, path, body=payload, headers=request_headers)
            res = conn.getresponse()
            raw = res.read().decode("utf-8")
            try:
                data = json.loads(raw)
            except ValueError:
                data = raw
            return res.status, res.getheaders(), data
        finally:
            conn.close()

    def test_lan_config_is_stable_and_private(self):
        path = self.home / "lan.json"
        default = lan_access.read_config(board.HOME)
        self.assertFalse(default["enabled"])
        self.assertEqual(default["key"], "")
        self.assertFalse(path.exists())

        enabled = lan_access.update_config(board.HOME, enabled=True)
        self.assertTrue(enabled["enabled"])
        self.assertGreaterEqual(len(enabled["key"]), 24)
        self.assertTrue(path.exists())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

        # Stable across reads (restarts) until reset.
        self.assertEqual(lan_access.read_config(board.HOME)["key"], enabled["key"])
        # Disabling keeps the key stored but turns access off.
        disabled = lan_access.update_config(board.HOME, enabled=False)
        self.assertFalse(disabled["enabled"])
        self.assertEqual(disabled["key"], enabled["key"])
        self.assertFalse(lan_access.read_config(board.HOME)["enabled"])
        # Re-enabling reuses the same key.
        reenabled = lan_access.update_config(board.HOME, enabled=True)
        self.assertEqual(reenabled["key"], enabled["key"])
        # Reset rotates the key and keeps LAN access on.
        rotated = lan_access.update_config(board.HOME, rotate=True)
        self.assertTrue(rotated["enabled"])
        self.assertNotEqual(rotated["key"], enabled["key"])
        self.assertEqual(lan_access.read_config(board.HOME)["key"], rotated["key"])
        # Link format matches the X-Files style ?key= token.
        self.assertEqual(
            lan_access.access_url("192.168.1.200", 8047, "abc_DEF-123"),
            "http://192.168.1.200:8047/?key=abc_DEF-123",
        )

    def test_lan_routes_local_and_patch(self):
        with self.running_server(with_master=False) as (base, httpd):
            status, data = self.http_request(base, "GET", "/api/lan")
            self.assertEqual(status, 200, data)
            self.assertFalse(data["enabled"])
            self.assertEqual(data["url"], "")
            self.assertTrue(data["loopback_only"])
            self.assertFalse(data["listening"])

            status, data = self.http_request(base, "PATCH", "/api/lan", {"enabled": True})
            self.assertEqual(status, 200, data)
            self.assertTrue(data["enabled"])
            key = data["key"]
            self.assertTrue(key)
            self.assertTrue(data["url"].endswith("?key=" + key))

            status, data = self.http_request(base, "GET", "/api/lan")
            self.assertEqual(status, 200, data)
            self.assertEqual(data["key"], key)
            self.assertEqual(data["url"].split("?key=")[1], key)

            status, data = self.http_request(base, "PATCH", "/api/lan", {"rotate": True})
            self.assertEqual(status, 200, data)
            self.assertTrue(data["enabled"])
            new_key = data["key"]
            self.assertNotEqual(new_key, key)

            status, data = self.http_request(base, "PATCH", "/api/lan", {"enabled": False})
            self.assertEqual(status, 200, data)
            self.assertFalse(data["enabled"])
            self.assertEqual(data["url"], "")
            self.assertEqual(lan_access.read_config(board.HOME)["key"], new_key)

            status, data = self.http_request(base, "PATCH", "/api/lan", {})
            self.assertEqual(status, 400, data)
            status, data = self.http_request(base, "PATCH", "/api/lan", {"enabled": "yes"})
            self.assertEqual(status, 400, data)
            status, data = self.http_request(base, "DELETE", "/api/lan")
            self.assertEqual(status, 405, data)

    def test_lan_gate_requires_key_and_sets_cookie(self):
        with mock.patch.object(webui.BoardHandler, "_client_is_local", return_value=False):
            with self.running_server(with_master=False) as (base, httpd):
                # Off by default: LAN clients are refused (API and page).
                status, headers, data = self.raw_request(base, "GET", "/api/health")
                self.assertEqual(status, 403, data)
                self.assertIn("LAN access is off", data["error"])
                status, headers, data = self.raw_request(base, "GET", "/")
                self.assertEqual(status, 403, data)

                config = lan_access.update_config(board.HOME, enabled=True)
                key = config["key"]

                status, headers, data = self.raw_request(base, "GET", "/api/health")
                self.assertEqual(status, 403, data)
                self.assertIn("Access key required", data["error"])
                status, headers, data = self.raw_request(base, "GET", "/api/health?key=wrong")
                self.assertEqual(status, 403, data)
                status, headers, data = self.raw_request(base, "GET", "/api/health", {"Cookie": "agent_board_lan_key=wrong"})
                self.assertEqual(status, 403, data)
                status, headers, data = self.raw_request(base, "POST", "/api/shutdown", body={})
                self.assertEqual(status, 403, data)
                self.assertFalse(httpd.stopped_by_request)

                # Opening the ?key= link works and sets an HTTP-only cookie.
                status, headers, data = self.raw_request(base, "GET", f"/?key={key}")
                self.assertEqual(status, 200, data)
                self.assertIn("<html", data)
                cookies = [value for name, value in headers if name.lower() == "set-cookie"]
                self.assertTrue(cookies, headers)
                self.assertIn(f"agent_board_lan_key={key}", cookies[0])
                self.assertIn("HttpOnly", cookies[0])
                self.assertIn("SameSite=Lax", cookies[0])

                # The cookie is enough for later API and asset requests.
                status, headers, data = self.raw_request(
                    base, "GET", "/api/health", {"Cookie": f"agent_board_lan_key={key}"}
                )
                self.assertEqual(status, 200, data)
                self.assertTrue(data["ok"])
                status, headers, data = self.raw_request(base, "GET", "/static/app.js", {"Cookie": f"agent_board_lan_key={key}"})
                self.assertEqual(status, 200)
                self.assertIn("function api", data)
                status, headers, data = self.raw_request(base, "GET", f"/api/health?key={key}")
                self.assertEqual(status, 200, data)
                cookies = [value for name, value in headers if name.lower() == "set-cookie"]
                self.assertTrue(cookies)

                # Resetting the key invalidates the old link and cookie.
                rotated = lan_access.update_config(board.HOME, rotate=True)
                new_key = rotated["key"]
                self.assertNotEqual(new_key, key)
                status, headers, data = self.raw_request(base, "GET", "/api/health", {"Cookie": f"agent_board_lan_key={key}"})
                self.assertEqual(status, 403, data)
                status, headers, data = self.raw_request(base, "GET", f"/api/health?key={key}")
                self.assertEqual(status, 403, data)
                status, headers, data = self.raw_request(base, "GET", f"/api/health?key={new_key}")
                self.assertEqual(status, 200, data)

                # Disabling LAN access blocks even the current key.
                lan_access.update_config(board.HOME, enabled=False)
                status, headers, data = self.raw_request(base, "GET", f"/api/health?key={new_key}")
                self.assertEqual(status, 403, data)

    def test_lan_host_header_and_loopback_bypass(self):
        with self.running_server(with_master=False) as (base, httpd):
            # Loopback without a key still works on every endpoint.
            status, data = self.http_request(base, "GET", "/api/lan")
            self.assertEqual(status, 200, data)
            config = lan_access.update_config(board.HOME, enabled=True)
            key = config["key"]
            status, data = self.http_request(base, "GET", "/api/health")
            self.assertEqual(status, 200, data)

            with mock.patch.object(webui.BoardHandler, "_client_is_local", return_value=False), mock.patch.object(
                lan_access, "local_ip_addresses", return_value={"192.168.1.200"}
            ):
                status, headers, data = self.raw_request(
                    base, "GET", f"/?key={key}", {"Host": "192.168.1.200:8047"}
                )
                self.assertEqual(status, 200, data)
                status, headers, data = self.raw_request(
                    base, "GET", "/api/health", {"Host": "evil.example:8047"}
                )
                self.assertEqual(status, 403, data)
                self.assertIn("is not this board", data["error"])
                status, headers, data = self.raw_request(
                    base, "GET", "/api/health", {"Host": "10.0.0.9:8047"}
                )
                self.assertEqual(status, 403, data)
                self.assertIn("is not this board", data["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
