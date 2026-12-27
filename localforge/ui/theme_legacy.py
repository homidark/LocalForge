"""Visual language: palette, fonts, and the global stylesheet.

This is the classic LocalForge look - the deep teal workbench theme that
shipped with the 1.x releases. It is kept as the ``full`` edition skin; the
retro edition uses :mod:`localforge.ui.theme_crt` instead.

The module contract is identical to the CRT variant: the same palette names are
exported, so every panel keeps working without knowing about the theme.
"""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

# ---------------------------------------------------------------- palette
BG0 = "#07090C"
BG1 = "#0C1116"
BG2 = "#111820"
BG3 = "#18202A"
BG4 = "#1F2933"
BORDER = "#22303C"
BORDER_HI = "#32485A"
TEXT = "#C8D6E2"
TEXT_DIM = "#7C8F9D"
TEXT_MUTE = "#4C5D69"
ACCENT = "#3ED9C4"
ACCENT_DIM = "#1B6E68"
ACCENT_GLOW = "#7FF3E3"
WARN = "#E8A33D"
DANGER = "#E5484D"
OK = "#4CC38A"
INFO = "#5AA9E6"
PURPLE = "#A78BFA"

MONO_STACK = ["Cascadia Mono", "JetBrains Mono", "Consolas", "Courier New"]
UI_STACK = ["Segoe UI Variable Text", "Segoe UI", "Inter", "Arial"]


def mono(size: int = 10, bold: bool = False) -> QFont:
    families = QFontDatabase.families()
    for name in MONO_STACK:
        if name in families:
            f = QFont(name, size)
            f.setBold(bold)
            f.setStyleHint(QFont.Monospace)
            return f
    f = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    f.setPointSize(size)
    f.setBold(bold)
    return f


def ui_font(size: int = 10, bold: bool = False) -> QFont:
    families = QFontDatabase.families()
    for name in UI_STACK:
        if name in families:
            f = QFont(name, size)
            f.setBold(bold)
            return f
    f = QApplication.font()
    f.setPointSize(size)
    f.setBold(bold)
    return f


# ------------------------------------------------------------ text scaling
# The workbench is designed at 10pt for a maximised 1560x940 window. Shrinking
# the window does not give the layout more room, so the type steps down to keep
# the same amount of information on screen instead of clipping labels.
BASE_PT = 10
SMALL_PT = 8
SCALE_TIERS = ((1500, 1.00), (1250, 0.94), (0, 0.88))

_current_scale = 1.0


def scale_for_width(width: int, maximised: bool, fullscreen: bool = False) -> float:
    """Pick the text scale for the window's current size."""
    if maximised or fullscreen:
        return 1.0
    for threshold, scale in SCALE_TIERS:
        if width >= threshold:
            return scale
    return SCALE_TIERS[-1][1]


def _size_pt(base: int, scale: float) -> str:
    return f"{max(6, round(base * scale))}pt"


def build_stylesheet(scale: float = 1.0) -> str:
    """Resolve the size tokens in the template for a given text scale."""
    return (
        STYLESHEET_TEMPLATE
        .replace("@BASE@", _size_pt(BASE_PT, scale))
        .replace("@SMALL@", _size_pt(SMALL_PT, scale))
    )


