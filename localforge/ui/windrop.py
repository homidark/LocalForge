"""Native Windows file-drop fallback for elevated LocalForge windows.

Windows UIPI blocks OLE drag-and-drop from a normal (medium-integrity)
Explorer or Desktop into an elevated process.  Qt's OLE drop target never
sees the drag, so ``setAcceptDrops`` and the Qt drag events appear dead.

The classic Win32 ``CF_HDROP`` path still works for elevated windows once:

* the window allows ``WM_DROPFILES`` / ``WM_COPYDATA`` / ``0x0049``
  through UIPI with ``ChangeWindowMessageFilterEx``;
* Qt's blocked OLE target is revoked and ``DragAcceptFiles`` enables the
  window for ``WM_DROPFILES``;
* the application intercepts ``WM_DROPFILES`` and reads the paths with
  ``DragQueryFileW``.

This module is only activated when the process is elevated (or when
``force=True`` is passed for an explicit end-to-end test).  Normal runs keep
using Qt's full OLE drag-and-drop so non-file drags and hover feedback are
unchanged.
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Callable, Iterable

from PySide6.QtCore import QAbstractNativeEventFilter

WM_DROPFILES = 0x0233
WM_COPYDATA = 0x004A
WM_COPYGLOBALDATA = 0x0049
MSGFLT_ALLOW = 1
_GENERIC_MSG = b"windows_generic_MSG"


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
        ("lPrivate", wintypes.DWORD),
    ]


if os.name == "nt":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)

    _shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    _shell32.DragAcceptFiles.restype = None

    _shell32.DragQueryFileW.argtypes = [
        wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT
    ]
    _shell32.DragQueryFileW.restype = wintypes.UINT

    _shell32.DragFinish.argtypes = [wintypes.HANDLE]
    _shell32.DragFinish.restype = None

    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL

    _user32.ChangeWindowMessageFilterEx.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.DWORD, ctypes.c_void_p
    ]
    _user32.ChangeWindowMessageFilterEx.restype = wintypes.BOOL

    _shell32.IsUserAnAdmin.argtypes = []
    _shell32.IsUserAnAdmin.restype = wintypes.BOOL

    _ole32.RevokeDragDrop.argtypes = [wintypes.HWND]
    _ole32.RevokeDragDrop.restype = ctypes.c_long
else:  # pragma: no cover - non-Windows import path
    _user32 = _shell32 = _ole32 = None


def is_windows_elevated() -> bool:
    """True when this Windows process is running with administrator rights."""
    if os.name != "nt":
        return False
    try:
        return bool(_shell32.IsUserAnAdmin())
    except Exception:
        return False


def extract_hdrop_paths(hdrop) -> list[str]:
    """Read and finish an HDROP handle (as carried by ``WM_DROPFILES``)."""
    if os.name != "nt":
        return []
    handle = wintypes.HANDLE(int(hdrop))
    paths: list[str] = []
    try:
        count = int(_shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0))
        for index in range(count):
            length = int(_shell32.DragQueryFileW(handle, index, None, 0))
            if not length:
                continue
            buf = ctypes.create_unicode_buffer(length + 1)
            if _shell32.DragQueryFileW(handle, index, buf, length + 1):
                value = buf.value
                if value:
                    paths.append(os.path.normpath(value))
    finally:
        try:
            _shell32.DragFinish(handle)
        except Exception:
            pass
    return paths


class WindowsFileDropFilter(QAbstractNativeEventFilter):
    """Route native ``WM_DROPFILES`` drops for one top-level window."""

    def __init__(self, hwnd: int, on_files: Callable[[list[str]], None]) -> None:
        super().__init__()
        self._hwnd = int(hwnd)
        self._on_files = on_files

    def nativeEventFilter(self, event_type, message):
        try:
            if bytes(event_type) != _GENERIC_MSG:
                return False
        except Exception:
            return False
        try:
            msg = ctypes.cast(int(message), ctypes.POINTER(_MSG)).contents
        except Exception:
            return False
        if int(msg.message) != WM_DROPFILES:
            return False
        if int(msg.hwnd or 0) != self._hwnd:
            return False
        try:
            paths = extract_hdrop_paths(msg.wParam)
        except Exception:
            paths = []
        if paths:
            try:
                self._on_files(paths)
            except Exception:
                pass
        return True


class NativeFileDropHandle:
    """Installed native drop bridge; call :func:`uninstall_windows_file_drop`."""

    def __init__(self, hwnd: int, event_filter: WindowsFileDropFilter) -> None:
        self.hwnd = hwnd
        self.filter = event_filter


def install_windows_file_drop(window, on_files: Callable[[Iterable[str]], None],
                              *, force: bool = False):
    """Enable native ``WM_DROPFILES`` drops for an elevated window.

    Returns a :class:`NativeFileDropHandle` when installed, otherwise None.
    Normal (non-elevated) runs are left to Qt's OLE drag-and-drop.
    """
    if os.name != "nt" or not bool(force or is_windows_elevated()):
        return None
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return None
        hwnd = int(window.winId())
        if not hwnd or not _user32.IsWindow(hwnd):
            return None
        for message in (WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA):
            try:
                _user32.ChangeWindowMessageFilterEx(
                    hwnd, message, MSGFLT_ALLOW, None
                )
            except Exception:
                pass
        try:
            _ole32.RevokeDragDrop(hwnd)
        except Exception:
            pass
        _shell32.DragAcceptFiles(hwnd, True)
        event_filter = WindowsFileDropFilter(hwnd, lambda paths: on_files(list(paths)))
        app.installNativeEventFilter(event_filter)
        return NativeFileDropHandle(hwnd, event_filter)
    except Exception:
        return None


def uninstall_windows_file_drop(handle) -> None:
    """Remove a previously installed native drop bridge."""
    if handle is None:
        return
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(handle.filter)
    except Exception:
        pass
    try:
        if os.name == "nt" and _shell32 is not None:
            _shell32.DragAcceptFiles(handle.hwnd, False)
    except Exception:
        pass
