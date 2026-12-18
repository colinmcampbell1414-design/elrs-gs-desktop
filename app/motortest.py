"""Stepper bench test: drive the tracker through a pattern of pan/tilt positions.

Each step sends {"cmd":"trk","op":"manual","pan":..,"tilt":..}. If the Pi reports
where the box is (trk.pan_deg / trk.tilt_deg), the step waits until the box gets
within TOL degrees and times the move; a move that doesn't arrive in time is
reported (a stall or missed steps). Without a reported position the steps are
timed blind. Runs on its own thread; cancel() stops it between waits.
"""
from __future__ import annotations

import threading
import time

TOL = 1.5          # degrees: "arrived"
TIMEOUT = 15.0     # seconds for one move
BLIND_WAIT = 3.0   # seconds per step when the Pi doesn't report a position
DWELL = 1.0        # seconds to hold each position once there
POLL = 0.05
MAX_REPEATS = 20

PATTERNS: dict[str, tuple[str, list[tuple[float, float]]]] = {
    "pan_sweep": ("Pan sweep: 0, 90, 180, 270, back to 0",
                  [(0, 0), (90, 0), (180, 0), (270, 0), (0, 0)]),
    "tilt_sweep": ("Tilt sweep: 0, 30, 60, 90, back to 0",
                   [(0, 0), (0, 30), (0, 60), (0, 90), (0, 0)]),
    "both": ("Pan and tilt together",
             [(0, 0), (90, 45), (180, 90), (270, 45), (0, 0)]),
    "pan_repeat": ("Pan 0 to 90 and back: check it returns to the same mark",
                   [(0, 0), (90, 0), (0, 0)]),
    "tilt_repeat": ("Tilt 0 to 60 and back: check it returns to the same mark",
                    [(0, 0), (0, 60), (0, 0)]),
    "fine": ("Pan 1° steps to 10° and back: check small moves",
             [(0, 0)] + [(float(i), 0) for i in range(1, 11)] + [(0, 0)]),
}


def steps_for(pattern: str, repeats: int = 1) -> list[tuple[float, float]]:
    if pattern not in PATTERNS:
        raise ValueError(f"unknown pattern {pattern!r}")
    if not isinstance(repeats, int) or not 1 <= repeats <= MAX_REPEATS:
        raise ValueError(f"repeats must be 1 to {MAX_REPEATS}")
    pts = PATTERNS[pattern][1]
    out = list(pts)
    for _ in range(repeats - 1):
        out += pts[1:] if pts[0] == pts[-1] else pts
    return out


def pan_error(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


class MotorTest:
    """send(dict) -> bool sends a Pi command; get_pos() -> (pan, tilt) or None;
    on_progress(info) gets every change of state (on the test's thread)."""

    def __init__(self, pattern: str, repeats: int, send, get_pos, on_progress,
                 dwell: float = DWELL, timeout: float = TIMEOUT, blind_wait: float = BLIND_WAIT,
                 tol: float = TOL, clock=time.monotonic):
        self.pattern = pattern
        self.steps = steps_for(pattern, repeats)
        self.repeats = repeats
        self.send, self.get_pos, self.on_progress = send, get_pos, on_progress
        self.dwell, self.timeout, self.blind_wait, self.tol = dwell, timeout, blind_wait, tol
        self.clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.state = "idle"     # running | done | stopped | failed
        self.idx = 0
        self.results: list[dict] = []
        self.note = ""

    def info(self) -> dict:
        target = self.steps[self.idx] if self.state == "running" and self.idx < len(self.steps) else None
        reached = [r for r in self.results if r.get("ok")]
        return {"state": self.state, "pattern": self.pattern, "title": PATTERNS[self.pattern][0],
                "repeats": self.repeats, "step": self.idx + (1 if self.state == "running" else 0),
                "total": len(self.steps), "target": target, "results": self.results[-30:],
                "reached": len(reached), "missed": sum(1 for r in self.results if r.get("ok") is False),
                "slowest": max((r["secs"] for r in reached), default=None), "note": self.note}

    def start(self) -> "MotorTest":
        self.state = "running"
        self._thread = threading.Thread(target=self._run, name="motor-test", daemon=True)
        self._thread.start()
        return self

    def cancel(self, note: str = "Stopped") -> None:
        if self.state == "running":
            self.note = note
            self._stop.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _emit(self) -> None:
        try:
            self.on_progress(self.info())
        except Exception:
            pass

    def _run(self) -> None:
        self._emit()
        try:
            for i, (pan, tilt) in enumerate(self.steps):
                self.idx = i
                self._emit()
                if not self.send({"cmd": "trk", "op": "manual", "pan": pan, "tilt": tilt}):
                    self.state, self.note = "failed", "Couldn't send to the Pi"
                    return
                res = self._wait_arrival(pan, tilt)
                if res is None:
                    self.state = "stopped"
                    return
                self.results.append({"pan": pan, "tilt": tilt, **res})
                self._emit()
                if self._stop.wait(self.dwell):
                    self.state = "stopped"
                    return
            self.state = "done"
            r = self.info()
            if r["missed"]:
                self.note = f"{r['missed']} of {len(self.steps)} moves didn't arrive"
            elif any(x.get("ok") is None for x in self.results):
                self.note = "No position reported by the Pi: watch the box"
            else:
                self.note = f"All {len(self.steps)} moves arrived" + (
                    f", slowest {r['slowest']:.1f} s" if r["slowest"] is not None else "")
        finally:
            if self.state == "running":
                self.state = "failed"
            self.idx = min(self.idx, len(self.steps) - 1)
            self._emit()

    def _wait_arrival(self, pan: float, tilt: float) -> dict | None:
        """{"ok": True/False/None, "secs":.., "at": [pan, tilt]}; None if cancelled."""
        t0 = self.clock()
        pos = None
        while True:
            pos = self.get_pos()
            secs = self.clock() - t0
            if pos is not None and pan_error(pos[0], pan) <= self.tol and (pos[1] is None or abs(pos[1] - tilt) <= self.tol):
                return {"ok": True, "secs": round(secs, 2), "at": [round(pos[0], 1), None if pos[1] is None else round(pos[1], 1)]}
            if pos is None and secs >= self.blind_wait:
                return {"ok": None, "secs": round(secs, 2), "at": None}
            if secs >= self.timeout:
                return {"ok": False, "secs": round(secs, 2),
                        "at": None if pos is None else [round(pos[0], 1), None if pos[1] is None else round(pos[1], 1)]}
            if self._stop.wait(POLL):
                return None
