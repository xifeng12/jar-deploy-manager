"""Run the existing SSH and scheduling application behind the Rust HTTP server."""

import os
import sys
from hmac import compare_digest
from pathlib import Path

from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import app  # noqa: E402


def main():
    token = os.environ.pop("DEPLOY_WORKER_TOKEN").encode("ascii")
    application = app.wsgi_app

    def authenticated(environ, start_response):
        supplied = environ.get("HTTP_X_DEPLOY_WORKER_TOKEN", "").encode("latin1")
        if not compare_digest(supplied, token):
            start_response("403 Forbidden", [("Content-Length", "0")])
            return []
        return application(environ, start_response)

    app.wsgi_app = authenticated
    server = make_server("127.0.0.1", 0, app, threaded=True)
    print(f"DEPLOY_WORKER_READY={server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
