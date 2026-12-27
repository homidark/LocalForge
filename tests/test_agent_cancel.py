"""Stop-generation wiring: agent cancellation + SEND/STOP button state."""

import os
import threading
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LOCALFORGE_EDITION", "full")

from localforge.core.agent import Agent


class _ScriptedRuntime:
    def __init__(self, events, cancel=None, cancel_after=None):
        self.events = events
        self.cancel = cancel
        self.cancel_after = cancel_after
        self.closed = False
        self.calls = 0

    def stream_chat(self, messages, *, sampling, tools=None, extra=None):
        self.calls += 1
        try:
            for index, event in enumerate(self.events):
                if self.cancel_after is not None and index == self.cancel_after:
                    self.cancel.set()
                yield event
        finally:
            self.closed = True


class _SequenceRuntime:
    def __init__(self, sequences):
        self.sequences = sequences
        self.calls = 0
        self.extras = []
        self.requests = []

    def stream_chat(self, messages, *, sampling, tools=None, extra=None):
        index = min(self.calls, len(self.sequences) - 1)
        self.calls += 1
        self.extras.append(dict(extra or {}))
        self.requests.append([dict(m) for m in messages])
        for event in self.sequences[index]:
            yield event


class _FakeTools:
    def __init__(self, results=None, on_execute=None):
        self.results = results or {}
        self.on_execute = on_execute
        self.executed = []

    def specs(self):
        return [{"type": "function", "function": {"name": "list_dir"}}]

    def execute(self, name, args):
        self.executed.append(name)
        if self.on_execute:
            self.on_execute()
        return SimpleNamespace(
            ok=True, denied=False, output=self.results.get(name, "ok"), elapsed_s=0.01
        )


class AgentCancelTests(unittest.TestCase):
    def test_cancel_mid_stream_keeps_partial_text(self):
        cancel = threading.Event()
        runtime = _ScriptedRuntime(
            [
                {"type": "delta", "text": "partial "},
                {"type": "delta", "text": "never seen"},
                {"type": "end", "finish_reason": "stop", "usage": {}},
            ],
            cancel=cancel,
            cancel_after=1,
        )
        events = []
        result = Agent(runtime, _FakeTools()).run(
            [{"role": "user", "content": "hi"}],
            sampling={},
            on_event=events.append,
            cancel=cancel,
        )
        self.assertTrue(result.get("cancelled"))
        self.assertEqual(result["text"], "partial ")
        self.assertTrue(runtime.closed, "HTTP stream must be closed on STOP")
        self.assertEqual(
            events[-1]["finish"], "cancelled"
        )

    def test_cancel_before_tool_execution_skips_tools(self):
        cancel = threading.Event()
        runtime = _ScriptedRuntime(
            [
                {
                    "type": "delta",
                    "text": "let me check",
                },
                {
                    "type": "end",
                    "finish_reason": "tool_calls",
                    "tool_calls": [
                        {"id": "c1", "name": "list_dir", "arguments": "{}"}
                    ],
                    "usage": {},
                },
            ],
            cancel=cancel,
            cancel_after=1,
        )
        tools = _FakeTools()
        result = Agent(runtime, tools).run(
            [{"role": "user", "content": "list files"}],
            sampling={},
            cancel=cancel,
        )
        self.assertTrue(result.get("cancelled"))
        self.assertEqual(tools.executed, [])
        self.assertEqual(result["text"], "let me check")

    def test_cancel_during_tool_skips_next_step(self):
        cancel = threading.Event()
        runtime = _ScriptedRuntime(
            [
                {"type": "delta", "text": "running"},
                {
                    "type": "end",
                    "finish_reason": "tool_calls",
                    "tool_calls": [
                        {"id": "c1", "name": "list_dir", "arguments": "{}"}
                    ],
                    "usage": {},
                },
            ],
            cancel=cancel,
        )
        tools = _FakeTools(on_execute=cancel.set)
        result = Agent(runtime, tools).run(
            [{"role": "user", "content": "list files"}],
            sampling={},
            cancel=cancel,
        )
        self.assertTrue(result.get("cancelled"))
        self.assertEqual(tools.executed, ["list_dir"])
        self.assertEqual(runtime.calls, 1)

    def test_without_cancel_runs_normally(self):
        runtime = _ScriptedRuntime(
            [
                {"type": "delta", "text": "hello"},
                {"type": "end", "finish_reason": "stop", "usage": {"completion_tokens": 1}},
            ]
        )
        result = Agent(runtime, _FakeTools()).run(
            [{"role": "user", "content": "hi"}], sampling={}
        )
        self.assertFalse(result.get("cancelled"))
        self.assertEqual(result["text"], "hello")
        self.assertTrue(runtime.closed)


