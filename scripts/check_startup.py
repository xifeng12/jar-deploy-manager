"""Check both local entry points with a busy port and a recording browser launcher."""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]


def check_reopen(env, process, opened, url):
    opened.unlink(missing_ok=True)
    # A second invocation must use the first process's port, even with different settings.
    env = dict(env, DEPLOY_PORT="0")
    for flag in ("--no-browser", "--open-browser"):
        subprocess.run(["./start.sh", flag], cwd=ROOT, env=env, check=True, timeout=5)
        if flag == "--no-browser":
            assert not opened.exists()
    deadline = time.monotonic() + 3
    while not (opened.exists() and opened.stat().st_size) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert process.poll() is None
    assert opened.read_text().strip() == f"{process.pid} {url}"
    print("Reopened existing PID", process.pid, url)


def check(command, preferred, busy, no_browser=False):
    with tempfile.TemporaryDirectory() as home:
        directory = Path(home)
        opened = directory / "browser-url"
        for name in ("rundll32.exe", "xdg-open"):
            launcher = directory / name
            launcher.write_text('#!/bin/sh\nfor url do :; done\necho "$PPID $url" > "$DEPLOY_HOME/browser-url"\n')
            launcher.chmod(0o700)
        env = dict(os.environ, DEPLOY_HOME=home, PATH=home + os.pathsep + os.environ["PATH"],
                   BROWSER=f"{directory}/xdg-open %s")
        env.pop("DEPLOY_PUBLIC_PORT", None)
        env.pop("DEPLOY_PORT", None)
        if preferred != 18527:
            env["DEPLOY_PORT"] = str(preferred)
        args = command + (["--no-browser"] if no_browser else [])
        log = directory / "startup.log"
        with log.open("w") as output, subprocess.Popen(
            args, cwd=ROOT, env=env, stdout=output, stderr=output
        ) as process:
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline and process.poll() is None:
                    lines = log.read_text().splitlines()
                    urls = [line.split()[-1] for line in lines if line.startswith("部署管理平台 http://")]
                    if urls and (no_browser or opened.exists() and opened.stat().st_size):
                        break
                    time.sleep(0.05)
                else:
                    raise AssertionError(log.read_text())
                url, = urls
                assert url.startswith("http://127.0.0.1:")
                assert (int(url.rsplit(":", 1)[1]) != preferred) == busy, url
                client = build_opener(ProxyHandler({}))
                for path in ("/", "/api/health", "/api/bex5/status", "/socket.io/?EIO=4&transport=polling"):
                    req = Request(url + path, headers={"Origin": url})
                    with client.open(req, timeout=3) as response:
                        assert response.status == 200 and response.read()
                if no_browser:
                    assert not opened.exists()
                else:
                    assert opened.read_text().split()[-1] == url
                if command == ["./start.sh"]:
                    check_reopen(env, process, opened, url)
                print(args, preferred, "busy" if busy else "free", "->", url, "OK")
            finally:
                process.terminate()


if __name__ == "__main__":
    for entry in (["./start.sh"], [sys.executable, "app.py"]):
        with socket.socket() as occupied:
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                occupied.bind(("127.0.0.1", 18527))
            except OSError:
                occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            port = occupied.getsockname()[1]
            check(entry, port, busy=True)
            check(entry, port, busy=True, no_browser=True)
        check(entry, port, busy=False)
