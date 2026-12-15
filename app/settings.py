"""Settings in %APPDATA%\\ELRS-GS\\settings.json."""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS = {
    "target": "auto",       # auto | Bluetooth address | COMn | tcp://host:port
    "units": "metric",
    "map_source": "esri",
    "recording": True,
}


def settings_dir() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home()) / "ELRS-GS"


def load(path: Path | None = None) -> dict:
    path = path or settings_dir() / "settings.json"
    s = dict(DEFAULTS)
    try:
        s.update(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return s


def save(s: dict, path: Path | None = None) -> None:
    path = path or settings_dir() / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2), encoding="utf-8")
    tmp.replace(path)
