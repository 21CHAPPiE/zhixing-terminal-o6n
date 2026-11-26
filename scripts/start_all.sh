#!/usr/bin/env bash
# One-command demo launcher for the O6N board (user-level processes only).
#
#   scripts/start_all.sh [--detach] [--no-kiosk] [--no-business] [--camera N]
#                        [--skip-device-check]
#
# Starts, in order: streaming ASR (8769, sherpa-onnx env), backend main process
# (gesture/Runtime/control WS 8770, audio forwarding WS 8771) together with the
# terminal web server (8080: terminal page + Melo TTS/board playback + /ws/* proxies),
# the business dashboard (8090), and finally the HDMI kiosk.  Every service runs in its
# own process group recorded in logs/demo/pids; stop with Ctrl+C or scripts/stop_all.sh.
# Never installs anything, never uses sudo, never prints secret values.

set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
DEMO_DIR="$ROOT/logs/demo"
PID_FILE="$DEMO_DIR/pids"
CAMERA=3
DETACH=0
KIOSK=1
BUSINESS=1
DEVICE_CHECK=1

while (($#)); do
  case "$1" in
    --detach) DETACH=1 ;;
    --no-kiosk) KIOSK=0 ;;
    --no-business) BUSINESS=0 ;;
    --camera) CAMERA="$2"; shift ;;
    --skip-device-check) DEVICE_CHECK=0 ;;
    -h|--help) sed -n 2,13p "$0"; exit 0 ;;
    *) echo "[ERROR] unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

ok() { echo "[OK]    $*"; }
info() { echo "[INFO]  $*"; }
warn() { echo "[WARN]  $*" >&2; }
die() { echo "[ERROR] $*" >&2; exit 1; }

cd "$ROOT"
# shellcheck disable=SC1091
source "$ROOT/scripts/o6n_env.sh"
PY="$ROOT/.venv/bin/python"
[[ -x "$PY" ]] || die "missing project venv: $ROOT/.venv"
[[ -x "$ROOT/.tools/streaming-asr/venv/bin/python" ]] || die "missing sherpa-onnx env: .tools/streaming-asr/venv"

# ---------- previous run of THIS script ----------
if [[ -s "$PID_FILE" ]]; then
  info "found a previous run's PID file; stopping only the processes it recorded"
  bash "$ROOT/scripts/stop_all.sh" --quiet || true
fi

# ---------- configuration (values are loaded, never printed) ----------
eval "$("$PY" "$ROOT/scripts/demo_helper.py" export-env "$ROOT/config/rock5a-web-terminal.env" "$ROOT/.env")"

BOARD_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)"
[[ -n "$BOARD_IP" ]] || BOARD_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
[[ -n "$BOARD_IP" ]] || BOARD_IP="127.0.0.1"

origins="http://127.0.0.1:8080,http://localhost:8080,http://127.0.0.1:8090,http://localhost:8090"
origins+=",http://$BOARD_IP:8080,http://$BOARD_IP:8090"
export O6N_STREAMING_ASR=1 O6N_LOCAL_SPEECH=1 O6N_TTS_BACKEND=melo O6N_STREAMING_TTS=1 \
  O6N_TTS_DEVICE="${O6N_TTS_DEVICE:-plughw:C48K2Ch,0}" \
  O6N_STREAMING_ASR_WS_URL=ws://127.0.0.1:8769 \
  WEB_HOST=0.0.0.0 WEB_PORT=8080 WEB_TERMINAL_PORT=8080 \
  WEB_TERMINAL_URL=http://127.0.0.1:8080/guxian/ \
  WEB_TERMINAL_HEALTH_URL=http://127.0.0.1:8080/api/health \
  WEB_TERMINAL_PROBE_ORIGIN=http://127.0.0.1:8080 WEB_TERMINAL_ENV_FILE=/dev/null \
  ROCK5A_CONTROL_WS_URL=ws://127.0.0.1:8770 ROCK5A_AUDIO_WS_URL=ws://127.0.0.1:8771 \
  ROCK5A_ALLOWED_ORIGINS="$origins" \
  MEDIAPIPE_CPU_PROFILE="${MEDIAPIPE_CPU_PROFILE:-tuned}" \
  RESPEAKER_INPUT_CHANNEL="${RESPEAKER_INPUT_CHANNEL:-0}" RESPEAKER_TOTAL_CHANNELS=2 \
  CHAT_PROVIDER="${CHAT_PROVIDER:-deepseek}" \
  PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OPENBLAS_NUM_THREADS=1

