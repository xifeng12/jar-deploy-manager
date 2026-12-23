#!/usr/bin/env bash
set -euo pipefail
umask 077

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$root"
export DEPLOY_ROOT="$root"
export DEPLOY_HOME="${DEPLOY_HOME:-$root}"
export DEPLOY_PORT="${DEPLOY_PORT:-18527}"
export DEPLOY_PYTHON="${DEPLOY_PYTHON:-$root/.venv/bin/python}"
export PATH="$HOME/.cargo/bin:$PATH"

mkdir -p "$DEPLOY_HOME/data"
export DEPLOY_REOPEN_SOCKET="$DEPLOY_HOME/data/.deploy-reopen.sock"
exec 9>>"$DEPLOY_HOME/.deploy.lock"
if ! flock -n 9; then
    echo "部署管理平台已在运行。"
    for arg in "$@"; do
        if [[ "$arg" == --no-browser ]]; then
            exit 0
        fi
    done
    exec "$DEPLOY_PYTHON" - <<'PY'
import fcntl
import os
import socket
import time

# The first launch may still be starting its worker.
deadline = time.monotonic() + 35
with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
    while True:
        try:
            client.sendto(b"open", os.environ["DEPLOY_REOPEN_SOCKET"])
            break
        except (FileNotFoundError, ConnectionRefusedError):
            try:
                fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise SystemExit("未能联系运行中的部署管理平台，请查看原启动窗口。")
                time.sleep(0.1)
            else:
                raise SystemExit("部署管理平台已退出，请重新启动。")
PY
fi

# Only the lock owner may discard a socket left by a previous process.
if [[ -S "$DEPLOY_REOPEN_SOCKET" ]]; then
    unlink "$DEPLOY_REOPEN_SOCKET"
fi

if [[ ! -x "$DEPLOY_PYTHON" || ! -x "$root/target/release/deploy-manager" || ! -f "$root/static/react/app.js" ]]; then
    echo '请先按 README.md 的「在 WSL 构建」步骤安装依赖并构建。' >&2
    exit 1
fi

if [[ -z "${DEPLOY_CONFIG_KEY:-}" ]]; then
    key_file="$DEPLOY_HOME/data/.config-key"
    if [[ ! -f "$key_file" ]]; then
        "$DEPLOY_PYTHON" - "$key_file" <<'PY'
import sys
from cryptography.fernet import Fernet
with open(sys.argv[1], "xb") as stream:
    stream.write(Fernet.generate_key() + b"\n")
PY
    fi
    DEPLOY_CONFIG_KEY="$(<"$key_file")"
    export DEPLOY_CONFIG_KEY
fi

exec "$root/target/release/deploy-manager" "$@"
