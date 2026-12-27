from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from localforge.config import Config
from localforge.core.router import build_payload, classify, system_hint
from localforge.core.tools import TOOL_NAMES, ToolRuntime, is_admin
from localforge import features


class FastComputerUseTests(unittest.TestCase):
    def test_short_computer_command_stays_fast_and_gets_tool_budget(self):
        decision = classify("open notepad", tools_available=True)
        self.assertEqual(decision.mode, "fast")
        self.assertTrue(decision.action)
        self.assertTrue(decision.agent)
        self.assertEqual(decision.label, "FAST·ACT")

        decision = build_payload(
            decision, "qwen3-4b", base_max_tokens=1024,
            fast_cap=320, agent_max_tokens=1024,
        )
        self.assertEqual(decision.max_tokens, 1024)
        self.assertIn("computer-use", decision.note)

    def test_plain_short_prompt_keeps_the_tight_fast_cap(self):
        decision = classify("hello there", tools_available=True)
        self.assertEqual(decision.mode, "fast")
        self.assertFalse(decision.action)
        self.assertFalse(decision.agent)
        self.assertEqual(decision.label, "FAST")

        decision = build_payload(
            decision, "qwen3-4b", base_max_tokens=1024,
            fast_cap=320, agent_max_tokens=1024,
        )
        self.assertEqual(decision.max_tokens, 320)

    def test_fast_acting_off_promotes_computer_use_to_think(self):
        decision = classify(
            "open notepad", tools_available=True, fast_agent=False
        )
        self.assertEqual(decision.mode, "think")
        self.assertTrue(decision.agent)
        self.assertEqual(decision.label, "THINK·ACT")

    def test_no_tools_means_no_agent_turn(self):
        decision = classify("open notepad", tools_available=False)
        self.assertEqual(decision.mode, "fast")
        self.assertFalse(decision.agent)


class ReasoningControlTests(unittest.TestCase):
    def test_direct_answer_disables_reasoning_for_gemma_style_templates(self):
        decision = build_payload(
            classify("hello there"), "gemma-4-E2B-it-Q4_K_M.gguf",
            base_max_tokens=1024, fast_cap=320,
        )
        self.assertEqual(decision.mode, "fast")
        self.assertEqual(
            decision.payload.get("chat_template_kwargs"),
            {"enable_thinking": False},
        )
        self.assertEqual(decision.payload.get("_localforge_mode"), "fast")
        self.assertEqual(decision.payload.get("reasoning_budget_tokens"), 0)
        self.assertEqual(decision.directive, "")
        self.assertEqual(decision.max_tokens, 320)

    def test_fast_act_stays_direct_with_zero_reasoning_budget(self):
        decision = build_payload(
            classify("open notepad", mode="auto", tools_available=True,
                     fast_agent=True),
            "gemma-4-E2B-it", base_max_tokens=1024,
            fast_cap=320, agent_max_tokens=1024,
        )
        self.assertEqual(decision.mode, "fast")
        self.assertTrue(decision.agent)
        self.assertEqual(decision.label, "FAST\u00b7ACT")
        self.assertEqual(
            decision.payload.get("chat_template_kwargs"),
            {"enable_thinking": False},
        )
        self.assertEqual(decision.payload.get("reasoning_budget_tokens"), 0)
        self.assertEqual(decision.payload.get("_localforge_mode"), "fast")

    def test_think_act_enables_real_template_thinking_with_budget(self):
        decision = build_payload(
            classify("open notepad", mode="think", tools_available=True,
                     fast_agent=True),
            "gemma-4-E2B-it", base_max_tokens=1024,
            think_max_tokens=1536, think_budget_tokens=384,
        )
        self.assertEqual(decision.mode, "think")
        self.assertTrue(decision.agent)
        self.assertEqual(decision.label, "THINK\u00b7ACT")
        self.assertEqual(
            decision.payload.get("chat_template_kwargs"),
            {"enable_thinking": True},
        )
        self.assertEqual(decision.payload.get("reasoning_budget_tokens"), 384)
        self.assertEqual(decision.payload.get("_localforge_mode"), "think")
        self.assertEqual(decision.max_tokens, 1536)

    def test_direct_answer_disables_qwen3_thinking_and_uses_no_think(self):
        decision = build_payload(
            classify("hello there"), "Qwen3-4B-Q4_K_M.gguf",
            base_max_tokens=1024, fast_cap=320,
        )
        self.assertEqual(decision.mode, "fast")
        self.assertEqual(
            decision.payload.get("chat_template_kwargs"),
            {"enable_thinking": False},
        )
        self.assertEqual(decision.directive, "/no_think")
        self.assertTrue(decision.prompt.startswith("/no_think\n"))

    def test_think_mode_enables_gemma_template_without_marker_noise(self):
        decision = build_payload(
            classify("Explain why the sky is blue", mode="think"),
            "gemma-4-E2B-it-Q4_K_M.gguf",
            base_max_tokens=512, fast_cap=320,
            think_max_tokens=1536,
        )
        self.assertEqual(decision.mode, "think")
        self.assertEqual(
            decision.payload.get("chat_template_kwargs"),
            {"enable_thinking": True},
        )
        self.assertEqual(decision.payload.get("_localforge_mode"), "think")
        self.assertEqual(decision.payload.get("reasoning_budget_tokens"), 512)
        self.assertEqual(decision.directive, "")
        self.assertEqual(decision.max_tokens, 1536)
        self.assertEqual(system_hint(decision, "gemma-4-E2B-it"), "")

    def test_think_budget_tokens_controls_request_budget(self):
        capped = build_payload(
            classify("Solve this", mode="think"), "gemma-4-E2B-it",
            base_max_tokens=512, think_budget_tokens=256,
        )
        self.assertEqual(capped.payload.get("reasoning_budget_tokens"), 256)
        unlimited = build_payload(
            classify("Solve this", mode="think"), "gemma-4-E2B-it",
            base_max_tokens=512, think_budget_tokens=-1,
        )
        self.assertNotIn("reasoning_budget_tokens", unlimited.payload)
        self.assertEqual(
            unlimited.payload.get("chat_template_kwargs"),
            {"enable_thinking": True},
        )

    def test_think_mode_keeps_qwen3_marker_and_plain_model_hint(self):
        qwen = build_payload(
            classify("Solve this", mode="think"), "Qwen3-4B",
            base_max_tokens=512, think_max_tokens=1536,
        )
        self.assertEqual(qwen.directive, "/think")
        self.assertEqual(
            qwen.payload.get("chat_template_kwargs"),
            {"enable_thinking": True},
        )
        plain = build_payload(
            classify("Solve this", mode="think"), "qwen2.5-0.5b-instruct",
            base_max_tokens=512, think_max_tokens=1536,
        )
        # THINK always asks the template for thinking; templates without the
        # variable ignore it, plain instruct models still get the system hint.
        self.assertEqual(
            plain.payload.get("chat_template_kwargs"),
            {"enable_thinking": True},
        )
        self.assertEqual(plain.max_tokens, 1536)
        self.assertIn("step by step", system_hint(plain, "qwen2.5-0.5b-instruct"))

    def test_attachment_full_budget_stays_on_direct_path(self):
        decision = classify("Inspect these files", mode="fast")
        decision.full_budget = True
        decision = build_payload(
            decision, "gemma-4-E2B-it", base_max_tokens=512,
            fast_cap=320, agent_max_tokens=1024,
        )
        self.assertEqual(decision.mode, "fast")
        self.assertEqual(decision.max_tokens, 1024)
        self.assertEqual(
            decision.payload.get("chat_template_kwargs"),
            {"enable_thinking": False},
        )
        self.assertEqual(decision.payload.get("reasoning_budget_tokens"), 0)


