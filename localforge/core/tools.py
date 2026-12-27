"""Machine-control tools exposed to the agent.

The agent acts through the shell, the filesystem, the process table and HTTP -
the same primitives a human uses from a terminal - and, on Windows, through the
screen itself (mouse, keyboard, windows, clipboard).

Every mutating call passes through a policy gate with two levels:
  * a global master switch: off / ask / auto
  * a per-tool override:    auto / ask / deny
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import psutil
import requests

from .. import features
from ..logbus import LogBus

MAX_OUTPUT = 12_000

# Tools that only exist in the full edition. The retro edition keeps the
# shell / file / HTTP tools and drops the screen control set.
SCREEN_TOOL_NAMES = (
    "screen_info",
    "screen_list_windows",
    "screen_focus_window",
    "screen_move_window",
    "screen_screenshot",
    "screen_mouse",
    "screen_keyboard",
    "screen_clipboard",
)


def tool_enabled(name: str) -> bool:
    """True when the running edition exposes this tool to the agent."""
    if name in SCREEN_TOOL_NAMES and not features.screen_tools_enabled():
        return False
    if name == "shell_admin" and not features.elevation_enabled():
        return False
    return True


def _truncate(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def is_admin() -> bool:
    """True when this process already has administrator rights."""
    if os.name != "nt":
        try:
            return os.geteuid() == 0  # type: ignore[attr-defined]
        except AttributeError:
            return False
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def restart_as_admin() -> bool:
    """Relaunch LocalForge elevated. Returns True when UAC accepted the launch."""
    if os.name != "nt" or is_admin():
        return False
    try:
        import ctypes

        if getattr(sys, "frozen", False):
            exe = sys.executable
            args = subprocess.list2cmdline(sys.argv[1:])
        else:
            exe = sys.executable
            script = os.path.abspath(sys.argv[0])
            args = subprocess.list2cmdline([script, *sys.argv[1:]])
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, args, os.getcwd(), 1
        )
        return int(result) > 32
    except Exception:
        return False


def _ps_quote(value: object) -> str:
    """Escape a value for a single-quoted PowerShell string."""
    return str(value).replace("'", "''")


def _powershell() -> str:
    """Locate PowerShell even when the app's PATH is unusually small."""
    for candidate in ("powershell", "pwsh"):
        found = shutil.which(candidate)
        if found:
            return found
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    fallback = (
        Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0"
        / "powershell.exe"
    )
    return str(fallback) if fallback.exists() else "powershell"


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": (
                "Run a PowerShell command on this Windows machine and return stdout+stderr. "
                "Use for inspecting or changing system state (files, services, processes, "
                "git, builds). Prefer specific read-only commands over destructive ones."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command line"},
                    "cwd": {"type": "string", "description": "Working directory (optional)"},
                    "timeout": {"type": "integer", "description": "Seconds, default 60, max 600"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell_admin",
            "description": (
                "Run an elevated PowerShell command as Administrator. Only available "
                "when Administrator mode is enabled in Settings; Windows shows a UAC "
                "prompt. Use for services, registry, system folders and other tasks "
                "that a standard shell cannot change."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command line"},
                    "cwd": {"type": "string", "description": "Working directory (optional)"},
                    "timeout": {"type": "integer", "description": "Seconds, default 120, max 600"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file and return its contents (truncated if huge).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "max_bytes": {"type": "integer", "description": "default 65536"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Create or overwrite a text file. Creates parent directories. "
                "Writes outside the agent workspace are only allowed when "
                "computer control is set to DANGEROUS!."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "append": {"type": "boolean", "description": "Append instead of overwrite"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List directory entries with sizes and types.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "system_info",
            "description": "Return CPU, memory, disk, GPU and top-process snapshot as JSON.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "http_get",
            "description": "Fetch a URL and return the body as text (truncated).",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "timeout": {"type": "integer"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "python_eval",
            "description": "Execute a short Python snippet in the local interpreter (isolated process).",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "timeout": {"type": "integer", "description": "default 60"},
                },
                "required": ["code"],
            },
        },
    },
    # ------------------------------------------------------------ screen + input
    {
        "type": "function",
        "function": {
            "name": "screen_info",
            "description": (
                "Return the desktop geometry: screen resolution, cursor position and "
                "whether an interactive desktop is available."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_list_windows",
            "description": (
                "List the visible top-level windows with their handles, process ids "
                "and titles. Use it to find the window you want to drive."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_focus_window",
            "description": "Bring the window whose title contains the given text to the front.",
            "parameters": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_move_window",
            "description": "Move and optionally resize the window whose title contains the given text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "width": {"type": "integer"},
                    "height": {"type": "integer"},
                },
                "required": ["title", "x", "y"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_screenshot",
            "description": (
                "Capture the screen (or a region) and save it as a PNG, returning the "
                "file path and pixel size. The file can then be read with read_file."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "optional output file"},
                    "region": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "optional [x, y, width, height]",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_mouse",
            "description": (
                "Control the mouse: move it, click, drag or scroll. Use action=move with "
                "x/y, action=click with optional x/y and button, action=drag with "
                "x1/y1/x2/y2, or action=scroll with amount (positive = up)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["move", "click", "drag", "scroll"],
                    },
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "x1": {"type": "integer"},
                    "y1": {"type": "integer"},
                    "x2": {"type": "integer"},
                    "y2": {"type": "integer"},
                    "button": {
                        "type": "string",
                        "enum": ["left", "right", "middle"],
                    },
                    "clicks": {"type": "integer"},
                    "amount": {"type": "integer"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_keyboard",
            "description": (
                "Send keystrokes to the focused window. Use action=type with text, or "
                "action=press with keys such as 'ctrl+c', 'alt+tab', 'enter', 'esc'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["type", "press"]},
                    "text": {"type": "string"},
                    "keys": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_clipboard",
            "description": "Read the clipboard (action=get) or replace its text (action=set).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["get", "set"]},
                    "text": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
]

ALL_TOOL_SPECS = TOOL_SPECS
TOOL_SPECS = [
    spec for spec in ALL_TOOL_SPECS
    if tool_enabled(spec["function"]["name"])
]
TOOL_NAMES = [t["function"]["name"] for t in TOOL_SPECS]


@dataclass
class ToolResult:
    name: str
    ok: bool
    output: str
    elapsed_s: float
    denied: bool = False


class ToolRuntime:
    def __init__(
        self,
        workspace: Path,
        policy: dict[str, str],
        log: LogBus | None = None,
        approver: Callable[[str, dict], bool] | None = None,
        control: str = "ask",
        admin: bool = False,
    ) -> None:
        self.workspace = Path(workspace)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.policy = policy
        self.log = log or LogBus()
        self.approver = approver
        # Global master: "off" | "ask" | "auto".
        self.control = (control or "ask").lower()
        # Administrator mode exposes shell_admin (elevated commands).
        self.admin = bool(admin) and features.elevation_enabled()
        self._screen = None

    # --------------------------------------------------------------- control
    def set_control(self, mode: str) -> None:
        """Set the global master switch: off / ask / auto / danger."""
        mode = (mode or "ask").lower()
        if mode not in ("off", "ask", "auto", "danger"):
            mode = "ask"
        if mode == "danger" and not features.elevation_enabled():
            # The retro edition has no unrestricted-write mode.
            mode = "auto"
        self.control = mode
        self.log.info("agent", f"control mode: {mode}")

    @property
    def danger(self) -> bool:
        return self.control == "danger" and features.elevation_enabled()

    def set_admin(self, enabled: bool) -> None:
        """Enable or disable elevated (Administrator) tool access."""
        if enabled and not features.elevation_enabled():
            enabled = False
        self.admin = bool(enabled)
        self.log.info("agent", f"administrator mode: {'on' if self.admin else 'off'}")

    def specs(self) -> list[dict[str, Any]]:
        """Tool schemas advertised to the model.

        shell_admin is only listed when Administrator mode is on, so a standard
        run never tempts the model into a tool it cannot use.
        """
        if self.admin:
            return TOOL_SPECS
        return [
            spec for spec in TOOL_SPECS
            if spec["function"]["name"] != "shell_admin"
        ]

    def screen(self):
        """Lazily create the screen-control helper (Windows only)."""
        if not features.screen_tools_enabled():
            raise RuntimeError("screen control is not part of this edition")
        if self._screen is None:
            from .screen import ScreenControl, is_supported

            if not is_supported():
                raise RuntimeError("screen control is only available on Windows")
            self._screen = ScreenControl(workspace=self.workspace)
        return self._screen

    # ------------------------------------------------------------------ gate
    def _gate(self, name: str, args: dict) -> bool:
        """Resolve the effective policy for one tool.

        The global master switch decides everything:

          off  -> the agent may not touch the machine at all (kill switch)
          ask  -> the per-tool policy decides:
                    auto -> run silently
                    ask  -> raise a modal approval
                    deny -> blocked
          auto -> FULL ACCESS: every tool runs automatically, no approvals and
                  no per-tool restrictions
          danger -> FULL ACCESS plus unrestricted file writes outside the
                  workspace, including system folders (elevated when possible)

        Per-tool settings only steer the "ask" mode. Turning the master to
        full access hands the machine over to the agent.
        """
        if self.control == "off":
            return False
        if self.control in ("auto", "danger"):
            return True
        mode = (self.policy.get(name) or "ask").lower()
        if mode == "deny":
            return False
        if mode == "auto":
            return True
        if self.approver is None:
            return False
        return bool(self.approver(name, args))

    # --------------------------------------------------------------- sandbox
    def _resolve_path(self, raw: str) -> Path:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = self.workspace / path
        try:
            return path.resolve()
        except OSError:
            return path

    def _inside(self, path: Path, root: Path | None = None) -> bool:
        root = (root or self.workspace).resolve()
        try:
            return os.path.commonpath(
                [os.path.normcase(str(path)), os.path.normcase(str(root))]
            ) == os.path.normcase(str(root))
        except ValueError:
            return False

    def _write_allowed(self, path: Path) -> bool:
        """Writes stay inside the workspace unless DANGEROUS! is active."""
        return self.danger or self._inside(path)

    def _write_text(self, path: Path, content: str, append: bool) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with open(path, mode, encoding="utf-8", newline="\n") as fh:
            fh.write(content)

    def _elevated_write(self, path: Path, content: str, append: bool) -> str:
        """Write a file through an elevated helper (DANGEROUS! + admin)."""
        if os.name != "nt":
            return "error: elevated file writes are only available on Windows"
        ps = _powershell()
        with tempfile.TemporaryDirectory(prefix="localforge-write-") as tmp:
            root = Path(tmp)
            payload = root / "payload.txt"
            result = root / "result.txt"
            script = root / "write.ps1"
            payload.write_text(content, encoding="utf-8-sig")
            script.write_text(
                "$ErrorActionPreference = 'Stop'\n"
                f"$src = '{_ps_quote(payload)}'\n"
                f"$dst = '{_ps_quote(path)}'\n"
                f"$append = ${'true' if append else 'false'}\n"
                f"$log = '{_ps_quote(result)}'\n"
                "try {\n"
                "    $text = Get-Content -LiteralPath $src -Raw -Encoding UTF8\n"
                "    $dir = Split-Path -Parent $dst\n"
                "    if ($dir -and -not (Test-Path -LiteralPath $dir)) {\n"
                "        New-Item -ItemType Directory -Force -Path $dir | Out-Null\n"
                "    }\n"
                "    if ($append -and (Test-Path -LiteralPath $dst)) {\n"
                "        Add-Content -LiteralPath $dst -Value $text -Encoding UTF8 "
                "-NoNewline\n"
                "    } else {\n"
                "        Set-Content -LiteralPath $dst -Value $text -Encoding UTF8 "
                "-NoNewline\n"
                "    }\n"
                "    'OK' | Out-File -FilePath $log -Encoding utf8\n"
                "    exit 0\n"
                "} catch {\n"
                "    $_ | Out-String | Out-File -FilePath $log -Encoding utf8\n"
                "    exit 1\n"
                "}\n",
                encoding="utf-8-sig",
            )
            launch = (
                f"$p = Start-Process -FilePath '{_ps_quote(ps)}' -Verb RunAs -Wait "
                "-WindowStyle Hidden "
                f"-ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy',"
                f"'Bypass','-File','{_ps_quote(script)}' -PassThru; "
                "exit $p.ExitCode"
            )
            try:
                proc = subprocess.run(
                    [
                        ps, "-NoProfile", "-NonInteractive",
                        "-ExecutionPolicy", "Bypass", "-Command", launch,
                    ],
                    timeout=180,
                    creationflags=_no_window(),
                )
            except subprocess.TimeoutExpired:
                return "error: elevated write timed out (UAC prompt ignored?)"
            detail = ""
            if result.exists():
                detail = result.read_text(
                    encoding="utf-8-sig", errors="replace"
                ).strip()
            if proc.returncode:
                return (
                    "error: elevated write failed"
                    + (f": {detail}" if detail else "")
                )
            return f"wrote {len(content)} chars to {path} (elevated)"

    def _danger_write(self, path: Path, content: str, append: bool) -> str:
        try:
            self._write_text(path, content, append)
            return f"wrote {len(content)} chars to {path}"
        except PermissionError as exc:
            if self.admin:
                return self._elevated_write(path, content, append)
            return (
                f"error: permission denied for {path} ({exc}). "
                "DANGEROUS! is active but this path needs administrator rights: "
                "enable Administrator mode in Settings → Agent, or use "
                "Runtime → Restart as administrator."
            )
        except OSError as exc:
            return f"error: could not write {path}: {exc}"

    def execute(self, name: str, args: dict) -> ToolResult:
        started = time.time()
        if name not in TOOL_NAMES:
            return ToolResult(name, False, f"unknown tool '{name}'", 0.0)
        if name == "shell_admin" and not self.admin:
            self.log.warn("agent", "shell_admin blocked: administrator mode is off")
            return ToolResult(
                name, False,
                "administrator mode is off - enable it in Settings → Agent",
                0.0, denied=True,
            )
        if not self._gate(name, args):
            self.log.warn("agent", f"tool '{name}' denied by policy")
            return ToolResult(name, False, "DENIED by user or policy", 0.0, denied=True)

        try:
            fn = getattr(self, f"_tool_{name}")
            output = fn(args or {})
            ok = True
        except Exception as exc:
            output = f"{type(exc).__name__}: {exc}"
            ok = False
        elapsed = time.time() - started
        self.log.emit(
            "INFO" if ok else "ERROR",
            "agent",
            f"{name}({_brief(args)}) -> {'ok' if ok else 'error'} in {elapsed:.2f}s",
        )
        return ToolResult(name, ok, _truncate(str(output)), elapsed)

    # ---------------------------------------------------------------- tools
    def _tool_shell(self, args: dict) -> str:
        command = str(args.get("command") or "").strip()
        if not command:
            return "error: empty command"
        timeout = min(int(args.get("timeout") or 30), 120)
        cwd = args.get("cwd") or str(self.workspace)
        exe = _powershell()
        # Temp files instead of pipes: a GUI app started by the command inherits
        # the pipe handles and would keep them open forever, hanging the agent.
        try:
            with tempfile.TemporaryFile() as out_fh, tempfile.TemporaryFile() as err_fh:
                proc = subprocess.run(
                    [exe, "-NoProfile", "-NonInteractive", "-Command", command],
                    cwd=cwd,
                    stdout=out_fh,
                    stderr=err_fh,
                    timeout=timeout,
                    creationflags=_no_window(),
                )
                out_fh.seek(0)
                err_fh.seek(0)
                stdout = out_fh.read().decode("utf-8", "replace")
                stderr = err_fh.read().decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            return (
                f"[timeout after {timeout}s] the command did not finish.\n"
                "GUI apps block the shell until they are closed - start them with "
                "Start-Process (for example: Start-Process notepad) so the "
                "command returns immediately."
            )
        parts = []
        if stdout:
            parts.append(stdout.rstrip())
        if stderr:
            parts.append("[stderr]\n" + stderr.rstrip())
        parts.append(f"[exit {proc.returncode}]")
        return "\n".join(parts)

    def _tool_shell_admin(self, args: dict) -> str:
        """Run a command elevated, capturing output through temp files.

        Start-Process -Verb RunAs cannot redirect its child's streams directly,
        so a tiny wrapper writes stdout+stderr to a file that we read back.
        """
        if not self.admin:
            return "error: administrator mode is off"
        command = str(args.get("command") or "").strip()
        if not command:
            return "error: empty command"
        timeout = min(int(args.get("timeout") or 120), 600)
        cwd = str(args.get("cwd") or self.workspace)
        if is_admin():
            # Already elevated: the normal shell inherits administrator rights.
            return self._tool_shell({**args, "timeout": timeout})
        if os.name != "nt":
            return "error: elevated shell is only available on Windows"

        ps = _powershell()
        with tempfile.TemporaryDirectory(prefix="localforge-admin-") as tmp:
            root = Path(tmp)
            cmd_path = root / "command.ps1"
            out_path = root / "output.txt"
            wrapper = root / "run.ps1"
            cmd_path.write_text(command, encoding="utf-8-sig")
            wrapper.write_text(
                "$ErrorActionPreference = 'Continue'\n"
                f"$out = '{_ps_quote(out_path)}'\n"
                f"$cmd = '{_ps_quote(cmd_path)}'\n"
                "$code = 0\n"
                "try {\n"
                "    & $cmd *>&1 | Out-File -FilePath $out -Encoding utf8\n"
                "    if ($LASTEXITCODE -ne $null) { $code = $LASTEXITCODE }\n"
                "    elseif (-not $?) { $code = 1 }\n"
                "} catch {\n"
                "    $_ | Out-String | Out-File -FilePath $out -Encoding utf8 -Append\n"
                "    $code = 1\n"
                "}\n"
                "\"[exit $code]\" | Out-File -FilePath $out -Encoding utf8 -Append\n"
                "exit $code\n",
                encoding="utf-8-sig",
            )
            launch = (
                f"$p = Start-Process -FilePath '{_ps_quote(ps)}' -Verb RunAs -Wait "
                f"-WindowStyle Hidden -WorkingDirectory '{_ps_quote(cwd)}' "
                f"-ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy',"
                f"'Bypass','-File','{_ps_quote(wrapper)}' -PassThru; "
                "exit $p.ExitCode"
            )
            try:
                proc = subprocess.run(
                    [
                        ps, "-NoProfile", "-NonInteractive",
                        "-ExecutionPolicy", "Bypass", "-Command", launch,
                    ],
                    timeout=timeout,
                    creationflags=_no_window(),
                )
            except subprocess.TimeoutExpired:
                return f"[timeout after {timeout}s] elevated command did not finish"

            output = ""
            if out_path.exists():
                output = out_path.read_text(
                    encoding="utf-8-sig", errors="replace"
                ).rstrip()
            if not output:
                output = "[no output]"
            if proc.returncode:
                output += f"\n[elevation exit {proc.returncode}]"
            return output

    def _tool_read_file(self, args: dict) -> str:
        raw = str(args.get("path") or "")
        if not raw:
            return "error: empty path"
        path = self._resolve_path(raw)
        limit = min(int(args.get("max_bytes") or 65536), 2_000_000)
        data = path.read_bytes()[:limit]
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("utf-8", errors="replace") + "\n[binary-safe decode]"

    def _tool_write_file(self, args: dict) -> str:
        raw = str(args.get("path") or "")
        if not raw:
            return "error: empty path"
        path = self._resolve_path(raw)
        if not self._write_allowed(path):
            return (
                f"error: write blocked - {path} is outside the agent workspace. "
                "Switch computer control to DANGEROUS! to write system files."
            )
        content = str(args.get("content") or "")
        append = bool(args.get("append"))
        if self.danger:
            return self._danger_write(path, content, append)
        try:
            self._write_text(path, content, append)
        except OSError as exc:
            return f"error: could not write {path}: {exc}"
        return f"wrote {len(content)} chars to {path}"

    def _tool_list_dir(self, args: dict) -> str:
        raw = str(args.get("path") or ".")
        path = self._resolve_path(raw)
        rows = []
        for entry in sorted(path.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            try:
                size = entry.stat().st_size
            except OSError:
                size = 0
            kind = "dir " if entry.is_dir() else "file"
            rows.append(f"{kind} {size:>12,}  {entry.name}")
        return f"{path}\n" + ("\n".join(rows) if rows else "(empty)")

    def _tool_system_info(self, _args: dict) -> str:
        mem = psutil.virtual_memory()
        procs = []
        for p in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            try:
                info = p.info
                procs.append({
                    "pid": info["pid"],
                    "name": info["name"],
                    "rss_mb": round((info["memory_info"].rss if info["memory_info"] else 0) / 1e6, 1),
                    "cpu": info.get("cpu_percent") or 0.0,
                })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        procs.sort(key=lambda x: x["rss_mb"], reverse=True)
        payload = {
            "os": f"{os.name} {os.release()}",
            "cpu": {
                "logical": psutil.cpu_count(logical=True),
                "physical": psutil.cpu_count(logical=False),
                "percent": psutil.cpu_percent(interval=0.15),
            },
            "memory": {
                "total_gb": round(mem.total / 1e9, 2),
                "available_gb": round(mem.available / 1e9, 2),
                "percent": mem.percent,
            },
            "disk": _disk_snapshot(),
            "top_processes": procs[:12],
        }
        return json.dumps(payload, indent=2)

    def _tool_http_get(self, args: dict) -> str:
        url = str(args.get("url") or "")
        if not url.startswith(("http://", "https://")):
            return "error: only http(s) URLs are allowed"
        timeout = min(int(args.get("timeout") or 20), 120)
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "LocalForge/1.0"})
        body = resp.text[:MAX_OUTPUT]
        return f"HTTP {resp.status_code}\n{body}"

    def _tool_python_eval(self, args: dict) -> str:
        code = str(args.get("code") or "")
        if not code.strip():
            return "error: empty code"
        timeout = min(int(args.get("timeout") or 60), 300)
        try:
            with tempfile.TemporaryFile() as out_fh, tempfile.TemporaryFile() as err_fh:
                proc = subprocess.run(
                    [os.sys.executable, "-c", code],
                    stdout=out_fh,
                    stderr=err_fh,
                    timeout=timeout,
                    cwd=str(self.workspace),
                    creationflags=_no_window(),
                )
                out_fh.seek(0)
                err_fh.seek(0)
                out = out_fh.read().decode("utf-8", "replace")
                err = err_fh.read().decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            return f"[timeout after {timeout}s]"
        text = out + (("\n[stderr]\n" + err) if err else "")
        return text.rstrip() + f"\n[exit {proc.returncode}]"

    # -------------------------------------------------------- screen + input
    def _tool_screen_info(self, _args: dict) -> str:
        screen = self.screen()
        width, height = screen.screen_size()
        cx, cy = screen.cursor_position()
        return json.dumps({
            "screen": {"width": width, "height": height},
            "cursor": {"x": cx, "y": cy},
            "workspace": str(self.workspace),
        }, indent=2)

    def _tool_screen_list_windows(self, _args: dict) -> str:
        return self.screen().list_windows()

    def _tool_screen_focus_window(self, args: dict) -> str:
        title = str(args.get("title") or "")
        if not title:
            return "error: missing title"
        return self.screen().focus_window(title)

    def _tool_screen_move_window(self, args: dict) -> str:
        title = str(args.get("title") or "")
        if not title:
            return "error: missing title"
        return self.screen().move_window(
            title,
            int(args.get("x") or 0),
            int(args.get("y") or 0),
            args.get("width"),
            args.get("height"),
        )

    def _tool_screen_screenshot(self, args: dict) -> str:
        region = args.get("region")
        if isinstance(region, (list, tuple)) and len(region) == 4:
            region = [int(v) for v in region]
        else:
            region = None
        return self.screen().screenshot(args.get("path"), region)

    def _tool_screen_mouse(self, args: dict) -> str:
        screen = self.screen()
        action = str(args.get("action") or "move").lower()
        if action == "move":
            return screen.move_mouse(int(args.get("x") or 0), int(args.get("y") or 0))
        if action == "click":
            return screen.click(
                args.get("x"), args.get("y"),
                str(args.get("button") or "left"),
                int(args.get("clicks") or 1),
            )
        if action == "drag":
            return screen.drag(
                int(args.get("x1") or 0), int(args.get("y1") or 0),
                int(args.get("x2") or 0), int(args.get("y2") or 0),
                str(args.get("button") or "left"),
            )
        if action == "scroll":
            return screen.scroll(
                int(args.get("amount") or 0), args.get("x"), args.get("y")
            )
        return f"error: unknown mouse action '{action}'"

    def _tool_screen_keyboard(self, args: dict) -> str:
        screen = self.screen()
        action = str(args.get("action") or "type").lower()
        if action == "type":
            text = str(args.get("text") or "")
            if not text:
                return "error: missing text"
            return screen.type_text(text)
        if action == "press":
            keys = str(args.get("keys") or "")
            if not keys:
                return "error: missing keys"
            return screen.press_key(keys)
        return f"error: unknown keyboard action '{action}'"

    def _tool_screen_clipboard(self, args: dict) -> str:
        screen = self.screen()
        action = str(args.get("action") or "get").lower()
        if action == "get":
            return screen.get_clipboard()
        if action == "set":
            return screen.set_clipboard(str(args.get("text") or ""))
        return f"error: unknown clipboard action '{action}'"


def _disk_snapshot() -> dict[str, Any]:
    out = {}
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        out[part.mountpoint] = {
            "total_gb": round(usage.total / 1e9, 1),
            "free_gb": round(usage.free / 1e9, 1),
            "percent": usage.percent,
        }
    return out


def _brief(args: dict, limit: int = 80) -> str:
    try:
        text = json.dumps(args, ensure_ascii=False)
    except Exception:
        text = str(args)
    return text if len(text) <= limit else text[:limit] + "..."
