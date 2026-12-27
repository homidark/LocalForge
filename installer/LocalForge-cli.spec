# -*- mode: python ; coding: utf-8 -*-
"""Console CLI executable installed as the `localforge` terminal command."""

import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
ASSETS = os.path.join(ROOT, "assets")
EDITION = (os.environ.get("LOCALFORGE_EDITION") or "retro").strip().lower()
MARKER = os.path.join(ROOT, "localforge", "edition.txt")
# The brand marker tells a branded clone (for example BETA2) apart from the
# release it was cloned from. It is empty for a normal build.
BRAND_MARKER = os.path.join(ROOT, "localforge", "brand.txt")
ICON = os.path.join(
    ASSETS, "retro.ico" if EDITION == "retro" else "localforge.ico"
)

a = Analysis(
    [os.path.join(ROOT, "cli_entry.py")],
    pathex=[ROOT],
    binaries=[],
    datas=[(MARKER, "localforge"), (BRAND_MARKER, "localforge")],
    hiddenimports=[
        "localforge.core.cmd_engine",
        "localforge.core.ollama_engine",
    ] + ([] if EDITION == "retro" else ["localforge.core.cloud_engine"]),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=(
        ["tkinter", "localforge.core.cloud_engine"]
        if EDITION == "retro" else ["tkinter"]
    ),
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="localforge",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    icon=ICON,
)
