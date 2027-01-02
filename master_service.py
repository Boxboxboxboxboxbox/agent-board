#!/usr/bin/env python3
"""Master service — lets the standalone Web UI spawn and drive owned agents.

Phase 2 step 1b: a small skeleton over the backends package. It loads provider
credentials from ``~/.agent-board/providers.toml`` (refused unless the file is
mode 0600 and never logged or returned), loads limits from the ``settings``
table in board.db, and exposes spawn / prompt / retire / list. Its wake loop
resumes idle owned agents when mail arrives for them. There is no budget
shutdown or key store yet (later steps).

Run it only from the standalone Web UI (``webui.py`` / ``./run.sh``): the
background Web UI started inside MCP server processes must not own agents.

providers.toml (mode 0600), both table styles are accepted:

    [providers.opencode]
    base_url = "http://127.0.0.1:4096"
    password = "..."

    [providers.cursor]
    api_key = "..."

Limits live in the ``settings`` table as JSON. Either one ``limits`` row with
the whole object, or separate rows named ``providers``, ``tokens_per_hour``
and ``per_project_max_agents``:

    {
      "providers": {
        "cursor":   {"enabled": true, "max_agents": 2, "allowed_models": ["composer-2.5"]},
        "opencode": {"enabled": true, "max_agents": 6, "allowed_models": ["*"]}
      },
      "tokens_per_hour": 2000000,
      "per_project_max_agents": 8
    }
"""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import credentials as credential_store  # noqa: E402
import server as board  # noqa: E402
from backends import (  # noqa: E402
    claude_backend,
    create_backend,
    cursor_backend,
    get_backend_class,
    opencode_backend,
    usage_total_tokens,
)

PROVIDERS_FILE = "providers.toml"
DEFAULT_MASTER_HANDLE = "master-agent"
MAX_BRIEF_BYTES = 16 * 1024
MAX_PROMPT_BYTES = 32 * 1024
MODELS_CACHE_TTL_S = 300.0
DEFAULT_ALLOWED_MODELS: dict[str, list[str]] = {
    "cursor": [cursor_backend.DEFAULT_MODEL, "composer-2.5"],
    "claude": list(claude_backend.DEFAULT_MODELS),
    "opencode": ["opencode/deepseek-v4.1-flash-free", "opencode/big-pickle"],
}

# Defaults mirror the example in plan.md. A provider missing from the settings
# table and from these defaults is treated as not configured, so test providers
# (for example "fake") must be enabled explicitly in settings.
DEFAULT_LIMITS: dict[str, Any] = {
    "providers": {
        "cursor": {
            "enabled": True,
            "max_agents": 2,
            "allowed_models": list(DEFAULT_ALLOWED_MODELS["cursor"]),
        },
        "claude": {
            "enabled": True,
            "max_agents": 2,
            "allowed_models": list(DEFAULT_ALLOWED_MODELS["claude"]),
            "auth_mode": "plan",
        },
        "opencode": {
            "enabled": True,
            "max_agents": 6,
            "allowed_models": list(DEFAULT_ALLOWED_MODELS["opencode"]),
        },
        "omniroute": {
            "enabled": False,
            "max_agents": 1,
            "allowed_models": ["*"],
        },
    },
    "tokens_per_hour": 2_000_000,
    "per_project_max_agents": 8,
}


class MasterServiceError(Exception):
    """A caller or provider problem the Web UI or an agent can read."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- config / limits


def default_limits() -> dict[str, Any]:
    return copy.deepcopy(DEFAULT_LIMITS)


def providers_path(home: Path | None = None) -> Path:
    return (home or board.HOME) / PROVIDERS_FILE


_LEGACY_SECRET_KEYS = frozenset(
    {"api_key", "api-key", "apikey", "password", "secret", "token", "access_token", "refresh_token"}
)
_EXTRA_CREDENTIAL_FIELDS: dict[str, tuple[str, ...]] = {"opencode": ("password",)}
_MODELS_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, str]]]] = {}
_MODELS_CACHE_LOCK = threading.Lock()


def _normalise_provider_id(value: Any) -> str:
    provider_id = str(value or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", provider_id):
        raise MasterServiceError(f"invalid provider id {value!r}")
    return provider_id


def _backend_credential_defs(provider_id: str) -> list[dict[str, Any]]:
    """Credential fields declared by a backend, without any set flags."""
    try:
        backend_cls = get_backend_class(provider_id)
        backend = backend_cls()
    except Exception:
        return []
    raw = getattr(backend, "credential_fields", []) or []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(
            {
                "name": name,
                "label": str(item.get("label") or name),
                "required": bool(item.get("required", True)),
            }
        )
    return out


def _secret_field_names(provider_id: str) -> set[str]:
    names = {field["name"].strip().lower() for field in _backend_credential_defs(provider_id)}
    names.update(_LEGACY_SECRET_KEYS)
    for extra in _EXTRA_CREDENTIAL_FIELDS.get(provider_id, ()):
        names.add(extra.strip().lower())
    return names


def _parse_provider_tables(raw: Any) -> dict[str, dict[str, Any]]:
    providers: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return providers
    for table_name in ("providers", "backends"):
        table = raw.get(table_name)
        if isinstance(table, dict):
            for raw_id, settings in table.items():
                provider = str(raw_id).strip().lower()
                if provider and isinstance(settings, dict):
                    providers.setdefault(provider, {}).update(settings)
    for raw_id, settings in raw.items():
        if raw_id in ("providers", "backends"):
            continue
        provider = str(raw_id).strip().lower()
        if provider and isinstance(settings, dict):
            providers.setdefault(provider, {}).update(settings)
    return providers


def _toml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_scalar(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(
            f"{key} = {_toml_scalar(item)}" for key, item in value.items() if isinstance(key, str)
        ) + " }"
    return json.dumps(str(value))


def _dump_provider_toml(providers: dict[str, dict[str, Any]]) -> str:
    lines: list[str] = []
    for provider_id in sorted(providers):
        cfg = providers[provider_id]
        if not isinstance(cfg, dict):
            continue
        lines.append(f"[providers.{provider_id}]")
        for key, value in cfg.items():
            if isinstance(key, str):
                lines.append(f"{key} = {_toml_scalar(value)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _strip_secret_toml_lines(text: str, secret_map: dict[str, set[str]]) -> tuple[str, int]:
    out: list[str] = []
    current: list[str] = []
    removed = 0
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and not stripped.startswith("[["):
            match = re.match(r"^\[([^\]]+)\]", stripped)
            if match:
                current = [
                    part.strip().strip("\"'").lower()
                    for part in match.group(1).split(".")
                ]
            out.append(line)
            continue
        match = re.match(
            r"^(\s*)(?:\"([^\"]+)\"|'([^']+)'|([A-Za-z0-9_-]+))\s*=", line
        )
        if match:
            key = (match.group(2) or match.group(3) or match.group(4) or "").strip().lower()
            provider = None
            if len(current) >= 2 and current[0] in ("providers", "backends"):
                provider = current[1]
            elif len(current) == 1 and current[0] not in ("providers", "backends"):
                provider = current[0]
            if provider and key in secret_map.get(provider, set()):
                removed += 1
                continue
        out.append(line)
    new_text = "\n".join(out)
    if text.endswith("\n") and new_text and not new_text.endswith("\n"):
        new_text += "\n"
    return new_text, removed


def _rewrite_providers_file(path: Path, text: str) -> None:
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=".providers-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(text)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception as exc:  # noqa: BLE001
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise MasterServiceError(f"could not rewrite {path} without legacy secrets: {exc}") from None


def load_providers(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load non-secret provider settings from providers.toml.

    The file must be mode 0600. Legacy secret keys are imported once into the
    OS keyring and removed from the file; without a working keyring the load is
    refused. Secret values are never returned, logged or put in an error.
    """
    path = Path(path) if path is not None else providers_path()
    try:
        info = path.stat()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise MasterServiceError(f"cannot read {path}: {exc}") from None
    if not stat.S_ISREG(info.st_mode):
        raise MasterServiceError(f"{path} must be a regular file with mode 0600")
    mode = stat.S_IMODE(info.st_mode)
    if mode != 0o600:
        raise MasterServiceError(
            f"{path} must have mode 0600 (currently {mode:04o}); run: chmod 600 {path}"
        )
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise MasterServiceError(f"cannot read {path}: {exc}") from None
    try:
        import tomllib

        raw = tomllib.loads(text)
    except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
        raise MasterServiceError("providers.toml needs Python 3.11+ (tomllib)") from None
    except Exception as exc:
        raise MasterServiceError(f"{path} is not valid TOML: {exc}") from None

    providers = _parse_provider_tables(raw)
    secret_map = {provider: _secret_field_names(provider) for provider in providers}
    legacy_secrets: list[tuple[str, str, str]] = []
    for provider, settings in providers.items():
        names = secret_map[provider]
        for key in list(settings):
            if isinstance(key, str) and key.strip().lower() in names:
                value = settings.pop(key)
                if isinstance(value, str) and value.strip():
                    legacy_secrets.append((provider, key, value))
    if not legacy_secrets:
        return providers

    reason = credential_store.unavailable_reason()
    if reason:
        raise MasterServiceError(
            f"{path} contains legacy secrets, but {reason}. "
            "Refusing to use secrets without the OS keyring; move them to the "
            "Provider manager or remove them from the file."
        )
    for provider, key, value in legacy_secrets:
        try:
            if credential_store.get(provider, key) is None:
                credential_store.set(provider, key, value)
        except credential_store.CredentialError as exc:
            raise MasterServiceError(
                f"could not import legacy credential {provider}.{key} into the OS keyring: {exc}"
            ) from None

    stripped, removed = _strip_secret_toml_lines(text, secret_map)
    expected_ok = False
    if removed:
        try:
            import tomllib

            expected_ok = _parse_provider_tables(tomllib.loads(stripped)) == providers
        except Exception:
            expected_ok = False
    if not expected_ok:
        stripped = _dump_provider_toml(providers)
    _rewrite_providers_file(path, stripped)
    return providers


def _merge_limits(target: dict[str, Any], payload: Any) -> None:
    if not isinstance(payload, dict):
        return
    providers = payload.get("providers")
    if isinstance(providers, dict):
        for raw_id, raw_cfg in providers.items():
            provider = str(raw_id).strip().lower()
            if not provider or not isinstance(raw_cfg, dict):
                continue
            current = target["providers"].setdefault(
                provider, {"enabled": False, "max_agents": 1, "allowed_models": []}
            )
            current.update(raw_cfg)
    for key in ("tokens_per_hour", "per_project_max_agents"):
        if key in payload:
            target[key] = payload[key]


def _normalise_limits(limits: dict[str, Any]) -> dict[str, Any]:
    providers: dict[str, dict[str, Any]] = {}
    raw_providers = limits.get("providers") if isinstance(limits.get("providers"), dict) else {}
    for raw_id, cfg in raw_providers.items():
        provider = str(raw_id).strip().lower()
        if not provider:
            continue
        cfg = cfg if isinstance(cfg, dict) else {}
        try:
            max_agents = max(0, int(cfg.get("max_agents", 0)))
        except (TypeError, ValueError):
            max_agents = 0
        raw_models = cfg.get("allowed_models")
        if isinstance(raw_models, str):
            raw_models = [raw_models]
        allowed = (
            [str(item).strip() for item in raw_models if str(item).strip()]
            if isinstance(raw_models, (list, tuple))
            else []
        )
        if provider == "cursor":
            allowed = list(dict.fromkeys(cursor_backend.canonical_model(item) for item in allowed))
        elif provider == "claude":
            allowed = list(dict.fromkeys(claude_backend.canonical_model(item) for item in allowed))
        row = {
            "enabled": bool(cfg.get("enabled", False)),
            "max_agents": max_agents,
            "allowed_models": allowed,
        }
        if provider == "claude":
            mode = claude_backend.normalize_auth_mode(cfg.get("auth_mode")) or "plan"
            row["auth_mode"] = mode
        providers[provider] = row
    out = dict(limits)
    out["providers"] = providers
    for key in ("tokens_per_hour", "per_project_max_agents"):
        try:
            out[key] = max(0, int(out.get(key, 0)))
        except (TypeError, ValueError):
            out[key] = 0
    return out


def load_limits(con) -> dict[str, Any]:
    """Read limits from the settings table (merged over the defaults)."""
    limits = default_limits()
    rows = {row["key"]: row["value"] for row in con.execute("SELECT key, value FROM settings")}
    for key in ("providers", "tokens_per_hour", "per_project_max_agents"):
        if key in rows:
            try:
                payload = json.loads(rows[key])
            except (TypeError, ValueError):
                raise MasterServiceError(f"settings row {key!r} is not valid JSON") from None
            _merge_limits(limits, {key: payload})
    if "limits" in rows:
        try:
            payload = json.loads(rows["limits"])
        except (TypeError, ValueError):
            raise MasterServiceError("settings row 'limits' is not valid JSON") from None
        _merge_limits(limits, payload)
    return _normalise_limits(limits)


def limits_public_dict(limits: dict[str, Any]) -> dict[str, Any]:
    return {
        "providers": {
            provider_id: {
                "enabled": bool(cfg["enabled"]),
                "max_agents": int(cfg["max_agents"]),
                "allowed_models": list(cfg["allowed_models"]),
                **({"auth_mode": cfg["auth_mode"]} if provider_id == "claude" and cfg.get("auth_mode") else {}),
            }
            for provider_id, cfg in sorted(limits["providers"].items())
        },
        "tokens_per_hour": int(limits["tokens_per_hour"]),
        "per_project_max_agents": int(limits["per_project_max_agents"]),
    }


def limits_snapshot(board_module=None) -> dict[str, Any]:
    board_module = board_module or board
    return limits_public_dict(board_module._read(load_limits))


def _patch_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MasterServiceError(f"{name} must be a whole number")
    if value < 0:
        raise MasterServiceError(f"{name} cannot be negative")
    return value


def _apply_limits_patch(current: dict[str, Any], patch: Any) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise MasterServiceError("limits body must be a JSON object")
    unknown = set(patch) - {"providers", "tokens_per_hour", "per_project_max_agents"}
    if unknown:
        raise MasterServiceError(f"unknown limits field: {sorted(unknown)[0]}")
    merged = copy.deepcopy(_normalise_limits(current))
    for key in ("tokens_per_hour", "per_project_max_agents"):
        if key in patch:
            merged[key] = _patch_int(key, patch[key])
    if "providers" in patch:
        raw_providers = patch["providers"]
        if not isinstance(raw_providers, dict):
            raise MasterServiceError("providers must be an object keyed by provider id")
        for raw_id, raw_cfg in raw_providers.items():
            provider_id = str(raw_id).strip().lower() if isinstance(raw_id, str) else ""
            if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", provider_id):
                raise MasterServiceError(f"invalid provider id {raw_id!r}")
            if not isinstance(raw_cfg, dict):
                raise MasterServiceError(f"providers.{provider_id} must be an object")
            allowed_cfg = {"enabled", "max_agents", "allowed_models"}
            if provider_id == "claude":
                allowed_cfg.add("auth_mode")
            unknown_cfg = set(raw_cfg) - allowed_cfg
            if unknown_cfg:
                raise MasterServiceError(
                    f"unknown limits field: providers.{provider_id}.{sorted(unknown_cfg)[0]}"
                )
            current_cfg = merged["providers"].get(provider_id)
            if current_cfg is None:
                current_cfg = {"enabled": False, "max_agents": 0, "allowed_models": []}
            cfg = copy.deepcopy(current_cfg)
            if "enabled" in raw_cfg:
                if not isinstance(raw_cfg["enabled"], bool):
                    raise MasterServiceError(
                        f"providers.{provider_id}.enabled must be true or false"
                    )
                cfg["enabled"] = raw_cfg["enabled"]
            if "max_agents" in raw_cfg:
                cfg["max_agents"] = _patch_int(
                    f"providers.{provider_id}.max_agents", raw_cfg["max_agents"]
                )
            if "allowed_models" in raw_cfg:
                models = raw_cfg["allowed_models"]
                if isinstance(models, str):
                    models = [models]
                if not isinstance(models, list):
                    raise MasterServiceError(
                        f"providers.{provider_id}.allowed_models must be a list of model names"
                    )
                cleaned: list[str] = []
                for item in models:
                    if not isinstance(item, str) or not item.strip():
                        raise MasterServiceError(
                            f"providers.{provider_id}.allowed_models must contain non-empty strings"
                        )
                    cleaned.append(item.strip())
                cfg["allowed_models"] = cleaned
            if provider_id == "claude" and "auth_mode" in raw_cfg:
                mode = claude_backend.normalize_auth_mode(raw_cfg.get("auth_mode"))
                if not mode:
                    raise MasterServiceError(
                        "providers.claude.auth_mode must be plan or api"
                    )
                cfg["auth_mode"] = mode
            merged["providers"][provider_id] = cfg
    return _normalise_limits(merged)


