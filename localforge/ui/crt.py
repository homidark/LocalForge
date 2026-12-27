"""CRT post-processing: scanlines, vignette and a phosphor edge.

The overlay is a transparent child widget that paints over the finished
window. It never takes mouse or keyboard input, so the workbench underneath
behaves exactly as before.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QRadialGradient
from PySide6.QtWidgets import QWidget


class CrtOverlay(QWidget):
    """Paints scanlines and a soft vignette over the parent window."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._line = 3

    # The overlay follows the window: it is installed as an event filter.
    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(obj.rect())
            self.raise_()
        return False

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        # Scanlines: a dark line every few pixels, like a shadow mask.
        painter.setPen(QColor(0, 0, 0, 30))
        for y in range(0, self.height(), self._line):
            painter.drawLine(0, y, self.width(), y)

        # Vignette: the corners of a real tube are always darker.
        radius = max(self.width(), self.height()) * 0.75
        gradient = QRadialGradient(self.rect().center(), radius)
        gradient.setColorAt(0.0, QColor(0, 0, 0, 0))
        gradient.setColorAt(0.65, QColor(0, 0, 0, 18))
        gradient.setColorAt(1.0, QColor(0, 0, 0, 120))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(gradient))
        painter.drawRect(self.rect())
        painter.end()


def install_overlay(window: QWidget) -> CrtOverlay | None:
    """Attach the CRT overlay to a top-level window."""
    try:
        overlay = CrtOverlay(window)
        overlay.setGeometry(window.rect())
        window.installEventFilter(overlay)
        overlay.raise_()
        return overlay
    except Exception:
        return None
