#!/usr/bin/env bash
# Launch exactly one local Chromium kiosk window after the UI HTTP server exists.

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

is_true() {
  case "${1:-}" in
    1|true|TRUE|yes|YES|on|ON) return 0 ;;
    *) return 1 ;;
  esac
}

if ! is_true "${WEB_TERMINAL_ENABLED:-true}"; then
  echo "[INFO] WEB_TERMINAL_ENABLED is disabled; kiosk will not start."
  exit 0
fi

TERMINAL_DIST="${WEB_STATIC_DIR:-$PROJECT_ROOT/apps/guxian_vue/dist-terminal}"
BUILD_INFO="$TERMINAL_DIST/build-info.json"
if [[ ! -f "$TERMINAL_DIST/index.html" || ! -f "$BUILD_INFO" ]]; then
  echo "[ERROR] Rock5A terminal build is missing. Run: cd apps/guxian_vue && npm run build:terminal" >&2
  exit 2
fi
BUILD_TARGET="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("buildTarget", ""))' "$BUILD_INFO")"
if [[ "$BUILD_TARGET" != "rock5a-local-terminal" ]]; then
  echo "[ERROR] Refusing kiosk startup for buildTarget=$BUILD_TARGET" >&2
  exit 2
fi
echo "[INFO] Static directory: $TERMINAL_DIST (buildTarget=$BUILD_TARGET)"

KIOSK_URL="${WEB_TERMINAL_URL:-http://127.0.0.1:8080/guxian/}"
HEALTH_URL="${WEB_TERMINAL_HEALTH_URL:-http://127.0.0.1:8080/api/health}"
WAIT_TIMEOUT="${KIOSK_WAIT_TIMEOUT_SECONDS:-90}"
WAIT_INTERVAL="${KIOSK_WAIT_INTERVAL_SECONDS:-1}"

if ! [[ "$WAIT_TIMEOUT" =~ ^[0-9]+$ ]] || ((WAIT_TIMEOUT < 1)); then
  echo "[ERROR] KIOSK_WAIT_TIMEOUT_SECONDS must be a positive integer." >&2
  exit 2
fi
if ! [[ "$WAIT_INTERVAL" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  echo "[ERROR] KIOSK_WAIT_INTERVAL_SECONDS must be a non-negative number." >&2
  exit 2
fi

http_ready() {
  if command -v curl >/dev/null 2>&1; then
    curl --fail --silent --show-error --max-time 2 "$HEALTH_URL" >/dev/null
  elif command -v wget >/dev/null 2>&1; then
    wget --quiet --timeout=2 --tries=1 --output-document=/dev/null "$HEALTH_URL"
  else
    echo "[ERROR] curl or wget is required to wait for the local UI." >&2
    return 127
  fi
}

echo "[INFO] Waiting for local UI: $HEALTH_URL"
deadline=$((SECONDS + WAIT_TIMEOUT))
until http_ready; do
  if ((SECONDS >= deadline)); then
    echo "[ERROR] Local UI did not become available within ${WAIT_TIMEOUT}s: $HEALTH_URL" >&2
    exit 1
  fi
  sleep "$WAIT_INTERVAL"
done
echo "[OK] Local UI is available."

resolve_browser() {
  local configured="${KIOSK_BROWSER:-auto}"
  local candidate
  if [[ "$configured" != "auto" ]]; then
    if [[ "$configured" == */* ]]; then
      [[ -x "$configured" ]] || return 1
      printf '%s\n' "$configured"
    else
      command -v "$configured"
    fi
    return
  fi
  for candidate in chromium chromium-browser google-chrome-stable google-chrome; do
    if command -v "$candidate" >/dev/null 2>&1; then
      command -v "$candidate"
      return
    fi
  done
  return 1
}

if ! BROWSER_BIN="$(resolve_browser)"; then
  echo "[ERROR] No supported Chromium browser was found." >&2
  echo "[ERROR] Install chromium/chromium-browser/google-chrome-stable or set KIOSK_BROWSER." >&2
  exit 127
fi

detect_display_server() {
  local configured="${KIOSK_DISPLAY_SERVER:-auto}"
  if [[ "$configured" == "x11" || "$configured" == "wayland" ]]; then
    DISPLAY_SERVER="$configured"
    return
  fi
  if [[ "$configured" != "auto" ]]; then
    echo "[ERROR] KIOSK_DISPLAY_SERVER must be auto, x11, or wayland." >&2
    return 2
  fi

  if [[ "${XDG_SESSION_TYPE:-}" == "wayland" || -n "${WAYLAND_DISPLAY:-}" ]]; then
    DISPLAY_SERVER="wayland"
  elif [[ "${XDG_SESSION_TYPE:-}" == "x11" || -n "${DISPLAY:-}" ]]; then
    DISPLAY_SERVER="x11"
  else
    local uid runtime_dir
    uid="$(id -u)"
    runtime_dir="${XDG_RUNTIME_DIR:-/run/user/$uid}"
    if compgen -G "$runtime_dir/wayland-*" >/dev/null; then
      export XDG_RUNTIME_DIR="$runtime_dir"
      export WAYLAND_DISPLAY="$(basename "$(find "$runtime_dir" -maxdepth 1 -type s -name 'wayland-*' -print -quit)")"
      DISPLAY_SERVER="wayland"
    elif [[ -S /tmp/.X11-unix/X0 ]]; then
      export DISPLAY=:0
      DISPLAY_SERVER="x11"
    else
      echo "[ERROR] No active X11 or Wayland display was detected." >&2
      echo "[ERROR] Set DISPLAY or WAYLAND_DISPLAY/XDG_RUNTIME_DIR for the kiosk user." >&2
      return 1
    fi
  fi
}

DISPLAY_SERVER=""
detect_display_server
PROFILE_DIR="${KIOSK_PROFILE_DIR:-${XDG_RUNTIME_DIR:-/tmp}/hydro-web-kiosk-profile}"
mkdir -p "$PROFILE_DIR"

display_args=()
if [[ "$DISPLAY_SERVER" == "wayland" ]]; then
  display_args+=(--ozone-platform=wayland)
else
  display_args+=(--ozone-platform=x11)
fi

echo "[INFO] Browser: $BROWSER_BIN"
echo "[INFO] Display server: $DISPLAY_SERVER"
echo "[INFO] Kiosk URL: $KIOSK_URL"

exec "$BROWSER_BIN" \
  --kiosk \
  --app="$KIOSK_URL" \
  --user-data-dir="$PROFILE_DIR" \
  --no-first-run \
  --no-default-browser-check \
  --noerrdialogs \
  --disable-infobars \
  --disable-session-crashed-bubble \
  --disable-translate \
  --disable-features=TranslateUI \
  --touch-events=enabled \
  --disable-pinch \
  --overscroll-history-navigation=0 \
  "${display_args[@]}"
