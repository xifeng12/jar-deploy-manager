import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bex5 import engine


@contextmanager
def http_endpoint(status):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.path)
            body = b'cache cleared' if status == 200 else b'service unavailable'
            self.send_response(status)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', received
    finally:
        server.shutdown()
        server.server_close()
        worker.join(3)
        assert not worker.is_alive()


@pytest.mark.parametrize('proxy_mode', ['unavailable', 'available', 'absent'])
@pytest.mark.parametrize('http_status', [200, 503])
def test_cache_request_reaches_target_directly_and_keeps_http_errors(monkeypatch, proxy_mode, http_status):
    with http_endpoint(http_status) as (target, received), http_endpoint(502) as (proxy, proxied), socket.socket() as unavailable:
        unavailable.bind(('127.0.0.1', 0))
        proxy_url = f'http://127.0.0.1:{unavailable.getsockname()[1]}' if proxy_mode == 'unavailable' else proxy
        for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
            monkeypatch.setenv(name, proxy_url)
        monkeypatch.setenv('NO_PROXY', '')
        monkeypatch.setenv('no_proxy', '')
        if proxy_mode == 'absent':
            monkeypatch.setattr(engine.requests.sessions, 'get_environ_proxies', lambda *args, **kwargs: {})
        route = '/x5/UI2/clearCache?ui=/UI2'
        monkeypatch.setattr(engine, 'CLEAR_CACHE_URL', target + route)
        service = engine.BeX5DeployService(None)
        logs = []
        monkeypatch.setattr(service, 'log', lambda message, level='info': logs.append((message, level)))
        if http_status == 200:
            service._clear_cache()
            assert any('清缓存 HTTP 200' in message for message, _ in logs)
        else:
            with pytest.raises(RuntimeError, match='清缓存失败.*503'):
                service._clear_cache()
            assert not any('✓ 清缓存' in message for message, _ in logs)
        assert received == [route]
        assert proxied == []
