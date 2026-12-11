import io
import os
import shlex
import socket
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import paramiko
import pytest

import deploy_service as ds
import ssh_connection
from ssh_connection import (
    TRANSPORT_MAX_PACKET_SIZE,
    TRANSPORT_WINDOW_SIZE,
    AuthConfig,
    ConnectionConfig,
    SshConnectionFactory,
    native_ssh_upload_available,
    upload_file_native,
)


class Output(io.BytesIO):
    def __init__(self, text="", code=0):
        super().__init__(text.encode())
        self.channel = SimpleNamespace(recv_exit_status=lambda: code)


class ThreadSafeMultiJarRemote:
    def __init__(self, jar_names):
        self._lock = threading.Lock()
        self.files = {f"/opt/app/jars/{name}": b"old" for name in jar_names}
        self.pids = {name: 100 + idx for idx, name in enumerate(jar_names)}
        self.events = []
        self.restart_started = threading.Event()
        self.preupload_entered = threading.Event()
        self.allow_restart_finish = threading.Event()
        self.preupload_seen_during_restart = False
        self.closed = False

    def exec_command(self, command, timeout=None):
        output = ""
        tokens = shlex.split(command)
        if "printf 'script:'" in command:
            output = "script:exists\njar:exists\ndir:exists"
        elif command.endswith("jps -l"):
            with self._lock:
                output = "\n".join(
                    f"{pid} /opt/app/jars/{name}" for name, pid in self.pids.items()
                )
        elif command.endswith(" restart"):
            script_name = os.path.basename(tokens[-2])
            jar_core = script_name.removeprefix("shell-").removesuffix(".sh")
            with self._lock:
                self.events.append(("restart", jar_core))
            if jar_core == "first":
                self.restart_started.set()
                if self.preupload_entered.wait(timeout=2.0):
                    self.preupload_seen_during_restart = True
                self.allow_restart_finish.set()
            with self._lock:
                for name in list(self.pids):
                    if jar_core in name:
                        self.pids[name] += 10
        elif "cp -p --" in command:
            cp_idx = tokens.index("cp")
            src, dst = tokens[cp_idx + 3 : cp_idx + 5]
            with self._lock:
                self.files[dst] = self.files[src]
                if "mv" in tokens:
                    mv_idx = tokens.index("mv")
                    msrc, mdst = tokens[mv_idx + 3 : mv_idx + 5]
                    self.files[mdst] = self.files.pop(msrc)
        elif command.startswith("rm -f --"):
            with self._lock:
                self.files.pop(tokens[-1], None)
        return None, Output(output, 0), Output("", 0)

    def open_sftp(self):
        return _ThreadSafeSftp(self)

    def close(self):
        self.closed = True


class _ThreadSafeSftp:
    def __init__(self, remote):
        self.remote = remote

    def put(self, local, remote_path):
        jar_name = os.path.basename(remote_path).split(".jar")[0]
        if jar_name != "first":
            self.remote.preupload_entered.set()
            self.remote.restart_started.wait(timeout=2.0)
            if self.remote.restart_started.is_set():
                self.remote.preupload_seen_during_restart = True
            self.remote.allow_restart_finish.wait(timeout=2.0)
        with open(local, "rb") as stream:
            data = stream.read()
        with self.remote._lock:
            self.remote.events.append(("put", jar_name))
            self.remote.files[remote_path] = data

    def stat(self, path):
        with self.remote._lock:
            return SimpleNamespace(st_size=len(self.remote.files[path]), st_mode=0o100644)

    def chmod(self, path, mode):
        assert mode == 0o644

    def posix_rename(self, src, dst):
        with self.remote._lock:
            self.remote.events.append(("rename", os.path.basename(dst)))
            self.remote.files[dst] = self.remote.files.pop(src)

    def remove(self, path):
        with self.remote._lock:
            if path not in self.remote.files:
                raise FileNotFoundError(path)
            del self.remote.files[path]

    def close(self):
        pass


