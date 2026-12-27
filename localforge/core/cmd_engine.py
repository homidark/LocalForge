"""llama.cpp command line engine: drive the model through ``llama-cli.exe``.

The "cmd" backend talks to the model with the llama.cpp *command line client*
instead of a ``llama-server`` HTTP endpoint.  Every request spawns a short lived
``llama-cli.exe`` process, streams its stdout and tears it down again - there is
no long lived server behind it.

How one turn is executed
------------------------
The installed llama.cpp build (1.1.0-dev, b12893) has **no** ``-cnv`` /
``--conversation`` flag any more - ``llama-cli`` always runs in chat mode and
talks to the llama-server it spawns internally.  ``-p`` therefore carries the
*first user turn* (not a raw completion prompt) and the chat template of the
model is applied to it.  Older turns cannot be injected as real messages, so
the conversation is rendered into a readable transcript that is sent as the
first user turn, while the system message goes through the real ``-sys`` slot.

Output layout that the parser relies on (tools/cli/cli-ui.h):

    <banner>
    "\\n> <prompt>\\n"        the CLI echoes the prompt back (truncated at 500 chars)
    <assistant text>
    "\\n\\nExiting...\\n"     end of the run

Known limits of this backend:

* ``llama-cli`` has no tool API, so ``tools`` are ignored.
* The model is loaded from disk on every turn - there is no warm KV cache.
"""

from __future__ import annotations

import codecs
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Iterator

from ..config import MODELS_DIR, RUNTIME_DIR, Config
from ..logbus import LogBus
from .engine_types import ModelEntry, ServerState

CLI_NAME = "llama-cli.exe"

# tools/cli/cli-ui.h echoes the prompt with console::log("\n> %s\n", buffer)
# and cuts it off after this many characters.
ECHO_LIMIT = 500

# tools/cli/cli-context.cpp ends the run with show_message("\n\nExiting...")
END_MARKER = "Exiting..."

# printed by cli-ui.h when a model streams its reasoning
THINK_START = "[Start thinking]"
THINK_END = "[End thinking]"

# keep the command line well below the Windows limit of 32767 characters
MAX_PROMPT_CHARS = 16000


