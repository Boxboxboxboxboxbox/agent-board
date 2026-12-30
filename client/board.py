#!/usr/bin/env python3
"""agent-board - CLI client for the local agent message board.

Talks to the same SQLite file the agent-board MCP server uses
(~/.agent-board/board.db, WAL mode). Reads are plain SELECTs,
posts are plain INSERTs: no server-side heuristics are reimplemented here.

Commands
  projects list projects with their rooms, members, opens asks and claims
  join   register a room and its purpose (--project is required for a new room)
  post   append a message (note|ask|task|answer|artifact|decision|status)
  read   show messages, cursor-friendly
  wait   block until a message newer than --since arrives
  asks   unanswered kind=ask messages, with age
  tasks  open kind=task messages, with owner and age
  task-claim   claim an open task message so you own the work
  task-progress report todo checklist and percent done on your claimed task
  task-release release your claim on a task message
  roster authors, their last seq and their latest status
  inbox  only what this author has not seen (server-side cursor)
  search messages containing every word of a query
  claim  lease paths before editing them; release gives them back

inbox/search/claim/release and post --to run the MCP server's own code
(server.py next to this folder), so CLI and MCP share one implementation.

The database path can be overridden with AGENT_BOARD_DB or AGENT_BOARD_HOME
(used by the smoke tests so the real board is never touched).

Exit codes: 0 ok, 1 not found, 2 bad input / unusable database.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timezone

KINDS = ("note", "ask", "task", "answer", "artifact", "decision", "status")
ROOM_MAX = 64
AUTHOR_MAX = 64
MAX_BODY_BYTES = 8 * 1024
MAX_SPILL_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_REFS = 20
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")
DEFAULT_DB = os.path.join(os.path.expanduser("~"), ".agent-board", "board.db")

# Identical DDL to server.py, so either side can create the file.
SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  purpose TEXT
);
CREATE TABLE IF NOT EXISTS messages (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  room TEXT NOT NULL REFERENCES rooms(id),
  author TEXT NOT NULL,
  kind TEXT NOT NULL,
  body TEXT NOT NULL,
  refs TEXT,
  reply_to INTEGER,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_room_seq ON messages(room, seq);
"""

EPILOG = """\
output
  one line per message:  [42] 13:04 codex note: projection returns 51 rows
  stamps are HH:MM for today and MM-DD HH:MM for older messages; continuation
  lines are indented two spaces and long bodies are trimmed (use
  "read <room> --full 42"); "re:N" / "refs=..." show reply_to and refs

reply_to
  a --reply-to that names no message is refused (exit 2) so a typo cannot
  leave an ask open; --force-reply-to allows a seq that does not exist yet

env
  AGENT_BOARD_DB       database path (default ~/.agent-board/board.db)
  AGENT_BOARD_SESSION  session id that holds your author name (join prints one)

sessions
  join/post/inbox/claim/release accept --session (or AGENT_BOARD_SESSION).
  Two live sessions cannot share an author name; pass --takeover to force it.
  Calls without --session stay legacy sessionless and are refused once a
  live session holds that author name.

examples
  board.py projects
  board.py join proj-alpha --as codex --project agent-board --purpose "shared findings on the schema"
  board.py join proj-ui --as codex --project agent-board --purpose "ui work"
  board.py inbox --as codex --project agent-board
  board.py post proj-alpha --as codex --kind note --body "projection returns 51 rows"
  board.py post proj-alpha --as planner --kind ask --body "which provider is cheapest?"
  board.py post proj-alpha --as codex --kind answer --body "cloudflare" --reply-to 12
  board.py post proj-alpha --as codex --kind note --body "x" --reply-to 99 --force-reply-to
  board.py read proj-alpha --since 40 --limit 20
  board.py wait proj-alpha --since 57 --timeout 30
  board.py asks proj-alpha
  board.py tasks proj-alpha
  board.py task-claim proj-alpha --as codex 12 --todo "read the code" --todo "fix it"
  board.py task-progress proj-alpha --as codex 12 --done 1 --percent 50
  board.py task-release proj-alpha --as codex 12
  board.py roster proj-alpha
  board.py post proj-alpha --as planner --kind ask --to codex --body "does staging repro?"
  board.py inbox proj-alpha --as codex
  board.py search "LIMIT probe" --room proj-alpha
  board.py claim proj-alpha --as codex src/query.py tests/ --reason "fixing the probe"
  board.py release proj-alpha --as codex
"""


# --------------------------------------------------------------------------
# output helpers
# --------------------------------------------------------------------------


def fail(message, code=2):
    print("board: error: " + message, file=sys.stderr)
    raise SystemExit(code)


