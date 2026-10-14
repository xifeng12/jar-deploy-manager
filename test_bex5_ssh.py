import socket
import threading
from contextlib import contextmanager

import paramiko
import pytest
from flask import Flask

from bex5 import routes, storage
from runtime_paths import RuntimePaths
from test_bex5 import RecordingSocket, archive, await_done


class LocalSshServer(paramiko.ServerInterface):
    def __init__(self):
        self.authenticated = 0

    def check_auth_password(self, username, password):
        if username == 'tester' and password == 'test-only':
            self.authenticated += 1
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return 'password'


@contextmanager
def ssh_server():
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen()
    listener.settimeout(0.2)
    server = LocalSshServer()
    server.key = paramiko.RSAKey.generate(2048)
    server.port = listener.getsockname()[1]
    stopped = threading.Event()
    transports = []

    def accept():
        while not stopped.is_set():
            try:
                connection, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            transport = paramiko.Transport(connection)
            transports.append(transport)
            transport.add_server_key(server.key)
            try:
                transport.start_server(server=server)
            except (EOFError, paramiko.SSHException, OSError):
                transport.close()

    worker = threading.Thread(target=accept, daemon=True)
    worker.start()
    try:
        yield server
    finally:
        stopped.set()
        listener.close()
        for transport in transports:
            transport.close()
        worker.join(3)
        assert not worker.is_alive()


@pytest.fixture
def ssh_app(tmp_path, monkeypatch):
    paths = RuntimePaths(tmp_path)
    monkeypatch.setattr(routes, 'get_runtime_paths', lambda: paths)
    monkeypatch.setattr(paramiko.SSHClient, 'load_system_host_keys', lambda self: None)
    monkeypatch.setattr(storage, 'encrypt', lambda value: value)
    monkeypatch.setattr('bex5.engine.decrypt', lambda value: value)
    application = Flask('bex5-ssh-test')
    service, manager = routes.register_bex5(application, RecordingSocket(), recover=False)
    monkeypatch.setattr(service.engine, '_ssh_exec', lambda *args, **kwargs: 'SSH_OK')
    yield application.test_client(), service
    manager.close()
    service.close()


def configure(client, server):
    response = client.post('/api/bex5/config', json={
        'host': '127.0.0.1', 'port': server.port, 'user': 'tester', 'password': 'test-only',
    })
    assert response.status_code == 200


def challenge(client, service):
    assert client.post('/api/bex5/test-connection').status_code == 202
    result = await_done(service)
    assert result['status'] == 'failed'
    assert result.get('host_key'), result
    return {'operation_id': result['operation_id'], 'fingerprint': result['host_key']['fingerprint']}


def test_unknown_host_can_be_confirmed_then_connects_and_changed_key_still_fails(ssh_app):
    client, service = ssh_app
    with ssh_server() as server:
        configure(client, server)
        confirmation = challenge(client, service)
        assert server.authenticated == 0
        known_hosts = service.paths.bex5 / 'known_hosts'
        assert not known_hosts.exists()
        assert client.post('/api/bex5/host-key/confirm', json={**confirmation, 'fingerprint': 'wrong'}).status_code == 400
        assert not known_hosts.exists()
        assert client.post('/api/bex5/host-key/confirm', json=confirmation).status_code == 200
        assert known_hosts.exists()
        original = known_hosts.read_bytes()
        assert client.post('/api/bex5/test-connection').status_code == 202
        assert await_done(service)['status'] == 'completed'
        assert server.authenticated == 1
        assert not service.status().get('host_key')
        server.key = paramiko.RSAKey.generate(2048)
        assert client.post('/api/bex5/test-connection').status_code == 202
        failed = await_done(service)
        assert failed['status'] == 'failed'
        assert not failed.get('host_key')
        assert known_hosts.read_bytes() == original
        assert server.authenticated == 1


def test_confirmation_is_invalid_after_configuration_changes(ssh_app):
    client, service = ssh_app
    with ssh_server() as server:
        configure(client, server)
        confirmation = challenge(client, service)
        configure(client, server)
        assert client.post('/api/bex5/host-key/confirm', json=confirmation).status_code == 400
        assert not (service.paths.bex5 / 'known_hosts').exists()


def test_host_confirmation_rejects_foreign_origin_and_running_or_new_operation(ssh_app):
    client, service = ssh_app
    with ssh_server() as server:
        configure(client, server)
        confirmation = challenge(client, service)
        assert client.post('/api/bex5/host-key/confirm', json=confirmation,
                           headers={'Origin': 'https://attacker.example'}).status_code == 403
        assert client.post('/api/bex5/host-key/confirm', json=confirmation,
                           environ_base={'REMOTE_ADDR': '192.0.2.10'}).status_code == 403
        operation_id = service.reserve(0)
        assert client.post('/api/bex5/host-key/confirm', json=confirmation).status_code == 409
        service.finish(operation_id, 'cancelled')
        assert client.post('/api/bex5/host-key/confirm', json=confirmation).status_code == 400
        assert not (service.paths.bex5 / 'known_hosts').exists()


@pytest.mark.parametrize('kind', ['frontend', 'model', 'full', 'single'])
def test_unknown_host_blocks_every_update_before_remote_commands(ssh_app, monkeypatch, kind):
    client, service = ssh_app
    monkeypatch.setattr(service.engine, '_ssh_exec', lambda *args, **kwargs: pytest.fail('Untrusted server command'))
    with ssh_server() as server:
        configure(client, server)
        payload = {}
        if kind in ('frontend', 'full'):
            payload['dist_zip'] = archive()
        if kind in ('model', 'full'):
            payload['model_zip'] = archive('model.zip')
        endpoint = '/api/bex5/deploy'
        if kind == 'single':
            endpoint += '/single'
            payload = {'files': archive(), 'base_path': '/home/model', 'rel_paths': '["UI2/test.w"]'}
        assert client.post(endpoint, data=payload).status_code == 202
        result = await_done(service)
        assert result['status'] == 'failed'
        assert result.get('host_key'), result
        assert server.authenticated == 0
        assert not list(service.upload_dir.iterdir())
