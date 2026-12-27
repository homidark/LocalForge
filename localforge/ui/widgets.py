"""Reusable custom widgets: meters, sparklines, badges, log view, tiles."""

from __future__ import annotations

import html
import math
import time
from collections import deque
from typing import Iterable

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen,
)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLayout, QPlainTextEdit, QSizePolicy, QTextEdit,
    QVBoxLayout, QWidget,
)

from . import theme


class FlowLayout(QLayout):
    """Left-to-right layout that wraps onto new rows when space runs out.

    Widgets flagged with the ``flowStretch`` property absorb any spare width on
    their row, so a single wide window still looks like one deliberate row.
    """

    def __init__(self, parent=None, h_spacing: int = 5, v_spacing: int = 5):
        super().__init__(parent)
        self._items: list = []
        self._h = h_spacing
        self._v = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    # -- QLayout plumbing
    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientations()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(),
                      margins.top() + margins.bottom())
        return size

    # -- actual placement
    def _layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x, y = area.x(), area.y()
        row: list = []
        used = 0
        row_h = 0

        def flush(current_y: int) -> int:
            if not row:
                return current_y
            spare = area.width() - used + self._h
            stretch = None
            if spare > 0:
                for it in row:
                    w = it.widget()
                    if w is not None and bool(w.property("flowStretch")):
                        stretch = it
                        break
            cursor = area.x()
            for it in row:
                hint = it.sizeHint()
                width = hint.width() + (spare if it is stretch else 0)
                if not test_only:
                    it.setGeometry(QRect(QPoint(cursor, current_y),
                                         QSize(width, hint.height())))
                cursor += width + self._h
            row.clear()
            return current_y + row_h + self._v

        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            if row and x + hint.width() > area.right() + 1:
                y = flush(y)
                x = area.x()
                used = 0
                row_h = 0
            row.append(item)
            used += hint.width() + self._h
            row_h = max(row_h, hint.height())
            x += hint.width() + self._h

        y = flush(y)
        return y - rect.y() + margins.bottom()


def human_bytes(num: float) -> str:
    if num <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    idx = min(int(math.log(num, 1024)), len(units) - 1)
    value = num / (1024 ** idx)
    return f"{value:.1f} {units[idx]}" if value < 100 else f"{value:.0f} {units[idx]}"


def human_int(num: int | float) -> str:
    n = float(num)
    for suffix, scale in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if n >= scale:
            return f"{n / scale:.1f}{suffix}".replace(".0", "")
    return str(int(n))


def fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"


# --------------------------------------------------------------------- badge
class Badge(QLabel):
    def __init__(self, text: str = "", color: str = theme.ACCENT, parent=None) -> None:
        super().__init__(text, parent)
        self._color = color
        self.setAlignment(Qt.AlignCenter)
        self.set_size_hint_text()
        self.apply(color)

    def set_size_hint_text(self) -> None:
        self.setFont(theme.mono(7, bold=True))

    def apply(self, color: str) -> None:
        self._color = color
        self.setStyleSheet(
            f"background: rgba({_rgb(color)}, 0.10);"
            f"color: {color};"
            f"border: 1px solid rgba({_rgb(color)}, 0.45);"
            "border-radius: 2px; padding: 1px 6px; letter-spacing: 0.6px;"
        )

    def set_state(self, text: str, color: str) -> None:
        self.setText(text)
        self.apply(color)


def _rgb(hex_color: str) -> str:
    c = QColor(hex_color)
    return f"{c.red()}, {c.green()}, {c.blue()}"


