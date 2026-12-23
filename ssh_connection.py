import functools
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock, Thread

import paramiko
from paramiko import SSHException

from runtime_paths import get_runtime_paths


_host_keys_lock = Lock()
TRANSPORT_WINDOW_SIZE = 16 * 1024 * 1024
TRANSPORT_MAX_PACKET_SIZE = 65536


def _tune_transport(client) -> None:
    transport = client.get_transport() if hasattr(client, "get_transport") else None
    if transport is None:
        return
    if hasattr(transport, "default_window_size"):
        transport.default_window_size = TRANSPORT_WINDOW_SIZE
    if hasattr(transport, "default_max_packet_size"):
        transport.default_max_packet_size = TRANSPORT_MAX_PACKET_SIZE


@functools.lru_cache(maxsize=1)
def native_ssh_upload_available() -> bool:
    if os.name != "posix":
        return False
    ssh_bin = shutil.which("ssh")
    if not ssh_bin:
        return False
    try:
        proc = subprocess.run(
            [ssh_bin, "-V"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    version_text = f"{proc.stdout}\n{proc.stderr}"
    match = re.search(r"OpenSSH_(\d+)\.(\d+)", version_text)
    if not match:
        return False
    return (int(match.group(1)), int(match.group(2))) >= (8, 4)


def _create_askpass(tmpdir: Path, name: str, secret: str, cleanups: ExitStack) -> Path:
    sock_path = tmpdir / f"{name}.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    os.chmod(sock_path, 0o600)
    server.listen(4)
    server.settimeout(0.2)
    stop_event = Event()
    payload = f"{secret}\n".encode("utf-8")

    def serve() -> None:
        while not stop_event.is_set():
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.sendall(payload)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    thread = Thread(target=serve, daemon=True)
    thread.start()
    cleanups.callback(server.close)
    cleanups.callback(stop_event.set)

    helper_path = tmpdir / f"{name}.py"
    helper_path.write_text(
        f"#!{sys.executable}\n"
        "import socket, sys\n"
        "sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        f"sock.connect({str(sock_path)!r})\n"
        "chunks = []\n"
        "while data := sock.recv(4096):\n"
        "    chunks.append(data)\n"
        "sock.close()\n"
        "sys.stdout.buffer.write(b''.join(chunks))\n",
        encoding="utf-8",
    )
    os.chmod(helper_path, 0o700)
    return helper_path


def _ssh_auth_args(auth: "AuthConfig", tmpdir: Path, label: str, cleanups: ExitStack) -> tuple[list[str], Path | None]:
    if auth.use_private_key:
        key_path = Path(auth.key_path).expanduser()
        if not key_path.is_file():
            raise ConnectionConfigurationError("private key path does not exist")
        args = [
            "-i",
            str(key_path),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "PreferredAuthentications=publickey",
        ]
        helper = _create_askpass(tmpdir, label, auth.key_passphrase, cleanups) if auth.key_passphrase else None
        return args, helper
    if not auth.password:
        raise ConnectionConfigurationError("password is required when private key authentication is disabled")
    args = [
        "-o",
        "PubkeyAuthentication=no",
        "-o",
        "PreferredAuthentications=password,keyboard-interactive",
        "-o",
        "NumberOfPasswordPrompts=1",
    ]
    helper = _create_askpass(tmpdir, label, auth.password, cleanups)
    return args, helper


def _known_hosts_option_value(known_hosts: Path) -> str:
    candidates = [known_hosts]
    system_user_kh = Path.home() / ".ssh" / "known_hosts"
    if system_user_kh.is_file() and system_user_kh != known_hosts:
        candidates.append(system_user_kh)
    return " ".join(f'"{path}"' if " " in str(path) else str(path) for path in candidates)


@contextmanager
def _native_ssh(config: "ConnectionConfig", known_hosts: Path | None):
    ssh_bin = shutil.which("ssh")
    if not ssh_bin or not native_ssh_upload_available():
        raise FileNotFoundError("OpenSSH 不可用")
    if config.mode not in ("direct", "jump"):
        raise ConnectionConfigurationError("connection_mode must be direct or jump")
    if config.mode == "jump" and (not config.jump_host or config.jump_auth is None):
        raise ConnectionConfigurationError("jump mode requires jump host and authentication")

    kh_path = known_hosts or get_runtime_paths().known_hosts
    if not kh_path.exists() and not (Path.home() / ".ssh" / "known_hosts").is_file():
        raise FileNotFoundError("缺少已知主机文件")

    common_args = [
        "-T",
        "-o",
        "BatchMode=no",
        "-o",
        "ConnectTimeout=30",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "LogLevel=ERROR",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={_known_hosts_option_value(kh_path)}",
    ]

    with ExitStack() as cleanups:
        tmpdir = Path(tempfile.mkdtemp(prefix="deploy-ssh-"))
        os.chmod(tmpdir, 0o700)
        cleanups.callback(shutil.rmtree, tmpdir, True)

        target_auth_args, target_helper = _ssh_auth_args(config.target_auth, tmpdir, "target", cleanups)
        proxy_args: list[str] = []
        if config.mode == "jump" and config.jump_auth is not None:
            jump_auth_args, jump_helper = _ssh_auth_args(config.jump_auth, tmpdir, "jump", cleanups)
            proxy_cmd: list[str] = []
            if jump_helper is not None:
                proxy_cmd.extend([
                    "/usr/bin/env",
                    f"SSH_ASKPASS={jump_helper}",
                    "SSH_ASKPASS_REQUIRE=force",
                    "DISPLAY=deploy:0",
                ])
            proxy_cmd.extend([
                ssh_bin,
                *common_args,
                *jump_auth_args,
                "-p",
                str(config.jump_port),
                "-W",
                "%h:%p",
                f"{config.jump_auth.username}@{config.jump_host}",
            ])
            proxy_args = ["-o", f"ProxyCommand={shlex.join(proxy_cmd)}"]

        ssh_args = [ssh_bin, *common_args, *target_auth_args, "-p", str(config.target_port), *proxy_args]
        env = os.environ.copy()
        if target_helper is not None:
            env["SSH_ASKPASS"] = str(target_helper)
            env["SSH_ASKPASS_REQUIRE"] = "force"
            env["DISPLAY"] = "deploy:0"

        yield ssh_args, env


def _run_upload(cmd, env, local_path, cancel_event, stdin=subprocess.DEVNULL):
    timeout = max(300.0, os.path.getsize(local_path) / (256 * 1024) + 120.0)
    deadline = time.monotonic() + timeout
    with subprocess.Popen(cmd, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=env, start_new_session=True) as proc:
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("上传已取消")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("上传超时")
                try:
                    output, _ = proc.communicate(timeout=min(0.2, remaining) if cancel_event else remaining)
                    if proc.returncode:
                        raise OSError(f"上传进程退出码 {proc.returncode}")
                    return output
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if proc.poll() is None:
                # rsync 会派生 ssh，取消时两者都必须退出。
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def upload_file_native(
    config: "ConnectionConfig",
    local_path: str,
    remote_path: str,
    known_hosts: Path | None = None,
    cancel_event: Event | None = None,
) -> bool:
    try:
        with _native_ssh(config, known_hosts) as (ssh_args, env), open(local_path, "rb") as stream:
            cmd = [*ssh_args, f"{config.target_auth.username}@{config.target_host}",
                   f"sh -c 'cat > \"$1\"' -- {shlex.quote(remote_path)}"]
            _run_upload(cmd, env, local_path, cancel_event, stream)
            return True
    except InterruptedError:
        raise
    except OSError:
        return False


def upload_file_rsync(
    config: "ConnectionConfig",
    local_path: str,
    temporary: str,
    known_hosts: Path | None = None,
    cancel_event: Event | None = None,
) -> int | None:
    """Update a private copy of the old JAR and return literal bytes when reported."""
    with _native_ssh(config, known_hosts) as (ssh_args, env):
        # rsync -e doubles embedded quotes, unlike shell escaping. Keep ProxyCommand intact.
        rsh = " ".join('"' + arg.replace('"', '""') + '"' for arg in ssh_args)
        host = config.target_host
        if ":" in host:
            host = f"[{host}]"
        destination = f"{config.target_auth.username}@{host}:{temporary}"
        cmd = ["rsync", "-s", "--ignore-times", "--no-whole-file", "--timeout=60",
               "--stats", "--no-human-readable",
               "-e", rsh, "--", os.path.abspath(local_path), destination]
        output = _run_upload(cmd, dict(env, LC_ALL="C"), local_path, cancel_event)
        match = re.search(rb"^Literal data: ([0-9]+) bytes", output, re.MULTILINE)
        return int(match[1]) if match else None


def _save_host_keys_atomic(known_hosts: Path, keys: paramiko.HostKeys):
    descriptor, filename = tempfile.mkstemp(prefix=f".{known_hosts.name}-", dir=known_hosts.parent)
    temporary_path = Path(filename)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            for hostname, host_keys in keys.items():
                for key_type, key in host_keys.items():
                    stream.write(f"{hostname} {key_type} {key.get_base64()}\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, known_hosts)
    finally:
        temporary_path.unlink(missing_ok=True)


class _AcceptNewHostKeyPolicy(paramiko.MissingHostKeyPolicy):
    def __init__(self, known_hosts: Path):
        self.known_hosts = known_hosts

    def missing_host_key(self, client, hostname, key):
        with _host_keys_lock:
            keys = paramiko.HostKeys()
            if self.known_hosts.exists():
                keys.load(str(self.known_hosts))
            existing = keys.lookup(hostname)
            if existing:
                expected = existing.get(key.get_name()) or next(iter(existing.values()))
                if expected != key:
                    raise paramiko.BadHostKeyException(hostname, key, expected)
            else:
                keys.add(hostname, key.get_name(), key)
                _save_host_keys_atomic(self.known_hosts, keys)
            client.get_host_keys().add(hostname, key.get_name(), key)


class ConnectionConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class AuthConfig:
    username: str
    password: str = ""
    use_private_key: bool = False
    key_path: str = ""
    key_passphrase: str = ""


@dataclass(frozen=True)
class ConnectionConfig:
    mode: str
    target_host: str
    target_port: int
    target_auth: AuthConfig
    jump_host: str = ""
    jump_port: int = 22
    jump_auth: AuthConfig | None = None
    host_key_policy: str = "accept-new"


class ManagedSshConnection:
    def __init__(self, client, resources: ExitStack, config: ConnectionConfig | None = None):
        self.client = client
        self._resources = resources
        self.config = config

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False

    def close(self):
        self._resources.close()


class SshConnectionFactory:
    def __init__(self, config: ConnectionConfig):
        self.config = config

    def connect(self) -> ManagedSshConnection:
        resources = ExitStack()
        try:
            if self.config.mode == "direct":
                client = self._connect_client(
                    self.config.target_host,
                    self.config.target_port,
                    self.config.target_auth,
                )
                resources.callback(client.close)
            elif self.config.mode == "jump":
                client = self._connect_via_jump(resources)
            else:
                raise ConnectionConfigurationError("connection_mode must be direct or jump")
        except (ConnectionConfigurationError, OSError, RuntimeError, SSHException):
            resources.close()
            raise
        return ManagedSshConnection(client, resources, config=self.config)

    def _connect_via_jump(self, resources: ExitStack):
        if not self.config.jump_host or self.config.jump_auth is None:
            raise ConnectionConfigurationError("jump mode requires jump host and authentication")
        jump_client = self._connect_client(
            self.config.jump_host,
            self.config.jump_port,
            self.config.jump_auth,
        )
        resources.callback(jump_client.close)
        transport = jump_client.get_transport()
        if transport is None:
            raise ConnectionConfigurationError("jump SSH transport is unavailable")
        channel = transport.open_channel(
            "direct-tcpip",
            (self.config.target_host, self.config.target_port),
            ("", 0),
        )
        resources.callback(channel.close)
        target_client = self._connect_client(
            self.config.target_host,
            self.config.target_port,
            self.config.target_auth,
            sock=channel,
        )
        resources.callback(target_client.close)
        return target_client

    def _connect_client(self, host: str, port: int, auth: AuthConfig, sock=None):
        known_hosts = self._known_hosts_path()
        client = paramiko.SSHClient()
        try:
            client.load_system_host_keys()
            with _host_keys_lock:
                if known_hosts.exists():
                    client.load_host_keys(str(known_hosts))
            client.set_missing_host_key_policy(self._host_key_policy(known_hosts))
            client.connect(
                hostname=host,
                port=port,
                username=auth.username,
                timeout=30,
                look_for_keys=False,
                allow_agent=False,
                **self._auth_kwargs(auth),
                **({"sock": sock} if sock is not None else {}),
            )
            _tune_transport(client)
        except (ConnectionConfigurationError, OSError, RuntimeError, SSHException):
            client.close()
            raise
        return client

    def _auth_kwargs(self, auth: AuthConfig) -> dict[str, str]:
        if auth.use_private_key:
            key_path = Path(auth.key_path).expanduser()
            if not key_path.is_file():
                raise ConnectionConfigurationError("private key path does not exist")
            values = {"key_filename": str(key_path)}
            if auth.key_passphrase:
                values["passphrase"] = auth.key_passphrase
            return values
        if not auth.password:
            raise ConnectionConfigurationError("password is required when private key authentication is disabled")
        return {"password": auth.password}

    def _known_hosts_path(self) -> Path:
        known_hosts = get_runtime_paths().known_hosts
        known_hosts.parent.mkdir(parents=True, exist_ok=True)
        return known_hosts

    def _host_key_policy(self, known_hosts: Path):
        if self.config.host_key_policy == "accept-new":
            return _AcceptNewHostKeyPolicy(known_hosts)
        if self.config.host_key_policy == "strict":
            return paramiko.RejectPolicy()
        raise ConnectionConfigurationError("host_key_policy must be accept-new or strict")
