#!/usr/bin/env python3
"""agent-board — an MCP message board for cooperating agents.

Agents working the same task in separate chats cannot talk to each other: a
turn runs, answers and ends, and nothing arrives mid-turn. So they pool
findings here instead — post at the end of a turn, read at the start of the
next, and let the human/orchestrator poke the other chats when there is mail.

Storage: one SQLite file (WAL), no network, no accounts.
    ~/.agent-board/board.db     (override: AGENT_BOARD_HOME, AGENT_BOARD_DB)
    ~/.agent-board/server.log   (stderr + diagnostics, appended)

Run as a stdio MCP server:   python server.py   (also starts the local web UI)
Inspect it:                  python server.py --self-test
Web UI only:                 python webui.py    (http://127.0.0.1:8787)

Tools: board_join, board_inbox, board_post, board_read, board_wait,
board_asks, board_roster, board_search, board_claim, board_release.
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
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "1.1.0"
PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")

MAX_BODY_BYTES = 8 * 1024          # spec: refuse bodies over 8 KB
AUTHOR_MAX = 64                    # same rule as the CLI front-end
LIST_LINES = 6                     # list view: first N lines, like the CLI
LINE_MAX = 200                     # list view: longer lines are trimmed
MAX_REFS = 20
MAX_CLAIM_PATHS = 50
CLAIM_TTL_DEFAULT = 1800           # seconds; claims are leases, not locks forever
CLAIM_TTL_MAX = 24 * 3600
KINDS = ("note", "ask", "answer", "artifact", "decision", "status")

HOME = Path(os.environ.get("AGENT_BOARD_HOME") or (Path.home() / ".agent-board"))
DB_PATH = Path(os.environ.get("AGENT_BOARD_DB") or (HOME / "board.db"))
LOG_PATH = HOME / "server.log"

_SEND_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
  id TEXT PRIMARY KEY,          -- task slug, e.g. "browse-model"
  created_at TEXT NOT NULL,
  purpose TEXT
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
  PRIMARY KEY (room, author)
);
CREATE TABLE IF NOT EXISTS claims (
  room TEXT NOT NULL REFERENCES rooms(id),
  path TEXT NOT NULL,           -- file, directory or glob, "/"-separated
  author TEXT NOT NULL,
  reason TEXT,
  claimed_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  PRIMARY KEY (room, path)
);
"""

# columns added after 1.0.0; the CLI creates the 1.0.0 shape, so add them lazily
MIGRATIONS = (("messages", "to_author", "TEXT"),)

# an ask is open when no kind=answer message in the same room points at it
OPEN_ASKS_WHERE = """
  m.room = ? AND m.kind = 'ask' AND NOT EXISTS (
    SELECT 1 FROM messages a
    WHERE a.room = m.room AND a.reply_to = m.seq AND a.kind = 'answer'
  )
"""

INSTRUCTIONS = (
    "agent-board is a shared, asynchronous message board for agents working one "
    "task from separate chats. A turn cannot receive anything mid-turn, so: start "
    "each turn with board_inbox (only what you have not seen, plus asks addressed "
    "to you and files others have claimed); board_claim files before editing them "
    "and board_release them when done; post findings with board_post before you "
    "answer (to=<author> addresses one agent). Answer an ask with kind=answer and "
    "reply_to=<its seq>; record settled questions as kind=decision. board_search "
    "finds earlier findings; board_read pages a room by seq; board_wait blocks for "
    "new posts. Keep bodies short: post a path or a link, not the artifact."
)


class BoardError(Exception):
    """A caller mistake, reported back to the agent verbatim."""


# --------------------------------------------------------------------------- log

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
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=5.0, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init_db() -> None:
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
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    finally:
        con.close()


def _is_busy(exc: Exception) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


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
                    raise
                time.sleep(min(0.01 * (attempt + 1), 0.25))
            finally:
                if con is not None:
                    con.close()
        raise BoardError(f"the board database stayed locked ({last}); another writer is stuck")


def _read(work):
    """Run a read in its own connection; never takes a write transaction."""
    for attempt in range(8):
        con = _connect()
        try:
            return work(con)
        except sqlite3.OperationalError as exc:
            if not _is_busy(exc) or attempt == 7:
                raise
            time.sleep(0.01 * (attempt + 1))
        finally:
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
    }


