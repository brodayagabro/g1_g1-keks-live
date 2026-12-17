#!/usr/bin/env bash
# Run the installed ROS node in the foreground with this workspace's Python.
set -eo pipefail
cd -- "$(dirname -- "$0")"
if [[ ! -r install/local_setup.bash ]]; then
    echo 'Сначала соберите g1_voice_dialog командой colcon build --base-paths src' >&2
    exit 1
fi
source /opt/ros/humble/setup.bash
source install/local_setup.bash
set -u
umask 077
export CYCLONEDDS_HOME="${CYCLONEDDS_HOME:-/usr/local}"
export LD_LIBRARY_PATH="$CYCLONEDDS_HOME/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PYTHONPATH="$PWD/.deps${PYTHONPATH:+:$PYTHONPATH}"
export OPENBLAS_NUM_THREADS=1
python=/usr/bin/python3
if [[ -x .venv/bin/python ]]; then python="$PWD/.venv/bin/python"; fi
# Use the interpreter that sees both rclpy and the SDK, even when colcon
# installed a console script with a hard-coded system shebang.
exec "${G1_DIALOG_PYTHON:-$python}" -u -m g1_voice_dialog.node "$@"
