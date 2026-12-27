"""Shared application context and background task helper."""

from __future__ import annotations

import shutil
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from ..config import Config
from ..core.agent import Agent
from ..core.downloader import DownloadManager
from ..core.engines import EngineManager
from ..core.hardware import HardwareProfile, probe, recommend_backend
from ..core.hf import HFClient
from ..core.runtime import LlamaRuntime, scan_models
from ..core.tools import ToolRuntime
from ..logbus import LogBus


@dataclass
class AppContext:
    config: Config
    log: LogBus
    hf: HFClient
    profile: HardwareProfile
    runtime: LlamaRuntime
    downloads: DownloadManager
    tools: ToolRuntime
    agent: Agent
    profile_version: int = 0

    @classmethod
    def bootstrap(cls, config: Config, log: LogBus) -> "AppContext":
        hf = HFClient(token=config.get("hf_token", ""), log=log)
        runtime = EngineManager(log=log, config=config)
        downloads = DownloadManager(log=log)
        tools = ToolRuntime(
            workspace=config.workspace,
            policy=config.get("tool_policy") or {},
            log=log,
            control=str(config.get("agent_control") or "ask"),
            admin=bool(config.get("agent_admin", False)),
        )
        agent = Agent(runtime=runtime, tools=tools, log=log)
        ctx = cls(
            config=config,
            log=log,
            hf=hf,
            profile=HardwareProfile(),
            runtime=runtime,
            downloads=downloads,
            tools=tools,
            agent=agent,
        )
        # The hardware probe queries WMI and nvidia-smi - it takes seconds.
        # Run it in the background so the window appears immediately.
        ctx.probe_async()
        return ctx

    def probe_async(self) -> None:
        """Probe the hardware off the GUI thread."""
        def work() -> None:
            prof = probe(self.log)
            self.profile = prof
            self.profile_version += 1
            self.log.info("hardware", prof.summary())

        threading.Thread(target=work, daemon=True).start()

    def refresh_hardware(self) -> HardwareProfile:
        prof = probe(self.log)
        self.profile = prof
        self.profile_version += 1
        return prof

    def wait_for_profile(self, timeout: float = 5.0) -> HardwareProfile:
        """Block until the background probe has landed (worker threads only)."""
        deadline = time.time() + timeout
        while self.profile_version == 0 and time.time() < deadline:
            time.sleep(0.05)
        return self.profile

    def preferred_backend(self) -> str:
        wanted = str(self.config.get("backend") or "auto")
        if wanted != "auto":
            return wanted
        return recommend_backend(self.profile)

    def installed_models(self):
        """Models the active engine can run (GGUF files or Ollama models)."""
        return self.runtime.list_models()

    def engine_name(self) -> str:
        return self.runtime.name

    def select_engine(self, name: str) -> bool:
        return self.runtime.select(name)

    def auto_install_best_model(self, on_progress=None, on_done=None,
                                query: str = "", candidates: int = 8) -> str:
        """Download the model that best fits this machine, then report the path.

        Used when the localforge engine is selected but no weights are on disk:
        the app finds the best fitting quant for the current hardware, fetches
        it and starts it - no manual picking required.

        The Hub search does not carry file sizes, so the most promising repos
        are resolved with `model_info` before they are scored.
        """
        from ..core.recommend import rank_model

        def work() -> str:
            on_progress and on_progress("searching the hub for a model that fits", 0.0)
            models, _cursor = self.hf.search(query, library="gguf",
                                            task="text-generation",
                                            sort="downloads", limit=40)
            if not models:
                raise RuntimeError("no GGUF models found on the hub")

            best_model = None
            best_fit = None
            for model in models[:max(1, candidates) * 3]:
                try:
                    info = self.hf.model_info(model.id)
                except Exception:
                    continue
                if info.params_b is None:
                    info.params_b = model.params_b
                for fit in rank_model(info, self.profile):
                    if best_fit is None or fit.score > best_fit.score:
                        best_model, best_fit = info, fit
                if best_fit is not None and best_fit.score >= 0.95:
                    break
            if best_fit is None or best_model is None:
                raise RuntimeError("no model fits this machine")

            f = best_fit.file
            dest = Path(self.config.model_dir) / best_model.id.replace("/", "__")
            shards = self.hf.split_files(best_model.id, f)
            required_bytes = sum(shard.size for shard in shards)
            space_path = dest.parent
            while not space_path.exists():
                space_path = space_path.parent
            free_bytes = shutil.disk_usage(space_path).free
            if required_bytes > free_bytes:
                raise RuntimeError(
                    f"model needs {required_bytes / (1024 ** 3):.1f} GB of disk "
                    f"space, but only {free_bytes / (1024 ** 3):.1f} GB is free"
                )
            on_progress and on_progress(
                f"best fit: {best_model.short_name} · {f.quant} "
                f"({f.size_gb:.1f} GB) · {best_fit.badge}", 0.02)
            tasks = []
            for index, shard in enumerate(shards, 1):
                task = self.downloads.start(
                    repo_id=best_model.id,
                    filename=shard.name,
                    url=self.hf.download_url(best_model.id, shard.name),
                    dest_dir=dest,
                    headers=self.hf.auth_headers(),
                    on_update=lambda d, i=index: on_progress and on_progress(
                        f"downloading shard {i}/{len(shards)}: {d.filename}",
                        ((i - 1) + d.pct / 100.0) / max(1, len(shards)),
                    ),
                )
                tasks.append(task)
            # The downloads run in worker threads - wait for every shard.
            import time as _time
            deadline = _time.time() + 7200
            while any(t.status in ("queued", "running") for t in tasks) and _time.time() < deadline:
                _time.sleep(0.25)
            failed = [t for t in tasks if t.status != "done"]
            if failed:
                raise RuntimeError(failed[0].error or f"download {failed[0].status}")
            path = Path(tasks[0].dest)
            if not path.exists():
                raise RuntimeError("download finished but the file is missing")
            on_done and on_done(str(path))
            return str(path)

        return work()

    def set_token(self, token: str) -> None:
        self.config.set("hf_token", token)
        self.hf.set_token(token)

    def set_policy(self, name: str, mode: str) -> None:
        self.config.set(f"tool_policy.{name}", mode)
        self.tools.policy[name] = mode

    def set_control(self, mode: str) -> None:
        """Set the global agent master switch: off / ask / auto / danger."""
        mode = (mode or "ask").lower()
        if mode not in ("off", "ask", "auto", "danger"):
            mode = "ask"
        self.config.set("agent_control", mode)
        self.tools.set_control(mode)

    def set_admin(self, enabled: bool) -> None:
        """Enable or disable elevated (Administrator) agent control."""
        self.config.set("agent_admin", bool(enabled))
        self.tools.set_admin(bool(enabled))


class LogBridge(QObject):
    """Marshals LogBus callbacks (any thread) onto the GUI thread."""

    record = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.record.connect(self._noop)

    @staticmethod
    def _noop(_rec) -> None:
        pass


class Task(QObject):
    """One-shot background job with Qt-signal delivery on the GUI thread."""

    done = Signal(object)
    failed = Signal(str)
    progress = Signal(object)

    _live: set["Task"] = set()

    def __init__(self, fn: Callable[[], Any], parent=None) -> None:
        super().__init__(parent)
        self._fn = fn

    def start(self) -> "Task":
        Task._live.add(self)

        def runner() -> None:
            try:
                result = self._fn()
                self.done.emit(result)
            except Exception as exc:
                self.failed.emit(f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}")
            finally:
                Task._live.discard(self)

        threading.Thread(target=runner, daemon=True).start()
        return self


def run_async(fn: Callable[[], Any],
              on_done: Callable[[Any], None] | None = None,
              on_error: Callable[[str], None] | None = None,
              parent: QObject | None = None) -> Task:
    task = Task(fn, parent=parent)
    if on_done:
        task.done.connect(on_done)
    if on_error:
        task.failed.connect(on_error)
    task.start()
    return task
