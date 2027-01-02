#!/usr/bin/env python3
"""webui.py - command and control board for agent-board.

Serves a small single-page dashboard and a JSON API over the same SQLite
board used by the MCP server and CLI. Standard library only.

    python webui.py                 # foreground web server on 0.0.0.0:8047
    python webui.py --port 9000
    AGENT_BOARD_PORT=9000 python server.py    # MCP server + background web UI

The UI is enabled by default when server.py runs. Set AGENT_BOARD_WEB=0 (or
pass --no-web to server.py) to turn it off. Bind address and port come from
AGENT_BOARD_HOST (default 0.0.0.0) and AGENT_BOARD_PORT (default 8047).

Loopback clients (localhost) need no key. LAN clients must open the link from
Settings > LAN access, which ends in ?key=...; the key is stored in
~/.agent-board/lan.json and stays the same until reset in Settings. There are
no tunnels. Set AGENT_BOARD_HOST=127.0.0.1 to keep the board loopback-only.
"""

from __future__ import annotations

import argparse
import errno
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import lan_access
import voice_setup

HERE = Path(__file__).resolve().parent
WEB_DIR = HERE / "webui"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8047
MAX_BODY = 9 * 1024 * 1024  # JSON posts; bodies over 8 KB spill to a text file
MAX_UPLOAD = 8 * 1024 * 1024
MAX_VOICE_BODY = 16 * 1024 * 1024
UPLOAD_DIRNAME = "uploads"
VOICE_DIRNAME = ".venv-voice"
VOICE_DEFAULT_PORT = 8791
HUMAN_AUTHOR = "human"
LAN_COOKIE = "agent_board_lan_key"
LAN_COOKIE_MAX_AGE = 30 * 24 * 60 * 60
STALE_SOURCES = (
    "server.py",
    "webui.py",
    "master_service.py",
    "handoff_service.py",
    "lan_access.py",
    "git_service.py",
    "terminal_service.py",
    "voice_service.py",
    "voice_setup.py",
)
SERVER_STARTED_AT = time.time()


def uploads_dirs(home: Path) -> list[str]:
    """Spellings of the uploads folder the chat UI may map to /uploads/<stored>."""
    folder = Path(home) / UPLOAD_DIRNAME
    found = [str(folder.resolve()), os.path.abspath(folder)]
    try:
        found.append("~/" + folder.resolve().relative_to(Path.home().resolve()).as_posix())
    except (ValueError, RuntimeError):
        pass
    return list(dict.fromkeys(found))


def restart_status() -> dict:
    """Report server source files changed after this process started."""
    stale = []
    for name in STALE_SOURCES:
        try:
            mtime = (HERE / name).stat().st_mtime
        except OSError:
            continue
        if mtime > SERVER_STARTED_AT + 0.5:
            stale.append(name)
    return {"needed": bool(stale), "files": stale}

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/vendor/xterm.js": ("vendor/xterm.js", "text/javascript; charset=utf-8"),
    "/static/vendor/xterm.css": ("vendor/xterm.css", "text/css; charset=utf-8"),
    "/static/vendor/addon-fit.js": ("vendor/addon-fit.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- config / helpers


def board_host() -> str:
    return (os.environ.get("AGENT_BOARD_HOST") or DEFAULT_HOST).strip() or DEFAULT_HOST


def board_port() -> int:
    raw = (os.environ.get("AGENT_BOARD_PORT") or "").strip()
    if raw:
        try:
            value = int(raw)
            if 1 <= value <= 65535:
                return value
        except ValueError:
            pass
    return DEFAULT_PORT


def board_url(host: str | None = None, port: int | None = None) -> str:
    host = host or board_host()
    port = port or board_port()
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


def web_disabled() -> bool:
    return (os.environ.get("AGENT_BOARD_WEB") or "").strip().lower() in (
        "0",
        "false",
        "no",
        "off",
        "disabled",
    )


def load_server():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import server  # noqa: PLC0415

    return server


def load_master_service():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import master_service  # noqa: PLC0415

    return master_service


def load_git_service():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import git_service  # noqa: PLC0415

    return git_service


def load_hook_installer():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import install  # noqa: PLC0415

    return install


def load_terminal_service():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import terminal_service  # noqa: PLC0415

    return terminal_service


_TERMINAL_MANAGER_LOCK = threading.Lock()


# --------------------------------------------------------------------------- local voice sidecar

_VOICE_PROC_LOCK = threading.Lock()


def voice_python() -> Path:
    override = (os.environ.get("AGENT_BOARD_VOICE_PYTHON") or "").strip()
    if override:
        return Path(override)
    target = HERE / VOICE_DIRNAME
    if sys.platform.startswith("win"):
        return target / "Scripts" / "python.exe"
    return target / "bin" / "python"


def voice_port() -> int:
    raw = (os.environ.get("AGENT_BOARD_VOICE_PORT") or "").strip()
    if raw:
        try:
            value = int(raw)
            if 1 <= value <= 65535:
                return value
        except ValueError:
            pass
    return VOICE_DEFAULT_PORT


def voice_base_url() -> str:
    return f"http://127.0.0.1:{voice_port()}"


def voice_installed() -> bool:
    return voice_python().is_file() and (HERE / "voice_service.py").is_file()


def voice_health(timeout: float = 0.8) -> dict | None:
    try:
        with urllib.request.urlopen(f"{voice_base_url()}/health", timeout=timeout) as res:
            data = json.loads(res.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("ok") and data.get("service") == "agent-board-voice":
            return data
        return None
    except Exception:
        return None


def _voice_http(method: str, path: str, body: bytes | None = None, content_type: str | None = None, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(f"{voice_base_url()}{path}", data=body, method=method)
    if content_type:
        req.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            raw = res.read()
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        try:
            data = json.loads(payload.decode("utf-8"))
        except Exception:
            data = {}
        message = data.get("error") if isinstance(data, dict) else None
        raise ApiError(exc.code if 400 <= exc.code < 600 else HTTPStatus.BAD_GATEWAY, message or f"voice service error ({exc.code})") from None
    except (urllib.error.URLError, OSError) as exc:
        raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, f"local voice service is not reachable: {exc}") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ApiError(HTTPStatus.BAD_GATEWAY, "voice service sent an invalid response") from None
    if not isinstance(data, dict):
        raise ApiError(HTTPStatus.BAD_GATEWAY, "voice service sent an invalid response")
    if data.get("ok") is False:
        raise ApiError(HTTPStatus.BAD_GATEWAY, str(data.get("error") or "voice service error"))
    return data


def ensure_voice_running(start_timeout: float = 30.0) -> dict:
    """Return voice sidecar health, starting it on 127.0.0.1 when needed."""
    if not voice_installed():
        raise ApiError(
            HTTPStatus.SERVICE_UNAVAILABLE,
            "Local voice service is not installed. Run: python3 voice_setup.py setup",
        )
    health = voice_health()
    if health is not None:
        return health
    with _VOICE_PROC_LOCK:
        health = voice_health()
        if health is not None:
            return health
        board = load_server()
        log_path = board.HOME / "voice.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_file = open(log_path, "ab", buffering=0)
        except OSError as exc:
            raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, f"could not open voice log: {exc}") from None
        try:
            proc = subprocess.Popen(
                [
                    str(voice_python()),
                    str(HERE / "voice_service.py"),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(voice_port()),
                ],
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                cwd=str(HERE),
            )
        except OSError as exc:
            raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, f"could not start local voice service: {exc}") from None
        finally:
            log_file.close()
        try:
            (board.HOME / "voice.pid").write_text(str(proc.pid), encoding="utf-8")
        except OSError:
            pass
        deadline = time.time() + max(1.0, start_timeout)
        while time.time() < deadline:
            health = voice_health(timeout=0.5)
            if health is not None:
                return health
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        raise ApiError(
            HTTPStatus.SERVICE_UNAVAILABLE,
            "Local voice service did not start; see ~/.agent-board/voice.log",
        )


_VOICE_INSTALL_LOCK = threading.Lock()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform.startswith("win"):
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def voice_install_paths(engine: str) -> tuple[Path, Path, Path]:
    home = load_server().HOME
    return (
        home / f"voice-install-{engine}.json",
        home / f"voice-install-{engine}.pid",
        home / f"voice-install-{engine}.log",
    )


def read_voice_install(engine: str) -> dict | None:
    progress_path, pid_path, _log_path = voice_install_paths(engine)
    payload: dict = {}
    try:
        raw = json.loads(progress_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            payload = raw
    except (OSError, ValueError):
        payload = {}
    pid = 0
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        pid = 0
    phase = str(payload.get("phase") or "")
    alive = _pid_alive(pid) if pid else False
    if phase in ("env", "deps", "model") or not payload:
        if alive:
            if not payload:
                payload = {"engine": engine, "phase": "env", "percent": -1, "message": "Starting install"}
            payload["active"] = True
            return payload
        if pid and phase in ("env", "deps", "model"):
            payload["phase"] = "error"
            payload["error"] = payload.get("error") or "Installer stopped before it finished"
            payload["message"] = "Install failed"
            payload["active"] = False
            return payload
        if payload:
            payload["active"] = False
        return payload or None
    payload["active"] = False
    return payload


def start_voice_install(board, engine: str) -> dict:
    if engine not in voice_setup.MODELS:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"voice engine {engine!r} has no install to run")
    with _VOICE_INSTALL_LOCK:
        current = read_voice_install(engine)
        if current and current.get("active"):
            return current
        progress_path, pid_path, log_path = voice_install_paths(engine)
        try:
            progress_path.parent.mkdir(parents=True, exist_ok=True)
            log_file = open(log_path, "ab", buffering=0)
        except OSError as exc:
            raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, f"could not open voice install log: {exc}") from None
        try:
            proc = subprocess.Popen(
                [sys.executable, str(HERE / "voice_install.py"), engine, str(progress_path)],
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                cwd=str(HERE),
            )
        except OSError as exc:
            raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, f"could not start voice install: {exc}") from None
        finally:
            log_file.close()
        try:
            pid_path.write_text(str(proc.pid), encoding="utf-8")
            progress_path.write_text(
                json.dumps({"engine": engine, "phase": "env", "percent": -1, "message": "Starting install"}),
                encoding="utf-8",
            )
        except OSError:
            pass
        return read_voice_install(engine) or {"engine": engine, "phase": "env", "active": True}


def voice_payload(board) -> dict:
    config = board.read_voice_config()
    installed = voice_installed()
    health = voice_health() if installed else None
    health = health or {}
    engines = []
    for entry in config["engines"]:
        item = dict(entry)
        engine_id = item.get("id")
        if item.get("packaged") or engine_id == "browser":
            item.update({"installed": True, "installing": False, "progress": None, "error": None})
            engines.append(item)
            continue
        cached = bool(voice_setup.model_cached(engine_id))
        progress = read_voice_install(engine_id) or {}
        phase = str(progress.get("phase") or "")
        installing = bool(progress.get("active")) and phase in ("env", "deps", "model")
        error = progress.get("error") if phase == "error" else None
        item.update(
            {
                "installed": bool(installed and cached),
                "model_cached": cached,
                "venv": bool(installed),
                "installing": installing,
                "error": error,
                "progress": {
                    "phase": phase,
                    "percent": progress.get("percent"),
                    "downloaded": progress.get("downloaded"),
                    "total": progress.get("total"),
                    "message": progress.get("message"),
                }
                if installing or (phase == "error" and progress.get("updated"))
                else None,
            }
        )
        engines.append(item)
    return {
        "ok": True,
        "engine": config["engine"],
        "default_engine": config["default_engine"],
        "engines": engines,
        "service": {
            "installed": bool(installed),
            "running": bool(health),
            "engine": health.get("engine"),
            "loading": health.get("loading"),
            "error": health.get("error"),
            "device": health.get("device"),
            "loaded_at": health.get("loaded_at"),
        },
    }


def open_folder(path: Path) -> str:
    """Open a folder in the OS file manager and return the opener name."""
    if sys.platform.startswith("win"):
        os.startfile(str(path))  # type: ignore[attr-defined]
        return "explorer"
    if sys.platform == "darwin":
        command = ["open", str(path)]
    else:
        candidates = []
        xdg_open = shutil.which("xdg-open")
        if xdg_open:
            candidates.append(xdg_open)
        for name in ("nemo", "nautilus", "dolphin", "thunar", "pcmanfm", "caja"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
        if not candidates:
            raise ApiError(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "no file manager opener found (tried xdg-open, nemo, nautilus, dolphin, thunar, pcmanfm, caja)",
            )
        command = [candidates[0], str(path)]
    try:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, f"could not open folder: {exc}") from None
    return Path(command[0]).name or command[0]