def _make_service(monkeypatch, tmp_path, jars, start_wait="0", deploy_interval="0"):
    monkeypatch.setenv("DEPLOY_HOME", str(tmp_path))
    monkeypatch.setattr(
        ds,
        "get_all_settings",
        lambda: {"start_wait": start_wait, "deploy_interval": deploy_interval},
    )
    monkeypatch.setattr(
        ds,
        "get_all_servers",
        lambda: [
            {
                "ip": "10.0.0.8",
                "jars": [{"name": jar, "script": f"shell-{jar.removesuffix('.jar')}.sh"} for jar in jars],
            }
        ],
    )
    monkeypatch.setattr(ds, "add_deploy_history", lambda *args: None)
    monkeypatch.setattr(ds, "deploy_lock", threading.Lock())
    monkeypatch.setattr(ds, "deploy_cancel_flag", threading.Event())
    monkeypatch.setattr(ds, "current_task", None)
    monkeypatch.setattr(ds, "task_status", {})
    service = ds.DeployService(SimpleNamespace(emit=lambda *args: None))
    (tmp_path / "jars").mkdir(exist_ok=True)
    for jar in jars:
        (tmp_path / "jars" / jar).write_bytes(f"payload-{jar}".encode())
    return service


def test_restart_verified_early_poll_returns_before_full_start_wait(monkeypatch, tmp_path):
    service = _make_service(monkeypatch, tmp_path, ["first.jar"])
    sleeps = []
    monkeypatch.setattr(ds.time, "sleep", lambda sec: sleeps.append(sec))
    pid_sequence = iter([{"10"}, {"11"}])
    monkeypatch.setattr(service, "_jar_pids", lambda ssh, jar: next(pid_sequence))
    monkeypatch.setattr(service, "_checked_command", lambda ssh, cmd: "")

    service._restart_verified(object(), "first.jar", "/opt/app/scripts/shell-first.sh", 10)

    assert sleeps == [1.5]


def test_restart_verified_raises_when_pid_never_changes(monkeypatch, tmp_path):
    service = _make_service(monkeypatch, tmp_path, ["first.jar"])
    clock = [0.0]

    def fake_sleep(sec):
        clock[0] += sec

    monkeypatch.setattr(ds.time, "sleep", fake_sleep)
    monkeypatch.setattr(ds.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service, "_jar_pids", lambda ssh, jar: {"10"})
    monkeypatch.setattr(service, "_checked_command", lambda ssh, cmd: "")

    with pytest.raises(RuntimeError, match="重启后未检测到新的存活 JAR 进程"):
        service._restart_verified(object(), "first.jar", "/opt/app/scripts/shell-first.sh", 3)

    assert clock[0] >= 13.0


def test_pipelined_preupload_overlaps_next_upload_with_restart_and_preserves_order(monkeypatch, tmp_path):
    jars = ["first.jar", "second.jar"]
    service = _make_service(monkeypatch, tmp_path, jars)
    remote = ThreadSafeMultiJarRemote(jars)
    monkeypatch.setattr(service, "open_ssh_connection", lambda ip: SimpleNamespace(client=remote, close=remote.close))

    result = service.deploy(["10.0.0.8"], jars)

    assert result["success"] == 2 and result["fail"] == 0 and result["status"] == "done"
    assert remote.preupload_seen_during_restart is True
    assert remote.files["/opt/app/jars/first.jar"] == b"payload-first.jar"
    assert remote.files["/opt/app/jars/second.jar"] == b"payload-second.jar"
    assert not any(".upload-" in path for path in remote.files)
    serial_ops = [ev for ev in remote.events if ev[0] in ("rename", "restart")]
    assert serial_ops == [
        ("rename", "first.jar"),
        ("restart", "first"),
        ("rename", "second.jar"),
        ("restart", "second"),
    ]


def test_pipelined_deploy_cleans_unconsumed_temp_on_cancel(monkeypatch, tmp_path):
    jars = ["first.jar", "second.jar"]
    service = _make_service(monkeypatch, tmp_path, jars)
    remote = ThreadSafeMultiJarRemote(jars)
    original_exec = remote.exec_command

    def cancel_during_first_restart(command, timeout=None):
        if command.endswith(" restart"):
            service.cancel_deploy()
            remote.allow_restart_finish.set()
        return original_exec(command, timeout=timeout)

    remote.exec_command = cancel_during_first_restart
    monkeypatch.setattr(service, "open_ssh_connection", lambda ip: SimpleNamespace(client=remote, close=remote.close))

    result = service.deploy(["10.0.0.8"], jars)

    assert result["status"] == "cancelled"
    assert result["success"] == 1 and result["skip"] == 1
    assert remote.files["/opt/app/jars/first.jar"] == b"payload-first.jar"
    assert remote.files["/opt/app/jars/second.jar"] == b"old"
    assert not any(".upload-" in path for path in remote.files)


