"""Mirror the real chat path: load -> warm -> routed first turn latency."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from localforge.config import Config
from localforge.core.router import build_payload, classify, system_hint
from localforge.core.runtime import LlamaRuntime, scan_models
from localforge.logbus import BUS
from localforge.core.tools import TOOL_SPECS


def run_turn(rt, cfg, model_name, text, history):
    d = classify(text, "auto", int(cfg.get("fast_chars", 140)),
                 int(cfg.get("think_chars", 260)))
    d = build_payload(d, model_name, int(cfg.get("max_tokens", 1024)),
                      int(cfg.get("fast_max_tokens", 320)),
                      str(cfg.get("think_directive") or "/think"),
                      str(cfg.get("fast_directive") or "/no_think"))
    msgs = [{"role": "system", "content": str(cfg.get("system_prompt"))}]
    hint = system_hint(d, model_name)
    if hint:
        msgs.append({"role": "system", "content": hint})
    keep = 6 if d.mode == "fast" else 24
    msgs.extend(history[-keep:])
    msgs.append({"role": "user", "content": d.prompt})

    t0 = time.time()
    ttft = None
    out = []
    for ev in rt.stream_chat(
        msgs,
        sampling={**cfg.sampling(), "max_tokens": d.max_tokens},
        extra=d.payload,
    ):
        if ev["type"] in ("delta", "thinking") and ttft is None:
            ttft = time.time() - t0
        if ev["type"] == "delta":
            out.append(ev["text"])
    total = time.time() - t0
    reply = "".join(out).strip()
    history.append({"role": "user", "content": d.body or text})
    history.append({"role": "assistant", "content": reply})
    return d, ttft, total, reply


def main() -> int:
    BUS.subscribe(lambda r: None)
    cfg = Config()
    models = scan_models(cfg.model_dir)
    if not models:
        print("no model")
        return 1
    path = models[0]
    rt = LlamaRuntime(log=BUS)

    t0 = time.time()
    rt.start(path, backend="cpu", ctx=int(cfg.get("ctx", 4096)),
             threads=int(cfg.get("threads", 8)), port=8731)
    print(f"server up   {time.time() - t0:5.2f}s")

    t0 = time.time()
    sp = str(cfg.get("system_prompt"))
    rt.warmup(system_prompt=sp)
    rt.warmup(system_prompt=sp, template_kwargs={"enable_thinking": True})
    print(f"warm chat   {time.time() - t0:5.2f}s  (total load "
          f"{rt.state.load_s:.2f}s)")

    history: list[dict] = []
    for text in ["hi", "what is 2+2?", "thanks", "list three primary colours",
                 "how are you?"]:
        d, ttft, total, reply = run_turn(rt, cfg, path.name, text, history)
        print(f"{d.label:5} ttft={ttft:5.3f}s total={total:5.2f}s "
              f"{text!r:32} -> {reply[:40]!r}")

    long_text = (
        "Explain how KV cache memory scales with context length for a 7B model, "
        "then compare Q4_K_M and Q6_K for a 16 GB machine that also needs to run "
        "a browser, and recommend which one to install and why."
    )
    d, ttft, total, reply = run_turn(rt, cfg, path.name, long_text, history)
    print(f"{d.label:5} ttft={ttft:5.3f}s total={total:5.2f}s "
          f"note={d.note!r}")
    print("reply:", reply[:200].replace("\n", " "))

    t0 = time.time()
    rt.warmup(tools=TOOL_SPECS, system_prompt=sp)
    print(f"tools warm  {time.time() - t0:5.2f}s (background only)")

    rt.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
