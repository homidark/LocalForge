"""Generate NSIS header/welcome BMPs in the LocalForge palette."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

BG = "#0C1116"
ACCENT = "#3ED9C4"
DIM = "#7C8F9D"


def _app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication
    from installer_fonts import register_consolas

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    register_consolas()
    return app


def header(path: Path) -> None:
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPen

    w, h = 150, 57
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(BG))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)

    grad = QLinearGradient(0, 0, w, 0)
    grad.setColorAt(0.0, QColor(ACCENT))
    grad.setColorAt(1.0, QColor("#1B6E68"))
    p.setPen(Qt.NoPen)
    p.setBrush(grad)
    p.drawRect(0, h - 3, w, 3)

    p.setPen(QColor(ACCENT))
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(ACCENT), 1))
    p.drawText(QRectF(10, 8, w - 20, 20), Qt.AlignLeft | Qt.AlignVCenter,
               "LOCALFORGE")
    p.setPen(QColor(DIM))
    f = QFont("Consolas", 5)
    p.setFont(f)
    p.drawText(QRectF(10, 26, w - 20, 20), Qt.AlignLeft | Qt.AlignVCenter,
               "LOCAL INFERENCE WORKBENCH")
    p.end()
    img.save(str(path), "BMP")


def welcome(path: Path) -> None:
    import math

    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import (
        QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
    )

    w, h = 164, 314
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor("#07090C"))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)

    grad = QLinearGradient(0, 0, 0, h)
    grad.setColorAt(0.0, QColor("#0E151C"))
    grad.setColorAt(1.0, QColor("#07090C"))
    p.fillRect(0, 0, w, h, grad)

    cx, cy, r = w / 2, 108, 46
    path_hex = QPainterPath()
    for i in range(6):
        a = math.radians(60 * i - 30)
        pt = QPointF(cx + r * math.cos(a), cy + r * math.sin(a))
        if i == 0:
            path_hex.moveTo(pt)
        else:
            path_hex.lineTo(pt)
    path_hex.closeSubpath()

    hex_grad = QLinearGradient(cx - r, cy - r, cx + r, cy + r)
    hex_grad.setColorAt(0.0, QColor("#7FF3E3"))
    hex_grad.setColorAt(1.0, QColor("#1B6E68"))
    p.setBrush(hex_grad)
    p.setPen(QPen(QColor("#0B0F14"), 2))
    p.drawPath(path_hex)

    p.setPen(QColor("#08110F"))
    f = QFont("Consolas", 22)
    f.setBold(True)
    p.setFont(f)
    p.drawText(QRectF(cx - 40, cy - 22, 80, 44), Qt.AlignCenter, "LF")

    p.setPen(QColor(ACCENT))
    f2 = QFont("Consolas", 9)
    f2.setBold(True)
    p.setFont(f2)
    p.drawText(QRectF(0, 178, w, 20), Qt.AlignCenter, "LOCALFORGE")

    p.setPen(QColor(DIM))
    f3 = QFont("Consolas", 5)
    p.setFont(f3)
    p.drawText(QRectF(8, 198, w - 16, 30), Qt.AlignHCenter | Qt.TextWordWrap,
               "HUGGING FACE MODELS\nRUN LOCALLY")

    p.setPen(QPen(QColor("#22303C"), 1))
    p.drawLine(24, 244, w - 24, 244)

    p.setPen(QColor("#4C5D69"))
    p.setFont(QFont("Consolas", 5))
    p.drawText(QRectF(8, 252, w - 16, 40), Qt.AlignHCenter | Qt.TextWordWrap,
               "llama.cpp  |  GGUF\nhardware-aware fit scoring")
    p.end()
    img.save(str(path), "BMP")


def main() -> int:
    _app()
    ASSETS.mkdir(parents=True, exist_ok=True)
    header(ASSETS / "header.bmp")
    welcome(ASSETS / "welcome.bmp")
    print(f"wrote {ASSETS / 'header.bmp'} and {ASSETS / 'welcome.bmp'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
