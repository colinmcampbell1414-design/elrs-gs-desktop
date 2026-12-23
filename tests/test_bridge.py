"""The whole backend: fake_pi <-TCP-> Link -> Backend -> Bridge <-WebSocket-> a test client."""
import http.client
import json
import time

import pytest

from app import ws as wslib
from app.backend import Backend
from app.bridge import Bridge
from app.link import Backoff, Link
from app.main import resource_dir
from tools.fake_pi import FakePi, Sim
from tests.test_tiles import FakeFetch


def fast_link(target, on_message, on_state):
    return Link(target, on_message, on_state, backoff=Backoff(0.05, 2, 0.3))


class Client:
    def __init__(self, port, **kw):
        self.ws = wslib.connect("127.0.0.1", port, **kw)
        self.ws.sock.settimeout(5)
        self.msgs = []
        self.cursor = 0     # until() only looks at messages after the last match

    def send(self, obj):
        self.ws.send(json.dumps(obj))

    def until(self, pred, timeout=5.0):
        """The next message (after the last match) for which pred(msg) is true."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.cursor == len(self.msgs):
                self.msgs.append(json.loads(self.ws.recv()))
            m = self.msgs[self.cursor]
            self.cursor += 1
            if pred(m):
                return m
        raise AssertionError("timed out")

    def close(self):
        self.ws.close()


@pytest.fixture
def stack(tmp_path):
    pi = FakePi(port=0, rate=20, sim=Sim(gps_delay=0, takeoff=0)).start()
    backend = Backend(tmp_path, target=f"tcp://127.0.0.1:{pi.port}", link_factory=fast_link,
                      tile_fetch=FakeFetch()).start()
    bridge = Bridge(backend, resource_dir() / "ui", port=0).start()
    yield pi, backend, bridge
    backend.shutdown()
    bridge.stop()
    pi.stop()


def is_status(m):
    return "trk" in m and "ev" not in m and "app_ev" not in m


def get(bridge, path, host=None):
    c = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=5)
    c.request("GET", path, headers={"Host": host or f"127.0.0.1:{bridge.port}"})
    r = c.getresponse()
    return r.status, r.getheader("Content-Type"), r.read()


def test_snapshot_then_live_status_and_commands(stack):
    pi, backend, bridge = stack
    c = Client(bridge.port, origin=f"http://127.0.0.1:{bridge.port}")
    try:
        snap = c.until(lambda m: m.get("app_ev") == "snapshot")
        assert snap["settings"]["target"].startswith("tcp://") and snap["replay"] is None
        c.until(is_status)
        assert backend.link_info["state"] == "connected"
        c.send({"cmd": "trk", "op": "north"})
        ev = c.until(lambda m: m.get("ev") == "trk")
        assert "NORTH set" in ev["text"] and isinstance(ev["t"], float)
        c.until(lambda m: is_status(m) and m["trk"]["north"])
        assert {"cmd": "trk", "op": "north"} in pi.received
        c.send({"app": "nope"})
        assert c.until(lambda m: m.get("ev") == "app")["level"] == "error"
    finally:
        c.close()


def test_a_second_client_gets_the_state_so_far(stack):
    pi, backend, bridge = stack
    a = Client(bridge.port)
    a.until(is_status)
    a.send({"cmd": "trk", "op": "set_home", "lat": 47.4, "lon": 8.55})
    a.until(lambda m: m.get("ev") == "trk")
    a.until(lambda m: is_status(m) and m["trk"]["home"])
    b = Client(bridge.port)
    try:
        snap = b.until(lambda m: m.get("app_ev") == "snapshot")
        assert [n["ev"] for n in snap["named"]] == ["hello", "trk_hello", "modes"]
        assert any("HOME set" in e["text"] for e in snap["events"])
        assert snap["status"]["trk"]["home"]["lat"] == 47.4 and len(snap["track"]) > 0
    finally:
        a.close()
        b.close()


def test_other_websites_cannot_connect(stack):
    _, _, bridge = stack
    with pytest.raises(ConnectionError, match="403"):
        wslib.connect("127.0.0.1", bridge.port, origin="https://evil.example")
    with pytest.raises(ConnectionError, match="403"):       # DNS rebinding: wrong Host
        wslib.connect("127.0.0.1", bridge.port, host_header=f"evil.example:{bridge.port}")
    assert get(bridge, "/", host="evil.example")[0] == 403


def test_serves_ui_and_tiles_safely(stack):
    _, backend, bridge = stack
    status, ctype, body = get(bridge, "/")
    assert status == 200 and ctype.startswith("text/html") and b"app.js" in body
    assert get(bridge, "/app.js")[1].startswith("application/javascript")
    assert get(bridge, "/vendor/leaflet/leaflet.js")[0] == 200
    assert get(bridge, "/../app/backend.py")[0] == 404
    assert get(bridge, "/%2e%2e/app/backend.py")[0] == 404
    status, ctype, body = get(bridge, "/tiles/esri/16/34325/22949")
    assert status == 200 and ctype == "image/jpeg" and body.startswith(b"\xff\xd8")
    assert get(bridge, "/tiles/esri/3/9/1")[0] == 404          # x out of range
    assert get(bridge, "/tiles/nope/3/1/1")[0] == 404


def test_record_replay_export(stack):
    pi, backend, bridge = stack
    c = Client(bridge.port)
    try:
        c.until(is_status)
        c.send({"cmd": "trk", "op": "north"})
        time.sleep(1.5)
        c.send({"app": "sessions"})
        sess = c.until(lambda m: m.get("app_ev") == "sessions")
        [item] = sess["items"]
        assert sess["recording"]["enabled"] and sess["recording"]["file"] == item["name"]

        c.send({"app": "replay", "file": item["name"], "speed": 10})
        snap = c.until(lambda m: m.get("app_ev") == "snapshot" and m["replay"])
        assert snap["replay"]["file"] == item["name"]
        c.send({"cmd": "trk", "op": "auto"})                      # refused while replaying
        assert "Replaying" in c.until(lambda m: m.get("ev") == "app")["text"]
        c.until(lambda m: m.get("app_ev") == "replay" and m["replay"]["state"] == "ended", timeout=8)
        c.send({"app": "replay_ctl", "op": "seek", "value": 0.5})
        c.until(lambda m: m.get("app_ev") == "snapshot" and m["replay"] and m["replay"]["pos"] == 0.5)
        c.send({"app": "replay_ctl", "op": "stop"})
        live = c.until(lambda m: m.get("app_ev") == "snapshot" and m["replay"] is None)
        assert live["status"]["trk"]["north"]

        c.send({"app": "export", "file": item["name"], "fmt": "kml"})
        ex = c.until(lambda m: m.get("app_ev") == "exported")
        assert ex["name"].endswith(".kml") and (backend.sessions_dir / ex["name"]).is_file()
        c.send({"app": "export", "file": "../settings.json", "fmt": "csv"})
        assert "bad file name" in c.until(lambda m: m.get("ev") == "app" and m["level"] == "error")["text"]
    finally:
        c.close()


def test_settings_and_reconnect_to_another_target(stack, tmp_path):
    pi, backend, bridge = stack
    c = Client(bridge.port)
    try:
        c.send({"app": "settings", "set": {"recording": False, "map_source": "osm"}})
        s = c.until(lambda m: m.get("app_ev") == "settings")
        assert s["settings"]["map_source"] == "osm" and not s["recording"]["enabled"]
        assert json.loads((tmp_path / "settings.json").read_text())["map_source"] == "osm"
        c.send({"app": "settings", "set": {"map_source": "google"}})
        assert "bad setting" in c.until(lambda m: m.get("ev") == "app")["text"]

        other = FakePi(port=0, rate=20, sim=Sim(gps_delay=0)).start()
        try:
            c.send({"app": "connect", "target": f"tcp://127.0.0.1:{other.port}"})
            c.until(lambda m: m.get("app_ev") == "link" and m["state"] == "connected"
                    and m["target"].endswith(str(other.port)))
            assert any(x.get("cmd") == "hello" for x in other.received)
        finally:
            other.stop()
    finally:
        c.close()


def test_tile_estimate_and_download(stack):
    _, backend, bridge = stack
    c = Client(bridge.port)
    try:
        area = {"src": "esri", "bbox": [47.395, 8.540, 47.401, 8.552], "zmin": 15, "zmax": 16}
        c.send({"app": "tiles_estimate", **area})
        est = c.until(lambda m: m.get("app_ev") == "tiles_estimate")
        assert est["ok"] and est["cached"] == 0 and est["total"] > 4
        c.send({"app": "tiles_download", **area})
        done = c.until(lambda m: m.get("app_ev") == "tiles" and m["state"] == "done", timeout=15)
        assert done["fetched"] == est["total"]
        c.send({"app": "tiles_estimate", **{**area, "src": "osm"}})
        assert not c.until(lambda m: m.get("app_ev") == "tiles_estimate" and m["src"] == "osm")["ok"]
    finally:
        c.close()


def test_second_copy_cannot_take_the_port(stack):
    _, backend, bridge = stack
    with pytest.raises(OSError):
        Bridge(backend, resource_dir() / "ui", port=bridge.port).start()


def test_motor_test_runs_and_stops(stack):
    pi, backend, bridge = stack
    c = Client(bridge.port, origin=f"http://127.0.0.1:{bridge.port}")
    try:
        c.until(is_status)
        c.send({"app": "motor_test", "pattern": "pan_repeat", "repeats": 1})
        done = c.until(lambda m: m.get("app_ev") == "motor" and m["motor"]["state"] != "running", timeout=15)
        assert done["motor"]["state"] == "done" and done["motor"]["reached"] == 3, done
        assert [(m["pan"], m["tilt"]) for m in pi.received if m.get("op") == "manual"] == [(0, 0), (90, 0), (0, 0)]
        assert "All 3 moves arrived" in c.until(lambda m: m.get("ev") == "app")["text"]

        c.send({"app": "motor_test", "pattern": "pan_sweep", "repeats": 5})
        c.until(lambda m: m.get("app_ev") == "motor" and m["motor"]["state"] == "running")
        c.send({"cmd": "trk", "op": "jog", "pan": 1, "tilt": 0})       # the user takes over
        st = c.until(lambda m: m.get("app_ev") == "motor" and m["motor"]["state"] != "running")
        assert st["motor"]["state"] == "stopped" and "another tracker command" in st["motor"]["note"]

        c.send({"app": "motor_test", "pattern": "bogus"})
        assert "unknown pattern" in c.until(lambda m: m.get("ev") == "app" and m["level"] == "error")["text"]
        n = len(pi.received)
        c.send({"app": "motor_stop"})                                    # holds where it is
        c.until(lambda m: is_status(m))
        time.sleep(0.3)
        assert any(m.get("op") == "manual" for m in pi.received[n:])
    finally:
        c.close()


def test_mission_open_and_upload(stack):
    pi, backend, bridge = stack
    from pathlib import Path
    text = (Path(__file__).parent / "data" / "sample.mission").read_text(encoding="utf-8")
    c = Client(bridge.port, origin=f"http://127.0.0.1:{bridge.port}")
    try:
        c.until(is_status)
        c.send({"app": "mission_upload"})
        assert "open a .mission file first" in c.until(lambda m: m.get("ev") == "app")["text"]
        c.send({"app": "mission_load", "name": "field.mission", "text": text})
        m = c.until(lambda m: m.get("app_ev") == "mission")["mission"]
        assert m["name"] == "field.mission" and m["summary"]["count"] == 4
        c.send({"app": "mission_upload"})
        assert "4 waypoints sent" in c.until(lambda m: m.get("ev") == "app")["text"]
        assert "mission stored, 4 waypoints" in c.until(lambda m: m.get("ev") == "ok")["text"]
        assert pi.mission == m["wps"]
        c2 = Client(bridge.port, origin=f"http://127.0.0.1:{bridge.port}")
        assert c2.until(lambda m: m.get("app_ev") == "snapshot")["mission"]["name"] == "field.mission"
        c2.close()
        c.send({"app": "mission_clear"})
        assert c.until(lambda m: m.get("app_ev") == "mission")["mission"] is None
    finally:
        c.close()
