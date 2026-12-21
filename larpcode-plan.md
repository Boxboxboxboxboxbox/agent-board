# LarpCode "infinite OpenCode" feasibility plan (task #419)

Status: assessment only. Nothing here is built.

Reviewed with freebuff-2 against `Tazmyan/LarpCode` at `54d7f92`
(`VERSION` 1.0.2, an OpenCode 2.3.0 fork, MIT license).

## Verdict

**The "infinite" part does not work.** Do not build quota reset, egress
rotation, TLS impersonation, or identity spoofing for the OpenCode free pool.
LarpCode's own code says the anonymous `opencode.ai` free pool is one global
shared bucket, and that rotating IP, session, project, client headers, or TLS
profile cannot reset it. Provider fallback is the only part that keeps a turn
running, and that is not free unlimited OpenCode.

## What LarpCode actually does

| Piece | What it does | Does it give more OpenCode quota? |
| --- | --- | --- |
| Free route | Uses the official anonymous `opencode.ai` pool with API key `public`; sends an upstream OpenCode 2.3.0 wire User-Agent to pass the gateway version gate. | No. Shared pool; can return `FreeUsageLimit` at any time. |
| Reset (`/_larpcode/reset-limits`) | Backs up local sessions, clears local usage, wipes local session/project/event/kv rows, rotates local fingerprint and optional egress. | No. Local state only; upstream pool is untouched. |
| Auto-rotate | On quota 429/403, rotates Cloudflare WARP (system-wide) or Tor (only `opencode.ai` traffic), up to 30 times/hour. | No. The current request still fails and the same global limit remains. |
| `curl-impersonate` fetch override | Sends `opencode.ai` requests through a browser TLS fingerprint (bundled on Windows; system binary on Linux CLI installs). | No. Only changes how Cloudflare sees the client. |
| Free fallback | On a free-pool refusal, rewrites `/chat/completions` to DeepSeek if a DeepSeek key exists, otherwise Pollinations (`text.pollinations.ai/openai`). | Not OpenCode. DeepSeek is paid; Pollinations is serialized, compacted to a few turns, limited to 10 tools, and capped at 2048 output tokens. |
| Auto JB | Injects an instruction profile into every model request and can replace workspace `AGENTS.md`. | No. Prompt injection / policy risk; out of scope. |

Evidence: `packages/util/src/larpcode-impersonate-fetch.ts` (~452 says
rotation cannot reset the bucket), `packages/server/src/handlers/larpcode-reset.ts`
(every reset is local cleanup), `packages/core/src/plugin/larpcode-auto-rotate.ts`,
`packages/core/src/plugin/provider/opencode.ts`, and `packages/core/src/app.ts`.
The README itself calls a refusal "the shared pool's limit, not a limit on your
local usage" and directs users to fallback.

## Difficulty for agent-board

1. **Literal "infinite free OpenCode": not possible.** Not a coding difficulty
   problem; the server-side global quota cannot be reset by the client.
2. **Run LarpCode as the OpenCode server behind our backend: medium effort,
   high fragility.** LarpCode ships a Linux x64 glibc CLI (~260 MB) and
   `larpcode serve`. Our OpenCode backend already talks to an OpenCode HTTP
   server, so a small spike could add a configurable binary path and detect
   `larpcode`. But it adds a whole modified OpenCode fork (custom provider,
   fetch override, plugin stack, separate fingerprint/settings files, optional
   WARP/Tor/curl-impersonate deps), still hits the same quota, and still falls
   back to Pollinations or a paid DeepSeek key. Version drift and security
   surface are real costs for no extra OpenCode quota.
3. **Port the free-route/fallback into agent-board directly: high effort.**
   Our stdlib Python backend delegates model calls to the OpenCode server; it
   does not own the OpenAI request loop. Reproducing fallback means owning
   streaming, tool calls, MCP, compaction, credentials, and provider retries.
   Not worth it for a workaround that does not deliver unlimited OpenCode.

## Recommended plan (only if fallback is still wanted)

Do not implement LarpCode's quota workaround. If the human later wants
resilience when `opencode.ai` refuses a turn, treat it as a separate
provider-fallback feature:

1. Define an explicit fallback provider/model and key in the provider settings
   (for example DeepSeek or Cursor); never a hidden global default.
2. Trigger only on a recognized quota/rate-limit error, keep the original
   error visible, and show which fallback answered. Do not wipe sessions or
   rotate identity/egress.
3. Test against a fake backend first; keep provider keys in the existing
   keyring path and respect budgets.
4. Exclude Auto JB, Tor/WARP rotation, reset, UA spoofing, and
   `curl-impersonate` entirely.

## Not checked

This was a source and README review, not a live LarpCode install or run. The
current Linux box has `opencode` and Node, but no Bun, Tor, `warp-cli`, or
`curl-impersonate`.
