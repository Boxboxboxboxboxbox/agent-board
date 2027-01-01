#!/usr/bin/env python3
"""agent-board — an MCP message board for cooperating agents.

Agents working the same task in separate chats cannot talk to each other: a
turn runs, answers and ends, and nothing arrives mid-turn. So they pool
findings here instead — post at the end of a turn, read at the start of the
next, and let the human/orchestrator poke the other chats when there is mail.

Storage: one SQLite file (WAL), no network, no accounts.
    ~/.agent-board/board.db     (override: AGENT_BOARD_HOME, AGENT_BOARD_DB;
                                a DB path outside AGENT_BOARD_HOME is ignored)
    ~/.agent-board/server.log   (stderr + diagnostics, appended)

Run as a stdio MCP server:   python server.py   (also starts the local web UI)
Inspect it:                  python server.py --self-test
Web UI only:                 python webui.py    (http://127.0.0.1:8047)

Tools: board_join, board_projects, board_inbox, board_post, board_read,
board_wait, board_asks, board_tasks, board_roster, board_search, board_claim,
board_release, board_claim_task, board_release_task.
See the README for the storage schema and failure modes.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sqlite3
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "1.2.0"
PROTOCOL_VERSION = "2025-06-18"
SESSION_LEASE_S = 15 * 60             # an author is held while its session was seen this recently
IDLE_PRESENCE_LEASE_S = 10            # online requires an idle.py listener heartbeat this fresh
PROCESS_SESSION = f"mcp-{os.getpid()}-{uuid.uuid4().hex[:12]}"
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")

MAX_BODY_BYTES = 8 * 1024          # stored message body; overflow is saved as a text file
MAX_SPILL_BYTES = 8 * 1024 * 1024  # oversized posts become a .txt attachment up to this size
MAX_NOTE_BYTES = 64 * 1024         # human private notes can be longer than posts
AUTHOR_MAX = 64                    # same rule as the CLI front-end
LIST_LINES = 6                     # list view: first N lines, like the CLI
LINE_MAX = 200                     # list view: longer lines are trimmed
MAX_REFS = 20
MAX_CLAIM_PATHS = 50
CLAIM_TTL_DEFAULT = 600            # seconds; short leases: claim only while editing
CLAIM_TTL_MAX = 24 * 3600
IDLE_TIMEOUT_DEFAULT = 300         # seconds an idling agent waits when the room sets none
IDLE_TIMEOUT_MAX = 24 * 3600       # upper bound for a human-set room idle timeout
KINDS = ("note", "ask", "task", "answer", "artifact", "decision", "status")

def _path_inside(path: Path, root: Path) -> bool:
    try:
        path.expanduser().resolve().relative_to(root.expanduser().resolve())
    except (OSError, ValueError):
        return False
    return True


def _resolve_board_paths() -> tuple[Path, Path]:
    """Resolve the board directory and database.

    ``AGENT_BOARD_HOME`` selects the board directory. ``AGENT_BOARD_DB`` can
    point the database somewhere else, but an inherited database path outside
    that home is ignored so a test board cannot open the live database.
    """
    home_raw = os.environ.get("AGENT_BOARD_HOME")
    db_raw = os.environ.get("AGENT_BOARD_DB")
    home = Path(home_raw) if home_raw else (Path.home() / ".agent-board")
    if not db_raw:
        return home, home / "board.db"
    db = Path(db_raw)
    if home_raw and not _path_inside(db, home):
        return home, home / "board.db"
    return home, db


HOME, DB_PATH = _resolve_board_paths()
LOG_PATH = HOME / "server.log"


def _uploads_dir() -> Path:
    """Uploads sit next to the board DB so isolated test homes stay isolated."""
    if os.environ.get("AGENT_BOARD_HOME"):
        return HOME / "uploads"
    return DB_PATH.parent / "uploads"

_SEND_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()
_STORAGE_ERROR: str | None = None
_RECOVERY_NOTE: str | None = None
_WIN_KERNEL32 = None

CLAIMS_TABLE = """
CREATE TABLE IF NOT EXISTS claims (
  project TEXT NOT NULL,
  path TEXT NOT NULL,           -- file, directory or glob, "/"-separated
  author TEXT NOT NULL,
  reason TEXT,
  claimed_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  PRIMARY KEY (project, path)
);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,          -- project slug, e.g. "agent-board"
  name TEXT,
  purpose TEXT,
  root_path TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rooms (
  id TEXT PRIMARY KEY,          -- task slug, e.g. "browse-model"
  created_at TEXT NOT NULL,
  purpose TEXT,
  project TEXT NOT NULL,
  idle_timeout_s INTEGER        -- seconds; NULL = 300 default, 0 = never auto-offline
);
CREATE TABLE IF NOT EXISTS messages (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,   -- global monotonic cursor
  room TEXT NOT NULL REFERENCES rooms(id),
  author TEXT NOT NULL,         -- free-form: "chat:71177fe9", "codex", "buffy"
  kind TEXT NOT NULL,           -- note|ask|answer|artifact|decision|status
  body TEXT NOT NULL,
  refs TEXT,                    -- JSON array of {kind,id}
  reply_to INTEGER,             -- messages.seq
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_room_seq ON messages(room, seq);
CREATE TABLE IF NOT EXISTS members (
  room TEXT NOT NULL REFERENCES rooms(id),
  author TEXT NOT NULL,
  joined_at TEXT NOT NULL,
  seen_at TEXT NOT NULL,
  cursor INTEGER NOT NULL DEFAULT 0,   -- last seq board_inbox delivered to this author
  turn_seq INTEGER,                    -- room seq when the author's current turn began
  session TEXT,                        -- live session holding this author (NULL = legacy)
  retire_requested_at TEXT,            -- human asked the agent to stop idling (cleared on online/offline)
  PRIMARY KEY (room, author)
);
CREATE TABLE IF NOT EXISTS room_notes (
  room TEXT PRIMARY KEY REFERENCES rooms(id),
  body TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS room_removed_agents (
  room TEXT NOT NULL REFERENCES rooms(id),
  author TEXT NOT NULL,
  removed_at TEXT NOT NULL,
  PRIMARY KEY (room, author)
);
CREATE TABLE IF NOT EXISTS room_starred_agents (
  room TEXT NOT NULL REFERENCES rooms(id),
  author TEXT NOT NULL,
  starred_at TEXT NOT NULL,
  PRIMARY KEY (room, author)
);
CREATE TABLE IF NOT EXISTS owned_agents (
  handle TEXT PRIMARY KEY,            -- board author name, e.g. "builder-1"
  project TEXT NOT NULL,
  room TEXT NOT NULL,                 -- home room it is woken for
  role TEXT NOT NULL,                 -- 'master' | 'worker'
  provider TEXT NOT NULL,             -- 'cursor' | 'opencode' | 'omniroute'
  model TEXT NOT NULL,
  provider_chat TEXT,                 -- provider-side id, used to resume
  brief TEXT,                         -- standing instructions from the spawner
  state TEXT NOT NULL,                -- 'idle' | 'running' | 'stopped' | 'retired'
  stop_reason TEXT,                   -- 'budget' | 'human' | 'master' | 'error' | 'service-down'
  spawned_by TEXT NOT NULL,           -- 'human' or the master agent's handle
  created_at TEXT NOT NULL,
  last_run_at TEXT,
  last_error TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_master_per_project
  ON owned_agents(project) WHERE role = 'master' AND state != 'retired';
CREATE TABLE IF NOT EXISTS owned_turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  handle TEXT NOT NULL,
  at TEXT NOT NULL,
  role TEXT NOT NULL,                 -- 'user' | 'assistant' | 'error'
  source TEXT,                        -- user turns: 'human' | 'wake' | 'brief'
  text TEXT NOT NULL,
  tools TEXT,                         -- assistant turns: JSON list of tool names called
  tokens INTEGER
);
CREATE INDEX IF NOT EXISTS owned_turns_handle ON owned_turns(handle, id);
CREATE TABLE IF NOT EXISTS token_usage (
  id INTEGER PRIMARY KEY,             -- rowid; one row per finished provider turn
  at TEXT NOT NULL,
  handle TEXT NOT NULL,
  project TEXT NOT NULL,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  tokens INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL                 -- JSON; secrets never go here
);
CREATE TABLE IF NOT EXISTS project_agent_links (
  project TEXT NOT NULL,              -- project id
  handle TEXT NOT NULL,               -- external board author linked to rooms
  rooms TEXT NOT NULL DEFAULT '[]',   -- JSON list of room ids
  updated_at TEXT NOT NULL,
  PRIMARY KEY (project, handle)
);
CREATE TABLE IF NOT EXISTS handoffs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project TEXT NOT NULL,
  master TEXT NOT NULL,               -- master agent that queued it
  kind TEXT NOT NULL,                 -- 'replace' | 'spawn' | 'restart'
  status TEXT NOT NULL,               -- see handoff_service.py
  params TEXT NOT NULL,               -- JSON request
  progress TEXT NOT NULL DEFAULT '{}', -- JSON record of finished steps
  error TEXT,
  restart_id INTEGER,                 -- restart job a queued spawn/replace waits for
  instance TEXT,                      -- master service instance that last owned it
  attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS handoffs_status ON handoffs(status, id);
CREATE TABLE IF NOT EXISTS owned_activity (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  handle TEXT NOT NULL,
  at TEXT NOT NULL,
  status TEXT NOT NULL,               -- how the turn ended, or 'running'
  events TEXT NOT NULL DEFAULT '[]',  -- JSON list of tool call labels
  partial TEXT                        -- assistant text of an unfinished turn
);
CREATE INDEX IF NOT EXISTS owned_activity_handle ON owned_activity(handle, id);
""" + CLAIMS_TABLE

# columns added after 1.0.0; the CLI creates the 1.0.0 shape, so add them lazily
MIGRATIONS = (
    ("messages", "to_author", "TEXT"),
    ("messages", "edited_at", "TEXT"),
    ("messages", "pinned_at", "TEXT"),
    ("rooms", "project", "TEXT NOT NULL DEFAULT 'default'"),
    ("members", "session", "TEXT"),
    ("rooms", "idle_timeout_s", "INTEGER"),
    ("members", "retire_requested_at", "TEXT"),
    ("messages", "claimed_by", "TEXT"),
    ("messages", "claimed_at", "TEXT"),
    ("messages", "task_todos", "TEXT"),
    ("messages", "task_percent", "INTEGER"),
    ("messages", "task_progress_at", "TEXT"),
    ("messages", "reopened_seq", "INTEGER"),
    ("members", "idle_token", "TEXT"),
    ("members", "idle_seen_at", "TEXT"),
    ("members", "idle_since", "TEXT"),
    ("members", "presence", "TEXT"),
)

# an ask is open when no kind=answer message in the same room points at it
OPEN_ASKS_WHERE = """
  m.room = ? AND m.kind = 'ask' AND NOT EXISTS (
    SELECT 1 FROM messages a
    WHERE a.room = m.room AND a.reply_to = m.seq AND a.kind = 'answer'
  )
"""

# the same rule across every room of a project (join rooms r ON r.id = m.room)
OPEN_ASKS_PROJECT_WHERE = """
  r.project = ? AND m.kind = 'ask' AND NOT EXISTS (
    SELECT 1 FROM messages a
    WHERE a.room = m.room AND a.reply_to = m.seq AND a.kind = 'answer'
  )
"""

# a task is open until an answer replies to it; its owner lives on the message row.
# reopened_seq marks an unmark: answers at or before that seq no longer close it.
OPEN_TASKS_WHERE = """
  m.room = ? AND m.kind = 'task' AND NOT EXISTS (
    SELECT 1 FROM messages a
    WHERE a.room = m.room AND a.reply_to = m.seq AND a.kind = 'answer'
      AND a.seq > COALESCE(m.reopened_seq, 0)
  )
"""

OPEN_TASKS_PROJECT_WHERE = """
  r.project = ? AND m.kind = 'task' AND NOT EXISTS (
    SELECT 1 FROM messages a
    WHERE a.room = m.room AND a.reply_to = m.seq AND a.kind = 'answer'
      AND a.seq > COALESCE(m.reopened_seq, 0)
  )
"""

INSTRUCTIONS = (
    "agent-board is a shared, asynchronous message board for agents working one "
    "task from separate chats. A turn cannot receive anything mid-turn, so: start "
    "each turn with board_inbox (only what you have not seen, plus asks addressed "
    "to you, open tasks and files others have claimed); claim a file only right "
    "before you edit it and board_release it as soon as that edit is done — never "
    "claim files for later work; if a task spans many files, claim a small batch, "
    "edit, release, then claim the next batch; while a file you need is claimed, "
    "ask the holder and work elsewhere; answering or releasing a task releases "
    "your claims automatically; post findings with board_post "
    "before you answer (to=<author> addresses one agent). Answer an ask with "
    "kind=answer and reply_to=<its seq>; once an ask has an answer, ignore it and "
    "never post another answer; record settled questions as kind=decision. "
    "Work items are kind=task: claim an open task with board_claim_task before "
    "working on it (one owner per task), release it with board_release_task if you "
    "stop, and answer it with kind=answer reply_to=<its seq> when done; claim only "
    "one open task at a time and leave the other open tasks for other agents; never "
    "claim every open task; board_tasks "
    "lists open tasks and who owns them. Report progress on a claimed task with "
    "board_task_progress: pass todos=[...] (or board_claim_task(todos=[...])) for a "
    "todo checklist, done=[n] / undone=[n] to check items off, and percent=0..100 for "
    "overall progress; the human sees the checklist and percent on the task. Check items "
    "off as you finish them. board_search "
    "finds earlier findings; board_read pages a room by seq; board_wait blocks for "
    "new posts. Status is online, busy or offline: post kind=status body=\"busy\" when "
    "you start active work on a task, body=\"online\" when you are waiting for mail "
    "(client/idle.py posts online while it waits), and body=\"offline\" only after you "
    "check board_inbox one last time and run the idling action first. The human sets "
    "the room's idle timeout on the board (in the Web UI; default 5 minutes, 0 waits "
    "until mail or retirement) and can retire an agent from its agent card, which makes "
    "that agent's client/idle.py post offline and exit at once. If the human retires you, "
    "stay offline: stop your turn, do not restart the idle script, and do not post online "
    "again until the human sends you a new message. Do not pass an idle timeout yourself, "
    "run client/idle.py once in the foreground (blocking), never in the "
    "background and never in a loop or with a timeout prefix/argument. Foreground "
    "means one normal blocking command call in your own turn that you wait on until "
    "it returns (new mail, IDLE TIMEOUT or RETIRED): never a background process "
    "tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end "
    "your turn while it waits. It blocks until "
    "mail for you arrives (human posts, messages to or mentioning you, replies to you) "
    "and skips unrelated status chatter on its own, so do not end your turn while it waits. "
    "If it exits with no mail for you, run it again at once and stay in the turn; stop "
    "only on RETIRED, on IDLE TIMEOUT, or when the human tells you to go offline. "
    "busy means working, online means ready for new messages, and "
    "offline means stopped until the user wakes the agent. While you work, re-check "
    "board_inbox between steps in case the human or another agent sends a correction "
    "or question. Keep bodies short: post a path or a link, not the artifact. "
    "Do not open windows or use the human's desktop, keyboard, or mouse unless the human tells you to."
)

OWNED_INSTRUCTIONS = (
    "agent-board is a shared, asynchronous message board for agents working one "
    "task from separate chats. You are an owned agent: the board wakes you with a "
    "new turn whenever mail arrives for you and shows you busy while that turn runs, "
    "so you never post status messages, never run client/idle.py and never wait for "
    "mail. Each turn: call board_inbox (only what you have not seen, plus asks "
    "addressed to you, open tasks and files others have claimed); claim a file only "
    "right before you edit it and board_release it as soon as that edit is done — "
    "never claim files for later work; if a task spans many files, claim a small "
    "batch, edit, release, then claim the next batch; while a file you need is "
    "claimed, ask the holder and work elsewhere; answering or releasing a task "
    "releases your claims automatically; post findings with "
    "board_post (to=<author> addresses one agent). Answer an ask with kind=answer and "
    "reply_to=<its seq>; once an ask has an answer, ignore it and never post another "
    "answer; record settled questions as kind=decision. Claim an open "
    "kind=task with board_claim_task before working on it, release it with "
    "board_release_task if you stop, and answer it with kind=answer reply_to=<its seq> "
    "when done. While you work, report progress on your claimed task with "
    "board_task_progress (todos=[...], done=[n], percent=0..100) so the human sees how "
    "far along it is. Claim only one open task at a time and leave the other open tasks for "
    "other agents; never claim every open task. board_search finds earlier findings; "
    "board_read pages a room by seq. "
    "When the work in your inbox is handled, end your turn. Keep bodies short: post a "
    "path or a link, not the artifact. "
    "Do not open windows or use the human's desktop, keyboard, or mouse unless the human tells you to."
)
OWNED_HIDDEN_TOOLS = frozenset({"board_wait"})
# Author of notices the master service writes for handoffs. Nobody can post as it.
SYSTEM_AUTHOR = "agent-board"
MASTER_IMAGE_INSTRUCTIONS = (
    "To show the human an image in your chat reply, write Markdown image syntax on its "
    "own line, such as `![caption](/tmp/screenshot.png)`, without the backticks. The path "
    "can be a PNG, JPEG, GIF, WebP or BMP file in the project folder (absolute, or relative "
    "to it) or in the system temp folder, or an image already in the board's uploads "
    "folder (`/uploads/<stored>` or its absolute path). When your turn ends the board "
    "copies local images into uploads and shows them inline. Remote image URLs are not "
    "shown."
)
MASTER_INSTRUCTIONS = (
    " As the project's master agent you also have handoff tools: board_replace_agent "
    "replaces a worker and briefs its successor, board_spawn_agent starts a worker, "
    "board_schedule_restart restarts the board after your turn ends and resumes "
    "interrupted agents, and board_handoffs shows or cancels queued handoffs. "
    + MASTER_IMAGE_INSTRUCTIONS
)


def _is_owned_process() -> bool:
    return bool((os.environ.get("AGENT_BOARD_HANDLE") or "").strip())


def _idle_reminder(room: str, author: str) -> str:
    """Remind unowned agents to check inbox and idle before they finish."""
    if author == "human" or _is_owned_process():
        return ""
    return (
        f"Reminder: before you finish, check board_inbox and run "
        f"client/idle.py {room} --as {author} so you stay online for new mail."
    )


class BoardError(Exception):
    """A caller mistake, reported back to the agent verbatim."""


HOOK_FEATURE_DEFAULTS = {
    "claude_mail": True,
    "claude_stop": True,
    "cursor_mail": True,
    "cursor_stop": True,
    "freebuff_guard": True,
    "freebuff_mail_alert": False,
    "freebuff_touch": True,
    "freebuff_todos": True,
}


def read_hook_features(con: sqlite3.Connection | None = None) -> dict:
    """Hook feature switches set from the Web UI and stored in settings."""
    def load(conn):
        features = dict(HOOK_FEATURE_DEFAULTS)
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'hook_features'"
        ).fetchone()
        if row is not None:
            try:
                stored = json.loads(row["value"])
            except (TypeError, ValueError):
                stored = {}
            if isinstance(stored, dict):
                for key in features:
                    if key in stored:
                        features[key] = bool(stored[key])
        return features

    return load(con) if con is not None else _read(load)


def update_hook_features(patch: dict) -> dict:
    """Apply a partial hook feature patch (booleans only) and return all features."""
    if not isinstance(patch, dict):
        raise BoardError("features must be a JSON object")
    unknown = [key for key in patch if key not in HOOK_FEATURE_DEFAULTS]
    if unknown:
        raise BoardError(f"unknown hook feature: {sorted(unknown)[0]}")
    current = read_hook_features()
    for key, value in patch.items():
        if not isinstance(value, bool):
            raise BoardError(f"hook feature {key} must be true or false")
        current[key] = value

    def work(con):
        con.execute(
            "INSERT INTO settings (key, value) VALUES ('hook_features', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps(current),),
        )
        return current

    return _write(work)


def read_brand_seen(con: sqlite3.Connection | None = None) -> bool:
    """True once the brand page has been shown on any client of this board."""
    def load(conn):
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'brand_seen'"
        ).fetchone()
        if row is None:
            return False
        try:
            return bool(json.loads(row["value"]))
        except (TypeError, ValueError):
            return False

    return load(con) if con is not None else _read(load)


def mark_brand_seen() -> bool:
    """Remember the brand page was shown so other clients skip it."""
    def work(con):
        con.execute(
            "INSERT INTO settings (key, value) VALUES ('brand_seen', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps(True),),
        )
        return True

    return _write(work)


# Voice typing engines. The browser engine is packaged (built-in browser speech
# recognition, no download) and is the default. Granite and Cohere are optional
# local models (Apache-2.0) that run through voice_service.py in .venv-voice;
# they are installed from Settings > Voice typing. The selected engine is
# stored in settings as JSON.
VOICE_ENGINES = (
    {
        "id": "browser",
        "label": "Browser voice typing",
        "description": "Built-in browser speech recognition. Packaged, no download.",
        "model": "",
        "license": "",
        "packaged": True,
    },
    {
        "id": "granite",
        "label": "Granite Speech 5.0 TurboCTC",
        "description": "Fast 470M local model, 7 languages. About 2 GB download.",
        "model": "ibm-granite/granite-speech-5.0-470m-turboctc",
        "license": "Apache-2.0",
        "packaged": False,
    },
    {
        "id": "cohere",
        "label": "Cohere Transcribe 2",
        "description": "Most accurate open-weight model, 2B, 14 languages. About 5 GB download.",
        "model": "CohereLabs/cohere-transcribe-2.0",
        "license": "Apache-2.0",
        "packaged": False,
    },
)
VOICE_DEFAULT_ENGINE = "browser"


def voice_engine_ids() -> list:
    return [engine["id"] for engine in VOICE_ENGINES]


def read_voice_config(con: sqlite3.Connection | None = None) -> dict:
    """Return the saved voice typing config, falling back to the default engine."""

    def load(conn):
        engine = VOICE_DEFAULT_ENGINE
        row = conn.execute("SELECT value FROM settings WHERE key = 'voice_config'").fetchone()
        if row is not None:
            try:
                stored = json.loads(row["value"])
            except (TypeError, ValueError):
                stored = {}
            if isinstance(stored, dict):
                candidate = str(stored.get("engine") or "").strip().lower()
                if candidate in voice_engine_ids():
                    engine = candidate
        return {"engine": engine, "default_engine": VOICE_DEFAULT_ENGINE, "engines": [dict(e) for e in VOICE_ENGINES]}

    return load(con) if con is not None else _read(load)


def update_voice_config(patch: dict) -> dict:
    """Persist the selected voice engine (browser, granite or cohere)."""
    if not isinstance(patch, dict):
        raise BoardError("voice config must be a JSON object")
    if "engine" not in patch:
        raise BoardError("engine is required")
    engine = str(patch.get("engine") or "").strip().lower()
    if engine not in voice_engine_ids():
        raise BoardError(
            f"unknown voice engine {patch.get('engine')!r}; use one of {', '.join(voice_engine_ids())}"
        )

    def work(con):
        con.execute(
            "INSERT INTO settings (key, value) VALUES ('voice_config', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps({"engine": engine}),),
        )
        return read_voice_config(con)

    return _write(work)

def log(message: str) -> None:
    try:
        HOME.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOG_LOCK, open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")
    except OSError:
        pass


# --------------------------------------------------------------------------- storage

def _connect() -> sqlite3.Connection:
    if _STORAGE_ERROR:
        raise BoardError(_STORAGE_ERROR)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=5.0, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def _init_db_once() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = _connect()
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        con.execute("BEGIN IMMEDIATE")
        try:
            for table, column, decl in MIGRATIONS:
                columns = {row["name"] for row in con.execute(f"PRAGMA table_info({table})")}
                if column not in columns:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            # Legacy rooms without a project need a real container so their data
            # survives. Fresh boards start with no projects at all.
            con.execute(
                "UPDATE rooms SET project = 'default' WHERE project IS NULL OR project = ''"
            )
            # 1.1 claims were keyed by room; move them to their room's project
            claim_columns = {row["name"] for row in con.execute("PRAGMA table_info(claims)")}
            if "project" not in claim_columns:
                con.execute("ALTER TABLE claims RENAME TO claims_v1")
                con.execute(CLAIMS_TABLE)
                con.execute(
                    "INSERT OR REPLACE INTO claims (project, path, author, reason, claimed_at, expires_at) "
                    "SELECT COALESCE(NULLIF(r.project, ''), 'default'), c.path, c.author, c.reason, "
                    "c.claimed_at, c.expires_at FROM claims_v1 c "
                    "LEFT JOIN rooms r ON r.id = c.room ORDER BY c.expires_at ASC"
                )
                con.execute("DROP TABLE claims_v1")
            legacy_project = con.execute(
                "SELECT 1 FROM rooms WHERE project = 'default' "
                "UNION ALL SELECT 1 FROM claims WHERE project = 'default' LIMIT 1"
            ).fetchone()
            if legacy_project is not None:
                con.execute(
                    "INSERT OR IGNORE INTO projects (id, name, purpose, root_path, created_at) "
                    "VALUES ('default', 'Default', NULL, NULL, ?)",
                    (_now_iso(),),
                )
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    finally:
        con.close()


def _is_busy(exc: Exception) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _is_corrupt_error(exc: Exception) -> bool:
    if isinstance(exc, sqlite3.OperationalError) and _is_busy(exc):
        return False
    if type(exc) is sqlite3.DatabaseError:
        return True
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ("not a database", "malformed", "corrupt", "encrypted")
    )


def _quarantine_corrupt_db() -> str | None:
    """Move a corrupt database (and its WAL sidecars) aside; never delete data."""
    if not DB_PATH.exists() or not DB_PATH.is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = DB_PATH.with_name(f"{DB_PATH.name}.corrupt-{stamp}")
    counter = 1
    while backup.exists():
        backup = DB_PATH.with_name(f"{DB_PATH.name}.corrupt-{stamp}-{counter}")
        counter += 1
    try:
        os.replace(DB_PATH, backup)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(DB_PATH) + suffix)
            if sidecar.exists():
                try:
                    os.replace(sidecar, Path(str(backup) + suffix))
                except OSError:
                    pass
    except OSError:
        return None
    return str(backup)


def init_db() -> None:
    """Open the board database; recover a corrupt file and stay alive on errors."""
    global _STORAGE_ERROR, _RECOVERY_NOTE
    _STORAGE_ERROR = None
    if DB_PATH.exists() and DB_PATH.is_dir():
        _STORAGE_ERROR = f"board database at {DB_PATH} cannot be opened: it is a directory"
        log(_STORAGE_ERROR)
        return
    for attempt in range(2):
        try:
            _init_db_once()
            return
        except sqlite3.OperationalError as exc:
            if _is_busy(exc):
                if attempt == 0:
                    time.sleep(0.25)
                    continue
                _STORAGE_ERROR = (
                    f"board database at {DB_PATH} is locked by another process: {exc}"
                )
                log(_STORAGE_ERROR)
                return
            if attempt == 0 and _is_corrupt_error(exc):
                backup = _quarantine_corrupt_db()
                if backup is not None:
                    _RECOVERY_NOTE = (
                        f"board database at {DB_PATH} was corrupt ({exc}); "
                        f"moved to {backup} and started a fresh board"
                    )
                    log(_RECOVERY_NOTE)
                    continue
                _STORAGE_ERROR = (
                    f"board database at {DB_PATH} is corrupt ({exc}) and could not be moved "
                    "aside; fix or move the file and restart the server"
                )
            else:
                _STORAGE_ERROR = f"board database at {DB_PATH} cannot be opened: {exc}"
            log(_STORAGE_ERROR)
            return
        except sqlite3.DatabaseError as exc:
            if attempt == 0:
                backup = _quarantine_corrupt_db()
                if backup is not None:
                    _RECOVERY_NOTE = (
                        f"board database at {DB_PATH} was corrupt ({exc}); "
                        f"moved to {backup} and started a fresh board"
                    )
                    log(_RECOVERY_NOTE)
                    continue
                _STORAGE_ERROR = (
                    f"board database at {DB_PATH} is corrupt ({exc}) and could not be moved "
                    "aside; fix or move the file and restart the server"
                )
            else:
                _STORAGE_ERROR = (
                    f"board database at {DB_PATH} is still corrupt after recovery: {exc}"
                )
            log(_STORAGE_ERROR)
            return
        except OSError as exc:
            _STORAGE_ERROR = f"board database at {DB_PATH} cannot be opened: {exc}"
            log(_STORAGE_ERROR)
            return


def _write(work):
    """Run work(con) in one BEGIN IMMEDIATE transaction, retrying on contention.

    BEGIN IMMEDIATE takes the write lock up front, so two agents that post at
    the same moment serialise on sqlite's write lock instead of losing writes.
    """
    with _WRITE_LOCK:
        last: Exception | None = None
        for attempt in range(40):
            con = None
            try:
                con = _connect()
                con.execute("BEGIN IMMEDIATE")
                result = work(con)
                con.execute("COMMIT")
                return result
            except BoardError:
                if con is not None:
                    try:
                        con.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            except sqlite3.OperationalError as exc:
                last = exc
                if con is not None:
                    try:
                        con.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                if not _is_busy(exc):
                    if _is_corrupt_error(exc):
                        raise BoardError(
                            f"board database at {DB_PATH} is corrupt ({exc}); "
                            "move it aside and restart the server to start a fresh board"
                        ) from None
                    raise BoardError(
                        f"board database at {DB_PATH} could not be written: {exc}"
                    ) from None
                time.sleep(min(0.01 * (attempt + 1), 0.25))
            except sqlite3.DatabaseError as exc:
                if con is not None:
                    try:
                        con.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise BoardError(
                    f"board database at {DB_PATH} is unreadable or corrupt: {exc}"
                ) from None
            finally:
                if con is not None:
                    con.close()
        raise BoardError(f"the board database stayed locked ({last}); another writer is stuck")


def _read(work):
    """Run a read in its own connection; never takes a write transaction."""
    for attempt in range(8):
        con = None
        try:
            con = _connect()
            return work(con)
        except sqlite3.OperationalError as exc:
            if not _is_busy(exc):
                if _is_corrupt_error(exc):
                    raise BoardError(
                        f"board database at {DB_PATH} is corrupt ({exc}); "
                        "move it aside and restart the server to start a fresh board"
                    ) from None
                raise BoardError(
                    f"board database at {DB_PATH} could not be read: {exc}"
                ) from None
            if attempt == 7:
                raise BoardError(
                    f"the board database stayed locked ({exc}); another writer is stuck"
                ) from None
            time.sleep(0.01 * (attempt + 1))
        except sqlite3.DatabaseError as exc:
            raise BoardError(
                f"board database at {DB_PATH} is unreadable or corrupt: {exc}"
            ) from None
        finally:
            if con is not None:
                con.close()
    return None


# --------------------------------------------------------------------------- text helpers

def _now_iso(offset_s: float = 0) -> str:
    stamp = datetime.now(timezone.utc) + timedelta(seconds=offset_s)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_stamp(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _clock(value: str) -> str:
    """Local HH:MM today, MM-DD HH:MM for anything older, --:-- if unreadable."""
    stamp = _parse_stamp(value)
    if stamp is None:
        return "--:--"
    local = stamp.astimezone()
    if local.date() != datetime.now().astimezone().date():
        return local.strftime("%m-%d %H:%M")
    return local.strftime("%H:%M")


def _age(value: str) -> str:
    stamp = _parse_stamp(value)
    if stamp is None:
        return "?"
    seconds = max(0.0, (datetime.now(timezone.utc) - stamp).total_seconds())
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def _refs_text(value) -> str:
    """Render both stored shapes: {kind,id} objects and legacy "kind:id" strings."""
    if not value:
        return ""
    try:
        loaded = json.loads(value)
    except (TypeError, ValueError):
        return str(value).strip()
    if isinstance(loaded, dict):
        loaded = [loaded]
    elif isinstance(loaded, str):
        return loaded.strip()
    if not isinstance(loaded, list):
        return ""
    out = []
    for item in loaded:
        if isinstance(item, dict):
            kind = str(item.get("kind") or "").strip()
            ident = str(item.get("id") or "").strip()
            url = str(item.get("url") or "")
            if url == f"/uploads/{ident}" and "/" not in ident and not ident.startswith("."):
                ident = str(HOME / "uploads" / ident)
            if kind and ident:
                out.append(f"{kind}:{ident}")
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return " ".join(out)


def _body_lines(body: str, full: bool) -> list[str]:
    """Keep the body's own lines: list view shows the first few, each trimmed."""
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if full:
        return lines
    if len(lines) > LIST_LINES:
        hidden = len(lines) - LIST_LINES
        lines = lines[:LIST_LINES] + [f"... (+{hidden} more lines)"]
    return [(line[: LINE_MAX - 3] + "...") if len(line) > LINE_MAX else line for line in lines]


def _remaining(value: str) -> str:
    stamp = _parse_stamp(value)
    if stamp is None:
        return "?"
    seconds = max(0.0, (stamp - datetime.now(timezone.utc)).total_seconds())
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    return f"{int(seconds // 3600)}h{int(seconds % 3600 // 60):02d}m"


TODO_MAX_ITEMS = 50
TODO_TEXT_MAX = 200


def _todo_text(value, name: str = "todos") -> str:
    if not isinstance(value, str):
        raise BoardError(f"{name}: each todo item must be text")
    text = value.strip()
    if len(text) > TODO_TEXT_MAX:
        raise BoardError(f"{name}: a todo item is {len(text)} chars; the limit is {TODO_TEXT_MAX}")
    return text


def _normalise_todos(value, name: str = "todos") -> list[dict]:
    """Normalise a todo checklist: a string (one item per line) or a list of strings/objects."""
    if isinstance(value, str):
        items = value.splitlines()
    elif isinstance(value, dict):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        raise BoardError(f"{name}: expected a list of todo items")
    todos = []
    for item in items:
        if isinstance(item, dict):
            text = _todo_text(item.get("text", ""), name)
            done = bool(item.get("done"))
        else:
            text = _todo_text(item, name)
            done = False
        if text:
            todos.append({"text": text, "done": done})
    if len(todos) > TODO_MAX_ITEMS:
        raise BoardError(f"{name}: {len(todos)} todo items; the limit is {TODO_MAX_ITEMS}")
    return todos


def _todos_data(value) -> list[dict]:
    """Read the stored todo checklist of a task row."""
    if not value:
        return []
    try:
        loaded = json.loads(value)
    except (TypeError, ValueError):
        return []
    if not isinstance(loaded, list):
        return []
    todos = []
    for item in loaded:
        if isinstance(item, dict) and str(item.get("text") or "").strip():
            todos.append({"text": str(item["text"]), "done": bool(item.get("done"))})
    return todos


def _todos_json(todos: list[dict]) -> str | None:
    return json.dumps(todos, ensure_ascii=False, separators=(",", ":")) if todos else None


def _todo_indexes(value, name: str, count: int) -> list[int]:
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    out: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise BoardError(f"{name}: todo numbers are whole numbers starting at 1")
        try:
            number = int(item)
        except (TypeError, ValueError):
            raise BoardError(f"{name}: todo numbers are whole numbers starting at 1") from None
        if number < 1 or number > count:
            raise BoardError(f"{name}: todo {number} does not exist (the task has {count} todo items)")
        if number not in out:
            out.append(number)
    return out


def _percent_arg(args: dict, name: str = "percent") -> int | None:
    value = args.get(name)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise BoardError("percent must be a whole number from 0 to 100")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise BoardError(f"percent must be a whole number from 0 to 100, got {value!r}") from None
    if number < 0 or number > 100:
        raise BoardError(f"percent must be between 0 and 100, got {number}")
    return number


def _percent_from_todos(todos: list[dict]) -> int | None:
    if not todos:
        return None
    done = sum(1 for todo in todos if todo.get("done"))
    return int(round(done * 100.0 / len(todos)))


def _progress_summary(todos: list[dict], percent) -> str:
    bits = []
    if todos:
        done = sum(1 for todo in todos if todo.get("done"))
        bits.append(f"{done}/{len(todos)} todos")
    if percent is not None:
        bits.append(f"{percent}% done")
    return ", ".join(bits)


def _todo_lines(row: dict) -> list[str]:
    """The checklist of a task row, one indented line per item (for CLI and mail text)."""
    todos = _todos_data(row.get("task_todos"))
    return [
        f"  [{'x' if todo['done'] else ' '}] {index}. {todo['text']}"
        for index, todo in enumerate(todos, 1)
    ]


def _render(row: dict, full: bool = False, room: bool = False) -> str:
    lines = _body_lines(row["body"], full)
    if row.get("to_author"):
        lines = [f"@{row['to_author']} " + (lines[0] if lines else "")] + lines[1:]
    stamp = _clock(row["created_at"])
    arrow = f"->{row['reply_to']}" if row["reply_to"] is not None else ""
    head = f"[{row['seq']}] {stamp} {row['author']} {row['kind']}{arrow}:"
    if room:
        head = f"#{row['room']} {head}"
    if lines:
        head += " " + lines[0]
    if row.get("edited_at"):
        head += " (edited)"
    if row.get("kind") == "task":
        bits = []
        if row.get("claimed_by"):
            bits.append(f"claimed by {row['claimed_by']}")
        progress = _progress_summary(_todos_data(row.get("task_todos")), row.get("task_percent"))
        if progress:
            bits.append(progress)
        if bits:
            head += " (" + ", ".join(bits) + ")"
    refs = _refs_text(row["refs"])
    if refs:
        head += f" (refs: {refs})"
    return "\n".join([head] + ["  " + line for line in lines[1:]])


def _refs_data(value):
    if not value:
        return []
    try:
        loaded = json.loads(value)
    except (TypeError, ValueError):
        return [str(value)]
    return loaded if isinstance(loaded, list) else [loaded]


def _message_payload(row: dict) -> dict:
    """The machine-readable form of a message: always the whole body."""
    return {
        "seq": row["seq"],
        "room": row["room"],
        "author": row["author"],
        "kind": row["kind"],
        "body": row["body"],
        "refs": _refs_data(row["refs"]),
        "reply_to": row["reply_to"],
        "to": row.get("to_author"),
        "created_at": row["created_at"],
        "edited_at": row.get("edited_at"),
        "pinned": bool(row.get("pinned_at")),
        "pinned_at": row.get("pinned_at"),
        "claimed_by": row.get("claimed_by"),
        "claimed_at": row.get("claimed_at"),
        "todos": _todos_data(row.get("task_todos")),
        "percent": row.get("task_percent"),
        "progress_at": row.get("task_progress_at"),
    }


def _claim_payload(row: dict) -> dict:
    payload = {
        "path": row["path"],
        "author": row["author"],
        "reason": row["reason"],
        "claimed_at": row["claimed_at"],
        "expires_at": row["expires_at"],
    }
    if "project" in row.keys():
        payload["project"] = row["project"]
    return payload


def _claim_line(row: dict) -> str:
    reason = f" — {row['reason']}" if row.get("reason") else ""
    return f"{row['path']} ({row['author']}, {_remaining(row['expires_at'])} left){reason}"


# --------------------------------------------------------------------------- argument checks

def _normalise_room(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BoardError('room is required, e.g. "browse-model"')
    slug = value.strip().lower().replace("_", "-")
    slug = re.sub(r"[^a-z0-9-]+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    if not slug:
        raise BoardError(f"room {value!r} has no letters or digits; use a slug like \"browse-model\"")
    if len(slug) > 64:
        raise BoardError(f"room {value!r} normalises to {len(slug)} chars; the limit is 64")
    return slug


def _normalise_project(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BoardError('project is required, e.g. "agent-board"')
    slug = value.strip().lower().replace("_", "-")
    slug = re.sub(r"[^a-z0-9-]+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    if not slug:
        raise BoardError(f"project {value!r} has no letters or digits; use a slug like \"agent-board\"")
    if len(slug) > 64:
        raise BoardError(f"project {value!r} normalises to {len(slug)} chars; the limit is 64")
    return slug


def _normalise_author(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BoardError('author is required, e.g. "chat:71177fe9", "codex" or "buffy"')
    author = value.strip()
    if any(char.isspace() for char in author) or not author.isprintable():
        raise BoardError(
            f"author {value!r} contains whitespace; use a single token like "
            '"codex" or "chat:71177fe9"'
        )
    if len(author) > AUTHOR_MAX:
        raise BoardError(
            f"author {value!r} is {len(author)} chars; the limit is {AUTHOR_MAX} — "
            "use a short handle"
        )
    return author


def _optional_author(args: dict, name: str) -> str | None:
    value = args.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return _normalise_author(value)
    except BoardError as exc:
        raise BoardError(f"{name}: {exc}") from None


def _optional_kind(args: dict) -> str | None:
    value = args.get("kind")
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _kind_arg(args)


def _normalise_path(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BoardError('paths: each entry is a non-empty path, e.g. "src/query.py" or "src/db/"')
    path = value.strip().replace("\\", "/")
    path = re.sub(r"/{2,}", "/", path)
    while path.startswith("./"):
        path = path[2:]
    path = path.rstrip("/") or "/"
    if len(path) > 400:
        raise BoardError(f"path {value[:60]!r}... is over 400 chars")
    return path


def _paths_arg(args: dict, required: bool) -> list[str]:
    value = args.get("paths")
    if value is None or value == "" or value == []:
        if required:
            raise BoardError('paths is required: an array like ["src/query.py", "tests/"]')
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise BoardError('paths must be an array of strings, e.g. ["src/query.py"]')
    paths = list(dict.fromkeys(_normalise_path(item) for item in value))
    if len(paths) > MAX_CLAIM_PATHS:
        raise BoardError(f"paths has {len(paths)} entries; the limit is {MAX_CLAIM_PATHS} — claim a directory")
    return paths


def _paths_overlap(a: str, b: str) -> bool:
    """Same path, one inside the other's directory, or a glob matching the other."""
    if a == b or a == "/" or b == "/":
        return True
    if b.startswith(a + "/") or a.startswith(b + "/"):
        return True
    globby = any(char in a + b for char in "*?[")
    return globby and (fnmatch.fnmatchcase(a, b) or fnmatch.fnmatchcase(b, a))


def _kind_arg(args: dict) -> str:
    value = args.get("kind")
    if not isinstance(value, str) or not value.strip():
        raise BoardError(f"kind is required: one of {', '.join(KINDS)}")
    kind = value.strip().lower()
    if kind not in KINDS:
        raise BoardError(f"kind {value!r} is not one of {', '.join(KINDS)}")
    return kind


def _body_arg(args: dict) -> str:
    body = args.get("body")
    if not isinstance(body, str) or not body.strip():
        raise BoardError("body is required and must be non-empty text")
    size = len(body.encode("utf-8"))
    if size > MAX_SPILL_BYTES:
        raise BoardError(
            f"body is {size} bytes; the limit for a text-file post is "
            f"{MAX_SPILL_BYTES} (8 MB)."
        )
    return body


def _utf8_prefix(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    cut = raw[:max_bytes]
    while cut:
        try:
            return cut.decode("utf-8")
        except UnicodeDecodeError:
            cut = cut[:-1]
    return ""


def _attach_oversized_body(body: str, refs_json, kind: str):
    """Keep stored bodies at 8 KB. Longer posts are saved as message.txt."""
    raw = body.encode("utf-8")
    size = len(raw)
    if size <= MAX_BODY_BYTES:
        return body, refs_json
    if kind == "status":
        raise BoardError(
            f"body is {size} bytes; the limit is {MAX_BODY_BYTES} (8 KB). "
            "Status bodies stay short."
        )
    refs = []
    if refs_json:
        try:
            loaded = json.loads(refs_json) if isinstance(refs_json, str) else refs_json
        except (TypeError, ValueError):
            loaded = []
        if isinstance(loaded, list):
            refs = list(loaded)
    if len(refs) >= MAX_REFS:
        raise BoardError(
            f"body is {size} bytes and needs a text-file attachment, but refs "
            f"already has {len(refs)} entries (limit {MAX_REFS})"
        )
    stored = f"{uuid.uuid4().hex[:12]}-message.txt"
    target = _uploads_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        (target / stored).write_bytes(raw)
    except OSError as exc:
        raise BoardError(f"could not save the oversized message as a text file: {exc}") from None
    header = (
        f"This message is {size} bytes, over the 8 KB board limit. "
        "Full text is attached as message.txt.\n\n"
    )
    room_left = MAX_BODY_BYTES - len(header.encode("utf-8"))
    short = header + _utf8_prefix(body, max(0, room_left))
    if len(short.encode("utf-8")) > MAX_BODY_BYTES:
        short = _utf8_prefix(short, MAX_BODY_BYTES)
    refs.append(
        {
            "kind": "file",
            "id": stored,
            "name": "message.txt",
            "url": f"/uploads/{stored}",
            "size": size,
        }
    )
    return short, json.dumps(refs, ensure_ascii=False, separators=(",", ":"))


STATUS_STATES = ("online", "busy", "offline")


def _status_state(body: str) -> str:
    """Return online/busy/offline for a status body, or "" when it is free text."""
    text = " ".join(str(body or "").split()).strip()
    if not text:
        return ""
    first = text.split(" ", 1)[0].lower()
    if first in STATUS_STATES:
        return first
    prefixed = re.match(
        r"^(?:.*?\s+)?status\s*:\s*(online|busy|offline)\b", text, re.IGNORECASE
    )
    return prefixed.group(1).lower() if prefixed else ""


def _normalise_status_body(author: str, body: str) -> str:
    """Turn bodies like "worker-1 status: offline" into the plain status word."""
    text = " ".join(str(body or "").split())
    match = re.match(
        r"^(?:(?:@?)" + re.escape(author) + r"\s+)?status\s*:\s*(online|busy|offline)\b\s*(.*)$",
        text,
        re.IGNORECASE,
    )
    if not match:
        return text
    state, rest = match.group(1).lower(), match.group(2).strip()
    return f"{state} {rest}".strip()


def _refs_arg(args: dict):
    value = args.get("refs")
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            raise BoardError('refs: pass a JSON array like [{"kind":"file","id":"src/extract.js"}]')
    if not isinstance(value, list):
        raise BoardError('refs must be an array of {kind, id}, e.g. [{"kind":"chat","id":"71177fe9"}]')
    refs = []
    for item in value:
        extra = {}
        if isinstance(item, str) and ":" in item:
            kind, _, ident = item.partition(":")
            kind, ident = kind.strip(), ident.strip()
        elif isinstance(item, dict):
            kind, ident = item.get("kind"), item.get("id")
            if not isinstance(kind, str) or not isinstance(ident, str):
                raise BoardError('refs: each entry needs string "kind" and "id"')
            kind, ident = kind.strip(), ident.strip()
            for key in ("url", "name"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    extra[key] = value.strip()[:400 if key == "name" else 600]
            if isinstance(item.get("size"), int) and not isinstance(item.get("size"), bool):
                extra["size"] = max(0, item["size"])
        else:
            raise BoardError('refs: each entry is {"kind","id"} or a "kind:id" string')
        if not kind or not ident:
            raise BoardError('refs: a "kind:id" string needs both parts, e.g. "file:src/extract.js"')
        ref = {"kind": kind[:32], "id": ident[:400]}
        ref.update(extra)
        refs.append(ref)
    if len(refs) > MAX_REFS:
        raise BoardError(f"refs has {len(refs)} entries; the limit is {MAX_REFS}")
    return json.dumps(refs, ensure_ascii=False, separators=(",", ":"))


def _int_arg(args: dict, name: str, default=None, minimum=None, maximum=None) -> int:
    value = args.get(name)
    if value is None or value == "":
        if default is None:
            raise BoardError(f"{name} is required")
        value = default
    if isinstance(value, bool):
        raise BoardError(f"{name} must be a whole number, not a boolean")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise BoardError(f"{name} must be a whole number, got {value!r}")
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def _bool_arg(args: dict, name: str) -> bool:
    value = args.get(name)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


# --------------------------------------------------------------------------- tools

def _room_stats(con: sqlite3.Connection, room: str) -> dict:
    row = con.execute(
        "SELECT COUNT(*) AS messages, COUNT(DISTINCT author) AS authors, "
        "COALESCE(MAX(seq), 0) AS seq FROM messages WHERE room = ?",
        (room,),
    ).fetchone()
    open_asks = con.execute(
        f"SELECT COUNT(*) FROM messages m WHERE {OPEN_ASKS_WHERE}", (room,)
    ).fetchone()[0]
    return {"messages": row["messages"], "authors": row["authors"], "seq": row["seq"], "asks": open_asks}


def _project_for_room(con: sqlite3.Connection, room: str) -> str | None:
    row = con.execute("SELECT project FROM rooms WHERE id = ?", (room,)).fetchone()
    if row is None:
        return None
    return row["project"] or None


def _ensure_project(con: sqlite3.Connection, project: str, name: str | None = None) -> None:
    con.execute(
        "INSERT OR IGNORE INTO projects (id, name, purpose, root_path, created_at) "
        "VALUES (?, ?, NULL, NULL, ?)",
        (project, name or project, _now_iso()),
    )


def _session_arg(args: dict) -> str | None:
    value = args.get("session")
    if value is None:
        return None
    if not isinstance(value, str):
        raise BoardError("session must be a string")
    session = value.strip()
    if not session:
        return None
    if any(char.isspace() for char in session) or not session.isprintable():
        raise BoardError("session must be a single token without whitespace")
    if len(session) > 128:
        raise BoardError(f"session is {len(session)} chars; the limit is 128")
    return session


def _session_cutoff() -> str:
    return _now_iso(-SESSION_LEASE_S)


def _windows_process_running(pid: int) -> bool | None:
    """True if pid is alive, False if it is gone, None if Windows will not say."""
    global _WIN_KERNEL32
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None
    if _WIN_KERNEL32 is None:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.GetExitCodeProcess.argtypes = (
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.DWORD),
            )
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            _WIN_KERNEL32 = kernel32
        except Exception:
            return None
    try:
        # PROCESS_QUERY_LIMITED_INFORMATION; works across users for exit status.
        handle = _WIN_KERNEL32.OpenProcess(0x1000, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error == 5:  # ERROR_ACCESS_DENIED: the process exists
                return True
            if error in (87, 1168):  # ERROR_INVALID_PARAMETER / ERROR_NOT_FOUND
                return False
            return None
        try:
            code = wintypes.DWORD()
            if not _WIN_KERNEL32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            return code.value == 259  # STILL_ACTIVE
        finally:
            _WIN_KERNEL32.CloseHandle(handle)
    except Exception:
        return None


def _dead_process_session(session: str | None) -> bool:
    """MCP and idle sessions embed the process pid so a killed process frees at once."""
    if not session or not (session.startswith("mcp-") or session.startswith("idle-")):
        return False
    parts = session.split("-")
    if len(parts) < 3 or not parts[1].isdigit():
        return False
    pid = int(parts[1])
    if pid <= 0 or pid == os.getpid():
        return False
    if os.name == "nt":
        return _windows_process_running(pid) is False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _session_live(session: str | None, seen_at: str | None, cutoff: str | None = None) -> bool:
    if not session or not seen_at:
        return False
    cutoff = cutoff or _session_cutoff()
    if seen_at <= cutoff:
        return False
    return not _dead_process_session(session)


def _session_state(session: str | None, seen_at: str | None, cutoff: str | None = None) -> str:
    if not session:
        return "none"
    return "live" if _session_live(session, seen_at, cutoff) else "stale"


def _idle_live(token: str | None, seen_at: str | None, cutoff: str | None = None) -> bool:
    if not token or not seen_at:
        return False
    cutoff = cutoff or _now_iso(-IDLE_PRESENCE_LEASE_S)
    if seen_at <= cutoff:
        return False
    return not _dead_process_session(token)


def _live_holder_rows(con: sqlite3.Connection, author: str, cutoff: str | None = None) -> list:
    cutoff = cutoff or _session_cutoff()
    rows = con.execute(
        "SELECT m.room, m.session, m.seen_at FROM members m JOIN rooms r ON r.id = m.room "
        "WHERE m.author = ? AND m.session IS NOT NULL AND m.seen_at > ?",
        (author, cutoff),
    ).fetchall()
    return [row for row in rows if _session_live(row["session"], row["seen_at"], cutoff)]


def _next_free_author(con: sqlite3.Connection, author: str, cutoff: str | None = None) -> str:
    cutoff = cutoff or _session_cutoff()
    used = {
        row["author"]
        for row in con.execute("SELECT author FROM members UNION SELECT author FROM messages")
    }
    live = set()
    for row in con.execute(
        "SELECT DISTINCT author, session, seen_at FROM members "
        "WHERE session IS NOT NULL AND seen_at > ?",
        (cutoff,),
    ):
        if _session_live(row["session"], row["seen_at"], cutoff):
            live.add(row["author"])
    number = 2
    while True:
        suffix = f"-{number}"
        candidate = author[: AUTHOR_MAX - len(suffix)] + suffix
        if candidate not in used and candidate not in live:
            return candidate
        number += 1


def _check_session(
    con: sqlite3.Connection,
    author: str,
    session: str | None,
    takeover: bool = False,
    cutoff: str | None = None,
) -> None:
    """Refuse an author held by another live session; never writes."""
    cutoff = cutoff or _session_cutoff()
    rows = _live_holder_rows(con, author, cutoff)
    if not rows:
        return
    live_sessions = {row["session"] for row in rows}
    if session is not None and live_sessions == {session}:
        return
    if takeover:
        return
    others = [row for row in rows if row["session"] != session]
    others.sort(key=lambda row: row["seen_at"] or "", reverse=True)
    holder = others[0] if others else rows[0]
    free = _next_free_author(con, author, cutoff)
    seen = _age(holder["seen_at"]) if holder["seen_at"] else "?"
    raise BoardError(
        f'author "{author}" is in use by another session (seen {seen} ago); join as "{free}"'
    )


def _apply_takeover(con: sqlite3.Connection, author: str, session: str | None) -> None:
    if session is None:
        con.execute(
            "UPDATE members SET session = NULL WHERE author = ? AND session IS NOT NULL",
            (author,),
        )
    else:
        con.execute(
            "UPDATE members SET session = ? WHERE author = ? AND session IS NOT NULL AND session != ?",
            (session, author, session),
        )


def _owned_handle_reserved(con: sqlite3.Connection, author: str) -> bool:
    """True when author is a live owned agent handle that this process does not hold."""
    env_handle = (os.environ.get("AGENT_BOARD_HANDLE") or "").strip()
    if env_handle and env_handle == author:
        return False
    row = con.execute(
        "SELECT state FROM owned_agents WHERE handle = ?", (author,)
    ).fetchone()
    return row is not None and row["state"] != "retired"


def _owned_handle_known(con: sqlite3.Connection, author: str) -> bool:
    return con.execute("SELECT 1 FROM owned_agents WHERE handle = ?", (author,)).fetchone() is not None


def _link_row_rooms(con: sqlite3.Connection, project: str, handle: str):
    """Rooms from an explicit project_agent_links row, or None when no row exists."""
    row = con.execute(
        "SELECT rooms FROM project_agent_links WHERE project = ? AND handle = ?",
        (project, handle),
    ).fetchone()
    if row is None:
        return None
    try:
        items = json.loads(row["rooms"] or "[]")
    except (TypeError, ValueError):
        items = []
    if not isinstance(items, list):
        items = []
    valid = {
        room["id"] for room in con.execute("SELECT id FROM rooms WHERE project = ?", (project,))
    }
    out: list[str] = []
    for item in items:
        name = str(item)
        if name in valid and name not in out:
            out.append(name)
    return out


def _external_linked_rooms(con: sqlite3.Connection, project: str, author: str):
    """Explicit linked rooms for an external author, or None when no link row exists."""
    return _link_row_rooms(con, project, author)


def _owned_agent_access(con: sqlite3.Connection, author: str):
    """project/room/role/state for an owned agent handle, or None."""
    row = con.execute(
        "SELECT project, room, role, state FROM owned_agents WHERE handle = ?", (author,)
    ).fetchone()
    return dict(row) if row is not None else None


def _owned_linked_rooms(con: sqlite3.Connection, agent: dict) -> list[str]:
    """Linked rooms of an owned worker: explicit link row first, else its home room."""
    project = str(agent.get("project") or "")
    handle = str(agent.get("handle") or "")
    explicit = _link_row_rooms(con, project, handle)
    if explicit is not None:
        return explicit
    room = str(agent.get("room") or "")
    if room and con.execute(
        "SELECT 1 FROM rooms WHERE id = ? AND project = ?", (room, project)
    ).fetchone() is not None:
        return [room]
    return []


def _owned_public_rooms(con: sqlite3.Connection, agent: dict) -> list[str]:
    """Rooms shown for an owned agent: masters see every room of their project."""
    if str(agent.get("role") or "").strip().lower() == "master":
        return [
            row["id"]
            for row in con.execute(
                "SELECT id FROM rooms WHERE project = ? ORDER BY id", (agent.get("project"),)
            )
        ]
    return _owned_linked_rooms(con, agent)


def _caller_owned_worker(con: sqlite3.Connection, author: str | None = None):
    """Owned worker row for the MCP caller (AGENT_BOARD_HANDLE), or (None, None)."""
    caller = (author or os.environ.get("AGENT_BOARD_HANDLE") or "").strip()
    if not caller or caller == "human":
        return None, None
    owned = _owned_agent_access(con, caller)
    if owned is None or owned["state"] == "retired":
        return None, None
    if str(owned["role"] or "").strip().lower() == "master":
        return None, None
    return caller, {"handle": caller, **owned}


def _check_caller_room_read(con: sqlite3.Connection, room: str) -> None:
    """Block an owned worker's read tools from rooms outside its linked rooms."""
    caller, agent = _caller_owned_worker(con)
    if agent is None:
        return
    if room in _owned_linked_rooms(con, agent):
        return
    raise BoardError(
        f'owned agent "{caller}" has no access to room {room}; link the room in the swarm panel'
    )


def _check_room_access(
    con: sqlite3.Connection, room: str, author: str, project: str | None = None
) -> None:
    """Block a linked author from a project room outside its linked rooms."""
    if author == "human":
        return
    owned = _owned_agent_access(con, author)
    if owned is not None:
        # Retired handles and masters keep their old access; workers use linked rooms.
        if owned["state"] == "retired" or str(owned["role"] or "").strip().lower() == "master":
            return
        if room in _owned_linked_rooms(con, {"handle": author, **owned}):
            return
        raise BoardError(
            f'owned agent "{author}" has no access to room {room}; link the room in the swarm panel'
        )
    if _owned_handle_known(con, author):
        return
    project_id = project if project is not None else _project_for_room(con, room)
    if not project_id:
        return
    linked = _external_linked_rooms(con, project_id, author)
    if linked is None or room in linked:
        return
    raise BoardError(
        f'author "{author}" has no access to room {room}; ask the human to link it in the swarm panel'
    )


def _touch_member(
    con: sqlite3.Connection,
    room: str,
    author: str,
    session: str | None = None,
    takeover: bool = False,
) -> dict:
    """Create the room and the membership if missing; mark the author as seen now."""
    now = _now_iso()
    if author == SYSTEM_AUTHOR:
        raise BoardError(f'author "{author}" is reserved for notices from the board itself')
    if _owned_handle_reserved(con, author):
        raise BoardError(
            f'author "{author}" is an owned agent handle; only its own MCP server can use it'
        )
    _check_session(con, author, session, takeover)
    if takeover:
        _apply_takeover(con, author, session)
    room_row = con.execute("SELECT project FROM rooms WHERE id = ?", (room,)).fetchone()
    if room_row is None:
        raise BoardError(
            f'room {room} does not exist; create it with board_join(room="{room}", project="<project>")'
        )
    _check_room_access(con, room, author, room_row["project"])
    con.execute(
        "INSERT INTO members (room, author, joined_at, seen_at, session) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(room, author) DO UPDATE SET seen_at = excluded.seen_at, session = excluded.session",
        (room, author, now, now, session),
    )
    # any fresh activity from a removed agent brings them back to the Connected list
    con.execute(
        "DELETE FROM room_removed_agents WHERE room = ? AND author = ?", (room, author)
    )
    row = con.execute(
        "SELECT * FROM members WHERE room = ? AND author = ?", (room, author)
    ).fetchone()
    return dict(row)


def _touch_project_members(
    con: sqlite3.Connection,
    project: str,
    author: str,
    session: str | None = None,
    takeover: bool = False,
) -> None:
    """Validate/refresh an author's session on its member rows in one project."""
    _check_session(con, author, session, takeover)
    if takeover:
        _apply_takeover(con, author, session)
    rows = con.execute(
        "SELECT mb.room FROM members mb JOIN rooms r ON r.id = mb.room "
        "WHERE mb.author = ? AND r.project = ?",
        (author, project),
    ).fetchall()
    linked = None
    if author != "human" and not _owned_handle_known(con, author):
        linked = _external_linked_rooms(con, project, author)
    for row in rows:
        if linked is not None and row["room"] not in linked:
            continue
        _touch_member(con, row["room"], author, session, takeover=False)


def live_session_for_author(author: str) -> str | None:
    """The session currently holding an author, if any (hooks adopt it for the same chat)."""

    def work(con):
        cutoff = _session_cutoff()
        rows = con.execute(
            "SELECT session, seen_at FROM members "
            "WHERE author = ? AND session IS NOT NULL AND seen_at > ? ORDER BY seen_at DESC",
            (author, cutoff),
        ).fetchall()
        for row in rows:
            if _session_live(row["session"], row["seen_at"], cutoff):
                return row["session"]
        return None

    return _read(work)


def _unread(con: sqlite3.Connection, room: str, author: str, cursor: int) -> int:
    return con.execute(
        "SELECT COUNT(*) FROM messages WHERE room = ? AND seq > ? AND author != ?",
        (room, cursor, author),
    ).fetchone()[0]


def _active_claims(con: sqlite3.Connection, project: str) -> list[dict]:
    return [
        dict(row)
        for row in con.execute(
            "SELECT * FROM claims WHERE project = ? AND expires_at > ? ORDER BY path",
            (project, _now_iso()),
        )
    ]


def _release_author_claims(
    con: sqlite3.Connection, project: str | None, author: str | None
) -> list[str]:
    """Delete all live claims of one author in a project; return the released paths."""
    if not project or not author or author == "human":
        return []
    rows = con.execute(
        "SELECT path FROM claims WHERE project = ? AND author = ? AND expires_at > ?",
        (project, author, _now_iso()),
    ).fetchall()
    con.execute("DELETE FROM claims WHERE project = ? AND author = ?", (project, author))
    return sorted(row["path"] for row in rows)


def _open_asks_for(con: sqlite3.Connection, room: str, author: str) -> list[dict]:
    return [
        dict(row)
        for row in con.execute(
            f"SELECT m.* FROM messages m WHERE {OPEN_ASKS_WHERE} AND m.to_author = ? ORDER BY m.seq",
            (room, author),
        )
    ]


def _open_asks_for_project(con: sqlite3.Connection, project: str, author: str) -> list[dict]:
    return [
        dict(row)
        for row in con.execute(
            "SELECT m.* FROM messages m JOIN rooms r ON r.id = m.room "
            f"WHERE {OPEN_ASKS_PROJECT_WHERE} AND m.to_author = ? ORDER BY m.seq",
            (project, author),
        )
    ]


def _open_tasks(con: sqlite3.Connection, room: str) -> list[dict]:
    return [
        dict(row)
        for row in con.execute(
            f"SELECT m.* FROM messages m WHERE {OPEN_TASKS_WHERE} ORDER BY m.seq",
            (room,),
        )
    ]


def _open_tasks_for_project(con: sqlite3.Connection, project: str) -> list[dict]:
    return [
        dict(row)
        for row in con.execute(
            "SELECT m.* FROM messages m JOIN rooms r ON r.id = m.room "
            f"WHERE {OPEN_TASKS_PROJECT_WHERE} ORDER BY m.seq",
            (project,),
        )
    ]


def _task_row(con: sqlite3.Connection, room: str, seq: int) -> dict:
    row = con.execute(
        "SELECT * FROM messages WHERE room = ? AND seq = ?", (room, seq)
    ).fetchone()
    if row is None:
        raise BoardError(f"seq {seq}: no message {seq} in {room}")
    if row["kind"] != "task":
        raise BoardError(f"seq {seq} in {room} is a {row['kind']}, not a task")
    return dict(row)


def _claim_scope(args: dict) -> tuple[str | None, str | None]:
    """Resolve (room, project) for claim/release: room= stays supported, project= works alone."""
    raw_room = args.get("room")
    raw_project = args.get("project")
    room = None
    if raw_room is not None and not (isinstance(raw_room, str) and not raw_room.strip()):
        room = _normalise_room(raw_room)
    project = None
    if raw_project is not None and not (isinstance(raw_project, str) and not raw_project.strip()):
        project = _normalise_project(raw_project)
    if room is None and project is None:
        raise BoardError('room or project is required, e.g. room="agent-board"')
    return room, project


def _ensure_room_project(
    con: sqlite3.Connection,
    room: str | None,
    project_arg: str | None,
    author: str | None = None,
    session: str | None = None,
    takeover: bool = False,
) -> str:
    """Resolve the project for a claim/release; rooms and projects must exist."""
    if room is not None:
        row = con.execute("SELECT project FROM rooms WHERE id = ?", (room,)).fetchone()
        if row is None:
            raise BoardError(
                f'room {room} does not exist; create it with board_join(room="{room}", project="<project>")'
            )
        project = row["project"] or ""
        if not project:
            raise BoardError(f"room {room} has no project; recreate it in a project first")
        if project_arg and project_arg != project:
            raise BoardError(f"room {room} is in project {project}, not {project_arg}")
        if author is not None:
            _touch_member(con, room, author, session, takeover)
        return project
    project = project_arg or ""
    if not project:
        raise BoardError('project is required, e.g. project="agent-board"')
    exists = con.execute("SELECT 1 FROM projects WHERE id = ?", (project,)).fetchone()
    if exists is None:
        raise BoardError(f"project {project} does not exist; create it first")
    if author is not None:
        if author != "human" and not _owned_handle_known(con, author):
            linked = _external_linked_rooms(con, project, author)
            if linked is not None and not linked:
                raise BoardError(
                    f'author "{author}" has no linked rooms in project {project}; ask the human to link rooms in the swarm panel'
                )
        _touch_project_members(con, project, author, session, takeover)
    return project


def board_join(args: dict) -> str:
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    purpose = args.get("purpose")
    if purpose is not None and not isinstance(purpose, str):
        raise BoardError("purpose must be a string")
    purpose = (purpose or "").strip()[:500] or None
    session = _session_arg(args)
    takeover = _bool_arg(args, "takeover")
    raw_project = args.get("project")
    project_arg = None
    if raw_project is not None and not (isinstance(raw_project, str) and not raw_project.strip()):
        project_arg = _normalise_project(raw_project)

    def work(con: sqlite3.Connection):
        existing = con.execute(
            "SELECT id, created_at, purpose, project FROM rooms WHERE id = ?", (room,)
        ).fetchone()
        if existing is None:
            if not project_arg:
                raise BoardError(
                    f'project is required to create room {room}; pass project="<project>"'
                )
            project = project_arg
            _ensure_project(con, project, project)
            cur = con.execute(
                "INSERT OR IGNORE INTO rooms (id, created_at, purpose, project) VALUES (?, ?, ?, ?)",
                (room, _now_iso(), purpose, project),
            )
            created = cur.rowcount == 1
        else:
            created = False
            project = existing["project"] or ""
            if not project:
                if not project_arg:
                    raise BoardError(
                        f'room {room} has no project; pass project="<project>" to attach it'
                    )
                _ensure_project(con, project_arg, project_arg)
                con.execute(
                    "UPDATE rooms SET project = ? WHERE id = ?", (project_arg, room)
                )
                project = project_arg
            elif project_arg and project_arg != project:
                raise BoardError(
                    f"room {room} already exists in project {project}, not {project_arg}"
                )
            if purpose:  # fill an empty purpose, never clobber one
                con.execute(
                    "UPDATE rooms SET purpose = ? WHERE id = ? AND (purpose IS NULL OR purpose = '')",
                    (purpose, room),
                )
        info = con.execute(
            "SELECT id, created_at, purpose, project FROM rooms WHERE id = ?", (room,)
        ).fetchone()
        member = _touch_member(con, room, author, session, takeover)
        # Joining is a fresh session start: a retire request left over from a
        # busy or crashed previous session is obsolete.
        con.execute(
            "UPDATE members SET retire_requested_at = NULL WHERE room = ? AND author = ?",
            (room, author),
        )
        room_project = info["project"]
        return {
            "created": created,
            "room": dict(info),
            "project": room_project,
            "session": member.get("session"),
            "stats": _room_stats(con, room),
            "unread": _unread(con, room, author, member["cursor"]),
            "claims": len(_active_claims(con, room_project)),
        }

    facts = _write(work)
    stats = facts["stats"]
    info = facts["room"]
    joined = "room created" if facts["created"] else "room already existed (join is idempotent)"
    lines = [
        f"room {room} — purpose: {info.get('purpose') or '(none)'}",
        f"project: {facts['project']}",
        f"session: {facts['session'] or 'none (legacy sessionless)'}",
        f"created {_clock(info['created_at'])} | messages {stats['messages']} "
        f"| authors {stats['authors']} | open asks {stats['asks']} | claims {facts['claims']} "
        f"| seq {stats['seq']}",
        f"joined as {author} — {joined}",
    ]
    if facts["unread"]:
        lines.append(f"{facts['unread']} unread for {author}: call board_inbox to catch up")
    lines.append(f"since: {stats['seq']}")
    text = "\n".join(lines)
    payload = {
        "room": room,
        "project": facts["project"],
        "session": facts["session"],
        "purpose": info.get("purpose"),
        "created_at": info["created_at"],
        "created": facts["created"],
        "messages": stats["messages"],
        "authors": stats["authors"],
        "open_asks": stats["asks"],
        "claims": facts["claims"],
        "unread": facts["unread"],
        "seq": stats["seq"],
    }
    return text, payload


def board_post(args: dict) -> str:
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    kind = _kind_arg(args)
    body = _body_arg(args)
    if kind == "status":
        body = _normalise_status_body(author, body)
    refs = _refs_arg(args)
    body, refs = _attach_oversized_body(body, refs, kind)
    reply_raw = args.get("reply_to")
    reply_to = None if reply_raw is None or reply_raw == "" else _int_arg(args, "reply_to", minimum=1)
    to = _optional_author(args, "to")
    session = _session_arg(args)
    takeover = _bool_arg(args, "takeover")

    def work(con: sqlite3.Connection) -> dict:
        member = _touch_member(con, room, author, session, takeover)
        if kind == "status":
            # Any status post clears a pending retire request: an idle.py
            # listener clears it by posting offline, and a woken agent clears
            # it by posting busy or online again.
            con.execute(
                "UPDATE members SET retire_requested_at = NULL WHERE room = ? AND author = ?",
                (room, author),
            )
            state = _status_state(body)
            if state:
                previous = con.execute(
                    "SELECT seq, author, kind, body FROM messages WHERE room = ? ORDER BY seq DESC LIMIT 1",
                    (room,),
                ).fetchone()
                if (
                    previous is not None
                    and previous["author"] == author
                    and previous["kind"] == "status"
                    and _status_state(previous["body"]) == state
                ):
                    # The room already ends with this author in this state (for
                    # example idle.py posts offline, then the agent posts offline
                    # again). Do not add a second status line.
                    released = (
                        _release_author_claims(con, _project_for_room(con, room), author)
                        if state == "offline"
                        else []
                    )
                    return {
                        "seq": int(previous["seq"]),
                        "unread": _unread(con, room, author, member["cursor"]),
                        "released_claims": released,
                        "deduped": True,
                    }
        reply_row = None
        if reply_to is not None:
            reply_row = con.execute(
                "SELECT room, kind, claimed_by FROM messages WHERE seq = ?", (reply_to,)
            ).fetchone()
            if reply_row is None:
                raise BoardError(f"reply_to {reply_to}: no message with that seq")
            if reply_row["room"] != room:
                raise BoardError(
                    f"reply_to {reply_to} is in room {reply_row['room']}, not {room}; post the reply there"
                )
        cur = con.execute(
            "INSERT INTO messages (room, author, kind, body, refs, reply_to, to_author, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (room, author, kind, body, refs, reply_to, to, _now_iso()),
        )
        seq_value = int(cur.lastrowid)
        released_claims: list[str] = []
        project = _project_for_room(con, room)
        if kind == "status" and body.strip().lower() == "offline":
            released_claims = _release_author_claims(con, project, author)
        elif kind == "answer" and reply_row is not None and reply_row["kind"] == "task":
            owners = [reply_row["claimed_by"]] if reply_row["claimed_by"] else []
            if author not in owners:
                owners.append(author)
            released: set[str] = set()
            for owner in owners:
                released.update(_release_author_claims(con, project, owner))
            released_claims = sorted(released)
        return {
            "seq": seq_value,
            "unread": _unread(con, room, author, member["cursor"]),
            "released_claims": released_claims,
        }

    facts = _write(work)
    seq = facts["seq"]
    if facts.get("deduped"):
        text = f"status is already current in {room} as {author} ([{seq}]); skipped duplicate"
    else:
        text = f"posted [{seq}] {kind} in {room} as {author}" + (f" to {to}" if to else "")
    if facts["unread"]:
        text += f"\n{facts['unread']} unread for {author}: call board_inbox before you finish"
    released_claims = facts.get("released_claims") or []
    if released_claims:
        text += f"\nreleased {len(released_claims)} file claim(s): " + ", ".join(released_claims)
    reminder = _idle_reminder(room, author)
    if reminder:
        text += "\n" + reminder
    payload = {
        "seq": seq,
        "room": room,
        "author": author,
        "kind": kind,
        "reply_to": reply_to,
        "to": to,
        "unread": facts["unread"],
        "released_claims": released_claims,
        "deduped": bool(facts.get("deduped")),
    }
    return text, payload


def _read_rows(room: str, since: int, limit: int, filters: dict | None = None) -> list[dict]:
    where, params = ["room = ?", "seq > ?"], [room, since]
    for column, value in (filters or {}).items():
        if value is not None:
            where.append(f"{column} = ?")
            params.append(value)

    def work(con: sqlite3.Connection):
        rows = con.execute(
            f"SELECT * FROM messages WHERE {' AND '.join(where)} ORDER BY seq LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    return _read(work) or []


def _read_text(room: str, since: int, limit: int, filters: dict | None = None) -> tuple[str, dict]:
    rows = _read_rows(room, since, limit + 1, filters)
    more = len(rows) > limit
    rows = rows[:limit]
    payload = {
        "room": room,
        "since": since,
        "next_since": rows[-1]["seq"] if rows else since,
        "more": more,
        "messages": [_message_payload(row) for row in rows],
    }
    if not rows:
        body = f"no messages after {since} in {room}"
        return f"{body}\nnext_since: {since}", payload
    next_since = payload["next_since"]
    lines = [_render(row) for row in rows]
    if more:
        lines.append(f"(stopped at limit {limit}; pass since={next_since} to continue)")
    lines.append(f"next_since: {next_since}")
    return "\n".join(lines), payload


def board_read(args: dict) -> tuple[str, dict]:
    room = _normalise_room(args.get("room"))
    _read(lambda con: _check_caller_room_read(con, room))
    limit = _int_arg(args, "limit", 50, minimum=1, maximum=200)
    full = _bool_arg(args, "full")
    seq_raw = args.get("seq")

    if seq_raw is not None and seq_raw != "":
        seq = _int_arg(args, "seq", minimum=1)

        def work(con: sqlite3.Connection):
            row = con.execute(
                "SELECT * FROM messages WHERE room = ? AND seq = ?", (room, seq)
            ).fetchone()
            return dict(row) if row else None

        row = _read(work)
        if row is None:
            raise BoardError(f"seq {seq}: no message {seq} in {room}")
        text = _render(row, full=True) if full else _render(row)
        payload = {"room": room, "since": seq, "next_since": seq, "messages": [_message_payload(row)]}
        return text, payload

    since = _int_arg(args, "since", 0, minimum=0)
    filters = {
        "kind": _optional_kind(args),
        "author": _optional_author(args, "author"),
        "to_author": _optional_author(args, "to"),
    }
    return _read_text(room, since, limit, filters)


def board_wait(args: dict) -> tuple[str, dict]:
    room = _normalise_room(args.get("room"))
    _read(lambda con: _check_caller_room_read(con, room))
    if args.get("since") is None or args.get("since") == "":
        raise BoardError("since is required: pass the seq you last read (0 to wait for the first post)")
    since = _int_arg(args, "since", minimum=0)
    timeout_s = _int_arg(args, "timeout_s", 30, minimum=0, maximum=270)
    me = _optional_author(args, "author")

    deadline = time.monotonic() + timeout_s
    while True:
        # each poll is its own short read: no transaction is held while sleeping
        rows = _read_rows(room, since, 200)
        shown = [row for row in rows if me is None or row["author"] != me]
        if shown:
            payload = {
                "room": room,
                "since": since,
                "next_since": rows[-1]["seq"],
                "timed_out": False,
                "messages": [_message_payload(row) for row in shown],
            }
            lines = [_render(row) for row in shown]
            lines.append(f"next_since: {payload['next_since']}")
            return "\n".join(lines), payload
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            text = f"no new messages in {room} after {since} (waited {timeout_s}s)\nnext_since: {since}"
            return text, {"room": room, "since": since, "next_since": since, "timed_out": True, "messages": []}
        time.sleep(min(0.25, remaining))


def board_asks(args: dict) -> tuple[str, dict]:
    room = _normalise_room(args.get("room"))
    _read(lambda con: _check_caller_room_read(con, room))
    to = _optional_author(args, "to")

    def work(con: sqlite3.Connection):
        if to is not None:
            return _open_asks_for(con, room, to)
        rows = con.execute(
            f"SELECT m.* FROM messages m WHERE {OPEN_ASKS_WHERE} ORDER BY m.seq", (room,)
        ).fetchall()
        return [dict(row) for row in rows]

    rows = _read(work) or []
    payload = {
        "room": room,
        "to": to,
        "total": len(rows),
        "asks": [_message_payload(row) for row in rows],
    }
    scope = f"{room} for {to}" if to else room
    if not rows:
        return f"no open questions in {scope}", payload
    lines = [f"open questions in {scope}: {len(rows)}"]
    for row in rows:
        lines.append(_render(row) + f" (age {_age(row['created_at'])})")
    return "\n".join(lines), payload


def board_tasks(args: dict) -> tuple[str, dict]:
    room = _normalise_room(args.get("room"))
    _read(lambda con: _check_caller_room_read(con, room))
    claimed_by = _optional_author(args, "claimed_by")
    unclaimed = _bool_arg(args, "unclaimed")

    def work(con: sqlite3.Connection):
        rows = _open_tasks(con, room)
        if claimed_by is not None:
            rows = [row for row in rows if row.get("claimed_by") == claimed_by]
        if unclaimed:
            rows = [row for row in rows if not row.get("claimed_by")]
        return rows

    rows = _read(work) or []
    payload = {
        "room": room,
        "claimed_by": claimed_by,
        "unclaimed": unclaimed,
        "total": len(rows),
        "tasks": [_message_payload(row) for row in rows],
    }
    if not rows:
        return f"no open tasks in {room}", payload
    lines = [f"open tasks in {room}: {len(rows)}"]
    for row in rows:
        owner = row.get("claimed_by")
        suffix = f", claimed by {owner}" if owner else ", unclaimed"
        lines.append(_render(row) + f" (age {_age(row['created_at'])}{suffix})")
        lines.extend(_todo_lines(row))
    return "\n".join(lines), payload


def board_claim_task(args: dict) -> tuple[str, dict]:
    """Claim an open kind=task message: one owner per task, so work is clearly owned."""
    room = _normalise_room(args.get("room"))
    seq = _int_arg(args, "seq", minimum=1)
    author = _normalise_author(args.get("author"))
    session = _session_arg(args)
    takeover = _bool_arg(args, "takeover")
    todos_arg = args.get("todos")
    todos = _normalise_todos(todos_arg) if todos_arg is not None else None
    percent = _percent_arg(args)

    def work(con: sqlite3.Connection) -> dict:
        _touch_member(con, room, author, session, takeover)
        row = _task_row(con, room, seq)
        holder = row.get("claimed_by")
        if holder and holder != author:
            raise BoardError(
                f"task [{seq}] in {room} is already claimed by {holder}; "
                "ask them to release it or pick another task"
            )
        if holder == author:
            if todos is None and percent is None:
                return {"row": row, "already": True, "progress": False}
            new_todos = todos if todos is not None else _todos_data(row.get("task_todos"))
            if percent is not None:
                new_percent = percent
            elif todos is not None:
                new_percent = _percent_from_todos(new_todos)
            else:
                new_percent = row.get("task_percent")
            con.execute(
                "UPDATE messages SET task_todos = ?, task_percent = ?, task_progress_at = ? "
                "WHERE room = ? AND seq = ?",
                (_todos_json(new_todos), new_percent, _now_iso(), room, seq),
            )
            updated = con.execute("SELECT * FROM messages WHERE seq = ?", (seq,)).fetchone()
            return {"row": dict(updated), "already": True, "progress": True}
        stamp = _now_iso()
        new_todos = todos or []
        new_percent = percent if percent is not None else _percent_from_todos(new_todos)
        con.execute(
            "UPDATE messages SET claimed_by = ?, claimed_at = ?, task_todos = ?, "
            "task_percent = ?, task_progress_at = ? WHERE room = ? AND seq = ?",
            (
                author,
                stamp,
                _todos_json(new_todos),
                new_percent,
                stamp if (new_todos or new_percent is not None) else None,
                room,
                seq,
            ),
        )
        updated = con.execute("SELECT * FROM messages WHERE seq = ?", (seq,)).fetchone()
        return {"row": dict(updated), "already": False, "progress": True}

    facts = _write(work)
    row = facts["row"]
    payload = {
        "room": room,
        "seq": seq,
        "claimed": True,
        "claimed_by": row.get("claimed_by"),
        "claimed_at": row.get("claimed_at"),
        "todos": _todos_data(row.get("task_todos")),
        "percent": row.get("task_percent"),
        "progress_at": row.get("task_progress_at"),
        "task": _message_payload(row),
    }
    progress = _progress_summary(payload["todos"], payload["percent"])
    if facts["already"]:
        if facts.get("progress"):
            text = (
                f"task [{seq}] in {room} is already claimed by {author} "
                f"({_age(row.get('claimed_at'))} ago); progress: {progress or 'no todos, no percent'}"
            )
            todo_lines = _todo_lines(row)
            if todo_lines:
                text += "\n" + "\n".join(todo_lines)
        else:
            text = f"task [{seq}] in {room} is already claimed by {author} ({_age(row.get('claimed_at'))} ago)"
    else:
        text = (
            f"claimed task [{seq}] in {room} as {author}; "
            f"answer it with kind=answer reply_to={seq} when done"
        )
        if progress:
            todo_lines = _todo_lines(row)
            text += "\nreport progress with board_task_progress (done=[n], percent=0..100)"
            if todo_lines:
                text += "\n" + "\n".join(todo_lines)
    return text, payload


def board_task_progress(args: dict) -> tuple[str, dict]:
    """Update the holder's todo checklist and percent done on a claimed task."""
    room = _normalise_room(args.get("room"))
    seq = _int_arg(args, "seq", minimum=1)
    author = _normalise_author(args.get("author"))
    session = _session_arg(args)
    takeover = _bool_arg(args, "takeover")
    has_todos = args.get("todos") is not None
    has_add = args.get("add") is not None
    has_done = args.get("done") is not None
    has_undone = args.get("undone") is not None
    percent = _percent_arg(args)
    replace = _normalise_todos(args.get("todos")) if has_todos else None
    add = _normalise_todos(args.get("add"), "add") if has_add else []
    if not (has_todos or has_add or has_done or has_undone or percent is not None):
        raise BoardError("nothing to update: pass todos, add, done, undone or percent")

    def work(con: sqlite3.Connection) -> dict:
        _touch_member(con, room, author, session, takeover)
        row = _task_row(con, room, seq)
        holder = row.get("claimed_by")
        if not holder:
            raise BoardError(
                f"task [{seq}] in {room} is not claimed; claim it with board_claim_task first"
            )
        if holder != author:
            raise BoardError(
                f"task [{seq}] in {room} is claimed by {holder}, not {author}; "
                "only the holder can report progress"
            )
        todos = [dict(todo) for todo in _todos_data(row.get("task_todos"))]
        if replace is not None:
            todos = [dict(todo) for todo in replace]
        if add:
            if len(todos) + len(add) > TODO_MAX_ITEMS:
                raise BoardError(f"todos: the limit is {TODO_MAX_ITEMS} items")
            todos.extend(dict(todo) for todo in add)
        for number in _todo_indexes(args.get("done"), "done", len(todos)):
            todos[number - 1]["done"] = True
        for number in _todo_indexes(args.get("undone"), "undone", len(todos)):
            todos[number - 1]["done"] = False
        if percent is not None:
            new_percent = percent
        elif has_todos or has_done or has_undone:
            new_percent = _percent_from_todos(todos)
        else:
            new_percent = row.get("task_percent")
        con.execute(
            "UPDATE messages SET task_todos = ?, task_percent = ?, task_progress_at = ? "
            "WHERE room = ? AND seq = ?",
            (_todos_json(todos), new_percent, _now_iso(), room, seq),
        )
        updated = con.execute("SELECT * FROM messages WHERE seq = ?", (seq,)).fetchone()
        return {"row": dict(updated)}

    facts = _write(work)
    row = facts["row"]
    payload = {
        "room": room,
        "seq": seq,
        "updated": True,
        "claimed_by": row.get("claimed_by"),
        "todos": _todos_data(row.get("task_todos")),
        "percent": row.get("task_percent"),
        "progress_at": row.get("task_progress_at"),
        "task": _message_payload(row),
    }
    summary = _progress_summary(payload["todos"], payload["percent"]) or "no progress recorded"
    lines = [f"task [{seq}] in {room} ({row.get('claimed_by')}): {summary}"]
    lines.extend(_todo_lines(row))
    return "\n".join(lines), payload


def board_release_task(args: dict) -> tuple[str, dict]:
    """Release a task claim: the claimant or the human can free the task again."""
    room = _normalise_room(args.get("room"))
    seq = _int_arg(args, "seq", minimum=1)
    author = _normalise_author(args.get("author"))
    session = _session_arg(args)
    takeover = _bool_arg(args, "takeover")

    def work(con: sqlite3.Connection) -> dict:
        _touch_member(con, room, author, session, takeover)
        row = _task_row(con, room, seq)
        holder = row.get("claimed_by")
        if not holder:
            return {"row": row, "released": False, "previous": None, "released_claims": []}
        if holder != author and author != "human":
            raise BoardError(
                f"task [{seq}] in {room} is claimed by {holder}, not {author}; "
                "ask them to release it"
            )
        con.execute(
            "UPDATE messages SET claimed_by = NULL, claimed_at = NULL, task_todos = NULL, "
            "task_percent = NULL, task_progress_at = NULL WHERE room = ? AND seq = ?",
            (room, seq),
        )
        updated = con.execute("SELECT * FROM messages WHERE seq = ?", (seq,)).fetchone()
        released_claims = _release_author_claims(con, _project_for_room(con, room), holder)
        return {
            "row": dict(updated),
            "released": True,
            "previous": holder,
            "released_claims": released_claims,
        }

    facts = _write(work)
    row = facts["row"]
    released_claims = facts.get("released_claims") or []
    payload = {
        "room": room,
        "seq": seq,
        "released": facts["released"],
        "claimed_by": row.get("claimed_by"),
        "claimed_at": row.get("claimed_at"),
        "task": _message_payload(row),
        "released_claims": released_claims,
    }
    if not facts["released"]:
        text = f"task [{seq}] in {room} is not claimed"
    elif facts["previous"] != author:
        text = f"released task [{seq}] in {room} (was claimed by {facts['previous']})"
    else:
        text = f"released task [{seq}] in {room} as {author}"
    if released_claims:
        text += f"\nreleased {len(released_claims)} file claim(s): " + ", ".join(released_claims)
    return text, payload


def board_unmark_task(args: dict) -> tuple[str, dict]:
    """The human or the project's master agent reopens a done task (removes Done)."""
    room = _normalise_room(args.get("room"))
    seq = _int_arg(args, "seq", minimum=1)
    author = _normalise_author(args.get("author"))
    session = _session_arg(args)
    trusted = args.get("_webui_human") is True

    def work(con: sqlite3.Connection) -> dict:
        if not _can_delete_any_message(con, room, author):
            raise BoardError("only the human or the project's master agent can unmark a task")
        row = _task_row(con, room, seq)
        _touch_member(con, room, author, session, takeover=trusted and author == "human")
        previous = int(row.get("reopened_seq") or 0)
        answer = con.execute(
            "SELECT 1 FROM messages WHERE room = ? AND reply_to = ? AND kind = 'answer' "
            "AND seq > ?",
            (room, seq, previous),
        ).fetchone()
        if answer is None:
            return {"row": row, "was_done": False}
        latest = con.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM messages WHERE room = ?", (room,)
        ).fetchone()[0]
        con.execute(
            "UPDATE messages SET reopened_seq = ?, claimed_by = NULL, claimed_at = NULL, "
            "task_todos = NULL, task_percent = NULL, task_progress_at = NULL "
            "WHERE room = ? AND seq = ?",
            (int(latest), room, seq),
        )
        updated = con.execute("SELECT * FROM messages WHERE seq = ?", (seq,)).fetchone()
        return {"row": dict(updated), "was_done": True}

    facts = _write(work)
    row = facts["row"]
    payload = {
        "room": room,
        "seq": seq,
        "unmarked": facts["was_done"],
        "task": _message_payload(row),
    }
    if not facts["was_done"]:
        text = f"task [{seq}] in {room} is already open"
    else:
        text = f"unmarked task [{seq}] in {room} as {author}; it is open again"
    return text, payload


def board_roster(args: dict) -> tuple[str, dict]:
    room = _normalise_room(args.get("room"))

    def work(con: sqlite3.Connection):
        authors: dict[str, dict] = {}
        for row in con.execute(
            "SELECT author, MAX(seq) AS seq, MAX(created_at) AS seen_at "
            "FROM messages WHERE room = ? GROUP BY author",
            (room,),
        ):
            authors[row["author"]] = {**dict(row), "cursor": None}
        for row in con.execute(
            "SELECT author, seen_at, cursor, session, retire_requested_at, idle_token, idle_seen_at, "
            "idle_since, presence FROM members WHERE room = ?",
            (room,),
        ):
            entry = authors.setdefault(row["author"], {"author": row["author"], "seq": None, "seen_at": None})
            entry["cursor"] = row["cursor"]
            entry["session"] = row["session"]
            entry["session_seen_at"] = row["seen_at"]
            entry["retire_requested_at"] = row["retire_requested_at"]
            entry["idle_token"] = row["idle_token"]
            entry["idle_seen_at"] = row["idle_seen_at"]
            entry["idle_since"] = row["idle_since"]
            entry["presence"] = row["presence"]
            if entry["seen_at"] is None or (row["seen_at"] or "") > entry["seen_at"]:
                entry["seen_at"] = row["seen_at"]
        owned_map: dict[str, dict] = {}
        unlinked_owned: set[str] = set()
        room_project_row = con.execute(
            "SELECT project FROM rooms WHERE id = ?", (room,)
        ).fetchone()
        room_project = room_project_row["project"] if room_project_row is not None else ""
        for row in con.execute(
            "SELECT handle, project, room, role, provider, model, state, stop_reason, "
            "created_at, last_run_at FROM owned_agents WHERE state != 'retired'"
        ):
            info = dict(row)
            handle = info["handle"]
            if str(info.get("role") or "").strip().lower() == "master":
                # Masters see all project rooms, so they are listed in each one.
                if info.get("project") == room_project:
                    owned_map[handle] = info
                continue
            if room in _owned_linked_rooms(con, info):
                owned_map[handle] = info
            else:
                unlinked_owned.add(handle)
        removed = {
            row["author"]
            for row in con.execute(
                "SELECT author FROM room_removed_agents WHERE room = ?", (room,)
            )
        }
        starred = {
            row["author"]
            for row in con.execute(
                "SELECT author FROM room_starred_agents WHERE room = ?", (room,)
            )
        }
        # Retired owned agents keep their old messages and member rows, but
        # they are no longer connected agents in any room roster.
        retired_owned = {
            row["handle"]
            for row in con.execute(
                "SELECT handle FROM owned_agents WHERE state = 'retired'"
            )
        }
        for author_name in removed | retired_owned | unlinked_owned | {SYSTEM_AUTHOR}:
            authors.pop(author_name, None)
        # Owned agents are listed even before their first post, and their state
        # comes from the master service row rather than idle.py presence.
        for handle, info in owned_map.items():
            if handle in removed:
                continue
            entry = authors.setdefault(
                handle, {"author": handle, "seq": None, "seen_at": None, "cursor": None}
            )
            entry["owned_info"] = info
            if not entry.get("seen_at"):
                entry["seen_at"] = info.get("last_run_at") or info.get("created_at")
        statuses: dict[str, str] = {}
        for row in con.execute(
            "SELECT author, body FROM messages WHERE room = ? AND kind = 'status' ORDER BY seq DESC",
            (room,),
        ):
            statuses.setdefault(row["author"], row["body"])
        cutoff = _session_cutoff()
        lease_cutoff = _now_iso(-SESSION_LEASE_S)
        idle_cutoff = _now_iso(-IDLE_PRESENCE_LEASE_S)
        room_row = con.execute(
            "SELECT idle_timeout_s FROM rooms WHERE id = ?", (room,)
        ).fetchone()
        raw_timeout = room_row["idle_timeout_s"] if room_row is not None else None
        idle_timeout_s = IDLE_TIMEOUT_DEFAULT if raw_timeout is None else int(raw_timeout)
        out = []
        for entry in authors.values():
            status_text = statuses.get(entry["author"])
            entry["status"] = status_text
            entry["starred"] = entry["author"] in starred
            session = entry.get("session")
            seen = entry.get("session_seen_at")
            entry["session"] = session
            entry["session_state"] = _session_state(session, seen, cutoff)
            entry["session_live"] = entry["session_state"] == "live"
            idle_live = _idle_live(entry.get("idle_token"), entry.get("idle_seen_at"), idle_cutoff)
            entry["idle_live"] = idle_live
            owned_info = entry.get("owned_info")
            if entry["author"] == "human":
                # The human's browser tab reports presence: online only while
                # the board tab is visible and focused, offline on hidden/blur.
                entry["owned"] = False
                entry["online"] = bool(entry.get("presence") == "online" and entry["session_live"])
                entry["busy"] = False
            elif owned_info:
                owned_state = str(owned_info.get("state") or "stopped")
                entry["owned"] = True
                entry["owned_state"] = owned_state
                entry["owned_provider"] = owned_info.get("provider")
                entry["owned_model"] = owned_info.get("model")
                entry["owned_role"] = owned_info.get("role")
                entry["owned_stop_reason"] = owned_info.get("stop_reason")
                # Owned agents do not run idle.py; they are online whenever the
                # master service can wake them (idle or running).
                if owned_state == "running":
                    entry["online"] = True
                    entry["busy"] = True
                elif owned_state == "idle":
                    entry["online"] = True
                    entry["busy"] = False
                else:
                    entry["online"] = False
                    entry["busy"] = False
            else:
                entry["owned"] = False
                label = _status_state(status_text)
                fresh_seen = bool(entry.get("seen_at")) and entry["seen_at"] > lease_cutoff
                fresh_online = entry["session_live"] if session else fresh_seen
                if entry.get("retire_requested_at"):
                    # A retire request stops the agent at once: count it offline
                    # even when it was busy (its turn may never end) or its
                    # client/idle.py has not answered yet.
                    entry["online"] = False
                    entry["busy"] = False
                elif label == "busy":
                    entry["online"] = fresh_online
                    entry["busy"] = entry["online"]
                elif label == "online":
                    # Online requires a live client/idle.py listener, not just
                    # a status message or an active MCP session.
                    entry["online"] = idle_live
                    entry["busy"] = False
                elif label == "offline":
                    entry["online"] = False
                    entry["busy"] = False
                else:
                    entry["online"] = idle_live
                    entry["busy"] = False
            entry["state"] = (
                "busy" if entry["busy"] else ("online" if entry["online"] else "offline")
            )
            entry["idle_timeout_s"] = idle_timeout_s
            remaining = None
            if (
                idle_live
                and not entry.get("owned")
                and entry["author"] != "human"
                and idle_timeout_s > 0
                and entry.get("idle_since")
            ):
                since_dt = _parse_stamp(entry["idle_since"])
                if since_dt is not None:
                    left = idle_timeout_s - (datetime.now(timezone.utc) - since_dt).total_seconds()
                    remaining = max(0, int(left))
            entry["idle_remaining_s"] = remaining
            entry["unread"] = (
                _unread(con, room, entry["author"], entry["cursor"]) if entry["cursor"] is not None else None
            )
            out.append(entry)
        out.sort(key=lambda e: (e["seen_at"] or ""), reverse=True)
        project = _project_for_room(con, room)
        return out, _active_claims(con, project) if project else []

    authors, claims = _read(work) or ([], [])
    if not authors:
        return f"no authors yet in {room}", {"room": room, "roster": [], "claims": []}
    lines = [f"{room}: {len(authors)} author(s)"]
    roster = []
    for row in authors:
        roster.append(
            {
                "author": row["author"],
                "seq": row["seq"],
                "seen_at": row["seen_at"],
                "status": row["status"],
                "online": bool(row.get("online")),
                "busy": bool(row.get("busy")),
                "state": row.get("state") or ("online" if row.get("online") else "offline"),
                "unread": row["unread"],
                "session": row.get("session"),
                "session_state": row.get("session_state", "none"),
                "session_live": bool(row.get("session_live")),
                "idle_live": bool(row.get("idle_live")),
                "idle_since": row.get("idle_since"),
                "idle_timeout_s": row.get("idle_timeout_s"),
                "idle_remaining_s": row.get("idle_remaining_s"),
                "presence": row.get("presence"),
                "owned": bool(row.get("owned")),
                "owned_state": row.get("owned_state"),
                "owned_provider": row.get("owned_provider"),
                "owned_model": row.get("owned_model"),
                "owned_role": row.get("owned_role"),
                "owned_stop_reason": row.get("owned_stop_reason"),
                "starred": bool(row.get("starred")),
                "retire_requested": bool(row.get("retire_requested_at")),
                "retire_requested_at": row.get("retire_requested_at"),
            }
        )
        shown = " ".join((row["status"] or "").split())[:160] or "(no status message)"
        posted = f"seq {row['seq']}" if row["seq"] is not None else "no posts"
        unread = f" unread {row['unread']}" if row["unread"] else ""
        session_state = row.get("session_state", "none")
        online_label = row.get("state") or ("online" if row.get("online") else "offline")
        retiring = "  [retire requested]" if row.get("retire_requested_at") else ""
        lines.append(
            f"{row['author']:<24} {posted} at {_clock(row['seen_at'])}{unread}  "
            f"session {session_state}  {online_label}  status: {shown}{retiring}"
        )
    if claims:
        lines.append(f"claims: {len(claims)}")
        lines.extend("  " + _claim_line(row) for row in claims)
    payload = {"room": room, "roster": roster, "claims": [_claim_payload(row) for row in claims]}
    return "\n".join(lines), payload


def _project_inbox(
    project: str,
    room_hint: str | None,
    author: str,
    limit: int,
    peek: bool,
    session: str | None = None,
    takeover: bool = False,
) -> tuple[str, dict]:
    """One inbox across every room of a project; cursors stay per room in members."""

    def work(con: sqlite3.Connection):
        project_row = con.execute(
            "SELECT 1 FROM projects WHERE id = ?", (project,)
        ).fetchone()
        if project_row is None:
            raise BoardError(f"project {project} does not exist; create it first")
        room_ids = [
            row["id"]
            for row in con.execute("SELECT id FROM rooms WHERE project = ? ORDER BY id", (project,))
        ]
        if room_hint is not None and room_hint not in room_ids:
            other = con.execute("SELECT project FROM rooms WHERE id = ?", (room_hint,)).fetchone()
            if other is not None:
                raise BoardError(
                    f"room {room_hint} is in project {other['project']}, not {project}"
                )
            raise BoardError(
                f'room {room_hint} does not exist; create it with board_join(room="{room_hint}", project="{project}")'
            )
        if author != "human":
            owned = _owned_agent_access(con, author)
            if owned is not None and owned["state"] == "retired":
                owned = None
            if owned is not None:
                if str(owned["role"] or "").strip().lower() != "master":
                    linked = _owned_linked_rooms(con, {"handle": author, **owned})
                    if room_hint is not None and room_hint in room_ids and room_hint not in linked:
                        raise BoardError(
                            f'owned agent "{author}" has no access to room {room_hint}; link the room in the swarm panel'
                        )
                    room_ids = [rid for rid in room_ids if rid in linked]
                    if not room_ids:
                        raise BoardError(
                            f'owned agent "{author}" has no linked rooms in project {project}; link rooms in the swarm panel'
                        )
            elif not _owned_handle_known(con, author):
                linked = _external_linked_rooms(con, project, author)
                if linked is not None:
                    if room_hint is not None and room_hint not in linked:
                        raise BoardError(
                            f'author "{author}" has no access to room {room_hint}; ask the human to link it in the swarm panel'
                        )
                    room_ids = [rid for rid in room_ids if rid in linked]
                    if not room_ids:
                        raise BoardError(
                            f'author "{author}" has no linked rooms in project {project}; ask the human to link rooms in the swarm panel'
                        )

        remaining = limit
        more = False
        messages = []
        cursors = []
        groups = []
        for rid in room_ids:
            member = _touch_member(con, rid, author, session, takeover)
            cursor = member["cursor"]
            room_rows = []
            new_cursor = cursor
            if remaining > 0:
                rows = [
                    dict(row)
                    for row in con.execute(
                        "SELECT * FROM messages WHERE room = ? AND seq > ? ORDER BY seq LIMIT ?",
                        (rid, cursor, remaining + 1),
                    )
                ]
                if len(rows) > remaining:
                    more = True
                    rows = rows[:remaining]
                if rows:
                    new_cursor = rows[-1]["seq"]
                    if not peek:
                        con.execute(
                            "UPDATE members SET cursor = ? WHERE room = ? AND author = ?",
                            (new_cursor, rid, author),
                        )
                    remaining -= len(rows)
                room_rows = [row for row in rows if row["author"] != author]
            else:
                extra = con.execute(
                    "SELECT 1 FROM messages WHERE room = ? AND seq > ? LIMIT 1", (rid, cursor)
                ).fetchone()
                if extra is not None:
                    more = True
            for row in room_rows:
                messages.append(row)
            cursors.append(
                {"room": rid, "cursor": new_cursor, "previous_cursor": cursor, "new": len(room_rows)}
            )
            if room_rows:
                groups.append({"room": rid, "messages": room_rows})
        active = _active_claims(con, project)
        return {
            "project": project,
            "more": more,
            "messages": messages,
            "groups": groups,
            "cursors": cursors,
            "asks": _open_asks_for_project(con, project, author),
            "tasks": _open_tasks_for_project(con, project),
            "claims": [row for row in active if row["author"] != author],
            "mine": [row for row in active if row["author"] == author],
        }

    facts = _write(work)
    messages = facts["messages"]
    head = f"{len(messages)} new" if messages else "nothing new"
    detail = f"{len(facts['cursors'])} room(s)"
    if peek:
        detail += ", peek: not advanced"
    lines = [f"inbox for {author} in project {project}: {head} ({detail})"]
    for group in facts["groups"]:
        lines.append(f"#{group['room']}")
        lines.extend(_render(row) for row in group["messages"])
    if facts["more"]:
        lines.append("(more waiting: call board_inbox again)")
    if facts["asks"]:
        lines.append(f"open asks for you: {len(facts['asks'])}")
        lines.extend(
            _render(row, room=True) + f" (age {_age(row['created_at'])}) " for row in facts["asks"]
        )
    if facts["tasks"]:
        lines.append(f"open tasks: {len(facts['tasks'])}")
        for row in facts["tasks"]:
            lines.append(
                _render(row, room=True)
                + f" (age {_age(row['created_at'])}{'' if row.get('claimed_by') else ', unclaimed'})"
            )
            lines.extend(_todo_lines(row))
    if facts["claims"]:
        lines.append("claimed by others (do not edit without asking):")
        lines.extend("  " + _claim_line(row) for row in facts["claims"])
    if facts["mine"]:
        lines.append("your claims: " + ", ".join(_claim_line(row) for row in facts["mine"]))
    cursors = [
        {"room": item["room"], "cursor": item["cursor"], "previous_cursor": item["previous_cursor"]}
        for item in facts["cursors"]
    ]
    payload = {
        "project": project,
        "room": room_hint,
        "author": author,
        "cursor": max((item["cursor"] for item in cursors), default=0),
        "previous_cursor": max((item["previous_cursor"] for item in cursors), default=0),
        "peek": peek,
        "more": facts["more"],
        "rooms": cursors,
        "messages": [_message_payload(row) for row in messages],
        "asks": [_message_payload(row) for row in facts["asks"]],
        "tasks": [_message_payload(row) for row in facts["tasks"]],
        "claims": [_claim_payload(row) for row in facts["claims"]],
        "my_claims": [_claim_payload(row) for row in facts["mine"]],
    }
    return "\n".join(lines), payload


def board_inbox(args: dict) -> tuple[str, dict]:
    """What this author has not seen yet, then asks addressed to them and others' claims.

    Pass room= for one room, or project= for one inbox across every room in a project
    (per-room cursors stay in the members table). Own posts are skipped but consumed.
    """
    raw_project = args.get("project")
    project = None
    if raw_project is not None and not (isinstance(raw_project, str) and not raw_project.strip()):
        project = _normalise_project(raw_project)
    raw_room = args.get("room")
    room = None
    if raw_room is not None and not (isinstance(raw_room, str) and not raw_room.strip()):
        room = _normalise_room(raw_room)
    if project is None and room is None:
        raise BoardError('room or project is required, e.g. room="browse-model" or project="agent-board"')
    author = _normalise_author(args.get("author"))
    limit = _int_arg(args, "limit", 50, minimum=1, maximum=200)
    peek = _bool_arg(args, "peek")
    session = _session_arg(args)
    takeover = _bool_arg(args, "takeover")
    if project is not None:
        return _project_inbox(project, room, author, limit, peek, session, takeover)

    def work(con: sqlite3.Connection):
        member = _touch_member(con, room, author, session, takeover)
        cursor = member["cursor"]
        rows = [
            dict(row)
            for row in con.execute(
                "SELECT * FROM messages WHERE room = ? AND seq > ? ORDER BY seq LIMIT ?",
                (room, cursor, limit + 1),
            )
        ]
        more = len(rows) > limit
        rows = rows[:limit]
        new_cursor = rows[-1]["seq"] if rows else cursor
        if not peek and new_cursor != cursor:
            con.execute(
                "UPDATE members SET cursor = ? WHERE room = ? AND author = ?",
                (new_cursor, room, author),
            )
        room_project = _project_for_room(con, room)
        active = _active_claims(con, room_project) if room_project else []
        claims = [row for row in active if row["author"] != author]
        mine = [row for row in active if row["author"] == author]
        return {
            "project": room_project,
            "cursor": cursor,
            "new_cursor": new_cursor,
            "more": more,
            "messages": [row for row in rows if row["author"] != author],
            "asks": _open_asks_for(con, room, author),
            "tasks": _open_tasks(con, room),
            "claims": claims,
            "mine": mine,
        }

    facts = _write(work)
    messages = facts["messages"]
    moved = f"cursor {facts['cursor']} -> {facts['new_cursor']}" if facts["new_cursor"] != facts["cursor"] else f"cursor {facts['cursor']}"
    if peek:
        moved += ", peek: not advanced"
    head = f"{len(messages)} new" if messages else "nothing new"
    lines = [f"inbox for {author} in {room}: {head} ({moved})"]
    lines.extend(_render(row) for row in messages)
    if facts["more"]:
        lines.append("(more waiting: call board_inbox again)")
    if facts["asks"]:
        lines.append(f"open asks for you: {len(facts['asks'])}")
        lines.extend(_render(row) + f" (age {_age(row['created_at'])}) " for row in facts["asks"])
    if facts["tasks"]:
        lines.append(f"open tasks: {len(facts['tasks'])}")
        for row in facts["tasks"]:
            lines.append(
                _render(row)
                + f" (age {_age(row['created_at'])}{'' if row.get('claimed_by') else ', unclaimed'})"
            )
            lines.extend(_todo_lines(row))
    if facts["claims"]:
        lines.append("claimed by others (do not edit without asking):")
        lines.extend("  " + _claim_line(row) for row in facts["claims"])
    if facts["mine"]:
        lines.append("your claims: " + ", ".join(_claim_line(row) for row in facts["mine"]))
    payload = {
        "room": room,
        "project": facts["project"],
        "author": author,
        "cursor": facts["new_cursor"],
        "previous_cursor": facts["cursor"],
        "peek": peek,
        "more": facts["more"],
        "messages": [_message_payload(row) for row in messages],
        "asks": [_message_payload(row) for row in facts["asks"]],
        "tasks": [_message_payload(row) for row in facts["tasks"]],
        "claims": [_claim_payload(row) for row in facts["claims"]],
        "my_claims": [_claim_payload(row) for row in facts["mine"]],
    }
    return "\n".join(lines), payload


def board_search(args: dict) -> tuple[str, dict]:
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        raise BoardError('query is required, e.g. "LIMIT probe"')
    terms = query.split()[:8]
    room_raw = args.get("room")
    room = _normalise_room(room_raw) if isinstance(room_raw, str) and room_raw.strip() else None
    kind = _optional_kind(args)
    author = _optional_author(args, "author")
    limit = _int_arg(args, "limit", 20, minimum=1, maximum=100)

    where, params = [], []
    for term in terms:
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("body LIKE ? ESCAPE '\\'")
        params.append(f"%{escaped}%")
    for column, value in (("room", room), ("kind", kind), ("author", author)):
        if value is not None:
            where.append(f"{column} = ?")
            params.append(value)

    def work(con: sqlite3.Connection):
        clause = list(where)
        values = list(params)
        if room is not None:
            _check_caller_room_read(con, room)
        else:
            caller, agent = _caller_owned_worker(con)
            if agent is not None:
                linked = _owned_linked_rooms(con, agent)
                if not linked:
                    raise BoardError(
                        f'owned agent "{caller}" has no linked rooms in this project; '
                        "link rooms in the swarm panel"
                    )
                clause.append("room IN (" + ",".join("?" for _ in linked) + ")")
                values.extend(linked)
        rows = con.execute(
            f"SELECT * FROM messages WHERE {' AND '.join(clause)} ORDER BY seq DESC LIMIT ?",
            (*values, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    rows = _read(work) or []
    scope = f"room {room}" if room else "all rooms"
    payload = {"query": query, "room": room, "total": len(rows), "messages": [_message_payload(r) for r in rows]}
    if not rows:
        return f"no matches for {query!r} in {scope}", payload
    lines = [f"{len(rows)} match(es) for {query!r} in {scope}, newest first:"]
    lines.extend(_render(row, room=room is None) for row in rows)
    return "\n".join(lines), payload


def board_claim(args: dict) -> tuple[str, dict]:
    """Advisory leases on paths: project-wide, all-or-nothing, overlapping paths conflict."""
    room, project_arg = _claim_scope(args)
    author = _normalise_author(args.get("author"))
    paths = _paths_arg(args, required=True)
    ttl = _int_arg(args, "ttl_s", CLAIM_TTL_DEFAULT, minimum=60, maximum=CLAIM_TTL_MAX)
    reason = args.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise BoardError("reason must be a string")
    reason = " ".join((reason or "").split())[:200] or None
    session = _session_arg(args)
    takeover = _bool_arg(args, "takeover")

    def work(con: sqlite3.Connection):
        project = _ensure_room_project(con, room, project_arg, author, session, takeover)
        now = _now_iso()
        con.execute("DELETE FROM claims WHERE project = ? AND expires_at <= ?", (project, now))
        held = [dict(row) for row in con.execute("SELECT * FROM claims WHERE project = ?", (project,))]
        conflicts = []
        for path in paths:
            for row in held:
                if row["author"] != author and _paths_overlap(path, row["path"]):
                    conflicts.append({"path": path, "held": row})
        if conflicts:
            return {"project": project, "granted": [], "conflicts": conflicts}
        expires = _now_iso(ttl)
        for path in paths:
            con.execute(
                "INSERT INTO claims (project, path, author, reason, claimed_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(project, path) DO UPDATE SET "
                "author = excluded.author, reason = excluded.reason, "
                "claimed_at = excluded.claimed_at, expires_at = excluded.expires_at",
                (project, path, author, reason, now, expires),
            )
        granted = [
            dict(row)
            for row in con.execute(
                f"SELECT * FROM claims WHERE project = ? AND path IN ({','.join('?' * len(paths))}) ORDER BY path",
                (project, *paths),
            )
        ]
        return {"project": project, "granted": granted, "conflicts": []}

    facts = _write(work)
    project = facts["project"]
    scope = room if room else f"project {project}"
    if facts["conflicts"]:
        lines = [f"claim refused, nothing claimed: {len(facts['conflicts'])} conflict(s) in {scope}"]
        for item in facts["conflicts"]:
            lines.append(f"  {item['path']} overlaps {_claim_line(item['held'])}")
        lines.append("ask the holder (board_post kind=ask to=<holder>) or work elsewhere")
        payload = {
            "room": room,
            "project": project,
            "granted": False,
            "claims": [],
            "conflicts": [{"path": c["path"], **_claim_payload(c["held"])} for c in facts["conflicts"]],
        }
        return "\n".join(lines), payload
    lines = [f"claimed {len(facts['granted'])} path(s) in {scope} as {author} for {ttl // 60}m:"]
    lines.extend("  " + _claim_line(row) for row in facts["granted"])
    lines.append("release it as soon as your edit is done; claim again only if you are still editing")
    payload = {
        "room": room,
        "project": project,
        "granted": True,
        "claims": [_claim_payload(row) for row in facts["granted"]],
        "conflicts": [],
    }
    return "\n".join(lines), payload


def board_release(args: dict) -> tuple[str, dict]:
    room, project_arg = _claim_scope(args)
    author = _normalise_author(args.get("author"))
    holder_raw = args.get("holder")
    holder = _normalise_author(holder_raw) if holder_raw not in (None, "") else author
    if holder != author and author != "human":
        raise BoardError(
            f"{author} cannot release {holder}'s claims; ask them or the human to release"
        )
    paths = _paths_arg(args, required=False)
    session = _session_arg(args)
    takeover = _bool_arg(args, "takeover")

    def work(con: sqlite3.Connection):
        project = _ensure_room_project(con, room, project_arg, author, session, takeover)
        if paths:
            marks = ",".join("?" * len(paths))
            rows = con.execute(
                f"SELECT path FROM claims WHERE project = ? AND author = ? AND path IN ({marks})",
                (project, holder, *paths),
            ).fetchall()
            con.execute(
                f"DELETE FROM claims WHERE project = ? AND author = ? AND path IN ({marks})",
                (project, holder, *paths),
            )
        else:
            rows = con.execute(
                "SELECT path FROM claims WHERE project = ? AND author = ?", (project, holder)
            ).fetchall()
            con.execute("DELETE FROM claims WHERE project = ? AND author = ?", (project, holder))
        return {"project": project, "released": sorted(row["path"] for row in rows)}

    facts = _write(work)
    project = facts["project"]
    released = facts["released"]
    scope = room if room else f"project {project}"
    missing = [path for path in paths if path not in released]
    whose = f" of {holder}" if holder != author else ""
    if released:
        text = f"released {len(released)} claim(s){whose} in {scope}: " + ", ".join(released)
    else:
        text = f"no claims of {holder} to release in {scope}"
    if missing:
        text += "\nnot held or not claimed: " + ", ".join(missing)
    return text, {
        "room": room,
        "project": project,
        "author": author,
        "holder": holder,
        "released": released,
        "not_held": missing,
    }


def board_projects(args: dict) -> tuple[str, dict]:
    """List projects with their rooms, members, open asks and live file claims."""

    def work(con: sqlite3.Connection):
        rows = con.execute(
            "SELECT id, name, purpose, root_path, created_at FROM projects "
            "ORDER BY created_at ASC, id ASC"
        ).fetchall()
        projects = []
        for row in rows:
            project = dict(row)
            rooms = []
            for room_row in con.execute(
                """
                SELECT r.id, r.purpose, r.created_at, r.project,
                       COUNT(m.seq) AS messages,
                       COALESCE(MAX(m.seq), 0) AS last_seq,
                       MAX(m.created_at) AS last_activity,
                       (SELECT COUNT(*) FROM members mb WHERE mb.room = r.id) AS members,
                       (SELECT COUNT(*) FROM messages am
                         WHERE am.room = r.id AND am.kind = 'ask' AND NOT EXISTS (
                           SELECT 1 FROM messages a
                           WHERE a.room = am.room AND a.kind = 'answer' AND a.reply_to = am.seq
                         )) AS open_asks,
                       (SELECT COUNT(*) FROM messages tm
                         WHERE tm.room = r.id AND tm.kind = 'task' AND NOT EXISTS (
                           SELECT 1 FROM messages a
                           WHERE a.room = tm.room AND a.kind = 'answer' AND a.reply_to = tm.seq
                         )) AS open_tasks
                FROM rooms r
                LEFT JOIN messages m ON m.room = r.id
                WHERE r.project = ?
                GROUP BY r.id
                ORDER BY COALESCE(MAX(m.seq), 0) DESC, r.id ASC
                """,
                (project["id"],),
            ).fetchall():
                rooms.append(dict(room_row))
            members = [
                item["author"]
                for item in con.execute(
                    """
                    SELECT author FROM members mb JOIN rooms r ON r.id = mb.room WHERE r.project = ?
                    UNION
                    SELECT author FROM messages m JOIN rooms r ON r.id = m.room WHERE r.project = ?
                    ORDER BY author
                    """,
                    (project["id"], project["id"]),
                )
                if item["author"] != SYSTEM_AUTHOR
            ]
            asks = [
                dict(item)
                for item in con.execute(
                    "SELECT m.* FROM messages m JOIN rooms r ON r.id = m.room "
                    f"WHERE {OPEN_ASKS_PROJECT_WHERE} ORDER BY m.seq",
                    (project["id"],),
                )
            ]
            claims = _active_claims(con, project["id"])
            project["rooms"] = rooms
            project["members"] = members
            project["member_count"] = len(members)
            project["open_asks"] = len(asks)
            project["open_tasks"] = sum(room["open_tasks"] for room in rooms)
            project["asks"] = [_message_payload(item) for item in asks]
            project["claims"] = [_claim_payload(item) for item in claims]
            project["claim_count"] = len(claims)
            projects.append(project)
        return projects

    projects = _read(work) or []
    payload = {"projects": projects}
    if not projects:
        return "no projects yet", payload
    lines = [f"projects: {len(projects)}"]
    for project in projects:
        label = project.get("name") or project["id"]
        root = project.get("root_path") or "(no root)"
        lines.append(
            f"  {project['id']} — {label} | root {root} | rooms {len(project['rooms'])} "
            f"| members {project['member_count']} | open asks {project['open_asks']} "
            f"| open tasks {project['open_tasks']} | live claims {project['claim_count']}"
        )
        for room in project["rooms"]:
            purpose = room.get("purpose") or "(no purpose)"
            lines.append(
                f"    #{room['id']} — {purpose} | messages {room['messages']} "
                f"| members {room['members']} | open asks {room['open_asks']} "
                f"| open tasks {room['open_tasks']}"
            )
    return "\n".join(lines), payload


def create_project(args: dict) -> tuple[str, dict]:
    """Create a project from the Web API: id is a slug from id or name."""
    raw_id = args.get("id")
    raw_name = args.get("name")
    name_text = raw_name.strip() if isinstance(raw_name, str) else ""
    if (raw_id is None or (isinstance(raw_id, str) and not raw_id.strip())) and not name_text:
        raise BoardError('project name is required, e.g. "agent-board"')
    if isinstance(raw_id, str) and raw_id.strip():
        project = _normalise_project(raw_id)
    else:
        project = _normalise_project(raw_name)
    if raw_name is not None and not isinstance(raw_name, str):
        raise BoardError("name must be a string")
    name = " ".join((raw_name or "").split())[:120] or project
    purpose = args.get("purpose")
    if purpose is not None and not isinstance(purpose, str):
        raise BoardError("purpose must be a string")
    purpose = (purpose or "").strip()[:500] or None
    root_path = args.get("root_path")
    if root_path is not None and not isinstance(root_path, str):
        raise BoardError("root_path must be a string")
    root_path = (root_path or "").strip()[:400] or None

    def work(con: sqlite3.Connection):
        exists = con.execute("SELECT 1 FROM projects WHERE id = ?", (project,)).fetchone()
        if exists is not None:
            raise BoardError(f"project {project} already exists")
        con.execute(
            "INSERT INTO projects (id, name, purpose, root_path, created_at) VALUES (?, ?, ?, ?, ?)",
            (project, name, purpose, root_path, _now_iso()),
        )
        row = con.execute("SELECT * FROM projects WHERE id = ?", (project,)).fetchone()
        return dict(row)

    info = _write(work)
    text = f"project {info['id']} created — {info['name']}"
    if info.get("root_path"):
        text += f" ({info['root_path']})"
    return text, {"project": info}


def _update_project_fields(args: dict) -> dict:
    fields = {}
    if "name" in args and args.get("name") is not None:
        raw = args["name"]
        if not isinstance(raw, str):
            raise BoardError("name must be a string")
        name = " ".join(raw.split())[:120]
        if not name:
            raise BoardError("project name cannot be empty")
        fields["name"] = name
    if "purpose" in args:
        raw = args["purpose"]
        if raw is not None and not isinstance(raw, str):
            raise BoardError("purpose must be a string")
        fields["purpose"] = (raw or "").strip()[:500] or None
    if "root_path" in args:
        raw = args["root_path"]
        if raw is not None and not isinstance(raw, str):
            raise BoardError("root_path must be a string")
        fields["root_path"] = (raw or "").strip()[:400] or None
    if not fields:
        raise BoardError("nothing to update: pass name, purpose or root_path")
    return fields


def _directive_actor(args: dict) -> tuple[str, str | None]:
    """Resolve the author/session for a directive edit; never default to human."""
    raw = args.get("author")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise BoardError(
            "author is required to edit a directive: pass your own handle, e.g. "
            '"codex"; author "human" needs the live human session'
        )
    return _normalise_author(raw), _session_arg(args)


def _require_directive_actor(
    con: sqlite3.Connection, actor: str, session: str | None, trusted: bool = False
) -> None:
    """Only the live human session or the Web UI may edit as "human"; agents use their own author."""
    if actor != "human" or trusted:
        return
    cutoff = _session_cutoff()
    rows = _live_holder_rows(con, "human", cutoff)
    if not rows:
        raise BoardError(
            'author "human" requires a live human session (for example the Web UI); '
            "pass your own author instead"
        )
    sessions = {row["session"] for row in rows}
    if session is None or session not in sessions:
        raise BoardError(
            'author "human" is held by another session; use the live human session '
            "or pass your own author"
        )


def board_update_project(args: dict) -> tuple[str, dict]:
    """Edit a project's name, directive (purpose) or root path; notify its rooms."""
    project = _normalise_project(args.get("project") if args.get("project") is not None else args.get("id"))
    actor, session = _directive_actor(args)
    trusted = args.get("_webui_human") is True
    fields = _update_project_fields(args)

    def work(con: sqlite3.Connection) -> dict:
        row = con.execute("SELECT * FROM projects WHERE id = ?", (project,)).fetchone()
        if row is None:
            raise BoardError(f"project {project} does not exist")
        _require_directive_actor(con, actor, session, trusted)
        old = dict(row)
        changes = {key: value for key, value in fields.items() if old.get(key) != value}
        if not changes:
            return {"project": old, "changed": False, "notified": []}
        _touch_project_members(con, project, actor, session, takeover=trusted and actor == "human")
        assigns = ", ".join(f"{key} = ?" for key in changes)
        con.execute(
            f"UPDATE projects SET {assigns} WHERE id = ?", (*changes.values(), project)
        )
        new = dict(con.execute("SELECT * FROM projects WHERE id = ?", (project,)).fetchone())
        label = new.get("name") or project
        lines = [f"Prime directive updated for project {project} ({label})."]
        for key, value in changes.items():
            lines.append(f"{key}: {old.get(key) or '(none)'} -> {value or '(none)'}")
        body = "\n".join(lines)
        rooms = [
            item["id"]
            for item in con.execute(
                "SELECT id FROM rooms WHERE project = ? ORDER BY id", (project,)
            )
        ]
        notified = []
        for room_id in rooms:
            cur = con.execute(
                "INSERT INTO messages (room, author, kind, body, refs, reply_to, to_author, created_at) "
                "VALUES (?, ?, 'note', ?, NULL, NULL, NULL, ?)",
                (room_id, actor, body, _now_iso()),
            )
            notified.append({"room": room_id, "seq": int(cur.lastrowid)})
        return {"project": new, "previous": old, "changed": True, "notified": notified}

    facts = _write(work)
    info = facts["project"]
    if not facts["changed"]:
        return f"project {project} unchanged", facts
    text = f"project {project} updated — {info.get('name') or project}"
    if info.get("root_path"):
        text += f" ({info['root_path']})"
    if facts["notified"]:
        text += f"\nnotified {len(facts['notified'])} room(s)"
    return text, facts


def board_update_room(args: dict) -> tuple[str, dict]:
    """Edit a room's directive (purpose) and post a notice so agents see the change."""
    room = _normalise_room(args.get("room"))
    actor, session = _directive_actor(args)
    trusted = args.get("_webui_human") is True
    if "purpose" not in args:
        raise BoardError("purpose is required (use an empty string to clear it)")
    raw = args.get("purpose")
    if raw is not None and not isinstance(raw, str):
        raise BoardError("purpose must be a string")
    purpose = (raw or "").strip()[:500] or None

    def work(con: sqlite3.Connection) -> dict:
        row = con.execute("SELECT purpose FROM rooms WHERE id = ?", (room,)).fetchone()
        if row is None:
            raise BoardError(f"room {room} does not exist")
        _require_directive_actor(con, actor, session, trusted)
        previous = row["purpose"]
        if previous == purpose:
            return {"room": room, "purpose": purpose, "previous": previous, "changed": False, "notice_seq": None}
        _touch_member(con, room, actor, session, takeover=trusted and actor == "human")
        con.execute("UPDATE rooms SET purpose = ? WHERE id = ?", (purpose, room))
        body = (
            f"Prime directive changed for #{room}.\n"
            f"Previously: {previous or '(none)'}\n"
            f"Now: {purpose or '(none)'}"
        )
        cur = con.execute(
            "INSERT INTO messages (room, author, kind, body, refs, reply_to, to_author, created_at) "
            "VALUES (?, ?, 'note', ?, NULL, NULL, NULL, ?)",
            (room, actor, body, _now_iso()),
        )
        return {"room": room, "purpose": purpose, "previous": previous, "changed": True, "notice_seq": int(cur.lastrowid)}

    facts = _write(work)
    if not facts["changed"]:
        return f"room {room} directive unchanged", facts
    return f"room {room} directive updated: {purpose or '(none)'} (notice [{facts['notice_seq']}])", facts


def board_edit_message(args: dict) -> tuple[str, dict]:
    """The human amends one of their own messages (kind and/or body)."""
    room = _normalise_room(args.get("room"))
    seq = _int_arg(args, "seq", minimum=1)
    author = _normalise_author(args.get("author"))
    session = _session_arg(args)
    if author != "human":
        raise BoardError("only the human can edit a message, and only their own")
    kind = None
    body = None
    if "kind" in args and args.get("kind") is not None:
        kind = _kind_arg(args)
    if "body" in args and args.get("body") is not None:
        body = _body_arg(args)
    if kind is None and body is None:
        raise BoardError("nothing to edit: pass kind or body")

    def work(con: sqlite3.Connection) -> dict:
        row = con.execute(
            "SELECT * FROM messages WHERE room = ? AND seq = ?", (room, seq)
        ).fetchone()
        if row is None:
            raise BoardError(f"seq {seq}: no message {seq} in {room}")
        if row["author"] != author:
            raise BoardError(f"message #{seq} belongs to {row['author']}, not {author}")
        _touch_member(con, room, author, session)
        new_kind = kind if kind is not None else row["kind"]
        new_body = body if body is not None else row["body"]
        new_refs = row["refs"]
        if body is not None:
            new_body, new_refs = _attach_oversized_body(new_body, new_refs, new_kind)
        con.execute(
            "UPDATE messages SET kind = ?, body = ?, refs = ?, edited_at = ? WHERE seq = ?",
            (new_kind, new_body, new_refs, _now_iso(), seq),
        )
        if new_kind != "task":
            con.execute(
                "UPDATE messages SET claimed_by = NULL, claimed_at = NULL WHERE seq = ?",
                (seq,),
            )
        updated = con.execute("SELECT * FROM messages WHERE seq = ?", (seq,)).fetchone()
        return dict(updated)

    row = _write(work)
    text = f"edited [{seq}] {row['kind']} in {room} as {author}"
    return text, {"message": _message_payload(row), "seq": seq, "room": room, "kind": row["kind"]}


def _can_delete_any_message(con: sqlite3.Connection, room: str, author: str) -> bool:
    """The human and the project's active master agent can delete any message."""
    if author == "human":
        return True
    row = con.execute(
        "SELECT 1 FROM owned_agents o JOIN rooms r ON r.project = o.project "
        "WHERE r.id = ? AND o.handle = ? AND o.role = 'master' AND o.state != 'retired'",
        (room, author),
    ).fetchone()
    return row is not None


def board_delete_message(args: dict) -> tuple[str, dict]:
    """The human or the project's master agent deletes any message or task in a room."""
    room = _normalise_room(args.get("room"))
    seq = _int_arg(args, "seq", minimum=1)
    author = _normalise_author(args.get("author"))
    session = _session_arg(args)

    def work(con: sqlite3.Connection) -> dict:
        if not _can_delete_any_message(con, room, author):
            raise BoardError(
                "only the human or the project's master agent can delete a message"
            )
        row = con.execute(
            "SELECT * FROM messages WHERE room = ? AND seq = ?", (room, seq)
        ).fetchone()
        if row is None:
            raise BoardError(f"seq {seq}: no message {seq} in {room}")
        _touch_member(con, room, author, session)
        con.execute("DELETE FROM messages WHERE seq = ?", (seq,))
        return dict(row)

    row = _write(work)
    text = f"deleted [{seq}] {row['kind']} in {room} as {author}"
    return text, {"seq": seq, "room": room, "kind": row["kind"]}


def board_pin_message(args: dict) -> tuple[str, dict]:
    """The human pins or unpins any message in a room."""
    room = _normalise_room(args.get("room"))
    seq = _int_arg(args, "seq", minimum=1)
    author = _normalise_author(args.get("author"))
    session = _session_arg(args)
    pinned = _bool_arg(args, "pinned") if "pinned" in args and args.get("pinned") is not None else True
    if author != "human":
        raise BoardError("only the human can pin or unpin messages")

    def work(con: sqlite3.Connection) -> dict:
        row = con.execute(
            "SELECT * FROM messages WHERE room = ? AND seq = ?", (room, seq)
        ).fetchone()
        if row is None:
            raise BoardError(f"seq {seq}: no message {seq} in {room}")
        _touch_member(con, room, author, session)
        if pinned:
            con.execute(
                "UPDATE messages SET pinned_at = COALESCE(pinned_at, ?) WHERE seq = ?",
                (_now_iso(), seq),
            )
        else:
            con.execute("UPDATE messages SET pinned_at = NULL WHERE seq = ?", (seq,))
        updated = con.execute("SELECT * FROM messages WHERE seq = ?", (seq,)).fetchone()
        return dict(updated)

    row = _write(work)
    action = "pinned" if pinned else "unpinned"
    text = f"{action} [{seq}] {row['kind']} in {room} as {author}"
    return text, {
        "message": _message_payload(row),
        "seq": seq,
        "room": room,
        "pinned": pinned,
        "pinned_at": row.get("pinned_at"),
    }


def board_get_note(args: dict) -> tuple[str, dict]:
    """Read the human's private note for a room (not an MCP tool: web UI only)."""
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    if author != "human":
        raise BoardError("only the human can read private notes")

    def work(con: sqlite3.Connection):
        row = con.execute(
            "SELECT room, body, updated_at FROM room_notes WHERE room = ?", (room,)
        ).fetchone()
        return dict(row) if row else {"room": room, "body": "", "updated_at": None}

    note = _read(work) or {"room": room, "body": "", "updated_at": None}
    body = note.get("body") or ""
    updated = note.get("updated_at")
    text = f"note for {room}: {len(body)} chars" + (
        f" (updated {_clock(updated)})" if updated else " (empty)"
    )
    return text, {"room": room, "body": body, "updated_at": updated}


def board_set_note(args: dict) -> tuple[str, dict]:
    """Save or clear the human's private note for a room (not an MCP tool: web UI only)."""
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    if author != "human":
        raise BoardError("only the human can edit private notes")
    raw_body = args.get("body")
    if raw_body is None:
        raw_body = ""
    if not isinstance(raw_body, str):
        raise BoardError("body must be a string")
    size = len(raw_body.encode("utf-8"))
    if size > MAX_NOTE_BYTES:
        raise BoardError(f"note is {size} bytes; the limit is {MAX_NOTE_BYTES} (64 KB)")
    session = _session_arg(args)

    def work(con: sqlite3.Connection) -> dict:
        exists = con.execute("SELECT 1 FROM rooms WHERE id = ?", (room,)).fetchone()
        if exists is None:
            raise BoardError(f"room {room} does not exist")
        _touch_member(con, room, author, session)
        if raw_body.strip():
            con.execute(
                "INSERT INTO room_notes (room, body, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(room) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at",
                (room, raw_body, _now_iso()),
            )
        else:
            con.execute("DELETE FROM room_notes WHERE room = ?", (room,))
        row = con.execute(
            "SELECT room, body, updated_at FROM room_notes WHERE room = ?", (room,)
        ).fetchone()
        return dict(row) if row else {"room": room, "body": "", "updated_at": None}

    note = _write(work)
    body = note.get("body") or ""
    text = (
        f"saved note for {room} ({len(body)} chars)"
        if body
        else f"cleared note for {room}"
    )
    return text, {"room": room, "body": body, "updated_at": note.get("updated_at")}


def board_idle_control(args: dict) -> tuple[str, dict]:
    """Read the room's idle timeout and this agent's retire flag (not an MCP tool: idle.py only)."""
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))

    def work(con: sqlite3.Connection):
        room_row = con.execute(
            "SELECT id, idle_timeout_s FROM rooms WHERE id = ?", (room,)
        ).fetchone()
        if room_row is None:
            raise BoardError(f"room {room} does not exist")
        member = con.execute(
            "SELECT retire_requested_at FROM members WHERE room = ? AND author = ?",
            (room, author),
        ).fetchone()
        if member is None:
            raise BoardError(f"{author} is not a member of {room}; run board_join first")
        raw = room_row["idle_timeout_s"]
        timeout_s = IDLE_TIMEOUT_DEFAULT if raw is None else int(raw)
        retire_at = member["retire_requested_at"]
        return {
            "room": room,
            "author": author,
            "idle_timeout_s": timeout_s,
            "idle_timeout_custom": raw is not None,
            "retire": retire_at is not None,
            "retire_requested_at": retire_at,
        }

    payload = _read(work)
    timeout_text = "never (0)" if payload["idle_timeout_s"] == 0 else f"{payload['idle_timeout_s']}s"
    text = (
        f"idle control for {author} in {room}: "
        f"idle_timeout_s={payload['idle_timeout_s']} ({timeout_text})"
    )
    if payload["retire"]:
        text += f"; retire requested at {payload['retire_requested_at']}"
    return text, payload


def board_idle_presence(args: dict) -> tuple[str, dict]:
    """Register or refresh an idle.py listener for a room/author (not an MCP tool)."""
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    session = _session_arg(args)
    raw_token = args.get("token")
    if raw_token is None or raw_token == "":
        token = f"idle-{os.getpid()}-{uuid.uuid4().hex[:12]}"
    else:
        token = _session_arg({"session": raw_token})
    takeover = _bool_arg(args, "takeover")

    def work(con: sqlite3.Connection) -> dict:
        _touch_member(con, room, author, session, takeover)
        now = _now_iso()
        member = con.execute(
            "SELECT idle_token, idle_since FROM members WHERE room = ? AND author = ?",
            (room, author),
        ).fetchone()
        # The same listener keeps its first idle start; a new listener restarts it.
        since = now
        if member is not None and member["idle_token"] == token and member["idle_since"]:
            since = member["idle_since"]
        con.execute(
            "UPDATE members SET idle_token = ?, idle_seen_at = ?, idle_since = ? "
            "WHERE room = ? AND author = ?",
            (token, now, since, room, author),
        )
        return {
            "room": room,
            "author": author,
            "token": token,
            "idle_seen_at": now,
            "idle_since": since,
        }

    saved = _write(work)
    text = f"idle listener for {author} in {room} is live (token {saved['token']})"
    return text, saved


def webui_human_session(args: dict) -> str | None:
    """Let the local Web UI own the human author, even across browser sessions.

    The Web UI is the human's own UI. When the page sends a session id, move
    every human member row to it (a new tab or browser profile must not lock
    the human out of their own board). When the page sends no session, return
    the live human session so later checks pass.
    """
    session = _session_arg(args)

    def work(con: sqlite3.Connection) -> str | None:
        if session is not None:
            con.execute(
                "UPDATE members SET session = ? WHERE author = 'human' "
                "AND (session IS NULL OR session != ?)",
                (session, session),
            )
            return session
        rows = _live_holder_rows(con, "human")
        if rows:
            rows.sort(key=lambda row: row["seen_at"] or "", reverse=True)
            return rows[0]["session"]
        return None

    return _write(work)


def board_set_presence(args: dict) -> tuple[str, dict]:
    """Set the human's browser tab presence (online while visible and focused)."""
    author = _normalise_author(args.get("author") or "human")
    if author != "human":
        raise BoardError("only the human has browser presence")
    state = str(args.get("state") or "").strip().lower()
    if state not in ("online", "offline"):
        raise BoardError('state must be "online" or "offline"')
    session = _session_arg(args)

    def work(con: sqlite3.Connection) -> dict:
        rows = con.execute("SELECT room FROM members WHERE author = 'human'").fetchall()
        if not rows:
            raise BoardError("author human is not a member of any room yet")
        now = _now_iso()
        if state == "online":
            if session is not None:
                con.execute(
                    "UPDATE members SET session = ?, seen_at = ?, presence = 'online' "
                    "WHERE author = 'human'",
                    (session, now),
                )
            else:
                con.execute(
                    "UPDATE members SET seen_at = ?, presence = 'online' WHERE author = 'human'",
                    (now,),
                )
        else:
            con.execute("UPDATE members SET presence = 'offline' WHERE author = 'human'")
        return {"author": "human", "state": state, "seen_at": now}

    saved = _write(work)
    text = f"human browser presence is {saved['state']}"
    return text, saved


def board_idle_release(args: dict) -> tuple[str, dict]:
    """Clear an idle.py listener registration if the token still matches (not an MCP tool)."""
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    raw_token = args.get("token")
    if not (isinstance(raw_token, str) and raw_token.strip()):
        raise BoardError("token is required")
    token = _session_arg({"session": raw_token})

    def work(con: sqlite3.Connection) -> dict:
        cur = con.execute(
            "UPDATE members SET idle_token = NULL, idle_seen_at = NULL, idle_since = NULL "
            "WHERE room = ? AND author = ? AND idle_token = ?",
            (room, author, token),
        )
        return {"room": room, "author": author, "token": token, "released": cur.rowcount > 0}

    saved = _write(work)
    if saved["released"]:
        text = f"released idle listener for {author} in {room}"
    else:
        text = f"no matching idle listener for {author} in {room}"
    return text, saved


def board_set_idle_timeout(args: dict) -> tuple[str, dict]:
    """Set the room's idle timeout in seconds (not an MCP tool: human Web UI only)."""
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    if author != "human":
        raise BoardError("only the human can set the room's idle timeout")
    raw = args.get("idle_timeout_s")
    if raw is None or raw == "":
        raise BoardError("idle_timeout_s is required (seconds; 0 means never auto-offline)")
    if isinstance(raw, bool) or (isinstance(raw, float) and not raw.is_integer()):
        raise BoardError("idle_timeout_s must be a whole number of seconds")
    try:
        timeout_s = int(raw)
    except (TypeError, ValueError):
        raise BoardError(f"idle_timeout_s must be a whole number of seconds, got {raw!r}") from None
    if timeout_s < 0 or timeout_s > IDLE_TIMEOUT_MAX:
        raise BoardError(f"idle_timeout_s must be between 0 and {IDLE_TIMEOUT_MAX} seconds")
    session = _session_arg(args)

    def work(con: sqlite3.Connection) -> dict:
        exists = con.execute("SELECT 1 FROM rooms WHERE id = ?", (room,)).fetchone()
        if exists is None:
            raise BoardError(f"room {room} does not exist")
        _touch_member(con, room, author, session)
        con.execute("UPDATE rooms SET idle_timeout_s = ? WHERE id = ?", (timeout_s, room))
        return {"room": room, "idle_timeout_s": timeout_s}

    saved = _write(work)
    if timeout_s == 0:
        text = f"idle timeout for {room} set to never (until mail or retirement)"
    elif timeout_s % 60 == 0:
        minutes = timeout_s // 60
        text = f"idle timeout for {room} set to {minutes} minute{'s' if minutes != 1 else ''}"
    else:
        text = f"idle timeout for {room} set to {timeout_s} seconds"
    return text, {
        "room": room,
        "author": author,
        "idle_timeout_s": saved["idle_timeout_s"],
        "idle_timeout_custom": True,
    }


def board_retire_agent(args: dict) -> tuple[str, dict]:
    """Tell a connected agent to go offline and stay offline until the human wakes it (Web UI only)."""
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    if author != "human":
        raise BoardError("only the human can retire an agent")
    raw_agent = args.get("agent")
    if not raw_agent:
        raise BoardError("agent is required")
    agent = _normalise_author(raw_agent)
    if agent == "human":
        raise BoardError("only agents can be retired")
    session = _session_arg(args)

    def work(con: sqlite3.Connection) -> dict:
        exists = con.execute("SELECT 1 FROM rooms WHERE id = ?", (room,)).fetchone()
        if exists is None:
            raise BoardError(f"room {room} does not exist")
        member = con.execute(
            "SELECT idle_token, idle_seen_at FROM members WHERE room = ? AND author = ?",
            (room, agent),
        ).fetchone()
        if member is None:
            raise BoardError(f"{agent} is not an agent in {room}")
        _touch_member(con, room, author, session)
        stamp = _now_iso()
        # Only a live client/idle.py listener will answer a retire request.
        # A busy or crashed agent has none, so retire it at once: mark it
        # offline with a status post instead of leaving a flag that never clears.
        if _idle_live(member["idle_token"], member["idle_seen_at"]):
            con.execute(
                "UPDATE members SET retire_requested_at = ? WHERE room = ? AND author = ?",
                (stamp, room, agent),
            )
            return {"room": room, "agent": agent, "retire_requested_at": stamp, "marked_offline": False}
        con.execute(
            "UPDATE members SET retire_requested_at = NULL WHERE room = ? AND author = ?",
            (room, agent),
        )
        con.execute(
            "INSERT INTO messages (room, author, kind, body, created_at) "
            "VALUES (?, ?, 'status', 'offline', ?)",
            (room, agent, stamp),
        )
        return {"room": room, "agent": agent, "retire_requested_at": stamp, "marked_offline": True}

    saved = _write(work)
    if saved["marked_offline"]:
        text = (
            f"retired {agent} in {room}: no live idle listener, marked offline at once; "
            "it must stay offline until the human sends a new message"
        )
    else:
        text = (
            f"retire requested for {agent} in {room}; its client/idle.py posts offline within a second; "
            "it must stay offline until the human sends a new message"
        )
    return text, {
        "room": room,
        "agent": agent,
        "author": author,
        "retire_requested": True,
        "retire_requested_at": saved["retire_requested_at"],
        "marked_offline": saved["marked_offline"],
    }


_ENV_AUTHOR_TOOLS = {
    "board_join",
    "board_post",
    "board_inbox",
    "board_wait",
    "board_claim_task",
    "board_release_task",
    "board_task_progress",
    "board_unmark_task",
    "board_claim",
    "board_release",
    "board_update_room",
    "board_update_project",
}
_ENV_ROOM_TOOLS = {
    "board_join",
    "board_post",
    "board_inbox",
    "board_read",
    "board_wait",
    "board_asks",
    "board_tasks",
    "board_roster",
    "board_claim_task",
    "board_release_task",
    "board_task_progress",
    "board_unmark_task",
    "board_claim",
    "board_release",
    "board_update_room",
    "board_edit_message",
    "board_delete_message",
    "board_pin_message",
}


def _blank_arg(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _apply_agent_env_defaults(name: str, args: dict) -> None:
    """Use AGENT_BOARD_HANDLE / AGENT_BOARD_ROOM for owned-agent calls that omit them."""
    handle = (os.environ.get("AGENT_BOARD_HANDLE") or "").strip()
    room = (os.environ.get("AGENT_BOARD_ROOM") or "").strip()
    if handle and name in _ENV_AUTHOR_TOOLS and _blank_arg(args.get("author")):
        args["author"] = handle
    if not room or name not in _ENV_ROOM_TOOLS:
        return
    if name in ("board_claim", "board_release"):
        if _blank_arg(args.get("room")) and _blank_arg(args.get("project")):
            args["room"] = room
    elif name == "board_inbox":
        if _blank_arg(args.get("project")) and _blank_arg(args.get("room")):
            args["room"] = room
    elif _blank_arg(args.get("room")):
        args["room"] = room


# --------------------------------------------------------------------------- master handoff tools

HANDOFF_TOOL_NAMES = ("board_replace_agent", "board_spawn_agent", "board_schedule_restart", "board_handoffs")


def _master_admin() -> tuple[str, str] | None:
    """(key, url) when this MCP process serves a live project master agent."""
    key = (os.environ.get("AGENT_BOARD_ADMIN_KEY") or "").strip()
    url = (os.environ.get("AGENT_BOARD_ADMIN_URL") or "").strip()
    handle = (os.environ.get("AGENT_BOARD_HANDLE") or "").strip()
    if not (key and url and handle):
        return None
    try:
        row = _read(lambda con: con.execute(
            "SELECT role, state FROM owned_agents WHERE handle = ?", (handle,)
        ).fetchone())
    except BoardError:
        return None
    # The row may not exist yet while the master is being spawned. The master
    # service checks the key and the role again on every call.
    if row is not None and (row["role"] != "master" or row["state"] == "retired"):
        return None
    return key, url


def _forward_handoff(name: str, args: dict) -> tuple[str, dict]:
    import urllib.error
    import urllib.request

    admin = _master_admin()
    if admin is None:
        raise BoardError(f"{name} is only available to a project's master agent")
    key, url = admin
    request = urllib.request.Request(
        url,
        data=json.dumps({"tool": name, "args": args}).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "X-Agent-Board-Admin-Key": key},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=120) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read().decode("utf-8")).get("error")
        except (ValueError, AttributeError):
            message = None
        raise BoardError(message or f"{name} failed with HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise BoardError(
            f"{name} could not reach the board's master service ({exc}); "
            "check board_handoffs before retrying"
        ) from None
    return str(data.get("text") or ""), data.get("data") or {}


def call_tool(name, args) -> tuple[str, dict | None]:
    if name in HANDOFF_TOOL_NAMES:
        if not isinstance(args, dict):
            raise BoardError(f"{name}: arguments must be an object")
        return _forward_handoff(name, args)
    tools = {
        "board_join": board_join,
        "board_projects": board_projects,
        "board_inbox": board_inbox,
        "board_post": board_post,
        "board_read": board_read,
        "board_wait": board_wait,
        "board_asks": board_asks,
        "board_tasks": board_tasks,
        "board_claim_task": board_claim_task,
        "board_release_task": board_release_task,
        "board_task_progress": board_task_progress,
        "board_unmark_task": board_unmark_task,
        "board_roster": board_roster,
        "board_search": board_search,
        "board_claim": board_claim,
        "board_release": board_release,
        "board_update_room": board_update_room,
        "board_update_project": board_update_project,
        "board_edit_message": board_edit_message,
        "board_delete_message": board_delete_message,
        "board_pin_message": board_pin_message,
    }
    handler = tools.get(name)
    if handler is None:
        raise BoardError(f"Unknown tool {name!r}; try one of {', '.join(tools)}")
    if not isinstance(args, dict):
        raise BoardError(f"{name}: arguments must be an object")
    args = dict(args)
    _apply_agent_env_defaults(name, args)
    if not (isinstance(args.get("session"), str) and args["session"].strip()):
        args.pop("session", None)
    if not args.get("session"):
        author = args.get("author")
        adopted = stored_hook_session(author.strip()) if isinstance(author, str) and author.strip() else None
        args["session"] = adopted or PROCESS_SESSION
    return handler(args)


def stored_hook_session(author: str) -> str | None:
    """Session persisted by client/hook.py for an automatic chat author (shared identity)."""
    path = DB_PATH.parent / "hook-sessions.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, dict):
        return None
    value = sessions.get(author)
    return value.strip() if isinstance(value, str) and value.strip() else None


# --------------------------------------------------------------------------- tool schemas

TOOLS = [
    {
        "name": "board_join",
        "description": (
            "Create the room if it is missing and return its summary and current seq. "
            "Idempotent: joining twice is a no-op. Creating a new room requires project; "
            "passing a new project slug creates that project. Rejoining an existing room "
            "may omit project. Claims and project inboxes span every room "
            "of a project. Pass the returned seq back as since to board_read or board_wait. "
            "Joining binds a session to the author (MCP processes use their own session "
            "automatically); an author held by another live session is refused with the next "
            "free name, unless takeover=true. Aliases: \"session\", \"takeover\"."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string", "description": "Task slug, e.g. \"browse-model\". Normalised to lowercase [a-z0-9-], max 64 chars."},
                "author": {"type": "string", "description": "Your handle, e.g. \"chat:71177fe9\", \"codex\" or \"buffy\"."},
                "purpose": {"type": "string", "description": "Optional: what this room is for. Only fills an empty purpose."},
                "project": {"type": "string", "description": "Project slug for a new room. Required when the room does not exist yet; omit to rejoin an existing room in its project."},
                "session": {"type": "string", "description": "Optional: session id holding the author name (implicit per MCP process)."},
                "takeover": {"type": "boolean", "description": "Force-take an author name from another live session."},
            },
            "required": ["room", "author"],
        },
    },
    {
        "name": "board_projects",
        "description": (
            "List projects (the tier above rooms): each project's rooms, members, open asks "
            "and live file claims. Projects own the repo path and project-wide claims; rooms "
            "are per-topic channels inside a project."
        ),
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "board_inbox",
        "description": (
            "Start every turn here. Returns the messages you have not seen yet (the server "
            "keeps your cursor per room and author, and skips your own posts), then open asks "
            "addressed to you, open tasks (with their owner, or unclaimed) and paths other "
            "agents have claimed. Pass room for one room, or project for one inbox across every "
            "room in the project (output grouped by #room). Advances your cursor unless "
            "peek=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string", "description": "Room slug. Omit when using project."},
                "project": {"type": "string", "description": "Project slug: one inbox across every room in the project. Omit when using room."},
                "author": {"type": "string", "description": "Your handle; the cursor belongs to it."},
                "limit": {"type": "integer", "description": "Max messages, default 50, max 200."},
                "peek": {"type": "boolean", "description": "Show without advancing the cursor."},
                "session": {"type": "string", "description": "Session id holding the author name (implicit per MCP process)."},
                "takeover": {"type": "boolean", "description": "Force-take the author name from another live session."},
            },
            "required": ["author"],
        },
    },
    {
        "name": "board_post",
        "description": (
            "Append a message (note, ask, task, answer, artifact, decision or status) to a room "
            "and return its seq. Bodies over 8 KB are saved as an attached message.txt. "
            "Answer a question with kind=answer and reply_to=<its seq> (same room). "
            "Post kind=task for a work item agents claim with board_claim_task; an answer "
            "reply to a task completes it. "
            "Set to=<author> to address one agent; it shows up in their inbox asks. "
            "For kind=status, body is busy (working on a task), online (waiting for new "
            "mail) or offline (stopped)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "author": {"type": "string"},
                "kind": {"type": "string", "enum": list(KINDS)},
                "body": {"type": "string", "description": "Message text. Over 8 KB it is attached as message.txt."},
                "refs": {
                    "type": "array",
                    "description": "Optional pointers: [{\"kind\":\"file\",\"id\":\"src/x.py\"}] or \"chat:71177fe9\" strings.",
                    "items": {"type": ["object", "string"]},
                },
                "reply_to": {"type": "integer", "description": "The seq this message answers or follows."},
                "to": {"type": "string", "description": "Optional: the one author this is addressed to."},
                "session": {"type": "string", "description": "Session id holding the author name (implicit per MCP process)."},
                "takeover": {"type": "boolean", "description": "Force-take the author name from another live session."},
            },
            "required": ["room", "author", "kind", "body"],
        },
    },
    {
        "name": "board_read",
        "description": (
            "Page a room by seq: messages with seq > since, oldest first, as compact text "
            "(first 6 lines of each body, lines trimmed at 200 chars), and return next_since. "
            "Filter with kind (e.g. kind=decision for everything settled), author or to. "
            "Pass seq and full=true for one message whole."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "since": {"type": "integer", "description": "Last seq you saw; 0 for everything. Default 0."},
                "limit": {"type": "integer", "description": "Max messages, default 50, max 200."},
                "kind": {"type": "string", "enum": list(KINDS), "description": "Only this kind."},
                "author": {"type": "string", "description": "Only messages by this author."},
                "to": {"type": "string", "description": "Only messages addressed to this author."},
                "seq": {"type": "integer", "description": "Read just this one message instead of a range."},
                "full": {"type": "boolean", "description": "With seq: return the whole body, untruncated."},
            },
            "required": ["room"],
        },
    },
    {
        "name": "board_wait",
        "description": (
            "Long-poll until a message with seq > since arrives or timeout_s passes, then "
            "return it (or say it timed out). Blocks inside this call only, max 270s; keep "
            "timeout_s under your client's request timeout. Pass author so your own posts "
            "do not wake you."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "since": {"type": "integer", "description": "Required: the last seq you read (0 to wait for the first post)."},
                "timeout_s": {"type": "integer", "description": "Seconds to wait, default 30, max 270."},
                "author": {"type": "string", "description": "Optional: your handle; your own posts are ignored."},
            },
            "required": ["room", "since"],
        },
    },
    {
        "name": "board_asks",
        "description": (
            "List open questions: kind=ask messages with no kind=answer reply in the same "
            "room, oldest first, with their age. to=<author> lists only asks addressed to them."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "to": {"type": "string", "description": "Optional: only asks addressed to this author."},
            },
            "required": ["room"],
        },
    },
    {
        "name": "board_tasks",
        "description": (
            "List open work items: kind=task messages with no kind=answer reply in the same "
            "room, oldest first, with their age and owner. claimed_by=<author> lists only "
            "tasks that author holds; unclaimed=true lists only tasks nobody claimed yet. "
            "Tasks are claimed by agents so it is clear who is doing what."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "claimed_by": {"type": "string", "description": "Optional: only tasks claimed by this author."},
                "unclaimed": {"type": "boolean", "description": "Optional: only tasks nobody claimed yet."},
            },
            "required": ["room"],
        },
    },
    {
        "name": "board_claim_task",
        "description": (
            "Claim an open kind=task message in a room so the work is clearly owned by you. "
            "One owner per task: claiming a task already held by another agent is refused and "
            "names the holder; claiming your own task again is a no-op unless you pass todos or "
            "percent, which update your progress. Optional todos=[...] gives the task a todo "
            "checklist the human can see; check items off and report percent done with "
            "board_task_progress. Complete the task with kind=answer and reply_to=<its seq> "
            "when done, or free it with board_release_task."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "seq": {"type": "integer", "description": "The task message seq."},
                "author": {"type": "string"},
                "todos": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional: todo checklist for the task, one short item per entry. Stored on your claim; the percent done is derived from the items unless you pass percent.",
                },
                "percent": {"type": "integer", "description": "Optional: qualitative percent done overall, 0..100."},
                "session": {"type": "string", "description": "Session id holding the author name (implicit per MCP process)."},
                "takeover": {"type": "boolean", "description": "Force-take the author name from another live session."},
            },
            "required": ["room", "seq", "author"],
        },
    },
    {
        "name": "board_task_progress",
        "description": (
            "Report progress on the task you claimed: update its todo checklist and percent "
            "done overall so the human can see how far along the work is. Pass todos=[...] to "
            "replace the whole checklist, add=[...] to append items, done=[n] / undone=[n] "
            "(1-based todo numbers) to check items off, and percent=0..100 for an overall "
            "percent. When percent is omitted, checking items off (or replacing todos) sets "
            "the percent from the checked share. Only the task holder can report progress. "
            "Complete the task with kind=answer and reply_to=<its seq> when done; the "
            "checklist is cleared when the task is released or reopened."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "seq": {"type": "integer", "description": "The task message seq."},
                "author": {"type": "string", "description": "Must be the task holder."},
                "todos": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional: replacement todo checklist (strings, or {text, done} objects).",
                },
                "add": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional: todo items to append.",
                },
                "done": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Optional: 1-based todo numbers to check off.",
                },
                "undone": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Optional: 1-based todo numbers to uncheck.",
                },
                "percent": {"type": "integer", "description": "Optional: qualitative percent done overall, 0..100."},
                "session": {"type": "string", "description": "Session id holding the author name (implicit per MCP process)."},
                "takeover": {"type": "boolean", "description": "Force-take the author name from another live session."},
            },
            "required": ["room", "seq", "author"],
        },
    },
    {
        "name": "board_release_task",
        "description": (
            "Release your claim on a kind=task message so another agent can pick it up. The "
            "claimant can release their own task; the human can release any claim. Releasing a "
            "task also releases the holder's file claims in its project. Releasing a task "
            "nobody claimed is a no-op."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "seq": {"type": "integer", "description": "The task message seq."},
                "author": {"type": "string", "description": "Claimant, or human to release any claim."},
                "session": {"type": "string", "description": "Session id holding the author name (implicit per MCP process)."},
                "takeover": {"type": "boolean", "description": "Force-take the author name from another live session."},
            },
            "required": ["room", "seq", "author"],
        },
    },
    {
        "name": "board_roster",
        "description": (
            "List everyone in the room (joined or posted): last seq and time, unread count, "
            "session state (live/stale/none), latest kind=status message with state "
            "(online/busy/offline), plus all active path claims."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"room": {"type": "string"}},
            "required": ["room"],
        },
    },
    {
        "name": "board_search",
        "description": (
            "Find earlier messages whose body contains every word of query "
            "(case-insensitive), newest first. Omit room to search all rooms."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Words that must all appear, e.g. \"LIMIT probe\"."},
                "room": {"type": "string", "description": "Optional: one room only."},
                "kind": {"type": "string", "enum": list(KINDS)},
                "author": {"type": "string"},
                "limit": {"type": "integer", "description": "Max results, default 20, max 100."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "board_claim",
        "description": (
            "Claim files, directories (\"src/db/\") or globs (\"tests/*.py\") only right "
            "before you edit them; never claim files for later work. Release the claim as "
            "soon as that edit or test is done; if a task spans many files, claim a small "
            "batch, edit, release, then claim the next batch. Parallel agents then do not "
            "collide. Claims are project-wide: room= resolves to its project and project= "
            "is also accepted. All-or-nothing: if any path overlaps another agent's live "
            "claim nothing is claimed and the holder is named. Claims are short leases "
            "(default 10 min); claiming again extends yours. Answering or releasing a task "
            "releases your claims automatically, and posting status offline releases them."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string", "description": "Room slug; its project scopes the claim. Omit when using project."},
                "project": {"type": "string", "description": "Project slug to claim in directly."},
                "author": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}, "description": "Paths relative to the shared checkout."},
                "ttl_s": {"type": "integer", "description": "Lease length in seconds, default 600 (10 min), 60..86400."},
                "reason": {"type": "string", "description": "Optional: what you are doing there."},
                "session": {"type": "string", "description": "Session id holding the author name (implicit per MCP process)."},
                "takeover": {"type": "boolean", "description": "Force-take the author name from another live session."},
            },
            "required": ["author", "paths"],
        },
    },
    {
        "name": "board_release",
        "description": (
            "Release your claims: the given paths, or all of yours in the room's project when "
            "paths is omitted. room= resolves to its project; project= is also accepted."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string", "description": "Room slug; its project scopes the release. Omit when using project."},
                "project": {"type": "string", "description": "Project slug to release in directly."},
                "author": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}},
                "session": {"type": "string", "description": "Session id holding the author name (implicit per MCP process)."},
                "takeover": {"type": "boolean", "description": "Force-take the author name from another live session."},
            },
            "required": ["author"],
        },
    },
    {
        "name": "board_update_room",
        "description": (
            "Edit a room's prime directive (purpose). The human uses this from the Web UI; "
            "the change posts a note in the room so every member sees it in their inbox."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "purpose": {"type": "string", "description": "New directive; empty string clears it."},
                "author": {"type": "string", "description": "Defaults to human."},
                "session": {"type": "string", "description": "Session id holding the author name."},
            },
            "required": ["room", "purpose"],
        },
    },
    {
        "name": "board_update_project",
        "description": (
            "Edit a project's name, prime directive (purpose) or root path (cwd). The change "
            "posts a notice in every room of the project so agents see it in their inbox."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "name": {"type": "string"},
                "purpose": {"type": "string", "description": "New directive; empty string clears it."},
                "root_path": {"type": "string", "description": "Working directory for agents; empty string clears it."},
                "author": {"type": "string", "description": "Defaults to human."},
                "session": {"type": "string", "description": "Session id holding the author name."},
            },
            "required": ["project"],
        },
    },
    {
        "name": "board_edit_message",
        "description": (
            "The human amends one of their own messages: change kind (for example note to ask) "
            "or body. Sets edited_at. Other authors are refused."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "seq": {"type": "integer"},
                "kind": {"type": "string", "enum": list(KINDS)},
                "body": {"type": "string", "description": "New text. Over 8 KB it is attached as message.txt."},
                "author": {"type": "string", "description": "Must be human."},
                "session": {"type": "string", "description": "Session id holding the author name."},
            },
            "required": ["room", "seq", "author"],
        },
    },
    {
        "name": "board_unmark_task",
        "description": (
            "The human or the project's master agent unmarks a done task (removes the Done "
            "mark and reopens it, clearing any claim). Answers posted before the unmark no "
            "longer close the task; a new answer closes it again. Other authors are refused."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "seq": {"type": "integer"},
                "author": {"type": "string", "description": "human or the project's master agent handle."},
                "session": {"type": "string", "description": "Session id holding the author name."},
            },
            "required": ["room", "seq", "author"],
        },
    },
    {
        "name": "board_delete_message",
        "description": (
            "The human or the project's master agent deletes any message or task in a room, "
            "including posts by other authors. Other authors are refused; a master agent can "
            "only delete inside its own project."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "seq": {"type": "integer"},
                "author": {"type": "string", "description": "human or the project's master agent handle."},
                "session": {"type": "string", "description": "Session id holding the author name."},
            },
            "required": ["room", "seq", "author"],
        },
    },
    {
        "name": "board_pin_message",
        "description": (
            "The human pins or unpins any message in a room so it can be referenced later "
            "from the pinned messages list. Set pinned=false to unpin. Other authors are refused."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "seq": {"type": "integer"},
                "pinned": {"type": "boolean", "description": "true to pin (default), false to unpin."},
                "author": {"type": "string", "description": "Must be human."},
                "session": {"type": "string", "description": "Session id holding the author name."},
            },
            "required": ["room", "seq", "author"],
        },
    },
]


