"""Composer attachment UI: any file type, including .exe and plain files."""

import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LOCALFORGE_EDITION", "full")


class _FakeConfig:
    def __init__(self):
        self.data = {
            "ctx": 4096,
            "routing": "auto",
            "max_tokens": 512,
            "agent_enabled": False,
            "fast_agent": True,
        }

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value

    def sampling(self):
        return {
            "max_tokens": int(self.data.get("max_tokens", 512)),
            "temperature": 0.7,
            "top_p": 0.9,
        }


class _FakeLog:
    def info(self, *_args, **_kwargs):
        pass

    def warn(self, *_args, **_kwargs):
        pass

    def error(self, *_args, **_kwargs):
        pass


class _FakeRuntime:
    name = "localforge"
    label = "LOCALFORGE"

    def __init__(self, running=True, loading=False):
        self.state = SimpleNamespace(
            loading=loading,
            running=running,
            backend="cpu",
            model_path=os.path.join("models", "test-model.gguf"),
        )

    @property
    def running(self):
        return self.state.running


class _FakeTools:
    control = "ask"
    policy = {}
    danger = False
    admin = False
    approver = None

    def specs(self):
        return []


class _FakeAgent:
    def __init__(self):
        self.calls = []

    def run(self, messages, *, sampling, enable_tools=True, max_steps=8,
            extra=None, on_event=None, cancel=None):
        self.calls.append({
            "messages": [dict(m) for m in messages],
            "sampling": dict(sampling),
            "enable_tools": enable_tools,
            "extra": extra,
        })
        if on_event:
            on_event({"type": "delta", "text": "attached-ok"})
        return {
            "ok": True,
            "text": "attached-ok",
            "steps": 1,
            "usage": {"completion_tokens": 2},
        }


class _FakeCtx:
    def __init__(self, running=True, loading=False):
        self.config = _FakeConfig()
        self.log = _FakeLog()
        self.runtime = _FakeRuntime(running=running, loading=loading)
        self.tools = _FakeTools()
        self.agent = _FakeAgent()
        self.models = []

    def installed_models(self):
        return self.models


class ComposerAttachmentUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except Exception:  # pragma: no cover
            raise unittest.SkipTest("PySide6 is not available")
        cls.app = QApplication.instance() or QApplication([])
        cls.QApplication = QApplication

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.exe = self._write("program.exe", b"MZ\x90\x00\x03\x00" + bytes(range(32)))
        self.txt = self._write("notes.txt", "hello text attached\n")
        self.bin = self._write("payload.bin", b"\x00\x01\x02\x03" * 40)
        self.noext = self._write("runme", b"#!/bin/sh\necho hi\n")

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, data):
        path = os.path.join(self.root, name)
        if isinstance(data, str):
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(data)
        else:
            with open(path, "wb") as fh:
                fh.write(data)
        return path

    def _panel(self, running=True, loading=False):
        from localforge.ui.panels.chat import ChatPanel

        ctx = _FakeCtx(running=running, loading=loading)
        panel = ChatPanel(ctx)
        panel._test_messages = []
        panel.status_message.connect(panel._test_messages.append)
        self.app.processEvents()
        return panel, ctx

    def _wait_done(self, panel, timeout=5.0):
        deadline = time.time() + timeout
        while panel._busy and time.time() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.app.processEvents()
        self.assertFalse(panel._busy, "worker did not finish in time")

    def test_dialog_uses_unfiltered_file_list_and_attaches_every_type(self):
        panel, _ctx = self._panel()
        try:
            with mock.patch(
                "localforge.ui.panels.chat.QFileDialog.getOpenFileNames",
                return_value=([self.exe, self.txt, self.bin, self.noext], "All files (*)"),
            ) as picker:
                panel.choose_attachments()
            picker.assert_called_once()
            args = picker.call_args.args
            # Title, start directory, filter - no suffix restriction.
            self.assertIn("Attach files", args[1])
            self.assertEqual(args[3], "All files (*)")
            self.assertEqual(
                panel._attachments,
                [os.path.abspath(p) for p in (self.exe, self.txt, self.bin, self.noext)],
            )
            self.assertEqual(len(panel._attachment_widgets), 4)
            chip_texts = [w.text() for w in panel._attachment_widgets]
            self.assertTrue(any("program.exe" in t for t in chip_texts))
            self.assertTrue(any("notes.txt" in t for t in chip_texts))
            self.assertTrue(any("payload.bin" in t for t in chip_texts))
            self.assertTrue(any("runme" in t for t in chip_texts))
            self.assertIn("any file type accepted", " ".join(panel._test_messages))
            self.assertIn("every extension", panel.attach_btn.toolTip().lower())
            self.assertIn(".exe", panel.attach_btn.toolTip())
        finally:
            panel.deleteLater()
            self.app.processEvents()

    def test_add_deduplicate_remove_and_clear(self):
        panel, _ctx = self._panel()
        try:
            panel.attach_files([
                self.exe, self.exe, self.txt,
                os.path.join(self.root, "does-not-exist.bin"),
                self.root,
            ])
            self.assertEqual(panel._attachments, [os.path.abspath(self.exe), os.path.abspath(self.txt)])
            self.assertEqual(len(panel._attachment_widgets), 2)
            panel.remove_attachment(os.path.abspath(self.exe))
            self.assertEqual(panel._attachments, [os.path.abspath(self.txt)])
            self.assertEqual(len(panel._attachment_widgets), 1)
            panel.clear_attachments()
            self.assertEqual(panel._attachments, [])
            self.assertEqual(panel._attachment_widgets, [])
        finally:
            panel.deleteLater()
            self.app.processEvents()

    def test_send_sends_exe_and_text_attachments_to_model(self):
        panel, ctx = self._panel()
        try:
            panel.attach_files([self.exe, self.txt, self.bin])
            panel.input.setPlainText("Inspect these files")
            panel.send()
            self._wait_done(panel)
            self.assertEqual(len(ctx.agent.calls), 1)
            call = ctx.agent.calls[0]
            user_messages = [m for m in call["messages"] if m.get("role") == "user"]
            self.assertEqual(len(user_messages), 1)
            content = user_messages[-1]["content"]
            self.assertIn("Inspect these files", content)
            self.assertIn("=== ATTACHED FILE: program.exe ===", content)
            self.assertIn("PE/DOS executable [executable]", content)
            self.assertIn("4d 5a 90 00", content)
            self.assertIn("NOT executed", content)
            self.assertIn("hello text attached", content)
            self.assertIn("=== ATTACHED FILE: payload.bin ===", content)
            self.assertIn("00000000", content)
            # Attachments push an auto route to the full response path.
            self.assertGreaterEqual(call["sampling"]["max_tokens"], 1024)
            # Chips and composer are cleared after sending.
            self.assertEqual(panel._attachments, [])
            self.assertEqual(panel._attachment_widgets, [])
            self.assertEqual(panel.input.toPlainText(), "")
            # Transcript keeps the user text and names the attached files.
            transcript = panel.transcript.toPlainText()
            self.assertIn("Inspect these files", transcript)
            self.assertIn("[Attached: program.exe", transcript)
            self.assertIn("[Attached: notes.txt", transcript)
            self.assertIn("attached-ok", transcript)
        finally:
            panel.deleteLater()
            self.app.processEvents()

    def test_attachment_only_send_uses_default_prompt(self):
        panel, ctx = self._panel()
        try:
            panel.attach_files([self.exe])
            panel.send()
            self._wait_done(panel)
            self.assertEqual(len(ctx.agent.calls), 1)
            user_messages = [
                m for m in ctx.agent.calls[0]["messages"] if m.get("role") == "user"
            ]
            content = user_messages[-1]["content"]
            self.assertIn("Analyze the attached file(s).", content)
            self.assertIn("program.exe", content)
            transcript = panel.transcript.toPlainText()
            self.assertIn("[Attached: program.exe", transcript)
            self.assertNotIn("Analyze the attached file(s).", transcript)
        finally:
            panel.deleteLater()
            self.app.processEvents()

    def test_missing_file_at_send_time_is_reported_not_fatal(self):
        panel, ctx = self._panel()
        try:
            panel.attach_files([self.txt])
            os.remove(self.txt)
            panel.input.setPlainText("Read it")
            panel.send()
            self._wait_done(panel)
            content = [
                m for m in ctx.agent.calls[0]["messages"] if m.get("role") == "user"
            ][-1]["content"]
            self.assertIn("notes.txt", content)
            self.assertIn("file not found", content)
            self.assertIn("attached-ok", panel.transcript.toPlainText())
        finally:
            panel.deleteLater()
            self.app.processEvents()

    def test_drag_and_drop_urls_are_local_files_only(self):
        from PySide6.QtCore import QMimeData, QUrl
        from localforge.ui.panels.chat import ChatPanel

        mime = QMimeData()
        mime.setUrls([
            QUrl.fromLocalFile(self.exe),
            QUrl("https://example.com/not-a-local-file.txt"),
            QUrl.fromLocalFile(self.txt),
        ])
        self.assertEqual(
            [os.path.normpath(p) for p in ChatPanel._local_file_paths(mime)],
            [os.path.normpath(self.exe), os.path.normpath(self.txt)],
        )
        self.assertEqual(ChatPanel._local_file_paths(QMimeData()), [])

    def _send_drop(self, widget, paths):
        from PySide6.QtCore import QMimeData, QPoint, QUrl, Qt
        from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        pos = QPoint(5, 5)
        enter = QDragEnterEvent(
            pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier
        )
        move = QDragMoveEvent(
            pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier
        )
        drop = QDropEvent(
            pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier
        )
        for event in (enter, move, drop):
            self.QApplication.sendEvent(widget, event)
        self.app.processEvents()
        return enter, move, drop

    def test_drop_events_on_composer_attach_files_without_pasting_urls(self):
        panel, _ctx = self._panel()
        try:
            targets = [
                panel,
                panel.input,
                panel.input.viewport(),
                panel.transcript,
                panel.transcript.viewport(),
            ]
            for target in targets:
                panel._attachments = []
                panel._rebuild_attachment_bar()
                panel.input.setPlainText("keep me")
                enter, move, drop = self._send_drop(target, [self.exe])
                self.assertTrue(enter.isAccepted(), target)
                self.assertTrue(move.isAccepted(), target)
                self.assertTrue(drop.isAccepted(), target)
                self.assertEqual(
                    panel._attachments, [os.path.abspath(self.exe)], target
                )
                self.assertEqual(panel.input.toPlainText(), "keep me", target)
                self.assertNotIn("file:///", panel.input.toPlainText())
        finally:
            panel.deleteLater()
            self.app.processEvents()

    def test_main_window_filter_and_drop_route_files_from_any_child(self):
        from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl
        from PySide6.QtGui import QDropEvent
        from PySide6.QtWidgets import QApplication, QLineEdit, QMainWindow
        from localforge.ui.main_window import MainWindow

        class _ChatRecorder:
            def __init__(self):
                self.batches = []

            def attach_files(self, paths):
                self.batches.append(list(paths))

        class _DropHarness(MainWindow):
            def __init__(self):
                QMainWindow.__init__(self)
                self.setAcceptDrops(True)
                self.chat = _ChatRecorder()
                self.search = QLineEdit(self)
                self.search.setGeometry(0, 0, 200, 30)
                self.search.setAcceptDrops(True)
                self._app = QApplication.instance()
                self._app.installEventFilter(self)

        win = _DropHarness()
        win.show()
        self.app.processEvents()
        try:
            _enter, _move, drop = self._send_drop(win.search, [self.txt])
            self.assertTrue(drop.isAccepted())
            self.assertEqual(
                win.chat.batches, [[os.path.abspath(self.txt)]]
            )
            self.assertEqual(win.search.text(), "")

            # Non-file drags are not claimed by the window filter.
            win.chat.batches.clear()
            mime = QMimeData()
            mime.setUrls([QUrl("https://example.com/not-a-file.txt")])
            other = QDropEvent(
                QPoint(5, 5), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier
            )
            QApplication.sendEvent(win.search, other)
            self.assertEqual(win.chat.batches, [])

            # The window's own drop handlers also work without the app filter.
            win._app.removeEventFilter(win)
            _enter, _move, drop = self._send_drop(win, [self.exe])
            self.assertTrue(drop.isAccepted())
            self.assertEqual(
                win.chat.batches, [[os.path.abspath(self.exe)]]
            )
        finally:
            try:
                win._app.removeEventFilter(win)
            except Exception:
                pass
            win.deleteLater()
            self.app.processEvents()

    def test_clear_chat_also_clears_attachments(self):
        panel, _ctx = self._panel()
        try:
            panel.attach_files([self.exe])
            self.assertEqual(len(panel._attachments), 1)
            panel.clear_chat()
            self.assertEqual(panel._attachments, [])
            self.assertEqual(panel._attachment_widgets, [])
        finally:
            panel.deleteLater()
            self.app.processEvents()

    def test_second_attachment_reports_total_count(self):
        panel, _ctx = self._panel()
        try:
            panel._test_messages.clear()
            panel.attach_files([self.exe])
            panel.attach_files([self.txt])
            self.assertTrue(
                any(
                    "(2 attached) - any file type accepted" in msg
                    for msg in panel._test_messages
                ),
                panel._test_messages,
            )
        finally:
            panel.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
