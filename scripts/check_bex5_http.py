import io
import json
import os
import sys
import tempfile
import threading
import zipfile
from pathlib import Path

import requests
import socketio
from werkzeug.serving import WSGIRequestHandler, make_server


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


def main():
    with tempfile.TemporaryDirectory(prefix='bex5-http-') as home:
        os.environ['DEPLOY_HOME'] = home
        import app as application
        import db
        import deploy_service
        import paramiko
        from bex5.host_keys import UnknownHostKeyError

        service = application.app.extensions['bex5']
        manager = application.app.extensions['bex5_scheduler']
        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        bex5_logs, jar_logs = [], []

        def forbid_ssh(*args, **kwargs):
            raise AssertionError('Real SSH is forbidden')

        def simulated_update(path):
            assert Path(path).is_file()
            service.engine.log('BeX5 isolated HTTP smoke log')
            entered.set()
            assert release.wait(10)

        service.engine._ssh_connect = forbid_ssh
        service.engine.deploy_frontend_only = simulated_update
        server = make_server('127.0.0.1', 0, application.app, threaded=True, request_handler=QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        client = socketio.Client()
        client.on('log', lambda data: bex5_logs.append(data), namespace='/bex5')
        client.on('log', lambda data: jar_logs.append(data), namespace='/')
        client.on('operation_done', lambda data: done.set(), namespace='/bex5')
        http = requests.Session()
        http.trust_env = False
        jar_id = application.deploy_service.reserve_operation('deploy')
        try:
            assert '部署管理平台' in http.get(base, timeout=5).content.decode()
            assert http.get(base + '/api/servers', timeout=5).json() == []
            jar_status = http.get(base + '/api/deploy/status', timeout=5).json()
            assert jar_status['status'] == 'running'
            assert http.get(base + '/api/bex5/scheduled-tasks', timeout=5).json() == []
            assert http.post(base + '/api/bex5/config', json={'host': '192.0.2.20', 'port': 22, 'user': 'tester'}, timeout=5).status_code == 200
            client.connect(base, namespaces=['/', '/bex5'], transports=['polling'])
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w') as archive:
                archive.writestr('dist/index.html', 'mock')
            response = http.post(base + '/api/bex5/deploy', files={'dist_zip': ('dist.zip', stream.getvalue())}, timeout=5)
            assert response.status_code == 202
            assert entered.wait(5)
            assert http.get(base + '/api/bex5/status', timeout=5).json()['status'] == 'running'
            assert http.post(base + '/api/bex5/deploy', files={'dist_zip': ('dist.zip', stream.getvalue())}, timeout=5).status_code == 409
            application.socketio.emit('log', {'message': 'JAR isolated HTTP smoke log'}, namespace='/')
            assert http.post(base + '/api/bex5/cancel', timeout=5).status_code == 200
            assert http.get(base + '/api/bex5/status', timeout=5).json()['status'] == 'running'
            release.set()
            assert done.wait(5)
            assert http.get(base + '/api/bex5/status', timeout=5).json()['status'] == 'cancelled'
            assert http.get(base + '/api/deploy/status', timeout=5).json() == jar_status
            assert not deploy_service.deploy_cancel_flag.is_set()
            assert any('BeX5 isolated' in item['message'] for item in bex5_logs)
            assert all('JAR isolated' not in item['message'] for item in bex5_logs)
            assert jar_logs == [{'message': 'JAR isolated HTTP smoke log'}]
            assert not list(service.upload_dir.iterdir())
            host_key = UnknownHostKeyError('192.0.2.20', paramiko.RSAKey.generate(2048))

            def untrusted_connection():
                raise host_key

            service.engine.test_connection = untrusted_connection
            done.clear()
            assert http.post(base + '/api/bex5/test-connection', timeout=5).status_code == 202
            assert done.wait(5)
            failed = http.get(base + '/api/bex5/status', timeout=5).json()
            assert failed['status'] == 'failed' and failed['host_key'] == host_key.public()
            confirmation = {'operation_id': failed['operation_id'], 'fingerprint': failed['host_key']['fingerprint']}
            assert http.post(base + '/api/bex5/host-key/confirm', json=confirmation, timeout=5).status_code == 200
            assert paramiko.HostKeys(str(service.engine.known_hosts)).check('192.0.2.20', host_key.key)
            assert http.get(base + '/api/bex5/status', timeout=5).json()['host_key'] is None
            assert http.get(base + '/api/deploy/status', timeout=5).json() == jar_status
            result = {'result': 'PASS', 'transport': 'real HTTP and Socket.IO polling', 'namespace_isolation': True, 'duplicate_status': 409, 'cancel_status': 'cancelled', 'jar_state_unchanged': True, 'host_key_confirmation': True, 'temporary_home_cleaned': True}
        finally:
            release.set()
            if client.connected:
                client.disconnect()
            application.deploy_service.release_reservation(jar_id)
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            manager.close()
            service.close()
            if db._conn is not None:
                db._conn.close()
                db._conn = None
            http.close()
    output = ROOT / 'output' / 'bex5-integration' / 'http-result.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
