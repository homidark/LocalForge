"""Generate Android mipmap + iOS AppIcon PNGs from assets/localforge.png using PySide6."""
import os
import sys
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter, QColor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "assets", "localforge.png")
ANDROID_RES = os.path.join(ROOT, "mobile", "android", "res")
IOS_RES = os.path.join(ROOT, "mobile", "ios", "res")

# Android launcher icon sizes (legacy mipmaps; PNG in drawable scales fine everywhere).
ANDROID = {
    "mipmap-mdpi": 48,
    "mipmap-hdpi": 72,
    "mipmap-xhdpi": 96,
    "mipmap-xxhdpi": 144,
    "mipmap-xxxhdpi": 192,
}

# iOS icon files referenced from Info.plist.
IOS = {
    "Icon-40.png": 40,
    "Icon-60.png": 60,
    "Icon-76.png": 76,
    "Icon-80.png": 80,
    "Icon-87.png": 87,
    "Icon-120.png": 120,
    "Icon-152.png": 152,
    "Icon-167.png": 167,
    "Icon-180.png": 180,
    "Icon-1024.png": 1024,
}


def load_square() -> QImage:
    img = QImage(SRC)
    if img.isNull():
        raise SystemExit("cannot read " + SRC)
    return img.convertToFormat(QImage.Format_ARGB32)


def scaled(src: QImage, size: int, opaque: bool = False) -> QImage:
    out = QImage(size, size, QImage.Format_RGB32 if opaque else QImage.Format_ARGB32)
    out.fill(QColor(7, 9, 12) if opaque else QColor(0, 0, 0, 0))
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.drawImage(0, 0, src.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    p.end()
    return out


def main() -> None:
    src = load_square()
    for folder, size in ANDROID.items():
        d = os.path.join(ANDROID_RES, folder)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "ic_launcher.png")
        if not scaled(src, size).save(p, "PNG"):
            raise SystemExit("failed to write " + p)
        print("wrote", os.path.relpath(p, ROOT))
    os.makedirs(IOS_RES, exist_ok=True)
    for name, size in IOS.items():
        p = os.path.join(IOS_RES, name)
        # App Store icons must be opaque; sideloaded icons are happier opaque too.
        if not scaled(src, size, opaque=True).save(p, "PNG"):
            raise SystemExit("failed to write " + p)
        print("wrote", os.path.relpath(p, ROOT))


if __name__ == "__main__":
    sys.exit(main())
