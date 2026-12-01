# Chat CAD for FreeCAD

Modified 2026-11-30: English-first translation, platform diagnostics and Docker-based Codex execution; original project by Vittuu.
Modified 2026-11-30: bundled Codex MCP adapter using Chat CAD's built-in FreeCAD tools.
Modified 2026-12-01: keep Codex selectable without a native CLI to allow Docker configuration.
Modified 2026-12-01: English Parameters spreadsheet terminology in explanations and UI.

An AI agent side panel for [FreeCAD](https://www.freecad.org/). Describe a part, point at a face, or scribble on the 3D view, and an agent models it for you as a **parametric** FreeCAD document you can keep tweaking by hand.

Pick the agent you like: **Claude Code**, **OpenAI Codex**, **Google Antigravity**, or a **local model** through [Ollama](https://ollama.com) (or any OpenAI-compatible server such as LM Studio), on your own computer or on another PC of yours with a GPU.

**Codex uses Chat CAD's built-in FreeCAD tools. No separate FreeCAD MCP addon or uv/uvx is needed for Codex.** Run Codex natively or in an existing Docker container with Python 3.9+. Docker mode uses the container's existing authentication, configuration and sessions. See [Docker Codex setup](docs/docker-codex.md) and the [bundled bridge guide](docs/bundled-mcp.md).

> **Status: alpha.** This English-first fork targets **FreeCAD 1.1.4+**, prioritizing Ubuntu 24.04 with FreeCAD Flatpak, native Linux and AppImage. Native remains the default execution environment; Docker Codex is experimental. Automated tests cover mocked platforms and real Linux helper processes; no actual FreeCAD, Docker/Flatpak or provider runtime was available for this revision. Windows and macOS require runtime verification; strict Snap cannot launch host CLIs. See the [platform matrix](docs/platform-support.md), [Docker guide](docs/docker-codex.md), [current bridge report](docs/bundled-mcp.md) and historical [translation report](docs/english-first.md). Original Windows 11 results below predate these changes.

> [!WARNING]
> **Local AI is not there yet.** The local provider works and is fully integrated, but in our tests local models (qwen3:8b, qwen3.5:9b, qwen3.8:27b, on a laptop CPU and on a desktop GPU) only handled simple parts; **every real multi-feature part failed**, even when asked one feature at a time. For real work, use Codex, Claude Code or Antigravity. See [Tests](#tests) for the numbers and photos.

<p align="center">
  <img src="docs/screen-panel.png" width="96%" alt="Chat CAD docked in FreeCAD">
</p>

## Features

- **Agent panel docked inside FreeCAD** with a minimal dark/light UI that follows FreeCAD's theme: starting-point cards, quick actions, collapsible step cards that show what the agent ran (input and output), formatted answers, and a footer with time and tokens/s. Toggle it with `Ctrl+Shift+Space`.
- **Four providers:** Claude Code, Codex and Antigravity use **your existing CLI login/subscription** (no API keys stored by the addon). The **local** provider talks to Ollama or an OpenAI-compatible server directly from FreeCAD: nothing leaves your machine (or your private network).
- **Point and ask:** whatever you select in the 3D view (faces, edges, picked points) goes along with your message ("make a 5 mm hole *here*"). One click ignores the selection.
- **Draw what you mean:** capture the 3D view and scribble on it (pen, line, arrow, text, colors, undo/redo), start from a blank grid sheet, or paste/drag any image.
- **Parametric by default:** dimensions live in the **Parameters** spreadsheet with aliases; change a number and press `Ctrl+R`.
- **Safety nets:** a backup copy (`<name>.antes-<action>.FCStd`) before changes, each local-agent step is one undo entry (`Ctrl+Z`), failed steps are rolled back automatically, and an automatic check (valid single solid, no broken objects) runs before the agent may say "done".
- **Agent / Plan modes:** *Agent* edits the model; *Plan* only discusses and proposes.
- **System diagnostics:** test executable paths/versions and MCP connectivity, set path overrides and execution scopes, refresh information and copy a redacted report. Flatpak host execution requires explicit consent and OS permission.
- **Codex execution environments:** Native or Docker, with a running-container selector, shared-workspace staging, container-side dependency/authentication/bridge checks and invocation-specific cancellation.

<p align="center">
  <img src="docs/panel-start.png" width="31%" alt="Start screen">
  <img src="docs/conversation.png" width="31%" alt="A conversation with collapsible steps">
  <img src="docs/model-menu.png" width="31%" alt="Provider and model menu">
</p>

<p align="center"><img src="docs/sketch.png" width="70%" alt="Drawing on the 3D view before asking for a change"></p>

## How it works

```
FreeCAD / Chat CAD
  ├─ Codex (native or Docker) → bundled stdio MCP adapter → private bridge → built-in tools
  ├─ Local model             → Ollama / compatible HTTP → built-in tools
  └─ Claude / Antigravity    → external freecad-mcp (uvx) → separate FreeCAD MCP addon
```

- **Codex** runs headless and streams JSON events into chat. Its bundled Python stdio MCP child connects to Chat CAD through a private authenticated loopback bridge. Tools execute on FreeCAD's GUI thread using the existing local tool engine, transactions, helpers, backups and safety preferences. Docker uses host networking; no XML-RPC addon, fixed port or downloaded MCP package is involved. Existing provider configuration files are preserved.
- **Claude Code and Antigravity** retain their existing [freecad-mcp](https://github.com/neka-nat/freecad-mcp) integration and separate desktop MCP addon.
- **Local provider** runs its own agent loop inside FreeCAD (no CLI, no MCP): a small, fixed tool set (`run_python`, `get_document`, `set_parameter`, `view_screenshot`), short English prompts for 4–30B models (translated from the original tuned prompts), helpers such as `param()`, `liga()`, `arestas()` and `arredonda()`, error hints in English, and guards against the classic small-model failures (tool calls written as text, code shown instead of run, promising an action and stopping, answers cut by the length limit, the same failing call repeated).

## Requirements

1. **FreeCAD 1.1.4 or a newer compatible release.** See the [platform matrix](docs/platform-support.md#compatibility-matrix) for actual verification status.
2. **For native Codex:** [Codex CLI](https://github.com/openai/codex), logged in with `codex login`, and a runnable Python 3.9+ in the same environment. Chat CAD discovers system/user-local Python and common FreeCAD bundle locations; set the **python** path in System diagnostics if needed. No separate MCP addon or uv/uvx is required.
3. **For Claude Code or Antigravity:** [uv](https://docs.astral.sh/uv/) (to run `freecad-mcp` with `uvx`) and **the freecad-mcp FreeCAD addon**: copy `addon/FreeCADMCP` from [neka-nat/freecad-mcp](https://github.com/neka-nat/freecad-mcp) into your FreeCAD `Mod` folder, restart FreeCAD, switch to the **MCP Addon** workbench and enable **FreeCAD MCP → Auto-Start Server**. Then log in to your selected CLI:
   - [Claude Code](https://docs.claude.com/en/docs/claude-code): run `claude` once and `/login`.
   - [Antigravity CLI](https://antigravity.google/docs/cli) (`agy`): log in once, then register the server and allow its tools (headless mode can't ask):
     ```bash
     agy mcp add freecad -- uvx --offline --python ">=3.12" freecad-mcp --host 127.0.0.1
     ```
     and merge `mcp(freecad/*)` into `permissions.allow` in the provider's existing `~/.gemini/antigravity-cli/settings.json`. Preserve other permissions, servers and credentials; inspect any existing `freecad` registration first.
4. **For the local provider:** [Ollama](https://ollama.com) with at least one model that supports tools, e.g. `ollama pull qwen3.5:9b` (tools + vision). No MCP addon or uv needed. See [Local models](#local-models).
5. **For Docker Codex:** a running Linux Docker Engine container with Codex, Python 3.9+, host networking, mounted Codex/agent profiles and a dedicated shared workspace. Native Codex, uv/uvx and the separate FreeCAD MCP addon are unnecessary. See the [Ubuntu 24.04 Dockerfile and complete setup](docs/docker-codex.md#build-an-example-ubuntu-2404-image).

The panel shows a banner when the selected provider is missing, logged out or unreachable (with a **Start Ollama** button for the local one).

For **Claude Code and Antigravity**, prepare external MCP dependencies **manually in the provider's execution environment**:

```bash
uvx --python ">=3.12" freecad-mcp --help
```

This manual step may download packages and a compatible Python. These providers' generated MCP commands use **`--offline`** and never install missing software automatically. Codex's adapter is bundled with Chat CAD and needs no package download. See [dependency setup](docs/platform-support.md#external-dependencies).

## Installation

**Option A: git clone into the Mod folder**

```bash
git clone https://github.com/DavidG-Develop/freecad-chatcad.git
```

Clone this English-first fork into `Mod` beneath the directory reported by `FreeCAD.getUserAppDataDir()` in FreeCAD's Python console, then restart FreeCAD. The panel opens on the left. This avoids guessing versioned, portable, Flatpak or Snap profile paths. Original upstream attribution remains in [Credits](#credits).

**Option B: Addon Manager custom repository**

*Edit → Preferences → Addon Manager → Custom repositories*: add `https://github.com/DavidG-Develop/freecad-chatcad` with branch `main`, then install **Chat CAD**. The original upstream source is `https://github.com/Vittuu/freecad-chatcad`.

Follow the [platform installation guide](docs/platform-support.md) for native Linux, AppImage, Flatpak, Snap, Windows installer/portable and macOS bundles. For Flatpak, host execution is optional, requires a security review and explicit consent, and never grants permissions automatically. Strict Snap has documented limitations. Open **Settings → System diagnostics** to select local/host scope, override executable paths or test dependencies.

For **Docker Codex**, select **Codex → Default** in the model menu (it remains selectable with **setup required** when native Codex is absent), open Settings → System diagnostics → Codex execution, choose **Docker**, and set the running container (`freecad_codex`), container workspace (`/workspace`) and host shared workspace (`~/freecad_codex_workspace`). Use **Test connection**, then Save. Read the [Docker guide](docs/docker-codex.md) for required mounts, manual container start/stop/login commands, Flatpak's specific permissions and sandbox troubleshooting. The addon never creates containers or relaxes sandbox restrictions.

## Local models

> **Not ready for real parts yet.** Simple parts (a plate with holes, a box) and changing existing dimensions work. Real multi-feature parts failed with every local model we tried, on CPU and on GPU, even one feature at a time ([results](#3-local-models-one-feature-per-message)). The integration is in place so it gets better as local models improve; today, use a cloud agent for real work.

Open the gear (⚙) in the panel header to pick the server (Ollama or OpenAI-compatible), its address, a vision model for describing attached images when the main model can't see, the thinking mode, context size, step limit, and memory options (**free the model's RAM after each answer**).

**Use a GPU if you can.** On a laptop CPU, models run at 1–4 tokens/s: simple parts work, complex ones don't (see the tests below). If you have another PC with a GPU, run Ollama there and point Chat CAD to it. A safe way over [Tailscale](https://tailscale.com), without opening firewall ports or exposing Ollama to your LAN:

```bash
# on the GPU machine (Ollama keeps listening only on 127.0.0.1)
tailscale serve --bg --tcp=11434 tcp://127.0.0.1:11434
```

Then, in Chat CAD's settings, set the address to `http://<the GPU machine's Tailscale IP>:11434`. Use the **IP**, not the MagicDNS name: when Ollama listens on localhost it rejects other host names with `403` (DNS-rebinding protection) but accepts the machine's own IP addresses.

## Tests

The benchmarks and screenshots below are the original author's historical results, before this translation. Images retain the original Portuguese interface, conversations, document names and engraved text to preserve that evidence; they do not show the current English interface or validate this fork's runtime behavior.

### 1. The same simple part on every agent

*"Create a 60 x 40 x 5 mm plate with four 5 mm holes in the corners, 6 mm from the edges."* Each result was checked numerically: single valid solid, exact volume (11 607.3 mm³), hole centers, parameters.

| Agent | Model | Runs on | Time | Result |
|---|---|---|---|---|
| Codex | account default | cloud | 93 s | ✅ correct |
| Antigravity | Gemini 3.8 Flash (High) | cloud | 208 s | ✅ correct (first try hit a network error) |
| **Local** | **qwen3:8b** | **laptop CPU (i7-1265U)** | **221 s** | ✅ **correct, first try** |
| Claude Code | Opus | cloud | 279 s | ✅ correct (PartDesign, self-corrected placement) |
| Local | qwen2.5:7b | laptop CPU | 323 s | ❌ holes in the wrong place |
| Local | qwen2.5:7b | desktop GPU (RX 7600) | **35 s** | ❌ broken solid (fast, but same model quality) |

### 2. A real part from a text description

The wall-mount remote holder below was first modeled interactively with Chat CAD. Its features were then written down as one text description (basket, back plate with rounded top corners, countersunk screw holes, U-shaped front cut-out with rounded corners, curved side gussets, honeycomb vent, engraved text) and given to each agent in a new, empty document.

<p align="center"><img src="docs/test-holder-iso.png" width="96%" alt="Same description, different agents (isometric)"></p>

Every result was checked numerically against the original (34 589 mm³, 60 × 40 × 95 mm): single valid solid, volume, size, screw holes, countersinks, text, parameters.

| Result | Isometric | Front | Time | Volume vs original | Verdict |
|---|---|---|---|---|---|
| **Original** (modeled interactively with Chat CAD) | <img src="docs/results/original-iso.png" width="160"> | <img src="docs/results/original-front.png" width="160"> | — | — | reference, 22 parameters |
| **Codex** (account default model) | <img src="docs/results/codex-iso.png" width="160"> | <img src="docs/results/codex-front.png" width="160"> | 6 min 21 s | +0.04 % | ✅ practically identical; 32 parameters, everything driven by the spreadsheet. A second run (the screenshot at the top) took 8 min 18 s, −0.1 % |
| **Claude Code** (Opus) | <img src="docs/results/claude-code-iso.png" width="160"> | <img src="docs/results/claude-code-front.png" width="160"> | 12 min 27 s | −0.01 % | ✅ identical shape; the U cut-out, gussets, honeycomb and text don't update from the spreadsheet (script-generated) |
| **Antigravity** (Gemini 3.8 Flash High) | <img src="docs/results/antigravity-iso.png" width="160"> | <img src="docs/results/antigravity-front.png" width="160"> | 9 min 28 s | −18.4 % | ⚠️ looks right, but the basket's cavity cuts 2 mm into the back plate, leaving it **1 mm** thick behind the basket |
| **Local qwen3:8b**, one message (laptop CPU) | <img src="docs/results/local-qwen3-8b-cpu-iso.png" width="160"> | <img src="docs/results/local-qwen3-8b-cpu-front.png" width="160"> | 25 min 41 s | −66.8 % | ❌ only a slab; first attempt produced nothing (answer cut by the length limit) |
| **Local qwen3.5:9b**, 8 messages (desktop GPU) | <img src="docs/results/local-qwen3.5-9b-gpu-iso.png" width="160"> | <img src="docs/results/local-qwen3.5-9b-gpu-front.png" width="160"> | ~7 min | — | ❌ failed at step 3 of 8, broken geometry |
| **Local qwen3.8:27b**, 8 messages (desktop GPU + CPU) | <img src="docs/results/local-qwen3.8-27b-gpu-iso.png" width="160"> | <img src="docs/results/local-qwen3.8-27b-gpu-front.png" width="160"> | ~24 min for 2 steps | — | ⚠️ steps 1–2 clean, but the front was left open; stopped (too slow) |

### 3. Local models, one feature per message

Same part, split into 8 short messages in one conversation (basket, back plate, rounded corners, screw holes, U cut-out, gussets, honeycomb, text). The run stops at the first failed step.

| Model | Runs on | Speed | Result |
|---|---|---|---|
| qwen3:8b | laptop CPU | ~3 tok/s | ❌ step 2 (wrote text into `App.Vector`) |
| qwen3.5:9b | laptop CPU | 3.6 tok/s, ~15 min/step | ❌ step 2 |
| qwen3.5:9b | desktop GPU (RX 7600, all layers on GPU) | ~21–40 tok/s, ~1 min/step | ❌ step 3 (basket cavity barely cut; edge selection) |
| qwen3.8:27b | desktop GPU + CPU (28 % on GPU) | ~1 tok/s, ~9–15 min/step | ⚠️ steps 1–2 clean and valid, but it opened the front instead of the back; stopped after step 2 (too slow: all 8 steps would take well over an hour) |

<p align="center"><img src="docs/test-local-steps.png" width="96%" alt="qwen3.8:27b building the holder step by step"></p>

**Takeaways (honest):**
- For real parts, today's cloud agents are far ahead. Codex was the fastest and most faithful in these tests.
- Local models handle simple parts and parameter tweaks; complex multi-feature parts still fail, even step by step. A GPU fixes **speed** (10–16× here), not **reasoning**.
- The automatic checks matter: they caught every broken local result, and numeric verification exposed a defect (Antigravity) that looked fine in a screenshot.
- Each local failure above became a fix in the agent (hints for the exact errors, `arestas()`/`arredonda()` helpers, "promised but didn't run" and "answer cut by length" recovery).

### Automated test suites

The result counts in this table are the original author's historical results. The current stdlib suite includes language/parser tests, mocked platforms and Docker/Flatpak contracts, a mocked Qt adapter, bundled MCP protocol/security tests, and real disposable Linux processes/container supervisors. On 2026-12-01, all **145 stdlib tests pass**, including real loopback HTTP/stdio tests with mocked CAD/Qt and English display/legacy document compatibility tests. Real Qt, FreeCAD, Docker and live-provider integration cannot run here because their runtimes are unavailable. The [current verification report](docs/bundled-mcp.md#verification) distinguishes these limits.

| Suite | What it covers | Result |
|---|---|---|
| `tests/test_llm.py` | prompt, stream parsers (Ollama NDJSON, OpenAI SSE), argument repair, tool calls leaked as text, history compaction, thinking modes | 31 / 31 |
| `tests/qt_test_agent.py` | local agent loop against a fake Ollama server: steps, stop, gates, nudges, vision bridge, prewarm | 61 / 61 |
| `tests/qt_test_backend.py` | CLI providers with fake executables: event parsing, errors, auth checks | 36 / 36 |
| `tests/qt_test_ui.py` | the panel offscreen, dark and light themes: every provider, conversation rendering, attachments, stop/queue, menus | 143 / 143 |
| `tests/fc_test_tools.py` | FreeCAD tools in `freecadcmd`: run/rollback/undo, timeouts, parameters, backups, verification, helpers | 78 / 78 |

Run the Qt/FreeCAD suites with FreeCAD's Python (`QT_QPA_PLATFORM=offscreen`, and a temporary `FREECAD_USER_HOME`); see each file's header. Run the stdlib suite with `python -m unittest discover -s tests -p 'test_*.py' -v`. GitHub Actions is configured for Linux, Windows, Intel macOS and Apple Silicon macOS with Python 3.11–3.13; it does not launch FreeCAD or verify sandbox installations.

## Security

The agents run **Python code inside your FreeCAD session** with your user's permissions.

- **Claude Code:** only the `freecad` MCP server is loaded (`--strict-mcp-config`); shell/edit/web tools are disallowed.
- **Codex:** runs with the `read-only` sandbox; only the `freecad` tools are pre-approved. MCP tools can still modify FreeCAD with your user's permissions. Plan mode blocks Python execution and parameter edits at the bridge, regardless of the model's instructions.
- **Antigravity:** only `mcp(freecad/*)` is allowed.
- **Local:** tools run in-process; each step is a FreeCAD transaction (rolled back on error), infinite loops are stopped, and nothing is sent anywhere except the model server you configure.

Keep backups of important files. Codex and the local provider share the backup/autosave preferences under **Local AI → Safety**; a backup is created on the first modifying action when enabled.

Optional **Flatpak host execution runs commands with your host account's permissions**, including access to host files, network and provider credentials. It requires explicit addon consent plus OS permission; no sandbox restrictions are bypassed silently. Read [Flatpak setup and security](docs/platform-support.md#flatpak-choose-the-execution-environment-explicitly) before changing any permissions. MCP stays on loopback by default. Diagnostic reports redact secrets and exclude credential files and full environments.

Docker daemon access can confer host administrator privileges. Share only a dedicated workspace and the provider profiles you choose; no Docker socket is needed inside the container. Read-only Codex sandboxing remains enabled. See [Docker security and cancellation behavior](docs/docker-codex.md#files-working-directories-and-cancellation).

## Troubleshooting

- **The panel doesn't appear at startup.** Check `<FreeCAD user data>/chatcad_startup.log`. Note that with a `package.xml`, FreeCAD 1.x only runs `InitGui.py` for content declared as `<workbench>` (this addon does that, without creating a workbench).
- **Codex says the FreeCAD tools are unavailable.** Restart FreeCAD after updating, test **python** and **Test MCP connectivity** in System diagnostics, or use Docker's **Test connection**. Confirm shared loopback networking and descriptor/workspace access. No separate addon or uvx is needed. A bridge health check does not replace a real tool request.
- **Claude/Antigravity cannot start MCP or uvx reports missing cached packages/Python.** Check the external MCP addon in the current profile and run `uvx --python ">=3.12" freecad-mcp --help` manually in the provider's environment. These integrations retain offline MCP startup.
- **A tool works in a terminal but is missing in FreeCAD.** Use the executable path override and Test button in System diagnostics. Choose the correct local/Flatpak host scope. See the [platform troubleshooting guide](docs/platform-support.md#diagnostics-and-troubleshooting) for permission and library errors.
- **Docker Codex cannot connect.** Use its Test connection report to distinguish Docker/socket permission errors, absent/stopped containers, missing container Codex/Python/login, shared-mount problems and bundled bridge failures. See [Docker troubleshooting](docs/docker-codex.md#sandbox-troubleshooting).
- **Remote Ollama answers `403`.** Use the server's IP address instead of a host name (see [Local models](#local-models)).
- **Remote Ollama times out although it's running.** Windows may have created *Block* firewall rules for `ollama.exe` (when its network prompt was dismissed). Prefer `tailscale serve` as above, which needs no firewall rule.
- **FreeCAD started from a packaged app sees a different profile.** Use `FreeCAD.getUserAppDataDir()` in the actual FreeCAD session to find its `Mod` directory. Sandboxed, portable and versioned installations can use different directories from an ordinary terminal.
- **Logs:** last CLI turn in `<FreeCAD user data>/chatcad_last.log`; attachments in `<FreeCAD user data>/chatcad_anexos/`.

## Credits

Original Chat CAD project by [Vittuu](https://github.com/Vittuu/freecad-chatcad). Original attribution and the LGPL-2.1 license are retained.

- [freecad-mcp](https://github.com/neka-nat/freecad-mcp) by neka-nat: the external server retained for Claude Code and Antigravity; earlier Codex versions used it too.
- UI inspired by the agent sidebar of [OpenChatCut](https://github.com/0xsline/OpenChatCut).

## License

[LGPL-2.1](LICENSE), the same license as FreeCAD.

---

## Quick start

**Chat CAD** is an AI agent panel inside FreeCAD. Describe a part, click a face or draw on the 3D view, and the agent models it **parametrically** (dimensions live in the **Parameters** spreadsheet; adjust them and press `Ctrl+R`).

**Agents:** Claude Code, Codex and Antigravity (using your existing login), or **local AI** through Ollama on your computer or another computer of yours with a GPU (via Tailscale; see *Local models*).

**To get started:**
1. Install FreeCAD 1.1.4+ and clone this fork into `Mod` beneath `FreeCAD.getUserAppDataDir()`; restart. The panel opens on the left (`Ctrl+Shift+Space` toggles it). Follow the [platform guide](docs/platform-support.md) for your distribution.
2. **Codex:** use a logged-in native Codex with Python 3.9+, or configure your existing Docker container using the [Docker guide](docs/docker-codex.md). Chat CAD provides its own tools. **Claude/Antigravity:** install uv and the separate FreeCAD MCP addon, prepare the offline MCP cache, then authenticate the CLI as described under *Requirements*. Test paths and MCP in System diagnostics.
3. **Local AI:** install [Ollama](https://ollama.com) and a model with tool support (e.g. `ollama pull qwen3.5:9b`). Use the panel's gear button to choose the server, vision model, reasoning mode and whether to unload the model after each response.

> **Local AI is not ready for real parts yet.** It is integrated and works, but the original tests of local models (qwen3:8b, qwen3.5:9b and qwen3.8:27b, on a laptop CPU and desktop GPU) succeeded only on simple parts. **Every real part failed**, even when requested one feature at a time. For real work, use Codex, Claude Code or Antigravity.

**What the original tests showed** (images of each result under *Tests*): Codex was fastest and most faithful (a holder matching the original in 6 minutes); Claude Code also reproduced the shape; Antigravity looked correct, but numerical checks found the back plate was only 1 mm thick behind the basket. A GPU improves local AI speed (10 to 16 times faster), not reasoning.

Originally tested on Windows 11 with FreeCAD 1.1.4. Alpha version: bug reports and contributions are welcome!
