# ⚡ LocalForge

**YOUR MODELS. YOUR HARDWARE. YOUR MACHINE.**
A local-first inference workbench for Hugging Face GGUF models on Windows · **Version 1.5.0**.

LocalForge is a desktop application that searches the Hugging Face Hub, figures out
what your machine can *actually* run, recommends the right quantization, downloads
the weights, and serves them locally through `llama.cpp` — with a gated
machine-control agent on top.

<p align="center"><img src="readme-preview.png" alt="LocalForge desktop workbench preview" width="100%"></p>

<p align="center"><img src="localforge.png" alt="LocalForge logo" width="64"> <strong>Discover. Fit. Download. Run locally.</strong></p>

---

## ✨ What it does

| Area | Behaviour |
|---|---|
| **Hardware probe** | CPU model/cores, RAM, GPU + VRAM (nvidia-smi → WMI fallback), free disk. Derives a *fast* budget (VRAM-resident) and a *max* budget (VRAM + CPU offload). |
| **Hub explorer** | Searches `huggingface.co/api` for GGUF repos, sorts by downloads/likes/trending/recency, resolves the per-file blob sizes. |
| **Fit scoring** | Every GGUF quant is scored on quality retention, estimated decode rate (`bandwidth / model size`), and budget headroom. Verdicts: `GPU-FAST`, `GPU+CPU`, `CPU-FIT`, `OVER BUDGET`. |
| **Recommendation** | Top picks are surfaced automatically; the best-fitting quant is preselected per repo. |
| **Downloads** | Resumable HTTP range downloads, live MB/s + ETA, cancel, disk-space guard. |
| **Runtime** | Installs prebuilt `llama.cpp` Windows binaries (CPU / Vulkan / OpenVINO / CUDA) straight from GitHub releases — no compiler needed. Manages `llama-server` lifecycle and streams responses over the OpenAI-compatible API. |
| **Prompt router** | Short prompts answer **instantly**; long or multi-part prompts get the thinking path. See below. |
| **Agent** | Tool-calling loop with `shell`, `read_file`, `write_file`, `list_dir`, `system_info`, `http_get`, `python_eval` and the screen tools. Two-level gating: a global master switch plus a per-tool policy. |

> The agent controls the machine through the **shell, filesystem, process table,
> HTTP and the screen** — the same primitives a human uses from a terminal.

## ⚙️ Engines

The **ENGINE** selector in the chat bar picks what actually runs the model:

| Engine | What it does | Needs |
|---|---|---|
| `LOCALFORGE` | `llama-server` over HTTP — the fastest, supports tool calls and streaming | the llama.cpp runtime |
| `CMD` | `llama-cli.exe` as a one-shot subprocess — no server, no port | the llama.cpp runtime |
| `OLLAMA` | the Ollama service over HTTP — pulls the model on demand | Ollama installed |
| `CLOUD` (beta) | streams through a configured third-party OpenAI-compatible chat API | API base URL, key (if required), and model ID |

The chat panel and prompt router work with all supported engines. Agent tool
calling depends on the selected backend; the CLI can emulate tool requests for
backends without native tool calling.

* **AUTO** button — picks the model that best fits this machine (the Hub search
  is resolved to real file sizes before scoring), downloads it and starts it.
* Switching engines keeps each engine's last model, so coming back to
  `LOCALFORGE` re-loads your GGUF, `OLLAMA` re-pulls its tag.
* `OLLAMA` starts the Ollama service for you if it is not running, and pulls the
  model if it is missing.

### 💻 Terminal CLI

If selected during setup, the Windows installer adds `localforge` to the
machine PATH. Open a new terminal and run `localforge` to chat interactively
with an installed model.
When Ollama is installed, the CLI lets you select LocalForge, Ollama, or CMD.
When Ollama is not installed, it automatically uses the CMD (`llama-cli`)
backend. The CLI uses the LocalForge agent tools and the saved
per-tool approval policy. Use `/control full` to grant all tool access for the
current CLI session, `/control ask` to return to approvals, or `/control off`
to disable tools. Use `/effort auto|fast|think` to set response effort and
`/help` for the terminal guide. The llama.cpp runtime must also be installed
for CMD mode. Portable releases include `localforge.exe` beside the portable
app; the ZIP bundle includes `localforge-cli.exe` beside `LocalForge.exe`. Run
the CLI executable from that folder. The existing `ollama` command is not
replaced.

  LocalForge starts in **LOCAL** mode and does not prompt for a Local/Cloud choice.
  Cloud is optional and beta: configure a third-party provider's compatible API
  base URL, optional API key, and model ID in Settings → Cloud before selecting the
  Cloud engine. The API KEY tab can test the key by requesting `/models`, import the
  returned catalog, and save per-model thinking/vision labels and compact/normal
  profiles. Model capabilities are manually selected because providers do not
  reliably publish them. It does not default to OpenAI. A key can be omitted only
  for providers that allow unauthenticated access. Cloud requests send your prompts
  to that provider. The installed and portable builds use the same configuration.

