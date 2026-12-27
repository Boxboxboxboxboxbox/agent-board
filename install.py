#!/usr/bin/env python3
"""Register agent-board in an MCP config, and optionally wire Claude Code hooks.

    python install.py                       # register with the python running this script
    python install.py --python <python.exe>
    python install.py --config <path>       # another mcp.json, e.g. a project .mcp.json
    python install.py --claude-hooks        # also add mail-delivery hooks to ~/.claude/settings.json
    python install.py --claude-hooks .claude/settings.json --require-post --skip-mcp
    python install.py --config ~/.cursor/mcp.json --cursor-hooks   # Grok Build: MCP + ~/.cursor/hooks.json
    python install.py --freebuff-hooks                             # Freebuff: MCP + ~/.agents/hooks.json

Idempotent: re-running only updates agent-board's own entries and keeps everything
else, with a timestamped backup next to each edited file. A running client does
not pick up a new MCP server or hooks; reload/restart it.

The hooks are no-ops until a room is configured (AGENT_BOARD_ROOM or a
.agent-board.json with {"room": "..."} in the project), so installing them
user-wide is safe.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = Path.home() / ".agents" / "mcp.json"
DEFAULT_CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"
DEFAULT_CURSOR_HOOKS = Path.home() / ".cursor" / "hooks.json"
DEFAULT_FREEBUFF_HOOKS = Path.home() / ".agents" / "hooks.json"

HOOK_CLIENTS = ("claude", "cursor", "freebuff")
HOOK_LABELS = {"claude": "Claude Code", "cursor": "Grok Build", "freebuff": "Freebuff"}
HOOK_EVENTS = {
    "claude": ("SessionStart", "UserPromptSubmit", "Stop"),
    "cursor": ("sessionStart", "beforeSubmitPrompt", "postToolUse", "stop"),
    "freebuff": ("PreToolUse", "PostToolUse"),
}


def normalise_hook_client(client: str) -> str:
    name = str(client or "").strip().lower()
    if name not in HOOK_CLIENTS:
        raise ValueError(f"unknown hook client: {client!r}")
    return name


def hooks_path_for(client: str) -> Path:
    name = normalise_hook_client(client)
    if name == "claude":
        return Path.home() / ".claude" / "settings.json"
    if name == "cursor":
        return Path.home() / ".cursor" / "hooks.json"
    return Path.home() / ".agents" / "hooks.json"


def _agent_board_hook_events(config: dict) -> list[str]:
    hook_py = str(HERE / "client" / "hook.py")
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        return []
    found = []
    for event, groups in hooks.items():
        bucket = groups if isinstance(groups, list) else [groups] if isinstance(groups, dict) else []
        for group in bucket:
            if not isinstance(group, dict):
                continue
            inner = group.get("hooks")
            candidates = inner if isinstance(inner, list) else [group]
            for hook in candidates:
                if isinstance(hook, dict) and hook_py in str(hook.get("command", "")):
                    found.append(str(event))
                    break
    return sorted(set(found))


def hook_status(client: str, path: Path | None = None) -> dict:
    """Report whether agent-board hooks are present in a client's hook config."""
    name = normalise_hook_client(client)
    target = Path(path).expanduser() if path else hooks_path_for(name)
    expected = list(HOOK_EVENTS[name])
    status = {
        "client": name,
        "label": HOOK_LABELS[name],
        "path": str(target),
        "exists": target.exists(),
        "installed": False,
        "partial": False,
        "events": [],
        "expected": expected,
        "missing": expected,
        "error": "",
        "requires_approval": name == "freebuff",
        "hint": (
            "Approve the agent-board hooks in Freebuff Settings > Hooks after installing."
            if name == "freebuff"
            else f"Restart {HOOK_LABELS[name]} after installing so it loads the hooks."
        ),
    }
    if not target.exists():
        return status
    try:
        text = target.read_text(encoding="utf-8")
        data = json.loads(text) if text.strip() else {}
    except (OSError, json.JSONDecodeError) as exc:
        status["error"] = f"{target} could not be read as JSON: {exc}"
        return status
    if not isinstance(data, dict):
        status["error"] = f"{target} is not a JSON object"
        return status
    events = _agent_board_hook_events(data)
    status["events"] = events
    status["missing"] = [event for event in expected if event not in events]
    status["installed"] = bool(events) and not status["missing"]
    status["partial"] = bool(events) and bool(status["missing"])
    return status


def install_hooks(client: str, path: Path | None = None, python: str | None = None) -> dict:
    """Run one client's hook installer and return its captured output and status."""
    name = normalise_hook_client(client)
    target = Path(path).expanduser() if path else hooks_path_for(name)
    py = python or sys.executable
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        if name == "claude":
            code = install_claude_hooks(target, py, False)
        elif name == "cursor":
            code = install_cursor_hooks(target, py, False)
        else:
            code = install_freebuff_hooks(target, py)
    output = (out.getvalue() + err.getvalue()).strip()
    return {
        "ok": code == 0,
        "code": code,
        "client": name,
        "output": output,
        "status": hook_status(name, target),
    }


