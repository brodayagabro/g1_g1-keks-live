#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
name=g1_voice_dialog
if tmux has-session -t "=$name" 2>/dev/null; then
    echo "Уже запущено. Лог открывается командой tmux attach -t $name" >&2
    exit 1
fi
if tmux list-sessions -F '#{session_name}' 2>/dev/null | grep -Eq '^g1_keks(_|$)'; then
    echo 'Другая демоверсия использует звук G1. Она осталась запущенной.' >&2
    exit 1
fi
if [[ ! -r install/local_setup.bash || ! -r "${G1_DIALOG_ENV:-$HOME/.config/g1-voice-dialog/.env}" ]]; then
    echo 'Проверьте сборку и отдельный файл настроек VoiceDialog.' >&2
    exit 1
fi
# Forward the operator's current ROS environment, never API credentials.
remove=()
assign=()
for key in G1_DIALOG_ENV G1_DIALOG_PYTHON G1_MIC G1_VOSK_MODEL ROS_DOMAIN_ID ROS_LOCALHOST_ONLY \
           RMW_IMPLEMENTATION CYCLONEDDS_HOME CYCLONEDDS_URI; do
    if [[ -n ${!key:-} ]]; then assign+=("$key=${!key}"); else remove+=(-u "$key"); fi
done
tmux new-session -d -s "$name" -c "$PWD" env "${remove[@]}" "${assign[@]}" bash ./session.sh "$@"
echo "Лог запуска — tmux attach -t $name"
