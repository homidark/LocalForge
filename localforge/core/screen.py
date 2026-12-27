"""Low-level Windows screen-control primitives for LocalForge.

Mouse, keyboard, window and clipboard control built directly on the Win32 API
through ``ctypes`` - deliberately **no third-party dependency** (PIL, pywin32
and mss are NOT available).  Screenshots are captured with GDI ``BitBlt`` and
encoded as a real PNG by a small built-in encoder (``zlib`` + ``struct``).

The module is import-safe on every platform: the Win32 libraries are only
loaded when a method is actually called, so ``import localforge.core.screen``
works on Linux/macOS too (the methods then raise ``RuntimeError``).

All methods return a short human-readable string (that string becomes the
tool output the LLM reads) or raise ``RuntimeError`` with a clear message -
the caller is expected to catch it.
"""

from __future__ import annotations

import ctypes
import os
import struct
import time
import zlib
from pathlib import Path

__all__ = ["ScreenControl", "is_supported"]

# --------------------------------------------------------------------- limits
MAX_WINDOWS = 40          # windows reported by list_windows()
MAX_TEXT_LEN = 20_000     # characters accepted by type_text()
CLIPBOARD_RETRIES = 6     # OpenClipboard attempts before giving up
CLIPBOARD_RETRY_DELAY = 0.05   # seconds between attempts
DRAG_STEPS = 20           # interpolated mouse moves during a drag
CLICK_DELAY = 0.03        # pause between multi-clicks

# ----------------------------------------------------------------- win32 types
# Plain ctypes types only (ctypes.wintypes is not importable off Windows).
ULONG_PTR = ctypes.c_size_t
DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
LONG = ctypes.c_int32
HWND = ctypes.c_void_p
HDC = ctypes.c_void_p
HBITMAP = ctypes.c_void_p
HGDIOBJ = ctypes.c_void_p
HANDLE = ctypes.c_void_p
LONG_PTR = ctypes.c_ssize_t

_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
WNDENUMPROC = _FUNCTYPE(ctypes.c_bool, HWND, LONG_PTR)

# ------------------------------------------------------------- INPUT structures
# The classic SendInput bug is a wrong cbSize: the field must be the size of
# the whole INPUT struct, not of the payload union member.
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

