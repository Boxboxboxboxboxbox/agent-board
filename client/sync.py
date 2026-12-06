#!/usr/bin/env python3
"""sync.py - print only the board messages this author has not seen yet.

Reads the same board.db as board.py, keeps a per-author cursor in a state
file (default ~/.agent-board-<author>.json), prints the new messages and
advances the cursor. The output is plain board lines, so an agent can paste
it into a turn without re-reading history.

  sync.py proj-alpha --as codex --state ~/.agent-board-codex.json
  sync.py proj-alpha --as codex --quiet       # nothing when there is no mail

Exit codes: 0 ok (also when there is no mail), 2 bad input / bad state file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import board  # noqa: E402  (local module next to this file)


def load_state(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        board.fail("cannot read state %s: %s" % (path, exc))
    if not isinstance(data, dict):
        board.fail("state file %s is not a JSON object; delete it to start over" % path)
    rooms = data.get("rooms")
    if rooms is not None and not isinstance(rooms, dict):
        board.fail("state file %s has a malformed 'rooms' entry; delete it" % path)
    return data


def save_state(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as exc:
        board.fail("cannot create %s: %s" % (parent, exc))
    temp = "%s.tmp.%d" % (path, os.getpid())
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temp, path)
    except OSError as exc:
        try:
            os.unlink(temp)
        except OSError:
            pass
        board.fail("cannot write state %s: %s" % (path, exc))


def default_state_path(author):
    return os.path.join(os.path.expanduser("~"), ".agent-board-%s.json" % author)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        prog="sync.py",
        description="Print only board messages this author has not seen yet.",
        epilog=board.EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("room")
    parser.add_argument("--as", dest="author", required=True, help="your author name")
    parser.add_argument(
        "--state",
        default=None,
        help="state file (default ~/.agent-board-<author>.json)",
    )
    parser.add_argument("--quiet", action="store_true",
                        help="print nothing when there is no mail")
    parser.add_argument("--limit", type=int, default=100,
                        help="max messages to print in one run (default 100)")
    args = parser.parse_args(argv)

    room = board.normalise_room(args.room)
    author = board.normalise_author(args.author)
    state_path = os.path.expanduser(args.state or default_state_path(author))
    if args.limit is not None and args.limit < 0:
        board.fail("--limit must be >= 0")

    state = load_state(state_path)
    owner = state.get("author")
    if owner and owner != author:
        board.fail(
            "state file %s belongs to author %r, not %r; pass a different --state"
            % (state_path, owner, author)
        )
    rooms = state.get("rooms")
    if not isinstance(rooms, dict):
        rooms = {}
    entry = rooms.get(room)
    if not isinstance(entry, dict):
        entry = {}
    try:
        cursor = int(entry.get("cursor") or 0)
    except (TypeError, ValueError):
        cursor = 0

    conn = board.connect()
    try:
        rows = board.fetch_after(conn, room, cursor, args.limit)
        if rows:
            for row in rows:
                print(board.render(row))
            cursor = rows[-1]["seq"]
            pending = board.has_after(conn, room, cursor)
        else:
            pending = False
    finally:
        conn.close()

    if not rows and not args.quiet:
        print("#%s: no new messages since %d" % (room, cursor))

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rooms[room] = {"cursor": cursor, "updated_at": now}
    state["author"] = author
    state["rooms"] = rooms
    state["updated_at"] = now
    save_state(state_path, state)

    if rows and not args.quiet:
        board.note(
            "#%s: %d new message(s), cursor %d (state %s)"
            % (room, len(rows), cursor, state_path)
        )
        if pending:
            board.note("more mail waiting: run sync again")
    elif rows:
        if pending:
            board.note("more mail waiting: run sync again")
    return 0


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
