import socket
import struct
import threading

import pytest

from app.ws import OP_PING, OP_TEXT, Closed, WebSocket, accept_key, encode_frame


def pair():
    a, b = socket.socketpair()
    a.settimeout(5)
    b.settimeout(5)
    server = WebSocket(a.makefile("rb"), a.makefile("wb"), sock=a)
    client = WebSocket(b.makefile("rb"), b.makefile("wb"), client=True, sock=b)
    return server, client


def test_accept_key_from_the_rfc():
    assert accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


@pytest.mark.parametrize("size", [0, 5, 125, 126, 1000, 65535, 65536, 200_000])
def test_round_trip_both_ways(size):
    server, client = pair()
    text = "x" * size
    client.send(text)
    assert server.recv() == text
    server.send(text + "é")
    assert client.recv() == text + "é"


def test_ping_is_answered_and_fragments_join():
    server, client = pair()
    # client sends a ping, then a text message in two fragments (masked, as browsers do)
    raw = client.wfile
    raw.write(encode_frame(OP_PING, b"hi", mask=True))
    first = bytearray(encode_frame(OP_TEXT, b"hel", mask=True))
    first[0] &= 0x7F   # FIN off
    raw.write(bytes(first))
    raw.write(encode_frame(0x0, b"lo", mask=True))
    raw.flush()
    got = {}
    t = threading.Thread(target=lambda: got.setdefault("m", server.recv()))
    t.start()
    t.join(5)
    assert got["m"] == "hello"
    hdr = client.rfile.read(2)
    assert hdr[0] & 0x0F == 0xA and client.rfile.read(2) == b"hi"   # the pong


def test_close_raises_closed_on_both_ends():
    server, client = pair()
    client.close()
    with pytest.raises(Closed):
        server.recv()
    with pytest.raises(Closed):
        server.send("late")


def test_oversized_message_is_refused():
    server, client = pair()
    client.wfile.write(struct.pack("!BBQ", 0x81, 0x80 | 127, 10 << 20) + b"\0\0\0\0")
    client.wfile.flush()
    with pytest.raises(Closed):
        server.recv()
