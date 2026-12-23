"""A stand-in Pi for desk testing. Listens on TCP and talks the same JSON lines.

    python -m tools.fake_pi [--port 5761] [-v]
    python -m app.link tcp://127.0.0.1:5761

Until a client sends hello it gets fake raw CRSF bytes, as the real port does.
After hello: the hello and trk_hello events, then a status object 4 times a
second from a simulated plane. The plane sits next to the tracker (GPS fix
after 8 s), takes off at 20 s, then loops: two circuits, an overhead pass and
a far leg (~1.9 km out).

The tracker here is a small STAND-IN for the Pi's tracker.py, written from the
plan's field list. Once the Pi package is on this PC, the real tracker.py with
the FakeMarlin board from test_tracker.py should replace it, and the field
names in status()/events should be checked against the Pi's code.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import queue
import socket
import sys
import threading
import time

from app import geo
from app.link import LineFramer, encode, parse_line

VERSION = "3.3-aat (fake_pi)"
FIELD = (47.3980, 8.5470)     # where the tracker stands (any open field will do)
FIELD_ALT = 420.0             # ground altitude, m MSL
PLATES = ["elrs", "gopro", "universal"]
SPEED = 20.0                  # plane ground speed, m/s
TEST_S = 4.0                  # direction test length


def _path() -> list[tuple[float, float, float]]:
    """Closed loop of (east m, north m, alt m above field)."""
    pts = []
    cx, cy, r = 0.0, 300.0, 200.0
    for _lap in range(2):
        for k in range(16):
            a = 2 * math.pi * k / 16
            pts.append((cx + r * math.sin(a), cy - r * math.cos(a), 80.0))
    pts += [(-600.0, 0.0, 40.0), (600.0, 0.0, 40.0),         # overhead pass
            (1500.0, 1200.0, 120.0), (400.0, 900.0, 100.0)]   # far leg
    return pts


CIRCUIT_POINTS = 32
PARKED = (2.0, 2.0, 0.0)      # on the ground next to the tracker


def _along(pts, s: float, closed: bool):
    """Position s metres along a polyline -> (e, n, alt, heading, climb_ratio, segment index)."""
    n = len(pts)
    segs = n if closed else n - 1
    for i in range(segs):
        a, b = pts[i], pts[(i + 1) % n]
        de, dn, du = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        length = math.sqrt(de * de + dn * dn + du * du) or 1e-9
        if s <= length or i == segs - 1:
            f = min(s / length, 1.0)
            hdg = math.degrees(math.atan2(de, dn)) % 360.0
            return a[0] + de * f, a[1] + dn * f, a[2] + du * f, hdg, du / length, i
        s -= length
    raise AssertionError("unreachable")


def _loop_length(pts) -> float:
    return sum(math.dist(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))


SIM_GPS_TTL = 2.0
CAM_KEEP_S = 5.0
WIFI_SSID, WIFI_IP = "ELRS-GS", "192.168.4.1"


def _angle_diff(a: float, b: float) -> float:
    """a - b in -180..180."""
    return (a - b + 180.0) % 360.0 - 180.0


def _ev(text: str, level: str = "info") -> dict:
    return {"ev": "trk", "text": text, "level": level}


def _num(v, name: str) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number") from None
    if not math.isfinite(x):
        raise ValueError(f"{name} must be a number")
    return x


class Sim:
    """The simulated plane and the stand-in tracker. Pure: no threads, no sockets."""

    def __init__(self, gps_delay: float = 8.0, takeoff: float = 20.0, clock=time.monotonic,
                 pan_rate: float | None = None, tilt_rate: float | None = None):
        self.clock = clock
        self.t0 = clock()
        self.gps_delay = gps_delay
        self.takeoff = takeoff
        self.path = _path()
        self.loop_len = _loop_length(self.path)
        self.climb = [PARKED, self.path[0]]
        self.climb_len = math.dist(*self.climb)
        # stand-in tracker
        self.board = True
        self.mode = "idle"          # idle | auto | manual (test is shown while it runs)
        self.north = False
        self.front_az: float | None = None   # compass bearing of the box at pan 0 (set by NORTH)
        self.home: dict | None = None
        self.plate = "elrs"
        self.pan = 0.0              # degrees from the box's front, clockwise (where the box is)
        self.tilt = 0.0
        self.pan_t = 0.0            # where it is going
        self.tilt_t = 0.0
        self.pan_rate = pan_rate    # degrees/second; None moves at once, 0 is a stalled motor
        self.tilt_rate = tilt_rate
        self._slew_at = 0.0
        self.sim_gps: dict | None = None   # spoofed plane GPS from the app's test plane (expires)
        # camera pan: re-centres CAM_KEEP_S after the app was last heard from
        self.cam_pan = 0
        self.cam_t = 0.0
        self.cam_why: str | None = None    # a reason it isn't ready
        # INAV mode list (a saved one, like the real Pi): (box id, aux channel) pairs
        self.modes, self.modes_src = [(0, 0), (1, 1)], "saved"
        # Wi-Fi hotspot for updates (like the real Pi: on from boot until the app turns it off)
        self.armed = False                 # CH5 > 1700 us on the real Pi
        self.wifi_on_t: float | None = 0.0
        self.pending: list[dict] = []      # events raised while building a status (auto-off)
        self.test_until = 0.0

    def now(self) -> float:
        return self.clock() - self.t0

    # plane

    def plane(self, t: float) -> dict:
        if t < self.takeoff:
            e, n, alt = PARKED
            return dict(e=e, n=n, alt=alt, spd=0.0, hdg=0.0, climb=0.0, roll=0.0, flying=False)
        s = (t - self.takeoff) * SPEED
        if s < self.climb_len:
            e, n, alt, hdg, cr, _ = _along(self.climb, s, closed=False)
            roll = 0.0
        else:
            e, n, alt, hdg, cr, i = _along(self.path, (s - self.climb_len) % self.loop_len, closed=True)
            roll = 25.0 if i < CIRCUIT_POINTS else 0.0
        return dict(e=e, n=n, alt=alt, spd=SPEED, hdg=hdg, climb=SPEED * cr, roll=roll, flying=True)

    def fix(self, t: float) -> bool:
        return t >= self.gps_delay

    def plane_fix(self, t: float) -> dict | None:
        """Plane lat/lon/alt (MSL) if the GPS has a fix, else None. A fresh sim_gps spoof wins."""
        s = self.sim_gps
        if s and t - s["t"] <= SIM_GPS_TTL:
            return {"lat": s["lat"], "lon": s["lon"], "alt": s["alt"]}
        if not self.fix(t):
            return None
        p = self.plane(t)
        lat, lon = geo.offset(*FIELD, p["e"], p["n"])
        return {"lat": lat, "lon": lon, "alt": FIELD_ALT + p["alt"]}

    # tracker

    def trk_hello(self) -> dict:
        return {"ev": "trk_hello", "plates": PLATES, "plate": self.plate, "board": self.board, "ver": VERSION}

    def trk_op(self, cmd: dict) -> list[dict]:
        op = cmd.get("op")
        t = self.now()
        pf = self.plane_fix(t)
        try:
            if op == "north":
                self.north, self.front_az = True, (-self.pan) % 360.0     # pointing north now
                return [_ev("NORTH set: the box's front faces north")]
            if op == "north_from_plane":
                if not self.home:
                    return [_ev("Set HOME first, then point the box's front at the plane", "warn")]
                if not pf:
                    return [_ev("No plane GPS fix yet", "warn")]
                brg = geo.bearing(self.home["lat"], self.home["lon"], pf["lat"], pf["lon"])
                self.front_az = (brg - self.pan) % 360.0                     # pointing at the plane now
                self.north = True
                return [_ev(f"NORTH from the plane: the front faces {brg:.0f}°")]
            if op == "home":
                if not pf:
                    return [_ev("Can't set HOME: no plane GPS fix yet", "warn")]
                self.home = {**pf, "src": "plane"}
                return [_ev(f"HOME set from the plane: {pf['lat']:.6f}, {pf['lon']:.6f}")]
            if op == "set_home":
                lat, lon = _num(cmd.get("lat"), "lat"), _num(cmd.get("lon"), "lon")
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("lat/lon out of range")
                alt = _num(cmd["alt"], "alt") if cmd.get("alt") is not None else FIELD_ALT
                self.home = {"lat": lat, "lon": lon, "alt": alt, "src": "map"}
                return [_ev(f"HOME set from the map: {lat:.6f}, {lon:.6f}")]
            if op == "test":
                if not self.board:
                    return [_ev("No tracker board connected", "error")]
                self.test_until = t + TEST_S
                return [_ev("Direction test: pan right 20°, then tilt up 20°. Check the box moves that way.")]
            if op == "auto":
                missing = [w for w, ok in (("NORTH", self.north), ("HOME", self.home)) if not ok]
                if missing:
                    return [_ev(f"Can't go AUTO: set {' and '.join(missing)} first", "warn")]
                self.mode = "auto"
                return [_ev("AUTO: tracking the plane")]
            if op == "manual":
                # like the real Pi: with NORTH set, pan is a compass bearing to point at
                pan = (_num(cmd.get("pan", self.pan_t), "pan") - (self.front_az or 0.0)) % 360.0
                tilt = min(90.0, max(0.0, _num(cmd.get("tilt", self.tilt_t), "tilt")))
                self.mode, self.pan_t, self.tilt_t = "manual", pan, tilt
                return [_ev(f"MANUAL: pan {pan:.0f}°, tilt {tilt:.0f}°")]
            if op == "jog":
                dp, dt = _num(cmd.get("pan", 0), "pan"), _num(cmd.get("tilt", 0), "tilt")
                self.mode = "manual"
                self.pan_t = (self.pan_t + dp) % 360.0
                self.tilt_t = min(90.0, max(0.0, self.tilt_t + dt))
                return []
            if op == "plate":
                p = cmd.get("plate")
                if p not in PLATES:
                    return [_ev(f"Unknown plate {p!r}: use {', '.join(PLATES)}", "error")]
                self.plate = p
                return [_ev(f"Plate: {p}")]
            if op == "sim_gps":
                # test plane: replaces the plane's GPS for the tracker only; expires SIM_GPS_TTL s after the last one
                if cmd.get("off"):
                    was, self.sim_gps = self.sim_gps, None
                    return [_ev("GPS spoof off: tracking the real plane GPS")] if was else []
                lat, lon, alt = _num(cmd.get("lat"), "lat"), _num(cmd.get("lon"), "lon"), _num(cmd.get("alt"), "alt")
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("lat/lon out of range")
                first = self.sim_gps is None or t - self.sim_gps["t"] > SIM_GPS_TTL
                self.sim_gps = {"lat": lat, "lon": lon, "alt": alt, "t": t}
                return [_ev("GPS spoof on: the tracker follows the test plane (expires 2 s after the app stops)", "warn")] if first else []
            if op == "hello":
                return [self.trk_hello()]
        except ValueError as e:
            return [_ev(f"{op}: {e}", "error")]
        return [_ev(f"Unknown tracker op {op!r}", "error")]

    def _slew(self, t: float) -> None:
        dt, self._slew_at = max(0.0, t - self._slew_at), t
        d = _angle_diff(self.pan_t, self.pan)           # the short way round
        step = abs(d) if self.pan_rate is None else self.pan_rate * dt
        self.pan = self.pan_t if abs(d) <= step else (self.pan + math.copysign(step, d)) % 360.0
        d = self.tilt_t - self.tilt
        step = abs(d) if self.tilt_rate is None else self.tilt_rate * dt
        self.tilt = self.tilt_t if abs(d) <= step else self.tilt + math.copysign(step, d)

    def trk_status(self, t: float) -> dict:
        pf = self.plane_fix(t)
        testing = t < self.test_until
        az = el = dist = None
        if self.home and pf:
            dist = geo.distance(self.home["lat"], self.home["lon"], pf["lat"], pf["lon"])
            az = geo.bearing(self.home["lat"], self.home["lon"], pf["lat"], pf["lon"])
            el = geo.elevation(dist, pf["alt"] - self.home["alt"])
        if self.mode == "auto" and az is not None and not testing:
            self.pan_t = (az - (self.front_az or 0.0)) % 360.0
            self.tilt_t = min(90.0, max(0.0, el))
        self._slew(t)
        moving = _angle_diff(self.pan_t, self.pan) != 0 or self.tilt != self.tilt_t
        if not self.board:
            why = "No tracker board connected"
        elif testing:
            why = "Direction test running"
        elif self.mode == "manual":
            off = (self.front_az or 0.0) if self.north else 0.0
            why = (f"Manual: moving to pan {(self.pan_t + off) % 360:.0f}°, tilt {self.tilt_t:.0f}°" if moving
                   else f"Manual: pan {(self.pan + off) % 360:.0f}°, tilt {self.tilt:.0f}°")
        elif not self.north:
            why = "Waiting for NORTH"
        elif not self.home:
            why = "Waiting for SET HOME"
        elif self.mode == "auto":
            why = (f"Tracking: {az:.0f}° {el:.0f}° up, {dist:.0f} m" if az is not None
                   else "Auto: waiting for plane GPS")
        else:
            why = "Ready: press AUTO"
        rnd = lambda v, d=1: None if v is None else round(v, d)
        return {"on": True, "board": self.board, "err": None, "mode": "test" if testing else self.mode,
                "why": why, "tilt": True, "plate": self.plate, "side": "front", "north": self.north,
                "tilt_ready": True, "home": self.home,
                # like the real Pi: front_az is where the box points now (compass), once NORTH is set
                "front_az": rnd((self.front_az + self.pan) % 360.0) if self.north and self.front_az is not None else None,
                "pan_deg": round(self.pan, 1), "tilt_deg": round(self.tilt, 1),
                "az": rnd(az), "el": rnd(el), "dist": rnd(dist, 0),
                "sim": bool(self.sim_gps and t - self.sim_gps["t"] <= SIM_GPS_TTL)}

    # status

    # INAV mode list

    def modes_text(self, cmd: dict) -> list[dict]:
        got = []
        for line in str(cmd.get("text", "")).splitlines():
            p = line.split()
            if len(p) >= 6 and p[0] == "aux" and all(x.isdigit() for x in p[1:6]) and int(p[4]) < int(p[5]):
                got.append((int(p[2]), int(p[3])))
        if not any(box == 0 for box, _ch in got):
            return [{"ev": "err", "text": "Mode list not loaded: no ARM mode in it, so it is incomplete"}]
        self.modes, self.modes_src = got, "pasted"
        on7 = any(ch == 2 for _box, ch in got)          # aux channel 2 is CH7, the camera's
        self.cam_why = "CH7 is used by an INAV mode" if on7 else None
        if on7:
            self.cam_pan = 0
        return [{"ev": "ok", "cmd": "modes_text", "n": len(got)}, self.modes_event()]

    def modes_event(self) -> dict:
        # the real event's fields haven't been seen yet: these are a guess
        names = {0: "ARM", 1: "ANGLE"}
        return {"ev": "modes", "modes": [{"name": names.get(b, f"BOX {b}"), "ch": ch + 5} for b, ch in self.modes]}

    # camera pan

    def cam_op(self, cmd: dict) -> list[dict]:
        t = self.now()
        self.cam_status(t)                 # a keep that comes too late must not hold the pan
        cev = lambda text, level="info": [{"ev": "cam", "text": text, "level": level}]
        if cmd.get("center"):
            was, self.cam_pan = self.cam_pan, 0
            return cev("Camera centred") if was else []
        if cmd.get("keep"):
            self.cam_t = t
            return []
        if self.cam_why:
            return cev(f"Camera pan: {self.cam_why}", "error")
        v = _num(cmd["pan"], "pan") if "pan" in cmd else self.cam_pan + _num(cmd.get("nudge"), "nudge")
        self.cam_pan, self.cam_t = round(max(-100, min(100, v))), t
        return []

    def cam_status(self, t: float) -> dict:
        left = CAM_KEEP_S - (t - self.cam_t)
        if self.cam_pan and left <= 0:
            self.cam_pan = 0
            self.pending.append({"ev": "cam", "text": "Camera centred: the app went quiet", "level": "warn"})
        return {"on": True, "ch": 7, "us": 1500 + 5 * self.cam_pan, "pan": self.cam_pan, "ready": not self.cam_why,
                "why": self.cam_why, "centers_in_s": round(left, 1) if self.cam_pan else None}

    # Wi-Fi hotspot

    def _wifi_ev(self, text: str, level: str = "info", **extra) -> dict:
        return {"ev": "wifi", "on": self.wifi_on_t is not None, "text": text, "level": level, **extra}

    def wifi_op(self, cmd: dict) -> list[dict]:
        t = self.now()
        if "on" not in cmd or bool(cmd["on"]) == (self.wifi_on_t is not None):
            return []
        if cmd["on"]:
            self.wifi_on_t = t
            return [self._wifi_ev(f'Wi-Fi hotspot on (from the app): join "{WIFI_SSID}" (5 GHz ch 36), Pi at {WIFI_IP}',
                                  "warn", ssid=WIFI_SSID, ip=WIFI_IP)]
        self.wifi_on_t = None
        return [self._wifi_ev("Wi-Fi off (from the app)")]

    def wifi_status(self, t: float) -> dict:
        on = self.wifi_on_t is not None
        up = on and t - self.wifi_on_t >= 3.0          # the hotspot takes a few seconds to start
        return {"on": on, "mode": "hotspot", "connected": up, "ssid": WIFI_SSID if up else None,
                "ip": WIFI_IP if up else None, "clients": (1 if t - self.wifi_on_t >= 6.0 else 0) if up else 0}

    def status(self) -> dict:
        t = self.now()
        p = self.plane(t)
        fix = self.fix(t)
        lat, lon = geo.offset(*FIELD, p["e"], p["n"])
        d = math.hypot(p["e"], p["n"])
        rssi = round(-38 - 20 * math.log10(max(d, 10.0) / 10.0))
        air = max(0.0, t - self.takeoff)
        volts = round(16.6 - 0.0025 * air, 2)
        return {
            "up": round(t, 2),
            "ppm": {"ok": True, "fs": False, "n": 16, "hz": 50,
                    "ch": [1500 + round(200 * math.sin(t / 3 + i)) if i < 4 else (1800 if i == 4 and self.armed else 1000)
                           for i in range(16)]},
            "mod": {"ok": True, "tx": True, "hz": 250},
            "wifi": self.wifi_status(t),
            "cam": self.cam_status(t),
            "gcs": {"on": True, "modes": bool(self.modes), "modes_src": self.modes_src},
            "air": True,
            "link": {"lq": 100 if d < 1200 else max(70, round(100 - (d - 1200) / 30)),
                     "rssi1": rssi, "rssi2": rssi - 3, "snr": max(-5, round(12 - d / 150)),
                     "pwr": 100 if d < 600 else 250, "rate": 250, "age": 0.1},
            "bat": {"v": volts, "a": round(14.0 if p["flying"] else 0.4, 1),
                    "mah": round(air * 14.0 / 3.6), "pct": max(0, round(100 - air / 12)), "age": 0.2},
            "gps": {"lat": round(lat, 7) if fix else 0.0, "lon": round(lon, 7) if fix else 0.0,
                    "alt": round(FIELD_ALT + p["alt"], 1) if fix else 0.0,
                    "spd": round(p["spd"], 1), "hdg": round(p["hdg"], 1),
                    "sats": 12 if fix else min(5, int(t / 2)), "age": 0.2},
            "att": {"pitch": round(math.degrees(math.atan2(p["climb"], max(p["spd"], 1.0))), 1),
                    "roll": p["roll"], "yaw": round(p["hdg"], 1), "age": 0.1},
            "fm": {"mode": "ANGL" if p["flying"] else "!ERR", "age": 0.5},
            "vario": {"v": round(p["climb"], 1), "age": 0.1},
            "baro": {"alt": round(p["alt"], 1), "age": 0.1},
            "aspd": {"v": round(p["spd"] * 3.6), "age": 0.2},
            "trk": self.trk_status(t),
            "ver": VERSION,
        }


class FakePi:
    """TCP server around Sim. port=0 picks a free port (see .port after start())."""

    def __init__(self, host: str = "127.0.0.1", port: int = 5761, rate: float = 4.0,
                 sim: Sim | None = None, log=None):
        self.host, self.port, self.period = host, port, 1.0 / rate
        self.sim = sim or Sim()
        self.received: list[dict] = []   # every JSON command from any client, in order
        self.mission: list | None = None  # the last mis_up
        self.mute = False                # True: stop sending (tests the link's stale timeout)
        self.log = log or (lambda s: None)
        self._outboxes: set[queue.Queue] = set()
        self._conns: set[socket.socket] = set()
        self._lock = threading.Lock()    # guards _outboxes, _conns and the sim
        self._stop = threading.Event()
        self._srv: socket.socket | None = None

    def start(self) -> "FakePi":
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen()
        srv.settimeout(0.2)
        self._srv = srv
        self.port = srv.getsockname()[1]
        threading.Thread(target=self._accept, name="fake_pi-accept", daemon=True).start()
        self.log(f"fake_pi listening on tcp://{self.host}:{self.port}")
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._srv:
            self._srv.close()
        self.drop_clients()

    def drop_clients(self) -> None:
        """Close every connection, like the Pi powering off."""
        with self._lock:
            conns = list(self._conns)
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()

    def _broadcast(self, events: list[dict]) -> None:
        with self._lock:
            for box in self._outboxes:
                for ev in events:
                    box.put(encode(ev))

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                conn, addr = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.log(f"client {addr[0]}:{addr[1]} connected")
            threading.Thread(target=self._client, args=(conn, addr), daemon=True).start()

    def _client(self, conn: socket.socket, addr) -> None:
        conn.settimeout(0.02)
        box: queue.Queue = queue.Queue()
        framer = LineFramer()
        json_mode = False
        next_tx = time.monotonic()
        with self._lock:
            self._conns.add(conn)
        try:
            while not self._stop.is_set():
                try:
                    data = conn.recv(4096)
                    if not data:
                        break
                except socket.timeout:
                    data = b""
                for line in framer.feed(data) if data else ():
                    cmd = parse_line(line)
                    if cmd is None:
                        continue
                    self.received.append(cmd)
                    self.log(f"<- {json.dumps(cmd)}")
                    if cmd.get("cmd") == "hello":
                        if not json_mode:
                            json_mode = True
                            with self._lock:
                                self._outboxes.add(box)
                        with self._lock:
                            box.put(encode({"ev": "hello", "app": "gcs", "ver": VERSION}))
                            box.put(encode(self.sim.trk_hello()))
                            box.put(encode(self.sim.modes_event()))
                    elif json_mode:
                        self._broadcast(self._command(cmd))
                while True:
                    try:
                        data = box.get_nowait()
                    except queue.Empty:
                        break
                    if not self.mute:
                        conn.sendall(data)
                now = time.monotonic()
                if now >= next_tx:
                    next_tx = next_tx + self.period if next_tx + self.period > now else now + self.period
                    if self.mute:
                        pass
                    elif json_mode:
                        with self._lock:
                            st = self.sim.status()
                            evs, self.sim.pending = self.sim.pending, []
                        conn.sendall(encode(st) + b"".join(encode(e) for e in evs))
                    else:  # raw CRSF until hello: sync byte, length, type, payload, crc
                        conn.sendall(b"\xc8\x0c\x14" + os.urandom(10))
        except OSError:
            pass
        finally:
            with self._lock:
                self._outboxes.discard(box)
                self._conns.discard(conn)
            conn.close()
            self.log(f"client {addr[0]}:{addr[1]} gone")

    def _command(self, cmd: dict) -> list[dict]:
        name = cmd.get("cmd")
        if name == "trk":
            with self._lock:
                return self.sim.trk_op(cmd)
        if name == "cam":
            with self._lock:
                try:
                    return self.sim.cam_op(cmd)
                except ValueError as e:
                    return [{"ev": "cam", "text": str(e), "level": "error"}]
        if name == "modes_text":
            with self._lock:
                return self.sim.modes_text(cmd)
        if name == "wifi":
            with self._lock:
                return self.sim.wifi_op(cmd)
        if name == "ping":
            return []  # the real Pi doesn't answer ping yet either
        if name == "mis_up":
            wps = cmd.get("wps")
            if not isinstance(wps, list) or not wps:
                return [{"ev": "err", "text": "fake_pi: mis_up without waypoints"}]
            self.mission = wps
            return [{"ev": "ok", "text": f"fake_pi: mission stored, {len(wps)} waypoints"}]
        if name in ("set", "release", "cancel", "modes", "mis_down", "goto"):
            return [{"ev": "err", "text": f"fake_pi: INAV command {name!r} is not simulated yet"}]
        return [{"ev": "err", "text": f"unknown command {name!r}"}]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.fake_pi", description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5761)
    ap.add_argument("--rate", type=float, default=4.0, help="status lines per second")
    ap.add_argument("--gps-delay", type=float, default=8.0, help="seconds until the plane's GPS has a fix")
    ap.add_argument("--takeoff", type=float, default=20.0, help="seconds until the plane takes off")
    ap.add_argument("--pan-rate", type=float, default=60.0, help="pan speed, degrees/second (0: stalled)")
    ap.add_argument("--tilt-rate", type=float, default=30.0, help="tilt speed, degrees/second (0: stalled)")
    ap.add_argument("-v", "--verbose", action="store_true", help="print connections and commands")
    args = ap.parse_args(argv)
    log = (lambda s: print(f"{time.strftime('%H:%M:%S')} {s}", flush=True)) if args.verbose else None
    pi = FakePi(args.host, args.port, args.rate, Sim(args.gps_delay, args.takeoff, pan_rate=args.pan_rate, tilt_rate=args.tilt_rate), log).start()
    print(f"fake_pi on tcp://{args.host}:{pi.port} (Ctrl+C to stop)", flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    pi.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
