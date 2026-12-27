"""Generate assets/localforge.ico from a painted 256px master."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
)

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"


def render(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)

    s = size / 256.0

    # rounded plate
    plate = QRectF(4 * s, 4 * s, 248 * s, 248 * s)
    grad = QLinearGradient(plate.topLeft(), plate.bottomRight())
    grad.setColorAt(0.0, QColor("#111A22"))
    grad.setColorAt(1.0, QColor("#07090C"))
    p.setBrush(grad)
    p.setPen(QPen(QColor("#2A4150"), 2 * s))
    p.drawRoundedRect(plate, 34 * s, 34 * s)

    # forge hexagon
    cx, cy, r = 128 * s, 126 * s, 74 * s
    path = QPainterPath()
    for i in range(6):
        import math
        a = math.radians(60 * i - 30)
        pt = QPointF(cx + r * math.cos(a), cy + r * math.sin(a))
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()

    hex_grad = QLinearGradient(cx - r, cy - r, cx + r, cy + r)
    hex_grad.setColorAt(0.0, QColor("#7FF3E3"))
    hex_grad.setColorAt(0.45, QColor("#3ED9C4"))
    hex_grad.setColorAt(1.0, QColor("#1B6E68"))
    p.setBrush(hex_grad)
    p.setPen(QPen(QColor("#0B0F14"), 3 * s))
    p.drawPath(path)

    # inner core
    inner = QPainterPath()
    ir = r * 0.56
    for i in range(6):
        import math
        a = math.radians(60 * i - 30)
        pt = QPointF(cx + ir * math.cos(a), cy + ir * math.sin(a))
        if i == 0:
            inner.moveTo(pt)
        else:
            inner.lineTo(pt)
    inner.closeSubpath()
    p.setBrush(QColor("#08110F"))
    p.setPen(QPen(QColor("#0B0F14"), 2 * s))
    p.drawPath(inner)

    # LF glyph
    p.setPen(QColor("#3ED9C4"))
    f = QFont("Consolas", int(52 * s))
    f.setBold(True)
    p.setFont(f)
    p.drawText(QRectF(cx - 60 * s, cy - 44 * s, 120 * s, 88 * s),
               Qt.AlignCenter, "LF")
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


def main() -> int:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication
    from installer_fonts import register_consolas

    _app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    register_consolas()

    ASSETS.mkdir(parents=True, exist_ok=True)
    master = render(256)
    master.save(str(ASSETS / "localforge.png"), "PNG")
    images = [render(s) for s in (16, 24, 32, 48, 64, 128, 256)]
    write_ico(ASSETS / "localforge.ico", images)
    print(f"wrote {ASSETS / 'localforge.ico'} ({len(images)} sizes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
