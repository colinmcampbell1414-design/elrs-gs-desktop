"""Minimal RFC 6455 WebSocket (text messages) for the local bridge, plus a small client for tests."""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MSG = 1 << 20   # 1 MB; UI messages are tiny

OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class Closed(Exception):
    """The WebSocket is closed."""


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def _xor(data: bytes, key: bytes) -> bytes:
    if not data:
        return data
    k = (key * (len(data) // 4 + 1))[: len(data)]
    return (int.from_bytes(data, "big") ^ int.from_bytes(k, "big")).to_bytes(len(data), "big")


def encode_frame(op: int, payload: bytes, mask: bool = False) -> bytes:
    n = len(payload)
    m = 0x80 if mask else 0
    if n < 126:
        hdr = struct.pack("!BB", 0x80 | op, m | n)
    elif n < 65536:
        hdr = struct.pack("!BBH", 0x80 | op, m | 126, n)
    else:
        hdr = struct.pack("!BBQ", 0x80 | op, m | 127, n)
    if mask:
        key = os.urandom(4)
        return hdr + key + _xor(payload, key)
    return hdr + payload


def _read(rfile, n: int) -> bytes:
    data = rfile.read(n) if n else b""
    if data is None or len(data) < n:
        raise Closed()
    return data


class WebSocket:
    """One end of a WebSocket over file-like rfile/wfile. Thread-safe send; recv from one thread."""

    def __init__(self, rfile, wfile, client: bool = False, sock: socket.socket | None = None):
        self.rfile, self.wfile, self.client, self.sock = rfile, wfile, client, sock
        self._wlock = threading.Lock()
        self.closed = False

    def send(self, text: str) -> None:
        self._write(OP_TEXT, text.encode("utf-8"))

    def _write(self, op: int, payload: bytes) -> None:
        with self._wlock:
            if self.closed:
                raise Closed()
            self.wfile.write(encode_frame(op, payload, mask=self.client))
            self.wfile.flush()

    def recv(self) -> str:
        """The next text message. Answers pings; raises Closed when the other end closes."""
        buf = bytearray()
        kind = None
        while True:
            b0, b1 = _read(self.rfile, 2)
            fin, op = b0 & 0x80, b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack("!H", _read(self.rfile, 2))[0]
            elif n == 127:
                n = struct.unpack("!Q", _read(self.rfile, 8))[0]
            if n > MAX_MSG or len(buf) + n > MAX_MSG:
                self.close(1009)
                raise Closed()
            key = _read(self.rfile, 4) if b1 & 0x80 else None
            payload = _read(self.rfile, n)
            if key:
                payload = _xor(payload, key)
            if op == OP_CLOSE:
                self.close()
                raise Closed()
            if op == OP_PING:
                self._write(OP_PONG, payload)
                continue
            if op == OP_PONG:
                continue
            if op in (OP_TEXT, OP_BIN):
                kind, buf = op, bytearray(payload)
            elif op == OP_CONT:
                buf += payload
            if fin and kind is not None:
                if kind == OP_TEXT:
                    return buf.decode("utf-8", "replace")
                kind, buf = None, bytearray()   # binary messages are ignored

    def close(self, code: int = 1000) -> None:
        with self._wlock:
            if self.closed:
                return
            self.closed = True
            try:
                self.wfile.write(encode_frame(OP_CLOSE, struct.pack("!H", code), mask=self.client))
                self.wfile.flush()
            except OSError:
                pass
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass


def connect(host: str, port: int, path: str = "/ws", origin: str | None = None,
            timeout: float = 5.0, host_header: str | None = None) -> WebSocket:
    """Client side, for tests and tools."""
    s = socket.create_connection((host, port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    lines = [f"GET {path} HTTP/1.1", f"Host: {host_header or f'{host}:{port}'}", "Upgrade: websocket",
             "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
    if origin:
        lines.append(f"Origin: {origin}")
    s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    rfile = s.makefile("rb")
    status = rfile.readline().decode("latin-1")
    headers = {}
    while True:
        line = rfile.readline().decode("latin-1").strip()
        if not line:
            break
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    if " 101 " not in status or headers.get("sec-websocket-accept") != accept_key(key):
        s.close()
        raise ConnectionError(f"WebSocket handshake failed: {status.strip()}")
    return WebSocket(rfile, s.makefile("wb"), client=True, sock=s)
