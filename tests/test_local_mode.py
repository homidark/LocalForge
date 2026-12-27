from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from localforge.cli import (
    CLI_HELP,
    _choose_engine,
    _chat,
    _control_command,
    _effort_command,
    TerminalUI,
    cli_engines,
)
from localforge.config import Config
from localforge.core.engines import EngineManager
from localforge.core.engine_types import ModelEntry
from localforge.core.tools import ToolRuntime
from localforge.ui.panels.chat import APP_ENGINE_LABELS, normalize_app_engine
from localforge import features


class CliConfig:
    def __init__(self):
        self.values = {
            "system_prompt": "",
            "routing": "auto",
            "fast_chars": 140,
            "think_chars": 260,
            "think_directive": "/think",
            "fast_directive": "/no_think",
            "max_tokens": 1024,
            "fast_max_tokens": 320,
        }

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value

    def sampling(self):
        return {"temperature": 0.7, "max_tokens": 1024}


class CliAgent:
    def __init__(self):
        self.calls = []

    def run(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        kwargs["on_event"]({"type": "delta", "text": "ready"})
        return {"ok": True, "text": "ready", "messages": messages}


class CliRuntime:
    name = "ollama"
    _engines = {}

    def __init__(self):
        self.started = []

    def list_models(self):
        return [ModelEntry(id="deepseek:latest", name="deepseek:latest", source="ollama")]

    def start(self, model, **_kwargs):
        self.started.append(model)


class LegacyAutoConfig:
    def get(self, key, default=None):
        return {"engine": "auto", "model_dir": ""}.get(key, default)

class AppEngineContext:
    def __init__(self, engine):
        self.runtime = type("Runtime", (), {})()
        self.runtime.name = engine
        self.runtime.label = APP_ENGINE_LABELS.get(engine, engine.upper())
        self.selected = []

    def select_engine(self, engine):
        self.selected.append(engine)
        self.runtime.name = engine
        self.runtime.label = APP_ENGINE_LABELS[engine]
        return True


class LocalModeTests(unittest.TestCase):
    def test_app_hides_legacy_engines_and_migrates_saved_selection(self):
        if features.cloud_enabled():
            self.assertEqual(list(APP_ENGINE_LABELS.values()), ["LOCALFORGE", "CLOUD"])
        else:
            self.assertEqual(list(APP_ENGINE_LABELS.values()), ["LOCALFORGE"])
        for hidden_engine in ("cmd", "ollama"):
            ctx = AppEngineContext(hidden_engine)
            self.assertEqual(normalize_app_engine(ctx), "localforge")
            self.assertEqual(ctx.selected, ["localforge"])

        cloud = AppEngineContext("cloud")
        if features.cloud_enabled():
            self.assertEqual(normalize_app_engine(cloud), "cloud")
            self.assertEqual(cloud.selected, [])
        else:
            # The retro edition has no cloud engine - the app falls back to
            # the local one.
            self.assertEqual(normalize_app_engine(cloud), "localforge")
            self.assertEqual(cloud.selected, ["localforge"])

    def test_first_run_tutorial_defaults_to_showing_and_persists_completion(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            config = Config(path=path)
            self.assertFalse(config.get("first_run_tutorial_completed"))
            config.set("first_run_tutorial_completed", True)
            self.assertTrue(Config(path=path).get("first_run_tutorial_completed"))

    def test_legacy_auto_engine_setting_starts_local(self):
        manager = EngineManager(config=LegacyAutoConfig())
        self.assertEqual(manager.name, "localforge")
        self.assertEqual(manager.label, "LOCALFORGE")

    def test_cli_falls_back_to_cmd_when_ollama_is_not_installed(self):
        self.assertEqual(cli_engines(False), ("cmd",))
        self.assertEqual(
            cli_engines(True),
            ("localforge", "ollama", "cmd"),
        )
        output = StringIO()
        with redirect_stdout(output):
            selected = _choose_engine(cli_engines(False), "localforge")
        self.assertEqual(selected, "cmd")
        self.assertIn("Ollama was not found", output.getvalue())

    def test_effort_command_persists_valid_router_modes_only(self):
        with TemporaryDirectory() as directory:
            config = Config(path=Path(directory) / "config.json")
            if not features.router_enabled():
                # The retro edition has no prompt router.
                self.assertIn(
                    "not part of this edition",
                    _effort_command(config, "think"),
                )
                self.assertEqual(config.get("routing"), "auto")
                return
            self.assertEqual(_effort_command(config, "think"), "Effort set to think.")
            self.assertEqual(config.get("routing"), "think")
            self.assertEqual(
                _effort_command(config, "fast"),
                "Effort set to fast.",
            )
            self.assertEqual(
                _effort_command(config, "invalid"),
                "Usage: /effort [auto|fast|think]",
            )
            self.assertEqual(config.get("routing"), "fast")

    def test_control_command_maps_full_to_auto_and_can_disable_tools(self):
        with TemporaryDirectory() as directory:
            tools = ToolRuntime(Path(directory), {}, control="ask")
            self.assertEqual(
                _control_command(tools, "full"),
                "Full tool access enabled for this CLI session.",
            )
            self.assertEqual(tools.control, "auto")
            self.assertEqual(
                _control_command(tools, "off"),
                "Tool access set to off for this CLI session.",
            )
            self.assertEqual(tools.control, "off")

    def test_cli_help_documents_slash_commands_and_full_control(self):
        self.assertIn("/help", CLI_HELP)
        self.assertIn("/control full", CLI_HELP)
        self.assertIn("/models", CLI_HELP)
        self.assertIn("/model [name]", CLI_HELP)
        if features.router_enabled():
            self.assertIn("/effort", CLI_HELP)
        else:
            self.assertNotIn("/effort", CLI_HELP)

    def test_terminal_theme_sanitizes_ansi_and_has_live_clock(self):
        self.assertEqual(TerminalUI.safe_text("hello\x1b[31mred\x1b[0m"), "hellored")
        self.assertRegex(TerminalUI.clock_text(), r"\d{2}:\d{2}:\d{2}")

    def test_chat_uses_agent_tools_and_handles_help_and_effort_commands(self):
        with TemporaryDirectory() as directory:
            config = CliConfig()
            tools = ToolRuntime(Path(directory), {}, control="ask")
            agent = CliAgent()
            output = StringIO()
            with patch("builtins.input", side_effect=[
                "/help",
                "/effort think",
                "Inspect the project",
                "/exit",
            ]), redirect_stdout(output):
                _chat(agent, config, tools, "test-model")

        self.assertIn("LocalForge terminal chat", output.getvalue())
        if features.router_enabled():
            self.assertEqual(config.get("routing"), "think")
        else:
            self.assertEqual(config.get("routing"), "auto")
        self.assertEqual(len(agent.calls), 1)
        messages, kwargs = agent.calls[0]
        self.assertTrue(kwargs["enable_tools"])
        self.assertIn("tool specifications", messages[0]["content"].lower())

    def test_chat_refreshes_and_switches_ollama_models(self):
        with TemporaryDirectory() as directory:
            config = CliConfig()
            tools = ToolRuntime(Path(directory), {}, control="ask")
            agent = CliAgent()
            runtime = CliRuntime()
            output = StringIO()
            with patch("builtins.input", side_effect=[
                "/models",
                "/model deepseek:latest",
                "/exit",
            ]), redirect_stdout(output):
                _chat(agent, config, tools, "old-model", runtime)

        self.assertIn("deepseek:latest", output.getvalue())
        self.assertEqual(runtime.started, ["deepseek:latest"])
        self.assertEqual(config.get("last_model_ollama"), "deepseek:latest")


if __name__ == "__main__":
    unittest.main()
