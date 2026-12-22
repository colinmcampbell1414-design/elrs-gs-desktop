"use strict";
// ELRS-GS Desktop UI. Talks to the backend over /ws: Pi messages arrive unchanged,
// the app's own messages carry "app_ev"; we send Pi commands ({"cmd":...}) and app commands ({"app":...}).

const $ = (id) => document.getElementById(id);
const S = {
  ws: null, link: { state: "idle", detail: "", target: "" }, status: null, trk: {}, replay: null,
  settings: {}, lastRx: 0, ctxLatLng: null, follow: true, track: [], seeking: false, offArea: null,
};
const PLATES = ["elrs", "gopro", "universal"];

// ---------- helpers
const isNum = (v) => typeof v === "number" && isFinite(v);
const fmt = (v, d = 0, unit = "") => (isNum(v) ? v.toFixed(d) + unit : "–");
const fmtDist = (m) => (!isNum(m) ? "–" : m < 1000 ? `${m.toFixed(0)} m` : `${(m / 1000).toFixed(2)} km`);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
function hasFix(g) {
  return !!g && isNum(g.lat) && isNum(g.lon) && (g.lat !== 0 || g.lon !== 0) && (!isNum(g.sats) || g.sats >= 4);
}
function mmss(s) {
  s = Math.max(0, Math.floor(s));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = s % 60;
  return (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + ":" + String(x).padStart(2, "0");
}
function dest(lat, lon, brg, dist) {   // point dist m from lat/lon on bearing brg
  const R = 6371008.8, d = dist / R, b = (brg * Math.PI) / 180, p1 = (lat * Math.PI) / 180, l1 = (lon * Math.PI) / 180;
  const p2 = Math.asin(Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(b));
  const l2 = l1 + Math.atan2(Math.sin(b) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2));
  return [(p2 * 180) / Math.PI, (l2 * 180) / Math.PI];
}

// ---------- backend connection
function connectWs() {
  const ws = new WebSocket(`ws://${location.host}/ws`);
  S.ws = ws;
  ws.onmessage = (e) => {
    let m;
    try { m = JSON.parse(e.data); } catch { return; }
    if (m && typeof m === "object") handle(m);
  };
  ws.onclose = () => {
    S.ws = null;
    setLink({ state: "backend", detail: "app backend not reachable, retrying…", target: S.link.target });
    setTimeout(connectWs, 1000);
  };
}
function send(obj) {
  if (S.ws && S.ws.readyState === 1) { S.ws.send(JSON.stringify(obj)); return true; }
  logEvent({ ev: "app", text: "App backend not reachable: not sent", level: "warn" });
  return false;
}

function handle(m) {
  if (!m.app_ev) rawMsg(m);
  if (m.app_ev) return handleApp(m);
  if (m.ev) return handleEvent(m);
  handleStatus(m);
}

function handleApp(m) {
  switch (m.app_ev) {
    case "snapshot": return applySnapshot(m);
    case "link": return setLink(m);
    case "replay": return setReplay(m.replay);
    case "settings": S.settings = m.settings || {}; setRec(m.recording); return;
    case "devices": return fillTargets(m);
    case "sessions": return renderSessions(m);
    case "exported": return showExported(m);
    case "tiles_estimate": return showEstimate(m);
    case "tiles": return showTiles(m);
    case "motor": return showMotor(m.motor);
    case "mission": return showMission(m.mission);
    case "pitools": return ptLog(m.line);
    case "pi_job": return ptJob(m);
    case "diag": $("pt-diag-text").hidden = false; $("pt-diag-text").textContent = m.text; return;
    case "staged": return;
  }
}

function handleEvent(m) {
  if (typeof m.text === "string" && /sim_gps/.test(m.text)) {
    if (/^command: /.test(m.text)) return;      // the Pi echoes each spoof command: don't flood the log
    if (/unknown|not supported|bad op|invalid/i.test(m.text) || m.level === "error") {
      tpStopAim("the Pi doesn't support GPS spoofing yet");
      TP.unsupported = true;
    }
  }
  if (m.ev === "cam" && m.text) toast(m);
  if (m.ev === "hello") { if (m.ver) { $("ver").textContent = `Pi ${m.ver}`; setSim(m.ver); } return; }
  if (m.ev === "trk_hello") { fillPlates(m.plates); return; }
  if (m.ev === "modes") { $("inav-note").hidden = false; return; }
  logEvent(m);
}

function applySnapshot(m) {
  S.settings = m.settings || {};
  setLink(m.link || S.link);
  setReplay(m.replay);
  setRec(m.recording);
  if (m.tiles) showTiles(m.tiles);
  showMotor(m.motor);
  showMission(m.mission);
  const src = S.settings.map_source || "esri";
  if ($("map-src").value !== src || !tiles) { $("map-src").value = src; setTiles(src); }
  if (!S.portsSet) { S.portsSet = true; showTarget((m.link && m.link.target) || S.settings.target || "auto"); send({ app: "devices" }); }
  $("events").innerHTML = "";
  $("inav-note").hidden = true;
  for (const e of m.events || []) logEvent(e);
  for (const n of m.named || []) handleEvent(n);
  S.track = (m.track || []).slice(-4000);
  trackLine.setLatLngs(S.track);
  centered = false;
  if (m.status) handleStatus(m.status, true);
  else clearView();
  if (!centered && S.track.length) { map.fitBounds(trackLine.getBounds().pad(0.2)); centered = true; }
}

// ---------- header
function setLink(l) {
  S.link = l;
  const dot = $("conn-dot");
  dot.className = "dot " + (l.state === "connected" ? "ok" : l.state === "connecting" || l.state === "waiting" ? "warn" : "bad");
  const text = {
    connected: `Connected · ${l.detail}`, connecting: `Connecting to ${l.detail || l.target}…`,
    waiting: `Not connected: ${l.detail}`, stopped: "Stopped", idle: "Not connected",
  }[l.state] || l.detail || l.state;
  $("conn-text").textContent = text;
  $("conn-text").title = text;
  if (l.state !== "connected") {
    S.lastRx = 0;
    if (S.status && S.status.cam) S.status.cam.pan = 0;   // no heartbeat for an old pan after a reconnect
  }
  updateCam(S.status || {});
  updateButtons();
}
function setRec(r) {
  if (!r) return;
  $("rec").checked = !!r.enabled;
  $("rec-text").classList.toggle("on", !!(r.enabled && r.file));
  $("rec-text").title = r.file ? `Recording to ${r.file}` : r.enabled ? "Recording starts with the first message" : "Not recording";
}
setInterval(() => {
  const el = $("age");
  if (S.replay) { el.textContent = ""; return; }
  if (S.link.state === "connected" && S.lastRx) {
    const age = (Date.now() - S.lastRx) / 1000;
    el.textContent = `data ${age.toFixed(1)} s ago`;
    el.classList.toggle("warn", age > 1.5);
  } else el.textContent = "";
}, 300);

