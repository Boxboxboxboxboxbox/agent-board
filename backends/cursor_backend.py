"""Cursor Agent SDK backend (optional cursor_sdk dependency).

Ported from LarpIDE.  ``cursor_sdk`` is imported lazily inside methods so this
module still registers when the SDK is not installed; ``validate()`` then
returns a clear install hint and the rest of agent-board keeps working.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import os
import sys
import threading
import weakref
from typing import Any, Callable, Iterator

from .base import (
    AgentHandle,
    ChatSummary,
    ModelInfo,
    RunHandle,
    RunResult,
    StreamMessage,
    Usage,
    mcp_server_entries,
    usage_total_tokens,
)
from .errors import fail_reason
from .opencode_backend import OpenCodeInstallJob
from .registry import register_backend

SDK_PACKAGE = "cursor-sdk"


def detect() -> dict[str, Any]:
    """Whether cursor_sdk is importable by this Python, with its version."""
    importlib.invalidate_caches()
    if importlib.util.find_spec("cursor_sdk") is None:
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

# The Cursor SDK default client is process-wide, while MasterService keeps one
# CursorBackend per owned agent. Track which live backends share it so one
# backend closing or recycling its workspace does not drop the connection
# another backend's turn is using.
_CLIENT_LOCK = threading.RLock()
_LIVE_BACKENDS: "weakref.WeakSet[CursorBackend]" = weakref.WeakSet()


def start_install() -> dict[str, Any]:
    """Start one Cursor SDK install; raises RuntimeError while one is running."""
    global _INSTALL_JOB
    with _INSTALL_LOCK:
        if _INSTALL_JOB is not None and _INSTALL_JOB.running:
            raise RuntimeError("a Cursor SDK install is already running")
        job = OpenCodeInstallJob(plan_fn=install_plan, detect_fn=detect, label="Cursor SDK")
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

# The catalogue lists Auto under the id "default"; "auto" is its display name.
MODEL_ALIASES = {"auto": "default"}
DEFAULT_MODEL = "default"


def canonical_model(name: Any) -> str:
    text = str(name or "").strip()
    return MODEL_ALIASES.get(text.lower(), text)


# Cursor's model catalogue carries no context-window metadata (only id, name,
# parameters, variants), so the live meter falls back to these family defaults.
# Override per model with [backends.cursor] context_windows / context_window.
_CONTEXT_FAMILIES: tuple[tuple[tuple[str, ...], int], ...] = (
    (("composer",), 200_000),
    (("claude", "opus", "sonnet", "haiku", "fable"), 200_000),
    (("gemini",), 1_000_000),
    (("grok",), 256_000),
    (("codex",), 272_000),
    (("gpt-5",), 400_000),
    (("gpt",), 128_000),
    (("kimi",), 256_000),
    (("glm",), 200_000),
    (("deepseek",), 128_000),
    (("muse",), 200_000),
)


def _usage_field(usage: Any, name: str) -> Any:
    if isinstance(usage, dict):
        return usage.get(name)
    return getattr(usage, name, None)


def _str_env(env: Any) -> dict[str, str] | None:
    if not isinstance(env, dict):
        return None
    out = {str(key): str(value) for key, value in env.items() if value is not None}
    return out or None


def _cursor_mcp_servers(mcp_servers: Any) -> dict[str, Any] | None:
    """Build the Mapping[str, StdioMcpServerConfig] Cursor's AgentOptions wants."""
    entries = mcp_server_entries(mcp_servers)
    if not entries:
        return None
    try:
        from cursor_sdk import StdioMcpServerConfig
    except ImportError:
        StdioMcpServerConfig = None  # type: ignore[assignment]
    out: dict[str, Any] = {}
    for name, cfg in entries.items():
        if not isinstance(cfg, dict):
            out[name] = cfg
            continue
        command = cfg.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ValueError(f"mcp_servers[{name!r}] needs a command")
        args = cfg.get("args")
        arg_list = [str(item) for item in args] if isinstance(args, (list, tuple)) else None
        env = _str_env(cfg.get("env") if cfg.get("env") is not None else cfg.get("environment"))
        cwd = cfg.get("cwd")
        if StdioMcpServerConfig is not None:
            kwargs: dict[str, Any] = {"command": command.strip(), "args": arg_list, "env": env}
            if cwd:
                kwargs["cwd"] = str(cwd)
            try:
                out[name] = StdioMcpServerConfig(**kwargs)
            except TypeError:
                out[name] = StdioMcpServerConfig(command=command.strip(), args=arg_list, env=env)
        else:
            data: dict[str, Any] = {"command": command.strip()}
            if arg_list is not None:
                data["args"] = arg_list
            if env:
                data["env"] = env
            if cwd:
                data["cwd"] = str(cwd)
            out[name] = data
    return out or None


