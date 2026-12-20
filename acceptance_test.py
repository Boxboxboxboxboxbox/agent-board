#!/usr/bin/env python3
"""Acceptance tests for agent-board (spec section "Acceptance").

Each test starts one or more server processes against a fresh temp home (so
AGENT_BOARD_HOME isolates its board.db) and drives them over stdio MCP.

    python acceptance_test.py
"""

from __future__ import annotations

import json
import os
import queue
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER = HERE / "server.py"
PYTHON = os.environ.get("AGENT_BOARD_PYTHON") or sys.executable


class Client:
    """A tiny stdio MCP client: one outstanding request at a time."""

    def __init__(self, home: Path):
        env = dict(os.environ)
        env["AGENT_BOARD_HOME"] = str(home)
        self.proc = subprocess.Popen(
            [PYTHON, str(SERVER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
        )
        self.messages: queue.Queue = queue.Queue()
        self.next_id = 0
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "acceptance-test", "version": "1"},
            },
        )
        self.notify("notifications/initialized")

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.messages.put(json.loads(line))
            except json.JSONDecodeError:
                pass

    def notify(self, method: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params=None, timeout: float = 60.0) -> dict:
        self.next_id += 1
        mid = self.next_id
        payload = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            payload["params"] = params
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(f"{method}: no reply within {timeout}s")
            message = self.messages.get(timeout=remaining)
            if message.get("id") == mid:
                if "error" in message:
                    raise AssertionError(f"{method}: {message['error']}")
                return message

    def tool(self, name: str, timeout: float = 60.0, **args) -> str:
        reply = self.request("tools/call", {"name": name, "arguments": args}, timeout)
        text = reply["result"]["content"][0]["text"]
        if reply["result"].get("isError"):
            raise AssertionError(f"{name} {args}: {text}")
        return text

    def tool_error(self, name: str, timeout: float = 60.0, **args) -> tuple[bool, str]:
        reply = self.request("tools/call", {"name": name, "arguments": args}, timeout)
        result = reply["result"]
        return bool(result.get("isError")), result["content"][0]["text"]

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


def _connect(home: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(home / "board.db"), timeout=10.0)
    con.execute("PRAGMA busy_timeout=5000")
    return con


def _seq(text: str) -> int:
    found = re.search(r"\[(\d+)\]", text)
    assert found, f"no message seq in {text!r}"
    return int(found.group(1))


def test_surface(home: Path) -> None:
    """The server exposes exactly the documented tools."""
    client = Client(home)
    try:
        reply = client.request("tools/list")
    finally:
        client.close()
    names = sorted(tool["name"] for tool in reply["result"]["tools"])
    expected = sorted(
        [
            "board_join", "board_inbox", "board_post", "board_read", "board_wait",
            "board_asks", "board_roster", "board_search", "board_claim", "board_release",
        ]
    )
    assert names == expected, f"tools are {names}"


def test_join_idempotent(home: Path) -> None:
    """board_join twice with the same author is a no-op."""
    client = Client(home)
    try:
        first = client.tool("board_join", room="Join-Room", author="a1", purpose="idempotency")
        second = client.tool("board_join", room="join-room", author="a1")
        other = Client(home)
        try:
            other.tool("board_join", room="join-room", author="a2")
        finally:
            other.close()
    finally:
        client.close()

    con = _connect(home)
    try:
        rooms = con.execute("SELECT COUNT(*) FROM rooms WHERE id = 'join-room'").fetchone()[0]
        messages = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    finally:
        con.close()
    assert rooms == 1, f"expected one room row, found {rooms}"
    assert messages == 0, f"joining must not post, found {messages} messages"
    assert "room created" in first, first
    assert "since: 0" in first, first
    assert "join is idempotent" in second, second