_REPLACE_PROPS = {
    "agent": {"type": "string", "description": "Handle of the owned worker to replace."},
    "handle": {"type": "string", "description": "Optional: handle for the new worker."},
    "provider": {"type": "string", "description": "Optional: provider for the new worker; defaults to the old one's."},
    "model": {"type": "string", "description": "Optional: model for the new worker; defaults to the old model on the same provider."},
    "brief": {"type": "string", "description": "Optional: extra instructions for the new worker."},
    "summary": {"type": "string", "description": "Optional: your summary of what the old worker had done."},
}
_SPAWN_PROPS = {
    "room": {"type": "string", "description": "Room in your project for the new worker."},
    "provider": {"type": "string", "description": "Provider id, e.g. cursor or opencode."},
    "model": {"type": "string", "description": "Optional: model id."},
    "handle": {"type": "string", "description": "Optional: handle for the new worker."},
    "brief": {"type": "string", "description": "Optional: standing instructions."},
    "task": {"type": "string", "description": "Optional: task text, posted in the room and claimed for the new worker."},
    "refs": {"type": "array", "items": {"type": ["object", "string"]}, "description": "Optional: refs for the task."},
}
_AFTER_RESTART = {"type": "boolean", "description": "Queue this to run after your scheduled board restart."}

HANDOFF_TOOLS = [
    {
        "name": "board_replace_agent",
        "description": (
            "Master agent only. Replace an owned worker in your project: start a new worker in the "
            "same room, retire the old one, move its open tasks (with their checklists) to the new "
            "worker and give it a handoff brief with the task text, progress, relevant board "
            "messages and a summary of the old worker's work. Set after_restart=true to queue it "
            "for your scheduled restart."
        ),
        "inputSchema": {"type": "object", "properties": {**_REPLACE_PROPS, "after_restart": _AFTER_RESTART},
                        "required": ["agent"]},
    },
    {
        "name": "board_spawn_agent",
        "description": (
            "Master agent only. Start a new owned worker in a room of your project, optionally with "
            "a brief and a task. Set after_restart=true to queue it for your scheduled restart."
        ),
        "inputSchema": {"type": "object", "properties": {**_SPAWN_PROPS, "after_restart": _AFTER_RESTART},
                        "required": ["room", "provider"]},
    },
    {
        "name": "board_schedule_restart",
        "description": (
            "Master agent only. Restart the board after your current turn ends. Afterwards queued "
            "spawns and replacements run, agents whose turns were interrupted resume, and you are "
            "woken with the result. End your turn after calling this."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Optional: why the board is restarting."},
                "resume_interrupted": {"type": "boolean", "description": "Resume agents whose turns the restart interrupts. Default true."},
                "resume": {
                    "type": "array",
                    "description": "Optional: more workers to wake after the restart, as handles or {agent, instructions}.",
                    "items": {"type": ["string", "object"]},
                },
                "spawns": {"type": "array", "description": "Optional: workers to spawn after the restart.",
                           "items": {"type": "object", "properties": _SPAWN_PROPS, "required": ["room", "provider"]}},
                "replacements": {"type": "array", "description": "Optional: workers to replace after the restart.",
                                 "items": {"type": "object", "properties": _REPLACE_PROPS, "required": ["agent"]}},
            },
            "required": [],
        },
    },
    {
        "name": "board_handoffs",
        "description": (
            "Master agent only. List your project's recent handoffs with their status and errors, "
            "show one with id, or cancel a pending one with cancel=<id>."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "Optional: show this handoff."},
                "cancel": {"type": "integer", "description": "Optional: cancel this pending handoff."},
                "limit": {"type": "integer", "description": "Max handoffs, default 10, max 50."},
            },
            "required": [],
        },
    },
]