class _CursorRun:
    def __init__(self, run: Any, *, context_limit: int | None = None) -> None:
        self._run = run
        self._context_limit = context_limit
        self._spent_tokens = 0
        self._labeled_failure = False
        self._usage: Usage | None = None
        self.id = str(getattr(run, "id", "") or "")

    @property
    def status(self) -> str:
        return str(getattr(self._run, "status", "") or "")

    @property
    def total_tokens(self) -> int:
        return self._usage.total_tokens if self._usage is not None else 0

    def messages(self) -> Iterator[Any]:
        for message in self._run.messages():
            msg_type = getattr(message, "type", "")
            if msg_type == "status":
                status = str(getattr(message, "status", "") or "").lower()
                if status in {"error", "failed"}:
                    reason = fail_reason(
                        {
                            "message": getattr(message, "message", None),
                            "error": getattr(message, "error", None),
                        },
                        state={
                            "context_tokens": self._spent_tokens,
                            "context_limit": self._context_limit,
                        },
                    )
                    if reason != "error":
                        self._labeled_failure = True
                    yield StreamMessage(type="status", status="error", text=reason)
                    continue
                yield message
                continue
            if msg_type != "usage":
                yield message
                continue
            usage = getattr(message, "usage", None)
            turn = usage_total_tokens(usage)
            if turn <= 0:
                continue
            # The bridge reports one usage message per model turn; keep a run
            # total for the token counter while the turn itself is context fill.
            self._spent_tokens += turn
            captured = Usage(
                total_tokens=self._spent_tokens,
                input_tokens=_usage_field(usage, "input_tokens"),
                output_tokens=_usage_field(usage, "output_tokens"),
                context_tokens=turn,
                context_limit=self._context_limit,
            )
            if self._usage is None or captured.total_tokens >= self._usage.total_tokens:
                self._usage = captured
            yield StreamMessage(type="usage", usage=captured)

    def wait(self) -> RunResult:
        result = self._run.wait()
        raw_status = (
            getattr(result, "status", None) or getattr(self._run, "status", "") or "finished"
        )
        status = str(getattr(raw_status, "value", raw_status) or "finished")
        usage = getattr(result, "usage", None)
        total = usage_total_tokens(usage)
        if usage is not None and (total > 0 or self._usage is None):
            previous = self._usage
            self._usage = Usage(
                total_tokens=max(total, self._spent_tokens),
                input_tokens=_usage_field(usage, "input_tokens"),
                output_tokens=_usage_field(usage, "output_tokens"),
                context_tokens=previous.context_tokens if previous is not None else None,
                context_limit=self._context_limit,
            )
        out = RunResult(status=status, usage=self._usage)
        if status in {"error", "failed"}:
            detail = fail_reason(result)
            setattr(out, "error_message", detail)
            # Let callers detect a failure reason that never arrived on the stream.
            setattr(
                out,
                "needs_paint",
                bool(detail and detail != "error" and not self._labeled_failure),
            )
        return out

    def cancel(self) -> None:
        cancel = getattr(self._run, "cancel", None)
        if callable(cancel):
            cancel()

    def text(self) -> str:
        fn = getattr(self._run, "text", None)
        if callable(fn):
            return str(fn() or "")
        return ""


