#!/usr/bin/env bash
# Source from the repository before Python tests or manual O6N startup.
# No installations, service changes or device access occur here.
O6N_PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
export ROCK5A_VENV="${ROCK5A_VENV:-$O6N_PROJECT_ROOT/.venv}"
export UV_CACHE_DIR="$O6N_PROJECT_ROOT/.cache/uv"
export MPLCONFIGDIR="$O6N_PROJECT_ROOT/.cache/matplotlib"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$O6N_PROJECT_ROOT:$O6N_PROJECT_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export PATH="$ROCK5A_VENV/bin:$O6N_PROJECT_ROOT/.tools/uv-0.9.5/bin:$PATH"
O6N_RUNTIME_LIB_DIR="$O6N_PROJECT_ROOT/.tools/runtime-libs/usr/lib/aarch64-linux-gnu"
if [[ -d "$O6N_RUNTIME_LIB_DIR" ]]; then
  export LD_LIBRARY_PATH="$O6N_RUNTIME_LIB_DIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