def pick_folder(start: Path | None = None) -> str | None:
    """Open the OS folder picker and return the selected path, or None if cancelled."""
    initial = ""
    if start is not None:
        try:
            candidate = Path(start).expanduser()
            if candidate.is_dir():
                initial = str(candidate.resolve())
        except OSError:
            initial = ""
    if sys.platform.startswith("win"):
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            raise ApiError(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "no folder picker found (tried powershell)",
            )
        escaped = initial.replace("'", "''")
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$f.Description = 'Choose project folder'; "
            + (f"$f.SelectedPath = '{escaped}'; " if escaped else "")
            + "if ($f.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
            "{ [Console]::Out.Write($f.SelectedPath) }"
        )
        command = [shell, "-NoProfile", "-STA", "-Command", script]
    elif sys.platform == "darwin":
        escaped = initial.replace("\\", "\\\\").replace('"', '\\"')
        script = 'POSIX path of (choose folder with prompt "Choose project folder"'
        if escaped:
            script += f' default location (POSIX file "{escaped}")'
        script += ")"
        command = ["osascript", "-e", script]
    else:
        picker = None
        for name in ("zenity", "kdialog", "yad"):
            found = shutil.which(name)
            if found:
                picker = (name, found)
                break
        if picker is None:
            raise ApiError(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "no folder picker found (tried zenity, kdialog, yad)",
            )
        name, found = picker
        if name == "kdialog":
            command = [
                found,
                "--getexistingdirectory",
                initial or str(HERE),
                "--title",
                "Choose project folder",
            ]
        else:
            command = [found, "--file-selection", "--directory", "--title=Choose project folder"]
            if initial:
                command.append(f"--filename={initial.rstrip(os.sep) + os.sep}")
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=600,
        )
    except FileNotFoundError as exc:
        raise ApiError(
            HTTPStatus.SERVICE_UNAVAILABLE, f"folder picker is not installed: {exc}"
        ) from None
    except subprocess.TimeoutExpired:
        raise ApiError(HTTPStatus.GATEWAY_TIMEOUT, "folder picker timed out") from None
    except OSError as exc:
        raise ApiError(
            HTTPStatus.INTERNAL_SERVER_ERROR, f"could not open folder picker: {exc}"
        ) from None
    output = (result.stdout or "").strip()
    error = (result.stderr or "").strip()
    if result.returncode != 0:
        if sys.platform == "darwin" and result.returncode == 1 and (
            "-128" in error or "User cancel" in error
        ):
            return None
        if not error:
            return None
        raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, f"could not open folder picker: {error}")
    if not output:
        return None
    try:
        selected = Path(output).expanduser()
    except (OSError, ValueError) as exc:
        raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, f"invalid folder picked: {exc}") from None
    return str(selected)


def _first(qs: dict, name: str, default: str | None = None) -> str | None:
    values = qs.get(name)
    if not values:
        return default
    return values[0]


def _qs_int(qs: dict, name: str) -> int | None:
    raw = _first(qs, name)
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except ValueError:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{name} must be an integer")


def _qs_bool(qs: dict, name: str) -> bool:
    raw = _first(qs, name)
    if raw is None:
        return False
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


_MENTION_RE = re.compile(r"(?:^|[^A-Za-z0-9_.:-])@([A-Za-z0-9_.:-]+)")


def _mentions_human(body: object, to_author: object = None) -> bool:
    """True when a message addresses the human directly or mentions @human."""
    if str(to_author or "").strip().lower() == HUMAN_AUTHOR:
        return True
    for match in _MENTION_RE.finditer(str(body or "")):
        if match.group(1).rstrip(".:-").lower() == HUMAN_AUTHOR:
            return True
    return False


def notification_feed(board, qs: dict, service: object = None) -> dict:
    """New @human mentions, master replies and pending master questions after the cursors."""

    def read(con):
        latest_seq = int(
            con.execute("SELECT COALESCE(MAX(seq), 0) FROM messages").fetchone()[0]
        )
        owned_ready = (
            con.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'owned_turns'"
            ).fetchone()
            is not None
            and con.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'owned_agents'"
            ).fetchone()
            is not None
        )
        latest_turn = 0
        if owned_ready:
            latest_turn = int(
                con.execute(
                    "SELECT COALESCE(MAX(t.id), 0) FROM owned_turns t "
                    "JOIN owned_agents a ON a.handle = t.handle "
                    "WHERE a.role = 'master' AND t.role = 'assistant'"
                ).fetchone()[0]
            )
        items = []
        since_raw = _first(qs, "since")
        if since_raw is None:
            seq_cursor = latest_seq
        else:
            try:
                since = max(0, int(since_raw))
            except (TypeError, ValueError):
                since = latest_seq
            author_master_sql = (
                "EXISTS (SELECT 1 FROM owned_agents a WHERE a.handle = m.author AND a.role = 'master')"
                if owned_ready
                else "0"
            )
            params = [since, HUMAN_AUTHOR, HUMAN_AUTHOR]
            master_reply_sql = ""
            if owned_ready:
                master_reply_sql = (
                    "OR (m.reply_to IS NOT NULL AND EXISTS ("
                    "SELECT 1 FROM messages p WHERE p.room = m.room AND p.seq = m.reply_to "
                    "AND p.author = ?) AND EXISTS ("
                    "SELECT 1 FROM owned_agents a WHERE a.handle = m.author AND a.role = 'master')) "
                )
                params.append(HUMAN_AUTHOR)
            rows = con.execute(
                "SELECT m.seq, m.room, m.author, m.kind, m.to_author, m.body, m.reply_to, m.created_at, "
                "r.project, "
                "(SELECT p.author FROM messages p WHERE p.room = m.room AND p.seq = m.reply_to) AS reply_author, "
                f"{author_master_sql} AS author_is_master "
                "FROM messages m LEFT JOIN rooms r ON r.id = m.room "
                "WHERE m.seq > ? AND m.author != ? "
                "AND (m.to_author = ? OR instr(lower(m.body), '@human') > 0 "
                + master_reply_sql
                + ") ORDER BY m.seq LIMIT 100",
                tuple(params),
            ).fetchall()
            seq_cursor = (
                max([since] + [int(row["seq"]) for row in rows]) if rows else latest_seq
            )
            for row in rows:
                if str(row["to_author"] or "").strip().lower() == HUMAN_AUTHOR:
                    reason = "to"
                elif _mentions_human(row["body"]):
                    reason = "mention"
                elif (
                    row["reply_to"] is not None
                    and row["reply_author"] == HUMAN_AUTHOR
                    and row["author_is_master"]
                ):
                    reason = "reply"
                else:
                    continue
                items.append(
                    {
                        "type": "mention",
                        "reason": reason,
                        "seq": int(row["seq"]),
                        "room": row["room"],
                        "project": row["project"] or "",
                        "author": row["author"],
                        "kind": row["kind"],
                        "body": str(row["body"] or "")[:500],
                        "created_at": row["created_at"],
                    }
                )
        turn_raw = _first(qs, "turn")
        if turn_raw is None or not owned_ready:
            turn_cursor = latest_turn
        else:
            try:
                turn_since = max(0, int(turn_raw))
            except (TypeError, ValueError):
                turn_since = latest_turn
            turn_rows = con.execute(
                "SELECT t.id, t.handle, t.text, t.at, a.project FROM owned_turns t "
                "JOIN owned_agents a ON a.handle = t.handle "
                "WHERE a.role = 'master' AND t.role = 'assistant' AND t.id > ? "
                "ORDER BY t.id LIMIT 100",
                (turn_since,),
            ).fetchall()
            turn_cursor = (
                max([turn_since] + [int(row["id"]) for row in turn_rows])
                if turn_rows
                else latest_turn
            )
            for row in turn_rows:
                text = str(row["text"] or "").strip()
                if not text:
                    continue
                items.append(
                    {
                        "type": "master",
                        "id": int(row["id"]),
                        "handle": row["handle"],
                        "project": row["project"] or "",
                        "text": text[:500],
                        "at": row["at"],
                    }
                )
        questions = []
        if service is not None and owned_ready and hasattr(service, "live_state"):
            master_rows = con.execute(
                "SELECT handle, project FROM owned_agents "
                "WHERE role = 'master' AND state != 'retired'"
            ).fetchall()
            for agent in master_rows:
                try:
                    live = service.live_state(agent["handle"])
                except Exception:
                    continue
                question = live.get("pending_question") if isinstance(live, dict) else None
                if not isinstance(question, dict):
                    continue
                form_id = str(question.get("id") or "").strip()
                if not form_id:
                    continue
                questions.append(
                    {
                        "type": "question",
                        "handle": agent["handle"],
                        "project": agent["project"] or "",
                        "form_id": form_id,
                        "title": str(question.get("title") or "Question")[:300],
                    }
                )
        return {"seq": seq_cursor, "turn": turn_cursor, "items": items, "questions": questions}

    result = board._read(read)
    if not isinstance(result, dict):
        return {"seq": 0, "turn": 0, "items": [], "questions": []}
    return result


def _json_meta(board, port: int) -> dict:
    return {
        "version": board.VERSION,
        "root": str(HERE),
        "python": sys.executable,
        "server": str(HERE / "server.py"),
        "install": str(HERE / "install.py"),
        "client": str(HERE / "client" / "board.py"),
        "idle": str(HERE / "client" / "idle.py"),
        "webui": str(HERE / "webui.py"),
        "board_url": board_url(port=port),
    }


# --------------------------------------------------------------------------- request handler