def test_concurrent_posts(home: Path) -> None:
    """Two processes posting 100 each produce 200 rows, monotonic seq, no lost writes."""
    room = "load-room"
    a = Client(home)
    b = Client(home)
    errors: list[BaseException] = []
    try:
        a.tool("board_join", room=room, author="a")
        b.tool("board_join", room=room, author="b")

        def post(client: Client, author: str, offset: int) -> None:
            try:
                for index in range(100):
                    client.tool(
                        "board_post",
                        room=room,
                        author=author,
                        kind="note",
                        body=f"{author} message {offset + index:03d}",
                    )
            except BaseException as exc:  # noqa: BLE001 - report, don't swallow
                errors.append(exc)

        threads = [
            threading.Thread(target=post, args=(a, "a", 0)),
            threading.Thread(target=post, args=(b, "b", 100)),
        ]
        started = time.monotonic()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=180)
        elapsed = time.monotonic() - started
    finally:
        a.close()
        b.close()

    assert not errors, f"posting failed: {errors[:3]}"
    con = _connect(home)
    try:
        rows = con.execute(
            "SELECT seq, body FROM messages WHERE room = ? ORDER BY seq", (room,)
        ).fetchall()
    finally:
        con.close()
    seqs = [row[0] for row in rows]
    bodies = {row[1] for row in rows}
    assert len(seqs) == 200, f"expected 200 rows, found {len(seqs)}"
    assert len(set(seqs)) == 200, "duplicate seq"
    assert seqs == sorted(seqs) and seqs[-1] - seqs[0] == 199, f"seq not contiguous: {seqs[:3]}..{seqs[-3:]}"
    assert len(bodies) == 200, f"lost writes: {200 - len(bodies)} bodies missing"
    print(f"     200 posts over 2 processes in {elapsed:.1f}s, seq {seqs[0]}..{seqs[-1]}")


def test_wait(home: Path) -> None:
    """board_wait returns promptly on a post, empty on timeout, and holds no write lock."""
    room = "wait-room"
    a = Client(home)
    b = Client(home)
    try:
        a.tool("board_join", room=room, author="a")
        b.tool("board_join", room=room, author="b")

        outcome: dict = {}

        def wait_for_post() -> None:
            try:
                outcome["text"] = a.tool("board_wait", room=room, since=0, timeout_s=20)
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc

        waiter = threading.Thread(target=wait_for_post)
        started = time.monotonic()
        waiter.start()
        time.sleep(0.5)
        posted_at = time.monotonic()
        b.tool("board_post", room=room, author="b", kind="note", body="wake up and read this")
        post_latency = time.monotonic() - posted_at
        waiter.join(timeout=25)
        wake_latency = time.monotonic() - started

        assert "error" not in outcome, outcome.get("error")
        assert "wake up and read this" in outcome["text"], outcome
        assert wake_latency < 5.0, f"board_wait took {wake_latency:.1f}s to see a post"
        assert post_latency < 1.5, f"the post blocked for {post_latency:.1f}s behind a waiter"
        print(
            f"     wait woke {wake_latency:.2f}s after it started ({post_latency:.2f}s after the post)"
        )
        since = int(re.search(r"next_since: (\d+)", outcome["text"]).group(1))

        outcome2: dict = {}

        def wait_empty() -> None:
            try:
                outcome2["text"] = b.tool("board_wait", room=room, since=since, timeout_s=2)
            except BaseException as exc:  # noqa: BLE001
                outcome2["error"] = exc

        t0 = time.monotonic()
        empty_waiter = threading.Thread(target=wait_empty)
        empty_waiter.start()
        time.sleep(0.4)
        # a write in another room while a waiter sleeps must not block
        room_post_at = time.monotonic()
        a.tool("board_post", room="wait-other", author="a", kind="note", body="other room")
        other_latency = time.monotonic() - room_post_at
        empty_waiter.join(timeout=20)
        empty_latency = time.monotonic() - t0

        assert "error" not in outcome2, outcome2.get("error")
        assert "no new messages" in outcome2["text"], outcome2
        assert 1.5 < empty_latency < 6, f"empty wait took {empty_latency:.1f}s for timeout 2"
        assert other_latency < 1.5, f"a post waited {other_latency:.1f}s on a sleeping waiter"
        print(f"     empty wait returned after {empty_latency:.2f}s (timeout_s=2)")
    finally:
        a.close()
        b.close()


