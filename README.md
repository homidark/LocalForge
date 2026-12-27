<p align="center">
  <img src="assets/localforge.png" alt="LocalForge" width="128">
</p>

<h1 align="center">⚡ LOCALFORGE</h1>

<p align="center">
  <strong>YOUR MODELS. YOUR HARDWARE. YOUR MACHINE.</strong><br>
  <em>A local-first inference workbench for Hugging Face GGUF models on Windows.</em>
</p>

<p align="center">
  <kbd>WINDOWS 10 / 11</kbd> &nbsp; <kbd>LOCAL-FIRST</kbd> &nbsp;
  <kbd>GGUF</kbd> &nbsp; <kbd>LLAMA.CPP</kbd> &nbsp; <kbd>BETA</kbd>
</p>

<p align="center">
  <a href="#install">📥 Install</a> &nbsp;·&nbsp;
  <a href="#features">✨ Features</a> &nbsp;·&nbsp;
  <a href="#engines">⚙️ Engines</a> &nbsp;·&nbsp;
  <a href="#control">🛡️ Agent</a> &nbsp;·&nbsp;
  <a href="#speed">⚡ Speed</a> &nbsp;·&nbsp;
  <a href="#first-run">🚀 First run</a>
</p>

<p align="center">
  <img src="assets/readme-preview.png" alt="LocalForge desktop workbench" width="100%">
</p>

<p align="center"><em>Discover models, check hardware fit, download a quant, and chat locally.</em></p>

> 🖥️ **Looking for the retro build?** `LocalForge Retro` is the same
> workbench rebuilt as a CRT terminal — amber phosphor text, scanlines and a
> trimmed, local-only feature set (no cloud provider, no screen control, no
> prompt router). See [README-retro.md](README-retro.md); build it with
> `installer\build.ps1 -Edition retro`.

---

> 🧪 **Beta.** LocalForge is ready to install and use, but it is still in beta —
> expect rough edges and features that keep moving.
>
> 🔒 **Local by default.** Your prompts, models, and data stay on your machine.
> The cloud engine is opt-in and beta; nothing is sent anywhere unless you
> configure a provider yourself.

## 📥 <a name="install"></a>Download and run

LocalForge ships as a finished Windows application: there is nothing to
configure or compile, and the app installs the model engine it needs. Pick the
package that fits how you want to use it.

| | Package | What you get |
|---|---|---|
| 🖥️ | **Installer** — `LocalForge-Setup.exe` | Guided setup, Start menu and Desktop shortcuts, optional CLI, optional `llama.cpp` runtime and Ollama, registered in *Add or Remove Programs*. **The normal way to use LocalForge.** |
| 🎒 | **Portable ZIP** — `LocalForge-Portable.zip` | Unpack once and run `LocalForge.exe` from the folder. Same speed as the installed build — ideal for a USB stick. |
| 🧪 | **Portable single file** — `LocalForge-Portable.exe` | One executable, no install and no folders to manage. It unpacks to a temp folder on every launch, so it starts slower. |

**Which one?**

- 🖥️ **Just want the app?** → the installer.
- 🎒 **Want it on a USB stick?** → the portable ZIP.
- 🧪 **Want to try it first?** → the single-file portable.

All packages share the same workbench, the same engine, and the same settings.
Models, downloads, and configuration live in your user profile, so the installed
and portable builds can use the same library.

## ✨ <a name="features"></a>What it does

