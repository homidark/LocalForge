"""Ollama engine: drive models through the local Ollama service (HTTP).

LocalForge can talk to Ollama instead of a llama.cpp ``llama-server``.  The
Ollama service owns the model files and the HTTP API, so this engine is thin:
it makes sure the service is up, makes sure the requested model is pulled,
and speaks the ``/api/chat`` NDJSON protocol.

Differences from the llama.cpp runtime that the chat panel has to know about:

* Ollama has **no** OpenAI-style tool calling.  ``tools`` are ignored; the
  answer is still produced and returned normally.
* Ollama keeps the model loaded between turns, so "stopping" only detaches -
  the service (and therefore the loaded model) is left alone.
* The context size is a per-request option (``num_ctx``), not a server flag.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Iterator

import requests

from ..logbus import LogBus
from .engine_types import ModelEntry, ServerState

OLLAMA_HOST = "http://127.0.0.1:11434"
OLLAMA_PORT = 11434

# how long we wait for a freshly spawned "ollama serve" to answer
SERVE_WAIT_S = 20.0


def _default_binary() -> Path:
    """Where the Windows installer drops ollama.exe."""
    return Path.home() / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe"


def ollama_models_dir() -> Path:
    """The folder Ollama keeps its manifests and blobs in."""
    override = os.environ.get("OLLAMA_MODELS")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".ollama" / "models"


class OllamaEngine:
    """Engine surface for the Ollama backend (name = ``"ollama"``)."""

    name = "ollama"

    def __init__(self, log: LogBus | None = None) -> None:
        self.log = log or LogBus()
        self._session = requests.Session()
        self._state = ServerState()
        self._proc: subprocess.Popen | None = None   # only set if WE started the service
        self._started_service = False
        self._ctx = 4096
        self._model = ""

    # ----------------------------------------------------------------- state
    @property
    def state(self) -> ServerState:
        return self._state

    @property
    def running(self) -> bool:
        """True when the Ollama service answers on /api/version."""
        try:
            resp = self._session.get(f"{OLLAMA_HOST}/api/version", timeout=1.0)
            return resp.ok
        except requests.RequestException:
            return False

    # -------------------------------------------------------------- install
    def is_installed(self) -> bool:
        """True when an ``ollama`` binary can be found on this machine."""
        if shutil.which("ollama"):
            return True
        try:
            return _default_binary().exists()
        except OSError:
            return False

    def _binary(self) -> str | None:
        found = shutil.which("ollama")
        if found:
            return found
        candidate = _default_binary()
        try:
            if candidate.exists():
                return str(candidate)
        except OSError:
            pass
        return None

    # --------------------------------------------------------------- models
    def list_models(self) -> list[ModelEntry]:
        """Models the service has installed.  Never raises.

        The HTTP API is authoritative, but it only answers while the Ollama
        service is running. Models still sit on disk when it is stopped, so a
        scan of the manifest folder fills the gap instead of showing an empty
        library.
        """
        out: list[ModelEntry] = []
        try:
            resp = self._session.get(f"{OLLAMA_HOST}/api/tags", timeout=3.0)
            if resp.ok:
                payload = resp.json()
                for item in payload.get("models") or []:
                    if not isinstance(item, dict):
                        continue
                    model_id = str(item.get("name") or item.get("model") or "").strip()
                    if not model_id:
                        continue
                    size = int(item.get("size") or 0)
                    out.append(
                        ModelEntry(
                            id=model_id,
                            name=model_id,
                            size_gb=round(size / 1_000_000_000, 3),
                            path="",
                            source="ollama",
                            quant="",
                            params_b=0.0,
                            meta={
                                "modified_at": item.get("modified_at", ""),
                                "digest": item.get("digest", ""),
                            },
                        )
                    )
        except (requests.RequestException, ValueError, TypeError, OSError):
            pass

        known = {entry.id for entry in out}
        for entry in self._models_from_disk():
            if entry.id not in known:
                out.append(entry)
                known.add(entry.id)
        out.sort(key=lambda entry: entry.size_gb, reverse=True)
        return out

    def _models_from_disk(self) -> list[ModelEntry]:
        """Inventory ``manifest`` files without contacting the service."""
        root = ollama_models_dir() / "manifests"
        try:
            if not root.is_dir():
                return []
            manifests = [p for p in root.rglob("*") if p.is_file()]
        except OSError:
            return []

        out: list[ModelEntry] = []
        for manifest in manifests:
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            size = 0
            for layer in data.get("layers") or ():
                if isinstance(layer, dict):
                    try:
                        size += int(layer.get("size") or 0)
                    except (TypeError, ValueError):
                        continue
            if size <= 0:
                continue
            try:
                parts = manifest.relative_to(root).parts
            except ValueError:
                continue
            # <registry>/<namespace>/<model>/<tag>
            if len(parts) < 3:
                continue
            tag = parts[-1]
            model = parts[-2]
            namespace = parts[-3] if len(parts) >= 4 else "library"
            model_id = f"{model}:{tag}" if namespace == "library" \
                else f"{namespace}/{model}:{tag}"
            out.append(
                ModelEntry(
                    id=model_id,
                    name=model_id,
                    size_gb=round(size / 1_000_000_000, 3),
                    path=str(manifest),
                    source="ollama",
                    meta={"offline": True, "manifest": str(manifest)},
                )
            )
        return out

    def delete_model(self, model_id: str) -> bool:
        """Delete a model from the local Ollama library."""
        try:
            resp = self._session.delete(
                f"{OLLAMA_HOST}/api/delete",
                json={"name": model_id},
                timeout=10.0,
            )
            if resp.ok:
                self.log.info("ollama", f"deleted model {model_id}")
                return True
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:160]}")
        except requests.RequestException as exc:
            raise RuntimeError(f"ollama delete failed: {exc}") from exc

    def install_model(
        self,
        model_id: str,
        on_progress: Callable[[str, float], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        """Pull ``model_id`` into the local Ollama store.

        ``on_progress(status_text, pct)`` is called with the raw status line
        from the server and a 0..100 percentage (0 when the server does not
        report byte counts).  ``cancel`` lets the caller stop a pull midway.
        """
        model_id = (model_id or "").strip()
        if not model_id:
            raise RuntimeError("no model name given")

        if on_progress:
            on_progress(f"pulling {model_id}", 0.0)

        payload = {"model": model_id, "stream": True}
        try:
            with self._session.post(
                f"{OLLAMA_HOST}/api/pull",
                json=payload,
                stream=True,
                timeout=(10.0, 3600.0),
            ) as resp:
                if resp.status_code != 200:
                    text = resp.text[:300]
                    raise RuntimeError(f"ollama pull failed ({resp.status_code}): {text}")

                for raw in resp.iter_lines(decode_unicode=True):
                    if cancel is not None and cancel.is_set():
                        self.log.warn("ollama", f"cancelled pulling '{model_id}'")
                        raise RuntimeError("ollama pull cancelled")
                    if not raw:
                        continue
                    try:
                        obj = json.loads(raw)
                    except ValueError:
                        continue
                    status = str(obj.get("status") or "").strip()
                    total = obj.get("total")
                    completed = obj.get("completed")
                    pct = 0.0
                    if isinstance(total, (int, float)) and isinstance(completed, (int, float)):
                        if total:
                            pct = max(0.0, min(100.0, float(completed) / float(total) * 100.0))
                    if on_progress:
                        on_progress(status or model_id, pct)
                    if obj.get("error"):
                        raise RuntimeError(f"ollama pull failed: {obj['error']}")
        except requests.RequestException as exc:
            raise RuntimeError(f"could not reach the Ollama service: {exc}") from exc

        self.log.info("ollama", f"model '{model_id}' is installed")
        if on_progress:
            on_progress(f"{model_id} ready", 100.0)

    # ---------------------------------------------------------------- start
    def start(self, model: str, *, ctx: int = 4096, **kwargs) -> None:
        """Make the Ollama service run and make sure ``model`` is available."""
        model = (model or "").strip()
        if not model:
            raise RuntimeError("no model given")

        self._ctx = int(ctx) if ctx else 4096

        self.ensure_service()

        model = self._resolve_model(model)

        if not self._has_model(model):
            self.log.info("ollama", f"model '{model}' not installed - pulling it")
            self.install_model(model)

        self._model = model
        self._state = ServerState(
            running=True,
            loading=False,
            model_path=model,
            backend="ollama",
            port=OLLAMA_PORT,
            started_at=time.time(),
            warm=True,
            load_s=0.0,
            attached=not self._started_service,
        )
        self.log.info("ollama", f"ready to chat with '{model}' on {OLLAMA_HOST}")

    def ensure_service(self) -> None:
        """Start the installed Ollama service when it is not already running."""
        if not self.running:
            self._start_service()

    def _install_ollama(self) -> bool:
        """Auto-install Ollama for both installer and portable distributions."""
        if os.name != "nt":
            return False
        setup = Path(os.environ.get("TEMP") or ".") / "OllamaSetup.exe"
        try:
            self.log.info("ollama", "downloading the Ollama installer")
            with self._session.get(
                "https://ollama.com/download/OllamaSetup.exe",
                stream=True,
                timeout=(15.0, 300.0),
            ) as resp:
                resp.raise_for_status()
                with setup.open("wb") as fh:
                    for chunk in resp.iter_content(1024 * 1024):
                        if chunk:
                            fh.write(chunk)
            self.log.info("ollama", "installing Ollama silently")
            proc = subprocess.run(
                [str(setup), "/VERYSILENT", "/NORESTART"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=300,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                setup.unlink(missing_ok=True)
            except OSError:
                pass
            if proc.returncode != 0:
                self.log.error("ollama", f"Ollama installer exited with {proc.returncode}")
                return False
            return self._binary() is not None
        except Exception as exc:
            self.log.error("ollama", f"automatic Ollama install failed: {exc}")
            try:
                setup.unlink(missing_ok=True)
            except OSError:
                pass
            return False

    def _start_service(self) -> None:
        """Spawn ``ollama serve`` and wait for it to answer."""
        binary = self._binary()
        if not binary:
            if not self._install_ollama():
                raise RuntimeError(
                    "Ollama is not installed and could not be downloaded automatically "
                    "- install Ollama from ollama.com and retry"
                )
            binary = self._binary()
        if not binary:
            raise RuntimeError(
                "Ollama was installed but ollama.exe was not found - "
                "start Ollama once, then retry"
            )

        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.log.info("ollama", "starting the Ollama service")
        try:
            self._proc = subprocess.Popen(
                [binary, "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as exc:
            self._proc = None
            raise RuntimeError(f"could not start the Ollama service: {exc}") from exc

        self._started_service = True
        deadline = time.time() + SERVE_WAIT_S
        while time.time() < deadline:
            if self.running:
                self.log.info("ollama", "the Ollama service is up")
                return
            if self._proc.poll() is not None:
                self._proc = None
                self._started_service = False
                raise RuntimeError(
                    "the Ollama service exited during startup - run 'ollama serve' "
                    "in a terminal to see the error"
                )
            time.sleep(0.2)

        self._proc = None
        self._started_service = False
        raise RuntimeError("timed out waiting for the Ollama service to start")

    def _has_model(self, model: str) -> bool:
        """True when ``model`` is installed under exactly that name.

        The comparison is exact on purpose: ollama resolves a bare name
        ("qwen2.5") to its default tag, which is not necessarily the tag that
        is already on disk ("qwen2.5:0.5b").  Guessing would run the wrong
        model, so a mismatch simply triggers a pull.
        """
        return any(entry.id == model for entry in self.list_models())

    def _resolve_model(self, requested: str) -> str:
        """Resolve a stale, bare, or GGUF model reference to an installed Ollama tag."""
        installed = self.list_models()
        if not installed:
            return requested
        ids = [entry.id for entry in installed]
        requested = (requested or "").strip()
        if requested in ids:
            return requested

        bare = requested.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        stem = bare[:-5] if bare.lower().endswith(".gguf") else bare
        stem = stem.lower()
        normalized = stem.replace("_", "-").replace(".", "-")

        candidates = [
            model_id for model_id in ids
            if model_id.lower() == f"{stem}:latest"
            or model_id.lower().split(":", 1)[0].replace("_", "-").replace(".", "-") == normalized
        ]
        if candidates:
            return candidates[0]

        # One Ollama model installed: follow it automatically instead of trying
        # to load a stale LLama/GGUF path.
        if len(ids) == 1:
            self.log.warn(
                "ollama",
                f"model reference '{requested}' was not found - using installed '{ids[0]}'",
            )
            return ids[0]
        return requested

    # ----------------------------------------------------------------- stop
    def stop(self) -> None:
        """Detach from the service.

        The user's Ollama service is **not** stopped - only a service that
        this engine started itself gets terminated.
        """
        if self._started_service and self._proc is not None:
            proc = self._proc
            self._proc = None
            self._started_service = False
            if proc.poll() is None:
                self.log.info("ollama", "stopping the Ollama service started by LocalForge")
                try:
                    proc.terminate()
                    proc.wait(timeout=6)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        elif self.running:
            self.log.info("ollama", "detached - the Ollama service keeps running")
        else:
            self.log.info("ollama", "nothing to stop")

        self._state = ServerState()

    # -------------------------------------------------------------- warmup
    def warmup(self, **kwargs) -> float:
        """One throwaway turn so the first real message is instant."""
        model = self._model or self._state.model_path
        if not model:
            return 0.0
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "stream": False,
            "options": {"num_predict": 1, "num_ctx": self._ctx},
        }
        started = time.time()
        try:
            resp = self._session.post(
                f"{OLLAMA_HOST}/api/chat", json=payload, timeout=120.0
            )
            if not resp.ok:
                self.log.warn("ollama", f"warmup skipped: HTTP {resp.status_code}")
                return 0.0
            elapsed = time.time() - started
            self._state.warm = True
            self.log.info("ollama", f"warmup complete in {elapsed:.2f}s")
            return elapsed
        except requests.RequestException as exc:
            self.log.warn("ollama", f"warmup skipped: {exc}")
            return 0.0

    # ----------------------------------------------------------------- chat
    @staticmethod
    def _options(sampling: dict, ctx: int) -> dict:
        """Map an OpenAI-style sampling dict onto Ollama's ``options``."""
        s = sampling or {}
        out: dict = {}
        mapping = {
            "temperature": "temperature",
            "top_p": "top_p",
            "top_k": "top_k",
            "min_p": "min_p",
            "repeat_penalty": "repeat_penalty",
            "seed": "seed",
        }
        for src, dst in mapping.items():
            if src in s and s[src] is not None:
                out[dst] = s[src]
        # OpenAI's max_tokens is Ollama's num_predict
        if s.get("max_tokens") is not None:
            out["num_predict"] = int(s["max_tokens"])
        if ctx:
            out.setdefault("num_ctx", int(ctx))
        return out

    def stream_chat(
        self,
        messages: list[dict],
        *,
        sampling: dict,
        tools: list[dict] | None = None,
        extra: dict | None = None,
        timeout: float = 300.0,
    ) -> Iterator[dict]:
        """Stream one chat turn from the Ollama service.

        Yields ``{"type": "delta"|"thinking", "text": ...}`` events and always
        finishes with ``{"type": "end", "finish_reason": ..., "tool_calls": [],
        "usage": {...}}``.
        """
        model = self._model or self._state.model_path
        if not model:
            raise RuntimeError("no model is loaded")

        if tools:
            # Ollama's /api/chat has no OpenAI-style tool calling.
            self.log.warn(
                "ollama", "tool calling is not supported by Ollama - ignoring tools"
            )

        payload: dict = {
            "model": model,
            "messages": messages,
            "stream": True,
            "options": self._options(sampling, self._ctx),
        }
        if extra:
            translated = dict(extra)
            mode = str(translated.pop("_localforge_mode", "") or "").lower()
            template_kwargs = translated.pop("chat_template_kwargs", None)
            translated.pop("reasoning_budget", None)
            translated.pop("reasoning_budget_tokens", None)
            # Ollama has a top-level think flag instead of template kwargs.
            if isinstance(template_kwargs, dict) and "enable_thinking" in template_kwargs:
                payload["think"] = bool(template_kwargs["enable_thinking"])
            elif mode in ("fast", "think"):
                payload["think"] = mode == "think"
            payload.update(translated)

        usage: dict = {}
        finish = "stop"

        try:
            resp = self._session.post(
                f"{OLLAMA_HOST}/api/chat",
                json=payload,
                stream=True,
                timeout=(10.0, timeout),
            )
            if resp.status_code != 200:
                raise RuntimeError(
                    f"ollama returned {resp.status_code}: {resp.text[:300]}"
                )

            for raw in resp.iter_lines(decode_unicode=True):
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if obj.get("error"):
                    raise RuntimeError(f"ollama error: {obj['error']}")
                message = obj.get("message") or {}
                thinking = message.get("thinking")
                if thinking:
                    yield {"type": "thinking", "text": thinking}
                content = message.get("content")
                if content:
                    yield {"type": "delta", "text": content}
                if obj.get("done"):
                    eval_count = obj.get("eval_count")
                    prompt_count = obj.get("prompt_eval_count")
                    if eval_count is not None or prompt_count is not None:
                        usage = {
                            "completion_tokens": int(eval_count or 0),
                            "prompt_tokens": int(prompt_count or 0),
                        }
                    reason = obj.get("done_reason") or ""
                    if reason and reason != "stop":
                        finish = reason
                    break
        except requests.RequestException as exc:
            raise RuntimeError(f"could not reach the Ollama service: {exc}") from exc

        yield {"type": "end", "finish_reason": finish, "tool_calls": [], "usage": usage}
