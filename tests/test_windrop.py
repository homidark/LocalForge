"""Windows native WM_DROPFILES fallback (elevated drag-and-drop) tests."""

import ctypes
import os
import tempfile
import unittest
from ctypes import wintypes


class _DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wintypes.DWORD),
        ("pt", wintypes.POINT),
        ("fNC", wintypes.BOOL),
        ("fWide", wintypes.BOOL),
    ]


def _make_hdrop(paths):
    if os.name != "nt":
        raise unittest.SkipTest("Windows-only HDROP test")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    payload = ("\0".join(paths) + "\0\0").encode("utf-16-le")
    header = _DROPFILES()
    header.pFiles = ctypes.sizeof(_DROPFILES)
    header.pt = wintypes.POINT(0, 0)
    header.fNC = False
    header.fWide = True
    size = ctypes.sizeof(_DROPFILES) + len(payload)
    handle = kernel32.GlobalAlloc(0x0002 | 0x0040, size)  # MOVEABLE | ZEROINIT
    if not handle:
        raise OSError(ctypes.get_last_error(), "GlobalAlloc failed")
    ptr = kernel32.GlobalLock(handle)
    try:
        ctypes.memmove(ptr, ctypes.byref(header), ctypes.sizeof(_DROPFILES))
        ctypes.memmove(ptr + ctypes.sizeof(_DROPFILES), payload, len(payload))
    finally:
        kernel32.GlobalUnlock(handle)
    return handle


@unittest.skipUnless(os.name == "nt", "Windows-only")
class WindowsNativeDropTests(unittest.TestCase):
    def setUp(self):
        from localforge.ui import windrop

        self.windrop = windrop
        self._tmp = tempfile.TemporaryDirectory()
        self.file_a = os.path.join(self._tmp.name, "alpha.txt")
        self.file_b = os.path.join(self._tmp.name, "café.exe")
        for path in (self.file_a, self.file_b):
            with open(path, "wb") as fh:
                fh.write(b"test")

    def tearDown(self):
        self._tmp.cleanup()

    def test_extract_hdrop_reads_multiple_wide_paths_and_finishes(self):
        handle = _make_hdrop([self.file_a, self.file_b])
        paths = self.windrop.extract_hdrop_paths(handle)
        self.assertEqual(
            paths,
            [os.path.normpath(self.file_a), os.path.normpath(self.file_b)],
        )

    def test_native_filter_routes_generic_wm_dropfiles_only(self):
        got = []
        hwnd = 0x12345
        # The filter is constructed with our target HWND; the MSG carries it.
        flt = self.windrop.WindowsFileDropFilter(hwnd, got.append)
        handle = _make_hdrop([self.file_a])
        msg = self.windrop._MSG()
        msg.hwnd = hwnd
        msg.message = self.windrop.WM_DROPFILES
        msg.wParam = handle
        addr = ctypes.addressof(msg)

        # Qt also emits dispatcher messages; only the generic one runs.
        self.assertFalse(
            flt.nativeEventFilter(b"windows_dispatcher_MSG", addr)
        )
        self.assertEqual(got, [])

        self.assertTrue(flt.nativeEventFilter(b"windows_generic_MSG", addr))
        self.assertEqual(got, [[os.path.normpath(self.file_a)]])

    def test_native_filter_ignores_other_messages_and_windows(self):
        got = []
        flt = self.windrop.WindowsFileDropFilter(0x12345, got.extend)
        msg = self.windrop._MSG()
        msg.hwnd = 0x12345
        msg.message = self.windrop.WM_COPYDATA
        msg.wParam = 0
        self.assertFalse(
            flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
        )
        msg.hwnd = 0x54321
        msg.message = self.windrop.WM_DROPFILES
        self.assertFalse(
            flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
        )
        self.assertEqual(got, [])

    def test_is_windows_elevated_returns_bool(self):
        self.assertIsInstance(self.windrop.is_windows_elevated(), bool)

    def test_uninstall_accepts_none(self):
        self.windrop.uninstall_windows_file_drop(None)


if __name__ == "__main__":
    unittest.main()
