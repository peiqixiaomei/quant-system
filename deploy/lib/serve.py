"""Minimal production static server with SPA fallback and /api reverse proxy.

Used by deploy/start.ps1 after ``npm run build``.  It is intentionally
dependency-free: only the Python standard library is required.
"""
from __future__ import annotations

import argparse
import http.client
import mimetypes
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


def _parse_target(raw: str) -> tuple[str, int]:
    parts = urlsplit(raw if "://" in raw else f"http://{raw}")
    if not parts.hostname:
        raise ValueError(f"invalid backend target: {raw}")
    return parts.hostname, parts.port or 80


class Handler(BaseHTTPRequestHandler):
    server_version = "quant-deploy/1.0"
    dist: Path
    backend: tuple[str, int]

    def log_message(self, fmt: str, *args: object) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _proxy(self) -> None:
        host, port = self.backend
        body_len = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(body_len) if body_len else None
        path = self.path
        if path == "/api" or path.startswith("/api/"):
            path = path[4:] or "/"
            if not path.startswith("/"):
                path = "/" + path
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in {"host", "connection", "content-length"}
        }
        if body is not None:
            headers["Content-Length"] = str(len(body))
        conn = http.client.HTTPConnection(host, port, timeout=60)
        try:
            conn.request(self.command, path, body=body, headers=headers)
            resp = conn.getresponse()
            payload = resp.read()
            self.send_response(resp.status)
            for key, value in resp.getheaders():
                if key.lower() in {
                    "connection",
                    "transfer-encoding",
                    "content-length",
                    "server",
                    "date",
                }:
                    continue
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)
        except OSError as exc:
            message = f"backend unavailable: {exc}".encode()
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(message)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(message)
        finally:
            conn.close()

    def _send_file(self, path: Path, status: int = 200) -> None:
        try:
            payload = path.read_bytes()
        except OSError:
            self.send_error(404)
            return
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in {"application/javascript", "application/json"}:
            ctype += "; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _serve(self) -> None:
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            self._proxy()
            return
        if path == "/api":
            self._proxy()
            return
        root = self.dist.resolve()
        candidate = (root / path.lstrip("/")).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            self.send_error(403)
            return
        if candidate.is_file():
            self._send_file(candidate)
            return
        index = root / "index.html"
        if index.is_file():
            self._send_file(index)
            return
        self.send_error(404, "web/dist/index.html missing; run npm run build")

    do_GET = _serve
    do_HEAD = _serve
    do_POST = _serve
    do_PUT = _serve
    do_PATCH = _serve
    do_DELETE = _serve
    do_OPTIONS = _serve


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", required=True, help="built web/dist directory")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4173)
    parser.add_argument("--backend", default="http://127.0.0.1:8000")
    parser.add_argument("--stop-file", default="")
    args = parser.parse_args(argv)

    dist = Path(args.dist).resolve()
    if not (dist / "index.html").is_file():
        print(f"missing {dist / 'index.html'}; run npm run build first", file=sys.stderr)
        return 2
    Handler.dist = dist
    Handler.backend = _parse_target(args.backend)
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"serving {dist} on http://{args.host}:{args.port} -> {args.backend}", flush=True)
    if args.stop_file:
        stop_file = Path(args.stop_file)

        def watch_stop() -> None:
            while not stop_file.exists():
                time.sleep(0.5)
            httpd.shutdown()
            time.sleep(1)
            os._exit(0)

        threading.Thread(target=watch_stop, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
