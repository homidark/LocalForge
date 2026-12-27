"""Inspector docks: hardware telemetry, runtime control, sampling, machine policy."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout,
    QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QScrollArea,
    QSlider, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget, QHeaderView, QAbstractItemView,
)

from .. import theme
from ..context import AppContext, LogBridge, run_async
from ...logbus import LogRecord
from ..widgets import (
    Badge, BudgetBar, HLine, KVRow, LogView, SectionLabel, Sparkline, StatTile,
)
from ...core.runtime import BACKEND_LABELS, SUPPORTED_BACKENDS
from ...core.tools import TOOL_NAMES, is_admin, restart_as_admin
from ... import features


class _ProgressBridge(QObject):
    tick = Signal(str, float)


class SliderRow(QWidget):
    changed = Signal(float)

    def __init__(self, label: str, minimum: float, maximum: float, value: float,
                 step: float = 0.05, decimals: int = 2, parent=None) -> None:
        super().__init__(parent)
        self._scale = 10 ** decimals
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        name = QLabel(label.upper())
        name.setFont(theme.mono(7, bold=True))
        name.setStyleSheet(f"color:{theme.TEXT_MUTE}; letter-spacing:0.8px;")
        name.setFixedWidth(104)

        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(int(minimum * self._scale), int(maximum * self._scale))
        self.slider.setSingleStep(max(1, int(step * self._scale)))
        self.slider.setValue(int(value * self._scale))

        self.value_label = QLabel(f"{value:.{decimals}f}")
        self.value_label.setFont(theme.mono(8, bold=True))
        self.value_label.setStyleSheet(f"color:{theme.ACCENT};")
        self.value_label.setFixedWidth(42)
        self.value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        layout.addWidget(name)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.value_label)

        self._decimals = decimals
        self.slider.valueChanged.connect(self._on_change)

    def _on_change(self, raw: int) -> None:
        value = raw / self._scale
        self.value_label.setText(f"{value:.{self._decimals}f}")
        self.changed.emit(value)


class InspectorPanel(QWidget):
    control_changed = Signal(str)

    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._last_uptime = 0.0
        self.profile_version = -1
        self._build()
        self._wire()
        self.refresh_admin_state()
        # The hardware probe runs in the background (it is slow); paint what we
        # have now and let the main window push the real profile in later.
        self.apply_profile(ctx.profile)
        self.update_runtime()

    # ---------------------------------------------------------------- build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        root.addWidget(self.tabs)

        self.tabs.addTab(self._page(self._build_hardware()), "HARDWARE")
        self.tabs.addTab(self._page(self._build_runtime()), "RUNTIME")
        self.tabs.addTab(self._page(self._build_sampling()), "SAMPLING")
        self.tabs.addTab(self._page(self._build_machine()), "MACHINE")

    @staticmethod
    def _page(widget: QWidget) -> QScrollArea:
        """Make a tab scroll instead of forcing the dock taller than the window."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setWidget(widget)
        return area

    # ------------------------------------------------------------- hardware
    def _build_hardware(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        grid = QGridLayout()
        grid.setSpacing(6)
        self.tile_cpu = StatTile("CPU", "--", "")
        self.tile_ram = StatTile("MEMORY", "--", "")
        self.tile_gpu = StatTile("GPU", "--", "")
        self.tile_disk = StatTile("DISK FREE", "--", "")
        grid.addWidget(self.tile_cpu, 0, 0)
        grid.addWidget(self.tile_ram, 0, 1)
        grid.addWidget(self.tile_gpu, 1, 0)
        grid.addWidget(self.tile_disk, 1, 1)
        outer.addLayout(grid)

        outer.addWidget(SectionLabel("Inference budget"))
        self.budget = BudgetBar()
        outer.addWidget(self.budget)
        self.budget_note = QLabel("")
        self.budget_note.setFont(theme.mono(7))
        self.budget_note.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        self.budget_note.setWordWrap(True)
        outer.addWidget(self.budget_note)

        outer.addWidget(SectionLabel("Live load"))
        self.cpu_spark = Sparkline(theme.ACCENT, capacity=90)
        self.cpu_spark.setFixedHeight(46)
        outer.addWidget(self.cpu_spark)
        self.ram_spark = Sparkline(theme.PURPLE, capacity=90)
        self.ram_spark.setFixedHeight(46)
        outer.addWidget(self.ram_spark)

        self.mem_meter = QLabel("")
        self.mem_meter.setFont(theme.mono(8))
        self.mem_meter.setStyleSheet(f"color:{theme.TEXT_DIM};")
        outer.addWidget(self.mem_meter)

        row = QHBoxLayout()
        self.reprobe_btn = QPushButton("RE-PROBE")
        self.reprobe_btn.setProperty("variant", "ghost")
        row.addWidget(self.reprobe_btn)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

        self.kv_cpu = KVRow("CPU")
        self.kv_gpu = KVRow("GPU")
        outer.addWidget(self.kv_cpu)
        outer.addWidget(self.kv_gpu)
        return page

    # -------------------------------------------------------------- runtime
    def _build_runtime(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        outer.addWidget(SectionLabel("Server"))
        self.kv_state = KVRow("State", "offline", mono_value=True)
        self.kv_backend = KVRow("Backend", "—")
        self.kv_port = KVRow("Endpoint", "—")
        self.kv_model = KVRow("Model", "—")
        self.kv_uptime = KVRow("Uptime", "—")
        for row in (self.kv_state, self.kv_backend, self.kv_port,
                    self.kv_model, self.kv_uptime):
            outer.addWidget(row)

        outer.addWidget(HLine())
        outer.addWidget(SectionLabel("Runtime binary"))

        self.backend_combo = QComboBox()
        self.backend_combo.setToolTip(
            "llama.cpp runtime to install and use. CUDA = NVIDIA, ROCm = AMD, "
            "SYCL/OpenVINO = Intel, Vulkan = NVIDIA/AMD/Intel/OEM."
        )
        self.install_btn = QPushButton("INSTALL BACKEND")
        self.install_btn.setProperty("variant", "primary")
        row = QHBoxLayout()
        row.addWidget(self.backend_combo, 1)
        row.addWidget(self.install_btn)
        outer.addLayout(row)

        self.gpu_note = QLabel("")
        self.gpu_note.setWordWrap(True)
        self.gpu_note.setFont(theme.ui_font(9))
        self.gpu_note.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        outer.addWidget(self.gpu_note)

        self.install_bar = QProgressBar()
        self.install_bar.setRange(0, 1000)
        self.install_bar.setTextVisible(False)
        self.install_bar.setFixedHeight(4)
        outer.addWidget(self.install_bar)
        self.install_label = QLabel("llama.cpp prebuilt binaries")
        self.install_label.setFont(theme.mono(7))
        self.install_label.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        outer.addWidget(self.install_label)

        outer.addWidget(HLine())
        outer.addWidget(SectionLabel("Launch parameters"))

        form = QFormLayout()
        form.setSpacing(6)
        self.spin_ctx = QSpinBox()
        self.spin_ctx.setRange(512, 131072)
        self.spin_ctx.setSingleStep(512)
        self.spin_threads = QSpinBox()
        self.spin_threads.setRange(1, 256)
        self.spin_ngl = QSpinBox()
        self.spin_ngl.setRange(0, 999)
        form.addRow("CONTEXT", self.spin_ctx)
        form.addRow("THREADS", self.spin_threads)
        form.addRow("GPU LAYERS", self.spin_ngl)
        outer.addLayout(form)

        outer.addStretch(1)
        return page

    # ------------------------------------------------------------- sampling
    def _build_sampling(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(9)

        outer.addWidget(SectionLabel("Decoding"))

        self.sl_temp = SliderRow("Temperature", 0.0, 2.0, 0.7, 0.05, 2)
        self.sl_top_p = SliderRow("Top P", 0.0, 1.0, 0.9, 0.01, 2)
        self.sl_top_k = SliderRow("Top K", 0, 200, 40, 1, 0)
        self.sl_min_p = SliderRow("Min P", 0.0, 1.0, 0.05, 0.01, 2)
        self.sl_repeat = SliderRow("Repeat penalty", 0.8, 2.0, 1.1, 0.01, 2)
        self.sl_tokens = SliderRow("Max tokens", 64, 8192, 1024, 64, 0)

        for row in (self.sl_temp, self.sl_top_p, self.sl_top_k,
                    self.sl_min_p, self.sl_repeat, self.sl_tokens):
            outer.addWidget(row)

        outer.addWidget(HLine())
        note = QLabel(
            "Sampling is applied per request. Lower temperature for code and "
            "tool calls; raise min-p to cut tails without the repetition cost."
        )
        note.setWordWrap(True)
        note.setFont(theme.ui_font(9))
        note.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        outer.addWidget(note)
        outer.addStretch(1)

        reset = QPushButton("RESET DEFAULTS")
        reset.setProperty("variant", "ghost")
        reset.clicked.connect(self._reset_sampling)
        outer.addWidget(reset)
        return page

    # -------------------------------------------------------------- machine
    def _build_machine(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        outer.addWidget(SectionLabel("Computer control"))
        ctl_row = QHBoxLayout()
        ctl_row.setSpacing(6)
        self.control_combo = QComboBox()
        if features.elevation_enabled():
            self.control_combo.addItems(["OFF", "ASK", "FULL", "DANGEROUS!"])
            self.control_combo.setToolTip(
                "Global agent master switch.\n"
                "OFF        - the agent cannot touch this machine.\n"
                "ASK        - tools marked 'ask' raise an approval dialog.\n"
                "FULL       - full access: the agent runs every tool automatically.\n"
                "DANGEROUS! - FULL plus unrestricted writes outside the workspace,\n"
                "             including system folders (admin mode helps there)."
            )
        else:
            self.control_combo.addItems(["OFF", "ASK", "FULL"])
            self.control_combo.setToolTip(
                "Global agent master switch.\n"
                "OFF  - the agent cannot touch this machine.\n"
                "ASK  - tools marked 'ask' raise an approval dialog.\n"
                "FULL - full access: the agent runs every tool automatically."
            )
        self.control_combo.setFixedWidth(122)
        self.control_combo.setFont(theme.mono(8))
        ctl_row.addWidget(self.control_combo)
        self.control_note = QLabel("")
        self.control_note.setWordWrap(True)
        self.control_note.setFont(theme.ui_font(9))
        self.control_note.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        ctl_row.addWidget(self.control_note, 1)
        outer.addLayout(ctl_row)
        self._last_control_label = "ASK"

        self.admin_section_label = SectionLabel("Administrator mode")
        outer.addWidget(self.admin_section_label)
        admin_row = QHBoxLayout()
        admin_row.setSpacing(6)
        self.admin_badge = Badge("STANDARD", theme.TEXT_MUTE)
        self.admin_btn = QPushButton("RESTART AS ADMIN")
        self.admin_btn.setProperty("variant", "ghost")
        admin_row.addWidget(self.admin_badge)
        admin_row.addWidget(self.admin_btn)
        admin_row.addStretch(1)
        outer.addLayout(admin_row)
        self.admin_note = QLabel("")
        self.admin_note.setWordWrap(True)
        self.admin_note.setFont(theme.ui_font(9))
        self.admin_note.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        outer.addWidget(self.admin_note)
        if not features.elevation_enabled():
            # The retro edition never elevates - drop the block entirely.
            self.admin_section_label.setVisible(False)
            self.admin_badge.setVisible(False)
            self.admin_btn.setVisible(False)
            self.admin_note.setVisible(False)

        outer.addWidget(SectionLabel("Tool policy"))
        self.policy_table = QTableWidget(len(TOOL_NAMES), 2)
        self.policy_table.setHorizontalHeaderLabels(["TOOL", "POLICY"])
        self.policy_table.verticalHeader().setVisible(False)
        self.policy_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.policy_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.policy_table.setShowGrid(False)
        self.policy_table.setFont(theme.mono(8))
        hh = self.policy_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.policy_table.setFixedHeight(len(TOOL_NAMES) * 26 + 26)
        outer.addWidget(self.policy_table)

        outer.addWidget(SectionLabel("Audit log"))
        self.audit = LogView(max_blocks=800)
        outer.addWidget(self.audit, 1)

        row = QHBoxLayout()
        open_ws = QPushButton("OPEN WORKSPACE")
        open_ws.setProperty("variant", "ghost")
        clear_audit = QPushButton("CLEAR")
        clear_audit.setProperty("variant", "ghost")
        row.addWidget(open_ws)
        row.addWidget(clear_audit)
        row.addStretch(1)
        outer.addLayout(row)

        self._open_ws_btn = open_ws
        self._clear_audit_btn = clear_audit
        return page

    # ----------------------------------------------------------------- wire
    def _wire(self) -> None:
        self.reprobe_btn.clicked.connect(self.refresh_profile)
        self.install_btn.clicked.connect(self._install_backend)
        self._open_ws_btn.clicked.connect(self._open_workspace)
        self._clear_audit_btn.clicked.connect(self.audit.clear)
        self.admin_btn.clicked.connect(self._restart_admin)
        self._bridge = LogBridge(self)
        self._bridge.record.connect(self._on_log)
        self.ctx.log.subscribe(self._bridge.record.emit)

        c = self.ctx.config
        self.spin_ctx.setValue(int(c.get("ctx", 4096)))
        self.spin_threads.setValue(int(c.get("threads", 8)))
        self.spin_ngl.setValue(int(c.get("ngl", 0)))
        self.spin_ctx.valueChanged.connect(lambda v: c.set("ctx", v))
        self.spin_threads.valueChanged.connect(lambda v: c.set("threads", v))
        self.spin_ngl.valueChanged.connect(lambda v: c.set("ngl", v))

        self.sl_temp.slider.setValue(int(float(c.get("temp", 0.7)) * 100))
        self.sl_top_p.slider.setValue(int(float(c.get("top_p", 0.9)) * 100))
        self.sl_top_k.slider.setValue(int(c.get("top_k", 40)))
        self.sl_min_p.slider.setValue(int(float(c.get("min_p", 0.05)) * 100))
        self.sl_repeat.slider.setValue(int(float(c.get("repeat_penalty", 1.1)) * 100))
        self.sl_tokens.slider.setValue(int(c.get("max_tokens", 1024)))

        self.sl_temp.changed.connect(lambda v: c.set("temp", round(v, 2)))
        self.sl_top_p.changed.connect(lambda v: c.set("top_p", round(v, 2)))
        self.sl_top_k.changed.connect(lambda v: c.set("top_k", int(v)))
        self.sl_min_p.changed.connect(lambda v: c.set("min_p", round(v, 2)))
        self.sl_repeat.changed.connect(lambda v: c.set("repeat_penalty", round(v, 2)))
        self.sl_tokens.changed.connect(lambda v: c.set("max_tokens", int(v)))

        self._build_control()
        self._build_policy_table()
        self._fill_backends()

    def _build_control(self) -> None:
        current = str(self.ctx.config.get("agent_control") or "ask").lower()
        if current not in ("off", "ask", "auto", "danger"):
            current = "ask"
        if current == "danger" and not features.elevation_enabled():
            current = "auto"
        label = self._label_for(current)
        self.control_combo.blockSignals(True)
        self.control_combo.setCurrentText(label)
        self.control_combo.blockSignals(False)
        self._last_control_label = label
        self.control_combo.currentTextChanged.connect(self._set_control)
        self._update_control_note(current)

    @staticmethod
    def _label_for(mode: str) -> str:
        return {
            "off": "OFF",
            "ask": "ASK",
            "auto": "FULL",
            "danger": "DANGEROUS!",
        }.get(mode, "ASK")

    def _update_control_note(self, mode: str) -> None:
        text = {
            "off": "Agent control is OFF. Nothing runs without you.",
            "ask": "Tools marked 'ask' pause for your approval.",
            "auto": "Full access - the agent can control the machine.",
            "danger": (
                "DANGEROUS! - the agent may write outside the workspace, "
                "including system folders. Protected paths still need "
                "Administrator mode."
            ),
        }.get(mode, "")
        color = theme.DANGER if mode == "danger" else theme.TEXT_MUTE
        self.control_note.setText(text)
        self.control_note.setStyleSheet(f"color:{color};")

    def _set_control(self, label: str) -> None:
        normalized = label.strip().upper()
        mode = {
            "OFF": "off",
            "ASK": "ask",
            "FULL": "auto",
            "DANGEROUS!": "danger",
            "DANGEROUS": "danger",
            "DANGER": "danger",
        }.get(normalized, "")
        if not mode:
            return
        if mode == "danger" and self._last_control_label != "DANGEROUS!":
            answer = QMessageBox.warning(
                self,
                "DANGEROUS! system access",
                "DANGEROUS! lets the agent write, overwrite and delete files "
                "outside the workspace - including Windows and Program Files "
                "when LocalForge is elevated.\n\n"
                "Only enable this when you intend to hand over the machine.\n\n"
                "Enable DANGEROUS! mode?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                self.control_combo.blockSignals(True)
                self.control_combo.setCurrentText(self._last_control_label)
                self.control_combo.blockSignals(False)
                return
        self._last_control_label = self._label_for(mode)
        self.ctx.set_control(mode)
        self._update_control_note(mode)
        self.ctx.log.info("machine", f"computer control: {mode.upper()}")
        self.control_changed.emit(mode)

    def refresh_admin_state(self) -> None:
        elevated = is_admin()
        self.admin_badge.set_state(
            "ELEVATED" if elevated else "STANDARD",
            theme.OK if elevated else theme.TEXT_MUTE,
        )
        self.admin_btn.setEnabled(not elevated)
        if elevated:
            self.admin_note.setText(
                "LocalForge is elevated - every tool already runs with "
                "administrator rights."
            )
        elif self.ctx.tools.admin:
            self.admin_note.setText(
                "Administrator mode is ON. shell_admin asks for UAC consent per "
                "elevated command; the tool policy and master switch still apply."
            )
        else:
            self.admin_note.setText(
                "Standard user. Enable Administrator mode in Settings → Agent "
                "to let the agent run elevated commands."
            )

    def _restart_admin(self) -> None:
        if is_admin():
            QMessageBox.information(
                self, "Administrator",
                "LocalForge is already running as administrator.",
            )
            return
        if restart_as_admin():
            QMessageBox.information(
                self, "Restarting",
                "LocalForge will restart with administrator rights. "
                "Approve the UAC prompt.",
            )
            QApplication.instance().quit()
        else:
            QMessageBox.warning(
                self, "Elevation failed",
                "Could not start an elevated LocalForge instance.",
            )

    def _build_policy_table(self) -> None:
        policy = self.ctx.config.get("tool_policy") or {}
        for row, name in enumerate(TOOL_NAMES):
            item = QTableWidgetItem(name)
            item.setForeground(QColor(theme.TEXT))
            self.policy_table.setItem(row, 0, item)
            combo = QComboBox()
            combo.addItems(["auto", "ask", "deny"])
            current = str(policy.get(name, "ask"))
            combo.setCurrentText(current if current in ("auto", "ask", "deny") else "ask")
            combo.currentTextChanged.connect(
                lambda mode, tool=name: self._set_policy(tool, mode)
            )
            self.policy_table.setCellWidget(row, 1, combo)

    def _set_policy(self, tool: str, mode: str) -> None:
        self.ctx.set_policy(tool, mode)

    def _fill_backends(self) -> None:
        installed = set(self.ctx.runtime.list_backends())
        preferred = self.ctx.preferred_backend()
        self.backend_combo.clear()
        for name in SUPPORTED_BACKENDS:
            label = BACKEND_LABELS.get(name, name.upper())
            suffix = " · installed" if name in installed else " · download"
            self.backend_combo.addItem(label + suffix, name)
        for name in sorted(installed - set(SUPPORTED_BACKENDS)):
            self.backend_combo.addItem(f"{name} · installed", name)
        index = self.backend_combo.findData(preferred)
        if index >= 0:
            self.backend_combo.setCurrentIndex(index)
        self.install_btn.setEnabled(True)

    # --------------------------------------------------------------- actions
    def apply_profile(self, prof) -> None:
        """Push a hardware profile into the widgets (no probing here)."""
        self.profile_version = self.ctx.profile_version
        self.budget.set_profile(prof.fast_budget_gb, prof.max_budget_gb)
        self.budget_note.setText(
            f"FAST = fully GPU-resident ({prof.fast_budget_gb:.1f} GB)   ·   "
            f"HYBRID = CPU offload up to {prof.max_budget_gb:.1f} GB   ·   "
            f"~{prof.ram_bandwidth_gbs:.0f} GB/s effective bandwidth"
        )
        gpu = prof.primary_gpu()
        self.tile_gpu.set(
            f"{gpu.vram_gb:.0f} GB" if gpu else "NONE",
            (gpu.name[:30] if gpu else "CPU only"),
            theme.ACCENT if gpu and gpu.is_discrete else theme.TEXT_DIM,
        )
        self.tile_disk.set(f"{prof.disk_free_gb:.1f} GB", "weights volume")
        self.kv_cpu.set(f"{prof.cpu_name}  ({prof.physical_cores}C/{prof.logical_cores}T)")
        self.kv_gpu.set(
            f"{gpu.name}  ·  {gpu.vendor_label}  ·  {gpu.vram_gb:.1f} GB  ·  "
            f"{gpu.backend.upper()}"
            if gpu else "none detected"
        )
        if gpu:
            extra = []
            if gpu.is_integrated:
                extra.append("integrated GPU")
            if gpu.is_software:
                extra.append("software adapter")
            if gpu.vendor == "oem":
                extra.append("OEM / unknown PCI vendor")
            suffix = f" ({', '.join(extra)})" if extra else ""
            self.gpu_note.setText(
                f"Detected {gpu.vendor_label} GPU{suffix}. Recommended runtime: "
                f"{self.ctx.preferred_backend().upper()}. Install one of CUDA, "
                "ROCm, SYCL, OpenVINO or Vulkan below."
            )
        else:
            self.gpu_note.setText(
                "No hardware GPU detected - the CPU runtime is recommended. "
                "OEM and virtual adapters use Vulkan when available."
            )
        self._fill_backends()

    def refresh_profile(self) -> None:
        """Re-probe the hardware. The probe is slow, so it runs in the
        background - the GUI must not freeze while WMI is being queried."""
        def work():
            return self.ctx.refresh_hardware()

        def done(prof):
            self.apply_profile(prof)

        def failed(err: str):
            self.ctx.log.error("hardware", err)

        run_async(work, done, failed, parent=self)

    def _install_backend(self) -> None:
        backend = self.backend_combo.currentData() or "cpu"
        self.install_btn.setEnabled(False)
        self.install_label.setText(f"installing {backend}…")
        bridge = _ProgressBridge()
        bridge.tick.connect(self._on_install_progress)
        self._bridge = bridge

        def work():
            return str(self.ctx.runtime.install_backend(backend, bridge.tick.emit))

        def done(path: str):
            self.install_bar.setValue(1000)
            self.install_label.setText(f"installed → {path}")
            self.install_btn.setEnabled(True)
            self._fill_backends()
            self.ctx.log.info("runtime", f"backend ready: {path}")

        def failed(err: str):
            self.install_btn.setEnabled(True)
            self.install_label.setText("install failed - see console")
            self.install_label.setStyleSheet(f"color:{theme.DANGER};")
            self.ctx.log.error("runtime", err.splitlines()[0])

        run_async(work, done, failed, parent=self)

    def _on_install_progress(self, message: str, pct: float) -> None:
        self.install_label.setText(f"{message}  {pct:.0f}%")
        self.install_bar.setValue(int(pct * 10))

    def _open_workspace(self) -> None:
        import os
        os.startfile(str(self.ctx.workspace))  # type: ignore[attr-defined]

    def _reset_sampling(self) -> None:
        self.sl_temp.slider.setValue(70)
        self.sl_top_p.slider.setValue(90)
        self.sl_top_k.slider.setValue(40)
        self.sl_min_p.slider.setValue(5)
        self.sl_repeat.slider.setValue(110)
        self.sl_tokens.slider.setValue(1024)

    # ---------------------------------------------------------------- updates
    def update_runtime(self) -> None:
        state = self.ctx.runtime.state
        engine = self.ctx.runtime.name
        if state.loading:
            self.kv_state.set("loading…", theme.WARN)
        elif state.running:
            self.kv_state.set("online", theme.OK)
        else:
            self.kv_state.set("offline", theme.TEXT_MUTE)
        self.kv_backend.set(state.backend or self.ctx.runtime.label)
        if engine == "ollama":
            self.kv_port.set("http://127.0.0.1:11434")
        elif engine == "cmd":
            self.kv_port.set("llama-cli")
        else:
            self.kv_port.set(f"http://127.0.0.1:{state.port}" if state.port else "—")
        model = Path(state.model_path).name if state.model_path else "—"
        self.kv_model.set(model)
        if state.running and state.started_at:
            elapsed = int(state.uptime_s)
            self.kv_uptime.set(f"{elapsed // 60}m {elapsed % 60:02d}s")
        else:
            self.kv_uptime.set("—")

    def update_stats(self, stats: dict) -> None:
        cpu = stats.get("cpu", 0.0)
        self.tile_cpu.set(f"{cpu:.0f}%", f"{self.ctx.profile.logical_cores} threads")
        self.cpu_spark.push(cpu)

        ram_used = stats.get("ram_used_gb", 0.0)
        ram_total = stats.get("ram_total_gb", 1.0)
        pct = stats.get("ram_pct", 0.0)
        self.tile_ram.set(
            f"{ram_used:.1f} GB",
            f"of {ram_total:.1f} GB",
            theme.WARN if pct > 85 else theme.TEXT,
        )
        self.ram_spark.push(pct)
        self.mem_meter.setText(
            f"MEM {pct:4.1f}%   ·   free {ram_total - ram_used:5.1f} GB   ·   "
            f"disk {stats.get('disk_free_gb', 0.0):5.1f} GB"
        )
        self.tile_disk.set(f"{stats.get('disk_free_gb', 0.0):.1f} GB", "free")
        self.update_runtime()

    def _on_log(self, rec: LogRecord) -> None:
        if rec.source in ("agent", "runtime"):
            self.audit.append_record(rec.clock, rec.level, rec.source, rec.message)
