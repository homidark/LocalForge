"""Generate the retro (CRT) edition artwork.

Produces the amber-phosphor logo, the .ico used by the retro build and the
NSIS header / welcome bitmaps used by the retro installer.

    python tools/make_retro_art.py
"""

from __future__ import annotations

import math
import os
import struct
import sys
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
)

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

BG = "#0B0A05"
PANEL = "#12100A"
AMBER = "#FFB000"
AMBER_DIM = "#8A6A1E"
GREEN = "#33FF66"
GREEN_DIM = "#1E7A3C"
BORDER = "#4A3D1C"


def _scanlines(p: QPainter, w: int, h: int, step: int = 3, alpha: int = 46) -> None:
    p.save()
    p.setPen(QColor(0, 0, 0, alpha))
    for y in range(0, h, step):
        p.drawLine(0, y, w, y)
    p.restore()


def render_logo(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)

    s = size / 256.0

    plate = QRectF(4 * s, 4 * s, 248 * s, 248 * s)
    grad = QLinearGradient(plate.topLeft(), plate.bottomRight())
    grad.setColorAt(0.0, QColor(PANEL))
    grad.setColorAt(1.0, QColor(BG))
    p.setBrush(grad)
    p.setPen(QPen(QColor(BORDER), 2 * s))
    p.drawRoundedRect(plate, 12 * s, 12 * s)

    # CRT tube outline
    cx, cy, r = 128 * s, 122 * s, 72 * s
    path = QPainterPath()
    for i in range(6):
        a = math.radians(60 * i - 30)
        pt = QPointF(cx + r * math.cos(a), cy + r * math.sin(a))
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()

    hex_grad = QLinearGradient(cx - r, cy - r, cx + r, cy + r)
    hex_grad.setColorAt(0.0, QColor(AMBER))
    hex_grad.setColorAt(0.5, QColor("#B87A00"))
    hex_grad.setColorAt(1.0, QColor(GREEN_DIM))
    p.setBrush(hex_grad)
    p.setPen(QPen(QColor(BG), 3 * s))
    p.drawPath(path)

    inner = QPainterPath()
    ir = r * 0.56
    for i in range(6):
        a = math.radians(60 * i - 30)
        pt = QPointF(cx + ir * math.cos(a), cy + ir * math.sin(a))
        if i == 0:
            inner.moveTo(pt)
        else:
            inner.lineTo(pt)
    inner.closeSubpath()
    p.setBrush(QColor(BG))
    p.setPen(QPen(QColor(GREEN), 2 * s))
    p.drawPath(inner)

    p.setPen(QColor(AMBER))
    f = QFont("Consolas", int(52 * s))
    f.setBold(True)
    p.setFont(f)
    p.drawText(QRectF(cx - 60 * s, cy - 44 * s, 120 * s, 88 * s),
               Qt.AlignCenter, "LF")

    p.setPen(QColor(GREEN))
    f2 = QFont("Consolas", max(6, int(16 * s)))
    f2.setBold(True)
    p.setFont(f2)
    p.drawText(QRectF(0, 214 * s, size, 26 * s), Qt.AlignCenter, "RETRO")

    _scanlines(p, size, size)
    p.end()
    return img


def write_ico(path: Path, images: list[QImage]) -> None:
    blobs = []
    for img in images:
        from PySide6.QtCore import QBuffer, QByteArray
        arr = QByteArray()
        buf = QBuffer(arr)
        buf.open(QBuffer.WriteOnly)
        img.save(buf, "PNG")
        buf.close()
        blobs.append((img.width(), bytes(arr)))

    header = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    entries = b""
    payload = b""
    for size, data in blobs:
        dim = 0 if size >= 256 else size
        entries += struct.pack(
            "<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset + len(payload)
        )
        payload += data
    path.write_bytes(header + entries + payload)


