import csv
import io
import json
import time
import xml.etree.ElementTree as ET

from app import export
from app.recorder import Player, Recorder, list_sessions, load_session
from tools.fake_pi import Sim


def make_session(folder, seconds=60, step=0.5):
    """A recorded session from the simulator: NORTH and HOME set, flying, 2 Hz."""
    clock = [0.0]
    sim = Sim(gps_delay=0, takeoff=0, clock=lambda: clock[0])
    sim.trk_op({"op": "set_home", "lat": 47.398, "lon": 8.547, "alt": 420})
    sim.trk_op({"op": "north"})
    rec = Recorder(folder)
    t0 = 1_700_000_000.0
    rec.write({"ev": "hello", "app": "gcs", "ver": "x"}, t0)
    n = int(seconds / step)
    for i in range(n):
        clock[0] = i * step
        rec.write(sim.status(), t0 + i * step)
        if i == 10:
            rec.write({"ev": "trk", "text": "AUTO", "level": "info"}, t0 + i * step)
    rec.close()
    return rec.path


def test_recorder_writes_and_loads(tmp_path):
    path = make_session(tmp_path, seconds=10)
    recs = load_session(path)
    assert len(recs) == 22 and recs[0][1]["ev"] == "hello"
    with open(path, "a", encoding="utf-8") as f:      # a crash mid-line
        f.write('{"t": 1700000099.0, "m": {"up"')
    assert len(load_session(path)) == 22
    [info] = list_sessions(tmp_path)
    assert info["name"] == path.name and abs(info["duration"] - 9.5) < 1e-6


def test_recorder_disabled_writes_nothing(tmp_path):
    rec = Recorder(tmp_path, enabled=False)
    rec.write({"up": 1})
    assert list(tmp_path.iterdir()) == []
    rec.set_enabled(True)
    rec.write({"up": 1})
    rec.close()
    assert len(list(tmp_path.glob("*.jsonl"))) == 1


def test_player_plays_fast_and_seeks(tmp_path):
    recs = load_session(make_session(tmp_path, seconds=4, step=0.25))   # 4 s of data
    got, seeks, progress = [], [], []
    p = Player(recs, lambda t, m: got.append(t), seeks.append, progress.append, speed=10)
    start = time.monotonic()
    p.start()
    while p.info()["state"] != "ended" and time.monotonic() - start < 5:
        time.sleep(0.02)
    took = time.monotonic() - start
    assert p.info()["state"] == "ended"
    assert 0.25 < took < 1.5                       # 4 s at 10x
    assert seeks[0] == 2                           # hello + first status share t0: already played
    assert len(got) + 2 == len(recs) and got == sorted(got)
    p.seek(2.0)
    time.sleep(0.15)
    assert seeks[-1] == next(i for i, (t, _) in enumerate(recs) if t - recs[0][0] > 2.0)
    assert p.info()["state"] == "paused"           # after the end, a seek waits for play
    p.stop()
    assert progress[-1]["file"] == "" and progress[-1]["len"] == recs[-1][0] - recs[0][0]


def test_gpx_kml_csv(tmp_path):
    path = make_session(tmp_path, seconds=30)
    gpx = ET.fromstring(export.export_file(path, "gpx").read_text(encoding="utf-8"))
    ns = {"g": "http://www.topografix.com/GPX/1/1"}
    pts = gpx.findall(".//g:trkpt", ns)
    assert len(pts) > 30
    assert gpx.find("g:wpt/g:name", ns).text == "Tracker (HOME)"
    assert pts[0].find("g:time", ns).text.startswith("2023-11-14T22:13:20")

    kml = ET.fromstring(export.export_file(path, "kml").read_text(encoding="utf-8"))
    k = {"k": "http://www.opengis.net/kml/2.2"}
    coords = kml.find(".//k:LineString/k:coordinates", k).text.split()
    assert len(coords) == len(pts)
    lon, lat, alt = map(float, coords[-1].split(","))
    assert 8.5 < lon < 8.6 and 47.3 < lat < 47.5 and alt > 420
    assert kml.find(".//k:altitudeMode", k).text == "absolute"

    rows = list(csv.DictReader(io.StringIO(export.export_file(path, "csv").read_text(encoding="utf-8"))))
    assert len(rows) == 60 and rows[0]["t"] == "0.00" and rows[-1]["lq"] == "100"
    assert rows[-1]["trk_dist"] != "" and float(rows[-1]["bat_v"]) < 16.7


def test_export_without_fix_is_empty_but_valid(tmp_path):
    rec = Recorder(tmp_path)
    rec.write({"up": 1, "gps": {"lat": 0.0, "lon": 0.0, "sats": 3}}, 1.0)
    rec.close()
    ET.fromstring(export.export_file(rec.path, "gpx").read_text(encoding="utf-8"))
    kml = export.export_file(rec.path, "kml").read_text(encoding="utf-8")
    assert "<coordinates></coordinates>" in kml


def test_has_fix():
    assert export.has_fix({"lat": 47.0, "lon": 8.0, "sats": 9})
    assert export.has_fix({"lat": 47.0, "lon": 8.0})
    assert not export.has_fix({"lat": 0.0, "lon": 0.0, "sats": 9})
    assert not export.has_fix({"lat": 47.0, "lon": 8.0, "sats": 2})
    assert not export.has_fix({"lat": "47", "lon": 8.0})
    assert not export.has_fix(None)
    assert json.dumps(export.track([])) == "[]"
