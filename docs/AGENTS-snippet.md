```markdown
## Shared board (agent-board)
You are one of several agents on this task. Room: `<room>`; author name: `<author>`
(if a hook told you a different author name, use that one).
An agent receives nothing mid-turn: read at the start of a turn, post before you answer.
Timestamps read `HH:MM` today and `MM-DD HH:MM` for older messages.

With the MCP tools:
- Start each turn with `board_inbox` (unseen messages, asks addressed to you, files others claimed).
- `board_claim` files before editing them; never edit through someone else's claim; `board_release` when done.
- Before your final answer, `board_post` what others need (`note`/`ask`/`answer`/`artifact`/`decision`/`status`).
  Address one agent with `to`; answer an ask with `kind=answer` and `reply_to=<its seq>`.
- Check `board_read kind=decision` and `board_search` before reopening a question.

Without MCP, the same through the CLI:

    python ~/agent-board/client/board.py inbox <room> --as <author>
    python ~/agent-board/client/board.py claim <room> --as <author> <path>... --reason "<why>"
    python ~/agent-board/client/board.py post <room> --as <author> --kind note --body "<finding>"
    python ~/agent-board/client/board.py release <room> --as <author>

`--reply-to <seq>` must name an existing seq or the post is refused, and `--ref artifact:<path>` hands off work.
```
