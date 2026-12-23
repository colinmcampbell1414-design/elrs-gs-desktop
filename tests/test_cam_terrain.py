"""Camera pan (fake Pi + the link's heartbeat rule) and the elevation tiles for AGL."""
import time

from app.link import KEEP_MAX_AGE_S, Link
from app.tiles import MAP_SOURCES, TileCache, TileJob, count_tiles, terrain_tiles
from tests.test_fake_pi import make
from tests.test_tiles import AREA, FakeFetch


def test_cam_moves_centres_and_times_out():
    sim, clock = make()
    assert sim.status()["cam"]["pan"] == 0
    sim.cam_op({"pan": 40})
    sim.cam_op({"nudge": 10})
    assert sim.status()["cam"]["pan"] == 50 and sim.status()["cam"]["us"] == 1750
    clock.t = 4
    sim.cam_op({"keep": True})
    clock.t = 8.5
    assert sim.status()["cam"]["pan"] == 50           # kept
    clock.t = 9.5
    assert sim.status()["cam"]["pan"] == 0 and sim.pending[-1]["ev"] == "cam"
    sim.cam_op({"pan": 500})
    assert sim.status()["cam"]["pan"] == 100
    assert sim.cam_op({"center": True}) and sim.status()["cam"]["pan"] == 0
    sim.cam_why = "no signal"
    assert sim.cam_op({"pan": 5})[0]["level"] == "error" and not sim.status()["cam"]["ready"]


def test_a_late_heartbeat_is_dropped_but_center_is_not(monkeypatch):
    class T:
        def __init__(self):
            self.out = []

        def write(self, b):
            self.out.append(b)

    link, t = Link("tcp://127.0.0.1:1", lambda m: None, lambda s, d: None), T()
    link.connected = True
    link.send({"cmd": "cam", "keep": True})
    link._flush(t)
    assert len(t.out) == 1
    link.send({"cmd": "cam", "keep": True})
    link.send({"cmd": "cam", "center": True})
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + KEEP_MAX_AGE_S + 0.5)
    link._flush(t)
    assert len(t.out) == 2 and b"center" in t.out[1]


def test_offline_area_brings_terrain(tmp_path):
    cache, seen = TileCache(tmp_path, fetch=FakeFetch()), []
    job = TileJob(cache, "esri", AREA, 15, 16, seen.append, delay=0, terrain=True).start()
    job.join(10)
    n = terrain_tiles(AREA)
    assert n > 0 and seen[-1]["state"] == "done" and seen[-1]["total"] == count_tiles(AREA, 15, 16) + n
    assert cache.count_cached("terrain", AREA, 14, 14) == n
    assert terrain_tiles((40, 0, 50, 10)) == 0          # too wide: the map downloads without it


def test_terrain_is_not_a_map_layer():
    assert "terrain" not in MAP_SOURCES


def test_pasted_mode_list_and_the_ch7_check():
    sim, _clock = make()
    assert sim.status()["gcs"]["modes_src"] == "saved"
    evs = sim.modes_text({"text": "aux 0 0 0 1700 2100\naux 1 1 1 900 1300\naux 2 0 0 900 900"})
    assert evs[0] == {"ev": "ok", "cmd": "modes_text", "n": 2} and evs[1]["ev"] == "modes"
    assert sim.status()["gcs"]["modes_src"] == "pasted" and sim.status()["cam"]["ready"]
    assert sim.modes_text({"text": "aux 1 1 1 900 1300"})[0]["text"].startswith("Mode list not loaded")
    assert len(sim.modes) == 2                          # the old list is kept
    sim.modes_text({"text": "aux 0 0 0 1700 2100\naux 1 11 2 1700 2100"})
    assert not sim.status()["cam"]["ready"] and "CH7" in sim.status()["cam"]["why"]
