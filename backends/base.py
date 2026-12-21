"""Backend protocol — what every AI provider (Cursor, OpenCode, Fake, …) implements.

Ported from LarpIDE into agent-board with no third-party imports.  A run is
driven by iterating ``RunHandle.messages()``.  Usage is reported as a
``StreamMessage(type="usage", usage=Usage(total_tokens=...))`` before the
terminal status event, and the same usage is available from
``RunHandle.wait().usage`` and ``RunResult.total_tokens`` so callers can meter
each finished turn.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterator, Protocol, runtime_checkable


@dataclass
class Usage:
    """Token accounting for a finished turn."""

    total_tokens: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    context_tokens: int | None = None
    context_limit: int | None = None
    estimated: bool = False


def usage_total_tokens(value: Any) -> int:
    """Read total tokens from a Usage, number, dict or duck-typed usage object."""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    if isinstance(value, dict):
        for key in ("total_tokens", "totalTokens", "tokens", "total"):
            if key in value:
                found = usage_total_tokens(value.get(key))
                if found:
                    return found
        return 0
    for key in ("total_tokens", "totalTokens", "tokens", "total"):
        found = getattr(value, key, None)
        if found is not None:
            try:
                return max(0, int(found))
            except (TypeError, ValueError):
                pass
    return 0


def mcp_server_entries(mcp_servers: Any) -> dict[str, Any]:
    """Normalize a mapping, single config dict or list into name -> config."""
    if not mcp_servers:
        return {}
    if isinstance(mcp_servers, dict):
        if isinstance(mcp_servers.get("command"), str):
            return {"agent-board": dict(mcp_servers)}
        return {str(name): cfg for name, cfg in mcp_servers.items()}
    if isinstance(mcp_servers, (list, tuple)):
        out: dict[str, Any] = {}
        for index, item in enumerate(mcp_servers):
            if not isinstance(item, dict):
                continue
            data = dict(item)
            name = data.pop("name", None) or data.pop("id", None)
            if not name:
                name = "agent-board" if len(mcp_servers) == 1 else f"mcp-{index + 1}"
            out[str(name)] = data
        return out
    return {}


@dataclass
class ChatSummary:
    """Lobby row for one provider chat/session."""

    agent_id: str
    name: str | None = None
    summary: str | None = None
    status: str | None = None
    last_modified: str | None = None
    created_at: str | None = None
    archived: bool = False


@dataclass
class ModelInfo:
    id: str
    display_name: str | None = None
    context_limit: int | None = None


@dataclass
class StreamMessage:
    """Normalized stream event.

    Common types: ``assistant``, ``thinking``, ``tool_call``, ``subagent``,
    ``usage``, ``status`` and ``user``.
    """

    type: str
    text: str | None = None
    name: str | None = None
    status: str | None = None
    call_id: str | None = None
    args: dict[str, Any] | None = None
    result: Any = None
    truncated: bool = False
    message: Any = None
    usage: Any = None


@dataclass
class RunResult:
    status: str = "finished"
    usage: Any = None

    @property
    def total_tokens(self) -> int:
        return usage_total_tokens(self.usage)


@dataclass
class _TextBlock:
    type: str = "text"
    text: str = ""


@dataclass
class _ContentMessage:
    content: list[Any]


def assistant_text_message(text: str) -> StreamMessage:
    """Build an assistant StreamMessage that renders as plain text."""
    return StreamMessage(
        type="assistant",
        message=_ContentMessage(content=[_TextBlock(text=text)]),
    )


@runtime_checkable
class RunHandle(Protocol):
    id: str

    @property
    def status(self) -> str: ...

    @property
    def total_tokens(self) -> int: ...

    def messages(self) -> Iterator[Any]: ...

    def wait(self) -> RunResult: ...

    def cancel(self) -> None: ...

    def text(self) -> str: ...


@runtime_checkable
class AgentHandle(Protocol):
    agent_id: str

    def send(
        self,
        prompt: str,
        *,
        model: str | None = None,
        on_delta: Callable[[Any], Any] | None = None,
    ) -> RunHandle: ...

    def list_messages(self) -> list[Any]: ...

    def close(self) -> None: ...


@runtime_checkable
class Backend(Protocol):
    """One AI provider (OpenCode, Fake, …)."""

    id: str
    label: str
    # Provider-manager fields: [{"name", "label", "required"}].  Secrets come
    # from the master service (OS keyring); backends never read the keyring.
    credential_fields: list[dict[str, Any]]

    def configure(self, settings: dict[str, Any]) -> None:
        """Apply backend-specific settings from config."""
        ...

    def validate(self, credentials: Any = None) -> str | None:
        """Return a human error if this backend can't run, else None.

        ``credentials`` is an optional mapping of credential field name to
        value, passed by the master service at spawn time; environment
        variables remain a fallback.
        """
        ...

    def default_model(self) -> str:
        ...

    def connect(self, cwd: str, *, no_settings: bool = False) -> None:
        ...

    def close(self) -> None:
        ...

    def set_cwd(self, cwd: str) -> None:
        ...

    def list_chats(self, cwd: str, *, include_archived: bool = False) -> list[ChatSummary]:
        ...

    def list_models(self) -> list[ModelInfo]:
        ...

    def create(
        self,
        cwd: str,
        *,
        name: str | None = None,
        model: str,
        mcp_servers: Any = None,
        credentials: Any = None,
    ) -> AgentHandle:
        """Start a new provider chat.

        ``mcp_servers`` is optional.  The canonical shape is a mapping of
        server name to stdio config::

            {"agent-board": {"command": sys.executable,
                             "args": ["/path/to/agent-board/server.py"],
                             "env": {"AGENT_BOARD_ROOM": room, ...}}}

        A single config dict (with "command") or a list of configs (each with
        an optional "name") is also accepted.  Cursor forwards it to the SDK's
        AgentOptions.mcp_servers; OpenCode registers it with the server's
        runtime MCP API for the session's location (sessions in the same
        directory share that server entry); Fake stores it.

        ``credentials`` is an optional mapping of credential field names to
        values (e.g. {"api_key": ...}) supplied by the master service for this
        spawn.  Backends also accept env fallbacks and never read the keyring.
        """
        ...

    def resume(
        self,
        cwd: str,
        agent_id: str,
        *,
        model: str,
        mcp_servers: Any = None,
        credentials: Any = None,
    ) -> AgentHandle:
        """Reopen ``agent_id``; ``mcp_servers``/``credentials`` match create()."""
        ...

    def delete(self, cwd: str, agent_id: str) -> None:
        ...

    def cancel_runs(self, cwd: str, agent_id: str) -> int:
        ...

    def supports_cursor_import(self) -> bool:
        """Whether importing chats from the Cursor IDE makes sense for this backend."""
        ...
