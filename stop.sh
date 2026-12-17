#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
name=g1_voice_dialog
tmux has-session -t "=$name" 2>/dev/null || exit 0
if [[ "$(tmux display-message -p -t "=$name:" '#{pane_current_path}')" != "$(pwd -P)" ]]; then
    echo "Сеанс $name запущен из другого каталога. Сигнал не отправлен." >&2
    exit 1
fi
tmux send-keys -t "=$name:" C-c
for ((attempt=0; attempt<200; attempt++)); do
    tmux has-session -t "=$name" 2>/dev/null || exit 0
    sleep 0.2
done
echo "Остановка не подтверждена. Проверьте tmux attach -t $name" >&2
exit 1
