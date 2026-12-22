"""Link to the ELRS-GS Pi: Bluetooth RFCOMM socket, a COM port, or TCP (fake_pi).

JSON lines both ways. The first line sent on every connection is the hello that
switches that connection on the Pi from raw CRSF to JSON. A background thread
connects, reads, and reconnects with backoff when the link drops or goes quiet.

CLI:
    python -m app.link [target] [--list] [--raw] [--every N] [--send JSON] [--seconds S]

    target: auto (default: the paired device named ELRS-GS)
            AA:BB:CC:DD:EE:FF or bt://AA:BB:CC:DD:EE:FF   RFCOMM socket, channel 1
            COM7                                          the paired device's outgoing COM port
            tcp://127.0.0.1:5761                          tools/fake_pi.py
"""
from __future__ import annotations

import argparse
import json
import queue
import re
import socket
import sys
import threading
import time
from typing import Callable

HELLO = {"cmd": "hello", "app": "desktop", "v": 1}
DEVICE_NAME = "ELRS-GS"
RFCOMM_CHANNEL = 1
MAX_LINE = 64 * 1024     # a status line is ~1 KB; a "line" this long is junk
STALE_S = 3.0            # the Pi sends 4 lines/s, so 3 s of silence means the link is gone
HELLO_TIMEOUT_S = 6.0    # connected, but no JSON came back after hello
POLL_S = 0.1             # read timeout; also the longest a queued command waits to go out

_MAC = re.compile(r"^[0-9A-Fa-f]{2}([:-]?)[0-9A-Fa-f]{2}(\1[0-9A-Fa-f]{2}){4}$")


class LinkError(Exception):
    """A connection attempt failed in a way that is worth retrying later."""


# --- framing -----------------------------------------------------------------

class LineFramer:
    """Bytes in, complete lines out. A line longer than max_line is dropped whole."""

    def __init__(self, max_line: int = MAX_LINE):
        self.max_line = max_line
        self.buf = bytearray()
        self.discarding = False   # inside an over-long line: skip to its end
        self.too_long = 0

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        lines = []
        while True:
            i = self.buf.find(b"\n")
            if i < 0:
                if len(self.buf) > self.max_line:
                    if not self.discarding:
                        self.too_long += 1
                    self.discarding = True
                    self.buf.clear()
                return lines
            line = bytes(self.buf[:i])
            del self.buf[: i + 1]
            if self.discarding:
                self.discarding = False
                continue
            if len(line) > self.max_line:
                self.too_long += 1
                continue
            line = line.strip()
            if line:
                lines.append(line)


