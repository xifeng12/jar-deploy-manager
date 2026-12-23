"""Run the portable rsync client over the already authenticated SSH transport."""
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from threading import Thread

from runtime_paths import resource_dir


def bundled_rsync():
    path = resource_dir() / "rsync" / "rsync.exe"
    return path if os.name == "nt" and path.is_file() else None


def _pump(read, destination):
    try:
        while data := read(65536):
            destination.sendall(data)
    except (EOFError, OSError):
        pass
    finally:
        try:
            destination.shutdown(socket.SHUT_WR)
        except (EOFError, OSError):
            pass


def run_bridge(args):
    # rsync -s transmits paths in-band. Only the receiver flags go over the header.
    if len(args) != 4 or args[:3] != ["deploy", "rsync", "--server"]:
        return 1
    with socket.create_connection(("127.0.0.1", int(os.environ["DEPLOY_BRIDGE_PORT"])), timeout=10) as peer:
        peer.sendall((os.environ["DEPLOY_BRIDGE_TOKEN"] + " " + args[3] + "\n").encode("ascii"))
        peer.settimeout(None)
        Thread(target=_pump, args=(lambda n: os.read(0, n), peer), daemon=True).start()
        while data := peer.recv(65536):
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
    return 0


def _check_running(proc, cancel_event, deadline):
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("上传已取消")
    if time.monotonic() >= deadline:
        raise TimeoutError("rsync 上传超时")
    if proc.poll() is not None and proc.returncode:
        raise OSError(f"rsync 退出码 {proc.returncode}")


def _connect_bridge(listener, proc, cancel_event, token):
    deadline = time.monotonic() + 15
    listener.settimeout(0.2)
    while True:
        _check_running(proc, cancel_event, deadline)
        try:
            peer, _ = listener.accept()
            break
        except socket.timeout:
            continue
    try:
        peer.settimeout(3)
        with peer.makefile("rb", buffering=0) as stream:
            key, _, flags = stream.readline(128).rstrip(b"\n").partition(b" ")
        if not secrets.compare_digest(key, token.encode()) or not re.fullmatch(rb"-s[A-Za-z.]+", flags):
            raise OSError("rsync 本地通道验证失败")
        peer.settimeout(None)
        return peer, flags.decode("ascii")
    except BaseException:
        peer.close()
        raise


def upload_windows_rsync(ssh, executable, local_path, temporary, cancel_event=None):
    transport = ssh.get_transport()
    if not transport or not transport.is_active():
        raise OSError("SSH 连接不可用")
    source = Path(local_path).absolute()
    launcher = [sys.executable]
    if not getattr(sys, "frozen", False):
        launcher.append(str(Path(__file__).resolve()))
    rsh = " ".join('"' + arg.replace("\\", "/") + '"' for arg in launcher) + " --rsync-bridge"
    cmd = [str(executable), "-s", "--ignore-times", "--no-whole-file", "--timeout=60",
           "--stats", "--no-human-readable", "-e", rsh, "--", "./" + source.name, "deploy:" + temporary]
    token = secrets.token_hex(32)
    with socket.socket() as listener, tempfile.TemporaryFile() as stats:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        # Only this upload may connect to the loopback relay. SSH credentials stay in the parent.
        env = dict(os.environ, DEPLOY_BRIDGE_PORT=str(listener.getsockname()[1]),
                   DEPLOY_BRIDGE_TOKEN=token, LC_ALL="C")
        env.pop("DEPLOY_CONFIG_KEY", None)
        with subprocess.Popen(cmd, cwd=source.parent, env=env, stdin=subprocess.DEVNULL,
                              stdout=stats, stderr=subprocess.DEVNULL) as proc:
            try:
                peer, flags = _connect_bridge(listener, proc, cancel_event, token)
                with peer, closing(transport.open_session(timeout=15)) as channel:
                    channel.settimeout(65)
                    channel.exec_command("rsync --server " + flags)
                    Thread(target=_pump, args=(peer.recv, channel), daemon=True).start()
                    Thread(target=_pump, args=(channel.recv, peer), daemon=True).start()
                    deadline = time.monotonic() + max(300, source.stat().st_size / 262144 + 120)
                    while proc.poll() is None or not channel.exit_status_ready():
                        _check_running(proc, cancel_event, deadline)
                        time.sleep(0.1)
                    _check_running(proc, cancel_event, deadline)
                    if channel.recv_exit_status() != 0:
                        raise OSError("远端 rsync 失败")
            finally:
                if proc.poll() is None:
                    proc.kill()
        stats.seek(0)
        match = re.search(rb"^Literal data: ([0-9]+) bytes", stats.read(), re.MULTILINE)
        return int(match[1]) if match else None


if __name__ == "__main__" and sys.argv[1:2] == ["--rsync-bridge"]:
    raise SystemExit(run_bridge(sys.argv[2:]))