def test_paramiko_transport_tuning_preserves_connect_kwargs(monkeypatch, tmp_path):
    calls = []

    class FakeTransport:
        default_window_size = 2097152
        default_max_packet_size = 32768

    class FakeClient:
        def __init__(self):
            self.transport = FakeTransport()

        def load_system_host_keys(self):
            pass

        def load_host_keys(self, path):
            pass

        def set_missing_host_key_policy(self, policy):
            pass

        def connect(self, **kwargs):
            calls.append(kwargs)

        def get_transport(self):
            return self.transport

        def close(self):
            pass

    monkeypatch.setenv("DEPLOY_HOME", str(tmp_path))
    fake_client = FakeClient()
    monkeypatch.setattr(ssh_connection.paramiko, "SSHClient", lambda: fake_client)

    config = ConnectionConfig(
        mode="direct",
        target_host="10.0.0.8",
        target_port=22,
        target_auth=AuthConfig(username="deploy", password="secret"),
    )
    with SshConnectionFactory(config).connect() as conn:
        assert conn.config == config

    assert fake_client.transport.default_window_size == TRANSPORT_WINDOW_SIZE
    assert fake_client.transport.default_max_packet_size == TRANSPORT_MAX_PACKET_SIZE
    assert calls == [{
        "hostname": "10.0.0.8",
        "port": 22,
        "username": "deploy",
        "password": "secret",
        "timeout": 30,
        "look_for_keys": False,
        "allow_agent": False,
    }]


class _UploadSshServer(paramiko.ServerInterface):
    def __init__(self, username, password):
        self.username = username
        self.password = password
        self.channel_done_threads = []

    def check_auth_password(self, username, password):
        if username == self.username and password == self.password:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        if kind in ("session", "direct-tcpip"):
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_direct_tcpip_request(self, chanid, origin, destination):
        host, port = destination
        try:
            upstream = socket.create_connection((host, port), timeout=5)
        except OSError:
            return paramiko.OPEN_FAILED_CONNECT_FAILED

        def bridge(channel):
            def pump(src, dst, close_dst_write=False):
                try:
                    while True:
                        data = src.recv(32768)
                        if not data:
                            break
                        dst.sendall(data)
                except OSError:
                    pass
                finally:
                    if close_dst_write:
                        try:
                            dst.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                    else:
                        try:
                            channel.shutdown_write()
                        except OSError:
                            pass

            t1 = threading.Thread(target=pump, args=(channel, upstream, True), daemon=True)
            t2 = threading.Thread(target=pump, args=(upstream, channel, False), daemon=True)
            t1.start()
            t2.start()
            t1.join(10)
            t2.join(10)
            upstream.close()
            channel.close()

        return paramiko.OPEN_SUCCEEDED, bridge

    def check_channel_exec_request(self, channel, command):
        cmd_text = command.decode("utf-8", errors="replace")
        tokens = shlex.split(cmd_text)
        target_path = tokens[-1]

        def handle_exec():
            try:
                with open(target_path, "wb") as out:
                    while True:
                        chunk = channel.recv(65536)
                        if not chunk:
                            break
                        out.write(chunk)
                channel.send_exit_status(0)
            except OSError:
                channel.send_exit_status(1)
            finally:
                channel.close()

        thread = threading.Thread(target=handle_exec, daemon=True)
        self.channel_done_threads.append(thread)
        thread.start()
        return True


def _override_direct_tcpip(transport, server):
    orig = transport._channels


