"""The app's core: one Link to the Pi, the recorder, replay, offline tiles, and the UI clients.

UI clients talk JSON over the bridge's WebSocket:
  - Pi messages pass through unchanged, and UI messages with "cmd" go to the Pi unchanged,
    so the Pi's own gcs.html can use this socket as it did over Wi-Fi.
  - The app's own messages carry "app_ev" (to the UI) or "app" (from the UI).
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import re
import threading
import time
from collections import deque
from pathlib import Path

from app import export
from app import mission as mission_mod
from app import settings as settings_mod
from app.motortest import MotorTest
from app.pitools import DEFAULT_HOST, FakePiTools, PiTools, check_host, check_rel_path
from app.link import Link, all_com_ports, bluetooth_com_ports, paired_devices, parse_target
from app.recorder import Player, Recorder, list_sessions, load_session
from app.tiles import MAP_SOURCES, TERRAIN_ZOOM, TileCache, TileJob, count_tiles, terrain_tiles, validate_area
from app.ws import Closed

NAMED_EVENTS = ("hello", "trk_hello", "modes")
SAFE_NAME = re.compile(r"[\w\-. ]{1,120}\.(jsonl|gpx|kml|csv)")
SETTABLE = {
    "map_source": lambda v: v in MAP_SOURCES,
    "recording": lambda v: isinstance(v, bool),
    "units": lambda v: v == "metric",
}


def normalize_bbox(bbox):
    """Longitudes from a map showing copies of the world (past ±180) back to -180..180;
    latitudes to the tile map's ±85."""
    s, w, n, e = bbox
    if e - w >= 360:
        w, e = -180.0, 180.0
    else:
        k = ((w + 180.0) // 360.0) * 360.0
        w, e = w - k, min(180.0, e - k)
    return [max(-85.0, s), w, min(85.0, n), e]


class View:
    """What the UI shows, built from Pi messages (live or replayed): the latest status,
    the hello/trk_hello/modes events, recent events and the track."""

    def __init__(self, max_events: int = 200, max_track: int = 5000):
        self.named: dict[str, dict] = {}
        self.events: deque = deque(maxlen=max_events)
        self.status: dict | None = None
        self.track: deque = deque(maxlen=max_track)

    def update(self, msg: dict, t: float) -> dict:
        """Take in one message; returns it as the UI should get it (events get a time)."""
        ev = msg.get("ev")
        if ev is None:
            self.status = msg
            g = msg.get("gps")
            if export.has_fix(g):
                p = [g["lat"], g["lon"]]
                if not self.track or self.track[-1] != p:
                    self.track.append(p)
            return msg
        if "t" not in msg:
            msg = {**msg, "t": round(t, 3)}
        if ev in NAMED_EVENTS:
            self.named[ev] = msg
        else:
            self.events.append(msg)
        return msg

    def snapshot(self) -> dict:
        return {"named": list(self.named.values()), "events": list(self.events),
                "status": self.status, "track": list(self.track)}


class Backend:
    def __init__(self, data_dir: Path, target: str | None = None, link_factory=Link,
                 tile_fetch=None, save_settings: bool = True, pitools_factory=None):
        self.data_dir = Path(data_dir)
        self.settings_path = self.data_dir / "settings.json"
        self.settings = settings_mod.load(self.settings_path)
        if target:
            self.settings["target"] = target
        self.save_settings = save_settings
        self.sessions_dir = self.data_dir / "sessions"
        self.recorder = Recorder(self.sessions_dir, enabled=bool(self.settings.get("recording", True)))
        self.tiles = TileCache(self.data_dir / "tiles", fetch=tile_fetch)
        self.tile_job: TileJob | None = None
        self.live = View()
        self.rview: View | None = None
        self.player: Player | None = None
        self.link: Link | None = None
        self.link_info = {"state": "idle", "detail": "", "target": self.settings["target"]}
        self.link_factory = link_factory
        self.clients: set = set()
        self.lock = threading.RLock()
        self._gen = 0
        self.motor: MotorTest | None = None
        self.mission: dict | None = None   # the opened .mission file
        emit = lambda line: self._broadcast({"app_ev": "pitools", "line": line})
        self.pitools = (pitools_factory or PiTools)(self.data_dir, emit)
        self.pi_job: threading.Thread | None = None
        self.staging = self.data_dir / "update-staging"
        self.prev_ssid: str | None = None   # the PC's Wi-Fi before joining the Pi's hotspot
        self.status_t = 0.0      # when the last live status came in (monotonic)

    # --- life cycle

    def start(self) -> "Backend":
        try:
            self.connect(self.settings["target"], save=False)
        except ValueError as e:
            self._notice(None, f"{e}: pick a device and press Connect", "error")
        return self

    def shutdown(self) -> None:
        with self.lock:
            link, self.link = self.link, None
            player, self.player = self.player, None
            job = self.tile_job
            motor = self.motor
            self._gen += 1
        if job:
            job.cancel()
        if motor:
            motor.cancel()
        if player:
            player.stop()
        if link:
            link.stop(timeout=2)
        self.recorder.close()
        with self.lock:
            for ws in list(self.clients):
                ws.close()

    def connect(self, target: str, save: bool = True) -> None:
        parse_target(target)  # ValueError for a bad target
        self._stop_motor("Reconnecting")
        with self.lock:
            old, self.link = self.link, None
            self._gen += 1
            gen = self._gen
            self.link_info = {"state": "connecting", "detail": "", "target": target}
        if old:
            old.stop(timeout=1)
        link = self.link_factory(target, lambda m: self._on_pi(m, gen),
                                 lambda s, d: self._on_link_state(s, d, gen))
        with self.lock:
            if gen != self._gen:
                return
            self.link = link
            if save:
                self.settings["target"] = target
                self._save()
        link.start()
        self._broadcast({"app_ev": "link", **self.link_info})

    # --- from the Pi (link thread)

    def _on_pi(self, msg: dict, gen: int) -> None:
        t = time.time()
        with self.lock:
            if gen != self._gen:
                return
            self.recorder.write(msg, t)
            if msg.get("ev") is None:
                self.status_t = time.monotonic()
            out = self.live.update(msg, t)
            if self.player is None:
                self._broadcast(out)

    def _on_link_state(self, state: str, detail: str, gen: int) -> None:
        with self.lock:
            if gen != self._gen:
                return
            self.link_info = {"state": state, "detail": detail, "target": self.link_info["target"]}
            self._broadcast({"app_ev": "link", **self.link_info})
        if state != "connected":
            self._stop_motor("Link to the Pi lost")

    # --- UI clients (one thread per WebSocket)

    def serve(self, ws) -> None:
        with self.lock:
            self.clients.add(ws)
            try:
                ws.send(json.dumps(self._snapshot()))
            except (OSError, Closed):
                self.clients.discard(ws)
                return
        try:
            while True:
                text = ws.recv()
                try:
                    msg = json.loads(text)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    self.handle(ws, msg)
        except (Closed, OSError):
            pass
        finally:
            with self.lock:
                self.clients.discard(ws)
            ws.close()

    def handle(self, ws, msg: dict) -> None:
        if "cmd" in msg:
            with self.lock:
                replaying, link = self.player is not None, self.link
            if replaying:
                self._notice(ws, "Replaying a recording: go back to live to send commands", "warn")
            elif link is None:
                self._notice(ws, "Not connected: nothing to send to", "warn")
            else:
                if msg.get("cmd") == "trk":
                    self._stop_motor("Stopped: another tracker command was sent")
                link.send(msg)  # the link sends its own notice if it can't
            return
        app = msg.get("app")
        fn = getattr(self, f"_app_{app}", None) if isinstance(app, str) and re.fullmatch(r"[a-z_]+", app) else None
        if fn is None:
            self._notice(ws, f"Unknown app command {app!r}", "error")
            return
        try:
            fn(ws, msg)
        except (ValueError, TypeError, KeyError, OSError) as e:
            self._notice(ws, f"{app}: {e}", "error")

    # --- app commands

    def _app_connect(self, ws, msg):
        self.connect(str(msg.get("target") or "auto").strip())

    def _app_devices(self, ws, msg):
        self._reply(ws, {"app_ev": "devices",
                         "paired": [{"addr": a, "name": n} for a, n in paired_devices()],
                         "ports": [{"port": p, "addr": a, "dir": d} for p, a, d in bluetooth_com_ports()],
                         "com": all_com_ports()})

    def _app_settings(self, ws, msg):
        changes = msg.get("set") or {}
        for k, v in changes.items():
            if k not in SETTABLE or not SETTABLE[k](v):
                raise ValueError(f"bad setting {k}={v!r}")
        with self.lock:
            self.settings.update(changes)
            self._save()
        if "recording" in changes:
            self.recorder.set_enabled(changes["recording"])
        self._broadcast({"app_ev": "settings", "settings": self.settings, "recording": self.recorder.info()})

    def _app_sessions(self, ws, msg):
        self._reply(ws, {"app_ev": "sessions", "items": list_sessions(self.sessions_dir),
                         "folder": str(self.sessions_dir), "recording": self.recorder.info()})

    def _session_path(self, name) -> Path:
        if not isinstance(name, str) or not SAFE_NAME.fullmatch(name):
            raise ValueError("bad file name")
        p = self.sessions_dir / name
        if not p.is_file():
            raise ValueError(f"{name} not found")
        return p

    def _app_replay(self, ws, msg):
        path = self._session_path(msg.get("file"))
        records = load_session(path)
        holder: dict = {}

        def emit(t, m):
            with self.lock:
                if self.player is holder.get("p") and self.rview is not None:
                    self._broadcast(self.rview.update(m, t))

        def on_seek(idx):
            with self.lock:
                if self.player is not holder.get("p"):
                    return
                v = View()
                for t, m in records[:idx]:
                    v.update(m, t)
                self.rview = v
                self._broadcast(self._snapshot())

        def on_progress(info):
            with self.lock:
                if self.player is holder.get("p"):
                    self._broadcast({"app_ev": "replay", "replay": info})

        self._stop_motor("Stopped: replay started")
        p = Player(records, emit, on_seek, on_progress, speed=float(msg.get("speed", 1)), name=path.name)
        with self.lock:
            old, self.player = self.player, p
            holder["p"] = p
            self.rview = View()
        if old:
            old.stop()
        p.start()

    def _app_replay_ctl(self, ws, msg):
        with self.lock:
            p = self.player
        if p is None:
            raise ValueError("no replay running")
        op = msg.get("op")
        if op == "play":
            p.play()
        elif op == "pause":
            p.pause()
        elif op == "speed":
            p.set_speed(float(msg["value"]))
        elif op == "seek":
            p.seek(float(msg["value"]))
        elif op == "stop":
            with self.lock:
                self.player, self.rview = None, None
            p.stop()
            self._broadcast(self._snapshot())
        else:
            raise ValueError(f"unknown replay op {op!r}")

    def _app_export(self, ws, msg):
        fmt = msg.get("fmt")
        out = export.export_file(self._session_path(msg.get("file")), fmt)
        self._reply(ws, {"app_ev": "exported", "name": out.name, "path": str(out), "fmt": fmt})

    def _app_open(self, ws, msg):
        if not hasattr(os, "startfile"):
            raise ValueError("opening files works on Windows only")
        if msg.get("what") == "folder":
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(self.sessions_dir)
        else:
            os.startfile(self._session_path(msg.get("file")))

    @staticmethod
    def _area(msg):
        src = msg.get("src", "esri")
        bbox = [float(v) for v in msg["bbox"]]
        if len(bbox) != 4:
            raise ValueError("bbox is [south, west, north, east]")
        bbox = normalize_bbox(bbox)
        return src, bbox, int(msg["zmin"]), int(msg["zmax"])

    def _app_tiles_estimate(self, ws, msg):
        src, bbox, zmin, zmax = self._area(msg)
        problem = validate_area(src, bbox, zmin, zmax)
        total = count_tiles(bbox, zmin, zmax) if src in MAP_SOURCES else 0
        cached = self.tiles.count_cached(src, bbox, zmin, zmax) if not problem else None
        if problem is None and terrain_tiles(bbox):      # ground elevation comes along, for AGL
            total += terrain_tiles(bbox)
            cached += self.tiles.count_cached("terrain", bbox, TERRAIN_ZOOM, TERRAIN_ZOOM)
        self._reply(ws, {"app_ev": "tiles_estimate", "src": src, "total": total, "cached": cached,
                         "ok": problem is None, "problem": problem})

    def _app_tiles_download(self, ws, msg):
        src, bbox, zmin, zmax = self._area(msg)
        with self.lock:
            if self.tile_job and self.tile_job.state == "running":
                raise ValueError("a download is already running")
            self.tile_job = TileJob(self.tiles, src, bbox, zmin, zmax,
                                    lambda info: self._broadcast({"app_ev": "tiles", **info}), terrain=True)
        self.tile_job.start()

    def _app_tiles_cancel(self, ws, msg):
        if self.tile_job:
            self.tile_job.cancel()

    # --- INAV missions

    def _app_mission_load(self, ws, msg):
        text, name = msg.get("text"), str(msg.get("name") or "mission")[:120]
        if not isinstance(text, str):
            raise ValueError("no file")
        wps = mission_mod.parse(text)
        with self.lock:
            self.mission = {"name": name, "wps": wps, "summary": mission_mod.summary(wps)}
        self._broadcast({"app_ev": "mission", "mission": self.mission})

    def _app_mission_clear(self, ws, msg):
        with self.lock:
            self.mission = None
        self._broadcast({"app_ev": "mission", "mission": None})

    def _app_mission_upload(self, ws, msg):
        with self.lock:
            m, link, replaying = self.mission, self.link, self.player is not None
        if m is None:
            raise ValueError("open a .mission file first")
        if replaying:
            raise ValueError("replaying a recording: go back to live first")
        if link is None or self.link_info["state"] != "connected":
            raise ValueError("not connected to the Pi")
        if link.send(mission_mod.command(m["wps"])):
            self._notice(None, f"Mission {m['name']}: {len(m['wps'])} waypoints sent to the Pi")

    # --- Pi tools: update over the Pi's hotspot, diag.txt, joining the hotspot

    def _app_stage_clear(self, ws, msg):
        shutil.rmtree(self.staging, ignore_errors=True)
        self.staging.mkdir(parents=True, exist_ok=True)
        self._reply(ws, {"app_ev": "staged", "files": []})

    def _app_stage_file(self, ws, msg):
        rel = check_rel_path(str(msg.get("path")))
        data = base64.b64decode(str(msg.get("b64", "")), validate=True)
        if len(data) > 2_000_000:
            raise ValueError(f"{rel} is too big")
        out = self.staging / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        files = sorted(p.relative_to(self.staging).as_posix() for p in self.staging.rglob("*") if p.is_file())
        self._reply(ws, {"app_ev": "staged", "files": files})

    def _app_pi_job(self, ws, msg):
        what, host = msg.get("what"), check_host(str(msg.get("host") or DEFAULT_HOST))
        jobs = {"check": lambda: self.pitools.check(host),
                "key": lambda: self.pitools.install_key(host),
                "update": lambda: self.pitools.update(host, self.staging),
                "diag": lambda: self._diag(host)}
        if what not in jobs:
            raise ValueError(f"unknown job {what!r}")
        with self.lock:
            if self.pi_job and self.pi_job.is_alive():
                raise ValueError("another Pi job is still running")

            def run():
                self._broadcast({"app_ev": "pi_job", "what": what, "state": "running"})
                try:
                    ok = jobs[what]()
                    state = "failed" if ok is False else "done"
                except Exception as e:      # shown to the user, never fatal
                    self.pitools.say(f"{what} failed: {e}")
                    state = "failed"
                self._broadcast({"app_ev": "pi_job", "what": what, "state": state})

            self.pi_job = threading.Thread(target=run, name=f"pi-{what}", daemon=True)
            self.pi_job.start()

    def _diag(self, host):
        text = self.pitools.diag(host, self.data_dir / "diag.txt")
        self._broadcast({"app_ev": "diag", "text": text})
        return True

    def _netsh(self, *args) -> tuple[int, str]:
        if isinstance(self.pitools, FakePiTools):      # tests and desk runs never touch the PC's real Wi-Fi
            self.pitools.say("(fake) netsh wlan " + " ".join(args))
            return (0, "    SSID                   : HomeNet\n") if args[:2] == ("show", "interfaces") else (0, "")
        p = subprocess.run(["netsh", "wlan", *args], capture_output=True, text=True, errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=20)
        return p.returncode, (p.stdout or "") + (p.stderr or "")

    def _app_wlan(self, ws, msg):
        op = msg.get("op")
        if op == "join":
            _, out = self._netsh("show", "interfaces")
            m = re.search(r"^\s*SSID\s*:\s*(.+?)\s*$", out, re.M)
            if m and m.group(1) != "ELRS-GS":
                self.prev_ssid = m.group(1)
            rc, out = self._netsh("connect", "name=ELRS-GS", "ssid=ELRS-GS")
            if rc == 0:
                self.pitools.say("Joining the ELRS-GS hotspot (this PC has no internet while it's joined)")
            else:
                self.pitools.say("Windows has no saved ELRS-GS network yet: join ELRS-GS in the Wi-Fi list "
                                 "that just opened (the password is in the Pi's config.ini)")
                if hasattr(os, "startfile"):
                    os.startfile("ms-availablenetworks:")
        elif op == "rejoin":
            if not self.prev_ssid or not re.fullmatch(r"[^\x00-\x1f\"]{1,32}", self.prev_ssid):
                self.pitools.say("No earlier Wi-Fi network to go back to: pick one in Windows' Wi-Fi list")
                return
            rc, out = self._netsh("connect", f"name={self.prev_ssid}")
            self.pitools.say(f"Rejoining {self.prev_ssid}" if rc == 0 else f"Couldn't rejoin {self.prev_ssid}: {out.strip()[:200]}")
        else:
            raise ValueError(f"unknown wlan op {op!r}")

    # --- stepper bench test

    def _live_pos(self):
        """(pan, tilt) the Pi last reported, or None if it doesn't report it or the status is old."""
        with self.lock:
            st, t = self.live.status, self.status_t
        if not st or time.monotonic() - t > 2.0:
            return None
        trk = st.get("trk") or {}
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
        # with NORTH set the Pi's front_az is where the box points (compass), the same frame as MANUAL pan
        p = trk.get("front_az") if trk.get("north") and num(trk.get("front_az")) else trk.get("pan_deg")
        tl = trk.get("tilt_deg")
        if not num(p):
            return None
        return (float(p), float(tl) if num(tl) else None)     # tilt None: the box has no tilt feedback

    def _app_motor_test(self, ws, msg):
        with self.lock:
            replaying, link = self.player is not None, self.link
            trk = (self.live.status or {}).get("trk") or {}
        if replaying:
            raise ValueError("replaying a recording: go back to live first")
        if link is None or self.link_info["state"] != "connected":
            raise ValueError("not connected to the Pi")
        if trk.get("board") is False:
            raise ValueError("no tracker board connected")
        repeats = msg.get("repeats", 1)
        if isinstance(repeats, float) and repeats.is_integer():
            repeats = int(repeats)
        self._stop_motor("Stopped: a new test started")

        def on_progress(info):
            with self.lock:
                if self.motor is not test:
                    return
            self._broadcast({"app_ev": "motor", "motor": info})
            if info["state"] in ("done", "stopped", "failed") and info["note"]:
                lvl = "info" if info["state"] == "done" and not info["missed"] else "warn"
                self._notice(None, f"Motor test: {info['note']}", lvl)

        test = MotorTest(str(msg.get("pattern")), repeats, link.send, self._live_pos, on_progress)
        with self.lock:
            self.motor = test
        test.start()

    def _app_motor_stop(self, ws, msg):
        """Stop the test and hold the box where it is now."""
        self._stop_motor("Stopped")
        with self.lock:
            link = self.link
        pos = self._live_pos()
        if link is not None and pos is not None:
            link.send({"cmd": "trk", "op": "manual", "pan": pos[0], "tilt": pos[1]})

    def _stop_motor(self, note: str) -> None:
        with self.lock:
            test = self.motor
        if test is not None and test.state == "running":
            test.cancel(note)

    # --- helpers

    def _snapshot(self) -> dict:
        with self.lock:
            view = self.rview if self.player is not None and self.rview is not None else self.live
            return {"app_ev": "snapshot", "settings": self.settings, "link": self.link_info,
                    "replay": self.player.info() if self.player else None,
                    "recording": self.recorder.info(),
                    "tiles": self.tile_job.info() if self.tile_job else None,
                    "motor": self.motor.info() if self.motor else None,
                    "mission": self.mission,
                    **view.snapshot()}

    def _broadcast(self, obj: dict) -> None:
        data = json.dumps(obj)
        with self.lock:
            for ws in list(self.clients):
                try:
                    ws.send(data)
                except (OSError, Closed):
                    self.clients.discard(ws)

    def _reply(self, ws, obj: dict) -> None:
        try:
            ws.send(json.dumps(obj))
        except (OSError, Closed):
            pass

    def _notice(self, ws, text: str, level: str = "info") -> None:
        msg = {"ev": "app", "text": text, "level": level, "t": round(time.time(), 3)}
        if ws is None:
            self._broadcast(msg)
        else:
            self._reply(ws, msg)

    def _save(self) -> None:
        if self.save_settings:
            try:
                settings_mod.save(self.settings, self.settings_path)
            except OSError:
                pass
