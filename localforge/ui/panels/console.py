"""Bottom console: unified, filterable log stream."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from .. import theme
from ..context import AppContext, LogBridge
from ...logbus import LogRecord
from ..widgets import LogView, SectionLabel


class ConsolePanel(QWidget):
    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.levels = {"DEBUG": True, "INFO": True, "WARN": True, "ERROR": True}
        self._needle = ""
        self._build()
        self._bridge = LogBridge(self)
        self._bridge.record.connect(self._on_log)
        self.ctx.log.subscribe(self._bridge.record.emit)
        for rec in self.ctx.log.history():
            self._on_log(rec)

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(5)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(SectionLabel("Console"))

        self.checkboxes: dict[str, QCheckBox] = {}
        for level in ("DEBUG", "INFO", "WARN", "ERROR"):
            cb = QCheckBox(level)
            cb.setChecked(True)
            cb.toggled.connect(lambda on, lv=level: self._toggle(lv, on))
            self.checkboxes[level] = cb
            bar.addWidget(cb)

        self.search = QLineEdit()
        self.search.setPlaceholderText("filter…")
        self.search.setFixedWidth(180)
        self.search.setFont(theme.mono(8))
        self.search.textChanged.connect(self._on_filter)
        bar.addWidget(self.search)
        bar.addStretch(1)

        self.pause_btn = QPushButton("PAUSE")
        self.pause_btn.setProperty("variant", "tiny")
        self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(self._toggle_pause)
        self.save_btn = QPushButton("SAVE")
        self.save_btn.setProperty("variant", "tiny")
        self.save_btn.clicked.connect(self._save)
        self.clear_btn = QPushButton("CLEAR")
        self.clear_btn.setProperty("variant", "tiny")
        self.clear_btn.clicked.connect(lambda: self.view.clear())
        bar.addWidget(self.pause_btn)
        bar.addWidget(self.save_btn)
        bar.addWidget(self.clear_btn)
        root.addLayout(bar)

        self.view = LogView(max_blocks=4000)
        root.addWidget(self.view, 1)

    def _toggle(self, level: str, on: bool) -> None:
        self.levels[level] = on
        self._rebuild()

    def _on_filter(self, text: str) -> None:
        self._needle = text.lower().strip()
        self._rebuild()

    def _toggle_pause(self, paused: bool) -> None:
        self.view.set_paused(paused)
        self.pause_btn.setText("RESUME" if paused else "PAUSE")

    def _on_log(self, rec: LogRecord) -> None:
        if not self.levels.get(rec.level, True):
            return
        if self._needle and self._needle not in f"{rec.source} {rec.message}".lower():
            return
        self.view.append_record(rec.clock, rec.level, rec.source, rec.message)

    def _rebuild(self) -> None:
        self.view.clear()
        for rec in self.ctx.log.history()[-1200:]:
            if self.levels.get(rec.level, True):
                if self._needle and self._needle not in f"{rec.source} {rec.message}".lower():
                    continue
                self.view.append_record(rec.clock, rec.level, rec.source, rec.message)

    def _save(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save log", f"localforge-{time.strftime('%Y%m%d-%H%M%S')}.log",
            "Log files (*.log);;Text (*.txt)",
        )
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fh:
            for rec in self.ctx.log.history():
                fh.write(f"{rec.clock} {rec.level:<5} {rec.source:<10} {rec.message}\n")
        self.ctx.log.info("ui", f"log saved to {path}")
