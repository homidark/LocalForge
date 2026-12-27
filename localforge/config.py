"""Persistent configuration and on-disk locations."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .brand import state_dir


def _home() -> Path:
    env = os.environ.get("LOCALFORGE_HOME")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "LocalForge"


ROOT = _home()

# Models and the llama.cpp runtime are shared by every installed build, so
# a clone reuses the library the user already downloaded.
MODELS_DIR = ROOT / "models"
RUNTIME_DIR = ROOT / "runtime"

# Settings, chats, logs and workspace belong to one build. A branded clone
# keeps them in its own folder so it never overwrites the release it was
# cloned from.
STATE_DIR = state_dir(ROOT)
LOGS_DIR = STATE_DIR / "logs"
CACHE_DIR = STATE_DIR / "cache"
WORKSPACE_DIR = STATE_DIR / "workspace"
CONFIG_FILE = STATE_DIR / "config.json"
CHATS_FILE = STATE_DIR / "chats.json"
ACCOUNT_FILE = STATE_DIR / "account.dat"

for _d in (ROOT, MODELS_DIR, RUNTIME_DIR, STATE_DIR, LOGS_DIR, CACHE_DIR, WORKSPACE_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def resolve_model_dir(value: Any = None) -> Path:
    """The folder weights live in, tolerating an empty or stale setting.

    An install or an update can leave ``model_dir`` blank (or ``"."``), and
    scanning the current directory instead of the library is exactly how
    downloaded GGUFs "disappear" from the list. Anything unusable falls back
    to the shared default library.
    """
    text = str(value or "").strip()
    if not text or text == ".":
        return MODELS_DIR
    try:
        path = Path(text).expanduser()
    except (OSError, ValueError):
        return MODELS_DIR
    return path


def known_model_roots() -> list[Path]:
    """Weight folders of other local-inference apps already on this PC.

    A user who has downloaded GGUFs with LM Studio (or another local tool)
    expects LocalForge's library to see them too instead of showing an empty
    list. Only the well-known per-user locations are probed.
    """
    try:
        home = Path.home()
    except (OSError, RuntimeError):
        return []
    candidates = (
        home / ".lmstudio" / "models",
        home / ".cache" / "lm-studio" / "models",
        home / ".kiro" / "crew" / "models",
    )
    return [path for path in candidates if path.is_dir()]


def _defaults() -> dict[str, Any]:
    return {
        "engine": "localforge",     # localforge | cmd | ollama | cloud
        "mode": "local",             # local | cloud
        "cloud_base_url": "",
        "cloud_api_key": "",
        "cloud_model": "",
        "cloud_provider": "auto",    # auto | <provider id> | custom
        "cloud_models": None,
        "cloud_model_metadata": {},
        "hf_token": "",
        "model_dir": str(MODELS_DIR),
        "backend": "auto",          # auto | cpu | vulkan | openvino
        "port": 8731,
        "threads": max(1, (os.cpu_count() or 4)),
        "ctx": 4096,
        "ngl": 0,                   # gpu layers
        "temp": 0.7,
        "top_p": 0.9,
        "top_k": 40,
        "min_p": 0.05,
        "repeat_penalty": 1.1,
        "max_tokens": 1024,
        "system_prompt": (
            "You are LocalForge, a terse and precise assistant. Answer directly. "
            "Use the provided tools when the task "
            "requires touching the filesystem or the shell, and never invent tool output."
        ),
        "agent_enabled": False,
        "agent_control": "ask",      # master: off | ask | auto | danger
        "agent_admin": False,        # expose shell_admin / elevated control
        "tool_policy": {
            "shell": "ask",
            "shell_admin": "ask",
            "read_file": "auto",
            "write_file": "ask",
            "list_dir": "auto",
            "system_info": "auto",
            "http_get": "ask",
            "python_eval": "ask",
            # screen + input control
            "screen_info": "auto",
            "screen_list_windows": "auto",
            "screen_focus_window": "ask",
            "screen_move_window": "ask",
            "screen_screenshot": "ask",
            "screen_mouse": "ask",
            "screen_keyboard": "ask",
            "screen_clipboard": "ask",
        },
        "workspace": str(WORKSPACE_DIR),
        "last_model": "",
        "instant_load": True,       # auto-load last model at startup
        "routing": "auto",          # auto | fast | think
        "fast_chars": 140,          # <= this and simple -> answer immediately
        "think_chars": 260,         # > this -> thinking pass
        "fast_max_tokens": 320,
        "think_max_tokens": 1536,   # THINK needs headroom for reasoning + final answer
        "agent_max_tokens": 1024,   # fast computer-use turns need room for tool calls
        "think_budget_tokens": 512, # cap on reasoning tokens in THINK (0 = off, -1 = unlimited)
        "fast_agent": True,         # short prompts may act through computer tools
        "think_directive": "/think",     # prefix added to long prompts
        "fast_directive": "/no_think",   # prefix added to short prompts
        "show_reasoning": True,
        "search_source": "gguf",
        "download_type": "hf",       # hf | ollama
        "layout_geometry": "",
        "layout_state": "",
        "window_size": "",
        "first_run_tutorial_completed": False,
        "ui_skin": "auto",           # auto | workbench | terminal (next launch)
    }


class Config:
    """Thread-safe JSON-backed settings store with dotted-key access."""

    def __init__(self, path: Path = CONFIG_FILE) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._data = _defaults()
        self.load()

    # ---------------------------------------------------------------- io
    def load(self) -> None:
        with self._lock:
            try:
                if self.path.exists():
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        merged = _defaults()
                        merged.update(raw)
                        if isinstance(raw.get("tool_policy"), dict):
                            merged["tool_policy"] = {
                                **_defaults()["tool_policy"],
                                **raw["tool_policy"],
                            }
                        self._data = merged
            except Exception:
                # A corrupt config must never prevent the app from starting.
                self._data = _defaults()

    def save(self) -> None:
        with self._lock:
            try:
                payload = json.dumps(self._data, indent=2, ensure_ascii=False)
                tmp = self.path.with_suffix(".json.tmp")
                tmp.write_text(payload, encoding="utf-8")
                tmp.replace(self.path)
            except Exception:
                pass

    # -------------------------------------------------------------- access
    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            if "." in key:
                head, tail = key.split(".", 1)
                node = self._data.get(head)
                if isinstance(node, dict):
                    return node.get(tail, default)
                return default
            return self._data.get(key, default)

    def set(self, key: str, value: Any, save: bool = True) -> None:
        with self._lock:
            if "." in key:
                head, tail = key.split(".", 1)
                node = self._data.setdefault(head, {})
                if not isinstance(node, dict):
                    node = {}
                    self._data[head] = node
                node[tail] = value
            else:
                self._data[key] = value
            if save:
                self.save()

    def as_dict(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))

    # ------------------------------------------------------------- helpers
    @property
    def model_dir(self) -> Path:
        p = resolve_model_dir(self.get("model_dir"))
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError:
            return MODELS_DIR
        return p

    @property
    def workspace(self) -> Path:
        p = Path(self.get("workspace") or WORKSPACE_DIR)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def sampling(self) -> dict[str, Any]:
        return {
            "temperature": float(self.get("temp", 0.7)),
            "top_p": float(self.get("top_p", 0.9)),
            "top_k": int(self.get("top_k", 40)),
            "min_p": float(self.get("min_p", 0.05)),
            "repeat_penalty": float(self.get("repeat_penalty", 1.1)),
            "max_tokens": int(self.get("max_tokens", 1024)),
        }