# ---------------------------------------------------------------------- tile
class StatTile(QFrame):
    def __init__(self, label: str, value: str = "--", sub: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(1)

        self.label = QLabel(label.upper())
        self.label.setFont(theme.mono(7, bold=True))
        self.label.setStyleSheet(f"color:{theme.TEXT_MUTE}; letter-spacing:1px;")

        self.value = QLabel(value)
        self.value.setFont(theme.mono(15, bold=True))
        self.value.setStyleSheet(f"color:{theme.TEXT};")

        self.sub = QLabel(sub)
        self.sub.setFont(theme.mono(7))
        self.sub.setStyleSheet(f"color:{theme.TEXT_DIM};")

        layout.addWidget(self.label)
        layout.addWidget(self.value)
        layout.addWidget(self.sub)
        self.setMinimumHeight(64)

    def set(self, value: str, sub: str | None = None, color: str | None = None) -> None:
        self.value.setText(value)
        if sub is not None:
            self.sub.setText(sub)
        if color:
            self.value.setStyleSheet(f"color:{color};")


# --------------------------------------------------------------------- meter
class BarMeter(QWidget):
    """Thin horizontal meter with a segmented look."""

    def __init__(self, label: str = "", color: str = theme.ACCENT, parent=None) -> None:
        super().__init__(parent)
        self._label = label
        self._color = color
        self._value = 0.0
        self._text = ""
        self.setMinimumHeight(26)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_value(self, value: float, text: str = "") -> None:
        self._value = max(0.0, min(100.0, value))
        self._text = text
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        label_w = 46
        p.setFont(theme.mono(7, bold=True))
        p.setPen(QColor(theme.TEXT_MUTE))
        p.drawText(QRectF(0, 0, label_w, h), Qt.AlignVCenter | Qt.AlignLeft, self._label)

        bar = QRectF(label_w + 4, h / 2 - 2.5, w - label_w - 78, 5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.BG3))
        p.drawRoundedRect(bar, 2, 2)

        fill_w = bar.width() * (self._value / 100.0)
        if fill_w > 0:
            grad = QLinearGradient(bar.topLeft(), bar.topRight())
            base = QColor(self._color)
            grad.setColorAt(0.0, base.darker(130))
            grad.setColorAt(1.0, base)
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(QRectF(bar.x(), bar.y(), fill_w, bar.height()), 2, 2)

        p.setPen(QColor(theme.TEXT_DIM))
        p.setFont(theme.mono(8, bold=True))
        p.drawText(QRectF(w - 74, 0, 74, h), Qt.AlignVCenter | Qt.AlignRight,
                   self._text or f"{self._value:.0f}%")
        p.end()


