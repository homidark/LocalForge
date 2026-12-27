"""Interactive terminal chat entry point for the installed LocalForge command."""

from __future__ import annotations

import argparse
import ctypes
import datetime
import json
import os
import re
import shutil
import sys
import time
from typing import Sequence

from .config import Config
from .core.agent import Agent
from .core.engines import EngineManager
from .core.router import Decision, build_payload, classify, system_hint
from .core.tools import TOOL_SPECS, ToolRuntime
from .logbus import BUS
from . import features

_CLI_HELP_HEAD = """LocalForge terminal chat

Chat:
  Type a message and press Enter. The agent can use LocalForge's machine tools.
  Tool actions follow your saved per-tool policy; use /control full to allow
  all tools automatically for this CLI session (runs as your Windows account).
"""

_CLI_HELP_DANGER = """  /control danger also allows writes outside the workspace, including system
  folders. Use it only when you intend to hand over the machine.
"""

_CLI_HELP_ROUTER = """  /effort [auto|fast|think]
                        Show or change response effort (saved in settings)
"""

_CLI_HELP_TAIL = """
Commands:
  /help                 Show this guide
  /clear                Clear the conversation
  /control [ask|full|off]
                        Show or change tool access for this CLI session
  /models               Refresh and list models installed for this backend
  /model [name]         Switch to an installed model
  /think <message>      Force a thinking response
  /fast <message>       Force a quick response
  /exit                 Exit chat

Examples:
  /effort think
  /control full
  /think Compare these two implementations and explain the trade-offs.

The CLI uses the selected backend and installed model. CMD/llama-cli and
Ollama do not support native tool calls, so tool use there relies on the
model following the CLI's tool instructions.
"""


def _build_help() -> str:
    text = _CLI_HELP_HEAD
    if features.elevation_enabled():
        text += _CLI_HELP_DANGER
    text += "\nCommands:\n  /help                 Show this guide\n"
    text += "  /clear                Clear the conversation\n"
    if features.router_enabled():
        text += _CLI_HELP_ROUTER
    text += (
        "  /control [ask|full|off]\n"
        "                        Show or change tool access for this CLI session\n"
        "  /models               Refresh and list models installed for this backend\n"
        "  /model [name]         Switch to an installed model\n"
        "  /think <message>      Force a thinking response\n"
        "  /fast <message>       Force a quick response\n"
        "  /exit                 Exit chat\n"
    )
    text += (
        "\nExamples:\n  /control full\n"
        "  /think Compare these two implementations and explain the trade-offs.\n"
    )
    text += (
        "\nThe CLI uses the selected backend and installed model. CMD/llama-cli "
        "and\nOllama do not support native tool calls, so tool use there relies "
        "on the\nmodel following the CLI's tool instructions.\n"
    )
    return text


CLI_HELP = _build_help()

class TerminalUI:
    """Small ANSI terminal theme with a live date/time line."""

    _COLORS = {
        "cyan": "36",
        "blue": "34",
        "green": "32",
        "yellow": "33",
        "red": "31",
        "magenta": "35",
        "dim": "2",
        "white": "97",
    }

    def __init__(self) -> None:
        self.enabled = False
        try:
            if sys.stdout.isatty():
                self.enabled = self._enable_vt()
        except (AttributeError, OSError):
            pass

    @staticmethod
    def _enable_vt() -> bool:
        if os.name != "nt":
            return True
        try:
            import msvcrt

            kernel32 = ctypes.windll.kernel32
            handle = msvcrt.get_osfhandle(sys.stdout.fileno())
            mode = ctypes.c_uint()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                return False
            return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
        except (AttributeError, OSError, ValueError):
            return False

    def paint(self, text: str, color: str, *, bold: bool = False) -> str:
        if not self.enabled:
            return text
        codes = [self._COLORS[color]]
        if bold:
            codes.append("1")
        return f"\x1b[{';'.join(codes)}m{text}\x1b[0m"

    @staticmethod
    def safe_text(text: str) -> str:
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
        return "".join(
            char for char in text
            if char in "\n\t" or (char.isprintable() and char != "\r")
        )

    @staticmethod
    def clock_text() -> str:
        return datetime.datetime.now().astimezone().strftime(
            "%A, %B %d, %Y  %H:%M:%S %Z"
        )

    @staticmethod
    def rule() -> str:
        columns = shutil.get_terminal_size(fallback=(80, 24)).columns
        return "=" * max(27, min(columns, 78))

    def welcome(self, backend: str, model_name: str) -> None:
        if self.enabled:
            for frame in "|/-\\":
                sys.stdout.write(
                    "\r" + self.paint(f"[{frame}] LOCALFORGE", "cyan", bold=True)
                )
                sys.stdout.flush()
                time.sleep(0.06)
            sys.stdout.write("\r" + " " * 24 + "\r")
        print(self.paint("LocalForge terminal chat", "cyan", bold=True))
        print(self.paint(self.clock_text(), "dim"))
        print(f"Backend: {self.paint(backend.upper(), 'green', bold=True)}")
        print(f"Model:   {self.paint(model_name, 'blue', bold=True)}")
        print("Type a message to chat. Type /help for commands.")

    def chat_rule(self) -> None:
        print(self.paint(self.rule(), "cyan"))


