# Changes for the ELRS-GS Pi (for the chat that has the Pi code)

The Windows app (ELRS-GS Desktop) talks to the Pi over Bluetooth. It sends `{"cmd":"hello","app":"desktop","v":1}`,
then uses the Pi's JSON lines. Please make these changes in the Pi code (tracker.py / web.py), test them with
the Pi's own tests (FakeMarlin), and report back anything that differs from what's written here.

## 1. New tracker op: `sim_gps` (spoof the plane's GPS for bench tests)

The app's "test plane" sends a fake plane position so the Pi's own AUTO tracking can be tested without flying.

- `{"cmd":"trk","op":"sim_gps","lat":<deg>,"lon":<deg>,"alt":<m MSL>}`, sent about 4 times a second.
  `alt` is in the same frame as HOME's `alt`. The app sends HOME alt + the test plane's height.
- While it is fresh, the tracker uses it **instead of the plane's GPS, for tracking only**. It must not change
  telemetry, recordings or what mwp receives.
- **It expires 2 s after the last update.** Then the real plane GPS is used again automatically, so a crashed
  or closed app can never keep steering the tracker during a real flight.
- `{"cmd":"trk","op":"sim_gps","off":true}` drops it immediately.
- Check lat/lon (-90..90, -180..180) and that the values are finite numbers. Reply with a `trk` event at level
  "error" if they're bad.
- While a spoof is active, put `"sim": true` in the status `trk` object (otherwise `false`).
- Send one `trk` event when the spoof starts ("GPS spoof on ...", level "warn") and one when it stops
  (expired or off), not one per update.
- **Don't** echo each `sim_gps` as a "command: app op=sim_gps ..." event: 4 a second would flood the log.
- NORTH and HOME are still required for AUTO, exactly as with real GPS.

## 2. Check the mission upload format (`mis_up`)

The app sends INAV missions as:

```json
{"cmd":"mis_up","wps":[{"no":1,"action":"WAYPOINT","lat":47.398,"lon":8.547,"alt":50,"p1":0,"p2":0,"p3":0,"flag":0}, ...]}
```

- `action` is the INAV name: WAYPOINT, POSHOLD_UNLIM, POSHOLD_TIME, RTH, SET_POI, JUMP, SET_HEAD or LAND.
- `alt` is in metres relative to home, as in INAV Configurator `.mission` files.
- `flag` is 165 on the last waypoint.

If the Pi (gcs.html / web.py) expects a different shape, units or field names, either make the Pi also accept
this shape, or **tell me the exact format** so I can change the app to match.

## 3. Please confirm these (report back, change nothing unless something is broken)

- **MANUAL:** `{"cmd":"trk","op":"manual","pan":P,"tilt":T}` takes `pan` as a compass bearing once NORTH is set,
  and `trk.front_az` in the status is where the box is pointing now. The app relies on both (seen on the real Pi).
- **jog:** `{"op":"jog","pan":dP,"tilt":dT}` takes relative degrees.
- **set_home:** the map's right-click sends `{"op":"set_home","lat":..,"lon":..}` with **no `alt`**. Is that OK,
  and what alt does the Pi assume (it showed `alt: 0.0`)? If the elevation angle comes out wrong because of it,
  say what the app should send.
- **Box position:** does the tracker know its pan/tilt position (steps)? If so, adding `"pan_deg"` and
  `"tilt_deg"` to `trk` would let the app's motor test check for lost steps. Optional.
- **Unknown ops:** what does the Pi send for an unknown `trk` op? The app treats a `trk` event mentioning the op
  with "unknown" in the text, or level "error", as "not supported".

## What to send back

- Whether `sim_gps` is in and passes the tests, plus the exact event texts used.
- The real `mis_up` format, if it differs from the shape above.
- Answers to the section 3 questions.
