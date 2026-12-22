"""Map tile cache: serve from disk, fetch when online, and "download this area" for the field.

Tiles live in <data>/tiles/<source>/<z>/<x>/<y>.<ext>. Without internet, a failed fetch
marks the cache offline for 20 s so the map doesn't wait on a timeout per tile.
"""
from __future__ import annotations

import math
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Iterator

SOURCES = {
    "esri": {"url": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
             "ext": "jpg", "max_zoom": 19, "bulk": True, "attribution": "Imagery © Esri"},
    # The OSM tile servers forbid bulk/offline downloading: only tiles you look at are cached.
    "osm": {"url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
            "ext": "png", "max_zoom": 19, "bulk": False, "attribution": "© OpenStreetMap contributors"},
    # Ground elevation (not a map layer): height in m = R*256 + G + B/256 - 32768. For AGL.
    "terrain": {"url": "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png",
                "ext": "png", "max_zoom": 15, "bulk": False, "attribution": "Terrain: Mapzen, AWS Terrain Tiles"},
}
MAP_SOURCES = ("esri", "osm")
TERRAIN_ZOOM = 14            # the one zoom the UI reads (ui/app.js TERRAIN_Z)
MAX_TERRAIN_TILES = 400      # about 30 x 30 km; a wider download goes without terrain
USER_AGENT = "ELRS-GS-Desktop/0.1 (field ground station; small offline cache)"
MAX_JOB_TILES = 3000
OFFLINE_HOLD_S = 20.0