def cli_engines(ollama_installed: bool) -> tuple[str, ...]:
    """Ollama users can choose a backend; otherwise CLI uses CMD only."""
    if not ollama_installed:
        return ("cmd",)
    return ("localforge", "ollama", "cmd")


def _choose_engine(available: tuple[str, ...], default: str) -> str:
    if len(available) == 1:
        print("Ollama was not found; using the CMD (llama.cpp CLI) backend.")
        return available[0]

    labels = {
        "localforge": "LocalForge (llama-server)",
        "ollama": "Ollama",
        "cmd": "CMD (llama.cpp CLI)",
    }
    default_index = available.index(default) + 1 if default in available else 1
    print("Choose a chat backend:")
    for index, name in enumerate(available, 1):
        print(f"  {index}. {labels[name]}")
    while True:
        answer = input(f"Backend [{default_index}] (q to quit): ").strip()
        if answer.lower() in ("q", "quit", "exit"):
            raise KeyboardInterrupt
        if not answer:
            return available[default_index - 1]
        if answer.isdigit() and 1 <= int(answer) <= len(available):
            return available[int(answer) - 1]
        print("Enter one of the listed numbers, or q to quit.")


def _choose_model(models, requested: str):
    if requested:
        for model in models:
            if requested in (model.id, model.name):
                return model
        raise RuntimeError(f"model '{requested}' is not installed for this backend")
    if not models:
        raise RuntimeError(
            "no models are installed. Install a GGUF model in LocalForge, "
            "or pull an Ollama model with `ollama pull <model>`."
        )
    if len(models) == 1:
        return models[0]
    print("Choose an installed model:")
    for index, model in enumerate(models, 1):
        size = f" ({model.size_gb:.1f} GB)" if model.size_gb > 0 else ""
        print(f"  {index}. {model.name}{size}")
    while True:
        answer = input("Model number (q to quit): ").strip()
        if answer.lower() in ("q", "quit", "exit"):
            raise KeyboardInterrupt
        if answer.isdigit() and 1 <= int(answer) <= len(models):
            return models[int(answer) - 1]
        print("Enter one of the listed numbers, or q to quit.")


def _effort_command(config: Config, value: str = "") -> str:
    if not features.router_enabled():
        return ("The prompt router is not part of this edition - every prompt "
                "goes out as typed.")
    if not value:
        current = str(config.get("routing") or "auto").lower()
        return f"Effort: {current} (auto, fast, think)"
    mode = value.lower()
    if mode not in ("auto", "fast", "think"):
        return "Usage: /effort [auto|fast|think]"
    config.set("routing", mode)
    return f"Effort set to {mode}."


def _control_command(tools: ToolRuntime, value: str = "") -> str:
    current = {"auto": "full", "danger": "danger"}.get(tools.control, tools.control)
    modes = ["ask", "full", "danger", "off"] if features.elevation_enabled() \
        else ["ask", "full", "off"]
    usage = "Usage: /control [" + "|".join(modes) + "]"
    if not value:
        return f"Tool access: {current} ({', '.join(modes)})"
    mode = value.lower()
    if mode in ("danger", "dangerous"):
        mode = "danger"
    if mode not in modes:
        return usage
    target = "auto" if mode == "full" else mode
    tools.set_control(target)
    if mode == "full":
        return "Full tool access enabled for this CLI session."
    if mode == "danger":
        return (
            "DANGEROUS! tool access enabled - writes outside the workspace are "
            "allowed for this CLI session."
        )
    return f"Tool access set to {mode} for this CLI session."


def _approve_tool(name: str, args: dict) -> bool:
    print(f"\nTool approval requested: {name}")
    print(json.dumps(args, ensure_ascii=False, indent=2))
    while True:
        try:
            answer = input("Allow this tool call? [y/N]: ").strip().lower()
        except EOFError:
            return False
        if answer in ("y", "yes"):
            return True
        if answer in ("", "n", "no"):
            return False
        print("Enter y or n.")