// connection picker, like mwp's: port (Bluetooth or any COM port), baud, protocol
const isCom = (v) => /^(com\d+|\/dev\/)/i.test(v);
function buildTarget() {
  let base = $("port").value === "custom" ? ($("target").value.trim() || "auto") : $("port").value;
  base = base.replace(/#crsf$/i, "");
  if (isCom(base) && !base.includes("@")) base += "@" + $("baud").value;
  return base + ($("proto").value === "crsf" ? "#crsf" : "");
}
function updatePicker() {
  const v = $("port").value;
  $("target").hidden = v !== "custom";
  $("baud").disabled = !(isCom(v) || (v === "custom" && isCom($("target").value)));
}
function ensureOption(value, label) {
  if (![...$("port").options].some((o) => o.value === value)) $("port").add(new Option(label || value, value), $("port").options.length - 1);
}
function showTarget(t) {
  const crsf = /#crsf$/i.test(t);
  let base = t.replace(/#crsf$/i, "");
  const m = base.match(/^(.*)@(\d+)$/);
  if (m && isCom(m[1])) { base = m[1]; $("baud").value = m[2]; if ($("baud").value !== m[2]) $("baud").add(new Option(m[2])), $("baud").value = m[2]; }
  $("proto").value = crsf ? "crsf" : "json";
  if (!$("port").querySelector('option[value="custom"]')) $("port").add(new Option("Other…", "custom"));
  if (base === "auto" || isCom(base) || /^bt:|^[0-9a-f]{2}[:-]/i.test(base)) { ensureOption(base); $("port").value = base; }
  else { $("port").value = "custom"; $("target").value = base; }
  updatePicker();
}
function fillTargets(m) {
  const keep = $("port").value, opts = [["auto", "Auto: Bluetooth ELRS-GS"]];
  for (const d of (m.paired || []).filter((d) => /elrs/i.test(d.name || ""))) opts.push([d.addr, `Bluetooth: ${d.name || "unnamed"} (${d.addr})`]);
  for (const p of m.com || []) opts.push([p.port, `${p.port}: ${p.desc}`]);
  opts.push(["tcp://127.0.0.1:5761", "Test Pi (fake_pi)"], ["custom", "Other…"]);
  $("port").innerHTML = opts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
  if ([...$("port").options].some((o) => o.value === keep)) $("port").value = keep;
  else if (keep) { ensureOption(keep); $("port").value = keep; }
  updatePicker();
}
$("port").onchange = updatePicker;
$("target").oninput = updatePicker;
$("btn-ports").onclick = () => send({ app: "devices" });
$("btn-connect").onclick = () => send({ app: "connect", target: buildTarget() });
$("target").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btn-connect").click(); });
$("rec").onchange = () => send({ app: "settings", set: { recording: $("rec").checked } });
$("map-src").onchange = () => { setTiles($("map-src").value); send({ app: "settings", set: { map_source: $("map-src").value } }); };

// ---------- map
const map = L.map("map", { zoomControl: true, fadeAnimation: false, worldCopyJump: true }).setView([47.398, 8.547], 15);
let tiles = null, planeMk = null, homeMk = null, centered = false;
function setTiles(src) {
  if (tiles) tiles.remove();
  tiles = L.tileLayer(`/tiles/${src}/{z}/{x}/{y}`, {
    maxZoom: 21, maxNativeZoom: 19,
    attribution: src === "osm" ? "© OpenStreetMap contributors · Terrain: Mapzen" : "Imagery © Esri · Terrain: Mapzen",
  }).addTo(map);
}
const trackLine = L.polyline([], { color: "#ffb300", weight: 2, opacity: 0.9 }).addTo(map);
const homeLine = L.polyline([], { color: "#ffffff", weight: 2.5, dashArray: "8 6", opacity: 0.95 }).addTo(map);
const wedge = L.polygon([], { color: "#4fc3f7", weight: 1, fillOpacity: 0.2 }).addTo(map);
const planeIcon = L.divIcon({
  className: "plane-icon", iconSize: [30, 30], iconAnchor: [15, 15],
  html: '<div class="rot"><svg viewBox="-12 -12 24 24" width="30" height="30"><path d="M0,-11 L8,10 L0,5 L-8,10 Z"/></svg></div>',
});
const homeIcon = L.divIcon({ className: "home-icon", html: "<div>H</div>", iconSize: [22, 22], iconAnchor: [11, 11] });
const Follow = L.Control.extend({
  onAdd() {
    const b = L.DomUtil.create("button", "follow on");
    b.textContent = "Follow plane";
    L.DomEvent.disableClickPropagation(b);
    b.onclick = () => { S.follow = !S.follow; b.classList.toggle("on", S.follow); };
    return b;
  },
});
new Follow({ position: "topright" }).addTo(map);
map.on("dragstart", () => {
  if (S.follow) { S.follow = false; document.querySelector(".follow").classList.remove("on"); }
});

function addTrack(ll) {
  const last = S.track[S.track.length - 1];
  if (last && last[0] === ll[0] && last[1] === ll[1]) return;
  S.track.push(ll);
  if (S.track.length > 5000) { S.track = S.track.slice(-4000); trackLine.setLatLngs(S.track); }
  else trackLine.addLatLng(ll);
}

function updateMap(st, fromSnapshot) {
  const g = st.gps || {}, t = st.trk || {};
  if (hasFix(g)) {
    const ll = [g.lat, g.lon];
    if (!planeMk) planeMk = L.marker(ll, { icon: planeIcon, interactive: false, zIndexOffset: 1000 }).addTo(map);
    else planeMk.setLatLng(ll);
    const rot = planeMk.getElement() && planeMk.getElement().querySelector(".rot");
    if (rot) rot.style.transform = `rotate(${isNum(g.hdg) ? g.hdg : 0}deg)`;
    if (!fromSnapshot) addTrack(ll);
    if (!centered) { map.setView(ll, 16); centered = true; }
    else if (S.follow && !map.getBounds().pad(-0.15).contains(ll)) map.panTo(ll);
  } else if (planeMk) { planeMk.remove(); planeMk = null; }

  const h = t.home;
  if (h && isNum(h.lat) && isNum(h.lon)) {
    const hl = [h.lat, h.lon];
    if (!homeMk) homeMk = L.marker(hl, { icon: homeIcon, title: "Tracker (HOME)" }).addTo(map);
    else homeMk.setLatLng(hl);
    if (!centered) { map.setView(hl, 16); centered = true; }
    homeLine.setLatLngs(hasFix(g) ? [hl, [g.lat, g.lon]] : []);
    if (t.north && isNum(t.front_az)) {   // where the box's front faces
      const len = Math.min(2000, Math.max(150, isNum(t.dist) ? t.dist * 0.6 : 300));
      const pts = [hl];
      for (let a = -10; a <= 10; a += 2) pts.push(dest(h.lat, h.lon, t.front_az + a, len));
      wedge.setLatLngs(pts);
    } else wedge.setLatLngs([]);
  } else {
    if (homeMk) { homeMk.remove(); homeMk = null; }
    homeLine.setLatLngs([]);
    wedge.setLatLngs([]);
  }
}

// right-click: "Tracker is here"
map.on("contextmenu", (e) => {
  S.ctxLatLng = e.latlng.wrap();
  $("ctx-pos").textContent = `${S.ctxLatLng.lat.toFixed(6)}, ${S.ctxLatLng.lng.toFixed(6)}`;
  const reason = baseReason();
  $("ctx-home").disabled = !!reason;
  $("ctx-home").title = reason || "Sends set_home with this spot";
  $("ctx-measure-clear").hidden = !MS.pts.length;
  $("ctx-testplane").textContent = TP.ll ? "Move test plane here" : "Put test plane here";
  $("ctx-measure").textContent = MS.active ? "Add point here" : MS.pts.length ? "New measurement from here" : "Measure from here";
  const m = $("ctxmenu");
  m.style.left = `${e.originalEvent.clientX}px`;
  m.style.top = `${e.originalEvent.clientY}px`;
  m.hidden = false;
});
const hideCtx = () => { $("ctxmenu").hidden = true; };
$("ctx-home").onclick = () => {
  const ll = S.ctxLatLng;
  send({ cmd: "trk", op: "set_home", lat: +ll.lat.toFixed(7), lon: +ll.lng.toFixed(7) });
  hideCtx();
};
$("ctx-cancel").onclick = hideCtx;

// ---------- measuring tool (right-click "Measure from here")
const fmtLen = (m) => (m < 1000 ? `${m.toFixed(0)} m` : `${(m / 1000).toFixed(2)} km`);
function brg(a, b) {
  const r = Math.PI / 180, y = Math.sin((b.lng - a.lng) * r) * Math.cos(b.lat * r);
  const x = Math.cos(a.lat * r) * Math.sin(b.lat * r) - Math.sin(a.lat * r) * Math.cos(b.lat * r) * Math.cos((b.lng - a.lng) * r);
  return ((Math.atan2(y, x) / r) + 360) % 360;
}
const MS = { active: false, pts: [], layer: L.layerGroup().addTo(map) };
map.getContainer().appendChild($("measure"));
L.DomEvent.disableClickPropagation($("measure"));
L.DomEvent.disableScrollPropagation($("measure"));
function msDraw(cursor) {
  MS.layer.clearLayers();
  const pts = MS.pts;
  let total = 0;
  pts.forEach((p, i) => {
    if (i) total += map.distance(pts[i - 1], p);
    L.circleMarker(p, { radius: 4, color: "#fff", weight: 2, fillColor: "#ff4081", fillOpacity: 1 })
      .bindTooltip(i ? fmtLen(total) : "start", { permanent: true, direction: "right", offset: [6, 0], className: "ms-lbl" }).addTo(MS.layer);
  });
  if (pts.length > 1) L.polyline(pts, { color: "#ff4081", weight: 3 }).addTo(MS.layer);
  let leg = "";
  if (pts.length > 1) { const a = pts[pts.length - 2], b = pts[pts.length - 1]; leg = `last leg ${fmtLen(map.distance(a, b))} at ${brg(a, b).toFixed(0)}°`; }
  if (MS.active && cursor && pts.length) {
    const a = pts[pts.length - 1], d = map.distance(a, cursor);
    L.polyline([a, cursor], { color: "#ff4081", weight: 2, dashArray: "5 5", interactive: false }).addTo(MS.layer);
    setText("ms-total", fmtLen(total + d));
    leg = `to cursor ${fmtLen(d)} at ${brg(a, cursor).toFixed(0)}°`;
  } else setText("ms-total", fmtLen(total));
  setText("ms-leg", leg);
  $("ms-help").textContent = MS.active ? "Click to add points · double-click or Esc to finish" : `${pts.length} points · right-click to measure again`;
  $("measure").hidden = !pts.length;
}
function msStart(ll) {
  MS.active = true; MS.pts = [ll];
  map.doubleClickZoom.disable();
  map.getContainer().classList.add("measuring");
  msDraw();
}
function msFinish() {
  if (!MS.active) return;
  MS.active = false;
  map.doubleClickZoom.enable();
  map.getContainer().classList.remove("measuring");
  msDraw();
}
function msClear() { msFinish(); MS.pts = []; msDraw(); }
map.on("click", (e) => { if (MS.active) { MS.pts.push(e.latlng.wrap()); msDraw(); } });
map.on("dblclick", (e) => {
  if (!MS.active) return;
  L.DomEvent.stop(e);
  // a double-click also fired two clicks at the same spot: keep one
  while (MS.pts.length > 1 && map.distance(MS.pts[MS.pts.length - 1], MS.pts[MS.pts.length - 2]) < 0.5) MS.pts.pop();
  msFinish();
});
map.on("mousemove", (e) => { if (MS.active) msDraw(e.latlng.wrap()); });
$("ctx-measure").onclick = () => {
  if (MS.active) { MS.pts.push(S.ctxLatLng); msDraw(); } else msStart(S.ctxLatLng);
  hideCtx();
};
$("ctx-measure-clear").onclick = () => { msClear(); hideCtx(); };

// ---------- test plane: a fake plane position for bench tests (never sent as telemetry, never recorded)
const TP = { ll: null, mk: null, ring: null, ang: 0, last: 0, aimAt: null, aimT: 0 };
map.getContainer().appendChild($("testplane"));
L.DomEvent.disableClickPropagation($("testplane"));
L.DomEvent.disableScrollPropagation($("testplane"));
function tpIcon() {
  return L.divIcon({ className: "plane-icon test-plane", iconSize: [30, 30], iconAnchor: [15, 15],
    html: '<div class="rot"><svg viewBox="-15 -15 30 30" width="30" height="30"><path d="M0,-13 L4,-2 L13,2 L13,5 L4,3 L2,10 L6,13 L-6,13 L-2,10 L-4,3 L-13,5 L-13,2 L-4,-2 Z"/></svg></div><span class="tp-lbl">TEST</span>' });
}
function tpPlace(ll) {
  TP.ll = ll; TP.ang = 0; TP.center = tpCenterFor(ll); TP.last = performance.now();
  if (!TP.mk) {
    TP.mk = L.marker(ll, { icon: tpIcon(), draggable: true, zIndexOffset: 1100, title: "Test plane: drag to move" }).addTo(map);
    TP.mk.on("dragstart", () => { TP.dragging = true; });
    TP.mk.on("dragend", () => { TP.dragging = false; });
    TP.mk.on("drag", (e) => { const p = e.target.getLatLng().wrap(); TP.ll = p; if ($("tp-orbit").checked) TP.center = tpCenterFor(p); tpUpdate(); });
  } else TP.mk.setLatLng(ll);
  $("testplane").hidden = false;
  tpUpdate();
}
function tpRemove() {
  tpSpoofOff();
  $("tp-aim").checked = false; $("tp-orbit").checked = false;
  if (TP.mk) TP.mk.remove();
  if (TP.ring) TP.ring.remove();
  TP.mk = TP.ring = TP.ll = null;
  $("testplane").hidden = true;
}
function tpAngles() {
  const h = (S.trk || {}).home;
  if (!TP.ll || !h || !isNum(h.lat)) return null;
  const home = L.latLng(h.lat, h.lon), dist = map.distance(home, TP.ll), height = +$("tp-h").value || 0;
  return { dist, az: brg(home, TP.ll), el: (Math.atan2(height, Math.max(dist, 0.1)) * 180) / Math.PI };
}
function tpUpdate() {
  if (!TP.ll) return;
  const now = performance.now(), dt = Math.min(1, (now - TP.last) / 1000);
  TP.last = now;
  let hdg = 0;
  if ($("tp-orbit").checked) {
    const r = Math.max(10, +$("tp-r").value || 150), v = Math.max(1, +$("tp-v").value || 15);
    TP.ang = (TP.ang + (v / r) * dt * (180 / Math.PI)) % 360;           // clockwise
    const [la, lo] = dest(TP.center.lat, TP.center.lng, TP.ang, r);
    TP.ll = L.latLng(la, lo);
    hdg = (TP.ang + 90) % 360;
    if (!TP.ring) TP.ring = L.circle(TP.center, { radius: r, color: "#e040fb", weight: 1, dashArray: "4 6", fill: false, interactive: false }).addTo(map);
    TP.ring.setLatLng(TP.center).setRadius(r);
  } else if (TP.ring) { TP.ring.remove(); TP.ring = null; }
  if (TP.mk) {
    if (!TP.dragging) TP.mk.setLatLng(TP.ll);
    const rot = TP.mk.getElement() && TP.mk.getElement().querySelector(".rot");
    if (rot) rot.style.transform = `rotate(${hdg}deg)`;
  }
  const a = tpAngles(), info = $("tp-info");
  let text = a ? `${fmtLen(a.dist)} from HOME at ${a.az.toFixed(0)}°, ${a.el.toFixed(1)}° up` : "Set HOME (right-click → Tracker is here) to get bearing and elevation";
  let warn = !a;
  if ($("tp-aim").checked && $("tp-how").value === "spoof") {
    const t = S.trk || {}, why = reasons().motor || (!t.home ? "Set HOME first" : !t.north ? "Set NORTH first" : null);
    if (why) { text += ` · not spoofing: ${why}`; warn = true; }
    else {
      if (now - TP.aimT >= 250) {   // 4 a second; the Pi drops the spoof 2 s after the last one
        const h = t.home, alt = (isNum(h.alt) ? h.alt : 0) + (+$("tp-h").value || 0);
        send({ cmd: "trk", op: "sim_gps", lat: +TP.ll.lat.toFixed(7), lon: +TP.ll.lng.toFixed(7), alt: +alt.toFixed(1) });
        TP.aimT = now;
        if (!TP.spoofSince) TP.spoofSince = now;
      }
      if (t.mode !== "auto" && now - TP.spoofSince > 1500) { text += " · spoofing: press AUTO so the Pi tracks it"; warn = true; }
      else text += ` · spoofing GPS: the Pi's AUTO is tracking it${isNum(t.front_az) ? `, box at ${t.front_az.toFixed(0)}°` : ""}`;
    }
  } else if ($("tp-aim").checked) {
    const t = S.trk || {}, why = reasons().motor || (!t.home ? "Set HOME first" : !(t.north && isNum(t.front_az)) ? "Set NORTH first" : null);
    if (why) { text += ` · not aiming: ${why}`; warn = true; }
    else {
      // the Pi takes MANUAL pan as a compass bearing once NORTH is set (front_az is where the box points now)
      const pan = ((a.az % 360) + 360) % 360, tilt = Math.max(0, Math.min(90, a.el));
      const moved = !TP.aimAt || Math.abs(((pan - TP.aimAt[0] + 540) % 360) - 180) >= 0.5 || Math.abs(tilt - TP.aimAt[1]) >= 0.5;
      if (moved && now - TP.aimT >= 250) {      // at most 4 commands a second, only when the aim changes
        send({ cmd: "trk", op: "manual", pan: +pan.toFixed(1), tilt: +tilt.toFixed(1) });
        TP.aimAt = [pan, tilt]; TP.aimT = now;
      }
      text += ` · aiming: pan ${pan.toFixed(0)}°, tilt ${tilt.toFixed(0)}°`;
    }
  }
  if (TP.unsupported && $("tp-how").value === "spoof") { text += " · this Pi doesn't support GPS spoofing yet (needs the sim_gps op in tracker.py)"; warn = true; }
  info.textContent = text;
  info.classList.toggle("warn", warn);
}
setInterval(() => { if (TP.ll) tpUpdate(); }, 100);
$("ctx-testplane").onclick = () => { tpPlace(S.ctxLatLng); hideCtx(); };
$("tp-remove").onclick = tpRemove;
// circle around a centre chosen so the plane is on the circle where it is now (at angle TP.ang)
function tpCenterFor(ll) {
  const r = Math.max(10, +$("tp-r").value || 150);
  const [la, lo] = dest(ll.lat, ll.lng, (TP.ang + 180) % 360, r);
  return L.latLng(la, lo);
}
$("tp-orbit").onchange = () => { if (TP.ll) { TP.ang = 0; TP.center = tpCenterFor(TP.ll); } TP.aimAt = null; };
$("tp-aim").onchange = () => { TP.aimAt = null; TP.aimSince = performance.now(); if (!$("tp-aim").checked) tpSpoofOff(); tpUpdate(); };
$("tp-how").onchange = () => { TP.aimAt = null; TP.aimSince = performance.now(); if ($("tp-how").value !== "spoof") tpSpoofOff(); };
// aiming must never fight AUTO or the user's own commands
function tpSpoofOff() {
  if (TP.spoofSince) { send({ cmd: "trk", op: "sim_gps", off: true }); TP.spoofSince = 0; }
}
function tpStopAim(why) {
  if (!$("tp-aim").checked) return;
  $("tp-aim").checked = false;
  tpSpoofOff();
  logEvent({ ev: "app", text: `Test plane: stopped aiming the tracker (${why})`, level: "info" });
}
$("ms-undo").onclick = () => { MS.pts.pop(); if (!MS.pts.length) msClear(); else msDraw(); };
$("ms-clear").onclick = msClear;
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && MS.active) msFinish(); });
document.addEventListener("mousedown", (e) => { if (!$("ctxmenu").contains(e.target)) hideCtx(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideCtx(); });

// ---------- status
function handleStatus(st, fromSnapshot) {
  S.status = st;
  if (!S.replay && !fromSnapshot) S.lastRx = Date.now();
  if (st.ver) { $("ver").textContent = `Pi ${st.ver}`; setSim(st.ver); }
  updateFlight(st);
  updateCam(st);
  updateHealth(st);
  updateWifi(st);
  updateTracker(st.trk || {});
  updateMap(st, fromSnapshot);
}
function clearView() {
  S.status = null;
  updateFlight({});
  updateCam({});
  updateHealth({});
  updateTracker({});
  updateMap({});
}

const staleGroup = (grp) => !grp || (isNum(grp.age) && grp.age > 3);
function setText(id, text) { $(id).textContent = text; }
function updateFlight(st) {
  const lk = st.link || {}, b = st.bat || {}, g = st.gps || {}, fm = st.fm || {}, va = st.vario || {}, ba = st.baro || {};
  setText("v-lq", isNum(lk.lq) ? `LQ ${lk.lq}%` : "–");
  setText("v-rssi", isNum(lk.rssi1) ? `RSSI ${lk.rssi1}${isNum(lk.rssi2) ? " / " + lk.rssi2 : ""} dBm` : "");
  setText("v-pwr", isNum(lk.pwr) ? `${lk.pwr} mW` : "–");
  setText("v-snr", [isNum(lk.rate) ? `${lk.rate} Hz` : "", isNum(lk.snr) ? `SNR ${lk.snr} dB` : ""].filter(Boolean).join(" · "));
  setText("v-bat", isNum(b.v) ? `${b.v.toFixed(2)} V` : "–");
  setText("v-bat2", [isNum(b.a) ? `${b.a.toFixed(1)} A` : "", isNum(b.mah) ? `${b.mah} mAh` : "", isNum(b.pct) ? `${b.pct}%` : ""].filter(Boolean).join(" · "));
  setText("v-sats", isNum(g.sats) ? `${g.sats} sats` : "–");
  setText("v-fix", st.gps ? (hasFix(g) ? `${g.lat.toFixed(5)}, ${g.lon.toFixed(5)}` : "no fix") : "");
  const al = altitudes(st);
  setText("v-alt", isNum(al.agl) ? `${al.agl.toFixed(0)} m AGL` : "– AGL");
  setText("v-ahl", isNum(al.ahl) ? `${al.ahl.toFixed(0)} m AHL` : "– AHL");
  setText("v-vario", isNum(va.v) ? `${va.v > 0 ? "+" : ""}${va.v.toFixed(1)} m/s` : "");
  $("c-alt").title = al.why;
  setText("v-spd", isNum(g.spd) ? `${(g.spd * 3.6).toFixed(0)} km/h` : "–");   // assumes m/s: check against the Pi
  setText("v-hdg", isNum(g.hdg) ? `${g.hdg.toFixed(0)}°` : "");
  setText("fm", fm.mode || "");
  const cells = { "c-link": st.link, "c-pwr": st.link, "c-bat": st.bat, "c-gps": st.gps, "c-alt": st.baro || st.gps, "c-spd": st.gps };
  for (const [id, grp] of Object.entries(cells)) $(id).classList.toggle("stale", !!st.up && staleGroup(grp));
}

// ---------- altitude: AGL (above the ground under the plane) and AHL (above HOME)
// gps.alt is above sea level on the real Pi. Ground heights come from cached elevation tiles.
const TERRAIN_Z = 14, terrain = new Map();   // "x/y" -> {data: Uint8ClampedArray | null, t: when asked}
function terrainAt(lat, lon) {               // ground height in m above sea level, or null while unknown
  const n = 256 * 2 ** TERRAIN_Z, r = (lat * Math.PI) / 180;
  const px = Math.floor(((((lon + 180) % 360) + 360) % 360) / 360 * n);
  const py = Math.floor((1 - Math.asinh(Math.tan(r)) / Math.PI) / 2 * n);
  if (!(py >= 0 && py < n)) return null;
  const x = px >> 8, y = py >> 8, key = `${x}/${y}`, tile = terrain.get(key);
  if (!tile || (!tile.data && Date.now() - tile.t > 30000)) loadTerrain(key);   // retry a missing tile every 30 s
  if (!tile || !tile.data) return null;
  const i = ((py & 255) * 256 + (px & 255)) * 4, d = tile.data;
  return d[i] * 256 + d[i + 1] + d[i + 2] / 256 - 32768;
}
async function loadTerrain(key) {
  if (terrain.size > 60) terrain.clear();
  const tile = { data: null, t: Date.now() };
  terrain.set(key, tile);
  try {
    const res = await fetch(`/tiles/terrain/${TERRAIN_Z}/${key}`);
    if (!res.ok) return;
    const bmp = await createImageBitmap(await res.blob(), { colorSpaceConversion: "none", premultiplyAlpha: "none" });
    const c = new OffscreenCanvas(256, 256).getContext("2d", { willReadFrequently: true });
    c.drawImage(bmp, 0, 0);
    tile.data = c.getImageData(0, 0, 256, 256).data;
    if (S.status) updateFlight(S.status);
  } catch { /* offline: tried again later */ }
}
function altitudes(st) {
  const g = st.gps || {}, ba = st.baro || {}, home = (st.trk || {}).home;
  const msl = hasFix(g) && isNum(g.alt) ? g.alt : null;
  const ground = hasFix(g) ? terrainAt(g.lat, g.lon) : null;
  const homeGround = home && isNum(home.lat) && isNum(home.lon) ? terrainAt(home.lat, home.lon) : null;
  // HOME set by right-clicking the map has alt 0: use the ground height there instead
  const homeAlt = home && isNum(home.alt) && home.alt !== 0 ? home.alt : homeGround;
  const ahl = isNum(ba.alt) ? ba.alt : msl !== null && homeAlt !== null ? msl - homeAlt : null;
  // from HOME's ground when possible: a constant GPS height error then cancels out
  const agl = ground === null ? null : ahl !== null && homeGround !== null ? ahl + homeGround - ground : msl !== null ? msl - ground : null;
  const why = [
    "AGL: above the ground under the plane. AHL: above HOME.",
    msl === null ? "No plane GPS fix." : `GPS ${msl.toFixed(0)} m above sea level.`,
    ground !== null ? `Ground here ${ground.toFixed(0)} m.` : msl !== null ? "No ground elevation here yet: needs internet once, or Offline map for this area." : "",
    ahl === null && msl !== null ? "AHL needs HOME." : "",
    isNum(ba.alt) ? "AHL is the plane's barometer." : "",
  ].filter(Boolean).join("\n");
  return { agl, ahl, why };
}

// ---------- camera pan. The Pi re-centres 5 s after it last heard from us, so "keep" is only ever
// sent live, from here: if this window dies or freezes, the heartbeat stops with it.
const CAM = { sentAt: 0, timer: 0, dragging: false, ignoreDrag: false, centering: false, keepAt: 0 };
const camLive = () => !baseReason() && !!(S.status && S.status.cam);
function updateCam(st) {
  const c = st.cam;
  if (!c) {      // still shown, so it's clear why the camera can't be moved
    clearTimeout(CAM.timer); CAM.timer = 0; CAM.dragging = false;
    for (const id of ["cam-pan", "cam-right", "cam-left", "cam-center"]) $(id).disabled = true;
    $("cam-pan").value = "0";
    setText("cam-ch", ""); setText("cam-val", "–"); setText("cam-us", "");
    setText("cam-why", baseReason() || (st.src === "crsf" ? "Raw CRSF mode only listens: connect in ELRS-GS mode to move the camera."
      : st.up === undefined ? "Waiting for the Pi…" : "This Pi has no camera control: its program needs the camera update, or it is turned off in config.ini."));
    camDraw();
    return;
  }
  const pan = isNum(c.pan) ? c.pan : 0, off = !!baseReason() || !c.ready;
  if (pan === 0) CAM.centering = false;
  setText("cam-ch", isNum(c.ch) ? `CH${c.ch}` : "");
  setText("cam-val", pan === 0 ? "Centred" : Math.abs(pan) >= 100 ? "180° (back)" : `${Math.abs(pan * CAM_DEG).toFixed(0)}° ${pan > 0 ? "right" : "left"}`);
  setText("cam-us", isNum(c.us) ? `${c.us} µs` : "");
  setText("cam-why", c.ready ? "" : c.why || "Not ready");
  for (const id of ["cam-pan", "cam-right", "cam-left"]) $(id).disabled = off;
  $("cam-center").disabled = !!baseReason();
  if (off) { clearTimeout(CAM.timer); CAM.timer = 0; CAM.dragging = false; }
  if (!CAM.dragging && Date.now() - CAM.sentAt > 600) $("cam-pan").value = String(pan);
  camDraw();
}
// the dial: pan -100..100 is one full turn, so -100 (1000 us) and 100 (2000 us) are the same place, at the
// back, and the dial spins on through it. Dragging turns it by how far you spin, so grabbing never makes it jump
const CAM_DEG = 1.8;
const camWrap = (v) => (v > 100 ? v - 200 : v < -100 ? v + 200 : v);
function camDraw() {
  $("cam-knob").setAttribute("transform", `rotate(${+$("cam-pan").value * CAM_DEG})`);
  $("cam-dial").classList.toggle("off", $("cam-pan").disabled);
}
{
  const dial = $("cam-dial"), inp = $("cam-pan");
  let id = null, last = 0, at = 0;   // pointer, its last angle, the dial's exact angle
  const angle = (e) => { const r = dial.getBoundingClientRect(); return Math.atan2(e.clientX - r.left - r.width / 2, r.top + r.height / 2 - e.clientY) * 180 / Math.PI; };
  dial.addEventListener("pointerdown", (e) => {
    if (inp.disabled || e.button !== 0 || id !== null) return;
    e.preventDefault();
    inp.focus({ preventScroll: true });
    id = e.pointerId; dial.setPointerCapture(id); dial.classList.add("spin");
    last = angle(e); at = +inp.value * CAM_DEG; CAM.dragging = true;
  });
  dial.addEventListener("pointermove", (e) => {
    if (e.pointerId !== id || inp.disabled || !CAM.dragging || CAM.ignoreDrag) return;
    const a = angle(e), d = ((a - last + 540) % 360) - 180;      // the short way round
    last = a;
    at += d;
    if (at > 180) at -= 360; else if (at < -180) at += 360;      // through the back: 2000 us <-> 1000 us
    const v = String(Math.round(at / CAM_DEG));
    if (v === inp.value) return;
    inp.value = v;
    inp.dispatchEvent(new Event("input"));
  });
  const drop = (e) => {
    if (e.pointerId !== id) return;
    id = null; dial.classList.remove("spin");
    if (CAM.dragging) inp.dispatchEvent(new Event("change"));
  };
  inp.addEventListener("keydown", (e) => {     // arrow keys go through the back too
    const d = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 }[e.key], v = +inp.value + d;
    if (!d || Math.abs(v) <= 100) return;
    e.preventDefault();
    inp.value = String(camWrap(v));
    inp.dispatchEvent(new Event("input"));
    inp.dispatchEvent(new Event("change"));
  });
  dial.addEventListener("pointerup", drop);
  dial.addEventListener("pointercancel", drop);
}
function camSendPan() {
  clearTimeout(CAM.timer); CAM.timer = 0;
  if (!camLive() || !S.status.cam.ready) return;
  CAM.sentAt = Date.now(); CAM.centering = false;
  send({ cmd: "cam", pan: +$("cam-pan").value });
}
function camCenter() {
  if (!camLive()) return;
  clearTimeout(CAM.timer); CAM.timer = 0;     // a pan still waiting to go out must not undo this
  CAM.ignoreDrag = CAM.dragging; CAM.centering = true; CAM.sentAt = Date.now();
  $("cam-pan").value = "0";
  camDraw();
  send({ cmd: "cam", center: true });
}
function camNudge(d) {
  if (!camLive() || !S.status.cam.ready) return;
  CAM.centering = false;
  const v = (S.status.cam.pan || 0) + d;
  // the Pi's nudge stops at the ends: past the back, send the position instead
  send(Math.abs(v) > 100 ? { cmd: "cam", pan: camWrap(v) } : { cmd: "cam", nudge: d });
}
$("cam-pan").addEventListener("input", () => {
  if (CAM.ignoreDrag) { $("cam-pan").value = "0"; camDraw(); return; }   // centred mid-drag: let go of the slider first
  CAM.dragging = true;
  camDraw();
  const wait = 100 - (Date.now() - CAM.sentAt);
  if (wait <= 0) camSendPan();
  else if (!CAM.timer) CAM.timer = setTimeout(camSendPan, wait);
});
$("cam-pan").addEventListener("change", () => {
  if (!CAM.ignoreDrag) camSendPan();          // always send where it was let go
  CAM.dragging = CAM.ignoreDrag = false;
});
window.addEventListener("pointerup", () => setTimeout(() => { CAM.ignoreDrag = false; }));   // after "change"
$("cam-right").onclick = () => camNudge(10);
$("cam-left").onclick = () => camNudge(-10);
$("cam-center").onclick = camCenter;
document.addEventListener("keydown", (e) => {
  if (e.key.toLowerCase() !== "c" || e.repeat || e.ctrlKey || e.altKey || e.metaKey || !S.status || !S.status.cam) return;
  const t = e.target;
  if (t.tagName === "TEXTAREA" || (t.tagName === "INPUT" && !/^(range|checkbox|button)$/.test(t.type))) return;
  e.preventDefault();
  camCenter();
});
function camTick() {
  if (!camLive() || CAM.centering || !S.status.cam.pan) { CAM.keepAt = 0; return; }
  if (performance.now() - CAM.keepAt < 900) return;
  CAM.keepAt = performance.now();
  if (S.ws && S.ws.readyState === 1) S.ws.send('{"cmd":"cam","keep":true}');
}
try { new Worker("ticker.js").onmessage = camTick; } catch { setInterval(camTick, 250); }

