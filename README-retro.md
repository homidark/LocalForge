<p align="center">
  <img src="assets/retro-logo.png" alt="LocalForge Retro" width="128">
</p>

<h1 align="center">⚡ LOCALFORGE <em>RETRO</em></h1>

<p align="center">
  <strong>YOUR MODELS. YOUR HARDWARE. YOUR MACHINE.</strong><br>
  <em>A local-first inference workbench for Hugging Face GGUF models on Windows —
  rebuilt as a CRT terminal.</em>
</p>

<p align="center">
  <kbd>WINDOWS 10 / 11</kbd> &nbsp; <kbd>LOCAL-ONLY</kbd> &nbsp;
  <kbd>GGUF</kbd> &nbsp; <kbd>LLAMA.CPP</kbd> &nbsp; <kbd>RETRO</kbd>
</p>

<p align="center">
  <a href="#install">📥 Install</a> &nbsp;·&nbsp;
  <a href="#differences">🔻 What the retro edition drops</a> &nbsp;·&nbsp;
  <a href="#features">✨ Features</a> &nbsp;·&nbsp;
  <a href="#first-run">🚀 First run</a> &nbsp;·&nbsp;
  <a href="#build">🛠️ Build it yourself</a>
</p>

<p align="center">
  <img src="assets/retro-workbench.png" alt="LocalForge Retro workbench" width="100%">
</p>

<p align="center"><em>Amber phosphor, green highlights, scanlines — and a smaller,
quieter app underneath.</em></p>

---

> 🧪 **Beta.** LocalForge Retro is ready to install and use, but it is still in
> beta — expect rough edges.
>
> 🔒 **Local by default.** The retro edition has **no cloud engine at all**.
> Your prompts, models and data stay on your machine, always.

## 📥 <a name="install"></a>Download and run

The retro edition installs **beside** a normal LocalForge: its own program
folder, its own Start menu group and its own *Add or Remove Programs* entry.
Models, runtimes and settings stay in `%LOCALAPPDATA%\LocalForge`, so both
builds share the same library.

| | Package | What you get |
|---|---|---|
| 🖥️ | **Installer** — `LocalForge-Retro-Setup.exe` | Guided setup, Start menu and Desktop shortcuts, optional CLI, optional `llama.cpp` runtime, registered in *Add or Remove Programs*. |
| 🎒 | **Portable ZIP** — `LocalForge-Portable.zip` | Unpack once and run `LocalForge.exe`. Same speed as the installed build — ideal for a USB stick. |
| 🧪 | **Portable single file** — `LocalForge-Portable.exe` | One executable, no install. It unpacks to a temp folder on every launch, so it starts slower. |

## 🔻 <a name="differences"></a>What the retro edition drops

The retro edition is the same workbench with the modern additions removed.

| | Feature | Full edition | Retro edition |
|---|---|---|---|
| 🌈 | **Look** | deep-teal workbench | CRT terminal: amber phosphor text, green highlights, scanlines, monospaced everywhere |
| ☁️ | **Cloud engine** | third-party OpenAI-compatible providers, API key, model catalog | **gone** — there is no cloud engine and no API key field anywhere |
| 🖱️ | **Computer control** | screen capture, window control, mouse, keyboard, clipboard tools | **gone** — the agent cannot see or drive the screen |
| 🛡️ | **Administrator mode** | elevated `shell_admin`, `DANGEROUS!` writes outside the workspace | **gone** — the agent stays a standard user |
| 🧠 | **Prompt router** | automatic FAST / THINK scoring with `/think` and `/no_think` markers | **gone** — one plain request path, the full token budget |

What stays is the part that matters: the **hardware probe**, the **Hub
explorer**, **resumable downloads**, the **llama.cpp runtime installer**, the
**local engines**, the **chat transcript** and the agent's **shell, file and
HTTP tools** — still gated by the `OFF / ASK / FULL` master switch and the
per-tool policy.

## ✨ <a name="features"></a>What it does

