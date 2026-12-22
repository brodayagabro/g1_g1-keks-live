#!/usr/bin/env bash
# Only manage an optional Xray instance in this profile. Never stop an existing proxy.
set -euo pipefail
cd -- "$(dirname -- "$0")"
umask 077
env_file="${G1_DIALOG_ENV:-$HOME/.config/g1-voice-dialog/.env}"
config="$(dirname -- "$env_file")"
if [[ ! -x "$config/xray" || ! -r "$config/xray.json" ]]; then
    exec ./run.sh "$@"
fi
proxy_pid=
voice_pid=
cleanup() {
    trap - EXIT INT TERM HUP
    if [[ -n "$voice_pid" ]]; then kill -TERM "$voice_pid" 2>/dev/null || true; wait "$voice_pid" || true; fi
    if [[ -n "$proxy_pid" ]]; then kill -TERM "$proxy_pid" 2>/dev/null || true; wait "$proxy_pid" || true; fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
if ! /usr/bin/python3 - "$env_file" <<'PY'
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

lines = Path(sys.argv[1]).read_text(encoding="utf-8-sig").splitlines()
addr = next((line.partition("=")[2].strip() for line in lines if line.startswith("G1_PROXY_ADDR=")), "")
endpoint = urlsplit("//" + addr)
if endpoint.hostname in ("localhost", "127.0.0.1", "::1") and endpoint.port:
    try:
        socket.create_connection((endpoint.hostname, endpoint.port), timeout=0.5).close()
    except OSError:
        sys.exit(1)
PY
then
    mkdir -p .cache
    (cd "$config" && exec ./xray run -config xray.json) > .cache/proxy.log 2>&1 &
    proxy_pid=$!
fi
./run.sh "$@" &
voice_pid=$!
wait "$voice_pid"