function toast(m) {
  const el = document.createElement("div");
  el.className = "toast " + (m.level || "info");
  el.textContent = m.text;
  $("toasts").append(el);
  while ($("toasts").children.length > 3) $("toasts").firstChild.remove();
  setTimeout(() => el.remove(), m.level === "error" || m.level === "warn" ? 6000 : 3000);
}

// ---------- tracker
function chip(id, cls, text) { const el = $(id); el.className = "chip " + cls; el.textContent = text; }
function updateTracker(t) {
  // the Pi left MANUAL by itself (or someone pressed AUTO elsewhere): stop aiming the test plane
  if (t.mode && t.mode !== "manual" && S.trk && S.trk.mode === "manual" && typeof TP !== "undefined" && TP.aimSince && performance.now() - TP.aimSince > 1500 && $("tp-how").value === "manual")
    tpStopAim(`tracker went to ${t.mode.toUpperCase()}`);
  const hk = t.home ? `${t.home.lat},${t.home.lon}` : "";
  const homeMoved = hk !== S.homeKey;
  S.trk = t; S.homeKey = hk;
  if (homeMoved && S.mission) showMission(S.mission);   // "From HOME" distances
  const known = Object.keys(t).length > 0;
  chip("chip-board", t.board === true ? "ok" : t.board === false ? "bad" : "", t.board === false ? "No board" : "Board");
  chip("chip-north", t.north ? "ok" : "", "NORTH");
  chip("chip-home", t.home ? "ok" : "", "HOME");
  setText("trk-mode", (t.mode || "").toUpperCase());
  $("trk-why").textContent = t.err ? `Error: ${t.err}` : t.why || (known ? "" : "–");
  $("trk-why").classList.toggle("err", !!t.err);
  setText("v-az", isNum(t.az) ? `${t.az.toFixed(0)}° · ${fmt(t.el, 0, "°")} up · ${fmtDist(t.dist)}` : "–");
  setText("v-pan", [isNum(t.front_az) && t.north ? `pointing ${t.front_az.toFixed(0)}°` : isNum(t.pan_deg) ? `pan ${t.pan_deg.toFixed(0)}°` : "", isNum(t.tilt_deg) ? `tilt ${t.tilt_deg.toFixed(0)}°` : ""]
    .filter(Boolean).join(" · ") || "–");
  drawCompass(t);
  if (t.plate && $("plate").value !== t.plate && document.activeElement !== $("plate")) {
    if (![...$("plate").options].some((o) => o.value === t.plate)) fillPlates([...PLATES, t.plate]);
    $("plate").value = t.plate;
  }
  updateButtons();
}
function show(el, on, transform) {
  el.style.display = on ? "" : "none";
  if (on && transform) el.setAttribute("transform", transform);
}
function drawCompass(t) {
  const front = isNum(t.front_az) && t.north;
  show($("cmp-front"), false);   // front_az is where the box points: the box arrow shows it
  // without NORTH the box is drawn from its own front (front at the top), so bench moves still show
  show($("cmp-box"), front || isNum(t.pan_deg), `rotate(${front ? t.front_az : t.pan_deg || 0})`);
  show($("cmp-plane"), isNum(t.az), `rotate(${t.az})`);
  show($("tg-box"), isNum(t.tilt_deg), `rotate(${-Math.max(0, Math.min(90, t.tilt_deg || 0))})`);
  show($("tg-plane"), isNum(t.el), `rotate(${-Math.max(-5, Math.min(90, t.el || 0))})`);
}
function fillPlates(list) {
  const cur = $("plate").value || S.trk.plate;
  $("plate").innerHTML = (list && list.length ? list : PLATES).map((p) => `<option value="${esc(p)}">${esc(p)}</option>`).join("");
  if (cur) $("plate").value = cur;
}
fillPlates(PLATES);

