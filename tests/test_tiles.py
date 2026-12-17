import time
import urllib.error

import pytest

from app import tiles
from app.tiles import TileCache, TileJob, count_tiles, lonlat_to_tile, tiles_in, validate_area

AREA = (47.395, 8.540, 47.401, 8.552)   # about 450 x 900 m


def test_tile_math():
    assert lonlat_to_tile(0, 0, 1) == (1, 1)
    assert lonlat_to_tile(-180, 85.06, 3) == (0, 0)
    assert lonlat_to_tile(179.999, -85.06, 3) == (7, 7)
    assert lonlat_to_tile(8.547, 47.398, 16) == (34323, 22944)
    assert count_tiles(AREA, 14, 17) == len(list(tiles_in(AREA, 14, 17)))


def test_validate_area():
    assert validate_area("esri", AREA, 14, 18) is None
    assert "OpenStreetMap" in validate_area("osm", AREA, 14, 18)
    assert "too many" in validate_area("esri", (47.0, 8.0, 47.5, 8.6), 10, 18)
    assert "zoom" in validate_area("esri", AREA, 18, 14)
    assert "zoom" in validate_area("esri", AREA, 14, 22)
    assert validate_area("esri", (47.4, 8.5, 47.3, 8.6), 14, 15).startswith("the area is off the map")


class FakeFetch:
    def __init__(self, fail=None):
        self.urls, self.fail = [], fail

    def __call__(self, url):
        self.urls.append(url)
        if self.fail == "offline":
            raise urllib.error.URLError("no route")
        if self.fail == "404":
            raise urllib.error.HTTPError(url, 404, "nope", {}, None)
        return b"\xff\xd8tile " + url.encode()


def test_cache_fetches_once_then_serves_from_disk(tmp_path):
    f = FakeFetch()
    c = TileCache(tmp_path, fetch=f)
    data = c.get("esri", 16, 34325, 22949)
    assert data.startswith(b"\xff\xd8") and f.urls == [
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/16/22949/34325"]
    assert c.get("esri", 16, 34325, 22949) == data and len(f.urls) == 1
    assert (tmp_path / "esri" / "16" / "34325" / "22949.jpg").is_file()
    assert c.get("osm", 16, 1, 2, fetch=False) is None


def test_offline_holds_off_fetching(tmp_path):
    f = FakeFetch(fail="offline")
    c = TileCache(tmp_path, fetch=f)
    assert c.get("esri", 5, 1, 1) is None
    assert c.get("esri", 5, 1, 2) is None
    assert len(f.urls) == 1                    # the second didn't wait for another timeout
    c.offline_until = 0
    f.fail = "404"
    assert c.get("esri", 5, 1, 3) is None
    assert c.offline_until == 0                # a 404 means we're online


def test_job_downloads_skips_and_reports(tmp_path):
    f = FakeFetch()
    c = TileCache(tmp_path, fetch=f)
    c.get("esri", 16, *lonlat_to_tile(8.547, 47.398, 16))   # already cached
    progress = []
    job = TileJob(c, "esri", AREA, 15, 16, progress.append, delay=0).start()
    job.join(10)
    info = progress[-1]
    assert info["state"] == "done" and info["total"] == count_tiles(AREA, 15, 16)
    assert info["skipped"] == 1 and info["fetched"] == info["total"] - 1 and info["failed"] == 0
    assert c.count_cached("esri", AREA, 15, 16) == info["total"]


def test_job_stops_when_offline_and_can_be_cancelled(tmp_path):
    progress = []
    job = TileJob(TileCache(tmp_path, fetch=FakeFetch(fail="offline")), "esri", AREA, 15, 17, progress.append, delay=0).start()
    job.join(10)
    assert progress[-1]["state"] == "error" and progress[-1]["failed"] == 10

    slow = FakeFetch()
    job = TileJob(TileCache(tmp_path / "b", fetch=slow), "esri", AREA, 15, 17, progress.append, delay=0.05).start()
    time.sleep(0.2)
    job.cancel()
    job.join(5)
    assert progress[-1]["state"] == "cancelled" and progress[-1]["done"] < progress[-1]["total"]


def test_job_refuses_bad_areas(tmp_path):
    with pytest.raises(ValueError, match="OpenStreetMap"):
        TileJob(TileCache(tmp_path), "osm", AREA, 14, 15, print)
    assert tiles.MAX_JOB_TILES == 3000