class AgentContinuationTests(unittest.TestCase):
    def test_reasoning_only_length_truncation_retries_and_returns_answer(self):
        runtime = _SequenceRuntime([
            [
                {"type": "thinking", "text": "working through it"},
                {"type": "end", "finish_reason": "length",
                 "usage": {"completion_tokens": 64}},
            ],
            [
                {"type": "delta", "text": "The answer is 4."},
                {"type": "end", "finish_reason": "stop",
                 "usage": {"completion_tokens": 5}},
            ],
        ])
        events = []
        result = Agent(runtime, _FakeTools()).run(
            [{"role": "user", "content": "What is 2+2?"}],
            sampling={"max_tokens": 64},
            extra={
                "chat_template_kwargs": {"enable_thinking": True},
                "reasoning_budget_tokens": 512,
                "_localforge_mode": "think",
            },
            on_event=events.append,
        )
        self.assertEqual(result["text"], "The answer is 4.")
        self.assertEqual(result["reasoning"], "working through it")
        self.assertFalse(result.get("cancelled"))
        self.assertEqual(runtime.calls, 2)
        self.assertTrue(
            runtime.extras[0]["chat_template_kwargs"]["enable_thinking"]
        )
        self.assertEqual(runtime.extras[0]["reasoning_budget_tokens"], 512)
        self.assertEqual(runtime.extras[1]["_localforge_mode"], "fast")
        self.assertFalse(
            runtime.extras[1]["chat_template_kwargs"]["enable_thinking"]
        )
        self.assertEqual(runtime.extras[1]["reasoning_budget_tokens"], 0)
        self.assertTrue(any(
            m.get("role") == "user" and "final answer" in m.get("content", "")
            for m in runtime.requests[1]
        ))
        # The retry instruction is internal and must not leak into history.
        self.assertEqual(
            result["messages"], [{"role": "user", "content": "What is 2+2?"}]
        )

    def test_partial_answer_at_length_is_kept_without_retry(self):
        runtime = _SequenceRuntime([
            [
                {"type": "delta", "text": "partial answer"},
                {"type": "end", "finish_reason": "length",
                 "usage": {"completion_tokens": 320}},
            ],
        ])
        result = Agent(runtime, _FakeTools()).run(
            [{"role": "user", "content": "write a lot"}], sampling={}
        )
        self.assertEqual(result["text"], "partial answer")
        self.assertEqual(runtime.calls, 1)

    def test_empty_response_retries_at_most_twice(self):
        empty = [{"type": "end", "finish_reason": "stop", "usage": {}}]
        runtime = _SequenceRuntime([empty])
        result = Agent(runtime, _FakeTools()).run(
            [{"role": "user", "content": "hi"}], sampling={}
        )
        self.assertEqual(runtime.calls, 3)
        self.assertEqual(result["text"], "")


class SendStopButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication, QPushButton
        except Exception:  # pragma: no cover
            raise unittest.SkipTest("PySide6 is not available")
        cls.app = QApplication.instance() or QApplication([])
        cls.QPushButton = QPushButton

    def _panel(self, width=900):
        from localforge.ui.panels.chat import ChatPanel

        panel = ChatPanel.__new__(ChatPanel)
        panel.send_btn = self.QPushButton("SEND  ⏎")
        panel.send_btn.setProperty("variant", "primary")
        panel._busy = False
        panel._cancel_event = threading.Event()
        panel.width = lambda: width
        return panel

    def test_idle_shows_send(self):
        panel = self._panel()
        panel._refresh_send_button()
        self.assertIn("SEND", panel.send_btn.text())
        self.assertEqual(panel.send_btn.property("variant"), "primary")
        self.assertTrue(panel.send_btn.isEnabled())

    def test_busy_shows_stop_and_is_clickable(self):
        panel = self._panel()
        panel._busy = True
        panel._refresh_send_button()
        self.assertIn("STOP", panel.send_btn.text())
        self.assertNotIn("SEND", panel.send_btn.text())
        self.assertEqual(panel.send_btn.property("variant"), "danger")
        self.assertTrue(panel.send_btn.isEnabled())

    def test_narrow_busy_shows_compact_stop(self):
        panel = self._panel(width=420)
        panel._busy = True
        panel._refresh_send_button()
        self.assertEqual(panel.send_btn.text(), "STOP")
        self.assertEqual(panel.send_btn.width(), 72)

    def test_click_while_busy_sets_cancel_and_disables(self):
        panel = self._panel()
        panel._busy = True
        panel.status_message = SimpleNamespace(emit=lambda _m: None)
        panel._refresh_send_button()
        panel._send_or_stop()
        self.assertTrue(panel._cancel_event.is_set())
        self.assertFalse(panel.send_btn.isEnabled())
        self.assertIn("STOPPING", panel.send_btn.text())

    def test_reasoning_is_hidden_outside_think_mode(self):
        from localforge.ui.panels.chat import ChatPanel

        panel = self._panel()
        calls = []

        class _Transcript:
            def begin_reasoning(self):
                calls.append("begin")

            def stream_thinking(self, text):
                calls.append(("thinking", text))

        panel.transcript = _Transcript()
        panel._reasoning_text = ""
        panel._reasoning_open = False
        panel._show_reasoning_turn = False
        panel._token_count = 0
        ChatPanel._on_thinking(panel, "secret thoughts")
        self.assertEqual(calls, [])
        self.assertEqual(panel._reasoning_text, "secret thoughts")

        panel._show_reasoning_turn = True
        ChatPanel._on_thinking(panel, " shown")
        self.assertEqual(calls, ["begin", ("thinking", " shown")])

    def test_finish_restores_send(self):
        from localforge.ui.panels.chat import ChatPanel

        panel = self._panel()
        panel._busy = True
        panel._cancel_event.set()
        panel._refresh_send_button()
        panel._stop_timer = lambda: None
        panel.status_message = SimpleNamespace(emit=lambda _m: None)
        stats_text = []
        panel.stats = SimpleNamespace(setText=stats_text.append)
        panel.state_badge = SimpleNamespace(set_state=lambda *_a: None)
        panel.transcript = SimpleNamespace(
            end_reasoning=lambda: None,
            finalize_block=lambda *_a: None,
            add_block=lambda *_a: None,
        )
        panel.history = []
        panel._stream_text = "partial answer"
        panel._reasoning_text = ""
        panel._reasoning_open = False
        panel._token_count = 3
        panel._start_time = 0.0
        panel.ctx = SimpleNamespace(
            config=SimpleNamespace(get=lambda _k, _d=None: True),
            log=SimpleNamespace(error=lambda *_a: None),
        )
        ChatPanel._on_finished(
            panel,
            {
                "ok": True,
                "text": "partial answer",
                "usage": {},
                "steps": 1,
                "cancelled": True,
            },
        )
        self.assertFalse(panel._busy)
        self.assertFalse(panel._cancel_event.is_set())
        self.assertIn("SEND", panel.send_btn.text())
        self.assertEqual(panel.send_btn.property("variant"), "primary")
        self.assertEqual(panel.history, [{"role": "assistant", "content": "partial answer"}])
        self.assertIn("3 tok", stats_text[-1])
        self.assertIn("stopped", stats_text[-1])


if __name__ == "__main__":
    unittest.main()