| | Area | Behaviour |
|---|---|---|
| 🔍 | **Hardware probe** | CPU model/cores, RAM, GPU + VRAM (nvidia-smi → WMI fallback), free disk. Derives a *fast* budget (VRAM-resident) and a *max* budget (VRAM + CPU offload). |
| 🌐 | **Hub explorer** | Searches `huggingface.co/api` for GGUF repos, sorts by downloads/likes/trending/recency, resolves the per-file blob sizes. |
| 🎯 | **Fit scoring** | Every GGUF quant is scored on quality retention, estimated decode rate (`bandwidth / model size`), and budget headroom. Verdicts: `GPU-FAST`, `GPU+CPU`, `CPU-FIT`, `OVER BUDGET`. |
| ⭐ | **Recommendation** | Top picks are surfaced automatically; the best-fitting quant is preselected per repo. |
| ⬇️ | **Downloads** | Resumable HTTP range downloads, live MB/s + ETA, cancel, disk-space guard. The **OLLAMA PULL** download filter refreshes Hugging Face and shows the exact `ollama pull hf.co/<repo>:<quant>` command for the selected model. |
| 🧩 | **Runtime** | Installs prebuilt `llama.cpp` Windows binaries (CPU / Vulkan / OpenVINO / CUDA) straight from GitHub releases — no compiler needed. Manages `llama-server` lifecycle and streams responses over the OpenAI-compatible API. |
| 🧠 | **Prompt router** | Short prompts answer **instantly**; long or multi-part prompts get the thinking path. See below. |
| ☁️ | **Cloud providers** | Any OpenAI-compatible endpoint. The API key format picks the provider: `sk-or-` → OpenRouter, `sk-` → OpenAI-style, and any other format still works — the key is sent unchanged and you name the URL. |
| 🛡️ | **Agent** | Tool-calling loop with `shell`, `read_file`, `write_file`, `list_dir`, `system_info`, `http_get` and the screen tools. Two-level gating: a global master switch plus a per-tool policy. |
| 📎 | **Any-file attachments** | Attach any file to a chat message — text, documents, images, archives, binaries, `.exe` and other executables — with **ATTACH** or drag-and-drop (including when LocalForge runs as administrator). There is no file-type filter: every file is accepted, never executed, and sent to the model as text content or as metadata plus a bounded hex preview. |

> 💡 The agent controls the machine through the **shell, filesystem, process
> table, HTTP and the screen** — the same primitives a human uses from a
> terminal.

## ⚙️ <a name="engines"></a>Engines

The **ENGINE** selector in the chat bar picks what actually runs the model:

| | Engine | What it does | Needs |
|---|---|---|---|
| 🦙 | `LOCALFORGE` | `llama-server` over HTTP — the fastest, supports tool calls and streaming | the `llama.cpp` runtime |
| ⌨️ | `CMD` | `llama-cli.exe` as a one-shot subprocess — no server, no port | the `llama.cpp` runtime |
| 🟢 | `OLLAMA` | the Ollama service over HTTP — pulls the model on demand | Ollama installed |
| ☁️ | `CLOUD` *(beta)* | streams through a configured third-party OpenAI-compatible chat API | API base URL, key (if required), and model ID |

The chat panel and prompt router work with all supported engines. Agent tool
calling depends on the selected backend; the CLI can emulate tool requests for
backends without native tool calling.

- ⚡ **AUTO** — picks the model that best fits this machine (the Hub search is
  resolved to real file sizes before scoring), downloads it and starts it.
- 🔁 **Per-engine memory** — switching engines keeps each one's last model, so
  coming back to `LOCALFORGE` re-loads your GGUF and `OLLAMA` re-pulls its tag.
- 🟢 **Ollama, handled** — starts the service if it is not running and pulls the
  model if it is missing.

## 👤 Optional account (Google or GitHub)

Guest mode is the default and is always fully available offline: local models,
chats, settings, downloads and API keys never need an account. Signing in is
optional and only adds a profile identity.

- 🔐 **Settings → ACCOUNT** offers **SIGN IN WITH GOOGLE** and
  **SIGN IN WITH GITHUB**.
- 🌐 **Google** uses the system browser with OAuth 2.0 Authorization Code +
  PKCE and a one-time `127.0.0.1` loopback redirect. Tokens are stored encrypted
  with Windows DPAPI in the LocalForge state folder (`account.dat`).
- 🐙 **GitHub** uses the OAuth Device Flow: GitHub shows a one-time code in the
  system browser, and no client secret is used.
- 🧳 **Guest mode stays the fallback.** A missing account, cancelled sign-in or
  expired session never blocks local chats or model management. The retro
  edition has no account tab and never contacts an identity server.

Developer builds read the OAuth client IDs from `localforge/data/google_client.json`
and `localforge/data/github_client.json` (git-ignored local files), or from the
`LOCALFORGE_GOOGLE_CLIENT_ID`, `LOCALFORGE_GOOGLE_CLIENT_SECRET` and
`LOCALFORGE_GITHUB_CLIENT_ID` environment variables. See
[`localforge/data/README.md`](localforge/data/README.md).

### 💻 <a name="cli"></a>Terminal CLI

If selected during setup, the Windows installer adds `localforge` to the machine
PATH. Open a new terminal and run `localforge` to chat interactively with an
installed model.

