"""Black-box conformance tests for the agent-board MCP message board.

The server is spawned as an MCP stdio subprocess and only its documented tool
contract is exercised. Rooms are unique throwaway names (prefix "test-") and
are deleted afterwards from the resolved database.

board_post / board_read / board_wait must return structured payloads (a seq, or
{messages, next_since}); the compact text rendering is tolerated as human-facing
output and only asserted by the rendering test. If no server entrypoint can be
found, the whole suite skips with a message.

Run with:
    ./run_tests.sh                       (Git Bash / POSIX)
    ./run_tests.sh --repeat 5            (5 back-to-back rounds, pass count each)
    .\\run_tests.ps1                      (PowerShell)
    python3 test_agent_board.py -v
    AGENT_BOARD_SERVER="node /path/to/server.mjs" ./run_tests.sh -v
"""

import collections
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import board_testlib as bt  # noqa: E402

H = None

REQUIRED_MESSAGE_COLUMNS = {
    "seq", "room", "author", "kind", "body", "refs", "reply_to", "created_at",
}
REQUIRED_ROOM_COLUMNS = {"id", "created_at", "purpose"}
ROOM_ID_RE = r"^[a-z0-9-]{1,64}$"


def setUpModule():
    global H
    H = bt.Harness()
    try:
        H.probe()
    except bt.ServerUnavailable as exc:
        raise unittest.SkipTest("no agent-board server yet: %s" % exc)
    except bt.ServerUnusable as exc:
        # A half-written server must not fail the suite; point the suite at the
        # real thing with AGENT_BOARD_SERVER when it is ready.
        raise unittest.SkipTest("agent-board server is not usable yet: %s" % exc)
    print("agent-board conformance: %s" % H.describe(), file=sys.stderr)


def tearDownModule():
    if H is not None:
        H.close()


