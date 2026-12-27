"""Engine manager.

LocalForge can talk to a local model through three engines:

  localforge -> llama-server over HTTP (the default, fastest)
  cmd        -> llama-cli.exe, a one-shot subprocess
  ollama     -> the Ollama service over HTTP
  cloud      -> a configured OpenAI-compatible API over HTTP

The manager keeps the same surface the chat panel and the agent already use
(`state`, `running`, `start`, `stop`, `warmup`, `stream_chat`), so switching
engines does not ripple through the UI.
"""

from __future__ import annotations

import importlib
import inspect
import threading
from pathlib import Path
from typing import Callable, Iterator

from .. import features
from .. import config as app_config
from ..logbus import LogBus
from .engine_types import ModelEntry, ServerState
from .runtime import LlamaRuntime

ENGINE_LABELS = {
    "localforge": "LOCALFORGE",
    "cmd": "CMD",
    "ollama": "OLLAMA",
    "cloud": "CLOUD",
}


class EngineManager:
    def __init__(self, log: LogBus | None = None, config=None) -> None:
        self.log = log or LogBus()
        self.config = config
        model_dir = None
        if config is not None:
            try:
                model_dir = app_config.resolve_model_dir(
                    getattr(config, "model_dir", None) or config.get("model_dir")
                )
            except Exception:
                model_dir = app_config.resolve_model_dir()
        self.llama = LlamaRuntime(log=self.log, model_dir=model_dir, config=config)
        self._engines: dict[str, object] = {"localforge": self.llama}

        for name, module, cls in (
            ("cmd", ".cmd_engine", "CmdEngine"),
            ("ollama", ".ollama_engine", "OllamaEngine"),
        ):
            try:
                mod = importlib.import_module(module, package=__package__)
                self._engines[name] = getattr(mod, cls)(log=self.log)
            except Exception as exc:      # the engine is optional
                self.log.warn("engine", f"{name} engine unavailable: {exc}")

        if features.cloud_enabled():
            try:
                mod = importlib.import_module(".cloud_engine", package=__package__)
                self._engines["cloud"] = getattr(mod, "CloudEngine")(
                    config=config, log=self.log
                )
            except Exception as exc:
                self.log.warn("engine", f"cloud engine unavailable: {exc}")

        self.name = "localforge"
        if config is not None:
            wanted = str(config.get("engine") or "localforge").lower()
            if wanted in self._engines:
                self.name = wanted

    # ----------------------------------------------------------------- info
    @property
    def active(self):
        return self._engines.get(self.name, self.llama)

    @property
    def label(self) -> str:
        return ENGINE_LABELS.get(self.name, self.name.upper())

    def available(self) -> list[str]:
        names = ("localforge", "cmd", "ollama", "cloud")
        return [n for n in names if n in self._engines]

    def select(self, name: str, *, persist: bool = True) -> bool:
        name = (name or "").lower().strip()
        if name not in self._engines or name == self.name:
            return name in self._engines
        try:
            self.active.stop()
        except Exception:
            pass
        self.name = name
        if persist and self.config is not None:
            self.config.set("engine", name)
            self.config.set("mode", "cloud" if name == "cloud" else "local")
        self.log.info("engine", f"engine -> {name}")
        return True

    # -------------------------------------------------- runtime-compatible API
    @property
    def state(self) -> ServerState:
        return self.active.state          # type: ignore[attr-defined]

    @property
    def running(self) -> bool:
        try:
            return bool(self.active.running)   # type: ignore[attr-defined]
        except Exception:
            return False

    def start(self, model: str, *, backend: str = "cpu", ctx: int = 4096,
              threads: int = 8, ngl: int = 0, port: int | None = None) -> None:
        if self.name == "localforge":
            self.llama.start(model, backend=backend, ctx=ctx, threads=threads,
                             ngl=ngl, port=port)
            return
        self.active.start(model, ctx=ctx)   # type: ignore[attr-defined]

    def stop(self) -> None:
        try:
            self.active.stop()                # type: ignore[attr-defined]
        except Exception as exc:
            self.log.warn("engine", f"stop failed: {exc}")

    def warmup(self, **kwargs) -> float:
        try:
            return float(self.active.warmup(**kwargs))   # type: ignore[attr-defined]
        except Exception as exc:
            self.log.warn("engine", f"warmup skipped: {exc}")
            return 0.0

    def stream_chat(self, messages: list[dict], **kwargs) -> Iterator[dict]:
        return self.active.stream_chat(messages, **kwargs)   # type: ignore[attr-defined]

    def list_models(self) -> list[ModelEntry]:
        try:
            return list(self.active.list_models())   # type: ignore[attr-defined]
        except Exception as exc:
            self.log.warn("engine", f"model list failed: {exc}")
            return []

    def install_model(self, model_id: str,
                      on_progress: Callable[[str, float], None] | None = None,
                      cancel=None) -> None:
        installer = getattr(self.active, "install_model", None)
        if installer is None:
            raise RuntimeError(f"the {self.name} engine cannot install models")
        try:
            supports_cancel = "cancel" in inspect.signature(installer).parameters
        except (TypeError, ValueError):
            supports_cancel = False
        if supports_cancel:
            installer(model_id, on_progress, cancel=cancel)
        else:
            installer(model_id, on_progress)

    def delete_model(self, model_id: str) -> bool:
        deleter = getattr(self.active, "delete_model", None)
        if deleter is None:
            raise RuntimeError(f"the {self.name} engine cannot delete models")
        return bool(deleter(model_id))

    def delete_models(self, model_ids: list[str]) -> tuple[int, list[str]]:
        deleted = 0
        errors: list[str] = []
        for mid in model_ids:
            try:
                if self.delete_model(mid):
                    deleted += 1
            except Exception as exc:
                errors.append(f"{mid}: {exc}")
        return deleted, errors

    # ------------------------------------------------------ llama.cpp specific
    def list_backends(self) -> list[str]:
        return self.llama.list_backends()

    def install_backend(self, backend: str = "cpu",
                        on_progress: Callable[[str, float], None] | None = None) -> Path:
        return self.llama.install_backend(backend, on_progress)

    def backend_dir(self, backend: str) -> Path:
        return self.llama.backend_dir(backend)

    def models(self) -> list[str]:
        return self.llama.models()
