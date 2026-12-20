#!/usr/bin/env python3
"""Register agent-board in an MCP config, and optionally wire Claude Code hooks.

    python install.py                       # register with the python running this script
    python install.py --python <python.exe>
    python install.py --config <path>       # another mcp.json, e.g. a project .mcp.json
    python install.py --claude-hooks        # also add mail-delivery hooks to ~/.claude/settings.json
    python install.py --claude-hooks .claude/settings.json --require-post --skip-mcp
    python install.py --config ~/.cursor/mcp.json --cursor-hooks   # Cursor: MCP + ~/.cursor/hooks.json

Idempotent: re-running only updates agent-board's own entries and keeps everything
else, with a timestamped backup next to each edited file. A running client does
not pick up a new MCP server or hooks; reload/restart it.

The hooks are no-ops until a room is configured (AGENT_BOARD_ROOM or a
.agent-board.json with {"room": "..."} in the project), so installing them
user-wide is safe.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = Path.home() / ".agents" / "mcp.json"
DEFAULT_CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"
DEFAULT_CURSOR_HOOKS = Path.home() / ".cursor" / "hooks.json"


def load_json(path: Path) -> dict | None:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        print(f"error: {path} is not valid JSON ({exc}); not touching it", file=sys.stderr)
        return None
    if not isinstance(data, dict):
        print(f"error: {path} is not a JSON object; not touching it", file=sys.stderr)
        return None
    return data


def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        shutil.copyfile(path, backup)
        print(f"backed up {path} -> {backup}")
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def register_mcp(config_path: Path, python: str, name: str) -> int:
    server_py = HERE / "server.py"
    if not server_py.exists():
        print(f"error: {server_py} is missing", file=sys.stderr)
        return 2
    config = load_json(config_path)
    if config is None:
        return 2
    servers = config.setdefault("mcpServers", {})
    entry = {"command": python, "args": [str(server_py)]}
    previous = servers.get(name)
    if previous == entry:
        print(f"{name} is already registered in {config_path}:")
        print(json.dumps(entry, indent=2))
        return 0
    servers[name] = entry
    save_json(config_path, config)
    verb = "replaced" if previous else "registered"
    print(f"{verb} {name} in {config_path}:")
    print(json.dumps({name: entry}, indent=2))
    return 0


def install_claude_hooks(settings_path: Path, python: str, require_post: bool) -> int:
    hook_py = HERE / "client" / "hook.py"
    settings = load_json(settings_path)
    if settings is None:
        return 2
    base = f'"{python}" "{hook_py}"'
    wanted = {
        "SessionStart": f"{base} session-start",
        "UserPromptSubmit": f"{base} prompt",
        "Stop": f"{base} stop" + (" --require-post" if require_post else ""),
    }
    hooks = settings.setdefault("hooks", {})
    for event, command in wanted.items():
        groups = [
            group
            for group in hooks.get(event) or []
            if not any(str(hook_py) in str(h.get("command", "")) for h in group.get("hooks") or [])
        ]
        groups.append({"hooks": [{"type": "command", "command": command, "timeout": 15}]})
        hooks[event] = groups
    save_json(settings_path, settings)
    print(f"wired agent-board hooks into {settings_path}:")
    for event, command in wanted.items():
        print(f"  {event}: {command}")
    print('set a room per project with .agent-board.json {"room": "..."} or AGENT_BOARD_ROOM')
    return 0


def install_cursor_hooks(hooks_path: Path, python: str, require_post: bool) -> int:
    hook_py = HERE / "client" / "hook.py"
    config = load_json(hooks_path)
    if config is None:
        return 2
    base = f'"{python}" "{hook_py}"'
    post = " --require-post" if require_post else ""
    wanted = {
        "sessionStart": {"command": f"{base} session-start --client cursor", "timeout": 15},
        "beforeSubmitPrompt": {"command": f"{base} prompt --client cursor", "timeout": 15},
        "postToolUse": {"command": f"{base} tool --client cursor", "timeout": 10},
        "stop": {"command": f"{base} stop --client cursor{post}", "timeout": 15, "loop_limit": 3},
    }
    config.setdefault("version", 1)
    hooks = config.setdefault("hooks", {})
    for event, entry in wanted.items():
        kept = [h for h in hooks.get(event) or [] if str(hook_py) not in str(h.get("command", ""))]
        hooks[event] = kept + [entry]
    save_json(hooks_path, config)
    print(f"wired agent-board hooks into {hooks_path}:")
    for event, entry in wanted.items():
        print(f"  {event}: {entry['command']}")
    print('set a room per project with .agent-board.json {"room": "..."} or AGENT_BOARD_ROOM')
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="mcp.json to edit")
    parser.add_argument("--python", default=sys.executable, help="python to run the server and hooks")
    parser.add_argument("--name", default="agent-board", help="server name to register")
    parser.add_argument("--skip-mcp", action="store_true", help="do not touch the MCP config")
    parser.add_argument("--claude-hooks", nargs="?", const=str(DEFAULT_CLAUDE_SETTINGS), default=None,
                        metavar="SETTINGS", help="Claude Code settings.json to add hooks to "
                        f"(default {DEFAULT_CLAUDE_SETTINGS})")
    parser.add_argument("--cursor-hooks", nargs="?", const=str(DEFAULT_CURSOR_HOOKS), default=None,
                        metavar="HOOKS_JSON", help="Cursor hooks.json to add hooks to "
                        f"(default {DEFAULT_CURSOR_HOOKS}; .cursor/hooks.json for one project)")
    parser.add_argument("--require-post", action="store_true",
                        help="stop hook continues once when an agent posted nothing in a shared room")
    args = parser.parse_args(argv)

    if not args.skip_mcp:
        code = register_mcp(Path(args.config).expanduser(), args.python, args.name)
        if code:
            return code
    if args.claude_hooks:
        code = install_claude_hooks(Path(args.claude_hooks).expanduser(), args.python, args.require_post)
        if code:
            return code
    if args.cursor_hooks:
        code = install_cursor_hooks(Path(args.cursor_hooks).expanduser(), args.python, args.require_post)
        if code:
            return code
    print("reload/restart the client; a running session does not pick up new servers or hooks.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
