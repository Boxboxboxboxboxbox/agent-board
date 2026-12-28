#!/usr/bin/env bash
# Restart the agent-board Web UI server so edits to server.py, webui.py or the
# generated prompts go live. Safe to run from an agent tool call: the new
# server runs in its own session, detached from this shell, and the script
# exits 0 only after /api/health answers.
#
#   ./restart.sh                 restart on the default port (8047)
#   ./restart.sh 9000            restart on another port
#   ./restart.sh --status        show health and whether server.py/webui.py changed since start
#   AGENT_BOARD_PORT=9000 ./restart.sh
#
# The old listener on the port is stopped (TERM, then KILL after 10s), the new
# process logs to ~/.agent-board/webui.log and its pid goes to
# ~/.agent-board/webui-<port>.pid. Never run webui.py with nohup/& from a tool
# call yourself; use this script.
#
# A master agent's board_schedule_restart runs this script after its turn ends.
# AGENT_BOARD_PYTHON overrides the interpreter used for the new server.
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$ROOT"
PYTHON="${AGENT_BOARD_PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PYTHON" ] || PYTHON="python3"
HOST="${AGENT_BOARD_HOST:-0.0.0.0}"
MODE="restart"
if [ "${1:-}" = "--status" ]; then
    MODE="status"
    shift
fi
PORT="${1:-${AGENT_BOARD_PORT:-8047}}"
STATE_DIR="${AGENT_BOARD_HOME:-$HOME/.agent-board}"
LOG="$STATE_DIR/webui.log"
PIDFILE="$STATE_DIR/webui-$PORT.pid"
URL="http://$HOST:$PORT"
DISPLAY_URL="$URL"
HEALTH_URL="$URL/api/health"
case "$HOST" in
    0.0.0.0|"::")
        HEALTH_URL="http://127.0.0.1:$PORT/api/health"
        DISPLAY_URL="http://127.0.0.1:$PORT (all interfaces)"
        ;;
esac
if [ "$MODE" = "status" ]; then
    payload="$(curl -fsS -m 2 "$HEALTH_URL" 2>/dev/null || true)"
    if [ -z "$payload" ]; then
        echo "status: $DISPLAY_URL is not reachable" >&2
        exit 1
    fi
    if ! printf '%s' "$payload" | grep -q '"name": *"agent-board"'; then
        echo "status: $HEALTH_URL did not answer as agent-board" >&2
        exit 1
    fi
    printf '%s' "$payload" | "$PYTHON" -c '
import json, sys
data = json.load(sys.stdin)
files = data.get("stale_files") or []
if data.get("restart_needed"):
    print("status: running at %s, RESTART NEEDED (%s changed since start); run ./restart.sh" % (data.get("url", "?"), ", ".join(files) or "server files"))
else:
    print("status: running at %s, up to date" % data.get("url", "?"))
'
    exit 0
fi

mkdir -p "$STATE_DIR"

listener_pids() {
    if command -v ss >/dev/null 2>&1; then
        ss -ltnpH "sport = :$PORT" 2>/dev/null | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u
    elif command -v lsof >/dev/null 2>&1; then
        lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null | sort -u
    fi
}

pids="$(listener_pids || true)"
if [ -z "$pids" ] && [ -f "$PIDFILE" ]; then
    old="$(cat "$PIDFILE" 2>/dev/null || true)"
    if [ -n "$old" ] && kill -0 "$old" 2>/dev/null; then
        pids="$old"
    fi
fi

if [ -n "$pids" ]; then
    echo "restart: stopping server on port $PORT (pid $(echo $pids | tr '\n' ' '))"
    kill -TERM $pids 2>/dev/null || true
    for _ in $(seq 1 40); do
        alive=""
        for pid in $pids; do
            if kill -0 "$pid" 2>/dev/null; then alive="$alive $pid"; fi
        done
        [ -z "$alive" ] && break
        sleep 0.25
    done
    for pid in $pids; do
        if kill -0 "$pid" 2>/dev/null; then
            echo "restart: forcing pid $pid to stop"
            kill -KILL "$pid" 2>/dev/null || true
        fi
    done
    sleep 0.5
fi

echo "=== restart $(date -Is) ===" >> "$LOG"
# setsid gives the server its own session so it survives the caller's shell
# (and any process-group cleanup when an agent tool call ends).
setsid "$PYTHON" "$ROOT/webui.py" --host "$HOST" --port "$PORT" >> "$LOG" 2>&1 < /dev/null &
new_pid=$!
disown "$new_pid" 2>/dev/null || true
echo "$new_pid" > "$PIDFILE"

healthy=""
for _ in $(seq 1 60); do
    if ! kill -0 "$new_pid" 2>/dev/null; then
        echo "restart: new server pid $new_pid exited before it was healthy" >&2
        tail -n 20 "$LOG" >&2
        exit 1
    fi
    if curl -fsS -m 1 "$HEALTH_URL" 2>/dev/null | grep -q '"name": *"agent-board"'; then
        healthy=1
        break
    fi
    sleep 0.25
done

if [ -z "$healthy" ]; then
    echo "restart: $HEALTH_URL did not become healthy within 15s (pid $new_pid)" >&2
    tail -n 20 "$LOG" >&2
    exit 1
fi

sleep 1
if ! kill -0 "$new_pid" 2>/dev/null || ! curl -fsS -m 2 "$HEALTH_URL" >/dev/null 2>&1; then
    echo "restart: server on $DISPLAY_URL stopped right after start" >&2
    tail -n 20 "$LOG" >&2
    exit 1
fi

echo "restart: agent-board is healthy at $DISPLAY_URL (pid $new_pid, log $LOG)"
