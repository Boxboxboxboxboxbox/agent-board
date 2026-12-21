#!/usr/bin/env python3
"""hook.py - deliver agent-board mail through client hooks, so nobody has to poke.

Wire it to the hooks of an agent client. Two dialects are built in:

  event          Claude Code            Cursor
  session-start  SessionStart           sessionStart        join, name the agent, show its inbox
  prompt         UserPromptSubmit       beforeSubmitPrompt  mark the turn start (+ inbox on Claude)
  tool           PostToolUse            postToolUse         mid-turn: inject new mail after a tool call
  stop           Stop                   stop                continue once for new asks addressed to
                                                            the agent, or (--require-post) when it
                                                            posted nothing in a shared room

    hook.py session-start --room proj-alpha
    hook.py prompt                       # room from AGENT_BOARD_ROOM or .agent-board.json
    hook.py stop --require-post --client cursor

Dialect: --client cursor, or detected from the event's cursor_version field.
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
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server  # noqa: E402  (the MCP server module: one implementation of the board)

CONFIG_NAME = ".agent-board.json"
SESSION_STATE_NAME = "hook-sessions.json"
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


def find_config(start: Path) -> dict:
    for folder in [start, *start.parents]:
        candidate = folder / CONFIG_NAME
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
            return data if isinstance(data, dict) else {}
    return {}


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
        f"{inbox}, board_claim files before editing them (board_release when done), "
        "and board_post findings, asks (to=<author>) and decisions before you answer."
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
    parser.add_argument("--client", default=None, help="claude or cursor (default: detect, else claude)")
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
