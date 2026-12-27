"""Tool-calling agent loop on top of the llama.cpp server."""

from __future__ import annotations

import json
import re
import threading
from typing import Callable

from ..logbus import LogBus
from .runtime import LlamaRuntime
from .tools import ToolRuntime

FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)

CONTINUE_AFTER_THINKING = (
    "Your previous attempt ran out of output space while thinking. "
    "Stop thinking and give the final answer now, directly and concisely."
)


class Agent:
    """Runs a bounded reason -> act -> observe loop against the local model."""

    def __init__(
        self,
        runtime: LlamaRuntime,
        tools: ToolRuntime,
        log: LogBus | None = None,
    ) -> None:
        self.runtime = runtime
        self.tools = tools
        self.log = log or LogBus()

    def run(
        self,
        messages: list[dict],
        *,
        sampling: dict,
        enable_tools: bool = True,
        max_steps: int = 8,
        extra: dict | None = None,
        on_event: Callable[[dict], None] | None = None,
        cancel: threading.Event | None = None,
        max_continuations: int = 2,
    ) -> dict:
        emit = on_event or (lambda _e: None)
        working = [dict(m) for m in messages]
        transcript: list[dict] = []
        final_text = ""
        reasoning_text = ""
        cancelled = False
        usage_total = {"prompt_tokens": 0, "completion_tokens": 0}

        # If a thinking turn consumes the whole output budget, retry once or
        # twice with reasoning switched off so a final answer is always given.
        active_extra = dict(extra or {})
        retry_extra = dict(active_extra)
        retry_kwargs = dict(retry_extra.get("chat_template_kwargs") or {})
        retry_kwargs["enable_thinking"] = False
        retry_extra["chat_template_kwargs"] = retry_kwargs
        retry_extra["reasoning_budget_tokens"] = 0
        if "_localforge_mode" in retry_extra:
            retry_extra["_localforge_mode"] = "fast"
        pending_continuation: list[dict] = []
        continuations = 0

        for step in range(max_steps):
            if cancel is not None and cancel.is_set():
                emit({"type": "end", "text": final_text, "finish": "cancelled",
                      "usage": usage_total, "reasoning": reasoning_text})
                return {"ok": True, "text": final_text, "messages": working,
                        "usage": usage_total, "steps": step,
                        "reasoning": reasoning_text, "cancelled": True}
            emit({"type": "step", "index": step, "of": max_steps})
            text_parts: list[str] = []
            calls: list[dict] = []
            finish = "stop"
            request_messages = list(working) + pending_continuation
            try:
                stream = self.runtime.stream_chat(
                    request_messages,
                    sampling=sampling,
                    tools=self.tools.specs() if enable_tools else None,
                    extra=active_extra,
                )
                try:
                    for event in stream:
                        if cancel is not None and cancel.is_set():
                            cancelled = True
                            break
                        if event["type"] == "delta":
                            text_parts.append(event["text"])
                            emit({"type": "delta", "text": event["text"]})
                        elif event["type"] == "thinking":
                            reasoning_text += event["text"]
                            emit({"type": "thinking", "text": event["text"]})
                        elif event["type"] == "end":
                            calls = event.get("tool_calls") or []
                            finish = event.get("finish_reason") or "stop"
                            usage = event.get("usage") or {}
                            usage_total["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
                            usage_total["completion_tokens"] += int(usage.get("completion_tokens") or 0)
                finally:
                    # Close the HTTP stream so the server stops generating
                    # as soon as the user presses STOP.
                    close = getattr(stream, "close", None)
                    if close is not None:
                        try:
                            close()
                        except Exception:
                            pass
            except Exception as exc:
                emit({"type": "error", "error": str(exc)})
                return {"ok": False, "text": "".join(text_parts), "error": str(exc),
                        "messages": working, "usage": usage_total}

            content = "".join(text_parts)
            if cancelled:
                final_text = content or final_text
                emit({"type": "end", "text": final_text, "finish": "cancelled",
                      "usage": usage_total, "reasoning": reasoning_text})
                return {"ok": True, "text": final_text, "messages": working,
                        "usage": usage_total, "steps": step + 1,
                        "reasoning": reasoning_text, "cancelled": True}
            if content.strip():
                final_text = content
                transcript.append({"role": "assistant", "content": content})

            # Fallback: some templates emit a fenced JSON tool call as plain text.
            if not calls and enable_tools:
                fallback = self._parse_fenced_call(content)
                if fallback:
                    calls = [fallback]

            if not calls:
                if not content.strip() and continuations < max_continuations:
                    # Reasoning-only / truncated generation: force a direct
                    # final-answer turn instead of ending with an empty reply.
                    continuations += 1
                    active_extra = retry_extra
                    pending_continuation.append({
                        "role": "user",
                        "content": CONTINUE_AFTER_THINKING,
                    })
                    continue
                emit({"type": "end", "text": content, "finish": finish,
                      "usage": usage_total, "reasoning": reasoning_text})
                return {"ok": True, "text": content, "messages": working,
                        "usage": usage_total, "steps": step + 1,
                        "reasoning": reasoning_text}

            if pending_continuation:
                working.extend(pending_continuation)
                pending_continuation = []

            # Register the assistant turn that requested the tools.
            if cancel is not None and cancel.is_set():
                emit({"type": "end", "text": content, "finish": "cancelled",
                      "usage": usage_total, "reasoning": reasoning_text})
                return {"ok": True, "text": content, "messages": working,
                        "usage": usage_total, "steps": step + 1,
                        "reasoning": reasoning_text, "cancelled": True}
            working.append({
                "role": "assistant",
                "content": content,
                "tool_calls": [
                    {
                        "id": c.get("id") or f"call_{step}_{i}",
                        "type": "function",
                        "function": {"name": c["name"], "arguments": c["arguments"] or "{}"},
                    }
                    for i, c in enumerate(calls)
                ],
            })

            for i, call in enumerate(calls):
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    break
                call_id = call.get("id") or f"call_{step}_{i}"
                name = call.get("name") or ""
                try:
                    args = json.loads(call.get("arguments") or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be an object")
                except Exception:
                    args = {}

                emit({"type": "tool_call", "id": call_id, "name": name, "args": args})
                result = self.tools.execute(name, args)
                emit({
                    "type": "tool_result",
                    "id": call_id,
                    "name": name,
                    "ok": result.ok,
                    "denied": result.denied,
                    "output": result.output,
                    "elapsed": result.elapsed_s,
                })
                working.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": result.output if result.ok else f"ERROR: {result.output}",
                })
            if cancelled:
                emit({"type": "end", "text": content, "finish": "cancelled",
                      "usage": usage_total, "reasoning": reasoning_text})
                return {"ok": True, "text": content, "messages": working,
                        "usage": usage_total, "steps": step + 1,
                        "reasoning": reasoning_text, "cancelled": True}

        emit({"type": "end", "text": final_text, "finish": "max_steps",
              "usage": usage_total, "reasoning": reasoning_text})
        return {"ok": True, "text": final_text, "messages": working,
                "usage": usage_total, "steps": max_steps,
                "reasoning": reasoning_text}

    @staticmethod
    def _parse_fenced_call(content: str) -> dict | None:
        if "```" not in content:
            return None
        match = FENCE_RE.search(content)
        if not match:
            return None
        try:
            obj = json.loads(match.group(1))
        except ValueError:
            return None
        name = obj.get("tool") or obj.get("name")
        args = obj.get("arguments") or obj.get("args") or obj.get("parameters") or {}
        if not isinstance(name, str) or not name:
            return None
        return {
            "id": "",
            "name": name,
            "arguments": json.dumps(args) if not isinstance(args, str) else args,
        }
