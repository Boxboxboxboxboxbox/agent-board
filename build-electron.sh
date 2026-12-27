#!/usr/bin/env bash
# Build and open the agent-board Electron desktop app.
#   ./build-electron.sh              install npm deps, then open the Electron app
#   ./build-electron.sh --no-sandbox [other electron args...]
# Node.js (which includes npm) must be on PATH. The Python backend is started
# by Electron through ../run.sh --web, which creates .venv on first run.
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
ELECTRON_DIR="$ROOT/electron"

if ! command -v npm >/dev/null 2>&1; then
    echo "build-electron: npm not found; install Node.js (it includes npm) and run this script again." >&2
    exit 1
fi

if [ ! -f "$ELECTRON_DIR/package.json" ]; then
    echo "build-electron: missing $ELECTRON_DIR/package.json" >&2
    exit 1
fi

cd "$ELECTRON_DIR"

echo "build-electron: installing npm dependencies ..." >&2
npm install --no-audit --no-fund

# Electron runs electron/main.js directly; there is no bundling step.
echo "build-electron: opening the electron app ..." >&2
if [ "$#" -gt 0 ]; then
    exec npm start -- "$@"
fi
exec npm start
