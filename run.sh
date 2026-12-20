#!/usr/bin/env bash
# agent-board launcher: creates .venv on first run, then starts the local web UI.
#   ./run.sh              start the Web UI (http://127.0.0.1:8787)
#   ./run.sh --serve      start the stdio MCP server (Web UI also starts in background)
#   ./run.sh --self-test  show board status
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$ROOT"
VENV="$ROOT/.venv"
PYTHON="$VENV/bin/python"

# Launched bare from a desktop icon: open a real terminal first.
# Skip this when stdin is a pipe so MCP clients can talk to the server.
if [[ $# -eq 0 && ! -t 0 && ! -t 1 && ! -p /dev/stdin && -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]] && command -v gnome-terminal >/dev/null 2>&1; then
    exec gnome-terminal --working-directory="$ROOT" -- bash "$ROOT/run.sh" "$@"
fi

if [[ ! -x "$PYTHON" ]]; then
    echo "agent-board: building .venv ..." >&2
    python3 -m venv "$VENV"
    "$PYTHON" -m compileall -q "$ROOT/server.py" "$ROOT/webui.py" "$ROOT/client"
fi

# Bare interactive run: show the Web UI.
if [[ $# -eq 0 && -t 0 && -t 1 ]]; then
    exec "$PYTHON" "$ROOT/webui.py"
fi

# Flags and piped calls go to server.py (--serve, --self-test, MCP stdio).
exec "$PYTHON" "$ROOT/server.py" "$@"