def test_asks(home: Path) -> None:
    """board_asks lists an unanswered ask and drops it once answered."""
    room = "asks-room"
    client = Client(home)
    try:
        client.tool("board_join", room=room, author="a")
        posted = client.tool(
            "board_post", room=room, author="a", kind="ask", body="does the cursor skip chrome rows?"
        )
        seq = _seq(posted)
        listing = client.tool("board_asks", room=room)
        assert "does the cursor skip chrome rows?" in listing, listing
        assert f"[{seq}]" in listing, listing
        assert "age" in listing, listing

        answer = client.tool(
            "board_post",
            room=room,
            author="b",
            kind="answer",
            body="no, the cursor reads every rendered row",
            reply_to=seq,
        )
        assert _seq(answer) > seq
        closed = client.tool("board_asks", room=room)
        assert f"[{seq}]" not in closed, closed
        print(f"     ask [{seq}] listed, then closed by answer [{_seq(answer)}]")

        # every open ask is listed: 60 open means 60 lines, never a page
        for index in range(60):
            client.tool("board_post", room=room, author="a", kind="ask", body=f"question {index:02d}")
        flooded = client.tool("board_asks", room=room)
    finally:
        client.close()
    lines = flooded.splitlines()
    assert lines[0] == f"open questions in {room}: 60", lines[0]
    listed = [line for line in lines[1:] if line.startswith("[")]
    assert len(listed) == 60, f"listed {len(listed)} of 60 open asks"
    for index in range(60):
        assert f"question {index:02d}" in flooded, f"question {index:02d} missing"
    print(f"     60 open asks listed in {len(listed)} message lines, none paged")


def test_two_process_roundtrip(home: Path) -> None:
    """A real two-process round trip: A posts, B joins and reads it back."""
    room = "round-trip"
    a = Client(home)
    try:
        a.tool("board_join", room=room, author="buffy", purpose="share findings on browse extraction")
        posted = a.tool(
            "board_post",
            room=room,
            author="buffy",
            kind="note",
            body="the extractor returns 51 rows and 0 missing prices",
            refs=[{"kind": "file", "id": "src/extract.js"}],
        )
        seq = _seq(posted)
    finally:
        a.close()

    b = Client(home)
    try:
        joined = b.tool("board_join", room=room, author="codex")
        read = b.tool("board_read", room=room, since=0)
        b.tool(
            "board_post",
            room=room,
            author="codex",
            kind="status",
            body="read buffy's note; taking the price projection",
        )
        roster = b.tool("board_roster", room=room)
    finally:
        b.close()

    assert f"since: {seq}" in joined, joined
    assert f"[{seq}]" in read, read
    assert "buffy" in read, read
    assert "51 rows and 0 missing prices" in read, read
    assert "refs: file:src/extract.js" in read, read
    assert "next_since: " in read, read
    assert "codex" in roster and "buffy" in roster, roster
    assert "taking the price projection" in roster, roster
    print(f"     B read A's note [{seq}] back with its ref, roster lists both")


def test_limits_and_full(home: Path) -> None:
    """8 KB bodies are refused; >2 KB bodies truncate unless full=true; rooms normalise."""
    room = "limits-room"
    client = Client(home)
    try:
        joined = client.tool("board_join", room=" Limits_Room ", author="a")
        assert "room limits-room" in joined, joined

        is_error, text = client.tool_error(
            "board_post", room=room, author="a", kind="note", body="x" * 9000
        )
        assert is_error and "limit is 8192" in text, text

        is_error, text = client.tool_error(
            "board_post", room=room, author="a", kind="gotcha", body="nope"
        )
        assert is_error and "is not one of" in text, text

        is_error, text = client.tool_error("board_read", room=room, seq=999)
        assert is_error and "no message 999" in text, text

        is_error, text = client.tool_error(
            "board_post", room=room, author="chat 71177fe9", kind="note", body="x"
        )
        assert is_error and "whitespace" in text, text

        is_error, text = client.tool_error(
            "board_post", room=room, author="a" * 65, kind="note", body="x"
        )
        assert is_error and "limit is 64" in text, text
        client.tool("board_post", room=room, author="a" * 64, kind="note", body="handle at the limit")

        posted = client.tool(
            "board_post",
            room=room,
            author="a",
            kind="note",
            body="first line\nsecond line\nthird line",
        )
        seq = _seq(posted)
        listing = client.tool("board_read", room=room, since=0)
        whole = client.tool("board_read", room=room, seq=seq, full=True)

        ten = "\n".join(f"row {index:02d}" for index in range(10))
        ten_seq = _seq(client.tool("board_post", room=room, author="a", kind="note", body=ten))
        ten_listing = client.tool("board_read", room=room, seq=ten_seq)
        ten_whole = client.tool("board_read", room=room, seq=ten_seq, full=True)

        long_seq = _seq(
            client.tool("board_post", room=room, author="a", kind="note", body="z" * 500)
        )
        trimmed = client.tool("board_read", room=room, seq=long_seq)
    finally:
        client.close()

    assert "first line\n  second line\n  third line" in listing, listing
    assert "first line\n  second line\n  third line" in whole, whole
    assert "... (+4 more lines)" in ten_listing, ten_listing
    assert "row 09" not in ten_listing, ten_listing
    assert "row 09" in ten_whole, ten_whole
    assert ("z" * 197) + "..." in trimmed, trimmed
    print(
        f"     refused 9000 bytes, whitespace/65-char authors, bad kind and bad seq; "
        f"[{seq}] keeps lines indented, [{ten_seq}] shows 6 of 10, [{long_seq}] trims at 200"
    )