# ------------------------------------------------------------------ budget
class BudgetBar(QWidget):
    """Stacked capacity bar: fast VRAM | system RAM | headroom."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.fast = 0.0
        self.hybrid = 0.0
        self.total = 1.0
        self.model = 0.0
        self.setMinimumHeight(46)

    def set_profile(self, fast: float, total: float) -> None:
        self.fast = max(0.0, fast)
        self.total = max(0.1, total)
        self.hybrid = max(0.0, self.total - self.fast)
        self.update()

    def set_model(self, size_gb: float) -> None:
        self.model = max(0.0, size_gb)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        bar = QRectF(0, 14, w, 12)

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.BG2))
        p.drawRoundedRect(bar, 2, 2)

        fast_w = bar.width() * (self.fast / self.total)
        hybrid_w = bar.width() * (self.hybrid / self.total)

        if fast_w > 0:
            p.setBrush(QColor(theme.ACCENT_DIM))
            p.drawRoundedRect(QRectF(bar.x(), bar.y(), fast_w, bar.height()), 2, 2)
        if hybrid_w > 0:
            p.setBrush(QColor("#2A3F4E"))
            p.drawRoundedRect(QRectF(bar.x() + fast_w, bar.y(), hybrid_w, bar.height()), 2, 2)

        # model overlay marker
        if self.model > 0:
            mx = bar.x() + bar.width() * min(1.0, self.model / self.total)
            p.setPen(QPen(QColor(theme.WARN), 2))
            p.drawLine(QPointF(mx, bar.y() - 4), QPointF(mx, bar.y() + bar.height() + 4))

        p.setFont(theme.mono(7, bold=True))
        p.setPen(QColor(theme.TEXT_MUTE))
        p.drawText(QRectF(0, 28, w / 2, 14), Qt.AlignLeft,
                   f"VRAM {self.fast:.1f} GB")
        p.drawText(QRectF(w / 2, 28, w / 2, 14), Qt.AlignRight,
                   f"BUDGET {self.total:.1f} GB")
        p.end()


# --------------------------------------------------------------- sparkline
class Sparkline(QWidget):
    def __init__(self, color: str = theme.ACCENT, capacity: int = 120, parent=None) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self._data: deque[float] = deque(maxlen=capacity)
        self._max = 100.0
        self.setMinimumHeight(40)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def push(self, value: float) -> None:
        self._data.append(max(0.0, min(self._max, value)))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(theme.BG1))

        # grid
        p.setPen(QPen(QColor(theme.BORDER), 1, Qt.DotLine))
        for i in range(1, 4):
            y = h * i / 4
            p.drawLine(QPointF(0, y), QPointF(w, y))

        if len(self._data) < 2:
            p.end()
            return

        values = list(self._data)
        step = w / max(1, len(values) - 1)
        path = QPainterPath()
        path.moveTo(0, h - (values[0] / self._max) * h)
        for i, v in enumerate(values[1:], start=1):
            path.lineTo(i * step, h - (v / self._max) * h)

        fill = QPainterPath(path)
        fill.lineTo(w, h)
        fill.lineTo(0, h)
        fill.closeSubpath()
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0.0, QColor(self._color.red(), self._color.green(), self._color.blue(), 70))
        grad.setColorAt(1.0, QColor(self._color.red(), self._color.green(), self._color.blue(), 0))
        p.fillPath(fill, QBrush(grad))

        p.setPen(QPen(self._color, 1.4))
        p.drawPath(path)
        p.end()


# ---------------------------------------------------------------- log view
LEVEL_COLORS = {
    "DEBUG": theme.TEXT_MUTE,
    "INFO": theme.TEXT_DIM,
    "WARN": theme.WARN,
    "ERROR": theme.DANGER,
}


class LogView(QPlainTextEdit):
    def __init__(self, max_blocks: int = 2500, parent=None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(theme.mono(9))
        self.setMaximumBlockCount(max_blocks)
        self.setStyleSheet(
            f"background:{theme.BG0}; border:1px solid {theme.BORDER};"
            f"color:{theme.TEXT_DIM}; padding:4px;"
        )
        self._paused = False

    def append_record(self, ts: str, level: str, source: str, message: str) -> None:
        if self._paused:
            return
        color = LEVEL_COLORS.get(level, theme.TEXT_DIM)
        safe = html.escape(str(message))
        self.appendHtml(
            f'<span style="color:{theme.TEXT_MUTE}">{ts}</span> '
            f'<span style="color:{color};font-weight:600">{level:<5}</span> '
            f'<span style="color:{theme.ACCENT_DIM}">{html.escape(source)}</span> '
            f'<span style="color:{theme.TEXT_DIM}">{safe}</span>'
        )
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())

    def set_paused(self, paused: bool) -> None:
        self._paused = paused


# ------------------------------------------------------------------- misc
class SectionLabel(QLabel):
    def __init__(self, text: str, parent=None) -> None:
        super().__init__(text.upper(), parent)
        self.setFont(theme.mono(7, bold=True))
        self.setStyleSheet(
            f"color:{theme.TEXT_MUTE}; letter-spacing:1.4px; padding:2px 0;"
        )


class HLine(QFrame):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("HLine")
        self.setFixedHeight(1)
        self.setStyleSheet(f"background:{theme.BORDER}; border:none;")


class KVRow(QWidget):
    def __init__(self, key: str, value: str = "", mono_value: bool = True, parent=None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 1, 0, 1)
        layout.setSpacing(8)
        self.key = QLabel(key.upper())
        self.key.setFont(theme.mono(7, bold=True))
        self.key.setStyleSheet(f"color:{theme.TEXT_MUTE}; letter-spacing:0.8px;")
        self.key.setFixedWidth(86)
        self.value = QLabel(value)
        self.value.setFont(theme.mono(8) if mono_value else theme.ui_font(9))
        self.value.setStyleSheet(f"color:{theme.TEXT};")
        self.value.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.value.setWordWrap(True)
        layout.addWidget(self.key, 0, Qt.AlignTop)
        layout.addWidget(self.value, 1)

    def set(self, value: str, color: str | None = None) -> None:
        self.value.setText(value)
        if color:
            self.value.setStyleSheet(f"color:{color};")


class ClickableLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)
