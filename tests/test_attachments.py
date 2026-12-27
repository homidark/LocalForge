"""Any-file chat attachment helpers (no extension or type restrictions)."""

import os
import tempfile
import unittest

from localforge.core.attachments import (
    format_attachments,
    format_size,
    inspect_attachment,
)


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, data):
        path = os.path.join(self.root, name)
        mode = "wb" if isinstance(data, (bytes, bytearray)) else "w"
        if isinstance(data, str):
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(data)
        else:
            with open(path, "wb") as fh:
                fh.write(bytes(data))
        return path

    def test_exe_is_attached_and_shown_as_executable_binary(self):
        path = self._write("program.exe", b"MZ\x90\x00\x03\x00" + bytes(range(48)))
        info = inspect_attachment(path)
        self.assertEqual(info.kind, "binary")
        self.assertTrue(info.executable)
        self.assertIn("PE/DOS executable", info.format)
        out = format_attachments([path])
        self.assertIn("program.exe", out)
        self.assertIn("PE/DOS executable [executable]", out)
        self.assertIn("NOT executed", out)
        self.assertIn("4d 5a 90 00", out)

    def test_non_executable_binary_is_attached(self):
        path = self._write(
            "picture.png", b"\x89PNG\r\n\x1a\n" + b"\x00\x01\x02\x03" * 20
        )
        info = inspect_attachment(path)
        self.assertEqual(info.kind, "binary")
        self.assertFalse(info.executable)
        self.assertEqual(info.format, "PNG image")
        out = format_attachments([path])
        self.assertIn("PNG image", out)
        self.assertIn("Binary file attached as data", out)
        self.assertIn("89 50 4e 47", out)

    def test_text_file_with_any_extension_is_attached(self):
        path = self._write("notes.unusual-ext", "hello attachment world")
        info = inspect_attachment(path)
        self.assertEqual(info.kind, "text")
        self.assertFalse(info.executable)
        out = format_attachments([path])
        self.assertIn("hello attachment world", out)
        self.assertIn("=== END ATTACHED FILE: notes.unusual-ext ===", out)

    def test_shebang_script_without_extension_is_executable_text(self):
        path = self._write("runner", "#!/bin/sh\necho attached\n")
        info = inspect_attachment(path)
        self.assertEqual(info.kind, "text")
        self.assertTrue(info.executable)
        self.assertIn("shebang", info.format)
        self.assertIn("echo attached", info.preview)

    def test_every_extension_is_accepted(self):
        files = []
        samples = {
            "app.exe": b"MZ" + b"\x00" * 30,
            "lib.dll": b"MZ" + b"\x00" * 30,
            "run.bat": "@echo off\r\necho hi\r\n",
            "note.txt": "plain text",
            "image.png": b"\x89PNG\r\n\x1a\n" + b"\x00" * 20,
            "doc.pdf": b"%PDF-1.4\n" + b"\x00" * 20,
            "pack.zip": b"PK\x03\x04" + b"\x00" * 20,
            "raw.bin": bytes(range(64)),
            "weights.gguf": b"GGUF" + b"\x00" * 40,
            "archive.tar.gz": b"\x1f\x8b\x08" + b"\x00" * 30,
            "no_extension": b"\x00\x01\x02\x03" * 10,
        }
        for name, data in samples.items():
            files.append(self._write(name, data))
        out = format_attachments(files)
        self.assertIn(f"[ATTACHMENTS: {len(files)} file(s)]", out)
        for name in samples:
            self.assertIn(f"=== ATTACHED FILE: {name} ===", out)
        self.assertIn("PE/DOS executable", out)
        self.assertIn("run.bat", out)
        self.assertIn("raw.bin", out)

    def test_large_text_is_truncated_with_a_clear_marker(self):
        path = self._write("big.txt", "A" * 9000)
        info = inspect_attachment(path, text_limit=120)
        self.assertTrue(info.truncated)
        self.assertEqual(info.shown, 120)
        out = format_attachments([path], text_chars=120)
        self.assertIn("first 120 characters shown", out)
        self.assertIn("A" * 120, out)
        self.assertNotIn("A" * 121, out)

    def test_binary_preview_limit(self):
        path = self._write("data.bin", b"\x00\x01\x02\x03" * 1000)
        info = inspect_attachment(path, binary_limit=32)
        self.assertEqual(info.kind, "binary")
        self.assertEqual(info.shown, 32)
        self.assertTrue(info.truncated)
        self.assertNotIn("00000020", info.preview)

    def test_total_budget_is_respected_and_omitted_files_are_named(self):
        files = [self._write(f"f{i}.txt", ("content " + str(i)) * 200) for i in range(4)]
        out = format_attachments(files, total_chars=700, text_chars=600)
        self.assertLessEqual(len(out), 700)
        self.assertTrue(out.startswith("[ATTACHMENTS: 4 file(s)]"))
        self.assertTrue(
            "omitted" in out or "truncated" in out,
            out[-200:],
        )

    def test_utf16_text_is_decoded(self):
        path = os.path.join(self.root, "wide.txt")
        with open(path, "wb") as fh:
            fh.write("hello Ω".encode("utf-16"))
        info = inspect_attachment(path)
        self.assertEqual(info.kind, "text")
        self.assertIn("hello Ω", info.preview)

    def test_cp1252_text_is_decoded(self):
        path = self._write("legacy.txt", b"caf\xe9\r\nnext line\r\n")
        info = inspect_attachment(path)
        self.assertEqual(info.kind, "text")
        self.assertIn("café", info.preview)

    def test_empty_file_is_accepted(self):
        path = self._write("empty.bin", b"")
        info = inspect_attachment(path)
        self.assertTrue(info.ok)
        self.assertEqual(info.size, 0)
        self.assertIn("(empty file)", format_attachments([path]))

    def test_missing_file_and_directory_become_error_blocks(self):
        missing = os.path.join(self.root, "gone.exe")
        out = format_attachments([missing])
        self.assertIn("gone.exe", out)
        self.assertIn("file not found", out)
        folder = os.path.join(self.root, "folder")
        os.mkdir(folder)
        info = inspect_attachment(folder)
        self.assertEqual(info.kind, "directory")
        self.assertIn("directories are not attached", format_attachments([folder]))

    def test_format_size(self):
        self.assertEqual(format_size(0), "0 B")
        self.assertEqual(format_size(1536), "1.5 KB")


if __name__ == "__main__":
    unittest.main()
