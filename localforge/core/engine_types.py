"""Shared types for the runtime engines.

LocalForge can drive a local model through three different engines:

  localforge -> llama-server (HTTP, the default)
  cmd        -> llama-cli.exe (one-shot subprocess)
  ollama     -> the Ollama service (HTTP)

Every engine exposes the same surface so the chat panel and the agent do not
care which one is active.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class ServerState:
    running: bool = False
    loading: bool = False
    model_path: str = ""
    backend: str = ""
    port: int = 0
    started_at: float = 0.0
    error: str = ""
    warm: bool = False
    load_s: float = 0.0            # seconds from launch to model ready
    attached: bool = False         # reused a server that was already running

    @property
    def uptime_s(self) -> float:
        return time.time() - self.started_at if self.started_at else 0.0


@dataclass
class ModelEntry:
    """One model an engine can run."""

    id: str                        # engine specific handle (path or model name)
    name: str = ""                 # display name
    size_gb: float = 0.0
    path: str = ""                 # local file path, when there is one
    source: str = ""               # "localforge" | "ollama" | ...
    quant: str = ""
    params_b: float = 0.0
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name:
            self.name = self.id.rsplit("/", 1)[-1] or self.id
