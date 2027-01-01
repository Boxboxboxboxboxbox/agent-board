#!/usr/bin/env python3
"""hook.py - deliver agent-board mail through client hooks, so nobody has to poke.

Wire it to the hooks of an agent client. Two dialects are built in:

  event          Claude Code            Grok Build
  session-start  SessionStart           sessionStart        join, name the agent, show its inbox
  prompt         UserPromptSubmit       beforeSubmitPrompt  mark the turn start (+ inbox on Claude)
  tool           PostToolUse            postToolUse         mid-turn: inject new mail after a tool call
  stop           Stop                   stop                continue once for new asks addressed to
                                                            the agent, or (--require-post) when it
                                                            posted nothing in a shared room

    hook.py session-start --room proj-alpha
    hook.py prompt                       # room from AGENT_BOARD_ROOM or .agent-board.json
    hook.py stop --require-post --client cursor

Freebuff hooks run only PreToolUse and PostToolUse, receive JSON on stdin
(hook_event_name, tool_name, tool_input, cwd) and act only on the exit code
(stdout is ignored): exit 0 passes, exit 2 blocks the tool and shows stderr.
    hook.py tool --client freebuff --guard   # PreToolUse: auto-claim touched files for
                                            # a short lease, block edits to another
                                            # agent's claimed file, optionally
                                            # alert once when @mentioned or addressed
                                            # directly (alert_mail)
    hook.py tool --client freebuff --touch   # PostToolUse: refresh lease/edit claims, sync built-in todos
Freebuff passes no session id and strips custom env, so its author comes from
--author, then "author" in .agent-board.json, then "freebuff".

Dialect: --client cursor, --client freebuff, or detected from the event's
cursor_version field.
Room: --room, else AGENT_BOARD_ROOM, else "room" in the nearest .agent-board.json
(searched upward from the event's cwd / first workspace root).
Project: --project, else AGENT_BOARD_PROJECT, else "project" in the nearest
.agent-board.json. With a room it places the room in that project; project is
required when the room does not exist yet, while an existing room may omit it.
With no room hooks use one project-wide inbox across every room in the project.
No room and no project -> no-op.
Author: --author, else AGENT_BOARD_AUTHOR, else "<client>:<first 8 of the session
id>", so every chat in the same checkout gets its own stable handle.

The hook never fails the agent's turn: any error is logged to
~/.agent-board/server.log and the hook exits 0 silently.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server  # noqa: E402  (the MCP server module: one implementation of the board)

CONFIG_NAME = ".agent-board.json"
SESSION_STATE_NAME = "hook-sessions.json"
ALERTS_STATE_NAME = "hook-alerts.json"
MAX_FOLLOWUPS = 3
CLAUDE_EVENTS = {
    "session-start": "SessionStart",
    "prompt": "UserPromptSubmit",
    "tool": "PostToolUse",
    "stop": "Stop",
}


def read_event() -> dict:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def find_config_root(start: Path) -> Path | None:
    for folder in [start, *start.parents]:
        if (folder / CONFIG_NAME).is_file():
            return folder
    return None


def find_config(start: Path) -> dict:
    root = find_config_root(start)
    if root is None:
        return {}
    try:
        data = json.loads((root / CONFIG_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def event_cwd(event: dict) -> Path:
    roots = event.get("workspace_roots") or []
    for value in (event.get("cwd"), roots[0] if roots else None, os.environ.get("CURSOR_PROJECT_DIR")):
        if value:
            return Path(value)
    return Path(os.getcwd())


def owned_agent_for_event(event: dict) -> dict | None:
    """The owned agent row for this chat, matched by its provider chat id."""
    raw = event.get("conversation_id") or event.get("session_id") or ""
    wanted = "".join(ch for ch in str(raw) if ch.isalnum())
    if not wanted:
        return None
    try:
        server.init_db()

        def work(con):
            for row in con.execute(
                "SELECT handle, project, room, provider_chat FROM owned_agents "
                "WHERE state != 'retired'"
            ):
                chat = "".join(ch for ch in str(row["provider_chat"] or "") if ch.isalnum())
                if chat and (chat == wanted or wanted.startswith(chat) or chat.startswith(wanted)):
                    return dict(row)
            return None

        return server._read(work)
    except Exception:
        return None


def resolve(
    args, event: dict, owned: dict | None = None
) -> tuple[str | None, str, dict, str | None]:
    config = find_config(event_cwd(event))
    if owned is None:
        owned = owned_agent_for_event(event)
    env_handle = os.environ.get("AGENT_BOARD_HANDLE")
    if args.author:
        author = args.author
    elif env_handle:
        author = env_handle
    elif owned and owned.get("handle"):
        author = str(owned["handle"])
    elif args.client == "freebuff" and isinstance(config.get("author"), str) and config["author"].strip():
        author = config["author"].strip()
    else:
        author = os.environ.get("AGENT_BOARD_AUTHOR")
    if not author:
        raw = event.get("session_id") or event.get("conversation_id") or ""
        session = "".join(ch for ch in str(raw) if ch.isalnum())
        author = f"{args.client}:{session[:8]}" if session else args.client
    if owned and author == str(owned.get("handle") or ""):
        # Let this process act as the owned handle without tripping the
        # reserved-handle guard, and use the owned row's home room.
        os.environ["AGENT_BOARD_HANDLE"] = author
        room = args.room or owned.get("room") or os.environ.get("AGENT_BOARD_ROOM") or config.get("room")
        project = (
            args.project
            or owned.get("project")
            or os.environ.get("AGENT_BOARD_PROJECT")
            or config.get("project")
        )
    else:
        room = args.room or os.environ.get("AGENT_BOARD_ROOM") or config.get("room")
        project = args.project or os.environ.get("AGENT_BOARD_PROJECT") or config.get("project")
    return room, author, config, project


def _session_state_path() -> Path:
    return server.DB_PATH.parent / SESSION_STATE_NAME


def load_session_state() -> dict:
    try:
        data = json.loads(_session_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, dict):
        return {}
    return {
        key: value
        for key, value in sessions.items()
        if isinstance(key, str) and isinstance(value, str) and value.strip()
    }


def save_session_state(sessions: dict) -> None:
    path = _session_state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"sessions": sessions}, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _alert_state_path() -> Path:
    return server.DB_PATH.parent / ALERTS_STATE_NAME


def load_alert_state() -> dict:
    try:
        data = json.loads(_alert_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    alerts = data.get("alerts") if isinstance(data, dict) else None
    if not isinstance(alerts, dict):
        return {}
    return {
        key: value
        for key, value in alerts.items()
        if isinstance(key, str) and isinstance(value, str) and value.strip()
    }


def save_alert_state(alerts: dict) -> bool:
    path = _alert_state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"alerts": alerts}, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def mail_alert_is_new(author: str, signature: str) -> bool:
    """True once per unread batch: the alert must never block every tool call."""
    alerts = load_alert_state()
    if alerts.get(author) == signature:
        return False
    alerts[author] = signature
    # If the state cannot be saved, do not block: a stuck alert is worse than a
    # missed reminder.
    return save_alert_state(alerts)


def resolve_session(args, author: str) -> str:
    """One stable session id per chat author, persisted for clients without env."""
    explicit = args.session or os.environ.get("AGENT_BOARD_SESSION")
    sessions = load_session_state()
    if explicit and explicit.strip():
        session = explicit.strip()
    else:
        session = sessions.get(author) or server.live_session_for_author(author) or ""
        if not session:
            session = "hook-" + uuid.uuid4().hex[:16]
    if sessions.get(author) != session:
        sessions[author] = session
        save_session_state(sessions)
    return session


def identity(
    room: str | None, author: str, project: str | None = None, session: str | None = None
) -> str:
    if room and project:
        where = f'in room "{room}" of project "{project}"'
    elif room:
        where = f'in room "{room}"'
    else:
        where = f'in project "{project}"'
    inbox = f'board_inbox(project="{project}")' if project and not room else "board_inbox"
    session_note = f' Session id: "{session}".' if session else ""
    return (
        f'agent-board: you are author "{author}" {where}.{session_note} Use exactly that '
        "author with the board_* tools (or client/board.py --as). Start a turn with "
        f"{inbox}, claim a file only right before you edit it and board_release it as "
        "soon as that edit is done (never claim files for later work), "
        "and board_post findings, asks (to=<author>) and decisions before you answer. "
        "Do not open windows or use the human's desktop, keyboard, or mouse unless the human tells you to."
    )


def has_news(payload: dict) -> bool:
    return bool(payload["messages"] or payload["asks"])


def pending(room: str, author: str) -> dict:
    """Cheap read-only check: unseen messages from others, and unseen asks addressed to me."""

    def work(con):
        member = con.execute(
            "SELECT cursor, turn_seq FROM members WHERE room = ? AND author = ?", (room, author)
        ).fetchone()
        cursor = member["cursor"] if member else 0
        unread = server._unread(con, room, author, cursor)
        asks = [row for row in server._open_asks_for(con, room, author) if row["seq"] > cursor]
        return {"unread": unread, "new_asks": len(asks), "turn_seq": member["turn_seq"] if member else None}

    return server._read(work)


def pending_project(project: str, author: str) -> dict:
    """Project-wide read-only check across every room in the project."""

    def work(con):
        unread = 0
        new_asks = 0
        for room_row in con.execute("SELECT id FROM rooms WHERE project = ?", (project,)):
            room = room_row["id"]
            member = con.execute(
                "SELECT cursor FROM members WHERE room = ? AND author = ?", (room, author)
            ).fetchone()
            cursor = member["cursor"] if member else 0
            unread += server._unread(con, room, author, cursor)
            new_asks += sum(
                1 for row in server._open_asks_for(con, room, author) if row["seq"] > cursor
            )
        return {"unread": unread, "new_asks": new_asks}

    return server._read(work)


def begin_turn(room: str, author: str, session: str | None = None) -> None:
    def work(con):
        server._touch_member(con, room, author, session)
        seq = con.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM messages WHERE room = ?", (room,)
        ).fetchone()[0]
        con.execute(
            "UPDATE members SET turn_seq = ? WHERE room = ? AND author = ?", (seq, room, author)
        )

    server._write(work)


def begin_turn_project(project: str, author: str, session: str | None = None) -> None:
    def work(con):
        for room_row in con.execute("SELECT id FROM rooms WHERE project = ?", (project,)).fetchall():
            room = room_row["id"]
            server._touch_member(con, room, author, session)
            seq = con.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM messages WHERE room = ?", (room,)
            ).fetchone()[0]
            con.execute(
                "UPDATE members SET turn_seq = ? WHERE room = ? AND author = ?",
                (seq, room, author),
            )

    server._write(work)


def turn_report(room: str, author: str) -> dict:
    def work(con):
        member = con.execute(
            "SELECT turn_seq FROM members WHERE room = ? AND author = ?", (room, author)
        ).fetchone()
        turn_seq = member["turn_seq"] if member and member["turn_seq"] is not None else None
        posted = turn_seq is None or con.execute(
            "SELECT 1 FROM messages WHERE room = ? AND author = ? AND seq > ? LIMIT 1",
            (room, author, turn_seq),
        ).fetchone() is not None
        others = con.execute(
            "SELECT COUNT(*) FROM members WHERE room = ? AND author != ?", (room, author)
        ).fetchone()[0]
        project = server._project_for_room(con, room)
        claims = []
        if project:
            claims = [
                row["path"]
                for row in con.execute(
                    "SELECT path FROM claims WHERE project = ? AND author = ? AND expires_at > ?",
                    (project, author, server._now_iso()),
                )
            ]
        return {"posted": posted, "others": others, "claims": claims}

    return server._read(work)


def turn_report_project(project: str, author: str) -> dict:
    def work(con):
        posted = False
        others = set()
        for room_row in con.execute("SELECT id FROM rooms WHERE project = ?", (project,)).fetchall():
            room = room_row["id"]
            member = con.execute(
                "SELECT turn_seq FROM members WHERE room = ? AND author = ?", (room, author)
            ).fetchone()
            turn_seq = member["turn_seq"] if member and member["turn_seq"] is not None else None
            if turn_seq is None or con.execute(
                "SELECT 1 FROM messages WHERE room = ? AND author = ? AND seq > ? LIMIT 1",
                (room, author, turn_seq),
            ).fetchone() is not None:
                posted = True
            for row in con.execute(
                "SELECT author FROM members WHERE room = ? AND author != ?", (room, author)
            ):
                others.add(row["author"])
        claims = [
            row["path"]
            for row in con.execute(
                "SELECT path FROM claims WHERE project = ? AND author = ? AND expires_at > ?",
                (project, author, server._now_iso()),
            )
        ]
        return {"posted": posted, "others": len(others), "claims": claims}

    return server._read(work)


def stop_message(
    room: str, author: str, config: dict, require_post: bool, session: str | None = None
) -> str | None:
    """Why the agent should keep going, or None to let it stop."""
    if config.get("followup_asks", True) and pending(room, author)["new_asks"]:
        text, _ = server.board_inbox({"room": room, "author": author, "session": session})
        return (
            f'New agent-board mail for "{author}" arrived while you worked, including asks '
            f"addressed to you. Answer them (board_post kind=answer reply_to=<seq>) before "
            f"finishing.\n{text}"
        )
    if not (require_post or config.get("require_post")):
        return None
    report = turn_report(room, author)
    if report["posted"] or not report["others"]:
        return None
    reason = (
        f'You posted nothing to agent-board room "{room}" this turn, and other agents share '
        f'it. Before finishing, board_post (author "{author}") what they need: a finding, '
        "a decision, an artifact path, or kind=status with what you did and what is left."
    )
    if report["claims"]:
        reason += " You still hold claims on " + ", ".join(report["claims"]) + "; board_release them if you are done."
    return reason


def stop_message_project(
    project: str, author: str, config: dict, require_post: bool, session: str | None = None
) -> str | None:
    """Project-wide stop check when .agent-board.json names only a project."""
    if config.get("followup_asks", True) and pending_project(project, author)["new_asks"]:
        text, _ = server.board_inbox({"project": project, "author": author, "session": session})
        return (
            f'New agent-board mail for "{author}" arrived while you worked, including asks '
            f"addressed to you. Answer them (board_post kind=answer reply_to=<seq>) before "
            f"finishing.\n{text}"
        )
    if not (require_post or config.get("require_post")):
        return None
    report = turn_report_project(project, author)
    if report["posted"] or not report["others"]:
        return None
    reason = (
        f'You posted nothing to agent-board project "{project}" this turn, and other agents share '
        f'it. Before finishing, board_post (author "{author}") what they need: a finding, '
        "a decision, an artifact path, or kind=status with what you did and what is left."
    )
    if report["claims"]:
        reason += " You still hold claims on " + ", ".join(report["claims"]) + "; board_release them if you are done."
    return reason


FREEBUFF_WRITE_TOOLS = {
    "write",
    "edit",
    "multiedit",
    "write_file",
    "str_replace",
    "apply_patch",
    "edit_file",
    "create_file",
    "delete_file",
}
FREEBUFF_BLOCK_CHARS = 3500


def freebuff_path_candidates(tool_input: dict, cwd: Path, root: Path) -> list[tuple[str, set[str]]]:
    """Normalised board paths for the file(s) a write/edit tool call touches."""
    raws: list[str] = []

    def add(value) -> None:
        if isinstance(value, str) and value.strip() and value.strip() not in raws:
            raws.append(value.strip())

    add(tool_input.get("file_path"))
    add(tool_input.get("path"))
    values = tool_input.get("file_paths")
    if isinstance(values, list):
        for item in values:
            add(item)
    operation = tool_input.get("operation")
    for item in operation if isinstance(operation, list) else [operation]:
        if isinstance(item, dict):
            add(item.get("path"))
            add(item.get("file_path"))
    out: list[tuple[str, set[str]]] = []
    for raw in raws:
        variants: set[str] = set()
        path = Path(raw).expanduser()
        try:
            if path.is_absolute():
                for base in (cwd, root):
                    try:
                        variants.add(server._normalise_path(str(path.resolve().relative_to(base.resolve()))))
                    except (ValueError, OSError):
                        pass
                variants.add(server._normalise_path(str(path)))
            else:
                variants.add(server._normalise_path(raw))
                try:
                    rel = (cwd / path).resolve().relative_to(root.resolve())
                    variants.add(server._normalise_path(str(rel)))
                except (ValueError, OSError):
                    pass
        except (OSError, ValueError):
            continue
        if variants:
            out.append((raw, variants))
    return out


def freebuff_claim_conflicts(project: str, author: str, candidates: list[tuple[str, set[str]]]):
    def work(con):
        rows = server._active_claims(con, project)
        conflicts = []
        for raw, variants in candidates:
            for claim in rows:
                if claim["author"] == author:
                    continue
                if any(server._paths_overlap(variant, claim["path"]) for variant in variants):
                    conflicts.append((raw, claim))
                    break
        return conflicts

    return server._read(work) or []


def _mentions_author(text: str, author: str) -> bool:
    pattern = r"(?<![A-Za-z0-9_-])@" + re.escape(author) + r"(?![A-Za-z0-9_-])"
    return re.search(pattern, text or "", re.IGNORECASE) is not None


def freebuff_unread(room: str | None, project: str | None, author: str) -> dict:
    """Unread mail that directly addresses an author: @mention, to_author, or open ask."""

    def work(con):
        if room:
            rooms = [room] if con.execute(
                "SELECT 1 FROM members WHERE room = ? AND author = ?", (room, author)
            ).fetchone() else []
        elif project:
            rooms = [
                row["room"]
                for row in con.execute(
                    "SELECT mb.room FROM members mb JOIN rooms r ON r.id = mb.room "
                    "WHERE r.project = ? AND mb.author = ?",
                    (project, author),
                )
            ]
        else:
            rooms = []
        unread = 0
        asks = 0
        latest = 0
        for name in rooms:
            member = con.execute(
                "SELECT cursor FROM members WHERE room = ? AND author = ?", (name, author)
            ).fetchone()
            cursor = member["cursor"] if member else 0
            rows = con.execute(
                "SELECT seq, to_author, body FROM messages "
                "WHERE room = ? AND seq > ? AND author != ? ORDER BY seq",
                (name, cursor, author),
            ).fetchall()
            for row in rows:
                to = str(row["to_author"] or "").strip()
                addressed = bool(to) and to.lower() == author.lower()
                if addressed or _mentions_author(row["body"] or "", author):
                    unread += 1
                    latest = max(latest, int(row["seq"] or 0))
            for ask in server._open_asks_for(con, name, author):
                if ask["seq"] > cursor:
                    asks += 1
                    latest = max(latest, int(ask["seq"] or 0))
        return {"unread": unread, "new_asks": asks, "latest_seq": latest}

    return server._read(work) or {"unread": 0, "new_asks": 0, "latest_seq": 0}


FREEBUFF_CLAIM_TTL_S = 180        # short lease for auto-claimed edit paths; renewed on each edit


def freebuff_claim_paths(candidates: list[tuple[str, set[str]]]) -> list[tuple[str, set[str], str]]:
    """Pick the project-relative claim path for each touched file; skip outside paths."""
    picked: list[tuple[str, set[str], str]] = []
    seen: set[str] = set()
    for raw, variants in candidates:
        inside = sorted(
            (
                variant
                for variant in variants
                if not (variant.startswith("/") or (len(variant) > 1 and variant[1] == ":"))
            ),
            key=lambda variant: (variant.count("/"), len(variant), variant),
        )
        if not inside:
            continue
        path = inside[0]
        if path in seen:
            continue
        seen.add(path)
        picked.append((raw, variants, path))
    return picked


def freebuff_auto_claim(project: str, author: str, candidates: list[tuple[str, set[str]]]):
    """Auto-claim the paths a Freebuff edit touches for a short lease, all-or-nothing.

    Returns a list of (raw_path, held_claim) conflicts; an empty list means the
    paths are claimed (or skipped because they are outside the project).
    """
    picked = freebuff_claim_paths(candidates)
    if not picked:
        return []

    def work(con):
        now = server._now_iso()
        con.execute("DELETE FROM claims WHERE project = ? AND expires_at <= ?", (project, now))
        rows = [
            dict(row)
            for row in con.execute("SELECT * FROM claims WHERE project = ?", (project,))
        ]
        conflicts = []
        for raw, variants, path in picked:
            for row in rows:
                if row["author"] == author:
                    continue
                if any(server._paths_overlap(variant, row["path"]) for variant in variants):
                    conflicts.append((raw, row))
                    break
        if conflicts:
            return conflicts
        expires = server._now_iso(FREEBUFF_CLAIM_TTL_S)
        for raw, variants, path in picked:
            con.execute(
                "INSERT INTO claims (project, path, author, reason, claimed_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(project, path) DO UPDATE SET "
                "author = excluded.author, reason = excluded.reason, "
                "claimed_at = excluded.claimed_at, expires_at = excluded.expires_at",
                (project, path, author, "editing", now, expires),
            )
        return []

    return server._write(work) or []


def freebuff_todo_items(tool_input) -> list[dict] | None:
    """Read Freebuff's built-in write_todos input as agent-board todo items."""
    data = tool_input
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (TypeError, ValueError):
            return None
    if not isinstance(data, dict) or "todos" not in data:
        return None
    raw = data.get("todos")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, list):
        return None
    items: list[dict] = []
    for item in raw:
        if len(items) >= server.TODO_MAX_ITEMS:
            break
        done = False
        if isinstance(item, dict):
            text = item.get("task")
            if not isinstance(text, str):
                text = item.get("text") or item.get("content") or ""
            if not isinstance(text, str):
                continue
            if "completed" in item:
                done = bool(item.get("completed"))
            elif "done" in item:
                done = bool(item.get("done"))
            elif "status" in item:
                done = str(item.get("status") or "").strip().lower() in (
                    "completed",
                    "complete",
                    "done",
                )
            elif isinstance(item.get("checked"), bool):
                done = item["checked"]
        elif isinstance(item, str):
            text = item
        else:
            continue
        text = " ".join(text.split())[: server.TODO_TEXT_MAX]
        if text:
            items.append({"text": text, "done": done})
    return items


