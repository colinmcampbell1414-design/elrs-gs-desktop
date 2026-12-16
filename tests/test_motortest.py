"""The stepper bench test: patterns, arrival timing, stalls, blind mode, STOP; and fake_pi's slewing."""
import threading

import pytest

from app.motortest import PATTERNS, MotorTest, pan_error, steps_for
from tools.fake_pi import Sim


class Box:
    """A tracker that moves to each manual target after `delay` polls (None: never)."""

    def __init__(self, delay=2, report=True):
        self.delay, self.report = delay, report
        self.pos, self.target, self.polls, self.sent = (0.0, 0.0), None, 0, []

    def send(self, cmd):
        self.sent.append(cmd)
        self.target, self.polls = (cmd["pan"], cmd["tilt"]), 0
        return True

    def get_pos(self):
        if not self.report:
            return None
        self.polls += 1
        if self.delay is not None and self.target and self.polls >= self.delay:
            self.pos = self.target
        return self.pos


def run(box, pattern="pan_sweep", repeats=1, **kw):
    infos = []
    kw = {"dwell": 0, "timeout": 0.5, "blind_wait": 0.05, **kw}
    t = MotorTest(pattern, repeats, box.send, box.get_pos, infos.append, **kw).start()
    t.join(5)
    return t, infos


def test_patterns_and_repeats():
    assert steps_for("pan_sweep") == [(0, 0), (90, 0), (180, 0), (270, 0), (0, 0)]
    assert steps_for("pan_repeat", 3) == [(0, 0), (90, 0), (0, 0), (90, 0), (0, 0), (90, 0), (0, 0)]
    for name, (_, pts) in PATTERNS.items():
        assert all(0 <= p < 360 and 0 <= t <= 90 for p, t in pts), name
    with pytest.raises(ValueError):
        steps_for("nope")
    with pytest.raises(ValueError):
        steps_for("pan_sweep", 0)
    with pytest.raises(ValueError):
        steps_for("pan_sweep", 21)
    assert pan_error(359, 1) == 2 and pan_error(0, 180) == 180


def test_every_move_arrives():
    box = Box(delay=3)
    t, infos = run(box, "both")
    assert t.state == "done"
    assert [(c["pan"], c["tilt"]) for c in box.sent] == steps_for("both")
    assert all(c == {"cmd": "trk", "op": "manual", "pan": c["pan"], "tilt": c["tilt"]} for c in box.sent)
    last = infos[-1]
    assert last["state"] == "done" and last["reached"] == 5 and last["missed"] == 0
    assert last["note"].startswith("All 5 moves arrived")


def test_a_stalled_motor_is_reported():
    box = Box(delay=None)                       # never moves; already at (0, 0)
    t, infos = run(box, "pan_repeat", timeout=0.15)
    assert t.state == "done"
    r = infos[-1]["results"]
    assert [x["ok"] for x in r] == [True, False, True]
    assert r[1]["at"] == [0.0, 0.0]
    assert "1 of 3 moves didn't arrive" in infos[-1]["note"]


def test_no_reported_position_runs_blind():
    t, infos = run(Box(report=False), "tilt_repeat")
    assert t.state == "done"
    assert all(x["ok"] is None for x in infos[-1]["results"])
    assert "No position reported" in infos[-1]["note"]


def test_stop_ends_it_quickly():
    box = Box(delay=None)
    infos = []
    t = MotorTest("pan_sweep", 5, box.send, box.get_pos, infos.append, dwell=0, timeout=30).start()
    threading.Event().wait(0.2)
    t.cancel("Stopped")
    t.join(2)
    assert t.state == "stopped" and infos[-1]["state"] == "stopped" and infos[-1]["note"] == "Stopped"
    assert len(box.sent) == 2           # (0,0) arrived at once, stuck going to 90


def test_send_failure_fails_the_test():
    infos = []
    t = MotorTest("pan_sweep", 1, lambda c: False, lambda: (0, 0), infos.append).start()
    t.join(2)
    assert t.state == "failed" and "Couldn't send" in infos[-1]["note"]


def test_fake_pi_slews_at_its_rate():
    clock = type("C", (), {"t": 0.0})()
    sim = Sim(gps_delay=0, takeoff=1e9, clock=lambda: clock.t, pan_rate=60, tilt_rate=30)
    sim.trk_op({"op": "manual", "pan": 90, "tilt": 30})
    clock.t = 0.5
    st = sim.status()["trk"]
    assert (st["pan_deg"], st["tilt_deg"]) == (30.0, 15.0) and "moving to pan 90" in st["why"]
    clock.t = 2.0
    st = sim.status()["trk"]
    assert (st["pan_deg"], st["tilt_deg"]) == (90.0, 30.0) and st["why"] == "Manual: pan 90°, tilt 30°"
    sim.trk_op({"op": "manual", "pan": 330, "tilt": 30})      # the short way: 90 -> 330 is -120
    clock.t = 3.0
    assert sim.status()["trk"]["pan_deg"] == 30.0
    sim.trk_op({"op": "jog", "pan": -45})                        # jogs add to the target
    clock.t = 10.0
    assert sim.status()["trk"]["pan_deg"] == 285.0


def test_fake_pi_stalled_motor():
    clock = type("C", (), {"t": 0.0})()
    sim = Sim(clock=lambda: clock.t, pan_rate=0, tilt_rate=30)
    sim.trk_op({"op": "manual", "pan": 90, "tilt": 30})
    clock.t = 5
    st = sim.status()["trk"]
    assert (st["pan_deg"], st["tilt_deg"]) == (0.0, 30.0)