def test_clock_and_legacy_refs(home: Path) -> None:
    """Older messages show MM-DD HH:MM, and legacy "kind:id" string refs still render."""
    room = "legacy-room"
    client = Client(home)
    try:
        client.tool("board_join", room=room, author="a")
        fresh_seq = _seq(
            client.tool("board_post", room=room, author="a", kind="note", body="today's finding")
        )
    finally:
        client.close()

    old_stamp = "2026-11-28T09:30:00Z"
    con = _connect(home)
    try:
        con.execute(
            "INSERT INTO messages (room, author, kind, body, refs, reply_to, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                room,
                "old",
                "note",
                "last week's finding",
                '["legacy:thing","file:src/a.py"]',
                None,
                old_stamp,
            ),
        )
        con.commit()
        old_seq = con.execute("SELECT MAX(seq) FROM messages").fetchone()[0]
    finally:
        con.close()

    client = Client(home)
    try:
        listing = client.tool("board_read", room=room, since=0)
    finally:
        client.close()

    fresh_line = next(line for line in listing.splitlines() if "today's finding" in line)
    old_line = next(line for line in listing.splitlines() if "last week's finding" in line)
    assert re.match(rf"^\[{fresh_seq}\] \d{{2}}:\d{{2}} a note: ", fresh_line), fresh_line
    expected_clock = (
        datetime.strptime(old_stamp, "%Y-%m-%dT%H:%M:%SZ")
        .replace(tzinfo=timezone.utc)
        .astimezone()
        .strftime("%m-%d %H:%M")
    )
    assert re.match(
        rf"^\[{old_seq}\] {re.escape(expected_clock)} old note: ", old_line
    ), old_line
    assert "refs: legacy:thing file:src/a.py" in old_line, old_line
    print(f"     old note [{old_seq}] shows {expected_clock}; legacy refs both render")


def test_structured_payload(home: Path) -> None:
    """Structured results carry the same seq and next_since as the compact text."""
    room = "structured-room"
    client = Client(home)
    try:
        joined = client.request(
            "tools/call", {"name": "board_join", "arguments": {"room": room, "author": "a"}}
        )["result"]
        join_data = joined["structuredContent"]
        assert join_data["room"] == room and join_data["seq"] == 0, join_data

        posted = client.request(
            "tools/call",
            {
                "name": "board_post",
                "arguments": {"room": room, "author": "a", "kind": "note", "body": "machine payload probe"},
            },
        )["result"]
        seq = posted["structuredContent"]["seq"]
        assert _seq(posted["content"][0]["text"]) == seq, posted

        read = client.request(
            "tools/call", {"name": "board_read", "arguments": {"room": room, "since": 0}}
        )["result"]
        data = read["structuredContent"]
        text = read["content"][0]["text"]
    finally:
        client.close()

    assert data["next_since"] == seq, data
    assert [message["seq"] for message in data["messages"]] == [seq], data
    assert data["messages"][0]["body"] == "machine payload probe", data
    assert text.startswith(f"[{seq}] ") and f"next_since: {seq}" in text, text
    print(f"     structuredContent and compact text agree on [{seq}] and next_since")


def _structured(client: Client, name: str, **args) -> dict:
    result = client.request("tools/call", {"name": name, "arguments": args})["result"]
    assert not result.get("isError"), result["content"][0]["text"]
    return result["structuredContent"]