def update_limits_in_db(board_module, patch: Any) -> dict[str, Any]:
    """Validate and save a partial limits patch; returns the public limits shape."""
    board_module = board_module or board
    current = board_module._read(load_limits)
    updated = _apply_limits_patch(current, patch)
    text = json.dumps(updated)

    def work(con):
        con.execute(
            "INSERT INTO settings (key, value) VALUES ('limits', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (text,),
        )

    board_module._write(work)
    return limits_public_dict(updated)


# --------------------------------------------------------------------------- snapshot helpers

OWNED_PUBLIC_FIELDS = (
    "handle",
    "project",
    "room",
    "role",
    "provider",
    "model",
    "state",
    "stop_reason",
    "spawned_by",
    "created_at",
    "last_run_at",
    "last_error",
)


def _tokens_last_hour(board_module) -> tuple[dict[str, int], int]:
    cutoff = board_module._now_iso(-3600)

    def work(con):
        per_handle = {
            row["handle"]: int(row["total"] or 0)
            for row in con.execute(
                "SELECT handle, SUM(tokens) AS total FROM token_usage WHERE at >= ? GROUP BY handle",
                (cutoff,),
            )
        }
        total = con.execute(
            "SELECT COALESCE(SUM(tokens), 0) FROM token_usage WHERE at >= ?", (cutoff,)
        ).fetchone()[0]
        return per_handle, int(total or 0)

    return board_module._read(work)


BUDGET_WARNING_PERCENT = 80


def budget_prompt_text(board_module=None) -> str:
    """Current hourly token usage plus a warning at 80%."""
    board_module = board_module or board
    try:
        limits = board_module._read(load_limits)
        limit = int(limits.get("tokens_per_hour") or 0)
        _, used = _tokens_last_hour(board_module)
    except Exception:
        return ""
    if limit <= 0:
        return f"Token budget: {used} / no hourly limit tokens used this hour."
    # Floor once so the shown percent and the warning threshold always agree.
    pct = used * 100 // limit
    lines = [f"Token budget: {used} / {limit} tokens used this hour ({pct}%)."]
    if pct >= BUDGET_WARNING_PERCENT:
        lines.append(
            f"Warning: token usage has reached {BUDGET_WARNING_PERCENT}% of the hourly budget ({pct}%); "
            "stop and delegate remaining work to other agents."
        )
    return "\n".join(lines)


def owned_public_view(row: dict[str, Any], tokens_hour: int = 0) -> dict[str, Any]:
    view = {key: row.get(key) for key in OWNED_PUBLIC_FIELDS}
    rooms = row.get("rooms")
    if rooms is None:
        is_master = str(row.get("role") or "").strip().lower() == "master"
        rooms = [row["room"]] if row.get("room") and not is_master else []
    view["rooms"] = list(rooms)
    view["tokens_hour"] = int(tokens_hour)
    return view


def provider_is_known(provider_id: Any, board_module=None) -> bool:
    provider_id = _normalise_provider_id(provider_id)
    board_module = board_module or board
    try:
        limits = board_module._read(load_limits)
        if provider_id in limits["providers"]:
            return True
    except Exception:
        pass
    try:
        get_backend_class(provider_id)
        return True
    except Exception:
        pass
    try:
        if provider_id in load_providers():
            return True
    except Exception:
        pass
    return False


def provider_credential_fields(provider_id: Any) -> list[dict[str, Any]]:
    """Declared fields plus a set flag; never returns credential values."""
    provider_id = _normalise_provider_id(provider_id)
    out: list[dict[str, Any]] = []
    for field in _backend_credential_defs(provider_id):
        out.append(
            {
                "name": field["name"],
                "label": field["label"],
                "required": bool(field["required"]),
                "set": credential_store.get(provider_id, field["name"]) is not None,
            }
        )
    return out


