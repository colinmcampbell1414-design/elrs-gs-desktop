"""Recording every message from the Pi to sessions/<date-time>.jsonl, and replaying it.

File format: one line per message, {"t": unix time, "m": <the message as the Pi sent it>}.
"""
from __future__ import annotations

import bisect
import json
import threading
import time
from pathlib import Path
from typing import Callable

Record = tuple[float, dict]


class Recorder:
    """Writes messages to a new file per app run (and per re-enable). Line-buffered, so a
    crash loses at most the line being written."""

    def __init__(self, folder: Path, enabled: bool = True):
        self.folder = Path(folder)
        self.enabled = enabled
        self.path: Path | None = None
        self.lines = 0
        self._f = None
        self._lock = threading.Lock()

    def write(self, msg: dict, t: float | None = None) -> None:
        with self._lock:
            if not self.enabled:
                return
            if self._f is None:
                self._open()
            self._f.write(json.dumps({"t": round(time.time() if t is None else t, 3), "m": msg},
                                     separators=(",", ":")) + "\n")
            self.lines += 1

    def _open(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        stem = time.strftime("%Y-%m-%d_%H%M%S")
        path, n = self.folder / f"{stem}.jsonl", 1
        while path.exists():
            path, n = self.folder / f"{stem}_{n}.jsonl", n + 1
        self.path, self.lines = path, 0
        self._f = open(path, "a", encoding="utf-8", buffering=1)

    def set_enabled(self, on: bool) -> None:
        with self._lock:
            self.enabled = on
            if not on:
                self._close()

    def close(self) -> None:
        with self._lock:
            self._close()

    def _close(self) -> None:
        if self._f is not None:
            self._f.close()
            self._f = None

    def info(self) -> dict:
        with self._lock:
            return {"enabled": self.enabled, "file": self.path.name if self._f and self.path else None,
                    "lines": self.lines if self._f else 0}


def load_session(path: Path) -> list[Record]:
    """All records of a session file, skipping damaged lines (e.g. the last one after a crash)."""
    out: list[Record] = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                r = json.loads(line)
                t, m = float(r["t"]), r["m"]
            except (ValueError, KeyError, TypeError):
                continue
            if isinstance(m, dict):
                out.append((t, m))
    out.sort(key=lambda r: r[0])
    return out


def _first_last_t(path: Path) -> tuple[float | None, float | None]:
    def t_of(line: bytes):
        try:
            return float(json.loads(line)["t"])
        except (ValueError, KeyError, TypeError):
            return None

    with open(path, "rb") as f:
        first = None
        for line in f:
            first = t_of(line)
            if first is not None:
                break
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 65536))
        last = None
        for line in reversed(f.read().splitlines()):
            last = t_of(line)
            if last is not None:
                break
    return first, last


def list_sessions(folder: Path) -> list[dict]:
    folder = Path(folder)
    items = []
    for p in sorted(folder.glob("*.jsonl"), reverse=True):
        try:
            first, last = _first_last_t(p)
            size = p.stat().st_size
        except OSError:
            continue
        items.append({"name": p.name, "size": size, "start": first,
                      "duration": (last - first) if first is not None and last is not None else 0})
    return items


class Player:
    """Replays records in a thread at 0.25x–50x. All emits, seeks and progress callbacks
    happen on the player thread, in order.

    emit(t, msg): one record, as it comes due.
    on_seek(idx): playback jumped; records[:idx] are "already played" (rebuild the view from them).
    on_progress(info): a few times a second, and on every state change.
    """

    def __init__(self, records: list[Record], emit: Callable[[float, dict], None],
                 on_seek: Callable[[int], None], on_progress: Callable[[dict], None],
                 speed: float = 1.0, name: str = ""):
        if not records:
            raise ValueError("the recording is empty")
        self.records = records
        self.times = [t for t, _ in records]
        self.t0 = self.times[0]
        self.length = self.times[-1] - self.t0
        self.emit, self.on_seek, self.on_progress = emit, on_seek, on_progress
        self.name = name
        self.speed = speed
        self.pos = 0.0
        self.idx = 0
        self.paused = False
        self.ended = False
        self._seek: float | None = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def info(self) -> dict:
        state = "ended" if self.ended else "paused" if self.paused else "playing"
        return {"file": self.name, "state": state, "pos": round(self.pos, 2),
                "len": round(self.length, 2), "speed": self.speed}

    def start(self) -> "Player":
        self._thread = threading.Thread(target=self._run, name="replay", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(2)

    def play(self) -> None:
        if self.ended:
            self._seek = 0.0
        self.paused = False

    def pause(self) -> None:
        self.paused = True

    def set_speed(self, speed: float) -> None:
        self.speed = min(50.0, max(0.25, float(speed)))

    def seek(self, pos: float) -> None:
        self._seek = min(self.length, max(0.0, float(pos)))

    def _run(self) -> None:
        last = time.monotonic()
        last_info = None
        last_prog = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            dt, last = now - last, now
            seek, self._seek = self._seek, None
            if seek is not None:
                self.pos = seek
                self.idx = bisect.bisect_right(self.times, self.t0 + seek)
                self.ended = False
                self.on_seek(self.idx)
            elif not self.paused:
                self.pos = min(self.length, self.pos + dt * self.speed)
                n = len(self.records)
                while self.idx < n and self.times[self.idx] - self.t0 <= self.pos:
                    if self._stop.is_set():
                        return
                    self.emit(*self.records[self.idx])
                    self.idx += 1
                if self.idx >= n:
                    self.ended, self.paused = True, True
            info = self.info()
            if info != last_info and (now - last_prog >= 0.25 or info["state"] != (last_info or {}).get("state")
                                      or seek is not None):
                self.on_progress(info)
                last_info, last_prog = info, now
            self._stop.wait(0.03)