# ---------- preflight ----------
echo "== preflight"
info "required .env variables (presence only):"
case "${CHAT_PROVIDER,,}" in
  claude|anthropic) required=(CHAT_PROVIDER ANTHROPIC_AUTH_TOKEN) ;;
  *) required=(CHAT_PROVIDER DEEPSEEK_AUTH_TOKEN) ;;
esac
if ! "$PY" "$ROOT/scripts/demo_helper.py" check-env "${required[@]}"; then
  warn "LLM credentials missing: gestures work, but voice Q&A will fail. Fill them in .env yourself."
fi

if ((DEVICE_CHECK)); then
  [[ -e "/dev/video$CAMERA" ]] || die "camera /dev/video$CAMERA not found (USB camera unplugged?)"
  [[ -r "/dev/video$CAMERA" && -w "/dev/video$CAMERA" ]] || die "no access to /dev/video$CAMERA (user not in 'video' group?)"
  ok "camera /dev/video$CAMERA"
  arecord -l 2>/dev/null | grep -q C48K2Ch || die "ReSpeaker capture device (C48K2Ch) not found"
  aplay -l 2>/dev/null | grep -q C48K2Ch || die "ReSpeaker playback device (C48K2Ch) not found"
  ok "ReSpeaker capture + playback"
fi
read -r MIC_DEV SPK_DEV < <("$PY" "$ROOT/scripts/demo_helper.py" audio-devices)
[[ "$MIC_DEV" != "-" ]] || die "ReSpeaker not visible to PortAudio"
audio_args=(--mic-device "$MIC_DEV" --input-channel "$RESPEAKER_INPUT_CHANNEL" --device-total-channels 2)
[[ "$SPK_DEV" != "-" ]] && audio_args+=(--speaker-device "$SPK_DEV")
ok "audio devices: mic=$MIC_DEV legacy-player=${SPK_DEV}; board TTS -> $O6N_TTS_DEVICE"

ports=(8769 8770 8771 8080)
((BUSINESS)) && ports+=(8090)
busy=0
for port in "${ports[@]}"; do
  if ss -ltnH "sport = :$port" 2>/dev/null | grep -q .; then
    owner="$(ss -ltnpH "sport = :$port" 2>/dev/null | sed -n 's/.*users:((\(.*\))).*/\1/p' | head -1)"
    warn "port $port is in use by: ${owner:-unknown (other user)}"
    busy=1
  fi
done
((busy == 0)) || die "ports busy and not owned by a previous start_all run; nothing was killed. Stop them manually."
ok "ports free: ${ports[*]}"

if ((BUSINESS)) && [[ ! -f "$ROOT/apps/guxian_vue/dist/index.html" ]]; then
  warn "business build missing (cd apps/guxian_vue && npm run build); skipping 8090"
  BUSINESS=0
fi
[[ -f "$ROOT/apps/guxian_vue/dist-terminal/index.html" ]] || die "terminal build missing: bash scripts/deploy_o6n.sh (or npm --prefix apps/guxian_vue run build:terminal)"

# ---------- launch ----------
LOG_DIR="$DEMO_DIR/run-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$LOG_DIR"
ln -sfn "$LOG_DIR" "$DEMO_DIR/latest"
: > "$PID_FILE"

