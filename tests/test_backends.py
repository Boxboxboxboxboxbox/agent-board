"""Tests for the Phase 2 provider backends (standard library only).

Run with:
    python3 tests/test_backends.py -v
"""

from __future__ import annotations

import ast
import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import backends  # noqa: E402
import credentials as credentials_mod  # noqa: E402
from backends import claude_backend, opencode_backend  # noqa: E402
from backends import (  # noqa: E402
    FakeBackend,
    RunResult,
    StreamMessage,
    Usage,
    assistant_text_message,
    available_backends,
    create_backend,
    usage_total_tokens,
)


def _assistant_texts(messages):
    chunks = []
    for message in messages:
        if getattr(message, "type", None) != "assistant":
            continue
        content = getattr(getattr(message, "message", None), "content", None) or []
        for block in content:
            if getattr(block, "type", None) == "text":
                chunks.append(getattr(block, "text", "") or "")
    return "".join(chunks)


class BaseHelpersTest(unittest.TestCase):
    def test_usage_total_tokens_shapes(self):
        self.assertEqual(usage_total_tokens(None), 0)
        self.assertEqual(usage_total_tokens(True), 0)
        self.assertEqual(usage_total_tokens(17), 17)
        self.assertEqual(usage_total_tokens(Usage(total_tokens=23)), 23)
        self.assertEqual(usage_total_tokens({"total_tokens": 9}), 9)
        self.assertEqual(usage_total_tokens({"tokens": {"total": 12}}), 12)

        class Duck:
            total_tokens = 31

        self.assertEqual(usage_total_tokens(Duck()), 31)

    def test_run_result_exposes_total_tokens(self):
        result = RunResult(status="finished", usage=Usage(total_tokens=44))
        self.assertEqual(result.status, "finished")
        self.assertEqual(result.total_tokens, 44)
        self.assertEqual(usage_total_tokens(result.usage), 44)
        self.assertEqual(RunResult().status, "finished")
        self.assertEqual(RunResult().total_tokens, 0)

    def test_assistant_text_message(self):
        message = assistant_text_message("hello")
        self.assertEqual(message.type, "assistant")
        block = message.message.content[0]
        self.assertEqual(block.type, "text")
        self.assertEqual(block.text, "hello")

    def test_backend_package_uses_stdlib_only(self):
        package = ROOT / "backends"
        allowed = set(sys.stdlib_module_names) | {
            "backends",
            "cursor_sdk",
            "claude_agent_sdk",
        }

        class ImportVisitor(ast.NodeVisitor):
            def __init__(self):
                self.depth = 0
                self.imports = []

            def visit_FunctionDef(self, node):
                self.depth += 1
                self.generic_visit(node)
                self.depth -= 1

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Import(self, node):
                for alias in node.names:
                    self.imports.append((alias.name.split(".")[0], self.depth, alias.name))

            def visit_ImportFrom(self, node):
                if node.level:
                    return
                module = node.module or ""
                self.imports.append((module.split(".")[0], self.depth, module))

        saw_lazy_sdk = False
        saw_lazy_claude = False
        for path in sorted(package.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            visitor = ImportVisitor()
            visitor.visit(tree)
            for top, depth, raw in visitor.imports:
                self.assertNotIn(top, {"larpide", "httpx"}, f"{path.name} imports {raw}")
                self.assertIn(top, allowed, f"{path.name} imports {raw}")
                if top == "cursor_sdk":
                    self.assertGreater(depth, 0, f"{path.name} must import cursor_sdk lazily")
                    saw_lazy_sdk = True
                if top == "claude_agent_sdk":
                    self.assertGreater(
                        depth, 0, f"{path.name} must import claude_agent_sdk lazily"
                    )
                    saw_lazy_claude = True
        self.assertTrue(saw_lazy_sdk, "cursor_backend should import cursor_sdk lazily")
        self.assertTrue(
            saw_lazy_claude, "claude_backend should import claude_agent_sdk lazily"
        )


class FakeBackendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def test_registry_exposes_fake_and_opencode(self):
        ids = available_backends()
        self.assertIn("fake", ids)
        self.assertIn("opencode", ids)
        backend = create_backend("fake")
        self.assertIsInstance(backend, FakeBackend)
        self.assertEqual(backend.id, "fake")
        self.assertEqual(backend.label, "Fake")
        with self.assertRaises(KeyError):
            create_backend("does-not-exist")

    def test_fake_turn_messages_usage_and_wait(self):
        backend = create_backend(
            "fake",
            {
                "model": "fake-a",
                "models": ["fake-a", "fake-b"],
                "replies": ["first reply", "second reply"],
                "total_tokens": [11, 22],
            },
        )
        self.assertIsNone(backend.validate())
        self.assertEqual(backend.default_model(), "fake-a")
        self.assertFalse(backend.supports_cursor_import())

        backend.connect(self.cwd)
        backend.set_cwd(self.cwd)
        self.assertEqual([info.id for info in backend.list_models()], ["fake-a", "fake-b"])

        servers = {
            "agent-board": {
                "command": sys.executable,
                "args": [str(ROOT / "server.py")],
                "env": {"AGENT_BOARD_ROOM": "agent-board"},
            }
        }
        agent = backend.create(self.cwd, name="builder", model="fake-a", mcp_servers=servers)
        self.assertEqual(agent.agent_id, "fake-1")
        self.assertEqual(agent.mcp_servers, servers)

        run = agent.send("hello")
        self.assertTrue(run.id.startswith("fake-run-"))
        self.assertEqual(run.status, "finished")
        self.assertEqual(run.total_tokens, 11)

        messages = list(run.messages())
        usage_messages = [m for m in messages if m.type == "usage"]
        status_messages = [m for m in messages if m.type == "status"]
        self.assertEqual(len(usage_messages), 1)
        self.assertIsInstance(usage_messages[0].usage, Usage)
        self.assertEqual(usage_messages[0].usage.total_tokens, 11)
        self.assertEqual(len(status_messages), 1)
        self.assertEqual(status_messages[0].status, "finished")
        self.assertEqual(messages[-1].type, "status")
        self.assertEqual(_assistant_texts(messages), "first reply")
        self.assertEqual(run.text(), "first reply")

        result = run.wait()
        self.assertEqual(result.status, "finished")
        self.assertEqual(result.total_tokens, 11)
        self.assertEqual(result.usage.total_tokens, 11)
        self.assertEqual(usage_total_tokens(result.usage), 11)

        second = agent.send("again")
        self.assertEqual(list(second.messages())[-1].status, "finished")
        self.assertEqual(_assistant_texts(list(second.messages())), "second reply")
        self.assertEqual(second.wait().total_tokens, 22)

        third = agent.send("third")
        self.assertEqual(third.text(), "second reply")
        self.assertEqual(third.wait().total_tokens, 22)

        history = agent.list_messages()
        self.assertEqual(len(history), 6)
        self.assertEqual(history[0].type, "user")
        self.assertEqual(history[0].text, "hello")
        self.assertEqual(_assistant_texts(history), "first replysecond replysecond reply")

        chats = backend.list_chats(self.cwd)
        self.assertEqual([chat.agent_id for chat in chats], ["fake-1"])
        self.assertEqual(chats[0].name, "builder")

        other_servers = {"agent-board": {"command": "python3", "args": ["x.py"]}}
        resumed = backend.resume(self.cwd, "fake-1", model="fake-b", mcp_servers=other_servers)
        self.assertEqual(resumed.agent_id, "fake-1")
        self.assertEqual(resumed.model, "fake-b")
        self.assertEqual(resumed.mcp_servers, other_servers)
        external = backend.resume(self.cwd, "external-9", model="fake-b", mcp_servers=servers)
        self.assertEqual(external.agent_id, "external-9")
        self.assertEqual(external.mcp_servers, servers)
        self.assertEqual(len(backend.list_chats(self.cwd)), 2)

        self.assertEqual(backend.cancel_runs(self.cwd, "fake-1"), 0)
        backend.delete(self.cwd, "fake-1")
        self.assertEqual([chat.agent_id for chat in backend.list_chats(self.cwd)], ["external-9"])
        self.assertEqual(backend.create(self.cwd, model="fake-a").agent_id, "fake-2")
        backend.close()

    def test_fake_scripted_reply_forms_and_defaults(self):
        backend = FakeBackend()
        backend.configure({"replies": {"ping": "pong"}})
        backend.connect(self.cwd)
        agent = backend.create(self.cwd, model=backend.default_model())
        self.assertEqual(agent.send("ping").text(), "pong")
        self.assertEqual(agent.send("other").text(), "fake reply: other")
        self.assertEqual(agent.send("other").wait().usage.total_tokens, 42)

        backend.configure({"reply": "fixed", "total_tokens": 5})
        self.assertEqual(agent.send("anything").text(), "fixed")
        self.assertEqual(agent.send("anything").wait().total_tokens, 5)

        backend.configure({"replies": ["a", "b"], "total_tokens": []})
        self.assertEqual(agent.send("one").text(), "a")
        self.assertEqual(agent.send("two").text(), "b")
        self.assertEqual(agent.send("three").text(), "b")

        models = backend.list_models()
        self.assertEqual([info.id for info in models], ["fake-model"])
        backend_config = create_backend("fake", {"models": [{"id": "m1", "name": "Model One", "context_limit": 4096}]})
        info = backend_config.list_models()[0]
        self.assertEqual((info.id, info.display_name, info.context_limit), ("m1", "Model One", 4096))
        self.assertEqual(backend_config.default_model(), "m1")


class _StubOpenCode:
    """Tiny HTTP server that speaks the OpenCode desktop and classic APIs."""

    def __init__(
        self,
        *,
        flavor: str = "desktop",
        require_auth: str | None = None,
        fail_mcp: bool = False,
        ask_question: bool = False,
        mcp_delay_polls: int = 0,
    ):
        self.flavor = flavor
        self.require_auth = require_auth
        self.fail_mcp = fail_mcp
        self.ask_question = ask_question
        self.mcp_delay_polls = mcp_delay_polls
        self.mcp_servers: set[str] = set()
        self.mcp_poll_count = 0
        self.requests: list[dict] = []
        self.prompt_seen = threading.Event()
        self.answer_seen = threading.Event()
        self.lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # noqa: D401 - silence test output
                return

            def _record(self, body=None):
                with stub.lock:
                    stub.requests.append(
                        {
                            "method": self.command,
                            "path": self.path,
                            "headers": {k.lower(): v for k, v in self.headers.items()},
                            "body": body,
                        }
                    )

            def _authorized(self) -> bool:
                if not stub.require_auth:
                    return True
                expected = "Basic " + base64.b64encode(stub.require_auth.encode("utf-8")).decode("ascii")
                return self.headers.get("Authorization") == expected

            def _send_json(self, code: int, payload) -> None:
                data = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _read_body(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                if not raw:
                    return None
                try:
                    return json.loads(raw.decode("utf-8"))
                except Exception:
                    return raw.decode("utf-8", "replace")

            def do_GET(self):
                path = urlparse(self.path).path
                self._record()
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                if path == "/api/info":
                    if stub.flavor == "desktop":
                        self._send_json(200, {"version": "stub-1", "urls": {"api": "/api"}})
                    else:
                        self._send_json(404, {"error": "not found"})
                    return
                if path == "/global/health":
                    if stub.flavor == "classic":
                        self._send_json(200, {"healthy": True})
                    else:
                        self._send_json(404, {"error": "not found"})
                    return
                if stub.flavor == "desktop":
                    if path == "/api/mcp":
                        query = parse_qs(urlparse(self.path).query)
                        with stub.lock:
                            stub.mcp_poll_count += 1
                            ready = stub.mcp_poll_count > stub.mcp_delay_polls
                            names = sorted(stub.mcp_servers)
                        self._send_json(
                            200,
                            {
                                "location": {
                                    "directory": query.get("location[directory]", [""])[0]
                                },
                                "data": [
                                    {
                                        "name": name,
                                        "status": {
                                            "status": "connected" if ready else "pending"
                                        },
                                    }
                                    for name in names
                                ],
                            },
                        )
                        return
                    if path == "/api/model":
                        self._send_json(
                            200,
                            {
                                "data": [
                                    {
                                        "id": "test-model",
                                        "name": "Test Model",
                                        "providerID": "opencode",
                                        "limit": {"context": 100000},
                                    }
                                ]
                            },
                        )
                        return
                    if path == "/api/session":
                        self._send_json(200, {"data": []})
                        return
                    if path == "/api/session/sess-1":
                        self._send_json(200, {"data": {"id": "sess-1", "time": {"idle": 1}}})
                        return
                    if path == "/api/event":
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        def write_events(items) -> None:
                            for event in items:
                                self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode("utf-8"))
                                self.wfile.flush()

                        try:
                            stub.prompt_seen.wait(timeout=5.0)
                            if stub.ask_question:
                                write_events([
                                    {
                                        "type": "form.created",
                                        "data": {
                                            "form": {
                                                "id": "frm_1",
                                                "sessionID": "sess-1",
                                                "title": "Questions",
                                                "metadata": {
                                                    "kind": "question",
                                                    "tool": {"messageID": "msg_1", "id": "call_1"},
                                                },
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
                                                    }
                                                ],
                                            }
                                        },
                                    }
                                ])
                                stub.answer_seen.wait(timeout=5.0)
                                write_events([
                                    {
                                        "type": "form.replied",
                                        "data": {
                                            "id": "frm_1",
                                            "sessionID": "sess-1",
                                            "answer": {"q0": "Blue"},
                                        },
                                    }
                                ])
                            events = [
                                {
                                    "type": "session.text.delta",
                                    "data": {"sessionID": "sess-1", "delta": "Hello "},
                                },
                                {
                                    "type": "session.text.delta",
                                    "data": {"sessionID": "sess-1", "delta": "world"},
                                },
                                {
                                    "type": "session.step.ended",
                                    "data": {
                                        "sessionID": "sess-1",
                                        "tokens": {
                                            "input": 10,
                                            "output": 5,
                                            "reasoning": 2,
                                            "cache": {"read": 3, "write": 0},
                                        },
                                    },
                                },
                                {
                                    "type": "session.execution.succeeded",
                                    "data": {"sessionID": "sess-1"},
                                },
                            ]
                            write_events(events)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        self.close_connection = True
                        return
                if stub.flavor == "classic" and path == "/session/sess-c":
                    self._send_json(200, {"id": "sess-c"})
                    return
                self._send_json(404, {"error": "not found"})

            def do_PUT(self):
                path = urlparse(self.path).path
                body = self._read_body()
                self._record(body)
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                if stub.flavor == "desktop" and path.startswith("/api/experimental/mcp/"):
                    if stub.fail_mcp:
                        self._send_json(500, {"error": "mcp failed"})
                        return
                    name = path[len("/api/experimental/mcp/") :]
                    with stub.lock:
                        stub.mcp_servers.add(name)
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self):
                path = urlparse(self.path).path
                body = self._read_body()
                self._record(body)
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                if stub.flavor == "desktop":
                    if path == "/api/session":
                        self._send_json(200, {"data": {"id": "sess-1"}})
                        return
                    if path == "/api/session/sess-1/model":
                        self._send_json(200, {})
                        return
                    if path == "/api/session/sess-1/prompt":
                        stub.prompt_seen.set()
                        self._send_json(200, {})
                        return
                    if path == "/api/session/sess-1/form/frm_1/reply":
                        stub.answer_seen.set()
                        self._send_json(200, {})
                        return
                    if path == "/api/session/sess-1/interrupt":
                        self._send_json(200, {})
                        return
                else:
                    if path == "/mcp":
                        if stub.fail_mcp:
                            self._send_json(500, {"error": "mcp failed"})
                        else:
                            self._send_json(200, {"status": "connected"})
                        return
                    if path == "/session":
                        self._send_json(200, {"id": "sess-c"})
                        return
                    if path == "/session/sess-c/message":
                        self._send_json(
                            200,
                            {
                                "info": {"tokens": {"input": 4, "output": 3, "reasoning": 1}},
                                "parts": [{"type": "text", "text": "Classic hello"}],
                            },
                        )
                        return
                    if path == "/session/sess-c/abort":
                        self._send_json(200, {})
                        return
                self._send_json(404, {"error": "not found"})

            def do_DELETE(self):
                self._record()
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                self._send_json(200, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.url = f"http://{host}:{port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)


class OpenCodeBackendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def test_desktop_flow_with_stub_server_and_basic_auth(self):
        stub = _StubOpenCode(flavor="desktop", require_auth="opencode:secret")
        self.addCleanup(stub.close)
        backend = create_backend(
            "opencode",
            {
                "base_url": stub.url,
                "auto_start": False,
                "username": "opencode",
                "password": "secret",
                "model": "opencode/test-model",
            },
        )
        self.assertIsNone(backend.validate())
        self.assertEqual(backend.default_model(), "opencode/test-model")
        self.assertFalse(backend.supports_cursor_import())

        backend.connect(self.cwd)
        models = backend.list_models()
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0].id, "opencode/test-model")
        self.assertEqual(models[0].display_name, "Test Model")
        self.assertEqual(models[0].context_limit, 100000)

        servers = {
            "agent-board": {
                "command": sys.executable,
                "args": [str(ROOT / "server.py")],
                "env": {"AGENT_BOARD_ROOM": "agent-board"},
            }
        }
        agent = backend.create(
            self.cwd, name="builder", model="opencode/test-model", mcp_servers=servers
        )
        self.assertEqual(agent.agent_id, "sess-1")
        self.assertEqual(agent.mcp_servers, servers)
        run = agent.send("hello", model="opencode/test-model")
        messages = list(run.messages())
        self.assertEqual(_assistant_texts(messages), "Hello world")
        self.assertEqual(run.text(), "Hello world")
        self.assertEqual(run.status, "finished")

        usage_events = [m for m in messages if m.type == "usage"]
        self.assertEqual(len(usage_events), 1)
        usage = usage_events[0].usage
        self.assertIsInstance(usage, Usage)
        self.assertEqual(usage.total_tokens, 17)
        self.assertEqual(usage.context_tokens, 18)
        self.assertEqual(usage.context_limit, 100000)
        self.assertEqual(messages[-1].type, "status")
        self.assertEqual(messages[-1].status, "finished")

        result = run.wait()
        self.assertEqual(result.status, "finished")
        self.assertEqual(result.total_tokens, 17)
        self.assertEqual(result.usage.total_tokens, 17)
        self.assertEqual(result.usage.context_tokens, 18)
        self.assertEqual(run.total_tokens, 17)

        resumed = backend.resume(
            self.cwd, "sess-1", model="opencode/test-model", mcp_servers=servers
        )
        self.assertEqual(resumed.agent_id, "sess-1")
        self.assertEqual(resumed.mcp_servers, servers)
        create_body = next(
            req["body"] for req in stub.requests if req["method"] == "POST" and req["path"] == "/api/session"
        )
        self.assertNotIn("mcp_servers", create_body)
        mcp_puts = [req for req in stub.requests if req["method"] == "PUT"]
        self.assertEqual(len(mcp_puts), 2)  # create + resume
        mcp_url = urlparse(mcp_puts[0]["path"])
        self.assertEqual(mcp_url.path, "/api/experimental/mcp/agent-board")
        self.assertEqual(
            parse_qs(mcp_url.query).get("location[directory]"),
            [os.path.abspath(self.cwd)],
        )
        self.assertEqual(
            mcp_puts[0]["body"],
            {
                "config": {
                    "type": "local",
                    "command": [sys.executable, str(ROOT / "server.py")],
                    "environment": {"AGENT_BOARD_ROOM": "agent-board"},
                    "codemode": False,
                }
            },
        )
        self.assertEqual(backend.cancel_runs(self.cwd, "sess-1"), 1)
        backend.delete(self.cwd, "sess-1")
        self.assertEqual(backend.list_chats(self.cwd), [])
        backend.close()

        paths = [(req["method"], req["path"]) for req in stub.requests]
        self.assertIn(("POST", "/api/session/sess-1/prompt"), paths)
        self.assertIn(("POST", "/api/session/sess-1/interrupt"), paths)
        self.assertIn(("DELETE", "/api/session/sess-1"), paths)
        expected_auth = "Basic " + base64.b64encode(b"opencode:secret").decode("ascii")
        for req in stub.requests:
            self.assertEqual(req["headers"].get("authorization"), expected_auth, req["path"])
        prompt_req = next(req for req in stub.requests if req["path"] == "/api/session/sess-1/prompt")
        self.assertEqual(prompt_req["body"], {"text": "hello"})

    def test_desktop_create_waits_for_mcp_connected(self):
        stub = _StubOpenCode(flavor="desktop", mcp_delay_polls=2)
        self.addCleanup(stub.close)
        backend = create_backend(
            "opencode",
            {"base_url": stub.url, "auto_start": False, "model": "opencode/test-model"},
        )
        backend.connect(self.cwd)
        servers = {"agent-board": {"command": "cmd", "args": ["srv.py"]}}
        agent = backend.create(
            self.cwd, model="opencode/test-model", mcp_servers=servers
        )
        self.assertEqual(agent.agent_id, "sess-1")
        mcp_gets = [
            req
            for req in stub.requests
            if req["method"] == "GET" and urlparse(req["path"]).path == "/api/mcp"
        ]
        self.assertGreaterEqual(len(mcp_gets), 3)
        create_index = next(
            i
            for i, req in enumerate(stub.requests)
            if req["method"] == "POST" and urlparse(req["path"]).path == "/api/session"
        )
        last_poll_index = max(
            i
            for i, req in enumerate(stub.requests)
            if req["method"] == "GET" and urlparse(req["path"]).path == "/api/mcp"
        )
        self.assertLess(last_poll_index, create_index)
        backend.close()

    def test_desktop_question_form_answer_round_trip(self):
        stub = _StubOpenCode(flavor="desktop", ask_question=True)
        self.addCleanup(stub.close)
        backend = create_backend(
            "opencode",
            {"base_url": stub.url, "auto_start": False, "model": "opencode/test-model"},
        )
        backend.connect(self.cwd)
        agent = backend.create(self.cwd, model="opencode/test-model")
        run = agent.send("ask me", model="opencode/test-model")
        messages = []
        thread = threading.Thread(
            target=lambda: messages.extend(list(run.messages())), daemon=True
        )
        thread.start()
        deadline = time.time() + 5
        while time.time() < deadline and run.pending_question is None:
            time.sleep(0.02)
        pending = run.pending_question
        self.assertIsNotNone(pending, "form.created did not set pending_question")
        self.assertEqual((pending["id"], pending["title"]), ("frm_1", "Questions"))
        field = pending["fields"][0]
        self.assertEqual(
            (field["key"], field["type"], field["title"], field["description"]),
            ("q0", "string", "Color", "Which color do you like?"),
        )
        self.assertEqual(
            [(o["value"], o["label"]) for o in field["options"]],
            [("Red", "Red"), ("Blue", "Blue")],
        )
        self.assertTrue(field["custom"])
        with self.assertRaises(RuntimeError):
            run.answer_question("frm_missing", {"q0": "Blue"})
        self.assertIsNotNone(run.pending_question)
        reply = run.answer_question("frm_1", {"q0": "Blue"})
        self.assertEqual(reply, {"q0": "Blue"})
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertIn("Hello world", _assistant_texts(messages))
        self.assertEqual(run.status, "finished")
        self.assertIsNone(run.pending_question)
        reply_req = next(
            req
            for req in stub.requests
            if urlparse(req["path"]).path == "/api/session/sess-1/form/frm_1/reply"
        )
        self.assertEqual(reply_req["body"], {"answer": {"q0": "Blue"}})
        backend.close()

    def test_classic_flow_with_stub_server_reports_usage(self):
        stub = _StubOpenCode(flavor="classic")
        self.addCleanup(stub.close)
        backend = create_backend(
            "opencode",
            {"base_url": stub.url, "auto_start": False, "model": "opencode/test-model"},
        )
        backend.connect(self.cwd)
        agent = backend.create(self.cwd, model="opencode/test-model")
        self.assertEqual(agent.agent_id, "sess-c")
        run = agent.send("classic prompt", model="opencode/test-model")
        messages = list(run.messages())
        self.assertEqual(_assistant_texts(messages), "Classic hello")
        self.assertEqual(run.text(), "Classic hello")
        self.assertEqual(run.status, "finished")
        usage_events = [m for m in messages if m.type == "usage"]
        self.assertEqual(len(usage_events), 1)
        self.assertEqual(usage_events[0].usage.total_tokens, 8)
        self.assertEqual(usage_events[0].usage.input_tokens, 4)
        self.assertEqual(usage_events[0].usage.output_tokens, 3)
        self.assertEqual(usage_events[0].usage.context_tokens, 7)
        self.assertEqual(messages[-1].type, "status")
        self.assertEqual(messages[-1].status, "finished")
        result = run.wait()
        self.assertEqual(result.status, "finished")
        self.assertEqual(result.total_tokens, 8)
        mcp_posts = [
            req
            for req in stub.requests
            if req["method"] == "POST" and urlparse(req["path"]).path == "/mcp"
        ]
        self.assertEqual(mcp_posts, [])
        backend.close()

    def test_classic_mcp_servers_applied_via_runtime_api(self):
        stub = _StubOpenCode(flavor="classic")
        self.addCleanup(stub.close)
        backend = create_backend(
            "opencode",
            {"base_url": stub.url, "auto_start": False, "model": "opencode/test-model"},
        )
        backend.connect(self.cwd)
        servers = {
            "agent-board": {
                "command": sys.executable,
                "args": [str(ROOT / "server.py")],
                "env": {"AGENT_BOARD_HANDLE": "builder", "AGENT_BOARD_ROOM": "agent-board"},
            },
            "extra": {"command": "helper", "args": ["--x"], "cwd": "/ignored"},
        }
        agent = backend.create(self.cwd, model="opencode/test-model", mcp_servers=servers)
        self.assertEqual(agent.agent_id, "sess-c")
        self.assertEqual(agent.mcp_servers, servers)
        resumed = backend.resume(
            self.cwd, "sess-c", model="opencode/test-model", mcp_servers=servers
        )
        self.assertEqual(resumed.agent_id, "sess-c")

        posts = [
            req
            for req in stub.requests
            if req["method"] == "POST" and urlparse(req["path"]).path == "/mcp"
        ]
        self.assertEqual(len(posts), 4)  # two servers, create + resume
        first, second = posts[0], posts[1]
        self.assertEqual(
            first["body"],
            {
                "name": "agent-board",
                "config": {
                    "type": "local",
                    "command": [sys.executable, str(ROOT / "server.py")],
                    "environment": {
                        "AGENT_BOARD_HANDLE": "builder",
                        "AGENT_BOARD_ROOM": "agent-board",
                    },
                    "enabled": True,
                },
            },
        )
        parsed = urlparse(first["path"])
        self.assertEqual(
            parse_qs(parsed.query).get("directory"), [os.path.abspath(self.cwd)]
        )
        self.assertEqual(
            first["headers"].get("x-opencode-directory"), os.path.abspath(self.cwd)
        )
        self.assertEqual(
            second["body"],
            {
                "name": "extra",
                "config": {"type": "local", "command": ["helper", "--x"], "enabled": True},
            },
        )
        backend.close()

    def test_opencode_mcp_registration_failure_and_bad_config(self):
        stub = _StubOpenCode(flavor="desktop", fail_mcp=True)
        self.addCleanup(stub.close)
        backend = create_backend(
            "opencode",
            {"base_url": stub.url, "auto_start": False, "model": "opencode/test-model"},
        )
        backend.connect(self.cwd)
        servers = {"agent-board": {"command": "cmd", "args": ["srv.py"]}}
        with self.assertRaises(RuntimeError) as ctx:
            backend.create(self.cwd, model="opencode/test-model", mcp_servers=servers)
        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertFalse(
            any(
                req["method"] == "POST" and urlparse(req["path"]).path == "/api/session"
                for req in stub.requests
            )
        )
        with self.assertRaises(ValueError) as ctx2:
            backend.create(
                self.cwd,
                model="opencode/test-model",
                mcp_servers={"agent-board": {"args": ["missing-command.py"]}},
            )
        self.assertIn("needs a command", str(ctx2.exception))
        backend.close()