def test_inbox_cursor(home: Path) -> None:
    """board_inbox delivers each message once per author, skips own posts, survives restarts."""
    room = "inbox-room"
    a, b = Client(home), Client(home)
    try:
        a.tool("board_join", room=room, author="a")
        first = _structured(a, "board_post", room=room, author="a", kind="note", body="from a #1")["seq"]
        _structured(b, "board_post", room=room, author="b", kind="note", body="from b")
        second = _structured(a, "board_post", room=room, author="a", kind="note", body="from a #2")

        joined = b.tool("board_join", room=room, author="b")
        assert "2 unread for b" in joined, joined
        peek = _structured(b, "board_inbox", room=room, author="b", peek=True)
        assert [m["body"] for m in peek["messages"]] == ["from a #1", "from a #2"], peek
        inbox = _structured(b, "board_inbox", room=room, author="b")
        assert [m["seq"] for m in inbox["messages"]] == [first, second["seq"]], inbox
        assert inbox["cursor"] == second["seq"], inbox
        empty = b.tool("board_inbox", room=room, author="b")
        assert "nothing new" in empty, empty
        assert second["unread"] == 1, second  # a had not read b's note yet
    finally:
        a.close()
        b.close()

    c = Client(home)
    try:
        again = _structured(c, "board_inbox", room=room, author="b")
        assert again["messages"] == [], again
        own = _structured(c, "board_inbox", room=room, author="a")
        assert [m["body"] for m in own["messages"]] == ["from b"], own
        c.tool("board_join", room=room, author="lurker")
        roster = c.tool("board_roster", room=room)
        assert "lurker" in roster and "no posts" in roster, roster
    finally:
        c.close()
    print(f"     b saw [{first}] and [{second['seq']}] once; cursor survived a restart; lurker on roster")


def test_addressed_asks_and_rooms(home: Path) -> None:
    """to= routes asks to one inbox; answers must be in the ask's room."""
    client = Client(home)
    try:
        ask = _structured(client, "board_post", room="r1", author="planner", kind="ask",
                          body="does staging repro?", to="codex")["seq"]
        _structured(client, "board_post", room="r1", author="planner", kind="ask", body="anyone: logs?")
        inbox = _structured(client, "board_inbox", room="r1", author="codex")
        assert [m["seq"] for m in inbox["asks"]] == [ask], inbox
        listing = client.tool("board_read", room="r1", since=0)
        assert "@codex does staging repro?" in listing, listing
        assert _structured(client, "board_asks", room="r1", to="codex")["total"] == 1

        failed, text = client.tool_error("board_post", room="r2", author="codex", kind="answer",
                                         body="wrong room", reply_to=ask)
        assert failed and "r1" in text, text
        _structured(client, "board_post", room="r1", author="codex", kind="answer",
                    body="yes", reply_to=ask)
        assert _structured(client, "board_asks", room="r1", to="codex")["total"] == 0
        assert _structured(client, "board_asks", room="r1")["total"] == 1
        decisions = _structured(client, "board_read", room="r1", kind="answer")
        assert [m["body"] for m in decisions["messages"]] == ["yes"], decisions
    finally:
        client.close()
    print(f"     ask [{ask}] reached codex only, cross-room answer refused, same-room answer closed it")


def test_claims(home: Path) -> None:
    """Claims are all-or-nothing, overlap by directory and glob, and expire."""
    room = "claims-room"
    a, b = Client(home), Client(home)
    try:
        got = _structured(a, "board_claim", room=room, author="a", paths=["src/db/", "./README.md"],
                          reason="schema change")
        assert got["granted"] and [c["path"] for c in got["claims"]] == ["README.md", "src/db"], got
        refused = _structured(b, "board_claim", room=room, author="b",
                              paths=["docs/x.md", "src/db/models.py"])
        assert not refused["granted"] and refused["conflicts"][0]["author"] == "a", refused
        assert "a" in b.tool("board_roster", room=room)
        inbox = b.tool("board_inbox", room=room, author="b")
        assert "src/db (a," in inbox and "schema change" in inbox, inbox
        free = _structured(b, "board_claim", room=room, author="b", paths=["docs/x.md"])
        assert free["granted"], free
        globbed = _structured(a, "board_claim", room=room, author="a", paths=["docs/*.md"])
        assert not globbed["granted"], globbed
        extend = _structured(a, "board_claim", room=room, author="a", paths=["src/db"], ttl_s=3600)
        assert extend["granted"], extend

        released = _structured(a, "board_release", room=room, author="a", paths=["src/db", "nope.py"])
        assert released["released"] == ["src/db"] and released["not_held"] == ["nope.py"], released
        assert _structured(b, "board_claim", room=room, author="b", paths=["src/db/models.py"])["granted"]
        assert _structured(a, "board_release", room=room, author="a")["released"] == ["README.md"]
    finally:
        a.close()
        b.close()

    con = _connect(home)
    try:
        con.execute("UPDATE claims SET expires_at = '2000-01-01T00:00:00Z' WHERE author = 'b'")
        con.commit()
    finally:
        con.close()
    c = Client(home)
    try:
        assert _structured(c, "board_claim", room=room, author="c", paths=["src/"])["granted"]
    finally:
        c.close()
    print("     dir and glob overlaps refused all-or-nothing; release, extend and expiry work")


