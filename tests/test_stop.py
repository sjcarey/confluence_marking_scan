"""Stopping the program from outside."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from make import HARMLESS, image, pdf

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
TOKEN = "synthetic-token-123"


@pytest.fixture
def stuck_server():
    """Sends one file completely, and stops in the middle of the second one."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.partition("?")[0]
            if path.startswith("/file/"):
                stuck = path == "/file/2"
                self.send_response(200)
                self.send_header("Content-Length", str(3_000_000 if stuck else 5))
                self.end_headers()
                self.wfile.write(b"x" * (2_000_000 if stuck else 5))
                self.wfile.flush()
                if stuck:
                    done.wait(20)
                return
            answer = {"username": "tester"} if path.endswith("/current") else {"results": []}
            if path == "/rest/api/content" and "type=page" in self.path:
                answer = {"results": [{"id": "1", "title": "Home"}]}
            elif path.endswith("/child/attachment"):
                answer = {"results": [
                    {"id": f"att{n}", "title": f"{n}.bin", "version": {"number": 1},
                     "_links": {"download": f"/file/{n}"}} for n in (1, 2)]}
            body = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    done = threading.Event()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    done.set()
    httpd.shutdown()
    httpd.server_close()


def start(*arguments, before=()):
    return subprocess.Popen(
        [*before, sys.executable, "-m", "confluence_marking_scan", *map(str, arguments)],
        env={**os.environ, "CONFLUENCE_TOKEN": TOKEN, "NO_PROXY": "*"},
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)


def wait_for(condition):
    end = time.monotonic() + 15
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.02)


@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_stopped_download_cleans_up(stuck_server, tmp_path, name):
    folder = tmp_path / "out"
    process = start("download", stuck_server, "TEST", folder)
    wait_for(lambda: list(folder.rglob("att2*.part")))
    process.send_signal(getattr(signal, name))
    _, errors = process.communicate(timeout=15)
    assert process.returncode == 130 and "Interrupted" in errors and "Traceback" not in errors
    assert not list(folder.rglob("*.part"))
    manifest = (folder / "manifest.csv").read_text()
    assert "att1" in manifest and "att2" not in manifest
    assert json.loads((folder / "download_status.json").read_text())["complete"] is False


def test_nohup_still_works(stuck_server, tmp_path):
    folder = tmp_path / "out"
    process = start("download", stuck_server, "TEST", folder, before=["nohup"])
    wait_for(lambda: list(folder.rglob("att2*.part")))
    process.send_signal(signal.SIGHUP)
    time.sleep(0.5)
    assert process.poll() is None
    process.terminate()
    process.communicate(timeout=15)
    assert process.returncode == 130


def test_stopped_scan_leaves_no_processes(tmp_path):
    folder, temporary = tmp_path / "f", tmp_path / "t"
    folder.mkdir()
    temporary.mkdir()
    program = tmp_path / "tesseract"
    program.write_text(f"#!/bin/sh\necho $$ >> {tmp_path}/started\nexec sleep 30\n")
    program.chmod(0o700)
    (folder / "a.pdf").write_bytes(pdf(""))
    (folder / "b.png").write_bytes(image(HARMLESS))
    started = tmp_path / "started"
    process = start("scan", folder, "-o", tmp_path / "r.csv", "--tesseract", program,
                    "--temp-dir", temporary)
    wait_for(lambda: started.exists() and started.read_text().strip())
    process.terminate()
    process.communicate(timeout=15)
    assert process.returncode == 130 and not list(temporary.iterdir())
    time.sleep(0.2)
    for number in started.read_text().split():
        state = subprocess.run(["ps", "-o", "stat=", "-p", number], capture_output=True, text=True)
        assert state.stdout.strip()[:1] in ("", "Z")  # gone, or dead and not yet cleared away