class _CursorAgent:
    def __init__(self, agent: Any, *, context_limit: int | None = None) -> None:
        self._agent = agent
        self._context_limit = context_limit
        self.agent_id = str(getattr(agent, "agent_id", "") or "")

    def send(
        self,
        prompt: str,
        *,
        model: str | None = None,
        on_delta: Callable[[Any], Any] | None = None,
    ) -> RunHandle:
        from cursor_sdk import SendOptions

        # Agent.create leaves a run open on local agents, so a plain first send
        # fails with "already has active run"; force preempts it. The board
        # never runs two turns on one agent at once.
        send_kwargs: dict[str, Any] = {"local": {"force": True}}
        if model:
            send_kwargs["model"] = model
        if on_delta is not None:
            send_kwargs["on_delta"] = on_delta
        try:
            run = self._agent.send(prompt, SendOptions(**send_kwargs))
        except TypeError:
            send_kwargs.pop("local", None)
            try:
                run = self._agent.send(prompt, SendOptions(**send_kwargs))
            except TypeError:
                run = self._agent.send(prompt)
        return _CursorRun(run, context_limit=self._context_limit)

    def list_messages(self) -> list[Any]:
        fn = getattr(self._agent, "list_messages", None)
        if not callable(fn):
            return []
        items = fn()
        return list(items) if items else []

    def close(self) -> None:
        close = getattr(self._agent, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


@register_backend("cursor")
class CursorBackend:
    id = "cursor"
    label = "Cursor"
    credential_fields = [
        {"name": "api_key", "label": "Cursor API key", "required": True},
    ]

    def __init__(self) -> None:
        self._api_key = ""
        self._model = DEFAULT_MODEL
        self._cwd = ""
        # Workspace the process-wide Cursor SDK client was first bound to.
        # list/resume against a different cwd without recycling returns empty
        # history or not_found for agents created elsewhere (e.g. savechat pins).
        self._client_cwd = ""
        self._no_settings = False
        # Model → context window overrides from config (bypass the family table).
        self._context_windows: dict[str, int] = {}
        self._context_window: int | None = None
        self._mcp_servers: Any = None
        self._live = False
        self._ensure_live()

    def configure(self, settings: dict[str, Any]) -> None:
        key = settings.get("api_key") or settings.get("api-key")
        nested = settings.get("credentials")
        if not key and isinstance(nested, dict):
            key = nested.get("api_key") or nested.get("api-key")
        if not key:
            key = os.environ.get("CURSOR_API_KEY")
        if isinstance(key, str) and key.strip():
            self._api_key = key.strip()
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
        """Best-effort context window for a Cursor model (None when unknown)."""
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
        env = os.environ.get("CURSOR_API_KEY")
        return env.strip() if env and env.strip() else ""

    def validate(self, credentials: Any = None) -> str | None:
        try:
            from cursor_sdk import Cursor
        except ImportError:
            return "pip install cursor-sdk to use the Cursor provider"
        api_key = self._resolve_api_key(credentials)
        if not api_key:
            return (
                "Cursor backend needs an API key.\n"
                "Set [backends.cursor] api_key in providers.toml "
                "(or CURSOR_API_KEY)."
            )
        try:
            Cursor.me(api_key=api_key)
        except Exception as exc:  # noqa: BLE001
            status = getattr(exc, "status", None) or getattr(
                exc, "status_code", None
            )
            code = str(getattr(exc, "code", "") or "").lower()
            text = str(exc).lower()
            if (
                status in {401, 403}
                or code in {"unauthenticated", "permission_denied"}
                or "invalid user api key" in text
                or "unauthenticated" in text
            ):
                return (
                    "Cursor rejected the API key — it is invalid or expired.\n"
                    "Update [backends.cursor] api_key in providers.toml "
                    "(or CURSOR_API_KEY) with a key from "
                    "https://cursor.com/dashboard/integrations"
                )
            return f"could not verify Cursor API key: {exc}"
        return None

    def default_model(self) -> str:
        return self._model

    @property
    def api_key(self) -> str:
        return self._api_key

    def _ensure_live(self) -> None:
        with _CLIENT_LOCK:
            if not self._live:
                self._live = True
                _LIVE_BACKENDS.add(self)

    def _recycle_shared_client(self) -> None:
        """Drop the process-wide client unless another live backend uses it."""
        with _CLIENT_LOCK:
            if any(
                backend is not self and getattr(backend, "_live", False)
                for backend in _LIVE_BACKENDS
            ):
                return
            try:
                from cursor_sdk import close_default_client

                close_default_client()
            except Exception:
                pass

    def connect(self, cwd: str, *, no_settings: bool = False) -> None:
        target = os.path.abspath(cwd)
        self._no_settings = no_settings
        self._ensure_live()
        if self._client_cwd and self._client_cwd != target:
            self._recycle_shared_client()
            self._client_cwd = ""
        # Keep the process cwd untouched: one board process runs backends for
        # several projects.  LocalAgentOptions.cwd carries the directory.
        self._cwd = target

    def close(self) -> None:
        with _CLIENT_LOCK:
            if not self._live:
                self._client_cwd = ""
                return
            self._live = False
            _LIVE_BACKENDS.discard(self)
            if not any(
                getattr(backend, "_live", False) for backend in _LIVE_BACKENDS
            ):
                try:
                    from cursor_sdk import close_default_client

                    close_default_client()
                except Exception:
                    pass
        self._client_cwd = ""

    def set_cwd(self, cwd: str) -> None:
        self._ensure_live()
        self._recycle_shared_client()
        self._client_cwd = ""
        self.connect(cwd, no_settings=self._no_settings)

    def _bind_client_cwd(self, cwd: str) -> None:
        """Record which workspace the default SDK client is operating in."""
        self._client_cwd = os.path.abspath(cwd) if cwd else self._cwd

    def _local(self) -> Any:
        from cursor_sdk import LocalAgentOptions

        sources = None if self._no_settings else ["project", "user"]
        return LocalAgentOptions(cwd=self._cwd or os.getcwd(), setting_sources=sources)

    def _options(
        self,
        *,
        name: str | None = None,
        model: str | None = None,
        mcp_servers: Any = None,
        credentials: Any = None,
    ) -> Any:
        from cursor_sdk import AgentOptions

        options_kwargs: dict[str, Any] = {
            "model": canonical_model(model) or self._model,
            "api_key": self._resolve_api_key(credentials),
            "name": name,
            "local": self._local(),
        }
        resolved = _cursor_mcp_servers(
            mcp_servers if mcp_servers is not None else self._mcp_servers
        )
        if resolved:
            options_kwargs["mcp_servers"] = resolved
        try:
            return AgentOptions(**options_kwargs)
        except TypeError as exc:
            if "mcp_servers" in options_kwargs:
                raise RuntimeError(
                    "this cursor-sdk version does not support mcp_servers; upgrade cursor-sdk"
                ) from exc
            raise

    def list_chats(self, cwd: str, *, include_archived: bool = False) -> list[ChatSummary]:
        from cursor_sdk import Agent

        target = os.path.abspath(cwd) if cwd else self._cwd
        # Agent.list takes cwd per call, but the first SDK op still binds the
        # process client — remember that so resume can recycle when needed.
        if not self._client_cwd and target:
            self._client_cwd = target

        page = Agent.list(
            {
                "runtime": "local",
                "cwd": cwd,
                "include_archived": include_archived,
            }
        )
        if hasattr(page, "auto_paging_iter"):
            items = list(page.auto_paging_iter())
        elif hasattr(page, "items"):
            items = list(page.items)
        else:
            items = list(page)

        out: list[ChatSummary] = []
        for a in items:
            out.append(
                ChatSummary(
                    agent_id=str(getattr(a, "agent_id", "") or ""),
                    name=getattr(a, "name", None),
                    summary=getattr(a, "summary", None),
                    status=getattr(a, "status", None),
                    last_modified=getattr(a, "last_modified", None)
                    or getattr(a, "updated_at", None),
                    created_at=getattr(a, "created_at", None),
                    archived=bool(getattr(a, "archived", False)),
                )
            )
        return out

    def list_models(self) -> list[ModelInfo]:
        from cursor_sdk import Cursor

        try:
            listed = Cursor.models.list(api_key=self._api_key)
        except Exception:
            return []
        out: list[ModelInfo] = []
        for model in listed or []:
            mid = getattr(model, "id", None) or ""
            if not mid:
                continue
            out.append(
                ModelInfo(
                    id=str(mid),
                    display_name=getattr(model, "display_name", None),
                    context_limit=self.context_limit(str(mid)),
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
        from cursor_sdk import Agent

        target = os.path.abspath(cwd) if cwd else self._cwd
        if target:
            self.connect(target, no_settings=self._no_settings)
        agent = Agent.create(
            self._options(
                name=name, model=model, mcp_servers=mcp_servers, credentials=credentials
            )
        )
        if target:
            self._bind_client_cwd(target)
        return _CursorAgent(agent, context_limit=self.context_limit(model))

    def resume(
        self,
        cwd: str,
        agent_id: str,
        *,
        model: str,
        mcp_servers: Any = None,
        credentials: Any = None,
    ) -> AgentHandle:
        from cursor_sdk import Agent

        target = os.path.abspath(cwd) if cwd else self._cwd
        if target:
            # Recycle when the sticky client was opened under another workspace
            # (pinned savechat: project lobby cwd ≠ create cwd).
            self.connect(target, no_settings=self._no_settings)
        agent = Agent.resume(
            agent_id,
            self._options(model=model, mcp_servers=mcp_servers, credentials=credentials),
        )
        if target:
            self._bind_client_cwd(target)
        return _CursorAgent(agent, context_limit=self.context_limit(model))

    def delete(self, cwd: str, agent_id: str) -> None:
        from cursor_sdk import Agent

        Agent.delete(agent_id, {"cwd": cwd} if cwd else None)

    def cancel_runs(self, cwd: str, agent_id: str) -> int:
        from cursor_sdk import Agent

        # list_runs pages oldest-first (default ~50). Active runs on long chats
        # sit on later pages — only iterating the first page misses them.
        options: dict[str, Any] = {
            "runtime": "local",
            "cwd": cwd,
            "limit": 100,
        }
        if self._api_key:
            options["api_key"] = self._api_key

        try:
            info = Agent.get(agent_id, cwd=cwd, api_key=self._api_key or None)
            status = str(getattr(info, "status", "") or "").lower()
            if status and status not in {"running", "in_progress", "started"}:
                return 0
        except Exception:
            pass

        try:
            listed = Agent.list_runs(agent_id, options)
        except Exception:
            return 0

        if hasattr(listed, "auto_paging_iter"):
            runs = listed.auto_paging_iter()
        elif hasattr(listed, "items"):
            runs = listed.items
        else:
            runs = listed or []

        cancelled = 0
        terminal = {"finished", "error", "cancelled", "canceled", "expired", "done", "success"}
        for run in runs:
            status = str(getattr(run, "status", "") or "").lower()
            if status in terminal:
                continue
            try:
                run.cancel()
                cancelled += 1
            except Exception:
                pass
        return cancelled

    def supports_cursor_import(self) -> bool:
        return True
