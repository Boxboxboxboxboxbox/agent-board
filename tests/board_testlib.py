"""Black-box harness for the agent-board MCP conformance suite.

Everything here talks to the server the way an agent would: it spawns the
server as an MCP stdio subprocess and speaks JSON-RPC 2.0 over stdin/stdout.
No server or client source is imported, and nothing depends on where those
files live.

The SQLite database is opened for exactly three reasons:

  * deciding whether the server honours a test-database environment variable
    (so a suite run can be isolated from the real board),
  * deleting the throwaway rooms a test created, and
  * cross-checking the published schema / WAL mode (one test).

Both of the latter use only the documented schema:
rooms(id, created_at, purpose) and
messages(seq, room, author, kind, body, refs, reply_to, created_at).
"""

from __future__ import annotations

import glob
import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid

DATA_DIR = os.path.join(os.path.expanduser("~"), ".agent-board")
DEFAULT_DB = os.path.join(DATA_DIR, "board.db")

PROTOCOL_VERSION = "2024-11-05"
MAX_BODY_BYTES = 8192

# Environment variables a server might use to relocate its database.
DB_ENV_CANDIDATES = (
    ("AGENT_BOARD_DB", "file"),
    ("AGENT_BOARD_DB_PATH", "file"),
    ("BOARD_DB", "file"),
    ("AGENT_BOARD_HOME", "dir"),
    ("AGENT_BOARD_DATA_DIR", "dir"),
    ("AGENT_BOARD_STATE_DIR", "dir"),
)

_SIZE_HINT_WORDS = ("8", "kb", "kib", "byte", "size", "large", "big", "long", "exceed", "limit", "max")

# The board documents a compact one-line-per-message rendering besides JSON:
#   [42] 13:04 codex note: body text
#   next_since: 42
_MESSAGE_RE = re.compile(
    r"^\[(\d+)\]\s+\d{1,2}:\d{2}\s+(\S+)\s+([a-z]+)(?:->(\d+))?:\s?(.*)$"
)
_NEXT_SINCE_RE = re.compile(r"^next_since:\s*(\d+)\s*$", re.MULTILINE)
_ROOM_LINE_RE = re.compile(r"^room\s+(\S+)", re.MULTILINE)
_ROSTER_ROW_RE = re.compile(r"^(\S+)\s+seq\s+(\d+)\s+at\s+\S+\s+status:\s?(.*)$")
_DECORATION_RES = (
    re.compile(r"\s+\(age \d+[smhd]+\)$"),
    re.compile(r"\s+re:\d+$"),
    re.compile(r"\s+refs=\S+$"),
)


class ServerUnavailable(RuntimeError):
    """No agent-board MCP entrypoint could be located."""


class BadConfiguration(ValueError):
    """AGENT_BOARD_SERVER is set but cannot be parsed. Loud on purpose."""


class ServerUnusable(RuntimeError):
    """An entrypoint was located but it did not complete an MCP handshake."""


class ProtocolError(RuntimeError):
    """The server broke the MCP stdio protocol."""


# --------------------------------------------------------------------------
# locating the server
# --------------------------------------------------------------------------

def _split_command(raw):
    """Split a command line, keeping backslashes (Windows paths) intact.

    A JSON array is accepted too, which is the only unambiguous form when a
    path contains both spaces and quotes.
    """
    raw = raw.strip()
    if raw.startswith("["):
        try:
            argv = json.loads(raw)
        except ValueError as exc:
            raise BadConfiguration(
                "AGENT_BOARD_SERVER starts with '[' but is not valid JSON: %s\n"
                "On Windows remember that backslashes must be escaped in JSON, or "
                "use forward slashes (C:/path/to/server.py)." % exc
            )
        if not isinstance(argv, list):
            raise BadConfiguration("AGENT_BOARD_SERVER JSON form must be an array")
        argv = [str(a) for a in argv]
    else:
        argv = [m.group(0).strip('"') for m in re.finditer(r'"[^"]*"|\S+', raw)]
    argv = [a for a in argv if a.strip()]
    if not argv:
        raise BadConfiguration("AGENT_BOARD_SERVER is set but empty")
    return argv


