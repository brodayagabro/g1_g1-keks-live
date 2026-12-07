#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
export CYCLONEDDS_HOME=/usr/local
export LD_LIBRARY_PATH="/usr/local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PYTHONPATH="$PWD/.deps${PYTHONPATH:+:$PYTHONPATH}"
exec "${G1_ROBOT_PYTHON:-$HOME/g1_voice_robot_py38/.venv/bin/python}" -u assistant.py