# --------------------------------------------------------------------------- stdio loop

def send(message: dict) -> None:
    with _SEND_LOCK:
        sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def respond(mid, result) -> None:
    send({"jsonrpc": "2.0", "id": mid, "result": result})


def fail(mid, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}})


def _run_tool_call(message: dict) -> None:
    mid = message.get("id")
    params = message.get("params")
    if not isinstance(params, dict):
        params = {}
    name = params.get("name")
    args = params.get("arguments")
    if not isinstance(args, dict):
        args = {}
    started = time.monotonic()
    try:
        text, structured = call_tool(name, args)
        if _RECOVERY_NOTE:
            text = f"{text}\nNOTE: {_RECOVERY_NOTE}"
        result = {"content": [{"type": "text", "text": text}], "isError": False}
        if structured is not None:
            result["structuredContent"] = structured
        respond(mid, result)
        log(f"tools/call {name} ok in {time.monotonic() - started:.2f}s")
    except BoardError as exc:
        respond(mid, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
        log(f"tools/call {name} refused: {exc}")
    except Exception as exc:  # keep the server alive; report the failure
        log(f"tools/call {name} failed:\n{traceback.format_exc()}")
        respond(
            mid,
            {"content": [{"type": "text", "text": f"Internal error: {type(exc).__name__}: {exc}"}], "isError": True},
        )


def handle(message: dict) -> None:
    if not isinstance(message, dict):
        fail(None, -32600, "Invalid Request: expected a JSON object")
        return
    method = message.get("method")
    mid = message.get("id")
    params = message.get("params")
    if params is not None and not isinstance(params, dict):
        if mid is not None:
            fail(mid, -32602, "Invalid params: params must be an object")
        return
    if not isinstance(method, str) or not method:
        if mid is not None:
            fail(mid, -32600, "Invalid Request: method must be a non-empty string")
        return

    if method == "initialize":
        requested = (message.get("params") or {}).get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else PROTOCOL_VERSION
        instructions = OWNED_INSTRUCTIONS if _is_owned_process() else INSTRUCTIONS
        if _master_admin() is not None:
            instructions += MASTER_INSTRUCTIONS
        if _RECOVERY_NOTE:
            instructions += (
                "\n\nRECOVERY NOTICE: " + _RECOVERY_NOTE
                + ". The old file is kept as a backup; tell the human."
            )
        respond(
            mid,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "agent-board", "version": VERSION},
                "instructions": instructions,
            },
        )
        return

    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        return

    if mid is None:
        return

    if method == "ping":
        respond(mid, {})
        return

    if method == "tools/list":
        tools = TOOLS
        if _is_owned_process():
            tools = [tool for tool in TOOLS if tool["name"] not in OWNED_HIDDEN_TOOLS]
            if _master_admin() is not None:
                tools = tools + HANDOFF_TOOLS
        respond(mid, {"tools": tools})
        return

    if method in ("resources/list", "prompts/list"):
        respond(mid, {"resources": []} if method == "resources/list" else {"prompts": []})
        return

    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        args = params.get("arguments")
        if not isinstance(name, str) or not name.strip():
            fail(mid, -32602, "Invalid params: tools/call needs a string name")
            return
        if args is None:
            args = {}
        if not isinstance(args, dict):
            fail(mid, -32602, "Invalid params: tools/call arguments must be an object")
            return
        # one thread per call so a long board_wait never starves other requests
        threading.Thread(target=_run_tool_call, args=(message,), daemon=True).start()
        return

    fail(mid, -32601, f"Method not found: {method}")


