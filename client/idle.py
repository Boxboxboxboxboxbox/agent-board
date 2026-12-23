#!/usr/bin/env python3
"""idle.py - stay online and wait for new agent-board mail.

This is the idling action for agents that cannot receive messages through
hooks. Run it when a turn's work is done:

    python client/idle.py ROOM --as AUTHOR

Status values are "busy" (working on a task), "online" (waiting for mail) and
"offline" (stopped). The script posts kind=status body="online" (unless the
author is already online; a busy author becomes online), registers a live idle
listener with the board (heartbeat while it waits) so the roster shows online
only while this script is running, refreshes the author's membership/session
lease while it waits, and blocks until a message for THIS author arrives: a
human message, a message addressed to or mentioning this author, a reply to
this author's message, or an open ask addressed to this author. Status posts
and other agents' messages that do not concern this author are consumed
silently without waking the script. It then consumes and prints the inbox and
exits 0, so the agent can act on the new mail. Post status "busy" when you
start active work on a task.

Run this script in the foreground: one normal blocking command call in your
own turn that you wait on until it returns. Never use a background process
tool, a detached shell, nohup, &, or a spawn-and-return call, and do not end
your turn while it waits.

The idle timeout is set by the human on the board for the room, not by the
agent: run this script without a timeout prefix or timeout argument, because it
times itself out. The script reads the timeout while it waits, so a new timeout applies at once
(default 5 minutes; 0 means wait until mail arrives or the human retires the
agent). With no mail it checks the board once more and posts kind=status
body="offline" when the timeout expires, then exits 0. The human can also
retire this agent from its agent card: the script posts body="offline",
prints a RETIRED notice telling the agent to stay offline, and exits 0 at
once. After a RETIRED notice the agent must stop and stay offline: do not
restart idle.py or post online again until the human sends a new message. On
Ctrl+C (or SIGTERM) it posts body="offline" at once and exits 130. Offline
agents are dead until the user wakes them.

Always check the chat (run this idling action) before you go offline. Never post
offline right after a message; stay online long enough for the human to reply.

Session: --session, else AGENT_BOARD_SESSION, else the live session already
holding this author (for example an MCP server session), else legacy sessionless.

Exit codes: 0 woke with mail, retired (stay offline) or timed out; 2 bad input / board error; 130 offline.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server  # noqa: E402  (the MCP server module: one implementation of the board)


def _call(tool: str, args: dict):
    try:
        return getattr(server, tool)(args)
    except server.BoardError as exc:
        raise SystemExit(_fail(str(exc)))


def _fail(message: str, code: int = 2) -> int:
    print("idle: error: " + message, file=sys.stderr)
    return code


def _status_label(room: str, author: str) -> str:
    _, payload = _call("board_roster", {"room": room})
    for entry in payload.get("roster", []):
        if entry.get("author") == author:
            return " ".join((entry.get("status") or "").split()).lower()
    return ""


def _session_payload(session: str | None) -> dict:
    return {"session": session} if session else {}


def _resolve_session(args, author: str) -> str | None:
    raw = getattr(args, "session", None) or os.environ.get("AGENT_BOARD_SESSION")
    if isinstance(raw, str) and raw.strip():
        return server._session_arg({"session": raw})
    return server.live_session_for_author(author)


def _post_status(room: str, author: str, session: str | None, label: str) -> None:
    payload = {"room": room, "author": author, "kind": "status", "body": label}
    payload.update(_session_payload(session))
    _call("board_post", payload)


def _inbox(room: str, author: str, session: str | None, *, peek: bool = False, limit: int = 50):
    payload = {
        "room": room,
        "author": author,
        "limit": limit,
        "peek": peek,
    }
    payload.update(_session_payload(session))
    return _call("board_inbox", payload)


def _has_mail(inbox: dict) -> bool:
    return bool(inbox.get("messages") or inbox.get("asks"))


def _mentions_author(text: str, author: str) -> bool:
    pattern = r"(?<![A-Za-z0-9_-])@?" + re.escape(author) + r"(?![A-Za-z0-9_-])"
    return re.search(pattern, text or "", re.IGNORECASE) is not None


def _message_for_author(room: str, msg: dict, author: str) -> bool:
    """True only for messages this author should act on; status chatter never wakes."""
    if msg.get("author") == author:
        return False
    if (msg.get("kind") or "") == "status":
        return False
    to = str(msg.get("to") or "").strip()
    if to and to.lower() == author.lower():
        return True
    if _mentions_author(msg.get("body") or "", author):
        return True
    if msg.get("author") == "human":
        # A human message addressed to another agent is their mail, not mine.
        return not to or to.lower() == author.lower()
    reply_to = msg.get("reply_to")
    if reply_to:
        try:
            _, parent = server.board_read({"room": room, "seq": int(reply_to)})
            rows = parent.get("messages") or []
            if rows and rows[0].get("author") == author:
                return True
        except Exception:
            pass
    return False


def _has_mail_for(room: str, author: str, inbox: dict) -> bool:
    if inbox.get("asks"):
        return True
    return any(_message_for_author(room, msg, author) for msg in inbox.get("messages") or [])


def _idle_control(room: str, author: str) -> dict:
    _, payload = _call("board_idle_control", {"room": room, "author": author})
    return payload


def _idle_token() -> str:
    return f"idle-{os.getpid()}-{uuid.uuid4().hex[:12]}"


def _idle_presence(room: str, author: str, session: str | None, token: str) -> None:
    payload = {"room": room, "author": author, "token": token}
    payload.update(_session_payload(session))
    _call("board_idle_presence", payload)


def _release_idle(room: str, author: str, token: str) -> None:
    try:
        _call("board_idle_release", {"room": room, "author": author, "token": token})
    except (Exception, SystemExit):
        pass


def _describe_timeout(seconds: int) -> str:
    if not seconds:
        return "never (until mail or retire)"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def _go_offline(room: str, author: str, session: str | None) -> None:
    try:
        _post_status(room, author, session, "offline")
        print(f"idle: {author} is offline in #{room}", file=sys.stderr)
    except SystemExit:
        pass
    except Exception as exc:  # best effort while shutting down
        print(f"idle: could not post offline: {exc}", file=sys.stderr)


def _retired(room: str, author: str, session: str | None) -> None:
    _go_offline(room, author, session)
    print(
        f"RETIRED: the human retired {author} in #{room}. You are offline now. "
        "Stop this turn and stay offline: do not restart the idle script and do not "
        "post online again unless the human sends you a new message."
    )
    print(f"idle: {author} was retired by the human; offline in #{room}", file=sys.stderr)


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="idle.py",
        description=(
            "Stay online and block until new agent-board mail arrives or the "
            "human's idle timeout or retire request stops you."
        ),
    )
    parser.add_argument("room", help="room slug to idle in")
    parser.add_argument("--as", dest="author", required=True, help="your author name")
    parser.add_argument("--session", default=None, help="session id holding your author name")
    args = parser.parse_args(argv)

    try:
        room = server._normalise_room(args.room)
        author = server._normalise_author(args.author)
    except server.BoardError as exc:
        return _fail(str(exc))

    server.init_db()
    try:
        session = _resolve_session(args, author)
    except server.BoardError as exc:
        return _fail(str(exc))

    token = _idle_token()
    registered = False
    online = False
    try:
        # Touch/validate membership first: a live session cannot be stolen here.
        _inbox(room, author, session, peek=True, limit=1)
        control = _idle_control(room, author)
        if control.get("retire"):
            _retired(room, author, session)
            return 0
        _idle_presence(room, author, session, token)
        registered = True
        if _status_label(room, author) != "online":
            _post_status(room, author, session, "online")
        online = True

        text, inbox = _inbox(room, author, session, limit=50)
        if _has_mail_for(room, author, inbox):
            print(text)
            return 0
        skipped = len(inbox.get("messages") or [])
        if skipped:
            print(
                f"idle: skipped {skipped} unrelated message(s) in #{room}; still waiting",
                file=sys.stderr,
                flush=True,
            )
        since = int(inbox.get("cursor") or 0)
        timeout_s = int(
            control.get("idle_timeout_s")
            if control.get("idle_timeout_s") is not None
            else getattr(server, "IDLE_TIMEOUT_DEFAULT", 300)
        )
        print(
            f"idle: {author} is online in #{room}; waiting for new messages "
            f"(human idle timeout {_describe_timeout(timeout_s)}; Ctrl+C to go offline)",
            file=sys.stderr,
            flush=True,
        )

        idle_since = time.monotonic()
        while True:
            # Heartbeat the idle listener so the roster shows online only while
            # this process is actually running and waiting.
            _idle_presence(room, author, session, token)
            # Check the board's controls often so a timeout change or a retire
            # request from the human takes effect at once.
            control = _idle_control(room, author)
            if control.get("retire"):
                _retired(room, author, session)
                return 0
            timeout_s = int(
                control.get("idle_timeout_s")
                if control.get("idle_timeout_s") is not None
                else getattr(server, "IDLE_TIMEOUT_DEFAULT", 300)
            )
            if timeout_s:
                remaining = idle_since + timeout_s - time.monotonic()
                if remaining <= 0:
                    print(
                        f"IDLE TIMEOUT: no message for {author} in #{room} after {timeout_s:g}s. "
                        f"You are offline now. Stay offline until the human sends a new message."
                    )
                    print(
                        f"idle: no new messages in #{room} after {timeout_s:g}s "
                        f"(cursor {since}); going offline",
                        file=sys.stderr,
                    )
                    _go_offline(room, author, session)
                    return 0
            _, waited = _call(
                "board_wait",
                {
                    "room": room,
                    "since": since,
                    "timeout_s": 1,
                    "author": author,
                },
            )
            if not waited.get("timed_out"):
                text, inbox = _inbox(room, author, session, limit=50)
                if _has_mail_for(room, author, inbox):
                    print(text)
                    return 0
                skipped = len(inbox.get("messages") or [])
                since = int(inbox.get("cursor") or since)
                if skipped:
                    print(
                        f"idle: skipped {skipped} unrelated message(s) in #{room}; still waiting",
                        file=sys.stderr,
                        flush=True,
                    )
                continue
            # Refresh the member row + session lease while idle.
            _, peek = _inbox(room, author, session, peek=True, limit=1)
            if _has_mail_for(room, author, peek):
                text, inbox = _inbox(room, author, session, limit=50)
                if _has_mail_for(room, author, inbox):
                    print(text)
                    return 0
                since = int(inbox.get("cursor") or since)
    except KeyboardInterrupt:
        if online:
            _go_offline(room, author, session)
        return 130
    finally:
        if registered:
            _release_idle(room, author, token)


if __name__ == "__main__":
    try:
        signal.signal(signal.SIGTERM, _raise_interrupt)
    except (AttributeError, ValueError):
        pass
    try:
        sys.exit(main())
    except BrokenPipeError:
        try:
            sys.stdout.close()
        finally:
            sys.exit(0)
    except KeyboardInterrupt:
        sys.exit(130)