def parse_line(line: bytes) -> dict | None:
    """One JSON object, or None for anything else (raw CRSF, noise, a bare value).

    Raw CRSF bytes sent just before the switch to JSON have no newline, so they
    end up in front of the first JSON line: skip anything before the first '{'."""
    i = line.find(b"{")
    if i < 0:
        return None
    try:
        obj = json.loads(line[i:].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def encode(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n"


class Backoff:
    """Reconnect delays: first, first*factor, ... up to cap. reset() after a good connection."""

    def __init__(self, first: float = 0.5, factor: float = 2.0, cap: float = 10.0):
        self.first, self.factor, self.cap = first, factor, cap
        self.cur = first

    def next(self) -> float:
        d = self.cur
        self.cur = min(self.cur * self.factor, self.cap)
        return d

    def reset(self) -> None:
        self.cur = self.first


# --- targets and transports --------------------------------------------------

def _norm_mac(s: str) -> str:
    h = re.sub(r"[:-]", "", s).upper()
    return ":".join(h[i:i + 2] for i in range(0, 12, 2))


def parse_target(target: str | None) -> tuple[str, object]:
    """'auto' | MAC | bt://MAC | bt://NAME | COMn | /dev/... | tcp://host:port -> (kind, arg)."""
    t = (target or "auto").strip()
    if t.lower().endswith("#crsf"):
        t = t[:-5].strip() or "auto"
    low = t.lower()
    if low == "auto":
        return "auto", DEVICE_NAME
    if low.startswith("tcp://"):
        host, _, port = t[6:].rpartition(":")
        if not host or not port.isdigit():
            raise ValueError(f"bad target {target!r}: use tcp://host:port")
        return "tcp", (host, int(port))
    if low.startswith("bt://"):
        rest = t[5:]
        if _MAC.match(rest):
            return "bt", (_norm_mac(rest), RFCOMM_CHANNEL)
        if rest:
            return "auto", rest
        raise ValueError(f"bad target {target!r}")
    if _MAC.match(t):
        return "bt", (_norm_mac(t), RFCOMM_CHANNEL)
    m = re.fullmatch(r"(?i)(com\d+|/dev/\S+?)(?:@(\d{4,7}))?", t)
    if m:
        port = m.group(1).upper() if m.group(1).lower().startswith("com") else m.group(1)
        return "serial", port + (f"@{m.group(2)}" if m.group(2) else "")
    raise ValueError(f"bad target {target!r}: use auto, a Bluetooth address, COMn[@baud] or tcp://host:port")


def is_crsf(target: str | None) -> bool:
    """'...#crsf': read raw CRSF telemetry like mwp (no hello, no Pi commands)."""
    return (target or "").strip().lower().endswith("#crsf")


def all_com_ports() -> list[dict]:
    """Every serial port, as mwp lists them."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    out = []
    for p in sorted(list_ports.comports(), key=lambda p: (len(p.device), p.device)):
        hw = (p.hwid or "").upper()
        out.append({"port": p.device, "desc": p.description or "", "bt": "BTHENUM" in hw})
    return out


def describe_target(kind: str, arg) -> str:
    if kind == "tcp":
        return f"tcp {arg[0]}:{arg[1]}"
    if kind == "bt":
        return f"Bluetooth {arg[0]}"
    if kind == "auto":
        return f"paired device {arg}"
    return str(arg)


def paired_devices() -> list[tuple[str, str]]:
    """(address, name) of every Bluetooth device paired with this PC. Windows only."""
    try:
        import winreg
    except ImportError:
        return []
    path = r"SYSTEM\CurrentControlSet\Services\BTHPORT\Parameters\Devices"
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
    except OSError:
        return []
    out = []
    with root:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            if not re.fullmatch(r"[0-9A-Fa-f]{12}", sub):
                continue
            name = ""
            try:
                with winreg.OpenKey(root, sub) as k:
                    raw, _ = winreg.QueryValueEx(k, "Name")
                name = raw.split(b"\0", 1)[0].decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            except OSError:
                pass
            out.append((_norm_mac(sub), name))
    return out


def bluetooth_com_ports() -> list[tuple[str, str, str]]:
    """(port, address, 'outgoing'|'incoming') for the Bluetooth serial COM ports."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    out = []
    for p in list_ports.comports():
        hw = (p.hwid or "").upper()
        if "BTHENUM" not in hw:
            continue
        m = re.search(r"&([0-9A-F]{12})_", hw)
        mac = m.group(1) if m else ""
        direction = "outgoing" if mac and mac != "0" * 12 else "incoming"
        out.append((p.device, _norm_mac(mac) if mac else "", direction))
    return out


def resolve(kind: str, arg) -> tuple[str, object]:
    """Turn 'auto' (a device name) into a Bluetooth address, or its COM port without RFCOMM sockets."""
    if kind != "auto":
        return kind, arg
    want = str(arg).lower()
    macs = [mac for mac, name in paired_devices() if name.lower() == want]
    if not macs:
        raise LinkError(f"no paired Bluetooth device named {arg}: pair the Pi in Windows Bluetooth settings")
    if hasattr(socket, "AF_BLUETOOTH"):
        return "bt", (macs[0], RFCOMM_CHANNEL)
    for port, mac, direction in bluetooth_com_ports():
        if mac == macs[0] and direction == "outgoing":
            return "serial", port
    raise LinkError(f"{arg} is paired but has no outgoing COM port")


class _SocketTransport:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        sock.settimeout(POLL_S)

    def read(self) -> bytes:
        try:
            data = self.sock.recv(4096)
        except socket.timeout:
            return b""
        if not data:
            raise ConnectionError("closed by the other end")
        return data

    def write(self, data: bytes) -> None:
        self.sock.sendall(data)

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class _SerialTransport:
    def __init__(self, port):
        self.port = port

    def read(self) -> bytes:
        return self.port.read(self.port.in_waiting or 1)

    def write(self, data: bytes) -> None:
        self.port.write(data)

    def close(self) -> None:
        try:
            self.port.close()
        except Exception:
            pass


def open_transport(kind: str, arg, timeout: float = 10.0):
    if kind == "tcp":
        return _SocketTransport(socket.create_connection(arg, timeout=timeout))
    if kind == "bt":
        if not hasattr(socket, "AF_BLUETOOTH"):
            raise LinkError("this Python has no Bluetooth sockets: use the COM port instead")
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        s.settimeout(timeout)
        try:
            s.connect(arg)
        except OSError:
            s.close()
            raise
        return _SocketTransport(s)
    if kind == "serial":
        import serial  # pyserial
        port, _, baud = str(arg).partition("@")
        return _SerialTransport(serial.Serial(port, int(baud or 115200), timeout=POLL_S, write_timeout=2))
    raise ValueError(f"unknown transport {kind!r}")


KEEP_MAX_AGE_S = 1.0


def describe_cmd(cmd: dict) -> str:
    name = str(cmd.get("cmd", "?"))
    return f"{name} {cmd['op']}" if "op" in cmd else name


# --- the link ----------------------------------------------------------------

class Link:
    """Keeps a connection to the Pi up. Callbacks run on the link thread (or the
    caller's thread, for the "not sent" warnings from send()).

    on_message(obj): every JSON object from the Pi, plus local {"ev":"link",...} notices.
    on_state(state, detail): state is connecting | connected | waiting | stopped.
    """

    def __init__(self, target: str = "auto",
                 on_message: Callable[[dict], None] | None = None,
                 on_state: Callable[[str, str], None] | None = None, *,
                 backoff: Backoff | None = None, stale_s: float = STALE_S,
                 hello_timeout_s: float = HELLO_TIMEOUT_S, connect_timeout_s: float = 10.0):
        parse_target(target)  # a bad target fails here, not later on the thread
        self.target = target
        self.on_message = on_message or (lambda m: None)
        self.on_state = on_state or (lambda s, d: None)
        self.backoff = backoff or Backoff()
        self.stale_s = stale_s
        self.hello_timeout_s = hello_timeout_s
        self.connect_timeout_s = connect_timeout_s
        self.state, self.detail = "idle", ""
        self.connected = False
        self.last_rx: float | None = None   # time.time() of the last JSON line
        self.stats = dict(lines=0, junk=0, too_long=0, connects=0, drops=0, tx=0, tx_dropped=0)
        self._lock = threading.Lock()
        self._session = 0                   # bumps on every disconnect; stale sends are dropped
        self._q: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._up = threading.Event()
        self._thread: threading.Thread | None = None

    # public

    def start(self) -> "Link":
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="elrs-link", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)

    def wait_connected(self, timeout: float | None = None) -> bool:
        return self._up.wait(timeout)

    def send(self, cmd: dict) -> bool:
        """Queue a command for the Pi. While disconnected it is dropped with a notice,
        never kept to be sent late: a jog or NORTH from a minute ago must not run."""
        if is_crsf(self.target):
            self._notice("Raw CRSF mode (like mwp) is telemetry only: connect in ELRS-GS mode for tracker and plane commands", "warn")
            return False
        data = encode(cmd)
        with self._lock:
            ok = self.connected
            if ok:
                # a camera "keep" means "the app is alive now": never deliver one late
                keep = cmd.get("cmd") == "cam" and cmd.get("keep")
                self._q.put((self._session, data, time.monotonic() + KEEP_MAX_AGE_S if keep else None))
        if not ok:
            self.stats["tx_dropped"] += 1
            self._notice(f"Not connected: {describe_cmd(cmd)} was not sent", "warn")
        return ok

    # thread

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                kind, arg = resolve(*parse_target(self.target))
                self._set_state("connecting", describe_target(kind, arg))
                t = open_transport(kind, arg, self.connect_timeout_s)
            except (OSError, LinkError) as e:
                self._retry(str(e) or type(e).__name__)
                continue
            reason = ""
            try:
                self._session_loop(t, describe_target(kind, arg))
            except (OSError, ConnectionError) as e:   # serial.SerialException is an OSError
                reason = str(e) or type(e).__name__
            finally:
                self._end_session(t, reason)
            if not self._stop.is_set():
                self._retry(reason)
        self._set_state("stopped", "")

    def _session_loop(self, t, desc: str) -> None:
        if is_crsf(self.target):
            return self._crsf_loop(t, desc + " · raw CRSF")
        framer = LineFramer()
        t.write(encode(HELLO))
        started = last = time.monotonic()
        got_json = False
        while not self._stop.is_set():
            self._flush(t)
            data = t.read()
            now = time.monotonic()
            for line in framer.feed(data) if data else ():
                obj = parse_line(line)
                if obj is None:
                    self.stats["junk"] += 1
                    continue
                last = now
                if not got_json:
                    got_json = True
                    with self._lock:
                        self.connected = True
                    self._up.set()
                    self.stats["connects"] += 1
                    self.backoff.reset()
                    self._set_state("connected", desc)
                self.stats["lines"] += 1
                self.last_rx = time.time()
                self._deliver(obj)
            self.stats["too_long"] = framer.too_long
            if got_json and now - last > self.stale_s:
                raise ConnectionError(f"no data for {now - last:.1f} s")
            if not got_json and now - started > self.hello_timeout_s:
                raise ConnectionError("no answer to hello (is this the ELRS-GS Pi?)")

    def _crsf_loop(self, t, desc: str) -> None:
        """mwp-style: no hello, decode CRSF telemetry, hand on a status 4 times a second."""
        from app.crsf import Parser, Telemetry
        parser, tele = Parser(), Telemetry()
        started = last = next_status = time.monotonic()
        up = False
        while not self._stop.is_set():
            while not self._q.empty():          # no Pi commands on a raw CRSF port
                try:
                    self._q.get_nowait()
                    self.stats["tx_dropped"] += 1
                except queue.Empty:
                    break
            data = t.read()
            now = time.monotonic()
            frames = parser.feed(data) if data else []
            for ftype, payload in frames:
                tele.update(ftype, payload)
            if frames:
                last = now
                if not up:
                    up = True
                    with self._lock:
                        self.connected = True
                    self._up.set()
                    self.stats["connects"] += 1
                    self.backoff.reset()
                    self._set_state("connected", desc)
            if up and now >= next_status:
                next_status = now + 0.25
                self.stats["lines"] += 1
                self.last_rx = time.time()
                self._deliver({**tele.status(), "crc_bad": parser.bad})
            if up and now - last > self.stale_s:
                raise ConnectionError(f"no CRSF frames for {now - last:.1f} s")
            if not up and now - started > self.hello_timeout_s:
                raise ConnectionError("no CRSF frames: wrong port or baud rate?")

    def _flush(self, t) -> None:
        while True:
            try:
                sid, data, deadline = self._q.get_nowait()
            except queue.Empty:
                return
            if sid != self._session or (deadline is not None and time.monotonic() > deadline):
                self.stats["tx_dropped"] += 1
                continue
            t.write(data)
            self.stats["tx"] += 1

    def _end_session(self, t, reason: str) -> None:
        with self._lock:
            was_up = self.connected
            self.connected = False
            self._session += 1
        self._up.clear()
        t.close()
        lost = 0
        while True:
            try:
                self._q.get_nowait()
                lost += 1
            except queue.Empty:
                break
        self.stats["tx_dropped"] += lost
        if was_up and not self._stop.is_set():
            self.stats["drops"] += 1
            self._notice(f"Link lost: {reason or 'closed'}", "warn")
        if lost:
            self._notice(f"{lost} command(s) not sent: the link dropped", "warn")

    def _retry(self, reason: str) -> None:
        d = self.backoff.next()
        self._set_state("waiting", f"{reason}; retrying in {d:.1f} s")
        self._stop.wait(d)

    def _set_state(self, state: str, detail: str) -> None:
        self.state, self.detail = state, detail
        try:
            self.on_state(state, detail)
        except Exception as e:  # a UI bug must not kill the link
            print(f"link: on_state failed: {e!r}", file=sys.stderr)

    def _deliver(self, obj: dict) -> None:
        try:
            self.on_message(obj)
        except Exception as e:
            print(f"link: on_message failed: {e!r}", file=sys.stderr)

    def _notice(self, text: str, level: str = "info") -> None:
        self._deliver({"ev": "link", "text": text, "level": level, "t": time.time()})


# --- CLI ---------------------------------------------------------------------

def summarize(msg: dict) -> str:
    if "ev" in msg:
        text = msg.get("text")
        if text is None:
            text = json.dumps({k: v for k, v in msg.items() if k != "ev"})[:160]
        level = msg.get("level")
        return f"[{msg['ev']}{' ' + level if level else ''}] {text}"
    parts = []
    lk = msg.get("link") or {}
    if lk:
        parts.append(f"LQ {lk.get('lq', '?')} RSSI {lk.get('rssi1', lk.get('rssi', '?'))}")
    bat = msg.get("bat") or {}
    if bat:
        parts.append(f"{bat.get('v', '?')} V")
    gps = msg.get("gps") or {}
    if gps:
        parts.append(f"{gps.get('sats', '?')} sats alt {gps.get('alt', '?')}")
    fm = msg.get("fm") or {}
    if fm:
        parts.append(str(fm.get("mode", "?")))
    trk = msg.get("trk") or {}
    if trk:
        parts.append(f"trk {trk.get('mode', '?')}: {trk.get('why', '')}")
    parts.append(f"{len(encode(msg))} B")
    return "status  " + " | ".join(parts)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.link",
                                 description="Connect to the ELRS-GS Pi and print what it sends.")
    ap.add_argument("target", nargs="?", help="auto | Bluetooth address | COMn | tcp://host:port "
                                              "(default: the saved setting, else auto)")
    ap.add_argument("--list", action="store_true", help="list paired Bluetooth devices and COM ports, then exit")
    ap.add_argument("--raw", action="store_true", help="print every line as JSON")
    ap.add_argument("--every", type=int, default=4, help="print every Nth status (default 4: once a second)")
    ap.add_argument("--send", action="append", default=[], metavar="JSON",
                    help="a command to send each time the link comes up (repeatable)")
    ap.add_argument("--seconds", type=float, default=0, help="exit after this long (default: run until Ctrl+C)")
    args = ap.parse_args(argv)

    if args.list:
        devs = paired_devices()
        print("Paired Bluetooth devices:" if devs else "No paired Bluetooth devices found.")
        for mac, name in devs:
            print(f"  {mac}  {name}{'   <- the Pi' if name.lower() == DEVICE_NAME.lower() else ''}")
        ports = bluetooth_com_ports()
        print("Bluetooth COM ports:" if ports else "No Bluetooth COM ports found.")
        for port, mac, direction in ports:
            print(f"  {port}  {direction}  {mac}")
        print(f"RFCOMM sockets in this Python: {'yes' if hasattr(socket, 'AF_BLUETOOTH') else 'no'}")
        return 0

    target = args.target
    if target is None:
        from app import settings
        target = settings.load().get("target") or "auto"
    try:
        sends = [json.loads(s) for s in args.send]
    except ValueError as e:
        ap.error(f"--send: {e}")

    def stamp() -> str:
        return time.strftime("%H:%M:%S")

    n = 0

    def on_message(msg: dict) -> None:
        nonlocal n
        if args.raw:
            print(json.dumps(msg), flush=True)
            return
        if "ev" not in msg:
            n += 1
            if args.every > 1 and n % args.every != 1:
                return
        print(f"{stamp()} {summarize(msg)}", flush=True)

    link = Link(target, on_message, None)

    def on_state(state: str, detail: str) -> None:
        print(f"{stamp()} -- {state}: {detail}", flush=True)
        if state == "connected":
            for cmd in sends:
                link.send(cmd)

    link.on_state = on_state
    link.start()
    try:
        end = time.monotonic() + args.seconds if args.seconds else None
        while end is None or time.monotonic() < end:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        link.stop()
    s = link.stats
    print(f"{stamp()} -- {s['lines']} lines, {s['junk']} junk, {s['connects']} connects, "
          f"{s['drops']} drops, {s['tx']} sent, {s['tx_dropped']} not sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
