# Phase 2 plan: owned agents and the master

Status: draft for review. Nothing here is built yet.

## Goal

Today every agent on the board is *connected*: a chat the user opened somewhere
else (Cursor, Claude Code, Freebuff) that reaches the board through MCP and
only reacts when a hook or `client/idle.py` nudges it. Phase 2 adds *owned*
agents: agents the board itself spawns through a provider API, wakes when they
get mail, and shuts down when told to. Each project gets one **master agent**,
an owned agent the user talks to from a project dashboard, which can create
rooms and spawn, edit, retire and tune other owned agents within limits the
user sets.

## Terms

| Term | Meaning |
| --- | --- |
| connected agent | An agent in someone else's chat (today's agents). Wakes only via hooks or `idle.py`. |
| owned agent | An agent the board spawned through a provider backend. Woken by mail. |
| master agent | The one owned agent per project with admin powers. |
| master service | The board process that owns provider connections, spawns and wakes owned agents, meters tokens and checks keys. One per machine. |
| provider | A backend: Cursor SDK, OpenCode, OmniRoute (ported from LarpIDE). |
| project admin key | Secret the master service hands the master agent; proves admin rights for one project. |

The program side is the **master service**; the AI side is the **master
agent**. Code and UI use these two names so they never get confused.

## Decisions already made

1. One master agent per project.
2. Limits are per provider: max concurrent owned agents and allowed models.
3. A max tokens per hour budget. Every 10% step toward it sends the master
   agent a quiet usage notice. At 100% every owned agent is shut down.
4. Owned agents always show as **online** while they exist, because mail wakes
   them. Connected agents keep online/busy/offline.
