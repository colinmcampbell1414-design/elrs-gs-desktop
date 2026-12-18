"""ELRS-GS Desktop: starts the backend and the local bridge, then opens the window.

    python -m app.main                         the app (connects to the saved target, default auto)
    python -m app.main --target tcp://127.0.0.1:5761     against tools/fake_pi.py
    python -m app.main --browser               no window: open the printed URL in a browser
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from app import settings
from app.backend import Backend
from app.bridge import DEFAULT_PORT, Bridge


def resource_dir() -> Path:
    if getattr(sys, "frozen", False):          # PyInstaller
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def _already_running(port: int) -> None:
    text = f"ELRS-GS is already running (port {port} is in use)."
    print(text, file=sys.stderr)
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "ELRS-GS", 0x40)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.main")
    ap.add_argument("--target", help="auto | Bluetooth address | COMn | tcp://host:port (this run only)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"local bridge port (default {DEFAULT_PORT})")
    ap.add_argument("--data-dir", help=r"settings, recordings and tiles (default %%APPDATA%%\ELRS-GS)")
    ap.add_argument("--browser", action="store_true", help="don't open a window; print the URL instead")
    ap.add_argument("--fake-ssh", metavar="DIR", help="desk testing: Update Pi / diag.txt use this local folder instead of SSH")
    ap.add_argument("--smoke", type=float, metavar="SECONDS", help="close the window after this long (start-up check)")
    args = ap.parse_args(argv)

    data_dir = Path(args.data_dir) if args.data_dir else settings.settings_dir()
    factory = None
    if args.fake_ssh:
        from app.pitools import FakePiTools
        factory = lambda d, emit: FakePiTools(d, emit, Path(args.fake_ssh))
    backend = Backend(data_dir, target=args.target, pitools_factory=factory)
    bridge = Bridge(backend, resource_dir() / "ui", port=args.port)
    try:
        bridge.start()
    except OSError:
        _already_running(args.port)
        return 1
    backend.start()
    try:
        if args.browser:
            print(f"ELRS-GS on {bridge.url}  (Ctrl+C to stop)", flush=True)
            try:
                while True:
                    time.sleep(0.5)
            except KeyboardInterrupt:
                pass
        else:
            import webview  # pywebview: Edge WebView2 on Windows

            window = webview.create_window("ELRS-GS", bridge.url, width=1400, height=900, min_size=(1000, 650))

            def smoke():
                time.sleep(args.smoke)
                print(f"smoke: {window.get_current_url()} title={window.title!r}", flush=True)
                window.destroy()

            webview.start(smoke if args.smoke else None)
    finally:
        backend.shutdown()
        bridge.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
