"""The camera pan rules of the UI (ui/cam.js), run in node against a fake clock and Pi."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_cam_rules():
    r = subprocess.run([shutil.which("node"), str(Path(__file__).with_name("cam_ui.test.js"))],
                       capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
