#!/usr/bin/env bash
# Launch only the two test peers. The voice node has a separate workspace.
set -eo pipefail
cd -- "$(dirname -- "$0")"
if [[ ! -r install/setup.bash ]]; then
    echo 'Сначала соберите g1_voice_dialog_mock поверх g1_voice_dialog_interfaces.' >&2
    exit 1
fi
umask 077
source install/setup.bash
set -u
exec ros2 launch g1_voice_dialog_mock mock.launch.py "$@"
