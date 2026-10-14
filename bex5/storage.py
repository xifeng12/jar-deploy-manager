import json
import os
import tempfile
import threading

from crypto_utils import SecretEncryptionError, decrypt, encrypt


def read_json(path, default):
    if not path.exists():
        return default
    with path.open(encoding="utf-8-sig") as stream:
        return json.load(stream)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


class ConfigStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()

    def load(self):
        with self.lock:
            data = read_json(self.path, {})
            if not isinstance(data, dict):
                raise ValueError("BeX5 配置格式错误")
            return data

    def public(self):
        data = self.load()
        return {
            "host": data.get("host", ""),
            "port": data.get("port", 22),
            "user": data.get("user", "root"),
            "password": "********" if data.get("password") else "",
            "configured": bool(data.get("host") and data.get("user")),
        }

    @staticmethod
    def validate(data):
        if not isinstance(data, dict):
            raise ValueError("配置必须是 JSON 对象")
        host = data.get("host", "")
        user = data.get("user", "root")
        if not isinstance(host, str) or not isinstance(user, str):
            raise ValueError("服务器地址和 SSH 用户名必须是文本")
        host, user = host.strip(), user.strip()
        if not host or any(char.isspace() or char == "\x00" for char in host):
            raise ValueError("请输入有效的 BeX5 服务器地址")
        if not user or any(char.isspace() or char == "\x00" for char in user):
            raise ValueError("请输入有效的 SSH 用户名")
        try:
            port = int(data.get("port", 22))
        except (TypeError, ValueError):
            raise ValueError("SSH 端口必须是 1–65535 的整数") from None
        if isinstance(data.get("port"), (bool, float)) or not 1 <= port <= 65535:
            raise ValueError("SSH 端口必须是 1–65535 的整数")
        return {"host": host, "port": port, "user": user}

    def save(self, data):
        with self.lock:
            current = self.load()
            validated = self.validate(data)
            password = data.get("password", "")
            if not isinstance(password, str):
                raise ValueError("密码格式错误")
            validated["password"] = (
                current.get("password", "")
                if password in ("", "********") else encrypt(password)
            )
            write_json(self.path, validated)
            return self.public()

    def import_legacy(self, data, overwrite=False):
        with self.lock:
            if self.load() and not overwrite:
                raise FileExistsError("已有 BeX5 配置，请确认覆盖后重新导入")
            validated = self.validate(data)
            password = data.get("password", "")
            if not isinstance(password, str) or password == "********":
                raise ValueError("请选择原始 settings.json，不能导入已遮罩的密码")
            try:
                validated["password"] = encrypt(decrypt(password)) if password else ""
            except SecretEncryptionError:
                raise SecretEncryptionError("旧密码无法解密，请使用原 Windows 用户导入，或手动重新配置密码") from None
            write_json(self.path, validated)
            return self.public()
