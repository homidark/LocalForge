"""llama.cpp server lifecycle + OpenAI-compatible streaming client."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

import requests

from .. import config as app_config
from ..config import RUNTIME_DIR
from ..logbus import LogBus
from .engine_types import ModelEntry, ServerState

GITHUB_REPO = "ggml-org/llama.cpp"

BACKEND_ASSET = {
    "cpu": r"^llama-b\d+-bin-win-cpu-x64\.zip$",
    "vulkan": r"^llama-b\d+-bin-win-vulkan-x64\.zip$",
    "openvino": r"^llama-b\d+-bin-win-openvino-[\d.]+-x64\.zip$",
    "cuda": r"^llama-b\d+-bin-win-cuda-[\d.]+-x64\.zip$",
    "rocm": r"^llama-b\d+-bin-win-rocm-[\d.]+-x64\.zip$",
    "sycl": r"^llama-b\d+-bin-win-sycl-x64\.zip$",
}

SUPPORTED_BACKENDS = ["cpu", "cuda", "vulkan", "rocm", "sycl", "openvino"]

BACKEND_LABELS = {
    "cpu": "CPU",
    "cuda": "NVIDIA CUDA",
    "vulkan": "Vulkan · NVIDIA / AMD / Intel / OEM",
    "rocm": "AMD ROCm",
    "sycl": "Intel SYCL",
    "openvino": "Intel OpenVINO",
}

SPLIT_GGUF_RE = re.compile(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)

# Folders that never hold weights but can be huge; pruning them keeps a scan
# of the whole LocalForge home fast.
_SCAN_PRUNE = {"runtime", "cache", "logs", "brands", "__pycache__", ".git", "node_modules"}


def _walk_gguf(root: Path) -> list[Path]:
    """Every complete ``*.gguf`` file under ``root`` (``.part`` ignored)."""
    found: list[Path] = []
    try:
        if not root or not root.is_dir():
            return found
    except OSError:
        return found
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in _SCAN_PRUNE]
        for name in files:
            if name.lower().endswith(".gguf"):
                found.append(Path(base) / name)
    return found

# Windows job objects that own the llama-server children.  When LocalForge is
# force-terminated (Task Manager, installer upgrade, crash) Windows closes the
# job handle and takes the server down with it.  Otherwise an orphaned
# llama-server keeps _internal\VCRUNTIME140.dll locked and blocks upgrades.
_KILL_JOBS: dict[int, int] = {}


def _adopt_child(proc: subprocess.Popen) -> None:
    """Bind a child process to this process's lifetime (Windows only)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimits),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(info), ctypes.sizeof(info)
        )
        # PROCESS_TERMINATE | PROCESS_SET_QUOTA | PROCESS_QUERY_INFORMATION
        handle = kernel32.OpenProcess(0x0001 | 0x0100 | 0x0400, False, proc.pid)
        if not ok or not handle or not kernel32.AssignProcessToJobObject(job, handle):
            if handle:
                kernel32.CloseHandle(handle)
            kernel32.CloseHandle(job)
            return
        kernel32.CloseHandle(handle)
        _KILL_JOBS[proc.pid] = job
    except Exception:
        # Job objects are best-effort; normal stop() still terminates the child.
        pass


