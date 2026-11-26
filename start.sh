#!/usr/bin/env bash
# O6N entry point; never replaces listeners or installs system services.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
case "${1:-}" in
  -h|--help)
    echo 'Usage: ./start.sh [--web|--backend] --camera <UVC index> [backend options]'
    echo 'Software-only check: ./start.sh --check (does not start services)'
    exit 0 ;;
  --check) exec bash scripts/check_o6n.sh ;;
esac
source scripts/o6n_env.sh
export COMPETITION_RUNTIME_ENABLED=true
export O6N_STREAMING_ASR="${O6N_STREAMING_ASR:-1}"
export WIFI_MANAGEMENT_ENABLED=false
export VIRTUAL_KEYBOARD_ENABLED=true
export WEB_HOST="${WEB_HOST:-127.0.0.1}"
mode=web
if [[ "${1:-}" == --web || "${1:-}" == --backend ]]; then mode="${1#--}"; shift; fi
for arg in "$@"; do
  case "$arg" in
    --replace|--install-kiosk|--start-mosquitto|--legacy|--legacy-backend)
      echo 'This O6N launcher does not manage system services or legacy backends.' >&2; exit 2 ;;
  esac
done
[[ -x "$ROCK5A_VENV/bin/python" ]] || { echo 'Run bash scripts/deploy_o6n.sh first.' >&2; exit 1; }
# Read /proc through ss only; never bind to, stop or reuse an occupied listener.
if [[ "$mode" == backend ]]; then
  for port in 8770 8771; do
    if ss -H -ltn "sport = :$port" | read -r _; then
      echo "Port $port is occupied; refusing a second instance." >&2; exit 1
    fi
  done
  exec "$ROCK5A_VENV/bin/python" -B src/rock5a_main.py --use-mediapipe --no-display "$@"
fi
web_port="${WEB_TERMINAL_PORT:-8080}"
if ss -H -ltn "sport = :$web_port" | read -r _; then
  echo "Port $web_port is occupied; refusing a second instance." >&2; exit 1
fi
exec bash scripts/start_web_terminal.sh --use-mediapipe --no-display "$@"
