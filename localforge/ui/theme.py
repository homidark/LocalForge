"""Theme dispatcher.

The workbench has two skins:

``retro``
    A CRT terminal look - amber phosphor text on a warm black screen, green
    highlights, square corners, one monospaced face everywhere.
    See :mod:`localforge.ui.theme_crt`.

``full``
    The classic deep-teal workbench theme of the 1.x releases.
    See :mod:`localforge.ui.theme_legacy`.

Both modules expose exactly the same names, so the rest of the UI never has to
know which one is active - it just reads ``theme.ACCENT`` and friends.
"""

from __future__ import annotations

import os

from .. import config as app_config
from .. import features


def _skin() -> str:
    """``auto`` follows the edition; the account menu can override it.

    The skin is chosen once at import, so a change takes effect on the next
    launch. ``LOCALFORGE_SKIN`` wins for developers and the test suite.
    """
    env = (os.environ.get("LOCALFORGE_SKIN") or "").strip().lower()
    if env in ("workbench", "terminal"):
        return env
    try:
        value = str(app_config.Config().get("ui_skin") or "auto").strip().lower()
    except Exception:
        value = "auto"
    if value in ("workbench", "terminal"):
        return value
    return "workbench" if features.EDITION == "full" else "terminal"


SKIN = _skin()

if SKIN == "workbench":
    from . import theme_legacy as _impl
else:
    from . import theme_crt as _impl

# ---------------------------------------------------------------- palette
BG0 = _impl.BG0
BG1 = _impl.BG1
BG2 = _impl.BG2
BG3 = _impl.BG3
BG4 = _impl.BG4
BORDER = _impl.BORDER
BORDER_HI = _impl.BORDER_HI
TEXT = _impl.TEXT
TEXT_DIM = _impl.TEXT_DIM
TEXT_MUTE = _impl.TEXT_MUTE
ACCENT = _impl.ACCENT
ACCENT_DIM = _impl.ACCENT_DIM
ACCENT_GLOW = _impl.ACCENT_GLOW
WARN = _impl.WARN
DANGER = _impl.DANGER
OK = _impl.OK
INFO = _impl.INFO
PURPLE = _impl.PURPLE

MONO_STACK = _impl.MONO_STACK
UI_STACK = _impl.UI_STACK

# ------------------------------------------------------------ text scaling
BASE_PT = _impl.BASE_PT
SMALL_PT = _impl.SMALL_PT
SCALE_TIERS = _impl.SCALE_TIERS

STYLESHEET_TEMPLATE = _impl.STYLESHEET_TEMPLATE

# ------------------------------------------------------------------ api
mono = _impl.mono
ui_font = _impl.ui_font
scale_for_width = _impl.scale_for_width
build_stylesheet = _impl.build_stylesheet
apply_theme = _impl.apply_theme
set_scale = _impl.set_scale
current_scale = _impl.current_scale
