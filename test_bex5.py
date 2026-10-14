import base64
import io
import json
import os
import threading
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from flask import Flask
from werkzeug.datastructures import FileStorage

import crypto_utils
from bex5 import engine, routes, storage
from bex5.service import BusyError
from runtime_paths import RuntimePaths


class RecordingSocket:
    def __init__(self):
        self.events = []

    def emit(self, event, data, namespace):
        self.events.append((event, data, namespace))

    def on(self, event, namespace):
        return lambda callback: callback


@pytest.fixture
def bex5(tmp_path, monkeypatch):
    paths = RuntimePaths(tmp_path)
    monkeypatch.setattr(routes, "get_runtime_paths", lambda: paths)
    app = Flask(__name__)
    socket = RecordingSocket()
    service, manager = routes.register_bex5(app, socket, recover=False)
    storage.write_json(service.config.path, {"host": "192.0.2.20", "port": 22, "user": "tester", "password": ""})
    monkeypatch.setattr(service.engine, "_ssh_connect", lambda **kwargs: pytest.fail("Real SSH is forbidden"))
    monkeypatch.setattr(manager, "schedule", lambda *args: None)
    yield app.test_client(), service, manager, socket
    manager.close()
    service.close()


def archive(filename="dist.zip"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as zipped:
        zipped.writestr("dist/index.html" if filename == "dist.zip" else "model/BIZ/test.txt", "test")
    stream.seek(0)
    return stream, filename


def future_time():
    return (datetime.now() + timedelta(hours=1)).isoformat(timespec="minutes")


def await_done(service):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if service.status()["status"] != "running":
            return service.status()
        time.sleep(0.01)
    pytest.fail("BeX5 operation did not finish")


@pytest.mark.parametrize("keys, expected", [(["dist_zip"], 1), (["model_zip"], 2), (["dist_zip", "model_zip"], 3)])
@pytest.mark.parametrize("scheduled", [False, True])
def test_archive_dispatch_shared_by_immediate_and_scheduled(bex5, monkeypatch, keys, expected, scheduled):
    client, service, manager, socket = bex5
    calls = []
    for mode, method in ((1, "deploy_frontend_only"), (2, "deploy_model_only"), (3, "deploy_full")):
        monkeypatch.setattr(service.engine, method, lambda *files, mode=mode: calls.append((mode, [Path(path).is_file() for path in files])))
    data = {key: archive("dist.zip" if key == "dist_zip" else "model.zip") for key in keys}
    if scheduled:
        data.update(scheduled_at=future_time(), kind="archive", name="test")
        response = client.post("/api/bex5/scheduled-tasks", data=data)
        assert response.status_code == 201
        task_id = response.json["task_id"]
        assert manager.get_tasks()[0]["mode"] == expected
        manager.execute(task_id)
        assert manager.load()[0]["status"] == "completed"
        assert manager.load()[0]["files"] == {}
    else:
        response = client.post("/api/bex5/deploy", data=data)
        assert response.status_code == 202
        assert await_done(service)["status"] == "completed"
    assert calls == [(expected, [True] * len(keys))]
    assert list(service.upload_dir.iterdir()) == []
    assert socket.events and all(namespace == "/bex5" for _, _, namespace in socket.events)


@pytest.mark.parametrize("data", [None, "extension", "invalid_zip", "partial"])
def test_bad_upload_never_starts_and_leaves_no_files(bex5, monkeypatch, data):
    client, service, _, _ = bex5
    monkeypatch.setattr(service, "start", lambda *args: pytest.fail("Invalid upload started deployment"))
    payload = {}
    if data == "extension":
        payload["dist_zip"] = (io.BytesIO(b"no"), "dist.exe")
    elif data in ("invalid_zip", "partial"):
        payload["model_zip"] = (io.BytesIO(b"not a zip"), "model.zip")
        if data == "partial":
            payload["dist_zip"] = archive()
    response = client.post("/api/bex5/deploy", data=payload)
    assert response.status_code == 400
    assert response.json["success"] is False
    assert not list(service.upload_dir.iterdir())


def test_second_upload_save_failure_cleans_both_files(bex5, monkeypatch):
    client, service, _, _ = bex5
    save = FileStorage.save

    def fail_second(upload, destination, *args, **kwargs):
        save(upload, destination, *args, **kwargs)
        if upload.filename == "model.zip":
            raise OSError("simulated disk failure")

    monkeypatch.setattr(FileStorage, "save", fail_second)
    response = client.post("/api/bex5/deploy", data={"dist_zip": archive(), "model_zip": archive("model.zip")})
    assert response.status_code == 500
    assert not list(service.upload_dir.iterdir())
    assert service.status()["status"] == "idle"


def test_duplicate_and_config_write_blocked_until_cancelled_worker_finishes(bex5, monkeypatch):
    client, service, _, _ = bex5
    entered, release = threading.Event(), threading.Event()

    def waiting_deploy(path):
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(service.engine, "deploy_frontend_only", waiting_deploy)
    try:
        assert client.post("/api/bex5/deploy", data={"dist_zip": archive()}).status_code == 202
        assert entered.wait(2)
        first_id = service.status()["operation_id"]
        assert client.post("/api/bex5/deploy", data={"dist_zip": archive()}).status_code == 409
        assert len(list(service.upload_dir.iterdir())) == 1
        assert client.post("/api/bex5/config", json={"host": "192.0.2.99", "user": "other"}).status_code == 409
        assert client.post("/api/bex5/cancel").status_code == 200
        assert service.status()["status"] == "running"
        assert service.status()["cancel_requested"] is True
        assert client.get("/api/bex5/status").json["operation_id"] == first_id
    finally:
        release.set()
        assert await_done(service)["status"] == "cancelled"


def test_cancel_before_worker_and_recovery_failure_are_reported_truthfully(bex5, monkeypatch):
    _, service, _, _ = bex5
    operation_id = service.reserve(1)
    service.cancel()
    monkeypatch.setattr(service.engine, "deploy_frontend_only", lambda path: pytest.fail("Cancelled operation executed"))
    assert service.run(operation_id, 1, {})["status"] == "cancelled"
    operation_id = service.reserve(1)

    def recovery_failed(path):
        service.engine.cancel_event.set()
        raise engine.RecoveryError("自动恢复失败")

    monkeypatch.setattr(service.engine, "deploy_frontend_only", recovery_failed)
    result = service.run(operation_id, 1, {"dist_zip": "test"})
    assert result["status"] == "failed"
    assert "恢复失败" in result["error"]


def test_single_files_and_scheduled_paths_use_same_validation(bex5, monkeypatch):
    client, service, manager, _ = bex5
    calls = []
    monkeypatch.setattr(service.engine, "deploy_single_files", lambda pairs: calls.append(pairs))
    payload = {"files": [(io.BytesIO(b"one"), "one.w"), (io.BytesIO(b"two"), "two.w")],
               "base_path": "/home/Bex5_v3.9/model/", "rel_paths": json.dumps(["UI2\\one.w", "BIZ/two.w"]),
               "kind": "single", "scheduled_at": future_time()}
    response = client.post("/api/bex5/scheduled-tasks", data=payload)
    assert response.status_code == 201
    manager.execute(response.json["task_id"])
    assert [remote for _, remote in calls[0]] == ["/home/Bex5_v3.9/model/UI2/one.w", "/home/Bex5_v3.9/model/BIZ/two.w"]
    response = client.post("/api/bex5/deploy/single", data={
        "files": (io.BytesIO(b"one"), "one.w"), "base_path": "/home/model", "rel_paths": '["../outside.w"]',
    })
    assert response.status_code == 400
    assert not list(service.upload_dir.iterdir())


def test_pending_task_can_cancel_while_waiting_for_manual_operation(bex5):
    client, service, manager, _ = bex5
    response = client.post("/api/bex5/scheduled-tasks", data={"dist_zip": archive(), "scheduled_at": future_time()})
    task_id = response.json["task_id"]
    operation_id = service.reserve(0)
    manager.execute(task_id)
    assert manager.load()[0]["status"] == "pending"
    assert client.post(f"/api/bex5/scheduled-tasks/{task_id}/cancel").status_code == 200
    assert service.status()["operation_id"] == operation_id
    assert not service.engine.cancel_event.is_set()
    assert not list(service.upload_dir.iterdir())
    service.finish(operation_id, "completed")
    manager.execute(task_id)
    assert manager.load()[0]["status"] == "cancelled"


def test_schedule_recovery_only_uses_new_store_and_never_replays_running(bex5, tmp_path, monkeypatch):
    client, service, manager, _ = bex5
    for _ in range(3):
        assert client.post("/api/bex5/scheduled-tasks", data={"dist_zip": archive(), "scheduled_at": future_time()}).status_code == 201
    tasks = manager.load()
    tasks[0]["status"] = "running"
    tasks[1]["scheduled_at"] = (datetime.now() - timedelta(days=1)).isoformat()
    storage.write_json(manager.path, tasks)
    old_tasks = tmp_path / "scheduled_tasks.json"
    old_tasks.write_text('[{"id":"jar-task","status":"pending"}]', encoding="utf-8")
    scheduled = []
    monkeypatch.setattr(manager, "schedule", lambda task_id, delay: scheduled.append(task_id))
    manager.recover()
    updated = manager.load()
    assert [task["status"] for task in updated] == ["failed", "expired", "pending"]
    assert scheduled == [tasks[2]["id"]]
    assert Path(next(iter(updated[0]["files"].values()))).exists()
    assert updated[1]["files"] == {}
    assert json.loads(old_tasks.read_text())[0]["id"] == "jar-task"


def test_import_requires_confirmation_and_never_returns_or_stores_plaintext(bex5, monkeypatch):
    client, service, manager, _ = bex5
    monkeypatch.setattr(storage, "decrypt", lambda value: "synthetic-password")
    monkeypatch.setattr(storage, "encrypt", lambda value: "encrypted-new")
    legacy = {"host": "192.0.2.8", "port": 2222, "user": "operator", "password": "legacy-cipher", "tasks": [{"id": "old"}]}

    def payload(overwrite=False):
        return {"file": (io.BytesIO(json.dumps(legacy).encode()), "settings.json"), "overwrite": str(overwrite).lower()}

    before = service.config.path.read_bytes()
    response = client.post("/api/bex5/config/import", data=payload())
    assert response.status_code == 409 and response.json["needs_confirmation"]
    assert service.config.path.read_bytes() == before
    response = client.post("/api/bex5/config/import", data=payload(True))
    assert response.status_code == 200
    assert response.json["config"]["password"] == "********"
    assert "synthetic-password" not in response.get_data(as_text=True)
    assert service.config.load() == {"host": "192.0.2.8", "port": 2222, "user": "operator", "password": "encrypted-new"}
    assert manager.get_tasks() == []
    before = service.config.path.read_bytes()
    monkeypatch.setattr(storage, "decrypt", lambda value: (_ for _ in ()).throw(crypto_utils.SecretEncryptionError("invalid")))
    assert client.post("/api/bex5/config/import", data=payload(True)).status_code == 400
    assert service.config.path.read_bytes() == before


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI validation")
def test_actual_windows_dpapi_legacy_import(bex5):
    client, service, _, _ = bex5
    plaintext = "bex5-dpapi-test-only"
    legacy_cipher = base64.b64encode(crypto_utils._protect(plaintext.encode())).decode()
    payload = {"host": "192.0.2.8", "user": "operator", "port": 22, "password": legacy_cipher}
    response = client.post("/api/bex5/config/import", data={
        "file": (io.BytesIO(json.dumps(payload).encode()), "settings.json"), "overwrite": "true",
    })
    assert response.status_code == 200
    assert service.config.load()["password"].startswith("dpapi:")
    assert crypto_utils.decrypt(service.config.load()["password"]) == plaintext
    assert plaintext not in service.config.path.read_text()
    assert plaintext not in response.get_data(as_text=True)


@pytest.mark.parametrize("remote, origin", [("192.0.2.1", None), ("127.0.0.1", "https://attacker.example"), ("127.0.0.1", "http://localhost:7890")])
def test_bex5_control_plane_restrictions(bex5, remote, origin):
    client, _, _, _ = bex5
    response = client.post("/api/bex5/cancel", environ_base={"REMOTE_ADDR": remote}, headers={"Origin": origin} if origin else {})
    assert response.status_code == 403


def test_full_engine_rolls_back_both_backups_on_compile_failure(bex5, monkeypatch):
    _, service, _, _ = bex5
    deployed = service.engine
    files = []
    for name in ("dist.zip", "model.zip"):
        path = service.upload_dir / name
        path.write_bytes(b"test")
        files.append(str(path))
    monkeypatch.setattr(deployed, "_ssh_connect", lambda **kwargs: object())
    monkeypatch.setattr(deployed, "_close_ssh", lambda *args: None)
    monkeypatch.setattr(deployed, "_get_mtime_ts", lambda ssh, path: "front" if "land-query" in path else "model")
    monkeypatch.setattr(deployed, "_sftp_put", lambda *args: None)
    monkeypatch.setattr(engine.time, "sleep", lambda seconds: None)
    restored = []
    monkeypatch.setattr(deployed, "_recover_deployment", lambda backups: restored.extend(backups))

    def execute(ssh, command, **kwargs):
        if "compileBIZ.sh" in command:
            raise RuntimeError("compile failed")
        return ""

    monkeypatch.setattr(deployed, "_ssh_exec", execute)
    with pytest.raises(RuntimeError, match="compile failed"):
        deployed.deploy_full(*files)
    assert restored == [(engine.TOMCAT_APPS + "/land-query", engine.TOMCAT_APPS + "/land-query_front"),
                        (engine.MODEL_DIR, engine.BEX5_BASE + "/model_model")]
    assert deployed.deploy_lock.acquire(blocking=False)
    deployed.deploy_lock.release()


@pytest.mark.parametrize("field,value", [("host", None), ("user", None), ("port", 22.5), ("port", True)])
def test_invalid_config_never_overwrites_saved_connection(bex5, field, value):
    client, service, _, _ = bex5
    before = service.config.path.read_bytes()
    payload = {"host": "192.0.2.20", "user": "tester", "port": 22, field: value}
    assert client.post("/api/bex5/config", json=payload).status_code == 400
    assert service.config.path.read_bytes() == before


@pytest.mark.parametrize("duplicate", ["UI2/one(1).w", "UI2/one(1)(2).w"])
def test_single_file_normalization_cannot_overwrite_same_target_twice(bex5, duplicate):
    client, service, _, _ = bex5
    response = client.post("/api/bex5/deploy/single", data={
        "files": [(io.BytesIO(b"one"), "one.w"), (io.BytesIO(b"two"), "one(1).w")],
        "base_path": "/home/model", "rel_paths": json.dumps(['UI2/one.w', duplicate]),
    })
    assert response.status_code == 400
    assert service.status()["status"] == "idle"
    assert not list(service.upload_dir.iterdir())


@pytest.mark.parametrize('recovery_fails', [False, True])
def test_cancellation_after_tomcat_stop_waits_for_recovery(bex5, monkeypatch, recovery_fails):
    _, service, _, _ = bex5
    deployed = service.engine
    uploaded = service.upload_dir / 'dist.zip'
    uploaded.write_bytes(b'simulated upload')
    monkeypatch.setattr(deployed, '_ssh_connect', lambda **kwargs: object())
    monkeypatch.setattr(deployed, '_close_ssh', lambda *args: None)
    monkeypatch.setattr(deployed, '_ssh_exec', lambda *args, **kwargs: '')
    monkeypatch.setattr(engine.time, 'sleep', lambda seconds: service.cancel())
    recovered = []

    def recover(backups):
        assert service.status()['status'] == 'running'
        assert not deployed.deploy_lock.acquire(blocking=False)
        recovered.append(backups)
        if recovery_fails:
            raise RuntimeError('simulated recovery failure')

    monkeypatch.setattr(deployed, '_recover_deployment', recover)
    operation_id = service.reserve(1)
    result = service.run(operation_id, 1, {'dist_zip': str(uploaded)}, cleanup=True)
    assert recovered == [[]]
    assert result['status'] == ('failed' if recovery_fails else 'cancelled')
    assert result['cancel_requested'] is True
    assert not uploaded.exists()
    assert deployed.deploy_lock.acquire(blocking=False)
    deployed.deploy_lock.release()


def test_corrupt_bex5_schedule_does_not_block_application_startup(tmp_path, monkeypatch):
    paths = RuntimePaths(tmp_path)
    paths.bex5.mkdir(parents=True)
    task_file = paths.bex5 / 'scheduled_tasks.json'
    task_file.write_text('{broken json', encoding='utf-8')
    monkeypatch.setattr(routes, 'get_runtime_paths', lambda: paths)
    application = Flask('corrupt-bex5-recovery')
    service, manager = routes.register_bex5(application, RecordingSocket())
    try:
        client = application.test_client()
        assert client.get('/api/bex5/config').status_code == 200
        assert client.get('/api/bex5/scheduled-tasks').status_code == 400
        assert any('恢复失败' in item['message'] for item in client.get('/api/bex5/status').json['logs'])
        assert task_file.read_text(encoding='utf-8') == '{broken json'
    finally:
        manager.close()
        service.close()
