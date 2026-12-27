"""Main window: docked workbench layout, menus, telemetry loop."""

from __future__ import annotations

import base64
import json
import os
import sys
import time

from PySide6.QtCore import QByteArray, QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QDockWidget, QFrame, QHBoxLayout, QLabel, QMainWindow,
    QMessageBox, QPushButton, QSizePolicy, QStatusBar, QVBoxLayout, QWidget,
)

from .. import (
    APP_NAME, APP_TAGLINE, DISPLAY_NAME, SHORTCUT_NAME, VERSION_LABEL, __version__,
)
from ..config import Config, LOGS_DIR
from ..core.hardware import live_stats
from ..core.tools import is_admin, restart_as_admin
from ..logbus import BUS, LogBus
from ..core.hardware import probe
from .. import features
from . import theme
from .context import AppContext, LogBridge
from .crt import install_overlay
from .panels.chat import ChatPanel, normalize_app_engine
from .windrop import install_windows_file_drop, uninstall_windows_file_drop
from .panels.console import ConsolePanel
from .panels.dialogs import CommandPalette, FirstRunTutorial, SettingsDialog
from .panels.explorer import ExplorerPanel
from .panels.inspector import InspectorPanel
from .widgets import Badge, human_bytes


class TopBar(QWidget):
    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(46)
        self.setStyleSheet(
            f"background:{theme.BG1}; border-bottom:1px solid {theme.BORDER};"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 12, 0)
        layout.setSpacing(10)

        mark = QLabel("◤")
        mark.setFont(theme.mono(16, bold=True))
        mark.setStyleSheet(f"color:{theme.ACCENT};")
        layout.addWidget(mark)

        word = QLabel("LOCALFORGE")
        word.setFont(theme.mono(13, bold=True))
        word.setStyleSheet(f"color:{theme.TEXT}; letter-spacing:2px;")
        layout.addWidget(word)

        if features.EDITION_LABEL:
            edition = QLabel(features.EDITION_LABEL)
            edition.setFont(theme.mono(8, bold=True))
            edition.setStyleSheet(
                f"color:{theme.BG0}; background:{theme.ACCENT};"
                "padding:1px 5px; letter-spacing:2px;"
            )
            layout.addWidget(edition)

        tag = QLabel(APP_TAGLINE)
        tag.setFont(theme.mono(7))
        tag.setStyleSheet(f"color:{theme.TEXT_MUTE}; letter-spacing:1.6px;")
        layout.addWidget(tag)
        self.tag = tag

        layout.addSpacing(14)
        self._machine_full = ctx.profile.summary()
        self.machine = QLabel(self._machine_full)
        self.machine.setFont(theme.mono(8))
        self.machine.setStyleSheet(f"color:{theme.TEXT_DIM};")
        self.machine.setMinimumWidth(80)
        self.machine.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.machine, 1)
        layout.addStretch(0)

        self.backend_badge = Badge(ctx.runtime.label, theme.ACCENT)
        layout.addWidget(self.backend_badge)

        self.palette_btn = QPushButton("⌘  COMMAND")
        self.palette_btn.setProperty("variant", "ghost")
        self.palette_btn.setFixedHeight(26)
        layout.addWidget(self.palette_btn)

        ver = QLabel(f"v{VERSION_LABEL}")
        ver.setFont(theme.mono(7))
        ver.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        layout.addWidget(ver)

        self.settings_btn = QPushButton("⚙")
        self.settings_btn.setProperty("variant", "ghost")
        self.settings_btn.setFixedHeight(26)
        self.settings_btn.setFixedWidth(30)
        self.settings_btn.setToolTip(
            "Settings (Ctrl+,)  ·  models, agent, hardware"
        )
        layout.addWidget(self.settings_btn)

    def set_machine(self, text: str) -> None:
        self._machine_full = text
        self._elide()

    def _elide(self) -> None:
        """Trim the hardware summary to whatever the header can show."""
        budget = max(80, self.machine.width() - 4)
        self.machine.setText(
            self.machine.fontMetrics().elidedText(
                self._machine_full, Qt.ElideRight, budget
            )
        )

    def fit(self, width: int) -> None:
        """Adapt the header to the window width."""
        self.tag.setVisible(width >= 1440)
        self._elide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext, log: LogBus | None = None) -> None:
        super().__init__()
        self.ctx = ctx
        self.log = log or BUS
        normalize_app_engine(self.ctx)
        if features.crt_enabled():
            self.setWindowTitle(f"{DISPLAY_NAME}  ·  CRT TERMINAL EDITION")
        else:
            self.setWindowTitle(f"{DISPLAY_NAME}  ·  {APP_TAGLINE.lower()}")
        self.resize(1560, 940)
        self.setMinimumSize(1100, 680)
        # Files can be dropped anywhere on the window, including the side
        # docks and top bar, and always attach to the chat composer.
        self.setAcceptDrops(True)
        self._app = QApplication.instance()
        if self._app is not None:
            # Child widgets such as search boxes and spin boxes accept drops
            # themselves and would paste the file URL as text. Catch local-file
            # drags at application level while they are over this window.
            self._app.installEventFilter(self)

        icon_path = _asset(
            "retro.ico" if features.crt_enabled() else "localforge.ico"
        )
        if icon_path:
            self.setWindowIcon(QIcon(icon_path))

        self._build_topbar()
        self._build_central()
        self._build_docks()
        self._build_menus()
        self._build_status()
        self._wire()
        self._refresh_account_chip()
        self._native_drop = None
        # Elevated Windows processes cannot receive OLE drops from a normal
        # Explorer/Desktop; install the native WM_DROPFILES bridge there.
        QTimer.singleShot(0, self._install_native_file_drop)
        self._crt = install_overlay(self) if features.crt_enabled() else None

        self._restore_layout()
        QTimer.singleShot(0, self._apply_default_widths)
        if bool(self.ctx.config.get("instant_load", True)):
            QTimer.singleShot(0, self.chat.preload_last)
        self._last_stats = time.time()

        self._telemetry = QTimer(self)
        self._telemetry.setInterval(800)
        self._telemetry.timeout.connect(self._tick)
        self._telemetry.start()

        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._tick_clock)
        self._clock.start()

        self.log.info("ui", "LocalForge ready")
        self.log.info("hardware", self.ctx.profile.summary())

    # ------------------------------------------------------------ file drops
    @staticmethod
    def _drop_paths(event) -> list[str]:
        mime = event.mimeData() if hasattr(event, "mimeData") else None
        return ChatPanel._local_file_paths(mime)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop):
            inside = isinstance(obj, QWidget)
            if inside:
                try:
                    inside = obj is self or self.isAncestorOf(obj)
                except Exception:
                    inside = False
            if inside:
                paths = ChatPanel._local_file_paths(
                    event.mimeData() if hasattr(event, "mimeData") else None
                )
                if paths:
                    event.acceptProposedAction()
                    if event.type() == QEvent.Drop:
                        self.chat.attach_files(paths)
                    return True
        return super().eventFilter(obj, event)

    def dragEnterEvent(self, event) -> None:
        if self._drop_paths(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if self._drop_paths(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        paths = self._drop_paths(event)
        if paths:
            event.acceptProposedAction()
            self.chat.attach_files(paths)
        else:
            super().dropEvent(event)

    def _install_native_file_drop(self) -> None:
        force = os.environ.get("LOCALFORGE_NATIVE_DROP", "").strip().lower() in (
            "1", "true", "yes", "on"
        )
        try:
            self._native_drop = install_windows_file_drop(
                self, self.chat.attach_files, force=force
            )
        except Exception:
            self._native_drop = None

    # --------------------------------------------------------------- layout
    def _build_central(self) -> None:
        self.chat = ChatPanel(self.ctx)
        self.setCentralWidget(self.chat)

    def _build_topbar(self) -> None:
        from PySide6.QtWidgets import QToolBar

        toolbar = QToolBar("main-header", self)
        toolbar.setObjectName("MainHeader")
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setStyleSheet(
            f"QToolBar{{border:none;background:{theme.BG1};padding:0;spacing:0;}}"
        )
        self.topbar = TopBar(self.ctx)
        toolbar.addWidget(self.topbar)
        self.addToolBar(Qt.TopToolBarArea, toolbar)
        self._header = toolbar

    def _apply_default_widths(self) -> None:
        width = self.width()
        left = max(330, min(520, int(width * 0.32)))
        right = max(290, min(400, int(width * 0.25)))
        self.resizeDocks(
            [self.explorer_dock, self.inspector_dock], [left, right], Qt.Horizontal
        )
        self.resizeDocks([self.console_dock], [180], Qt.Vertical)

    def _build_docks(self) -> None:
        self.setDockNestingEnabled(True)
        self.setDockOptions(
            QMainWindow.AnimatedDocks | QMainWindow.AllowNestedDocks
            | QMainWindow.AllowTabbedDocks
        )

        self.explorer = ExplorerPanel(self.ctx)
        self.explorer_dock = self._dock(
            "HUB EXPLORER", self.explorer, Qt.LeftDockWidgetArea
        )
        self.explorer_dock.setMinimumWidth(330)

        self.inspector = InspectorPanel(self.ctx)
        self.inspector_dock = self._dock(
            "INSPECTOR", self.inspector, Qt.RightDockWidgetArea
        )
        self.inspector_dock.setMinimumWidth(290)

        self.console = ConsolePanel(self.ctx)
        self.console_dock = self._dock(
            "TELEMETRY", self.console, Qt.BottomDockWidgetArea
        )
        self.console_dock.setMinimumHeight(150)

        self.resizeDocks(
            [self.explorer_dock, self.inspector_dock], [520, 400], Qt.Horizontal
        )
        self.resizeDocks([self.console_dock], [170], Qt.Vertical)

    def _dock(self, title: str, widget: QWidget, area) -> QDockWidget:
        dock = QDockWidget(title, self)
        dock.setObjectName(f"dock-{title.lower().replace(' ', '-')}")
        dock.setWidget(widget)
        dock.setFeatures(
            QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable
        )
        dock.setAllowedAreas(Qt.AllDockWidgetAreas)
        self.addDockWidget(area, dock)
        return dock

    # ---------------------------------------------------------------- menus
    def _build_menus(self) -> None:
        bar = self.menuBar()

        file_menu = bar.addMenu("&File")
        file_menu.addAction(self._action("Settings…", "Ctrl+,", self._open_settings))
        file_menu.addAction(self._action("Open weights folder", "", self._open_weights))
        file_menu.addAction(self._action("Open agent workspace", "", self._open_workspace))
        file_menu.addSeparator()
        file_menu.addAction(self._action("Create Desktop shortcut", "", self._create_desktop_shortcut))
        file_menu.addAction(self._action("Create Start Menu shortcuts", "", self._create_start_shortcuts))
        file_menu.addSeparator()
        file_menu.addAction(self._action("Quit", "Ctrl+Q", self.close))

        view_menu = bar.addMenu("&View")
        for dock in (self.explorer_dock, self.inspector_dock, self.console_dock):
            view_menu.addAction(dock.toggleViewAction())
        view_menu.addSeparator()
        view_menu.addAction(self._action("Hub Explorer", "Ctrl+1", lambda: self._show_explorer_tab(0)))
        view_menu.addAction(self._action("Model Library", "Ctrl+2", lambda: self._show_explorer_tab(1)))
        view_menu.addAction(self._action("Clear chat", "Ctrl+N", self.chat.clear_chat))
        view_menu.addSeparator()
        view_menu.addAction(
            self._action("Full screen", "F11", self._toggle_fullscreen)
        )
        view_menu.addAction(
            self._action("Maximise", "Ctrl+M", self._toggle_maximised)
        )
        view_menu.addSeparator()
        view_menu.addAction(self._action("Reset layout", "", self._reset_layout))
        view_menu.addAction(self._action("Command palette", "Ctrl+K", self._palette))

        runtime_menu = bar.addMenu("&Runtime")
        runtime_menu.addAction(self._action("Load selected model", "Ctrl+L", self.chat.load_model))
        runtime_menu.addAction(self._action("Delete selected model", "Ctrl+Shift+D", self.chat.delete_selected_model))
        runtime_menu.addAction(self._action("Reload model list", "F5", self._reload_models))
        runtime_menu.addAction(self._action("Unload model", "", self.chat.unload_model))
        runtime_menu.addSeparator()
        if features.elevation_enabled():
            runtime_menu.addAction(
                self._action("Restart as administrator", "", self._restart_admin)
            )
            runtime_menu.addSeparator()
        for backend in ("cpu", "cuda", "vulkan", "rocm", "sycl", "openvino"):
            runtime_menu.addAction(
                self._action(
                    f"Install {backend} runtime", "",
                    lambda b=backend: self._install_backend(b),
                )
            )

        help_menu = bar.addMenu("&Help")
        help_menu.addAction(self._action("Copy hardware report", "", self._copy_report))
        help_menu.addAction(self._action("About", "", self._about))

    def _action(self, text: str, shortcut: str, fn) -> QAction:
        action = QAction(text, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(fn)
        return action

    # -------------------------------------------------------------- statusbar
    def _build_status(self) -> None:
        sb = QStatusBar()
        sb.setSizeGripEnabled(False)
        self.setStatusBar(sb)

        self.status_label = QLabel("ready")
        self.status_label.setFont(theme.mono(8))
        self.status_label.setStyleSheet(f"color:{theme.TEXT_DIM};")
        sb.addWidget(self.status_label, 1)

        self.hint_label = QPushButton("⛶  full screen  F11")
        self.hint_label.setFlat(True)
        self.hint_label.setCursor(Qt.PointingHandCursor)
        self.hint_label.setFont(theme.mono(8))
        self.hint_label.setFixedHeight(18)
        self.hint_label.setStyleSheet(
            f"QPushButton{{color:{theme.ACCENT}; background:transparent;"
            f"border:none; border-left:1px solid {theme.BORDER};"
            f"padding:0 10px;}}"
            f"QPushButton:hover{{color:{theme.ACCENT_GLOW};}}"
        )
        self.hint_label.setToolTip(
            "Small window: the workbench type steps down to fit.\n"
            "It is tuned for a maximised window — click here (or F11) for "
            "full screen."
        )
        self.hint_label.clicked.connect(self._toggle_fullscreen)
        self.hint_label.hide()
        sb.addPermanentWidget(self.hint_label)

        self.stat_model = self._status_item("model: none")
        self.stat_mem = self._status_item("mem —")
        self.stat_cpu = self._status_item("cpu —")
        self.stat_tokens = self._status_item("tok —")
        self.stat_clock = self._status_item("--:--:--")
        for w in (self.stat_model, self.stat_mem, self.stat_cpu,
                  self.stat_tokens, self.stat_clock):
            sb.addPermanentWidget(w)

    def _status_item(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setFont(theme.mono(8))
        label.setStyleSheet(f"color:{theme.TEXT_MUTE}; padding:0 8px;")
        return label

    # ------------------------------------------------------------------ wire
    def _wire(self) -> None:
        self.explorer.model_downloaded.connect(self._on_downloaded)
        self.explorer.model_deleted.connect(self._on_model_deleted)
        self.explorer.load_requested.connect(self._on_load_requested)
        self.explorer.status_message.connect(self._set_status)
        self.chat.status_message.connect(self._set_status)
        self.chat.backend_changed.connect(self._on_backend)
        self.chat.model_deleted.connect(self._on_model_deleted)
        self.inspector.control_changed.connect(self._on_control_changed)
        self.topbar.palette_btn.clicked.connect(self._palette)
        self.topbar.settings_btn.clicked.connect(self._open_settings)
        self._bridge = LogBridge(self)
        self._bridge.record.connect(self._on_log)
        self.ctx.log.subscribe(self._bridge.record.emit)
        chip = getattr(self.explorer, "account_chip", None)
        if chip is not None:
            chip.clicked.connect(self._account_menu)

    def _refresh_account_chip(self) -> None:
        chip = getattr(self.explorer, "account_chip", None)
        if chip is None:
            return
        from .. import account as account_mod

        try:
            current = account_mod.load_account()
        except Exception:
            chip.set_profile("Guest profile", "account file unreadable", "?")
            return
        if current is None:
            chip.set_profile(
                f"Guest profile · {account_mod.guest_name()}",
                "sign in with Google or GitHub · optional",
                "G",
            )
            return
        provider = "GitHub" if current.provider == "github" else "Google"
        chip.set_profile(
            current.display_name,
            current.email or f"signed in with {provider}",
            current.display_name,
        )

    def _account_menu(self) -> None:
        """Bottom-left profile menu: settings, theme and model shortcuts."""
        from PySide6.QtWidgets import QMenu

        from .. import account as account_mod

        menu = QMenu(self)
        try:
            current = account_mod.load_account()
        except Exception:
            current = None
        if current is None:
            header = menu.addAction(f"Guest profile · {account_mod.guest_name()}")
            header.setEnabled(False)
            note = menu.addAction("Everything works offline · sign-in is optional")
            note.setEnabled(False)
        else:
            header = menu.addAction(current.display_name)
            header.setEnabled(False)
            provider = "GitHub" if current.provider == "github" else "Google"
            sub = menu.addAction(current.email or f"Signed in with {provider}")
            sub.setEnabled(False)
        menu.addSeparator()

        def add(menu_obj, text: str, fn) -> QAction:
            action = QAction(text, menu_obj)
            action.triggered.connect(fn)
            menu_obj.addAction(action)
            return action

        add(menu, "Settings…", lambda: self._open_settings())
        theme_menu = menu.addMenu("Theme")
        saved = str(self.ctx.config.get("ui_skin") or "auto")
        for value, label in (
            ("auto", "Follow edition"),
            ("workbench", "Workbench (dark)"),
            ("terminal", "Terminal (CRT)"),
        ):
            action = theme_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(saved == value)
            action.triggered.connect(lambda _=False, v=value: self._set_skin(v))
        custom = menu.addMenu("Custom model")
        add(custom, "Cloud / API model…", lambda: self._open_settings("CLOUD"))
        add(custom, "Local models folder…", lambda: self._open_settings("GENERAL"))
        menu.addSeparator()
        add(menu, "Account…", lambda: self._open_settings("ACCOUNT"))

        chip = self.explorer.account_chip
        menu.exec(chip.mapToGlobal(chip.rect().topLeft()))

    def _set_skin(self, skin: str) -> None:
        if skin == str(self.ctx.config.get("ui_skin") or "auto"):
            return
        self.ctx.config.set("ui_skin", skin)
        answer = QMessageBox.question(
            self,
            "Theme",
            "Restart LocalForge now to apply the new theme?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer == QMessageBox.Yes:
            self._relaunch()
        else:
            self._set_status("theme saved · restart LocalForge to apply it")

    def _relaunch(self) -> None:
        from PySide6.QtCore import QProcess

        args: list[str] = []
        if not getattr(sys, "frozen", False):
            root = os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            )
            args = [os.path.join(root, "run.py")]
        QProcess.startDetached(sys.executable, args)
        QApplication.instance().quit()

    # ------------------------------------------------------------------ loop
    def _tick(self) -> None:
        stats = live_stats(self.ctx.config.model_dir)
        self.inspector.update_stats(stats)
        self.stat_mem.setText(f"mem {stats['ram_used_gb']:.1f}G")
        self.stat_cpu.setText(f"cpu {stats['cpu']:.0f}%")
        # The hardware probe lands a moment after start - push it in when it does.
        if self.ctx.profile_version != self.inspector.profile_version:
            self.inspector.apply_profile(self.ctx.profile)
            self.topbar.set_machine(self.ctx.profile.summary())
            self.topbar.backend_badge.set_state(
                self.ctx.runtime.label, theme.ACCENT
            )

    def _tick_clock(self) -> None:
        self.stat_clock.setText(time.strftime("%H:%M:%S"))
        rt = self.ctx.runtime.state
        if rt.running:
            self.stat_model.setText(f"model: {os.path.basename(rt.model_path)[:26]}")
        else:
            self.stat_model.setText("model: none")

    # --------------------------------------------------------------- actions
    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _on_log(self, rec) -> None:
        if rec.level in ("ERROR", "WARN"):
            self.status_label.setStyleSheet(f"color:{theme.DANGER};")
        elif rec.level == "INFO":
            self.status_label.setStyleSheet(f"color:{theme.TEXT_DIM};")

    def _on_downloaded(self, path: str) -> None:
        self.chat.reload_models()
        self.explorer.refresh_library()
        self.inspector.refresh_profile()
        self._set_status(f"installed {os.path.basename(path)}")
        if (
            bool(self.ctx.config.get("instant_load", True))
            and not self.ctx.runtime.running
            and not self.ctx.runtime.state.loading
        ):
            for i in range(self.chat.model_combo.count()):
                if self.chat.model_combo.itemData(i) == path:
                    self.chat.model_combo.setCurrentIndex(i)
                    self.chat.load_model(silent=True)
                    break

    def _on_model_deleted(self) -> None:
        self.chat.reload_models()
        self.explorer.refresh_library()
        self.inspector.refresh_profile()

    def _on_load_requested(self, model_id: str) -> None:
        for i in range(self.chat.model_combo.count()):
            if self.chat.model_combo.itemData(i) == model_id:
                self.chat.model_combo.setCurrentIndex(i)
                self.chat.load_model()
                return

    def _on_backend(self, backend: str) -> None:
        self.topbar.backend_badge.set_state(backend.upper(), theme.ACCENT)

    def _on_control_changed(self, mode: str) -> None:
        """Hand the machine over when the user picks FULL or DANGEROUS."""
        if mode in ("auto", "danger"):
            if not self.chat.agent_btn.isChecked():
                self.chat.agent_btn.setChecked(True)
            if mode == "danger":
                self._set_status(
                    "computer control: DANGEROUS! system files are writable"
                )
            else:
                self._set_status(
                    "computer control: FULL ACCESS - the agent can control the machine"
                )
        elif mode == "off":
            self._set_status("computer control: OFF - the agent cannot act")
        else:
            self._set_status("computer control: ASK - approvals are required")

    def _reload_models(self) -> None:
        self.chat.reload_models()
        self._set_status("model list reloaded")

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

    def _open_settings(self, tab: str = "") -> None:
        if not isinstance(tab, str):
            tab = ""
        dlg = SettingsDialog(self.ctx, self, tab=tab)
        if dlg.exec():
            self.ctx.tools.workspace = self.ctx.config.workspace
            self.ctx.tools.policy = self.ctx.config.get("tool_policy") or {}
            self.ctx.set_admin(bool(self.ctx.config.get("agent_admin", False)))
            self.chat._tools_warm_for = ""
            self.ctx.runtime.llama.set_model_dir(self.ctx.config.model_dir)
            self.chat.reload_models()
            self.explorer.refresh_library()
            self.inspector.refresh_profile()
            self.inspector.refresh_admin_state()
            self.topbar.set_machine(self.ctx.profile.summary())
            self.topbar.backend_badge.set_state(
                self.ctx.preferred_backend().upper(), theme.ACCENT
            )
            self._set_status(
                "settings saved · running as administrator"
                if is_admin() else "settings saved"
            )
        self._refresh_account_chip()

    def _open_weights(self) -> None:
        os.startfile(str(self.ctx.config.model_dir))  # type: ignore[attr-defined]

    def _open_workspace(self) -> None:
        os.startfile(str(self.ctx.workspace))  # type: ignore[attr-defined]

    def _show_explorer_tab(self, index: int) -> None:
        self.explorer_dock.show()
        self.explorer_dock.raise_()
        self.explorer.tabs.setCurrentIndex(index)

    @staticmethod
    def _make_lnk(lnk_path: str, target: str, args: str = "", workdir: str = "", icon: str = "") -> None:
        import subprocess
        ps = (
            "$ws = New-Object -ComObject WScript.Shell; "
            f"$s = $ws.CreateShortcut('{lnk_path.replace(chr(39), chr(39)*2)}'); "
            f"$s.TargetPath = '{target.replace(chr(39), chr(39)*2)}'; "
        )
        if args:
            ps += f"$s.Arguments = '{args.replace(chr(39), chr(39)*2)}'; "
        if workdir:
            ps += f"$s.WorkingDirectory = '{workdir.replace(chr(39), chr(39)*2)}'; "
        if icon:
            ps += f"$s.IconLocation = '{icon.replace(chr(39), chr(39)*2)}'; "
        ps += "$s.Save()"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            check=True,
            creationflags=flags,
        )

    def _shortcut_target(self) -> tuple[str, str, str, str]:
        if getattr(sys, "frozen", False):
            exe = sys.executable
            return exe, "", os.path.dirname(exe), exe
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        run_py = os.path.join(root, "run.py")
        ico = _asset("localforge.ico") or sys.executable
        return sys.executable, f'"{run_py}"', root, ico

    def _create_desktop_shortcut(self) -> None:
        if os.name != "nt":
            return
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        lnk = os.path.join(desktop, f"{SHORTCUT_NAME}.lnk")
        target, args, workdir, icon = self._shortcut_target()
        try:
            self._make_lnk(lnk, target, args, workdir, icon)
            self._set_status(f"created desktop shortcut: {lnk}")
        except Exception as exc:
            QMessageBox.warning(self, "Shortcut failed", str(exc))

    def _create_start_shortcuts(self) -> None:
        if os.name != "nt":
            return
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        sm_dir = os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", SHORTCUT_NAME)
        os.makedirs(sm_dir, exist_ok=True)
        target, args, workdir, icon = self._shortcut_target()
        try:
            self._make_lnk(os.path.join(sm_dir, f"{SHORTCUT_NAME}.lnk"), target, args, workdir, icon)
            self._make_lnk(os.path.join(sm_dir, "Models Folder.lnk"), str(self.ctx.config.model_dir))
            self._make_lnk(os.path.join(sm_dir, "Workspace Folder.lnk"), str(self.ctx.config.workspace))
            self._set_status(f"created Start Menu shortcuts in {sm_dir}")
        except Exception as exc:
            QMessageBox.warning(self, "Shortcut failed", str(exc))

    def _install_backend(self, backend: str) -> None:
        self.inspector.tabs.setCurrentIndex(1)
        index = self.inspector.backend_combo.findData(backend)
        if index >= 0:
            self.inspector.backend_combo.setCurrentIndex(index)
        self.inspector._install_backend()
        self._set_status(f"installing {backend} runtime…")

    def _copy_report(self) -> None:
        prof = self.ctx.profile
        gpu = prof.primary_gpu()
        report = {
            "cpu": prof.cpu_name,
            "cores": f"{prof.physical_cores}C/{prof.logical_cores}T",
            "ram_gb": prof.ram_total_gb,
            "gpu": gpu.name if gpu else None,
            "gpu_vendor": gpu.vendor_label if gpu else None,
            "gpu_backend": gpu.backend if gpu else None,
            "gpu_integrated": gpu.is_integrated if gpu else None,
            "vram_gb": prof.vram_gb,
            "fast_budget_gb": prof.fast_budget_gb,
            "max_budget_gb": prof.max_budget_gb,
            "disk_free_gb": prof.disk_free_gb,
            "backend": self.ctx.preferred_backend(),
            "backend_candidates": prof.backend_candidates(),
            "runtime_installed": self.ctx.runtime.list_backends(),
        }
        QApplication.clipboard().setText(json.dumps(report, indent=2))
        self._set_status("hardware report copied to clipboard")

    def _palette(self) -> None:
        actions = [
            ("Search Hugging Face", "Ctrl+L", lambda: self.explorer.search.setFocus()),
            ("Reload installed models", "F5", self._reload_models),
            ("Clear conversation", "", self.chat.clear_chat),
            ("Toggle agent mode", "", lambda: self.chat.agent_btn.toggle()),
            ("Settings", "Ctrl+,", self._open_settings),
            ("Install CPU runtime", "", lambda: self._install_backend("cpu")),
            ("Install CUDA runtime (NVIDIA)", "", lambda: self._install_backend("cuda")),
            ("Install Vulkan runtime (NVIDIA/AMD/Intel/OEM)", "",
             lambda: self._install_backend("vulkan")),
            ("Install ROCm runtime (AMD)", "", lambda: self._install_backend("rocm")),
            ("Install SYCL runtime (Intel)", "", lambda: self._install_backend("sycl")),
            ("Install OpenVINO runtime (Intel)", "",
             lambda: self._install_backend("openvino")),
            ("Unload model", "", self.chat.unload_model),
            ("Reset layout", "", self._reset_layout),
            ("Copy hardware report", "", self._copy_report),
            ("Open weights folder", "", self._open_weights),
            ("Quit", "Ctrl+Q", self.close),
        ]
        dlg = CommandPalette(actions, self)
        dlg.exec()

    def _reset_layout(self) -> None:
        self.explorer_dock.setFloating(False)
        self.inspector_dock.setFloating(False)
        self.console_dock.setFloating(False)
        self.addDockWidget(Qt.LeftDockWidgetArea, self.explorer_dock)
        self.addDockWidget(Qt.RightDockWidgetArea, self.inspector_dock)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.console_dock)
        self.explorer_dock.show()
        self.inspector_dock.show()
        self.console_dock.show()
        self.resize(1560, 940)
        self._set_status("layout reset")

    def _about(self) -> None:
        if features.crt_enabled():
            body = (
                "Local GGUF inference over llama.cpp with a hardware-aware model "
                "recommender and a gated agent.<br><br>"
                "Retro edition: local models only, no cloud provider, no screen "
                "control, no prompt router."
            )
        else:
            body = (
                "Local GGUF inference over llama.cpp with a hardware-aware model "
                "recommender and a gated machine-control agent."
            )
        QMessageBox.about(
            self,
            f"About {DISPLAY_NAME}",
            f"<b>{DISPLAY_NAME}</b> v{VERSION_LABEL}<br>{APP_TAGLINE}<br><br>"
            f"{body}<br><br>"
            f"<span style='color:{theme.TEXT_MUTE}'>runtime dir: "
            f"{self.ctx.runtime.backend_dir('cpu').parent}</span>",
        )

    # ---------------------------------------------------------------- layout io
    def _restore_layout(self) -> None:
        geo = self.ctx.config.get("layout_geometry") or ""
        state = self.ctx.config.get("layout_state") or ""
        try:
            if geo:
                self.restoreGeometry(QByteArray(base64.b64decode(geo)))
            if state:
                self.restoreState(QByteArray(base64.b64decode(state)))
        except Exception:
            pass

    # ------------------------------------------------------------- presentation
    def present(self, *, show_tutorial: bool = True) -> None:
        """First run opens maximised; later runs honour the saved geometry."""
        if self.ctx.config.get("layout_geometry"):
            self.show()
        else:
            self.showMaximized()
        self._sync_text_scale()
        if show_tutorial and not self.ctx.config.get(
            "first_run_tutorial_completed", False
        ):
            QTimer.singleShot(0, self._show_first_run_tutorial)

    def _show_first_run_tutorial(self) -> None:
        if FirstRunTutorial(self).exec():
            self.ctx.config.set("first_run_tutorial_completed", True)

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showMaximized()
        else:
            self.showFullScreen()
        self._sync_text_scale()

    def _toggle_maximised(self) -> None:
        if self.isFullScreen():
            self.showMaximized()
        elif self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._sync_text_scale()

    def _sync_text_scale(self) -> None:
        """Step the UI type down as the window gets smaller."""
        if getattr(self, "_scale_busy", False):
            return
        if not hasattr(self, "topbar"):
            return
        width = self.width()
        want = theme.scale_for_width(
            width, self.isMaximized(), self.isFullScreen()
        )
        self.topbar.fit(width)
        self._sync_narrow_hint(width)
        app = QApplication.instance()
        if app is None:
            return
        self._scale_busy = True
        try:
            if theme.set_scale(app, want):
                self.log.debug("ui", f"text scale {want:.2f} @ {width}px")
                self._apply_default_widths()
        finally:
            self._scale_busy = False

    def _sync_narrow_hint(self, width: int) -> None:
        """Recommend full screen when the workbench is squeezed."""
        hint = getattr(self, "hint_label", None)
        if hint is None:
            return
        hint.setVisible(width < 1400)
        self.stat_mem.setVisible(width >= 1180)
        self.stat_cpu.setVisible(width >= 1280)
        self.stat_tokens.setVisible(width >= 1480)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_text_scale()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            self._sync_text_scale()

    def closeEvent(self, event) -> None:
        try:
            uninstall_windows_file_drop(getattr(self, "_native_drop", None))
            self._native_drop = None
        except Exception:
            pass
        try:
            app = getattr(self, "_app", None)
            if app is not None:
                app.removeEventFilter(self)
                self._app = None
        except Exception:
            pass
        try:
            self.ctx.config.set(
                "layout_geometry",
                base64.b64encode(bytes(self.saveGeometry())).decode("ascii"),
                save=False,
            )
            self.ctx.config.set(
                "layout_state",
                base64.b64encode(bytes(self.saveState())).decode("ascii"),
                save=False,
            )
            self.ctx.config.save()
        except Exception:
            pass
        self.ctx.runtime.stop()
        super().closeEvent(event)


def _asset(name: str) -> str:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for base in (here, os.path.dirname(here)):
        path = os.path.join(base, "assets", name)
        if os.path.exists(path):
            return path
    return ""