function baseReason() {
  if (S.replay) return "Replaying a recording: go back to live first";
  if (S.link.state !== "connected") return "Not connected to the Pi";
  return null;
}
function reasons() {
  const base = baseReason(), t = S.trk || {}, fix = hasFix((S.status || {}).gps);
  const noBoard = t.board === false ? "No tracker board connected" : null;
  return {
    north: base,
    north_from_plane: base || (!t.home ? "Set HOME first" : !fix ? "No plane GPS fix yet" : null),
    home: base || (!fix ? "No plane GPS fix yet: right-click the map to set HOME there" : null),
    test: base || noBoard,
    auto: base || noBoard || (!t.north ? "Set NORTH first" : !t.home ? "Set HOME first" : null),
    manual: base || noBoard,
    jog: base || noBoard,
    motor: base || noBoard,
    plate: base,
  };
}
function updateButtons() {
  const r = reasons();
  for (const b of document.querySelectorAll("[data-op]")) {
    const why = r[b.dataset.op];
    b.disabled = !!why;
    b.title = why || b.dataset.desc || "";
  }
  for (const b of document.querySelectorAll("[data-jog]")) { b.disabled = !!r.jog; b.title = r.jog || b.title; }
  $("jog-step").disabled = !!r.jog;
  const running = !!(S.motor && S.motor.state === "running");
  for (const id of ["mt-go", "mt-park", "mt-run"]) { const b = $(id); b.dataset.desc ??= b.title; b.disabled = !!r.motor || (running && id === "mt-run"); b.title = r.motor || b.dataset.desc; }
  $("mt-stop").disabled = !!baseReason();
  $("plate").disabled = !!r.plate;
  $("trk-reason").textContent = baseReason() || "";
  if (typeof updateMissionButtons === "function" && $("mis-up")) updateMissionButtons();
}
for (const b of document.querySelectorAll("[data-op]")) {
  b.onclick = () => {
    const op = b.dataset.op, c = { cmd: "trk", op };
    if (!(op === "auto" && $("tp-how").value === "spoof")) tpStopAim(`${op.toUpperCase()} pressed`);
    if (op === "manual") { c.pan = isNum(S.trk.pan_deg) ? S.trk.pan_deg : 0; c.tilt = isNum(S.trk.tilt_deg) ? S.trk.tilt_deg : 0; }
    send(c);
  };
}
function jog(dx, dy, step) {
  if (reasons().jog) return;
  tpStopAim("jog");
  send({ cmd: "trk", op: "jog", pan: dx * step, tilt: dy * step });
}
for (const b of document.querySelectorAll("[data-jog]")) {
  const [dx, dy] = b.dataset.jog.split(",").map(Number);
  b.onclick = () => jog(dx, dy, +$("jog-step").value);
}
$("tracker").addEventListener("keydown", (e) => {
  const dir = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[e.key];
  if (!dir || e.target.tagName === "SELECT" || e.target.tagName === "INPUT") return;
  e.preventDefault();
  jog(dir[0], dir[1], e.shiftKey ? 10 : +$("jog-step").value);
});
// ---------- motor (stepper) bench test
function goTo(pan, tilt) {
  if (reasons().motor) return;
  if (!isNum(pan) || !isNum(tilt) || tilt < 0 || tilt > 90) { logEvent({ ev: "app", text: "Go to: pan is any angle, tilt 0 to 90°", level: "warn" }); return; }
  send({ cmd: "trk", op: "manual", pan: ((pan % 360) + 360) % 360, tilt });
}
$("mt-go").onclick = () => goTo(parseFloat($("mt-pan").value), parseFloat($("mt-tilt").value));
$("mt-park").onclick = () => goTo(0, 0);
$("mt-run").onclick = () => {
  if (reasons().motor) return;
  const n = Math.max(1, Math.min(20, parseInt($("mt-repeats").value, 10) || 1));
  $("mt-repeats").value = n;
  send({ app: "motor_test", pattern: $("mt-pattern").value, repeats: n });
};
$("mt-stop").onclick = () => send({ app: "motor_stop" });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && S.motor && S.motor.state === "running" && !document.querySelector("dialog[open]")) send({ app: "motor_stop" });
});
function showMotor(m) {
  S.motor = m || null;
  updateButtons();
  const st = $("mt-status"), list = $("mt-results");
  if (!m) return;
  const tgt = m.target ? `pan ${m.target[0]}°, tilt ${m.target[1]}°` : "";
  st.className = "mt-status " + (m.state === "done" && !m.missed ? "ok" : m.state === "running" ? "" : "warn");
  st.textContent = m.state === "running" ? `${m.title}: move ${m.step} of ${m.total} → ${tgt}` : `${m.title}: ${m.note || m.state}`;
  list.innerHTML = (m.results || []).map((r) => {
    const cls = r.ok === false ? "bad" : r.ok === null ? "blind" : "";
    const what = r.ok === true ? `arrived in ${r.secs.toFixed(1)} s`
      : r.ok === false ? `NOT arrived after ${r.secs.toFixed(0)} s${r.at ? ` (at ${r.at[0]}°, ${r.at[1]}°)` : ""}` : "no position reported";
    return `<li class="${cls}">pan ${r.pan}°, tilt ${r.tilt}°: ${what}</li>`;
  }).join("");
  list.scrollTop = list.scrollHeight;
}