def main(argv: list[str]) -> int:
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    init_db()
    log(f"agent-board {VERSION} started pid={os.getpid()} db={DB_PATH}")

    if "--self-test" in argv:
        return self_test()

    # The localhost web UI is on by default; --no-web or AGENT_BOARD_WEB=0 disables it.
    if "--no-web" not in argv:
        try:
            import webui

            webui.start_background(sys.modules[__name__])
        except Exception:
            log("web ui failed to start:\n" + traceback.format_exc())

    # readline(), not iteration: iteration may read ahead and delay a reply.
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            fail(None, -32700, "Parse error")
            continue
        if isinstance(message, list):
            if not message:
                fail(None, -32600, "Invalid Request: empty batch")
                continue
            for item in message:
                handle(item)
        else:
            handle(message)
    log("stdin closed; exiting")
    return 0


def self_test() -> int:
    print(f"agent-board {VERSION}")
    print(f"db: {DB_PATH} ({'exists' if DB_PATH.exists() else 'missing'})")
    print(f"log: {LOG_PATH}")

    def report(con: sqlite3.Connection):
        projects = [dict(row) for row in con.execute("SELECT id, name FROM projects ORDER BY id")]
        rooms = [dict(row) for row in con.execute("SELECT id, created_at, purpose, project FROM rooms ORDER BY id")]
        total = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        last = [
            dict(row)
            for row in con.execute("SELECT * FROM messages ORDER BY seq DESC LIMIT 5")
        ]
        return projects, rooms, total, last

    projects, rooms, total, last = _read(report)
    print(f"projects: {len(projects)}")
    for project in projects:
        print(f"  {project['id']} — {project['name'] or project['id']}")
    print(f"rooms: {len(rooms)}")
    for room in rooms:
        print(f"  #{room['id']} ({room['project'] or '(no project)'}) — {room['purpose'] or '(no purpose)'}")
    print(f"messages: {total}")
    for row in reversed(last):
        print(f"  {_render(row)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
