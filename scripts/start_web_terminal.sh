#!/usr/bin/env bash
# Manual foreground supervisor for backend + production Web UI. Never starts Qt.

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
ENV_FILE="${WEB_TERMINAL_ENV_FILE:-$PROJECT_ROOT/config/rock5a-web-terminal.env}"

if [[ -r "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

select_python() {
  local candidate
  if [[ -n "${ROCK5A_VENV:-}" ]]; then
    candidate="$ROCK5A_VENV/bin/python3"
    [[ -x "$candidate" ]] || return 1
    printf '%s\n' "$candidate"
    return
  fi
  for candidate in "$PROJECT_ROOT/venv/bin/python3" "$PROJECT_ROOT/.venv/bin/python3"; do
    if [[ -x "$candidate" ]]; then
      printf '%s\n' "$candidate"
      return
    fi
  done
  return 1
}

if ! PYTHON_BIN="$(select_python)"; then
  echo "[ERROR] Project Python was not found; set ROCK5A_VENV or create venv/.venv." >&2
  exit 1
fi

export PYTHONPATH="$PROJECT_ROOT:$PROJECT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export WEB_HOST="${WEB_HOST:-127.0.0.1}"
export WEB_PORT="${WEB_TERMINAL_PORT:-${WEB_PORT:-8080}}"

backend_pid=""
ui_pid=""
probe_pid=""
cleaned=0

cleanup() {
  ((cleaned == 0)) || return 0
  cleaned=1
  trap - EXIT INT TERM
  local pid
  for pid in "$ui_pid" "$probe_pid" "$backend_pid"; do
    [[ -n "$pid" ]] || continue
    if kill -0 "$pid" 2>/dev/null; then
      kill -TERM "$pid" 2>/dev/null || true
    fi
  done
  for pid in "$ui_pid" "$probe_pid" "$backend_pid"; do
    [[ -n "$pid" ]] || continue
    for _ in {1..50}; do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.1
    done
    if kill -0 "$pid" 2>/dev/null; then
      echo "[WARN] Owned child did not stop after TERM: $pid" >&2
      kill -KILL "$pid" 2>/dev/null || true
    fi
    wait "$pid" 2>/dev/null || true
  done
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "[INFO] Starting Rock5A backend without Qt..."
"$PROJECT_ROOT/start.sh" --backend --no-display "$@" &
backend_pid=$!

# Wait for authenticated WS handshakes and a Runtime heartbeat, not open ports.
"$PYTHON_BIN" -m apps.web_manager.terminal_health &
probe_pid=$!
set +e
wait -n "$backend_pid" "$probe_pid"
probe_status=$?
set -e
if [[ "$probe_status" -ne 0 ]] || ! kill -0 "$backend_pid" 2>/dev/null; then
  echo "[ERROR] Backend exited or failed readiness; Web UI was not started." >&2
  exit 1
fi
wait "$probe_pid"
probe_pid=""

echo "[INFO] Starting production Web UI on ${WEB_HOST}:${WEB_PORT}..."
(
  cd "$PROJECT_ROOT/apps/web_manager"
  exec "$PYTHON_BIN" "$PROJECT_ROOT/apps/web_manager/server.py"
) &
ui_pid=$!

set +e
wait -n "$backend_pid" "$ui_pid"
status=$?
set -e
echo "[WARN] A supervised Web-terminal process exited (status=$status); stopping its peer." >&2
cleanup
((status != 0)) || status=1
exit "$status"
