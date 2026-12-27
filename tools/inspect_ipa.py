"""Inspect the LocalForge unsigned IPA: zip layout, Info.plist, icons, bundled www."""
import hashlib
import os
import plistlib
import struct
import sys
import zipfile

ipa = sys.argv[1]
print("IPA:", ipa, "size:", os.path.getsize(ipa), "sha256:", hashlib.sha256(open(ipa, "rb").read()).hexdigest())
ok = True
with zipfile.ZipFile(ipa) as z:
    names = z.namelist()
    bad = [n for n in names if "\\" in n]
    if bad:
        print("ERROR: backslash entries:", bad[:3]); ok = False
    for n in names:
        i = z.getinfo(n)
        print(f"  {n}  raw={i.file_size} comp={i.compress_size}")
    required = [
        "Payload/LocalForge.app/LocalForge",
        "Payload/LocalForge.app/Info.plist",
        "Payload/LocalForge.app/PkgInfo",
        "Payload/LocalForge.app/www/index.html",
        "Payload/LocalForge.app/www/app.js",
        "Payload/LocalForge.app/www/style.css",
        "Payload/LocalForge.app/www/logo.png",
        "Payload/LocalForge.app/Icon-60.png",
        "Payload/LocalForge.app/Icon-1024.png",
    ]
    for r in required:
        if r not in names:
            print("ERROR: missing entry", r); ok = False
    plist = plistlib.loads(z.read("Payload/LocalForge.app/Info.plist"))
    checks = {
        "CFBundleIdentifier": "forge.local.mobile",
        "CFBundleShortVersionString": "0.1.0-alpha",
        "CFBundleVersion": "1",
        "CFBundleExecutable": "LocalForge",
        "MinimumOSVersion": "15.0",
        "CFBundleDisplayName": "LocalForge",
    }
    for k, v in checks.items():
        if plist.get(k) != v:
            print(f"ERROR: Info.plist {k}={plist.get(k)!r} expected {v!r}"); ok = False
    ats = plist.get("NSAppTransportSecurity", {})
    if not ats.get("NSAllowsArbitraryLoads"):
        print("ERROR: ATS arbitrary loads not enabled"); ok = False
    print("Info.plist OK:", {k: plist.get(k) for k in checks})
    print("  icons:", plist.get("CFBundleIcons", {}).get("CFBundlePrimaryIcon", {}).get("CFBundleIconFiles"))
    print("  NSLocalNetworkUsageDescription:", bool(plist.get("NSLocalNetworkUsageDescription")))

    # bundled www matches source?
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for f in ("index.html", "app.js", "style.css"):
        src = os.path.join(root, "mobile", "www", f)
        same = hashlib.sha256(open(src, "rb").read()).digest() == hashlib.sha256(z.read("Payload/LocalForge.app/www/" + f)).digest()
        print(f"  www/{f} matches source: {same}")
        if not same: ok = False

    # icons are square PNGs with the right pixel size
    for f, px in (("Icon-60.png", 60), ("Icon-120.png", 120), ("Icon-180.png", 180), ("Icon-1024.png", 1024)):
        d = z.read("Payload/LocalForge.app/" + f)
        if d[:8] != b"\x89PNG\r\n\x1a\n":
            print("ERROR: not PNG", f); ok = False; continue
        w, h, depth, ctype = struct.unpack(">IIBB", d[16:26])
        if (w, h) != (px, px):
            print("ERROR: icon size", f, w, h); ok = False
        if ctype != 2:
            print(f"  note: {f} PNG color type {ctype} (2 = RGB, no alpha)")

    # Mach-O header
    macho = z.read("Payload/LocalForge.app/LocalForge")
    magic, cputype, cpusub, filetype = struct.unpack("<IIII", macho[:16])
    print(f"  Mach-O magic=0x{magic:08x} cputype=0x{cputype:x} subtype={cpusub} filetype={filetype} (2=MH_EXECUTE) size={len(macho)}")
    if magic != 0xFEEDFACF or cputype != 0x0100000C or filetype != 2:
        print("ERROR: not an arm64 Mach-O executable"); ok = False
    if b"__codesign" in macho[:4096] or b"LC_CODE_SIGNATURE" in macho:
        pass
print("RESULT:", "OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
