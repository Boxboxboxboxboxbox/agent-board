#!/usr/bin/env bash
# agent-board launcher: creates .venv on first run, then starts the MCP server.
# Flags are passed through to server.py, e.g. ./run.sh --self-test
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
    "$PYTHON" -m compileall -q "$ROOT/server.py" "$ROOT/client"
fi

# Bare interactive run: show board status and usage instead of waiting silently on stdin.
if [[ $# -eq 0 && -t 0 && -t 1 ]]; then
    "$PYTHON" "$ROOT/server.py" --self-test
    printf '\nagent-board MCP server uses stdin/stdout. Start it with: ./run.sh --serve\n'
    printf 'Register it: .venv/bin/python install.py\n'
    printf 'CLI:         .venv/bin/python client/board.py --help\n'
    exit 0
fi

exec "$PYTHON" "$ROOT/server.py" "$@"