class BoardTest(unittest.TestCase):
    """Common helpers: one throwaway room per test, fully cleaned up after."""

    def setUp(self):
        if H is None:  # pragma: no cover - setUpModule already skips
            self.skipTest("harness unavailable")
        self.room = H.new_room()
        self.addCleanup(H.cleanup, self.room)

    # -- client + call helpers -------------------------------------------

    def client(self, **kwargs):
        client = H.start(**kwargs)
        self.addCleanup(client.close)
        return client

    def ok(self, result, what):
        if result.failed:
            self.fail("%s failed: %s" % (what, result.error_text() or "(no message)"))
        return result

    def join(self, client, author, room=None, **extra):
        payload = {"room": room or self.room, "author": author, "purpose": "conformance test"}
        payload.update(extra)
        return self.ok(
            client.tool(
                "board_join",
                payload,
                timeout=20.0,
            ),
            "board_join(%s)" % author,
        )

    def post(self, client, author, body, kind="note", room=None, **extra):
        arguments = {"room": room or self.room, "author": author, "kind": kind, "body": body}
        arguments.update(extra)
        return self.ok(
            client.tool("board_post", arguments, timeout=30.0),
            "board_post(%s, %s)" % (author, kind),
        )

    def read_page(self, client, since=0, limit=200, room=None, timeout=30.0):
        result = self.ok(
            client.tool(
                "board_read",
                {"room": room or self.room, "since": since, "limit": limit},
                timeout=timeout,
            ),
            "board_read(since=%r, limit=%r)" % (since, limit),
        )
        page = bt.messages(result)
        return page, bt.next_since(result)

    def read_all(self, client, room=None):
        return self.read_page(client, since=0, limit=500, room=room)[0]

    def assert_alive(self, client):
        """The process still answers after a questionable call."""
        probe_room = H.new_room("test-live")
        self.addCleanup(H.cleanup, probe_room)
        self.join(client, "liveness", room=probe_room)
        self.post(client, "liveness", "still here", room=probe_room)
        page, _ = self.read_page(client, since=0, limit=10, room=probe_room)
        self.assertEqual(len(page), 1, "server stopped working after the previous call")

    # -- 1 ---------------------------------------------------------------

    def test_01_join_is_idempotent(self):
        client = self.client()
        first = self.join(client, "alpha")
        second = self.ok(
            client.tool("board_join", {"room": self.room, "author": "alpha"}, timeout=20.0),
            "second board_join(alpha)",
        )

        room_a = first.room_id()
        room_b = second.room_id()
        self.assertEqual(room_a, room_b, "joining twice returned two different rooms")
        self.assertEqual(room_a, self.room, "join did not return the room that was asked for")
        self.assertRegex(room_a, ROOM_ID_RE)

        # A second author joins the same room, not a new one.
        other = self.join(client, "beta")
        self.assertEqual(other.room_id(), room_a)

        # And the room is shared: what one author posts the other can read.
        self.post(client, "alpha", "hello from alpha")
        page, _ = self.read_page(client, since=0, limit=50)
        self.assertEqual([bt.body_of(m) for m in page], ["hello from alpha"])

    # -- 2 ---------------------------------------------------------------

    def test_02_concurrent_posting_loses_nothing(self):
        total = 100
        barrier = threading.Barrier(2)
        seqs = {}
        failures = []

        def worker(author):
            client = None
            try:
                client = H.start()
                self.ok(
                    client.tool("board_join", {"room": self.room, "author": author}, timeout=20.0),
                    "board_join(%s)" % author,
                )
                barrier.wait(timeout=20)
                assigned = []
                for index in range(total):
                    result = client.tool(
                        "board_post",
                        {
                            "room": self.room,
                            "author": author,
                            "kind": "note",
                            "body": "%s-%d" % (author, index),
                        },
                        timeout=30.0,
                    )
                    if result.failed:
                        raise AssertionError(
                            "post %d by %s failed: %s" % (index, author, result.error_text())
                        )
                    assigned.append(result.seq())
                seqs[author] = assigned
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                failures.append("%s: %r" % (author, exc))
            finally:
                if client is not None:
                    client.close()

        threads = [threading.Thread(target=worker, args=(author,)) for author in ("alpha", "beta")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=90)

        self.assertFalse([t for t in threads if t.is_alive()], "posting threads did not finish")
        self.assertFalse(failures, "concurrent posting reported errors: %s" % failures)
        self.assertEqual(set(seqs), {"alpha", "beta"})

        acknowledged = seqs["alpha"] + seqs["beta"]
        self.assertEqual(len(acknowledged), 2 * total)
        self.assertEqual(
            len(set(acknowledged)), 2 * total, "a seq number was handed out twice"
        )

        reader = self.client()
        page = self.read_all(reader)
        self.assertEqual(
            len(page), 2 * total,
            "board_read returned %d messages but %d were acknowledged"
            % (len(page), 2 * total),
        )
        page_seqs = [bt.seq_of(m) for m in page]
        self.assertEqual(page_seqs, sorted(page_seqs), "messages were not in seq order")
        self.assertEqual(len(set(page_seqs)), len(page_seqs), "board_read repeated a message")
        self.assertEqual(set(page_seqs), set(acknowledged), "acknowledged seqs are not all readable")

        bodies = {bt.body_of(m) for m in page}
        expected = {"alpha-%d" % i for i in range(total)} | {"beta-%d" % i for i in range(total)}
        self.assertEqual(bodies - expected, set(), "unknown bodies came back from board_read")
        self.assertEqual(expected - bodies, set(), "some posted bodies were lost")
        per_author = collections.Counter(bt.author_of(m) for m in page)
        self.assertEqual(dict(per_author), {"alpha": total, "beta": total})

    # -- 3 ---------------------------------------------------------------

    def test_03_wait_returns_on_post_and_times_out_cleanly(self):
        waiter = self.client()
        poster = self.client()
        self.join(waiter, "waiter")
        self.join(poster, "poster")

        page, since = self.read_page(waiter, since=0, limit=10)
        self.assertEqual(page, [], "a freshly joined room already had messages")
        self.assertIsInstance(since, int, "board_read must return an integer next_since")

        body = "wake-up-%s" % uuid.uuid4().hex[:8]
        observed = {}
        post_delay = 0.25

        def wait_call():
            started = time.monotonic()
            try:
                observed["result"] = waiter.tool(
                    "board_wait",
                    {"room": self.room, "since": since, "timeout_s": 8},
                    timeout=20.0,
                )
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                observed["error"] = exc
            observed["elapsed"] = time.monotonic() - started

        thread = threading.Thread(target=wait_call, name="board-wait")
        thread.start()
        time.sleep(post_delay)
        self.post(poster, "poster", body)
        thread.join(timeout=25)

        self.assertFalse(thread.is_alive(), "board_wait never returned after a post landed")
        self.assertNotIn("error", observed, "board_wait raised: %r" % observed.get("error"))
        result = observed["result"]
        self.assertFalse(result.failed, "board_wait failed: %s" % result.error_text())

        elapsed = observed.get("elapsed", 0)
        self.assertLess(
            elapsed, post_delay + 2.0,
            "board_wait took %.2fs for a post that landed after %.2fs" % (elapsed, post_delay),
        )
        self.assertGreaterEqual(
            elapsed, post_delay * 0.5,
            "board_wait returned before the post landed (%.2fs)" % elapsed,
        )
        page = bt.messages(result)
        self.assertTrue(
            any(body in bt.body_of(m) for m in page),
            "board_wait did not return the message that woke it: %r" % (page,),
        )

        cursor = bt.next_since(result)
        self.assertIsInstance(cursor, int, "board_wait must return next_since")
        self.assertEqual(
            cursor, max(bt.seq_of(m) for m in page),
            "board_wait's next_since must be the last seq delivered (inclusive cursor)",
        )

        started = time.monotonic()
        empty = waiter.tool(
            "board_wait", {"room": self.room, "since": cursor, "timeout_s": 1}, timeout=15.0
        )
        elapsed = time.monotonic() - started
        self.assertFalse(empty.failed, "board_wait timeout call failed: %s" % empty.error_text())
        self.assertLess(elapsed, 5.0, "board_wait with timeout_s=1 took %.2fs" % elapsed)
        self.assertEqual(
            bt.messages(empty), [],
            "board_wait returned messages that did not exist",
        )
        self.assert_alive(waiter)

    # -- 4 ---------------------------------------------------------------

    def test_04_read_paging_walks_room_once(self):
        client = self.client()
        self.join(client, "pager")
        count = 23
        posted = {}
        for index in range(count):
            body = "page-%02d" % index
            seq = self.post(client, "pager", body).seq()
            posted[seq] = body

        # Paging follows the server's own cursor, and that cursor is inclusive:
        # the next_since of a page is its last seq, never last+1. Asserted on
        # purpose so nobody "fixes" it into last+1 later.
        page_size = 5
        seen = []
        cursor = 0
        for _ in range(count + 5):
            page, next_cursor = self.read_page(client, since=cursor, limit=page_size)
            if not page:
                self.assertEqual(
                    next_cursor, cursor,
                    "an empty page must leave next_since unchanged (%r -> %r)"
                    % (cursor, next_cursor),
                )
                break
            seen.extend(page)
            self.assertIsInstance(
                next_cursor, int, "board_read must return an integer next_since"
            )
            self.assertEqual(
                next_cursor, max(bt.seq_of(m) for m in page),
                "next_since must be the last seq in the page (inclusive cursor); "
                "the page ended at %r but next_since was %r"
                % (max(bt.seq_of(m) for m in page), next_cursor),
            )
            self.assertGreater(
                next_cursor, cursor,
                "next_since did not advance past %r, so paging would loop" % cursor,
            )
            cursor = next_cursor
        else:
            self.fail("board_read paging did not terminate after %d pages" % (count + 5))

        seqs = [bt.seq_of(m) for m in seen]
        self.assertEqual(len(seqs), count, "paging returned %d of %d messages" % (len(seqs), count))
        self.assertEqual(len(set(seqs)), len(seqs), "paging returned the same message twice")
        self.assertEqual(seqs, sorted(seqs), "paging did not return messages in seq order")
        self.assertEqual(set(seqs), set(posted), "paging skipped messages")
        self.assertEqual(
            {bt.seq_of(m): bt.body_of(m) for m in seen}, posted,
            "paged messages did not match what was posted",
        )

        # A read starting at the end must be empty, not a repeat of the last page.
        tail, tail_cursor = self.read_page(client, since=cursor, limit=page_size)
        self.assertEqual(tail, [], "reading past the end returned messages again")
        self.assertEqual(
            tail_cursor, cursor,
            "reading past the end moved next_since (%r -> %r)" % (cursor, tail_cursor),
        )

    # -- 5 ---------------------------------------------------------------

    def test_05_asks_disappear_when_answered(self):
        client = self.client()
        self.join(client, "asker")
        self.join(client, "answerer")

        ask_seq = self.post(client, "asker", "what is the retry budget?", kind="ask").seq()
        asks = self.ok(
            client.tool("board_asks", {"room": self.room}, timeout=20.0), "board_asks"
        )
        open_seqs = [
            seq for seq in (
                bt.item_seq(item)
                for item in bt.list_of(asks, "asks", "messages", "items", "unanswered", "open")
            )
            if seq is not None
        ]
        self.assertIn(ask_seq, open_seqs, "an unanswered ask was not reported: %r" % (asks.describe(),))

        self.post(client, "answerer", "three", kind="answer", reply_to=ask_seq)

        asks_after = self.ok(
            client.tool("board_asks", {"room": self.room}, timeout=20.0), "board_asks after answer"
        )
        open_after = [
            seq for seq in (
                bt.item_seq(item)
                for item in bt.list_of(asks_after, "asks", "messages", "items", "unanswered", "open")
            )
            if seq is not None
        ]
        self.assertNotIn(
            ask_seq, open_after,
            "the ask was still open after a kind=answer with reply_to=%r" % ask_seq,
        )

        # The answer itself is still a readable message.
        page = self.read_all(client)
        kinds = {bt.kind_of(m) for m in page}
        self.assertIn("answer", kinds)

    # -- 6 ---------------------------------------------------------------

    def test_06_roster_reports_latest_status(self):
        client = self.client()
        for author in ("alpha", "beta", "gamma"):
            self.join(client, author)

        self.post(client, "alpha", "alpha-first", kind="status")
        self.post(client, "alpha", "alpha-second", kind="status")
        self.post(client, "beta", "beta-only", kind="status")
        self.post(client, "gamma", "gamma-only", kind="status")

        roster = self.ok(
            client.tool("board_roster", {"room": self.room}, timeout=20.0), "board_roster"
        )
        entries = bt.roster_entries(roster)
        self.assertTrue(entries, "board_roster returned no authors: %r" % (roster.describe(),))

        status_by_author = {}
        for entry in entries:
            author = bt.entry_author(entry)
            if author:
                status_by_author[author] = bt.entry_status(entry)

        self.assertEqual(
            set(status_by_author) & {"alpha", "beta", "gamma"},
            {"alpha", "beta", "gamma"},
            "board_roster did not list every author: %r" % (status_by_author,),
        )
        self.assertIn("alpha-second", status_by_author.get("alpha", ""),
                      "alpha's latest status was not reported")
        self.assertNotIn("alpha-first", status_by_author.get("alpha", ""),
                         "alpha's older status was reported instead of the latest")
        self.assertIn("beta-only", status_by_author.get("beta", ""))
        self.assertIn("gamma-only", status_by_author.get("gamma", ""))

    # -- 7 ---------------------------------------------------------------

    def test_07_acknowledged_messages_survive_a_kill(self):
        client = self.client()
        self.join(client, "durable")
        acknowledged = {}
        for index in range(6):
            body = "durable-%d" % index
            kind = "ask" if index == 2 else "note"
            acknowledged[self.post(client, "durable", body, kind=kind).seq()] = body

        highest = max(acknowledged)
        client.kill()
        self.assertFalse(client.alive, "the server process survived kill()")

        restarted = self.client()
        # The killed client's session lease is still live, so the restarted client takes over.
        self.join(restarted, "durable", takeover=True)
        page = self.read_all(restarted)
        survivors = {bt.seq_of(m): bt.body_of(m) for m in page}
        for seq, body in acknowledged.items():
            self.assertIn(seq, survivors, "acknowledged seq %d is gone after restart" % seq)
            self.assertEqual(survivors[seq], body, "body changed for seq %d" % seq)

        fresh = self.post(restarted, "durable", "after-restart").seq()
        self.assertGreater(
            fresh, highest,
            "seq %d was reused after restart (highest acknowledged was %d)" % (fresh, highest),
        )
        self.assertNotIn(fresh, acknowledged, "seq %d was handed out twice" % fresh)

        page = self.read_all(restarted)
        seqs = [bt.seq_of(m) for m in page]
        self.assertEqual(len(set(seqs)), len(seqs), "restart produced duplicate seqs")
        self.assertEqual(seqs, sorted(seqs), "restart broke seq ordering")

    # -- 8 ---------------------------------------------------------------

    def test_08_body_size_limit_and_boundary(self):
        client = self.client()
        self.join(client, "verbose")
        self.post(client, "verbose", "small message")

        oversized = "x" * 9000
        result = client.tool(
            "board_post",
            {"room": self.room, "author": "verbose", "kind": "note", "body": oversized},
            timeout=30.0,
        )
        self.assertTrue(
            result.failed,
            "a %d-byte body was accepted (limit is 8 KB): %r"
            % (len(oversized), result.describe()),
        )
        self.assertTrue(
            result.error_text().strip(), "the refusal came back with no error message"
        )
        self.assertTrue(
            result.has_size_hint(),
            "the refusal does not explain the size limit: %r" % result.error_text(),
        )
        self.assertEqual(len(self.read_all(client)), 1, "the refused body was written anyway")

        # The limit is inclusive: exactly 8192 bytes is legal, 8193 is not.
        exact = "y" * 8192
        accepted = client.tool(
            "board_post",
            {"room": self.room, "author": "verbose", "kind": "note", "body": exact},
            timeout=30.0,
        )
        self.assertFalse(
            accepted.failed,
            "a body of exactly 8192 bytes was refused: %s" % accepted.error_text(),
        )
        exact_seq = accepted.seq()
        page = self.read_all(client)
        self.assertEqual(len(page), 2, "the 8192-byte body was not stored")
        self.assertIn(
            exact_seq, [bt.seq_of(m) for m in page],
            "the accepted 8192-byte message is not readable",
        )

        over = "z" * 8193
        refused = client.tool(
            "board_post",
            {"room": self.room, "author": "verbose", "kind": "note", "body": over},
            timeout=30.0,
        )
        self.assertTrue(
            refused.failed,
            "an 8193-byte body was accepted (8192 is the inclusive limit): %r"
            % refused.describe(),
        )
        self.assertTrue(
            refused.has_size_hint(),
            "the 8193-byte refusal does not explain the size limit: %r"
            % refused.error_text(),
        )
        self.assertEqual(
            len(self.read_all(client)), 2, "the 8193-byte body was written anyway"
        )

        # The room still accepts a normal post afterwards.
        self.post(client, "verbose", "after refusals")
        self.assertEqual(len(self.read_all(client)), 3)

    # -- 9 ---------------------------------------------------------------

    def test_09_bad_room_ids_are_normalised_or_rejected(self):
        client = self.client()

        # A short malformed id is normalised, consistently across calls.
        raw = "Foo Bar!"
        result = client.tool("board_join", {"room": raw, "author": "alpha"}, timeout=20.0)
        self.assertFalse(
            result.failed,
            "%r was rejected instead of normalised: %s" % (raw, result.error_text()),
        )
        normalised = result.room_id()
        self.assertRegex(
            normalised, ROOM_ID_RE,
            "room id %r was not normalised to [a-z0-9-]{1,64}: %r" % (raw, normalised),
        )
        self.assertEqual(
            normalised, "foo-bar", "%r normalised to %r" % (raw, normalised)
        )

        # Posting with the raw id must land in the same room, not a second
        # silently-created variant.
        body = "post-via-%s" % uuid.uuid4().hex[:8]
        self.post(client, "alpha", body, room=raw)
        page, _ = self.read_page(client, since=0, limit=50, room=normalised)
        self.assertEqual(
            [bt.body_of(m) for m in page], [body],
            "a post to %r was not readable at the normalised room %r" % (raw, normalised),
        )
        again = client.tool("board_join", {"room": raw, "author": "alpha"}, timeout=20.0)
        self.assertEqual(
            again.room_id(), normalised,
            "the same room id normalised differently on the second call",
        )
        H.cleanup(normalised)

        # Over length is rejection, not truncation: a truncated id would silently
        # move messages into a room nobody asked for.
        long_id = "Test" + "A" * 70
        rejected = client.tool("board_join", {"room": long_id, "author": "alpha"}, timeout=20.0)
        self.assertTrue(
            rejected.failed,
            "a %d-character room id was accepted instead of rejected: %r"
            % (len(long_id), rejected.describe()),
        )
        self.assertTrue(
            rejected.error_text().strip(),
            "the over-length refusal came back with no message",
        )
        self.assertIn(
            "64", rejected.error_text(),
            "the over-length refusal does not mention the 64-character limit: %r"
            % rejected.error_text(),
        )

        self.assert_alive(client)

    # -- 10 --------------------------------------------------------------

    def test_10_empty_and_missing_rooms_do_not_crash(self):
        client = self.client()

        empty_room = H.new_room("test-empty")
        self.addCleanup(H.cleanup, empty_room)
        self.join(client, "alpha", room=empty_room)
        result = client.tool(
            "board_read", {"room": empty_room, "since": 0, "limit": 10}, timeout=20.0
        )
        if result.failed:
            self.assertTrue(result.error_text().strip(), "empty room read failed silently")
        else:
            self.assertEqual(bt.messages(result), [], "an empty room returned messages")
            self.assertIsInstance(
                bt.next_since(result), int,
                "an empty room read must still return next_since: %r" % (result.describe(),),
            )

        missing_room = "test-missing-%s" % uuid.uuid4().hex[:12]
        self.addCleanup(H.cleanup, missing_room)
        missing = client.tool(
            "board_read", {"room": missing_room, "since": 0, "limit": 10}, timeout=20.0
        )
        if missing.failed:
            self.assertTrue(
                missing.error_text().strip(),
                "a nonexistent room produced an error with no message",
            )
        else:
            self.assertEqual(
                bt.messages(missing), [],
                "a nonexistent room returned messages",
            )
            self.assertIsInstance(
                bt.next_since(missing), int,
                "a nonexistent room read returned no next_since: %r" % (missing.describe(),),
            )

        self.assert_alive(client)

    # -- 11 --------------------------------------------------------------

    def test_11_database_contract(self):
        """Cross-check the published schema and WAL mode (uses the DB directly)."""
        client = self.client()
        self.join(client, "schema")
        body = "schema-probe-%s" % uuid.uuid4().hex[:8]
        seq = self.post(client, "schema", body).seq()

        path = H.db_path
        if not path or not os.path.exists(path):
            self.skipTest(
                "no SQLite file at %r (set AGENT_BOARD_SERVER, or the server may keep "
                "its database elsewhere)" % (path,)
            )
        try:
            connection = sqlite3.connect(
                "file:%s?mode=ro" % path.replace("\\", "/"), uri=True, timeout=10
            )
        except sqlite3.Error:
            connection = sqlite3.connect(path, timeout=10)
        try:
            journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0].lower()
            self.assertEqual(journal_mode, "wal", "database is not in WAL mode")

            message_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(messages)")
            }
            self.assertTrue(message_columns, "no messages table")
            self.assertFalse(
                REQUIRED_MESSAGE_COLUMNS - message_columns,
                "messages is missing columns: %s" % sorted(REQUIRED_MESSAGE_COLUMNS - message_columns),
            )
            room_columns = {row[1] for row in connection.execute("PRAGMA table_info(rooms)")}
            self.assertTrue(room_columns, "no rooms table")
            self.assertFalse(
                REQUIRED_ROOM_COLUMNS - room_columns,
                "rooms is missing columns: %s" % sorted(REQUIRED_ROOM_COLUMNS - room_columns),
            )

            row = connection.execute(
                "SELECT body FROM messages WHERE seq = ? AND room = ?", (seq, self.room)
            ).fetchone()
            self.assertIsNotNone(
                row, "the acknowledged message is not in messages(seq=%r, room=%r)" % (seq, self.room)
            )
            self.assertEqual(row[0], body)
        finally:
            connection.close()

    # -- 12 --------------------------------------------------------------

    def test_12_wait_under_load_three_clients(self):
        """Three waits on one room, one post: one wake each, no duplicate delivery."""
        waiters = [self.client() for _ in range(3)]
        for index, waiter in enumerate(waiters):
            self.join(waiter, "waiter-%d" % index)
        ops = self.client()
        self.join(ops, "poster")

        page, since = self.read_page(ops, since=0, limit=10)
        self.assertEqual(page, [])
        self.assertIsInstance(since, int, "board_read must return an integer next_since")

        body = "load-%s" % uuid.uuid4().hex[:8]
        observed = {}

        def hold(index):
            started = time.monotonic()
            try:
                observed[index] = {
                    "result": waiters[index].tool(
                        "board_wait",
                        {"room": self.room, "since": since, "timeout_s": 5},
                        timeout=15.0,
                    ),
                    "elapsed": time.monotonic() - started,
                }
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                observed[index] = {"error": exc, "elapsed": time.monotonic() - started}

        threads = [
            threading.Thread(target=hold, args=(index,), name="wait-%d" % index)
            for index in range(3)
        ]
        for thread in threads:
            thread.start()

        # While all three waits are blocked, the server must still answer a read.
        time.sleep(0.4)
        read_started = time.monotonic()
        during = ops.tool(
            "board_read", {"room": self.room, "since": 0, "limit": 10}, timeout=6.0
        )
        read_elapsed = time.monotonic() - read_started
        self.assertFalse(
            during.failed,
            "board_read failed while three waits were in flight: %s" % during.error_text(),
        )
        self.assertEqual(bt.messages(during), [], "a message existed before the post")
        self.assertLess(
            read_elapsed, 2.0,
            "board_read took %.2fs while three board_wait calls were in flight"
            % read_elapsed,
        )
        returned_early = [t.name for t in threads if not t.is_alive()]
        self.assertEqual(
            returned_early, [],
            "board_wait returned before any message was posted: %s" % returned_early,
        )

        seq = self.post(ops, "poster", body).seq()
        for thread in threads:
            thread.join(timeout=20)
        self.assertEqual(
            [t.name for t in threads if t.is_alive()], [],
            "board_wait hung past its 5s timeout",
        )

        for index in range(3):
            entry = observed.get(index)
            self.assertIsNotNone(entry, "waiter %d produced no result" % index)
            self.assertNotIn("error", entry, "waiter %d raised: %r" % (index, entry.get("error")))
            result = entry["result"]
            self.assertFalse(
                result.failed, "waiter %d failed: %s" % (index, result.error_text())
            )
            delivered = bt.messages(result)
            self.assertEqual(
                [bt.seq_of(m) for m in delivered], [seq],
                "waiter %d did not receive exactly the new message once: %r"
                % (index, delivered),
            )
            self.assertEqual(bt.body_of(delivered[0]), body)
            self.assertLess(
                entry["elapsed"], 0.4 + 3.0,
                "waiter %d took %.2fs to wake" % (index, entry["elapsed"]),
            )

        page = self.read_all(ops)
        self.assertEqual(
            [bt.seq_of(m) for m in page], [seq],
            "the single post was stored more than once",
        )

    # -- 13 --------------------------------------------------------------

    def test_13_compact_text_rendering_is_parseable(self):
        """The human rendering stays readable even though it is not the contract."""
        client = self.client()
        self.join(client, "alpha")
        body = "rendering probe %s" % uuid.uuid4().hex[:6]
        posted = self.post(client, "alpha", body)
        rendered_seq = posted.text_seq()
        self.assertIsNotNone(
            rendered_seq,
            "board_post's human text does not show the new seq: %r" % posted.text,
        )

        result = self.ok(
            client.tool("board_read", {"room": self.room, "since": 0, "limit": 10}, timeout=20.0),
            "board_read",
        )
        rendered = bt.parse_text_messages(result.text)
        self.assertTrue(
            rendered, "the compact text showed no parseable message: %r" % result.text
        )
        self.assertEqual([m["seq"] for m in rendered], [rendered_seq])
        self.assertEqual(rendered[0]["author"], "alpha")
        self.assertEqual(rendered[0]["kind"], "note")
        self.assertEqual(rendered[0]["body"], body)
        self.assertEqual(
            bt.parse_text_next_since(result.text), rendered_seq,
            "the human text's next_since footer does not point at the last message: %r"
            % result.text,
        )

        # When the server also returns structured data, both encodings must agree.
        if result.structured:
            page = bt.messages(result)
            self.assertEqual([m["seq"] for m in rendered], [bt.seq_of(m) for m in page])
            self.assertEqual(rendered[0]["author"], bt.author_of(page[0]))
            self.assertEqual(rendered[0]["body"], bt.body_of(page[0]))
            self.assertEqual(bt.parse_text_next_since(result.text), bt.next_since(result))


if __name__ == "__main__":
    # Allow --server "cmd" before unittest sees argv.
    argv = [sys.argv[0]]
    index = 1
    while index < len(sys.argv):
        argument = sys.argv[index]
        if argument == "--server" and index + 1 < len(sys.argv):
            os.environ["AGENT_BOARD_SERVER"] = sys.argv[index + 1]
            index += 2
            continue
        if argument.startswith("--server="):
            os.environ["AGENT_BOARD_SERVER"] = argument.split("=", 1)[1]
            index += 1
            continue
        argv.append(argument)
        index += 1
    unittest.main(argv=argv, verbosity=2)