def _release_child(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    job = _KILL_JOBS.pop(proc.pid, None)
    if job and os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(job)
        except Exception:
            pass


def split_primary(path: Path) -> Path:
    """Return the 00001 shard for a split GGUF model."""
    match = SPLIT_GGUF_RE.match(path.name)
    if not match:
        return path
    primary = path.with_name(f"{match.group(1)}-00001-of-{match.group(3)}.gguf")
    return primary if primary.exists() else path


def validate_split_group(path: Path) -> tuple[Path, list[Path]]:
    """Validate that every shard of a split GGUF set is present."""
    path = Path(path)
    if not path.is_file():
        raise RuntimeError(f"model file is missing: {path}")
    match = SPLIT_GGUF_RE.match(path.name)
    if not match:
        return path, [path]
    primary = path.with_name(f"{match.group(1)}-00001-of-{match.group(3)}.gguf")
    total = int(match.group(3))
    shards = [
        path.with_name(f"{match.group(1)}-{index:05d}-of-{total:05d}.gguf")
        for index in range(1, total + 1)
    ]
    missing = [shard for shard in shards if not shard.is_file()]
    if missing:
        names = ", ".join(shard.name for shard in missing)
        raise RuntimeError(
            f"incomplete split GGUF model - missing shard(s): {names}. "
            "Redownload the model or download every split part."
        )
    return primary, shards


def physical_cores() -> int:
    """Physical CPU cores - the sweet spot for llama.cpp thread counts."""
    try:
        import psutil

        return max(1, psutil.cpu_count(logical=False) or os.cpu_count() or 4)
    except Exception:
        return max(1, os.cpu_count() or 4)


def port_is_free(port: int) -> bool:
    """True when nothing is listening on the port.

    Windows lets two processes bind the same port, so the probe uses
    SO_EXCLUSIVEADDRUSE - otherwise we would happily "start" a second server
    on a port that is already owned by another one.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def free_port(start: int = 8731) -> int:
    for port in range(start, start + 40):
        if port_is_free(port):
            return port
    return start


class LlamaRuntime:
    def __init__(self, log: LogBus | None = None, model_dir: Path | None = None,
                 config=None) -> None:
        self.log = log or LogBus()
        self.state = ServerState()
        raw_dir = str(model_dir) if model_dir else ""
        # "." is what Path("") becomes; treat it as "no folder configured" so
        # the default library is used instead of whatever the CWD happens to be.
        self._model_dir = "" if raw_dir.strip() in ("", ".") else raw_dir
        self.config = config
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._session = requests.Session()
        self._lock = threading.Lock()
        self._attached = False
        self._alive_checked = 0.0
        self._alive_result = True

    # ------------------------------------------------------------ binaries
    def backend_dir(self, backend: str) -> Path:
        return RUNTIME_DIR / f"llama-{backend}"

    def find_server(self, backend: str | None = None) -> Path | None:
        candidates: list[Path] = []
        if backend:
            candidates.append(self.backend_dir(backend) / "llama-server.exe")
        for p in RUNTIME_DIR.rglob("llama-server.exe"):
            if p not in candidates:
                candidates.append(p)
        for c in candidates:
            if c.exists():
                return c
        return None

    def list_backends(self) -> list[str]:
        out = []
        for p in RUNTIME_DIR.glob("llama-*"):
            if (p / "llama-server.exe").exists():
                out.append(p.name.replace("llama-", ""))
        return sorted(out)

    # ------------------------------------------------------------- install
    def install_backend(
        self,
        backend: str = "cpu",
        on_progress: Callable[[str, float], None] | None = None,
    ) -> Path:
        pattern = BACKEND_ASSET.get(backend)
        if not pattern:
            raise RuntimeError(f"unknown backend '{backend}'")
        rx = re.compile(pattern)

        if on_progress:
            on_progress("querying llama.cpp releases", 0.0)
        rel = self._github_json(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=15"
        )
        asset_url = ""
        asset_name = ""
        tag = ""
        cudart_url = ""
        cudart_name = ""
        for release in rel:
            for asset in release.get("assets", []):
                name = asset.get("name", "")
                if rx.match(name):
                    asset_url = asset.get("browser_download_url", "")
                    asset_name = name
                    tag = release.get("tag_name", "")
                    break
            if asset_url:
                # CUDA builds need the matching cudart runtime DLLs, which
                # llama.cpp publishes as a separate asset in the same release.
                if backend == "cuda":
                    match = re.search(r"cuda-([\d.]+)-x64", asset_name)
                    if match:
                        wanted = (
                            f"cudart-llama-bin-win-cuda-{match.group(1)}-x64.zip"
                        )
                        for asset in release.get("assets", []):
                            if asset.get("name") == wanted:
                                cudart_url = asset.get(
                                    "browser_download_url", ""
                                )
                                cudart_name = wanted
                                break
                break
        if not asset_url:
            raise RuntimeError(f"no prebuilt Windows asset for backend '{backend}'")

        target = self.backend_dir(backend)
        target.mkdir(parents=True, exist_ok=True)

        def fetch(url: str, name: str) -> Path:
            zip_path = target / name
            self.log.info("runtime", f"downloading {name}")
            with requests.get(url, stream=True, timeout=(15, 300)) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                last = 0.0
                with open(zip_path, "wb") as fh:
                    for chunk in resp.iter_content(1024 * 1024):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        done += len(chunk)
                        if on_progress and (time.time() - last > 0.2 or done == total):
                            last = time.time()
                            pct = (done / total * 100.0) if total else 0.0
                            on_progress(f"downloading {name}", pct)
            return zip_path

        zip_path = fetch(asset_url, asset_name)
        if cudart_url and backend == "cuda":
            try:
                cudart_zip = fetch(cudart_url, cudart_name)
                with zipfile.ZipFile(cudart_zip) as zf:
                    zf.extractall(target)
                cudart_zip.unlink(missing_ok=True)
            except Exception as exc:
                self.log.warn("runtime", f"cudart download skipped: {exc}")

        if on_progress:
            on_progress("extracting", 100.0)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(target)
        try:
            zip_path.unlink()
        except OSError:
            pass

        server = self.find_server(backend)
        if not server:
            raise RuntimeError("llama-server.exe not found after extraction")
        (target / "installed.txt").write_text(
            f"tag={tag}\nasset={asset_name}\n", encoding="utf-8"
        )
        self.log.info("runtime", f"backend '{backend}' ready at {server.parent}")
        return server

    def _github_json(self, url: str):
        headers = {"User-Agent": "LocalForge/1.0", "Accept": "application/vnd.github+json"}
        for attempt in range(3):
            try:
                resp = requests.get(url, headers=headers, timeout=25)
                if resp.status_code == 403:
                    raise RuntimeError("GitHub API rate limit - try again later")
                resp.raise_for_status()
                return resp.json()
            except requests.RequestException as exc:
                if attempt == 2:
                    raise RuntimeError(f"GitHub unreachable: {exc}") from exc
                time.sleep(1.5)
        return []

    # --------------------------------------------------------------- server
    @property
    def running(self) -> bool:
        if self._attached:
            return self._attached_alive()
        return self._proc is not None and self._proc.poll() is None

    def _attached_alive(self) -> bool:
        """Cheap liveness probe for a server we did not start ourselves."""
        now = time.time()
        if now - self._alive_checked < 2.0:
            return self._alive_result
        self._alive_checked = now
        try:
            resp = requests.get(
                f"http://127.0.0.1:{self.state.port}/health", timeout=0.4
            )
            self._alive_result = resp.status_code == 200
        except requests.RequestException:
            self._alive_result = False
        return self._alive_result

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.state.port or 8731}"

    def start(
        self,
        model_path: Path,
        *,
        backend: str = "cpu",
        ctx: int = 4096,
        threads: int = 8,
        ngl: int = 0,
        port: int | None = None,
    ) -> None:
        model_path = Path(model_path)
        model_path, _shards = validate_split_group(model_path)
        desired_port = port or free_port()
        stem = Path(model_path).stem

        # ---------------------------------------------------------------
        # Instant path: a server for this exact model is already running on
        # the configured port (e.g. a previous instance of the app). Reuse it
        # instead of paying the model-load cost again.
        # ---------------------------------------------------------------
        if port:
            existing = self._probe_server(port)
            if existing:
                ids = [m.get("id", "") for m in (existing.get("data") or [])]
                if any(self._same_model(i, model_path) for i in ids):
                    self._attach(port, model_path, backend, stem)
                    return
                self.log.warn(
                    "runtime",
                    f"port {port} serves another model; starting on a free port",
                )
                desired_port = free_port()
            elif not port_is_free(desired_port):
                desired_port = free_port()

        last_error = ""
        for attempt in range(2):
            with self._lock:
                self.stop()
                self._attached = False
                server = self._resolve_server(backend)
                port = desired_port if attempt == 0 else free_port()
                if not port_is_free(port):
                    port = free_port()
                cmd = self._build_command(
                    server, model_path, backend=backend, ctx=ctx, threads=threads,
                    ngl=ngl, port=port,
                )

                self.log.info("runtime", " ".join(cmd))
                flags = 0
                if os.name == "nt":
                    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                self._proc = subprocess.Popen(
                    cmd,
                    cwd=str(server.parent),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=flags,
                    bufsize=1,
                )
                _adopt_child(self._proc)
                self.state = ServerState(
                    running=True,
                    loading=True,
                    model_path=str(model_path),
                    backend=backend,
                    port=port,
                    started_at=time.time(),
                )
                self._reader = threading.Thread(
                    target=self._pump_output, args=(self._proc,), daemon=True
                )
                self._reader.start()

            try:
                self._wait_ready(timeout=180)
                return
            except RuntimeError as exc:
                last_error = str(exc)
                if "exited during startup" in last_error and attempt == 0:
                    # Most likely the configured port was taken; try another.
                    self.log.warn(
                        "runtime",
                        f"startup failed on port {port}, retrying on a free port",
                    )
                    continue
                raise

        raise RuntimeError(last_error or "could not start llama-server")

    @staticmethod
    def _same_model(model_id: str, model_path: Path) -> bool:
        """Match a server's model id against the file we asked for.

        llama-server reports the id as the path passed to -m, but different
        builds report the bare file stem, so accept either.
        """
        model_id = (model_id or "").strip()
        if not model_id:
            return False
        path = str(model_path)
        stem = Path(model_path).stem
        return model_id in (path, stem, str(Path(path).name)) or Path(model_id).stem == stem

    def _probe_server(self, port: int) -> dict | None:
        """Return the /v1/models payload when a live llama-server answers."""
        try:
            resp = requests.get(
                f"http://127.0.0.1:{port}/v1/models", timeout=1.5
            )
            if resp.ok:
                return resp.json()
        except requests.RequestException:
            pass
        return None

    def _attach(self, port: int, model_path: Path, backend: str, stem: str) -> None:
        """Reuse a server that is already serving the requested model."""
        with self._lock:
            self._attached = True
            self.state = ServerState(
                running=True,
                loading=False,
                model_path=str(model_path),
                backend=backend,
                port=port,
                started_at=time.time(),
                warm=True,
                load_s=0.0,
                attached=True,
            )
        self.log.info(
            "runtime",
            f"attached to the running server for '{stem}' on port {port} "
            f"(instant - no model load)",
        )

    def _build_command(
        self,
        server: Path,
        model_path: Path,
        *,
        backend: str,
        ctx: int,
        threads: int,
        ngl: int,
        port: int,
    ) -> list[str]:
        """Assemble the llama-server command line.

        Every flag here exists to make the model *available sooner*:
          --no-webui        skip loading the built-in chat UI assets
          --no-warmup       we run our own warm-up turn right after startup
          --cache-reuse N   reuse the KV cache of a matching prefix
          -ngl 999          offload every layer on GPU backends
        """
        threads = int(threads) if threads and int(threads) > 0 else physical_cores()
        cmd = [
            str(server),
            "-m", str(model_path),
            "-c", str(ctx),
            "-t", str(threads),
            "--threads-batch", str(threads),
            "--host", "127.0.0.1",
            "--port", str(port),
            "-np", "1",
            "--jinja",
            "--no-webui",
            "--no-warmup",
            "--cache-reuse", "256",
        ]
        if backend in ("vulkan", "openvino", "cuda", "rocm", "sycl", "metal"):
            # Offload the whole model: anything left on the CPU is slow.
            cmd += ["-ngl", str(ngl or 999)]
        elif ngl:
            cmd += ["-ngl", str(ngl)]
        if backend == "openvino":
            cmd += ["--device", "GPU"]
        # Reasoning is controlled per request (chat_template_kwargs plus
        # reasoning_budget_tokens), never with a server-wide budget: FAST sends
        # 0 so models cannot think at all, THINK sends the configured cap.
        return cmd

    def _resolve_server(self, backend: str) -> Path:
        server = self.find_server(backend)
        if server:
            return server
        available = self.list_backends()
        if available:
            # Fall back to the best installed GPU path, never alphabetically to
            # CPU when a GPU runtime is present.
            order = ["cuda", "vulkan", "rocm", "sycl", "openvino", "metal", "cpu"]
            preferred = next(
                (name for name in order if name in available), available[0]
            )
            self.log.warn(
                "runtime",
                f"backend '{backend}' not installed; falling back to '{preferred}'",
            )
            return self.find_server(preferred)  # type: ignore[return-value]
        raise RuntimeError(
            "no llama.cpp server installed - open Runtime > Install backend"
        )

    def _pump_output(self, proc: subprocess.Popen) -> None:
        if not proc.stdout:
            return
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            level = "DEBUG"
            low = line.lower()
            if "error" in low or "failed" in low:
                level = "ERROR"
            elif "warn" in low:
                level = "WARN"
            elif "listening" in low or "loaded" in low:
                level = "INFO"
            self.log.emit(level, "llama", line)
        if proc.poll() is not None and self.state.running:
            self.state.running = False
            self.state.error = f"server exited with code {proc.returncode}"
            self.log.error("runtime", self.state.error)

    def _wait_ready(self, timeout: float = 180.0) -> None:
        deadline = time.time() + timeout
        url = f"{self.base_url()}/health"
        while time.time() < deadline:
            if self._proc is None or self._proc.poll() is not None:
                self.state.running = False
                self.state.loading = False
                raise RuntimeError("llama-server exited during startup (see console)")
            try:
                resp = self._session.get(url, timeout=2)
                if resp.status_code == 200:
                    self.state.loading = False
                    self.state.load_s = time.time() - self.state.started_at
                    self.log.info(
                        "runtime",
                        f"model ready on {self.base_url()} "
                        f"({self.state.load_s:.1f}s)",
                    )
                    return
            except requests.RequestException:
                pass
            time.sleep(0.03)
        self.stop()
        raise RuntimeError("timed out waiting for llama-server to load the model")

    def warmup(
        self,
        *,
        tools: list[dict] | None = None,
        system_prompt: str = "",
        timeout: float = 180.0,
        template_kwargs: dict | None = None,
    ) -> float:
        """Run one throwaway turn so the first real message is instant.

        This pays for the three things that would otherwise land on the user's
        first question: Jinja chat-template compilation, the tool-call grammar
        build, and prompt-eval of the (large) system prompt + tool schema. The
        slot keeps its KV cache afterwards, so later turns reuse that prefix.

        ``template_kwargs`` selects the template branch to pre-compile - the
        app warms both the "thinking off" and the "thinking on" branch so the
        first short *and* the first long question are both instant.
        """
        if not self.running:
            return 0.0
        messages: list[dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": "ping"})
        payload: dict = {
            "model": Path(self.state.model_path).stem,
            "messages": messages,
            "stream": False,
            "max_tokens": 1,
            "temperature": 0.0,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "none"
        if template_kwargs:
            payload["chat_template_kwargs"] = template_kwargs
        started = time.time()
        try:
            self._session.post(
                f"{self.base_url()}/v1/chat/completions", json=payload, timeout=timeout
            )
            elapsed = time.time() - started
            self.state.warm = True
            self.log.info("runtime", f"warmup complete in {elapsed:.2f}s")
            return elapsed
        except requests.RequestException as exc:
            self.log.warn("runtime", f"warmup skipped: {exc}")
            return 0.0

    def stop(self) -> None:
        if self._attached:
            # We did not start this server - leave it alone.
            self._attached = False
            self.state = ServerState()
            self.log.info("runtime", "detached from the running server")
            return
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            self.log.info("runtime", "stopping llama-server")
            try:
                proc.terminate()
                proc.wait(timeout=6)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        _release_child(proc)
        self.state.running = False
        self.state.loading = False

    # ----------------------------------------------------------------- chat
    def stream_chat(
        self,
        messages: list[dict],
        *,
        sampling: dict,
        tools: list[dict] | None = None,
        extra: dict | None = None,
        timeout: float = 300.0,
    ) -> Iterator[dict]:
        if not self.running:
            raise RuntimeError("no model is loaded")

        payload: dict = {
            "model": Path(self.state.model_path).stem,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            **sampling,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if extra:
            payload.update({
                k: v for k, v in extra.items()
                if not str(k).startswith("_")
            })

        tool_calls: dict[int, dict] = {}
        usage: dict = {}
        finish = ""

        with self._session.post(
            f"{self.base_url()}/v1/chat/completions",
            json=payload,
            stream=True,
            timeout=(10, timeout),
        ) as resp:
            if resp.status_code != 200:
                raise RuntimeError(f"server returned {resp.status_code}: {resp.text[:300]}")
            for raw in resp.iter_lines(decode_unicode=True):
                if not raw:
                    continue
                if not raw.startswith("data:"):
                    continue
                data = raw[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                if obj.get("usage"):
                    usage = obj["usage"]
                for choice in obj.get("choices", []):
                    delta = choice.get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if reasoning:
                        yield {"type": "thinking", "text": reasoning}
                    text = delta.get("content")
                    if text:
                        yield {"type": "delta", "text": text}
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index", 0))
                        slot = tool_calls.setdefault(
                            idx, {"id": "", "name": "", "arguments": ""}
                        )
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]

        calls = [tool_calls[k] for k in sorted(tool_calls) if tool_calls[k]["name"]]
        for i, call in enumerate(calls):
            if not call["id"]:
                call["id"] = f"call_{int(time.time())}_{i}"
        yield {"type": "end", "finish_reason": finish or "stop",
               "tool_calls": calls, "usage": usage}

    def models(self) -> list[str]:
        try:
            resp = self._session.get(f"{self.base_url()}/v1/models", timeout=3)
            if resp.ok:
                return [m.get("id", "") for m in resp.json().get("data", [])]
        except requests.RequestException:
            pass
        return []

    def list_models(self) -> list[ModelEntry]:
        """Every GGUF file on disk, biggest first.

        The configured folder is only one of the places weights can live: an
        update can leave a stale ``model_dir``, a portable copy can keep its
        models next to the exe, and older downloads can sit under the default
        library. Every plausible folder is scanned and duplicates are merged,
        so an installed GGUF never falls out of the list.
        """
        entries: list[ModelEntry] = []
        for path in scan_models(None, extra_roots=self._scan_roots()):
            try:
                size = path.stat().st_size
            except OSError:
                continue
            entries.append(ModelEntry(
                id=str(path),
                name=path.name,
                size_gb=size / (1024 ** 3),
                path=str(path),
                source="localforge",
            ))
        return entries

    def _scan_roots(self) -> list[Path]:
        """Places to look for GGUFs, most specific first, without duplicates."""
        roots: list[Path] = []
        seen: set[str] = set()

        def add(value) -> None:
            text = str(value or "").strip()
            if not text or text == ".":
                return
            try:
                path = Path(text).expanduser()
                key = os.path.normcase(os.path.abspath(str(path)))
            except (OSError, ValueError):
                return
            if key not in seen:
                seen.add(key)
                roots.append(path)

        add(self._model_dir)
        config = getattr(self, "config", None)
        if config is not None:
            try:
                add(config.get("model_dir"))
            except Exception:
                pass
            try:
                last = str(config.get("last_model") or "")
                if last and Path(last).is_file():
                    add(Path(last).parent)
            except Exception:
                pass
        add(app_config.MODELS_DIR)
        if getattr(sys, "frozen", False):
            add(Path(sys.executable).parent / "models")
        add(app_config.ROOT)
        for extra in app_config.known_model_roots():
            add(extra)
        return roots

    def set_model_dir(self, model_dir) -> None:
        """Point the runtime at a new folder without rebuilding the engine."""
        text = str(model_dir or "").strip()
        self._model_dir = "" if text in ("", ".") else text

    def delete_model(self, model_id: str) -> bool:
        """Delete a local GGUF file (stopping the server first if loaded)."""
        target = Path(model_id)
        if self.running and self.state.model_path:
            try:
                if Path(self.state.model_path).resolve() == target.resolve():
                    self.stop()
            except OSError:
                if str(self.state.model_path) == str(target):
                    self.stop()
        if not target.exists():
            return False
        target.unlink()
        part = target.with_suffix(target.suffix + ".part")
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
        # Clean up an empty repo folder if nothing remains inside a scan root.
        try:
            roots = self._scan_roots() or [app_config.MODELS_DIR]
            parent = target.parent
            for root in roots:
                try:
                    if parent.resolve() == root.resolve():
                        break
                except OSError:
                    continue
            else:
                if not any(parent.iterdir()):
                    parent.rmdir()
        except OSError:
            pass
        self.log.info("runtime", f"deleted model {target.name}")
        return True


def scan_models(model_dir: Path | None, extra_roots=None) -> list[Path]:
    """GGUF primaries under every root, deepest shards collapsed to one file."""
    roots: list[Path] = []
    if model_dir is not None:
        text = str(model_dir).strip()
        if text and text != ".":
            roots.append(Path(text))
    for extra in extra_roots or ():
        try:
            path = Path(extra)
        except (TypeError, ValueError):
            continue
        if str(path).strip() not in ("", "."):
            roots.append(path)

    found: dict[str, Path] = {}
    for root in roots:
        for path in _walk_gguf(root):
            try:
                primary = split_primary(path)
                found[str(primary.resolve())] = primary
            except OSError:
                continue
    return sorted(found.values(), key=lambda p: p.stat().st_size, reverse=True)