When Ollama is installed, the CLI lets you select LocalForge, Ollama, or CMD.
When Ollama is not installed, it automatically uses the CMD (`llama-cli`)
backend. The CLI uses the LocalForge agent tools and the saved per-tool approval
policy. Use `/control full` to grant all tool access for the current CLI
session, `/control ask` to return to approvals, or `/control off` to disable
tools. Use `/effort auto|fast|think` to set response effort and `/help` for the
terminal guide. The `llama.cpp` runtime must also be installed for CMD mode.

Portable releases include `localforge.exe` beside the portable app; the ZIP
bundle includes `localforge-cli.exe` beside `LocalForge.exe`. Run the CLI
executable from that folder. The existing `ollama` command is not replaced.

> ☁️ **Cloud is optional and beta.** LocalForge starts in **LOCAL** mode and
> never asks you to choose a cloud provider. To use it, configure a third-party
> provider's compatible API base URL, optional API key, and model ID in
> Settings → Cloud, then select the Cloud engine.
>
> Paste the provider's API key and LocalForge recognises the key format and
> fills in that provider's API URL for you:
>
> | | Key format | Provider |
> |---|---|---|
> | 🔀 | `sk-or-…` | OpenRouter — `https://openrouter.ai/api/v1` |
> | 🔀 | `sk-…` | OpenAI-style key (the prefix is shared by many providers, so this URL is a guess) |
> | 🔀 | `sk-ant-…`, `gsk_…`, `csk-…`, `nvapi-…`, `AIza…` | Anthropic, Groq, Cerebras, NVIDIA NIM, Google Gemini |
> | ➕ | anything else | The key is sent **unchanged** — pick the provider from the PROVIDER list or type its API URL |
>
> The key is always forwarded verbatim as `Authorization: Bearer <key>`; a URL
> you type by hand is never overwritten.
>
> The API KEY tab can test the key by requesting `/models`, import the returned
> catalog, and save per-model thinking/vision labels and compact/normal
> profiles. The catalog is looked up at `/models` and, when a provider serves
> no catalog there, at `/v1/models` - Perplexity splits its API that way, so
> its models load instead of failing with a 404. When a provider publishes its
> catalog to everyone (OpenRouter and NVIDIA NIM do), the scan proves the URL
> works but never exercises the key: the tab says so, and the TEST MODEL
> button checks the key with a real prompt. Capabilities are selected manually
> because providers do not reliably publish them. It does not default to
> OpenAI, and a key can be omitted only for providers that allow
> unauthenticated access. Cloud requests send your prompts to that provider.
> The installed and portable builds use the same configuration.

## 📱 LocalForge Mobile (0.1.0-alpha)

The `mobile/` folder holds a companion mobile build with a shared guest /
offline-first web UI:

- 🌐 **Shared UI** — `mobile/www` (HTML, CSS, JavaScript, no external assets).
- 🤖 **Android** — `mobile/android` wraps the UI in a WebView and bundles an
  arm64-v8a `llama-server` for on-device inference; Remote mode can also point
  at an OpenAI-compatible server. Built as a signed `0.1.0-alpha` APK.
- 🍎 **iOS** — `mobile/ios` wraps the shared UI in a WKWebView. The Windows
  build script produces an **unsigned IPA for test/inspection only**; it is not
  signed or provisioned and should not be sideloaded onto a physical iPhone yet.

Mobile is guest-only and local-first: no LocalForge account, no external assets,
and settings/chats live on the device. Build scripts (`mobile\build_apk.ps1`,
`mobile\build_ipa.ps1`) expect the Android SDK / NDK toolchain paths at the top
of each script; adjust them for your machine. Verify the APK with
`tools\verify_apk.ps1` and the mobile UI with `tools\test_mobile_ui.js`.

## 📦 Windows installer

The installer guides you through welcome, license, install folder, optional
components, CLI information, a pre-install summary, installation, and finish.

- 🧰 **Components** — CLI, `llama.cpp` CPU runtime, Ollama, Start menu shortcut,
  and Desktop shortcut can all be selected in one place.
- 🖥️ **Shortcuts and PATH** — if the CLI is selected, setup installs it and adds
  it to PATH.
- 👋 **Quick start** — on the first launch, a short tutorial helps you find a
  model, choose an engine, and start chatting.
- 🧹 **Clean uninstall** — setup asks whether to delete downloaded models.

The README is installed with the app and linked from the installer's finish
page.

## 🧠 <a name="routing"></a>Prompt routing

