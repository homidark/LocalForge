"""Central log bus: stdlib logging + in-memory ring buffer + listeners."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")


@dataclass(frozen=True)
class LogRecord:
    ts: float
    level: str
    source: str
    message: str

    @property
    def clock(self) -> str:
        return time.strftime("%H:%M:%S", time.localtime(self.ts))


class LogBus:
    """Fan-out log sink. Listeners are called from the emitting thread."""

    def __init__(self, capacity: int = 4000) -> None:
        self._lock = threading.Lock()
        self._buffer: list[LogRecord] = []
        self._capacity = capacity
        self._listeners: list[Callable[[LogRecord], None]] = []

    def subscribe(self, fn: Callable[[LogRecord], None]) -> None:
        with self._lock:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def unsubscribe(self, fn: Callable[[LogRecord], None]) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def history(self) -> list[LogRecord]:
        with self._lock:
            return list(self._buffer)

    def emit(self, level: str, source: str, message: str) -> None:
        rec = LogRecord(time.time(), level.upper(), source, str(message))
        with self._lock:
            self._buffer.append(rec)
            if len(self._buffer) > self._capacity:
                del self._buffer[: len(self._buffer) - self._capacity]
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(rec)
            except Exception:
                pass

    # convenience
    def debug(self, source: str, msg: str) -> None:
        self.emit("DEBUG", source, msg)

    def info(self, source: str, msg: str) -> None:
        self.emit("INFO", source, msg)

    def warn(self, source: str, msg: str) -> None:
        self.emit("WARN", source, msg)

    def error(self, source: str, msg: str) -> None:
        self.emit("ERROR", source, msg)


class _StdlibBridge(logging.Handler):
    def __init__(self, bus: LogBus, source: str) -> None:
        super().__init__()
        self.bus = bus
        self.source = source

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = record.levelname.upper()
            if level == "WARNING":
                level = "WARN"
            if level not in LEVELS:
                level = "INFO"
            self.bus.emit(level, self.source, record.getMessage())
        except Exception:
            pass


def attach_stdlib(bus: LogBus, source: str = "python", level: int = logging.INFO) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(_StdlibBridge(bus, source))


BUS = LogBus()
