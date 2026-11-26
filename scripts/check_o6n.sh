#!/usr/bin/env bash
# In-process checks only: no network listener, physical inputs or model inference.
set -Eeuo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/o6n_env.sh"
cd "$O6N_PROJECT_ROOT"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
timeout 30s python scripts/check_o6n.py
python -m pytest -q -o addopts= --import-mode=importlib -p no:cacheprovider \
  tests/assistant_runtime tests/test_gesture_classifier.py \
  tests/test_gesture_heartbeat.py tests/test_gesture_learned_runtime.py \
  tests/test_streaming_asr_contract.py tests/test_terminal_undo_contract.py \
  tests/test_speech_reply_fields.py tests/test_streaming_tts_queue.py \
  tests/test_streaming_tts_api.py tests/test_voice_fusion_taskmanager.py \
  tests/test_stage3_known_bugs.py tests/test_stage4_voice_state_broadcast.py \
  tests/test_target_name_fallback.py tests/test_local_ws_server.py
node --test packages/web-sdk/test/index.test.js
node apps/guxian_vue/tests/test_terminal_interaction.mjs
node apps/guxian_vue/tests/test_streaming_asr.mjs
node apps/guxian_vue/tests/test_cloud_asr_default.mjs
node apps/guxian_vue/tests/test_streaming_tts.mjs
node apps/guxian_vue/tests/test_competition_runtime.mjs
node --test apps/guxian_vue/tests/test_keyboard_input_path.mjs
node --test apps/guxian_vue/tests/test_terminal_confirmation_timeout.mjs
node --test apps/guxian_vue/tests/test_voice_state_sync.mjs
node --test apps/guxian_vue/tests/test_voice_owner.mjs
node apps/guxian_vue/scripts/verify-terminal-dist.js