class BoardHandler(BaseHTTPRequestHandler):
    server_version = "agent-board-web/1.2"
    protocol_version = "HTTP/1.0"

    @property
    def board(self):
        return self.server.board  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # keep successful polling out of stderr/log
        pass

    # -- responses ----------------------------------------------------------

    def _send_bytes(self, status: int, body: bytes, content_type: str, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if getattr(self, "_lan_set_cookie", False):
            self._lan_set_cookie = False
            lan_key = lan_access.read_config(self.board.HOME).get("key") or ""
            if lan_key:
                self.send_header(
                    "Set-Cookie",
                    f"{LAN_COOKIE}={lan_key}; Path=/; HttpOnly; SameSite=Lax; Max-Age={LAN_COOKIE_MAX_AGE}",
                )
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(self, status: int, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            int(status),
            body,
            "application/json; charset=utf-8",
            {"Cache-Control": "no-store"},
        )

    def _send_error_json(self, status: int, message: str):
        self._send_json(status, {"ok": False, "error": message})

    def _read_json(self) -> dict:
        length_raw = self.headers.get("Content-Length")
        if not length_raw:
            return {}
        try:
            length = int(length_raw)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "invalid Content-Length") from None
        if length < 0 or length > MAX_BODY:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body is too large (64 KB max)")
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "request body is not valid JSON") from None
        if not isinstance(data, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "JSON body must be an object")
        return data

    def _client_is_local(self) -> bool:
        """True only for loopback clients (same machine). LAN clients need the key."""
        try:
            raw = str(self.client_address[0] or "").split("%", 1)[0]
            address = ipaddress.ip_address(raw)
        except (ValueError, IndexError, TypeError):
            return False
        if address.version == 6 and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        return address.is_loopback

    def _cookie_value(self, name: str) -> str:
        raw = self.headers.get("Cookie") or ""
        if not raw:
            return ""
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except CookieError:
            return ""
        morsel = jar.get(name)
        return morsel.value if morsel is not None else ""

    def _lan_gate(self, parsed) -> None:
        """Let loopback in freely; LAN clients need the saved key or its cookie."""
        self._lan_set_cookie = False
        if self._client_is_local():
            return
        config = lan_access.read_config(self.board.HOME)
        expected = str(config.get("key") or "")
        if not config.get("enabled") or not expected:
            raise ApiError(
                HTTPStatus.FORBIDDEN,
                "LAN access is off on this board; enable it in Settings > LAN access on the board computer",
            )
        query = parse_qs(parsed.query, keep_blank_values=True)
        offered_query = (query.get("key") or [""])[0]
        offered_cookie = self._cookie_value(LAN_COOKIE)
        expected_bytes = expected.encode("utf-8")
        if offered_query and hmac.compare_digest(offered_query.encode("utf-8"), expected_bytes):
            self._lan_set_cookie = True
            return
        if offered_cookie and hmac.compare_digest(offered_cookie.encode("utf-8"), expected_bytes):
            return
        raise ApiError(
            HTTPStatus.FORBIDDEN,
            "Access key required; open this board with the LAN link (ends in ?key=...) from Settings > LAN access on the board computer",
        )

    def _check_host(self):
        raw = self.headers.get("Host")
        if not raw or not raw.strip():
            raise ApiError(HTTPStatus.FORBIDDEN, "missing Host header")
        host = raw.strip().lower()
        if not re.fullmatch(r"[a-z0-9.\-:\[\]]+", host):
            raise ApiError(HTTPStatus.FORBIDDEN, f"invalid Host header {raw!r}")
        if host.startswith("["):
            end = host.find("]")
            hostname = host[1:end] if end != -1 else host
        else:
            hostname = host.rsplit(":", 1)[0] if ":" in host else host
        hostname = hostname.rstrip(".")
        bound = str(self.server.server_address[0] or "").strip("[]").lower()
        allowed = lan_access.local_host_names()
        if bound and bound not in ("0.0.0.0", "::"):
            allowed.add(bound)
        configured = (os.environ.get("AGENT_BOARD_HOST") or "").strip().strip("[]").lower()
        if configured and configured not in ("0.0.0.0", "::"):
            allowed.add(configured)
        if hostname in allowed:
            return
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            address = None
        if address is not None:
            if address.is_loopback:
                return
            local_ips = lan_access.local_ip_addresses()
            if str(address) in local_ips:
                return
            if address.version == 6 and address.ipv4_mapped and str(address.ipv4_mapped) in local_ips:
                return
        port = self.server.server_address[1]
        raise ApiError(
            HTTPStatus.FORBIDDEN,
            f"Host {raw!r} is not this board; open the local UI at {board_url(port=port)}",
        )

    def _check_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return
        host = self.headers.get("Host", "")
        if urlparse(origin).netloc.lower() != host.lower():
            raise ApiError(HTTPStatus.FORBIDDEN, "cross-origin requests are not allowed")

    def _serve_static(self, path: str):
        if path.startswith("/uploads/"):
            name = unquote(path[len("/uploads/"):])
            if not name or "/" in name or "\\" in name or name.startswith("."):
                self._send_error_json(HTTPStatus.NOT_FOUND, "not found")
                return
            target = self.board.HOME / UPLOAD_DIRNAME / name
            try:
                if target.is_symlink() or not target.is_file():
                    raise FileNotFoundError(name)
                body = target.read_bytes()
            except OSError:
                self._send_error_json(HTTPStatus.NOT_FOUND, "file not found")
                return
            content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name) or "file"
            self._send_bytes(
                HTTPStatus.OK,
                body,
                content_type,
                {
                    "Cache-Control": "public, max-age=3600",
                    "X-Frame-Options": "DENY",
                    "Content-Disposition": f'inline; filename="{safe_name}"',
                    "Content-Security-Policy": "default-src 'none'; sandbox",
                },
            )
            return
        entry = STATIC_FILES.get(path)
        if entry is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not found")
            return
        filename, content_type = entry
        target = WEB_DIR / filename
        try:
            body = target.read_bytes()
        except OSError:
            self._send_error_json(HTTPStatus.NOT_FOUND, "web UI asset is missing; reinstall or check webui/")
            return
        headers = {
            "Cache-Control": "no-cache",
            "X-Frame-Options": "DENY",
        }
        if filename == "index.html":
            headers["Content-Security-Policy"] = CSP
        elif filename == "favicon.svg":
            headers["Cache-Control"] = "public, max-age=3600"
        self._send_bytes(HTTPStatus.OK, body, content_type, headers)

    # -- request lifecycle --------------------------------------------------

    def do_GET(self):
        self._handle("GET")

    def do_HEAD(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, HEAD, POST, PUT, PATCH, DELETE")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _handle(self, method: str):
        try:
            parsed = urlparse(self.path)
            self._check_host()
            self._lan_gate(parsed)
            path = parsed.path or "/"
            if path.startswith("/api/"):
                self._handle_api(method, parsed)
            elif method == "GET":
                self._serve_static(path)
            else:
                self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
        except ApiError as exc:
            self._send_error_json(exc.status, str(exc))
        except Exception as exc:  # keep serving; log details for the operator
            if isinstance(exc, BrokenPipeError) or isinstance(exc, ConnectionResetError):
                return
            try:
                self.board.log("web ui error:\n" + traceback.format_exc())
            except Exception:
                pass
            try:
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "internal error; see server.log")
            except Exception:
                pass

    # -- API dispatch -------------------------------------------------------

    def _tool(self, name: str, args: dict) -> dict:
        try:
            if args.get("author") == HUMAN_AUTHOR:
                # The local Web UI owns the human author: a new tab or browser
                # profile must never be refused as "in use by another session".
                resolved = self.board.webui_human_session(args)
                if resolved is not None:
                    args = dict(args)
                    args["session"] = resolved
            text, payload = getattr(self.board, name)(args)
        except self.board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
        return {"ok": True, "text": text, "data": payload}

    def _owned(self):
        service = getattr(self.server, "master", None)
        if service is None:
            raise ApiError(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "owned agents need the standalone Web UI (./run.sh or webui.py); "
                "this server was started by an MCP process",
            )
        return service

    def _handle_upload(self, raw_room: str, qs: dict):
        board = self.board
        try:
            room = board._normalise_room(raw_room)
        except board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None

        def room_exists(con):
            return con.execute("SELECT 1 FROM rooms WHERE id = ?", (room,)).fetchone() is not None

        if not board._read(room_exists):
            raise ApiError(HTTPStatus.NOT_FOUND, f"room {room} does not exist")
        raw_name = _first(qs, "name") or "file"
        base = Path(raw_name.replace("\\", "/")).name.strip() or "file"
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip(".-")[:80] or "file"
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not content_type or content_type == "application/octet-stream":
            content_type = mimetypes.guess_type(safe)[0] or "application/octet-stream"
        length_raw = self.headers.get("Content-Length")
        try:
            length = int(length_raw or 0)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "invalid Content-Length") from None
        if length < 0:
            raise ApiError(HTTPStatus.BAD_REQUEST, "invalid Content-Length")
        if length > MAX_UPLOAD:
            raise ApiError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                f"file is over the {MAX_UPLOAD // (1024 * 1024)} MB upload limit",
            )
        data = self.rfile.read(length) if length else b""
        stored = f"{uuid.uuid4().hex[:12]}-{safe}"
        target = board.HOME / UPLOAD_DIRNAME
        try:
            target.mkdir(parents=True, exist_ok=True)
            (target / stored).write_bytes(data)
        except OSError as exc:
            raise ApiError(
                HTTPStatus.INTERNAL_SERVER_ERROR, f"could not save the upload: {exc}"
            ) from None
        kind = "image" if content_type.startswith("image/") else "file"
        self._send_json(
            HTTPStatus.CREATED,
            {
                "ok": True,
                "text": f"uploaded {base} ({len(data)} bytes)",
                "data": {
                    "id": stored,
                    "name": base[:200],
                    "kind": kind,
                    "size": len(data),
                    "mime": content_type,
                    "url": f"/uploads/{stored}",
                },
            },
        )

    def _read_voice_body(self) -> bytes:
        length_raw = self.headers.get("Content-Length")
        if not length_raw:
            return b""
        try:
            length = int(length_raw)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "invalid Content-Length") from None
        if length < 0:
            raise ApiError(HTTPStatus.BAD_REQUEST, "invalid Content-Length")
        if length > MAX_VOICE_BODY:
            raise ApiError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                f"audio body is too large ({MAX_VOICE_BODY // (1024 * 1024)} MB max)",
            )
        return self.rfile.read(length) if length else b""

    def _with_attachments(self, text, attachments):
        """Append uploaded files to an owned-agent prompt as absolute paths it can open."""
        if not attachments:
            return text
        if not isinstance(attachments, list):
            raise ApiError(HTTPStatus.BAD_REQUEST, "attachments must be an array")
        lines = []
        for item in attachments[:20]:
            stored = item.get("id") if isinstance(item, dict) else item
            if not isinstance(stored, str) or not stored or "/" in stored or "\\" in stored or stored.startswith("."):
                raise ApiError(HTTPStatus.BAD_REQUEST, "attachments: each entry needs an uploaded file id")
            upload = self.board.HOME / UPLOAD_DIRNAME / stored
            path = upload.resolve()
            if upload.is_symlink() or not path.is_file():
                raise ApiError(HTTPStatus.BAD_REQUEST, f"attachment {stored} was not found; upload it again")
            kind = "image" if (mimetypes.guess_type(stored)[0] or "").startswith("image/") else "file"
            name = item.get("name") if isinstance(item, dict) and isinstance(item.get("name"), str) else stored
            lines.append(f"- {path} ({kind}: {name[:200]})")
        block = "Attached files (open each path with your file-reading tool to see it):\n" + "\n".join(lines)
        base = text.strip() if isinstance(text, str) else ""
        return f"{base}\n\n{block}" if base else block

    def _remove_agent(self, raw_room: str, raw_author: str) -> dict:
        board = self.board
        try:
            room = board._normalise_room(raw_room)
            author = board._normalise_author(raw_author)
        except board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
        if author == HUMAN_AUTHOR:
            raise ApiError(
                HTTPStatus.BAD_REQUEST,
                "the human cannot be removed from Connected agents",
            )

        def work(con):
            row = con.execute("SELECT id FROM rooms WHERE id = ?", (room,)).fetchone()
            if row is None:
                raise board.BoardError(f"room {room} does not exist")
            in_messages = con.execute(
                "SELECT 1 FROM messages WHERE room = ? AND author = ? LIMIT 1",
                (room, author),
            ).fetchone()
            in_members = con.execute(
                "SELECT 1 FROM members WHERE room = ? AND author = ?",
                (room, author),
            ).fetchone()
            if in_messages is None and in_members is None:
                raise board.BoardError(f"{author} is not in {room} connected agents")
            con.execute("DELETE FROM members WHERE room = ? AND author = ?", (room, author))
            con.execute("DELETE FROM room_starred_agents WHERE room = ? AND author = ?", (room, author))
            con.execute(
                "INSERT INTO room_removed_agents (room, author, removed_at) VALUES (?, ?, ?) "
                "ON CONFLICT(room, author) DO UPDATE SET removed_at = excluded.removed_at",
                (room, author, board._now_iso()),
            )
            return {"room": room, "author": author}

        try:
            return board._write(work)
        except board.BoardError as exc:
            message = str(exc)
            status = (
                HTTPStatus.NOT_FOUND
                if message.endswith(" does not exist")
                or message.endswith(" connected agents")
                else HTTPStatus.BAD_REQUEST
            )
            raise ApiError(status, message) from None

    def _star_agent(self, raw_room: str, raw_author: str, starred: object) -> dict:
        board = self.board
        try:
            room = board._normalise_room(raw_room)
            author = board._normalise_author(raw_author)
        except board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
        if not isinstance(starred, bool):
            raise ApiError(HTTPStatus.BAD_REQUEST, "starred must be true or false")
        if author == HUMAN_AUTHOR:
            raise ApiError(
                HTTPStatus.BAD_REQUEST,
                "the human cannot be starred",
            )

        def work(con):
            row = con.execute("SELECT id FROM rooms WHERE id = ?", (room,)).fetchone()
            if row is None:
                raise board.BoardError(f"room {room} does not exist")
            in_messages = con.execute(
                "SELECT 1 FROM messages WHERE room = ? AND author = ? LIMIT 1",
                (room, author),
            ).fetchone()
            in_members = con.execute(
                "SELECT 1 FROM members WHERE room = ? AND author = ?",
                (room, author),
            ).fetchone()
            if in_messages is None and in_members is None:
                raise board.BoardError(f"{author} is not in {room} connected agents")
            stamp = board._now_iso()
            if starred:
                con.execute(
                    "INSERT INTO room_starred_agents (room, author, starred_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(room, author) DO UPDATE SET starred_at = excluded.starred_at",
                    (room, author, stamp),
                )
            else:
                con.execute(
                    "DELETE FROM room_starred_agents WHERE room = ? AND author = ?",
                    (room, author),
                )
            return {"room": room, "author": author, "starred": starred}

        try:
            return board._write(work)
        except board.BoardError as exc:
            message = str(exc)
            status = (
                HTTPStatus.NOT_FOUND
                if message.endswith(" does not exist")
                or message.endswith(" connected agents")
                else HTTPStatus.BAD_REQUEST
            )
            raise ApiError(status, message) from None

    def _delete_room(self, raw_room: str) -> dict:
        board = self.board
        try:
            room = board._normalise_room(raw_room)
        except board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None

        def work(con):
            row = con.execute("SELECT id FROM rooms WHERE id = ?", (room,)).fetchone()
            if row is None:
                raise board.BoardError(f"room {room} does not exist")
            deleted = {
                "messages": con.execute(
                    "SELECT COUNT(*) FROM messages WHERE room = ?", (room,)
                ).fetchone()[0],
                "members": con.execute(
                    "SELECT COUNT(*) FROM members WHERE room = ?", (room,)
                ).fetchone()[0],
                # claims are project-wide leases now; deleting one room keeps them
                "claims": 0,
            }
            con.execute("DELETE FROM room_notes WHERE room = ?", (room,))
            con.execute("DELETE FROM room_removed_agents WHERE room = ?", (room,))
            con.execute("DELETE FROM members WHERE room = ?", (room,))
            con.execute("DELETE FROM messages WHERE room = ?", (room,))
            con.execute("DELETE FROM rooms WHERE id = ?", (room,))
            return {"room": room, "deleted": deleted}

        try:
            return board._write(work)
        except board.BoardError as exc:
            message = str(exc)
            status = (
                HTTPStatus.NOT_FOUND
                if message.endswith(" does not exist")
                else HTTPStatus.BAD_REQUEST
            )
            raise ApiError(status, message) from None

    def _rename_room(self, raw_room: str, raw_name) -> dict:
        board = self.board
        try:
            room = board._normalise_room(raw_room)
            if not isinstance(raw_name, str) or not raw_name.strip():
                raise board.BoardError("a new room name is required")
            new_name = board._normalise_room(raw_name)
        except board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None

        def work(con):
            row = con.execute(
                "SELECT id, created_at, purpose, project, idle_timeout_s FROM rooms WHERE id = ?",
                (room,),
            ).fetchone()
            if row is None:
                raise board.BoardError(f"room {room} does not exist")
            if new_name == room:
                raise board.BoardError("that is already the room name")
            taken = con.execute("SELECT 1 FROM rooms WHERE id = ?", (new_name,)).fetchone()
            if taken is not None:
                raise board.BoardError(f"room {new_name} already exists")
            # Insert the new row first: child rows reference rooms(id) and
            # foreign_keys is ON, so the new id must exist before they move.
            con.execute(
                "INSERT INTO rooms (id, created_at, purpose, project, idle_timeout_s) "
                "VALUES (?, ?, ?, ?, ?)",
                (new_name, row["created_at"], row["purpose"], row["project"], row["idle_timeout_s"]),
            )
            moved = {
                "messages": con.execute(
                    "UPDATE messages SET room = ? WHERE room = ?", (new_name, room)
                ).rowcount,
                "members": con.execute(
                    "UPDATE members SET room = ? WHERE room = ?", (new_name, room)
                ).rowcount,
            }
            con.execute("UPDATE room_notes SET room = ? WHERE room = ?", (new_name, room))
            con.execute("UPDATE room_removed_agents SET room = ? WHERE room = ?", (new_name, room))
            con.execute("UPDATE room_starred_agents SET room = ? WHERE room = ?", (new_name, room))
            con.execute("UPDATE owned_agents SET room = ? WHERE room = ?", (new_name, room))
            for link in con.execute(
                "SELECT project, handle, rooms FROM project_agent_links"
            ).fetchall():
                try:
                    linked = json.loads(link["rooms"] or "[]")
                except (TypeError, ValueError):
                    continue
                if not isinstance(linked, list) or room not in linked:
                    continue
                updated = []
                for item in linked:
                    if item == room:
                        if new_name not in linked:
                            updated.append(new_name)
                    else:
                        updated.append(item)
                con.execute(
                    "UPDATE project_agent_links SET rooms = ? WHERE project = ? AND handle = ?",
                    (json.dumps(updated), link["project"], link["handle"]),
                )
            con.execute("DELETE FROM rooms WHERE id = ?", (room,))
            return {"room": new_name, "old": room, "new": new_name, "moved": moved}

        try:
            return board._write(work)
        except board.BoardError as exc:
            message = str(exc)
            status = (
                HTTPStatus.NOT_FOUND
                if message.endswith(" does not exist")
                else HTTPStatus.BAD_REQUEST
            )
            raise ApiError(status, message) from None

    def _clear_room_history(self, raw_room: str) -> dict:
        board = self.board
        try:
            room = board._normalise_room(raw_room)
        except board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None

        def work(con):
            row = con.execute("SELECT id FROM rooms WHERE id = ?", (room,)).fetchone()
            if row is None:
                raise board.BoardError(f"room {room} does not exist")
            cleared = con.execute(
                "SELECT COUNT(*) FROM messages WHERE room = ?", (room,)
            ).fetchone()[0]
            con.execute("DELETE FROM messages WHERE room = ?", (room,))
            # Inbox cursors restart so the empty room starts fresh.
            con.execute("UPDATE members SET cursor = 0 WHERE room = ?", (room,))
            return {"room": room, "cleared": cleared}

        try:
            return board._write(work)
        except board.BoardError as exc:
            message = str(exc)
            status = (
                HTTPStatus.NOT_FOUND
                if message.endswith(" does not exist")
                else HTTPStatus.BAD_REQUEST
            )
            raise ApiError(status, message) from None

    def _delete_project(self, raw_project: str) -> dict:
        board = self.board
        try:
            project = board._normalise_project(raw_project)
        except board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
        def work(con):
            row = con.execute("SELECT id FROM projects WHERE id = ?", (project,)).fetchone()
            if row is None:
                raise board.BoardError(f"project {project} does not exist")
            room_ids = [
                item["id"]
                for item in con.execute("SELECT id FROM rooms WHERE project = ?", (project,))
            ]
            deleted = {
                "rooms": len(room_ids),
                "messages": con.execute(
                    "SELECT COUNT(*) FROM messages WHERE room IN "
                    "(SELECT id FROM rooms WHERE project = ?)",
                    (project,),
                ).fetchone()[0],
                "members": con.execute(
                    "SELECT COUNT(*) FROM members WHERE room IN "
                    "(SELECT id FROM rooms WHERE project = ?)",
                    (project,),
                ).fetchone()[0],
                "claims": con.execute(
                    "SELECT COUNT(*) FROM claims WHERE project = ?", (project,)
                ).fetchone()[0],
            }
            con.execute(
                "DELETE FROM room_notes WHERE room IN (SELECT id FROM rooms WHERE project = ?)",
                (project,),
            )
            con.execute(
                "DELETE FROM room_removed_agents WHERE room IN (SELECT id FROM rooms WHERE project = ?)",
                (project,),
            )
            con.execute(
                "DELETE FROM messages WHERE room IN (SELECT id FROM rooms WHERE project = ?)",
                (project,),
            )
            con.execute(
                "DELETE FROM members WHERE room IN (SELECT id FROM rooms WHERE project = ?)",
                (project,),
            )
            con.execute("DELETE FROM rooms WHERE project = ?", (project,))
            con.execute("DELETE FROM project_agent_links WHERE project = ?", (project,))
            con.execute("DELETE FROM claims WHERE project = ?", (project,))
            con.execute("DELETE FROM projects WHERE id = ?", (project,))
            return {"project": project, "deleted": deleted}

        try:
            return board._write(work)
        except board.BoardError as exc:
            message = str(exc)
            status = (
                HTTPStatus.NOT_FOUND
                if message.endswith(" does not exist")
                else HTTPStatus.BAD_REQUEST
            )
            raise ApiError(status, message) from None

    # -- project tools: git, terminal, external agent links ------------------

    def _project_row(self, raw_id: str) -> dict:
        board = self.board
        try:
            project = board._normalise_project(raw_id)
        except board.BoardError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
        row = board._read(
            lambda con: con.execute(
                "SELECT id, name, purpose, root_path, created_at FROM projects WHERE id = ?",
                (project,),
            ).fetchone()
        )
        if row is None:
            raise ApiError(HTTPStatus.NOT_FOUND, f"project {project} does not exist")
        return dict(row)

    def _terminal_manager(self):
        manager = getattr(self.server, "terminals", None)
        if manager is None:
            with _TERMINAL_MANAGER_LOCK:
                manager = getattr(self.server, "terminals", None)
                if manager is None:
                    manager = load_terminal_service().TerminalManager()
                    self.server.terminals = manager
        return manager

    def _handle_project_terminal(self, method: str, parts: list, qs: dict, proj: dict, cwd: Path):
        terminal_service = load_terminal_service()
        manager = self._terminal_manager()
        project_id = proj["id"]
        try:
            if len(parts) == 5 and parts[4] == "run":
                if method != "POST":
                    raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                git = load_git_service()
                body = self._read_json()
                result = git.run_terminal_command(
                    cwd, body.get("command"), timeout=body.get("timeout", git.TERMINAL_TIMEOUT_DEFAULT)
                )
                self._send_json(HTTPStatus.OK, result)
                return
            if len(parts) == 5 and parts[4] == "start":
                if method != "POST":
                    raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                body = self._read_json()
                session = manager.start(
                    cwd, project_id, cols=body.get("cols", 80), rows=body.get("rows", 24)
                )
                payload = session.view()
                payload["ok"] = True
                self._send_json(HTTPStatus.OK, payload)
                return
            if len(parts) == 6:
                session_id = parts[4]
                action = parts[5]
                if action == "output":
                    if method != "GET":
                        raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                    session = manager.get(session_id, project_id)
                    since_raw = _first(qs, "since") or "0"
                    try:
                        since = int(since_raw)
                    except ValueError:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "since must be an integer") from None
                    wait = 20.0
                    wait_raw = _first(qs, "wait")
                    if wait_raw not in (None, ""):
                        try:
                            wait = float(wait_raw)
                        except ValueError:
                            raise ApiError(HTTPStatus.BAD_REQUEST, "wait must be a number") from None
                    payload = session.read_output(since, wait)
                    payload["ok"] = True
                    self._send_json(HTTPStatus.OK, payload)
                    return
                if action in ("input", "resize", "close"):
                    if method != "POST":
                        raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                    session = manager.get(session_id, project_id)
                    if action == "input":
                        body = self._read_json()
                        data = body.get("data")
                        if not isinstance(data, str):
                            raise ApiError(HTTPStatus.BAD_REQUEST, "input data must be a string")
                        session.write(data)
                        self._send_json(HTTPStatus.OK, {"ok": True, "id": session.id})
                        return
                    if action == "resize":
                        body = self._read_json()
                        resized = session.resize(body.get("cols"), body.get("rows"))
                        self._send_json(HTTPStatus.OK, {"ok": True, "id": session.id, **resized})
                        return
                    closed = manager.close(session_id, project_id)
                    self._send_json(HTTPStatus.OK, {"ok": True, "closed": True, **closed})
                    return
            raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")
        except terminal_service.TerminalError as exc:
            try:
                status = HTTPStatus(exc.status)
            except ValueError:
                status = HTTPStatus.BAD_REQUEST
            raise ApiError(status, str(exc)) from None

    def _handle_project_tools(self, method: str, parts: list, qs: dict):
        section = parts[3]
        if section == "agents":
            self._handle_project_agents(method, parts)
            return
        proj = self._project_row(parts[2])
        git = load_git_service()
        try:
            cwd = git.project_cwd(proj)
            if section == "terminal":
                self._handle_project_terminal(method, parts, qs, proj, cwd)
                return
            action = parts[4] if len(parts) > 4 else ""
            if method == "GET":
                if action == "status":
                    result = git.status(cwd)
                elif action == "branches":
                    result = git.branches(cwd)
                elif action == "diff":
                    result = git.diff(cwd, _first(qs, "path") or "", _qs_bool(qs, "staged"))
                elif action == "graph":
                    result = git.graph(cwd, _qs_int(qs, "limit") or 150)
                elif action == "log" and len(parts) == 6:
                    result = git.log_show(cwd, parts[5])
                elif action == "log":
                    result = git.log(cwd, _qs_int(qs, "limit") or 30)
                elif action == "auth":
                    result = git.auth_info()
                else:
                    raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")
                self._send_json(HTTPStatus.OK, result)
                return
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            if action == "stage":
                result = git.stage(cwd, body.get("paths"))
            elif action == "unstage":
                result = git.unstage(cwd, body.get("paths"))
            elif action == "discard":
                result = git.discard(cwd, body.get("path"))
            elif action == "commit":
                result = git.commit(cwd, body.get("message"), push=bool(body.get("push")))
            elif action == "push":
                result = git.push_branch(cwd)
            elif action == "pull":
                result = git.pull_branch(cwd)
            elif action == "checkout":
                result = git.checkout(cwd, body.get("branch"))
            elif action == "branch-create":
                out = git.branch_create(
                    cwd, body.get("name"), checkout_after=body.get("checkout", True) is not False
                )
                result = out
            elif action == "branch-delete":
                result = git.branch_delete(cwd, body.get("name"), force=bool(body.get("force")))
            elif action == "init":
                result = git.init_repo(
                    cwd,
                    visibility=body.get("visibility"),
                    create_remote=bool(body.get("create_remote")),
                    repo_name=body.get("repo_name"),
                )
            else:
                raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")
            self._send_json(HTTPStatus.OK, result)
        except git.ToolError as exc:
            raise ApiError(getattr(exc, "status", 400), str(exc)) from None

    def _handle_project_agents(self, method: str, parts: list):
        board = self.board
        proj = self._project_row(parts[2])
        pid = proj["id"]
        rooms = board._read(
            lambda con: [
                row["id"]
                for row in con.execute(
                    "SELECT id FROM rooms WHERE project = ? ORDER BY id", (pid,)
                )
            ]
        )
        if len(parts) == 4:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            links = board._read(
                lambda con: [
                    dict(row)
                    for row in con.execute(
                        "SELECT handle, rooms, updated_at FROM project_agent_links WHERE project = ?",
                        (pid,),
                    )
                ]
            )
            link_map: dict = {}
            updated_map: dict = {}
            for row in links:
                try:
                    room_list = json.loads(row.get("rooms") or "[]")
                except (TypeError, ValueError):
                    room_list = []
                if not isinstance(room_list, list):
                    room_list = []
                link_map[row["handle"]] = [str(item) for item in room_list if str(item) in rooms]
                updated_map[row["handle"]] = row.get("updated_at") or ""
            owned = set(
                board._read(
                    lambda con: [
                        row["handle"]
                        for row in con.execute("SELECT handle FROM owned_agents")
                    ]
                )
            )
            candidates: dict = {}
            for room in rooms:
                _, payload = board.board_roster({"room": room})
                for entry in payload.get("roster", []):
                    author = entry.get("author")
                    if not author or author == HUMAN_AUTHOR or author in owned:
                        continue
                    info = candidates.setdefault(
                        author,
                        {
                            "handle": author,
                            "online": False,
                            "presence": "offline",
                            "last_seen": None,
                            "rooms": [],
                            "member_rooms": [],
                        },
                    )
                    if room not in info["member_rooms"]:
                        info["member_rooms"].append(room)
                    if entry.get("busy"):
                        info["presence"] = "busy"
                        info["online"] = True
                    elif entry.get("online"):
                        info["online"] = True
                        if info["presence"] != "busy":
                            info["presence"] = "online"
                    seen = entry.get("seen_at")
                    if seen and (not info["last_seen"] or str(seen) > str(info["last_seen"])):
                        info["last_seen"] = seen
            disconnected: dict = {}
            for handle, room_list in link_map.items():
                if handle in owned or handle == HUMAN_AUTHOR:
                    continue
                # A disconnected agent keeps an empty link row so its access
                # stays revoked, but it must not linger as an always-offline
                # card in the main external list. Keep it in a separate
                # "disconnected" list that the Swarm view can reveal on demand
                # so rooms can be re-granted later.
                if not room_list and handle not in candidates:
                    disconnected[handle] = {
                        "handle": handle,
                        "online": False,
                        "presence": "disconnected",
                        "last_seen": updated_map.get(handle) or None,
                        "rooms": [],
                        "member_rooms": [],
                        "disconnected": True,
                    }
                    continue
                info = candidates.setdefault(
                    handle,
                    {
                        "handle": handle,
                        "online": False,
                        "presence": "offline",
                        "last_seen": updated_map.get(handle) or None,
                        "rooms": [],
                        "member_rooms": [],
                    },
                )
                info["rooms"] = room_list
            for info in candidates.values():
                handle = info["handle"]
                if handle in link_map:
                    info["rooms"] = link_map[handle]
                else:
                    # No explicit link row yet: seed the checks from the rooms
                    # where this author is already a member.
                    info["rooms"] = list(info.get("member_rooms") or [])
            out = [candidates[handle] for handle in sorted(candidates)]
            gone = [disconnected[handle] for handle in sorted(disconnected)]
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "project": pid, "rooms": rooms, "external": out, "disconnected": gone},
            )
            return
        if len(parts) == 5:
            try:
                handle = board._normalise_author(parts[4])
            except board.BoardError as exc:
                raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
            if handle == HUMAN_AUTHOR:
                raise ApiError(HTTPStatus.BAD_REQUEST, "human is not an external agent")
            owned = board._read(
                lambda con: [
                    row["handle"]
                    for row in con.execute(
                        "SELECT handle FROM owned_agents WHERE handle = ?",
                        (handle,),
                    )
                ]
            )
            if owned:
                raise ApiError(
                    HTTPStatus.BAD_REQUEST,
                    f"{handle} is an owned agent; manage it in the owned agents panel",
                )
            if method == "PUT":
                body = self._read_json()
                raw_rooms = body.get("rooms")
                if raw_rooms is None:
                    raw_rooms = []
                if not isinstance(raw_rooms, list):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "rooms must be a list of room ids")
                picked: list = []
                for room in raw_rooms:
                    name = str(room)
                    if name not in rooms:
                        raise ApiError(
                            HTTPStatus.BAD_REQUEST, f"room {name} is not in project {pid}"
                        )
                    if name not in picked:
                        picked.append(name)
                now = board._now_iso()
                payload = json.dumps(picked)

                def save(con):
                    old_row = con.execute(
                        "SELECT rooms FROM project_agent_links WHERE project = ? AND handle = ?",
                        (pid, handle),
                    ).fetchone()
                    if old_row is None:
                        old_rooms = [
                            row["room"]
                            for row in con.execute(
                                "SELECT mb.room FROM members mb JOIN rooms r ON r.id = mb.room "
                                "WHERE mb.author = ? AND r.project = ?",
                                (handle, pid),
                            )
                        ]
                    else:
                        try:
                            previous = json.loads(old_row["rooms"] or "[]")
                        except (TypeError, ValueError):
                            previous = []
                        if not isinstance(previous, list):
                            previous = []
                        old_rooms = [str(item) for item in previous if str(item) in rooms]
                    removed_rooms = [room for room in old_rooms if room not in picked]
                    added_rooms = [room for room in picked if room not in old_rooms]
                    for room in removed_rooms:
                        con.execute(
                            "DELETE FROM room_starred_agents WHERE room = ? AND author = ?",
                            (room, handle),
                        )
                        con.execute(
                            "INSERT INTO room_removed_agents (room, author, removed_at) VALUES (?, ?, ?) "
                            "ON CONFLICT(room, author) DO UPDATE SET removed_at = excluded.removed_at",
                            (room, handle, now),
                        )
                    for room in added_rooms:
                        con.execute(
                            "DELETE FROM room_removed_agents WHERE room = ? AND author = ?",
                            (room, handle),
                        )
                    con.execute(
                        "INSERT INTO project_agent_links (project, handle, rooms, updated_at) "
                        "VALUES (?, ?, ?, ?) ON CONFLICT(project, handle) DO UPDATE SET "
                        "rooms = excluded.rooms, updated_at = excluded.updated_at",
                        (pid, handle, payload, now),
                    )

                board._write(save)
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "link": {"handle": handle, "rooms": picked, "updated_at": now}},
                )
                return
            if method == "DELETE":
                now = board._now_iso()

                def revoke(con):
                    for room in rooms:
                        present = con.execute(
                            "SELECT 1 FROM members WHERE room = ? AND author = ? LIMIT 1",
                            (room, handle),
                        ).fetchone() or con.execute(
                            "SELECT 1 FROM messages WHERE room = ? AND author = ? LIMIT 1",
                            (room, handle),
                        ).fetchone()
                        if not present:
                            continue
                        con.execute(
                            "DELETE FROM room_starred_agents WHERE room = ? AND author = ?",
                            (room, handle),
                        )
                        con.execute(
                            "INSERT INTO room_removed_agents (room, author, removed_at) VALUES (?, ?, ?) "
                            "ON CONFLICT(room, author) DO UPDATE SET removed_at = excluded.removed_at",
                            (room, handle, now),
                        )
                    con.execute(
                        "INSERT INTO project_agent_links (project, handle, rooms, updated_at) "
                        "VALUES (?, ?, '[]', ?) ON CONFLICT(project, handle) DO UPDATE SET "
                        "rooms = '[]', updated_at = excluded.updated_at",
                        (pid, handle, now),
                    )

                board._write(revoke)
                self._send_json(HTTPStatus.OK, {"ok": True, "handle": handle})
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
        raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")

    def _handle_api(self, method: str, parsed):
        path = parsed.path.rstrip("/") or "/"
        parts = [unquote(part) for part in path.split("/") if part]
        qs = parse_qs(parsed.query, keep_blank_values=True)

        if method in ("POST", "PUT", "PATCH", "DELETE"):
            self._check_origin()

        if parts == ["api", "lan"]:
            port = self.server.server_address[1]
            bound = self.server.server_address[0]
            if method == "GET":
                payload = lan_access.lan_payload(self.board.HOME, port, bound)
                self._send_json(HTTPStatus.OK, {"ok": True, **payload})
                return
            if method == "PATCH":
                body = self._read_json()
                enabled = body.get("enabled")
                rotate = body.get("rotate")
                if enabled is not None and not isinstance(enabled, bool):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "enabled must be true or false")
                if rotate is not None and not isinstance(rotate, bool):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "rotate must be true or false")
                if enabled is None and not rotate:
                    raise ApiError(HTTPStatus.BAD_REQUEST, "send enabled true/false or rotate true")
                before = lan_access.read_config(self.board.HOME)
                lan_access.update_config(self.board.HOME, enabled=enabled, rotate=bool(rotate))
                if rotate:
                    self.board.log("lan access key reset from settings")
                elif enabled is True and not before["enabled"]:
                    self.board.log("lan access enabled from settings")
                elif enabled is False and before["enabled"]:
                    self.board.log("lan access disabled from settings")
                payload = lan_access.lan_payload(self.board.HOME, port, bound)
                self._send_json(HTTPStatus.OK, {"ok": True, **payload})
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if parts == ["api", "terminal", "theme"]:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            theme = load_terminal_service().terminal_theme()
            self._send_json(HTTPStatus.OK, {"ok": True, **theme})
            return

        if parts == ["api", "brand-seen"]:
            if method == "GET":
                self._send_json(HTTPStatus.OK, {"ok": True, "seen": self.board.read_brand_seen()})
                return
            if method == "POST":
                self.board.mark_brand_seen()
                self._send_json(HTTPStatus.OK, {"ok": True, "seen": True})
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if parts == ["api", "health"]:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            port = self.server.server_address[1]
            board = self.board
            restart = restart_status()
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "name": "agent-board",
                    "version": board.VERSION,
                    "url": board_url(port=port),
                    "db": str(board.DB_PATH),
                    "meta": _json_meta(board, port),
                    "restart_needed": restart["needed"],
                    "stale_files": restart["files"],
                },
            )
            return

        if parts == ["api", "shutdown"]:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            if self._read_json().get("confirm") is not True:
                raise ApiError(HTTPStatus.BAD_REQUEST, 'send {"confirm": true} to shut down the web ui')
            self.board.log(f"web ui shutdown requested from {self.client_address[0]}")
            self._send_json(HTTPStatus.OK, {"ok": True, "stopping": True})
            self.server.stopped_by_request = True
            # shutdown() waits for serve_forever to return, so it cannot run on a handler thread.
            threading.Thread(target=self.server.shutdown, name="agent-board-webui-stop", daemon=True).start()
            return

        if parts == ["api", "restart"]:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            if self._read_json().get("confirm") is not True:
                raise ApiError(HTTPStatus.BAD_REQUEST, 'send {"confirm": true} to restart the web ui')
            script = Path(__file__).resolve().parent / "restart.sh"
            if os.name == "nt" or not script.is_file() or not shutil.which("bash"):
                raise ApiError(HTTPStatus.NOT_IMPLEMENTED, "restart needs restart.sh and bash on this machine")
            port = int(self.server.server_address[1])
            host = str(self.server.server_address[0] or board_host())
            self.board.log(f"web ui restart requested from {self.client_address[0]}")
            self._send_json(HTTPStatus.OK, {"ok": True, "restarting": True})
            threading.Thread(
                target=_launch_board_restart,
                args=(script, host, port, self.board),
                name="agent-board-webui-restart",
                daemon=True,
            ).start()
            return

        if parts == ["api", "handoff", "admin"]:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            same_host = str(self.client_address[0]) == str(self.server.server_address[0])
            if not (self._client_is_local() or same_host) or self.headers.get("Origin"):
                raise ApiError(HTTPStatus.FORBIDDEN, "handoff calls come only from a local master agent")
            service = self._owned()
            master = load_master_service()
            body = self._read_json()
            try:
                text, data = service.handoffs.admin_call(
                    self.headers.get("X-Agent-Board-Admin-Key") or "",
                    str(body.get("tool") or ""),
                    body.get("args") if body.get("args") is not None else {},
                )
            except master.MasterServiceError as exc:
                raise ApiError(getattr(exc, "status", 400), str(exc)) from None
            self._send_json(HTTPStatus.OK, {"ok": True, "text": text, "data": data})
            return

        if parts == ["api", "owned"]:
            master = load_master_service()
            service = getattr(self.server, "master", None)
            if method == "GET":
                try:
                    info = master.snapshot(
                        self.board,
                        service,
                        project=_first(qs, "project") or None,
                        include_retired=_qs_bool(qs, "include_retired"),
                    )
                except master.MasterServiceError as exc:
                    raise ApiError(getattr(exc, "status", 400), str(exc)) from None
                self._send_json(HTTPStatus.OK, {"ok": True, **info})
                return
            if method == "POST":
                service = self._owned()
                body = self._read_json()
                try:
                    agent = service.spawn(
                        body.get("project"),
                        body.get("room"),
                        body.get("provider"),
                        body.get("model"),
                        body.get("brief") or "",
                        HUMAN_AUTHOR,
                        handle=body.get("handle"),
                        role=body.get("role") or "worker",
                        wait_brief=body.get("wait") is not False,
                    )
                    view = service.agent_view(agent)
                except master.MasterServiceError as exc:
                    raise ApiError(getattr(exc, "status", 400), str(exc)) from None
                self._send_json(HTTPStatus.CREATED, {"ok": True, "agent": view})
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "owned" and parts[3] == "history":
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            service = self._owned()
            master = load_master_service()
            try:
                turns = service.history(
                    parts[2], after=_first(qs, "after") or 0, limit=_first(qs, "limit") or 500
                )
                agent = service.agent_view(service._get_agent(parts[2]))
            except master.MasterServiceError as exc:
                raise ApiError(getattr(exc, "status", 400), str(exc)) from None
            live_tools = service.live_tools(agent["handle"]) if hasattr(service, "live_tools") else []
            if hasattr(service, "live_state"):
                live = service.live_state(agent["handle"])
            else:
                live = {"thinking": "", "exec": None, "tools": live_tools, "started_at": None}
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "turns": turns, "agent": agent, "live_tools": live_tools, "live": live,
                 "uploads_dirs": uploads_dirs(self.board.HOME)},
            )
            return

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "owned":
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            handle, action = parts[2], parts[3]
            if action not in (
                "prompt", "retire", "cancel", "stop", "question", "room", "rooms",
                "restart", "resume",
            ):
                raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")
            body = self._read_json()
            service = self._owned()
            master = load_master_service()
            try:
                if action == "room":
                    result = service.set_room(handle, body.get("room"))
                    self._send_json(HTTPStatus.OK, {"ok": True, "agent": result})
                    return
                if action == "rooms":
                    result = service.set_rooms(handle, body.get("rooms"))
                    self._send_json(HTTPStatus.OK, {"ok": True, "agent": result})
                    return
                if action == "question":
                    form_id = body.get("form_id")
                    if form_id is None:
                        form_id = body.get("id")
                    result = service.answer_question(handle, form_id, body.get("answers"))
                    self._send_json(HTTPStatus.OK, {"ok": True, **result})
                    return
                if action in ("cancel", "stop"):
                    agent = service.cancel(handle)
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "cancelled": True, "agent": service.agent_view(agent)},
                    )
                    return
                if action in ("restart", "resume"):
                    agent = service.restart(handle)
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "restarted": True, "agent": agent},
                    )
                    return
                if action == "prompt":
                    text = body.get("text")
                    if text is None:
                        text = body.get("prompt")
                    if text is None:
                        text = body.get("body")
                    # LarpIDE-style git commands typed in the master chat.
                    git_action = (
                        master.parse_git_chat_command(text) if not body.get("attachments") else ""
                    )
                    if git_action:
                        git_result = service.git_command(handle, git_action)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "started": False,
                                "action": git_action,
                                "git_ok": git_result["ok"],
                                "reply": git_result["text"],
                                "agent": git_result["agent"],
                            },
                        )
                        return
                    text = self._with_attachments(text, body.get("attachments"))
                    if body.get("wait") is False:
                        agent = service.prompt_async(handle, text)
                        self._send_json(
                            HTTPStatus.ACCEPTED,
                            {"ok": True, "started": True, "agent": service.agent_view(agent)},
                        )
                        return
                    result = service.prompt(handle, text)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "reply": result.get("reply") or "",
                            "tokens": result.get("tokens"),
                            "usage": result.get("usage"),
                            "agent": service.agent_view(result["agent"]),
                        },
                    )
                    return
                agent = service.retire(handle, by=HUMAN_AUTHOR)
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "agent": service.agent_view(agent)},
                )
                return
            except master.MasterServiceError as exc:
                raise ApiError(getattr(exc, "status", 400), str(exc)) from None

        if parts == ["api", "voice"]:
            if method == "GET":
                self._send_json(HTTPStatus.OK, voice_payload(self.board))
                return
            if method in ("PATCH", "PUT"):
                body = self._read_json()
                try:
                    self.board.update_voice_config(body)
                except self.board.BoardError as exc:
                    raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
                self._send_json(HTTPStatus.OK, voice_payload(self.board))
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if parts == ["api", "voice", "status"]:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            self._send_json(HTTPStatus.OK, voice_payload(self.board))
            return

        if parts == ["api", "voice", "install"]:
            if method == "GET":
                engine = str(_first(qs, "engine") or "").strip().lower()
                if engine not in self.board.voice_engine_ids():
                    raise ApiError(
                        HTTPStatus.BAD_REQUEST,
                        f"unknown voice engine {_first(qs, 'engine')!r}; use one of {', '.join(self.board.voice_engine_ids())}",
                    )
                self._send_json(HTTPStatus.OK, {"ok": True, "engine": engine, "progress": read_voice_install(engine), "config": voice_payload(self.board)})
                return
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            engine = str(body.get("engine") or "").strip().lower()
            if engine not in self.board.voice_engine_ids():
                raise ApiError(
                    HTTPStatus.BAD_REQUEST,
                    f"unknown voice engine {body.get('engine')!r}; use one of {', '.join(self.board.voice_engine_ids())}",
                )
            progress = start_voice_install(self.board, engine)
            self._send_json(HTTPStatus.OK, {"ok": True, "engine": engine, "progress": progress, "config": voice_payload(self.board)})
            return

        if parts == ["api", "voice", "uninstall"]:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            engine = str(body.get("engine") or "").strip().lower()
            if engine not in self.board.voice_engine_ids():
                raise ApiError(
                    HTTPStatus.BAD_REQUEST,
                    f"unknown voice engine {body.get('engine')!r}; use one of {', '.join(self.board.voice_engine_ids())}",
                )
            entry = next(
                (item for item in self.board.read_voice_config()["engines"] if item["id"] == engine), None
            )
            if entry is None or entry.get("packaged") or engine == "browser":
                raise ApiError(HTTPStatus.BAD_REQUEST, f"voice engine {engine!r} has nothing to uninstall")
            progress = read_voice_install(engine) or {}
            if progress.get("active"):
                raise ApiError(
                    HTTPStatus.CONFLICT,
                    f"{engine} is still installing; wait for the install to finish before uninstalling",
                )
            if voice_health() is not None:
                try:
                    _voice_http("POST", "/unload", b"", None, timeout=10.0)
                except ApiError:
                    pass
            try:
                result = voice_setup.remove_model(engine)
            except Exception as exc:  # noqa: BLE001 - report the file error to the UI
                raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc)) from None
            switched = False
            if self.board.read_voice_config()["engine"] == engine:
                self.board.update_voice_config({"engine": "browser"})
                switched = True
            try:
                progress_path, pid_path, _log_path = voice_install_paths(engine)
                for stale in (progress_path, pid_path):
                    if stale.exists():
                        stale.unlink()
            except OSError:
                pass
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "engine": engine,
                    "uninstalled": bool(result.get("removed")),
                    "freed_bytes": int(result.get("freed_bytes") or 0),
                    "switched_to_browser": switched,
                    "config": voice_payload(self.board),
                },
            )
            return

        if parts == ["api", "voice", "warm"]:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            engine = str(body.get("engine") or self.board.read_voice_config()["engine"]).strip().lower()
            if engine not in self.board.voice_engine_ids():
                raise ApiError(
                    HTTPStatus.BAD_REQUEST,
                    f"unknown voice engine {body.get('engine')!r}; use one of {', '.join(self.board.voice_engine_ids())}",
                )
            if engine == "browser":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "engine": engine, "ms": 0, "config": voice_payload(self.board)},
                )
                return
            ensure_voice_running()
            result = _voice_http(
                "POST",
                "/warm",
                json.dumps({"engine": engine}).encode("utf-8"),
                "application/json",
                timeout=900.0,
            )
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "engine": result.get("engine", engine), "ms": result.get("ms"), "config": voice_payload(self.board)},
            )
            return

        if parts == ["api", "voice", "transcribe"]:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            engine = str(_first(qs, "engine") or self.board.read_voice_config()["engine"]).strip().lower()
            if engine not in self.board.voice_engine_ids():
                raise ApiError(
                    HTTPStatus.BAD_REQUEST,
                    f"unknown voice engine {_first(qs, 'engine')!r}; use one of {', '.join(self.board.voice_engine_ids())}",
                )
            raw = self._read_voice_body()
            ensure_voice_running()
            contentType = self.headers.get("Content-Type") or "audio/pcm"
            result = _voice_http(
                "POST",
                f"/transcribe?engine={quote(engine)}",
                raw,
                contentType,
                timeout=120.0,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if parts == ["api", "settings", "limits"]:
            master = load_master_service()
            if method == "GET":
                try:
                    info = master.limits_snapshot(self.board)
                except master.MasterServiceError as exc:
                    raise ApiError(getattr(exc, "status", 400), str(exc)) from None
                self._send_json(HTTPStatus.OK, {"ok": True, **info})
                return
            if method == "PATCH":
                body = self._read_json()
                try:
                    info = master.update_limits_in_db(self.board, body)
                except master.MasterServiceError as exc:
                    raise ApiError(getattr(exc, "status", 400), str(exc)) from None
                self._send_json(HTTPStatus.OK, {"ok": True, **info})
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if parts == ["api", "hooks"]:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            installer = load_hook_installer()
            hooks = [installer.hook_status(client) for client in installer.HOOK_CLIENTS]
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "hooks": hooks, "features": self.board.read_hook_features()},
            )
            return

        if parts == ["api", "hooks", "features"]:
            if method == "GET":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "features": self.board.read_hook_features(),
                        "defaults": self.board.HOOK_FEATURE_DEFAULTS,
                    },
                )
                return
            if method == "PATCH":
                body = self._read_json()
                patch = body.get("features", body) if isinstance(body, dict) else body
                try:
                    features = self.board.update_hook_features(patch)
                except self.board.BoardError as exc:
                    raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
                self._send_json(HTTPStatus.OK, {"ok": True, "features": features})
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if len(parts) == 4 and parts[:2] == ["api", "hooks"] and parts[3] in ("install", "uninstall"):
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            installer = load_hook_installer()
            client = parts[2].strip().lower()
            if client not in installer.HOOK_CLIENTS:
                raise ApiError(HTTPStatus.NOT_FOUND, "unknown hook client")
            action = parts[3]
            try:
                if action == "install":
                    result = installer.install_hooks(client)
                else:
                    result = installer.uninstall_hooks(client)
            except ValueError as exc:
                raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
            if not result.get("ok"):
                status = HTTPStatus.BAD_REQUEST if result.get("code") == 2 else HTTPStatus.INTERNAL_SERVER_ERROR
                fallback = f"Could not {action} {client} hooks"
                raise ApiError(status, result.get("output") or fallback)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "client": client,
                    "output": result.get("output", ""),
                    "hook": result.get("status"),
                },
            )
            return

        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "providers":
            master = load_master_service()
            if len(parts) == 4 and parts[2].strip().lower() == "claude" and parts[3] == "login":
                if method == "GET":
                    self._send_json(HTTPStatus.OK, {"ok": True, **master.claude_backend.login_status()})
                    return
                if method == "POST":
                    try:
                        status = master.claude_backend.start_login()
                    except RuntimeError as exc:
                        raise ApiError(HTTPStatus.CONFLICT, str(exc)) from None
                    self._send_json(HTTPStatus.OK, {"ok": True, **status})
                    return
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

            if len(parts) == 4 and parts[3] == "install":
                installer = {
                    "opencode": master.opencode_backend,
                    "cursor": master.cursor_backend,
                    "claude": master.claude_backend,
                }.get(parts[2].strip().lower())
                if installer is None:
                    raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")
                if method == "GET":
                    status = installer.install_status()
                    command = installer.install_command()
                    self._send_json(
                        HTTPStatus.OK, {"ok": True, **status, "command": command}
                    )
                    return
                if method == "POST":
                    try:
                        job = installer.start_install()
                    except RuntimeError as exc:
                        raise ApiError(HTTPStatus.CONFLICT, str(exc)) from None
                    command = installer.install_command()
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "job": {**job, "command": command}},
                    )
                    return
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

            if len(parts) == 4 and parts[3] == "models":
                if method != "GET":
                    raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                service = getattr(self.server, "master", None)
                try:
                    models = master.provider_models(self.board, parts[2], service)
                except master.MasterServiceError as exc:
                    raise ApiError(getattr(exc, "status", 400), str(exc)) from None
                self._send_json(HTTPStatus.OK, {"ok": True, "models": models})
                return

            if len(parts) == 4 and parts[3] == "credentials":
                if method != "PUT":
                    raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                body = self._read_json()
                try:
                    master.set_provider_credentials(parts[2], body)
                except master.MasterServiceError as exc:
                    raise ApiError(getattr(exc, "status", 400), str(exc)) from None
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if len(parts) == 5 and parts[3] == "credentials":
                if method != "DELETE":
                    raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
                try:
                    master.delete_provider_credential(parts[2], parts[4])
                except master.MasterServiceError as exc:
                    raise ApiError(getattr(exc, "status", 400), str(exc)) from None
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

        if parts == ["api", "state"]:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            self._send_json(HTTPStatus.OK, self._build_state(qs))
            return

        if parts == ["api", "notifications"]:
            if method != "GET":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            service = getattr(self.server, "master", None)
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, **notification_feed(self.board, qs, service=service)},
            )
            return

        if parts == ["api", "presence"]:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            args = {
                "author": body.get("author") or HUMAN_AUTHOR,
                "state": body.get("state"),
            }
            if body.get("session") is not None:
                args["session"] = body["session"]
            self._send_json(HTTPStatus.OK, self._tool("board_set_presence", args))
            return

        if parts == ["api", "system", "pick-folder"]:
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            raw = body.get("start", "")
            if raw is None:
                raw = ""
            if not isinstance(raw, str):
                raise ApiError(HTTPStatus.BAD_REQUEST, "start must be a string")
            raw = raw.strip()
            start = None
            if raw:
                try:
                    candidate = Path(raw).expanduser()
                    if not candidate.is_absolute():
                        candidate = HERE / candidate
                    if candidate.is_dir():
                        start = candidate.resolve()
                except OSError:
                    start = None
            picked = pick_folder(start or HERE)
            if picked is None:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "picked": False,
                        "path": None,
                        "text": "folder picker cancelled",
                        "data": {"picked": False, "path": None},
                    },
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "picked": True,
                    "path": picked,
                    "text": f"picked folder {picked}",
                    "data": {"picked": True, "path": picked},
                },
            )
            return

        if parts == ["api", "projects"]:
            if method == "GET":
                state = self._build_state({})
                self._send_json(HTTPStatus.OK, {"ok": True, "projects": state["projects"]})
                return
            if method == "POST":
                body = self._read_json()
                args = {key: body[key] for key in ("id", "name", "purpose", "root_path") if key in body}
                self._send_json(HTTPStatus.CREATED, self._tool("create_project", args))
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "projects" and parts[3] == "open-folder":
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            board = self.board
            try:
                project = board._normalise_project(parts[2])
            except board.BoardError as exc:
                raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None
            row = board._read(
                lambda con: con.execute(
                    "SELECT root_path FROM projects WHERE id = ?", (project,)
                ).fetchone()
            )
            if row is None:
                raise ApiError(HTTPStatus.NOT_FOUND, f"project {project} does not exist")
            raw = (row["root_path"] or "").strip()
            folder = Path(raw).expanduser() if raw else HERE
            if not folder.is_absolute():
                folder = HERE / folder
            try:
                folder = folder.resolve()
            except OSError as exc:
                raise ApiError(HTTPStatus.BAD_REQUEST, f"invalid project folder: {exc}") from None
            if not folder.exists():
                raise ApiError(HTTPStatus.BAD_REQUEST, f"project folder does not exist: {folder}")
            if not folder.is_dir():
                raise ApiError(HTTPStatus.BAD_REQUEST, f"project folder is not a directory: {folder}")
            opener = open_folder(folder)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "path": str(folder),
                    "opener": opener,
                    "text": f"opened {folder} in {opener}",
                    "data": {"project": project, "path": str(folder), "opener": opener},
                },
            )
            return

        if (
            len(parts) >= 4
            and parts[0] == "api"
            and parts[1] == "projects"
            and parts[3] in ("git", "terminal", "agents")
        ):
            self._handle_project_tools(method, parts, qs)
            return

        if len(parts) == 3 and parts[0] == "api" and parts[1] == "projects":
            if method == "PATCH":
                body = self._read_json()
                args = {
                    "project": parts[2],
                    "author": body.get("author") or HUMAN_AUTHOR,
                    "_webui_human": True,
                }
                for key in ("name", "purpose", "root_path", "session"):
                    if key in body and body[key] is not None:
                        args[key] = body[key]
                self._send_json(HTTPStatus.OK, self._tool("board_update_project", args))
                return
            if method == "DELETE":
                data = self._delete_project(parts[2])
                deleted = data["deleted"]
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "text": (
                            f"project {data['project']} deleted "
                            f"({deleted['rooms']} rooms, {deleted['messages']} messages removed)"
                        ),
                        "data": data,
                    },
                )
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if parts == ["api", "rooms"]:
            if method == "GET":
                self._send_json(HTTPStatus.OK, {"ok": True, "rooms": self._build_state({})["rooms"]})
                return
            if method == "POST":
                body = self._read_json()
                author = body.get("author") or HUMAN_AUTHOR
                args = {
                    "room": body.get("room"),
                    "author": author,
                    "purpose": body.get("purpose"),
                }
                for key in ("project", "session", "takeover"):
                    if body.get(key) is not None:
                        args[key] = body.get(key)
                self._send_json(HTTPStatus.CREATED, self._tool("board_join", args))
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if len(parts) == 3 and parts[0] == "api" and parts[1] == "rooms":
            if method == "PATCH":
                body = self._read_json()
                args = {
                    "room": parts[2],
                    "author": body.get("author") or HUMAN_AUTHOR,
                    "_webui_human": True,
                }
                if "purpose" in body:
                    args["purpose"] = body["purpose"]
                if body.get("session") is not None:
                    args["session"] = body["session"]
                self._send_json(HTTPStatus.OK, self._tool("board_update_room", args))
                return
            if method == "DELETE":
                data = self._delete_room(parts[2])
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "text": (
                            f"room {data['room']} deleted "
                            f"({data['deleted']['messages']} messages removed)"
                        ),
                        "data": data,
                    },
                )
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if len(parts) == 5 and parts[0] == "api" and parts[1] == "rooms" and parts[3] == "messages":
            if method not in ("PATCH", "DELETE"):
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            room, raw_seq = parts[2], parts[4]
            body = self._read_json()
            args = {"room": room, "seq": raw_seq, "author": body.get("author") or HUMAN_AUTHOR}
            for key in ("kind", "body", "session"):
                if key in body and body[key] is not None:
                    args[key] = body[key]
            if method == "PATCH":
                self._send_json(HTTPStatus.OK, self._tool("board_edit_message", args))
            else:
                self._send_json(HTTPStatus.OK, self._tool("board_delete_message", args))
            return

        if (
            len(parts) == 6
            and parts[0] == "api"
            and parts[1] == "rooms"
            and parts[3] == "messages"
            and parts[5] == "pin"
        ):
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            room, raw_seq = parts[2], parts[4]
            body = self._read_json()
            args = {"room": room, "seq": raw_seq, "author": body.get("author") or HUMAN_AUTHOR}
            for key in ("pinned", "session"):
                if key in body and body[key] is not None:
                    args[key] = body[key]
            self._send_json(HTTPStatus.OK, self._tool("board_pin_message", args))
            return

        if (
            len(parts) == 6
            and parts[0] == "api"
            and parts[1] == "rooms"
            and parts[3] == "messages"
            and parts[5] == "unmark"
        ):
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            room, raw_seq = parts[2], parts[4]
            body = self._read_json()
            author = body.get("author") or HUMAN_AUTHOR
            args = {"room": room, "seq": raw_seq, "author": author}
            if author == HUMAN_AUTHOR:
                args["_webui_human"] = True
            if body.get("session") is not None:
                args["session"] = body["session"]
            self._send_json(HTTPStatus.OK, self._tool("board_unmark_task", args))
            return

        if (
            len(parts) == 6
            and parts[0] == "api"
            and parts[1] == "rooms"
            and parts[3] == "messages"
            and parts[5] in ("claim", "release")
        ):
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            room, raw_seq = parts[2], parts[4]
            body = self._read_json()
            args = {"room": room, "seq": raw_seq, "author": body.get("author") or HUMAN_AUTHOR}
            for key in ("session", "takeover"):
                if body.get(key) is not None:
                    args[key] = body[key]
            tool = "board_claim_task" if parts[5] == "claim" else "board_release_task"
            self._send_json(HTTPStatus.OK, self._tool(tool, args))
            return

        if (
            len(parts) == 6
            and parts[0] == "api"
            and parts[1] == "rooms"
            and parts[3] == "messages"
            and parts[5] == "progress"
        ):
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            room, raw_seq = parts[2], parts[4]
            body = self._read_json()
            args = {"room": room, "seq": raw_seq, "author": body.get("author") or HUMAN_AUTHOR}
            for key in ("todos", "add", "done", "undone", "percent", "session", "takeover"):
                if body.get(key) is not None:
                    args[key] = body[key]
            self._send_json(HTTPStatus.OK, self._tool("board_task_progress", args))
            return

        if len(parts) == 5 and parts[0] == "api" and parts[1] == "rooms" and parts[3] == "agents":
            if method != "DELETE":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            data = self._remove_agent(parts[2], parts[4])
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "text": f"removed {data['author']} from {data['room']} connected agents",
                    "data": data,
                },
            )
            return

        if (
            len(parts) == 6
            and parts[0] == "api"
            and parts[1] == "rooms"
            and parts[3] == "agents"
            and parts[5] == "star"
        ):
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            data = self._star_agent(parts[2], parts[4], body.get("starred"))
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "text": f"starred {data['author']} in {data['room']}"
                    if data["starred"]
                    else f"unstarred {data['author']} in {data['room']}",
                    "data": data,
                },
            )
            return

        if (
            len(parts) == 6
            and parts[0] == "api"
            and parts[1] == "rooms"
            and parts[3] == "agents"
            and parts[5] == "retire"
        ):
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            args = {
                "room": parts[2],
                "agent": parts[4],
                "author": body.get("author") or HUMAN_AUTHOR,
            }
            if body.get("session") is not None:
                args["session"] = body["session"]
            self._send_json(HTTPStatus.OK, self._tool("board_retire_agent", args))
            return

        if len(parts) != 4 or parts[0] != "api" or parts[1] != "rooms":
            raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")

        room, action = parts[2], parts[3]

        if action == "note":
            if method == "GET":
                args = {"room": room, "author": HUMAN_AUTHOR}
                session = _first(qs, "session")
                if session:
                    args["session"] = session
                self._send_json(HTTPStatus.OK, self._tool("board_get_note", args))
                return
            if method == "POST":
                body = self._read_json()
                args = {"room": room, "author": body.get("author") or HUMAN_AUTHOR}
                if "body" in body:
                    args["body"] = body["body"]
                if body.get("session") is not None:
                    args["session"] = body["session"]
                self._send_json(HTTPStatus.OK, self._tool("board_set_note", args))
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if action == "idle":
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            args = {"room": room, "author": body.get("author") or HUMAN_AUTHOR}
            if "idle_timeout_s" in body:
                args["idle_timeout_s"] = body["idle_timeout_s"]
            if body.get("session") is not None:
                args["session"] = body["session"]
            self._send_json(HTTPStatus.OK, self._tool("board_set_idle_timeout", args))
            return

        if action == "rename":
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            body = self._read_json()
            data = self._rename_room(room, body.get("name"))
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "text": f"room {data['old']} renamed to {data['new']}",
                    "data": data,
                },
            )
            return

        if action == "clear":
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            self._read_json()
            data = self._clear_room_history(room)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "text": f"cleared {data['cleared']} messages from {data['room']}",
                    "data": data,
                },
            )
            return

        if action == "upload":
            if method != "POST":
                raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            self._handle_upload(room, qs)
            return

        if action == "messages":
            if method == "GET":
                args = {"room": room}
                for key in ("kind", "author", "to"):
                    value = _first(qs, key)
                    if value:
                        args[key] = value
                for key in ("since", "limit", "seq"):
                    value = _qs_int(qs, key)
                    if value is not None:
                        args[key] = value
                if _qs_bool(qs, "full"):
                    args["full"] = True
                self._send_json(HTTPStatus.OK, self._tool("board_read", args))
                return
            if method == "POST":
                body = self._read_json()
                args = {"room": room}
                for key in ("author", "kind", "body", "refs", "reply_to", "to", "session", "takeover"):
                    if key in body:
                        args[key] = body[key]
                posted = self._tool("board_post", args)
                # Wake owned agents now instead of waiting for the next poll.
                service = getattr(self.server, "master", None)
                if service is not None and str(args.get("kind") or "") != "status":
                    try:
                        service.wake_tick(background=True)
                    except Exception:
                        pass
                self._send_json(HTTPStatus.CREATED, posted)
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        if method != "POST":
            if method == "GET" and action in ("roster", "asks", "tasks"):
                args = {"room": room}
                if action == "asks":
                    to = _first(qs, "to")
                    if to:
                        args["to"] = to
                elif action == "tasks":
                    claimed_by = _first(qs, "claimed_by")
                    if claimed_by:
                        args["claimed_by"] = claimed_by
                    if _qs_bool(qs, "unclaimed"):
                        args["unclaimed"] = True
                self._send_json(HTTPStatus.OK, self._tool(f"board_{action}", args))
                return
            raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")

        body = self._read_json()

        if action == "join":
            args = {"room": room, "author": body.get("author"), "purpose": body.get("purpose")}
            for key in ("project", "session", "takeover"):
                if key in body:
                    args[key] = body[key]
            self._send_json(HTTPStatus.CREATED, self._tool("board_join", args))
            return

        if action == "inbox":
            args = {"room": room, "author": body.get("author")}
            for key in ("limit", "peek", "project", "session", "takeover"):
                if key in body:
                    args[key] = body[key]
            self._send_json(HTTPStatus.OK, self._tool("board_inbox", args))
            return

        if action == "claim":
            args = {"room": room, "author": body.get("author"), "paths": body.get("paths")}
            for key in ("ttl_s", "reason", "project", "session", "takeover"):
                if key in body:
                    args[key] = body[key]
            self._send_json(HTTPStatus.OK, self._tool("board_claim", args))
            return

        if action == "release":
            args = {"room": room, "author": body.get("author") or HUMAN_AUTHOR}
            for key in ("paths", "project", "holder", "session", "takeover"):
                if key in body:
                    args[key] = body[key]
            self._send_json(HTTPStatus.OK, self._tool("board_release", args))
            return

        raise ApiError(HTTPStatus.NOT_FOUND, "unknown API endpoint")

    # -- dashboard state ----------------------------------------------------

    def _build_state(self, qs: dict) -> dict:
        board = self.board
        limit = _qs_int(qs, "limit")
        if limit is None:
            limit = 300
        limit = max(1, min(limit, 1000))

        requested_raw = _first(qs, "room")
        requested = None
        if requested_raw:
            try:
                requested = board._normalise_room(requested_raw)
            except board.BoardError as exc:
                raise ApiError(HTTPStatus.BAD_REQUEST, str(exc)) from None

        now = board._now_iso()

        def read(con):
            project_rows = [
                dict(row)
                for row in con.execute(
                    "SELECT id, name, purpose, root_path, created_at FROM projects "
                    "ORDER BY created_at ASC, id ASC"
                )
            ]
            room_rows = con.execute(
                """
                SELECT r.id, r.project, r.created_at, r.purpose, r.idle_timeout_s,
                       COUNT(m.seq) AS messages,
                       COALESCE(MAX(m.seq), 0) AS last_seq,
                       MAX(m.created_at) AS last_activity,
                       (SELECT COUNT(*) FROM members mb WHERE mb.room = r.id) AS members
                FROM rooms r
                LEFT JOIN messages m ON m.room = r.id
                GROUP BY r.id
                ORDER BY COALESCE(MAX(m.seq), 0) DESC, r.id ASC
                """
            ).fetchall()
            open_counts = {
                row["room"]: row["n"]
                for row in con.execute(
                    """
                    SELECT m.room AS room, COUNT(*) AS n
                    FROM messages m
                    WHERE m.kind = 'ask' AND NOT EXISTS (
                        SELECT 1 FROM messages a
                        WHERE a.room = m.room AND a.kind = 'answer' AND a.reply_to = m.seq
                    )
                    GROUP BY m.room
                    """
                )
            }
            open_task_counts = {
                row["room"]: row["n"]
                for row in con.execute(
                    """
                    SELECT m.room AS room, COUNT(*) AS n
                    FROM messages m
                    WHERE m.kind = 'task' AND NOT EXISTS (
                        SELECT 1 FROM messages a
                        WHERE a.room = m.room AND a.kind = 'answer' AND a.reply_to = m.seq
                    )
                    GROUP BY m.room
                    """
                )
            }
            claim_counts = {
                row["project"]: row["n"]
                for row in con.execute(
                    "SELECT project, COUNT(*) AS n FROM claims WHERE expires_at > ? GROUP BY project",
                    (now,),
                )
            }
            human_cursors = {
                row["room"]: row["cursor"]
                for row in con.execute(
                    "SELECT room, cursor FROM members WHERE author = ?", (HUMAN_AUTHOR,)
                )
            }

            def human_unread(room_id: str) -> int:
                return con.execute(
                    "SELECT COUNT(*) FROM messages WHERE room = ? AND seq > ? AND author != ?",
                    (room_id, human_cursors.get(room_id, 0), HUMAN_AUTHOR),
                ).fetchone()[0]

            rooms = []
            for row in room_rows:
                item = dict(row)
                item["project"] = item.get("project")
                item["open_asks"] = open_counts.get(item["id"], 0)
                item["open_tasks"] = open_task_counts.get(item["id"], 0)
                item["claims"] = claim_counts.get(item["project"], 0)
                item["unread"] = human_unread(item["id"])
                rooms.append(item)

            projects = []
            known = set()
            for row in project_rows:
                project = dict(row)
                known.add(project["id"])
                project["rooms"] = [room for room in rooms if room["project"] == project["id"]]
                project["claim_count"] = claim_counts.get(project["id"], 0)
                project["open_asks"] = sum(room["open_asks"] for room in project["rooms"])
                project["open_tasks"] = sum(room["open_tasks"] for room in project["rooms"])
                projects.append(project)
            for room in rooms:
                if room["project"] in known:
                    continue
                known.add(room["project"])
                group = [item for item in rooms if item["project"] == room["project"]]
                projects.append(
                    {
                        "id": room["project"],
                        "name": room["project"],
                        "purpose": None,
                        "root_path": None,
                        "created_at": room["created_at"],
                        "rooms": group,
                        "claim_count": claim_counts.get(room["project"], 0),
                        "open_asks": sum(item["open_asks"] for item in group),
                        "open_tasks": sum(item["open_tasks"] for item in group),
                    }
                )

            selected = None
            if rooms:
                selected = requested if requested and any(item["id"] == requested for item in rooms) else rooms[0]["id"]

            if not selected:
                return projects, rooms, None, None, [], [], 0, {}, [], 0, 0, []

            room_row = next(item for item in rooms if item["id"] == selected)
            message_rows = [
                dict(row)
                for row in con.execute(
                    "SELECT * FROM messages WHERE room = ? ORDER BY seq DESC LIMIT ?",
                    (selected, limit),
                )
            ]
            message_rows.reverse()
            pin_rows = [
                dict(row)
                for row in con.execute(
                    "SELECT * FROM messages WHERE room = ? AND pinned_at IS NOT NULL "
                    "ORDER BY pinned_at DESC, seq DESC",
                    (selected,),
                )
            ]
            total_messages = con.execute(
                "SELECT COUNT(*) FROM messages WHERE room = ?", (selected,)
            ).fetchone()[0]
            kind_counts = {
                row["kind"]: row["n"]
                for row in con.execute(
                    "SELECT kind, COUNT(*) AS n FROM messages WHERE room = ? GROUP BY kind",
                    (selected,),
                )
            }
            claims = [
                dict(row)
                for row in con.execute(
                    "SELECT * FROM claims WHERE project = ? AND expires_at > ? ORDER BY path",
                    (room_row["project"], now),
                )
            ]
            tasks = board._open_tasks(con, selected)
            human_cursor = human_cursors.get(selected, 0)
            unread_count = human_unread(selected)
            return (
                projects,
                rooms,
                selected,
                room_row,
                message_rows,
                pin_rows,
                total_messages,
                kind_counts,
                claims,
                human_cursor,
                unread_count,
                tasks,
            )

        (
            projects,
            rooms,
            selected,
            room_row,
            message_rows,
            pin_rows,
            total_messages,
            kind_counts,
            claims,
            human_cursor,
            unread_count,
            tasks,
        ) = board._read(read) or ([], [], None, None, [], [], 0, {}, [], 0, 0, [])

        note_exists = (
            bool(
                board._read(
                    lambda con: con.execute(
                        "SELECT 1 FROM room_notes WHERE room = ?", (selected,)
                    ).fetchone()
                    is not None
                )
            )
            if selected
            else False
        )

        port = self.server.server_address[1]
        restart = restart_status()
        state = {
            "ok": True,
            "version": board.VERSION,
            "now": board._now_iso(),
            "url": board_url(port=port),
            "meta": _json_meta(board, port),
            "brand_seen": board.read_brand_seen(),
            "restart_needed": restart["needed"],
            "stale_files": restart["files"],
            "projects": projects,
            "rooms": rooms,
            "room": None,
            "stats": {"messages": 0, "agents": 0, "open_asks": 0, "open_tasks": 0, "claims": 0, "shown_messages": 0, "unread": 0, "pins": 0},
        }

        if selected and room_row is not None:
            _, roster_payload = board.board_roster({"room": selected})
            _, asks_payload = board.board_asks({"room": selected})
            roster = roster_payload["roster"]
            asks = asks_payload["asks"]
            state["room"] = {
                "id": selected,
                "project": room_row["project"],
                "purpose": room_row["purpose"],
                "idle_timeout_s": (
                    board.IDLE_TIMEOUT_DEFAULT
                    if room_row.get("idle_timeout_s") is None
                    else int(room_row["idle_timeout_s"])
                ),
                "created_at": room_row["created_at"],
                "last_activity": room_row["last_activity"],
                "last_seq": room_row["last_seq"],
                "total_messages": total_messages,
                "human_cursor": human_cursor,
                "unread": unread_count,
                "messages": [board._message_payload(row) for row in message_rows],
                "pins": [board._message_payload(row) for row in pin_rows],
                "has_note": note_exists,
                "kind_counts": kind_counts,
                "roster": roster,
                "claims": [board._claim_payload(row) for row in claims],
                "asks": asks,
                "tasks": [board._message_payload(row) for row in tasks],
            }
            state["stats"] = {
                "messages": total_messages,
                "agents": sum(1 for entry in roster if entry.get("author") != HUMAN_AUTHOR),
                "open_asks": len(asks),
                "open_tasks": len(tasks),
                "claims": len(claims),
                "shown_messages": len(message_rows),
                "unread": unread_count,
                "pins": len(pin_rows),
            }
        return state


