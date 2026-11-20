#!/usr/bin/env bash
set -euo pipefail
umask 077

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$root"
export DEPLOY_ROOT="$root"
export DEPLOY_HOME="${DEPLOY_HOME:-$root}"
export DEPLOY_PORT="${DEPLOY_PORT:-5000}"
export DEPLOY_PYTHON="${DEPLOY_PYTHON:-$root/.venv/bin/python}"
export PATH="$HOME/.cargo/bin:$PATH"

mkdir -p "$DEPLOY_HOME/data"
exec 9>"$DEPLOY_HOME/.deploy.lock"
if ! flock -n 9; then
    echo "部署管理平台已在使用此运行目录。" >&2
    exit 1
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
