"""OpenCode backend — Desktop service API (`/api` + basic auth) and classic `opencode serve`.

Ported from LarpIDE; uses only the Python standard library.
"""

from __future__ import annotations

import base64
import copy
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlparse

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
from .registry import register_backend

DEFAULT_OPENCODE_URL = "http://127.0.0.1:49374"
DEFAULT_OPENCODE_MODEL = "opencode/deepseek-v4.1-flash-free"
_SERVICE_JSON = Path.home() / ".config" / "opencode" / "service.json"
_DESKTOP_LOG_ROOT = Path.home() / ".config" / "ai.opencode.desktop" / "logs"
_DESKTOP_CLI_ROOT = Path.home() / ".config" / "ai.opencode.desktop" / "cli"
OPENCODE_VERSION_TIMEOUT = 5.0
INSTALL_URL = "https://opencode.ai/install"
INSTALL_NPM_COMMAND = ("npm", "install", "-g", "opencode-ai")


def _parse_cli_version(text: str) -> str | None:
    for line in (text or "").splitlines():
        value = line.strip()
        if not value:
            continue
        if value.lower().startswith("opencode"):
            value = value[len("opencode"):].strip()
        if value.startswith("v") and len(value) > 1 and value[1].isdigit():
            value = value[1:]
        if value:
            return value
    return None


def _cli_version(path: str) -> str | None:
    try:
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=OPENCODE_VERSION_TIMEOUT,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if getattr(proc, "returncode", 1) != 0:
        return None
    return _parse_cli_version(getattr(proc, "stdout", "") or getattr(proc, "stderr", ""))


def _version_key(version: str | None) -> tuple[int, ...]:
    if not version:
        return (-1,)
    parts = []
    for piece in re.split(r"[.\-+]", version):
        if not piece.isdigit():
            break
        parts.append(int(piece))
    return tuple(parts) or (-1,)


def _desktop_cli_paths() -> list[str]:
    if not _DESKTOP_CLI_ROOT.is_dir():
        return []
    return [str(path) for path in _DESKTOP_CLI_ROOT.glob("*/opencode-cli") if path.is_file()]


def detect() -> dict[str, Any]:
    """Find the newest OpenCode CLI (PATH or OpenCode Desktop's bundled one).

    The newest wins because OpenCode's local database only moves forward: an
    older CLI cannot open a database a newer one has migrated.
    """
    candidates = []
    on_path = shutil.which("opencode")
    if on_path:
        candidates.append(on_path)
    candidates.extend(path for path in _desktop_cli_paths() if path not in candidates)
    if not candidates:
        return {"installed": False, "path": None, "version": None}
    best_path, best_version = candidates[0], _cli_version(candidates[0])
    for path in candidates[1:]:
        version = _cli_version(path)
        if _version_key(version) > _version_key(best_version):
            best_path, best_version = path, version
    return {"installed": True, "path": best_path, "version": best_version}


def install_plan() -> dict[str, Any]:
    """Return the install path chosen by decision #249 without running it."""
    npm = shutil.which("npm")
    if npm:
        return {
            "kind": "npm",
            "command": "npm install -g opencode-ai",
            "argv": [npm, "install", "-g", "opencode-ai"],
        }
    bash = shutil.which("bash") or "bash"
    return {
        "kind": "installer",
        "command": (
            f"download {INSTALL_URL} to a temporary file, then run it with bash"
        ),
        "url": INSTALL_URL,
        "bash": bash,
    }


def install_command() -> str:
    return str(install_plan().get("command") or "")


def _download_to_temp(url: str) -> str:
    path = ""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "agent-board"})
        with urllib.request.urlopen(request, timeout=60) as response:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix="opencode-install-", suffix=".sh", delete=False
            ) as handle:
                path = handle.name
                shutil.copyfileobj(response, handle)
        return path
    except Exception:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
        raise


class OpenCodeInstallJob:
    """One OpenCode install subprocess (npm or official installer) with a log."""

    def __init__(
        self,
        *,
        popen: Any = None,
        detect_fn: Callable[[], dict[str, Any]] | None = None,
        download: Callable[[str], str] | None = None,
        plan_fn: Callable[[], dict[str, Any]] | None = None,
        label: str = "OpenCode",
    ) -> None:
        self.label = label
        self._popen = popen or subprocess.Popen
        self._detect_fn = detect_fn
        self._download = download or _download_to_temp
        self._plan_fn = plan_fn
        self._lock = threading.Lock()
        self.running = False
        self.log = ""
        self.exit_code: int | None = None
        self.command = ""
        self._plan: dict[str, Any] = {}
        self._proc: Any = None
        self._thread: threading.Thread | None = None
        self._tempfiles: list[str] = []
        self._detected: dict[str, Any] | None = None

    def _append(self, line: str) -> None:
        with self._lock:
            self.log += line + "\n"

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self.running:
                raise RuntimeError(f"an {self.label} install is already running")
            plan = (self._plan_fn or install_plan)()
            self.running = True
            self.log = ""
            self.exit_code = None
            self._detected = None
            self._tempfiles = []
            self._proc = None
            self._plan = plan
            self.command = str(plan.get("command") or "")
        self._thread = threading.Thread(
            target=self._run, name=f"{self.label.lower().replace(' ', '-')}-install", daemon=True
        )
        self._thread.start()
        return self.snapshot()

    def _run(self) -> None:
        try:
            plan = self._plan
            if plan.get("kind") == "installer":
                url = str(plan.get("url") or INSTALL_URL)
                self._append(f"downloading {url} ...")
                temp_path = self._download(url)
                with self._lock:
                    self._tempfiles.append(temp_path)
                self._append(f"downloaded installer to {temp_path}")
                bash = str(plan.get("bash") or "bash")
                if bash == "bash":
                    resolved = shutil.which("bash")
                    if not resolved:
                        raise RuntimeError(
                            "bash is required for the official OpenCode installer"
                        )
                    bash = resolved
                argv = [bash, temp_path]
            else:
                argv = [str(item) for item in plan.get("argv") or []]
                if not argv:
                    raise RuntimeError(f"no {self.label} install command was selected")
            self._append("$ " + " ".join(argv))
            proc = self._popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                shell=False,
            )
            with self._lock:
                self._proc = proc
            stdout = getattr(proc, "stdout", None)
            if stdout is not None:
                for line in stdout:
                    self._append(str(line).rstrip("\r\n"))
            code = proc.wait()
            with self._lock:
                self.exit_code = int(code) if code is not None else 1
            if self.exit_code != 0:
                self._append(f"install command exited with code {self.exit_code}")
                lowered = self.log.lower()
                if self._plan.get("kind") == "npm" and (
                    "eacces" in lowered or "permission denied" in lowered
                ):
                    self._append(
                        "the global npm prefix is not writable; configure a user-level "
                        "npm prefix and retry (sudo is not used)"
                    )
        except BaseException as exc:  # noqa: BLE001 - job must always finish
            self._append(f"install failed: {type(exc).__name__}: {exc}")
            with self._lock:
                if self.exit_code is None:
                    self.exit_code = 1
        finally:
            with self._lock:
                tempfiles = list(self._tempfiles)
                self._tempfiles = []
            for path in tempfiles:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            try:
                info = (self._detect_fn or detect)()
            except Exception:  # noqa: BLE001
                info = {"installed": False, "path": None, "version": None}
            with self._lock:
                self._detected = info
                self.running = False

    def wait(self, timeout: float | None = None) -> dict[str, Any]:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            running = self.running
            log = self.log
            exit_code = self.exit_code
            detected = self._detected
        if detected is None:
            if not running:
                try:
                    detected = (self._detect_fn or detect)()
                except Exception:  # noqa: BLE001
                    detected = {"installed": False, "path": None, "version": None}
                with self._lock:
                    self._detected = detected
            else:
                detected = {"installed": None, "path": None, "version": None}
        installed = detected.get("installed")
        return {
            "running": running,
            "log": log,
            "exit_code": exit_code,
            "installed": bool(installed) if installed is not None else None,
            "version": detected.get("version"),
        }


_INSTALL_LOCK = threading.Lock()
_INSTALL_JOB: OpenCodeInstallJob | None = None


def start_install() -> dict[str, Any]:
    """Start one OpenCode install; raises RuntimeError while one is running."""
    global _INSTALL_JOB
    with _INSTALL_LOCK:
        if _INSTALL_JOB is not None and _INSTALL_JOB.running:
            raise RuntimeError("an OpenCode install is already running")
        job = OpenCodeInstallJob()
        _INSTALL_JOB = job
        return job.start()


def install_status() -> dict[str, Any]:
    """Current install job status; re-detects OpenCode before/after a job."""
    job = _INSTALL_JOB
    if job is None:
        info = detect()
        return {
            "running": False,
            "log": "",
            "exit_code": None,
            "installed": info.get("installed"),
            "version": info.get("version"),
        }
    return job.snapshot()


