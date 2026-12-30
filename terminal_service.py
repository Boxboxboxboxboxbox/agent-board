"""terminal_service.py - real interactive PTY sessions for the control room.

Each session is a real shell (bash/zsh/whatever $SHELL is) attached to a
pseudo-terminal, started in the project's root folder. The Web UI renders it
with xterm.js and talks to it through the board server's HTTP routes:

    POST /api/projects/<project>/terminal/start
    POST /api/projects/<project>/terminal/<id>/input    {"data": "..."}
    GET  /api/projects/<project>/terminal/<id>/output?since=0&wait=20
    POST /api/projects/<project>/terminal/<id>/resize   {"cols": 80, "rows": 24}
    POST /api/projects/<project>/terminal/<id>/close

Output is kept in a capped byte buffer and returned as base64 so ANSI escape
sequences and UTF-8 text reach xterm.js unchanged. The legacy one-shot
terminal/run route stays available for scripts and tests.
"""

from __future__ import annotations

import ast
import base64
import fcntl
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import termios
import threading
import time
import secrets
from pathlib import Path

MAX_SESSIONS = 8
BUFFER_LIMIT = 2 * 1024 * 1024
OUTPUT_WAIT_DEFAULT = 20.0
OUTPUT_WAIT_MAX = 25.0
INPUT_MAX = 64 * 1024

FALLBACK_PALETTE = (
    "#000000", "#ff5555", "#50fa7b", "#f1fa8c",
    "#5ca8ff", "#ff79c6", "#8be9fd", "#ffffff",
    "#7b8493", "#ff6e6e", "#69ff94", "#ffffa5",
    "#6cb6ff", "#ff92d0", "#a4ffff", "#ffffff",
)


def _normalise_color(value) -> str | None:
    """Turn a GNOME Terminal color value (rgb()/rgba()/#rgb/#rrggbb) into #rrggbb."""
    if not isinstance(value, str):
        return None
    raw = value.strip().strip("'\"").strip()
    if not raw:
        return None
    match = re.fullmatch(
        r"rgba?\(\s*([0-9]{1,3})\s*,\s*([0-9]{1,3})\s*,\s*([0-9]{1,3})(?:\s*,\s*[0-9.]+\s*)?\)",
        raw,
        re.IGNORECASE,
    )
    if match:
        r, g, b = (max(0, min(255, int(part))) for part in match.groups())
        return f"#{r:02x}{g:02x}{b:02x}"
    hex_value = raw.lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{3}", hex_value):
        return "#" + "".join(ch * 2 for ch in hex_value).lower()
    if re.fullmatch(r"[0-9a-fA-F]{6}", hex_value):
        return "#" + hex_value.lower()
    return None


def _gsettings_get(schema: str, key: str):
    exe = shutil.which("gsettings")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "get", schema, key],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    raw = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw:
        return None
    if raw == "true":
        return True
    if raw == "false":
        return False
    try:
        return ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        return raw.strip("'\"")


def gnome_terminal_theme() -> dict | None:
    """Read the default GNOME Terminal profile colors from gsettings, if present."""
    if not shutil.which("gsettings"):
        return None
    profiles = _gsettings_get("org.gnome.Terminal.ProfilesList", "list")
    if not isinstance(profiles, (list, tuple)):
        return None
    profiles = [str(item).strip() for item in profiles if str(item).strip()]
    if not profiles:
        return None
    default = _gsettings_get("org.gnome.Terminal.ProfilesList", "default")
    default_id = default.strip() if isinstance(default, str) else ""
    profile_id = default_id if default_id in profiles else profiles[0]
    schema = f"org.gnome.Terminal.Legacy.Profile:/org/gnome/terminal/legacy/profiles:/:{profile_id}/"
    foreground = _normalise_color(_gsettings_get(schema, "foreground-color"))
    background = _normalise_color(_gsettings_get(schema, "background-color"))
    palette_raw = _gsettings_get(schema, "palette")
    if not foreground or not background or not isinstance(palette_raw, (list, tuple)):
        return None
    palette = []
    for index in range(16):
        color = _normalise_color(palette_raw[index]) if index < len(palette_raw) else None
        palette.append(color or FALLBACK_PALETTE[index])
    cursor = _normalise_color(_gsettings_get(schema, "cursor-foreground-color")) or foreground
    cursor_accent = _normalise_color(_gsettings_get(schema, "cursor-background-color")) or background
    visible_name = _gsettings_get(schema, "visible-name")
    use_theme = _gsettings_get(schema, "use-theme-colors")
    return {
        "source": "gnome-terminal",
        "profile": visible_name if isinstance(visible_name, str) else profile_id,
        "profileId": profile_id,
        "foreground": foreground,
        "background": background,
        "cursor": cursor,
        "cursorAccent": cursor_accent,
        "palette": palette,
        "useThemeColors": bool(use_theme) if isinstance(use_theme, bool) else False,
    }


