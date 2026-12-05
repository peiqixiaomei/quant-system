from __future__ import annotations

import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

import serve  # noqa: E402


class _Backend(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        payload = f"backend:{self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:
        pass


def _start(server: ThreadingHTTPServer) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


def test_spa_fallback_and_api_proxy(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>spa</html>", encoding="utf-8")
    (dist / "asset.txt").write_text("asset", encoding="utf-8")

    backend = ThreadingHTTPServer(("127.0.0.1", 0), _Backend)
    _start(backend)
    serve.Handler.dist = dist
    serve.Handler.backend = ("127.0.0.1", backend.server_port)
    frontend = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    _start(frontend)
    base = f"http://127.0.0.1:{frontend.server_port}"
    try:
        assert b"spa" in urlopen(f"{base}/signals").read()
        assert b"asset" in urlopen(f"{base}/asset.txt").read()
        assert urlopen(f"{base}/api/health?x=1").read() == b"backend:/health?x=1"
    finally:
        frontend.shutdown()
        backend.shutdown()
