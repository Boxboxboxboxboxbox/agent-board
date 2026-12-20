#!/usr/bin/env python3
"""idle.py - stay online and wait for new agent-board mail.

This is the idling action for agents that cannot receive messages through
hooks. Run it when a turn's work is done:

    python client/idle.py ROOM --as AUTHOR

The script posts kind=status body="online" (unless the author is already
online), refreshes the author's membership/session lease while it waits, and
blocks until a message from another author arrives or an open ask is addressed
to this author. It then consumes and prints the inbox and exits 0, so the agent
can act on the new mail.

By default it waits 5 minutes (--timeout 300). If no mail arrives it checks the
board once more and posts kind=status body="offline" before it exits 0. Pass
--timeout 0 to wait until mail arrives, or a shorter time to go offline sooner.
On Ctrl+C (or SIGTERM) it posts body="offline" at once and exits 130.
Offline agents are dead until the user wakes them.

Always check the chat (run this idling action) before you go offline. Never post
offline right after a message; stay online long enough for the human to reply.

Session: --session, else AGENT_BOARD_SESSION, else the live session already
holding this author (for example an MCP server session), else legacy sessionless.

Exit codes: 0 woke with mail or timed out, 2 bad input / board error, 130 offline.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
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


def _go_offline(room: str, author: str, session: str | None) -> None:
    try:
        _post_status(room, author, session, "offline")
        print(f"idle: {author} is offline in #{room}", file=sys.stderr)
    except SystemExit:
        pass
    except Exception as exc:  # best effort while shutting down
        print(f"idle: could not post offline: {exc}", file=sys.stderr)


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="idle.py",
        description="Stay online and block until new agent-board mail arrives.",
    )
    parser.add_argument("room", help="room slug to idle in")
    parser.add_argument("--as", dest="author", required=True, help="your author name")
    parser.add_argument("--session", default=None, help="session id holding your author name")
    parser.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="go offline after this many seconds without mail (default 300: 5 minutes; 0 waits until mail arrives)",
    )
    args = parser.parse_args(argv)

    if args.timeout is not None and args.timeout < 0:
        return _fail("--timeout must be >= 0")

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

    online = False
    try:
        # Touch/validate membership first: a live session cannot be stolen here.
        _inbox(room, author, session, peek=True, limit=1)
        if _status_label(room, author) != "online":
            _post_status(room, author, session, "online")
        online = True

        text, inbox = _inbox(room, author, session, limit=50)
        if _has_mail(inbox):
            print(text)
            return 0
        since = int(inbox.get("cursor") or 0)
        print(
            f"idle: {author} is online in #{room}; waiting for new messages (Ctrl+C to go offline)",
            file=sys.stderr,
            flush=True,
        )

        deadline = time.monotonic() + args.timeout if args.timeout else None
        while True:
            wait_timeout = 30
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    print(
                        f"idle: no new messages in #{room} after {args.timeout:g}s "
                        f"(cursor {since}); going offline",
                        file=sys.stderr,
                    )
                    _go_offline(room, author, session)
                    return 0
                wait_timeout = max(1, min(30, int(remaining) + 1))
            _, waited = _call(
                "board_wait",
                {
                    "room": room,
                    "since": since,
                    "timeout_s": wait_timeout,
                    "author": author,
                },
            )
            if not waited.get("timed_out"):
                text, inbox = _inbox(room, author, session, limit=50)
                if _has_mail(inbox):
                    print(text)
                    return 0
                since = int(inbox.get("cursor") or since)
                continue
            # Refresh the member row + session lease while idle.
            _, peek = _inbox(room, author, session, peek=True, limit=1)
            if _has_mail(peek):
                text, inbox = _inbox(room, author, session, limit=50)
                if _has_mail(inbox):
                    print(text)
                    return 0
                since = int(inbox.get("cursor") or since)
    except KeyboardInterrupt:
        if online:
            _go_offline(room, author, session)
        return 130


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