def _discovery_candidates():
    """Conventional entrypoints to try when AGENT_BOARD_SERVER is not set."""
    node = shutil.which("node") or shutil.which("node.exe")
    found = []
    for name in (
        "server.mjs",
        "server.js",
        "mcp-server.mjs",
        "mcp-server.js",
        "mcp_server.py",
        "server.py",
    ):
        path = os.path.join(DATA_DIR, name)
        if not os.path.isfile(path):
            continue
        if name.endswith(".py"):
            found.append([sys.executable, path])
        elif node:
            found.append([node, path])
    for exe in ("agent-board-mcp.exe", "agent-board-mcp"):
        path = os.path.join(os.path.expanduser("~"), ".local", "bin", exe)
        if os.path.isfile(path):
            found.append([path])
    return found


def resolve_server_command():
    raw = os.environ.get("AGENT_BOARD_SERVER", "").strip()
    if raw:
        return _split_command(raw), "AGENT_BOARD_SERVER"
    candidates = _discovery_candidates()
    if candidates:
        return candidates[0], "auto-discovered"
    raise ServerUnavailable(
        "no agent-board MCP server found. Set AGENT_BOARD_SERVER to the command "
        "that starts it, for example:\n"
        "  AGENT_BOARD_SERVER='node /path/to/agent-board/server.mjs'\n"
        "  AGENT_BOARD_SERVER='[\"C:/Program Files/nodejs/node.exe\", "
        "\"C:/path/to/server.mjs\"]'\n"
        "Looked for AGENT_BOARD_SERVER, then entrypoints in %s (%s) and "
        "agent-board-mcp in ~/.local/bin." % (
            DATA_DIR,
            ", ".join(("server.mjs", "server.js", "mcp-server.mjs",
                       "mcp-server.js", "mcp_server.py", "server.py")),
        )
    )


# --------------------------------------------------------------------------
# tool results
# --------------------------------------------------------------------------

class ToolResult:
    """One tools/call response, already unpicked into data + text + error."""

    def __init__(self, data=None, text="", is_error=False, error=None, raw=None):
        self.data = data
        self.text = text
        self.is_error = bool(is_error)
        self.error = error
        self.raw = raw
        self._text_messages = None

    @property
    def structured(self):
        """True when the result carried a machine-readable payload."""
        return self.data is not None

    def text_messages(self):
        if self._text_messages is None:
            self._text_messages = parse_text_messages(self.text or "")
        return self._text_messages

    def text_next_since(self):
        return parse_text_next_since(self.text or "")

    @property
    def failed(self):
        return self.is_error or self.error is not None

    def error_text(self):
        bits = []
        if self.error:
            code = self.error.get("code")
            message = self.error.get("message") or self.error.get("data") or ""
            bits.append(("[%s] %s" % (code, message)).strip() if code is not None else str(message))
        if self.text:
            bits.append(self.text)
        return " / ".join(b for b in bits if b).strip()

    def has_size_hint(self):
        """True when a refusal mentions the size limit in some form."""
        low = self.error_text().lower()
        return any(hint in low for hint in _SIZE_HINT_WORDS)

    def describe(self):
        try:
            body = json.dumps(self.raw, ensure_ascii=False)
        except (TypeError, ValueError):
            body = repr(self.raw)
        if len(body) > 1200:
            body = body[:1200] + "...(truncated)"
        return body

    def seq(self):
        """The seq from board_post. Structured payloads only - the contract."""
        value = _find_int(self.data, ("seq", "sequence", "message_seq", "messageSeq"))
        if value is None:
            raise AssertionError(
                "board_post did not return a structured seq (contract: seq). "
                "data=%r, human text=%r" % (self.data, self.text)
            )
        return value

    def text_seq(self):
        """The seq as rendered in the human text, used by the rendering test."""
        for pattern in (r"posted\s+\[(\d+)\]", r"^\s*\[(\d+)\]"):
            match = re.search(pattern, self.text or "", re.MULTILINE)
            if match:
                return int(match.group(1))
        return None

    def room_id(self):
        data = self.data
        if isinstance(data, str):
            return data
        if isinstance(data, dict):
            for key in ("room", "room_id", "roomId", "id"):
                value = data.get(key)
                if isinstance(value, str):
                    return value
                if isinstance(value, dict):
                    for inner in ("room", "room_id", "id"):
                        if isinstance(value.get(inner), str):
                            return value[inner]
        if self.text:
            for pattern in (r"^room\s+(\S+)", r"^joined\s+(\S+)"):
                match = re.search(pattern, self.text, re.MULTILINE)
                if match:
                    return match.group(1)
        raise AssertionError(
            "board_join returned no room id: data=%r text=%r" % (self.data, self.text)
        )