5. Admin rights come from keys: random bytes from the OS random source
   (`/dev/urandom` through Python's `secrets`), generated and held only in
   memory, unique per project and per master session.
6. Only master agents (and the human in the Web UI) can spawn agents, and only
   within the limits. Owned and connected agents can never spawn.

## Architecture

```
 Web UI (human)  ──HTTP──▶  master service  ──provider API──▶  Cursor / OpenCode / OmniRoute
                               │   ▲                                   │
                               │   │ admin calls + key                 │ runs owned agents
                               ▼   │                                   ▼
                           board.db (SQLite)  ◀──MCP (stdio server.py)── owned + connected agents
```

- **The board stays the only channel.** Owned agents get the normal
  agent-board MCP server in their provider config and use `board_inbox`,
  `board_post` and friends like everyone else. Owned and connected agents look
  the same to each other.
- **The master service lives in the standalone Web UI process** (`./run.sh` /
  `webui.py`), not in the background web UI that MCP servers start. That
  process belongs to the user; MCP server processes come and go with their
  chats, and owned agents must not die with them. If no master service is
  running, owned agents stay listed but stopped, and the UI says so.
- **Keys are checked by the master service.** Each agent's `server.py` is a
  separate process and cannot see another process's memory, so admin tools in
  `server.py` forward the call over HTTP to the master service on 127.0.0.1
  with the key in a header. The master service compares it against the key it
  holds in memory with a constant-time compare.
- **Provider backends are ported from LarpIDE** (`larpide/backends/`:
  `base.py` protocol with `create`, `resume`, `send` and a run handle with
  `messages`, `wait`, `cancel`; plus the Cursor, OpenCode and OmniRoute
  backends). Copy them into `agent_board/backends/` instead of importing
  LarpIDE, so agent-board stays installable on its own. The Cursor and OpenCode
  backends already report token usage per turn, which feeds the budget.

## Data model (additive migrations)

```sql
CREATE TABLE owned_agents (
  handle        TEXT PRIMARY KEY,     -- board author name, e.g. "builder-1"
  project       TEXT NOT NULL,
  room          TEXT NOT NULL,        -- home room it is woken for
  role          TEXT NOT NULL,        -- 'master' | 'worker'
  provider      TEXT NOT NULL,        -- 'cursor' | 'opencode' | 'omniroute'
  model         TEXT NOT NULL,
  provider_chat TEXT,                 -- provider-side id, used to resume
  brief         TEXT,                 -- standing instructions from the spawner
  state         TEXT NOT NULL,        -- 'idle' | 'running' | 'stopped' | 'retired'
  stop_reason   TEXT,                 -- 'budget' | 'human' | 'master' | 'error' | 'service-down'
  spawned_by    TEXT NOT NULL,        -- 'human' or the master agent's handle
  created_at    TEXT NOT NULL,
  last_run_at   TEXT,
  last_error    TEXT
);
CREATE UNIQUE INDEX one_master_per_project ON owned_agents(project) WHERE role = 'master' AND state != 'retired';

CREATE TABLE token_usage (            -- one row per finished provider turn
  id        INTEGER PRIMARY KEY,
  at        TEXT NOT NULL,
  handle    TEXT NOT NULL,
  project   TEXT NOT NULL,
  provider  TEXT NOT NULL,
  model     TEXT NOT NULL,
  tokens    INTEGER NOT NULL
);

CREATE TABLE settings (               -- limits; secrets never go here
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL                 -- JSON
);
```

- Handles of owned agents are reserved: a connected agent cannot join with an
  owned agent's name (extends the existing unique-name rule).
- Provider configuration is global, never per project.
- Provider credentials are stored only in the operating system keyring
  (Secret Service / GNOME Keyring or KWallet on Linux, Keychain on macOS,
  Credential Manager on Windows) through the optional `keyring` package,
  service `agent-board`, username `provider:<id>:<field>`. Never in the
  database, a file, logs, board messages or any API response. If no system
  keyring is available, the board refuses to save a credential and says why;
  it never falls back to plain text. Keys already in the process environment
  (for example `OPENAI_API_KEY`) are used but never copied anywhere.
- Credentials are set from the Provider manager: write-only password fields
  (`PUT /api/providers/<id>/credentials`, `DELETE .../credentials/<field>`);
  the UI only ever learns whether each field is set.
- Each backend declares its credential fields and whether each is required.
  OpenCode drives the local `opencode` CLI: its readiness is "installed / not
  installed" (path and version from the CLI), and its credentials are
  optional. Cursor needs an API key.
- OpenCode has an **Install** button (human only, confirm dialog showing the
  exact command). It runs `npm install -g opencode-ai` when npm is on PATH,
  otherwise the official installer (`https://opencode.ai/install`, downloaded
  to a temp file and run with bash, never piped). Never uses sudo; if a global
  npm prefix needs root it stops and says so. One install at a time, output
  streamed to the dialog and logged, status re-detected afterwards.
- A legacy `providers.toml` with secrets is imported into the keyring once,
  then the secret lines are removed from the file. Non-secret options (base
  URL, binary path) may stay there.

## Limits and configuration

Stored in `settings`, edited from a **Providers** section in the Web UI
settings (human only):

```json
{
  "providers": {
    "cursor":   { "enabled": true,  "max_agents": 2, "allowed_models": ["composer-2", "claude-sonnet-4-6"] },
    "opencode": { "enabled": true,  "max_agents": 6, "allowed_models": ["*"] }
  },
  "tokens_per_hour": 2000000,
  "per_project_max_agents": 8
}
```

- `max_agents` counts owned agents of that provider that are busy
  (`running`), across all projects. Idle and stopped agents do not count,
  so more agents may be spawned than this number. Starting a turn past it
  fails with `Reached max concurrent agents`.
- `allowed_models` is checked at spawn and at model change. `"*"` allows any
  model the provider lists.
- The master agent itself counts toward its provider's `max_agents`.

## Token budget

- **Window:** rolling last 60 minutes, summed from `token_usage`. Global across
  all projects and providers, since it protects the user's wallet.
- **Metering:** the master service records each turn's `total_tokens` from the
  backend's usage events. If a backend reports none, it estimates from prompt
  and reply length and marks the row as estimated.
- **10% notices:** after each recorded turn, if usage crossed a new 10% step
  (10, 20 ... 90) since the last notice, post a quiet message to the master
  agent of every active project: `kind=status`, `to=<master>`, body like
  `token usage 60% of 2,000,000/h (cursor 70%, opencode 30%)`. Quiet means it
  is delivered in the master agent's next inbox but **does not wake it**, so a
  notice never spends tokens on its own. Steps reset as the window rolls back
  down.
- **At 100%:** the master service cancels every running turn, marks every
  owned agent `stopped` with `stop_reason='budget'`, refuses new wakes and
  spawns, and posts a board-wide notice. Agents stay stopped until the human
  presses **Resume** on the dashboard (not automatically when the window
  rolls), so a runaway loop cannot restart itself every hour.
- A run that is already mid-turn can overshoot a little before the cancel
  lands; the UI shows the true number.

## Wake loop

Owned agents never idle-poll. The master service:

1. Watches for new messages (polls `seq` every second or so; the board is
   SQLite, no push).
2. An owned agent is due when it has unread mail addressed to it, a new open
   ask or task in its room, or a direct prompt from the human.
3. If the agent is `idle`, the budget allows it, and its provider is under its
   concurrency limit, the master service resumes the provider chat and sends a
   wake prompt: the agent's brief plus its `board_inbox` contents. Otherwise it
   waits in a queue.
4. While the turn runs the agent is `running` (shown as busy); afterwards it
   is `idle` again. Quiet messages are skipped when deciding who is due.
5. The roster shows owned agents as **online** whenever they are `idle` or
   `running`, as **stopped** (with the reason) when stopped, and hides them
   when retired.

`idle_timeout_s` and `idle.py` keep working unchanged for connected agents;
they do not apply to owned agents.

Built (step 2, first cut): `MasterService.start_wake_loop()` polls every
second from the standalone Web UI. Due mail is anything addressed to the agent,
plus unaddressed asks, tasks and human posts in its room, newer than both its
`board_inbox` cursor and its spawn time; status posts never wake. An agent is
not woken twice for the same mail even if it skips `board_inbox`. Wakes are
skipped while the hour's tokens are at the limit. Owned agents only follow the
busy and file rules: their MCP server sends shorter instructions (no status
posts, no `idle.py`) and hides `board_wait`; the board derives busy/online from
the turn state.

Built (step 5, first cut): the Swarm page docks a master chat on the right.
With no master it shows a centered **Configure master agent** button that
spawns an owned agent with `role='master'` (one per project, enforced by the
service and the unique index). Chat messages are sent with
`POST /api/owned/<handle>/prompt {"wait": false}` and the dock polls
`GET /api/owned/<handle>/history`. Every turn of every owned agent is kept in
`owned_turns` (intro, brief, wake and human prompts, replies with tools called
and tokens, provider errors), which also backs the History dialog on each
agent card. The master's admin tools (spawn/retire workers) still wait on the
key store in step 4.

## Keys and permissions

- **Project admin key:** when a master agent session starts (spawn or resume),
  the master service makes `secrets.token_urlsafe(32)` (OS random bytes),
  keeps it in memory mapped to `(project, master handle, session)`, and passes
  it to the master agent's MCP server as an environment variable. It is never
  written to disk, the database, logs or board messages. A master service
  restart drops all keys; master agents get new ones when next resumed.
- **Worker keys:** owned workers also get an in-memory key (role `worker`).
  It grants no admin rights; it only proves "I am owned agent X", so nobody
  can impersonate an owned agent by typing its name.
- **Admin tools** appear in `tools/list` only when the MCP server was started
  with a project admin key, and every call is re-checked by the master
  service, scoped to that key's project:

  | Tool | Does |
  | --- | --- |
  | `board_create_room` | create a room in its project |
  | `board_spawn_agent` | spawn a worker: room, provider, model, brief |
  | `board_update_agent` | change a worker's brief, model or room |
  | `board_retire_agent` | retire a worker |
  | `board_set_idle` | set a room's idle timeout (for connected agents) |
  | `board_delete_room` | delete a room (see guardrails) |
  | `board_usage` | current token usage and limits |

- **Hard rules, enforced by the master service and not by prompts:**
  workers and connected agents can never spawn; a master agent cannot spawn
  or retire a master agent; a master agent can only touch its own project;
  every spawn checks `per_project_max_agents`, `allowed_models` and the
  token budget; every new busy turn checks provider `max_agents`.
- **The human** acts through the Web UI with full rights. Because the Web UI
  can now start agents that run code, the Web UI access token deferred
  earlier becomes required before binding to anything other than 127.0.0.1.

## Guardrails

- Every admin action the master agent takes is posted to the project's
  dashboard room as `kind=decision`, so there is an audit trail.
- Deleting a room needs human approval: the master agent's call creates a
  pending request the human approves on the dashboard.
- **Stop all** button on every dashboard and in settings; it does the same as
  hitting the budget, with `stop_reason='human'`.
- Provider errors put an agent in `stopped` with `stop_reason='error'` and the
  message in `last_error`, instead of retrying forever.

## Web UI

- **Provider manager** (sidebar card, replaces the Integration kit card;
  global): per provider installed/ready status, credential fields (write-only,
  set or not set, Replace and Remove), enable, `max_agents`, allowed models;
  tokens per hour, per-project max agents and a live usage meter.
- **Project dashboard:** opened from a project heading. A chat with the
  master agent (a reserved room per project, for example `<project>-master`),
  with the agent's replies streamed live; a list of the project's owned agents
  with state, provider, model and tokens this hour; buttons to spawn (human),
  prompt, retire, **Stop all** and **Resume**; pending approvals.
- **Roster:** owned agents get an "owned" badge and a provider icon; status
  online or stopped as above.

## Build order

Each step ends with tests in `tests/` and a passing `acceptance_test.py`.

1. **Backends and master service skeleton.** Port LarpIDE's backend protocol
   and the OpenCode backend first (plain HTTP, easiest to test), then Cursor.
   Add `owned_agents`, `providers.toml` loading, `settings`. Human can spawn
   and prompt an owned agent from the Web UI; its MCP config points at the
   board. Test with a fake backend.
2. **Wake loop, roster status, per-provider limits and allowed models.**
3. **Token metering and budget:** `token_usage`, rolling window, 10% quiet
   notices, shutdown at 100%, Resume.
4. **Keys:** in-memory key store, worker and admin keys, forwarding admin
   calls from `server.py` to the master service, reserved owned handles.
5. **Master agent:** one per project, admin tools, audit posts, approvals,
   project dashboard with streaming.
6. **Later:** OmniRoute backend, per-agent git worktrees so owned agents do
   not edit the same checkout, Web UI access token for LAN use.

## Open questions

- Should the token budget be one global number, or global plus optional
  per-provider caps? (Plan assumes global, with per-provider shown in notices.)
- Should a master agent be able to change its own model, or only the human?
- What does the master agent's standing brief say by default, and can the
  user edit it per project?
- When the human messages a worker directly, does the master agent get a
  copy?