def _extra_credential_values(provider_id: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in _EXTRA_CREDENTIAL_FIELDS.get(provider_id, ()):
        value = credential_store.get(provider_id, name)
        if value:
            out[name] = value
    return out


def _provider_credentials(provider_id: str) -> dict[str, str]:
    creds: dict[str, str] = {}
    for field in _backend_credential_defs(provider_id):
        value = credential_store.get(provider_id, field["name"])
        if value:
            creds[field["name"]] = value
    for name, value in _extra_credential_values(provider_id).items():
        creds.setdefault(name, value)
    return creds


def _provider_backend_settings(
    provider_id: str, providers_map: dict[str, dict[str, Any]] | None = None
) -> tuple[dict[str, Any], dict[str, str]]:
    providers_map = providers_map if providers_map is not None else load_providers()
    settings = dict(providers_map.get(provider_id, {}))
    creds = _provider_credentials(provider_id)
    if creds:
        settings["credentials"] = dict(creds)
        for extra in _EXTRA_CREDENTIAL_FIELDS.get(provider_id, ()):
            if creds.get(extra):
                settings[extra] = creds[extra]
    if provider_id == "claude":
        settings["auth_mode"] = claude_auth_mode()
    return settings, creds


def claude_auth_mode() -> str:
    """Saved Claude billing mode: plan (Pro login) or api (Console key)."""
    try:
        limits = board._read(load_limits)
        cfg = limits.get("providers", {}).get("claude") or {}
        mode = claude_backend.normalize_auth_mode(cfg.get("auth_mode"))
    except Exception:
        mode = ""
    return mode or "plan"


def _validate_credential_field(provider_id: Any, field: Any) -> tuple[str, dict[str, Any]]:
    provider_id = _normalise_provider_id(provider_id)
    if not provider_is_known(provider_id):
        raise MasterServiceError(f"provider {provider_id} is not available", 404)
    if not isinstance(field, str) or not field.strip():
        raise MasterServiceError("credential field is required")
    field = field.strip()
    defs = {item["name"]: item for item in _backend_credential_defs(provider_id)}
    if field not in defs:
        raise MasterServiceError(f"provider {provider_id} has no credential field {field!r}")
    return provider_id, defs[field]


def set_provider_credentials(provider_id: Any, values: Any) -> None:
    provider_id = _normalise_provider_id(provider_id)
    if not isinstance(values, dict) or not values:
        raise MasterServiceError("credential body must be a non-empty JSON object")
    validated: list[tuple[str, str]] = []
    for raw_field, raw_value in values.items():
        _, field_def = _validate_credential_field(provider_id, raw_field)
        field_id = str(field_def["name"])
        if not isinstance(raw_value, str) or not raw_value.strip():
            raise MasterServiceError(f"credential {field_id} must be a non-empty string")
        validated.append((field_id, raw_value))
    reason = credential_store.unavailable_reason()
    if reason:
        raise MasterServiceError(reason, 400)
    for field_id, value in validated:
        try:
            credential_store.set(provider_id, field_id, value)
        except credential_store.CredentialError as exc:
            raise MasterServiceError(str(exc), 400) from None


def delete_provider_credential(provider_id: Any, field: Any) -> bool:
    provider_id, _ = _validate_credential_field(provider_id, field)
    try:
        return credential_store.delete(provider_id, str(field).strip())
    except credential_store.CredentialError as exc:
        raise MasterServiceError(str(exc), 400) from None


def _detect_opencode() -> dict[str, Any]:
    try:
        info = opencode_backend.detect()
    except Exception:
        return {"installed": None, "path": None, "version": None}
    if not isinstance(info, dict):
        return {"installed": None, "path": None, "version": None}
    installed = info.get("installed")
    if installed is not None:
        installed = bool(installed)
    return {
        "installed": installed,
        "path": info.get("path"),
        "version": info.get("version"),
    }


def cursor_sdk_installed() -> bool:
    return bool(cursor_backend.detect().get("installed"))


def claude_sdk_installed() -> bool:
    return bool(claude_backend.detect().get("installed"))


def opencode_install_command() -> str | None:
    try:
        return opencode_backend.install_command()
    except Exception:
        return None


def _provider_public_status(
    provider_id: str,
    cfg: dict[str, Any] | None,
    active: dict[str, int],
    settings_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    cfg = cfg or {"enabled": False, "max_agents": 0, "allowed_models": []}
    auth_mode = "plan"
    if provider_id == "claude":
        auth_mode = claude_backend.normalize_auth_mode(cfg.get("auth_mode")) or "plan"
    fields = provider_credential_fields(provider_id)
    required_ok = all(not field["required"] or field["set"] for field in fields)
    installed: bool | None = None
    version: str | None = None
    path: str | None = None
    command: str | None = None
    if provider_id == "opencode":
        info = _detect_opencode()
        installed = info.get("installed")
        version = info.get("version")
        path = info.get("path")
        command = opencode_install_command()
    elif provider_id == "cursor":
        installed = cursor_sdk_installed()
        if installed:
            version = cursor_backend.detect().get("version")
        else:
            command = cursor_backend.install_command()
    elif provider_id == "claude":
        installed = claude_sdk_installed()
        if installed:
            version = claude_backend.detect().get("version")
        else:
            command = claude_backend.install_command()
    any_cred = any(field["set"] for field in fields) or bool(_extra_credential_values(provider_id))
    has_settings = provider_id in settings_map
    claude_login = False
    if provider_id == "claude":
        try:
            claude_login = bool(claude_backend.subscription_login_ready())
        except Exception:
            claude_login = False
    configured = bool(
        has_settings
        or any_cred
        or claude_login
        or (provider_id == "opencode" and installed is True)
    )
    if provider_id == "opencode":
        ready = bool(required_ok and installed is True)
    elif provider_id == "claude":
        env_key = bool(str(os.environ.get("ANTHROPIC_API_KEY") or "").strip())
        if auth_mode == "api":
            ready = bool(installed is True and (any_cred or env_key))
        else:
            ready = bool(installed is True and claude_login)
    else:
        ready = bool(required_ok and configured and installed is not False)
    payload = {
        "enabled": bool(cfg["enabled"]),
        "configured": configured,
        "max_agents": int(cfg["max_agents"]),
        "live_agents": int(active.get(provider_id, 0)),
        "allowed_models": list(cfg["allowed_models"]),
        "installed": installed,
        "version": version,
        "path": path,
        "ready": ready,
        "credential_fields": fields,
        "install_command": command,
    }
    if provider_id == "claude":
        payload["auth_mode"] = auth_mode
        payload["claude_login"] = claude_login
    return payload


def _provider_fallback_models(
    provider_id: str, provider_cfg: dict[str, Any] | None
) -> list[dict[str, str]]:
    names = list(DEFAULT_ALLOWED_MODELS.get(provider_id, []))
    if isinstance(provider_cfg, dict):
        current = provider_cfg.get("allowed_models")
        if isinstance(current, (list, tuple)):
            for item in current:
                if isinstance(item, str) and item.strip() and item.strip() != "*":
                    names.append(item.strip())
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for name in names:
        if name not in seen:
            seen.add(name)
            out.append({"id": name, "display_name": name})
    return out


def _collect_backend_models(
    board_module,
    provider_id: str,
    settings: dict[str, Any],
    backend_factory: Callable[[str, dict[str, Any]], Any],
) -> list[dict[str, str]]:
    backend = None
    try:
        backend = backend_factory(provider_id, settings)
        if provider_id == "opencode":
            info = _detect_opencode()
            if info.get("installed") is not True:
                return []
            connect = getattr(backend, "connect", None)
            if callable(connect):
                try:
                    connect(str(getattr(board_module, "HOME", HERE)))
                except Exception:
                    return []
        list_models = getattr(backend, "list_models", None)
        if not callable(list_models):
            return []
        rows = list_models() or []
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for row in rows:
            if isinstance(row, dict):
                mid = row.get("id")
                display = row.get("display_name")
            else:
                mid = getattr(row, "id", None)
                display = getattr(row, "display_name", None)
            mid = str(mid or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            out.append({"id": mid, "display_name": str(display or mid)})
        return out
    except Exception:
        return []
    finally:
        if backend is not None:
            close = getattr(backend, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass


def clear_models_cache() -> None:
    with _MODELS_CACHE_LOCK:
        _MODELS_CACHE.clear()


def provider_models(
    board_module=None, provider_id: Any = "", service: Any = None
) -> list[dict[str, str]]:
    """Live backend models (cached 5 min) or defaults plus allowed_models."""
    board_module = board_module or board
    provider_id = _normalise_provider_id(provider_id)
    if not provider_is_known(provider_id, board_module):
        raise MasterServiceError(f"provider {provider_id} is not available", 404)
    limits = board_module._read(load_limits)
    provider_cfg = limits["providers"].get(provider_id)
    cache_key = (
        str(getattr(board_module, "DB_PATH", "") or getattr(board_module, "HOME", "")),
        provider_id,
    )
    now = time.time()
    with _MODELS_CACHE_LOCK:
        cached = _MODELS_CACHE.get(cache_key)
    if cached is not None and now - cached[0] < MODELS_CACHE_TTL_S:
        return [dict(item) for item in cached[1]]
    try:
        providers_map = load_providers(
            service.providers_file if service is not None else None
        )
    except MasterServiceError:
        providers_map = {}
    models: list[dict[str, str]] = []
    try:
        settings, _ = _provider_backend_settings(provider_id, providers_map)
        if provider_id == "opencode":
            settings.setdefault("auto_start", False)
        factory = (
            service._backend_factory
            if service is not None
            else lambda provider, cfg: create_backend(provider, cfg)
        )
        models = _collect_backend_models(board_module, provider_id, settings, factory)
    except Exception:
        models = []
    if models:
        with _MODELS_CACHE_LOCK:
            _MODELS_CACHE[cache_key] = (now, [dict(item) for item in models])
        return [dict(item) for item in models]
    return _provider_fallback_models(provider_id, provider_cfg)


def snapshot(
    board_module=None,
    service: Any = None,
    *,
    project: Any = None,
    include_retired: bool = False,
) -> dict[str, Any]:
    """GET /api/owned payload. Works with or without a master service."""
    board_module = board_module or board
    if project is not None and not (isinstance(project, str) and not project.strip()):
        try:
            project = board_module._normalise_project(project)
        except Exception as exc:
            raise MasterServiceError(str(exc) or "invalid project") from None
    else:
        project = None
    limits = board_module._read(load_limits)
    config_error = None
    try:
        credentials = load_providers(service.providers_file if service is not None else None)
    except MasterServiceError as exc:
        credentials = {}
        config_error = str(exc)

    def db_read(con):
        params: list[Any] = []
        where: list[str] = []
        if project is not None:
            where.append("project = ?")
            params.append(project)
        if not include_retired:
            where.append("state != 'retired'")
        sql = "SELECT * FROM owned_agents"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at, handle"
        rows = []
        for row in con.execute(sql, tuple(params)):
            info = dict(row)
            info["rooms"] = board_module._owned_public_rooms(con, info)
            rows.append(info)
        active = {
            row["provider"]: int(row["count"] or 0)
            for row in con.execute(
                "SELECT provider, COUNT(*) AS count FROM owned_agents "
                "WHERE state = 'running' GROUP BY provider"
            )
        }
        return rows, active

    rows, active = board_module._read(db_read)
    if service is not None and hasattr(service, "reconcile_live_turns"):
        try:
            service.reconcile_live_turns()
            rows, active = board_module._read(db_read)
        except Exception:
            pass
    per_handle, tokens_hour = _tokens_last_hour(board_module)
    owned_views: list[dict[str, Any]] = []
    for row in rows:
        view = owned_public_view(row, per_handle.get(row["handle"], 0))
        if service is not None and hasattr(service, "turn_is_live") and service.turn_is_live(row["handle"]):
            view["state"] = "running"
            view["stop_reason"] = None
        pending_question = None
        if service is not None and hasattr(service, "live_state"):
            try:
                live = service.live_state(row["handle"])
            except Exception:
                live = None
            if isinstance(live, dict) and isinstance(live.get("pending_question"), dict):
                pending_question = live["pending_question"]
        view["pending_question"] = pending_question
        owned_views.append(view)
    providers: dict[str, dict[str, Any]] = {}
    provider_ids = sorted(set(limits["providers"]) | set(credentials))
    for provider_id in provider_ids:
        cfg = limits["providers"].get(provider_id)
        providers[provider_id] = _provider_public_status(
            provider_id, cfg, active, credentials
        )
    return {
        "service": {"running": service is not None},
        "usage": {
            "tokens_hour": tokens_hour,
            "tokens_per_hour": int(limits["tokens_per_hour"]),
        },
        "providers": providers,
        "owned": owned_views,
        "config_error": config_error,
    }


# --------------------------------------------------------------------------- MCP config


def agent_mcp_server(board_module=None, handle: str = "", room: str = "") -> dict[str, Any]:
    """The stdio agent-board MCP server entry handed to an owned agent."""
    board_module = board_module or board
    server_path = getattr(board_module, "__file__", None) or str(HERE / "server.py")
    env = {
        "AGENT_BOARD_HANDLE": str(handle),
        "AGENT_BOARD_ROOM": str(room),
    }
    home = getattr(board_module, "HOME", None)
    if home is not None:
        env["AGENT_BOARD_HOME"] = str(home)
    db_path = getattr(board_module, "DB_PATH", None)
    if db_path is not None:
        env["AGENT_BOARD_DB"] = str(db_path)
    return {
        "command": sys.executable,
        "args": [str(Path(server_path).resolve())],
        "env": env,
    }


# One master service owns a board database. A second process must not run
# startup recovery, which marks every running agent service-down.
_MASTER_LOCKS: dict[str, dict[str, Any]] = {}
_MASTER_LOCKS_GUARD = threading.Lock()


def _master_lock_key(board_module) -> str:
    db_path = Path(getattr(board_module, "DB_PATH"))
    try:
        return str(db_path.expanduser().resolve())
    except OSError:
        return str(db_path)


def acquire_master_lock(board_module) -> bool:
    """Take the board's master lock. Return True when this call acquired it.

    A later MasterService in the same process shares the lock and returns
    False so it does not repeat startup recovery. Another process raises.
    """
    key = _master_lock_key(board_module)
    with _MASTER_LOCKS_GUARD:
        held = _MASTER_LOCKS.get(key)
        if held is not None:
            held["refs"] += 1
            return False
        lock_path = Path(key + ".master.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = open(lock_path, "a+", encoding="utf-8")
        if fcntl is not None:
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fd.close()
                raise MasterServiceError(
                    "master service already running for this board", 409
                ) from None
        fd.seek(0)
        fd.truncate()
        fd.write(str(os.getpid()))
        fd.flush()
        _MASTER_LOCKS[key] = {"fd": fd, "refs": 1}
        return True


def release_master_lock(board_module) -> None:
    release_master_lock_key(_master_lock_key(board_module))


def release_master_lock_key(key: str) -> None:
    with _MASTER_LOCKS_GUARD:
        held = _MASTER_LOCKS.get(key)
        if held is None:
            return
        held["refs"] -= 1
        if held["refs"] > 0:
            return
        fd = held["fd"]
        if fcntl is not None:
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            fd.close()
        except OSError:
            pass
        _MASTER_LOCKS.pop(key, None)


OWNED_TURN_RULES = (
    "The board wakes you when mail needs you and shows you busy while your turn "
    "runs, so never post status messages, never run client/idle.py and never "
    "board_wait. If an ask already has an answer, ignore it and never post another "
    "answer. Claim a file only right before you edit it and board_release it as soon as "
    "that edit is done (never claim files for later work); answering or releasing a task "
    "releases your claims. Post what you did with board_post, then end your turn. "
    "Do not open windows or use the human's desktop, keyboard, or mouse unless the human tells you to."
)
WAKE_PREVIEW_LIMIT = 10
WAKE_BODY_PREVIEW = 200


def agent_first_prompt(
    handle: str,
    room: str,
    brief: Any = "",
    role: str = "worker",
    project: str = "",
    rooms: list[str] | None = None,
) -> str:
    """The first prompt an owned agent gets: its brief plus its board identity."""
    if role == "master":
        intro = (
            f"you are {handle}, the master agent of project {project or 'this project'}, with "
            f"home room #{room}. By default the master must not do implementation work itself: "
            "do not edit files, run commands or build features unless the human explicitly "
            "tells you to. Otherwise you answer questions and coordinate the project by "
            "delegating work to project agents. "
            "The human talks to you directly from the board's Swarm page: answer them in your "
            "reply and use board_inbox, board_read and board_post to follow and coordinate the "
            "project's rooms. When the human asks for work, post a kind=task to the project's "
            f"dev room (#{room} unless there is a dedicated dev room) with a clear spec and end "
            f"your turn so an agent can pick it up. You are woken when someone explicitly "
            f"references you as @{handle}, addresses a message to you, or replies to one of "
            f"your posts. Unaddressed asks, tasks, human posts and @everyone do not wake you. "
            f"Regular room messages will not wake you. You need to be @{handle}, unless the "
            f"message replies to one of your posts. "
            f"{board.MASTER_IMAGE_INSTRUCTIONS} "
            f"{OWNED_TURN_RULES}"
        )
    elif rooms is not None and len(rooms) == 0:
        intro = (
            f"you are {handle}, and you are not linked to any room right now. "
            "You will not get mail or wake until the human links a room in the swarm panel. "
            f"{OWNED_TURN_RULES}"
        )
    elif rooms is not None and len(rooms) > 1:
        listed = ", ".join(f"#{name}" for name in rooms)
        inbox = f'board_inbox(project="{project}")' if project else "board_inbox"
        intro = (
            f"you are {handle} in #{rooms[0]}, linked to rooms {listed}, use {inbox} "
            f"or pass room= to your board tools to read your messages. {OWNED_TURN_RULES}"
        )
    else:
        intro = f"you are {handle} in #{room}, use board_inbox to read your messages. {OWNED_TURN_RULES}"
    text = str(brief or "").strip()
    return f"{text}\n\n{intro}" if text else intro


GIT_CHAT_COMMANDS = ("push", "pull")

_GIT_CONFLICT_HINTS = (
    "conflict",
    "automatic merge failed",
    "fix conflicts",
    "could not apply",
    "resolve all conflicts manually",
    "not concluded your merge",
    "non-fast-forward",
    "fetch first",
    "diverging branches",
    "divergent branches",
    "need to specify how to reconcile",
    "not possible to fast-forward",
)

_GIT_PULL_STRATEGY_HINTS = (
    "need to specify how to reconcile",
    "divergent branches",
    "not possible to fast-forward",
    "non-fast-forward",
)


def parse_git_chat_command(text: Any) -> str:
    """Return 'push' or 'pull' for a master-chat git command, else ''.

    LarpIDE style: the command is the whole message (`push`, `pull`); a
    leading slash (`/push`, `/pull`) and case are accepted too.
    """
    raw = str(text or "").strip().lower()
    if raw.startswith("/"):
        raw = raw[1:].strip()
    return raw if raw in GIT_CHAT_COMMANDS else ""


def _clean_commit_message(text: Any) -> str:
    """Strip fences/quotes/labels a model wraps around a commit message."""
    body = str(text or "").strip()
    if not body:
        return ""
    if body.startswith("```"):
        lines = body.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        body = "\n".join(lines).strip()
    if len(body) >= 2 and body[0] == body[-1] and body[0] in {"'", '"'}:
        body = body[1:-1].strip()
    for prefix in ("commit message:", "message:", "commit:"):
        if body.lower().startswith(prefix):
            body = body[len(prefix):].strip()
            break
    return body.strip()


def _git_run(cwd: Path, *args: str, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "GIT_EDITOR": "true"},
    )


def _git_output(proc: subprocess.CompletedProcess[str]) -> str:
    return (proc.stderr or proc.stdout or "").strip()


def _looks_like_conflict(text: str) -> bool:
    low = (text or "").lower()
    return any(hint in low for hint in _GIT_CONFLICT_HINTS)


def _is_git_repo(cwd: Path) -> bool:
    proc = _git_run(cwd, "rev-parse", "--is-inside-work-tree")
    return proc.returncode == 0 and (proc.stdout or "").strip() == "true"


def _ahead_count(cwd: Path) -> int:
    proc = _git_run(cwd, "rev-list", "--count", "@{upstream}..HEAD")
    if proc.returncode != 0:
        return 0
    try:
        return max(0, int((proc.stdout or "0").strip()))
    except ValueError:
        return 0


def _project_cwd(proj: dict[str, Any]) -> Path:
    raw = (proj.get("root_path") or "").strip()
    cwd = Path(raw).expanduser() if raw else HERE
    if not cwd.is_absolute():
        cwd = HERE / cwd
    try:
        cwd = cwd.resolve()
    except OSError as exc:
        raise MasterServiceError(f"invalid project folder: {exc}") from None
    if not cwd.exists():
        raise MasterServiceError(f"project folder does not exist: {cwd}")
    if not cwd.is_dir():
        raise MasterServiceError(f"project folder is not a directory: {cwd}")
    return cwd


# --------------------------------------------------------------------------- chat images

CHAT_IMAGE_MAX_BYTES = 8 * 1024 * 1024
CHAT_IMAGE_MAX_PER_REPLY = 12
CHAT_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")
_CHAT_IMAGE_RE = re.compile(
    r"!\[([^\]\r\n]*)\]\([ \t]*((?:<[^>\r\n]+>[^)\r\n]*|(?:[^()\r\n]|\([^()\r\n]*\))+?))[ \t]*\)"
)
_CHAT_CODE_RE = re.compile(
    r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*\1[ \t]*$|\Z)|(`+)(?!`)[^\n]*?(?<!`)\2(?!`)"
)
_CHAT_TITLE_RE = re.compile(r"""\s+(?:"[^"]*"|'[^']*')\s*$""")
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


class ChatImageError(ValueError):
    pass


def _sniff_image(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM") and len(data) > 26:
        return ".bmp"
    return ""


def _chat_image_target(raw: str) -> str:
    target = raw.strip()
    if target.startswith("<") and ">" in target:
        return target[1:target.index(">")].strip()
    return _CHAT_TITLE_RE.sub("", target).strip()


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def chat_image_roots(project_root: Any) -> list[Path]:
    """Folders a master agent may attach local images from."""
    candidates = [Path(str(project_root or HERE)).expanduser(), Path(tempfile.gettempdir())]
    if os.name == "posix":
        candidates += [Path("/tmp"), Path("/var/tmp")]
    roots: list[Path] = []
    for candidate in candidates:
        if not candidate.is_absolute():
            candidate = HERE / candidate
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved.is_dir() and resolved not in roots:
            roots.append(resolved)
    return roots


def _local_image_path(target: str, project_root: Path) -> Path:
    if target.lower().startswith("file:"):
        parsed = urlparse(target)
        if parsed.netloc not in ("", "localhost"):
            raise ChatImageError("only local files can be attached")
        target = unquote(parsed.path)
        if os.name == "nt" and re.match(r"^/[A-Za-z]:", target):
            target = target[1:]
    elif _URL_SCHEME_RE.match(target) and not re.match(r"^[A-Za-z]:[\\/]", target):
        raise ChatImageError("remote images are not shown")
    elif target.startswith("//"):
        raise ChatImageError("remote images are not shown")
    if not target or "\x00" in target:
        raise ChatImageError("missing path")
    path = Path(target).expanduser()
    if not path.is_absolute():
        path = project_root / path
    if "%" in target and not path.exists():
        decoded = Path(unquote(target)).expanduser()
        path = decoded if decoded.is_absolute() else project_root / decoded
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        raise ChatImageError("file not found") from None


def _read_chat_image(path: Path, roots: list[Path]) -> bytes:
    if not any(_inside(path, root) for root in roots):
        raise ChatImageError("only images in the project folder or temp folder can be attached")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise ChatImageError("file not found") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ChatImageError("not a file")
        proc = f"/proc/self/fd/{handle.fileno()}"
        if os.path.exists(proc):
            opened = Path(os.path.realpath(proc))
            if not any(_inside(opened, root) for root in roots):
                raise ChatImageError("only images in the project folder or temp folder can be attached")
        if info.st_size > CHAT_IMAGE_MAX_BYTES:
            raise ChatImageError("image is over the 8 MB limit")
        data = handle.read(CHAT_IMAGE_MAX_BYTES + 1)
    if len(data) > CHAT_IMAGE_MAX_BYTES:
        raise ChatImageError("image is over the 8 MB limit")
    return data


def store_chat_image(target: str, uploads: Path, project_root: Any) -> str:
    """Copy a local image into uploads (or reuse one already there); return its stored name."""
    uploads = Path(uploads)
    if target.startswith("/uploads/"):
        name = unquote(target[len("/uploads/"):])
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise ChatImageError("invalid uploads path")
        stored = uploads / name
        if stored.is_symlink() or not stored.is_file():
            raise ChatImageError("no such image in uploads")
        if not name.lower().endswith(CHAT_IMAGE_EXTS):
            raise ChatImageError("not a supported image")
        return name
    root = Path(str(project_root or HERE)).expanduser()
    if not root.is_absolute():
        root = HERE / root
    path = _local_image_path(target, root)
    upload_root = uploads.resolve()
    if path.parent == upload_root:
        return store_chat_image(f"/uploads/{path.name}", uploads, project_root)
    data = _read_chat_image(path, chat_image_roots(root))
    ext = _sniff_image(data)
    if not ext:
        raise ChatImageError("not a PNG, JPEG, GIF, WebP or BMP image")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", path.stem).strip(".-")[:70] or "image"
    name = f"{hashlib.sha256(data).hexdigest()[:12]}-{stem}{ext}"
    dest = uploads / name
    try:
        uploads.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink() or not dest.is_file() or dest.read_bytes() != data:
            fd, tmp = tempfile.mkstemp(prefix=".chat-", dir=uploads)
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(data)
                os.replace(tmp, dest)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
    except OSError as exc:
        raise ChatImageError(f"could not save the image ({exc.strerror or exc})") from None
    return name


def attach_chat_images(text: str, uploads: Path, project_root: Any) -> str:
    """Rewrite Markdown images in a master reply to point at copies in uploads."""
    if not text or "![" not in text:
        return text
    code = [(m.start(), m.end()) for m in _CHAT_CODE_RE.finditer(text)]
    count = 0

    def replace(match: re.Match) -> str:
        nonlocal count
        if any(start <= match.start() < end for start, end in code):
            return match.group(0)
        count += 1
        if count > CHAT_IMAGE_MAX_PER_REPLY:
            return f"{match.group(0)} (image not shown: at most {CHAT_IMAGE_MAX_PER_REPLY} per reply)"
        try:
            name = store_chat_image(_chat_image_target(match.group(2)), uploads, project_root)
        except ChatImageError as exc:
            return f"{match.group(0)} (image not shown: {exc})"
        return f"![{match.group(1)}](/uploads/{name})"

    return _CHAT_IMAGE_RE.sub(replace, text)


def _turn_view(row: dict[str, Any]) -> dict[str, Any]:
    # Tool calls are live-only: they stream while a turn runs and are never
    # replayed from history after the turn ends.
    return {
        "id": row["id"],
        "at": row["at"],
        "role": row["role"],
        "source": row.get("source"),
        "text": row["text"],
        "tools": [],
        "tokens": row.get("tokens"),
    }


def wake_prompt(
    handle: str,
    room: str | list[str],
    due: list[dict[str, Any]],
    budget: str | None = None,
    project: str = "",
    multi_room: bool = False,
) -> str:
    """The prompt that wakes an idle owned agent: who it is plus a preview of its mail."""
    rooms = [str(item) for item in room] if isinstance(room, (list, tuple)) else [str(room or "")]
    rooms = [name for name in rooms if name]
    where = ", ".join(f"#{name}" for name in rooms) if rooms else "no rooms"
    lines = [f"agent-board: new mail for {handle} in {where}."]
    multiple = len(rooms) > 1
    for row in due[:WAKE_PREVIEW_LIMIT]:
        body = " ".join(str(row.get("body") or "").split())
        if len(body) > WAKE_BODY_PREVIEW:
            body = body[: WAKE_BODY_PREVIEW - 1] + "…"
        target = f" to {row['to_author']}" if row.get("to_author") else ""
        room_tag = f"#{row['room']} " if multiple and row.get("room") else ""
        lines.append(f"  {room_tag}#{row['seq']} {row['kind']} from {row['author']}{target}: {body}")
    if len(due) > WAKE_PREVIEW_LIMIT:
        lines.append(f"  (+{len(due) - WAKE_PREVIEW_LIMIT} more)")
    inbox = f'board_inbox(project="{project}")' if multi_room and project else "board_inbox"
    lines.append(f"Call {inbox} to read it in full and handle it. {OWNED_TURN_RULES}")
    budget_text = budget_prompt_text() if budget is None else str(budget).strip()
    if budget_text:
        lines.append(budget_text)
    return "\n".join(lines)


_MENTION_RE = re.compile(r"(?:^|[^A-Za-z0-9_.:-])@([A-Za-z0-9_.:-]+)")


def body_mentions_handle(body: Any, handle: str) -> bool:
    """True when body has an @mention of handle (exact, trailing punctuation ignored)."""
    wanted = str(handle or "").strip().lower()
    if not wanted:
        return False
    for match in _MENTION_RE.finditer(str(body or "")):
        if match.group(1).rstrip(".:-").lower() == wanted:
            return True
    return False


def reply_to_author(con, reply_to: Any, handle: str) -> bool:
    """True when reply_to names a message written by handle."""
    wanted = str(handle or "").strip()
    if not wanted or reply_to is None or reply_to == "":
        return False
    try:
        seq = int(reply_to)
    except (TypeError, ValueError):
        return False
    row = con.execute(
        "SELECT author FROM messages WHERE seq = ?",
        (seq,),
    ).fetchone()
    return bool(row) and str(row["author"]) == wanted


def due_mail(
    con,
    agent: dict[str, Any],
    after_seq: int = 0,
    rooms: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Messages that should wake an owned agent, oldest first.

    Workers are due messages addressed to them, plus unaddressed asks, tasks and
    human posts in their linked rooms. A worker with no linked rooms has no due
    mail. A master is due when explicitly referenced: addressed to it
    (to_author), @mentioned by handle in the body, or replying to one of its
    posts. Unaddressed asks, tasks, human posts and @everyone do not wake a
    master.

    Own posts, status posts (quiet), asks and tasks that already have an answer,
    and anything older than the agent or already delivered by board_inbox are
    skipped.
    """
    handle = agent["handle"]
    is_master = str(agent.get("role") or "").strip().lower() == "master"
    room_list = [str(agent.get("room") or "")] if rooms is None else [str(r) for r in rooms]
    room_list = [name for name in room_list if name]
    if not room_list:
        return []
    due: list[dict[str, Any]] = []
    for room in room_list:
        member = con.execute(
            "SELECT cursor FROM members WHERE room = ? AND author = ?",
            (room, handle),
        ).fetchone()
        threshold = max(int(member["cursor"]) if member else 0, int(after_seq or 0))
        sql = (
            "SELECT m.seq, m.room, m.author, m.kind, m.to_author, m.body, m.reply_to FROM messages m "
            "WHERE m.room = ? AND m.seq > ? AND m.author != ? AND m.created_at >= ? "
            "AND m.kind != 'status' "
            "AND NOT (m.kind IN ('ask', 'task') AND EXISTS ("
            "SELECT 1 FROM messages a WHERE a.room = m.room AND a.reply_to = m.seq "
            "AND a.kind = 'answer')) "
        )
        params: list[Any] = [room, threshold, handle, agent["created_at"]]
        if is_master:
            sql += (
                "AND (m.to_author = ? OR instr(lower(m.body), lower(?)) > 0 "
                "OR EXISTS ("
                "SELECT 1 FROM messages parent "
                "WHERE parent.seq = m.reply_to AND parent.room = m.room AND parent.author = ?"
                ")) "
            )
            params.extend([handle, f"@{handle}", handle])
        else:
            sql += (
                "AND (m.to_author = ? OR (m.to_author IS NULL AND "
                "(m.kind IN ('ask', 'task') OR m.author = 'human'))) "
            )
            params.append(handle)
        sql += "ORDER BY m.seq"
        if not is_master:
            sql += " LIMIT 50"
        count = 0
        for row in con.execute(sql, tuple(params)):
            item = dict(row)
            if is_master and item.get("to_author") != handle and not body_mentions_handle(
                item.get("body"), handle
            ) and not reply_to_author(con, item.get("reply_to"), handle):
                continue
            due.append(item)
            count += 1
            if not is_master and count >= 50:
                break
    due.sort(key=lambda item: item["seq"])
    return due if is_master else due[:50]


def agent_mcp_servers(board_module=None, handle: str = "", room: str = "") -> dict[str, Any]:
    """Canonical ``mcp_servers`` mapping for backend.create(…)/resume(…)."""
    return {"agent-board": agent_mcp_server(board_module, handle, room)}


def owned_agent_settings(board_module=None, handle: str = "", room: str = "") -> dict[str, Any]:
    """Provider settings that point an owned agent at agent-board's MCP server."""
    return {
        "handle": str(handle),
        "room": str(room),
        "mcpServers": agent_mcp_servers(board_module, handle, room),
    }


# --------------------------------------------------------------------------- service


_PATH_KEYS = ("path", "filePath", "file_path", "target_file", "targetFile", "target_directory", "targetDirectory")
_EDIT_TOOLS = {"write", "writefile", "strreplace", "searchreplace", "editnotebook", "delete", "deletefile", "edit", "applypatch", "patch", "multiedit"}


def _tool_event(name: str, args: Any) -> dict[str, Any]:
    """One-line label and kind for a tool call (ported from LarpIDE's display._tool_label)."""
    low = name.lower().replace("_", "")
    args = args if isinstance(args, dict) else {}
    path = next((args[k] for k in _PATH_KEYS if isinstance(args.get(k), str) and args.get(k)), None)
    command = args.get("command") if isinstance(args.get("command"), str) else None
    pattern = args.get("pattern") or args.get("globPattern") or args.get("query") or args.get("searchTerm")
    url = args.get("url")
    if low in _EDIT_TOOLS or low.endswith("edittoolcall"):
        kind = "edit"
        verb = "rm" if "delete" in low else ("write" if low.startswith("write") else "edit")
        label = f"{verb} {path}" if path else name
    elif command and "edit" not in low and "read" not in low:
        kind, label = "command", f"$ {command}"
    elif low in {"read", "readfile"} or low.endswith("readtoolcall"):
        kind, label = "read", f"read {path}" if path else name
    elif "grep" in low or low == "rg":
        kind, label = "search", f"rg {pattern!r} {path or '.'}" if pattern else name
    elif "glob" in low:
        kind, label = "search", f"find {pattern}" if pattern else name
    elif "web" in low and (url or pattern):
        kind, label = "web", f"fetch {url or pattern}"
    else:
        kind = "tool"
        label = f"{name} {path}" if path else name
    if len(label) > 300:
        label = label[:299] + "…"
    return {"name": name, "kind": kind, "label": label}


def _msg_field(message: Any, name: str, default: Any = None) -> Any:
    if isinstance(message, dict):
        return message.get(name, default)
    return getattr(message, name, default)


def _command_from_args(args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    for key in ("command", "cmd"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (list, tuple)) and value:
            return " ".join(str(part) for part in value)
    return ""


def _thinking_chunk(message: Any) -> str:
    text = _msg_field(message, "text")
    if not isinstance(text, str) or not text:
        payload = _msg_field(message, "message")
        if isinstance(payload, dict):
            text = payload.get("text")
        elif payload is not None:
            text = getattr(payload, "text", None)
    return str(text) if text is not None else ""


def _tool_output_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("output", "stdout", "content", "text", "message"):
            item = value.get(key)
            if isinstance(item, str) and item:
                return item
        content = value.get("content")
        if isinstance(content, (list, tuple)):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    if block.get("text"):
                        parts.append(str(block["text"]))
                elif getattr(block, "text", None):
                    parts.append(str(getattr(block, "text")))
            return "".join(parts)
    return ""


def _stream_output_text(message: Any) -> str:
    result = _msg_field(message, "result")
    if result is None:
        result = _msg_field(message, "text")
    return _tool_output_text(result)


def _assistant_text(message: Any) -> str:
    inner = _msg_field(message, "message")
    content = _msg_field(inner, "content") if inner is not None else None
    parts: list[str] = []
    if isinstance(content, (list, tuple)):
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
            elif getattr(block, "type", None) == "text":
                parts.append(str(getattr(block, "text", "") or ""))
    if parts:
        return "".join(parts)
    direct = _msg_field(message, "text")
    return str(direct) if isinstance(direct, str) else ""


def _accepts_keyword(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    if name in sig.parameters:
        return True
    return any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in sig.parameters.values()
    )


def _invoke_backend(
    fn: Callable[..., Any],
    *args: Any,
    credentials: Any = None,
    **kwargs: Any,
) -> Any:
    if credentials is not None and _accepts_keyword(fn, "credentials"):
        kwargs["credentials"] = credentials
    return fn(*args, **kwargs)


RETRYABLE_STOP_REASONS = frozenset({"error", "service-down"})


def _human_can_retry(row: dict[str, Any], source: str) -> bool:
    """A human prompt retries an agent that a provider failure stopped."""
    return source == "human" and (row.get("stop_reason") or "") in RETRYABLE_STOP_REASONS


class MasterService:
    """Skeleton master service: spawn/prompt/retire/list owned agents."""

    def __init__(
        self,
        board_module=None,
        *,
        providers_file: Path | str | None = None,
        backend_factory: Callable[[str, dict[str, Any]], Any] | None = None,
    ):
        self.board = board_module or board
        self.providers_file = (
            Path(providers_file) if providers_file is not None else providers_path(self.board.HOME)
        )
        self._backend_factory = backend_factory or self._default_backend_factory
        self._lock = threading.RLock()
        self._live_tools: dict[str, list[dict[str, Any]]] = {}
        self._live_state: dict[str, dict[str, Any]] = {}
        self._backends: dict[str, Any] = {}
        # Highest seq each agent was already woken for, so an agent that skips
        # board_inbox is not woken again for the same mail.
        self._wake_seen: dict[str, int] = {}
        self._waking: set[str] = set()
        # Handles whose queued (not yet active) prompt was cancelled.
        self._waking_cancel: set[str] = set()
        self._wake_stop = threading.Event()
        self._wake_thread: threading.Thread | None = None
        self._budget_blocked = False
        # Turns currently running: handle -> {run, cancel_requested, done, ...}
        self._active: dict[str, dict[str, Any]] = {}
        # Handles running a master-chat git command right now.
        self._git_active: set[str] = set()
        # Handles the wake loop leaves alone while a handoff owns them.
        self._wake_hold: set[str] = set()
        self._wake_paused = False
        self._owns_master_lock = False
        self._master_lock_key = ""

        def recover(con):
            interrupted = [
                row["handle"]
                for row in con.execute("SELECT handle FROM owned_agents WHERE state = 'running'")
            ]
            con.execute(
                "UPDATE owned_agents SET state = 'stopped', stop_reason = 'service-down' "
                "WHERE state = 'running'"
            )
            return interrupted

        # A turn cannot survive a service restart: clear stale running rows.
        # Only the process that owns the board lock may do that. A second
        # board pointed at the same database must leave live turns alone.
        acquired = acquire_master_lock(self.board)
        self._owns_master_lock = True
        self._master_lock_key = _master_lock_key(self.board)
        try:
            self.interrupted_at_start = self.board._write(recover) if acquired else []
            import handoff_service  # noqa: PLC0415

            self.handoffs = handoff_service.HandoffManager(self, sys.modules[__name__])
        except Exception:
            self._owns_master_lock = False
            release_master_lock_key(self._master_lock_key)
            self._master_lock_key = ""
            raise

    @staticmethod
    def _default_backend_factory(provider: str, settings: dict[str, Any]):
        return create_backend(provider, settings)

    # -- small helpers ---------------------------------------------------

    @staticmethod
    def _norm(normalise: Callable[[Any], str], value: Any) -> str:
        try:
            return normalise(value)
        except Exception as exc:
            message = str(exc) or "invalid value"
            raise MasterServiceError(message) from None

    def _home_room(self, project: str) -> str:
        """The master's home room: the project's first room, or a new one.

        A master is above rooms, so a project with no rooms yet still gets a
        master: the service creates a dedicated ``<project>-master`` room for
        its inbox and wake mail. Workers still need an existing room.
        """

        def first_room(con):
            project_row = con.execute(
                "SELECT id FROM projects WHERE id = ?", (project,)
            ).fetchone()
            if project_row is None:
                raise MasterServiceError(f"project {project} does not exist", 404)
            return con.execute(
                "SELECT id FROM rooms WHERE project = ? ORDER BY created_at, id LIMIT 1",
                (project,),
            ).fetchone()

        row = self.board._read(first_room)
        if row is not None:
            return row["id"]

        def create_home(con):
            row = con.execute(
                "SELECT id FROM rooms WHERE project = ? ORDER BY created_at, id LIMIT 1",
                (project,),
            ).fetchone()
            if row is not None:
                return row["id"]
            stem = f"{project[:57].rstrip('-')}-master"
            candidate = stem
            suffix = 2
            while con.execute(
                "SELECT 1 FROM rooms WHERE id = ?", (candidate,)
            ).fetchone() is not None:
                tail = f"-{suffix}"
                candidate = f"{stem[: 64 - len(tail)].rstrip('-')}{tail}"
                suffix += 1
            con.execute(
                "INSERT INTO rooms (id, created_at, purpose, project) VALUES (?, ?, ?, ?)",
                (candidate, self.board._now_iso(), "Master agent home room", project),
            )
            return candidate

        return self.board._write(create_home)

    def _project_and_room(self, project: str, room: str) -> dict[str, Any]:
        def work(con):
            row = con.execute(
                "SELECT id, name, root_path FROM projects WHERE id = ?", (project,)
            ).fetchone()
            if row is None:
                raise MasterServiceError(f"project {project} does not exist", 404)
            room_row = con.execute(
                "SELECT id, project FROM rooms WHERE id = ?", (room,)
            ).fetchone()
            if room_row is None:
                raise MasterServiceError(f"room {room} does not exist", 404)
            if room_row["project"] != project:
                raise MasterServiceError(
                    f"room {room} belongs to project {room_row['project']}, not {project}"
                )
            return dict(row)

        return self.board._read(work)

    def _next_handle(self, con, provider: str, bare_first: bool = False) -> str:
        prefix = re.sub(r"[^a-z0-9-]+", "-", provider.lower()).strip("-") or "agent"
        taken = {row["handle"] for row in con.execute("SELECT handle FROM owned_agents")}
        taken.update(row["author"] for row in con.execute("SELECT DISTINCT author FROM members"))
        taken.add("human")
        taken.add(getattr(self.board, "SYSTEM_AUTHOR", "agent-board"))
        taken.update(self.handoffs.reserved_handles(con))
        max_len = int(getattr(self.board, "AUTHOR_MAX", 64))
        if bare_first and prefix[:max_len] not in taken:
            return prefix[:max_len]
        for number in range(2 if bare_first else 1, 10000):
            suffix = f"-{number}"
            stem = prefix[: max(1, max_len - len(suffix))]
            candidate = f"{stem}{suffix}"
            if candidate not in taken:
                return candidate
        raise MasterServiceError("could not allocate an owned agent handle")

    def _get_agent(self, handle: str) -> dict[str, Any]:
        def work(con):
            row = con.execute("SELECT * FROM owned_agents WHERE handle = ?", (handle,)).fetchone()
            if row is None:
                raise MasterServiceError(f"owned agent {handle} does not exist", 404)
            return dict(row)

        return self.board._read(work)

    def _provider_busy_count(self, provider_id: str, exclude: str = "") -> int:
        """How many owned agents of this provider currently hold a busy slot."""
        exclude = str(exclude or "")

        def work(con):
            handles = {
                row["handle"]
                for row in con.execute(
                    "SELECT handle FROM owned_agents WHERE provider = ? AND state = 'running'",
                    (provider_id,),
                )
            }
            for handle, active in self._active.items():
                if active is not None and not active["done"].is_set():
                    handles.add(handle)
            handles.update(self._waking)
            if exclude:
                handles.discard(exclude)
            if not handles:
                return 0
            placeholders = ",".join("?" for _ in handles)
            return con.execute(
                f"SELECT COUNT(*) FROM owned_agents WHERE provider = ? AND handle IN ({placeholders})",
                (provider_id, *handles),
            ).fetchone()[0]

        return int(self.board._read(work) or 0)

    def _require_concurrent_slot(self, row: dict[str, Any]) -> None:
        """Refuse a new busy turn when this provider is already at max_agents."""
        provider_id = str(row.get("provider") or "")
        limits = self.board._read(load_limits)
        cfg = limits["providers"].get(provider_id) or {"max_agents": 0}
        limit = int(cfg.get("max_agents") or 0)
        if limit <= 0:
            raise MasterServiceError(
                f"provider {provider_id} allows no owned agents (max_agents is 0)"
            )
        busy = self._provider_busy_count(provider_id, exclude=str(row.get("handle") or ""))
        if busy >= limit:
            raise MasterServiceError(
                f"Reached max concurrent agents for {provider_id} ({busy}/{limit})",
                409,
            )

    def _make_backend(self, provider: str, settings: dict[str, Any]):
        try:
            return self._backend_factory(provider, settings)
        except MasterServiceError:
            raise
        except KeyError as exc:
            message = str(exc.args[0]) if exc.args else str(exc)
            raise MasterServiceError(f"provider {provider} is not available: {message}") from None
        except Exception as exc:
            raise MasterServiceError(f"could not start provider {provider}: {exc}") from None

    def _close_backend(self, handle: str) -> None:
        backend = self._backends.pop(handle, None)
        if backend is not None:
            try:
                backend.close()
            except Exception:
                pass

    # -- public API ------------------------------------------------------

    def list(self, project: str | None = None, include_retired: bool = False) -> list[dict[str, Any]]:
        params: list[Any] = []
        where: list[str] = []
        if project is not None:
            project = self._norm(self.board._normalise_project, project)
            where.append("project = ?")
            params.append(project)
        if not include_retired:
            where.append("state != 'retired'")
        sql = "SELECT * FROM owned_agents"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at, handle"
        return self.board._read(
            lambda con: [dict(row) for row in con.execute(sql, tuple(params))]
        )

    def set_room(self, handle: Any, room: Any) -> dict[str, Any]:
        """Change an owned agent's home room (must be a room in its project)."""
        handle = self._norm(self.board._normalise_author, handle)
        room = self._norm(self.board._normalise_room, room)
        with self._lock:
            current = self._get_agent(handle)
            if current.get("state") == "retired":
                raise MasterServiceError(f"owned agent {handle} is retired", 404)
            self._project_and_room(current["project"], room)
            if handle in self._active or handle in self._waking:
                raise MasterServiceError(
                    f"@{handle} is busy — wait for its turn to end, then change its room", 409
                )

            now = self.board._now_iso()

            def save(con):
                con.execute("UPDATE owned_agents SET room = ? WHERE handle = ?", (room, handle))
                con.execute(
                    "INSERT INTO project_agent_links (project, handle, rooms, updated_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(project, handle) DO UPDATE SET "
                    "rooms = excluded.rooms, updated_at = excluded.updated_at",
                    (current["project"], handle, json.dumps([room]), now),
                )

            self.board._write(save)
            return self.agent_view(self._get_agent(handle))

    def set_rooms(self, handle: Any, rooms: Any) -> dict[str, Any]:
        """Replace an owned worker's linked rooms (must be rooms of its project).

        An empty list is allowed: the agent then gets no mail and is not woken.
        """
        handle = self._norm(self.board._normalise_author, handle)
        if not isinstance(rooms, list):
            raise MasterServiceError("rooms must be a list of room ids", 400)
        requested = [self._norm(self.board._normalise_room, room) for room in rooms]
        with self._lock:
            current = self._get_agent(handle)
            if current.get("state") == "retired":
                raise MasterServiceError(f"owned agent {handle} is retired", 404)
            if str(current.get("role") or "").strip().lower() == "master":
                raise MasterServiceError(
                    "the master agent sees all project rooms; its rooms cannot be changed", 400
                )
            valid_rooms = self.board._read(
                lambda con: {
                    row["id"]
                    for row in con.execute(
                        "SELECT id FROM rooms WHERE project = ?", (current["project"],)
                    )
                }
            )
            picked: list[str] = []
            for room in requested:
                if room not in valid_rooms:
                    raise MasterServiceError(
                        f"room {room} is not in project {current['project']}", 400
                    )
                if room not in picked:
                    picked.append(room)
            if handle in self._active or handle in self._waking:
                raise MasterServiceError(
                    f"@{handle} is busy — wait for its turn to end, then change its rooms", 409
                )
            now = self.board._now_iso()

            def save(con):
                old = self.board._owned_linked_rooms(con, {"handle": handle, **current})
                for name in [room for room in old if room not in picked]:
                    con.execute(
                        "DELETE FROM room_starred_agents WHERE room = ? AND author = ?",
                        (name, handle),
                    )
                # A newly linked room starts fresh: mail sent before the link
                # (for example while the worker had no rooms) is not delivered.
                for name in [room for room in picked if room not in old]:
                    latest = int(
                        con.execute(
                            "SELECT COALESCE(MAX(seq), 0) FROM messages WHERE room = ?", (name,)
                        ).fetchone()[0]
                    )
                    member = con.execute(
                        "SELECT 1 FROM members WHERE room = ? AND author = ?", (name, handle)
                    ).fetchone()
                    if member is None:
                        con.execute(
                            "INSERT INTO members (room, author, joined_at, seen_at, cursor) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (name, handle, now, now, latest),
                        )
                    else:
                        con.execute(
                            "UPDATE members SET cursor = MAX(cursor, ?) WHERE room = ? AND author = ?",
                            (latest, name, handle),
                        )
                con.execute(
                    "INSERT INTO project_agent_links (project, handle, rooms, updated_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(project, handle) DO UPDATE SET "
                    "rooms = excluded.rooms, updated_at = excluded.updated_at",
                    (current["project"], handle, json.dumps(picked), now),
                )
                if picked:
                    con.execute(
                        "UPDATE owned_agents SET room = ? WHERE handle = ?", (picked[0], handle)
                    )

            self.board._write(save)
            return self.agent_view(self._get_agent(handle))

    def spawn(
        self,
        project: Any,
        room: Any,
        provider: Any,
        model: Any = "",
        brief: Any = "",
        spawned_by: Any = "human",
        handle: Any = None,
        role: Any = "worker",
        wait_brief: bool = True,
        *,
        _replacing: str | None = None,
        _on_insert: Callable[[Any, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        role = str(role or "worker").strip().lower()
        if role not in ("worker", "master"):
            raise MasterServiceError('role must be "worker" or "master"')
        project = self._norm(self.board._normalise_project, project)
        if role == "master" and not str(room or "").strip():
            room = self._home_room(project)
        room = self._norm(self.board._normalise_room, room)
        provider_id = str(provider or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", provider_id):
            raise MasterServiceError('provider is required, e.g. "opencode" or "cursor"')
        model_id = str(model or "").strip()
        if provider_id == "cursor":
            model_id = cursor_backend.canonical_model(model_id)
        elif provider_id == "claude":
            model_id = claude_backend.canonical_model(model_id)
        brief_text = str(brief or "")
        if len(brief_text.encode("utf-8")) > MAX_BRIEF_BYTES:
            raise MasterServiceError("brief is too large (16 KB max)")
        spawned = self._norm(self.board._normalise_author, spawned_by or "human")
        requested_handle = None
        if handle is not None and not (isinstance(handle, str) and not handle.strip()):
            requested_handle = self._norm(self.board._normalise_author, handle)

        with self._lock:
            proj = self._project_and_room(project, room)
            if role == "master":
                existing = self.board._read(
                    lambda con: con.execute(
                        "SELECT handle FROM owned_agents WHERE project = ? AND role = 'master' "
                        "AND state != 'retired'",
                        (project,),
                    ).fetchone()
                )
                if existing is not None:
                    raise MasterServiceError(
                        f"project {project} already has a master agent (@{existing['handle']})", 409
                    )
            limits = self.board._read(load_limits)
            provider_cfg = limits["providers"].get(provider_id)
            if provider_cfg is None:
                raise MasterServiceError(
                    f"provider {provider_id} is not configured; add it to the settings limits first"
                )
            if not provider_cfg["enabled"]:
                raise MasterServiceError(f"provider {provider_id} is disabled")
            if provider_cfg["max_agents"] <= 0:
                raise MasterServiceError(f"provider {provider_id} allows no owned agents (max_agents is 0)")
            active_project = self.board._read(
                lambda con: con.execute(
                    "SELECT COUNT(*) FROM owned_agents WHERE project = ? AND state != 'retired' "
                    "AND handle != ?",
                    (project, _replacing or ""),
                ).fetchone()[0]
            )
            if active_project >= limits["per_project_max_agents"]:
                raise MasterServiceError(
                    f"project {project} is at its limit "
                    f"({active_project}/{limits['per_project_max_agents']} owned agents)"
                )
            if brief_text.strip():
                # A brief starts a busy turn immediately, so it needs a slot.
                self._require_concurrent_slot({"provider": provider_id, "handle": _replacing or ""})

            # Refuses insecure providers.toml / legacy secrets without keyring before work.
            providers_map = load_providers(self.providers_file)
            if requested_handle is not None:
                handle = requested_handle
                if handle in ("human", "agent-board") or self.board._read(
                    lambda con: bool(
                        con.execute("SELECT 1 FROM owned_agents WHERE handle = ?", (handle,)).fetchone()
                        or con.execute("SELECT 1 FROM members WHERE author = ?", (handle,)).fetchone()
                    )
                ):
                    raise MasterServiceError(f"handle {handle} is already taken", 409)
            else:
                if role == "master":
                    handle = self.board._read(
                        lambda con: self._next_handle(con, DEFAULT_MASTER_HANDLE, bare_first=True)
                    )
                else:
                    handle = self.board._read(lambda con: self._next_handle(con, provider_id))
            settings, provider_creds = _provider_backend_settings(provider_id, providers_map)
            mcp_servers = self._mcp_servers(handle, room, role, project)
            settings.update({"handle": handle, "room": room, "mcpServers": mcp_servers})
            backend = self._make_backend(provider_id, settings)
            cwd = proj.get("root_path") or str(HERE)
            try:
                problem = _invoke_backend(backend.validate, credentials=provider_creds)
                if problem:
                    raise MasterServiceError(f"provider {provider_id} is not ready: {problem}")
                if not model_id:
                    model_id = str(backend.default_model() or "").strip()
                    if provider_id == "cursor":
                        model_id = cursor_backend.canonical_model(model_id)
                    elif provider_id == "claude":
                        model_id = claude_backend.canonical_model(model_id)
                if not model_id:
                    raise MasterServiceError(f"model is required for provider {provider_id}")
                allowed = provider_cfg["allowed_models"]
                if "*" not in allowed and model_id not in allowed:
                    raise MasterServiceError(
                        f"model {model_id} is not allowed for provider {provider_id} "
                        f"(allowed: {', '.join(allowed) or 'none'})"
                    )
                backend.connect(cwd)
                agent = _invoke_backend(
                    backend.create,
                    cwd,
                    name=handle,
                    model=model_id,
                    mcp_servers=mcp_servers,
                    credentials=provider_creds,
                )
                provider_chat = str(getattr(agent, "agent_id", "") or "")
            except BaseException as exc:
                try:
                    backend.close()
                except Exception:
                    pass
                if isinstance(exc, Exception) and not isinstance(exc, MasterServiceError):
                    raise MasterServiceError(f"provider {provider_id} could not start: {exc}") from None
                raise

            now = self.board._now_iso()

            def insert(con):
                con.execute(
                    "INSERT INTO owned_agents (handle, project, room, role, provider, model, "
                    "provider_chat, brief, state, stop_reason, spawned_by, created_at, "
                    "last_run_at, last_error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'idle', "
                    "NULL, ?, ?, NULL, NULL)",
                    (
                        handle,
                        project,
                        room,
                        role,
                        provider_id,
                        model_id,
                        provider_chat,
                        brief_text,
                        spawned,
                        now,
                    ),
                )
                row = con.execute("SELECT * FROM owned_agents WHERE handle = ?", (handle,)).fetchone()
                if _on_insert is not None:
                    _on_insert(con, dict(row))
                return dict(row)

            try:
                row = self.board._write(insert)
            except Exception as exc:
                try:
                    backend.close()
                except Exception:
                    pass
                raise MasterServiceError(f"could not save owned agent {handle}: {exc}") from None
            self._backends[handle] = backend
            if brief_text.strip():
                if wait_brief:
                    self.prompt(handle, brief_text, source="brief")
                else:
                    self.prompt_async(handle, brief_text, source="brief")
                row = self._get_agent(handle)
            return row

    def _mcp_servers(self, handle: str, room: str, role: str, project: str) -> dict[str, Any]:
        servers = agent_mcp_servers(self.board, handle, room)
        if role == "master":
            servers["agent-board"]["env"].update(self.handoffs.admin_env(handle, project))
        return servers

    def _check_prompt_text(self, text: Any) -> None:
        if not isinstance(text, str) or not text.strip():
            raise MasterServiceError("text is required")
        if len(text.encode("utf-8")) > MAX_PROMPT_BYTES:
            raise MasterServiceError("prompt is too large (32 KB max)")

    @staticmethod
    def _append_budget(text: str, budget: str) -> str:
        if not budget or "Token budget:" in text:
            return text
        return f"{text.rstrip()}\n\n{budget}"

    @staticmethod
    def _cancel_active(backend: Any, run: Any, cwd: str, provider_chat: str) -> None:
        """Ask the provider backend and the active run to stop the current turn."""
        if run is not None:
            cancel = getattr(run, "cancel", None)
            if callable(cancel):
                try:
                    cancel()
                except Exception:
                    pass
        if backend is not None:
            cancel_runs = getattr(backend, "cancel_runs", None)
            if callable(cancel_runs):
                try:
                    cancel_runs(cwd, provider_chat)
                except Exception:
                    pass

    def _interrupt_turn(
        self,
        handle: str,
        *,
        wait: bool = True,
        wait_waking: bool = False,
        timeout: float = 10.0,
    ) -> bool:
        """Cancel the handle's running turn; optionally wait for it to clean up."""
        deadline = time.time() + max(0.0, timeout)
        cancelled_any = False
        while True:
            with self._lock:
                try:
                    row = self._get_agent(handle)
                except MasterServiceError:
                    return cancelled_any
                active = self._active.get(handle)
                active_busy = active is not None and not active["done"].is_set()
                waking_busy = handle in self._waking
                state_busy = row.get("state") == "running"
                if active_busy:
                    active["cancel_requested"] = True
                    live = self._live_state.get(handle)
                    if isinstance(live, dict):
                        live.pop("pending_question", None)
                    done = active["done"]
                    run = active.get("run")
                    backend = active.get("backend") or self._backends.get(handle)
                    cwd = active.get("cwd") or str(HERE)
                    chat = active.get("provider_chat") or row.get("provider_chat") or ""
                    stale = False
                elif waking_busy:
                    # A prompt/wake thread has reserved the turn but not yet
                    # registered its active run. Mark the reservation cancelled
                    # and either wait for that thread or leave it alone.
                    if not wait_waking:
                        return cancelled_any
                    self._waking_cancel.add(handle)
                    done = None
                    run = None
                    backend = None
                    cwd = ""
                    chat = ""
                    stale = False
                elif state_busy:
                    done = None
                    run = None
                    backend = self._backends.get(handle)
                    cwd = str(HERE)
                    try:
                        proj = self._project_and_room(row["project"], row["room"])
                        cwd = proj.get("root_path") or cwd
                    except Exception:
                        pass
                    chat = row.get("provider_chat") or ""
                    stale = True
                else:
                    return cancelled_any

            if active_busy:
                self._cancel_active(backend, run, cwd, chat)
                cancelled_any = True
            elif stale:
                # No local turn can finish this stale running row; clear it.
                with self._lock:
                    def clear_stale(con):
                        con.execute(
                            "UPDATE owned_agents SET state = 'idle', stop_reason = NULL, "
                            "last_error = NULL WHERE handle = ? AND state = 'running'",
                            (handle,),
                        )
                    self.board._write(clear_stale)
                return cancelled_any
            if not wait:
                return cancelled_any
            if done is not None:
                remaining = max(0.0, deadline - time.time())
                if not done.wait(remaining):
                    return cancelled_any
            else:
                time.sleep(0.01)
            if time.time() >= deadline:
                return cancelled_any

    def turn_is_live(self, handle: str) -> bool:
        """True while this service still has a prompt or wake in flight."""
        active = self._active.get(handle)
        if active is not None and not active["done"].is_set():
            return True
        return handle in self._waking

    def reconcile_live_turns(self) -> None:
        """Put a live turn back to running if another writer marked it stopped."""
        with self._lock:
            live = [
                handle
                for handle in set(self._active) | set(self._waking)
                if self.turn_is_live(handle)
            ]
        if not live:
            return

        def restore(con):
            for handle in live:
                con.execute(
                    "UPDATE owned_agents SET state = 'running', stop_reason = NULL "
                    "WHERE handle = ? AND state = 'stopped'",
                    (handle,),
                )

        self.board._write(restore)

    def cancel(self, handle: Any) -> dict[str, Any]:
        """Cancel the agent's current turn (used by the Stop buttons)."""
        handle = self._norm(self.board._normalise_author, handle)
        with self._lock:
            self._get_agent(handle)
        self.reconcile_live_turns()
        self._interrupt_turn(handle, wait=True, wait_waking=True)
        with self._lock:
            return self._get_agent(handle)

    def answer_question(self, handle: Any, form_id: Any, answers: Any) -> dict[str, Any]:
        """Answer the pending question form of the handle's active turn."""
        handle = self._norm(self.board._normalise_author, handle)
        wanted = str(form_id or "").strip()
        with self._lock:
            row = self._get_agent(handle)
            active = self._active.get(handle)
            if active is None or active["done"].is_set() or active.get("cancel_requested"):
                raise MasterServiceError(f"owned agent {handle} has no pending question", 409)
            run = active.get("run")
            pending = getattr(run, "pending_question", None) if run is not None else None
            if not isinstance(pending, dict):
                raise MasterServiceError(f"owned agent {handle} has no pending question", 409)
            if not wanted:
                raise MasterServiceError("form_id is required", 400)
            if str(pending.get("id") or "") != wanted:
                raise MasterServiceError(
                    f"question form {wanted} is stale or no longer pending", 409
                )
            if not isinstance(answers, dict) or not answers:
                raise MasterServiceError("answers must be a non-empty object", 400)
            answer_fn = getattr(run, "answer_question", None)
            if not callable(answer_fn):
                raise MasterServiceError(
                    f"provider {row['provider']} does not support interactive questions", 409
                )
        try:
            normalized = answer_fn(wanted, answers)
        except MasterServiceError:
            raise
        except Exception as exc:
            message = str(exc) or "could not answer question"
            if isinstance(exc, ValueError) or "HTTP 4" in message:
                status = 400
            elif "not pending" in message or "no pending question" in message:
                status = 409
            else:
                status = 502
            raise MasterServiceError(message, status) from None
        with self._lock:
            state = self._live_state.get(handle)
            if isinstance(state, dict):
                state.pop("pending_question", None)
            agent_row = self._get_agent(handle)
        return {
            "handle": handle,
            "form_id": wanted,
            "answered": True,
            "answer": normalized if isinstance(normalized, dict) else None,
            "agent": self.agent_view(agent_row),
        }

    def _release_reservation(self, handle: str) -> None:
        """Clear the running state of a queued prompt that never started a turn."""
        with self._lock:
            active = self._active.get(handle)
            if active is not None and not active["done"].is_set():
                return

            def clear(con):
                con.execute(
                    "UPDATE owned_agents SET state = 'idle', stop_reason = NULL, "
                    "last_error = NULL WHERE handle = ? AND state = 'running'",
                    (handle,),
                )

            self.board._write(clear)

    def prompt_async(
        self,
        handle: Any,
        text: Any,
        source: str = "human",
        *,
        _on_start: Callable[[Any], None] | None = None,
        _on_done: Callable[[Exception | None], None] | None = None,
        _on_sent: Callable[[], None] | None = None,
        _retry: bool = False,
    ) -> dict[str, Any]:
        """Start a prompt turn in the background; poll history() for the reply."""
        handle = self._norm(self.board._normalise_author, handle)
        self._check_prompt_text(text)
        if source == "human":
            # A new human prompt interrupts any turn already running or queued.
            self._interrupt_turn(handle, wait=True, wait_waking=True)
        with self._lock:
            row = self._get_agent(handle)
            if row["state"] == "retired":
                raise MasterServiceError(f"owned agent {handle} is retired", 404)
            active = self._active.get(handle)
            active_busy = active is not None and not active["done"].is_set()
            if active_busy or row["state"] == "running" or handle in self._waking:
                raise MasterServiceError(f"owned agent {handle} is already running", 409)
            if row["state"] == "stopped" and not (
                _human_can_retry(row, source)
                or (_retry and (row.get("stop_reason") or "") in RETRYABLE_STOP_REASONS)
            ):
                reason = row.get("stop_reason") or "stopped"
                raise MasterServiceError(f"owned agent {handle} is stopped ({reason}); resume it first")
            self._require_concurrent_slot(row)

            # Reserve the turn synchronously so /api/owned reports running for
            # the whole turn, including before the prompt thread starts.
            def reserve(con):
                con.execute(
                    "UPDATE owned_agents SET state = 'running', last_error = NULL WHERE handle = ?",
                    (handle,),
                )
                reserved = con.execute(
                    "SELECT * FROM owned_agents WHERE handle = ?", (handle,)
                ).fetchone()
                return dict(reserved)

            row = self.board._write(reserve)
            self._waking.add(handle)
            self._waking_cancel.discard(handle)

        def run():
            failure: Exception | None = None
            try:
                extra: dict[str, Any] = {}
                if _on_start is not None:
                    extra["_on_start"] = _on_start
                if _on_sent is not None:
                    extra["_on_sent"] = _on_sent
                self.prompt(handle, text, source=source, _reserved=True, **extra)
            except Exception as exc:  # noqa: BLE001 - recorded as an error turn
                failure = exc
                self.board.log(f"master service: prompt to {handle} failed: {exc}")
                self._release_reservation(handle)
            finally:
                with self._lock:
                    self._waking.discard(handle)
                    self._waking_cancel.discard(handle)
                if _on_done is not None:
                    _on_done(failure)

        threading.Thread(target=run, name=f"prompt-{handle}", daemon=True).start()
        return row

    def history(self, handle: Any, after: Any = 0, limit: Any = 500) -> list[dict[str, Any]]:
        """Every recorded turn of an owned agent (retired ones too), oldest first."""
        handle = self._norm(self.board._normalise_author, handle)
        self._get_agent(handle)
        try:
            after_id = max(0, int(after or 0))
            count = min(2000, max(1, int(limit or 500)))
        except (TypeError, ValueError):
            raise MasterServiceError("after and limit must be numbers") from None
        rows = self.board._read(
            lambda con: [
                dict(row)
                for row in con.execute(
                    "SELECT * FROM (SELECT * FROM owned_turns WHERE handle = ? AND id > ? "
                    "ORDER BY id DESC LIMIT ?) ORDER BY id",
                    (handle, after_id, count),
                )
            ]
        )
        return [_turn_view(row) for row in rows]

    # -- master-chat git commands (LarpIDE `push` / `pull`) ---------------

    def git_command(self, handle: Any, action: Any) -> dict[str, Any]:
        """Run a LarpIDE-style `push` or `pull` in the agent's project folder.

        `push`: git add . -> ask the owned agent for a commit message -> commit ->
        push (sets the upstream on the first push). `pull`: git pull, retrying a
        plain merge when git asks for a reconcile strategy. The output is recorded
        as a source="git" user turn so it shows as a Git notice in the chat.
        """
        handle = self._norm(self.board._normalise_author, handle)
        action = str(action or "").strip().lower().lstrip("/")
        if action not in GIT_CHAT_COMMANDS:
            raise MasterServiceError('git action must be "push" or "pull"')
        with self._lock:
            row = self._get_agent(handle)
            if row["state"] == "retired":
                raise MasterServiceError(f"owned agent {handle} is retired", 404)
            if handle in self._git_active:
                raise MasterServiceError(f"@{handle} is already running a git command", 409)
            self._git_active.add(handle)
        try:
            proj = self._project_and_room(row["project"], row["room"])
            cwd = _project_cwd(proj)
            if action == "push":
                ok, lines = self._git_push(handle, row, cwd)
            else:
                ok, lines = self._git_pull(cwd)
            text = f"$ git {action}\n" + "\n".join(line for line in lines if line).strip()
            now = self.board._now_iso()

            def record(con):
                self._record_turn(con, handle, "user", text, source="git", at=now)

            self.board._write(record)
            return {
                "handle": handle,
                "action": action,
                "ok": ok,
                "text": text,
                "agent": self.agent_view(self._get_agent(handle)),
            }
        finally:
            with self._lock:
                self._git_active.discard(handle)

    def _git_push(self, handle: str, row: dict[str, Any], cwd: Path) -> tuple[bool, list[str]]:
        if shutil.which("git") is None:
            return False, ["git not found on PATH"]
        if not _is_git_repo(cwd):
            return False, [f"not a git repo: {cwd}"]
        added = _git_run(cwd, "add", ".")
        if added.returncode != 0:
            return False, [_git_output(added) or "git add failed"]
        staged = _git_run(cwd, "diff", "--cached", "--stat")
        if staged.returncode != 0:
            return False, [_git_output(staged) or "git diff --cached failed"]
        status = _git_run(cwd, "status", "--short")
        if not (staged.stdout or "").strip():
            lines = ["nothing to commit"]
            ahead = _ahead_count(cwd)
            if ahead:
                count = f"{ahead} commit" + ("s" if ahead != 1 else "")
                lines.append(f"{count} not pushed yet")
                ok, push_lines = self._git_push_upstream(cwd)
                return ok, lines + push_lines
            if (status.stdout or "").strip():
                lines.extend((status.stdout or "").strip().splitlines()[:20])
            return True, lines
        diff = _git_run(cwd, "diff", "--cached")
        diff_text = (diff.stdout or "")[:12000]
        if len(diff.stdout or "") > 12000:
            diff_text += "\n[diff truncated]"
        summary = (
            "git status --short:\n"
            f"{(status.stdout or '').strip() or '(empty)'}\n\n"
            "git diff --cached:\n"
            f"{diff_text or '(empty)'}"
        )
        message = self._git_commit_message(handle, row, cwd, summary)
        if not message:
            return False, ["could not get a commit message from the agent"]
        subject = message.splitlines()[0].strip()
        committed = _git_run(cwd, "commit", "-m", message)
        if committed.returncode != 0:
            return False, [_git_output(committed) or "git commit failed"]
        lines = [f"commit: {subject}"]
        ok, push_lines = self._git_push_upstream(cwd)
        return ok, lines + push_lines

    def _git_push_upstream(self, cwd: Path) -> tuple[bool, list[str]]:
        pushed = _git_run(cwd, "push")
        err = _git_output(pushed)
        if pushed.returncode != 0:
            low = err.lower()
            if "has no upstream" in low or "set the remote as upstream" in low:
                pushed = _git_run(cwd, "push", "-u", "origin", "HEAD")
                err = _git_output(pushed)
        if pushed.returncode != 0:
            lines = (err or "git push failed").splitlines()[:40]
            if _looks_like_conflict(err):
                lines.append("push rejected — type pull in the chat, then push again")
            return False, lines
        lines = err.splitlines()[-3:] if err else []
        lines.append("pushed")
        return True, lines

    def _git_pull(self, cwd: Path) -> tuple[bool, list[str]]:
        if shutil.which("git") is None:
            return False, ["git not found on PATH"]
        if not _is_git_repo(cwd):
            return False, [f"not a git repo: {cwd}"]
        pulled = _git_run(cwd, "pull")
        if pulled.returncode == 0:
            out = _git_output(pulled)
            lines = out.splitlines()[:40] if out else []
            lines.append("pulled")
            return True, lines
        err = _git_output(pulled)
        low = err.lower()
        if any(hint in low for hint in _GIT_PULL_STRATEGY_HINTS):
            merged = _git_run(cwd, "pull", "--no-rebase", "--no-edit")
            if merged.returncode == 0:
                out = _git_output(merged)
                lines = out.splitlines()[:40] if out else []
                lines.append("pulled (merged)")
                return True, lines
            err = _git_output(merged) or err
        lines = (err or "git pull failed").splitlines()[:40]
        if _looks_like_conflict(err):
            lines.append("merge conflict — resolve it in the project folder, then type push")
        return False, lines

    def _git_commit_message(
        self, handle: str, row: dict[str, Any], cwd: Path, summary: str
    ) -> str:
        """Ask the owned agent for a commit message without a visible chat turn."""
        with self._lock:
            current = self._get_agent(handle)
            active = self._active.get(handle)
            if (
                (active is not None and not active["done"].is_set())
                or current.get("state") == "running"
                or handle in self._waking
            ):
                raise MasterServiceError(
                    f"@{handle} is busy — wait for its turn to end, then push again", 409
                )
            providers_map = load_providers(self.providers_file)
            settings, provider_creds = _provider_backend_settings(current["provider"], providers_map)
            if str(current.get("role") or "").strip().lower() == "master":
                linked_rooms = [current["room"]]
            else:
                linked_rooms = self.board._read(
                    lambda con: self.board._owned_linked_rooms(con, current)
                )
            mcp_room = linked_rooms[0] if linked_rooms else ""
            settings.update(owned_agent_settings(self.board, handle, mcp_room))
            settings["mcpServers"] = self._mcp_servers(
                handle, mcp_room, current["role"], current["project"]
            )
            backend = self._backends.get(handle)
            if backend is None:
                backend = self._make_backend(current["provider"], settings)
                try:
                    problem = _invoke_backend(backend.validate, credentials=provider_creds)
                    if problem:
                        raise MasterServiceError(
                            f"provider {current['provider']} is not ready: {problem}"
                        )
                    backend.connect(str(cwd))
                except BaseException as exc:
                    try:
                        backend.close()
                    except Exception:
                        pass
                    if isinstance(exc, Exception) and not isinstance(exc, MasterServiceError):
                        raise MasterServiceError(
                            f"provider {current['provider']} could not start: {exc}"
                        ) from None
                    raise
                self._backends[handle] = backend
            provider_chat = current.get("provider_chat") or ""
            if not provider_chat:
                raise MasterServiceError(
                    f"owned agent {handle} has no provider chat; spawn it again"
                )
        ask = (
            "Write a git commit message for the staged changes below.\n"
            "Reply with ONLY the commit message — no markdown fences, no commentary, "
            "no tool calls. Prefer a short subject line (≤72 chars); optional body "
            "after a blank line if needed.\n\n"
            f"{summary}"
        )
        try:
            agent = _invoke_backend(
                backend.resume,
                str(cwd),
                provider_chat,
                model=current["model"],
                mcp_servers=settings["mcpServers"],
                credentials=provider_creds,
            )
            run = agent.send(ask, model=current["model"])
            result = self._consume_run(run)
        except MasterServiceError:
            raise
        except Exception as exc:
            raise MasterServiceError(
                f"could not get a commit message from @{handle}: {exc}"
            ) from None
        tokens = result.get("tokens")
        if tokens:
            now = self.board._now_iso()

            def bill(con):
                con.execute(
                    "INSERT INTO token_usage (at, handle, project, provider, model, tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (now, handle, current["project"], current["provider"], current["model"], int(tokens)),
                )

            self.board._write(bill)
        if str(result.get("status") or "").lower() in {"error", "failed", "cancelled"}:
            detail = result.get("error") or result.get("status")
            raise MasterServiceError(f"could not get a commit message from @{handle}: {detail}")
        return _clean_commit_message(result.get("reply") or "")

    def _record_turn(
        self,
        con,
        handle: str,
        role: str,
        text: str,
        *,
        source: str | None = None,
        tokens: int | None = None,
        at: str | None = None,
    ) -> None:
        # Tool calls stay live-only and are not stored with the turn.
        con.execute(
            "INSERT INTO owned_turns (handle, at, role, source, text, tools, tokens) "
            "VALUES (?, ?, ?, ?, ?, NULL, ?)",
            (
                handle,
                at or self.board._now_iso(),
                role,
                source,
                text,
                tokens,
            ),
        )

    def prompt(
        self,
        handle: Any,
        text: Any,
        source: str = "human",
        *,
        _reserved: bool = False,
        _on_start: Callable[[Any], None] | None = None,
        _on_sent: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        handle = self._norm(self.board._normalise_author, handle)
        self._check_prompt_text(text)

        if source == "human" and not _reserved:
            # A new human prompt pre-empts a running turn: cancel it and wait
            # for its thread to finish cleaning up before starting this one.
            deadline = time.time() + 10.0
            while True:
                with self._lock:
                    row = self._get_agent(handle)
                    if row["state"] == "retired":
                        raise MasterServiceError(f"owned agent {handle} is retired", 404)
                    active = self._active.get(handle)
                    busy = (
                        (active is not None and not active["done"].is_set())
                        or row["state"] == "running"
                        or handle in self._waking
                    )
                if not busy:
                    break
                self._interrupt_turn(
                    handle,
                    wait=True,
                    wait_waking=True,
                    timeout=max(0.0, deadline - time.time()),
                )
                with self._lock:
                    row = self._get_agent(handle)
                    active = self._active.get(handle)
                    busy = (
                        (active is not None and not active["done"].is_set())
                        or row["state"] == "running"
                        or handle in self._waking
                    )
                if not busy:
                    break
                if time.time() >= deadline:
                    raise MasterServiceError(f"owned agent {handle} is still stopping", 409)

        with self._lock:
            row = self._get_agent(handle)
            if row["state"] == "retired":
                raise MasterServiceError(f"owned agent {handle} is retired", 404)
            current = self._active.get(handle)
            active_busy = current is not None and not current["done"].is_set()
            if _reserved:
                if active_busy:
                    raise MasterServiceError(f"owned agent {handle} is already running")
                if handle in self._waking_cancel:
                    # The queued prompt was stopped before its turn started.
                    def abort_reserved(con):
                        con.execute(
                            "UPDATE owned_agents SET state = 'idle', stop_reason = NULL, "
                            "last_error = NULL WHERE handle = ? AND state = 'running'",
                            (handle,),
                        )

                    self.board._write(abort_reserved)
                    agent_row = self._get_agent(handle)
                    return {
                        "handle": handle,
                        "reply": "",
                        "status": "cancelled",
                        "tokens": None,
                        "usage": None,
                        "last_run_at": agent_row.get("last_run_at"),
                        "agent": agent_row,
                    }
            else:
                if (
                    row["state"] == "running"
                    or active_busy
                    or handle in self._waking
                ):
                    raise MasterServiceError(f"owned agent {handle} is already running")
                if row["state"] == "stopped" and not _human_can_retry(row, source):
                    reason = row.get("stop_reason") or "stopped"
                    raise MasterServiceError(f"owned agent {handle} is stopped ({reason}); resume it first")
                self._require_concurrent_slot(row)

            proj = self._project_and_room(row["project"], row["room"])
            cwd = proj.get("root_path") or str(HERE)
            providers_map = load_providers(self.providers_file)
            provider_creds = _provider_credentials(row["provider"])
            worker_rooms = None
            if str(row.get("role") or "").strip().lower() == "master":
                linked_rooms = [row["room"]]
            else:
                linked_rooms = self.board._read(
                    lambda con: self.board._owned_linked_rooms(con, row)
                )
                worker_rooms = linked_rooms
            mcp_room = linked_rooms[0] if linked_rooms else ""
            backend = self._backends.get(handle)
            if backend is None:
                settings, provider_creds = _provider_backend_settings(
                    row["provider"], providers_map
                )
                settings.update(owned_agent_settings(self.board, handle, mcp_room))
                settings["mcpServers"] = self._mcp_servers(
                    handle, mcp_room, row["role"], row["project"]
                )
                backend = self._make_backend(row["provider"], settings)
                try:
                    problem = _invoke_backend(backend.validate, credentials=provider_creds)
                    if problem:
                        raise MasterServiceError(f"provider {row['provider']} is not ready: {problem}")
                    backend.connect(cwd)
                except BaseException as exc:
                    try:
                        backend.close()
                    except Exception:
                        pass
                    if isinstance(exc, Exception) and not isinstance(exc, MasterServiceError):
                        raise MasterServiceError(
                            f"provider {row['provider']} could not start: {exc}"
                        ) from None
                    raise
                self._backends[handle] = backend
            provider_chat = row.get("provider_chat") or ""
            if not provider_chat:
                raise MasterServiceError(f"owned agent {handle} has no provider chat; spawn it again")

            budget_notice = budget_prompt_text(self.board)

            def start(con):
                first = con.execute(
                    "SELECT 1 FROM owned_turns WHERE handle = ? LIMIT 1", (handle,)
                ).fetchone() is None
                con.execute(
                    "UPDATE owned_agents SET state = 'running', last_error = NULL WHERE handle = ?",
                    (handle,),
                )
                if _on_start is not None:
                    _on_start(con)
                if not first:
                    self._record_turn(con, handle, "user", text, source=source)
                    return self._append_budget(text, budget_notice)
                # The first turn carries the agent's identity; it is recorded as
                # its own intro turn so the transcript shows the human's words alone.
                intro = agent_first_prompt(
                    handle,
                    row["room"],
                    "",
                    role=row.get("role") or "worker",
                    project=row["project"],
                    rooms=worker_rooms,
                )
                self._record_turn(con, handle, "user", intro, source="intro")
                self._record_turn(con, handle, "user", text, source=source)
                return self._append_budget(f"{text.strip()}\n\n{intro}", budget_notice)

            sent_text = self.board._write(start)
            active = {
                "run": None,
                "cancel_requested": False,
                "done": threading.Event(),
                "backend": backend,
                "cwd": cwd,
                "provider_chat": provider_chat,
            }
            self._active[handle] = active
            self._waking_cancel.discard(handle)
            model = row["model"]
            project = row["project"]
            provider_id = row["provider"]
            room = mcp_room
            role = row["role"]

        # Provider turns can take minutes: never hold self._lock across them.
        try:
            def cancelled_result() -> dict[str, Any]:
                return {
                    "status": "cancelled",
                    "reply": "",
                    "tokens": None,
                    "error": "",
                    "tools": [],
                }

            result: dict[str, Any] | None = None
            error_to_raise: MasterServiceError | None = None
            if active.get("cancel_requested"):
                result = cancelled_result()
            else:
                try:
                    agent = _invoke_backend(
                        backend.resume,
                        cwd,
                        provider_chat,
                        model=model,
                        mcp_servers=self._mcp_servers(handle, room, role, project),
                        credentials=provider_creds,
                    )
                    if active.get("cancel_requested"):
                        result = cancelled_result()
                    else:
                        run = agent.send(sent_text, model=model)
                        if _on_sent is not None:
                            _on_sent()
                        with self._lock:
                            active["run"] = run
                            cancel_now = bool(active.get("cancel_requested"))
                        if cancel_now:
                            self._cancel_active(backend, run, cwd, provider_chat)
                        try:
                            result = self._consume_run(run, handle)
                        finally:
                            live = self._live_state.get(handle) or {}
                            self.handoffs.record_activity(
                                handle,
                                (result or {}).get("status") or "error",
                                list(self._live_tools.get(handle) or []),
                                "".join(live.get("reply") or []),
                            )
                            self._live_tools.pop(handle, None)
                            self._live_state.pop(handle, None)
                except MasterServiceError as exc:
                    if active.get("cancel_requested"):
                        result = cancelled_result()
                    else:
                        with self._lock:
                            self._mark_error(handle, str(exc))
                        error_to_raise = exc
                except Exception as exc:
                    if active.get("cancel_requested"):
                        result = cancelled_result()
                    else:
                        message = f"provider error: {exc}"
                        with self._lock:
                            self._mark_error(handle, message)
                        error_to_raise = MasterServiceError(message)

            if error_to_raise is not None:
                raise error_to_raise
            assert result is not None
            status = result["status"]
            reply = result["reply"]
            tokens = result["tokens"]
            now = self.board._now_iso()

            if status == "cancelled":
                def finish_cancelled(con):
                    con.execute(
                        "UPDATE owned_agents SET state = 'idle', stop_reason = NULL, "
                        "last_error = NULL, last_run_at = ? WHERE handle = ? AND state = 'running'",
                        (now, handle),
                    )
                    if tokens is not None:
                        con.execute(
                            "INSERT INTO token_usage (at, handle, project, provider, model, tokens) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (now, handle, project, provider_id, model, int(tokens)),
                        )

                with self._lock:
                    self.board._write(finish_cancelled)
                    agent_row = self._get_agent(handle)
                return {
                    "handle": handle,
                    "reply": "",
                    "status": "cancelled",
                    "tokens": tokens,
                    "usage": {"total_tokens": int(tokens)} if tokens is not None else None,
                    "last_run_at": now,
                    "agent": agent_row,
                }

            if status in ("error", "failed"):
                message = result.get("error") or "provider turn failed"
                with self._lock:
                    self._mark_error(handle, message, now=now)
                raise MasterServiceError(f"provider error from {handle}: {message}")

            if role == "master":
                try:
                    reply = attach_chat_images(reply, self.board.HOME / "uploads", cwd)
                except Exception as exc:  # noqa: BLE001 - never lose a reply over an image
                    self.board.log(f"could not attach chat images for {handle}: {exc}")

            def finish(con):
                con.execute(
                    "UPDATE owned_agents SET state = 'idle', stop_reason = NULL, "
                    "last_error = NULL, last_run_at = ? WHERE handle = ? AND state = 'running'",
                    (now, handle),
                )
                if tokens is not None:
                    con.execute(
                        "INSERT INTO token_usage (at, handle, project, provider, model, tokens) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (now, handle, project, provider_id, model, int(tokens)),
                    )
                # Errors since the last reply are resolved by this one; drop them like the card does.
                con.execute(
                    "DELETE FROM owned_turns WHERE handle = ? AND role = 'error' AND id > "
                    "COALESCE((SELECT MAX(id) FROM owned_turns WHERE handle = ? AND role = 'assistant'), 0)",
                    (handle, handle),
                )
                self._record_turn(
                    con, handle, "assistant", reply, tokens=tokens, at=now
                )

            with self._lock:
                self.board._write(finish)
                agent_row = self._get_agent(handle)
            return {
                "handle": handle,
                "reply": reply,
                "status": status,
                "tokens": tokens,
                "usage": {"total_tokens": int(tokens)} if tokens is not None else None,
                "last_run_at": now,
                "agent": agent_row,
            }
        finally:
            with self._lock:
                if self._active.get(handle) is active:
                    self._active.pop(handle, None)
                active["done"].set()

    def restart(self, handle: Any) -> dict[str, Any]:
        """Revive a stopped owned agent so the wake loop can pick up mail.

        Clears ``stop_reason`` and ``last_error`` and sets ``state='idle'``.
        Does not interrupt a running turn. Retired agents stay gone.
        """
        handle = self._norm(self.board._normalise_author, handle)
        with self._lock:
            row = self._get_agent(handle)
            if row["state"] == "retired":
                raise MasterServiceError(f"owned agent {handle} is retired", 404)
            active = self._active.get(handle)
            active_busy = active is not None and not active["done"].is_set()
            if active_busy or row["state"] == "running" or handle in self._waking:
                raise MasterServiceError(
                    f"owned agent {handle} is already running", 409
                )
            if self.turn_is_live(handle):
                raise MasterServiceError(
                    f"owned agent {handle} is already running", 409
                )
            if row["state"] != "idle":

                def revive(con):
                    con.execute(
                        "UPDATE owned_agents SET state = 'idle', stop_reason = NULL, "
                        "last_error = NULL WHERE handle = ? AND state = 'stopped'",
                        (handle,),
                    )
                    updated = con.execute(
                        "SELECT * FROM owned_agents WHERE handle = ?", (handle,)
                    ).fetchone()
                    return dict(updated)

                row = self.board._write(revive)
                if row["state"] != "idle":
                    raise MasterServiceError(
                        f"owned agent {handle} could not be restarted", 409
                    )
        # Pick up unread mail now instead of waiting for the next poll.
        self.wake_tick(background=True)
        return self.agent_view(self._get_agent(handle))

    def retire(self, handle: Any, by: str = "human") -> dict[str, Any]:
        handle = self._norm(self.board._normalise_author, handle)
        stop_reason = "human" if str(by or "human") == "human" else "master"
        with self._lock:
            row = self._get_agent(handle)
            if row["state"] == "retired":
                return row

            def update(con):
                con.execute(
                    "UPDATE owned_agents SET state = 'retired', stop_reason = ? WHERE handle = ?",
                    (stop_reason, handle),
                )
                updated = con.execute(
                    "SELECT * FROM owned_agents WHERE handle = ?", (handle,)
                ).fetchone()
                return dict(updated)

            updated = self.board._write(update)
            self._close_backend(handle)
            self.handoffs.forget_key(handle)
            return updated

    def providers_public(self) -> dict[str, Any]:
        """Provider limits and credential status. Never includes secret values."""
        return snapshot(self.board, self)["providers"]

    def snapshot(self, project: str | None = None, include_retired: bool = False) -> dict[str, Any]:
        return snapshot(
            self.board, self, project=project, include_retired=include_retired
        )

    def agent_view(self, row: dict[str, Any]) -> dict[str, Any]:
        self.reconcile_live_turns()
        handle = row.get("handle")
        if handle:
            try:
                row = self._get_agent(handle)
            except MasterServiceError:
                pass
        row = dict(row)
        try:
            row["rooms"] = self.board._read(
                lambda con: self.board._owned_public_rooms(con, row)
            )
        except Exception:
            row.setdefault("rooms", [])
        per_handle, _ = _tokens_last_hour(self.board)
        view = owned_public_view(row, per_handle.get(row["handle"], 0))
        if handle and self.turn_is_live(handle):
            view["state"] = "running"
            view["stop_reason"] = None
        return view

    def limits_public(self) -> dict[str, Any]:
        return limits_snapshot(self.board)

    def update_limits(self, patch: Any) -> dict[str, Any]:
        with self._lock:
            return update_limits_in_db(self.board, patch)

    # -- wake loop -------------------------------------------------------

    def start_wake_loop(self, interval: float = 1.0) -> None:
        """Poll the board and wake idle owned agents that have due mail."""
        if self._wake_thread is not None and self._wake_thread.is_alive():
            return
        self._wake_stop.clear()

        def loop():
            while not self._wake_stop.wait(interval):
                try:
                    self.wake_tick()
                except Exception as exc:  # noqa: BLE001 - keep polling
                    self.board.log(f"master service wake tick failed: {type(exc).__name__}: {exc}")

        self._wake_thread = threading.Thread(target=loop, name="master-wake", daemon=True)
        self._wake_thread.start()
        self.handoffs.start(interval)

    def stop_wake_loop(self) -> None:
        self._wake_stop.set()
        thread = self._wake_thread
        if thread is not None:
            thread.join(timeout=5.0)
        self._wake_thread = None

    def _over_budget(self) -> bool:
        limit = int(self.board._read(load_limits).get("tokens_per_hour") or 0)
        if limit <= 0:
            return False
        _, total = _tokens_last_hour(self.board)
        return total >= limit

    def wake_tick(self, *, background: bool = True) -> list[str]:
        """Wake every idle owned agent with due mail; returns the handles woken."""
        self.reconcile_live_turns()
        with self._lock:
            if self._wake_paused:
                return []
            def due_for(con, row):
                agent = dict(row)
                if str(agent.get("role") or "").strip().lower() == "master":
                    # A master sees every room of its project.
                    rooms = [
                        item["id"]
                        for item in con.execute(
                            "SELECT id FROM rooms WHERE project = ? ORDER BY id", (agent["project"],)
                        )
                    ]
                    if not rooms:
                        rooms = [agent["room"]]
                else:
                    rooms = self.board._owned_linked_rooms(con, agent)
                due = due_mail(con, agent, self._wake_seen.get(agent["handle"], 0), rooms=rooms)
                return agent, due, rooms

            agents = self.board._read(
                lambda con: [
                    due_for(con, row)
                    for row in con.execute("SELECT * FROM owned_agents WHERE state = 'idle'")
                    if row["handle"] not in self._waking and row["handle"] not in self._wake_hold
                ]
            )
            due_agents = [(agent, due, rooms) for agent, due, rooms in agents if due]
            if not due_agents:
                return []
            if self._over_budget():
                if not self._budget_blocked:
                    self.board.log("master service: token budget reached, owned agents are not woken")
                self._budget_blocked = True
                return []
            self._budget_blocked = False
            woken = []
            handles = []
            limits = self.board._read(load_limits)
            for agent, due, rooms in due_agents:
                handle = agent["handle"]
                provider_id = str(agent.get("provider") or "")
                cfg = limits["providers"].get(provider_id) or {"max_agents": 0}
                limit = int(cfg.get("max_agents") or 0)
                busy = self._provider_busy_count(provider_id)
                if limit <= 0 or busy >= limit:
                    message = (
                        f"Reached max concurrent agents for {provider_id} ({busy}/{limit})"
                        if limit > 0
                        else f"provider {provider_id} allows no owned agents (max_agents is 0)"
                    )
                    if (agent.get("last_error") or "") != message:
                        self.board._write(
                            lambda con, wake_handle=handle, error=message: con.execute(
                                "UPDATE owned_agents SET last_error = ? WHERE handle = ? AND state = 'idle'",
                                (error, wake_handle),
                            )
                        )
                    continue
                self._wake_seen[handle] = max(row["seq"] for row in due)
                self._waking.add(handle)
                self._waking_cancel.discard(handle)
                handles.append(handle)
                due_rooms: list[str] = []
                for item in due:
                    item_room = str(item.get("room") or agent["room"])
                    if item_room and item_room not in due_rooms:
                        due_rooms.append(item_room)
                woken.append((
                    handle,
                    wake_prompt(
                        handle,
                        due_rooms or rooms,
                        due,
                        budget=budget_prompt_text(self.board),
                        project=str(agent.get("project") or ""),
                        multi_room=len(rooms) > 1,
                    ),
                ))
            if handles:
                # Reserve running synchronously so /api/owned never shows a
                # queued wake turn as idle while it is starting.
                def reserve_wakes(con):
                    for wake_handle in handles:
                        con.execute(
                            "UPDATE owned_agents SET state = 'running', last_error = NULL "
                            "WHERE handle = ? AND state = 'idle'",
                            (wake_handle,),
                        )

                self.board._write(reserve_wakes)

        for handle, text in woken:
            if background:
                threading.Thread(
                    target=self._run_wake, args=(handle, text), name=f"wake-{handle}", daemon=True
                ).start()
            else:
                self._run_wake(handle, text)
        return [handle for handle, _ in woken]

    def _run_wake(self, handle: str, text: str) -> None:
        try:
            self.prompt(handle, text, source="wake", _reserved=True)
        except Exception as exc:  # noqa: BLE001 - prompt already marks the agent stopped
            self.board.log(f"master service: waking {handle} failed: {exc}")
            self._release_reservation(handle)
        finally:
            with self._lock:
                self._waking.discard(handle)
                self._waking_cancel.discard(handle)

    def close(self) -> None:
        try:
            self.handoffs.stop()
            self.stop_wake_loop()
            with self._lock:
                for handle in list(self._backends):
                    self._close_backend(handle)
        finally:
            if self._owns_master_lock:
                self._owns_master_lock = False
                release_master_lock_key(self._master_lock_key)
                self._master_lock_key = ""

    # -- internals -------------------------------------------------------

    def live_tools(self, handle: str) -> list[dict[str, Any]]:
        """Tool calls of the turn running right now, oldest first."""
        return [dict(event) for event in self._live_tools.get(handle, [])]

    def live_state(self, handle: str) -> dict[str, Any]:
        """Live thinking text, shell command/output, tools and pending question."""
        state = self._live_state.get(handle)
        question = None
        active = self._active.get(handle)
        if active is not None and not active.get("cancel_requested"):
            run = active.get("run")
            pending = getattr(run, "pending_question", None) if run is not None else None
            if isinstance(pending, dict):
                question = copy.deepcopy(pending)
        if state is None:
            return {
                "thinking": "",
                "exec": None,
                "tools": [],
                "started_at": None,
                "pending_question": question,
            }
        exec_state = state.get("exec")
        return {
            "thinking": str(state.get("thinking") or ""),
            "exec": copy.deepcopy(exec_state) if isinstance(exec_state, dict) else None,
            "tools": [dict(event) for event in state.get("tools", [])],
            "started_at": state.get("started_at"),
            "pending_question": question,
        }

    def _consume_run(self, run: Any, handle: str = "") -> dict[str, Any]:
        reply_parts: list[str] = []
        usage_tokens: int | None = None
        status = ""
        error_text = ""
        tools: list[dict[str, Any]] = []
        by_call: dict[str, dict[str, Any]] = {}
        thinking_text = ""
        exec_state: dict[str, Any] | None = None
        live: dict[str, Any] = {
            "thinking": "",
            "exec": None,
            "tools": tools,
            "started_at": time.time(),
            "reply": reply_parts,
        }
        if handle:
            self._live_tools[handle] = tools
            self._live_state[handle] = live

        def set_exec(
            command: str,
            *,
            call_id: str = "",
            name: str = "shell",
            tool_status: str = "running",
            output: str = "",
        ) -> None:
            nonlocal exec_state
            if not command and exec_state is None:
                return
            if exec_state is None:
                exec_state = {
                    "command": command,
                    "output": "",
                    "name": name or "shell",
                    "call_id": call_id,
                    "status": "running",
                    "started_at": time.time(),
                }
            else:
                if command:
                    exec_state["command"] = command
                if call_id:
                    exec_state["call_id"] = call_id
                if name:
                    exec_state["name"] = name
            if output:
                current = str(exec_state.get("output") or "")
                if current and output.startswith(current):
                    exec_state["output"] = output
                else:
                    combined = current + output
                    exec_state["output"] = combined[-20000:]
            terminal = tool_status in {
                "completed",
                "complete",
                "finished",
                "success",
                "succeeded",
                "failed",
                "error",
                "cancelled",
                "canceled",
            }
            if terminal:
                exec_state["status"] = tool_status
                live["exec"] = dict(exec_state)
                exec_state = None
                live["exec"] = None
            else:
                exec_state["status"] = tool_status or "running"
                live["exec"] = exec_state

        for message in run.messages() or ():
            message_type = _msg_field(message, "type")
            if message_type == "thinking":
                chunk = _thinking_chunk(message)
                if chunk:
                    if thinking_text and chunk.startswith(thinking_text):
                        thinking_text = chunk
                    else:
                        thinking_text = (thinking_text + chunk)[-64000:]
                    live["thinking"] = thinking_text
            elif message_type in (
                "exec",
                "exec_output",
                "shell",
                "shell_output",
                "command",
                "output",
                "tool_output",
            ):
                command = str(
                    _msg_field(message, "command") or _msg_field(message, "cmd") or ""
                ).strip()
                name = str(_msg_field(message, "name") or "shell")
                call_id = str(_msg_field(message, "call_id") or "")
                output = _stream_output_text(message)
                tool_status = str(
                    _msg_field(message, "status") or ("running" if command else "")
                ).lower()
                set_exec(
                    command,
                    call_id=call_id,
                    name=name,
                    tool_status=tool_status or "running",
                    output=output,
                )
            elif message_type == "tool_call":
                name = str(_msg_field(message, "name") or "tool")
                call_id = str(_msg_field(message, "call_id") or "")
                args = _msg_field(message, "args")
                tool_status = str(_msg_field(message, "status") or "running").lower()
                event = by_call.get(call_id) if call_id else None
                if event is None:
                    if len(tools) >= 200:
                        continue
                    event = _tool_event(name, args)
                    tools.append(event)
                    if call_id:
                        by_call[call_id] = event
                elif isinstance(args, dict) and args:
                    event.update(_tool_event(name, args))
                event["status"] = tool_status
                static_event = _tool_event(name, args)
                command = _command_from_args(args)
                if command and static_event.get("kind") == "command":
                    output = _stream_output_text(message)
                    if tool_status.rstrip() in {
                        "completed",
                        "complete",
                        "finished",
                        "success",
                        "succeeded",
                        "failed",
                        "error",
                        "cancelled",
                        "canceled",
                    }:
                        set_exec(
                            command,
                            call_id=call_id,
                            name=name,
                            tool_status=tool_status,
                            output=output,
                        )
                    else:
                        thinking_text = ""
                        live["thinking"] = ""
                        set_exec(
                            command,
                            call_id=call_id,
                            name=name,
                            tool_status=tool_status,
                            output=output,
                        )
                elif tool_status.rstrip() in {
                    "completed",
                    "complete",
                    "finished",
                    "success",
                    "succeeded",
                    "failed",
                    "error",
                    "cancelled",
                    "canceled",
                }:
                    if exec_state and (not call_id or exec_state.get("call_id") == call_id):
                        set_exec(
                            exec_state.get("command", ""),
                            call_id=call_id,
                            name=name,
                            tool_status=tool_status,
                        )
                elif exec_state is not None:
                    # Any non-shell tool call closes the shell pane.
                    set_exec(
                        exec_state.get("command", ""),
                        call_id=exec_state.get("call_id", ""),
                        name=exec_state.get("name", "shell"),
                        tool_status="completed",
                    )
            elif message_type == "usage":
                tokens = usage_total_tokens(_msg_field(message, "usage"))
                if tokens:
                    usage_tokens = tokens
            elif message_type == "status":
                status = str(_msg_field(message, "status") or status)
                text = _msg_field(message, "text")
                if text and status in ("error", "failed"):
                    error_text = str(text)
            elif message_type == "assistant":
                chunk = _assistant_text(message)
                if chunk:
                    reply_parts.append(chunk)
        result = run.wait()
        result_status = getattr(result, "status", None) or status or "finished"
        if usage_tokens is None:
            tokens = usage_total_tokens(getattr(result, "usage", None))
            if tokens:
                usage_tokens = tokens
        if usage_tokens is None:
            try:
                tokens = int(getattr(run, "total_tokens", 0) or 0)
            except (TypeError, ValueError):
                tokens = 0
            if tokens:
                usage_tokens = tokens
        try:
            reply = run.text()
        except Exception:
            reply = ""
        if not reply and reply_parts:
            reply = "".join(reply_parts)
        return {
            "status": str(result_status),
            "reply": str(reply or ""),
            "tokens": int(usage_tokens) if usage_tokens is not None else None,
            "error": error_text,
            "tools": tools,
        }

    def _mark_error(self, handle: str, message: str, now: str | None = None) -> None:
        stamp = now or self.board._now_iso()
        short = str(message)[:500]

        def work(con):
            con.execute(
                "UPDATE owned_agents SET state = 'stopped', stop_reason = 'error', "
                "last_error = ?, last_run_at = ? WHERE handle = ? AND state != 'retired'",
                (short, stamp, handle),
            )
            self._record_turn(con, handle, "error", short, at=stamp)

        try:
            self.board._write(work)
        except Exception:
            pass