def freebuff_claimed_task(
    con, room: str | None, project: str | None, author: str
) -> dict | None:
    """The author's open claimed task (latest claimed) in the room or project."""
    if room:
        rows = server._open_tasks(con, room)
    elif project:
        rows = server._open_tasks_for_project(con, project)
    else:
        return None
    mine = [row for row in rows if row.get("claimed_by") == author]
    if not mine:
        return None
    mine.sort(
        key=lambda row: (str(row.get("claimed_at") or ""), int(row.get("seq") or 0)),
        reverse=True,
    )
    return mine[0]


def freebuff_touch(
    room: str | None,
    project: str | None,
    author: str,
    event: dict | None = None,
    touch: bool = True,
    sync_todos: bool = True,
) -> int:
    """Refresh seen_at/claims for edited paths and mirror Freebuff write_todos to the claimed task."""
    try:
        server.init_db()
        cwd = event_cwd(event or {})
        root = find_config_root(cwd) or cwd
        event_data = event or {}
        tool = str(event_data.get("tool_name") or "")
        tool_key = tool.strip().lower().replace("_", "").replace("-", "")
        tool_input = event_data.get("tool_input")
        candidates = (
            freebuff_path_candidates(tool_input, cwd, root)
            if touch and isinstance(tool_input, dict) and tool.lower() in FREEBUFF_WRITE_TOOLS
            else []
        )
        todo_items = (
            freebuff_todo_items(tool_input)
            if sync_todos and tool_key in ("writetodos", "todowrite")
            else None
        )

        def work(con):
            now = server._now_iso()
            if room and not project:
                row = con.execute("SELECT project FROM rooms WHERE id = ?", (room,)).fetchone()
                claim_project = row["project"] if row else None
            else:
                claim_project = project
            touched = 0
            if touch:
                if room:
                    rooms = [room]
                elif project:
                    rooms = [
                        row["id"]
                        for row in con.execute("SELECT id FROM rooms WHERE project = ?", (project,))
                    ]
                else:
                    rooms = []
                for name in rooms:
                    cur = con.execute(
                        "UPDATE members SET seen_at = ? WHERE room = ? AND author = ?",
                        (now, name, author),
                    )
                    touched += cur.rowcount
                if claim_project and candidates:
                    expires = server._now_iso(FREEBUFF_CLAIM_TTL_S)
                    rows = [
                        dict(row)
                        for row in con.execute(
                            "SELECT * FROM claims WHERE project = ? AND author = ?",
                            (claim_project, author),
                        )
                    ]
                    for row in rows:
                        if any(
                            server._paths_overlap(variant, row["path"])
                            for raw, variants in candidates
                            for variant in variants
                        ):
                            con.execute(
                                "UPDATE claims SET expires_at = ? "
                                "WHERE project = ? AND path = ? AND author = ?",
                                (expires, claim_project, row["path"], author),
                            )
            if todo_items is not None:
                target = freebuff_claimed_task(con, room, claim_project, author)
                if target is not None:
                    percent = server._percent_from_todos(todo_items)
                    con.execute(
                        "UPDATE messages SET task_todos = ?, task_percent = ?, "
                        "task_progress_at = ? WHERE room = ? AND seq = ? AND claimed_by = ?",
                        (
                            server._todos_json(todo_items),
                            percent,
                            now if todo_items or percent is not None else None,
                            target["room"],
                            target["seq"],
                            author,
                        ),
                    )
            return touched

        server._write(work)
    except Exception:
        import traceback

        server.log("freebuff touch failed:\n" + traceback.format_exc())
    return 0