$("plate").onchange = () => send({ cmd: "trk", op: "plate", plate: $("plate").value });

// ---------- event log
function logEvent(m) {
  if (typeof m.text === "string" && /^command: .*\bcam\b.*\bkeep\b/.test(m.text)) return;   // the Pi may echo each heartbeat
  const li = document.createElement("li");
  li.className = m.level || (m.ev === "err" ? "error" : "info");
  const ts = isNum(m.t) ? new Date(m.t * 1000) : new Date();
  const text = m.text != null ? m.text : JSON.stringify(m);
  li.innerHTML = `<time>${ts.toLocaleTimeString()}</time><span class="src">${esc(m.ev)}</span>${esc(text)}`;
  const ol = $("events");
  ol.prepend(li);
  while (ol.children.length > 300) ol.lastChild.remove();
}

// ---------- replay
function setReplay(r) {
  const was = !!S.replay;
  S.replay = r || null;
  $("replay-bar").hidden = !r;
  if (r) {
    setText("rp-file", r.file);
    setText("rp-play", r.state === "playing" ? "Pause" : r.state === "ended" ? "Replay" : "Play");
    $("rp-seek").max = String(r.len || 1);
    if (!S.seeking) $("rp-seek").value = String(r.pos);
    setText("rp-time", `${mmss(r.pos)} / ${mmss(r.len)}`);
    if (document.activeElement !== $("rp-speed")) $("rp-speed").value = String(r.speed);
  }
  if (was !== !!r) updateButtons();
}
$("rp-play").onclick = () => send({ app: "replay_ctl", op: S.replay && S.replay.state === "playing" ? "pause" : "play" });
$("rp-seek").addEventListener("input", () => { S.seeking = true; });
$("rp-seek").addEventListener("change", () => { S.seeking = false; send({ app: "replay_ctl", op: "seek", value: +$("rp-seek").value }); });
$("rp-speed").onchange = () => send({ app: "replay_ctl", op: "speed", value: +$("rp-speed").value });
$("rp-stop").onclick = () => send({ app: "replay_ctl", op: "stop" });