def http_fetch(url: str, timeout: float = 6.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        ctype = r.headers.get("Content-Type", "")
        data = r.read()
    if not ctype.startswith("image/"):
        raise ValueError(f"not an image: {ctype}")
    return data


def lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2 ** z
    lat = max(-85.05112878, min(85.05112878, lat))
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def tiles_in(bbox, zmin: int, zmax: int) -> Iterator[tuple[int, int, int]]:
    """bbox = (south, west, north, east)."""
    s, w, n, e = bbox
    for z in range(zmin, zmax + 1):
        x0, y0 = lonlat_to_tile(w, n, z)
        x1, y1 = lonlat_to_tile(e, s, z)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                yield z, x, y


def count_tiles(bbox, zmin: int, zmax: int) -> int:
    s, w, n, e = bbox
    total = 0
    for z in range(zmin, zmax + 1):
        x0, y0 = lonlat_to_tile(w, n, z)
        x1, y1 = lonlat_to_tile(e, s, z)
        total += (x1 - x0 + 1) * (y1 - y0 + 1)
    return total


def validate_area(src: str, bbox, zmin: int, zmax: int, total: int | None = None) -> str | None:
    """Why this area can't be downloaded, or None if it can."""
    if src not in SOURCES:
        return f"unknown map source {src!r}"
    if not SOURCES[src]["bulk"]:
        return "OpenStreetMap doesn't allow downloading areas: use the satellite map"
    s, w, n, e = bbox
    if not (-90 <= s < n <= 90 and -180 <= w < e <= 180):
        return "the area is off the map: pan to where you fly and try again"
    if not (1 <= zmin <= zmax <= SOURCES[src]["max_zoom"]):
        return f"zoom must be 1–{SOURCES[src]['max_zoom']}, low to high"
    total = count_tiles(bbox, zmin, zmax) if total is None else total
    if total > MAX_JOB_TILES:
        return f"{total} tiles is too many (limit {MAX_JOB_TILES}): zoom the map in, or lower the top zoom"
    return None


def terrain_tiles(bbox) -> int:
    """How many elevation tiles go with an offline area (0 if it is too wide)."""
    n = count_tiles(bbox, TERRAIN_ZOOM, TERRAIN_ZOOM)
    return n if n <= MAX_TERRAIN_TILES else 0


class TileCache:
    def __init__(self, root: Path, fetch: Callable[[str], bytes] | None = None):
        self.root = Path(root)
        self.fetch = fetch or http_fetch
        self.offline_until = 0.0
        self.stats = {"hits": 0, "fetched": 0, "failed": 0}

    def path(self, src: str, z: int, x: int, y: int) -> Path:
        return self.root / src / str(z) / str(x) / f"{y}.{SOURCES[src]['ext']}"

    def has(self, src: str, z: int, x: int, y: int) -> bool:
        return self.path(src, z, x, y).is_file()

    def get(self, src: str, z: int, x: int, y: int, fetch: bool = True) -> bytes | None:
        p = self.path(src, z, x, y)
        try:
            data = p.read_bytes()
            self.stats["hits"] += 1
            return data
        except OSError:
            pass
        if not fetch or time.monotonic() < self.offline_until:
            return None
        return self.fetch_store(src, z, x, y)

    def fetch_store(self, src: str, z: int, x: int, y: int) -> bytes | None:
        url = SOURCES[src]["url"].format(z=z, x=x, y=y)
        try:
            data = self.fetch(url)
        except urllib.error.HTTPError:
            self.stats["failed"] += 1      # the server answered: no tile here, but we're online
            return None
        except (OSError, ValueError):
            self.stats["failed"] += 1
            self.offline_until = time.monotonic() + OFFLINE_HOLD_S
            return None
        p = self.path(src, z, x, y)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(p)
        except OSError:
            pass
        self.stats["fetched"] += 1
        return data

    def count_cached(self, src: str, bbox, zmin: int, zmax: int) -> int:
        return sum(1 for z, x, y in tiles_in(bbox, zmin, zmax) if self.has(src, z, x, y))


class TileJob:
    """Downloads an area in a thread, politely (one at a time, small pause)."""

    def __init__(self, cache: TileCache, src: str, bbox, zmin: int, zmax: int,
                 on_progress: Callable[[dict], None], delay: float = 0.05, terrain: bool = False):
        problem = validate_area(src, bbox, zmin, zmax)
        if problem:
            raise ValueError(problem)
        self.cache, self.src, self.bbox, self.zmin, self.zmax = cache, src, bbox, zmin, zmax
        self.on_progress, self.delay = on_progress, delay
        self.terrain = terrain and terrain_tiles(bbox) > 0
        self.total = count_tiles(bbox, zmin, zmax) + (terrain_tiles(bbox) if self.terrain else 0)
        self.done = self.fetched = self.skipped = self.failed = 0
        self.state = "running"
        self.message = ""
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    def info(self) -> dict:
        return {"state": self.state, "total": self.total, "done": self.done, "fetched": self.fetched,
                "skipped": self.skipped, "failed": self.failed, "message": self.message}

    def start(self) -> "TileJob":
        self._thread = threading.Thread(target=self._run, name="tiles", daemon=True)
        self._thread.start()
        return self

    def cancel(self) -> None:
        self._cancel.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _tiles(self) -> Iterator[tuple[str, int, int, int]]:
        if self.terrain:         # few and small: first, so a stopped download still has them
            for z, x, y in tiles_in(self.bbox, TERRAIN_ZOOM, TERRAIN_ZOOM):
                yield "terrain", z, x, y
        for z, x, y in tiles_in(self.bbox, self.zmin, self.zmax):
            yield self.src, z, x, y

    def _run(self) -> None:
        last = 0.0
        in_a_row = 0
        for src, z, x, y in self._tiles():
            if self._cancel.is_set():
                self.state = "cancelled"
                break
            if self.cache.has(src, z, x, y):
                self.skipped += 1
            elif self.cache.fetch_store(src, z, x, y) is None:
                self.failed += 1
                in_a_row += 1
                if in_a_row >= 10:
                    self.state, self.message = "error", "10 tiles failed in a row: is the internet down?"
                    break
            else:
                self.fetched += 1
                in_a_row = 0
                self._cancel.wait(self.delay)
            self.done += 1
            now = time.monotonic()
            if now - last > 0.5:
                last = now
                self.on_progress(self.info())
        if self.state == "running":
            self.state = "done"
        self.on_progress(self.info())