def _make_fake_cursor_sdk():
    """Minimal cursor_sdk stand-in; no network and no real SDK import."""
    mod = types.ModuleType("cursor_sdk")

    class StdioMcpServerConfig:
        def __init__(self, command, args=None, env=None, cwd=None):
            self.command = command
            self.args = args
            self.env = env
            self.cwd = cwd

    class LocalAgentOptions:
        def __init__(self, cwd=None, setting_sources=None):
            self.cwd = cwd
            self.setting_sources = setting_sources

    class AgentOptions:
        reject_mcp_servers = False

        def __init__(self, **kwargs):
            if AgentOptions.reject_mcp_servers and "mcp_servers" in kwargs:
                raise TypeError("AgentOptions got an unexpected keyword argument 'mcp_servers'")
            self.kwargs = dict(kwargs)
            for key, value in kwargs.items():
                setattr(self, key, value)

    class SendOptions:
        def __init__(self, **kwargs):
            self.kwargs = dict(kwargs)
            for key, value in kwargs.items():
                setattr(self, key, value)

    class TokenUsage:
        def __init__(
            self,
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
            total_tokens=0,
            reasoning_tokens=None,
        ):
            self.input_tokens = input_tokens
            self.output_tokens = output_tokens
            self.cache_read_tokens = cache_read_tokens
            self.cache_write_tokens = cache_write_tokens
            self.total_tokens = total_tokens
            self.reasoning_tokens = reasoning_tokens

    class UsageMessage:
        def __init__(self, usage):
            self.type = "usage"
            self.usage = usage

    class StatusMessage:
        def __init__(self, status, message=None, error=None):
            self.type = "status"
            self.status = status
            self.message = message
            self.error = error

    class FakeRunResult:
        def __init__(self, status="finished", usage=None, result="", error_message=None):
            self.status = status
            self.usage = usage
            self.result = result
            self.error_message = error_message

    class FakeRun:
        def __init__(self, messages=None, result=None, text_value=""):
            self._messages = list(messages or [])
            self._result = result or FakeRunResult()
            self._text = text_value
            self.cancelled = False
            self.id = "cursor-run"

        @property
        def status(self):
            return self._result.status

        def messages(self):
            return iter(self._messages)

        def wait(self):
            return self._result

        def cancel(self):
            self.cancelled = True

        def text(self):
            return self._text

    class FakeAgent:
        created = []
        resumed = []
        deleted = []
        run_queue = []
        next_id = 0
        last_agent = None

        def __init__(self, agent_id, options=None):
            self.agent_id = agent_id
            self.options = options
            self.sent = []
            self.closed = False

        @classmethod
        def create(cls, options=None):
            cls.created.append(options)
            cls.next_id += 1
            agent = cls(f"cursor-agent-{cls.next_id}", options)
            cls.last_agent = agent
            return agent

        @classmethod
        def resume(cls, agent_id, options=None):
            cls.resumed.append((agent_id, options))
            agent = cls(agent_id, options)
            cls.last_agent = agent
            return agent

        def send(self, prompt, options=None):
            self.sent.append({"prompt": prompt, "options": options})
            if FakeAgent.run_queue:
                return FakeAgent.run_queue.pop(0)
            return FakeRun(
                [UsageMessage(TokenUsage(total_tokens=7)), StatusMessage("finished")],
                FakeRunResult("finished", TokenUsage(total_tokens=7)),
                "ok",
            )

        def list_messages(self):
            return []

        def close(self):
            self.closed = True

        @classmethod
        def delete(cls, agent_id, options=None):
            cls.deleted.append((agent_id, options))

        @classmethod
        def get(cls, agent_id, **kwargs):
            return types.SimpleNamespace(status="finished")

        @classmethod
        def list_runs(cls, agent_id, options=None):
            return []

        @classmethod
        def list(cls, options=None):
            cls.listed = getattr(cls, "listed", []) + [options]
            return []

    class Models:
        @classmethod
        def list(cls, api_key=None):
            return [types.SimpleNamespace(id="composer-2", display_name="Composer 2")]

    class Cursor:
        models = Models
        calls = []

        @classmethod
        def me(cls, api_key=None):
            cls.calls.append(api_key)
            return {"ok": True}

    closes = []

    def close_default_client():
        closes.append(True)

    mod.StdioMcpServerConfig = StdioMcpServerConfig
    mod.LocalAgentOptions = LocalAgentOptions
    mod.AgentOptions = AgentOptions
    mod.SendOptions = SendOptions
    mod.TokenUsage = TokenUsage
    mod.UsageMessage = UsageMessage
    mod.StatusMessage = StatusMessage
    mod.FakeRun = FakeRun
    mod.RunResult = FakeRunResult
    mod.Agent = FakeAgent
    mod.Cursor = Cursor
    mod.close_default_client = close_default_client
    mod.closes = closes
    return mod


class CursorBackendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def _install_fake_sdk(self):
        mod = _make_fake_cursor_sdk()
        patcher = mock.patch.dict(sys.modules, {"cursor_sdk": mod})
        patcher.start()
        self.addCleanup(patcher.stop)
        return mod

    def test_cursor_registers_and_missing_sdk_validate(self):
        self.assertIn("cursor", available_backends())
        with mock.patch.dict(sys.modules, {"cursor_sdk": None}):
            backend = create_backend("cursor", {"api_key": "key"})
            self.assertEqual(
                backend.validate(), "pip install cursor-sdk to use the Cursor provider"
            )
            backend.close()

    def test_validate_with_fake_sdk(self):
        mod = self._install_fake_sdk()
        with mock.patch.dict(os.environ, {"CURSOR_API_KEY": ""}):
            backend = create_backend("cursor", {"model": "auto"})
            self.assertIn("API key", backend.validate())
        backend.configure({"api_key": "test-key"})
        self.assertIsNone(backend.validate())
        self.assertEqual(mod.Cursor.calls, ["test-key"])
        # Validation shares the process-wide client; only close() releases it.
        self.assertEqual(mod.closes, [])
        backend.close()
        self.assertEqual(len(mod.closes), 1)

    def test_validate_and_close_keep_shared_client_for_other_backend(self):
        mod = self._install_fake_sdk()
        first = create_backend(
            "cursor", {"api_key": "first-key", "model": "composer-2"}
        )
        second = create_backend(
            "cursor", {"api_key": "second-key", "model": "composer-2"}
        )
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        first.connect(self.cwd)
        first.create(self.cwd, model="composer-2")
        self.assertEqual(mod.closes, [])

        # Validating a second Cursor backend must not drop the shared client.
        self.assertIsNone(second.validate())
        self.assertEqual(mod.closes, [])

        second.connect(self.cwd)
        second.create(self.cwd, model="composer-2")
        # Closing one of two live backends must leave the shared client open.
        second.close()
        self.assertEqual(mod.closes, [])

        # Closing the last live backend shuts the shared client down once.
        first.close()
        self.assertEqual(len(mod.closes), 1)
        second.close()
        self.assertEqual(len(mod.closes), 1)

    def test_workspace_recycle_keeps_client_while_another_backend_is_live(self):
        mod = self._install_fake_sdk()
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        first = create_backend(
            "cursor", {"api_key": "shared-key", "model": "composer-2"}
        )
        second = create_backend(
            "cursor", {"api_key": "shared-key", "model": "composer-2"}
        )
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        first.connect(self.cwd)
        first.create(self.cwd, model="composer-2")
        second.connect(self.cwd)
        second.create(self.cwd, model="composer-2")
        self.assertEqual(mod.closes, [])

        # Recycling for another workspace must not cut off the live peer.
        first.connect(other.name)
        first.set_cwd(other.name)
        self.assertEqual(mod.closes, [])

        # Once the peer is gone, workspace recycling still resets the client.
        second.close()
        self.assertEqual(mod.closes, [])
        first.set_cwd(other.name)
        self.assertEqual(len(mod.closes), 1)
        first.close()
        self.assertEqual(len(mod.closes), 2)

    def test_validate_rejects_bad_key_and_lists_models(self):
        mod = self._install_fake_sdk()

        def deny(cls, api_key=None):
            raise RuntimeError("invalid user api key")

        mod.Cursor.me = classmethod(deny)
        bad = create_backend("cursor", {"api_key": "bad"})
        message = bad.validate()
        self.assertIn("rejected", (message or "").lower())
        self.assertIn("providers.toml", message or "")

        good = create_backend("cursor", {"api_key": "good"})
        models = good.list_models()
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0].id, "composer-2")
        self.assertEqual(models[0].display_name, "Composer 2")
        self.assertEqual(models[0].context_limit, 200000)
        bad.close()
        good.close()

    def test_create_resume_mcp_servers_and_usage_contract(self):
        mod = self._install_fake_sdk()
        backend = create_backend(
            "cursor",
            {
                "api_key": "test-key",
                "model": "composer-2",
                "context_windows": {"composer-2": 123456},
            },
        )
        self.assertEqual(backend.default_model(), "composer-2")
        self.assertEqual(backend.context_limit("composer-2"), 123456)
        before = os.getcwd()
        backend.connect(self.cwd)
        self.assertEqual(os.getcwd(), before)

        servers = {
            "agent-board": {
                "command": sys.executable,
                "args": [str(ROOT / "server.py")],
                "env": {
                    "AGENT_BOARD_ROOM": "agent-board",
                    "AGENT_BOARD_AUTHOR": "builder-1",
                },
            }
        }
        agent = backend.create(
            self.cwd, name="builder", model="composer-2", mcp_servers=servers
        )
        options = mod.Agent.created[-1]
        self.assertEqual(options.model, "composer-2")
        self.assertEqual(options.name, "builder")
        self.assertEqual(options.api_key, "test-key")
        self.assertEqual(options.local.cwd, os.path.abspath(self.cwd))
        cfg = options.mcp_servers["agent-board"]
        self.assertIsInstance(cfg, mod.StdioMcpServerConfig)
        self.assertEqual(cfg.command, sys.executable)
        self.assertEqual(cfg.args, [str(ROOT / "server.py")])
        self.assertEqual(
            cfg.env,
            {"AGENT_BOARD_ROOM": "agent-board", "AGENT_BOARD_AUTHOR": "builder-1"},
        )
        self.assertEqual(agent.agent_id, "cursor-agent-1")

        first = mod.TokenUsage(
            input_tokens=6, output_tokens=4, cache_read_tokens=0, cache_write_tokens=0, total_tokens=10
        )
        second = mod.TokenUsage(
            input_tokens=3,
            output_tokens=2,
            cache_read_tokens=0,
            cache_write_tokens=0,
            total_tokens=5,
            reasoning_tokens=1,
        )
        result_usage = mod.TokenUsage(
            input_tokens=9, output_tokens=6, cache_read_tokens=0, cache_write_tokens=0, total_tokens=15
        )
        mod.Agent.run_queue.append(
            mod.FakeRun(
                [mod.UsageMessage(first), mod.UsageMessage(second), mod.StatusMessage("finished")],
                mod.RunResult("finished", usage=result_usage),
                text_value="done",
            )
        )
        run = agent.send("hi", model="composer-2")
        events = list(run.messages())
        usage_events = [event for event in events if event.type == "usage"]
        self.assertEqual(len(usage_events), 2)
        self.assertIsInstance(usage_events[0], StreamMessage)
        self.assertIsInstance(usage_events[0].usage, Usage)
        self.assertEqual(usage_events[0].usage.total_tokens, 10)
        self.assertEqual(usage_events[1].usage.total_tokens, 15)
        self.assertEqual(usage_events[1].usage.context_tokens, 5)
        self.assertEqual(usage_events[1].usage.context_limit, 123456)
        self.assertEqual(events[-1].type, "status")
        self.assertEqual(events[-1].status, "finished")
        self.assertEqual(run.status, "finished")
        self.assertEqual(run.total_tokens, 15)
        self.assertEqual(run.text(), "done")
        result = run.wait()
        self.assertEqual(result.status, "finished")
        self.assertEqual(result.total_tokens, 15)
        self.assertEqual(result.usage.total_tokens, 15)
        self.assertEqual(result.usage.context_limit, 123456)
        sent_options = mod.Agent.last_agent.sent[-1]["options"]
        self.assertEqual(sent_options.model, "composer-2")
        self.assertEqual(sent_options.local, {"force": True})

        resumed = backend.resume(
            self.cwd,
            "cursor-agent-1",
            model="composer-2",
            mcp_servers=[
                {
                    "name": "agent-board",
                    "command": "python3",
                    "args": ["x.py"],
                    "env": {"A": "B"},
                }
            ],
        )
        self.assertEqual(resumed.agent_id, "cursor-agent-1")
        resumed_options = mod.Agent.resumed[-1][1]
        resumed_cfg = resumed_options.mcp_servers["agent-board"]
        self.assertEqual(resumed_cfg.command, "python3")
        self.assertEqual(resumed_cfg.args, ["x.py"])
        self.assertEqual(resumed_cfg.env, {"A": "B"})

        backend.create(self.cwd, model="auto", mcp_servers={"command": "cmd", "args": ["a"]})
        self.assertEqual(mod.Agent.created[-1].model, "default")
        single_cfg = mod.Agent.created[-1].mcp_servers["agent-board"]
        self.assertEqual(single_cfg.command, "cmd")
        self.assertEqual(single_cfg.args, ["a"])

        agent2 = backend.create(self.cwd, model="composer-2")
        mod.Agent.run_queue.append(
            mod.FakeRun(
                [],
                mod.RunResult("finished", usage=mod.TokenUsage(total_tokens=21)),
                text_value="",
            )
        )
        run2 = agent2.send("direct wait")
        result2 = run2.wait()
        self.assertEqual(result2.status, "finished")
        self.assertEqual(result2.total_tokens, 21)
        self.assertEqual(run2.total_tokens, 21)
        self.assertFalse(hasattr(mod.Agent.created[-1], "mcp_servers"))  # no servers given
        backend.close()

    def test_credentials_argument_used_at_create_resume(self):
        mod = self._install_fake_sdk()
        with mock.patch.dict(os.environ, {"CURSOR_API_KEY": ""}):
            backend = create_backend("cursor", {"model": "composer-2"})
            self.assertIn("API key", backend.validate() or "")
            self.assertIsNone(backend.validate(credentials={"api_key": "validate-key"}))
            self.assertEqual(mod.Cursor.calls[-1], "validate-key")
            backend.connect(self.cwd)
            backend.create(
                self.cwd,
                model="composer-2",
                credentials={"api_key": "create-key"},
            )
            self.assertEqual(mod.Agent.created[-1].api_key, "create-key")
            self.assertEqual(backend.api_key, "")
            backend.resume(
                self.cwd,
                "cursor-agent-1",
                model="composer-2",
                credentials={"api_key": "resume-key"},
            )
            self.assertEqual(mod.Agent.resumed[-1][1].api_key, "resume-key")
            backend.configure({"credentials": {"api_key": "nested-key"}})
            backend.create(self.cwd, model="composer-2")
            self.assertEqual(mod.Agent.created[-1].api_key, "nested-key")
            backend.close()

    def test_cursor_mcp_servers_typeerror_is_clear(self):
        mod = self._install_fake_sdk()
        mod.AgentOptions.reject_mcp_servers = True
        backend = create_backend("cursor", {"api_key": "test-key", "model": "composer-2"})
        backend.connect(self.cwd)
        servers = {
            "agent-board": {
                "command": sys.executable,
                "args": [str(ROOT / "server.py")],
                "env": {"AGENT_BOARD_HANDLE": "builder"},
            }
        }
        with self.assertRaises(RuntimeError) as ctx:
            backend.create(self.cwd, model="composer-2", mcp_servers=servers)
        self.assertEqual(
            str(ctx.exception),
            "this cursor-sdk version does not support mcp_servers; upgrade cursor-sdk",
        )
        self.assertEqual(mod.Agent.created, [])
        with self.assertRaises(RuntimeError) as ctx_resume:
            backend.resume(self.cwd, "cursor-agent-1", model="composer-2", mcp_servers=servers)
        self.assertIn("does not support mcp_servers", str(ctx_resume.exception))
        self.assertEqual(mod.Agent.resumed, [])

        # A TypeError without mcp_servers is not masked.
        original = mod.AgentOptions

        class BrokenOptions:
            def __init__(self, **kwargs):
                raise TypeError("unexpected keyword argument 'model'")

        mod.AgentOptions = BrokenOptions
        with self.assertRaises(TypeError):
            backend.create(self.cwd, model="composer-2")
        mod.AgentOptions = original
        backend.close()