// ---------- recordings dialog
$("btn-sessions").onclick = () => { setText("sess-msg", ""); send({ app: "sessions" }); $("dlg-sessions").showModal(); };
$("sess-close").onclick = () => $("dlg-sessions").close();
$("sess-open").onclick = () => send({ app: "open", what: "folder" });
function renderSessions(m) {
  setText("sess-folder", m.folder || "");
  const cur = m.recording && m.recording.file;
  const rows = (m.items || []).map((s) => {
    const start = isNum(s.start) ? new Date(s.start * 1000).toLocaleString() : s.name;
    const size = s.size > 1e6 ? `${(s.size / 1e6).toFixed(1)} MB` : `${Math.ceil(s.size / 1e3)} kB`;
    const n = esc(s.name);
    return `<tr><td title="${n}">${esc(start)}${s.name === cur ? ' <span class="chip bad">recording</span>' : ""}</td>
      <td>${mmss(s.duration || 0)}</td><td>${size}</td>
      <td><button data-replay="${n}">Replay</button><button data-export="${n}" data-fmt="kml" title="Google Earth">KML</button><button data-export="${n}" data-fmt="gpx">GPX</button><button data-export="${n}" data-fmt="csv">CSV</button></td></tr>`;
  });
  $("sess-rows").innerHTML = rows.join("") || '<tr><td colspan="4" class="muted">No recordings yet.</td></tr>';
  for (const b of $("sess-rows").querySelectorAll("[data-replay]")) {
    b.onclick = () => { send({ app: "replay", file: b.dataset.replay, speed: 1 }); $("dlg-sessions").close(); };
  }
  for (const b of $("sess-rows").querySelectorAll("[data-export]")) {
    b.onclick = () => { setText("sess-msg", "Exporting…"); send({ app: "export", file: b.dataset.export, fmt: b.dataset.fmt }); };
  }
}
function showExported(m) {
  const p = $("sess-msg");
  p.innerHTML = `Saved <b>${esc(m.name)}</b>. <button id="sess-open-file">Open</button>` +
    (m.fmt === "kml" ? ' <span class="muted">(opens in Google Earth if it is installed)</span>' : "");
  $("sess-open-file").onclick = () => send({ app: "open", what: "file", file: m.name });
}

