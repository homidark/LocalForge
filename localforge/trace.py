"""Startup timing probes.

Set ``LOCALFORGE_TRACE=1`` to record milestones to
``%LOCALAPPDATA%\\LocalForge\\logs\\startup.log``. The first mark of a process
truncates the file, so each launch produces a fresh trace.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from .brand import state_dir

_START = time.perf_counter()
_ENABLED = bool(os.environ.get("LOCALFORGE_TRACE"))
_initialised = False


def _log_path() -> Path:
    home = os.environ.get("LOCALFORGE_HOME")
    base = Path(home) if home else Path(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    ) / "LocalForge"
    logs = state_dir(base) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return logs / "startup.log"


def mark(label: str) -> None:
    """Append a timestamped milestone (no-op unless tracing is enabled)."""
    if not _ENABLED:
        return
    global _initialised
    try:
        path = _log_path()
        mode = "a"
        if not _initialised:
            _initialised = True
            mode = "w"
        with open(path, mode, encoding="utf-8") as fh:
            fh.write(f"{time.perf_counter() - _START:7.3f}s  {label}\n")
    except Exception:
        pass