## 📦 Windows installer

The installer guides you through welcome, license, install folder, optional
components, CLI information, a pre-install summary, installation, and finish.
The CLI, llama.cpp CPU runtime, Ollama, Start menu shortcut, and Desktop
shortcut can be selected in the component list. If the CLI is selected, setup
installs it and adds it to PATH. On the first app launch, a quick-start tutorial
helps you find a model, choose an engine, and start chatting.
The project README is installed with the app and linked from the installer’s
finish page.

## 🧠 Prompt routing

The router scores every prompt before it is sent. The score is cheap: no extra
model call, just length and structural signals (sentence count, question marks,
code markers, "why / explain / design / compare" keywords, …).

| Prompt | Route | What is sent | Token budget |
|---|---|---|---|
| short and simple (`What is Python?`) | **FAST** | `/no_think` prefix (Qwen3 templates) | capped (default 320) |
| long or multi-part (explanations, code, comparisons) | **THINK** | `/think` prefix (Qwen3 templates) | full budget (default 1024) |

* The `/think` and `/no_think` markers are understood by Qwen3-family chat
  templates; other families get `enable_thinking` template kwargs plus a
  step-by-step system hint instead.
* The marker is attached to the **request only** — the transcript keeps your
  original text.
* Both prefixes are configurable (`think_directive`, `fast_directive`) and can be
  blanked out.
* Manual overrides always win: type `/think` or `/fast` at the start of a
  message, or pin the router to `fast` / `think` in the settings.

## 🛡️ Computer control

The agent can drive the machine. A single master switch on the MACHINE panel
decides how much it may do:

| Mode | Meaning |
|---|---|
| `OFF` | The agent may not touch the machine at all — every tool is blocked. |
| `ASK` | The per-tool policy decides: `auto` runs silently, `ask` raises a modal approval, `deny` is blocked. |
| `FULL` | **Full access** — every tool runs automatically. No approval dialogs, no per-tool restrictions. Picking `FULL` also switches agent mode on. |

`OFF` is the kill switch if you want the agent back to plain chat.

Toolset:

| Group | Tools |
|---|---|
| Shell & files | `shell`, `read_file`, `write_file`, `list_dir`, `system_info`, `http_get`, `python_eval` |
| Screen | `screen_info`, `screen_list_windows`, `screen_focus_window`, `screen_move_window`, `screen_screenshot` |
| Input | `screen_mouse` (move / click / drag / scroll), `screen_keyboard` (type / press combos like `ctrl+c`), `screen_clipboard` (get / set) |

The screen tools use Win32 directly (`SendInput`, GDI capture, clipboard APIs) —
no extra Python packages — and are Windows-only.

## 🖥️ Interface

Docked, keyboard-driven workbench rather than a chat bubble:

- **Left dock** — Hub Explorer: search, ranked results, quant ladder, fit verdicts, transfers.
- **Centre** — transcript with streaming tokens, tool blocks, token/tok-s telemetry.
- **Right dock** — Inspector: `HARDWARE` (live meters, budget bar, sparklines),
  `RUNTIME` (server state, backend install), `SAMPLING` (temp/top-p/top-k/min-p/repeat),
  `MACHINE` (control master switch, tool policy, audit log).
- **Bottom dock** — filterable telemetry console.
- **Ctrl+K** command palette, **Enter** sends, **Shift+Enter** breaks the line, **F5** reload models.

## ⚡ Fast model loading

The app is built around one rule: the model should be answering before you
finish typing.

* **Startup** — settings load and the hardware probe starts *before* Qt is
  imported, so the ~2 s PowerShell probe overlaps the widget import instead of
  blocking the model. The last used model is then pre-loaded automatically
  (450 ms after the window opens) and the GUI stays responsive while the
  server boots.
* **Measured on this laptop** (i5-8265U, CPU-only): window up in **3.1 s**,
  model warm in **~7 s**, then **70–140 ms to the first token** on short
  prompts.
* **Instant reuse** — if a `llama-server` for the *same* model is already running
  on the configured port, LocalForge **attaches to it** instead of loading the
  weights again (0.0 s). Windows allows two processes to bind the same port,
  so this is also what stops a stale server from silently shadowing a new one.