def uninstall_hooks(client: str, path: Path | None = None) -> dict:
    """Remove agent-board's hook entries from a client's hook config (idempotent).

    Only entries that call client/hook.py are removed; other tools' hooks and
    other config keys stay. A timestamped backup is written before the file
    changes.
    """
    name = normalise_hook_client(client)
    target = Path(path).expanduser() if path else hooks_path_for(name)
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = _uninstall_hooks_file(target)
    output = (out.getvalue() + err.getvalue()).strip()
    return {
        "ok": code == 0,
        "code": code,
        "client": name,
        "output": output,
        "status": hook_status(name, target),
    }


def _uninstall_hooks_file(path: Path) -> int:
    hook_py = str(HERE / "client" / "hook.py")
    if not path.exists():
        print(f"no hook config at {path}; nothing to remove")
        return 0
    config = load_json(path)
    if config is None:
        return 2
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        print(f"no agent-board hooks in {path}; nothing to remove")
        return 0
    removed = 0
    for event in list(hooks.keys()):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept = []
        for group in groups:
            if not isinstance(group, dict):
                kept.append(group)
                continue
            inner = group.get("hooks")
            if isinstance(inner, list):
                rest = [
                    hook
                    for hook in inner
                    if not (
                        isinstance(hook, dict)
                        and hook_py in str(hook.get("command", ""))
                    )
                ]
                if len(rest) != len(inner):
                    removed += len(inner) - len(rest)
                    if rest:
                        trimmed = dict(group)
                        trimmed["hooks"] = rest
                        kept.append(trimmed)
                    continue
                kept.append(group)
            elif hook_py in str(group.get("command", "")):
                removed += 1
            else:
                kept.append(group)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not removed:
        print(f"no agent-board hooks in {path}; nothing to remove")
        return 0
    save_json(path, config)
    print(f"removed {removed} agent-board hook entr{'y' if removed == 1 else 'ies'} from {path}")
    return 0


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


def install_freebuff_hooks(hooks_path: Path, python: str) -> int:
    """Add agent-board's Freebuff hooks to ~/.agents/hooks.json (idempotent).

    Freebuff runs only PreToolUse and PostToolUse from the Claude-style hooks
    file. Each hook must be approved by the human in Settings > Hooks before it
    runs, so this only writes the file and prints that reminder.
    """
    hook_py = HERE / "client" / "hook.py"
    config = load_json(hooks_path)
    if config is None:
        return 2
    hooks = config.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        print(f"error: {hooks_path} has a hooks value that is not an object; not touching it", file=sys.stderr)
        return 2
    base = f'"{python}" "{hook_py}"'
    wanted = {
        "PreToolUse": {
            "matcher": "*",
            "hooks": [
                {
                    "type": "command",
                    "command": f"{base} tool --client freebuff --guard",
                    "timeout": 15,
                }
            ],
        },
        "PostToolUse": {
            "matcher": "*",
            "hooks": [
                {
                    "type": "command",
                    "command": f"{base} tool --client freebuff --touch",
                    "timeout": 10,
                }
            ],
        },
    }
    for event, entry in wanted.items():
        existing = hooks.get(event)
        kept = []
        if isinstance(existing, list):
            for group in existing:
                if not isinstance(group, dict):
                    kept.append(group)
                    continue
                inner = group.get("hooks")
                if not isinstance(inner, list):
                    kept.append(group)
                    continue
                rest = [
                    hook
                    for hook in inner
                    if not (
                        isinstance(hook, dict)
                        and str(hook_py) in str(hook.get("command", ""))
                    )
                ]
                if len(rest) == len(inner):
                    kept.append(group)
                elif rest:
                    # Keep the group's other hooks, drop only our old entry.
                    trimmed = dict(group)
                    trimmed["hooks"] = rest
                    kept.append(trimmed)
        hooks[event] = kept + [entry]
    save_json(hooks_path, config)
    print(f"wired agent-board Freebuff hooks into {hooks_path}:")
    for event, entry in wanted.items():
        hook = entry["hooks"][0]
        print(f"  {event} ({entry['matcher']}): {hook['command']} (timeout {hook['timeout']})")
    print("turn the hooks on in Freebuff Settings > Hooks (or the 'Turn on this hook?' dialog);")
    print("Freebuff does not run a hook until you approve it, and approval cannot be scripted.")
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
                        metavar="HOOKS_JSON", help="Grok Build hooks.json to add hooks to "
                        f"(default {DEFAULT_CURSOR_HOOKS}; .cursor/hooks.json for one project)")
    parser.add_argument("--freebuff-hooks", nargs="?", const=str(DEFAULT_FREEBUFF_HOOKS), default=None,
                        metavar="HOOKS_JSON", help="Freebuff hooks.json to add hooks to "
                        f"(default {DEFAULT_FREEBUFF_HOOKS}; PreToolUse auto-claim + claim guard, PostToolUse lease refresh + todo sync)")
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
    if args.freebuff_hooks:
        code = install_freebuff_hooks(Path(args.freebuff_hooks).expanduser(), args.python)
        if code:
            return code
    print("reload/restart the client; a running session does not pick up new servers or hooks.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