| | Area | Behaviour |
|---|---|---|
| 🔍 | **Hardware probe** | CPU model/cores, RAM, GPU + VRAM (nvidia-smi → WMI fallback), free disk. Derives a *fast* budget (VRAM-resident) and a *max* budget (VRAM + CPU offload). |
| 🌐 | **Hub explorer** | Searches `huggingface.co/api` for GGUF repos, sorts by downloads/likes/trending/recency, resolves the per-file blob sizes. |
| 🎯 | **Fit scoring** | Every GGUF quant is scored on quality retention, estimated decode rate (`bandwidth / model size`), and budget headroom. Verdicts: `GPU-FAST`, `GPU+CPU`, `CPU-FIT`, `OVER BUDGET`. |
| ⬇️ | **Downloads** | Resumable HTTP range downloads, live MB/s + ETA, cancel, disk-space guard. |
| 🧩 | **Runtime** | Installs prebuilt `llama.cpp` Windows binaries (CPU / Vulkan / OpenVINO / CUDA) straight from GitHub releases — no compiler needed. Manages `llama-server` lifecycle and streams responses over the OpenAI-compatible API. |
| 🛡️ | **Agent** | Tool-calling loop with `shell`, `read_file`, `write_file`, `list_dir`, `system_info`, `http_get` and `python_eval`. Two-level gating: a global master switch plus a per-tool policy. |

## ⚙️ Engines

| | Engine | What it does | Needs |
|---|---|---|---|
| 🦙 | `LOCALFORGE` | `llama-server` over HTTP — the fastest, supports tool calls and streaming | the `llama.cpp` runtime |
| ⌨️ | `CMD` | `llama-cli.exe` as a one-shot subprocess — no server, no port | the `llama.cpp` runtime |

The desktop app runs the `LOCALFORGE` engine. The terminal CLI (`localforge`)
can also drive a locally installed Ollama when it finds one.

### 💻 Terminal CLI

If you select the CLI during setup, the installer adds `localforge` to the
machine `PATH`. Open a new terminal and run `localforge` to chat with an
installed model. Use `/control full` to grant all tool access for the current
session, `/control ask` to return to approvals, or `/control off` to disable
tools.

## 🖥️ Interface

A docked, keyboard-driven workbench rather than a chat bubble:

- 🧭 **Left dock** — Hub Explorer: search, ranked results, quant ladder, fit
  verdicts, transfers.
- 💬 **Centre** — transcript with streaming tokens, tool blocks, token/tok-s
  telemetry.
- 🎛️ **Right dock** — Inspector: `HARDWARE` (live meters, budget bar,
  sparklines), `RUNTIME` (server state, backend install), `SAMPLING`
  (temp/top-p/top-k/min-p/repeat), `MACHINE` (control master switch, tool
  policy, audit log).
- 📜 **Bottom dock** — filterable telemetry console.
- ⌨️ **Keyboard first** — `Ctrl+K` command palette, `Enter` sends,
  `Shift+Enter` breaks the line, `F5` reload models.

## 📁 Data locations

| | Path | Contents |
|---|---|---|
| 🧠 | `%LOCALAPPDATA%\LocalForge\models` | downloaded GGUF weights |
| 🧩 | `%LOCALAPPDATA%\LocalForge\runtime` | `llama.cpp` backend binaries |
| 🗂️ | `%LOCALAPPDATA%\LocalForge\workspace` | default agent scratch directory |
| ⚙️ | `%LOCALAPPDATA%\LocalForge\config.json` | settings (shared with the full edition) |

## 🚀 <a name="first-run"></a>First run on a CPU-only laptop

1. 🧩 `Runtime → Install CPU runtime` (or Vulkan on Intel/AMD iGPUs).
2. 🔍 `Hub Explorer → SCAN` (leave the query empty to list trending GGUF repos).
3. ⭐ Pick a `CPU-FIT` row → `DOWNLOAD BEST FIT`.
4. 💬 `LOAD`, then chat. Enable `AGENT` when you want shell/file actions, and
   set the MACHINE control switch to `ASK` or `FULL` when you want it to act.

## 🛠️ <a name="build"></a>Build it yourself

The repository builds both editions from one source tree.

```powershell
# the retro edition (CRT theme, local models only)
powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Edition retro

# the classic workbench with every feature
powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Edition full
```

The edition is a build-time switch:

- `localforge/edition.txt` — the marker bundled into the executable.
- `LOCALFORGE_EDITION=retro|full` — overrides the marker at runtime, handy for
  development.

## 🧩 Requirements

- 🪟 **Windows 10 or 11**, 64-bit.
- 💾 **8 GB RAM** and **~10 GB free disk space** to get started (more for larger
  models).
- 🎮 **A GPU is optional.** LocalForge detects NVIDIA, AMD, and Intel GPUs and
  picks the best available backend; CPU-only works out of the box.

---

<p align="center">
  <strong>Built for people who want the model on their own machine.</strong><br>
  <sub>🧪 LocalForge Retro is in beta — feedback and bug reports are welcome.</sub>
</p>
