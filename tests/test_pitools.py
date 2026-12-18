"""Wi-Fi hotspot (fake Pi), Update Pi / diag.txt (SSH faked with a local folder), end to end through the bridge."""
import base64
import time

import pytest

from app.pitools import INSTALL_CMD, FakePiTools, check_host, check_rel_path
from tests.test_bridge import Client, fast_link, is_status
from tests.test_fake_pi import make, texts
from tools.fake_pi import FakePi, Sim


def test_hotspot_on_off_armed_and_auto_off():
    sim, clock = make()
    assert sim.status()["wifi"] == {"on": False, "mode": "hotspot", "connected": False, "ssid": None, "ip": None,
                                    "clients": 0, "auto_off_s": None}
    ev = sim.wifi_op({"on": True})[0]
    assert ev["ev"] == "wifi" and ev["level"] == "warn" and ev["ip"] == "192.168.4.1" and '"ELRS-GS"' in ev["text"]
    clock.t = 1
    assert sim.status()["wifi"]["on"] and not sim.status()["wifi"]["connected"]
    clock.t = 10
    w = sim.status()["wifi"]
    assert w["connected"] and w["ssid"] == "ELRS-GS" and w["clients"] == 1 and w["auto_off_s"] == 1790
    assert sim.wifi_op({"on": False})[0]["text"] == "Wi-Fi off (from the app)"
    sim.armed = True
    assert sim.wifi_op({"on": True})[0] == {"ev": "wifi", "on": False, "text": "Wi-Fi not turned on: the plane is armed", "level": "error"}
    assert sim.status()["ppm"]["ch"][4] == 1800
    sim.armed = False
    sim.wifi_op({"on": True})
    sim.armed = True
    sim.status()
    assert sim.pending[-1]["text"].startswith("Wi-Fi off (plane armed")
    sim.armed, sim.pending = False, []
    sim.wifi_op({"on": True})
    clock.t += 1801
    assert not sim.status()["wifi"]["on"] and sim.pending[-1]["text"] == "Wi-Fi off (auto-off after 30 min)"


def test_names_are_checked():
    assert check_host(" 192.168.4.1 ") == "192.168.4.1" and check_host("home-pi") == "home-pi"
    for bad in ("-oProxyCommand=x", "a b", "x;rm", ""):
        if bad:
            with pytest.raises(ValueError):
                check_host(bad)
    assert check_rel_path("app\\tracker.py") == "app/tracker.py"
    for bad in ("../x.py", "/etc/passwd", "app/../x.py", "a b.py", "noext"):
        with pytest.raises(ValueError):
            check_rel_path(bad)


def test_fake_update_and_diag(tmp_path):
    lines = []
    pt = FakePiTools(tmp_path / "data", lines.append, tmp_path / "pi")
    st = tmp_path / "stage"
    (st / "app").mkdir(parents=True)
    (st / "app" / "tracker.py").write_text("v2")
    (st / "config.ini").write_text("[wifi]\n")
    dst = tmp_path / "pi" / "boot/firmware/elrs-gs"
    dst.mkdir(parents=True)
    (dst / "app").mkdir()
    (dst / "app" / "web.py").write_text("keep me")
    assert pt.update("192.168.4.1", st)
    assert (dst / "app" / "tracker.py").read_text() == "v2" and (dst / "app" / "web.py").read_text() == "keep me"
    assert pt.restarts == 1 and any(INSTALL_CMD in l for l in lines)
    assert (tmp_path / "data" / "pi-update.log").read_text().count("Update done") == 1
    with pytest.raises(RuntimeError):
        pt.diag("192.168.4.1", tmp_path / "diag.txt")
    (dst / "diag.txt").write_text("all good")
    assert pt.diag("192.168.4.1", tmp_path / "diag.txt") == "all good"


def test_update_through_the_app_and_bluetooth_comes_back(tmp_path):
    from app.backend import Backend
    from app.bridge import Bridge
    from app.main import resource_dir
    from tests.test_tiles import FakeFetch
    pi = FakePi(port=0, rate=20, sim=Sim(gps_delay=0, takeoff=0)).start()
    pi_root = tmp_path / "pi"
    factory = lambda d, emit: FakePiTools(d, emit, pi_root, on_restart=pi.drop_clients)
    backend = Backend(tmp_path / "data", target=f"tcp://127.0.0.1:{pi.port}", link_factory=fast_link,
                      tile_fetch=FakeFetch(), pitools_factory=factory).start()
    bridge = Bridge(backend, resource_dir() / "ui", port=0).start()
    c = Client(bridge.port, origin=f"http://127.0.0.1:{bridge.port}")
    try:
        c.until(is_status)
        c.send({"cmd": "wifi", "on": True})
        assert c.until(lambda m: m.get("ev") == "wifi")["level"] == "warn"
        c.until(lambda m: is_status(m) and m["wifi"]["connected"], timeout=8)
        c.send({"app": "stage_clear"})
        c.send({"app": "stage_file", "path": "app/tracker.py", "b64": base64.b64encode(b"new").decode()})
        c.send({"app": "stage_file", "path": "../evil.py", "b64": ""})
        assert c.until(lambda m: m.get("ev") == "app" and m["level"] == "error")
        c.send({"app": "pi_job", "what": "update", "host": "192.168.4.1"})
        assert c.until(lambda m: m.get("app_ev") == "pi_job" and m["state"] != "running", timeout=10)["state"] == "done"
        assert (pi_root / "boot/firmware/elrs-gs/app/tracker.py").read_text() == "new"
        c.until(lambda m: m.get("app_ev") == "link" and m["state"] != "connected", timeout=5)   # restart drops Bluetooth
        c.until(lambda m: m.get("app_ev") == "link" and m["state"] == "connected", timeout=8)   # and it comes back
        c.until(is_status)
        c.send({"app": "wlan", "op": "join"})
        assert "(fake) netsh wlan connect" in c.until(lambda m: m.get("app_ev") == "pitools" and "connect" in m["line"])["line"]
        c.send({"app": "wlan", "op": "rejoin"})
        assert "HomeNet" in c.until(lambda m: m.get("app_ev") == "pitools" and "HomeNet" in m["line"])["line"]
        c.send({"cmd": "wifi", "on": False})
        assert c.until(lambda m: m.get("ev") == "wifi")["text"] == "Wi-Fi off (from the app)"
    finally:
        c.close()
        backend.shutdown()
        bridge.stop()
        pi.stop()
