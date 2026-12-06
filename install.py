#!/usr/bin/env python3
"""Register agent-board in the Freebuff MCP config (~/.agents/mcp.json).

    python install.py                 # register with the python running this script
    python install.py --python <python.exe>
    python install.py --config <path>  # another mcp.json, e.g. a project one

Idempotent: re-running only updates this server's entry and keeps every other
entry, with a timestamped backup next to the config. A running Freebuff session
does not pick up a new MCP server; reload/restart the app to see agent-board.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_CONFIG = Path.home() / ".agents" / "mcp.json"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="mcp.json to edit")
    parser.add_argument("--python", default=sys.executable, help="python.exe to run the server")
    parser.add_argument("--name", default="agent-board", help="server name to register")
    args = parser.parse_args(argv)

    config_path = Path(args.config).expanduser()
    server_py = Path(__file__).resolve().parent / "server.py"
    if not server_py.exists():
        print(f"error: {server_py} is missing", file=sys.stderr)
        return 2

    config: dict = {}
    if config_path.exists():
        text = config_path.read_text(encoding="utf-8")
        if text.strip():
            try:
                config = json.loads(text)
            except json.JSONDecodeError as exc:
                print(f"error: {config_path} is not valid JSON ({exc}); not touching it", file=sys.stderr)
                return 2
    servers = config.setdefault("mcpServers", {})
    entry = {"command": args.python, "args": [str(server_py)]}
    previous = servers.get(args.name)

    if previous == entry:
        print(f"{args.name} is already registered in {config_path}:")
        print(json.dumps(entry, indent=2))
        return 0

    config_path.parent.mkdir(parents=True, exist_ok=True)
    if config_path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = config_path.with_name(f"{config_path.name}.bak-{stamp}")
        shutil.copyfile(config_path, backup)
        print(f"backed up {config_path} -> {backup}")

    servers[args.name] = entry
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    verb = "replaced" if previous else "registered"
    print(f"{verb} {args.name} in {config_path}:")
    print(json.dumps({args.name: entry}, indent=2))
    print("reload/restart Freebuff to see the server; a running session does not pick it up.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
