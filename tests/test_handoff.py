"""Tests for master-agent handoffs: replacement, queued spawns and restart/resume.

Run with:
    .venv/bin/python tests/test_handoff.py -v
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_owned import MasterServiceTestCase, board, ms  # noqa: E402
import handoff_service as hs  # noqa: E402
from backends import FakeBackend, StreamMessage  # noqa: E402


class HandoffTest(MasterServiceTestCase):
    def setUp(self):
        super().setUp()
        self.enable_fake(max_agents=10, allowed_models=["fake-model", "other-model"], per_project=10)
        self.service = self.new_service()
        self.master = self.service.spawn("proj", "room1", "fake", "fake-model", role="master")["handle"]
        self.worker = self.service.spawn("proj", "room1", "fake", "fake-model", handle="builder")["handle"]

    def new_service(self, **kwargs):
        service = self.make_service(**kwargs)
        service.handoffs.enable_admin("127.0.0.1", 9)
        service.handoffs.preflight = lambda: None
        service.launched = []
        service.handoffs.restart_launcher = lambda: service.launched.append(True)
        return service

    def key(self, service=None, handle=None):
        service = service or self.service
        return service.handoffs.admin_env(handle or self.master, "proj")[hs.ADMIN_KEY_ENV]

    def call(self, tool, service=None, **args):
        service = service or self.service
        return service.handoffs.admin_call(self.key(service), tool, args)

    def as_agent(self, handle, fn, **args):
        with mock.patch.dict(os.environ, {"AGENT_BOARD_HANDLE": handle}):
            return fn({"room": "room1", "author": handle, **args})[1]

    def post(self, body, kind="note", author="human", **extra):
        return board.board_post({"room": "room1", "author": author, "kind": kind, "body": body, **extra})[1]["seq"]

    def message(self, seq):
        return self.query("SELECT * FROM messages WHERE seq = ?", (seq,))[0]

    def settle(self, service=None):
        service = service or self.service
        deadline = time.time() + 5
        while time.time() < deadline:
            if not service._waking and not service._active:
                return
            time.sleep(0.01)
        self.fail("agents did not settle")

    def prompts(self, handle, service=None):
        return [t["text"] for t in (service or self.service).history(handle)
                if t["role"] == "user" and t["source"] != "intro"]

    # -- authorization ---------------------------------------------------

    def test_only_the_master_gets_an_admin_key(self):
        master_env = self.service._mcp_servers(self.master, "room1", "master", "proj")["agent-board"]["env"]
        worker_env = self.service._mcp_servers(self.worker, "room1", "worker", "proj")["agent-board"]["env"]
        self.assertIn(hs.ADMIN_KEY_ENV, master_env)
        self.assertNotIn(hs.ADMIN_KEY_ENV, worker_env)
        with self.assertRaises(ms.MasterServiceError) as caught:
            self.service.handoffs.admin_call("wrong", "board_handoffs", {})
        self.assertEqual(caught.exception.status, 403)

    def test_master_is_scoped_to_its_project(self):
        self.add_project_and_room()
        other = self.service.spawn("other", "room2", "fake", "fake-model", handle="outsider")["handle"]
        with self.assertRaises(ms.MasterServiceError):
            self.call("board_replace_agent", agent=other)
        with self.assertRaises(ms.MasterServiceError):
            self.call("board_spawn_agent", room="room2", provider="fake")
        with self.assertRaises(ms.MasterServiceError):
            self.call("board_handoffs", project="other")
        with self.assertRaises(ms.MasterServiceError):
            self.call("board_replace_agent", agent=self.master)
        with self.assertRaises(ms.MasterServiceError):
            self.call("board_handoffs", author=self.worker)

    def test_mcp_lists_and_forwards_handoff_tools_only_for_the_master(self):
        with self.running_server(service=self.service) as (base, httpd):
            self.service.handoffs.enable_admin("127.0.0.1", httpd.server_address[1])
            env = self.service._mcp_servers(self.master, "room1", "master", "proj")["agent-board"]["env"]
            sent = []
            with mock.patch.object(board, "respond", side_effect=lambda mid, result: sent.append(result)):
                with mock.patch.dict(os.environ, env):
                    board.handle({"method": "tools/list", "id": 1})
                    board.handle({"method": "initialize", "id": 2, "params": {}})
                    text, data = board.call_tool("board_spawn_agent", {
                        "room": "room1", "provider": "fake", "handle": "helper", "task": "Paint the fence"})
                    self.assertEqual(data["status"], "done", text)
                    with self.assertRaises(board.BoardError):
                        board.call_tool("board_replace_agent", {"agent": "nobody"})
                with mock.patch.dict(os.environ, {**env, "AGENT_BOARD_HANDLE": self.worker}):
                    board.handle({"method": "tools/list", "id": 3})
                    with self.assertRaises(board.BoardError):
                        board.call_tool("board_handoffs", {})
            self.assertIn("board_replace_agent", {t["name"] for t in sent[0]["tools"]})
            self.assertIn("board_schedule_restart", sent[1]["instructions"])
            self.assertNotIn("board_replace_agent", {t["name"] for t in sent[2]["tools"]})
            status, _ = self.http_request(base, "POST", hs.ADMIN_PATH, {"tool": "board_handoffs", "args": {}})
            self.assertEqual(status, 403)
            status, _ = self.http_request(base, "POST", hs.ADMIN_PATH, {"tool": "board_handoffs", "args": {}},
                                          headers={hs.ADMIN_HEADER: env[hs.ADMIN_KEY_ENV], "Origin": base})
            self.assertEqual(status, 403)
            status, data = self.http_request(base, "POST", "/api/rooms/room1/messages",
                                             {"author": self.master, "kind": "note", "body": "x"})
            self.assertEqual(status, 400, data)
            self.settle()

    def test_system_author_is_reserved_and_hidden(self):
        self.call("board_replace_agent", agent=self.worker, handle="builder-2")
        self.settle()
        with self.assertRaises(board.BoardError):
            self.post("fake", author=board.SYSTEM_AUTHOR)
        roster = board.board_roster({"room": "room1"})[1]["roster"]
        self.assertNotIn(board.SYSTEM_AUTHOR, {entry["author"] for entry in roster})

    # -- replacement -----------------------------------------------------

    def test_replace_moves_tasks_and_briefs_the_new_worker(self):
        task = self.post("@builder Build the shed", kind="task", to=self.worker)
        self.as_agent(self.worker, board.board_claim_task, seq=task, todos=["walls", "roof"])
        self.as_agent(self.worker, board.board_task_progress, seq=task, done=[1])
        follow = self.post("Use cedar for the roof", reply_to=task)
        self.as_agent(self.worker, board.board_post, kind="note", body="Walls are up")
        self.as_agent(self.worker, board.board_claim, paths=["shed.py"])
        self.service.prompt(self.worker, "start")
        self.service.handoffs.record_activity(self.worker, "finished", [{"kind": "edit", "label": "edit shed.py"}])

        text, data = self.call("board_replace_agent", agent=self.worker, handle="builder-2",
                               model="other-model", brief="Finish today")
        self.assertEqual(data["status"], "done", text)
        self.settle()
        self.assertEqual(self.service._get_agent(self.worker)["state"], "retired")
        new = self.service._get_agent("builder-2")
        self.assertEqual((new["room"], new["model"], new["spawned_by"]), ("room1", "other-model", self.master))
        row = self.message(task)
        self.assertEqual((row["claimed_by"], row["to_author"], row["task_percent"]), ("builder-2", "builder-2", 50))
        self.assertEqual(self.query("SELECT * FROM claims"), [])
        brief = self.prompts("builder-2")[0]
        for expected in ("Build the shed", "[x] 1. walls", "[ ] 2. roof", f"[{follow}]", "Walls are up",
                         "edit shed.py", "shed.py", "Finish today", "fake reply: start"):
            self.assertIn(expected, brief)
        self.assertEqual(self.service.wake_tick(background=False), [])
        with self.assertRaises(ms.MasterServiceError):
            self.call("board_replace_agent", agent=self.worker)

    def test_replace_works_at_the_provider_limit(self):
        self.enable_fake(max_agents=2, per_project=2)
        _, data = self.call("board_replace_agent", agent=self.worker)
        self.assertEqual(data["status"], "done")
        self.settle()

    def test_failed_replacement_keeps_the_old_worker(self):
        class Broken(FakeBackend):
            def create(self, *args, **kwargs):
                raise RuntimeError("no capacity upstream")

        self.service._backend_factory = lambda provider, settings: Broken()
        with self.assertRaises(ms.MasterServiceError) as caught:
            self.call("board_replace_agent", agent=self.worker, handle="builder-2")
        self.assertIn("no capacity upstream", str(caught.exception))
        self.assertEqual(self.service._get_agent(self.worker)["state"], "idle")
        _, listing = self.call("board_handoffs")
        self.assertEqual(listing["handoffs"][0]["status"], "failed")

    def test_replacing_a_running_worker_keeps_its_live_activity(self):
        class Busy(FakeBackend):
            def resume(self, *args, **kwargs):
                agent = super().resume(*args, **kwargs)
                original = agent.send

                def send(prompt, **kw):
                    run = original(prompt, **kw)
                    inner = run.messages

                    def messages():
                        yield StreamMessage(type="tool_call", name="edit", call_id="c1",
                                            args={"path": "live.py"}, status="completed")
                        yield from inner()
                    run.messages = messages
                    return run
                agent.send = send
                return agent

        backend = Busy()
        backend.configure({"questions": ["wait?"]})
        self.service._backends[self.worker] = backend
        self.service.prompt_async(self.worker, "work")
        deadline = time.time() + 5
        while not self.service.live_tools(self.worker) and time.time() < deadline:
            time.sleep(0.01)
        self.call("board_replace_agent", agent=self.worker, handle="builder-2")
        self.settle()
        self.assertIn("edit live.py", self.prompts("builder-2")[0])

    # -- spawn -----------------------------------------------------------

    def test_spawn_with_task(self):
        _, data = self.call("board_spawn_agent", room="room1", provider="fake", handle="helper",
                            task="Paint the fence", refs=["file:fence.md"])
        self.settle()
        seq = data["steps"]["spawn"]["task"]
        row = self.message(seq)
        self.assertEqual((row["kind"], row["claimed_by"], row["author"]), ("task", "helper", board.SYSTEM_AUTHOR))
        self.assertIn(f"[{seq}]", self.prompts("helper")[0])
        self.assertIn("file:fence.md", self.prompts("helper")[0])

    def test_pending_handles_are_reserved(self):
        self.call("board_spawn_agent", room="room1", provider="fake", handle="later", after_restart=True)
        with self.assertRaises(ms.MasterServiceError):
            self.call("board_spawn_agent", room="room1", provider="fake", handle="later")

    # -- crash safety ----------------------------------------------------

    def test_crash_after_spawn_resumes_without_repeating(self):
        with mock.patch.object(self.service.handoffs, "_finish_delivery", side_effect=hs._Later()):
            with mock.patch.object(hs, "WAIT_S", 0):
                _, data = self.call("board_replace_agent", agent=self.worker, handle="builder-2")
        self.assertEqual(data["status"], "running")
        self.service.close()
        again = self.new_service()
        self.assertIn("builder-2", again._wake_hold)
        again.handoffs.tick()
        self.settle(again)
        self.assertEqual(again.handoffs.job(data["id"])["status"], "done")
        self.assertEqual(len(self.prompts("builder-2", again)), 1)
        notices = self.query("SELECT * FROM messages WHERE author = ?", (board.SYSTEM_AUTHOR,))
        self.assertEqual(len(notices), 1)

    def test_repeated_crashes_give_up(self):
        with mock.patch.object(self.service.handoffs, "_do_spawn", side_effect=hs._Later()):
            with mock.patch.object(hs, "WAIT_S", 0):
                _, data = self.call("board_spawn_agent", room="room1", provider="fake")
        service = self.service
        for _ in range(hs.MAX_ATTEMPTS + 1):
            service.close()
            service = self.new_service()
        job = service.handoffs.job(data["id"])
        self.assertEqual(job["status"], "failed")
        self.assertIn("gave up", job["error"])

    # -- restart ---------------------------------------------------------

    def test_restart_waits_for_the_master_and_resumes(self):
        board._write(lambda con: con.execute(
            "UPDATE owned_agents SET state = 'running' WHERE handle = ?", (self.master,)))
        self.service.prompt(self.worker, "keep building")
        board._write(lambda con: con.execute(
            "UPDATE owned_agents SET state = 'running' WHERE handle = ?", (self.worker,)))
        self.service.spawn("proj", "room1", "fake", "fake-model", handle="old")
        _, queued = self.call("board_replace_agent", agent="old", handle="new", after_restart=True)
        _, restart = self.call("board_schedule_restart", reason="load fixes",
                               spawns=[{"room": "room1", "provider": "fake", "handle": "extra", "brief": "help"}])
        self.assertEqual(len(restart["queued"]), 2)
        self.service.handoffs.tick()
        self.assertEqual(self.service.launched, [])
        board._write(lambda con: con.execute(
            "UPDATE owned_agents SET state = 'idle' WHERE handle = ?", (self.master,)))
        self.assertIn(self.master, self.service._wake_hold)
        self.service.handoffs.tick()
        self.assertEqual(self.service.launched, [True])
        self.assertEqual(self.service.handoffs.job(restart["id"])["status"], "restarting")
        self.service.close()

        again = self.new_service()
        again.handoffs.tick()
        self.settle(again)
        job = again.handoffs.job(restart["id"])
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(again.handoffs.job(queued["id"])["status"], "done")
        self.assertEqual(again._get_agent("old")["state"], "retired")
        self.assertEqual(len(self.prompts("extra", again)), 1)
        resumed = self.prompts(self.worker, again)
        self.assertEqual(len(resumed), 2)
        self.assertIn("interrupted", resumed[-1])
        self.assertIn("keep building", resumed[-1])
        report = self.prompts(self.master, again)[-1]
        self.assertIn("load fixes", report)
        self.assertIn(f"{self.worker}: resumed", report)
        self.assertEqual(again.wake_tick(background=False), [])
        again.handoffs.tick()
        self.assertEqual(len(self.prompts(self.master, again)), 1)

    def test_restart_reports_failed_steps_and_explicit_resumes(self):
        self.service._mark_error(self.worker, "boom")
        _, restart = self.call("board_schedule_restart",
                               resume=[{"agent": self.worker, "instructions": "Use the new plan"}],
                               spawns=[{"room": "room1", "provider": "fake", "handle": "extra"}])
        self.service.handoffs.tick()
        self.service.close()
        self.enable_fake(max_agents=2, per_project=2)
        again = self.new_service()
        again.handoffs.tick()
        self.settle(again)
        job = again.handoffs.job(restart["id"])
        self.assertEqual(job["status"], "done")
        self.assertIn("1 step(s) failed", job["error"])
        self.assertIn("Use the new plan", self.prompts(self.worker, again)[-1])
        self.assertIn("at its limit", self.prompts(self.master, again)[-1])

    def test_failed_preflight_cancels_the_restart_and_tells_the_master(self):
        def broken():
            raise ms.MasterServiceError("SyntaxError in server.py")
        self.service.handoffs.preflight = broken
        _, restart = self.call("board_schedule_restart",
                               spawns=[{"room": "room1", "provider": "fake", "handle": "extra"}])
        self.service.handoffs.tick()
        self.service.handoffs.tick()
        self.settle()
        self.assertEqual(self.service.launched, [])
        self.assertEqual(self.service.handoffs.job(restart["id"])["status"], "failed")
        self.assertEqual(self.service.handoffs.job(restart["queued"][0]["id"])["status"], "cancelled")
        self.assertIn("SyntaxError in server.py", self.prompts(self.master)[-1])

    def test_cancel_restart_cancels_its_queue(self):
        _, restart = self.call("board_schedule_restart",
                               replacements=[{"agent": self.worker, "handle": "b2"}])
        _, data = self.call("board_handoffs", cancel=restart["id"])
        self.assertEqual(len(data["cancelled"]), 2)
        self.service.handoffs.tick()
        self.assertEqual(self.service.launched, [])
        self.assertEqual(self.service._wake_hold, set())

    def test_provider_failure_on_delivery_fails_the_handoff(self):
        class NoSend(FakeBackend):
            def resume(self, *args, **kwargs):
                raise RuntimeError("provider unreachable")

        self.service._backend_factory = lambda provider, settings: NoSend()
        with self.assertRaises(ms.MasterServiceError) as caught:
            self.call("board_replace_agent", agent=self.worker, handle="builder-2")
        self.assertIn("provider unreachable", str(caught.exception))

    def test_shared_mcp_provider_refuses_ambiguous_callers(self):
        board._write(lambda con: con.execute("UPDATE owned_agents SET provider = 'opencode'"))
        with self.assertRaises(ms.MasterServiceError):
            self.call("board_handoffs")
        board._write(lambda con: con.execute(
            "UPDATE owned_agents SET state = 'running' WHERE handle = ?", (self.master,)))
        self.call("board_handoffs")
        board._write(lambda con: con.execute(
            "UPDATE owned_agents SET state = 'running' WHERE handle = ?", (self.worker,)))
        with self.assertRaises(ms.MasterServiceError) as caught:
            self.call("board_handoffs")
        self.assertIn(self.worker, str(caught.exception))

    def test_activity_and_brief_limits(self):
        self.service.handoffs.record_activity(self.worker, "succeeded", [], "all good")
        self.assertEqual(self.query("SELECT * FROM owned_activity"), [])
        text = hs._with_closing("x" * (hs.MAX_BRIEF * 2), "closing line")
        self.assertTrue(text.endswith("closing line"))
        self.assertLessEqual(len(text.encode()), hs.MAX_BRIEF)

    def test_preflight_loads_the_code(self):
        self.service.handoffs._preflight()


if __name__ == "__main__":
    unittest.main()
