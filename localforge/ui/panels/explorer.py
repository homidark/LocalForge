"""Hub explorer: search Hugging Face, score fit, download GGUF weights."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSplitter,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .. import theme
from ..context import AppContext, run_async
from ... import features
from ...core.hf import HFModel, ModelFile
from ...core.recommend import (
    Fit, best_fit, rank_model, score_file,
)
from ..widgets import Badge, BudgetBar, SectionLabel, human_bytes, human_int

VERDICT_COLOR = {
    "FAST": theme.ACCENT,
    "HYBRID": theme.WARN,
    "CPU": theme.INFO,
    "NO": theme.DANGER,
}


class AccountChip(QWidget):
    """Bottom-left profile chip: avatar + name, click opens the account menu."""

    clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("AccountChip")
        self.setAccessibleName("Account")
        self.setAccessibleDescription(
            "Profile chip: opens settings, theme and custom model options"
        )
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Account, settings, theme and model options")
        self.setStyleSheet(
            f"#AccountChip{{background:transparent;"
            f"border-top:1px solid {theme.BORDER};}}"
            f"#AccountChip:hover{{background:{theme.BG2};}}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(8)

        self.avatar = QLabel("G")
        self.avatar.setFixedSize(28, 28)
        self.avatar.setAlignment(Qt.AlignCenter)
        self.avatar.setFont(theme.mono(11, bold=True))
        self.avatar.setStyleSheet(
            f"background:{theme.ACCENT}; color:{theme.BG0}; border-radius:14px;"
        )
        layout.addWidget(self.avatar)

        text = QVBoxLayout()
        text.setSpacing(0)
        self.name = QLabel("Guest")
        self.name.setFont(theme.mono(9, bold=True))
        self.detail = QLabel("")
        self.detail.setFont(theme.mono(7))
        self.detail.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        text.addWidget(self.name)
        text.addWidget(self.detail)
        layout.addLayout(text, 1)

        chevron = QLabel("⌃")
        chevron.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        layout.addWidget(chevron)

    def set_profile(self, name: str, detail: str, initial: str = "") -> None:
        self.name.setText(name or "Guest")
        self.detail.setText(detail or "")
        letter = (initial or name or "G").strip()[:1] or "G"
        self.avatar.setText(letter.upper())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class PickChip(QPushButton):
    """Top-pick chip that elides its own label instead of clipping the row."""

    def __init__(self, name: str, verdict: str, color: str, parent=None) -> None:
        super().__init__(parent)
        self._name = name
        self._verdict = verdict
        self.setProperty("variant", "tiny")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(56)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet(
            f"QPushButton{{border:1px solid {color};color:{color};"
            f"background:transparent;padding:3px 8px;font-size:8pt;}}"
            f"QPushButton:hover{{background:{color};color:{theme.BG0};}}"
        )
        self._apply_elide()

    def _apply_elide(self) -> None:
        budget = max(28, self.width() - 18)
        text = self.fontMetrics().elidedText(
            f"{self._name} {self._verdict}", Qt.ElideRight, budget
        )
        super().setText(text)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_elide()



class ExplorerPanel(QWidget):
    model_downloaded = Signal(str)
    model_deleted = Signal()
    load_requested = Signal(str)
    status_message = Signal(str)
    model_selected = Signal(str)

    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.models: list[HFModel] = []
        self.current: HFModel | None = None
        self.fits: list[Fit] = []
        self.transfers: dict[str, QWidget] = {}
        self._search_seq = 0
        self._chips: list[QPushButton] = []

        self._build()
        self._wire()

    # ------------------------------------------------------------------ ui
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(6)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        outer.addWidget(self.tabs, 1)

        hub_page = QWidget()
        root = QVBoxLayout(hub_page)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(7)

        search_row = QHBoxLayout()
        search_row.setSpacing(5)
        self.search = QLineEdit()
        self.search.setPlaceholderText("search models  ·  qwen, llama, mistral, coder…")
        self.search.setFont(theme.mono(9))
        self.sort = QComboBox()
        self.sort.addItems(["downloads", "likes", "trendingScore", "lastModified"])
        self.sort.setFixedWidth(118)
        self.scan_btn = QPushButton("SCAN")
        self.scan_btn.setProperty("variant", "primary")
        self.scan_btn.setFixedWidth(64)
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.sort)
        search_row.addWidget(self.scan_btn)
        self.source_badge = Badge("GGUF", theme.ACCENT)
        search_row.addWidget(self.source_badge)
        root.addLayout(search_row)

        self.picks = QHBoxLayout()
        self.picks.setSpacing(5)
        root.addLayout(self.picks)

        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        self.split = split

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["MODEL", "PARAMS", "BEST QUANT", "SIZE", "FIT", "DL", "LIKES"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setFont(theme.mono(9))
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 7):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        split.addWidget(self.table)

        detail = QWidget()
        d = QVBoxLayout(detail)
        d.setContentsMargins(0, 6, 0, 0)
        d.setSpacing(5)

        self.detail_title = QLabel("select a model to analyse")
        self.detail_title.setFont(theme.mono(11, bold=True))
        self.detail_title.setStyleSheet(f"color:{theme.TEXT};")
        self.detail_title.setWordWrap(True)
        d.addWidget(self.detail_title)

        self.detail_meta = QLabel("")
        self.detail_meta.setFont(theme.mono(8))
        self.detail_meta.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        self.detail_meta.setWordWrap(True)
        d.addWidget(self.detail_meta)

        self.budget = BudgetBar()
        self.budget.set_profile(self.ctx.profile.fast_budget_gb,
                                self.ctx.profile.max_budget_gb)
        d.addWidget(self.budget)

        self.verdict = QLabel("")
        self.verdict.setFont(theme.mono(8))
        self.verdict.setStyleSheet(f"color:{theme.TEXT_DIM};")
        self.verdict.setWordWrap(False)
        self.verdict.setFixedHeight(20)
        d.addWidget(self.verdict)

        self.files = QTableWidget(0, 5)
        self.files.setHorizontalHeaderLabels(["FILE", "QUANT", "SIZE", "FIT", "TOK/S"])
        self.files.verticalHeader().setVisible(False)
        self.files.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.files.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.files.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.files.setShowGrid(False)
        self.files.setFont(theme.mono(8))
        self.files.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        fh = self.files.horizontalHeader()
        fh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 5):
            fh.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.files.setMinimumHeight(110)
        d.addWidget(self.files, 1)

        actions = QHBoxLayout()
        actions.setSpacing(5)
        self.dl_kind = QComboBox()
        self.dl_kind.addItem("HF DIRECT", "hf")
        self.dl_kind.addItem("OLLAMA PULL", "ollama")
        self.dl_kind.setToolTip(
            "How to fetch weights\n"
            "· HF DIRECT - resumable ranged download into the LocalForge model folder\n"
            "· OLLAMA PULL - refresh Hugging Face and pull the repo/quant with Ollama"
        )
        self.dl_kind.setFixedWidth(108)
        saved_kind = str(self.ctx.config.get("download_type") or "hf")
        saved_index = self.dl_kind.findData(saved_kind)
        if saved_index >= 0:
            self.dl_kind.setCurrentIndex(saved_index)
        self.download_btn = QPushButton("DOWNLOAD")
        self.download_btn.setProperty("variant", "primary")
        self.download_btn.setEnabled(False)
        self.page_btn = QPushButton("OPEN CARD")
        self.page_btn.setProperty("variant", "ghost")
        self.page_btn.setEnabled(False)
        actions.addWidget(self.dl_kind)
        actions.addWidget(self.download_btn)
        actions.addWidget(self.page_btn)
        actions.addStretch(1)
        d.addLayout(actions)

        # Shown only for the Ollama download filter: the exact pull command
        # for the model/quant currently selected from Hugging Face.
        self.pull_cmd = QLabel("ollama pull [model id]")
        self.pull_cmd.setObjectName("OllamaPullCommand")
        self.pull_cmd.setAccessibleName("Ollama pull command")
        self.pull_cmd.setFont(theme.mono(8))
        self.pull_cmd.setStyleSheet(f"color:{theme.ACCENT};")
        self.pull_cmd.setWordWrap(True)
        self.pull_cmd.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.pull_cmd.setVisible(False)
        d.addWidget(self.pull_cmd)


        split.addWidget(detail)
        split.setSizes([300, 340])
        root.addWidget(split, 1)

        self.tabs.addTab(hub_page, "HUB")
        self.tabs.addTab(self._build_library_tab(), "LIBRARY")

        self.transfer_box = QVBoxLayout()
        self.transfer_box.setSpacing(3)
        outer.addLayout(self.transfer_box)

        if features.account_enabled():
            self.account_chip = AccountChip()
            outer.addWidget(self.account_chip)

    def _build_library_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(5)
        self.lib_info = QLabel("installed GGUF & library models (Ctrl/Shift-click for multi-select)")
        self.lib_info.setFont(theme.mono(8))
        self.lib_info.setStyleSheet(f"color:{theme.TEXT_DIM};")
        self.lib_refresh_btn = QPushButton("REFRESH")
        self.lib_refresh_btn.setProperty("variant", "ghost")
        top.addWidget(self.lib_info, 1)
        top.addWidget(self.lib_refresh_btn)
        layout.addLayout(top)

        self.lib_table = QTableWidget(0, 3)
        self.lib_table.setHorizontalHeaderLabels(["MODEL", "SOURCE", "SIZE"])
        self.lib_table.verticalHeader().setVisible(False)
        self.lib_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.lib_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.lib_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.lib_table.setShowGrid(False)
        self.lib_table.setAlternatingRowColors(True)
        self.lib_table.setFont(theme.mono(8))
        self.lib_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lh = self.lib_table.horizontalHeader()
        lh.setSectionResizeMode(0, QHeaderView.Stretch)
        lh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        lh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        layout.addWidget(self.lib_table, 1)

        actions = QHBoxLayout()
        actions.setSpacing(5)
        self.lib_load_btn = QPushButton("LOAD")
        self.lib_load_btn.setProperty("variant", "primary")
        self.lib_load_btn.setEnabled(False)
        self.lib_select_all_btn = QPushButton("SELECT ALL")
        self.lib_select_all_btn.setProperty("variant", "ghost")
        self.lib_delete_btn = QPushButton("DELETE")
        self.lib_delete_btn.setProperty("variant", "danger")
        self.lib_delete_btn.setEnabled(False)
        actions.addWidget(self.lib_load_btn)
        actions.addWidget(self.lib_select_all_btn)
        actions.addWidget(self.lib_delete_btn)
        actions.addStretch(1)
        layout.addLayout(actions)
        return page

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_compact()

    def _apply_compact(self) -> None:
        """Drop the least useful columns/controls when the dock is narrow."""
        width = self.width()
        self.table.setColumnHidden(6, width < 580)   # likes
        self.table.setColumnHidden(5, width < 490)   # downloads
        self.table.setColumnHidden(3, width < 430)   # size (quant covers it)
        self.files.setColumnHidden(4, width < 430)   # tok/s
        self.source_badge.setVisible(width >= 380)
        self.sort.setFixedWidth(96 if width < 380 else 118)
        self.scan_btn.setText("SCAN" if width >= 340 else "⟳")
        limit = 3 if width >= 420 else 2
        for i, chip in enumerate(self._chips):
            chip.setVisible(i < limit)

        # Height gets tight in a windowed layout: drop the summary line and
        # shrink the file list so the splitter never squeezes its children
        # into each other.
        if hasattr(self, "verdict"):
            short = self.height() < 430
            if short != getattr(self, "_short", None):
                self._short = short
                self.verdict.setVisible(True)
                self.files.setVisible(not short)
                if hasattr(self, "split"):
                    self.split.setSizes([210, 170] if short else [300, 340])

    def _wire(self) -> None:
        self.scan_btn.clicked.connect(self.do_search)
        self.search.returnPressed.connect(self.do_search)
        self.sort.currentIndexChanged.connect(self.do_search)
        self.table.itemSelectionChanged.connect(self._on_select)
        self.files.itemSelectionChanged.connect(self._on_file_select)
        self.download_btn.clicked.connect(self._download_selected)
        self.dl_kind.currentIndexChanged.connect(self._on_dl_kind_changed)
        self.page_btn.clicked.connect(self._open_card)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.lib_refresh_btn.clicked.connect(self.refresh_library)
        self.lib_table.itemSelectionChanged.connect(self._on_lib_select)
        self.lib_table.itemDoubleClicked.connect(lambda _it: self._load_selected_library())
        self.lib_load_btn.clicked.connect(self._load_selected_library)
        self.lib_select_all_btn.clicked.connect(self.lib_table.selectAll)
        self.lib_delete_btn.clicked.connect(self._delete_selected_library)
        self.refresh_library()
        self._sync_pull_command()

    # -------------------------------------------------------------- search
    def do_search(self) -> None:
        self._search_hub()

    def refresh_hub(self) -> None:
        """Re-query Hugging Face and refresh the selected model's files."""
        self._search_hub(refresh_current=True)

    def _search_hub(self, *, refresh_current: bool = False) -> None:
        query = self.search.text().strip()
        sort = self.sort.currentText()
        self._search_seq += 1
        seq = self._search_seq
        self.scan_btn.setEnabled(False)
        self.scan_btn.setText("\u2026")
        self.status_message.emit(f"querying hub for '{query or '*'}'\u2026")

        def work():
            return self.ctx.hf.search(query, sort=sort, limit=40)

        def done(result):
            if seq != self._search_seq:
                return
            models, _cursor = result
            self.models = models
            self._fill_table(models)
            self._fill_picks(models)
            self.scan_btn.setEnabled(True)
            self._apply_compact()
            if refresh_current and self.current is not None:
                current_id = self.current.id
                match = next((m for m in models if m.id == current_id), None)
                if match is not None:
                    self.table.clearSelection()
                    self._reveal(match)
                else:
                    self._clear_current()
            self.status_message.emit(f"{len(models)} models returned")

        def failed(err: str):
            if seq != self._search_seq:
                return
            self.scan_btn.setEnabled(True)
            self._apply_compact()
            self.ctx.log.error("hub", err.splitlines()[0])
            self.status_message.emit("hub query failed - see console")

        run_async(work, done, failed, parent=self)

    def _clear_current(self) -> None:
        self.current = None
        self.fits = []
        self.detail_title.setText("select a model to analyse")
        self.detail_meta.setText("")
        self.budget.set_model(0.0)
        self.verdict.setText("")
        self.verdict.setToolTip("")
        self.files.setRowCount(0)
        self.download_btn.setEnabled(False)
        self.page_btn.setEnabled(False)
        self._sync_pull_command()

    def _fill_table(self, models: list[HFModel]) -> None:
        prof = self.ctx.profile
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(len(models))
        for row, m in enumerate(models):
            est = best_fit(m, prof)
            name = QTableWidgetItem(m.short_name)
            name.setData(Qt.UserRole, m)
            name.setToolTip(m.id)
            self.table.setItem(row, 0, name)
            self.table.setItem(row, 1, _cell(
                f"{m.params_b:g}B" if m.params_b else "—", theme.TEXT_DIM))
            self.table.setItem(row, 2, _cell(est.file.quant if est else "—", theme.TEXT))
            self.table.setItem(row, 3, _cell(
                f"{est.size_gb:.1f} GB" if est else "—", theme.TEXT))
            if est:
                fit_item = _cell(est.verdict, VERDICT_COLOR.get(est.verdict, theme.TEXT))
                fit_item.setFont(theme.mono(8, bold=True))
                self.table.setItem(row, 4, fit_item)
            else:
                self.table.setItem(row, 4, _cell("—", theme.TEXT_MUTE))
            self.table.setItem(row, 5, _cell(human_int(m.downloads), theme.TEXT_DIM))
            self.table.setItem(row, 6, _cell(human_int(m.likes), theme.TEXT_DIM))
        self.table.setUpdatesEnabled(True)

    def _quick_fit(self, m: HFModel) -> Fit | None:
        if not m.params_b:
            return None
        probe_file = ModelFile(
            name=f"{m.short_name}-Q4_K_M.gguf", size=0, quant="Q4_K_M", is_gguf=True
        )
        return score_file(m.id, probe_file, self.ctx.profile, m.params_b)

    def _fill_picks(self, models: list[HFModel]) -> None:
        while self.picks.count():
            item = self.picks.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._chips = []

        label = QLabel("TOP PICKS")
        label.setFont(theme.mono(7, bold=True))
        label.setStyleSheet(f"color:{theme.TEXT_MUTE}; letter-spacing:1px;")
        self.picks.addWidget(label)

        scored: list[tuple[HFModel, Fit]] = []
        for m in models:
            fit = best_fit(m, self.ctx.profile)
            if fit and fit.verdict != "NO":
                scored.append((m, fit))
        scored.sort(key=lambda p: p[1].score, reverse=True)

        for m, fit in scored[:3]:
            label_text = m.short_name
            chip = PickChip(
                label_text,
                fit.verdict,
                VERDICT_COLOR.get(fit.verdict, theme.TEXT),
            )
            chip.setToolTip(
                f"{m.id}\n{fit.file.quant} · {fit.size_gb:.1f} GB · "
                f"~{fit.tok_s:.1f} tok/s"
            )
            chip.clicked.connect(lambda _=False, model=m: self._reveal(model))
            self.picks.addWidget(chip)
            self._chips.append(chip)
        self._apply_compact()

    def _reveal(self, model: HFModel) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.UserRole) and item.data(Qt.UserRole).id == model.id:
                # Scroll before selecting: the selection handler resolves the
                # file list and can rebuild the table rows.
                self.table.scrollToItem(item)
                self.table.selectRow(row)
                return

    # ------------------------------------------------------------- details
    def _on_select(self) -> None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return
        item = self.table.item(rows[0].row(), 0)
        model: HFModel | None = item.data(Qt.UserRole) if item else None
        if not model:
            return
        self.current = model
        self.model_selected.emit(model.id)
        self.detail_title.setText(model.short_name)
        self.detail_meta.setText(
            f"{model.id}   ·   dl {human_int(model.downloads)}   ·   ♥ {human_int(model.likes)}"
            + (f"   ·   {model.license}" if model.license else "")
            + ("   ·   GATED" if model.gated else "")
        )
        self.page_btn.setEnabled(True)
        self.download_btn.setEnabled(False)
        self.fits = []
        self.files.setRowCount(0)
        self._sync_pull_command()
        self.verdict.setText("resolving file list…")

        def work():
            return self.ctx.hf.model_info(model.id)

        def done(info: HFModel):
            if self.current is not info and self.current and self.current.id != info.id:
                return
            model.files = info.files
            model.params_b = model.params_b or info.params_b
            self.fits = rank_model(model, self.ctx.profile)
            self._fill_files(self.fits)
            self.download_btn.setEnabled(bool(self.fits))
            self._sync_pull_command()
            if self.fits:
                top = self.fits[0]
                self.budget.set_model(top.size_gb)
                self.verdict.setText(
                    f"↳ {top.badge} · {top.file.quant} · {top.size_gb:.1f} GB · "
                    f"~{top.tok_s:.1f} tok/s · score {top.score * 100:.0f}/100"
                )
                self.verdict.setToolTip("\n".join(f"· {r}" for r in top.reasons))
                self.verdict.setStyleSheet(
                    f"color:{VERDICT_COLOR.get(top.verdict, theme.TEXT_DIM)};"
                )
            self._fill_table(self.models)

        def failed(err: str):
            self.verdict.setText(f"failed to resolve files: {err.splitlines()[0]}")
            self.verdict.setStyleSheet(f"color:{theme.DANGER};")
            self.ctx.log.error("hub", err.splitlines()[0])

        run_async(work, done, failed, parent=self)

    def _fill_files(self, fits: list[Fit]) -> None:
        self.files.setUpdatesEnabled(False)
        self.files.setRowCount(len(fits))
        for row, f in enumerate(fits):
            name = QTableWidgetItem(f.file.basename)
            name.setToolTip(f.file.name)
            name.setData(Qt.UserRole, f)
            self.files.setItem(row, 0, name)
            self.files.setItem(row, 1, _cell(f.file.quant or "?", theme.TEXT))
            self.files.setItem(row, 2, _cell(f"{f.size_gb:.1f} GB", theme.TEXT_DIM))
            fit_item = _cell(f.verdict, VERDICT_COLOR.get(f.verdict, theme.TEXT))
            fit_item.setFont(theme.mono(8, bold=True))
            self.files.setItem(row, 3, fit_item)
            self.files.setItem(row, 4, _cell(f"{f.tok_s:.1f}", theme.TEXT_DIM))
        self.files.setUpdatesEnabled(True)
        if fits:
            self.files.selectRow(0)

    def _on_file_select(self) -> None:
        rows = self.files.selectionModel().selectedRows() if self.files.selectionModel() else []
        if not rows:
            return
        item = self.files.item(rows[0].row(), 0)
        fit: Fit | None = item.data(Qt.UserRole) if item else None
        if not fit:
            return
        self.budget.set_model(fit.size_gb)
        if not self.transfers:
            self.download_btn.setText(self._idle_dl_label())
        self._sync_pull_command()
        self.verdict.setText(
            f"↳ {fit.badge} · {fit.file.quant} · {fit.size_gb:.1f} GB · "
            f"headroom {fit.headroom_gb:+.1f} GB · ~{fit.tok_s:.1f} tok/s"
        )
        self.verdict.setToolTip("\n".join(f"· {r}" for r in fit.reasons))
        self.verdict.setStyleSheet(f"color:{VERDICT_COLOR.get(fit.verdict, theme.TEXT_DIM)};")

    def _selected_fits(self) -> list[Fit]:
        rows = self.files.selectionModel().selectedRows() if self.files.selectionModel() else []
        out: list[Fit] = []
        for idx in rows:
            item = self.files.item(idx.row(), 0)
            fit = item.data(Qt.UserRole) if item else None
            if fit:
                out.append(fit)
        if not out and self.fits:
            out.append(self.fits[0])
        return out

    # ------------------------------------------------------------ downloads
    def _download_selected(self) -> None:
        if not self.current:
            return
        for fit in self._selected_fits():
            self.download(self.current.id, fit.file)

    def _on_dl_kind_changed(self, _index: int) -> None:
        kind = self._dl_kind()
        self.ctx.config.set("download_type", kind)
        if not self.transfers:
            self.download_btn.setText(self._idle_dl_label())
        self._sync_pull_command()
        if kind == "ollama":
            # Ollama pulls by Hugging Face repo/quant tag, so re-query the
            # hub and refresh the selected model before showing the command.
            self.refresh_hub()

    def _dl_kind(self) -> str:
        return str(self.dl_kind.currentData() or "hf")

    def _idle_dl_label(self) -> str:
        return "PULL" if self._dl_kind() == "ollama" else "DOWNLOAD"

    @staticmethod
    def _ollama_tag(repo_id: str, file: ModelFile | None = None) -> str:
        tag = f"hf.co/{repo_id}"
        quant = (file.quant if file is not None else "").strip().upper()
        if quant and quant not in ("?", "UNKNOWN"):
            tag += f":{quant}"
        return tag

    def _sync_pull_command(self) -> None:
        """Show the Ollama pull command only when that filter is selected."""
        if self._dl_kind() != "ollama":
            self.pull_cmd.setText("")
            self.pull_cmd.setVisible(False)
            return
        if self.current is None:
            text = "ollama pull [model id]"
        else:
            fits = self._selected_fits()
            file = fits[0].file if fits else None
            text = f"ollama pull {self._ollama_tag(self.current.id, file)}"
        self.pull_cmd.setText(text)
        self.pull_cmd.setVisible(True)

    def _download_via_ollama(self, repo_id: str, file: ModelFile) -> None:
        """Pull the same repo/quant through the Ollama service."""
        quant = (file.quant or "").strip().upper()
        tag = self._ollama_tag(repo_id, file)

        key = f"ollama/{tag}"
        if key in self.transfers:
            return
        row = _TransferRow(f"{repo_id}  ·  {quant or 'default'}")
        row.info.setText("connecting to Ollama…")
        self.transfer_box.addWidget(row)
        self.transfers[key] = row
        self.download_btn.setText("PULLING…")
        self.status_message.emit(f"ollama pull {tag}")

        cancel = threading.Event()
        row.cancel_btn.clicked.connect(cancel.set)

        def work() -> str:
            ollama = self.ctx.runtime._engines.get("ollama")  # type: ignore[attr-defined]
            if ollama is None:
                raise RuntimeError("the Ollama engine is not available in this build")
            ollama.ensure_service()  # type: ignore[attr-defined]
            ollama.install_model(  # type: ignore[attr-defined]
                tag,
                on_progress=lambda text, pct: row.status_signal.emit(text, pct),
                cancel=cancel,
            )
            return tag

        def done(tag_name: str) -> None:
            row.set_done_text(f"{tag_name} ready")
            self.transfers.pop(key, None)
            if not self.transfers:
                self.download_btn.setText(self._idle_dl_label())
            self.refresh_library()
            self.status_message.emit(f"ollama pull complete · {tag_name}")

        def failed(err: str) -> None:
            message = err.splitlines()[0]
            if cancel.is_set():
                row.set_failed("cancelled")
            else:
                row.set_failed(message)
            self.transfers.pop(key, None)
            if not self.transfers:
                self.download_btn.setText(self._idle_dl_label())
            self.ctx.log.error("ollama", message)
            self.status_message.emit(f"ollama pull failed · {message[:80]}")

        run_async(work, done, failed, parent=self)

    def download(self, repo_id: str, file: ModelFile) -> None:
        if self._dl_kind() == "ollama":
            self._download_via_ollama(repo_id, file)
            return
        try:
            shards = self.ctx.hf.split_files(repo_id, file)
        except RuntimeError as exc:
            self.ctx.log.error("download", f"{file.basename}: {exc}")
            self.status_message.emit(str(exc))
            return
        total_size = sum(shard.size_gb for shard in shards)
        if self.ctx.profile_version > 0 and total_size > self.ctx.profile.disk_free_gb:
            self.ctx.log.error(
                "download",
                f"{file.basename}: needs {total_size:.1f} GB, "
                f"only {self.ctx.profile.disk_free_gb:.1f} GB free",
            )
            self.status_message.emit("not enough disk space")
            return
        for shard_index, shard in enumerate(shards, 1):
            key = f"{repo_id}/{shard.name}"
            if key in self.transfers:
                continue
            label = shard.basename
            if len(shards) > 1:
                label = f"{shard.basename}  (shard {shard_index}/{len(shards)})"
            row = _TransferRow(label)
            self.transfer_box.addWidget(row)
            self.transfers[key] = row
            self.download_btn.setText("DOWNLOADING…")
            self.status_message.emit(f"queued {label}")

            task = self.ctx.downloads.start(
                repo_id=repo_id,
                filename=shard.name,
                url=self.ctx.hf.download_url(repo_id, shard.name),
                dest_dir=self.ctx.config.model_dir / repo_id.replace("/", "__"),
                headers=self.ctx.hf.auth_headers(),
                on_update=lambda t: row.progress_signal.emit(t.pct, t.speed_mbps, t.eta_s),
                on_finish=lambda t: row.finished_signal.emit(t),
            )
            row.finished_signal.connect(lambda t, k=key, r=row: self._download_finished(k, t, r))
            row.cancel_btn.clicked.connect(task.cancel)

    def _download_finished(self, key: str, task, row: "_TransferRow") -> None:
        if task.status == "done":
            detail = "verified" if getattr(task, "verified", False) else "installed"
            if getattr(task, "fallback", False):
                detail += " · direct"
            row.set_done(task.dest, detail)
            self.model_downloaded.emit(str(task.dest))
            self.status_message.emit(f"installed {task.dest.name} ({detail})")
            self.ctx.probe_async()
        else:
            row.set_failed(task.error or task.status)
        self.transfers.pop(key, None)
        if not self.transfers:
            self.download_btn.setText(self._idle_dl_label())

    def _open_card(self) -> None:
        if self.current:
            QDesktopServices.openUrl(QUrl(f"https://huggingface.co/{self.current.id}"))

    # ------------------------------------------------------------- library
    def _on_tab_changed(self, index: int) -> None:
        if index == 1:
            self.refresh_library()

    def refresh_library(self) -> None:
        entries = list(self.ctx.installed_models())
        seen = {e.id for e in entries}
        # Always include local GGUFs even when another engine is active.
        if self.ctx.runtime.name != "localforge":
            for e in self.ctx.runtime.llama.list_models():
                if e.id not in seen:
                    entries.append(e)
                    seen.add(e.id)
        # ...and Ollama models, so a pull shows up in the library regardless
        # of which engine is currently selected.
        if self.ctx.runtime.name != "ollama":
            ollama = self.ctx.runtime._engines.get("ollama")  # type: ignore[attr-defined]
            if ollama is not None:
                try:
                    for e in ollama.list_models():  # type: ignore[attr-defined]
                        if e.id not in seen:
                            entries.append(e)
                            seen.add(e.id)
                except Exception:
                    pass

        self.lib_table.setUpdatesEnabled(False)
        self.lib_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            name_item = QTableWidgetItem(entry.name)
            name_item.setToolTip(entry.path or entry.id)
            name_item.setData(Qt.UserRole, entry)
            self.lib_table.setItem(row, 0, name_item)
            src = "GGUF" if entry.source in ("localforge", "cmd") else entry.source.upper()
            self.lib_table.setItem(row, 1, _cell(src, theme.ACCENT if src == "GGUF" else theme.INFO))
            size_txt = f"{entry.size_gb:.1f} GB" if entry.size_gb > 0 else "—"
            self.lib_table.setItem(row, 2, _cell(size_txt, theme.TEXT_DIM))
        self.lib_table.setUpdatesEnabled(True)
        total_gb = sum(e.size_gb for e in entries)
        self.lib_info.setText(
            f"{len(entries)} model{'s' if len(entries) != 1 else ''} · {total_gb:.1f} GB"
        )
        self._on_lib_select()

    def _selected_library_entries(self) -> list:
        rows = self.lib_table.selectionModel().selectedRows() if self.lib_table.selectionModel() else []
        out = []
        for idx in rows:
            item = self.lib_table.item(idx.row(), 0)
            entry = item.data(Qt.UserRole) if item else None
            if entry is not None:
                out.append(entry)
        return out

    def _on_lib_select(self) -> None:
        sel = self._selected_library_entries()
        self.lib_load_btn.setEnabled(len(sel) == 1)
        self.lib_delete_btn.setEnabled(len(sel) > 0)
        self.lib_delete_btn.setText(
            f"DELETE ({len(sel)})" if len(sel) > 1 else "DELETE"
        )

    def _load_selected_library(self) -> None:
        sel = self._selected_library_entries()
        if len(sel) != 1:
            return
        self.load_requested.emit(str(sel[0].id))

    def _delete_selected_library(self) -> None:
        sel = self._selected_library_entries()
        if not sel:
            return
        names = "\n".join(f"• {e.name}" for e in sel[:10])
        if len(sel) > 10:
            names += f"\n… and {len(sel) - 10} more"
        reply = QMessageBox.question(
            self,
            "Delete models",
            f"Delete {len(sel)} selected model{'s' if len(sel) != 1 else ''}?\n\n{names}",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        deleted = 0
        errors: list[str] = []
        for entry in sel:
            try:
                if entry.source == "ollama":
                    ok = self.ctx.runtime._engines["ollama"].delete_model(entry.id)  # type: ignore[attr-defined]
                else:
                    ok = self.ctx.runtime.llama.delete_model(entry.id)
                if ok:
                    deleted += 1
            except Exception as exc:
                errors.append(f"{entry.name}: {exc}")

        self.refresh_library()
        self.model_deleted.emit()
        if errors:
            QMessageBox.warning(self, "Delete errors", "\n".join(errors[:5]))
        if deleted:
            self.status_message.emit(f"deleted {deleted} model{'s' if deleted != 1 else ''}")


class _TransferRow(QFrame):
    progress_signal = Signal(float, float, float)
    status_signal = Signal(str, float)
    finished_signal = Signal(object)

    def __init__(self, name: str, parent=None) -> None:
        super().__init__(parent)
        self.progress_signal.connect(self.update_progress)
        self.status_signal.connect(self.update_status)
        self.setObjectName("Card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.name = QLabel(name)
        self.name.setFont(theme.mono(8))
        self.name.setStyleSheet(f"color:{theme.TEXT};")
        self.info = QLabel("starting…")
        self.info.setFont(theme.mono(7))
        self.info.setStyleSheet(f"color:{theme.TEXT_DIM};")
        self.cancel_btn = QPushButton("✕")
        self.cancel_btn.setProperty("variant", "tiny")
        self.cancel_btn.setFixedSize(20, 18)
        top.addWidget(self.name, 1)
        top.addWidget(self.info)
        top.addWidget(self.cancel_btn)
        layout.addLayout(top)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        layout.addWidget(self.bar)

    def update_progress(self, pct: float, speed: float, eta: float) -> None:
        self.bar.setValue(int(pct * 10))
        self.info.setText(f"{pct:5.1f}%  {speed:5.1f} MB/s  {int(eta)}s")

    def update_status(self, text: str, pct: float) -> None:
        if pct > 0:
            self.bar.setValue(int(max(0.0, min(100.0, pct)) * 10))
        self.info.setText(text[:44] or "working…")

    def set_done(self, dest: Path, detail: str = "installed") -> None:
        self.bar.setValue(1000)
        self.info.setText(detail)
        self.info.setStyleSheet(f"color:{theme.OK};")
        self.name.setToolTip(str(dest))
        self.cancel_btn.setEnabled(False)

    def set_done_text(self, text: str) -> None:
        self.bar.setValue(1000)
        self.info.setText(text[:44])
        self.info.setStyleSheet(f"color:{theme.OK};")
        self.cancel_btn.setEnabled(False)

    def set_failed(self, reason: str) -> None:
        self.info.setText(reason[:40])
        self.info.setStyleSheet(f"color:{theme.DANGER};")
        self.cancel_btn.setEnabled(False)


def _cell(text: str, color: str) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setForeground(QColor(color))
    return item
