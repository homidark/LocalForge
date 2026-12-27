"""Runtime reasoning controls: per-request budget pass-through and payload filtering."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from localforge.core.runtime import LlamaRuntime


class _Cfg:
    def __init__(self, **values) -> None:
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class _FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, lines):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_lines(self, decode_unicode=True):
        for line in self._lines:
            yield line


class _FakeSession:
    def __init__(self, lines):
        self.lines = lines
        self.request = None

    def post(self, url, **kwargs):
        self.request = (url, kwargs)
        return _FakeResponse(self.lines)


class RuntimeReasoningTests(unittest.TestCase):
    def _command(self, cfg):
        rt = LlamaRuntime(config=cfg)
        return rt._build_command(
            Path("llama-server.exe"),
            Path("model.gguf"),
            backend="cpu",
            ctx=2048,
            threads=4,
            ngl=0,
            port=8731,
        )

    def test_server_command_never_pins_a_global_reasoning_budget(self):
        # Budgets are sent per request: a server-wide flag would stop THINK
        # from reasoning (or force FAST to think) after a route change.
        for budget in (384, 0, -1):
            cmd = self._command(_Cfg(think_budget_tokens=budget))
            self.assertNotIn("--reasoning-budget", cmd)

    def test_stream_chat_strips_private_marker_and_keeps_template_kwargs(self):
        tmp = Path(tempfile.mkdtemp(prefix="lf-runtime-"))
        model = tmp / "model.gguf"
        model.write_bytes(b"GGUF")
        lines = [
            "data: " + json.dumps({
                "choices": [{
                    "delta": {"content": "hi"},
                    "finish_reason": "stop",
                }]
            }),
            "data: [DONE]",
        ]
        rt = LlamaRuntime(config=_Cfg())

        class _AliveProc:
            def poll(self):
                return None

        rt._proc = _AliveProc()
        rt.state.model_path = str(model)
        rt.state.port = 8731
        fake = _FakeSession(lines)
        rt._session = fake

        events = list(rt.stream_chat(
            [{"role": "user", "content": "hello"}],
            sampling={"max_tokens": 32},
            extra={
                "chat_template_kwargs": {"enable_thinking": False},
                "reasoning_budget_tokens": 0,
                "_localforge_mode": "fast",
            },
        ))

        self.assertEqual(events[0], {"type": "delta", "text": "hi"})
        payload = fake.request[1]["json"]
        self.assertEqual(
            payload["chat_template_kwargs"], {"enable_thinking": False}
        )
        self.assertEqual(payload["reasoning_budget_tokens"], 0)
        self.assertNotIn("_localforge_mode", payload)


if __name__ == "__main__":
    unittest.main()