def _find_int(data, keys):
    if isinstance(data, bool):
        return None
    if isinstance(data, int):
        return data
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
        for value in data.values():
            found = _find_int(value, keys)
            if found is not None:
                return found
    if isinstance(data, list):
        for item in data:
            found = _find_int(item, keys)
            if found is not None:
                return found
    return None


# --------------------------------------------------------------------------
# tolerant readers for the documented result shapes
# --------------------------------------------------------------------------

def _unwrap(value):
    return value.data if isinstance(value, ToolResult) else value


def parse_text_messages(text):
    """Message lines from the board's documented one-line rendering."""
    parsed = []
    current = None
    for line in text.splitlines():
        match = _MESSAGE_RE.match(line)
        if match:
            current = {
                "seq": int(match.group(1)),
                "author": match.group(2),
                "kind": match.group(3),
                "body": match.group(5),
            }
            if match.group(4):
                current["reply_to"] = int(match.group(4))
            parsed.append(current)
        elif current is not None and line.startswith("  "):
            current["body"] = (current["body"] + "\n" + line.strip()).strip()
        elif line.strip():
            current = None
    for message in parsed:
        body = message["body"]
        changed = True
        while changed:
            changed = False
            for pattern in _DECORATION_RES:
                stripped = pattern.sub("", body)
                if stripped != body:
                    body = stripped
                    changed = True
        message["body"] = body
    return parsed


def parse_text_next_since(text):
    """The `next_since: N` footer of the compact text rendering."""
    match = _NEXT_SINCE_RE.search(text or "")
    return int(match.group(1)) if match else None


def messages(value):
    """Messages from board_read / board_wait. Structured payloads only.

    The compact text rendering is human-facing output, covered by the rendering
    test; scraping it here would let a prose-only server pass the contract.
    """
    data = _unwrap(value)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("messages", "items", "rows", "results"):
            inner = data.get(key)
            if isinstance(inner, list):
                return inner
        if "seq" in data or "body" in data:
            return [data]
        raise AssertionError(
            "board_read payload has no messages list (contract: "
            "{messages, next_since}): %r" % (data,)
        )
    if isinstance(value, ToolResult):
        raise AssertionError(
            "board_read returned no structured payload; the contract requires "
            "{messages, next_since}. Human text was: %r" % (value.text or "")
        )
    return []


def next_since(value):
    """The next_since cursor of a board_read / board_wait payload (inclusive)."""
    data = _unwrap(value)
    if isinstance(data, dict):
        for key in ("next_since", "nextSince", "next", "cursor"):
            inner = data.get(key)
            if isinstance(inner, int) and not isinstance(inner, bool):
                return inner
    return None


def list_of(value, *keys):
    data = _unwrap(value)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            inner = data.get(key)
            if isinstance(inner, list):
                return inner
        if "seq" in data or "body" in data:
            return [data]
        return []
    if isinstance(value, ToolResult):
        return value.text_messages()
    return []