The router scores every prompt before it is sent. The score is cheap: no extra
model call, just length and structural signals (sentence count, question marks,
code markers, "why / explain / design / compare" keywords, …).

| | Prompt | Route | What is sent | Token budget |
|---|---|---|---|---|
| ⚡ | short and simple (`What is 2+2?`) | **FAST** | `enable_thinking: false`, `reasoning_budget_tokens: 0`, `/no_think` (Qwen3) | capped (default 320) |
| 🧠 | long or multi-part (explanations, code, comparisons) | **THINK** | `enable_thinking: true`, `reasoning_budget_tokens: 512`, `/think` (Qwen3) | answer cap 1536, reasoning budget 512 |

- 🪄 Every FAST / AUTO direct answer explicitly turns reasoning off for every
  chat template and model (`chat_template_kwargs.enable_thinking = false`,
  `reasoning_budget_tokens = 0`, plus `/no_think` for Qwen3), so models that
  think by default no longer emit reasoning outside THINK mode. Templates with
  a native thinking switch get `enable_thinking`; plain instruct models get the
  portable step-by-step system hint only in THINK mode.
- 🧾 The `/think` and `/no_think` markers are attached to the **request only** —
  the transcript keeps your original text.
- 🎛️ Directives are configurable (`think_directive`, `fast_directive`) and can be
  blanked out. THINK mode uses the larger `think_max_tokens` cap and sends a
  per-request `think_budget_tokens` reasoning budget (`reasoning_budget_tokens`,
  also passed as `--reasoning-budget` by the CLI engine), so a long thinking
  pass cannot consume the whole output budget and stop without an answer. If a
  model still returns only reasoning, the agent retries once or twice with
  reasoning switched off (`reasoning_budget_tokens = 0`) and asks for the final
  answer.
- 👁️ Reasoning is shown only in THINK mode (disable it with `show_reasoning` in
  Settings → Router); FAST/AUTO direct answers hide it even if a provider
  sends reasoning_content.
- ✍️ Manual overrides always win: type `/think` or `/fast` at the start of a
  message, or pin the router to `fast` / `think` in the settings.

## 🛡️ <a name="control"></a>Computer control

The agent can drive the machine. A single master switch on the MACHINE panel
decides how much it may do:

| | Mode | Meaning |
|---|---|---|
| ⛔ | `OFF` | The agent may not touch the machine at all — every tool is blocked. |
| ✋ | `ASK` | The per-tool policy decides: `auto` runs silently, `ask` raises a modal approval, `deny` is blocked. |
| 🔓 | `FULL` | **Full access** — every tool runs automatically. No approval dialogs, no per-tool restrictions. Picking `FULL` also switches agent mode on. |

`OFF` is the kill switch if you want the agent back to plain chat.

**Toolset**

| | Group | Tools |
|---|---|---|
| 📁 | Shell & files | `shell`, `read_file`, `write_file`, `list_dir`, `system_info`, `http_get` |
| 🪟 | Screen | `screen_info`, `screen_list_windows`, `screen_focus_window`, `screen_move_window`, `screen_screenshot` |
| 🖱️ | Input | `screen_mouse` (move / click / drag / scroll), `screen_keyboard` (type / press combos like `ctrl+c`), `screen_clipboard` (get / set) |

The screen tools use Win32 directly (`SendInput`, GDI capture, clipboard APIs) —
no extra dependencies — and are Windows-only.

## 🖥️ Interface

A docked, keyboard-driven workbench rather than a chat bubble:

- 🧭 **Left dock** — Hub Explorer: search, ranked results, quant ladder, fit
  verdicts, transfers.
- 💬 **Centre** — transcript with streaming tokens, tool blocks, token/tok-s
  telemetry, plus an **ATTACH** composer row that accepts every file type
  (including executables) and removable file chips.
- 🎛️ **Right dock** — Inspector: `HARDWARE` (live meters, budget bar,
  sparklines), `RUNTIME` (server state, backend install), `SAMPLING`
  (temp/top-p/top-k/min-p/repeat), `MACHINE` (control master switch, tool policy,
  audit log).
- 📜 **Bottom dock** — filterable telemetry console.
- ⌨️ **Keyboard first** — `Ctrl+K` command palette, `Enter` sends,
  `Shift+Enter` breaks the line, `F5` reload models.

## ⚡ <a name="speed"></a>Fast model loading