def render_header(path: Path) -> None:
    w, h = 150, 57
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(BG))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)

    p.setPen(Qt.NoPen)
    p.setBrush(QColor(AMBER))
    p.drawRect(0, h - 3, w, 3)

    p.setPen(QColor(AMBER))
    f = QFont("Consolas", 6)
    f.setBold(True)
    p.setFont(f)
    p.drawText(QRectF(10, 6, w - 20, 20), Qt.AlignLeft | Qt.AlignVCenter,
               "LOCALFORGE")
    p.setPen(QColor(GREEN))
    f2 = QFont("Consolas", 6)
    f2.setBold(True)
    p.setFont(f2)
    p.drawText(QRectF(10, 20, w - 20, 18), Qt.AlignLeft | Qt.AlignVCenter,
               "[RETRO]")
    p.setPen(QColor(AMBER_DIM))
    f3 = QFont("Consolas", 5)
    p.setFont(f3)
    p.drawText(QRectF(10, 34, w - 20, 18), Qt.AlignLeft | Qt.AlignVCenter,
               "LOCAL INFERENCE WORKBENCH")
    _scanlines(p, w, h, step=2, alpha=40)
    p.end()
    img.save(str(path), "BMP")


def render_welcome(path: Path) -> None:
    w, h = 164, 314
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(BG))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)

    grad = QLinearGradient(0, 0, 0, h)
    grad.setColorAt(0.0, QColor(PANEL))
    grad.setColorAt(1.0, QColor(BG))
    p.fillRect(0, 0, w, h, grad)

    # a little CRT screen with a blinking-caret style prompt
    screen = QRectF(16, 40, w - 32, 120)
    p.setBrush(QColor("#050502"))
    p.setPen(QPen(QColor(GREEN_DIM), 1))
    p.drawRect(screen)
    p.setPen(QColor(GREEN))
    f = QFont("Consolas", 7)
    p.setFont(f)
    p.drawText(QRectF(screen.left() + 8, screen.top() + 10, screen.width() - 16, 20),
               Qt.AlignLeft | Qt.AlignVCenter, "C:\\> localforge --run")
    p.setPen(QColor(AMBER))
    f2 = QFont("Consolas", 7)
    p.setFont(f2)
    p.drawText(QRectF(screen.left() + 8, screen.top() + 32, screen.width() - 16, 20),
               Qt.AlignLeft | Qt.AlignVCenter, "C:\\> model ready.")
    p.setPen(QColor(GREEN))
    p.drawRect(int(screen.left() + 8), int(screen.top() + 56), 7, 12)
    p.setPen(QColor(AMBER_DIM))
    f3 = QFont("Consolas", 5)
    p.setFont(f3)
    p.drawText(QRectF(screen.left(), screen.top() + 74, screen.width(), 40),
               Qt.AlignHCenter | Qt.TextWordWrap,
               "HUGGING FACE GGUF\nRUN LOCALLY")

    p.setPen(QColor(AMBER))
    f4 = QFont("Consolas", 9)
    f4.setBold(True)
    p.setFont(f4)
    p.drawText(QRectF(0, 178, w, 20), Qt.AlignCenter, "LOCALFORGE")
    p.setPen(QColor(GREEN))
    f5 = QFont("Consolas", 7)
    f5.setBold(True)
    p.setFont(f5)
    p.drawText(QRectF(0, 194, w, 18), Qt.AlignCenter, "[ RETRO ]")

    p.setPen(QPen(QColor(BORDER), 1))
    p.drawLine(24, 224, w - 24, 224)
    p.setPen(QColor(AMBER_DIM))
    f6 = QFont("Consolas", 5)
    p.setFont(f6)
    p.drawText(QRectF(8, 234, w - 16, 40), Qt.AlignHCenter | Qt.TextWordWrap,
               "llama.cpp  |  GGUF\nlocal models only")
    _scanlines(p, w, h)
    p.end()
    img.save(str(path), "BMP")


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication
    from installer_fonts import register_consolas

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    register_consolas()

    ASSETS.mkdir(parents=True, exist_ok=True)
    master = render_logo(256)
    master.save(str(ASSETS / "retro-logo.png"), "PNG")
    write_ico(ASSETS / "retro.ico", [render_logo(s) for s in (16, 24, 32, 48, 64, 128, 256)])
    render_header(ASSETS / "retro-header.bmp")
    render_welcome(ASSETS / "retro-welcome.bmp")
    print(f"wrote retro artwork in {ASSETS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
