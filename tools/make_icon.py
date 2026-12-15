"""Draws the app icon (ui/icon.png, ui/icon.ico) with the standard library only.

    python -m tools.make_icon
"""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _png(size: int, pixel) -> bytes:
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            rows += bytes(pixel((x + 0.5) / size, (y + 0.5) / size))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")


def _inside_triangle(px, py, a, b, c) -> bool:
    def side(p, q, r):
        return (p[0] - r[0]) * (q[1] - r[1]) - (q[0] - r[0]) * (p[1] - r[1])
    d1, d2, d3 = side((px, py), a, b), side((px, py), b, c), side((px, py), c, a)
    return not ((d1 < 0 or d2 < 0 or d3 < 0) and (d1 > 0 or d2 > 0 or d3 > 0))


def pixel(u: float, v: float):
    """u, v in 0..1. A dark disc, a blue ring with the tracker's beam, an amber plane."""
    dx, dy = u - 0.5, v - 0.5
    r = math.hypot(dx, dy)
    if r > 0.48:
        return (0, 0, 0, 0)
    color = (17, 22, 28, 255)
    ang = (math.degrees(math.atan2(dx, -dy)) + 360) % 360
    if 0.40 < r < 0.46:
        color = (79, 195, 247, 255)
    if r < 0.40 and 20 <= ang <= 60:                 # the beam
        color = (40, 80, 105, 255)
    plane = [(0.70, 0.22), (0.80, 0.42), (0.60, 0.36)]
    if _inside_triangle(u, v, *plane):
        color = (255, 179, 0, 255)
    if r < 0.07:                                      # the tracker
        color = (79, 195, 247, 255)
    return color


def main() -> None:
    sizes = [16, 32, 48, 256]
    pngs = {s: _png(s, pixel) for s in sizes}
    (ROOT / "ui" / "icon.png").write_bytes(pngs[256])
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries, data = b"", b""
    for s in sizes:
        d = pngs[s]
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(d), offset + len(data))
        data += d
    (ROOT / "ui" / "icon.ico").write_bytes(header + entries + data)
    print("wrote ui/icon.png and ui/icon.ico")


if __name__ == "__main__":
    main()
