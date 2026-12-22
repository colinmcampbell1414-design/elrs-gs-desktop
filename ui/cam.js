"use strict";
// Camera pan rules, without any page elements so they can be tested (tests/test_cam_ui.py runs this in node).
// pan -100..100 is -180..180 degrees from the nose. The servo turns the long way between the two ends, so
// nothing here ever goes "through the back".
const CAM_DEG = 1.8, CAM_GAP_MS = 100, CAM_HOLD_MS = 500, CAM_KEEP_MS = 1000;

function camText(pan) {
  const d = Math.round(pan * CAM_DEG);
  return d === 0 ? "Forward" : `${Math.abs(d)}° ${d > 0 ? "right" : "left"}`;
}

class CamControl {
  constructor(send, now = () => performance.now(), later = (f, ms) => setTimeout(f, ms), cancel = (id) => clearTimeout(id)) {
    Object.assign(this, { send, now, later, cancel });
    this.cam = null;            // the Pi's latest cam status; null while there is none or the link is down
    this.value = 0;             // what the slider and dial show
    this.dragging = false;
    this.letGo = false;         // centred in the middle of a drag: ignore the hand until it lets go
    this.timer = null;
    this.sentAt = this.keepAt = this.centerAt = -Infinity;
  }
  get canMove() { return !!(this.cam && this.cam.ready); }

  // every status, and every link change. live: connected to the Pi and not replaying
  status(cam, live) {
    this.cam = live && cam ? cam : null;
    if (!this.canMove) { this.drop(); this.dragging = false; }
    if (!this.cam) { this.value = 0; this.keepAt = this.sentAt = this.centerAt = -Infinity; return; }
    const pan = Number.isFinite(cam.pan) ? cam.pan : 0;
    if (pan === 0) this.centerAt = -Infinity;
    if (!this.dragging && !this.letGo && this.timer === null && this.now() - this.sentAt >= CAM_HOLD_MS) this.value = pan;
  }
  drop() { if (this.timer !== null) { this.cancel(this.timer); this.timer = null; } }

  input(v) {                    // a drag moved to v
    if (!this.canMove || this.letGo) return;
    this.dragging = true;
    this.value = Math.max(-100, Math.min(100, Math.round(v)));
    this.sendSoon();
  }
  release() {                   // always sends where it was let go; safe to call twice
    if (this.dragging && !this.letGo && this.canMove) this.sendSoon();
    this.dragging = this.letGo = false;
  }
  sendSoon() {                  // now, or as soon as 100 ms have passed since the last one
    if (this.timer !== null) return;         // the waiting one takes the newest value
    const go = () => {
      this.timer = null;
      if (!this.canMove) return;
      this.sentAt = this.now(); this.centerAt = -Infinity;
      this.send({ cmd: "cam", pan: this.value });
    };
    const wait = CAM_GAP_MS - (this.now() - this.sentAt);
    if (wait <= 0) go(); else this.timer = this.later(go, wait);
  }
  center() {                    // works while not ready too
    if (!this.cam) return;
    this.drop();                // a pan still waiting must not undo this
    this.letGo = this.dragging;
    this.value = 0;
    this.sentAt = this.centerAt = this.now();
    this.send({ cmd: "cam", center: true });
  }
  nudge(d) {
    if (!this.canMove) return;
    this.centerAt = this.sentAt = -Infinity;  // follow the status from here
    this.send({ cmd: "cam", nudge: d });
  }
  tick() {                      // about 4 times a second, on the page's own thread
    if (!this.cam || !this.cam.pan || this.now() - this.centerAt < 1500) { this.keepAt = -Infinity; return; }
    if (this.now() - this.keepAt < CAM_KEEP_MS - 100) return;
    this.keepAt = this.now();
    this.send({ cmd: "cam", keep: true });
  }
}
if (typeof module !== "undefined") module.exports = { CamControl, camText };