@contextmanager
def _loopback_ssh_server(username="tester", password="test-password"):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    listener.settimeout(0.2)
    key = paramiko.ECDSAKey.generate()
    port = listener.getsockname()[1]
    stopped = threading.Event()
    transports = []
    threads = []

    class BridgeServer(_UploadSshServer):
        def __init__(self, u, p):
            super().__init__(u, p)
            self._upstreams = {}

        def check_channel_direct_tcpip_request(self, chanid, origin, destination):
            try:
                self._upstreams[chanid] = socket.create_connection(destination, timeout=5)
            except OSError:
                return paramiko.OPEN_FAILED_CONNECT_FAILED
            return paramiko.OPEN_SUCCEEDED

    server_holder = {"key": key}

    def accept():
        while not stopped.is_set():
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            transport = paramiko.Transport(conn)
            transports.append(transport)
            transport.add_server_key(server_holder["key"])
            srv = BridgeServer(username, password)
            try:
                transport.start_server(server=srv)
            except (EOFError, paramiko.SSHException, OSError):
                transport.close()
                continue

            def watch_channels(t=transport, s=srv):
                while not stopped.is_set() and t.is_active():
                    chan = t.accept(0.2)
                    if chan is None:
                        continue
                    upstream = s._upstreams.pop(chan.get_id(), None)
                    if upstream is not None:

                        def pump(src, dst, shutdown_socket=False, ch=chan, up=upstream):
                            try:
                                while True:
                                    data = src.recv(32768)
                                    if not data:
                                        break
                                    dst.sendall(data)
                            except OSError:
                                pass
                            finally:
                                try:
                                    if shutdown_socket:
                                        up.shutdown(socket.SHUT_WR)
                                    else:
                                        ch.shutdown_write()
                                except OSError:
                                    pass

                        t1 = threading.Thread(target=pump, args=(chan, upstream, True), daemon=True)
                        t2 = threading.Thread(target=pump, args=(upstream, chan, False), daemon=True)
                        t1.start()
                        t2.start()

            w = threading.Thread(target=watch_channels, daemon=True)
            threads.append(w)
            w.start()

    worker = threading.Thread(target=accept, daemon=True)
    worker.start()
    try:
        yield SimpleNamespace(port=port, server_holder=server_holder)
    finally:
        stopped.set()
        listener.close()
        for t in transports:
            t.close()
        worker.join(3)


@pytest.mark.skipif(not native_ssh_upload_available(), reason="OpenSSH 8.4+ required")
def test_native_openssh_upload_direct_and_jump_loopback(monkeypatch, tmp_path):
    monkeypatch.setenv("DEPLOY_HOME", str(tmp_path))
    monkeypatch.setattr(paramiko.SSHClient, "load_system_host_keys", lambda self: None)
    known_hosts = tmp_path / "known_hosts"
    payload = b"native-openssh-stream-payload-" * 4096
    local_file = tmp_path / "demo.jar"
    local_file.write_bytes(payload)

    with _loopback_ssh_server("jumpuser", "jump-pass") as jump, _loopback_ssh_server("appuser", "app-pass") as target:
        direct_cfg = ConnectionConfig(
            mode="direct",
            target_host="127.0.0.1",
            target_port=target.port,
            target_auth=AuthConfig(username="appuser", password="app-pass"),
            host_key_policy="accept-new",
        )
        with SshConnectionFactory(direct_cfg).connect():
            pass

        direct_remote = tmp_path / "remote-direct.jar"
        assert upload_file_native(direct_cfg, str(local_file), str(direct_remote), known_hosts=known_hosts) is True
        assert direct_remote.read_bytes() == payload

        jump_cfg = ConnectionConfig(
            mode="jump",
            target_host="127.0.0.1",
            target_port=target.port,
            target_auth=AuthConfig(username="appuser", password="app-pass"),
            jump_host="127.0.0.1",
            jump_port=jump.port,
            jump_auth=AuthConfig(username="jumpuser", password="jump-pass"),
            host_key_policy="accept-new",
        )
        with SshConnectionFactory(jump_cfg).connect():
            pass

        jump_remote = tmp_path / "remote-jump.jar"
        assert upload_file_native(jump_cfg, str(local_file), str(jump_remote), known_hosts=known_hosts) is True
        assert jump_remote.read_bytes() == payload

        # Key rotation must fail under StrictHostKeyChecking=yes
        target.server_holder["key"] = paramiko.ECDSAKey.generate()
        rejected_remote = tmp_path / "remote-rejected.jar"
        assert upload_file_native(direct_cfg, str(local_file), str(rejected_remote), known_hosts=known_hosts) is False
        assert not rejected_remote.exists()
