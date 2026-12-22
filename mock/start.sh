#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
name=g1_voice_dialog_mock
if [[ ! -r install/setup.bash ]]; then
    echo 'Сначала соберите g1_voice_dialog_mock поверх g1_voice_dialog_interfaces.' >&2
    exit 1
fi
if tmux has-session -t "=$name" 2>/dev/null; then
    echo "Тестовый сеанс уже запущен. Лог открывается командой tmux attach -t $name" >&2
    exit 1
fi

# A tmux server can retain a previous shell's ROS settings.
remove=()
assign=()
for key in ROS_DOMAIN_ID ROS_LOCALHOST_ONLY RMW_IMPLEMENTATION CYCLONEDDS_URI; do
    if [[ -n ${!key:-} ]]; then assign+=("$key=${!key}"); else remove+=(-u "$key"); fi
done
tmux new-session -d -s "$name" -c "$PWD" env "${remove[@]}" "${assign[@]}" bash ./run.sh "$@"
echo "Лог тестовых нод — tmux attach -t $name"