def _normalize(text: str) -> str:
    """The CLI writes CRLF on Windows - the parser works on plain newlines."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


class CmdEngine:
    """Engine surface for the llama.cpp command line client (name = ``"cmd"``)."""

    name = "cmd"

    def __init__(self, log: LogBus | None = None) -> None:
        self.log = log or LogBus()
        self._state = ServerState()
        self._model = ""
        self._ctx = 4096
        self._threads = 0
        self._ngl = 0

    # ----------------------------------------------------------------- state
    @property
    def state(self) -> ServerState:
        return self._state

    @property
    def running(self) -> bool:
        """True when a model has been selected for this engine."""
        return bool(self._state.running)

    # -------------------------------------------------------------- binaries
    def find_cli(self) -> Path | None:
        """Locate ``llama-cli.exe``.

        Order: the installed runtime folders (``<runtime>/llama-*``), then any
        copy below the runtime directory, then ``PATH``.
        """
        candidates: list[Path] = []
        try:
            for folder in sorted(RUNTIME_DIR.glob("llama-*")):
                candidates.append(folder / CLI_NAME)
            candidates.extend(sorted(RUNTIME_DIR.rglob(CLI_NAME)))
        except OSError:
            pass

        for candidate in candidates:
            try:
                if candidate.is_file():
                    return candidate
            except OSError:
                continue

        on_path = shutil.which(CLI_NAME)
        return Path(on_path) if on_path else None

    # --------------------------------------------------------------- models
    def _model_dir(self) -> Path:
        """The folder the app keeps its GGUFs in."""
        base = MODELS_DIR
        try:
            from ..config import Config

            configured = Config().get("model_dir")
            if configured:
                base = Path(str(configured))
        except Exception:
            pass
        return base

    def list_models(self) -> list[ModelEntry]:
        """Every GGUF file on disk, biggest first."""
        base = self._model_dir()
        out: list[ModelEntry] = []
        try:
            if not base.exists():
                return []
            paths = [p for p in base.rglob("*.gguf") if p.is_file()]
        except OSError:
            return []

        for path in sorted(paths, key=lambda p: p.stat().st_size, reverse=True):
            try:
                size = path.stat().st_size
            except OSError:
                continue
            out.append(
                ModelEntry(
                    id=str(path),
                    name=path.name,
                    size_gb=size / (1024 ** 3),
                    path=str(path),
                    source="cmd",
                )
            )
        return out

    def delete_model(self, model_id: str) -> bool:
        """Delete a local GGUF file from disk."""
        target = Path(model_id)
        if not target.exists():
            return False
        target.unlink()
        try:
            base = self._model_dir()
            parent = target.parent
            if parent.resolve() != base.resolve() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
        self.log.info("cmd", f"deleted model {target.name}")
        return True

    def install_model(
        self,
        model_id: str,
        on_progress: Callable[[str, float], None] | None = None,
    ) -> None:
        """Fetch ``model_id`` from the hub into the local model folder.

        The command line client uses the very same GGUFs as the server engine,
        so the download goes to the same place.
        """
        model_id = (model_id or "").strip()
        if not model_id:
            raise RuntimeError("no model given")

        local = Path(model_id)
        if local.is_file() and local.suffix.lower() == ".gguf":
            if on_progress:
                on_progress(f"{local.name} is already on disk", 1.0)
            return

        if on_progress:
            on_progress(f"looking up {model_id}", 0.0)

        from .downloader import DownloadManager
        from .hf import HFClient

        hf = HFClient(log=self.log)
        info = hf.model_info(model_id)
        files = info.gguf_files
        if not files:
            raise RuntimeError(f"no GGUF file found in {model_id}")

        chosen = self._pick_file(files)
        dest_dir = self._model_dir() / model_id.replace("/", "__")
        shards = hf.split_files(model_id, chosen)
        downloads = DownloadManager(log=self.log)
        tasks = []
        for index, shard in enumerate(shards, 1):
            if on_progress:
                on_progress(
                    f"downloading shard {index}/{len(shards)}: {shard.name}",
                    (index - 1) / max(1, len(shards)),
                )
            task = downloads.start(
                repo_id=model_id,
                filename=shard.name,
                url=hf.download_url(model_id, shard.name),
                dest_dir=dest_dir,
                headers=hf.auth_headers(),
                on_update=lambda d, i=index: on_progress
                and on_progress(
                    f"downloading shard {i}/{len(shards)}: {d.filename}",
                    ((i - 1) + d.pct / 100.0) / max(1, len(shards)),
                ),
            )
            tasks.append(task)

        deadline = time.time() + 7200
        while any(t.status in ("queued", "running") for t in tasks) and time.time() < deadline:
            time.sleep(0.25)
        failed = [t for t in tasks if t.status != "done"]
        if failed:
            raise RuntimeError(failed[0].error or f"download {failed[0].status}")

        if on_progress:
            on_progress(f"{chosen.name} ready", 1.0)
        self.log.info("cmd", f"installed {len(shards)} shard(s) for {chosen.name}")

    # ---------------------------------------------------------------- start
    @staticmethod
    def _pick_file(files: list) -> object:
        """Prefer a well known quant (Q4_K_M first), else the smallest file."""
        from .hf import parse_quant

        wanted = ("Q4_K_M", "Q5_K_M", "Q4_K_S", "Q5_K_S", "Q6_K", "Q8_0")
        for quant in wanted:
            matches = [f for f in files if parse_quant(f.name).upper() == quant]
            if matches:
                return min(matches, key=lambda f: f.size or 0)
        return min(files, key=lambda f: f.size or 0)

    def start(self, model: str, *, ctx: int = 4096, **kwargs) -> None:
        """Select the model this engine runs.

        Nothing is spawned here: ``llama-cli`` is a one-shot process, it is
        started per request.
        """
        model = str(model or "").strip()
        if not model:
            raise RuntimeError("no model given")

        model_path = Path(model)
        if not model_path.is_file():
            raise RuntimeError(f"model file not found: {model}")

        cli = self.find_cli()
        if cli is None:
            raise RuntimeError(
                "llama-cli.exe not found - install the llama.cpp CPU runtime "
                "from Runtime > Install backend"
            )

        self._ctx = int(ctx) if ctx else 4096
        self._threads = int(kwargs.get("threads") or 0)
        self._ngl = int(kwargs.get("ngl") or 0)
        self._model = str(model_path)

        self._state = ServerState(
            running=True,
            loading=False,
            model_path=str(model_path),
            backend="cmd",
            port=0,
            started_at=time.time(),
            warm=False,
            load_s=0.0,
            attached=False,
        )
        self.log.info("cmd", f"ready to chat with '{model_path.name}' via {cli.name}")

    # ----------------------------------------------------------------- stop
    def stop(self) -> None:
        """Drop the selected model - there is no process to kill."""
        self._model = ""
        self._state = ServerState()
        self.log.info("cmd", "stopped")

    # -------------------------------------------------------------- warmup
    def warmup(self, **kwargs) -> float:
        """One throwaway turn so the user sees how long the first answer takes.

        Never raises: a failed warmup only means the next turn pays the model
        load itself.
        """
        model = self._model or self._state.model_path
        if not model:
            return 0.0
        timeout = float(kwargs.get("timeout") or 180.0)
        started = time.time()
        try:
            for _ in self._run(
                model,
                system="",
                prompt="User: ping",
                sampling={"max_tokens": 1, "temperature": 0.0},
                timeout=timeout,
            ):
                pass
        except Exception as exc:
            self.log.warn("cmd", f"warmup skipped: {exc}")
            return 0.0
        elapsed = time.time() - started
        self._state.warm = True
        self.log.info("cmd", f"warmup complete in {elapsed:.2f}s")
        return elapsed

    # ----------------------------------------------------------------- chat
    @staticmethod
    def _render(messages: list[dict]) -> tuple[str, str]:
        """Split the conversation into (system message, user transcript)."""
        system = ""
        lines: list[str] = []
        for message in messages or []:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "user").strip().lower()
            content = message.get("content")
            if isinstance(content, list):
                # OpenAI style content parts
                content = "".join(
                    str(part.get("text") or "")
                    for part in content
                    if isinstance(part, dict)
                )
            text = str(content or "").strip()
            if not text:
                continue
            if role == "system":
                system = f"{system}\n\n{text}".strip() if system else text
            elif role == "assistant":
                lines.append(f"Assistant: {text}")
            else:
                lines.append(f"User: {text}")
        return system, "\n".join(lines)

    def _threads_or_default(self) -> int:
        if self._threads > 0:
            return self._threads
        try:
            from ..config import Config

            configured = int(Config().get("threads") or 0)
            if configured > 0:
                return configured
        except Exception:
            pass
        return max(1, os.cpu_count() or 4)

    def _build_command(
        self,
        cli: Path,
        model: str,
        system: str,
        prompt: str,
        sampling: dict,
        extra: dict | None,
    ) -> tuple[list[str], Path | None]:
        """Assemble the llama-cli command line.

        Every flag below exists in ``llama-cli --help``:

          -m / -c / -t   model, context size, CPU threads
          --no-warmup    skip the empty warm-up run (--warmup, --no-warmup)
          --no-display-prompt   do not print the prompt at generation
          --no-show-timings     do not print the t/s line
          --single-turn  one turn and exit, so the CLI never waits on stdin
          -sys           the system message
          -n             tokens to predict
          --temp / --top-p / --top-k / --min-p / --repeat-penalty
          -ngl           GPU layers
          -s             RNG seed
          -p / -f        the prompt
        """
        s = dict(sampling or {})
        x = dict(extra or {})

        cmd: list[str] = [
            str(cli),
            "-m", str(model),
            "-c", str(self._ctx),
            "-t", str(self._threads_or_default()),
            "--no-warmup",
            "--no-display-prompt",
            "--no-show-timings",
            "--single-turn",
        ]

        # Honour the router's reasoning switches the same way the server
        # engine does: template kwargs for families that support them, plus a
        # CLI-side budget so thinking can never crowd out the final answer.
        template_kwargs = x.get("chat_template_kwargs")
        if isinstance(template_kwargs, dict) and template_kwargs:
            cmd += [
                "--chat-template-kwargs",
                json.dumps(template_kwargs, separators=(",", ":")),
            ]
        mode = str(x.get("_localforge_mode") or "")
        if mode == "fast":
            cmd += ["--reasoning-budget", "0"]
        elif mode == "think":
            try:
                budget = int(Config().get("think_budget_tokens", 512))
            except Exception:
                budget = 512
            if budget >= 0:
                cmd += ["--reasoning-budget", str(budget)]

        if self._ngl:
            cmd += ["-ngl", str(self._ngl)]

        if system:
            cmd += ["-sys", system]

        max_tokens = s.get("max_tokens", x.get("max_tokens"))
        cmd += ["-n", str(int(max_tokens) if max_tokens else 512)]

        flags = (
            ("temperature", "--temp"),
            ("top_p", "--top-p"),
            ("top_k", "--top-k"),
            ("min_p", "--min-p"),
            ("repeat_penalty", "--repeat-penalty"),
        )
        for key, flag in flags:
            value = s.get(key, x.get(key))
            if value is not None:
                cmd += [flag, str(value)]

        seed = s.get("seed", x.get("seed"))
        if seed is not None:
            cmd += ["-s", str(int(seed))]

        # a very long transcript does not fit on the command line any more
        tmp_file: Path | None = None
        if len(prompt) > MAX_PROMPT_CHARS:
            handle = tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", prefix="localforge-", delete=False,
                encoding="utf-8",
            )
            with handle:
                handle.write(prompt)
            tmp_file = Path(handle.name)
            cmd += ["-f", str(tmp_file)]
        else:
            cmd += ["-p", prompt]

        return cmd, tmp_file

    @staticmethod
    def _echo_of(prompt: str) -> str:
        """What the CLI prints back for ``prompt`` (it truncates after 500 chars)."""
        raw = prompt.encode("utf-8")
        if len(raw) > ECHO_LIMIT:
            shown = raw[:ECHO_LIMIT].decode("utf-8", "replace") + " ... (truncated)"
        else:
            shown = prompt
        return "> " + shown + "\n"

    @staticmethod
    def _clean(text: str) -> str:
        """Drop the reasoning markers the CLI prints around a thinking block."""
        return text.replace(f"\n{THINK_START}\n\n", "").replace(
            f"\n{THINK_END}\n\n", ""
        )

    @staticmethod
    def _chunks(stream) -> Iterator[str]:
        """Read a pipe incrementally so the answer can be streamed."""
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            raw = stream.read1(4096)
            if not raw:
                break
            text = decoder.decode(raw)
            if text:
                yield _normalize(text)
        tail = decoder.decode(b"", True)
        if tail:
            yield _normalize(tail)

    def _run(
        self,
        model: str,
        *,
        system: str,
        prompt: str,
        sampling: dict,
        extra: dict | None = None,
        timeout: float = 300.0,
    ) -> Iterator[str]:
        """Run one turn and yield the assistant text in pieces."""
        cli = self.find_cli()
        if cli is None:
            raise RuntimeError(
                "llama-cli.exe not found - install the llama.cpp CPU runtime "
                "from Runtime > Install backend"
            )
        if not Path(model).is_file():
            raise RuntimeError(f"model file not found: {model}")

        cmd, tmp_file = self._build_command(
            cli, model, system, prompt, sampling, extra
        )

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as exc:
            raise RuntimeError(f"could not start llama-cli: {exc}") from exc

        errors: list[str] = []
        stderr_thread = threading.Thread(
            target=self._drain_stderr, args=(proc, errors), daemon=True
        )
        stderr_thread.start()

        timed_out = threading.Event()

        def _kill() -> None:
            timed_out.set()
            try:
                proc.kill()
            except Exception:
                pass

        timer = threading.Timer(timeout, _kill)
        timer.daemon = True
        timer.start()

        echo = self._echo_of(prompt)
        hold = len(END_MARKER) - 1
        keep = len(echo) - 1
        pending = ""
        started = False
        done = False

        try:
            assert proc.stdout is not None
            for chunk in self._chunks(proc.stdout):
                if done:
                    # drain the rest so the CLI can shut down cleanly
                    continue
                pending += chunk

                if not started:
                    index = pending.find(echo)
                    if index < 0:
                        # keep only what could still become the echo
                        if len(pending) > keep:
                            pending = pending[-keep:]
                        continue
                    started = True
                    pending = pending[index + len(echo):]

                if END_MARKER in pending:
                    pending = pending[: pending.index(END_MARKER)]
                    done = True

                if len(pending) > hold:
                    piece = pending[:-hold]
                    pending = pending[-hold:]
                    piece = self._clean(piece)
                    if piece:
                        yield piece

            if not started:
                # the CLI never echoed the prompt - it most likely failed
                raise RuntimeError(
                    self._error_text(proc, errors, "llama-cli produced no answer")
                )

            tail = self._clean(pending.rstrip("\n"))
            if tail:
                yield tail
        finally:
            timer.cancel()
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            else:
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
            stderr_thread.join(timeout=2)
            if tmp_file is not None:
                try:
                    tmp_file.unlink()
                except OSError:
                    pass

        code = proc.returncode
        if timed_out.is_set():
            raise RuntimeError(
                f"llama-cli timed out after {timeout:.0f}s - the process was killed"
            )
        if code:
            raise RuntimeError(self._error_text(proc, errors, "llama-cli failed"))

    @staticmethod
    def _drain_stderr(proc: subprocess.Popen, sink: list[str]) -> None:
        try:
            if proc.stderr is None:
                return
            for raw in iter(lambda: proc.stderr.readline(), b""):
                line = raw.decode("utf-8", "replace").rstrip()
                if line:
                    sink.append(line)
        except Exception:
            pass

    @staticmethod
    def _error_text(proc: subprocess.Popen, errors: list[str], fallback: str) -> str:
        tail = [line for line in errors if line.strip()][-8:]
        if tail:
            return f"{fallback}: " + " | ".join(tail)
        return f"{fallback} (exit code {proc.returncode})"

    def stream_chat(
        self,
        messages: list[dict],
        *,
        sampling: dict,
        tools: list[dict] | None = None,
        extra: dict | None = None,
        timeout: float = 300.0,
    ) -> Iterator[dict]:
        """Stream one chat turn through ``llama-cli``.

        Yields ``{"type": "delta", "text": ...}`` events and always finishes
        with ``{"type": "end", "finish_reason": "stop", "tool_calls": [],
        "usage": {...}}``.
        """
        model = self._model or self._state.model_path
        if not model:
            raise RuntimeError("no model is loaded")

        if tools:
            self.log.warn(
                "cmd", "tool calling is not supported by llama-cli - ignoring tools"
            )

        system, transcript = self._render(messages)
        if not transcript:
            raise RuntimeError("no message to answer")

        text_parts: list[str] = []
        for piece in self._run(
            model,
            system=system,
            prompt=transcript,
            sampling=sampling or {},
            extra=extra,
            timeout=timeout,
        ):
            text_parts.append(piece)
            yield {"type": "delta", "text": piece}

        answer = "".join(text_parts)
        yield {
            "type": "end",
            "finish_reason": "stop",
            "tool_calls": [],
            "usage": {
                "completion_tokens": len(answer.split()),
                "prompt_tokens": 0,
            },
        }
