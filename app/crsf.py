"""Raw CRSF telemetry, the way mwp reads it: frames -> the same status fields the UI shows.

Frame: [sync/address][len][type][payload ...][crc8 DVB-S2 over type+payload], big-endian fields.
"""
from __future__ import annotations

import math
import struct
import time

SYNCS = {0xC8, 0xEA, 0xEC, 0xEE}
TX_POWER_MW = [0, 10, 25, 100, 500, 1000, 2000, 250, 50]


def crc8(data: bytes) -> int:
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0xD5) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def frame(ftype: int, payload: bytes, sync: int = 0xC8) -> bytes:
    body = bytes([ftype]) + payload
    return bytes([sync, len(body) + 1]) + body + bytes([crc8(body)])


class Parser:
    """feed(bytes) -> [(type, payload)] for every frame with a good CRC."""

    def __init__(self):
        self.buf = bytearray()
        self.good = self.bad = 0

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        self.buf += data
        out = []
        b = self.buf
        i = 0
        while len(b) - i >= 4:
            if b[i] not in SYNCS:
                i += 1
                continue
            n = b[i + 1]
            if not 2 <= n <= 62:
                i += 1
                continue
            if len(b) - i < n + 2:
                break
            body = bytes(b[i + 2:i + 1 + n])
            if crc8(body) == b[i + 1 + n]:
                out.append((body[0], body[1:]))
                self.good += 1
                i += n + 2
            else:
                self.bad += 1
                i += 1
        del b[:i]
        if len(b) > 4096:
            del b[:-64]
        return out


class Telemetry:
    """Keeps the latest value of each telemetry group; status() gives the UI's status dict."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.groups: dict[str, tuple[float, dict]] = {}

    def _put(self, name: str, d: dict) -> None:
        self.groups[name] = (self.clock(), d)

    def update(self, ftype: int, p: bytes) -> None:
        try:
            if ftype == 0x02 and len(p) >= 15:      # GPS
                lat, lon, spd, hdg, alt, sats = struct.unpack(">iiHHHB", p[:15])
                self._put("gps", {"lat": lat / 1e7, "lon": lon / 1e7, "spd": round(spd / 36.0, 2),
                                  "hdg": round(hdg / 100.0, 1), "alt": alt - 1000, "sats": sats})
            elif ftype == 0x07 and len(p) >= 2:     # vario
                self._put("vario", {"v": struct.unpack(">h", p[:2])[0] / 100.0})
            elif ftype == 0x08 and len(p) >= 8:     # battery
                v, a = struct.unpack(">HH", p[:4])
                self._put("bat", {"v": v / 10.0, "a": a / 10.0, "mah": int.from_bytes(p[4:7], "big"), "pct": p[7]})
            elif ftype == 0x09 and len(p) >= 2:     # barometric altitude
                raw = struct.unpack(">H", p[:2])[0]
                alt = (raw & 0x7FFF) if raw & 0x8000 else (raw - 10000) / 10.0
                self._put("baro", {"alt": alt})
                if len(p) >= 3:
                    vs = struct.unpack(">b", p[2:3])[0]
                    # ELRS packs vertical speed logarithmically: (e^(|x| * 0.026) - 1) m/s
                    self._put("vario", {"v": round(math.copysign(math.expm1(abs(vs) * 0.026), vs), 2)})
            elif ftype == 0x14 and len(p) >= 10:    # link statistics
                r1, r2, lq, snr, ant, mode, pwr, dr, dlq, dsnr = struct.unpack(">BBBbBBBBBb", p[:10])
                self._put("link", {"rssi1": -r1, "rssi2": -r2, "lq": lq, "snr": snr, "ant": ant, "mode": mode,
                                   "pwr": TX_POWER_MW[pwr] if pwr < len(TX_POWER_MW) else None,
                                   "down_rssi": -dr, "down_lq": dlq, "down_snr": dsnr})
            elif ftype == 0x1E and len(p) >= 6:     # attitude, radians * 10000
                pitch, roll, yaw = (math.degrees(x / 10000.0) for x in struct.unpack(">hhh", p[:6]))
                self._put("att", {"pitch": round(pitch, 1), "roll": round(roll, 1), "yaw": round(yaw % 360, 1)})
            elif ftype == 0x21:                     # flight mode
                self._put("fm", {"mode": p.split(b"\0", 1)[0].decode("ascii", "replace")})
        except struct.error:
            pass

    def status(self) -> dict:
        now = self.clock()
        st = {"src": "crsf", "air": any(now - t < 3 for t, _ in self.groups.values())}
        for name, (t, d) in self.groups.items():
            st[name] = {**d, "age": round(now - t, 1)}
        return st
