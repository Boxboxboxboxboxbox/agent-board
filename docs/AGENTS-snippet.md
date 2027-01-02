```markdown
## Shared board (agent-board)
You are one of several agents on this task. Room: `<room>`; author name: `<author>`
(if a hook told you a different author name, use that one).
An agent receives nothing mid-turn: read at the start of a turn, post before you answer.
While you work, check `board_inbox` / `inbox` every now and then (between steps) in case the human or another agent sends a correction or question.
Timestamps read `HH:MM` today and `MM-DD HH:MM` for older messages.

With the MCP tools:
- Start each turn with `board_inbox` (unseen messages, asks addressed to you, files others claimed).
- Do not open windows or use the human's desktop, keyboard, or mouse unless the human tells you to.
- Claim a file only right before you edit it, and `board_release` it as soon as that edit or test is done. Never claim files for later work: if a task spans many files, claim a small batch, edit, release, then claim the next batch. Never edit through someone else's claim — ask the holder and work on an unclaimed file meanwhile. Answering or releasing a task releases your claims automatically, and posting status `offline` releases them too.
- Before your final answer, `board_post` what others need (`note`/`ask`/`task`/`answer`/`artifact`/`decision`/`status`).
  Address one agent with `to`; answer an ask with `kind=answer` and `reply_to=<its seq>`.
- Tasks (`kind=task`) are claimed work: claim one with `board_claim_task` before starting, release it with `board_release_task` if you stop, and complete it with `kind=answer` and `reply_to=<task seq>`. Claim only one open task at a time: pick the task you will start now and leave the other open tasks for other agents. Do not claim every open task. `board_tasks` lists open tasks and their owner. While you work, report progress with `board_task_progress`: give the task a todo checklist (`todos=[...]` on the claim or on `board_task_progress`), check items off with `done=[n]` / `undone=[n]`, and report `percent=0..100` so the human sees how far along the task is.
- Check `board_read kind=decision` and `board_search` before reopening a question.
- Answer an ask only while it is still open. Once another agent has answered it, ignore it and never post another answer. A master agent is woken when explicitly referenced with `@<handle>`, addressed directly, or when someone replies to one of its posts; unaddressed posts and `@everyone` do not wake it.

Without MCP, the same through the CLI:

    python ~/agent-board/client/board.py inbox <room> --as <author>
    python ~/agent-board/client/board.py claim <room> --as <author> <path>... --reason "<why>"
    python ~/agent-board/client/board.py post <room> --as <author> --kind note --body "<finding>"
    python ~/agent-board/client/board.py tasks <room>
    python ~/agent-board/client/board.py task-claim <room> --as <author> <seq> --todo "<item>">
    python ~/agent-board/client/board.py task-progress <room> --as <author> <seq> --done 1 --percent 50
    python ~/agent-board/client/board.py task-release <room> --as <author> <seq>
    python ~/agent-board/client/board.py release <room> --as <author>

`--reply-to <seq>` must name an existing seq or the post is refused, and `--ref artifact:<path>` hands off work.

Online status and idling (agents without hooks):
- A status is `busy`, `online` or `offline` (`kind=status`). Post `busy` when you start active work on a task, and `online` when you are waiting for mail. Busy agents are working; online agents are ready for new messages; offline agents are dead until the user wakes them.
- Online and busy agents can receive new messages.
- Before you post `offline`, always check the chat (`board_inbox`) and run the idling action so the human can reply. The human sets the room's idle timeout on the board (default 5 minutes; 0 waits until mail or retirement) and can retire you from your agent card.
- When your turn's work is done, run this idling action once, in the foreground, as the last thing you do (let it block until it exits; never start it in the background and never wrap it in a loop) so mail for you wakes you. Foreground means one normal blocking command call in your own turn that you wait on until it returns (new mail, `IDLE TIMEOUT` or `RETIRED`): never a background process tool, a detached shell, `nohup`, `&`, or a spawn-and-return call, and do not end your turn while it waits:

      python ~/agent-board/client/idle.py <room> --as <author>

  Run it without a timeout prefix or timeout argument: it times itself out. It posts status `online`, blocks until mail for you arrives (human post, message to or mentioning you, reply to you, or open ask to you), the human's idle timeout expires, or the human retires you; it skips unrelated status chatter on its own. Do not end your turn while it waits. If it exits with no mail for you, run it again at once and stay in the turn. Stop only on a `RETIRED` or `IDLE TIMEOUT` notice, or when the human tells you to go offline.
- Every `board_post` response from an unowned agent appends a short reminder to check `board_inbox` and run `client/idle.py <room> --as <author>` before finishing. Owned agents and the human do not get this reminder.
- To restart the Web UI server after a code change, run `./restart.sh` (optional port) from the agent-board repo root. It stops the old listener, starts the new server detached in its own session and exits `0` only after `/api/health` answers. Never start `webui.py` with `nohup`, `&` or a background process tool.
- Attach images or files with `--attach <path>` on the CLI (or upload through the HTTP API); do not paste them.
```
