"""Optional brand marker for a custom clone of a release.

A normal LocalForge build has no brand. A clone - for example ``BETA2`` -
carries one, and everything that has to tell the clone apart from the
release it was copied from reads it from here:

  * the window title, the about box and the installer name carry it,
  * the version label shows the brand instead of the plain channel,
  * the settings, chats, logs and workspace live in their own folder, so
    two installed builds never overwrite each other.

Models and the llama.cpp runtime stay in the shared ``LocalForge`` home,
so a clone reuses the library the user already downloaded.

The brand is resolved in this order:

  1. the ``LOCALFORGE_BRAND`` environment variable (developers and the
     test suite),
  2. the ``brand.txt`` marker bundled next to the code - the build
     pipeline writes it, so a shipped build always reports the brand it
     was compiled as,
  3. no brand at all.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _marker_file() -> Path:
    """The brand marker bundled with a frozen build (or the source tree)."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "localforge" / "brand.txt"
    return Path(__file__).with_name("brand.txt")


def _detect_brand() -> str:
    env = (os.environ.get("LOCALFORGE_BRAND") or "").strip()
    if env:
        return env.upper()
    try:
        marker = _marker_file()
        if marker.exists():
            value = marker.read_text(encoding="utf-8").strip()
            if value:
                return value.upper()
    except Exception:
        pass
    return ""


# The brand of this build, for example "BETA2". Empty for a normal build.
BRAND = _detect_brand()

# True when this build is a branded clone.
IS_CLONE = bool(BRAND)


def state_dir(base: Path) -> Path:
    """The folder a build keeps the state it owns.

    A clone gets its own folder under the shared home, so its settings,
    chats, logs and workspace never collide with the build it was cloned
    from. A normal build owns the shared home itself.
    """
    return (base / "brands" / BRAND) if BRAND else base