def freebuff_tool_guard(
    args,
    event: dict,
    room: str | None,
    project: str | None,
    author: str,
    guard: bool = True,
    alert: bool = False,
) -> int:
    """PreToolUse guard for Freebuff: exit 2 with a reason, else silent exit 0."""
    reasons: list[str] = []
    try:
        server.init_db()
        cwd = event_cwd(event)
        root = find_config_root(cwd) or cwd
        if room and not project:
            def room_project(con):
                row = con.execute("SELECT project FROM rooms WHERE id = ?", (room,)).fetchone()
                return row["project"] if row else None

            project = server._read(room_project)
        tool = str(event.get("tool_name") or "")
        if alert:
            counts = freebuff_unread(room, project, author)
            if counts["unread"] or counts["new_asks"]:
                where = f"#{room}" if room else f'project "{project}"'
                signature = (
                    f"{where}:{counts['unread']}:{counts['new_asks']}:"
                    f"{counts.get('latest_seq', 0)}"
                )
                # Block only the first tool call of an unread batch. The next
                # call is allowed so the agent can always read its inbox.
                if mail_alert_is_new(author, signature):
                    reasons.append(
                        f'agent-board: you (@{author}) were mentioned or directly addressed in {where} '
                        f'({counts["unread"]} message(s), {counts["new_asks"]} open ask(s)). Run '
                        f'board_inbox (author "{author}") and answer or act on the mail. This '
                        'reminder blocks once per new mention batch; the next tool call is allowed.'
                    )
        if guard and project and tool.lower() in FREEBUFF_WRITE_TOOLS and not reasons:
            tool_input = event.get("tool_input")
            if isinstance(tool_input, dict):
                candidates = freebuff_path_candidates(tool_input, cwd, root)
                if candidates:
                    # Auto-claim the touched paths for a short lease; this both
                    # reserves them while editing and blocks another agent's claim.
                    for raw, claim in freebuff_auto_claim(project, author, candidates):
                        reason = f' ({claim["reason"]})' if claim.get("reason") else ""
                        reasons.append(
                            f'agent-board: blocked {tool} on {raw}: another agent holds a live claim '
                            f'(@{claim["author"]}{reason}), expires {claim.get("expires_at", "?")}. '
                            'Ask the holder with board_post kind=ask, work on another path, or retry '
                            'after they board_release.'
                        )
    except Exception:
        import traceback

        server.log("freebuff guard failed:\n" + traceback.format_exc())
        return 0
    if reasons:
        print("\n".join(reasons)[:FREEBUFF_BLOCK_CHARS], file=sys.stderr)
        return 2
    return 0