STYLESHEET_TEMPLATE = f"""
* {{
    outline: 0;
}}
QWidget {{
    background: {BG0};
    color: {TEXT};
    font-family: "Segoe UI", "Segoe UI Variable Text", sans-serif;
    font-size: @BASE@;
}}
QMainWindow, QDialog {{
    background: {BG0};
}}

/* ------------------------------------------------------------- frames */
QFrame#Panel, QWidget#Panel {{
    background: {BG1};
    border: 1px solid {BORDER};
    border-radius: 3px;
}}
QFrame#Card {{
    background: {BG1};
    border: 1px solid {BORDER};
    border-radius: 3px;
}}
QFrame#HLine {{
    background: {BORDER};
    max-height: 1px;
    border: none;
}}

/* --------------------------------------------------------------- docks */
QDockWidget {{
    color: {TEXT_DIM};
    font-size: @SMALL@;
    font-weight: 600;
    letter-spacing: 1.2px;
    titlebar-close-icon: none;
    titlebar-normal-icon: none;
}}
QDockWidget::title {{
    background: {BG1};
    border: 1px solid {BORDER};
    border-bottom: 1px solid {BORDER_HI};
    padding: 7px 10px;
    text-align: left;
}}
QDockWidget::close-button, QDockWidget::float-button {{
    background: transparent;
    border: none;
    width: 14px;
    height: 14px;
}}
QDockWidget::close-button:hover, QDockWidget::float-button:hover {{
    background: {BG4};
}}

/* -------------------------------------------------------------- inputs */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {BG2};
    border: 1px solid {BORDER};
    border-radius: 3px;
    padding: 5px 8px;
    color: {TEXT};
    selection-background-color: {ACCENT_DIM};
    selection-color: #FFFFFF;
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border: 1px solid {ACCENT_DIM};
}}
QLineEdit:disabled, QPlainTextEdit:disabled {{
    color: {TEXT_MUTE};
    background: {BG1};
}}
QComboBox::drop-down {{
    border: none;
    width: 18px;
}}
QComboBox QAbstractItemView {{
    background: {BG2};
    border: 1px solid {BORDER_HI};
    selection-background-color: {BG4};
    selection-color: {ACCENT_GLOW};
    padding: 2px;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    background: {BG3};
    border: none;
    width: 14px;
}}

/* ------------------------------------------------------------- buttons */
QPushButton {{
    background: {BG3};
    border: 1px solid {BORDER};
    border-radius: 3px;
    padding: 6px 14px;
    color: {TEXT};
    font-weight: 600;
}}
QPushButton:hover {{
    background: {BG4};
    border-color: {BORDER_HI};
}}
QPushButton:pressed {{
    background: {BG2};
}}
QPushButton:disabled {{
    color: {TEXT_MUTE};
    background: {BG1};
    border-color: {BORDER};
}}
QPushButton[variant="primary"] {{
    background: {ACCENT_DIM};
    border: 1px solid {ACCENT};
    color: #EAFBF8;
}}
QPushButton[variant="primary"]:hover {{
    background: {ACCENT};
    color: {BG0};
}}
QPushButton[variant="ghost"] {{
    background: transparent;
    border: 1px solid {BORDER};
    color: {TEXT_DIM};
}}
QPushButton[variant="ghost"]:hover {{
    color: {TEXT};
    border-color: {BORDER_HI};
}}
QPushButton[variant="danger"] {{
    background: transparent;
    border: 1px solid {DANGER};
    color: {DANGER};
}}
QPushButton[variant="danger"]:hover {{
    background: {DANGER};
    color: #FFFFFF;
}}
QPushButton[variant="tiny"] {{
    padding: 3px 9px;
    font-size: @SMALL@;
}}

/* --------------------------------------------------------------- tables */
QTableWidget, QTableView {{
    background: {BG1};
    alternate-background-color: {BG0};
    border: 1px solid {BORDER};
    gridline-color: {BORDER};
    selection-background-color: {BG4};
    selection-color: {ACCENT_GLOW};
}}
QTableWidget::item, QTableView::item {{
    padding: 4px 6px;
    border: none;
}}
QTableWidget::item:selected, QTableView::item:selected {{
    background: {BG4};
    color: {ACCENT_GLOW};
}}
QHeaderView::section {{
    background: {BG2};
    color: {TEXT_DIM};
    border: none;
    border-right: 1px solid {BORDER};
    border-bottom: 1px solid {BORDER};
    padding: 6px 6px;
    font-size: @SMALL@;
    font-weight: 700;
    letter-spacing: 0.8px;
}}
QHeaderView::section:hover {{
    color: {TEXT};
}}

/* ---------------------------------------------------------------- tabs */
QTabWidget::pane {{
    border: 1px solid {BORDER};
    background: {BG1};
    top: -1px;
}}
QTabBar::tab {{
    background: {BG1};
    color: {TEXT_MUTE};
    border: 1px solid {BORDER};
    border-bottom: none;
    padding: 6px 14px;
    font-size: @SMALL@;
    font-weight: 700;
    letter-spacing: 1px;
}}
QTabBar::tab:selected {{
    color: {ACCENT};
    background: {BG2};
    border-bottom: 1px solid {BG2};
}}
QTabBar::tab:hover {{
    color: {TEXT};
}}

/* ------------------------------------------------------------ scrollbar */
QScrollBar:vertical {{
    background: {BG0};
    width: 10px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {BG4};
    min-height: 28px;
    border-radius: 2px;
}}
QScrollBar::handle:vertical:hover {{
    background: {BORDER_HI};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QScrollBar:horizontal {{
    background: {BG0};
    height: 10px;
}}
QScrollBar::handle:horizontal {{
    background: {BG4};
    min-width: 28px;
    border-radius: 2px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {BORDER_HI};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}

/* -------------------------------------------------------------- sliders */
QSlider::groove:horizontal {{
    height: 3px;
    background: {BG4};
    border-radius: 1px;
}}
QSlider::sub-page:horizontal {{
    background: {ACCENT_DIM};
    border-radius: 1px;
}}
QSlider::handle:horizontal {{
    background: {ACCENT};
    width: 10px;
    height: 10px;
    margin: -4px 0;
    border-radius: 5px;
}}
QSlider::handle:horizontal:hover {{
    background: {ACCENT_GLOW};
}}

/* ------------------------------------------------------------ progress */
QProgressBar {{
    background: {BG0};
    border: 1px solid {BORDER};
    border-radius: 2px;
    height: 6px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background: {ACCENT_DIM};
    border-radius: 1px;
}}

/* ----------------------------------------------------------- scrollarea */
QScrollArea {{
    border: none;
    background: transparent;
}}

/* -------------------------------------------------------------- menus */
QMenu {{
    background: {BG2};
    border: 1px solid {BORDER_HI};
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 22px 6px 14px;
    color: {TEXT};
}}
QMenu::item:selected {{
    background: {BG4};
    color: {ACCENT_GLOW};
}}
QMenu::separator {{
    height: 1px;
    background: {BORDER};
    margin: 4px 8px;
}}
QMenuBar {{
    background: {BG1};
    color: {TEXT_DIM};
    border-bottom: 1px solid {BORDER};
}}
QMenuBar::item {{
    padding: 5px 10px;
    background: transparent;
}}
QMenuBar::item:selected {{
    background: {BG3};
    color: {TEXT};
}}

/* ------------------------------------------------------------ statusbar */
QStatusBar {{
    background: {BG1};
    border-top: 1px solid {BORDER};
    color: {TEXT_DIM};
}}
QStatusBar::item {{
    border: none;
}}
QToolTip {{
    background: {BG2};
    color: {TEXT};
    border: 1px solid {BORDER_HI};
    padding: 4px 6px;
}}

/* ------------------------------------------------------------- splitter */
QSplitter::handle {{
    background: {BG0};
}}
QSplitter::handle:horizontal {{
    width: 4px;
}}
QSplitter::handle:vertical {{
    height: 4px;
}}
QSplitter::handle:hover {{
    background: {ACCENT_DIM};
}}

QLabel {{
    background: transparent;
}}
QCheckBox {{
    spacing: 7px;
    color: {TEXT_DIM};
}}
QCheckBox::indicator {{
    width: 12px;
    height: 12px;
    border: 1px solid {BORDER_HI};
    border-radius: 2px;
    background: {BG2};
}}
QCheckBox::indicator:checked {{
    background: {ACCENT_DIM};
    border-color: {ACCENT};
}}
"""


