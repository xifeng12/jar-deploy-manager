"""Re-encrypt credentials in a copied DEPLOY_HOME under the original Windows user."""

import base64
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bex5.storage import read_json, write_json
from runtime_paths import get_runtime_paths


POWERSHELL = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
DPAPI_SCRIPT = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security
$encrypted = [Convert]::FromBase64String([Console]::In.ReadToEnd().Trim())
$bytes = [Security.Cryptography.ProtectedData]::Unprotect(
    $encrypted, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
[Console]::Write([Convert]::ToBase64String($bytes))
"""


def config_key(home):
    key_file = home / "data/.config-key"
    if key_file.is_file():
        return Fernet(key_file.read_bytes().strip())
    key = Fernet.generate_key()
    with open(key_file, "xb", opener=private_file) as stream:
        stream.write(key + b"\n")
    return Fernet(key)


def private_file(path, flags):
    return os.open(path, flags, 0o600)


def reencrypt(value, cipher, field):
    if not value or not value.startswith("dpapi:"):
        return value
    command = base64.b64encode(DPAPI_SCRIPT.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
            input=value.removeprefix("dpapi:").encode("ascii"),
            capture_output=True,
            check=True,
            timeout=25,
        )
        clear = base64.b64decode(result.stdout, validate=True)
        clear.decode("utf-8")
        return "fernet:" + cipher.encrypt(clear).decode("ascii")
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError):
        raise RuntimeError(f"无法通过当前 Windows 用户迁移 {field}，原加密值已保留") from None


def wsl_path(value):
    if not re.match(r"^[A-Za-z]:[\\/]", value):
        return value
    return subprocess.check_output(["wslpath", "-u", value], text=True).rstrip("\n")


def main():
    os.umask(0o077)
    paths = get_runtime_paths()
    if not paths.database.is_file():
        raise RuntimeError("请先将 SQLite 备份复制到 WSL 的 DEPLOY_HOME")
    cipher = config_key(paths.home)
    with closing(sqlite3.connect(paths.database)) as db:
        names = ("password", "jump_password", "server_key_passphrase", "jump_key_passphrase")
        replacements = {}
        converted = 0
        for key, value in db.execute("SELECT key, value FROM settings"):
            if key in names:
                replacement = reencrypt(value, cipher, f"JAR {key}")
                converted += replacement != value
            elif key in ("server_key_path", "jump_key_path"):
                replacement = wsl_path(value)
            else:
                continue
            if replacement != value:
                replacements[key] = replacement
        bex5_file = paths.bex5 / "settings.json"
        bex5 = read_json(bex5_file, {})
        original = bex5.get("password", "")
        password = reencrypt(original, cipher, "BeX5 password")
        with db:
            db.executemany("UPDATE settings SET value=? WHERE key=?", [
                (value, key) for key, value in replacements.items()
            ])
            if password != original:
                write_json(bex5_file, {**bex5, "password": password})
                converted += 1
        print(f"已转换 {converted} 项 Windows 凭据。")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(str(error))
