# ELRS-GS Desktop

Windows ground-station app for the ELRS-GS Pi (tracker edition v3.3-aat), over Bluetooth.

## Status

| Milestone | State |
|---|---|
| M0 set-up | Done. `gcs.html` / `web.py` from the Pi package not copied yet (not downloaded) |
| M1 link + CLI | Done and tested against fake_pi. **Not yet tested on the real Pi** |
| M2 fake_pi | Done, with a **stand-in tracker**; swap in the real `tracker.py` + `FakeMarlin` later |
| M3 bridge + window | Done: own UI (map, flight data, events). The INAV mission planner from `gcs.html` is phase 2 |
| M4 tracker panel | Done: NORTH, NORTH from plane, SET HOME, direction test, AUTO, MANUAL, jog (buttons + arrow keys), plate, compass, tilt gauge, right-click "Tracker is here" |
| Motor (stepper) test | Done: go to pan/tilt, Park 0/0, jog 0.5°–90°, patterns (pan/tilt sweeps, repeatability, 1° steps) ×1–20 with per-move arrival times, STOP (button or Esc) holds where it is |
| M5 record / replay / export | Done: recording on by default, replay 1–10× with seek, KML / GPX / CSV |
| INAV mission upload | Done: "Mission" opens an INAV Configurator / mwp `.mission` file, shows it on the map, uploads it with `mis_up`. **Message format unconfirmed** (see below) |
| M6 offline map | Done: tiles cached as you browse; "Offline map" downloads the satellite area on screen (≤ 3000 tiles) |
| M7 packaging | Done: `dist\ELRS-GS\ELRS-GS.exe` builds and runs. Field checklist not run |

## Bench / field checklist (still to do, needs the hardware)

1. Pi on, then `.\.venv\Scripts\python -m app.link`: status lines every second (M1).
2. Same with `COM9`. Turn the Pi off and on: it reconnects by itself.
3. Open the app, mwp connected at the same time: both work.
4. NORTH, SET HOME, direction test, jog: the box moves the right way.
   Stepper bench test (Tracker → Motor test, NORTH/HOME not needed): mark the base and plate with a
   pencil; Park 0/0; run "Pan 0↔90" and "Tilt 0↔60" ×10: the marks still line up afterwards (no lost
   steps). Run the pan and tilt sweeps: no stalls or skipping, cables don't wind up past 270°. "Pan 1°
   steps": every step visibly moves. Try STOP / Esc mid-move: the box stops. Move times are only
   measured if the Pi reports `pan_deg` / `tilt_deg`; otherwise each step waits 3 s and you judge by eye.
5. Walk the plane 50 m around the tracker; check Bluetooth range to the box.
6. Record 30 min, replay it, open the KML in Google Earth.