start_service() {  # name, command...
  local name="$1"; shift
  setsid "$@" < /dev/null > >("$PY" -u "$ROOT/scripts/demo_helper.py" redact > "$LOG_DIR/$name.log" 2>&1) 2>&1 &
  local pid=$!
  local starttime
  starttime="$(awk '{print $22}' "/proc/$pid/stat" 2>/dev/null || echo 0)"
  echo "$name $pid $starttime" >> "$PID_FILE"
  info "started $name (pgid $pid) -> $LOG_DIR/$name.log"
}

cleanup_done=0
stop_everything() {
  ((cleanup_done)) && return
  cleanup_done=1
  echo
  info "stopping all services started by this script..."
  bash "$ROOT/scripts/stop_all.sh" --quiet || true
}

wait_until() {  # timeout_s, description, test-command...
  local timeout="$1" what="$2"; shift 2
  local deadline=$((SECONDS + timeout))
  until "$@" >/dev/null 2>&1; do
    if ((SECONDS >= deadline)); then warn "$what: not ready after ${timeout}s"; return 1; fi
    sleep 1
  done
  ok "$what"
}
json_ok() {  # url python-expression-on-d
  curl -s -m 3 "$1" | "$PY" -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if ($2) else 1)"
}

if ((DETACH == 0)); then
  trap 'stop_everything; exit 130' INT
  trap 'stop_everything; exit 143' TERM
fi

echo "== launch (logs: $LOG_DIR)"
# 1) streaming ASR first: the backend/page health checks expect it.
start_service asr bash "$ROOT/scripts/streaming_asr.sh" --model standard --max-sessions 4 \
  --ready-file "$LOG_DIR/asr-ready.json"
# 2) backend main process (gesture, Runtime, control WS 8770, audio forwarding WS 8771)
#    + terminal web server 8080 (terminal page, Melo TTS + board playback, /ws proxies).
start_service terminal bash "$ROOT/start.sh" --web --use-mediapipe --no-display \
  --camera "$CAMERA" "${audio_args[@]}"
# 3) business dashboard on 8090 (static dist + same-origin relay to 8080).
((BUSINESS)) && start_service business "$PY" "$ROOT/apps/web_manager/business_server.py"

echo "== health checks"
healthy=1
wait_until 120 "streaming ASR ready (8769)" test -s "$LOG_DIR/asr-ready.json" || healthy=0
wait_until 180 "backend + Runtime ready (/api/health)" json_ok http://127.0.0.1:8080/api/health \
  "d.get('status')=='ready' and d.get('runtime_ready')" || healthy=0
wait_until 60 "ASR reachable through web server" json_ok http://127.0.0.1:8080/api/streaming-asr/health \
  "d.get('ready') is True" || healthy=0
wait_until 120 "TTS + board playback ready" json_ok http://127.0.0.1:8080/api/local-speech/health \
  "d.get('board_playback') and d.get('sentence_cache_ready')" || healthy=0
wait_until 30 "terminal page (8080/guxian/)" curl -sf -m 3 -o /dev/null http://127.0.0.1:8080/guxian/ || healthy=0
if ((BUSINESS)); then
  wait_until 30 "business dashboard (8090/guxian/)" curl -sf -m 3 -o /dev/null http://127.0.0.1:8090/guxian/ || healthy=0
  wait_until 30 "business relay to backend (8090/api/health)" json_ok http://127.0.0.1:8090/api/health \
    "d.get('status')=='ready'" || healthy=0
fi
if ((healthy == 0)); then
  warn "some services failed their health check; see $LOG_DIR"
  ((DETACH)) || { stop_everything; exit 1; }
fi

