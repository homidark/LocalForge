"""LocalForge entry point."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback

# Allow running both as `python run.py` and from the packaged build.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from localforge.trace import mark  # noqa: E402  (startup timing probes)

mark("run.py imported")


def _install_excepthook(log) -> None:
    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        log.error("app", text.replace("\n", " | ")[:2000])
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook


def _asset_path(name: str) -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    for base in (here, os.path.join(here, "_internal")):
        path = os.path.join(base, "assets", name)
        if os.path.exists(path):
            return path
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(prog="localforge", add_help=True)
    parser.add_argument("--selftest", action="store_true",
                        help="probe hardware and exit (no GUI)")
    parser.add_argument("--smoke", action="store_true",
                        help="build the window offscreen, then exit")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args()

    from localforge import __version__
    if args.version:
        from localforge import DISPLAY_NAME, VERSION_LABEL
        print(f"{DISPLAY_NAME} {VERSION_LABEL}")
        return 0

    from localforge.config import Config
    from localforge.logbus import BUS, attach_stdlib
    from localforge.core.hardware import probe, recommend_backend

    log = BUS
    attach_stdlib(log, "python")

    if args.selftest:
        prof = probe(log)
        payload = {
            "cpu": prof.cpu_name,
            "cores": f"{prof.physical_cores}C/{prof.logical_cores}T",
            "ram_total_gb": prof.ram_total_gb,
            "ram_available_gb": prof.ram_available_gb,
            "gpus": [
                {"name": g.name, "vram_gb": g.vram_gb, "vendor": g.vendor,
                 "backend": g.backend}
                for g in prof.gpus
            ],
            "vram_gb": prof.vram_gb,
            "fast_budget_gb": prof.fast_budget_gb,
            "max_budget_gb": prof.max_budget_gb,
            "disk_free_gb": prof.disk_free_gb,
            "recommended_backend": recommend_backend(prof),
        }
        print(json.dumps(payload, indent=2))
        return 0

    if args.smoke:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    # Read settings before Qt so first-run mode can be configured before the
    # engine manager is created.
    config = Config()
    mark("config loaded")
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QColor, QIcon
    from PySide6.QtCore import Qt
    from localforge.ui.theme import apply_theme
    from localforge import features
    from localforge import DISPLAY_NAME

    app = QApplication(sys.argv)
    app.setApplicationName(DISPLAY_NAME)
    app.setOrganizationName("LocalForge")
    mark("QApplication created")
    apply_theme(app)
    mark("theme applied")

    from localforge.ui.theme import ACCENT

    icon_ico = _asset_path("localforge.ico")
    if icon_ico:
        app.setWindowIcon(QIcon(icon_ico))

    from localforge.ui.context import AppContext
    ctx = AppContext.bootstrap(config, log)
    mark("context bootstrap (probe running)")
    from localforge.ui.main_window import MainWindow

    splash = None
    icon_png = _asset_path(
        "retro-logo.png" if features.crt_enabled() else "localforge.png"
    )
    if icon_png and not args.smoke:
        from PySide6.QtGui import QPixmap
        from PySide6.QtWidgets import QSplashScreen

        pixmap = QPixmap(icon_png).scaled(
            220, 220, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        splash = QSplashScreen(pixmap)
        splash.show()
        splash.showMessage(
            f"{DISPLAY_NAME}  ·  probing hardware…",
            Qt.AlignBottom | Qt.AlignHCenter,
            QColor(ACCENT),
        )
        app.processEvents()

    _install_excepthook(log)

    window = MainWindow(ctx, log)
    mark("window constructed")
    window.present(show_tutorial=not args.smoke)
    if splash is not None:
        splash.finish(window)
    mark("window shown")

    if args.smoke:
        app.processEvents()
        log.info("app", "smoke test: window constructed")
        return 0

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