The app is built around one rule: the model should be answering before you
finish typing.

- 🚀 **Startup** — settings load and the hardware probe starts *before* the
  workbench is drawn, so the ~2 s probe overlaps the window build instead of
  blocking the model. The last used model is then pre-loaded automatically
  (450 ms after the window opens) and the GUI stays responsive while the server
  boots.
- 📊 **Measured on this laptop** (i5-8265U, CPU-only): window up in **3.1 s**,
  model warm in **~7 s**, then **70–140 ms to the first token** on short prompts.
- ♻️ **Instant reuse** — if a `llama-server` for the *same* model is already
  running on the configured port, LocalForge **attaches to it** instead of
  loading the weights again (0.0 s). Windows allows two processes to bind the
  same port, so this is also what stops a stale server from silently shadowing a
  new one.
- 🪶 **Trimmed server flags** — `--no-webui`, `--no-warmup` (LocalForge runs its
  own warm-up turn), `--cache-reuse 256` for KV-prefix reuse, full GPU offload
  (`-ngl 999`), and physical-core thread counts.
- 🧠 **Both branches warm** — the "thinking off" *and* the "thinking on" template
  branch are compiled before your first message, so the first short question and
  the first long question are equally instant.
- 📨 **Queued sends** — typing while the model is still loading queues the
  message and sends it the moment the server is ready.

## 🪟 Windowed vs full screen

The workbench is drawn for a maximised window. It opens maximised on first run,
and every run after that restores whatever size you last used.

- 🔤 **Type scales with the window** — at 1500 px and wider the UI runs at 10 pt;
  below that it steps to 9 pt, then 8 pt. The transcript, tables and docks all
  follow, so a smaller window shows the same amount of information instead of
  clipping it.
- 🧩 **The chrome adapts** — the header drops the tagline and elides the hardware
  summary, the Hub Explorer hides the likes/downloads/size columns, and the chat
  toolbar wraps onto a second row instead of crushing the controls.
- ⛶ **Recommended: full screen.** When the window is narrower than 1400 px the
  status bar shows a **full screen F11** button — click it (or press **F11**) to
  go full screen. `View → Full screen` / `View → Maximise` do the same.
- 🗂️ **View menu** — `Full screen` (F11), `Maximise` (Ctrl+M), dock toggles and
  `Reset layout`.

## 📁 Data locations

| | Path | Contents |
|---|---|---|
| 🧠 | `%LOCALAPPDATA%\LocalForge\models` | downloaded GGUF weights |
| 🧩 | `%LOCALAPPDATA%\LocalForge\runtime` | `llama.cpp` backend binaries |
| 🗂️ | `%LOCALAPPDATA%\LocalForge\workspace` | default agent scratch directory (tool output, screenshots) |
| ⚙️ | `%LOCALAPPDATA%\LocalForge\config.json` | settings |
| 📜 | `%LOCALAPPDATA%\LocalForge\logs` | reserved for exported logs |

## 🚀 <a name="first-run"></a>First run on a CPU-only laptop

1. 🧩 `Runtime → Install CPU runtime` (or Vulkan on Intel/AMD iGPUs).
2. 🔍 `Hub Explorer → SCAN` (leave the query empty to list trending GGUF repos).
3. ⭐ Pick a `CPU-FIT` row → `DOWNLOAD BEST FIT`.
4. 💬 `LOAD`, then chat. Enable `AGENT` when you want shell/file actions, and set
   the MACHINE control switch to `ASK` or `AUTO` when you want screen control.

## 🛠️ Build from source

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

Build the Windows packages with NSIS 3.x installed (the script also installs
PyInstaller into `.venv`):

```powershell
powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Edition full
powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Edition retro
```

`-SkipInstaller`, `-SkipPortable`, `-ReleaseDir <path>` and `-Brand <NAME>` are
also available. Artifacts are published to `release\<version>\` by default.

## 🧩 Requirements

- 🪟 **Windows 10 or 11**, 64-bit.
- 💾 **8 GB RAM** and **~10 GB free disk space** to get started (more for larger
  models).
- 🎮 **A GPU is optional.** LocalForge detects NVIDIA, AMD, and Intel GPUs and
  picks the best available backend; CPU-only works out of the box.

---

<p align="center">
  <strong>Built for people who want the model on their own machine.</strong><br>
  <sub>🧪 LocalForge is in beta — feedback and bug reports are welcome.</sub>
</p>