// a big banner when the data comes from tools/fake_pi, so simulated flights can't be mistaken for real ones
function setSim(ver) { $("simbar").hidden = !/fake/i.test(String(ver)); }

// ---------- what the Pi hears: radio in, TX module, plane telemetry
function updateHealth(st) {
  const p = st.ppm, m = st.mod, air = st.air;
  chip("chip-ppm", !p ? "" : p.ok && !p.fs ? "ok" : "bad", !p ? "" : p.ok ? (p.fs ? "Radio: failsafe" : `Radio ${p.hz || ""} Hz`.trim()) : "Radio: none");
  chip("chip-mod", !m ? "" : m.ok ? "ok" : "bad", !m ? "" : m.ok ? `TX module${m.name ? ": " + m.name : ""}` : m.tx ? "TX module: no reply" : "TX module: none");
  chip("chip-air", air === undefined ? "" : air ? "ok" : "bad", air === undefined ? "" : air ? "Plane telemetry" : "No plane telemetry");
  let why = "";
  if (m && !m.tx) why = "The Pi doesn't see a TX module.";
  else if (m && !m.ok) why = "The TX module isn't answering the Pi: check it is powered and its wiring / baud rate to the Pi.";
  else if (air === false) why = "No telemetry from the plane: is it powered and bound to this TX module?";
  if (m && m.warn) why = (why + " " + m.warn).trim();
  setText("tele-why", why);
}

// ---------- raw telemetry tab
const RAW = { log: [], last: null, lastT: 0, dirty: false };
function rawMsg(m) {
  if ($("raw-pause").checked) return;
  const ts = new Date().toLocaleTimeString([], { hour12: false });
  RAW.log.push(`${ts} ${JSON.stringify(m)}`);
  if (RAW.log.length > 300) RAW.log.splice(0, RAW.log.length - 300);
  if (!m.ev) { RAW.last = m; RAW.lastT = Date.now(); }
  RAW.dirty = true;
}
setInterval(() => {   // redraw at most 4 times a second, only while the tab is open
  if ($("raw").hidden) return;
  setText("raw-age", RAW.lastT ? `status ${((Date.now() - RAW.lastT) / 1000).toFixed(1)} s ago` : "");
  if (!RAW.dirty) return;
  RAW.dirty = false;
  if (RAW.last) setText("raw-status", JSON.stringify(RAW.last, null, 2));
  const el = $("raw-log"), atEnd = el.scrollTop + el.clientHeight >= el.scrollHeight - 20;
  el.textContent = RAW.log.join("\n");
  if (atEnd) el.scrollTop = el.scrollHeight;
}, 250);
function showTab(which) {
  for (const [id, el] of [["events", "events"], ["plane", "plane"], ["raw", "raw"]]) {
    $(el).hidden = which !== id; $("tab-" + id).classList.toggle("on", which === id);
  }
  RAW.dirty = true; drawPlane();
}
$("tab-events").onclick = () => showTab("events");
$("tab-plane").onclick = () => showTab("plane");
$("tab-raw").onclick = () => showTab("raw");

// plane telemetry: everything in the status except the Pi's own fields
const PI_KEYS = new Set(["up", "ppm", "mod", "air", "gcs", "trk", "ver", "t"]);
function flatten(obj, prefix, out) {
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object" && !Array.isArray(v)) flatten(v, key, out);
    else out.push([key, v]);
  }
  return out;
}
function drawPlane() {
  if ($("plane").hidden) return;
  const st = S.status || {};
  const groups = Object.keys(st).filter((k) => !PI_KEYS.has(k)).sort();
  const n = groups.reduce((a, g) => a + (st[g] && typeof st[g] === "object" ? flatten(st[g], "", []).length : 1), 0);
  setText("plane-info", !S.status ? "No status from the Pi yet."
    : groups.length ? `${n} values from the plane${st.air === false ? " (the Pi says air: false)" : ""}`
    : `Nothing from the plane: the Pi hasn't passed on any plane telemetry${st.air === false ? " (air: false)" : ""}.`);
  $("plane-table").innerHTML = groups.map((g) => {
    const v = st[g];
    if (!v || typeof v !== "object" || Array.isArray(v)) return `<tr><td>${esc(g)}</td><td>${esc(JSON.stringify(v))}</td></tr>`;
    const old = isNum(v.age) && v.age > 3;
    return `<tr class="grp"><td colspan="2">${esc(g)}${old ? ` · ${v.age.toFixed(0)} s old` : ""}</td></tr>` +
      flatten(v, "", []).map(([k, x]) => `<tr class="${old ? "old" : ""}"><td>${esc(k)}</td><td>${esc(typeof x === "string" ? x : JSON.stringify(x))}</td></tr>`).join("");
  }).join("");
}
setInterval(drawPlane, 250);
$("raw-copy").onclick = () => {
  const text = (RAW.last ? JSON.stringify(RAW.last, null, 2) + "\n\n" : "") + RAW.log.join("\n");
  navigator.clipboard.writeText(text).then(() => setText("raw-age", "copied"), () => setText("raw-age", "copy failed"));
};

// ---------- Wi-Fi hotspot and Pi tools (update over SSH, diag.txt)
S.wifi = null; S.ptJob = null;
const armed = (st) => !!(st && st.ppm && Array.isArray(st.ppm.ch) && st.ppm.ch[4] > 1700);
function updateWifi(st) {
  const w = st.wifi || null;
  S.wifi = w;
  const b = $("wifi-btn"), isArmed = armed(st);
  b.hidden = !w;
  if (!w) return;
  const left = isNum(w.auto_off_s) ? ` · off in ${mmss(w.auto_off_s)}` : "";
  const text = !w.on ? "Wi-Fi off" : !w.connected ? "Wi-Fi starting…"
    : `Wi-Fi ${w.ssid || ""} · ${w.ip || ""}${isNum(w.clients) ? ` · ${w.clients} joined` : ""}${left}`;
  b.textContent = text;
  b.className = "wifi" + (w.on ? (w.connected ? " up" : " on") : "");
  b.disabled = !!baseReason() || (!w.on && isArmed);
  b.title = isArmed && !w.on ? "The plane is armed: the Pi won't turn Wi-Fi on" : b.title;
  setText("pt-wifi-txt", text);
  chip("pt-wifi", w.connected ? "ok" : w.on ? "" : "bad", w.connected ? "hotspot up" : w.on ? "starting" : "Wi-Fi off");
  $("pt-wifi-on").disabled = w.on || isArmed || !!baseReason();
  ptButtons();
}
$("wifi-btn").onclick = () => send({ cmd: "wifi", on: !(S.wifi && S.wifi.on) });
$("pt-wifi-on").onclick = () => send({ cmd: "wifi", on: true });
$("btn-pitools").onclick = () => { ptButtons(); $("dlg-pitools").showModal(); };
$("pt-close").onclick = () => $("dlg-pitools").close();
$("pt-join").onclick = () => send({ app: "wlan", op: "join" });
$("pt-off").onclick = () => { send({ cmd: "wifi", on: false }); send({ app: "wlan", op: "rejoin" }); };
const ptHost = () => $("pt-host").value.trim() || "192.168.4.1";
$("pt-check").onclick = () => send({ app: "pi_job", what: "check", host: ptHost() });
$("pt-key").onclick = () => send({ app: "pi_job", what: "key", host: ptHost() });
$("pt-diag").onclick = () => send({ app: "pi_job", what: "diag", host: ptHost() });
function ptLog(line) {
  const el = $("pt-log");
  el.textContent += line + "\n";
  if (el.textContent.length > 200000) el.textContent = el.textContent.slice(-150000);
  el.scrollTop = el.scrollHeight;
}
function ptJob(m) {
  S.ptJob = m.state === "running" ? m.what : null;
  if (m.what === "update" && m.state !== "running")
    ptLog(m.state === "done" ? "✔ Update finished. Turn Wi-Fi off when you're done (button below)." : "✖ Update failed: see above.");
  ptButtons();
}
// the chosen folder's files: app/*.py and config.ini are ticked by default
let ptFiles = [];
$("pt-folder").onchange = () => {
  ptFiles = [...$("pt-folder").files].map((f) => ({ f, rel: f.webkitRelativePath.split("/").slice(1).join("/") }))
    .filter((x) => x.rel && !/(^|\/)(__pycache__|\.git|\.venv)(\/|$)/.test(x.rel) && x.f.size < 7e5 && /^[\w\-]+(\/[\w\-]+)*\.\w{1,8}$/.test(x.rel))
    .sort((a, b) => a.rel.localeCompare(b.rel));
  $("pt-files").innerHTML = ptFiles.length ? ptFiles.map((x, i) =>
    `<label><input type="checkbox" data-i="${i}" ${/^app\/[^/]+\.py$|^config\.ini$/.test(x.rel) ? "checked" : ""}> ${esc(x.rel)}</label>`).join("")
    : '<span class="muted">No usable files in that folder.</span>';
  ptButtons();
};
$("pt-files").addEventListener("change", ptButtons);
const ptChosen = () => [...document.querySelectorAll("#pt-files input:checked")].map((c) => ptFiles[+c.dataset.i]);
function ptButtons() {
  const up = !!(S.wifi && S.wifi.connected), busy = !!S.ptJob, n = ptChosen().length;
  $("pt-update").disabled = !up || busy || !n;
  $("pt-update").title = !up ? "Turn the Pi's hotspot on first (and join it)" : !n ? "Choose the Pi program folder and tick files" : busy ? "Busy" : `Copy ${n} files and restart the Pi program`;
  for (const id of ["pt-check", "pt-key", "pt-diag"]) $(id).disabled = busy;
}
$("pt-update").onclick = async () => {
  const chosen = ptChosen();
  if (!chosen.length || !confirm(`Copy ${chosen.length} files to the Pi and restart its program?\n\n${chosen.map((x) => x.rel).join("\n")}`)) return;
  const b64 = (f) => new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",")[1] || ""); r.onerror = bad; r.readAsDataURL(f); });
  const files = await Promise.all(chosen.map(async (x) => ({ path: x.rel, b64: await b64(x.f) })));
  send({ app: "stage_clear" });
  for (const f of files) send({ app: "stage_file", ...f });
  send({ app: "pi_job", what: "update", host: ptHost() });
};

