#!/usr/bin/env bash
# Stop exactly the process groups recorded by scripts/start_all.sh (logs/demo/pids).
# A recorded group is signalled only if its leader is still the same process
# (same /proc start time) or, when the leader is gone, its remaining members run
# from this repository. Nothing else is ever killed.
set -Euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
PID_FILE="$ROOT/logs/demo/pids"
QUIET=0
[[ "${1:-}" == "--quiet" ]] && QUIET=1
say() { ((QUIET)) || echo "$*"; }

if [[ ! -s "$PID_FILE" ]]; then
  say "[INFO]  nothing to stop (no PID file from start_all.sh)"
  exit 0
fi

members() { pgrep -g "$1" 2>/dev/null || true; }

ours() {  # pgid starttime
  local pgid="$1" start="$2" now pid
  now="$(awk '{print $22}' "/proc/$pgid/stat" 2>/dev/null || true)"
  if [[ -n "$now" ]]; then
    [[ "$now" == "$start" ]]
    return
  fi
  # Leader gone: accept the group only if every member belongs to this repository.
  for pid in $(members "$pgid"); do
    tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q -e "$ROOT" -e "chromium" -e "start_web_kiosk" \
      || [[ "$(readlink -f "/proc/$pid/cwd" 2>/dev/null)" == "$ROOT"* ]] || return 1
  done
}

mapfile -t entries < <(tac "$PID_FILE")   # reverse start order: kiosk first, ASR last
targets=()
for entry in "${entries[@]}"; do
  read -r name pgid start <<<"$entry"
  [[ -n "$(members "$pgid")" ]] || { say "[INFO]  $name already stopped"; continue; }
  if ours "$pgid" "$start"; then
    kill -TERM -- "-$pgid" 2>/dev/null || true
    targets+=("$name:$pgid")
    say "[INFO]  SIGTERM -> $name (pgid $pgid)"
  else
    say "[WARN]  pgid $pgid ($name) no longer belongs to start_all.sh; left untouched"
  fi
done

deadline=$((SECONDS + 20))
for target in "${targets[@]}"; do
  name="${target%%:*}"; pgid="${target##*:}"
  while [[ -n "$(members "$pgid")" ]] && ((SECONDS < deadline)); do sleep 0.3; done
  if [[ -n "$(members "$pgid")" ]]; then
    say "[WARN]  $name did not exit after SIGTERM; sending SIGKILL"
    kill -KILL -- "-$pgid" 2>/dev/null || true
    sleep 0.5
  fi
  [[ -z "$(members "$pgid")" ]] && say "[OK]    $name stopped"
done

: > "$PID_FILE"
left=0
for port in 8769 8770 8771 8080 8090; do
  if ss -ltnH "sport = :$port" 2>/dev/null | grep -q .; then
    say "[WARN]  port $port still listening (not started by start_all.sh, or still closing)"
    left=1
  fi
done
((left)) || say "[OK]    all demo ports are free"
exit 0