def _tool_instructions(tools: ToolRuntime | None = None) -> str:
    catalog = json.dumps(
        tools.specs() if tools is not None else TOOL_SPECS,
        ensure_ascii=False,
    )
    admin = ""
    danger = " write_file is limited to the agent workspace."
    if features.elevation_enabled():
        admin = (
            " Administrator mode is ON: use shell_admin for elevated commands."
            if tools is not None and tools.admin else
            " Administrator mode is off: shell_admin is unavailable."
        )
        danger = (
            " DANGEROUS! mode is ON: write_file may target any path, including "
            "system folders (protected paths still need Administrator mode)."
            if tools is not None and tools.danger else
            " write_file is limited to the agent workspace."
        )
    return (
        "You are LocalForge's terminal agent. Use tools for actions on this "
        "computer; never claim an action happened unless the tool result confirms it. "
        "Start GUI apps with Start-Process so the terminal does not wait for them."
        + admin + danger + " Available tool specifications (JSON): " + catalog + "\n"
        "If the backend cannot make native tool calls, request one tool by replying "
        "with exactly one fenced JSON object in this form: "
        '```json\n{"tool":"tool_name","arguments":{"parameter":"value"}}\n```'
    )


def _chat(
    agent: Agent,
    config: Config,
    tools: ToolRuntime,
    model_name: str,
    runtime: EngineManager | None = None,
) -> None:
    system_prompt = str(config.get("system_prompt") or "")
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "system", "content": _tool_instructions(tools)})
    ui = TerminalUI()
    backend = runtime.name if runtime else "localforge"
    ui.welcome(backend, model_name)

    while True:
        try:
            ui.chat_rule()
            print(ui.paint(ui.clock_text(), "dim"))
            prompt = input(ui.paint("You> ", "cyan", bold=True)).strip()
        except EOFError:
            break
        if not prompt:
            continue
        command, _, value = prompt.partition(" ")
        command = command.lower()
        value = value.strip()
        if command in ("/exit", "/quit", "exit", "quit"):
            break
        if command == "/help":
            print(CLI_HELP)
            continue
        if command == "/clear":
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "system", "content": _tool_instructions(tools)})
            print("Conversation cleared.")
            continue
        if command == "/effort":
            print(_effort_command(config, value))
            continue
        if command == "/control":
            print(_control_command(tools, value))
            continue
        if command in ("/models", "/model"):
            if runtime is None:
                print(ui.paint("Model switching is unavailable in this session.", "yellow"))
                continue
            try:
                if runtime.name == "ollama":
                    ollama = getattr(runtime, "_engines", {}).get("ollama")
                    if ollama is not None:
                        ollama.ensure_service()
                models = runtime.list_models()
                if command == "/models":
                    if not models:
                        print("No models are currently installed for this backend.")
                    else:
                        print(f"Installed {runtime.name} models:")
                        for item in models:
                            size = f"  [{item.size_gb:.1f} GB]" if item.size_gb else ""
                            marker = "  (current)" if item.name == model_name else ""
                            print(f"  {item.name}{size}{marker}")
                    continue
                model = _choose_model(models, value)
                runtime.start(
                    model.id,
                    backend=config.get("backend") or "cpu",
                    ctx=int(config.get("ctx", 4096)),
                    threads=int(config.get("threads", 8)),
                    ngl=int(config.get("ngl", 0)),
                    port=int(config.get("port", 8731)),
                )
                model_name = model.name
                key = "last_model" if runtime.name == "localforge" else f"last_model_{runtime.name}"
                config.set(key, model.id)
                print(f"Now using {runtime.name}: {model_name}")
            except Exception as exc:
                print(
                    ui.paint(f"Could not switch model: {exc}", "red"),
                    file=sys.stderr,
                )
            continue
        if prompt.startswith("/") and command not in (
            "/think", "/thinking", "/deep", "/reason",
            "/fast", "/quick", "/nothink", "/no_think",
        ):
            print(f"Unknown command: {command}. Type /help for a list.")
            continue

        if features.router_enabled():
            decision = classify(
                prompt,
                mode=str(config.get("routing") or "auto"),
                fast_chars=int(config.get("fast_chars", 140)),
                think_chars=int(config.get("think_chars", 260)),
                tools_available=tools.control != "off",
                fast_agent=bool(config.get("fast_agent", True)),
            )
            decision = build_payload(
                decision,
                model_name,
                int(config.get("max_tokens", 1024)),
                int(config.get("fast_max_tokens", 320)),
                str(config.get("think_directive") or "/think"),
                str(config.get("fast_directive") or "/no_think"),
                int(config.get("agent_max_tokens", 1024)),
                int(config.get("think_max_tokens", 1536)),
                int(config.get("think_budget_tokens", 512)),
            )
        else:
            # One plain path: the prompt goes out as typed, with the full
            # token budget and no /think or /no_think marker.
            decision = Decision(
                mode="think",
                reason="retro build - single request path",
                body=prompt,
                prompt=prompt,
                max_tokens=int(config.get("max_tokens", 1024)),
            )
        turn_messages = list(messages)
        hint = system_hint(decision, model_name) if features.router_enabled() else ""
        hint_index = len(turn_messages) if hint else None
        if hint:
            turn_messages.append({"role": "system", "content": hint})
        turn_messages.append({"role": "user", "content": decision.prompt})
        ui.chat_rule()
        print(
            ui.paint(f"LocalForge [{decision.label}]> ", "green", bold=True),
            end="",
            flush=True,
        )

        def on_event(event: dict) -> None:
            kind = event.get("type")
            if kind == "delta":
                text = ui.safe_text(str(event.get("text") or ""))
                print(ui.paint(text, "white"), end="", flush=True)
            elif kind == "tool_call":
                print(
                    f"\n{ui.paint('[tool call]', 'magenta', bold=True)} "
                    f"{ui.safe_text(str(event.get('name') or ''))}: "
                    f"{ui.safe_text(json.dumps(event.get('args') or {}, ensure_ascii=False))}"
                )
            elif kind == "tool_result":
                status = "ok" if event.get("ok") else "blocked/error"
                print(
                    f"{ui.paint(f'[tool {status}]', 'magenta')} "
                    f"{ui.safe_text(str(event.get('name') or ''))}: "
                    f"{ui.safe_text(str(event.get('output') or ''))}"
                )
            elif kind == "error":
                error = ui.safe_text(str(event.get("error") or ""))
                print(
                    f"\n{ui.paint('[agent error]', 'red', bold=True)} {error}",
                    file=sys.stderr,
                )

        try:
            result = agent.run(
                turn_messages,
                sampling=config.sampling() | {"max_tokens": decision.max_tokens},
                enable_tools=True,
                extra=decision.payload,
                on_event=on_event,
            )
        except Exception as exc:
            print(
                f"\n{ui.paint(f'LocalForge CLI error: {exc}', 'red')}",
                file=sys.stderr,
            )
            continue
        print()
        ui.chat_rule()
        messages = result.get("messages", turn_messages)
        if hint_index is not None and len(messages) > hint_index:
            if messages[hint_index].get("role") == "system":
                messages.pop(hint_index)
        answer = str(result.get("text") or "")
        if answer:
            messages.append({"role": "assistant", "content": answer})


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="localforge",
        description="LocalForge interactive terminal chat",
    )
    parser.add_argument(
        "--engine",
        choices=("localforge", "ollama", "cmd"),
        help="select a backend without the interactive backend menu",
    )
    parser.add_argument("--model", help="use this installed model name or path")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args(argv)
    if args.version:
        from . import DISPLAY_NAME, VERSION_LABEL
        print(f"{DISPLAY_NAME} {VERSION_LABEL}")
        return 0

    config = Config()
    runtime = EngineManager(log=BUS, config=config)
    ollama = getattr(runtime, "_engines", {}).get("ollama")
    ollama_installed = bool(ollama and ollama.is_installed())
    available = cli_engines(ollama_installed)

    try:
        if args.engine:
            engine = args.engine
            if engine == "ollama" and not ollama_installed:
                print("Ollama was not found; falling back to CMD (llama.cpp CLI).")
                engine = "cmd"
        else:
            default = str(config.get("cli_engine") or "localforge").lower()
            engine = _choose_engine(available, default)
        if engine not in available:
            print("Ollama was not found; falling back to CMD (llama.cpp CLI).")
            engine = available[0]

        if engine == "ollama":
            ollama.ensure_service()
        if not runtime.select(engine, persist=False):
            raise RuntimeError(f"the {engine} backend is unavailable")

        models = runtime.list_models()
        model = _choose_model(models, args.model)
        runtime.start(
            model.id,
            backend=config.get("backend") or "cpu",
            ctx=int(config.get("ctx", 4096)),
            threads=int(config.get("threads", 8)),
            ngl=int(config.get("ngl", 0)),
            port=int(config.get("port", 8731)),
        )
        config.set(
            "last_model" if engine == "localforge" else f"last_model_{engine}",
            model.id,
        )
        config.set("cli_engine", engine)
        tool_runtime = ToolRuntime(
            workspace=config.workspace,
            policy=config.get("tool_policy") or {},
            log=BUS,
            approver=_approve_tool,
            control=str(config.get("agent_control") or "ask"),
            admin=bool(config.get("agent_admin", False)),
        )
        agent = Agent(runtime=runtime, tools=tool_runtime, log=BUS)
        print(f"Backend: {engine}  |  Model: {model.name}")
        _chat(agent, config, tool_runtime, model.name, runtime)
        return 0
    except KeyboardInterrupt:
        print("\nExiting LocalForge CLI.")
        return 0
    except Exception as exc:
        print(f"LocalForge CLI error: {exc}", file=sys.stderr)
        return 1
    finally:
        runtime.stop()
