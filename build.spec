# PyInstaller spec: one-folder build -> dist\ELRS-GS\ELRS-GS.exe
#   .venv\Scripts\pyinstaller build.spec --noconfirm
# -*- mode: python -*-
from PyInstaller.utils.hooks import collect_submodules

a = Analysis(
    ["app/main.py"],
    pathex=["."],
    datas=[("ui", "ui")],
    hiddenimports=collect_submodules("webview.platforms") + ["serial.tools.list_ports"],
    excludes=["tkinter", "pytest", "tools", "tests"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="ELRS-GS",
    icon="ui/icon.ico",
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="ELRS-GS", upx=False)
