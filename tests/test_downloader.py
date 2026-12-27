import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from localforge.core.downloader import Download, DownloadManager


class RangeHandler(BaseHTTPRequestHandler):
    content = b"GGUF" + bytes(range(251)) * 40
    default_content = content
    supports_ranges = True
    reject_ranges = False
    requested_ranges: list[str] = []

    def do_GET(self):
        requested = self.headers.get("Range", "")
        self.requested_ranges.append(requested)
        if self.reject_ranges and requested:
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.supports_ranges and requested.startswith("bytes="):
            start_text, end_text = requested[6:].split("-", 1)
            start = int(start_text)
            if start >= len(self.content):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(self.content)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            end = min(int(end_text), len(self.content) - 1) if end_text else len(self.content) - 1
            body = self.content[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.content)}")
        else:
            body = self.content
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        pass


class DownloadManagerTests(unittest.TestCase):
    def setUp(self):
        RangeHandler.requested_ranges = []
        RangeHandler.supports_ranges = True
        RangeHandler.reject_ranges = False
        RangeHandler.content = RangeHandler.default_content
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/model.gguf"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2)

    def _download(self, dest_dir: Path):
        finished = threading.Event()
        manager = DownloadManager(log=Mock())
        task = manager.start(
            repo_id="test/model",
            filename="model.gguf",
            url=self.url,
            dest_dir=dest_dir,
            on_finish=lambda _task: finished.set(),
        )
        self.assertTrue(finished.wait(5), "download did not finish")
        return task

    def test_fresh_download_uses_multiple_ranges_and_reassembles_file(self):
        with TemporaryDirectory() as directory, patch(
            "localforge.core.downloader.RANGE_SIZE", 1024
        ), patch("localforge.core.downloader.CHUNK", 256):
            task = self._download(Path(directory))

            self.assertEqual(task.status, "done")
            self.assertEqual(task.dest.read_bytes(), RangeHandler.content)
            self.assertGreater(len(RangeHandler.requested_ranges), 2)
            self.assertTrue(task.verified)

    def test_server_without_range_support_falls_back_to_streaming(self):
        RangeHandler.supports_ranges = False
        with TemporaryDirectory() as directory:
            task = self._download(Path(directory))

            self.assertEqual(task.status, "done")
            self.assertEqual(task.dest.read_bytes(), RangeHandler.content)
            self.assertEqual(RangeHandler.requested_ranges, ["bytes=0-0"])
            self.assertTrue(task.verified)

    def test_rejected_ranges_retry_as_a_direct_download(self):
        RangeHandler.reject_ranges = True
        with TemporaryDirectory() as directory:
            task = self._download(Path(directory))

            self.assertEqual(task.status, "done")
            self.assertTrue(task.fallback)
            self.assertEqual(task.dest.read_bytes(), RangeHandler.content)
            self.assertEqual(RangeHandler.requested_ranges, ["bytes=0-0", ""])

    def test_download_with_a_bad_gguf_header_is_rejected(self):
        RangeHandler.content = b"NOPE" + b"\x00" * 256
        with TemporaryDirectory() as directory:
            task = self._download(Path(directory))

            self.assertEqual(task.status, "error")
            self.assertIn("GGUF", task.error)
            self.assertFalse(task.dest.exists())

    def test_existing_partial_file_resumes_with_a_single_range(self):
        with TemporaryDirectory() as directory:
            dest_dir = Path(directory)
            part = dest_dir / "model.gguf.part"
            part.write_bytes(RangeHandler.content[:1024])

            task = self._download(dest_dir)

            self.assertEqual(task.status, "done")
            self.assertEqual(task.dest.read_bytes(), RangeHandler.content)
            self.assertEqual(RangeHandler.requested_ranges, ["bytes=1024-"])

    def test_oversized_partial_file_is_restarted_after_http_416(self):
        with TemporaryDirectory() as directory:
            dest_dir = Path(directory)
            part = dest_dir / "model.gguf.part"
            part.write_bytes(RangeHandler.content + b"stale")
            partial_size = part.stat().st_size

            task = self._download(dest_dir)

            self.assertEqual(task.status, "done")
            self.assertEqual(task.dest.read_bytes(), RangeHandler.content)
            self.assertEqual(RangeHandler.requested_ranges[0], f"bytes={partial_size}-")

    def test_complete_partial_file_is_accepted_after_http_416(self):
        with TemporaryDirectory() as directory:
            dest_dir = Path(directory)
            part = dest_dir / "model.gguf.part"
            part.write_bytes(RangeHandler.content)

            task = self._download(dest_dir)

            self.assertEqual(task.status, "done")
            self.assertEqual(task.done, len(RangeHandler.content))
            self.assertEqual(task.dest.read_bytes(), RangeHandler.content)
            self.assertEqual(
                RangeHandler.requested_ranges,
                [f"bytes={len(RangeHandler.content)}-"],
            )

    def test_interrupted_parallel_download_keeps_only_contiguous_completed_ranges(self):
        with TemporaryDirectory() as directory:
            part = Path(directory) / "model.gguf.part"
            part.write_bytes(b"0123456789")
            task = Download("test/model", "model.gguf", self.url, part.with_suffix(""))

            DownloadManager._retain_completed_prefix(
                part,
                [(0, 3), (4, 7), (8, 9)],
                {0, 2},
                task,
            )

            self.assertEqual(part.read_bytes(), b"0123")
            self.assertEqual(task.done, 4)


if __name__ == "__main__":
    unittest.main()