**Check against the Pi code** (fake_pi was written from the plan, not the Pi's source): the `hello` /
`trk_hello` event shapes, telemetry field names (`link.rssi1`, `gps.sats`, ...), the units of `gps.spd`
(the UI assumes m/s), whether `gps.alt` is MSL (KML uses it as absolute altitude), the `trk` fields
(`tilt`, `side`; `pan_deg` / `tilt_deg` exist only in fake_pi, and the motor test uses them to time moves),
the `mis_up` message (the app sends `{"cmd":"mis_up","wps":[{no, action, lat, lon, alt, p1, p2, p3, flag}]}`,
alt in metres, as in the .mission file; check against gcs.html), whether `manual` takes absolute `pan` (0–360 from the box's front) and `tilt` (0–90) and moves there
at once (the motor test and Go/Park send it), the pan range/wrap of the real box, and what `set_home` does without `alt`
(the map's right-click sends lat/lon only).

## Altitudes

- **AHL**, above HOME: `gps.alt` (above sea level on the real Pi) minus HOME's altitude, or the plane's
  barometer if it sends one. A HOME set by right-clicking the map has no altitude, so the ground there is used.
- **AGL**, above the ground under the plane: uses elevation tiles (AWS Terrain Tiles), cached like the map.
  "Offline map" downloads them with the area. Without them AGL shows "–". It ignores trees and
  buildings, and GPS height can be 10 m or more off: don't use it for terrain clearance.

## Camera pan

The card shows when the Pi's status has `cam`; without it the Flight panel says the Pi doesn't have camera pan.
Pan -100..100 is 180° left to 180° right of the nose. The servo has no position feedback, so the card shows the
commanded angle, and it turns the long way between the two ends, so the slider and dial stop there.
Keys: **C** centre, **[** left, **]** right. The rules are in `ui/cam.js`, tested by `tests/test_cam_ui.py` (needs node).
While the pan isn't 0 the window sends `{"cmd":"cam","keep":true}` every second. The backend never sends it by
itself and drops one that waited over 1 s, so if the window closes or freezes the Pi centres the camera 5 s later.

## INAV mode list

The Pi keeps the camera centred unless it knows that no INAV mode is on CH7. It reads the list from the plane, or
uses its saved copy. **Load mode list** (Flight panel) takes the output of INAV's `aux` or `diff all` and sends the
aux lines as `{"cmd":"modes_text","text":...}`. Load it again after changing modes in INAV.

## Updating the Pi over its hotspot (Pi tools)

1. The Pi's own hotspot, ELRS-GS (Pi at 192.168.4.1), starts at boot and stays on, also while armed. It never
   joins your home Wi-Fi. **Wi-Fi** (connection bar) turns it off until you turn it on again or the Pi reboots.
   It's a 2.4/5 GHz radio next to the ELRS antenna, so consider turning it off to fly.
2. **Pi tools → Join ELRS-GS on this PC.** The first time, Windows asks for the hotspot password from the
   Pi's `config.ini`. The app never stores it. This PC has no internet while it's joined.
3. **Set up SSH key** (once). The app makes its own key in `%APPDATA%\ELRS-GS\ssh`, then opens a window
   where you type colin's Pi password once. After that, **Check** should say "Key works".
4. Choose the Pi program folder. `app/*.py` and `config.ini` are ticked by default. Then press **Update Pi**.
   It copies the files to `/tmp/elrs-gs-update/`, then runs
   `sudo cp -r /tmp/elrs-gs-update/* /boot/firmware/elrs-gs/ && sudo systemctl restart elrs-gs`.
   Bluetooth drops for about 10 s and reconnects by itself. The log is in `%APPDATA%\ELRS-GS\pi-update.log`.
5. **Get diag.txt** shows the Pi's diag file, with no SD card pulling needed.
6. **Turn Wi-Fi off and rejoin my network.**

Desk testing: `python -m app.main --target tcp://127.0.0.1:5799 --fake-ssh <folder>` uses a local folder
instead of SSH, and only logs the netsh commands.

## Pi side: GPS spoof for the test plane (`sim_gps`)

The test plane's "Spoof plane GPS" mode runs the Pi's own AUTO tracking on a fake position, so the
test goes through the same code as a real flight. The Pi needs one new tracker op (fake_pi has it):

- `{"cmd":"trk","op":"sim_gps","lat":..,"lon":..,"alt":..}` (alt in metres MSL, the same frame as
  HOME's alt), sent 4 times a second: use it **in place of the plane's GPS for the tracker only**
  (not for telemetry, logs or mwp).
- Expire it **2 s** after the last one, so a crashed or closed app can never keep steering the box,
  and the real GPS takes over again by itself.
- `{"cmd":"trk","op":"sim_gps","off":true}`: drop it at once.
- Put `"sim": true` in `trk` while a spoof is active, and announce on/off with a `trk` event.
- Don't echo each `sim_gps` command as a "command: app ..." event (the app hides them anyway).

Until the Pi has it, the app shows "this Pi doesn't support GPS spoofing yet" if the Pi answers
with an unknown-op error. "Aim with MANUAL" works today but bypasses the Pi's AUTO code.

## Run from source

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m pytest                                  # 102 tests
.\.venv\Scripts\python -m app.main                                # the app (saved target, default auto)
.\.venv\Scripts\python -m tools.fake_pi -v                        # a stand-in Pi on tcp://127.0.0.1:5761 ... (--pan-rate/--tilt-rate °/s; 0 = stalled motor)
.\.venv\Scripts\python -m app.main --target tcp://127.0.0.1:5761  # ... and the app against it
.\.venv\Scripts\python -m app.main --browser                      # no window: open http://127.0.0.1:47615/
.\.venv\Scripts\python -m app.link --list                         # paired devices and Bluetooth COM ports
```

## Build

```powershell
.\.venv\Scripts\pyinstaller build.spec --noconfirm     # -> dist\ELRS-GS\ELRS-GS.exe (one folder, ~24 MB)
powershell -ExecutionPolicy Bypass -File tools\install_shortcut.ps1   # Start-menu shortcut
```

Settings, recordings (`sessions\`, ~15 MB/hour) and map tiles (`tiles\`) are in `%APPDATA%\ELRS-GS`.

## How it fits together

```
Pi ⇄ Bluetooth (JSON lines) ⇄ link.py ⇄ backend.py ⇄ bridge.py (127.0.0.1:47615, /ws) ⇄ window (ui/)
                                          ├ recorder.py   sessions/*.jsonl, replay
                                          ├ export.py     GPX / KML / CSV
                                          └ tiles.py      tile cache + area download
```

- The WebSocket passes Pi messages and `{"cmd":...}` commands through unchanged, so the Pi's `gcs.html`
  can be dropped in later. App messages use `"app"` (UI → app) and `"app_ev"` (app → UI).
- Only pages from the bridge itself can open `/ws` (Host and Origin checks), so a website open in a
  browser can't send tracker commands. Only one copy of the app can run (the port is exclusive).
- Commands sent while disconnected, or queued when the link drops, are dropped with a notice,
  never sent late. Tracker buttons are disabled with the reason in their tooltip.
- OpenStreetMap forbids bulk downloads, so only the satellite map has "Offline map"; OSM tiles you view
  are still cached.
- `app\link.py` details: hello on every connection; 6 s without JSON after hello, or 3 s of silence,
  drops and retries (0.5 s doubling to 10 s); raw CRSF bytes before the switch are skipped.
