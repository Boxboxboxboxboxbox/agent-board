#!/usr/bin/env bash
# Run the agent-board conformance suite.
#
#   ./run_tests.sh
#   ./run_tests.sh -v
#   ./run_tests.sh test_agent_board.BoardTest.test_04_read_paging_walks_room_once
#   ./run_tests.sh --repeat 5
#   AGENT_BOARD_SERVER="node /path/to/server.mjs" ./run_tests.sh -v
#
# --repeat N runs the whole suite N times back to back and prints the pass count
# for each round, so flakiness in the concurrency and wait tests shows up instead
# of hiding. Exits non-zero if any round is not clean.
#
# Exits 0 with a skip message when no server entrypoint exists yet.
set -uo pipefail

cd "$(dirname "$0")" || exit 1

REPEAT=1
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --repeat)
      REPEAT="${2:-}"
      shift 2 || { echo "error: --repeat needs a count" >&2; exit 2; }
      ;;
    --repeat=*)
      REPEAT="${1#*=}"
      shift
      ;;
    *)
      ARGS+=("$1")
      shift
      ;;
  esac
done

case "$REPEAT" in
  ''|*[!0-9]*)
    echo "error: --repeat needs a positive integer, got '$REPEAT'" >&2
    exit 2
    ;;
esac
if [ "$REPEAT" -lt 1 ]; then
  echo "error: --repeat must be at least 1" >&2
  exit 2
fi

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for candidate in python3 python py; do
    if command -v "$candidate" >/dev/null 2>&1; then
      PY="$candidate"
      break
    fi
  done
fi

if [ -z "$PY" ]; then
  echo "error: no python3/python on PATH; set PYTHON=/path/to/python" >&2
  exit 127
fi

run_once() {
  "$PY" -u test_agent_board.py ${ARGS[@]+"${ARGS[@]}"}
}

if [ "$REPEAT" -eq 1 ]; then
  run_once
  exit $?
fi

LOG=$(mktemp) || exit 1
trap 'rm -f "$LOG"' EXIT

clean_rounds=0
failed_rounds=0
round=1
while [ "$round" -le "$REPEAT" ]; do
  started=$(date +%s)
  run_once >"$LOG" 2>&1
  status=$?
  elapsed=$(( $(date +%s) - started ))

  ran=$(sed -n 's/^Ran \([0-9][0-9]*\) tests\?.*/\1/p' "$LOG" | tail -1)
  failures=$(sed -n 's/.*failures=\([0-9][0-9]*\).*/\1/p' "$LOG" | tail -1)
  errors=$(sed -n 's/.*errors=\([0-9][0-9]*\).*/\1/p' "$LOG" | tail -1)
  skipped=$(sed -n 's/.*OK (skipped=\([0-9][0-9]*\)).*/\1/p' "$LOG" | tail -1)
  ran=${ran:-0}
  failures=${failures:-0}
  errors=${errors:-0}

  if [ "$status" -eq 0 ]; then
    passed=$(( ran - ${skipped:-0} ))
    clean_rounds=$(( clean_rounds + 1 ))
    printf 'round %d/%d: %d/%d passed' "$round" "$REPEAT" "$passed" "$ran"
    if [ -n "${skipped:-}" ]; then
      printf ' (%s skipped)' "$skipped"
    fi
    printf ' in %ss\n' "$elapsed"
  else
    failed_rounds=$(( failed_rounds + 1 ))
    passed=$(( ran - failures - errors ))
    if [ "$ran" -eq 0 ]; then
      printf 'round %d/%d: could not run any test (exit %d) in %ss\n' \
        "$round" "$REPEAT" "$status" "$elapsed"
    else
      printf 'round %d/%d: %d/%d passed, %d failure(s), %d error(s) in %ss\n' \
        "$round" "$REPEAT" "$passed" "$ran" "$failures" "$errors" "$elapsed"
    fi
    # The failing test and its assertion message, without the traceback body.
    grep -E '^(FAIL|ERROR): |^[A-Za-z_][A-Za-z0-9_.]*: ' "$LOG" \
      | grep -vE '^(Traceback|File) ' \
      | head -40 \
      | sed 's/^/    /'
    tail -3 "$LOG" | sed 's/^/    /'
  fi
  round=$(( round + 1 ))
done

printf 'summary: %d/%d rounds clean' "$clean_rounds" "$REPEAT"
if [ "$failed_rounds" -gt 0 ]; then
  printf ', %d failed\n' "$failed_rounds"
  exit 1
fi
printf '\n'
exit 0
