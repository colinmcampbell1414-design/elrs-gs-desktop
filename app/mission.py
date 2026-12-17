"""INAV .mission files (the XML that INAV Configurator and mwp save) and the mis_up command.

    <mission>
      <missionitem no="1" action="WAYPOINT" lat="47.39" lon="8.54" alt="50"
                   parameter1="0" parameter2="0" parameter3="0" flag="0"/>
      ...
    </mission>

alt is in metres, relative to home. The command sent to the Pi,
{"cmd":"mis_up","wps":[{no, action, lat, lon, alt, p1, p2, p3, flag}, ...]},
is a GUESS until it is checked against the Pi's gcs.html / web.py.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET

from app import geo

ACTIONS = {"WAYPOINT", "POSHOLD_UNLIM", "POSHOLD_TIME", "RTH", "SET_POI", "JUMP", "SET_HEAD", "LAND"}
NO_POSITION = {"RTH", "JUMP", "SET_HEAD"}       # lat/lon unused
MAX_WPS = 120                                   # INAV's limit
MAX_BYTES = 1_000_000


def _num(el, name: str, default: float = 0.0) -> float:
    v = el.get(name)
    if v is None or v == "":
        return default
    try:
        x = float(v)
    except ValueError:
        raise ValueError(f"waypoint {el.get('no', '?')}: {name}={v!r} is not a number") from None
    if not math.isfinite(x):
        raise ValueError(f"waypoint {el.get('no', '?')}: {name} is not a number")
    return x


def parse(text: str) -> list[dict]:
    if len(text) > MAX_BYTES:
        raise ValueError("file too big for a mission")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("not an INAV mission file")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise ValueError(f"not an INAV mission file ({e})") from None
    items = root.findall(".//missionitem") or root.findall(".//MISSIONITEM")
    if not items:
        raise ValueError("no waypoints (missionitem) in the file")
    if len(items) > MAX_WPS:
        raise ValueError(f"{len(items)} waypoints: INAV takes at most {MAX_WPS}")
    wps = []
    for i, el in enumerate(items, 1):
        action = (el.get("action") or "WAYPOINT").upper()
        if action not in ACTIONS:
            raise ValueError(f"waypoint {i}: unknown action {action!r}")
        lat, lon = _num(el, "lat"), _num(el, "lon")
        if action not in NO_POSITION and not (-90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon)):
            raise ValueError(f"waypoint {i}: bad position {lat}, {lon}")
        wps.append({"no": i, "action": action, "lat": lat, "lon": lon, "alt": _num(el, "alt"),
                    "p1": _num(el, "parameter1"), "p2": _num(el, "parameter2"), "p3": _num(el, "parameter3"),
                    "flag": int(_num(el, "flag"))})
    return wps


def summary(wps: list[dict]) -> dict:
    pts = [w for w in wps if w["action"] not in NO_POSITION]
    dist = sum(geo.distance(a["lat"], a["lon"], b["lat"], b["lon"]) for a, b in zip(pts, pts[1:]))
    return {"count": len(wps), "dist": round(dist), "max_alt": max((w["alt"] for w in pts), default=0),
            "rth": any(w["action"] == "RTH" for w in wps)}


def command(wps: list[dict]) -> dict:
    return {"cmd": "mis_up", "wps": wps}
