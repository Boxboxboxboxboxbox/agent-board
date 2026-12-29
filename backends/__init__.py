"""Pluggable AI provider backends for agent-board (OpenCode, Fake, …)."""

from __future__ import annotations

from .base import (
    AgentHandle,
    Backend,
    ChatSummary,
    ModelInfo,
    RunHandle,
    RunResult,
    StreamMessage,
    Usage,
    assistant_text_message,
    usage_total_tokens,
)
from .registry import (
    available_backends,
    create_backend,
    get_backend_class,
    register_backend,
)

# Side-effect imports — register built-in backends.
from . import claude_backend as _claude_backend  # noqa: F401
from . import cursor_backend as _cursor_backend  # noqa: F401
from . import opencode_backend as _opencode_backend  # noqa: F401
from . import fake as _fake  # noqa: F401
from .claude_backend import ClaudeBackend
from .cursor_backend import CursorBackend
from .fake import FakeBackend

__all__ = [
    "AgentHandle",
    "Backend",
    "ChatSummary",
    "ClaudeBackend",
    "CursorBackend",
    "FakeBackend",
    "ModelInfo",
    "RunHandle",
    "RunResult",
    "StreamMessage",
    "Usage",
    "assistant_text_message",
    "available_backends",
    "create_backend",
    "get_backend_class",
    "register_backend",
    "usage_total_tokens",
]
