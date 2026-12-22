// Run by tests/test_cam_ui.py. A fake clock and a tiny fake Pi around ui/cam.js.
const assert = require("node:assert");
const { CamControl, camText } = require("../ui/cam.js");

function rig() {
  let t = 0, n = 0; const timers = new Map(), sent = [];
  const pi = { pan: 0, ready: true, heard: 0, live: true };
  const send = (c) => {
    sent.push({ t, ...c });
    pi.heard = t;
    if (c.center) pi.pan = 0; else if (pi.ready && "pan" in c) pi.pan = c.pan;
    else if (pi.ready && c.nudge) pi.pan = Math.max(-100, Math.min(100, pi.pan + c.nudge));
  };
  const cam = new CamControl(send, () => t, (f, ms) => (timers.set(++n, { at: t + ms, f }), n), (id) => timers.delete(id));
  const run = (ms, each) => {
    for (const end = t + ms; t < end;) {
      t++;
      for (const [id, x] of [...timers]) if (x.at <= t) { timers.delete(id); x.f(); }
      if (pi.pan && t - pi.heard >= 5000) pi.pan = 0;
      if (t % 250 === 0) { cam.status({ pan: pi.pan, ready: pi.ready }, pi.live); cam.tick(); }
      if (each) each(t);
    }
  };
  run(250);
  return { cam, pi, sent, run, now: () => t, keeps: () => sent.filter((s) => s.keep) };
}
const tests = {
  "dragging sends at most 10/s, plus the final value on release"() {
    const r = rig(); let v = 0;
    r.run(1000, () => r.cam.input((v += 0.08)));
    r.cam.input(77); r.cam.release(); r.run(150);
    const pans = r.sent.filter((s) => "pan" in s);
    assert(pans.length >= 9 && pans.length <= 12, `${pans.length} sent`);
    for (let i = 1; i < pans.length; i++) assert(pans[i].t - pans[i - 1].t >= 100);
    assert.equal(pans.at(-1).pan, 77);
  },
  "release sends even when nothing changed since the last send"() {
    const r = rig(); r.cam.input(30); r.run(400); r.cam.release(); r.run(120);
    assert.deepEqual(r.sent.filter((s) => "pan" in s).map((s) => s.pan), [30, 30]);
    r.cam.release(); r.run(200); assert.equal(r.sent.filter((s) => "pan" in s).length, 2);
  },
  "keep starts when pan is not 0, every 1 s, and stops at center"() {
    const r = rig(); r.run(3000); assert.equal(r.keeps().length, 0);
    r.cam.input(40); r.cam.release(); r.run(10000);
    const k = r.keeps(); assert(k.length >= 9 && k.length <= 11); assert.equal(r.pi.pan, 40);
    for (let i = 1; i < k.length; i++) assert.equal(k[i].t - k[i - 1].t, 1000);
    r.cam.center(); const n = r.keeps().length; r.run(5000); assert.equal(r.keeps().length, n);
  },
  "keep follows a pan set from somewhere else (the phone page)"() {
    const r = rig(); r.pi.pan = -50; r.pi.heard = r.now(); r.run(1500);
    assert(r.keeps().length >= 1); assert.equal(r.cam.value, -50);
  },
  "a disconnect stops keep and a waiting pan, clears the display, and nothing is sent later"() {
    const r = rig(); r.cam.input(40); r.cam.input(60); r.pi.live = false; r.cam.status({ pan: 40, ready: true }, false);
    const n = r.sent.length; r.run(8000); assert.equal(r.sent.length, n); assert.equal(r.cam.value, 0);
    r.cam.center(); r.cam.nudge(10); r.cam.input(5); assert.equal(r.sent.length, n);
    r.pi.live = true; r.run(3000); assert.equal(r.sent.length, n); assert.equal(r.cam.value, 0);   // the Pi had centred
  },
  "a frozen page stops keep, so the Pi centres"() {
    const r = rig(); r.cam.input(40); r.cam.release(); r.run(2000); const tick = r.cam.tick; r.cam.tick = () => {};
    r.run(6000); assert.equal(r.pi.pan, 0); r.cam.tick = tick;
  },
  "not ready: slider and nudges refuse, center still works"() {
    const r = rig(); r.pi.ready = false; r.run(300); assert.equal(r.cam.canMove, false);
    r.cam.input(50); r.cam.release(); r.cam.nudge(10); r.run(300); assert.equal(r.sent.length, 0);
    r.cam.center(); assert.equal(r.sent.at(-1).center, true);
  },
  "status doesn't move the slider while dragging or for 0.5 s after"() {
    const r = rig(); r.cam.input(80); r.cam.status({ pan: 10, ready: true }, true); assert.equal(r.cam.value, 80);
    r.run(2000, () => {}); r.cam.release(); r.run(400); r.cam.status({ pan: 10, ready: true }, true); assert.equal(r.cam.value, 80);
    r.pi.pan = 10; r.run(500); assert.equal(r.cam.value, 10);
  },
  "center in the middle of a drag wins until the hand lets go"() {
    const r = rig(); r.cam.input(40); r.cam.input(60); r.cam.center(); r.cam.input(70); r.run(1000);
    assert.equal(r.pi.pan, 0); assert.equal(r.sent.at(-1).center, true);
    r.cam.release(); r.cam.input(20); r.run(200); assert.equal(r.pi.pan, 20);
  },
  "the ends are hard stops"() {
    const r = rig(); r.cam.input(140); assert.equal(r.cam.value, 100); r.cam.nudge(10); r.run(300); assert.equal(r.pi.pan, 100);
  },
  "angle text"() {
    assert.deepEqual([25, 0, -100, 100, -10].map(camText), ["45° right", "Forward", "180° left", "180° right", "18° left"]);
  },
};
let bad = 0;
for (const [name, f] of Object.entries(tests)) try { f(); console.log("ok", name); } catch (e) { bad++; console.log("FAIL", name, e.message); }
process.exit(bad ? 1 : 0);