* **Trimmed server flags** — `--no-webui`, `--no-warmup` (LocalForge runs its own
  warm-up turn), `--cache-reuse 256` for KV-prefix reuse, full GPU offload
  (`-ngl 999`), and physical-core thread counts.
* **Warm-up of both branches** — the "thinking off" *and* the "thinking on"
  template branch are compiled before your first message, so the first short
  question and the first long question are equally instant.
* **Queued sends** — typing while the model is still loading queues the message
  and sends it the moment the server is ready.

## 🪟 Windowed vs full screen

The workbench is drawn for a maximised window. It opens maximised on first run,
and every run after that restores whatever size you last used.

* **Type scales with the window** — at 1500 px and wider the UI runs at 10 pt;
  below that it steps to 9 pt, then 8 pt. The transcript, tables and docks all
  follow, so a smaller window shows the same amount of information instead of
  clipping it.
* **The chrome adapts** — the header drops the tagline and elides the hardware
  summary, the Hub Explorer hides the likes/downloads/size columns, and the
  chat toolbar wraps onto a second row instead of crushing the controls.
* **Recommended: full screen.** When the window is narrower than 1400 px the
  status bar shows a **⛶ full screen F11** button — click it (or press **F11**)
  to go full screen. `View → Full screen` / `View → Maximise` do the same.
* **View menu** — `Full screen` (F11), `Maximise` (Ctrl+M), dock toggles and
  `Reset layout`.

## 🧰 Run from source

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

Optional diagnostics:

```powershell
python run.py --selftest   # JSON hardware report, no GUI
python run.py --smoke      # construct the window offscreen and exit
$env:LOCALFORGE_TRACE=1    # write startup milestones to logs\startup.log
```

## 🏗️ Build the installer and portable packages

Requires [NSIS 3.x](https://nsis.sourceforge.io/Download) at the default path.

```powershell
powershell -ExecutionPolicy Bypass -File installer\build.ps1
```

The pipeline prepares the Python environment, regenerates the icon and
installer artwork, builds the app and CLI, creates the installer and portable
packages, then copies the artifacts to `release\` (override with `-ReleaseDir`).
The app and installer version is read from `localforge\__init__.py`.

| Artifact | Use | Startup |
|---|---|---|
| `LocalForge-1.5.0-Setup.exe` | per-machine install in `Program Files`, Start menu + Desktop shortcuts, registered in *Add or Remove Programs* | fastest (folder layout) |
| `LocalForge-Portable.exe` | single file, no install — copy it on a USB stick and run | slower (extracts to a temp folder on every start) |
| `localforge.exe` | terminal CLI for portable use | — |
| `LocalForge-Portable.zip` | unpack once, then run `LocalForge.exe` — same speed as the installed build; includes `localforge-cli.exe` | fastest |
| `VERSION.txt` | build version and package summary | — |

Useful switches: `-SkipInstaller` (portable only), `-SkipPortable` (installer only).

The installer has two extra optional components:

* **llama.cpp runtime (CMD engine)** — downloads the prebuilt CPU binaries into
  `%LOCALAPPDATA%\LocalForge\runtime\llama-cpu`, so the `CMD` engine works right
  after the install.
* **Ollama (OLLAMA engine)** — installs Ollama silently from the official
  download, so the `OLLAMA` engine works right after the install.

Both are optional sections — untick them if you do not want them.

On uninstall the installer asks whether to delete downloaded models under
`%LOCALAPPDATA%\LocalForge`.

## 📁 Data locations

| Path | Contents |
|---|---|
| `%LOCALAPPDATA%\LocalForge\models` | downloaded GGUF weights |
| `%LOCALAPPDATA%\LocalForge\runtime` | `llama.cpp` backend binaries |
| `%LOCALAPPDATA%\LocalForge\workspace` | default agent scratch directory (tool output, screenshots) |
| `%LOCALAPPDATA%\LocalForge\config.json` | settings |
| `%LOCALAPPDATA%\LocalForge\logs` | reserved for exported logs |

## 🚀 First run on a CPU-only laptop

1. `Runtime → Install CPU runtime` (or Vulkan on Intel/AMD iGPUs).
2. `Hub Explorer → SCAN` (leave the query empty to list trending GGUF repos).
3. Pick a `CPU-FIT` row → `DOWNLOAD BEST FIT`.
4. `LOAD`, then chat. Enable `AGENT` when you want shell/file actions, and set
   the MACHINE control switch to `ASK` or `AUTO` when you want screen control.
