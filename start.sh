#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if ! tmux has-session -t '=g1_live_vless' 2>/dev/null; then
    tmux new-session -d -s g1_live_vless -c "$HOME/.config/g1-live" \
        'umask 077; exec ./xray run -config xray.json >proxy.log 2>&1'
fi
if ! tmux has-session -t '=g1_keks_live' 2>/dev/null; then
    tmux new-session -d -s g1_keks_live -c "$PWD" 'exec ./run.sh'
fi
echo 'Логи: tmux attach -t g1_keks_live'
