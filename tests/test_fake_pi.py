from app import geo
from tools.fake_pi import FIELD, FIELD_ALT, Sim


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(gps_delay=8.0, takeoff=20.0):
    c = Clock()
    return Sim(gps_delay=gps_delay, takeoff=takeoff, clock=c), c


def texts(events):
    return " ".join(e["text"] for e in events)


def test_setup_order_north_home_auto():
    sim, clock = make()
    st = sim.status()["trk"]
    assert st["why"] == "Waiting for NORTH" and st["mode"] == "idle"
    assert "Can't go AUTO: set NORTH and HOME" in texts(sim.trk_op({"op": "auto"}))
    assert "no plane GPS fix" in texts(sim.trk_op({"op": "home"}))      # t=0: no fix yet
    sim.trk_op({"op": "north"})
    assert sim.status()["trk"]["why"] == "Waiting for SET HOME"
    clock.t = 10                                                         # fix, still parked
    assert "HOME set from the plane" in texts(sim.trk_op({"op": "home"}))
    assert sim.status()["trk"]["why"] == "Ready: press AUTO"
    assert "AUTO" in texts(sim.trk_op({"op": "auto"}))
    clock.t = 120                                                        # flying
    st = sim.status()["trk"]
    assert st["mode"] == "auto" and st["why"].startswith("Tracking:")
    assert st["dist"] > 50 and 0 < st["el"] < 90


def test_tracking_angles_match_the_plane():
    sim, clock = make(gps_delay=0, takeoff=0)
    sim.trk_op({"op": "set_home", "lat": FIELD[0], "lon": FIELD[1], "alt": FIELD_ALT})
    sim.trk_op({"op": "north"})
    sim.trk_op({"op": "auto"})
    for t in (5, 40, 90, 130, 200):
        clock.t = t
        s = sim.status()
        g, trk = s["gps"], s["trk"]
        d = geo.distance(FIELD[0], FIELD[1], g["lat"], g["lon"])
        assert abs(trk["dist"] - d) < 1.0
        assert abs(trk["az"] - geo.bearing(FIELD[0], FIELD[1], g["lat"], g["lon"])) < 0.5
        assert abs(trk["pan_deg"] - trk["az"]) < 0.5        # front faces north, so pan == azimuth


def test_overhead_pass_goes_near_90_degrees():
    sim, clock = make(gps_delay=0, takeoff=0)
    sim.trk_op({"op": "set_home", "lat": FIELD[0], "lon": FIELD[1], "alt": FIELD_ALT})
    best = 0.0
    t = 0.0
    while t < 400:
        clock.t = t
        el = sim.status()["trk"]["el"]
        best = max(best, el or 0)
        t += 0.25
    assert best > 80


def test_set_home_validates():
    sim, _ = make()
    assert sim.trk_op({"op": "set_home", "lat": "x", "lon": 1})[0]["level"] == "error"
    assert sim.trk_op({"op": "set_home", "lat": 95, "lon": 1})[0]["level"] == "error"
    assert sim.trk_op({"op": "set_home", "lon": 1})[0]["level"] == "error"
    assert sim.home is None
    sim.trk_op({"op": "set_home", "lat": 47.5, "lon": 8.5})
    assert sim.home == {"lat": 47.5, "lon": 8.5, "alt": FIELD_ALT, "src": "map"}


def test_manual_jog_plate_and_test():
    sim, clock = make()
    sim.trk_op({"op": "manual", "pan": 350, "tilt": 10})
    sim.trk_op({"op": "jog", "pan": 15, "tilt": -20})
    st = sim.status()["trk"]
    assert (st["mode"], st["pan_deg"], st["tilt_deg"]) == ("manual", 5.0, 0.0)
    assert sim.trk_op({"op": "plate", "plate": "gopro"})[0]["text"] == "Plate: gopro"
    assert sim.trk_op({"op": "plate", "plate": "nope"})[0]["level"] == "error"
    sim.trk_op({"op": "test"})
    assert sim.status()["trk"]["mode"] == "test"
    clock.t = 5
    assert sim.status()["trk"]["mode"] == "manual"
    assert sim.trk_op({"op": "bogus"})[0]["level"] == "error"
    assert sim.trk_op({"op": "hello"})[0]["ev"] == "trk_hello"


def test_north_from_plane():
    sim, clock = make(gps_delay=0, takeoff=0)
    assert "Set HOME first" in texts(sim.trk_op({"op": "north_from_plane"}))
    sim.trk_op({"op": "set_home", "lat": FIELD[0], "lon": FIELD[1], "alt": FIELD_ALT})
    clock.t = 30
    sim.trk_op({"op": "north_from_plane"})
    sim.trk_op({"op": "auto"})
    st = sim.status()["trk"]
    assert st["north"] and abs(st["pan_deg"] % 360) < 0.5 or abs(st["pan_deg"] - 360) < 0.5


def test_status_is_about_1_kb():
    import json
    sim, clock = make()
    clock.t = 60
    size = len(json.dumps(sim.status(), separators=(",", ":")))
    assert 600 < size < 2048


def test_sim_gps_spoof_drives_auto_and_expires():
    sim, clock = make(gps_delay=1e9, takeoff=1e9)       # the real plane never gets a fix
    sim.trk_op({"op": "set_home", "lat": FIELD[0], "lon": FIELD[1], "alt": FIELD_ALT})
    sim.trk_op({"op": "north"})
    sim.trk_op({"op": "auto"})
    lat, lon = geo.offset(FIELD[0], FIELD[1], 300.0, 300.0)   # 424 m north-east
    assert "GPS spoof on" in texts(sim.trk_op({"op": "sim_gps", "lat": lat, "lon": lon, "alt": FIELD_ALT + 100}))
    clock.t = 1.0
    st = sim.status()["trk"]
    assert st["sim"] and st["why"].startswith("Tracking:") and abs(st["az"] - 45) < 1 and abs(st["front_az"] - 45) < 1
    clock.t = 3.5                                        # no update for 2.5 s: the spoof is gone
    st = sim.status()["trk"]
    assert not st["sim"] and st["az"] is None
    assert sim.trk_op({"op": "sim_gps", "lat": 95, "lon": 0, "alt": 0})[0]["level"] == "error"
    sim.trk_op({"op": "sim_gps", "off": True})
    assert sim.sim_gps is None and sim.trk_op({"op": "sim_gps", "off": True}) == []
