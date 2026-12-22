import json
import time

import pytest

from app.link import (Backoff, Link, LineFramer, encode, parse_line, parse_target, summarize)
from tools.fake_pi import FakePi, Sim


# --- framing -----------------------------------------------------------------

def test_lines_split_across_chunks():
    f = LineFramer()
    assert f.feed(b'{"a":') == []
    assert f.feed(b'1}\n{"b"') == [b'{"a":1}']
    assert f.feed(b':2}\r\n\n  \n{"c":3}\n') == [b'{"b":2}', b'{"c":3}']


def test_long_line_is_dropped_and_the_next_line_survives():
    f = LineFramer(max_line=100)
    assert f.feed(b"x" * 60) == []
    assert f.feed(b"x" * 60) == []          # now over the limit: discarding
    assert f.feed(b"x" * 500) == []
    assert f.feed(b'xx\n{"ok":1}\n') == [b'{"ok":1}']
    assert f.feed(b"y" * 150 + b'\n{"ok":2}\n') == [b'{"ok":2}']
    assert f.too_long == 2


def test_parse_line_rejects_junk():
    assert parse_line(b'{"a":1}') == {"a": 1}
    assert parse_line(b"\xc8\x0c\x14\xff\xfe") is None   # raw CRSF
    assert parse_line(b"[1,2]") is None
    assert parse_line(b'"text"') is None
    assert parse_line(b'{"a":') is None
    assert parse_line('{"t":"°"}'.encode()) == {"t": "°"}
    assert parse_line(b'\xc8\x0c\x14\x01\x02{"ev":"hello"}') == {"ev": "hello"}  # CRSF tail glued on


def test_backoff_grows_caps_and_resets():
    b = Backoff(0.5, 2, 3)
    assert [b.next() for _ in range(5)] == [0.5, 1.0, 2.0, 3, 3]
    b.reset()
    assert b.next() == 0.5


@pytest.mark.parametrize("target, expected", [
    ("auto", ("auto", "ELRS-GS")),
    (None, ("auto", "ELRS-GS")),
    ("tcp://127.0.0.1:5761", ("tcp", ("127.0.0.1", 5761))),
    ("b8:27:eb:12:34:56", ("bt", ("B8:27:EB:12:34:56", 1))),
    ("bt://B827EB123456", ("bt", ("B8:27:EB:12:34:56", 1))),
    ("bt://ELRS-GS", ("auto", "ELRS-GS")),
    ("com7", ("serial", "COM7")),
    ("/dev/rfcomm0", ("serial", "/dev/rfcomm0")),
])
def test_parse_target(target, expected):
    assert parse_target(target) == expected


@pytest.mark.parametrize("bad", ["tcp://nohost", "tcp://:5761", "B8:27:EB:12:34", "bluetooth", "bt://"])
def test_parse_target_rejects(bad):
    with pytest.raises(ValueError):
        parse_target(bad)


def test_summarize_tolerates_missing_groups():
    assert summarize({"up": 1}).startswith("status")
    assert summarize({"ev": "trk", "text": "NORTH set", "level": "info"}) == "[trk info] NORTH set"


# --- against fake_pi ----------------------------------------------------------

class Recorder:
    def __init__(self):
        self.msgs, self.states = [], []

    def on_message(self, m):
        self.msgs.append(m)

    def on_state(self, s, d):
        self.states.append((s, d))

    def statuses(self):
        return [m for m in self.msgs if "trk" in m and "ev" not in m]

    def events(self, ev):
        return [m for m in self.msgs if m.get("ev") == ev]


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def pi():
    p = FakePi(port=0, rate=20, sim=Sim(gps_delay=0, takeoff=1000)).start()
    yield p
    p.stop()


def make_link(port, rec, **kw):
    kw.setdefault("backoff", Backoff(0.05, 2, 0.3))
    return Link(f"tcp://127.0.0.1:{port}", rec.on_message, rec.on_state, **kw).start()


def test_hello_then_events_then_status(pi):
    rec = Recorder()
    link = make_link(pi.port, rec)
    try:
        assert link.wait_connected(5)
        assert wait_for(lambda: len(rec.statuses()) >= 3)
        assert pi.received[0] == {"cmd": "hello", "app": "desktop", "v": 1}
        assert rec.msgs[0]["ev"] == "hello"
        assert rec.events("trk_hello")[0]["plates"] == ["elrs", "gopro", "universal"]
        st = rec.statuses()[-1]
        for key in ("up", "ppm", "mod", "link", "bat", "gps", "att", "fm", "trk", "ver"):
            assert key in st
        assert link.stats["junk"] >= 0 and link.state == "connected"
    finally:
        link.stop()


