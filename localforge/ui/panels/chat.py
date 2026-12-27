"""Chat workbench: streaming transcript, model control, agent loop."""

from __future__ import annotations

import html
import json
import os
import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QTextCharFormat, QTextCursor,
)
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QMessageBox, QPlainTextEdit, QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

from .. import theme
from ..context import AppContext, run_async
from ..widgets import Badge, FlowLayout, SectionLabel, human_bytes
from .dialogs import ApprovalDialog, SettingsDialog
from ... import features
from ...core.attachments import DEFAULT_ATTACHMENT_PROMPT, format_attachments
from ...core.router import Decision, build_payload, classify, system_hint
from ...trace import mark as _mark

ROLE_STYLE = {
    "user": ("YOU", theme.INFO),
    "assistant": ("MODEL", theme.ACCENT),
    "tool": ("TOOL", theme.WARN),
    "system": ("SYSTEM", theme.PURPLE),
    "error": ("ERROR", theme.DANGER),
}

# Tells the model what it may actually do. Without it a small model tends to
# answer "I have opened the file" instead of calling the tool.
_AGENT_BRIEF = (
    "You can control this Windows machine through tools: shell (PowerShell), "
)
if features.elevation_enabled():
    _AGENT_BRIEF += (
        "shell_admin (elevated PowerShell, only when Administrator mode is on), "
    )
_AGENT_BRIEF += (
    "read_file, write_file, list_dir, system_info, http_get and python_eval. "
)
if features.screen_tools_enabled():
    _AGENT_BRIEF += (
        "screen_info, screen_list_windows, screen_focus_window, "
        "screen_move_window, screen_screenshot, screen_mouse (move, click, drag, "
        "scroll), screen_keyboard (type text, press combos like ctrl+c) and "
        "screen_clipboard (read or write). "
    )
_AGENT_BRIEF += (
    "When the user asks for an action on this machine, call the "
    "matching tool instead of describing what you would do, and never claim an "
    "action happened unless a tool returned it. "
    "Start GUI apps with Start-Process (Start-Process notepad), otherwise the "
    "shell waits for the window to close."
)
if features.screen_tools_enabled():
    _AGENT_BRIEF += (
        " Before typing into an app, focus its window with screen_focus_window."
    )

AGENT_BRIEF = _AGENT_BRIEF

APP_ENGINE_LABELS = {"localforge": "LOCALFORGE"}
if features.cloud_enabled():
    APP_ENGINE_LABELS["cloud"] = "CLOUD"


def normalize_app_engine(ctx: AppContext) -> str:
    """Keep the desktop app on engines exposed by its selector."""
    if ctx.runtime.name not in APP_ENGINE_LABELS:
        if not ctx.select_engine("localforge"):
            raise RuntimeError("the LOCALFORGE engine is not available")
    return ctx.runtime.name


def render_markdown_lite(text: str) -> str:
    """Minimal, safe markdown: fenced code, inline code, bold, line breaks."""
    out: list[str] = []
    in_code = False
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            if in_code:
                out.append(
                    f'<div style="background:{theme.BG2}; color:{theme.TEXT_DIM}; '
                    f'border-left:2px solid {theme.ACCENT_DIM}; padding:6px 8px; '
                    f'margin:4px 0;">'
                )
            else:
                out.append("</div>")
            continue
        escaped = html.escape(line)
        if in_code:
            out.append(
                f'<div style="font-family:Consolas,monospace; color:{theme.TEXT}; '
                f'white-space:pre-wrap;">{escaped or "&nbsp;"}</div>'
            )
        else:
            escaped = _inline_md(escaped)
            out.append(
                f'<div style="line-height:150%; color:{theme.TEXT};">{escaped or "&nbsp;"}</div>'
            )
    return "".join(out)


def _inline_md(text: str) -> str:
    import re
    text = re.sub(r"\*\*(.+?)\*\*", rf'<b style="color:{theme.TEXT}">\1</b>', text)
    text = re.sub(
        r"`([^`]+)`",
        rf'<span style="background:{theme.BG2};color:{theme.ACCENT_GLOW};'
        rf'font-family:Consolas,monospace;"> \1 </span>',
        text,
    )
    return text