def _make_fake_claude_sdk():
    """Minimal claude_agent_sdk stand-in; no network and no real SDK import."""
    mod = types.ModuleType("claude_agent_sdk")

    class ClaudeAgentOptions:
        def __init__(self, **kwargs):
            self.kwargs = dict(kwargs)
            for key, value in kwargs.items():
                setattr(self, key, value)

    class TextBlock:
        def __init__(self, text=""):
            self.text = text

    class ThinkingBlock:
        def __init__(self, thinking="", signature=""):
            self.thinking = thinking
            self.signature = signature

    class ToolUseBlock:
        def __init__(self, id="", name="", input=None):
            self.id = id
            self.name = name
            self.input = dict(input or {})

    class ToolResultBlock:
        def __init__(self, tool_use_id="", content=None, is_error=None):
            self.tool_use_id = tool_use_id
            self.content = content
            self.is_error = is_error

    class AssistantMessage:
        def __init__(self, content=None, model="claude-sonnet-5", error=None):
            self.content = list(content or [])
            self.model = model
            self.error = error

    class UserMessage:
        def __init__(self, content=None):
            self.content = content

    class SystemMessage:
        def __init__(self, subtype="init", data=None):
            self.subtype = subtype
            self.data = dict(data or {})

    class ResultMessage:
        def __init__(
            self,
            subtype="success",
            is_error=False,
            session_id="",
            usage=None,
            result=None,
            errors=None,
            total_cost_usd=None,
            num_turns=1,
        ):
            self.subtype = subtype
            self.is_error = is_error
            self.session_id = session_id
            self.usage = usage
            self.result = result
            self.errors = errors
            self.total_cost_usd = total_cost_usd
            self.num_turns = num_turns

    class ClaudeSDKClient:
        scripts = []
        created = []
        slow = False

        def __init__(self, options=None):
            self.options = options
            self.connected = False
            self.queries = []
            self.interrupted = False
            self.disconnected = False
            ClaudeSDKClient.created.append(self)

        async def connect(self):
            self.connected = True

        async def query(self, prompt):
            self.queries.append(prompt)

        async def interrupt(self):
            self.interrupted = True

        async def disconnect(self):
            self.disconnected = True

        async def receive_response(self):
            if ClaudeSDKClient.slow:
                yield AssistantMessage([TextBlock("working")])
                while not self.interrupted:
                    await asyncio.sleep(0.01)
                return
            script = ClaudeSDKClient.scripts.pop(0) if ClaudeSDKClient.scripts else []
            if isinstance(script, BaseException):
                raise script
            for item in script:
                yield item

    listed = []
    deleted = []
    sessions = []

    def list_sessions(directory=None):
        listed.append(directory)
        return list(sessions)

    def delete_session(session_id, directory=None):
        deleted.append((session_id, directory))

    mod.ClaudeAgentOptions = ClaudeAgentOptions
    mod.TextBlock = TextBlock
    mod.ThinkingBlock = ThinkingBlock
    mod.ToolUseBlock = ToolUseBlock
    mod.ToolResultBlock = ToolResultBlock
    mod.AssistantMessage = AssistantMessage
    mod.UserMessage = UserMessage
    mod.SystemMessage = SystemMessage
    mod.ResultMessage = ResultMessage
    mod.ClaudeSDKClient = ClaudeSDKClient
    mod.list_sessions = list_sessions
    mod.delete_session = delete_session
    mod.sessions = sessions
    mod.listed_sessions = listed
    mod.deleted_sessions = deleted
    return mod


class ClaudeBackendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def _install_fake_sdk(self):
        mod = _make_fake_claude_sdk()
        patcher = mock.patch.dict(sys.modules, {"claude_agent_sdk": mod})
        patcher.start()
        self.addCleanup(patcher.stop)
        return mod

    def test_claude_registers_install_helpers_and_missing_sdk_validate(self):
        self.assertIn("claude", available_backends())
        self.assertTrue(
            claude_backend.install_command().endswith("-m pip install claude-agent-sdk")
        )
        plan = claude_backend.install_plan()
        self.assertEqual(plan["kind"], "pip")
        self.assertEqual(plan["argv"][1:4], ["-m", "pip", "install"])
        with mock.patch.dict(sys.modules, {"claude_agent_sdk": None}):
            self.assertFalse(claude_backend.detect()["installed"])
            backend = create_backend("claude", {"api_key": "key"})
            self.assertEqual(
                backend.validate(),
                "pip install claude-agent-sdk to use the Claude provider",
            )
            with mock.patch.object(claude_backend, "_INSTALL_JOB", None):
                status = claude_backend.install_status()
                self.assertFalse(status["running"])
                self.assertIs(status["installed"], False)
        self._install_fake_sdk()
        self.assertTrue(claude_backend.detect()["installed"])
        with mock.patch.object(claude_backend, "_INSTALL_JOB", None):
            self.assertIs(
                claude_backend.install_status()["installed"],
                True,
            )

    def test_validate_models_and_api_key_http(self):
        self._install_fake_sdk()
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append((self.path, self.headers.get("x-api-key")))
                if self.path.startswith("/v1/models") and self.headers.get("x-api-key") == "good-key":
                    self.send_response(200)
                    body = json.dumps(
                        {
                            "data": [
                                {"id": "claude-sonnet-5", "display_name": "Claude Sonnet 5"},
                                {"id": "claude-opus-5", "display_name": "Claude Opus 5"},
                            ]
                        }
                    ).encode()
                else:
                    self.send_response(401)
                    body = json.dumps(
                        {
                            "type": "error",
                            "error": {"type": "authentication_error", "message": "invalid x-api-key"},
                        }
                    ).encode()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with mock.patch.object(claude_backend, "API_BASE", base), mock.patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": ""}
        ), mock.patch.object(claude_backend, "subscription_login_ready", return_value=False):
            backend = create_backend("claude", {"model": "claude-sonnet-5"})
            self.assertIn("auth login", backend.validate() or "")
            bad = create_backend("claude", {"api_key": "bad-key"})
            message = bad.validate()
            self.assertIn("rejected", (message or "").lower())
            self.assertIn("Provider manager", message or "")
            good = create_backend("claude", {"api_key": "good-key"})
            self.assertIsNone(good.validate())
            self.assertEqual(good.api_key, "good-key")
            models = good.list_models()
            self.assertEqual([m.id for m in models], ["claude-sonnet-5", "claude-opus-5"])
            self.assertEqual(models[0].display_name, "Claude Sonnet 5")
            self.assertEqual(models[0].context_limit, 200000)
            self.assertTrue(any(path.startswith("/v1/models?limit=1") for path, _ in calls))
            self.assertTrue(all(key in {"good-key", "bad-key"} for _, key in calls))
        with mock.patch.object(claude_backend, "API_BASE", "http://127.0.0.1:1"):
            down = create_backend("claude", {"api_key": "good-key"})
            message = down.validate()
            self.assertIn("could not verify Claude API key", message or "")
            self.assertEqual(down.list_models(), [])

    def test_subscription_login_skips_api_key_and_uses_default_models(self):
        self._install_fake_sdk()
        with mock.patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": "", "CLAUDE_CODE_OAUTH_TOKEN": ""}
        ), mock.patch.object(claude_backend, "subscription_login_ready", return_value=True):
            backend = create_backend("claude", {"model": "claude-sonnet-5"})
            self.assertIsNone(backend.validate())
            self.assertEqual(
                [m.id for m in backend.list_models()],
                list(claude_backend.DEFAULT_MODELS),
            )
            backend.connect(self.cwd)
            agent = backend.create(self.cwd, model="claude-sonnet-5")
            agent.send("hi").wait()
            options = sys.modules["claude_agent_sdk"].ClaudeSDKClient.created[-1].options
            self.assertEqual(options.env.get("ANTHROPIC_API_KEY"), "")
            self.assertNotIn("sk-ant", json.dumps(options.env))

    def test_subscription_login_ready_reads_auth_status_without_tokens(self):
        with mock.patch.dict(
            os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "", "ANTHROPIC_API_KEY": " leftover "}
        ), mock.patch.object(
            claude_backend, "bundled_claude_cli", return_value="/fake/claude"
        ), mock.patch.object(
            claude_backend.subprocess,
            "run",
            return_value=types.SimpleNamespace(
                stdout='{"loggedIn": true, "authMethod": "claude.ai"}',
                returncode=0,
            ),
        ) as run:
            claude_backend._AUTH_CACHE["at"] = 0
            self.assertTrue(claude_backend.subscription_login_ready(refresh=True))
            env = run.call_args.kwargs["env"]
            self.assertNotIn("ANTHROPIC_API_KEY", env)
            self.assertEqual(run.call_args.args[0], ["/fake/claude", "auth", "status"])
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "oauth-token"}):
            claude_backend._AUTH_CACHE["at"] = 0
            self.assertTrue(claude_backend.subscription_login_ready(refresh=True))

    def test_plan_mode_ignores_console_key_and_api_mode_requires_one(self):
        self._install_fake_sdk()
        with mock.patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": "", "CLAUDE_CODE_OAUTH_TOKEN": ""}
        ), mock.patch.object(claude_backend, "subscription_login_ready", return_value=True):
            plan = create_backend(
                "claude",
                {"api_key": "sk-ant-saved", "auth_mode": "plan", "model": "claude-sonnet-5"},
            )
            self.assertIsNone(plan.validate())
            plan.connect(self.cwd)
            agent = plan.create(self.cwd, model="claude-sonnet-5")
            agent.send("hi").wait()
            options = sys.modules["claude_agent_sdk"].ClaudeSDKClient.created[-1].options
            self.assertEqual(options.env.get("ANTHROPIC_API_KEY"), "")
            self.assertEqual(
                [m.id for m in plan.list_models()],
                list(claude_backend.DEFAULT_MODELS),
            )
        self._install_fake_sdk()
        with mock.patch.object(claude_backend, "subscription_login_ready", return_value=True):
            api = create_backend("claude", {"auth_mode": "api"})
            self.assertIn("Console API key", api.validate() or "")

    def test_create_resume_mcp_servers_session_and_usage(self):
        mod = self._install_fake_sdk()
        backend = create_backend(
            "claude",
            {
                "api_key": "test-key",
                "model": "claude-sonnet-5",
                "context_windows": {"claude-sonnet-5": 123456},
            },
        )
        self.assertEqual(backend.default_model(), "claude-sonnet-5")
        self.assertEqual(backend.context_limit("claude-sonnet-5"), 123456)
        before = os.getcwd()
        backend.connect(self.cwd)
        self.assertEqual(os.getcwd(), before)

        servers = {
            "agent-board": {
                "command": sys.executable,
                "args": [str(ROOT / "server.py")],
                "env": {
                    "AGENT_BOARD_ROOM": "agent-board",
                    "AGENT_BOARD_HANDLE": "builder",
                },
            }
        }
        agent = backend.create(
            self.cwd, name="builder", model="claude-sonnet-5", mcp_servers=servers
        )
        self.assertRegex(
            agent.agent_id,
            r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        )
        mod.ClaudeSDKClient.scripts.append(
            [
                mod.SystemMessage("init", {"session_id": agent.agent_id}),
                mod.AssistantMessage(
                    [
                        mod.ThinkingBlock("plan"),
                        mod.ToolUseBlock("call-1", "Bash", {"command": "ls"}),
                        mod.TextBlock("checking files"),
                    ]
                ),
                mod.UserMessage([mod.ToolResultBlock("call-1", "a\nb", False)]),
                mod.AssistantMessage([mod.TextBlock("all done")]),
                mod.ResultMessage(
                    "success",
                    False,
                    agent.agent_id,
                    {
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "cache_read_input_tokens": 100,
                    },
                    result="all done",
                ),
            ]
        )
        run = agent.send("hi", model="claude-sonnet-5")
        deadline = time.time() + 3
        while time.time() < deadline and not mod.ClaudeSDKClient.created:
            time.sleep(0.01)
        self.assertTrue(mod.ClaudeSDKClient.created)
        options = mod.ClaudeSDKClient.created[-1].options
        self.assertEqual(options.model, "claude-sonnet-5")
        self.assertEqual(options.cwd, os.path.abspath(self.cwd))
        self.assertEqual(options.env["ANTHROPIC_API_KEY"], "test-key")
        self.assertEqual(options.permission_mode, "bypassPermissions")
        self.assertEqual(options.setting_sources, ["project"])
        self.assertEqual(json.loads(options.settings), {"disableAllHooks": True})
        self.assertEqual(options.session_id, agent.agent_id)
        self.assertFalse(hasattr(options, "resume"))
        cfg = options.mcp_servers["agent-board"]
        self.assertEqual(cfg["type"], "stdio")
        self.assertEqual(cfg["command"], sys.executable)
        self.assertEqual(cfg["args"], [str(ROOT / "server.py")])
        self.assertEqual(
            cfg["env"],
            {"AGENT_BOARD_ROOM": "agent-board", "AGENT_BOARD_HANDLE": "builder"},
        )

        events = list(run.messages())
        kinds = [event.type for event in events]
        self.assertEqual(
            kinds,
            ["thinking", "tool_call", "assistant", "tool_call", "assistant", "usage", "status"],
        )
        self.assertEqual(events[0].text, "plan")
        self.assertEqual(events[1].name, "Bash")
        self.assertEqual(events[1].call_id, "call-1")
        self.assertEqual(events[1].status, "running")
        self.assertEqual(events[1].args, {"command": "ls"})
        self.assertEqual(_assistant_texts([events[2]]), "checking files")
        self.assertEqual(events[2].text, "checking files")
        self.assertEqual(events[3].status, "completed")
        self.assertEqual(events[3].result, "a\nb")
        self.assertEqual(_assistant_texts([events[4]]), "all done")
        self.assertIsInstance(events[5].usage, Usage)
        self.assertEqual(events[5].usage.total_tokens, 115)
        self.assertEqual(events[5].usage.context_tokens, 110)
        self.assertEqual(events[5].usage.context_limit, 123456)
        self.assertEqual(events[-1].status, "finished")
        self.assertEqual(run.status, "finished")
        self.assertEqual(run.total_tokens, 115)
        self.assertEqual(run.text(), "checking filesall done")
        result = run.wait()
        self.assertEqual(result.status, "finished")
        self.assertEqual(result.total_tokens, 115)
        self.assertEqual(result.usage.context_limit, 123456)
        client = mod.ClaudeSDKClient.created[-1]
        self.assertEqual(client.queries, ["hi"])
        self.assertTrue(client.disconnected)

        # Later turns resume the session started by the successful first turn.
        mod.ClaudeSDKClient.scripts.append(
            [
                mod.ResultMessage(
                    "success",
                    False,
                    agent.agent_id,
                    {"input_tokens": 2, "output_tokens": 3},
                )
            ]
        )
        resumed = backend.resume(
            self.cwd,
            agent.agent_id,
            model="claude-sonnet-5",
            mcp_servers=servers,
        )
        self.assertEqual(resumed.agent_id, agent.agent_id)
        run2 = resumed.send("again")
        events2 = list(run2.messages())
        self.assertEqual(run2.wait().status, "finished")
        self.assertEqual(events2[-1].status, "finished")
        resumed_options = mod.ClaudeSDKClient.created[-1].options
        self.assertEqual(resumed_options.resume, agent.agent_id)
        self.assertFalse(hasattr(resumed_options, "session_id"))
        self.assertEqual(resumed_options.env["ANTHROPIC_API_KEY"], "test-key")

        # A resumed id with no transcript starts a new session with that id.
        fresh = backend.resume(
            self.cwd,
            "00000000-0000-4000-8000-000000000001",
            model="claude-sonnet-5",
        )
        mod.ClaudeSDKClient.scripts.append(
            [
                mod.ResultMessage(
                    "success",
                    False,
                    "00000000-0000-4000-8000-000000000001",
                    {"output_tokens": 1},
                )
            ]
        )
        fresh.send("start").wait()
        fresh_options = mod.ClaudeSDKClient.created[-1].options
        self.assertEqual(
            fresh_options.session_id, "00000000-0000-4000-8000-000000000001"
        )
        self.assertFalse(hasattr(fresh_options, "resume"))

        # A session on disk (from an earlier board process) resumes directly.
        mod.sessions.append(
            types.SimpleNamespace(
                session_id="00000000-0000-4000-8000-000000000002",
                summary="existing",
                custom_title=None,
                last_modified=1700000000000,
                created_at=1699999999000,
                tag="",
            )
        )
        disk = backend.resume(
            self.cwd,
            "00000000-0000-4000-8000-000000000002",
            model="claude-sonnet-5",
        )
        mod.ClaudeSDKClient.scripts.append(
            [
                mod.ResultMessage(
                    "success",
                    False,
                    "00000000-0000-4000-8000-000000000002",
                    {"output_tokens": 1},
                )
            ]
        )
        disk.send("resume me").wait()
        self.assertEqual(
            mod.ClaudeSDKClient.created[-1].options.resume,
            "00000000-0000-4000-8000-000000000002",
        )

    def test_credentials_argument_used_at_create_resume(self):
        self._install_fake_sdk()
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}), mock.patch.object(
            claude_backend, "subscription_login_ready", return_value=False
        ):
            backend = create_backend("claude", {"model": "claude-sonnet-5"})
            self.assertIn("auth login", backend.validate() or "")
            backend.connect(self.cwd)
            agent = backend.create(
                self.cwd,
                model="claude-sonnet-5",
                credentials={"api_key": "create-key"},
            )
            agent.send("hi").wait()
            self.assertEqual(
                sys.modules["claude_agent_sdk"].ClaudeSDKClient.created[-1].options.env[
                    "ANTHROPIC_API_KEY"
                ],
                "create-key",
            )
            self.assertEqual(backend.api_key, "")
            backend.configure({"credentials": {"api_key": "nested-key"}})
            backend.connect(self.cwd, no_settings=True)
            agent2 = backend.create(self.cwd, model="claude-sonnet-5")
            agent2.send("hi").wait()
            options = sys.modules["claude_agent_sdk"].ClaudeSDKClient.created[-1].options
            self.assertEqual(options.env["ANTHROPIC_API_KEY"], "nested-key")
            self.assertIsNone(options.setting_sources)
            self.assertEqual(json.loads(options.settings), {"disableAllHooks": True})

    def test_error_results_exceptions_and_assistant_error(self):
        mod = self._install_fake_sdk()
        backend = create_backend(
            "claude", {"api_key": "test-key", "model": "claude-sonnet-5"}
        )
        backend.connect(self.cwd)
        agent = backend.create(self.cwd, model="claude-sonnet-5")
        mod.ClaudeSDKClient.scripts.append(
            [
                mod.ResultMessage(
                    "error_during_execution",
                    True,
                    agent.agent_id,
                    result="rate limit reached, try later",
                )
            ]
        )
        run = agent.send("hi")
        events = list(run.messages())
        result = run.wait()
        self.assertEqual(result.status, "error")
        self.assertEqual(run.status, "error")
        self.assertEqual(events[-1].type, "status")
        self.assertEqual(events[-1].status, "error")
        self.assertEqual(events[-1].text, "usage limit reached")

        agent2 = backend.create(self.cwd, model="claude-sonnet-5")

        class Boom(Exception):
            stderr = "Invalid API key"

        mod.ClaudeSDKClient.scripts.append(Boom("CLI exited"))
        run2 = agent2.send("hi")
        events2 = list(run2.messages())
        result2 = run2.wait()
        self.assertEqual(result2.status, "error")
        self.assertEqual(events2[-1].type, "status")
        self.assertIn("CLI exited", events2[-1].text)
        self.assertIn("Invalid API key", events2[-1].text)

        agent3 = backend.create(self.cwd, model="claude-sonnet-5")
        mod.ClaudeSDKClient.scripts.append(
            [
                mod.AssistantMessage([], error="rate_limit"),
                mod.ResultMessage("error_max_turns", True, agent3.agent_id),
            ]
        )
        run3 = agent3.send("hi")
        events3 = list(run3.messages())
        self.assertEqual(run3.wait().status, "error")
        statuses = [event for event in events3 if event.type == "status"]
        self.assertEqual(statuses[0].status, "error")
        self.assertEqual(statuses[0].text, "usage limit reached")
        self.assertEqual(statuses[-1].text, "max turns")

    def test_cancel_interrupts_the_active_turn(self):
        mod = self._install_fake_sdk()
        backend = create_backend(
            "claude", {"api_key": "test-key", "model": "claude-sonnet-5"}
        )
        backend.connect(self.cwd)
        agent = backend.create(self.cwd, model="claude-sonnet-5")
        mod.ClaudeSDKClient.slow = True
        run = agent.send("hi")
        deadline = time.time() + 3
        while time.time() < deadline and not (
            mod.ClaudeSDKClient.created and mod.ClaudeSDKClient.created[-1].queries
        ):
            time.sleep(0.01)
        self.assertTrue(mod.ClaudeSDKClient.created[-1].queries)
        run.cancel()
        events = list(run.messages())
        result = run.wait()
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(run.status, "cancelled")
        self.assertEqual(events[-1].type, "status")
        self.assertEqual(events[-1].status, "cancelled")
        client = mod.ClaudeSDKClient.created[-1]
        self.assertTrue(client.interrupted)
        self.assertTrue(client.disconnected)
        # An idle-created agent has no live run left to cancel.
        self.assertEqual(backend.cancel_runs(self.cwd, agent.agent_id), 0)

    def test_mcp_validation_list_chats_and_delete(self):
        mod = self._install_fake_sdk()
        backend = create_backend("claude", {"api_key": "k"})
        backend.connect(self.cwd)
        with self.assertRaises(ValueError) as ctx:
            backend.create(
                self.cwd, model="claude-sonnet-5", mcp_servers={"agent-board": {"args": ["x"]}}
            )
        self.assertIn("needs a command", str(ctx.exception))
        with self.assertRaises(ValueError):
            backend.resume(self.cwd, "", model="claude-sonnet-5")

        mod.sessions.extend(
            [
                types.SimpleNamespace(
                    session_id="s-1",
                    summary="Fix bug",
                    custom_title=None,
                    last_modified=1700000000000,
                    created_at=1699999999000,
                    tag="",
                ),
                types.SimpleNamespace(
                    session_id="s-2",
                    summary="Hidden",
                    custom_title="Hidden chat",
                    last_modified=0,
                    created_at=None,
                    tag="__hidden",
                ),
            ]
        )
        chats = backend.list_chats(self.cwd)
        self.assertEqual([chat.agent_id for chat in chats], ["s-1"])
        self.assertEqual(chats[0].name, "Fix bug")
        self.assertIsNotNone(chats[0].last_modified)
        self.assertEqual(len(backend.list_chats(self.cwd, include_archived=True)), 2)
        self.assertFalse(backend.supports_cursor_import())
        self.assertEqual(backend.cancel_runs(self.cwd, "s-1"), 0)
        backend.delete(self.cwd, "s-1")
        self.assertEqual(mod.deleted_sessions, [("s-1", os.path.abspath(self.cwd))])
        self.assertEqual(mod.listed_sessions[-1], os.path.abspath(self.cwd))