def apply_theme(app: QApplication, scale: float = 1.0) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(BG0))
    palette.setColor(QPalette.WindowText, QColor(TEXT))
    palette.setColor(QPalette.Base, QColor(BG1))
    palette.setColor(QPalette.AlternateBase, QColor(BG0))
    palette.setColor(QPalette.ToolTipBase, QColor(BG2))
    palette.setColor(QPalette.ToolTipText, QColor(TEXT))
    palette.setColor(QPalette.Text, QColor(TEXT))
    palette.setColor(QPalette.Button, QColor(BG3))
    palette.setColor(QPalette.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.BrightText, QColor(DANGER))
    palette.setColor(QPalette.Highlight, QColor(ACCENT_DIM))
    palette.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    palette.setColor(QPalette.Link, QColor(INFO))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(TEXT_MUTE))
    app.setPalette(palette)
    app.setStyleSheet(build_stylesheet(scale))
    app.setFont(ui_font(max(7, round(BASE_PT * scale))))
    global _current_scale
    _current_scale = scale


def set_scale(app: QApplication, scale: float) -> bool:
    """Re-render the stylesheet at a new text scale.

    Returns True when the scale actually changed, so callers can skip the
    (fairly expensive) full-widget repolish.
    """
    global _current_scale
    scale = round(float(scale), 3)
    if abs(scale - _current_scale) < 0.001:
        return False
    _current_scale = scale
    app.setStyleSheet(build_stylesheet(scale))
    app.setFont(ui_font(max(7, round(BASE_PT * scale))))
    return True


def current_scale() -> float:
    return _current_scale