@unittest.skipUnless(
    features.elevation_enabled(),
    "the retro edition has no Administrator mode",
)
class AdminToolTests(unittest.TestCase):
    def test_admin_mode_controls_the_shell_admin_spec(self):
        with TemporaryDirectory() as directory:
            tools = ToolRuntime(Path(directory), {}, admin=False)
            names = [spec["function"]["name"] for spec in tools.specs()]
            self.assertNotIn("shell_admin", names)
            self.assertIn("shell", names)
            self.assertIn("shell_admin", TOOL_NAMES)

            tools.set_admin(True)
            names = [spec["function"]["name"] for spec in tools.specs()]
            self.assertIn("shell_admin", names)

    def test_shell_admin_is_denied_when_admin_mode_is_off(self):
        with TemporaryDirectory() as directory:
            tools = ToolRuntime(Path(directory), {}, control="auto", admin=False)
            result = tools.execute("shell_admin", {"command": "whoami"})
            self.assertFalse(result.ok)
            self.assertTrue(result.denied)
            self.assertIn("administrator mode", result.output.lower())

    def test_shell_admin_validates_before_elevating(self):
        with TemporaryDirectory() as directory:
            tools = ToolRuntime(Path(directory), {}, control="auto", admin=True)
            result = tools.execute("shell_admin", {"command": ""})
            self.assertIn("empty command", result.output)

    def test_already_elevated_shell_admin_uses_the_normal_shell(self):
        with TemporaryDirectory() as directory:
            tools = ToolRuntime(Path(directory), {}, control="auto", admin=True)
            with patch("localforge.core.tools.is_admin", return_value=True):
                result = tools.execute(
                    "shell_admin", {"command": "Write-Output admin-ok"}
                )
            self.assertTrue(result.ok)
            self.assertIn("admin-ok", result.output)

    def test_is_admin_returns_a_bool(self):
        self.assertIsInstance(is_admin(), bool)


class AdminConfigTests(unittest.TestCase):
    def test_admin_and_fast_agent_defaults(self):
        with TemporaryDirectory() as directory:
            config = Config(path=Path(directory) / "config.json")
            self.assertFalse(config.get("agent_admin"))
            self.assertTrue(config.get("fast_agent"))
            self.assertEqual(config.get("agent_max_tokens"), 1024)
            self.assertEqual(config.get("think_max_tokens"), 1536)
            self.assertEqual(config.get("think_budget_tokens"), 512)
            self.assertEqual(config.get("tool_policy.shell_admin"), "ask")


if __name__ == "__main__":
    unittest.main()
