#!/usr/bin/env bash
# Run only the PPTX screen. VoiceDialog owns the G1 microphone and speaker.
set -eo pipefail
if [[ $# -lt 1 || ! -f "$1" ]]; then
    echo "Использование: ./present.sh доклад.pptx [--preview] [аргументы ROS]" >&2
    exit 2
fi
deck=$(realpath -- "$1")
shift
cd -- "$(dirname -- "$0")"
source /opt/ros/humble/setup.bash
source install/local_setup.bash
args=()
if [[ ${1:-} == --preview ]]; then
    args+=(-p preview:=true)
    shift
fi
python=/usr/bin/python3
if [[ -x .venv/bin/python ]]; then
    python="$PWD/.venv/bin/python"
    export PATH="$PWD/.venv/bin:$PATH"
fi
exec "${G1_DIALOG_PYTHON:-$python}" -u -m g1_voice_dialog.presentation_node \
    --ros-args -p "deck:=$deck" "${args[@]}" "$@"
