"""Resumable Hugging Face file downloads with live progress."""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import requests

from ..logbus import LogBus

CHUNK = 1024 * 1024
RANGE_SIZE = 64 * 1024 * 1024
RANGE_WORKERS = 8
MAX_ACTIVE_RANGES = 8
CONTENT_RANGE_RE = re.compile(r"^bytes (\d+)-(\d+)/(\d+)$", re.IGNORECASE)
UNSATISFIED_RANGE_RE = re.compile(r"^bytes \*/(\d+)$", re.IGNORECASE)


@dataclass
class Download:
    repo_id: str
    filename: str
    url: str
    dest: Path
    total: int = 0
    done: int = 0
    status: str = "queued"      # queued | running | done | error | cancelled
    error: str = ""
    verified: bool = False
    fallback: bool = False      # the ranged transfer failed; a direct GET succeeded
    started: float = field(default_factory=time.time)
    finished: float = 0.0
    _cancel: threading.Event = field(default_factory=threading.Event)
    _progress_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def pct(self) -> float:
        if self.total <= 0:
            return 0.0
        return min(100.0, self.done * 100.0 / self.total)

    @property
    def speed_mbps(self) -> float:
        elapsed = max(0.001, (self.finished or time.time()) - self.started)
        return self.done / (1024 ** 2) / elapsed

    @property
    def eta_s(self) -> float:
        speed = self.speed_mbps
        if speed <= 0 or self.total <= 0:
            return 0.0
        return max(0.0, (self.total - self.done) / (1024 ** 2) / speed)

    def cancel(self) -> None:
        self._cancel.set()


