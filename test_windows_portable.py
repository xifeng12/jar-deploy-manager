import os
import shutil
import subprocess
import sys
from threading import Event

import pytest

from scripts.bundle_rsync import bundle
from ssh_connection import AuthConfig, ConnectionConfig, SshConnectionFactory
from test_deploy_performance import _loopback_ssh_server
from windows_rsync import run_bridge, upload_windows_rsync


def test_bundle_rejects_unverified_archive(monkeypatch, tmp_path):
    archive = tmp_path / "bad.zip"
    archive.write_bytes(b"not the pinned client")
    monkeypatch.setenv("RSYNC_WINDOWS_ARCHIVE", str(archive))
    with pytest.raises(ValueError, match="checksum"):
        bundle(tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_bridge_rejects_non_receiver_commands():
    assert run_bridge(["deploy", "rsync", "--sender", "-s"]) == 1


@pytest.mark.skipif(os.name != "nt", reason="native Windows event")
def test_second_launch_notifies_only_same_directory(tmp_path):
    from windows_instance import claim_instance

    notified = Event()
    listen = claim_instance(tmp_path, False)
    listen(notified.set)
    code = ("from pathlib import Path; import sys; from windows_instance import claim_instance; "
            "claim_instance(Path(sys.argv[1]), sys.argv[2] == 'open'); sys.exit(42)")

    def launch(home, mode):
        return subprocess.run([sys.executable, "-c", code, str(home), mode], timeout=10).returncode

    assert launch(tmp_path / "other", "open") == 42
    assert launch(tmp_path, "quiet") == 0
    assert not notified.wait(0.2)
    assert launch(tmp_path, "open") == 0
    assert notified.wait(3)


@pytest.mark.skipif(os.name != "posix" or not shutil.which("rsync"), reason="loopback rsync peer")
@pytest.mark.parametrize("jump_mode", [False, True])
def test_rsync_bridge_reuses_authenticated_transport(monkeypatch, tmp_path, jump_mode):
    monkeypatch.setenv("DEPLOY_HOME", str(tmp_path))
    original = os.urandom(1024 * 1024)
    source = tmp_path / "new file.jar"
    source.write_bytes(b"new" + original[3:])
    basis = tmp_path / "old file.jar.upload-temp.rsync"
    basis.write_bytes(original)
    with _loopback_ssh_server("jump", "jump-pass") as jump, _loopback_ssh_server() as target:
        config = ConnectionConfig(
            mode="jump" if jump_mode else "direct",
            target_host="127.0.0.1", target_port=target.port,
            target_auth=AuthConfig(username="tester", password="test-password"),
            jump_host="127.0.0.1", jump_port=jump.port,
            jump_auth=AuthConfig(username="jump", password="jump-pass"),
        )
        with SshConnectionFactory(config).connect() as conn:
            literal = upload_windows_rsync(conn.client, shutil.which("rsync"), source, str(basis))
            assert conn.client.get_transport().is_active()
        assert 0 < literal < len(original) // 10
        assert source.read_bytes() == basis.read_bytes()
