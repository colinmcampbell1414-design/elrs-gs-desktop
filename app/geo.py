"""Small geodesy helpers on a spherical Earth: good to a few metres over a few km."""
from __future__ import annotations

import math

R = 6371008.8  # mean Earth radius, m


def offset(lat: float, lon: float, east_m: float, north_m: float) -> tuple[float, float]:
    """The point east_m / north_m metres from (lat, lon)."""
    return (lat + math.degrees(north_m / R),
            lon + math.degrees(east_m / (R * math.cos(math.radians(lat)))))


def distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Ground distance in metres (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(a)))


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial bearing from point 1 to point 2, degrees 0..360 (0 = north)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360.0


def elevation(dist_m: float, dalt_m: float) -> float:
    """Elevation angle in degrees of a point dist_m away and dalt_m higher."""
    return math.degrees(math.atan2(dalt_m, dist_m))
