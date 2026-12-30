# agent-board conformance suite

Black-box tests for the `agent-board` MCP message board. The server is spawned as
an MCP stdio subprocess and only the documented tool contract is exercised
(`board_join`, `board_post`, `board_read`, `board_wait`, `board_asks`,
`board_roster`). No server or client source is imported, read or assumed.

Python 3.10+ and the standard library only; no pytest needed (though `pytest -v
tests/` collects it).

**Structured results are the contract.** `board_post` must return a `seq`, and
`board_read` / `board_wait` must return `{messages, next_since}` as structured
content (`structuredContent`, or a text block that is JSON — anything a client
can parse without scraping prose). The compact `[42] 13:04 codex note: ...`
rendering is human-facing output: it is tolerated, and one test asserts it stays
parseable, but no behavioural assertion is ever made against it.

## Pointing the suite at a server

Set `AGENT_BOARD_SERVER` to the command that starts the server on stdio:

```sh
AGENT_BOARD_SERVER="node /path/to/agent-board/server.mjs" ./run_tests.sh
AGENT_BOARD_SERVER="python3 /path/to/agent-board/server.py" ./run_tests.sh
```

A JSON array is also accepted, which is the unambiguous form when the path
contains spaces:

```sh
AGENT_BOARD_SERVER='["C:/Program Files/nodejs/node.exe", "C:/path/to/agent-board/server.mjs"]' ./run_tests.sh
```

`--server CMD` does the same for a single run:

```sh
./run_tests.sh --server "node /path/to/server.mjs" -v
```

On Windows, use forward slashes in a JSON array (`C:/path/to/server.py`), or
escape the backslashes. A malformed `AGENT_BOARD_SERVER` is reported as a
configuration error rather than being silently skipped.

If `AGENT_BOARD_SERVER` is unset, the suite looks for `server.mjs`, `server.js`,
`mcp-server.mjs`, `mcp-server.js`, `mcp_server.py` or `server.py` in
`~/agent-board`, then for `agent-board-mcp` in `~/.local/bin`.

If nothing is found — or the thing that is found does not finish an MCP
handshake — **the whole suite skips with exit status 0 and a message** instead of
failing, so it is safe to run while the server is still being written.

The first line of output says what was launched, whether the board was isolated,
and which result encoding the server produced:

```
agent-board conformance: server=[...] (auto-discovered), db=.../board.db
  (isolated=True, via AGENT_BOARD_DB), results=structured
```

## Running

```sh
./run_tests.sh                 # Git Bash / POSIX, whole suite
./run_tests.ps1                # PowerShell, whole suite
./run_tests.sh -v               # verbose, per-test
./run_tests.sh test_agent_board.BoardTest.test_04_read_paging_walks_room_once
python3 test_agent_board.py -v  # same thing without the wrapper
./run_tests.sh --repeat 5       # 5 rounds back to back, pass count per round
```

`--repeat N` exists so flakiness in the concurrency and wait tests cannot hide:

```
round 1/5: 13/13 passed in 5s
round 2/5: 13/13 passed in 5s
...
summary: 5/5 rounds clean
```

A round that fails prints its `FAIL:`/`ERROR:` lines with the assertion text, and
the runner exits non-zero if any round is not clean. `--repeat` is implemented in
`run_tests.sh` only; `run_tests.ps1` runs the suite once.

## Which database the tests use

Servers that accept one of `AGENT_BOARD_DB`, `AGENT_BOARD_DB_PATH`, `BOARD_DB`,
`AGENT_BOARD_HOME`, `AGENT_BOARD_DATA_DIR` or `AGENT_BOARD_STATE_DIR` are pointed
at a fresh temporary directory, and the probe verifies the writes really landed
there (a write that still shows up in the real board means the variable was
ignored, and the suite falls back).

Otherwise the suite uses the real `~/.agent-board/board.db` with
throwaway room names of the form `test-<12 hex chars>`. Every test deletes its
room's rows from `messages` and `rooms` in teardown (and again at session exit),
so it leaves nothing behind. The DB is used for cleanup only, plus the schema
check in test 11; all behavioural assertions go through the tools.

## What is covered

1. `board_join` twice with the same author is idempotent and returns the same room.
2. Two server processes each post 100 messages at once: 200 distinct, ordered seqs,
   every acknowledged body readable exactly once.
3. `board_wait` returns within ~1 s of a post landing, then returns empty after
   `timeout_s` and leaves the server usable.
4. `since`/`next_since` paging with `limit` walks a 23-message room exactly once,
   and `next_since` is asserted to be the **last seq of the page** (inclusive
   cursor, never last+1), including on an empty page and past the end.
5. `board_asks` lists an unanswered ask, and drops it after a `kind=answer` with
   `reply_to` pointing at that seq.
6. `board_roster` lists each author with their latest `kind=status` body.
7. SIGKILL mid-run: acknowledged messages and their bodies survive, seq never reuses.
8. Body size: 9000 bytes and 8193 bytes are stored as a short body plus an
   attached message.txt with the full text; exactly 8192 bytes stays inline.
9. `"Foo Bar!"` normalises to `foo-bar` consistently (a post through the raw id is
   readable there); a 74-character id is **rejected** with a message naming the
   64-character limit, never truncated.
10. A joined-but-empty room and a nonexistent room both give a structured empty
    result or a clear error, and the process keeps answering afterwards.
11. Schema cross-check: `journal_mode=wal`, the documented `rooms`/`messages`
    columns exist, and an acknowledged seq is really in `messages`.
12. Load: three clients each hold a `board_wait` (5 s timeout) on one room, a
    `board_read` still answers while they block, then one post wakes all three
    exactly once with no duplicate delivery and no duplicate row.
13. The compact text rendering stays parseable: `posted [N] ...`, the
    `[seq] HH:MM author kind: body` lines, and `next_since: N` all agree with the
    structured payload.
14. A corrupt database file is moved aside as `board.db.corrupt-*`, a fresh board
    is created, and initialize plus tool results report the recovery.
15. An unopenable database path gives a clear tool error and the server stays up.
16. A killed server process releases its author name without `takeover`; a live
    session's author name is still refused.
17. The Web UI rejects a foreign `Host` header (DNS rebinding) for reads and room
    deletion.
18. Uploaded HTML files are served with a sandboxing Content-Security-Policy.

## Interpretations worth knowing

- `since` is exclusive (`seq > since`) and `next_since` is inclusive: it is the
  last seq delivered, so passing it back resumes without a gap or a repeat. This
  is asserted in test 4 on purpose.
- The inline body limit is inclusive: 8192 bytes stays in the message; 8193
  bytes is saved as message.txt and attached. Posts over 8 MB are still refused.
- Room ids over 64 characters are rejected, not truncated; shorter malformed ids
  are normalised to `[a-z0-9-]`.
- `reply_to` is sent as the ask's integer `seq`.
- `board_join`, `board_asks` and `board_roster` result shapes vary more than the
  spec fixes, so those readers accept structured payloads or the compact text
  (`room ...`, `open questions ...`, `author ... status: ...`). `board_post`,
  `board_read` and `board_wait` are held to structured content only.
