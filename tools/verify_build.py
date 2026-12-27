"""Final verification of the built LocalForge artifacts.

    python tools/verify_build.py                 # the normal build
    python tools/verify_build.py --brand BETA2   # a branded clone

The script checks the artifacts the build pipeline produced: the NSIS
installer payload, the portable bundle, the brand marker that travelled
into the bundle and the identity the packaged executables report.
"""
import argparse
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

parser = argparse.ArgumentParser(description="verify the LocalForge artifacts")
parser.add_argument("--brand", default="", help="the brand of a clone, for example BETA2")
parser.add_argument("--edition", default="full", choices=("retro", "full"))
parser.add_argument("--version", default="", help="the version that was built")
parser.add_argument("--skip-launch", action="store_true",
                    help="do not start the packaged executables")
args = parser.parse_args()

BRAND = args.brand.strip().upper()
IS_CLONE = bool(BRAND)

if not args.version:
    import localforge
    version = localforge.__version__
    if IS_CLONE:
        version = version.split("-")[0] + "-" + BRAND
else:
    version = args.version

APP_NAME = f"LocalForge {BRAND}" if IS_CLONE else "LocalForge"
CLI_NAME = f"localforge-{BRAND.lower()}.exe" if IS_CLONE else "localforge.exe"
APP_DIR = f"LocalForge{BRAND}" if IS_CLONE else "LocalForge"
PORTABLE_NAME = f"LocalForge-{BRAND}-Portable" if IS_CLONE else "LocalForge-Portable"
if IS_CLONE:
    SETUP_NAME = f"LocalForge-{BRAND}-Setup.exe"
elif args.edition == "retro":
    SETUP_NAME = f"LocalForge-{version}-Retro-Setup.exe"
else:
    SETUP_NAME = f"LocalForge-{version}-Setup.exe"

SETUP = ROOT / "dist" / "installer" / SETUP_NAME
PORTABLE = ROOT / "dist" / "portable" / f"{PORTABLE_NAME}.exe"
ZIP = ROOT / "dist" / "portable" / f"{PORTABLE_NAME}.zip"
APP = ROOT / "dist" / "app" / APP_DIR / "LocalForge.exe"
CLI = ROOT / "dist" / "cli" / "localforge.exe"

print("=" * 70)
print("ARTIFACTS")
print("=" * 70)
for p in (SETUP, PORTABLE, ZIP, APP, CLI):
    if p.exists():
        print(f"  OK   {p.name:<34} {p.stat().st_size / 1024 / 1024:6.1f} MB")
    else:
        print(f"  MISS {p.name}")

print()
print("=" * 70)
print("INSTALLER PAYLOAD (NSIS)")
print("=" * 70)
if SETUP.exists():
    data = SETUP.read_bytes()
    needles = [b"Nullsoft", b"NullsoftInst", b"LocalForge.exe", version.encode()]
    if IS_CLONE:
        needles += [BRAND.encode(), APP_NAME.encode()]
    for needle in needles:
        # The payload is compressed, but the version resource is not: the
        # product name and version live there as UTF-16.
        found = needle in data or needle.decode().encode("utf-16-le") in data
        print(f"  {'found  ' if found else 'missing '} {needle.decode()}")

print()
print("=" * 70)
print("BUNDLE MARKERS")
print("=" * 70)
marker = APP.parent / "_internal" / "localforge" / "brand.txt"
if marker.exists():
    value = marker.read_text(encoding="utf-8").strip()
    print(f"  brand.txt in the bundle: {value or '(empty)'}")
else:
    print("  brand.txt in the bundle: MISSING")
edition_marker = APP.parent / "_internal" / "localforge" / "edition.txt"
if edition_marker.exists():
    print(f"  edition.txt in the bundle: {edition_marker.read_text(encoding='utf-8').strip()}")

print()
print("=" * 70)
print("PORTABLE ZIP CONTENT")
print("=" * 70)
if ZIP.exists():
    with zipfile.ZipFile(ZIP) as zf:
        names = zf.namelist()
        print(f"  entries: {len(names)}")
        for want in ("LocalForge.exe",):
            hit = [n for n in names if n.endswith(want)]
            print(f"  {'found  ' if hit else 'missing '} {want}")
        print("  sample:", ", ".join(names[:3]))

print()
print("=" * 70)
print("IDENTITY (packaged executables)")
print("=" * 70)
if not args.skip_launch:
    for exe in (APP, CLI):
        if not exe.exists():
            continue
        t = time.time()
        code = "?"
        out = ""
        try:
            proc = subprocess.run([str(exe), "--version"], capture_output=True,
                                  timeout=120, text=True)
            code = proc.returncode
            out = (proc.stdout or proc.stderr).strip()
        except Exception as exc:  # noqa: BLE001 - report and continue
            out = f"<{exc}>"
        print(f"  {exe.name:<28} exit={code}  {time.time() - t:5.1f}s  {out}")

print()
print("=" * 70)
print("LAUNCH CHECKS (offscreen smoke)")
print("=" * 70)
if not args.skip_launch:
    for exe in (APP, PORTABLE):
        if not exe.exists():
            continue
        t = time.time()
        try:
            proc = subprocess.run([str(exe), "--smoke"], capture_output=True, timeout=180)
            code = proc.returncode
        except Exception as exc:  # noqa: BLE001 - report and continue
            code = exc
        print(f"  {exe.name:<28} exit={code}  {time.time() - t:5.1f}s")

print()
print("=" * 70)
print("ROUTER + CONTROL GATE (packaged source)")
print("=" * 70)
from localforge.core.router import classify, build_payload
from localforge.core.tools import ToolRuntime

for label, text in (
    ("short ", "What is Python?"),
    ("long  ", "Explain step by step how the llama.cpp server manages its KV cache when "
               "the context window grows, why memory scales with layers times sequence "
               "length times the KV head dimension, and how prompt caching reuses a "
               "matching prefix between two requests, then compare it with a classic "
               "transformer decoder."),
):
    d = classify(text, "auto", 140, 260)
    d = build_payload(d, "Qwen3-8B-Instruct-Q4_K_M.gguf", 1024, 320, "/think", "/no_think")
    print(f"  {label} -> {d.mode:<5} directive={d.directive or '-':<9} "
          f"max_tokens={d.max_tokens}  ({d.reason})")

asked = []
rt = ToolRuntime(workspace=Path(os.environ.get("TEMP", ".")), policy={
    "shell": "ask", "read_file": "auto", "write_file": "deny",
    "screen_mouse": "ask", "screen_keyboard": "ask",
}, approver=lambda t, a: asked.append(t) or True)
for control in ("off", "ask", "auto"):
    rt.set_control(control)
    asked.clear()
    row = "  ".join(
        f"{t}={'ALLOW' if rt._gate(t, {}) else 'BLOCK'}"
        for t in ("shell", "read_file", "write_file", "screen_mouse")
    )
    print(f"  control={control:<5} {row}  approvals={len(asked)}")

print()
print("done.")