def _fake_keyring(
    *,
    priority=10,
    module="keyring.backends.SecretService",
    backend_name="Keyring",
    set_error=None,
):
    mod = types.ModuleType("keyring")
    errors = types.ModuleType("keyring.errors")

    class KeyringError(Exception):
        pass

    class NoKeyringError(KeyringError):
        pass

    class PasswordDeleteError(KeyringError):
        pass

    errors.KeyringError = KeyringError
    errors.NoKeyringError = NoKeyringError
    errors.PasswordDeleteError = PasswordDeleteError
    store = {}
    backend_cls = type(
        backend_name,
        (),
        {"priority": priority, "__module__": module},
    )
    backend = backend_cls()

    def set_password(service, username, password):
        if set_error is not None:
            raise set_error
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


class CredentialsTest(unittest.TestCase):
    def _patch_keyring(self, fake):
        patcher = mock.patch.dict(
            sys.modules,
            {"keyring": fake, "keyring.errors": fake.errors},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_available_get_set_delete_with_fake_keyring(self):
        fake = _fake_keyring()
        self._patch_keyring(fake)
        self.assertTrue(credentials_mod.available())
        self.assertIsNone(credentials_mod.unavailable_reason())
        credentials_mod.set("cursor", "api_key", "secret-123")
        self.assertEqual(
            fake.store[("agent-board", "provider:cursor:api_key")], "secret-123"
        )
        self.assertEqual(credentials_mod.get("cursor", "api_key"), "secret-123")
        self.assertIsNone(credentials_mod.get("cursor", "missing"))
        self.assertTrue(credentials_mod.delete("cursor", "api_key"))
        self.assertIsNone(credentials_mod.get("cursor", "api_key"))
        self.assertFalse(credentials_mod.delete("cursor", "api_key"))
        with self.assertRaises(credentials_mod.CredentialError):
            credentials_mod.set("cursor", "api_key", "   ")

    def test_refuses_missing_keyring_and_non_system_backends(self):
        with mock.patch.dict(sys.modules, {"keyring": None}):
            self.assertFalse(credentials_mod.available())
            self.assertIn("not installed", credentials_mod.unavailable_reason() or "")
            self.assertIsNone(credentials_mod.get("cursor", "api_key"))
            with self.assertRaises(credentials_mod.CredentialError):
                credentials_mod.set("cursor", "api_key", "secret")
            with self.assertRaises(credentials_mod.CredentialError):
                credentials_mod.delete("cursor", "api_key")

        for kwargs in (
            {"module": "keyrings.alt.file", "backend_name": "PlaintextKeyring"},
            {"module": "keyring.backends.fail", "backend_name": "Keyring"},
            {"module": "keyring.backends.null", "backend_name": "Keyring"},
            {"priority": 0, "module": "example.backend", "backend_name": "Keyring"},
        ):
            fake = _fake_keyring(**kwargs)
            with mock.patch.dict(
                sys.modules, {"keyring": fake, "keyring.errors": fake.errors}
            ):
                self.assertFalse(credentials_mod.available(), kwargs)
                self.assertIn("no working system keyring", credentials_mod.unavailable_reason() or "")
                with self.assertRaises(credentials_mod.CredentialError):
                    credentials_mod.set("cursor", "api_key", "secret")
                self.assertEqual(fake.store, {})

    def test_set_reports_backend_failure_without_saving(self):
        fake = _fake_keyring(set_error=RuntimeError("keyring locked"))
        self._patch_keyring(fake)
        self.assertTrue(credentials_mod.available())
        with self.assertRaises(credentials_mod.CredentialError) as ctx:
            credentials_mod.set("cursor", "api_key", "secret")
        self.assertIn("could not save credential", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))
        self.assertEqual(fake.store, {})

    def test_backend_credential_fields_declared(self):
        cursor = create_backend("cursor", {})
        self.assertEqual(
            [(f["name"], f["required"]) for f in cursor.credential_fields],
            [("api_key", True)],
        )
        opencode = create_backend("opencode", {})
        self.assertEqual(
            [(f["name"], f["required"]) for f in opencode.credential_fields],
            [("api_key", False)],
        )
        fake = create_backend("fake", {})
        self.assertEqual(fake.credential_fields, [])


