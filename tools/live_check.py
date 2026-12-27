"""Boot the real window, let instant-load happen, then report + capture."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.pop("LOCALFORGE_OFFSCREEN", None)
os.environ["QT_QPA_PLATFORM"] = "windows"

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from localforge.config import Config  # noqa: E402
from localforge.logbus import BUS  # noqa: E402
from localforge.ui.context import AppContext  # noqa: E402
from localforge.ui.main_window import MainWindow  # noqa: E402
from localforge.ui.theme import apply_theme  # noqa: E402

OUT = ROOT / "assets" / "preview.png"
T0 = time.time()
SEEN: list[str] = []


def main() -> int:
    app = QApplication(sys.argv)
    apply_theme(app)
    ctx = AppContext.bootstrap(Config(), BUS)
    win = MainWindow(ctx, BUS)
    win.show()

    def watch() -> None:
        chat = win.chat
        badge = chat.state_badge.text() if hasattr(chat, "state_badge") else "?"
        loaded = ctx.runtime.running
        seen = f"{time.time() - T0:5.1f}s badge={badge} running={loaded}"
        if seen not in SEEN:
            SEEN.append(seen)
            print(seen, flush=True)

    timer = QTimer()
    timer.timeout.connect(watch)
    timer.start(400)

    def finish() -> None:
        chat = win.chat
        print(f"final badge={chat.state_badge.text()} "
              f"route={chat.route_badge.text()} "
              f"uptime={ctx.runtime.state.uptime_s:.1f}s "
              f"warm={getattr(ctx.runtime.state, 'warm', None)}")
        print(f"model={os.path.basename(ctx.runtime.state.model_path or '')}")
        win.grab().save(str(OUT), "PNG")
        print("saved", OUT)
        ctx.runtime.stop()
        app.quit()

    QTimer.singleShot(16000, finish)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
