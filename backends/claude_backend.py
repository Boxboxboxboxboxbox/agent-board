"""Claude Agent SDK backend (optional claude-agent-sdk dependency).

Runs Claude Code as an owned agent in the project folder.  Auth is either a
Console API key saved in the Provider manager (or ``ANTHROPIC_API_KEY``) or
the local Claude Code login already completed through Anthropic's own flow
(``claude auth login`` / ``claude setup-token``).  The board never collects
or stores a Claude.ai password or session token.  The SDK is imported lazily
so this module still registers when the package is not installed;
``validate()`` then returns an install hint and the Provider manager offers
an Install button (``pip install claude-agent-sdk``) like the Cursor provider.

Each session id is a UUID generated at spawn time.  The first turn starts a
new session with ``--session-id``; later turns resume it with ``--resume``,
which reads the matching transcript under ``~/.claude/projects``.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.metadata
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .base import (
    AgentHandle,
    ChatSummary,
    ModelInfo,
    RunHandle,
    RunResult,
    StreamMessage,
    Usage,
    assistant_text_message,
    mcp_server_entries,
    usage_total_tokens,
)
from .errors import fail_reason
from .opencode_backend import OpenCodeInstallJob
from .registry import register_backend

SDK_PACKAGE = "claude-agent-sdk"
SDK_MODULE = "claude_agent_sdk"
API_BASE = "https://api.anthropic.com"
API_VERSION = "2023-06-01"
# The CLI ships these model ids; /v1/models replaces them with the live list.
DEFAULT_MODEL = "claude-sonnet-5"
DEFAULT_MODELS: tuple[str, ...] = (
    "claude-sonnet-5",
    "claude-opus-5",
    "claude-haiku-4-5",
)
_AUTH_CACHE_TTL_S = 10.0
_AUTH_CACHE: dict[str, Any] = {"at": 0.0, "ready": False}


class ClaudeApiError(Exception):
    """An Anthropic API request failed (status 0 means network/parse error)."""

    def __init__(self, status: int = 0, message: str = "") -> None:
        self.status = int(status or 0)
        self.message = str(message or "").strip()
        text = f"HTTP {self.status}" if self.status else "request failed"
        if self.message:
            text = f"{text}: {self.message}"
        super().__init__(text)


def detect() -> dict[str, Any]:
    """Whether claude_agent_sdk is importable by this Python, with its version."""
    installed = sys.modules.get(SDK_MODULE) is not None
    if not installed:
        importlib.invalidate_caches()
        try:
            installed = importlib.util.find_spec(SDK_MODULE) is not None
        except (ImportError, ValueError):
            installed = False
    if not installed:
        return {"installed": False, "path": None, "version": None}
    try:
        version = importlib.metadata.version(SDK_PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        version = None
    return {"installed": True, "path": sys.executable, "version": version}


def install_plan() -> dict[str, Any]:
    """pip-install the SDK into the interpreter running the board (the .venv)."""
    return {
        "kind": "pip",
        "command": f"{sys.executable} -m pip install {SDK_PACKAGE}",
        "argv": [sys.executable, "-m", "pip", "install", SDK_PACKAGE],
    }


def install_command() -> str:
    return str(install_plan()["command"])


_INSTALL_LOCK = threading.Lock()
_INSTALL_JOB: OpenCodeInstallJob | None = None


def start_install() -> dict[str, Any]:
    """Start one Claude Agent SDK install; raises RuntimeError while one runs."""
    global _INSTALL_JOB
    with _INSTALL_LOCK:
        if _INSTALL_JOB is not None and _INSTALL_JOB.running:
            raise RuntimeError("a Claude Agent SDK install is already running")
        job = OpenCodeInstallJob(
            plan_fn=install_plan, detect_fn=detect, label="Claude Agent SDK"
        )
        _INSTALL_JOB = job
        return job.start()


def install_status() -> dict[str, Any]:
    job = _INSTALL_JOB
    if job is None:
        info = detect()
        return {
            "running": False,
            "log": "",
            "exit_code": None,
            "installed": info["installed"],
            "version": info["version"],
        }
    return job.snapshot()


def canonical_model(name: Any) -> str:
    return str(name or "").strip()


# Claude models accept a 200k context by default; override per model with
# [providers.claude] context_windows / context_window.
_CONTEXT_FAMILIES: tuple[tuple[tuple[str, ...], int], ...] = (
    (("claude", "sonnet", "opus", "haiku", "fable"), 200_000),
)
# Owned agents run unattended, so tools never stop for a prompt.  Hooks are
# disabled inline so the human's Claude Code hooks (including agent-board's
# own hooks, which match an owned agent by its session id) never run inside an
# owned turn.
PERMISSION_MODE = "bypassPermissions"
INLINE_SETTINGS = json.dumps({"disableAllHooks": True})


def _str_env(env: Any) -> dict[str, str] | None:
    if not isinstance(env, dict):
        return None
    out = {str(key): str(value) for key, value in env.items() if value is not None}
    return out or None


def _claude_mcp_servers(mcp_servers: Any) -> dict[str, Any] | None:
    """Build the Mapping[str, McpServerConfig] ClaudeAgentOptions wants."""
    entries = mcp_server_entries(mcp_servers)
    if not entries:
        return None
    out: dict[str, Any] = {}
    for name, cfg in entries.items():
        if not isinstance(cfg, dict):
            out[name] = cfg
            continue
        command = cfg.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ValueError(f"mcp_servers[{name!r}] needs a command")
        data: dict[str, Any] = {"type": "stdio", "command": command.strip()}
        args = cfg.get("args")
        if isinstance(args, (list, tuple)):
            data["args"] = [str(item) for item in args]
        env = _str_env(
            cfg.get("env") if cfg.get("env") is not None else cfg.get("environment")
        )
        if env:
            data["env"] = env
        out[name] = data
    return out or None


# --------------------------------------------------------------------------- auth / models


def bundled_claude_cli() -> str | None:
    """Path to the Claude Code binary shipped with the SDK, else ``claude`` on PATH."""
    origin = None
    loaded = sys.modules.get(SDK_MODULE)
    if loaded is not None:
        origin = getattr(loaded, "__file__", None)
    if not origin:
        try:
            spec = importlib.util.find_spec(SDK_MODULE)
        except (ImportError, ValueError):
            spec = None
        origin = getattr(spec, "origin", None) if spec else None
    if origin:
        candidate = Path(origin).resolve().parent / "_bundled" / "claude"
        if candidate.is_file():
            return str(candidate)
    return shutil.which("claude")


def subscription_login_ready(*, refresh: bool = False) -> bool:
    """Whether this machine already has a Claude plan login or setup-token.

    Reads only Anthropic's own auth status (or whether ``CLAUDE_CODE_OAUTH_TOKEN``
    is set).  Does not read, return, or store token values.
    """
    if str(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or "").strip():
        return True
    now = time.time()
    if not refresh and now - float(_AUTH_CACHE.get("at") or 0) < _AUTH_CACHE_TTL_S:
        return bool(_AUTH_CACHE.get("ready"))
    ready = False
    cli = bundled_claude_cli()
    if cli:
        env = os.environ.copy()
        env.pop("ANTHROPIC_API_KEY", None)
        env.pop("ANTHROPIC_AUTH_TOKEN", None)
        try:
            proc = subprocess.run(
                [cli, "auth", "status"],
                capture_output=True,
                text=True,
                timeout=8,
                env=env,
                check=False,
            )
            payload = json.loads(proc.stdout or "{}")
            ready = bool(isinstance(payload, dict) and payload.get("loggedIn"))
        except Exception:
            ready = False
    _AUTH_CACHE["at"] = now
    _AUTH_CACHE["ready"] = ready
    return ready


def login_hint() -> str:
    cli = bundled_claude_cli() or "claude"
    return (
        "Claude Pro needs a Claude Code sign-in on this machine.\n"
        "Use Sign in with Claude Code in the Provider manager, or run:\n"
        f"  {cli} auth login --claudeai\n"
        "That login is stored by Claude Code in ~/.claude. The board reads "
        "only whether you are signed in."
    )


def api_key_hint() -> str:
    return (
        "Claude is set to bill a Console API key.\n"
        "Save a Claude Console API key in the Provider manager "
        "(or set ANTHROPIC_API_KEY)."
    )


AUTH_PLAN = "plan"
AUTH_API = "api"


def normalize_auth_mode(value: Any) -> str:
    """Return 'plan', 'api', or '' when the caller did not choose a mode."""
    mode = str(value or "").strip().lower()
    if mode in (AUTH_API, "console", "key"):
        return AUTH_API
    if mode in (AUTH_PLAN, "pro", "subscription"):
        return AUTH_PLAN
    return ""


_LOGIN_LOCK = threading.Lock()
_LOGIN_PROC: subprocess.Popen | None = None
_LOGIN_LOG = ""
_LOGIN_URL = ""
_LOGIN_EXIT: int | None = None
_LOGIN_URL_RE = re.compile(r"https://[^\s]+")


def _login_reader(proc: subprocess.Popen) -> None:
    global _LOGIN_LOG, _LOGIN_URL, _LOGIN_EXIT
    chunks: list[str] = []
    try:
        stream = proc.stdout
        if stream is not None:
            for line in stream:
                chunks.append(line)
                text = "".join(chunks)[-4000:]
                match = _LOGIN_URL_RE.search(text)
                with _LOGIN_LOCK:
                    _LOGIN_LOG = text
                    if match and not _LOGIN_URL:
                        _LOGIN_URL = match.group(0).rstrip(").,]")
    except Exception:
        pass
    code = proc.wait()
    with _LOGIN_LOCK:
        _LOGIN_EXIT = int(code)
        _AUTH_CACHE["at"] = 0.0


def start_login() -> dict[str, Any]:
    """Start Anthropic's own Claude Code subscription login. Does not collect credentials."""
    global _LOGIN_PROC, _LOGIN_LOG, _LOGIN_URL, _LOGIN_EXIT
    if subscription_login_ready(refresh=True):
        return login_status()
    cli = bundled_claude_cli()
    if not cli:
        raise RuntimeError("Claude Code is not installed. Install the Claude Agent SDK first.")
    with _LOGIN_LOCK:
        if _LOGIN_PROC is not None and _LOGIN_PROC.poll() is None:
            raise RuntimeError("a Claude Code sign-in is already running")
        env = os.environ.copy()
        env.pop("ANTHROPIC_API_KEY", None)
        env.pop("ANTHROPIC_AUTH_TOKEN", None)
        try:
            proc = subprocess.Popen(
                [cli, "auth", "login", "--claudeai"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
                start_new_session=True,
            )
        except OSError as exc:
            raise RuntimeError(f"could not start Claude Code sign-in: {exc}") from None
        _LOGIN_PROC = proc
        _LOGIN_LOG = ""
        _LOGIN_URL = ""
        _LOGIN_EXIT = None
    threading.Thread(target=_login_reader, args=(proc,), name="claude-login", daemon=True).start()
    return login_status()


def login_status() -> dict[str, Any]:
    """Public sign-in status. Never includes tokens or the raw login log."""
    with _LOGIN_LOCK:
        proc = _LOGIN_PROC
        running = bool(proc is not None and proc.poll() is None)
        url = _LOGIN_URL if running else ""
        exit_code = None if running else _LOGIN_EXIT
    logged_in = subscription_login_ready(refresh=not running)
    if logged_in:
        message = "Signed in to Claude Code. Pro plan usage is ready."
    elif running:
        message = "Finish signing in with Anthropic in the browser."
    elif exit_code not in (None, 0):
        message = "Claude Code sign-in did not finish. Try Sign in again."
    else:
        message = "Not signed in to Claude Code."
    return {
        "running": running,
        "logged_in": logged_in,
        "url": url,
        "exit_code": exit_code,
        "message": message,
    }


# --------------------------------------------------------------------------- API key check / models


def _anthropic_get(api_key: str, path: str, *, timeout: float = 15.0) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{API_BASE}{path}",
        headers={
            "x-api-key": api_key,
            "anthropic-version": API_VERSION,
            "accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        message = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            payload = None
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                message = str(err.get("message") or err.get("type") or "")
            elif isinstance(err, str):
                message = err
        raise ClaudeApiError(exc.code, message or str(exc.reason or "")) from None
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise ClaudeApiError(0, str(reason)) from None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (TypeError, ValueError):
        raise ClaudeApiError(0, "invalid JSON from the Claude API") from None
    return payload if isinstance(payload, dict) else {}


def fetch_models(api_key: str, *, limit: int = 1000) -> list[dict[str, Any]]:
    """Live Claude model list from the Anthropic Models API."""
    payload = _anthropic_get(api_key, f"/v1/models?limit={int(limit)}")
    rows = payload.get("data")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _iso_from_ms(value: Any) -> str | None:
    try:
        stamp = float(value) / 1000.0
    except (TypeError, ValueError):
        return None
    try:
        return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _block_text(value: Any) -> str:
    """Flatten a ToolResultBlock content value (string or content blocks)."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "content", "message", "output"):
            found = _block_text(value.get(key))
            if found:
                return found
        return ""
    if isinstance(value, (list, tuple)):
        parts: list[str] = []
        for item in value:
            text = _block_text(item)
            if text:
                parts.append(text)
        return "".join(parts)
    if value is None:
        return ""
    return str(value)


# --------------------------------------------------------------------------- runs


_END = object()
_LIVE_LOCK = threading.Lock()
_LIVE_RUNS: dict[str, set["_ClaudeRun"]] = {}


def _register_live(run: "_ClaudeRun") -> None:
    with _LIVE_LOCK:
        _LIVE_RUNS.setdefault(run.session_id, set()).add(run)


def _unregister_live(run: "_ClaudeRun") -> None:
    with _LIVE_LOCK:
        runs = _LIVE_RUNS.get(run.session_id)
        if runs is None:
            return
        runs.discard(run)
        if not runs:
            _LIVE_RUNS.pop(run.session_id, None)


def _int_value(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _claude_usage(raw: Any, context_limit: int | None) -> Usage | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        total = usage_total_tokens(raw)
        if total <= 0:
            return None
        return Usage(total_tokens=total, context_limit=context_limit)
    input_tokens = _int_value(raw.get("input_tokens"))
    output_tokens = _int_value(raw.get("output_tokens"))
    cache_create = _int_value(raw.get("cache_creation_input_tokens"))
    cache_read = _int_value(raw.get("cache_read_input_tokens"))
    total = input_tokens + output_tokens + cache_create + cache_read
    if total <= 0:
        total = usage_total_tokens(raw)
    if total <= 0:
        return None
    context_tokens = input_tokens + cache_create + cache_read
    return Usage(
        total_tokens=total,
        input_tokens=input_tokens or None,
        output_tokens=output_tokens or None,
        context_tokens=context_tokens or None,
        context_limit=context_limit,
    )


def _exception_detail(exc: BaseException) -> str:
    detail = fail_reason(exc)
    if detail in ("", "error"):
        detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    stderr = getattr(exc, "stderr", None)
    if isinstance(stderr, str) and stderr.strip():
        line = stderr.strip().splitlines()[-1].strip()
        if line and line not in detail:
            detail = f"{detail} ({line[:160]})"
    return detail[:400]


class _ClaudeRun:
    """One Claude turn driven on a worker thread with asyncio.run()."""

    def __init__(
        self,
        options: Any,
        prompt: str,
        *,
        session_id: str,
        context_limit: int | None = None,
        owned_by: "ClaudeBackend | None" = None,
        on_result: Callable[[str], None] | None = None,
    ) -> None:
        self._options = options
        self._prompt = prompt
        self.session_id = session_id
        self._context_limit = context_limit
        self._owned_by = owned_by
        self._on_result = on_result
        self.id = f"claude-{uuid.uuid4().hex[:8]}"
        self._queue: queue.Queue[Any] = queue.Queue()
        self._done = threading.Event()
        self._cancel_requested = threading.Event()
        self._client_lock = threading.Lock()
        self._client: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._result: RunResult | None = None
        self._final: tuple[str, str] | None = None
        self._usage: Usage | None = None
        self._text_parts: list[str] = []
        self._tool_names: dict[str, str] = {}
        self._tool_args: dict[str, dict[str, Any]] = {}
        self._error = ""
        self._thread = threading.Thread(
            target=self._run,
            name=f"claude-run-{self.session_id[:8] or 'new'}",
            daemon=True,
        )
        _register_live(self)
        if owned_by is not None:
            owned_by._runs.add(self)
        self._thread.start()

    # -- RunHandle interface ---------------------------------------------

    @property
    def status(self) -> str:
        return self._result.status if self._result is not None else "running"

    @property
    def total_tokens(self) -> int:
        return self._usage.total_tokens if self._usage is not None else 0

    def messages(self) -> Iterator[Any]:
        while True:
            item = self._queue.get()
            if item is _END:
                return
            yield item

    def wait(self) -> RunResult:
        self._done.wait()
        assert self._result is not None
        return self._result

    def cancel(self) -> None:
        self._cancel_requested.set()
        with self._client_lock:
            client = self._client
            loop = self._loop
        if client is None or loop is None or not loop.is_running():
            return

        async def _interrupt() -> None:
            try:
                await client.interrupt()
            except Exception:
                try:
                    await client.disconnect()
                except Exception:
                    pass

        try:
            asyncio.run_coroutine_threadsafe(_interrupt(), loop)
        except Exception:
            pass

    def text(self) -> str:
        return "".join(self._text_parts)

    # -- worker ----------------------------------------------------------

    def _emit(self, item: Any) -> None:
        self._queue.put(item)

    def _run(self) -> None:
        try:
            asyncio.run(self._drive())
        except Exception as exc:
            if self._final is None:
                self._final = ("error", _exception_detail(exc))
        finally:
            if self._cancel_requested.is_set():
                self._final = ("cancelled", "")
            elif self._final is None:
                self._final = ("error", "Claude run ended without a result")
            self._complete()

    async def _drive(self) -> None:
        from claude_agent_sdk import ClaudeSDKClient

        client = ClaudeSDKClient(options=self._options)
        self._loop = asyncio.get_running_loop()
        with self._client_lock:
            self._client = client
        try:
            await client.connect()
            if self._cancel_requested.is_set():
                self._final = ("cancelled", "")
                return
            await client.query(self._prompt)
            if self._cancel_requested.is_set():
                self._final = ("cancelled", "")
                return
            async for message in client.receive_response():
                self._handle_message(message)
                if self._final is not None:
                    break
        finally:
            with self._client_lock:
                self._client = None
            try:
                await client.disconnect()
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    def _complete(self) -> None:
        status, detail = self._final or ("finished", "")
        if status == "error":
            self._error = detail or "error"
        status_message = StreamMessage(
            type="status",
            status=status,
            text=self._error if status == "error" else None,
        )
        self._emit(status_message)
        result = RunResult(status=status, usage=self._usage)
        if status == "error":
            setattr(result, "error_message", self._error)
        self._result = result
        self._done.set()
        self._emit(_END)
        _unregister_live(self)
        if self._owned_by is not None:
            self._owned_by._runs.discard(self)

    # -- SDK messages ----------------------------------------------------

    def _handle_message(self, message: Any) -> None:
        kind = type(message).__name__
        if kind == "AssistantMessage":
            self._handle_assistant(message)
        elif kind == "UserMessage":
            self._handle_user(message)
        elif kind == "ResultMessage":
            self._handle_result(message)
        elif kind == "SystemMessage":
            data = getattr(message, "data", None)
            if isinstance(data, dict):
                session_id = data.get("session_id")
                if isinstance(session_id, str) and session_id:
                    self.id = session_id

    def _handle_assistant(self, message: Any) -> None:
        error = getattr(message, "error", None)
        if isinstance(error, str) and error.strip():
            label = error.strip().replace("_", " ")
            detail = fail_reason({"message": label})
            if detail in ("", "error"):
                detail = label
            if self._cancel_requested.is_set():
                return
            self._emit(StreamMessage(type="status", status="error", text=detail))
        content = getattr(message, "content", None)
        if not isinstance(content, (list, tuple)):
            return
        for block in content:
            thinking = getattr(block, "thinking", None)
            if isinstance(thinking, str):
                if thinking:
                    self._emit(StreamMessage(type="thinking", text=thinking))
                continue
            tool_use_id = getattr(block, "tool_use_id", None)
            if isinstance(tool_use_id, str) and tool_use_id:
                self._emit_tool_result(block, tool_use_id)
                continue
            tool_name = getattr(block, "name", None)
            tool_input = getattr(block, "input", None)
            block_id = getattr(block, "id", None)
            if isinstance(tool_name, str) and isinstance(tool_input, dict) and isinstance(block_id, str):
                self._tool_names[block_id] = tool_name
                self._tool_args[block_id] = dict(tool_input)
                self._emit(
                    StreamMessage(
                        type="tool_call",
                        name=tool_name,
                        call_id=block_id,
                        args=dict(tool_input),
                        status="running",
                    )
                )
                continue
            text = getattr(block, "text", None)
            if isinstance(text, str) and text:
                self._text_parts.append(text)
                item = assistant_text_message(text)
                item.text = text
                self._emit(item)

    def _handle_user(self, message: Any) -> None:
        content = getattr(message, "content", None)
        if not isinstance(content, (list, tuple)):
            return
        for block in content:
            tool_use_id = getattr(block, "tool_use_id", None)
            if isinstance(tool_use_id, str) and tool_use_id:
                self._emit_tool_result(block, tool_use_id)

    def _emit_tool_result(self, block: Any, tool_use_id: str) -> None:
        is_error = bool(getattr(block, "is_error", False))
        name = self._tool_names.get(tool_use_id, "tool")
        args = dict(self._tool_args.get(tool_use_id) or {})
        self._emit(
            StreamMessage(
                type="tool_call",
                name=name,
                call_id=tool_use_id,
                args=args,
                status="failed" if is_error else "completed",
                result=_block_text(getattr(block, "content", None)),
            )
        )

    def _handle_result(self, message: Any) -> None:
        session_id = getattr(message, "session_id", None)
        if isinstance(session_id, str) and session_id:
            self.id = session_id
        usage = _claude_usage(getattr(message, "usage", None), self._context_limit)
        if usage is not None:
            self._usage = usage
            self._emit(StreamMessage(type="usage", usage=usage))
        subtype = str(getattr(message, "subtype", "") or "").strip()
        is_error = bool(getattr(message, "is_error", False)) or subtype.startswith("error")
        if is_error:
            self._final = ("error", self._error_detail(message, subtype))
            return
        self._final = ("finished", "")
        if self._on_result is not None:
            try:
                self._on_result(self.session_id)
            except Exception:
                pass

    def _error_detail(self, message: Any, subtype: str) -> str:
        raw = getattr(message, "result", None)
        errors = getattr(message, "errors", None)
        parts: list[str] = []
        if isinstance(raw, str) and raw.strip():
            parts.append(raw.strip())
        if isinstance(errors, (list, tuple)):
            parts.extend(str(item).strip() for item in errors if str(item).strip())
        if parts:
            detail = fail_reason({"message": " ".join(parts)})
            if detail not in ("", "error"):
                return detail
        label = subtype[6:] if subtype.startswith("error_") else subtype
        label = label.replace("_", " ").strip()
        return fail_reason({"message": label}) if label else "error"


# --------------------------------------------------------------------------- agent handle


class _ClaudeAgent:
    def __init__(
        self,
        backend: "ClaudeBackend",
        *,
        cwd: str,
        agent_id: str,
        model: str,
        mcp_servers: Any,
        credentials: Any,
    ) -> None:
        self._backend = backend
        self.agent_id = agent_id
        self._cwd = cwd
        self._model = model
        self._mcp_servers = mcp_servers
        self._credentials = credentials

    def send(
        self,
        prompt: str,
        *,
        model: str | None = None,
        on_delta: Callable[[Any], Any] | None = None,
    ) -> RunHandle:
        del on_delta
        model_id = canonical_model(model) or self._model or self._backend._model
        resume = self._backend._session_exists(self._cwd, self.agent_id)
        options = self._backend._options(
            cwd=self._cwd,
            model=model_id,
            mcp_servers=self._mcp_servers,
            credentials=self._credentials,
            session_id=None if resume else self.agent_id,
            resume=self.agent_id if resume else None,
        )
        return _ClaudeRun(
            options,
            str(prompt),
            session_id=self.agent_id,
            context_limit=self._backend.context_limit(model_id),
            owned_by=self._backend,
            on_result=self._backend._mark_started,
        )

    def list_messages(self) -> list[Any]:
        return []

    def close(self) -> None:
        self._backend._cancel_session(self.agent_id)


@register_backend("claude")
class ClaudeBackend:
    id = "claude"
    label = "Claude"
    credential_fields = [
        {"name": "api_key", "label": "Claude Console API key", "required": False},
    ]

    def __init__(self) -> None:
        self._api_key = ""
        self._auth_mode = ""
        self._model = DEFAULT_MODEL
        self._cwd = ""
        self._no_settings = False
        # Model → context window overrides from config (bypass the family table).
        self._context_windows: dict[str, int] = {}
        self._context_window: int | None = None
        self._mcp_servers: Any = None
        self._started: set[str] = set()
        self._runs: "weakref.WeakSet[_ClaudeRun]" = weakref.WeakSet()

    def configure(self, settings: dict[str, Any]) -> None:
        key = settings.get("api_key") or settings.get("api-key")
        nested = settings.get("credentials")
        if not key and isinstance(nested, dict):
            key = nested.get("api_key") or nested.get("api-key")
        if not key:
            key = os.environ.get("ANTHROPIC_API_KEY")
        if isinstance(key, str) and key.strip():
            self._api_key = key.strip()
        mode = normalize_auth_mode(settings.get("auth_mode"))
        if mode:
            self._auth_mode = mode
        model = settings.get("model")
        if isinstance(model, str) and model.strip():
            self._model = canonical_model(model)
        windows = settings.get("context_windows") or settings.get("context-windows")
        if isinstance(windows, dict):
            for name, value in windows.items():
                try:
                    limit = int(value)
                except (TypeError, ValueError):
                    continue
                if str(name).strip() and limit > 0:
                    self._context_windows[str(name).strip().lower()] = limit
        scalar = settings.get("context_window") or settings.get("context-window")
        try:
            window = int(scalar) if scalar is not None else 0
        except (TypeError, ValueError):
            window = 0
        self._context_window = window if window > 0 else None
        servers = settings.get("mcp_servers")
        if servers is not None:
            self._mcp_servers = servers

    def context_limit(self, model: str | None = None) -> int | None:
        """Best-effort context window for a Claude model (None when unknown)."""
        mid = str(model or self._model or "").strip().lower()
        base = mid.split("[", 1)[0].strip()
        if base in self._context_windows:
            return self._context_windows[base]
        for needles, limit in _CONTEXT_FAMILIES:
            if any(needle in base for needle in needles):
                return limit
        return self._context_window

    def _resolve_api_key(self, credentials: Any = None) -> str:
        if isinstance(credentials, dict):
            for name in ("api_key", "api-key"):
                value = credentials.get(name)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        if self._api_key:
            return self._api_key
        env = os.environ.get("ANTHROPIC_API_KEY")
        return env.strip() if env and env.strip() else ""

    def validate(self, credentials: Any = None) -> str | None:
        try:
            import claude_agent_sdk  # noqa: F401
        except ImportError:
            return "pip install claude-agent-sdk to use the Claude provider"
        api_key = "" if self._auth_mode == AUTH_PLAN else self._resolve_api_key(credentials)
        if self._auth_mode == AUTH_PLAN or (not self._auth_mode and not api_key):
            if subscription_login_ready():
                return None
            return login_hint()
        if not api_key:
            return api_key_hint()
        try:
            fetch_models(api_key, limit=1)
        except ClaudeApiError as exc:
            if exc.status in {401, 403}:
                return (
                    "Claude rejected the API key — it is invalid or expired.\n"
                    "Update the Claude Console API key in the Provider manager "
                    "(or ANTHROPIC_API_KEY) with a key from "
                    "https://console.anthropic.com/settings/keys"
                )
            return f"could not verify Claude API key: {exc}"
        return None

    def default_model(self) -> str:
        return self._model

    @property
    def api_key(self) -> str:
        return self._api_key

    def connect(self, cwd: str, *, no_settings: bool = False) -> None:
        self._no_settings = no_settings
        self._cwd = os.path.abspath(cwd)

    def close(self) -> None:
        for run in list(self._runs):
            try:
                run.cancel()
            except Exception:
                pass
        self._runs.clear()

    def set_cwd(self, cwd: str) -> None:
        self._cwd = os.path.abspath(cwd)

    def _mark_started(self, agent_id: str) -> None:
        if agent_id:
            self._started.add(agent_id)

    def _session_exists(self, cwd: str, agent_id: str) -> bool:
        if not agent_id:
            return False
        if agent_id in self._started:
            return True
        try:
            import claude_agent_sdk

            sessions = claude_agent_sdk.list_sessions(
                directory=os.path.abspath(cwd) if cwd else (self._cwd or os.getcwd())
            )
        except Exception:
            return False
        found = any(
            str(getattr(session, "session_id", "") or "") == agent_id
            for session in (sessions or [])
        )
        if found:
            self._started.add(agent_id)
        return found

    def _cancel_session(self, agent_id: str) -> int:
        with _LIVE_LOCK:
            runs = list(_LIVE_RUNS.get(agent_id, ()))
        for run in runs:
            try:
                run.cancel()
            except Exception:
                pass
        return len(runs)

    def _options(
        self,
        *,
        cwd: str,
        model: str = "",
        mcp_servers: Any = None,
        credentials: Any = None,
        session_id: str | None = None,
        resume: str | None = None,
    ) -> Any:
        from claude_agent_sdk import ClaudeAgentOptions

        api_key = "" if self._auth_mode == AUTH_PLAN else self._resolve_api_key(credentials)
        env: dict[str, str] = {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        if api_key:
            env["ANTHROPIC_API_KEY"] = api_key
        else:
            # An inherited Console key would override the local Claude login
            # and bill the API instead of the Pro plan.
            env["ANTHROPIC_API_KEY"] = ""
        options_kwargs: dict[str, Any] = {
            "model": canonical_model(model) or self._model or None,
            "cwd": os.path.abspath(cwd) if cwd else (self._cwd or os.getcwd()),
            "env": env,
            "permission_mode": PERMISSION_MODE,
            "settings": INLINE_SETTINGS,
            # Project settings (CLAUDE.md, project config) only: the human's
            # user-level Claude Code hooks and env stay out of owned agents.
            "setting_sources": None if self._no_settings else ["project"],
        }
        resolved = _claude_mcp_servers(
            mcp_servers if mcp_servers is not None else self._mcp_servers
        )
        if resolved:
            options_kwargs["mcp_servers"] = resolved
        if resume:
            options_kwargs["resume"] = resume
        elif session_id:
            options_kwargs["session_id"] = session_id
        return ClaudeAgentOptions(**options_kwargs)

    def list_chats(self, cwd: str, *, include_archived: bool = False) -> list[ChatSummary]:
        try:
            import claude_agent_sdk

            sessions = claude_agent_sdk.list_sessions(
                directory=os.path.abspath(cwd) if cwd else (self._cwd or os.getcwd())
            )
        except Exception:
            return []
        out: list[ChatSummary] = []
        for session in sessions or []:
            if not include_archived and str(getattr(session, "tag", "") or "") == "__hidden":
                continue
            session_id = str(getattr(session, "session_id", "") or "")
            if not session_id:
                continue
            summary = getattr(session, "summary", None)
            title = getattr(session, "custom_title", None) or summary
            out.append(
                ChatSummary(
                    agent_id=session_id,
                    name=str(title) if title else None,
                    summary=str(summary) if summary else None,
                    status=None,
                    last_modified=_iso_from_ms(getattr(session, "last_modified", None)),
                    created_at=_iso_from_ms(getattr(session, "created_at", None)),
                    archived=False,
                )
            )
        return out

    def list_models(self) -> list[ModelInfo]:
        api_key = "" if self._auth_mode == AUTH_PLAN else self._resolve_api_key()
        if not api_key:
            return [
                ModelInfo(
                    id=mid,
                    display_name=mid,
                    context_limit=self.context_limit(mid),
                )
                for mid in DEFAULT_MODELS
            ]
        try:
            rows = fetch_models(api_key)
        except ClaudeApiError:
            return []
        out: list[ModelInfo] = []
        for row in rows:
            mid = str(row.get("id") or "").strip()
            if not mid:
                continue
            display = str(row.get("display_name") or "").strip() or mid
            out.append(
                ModelInfo(
                    id=mid,
                    display_name=display,
                    context_limit=self.context_limit(mid),
                )
            )
        return out

    def create(
        self,
        cwd: str,
        *,
        name: str | None = None,
        model: str,
        mcp_servers: Any = None,
        credentials: Any = None,
    ) -> AgentHandle:
        del name
        target = os.path.abspath(cwd) if cwd else self._cwd
        if target:
            self.connect(target, no_settings=self._no_settings)
        servers = mcp_servers if mcp_servers is not None else self._mcp_servers
        if servers is not None:
            _claude_mcp_servers(servers)  # fail fast on a bad entry
        agent_id = str(uuid.uuid4())
        return _ClaudeAgent(
            self,
            cwd=target,
            agent_id=agent_id,
            model=canonical_model(model) or self._model,
            mcp_servers=mcp_servers,
            credentials=credentials,
        )

    def resume(
        self,
        cwd: str,
        agent_id: str,
        *,
        model: str,
        mcp_servers: Any = None,
        credentials: Any = None,
    ) -> AgentHandle:
        session_id = str(agent_id or "").strip()
        if not session_id:
            raise ValueError("Claude session id is required to resume")
        target = os.path.abspath(cwd) if cwd else self._cwd
        if target:
            self.connect(target, no_settings=self._no_settings)
        servers = mcp_servers if mcp_servers is not None else self._mcp_servers
        if servers is not None:
            _claude_mcp_servers(servers)  # fail fast on a bad entry
        return _ClaudeAgent(
            self,
            cwd=target,
            agent_id=session_id,
            model=canonical_model(model) or self._model,
            mcp_servers=mcp_servers,
            credentials=credentials,
        )

    def delete(self, cwd: str, agent_id: str) -> None:
        try:
            import claude_agent_sdk

            claude_agent_sdk.delete_session(
                agent_id,
                directory=os.path.abspath(cwd) if cwd else (self._cwd or None),
            )
        except FileNotFoundError:
            pass
        except ValueError:
            pass
        self._started.discard(agent_id)

    def cancel_runs(self, cwd: str, agent_id: str) -> int:
        del cwd
        return self._cancel_session(agent_id)

    def supports_cursor_import(self) -> bool:
        return False
