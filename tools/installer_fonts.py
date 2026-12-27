"""Font setup for artwork rendered outside the normal desktop font database."""

import os
from pathlib import Path

from PySide6.QtGui import QFontDatabase


def register_consolas() -> None:
    font_path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "consola.ttf"
    if not font_path.is_file():
        raise FileNotFoundError(f"Consolas font file was not found: {font_path}")

    font_id = QFontDatabase.addApplicationFont(str(font_path))
    if font_id < 0 or "Consolas" not in QFontDatabase.applicationFontFamilies(font_id):
        raise RuntimeError(f"Could not register the Consolas font from {font_path}")
