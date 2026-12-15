"""Local web server on 127.0.0.1: serves the UI and map tiles, and /ws to the backend.

Only this PC can reach it, and only pages served by it can open /ws: the Host and
Origin checks stop another website open in a browser from sending tracker commands.
"""
from __future__ import annotations

import os
import re
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.tiles import SOURCES
from app.ws import WebSocket, accept_key

DEFAULT_PORT = 47615
TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
         ".ico": "image/x-icon", ".json": "application/json", ".jpg": "image/jpeg"}
_TILE = re.compile(r"^/tiles/([a-z]+)/(\d{1,2})/(\d{1,7})/(\d{1,7})$")


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"   # on Windows SO_REUSEADDR would let two apps share the port

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Bridge:
    def __init__(self, backend, ui_dir: Path, host: str = "127.0.0.1", port: int = DEFAULT_PORT):
        self.backend, self.ui_dir, self.host, self.port = backend, Path(ui_dir).resolve(), host, port
        self.allowed_hosts: set[str] = set()
        self.allowed_origins: set[str] = set()
        self.httpd: _Server | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def start(self) -> "Bridge":
        """Raises OSError if the port is taken (another copy of the app is running)."""
        self.httpd = _Server((self.host, self.port), _make_handler(self))
        self.port = self.httpd.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}
        threading.Thread(target=self.httpd.serve_forever, name="bridge", daemon=True).start()
        return self

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()


def _make_handler(bridge: Bridge):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "ELRS-GS"

        def log_message(self, *args):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8", cache: str = "no-cache"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if self.headers.get("Host", "") not in bridge.allowed_hosts:
                return self._send(403, b"forbidden")
            path = urllib.parse.urlsplit(self.path).path
            if path == "/ws":
                return self._ws()
            if path.startswith("/tiles/"):
                return self._tile(path)
            return self._file("/index.html" if path == "/" else path)

        def _file(self, path: str):
            try:
                p = (bridge.ui_dir / urllib.parse.unquote(path).lstrip("/")).resolve()
            except (OSError, ValueError):
                return self._send(404, b"not found")
            if bridge.ui_dir not in p.parents or not p.is_file():
                return self._send(404, b"not found")
            self._send(200, p.read_bytes(), TYPES.get(p.suffix.lower(), "application/octet-stream"))

        def _tile(self, path: str):
            m = _TILE.match(path)
            if not m or m.group(1) not in SOURCES:
                return self._send(404, b"not found")
            src, z, x, y = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))
            n = 2 ** z
            if z > SOURCES[src]["max_zoom"] or x >= n or y >= n:
                return self._send(404, b"not found")
            data = bridge.backend.tiles.get(src, z, x, y)
            if data is None:
                return self._send(404, b"no tile (offline?)", cache="no-store")
            ctype = "image/png" if SOURCES[src]["ext"] == "png" else "image/jpeg"
            self._send(200, data, ctype, cache="max-age=86400")

        def _ws(self):
            origin = self.headers.get("Origin")
            if origin is not None and origin not in bridge.allowed_origins:
                return self._send(403, b"forbidden origin")
            key = self.headers.get("Sec-WebSocket-Key")
            if self.headers.get("Upgrade", "").lower() != "websocket" or not key:
                return self._send(400, b"websocket only")
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept_key(key))
            self.end_headers()
            self.wfile.flush()
            self.close_connection = True
            bridge.backend.serve(WebSocket(self.rfile, self.wfile))

    return Handler
