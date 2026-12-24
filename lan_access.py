#!/usr/bin/env python3
"""LAN access key storage and local network address helpers for agent-board.

LAN access is opt-in: the operator enables it in Settings, which creates a
random key. The key is stored in ~/.agent-board/lan.json (mode 0600) and stays
the same across restarts until the operator resets it in Settings. There are
no tunnels: only direct LAN connections to the Web UI port are supported.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote

CONFIG_FILENAME = "lan.json"
KEY_BYTES = 24
_LOCK = threading.Lock()


def state_home(home: Path | str | None = None) -> Path:
    if home is not None:
        return Path(home)
    return Path(os.environ.get("AGENT_BOARD_HOME") or (Path.home() / ".agent-board"))


def config_path(home: Path | str | None = None) -> Path:
    return state_home(home) / CONFIG_FILENAME


def new_key() -> str:
    return secrets.token_urlsafe(KEY_BYTES)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _clean(data) -> dict:
    result = {"enabled": False, "key": "", "created_at": None, "updated_at": None}
    if not isinstance(data, dict):
        return result
    key = data.get("key")
    result["key"] = key.strip() if isinstance(key, str) else ""
    result["enabled"] = bool(data.get("enabled")) and bool(result["key"])
    for field in ("created_at", "updated_at"):
        value = data.get(field)
        result[field] = value if isinstance(value, str) and value else None
    return result


def read_config(home: Path | str | None = None) -> dict:
    """Read the saved LAN access config. A missing or broken file means disabled."""
    path = config_path(home)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return _clean(None)
    return _clean(loaded)


def _write_config(config: dict, home: Path | str | None = None) -> None:
    path = config_path(home)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = json.dumps(config, indent=2) + "\n"
    fd, temp_name = tempfile.mkstemp(prefix=".lan-", suffix=".json", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def update_config(
    home: Path | str | None = None,
    *,
    enabled: bool | None = None,
    rotate: bool = False,
) -> dict:
    """Enable/disable LAN access and optionally rotate the key.

    The key is reused when enabling again unless rotate=True. Disabling keeps
    the stored key so re-enabling gives the same link, but old links and
    cookies stop working while disabled. Rotating replaces the key, which
    immediately invalidates the previous link and cookies.
    """
    with _LOCK:
        config = read_config(home)
        changed = False
        if rotate or (enabled is True and not config["key"]):
            now = _now_iso()
            config["key"] = new_key()
            config["created_at"] = now
            config["updated_at"] = now
            changed = True
        if enabled is not None and bool(enabled) != bool(config["enabled"]):
            config["enabled"] = bool(enabled)
            if config["enabled"] and not config["key"]:
                now = _now_iso()
                config["key"] = new_key()
                config["created_at"] = now
            config["updated_at"] = _now_iso()
            changed = True
        if changed:
            _write_config(_clean(config), home)
        return _clean(config)


def detect_lan_ip() -> str | None:
    """Best-effort IPv4 address of this machine on the local network."""
    for target in (("8.8.8.8", 80), ("192.168.1.1", 80), ("10.255.255.255", 80)):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.settimeout(0.2)
            probe.connect(target)
            ip = probe.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            probe.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return None


def local_ip_addresses() -> set[str]:
    """IPv4 addresses that belong to this machine (for Host header checks)."""
    found: set[str] = set()
    detected = detect_lan_ip()
    if detected:
        found.add(detected)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip:
                found.add(ip)
    except OSError:
        pass
    try:
        hostname = socket.gethostname()
        for ip in socket.gethostbyname_ex(hostname)[2]:
            if ip:
                found.add(ip)
    except OSError:
        pass
    return found


def local_host_names() -> set[str]:
    found = {"localhost", "127.0.0.1", "::1"}
    found.update(local_ip_addresses())
    try:
        found.add(socket.gethostname().lower().rstrip("."))
    except OSError:
        pass
    return found


def access_url(ip: str, port: int, key: str) -> str:
    """LAN link with the key in the query string, X-Files style (?key=...)."""
    host = str(ip or "").strip()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    base = f"http://{host}:{int(port)}/"
    if key:
        base += "?key=" + quote(key, safe="")
    return base


def lan_payload(home: Path | str | None, port: int, bound_host: str = "") -> dict:
    """Status payload for Settings: current config, LAN link and listen state."""
    config = read_config(home)
    bound = str(bound_host or "").strip("[]").lower()
    detected = detect_lan_ip()
    ips: list[str] = []
    if bound and bound not in ("0.0.0.0", "::", "127.0.0.1", "::1", "localhost"):
        ips.append(bound)
    if detected and detected not in ips:
        ips.append(detected)
    for ip in sorted(local_ip_addresses()):
        if ip.startswith("127.") or ip.startswith("169.254.") or ip in ips:
            continue
        ips.append(ip)
    primary = ips[0] if ips else detected or ""
    listening = bound in ("0.0.0.0", "::") or bool(primary and bound == primary.lower())
    url = access_url(primary, port, config["key"]) if config["enabled"] and config["key"] and primary else ""
    urls = [
        access_url(ip, port, config["key"])
        for ip in ips
        if config["enabled"] and config["key"]
    ]
    return {
        "enabled": bool(config["enabled"] and config["key"]),
        "key": config["key"] if config["enabled"] else "",
        "lan_ip": primary,
        "port": int(port),
        "url": url,
        "urls": urls,
        "listening": listening,
        "loopback_only": bound in ("127.0.0.1", "::1", "localhost"),
        "reset_at": config.get("updated_at") if config.get("enabled") else None,
    }