def seq_of(message):
    if not isinstance(message, dict):
        raise AssertionError("expected a message object, got %r" % (message,))
    for key in ("seq", "sequence", "message_seq", "messageSeq"):
        value = message.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    raise AssertionError("message has no seq: %r" % (message,))


def body_of(message):
    if isinstance(message, str):
        return message
    if isinstance(message, dict):
        for key in ("body", "text", "content", "message"):
            value = message.get(key)
            if isinstance(value, str):
                return value
    return ""


def author_of(message):
    if isinstance(message, dict):
        for key in ("author", "name", "who", "agent", "id"):
            value = message.get(key)
            if isinstance(value, str):
                return value
    return ""


def kind_of(message):
    if isinstance(message, dict):
        for key in ("kind", "type"):
            value = message.get(key)
            if isinstance(value, str):
                return value
    return ""


def item_seq(item):
    if isinstance(item, dict):
        found = _find_int(item, ("seq", "sequence", "message_seq", "messageSeq"))
        if found is not None:
            return found
    if isinstance(item, int) and not isinstance(item, bool):
        return item
    return None


def roster_entries(value):
    data = _unwrap(value)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("roster", "authors", "members", "entries", "agents"):
            inner = data.get(key)
            if isinstance(inner, list):
                return inner
        if data and all(isinstance(v, (str, dict)) for v in data.values()):
            flat = []
            for author, payload in data.items():
                if isinstance(payload, dict):
                    entry = dict(payload)
                    entry.setdefault("author", author)
                    flat.append(entry)
                else:
                    flat.append({"author": author, "status": payload})
            return flat
    if isinstance(value, ToolResult):
        entries = []
        for line in value.text.splitlines():
            match = _ROSTER_ROW_RE.match(line.strip())
            if match:
                entries.append({
                    "author": match.group(1),
                    "seq": int(match.group(2)),
                    "status": match.group(3).strip(),
                })
        return entries
    return []


def entry_author(entry):
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        for key in ("author", "name", "who", "agent", "id"):
            value = entry.get(key)
            if isinstance(value, str):
                return value
        for key in ("author", "name"):
            inner = entry.get(key)
            if isinstance(inner, dict):
                for sub in ("author", "name", "id"):
                    if isinstance(inner.get(sub), str):
                        return inner[sub]
    return ""


def entry_status(entry):
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        for key in ("status", "latest_status", "latestStatus", "latest", "last",
                    "message", "body", "text"):
            value = entry.get(key)
            if isinstance(value, str):
                return value
            if isinstance(value, dict):
                for sub in ("body", "text", "status", "message", "content"):
                    if isinstance(value.get(sub), str):
                        return value[sub]
    return ""


# --------------------------------------------------------------------------
# MCP stdio client
# --------------------------------------------------------------------------

