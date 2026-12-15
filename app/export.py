"""A recorded session -> GPX, KML (Google Earth) or CSV."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from app.recorder import Record, load_session

FORMATS = ("gpx", "kml", "csv")


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def has_fix(g: dict | None) -> bool:
    """A usable GPS position: numeric, not 0/0, and enough satellites if the count is known."""
    if not g:
        return False
    lat, lon = g.get("lat"), g.get("lon")
    if not (_num(lat) and _num(lon)) or (lat == 0 and lon == 0):
        return False
    sats = g.get("sats")
    return not _num(sats) or sats >= 4


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def track(records: list[Record]) -> list[tuple[float, float, float, float | None]]:
    """(t, lat, lon, alt) of every status with a fix, without consecutive repeats."""
    out = []
    for t, m in records:
        if "ev" in m:
            continue
        g = m.get("gps")
        if not has_fix(g):
            continue
        p = (t, float(g["lat"]), float(g["lon"]), float(g["alt"]) if _num(g.get("alt")) else None)
        if out and out[-1][1:] == p[1:]:
            continue
        out.append(p)
    return out


def last_home(records: list[Record]) -> dict | None:
    home = None
    for _t, m in records:
        h = (m.get("trk") or {}).get("home") if "ev" not in m else None
        if isinstance(h, dict) and _num(h.get("lat")) and _num(h.get("lon")):
            home = h
    return home


def to_gpx(records: list[Record], name: str) -> str:
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<gpx version="1.1" creator="ELRS-GS Desktop" xmlns="http://www.topografix.com/GPX/1/1">',
           f"<metadata><name>{escape(name)}</name></metadata>"]
    home = last_home(records)
    if home:
        ele = f"<ele>{home['alt']}</ele>" if _num(home.get("alt")) else ""
        out.append(f'<wpt lat="{home["lat"]:.7f}" lon="{home["lon"]:.7f}">{ele}<name>Tracker (HOME)</name></wpt>')
    out.append(f"<trk><name>{escape(name)}</name><trkseg>")
    for t, lat, lon, alt in track(records):
        ele = f"<ele>{alt:.1f}</ele>" if alt is not None else ""
        out.append(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}">{ele}<time>{_iso(t)}</time></trkpt>')
    out += ["</trkseg></trk>", "</gpx>", ""]
    return "\n".join(out)


def to_kml(records: list[Record], name: str) -> str:
    pts = track(records)
    alt_ok = all(p[3] is not None for p in pts)
    coords = " ".join(f"{lon:.7f},{lat:.7f},{(alt if alt_ok else 0):.1f}" for _t, lat, lon, alt in pts)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           f"<name>{escape(name)}</name>",
           '<Style id="flight"><LineStyle><color>ff00b3ff</color><width>3</width></LineStyle></Style>',
           f"<Placemark><name>Flight</name><styleUrl>#flight</styleUrl><LineString>"
           f"<altitudeMode>{'absolute' if alt_ok else 'clampToGround'}</altitudeMode>"
           f"<coordinates>{coords}</coordinates></LineString></Placemark>"]
    home = last_home(records)
    if home:
        alt = home["alt"] if _num(home.get("alt")) else 0
        out.append(f"<Placemark><name>Tracker (HOME)</name><Point>"
                   f"<coordinates>{home['lon']:.7f},{home['lat']:.7f},{alt}</coordinates></Point></Placemark>")
    out += ["</Document></kml>", ""]
    return "\n".join(out)


CSV_COLUMNS = [
    ("time_utc", None), ("t", None),
    ("lat", ("gps", "lat")), ("lon", ("gps", "lon")), ("gps_alt", ("gps", "alt")), ("sats", ("gps", "sats")),
    ("speed", ("gps", "spd")), ("heading", ("gps", "hdg")),
    ("baro_alt", ("baro", "alt")), ("vario", ("vario", "v")), ("airspeed", ("aspd", "v")),
    ("pitch", ("att", "pitch")), ("roll", ("att", "roll")), ("yaw", ("att", "yaw")),
    ("lq", ("link", "lq")), ("rssi1", ("link", "rssi1")), ("rssi2", ("link", "rssi2")),
    ("snr", ("link", "snr")), ("power", ("link", "pwr")), ("rate", ("link", "rate")),
    ("bat_v", ("bat", "v")), ("bat_a", ("bat", "a")), ("bat_mah", ("bat", "mah")), ("bat_pct", ("bat", "pct")),
    ("flight_mode", ("fm", "mode")),
    ("trk_mode", ("trk", "mode")), ("trk_az", ("trk", "az")), ("trk_el", ("trk", "el")),
    ("trk_dist", ("trk", "dist")), ("trk_tilt", ("trk", "tilt_deg")), ("trk_why", ("trk", "why")),
]


def to_csv(records: list[Record]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([c for c, _ in CSV_COLUMNS])
    t0 = None
    for t, m in records:
        if "ev" in m:
            continue
        t0 = t if t0 is None else t0
        row = []
        for col, path in CSV_COLUMNS:
            if col == "time_utc":
                row.append(_iso(t))
            elif col == "t":
                row.append(f"{t - t0:.2f}")
            else:
                v = (m.get(path[0]) or {}).get(path[1])
                row.append("" if v is None or isinstance(v, (dict, list)) else v)
        w.writerow(row)
    return buf.getvalue()


def export_file(path: Path, fmt: str) -> Path:
    """Write <session>.<fmt> next to the session file and return its path."""
    if fmt not in FORMATS:
        raise ValueError(f"unknown export format {fmt!r}")
    path = Path(path)
    records = load_session(path)
    if fmt == "gpx":
        text = to_gpx(records, path.stem)
    elif fmt == "kml":
        text = to_kml(records, path.stem)
    else:
        text = to_csv(records)
    out = path.with_suffix("." + fmt)
    out.write_text(text, encoding="utf-8", newline="")
    return out