class TranscriptView(QTextEdit):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(theme.ui_font(10))
        self.setStyleSheet(
            f"background:{theme.BG1}; border:1px solid {theme.BORDER};"
            f"padding:10px; color:{theme.TEXT};"
        )
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._body_pos = 0
        self._streaming = False
        self._last_len = 0

    # ---------------------------------------------------------------- blocks
    def start_block(self, role: str, meta: str = "") -> None:
        label, color = ROLE_STYLE.get(role, ("?", theme.TEXT))
        self._in_reasoning = False
        cur = self.textCursor()
        cur.movePosition(QTextCursor.End)
        if not self.document().isEmpty():
            cur.insertBlock()
            cur.insertBlock()

        fmt = QTextCharFormat()
        fmt.setFont(theme.mono(8, bold=True))
        fmt.setForeground(QColor(color))
        cur.insertText(f"{label}", fmt)

        if meta:
            meta_fmt = QTextCharFormat()
            meta_fmt.setFont(theme.mono(8))
            meta_fmt.setForeground(QColor(theme.TEXT_MUTE))
            cur.insertText(f"  ·  {meta}", meta_fmt)

        cur.insertBlock()
        body_fmt = QTextCharFormat()
        body_fmt.setFont(theme.ui_font(10))
        body_fmt.setForeground(QColor(theme.TEXT))
        cur.setCharFormat(body_fmt)
        self._body_pos = cur.position()
        self._streaming = True
        self._last_len = 0
        self.setTextCursor(cur)
        self.ensureCursorVisible()

    def stream_text(self, text: str) -> None:
        if not self._streaming:
            self.start_block("assistant")
        cur = self.textCursor()
        cur.movePosition(QTextCursor.End)
        fmt = QTextCharFormat()
        fmt.setFont(theme.ui_font(10))
        fmt.setForeground(QColor(theme.TEXT))
        cur.setCharFormat(fmt)
        cur.insertText(text)
        self._last_len += len(text)
        self.setTextCursor(cur)
        self.ensureCursorVisible()

    def finalize_block(self, text: str, reasoning: str = "") -> None:
        cur = QTextCursor(self.document())
        cur.setPosition(self._body_pos)
        cur.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        cur.removeSelectedText()
        cur.setCharFormat(QTextCharFormat())
        if reasoning.strip():
            escaped = html.escape(reasoning).replace("\n", "<br>")
            cur.insertHtml(
                f'<div style="color:#6C7F8C; background:#0B1015; '
                f'border-left:2px solid {theme.BORDER_HI}; padding:6px 9px; '
                f'margin:2px 0 8px 0;">'
                f'<span style="color:{theme.WARN}; font-weight:700; '
                f'font-family:Consolas,monospace; font-size:8pt;">∴ REASONING</span>'
                f'<br><span style="font-size:9pt;">{escaped}</span></div>'
            )
        cur.insertHtml(render_markdown_lite(text))
        self._streaming = False
        self._in_reasoning = False
        self.ensureCursorVisible()

    # ------------------------------------------------------------- reasoning
    def begin_reasoning(self) -> None:
        cur = self.textCursor()
        cur.movePosition(QTextCursor.End)
        cur.insertBlock()
        fmt = QTextCharFormat()
        fmt.setFont(theme.mono(7, bold=True))
        fmt.setForeground(QColor(theme.WARN))
        cur.insertText("∴ REASONING", fmt)
        cur.insertBlock()
        self._in_reasoning = True
        self.setTextCursor(cur)

    def stream_thinking(self, text: str) -> None:
        cur = self.textCursor()
        cur.movePosition(QTextCursor.End)
        fmt = QTextCharFormat()
        font = theme.ui_font(9)
        font.setItalic(True)
        fmt.setFont(font)
        fmt.setForeground(QColor("#6C7F8C"))
        cur.setCharFormat(fmt)
        cur.insertText(text)
        self.setTextCursor(cur)
        self.ensureCursorVisible()

    def end_reasoning(self) -> None:
        if not getattr(self, "_in_reasoning", False):
            return
        cur = self.textCursor()
        cur.movePosition(QTextCursor.End)
        cur.insertBlock()
        self._in_reasoning = False
        self.setTextCursor(cur)

    def add_block(self, role: str, text: str, meta: str = "") -> None:
        self.start_block(role, meta)
        self.finalize_block(text)

    def add_tool(self, name: str, output: str, ok: bool = True, elapsed: float = 0.0) -> None:
        color = theme.OK if ok else theme.DANGER
        cur = self.textCursor()
        cur.movePosition(QTextCursor.End)
        cur.insertBlock()
        cur.insertBlock()
        fmt = QTextCharFormat()
        fmt.setFont(theme.mono(8, bold=True))
        fmt.setForeground(QColor(theme.WARN))
        cur.insertText(f"▸ {name}", fmt)
        info = QTextCharFormat()
        info.setFont(theme.mono(7))
        info.setForeground(QColor(theme.TEXT_MUTE))
        cur.insertText(f"   {elapsed:.2f}s  {'ok' if ok else 'failed'}", info)
        cur.insertBlock()
        body = QTextCharFormat()
        body.setFont(theme.mono(8))
        body.setForeground(QColor(color if not ok else theme.TEXT_DIM))
        snippet = output if len(output) <= 1600 else output[:1600] + " …"
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.setCharFormat(body)
        cursor.insertText(snippet)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def clear_transcript(self) -> None:
        self.clear()
        self._streaming = False