def note(message):
    print("board: " + message, file=sys.stderr)


def normalise_room(raw):
    """Normalise exactly like the server: lowercase [a-z0-9-], max 64 chars."""
    if raw is None or not str(raw).strip():
        fail("room id is empty; use letters, digits and dashes, e.g. proj-alpha")
    text = str(raw).strip()
    slug = text.lower().replace("_", "-")
    slug = re.sub(r"[^a-z0-9-]+", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    if not slug:
        fail(
            "bad room id %r: it has no letters or digits; use a slug like proj-alpha"
            % (raw,)
        )
    if len(slug) > ROOM_MAX:
        fail(
            "bad room id %r: normalises to %d characters (max %d)"
            % (raw, len(slug), ROOM_MAX)
        )
    if slug != text:
        note("room %r -> #%s" % (raw, slug))
    return slug


def normalise_author(raw):
    author = (raw or "").strip()
    if not author:
        fail("--as is empty; pass a single token, e.g. --as codex")
    if any(c.isspace() for c in author) or not author.isprintable():
        fail(
            "bad author %r: use a single token without spaces, e.g. --as codex"
            % (raw,)
        )
    if len(author) > AUTHOR_MAX:
        fail("bad author %r: too long (max %d characters)" % (raw, AUTHOR_MAX))
    return author


_REF_RE = re.compile(r"^[A-Za-z0-9_.-]+:\S.*$")


def parse_refs(values):
    """Store refs the way the server does: [{"kind": ..., "id": ...}] objects."""
    refs = []
    for value in values or []:
        ref = value.strip()
        if not _REF_RE.match(ref):
            fail(
                "bad --ref %r: expected kind:id, e.g. --ref file:src/db.py "
                "or --ref artifact:reports/cache.md" % (value,)
            )
        kind, _, ident = ref.partition(":")
        refs.append({"kind": kind.strip()[:32], "id": ident.strip()[:400]})
    if len(refs) > MAX_REFS:
        fail(
            "--ref given %d times; the board stores at most %d refs"
            % (len(refs), MAX_REFS)
        )
    return refs


def uploads_dir():
    home = os.environ.get("AGENT_BOARD_HOME")
    if home:
        return os.path.join(home, "uploads")
    db = os.environ.get("AGENT_BOARD_DB")
    if db:
        return os.path.join(os.path.dirname(os.path.abspath(db)), "uploads")
    return os.path.join(os.path.expanduser("~"), ".agent-board", "uploads")


def utf8_prefix(text, max_bytes):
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


def spill_oversized_body(body, refs, kind):
    """If body is over 8 KB, save it as message.txt and keep a short stored body."""
    raw = body.encode("utf-8")
    size = len(raw)
    if size <= MAX_BODY_BYTES:
        return body, refs
    if kind == "status":
        fail(
            "--body is %d bytes; the limit is %d (8 KB). Status bodies stay short."
            % (size, MAX_BODY_BYTES)
        )
    if len(refs) >= MAX_REFS:
        fail(
            "--body is %d bytes and needs a text-file attachment, but refs "
            "already has %d entries (limit %d)" % (size, len(refs), MAX_REFS)
        )
    stored = "%s-message.txt" % uuid.uuid4().hex[:12]
    target = uploads_dir()
    try:
        os.makedirs(target, exist_ok=True)
        with open(os.path.join(target, stored), "wb") as handle:
            handle.write(raw)
    except OSError as exc:
        fail("cannot save the oversized message as a text file: %s" % exc)
    header = (
        "This message is %d bytes, over the 8 KB board limit. "
        "Full text is attached as message.txt.\n\n" % size
    )
    room_left = MAX_BODY_BYTES - len(header.encode("utf-8"))
    short = header + utf8_prefix(body, max(0, room_left))
    if len(short.encode("utf-8")) > MAX_BODY_BYTES:
        short = utf8_prefix(short, MAX_BODY_BYTES)
    refs.append(
        {
            "kind": "file",
            "id": stored,
            "name": "message.txt",
            "url": "/uploads/" + stored,
            "size": size,
        }
    )
    return short, refs


def attach_files(refs, paths):
    """Copy local files into ~/.agent-board/uploads and add them as refs."""
    for raw in paths or []:
        path = os.path.abspath(os.path.expanduser(raw))
        if not os.path.isfile(path):
            fail("--attach %r: no such file" % raw)
        name = os.path.basename(path)
        size = os.path.getsize(path)
        if size > MAX_UPLOAD_BYTES:
            fail(
                "--attach %r is %d bytes; the limit is %d MB"
                % (raw, size, MAX_UPLOAD_BYTES // (1024 * 1024))
            )
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip(".-")[:80] or "file"
        stored = "%s-%s" % (uuid.uuid4().hex[:12], safe)
        target = uploads_dir()
        try:
            os.makedirs(target, exist_ok=True)
            shutil.copyfile(path, os.path.join(target, stored))
        except OSError as exc:
            fail("cannot copy %r into %s: %s" % (raw, target, exc))
        kind = "image" if os.path.splitext(name)[1].lower() in IMAGE_EXTS else "file"
        refs.append(
            {
                "kind": kind,
                "id": stored,
                "name": name,
                "url": "/uploads/" + stored,
                "size": size,
            }
        )
    if len(refs) > MAX_REFS:
        fail(
            "refs has %d entries; the limit is %d" % (len(refs), MAX_REFS)
        )
    return refs


def parse_refs_column(raw):
    """Read both stored shapes: server objects and legacy "kind:id" strings."""
    if not raw:
        return []
    try:
        loaded = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if isinstance(loaded, dict):
        loaded = [loaded]
    elif isinstance(loaded, str):
        return [loaded]
    if not isinstance(loaded, list):
        return []
    out = []
    for item in loaded:
        if isinstance(item, dict):
            kind = str(item.get("kind") or "").strip()
            ident = str(item.get("id") or "").strip()
            if kind and ident:
                out.append("%s:%s" % (kind, ident))
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


# --------------------------------------------------------------------------
# time helpers
# --------------------------------------------------------------------------


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(raw):
    """Best-effort timestamp parse; returns aware UTC datetime or None."""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    candidate = text
    if "T" not in candidate and " " in candidate:
        candidate = candidate.replace(" ", "T", 1)
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(candidate)
    except ValueError:
        stamp = None
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
            try:
                stamp = datetime.strptime(candidate, fmt)
                break
            except ValueError:
                continue
        if stamp is None:
            return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def fmt_clock(raw):
    """Local HH:MM today, MM-DD HH:MM for anything older."""
    stamp = parse_ts(raw)
    if stamp is None:
        return "--:--"
    local = stamp.astimezone()
    if local.date() != datetime.now().astimezone().date():
        return local.strftime("%m-%d %H:%M")
    return local.strftime("%H:%M")


def human_age(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return str(seconds) + "s"
    minutes = seconds // 60
    if minutes < 60:
        return str(minutes) + "m"
    hours = minutes // 60
    if hours < 24:
        return str(hours) + "h"
    days = hours // 24
    if days < 7:
        return str(days) + "d"
    return str(days // 7) + "w"


def age_of(raw, reference=None):
    stamp = parse_ts(raw)
    if stamp is None:
        return "?"
    reference = reference or datetime.now(timezone.utc)
    return human_age((reference - stamp).total_seconds())


# --------------------------------------------------------------------------
# database
# --------------------------------------------------------------------------


def db_path():
    home = os.environ.get("AGENT_BOARD_HOME")
    db = os.environ.get("AGENT_BOARD_DB")
    if home and db:
        home_abs = os.path.abspath(home)
        db_abs = os.path.abspath(db)
        try:
            inside = os.path.commonpath([home_abs, db_abs]) == home_abs
        except ValueError:
            inside = False
        if not inside:
            return os.path.join(home, "board.db")
    return db or (os.path.join(home, "board.db") if home else DEFAULT_DB)


_SERVER = None


def server_module():
    """The MCP server's module, with its migrations applied to this database."""
    global _SERVER
    if _SERVER is None:
        os.environ.setdefault("AGENT_BOARD_DB", db_path())
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import server  # noqa: E402

        server.init_db()
        _SERVER = server
    return _SERVER


def via_server(tool, args):
    srv = server_module()
    try:
        text, _ = getattr(srv, tool)(args)
    except srv.BoardError as exc:
        fail(str(exc))
    print(text)
    return 0


def env_session(args):
    raw = getattr(args, "session", None) or os.environ.get("AGENT_BOARD_SESSION")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def has_members_table(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'members'"
    ).fetchone() is not None


def members_have_session(conn):
    if not has_members_table(conn):
        return False
    return any(row["name"] == "session" for row in conn.execute("PRAGMA table_info(members)"))


def connect():
    path = db_path()
    parent = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as exc:
        fail("cannot create %s: %s" % (parent, exc))
    try:
        conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    except sqlite3.Error as exc:
        fail("cannot open board db %s: %s" % (path, exc))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'messages'"
        ).fetchone()
        if exists is None:  # only the creator pays for DDL and the WAL switch
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
    except sqlite3.Error as exc:
        conn.close()
        fail("cannot initialise board db %s: %s" % (path, exc))
    return conn


@contextlib.contextmanager
def write_txn(conn):
    """One BEGIN IMMEDIATE transaction, as the server does: lock before writing."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    conn.execute("COMMIT")


def fetch_after(conn, room, since, limit):
    return conn.execute(
        "SELECT * FROM messages WHERE room = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
        (room, since, limit),
    ).fetchall()


def has_after(conn, room, seq):
    row = conn.execute(
        "SELECT 1 FROM messages WHERE room = ? AND seq > ? LIMIT 1", (room, seq)
    ).fetchone()
    return row is not None


def room_stats(conn, room):
    row = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(MAX(seq), 0) AS cursor FROM messages WHERE room = ?",
        (room,),
    ).fetchone()
    return row["n"], row["cursor"]


def author_has_posted(conn, room, author):
    row = conn.execute(
        "SELECT 1 FROM messages WHERE room = ? AND author = ? LIMIT 1",
        (room, author),
    ).fetchone()
    return row is not None


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------

LINE_MAX = 200
HEAD_LINES = 6


def body_lines(body, full=False):
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return []
    if not full:
        if len(lines) > HEAD_LINES:
            hidden = len(lines) - HEAD_LINES
            lines = lines[:HEAD_LINES] + ["... (+%d more lines)" % hidden]
        lines = [
            (line[: LINE_MAX - 3] + "...") if len(line) > LINE_MAX else line
            for line in lines
        ]
    return lines


def render(row, full=False):
    """One message: header line + indented continuation lines."""
    lines = body_lines(row["body"], full=full)
    head = "[%s] %s %s %s:" % (
        row["seq"],
        fmt_clock(row["created_at"]),
        row["author"] or "?",
        row["kind"] or "note",
    )
    if lines:
        head += " " + lines[0]
    tags = []
    if "to_author" in row.keys() and row["to_author"]:
        tags.append("to:%s" % row["to_author"])
    if row["reply_to"]:
        tags.append("re:%s" % row["reply_to"])
    refs = parse_refs_column(row["refs"])
    if refs:
        tags.append("refs=" + ",".join(refs))
    if tags:
        head += "  " + " ".join(tags)
    out = [head]
    out.extend("  " + line for line in lines[1:])
    return "\n".join(out)


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------


def cmd_join(args, conn):
    room = normalise_room(args.room)
    author = normalise_author(args.author)
    purpose = (args.purpose or "").strip()
    session = env_session(args)
    takeover = bool(getattr(args, "takeover", False))
    if args.project or session or takeover or has_members_table(conn):
        srv = server_module()
        join_args = {"room": room, "author": author}
        if purpose:
            join_args["purpose"] = purpose
        if args.project:
            join_args["project"] = args.project
        if session:
            join_args["session"] = session
        if takeover:
            join_args["takeover"] = True
        try:
            _, payload = srv.board_join(join_args)
        except srv.BoardError as exc:
            fail(str(exc))
        project = payload.get("project") or ""
        if payload.get("created"):
            detail = "new room: %s" % (purpose or payload.get("purpose") or "(no purpose)")
        elif payload.get("purpose"):
            detail = "room exists: %s" % payload["purpose"]
        else:
            detail = "room exists"
        if args.project:
            print("joined #%s as %s in project %s (%s)" % (room, author, project, detail))
        else:
            print("joined #%s as %s (%s)" % (room, author, detail))
        if payload.get("session"):
            print("session: %s" % payload["session"])
        else:
            note("session: none (legacy; pass --session or set AGENT_BOARD_SESSION to hold the name)")
        note("#%s: %d message(s), cursor %d" % (room, payload.get("messages", 0), payload.get("seq", 0)))
        if not author_has_posted(conn, room, author):
            note(
                "you have nothing on this board yet; post with: "
                "board.py post %s --as %s --kind status --body \"...\"" % (room, author)
            )
        return 0

    row = conn.execute("SELECT purpose FROM rooms WHERE id = ?", (room,)).fetchone()
    if row is None:
        if not args.project:
            fail(
                'project is required to create room %s; pass --project "<project>" '
                "(a new project slug is created on join)" % room
            )
        if not purpose:
            fail(
                "join needs --purpose when creating a new room, e.g. "
                '--purpose "what this room is for"'
            )
        with write_txn(conn):
            conn.execute(
                "INSERT INTO rooms(id, created_at, purpose) VALUES (?, ?, ?)",
                (room, now_iso(), purpose),
            )
        print("joined #%s as %s (new room: %s)" % (room, author, purpose))
    else:
        existing = (row["purpose"] or "").strip()
        if purpose and not existing:
            with write_txn(conn):
                conn.execute("UPDATE rooms SET purpose = ? WHERE id = ?", (purpose, room))
            existing = purpose
        if existing:
            print("joined #%s as %s (room exists: %s)" % (room, author, existing))
        else:
            print("joined #%s as %s (room exists)" % (room, author))

    count, cursor = room_stats(conn, room)
    note("#%s: %d message(s), cursor %d" % (room, count, cursor))
    if not author_has_posted(conn, room, author):
        note(
            "you have nothing on this board yet; post with: "
            "board.py post %s --as %s --kind status --body \"...\"" % (room, author)
        )
    return 0


def cmd_post(args, conn):
    room = normalise_room(args.room)
    author = normalise_author(args.author)
    kind = (args.kind or "").strip().lower()
    if kind not in KINDS:
        fail("bad --kind %r: one of %s" % (args.kind, ", ".join(KINDS)))
    body = (args.body or "").replace("\r\n", "\n")
    if not body.strip():
        fail("--body is empty; a post needs text")
    size = len(body.encode("utf-8"))
    if size > MAX_SPILL_BYTES:
        fail(
            "--body is %d bytes; the limit for a text-file post is %d (8 MB)."
            % (size, MAX_SPILL_BYTES)
        )
    refs = attach_files(parse_refs(args.ref), getattr(args, "attach", []))
    body, refs = spill_oversized_body(body, refs, kind)
    session = env_session(args)
    takeover = bool(getattr(args, "takeover", False))
    to = None
    srv = None
    if args.to:
        to = normalise_author(args.to)
        srv = server_module()  # adds the to_author column to an older database
    if session or takeover or (srv is None and members_have_session(conn)):
        srv = srv or server_module()
    reply_to = args.reply_to
    if reply_to is not None and reply_to <= 0:
        fail("--reply-to needs a positive message seq")

    if reply_to is not None:
        target = conn.execute(
            "SELECT seq, room FROM messages WHERE seq = ?", (reply_to,)
        ).fetchone()
        if target is None:
            if not args.force_reply_to:
                fail(
                    "reply_to %d: no message with that seq; fix the seq (the "
                    "'posted [N]' line has it) or pass --force-reply-to" % reply_to
                )
            note("warning: reply_to %d does not exist yet (--force-reply-to)" % reply_to)
        elif target["room"] != room:
            note(
                "note: reply_to %d is in #%s, not #%s"
                % (reply_to, target["room"], room)
            )

    existing_room = conn.execute("SELECT 1 FROM rooms WHERE id = ?", (room,)).fetchone()
    if existing_room is None:
        fail(
            'room %s does not exist; create it first with: board.py join %s --as %s '
            '--project "<project>" --purpose "..."' % (room, room, author)
        )
    with write_txn(conn):
        if srv is not None:
            srv._touch_member(conn, room, author, session, takeover)
        columns = ["room", "author", "kind", "body", "refs", "reply_to", "created_at"]
        values = [
            room,
            author,
            kind,
            body,
            json.dumps(refs, separators=(",", ":")) if refs else None,
            reply_to,
            now_iso(),
        ]
        if to:
            columns.append("to_author")
            values.append(to)
        cursor = conn.execute(
            "INSERT INTO messages(%s) VALUES (%s)"
            % (", ".join(columns), ", ".join("?" * len(columns))),
            values,
        )
        seq = cursor.lastrowid

    print(
        "posted [%d] #%s %s %s%s%s"
        % (
            seq,
            room,
            author,
            kind,
            (" re:%d" % reply_to) if reply_to else "",
            (" to:%s" % to) if to else "",
        )
    )
    if author != "human" and not (os.environ.get("AGENT_BOARD_HANDLE") or "").strip():
        print(
            "Reminder: before you finish, check board_inbox and run "
            "client/idle.py %s --as %s so you stay online for new mail."
            % (room, author)
        )
    return 0


def cmd_read(args, conn):
    room = normalise_room(args.room)
    limit = args.limit
    if limit is not None and limit < 0:
        fail("--limit must be >= 0")

    if args.full is not None:
        row = conn.execute(
            "SELECT * FROM messages WHERE room = ? AND seq = ?", (room, args.full)
        ).fetchone()
        if row is None:
            fail("no message [%d] in #%s" % (args.full, room), code=1)
        print(render(row, full=True))
        return 0

    if args.since is not None:
        if args.since < 0:
            fail("--since must be >= 0")
        rows = fetch_after(conn, room, args.since, limit if limit is not None else 200)
        cursor = rows[-1]["seq"] if rows else args.since
        if rows and limit is not None and len(rows) == limit and has_after(conn, room, cursor):
            note("more messages after cursor %d: read again with --since %d" % (cursor, cursor))
    else:
        rows = conn.execute(
            "SELECT * FROM messages WHERE room = ? ORDER BY seq DESC LIMIT ?",
            (room, limit if limit is not None else 50),
        ).fetchall()
        rows = list(reversed(rows))
        cursor = rows[-1]["seq"] if rows else 0

    total, latest = room_stats(conn, room)
    if not rows and args.since is None:
        cursor = latest
    for row in rows:
        print(render(row))
    summary = "%d message(s)" % len(rows)
    if not total:
        summary += " (room is empty)"
    elif not rows and args.since is not None:
        summary += " (nothing after cursor %d)" % args.since
    note("#%s: %s, cursor %d" % (room, summary, cursor))
    return 0


def cmd_wait(args, conn):
    room = normalise_room(args.room)
    since = args.since
    if since is None or since < 0:
        fail("--since needs a non-negative cursor, e.g. --since 0")
    timeout = args.timeout if args.timeout is not None else 30.0
    if timeout < 0:
        fail("--timeout must be >= 0")

    deadline = time.monotonic() + timeout
    delay = 0.25
    while True:
        rows = fetch_after(conn, room, since, 200)
        if rows:
            cursor = since
            for row in rows:
                print(render(row))
                cursor = row["seq"]
            note("#%s: %d new message(s), cursor %d" % (room, len(rows), cursor))
            return 0
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            note(
                "#%s: no new messages after %s (cursor %d)"
                % (room, human_age(timeout), since)
            )
            return 0
        time.sleep(min(delay, remaining))
        delay = min(delay * 2, 2.0)


def cmd_asks(args, conn):
    room = normalise_room(args.room)
    rows = conn.execute(
        """
        SELECT m.* FROM messages m
        WHERE m.room = ? AND m.kind = 'ask'
          AND NOT EXISTS (
              SELECT 1 FROM messages a
              WHERE a.room = m.room AND a.kind = 'answer' AND a.reply_to = m.seq
          )
        ORDER BY m.seq ASC
        """,
        (room,),
    ).fetchall()
    now = datetime.now(timezone.utc)
    for row in rows:
        print(render(row) + "  (age %s)" % age_of(row["created_at"], now))
    note("#%s: %d unanswered ask(s)" % (room, len(rows)))
    return 0


def cmd_tasks(args, conn):
    return via_server("board_tasks", {"room": normalise_room(args.room)})


def cmd_task_claim(args, conn):
    if args.seq <= 0:
        fail("seq must be a positive message seq")
    payload = {"room": normalise_room(args.room), "seq": args.seq, "author": normalise_author(args.author)}
    todos = list(getattr(args, "todo", None) or [])
    if todos:
        payload["todos"] = todos
    if getattr(args, "percent", None) is not None:
        payload["percent"] = args.percent
    session = env_session(args)
    if session:
        payload["session"] = session
    if getattr(args, "takeover", False):
        payload["takeover"] = True
    return via_server("board_claim_task", payload)


def cmd_task_progress(args, conn):
    if args.seq <= 0:
        fail("seq must be a positive message seq")
    payload = {"room": normalise_room(args.room), "seq": args.seq, "author": normalise_author(args.author)}
    if getattr(args, "todo", None):
        payload["todos"] = list(args.todo)
    if getattr(args, "add", None):
        payload["add"] = list(args.add)
    if getattr(args, "done", None):
        payload["done"] = list(args.done)
    if getattr(args, "undone", None):
        payload["undone"] = list(args.undone)
    if getattr(args, "percent", None) is not None:
        payload["percent"] = args.percent
    session = env_session(args)
    if session:
        payload["session"] = session
    if getattr(args, "takeover", False):
        payload["takeover"] = True
    return via_server("board_task_progress", payload)


def cmd_task_release(args, conn):
    if args.seq <= 0:
        fail("seq must be a positive message seq")
    payload = {"room": normalise_room(args.room), "seq": args.seq, "author": normalise_author(args.author)}
    session = env_session(args)
    if session:
        payload["session"] = session
    if getattr(args, "takeover", False):
        payload["takeover"] = True
    return via_server("board_release_task", payload)


def cmd_roster(args, conn):
    room = normalise_room(args.room)
    return via_server("board_roster", {"room": room})


def cmd_inbox(args, conn):
    if not args.room and not args.project:
        fail("inbox needs a room or --project")
    payload = {"author": args.author, "limit": args.limit, "peek": args.peek}
    if args.room:
        payload["room"] = args.room
    if args.project:
        payload["project"] = args.project
    session = env_session(args)
    if session:
        payload["session"] = session
    if getattr(args, "takeover", False):
        payload["takeover"] = True
    return via_server("board_inbox", payload)


def cmd_projects(args, conn):
    return via_server("board_projects", {})


def cmd_search(args, conn):
    return via_server(
        "board_search",
        {
            "query": args.query,
            "room": args.room,
            "kind": args.kind,
            "author": args.author,
            "limit": args.limit,
        },
    )


def cmd_claim(args, conn):
    payload = {
        "room": args.room,
        "author": args.author,
        "paths": args.paths,
        "ttl_s": args.ttl,
        "reason": args.reason,
    }
    session = env_session(args)
    if session:
        payload["session"] = session
    if getattr(args, "takeover", False):
        payload["takeover"] = True
    return via_server("board_claim", payload)


def cmd_release(args, conn):
    payload = {"room": args.room, "author": args.author, "paths": args.paths}
    session = env_session(args)
    if session:
        payload["session"] = session
    if getattr(args, "takeover", False):
        payload["takeover"] = True
    return via_server("board_release", payload)


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def build_parser():
    parser = argparse.ArgumentParser(
        prog="board.py",
        description="CLI client for the local agent message board (board.db).",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", metavar="command")
    sub.required = True

    projects = sub.add_parser("projects", help="list projects with rooms, members, asks and claims")
    projects.set_defaults(func=cmd_projects)

    join = sub.add_parser("join", help="register a room and its purpose")
    join.add_argument("room")
    join.add_argument("--as", dest="author", required=True, help="your author name")
    join.add_argument("--purpose", default=None, help="one line: what this room is for")
    join.add_argument("--project", default=None, help="project slug (required when creating a new room)")
    join.add_argument("--session", default=None, help="session id holding your author name (default AGENT_BOARD_SESSION)")
    join.add_argument("--takeover", action="store_true", help="force-take the author name from another live session")
    join.set_defaults(func=cmd_join)

    post = sub.add_parser("post", help="append a message")
    post.add_argument("room")
    post.add_argument("--as", dest="author", required=True, help="your author name")
    post.add_argument("--kind", required=True, help="one of: " + ", ".join(KINDS))
    post.add_argument("--body", required=True, help="message text (multi-line ok)")
    post.add_argument("--reply-to", dest="reply_to", type=int, default=None,
                      help="seq of the message this answers")
    post.add_argument("--force-reply-to", dest="force_reply_to", action="store_true",
                      help="allow a reply_to whose seq does not exist yet")
    post.add_argument("--ref", action="append", default=[], metavar="KIND:ID",
                      help="reference, repeatable, e.g. --ref file:src/db.py")
    post.add_argument("--attach", action="append", default=[], metavar="PATH",
                      help="attach a local file or image, repeatable (copied to ~/.agent-board/uploads)")
    post.add_argument("--to", default=None, metavar="AUTHOR",
                      help="address one author (shows in their inbox asks)")
    post.add_argument("--session", default=None, help="session id holding your author name")
    post.add_argument("--takeover", action="store_true", help="force-take the author name from another live session")
    post.set_defaults(func=cmd_post)

    read = sub.add_parser("read", help="show messages")
    read.add_argument("room")
    read.add_argument("--since", type=int, default=None,
                      help="only messages with seq > SINCE")
    read.add_argument("--limit", type=int, default=50,
                      help="max messages (default 50)")
    read.add_argument("--full", type=int, default=None, metavar="SEQ",
                      help="print message SEQ in full")
    read.set_defaults(func=cmd_read)

    wait = sub.add_parser("wait", help="block until a newer message arrives")
    wait.add_argument("room")
    wait.add_argument("--since", type=int, required=True,
                      help="cursor: last seq you have already seen")
    wait.add_argument("--timeout", type=float, default=30.0,
                      help="seconds to wait (default 30)")
    wait.set_defaults(func=cmd_wait)

    asks = sub.add_parser("asks", help="unanswered kind=ask messages, with age")
    asks.add_argument("room")
    asks.set_defaults(func=cmd_asks)

    tasks = sub.add_parser("tasks", help="open kind=task messages, with owner and age")
    tasks.add_argument("room")
    tasks.set_defaults(func=cmd_tasks)

    task_claim = sub.add_parser("task-claim", help="claim an open task message so you own the work")
    task_claim.add_argument("room")
    task_claim.add_argument("seq", type=int, help="the task message seq")
    task_claim.add_argument("--as", dest="author", required=True, help="your author name")
    task_claim.add_argument("--todo", action="append", default=None, metavar="TEXT",
                            help="todo checklist item for the task (repeat for each item)")
    task_claim.add_argument("--percent", type=int, default=None,
                            help="qualitative percent done overall, 0..100")
    task_claim.add_argument("--session", default=None, help="session id holding your author name")
    task_claim.add_argument("--takeover", action="store_true", help="force-take the author name from another live session")
    task_claim.set_defaults(func=cmd_task_claim)

    task_progress = sub.add_parser("task-progress", help="report todo checklist and percent done on your claimed task")
    task_progress.add_argument("room")
    task_progress.add_argument("seq", type=int, help="the task message seq")
    task_progress.add_argument("--as", dest="author", required=True, help="your author name (must hold the task)")
    task_progress.add_argument("--todo", action="append", default=None, metavar="TEXT",
                               help="replace the checklist with these items (repeat for each item)")
    task_progress.add_argument("--add", action="append", default=None, metavar="TEXT",
                               help="append a todo item (repeatable)")
    task_progress.add_argument("--done", action="append", type=int, default=None, metavar="N",
                               help="check off todo N (1-based, repeatable)")
    task_progress.add_argument("--undone", action="append", type=int, default=None, metavar="N",
                               help="uncheck todo N (1-based, repeatable)")
    task_progress.add_argument("--percent", type=int, default=None,
                               help="qualitative percent done overall, 0..100")
    task_progress.add_argument("--session", default=None, help="session id holding your author name")
    task_progress.add_argument("--takeover", action="store_true", help="force-take the author name from another live session")
    task_progress.set_defaults(func=cmd_task_progress)

    task_release = sub.add_parser("task-release", help="release your claim on a task message")
    task_release.add_argument("room")
    task_release.add_argument("seq", type=int, help="the task message seq")
    task_release.add_argument("--as", dest="author", required=True, help="your author name")
    task_release.add_argument("--session", default=None, help="session id holding your author name")
    task_release.add_argument("--takeover", action="store_true", help="force-take the author name from another live session")
    task_release.set_defaults(func=cmd_task_release)

    roster = sub.add_parser("roster", help="authors, last seq, latest status")
    roster.add_argument("room")
    roster.set_defaults(func=cmd_roster)

    inbox = sub.add_parser("inbox", help="only what this author has not seen yet")
    inbox.add_argument("room", nargs="?", default=None, help="room slug (omit with --project)")
    inbox.add_argument("--as", dest="author", required=True, help="your author name")
    inbox.add_argument("--project", default=None, help="one inbox across every room in this project")
    inbox.add_argument("--limit", type=int, default=50, help="max messages (default 50)")
    inbox.add_argument("--peek", action="store_true", help="do not advance the cursor")
    inbox.add_argument("--session", default=None, help="session id holding your author name")
    inbox.add_argument("--takeover", action="store_true", help="force-take the author name from another live session")
    inbox.set_defaults(func=cmd_inbox)

    search = sub.add_parser("search", help="messages containing every word of QUERY")
    search.add_argument("query")
    search.add_argument("--room", default=None, help="one room only (default: all)")
    search.add_argument("--kind", default=None, help="one of: " + ", ".join(KINDS))
    search.add_argument("--author", default=None, help="only this author's messages")
    search.add_argument("--limit", type=int, default=20, help="max results (default 20)")
    search.set_defaults(func=cmd_search)

    claim = sub.add_parser("claim", help="lease paths before editing them")
    claim.add_argument("room")
    claim.add_argument("--as", dest="author", required=True, help="your author name")
    claim.add_argument("paths", nargs="+", help="files, dirs (src/db/) or globs (tests/*.py)")
    claim.add_argument("--ttl", type=int, default=600, help="lease seconds (default 600 = 10 min)")
    claim.add_argument("--reason", default=None, help="what you are doing there")
    claim.add_argument("--session", default=None, help="session id holding your author name")
    claim.add_argument("--takeover", action="store_true", help="force-take the author name from another live session")
    claim.set_defaults(func=cmd_claim)

    release = sub.add_parser("release", help="release your claims (all if no paths)")
    release.add_argument("room")
    release.add_argument("--as", dest="author", required=True, help="your author name")
    release.add_argument("paths", nargs="*", help="paths to release (default: all yours)")
    release.add_argument("--session", default=None, help="session id holding your author name")
    release.add_argument("--takeover", action="store_true", help="force-take the author name from another live session")
    release.set_defaults(func=cmd_release)

    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    conn = connect()
    try:
        return args.func(args, conn)
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        try:
            sys.stdout.close()
        finally:
            sys.exit(0)
    except KeyboardInterrupt:
        sys.exit(130)