class DownloadManager:
    def __init__(self, log: LogBus | None = None) -> None:
        self.log = log or LogBus()
        self._threads: list[threading.Thread] = []
        self._range_slots = threading.BoundedSemaphore(MAX_ACTIVE_RANGES)

    def start(
        self,
        repo_id: str,
        filename: str,
        url: str,
        dest_dir: Path,
        headers: dict[str, str] | None = None,
        on_update: Callable[[Download], None] | None = None,
        on_finish: Callable[[Download], None] | None = None,
        verify_gguf: bool = True,
    ) -> Download:
        basename = filename.rsplit("/", 1)[-1]
        dest_dir.mkdir(parents=True, exist_ok=True)
        task = Download(repo_id=repo_id, filename=filename, url=url,
                        dest=dest_dir / basename)

        def worker() -> None:
            task.status = "running"
            part = task.dest.with_suffix(task.dest.suffix + ".part")
            try:
                task.started = time.time()
                complete = self._download_file(task, part, headers, on_update)
                if not complete:
                    return
                self._verify(task, part, verify_gguf)
                part.replace(task.dest)
                task.status = "done"
                task.finished = time.time()
                detail = " (verified)" if task.verified else ""
                if task.fallback:
                    detail += " (direct fallback)"
                self.log.info(
                    "download",
                    f"completed {basename} ({task.done / 1024**3:.2f} GB){detail}",
                )
            except Exception as exc:
                task.status = "error"
                task.error = str(exc)
                task.finished = time.time()
                self.log.error("download", f"{basename}: {exc}")
            finally:
                if on_finish:
                    on_finish(task)

        t = threading.Thread(target=worker, name=f"dl-{basename}", daemon=True)
        self._threads.append(t)
        t.start()
        return task

    def _download_file(
        self,
        task: Download,
        part: Path,
        headers: dict[str, str] | None,
        on_update: Callable[[Download], None] | None,
    ) -> bool:
        existing = part.stat().st_size if part.exists() else 0
        try:
            if existing:
                return self._resume_download(task, part, headers, on_update, existing)
            return self._start_download(task, part, headers, on_update)
        except Exception as exc:
            if task._cancel.is_set():
                raise
            # Some mirrors and proxies reject exponential ranged requests even
            # though they serve a plain GET.  Retry the whole file once through
            # a single streaming connection instead of failing the install.
            self.log.warn(
                "download",
                f"{task.filename}: {exc} - retrying as a direct download",
            )
            task.fallback = True
            return self._direct_download(task, part, headers, on_update)

    def _resume_download(
        self,
        task: Download,
        part: Path,
        headers: dict[str, str] | None,
        on_update: Callable[[Download], None] | None,
        existing: int,
    ) -> bool:
        req_headers = dict(headers or {})
        req_headers["Range"] = f"bytes={existing}-"
        restart = False
        complete = False
        with requests.get(
            task.url, stream=True, headers=req_headers, timeout=(15, 120),
            allow_redirects=True,
        ) as resp:
            if resp.status_code == 416:
                match = UNSATISFIED_RANGE_RE.fullmatch(
                    resp.headers.get("Content-Range", "")
                )
                if not match:
                    raise RuntimeError("server returned an invalid Content-Range for HTTP 416")
                total = int(match.group(1))
                if existing == total:
                    task.total = total
                    task.done = existing
                    return True
                if part.exists():
                    part.unlink()
                restart = True
            else:
                if resp.status_code not in (200, 206):
                    raise RuntimeError(f"HTTP {resp.status_code}")
                append = resp.status_code == 206
                total: int | None = None
                if append:
                    match = CONTENT_RANGE_RE.fullmatch(
                        resp.headers.get("Content-Range", "")
                    )
                    if not match:
                        raise RuntimeError("server returned an invalid Content-Range")
                    start, end, total = map(int, match.groups())
                    if start != existing or end != total - 1 or total <= existing:
                        raise RuntimeError("server returned a mismatched Content-Range")
                if not append:
                    existing = 0
                complete = self._stream_response(
                    task, part, resp, existing, append, on_update, total
                )
                if complete and total is not None and task.done != total:
                    raise RuntimeError(
                        f"incomplete resumed download ({task.done} of {total} bytes)"
                    )
        if restart:
            return self._start_download(task, part, headers, on_update)
        return complete

    def _start_download(
        self,
        task: Download,
        part: Path,
        headers: dict[str, str] | None,
        on_update: Callable[[Download], None] | None,
    ) -> bool:
        req_headers = dict(headers or {})
        req_headers["Range"] = "bytes=0-0"
        with requests.get(
            task.url, stream=True, headers=req_headers, timeout=(15, 120),
            allow_redirects=True,
        ) as resp:
            if resp.status_code == 200:
                return self._stream_response(task, part, resp, 0, False, on_update)
            if resp.status_code != 206:
                raise RuntimeError(f"HTTP {resp.status_code}")
            match = CONTENT_RANGE_RE.fullmatch(resp.headers.get("Content-Range", ""))
            if not match or match.group(1) != "0" or match.group(2) != "0":
                raise RuntimeError("server returned an invalid Content-Range")
            total = int(match.group(3))
        if total <= 0:
            raise RuntimeError("server returned an invalid file size")
        return self._download_ranges(task, part, headers, total, on_update)

    def _direct_download(
        self,
        task: Download,
        part: Path,
        headers: dict[str, str] | None,
        on_update: Callable[[Download], None] | None,
    ) -> bool:
        """One plain GET, no ranges - the last-resort path for fussy servers."""
        req_headers = dict(headers or {})
        req_headers.pop("Range", None)
        with requests.get(
            task.url, stream=True, headers=req_headers, timeout=(15, 120),
            allow_redirects=True,
        ) as resp:
            if resp.status_code != 200:
                raise RuntimeError(f"direct download returned HTTP {resp.status_code}")
            return self._stream_response(task, part, resp, 0, False, on_update)

    @staticmethod
    def _verify(task: Download, part: Path, verify_gguf: bool) -> None:
        """Reject truncated files and anything that is not a real GGUF."""
        size = part.stat().st_size if part.exists() else 0
        if task.total > 0 and size != task.total:
            raise RuntimeError(
                f"size check failed: got {size} bytes, expected {task.total}"
            )
        if not verify_gguf or not task.filename.lower().endswith(".gguf"):
            return
        with open(part, "rb") as fh:
            magic = fh.read(4)
        if magic != b"GGUF":
            raise RuntimeError(
                "GGUF check failed: missing GGUF header (wrong file or corrupt download)"
            )
        task.verified = True

    def _download_ranges(
        self,
        task: Download,
        part: Path,
        headers: dict[str, str] | None,
        total: int,
        on_update: Callable[[Download], None] | None,
    ) -> bool:
        with open(part, "wb") as fh:
            fh.truncate(total)
        task.total = total
        task.done = 0
        last_update = [0.0]
        abort = threading.Event()
        completed_ranges: set[int] = set()
        ranges = [
            (start, min(start + RANGE_SIZE - 1, total - 1))
            for start in range(0, total, RANGE_SIZE)
        ]

        def report_progress(count: int) -> None:
            with task._progress_lock:
                task.done += count
                now = time.time()
                update = bool(
                    on_update
                    and (
                        now - last_update[0] >= 0.1
                        or (task.total and task.done >= task.total)
                    )
                )
                if update:
                    last_update[0] = now
            if update and on_update:
                on_update(task)

        def fetch_range(range_index: int, start: int, end: int) -> int | None:
            if task._cancel.is_set() or abort.is_set():
                return None
            req_headers = dict(headers or {})
            req_headers["Range"] = f"bytes={start}-{end}"
            expected = end - start + 1
            received = 0
            with self._range_slots:
                with requests.get(
                    task.url, stream=True, headers=req_headers, timeout=(15, 120),
                    allow_redirects=True,
                ) as resp:
                    if resp.status_code != 206:
                        raise RuntimeError(f"range request returned HTTP {resp.status_code}")
                    match = CONTENT_RANGE_RE.fullmatch(
                        resp.headers.get("Content-Range", "")
                    )
                    if (
                        not match
                        or int(match.group(1)) != start
                        or int(match.group(2)) != end
                        or int(match.group(3)) != total
                    ):
                        raise RuntimeError("server returned a mismatched Content-Range")
                    with open(part, "r+b") as fh:
                        fh.seek(start)
                        for chunk in resp.iter_content(CHUNK):
                            if task._cancel.is_set() or abort.is_set():
                                return None
                            if not chunk:
                                continue
                            if received + len(chunk) > expected:
                                raise RuntimeError("range response exceeded its requested size")
                            fh.write(chunk)
                            received += len(chunk)
                            report_progress(len(chunk))
            if received != expected:
                raise RuntimeError(
                    f"incomplete range response ({received} of {expected} bytes)"
                )
            return range_index

        executor = ThreadPoolExecutor(max_workers=min(RANGE_WORKERS, len(ranges)))
        futures = []
        range_error: Exception | None = None
        try:
            futures = [
                executor.submit(fetch_range, index, start, end)
                for index, (start, end) in enumerate(ranges)
            ]
            for future in as_completed(futures):
                completed = future.result()
                if completed is not None:
                    completed_ranges.add(completed)
        except Exception as exc:
            abort.set()
            for future in futures:
                future.cancel()
            range_error = exc
        finally:
            executor.shutdown(wait=True)

        if task._cancel.is_set() or range_error is not None:
            self._retain_completed_prefix(part, ranges, completed_ranges, task)
        if task._cancel.is_set():
            task.status = "cancelled"
            task.finished = time.time()
            self.log.warn("download", f"cancelled {task.filename}")
            return False
        if range_error is not None:
            raise range_error
        if task.done != total:
            self._retain_completed_prefix(part, ranges, completed_ranges, task)
            raise RuntimeError(f"incomplete download ({task.done} of {total} bytes)")
        return True

    @staticmethod
    def _retain_completed_prefix(
        part: Path,
        ranges: list[tuple[int, int]],
        completed_ranges: set[int],
        task: Download,
    ) -> None:
        prefix = 0
        for index, (_, end) in enumerate(ranges):
            if index not in completed_ranges:
                break
            prefix = end + 1
        if prefix:
            with open(part, "r+b") as fh:
                fh.truncate(prefix)
        elif part.exists():
            part.unlink()
        task.done = prefix

    def _stream_response(
        self,
        task: Download,
        part: Path,
        response: requests.Response,
        existing: int,
        append: bool,
        on_update: Callable[[Download], None] | None,
        expected_total: int | None = None,
    ) -> bool:
        task.total = (
            expected_total
            if expected_total is not None
            else int(response.headers.get("Content-Length") or 0) + existing
        )
        task.done = existing
        last_update = 0.0
        mode = "ab" if append else "wb"
        with open(part, mode) as fh:
            for chunk in response.iter_content(CHUNK):
                if task._cancel.is_set():
                    task.status = "cancelled"
                    task.finished = time.time()
                    self.log.warn("download", f"cancelled {task.filename}")
                    return False
                if not chunk:
                    continue
                fh.write(chunk)
                task.done += len(chunk)
                now = time.time()
                if on_update and (
                    now - last_update >= 0.1
                    or (task.total and task.done >= task.total)
                ):
                    last_update = now
                    on_update(task)
        return True