WHEEL_DELTA = 120

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SW_RESTORE = 9


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", LONG),
        ("dy", LONG),
        ("mouseData", DWORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", WORD),
        ("wScan", WORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", DWORD),
        ("wParamL", WORD),
        ("wParamH", WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", DWORD),
        ("u", _INPUTUNION),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", DWORD),
        ("biWidth", LONG),
        ("biHeight", LONG),
        ("biPlanes", WORD),
        ("biBitCount", WORD),
        ("biCompression", DWORD),
        ("biSizeImage", DWORD),
        ("biXPelsPerMeter", LONG),
        ("biYPelsPerMeter", LONG),
        ("biClrUsed", DWORD),
        ("biClrImportant", DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", DWORD * 3),
    ]


# --------------------------------------------------------------- virtual keys
VK_CODES: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "clear": 0x0C, "enter": 0x0D,
    "return": 0x0D, "shift": 0x10, "ctrl": 0x11, "control": 0x11,
    "alt": 0x12, "menu": 0x12, "pause": 0x13, "capslock": 0x14,
    "esc": 0x1B, "escape": 0x1B, "space": 0x20, "pageup": 0x21,
    "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25,
    "up": 0x26, "right": 0x27, "down": 0x28, "select": 0x29,
    "print": 0x2A, "execute": 0x2B, "printscreen": 0x2C, "insert": 0x2D,
    "delete": 0x2E, "del": 0x2E, "help": 0x2F, "win": 0x5B, "lwin": 0x5B,
    "rwin": 0x5C, "apps": 0x5D, "sleep": 0x5F, "numlock": 0x90,
    "scrolllock": 0x91,
    "lshift": 0xA0, "rshift": 0xA1, "lctrl": 0xA2, "rctrl": 0xA3,
    "lalt": 0xA4, "ralt": 0xA5,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF,
    "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
    "num0": 0x60, "num1": 0x61, "num2": 0x62, "num3": 0x63, "num4": 0x64,
    "num5": 0x65, "num6": 0x66, "num7": 0x67, "num8": 0x68, "num9": 0x69,
    "multiply": 0x6A, "add": 0x6B, "separator": 0x6C, "subtract": 0x6D,
    "decimal": 0x6E, "divide": 0x6F,
}
for _i in range(1, 25):
    VK_CODES[f"f{_i}"] = 0x6F + _i
for _i in range(10):
    VK_CODES[f"num{_i}"] = 0x60 + _i
    VK_CODES[f"digit{_i}"] = 0x30 + _i
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_CODES[_ch] = ord(_ch.upper())

MODIFIER_KEYS = {
    "ctrl", "control", "lctrl", "rctrl",
    "alt", "lalt", "ralt", "menu",
    "shift", "lshift", "rshift",
    "win", "lwin", "rwin",
}

# Keys that need the KEYEVENTF_EXTENDEDKEY flag.
EXTENDED_KEYS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E,
    0x5C, 0x5D, 0x6F, 0x90, 0x91, 0xA3, 0xA5,
}


def is_supported() -> bool:
    """True only on Windows, where the screen-control primitives work."""
    return os.name == "nt"


# --------------------------------------------------------------- win32 loading
class _WinApi:
    """Lazily loaded Win32 entry points with explicit prototypes."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise RuntimeError(
                "screen control is only supported on Windows (os.name != 'nt')"
            )
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._declare()

    def _declare(self) -> None:
        u, g, k = self.user32, self.gdi32, self.kernel32

        u.SendInput.argtypes = [DWORD, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = DWORD
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        u.GetCursorPos.restype = ctypes.c_bool
        u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u.SetCursorPos.restype = ctypes.c_bool
        u.EnumWindows.argtypes = [WNDENUMPROC, LONG_PTR]
        u.EnumWindows.restype = ctypes.c_bool
        u.GetWindowTextLengthW.argtypes = [HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [HWND, ctypes.c_wchar_p, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(DWORD)]
        u.GetWindowThreadProcessId.restype = DWORD
        u.IsWindowVisible.argtypes = [HWND]
        u.IsWindowVisible.restype = ctypes.c_bool
        u.IsIconic.argtypes = [HWND]
        u.IsIconic.restype = ctypes.c_bool
        u.SetForegroundWindow.argtypes = [HWND]
        u.SetForegroundWindow.restype = ctypes.c_bool
        u.ShowWindow.argtypes = [HWND, ctypes.c_int]
        u.ShowWindow.restype = ctypes.c_bool
        u.SetWindowPos.argtypes = [
            HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_uint,
        ]
        u.SetWindowPos.restype = ctypes.c_bool
        u.GetWindowRect.argtypes = [HWND, ctypes.POINTER(_RECT)]
        u.GetWindowRect.restype = ctypes.c_bool
        u.GetDC.argtypes = [HWND]
        u.GetDC.restype = HDC
        u.ReleaseDC.argtypes = [HWND, HDC]
        u.ReleaseDC.restype = ctypes.c_int
        u.OpenClipboard.argtypes = [HWND]
        u.OpenClipboard.restype = ctypes.c_bool
        u.CloseClipboard.argtypes = []
        u.CloseClipboard.restype = ctypes.c_bool
        u.EmptyClipboard.argtypes = []
        u.EmptyClipboard.restype = ctypes.c_bool
        u.SetClipboardData.argtypes = [ctypes.c_uint, HANDLE]
        u.SetClipboardData.restype = HANDLE
        u.GetClipboardData.argtypes = [ctypes.c_uint]
        u.GetClipboardData.restype = HANDLE
        u.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
        u.IsClipboardFormatAvailable.restype = ctypes.c_bool

        g.CreateCompatibleDC.argtypes = [HDC]
        g.CreateCompatibleDC.restype = HDC
        g.DeleteDC.argtypes = [HDC]
        g.DeleteDC.restype = ctypes.c_bool
        g.CreateCompatibleBitmap.argtypes = [HDC, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = HBITMAP
        g.SelectObject.argtypes = [HDC, HGDIOBJ]
        g.SelectObject.restype = HGDIOBJ
        g.BitBlt.argtypes = [
            HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            HDC, ctypes.c_int, ctypes.c_int, DWORD,
        ]
        g.BitBlt.restype = ctypes.c_bool
        g.DeleteObject.argtypes = [HGDIOBJ]
        g.DeleteObject.restype = ctypes.c_bool
        g.GetDIBits.argtypes = [
            HDC, HBITMAP, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
            ctypes.POINTER(_BITMAPINFO), ctypes.c_uint,
        ]
        g.GetDIBits.restype = ctypes.c_int

        k.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        k.GlobalAlloc.restype = HANDLE
        k.GlobalLock.argtypes = [HANDLE]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [HANDLE]
        k.GlobalUnlock.restype = ctypes.c_bool
        k.GlobalFree.argtypes = [HANDLE]
        k.GlobalFree.restype = HANDLE


_WIN: _WinApi | None = None


def _api() -> _WinApi:
    global _WIN
    if _WIN is None:
        try:
            _WIN = _WinApi()
        except OSError as exc:
            raise RuntimeError(f"cannot load Win32 libraries: {exc}") from exc
    return _WIN


# ------------------------------------------------------------- PNG encoding
def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def _encode_png(width: int, height: int, rows: list[bytes]) -> bytes:
    """Encode 8-bit RGB rows (each already filter-prefixed) as a PNG file."""
    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 6))
        + _png_chunk(b"IEND", b"")
    )


class ScreenControl:
    """Windows screen control: mouse, keyboard, windows and clipboard."""

    def __init__(self, workspace: Path | None = None) -> None:
        self.workspace = Path(workspace) if workspace is not None else Path.cwd()
        self.screenshot_dir = self.workspace / "screenshots"

    # ------------------------------------------------------------- internals
    def _win(self) -> _WinApi:
        return _api()

    def _desktop_ok(self, api: _WinApi) -> bool:
        """True when the session exposes an interactive desktop."""
        try:
            return api.user32.GetSystemMetrics(SM_CXSCREEN) > 0
        except Exception:
            return False

    def _send(self, api: _WinApi, events: list[INPUT]) -> int:
        if not events:
            return 0
        arr = (INPUT * len(events))()
        for i, ev in enumerate(events):
            arr[i] = ev
        cb_size = ctypes.sizeof(INPUT)
        sent = api.user32.SendInput(len(events), arr, cb_size)
        if sent != len(events):
            raise RuntimeError(
                f"SendInput delivered {sent}/{len(events)} input events "
                f"(last error {ctypes.get_last_error()})"
            )
        return sent

    @staticmethod
    def _mouse_event(
        dx: int = 0, dy: int = 0, flags: int = 0, data: int = 0
    ) -> INPUT:
        ev = INPUT()
        ev.type = INPUT_MOUSE
        ev.mi = _MOUSEINPUT(
            dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF,
            dwFlags=flags, time=0, dwExtraInfo=0,
        )
        return ev

    @staticmethod
    def _key_event(vk: int, up: bool = False) -> INPUT:
        flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_KEYS else 0
        if up:
            flags |= KEYEVENTF_KEYUP
        ev = INPUT()
        ev.type = INPUT_KEYBOARD
        ev.ki = _KEYBDINPUT(
            wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0
        )
        return ev

    @staticmethod
    def _unicode_event(code_unit: int, up: bool = False) -> INPUT:
        flags = KEYEVENTF_UNICODE
        if up:
            flags |= KEYEVENTF_KEYUP
        ev = INPUT()
        ev.type = INPUT_KEYBOARD
        ev.ki = _KEYBDINPUT(
            wVk=0, wScan=code_unit, dwFlags=flags, time=0, dwExtraInfo=0
        )
        return ev

    def _virtual_screen(self, api: _WinApi) -> tuple[int, int, int, int]:
        u = api.user32
        vx = u.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = u.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = u.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        vh = u.GetSystemMetrics(SM_CYVIRTUALSCREEN)
        if vw <= 0 or vh <= 0:
            sw = u.GetSystemMetrics(SM_CXSCREEN)
            sh = u.GetSystemMetrics(SM_CYSCREEN)
            return 0, 0, max(sw, 1), max(sh, 1)
        return vx, vy, vw, vh

    def _move_to(self, api: _WinApi, x: int, y: int) -> None:
        """Absolute mouse move through SendInput (virtual-desktop normalised)."""
        vx, vy, vw, vh = self._virtual_screen(api)
        nx = int((x - vx) * 65535 / max(vw - 1, 1))
        ny = int((y - vy) * 65535 / max(vh - 1, 1))
        nx = max(0, min(65535, nx))
        ny = max(0, min(65535, ny))
        flags = (
            MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        )
        self._send(api, [self._mouse_event(nx, ny, flags)])
        # Sanity check; fall back to SetCursorPos if the injection did not land.
        got = self.cursor_position()
        if abs(got[0] - x) > 1 or abs(got[1] - y) > 1:
            api.user32.SetCursorPos(int(x), int(y))

    # ---------------------------------------------------------------- screen
    def screen_size(self) -> tuple[int, int]:
        """Primary screen size in pixels."""
        api = self._win()
        try:
            width = int(api.user32.GetSystemMetrics(SM_CXSCREEN))
            height = int(api.user32.GetSystemMetrics(SM_CYSCREEN))
        except Exception as exc:  # pragma: no cover - defensive
            raise RuntimeError(f"cannot read screen size: {exc}") from exc
        if width <= 0 or height <= 0:
            raise RuntimeError(
                "no interactive desktop available (screen size is 0x0 - "
                "the session is locked or runs in session 0)"
            )
        return width, height

    def cursor_position(self) -> tuple[int, int]:
        """Current mouse cursor position in screen pixels."""
        api = self._win()
        point = _POINT()
        if not api.user32.GetCursorPos(ctypes.byref(point)):
            raise RuntimeError(
                f"GetCursorPos failed (last error {ctypes.get_last_error()})"
            )
        return int(point.x), int(point.y)

    # ----------------------------------------------------------------- mouse
    def move_mouse(self, x: int, y: int) -> str:
        api = self._win()
        if not self._desktop_ok(api):
            raise RuntimeError(
                "no interactive desktop available - cannot move the mouse"
            )
        self._move_to(api, int(x), int(y))
        pos = self.cursor_position()
        return f"mouse moved to ({pos[0]}, {pos[1]})"

    def click(
        self,
        x: int | None = None,
        y: int | None = None,
        button: str = "left",
        clicks: int = 1,
    ) -> str:
        api = self._win()
        if not self._desktop_ok(api):
            raise RuntimeError(
                "no interactive desktop available - cannot click"
            )
        btn = (button or "left").strip().lower()
        down, up = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }.get(btn, (None, None))
        if down is None:
            raise RuntimeError(
                f"unknown mouse button '{button}' (use left, right or middle)"
            )
        count = max(1, min(int(clicks), 10))
        if x is not None and y is not None:
            self._move_to(api, int(x), int(y))
            where = f" at ({int(x)}, {int(y)})"
        else:
            pos = self.cursor_position()
            where = f" at ({pos[0]}, {pos[1]})"
        for i in range(count):
            self._send(api, [self._mouse_event(flags=down)])
            self._send(api, [self._mouse_event(flags=up)])
            if i + 1 < count:
                time.sleep(CLICK_DELAY)
        pos = self.cursor_position()
        return (
            f"{btn} click x{count}{where}; cursor now at "
            f"({pos[0]}, {pos[1]})"
        )

    def drag(
        self, x1: int, y1: int, x2: int, y2: int, button: str = "left"
    ) -> str:
        api = self._win()
        if not self._desktop_ok(api):
            raise RuntimeError(
                "no interactive desktop available - cannot drag"
            )
        btn = (button or "left").strip().lower()
        down, up = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }.get(btn, (None, None))
        if down is None:
            raise RuntimeError(
                f"unknown mouse button '{button}' (use left, right or middle)"
            )
        self._move_to(api, int(x1), int(y1))
        self._send(api, [self._mouse_event(flags=down)])
        for step in range(1, DRAG_STEPS + 1):
            ratio = step / DRAG_STEPS
            self._move_to(
                api,
                int(x1 + (x2 - x1) * ratio),
                int(y1 + (y2 - y1) * ratio),
            )
            time.sleep(0.005)
        self._send(api, [self._mouse_event(flags=up)])
        return (
            f"dragged {btn} button from ({int(x1)}, {int(y1)}) to "
            f"({int(x2)}, {int(y2)})"
        )

    def scroll(
        self, amount: int, x: int | None = None, y: int | None = None
    ) -> str:
        api = self._win()
        if not self._desktop_ok(api):
            raise RuntimeError(
                "no interactive desktop available - cannot scroll"
            )
        notches = int(amount)
        if notches == 0:
            return "scroll: nothing to do (amount 0)"
        if x is not None and y is not None:
            self._move_to(api, int(x), int(y))
        delta = notches * WHEEL_DELTA
        self._send(
            api,
            [self._mouse_event(flags=MOUSEEVENTF_WHEEL, data=delta)],
        )
        direction = "up" if delta > 0 else "down"
        return f"scrolled {abs(notches)} notch(es) {direction}"

    # -------------------------------------------------------------- keyboard
    def type_text(self, text: str) -> str:
        api = self._win()
        if not self._desktop_ok(api):
            raise RuntimeError(
                "no interactive desktop available - cannot type"
            )
        content = str(text)
        if not content:
            return "typed nothing (empty text)"
        if len(content) > MAX_TEXT_LEN:
            raise RuntimeError(
                f"text too long: {len(content)} characters "
                f"(limit {MAX_TEXT_LEN})"
            )
        events: list[INPUT] = []
        units = content.encode("utf-16-le")
        for i in range(0, len(units), 2):
            code = units[i] | (units[i + 1] << 8)
            if code == 0x0A:      # newline -> Return
                events.append(self._key_event(0x0D))
                events.append(self._key_event(0x0D, up=True))
            elif code == 0x09:    # tab -> Tab
                events.append(self._key_event(0x09))
                events.append(self._key_event(0x09, up=True))
            elif code == 0x0D:
                events.append(self._key_event(0x0D))
                events.append(self._key_event(0x0D, up=True))
            else:
                events.append(self._unicode_event(code))
                events.append(self._unicode_event(code, up=True))
        # Send in chunks so a huge string does not build a giant array.
        chunk = 128
        sent = 0
        for start in range(0, len(events), chunk):
            part = events[start:start + chunk]
            sent += self._send(api, part)
        return f"typed {len(content)} character(s) ({sent} input events)"

    def press_key(self, keys: str) -> str:
        api = self._win()
        if not self._desktop_ok(api):
            raise RuntimeError(
                "no interactive desktop available - cannot press keys"
            )
        raw = str(keys or "").strip().lower()
        if not raw:
            raise RuntimeError("no key given")
        parts = [p.strip() for p in raw.split("+") if p.strip()]
        if not parts:
            raise RuntimeError(f"cannot parse key combo '{keys}'")
        main = parts[-1]
        modifiers = parts[:-1]
        vk = VK_CODES.get(main)
        if vk is None and len(main) == 1:
            vk = VK_CODES.get(main)
        if vk is None:
            raise RuntimeError(
                f"unknown key '{main}' in '{keys}' - supported names: "
                "ctrl, alt, shift, win, enter, esc, space, tab, backspace, "
                "delete, insert, home, end, pageup, pagedown, up, down, "
                "left, right, f1-f24, single characters and punctuation"
            )
        events: list[INPUT] = []
        for mod in modifiers:
            if mod not in MODIFIER_KEYS:
                raise RuntimeError(
                    f"'{mod}' is not a modifier key (use ctrl, alt, shift, win)"
                )
            events.append(self._key_event(VK_CODES[mod]))
        events.append(self._key_event(vk))
        events.append(self._key_event(vk, up=True))
        for mod in reversed(modifiers):
            events.append(self._key_event(VK_CODES[mod], up=True))
        self._send(api, events)
        return f"pressed '{keys}'"

    # ------------------------------------------------------------ screenshot
    def screenshot(
        self, path: str | None = None, region: list[int] | None = None
    ) -> str:
        api = self._win()
        u, g = api.user32, api.gdi32

        if region is not None:
            try:
                rx, ry, rw, rh = (int(v) for v in region)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    "region must be [x, y, width, height]"
                ) from exc
            if rw <= 0 or rh <= 0:
                raise RuntimeError(
                    f"region size must be positive (got {rw}x{rh})"
                )
            sw = int(u.GetSystemMetrics(SM_CXSCREEN))
            sh = int(u.GetSystemMetrics(SM_CYSCREEN))
            if sw <= 0 or sh <= 0:
                return (
                    "error: no interactive desktop available (screen is 0x0) - "
                    "the session is locked or runs in session 0"
                )
            x = max(0, min(rx, sw - 1))
            y = max(0, min(ry, sh - 1))
            width = min(rw, sw - x)
            height = min(rh, sh - y)
        else:
            width = int(u.GetSystemMetrics(SM_CXSCREEN))
            height = int(u.GetSystemMetrics(SM_CYSCREEN))
            x = y = 0
            if width <= 0 or height <= 0:
                return (
                    "error: no interactive desktop available (screen is 0x0) - "
                    "the session is locked or runs in session 0"
                )

        hdc = u.GetDC(None)
        if not hdc:
            return (
                "error: cannot access the desktop device context - the "
                "session has no interactive desktop (locked or session 0)"
            )
        memdc = None
        bmp = None
        old = None
        try:
            memdc = g.CreateCompatibleDC(hdc)
            if not memdc:
                raise RuntimeError("CreateCompatibleDC failed")
            bmp = g.CreateCompatibleBitmap(hdc, width, height)
            if not bmp:
                raise RuntimeError("CreateCompatibleBitmap failed")
            old = g.SelectObject(memdc, bmp)
            if not g.BitBlt(
                memdc, 0, 0, width, height, hdc, x, y, SRCCOPY
            ):
                raise RuntimeError(
                    f"BitBlt failed (last error {ctypes.get_last_error()}) - "
                    "the desktop is not accessible"
                )
            info = _BITMAPINFO()
            info.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            info.bmiHeader.biWidth = width
            info.bmiHeader.biHeight = height
            info.bmiHeader.biPlanes = 1
            info.bmiHeader.biBitCount = 32
            info.bmiHeader.biCompression = BI_RGB
            info.bmiHeader.biSizeImage = width * height * 4
            buf = ctypes.create_string_buffer(width * height * 4)
            lines = g.GetDIBits(
                memdc, bmp, 0, height, buf,
                ctypes.byref(info), DIB_RGB_COLORS,
            )
            if lines != height:
                raise RuntimeError(
                    f"GetDIBits returned {lines}/{height} scanlines "
                    f"(last error {ctypes.get_last_error()})"
                )
            raw = buf.raw
            rows: list[bytes] = []
            stride = width * 4
            for y in range(height - 1, -1, -1):  # DIB is bottom-up
                off = y * stride
                line = raw[off:off + stride]
                rgb = bytearray(width * 3)
                rgb[0::3] = line[2::4]   # R
                rgb[1::3] = line[1::4]   # G
                rgb[2::3] = line[0::4]   # B
                rows.append(b"\x00" + bytes(rgb))
        finally:
            if old and memdc:
                g.SelectObject(memdc, old)
            if bmp:
                g.DeleteObject(bmp)
            if memdc:
                g.DeleteDC(memdc)
            u.ReleaseDC(None, hdc)

        png = _encode_png(width, height, rows)
        if path:
            target = Path(path).expanduser()
            if not target.is_absolute():
                target = self.workspace / target
        else:
            target = self.screenshot_dir / (
                "screen-" + time.strftime("%Y%m%d-%H%M%S") + ".png"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(png)
        return (
            f"screenshot saved: {target.resolve()} "
            f"({width}x{height} px, {len(png)} bytes)"
        )

    # -------------------------------------------------------------- windows
    def _enumerate(self, api: _WinApi) -> list[tuple[int, int, str, bool]]:
        u = api.user32
        found: list[tuple[int, int, str, bool]] = []

        def callback(hwnd, _lparam):
            try:
                if len(found) >= MAX_WINDOWS:
                    return False
                length = u.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                u.GetWindowTextW(hwnd, buf, length + 1)
                title = (buf.value or "").strip()
                if not title:
                    return True
                pid = DWORD()
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                visible = bool(u.IsWindowVisible(hwnd))
                found.append((int(hwnd or 0), int(pid.value), title, visible))
            except Exception:
                return True
            return True

        proc = WNDENUMPROC(callback)
        u.EnumWindows(proc, 0)
        return found

    def list_windows(self) -> str:
        api = self._win()
        windows = self._enumerate(api)
        if not windows:
            return "no top-level windows with a title were found"
        lines = [
            f'hwnd=0x{hwnd:08x} pid={pid} "{title}" '
            f'[{"visible" if visible else "hidden"}]'
            for hwnd, pid, title, visible in windows
        ]
        return "\n".join(lines)

    def _find_window(self, api: _WinApi, title: str) -> tuple[int, str]:
        needle = str(title or "").strip().lower()
        if not needle:
            raise RuntimeError("no window title given")
        matches = [
            (hwnd, t) for hwnd, _pid, t, _vis in self._enumerate(api)
            if needle in t.lower()
        ]
        if not matches:
            raise RuntimeError(f"no window whose title contains '{title}'")
        hwnd, full = matches[0]
        return hwnd, full

    def focus_window(self, title: str) -> str:
        api = self._win()
        hwnd, full = self._find_window(api, title)
        u = api.user32
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, SW_RESTORE)
        ok = bool(u.SetForegroundWindow(hwnd))
        if ok:
            return f"focused window '{full}' (hwnd=0x{hwnd:08x})"
        return (
            f"requested focus for window '{full}' (hwnd=0x{hwnd:08x}) but "
            "Windows blocked SetForegroundWindow (the owning app keeps focus)"
        )

    def move_window(
        self,
        title: str,
        x: int,
        y: int,
        width: int | None = None,
        height: int | None = None,
    ) -> str:
        api = self._win()
        hwnd, full = self._find_window(api, title)
        u = api.user32
        w = int(width) if width is not None else 0
        h = int(height) if height is not None else 0
        flags = SWP_NOZORDER | SWP_NOACTIVATE
        if width is None and height is None:
            flags |= SWP_NOSIZE
        if not u.SetWindowPos(hwnd, None, int(x), int(y), w, h, flags):
            raise RuntimeError(
                f"SetWindowPos failed for '{full}' "
                f"(last error {ctypes.get_last_error()})"
            )
        size = ""
        if width is not None or height is not None:
            size = f" to {w or 'keep'}x{h or 'keep'}"
        return (
            f"moved window '{full}' (hwnd=0x{hwnd:08x}) to "
            f"({int(x)}, {int(y)}){size}"
        )

    # ------------------------------------------------------------ clipboard
    def _open_clipboard(self, api: _WinApi) -> bool:
        for _ in range(CLIPBOARD_RETRIES):
            if api.user32.OpenClipboard(None):
                return True
            time.sleep(CLIPBOARD_RETRY_DELAY)
        return False

    def get_clipboard(self) -> str:
        api = self._win()
        u, k = api.user32, api.kernel32
        if not self._open_clipboard(api):
            raise RuntimeError(
                f"clipboard is busy - OpenClipboard failed after "
                f"{CLIPBOARD_RETRIES} attempts"
            )
        try:
            if not u.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return "clipboard holds no text"
            handle = u.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                raise RuntimeError(
                    "GetClipboardData returned no data "
                    f"(last error {ctypes.get_last_error()})"
                )
            ptr = k.GlobalLock(handle)
            if not ptr:
                raise RuntimeError("GlobalLock failed on the clipboard handle")
            try:
                text = ctypes.wstring_at(ptr)
            finally:
                k.GlobalUnlock(handle)
        finally:
            u.CloseClipboard()
        if not text:
            return "clipboard holds no text"
        shown = text if len(text) <= 2000 else text[:2000] + "..."
        return f"clipboard text ({len(text)} chars): {shown}"

    def set_clipboard(self, text: str) -> str:
        api = self._win()
        u, k = api.user32, api.kernel32
        content = str(text)
        if not self._open_clipboard(api):
            raise RuntimeError(
                f"clipboard is busy - OpenClipboard failed after "
                f"{CLIPBOARD_RETRIES} attempts"
            )
        handle = None
        try:
            u.EmptyClipboard()
            buffer = content + "\x00"
            size = len(buffer) * ctypes.sizeof(ctypes.c_wchar)
            handle = k.GlobalAlloc(GMEM_MOVEABLE, size)
            if not handle:
                raise RuntimeError("GlobalAlloc failed for the clipboard text")
            ptr = k.GlobalLock(handle)
            if not ptr:
                raise RuntimeError("GlobalLock failed on the clipboard buffer")
            try:
                ctypes.memmove(ptr, ctypes.c_wchar_p(buffer), size)
            finally:
                k.GlobalUnlock(handle)
            if not u.SetClipboardData(CF_UNICODETEXT, handle):
                raise RuntimeError(
                    f"SetClipboardData failed (last error "
                    f"{ctypes.get_last_error()})"
                )
            handle = None  # ownership transferred to the system
        finally:
            if handle:
                k.GlobalFree(handle)
            u.CloseClipboard()
        return f"clipboard set to {len(content)} character(s)"