# --------------------------------------------------------------------------- server


def _launch_board_restart(script: Path, host: str, port: int, board) -> None:
    """Start restart.sh after the HTTP response has been sent."""
    time.sleep(0.3)
    env = {
        **os.environ,
        "AGENT_BOARD_HOME": str(board.HOME),
        "AGENT_BOARD_DB": str(board.DB_PATH),
        "AGENT_BOARD_HOST": host or board_host(),
        "AGENT_BOARD_PORT": str(port),
        "AGENT_BOARD_PYTHON": sys.executable,
    }
    log_path = Path(board.HOME) / "restart.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "ab", buffering=0) as log:
            subprocess.Popen(
                ["bash", str(script), str(port)],
                cwd=str(script.parent),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as exc:
        board.log(f"web ui restart failed to start: {exc}")


class BoardHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, board):
        self.board = board
        self.stopped_by_request = False
        self.master = None
        self.terminals = None
        super().__init__(address, BoardHandler)

    def server_close(self):
        if self.terminals is not None:
            try:
                self.terminals.close_all()
            except Exception:
                pass
        super().server_close()


def make_server(board, host: str | None = None, port: int | None = None) -> BoardHTTPServer:
    return BoardHTTPServer((host or board_host(), port or board_port()), board)


def start_background(server_module=None) -> BoardHTTPServer | None:
    """Start the web UI in a daemon thread. Never raises; logs failures."""
    if web_disabled():
        return None
    try:
        board = server_module or load_server()
    except Exception:
        return None
    try:
        httpd = make_server(board)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            board.log(
                f"web ui: port {board_port()} already in use; leaving existing server up"
            )
        else:
            board.log("web ui failed to start:\n" + traceback.format_exc())
        return None
    except Exception:
        board.log("web ui failed to start:\n" + traceback.format_exc())
        return None
    def serve():
        try:
            httpd.serve_forever(poll_interval=0.5)
        finally:
            httpd.server_close()
            if httpd.stopped_by_request:
                board.log("web ui stopped from the settings page; the MCP server keeps running")

    thread = threading.Thread(target=serve, name="agent-board-webui", daemon=True)
    thread.start()
    port = httpd.server_address[1]
    board.log(f"web ui listening on {board_url(port=port)}")
    return httpd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default=None, help=f"bind address (default {DEFAULT_HOST}, env AGENT_BOARD_HOST)")
    parser.add_argument("--port", type=int, default=None, help=f"port (default {DEFAULT_PORT}, env AGENT_BOARD_PORT)")
    args = parser.parse_args(argv)

    board = load_server()
    board.init_db()
    host = args.host or board_host()
    port = args.port or board_port()
    try:
        httpd = make_server(board, host, port)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(f"agent-board: web ui is already running at {board_url(host, port)}")
            return 0
        print(f"agent-board: cannot start web ui on {host}:{port}: {exc}", file=sys.stderr)
        return 1

    bound_port = httpd.server_address[1]
    master = None
    master_module = load_master_service()
    try:
        master = master_module.MasterService(board)
        httpd.master = master
        master.handoffs.enable_admin(host, bound_port)
        master.start_wake_loop()
        board.log("master service ready for owned agents")
    except master_module.MasterServiceError as exc:
        if "already running" in str(exc):
            board.log(str(exc))
            print(f"agent-board: {exc}", file=sys.stderr)
            httpd.server_close()
            return 1
        board.log("master service failed to start:\n" + traceback.format_exc())
    except Exception:
        board.log("master service failed to start:\n" + traceback.format_exc())
    print(f"agent-board {board.VERSION}")
    print(f"web ui: {board_url(host, bound_port)}")
    lan_info = lan_access.lan_payload(board.HOME, bound_port, httpd.server_address[0])
    if lan_info["listening"]:
        if lan_info["enabled"] and lan_info["url"]:
            print("lan access: enabled (open Settings > LAN access for the ?key= link)")
        else:
            print("lan access: off (enable it in Settings > LAN access for the ?key= link)")
    print(f"db: {board.DB_PATH}")
    print("press Ctrl+C to stop")
    print()
    sys.stdout.flush()
    board.log(f"web ui foreground on {board_url(host, bound_port)} pid={os.getpid()}")
    try:
        httpd.serve_forever(poll_interval=0.5)
        if httpd.stopped_by_request:
            print("agent-board: web ui shut down from the settings page")
            board.log("web ui foreground stopped from the settings page")
    except KeyboardInterrupt:
        print("\nagent-board: web ui stopped")
    finally:
        if master is not None:
            try:
                master.close()
            except Exception:
                pass
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