def _load_service_password() -> str | None:
    try:
        data = json.loads(_SERVICE_JSON.read_text(encoding="utf-8"))
    except Exception:
        return None
    pw = data.get("password") if isinstance(data, dict) else None
    return str(pw) if isinstance(pw, str) and pw.strip() else None


def _discover_desktop_url() -> str | None:
    """Parse OpenCode Desktop's latest main.log for the live service URL."""
    if not _DESKTOP_LOG_ROOT.is_dir():
        return None
    logs = sorted(
        _DESKTOP_LOG_ROOT.glob("*/main.log"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    pat = re.compile(r"url:\s*'(https?://127\.0\.0\.1:\d+)'")
    for path in logs[:5]:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        matches = pat.findall(text)
        if matches:
            return matches[-1]
    return None


def _iso_ms(ms: Any) -> str | None:
    if ms is None:
        return None
    try:
        value = float(ms)
    except (TypeError, ValueError):
        return str(ms) if ms else None
    if value > 1e12:
        value /= 1000.0
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))
    except Exception:
        return None


def _unwrap(payload: Any) -> Any:
    """Desktop API wraps most bodies as `{data: ...}`."""
    if isinstance(payload, dict) and "data" in payload and len(payload) <= 3:
        return payload.get("data")
    return payload


def _parse_model_ref(model: str | None) -> dict[str, str] | None:
    """Accept `provider/id`, bare id, or leave unresolved for name lookup."""
    if not model or not str(model).strip():
        return None
    text = str(model).strip()
    if "/" in text:
        provider, _, mid = text.partition("/")
        provider, mid = provider.strip(), mid.strip()
        if provider and mid:
            return {"providerID": provider, "id": mid}
    # Bare slug — assume opencode cloud provider (Desktop default).
    if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,128}", text):
        return {"providerID": "opencode", "id": text}
    return None


def _context_limit(row: Any) -> int | None:
    """Read `limit.context` from a model row (desktop or classic shape)."""
    if not isinstance(row, dict):
        return None
    limit = row.get("limit")
    if not isinstance(limit, dict):
        return None
    for key in ("context", "input", "total"):
        value = limit.get(key)
        try:
            size = int(value)
        except (TypeError, ValueError):
            continue
        if size > 0:
            return size
    return None


def _step_context_tokens(tokens: Any) -> int:
    """Context fill for one step: input + cache read/write + output."""
    if not isinstance(tokens, dict):
        return 0

    def _int(value: Any) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    return (
        _int(tokens.get("input"))
        + _int(cache.get("read"))
        + _int(cache.get("write"))
        + _int(tokens.get("output"))
    )


