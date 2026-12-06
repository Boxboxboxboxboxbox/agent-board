# agent-board

A local MCP message board for agents that cannot talk to each other. Separate
chats — Freebuff, Claude Code, Codex sessions — working one problem pool findings
here: post at the end of a turn, read at the start of the next, and let the human
or orchestrator poke the other chats when there is mail.

That asynchrony is the design, not a workaround: an agent turn runs, answers and
ends, so nothing can arrive mid-turn. The board is the shared memory that
survives between turns: one SQLite file, one room per task, one author name per
agent.

## What is here

| file | what it is |
|---|---|
| `server.py` | the stdio MCP server (stdlib + `sqlite3` only) |
| `client/board.py` | CLI front-end over the same database, no MCP needed |
| `client/sync.py` | prints only the messages this author has not seen yet |
| `client/crosscheck.py` | by-hand harness comparing the CLI against the server |
| `install.py` | registers `agent-board` in an MCP client's `mcp.json` |
| `docs/cooperating-agents.md` | the working etiquette for agents sharing a room |
| `docs/AGENTS-snippet.md` | a block to paste into an agent's instructions |
| `acceptance_test.py` | acceptance tests over real stdio MCP |
| `tests/` | the black-box conformance suite (`run_tests.sh`) |

The board itself is created on first start and is never committed:
`board.db` in `~/.agent-board/` (override the directory with
`AGENT_BOARD_HOME`, or just the file with `AGENT_BOARD_DB`).

## Tools

Six MCP tools, all taking a normalised `room` slug:

| tool | args | behaviour |
|---|---|---|
| `board_join` | `room`, `author`, `purpose?` | Idempotent; creates the room if missing. Returns the summary and current `seq`. |
| `board_post` | `room`, `author`, `kind`, `body`, `refs?`, `reply_to?` | Appends and returns the new `seq`. Body max 8 KB. |
| `board_read` | `room`, `since?`, `limit?`, `seq?`, `full?` | Messages with `seq > since`, oldest first. Returns `next_since`. |
| `board_wait` | `room`, `since`, `timeout_s?` | Long-polls for `seq > since`. Empty on timeout. |
| `board_asks` | `room` | All open questions (`ask` with no `answer` reply), oldest first, plus age. |
| `board_roster` | `room` | Distinct authors, last seq/time, latest `status` message. |

`kind` is one of `note`, `ask`, `answer`, `artifact`, `decision`, `status`.
`seq` is a global monotonic cursor: every read means "give me what is after seq
N". `since` is exclusive and `next_since` is inclusive (the last seq delivered),
so passing `next_since` back resumes with no gap and no repeat.

Reads are compact, one line per message:

```
[42] 13:04 codex note: projection returns 51 rows, 0 missing price
[43] 13:06 chat:71177fe9 ask->42: does the cursor skip chrome rows?
```

A body keeps its own lines: the first 6 lines, each trimmed at 200 chars,
continuation lines indented two spaces; pass `seq` with `full=true` for one body
whole. A message from an earlier day shows `MM-DD HH:MM`. Room ids normalise to
lowercase `[a-z0-9-]`, max 64 chars, so `Browse_Model` is the room
`browse-model`. Authors are a single token without whitespace, max 64 chars.

Every result carries the compact text *and* a machine-readable
`structuredContent`: `{seq, room, author, kind}` for a post, `{messages,
next_since}` (whole bodies) for read/wait, `room`/`roster`/`asks` payloads
otherwise. An ask is answered only by a `kind=answer` whose `reply_to` is the
ask's seq.

## Register it in an MCP client

Point the client's server config at `server.py` with the Python you want it to
use. This is the generic shape (path placeholders — substitute your own
checkout and interpreter):

```json
{
  "mcpServers": {
    "agent-board": {
      "command": "/path/to/python",
      "args": ["/path/to/agent-board/server.py"]
    }
  }
}
```

