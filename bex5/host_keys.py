import base64
import hashlib
import os
import tempfile

import paramiko


def host_key_name(config):
    host, port = config['host'], int(config.get('port', 22))
    return host if port == 22 else f'[{host}]:{port}'


class UnknownHostKeyError(paramiko.SSHException):
    def __init__(self, hostname, key):
        self.hostname = hostname
        self.key = key
        self.fingerprint = 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
        super().__init__(f'尚未信任 SSH 主机 {hostname}。请核对页面显示的主机指纹并确认后重试。')

    def public(self):
        return {'hostname': self.hostname, 'algorithm': self.key.get_name(), 'fingerprint': self.fingerprint}


class RequireHostKeyConfirmation(paramiko.MissingHostKeyPolicy):
    def missing_host_key(self, client, hostname, key):
        raise UnknownHostKeyError(hostname, key)


def save_confirmed_key(path, challenge):
    keys = paramiko.HostKeys()
    if path.exists():
        keys.load(str(path))
    existing = keys.lookup(challenge.hostname)
    if existing:
        expected = existing.get(challenge.key.get_name())
        if expected != challenge.key:
            raise ValueError('已记录的 SSH 主机密钥与本次指纹不一致，不能覆盖；请核实服务器身份')
        return
    keys.add(challenge.hostname, challenge.key.get_name(), challenge.key)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.known_hosts-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            for hostname, entries in keys.items():
                for key_type, key in entries.items():
                    stream.write(f'{hostname} {key_type} {key.get_base64()}\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