class OpenCodeDetectInstallTest(unittest.TestCase):
    def setUp(self):
        self._desktop = tempfile.TemporaryDirectory()
        self.addCleanup(self._desktop.cleanup)
        patcher = mock.patch.object(
            opencode_backend, "_DESKTOP_CLI_ROOT", Path(self._desktop.name) / "cli"
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_detect_prefers_newest_cli_over_path(self):
        desktop = Path(self._desktop.name) / "cli" / "2.2.0-x64" / "opencode-cli"
        desktop.parent.mkdir(parents=True)
        desktop.write_text("", encoding="utf-8")
        versions = {"/usr/bin/opencode": "1.19.6\n", str(desktop): "opencode v2.2.0\n"}

        def fake_run(argv, **kwargs):
            return types.SimpleNamespace(returncode=0, stdout=versions[argv[0]], stderr="")

        with mock.patch.object(
            opencode_backend.shutil, "which", return_value="/usr/bin/opencode"
        ), mock.patch.object(opencode_backend.subprocess, "run", side_effect=fake_run):
            self.assertEqual(
                opencode_backend.detect(),
                {"installed": True, "path": str(desktop), "version": "2.2.0"},
            )
            versions["/usr/bin/opencode"] = "2.10.1\n"
            self.assertEqual(opencode_backend.detect()["path"], "/usr/bin/opencode")
        with mock.patch.object(opencode_backend.shutil, "which", return_value=None), mock.patch.object(
            opencode_backend.subprocess, "run", side_effect=fake_run
        ):
            self.assertEqual(opencode_backend.detect()["path"], str(desktop))

    def test_detect_uses_which_and_version_with_short_timeout(self):
        with mock.patch.object(opencode_backend.shutil, "which", return_value=None):
            self.assertEqual(
                opencode_backend.detect(),
                {"installed": False, "path": None, "version": None},
            )
        proc = types.SimpleNamespace(returncode=0, stdout="opencode v2.2.0\n", stderr="")
        with mock.patch.object(
            opencode_backend.shutil, "which", return_value="/usr/bin/opencode"
        ) as which, mock.patch.object(
            opencode_backend.subprocess, "run", return_value=proc
        ) as run:
            self.assertEqual(
                opencode_backend.detect(),
                {"installed": True, "path": "/usr/bin/opencode", "version": "2.2.0"},
            )
            which.assert_called_once_with("opencode")
            argv = run.call_args.args[0]
            self.assertEqual(argv, ["/usr/bin/opencode", "--version"])
            self.assertLessEqual(run.call_args.kwargs["timeout"], 5.0)
            self.assertFalse(run.call_args.kwargs["shell"])
        with mock.patch.object(
            opencode_backend.shutil, "which", return_value="/usr/bin/opencode"
        ), mock.patch.object(
            opencode_backend.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["opencode"], 5),
        ):
            self.assertEqual(
                opencode_backend.detect(),
                {"installed": True, "path": "/usr/bin/opencode", "version": None},
            )
        backend = create_backend("opencode", {})
        with mock.patch.object(
            opencode_backend,
            "detect",
            return_value={"installed": True, "path": "/usr/bin/opencode", "version": "1.0"},
        ):
            self.assertEqual(backend.detect()["version"], "1.0")

    def test_install_plan_prefers_npm_then_official_installer(self):
        with mock.patch.object(
            opencode_backend.shutil, "which", side_effect=lambda name: {"npm": "/usr/bin/npm"}.get(name)
        ):
            plan = opencode_backend.install_plan()
        self.assertEqual(plan["kind"], "npm")
        self.assertEqual(plan["command"], "npm install -g opencode-ai")
        self.assertEqual(plan["argv"], ["/usr/bin/npm", "install", "-g", "opencode-ai"])
        self.assertNotIn("sudo", plan["argv"])

        with mock.patch.object(
            opencode_backend.shutil, "which", side_effect=lambda name: {"bash": "/bin/bash"}.get(name)
        ):
            plan = opencode_backend.install_plan()
        self.assertEqual(plan["kind"], "installer")
        self.assertEqual(plan["url"], "https://opencode.ai/install")
        self.assertEqual(plan["bash"], "/bin/bash")
        self.assertIn("https://opencode.ai/install", plan["command"])
        self.assertIn("bash", plan["command"])
        self.assertNotIn("sudo", plan["command"])
        self.assertNotIn("|", plan["command"])
        with mock.patch.object(
            opencode_backend.shutil, "which", side_effect=lambda name: {"bash": "/bin/bash"}.get(name)
        ):
            self.assertEqual(
                opencode_backend.install_command(),
                f"download {opencode_backend.INSTALL_URL} to a temporary file, then run it with bash",
            )

    def test_npm_install_job_captures_log_without_shell(self):
        class FakeProc:
            def __init__(self):
                self.stdout = io.StringIO("added 1 package\nok\n")

            def wait(self):
                return 0

        plan = {
            "kind": "npm",
            "command": "npm install -g opencode-ai",
            "argv": ["/usr/bin/npm", "install", "-g", "opencode-ai"],
        }
        calls = {}

        def fake_popen(argv, **kwargs):
            calls["argv"] = argv
            calls["kwargs"] = kwargs
            return FakeProc()

        job = opencode_backend.OpenCodeInstallJob(
            popen=fake_popen,
            detect_fn=lambda: {
                "installed": True,
                "path": "/usr/bin/opencode",
                "version": "2.2.0",
            },
            plan_fn=lambda: plan,
        )
        job.start()
        snapshot = job.wait(timeout=5.0)
        self.assertFalse(snapshot["running"])
        self.assertEqual(snapshot["exit_code"], 0)
        self.assertIs(snapshot["installed"], True)
        self.assertEqual(snapshot["version"], "2.2.0")
        self.assertIn("added 1 package", snapshot["log"])
        self.assertIn("ok", snapshot["log"])
        self.assertEqual(calls["argv"], ["/usr/bin/npm", "install", "-g", "opencode-ai"])
        self.assertIs(calls["kwargs"]["shell"], False)
        self.assertIs(calls["kwargs"]["stderr"], subprocess.STDOUT)
        self.assertNotIn("sudo", calls["argv"])

    def test_official_installer_job_downloads_to_temp_file_and_cleans_up(self):
        fd, temp_path = tempfile.mkstemp(prefix="opencode-install-test-", suffix=".sh")
        os.close(fd)
        Path(temp_path).write_text("#!/bin/sh\necho installed\n", encoding="utf-8")
        self.assertTrue(os.path.exists(temp_path))

        class FakeProc:
            def __init__(self):
                self.stdout = io.StringIO("installed\n")

            def wait(self):
                return 0

        plan = {
            "kind": "installer",
            "command": "download https://opencode.ai/install to a temporary file, then run it with bash",
            "url": "https://opencode.ai/install",
            "bash": "/bin/bash",
        }
        calls = {}
        downloads = []

        def fake_download(url):
            downloads.append(url)
            return temp_path

        def fake_popen(argv, **kwargs):
            calls["argv"] = argv
            calls["kwargs"] = kwargs
            return FakeProc()

        job = opencode_backend.OpenCodeInstallJob(
            popen=fake_popen,
            detect_fn=lambda: {
                "installed": True,
                "path": "/usr/bin/opencode",
                "version": "2.2.0",
            },
            download=fake_download,
            plan_fn=lambda: plan,
        )
        job.start()
        snapshot = job.wait(timeout=5.0)
        self.assertEqual(downloads, ["https://opencode.ai/install"])
        self.assertEqual(calls["argv"], ["/bin/bash", temp_path])
        self.assertIs(calls["kwargs"]["shell"], False)
        self.assertNotIn("sudo", calls["argv"])
        self.assertIn("downloading https://opencode.ai/install", snapshot["log"])
        self.assertIn("installed", snapshot["log"])
        self.assertEqual(snapshot["exit_code"], 0)
        self.assertIs(snapshot["installed"], True)
        self.assertFalse(os.path.exists(temp_path))

    def test_install_jobs_one_at_a_time_and_status_redetect(self):
        old_job = opencode_backend._INSTALL_JOB
        try:
            opencode_backend._INSTALL_JOB = types.SimpleNamespace(running=True)
            with self.assertRaises(RuntimeError):
                opencode_backend.start_install()
            opencode_backend._INSTALL_JOB = None
            with mock.patch.object(
                opencode_backend,
                "detect",
                return_value={"installed": True, "path": "/usr/bin/opencode", "version": "2.2.0"},
            ):
                status = opencode_backend.install_status()
            self.assertEqual(
                status,
                {
                    "running": False,
                    "log": "",
                    "exit_code": None,
                    "installed": True,
                    "version": "2.2.0",
                },
            )
        finally:
            opencode_backend._INSTALL_JOB = old_job

    def test_cursor_sdk_install_uses_board_python_pip_without_shell(self):
        from backends import cursor_backend

        plan = cursor_backend.install_plan()
        self.assertEqual(plan["argv"], [sys.executable, "-m", "pip", "install", "cursor-sdk"])
        self.assertEqual(cursor_backend.install_command(), plan["command"])

        class FakeProc:
            def __init__(self):
                self.stdout = io.StringIO("Successfully installed cursor-sdk-1.0.0\n")

            def wait(self):
                return 0

        calls = {}

        def fake_popen(argv, **kwargs):
            calls["argv"] = argv
            calls["kwargs"] = kwargs
            return FakeProc()

        job = opencode_backend.OpenCodeInstallJob(
            popen=fake_popen,
            detect_fn=lambda: {"installed": True, "path": sys.executable, "version": "1.0.0"},
            plan_fn=cursor_backend.install_plan,
            label="Cursor SDK",
        )
        job.start()
        snapshot = job.wait(timeout=5.0)
        self.assertEqual(calls["argv"], plan["argv"])
        self.assertIs(calls["kwargs"]["shell"], False)
        self.assertNotIn("sudo", calls["argv"])
        self.assertEqual(snapshot["exit_code"], 0)
        self.assertIs(snapshot["installed"], True)
        self.assertIn("Successfully installed", snapshot["log"])

        old_job = cursor_backend._INSTALL_JOB
        try:
            cursor_backend._INSTALL_JOB = types.SimpleNamespace(running=True)
            with self.assertRaisesRegex(RuntimeError, "Cursor SDK install is already running"):
                cursor_backend.start_install()
        finally:
            cursor_backend._INSTALL_JOB = old_job

    def test_backend_create_accepts_optional_credentials_argument(self):
        stub = _StubOpenCode(flavor="desktop", require_auth="opencode:secret")
        self.addCleanup(stub.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        backend = create_backend(
            "opencode",
            {
                "base_url": stub.url,
                "auto_start": False,
                "username": "opencode",
                "password": "secret",
            },
        )
        self.assertIsNone(backend.validate(credentials={"api_key": "optional-key"}))
        backend.connect(tmp.name)
        agent = backend.create(
            tmp.name, model="opencode/test-model", credentials={"api_key": "optional-key"}
        )
        self.assertTrue(agent.agent_id)
        resumed = backend.resume(
            tmp.name, agent.agent_id, model="opencode/test-model", credentials={"api_key": "k"}
        )
        self.assertEqual(resumed.agent_id, agent.agent_id)


if __name__ == "__main__":
    unittest.main(verbosity=2)
