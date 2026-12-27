"""Edition flags.

LocalForge ships in more than one flavour. The flags below describe what the
running edition is allowed to expose, so the UI, the core and the installer all
agree on the same feature set.

Two editions exist:

``retro`` (default)
    The trimmed, local-only build: a CRT terminal look, no third-party cloud
    provider, no computer control (screen / mouse / keyboard), no Administrator
    elevation, and no automatic FAST/THINK prompt router.

``full``
    The classic workbench with every feature enabled.

The edition is resolved in this order:

  1. the ``LOCALFORGE_EDITION`` environment variable (used by developers and
     by the test suite),
  2. the ``edition.txt`` marker bundled next to the code - the build pipeline
     writes it, so a shipped installer always reports the edition it was built
     as,
  3. the default, ``retro``.

Everything that makes the workbench useful stays in the retro edition: the
hardware probe, the Hub explorer, downloads, the llama.cpp runtime installer,
the local engines, the chat transcript and the agent's shell / file tools.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

EDITIONS = ("retro", "full")
DEFAULT_EDITION = "retro"


def _marker_file() -> Path:
    """The edition marker bundled with a frozen build (or the source tree)."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "localforge" / "edition.txt"
    return Path(__file__).with_name("edition.txt")


def _detect_edition() -> str:
    env = (os.environ.get("LOCALFORGE_EDITION") or "").strip().lower()
    if env in EDITIONS:
        return env
    try:
        marker = _marker_file()
        if marker.exists():
            value = marker.read_text(encoding="utf-8").strip().lower()
            if value in EDITIONS:
                return value
    except Exception:
        pass
    return DEFAULT_EDITION


# Which edition this build is.
EDITION = _detect_edition()

# The full edition keeps every feature; the retro edition trims them.
_is_retro = EDITION == "retro"

# Third-party OpenAI-compatible providers (cloud engine, API key tabs).
CLOUD = not _is_retro

# Screen capture, window control, mouse, keyboard and clipboard tools.
SCREEN_TOOLS = not _is_retro

# Administrator mode, elevated shell and unrestricted (DANGEROUS!) writes.
ELEVATION = not _is_retro

# The automatic FAST / THINK prompt router.
ROUTER = not _is_retro

# Optional account sign-in. Guest mode stays available in every edition; the
# retro edition simply has no account tab and never contacts an identity server.
ACCOUNT = not _is_retro

# The CRT scanline / vignette overlay.
CRT = _is_retro

EDITION_LABEL = "RETRO" if _is_retro else ""


def screen_tools_enabled() -> bool:
    return bool(SCREEN_TOOLS)


def elevation_enabled() -> bool:
    return bool(ELEVATION)


def cloud_enabled() -> bool:
    return bool(CLOUD)


def router_enabled() -> bool:
    return bool(ROUTER)


def account_enabled() -> bool:
    return bool(ACCOUNT)


def crt_enabled() -> bool:
    return bool(CRT)
