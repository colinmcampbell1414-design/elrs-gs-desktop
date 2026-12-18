"""Raw CRSF telemetry (mwp-style) decoding, targets with baud / #crsf, and the link's CRSF mode."""
import socket
import struct
import threading
import time

from app import crsf
from app.link import Backoff, Link, is_crsf, parse_target


def gps_frame(lat=47.398, lon=8.547, kmh=72.0, hdg=90.0, alt=420, sats=6):
    return crsf.frame(0x02, struct.pack(">iiHHHB", round(lat * 1e7), round(lon * 1e7), round(kmh * 10),
                                        round(hdg * 100), alt + 1000, sats))


def all_frames():
    return (gps_frame()
            + crsf.frame(0x08, struct.pack(">HH", 166, 123) + (1500).to_bytes(3, "big") + bytes([80]))
            + crsf.frame(0x14, struct.pack(">BBBbBBBBBb", 60, 65, 98, 7, 0, 5, 3, 70, 100, 9))
            + crsf.frame(0x1E, struct.pack(">hhh", 1745, -3491, 15708))
            + crsf.frame(0x21, b"ANGL\0")
            + crsf.frame(0x09, struct.pack(">H", 10000 + 1234) + struct.pack(">b", 20)))


def test_decodes_mwp_telemetry():
    clock = type("C", (), {"t": 100.0})()
    p, tel = crsf.Parser(), crsf.Telemetry(clock=lambda: clock.t)
    data = b"\x00\xff junk" + all_frames()
    frames = p.feed(data[:20]) + p.feed(data[20:])      # split mid-frame
    assert len(frames) == 6 and p.bad == 0
    for f in frames:
        tel.update(*f)
    st = tel.status()
    assert st["air"] and st["src"] == "crsf"
    g = st["gps"]
    assert (round(g["lat"], 4), round(g["lon"], 4), g["sats"], g["alt"], g["spd"], g["hdg"]) == (47.398, 8.547, 6, 420, 20.0, 90.0)
    assert st["bat"] == {"v": 16.6, "a": 12.3, "mah": 1500, "pct": 80, "age": 0.0}
    assert (st["link"]["rssi1"], st["link"]["lq"], st["link"]["snr"], st["link"]["pwr"]) == (-60, 98, 7, 100)
    assert (st["att"]["pitch"], st["att"]["roll"], st["att"]["yaw"]) == (10.0, -20.0, 90.0)
    assert st["fm"]["mode"] == "ANGL" and st["baro"]["alt"] == 123.4 and st["vario"]["v"] > 0
    clock.t += 5
    assert not tel.status()["air"] and tel.status()["gps"]["age"] == 5.0


def test_bad_crc_is_skipped():
    f = bytearray(gps_frame())
    f[5] ^= 0xFF
    p = crsf.Parser()
    assert p.feed(bytes(f) + gps_frame()) and p.bad >= 1 and p.good == 1


def test_targets_with_baud_and_crsf():
    assert parse_target("COM9") == ("serial", "COM9")
    assert parse_target("com5@420000") == ("serial", "COM5@420000")
    assert parse_target("COM5@420000#crsf") == ("serial", "COM5@420000")
    assert parse_target("auto#crsf") == ("auto", "ELRS-GS")
    assert is_crsf("COM5@420000#crsf") and not is_crsf("COM5")


def test_link_in_crsf_mode_sends_no_hello_and_gives_status():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    got_hello = []

    def pi():
        c, _ = srv.accept()
        c.settimeout(0.05)
        end = time.monotonic() + 3
        while time.monotonic() < end:
            try:
                if c.recv(100):
                    got_hello.append(True)
            except socket.timeout:
                pass
            except OSError:
                break
            try:
                c.sendall(all_frames())
            except OSError:
                break
            time.sleep(0.1)
        c.close()

    threading.Thread(target=pi, daemon=True).start()
    msgs = []
    link = Link(f"tcp://127.0.0.1:{port}#crsf", msgs.append, lambda s, d: None, backoff=Backoff(0.05, 2, 0.3)).start()
    try:
        assert link.wait_connected(3)
        time.sleep(0.8)
        st = [m for m in msgs if "gps" in m]
        assert st and st[-1]["gps"]["sats"] == 6 and st[-1]["air"]
        assert not link.send({"cmd": "trk", "op": "north"})
        assert any(m.get("ev") == "link" and "telemetry only" in m["text"] for m in msgs)
        assert not got_hello
    finally:
        link.stop()
        srv.close()