# 4) HDMI kiosk: only when a screen is connected and the rock desktop session is up.
KIOSK_STATE="skipped (--no-kiosk)"
if ((KIOSK)); then
  connected=0
  for status in /sys/class/drm/card*-*/status; do
    [[ "$(cat "$status" 2>/dev/null)" == "connected" ]] && connected=1
  done
  uid="$(id -u)"
  if ((connected == 0)); then
    KIOSK_STATE="skipped: no HDMI/DP display connected"
  elif ! compgen -G "/run/user/$uid/wayland-*" >/dev/null && [[ -z "${DISPLAY:-}" ]] \
       && ! loginctl list-sessions --no-legend 2>/dev/null | awk -v u="$(id -un)" '$3==u && $4=="seat0"' | grep -q .; then
    KIOSK_STATE="skipped: display connected but no '$(id -un)' desktop session (log in on the screen first)"
  else
    export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$uid}"
    if [[ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]] && ! compgen -G "$XDG_RUNTIME_DIR/wayland-*" >/dev/null; then
      # X11 desktop session of this user: find its display + Xauthority from the session processes.
      for pid in $(pgrep -u "$uid" -f 'gnome-session|gnome-shell|xfce4-session|lxsession|startplasma' || true); do
        envs="$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null || true)"
        DISPLAY="$(sed -n 's/^DISPLAY=//p' <<<"$envs" | head -1)"
        XAUTHORITY="$(sed -n 's/^XAUTHORITY=//p' <<<"$envs" | head -1)"
        [[ -n "$DISPLAY" ]] && { export DISPLAY XAUTHORITY; break; }
      done
    fi
    # Touchscreen: GNOME/Wayland maps a single touch panel to the only output by itself.
    # On an X11 session with xinput, map it explicitly (current session only, no config files).
    TOUCH_NAME="$(awk -F'"' '/^N: Name=/{n=$2} /^H: Handlers=/{if (n ~ /CTP|[Tt]ouch/) {print n; exit}}' /proc/bus/input/devices)"
    if [[ -n "$TOUCH_NAME" ]]; then
      info "touchscreen: $TOUCH_NAME"
      if [[ -n "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]] && command -v xinput >/dev/null && command -v xrandr >/dev/null; then
        out="$(xrandr | awk '/ connected/{print $1; exit}')"
        [[ -n "$out" ]] && xinput map-to-output "$TOUCH_NAME" "$out" 2>/dev/null && info "touch mapped to $out (xinput)"
      fi
    fi
    export KIOSK_PROFILE_DIR="$LOG_DIR/kiosk-profile"
    start_service kiosk bash "$ROOT/scripts/start_web_kiosk.sh"
    sleep 6
    if kill -0 "$(awk '$1=="kiosk"{print $2}' "$PID_FILE")" 2>/dev/null; then
      KIOSK_STATE="running on the HDMI screen (voice owner)"
    else
      KIOSK_STATE="FAILED to start, see $LOG_DIR/kiosk.log"
    fi
  fi
fi

cat <<EOF

================================================================
 $( ((healthy)) && echo "All services ready." || echo "WARNING: some health checks FAILED - see logs below.")
   Laptop (business dashboard): http://$BOARD_IP:8090/guxian/
   Terminal page (view only)  : http://$BOARD_IP:8080/guxian/
   HDMI kiosk                 : $KIOSK_STATE
   Voice owner                : the kiosk page (127.0.0.1). Without a screen, open
                                http://$BOARD_IP:8080/guxian/?voice=owner on the laptop.
   Logs                       : $LOG_DIR
   Stop                       : Ctrl+C here, or scripts/stop_all.sh
================================================================
EOF
"$PY" - "$LOG_DIR/summary.json" "$BOARD_IP" "$KIOSK_STATE" <<'EOF'
import json, sys, time
json.dump({"started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "board_ip": sys.argv[2],
           "kiosk": sys.argv[3]}, open(sys.argv[1], "w"), ensure_ascii=False, indent=2)
EOF

((DETACH)) && exit 0

# Foreground supervision: a core service dying stops everything (the kiosk may be closed freely).
while true; do
  sleep 2
  [[ -s "$PID_FILE" ]] || { info "PID file cleared (stop_all.sh ran); exiting."; exit 0; }
  while read -r name pid _; do
    [[ "$name" == "kiosk" ]] && continue
    if ! kill -0 "$pid" 2>/dev/null; then
      warn "service '$name' exited; see $LOG_DIR/$name.log"
      stop_everything
      exit 1
    fi
  done < "$PID_FILE"
done