class McpClient:
    """A single MCP stdio session with one server process.

    Requests are serialised per client; a long-poll and a post at the same time
    need two clients (and therefore two server processes), which is also what
    the concurrency tests want.
    """

    def __init__(self, argv, env=None, startup_timeout=25.0):
        self.argv = list(argv)
        self.startup_timeout = startup_timeout
        self.server_info = {}
        self.unparsed = []
        self._ids = 0
        self._wlock = threading.Lock()
        self._call_lock = threading.RLock()
        self._queue = queue.Queue()
        self._closed = False

        stderr_file = tempfile.NamedTemporaryFile(
            prefix="agent-board-stderr-", suffix=".log", delete=False
        )
        self._stderr_file = stderr_file
        self._stderr_path = stderr_file.name

        full_env = dict(os.environ)
        if env:
            full_env.update(env)
        try:
            self.proc = subprocess.Popen(
                self.argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr_file,
                env=full_env,
                bufsize=0,
            )
        except OSError as exc:
            raise ServerUnusable(
                "could not start %r: %s" % (self.argv, exc)
            ) from exc

        self._reader = threading.Thread(target=self._read_loop, name="mcp-reader", daemon=True)
        self._reader.start()

    # -- plumbing ---------------------------------------------------------

    def _push(self, raw):
        if isinstance(raw, (bytes, bytearray)):
            text = bytes(raw).decode("utf-8", "replace")
        else:
            text = str(raw)
        text = text.strip()
        if not text:
            return
        try:
            self._queue.put(json.loads(text))
        except ValueError:
            self.unparsed.append(text[:400])

    def _read_loop(self):
        stream = self.proc.stdout
        try:
            while True:
                line = stream.readline()
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.lower().startswith(b"content-length:"):
                    try:
                        length = int(stripped.split(b":", 1)[1].strip())
                    except (IndexError, ValueError):
                        continue
                    while True:
                        header = stream.readline()
                        if not header or not header.strip():
                            break
                    self._push(stream.read(length))
                    continue
                self._push(stripped)
        except (ValueError, OSError):
            pass
        finally:
            self._queue.put(None)

    def _send(self, payload):
        blob = json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n"
        try:
            self.proc.stdin.write(blob)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise ProtocolError("cannot write to the server (it may have exited): %s" % exc) from exc

    def request(self, method, params=None, timeout=30.0):
        with self._wlock:
            self._ids += 1
            request_id = self._ids
            self._send({
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": {} if params is None else params,
            })
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("%s timed out after %.1fs" % (method, timeout))
            try:
                message = self._queue.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError("%s timed out after %.1fs" % (method, timeout)) from None
            if message is None:
                raise ProtocolError(
                    "server exited while waiting for %s.%s" % (method, self.diagnostics())
                )
            if isinstance(message, dict) and message.get("id") == request_id:
                return message

    def notify(self, method, params=None):
        with self._wlock:
            self._send({"jsonrpc": "2.0", "method": method, "params": {} if params is None else params})

    def send_raw(self, text):
        """Write one raw line to the server, for malformed JSON-RPC tests."""
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False)
        blob = text.encode("utf-8")
        if not blob.endswith(b"\n"):
            blob += b"\n"
        try:
            self.proc.stdin.write(blob)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise ProtocolError(
                "cannot write to the server (it may have exited): %s" % exc
            ) from exc

    def next_message(self, timeout=10.0):
        """Read the next message from the server, whatever its id."""
        try:
            message = self._queue.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("no message from the server within %.1fs" % timeout) from None
        if message is None:
            raise ProtocolError(
                "server exited while waiting for a message.%s" % self.diagnostics()
            )
        return message

    # -- protocol ---------------------------------------------------------

    def initialize(self, timeout=None):
        response = self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "agent-board-conformance", "version": "1.0"},
            },
            timeout=timeout or self.startup_timeout,
        )
        if response.get("error"):
            raise ProtocolError("initialize failed: %r" % (response["error"],))
        self.server_info = response.get("result") or {}
        self.notify("notifications/initialized")
        return self.server_info

    def tool(self, name, arguments=None, timeout=30.0):
        return self.call_tool(name, arguments, timeout=timeout)

    def call_tool(self, name, arguments=None, timeout=30.0):
        with self._call_lock:
            response = self.request(
                "tools/call",
                {"name": name, "arguments": arguments or {}},
                timeout=timeout,
            )
        if response.get("error") is not None:
            error = response["error"]
            if not isinstance(error, dict):
                error = {"message": str(error)}
            return ToolResult(error=error, raw=response)
        result = response.get("result")
        if not isinstance(result, dict):
            return ToolResult(data=result, raw=response)
        texts = []
        content = result.get("content")
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                    texts.append(item["text"])
        text = "\n".join(texts)
        data = result.get("structuredContent")
        if data is None and text:
            try:
                data = json.loads(text)
            except ValueError:
                data = None
        return ToolResult(
            data=data,
            text=text,
            is_error=bool(result.get("isError")),
            raw=response,
        )

    def list_tools(self, timeout=15.0):
        response = self.request("tools/list", {}, timeout=timeout)
        if response.get("error"):
            raise ProtocolError("tools/list failed: %r" % (response["error"],))
        result = response.get("result") or {}
        return [t.get("name") for t in result.get("tools", []) if isinstance(t, dict)]

    # -- lifecycle --------------------------------------------------------

    @property
    def alive(self):
        return self.proc.poll() is None

    def diagnostics(self):
        bits = ["argv=%r" % (self.argv,), "exit=%r" % (self.proc.poll(),)]
        try:
            with open(self._stderr_path, "rb") as handle:
                stderr = handle.read().decode("utf-8", "replace").strip()
        except OSError:
            stderr = ""
        if stderr:
            bits.append("stderr tail:\n" + stderr[-2000:])
        if self.unparsed:
            bits.append("unparseable stdout: %r" % (self.unparsed[:3],))
        return "\n".join(bits)

    def kill(self):
        """Hard-kill the server (used by the durability test)."""
        if self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.kill()
        try:
            if self.proc.stdout and not self.proc.stdout.closed:
                self.proc.stdout.close()
        except (OSError, ValueError):
            pass
        try:
            self._stderr_file.close()
        except OSError:
            pass
        try:
            os.unlink(self._stderr_path)
        except OSError:
            pass


