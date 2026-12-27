"""llama-cli engine honours the router's reasoning switches."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

from localforge.core import cmd_engine as cmd_mod
from localforge.core.cmd_engine import CmdEngine


class _Cfg:
    def __init__(self, budget: int) -> None:
        self.budget = budget

    def get(self, key, default=None):
        if key == "think_budget_tokens":
            return self.budget
        return default


class CmdEngineReasoningTests(unittest.TestCase):
    def _cmd(self, extra):
        engine = CmdEngine()
        engine._threads = 4
        engine._ctx = 2048
        cmd, tmp = engine._build_command(
            Path("llama-cli.exe"),
            "model.gguf",
            "",
            "hello",
            {"max_tokens": 128},
            extra,
        )
        self.assertIsNone(tmp)
        return cmd

    @staticmethod
    def _value(cmd, flag):
        index = cmd.index(flag)
        return cmd[index + 1]

    def test_fast_mode_disables_template_thinking_and_zeroes_budget(self):
        cmd = self._cmd(
            {
                "chat_template_kwargs": {"enable_thinking": False},
                "_localforge_mode": "fast",
            }
        )
        self.assertEqual(
            json.loads(self._value(cmd, "--chat-template-kwargs")),
            {"enable_thinking": False},
        )
        self.assertEqual(self._value(cmd, "--reasoning-budget"), "0")

    def test_think_mode_enables_template_thinking_and_uses_configured_budget(self):
        with mock.patch.object(cmd_mod, "Config", return_value=_Cfg(384)):
            cmd = self._cmd(
                {
                    "chat_template_kwargs": {"enable_thinking": True},
                    "_localforge_mode": "think",
                }
            )
        self.assertEqual(
            json.loads(self._value(cmd, "--chat-template-kwargs")),
            {"enable_thinking": True},
        )
        self.assertEqual(self._value(cmd, "--reasoning-budget"), "384")

    def test_think_budget_minus_one_omits_budget_flag(self):
        with mock.patch.object(cmd_mod, "Config", return_value=_Cfg(-1)):
            cmd = self._cmd(
                {
                    "chat_template_kwargs": {},
                    "_localforge_mode": "think",
                }
            )
        self.assertNotIn("--chat-template-kwargs", cmd)
        self.assertNotIn("--reasoning-budget", cmd)

    def test_no_router_extras_leaves_command_unchanged(self):
        cmd = self._cmd(None)
        self.assertNotIn("--chat-template-kwargs", cmd)
        self.assertNotIn("--reasoning-budget", cmd)


if __name__ == "__main__":
    unittest.main()
