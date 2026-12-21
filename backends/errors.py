"""Shared run-failure labeling for provider backends."""

from __future__ import annotations

from typing import Any


def error_text(value: Any) -> str:
    """Flatten SDK / provider error payloads into a single string."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, BaseException):
        return str(value).strip()
    if isinstance(value, dict):
        for key in ("message", "error", "cause", "type", "name", "code", "error_message"):
            found = error_text(value.get(key))
            if found:
                return found
        return ""
    # Duck-typed SDK objects (RunResult, status messages, …).
    for attr in ("error_message", "message", "error", "detail"):
        found = error_text(getattr(value, attr, None))
        if found:
            return found
    return str(value).strip()


def fail_reason(data: Any = None, *, state: dict[str, Any] | None = None) -> str:
    """
    Human label for a failed run.

    Quota / free-tier / rate caps become a short 'usage limit reached' instead
    of a blank ● error. Unknown failures keep the first line of the message.
    """
    chunks: list[str] = []
    if isinstance(data, dict):
        for key in ("error", "message", "reason", "cause", "error_message"):
            chunks.append(error_text(data.get(key)))
    else:
        chunks.append(error_text(data))

    raw = next((c for c in chunks if c), "")
    low = raw.lower()
    # Exception class names often embed the quota signal even when the message
    # is sparse (e.g. cursor_sdk.errors.RateLimitError).
    type_name = ""
    if isinstance(data, BaseException):
        type_name = type(data).__name__.lower()
    elif data is not None and not isinstance(data, (str, dict)):
        type_name = type(data).__name__.lower()
    haystack = f"{low} {type_name}"
    if any(
        needle in haystack
        for needle in (
            "usage limit",
            "quota",
            "quotaexceeded",
            "rate limit",
            "ratelimit",
            "free usage",
            "budget",
            "resource_exhausted",
            "resource exhausted",
            "too many requests",
        )
    ):
        return "usage limit reached"

    if raw:
        first = raw.splitlines()[0].strip()
        for prefix in (
            "AI.Error.QuotaExceeded:",
            "AI.Error:",
            "Error:",
            "Error",
            "internal:",
            "InternalServerError:",
        ):
            if first.lower().startswith(prefix.lower()):
                first = first[len(prefix) :].strip(" :")
                break
        return first[:160] or "error"

    state = state or {}
    try:
        used = int(state.get("context_tokens") or 0)
        limit = int(state.get("context_limit") or 0)
    except (TypeError, ValueError):
        used, limit = 0, 0
    if limit > 0 and used >= limit:
        return "context window full"
    return "error"