// ---------- INAV mission
const misLayer = L.layerGroup().addTo(map);
S.mission = null;
$("btn-mission").onclick = () => { updateMissionButtons(); $("dlg-mission").showModal(); };
$("mis-close").onclick = () => $("dlg-mission").close();
$("mis-file").onchange = () => {
  const f = $("mis-file").files[0];
  if (!f) return;
  if (f.size > 1e6) { setText("mis-info", "That file is too big for a mission."); return; }
  f.text().then((text) => send({ app: "mission_load", name: f.name, text }));
  $("mis-file").value = "";
};
$("mis-clear").onclick = () => send({ app: "mission_clear" });
$("mis-up").onclick = () => {
  const m = S.mission;
  if (m && confirm(`Upload ${m.name} (${m.wps.length} waypoints) to the plane? It replaces the mission on the flight controller.`))
    send({ app: "mission_upload" });
};
function updateMissionButtons() {
  const why = !S.mission ? "Open a .mission file first" : baseReason();
  $("mis-up").disabled = !!why;
  $("mis-up").title = why || "Send this mission to the flight controller";
  $("mis-clear").disabled = !S.mission;
}
function showMission(m) {
  S.mission = m || null;
  misLayer.clearLayers();
  updateMissionButtons();
  if (!m) { setText("mis-info", "No mission open."); $("mis-table").innerHTML = ""; return; }
  const s = m.summary;
  const NOPOS = ["RTH", "JUMP", "SET_HEAD"];
  const pts = m.wps.filter((w) => !NOPOS.includes(w.action));
  // distances: leg from the previous positioned waypoint, running total, and from HOME (the tracker's, else waypoint 1)
  const th = (S.trk || {}).home, home = th && isNum(th.lat) ? L.latLng(th.lat, th.lon) : pts.length ? L.latLng(pts[0].lat, pts[0].lon) : null;
  const homeName = th && isNum(th.lat) ? "HOME" : "WP 1";
  let prev = null, total = 0, far = 0;
  const info = new Map();
  for (const w of pts) {
    const ll = L.latLng(w.lat, w.lon), leg = prev ? map.distance(prev, ll) : null;
    total += leg || 0;
    const fh = home ? map.distance(home, ll) : null;
    far = Math.max(far, fh || 0);
    info.set(w.no, { leg, brg: prev ? brg(prev, ll) : null, total, fh });
    prev = ll;
  }
  const back = home && prev ? map.distance(prev, home) : 0;     // RTH leg home
  const hasRth = m.wps.some((w) => w.action === "RTH");
  setText("mis-info", `${m.name}: ${s.count} waypoints · ${fmtLen(total)} of legs` +
    (hasRth && back > 1 ? ` + ${fmtLen(back)} RTH = ${fmtLen(total + back)}` : "") +
    ` · farthest ${fmtLen(far)} from ${homeName} · up to ${s.max_alt.toFixed(0)} m.`);
  $("mis-table").innerHTML = `<table><tr><th>#</th><th>Action</th><th>Alt</th><th>Leg</th><th>Brg</th><th>Total</th><th>From ${homeName}</th><th>Lat</th><th>Lon</th><th>P1</th><th>P2</th><th>P3</th></tr>` +
    m.wps.map((w) => {
      const i = info.get(w.no) || {};
      return `<tr><td>${w.no}</td><td>${esc(w.action)}</td><td>${w.alt.toFixed(0)} m</td><td>${i.leg != null ? fmtLen(i.leg) : ""}</td>` +
        `<td>${i.brg != null ? i.brg.toFixed(0) + "°" : ""}</td><td>${i.total != null && i.leg != null ? fmtLen(i.total) : ""}</td>` +
        `<td>${i.fh != null ? fmtLen(i.fh) : w.action === "RTH" && back ? fmtLen(back) + " back" : ""}</td>` +
        `<td>${w.lat.toFixed(6)}</td><td>${w.lon.toFixed(6)}</td><td>${w.p1}</td><td>${w.p2}</td><td>${w.p3}</td></tr>`;
    }).join("") + "</table>";
  if (!pts.length) return;
  L.polyline(pts.map((w) => [w.lat, w.lon]), { color: "#00bcd4", weight: 2.5, dashArray: "6 5" }).addTo(misLayer);
  for (let k = 1; k < pts.length; k++) {      // leg length at each leg's middle
    const a = pts[k - 1], b = pts[k];
    L.tooltip({ permanent: true, direction: "center", className: "leg-lbl", interactive: false })
      .setLatLng([(a.lat + b.lat) / 2, (a.lon + b.lon) / 2]).setContent(fmtLen(info.get(b.no).leg)).addTo(misLayer);
  }
  for (const w of pts) {
    const i = info.get(w.no);
    L.marker([w.lat, w.lon], { icon: L.divIcon({ className: "wp-num", html: String(w.no) }) })
      .bindTooltip(`${w.no} ${w.action} · ${w.alt.toFixed(0)} m` + (i.leg != null ? `<br>leg ${fmtLen(i.leg)} at ${i.brg.toFixed(0)}° · total ${fmtLen(i.total)}` : "") +
        (i.fh != null ? `<br>${fmtLen(i.fh)} from ${homeName}` : "")).addTo(misLayer);
  }
  const key = m.name + ":" + m.wps.length;
  if (S.misFit !== key) { S.misFit = key; map.fitBounds(L.latLngBounds(pts.map((w) => [w.lat, w.lon])).pad(0.2)); }
}

// ---------- offline map dialog
function currentArea() {
  // the map can show copies of the world (longitude past ±180): bring the area back to -180..180
  const b = map.getBounds();
  let w = b.getWest(), e = b.getEast();
  if (e - w >= 360) { w = -180; e = 180; }
  else { const k = Math.floor((w + 180) / 360) * 360; w -= k; e = Math.min(180, e - k); }
  return [Math.max(-85, b.getSouth()), w, Math.min(85, b.getNorth()), e];
}
$("btn-offline").onclick = () => {
  const z = Math.max(1, Math.min(18, map.getZoom()));
  $("off-zmin").value = z;
  $("off-zmax").value = Math.min(z + 3, 18);
  setText("off-info", "Count the tiles first.");
  $("off-go").disabled = true;
  $("dlg-offline").showModal();
};
$("off-close").onclick = () => $("dlg-offline").close();
const offReq = () => ({ src: "esri", bbox: S.offArea, zmin: +$("off-zmin").value, zmax: +$("off-zmax").value });
$("off-est").onclick = () => { S.offArea = currentArea(); send({ app: "tiles_estimate", ...offReq() }); };
$("off-zmin").oninput = $("off-zmax").oninput = () => { $("off-go").disabled = true; };
$("off-go").onclick = () => { $("off-go").disabled = true; send({ app: "tiles_download", ...offReq() }); };
$("off-cancel").onclick = () => send({ app: "tiles_cancel" });
function showEstimate(m) {
  const mb = (m.total * 0.025).toFixed(0);
  setText("off-info", m.ok
    ? `${m.total} tiles (about ${mb} MB), ${m.cached} already saved.`
    : `${m.total ? m.total + " tiles. " : ""}${m.problem}`);
  $("off-go").disabled = !m.ok;
}
function showTiles(m) {
  const running = m.state === "running";
  $("off-prog").hidden = false;
  $("off-prog").max = m.total || 1;
  $("off-prog").value = m.done;
  $("off-cancel").hidden = !running;
  setText("off-info", running ? `Downloading: ${m.done} of ${m.total}…`
    : `${{ done: "Done", cancelled: "Stopped", error: "Stopped" }[m.state] || m.state}: ${m.fetched} downloaded, ` +
      `${m.skipped} already saved, ${m.failed} failed. ${m.message || ""}`);
  if (!running && tiles) tiles.redraw();
}

connectWs();