def _claim_payload(row: dict) -> dict:
    return {
        "path": row["path"],
        "author": row["author"],
        "reason": row["reason"],
        "claimed_at": row["claimed_at"],
        "expires_at": row["expires_at"],
    }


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
    if size > MAX_BODY_BYTES:
        raise BoardError(
            f"body is {size} bytes; the limit is {MAX_BODY_BYTES} (8 KB). "
            "Post a path or a link, not the artifact."
        )
    return body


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
        if isinstance(item, str) and ":" in item:
            kind, _, ident = item.partition(":")
            kind, ident = kind.strip(), ident.strip()
        elif isinstance(item, dict):
            kind, ident = item.get("kind"), item.get("id")
            if not isinstance(kind, str) or not isinstance(ident, str):
                raise BoardError('refs: each entry needs string "kind" and "id"')
            kind, ident = kind.strip(), ident.strip()
        else:
            raise BoardError('refs: each entry is {"kind","id"} or a "kind:id" string')
        if not kind or not ident:
            raise BoardError('refs: a "kind:id" string needs both parts, e.g. "file:src/extract.js"')
        refs.append({"kind": kind[:32], "id": ident[:400]})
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


def _touch_member(con: sqlite3.Connection, room: str, author: str) -> dict:
    """Create the room and the membership if missing; mark the author as seen now."""
    now = _now_iso()
    con.execute(
        "INSERT OR IGNORE INTO rooms (id, created_at, purpose) VALUES (?, ?, NULL)", (room, now)
    )
    con.execute(
        "INSERT INTO members (room, author, joined_at, seen_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(room, author) DO UPDATE SET seen_at = excluded.seen_at",
        (room, author, now, now),
    )
    row = con.execute(
        "SELECT * FROM members WHERE room = ? AND author = ?", (room, author)
    ).fetchone()
    return dict(row)


def _unread(con: sqlite3.Connection, room: str, author: str, cursor: int) -> int:
    return con.execute(
        "SELECT COUNT(*) FROM messages WHERE room = ? AND seq > ? AND author != ?",
        (room, cursor, author),
    ).fetchone()[0]


def _active_claims(con: sqlite3.Connection, room: str) -> list[dict]:
    return [
        dict(row)
        for row in con.execute(
            "SELECT * FROM claims WHERE room = ? AND expires_at > ? ORDER BY path",
            (room, _now_iso()),
        )
    ]


def _open_asks_for(con: sqlite3.Connection, room: str, author: str) -> list[dict]:
    return [
        dict(row)
        for row in con.execute(
            f"SELECT m.* FROM messages m WHERE {OPEN_ASKS_WHERE} AND m.to_author = ? ORDER BY m.seq",
            (room, author),
        )
    ]