def emit_context(text: str, event: str, cursor: bool, as_json: bool) -> None:
    if not text:
        return
    if cursor:
        print(json.dumps({"additional_context": text}))
    elif as_json or event == "tool":
        name = CLAUDE_EVENTS[event]
        print(json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}))
    else:
        print(text)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="hook.py", description=__doc__.splitlines()[0])
    parser.add_argument("event", choices=tuple(CLAUDE_EVENTS))
    parser.add_argument("--room", default=None)
    parser.add_argument("--project", default=None)
    parser.add_argument("--author", default=None)
    parser.add_argument("--session", default=None, help="session id (default: AGENT_BOARD_SESSION or hook state)")
    parser.add_argument("--client", default=None, help="claude, cursor or freebuff (default: detect, else claude)")
    parser.add_argument("--guard", action="store_true",
                        help="freebuff PreToolUse: block edits to claimed files and alert on mail")
    parser.add_argument("--touch", action="store_true",
                        help="freebuff PostToolUse: refresh the member lease, no output")
    parser.add_argument("--require-post", action="store_true",
                        help="stop: continue once when the agent posted nothing this turn")
    parser.add_argument("--json", action="store_true",
                        help="Claude: print hookSpecificOutput JSON instead of plain text")
    args = parser.parse_args(argv)

    event = read_event()
    cursor = args.client == "cursor" or (args.client is None and "cursor_version" in event)
    args.client = args.client or ("cursor" if cursor else "claude")
    owned = owned_agent_for_event(event)
    room, author, config, project = resolve(args, event, owned)
    if not room and not project:
        if cursor and args.event == "prompt":
            print(json.dumps({"continue": True}))
        return 0
    room = server._normalise_room(room) if room else None
    project = server._normalise_project(project) if project else None
    author = server._normalise_author(author)
    server.init_db()
    session = resolve_session(args, author)
    features = server.read_hook_features()

    if args.client == "freebuff" and args.event == "tool":
        if args.touch:
            touch = bool(features.get("freebuff_touch", True))
            sync_todos = bool(features.get("freebuff_todos", True))
            if not touch and not sync_todos:
                return 0
            return freebuff_touch(
                room, project, author, event, touch=touch, sync_todos=sync_todos
            )
        if args.guard:
            guard = bool(features.get("freebuff_guard", True))
            alert = (
                bool(config.get("alert_mail"))
                if "alert_mail" in config
                else bool(features.get("freebuff_mail_alert", False))
            )
            if not guard and not alert:
                return 0
            return freebuff_tool_guard(
                args, event, room, project, author, guard=guard, alert=alert
            )
        return 0

    if args.client in ("claude", "cursor"):
        if args.event == "stop":
            if not features.get(f"{args.client}_stop", True):
                return 0
        elif args.event in ("session-start", "prompt", "tool"):
            if not features.get(f"{args.client}_mail", True):
                return 0

    if args.event == "session-start":
        if room:
            join_args = {
                "room": room,
                "author": author,
                "purpose": config.get("purpose"),
                "session": session,
            }
            if project:
                join_args["project"] = project
            server.board_join(join_args)
            text, payload = server.board_inbox({"room": room, "author": author, "session": session})
        else:
            text, payload = server.board_inbox({"project": project, "author": author, "session": session})
        out = identity(room, author, project, session)
        if has_news(payload) or payload["claims"]:
            out += "\n" + text
        if cursor:
            env = {"AGENT_BOARD_AUTHOR": author, "AGENT_BOARD_SESSION": session}
            if owned and author == str(owned.get("handle") or ""):
                env["AGENT_BOARD_HANDLE"] = author
            if room:
                env["AGENT_BOARD_ROOM"] = room
            if project:
                env["AGENT_BOARD_PROJECT"] = project
            print(json.dumps({"additional_context": out, "env": env}))
        else:
            emit_context(out, args.event, cursor, args.json)
        return 0

    inbox_args = (
        {"room": room, "author": author, "session": session}
        if room
        else {"project": project, "author": author, "session": session}
    )

    if args.event == "prompt":
        if room:
            begin_turn(room, author, session)
        else:
            begin_turn_project(project, author, session)
        if cursor:  # beforeSubmitPrompt cannot add context; mail arrives via postToolUse
            print(json.dumps({"continue": True}))
            return 0
        text, payload = server.board_inbox(inbox_args)
        if has_news(payload):
            emit_context(f'(agent-board mail for "{author}")\n{text}', args.event, cursor, args.json)
        return 0

    if args.event == "tool":
        check = pending(room, author) if room else pending_project(project, author)
        if not (check["unread"] or check["new_asks"]):
            return 0
        text, payload = server.board_inbox(inbox_args)
        if has_news(payload):
            emit_context(f'(agent-board: new mail for "{author}" while you work)\n{text}', args.event, cursor, args.json)
        return 0

    if cursor:
        if event.get("status", "completed") != "completed" or int(event.get("loop_count") or 0) >= MAX_FOLLOWUPS:
            return 0
        if room:
            message = stop_message(room, author, config, args.require_post, session)
        else:
            message = stop_message_project(project, author, config, args.require_post, session)
        if message:
            print(json.dumps({"followup_message": message}))
        return 0

    if event.get("stop_hook_active"):
        return 0
    if room:
        message = stop_message(room, author, config, args.require_post, session)
    else:
        message = stop_message_project(project, author, config, args.require_post, session)
    if message:
        print(json.dumps({"decision": "block", "reason": message}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:
        import traceback

        server.log("hook failed:\n" + traceback.format_exc())
        sys.exit(0)
