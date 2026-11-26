#!/usr/bin/env bash
# Project-local installation only. Does not start any service or access devices.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PYTHONDONTWRITEBYTECODE=1
export UV_CACHE_DIR="$PWD/.cache/uv"
export npm_config_cache="$PWD/.cache/npm"
export npm_config_update_notifier=false
mode="${1:---software-only}"
case "$mode" in
  --software-only|--with-models) ;;
  *) echo 'Usage: bash scripts/deploy_o6n.sh [--software-only|--with-models]' >&2; exit 2 ;;
esac
python3 - <<'PY'
import platform,sys
if platform.machine() != 'aarch64' or sys.version_info[:2] != (3,11):
    raise SystemExit('Requires Linux aarch64 and Python 3.11; see README.')
PY
command -v npm >/dev/null
command -v curl >/dev/null
command -v dpkg-deb >/dev/null
if [[ ! -x .tools/uv-0.9.5/bin/uv ]]; then
  python3 -m pip install --disable-pip-version-check --no-cache-dir \
    --target .tools/uv-0.9.5 --only-binary=:all: --no-deps \
    --index-url https://pypi.org/simple uv==0.9.5
fi
uv_bin="$PWD/.tools/uv-0.9.5/bin/uv"
if [[ ! -x .venv/bin/python ]]; then "$uv_bin" venv --python /usr/bin/python3 .venv; fi
"$uv_bin" pip sync --python .venv/bin/python --only-binary :all: --require-hashes \
  --index-url https://pypi.org/simple requirements-o6n-web.lock
if [[ ! -x .tools/streaming-asr/venv/bin/python ]]; then
  "$uv_bin" venv --python /usr/bin/python3 .tools/streaming-asr/venv
fi
"$uv_bin" pip sync --python .tools/streaming-asr/venv/bin/python --only-binary :all: --require-hashes \
  --index-url https://pypi.org/simple requirements-o6n-streaming.lock
# Unpack the audited Debian runtime library locally; never apt install or sudo.
mkdir -p .tools/runtime-debs .tools/runtime-libs
deb_path=.tools/runtime-debs/libportaudio2_19.6.0-1.2_arm64.deb
deb_sha=8426416dd30cb29ab75d71ea79a9c795869bc5f6e7227c651fc013e777474834
if [[ ! -f "$deb_path" ]]; then
  curl -fL --retry 3 --connect-timeout 20 --max-time 180 \
    https://deb.debian.org/debian/pool/main/p/portaudio19/libportaudio2_19.6.0-1.2_arm64.deb \
    -o "$deb_path"
fi
printf '%s  %s\n' "$deb_sha" "$deb_path" | sha256sum --check --status
dpkg-deb -x "$deb_path" .tools/runtime-libs
npm ci --prefix packages/web-sdk --no-audit --no-fund --registry https://registry.npmjs.org
npm ci --prefix apps/guxian_vue --no-audit --no-fund --registry https://registry.npmjs.org
npm --prefix apps/guxian_vue run typecheck
NODE_OPTIONS=--openssl-legacy-provider npm --prefix apps/guxian_vue run build:terminal
if [[ "$mode" == --with-models ]]; then
  python3 scripts/download_streaming_asr_models.py standard
fi
bash scripts/check_o6n.sh
echo 'Software installation and checks finished. No service was started.'