def terminal_theme() -> dict:
    """GNOME Terminal's default profile colors when available, else a bright fallback."""
    theme = None
    override = (os.environ.get("AGENT_BOARD_TERMINAL_THEME") or "").strip().lower()
    if override != "fallback":
        try:
            theme = gnome_terminal_theme()
        except Exception:
            theme = None
    if theme:
        return theme
    return {
        "source": "fallback",
        "profile": "",
        "profileId": "",
        "foreground": "#ffffff",
        "background": "#000000",
        "cursor": "#ffffff",
        "cursorAccent": "#000000",
        "palette": list(FALLBACK_PALETTE),
        "useThemeColors": False,
    }


class TerminalError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _clamp_int(value, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _shell_command() -> tuple[str, list[str]]:
    raw = (os.environ.get("SHELL") or "").strip()
    candidates = [raw] if raw else []
    candidates += ["/bin/bash", "/bin/zsh", "/bin/sh"]
    shell = next((path for path in candidates if path and os.path.isfile(path) and os.access(path, os.X_OK)), "/bin/sh")
    name = os.path.basename(shell)
    args = [shell]
    if name not in ("sh", "dash"):
        args.append("-l")
    return shell, args


# The board process is often started from an agent or IDE shell that sets
# NO_COLOR, FORCE_COLOR=0 and TERM=dumb. A PTY session is a real color terminal,
# so those inherited flags must not leak into the Control room shell.
_COLOR_OFF_VARS = (
    "NO_COLOR",
    "FORCE_COLOR",
    "CLICOLOR",
    "CLICOLOR_FORCE",
    "NODE_DISABLE_COLORS",
)


def _shell_env() -> dict[str, str]:
    """Environment for the interactive shell: color on, independent of the board's own env."""
    env = os.environ.copy()
    for key in _COLOR_OFF_VARS:
        env.pop(key, None)
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    env["CLICOLOR"] = "1"
    env.setdefault("LANG", "C.UTF-8")
    return env


class TerminalSession:
    def __init__(self, cwd: Path, project: str, cols: int = 80, rows: int = 24):
        self.id = "term-" + secrets.token_hex(6)
        self.cwd = str(Path(cwd))
        self.project = project
        self.cols = _clamp_int(cols, 80, 20, 500)
        self.rows = _clamp_int(rows, 24, 5, 200)
        self.shell, shell_args = _shell_command()
        self.started_at = time.time()
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.buffer = bytearray()
        self.base_offset = 0
        self.total = 0
        self.running = True
        self.exit_code: int | None = None
        self._closing = False
        self.pid = 0
        self.fd: int | None = None

        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.chdir(self.cwd)
                env = _shell_env()
                try:
                    fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", self.rows, self.cols, 0, 0))
                except OSError:
                    pass
                os.execvpe(self.shell, shell_args, env)
            except BaseException:
                os._exit(127)
        self.pid = pid
        self.fd = fd
        self._reader = threading.Thread(target=self._read_loop, name=f"terminal-{self.id}", daemon=True)
        self._reader.start()

    def _append(self, chunk: bytes) -> None:
        with self.cond:
            self.buffer.extend(chunk)
            self.total += len(chunk)
            overflow = len(self.buffer) - BUFFER_LIMIT
            if overflow > 0:
                del self.buffer[:overflow]
                self.base_offset += overflow
            self.cond.notify_all()

    def _reap(self, pid: int) -> int | None:
        deadline = time.monotonic() + 1.0
        while True:
            try:
                got, status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                return None
            if got == pid:
                if os.WIFEXITED(status):
                    return os.WEXITSTATUS(status)
                if os.WIFSIGNALED(status):
                    return 128 + os.WTERMSIG(status)
                return 1
            if time.monotonic() >= deadline:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    _, status = os.waitpid(pid, 0)
                    if os.WIFEXITED(status):
                        return os.WEXITSTATUS(status)
                    if os.WIFSIGNALED(status):
                        return 128 + os.WTERMSIG(status)
                    return 1
                except ChildProcessError:
                    return None
            time.sleep(0.03)

    def _finish(self) -> None:
        fd = None
        with self.cond:
            if not self.running and self.fd is None:
                return
            self.running = False
            fd = self.fd
            self.fd = None
            self.cond.notify_all()
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        code = self._reap(self.pid) if self.pid else None
        with self.cond:
            self.exit_code = code
            self.cond.notify_all()

    def _read_loop(self) -> None:
        try:
            while True:
                if self._closing:
                    break
                fd = self.fd
                if fd is None:
                    break
                try:
                    ready, _, _ = select.select([fd], [], [], 0.25)
                except (OSError, ValueError):
                    break
                if not ready:
                    continue
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                self._append(chunk)
        finally:
            self._finish()

    def _snapshot_locked(self, since: int) -> dict:
        reset = since < self.base_offset
        start = max(since, self.base_offset)
        if start < self.total:
            chunk = bytes(self.buffer[start - self.base_offset :])
        else:
            chunk = b""
        return {
            "id": self.id,
            "data": base64.b64encode(chunk).decode("ascii"),
            "since": self.total,
            "running": self.running,
            "exit_code": self.exit_code,
            "reset": reset,
            "cols": self.cols,
            "rows": self.rows,
        }

    def read_output(self, since=0, wait=OUTPUT_WAIT_DEFAULT) -> dict:
        try:
            offset = max(0, int(since))
        except (TypeError, ValueError):
            offset = 0
        try:
            wait_s = max(0.0, min(float(wait if wait is not None else OUTPUT_WAIT_DEFAULT), OUTPUT_WAIT_MAX))
        except (TypeError, ValueError):
            wait_s = OUTPUT_WAIT_DEFAULT
        deadline = time.monotonic() + wait_s
        with self.cond:
            while True:
                if self.total > offset or not self.running:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.cond.wait(min(remaining, 0.5))
            return self._snapshot_locked(offset)

    def write(self, data) -> None:
        if not isinstance(data, str):
            raise TerminalError("input data must be a string")
        raw = data.encode("utf-8")
        if not raw:
            return
        if len(raw) > INPUT_MAX:
            raise TerminalError("input chunk is too large", 413)
        with self.cond:
            if not self.running or self.fd is None:
                raise TerminalError("terminal session has exited", 409)
            fd = self.fd
            try:
                os.write(fd, raw)
            except OSError as exc:
                raise TerminalError(f"could not write to terminal: {exc}", 409) from None

    def resize(self, cols, rows) -> dict:
        new_cols = _clamp_int(cols, self.cols, 20, 500)
        new_rows = _clamp_int(rows, self.rows, 5, 200)
        with self.cond:
            if not self.running or self.fd is None:
                raise TerminalError("terminal session has exited", 409)
            self.cols = new_cols
            self.rows = new_rows
            try:
                fcntl.ioctl(
                    self.fd,
                    termios.TIOCSWINSZ,
                    struct.pack("HHHH", new_rows, new_cols, 0, 0),
                )
            except OSError as exc:
                raise TerminalError(f"could not resize terminal: {exc}", 409) from None
            self.cond.notify_all()
            return {"cols": new_cols, "rows": new_rows}

    def close(self) -> None:
        with self.cond:
            if not self.running and self.fd is None:
                return
            self._closing = True
            fd = self.fd
            self.fd = None
            pid = self.pid
            self.cond.notify_all()
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if pid:
            try:
                os.killpg(pid, signal.SIGHUP)
            except OSError:
                pass
            try:
                os.killpg(pid, signal.SIGTERM)
            except OSError:
                pass
        self._reader.join(timeout=0.8)
        with self.cond:
            if self.running:
                self.running = False
                self.cond.notify_all()

    def view(self) -> dict:
        with self.cond:
            return {
                "id": self.id,
                "project": self.project,
                "cwd": self.cwd,
                "shell": self.shell,
                "cols": self.cols,
                "rows": self.rows,
                "running": self.running,
                "exit_code": self.exit_code,
                "started_at": self.started_at,
            }


class TerminalManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._sessions: dict[str, TerminalSession] = {}

    def start(self, cwd: Path, project: str = "", cols=80, rows=24) -> TerminalSession:
        with self._lock:
            for sid, stale in list(self._sessions.items()):
                if not stale.running:
                    self._sessions.pop(sid, None)
            if len(self._sessions) >= MAX_SESSIONS:
                raise TerminalError(
                    f"too many terminal sessions are open ({MAX_SESSIONS}); close one first",
                    429,
                )
        try:
            session = TerminalSession(Path(cwd), project, cols=cols, rows=rows)
        except OSError as exc:
            raise TerminalError(f"could not start shell: {exc}", 500) from None
        with self._lock:
            self._sessions[session.id] = session
        return session

    def get(self, session_id: str, project: str | None = None) -> TerminalSession:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                raise TerminalError("terminal session not found (it may have been closed)", 404)
            if project and session.project and session.project != project:
                raise TerminalError("terminal session not found (it may have been closed)", 404)
            return session

    def close(self, session_id: str, project: str | None = None) -> dict:
        session = self.get(session_id, project)
        session.close()
        with self._lock:
            self._sessions.pop(session_id, None)
        return session.view()

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            try:
                session.close()
            except Exception:
                pass