def _int_or_zero(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _usage_field(usage: Any, key: str) -> Any:
    if isinstance(usage, dict):
        return usage.get(key)
    return getattr(usage, key, None)


def _str_env(env: Any) -> dict[str, str]:
    if not isinstance(env, dict):
        return {}
    return {str(key): str(value) for key, value in env.items() if value is not None}


def _opencode_mcp_config(name: str, cfg: Any, *, flavor: str) -> dict[str, Any]:
    """Build the local MCP config for a runtime add endpoint."""
    if not isinstance(cfg, dict):
        raise ValueError(f"mcp_servers[{name!r}] needs a command")
    command = cfg.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ValueError(f"mcp_servers[{name!r}] needs a command")
    args = cfg.get("args")
    argv = [command.strip()]
    if isinstance(args, (list, tuple)):
        argv.extend(str(item) for item in args)
    elif args is not None:
        raise ValueError(f"mcp_servers[{name!r}] args must be a list")
    env = _str_env(cfg.get("env") if cfg.get("env") is not None else cfg.get("environment"))
    data: dict[str, Any] = {"type": "local", "command": argv}
    if env:
        data["environment"] = env
    if flavor == "desktop":
        # v2 defaults to Code Mode; expose the board tools directly so the
        # owned agent sees its only channel as native MCP tools.
        data["codemode"] = False
    else:
        data["enabled"] = True
    return data


class _HttpClient:
    """Small standard-library HTTP client for the OpenCode API."""

    def __init__(
        self,
        base_url: str,
        *,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._username = username or "opencode"
        self._password = password
        self._timeout = timeout
        self._opener = urllib.request.build_opener()

    def close(self) -> None:
        try:
            self._opener.close()
        except Exception:
            pass

    def _url(self, path: str, params: dict[str, Any] | None = None) -> str:
        url = f"{self.base_url}/{str(path).lstrip('/')}"
        if params:
            query = urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None},
                doseq=True,
            )
            if query:
                url += ("&" if "?" in url else "?") + query
        return url

    def _headers(
        self,
        extra: dict[str, Any] | None = None,
        *,
        accept: str = "application/json",
    ) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": accept}
        if self._password:
            raw = f"{self._username}:{self._password}".encode("utf-8")
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
        for key, value in (extra or {}).items():
            if value is not None:
                headers[str(key)] = str(value)
        return headers

    @staticmethod
    def _http_error(method: str, path: str, exc: urllib.error.HTTPError) -> RuntimeError:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace").strip()
        except Exception:
            pass
        detail = f" {body[:200]}" if body else ""
        return RuntimeError(f"HTTP {exc.code} for {method.upper()} {path}{detail}")

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Any:
        url = self._url(path, params)
        data: bytes | None = None
        request_headers = self._headers(headers)
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(
            url,
            data=data,
            headers=request_headers,
            method=method.upper(),
        )
        effective_timeout = self._timeout if timeout is None else timeout
        try:
            with self._opener.open(req, timeout=effective_timeout) as response:
                status = getattr(response, "status", None) or response.getcode()
                content = response.read()
                ctype = (response.headers.get("content-type") or "").lower()
        except urllib.error.HTTPError as exc:
            raise self._http_error(method, path, exc) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise RuntimeError(f"Could not reach {self.base_url}: {reason}") from exc
        if status == 204 or not content:
            return None
        if "json" not in ctype:
            # SPA HTML fallback — treat as miss.
            raise RuntimeError(f"non-JSON response from {path} ({ctype or 'unknown'})")
        try:
            return json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"invalid JSON response from {path}") from exc

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.request("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> Any:
        return self.request("PUT", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Any:
        return self.request("DELETE", path, **kwargs)

    def stream_sse(self, path: str, *, params: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        url = self._url(path, params)
        req = urllib.request.Request(
            url,
            headers=self._headers(accept="text/event-stream"),
            method="GET",
        )
        try:
            response = self._opener.open(req, timeout=None)
        except urllib.error.HTTPError as exc:
            raise self._http_error("GET", path, exc) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise RuntimeError(f"Could not reach {self.base_url}: {reason}") from exc
        try:
            while True:
                raw_line = response.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", "replace").strip("\r\n")
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    yield json.loads(raw)
                except json.JSONDecodeError:
                    continue
        finally:
            try:
                response.close()
            except Exception:
                pass


def _join_content_text(blocks: Any) -> str:
    """Flatten OpenCode `content: [{type: text, text: …}]` blocks to plain text."""
    if isinstance(blocks, str):
        return blocks.strip()
    if not isinstance(blocks, list):
        return ""
    parts: list[str] = []
    for block in blocks:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            if block.get("type") == "text" and block.get("text"):
                parts.append(str(block["text"]))
            elif isinstance(block.get("content"), str):
                parts.append(block["content"])
    return "\n".join(parts).strip()


def _tool_display_name(
    call_id: str,
    args: dict[str, Any] | None,
    names: dict[str, str],
) -> str:
    """Recover the tool name — Desktop sends it on input.started, not called."""
    name = str(names.get(call_id) or "").strip()
    if name:
        return name
    if not isinstance(args, dict):
        return "tool"
    if args.get("command"):
        return "shell"
    if "todos" in args:
        return "todowrite"
    if args.get("content") is not None and (args.get("filePath") or args.get("path")):
        return "write"
    if args.get("oldString") is not None or args.get("old_string") is not None:
        return "edit"
    if args.get("pattern"):
        return "grep"
    if args.get("filePath") or args.get("path"):
        return "read"
    return "tool"


def _tool_result_payload(data: dict[str, Any]) -> Any:
    """Shape a tool result so display can show counts/diffs/previews."""
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    result: dict[str, Any] = dict(meta)
    text = _join_content_text(data.get("content"))
    if text:
        result["content"] = text
    if isinstance(meta.get("matches"), int):
        # Display's grep counter looks for totalMatches.
        result.setdefault("totalMatches", meta["matches"])
    if not result:
        return text or None
    return result


def _history_tool_step(name: str, part: dict[str, Any]) -> dict[str, Any] | None:
    """Convert an OpenCode tool block/part into a Cursor-style history step."""
    state = part.get("state") if isinstance(part.get("state"), dict) else {}
    args: dict[str, Any] = {}
    for candidate in (state.get("input"), part.get("input")):
        if isinstance(candidate, dict) and candidate:
            args = candidate
            break

    payload: dict[str, Any] = dict(state)
    if "output" in part and "content" not in payload:
        payload["content"] = part.get("output")
    if "output" in payload and "content" not in payload:
        # Classic server shape: state.output rather than state.content.
        payload["content"] = payload.get("output")
    result = _tool_result_payload(payload)

    err = state.get("error") if isinstance(state.get("error"), dict) else None
    if err:
        message = str(err.get("message") or err.get("type") or "tool failed")
        if isinstance(result, dict):
            result.setdefault("error", message)
            result.setdefault("message", message)
        elif isinstance(result, str):
            result = {"content": result, "error": message, "message": message}
        elif result is None:
            result = {"content": message, "error": message, "message": message}

    # `_history_entries` recognises tools by the `…ToolCall` case suffix.
    return {
        "message": {
            "case": f"{name}ToolCall",
            "value": {"args": args, "result": result},
        }
    }


def _history_text_parts(content: Any) -> str:
    """Join text blocks from a Desktop `content` list or a part list."""
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    chunks: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
            chunks.append(str(block["text"]))
    return "\n".join(chunks).strip()


def _history_rows_to_messages(rows: Any, *, desktop: bool) -> list[Any]:
    """
    Normalise OpenCode history rows into Cursor-style turns.

    Display's history renderer understands `{turn: {userMessage, steps}}`;
    building that shape here keeps tools/edits/reads showing in full depth.
    """
    out: list[Any] = []
    current: dict[str, Any] | None = None

    def new_turn(user_text: str = "") -> dict[str, Any]:
        nonlocal current
        turn = {
            "turn": {
                "userMessage": {"text": user_text} if user_text else {},
                "steps": [],
            }
        }
        out.append(StreamMessage(type="user" if user_text else "assistant", message=turn))
        current = turn
        return turn

    def turn() -> dict[str, Any]:
        return current if current is not None else new_turn()

    def add_text(text: str) -> None:
        text = text.strip()
        if text:
            turn()["turn"]["steps"].append(
                {"message": {"case": "assistantMessage", "value": {"text": text}}}
            )

    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue

        if desktop:
            typ = str(row.get("type") or "").lower()
            if typ == "user":
                text = str(row.get("text") or "").strip()
                if text:
                    new_turn(text)
                continue
            if typ != "assistant":
                continue
            for block in row.get("content") or []:
                if not isinstance(block, dict):
                    continue
                btype = str(block.get("type") or "").lower()
                if btype == "text":
                    add_text(str(block.get("text") or ""))
                elif btype in {"tool", "tool_call", "toolcall"}:
                    step = _history_tool_step(str(block.get("name") or "tool"), block)
                    if step is not None:
                        turn()["turn"]["steps"].append(step)
            continue

        info = row.get("info") if isinstance(row.get("info"), dict) else {}
        role = str(info.get("role") or "user").lower()
        parts = row.get("parts") if isinstance(row.get("parts"), list) else []
        if role in {"user", "human"}:
            text = _history_text_parts(parts)
            if text:
                new_turn(text)
            continue
        for part in parts:
            if not isinstance(part, dict):
                continue
            ptype = str(part.get("type") or "").lower()
            if ptype == "text":
                add_text(str(part.get("text") or ""))
            elif ptype in {"tool", "tool_call", "toolcall"}:
                name = str(part.get("tool") or part.get("name") or "tool")
                step = _history_tool_step(name, part)
                if step is not None:
                    turn()["turn"]["steps"].append(step)

    return out


_QUESTION_FIELD_TYPES = {"string", "multiselect", "boolean", "number", "integer"}


def _question_option(raw: Any) -> dict[str, str] | None:
    if isinstance(raw, str):
        text = raw.strip()
        return {"value": text, "label": text} if text else None
    if not isinstance(raw, dict):
        return None
    label = str(raw.get("label") if raw.get("label") is not None else raw.get("value") or "").strip()
    value = str(raw.get("value") if raw.get("value") is not None else label).strip()
    if not label and not value:
        return None
    option = {"value": value or label, "label": label or value}
    description = raw.get("description")
    if description:
        option["description"] = str(description)
    return option


def _question_field(raw: Any, index: int) -> dict[str, Any] | None:
    """Normalize one desktop Form.Field or classic Question.Info."""
    if not isinstance(raw, dict) or raw.get("hidden") is True:
        return None
    inferred = not raw.get("type")
    ftype = str(raw.get("type") or "").strip().lower()
    if not ftype:
        ftype = "multiselect" if raw.get("multiple") else "string"
    if ftype == "external":
        return None
    if ftype not in _QUESTION_FIELD_TYPES:
        ftype = "string"
    key = str(raw.get("key") or raw.get("name") or raw.get("id") or f"q{index}").strip()
    if not key:
        key = f"q{index}"
    title = str(raw.get("title") or raw.get("header") or "").strip() or key
    description = str(raw.get("description") or raw.get("question") or raw.get("text") or "").strip()
    options = [
        item for item in (_question_option(opt) for opt in (raw.get("options") or [])) if item
    ]
    custom_default = True if inferred else (ftype == "string" and not options)
    field: dict[str, Any] = {
        "key": key,
        "type": ftype,
        "title": title,
        "description": description,
        "options": options,
        "required": bool(raw.get("required", True)),
        "custom": bool(raw.get("custom", custom_default)),
        "multiple": ftype == "multiselect",
    }
    for name, target in (("minItems", "min_items"), ("maxItems", "max_items")):
        value = raw.get(name)
        if isinstance(value, int) and not isinstance(value, bool):
            field[target] = value
    for name, target in (("minLength", "min_length"), ("maxLength", "max_length")):
        value = raw.get(name)
        if isinstance(value, int) and not isinstance(value, bool):
            field[target] = value
    for name in ("format", "pattern", "placeholder"):
        value = raw.get(name)
        if isinstance(value, str) and value:
            field[name] = value
    if "default" in raw:
        field["default"] = raw["default"]
    return field


def _normalize_question(
    raw: Any, *, session_id: str = "", classic: bool = False
) -> dict[str, Any] | None:
    """Normalize a desktop `form.created` form or a classic `question.asked` request."""
    if not isinstance(raw, dict):
        return None
    form_id = str(raw.get("id") or raw.get("requestID") or "").strip()
    if not form_id:
        return None
    raw_fields: list[Any]
    if isinstance(raw.get("fields"), list):
        raw_fields = raw["fields"]
    elif isinstance(raw.get("questions"), list):
        raw_fields = raw["questions"]
        classic = True
    else:
        raw_fields = []
    fields = []
    for index, item in enumerate(raw_fields):
        field = _question_field(item, index)
        if field is not None:
            fields.append(field)
    if not fields:
        return None
    sid = str(
        raw.get("sessionID") or raw.get("sessionId") or raw.get("session_id") or session_id or ""
    )
    return {
        "id": form_id,
        "session_id": sid,
        "title": str(raw.get("title") or "Question").strip() or "Question",
        "fields": fields,
        "classic": bool(classic),
    }


def _question_answers(form: dict[str, Any], answers: Any) -> dict[str, Any]:
    """Validate and normalize `{field_key: value}` answers for a question form."""
    if not isinstance(answers, dict):
        raise ValueError("answers must be an object keyed by field key")
    normalized: dict[str, Any] = {}
    for field in form.get("fields") or []:
        key = field["key"]
        title = field.get("title") or key
        value = answers.get(key)
        if value is None or value == "":
            if field.get("required", True):
                raise ValueError(f"answer for {title} is required")
            continue
        ftype = field.get("type") or "string"
        options = field.get("options") or []
        allowed: dict[str, str] = {}
        for option in options:
            option_value = str(option.get("value", ""))
            allowed[option_value] = option_value
            allowed[str(option.get("label", ""))] = option_value
        if ftype == "multiselect":
            items = value if isinstance(value, list) else [value]
            picked: list[str] = []
            for item in items:
                text = str(item).strip()
                if not text:
                    continue
                if options:
                    if text not in allowed and not field.get("custom"):
                        raise ValueError(f"invalid option for {title}: {text}")
                    text = allowed.get(text, text)
                if text not in picked:
                    picked.append(text)
            minimum = field.get("min_items")
            maximum = field.get("max_items")
            if minimum is not None and len(picked) < int(minimum):
                raise ValueError(f"pick at least {minimum} option(s) for {title}")
            if maximum is not None and len(picked) > int(maximum):
                raise ValueError(f"pick at most {maximum} option(s) for {title}")
            if not picked and field.get("required", True):
                raise ValueError(f"answer for {title} is required")
            normalized[key] = picked
        elif ftype == "boolean":
            if isinstance(value, bool):
                normalized[key] = value
            elif isinstance(value, str) and value.strip().lower() in {"true", "yes", "1", "on"}:
                normalized[key] = True
            elif isinstance(value, str) and value.strip().lower() in {"false", "no", "0", "off"}:
                normalized[key] = False
            else:
                raise ValueError(f"answer for {title} must be true or false")
        elif ftype in ("number", "integer"):
            if isinstance(value, bool):
                raise ValueError(f"answer for {title} must be a number")
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"answer for {title} must be a number") from None
            if ftype == "integer":
                if not number.is_integer():
                    raise ValueError(f"answer for {title} must be a whole number")
                normalized[key] = int(number)
            else:
                normalized[key] = int(number) if number.is_integer() else number
        else:
            text = str(value).strip()
            if not text:
                if field.get("required", True):
                    raise ValueError(f"answer for {title} is required")
                continue
            if options and not field.get("custom"):
                if text not in allowed:
                    raise ValueError(f"invalid option for {title}: {text}")
                text = allowed[text]
            elif options:
                text = allowed.get(text, text)
            max_length = field.get("max_length")
            if max_length is not None and len(text) > int(max_length):
                raise ValueError(f"answer for {title} is too long (max {max_length} characters)")
            normalized[key] = text
    if not normalized:
        raise ValueError("answers must include at least one field")
    return normalized


def _classic_answer_list(form: dict[str, Any], normalized: dict[str, Any]) -> list[list[str]]:
    """Classic `/question/{id}/reply` wants one list of picked labels per question."""
    out: list[list[str]] = []
    for field in form.get("fields") or []:
        value = normalized.get(field["key"])
        if value is None:
            out.append([])
        elif isinstance(value, list):
            out.append([str(item) for item in value])
        else:
            out.append([str(value)])
    return out


class _OpenCodeRun:
    def __init__(
        self,
        backend: "OpenCodeBackend",
        *,
        cwd: str,
        session_id: str,
        prompt: str,
        model: str | None,
    ) -> None:
        self._backend = backend
        self._cwd = cwd
        self._session_id = session_id
        self._prompt = prompt
        self._model = model
        self.id = f"oc-{uuid.uuid4().hex[:12]}"
        self._status = "running"
        self._text_parts: list[str] = []
        self._cancelled = False
        # Per-run stream state: tool names/args arrive in separate events.
        self._event_state: dict[str, Any] = {
            "tool_names": {},
            "tool_args": {},
            "reasoning_seen": set(),
            "tokens_total": 0,
            "pending_question": None,
        }
        self._usage: Usage | None = None
        self._answer_lock = threading.Lock()

    @property
    def status(self) -> str:
        return self._status

    @property
    def total_tokens(self) -> int:
        return self._usage.total_tokens if self._usage is not None else 0

    def _capture_usage(self, usage: Any) -> Usage | None:
        if usage is None:
            return self._usage
        total = usage_total_tokens(usage)
        previous = self._usage
        if previous is None or total >= previous.total_tokens:
            self._usage = Usage(
                total_tokens=total,
                input_tokens=_usage_field(usage, "input_tokens"),
                output_tokens=_usage_field(usage, "output_tokens"),
                context_tokens=_usage_field(usage, "context_tokens"),
                context_limit=_usage_field(usage, "context_limit"),
            )
        return self._usage

    @property
    def pending_question(self) -> dict[str, Any] | None:
        """A question/form the session is parked on, waiting for an answer."""
        form = self._event_state.get("pending_question")
        return copy.deepcopy(form) if isinstance(form, dict) else None

    def answer_question(self, form_id: str, answers: dict[str, Any]) -> dict[str, Any]:
        """Submit `{field_key: value}` answers for the pending question form."""
        with self._answer_lock:
            pending = self._event_state.get("pending_question")
            if not isinstance(pending, dict):
                raise RuntimeError("no pending question")
            if not form_id or str(pending.get("id") or "") != str(form_id):
                raise RuntimeError(f"question form {form_id} is not pending")
            normalized = _question_answers(pending, answers)
            client = self._backend._require()
            if pending.get("classic"):
                client.post(
                    f"/question/{pending['id']}/reply",
                    params={"directory": self._cwd} if self._cwd else None,
                    headers={"x-opencode-directory": self._cwd} if self._cwd else None,
                    json_body={"answers": _classic_answer_list(pending, normalized)},
                )
            elif self._backend._flavor == "desktop":
                client.post(
                    f"/api/session/{self._session_id}/form/{pending['id']}/reply",
                    json_body={"answer": normalized},
                )
            else:
                client.post(
                    f"/session/{self._session_id}/form/{pending['id']}/reply",
                    params={"directory": self._cwd} if self._cwd else None,
                    headers={"x-opencode-directory": self._cwd} if self._cwd else None,
                    json_body={"answer": normalized},
                )
            self._event_state["pending_question"] = None
            return normalized

    def cancel(self) -> None:
        self._cancelled = True
        self._event_state["pending_question"] = None
        self._backend._interrupt(self._session_id, self._cwd)
        self._status = "cancelled"

    def text(self) -> str:
        return "".join(self._text_parts)

    def wait(self) -> RunResult:
        return RunResult(status=self._status, usage=self._usage)

    def messages(self) -> Iterator[Any]:
        if self._backend._flavor == "desktop":
            yield from self._desktop_stream()
        else:
            yield from self._classic_stream()

    def _desktop_stream(self) -> Iterator[Any]:
        client = self._backend._require()
        q: queue.Queue[Any] = queue.Queue()
        stop = threading.Event()
        # Which model this run actually sends to (for the context-window size).
        self._event_state["model"] = self._model

        def reader() -> None:
            try:
                for event in client.stream_sse("/api/event"):
                    if stop.is_set() or self._cancelled:
                        break
                    for item in self._backend._map_desktop_event(
                        event,
                        self._session_id,
                        state=self._event_state,
                    ):
                        q.put(item)
            except BaseException as exc:  # noqa: BLE001
                q.put(("__error__", exc))

        thread = threading.Thread(target=reader, name="opencode-sse", daemon=True)
        thread.start()
        try:
            # Ensure model on session when overridden for this send.
            ref = self._backend._resolve_model_ref(self._model)
            if ref:
                try:
                    client.post(
                        f"/api/session/{self._session_id}/model",
                        json_body={"model": ref},
                    )
                except Exception:
                    pass
            # Any idle/outcome timestamp older than this belongs to a previous
            # run and must not end the run we're starting (see _session_idle).
            posted_at_ms = time.time() * 1000.0
            client.post(
                f"/api/session/{self._session_id}/prompt",
                json_body={"text": self._prompt},
            )
        except Exception as exc:
            stop.set()
            thread.join(timeout=0.5)
            reason = fail_reason({"error": str(exc)})
            self._status = "error"
            yield StreamMessage(type="status", status="error", text=reason)
            return

        done = False
        try:
            while not done:
                if self._cancelled:
                    self._status = "cancelled"
                    break
                try:
                    item = q.get(timeout=0.3)
                except queue.Empty:
                    # Ignore idle/outcome state left over from the previous
                    # run — only a timestamp at/after this send counts. A
                    # pending question keeps the turn open even if the server
                    # reports the session as idle while it waits for an answer.
                    if not self._event_state.get("pending_question") and self._backend._session_idle(
                        self._session_id,
                        self._cwd,
                        not_before_ms=posted_at_ms,
                    ):
                        # Drain any remaining events briefly.
                        try:
                            while True:
                                item = q.get_nowait()
                                if isinstance(item, tuple) and item[0] in {"__idle__", "__error__"}:
                                    done = True
                                    if item[0] == "__error__":
                                        reason = fail_reason({"error": str(item[1])})
                                        self._status = "error"
                                        yield StreamMessage(
                                            type="status",
                                            status="error",
                                            text=reason,
                                        )
                                    break
                                yield from self._emit(item)
                        except queue.Empty:
                            pass
                        done = True
                        break
                    continue
                if isinstance(item, tuple) and item[0] == "__idle__":
                    done = True
                    break
                if isinstance(item, tuple) and item[0] == "__error__":
                    reason = fail_reason({"error": str(item[1])})
                    self._status = "error"
                    yield StreamMessage(
                        type="status",
                        status="error",
                        text=reason,
                    )
                    done = True
                    break
                yield from self._emit(item)
        finally:
            stop.set()
            thread.join(timeout=1.0)
            self._event_state["pending_question"] = None

        if self._cancelled:
            self._status = "cancelled"
        elif self._status == "running":
            self._status = "finished"

    def _emit(self, msg: Any) -> Iterator[Any]:
        if getattr(msg, "type", None) == "usage":
            self._capture_usage(getattr(msg, "usage", None))
        if getattr(msg, "type", None) == "status":
            st = getattr(msg, "status", None)
            if st:
                self._status = str(st)
        if getattr(msg, "type", None) == "assistant":
            content = getattr(getattr(msg, "message", None), "content", None) or []
            for block in content:
                if getattr(block, "type", None) == "text":
                    t = getattr(block, "text", "") or ""
                    if t:
                        self._text_parts.append(t)
            text = getattr(msg, "text", None)
            if text:
                self._text_parts.append(str(text))
        yield msg

    def _poll_classic_question(self, client: Any) -> None:
        """Best-effort classic question discovery while the sync prompt blocks."""
        params = {"directory": self._cwd} if self._cwd else None
        headers = {"x-opencode-directory": self._cwd} if self._cwd else None
        try:
            rows = client.get("/question", params=params, headers=headers)
        except Exception:
            self._event_state["classic_questions_unavailable"] = True
            return
        if not isinstance(rows, list):
            self._event_state["classic_questions_unavailable"] = True
            return
        pending = self._event_state.get("pending_question")
        found = None
        for row in rows:
            if not isinstance(row, dict) or row.get("sessionID") != self._session_id:
                continue
            found = _normalize_question(row, session_id=self._session_id, classic=True)
            if found is not None:
                break
        if found is not None:
            self._event_state["pending_question"] = found
        elif isinstance(pending, dict) and pending.get("classic"):
            self._event_state["pending_question"] = None

    def _classic_stream(self) -> Iterator[Any]:
        """Legacy `opencode serve` sync prompt (parts[] body)."""
        client = self._backend._require()
        body: dict[str, Any] = {"parts": [{"type": "text", "text": self._prompt}]}
        ref = self._backend._resolve_model_ref(self._model)
        if ref:
            body["model"] = {
                "providerID": ref["providerID"],
                "modelID": ref["id"],
            }
        result: dict[str, Any] = {}

        def send_prompt() -> None:
            try:
                result["data"] = client.post(
                    f"/session/{self._session_id}/message",
                    params={"directory": self._cwd} if self._cwd else None,
                    json_body=body,
                    headers={"x-opencode-directory": self._cwd} if self._cwd else None,
                    timeout=600.0,
                )
            except BaseException as exc:  # noqa: BLE001 - re-raised on the caller thread
                result["error"] = exc

        thread = threading.Thread(target=send_prompt, name="opencode-classic-turn", daemon=True)
        thread.start()
        last_poll = 0.0
        try:
            while thread.is_alive():
                thread.join(timeout=0.2)
                if self._cancelled or not thread.is_alive():
                    break
                if self._event_state.get("classic_questions_unavailable"):
                    continue
                now = time.time()
                if now - last_poll >= 0.5:
                    last_poll = now
                    self._poll_classic_question(client)
        finally:
            self._event_state["pending_question"] = None
        if self._cancelled:
            self._status = "cancelled"
            return
        if "error" in result:
            raise result["error"]
        data = result.get("data")
        parts = []
        if isinstance(data, dict):
            parts = data.get("parts") or []
        for part in parts or []:
            if not isinstance(part, dict):
                continue
            if str(part.get("type") or "") == "text" and part.get("text"):
                text = str(part["text"])
                self._text_parts.append(text)
                yield assistant_text_message(text)
        tokens = None
        if isinstance(data, dict):
            tokens = data.get("tokens")
            if not isinstance(tokens, dict):
                info = data.get("info") if isinstance(data.get("info"), dict) else {}
                tokens = info.get("tokens") if isinstance(info.get("tokens"), dict) else None
        if isinstance(tokens, dict):
            input_tokens = _int_or_zero(tokens.get("input"))
            output_tokens = _int_or_zero(tokens.get("output"))
            reasoning_tokens = _int_or_zero(tokens.get("reasoning"))
            total = input_tokens + output_tokens + reasoning_tokens
            context = _step_context_tokens(tokens)
            usage = Usage(
                total_tokens=total,
                input_tokens=input_tokens or None,
                output_tokens=output_tokens or None,
                context_tokens=context or None,
            )
            self._capture_usage(usage)
            yield StreamMessage(type="usage", usage=usage)
        self._status = "finished"
        yield StreamMessage(type="status", status="finished")


class _OpenCodeAgent:
    def __init__(
        self,
        backend: "OpenCodeBackend",
        cwd: str,
        session_id: str,
        *,
        mcp_servers: Any = None,
    ) -> None:
        self._backend = backend
        self._cwd = cwd
        self.agent_id = session_id
        # OpenCode has no per-session MCP option.  create()/resume() register
        # mcp_servers with the server's runtime MCP API for this location;
        # keep the config on the handle for diagnostics.
        self.mcp_servers = mcp_servers

    def send(
        self,
        prompt: str,
        *,
        model: str | None = None,
        on_delta: Callable[[Any], Any] | None = None,
    ) -> RunHandle:
        del on_delta
        return _OpenCodeRun(
            self._backend,
            cwd=self._cwd,
            session_id=self.agent_id,
            prompt=prompt,
            model=model,
        )

    def list_messages(self) -> list[Any]:
        return self._backend._list_history(self.agent_id, self._cwd)

    def close(self) -> None:
        return


@register_backend("opencode")
class OpenCodeBackend:
    id = "opencode"
    label = "OpenCode"
    credential_fields = [
        {"name": "api_key", "label": "OpenCode API key", "required": False},
    ]

    @staticmethod
    def detect() -> dict[str, Any]:
        return detect()

    def __init__(self) -> None:
        self._base_url = ""
        self._model = DEFAULT_OPENCODE_MODEL
        self._auto_start = True
        self._username = "opencode"
        self._password = ""
        self._api_key = ""
        self._cwd = ""
        self._client: _HttpClient | None = None
        self._proc: subprocess.Popen[Any] | None = None
        self._started_by_us = False
        self._flavor: str = "desktop"  # desktop | classic
        self._model_cache: list[ModelInfo] = []
        self._models_fetched_at: float = 0.0

    def configure(self, settings: dict[str, Any]) -> None:
        url = settings.get("base_url") or settings.get("url")
        key = settings.get("api_key") or settings.get("api-key")
        nested = settings.get("credentials")
        if not key and isinstance(nested, dict):
            key = nested.get("api_key") or nested.get("api-key")
        if isinstance(key, str) and key.strip():
            self._api_key = key.strip()
        elif os.environ.get("OPENCODE_API_KEY"):
            self._api_key = str(os.environ["OPENCODE_API_KEY"]).strip()
        if isinstance(url, str) and url.strip():
            self._base_url = url.strip().rstrip("/")
        model = settings.get("model")
        if isinstance(model, str) and model.strip():
            self._model = model.strip()
        if "auto_start" in settings:
            self._auto_start = bool(settings.get("auto_start"))
        user = settings.get("username")
        if isinstance(user, str) and user.strip():
            self._username = user.strip()
        password = settings.get("password")
        if isinstance(password, str) and password.strip():
            self._password = password.strip()
        elif os.environ.get("OPENCODE_SERVER_PASSWORD"):
            self._password = os.environ["OPENCODE_SERVER_PASSWORD"]
        else:
            discovered = _load_service_password()
            if discovered:
                self._password = discovered
        env_user = os.environ.get("OPENCODE_SERVER_USERNAME")
        if env_user and not (isinstance(user, str) and user.strip()):
            self._username = env_user

    def _resolve_api_key(self, credentials: Any = None) -> str:
        if isinstance(credentials, dict):
            for name in ("api_key", "api-key"):
                value = credentials.get(name)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        if self._api_key:
            return self._api_key
        env = os.environ.get("OPENCODE_API_KEY")
        return env.strip() if env and env.strip() else ""

    def validate(self, credentials: Any = None) -> str | None:
        del credentials
        return None

    def default_model(self) -> str:
        return self._model

    def context_limit(self, model: str | None = None) -> int | None:
        """Context window for a model ref, or None when the server won't say."""
        text = ((model if model is not None else self._model) or "").strip()
        cached = [info for info in self._model_cache if info.context_limit]
        if not cached and time.time() - self._models_fetched_at > 60.0:
            try:
                self.list_models()
            except Exception:
                return None
            cached = [info for info in self._model_cache if info.context_limit]
        if not cached:
            return None
        ref = _parse_model_ref(text) if text else None
        if ref:
            want = f"{ref.get('providerID')}/{ref.get('id')}".lower()
            for info in cached:
                if info.id.lower() == want:
                    return info.context_limit
        if text:
            low = text.lower()
            for info in cached:
                if (
                    info.id.lower() == low
                    or info.id.split("/", 1)[-1].lower() == low
                    or (info.display_name or "").lower() == low
                ):
                    return info.context_limit
            return None
        # No explicit model → the session's own model decides; don't guess.
        return None

    def connect(self, cwd: str, *, no_settings: bool = False) -> None:
        del no_settings
        # Keep the process cwd untouched: one board process runs backends for
        # several projects.  Requests carry the directory explicitly.
        self._cwd = os.path.abspath(cwd)

        if not self._base_url or self._base_url in {"auto", "desktop"}:
            discovered = _discover_desktop_url()
            if discovered:
                self._base_url = discovered
            else:
                self._base_url = DEFAULT_OPENCODE_URL

        if not self._password:
            discovered = _load_service_password()
            if discovered:
                self._password = discovered

        self._client = _HttpClient(
            self._base_url,
            username=self._username,
            password=self._password or None,
        )

        flavor = self._probe_flavor()
        if flavor:
            self._flavor = flavor
            return

        if not self._auto_start:
            raise RuntimeError(
                f"OpenCode not reachable at {self._base_url}.\n"
                "Desktop API needs basic auth (auto-read from "
                f"{_SERVICE_JSON}) and routes under /api/…\n"
                "Set [backends.opencode] base_url to the URL shown in OpenCode Desktop, "
                "backend = \"opencode\", and auto_start = false."
            )

        self._spawn_classic_server()
        deadline = time.time() + 20.0
        while time.time() < deadline:
            flavor = self._probe_flavor()
            if flavor:
                self._flavor = flavor
                return
            proc = self._proc
            if proc is not None and proc.poll() is not None:
                raise RuntimeError(
                    f"opencode serve exited with code {proc.returncode}: {self._serve_output_tail()}"
                )
            time.sleep(0.25)
        raise RuntimeError(
            f"Could not talk to OpenCode at {self._base_url} "
            "(tried /api/info and /global/health)."
        )

    def _serve_output_tail(self, limit: int = 400) -> str:
        handle = getattr(self, "_serve_output", None)
        if handle is None:
            return "no output"
        try:
            handle.seek(0)
            text = handle.read().decode("utf-8", "replace")
        except Exception:
            return "no output"
        text = re.sub(r"\x1b\[[0-9;]*m", "", text)
        text = " ".join(text.split())
        return (text[-limit:] if text else "no output")

    def _probe_flavor(self) -> str | None:
        assert self._client is not None
        # Desktop / service API
        try:
            info = self._client.get("/api/info")
            if isinstance(info, dict) and (info.get("version") or info.get("urls")):
                return "desktop"
        except Exception:
            pass
        # Classic serve
        try:
            health = self._client.get("/global/health")
            if isinstance(health, dict) and health.get("healthy"):
                return "classic"
        except Exception:
            pass
        return None

    def _spawn_classic_server(self) -> None:
        binary = detect().get("path") or ""
        if not binary:
            raise RuntimeError(
                "OpenCode CLI not on PATH and Desktop server not reachable. "
                f"Start OpenCode Desktop (or `opencode serve`) and set base_url "
                f"(current: {self._base_url})."
            )
        parsed = urlparse(self._base_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or urlparse(DEFAULT_OPENCODE_URL).port or 49374
        env = os.environ.copy()
        if self._password:
            env.setdefault("OPENCODE_SERVER_PASSWORD", self._password)
        api_key = self._resolve_api_key()
        if api_key:
            env.setdefault("OPENCODE_API_KEY", api_key)
        self._serve_output = tempfile.TemporaryFile()
        self._proc = subprocess.Popen(
            [binary, "serve", "--hostname", host, "--port", str(port)],
            cwd=self._cwd or None,
            env=env,
            stdout=self._serve_output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self._started_by_us = True
        # Classic serve uses root paths, not /api.
        self._flavor = "classic"

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
        if self._started_by_us and self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        output = getattr(self, "_serve_output", None)
        if output is not None:
            output.close()
            self._serve_output = None
            self._started_by_us = False

    def set_cwd(self, cwd: str) -> None:
        self._cwd = os.path.abspath(cwd)

    def _require(self) -> _HttpClient:
        if self._client is None:
            raise RuntimeError("OpenCode backend not connected")
        return self._client

    MCP_READY_TIMEOUT = 30.0

    def _wait_for_mcp_servers(
        self, client: "_HttpClient", cwd: str, names: list[str]
    ) -> None:
        """Wait for runtime MCP servers to finish connecting.

        OpenCode's desktop MCP PUT returns while the stdio server is still
        pending. A session created in that window gets a tool snapshot without
        the MCP tools, so wait for every server to report connected first.
        """
        pending = set(names)
        deadline = time.monotonic() + self.MCP_READY_TIMEOUT
        last_error: str | None = None
        while pending:
            statuses: dict[str, dict[str, Any]] = {}
            try:
                payload = _unwrap(
                    client.get(
                        "/api/mcp",
                        params={"location[directory]": cwd},
                        timeout=10.0,
                    )
                )
            except RuntimeError as exc:
                last_error = str(exc)
                if "HTTP 404" in last_error:
                    return  # older desktop without the MCP status endpoint
                payload = None
            items = payload.get("data") if isinstance(payload, dict) else payload
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    name = item.get("name")
                    status = item.get("status")
                    if isinstance(name, str) and isinstance(status, dict):
                        statuses[name] = status
            for name in list(pending):
                state_info = statuses.get(name) or {}
                state = str(state_info.get("status") or "")
                if state == "connected":
                    pending.discard(name)
                elif state in {"failed", "needs_auth", "disabled"}:
                    detail = state_info.get("error") or state
                    raise RuntimeError(
                        f"OpenCode MCP server {name!r} did not connect: {detail}"
                    )
            if not pending:
                return
            if time.monotonic() >= deadline:
                detail = f" ({last_error})" if last_error else ""
                raise RuntimeError(
                    "OpenCode MCP server(s) not ready after "
                    f"{self.MCP_READY_TIMEOUT:g}s{detail}: {', '.join(sorted(pending))}"
                )
            time.sleep(0.1)

    def _apply_mcp_servers(
        self,
        cwd: str,
        mcp_servers: Any,
    ) -> None:
        """Register stdio MCP servers with the running OpenCode server."""
        entries = mcp_server_entries(mcp_servers)
        if not entries:
            return
        prepared = [
            (name, _opencode_mcp_config(name, cfg, flavor=self._flavor))
            for name, cfg in entries.items()
        ]
        client = self._require()
        for name, config in prepared:
            if self._flavor == "desktop":
                client.put(
                    f"/api/experimental/mcp/{urllib.parse.quote(name, safe='')}",
                    params={"location[directory]": cwd},
                    json_body={"config": config},
                    timeout=30.0,
                )
            else:
                client.post(
                    "/mcp",
                    params={"directory": cwd},
                    headers={"x-opencode-directory": cwd},
                    json_body={"name": name, "config": config},
                    timeout=30.0,
                )
        if self._flavor == "desktop":
            self._wait_for_mcp_servers(client, cwd, [name for name, _ in prepared])

    def _resolve_model_ref(self, model: str | None) -> dict[str, str] | None:
        text = (model if model is not None else self._model) or ""
        text = text.strip()
        if not text:
            return None
        parsed = _parse_model_ref(text)
        if parsed:
            return parsed
        # Display-name lookup against /api/model
        try:
            for info in self.list_models():
                if (info.display_name or "").strip().lower() == text.lower():
                    return _parse_model_ref(info.id) or {
                        "providerID": "opencode",
                        "id": info.id.split("/", 1)[-1],
                    }
                if info.id.lower() == text.lower() or info.id.split("/", 1)[-1].lower() == text.lower():
                    return _parse_model_ref(info.id)
        except Exception:
            pass
        return None

    def list_chats(self, cwd: str, *, include_archived: bool = False) -> list[ChatSummary]:
        client = self._require()
        out: list[ChatSummary] = []
        if self._flavor == "desktop":
            params: dict[str, Any] = {
                "directory": os.path.abspath(cwd),
                "order": "desc",
                "limit": "100",
            }
            if not include_archived:
                params["archived"] = "false"
            payload = client.get("/api/session", params=params)
            rows = _unwrap(payload) or []
            if not isinstance(rows, list):
                rows = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                sid = str(row.get("id") or "")
                if not sid:
                    continue
                time_info = row.get("time") if isinstance(row.get("time"), dict) else {}
                archived = bool(time_info.get("archived"))
                if archived and not include_archived:
                    continue
                status = "running" if not time_info.get("idle") and row.get("outcome") is None else "finished"
                if row.get("outcome"):
                    status = "finished"
                out.append(
                    ChatSummary(
                        agent_id=sid,
                        name=row.get("title") or row.get("name"),
                        summary=row.get("title"),
                        status=status,
                        last_modified=_iso_ms(time_info.get("updated") or time_info.get("created")),
                        created_at=_iso_ms(time_info.get("created")),
                        archived=archived,
                    )
                )
            return out

        # Classic
        rows = client.get(
            "/session",
            params={"directory": cwd},
            headers={"x-opencode-directory": cwd},
        ) or []
        if not isinstance(rows, list):
            rows = _unwrap(rows) or []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("id") or "")
            if not sid:
                continue
            out.append(
                ChatSummary(
                    agent_id=sid,
                    name=row.get("title") or row.get("name"),
                    summary=row.get("title"),
                    status="finished",
                    last_modified=_iso_ms((row.get("time") or {}).get("updated") if isinstance(row.get("time"), dict) else None),
                    created_at=_iso_ms((row.get("time") or {}).get("created") if isinstance(row.get("time"), dict) else None),
                )
            )
        return out

    def list_models(self) -> list[ModelInfo]:
        client = self._require()
        out: list[ModelInfo] = []
        if self._flavor == "desktop":
            payload = client.get("/api/model")
            rows = _unwrap(payload) or []
            if not isinstance(rows, list):
                return out
            for row in rows:
                if not isinstance(row, dict):
                    continue
                mid = str(row.get("id") or row.get("modelID") or "")
                pid = str(row.get("providerID") or "opencode")
                if not mid:
                    continue
                full = f"{pid}/{mid}"
                out.append(
                    ModelInfo(
                        id=full,
                        display_name=row.get("name") or mid,
                        context_limit=_context_limit(row),
                    )
                )
            self._model_cache = out
            self._models_fetched_at = time.time()
            return out

        # Classic providers endpoint
        try:
            data = client.get("/provider", params={"directory": self._cwd} if self._cwd else None) or {}
        except Exception:
            return out
        providers = data.get("all") or data.get("providers") or []
        for prov in providers if isinstance(providers, list) else []:
            if not isinstance(prov, dict):
                continue
            pid = str(prov.get("id") or "")
            models = prov.get("models") or {}
            items = models.items() if isinstance(models, dict) else []
            for mid, meta in items:
                full = f"{pid}/{mid}"
                label = meta.get("name") if isinstance(meta, dict) else None
                out.append(
                    ModelInfo(
                        id=full,
                        display_name=label or full,
                        context_limit=_context_limit(meta),
                    )
                )
        if out:
            self._model_cache = out
            self._models_fetched_at = time.time()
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
        del credentials
        client = self._require()
        cwd = os.path.abspath(cwd)
        self._apply_mcp_servers(cwd, mcp_servers)
        if self._flavor == "desktop":
            body: dict[str, Any] = {"location": {"directory": cwd}}
            if name:
                body["title"] = name
            ref = self._resolve_model_ref(model)
            if ref:
                body["model"] = ref
            data = _unwrap(client.post("/api/session", json_body=body)) or {}
            sid = str(data.get("id") or "")
            if not sid:
                raise RuntimeError(f"OpenCode create session returned no id: {data!r}")
            return _OpenCodeAgent(self, cwd, sid, mcp_servers=mcp_servers)

        body = {
            "permission": [{"permission": "*", "pattern": "*", "action": "allow"}],
        }
        if name:
            body["title"] = name
        ref = self._resolve_model_ref(model)
        if ref:
            body["model"] = {"providerID": ref["providerID"], "modelID": ref["id"]}
        data = client.post(
            "/session",
            params={"directory": cwd},
            headers={"x-opencode-directory": cwd},
            json_body=body,
        ) or {}
        sid = str(data.get("id") or "")
        if not sid:
            raise RuntimeError(f"OpenCode create session returned no id: {data!r}")
        return _OpenCodeAgent(self, cwd, sid, mcp_servers=mcp_servers)

    def resume(
        self,
        cwd: str,
        agent_id: str,
        *,
        model: str,
        mcp_servers: Any = None,
        credentials: Any = None,
    ) -> AgentHandle:
        del model, credentials
        client = self._require()
        cwd = os.path.abspath(cwd)
        if self._flavor == "desktop":
            client.get(f"/api/session/{agent_id}")
        else:
            client.get(
                f"/session/{agent_id}",
                params={"directory": cwd},
                headers={"x-opencode-directory": cwd},
            )
        self._apply_mcp_servers(cwd, mcp_servers)
        return _OpenCodeAgent(self, cwd, agent_id, mcp_servers=mcp_servers)

    def delete(self, cwd: str, agent_id: str) -> None:
        client = self._require()
        self._interrupt(agent_id, cwd)
        if self._flavor == "desktop":
            client.delete(f"/api/session/{agent_id}")
        else:
            client.delete(
                f"/session/{agent_id}",
                params={"directory": cwd},
                headers={"x-opencode-directory": cwd},
            )

    def cancel_runs(self, cwd: str, agent_id: str) -> int:
        try:
            self._interrupt(agent_id, cwd)
            return 1
        except Exception:
            return 0

    def supports_cursor_import(self) -> bool:
        return False

    def _interrupt(self, session_id: str, cwd: str) -> None:
        client = self._require()
        if self._flavor == "desktop":
            client.post(f"/api/session/{session_id}/interrupt")
        else:
            client.post(
                f"/session/{session_id}/abort",
                params={"directory": cwd},
                headers={"x-opencode-directory": cwd},
            )

    def _session_idle(
        self,
        session_id: str,
        cwd: str,
        *,
        not_before_ms: float | None = None,
    ) -> bool:
        client = self._require()
        try:
            if self._flavor == "desktop":
                data = _unwrap(client.get(f"/api/session/{session_id}")) or {}
                time_info = data.get("time") if isinstance(data, dict) else None
                if isinstance(time_info, dict) and time_info.get("idle") is not None:
                    # A session that already finished a previous turn keeps its
                    # old `idle` timestamp until the new execution starts; only
                    # treat it as done when it was stamped by this send.
                    if not_before_ms is None:
                        return True
                    try:
                        idle_at = float(time_info["idle"])
                        if idle_at < 1e12:  # tolerate second-precision timestamps
                            idle_at *= 1000.0
                        return idle_at >= not_before_ms
                    except (TypeError, ValueError):
                        return True
                if isinstance(data, dict) and data.get("outcome"):
                    if not_before_ms is None:
                        return True
                    updated = time_info.get("updated") if isinstance(time_info, dict) else None
                    try:
                        updated_at = float(updated)  # type: ignore[arg-type]
                        if updated_at < 1e12:
                            updated_at *= 1000.0
                        return updated_at >= not_before_ms
                    except (TypeError, ValueError):
                        return False
                return False
            statuses = client.get(
                "/session/status",
                params={"directory": cwd},
                headers={"x-opencode-directory": cwd},
            ) or {}
            info = statuses.get(session_id) if isinstance(statuses, dict) else None
            if isinstance(info, str):
                return info.lower() in {"idle", "finished", "done"}
            if isinstance(info, dict):
                return str(info.get("type") or info.get("status") or "").lower() in {
                    "idle",
                    "finished",
                    "done",
                }
        except Exception:
            return False
        return False

    def _list_history(self, session_id: str, cwd: str) -> list[Any]:
        client = self._require()
        if self._flavor == "desktop":
            payload = client.get(
                f"/api/session/{session_id}/message",
                params={"limit": "200", "order": "asc"},
            )
            return _history_rows_to_messages(_unwrap(payload) or [], desktop=True)

        rows = client.get(
            f"/session/{session_id}/message",
            params={"directory": cwd},
            headers={"x-opencode-directory": cwd},
        ) or []
        return _history_rows_to_messages(rows, desktop=False)

    def _map_desktop_event(
        self,
        event: dict[str, Any],
        session_id: str,
        *,
        state: dict[str, Any] | None = None,
    ) -> list[Any]:
        typ = str(event.get("type") or "")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        state = state if state is not None else {}

        # The `question` tool parks the run on a form. Desktop sends
        # `form.created` with `data.form = {id, sessionID, title, fields}`;
        # older builds and the desktop story fixtures put the form directly in
        # `data`. Classic/question API events carry the request in `properties`.
        if typ == "form.created":
            raw = data.get("form") if isinstance(data.get("form"), dict) else data
            form = _normalize_question(raw, session_id=session_id)
            if form is not None:
                form_session = form.get("session_id")
                if not form_session or form_session == session_id:
                    state["pending_question"] = form
            return []
        if typ in {"form.replied", "form.cancelled"}:
            pending = state.get("pending_question")
            raw = data.get("form") if isinstance(data.get("form"), dict) else data
            form_id = str(
                raw.get("id") or raw.get("requestID") or data.get("formID") or ""
            ).strip()
            event_session = str(data.get("sessionID") or raw.get("sessionID") or "").strip()
            if event_session and event_session != session_id:
                return []
            if isinstance(pending, dict) and (not form_id or pending.get("id") == form_id):
                state["pending_question"] = None
            return []
        if typ in {"question.asked", "question.v2.asked"}:
            props = event.get("properties") if isinstance(event.get("properties"), dict) else data
            form = _normalize_question(props, session_id=session_id, classic=True)
            if form is not None:
                form_session = form.get("session_id")
                if not form_session or form_session == session_id:
                    state["pending_question"] = form
            return []
        if typ in {"question.replied", "question.rejected", "question.v2.replied", "question.v2.rejected"}:
            props = event.get("properties") if isinstance(event.get("properties"), dict) else data
            pending = state.get("pending_question")
            request_id = str(props.get("requestID") or props.get("id") or "").strip()
            event_session = str(props.get("sessionID") or "").strip()
            if event_session and event_session != session_id:
                return []
            if isinstance(pending, dict) and (not request_id or pending.get("id") == request_id):
                state["pending_question"] = None
            return []

        sid = data.get("sessionID") or data.get("sessionId")
        if not sid and typ.startswith("shell."):
            meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
            sid = meta.get("sessionID")

        subagent_sessions: set[str] = state.setdefault("subagent_sessions", set())

        # A subagent runs in its own child session.  Remember it the moment the
        # server announces it, then route its stream into the subagent pane.
        if typ == "session.created":
            child = str(data.get("sessionID") or data.get("sessionId") or "")
            parent = str(data.get("parentID") or data.get("parentId") or "")
            done = state.setdefault("subagent_done", set())
            if (
                child
                and child != session_id
                and parent == session_id
                and child not in done
            ):
                if child not in subagent_sessions:
                    subagent_sessions.add(child)
                    return [StreamMessage(type="subagent", status="started")]
            return []

        # Parent-side progress carries the child session id as metadata.
        if typ == "session.tool.progress":
            meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
            child = str(meta.get("sessionID") or "")
            done = state.setdefault("subagent_done", set())
            status = str(meta.get("status") or "").lower()
            if (
                child
                and child != session_id
                and child not in done
                and status not in {"completed", "failed", "cancelled"}
            ):
                call_id = str(data.get("id") or "")
                if call_id:
                    state.setdefault("subagent_call_ids", set()).add(call_id)
                if child not in subagent_sessions:
                    subagent_sessions.add(child)
                    return [StreamMessage(type="subagent", status="started")]
            return []

        if sid and sid != session_id:
            if sid in subagent_sessions:
                return self._map_subagent_event(typ, data, state, sid)
            return []

        tool_names: dict[str, str] = state.setdefault("tool_names", {})
        tool_args: dict[str, dict[str, Any]] = state.setdefault("tool_args", {})
        reasoning_seen: set[Any] = state.setdefault("reasoning_seen", set())

        out: list[Any] = []
        # Coalesce token-sized reasoning deltas (~8 fps) so the shared think
        # pane repaints in chunks instead of every token.
        pending = state.get("reasoning_buf")
        if typ != "session.reasoning.delta" and pending:
            out.append(StreamMessage(type="thinking", text=str(pending)))
            state["reasoning_buf"] = ""

        if typ == "session.reasoning.delta":
            # Chain-of-thought stream — same thinking pane Cursor uses.
            delta = str(data.get("delta") or "")
            if delta:
                reasoning_seen.add(
                    (str(data.get("assistantMessageID") or ""), data.get("ordinal"))
                )
                buf = str(state.get("reasoning_buf") or "") + delta
                now = time.monotonic()
                last = float(state.get("reasoning_flushed") or 0.0)
                if "\n" in delta or len(buf) >= 160 or now - last >= 0.12:
                    out.append(StreamMessage(type="thinking", text=buf))
                    state["reasoning_buf"] = ""
                    state["reasoning_flushed"] = now
                else:
                    state["reasoning_buf"] = buf
        elif typ == "session.reasoning.ended":
            key = (str(data.get("assistantMessageID") or ""), data.get("ordinal"))
            text = str(data.get("text") or "")
            if text and key not in reasoning_seen:
                out.append(StreamMessage(type="thinking", text=text))
        elif typ == "session.compaction.started":
            out.append(StreamMessage(type="thinking", text="compacting context…\n"))
        elif typ == "session.compaction.delta":
            text = str(data.get("text") or "")
            if text:
                out.append(StreamMessage(type="thinking", text=text))
        elif typ == "session.text.delta":
            delta = str(data.get("delta") or "")
            if delta:
                out.append(assistant_text_message(delta))
        elif typ == "session.text.ended":
            # Full text already streamed via deltas — skip to avoid duplication.
            pass
        elif typ == "session.step.ended":
            tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
            try:
                state["tokens_total"] = int(state.get("tokens_total") or 0) + sum(
                    int(tokens.get(key) or 0)
                    for key in ("input", "output", "reasoning")
                )
            except (TypeError, ValueError):
                pass
            # Context fill is per-step (not cumulative): the last step's prompt
            # plus its completion ≈ how much of the window this turn occupies.
            context = _step_context_tokens(tokens)
            if context:
                state["context_tokens"] = context
        elif typ in {
            "session.execution.succeeded",
            "session.execution.failed",
            "session.execution.interrupted",
        }:
            limit = self.context_limit(state.get("model"))
            if limit:
                state["context_limit"] = limit
            total = int(state.get("tokens_total") or 0)
            if total:
                out.append(
                    StreamMessage(
                        type="usage",
                        usage=Usage(
                            total_tokens=total,
                            context_tokens=int(state.get("context_tokens") or 0) or None,
                            context_limit=limit,
                        ),
                    )
                )
            # Same terminal status Cursor's SDK emits → display paints ● done.
            status = {
                "session.execution.succeeded": "finished",
                "session.execution.failed": "error",
                "session.execution.interrupted": "cancelled",
            }[typ]
            text = fail_reason(data, state=state) if status == "error" else None
            out.append(
                StreamMessage(
                    type="status",
                    status=status,
                    text=text,
                )
            )
            out.append(("__idle__", None))
        elif typ == "session.tool.input.started":
            call_id = str(data.get("id") or "")
            name = str(data.get("name") or "")
            if call_id and name:
                tool_names[call_id] = name
        elif typ == "session.tool.input.delta":
            pass
        elif typ == "session.tool.input.ended":
            call_id = str(data.get("id") or "")
            raw = data.get("text")
            if call_id and isinstance(raw, str) and raw.strip():
                try:
                    parsed = json.loads(raw)
                except (TypeError, ValueError):
                    parsed = None
                if isinstance(parsed, dict):
                    tool_args[call_id] = parsed
        elif typ == "session.tool.called":
            call_id = str(data.get("id") or data.get("callID") or "")
            args = data.get("input") if isinstance(data.get("input"), dict) else {}
            if call_id:
                if args:
                    tool_args[call_id] = args
                args = args or tool_args.get(call_id) or {}
                name = _tool_display_name(call_id, args, tool_names)
                if name.lower() in {"subagent", "task"}:
                    # The live subagent pane replaces the compact ▸ line.
                    return out
                out.append(
                    StreamMessage(
                        type="tool_call",
                        name=name,
                        status="running",
                        call_id=call_id,
                        args=args,
                    )
                )
        elif typ == "session.tool.success":
            call_id = str(data.get("id") or data.get("callID") or "")
            args = tool_args.get(call_id) or {}
            name = _tool_display_name(call_id, args, tool_names)
            if name.lower() in {"subagent", "task"}:
                if call_id in state.get("subagent_call_ids", set()):
                    return out
                # No child session was associated — show the normal result.
                out.append(
                    StreamMessage(
                        type="tool_call",
                        name=name,
                        status="running",
                        call_id=call_id,
                        args=args,
                    )
                )
            out.append(
                StreamMessage(
                    type="tool_call",
                    name=name,
                    status="completed",
                    call_id=call_id,
                    args=args,
                    result=_tool_result_payload(data),
                )
            )
        elif typ == "session.tool.failed":
            call_id = str(data.get("id") or data.get("callID") or "")
            args = tool_args.get(call_id) or {}
            name = _tool_display_name(call_id, args, tool_names)
            if name.lower() in {"subagent", "task"}:
                if call_id in state.get("subagent_call_ids", set()):
                    return out
                out.append(
                    StreamMessage(
                        type="tool_call",
                        name=name,
                        status="running",
                        call_id=call_id,
                        args=args,
                    )
                )
            err = data.get("error")
            if isinstance(err, dict):
                message = str(err.get("message") or err.get("type") or "tool failed")
            else:
                message = str(err or "tool failed")
            out.append(
                StreamMessage(
                    type="tool_call",
                    name=name,
                    status="failed",
                    call_id=call_id,
                    args=args,
                    result={"error": message, "message": message, "content": message},
                )
            )
        return out

    def _map_subagent_event(
        self,
        typ: str,
        data: dict[str, Any],
        state: dict[str, Any],
        child_id: str,
    ) -> list[Any]:
        """Route one child-session event into the live subagent pane."""
        out: list[Any] = []

        def flush() -> None:
            pending = str(state.get("subagent_buf") or "")
            if pending:
                out.append(StreamMessage(type="subagent", text=pending))
                state["subagent_buf"] = ""

        if typ != "session.reasoning.delta":
            flush()

        if typ == "session.reasoning.delta":
            delta = str(data.get("delta") or "")
            if delta:
                state.setdefault("subagent_reasoning_seen", set()).add(
                    (str(data.get("assistantMessageID") or ""), data.get("ordinal"))
                )
                buf = str(state.get("subagent_buf") or "") + delta
                now = time.monotonic()
                last = float(state.get("subagent_flushed") or 0.0)
                if "\n" in delta or len(buf) >= 160 or now - last >= 0.12:
                    out.append(StreamMessage(type="subagent", text=buf))
                    state["subagent_buf"] = ""
                    state["subagent_flushed"] = now
                else:
                    state["subagent_buf"] = buf
        elif typ == "session.reasoning.ended":
            key = (str(data.get("assistantMessageID") or ""), data.get("ordinal"))
            seen = state.setdefault("subagent_reasoning_seen", set())
            text = str(data.get("text") or "")
            if text and key not in seen:
                out.append(StreamMessage(type="subagent", text=text))
        elif typ == "session.text.delta":
            delta = str(data.get("delta") or "")
            if delta:
                out.append(StreamMessage(type="subagent", text=delta))
        elif typ in {
            "session.execution.succeeded",
            "session.execution.failed",
            "session.execution.interrupted",
        }:
            outcome = {
                "session.execution.succeeded": "finished",
                "session.execution.failed": "error",
                "session.execution.interrupted": "cancelled",
            }[typ]
            out.append(StreamMessage(type="subagent", status=outcome))
            state["subagent_buf"] = ""
            state.setdefault("subagent_sessions", set()).discard(child_id)
            state.setdefault("subagent_done", set()).add(child_id)
        return out
