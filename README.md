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
| M5 record / replay / export | Done: recording on by default, replay 1–10× with seek, KML / GPX / CSV |
| M6 offline map | Done: tiles cached as you browse; "Offline map" downloads the satellite area on screen (≤ 3000 tiles) |
| M7 packaging | Done: `dist\ELRS-GS\ELRS-GS.exe` builds and runs. Field checklist not run |

## Bench / field checklist (still to do, needs the hardware)

1. Pi on, then `.\.venv\Scripts\python -m app.link`: status lines every second (M1).
2. Same with `COM9`. Turn the Pi off and on: it reconnects by itself.
3. Open the app, mwp connected at the same time: both work.
4. NORTH, SET HOME, direction test, jog: the box moves the right way.
5. Walk the plane 50 m around the tracker; check Bluetooth range to the box.
6. Record 30 min, replay it, open the KML in Google Earth.

**Check against the Pi code** (fake_pi was written from the plan, not the Pi's source): the `hello` /
`trk_hello` event shapes, telemetry field names (`link.rssi1`, `gps.sats`, ...), the units of `gps.spd`
(the UI assumes m/s), whether `gps.alt` is MSL (KML uses it as absolute altitude), the `trk` fields
(`tilt`, `side`; `pan_deg` exists only in fake_pi), and what `set_home` does without `alt`
(the map's right-click sends lat/lon only).

## Run from source

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m pytest                                  # 67 tests
.\.venv\Scripts\python -m app.main                                # the app (saved target, default auto)
.\.venv\Scripts\python -m tools.fake_pi -v                        # a stand-in Pi on tcp://127.0.0.1:5761 ...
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
