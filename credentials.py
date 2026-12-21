"""Provider credentials stored only in the operating-system keyring.

The optional ``keyring`` package is imported lazily so agent-board still runs
without it.  Credentials live under service ``agent-board`` with username
``provider:<id>:<field>``.  There is no plaintext fallback: saving or deleting
without a working system keyring (Secret Service / KWallet, macOS Keychain,
Windows Credential Manager) raises ``CredentialError`` with the reason.
"""

from __future__ import annotations

from typing import Any

SERVICE = "agent-board"
USERNAME_PREFIX = "provider"


class CredentialError(RuntimeError):
    """Credential store failure with a human-readable reason."""


def _items(provider: Any, field: Any) -> tuple[str, str]:
    provider_id = str(provider or "").strip()
    field_name = str(field or "").strip()
    if not provider_id or any(ch.isspace() or ch == ":" for ch in provider_id):
        raise CredentialError("provider is required and must not contain whitespace or ':'")
    if not field_name or any(ch.isspace() or ch == ":" for ch in field_name):
        raise CredentialError("field is required and must not contain whitespace or ':'")
    return provider_id, field_name


def _username(provider: Any, field: Any) -> str:
    provider_id, field_name = _items(provider, field)
    return f"{USERNAME_PREFIX}:{provider_id}:{field_name}"


def _import_keyring():
    try:
        import keyring  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CredentialError(
            "python keyring package is not installed; run ./run.sh or install it with "
            ".venv/bin/pip install keyring"
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise CredentialError(
            f"could not import keyring: {type(exc).__name__}: {exc}"
        ) from exc
    return keyring


def _backend_is_system(backend: Any, depth: int = 0) -> bool:
    if backend is None or depth > 4:
        return False
    cls = type(backend)
    module = str(getattr(cls, "__module__", "") or "")
    name = str(getattr(cls, "__name__", "") or "")
    if module.startswith("keyrings.alt"):
        return False
    if module.startswith("keyring.backends.fail") or module.startswith("keyring.backends.null"):
        return False
    if "Fail" in name or "Null" in name or "Plaintext" in name:
        return False
    children = getattr(backend, "backends", None)
    if callable(children):
        try:
            children = children()
        except Exception:  # noqa: BLE001
            children = None
    if isinstance(children, (list, tuple)) and children:
        return any(_backend_is_system(child, depth + 1) for child in children)
    priority = getattr(backend, "priority", None)
    if callable(priority):
        try:
            priority = priority()
        except Exception:  # noqa: BLE001
            priority = None
    if isinstance(priority, (int, float)) and priority <= 0:
        return False
    return True


def unavailable_reason() -> str | None:
    """Why the credential store is unavailable, or None when a system backend works."""
    try:
        keyring = _import_keyring()
    except CredentialError as exc:
        return str(exc)
    try:
        backend = keyring.get_keyring()
    except Exception as exc:  # noqa: BLE001
        return f"no working system keyring backend is available: {exc}"
    if not _backend_is_system(backend):
        return (
            "no working system keyring backend is available; "
            "fail, null and keyrings.alt plaintext backends are refused"
        )
    return None


def available() -> bool:
    """True when a system keyring backend can be used."""
    return unavailable_reason() is None


def _require_keyring():
    reason = unavailable_reason()
    if reason:
        raise CredentialError(reason)
    return _import_keyring()


def get(provider: Any, field: Any) -> str | None:
    """Read a credential; returns None when missing or the keyring is unavailable."""
    username = _username(provider, field)
    try:
        keyring = _require_keyring()
        value = keyring.get_password(SERVICE, username)
    except CredentialError:
        return None
    except Exception:  # noqa: BLE001
        return None
    if isinstance(value, str) and value != "":
        return value
    return None


def set(provider: Any, field: Any, value: Any) -> None:  # noqa: A001 - public API name
    """Store a credential in the system keyring; refuses without a working backend."""
    username = _username(provider, field)
    if not isinstance(value, str) or not value.strip():
        raise CredentialError("credential value must be a non-empty string")
    keyring = _require_keyring()
    try:
        keyring.set_password(SERVICE, username, value)
    except Exception as exc:  # noqa: BLE001
        raise CredentialError(
            f"could not save credential in the system keyring: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


def delete(provider: Any, field: Any) -> bool:
    """Delete a credential; returns False when it was already absent."""
    username = _username(provider, field)
    keyring = _require_keyring()
    try:
        keyring.delete_password(SERVICE, username)
        return True
    except Exception as exc:  # noqa: BLE001
        errors = getattr(keyring, "errors", None)
        missing_cls = getattr(errors, "PasswordDeleteError", None) if errors is not None else None
        if type(exc).__name__ == "PasswordDeleteError" or (
            missing_cls is not None and isinstance(exc, missing_cls)
        ):
            return False
        raise CredentialError(
            f"could not delete credential from the system keyring: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


__all__ = [
    "CredentialError",
    "SERVICE",
    "available",
    "delete",
    "get",
    "set",
    "unavailable_reason",
]