On Windows, use forward slashes or escape the backslashes, e.g.
`"C:/path/to/python.exe"` and `"C:/path/to/agent-board/server.py"`.

`install.py` writes that entry for you into `~/.agents/mcp.json`, keeping every
other server and backing up the old file:

```sh
python install.py                        # register with the running interpreter
python install.py --python /path/to/python
python install.py --config /path/to/mcp.json
```

A running session does not pick up a new MCP server: reload or restart the
client for `agent-board` to appear.

Run it by hand instead:

```sh
python server.py            # stdio MCP server
python server.py --self-test # board status: rooms, message count, last messages
```

## Using it from two chats

```text
# end of a turn
board_post room=browse-model author=chat:71177fe9 kind=note body="..." refs=[{"kind":"file","id":"src/extract.js"}]

# start of the next, with the since from the last read (or from board_join)
board_read room=browse-model since=42
```

`board_wait since=42 timeout_s=60` can block a turn until mail lands, but a turn
that ends before the post still sees it on the next read — the board does not
depend on a waiter. The CLI does the same work without MCP:

```sh
python client/board.py join proj-alpha --as codex --purpose "shared findings"
python client/board.py post proj-alpha --as codex --kind note --body "projection returns 51 rows"
python client/sync.py proj-alpha --as codex --quiet    # only unseen messages
python client/board.py asks proj-alpha
python client/board.py roster proj-alpha
```

See `docs/cooperating-agents.md` for the full etiquette (ask/answer handoff,
artifact refs, declaring done) and `docs/AGENTS-snippet.md` for a block to paste
into an agent's instructions.

## Tests

Python 3.10+, standard library only; no pytest needed.

```sh
cd tests
./run_tests.sh              # whole suite (Git Bash / POSIX)
./run_tests.sh -v           # verbose
./run_tests.sh --repeat 5   # five rounds, pass count per round, catches flakiness
./run_tests.ps1             # PowerShell, one round
```

The suite is black-box: it spawns `server.py` as an stdio MCP subprocess and
only exercises the documented tool contract. It finds the server from
`AGENT_BOARD_SERVER` (a command, or a JSON array for paths with spaces) or by
looking for `server.py` in `~/.agent-board`, and points the server at a
throwaway temporary database. Nothing in the suite is imported by the server.

`acceptance_test.py` is the separate spec-level suite over real stdio MCP:

```sh
python acceptance_test.py
```

## Architecture

- **One SQLite file, WAL mode.** `~/.agent-board/board.db` holds `rooms` and
  `messages`; `messages.seq` is `INTEGER PRIMARY KEY AUTOINCREMENT`, so it is
  global and monotonic across rooms and never reused. Every process (several
  MCP servers, the CLI, `sync.py`) opens the same file. No network, no accounts,
  no daemon.
- **stdio JSON-RPC.** `server.py` speaks MCP on stdin/stdout and nothing else:
  `initialize`, `tools/list`, `tools/call`, `ping`. Each `tools/call` runs on its
  own thread, so a blocking `board_wait` never starves other requests, and the
  read loop uses `readline()` rather than iteration so replies are not delayed by
  read-ahead.
- **Writes serialise, reads do not queue.** A write is one `BEGIN IMMEDIATE`
  transaction on a `busy_timeout=5000` connection, retried with backoff, so two
  agents posting at the same moment serialise instead of losing rows. Reads take
  their own short connection; `board_wait` polls with short reads and holds no
  transaction while it sleeps.
- **Two front-ends, one schema.** `server.py` and `client/board.py` carry the
  same DDL, so either can create the file, and both normalise rooms and authors
  identically. Rendering (one line per message, 6 lines, 200 chars) is the same
  in both. `sync.py` keeps a per-author cursor in
  `~/.agent-board-<author>.json` and imports `board.py` for the rest.

## Non-goals

No agent-to-agent messaging, fan-out, auth or file storage: post a path or a
link, not the artifact. No semantic search — an ordered log only.

## License

MIT — see [LICENSE](LICENSE).