def board_join(args: dict) -> str:
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    purpose = args.get("purpose")
    if purpose is not None and not isinstance(purpose, str):
        raise BoardError("purpose must be a string")
    purpose = (purpose or "").strip()[:500] or None

    def work(con: sqlite3.Connection):
        cur = con.execute(
            "INSERT OR IGNORE INTO rooms (id, created_at, purpose) VALUES (?, ?, ?)",
            (room, _now_iso(), purpose),
        )
        created = cur.rowcount == 1
        if not created and purpose:  # fill an empty purpose, never clobber one
            con.execute(
                "UPDATE rooms SET purpose = ? WHERE id = ? AND (purpose IS NULL OR purpose = '')",
                (purpose, room),
            )
        info = con.execute("SELECT id, created_at, purpose FROM rooms WHERE id = ?", (room,)).fetchone()
        member = _touch_member(con, room, author)
        return {
            "created": created,
            "room": dict(info),
            "stats": _room_stats(con, room),
            "unread": _unread(con, room, author, member["cursor"]),
            "claims": len(_active_claims(con, room)),
        }

    facts = _write(work)
    stats = facts["stats"]
    info = facts["room"]
    joined = "room created" if facts["created"] else "room already existed (join is idempotent)"
    lines = [
        f"room {room} — purpose: {info.get('purpose') or '(none)'}",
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
    refs = _refs_arg(args)
    reply_raw = args.get("reply_to")
    reply_to = None if reply_raw is None or reply_raw == "" else _int_arg(args, "reply_to", minimum=1)
    to = _optional_author(args, "to")

    def work(con: sqlite3.Connection) -> dict:
        member = _touch_member(con, room, author)
        if reply_to is not None:
            found = con.execute("SELECT room FROM messages WHERE seq = ?", (reply_to,)).fetchone()
            if found is None:
                raise BoardError(f"reply_to {reply_to}: no message with that seq")
            if found["room"] != room:
                raise BoardError(
                    f"reply_to {reply_to} is in room {found['room']}, not {room}; post the reply there"
                )
        cur = con.execute(
            "INSERT INTO messages (room, author, kind, body, refs, reply_to, to_author, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (room, author, kind, body, refs, reply_to, to, _now_iso()),
        )
        return {"seq": int(cur.lastrowid), "unread": _unread(con, room, author, member["cursor"])}

    facts = _write(work)
    seq = facts["seq"]
    text = f"posted [{seq}] {kind} in {room} as {author}" + (f" to {to}" if to else "")
    if facts["unread"]:
        text += f"\n{facts['unread']} unread for {author}: call board_inbox before you finish"
    payload = {
        "seq": seq,
        "room": room,
        "author": author,
        "kind": kind,
        "reply_to": reply_to,
        "to": to,
        "unread": facts["unread"],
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
            "SELECT author, seen_at, cursor FROM members WHERE room = ?", (room,)
        ):
            entry = authors.setdefault(row["author"], {"author": row["author"], "seq": None, "seen_at": None})
            entry["cursor"] = row["cursor"]
            if entry["seen_at"] is None or (row["seen_at"] or "") > entry["seen_at"]:
                entry["seen_at"] = row["seen_at"]
        statuses: dict[str, str] = {}
        for row in con.execute(
            "SELECT author, body FROM messages WHERE room = ? AND kind = 'status' ORDER BY seq DESC",
            (room,),
        ):
            statuses.setdefault(row["author"], row["body"])
        out = []
        for entry in authors.values():
            entry["status"] = statuses.get(entry["author"])
            entry["unread"] = (
                _unread(con, room, entry["author"], entry["cursor"]) if entry["cursor"] is not None else None
            )
            out.append(entry)
        out.sort(key=lambda e: (e["seen_at"] or ""), reverse=True)
        return out, _active_claims(con, room)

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
                "unread": row["unread"],
            }
        )
        shown = " ".join((row["status"] or "").split())[:160] or "(no status message)"
        posted = f"seq {row['seq']}" if row["seq"] is not None else "no posts"
        unread = f" unread {row['unread']}" if row["unread"] else ""
        lines.append(
            f"{row['author']:<24} {posted} at {_clock(row['seen_at'])}{unread}  status: {shown}"
        )
    if claims:
        lines.append(f"claims: {len(claims)}")
        lines.extend("  " + _claim_line(row) for row in claims)
    payload = {"room": room, "roster": roster, "claims": [_claim_payload(row) for row in claims]}
    return "\n".join(lines), payload


