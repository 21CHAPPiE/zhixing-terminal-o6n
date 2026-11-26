#!/usr/bin/env bash
# Persistent native online model. Model selection is explicit, CPU only.
set -Eeuo pipefail
O6N_STREAM_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$O6N_STREAM_ROOT"
export PYTHONPATH="$O6N_STREAM_ROOT${PYTHONPATH:+:$PYTHONPATH}"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
if [[ "${1:-}" == "--paraformer" ]]; then
  shift
  exec .tools/streaming-asr/funasr-venv/bin/python -m src.streaming_asr.server --model paraformer "$@"
fi
exec .tools/streaming-asr/venv/bin/python -m src.streaming_asr.server "$@"
