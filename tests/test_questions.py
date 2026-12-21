"""Tests for interactive question forms in the master service and OpenCode backend.

Run with:
    .venv/bin/python tests/test_questions.py -v
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server as board  # noqa: E402
import master_service as ms  # noqa: E402
import webui  # noqa: E402
from backends import FakeBackend, StreamMessage, opencode_backend  # noqa: E402

QUESTION_PROVIDERS = """\
[providers.fake]
replies = ["answered after question"]

[[providers.fake.questions]]
id = "frm-test-1"
title = "Pick color"

[[providers.fake.questions.fields]]
key = "q0"
type = "string"
title = "Color"
description = "Which color do you like?"
required = true
custom = true

[[providers.fake.questions.fields.options]]
value = "Red"
label = "Red"
description = "Choose red."

[[providers.fake.questions.fields.options]]
value = "Blue"
label = "Blue"
description = "Choose blue."

[[providers.fake.questions.fields]]
key = "q1"
type = "multiselect"
title = "Extras"
description = "Pick extras"
required = false

[[providers.fake.questions.fields.options]]
value = "x"
label = "X"

[[providers.fake.questions.fields.options]]
value = "y"
label = "Y"
"""


def wait_for(predicate, timeout=5.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


class OpenCodeQuestionBackendTest(unittest.TestCase):
    def test_form_created_replied_and_cancelled_events_normalize(self):
        backend = opencode_backend.OpenCodeBackend()
        state = {}
        event = {
            "type": "form.created",
            "data": {
                "form": {
                    "id": "frm_1",
                    "sessionID": "sess-1",
                    "title": "Questions",
                    "metadata": {"kind": "question"},
                    "fields": [
                        {
                            "key": "q0",
                            "type": "string",
                            "title": "Color",
                            "description": "Which color do you like?",
                            "required": True,
                            "custom": True,
                            "options": [
                                {"value": "Red", "label": "Red", "description": "Choose red."},
                                {"value": "Blue", "label": "Blue", "description": "Choose blue."},
                            ],
                        },
                        {
                            "key": "q1",
                            "type": "multiselect",
                            "title": "Extras",
                            "description": "Pick extras",
                            "options": [{"value": "x", "label": "X"}, {"value": "y", "label": "Y"}],
                            "minItems": 1,
                            "maxItems": 2,
                        },
                        {"key": "hidden", "type": "string", "hidden": True},
                    ],
                }
            },
        }
        self.assertEqual(backend._map_desktop_event(event, "sess-1", state=state), [])
        pending = state["pending_question"]
        self.assertEqual(pending["id"], "frm_1")
        self.assertEqual(pending["session_id"], "sess-1")
        self.assertEqual(pending["title"], "Questions")
        self.assertFalse(pending["classic"])
        self.assertEqual([f["key"] for f in pending["fields"]], ["q0", "q1"])
        first, second = pending["fields"]
        self.assertEqual((first["type"], first["title"], first["description"]), ("string", "Color", "Which color do you like?"))
        self.assertTrue(first["custom"])
        self.assertEqual([o["value"] for o in first["options"]], ["Red", "Blue"])
        self.assertEqual((second["type"], second["multiple"]), ("multiselect", True))
        self.assertEqual((second["min_items"], second["max_items"]), (1, 2))

        # A form for another session is ignored.
        other = {
            "type": "form.created",
            "data": {"form": {"id": "frm_2", "sessionID": "sess-2", "fields": [{"key": "q0", "type": "string"}]}},
        }
        backend._map_desktop_event(other, "sess-1", state=state)
        self.assertEqual(state["pending_question"]["id"], "frm_1")

        backend._map_desktop_event(
            {"type": "form.replied", "data": {"id": "frm_1", "sessionID": "sess-1", "answer": {"q0": "Red"}}},
            "sess-1",
            state=state,
        )
        self.assertIsNone(state["pending_question"])

        # Older desktop builds/fixtures put the form fields directly in data.
        direct = {
            "type": "form.created",
            "data": {
                "id": "frm_3",
                "sessionID": "sess-1",
                "title": "Questions",
                "fields": [{"key": "q0", "type": "string", "title": "Name"}],
            },
        }
        backend._map_desktop_event(direct, "sess-1", state=state)
        self.assertEqual(state["pending_question"]["id"], "frm_3")
        backend._map_desktop_event(
            {"type": "form.cancelled", "data": {"id": "frm_3", "sessionID": "sess-1"}},
            "sess-1",
            state=state,
        )
        self.assertIsNone(state["pending_question"])

    def test_answer_question_posts_answer_and_clears_pending(self):
        posts = []

        class Client:
            def post(self, path, **kwargs):
                posts.append((path, kwargs))
                return None

        backend = types.SimpleNamespace(
            _flavor="desktop",
            _require=lambda: Client(),
            _interrupt=lambda *args: None,
        )
        run = opencode_backend._OpenCodeRun(
            backend, cwd="/tmp/proj", session_id="sess-1", prompt="hi", model=None
        )
        run._event_state["pending_question"] = {
            "id": "frm_1",
            "session_id": "sess-1",
            "title": "Questions",
            "classic": False,
            "fields": [
                {
                    "key": "q0",
                    "type": "string",
                    "title": "Color",
                    "required": True,
                    "custom": False,
                    "options": [
                        {"value": "Red", "label": "Red"},
                        {"value": "Blue", "label": "Blue"},
                    ],
                },
                {
                    "key": "q1",
                    "type": "multiselect",
                    "title": "Extras",
                    "required": True,
                    "custom": False,
                    "options": [{"value": "x", "label": "X"}, {"value": "y", "label": "Y"}],
                    "min_items": 1,
                    "max_items": 2,
                },
            ],
        }
        with self.assertRaises(ValueError):
            run.answer_question("frm_1", {"q0": "Green", "q1": ["x"]})
        self.assertIsNotNone(run.pending_question)
        with self.assertRaises(RuntimeError):
            run.answer_question("frm_other", {"q0": "Red", "q1": ["x"]})
        with self.assertRaises(ValueError):
            run.answer_question("frm_1", {"q0": "Blue", "q1": []})
        self.assertEqual(posts, [])

        result = run.answer_question("frm_1", {"q0": "Blue", "q1": ["y", "x"]})
        self.assertEqual(result, {"q0": "Blue", "q1": ["y", "x"]})
        self.assertEqual(len(posts), 1)
        path, kwargs = posts[0]
        self.assertEqual(path, "/api/session/sess-1/form/frm_1/reply")
        self.assertEqual(kwargs["json_body"], {"answer": {"q0": "Blue", "q1": ["y", "x"]}})
        self.assertIsNone(run.pending_question)

    def test_classic_question_events_and_reply_payload(self):
        backend = opencode_backend.OpenCodeBackend()
        state = {}
        event = {
            "type": "question.asked",
            "properties": {
                "id": "qst_1",
                "sessionID": "sess-c",
                "questions": [
                    {
                        "question": "Which color?",
                        "header": "Color",
                        "options": [{"label": "Red", "description": ""}, {"label": "Blue", "description": ""}],
                        "multiple": False,
                    }
                ],
            },
        }
        backend._map_desktop_event(event, "sess-c", state=state)
        pending = state["pending_question"]
        self.assertEqual(pending["id"], "qst_1")
        self.assertTrue(pending["classic"])
        self.assertEqual(pending["fields"][0]["key"], "q0")
        self.assertEqual(pending["fields"][0]["description"], "Which color?")

        posts = []

        class Client:
            def post(self, path, **kwargs):
                posts.append((path, kwargs))
                return None

        run = opencode_backend._OpenCodeRun(
            types.SimpleNamespace(_flavor="classic", _require=lambda: Client(), _interrupt=lambda *args: None),
            cwd="/tmp/proj",
            session_id="sess-c",
            prompt="hi",
            model=None,
        )
        run._event_state["pending_question"] = pending
        run.answer_question("qst_1", {"q0": "Blue"})
        path, kwargs = posts[0]
        self.assertEqual(path, "/question/qst_1/reply")
        self.assertEqual(kwargs["json_body"], {"answers": [["Blue"]]})
        self.assertIsNone(run.pending_question)

        backend._map_desktop_event(
            {"type": "question.replied", "properties": {"sessionID": "sess-c", "requestID": "qst_1", "answers": [["Blue"]]}},
            "sess-c",
            state=state,
        )
        self.assertIsNone(state["pending_question"])


class FakeQuestionBackendTest(unittest.TestCase):
    def test_scripted_question_parks_run_until_answered(self):
        backend = FakeBackend()
        backend.configure(
            {
                "questions": [
                    {
                        "id": "frm-fake-1",
                        "title": "Pick",
                        "question": "Which?",
                        "options": ["Red", "Blue"],
                        "multiple": False,
                    }
                ],
                "replies": ["answered!"],
            }
        )
        with tempfile.TemporaryDirectory() as cwd:
            backend.connect(cwd)
            agent = backend.create(cwd, model="fake-model")
            run = agent.send("hello")
            self.assertEqual(run.status, "running")
            self.assertEqual(run.total_tokens, 0)
            pending = run.pending_question
            self.assertEqual(pending["id"], "frm-fake-1")
            self.assertEqual(pending["fields"][0]["description"], "Which?")

            messages = []
            thread = threading.Thread(target=lambda: messages.extend(list(run.messages())))
            thread.start()
            time.sleep(0.05)
            self.assertTrue(thread.is_alive())
            with self.assertRaises(ValueError):
                run.answer_question("frm-fake-1", {})
            with self.assertRaises(RuntimeError):
                run.answer_question("frm-other", {"q0": "Red"})
            run.answer_question("frm-fake-1", {"q0": "Blue"})
            thread.join(2.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(run.status, "finished")
            self.assertEqual(run.wait().status, "finished")
            self.assertEqual(run.answers, {"q0": "Blue"})
            self.assertIsNone(run.pending_question)
            self.assertEqual(
                [getattr(m, "status", None) for m in messages if getattr(m, "type", None) == "status"],
                ["finished"],
            )

            # One scripted question per send; the next turn finishes normally.
            second = agent.send("next")
            self.assertEqual(second.status, "finished")
            self.assertIsNone(second.pending_question)
            self.assertTrue(any(getattr(m, "type", None) == "assistant" for m in second.messages()))

    def test_cancel_clears_pending_question_and_unblocks_run(self):
        backend = FakeBackend()
        backend.configure({"questions": [{"question": "Pick?", "options": ["A", "B"]}]})
        with tempfile.TemporaryDirectory() as cwd:
            backend.connect(cwd)
            agent = backend.create(cwd, model="fake-model")
            run = agent.send("hello")
            self.assertEqual(run.status, "running")
            self.assertIsNotNone(run.pending_question)
            messages = []
            thread = threading.Thread(target=lambda: messages.extend(list(run.messages())))
            thread.start()
            time.sleep(0.05)
            run.cancel()
            thread.join(2.0)
            self.assertFalse(thread.is_alive())
            self.assertIsNone(run.pending_question)
            self.assertEqual(run.status, "cancelled")
            self.assertEqual(
                [getattr(m, "status", None) for m in messages if getattr(m, "type", None) == "status"],
                ["cancelled"],
            )


class MasterQuestionFlowTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ab-question-")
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

    def enable_fake(self):
        def write_setting(key, value):
            text = json.dumps(value)

            def work(con):
                con.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, text),
                )

            board._write(work)

        write_setting(
            "providers",
            {
                "fake": {
                    "enabled": True,
                    "max_agents": 5,
                    "allowed_models": ["fake-model"],
                }
            },
        )
        write_setting("per_project_max_agents", 8)

    def write_question_providers(self):
        path = self.home / "providers.toml"
        path.write_text(QUESTION_PROVIDERS, encoding="utf-8")
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        return path

    def make_service(self):
        service = ms.MasterService(board)
        self.addCleanup(service.close)
        return service

    def http_request(self, base, method, path, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(base + path, data=data, method=method)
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
    def running_server(self, service):
        httpd = webui.BoardHTTPServer(("127.0.0.1", 0), board)
        httpd.master = service
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_address[1]}"
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def start_parked_master(self):
        self.write_question_providers()
        self.enable_fake()
        service = self.make_service()
        agent = service.spawn("proj", "room1", "fake", "fake-model", role="master")
        handle = agent["handle"]
        service.prompt_async(handle, "please ask a question")
        pending = wait_for(lambda: service.live_state(handle).get("pending_question"))
        self.assertIsNotNone(pending, "question form never became pending")
        return service, handle, pending

    def test_live_state_snapshot_and_http_answer_complete_parked_turn(self):
        service, handle, pending = self.start_parked_master()
        self.assertEqual(pending["id"], "frm-test-1")
        self.assertEqual(pending["title"], "Pick color")
        self.assertEqual([f["key"] for f in pending["fields"]], ["q0", "q1"])

        snap = service.snapshot(project="proj")
        view = next(item for item in snap["owned"] if item["handle"] == handle)
        self.assertEqual(view["pending_question"]["id"], "frm-test-1")
        self.assertEqual(service._get_agent(handle)["state"], "running")

        with self.running_server(service) as base:
            status, history = self.http_request(base, "GET", f"/api/owned/{handle}/history")
            self.assertEqual(status, 200, history)
            self.assertEqual(history["live"]["pending_question"]["id"], "frm-test-1")
            status, data = self.http_request(base, "GET", "/api/owned?project=proj")
            self.assertEqual(status, 200, data)
            owned = next(item for item in data["owned"] if item["handle"] == handle)
            self.assertEqual(owned["pending_question"]["id"], "frm-test-1")

            status, data = self.http_request(
                base,
                "POST",
                f"/api/owned/{handle}/question",
                {"form_id": "frm-wrong", "answers": {"q0": "Red"}},
            )
            self.assertEqual(status, 409, data)
            self.assertIn("stale", data.get("error", "").lower())

            status, data = self.http_request(
                base,
                "POST",
                f"/api/owned/{handle}/question",
                {"form_id": "frm-test-1", "answers": {"q1": ["x"]}},
            )
            self.assertEqual(status, 400, data)
            self.assertIn("color", data.get("error", "").lower())

            status, data = self.http_request(
                base,
                "POST",
                f"/api/owned/{handle}/question",
                {"form_id": "frm-test-1", "answers": {"q0": "Blue", "q1": ["y"]}},
            )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["answered"])
            self.assertEqual(data["answer"], {"q0": "Blue", "q1": ["y"]})

            turns = wait_for(
                lambda: [t for t in service.history(handle) if t["role"] == "assistant"]
            )
            self.assertTrue(turns, "parked turn did not finish after answer")
            self.assertEqual(turns[-1]["text"], "answered after question")

            status, history = self.http_request(base, "GET", f"/api/owned/{handle}/history")
            self.assertEqual(status, 200, history)
            self.assertIsNone(history["live"]["pending_question"])
            self.assertEqual(history["agent"]["state"], "idle")
            status, data = self.http_request(base, "GET", "/api/owned?project=proj")
            owned = next(item for item in data["owned"] if item["handle"] == handle)
            self.assertIsNone(owned["pending_question"])

            # The form is gone once it was answered.
            status, data = self.http_request(
                base,
                "POST",
                f"/api/owned/{handle}/question",
                {"form_id": "frm-test-1", "answers": {"q0": "Blue"}},
            )
            self.assertEqual(status, 409, data)
            status, data = self.http_request(
                base, "POST", "/api/owned/nobody/question", {"form_id": "x", "answers": {"q0": "Red"}}
            )
            self.assertEqual(status, 404, data)

    def test_cancel_clears_pending_question(self):
        service, handle, pending = self.start_parked_master()
        self.assertTrue(service.cancel(handle)["state"] != "running")
        self.assertIsNone(service.live_state(handle).get("pending_question"))
        turns = service.history(handle)
        self.assertFalse(any(t["role"] == "assistant" for t in turns))
        with self.assertRaises(ms.MasterServiceError) as caught:
            service.answer_question(handle, pending["id"], {"q0": "Blue"})
        self.assertEqual(caught.exception.status, 409)
        snap = service.snapshot(project="proj")
        owned = next(item for item in snap["owned"] if item["handle"] == handle)
        self.assertIsNone(owned["pending_question"])

    def test_master_prompt_allows_implementation_only_when_human_explicitly_tells(self):
        text = ms.agent_first_prompt(
            "master-agent", "room1", role="master", project="proj"
        ).lower()
        self.assertNotIn("the master never implements changes itself", text)
        self.assertIn("unless the human explicitly tells you to", text)
        self.assertIn("delegating work to project agents", text)
        self.assertIn("coordinate", text)
        self.assertIn("kind=task", text)
        self.assertIn("dev room", text)
        self.assertIn("end your turn", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
