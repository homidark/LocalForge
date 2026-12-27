# -*- mode: python ; coding: utf-8 -*-
r"""Onefile bundle - the portable build (single exe, no install).

    python -m PyInstaller --noconfirm --clean \
        --distpath dist\portable --workpath build\pyi-portable \
        installer\LocalForge-onefile.spec
"""

import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
ASSETS = os.path.join(ROOT, "assets")
EDITION = (os.environ.get("LOCALFORGE_EDITION") or "retro").strip().lower()
MARKER = os.path.join(ROOT, "localforge", "edition.txt")
# The brand marker tells a branded clone (for example BETA2) apart from the
# release it was cloned from. It is empty for a normal build.
BRAND_MARKER = os.path.join(ROOT, "localforge", "brand.txt")
# The portable file name, so two builds never overwrite each other.
PORTABLE_NAME = (
    os.environ.get("LOCALFORGE_PORTABLE_NAME") or "LocalForge-Portable"
).strip()
ICON = os.path.join(
    ASSETS, "retro.ico" if EDITION == "retro" else "localforge.ico"
)
DATAS = [(ASSETS, "assets"), (MARKER, "localforge"), (BRAND_MARKER, "localforge")]
if EDITION != "retro":
    # The bundled desktop OAuth client for the optional account tab.
    DATAS.append((os.path.join(ROOT, "localforge", "data"), "localforge/data"))

a = Analysis(
    [os.path.join(ROOT, "run.py")],
    pathex=[ROOT],
    binaries=[],
    datas=DATAS,
    hiddenimports=(
        [] if EDITION == "retro" else ["localforge.core.cloud_engine"]
    ),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=(
        ["tkinter", "localforge.core.cloud_engine", "localforge.account"]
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
    name=PORTABLE_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON,
)