def test_set_home_from_the_map_reaches_the_tracker(pi):
    rec = Recorder()
    link = make_link(pi.port, rec)
    try:
        assert link.wait_connected(5)
        assert link.send({"cmd": "trk", "op": "set_home", "lat": 47.4, "lon": 8.55, "alt": 421})
        assert wait_for(lambda: any((s["trk"]["home"] or {}).get("lat") == 47.4 for s in rec.statuses()))
        assert any("HOME set from the map" in e["text"] for e in rec.events("trk"))
        assert {"cmd": "trk", "op": "set_home", "lat": 47.4, "lon": 8.55, "alt": 421} in pi.received
    finally:
        link.stop()


def test_commands_while_disconnected_are_dropped_not_replayed():
    rec = Recorder()
    p = FakePi(port=0, rate=20, sim=Sim(gps_delay=0)).start()
    port = p.port
    p.stop()                               # nothing listening yet
    link = make_link(port, rec)
    try:
        assert not link.send({"cmd": "trk", "op": "jog", "pan": 10, "tilt": 0})
        assert any("not sent" in m["text"] for m in rec.events("link"))
        p = FakePi(port=port, rate=20, sim=Sim(gps_delay=0)).start()
        assert link.wait_connected(5)
        assert wait_for(lambda: len(rec.statuses()) >= 3)
        assert [c for c in p.received if c.get("cmd") == "trk"] == []
    finally:
        link.stop()
        p.stop()


def test_queued_command_from_an_old_session_is_not_sent(pi):
    rec = Recorder()
    link = make_link(pi.port, rec)
    try:
        assert link.wait_connected(5)
        link._q.put((link._session - 1, encode({"cmd": "trk", "op": "north"}), None))   # left over from before
        link.send({"cmd": "trk", "op": "plate", "plate": "gopro"})
        assert wait_for(lambda: any(c.get("op") == "plate" for c in pi.received))
        time.sleep(0.2)
        assert not any(c.get("op") == "north" for c in pi.received)
        assert link.stats["tx_dropped"] == 1
    finally:
        link.stop()


def test_reconnects_after_the_pi_goes_away_and_comes_back():
    rec = Recorder()
    p = FakePi(port=0, rate=20, sim=Sim(gps_delay=0)).start()
    port = p.port
    link = make_link(port, rec)
    try:
        assert link.wait_connected(5)
        p.drop_clients()                   # the connection drops...
        assert wait_for(lambda: link.stats["connects"] >= 2)   # ...and comes back
        p.stop()                           # the Pi is off for a while
        assert wait_for(lambda: not link.connected)
        assert wait_for(lambda: sum(1 for s, _ in rec.states if s == "waiting") >= 3)
        p = FakePi(port=port, rate=20, sim=Sim(gps_delay=0)).start()   # and back on
        assert wait_for(lambda: link.stats["connects"] >= 3, timeout=8)
        assert sum(1 for c in p.received if c.get("cmd") == "hello") == 1
        assert any("Link lost" in m["text"] for m in rec.events("link"))
    finally:
        link.stop()
        p.stop()


def test_a_silent_link_is_dropped_and_retried(pi):
    rec = Recorder()
    link = make_link(pi.port, rec, stale_s=0.5)
    try:
        assert link.wait_connected(5)
        pi.mute = True
        assert wait_for(lambda: any("no data" in d for s, d in rec.states if s == "waiting"))
        pi.mute = False
        assert wait_for(lambda: link.stats["connects"] >= 2)
    finally:
        link.stop()


def test_no_answer_to_hello_gives_up_and_retries(pi):
    pi.mute = True                          # e.g. a COM port that isn't the Pi
    rec = Recorder()
    link = make_link(pi.port, rec, hello_timeout_s=0.4)
    try:
        assert wait_for(lambda: any("no answer to hello" in d for s, d in rec.states))
        assert not link.connected
    finally:
        link.stop()


def test_raw_crsf_before_hello_counts_as_junk_not_messages(pi):
    import socket
    s = socket.create_connection(("127.0.0.1", pi.port))
    s.settimeout(1)
    data = s.recv(64)
    s.close()
    assert data.startswith(b"\xc8")
    rec = Recorder()
    link = make_link(pi.port, rec)
    try:
        assert link.wait_connected(5)
        assert all(isinstance(m, dict) for m in rec.msgs)
    finally:
        link.stop()


def test_cli_prints_status(pi, capsys):
    from app.link import main
    assert main([f"tcp://127.0.0.1:{pi.port}", "--seconds", "1.5", "--every", "5",
                 "--send", json.dumps({"cmd": "trk", "op": "north"})]) == 0
    out = capsys.readouterr().out
    assert "-- connected: tcp 127.0.0.1" in out
    assert "status  LQ 100" in out
    assert "[trk info] NORTH set" in out