# --------------------------------------------------------------------------
# session harness: discovery, isolation, cleanup
# --------------------------------------------------------------------------

class Harness:
    def __init__(self):
        self.argv = None
        self.source = None
        self.explicit = bool(os.environ.get("AGENT_BOARD_SERVER", "").strip())
        self.env_override = {}
        self.db_path = DEFAULT_DB
        self.isolated = False
        self.isolation_var = None
        self.tmpdir = None
        self.clients = []
        self.rooms = []
        self.result_format = None

    # -- startup ----------------------------------------------------------

    def probe(self):
        self.argv, self.source = resolve_server_command()
        self.tmpdir = tempfile.mkdtemp(prefix="agent-board-conformance-")
        self._check_startup()
        self._probe_isolation()
        self._detect_result_format()

    def _check_startup(self):
        """Prove the entrypoint speaks MCP before anything else runs."""
        client = None
        try:
            client = McpClient(self.argv, env=self.env_override, startup_timeout=25.0)
            client.initialize()
        except Exception as exc:
            detail = client.diagnostics() if client is not None else ""
            if client is not None:
                client.close()
            message = (
                "%s (from %s) did not complete an MCP stdio handshake: %s\n%s"
                % (self.argv, self.source, exc, detail)
            )
            if self.explicit:
                raise ServerUnusable(message) from exc
            raise ServerUnusable(message) from exc
        if client is not None:
            client.close()

    def _probe_isolation(self):
        """Look for an env var that relocates the database to a temp path."""
        for var, kind in DB_ENV_CANDIDATES:
            root = os.path.join(self.tmpdir, var.lower())
            os.makedirs(root, exist_ok=True)
            value = os.path.join(root, "board.db") if kind == "file" else root
            probe_room = "test-probe-" + uuid.uuid4().hex[:8]
            client = None
            try:
                client = McpClient(self.argv, env={var: value}, startup_timeout=20.0)
                client.initialize()
                joined = client.tool("board_join", {"room": probe_room, "author": "probe", "project": "probe"}, timeout=20.0)
                if joined.failed:
                    continue
                posted = client.tool(
                    "board_post",
                    {"room": probe_room, "author": "probe", "kind": "note", "body": "probe"},
                    timeout=20.0,
                )
                if posted.failed:
                    continue
            except Exception:
                continue
            finally:
                if client is not None:
                    client.close()

            found = _find_db(root)
            if found is None or _room_present(DEFAULT_DB, probe_room):
                # Nothing was written to the temp path, or the write still shows
                # up in the real board: the variable is not honoured.
                self._delete_rooms(DEFAULT_DB, [probe_room])
                self._delete_rooms(found, [probe_room])
                continue

            self.env_override = {var: value}
            self.db_path = found
            self.isolated = True
            self.isolation_var = var
            self._delete_rooms(found, [probe_room])
            return

    def _detect_result_format(self):
        """Record whether tool results are structured payloads or compact text."""
        room = "test-probe-" + uuid.uuid4().hex[:8]
        client = self.start()
        try:
            client.tool("board_join", {"room": room, "author": "probe", "project": "probe"}, timeout=20.0)
            result = client.tool(
                "board_post",
                {"room": room, "author": "probe", "kind": "note", "body": "probe"},
                timeout=20.0,
            )
            self.result_format = "structured" if result.structured else "compact text"
        finally:
            client.close()
            self.clients = [c for c in self.clients if c is not client]
            self.cleanup(room)

    # -- clients ----------------------------------------------------------

    def start(self, extra_env=None, startup_timeout=25.0):
        env = dict(self.env_override)
        if extra_env:
            env.update(extra_env)
        client = McpClient(self.argv, env=env, startup_timeout=startup_timeout)
        try:
            client.initialize()
        except Exception:
            client.close()
            raise
        self.clients.append(client)
        return client

    # -- rooms / cleanup --------------------------------------------------

    def new_room(self, prefix="test"):
        room = "%s-%s" % (prefix, uuid.uuid4().hex[:12])
        self.rooms.append(room)
        return room

    def cleanup(self, *rooms):
        rooms = [r for r in rooms if r]
        if rooms:
            self._delete_rooms(self.db_path, rooms)

    def _delete_rooms(self, path, rooms):
        if not path or not os.path.exists(path):
            return
        try:
            connection = sqlite3.connect(path, timeout=15, isolation_level=None)
        except sqlite3.Error:
            return
        try:
            connection.execute("PRAGMA busy_timeout=15000")
            for room in rooms:
                for table in ("room_notes", "room_removed_agents", "members", "messages"):
                    try:
                        connection.execute(f"DELETE FROM {table} WHERE room = ?", (room,))
                    except sqlite3.Error:
                        pass
                try:
                    connection.execute("DELETE FROM rooms WHERE id = ?", (room,))
                except sqlite3.Error:
                    pass
        finally:
            connection.close()

    # -- teardown ---------------------------------------------------------

    def close(self):
        for client in self.clients:
            try:
                client.close()
            except Exception:
                pass
        self.clients = []
        if self.rooms:
            self._delete_rooms(self.db_path, self.rooms)
            self.rooms = []
        if self.tmpdir and os.path.isdir(self.tmpdir):
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    def describe(self):
        return "server=%r (%s), db=%s (isolated=%s%s), results=%s" % (
            self.argv,
            self.source,
            self.db_path,
            self.isolated,
            ", via %s" % self.isolation_var if self.isolation_var else "",
            self.result_format or "unknown",
        )


def _find_db(root):
    if os.path.isfile(root) and root.endswith(".db"):
        return root
    if not os.path.isdir(root):
        return None
    preferred = os.path.join(root, "board.db")
    if os.path.isfile(preferred):
        return preferred
    hits = sorted(glob.glob(os.path.join(root, "**", "*.db"), recursive=True))
    return hits[0] if hits else None


def _room_present(path, room):
    """True when the room is in that database. Unreadable database counts as present."""
    if not path or not os.path.exists(path):
        return False
    try:
        connection = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True, timeout=10)
    except sqlite3.Error:
        return True
    try:
        row = connection.execute(
            "SELECT 1 FROM messages WHERE room = ? LIMIT 1", (room,)
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return True
    finally:
        connection.close()