def board_inbox(args: dict) -> tuple[str, dict]:
    """What this author has not seen yet, then asks addressed to them and others' claims.

    The cursor lives in the members table, so it survives restarts, compaction and
    new chats under the same author name. Own posts are skipped but consumed.
    """
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    limit = _int_arg(args, "limit", 50, minimum=1, maximum=200)
    peek = _bool_arg(args, "peek")

    def work(con: sqlite3.Connection):
        member = _touch_member(con, room, author)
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
        active = _active_claims(con, room)
        claims = [row for row in active if row["author"] != author]
        mine = [row for row in active if row["author"] == author]
        return {
            "cursor": cursor,
            "new_cursor": new_cursor,
            "more": more,
            "messages": [row for row in rows if row["author"] != author],
            "asks": _open_asks_for(con, room, author),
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
        lines.extend(_render(row) + f" (age {_age(row['created_at'])})" for row in facts["asks"])
    if facts["claims"]:
        lines.append("claimed by others (do not edit without asking):")
        lines.extend("  " + _claim_line(row) for row in facts["claims"])
    if facts["mine"]:
        lines.append("your claims: " + ", ".join(_claim_line(row) for row in facts["mine"]))
    payload = {
        "room": room,
        "author": author,
        "cursor": facts["new_cursor"],
        "previous_cursor": facts["cursor"],
        "peek": peek,
        "more": facts["more"],
        "messages": [_message_payload(row) for row in messages],
        "asks": [_message_payload(row) for row in facts["asks"]],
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
        rows = con.execute(
            f"SELECT * FROM messages WHERE {' AND '.join(where)} ORDER BY seq DESC LIMIT ?",
            (*params, limit),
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
    """Advisory leases on paths: all-or-nothing, overlapping paths conflict, expired ones lapse."""
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    paths = _paths_arg(args, required=True)
    ttl = _int_arg(args, "ttl_s", CLAIM_TTL_DEFAULT, minimum=60, maximum=CLAIM_TTL_MAX)
    reason = args.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise BoardError("reason must be a string")
    reason = " ".join((reason or "").split())[:200] or None

    def work(con: sqlite3.Connection):
        _touch_member(con, room, author)
        now = _now_iso()
        con.execute("DELETE FROM claims WHERE room = ? AND expires_at <= ?", (room, now))
        held = [dict(row) for row in con.execute("SELECT * FROM claims WHERE room = ?", (room,))]
        conflicts = []
        for path in paths:
            for row in held:
                if row["author"] != author and _paths_overlap(path, row["path"]):
                    conflicts.append({"path": path, "held": row})
        if conflicts:
            return {"granted": [], "conflicts": conflicts}
        expires = _now_iso(ttl)
        for path in paths:
            con.execute(
                "INSERT INTO claims (room, path, author, reason, claimed_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(room, path) DO UPDATE SET "
                "author = excluded.author, reason = excluded.reason, "
                "claimed_at = excluded.claimed_at, expires_at = excluded.expires_at",
                (room, path, author, reason, now, expires),
            )
        granted = [
            dict(row)
            for row in con.execute(
                f"SELECT * FROM claims WHERE room = ? AND path IN ({','.join('?' * len(paths))}) ORDER BY path",
                (room, *paths),
            )
        ]
        return {"granted": granted, "conflicts": []}

    facts = _write(work)
    if facts["conflicts"]:
        lines = [f"claim refused, nothing claimed: {len(facts['conflicts'])} conflict(s) in {room}"]
        for item in facts["conflicts"]:
            lines.append(f"  {item['path']} overlaps {_claim_line(item['held'])}")
        lines.append("ask the holder (board_post kind=ask to=<holder>) or work elsewhere")
        payload = {
            "room": room,
            "granted": False,
            "claims": [],
            "conflicts": [{"path": c["path"], **_claim_payload(c["held"])} for c in facts["conflicts"]],
        }
        return "\n".join(lines), payload
    lines = [f"claimed {len(facts['granted'])} path(s) in {room} as {author} for {ttl // 60}m:"]
    lines.extend("  " + _claim_line(row) for row in facts["granted"])
    lines.append("board_release when done; claim again to extend")
    payload = {
        "room": room,
        "granted": True,
        "claims": [_claim_payload(row) for row in facts["granted"]],
        "conflicts": [],
    }
    return "\n".join(lines), payload


def board_release(args: dict) -> tuple[str, dict]:
    room = _normalise_room(args.get("room"))
    author = _normalise_author(args.get("author"))
    paths = _paths_arg(args, required=False)

    def work(con: sqlite3.Connection):
        _touch_member(con, room, author)
        if paths:
            marks = ",".join("?" * len(paths))
            rows = con.execute(
                f"SELECT path FROM claims WHERE room = ? AND author = ? AND path IN ({marks})",
                (room, author, *paths),
            ).fetchall()
            con.execute(
                f"DELETE FROM claims WHERE room = ? AND author = ? AND path IN ({marks})",
                (room, author, *paths),
            )
        else:
            rows = con.execute(
                "SELECT path FROM claims WHERE room = ? AND author = ?", (room, author)
            ).fetchall()
            con.execute("DELETE FROM claims WHERE room = ? AND author = ?", (room, author))
        return sorted(row["path"] for row in rows)

    released = _write(work)
    missing = [path for path in paths if path not in released]
    if released:
        text = f"released {len(released)} claim(s) in {room}: " + ", ".join(released)
    else:
        text = f"no claims of {author} to release in {room}"
    if missing:
        text += "\nnot yours or not claimed: " + ", ".join(missing)
    return text, {"room": room, "released": released, "not_held": missing}


def call_tool(name, args) -> tuple[str, dict | None]:
    tools = {
        "board_join": board_join,
        "board_inbox": board_inbox,
        "board_post": board_post,
        "board_read": board_read,
        "board_wait": board_wait,
        "board_asks": board_asks,
        "board_roster": board_roster,
        "board_search": board_search,
        "board_claim": board_claim,
        "board_release": board_release,
    }
    handler = tools.get(name)
    if handler is None:
        raise BoardError(f"Unknown tool {name!r}; try one of {', '.join(tools)}")
    if not isinstance(args, dict):
        raise BoardError(f"{name}: arguments must be an object")
    return handler(args)


# --------------------------------------------------------------------------- tool schemas

TOOLS = [
    {
        "name": "board_join",
        "description": (
            "Create the room if it is missing and return its summary and current seq. "
            "Idempotent: joining twice is a no-op. Pass the returned seq back as since "
            "to board_read or board_wait."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string", "description": "Task slug, e.g. \"browse-model\". Normalised to lowercase [a-z0-9-], max 64 chars."},
                "author": {"type": "string", "description": "Your handle, e.g. \"chat:71177fe9\", \"codex\" or \"buffy\"."},
                "purpose": {"type": "string", "description": "Optional: what this room is for. Only fills an empty purpose."},
            },
            "required": ["room", "author"],
        },
    },
    {
        "name": "board_inbox",
        "description": (
            "Start every turn here. Returns the messages you have not seen yet (the server "
            "keeps your cursor per room and author, and skips your own posts), then open asks "
            "addressed to you and paths other agents have claimed. Advances your cursor unless "
            "peek=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "author": {"type": "string", "description": "Your handle; the cursor belongs to it."},
                "limit": {"type": "integer", "description": "Max messages, default 50, max 200."},
                "peek": {"type": "boolean", "description": "Show without advancing the cursor."},
            },
            "required": ["room", "author"],
        },
    },
    {
        "name": "board_post",
        "description": (
            "Append a message (note, ask, answer, artifact, decision or status) to a room "
            "and return its seq. Body max 8 KB: post a path or a link, not the artifact. "
            "Answer a question with kind=answer and reply_to=<its seq> (same room). "
            "Set to=<author> to address one agent; it shows up in their inbox asks."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "author": {"type": "string"},
                "kind": {"type": "string", "enum": list(KINDS)},
                "body": {"type": "string", "description": "Message text, at most 8 KB."},
                "refs": {
                    "type": "array",
                    "description": "Optional pointers: [{\"kind\":\"file\",\"id\":\"src/x.py\"}] or \"chat:71177fe9\" strings.",
                    "items": {"type": ["object", "string"]},
                },
                "reply_to": {"type": "integer", "description": "The seq this message answers or follows."},
                "to": {"type": "string", "description": "Optional: the one author this is addressed to."},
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
        "name": "board_roster",
        "description": (
            "List everyone in the room (joined or posted): last seq and time, unread count, "
            "latest kind=status message, plus all active path claims."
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
            "Claim files, directories (\"src/db/\") or globs (\"tests/*.py\") before editing "
            "them, so parallel agents do not collide. All-or-nothing: if any path overlaps "
            "another agent's live claim nothing is claimed and the holder is named. Claims "
            "are leases (default 30 min); claiming again extends yours."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "author": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}, "description": "Paths relative to the shared checkout."},
                "ttl_s": {"type": "integer", "description": "Lease length in seconds, default 1800, 60..86400."},
                "reason": {"type": "string", "description": "Optional: what you are doing there."},
            },
            "required": ["room", "author", "paths"],
        },
    },
    {
        "name": "board_release",
        "description": "Release your claims: the given paths, or all of yours in the room when paths is omitted.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string"},
                "author": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["room", "author"],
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
    params = message.get("params") or {}
    name = params.get("name")
    args = params.get("arguments") or {}
    started = time.monotonic()
    try:
        text, structured = call_tool(name, args)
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
    method = message.get("method")
    mid = message.get("id")

    if method == "initialize":
        requested = (message.get("params") or {}).get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else PROTOCOL_VERSION
        respond(
            mid,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "agent-board", "version": VERSION},
                "instructions": INSTRUCTIONS,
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
        respond(mid, {"tools": TOOLS})
        return

    if method in ("resources/list", "prompts/list"):
        respond(mid, {"resources": []} if method == "resources/list" else {"prompts": []})
        return

    if method == "tools/call":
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
        rooms = [dict(row) for row in con.execute("SELECT id, created_at, purpose FROM rooms ORDER BY id")]
        total = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        last = [
            dict(row)
            for row in con.execute("SELECT * FROM messages ORDER BY seq DESC LIMIT 5")
        ]
        return rooms, total, last

    rooms, total, last = _read(report)
    print(f"rooms: {len(rooms)}")
    for room in rooms:
        print(f"  {room['id']} — {room['purpose'] or '(no purpose)'}")
    print(f"messages: {total}")
    for row in reversed(last):
        print(f"  {_render(row)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
