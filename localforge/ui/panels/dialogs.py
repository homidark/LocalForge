"""Modal dialogs: settings, tool approval, command palette."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
    QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from .. import theme
from ..context import AppContext
from ..widgets import SectionLabel
from ... import config as app_config
from ... import features
from ...core import providers
from ...core.tools import is_admin, restart_as_admin


class SettingsDialog(QDialog):
    # Emitted from the GitHub sign-in worker with (user_code, verification_url)
    # so the device code is shown on the UI thread while GitHub waits.
    github_device = Signal(str, str)

    def __init__(self, ctx: AppContext, parent=None, account_store=None,
                 tab: str = "") -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("LocalForge · Settings")
        self.setMinimumSize(620, 520)
        self._loading = False
        self._auto_url = ""
        self._account_store = account_store
        self._build()
        self._load()
        if tab:
            self.show_tab(tab)

    def show_tab(self, title: str) -> bool:
        """Select a tab by title (``CLOUD``, ``ACCOUNT``…) if it exists."""
        tabs = self.findChild(QTabWidget)
        if tabs is None:
            return False
        wanted = title.strip().upper()
        for index in range(tabs.count()):
            if tabs.tabText(index).strip().upper() == wanted:
                tabs.setCurrentIndex(index)
                return True
        return False

    def _build(self) -> None:
        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs, 1)

        # ---------------------------------------------------------- general
        general = QWidget()
        g = QFormLayout(general)
        g.setContentsMargins(14, 14, 14, 14)
        g.setSpacing(9)

        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.Password)
        self.token.setPlaceholderText("hf_…  (only needed for gated models)")
        g.addRow("HF TOKEN", self.token)

        dir_row = QWidget()
        dr = QHBoxLayout(dir_row)
        dr.setContentsMargins(0, 0, 0, 0)
        self.model_dir = QLineEdit()
        browse = QPushButton("BROWSE")
        browse.setProperty("variant", "ghost")
        browse.clicked.connect(self._browse)
        dr.addWidget(self.model_dir, 1)
        dr.addWidget(browse)
        g.addRow("WEIGHTS DIR", dir_row)

        self.backend = QComboBox()
        self.backend.addItems(
            ["auto", "cpu", "cuda", "vulkan", "rocm", "sycl", "openvino"]
        )
        self.backend.setToolTip(
            "auto picks the best runtime for the detected GPU.\n"
            "cuda = NVIDIA · rocm = AMD · sycl/openvino = Intel · "
            "vulkan = NVIDIA/AMD/Intel/OEM"
        )
        g.addRow("BACKEND", self.backend)

        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        g.addRow("SERVER PORT", self.port)

        self.threads = QSpinBox()
        self.threads.setRange(1, 256)
        g.addRow("CPU THREADS", self.threads)

        self.ctx_size = QSpinBox()
        self.ctx_size.setRange(512, 131072)
        self.ctx_size.setSingleStep(512)
        g.addRow("CONTEXT", self.ctx_size)

        self.ngl = QSpinBox()
        self.ngl.setRange(0, 999)
        g.addRow("GPU LAYERS", self.ngl)
        tabs.addTab(general, "GENERAL")

        # ------------------------------------------------------------ account
        if features.account_enabled():
            tabs.addTab(self._build_account_tab(), "ACCOUNT")

        # ------------------------------------------------------------- cloud
        cloud = QWidget()
        cloud_form = QFormLayout(cloud)
        cloud_form.setContentsMargins(14, 14, 14, 14)
        cloud_form.setSpacing(9)
        self.cloud_base_url = QLineEdit()
        self.cloud_base_url.setPlaceholderText("https://api.openai.com/v1")
        cloud_form.addRow("API BASE URL", self.cloud_base_url)

        self.cloud_api_key = QLineEdit()
        self.cloud_api_key.setEchoMode(QLineEdit.Password)
        self.cloud_api_key.setPlaceholderText("optional for APIs without authentication")
        cloud_form.addRow("API KEY", self.cloud_api_key)

        self.cloud_provider = QComboBox()
        self.cloud_provider.addItem("AUTO - DETECT FROM THE API KEY", "auto")
        for provider in providers.PROVIDERS:
            self.cloud_provider.addItem(provider.label, provider.id)
        self.cloud_provider.setToolTip(
            "AUTO reads the key format: sk-or- means OpenRouter, sk- means an "
            "OpenAI-style key. Any other format is accepted too - pick the "
            "provider here or type its API URL."
        )
        cloud_form.addRow("PROVIDER", self.cloud_provider)

        self.cloud_key_hint = QLabel("")
        self.cloud_key_hint.setWordWrap(True)
        self.cloud_key_hint.setStyleSheet(f"color:{theme.TEXT_MUTE}; font-size:8pt;")
        cloud_form.addRow(self.cloud_key_hint)

        self.cloud_provider.currentIndexChanged.connect(self._provider_changed)
        self.cloud_api_key.textChanged.connect(self._key_changed)

        self.cloud_model = QLineEdit()
        self.cloud_model.setPlaceholderText("provider model ID")
        cloud_form.addRow("MODEL", self.cloud_model)

        cloud_note = QLabel(
            "Cloud beta supports third-party providers using the OpenAI-compatible "
            "chat API protocol; it does not default to OpenAI. Paste the provider's "
            "API key and LocalForge recognises the key format - sk-or- is "
            "OpenRouter, sk- is an OpenAI-style key - and fills in the provider's "
            "API URL for you. Any other key format is accepted too: the key is sent "
            "unchanged and you type the provider's API URL, or pick the provider "
            "from the PROVIDER list. Then use the API KEY tab to test access and "
            "import its model catalog. Your provider receives prompts and may bill "
            "usage."
        )
        cloud_note.setWordWrap(True)
        cloud_note.setStyleSheet(f"color:{theme.TEXT_MUTE}; font-size:8pt;")
        cloud_form.addRow(cloud_note)
        if features.cloud_enabled():
            tabs.addTab(cloud, "CLOUD")

        # --------------------------------------------------------- API models
        api_models = QWidget()
        api_layout = QVBoxLayout(api_models)
        api_layout.setContentsMargins(14, 14, 14, 14)
        api_layout.setSpacing(8)
        api_note = QLabel(
            "Uses the API URL and key from the CLOUD tab. The key is sent exactly "
            "as typed - sk-or-, sk-, sk-ant-, gsk_ and unknown formats all work. "
            "TEST KEY + SCAN ALL MODELS sends one authenticated GET to the "
            "provider's /models endpoint. CHECK MODEL ONLINE + TEST SEND then "
            "sends a single tiny prompt to confirm the selected model really "
            "answers; it may cost a few tokens."
        )
        api_note.setWordWrap(True)
        api_note.setStyleSheet(f"color:{theme.TEXT_MUTE}; font-size:8pt;")
        api_layout.addWidget(api_note)

        api_actions = QHBoxLayout()
        self.api_scan_btn = QPushButton("TEST KEY + SCAN ALL MODELS")
        self.api_scan_btn.setProperty("variant", "primary")
        self.api_scan_btn.clicked.connect(self._scan_api_models)
        self.api_select_all_btn = QPushButton("SELECT ALL MODELS")
        self.api_select_all_btn.setProperty("variant", "ghost")
        self.api_select_all_btn.clicked.connect(self._select_all_api_models)
        api_actions.addWidget(self.api_scan_btn)
        api_actions.addWidget(self.api_select_all_btn)
        api_actions.addStretch(1)
        api_layout.addLayout(api_actions)

        api_test_actions = QHBoxLayout()
        self.api_test_btn = QPushButton("CHECK MODEL ONLINE + TEST SEND")
        self.api_test_btn.setProperty("variant", "ghost")
        self.api_test_btn.setToolTip(
            "Sends one short prompt (24 tokens max) to the selected model with "
            "the URL and key above, then reports the reply and latency."
        )
        self.api_test_btn.clicked.connect(self._test_api_model)
        api_test_actions.addWidget(self.api_test_btn)
        api_test_actions.addStretch(1)
        api_layout.addLayout(api_test_actions)

        self.api_model_status = QLabel("No model scan yet.")
        self.api_model_status.setWordWrap(True)
        self.api_model_status.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        api_layout.addWidget(self.api_model_status)

        self.api_test_status = QLabel("No test send yet.")
        self.api_test_status.setWordWrap(True)
        self.api_test_status.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        api_layout.addWidget(self.api_test_status)

        self.api_model_table = QTableWidget(0, 5)
        self.api_model_table.setHorizontalHeaderLabels(
            ["USE", "MODEL", "THINKING", "VISION", "PROFILE"]
        )
        self.api_model_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.api_model_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.api_model_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.api_model_table.verticalHeader().setVisible(False)
        header = self.api_model_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        for column in (2, 3, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        api_layout.addWidget(self.api_model_table, 1)
        api_note2 = QLabel(
            "Capability labels are your choices because providers do not reliably "
            "publish thinking/vision metadata. The selected row becomes the default "
            "cloud model when you save; included models also appear in the model picker."
        )
        api_note2.setWordWrap(True)
        api_note2.setStyleSheet(f"color:{theme.TEXT_MUTE}; font-size:8pt;")
        api_layout.addWidget(api_note2)
        if features.cloud_enabled():
            tabs.addTab(api_models, "API KEY")

        # ------------------------------------------------------------ agent
        agent = QWidget()
        a = QVBoxLayout(agent)
        a.setContentsMargins(14, 14, 14, 14)
        a.setSpacing(8)
        a.addWidget(SectionLabel("System prompt"))
        self.system_prompt = QPlainTextEdit()
        self.system_prompt.setFont(theme.mono(9))
        self.system_prompt.setMinimumHeight(140)
        a.addWidget(self.system_prompt)

        a.addWidget(SectionLabel("Agent workspace"))
        ws_row = QWidget()
        wr = QHBoxLayout(ws_row)
        wr.setContentsMargins(0, 0, 0, 0)
        self.workspace = QLineEdit()
        ws_browse = QPushButton("BROWSE")
        ws_browse.setProperty("variant", "ghost")
        ws_browse.clicked.connect(self._browse_workspace)
        wr.addWidget(self.workspace, 1)
        wr.addWidget(ws_browse)
        a.addWidget(ws_row)

        self.admin_section_label = SectionLabel("Administrator mode")
        a.addWidget(self.admin_section_label)
        self.agent_admin = QCheckBox(
            "Allow elevated commands (shell_admin) and Administrator control"
        )
        self.agent_admin.setToolTip(
            "Adds the shell_admin tool. Each elevated call asks Windows for UAC "
            "consent. If LocalForge itself is elevated, every tool already runs "
            "with administrator rights."
        )
        a.addWidget(self.agent_admin)

        admin_row = QHBoxLayout()
        admin_row.setSpacing(8)
        self.admin_state = QLabel("")
        self.admin_state.setFont(theme.mono(8, bold=True))
        self.restart_admin_btn = QPushButton("RESTART AS ADMIN")
        self.restart_admin_btn.setProperty("variant", "ghost")
        self.restart_admin_btn.clicked.connect(self._restart_admin)
        admin_row.addWidget(self.admin_state)
        admin_row.addWidget(self.restart_admin_btn)
        admin_row.addStretch(1)
        a.addLayout(admin_row)
        if not features.elevation_enabled():
            # The retro edition has no elevation: hide the whole block.
            self.admin_section_label.setVisible(False)
            self.agent_admin.setVisible(False)
            self.admin_state.setVisible(False)
            self.restart_admin_btn.setVisible(False)

        a.addWidget(SectionLabel("Computer control master"))
        self.agent_control = QComboBox()
        if features.elevation_enabled():
            self.agent_control.addItems(["OFF", "ASK", "FULL", "DANGEROUS!"])
        else:
            self.agent_control.addItems(["OFF", "ASK", "FULL"])
        self.agent_control.setToolTip(
            "Same master switch as the MACHINE tab.\n"
            "OFF  - the agent cannot touch this machine.\n"
            "ASK  - tools marked 'ask' raise an approval dialog.\n"
            "FULL - every tool runs automatically."
        )
        a.addWidget(self.agent_control)
        self.agent_control_note = QLabel("")
        self.agent_control_note.setWordWrap(True)
        self.agent_control_note.setStyleSheet(
            f"color:{theme.TEXT_MUTE}; font-size:8pt;"
        )
        a.addWidget(self.agent_control_note)
        self.agent_control.currentTextChanged.connect(self._sync_control_note)

        if features.screen_tools_enabled():
            note = QLabel(
                "The agent acts through the shell, filesystem, process table, HTTP "
                "and the screen (mouse, keyboard, clipboard). A global OFF / ASK / "
                "FULL / DANGEROUS! switch on the Machine tab gates every tool; the "
                "per-tool policy overrides it. DANGEROUS! additionally unlocks "
                "writes outside the workspace, including system folders when "
                "elevated. Administrator mode is off by default; elevated commands "
                "are still subject to the tool policy and the master switch."
            )
        else:
            note = QLabel(
                "The agent acts through the shell, the filesystem, the process "
                "table and HTTP. A global OFF / ASK / FULL switch on the Machine "
                "tab gates every tool; the per-tool policy overrides it in ASK "
                "mode."
            )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.TEXT_MUTE}; font-size:8pt;")
        a.addWidget(note)
        a.addStretch(1)
        tabs.addTab(agent, "AGENT")

        # ----------------------------------------------------------- router
        router = QWidget()
        r = QFormLayout(router)
        r.setContentsMargins(14, 14, 14, 14)
        r.setSpacing(9)

        self.routing = QComboBox()
        self.routing.addItems(["auto", "fast", "think"])
        r.addRow("ROUTER", self.routing)

        self.fast_chars = QSpinBox()
        self.fast_chars.setRange(0, 100000)
        self.fast_chars.setSingleStep(10)
        r.addRow("FAST UP TO (CHARS)", self.fast_chars)

        self.think_chars = QSpinBox()
        self.think_chars.setRange(0, 100000)
        self.think_chars.setSingleStep(10)
        r.addRow("THINK FROM (CHARS)", self.think_chars)

        self.fast_tokens = QSpinBox()
        self.fast_tokens.setRange(16, 32768)
        self.fast_tokens.setSingleStep(16)
        r.addRow("FAST TOKEN CAP", self.fast_tokens)

        self.think_tokens = QSpinBox()
        self.think_tokens.setRange(64, 32768)
        self.think_tokens.setSingleStep(64)
        self.think_tokens.setToolTip(
            "Maximum output tokens in THINK mode. It includes reasoning plus the "
            "final answer; the reasoning budget below keeps room for the answer."
        )
        r.addRow("THINK TOKEN CAP", self.think_tokens)

        self.agent_tokens = QSpinBox()
        self.agent_tokens.setRange(64, 32768)
        self.agent_tokens.setSingleStep(64)
        r.addRow("COMPUTER-USE TOKEN CAP", self.agent_tokens)

        self.think_budget = QSpinBox()
        self.think_budget.setRange(-1, 16384)
        self.think_budget.setSingleStep(64)
        self.think_budget.setToolTip(
            "Maximum reasoning tokens in THINK mode (0 turns reasoning off, "
            "-1 = unlimited). Applies to the next THINK request immediately.\n"
            "Direct/FAST answers always disable reasoning."
        )
        r.addRow("THINK REASONING BUDGET", self.think_budget)

        self.fast_agent = QCheckBox(
            "FAST ANSWERS MAY USE COMPUTER TOOLS"
        )
        self.fast_agent.setToolTip(
            "On: a short command such as 'open notepad' stays on the fast path "
            "and calls tools immediately.\n"
            "Off: computer-use prompts are promoted to the thinking path so they "
            "keep tool access."
        )
        r.addRow(self.fast_agent)

        self.show_reasoning = QCheckBox(
            "SHOW REASONING IN THINK MODE"
        )
        self.show_reasoning.setToolTip(
            "On: display the model's reasoning trace in THINK mode.\n"
            "Off: hide it. FAST and AUTO direct answers never display reasoning."
        )
        r.addRow(self.show_reasoning)

        self.think_directive = QLineEdit()
        self.think_directive.setPlaceholderText("/think")
        r.addRow("THINK DIRECTIVE", self.think_directive)

        self.fast_directive = QLineEdit()
        self.fast_directive.setPlaceholderText("/no_think")
        r.addRow("FAST DIRECTIVE", self.fast_directive)

        rnote = QLabel(
            "Direct/FAST answers explicitly disable model reasoning for every "
            "chat template; only THINK mode (pinned or auto-promoted for long "
            "prompts) enables it, capped so a final answer always fits. With "
            "agent mode on, short computer-use commands also run on the fast path "
            "using the larger computer-use token cap. The directive is prepended "
            "to the request only - the transcript keeps your original text. "
            "Leave a directive empty to switch it off."
        )
        rnote.setWordWrap(True)
        rnote.setStyleSheet(f"color:{theme.TEXT_MUTE}; font-size:8pt;")
        r.addRow(rnote)
        if features.router_enabled():
            tabs.addTab(router, "ROUTER")

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    # ------------------------------------------------------------ account
    def _build_account_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(9)

        title = QLabel("LocalForge account")
        title.setFont(theme.mono(11, bold=True))
        layout.addWidget(title)

        self.account_state = QLabel("")
        self.account_state.setWordWrap(True)
        self.account_state.setFont(theme.mono(10, bold=True))
        layout.addWidget(self.account_state)

        self.account_detail = QLabel("")
        self.account_detail.setWordWrap(True)
        self.account_detail.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        layout.addWidget(self.account_detail)

        row = QHBoxLayout()
        self.account_signin_btn = QPushButton("SIGN IN WITH GOOGLE")
        self.account_signin_btn.setProperty("variant", "primary")
        self.account_signin_btn.setToolTip(
            "Opens your default browser. LocalForge listens on 127.0.0.1 for the "
            "one-time redirect, so it never sees your Google password."
        )
        self.account_signin_btn.clicked.connect(self._sign_in_google)
        self.account_github_btn = QPushButton("SIGN IN WITH GITHUB")
        self.account_github_btn.setProperty("variant", "ghost")
        self.account_github_btn.setToolTip(
            "Opens GitHub in your default browser with a one-time code. "
            "No password and no client secret touch LocalForge."
        )
        self.account_github_btn.clicked.connect(self._sign_in_github)
        self.account_signout_btn = QPushButton("SIGN OUT")
        self.account_signout_btn.setProperty("variant", "ghost")
        self.account_signout_btn.clicked.connect(self._sign_out_account)
        row.addWidget(self.account_signin_btn)
        row.addWidget(self.account_github_btn)
        row.addWidget(self.account_signout_btn)
        row.addStretch(1)
        layout.addLayout(row)

        # GitHub device-flow code: shown while the browser waits for approval.
        self.account_device = QLabel("")
        self.account_device.setWordWrap(True)
        self.account_device.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.account_device.setFont(theme.mono(10, bold=True))
        self.account_device.setVisible(False)
        layout.addWidget(self.account_device)

        self.account_device_row = QWidget()
        device_row = QHBoxLayout(self.account_device_row)
        device_row.setContentsMargins(0, 0, 0, 0)
        device_row.setSpacing(6)
        self.account_copy_btn = QPushButton("COPY CODE")
        self.account_copy_btn.setProperty("variant", "ghost")
        self.account_copy_btn.clicked.connect(self._copy_github_code)
        self.account_open_btn = QPushButton("OPEN GITHUB PAGE")
        self.account_open_btn.setProperty("variant", "ghost")
        self.account_open_btn.clicked.connect(self._open_github_page)
        device_row.addWidget(self.account_copy_btn)
        device_row.addWidget(self.account_open_btn)
        device_row.addStretch(1)
        self.account_device_row.setVisible(False)
        layout.addWidget(self.account_device_row)

        self.account_status = QLabel("")
        self.account_status.setWordWrap(True)
        self.account_status.setStyleSheet(f"color:{theme.TEXT_MUTE};")
        layout.addWidget(self.account_status)

        note = QLabel(
            "An account is optional. Guest mode is the default: local models, "
            "chats, settings and API keys keep working fully offline. Signing in "
            "only identifies your profile and prepares optional sync. Tokens are "
            "stored encrypted with Windows DPAPI on this PC."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.TEXT_MUTE}; font-size:8pt;")
        layout.addWidget(note)
        layout.addStretch(1)
        self.github_device.connect(self._github_code_ready)
        return page

    def _account(self):
        """The account module and store, imported only for the full edition."""
        from ... import account

        if self._account_store is None:
            self._account_store = account.AccountStore()
        return account, self._account_store

    def _refresh_account_ui(self) -> None:
        if not hasattr(self, "account_state"):
            return
        self._clear_github_code()
        account, store = self._account()
        try:
            current = store.load()
        except Exception as exc:
            self.account_state.setText(f"Guest profile · {account.guest_name()}")
            self.account_detail.setText(
                "No account is linked. Everything in LocalForge is available as a guest."
            )
            self.account_signin_btn.setVisible(True)
            self.account_github_btn.setVisible(True)
            self.account_signout_btn.setVisible(False)
            self.account_status.setText(f"The saved account could not be read: {exc}")
            return
        if current is None:
            self.account_state.setText(f"Guest profile · {account.guest_name()}")
            self.account_detail.setText(
                "No account is linked. Everything in LocalForge is available as a guest."
            )
            self.account_signin_btn.setVisible(True)
            self.account_github_btn.setVisible(True)
            self.account_signout_btn.setVisible(False)
            return
        self.account_state.setText(current.display_name)
        provider = "GitHub" if current.provider == "github" else "Google"
        detail = current.email or f"Signed in with {provider}"
        detail += f" · {provider}"
        if current.is_expired:
            detail += " · session expired, sign in again for account features"
        self.account_detail.setText(detail)
        self.account_signin_btn.setVisible(False)
        self.account_github_btn.setVisible(False)
        self.account_signout_btn.setVisible(True)
        if current.is_expired and current.refresh_token:
            self._refresh_account_session(current)

    def _refresh_account_session(self, current) -> None:
        """Renew the access token in the background; guests never get here."""
        from ..context import run_async

        account, _store = self._account()
        self.account_status.setText("Refreshing the account session…")
        self._account_refresh_task = run_async(
            lambda: account.refresh_account(current),
            on_done=self._account_refreshed,
            on_error=self._account_refresh_failed,
            parent=self,
        )

    def _account_refreshed(self, refreshed) -> None:
        _account, store = self._account()
        try:
            store.save(refreshed)
        except Exception as exc:
            self.account_status.setText(f"Session refreshed, but could not be saved: {exc}")
            return
        self.account_status.setText("Account session refreshed.")
        self._refresh_account_ui()

    def _account_refresh_failed(self, error: str) -> None:
        detail = error.splitlines()[0] if error else "Unknown error"
        self.account_status.setText(
            f"Could not refresh the account session: {detail}. Sign in again if it stays expired."
        )

    def _sign_in_google(self) -> None:
        from ..context import run_async

        account, _store = self._account()
        self._set_account_busy(True)
        self.account_status.setText(
            "Opening your browser… finish the Google sign-in there and return here."
        )
        self._account_task = run_async(
            account.sign_in_google,
            on_done=self._google_signed_in,
            on_error=self._google_sign_in_failed,
            parent=self,
        )

    def _sign_in_github(self) -> None:
        from ..context import run_async

        account, _store = self._account()
        self._set_account_busy(True)
        self.account_status.setText(
            "Contacting GitHub… your browser will open with a one-time code."
        )
        self._account_task = run_async(
            lambda: account.sign_in_github(
                on_code=lambda code, url: self.github_device.emit(code, url)
            ),
            on_done=self._github_signed_in,
            on_error=self._github_sign_in_failed,
            parent=self,
        )

    def _github_code_ready(self, code: str, url: str) -> None:
        self._github_code = code
        self._github_url = url
        self.account_device.setText(f"Enter this code on GitHub:  {code}")
        self.account_device.setVisible(True)
        self.account_device_row.setVisible(True)
        self.account_status.setText(
            "Approve the code in the browser, then return here. Waiting…"
        )

    def _copy_github_code(self) -> None:
        code = getattr(self, "_github_code", "")
        if not code:
            return
        QApplication.clipboard().setText(code)
        self.account_status.setText(f"Copied {code} to the clipboard.")

    def _open_github_page(self) -> None:
        url = getattr(self, "_github_url", "")
        if not url:
            return
        import webbrowser

        webbrowser.open(url)

    def _clear_github_code(self) -> None:
        self._github_code = ""
        self._github_url = ""
        if hasattr(self, "account_device"):
            self.account_device.setText("")
            self.account_device.setVisible(False)
            self.account_device_row.setVisible(False)

    def _set_account_busy(self, busy: bool) -> None:
        self.account_signin_btn.setEnabled(not busy)
        self.account_github_btn.setEnabled(not busy)
        if busy:
            self._clear_github_code()

    def _google_signed_in(self, signed_in) -> None:
        self._account_signed_in(signed_in)

    def _github_signed_in(self, signed_in) -> None:
        self._account_signed_in(signed_in)

    def _account_signed_in(self, signed_in) -> None:
        account, store = self._account()
        self._set_account_busy(False)
        self._clear_github_code()
        try:
            store.save(signed_in)
        except Exception as exc:
            self.account_status.setText(
                f"Signed in as {signed_in.email}, but the session could not be saved: {exc}"
            )
            self._refresh_account_ui()
            return
        label = signed_in.email or signed_in.display_name
        self.account_status.setText(f"Signed in as {label}.")
        self._refresh_account_ui()

    def _google_sign_in_failed(self, error: str) -> None:
        self._account_sign_in_failed(error)

    def _github_sign_in_failed(self, error: str) -> None:
        self._account_sign_in_failed(error)

    def _account_sign_in_failed(self, error: str) -> None:
        self._set_account_busy(False)
        detail = error.splitlines()[0] if error else "Unknown error"
        if detail.startswith("AccountError: "):
            detail = detail[len("AccountError: "):]
        self.account_status.setText(f"Sign-in failed: {detail}")

    def _sign_out_account(self) -> None:
        _account, store = self._account()
        answer = QMessageBox.question(
            self,
            "Sign out",
            "Sign out of LocalForge?\n\nYour models, chats, settings and API keys "
            "stay on this PC; you keep using the guest profile.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            store.clear()
        except Exception as exc:
            self.account_status.setText(f"Could not remove the saved account: {exc}")
            return
        self.account_status.setText("Signed out. You are using the guest profile again.")
        self._refresh_account_ui()

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Weights directory", self.model_dir.text())
        if path:
            self.model_dir.setText(path)

    def _browse_workspace(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Agent workspace", self.workspace.text())
        if path:
            self.workspace.setText(path)

    def _refresh_admin_state(self) -> None:
        elevated = is_admin()
        self.admin_state.setText("ELEVATED" if elevated else "STANDARD USER")
        self.admin_state.setStyleSheet(
            f"color:{theme.OK if elevated else theme.TEXT_MUTE};"
        )
        self.restart_admin_btn.setEnabled(not elevated)
        self.restart_admin_btn.setToolTip(
            "LocalForge is already running as administrator."
            if elevated else
            "Relaunch LocalForge elevated. Windows will ask for UAC consent."
        )

    def _control_mode(self) -> str:
        return {
            "OFF": "off",
            "ASK": "ask",
            "FULL": "auto",
            "DANGEROUS!": "danger",
            "DANGEROUS": "danger",
            "DANGER": "danger",
        }.get(self.agent_control.currentText().strip().upper(), "ask")

    def _sync_control_note(self, _text: str = "") -> None:
        mode = self._control_mode()
        text = {
            "off": "Agent control is OFF. The agent cannot touch this machine.",
            "ask": "Tools marked 'ask' pause for your approval.",
            "auto": "Full access. Every tool runs automatically.",
            "danger": (
                "DANGEROUS! unlocks writes outside the workspace, including "
                "system folders when LocalForge is elevated."
            ),
        }.get(mode, "")
        color = theme.DANGER if mode == "danger" else theme.TEXT_MUTE
        self.agent_control_note.setText(text)
        self.agent_control_note.setStyleSheet(f"color:{color}; font-size:8pt;")
    def _restart_admin(self) -> None:
        if is_admin():
            QMessageBox.information(
                self, "Administrator",
                "LocalForge is already running as administrator.",
            )
            return
        self._save()
        if self.result() != QDialog.Accepted:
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

    def _load(self) -> None:
        c = self.ctx.config
        self.token.setText(str(c.get("hf_token") or ""))
        if features.cloud_enabled():
            self._loading = True
            self.cloud_base_url.setText(str(c.get("cloud_base_url") or ""))
            self.cloud_api_key.setText(str(c.get("cloud_api_key") or ""))
            self.cloud_model.setText(str(c.get("cloud_model") or ""))
            self._loading = False
            self._load_cloud_provider(c)
        self.model_dir.setText(str(app_config.resolve_model_dir(c.get("model_dir"))))
        idx = self.backend.findText(str(c.get("backend") or "auto"))
        self.backend.setCurrentIndex(max(0, idx))
        self.port.setValue(int(c.get("port", 8731)))
        self.threads.setValue(int(c.get("threads", 8)))
        self.ctx_size.setValue(int(c.get("ctx", 4096)))
        self.ngl.setValue(int(c.get("ngl", 0)))
        self.system_prompt.setPlainText(str(c.get("system_prompt") or ""))
        self.workspace.setText(str(c.get("workspace") or ""))
        idx = self.routing.findText(str(c.get("routing") or "auto"))
        self.routing.setCurrentIndex(max(0, idx))
        self.fast_chars.setValue(int(c.get("fast_chars", 140)))
        self.think_chars.setValue(int(c.get("think_chars", 260)))
        self.fast_tokens.setValue(int(c.get("fast_max_tokens", 320)))
        self.think_tokens.setValue(int(c.get("think_max_tokens", 1536)))
        self.agent_tokens.setValue(int(c.get("agent_max_tokens", 1024)))
        self.think_budget.setValue(int(c.get("think_budget_tokens", 512)))
        self.fast_agent.setChecked(bool(c.get("fast_agent", True)))
        self.show_reasoning.setChecked(bool(c.get("show_reasoning", True)))
        self.agent_admin.setChecked(bool(c.get("agent_admin", False)))
        control_mode = str(c.get("agent_control") or "ask").lower()
        if control_mode == "danger" and not features.elevation_enabled():
            control_mode = "auto"
        self.agent_control.setCurrentText(
            {
                "off": "OFF",
                "ask": "ASK",
                "auto": "FULL",
                "danger": "DANGEROUS!",
            }.get(control_mode, "ASK")
        )
        self._sync_control_note()
        self.think_directive.setText(str(c.get("think_directive") or ""))
        self.fast_directive.setText(str(c.get("fast_directive") or ""))
        self._refresh_admin_state()
        if features.account_enabled():
            self._refresh_account_ui()
        if not features.cloud_enabled():
            return
        cached_models = c.get("cloud_models")
        if isinstance(cached_models, list):
            model_ids = [
                item for item in cached_models
                if isinstance(item, str) and item.strip()
            ]
        else:
            model_ids = []
        current_model = str(c.get("cloud_model") or "").strip()
        if current_model and current_model not in model_ids:
            model_ids.append(current_model)
        self._populate_api_models(
            model_ids,
            c.get("cloud_model_metadata") or {},
            current_model=current_model,
        )
        if model_ids:
            self.api_model_status.setText(
                f"{len(model_ids)} cached model(s). Run a scan to refresh the list."
            )

    # ------------------------------------------------------------ provider
    def _provider_changed(self, _index: int = -1) -> None:
        """A provider was picked: fill in its URL unless the user typed one."""
        if self._loading:
            return
        provider_id = str(self.cloud_provider.currentData() or "auto")
        if provider_id == "auto":
            self._apply_detected_provider()
            return
        provider = providers.provider_by_id(provider_id)
        if provider is None:
            return
        if provider.base_url:
            self._set_base_url(provider.base_url)
        elif self._is_replaceable_url():
            # A custom provider: drop an auto-filled URL, keep a typed one.
            self.cloud_base_url.clear()
            self._auto_url = ""
        self._refresh_key_hint()

    def _key_changed(self, _text: str = "") -> None:
        """The key changed: in AUTO mode the key format picks the provider."""
        if self._loading:
            return
        if str(self.cloud_provider.currentData() or "auto") == "auto":
            self._apply_detected_provider()
        else:
            self._refresh_key_hint()

    def _apply_detected_provider(self) -> None:
        """Fill the URL from the API key format, if the key names a provider."""
        provider = providers.detect_provider(self.cloud_api_key.text().strip())
        if provider is not None and provider.base_url and self._is_replaceable_url():
            self._set_base_url(provider.base_url)
        self._refresh_key_hint()

    def _is_replaceable_url(self) -> bool:
        """True when the URL field holds a value LocalForge may replace.

        A URL the user typed by hand is never overwritten; an empty field or
        one LocalForge filled in itself is.
        """
        current = self.cloud_base_url.text().strip().rstrip("/").lower()
        if not current:
            return True
        if current == self._auto_url.strip().rstrip("/").lower():
            return True
        return current in providers.PRESET_BASE_URLS

    def _set_base_url(self, url: str) -> None:
        self.cloud_base_url.setText(url)
        self._auto_url = url

    def _refresh_key_hint(self) -> None:
        """One line about the key format and the provider it points at."""
        key = self.cloud_api_key.text().strip()
        selected = str(self.cloud_provider.currentData() or "auto")
        detected = providers.detect_provider(key)
        if selected == "auto":
            self.cloud_key_hint.setText(providers.describe_key(key))
            return
        provider = providers.provider_by_id(selected)
        label = provider.label if provider is not None else selected
        if detected is None:
            self.cloud_key_hint.setText(
                f"Provider: {label}. The key is sent unchanged."
            )
        elif detected.id != selected and detected.id != "sk-generic":
            self.cloud_key_hint.setText(
                f"Provider: {label}. This key looks like a {detected.label} key."
            )
        else:
            self.cloud_key_hint.setText(
                f"Provider: {label}. {providers.describe_key(key)}"
            )

    def _load_cloud_provider(self, config) -> None:
        """Restore the provider picker without touching the saved URL."""
        self._loading = True
        try:
            saved_url = str(config.get("cloud_base_url") or "").strip().rstrip("/")
            # Re-apply the stored URL: the key handler may have changed it.
            self.cloud_base_url.setText(saved_url)
            saved_id = str(config.get("cloud_provider") or "auto").strip().lower()
            provider = providers.provider_by_id(saved_id)
            chosen_id = saved_id
            if provider is not None and provider.base_url:
                if saved_url and saved_url.lower() != provider.base_url.rstrip("/").lower():
                    # The URL was edited by hand - keep it and show it as custom.
                    chosen_id = providers.CUSTOM_PROVIDER_ID
            elif saved_id not in ("auto", providers.CUSTOM_PROVIDER_ID):
                chosen_id = "auto"
            if saved_id == "auto" and saved_url:
                # Older configurations have no provider id: match the URL.
                for candidate in providers.PROVIDERS:
                    if candidate.base_url and candidate.base_url.rstrip("/").lower() == saved_url.lower():
                        chosen_id = candidate.id
                        break
            index = self.cloud_provider.findData(chosen_id)
            if index < 0:
                index = self.cloud_provider.findData("auto")
            self.cloud_provider.setCurrentIndex(index)
            preset = providers.provider_by_id(str(self.cloud_provider.currentData() or ""))
            self._auto_url = preset.base_url if preset is not None else ""
            if not saved_url:
                # Nothing was stored: the key format may still name the provider.
                detected = providers.detect_provider(self.cloud_api_key.text().strip())
                if detected is not None and detected.base_url:
                    self.cloud_base_url.setText(detected.base_url)
                    self._auto_url = detected.base_url
        finally:
            self._loading = False
        self._refresh_key_hint()

    def _populate_api_models(
        self,
        model_ids: list[str],
        metadata: dict,
        *,
        current_model: str = "",
    ) -> None:
        self.api_model_table.setRowCount(0)
        if not isinstance(metadata, dict):
            metadata = {}
        for model_id in model_ids:
            row = self.api_model_table.rowCount()
            self.api_model_table.insertRow(row)
            model_meta = metadata.get(model_id, {})
            if not isinstance(model_meta, dict):
                model_meta = {}

            use_item = QTableWidgetItem()
            use_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            use_item.setCheckState(Qt.Checked)
            self.api_model_table.setItem(row, 0, use_item)

            name_item = QTableWidgetItem(model_id)
            name_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.api_model_table.setItem(row, 1, name_item)

            for column, key in ((2, "thinking"), (3, "vision")):
                item = QTableWidgetItem()
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.Checked if model_meta.get(key) else Qt.Unchecked
                )
                self.api_model_table.setItem(row, column, item)

            profile = QComboBox()
            profile.addItems(["normal", "compact"])
            profile.setMinimumWidth(110)
            selected_profile = model_meta.get("profile", "normal")
            profile.setCurrentText(
                selected_profile if selected_profile in ("normal", "compact") else "normal"
            )
            self.api_model_table.setCellWidget(row, 4, profile)

            if model_id == current_model:
                self.api_model_table.selectRow(row)
        if model_ids and self.api_model_table.currentRow() < 0:
            self.api_model_table.selectRow(0)

    def _scan_api_models(self) -> None:
        from ...core.cloud_engine import CloudEngine
        from ..context import run_async

        base_url = self.cloud_base_url.text().strip()
        api_key = self.cloud_api_key.text().strip()
        self.api_scan_btn.setEnabled(False)
        self.api_model_status.setText("Loading the model list and checking the key…")
        self._api_scan_task = run_async(
            lambda: CloudEngine.scan_models_detailed(base_url, api_key),
            on_done=self._api_models_scanned,
            on_error=self._api_models_scan_failed,
            parent=self,
        )

    def _api_models_scanned(self, report: dict) -> None:
        model_ids = list(report.get("models") or [])
        metadata = self.ctx.config.get("cloud_model_metadata") or {}
        current_model = str(self.cloud_model.text() or "").strip()
        self._populate_api_models(
            model_ids, metadata, current_model=current_model
        )
        if report.get("public_catalog"):
            # The catalog answered without the key, so the scan proved the
            # URL works but never exercised the key itself.
            self.api_model_status.setText(
                f"Found {len(model_ids)} model(s). This provider publishes its "
                "catalog to everyone, so the key was not exercised - run TEST "
                "MODEL to check it. Review the list, then Save Settings."
            )
        else:
            self.api_model_status.setText(
                f"Provider check passed. Found {len(model_ids)} model(s). Review the list, "
                "then Save Settings."
            )
        self.api_scan_btn.setEnabled(True)

    def _api_models_scan_failed(self, error: str) -> None:
        detail = error.splitlines()[0] if error else "Unknown error"
        self.api_model_status.setText(f"Model scan failed: {detail}")
        self.api_scan_btn.setEnabled(True)

    def _select_all_api_models(self) -> None:
        for row in range(self.api_model_table.rowCount()):
            item = self.api_model_table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.Checked)

    def _api_test_model(self) -> str:
        """The model the test send should use: the selected table row, else MODEL."""
        row = self.api_model_table.currentRow()
        if row >= 0:
            model_item = self.api_model_table.item(row, 1)
            use_item = self.api_model_table.item(row, 0)
            if model_item is not None and (
                use_item is None or use_item.checkState() == Qt.Checked
            ):
                model_id = model_item.text().strip()
                if model_id:
                    return model_id
        return self.cloud_model.text().strip()

    def _test_api_model(self) -> None:
        from ...core.cloud_engine import CloudEngine
        from ..context import run_async

        base_url = self.cloud_base_url.text().strip()
        api_key = self.cloud_api_key.text().strip()
        if not base_url:
            QMessageBox.warning(
                self, "API URL required",
                "Enter the provider's API base URL on the CLOUD tab first.",
            )
            return
        model = self._api_test_model()
        if not model:
            QMessageBox.warning(
                self, "Model required",
                "Scan the model list and select a row, or type a model ID on the "
                "CLOUD tab, before running the test send.",
            )
            return

        self.api_test_btn.setEnabled(False)
        self.api_test_status.setText(f"Sending one test prompt to {model}…")
        self._api_test_task = run_async(
            lambda: CloudEngine.test_chat(base_url, api_key, model),
            on_done=self._api_test_finished,
            on_error=self._api_test_failed,
            parent=self,
        )

    def _api_test_finished(self, result: dict) -> None:
        self.api_test_btn.setEnabled(True)
        model = str(result.get("model") or "model")
        elapsed = float(result.get("elapsed") or 0.0)
        usage = result.get("usage") or {}
        tokens = ""
        if isinstance(usage, dict) and usage.get("total_tokens"):
            tokens = f" · {usage['total_tokens']} tokens"
        reply = str(result.get("reply") or "").strip()
        if reply:
            shown = reply if len(reply) <= 140 else reply[:137] + "…"
            shown = " ".join(shown.split())
            self.api_test_status.setText(
                f"{model} is online · replied in {elapsed:.2f} s{tokens} · “{shown}”"
            )
        else:
            self.api_test_status.setText(
                f"{model} is online · replied in {elapsed:.2f} s{tokens} · the "
                "provider returned no text (reasoning models may do this)."
            )

    def _api_test_failed(self, error: str) -> None:
        self.api_test_btn.setEnabled(True)
        detail = error.splitlines()[0] if error else "Unknown error"
        self.api_test_status.setText(f"Test send failed: {detail}")

    def _save(self) -> None:
        c = self.ctx.config
        cloud_url = self.cloud_base_url.text().strip().rstrip("/")
        if not cloud_url:
            # The key format may still name the provider (sk-or- -> OpenRouter).
            cloud_url = providers.base_url_for_key(self.cloud_api_key.text().strip())
        cloud_model = self.cloud_model.text().strip()
        model_ids: list[str] = []
        metadata: dict[str, dict[str, object]] = {}
        selected_row = self.api_model_table.currentRow()
        if selected_row >= 0:
            selected_model = self.api_model_table.item(selected_row, 1)
            selected_use = self.api_model_table.item(selected_row, 0)
            if (
                selected_model is not None
                and selected_use is not None
                and selected_use.checkState() == Qt.Checked
            ):
                cloud_model = selected_model.text().strip()
        for row in range(self.api_model_table.rowCount()):
            model_item = self.api_model_table.item(row, 1)
            if model_item is None:
                continue
            model_id = model_item.text().strip()
            use_item = self.api_model_table.item(row, 0)
            thinking_item = self.api_model_table.item(row, 2)
            vision_item = self.api_model_table.item(row, 3)
            profile_widget = self.api_model_table.cellWidget(row, 4)
            metadata[model_id] = {
                "thinking": bool(thinking_item and thinking_item.checkState() == Qt.Checked),
                "vision": bool(vision_item and vision_item.checkState() == Qt.Checked),
                "profile": profile_widget.currentText()
                if isinstance(profile_widget, QComboBox) else "normal",
            }
            if use_item is None or use_item.checkState() == Qt.Checked:
                model_ids.append(model_id)
        if self.api_model_table.rowCount() and not model_ids:
            QMessageBox.warning(
                self, "Model required",
                "Include at least one provider model before saving the catalog.",
            )
            return
        if model_ids and cloud_model not in model_ids:
            cloud_model = model_ids[0]
        if cloud_url or cloud_model:
            from urllib.parse import urlparse
            parsed = urlparse(cloud_url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                QMessageBox.warning(
                    self, "Invalid API URL",
                    "Enter a valid HTTP or HTTPS cloud API base URL.",
                )
                return
            if not cloud_model:
                QMessageBox.warning(
                    self, "Model required",
                    "Enter the model ID used by your cloud API.",
                )
                return
        c.set("hf_token", self.token.text().strip())
        if features.cloud_enabled():
            c.set("cloud_base_url", cloud_url)
            c.set("cloud_api_key", self.cloud_api_key.text().strip())
            c.set("cloud_model", cloud_model)
            c.set(
                "cloud_provider",
                str(self.cloud_provider.currentData() or "auto"),
            )
            c.set(
                "cloud_models",
                model_ids if self.api_model_table.rowCount() else None,
            )
            c.set("cloud_model_metadata", metadata)
        c.set("model_dir", str(app_config.resolve_model_dir(self.model_dir.text())))
        c.set("backend", self.backend.currentText())
        c.set("port", self.port.value())
        c.set("threads", self.threads.value())
        c.set("ctx", self.ctx_size.value())
        c.set("ngl", self.ngl.value())
        c.set("system_prompt", self.system_prompt.toPlainText().strip())
        c.set("workspace", self.workspace.text().strip())
        if features.router_enabled():
            c.set("routing", self.routing.currentText())
            c.set("fast_chars", self.fast_chars.value())
            c.set("think_chars", self.think_chars.value())
            c.set("fast_max_tokens", self.fast_tokens.value())
            c.set("think_max_tokens", self.think_tokens.value())
            c.set("agent_max_tokens", self.agent_tokens.value())
            c.set("think_budget_tokens", self.think_budget.value())
            c.set("fast_agent", self.fast_agent.isChecked())
            c.set("show_reasoning", self.show_reasoning.isChecked())
            c.set("think_directive", self.think_directive.text().strip())
            c.set("fast_directive", self.fast_directive.text().strip())
        control_mode = self._control_mode()
        if (
            control_mode == "danger"
            and str(c.get("agent_control") or "ask").lower() != "danger"
        ):
            answer = QMessageBox.warning(
                self,
                "Enable DANGEROUS! mode?",
                "DANGEROUS! allows the agent to write and delete files outside "
                "the workspace, including system folders when LocalForge is "
                "elevated.\n\nOnly enable it when you intend to hand over the "
                "machine.",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        self.ctx.set_admin(self.agent_admin.isChecked())
        self.ctx.set_control(control_mode)
        self.ctx.set_token(self.token.text().strip())
        try:
            app_config.resolve_model_dir(c.get("model_dir")).mkdir(
                parents=True, exist_ok=True)
        except OSError:
            pass
        self.accept()


class FirstRunTutorial(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("LocalForge · Quick-start tutorial")
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)
        title = QLabel("Your first LocalForge session")
        title.setStyleSheet(
            f"color:{theme.ACCENT}; font-size:12pt; font-weight:700;"
        )
        root.addWidget(title)

        guide = QLabel(
            "<b>1. Find a model</b><br>"
            "Open HUB EXPLORER and download a GGUF model that fits your hardware."
            "<br><br><b>2. Choose an engine</b><br>"
            "The LOCALFORGE engine runs your GGUF weights through llama-server."
            "<br><br><b>3. Start chatting</b><br>"
            "Select a model and press LOAD. AUTO can find and load a model for you."
            "<br><br><b>Tip: command line</b><br>"
            "If you selected the CLI in setup, open a terminal and run "
            "<code>localforge --help</code>."
        )
        guide.setWordWrap(True)
        guide.setTextFormat(Qt.RichText)
        root.addWidget(guide)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Ok).setText("Start using LocalForge")
        buttons.accepted.connect(self.accept)
        root.addWidget(buttons)


class ApprovalDialog(QDialog):
    def __init__(self, tool: str, args: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Tool authorisation")
        self.setMinimumWidth(560)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(8)

        head = QLabel(f"The agent wants to run  {tool}")
        head.setFont(theme.mono(11, bold=True))
        head.setStyleSheet(f"color:{theme.WARN};")
        root.addWidget(head)

        body = QPlainTextEdit()
        body.setReadOnly(True)
        body.setFont(theme.mono(9))
        body.setPlainText(json.dumps(args, indent=2, ensure_ascii=False))
        body.setMinimumHeight(160)
        root.addWidget(body)

        self.always = QCheckBox("Always allow this tool for the rest of the session")
        root.addWidget(self.always)

        row = QHBoxLayout()
        row.addStretch(1)
        deny = QPushButton("DENY")
        deny.setProperty("variant", "ghost")
        allow = QPushButton("ALLOW")
        allow.setProperty("variant", "primary")
        deny.clicked.connect(self.reject)
        allow.clicked.connect(self.accept)
        row.addWidget(deny)
        row.addWidget(allow)
        root.addLayout(row)


class CommandPalette(QDialog):
    def __init__(self, actions: list[tuple[str, str, Callable[[], None]]], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Command palette")
        self.setMinimumWidth(520)
        self.actions = actions
        self._chosen: Callable[[], None] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        self.search = QLineEdit()
        self.search.setPlaceholderText("type a command…")
        self.search.setFont(theme.mono(10))
        root.addWidget(self.search)

        self.listw = QListWidget()
        self.listw.setFont(theme.mono(9))
        root.addWidget(self.listw, 1)

        for title, hint, fn in actions:
            item = QListWidgetItem(f"{title:<34}  {hint}")
            item.setData(Qt.UserRole, fn)
            self.listw.addItem(item)

        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._run)
        self.listw.itemActivated.connect(self._run)

    def _filter(self, text: str) -> None:
        needle = text.lower().strip()
        for i in range(self.listw.count()):
            item = self.listw.item(i)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def _run(self) -> None:
        item = self.listw.currentItem()
        if item is None:
            for i in range(self.listw.count()):
                if not self.listw.item(i).isHidden():
                    item = self.listw.item(i)
                    break
        if item is not None:
            fn = item.data(Qt.UserRole)
            self.accept()
            if fn:
                fn()