class ChatWorker(QObject):
    delta = Signal(str)
    thinking = Signal(str)
    tool_call = Signal(dict)
    tool_result = Signal(dict)
    step = Signal(dict)
    finished = Signal(dict)
    failed = Signal(str)

    def __init__(self, ctx: AppContext, messages: list[dict], sampling: dict,
                 use_tools: bool, extra: dict | None = None,
                 cancel: threading.Event | None = None, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.messages = messages
        self.sampling = sampling
        self.use_tools = use_tools
        self.extra = extra or {}
        self.cancel = cancel

    def run(self) -> None:
        try:
            result = self.ctx.agent.run(
                self.messages,
                sampling=self.sampling,
                enable_tools=self.use_tools,
                extra=self.extra,
                on_event=self._on_event,
                cancel=self.cancel,
            )
            self.finished.emit(result)
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")

    def _on_event(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "delta":
            self.delta.emit(event.get("text", ""))
        elif kind == "thinking":
            self.thinking.emit(event.get("text", ""))
        elif kind == "tool_call":
            self.tool_call.emit(event)
        elif kind == "tool_result":
            self.tool_result.emit(event)
        elif kind == "step":
            self.step.emit(event)
        elif kind == "error":
            self.failed.emit(event.get("error", "unknown error"))


class ChatPanel(QWidget):
    approval_needed = Signal(str, object)
    backend_changed = Signal(str)
    model_deleted = Signal()
    status_message = Signal(str)

    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.history: list[dict] = []
        self._worker: ChatWorker | None = None
        self._thread: threading.Thread | None = None
        self._busy = False
        self._cancel_event = threading.Event()
        self._stream_text = ""
        self._reasoning_text = ""
        self._reasoning_open = False
        self._show_reasoning_turn = False
        self._token_count = 0
        self._start_time = 0.0
        self._approval_event = threading.Event()
        self._approval_value = False
        self._pending_steps = 0
        self._pending_text = ""
        self._pending_attachments: list[str] = []
        self._attachments: list[str] = []
        self._attachment_widgets: list[QPushButton] = []
        self._attachment_dir = os.path.expanduser("~")
        self._ollama_model_signature: tuple[tuple[str, float], ...] = ()
        self._ollama_refresh_pending = False
        self.setAcceptDrops(True)

        self._build()
        self._wire()
        # Restore the agent toggle; full/dangerous access implies the agent is on.
        if bool(self.ctx.config.get("agent_enabled", False)) or \
                self.ctx.tools.control in ("auto", "danger"):
            self.agent_btn.setChecked(True)
        self.reload_models()
        self.approval_needed.connect(self._show_approval)
        self.ctx.tools.approver = self._ask_approval
        self._ollama_model_poll = QTimer(self)
        self._ollama_model_poll.setInterval(5000)
        self._ollama_model_poll.timeout.connect(self._sync_ollama_models)
        self._ollama_model_poll.start()
        if self.ctx.runtime.name == "ollama":
            self._sync_ollama_models()

    # ------------------------------------------------------------------ ui
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 6)
        root.setSpacing(6)

        bar = FlowLayout(h_spacing=5, v_spacing=5)
        bar_host = QWidget()
        bar_host.setLayout(bar)
        policy = bar_host.sizePolicy()
        policy.setHeightForWidth(True)
        bar_host.setSizePolicy(policy)
        bar.setContentsMargins(0, 0, 0, 0)
        self.engine_combo = QComboBox()
        self.engine_combo.addItems(list(APP_ENGINE_LABELS.values()))
        self.engine_combo.setToolTip(
            "Which engine runs the model.\n"
            "LOCALFORGE - llama-server over HTTP (fastest)"
        )
        self.engine_combo.setFixedWidth(104)
        self.engine_combo.setFont(theme.mono(8))
        self.engine_combo.setCurrentText(
            APP_ENGINE_LABELS[self.ctx.runtime.name]
        )
        self.model_combo = QComboBox()
        self.model_combo.setFont(theme.mono(8))
        self.model_combo.setMinimumWidth(170)
        self.model_combo.setMinimumContentsLength(14)
        self.model_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.model_combo.setProperty("flowStretch", True)
        self.model_combo.setToolTip("installed GGUF weights")

        self.load_btn = QPushButton("LOAD")
        self.load_btn.setProperty("variant", "primary")
        self.auto_btn = QPushButton("AUTO")
        self.auto_btn.setProperty("variant", "ghost")
        self.auto_btn.setToolTip(
            "Pick the model that best fits this machine, download it and start it")
        self.unload_btn = QPushButton("STOP")
        self.unload_btn.setProperty("variant", "ghost")
        self.del_model_btn = QPushButton("DEL")
        self.del_model_btn.setProperty("variant", "danger")
        self.del_model_btn.setToolTip("Delete the selected installed model")
        self.agent_btn = QPushButton("AGENT")
        self.agent_btn.setCheckable(True)
        self.agent_btn.setToolTip(
            "enable machine-control tool calls.\n"
            "Short commands can act on the fast path; longer ones think first.\n"
            "Computer control on the MACHINE panel decides whether they run: "
            "OFF blocks them, ASK asks, FULL runs everything, "
            "DANGEROUS! also writes outside the workspace.\n"
            "Administrator mode (Settings → Agent) adds elevated shell_admin."
        )
        self.clear_btn = QPushButton("CLEAR")
        self.clear_btn.setProperty("variant", "ghost")
        self.settings_btn = QPushButton("⚙")
        self.settings_btn.setProperty("variant", "ghost")
        self.settings_btn.setFixedWidth(30)

        self.state_badge = Badge("NO MODEL", theme.TEXT_MUTE)
        self.route_badge = None
        self.route_combo = None
        if features.router_enabled():
            self.route_badge = Badge("AUTO", theme.TEXT_MUTE)
            self.route_badge.setToolTip("prompt router: auto / fast / think")
            self.route_combo = QComboBox()
            self.route_combo.addItems(["AUTO", "FAST", "THINK"])
            self.route_combo.setToolTip(
                "AUTO  - short prompts answer instantly, long prompts think\n"
                "FAST  - always answer directly (reasoning off)\n"
                "THINK - enable the model's reasoning, then answer"
            )
            self.route_combo.setFixedWidth(78)
            self.route_combo.setFont(theme.mono(8))
            current_route = str(self.ctx.config.get("routing") or "auto").upper()
            self.route_combo.setCurrentText(
                current_route if current_route in ("AUTO", "FAST", "THINK") else "AUTO"
            )

        bar.addWidget(self.engine_combo)
        bar.addWidget(self.model_combo)
        if self.route_combo is not None:
            bar.addWidget(self.route_combo)
        if self.route_badge is not None:
            bar.addWidget(self.route_badge)
        bar.addWidget(self.state_badge)
        bar.addWidget(self.load_btn)
        bar.addWidget(self.auto_btn)
        bar.addWidget(self.unload_btn)
        bar.addWidget(self.del_model_btn)
        bar.addWidget(self.agent_btn)
        bar.addWidget(self.clear_btn)
        bar.addWidget(self.settings_btn)
        root.addWidget(bar_host)

        self.transcript = TranscriptView()
        root.addWidget(self.transcript, 1)

        self.stats = QLabel("0 tok  ·  0.0 tok/s  ·  ctx 4096")
        self.stats.setFont(theme.mono(7))
        self.stats.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        root.addWidget(self.stats)

        # Attachment strip: ATTACH opens the picker with no type filter; every
        # selected file becomes a removable chip above the composer.
        self.attach_bar = QWidget()
        attach_layout = FlowLayout(h_spacing=5, v_spacing=5)
        attach_layout.setContentsMargins(0, 0, 0, 0)
        self.attach_bar.setLayout(attach_layout)
        attach_policy = self.attach_bar.sizePolicy()
        attach_policy.setHeightForWidth(True)
        self.attach_bar.setSizePolicy(attach_policy)
        self.attach_layout = attach_layout
        self.attach_btn = QPushButton("ATTACH")
        self.attach_btn.setProperty("variant", "ghost")
        self.attach_btn.setFont(theme.mono(8))
        self.attach_btn.setFixedHeight(26)
        self.attach_btn.setToolTip(
            "Attach any file - every extension and MIME type is accepted, "
            "including .exe, .dll, archives, binaries and non-executable files.\n"
            "Attached files are sent with your next message.\n"
            "You can also drag and drop files onto the chat or composer."
        )
        attach_layout.addWidget(self.attach_btn)
        root.addWidget(self.attach_bar)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText(
            "Ask the local model…   Enter to send   ·   Shift+Enter for a new line"
            "   ·   /agent to toggle tools"
        )
        self.input.setFont(theme.ui_font(10))
        self.input.setFixedHeight(74)
        self.send_btn = QPushButton("SEND  ⏎")
        self.send_btn.setProperty("variant", "primary")
        self.send_btn.setFixedWidth(96)
        self.send_btn.setMinimumHeight(74)
        footer.addWidget(self.input, 1)
        footer.addWidget(self.send_btn)
        root.addLayout(footer)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not hasattr(self, "input"):
            return
        narrow = self.width() < 560
        self._refresh_send_button()
        self.input.setPlaceholderText(
            "Ask the local model…   Enter to send   ·   Shift+Enter = new line"
            if narrow else
            "Ask the local model…   Enter to send   ·   Shift+Enter for a new line"
            "   ·   /agent to toggle tools"
        )

    def _wire(self) -> None:
        self.send_btn.clicked.connect(self._send_or_stop)
        self.attach_btn.clicked.connect(self.choose_attachments)
        # Drag events land on the text-editor viewports, not on the outer
        # QPlainTextEdit/QTextEdit widgets, so filter every layer. Without this
        # a file dropped on the composer was inserted as a file:// URL instead
        # of becoming an attachment.
        drop_targets = [self.input, self.input.viewport()]
        if self.transcript is not None:
            drop_targets.extend([self.transcript, self.transcript.viewport()])
        self._drop_widgets = tuple(w for w in drop_targets if w is not None)
        for target in self._drop_widgets:
            target.installEventFilter(self)
        self.load_btn.clicked.connect(self.load_model)
        self.auto_btn.clicked.connect(self.auto_install)
        self.unload_btn.clicked.connect(self.unload_model)
        self.del_model_btn.clicked.connect(self.delete_selected_model)
        self.clear_btn.clicked.connect(self.clear_chat)
        self.settings_btn.clicked.connect(self.open_settings)
        self.agent_btn.toggled.connect(self._toggle_agent)
        self.model_combo.currentIndexChanged.connect(self._model_picked)
        self.engine_combo.currentTextChanged.connect(self._set_engine)
        if self.route_combo is not None:
            self.route_combo.currentTextChanged.connect(self._set_route)

    def _set_engine(self, label: str) -> None:
        """Switch the engine and reload its model list."""
        name = label.strip().lower()
        if name == "cloud" and features.cloud_enabled():
            QMessageBox.warning(
                self,
                "Cloud engine · Beta",
                "Cloud inference is in beta. LocalForge can connect to third-party "
                "providers that implement the OpenAI-compatible chat API; it does "
                "not default to OpenAI. Provider availability, streaming, privacy, "
                "and billing depend on the service you configure. Set its API URL "
                "and model in Settings → Cloud; pasting the API key there detects "
                "the provider from the key format (sk-or- is OpenRouter). An API "
                "key is optional only when your provider allows unauthenticated "
                "access.",
            )
        if not self.ctx.select_engine(name):
            self.status_message.emit(f"engine '{name}' is not available")
            return
        self.ctx.runtime.stop()
        self.state_badge.set_state("NO MODEL", theme.TEXT_MUTE)
        self.reload_models()
        if name == "cloud" and features.cloud_enabled() and not (
            self.ctx.config.get("cloud_base_url")
            and self.ctx.config.get("cloud_model")
        ):
            self.status_message.emit(
                "Cloud beta selected - configure a compatible API URL and model in Settings"
            )
        else:
            self.status_message.emit(f"engine: {label.strip().upper()}")
        if name == "ollama":
            self._sync_ollama_models()

    def _set_route(self, label: str) -> None:
        mode = label.strip().lower()
        if mode not in ("auto", "fast", "think"):
            return
        self.ctx.config.set("routing", mode)
        self.status_message.emit(
            "router: auto - short prompts answer directly, long prompts think"
            if mode == "auto" else f"router pinned to {mode}"
        )

    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent
        is_drop_target = (
            obj is self.input
            or obj is getattr(self, "transcript", None)
            or obj in getattr(self, "_drop_widgets", ())
        )
        if is_drop_target and \
                event.type() in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop):
            mime = event.mimeData() if hasattr(event, "mimeData") else None
            paths = self._local_file_paths(mime)
            if paths:
                event.acceptProposedAction()
                if event.type() == QEvent.Drop:
                    self.attach_files(paths)
                return True
        if obj is self.input and event.type() == QEvent.KeyPress:
            if event.key() == Qt.Key_Escape and self._busy:
                # Esc aborts a running reply, same as clicking STOP.
                self.stop_generation()
                return True
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                mods = event.modifiers()
                if mods & Qt.ShiftModifier:
                    # Shift+Enter -> break the line, never send.
                    return super().eventFilter(obj, event)
                # Enter (or Ctrl+Enter) -> send.
                self.send()
                return True
        return super().eventFilter(obj, event)

    # -------------------------------------------------------------- models
    def reload_models(self, *, models=None, preserve_selection: bool = False) -> None:
        engine = self.ctx.runtime.name
        selected = self.model_combo.currentData() if preserve_selection else None
        if models is None:
            models = self.ctx.installed_models()
        if engine == "ollama":
            self._ollama_model_signature = tuple(
                (entry.id, entry.size_gb) for entry in models
            )
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        if not models:
            hint = {
                "localforge": "no weights installed - press AUTO-INSTALL",
                "cmd": "no GGUF weights found",
                "ollama": "no ollama models - pull one in Hub Explorer",
            }.get(engine, "no models")
            self.model_combo.addItem(hint, None)
            self.model_combo.setEnabled(False)
        else:
            self.model_combo.setEnabled(True)
            for entry in models:
                size = entry.size_gb
                label = f"{entry.name}"
                if size > 0:
                    label += f"   [{size:.1f} GB]"
                self.model_combo.addItem(label, entry.id)
            if selected:
                for index in range(self.model_combo.count()):
                    if self.model_combo.itemData(index) == selected:
                        self.model_combo.setCurrentIndex(index)
                        break
        self.model_combo.blockSignals(False)
        self.auto_btn.setEnabled(engine == "localforge")
        self.del_model_btn.setEnabled(
            self.model_combo.currentData() is not None and engine != "cloud"
        )
        self._update_state()

    def _sync_ollama_models(self) -> None:
        if self.ctx.runtime.name != "ollama" or self._ollama_refresh_pending:
            return
        ollama = getattr(self.ctx.runtime, "_engines", {}).get("ollama")
        if ollama is None or not ollama.is_installed():
            return
        self._ollama_refresh_pending = True

        def work():
            ollama.ensure_service()
            return ollama.list_models()

        def done(models):
            self._ollama_refresh_pending = False
            signature = tuple((entry.id, entry.size_gb) for entry in models)
            if signature != self._ollama_model_signature:
                self.reload_models(models=models, preserve_selection=True)

        def failed(error: str):
            self._ollama_refresh_pending = False
            self.ctx.log.error("ollama", error.splitlines()[0])
            self.status_message.emit("could not refresh Ollama models - see console")

        run_async(work, done, failed, parent=self)

    def _model_picked(self, _index: int) -> None:
        self._update_state()

    def _update_state(self) -> None:
        rt = self.ctx.runtime
        if rt.state.loading:
            self.state_badge.set_state("LOADING", theme.WARN)
            self.load_btn.setEnabled(False)
        elif rt.running:
            self.state_badge.set_state("ONLINE", theme.OK)
            self.load_btn.setEnabled(False)
            self.unload_btn.setEnabled(True)
        else:
            self.state_badge.set_state("NO MODEL", theme.TEXT_MUTE)
            self.load_btn.setEnabled(self.model_combo.currentData() is not None)
            self.unload_btn.setEnabled(False)
        if hasattr(self, "del_model_btn"):
            self.del_model_btn.setEnabled(
                self.model_combo.currentData() is not None
                and self.ctx.runtime.name != "cloud"
            )
        backend = self.ctx.runtime.label
        self.state_badge.setToolTip(f"engine: {backend}")

    def load_model(self, _checked: bool = False, silent: bool = False) -> None:
        data = self.model_combo.currentData()
        if not data:
            return
        path = data
        engine = self.ctx.runtime.name
        _mark(f"load_model({os.path.basename(str(path))})")
        if self.ctx.runtime.running and self.ctx.runtime.state.model_path == path:
            self._update_state()
            return
        self.load_btn.setEnabled(False)
        self.load_btn.setText("LOADING…")
        self.state_badge.set_state("LOADING", theme.WARN)
        label = os.path.basename(path) if os.path.sep in str(path) else str(path)
        self.status_message.emit(
            f"warming {label}…" if silent else f"loading {label}…"
        )
        self.ctx.log.info("chat", f"loading model {path} on {engine}")

        def work():
            # Wait for the background hardware probe off the GUI thread so the
            # UI never stalls on startup or load.
            if engine == "localforge" and str(self.ctx.config.get("backend") or "auto") == "auto":
                self.ctx.wait_for_profile(5.0)
            backend = self.ctx.preferred_backend() if engine == "localforge" else engine
            _mark("runtime.start begin")
            self.ctx.runtime.start(
                path,
                backend=backend,
                ctx=int(self.ctx.config.get("ctx", 4096)),
                threads=int(self.ctx.config.get("threads", 8)),
                ngl=int(self.ctx.config.get("ngl", 0)),
                port=int(self.ctx.config.get("port", 8731)),
            )
            _mark("runtime.start done")
            return backend

        def _warmup_bg(model_path: str) -> None:
            if getattr(self.ctx.runtime.state, "attached", False):
                return
            system_prompt = str(self.ctx.config.get("system_prompt") or "")
            try:
                self.ctx.runtime.warmup(
                    system_prompt=system_prompt,
                    template_kwargs={"enable_thinking": False},
                )
            except Exception:
                pass
            try:
                self.ctx.runtime.warmup(
                    system_prompt=system_prompt,
                    template_kwargs={"enable_thinking": True},
                )
            except Exception:
                pass
            self._tools_warm_for = ""
            if self.agent_btn.isChecked():
                try:
                    self.ctx.runtime.warmup(
                        tools=self.ctx.tools.specs(), system_prompt=system_prompt
                    )
                    self._tools_warm_for = str(model_path)
                except Exception:
                    pass
            _mark("warmup done")

        def done(b):
            self.load_btn.setText("LOAD")
            self.ctx.config.set(self._last_model_key(), str(path))
            self.state_badge.set_state("ONLINE", theme.OK)
            self.backend_changed.emit(b)
            load_s = getattr(self.ctx.runtime.state, "load_s", 0.0)
            self.status_message.emit(f"model online ({b}) · ready in {load_s:.1f}s")
            self._update_state()
            pending = self._pending_text
            pending_attachments = getattr(self, "_pending_attachments", [])
            self._pending_text = ""
            self._pending_attachments = []
            if pending or pending_attachments:
                if pending:
                    self.input.setPlainText(pending)
                if pending_attachments:
                    self._attachments = list(pending_attachments)
                    self._rebuild_attachment_bar()
                self.send()
            else:
                threading.Thread(target=_warmup_bg, args=(str(path),), daemon=True).start()

        def failed(err: str):
            self.load_btn.setText("LOAD")
            self.state_badge.set_state("FAILED", theme.DANGER)
            self.ctx.log.error("chat", err.splitlines()[0])
            self.status_message.emit("model failed to load - see console")
            self._update_state()
            if not silent:
                QMessageBox.warning(self, "Model load failed", err.splitlines()[0])

        run_async(work, done, failed, parent=self)

    def _last_model_key(self) -> str:
        """Each engine remembers its own model."""
        engine = self.ctx.runtime.name
        return "last_model" if engine == "localforge" else f"last_model_{engine}"

    def preload_last(self) -> None:
        """Instant start: warm the previously used model without user action."""
        last = str(self.ctx.config.get(self._last_model_key()) or "")
        if last:
            for i in range(self.model_combo.count()):
                if self.model_combo.itemData(i) == last:
                    self.model_combo.setCurrentIndex(i)
                    self.ctx.log.info("chat", f"auto-warm {last}")
                    _mark("preload_last -> load_model")
                    self.load_model(silent=True)
                    return
        # Fallback: if no last model or it was removed, load the first installed model.
        if self.model_combo.count() > 0 and self.model_combo.itemData(0) is not None:
            self.model_combo.setCurrentIndex(0)
            first = str(self.model_combo.itemData(0))
            self.ctx.log.info("chat", f"auto-warm {first}")
            _mark("preload_last -> load_model (first)")
            self.load_model(silent=True)

    def auto_install(self) -> None:
        """Find the best model for this machine, download it and start it."""
        if self.ctx.runtime.name != "localforge":
            self.status_message.emit(
                "auto-install is only available on the LOCALFORGE engine")
            return
        self.load_btn.setEnabled(False)
        self.load_btn.setText("DOWNLOADING…")
        self.state_badge.set_state("LOADING", theme.WARN)
        self.status_message.emit("finding the best model for this machine…")

        def work():
            return self.ctx.auto_install_best_model(
                on_progress=lambda text, pct: self.status_message.emit(text))

        def done(path):
            self.load_btn.setText("LOAD")
            self.reload_models()
            for i in range(self.model_combo.count()):
                if self.model_combo.itemData(i) == path:
                    self.model_combo.setCurrentIndex(i)
                    break
            self.status_message.emit(f"installed {os.path.basename(path)} - starting…")
            self.load_model(silent=True)

        def failed(err: str):
            self.load_btn.setText("LOAD")
            self.load_btn.setEnabled(True)
            self.state_badge.set_state("FAILED", theme.DANGER)
            self.ctx.log.error("chat", err.splitlines()[0])
            self.status_message.emit("auto-install failed - see console")
            self._update_state()

        run_async(work, done, failed, parent=self)

    def unload_model(self) -> None:
        if self._busy:
            self.status_message.emit("stop the reply before unloading the model")
            return
        self.ctx.runtime.stop()
        self.state_badge.set_state("NO MODEL", theme.TEXT_MUTE)
        self.status_message.emit("model unloaded")
        self._update_state()

    def delete_selected_model(self) -> None:
        data = self.model_combo.currentData()
        if not data:
            return
        name = self.model_combo.currentText()
        reply = QMessageBox.question(
            self,
            "Delete model",
            f"Delete installed model?\n\n{name}",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        try:
            self.ctx.runtime.delete_model(str(data))
        except Exception as exc:
            QMessageBox.warning(self, "Delete failed", str(exc))
            return
        self.reload_models()
        self.model_deleted.emit()
        self.status_message.emit(f"deleted {os.path.basename(str(data))}")

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.ctx, self)
        saved = dlg.exec() == QDialog.Accepted
        self.ctx.tools.workspace = self.ctx.config.workspace
        self.ctx.tools.policy = self.ctx.config.get("tool_policy") or {}
        self.ctx.tools.set_admin(bool(self.ctx.config.get("agent_admin", False)))
        self._tools_warm_for = ""
        if saved and self.ctx.runtime.name == "cloud":
            self.ctx.runtime.stop()
        self.reload_models()

    # ---------------------------------------------------------------- agent
    def _agent_brief(self) -> str:
        if not features.elevation_enabled():
            return AGENT_BRIEF + (
                " write_file is limited to the agent workspace."
            )
        if self.ctx.tools.danger:
            brief = AGENT_BRIEF + (
                " DANGEROUS! mode is ON: write_file may target any path, "
                "including system folders. Protected paths still need "
                "Administrator mode."
            )
        else:
            brief = AGENT_BRIEF + (
                " write_file is limited to the agent workspace; ask the user to "
                "enable DANGEROUS! mode for system-file writes."
            )
        if self.ctx.tools.admin:
            return brief + (
                " Administrator mode is ON: use shell_admin for commands that "
                "need elevation; Windows shows a UAC prompt."
            )
        return brief + (
            " Administrator mode is off: shell_admin is unavailable; ask the "
            "user to enable it in Settings → Agent for elevation."
        )

    def _toggle_agent(self, enabled: bool) -> None:
        self.ctx.config.set("agent_enabled", enabled)
        self.agent_btn.setStyleSheet(
            f"QPushButton{{background:{theme.ACCENT_DIM};border:1px solid {theme.ACCENT};"
            f"color:#EAFBF8;font-weight:700;}}"
            if enabled else ""
        )
        control = self.ctx.tools.control
        if enabled and control == "off":
            self.status_message.emit(
                "agent mode on, but computer control is OFF - tools stay disabled"
            )
        else:
            self.status_message.emit(
                "agent mode: machine control tools enabled" if enabled
                else "agent mode: chat only"
            )
        if enabled and control != "off":
            self._warm_tools()

    def _warm_tools(self) -> None:
        """Compile the tool-call grammar in the background, once per model.

        Teaching the model the tool schema is the single most expensive prompt
        prefix (~1.4k tokens). Doing it here keeps model *load* fast while
        still making the first agent turn feel immediate.
        """
        rt = self.ctx.runtime
        if not rt.running or not rt.state.model_path:
            return
        path = rt.state.model_path
        if getattr(self, "_tools_warm_for", "") == path:
            return
        self._tools_warm_for = path
        system_prompt = str(self.ctx.config.get("system_prompt") or "")
        self.ctx.log.info("chat", "pre-compiling tool grammar (background)")

        def work():
            rt.warmup(tools=self.ctx.tools.specs(), system_prompt=system_prompt)
            return True

        def done(_ok):
            self.status_message.emit("agent tools ready")

        def failed(err: str):
            self._tools_warm_for = ""
            self.ctx.log.warn("chat", f"tool warmup failed: {err.splitlines()[0]}")

        run_async(work, done, failed, parent=self)

    def _ask_approval(self, tool: str, args: dict) -> bool:
        self._approval_event.clear()
        self._approval_value = False
        self.approval_needed.emit(tool, args)
        self._approval_event.wait(timeout=300)
        return self._approval_value

    def _show_approval(self, tool: str, args: dict) -> None:
        dlg = ApprovalDialog(tool, args, self)
        accepted = dlg.exec() == QDialog.Accepted
        if accepted and dlg.always.isChecked():
            self.ctx.set_policy(tool, "auto")
        self._approval_value = accepted
        self._approval_event.set()

    # ----------------------------------------------------------- attachments
    @staticmethod
    def _local_file_paths(mime) -> list[str]:
        if mime is None or not mime.hasUrls():
            return []
        paths: list[str] = []
        for url in mime.urls():
            try:
                if url.isLocalFile():
                    local = url.toLocalFile()
                    if local:
                        paths.append(os.path.normpath(local))
            except Exception:
                continue
        return paths

    def choose_attachments(self) -> None:
        """Pick one or more files.  No extension filter - every file is allowed."""
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Attach files - any type accepted",
            self._attachment_dir,
            "All files (*)",
        )
        if paths:
            try:
                self._attachment_dir = os.path.dirname(paths[0]) or self._attachment_dir
            except Exception:
                pass
            self.attach_files(paths)

    def attach_files(self, paths) -> None:
        """Attach every existing file in ``paths``, regardless of type."""
        existing = {
            os.path.normcase(os.path.abspath(path))
            for path in getattr(self, "_attachments", [])
        }
        added = 0
        skipped = 0
        for raw in paths or []:
            try:
                path = os.path.abspath(os.path.expanduser(str(raw)))
            except Exception:
                skipped += 1
                continue
            if not os.path.isfile(path):
                skipped += 1
                continue
            key = os.path.normcase(path)
            if key in existing:
                skipped += 1
                continue
            self._attachments.append(path)
            existing.add(key)
            added += 1
        if added:
            self._rebuild_attachment_bar()
            total = len(self._attachments)
            msg = f"attached {added} file{'s' if added != 1 else ''}"
            if total != added:
                msg += f" ({total} attached)"
            msg += " - any file type accepted"
            self.status_message.emit(msg)
        elif skipped:
            self.status_message.emit(
                "nothing attached - only existing files can be attached"
            )

    def remove_attachment(self, path: str) -> None:
        before = len(self._attachments)
        self._attachments = [p for p in self._attachments if p != path]
        if len(self._attachments) != before:
            self._rebuild_attachment_bar()
            self.status_message.emit(
                f"removed attachment {os.path.basename(path)}"
            )

    def clear_attachments(self) -> None:
        if getattr(self, "_attachments", None):
            self._attachments = []
            self._rebuild_attachment_bar()

    def _rebuild_attachment_bar(self) -> None:
        for widget in getattr(self, "_attachment_widgets", []):
            try:
                self.attach_layout.removeWidget(widget)
                widget.setParent(None)
                widget.deleteLater()
            except Exception:
                pass
        self._attachment_widgets = []
        for path in self._attachments:
            try:
                size_text = human_bytes(os.path.getsize(path))
            except OSError:
                size_text = "missing"
            name = os.path.basename(path) or path
            if len(name) > 28:
                name = name[:13] + "…" + name[-12:]
            chip = QPushButton(f"{name}  ({size_text})  ✕")
            chip.setProperty("variant", "ghost")
            chip.setFont(theme.mono(7))
            chip.setCursor(Qt.PointingHandCursor)
            chip.setToolTip(
                f"{path}\n{size_text} · any file type accepted\nClick to remove"
            )
            chip.setStyleSheet(
                f"QPushButton{{background:{theme.BG2}; border:1px solid {theme.BORDER}; "
                f"color:{theme.TEXT_DIM}; padding:2px 7px; text-align:left;}}"
                f"QPushButton:hover{{border-color:{theme.DANGER}; color:{theme.DANGER};}}"
            )
            chip.clicked.connect(
                lambda _checked=False, p=path: self.remove_attachment(p)
            )
            self.attach_layout.addWidget(chip)
            self._attachment_widgets.append(chip)
        try:
            self.attach_bar.updateGeometry()
            if self.layout() is not None:
                self.layout().invalidate()
                self.layout().activate()
        except Exception:
            pass

    def dragEnterEvent(self, event) -> None:
        if self._local_file_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if self._local_file_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        paths = self._local_file_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self.attach_files(paths)
        else:
            super().dropEvent(event)

    # ----------------------------------------------------------------- chat
    def _refresh_send_button(self) -> None:
        """SEND while idle, STOP while a reply is streaming."""
        narrow = self.width() < 560
        self.send_btn.setFixedWidth(72 if narrow else 96)
        if self._busy:
            stopping = self._cancel_event.is_set()
            self.send_btn.setText(
                ("STOP…" if narrow else "STOPPING…") if stopping
                else ("STOP" if narrow else "STOP  ■")
            )
            self.send_btn.setEnabled(not stopping)
            self.send_btn.setToolTip("Stop generating")
            variant = "danger"
        else:
            self.send_btn.setText("SEND" if narrow else "SEND  ⏎")
            self.send_btn.setEnabled(True)
            self.send_btn.setToolTip("Send (Enter)")
            variant = "primary"
        if self.send_btn.property("variant") != variant:
            self.send_btn.setProperty("variant", variant)
            self.send_btn.style().unpolish(self.send_btn)
            self.send_btn.style().polish(self.send_btn)

    def _send_or_stop(self) -> None:
        if self._busy:
            self.stop_generation()
        else:
            self.send()

    def stop_generation(self) -> None:
        if not self._busy or self._cancel_event.is_set():
            return
        self._cancel_event.set()
        self.status_message.emit("stopping generation…")
        self._refresh_send_button()

    def send(self) -> None:
        text = self.input.toPlainText().strip()
        if self._busy:
            return
        attachments = list(getattr(self, "_attachments", []) or [])
        if not text and not attachments:
            return
        if text == "/agent":
            self.agent_btn.setChecked(not self.agent_btn.isChecked())
            self.input.clear()
            return
        if text == "/clear":
            self.clear_chat()
            self.input.clear()
            return
        if not self.ctx.runtime.running:
            if self.ctx.runtime.state.loading:
                # The model is still warming up - hold the message (and any
                # attachments) and send it the moment the server is ready.
                self._pending_text = text
                self._pending_attachments = attachments
                self.input.clear()
                if attachments:
                    self._attachments = []
                    self._rebuild_attachment_bar()
                self.status_message.emit("model is loading - message queued")
                self.transcript.add_block(
                    "system", "Queued - the model is still loading."
                )
                return
            self.status_message.emit("no model loaded - press LOAD first")
            self.transcript.add_block("system", "No model is loaded. Choose weights and press LOAD.")
            return

        # Read every attached file (any type, executable or not) into a
        # bounded prompt block before clearing the composer.
        attachment_context = ""
        if attachments:
            try:
                ctx_tokens = int(self.ctx.config.get("ctx", 4096) or 4096)
            except Exception:
                ctx_tokens = 4096
            budget = max(4000, min(24000, ctx_tokens * 2))
            try:
                attachment_context = format_attachments(
                    attachments, total_chars=budget
                )
            except Exception as exc:
                attachment_context = f"[attachment error: {exc}]"

        self.input.clear()
        if attachments:
            self._attachments = []
            self._rebuild_attachment_bar()

        routing = str(self.ctx.config.get("routing") or "auto")
        base_sampling = self.ctx.config.sampling()
        model_name = (
            os.path.basename(self.ctx.runtime.state.model_path)
            if self.ctx.runtime.state.model_path
            else self.model_combo.currentText()
        )
        tools_on = (
            self.agent_btn.isChecked() and self.ctx.tools.control != "off"
        )
        fast_agent = bool(self.ctx.config.get("fast_agent", True))
        route_text = text or DEFAULT_ATTACHMENT_PROMPT
        if features.router_enabled():
            decision = classify(
                route_text,
                routing,
                int(self.ctx.config.get("fast_chars", 140)),
                int(self.ctx.config.get("think_chars", 260)),
                tools_available=tools_on,
                fast_agent=fast_agent,
            )
            if attachments and decision.mode == "fast":
                # Attachments need the full answer window, but still stay on
                # the direct path (no reasoning) unless THINK was chosen.
                decision.full_budget = True
                decision.reason = (decision.reason +
                                   " · attached file(s) - full response budget")
            decision = build_payload(
                decision, model_name, int(base_sampling.get("max_tokens", 1024)),
                int(self.ctx.config.get("fast_max_tokens", 320)),
                str(self.ctx.config.get("think_directive") or "/think"),
                str(self.ctx.config.get("fast_directive") or "/no_think"),
                int(self.ctx.config.get("agent_max_tokens", 1024)),
                int(self.ctx.config.get("think_max_tokens", 1536)),
                int(self.ctx.config.get("think_budget_tokens", 512)),
            )
        else:
            # One plain path: the prompt goes out as typed, with the full
            # token budget and no /think or /no_think marker.
            decision = Decision(
                mode="think",
                reason="retro build - single request path",
                body=route_text,
                prompt=route_text,
                max_tokens=int(base_sampling.get("max_tokens", 1024)),
            )
        display = (decision.body or text) if text else ""
        prompt = decision.prompt or text or DEFAULT_ATTACHMENT_PROMPT
        user_content = (
            f"{prompt}\n\n{attachment_context}" if attachment_context else prompt
        )

        if self.route_badge is not None:
            self.route_badge.set_state(
                decision.label,
                theme.ACCENT if decision.agent
                else (theme.INFO if decision.mode == "fast" else theme.PURPLE),
            )
            self.route_badge.setToolTip(f"{decision.reason}\n{decision.note}")
            route_note = decision.reason
            if decision.directive:
                route_note += f" · {decision.directive} added"
            self.status_message.emit(f"route {decision.label.lower()} · {route_note}")

        # Keep a clean transcript line for the user; the model still receives
        # the attachment contents with this turn.
        transcript_display = display
        if attachments:
            attachment_lines = []
            for path in attachments:
                try:
                    size_text = human_bytes(os.path.getsize(path))
                except OSError:
                    size_text = "missing"
                attachment_lines.append(
                    f"[Attached: {os.path.basename(path) or path} ({size_text})]"
                )
            if transcript_display:
                transcript_display += "\n\n"
            transcript_display += "\n".join(attachment_lines)
        history_base = display or text or DEFAULT_ATTACHMENT_PROMPT
        history_content = (
            f"{history_base}\n\n{attachment_context}"
            if attachment_context else display
        )
        self.history.append({"role": "user", "content": history_content})
        self.transcript.start_block("user", time.strftime("%H:%M:%S"))
        self.transcript.finalize_block(transcript_display or "(empty message)")

        system_prompt = str(self.ctx.config.get("system_prompt") or "")
        hint = system_hint(decision, model_name) if features.router_enabled() else ""
        # A fast turn may act too, but only when the user allows it. Turning
        # fast acting off promotes computer-use prompts to the think path.
        use_tools = tools_on and (decision.mode != "fast" or fast_agent)
        messages: list[dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        if use_tools:
            messages.append({"role": "system", "content": self._agent_brief()})
        if hint:
            messages.append({"role": "system", "content": hint})
        # Fast turns stay short so prompt-eval is a fraction of a second; think
        # turns get the wider window because the answer needs the context.
        if decision.mode == "think":
            keep = 24
        elif use_tools:
            keep = 12
        else:
            keep = 6
        messages.extend(self.history[-keep:])
        if messages and messages[-1].get("role") == "user":
            # Only this turn carries the /think or /no_think marker plus the
            # attachment contents; the transcript keeps the clean text.
            messages[-1] = {"role": "user", "content": user_content}

        sampling = dict(base_sampling)
        sampling["max_tokens"] = decision.max_tokens

        self._cancel_event.clear()
        self._busy = True
        self._refresh_send_button()
        self._stream_text = ""
        self._reasoning_text = ""
        self._reasoning_open = False
        # Reasoning is shown only in THINK mode (and only when requested in
        # Settings); FAST/AUTO direct answers never reveal the thought trace.
        self._show_reasoning_turn = (
            decision.mode == "think"
            and bool(self.ctx.config.get("show_reasoning", True))
        )
        self._start_time = time.time()
        self._token_count = 0
        route_meta = decision.label.lower()
        if not features.router_enabled():
            route_meta = "local"
        if decision.directive:
            route_meta += f" · {decision.directive}"
        if attachments:
            route_meta += f" · {len(attachments)} file{'s' if len(attachments) != 1 else ''}"
        self.transcript.start_block(
            "assistant",
            f"{self.ctx.runtime.state.backend or 'cpu'} · {route_meta} "
            f"· ctx {self.ctx.config.get('ctx')}",
        )

        worker = ChatWorker(
            self.ctx,
            messages,
            sampling,
            use_tools,
            extra=decision.payload,
            cancel=self._cancel_event,
            parent=self,
        )
        worker.delta.connect(self._on_delta)
        worker.thinking.connect(self._on_thinking)
        worker.tool_call.connect(self._on_tool_call)
        worker.tool_result.connect(self._on_tool_result)
        worker.finished.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        self._worker = worker
        self._thread = threading.Thread(target=worker.run, daemon=True)
        self._thread.start()

        self._ticker = self.startTimer(250)

    def timerEvent(self, event) -> None:
        elapsed = max(0.001, time.time() - self._start_time)
        tps = self._token_count / elapsed
        self.stats.setText(
            f"{self._token_count} tok  ·  {tps:.1f} tok/s  ·  "
            f"ctx {self.ctx.config.get('ctx')}  ·  {elapsed:.1f}s"
        )

    def _stop_timer(self) -> None:
        try:
            self.killTimer(self._ticker)
        except Exception:
            pass

    def _on_delta(self, text: str) -> None:
        if self._reasoning_open:
            self.transcript.end_reasoning()
            self._reasoning_open = False
        self._stream_text += text
        self._token_count = max(1, len(self._stream_text) // 4)
        self.transcript.stream_text(text)

    def _on_thinking(self, text: str) -> None:
        self._reasoning_text += text
        if not getattr(self, "_show_reasoning_turn", False):
            return
        if not self._reasoning_open:
            self.transcript.begin_reasoning()
            self._reasoning_open = True
        self.transcript.stream_thinking(text)
        self._token_count = max(1, len(self._reasoning_text) // 4)

    def _on_tool_call(self, event: dict) -> None:
        args = json.dumps(event.get("args") or {}, ensure_ascii=False)
        self.transcript.add_block("tool", f"{event.get('name')}  {args}")

    def _on_tool_result(self, event: dict) -> None:
        self.transcript.add_tool(
            event.get("name", "tool"),
            str(event.get("output", "")),
            ok=bool(event.get("ok")),
            elapsed=float(event.get("elapsed") or 0.0),
        )

    def _on_finished(self, result: dict) -> None:
        self._stop_timer()
        self._busy = False
        self._cancel_event.clear()
        self._refresh_send_button()
        cancelled = bool(result.get("cancelled"))
        text = result.get("text") or self._stream_text
        reasoning = self._reasoning_text or result.get("reasoning") or ""
        show_reasoning = (
            bool(self.ctx.config.get("show_reasoning", True))
            and bool(getattr(self, "_show_reasoning_turn", True))
        )
        if not show_reasoning:
            reasoning = ""
        if self._reasoning_open:
            self.transcript.end_reasoning()
            self._reasoning_open = False
        if text.strip():
            self.transcript.finalize_block(text, reasoning)
            self.history.append({"role": "assistant", "content": text})
            if cancelled:
                self.transcript.add_block("system", "Stopped - partial answer kept.")
        else:
            self.transcript.finalize_block(
                "(stopped)" if cancelled else "(empty response)", reasoning
            )
        usage = result.get("usage") or {}
        elapsed = max(0.001, time.time() - self._start_time)
        tps = self._token_count / elapsed
        self.stats.setText(
            f"{usage.get('completion_tokens') or self._token_count} tok  ·  {tps:.1f} tok/s  ·  "
            f"steps {result.get('steps', 1)}  ·  {elapsed:.1f}s"
            + ("  ·  stopped" if cancelled else "")
        )
        self.state_badge.set_state("ONLINE", theme.OK)
        if cancelled:
            self.status_message.emit("generation stopped")

    def _on_failed(self, message: str) -> None:
        self._stop_timer()
        self._busy = False
        self._cancel_event.clear()
        self._refresh_send_button()
        self.transcript.add_block("error", message)
        self.ctx.log.error("chat", message)

    def clear_chat(self) -> None:
        if self._busy:
            self.status_message.emit("stop the reply before clearing the chat")
            return
        self.history.clear()
        self._pending_text = ""
        self._pending_attachments = []
        if hasattr(self, "attach_layout"):
            self.clear_attachments()
        self.transcript.clear_transcript()
        self.stats.setText("0 tok  ·  0.0 tok/s")
