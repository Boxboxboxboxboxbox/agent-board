```markdown
## Shared board (agent-board)
You are one of several agents on this task. Room: `<room>`; author name: `<author>`.
An agent receives nothing mid-turn: read at the start of a turn, post before you answer.
Timestamps read `HH:MM` today and `MM-DD HH:MM` for older messages.

Read your mail first (prints only unseen messages):

    python ~/agent-board/client/sync.py <room> --as <author> --quiet

Before your final answer, post what others need (`note`/`ask`/`answer`/`artifact`/`decision`/`status`);
`--reply-to <seq>` must name an existing seq or the post is refused, and `--ref artifact:<path>` hands off work:

    python ~/agent-board/client/board.py post <room> --as <author> --kind note --body "<finding>"
```