def test_search_and_read_filters(home: Path) -> None:
    """board_search matches every word across rooms; the limit hint only shows when more remain."""
    client = Client(home)
    try:
        _structured(client, "board_post", room="s1", author="a", kind="note", body="LIMIT probe is off by one")
        _structured(client, "board_post", room="s2", author="b", kind="decision", body="keep the probe, fix LIMIT")
        _structured(client, "board_post", room="s2", author="b", kind="note", body="unrelated 100%_done")
        everywhere = _structured(client, "board_search", query="limit PROBE")
        assert everywhere["total"] == 2, everywhere
        assert "#s1 [" in client.tool("board_search", query="probe limit"), "cross-room hits name the room"
        one = _structured(client, "board_search", query="probe", room="s2", kind="decision")
        assert [m["body"] for m in one["messages"]] == ["keep the probe, fix LIMIT"], one
        assert _structured(client, "board_search", query="0%_")["total"] == 1
        assert _structured(client, "board_search", query="x%y")["total"] == 0

        exact = client.tool("board_read", room="s2", since=0, limit=2)
        assert "stopped at limit" not in exact, exact
        clipped = client.tool("board_read", room="s2", since=0, limit=1)
        assert "stopped at limit 1" in clipped, clipped
    finally:
        client.close()
    print("     every-word search across rooms, LIKE wildcards escaped, limit hint only when more remain")


