"""End-to-end check: install runtime, fetch a tiny model, stream a reply, call a tool."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from localforge.config import Config, ROOT as APP_ROOT
from localforge.logbus import BUS
from localforge.core.hf import HFClient
from localforge.core.runtime import LlamaRuntime
from localforge.core.tools import ToolRuntime
from localforge.core.agent import Agent

REPO = "Qwen/Qwen2.5-0.5B-Instruct-GGUF"


def main() -> int:
    log = BUS
    log.subscribe(lambda r: print(f"{r.clock} {r.level:5} {r.source:9} {r.message}"))
    cfg = Config()
    rt = LlamaRuntime(log=log)

    if not rt.list_backends():
        print(">> installing CPU runtime (llama.cpp prebuilt)")
        rt.install_backend("cpu", on_progress=lambda m, p: print(f"   {m} {p:5.0f}%"))
    print(">> backends:", rt.list_backends())

    hf = HFClient(log=log)
    info = hf.model_info(REPO)
    target = None
    for f in info.gguf_files:
        if f.quant == "Q4_K_M" and f.size > 0:
            target = f
            break
    if target is None:
        print("!! no Q4_K_M file found in", REPO)
        return 1
    print(f">> model {target.basename} {target.size/1024**3:.2f} GB")

    dest_dir = cfg.model_dir / REPO.replace("/", "__")
    dest = dest_dir / target.basename
    if not dest.exists():
        from localforge.core.downloader import DownloadManager
        dm = DownloadManager(log=log)
        done = {"ok": False}
        task = dm.start(
            REPO, target.name, hf.download_url(REPO, target.name),
            dest_dir, hf.auth_headers(),
            on_update=lambda t: print(f"   {t.pct:5.1f}% {t.speed_mbps:5.1f} MB/s", end="\r"),
            on_finish=lambda t: done.update(ok=(t.status == "done")),
        )
        while task.status in ("queued", "running"):
            time.sleep(0.5)
        if task.status != "done":
            print("!! download failed:", task.status, task.error)
            return 1
        print()

    print(">> starting server")
    t0 = time.time()
    rt.start(dest, backend="cpu", ctx=2048, threads=8, port=8731)
    print(f">> ready in {time.time()-t0:.1f}s")

    print(">> plain chat")
    out = []
    for ev in rt.stream_chat(
        [{"role": "user", "content": "Reply with exactly: FORGE ONLINE"}],
        sampling={"temperature": 0.2, "max_tokens": 32},
    ):
        if ev["type"] == "delta":
            out.append(ev["text"])
        elif ev["type"] == "end":
            print("   usage:", ev.get("usage"))
    print("   reply:", "".join(out).strip()[:200])

    print(">> agent tool call")
    tools = ToolRuntime(cfg.workspace, {"shell": "auto", "list_dir": "auto"}, log=log)
    agent = Agent(rt, tools, log=log)
    result = agent.run(
        [{"role": "user", "content":
          "Use the list_dir tool on the current directory and tell me how many entries it returned."}],
        sampling={"temperature": 0.1, "max_tokens": 220},
        enable_tools=True,
        max_steps=3,
        on_event=lambda e: print("   event:", e["type"], str(e.get("name", ""))[:20]),
    )
    print("   final:", (result.get("text") or "")[:300].replace("\n", " "))

    rt.stop()
    print(">> done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
