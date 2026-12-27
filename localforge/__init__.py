"""LocalForge - local inference workbench for Hugging Face models."""

__version__ = "1.9.0-BETA4"

APP_NAME = "LocalForge"
APP_TAGLINE = "LOCAL INFERENCE WORKBENCH"

from .brand import BRAND, IS_CLONE  # noqa: E402
from .features import EDITION, EDITION_LABEL  # noqa: E402


def _display_version(version: str) -> str:
    """`1.9.0-beta` is shown as `1.9.0 BETA` in the app.

    A branded clone names itself after its brand, so `BETA2` shows up as
    `1.9.0 BETA2` even though the code line it was cloned from is still
    `1.9.0-beta`.
    """
    base, _, channel = version.partition("-")
    label = BRAND or channel
    return f"{base} {label.upper()}" if label else base


# The retro edition reports itself as a separate build so an installed
# LocalForge and an installed LocalForge Retro never look alike.
VERSION_LABEL = (
    f"{_display_version(__version__)} {EDITION_LABEL}"
    if EDITION_LABEL else _display_version(__version__)
)

# The brand comes before the edition label: a clone of the full build is
# "LocalForge BETA2", a clone of the retro build "LocalForge BETA2 RETRO".
_name_parts = [APP_NAME]
if BRAND:
    _name_parts.append(BRAND)
if EDITION_LABEL:
    _name_parts.append(EDITION_LABEL)
DISPLAY_NAME = " ".join(_name_parts)

# Desktop and Start menu shortcut names. A clone uses its own name so it
# never overwrites the shortcuts of the release it was cloned from.
SHORTCUT_NAME = f"{APP_NAME} {BRAND}" if BRAND else APP_NAME