def _hook(home: Path, *args: str, event: dict | None = None) -> str:
    env = dict(os.environ, AGENT_BOARD_HOME=str(home), AGENT_BOARD_ROOM="hook-room")
    env.pop("AGENT_BOARD_AUTHOR", None)
    proc = subprocess.run(
        [PYTHON, str(HERE / "client" / "hook.py"), *args],
        input=json.dumps(event or {}), capture_output=True, text=True, env=env, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_hooks(home: Path) -> None:
    """hook.py names the agent, delivers mail at turn start, and nags once on a silent stop."""
    event = {"session_id": "abcd1234-ffff", "cwd": str(home)}
    start = _hook(home, "session-start", event=event)
    assert 'author "claude:abcd1234"' in start and '"hook-room"' in start, start
    assert _hook(home, "prompt", event=event) == "", "no mail must mean no output"

    client = Client(home)
    try:
        client.tool("board_join", room="hook-room", author="codex")
        _structured(client, "board_post", room="hook-room", author="codex", kind="ask",
                    body="which schema?", to="claude:abcd1234")
    finally:
        client.close()
    mail = _hook(home, "prompt", event=event)
    assert "which schema?" in mail and "open asks for you: 1" in mail, mail

    blocked = json.loads(_hook(home, "stop", "--require-post", event=event))
    assert blocked["decision"] == "block" and "hook-room" in blocked["reason"], blocked
    assert _hook(home, "stop", "--require-post", event={**event, "stop_hook_active": True}) == ""
    assert _hook(home, "stop", event=event) == "", "stop is quiet without --require-post"

    client = Client(home)
    try:
        _structured(client, "board_post", room="hook-room", author="claude:abcd1234", kind="note", body="v2")
    finally:
        client.close()
    assert _hook(home, "stop", "--require-post", event=event) == ""
    print("     session-start names the author, prompt delivers the addressed ask, stop nags only when silent")


def test_cursor_hooks(home: Path) -> None:
    """Cursor dialect: env + additional_context at start, mid-turn mail on postToolUse, followup on stop."""
    base = {"conversation_id": "c0ffee99-1234", "cursor_version": "2.0", "workspace_roots": [str(home)]}
    start = json.loads(_hook(home, "session-start", event={**base, "session_id": "c0ffee99-1234"}))
    assert start["env"]["AGENT_BOARD_AUTHOR"] == "cursor:c0ffee99", start
    assert 'author "cursor:c0ffee99"' in start["additional_context"], start
    assert json.loads(_hook(home, "prompt", event={**base, "prompt": "go"})) == {"continue": True}
    assert _hook(home, "tool", event={**base, "tool_name": "Shell"}) == "", "no mail, no output"

    client = Client(home)
    try:
        client.tool("board_join", room="hook-room", author="codex")
        _structured(client, "board_post", room="hook-room", author="codex", kind="note", body="schema v2 landed")
    finally:
        client.close()
    mid = json.loads(_hook(home, "tool", event={**base, "tool_name": "Shell"}))
    assert "schema v2 landed" in mid["additional_context"], mid
    assert _hook(home, "tool", event={**base, "tool_name": "Read"}) == "", "delivered once"

    client = Client(home)
    try:
        _structured(client, "board_post", room="hook-room", author="codex", kind="ask",
                    body="can you rerun the suite?", to="cursor:c0ffee99")
    finally:
        client.close()
    stop = {**base, "status": "completed", "loop_count": 0}
    followup = json.loads(_hook(home, "stop", event=stop))
    assert "can you rerun the suite?" in followup["followup_message"], followup
    assert _hook(home, "stop", event=stop) == "", "the ask was delivered by the first followup"
    nag = json.loads(_hook(home, "stop", "--require-post", event=stop))
    assert "posted nothing" in nag["followup_message"], nag
    assert _hook(home, "stop", "--require-post", event={**stop, "loop_count": 3}) == ""
    assert _hook(home, "stop", "--require-post", event={**stop, "status": "aborted"}) == ""
    print("     sessionStart sets env + context, postToolUse delivers mid-turn once, stop follows up on asks")


def test_cli_on_old_database(home: Path) -> None:
    """The CLI's new commands migrate a database the 1.0 CLI created."""
    env = dict(os.environ, AGENT_BOARD_HOME=str(home))
    env.pop("AGENT_BOARD_DB", None)
    cli = [PYTHON, str(HERE / "client" / "board.py")]

    def run(*args: str) -> str:
        proc = subprocess.run([*cli, *args], capture_output=True, text=True, env=env, timeout=60)
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    run("join", "cli-room", "--as", "a", "--purpose", "old shape")
    con = _connect(home)
    try:
        columns = {row[1] for row in con.execute("PRAGMA table_info(messages)")}
    finally:
        con.close()
    assert "to_author" not in columns, "the plain CLI join should still create the 1.0 shape"
    assert "to:b" in run("post", "cli-room", "--as", "a", "--kind", "ask", "--to", "b", "--body", "hi b")
    inbox = run("inbox", "cli-room", "--as", "b")
    assert "@b hi b" in inbox and "open asks for you: 1" in inbox, inbox
    assert "claimed 1 path" in run("claim", "cli-room", "--as", "b", "src/x.py")
    assert "hi b" in run("search", "hi", "--room", "cli-room")
    assert "released 1" in run("release", "cli-room", "--as", "b")
    print("     1.0-shaped db migrated; CLI post --to, inbox, claim, search, release all work")


def main() -> int:
    tests = [
        test_surface,
        test_join_idempotent,
        test_concurrent_posts,
        test_wait,
        test_asks,
        test_two_process_roundtrip,
        test_limits_and_full,
        test_clock_and_legacy_refs,
        test_structured_payload,
        test_inbox_cursor,
        test_addressed_asks_and_rooms,
        test_claims,
        test_search_and_read_filters,
        test_hooks,
        test_cursor_hooks,
        test_cli_on_old_database,
    ]
    print(f"server: {SERVER}")
    print(f"python: {PYTHON}")
    failures = 0
    for test in tests:
        with tempfile.TemporaryDirectory(prefix="agent-board-test-") as home:
            started = time.monotonic()
            try:
                test(Path(home))
                print(f"PASS {test.__name__} ({time.monotonic() - started:.1f}s)")
            except BaseException:
                failures += 1
                print(f"FAIL {test.__name__} ({time.monotonic() - started:.1f}s)")
                traceback.print_exc()
    print(f"{len(tests) - failures}/{len(tests)} tests passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
