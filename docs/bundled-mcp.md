# Codex with Chat CAD's built-in FreeCAD tools

Created 2026-11-30. Original Chat CAD by Vittuu; original copyright, attribution and LGPL-2.1 retained. This report supersedes the Codex MCP requirements in the earlier platform and Docker development reports.

Modified 2026-12-01: fix access to Codex setup without a native CLI; rerun the suite with real loopback available.
Modified 2026-12-01: use Parameters in model explanations, status messages and UI; retain the internal spreadsheet name for compatibility.

## Setup

Update Chat CAD and **restart FreeCAD**. Codex now uses the tools already included in Chat CAD. You do not need to install/start the separate FreeCAD MCP addon or install uv/uvx for Codex. Claude Code and Antigravity keep their existing external MCP integration; their requirements have not changed.

Select **Codex → Default** in the chat model menu before opening settings. When native Codex is missing, its entries remain selectable and show **setup required** with a tooltip directing you to settings. This allows selecting Docker without installing native Codex first. The availability check still runs normally; selecting a provider does not install it or bypass execution checks.

For **native Codex**, install/authenticate Codex normally and provide a runnable Python 3.9+ in its execution environment. Select Codex, open Settings → System diagnostics and test **python** and **Test MCP connectivity**. A Python executable supplied with a FreeCAD distribution can work if it runs independently; otherwise use a normal Python installation. Set its executable path in diagnostics when discovery fails. A Windows `python` application-store alias is not sufficient unless it actually runs.

For your **existing Docker container**, keep the Codex/agent profile mounts and dedicated workspace. The container needs Codex and Python 3.9+, and Linux host networking. In Settings → System diagnostics → Codex execution choose Docker:

| Setting | Default |
| --- | --- |
| Container | `freecad_codex` |
| Container workspace | `/workspace` |
| Host shared workspace | `~/freecad_codex_workspace` |
| Codex executable | `codex` |
| Python executable | `python3` |

Use **Test connection**, then Save. Existing saved UVX executable settings are preserved for compatibility but are no longer used for Docker Codex. No `config.toml` edits, fixed ports or manually registered Chat CAD MCP server are required. An existing external MCP addon can remain installed for other clients/providers.

The [Docker guide](docker-codex.md) includes the Ubuntu 24.04 Dockerfile, mounts, login, startup/shutdown, Flatpak permission setup and sandbox troubleshooting. Chat CAD never builds images, installs software or changes user containers automatically.

## Architecture

Previously all CLI providers launched a separate `freecad-mcp` package through uvx and required a second FreeCAD addon serving XML-RPC. Meanwhile, Chat CAD already implemented its own document/Python/parameter/screenshot tools for local models. Codex now reuses that tool engine through a bundled adapter:

```text
Codex → bundled Python MCP child (stdio)
      → private authenticated loopback RPC
      → queued GUI-thread dispatcher → existing FreeCADTools
```

The same Codex provider and native/Docker execution abstraction still construct requests, deliver prompts through stdin, stream JSON events, select models and resume sessions. Each turn supplies per-invocation MCP command/argument overrides. The standalone adapter source is passed to the selected environment's Python; it does not import FreeCAD, Qt or an MCP package. Native execution uses native Python; host Flatpak execution uses host Python; Docker uses container Python. Authentication and model caches remain in the selected Codex environment.

The adapter implements newline-delimited stdio JSON-RPC, initialization/version negotiation, tool discovery, text/image results and cancellation. Diagnostics use a health-only capability and execute no CAD tools. The protocol follows the MCP [stdio transport](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports), [lifecycle](https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle) and [tools](https://modelcontextprotocol.io/specification/2025-06-18/server/tools) contracts. The internal HTTP connection is a private Chat CAD RPC protocol, not an HTTP MCP endpoint or XML-RPC service.

The GUI manager owns a persistent Python namespace per conversation, clears it when the document changes, and runs all FreeCAD operations on the GUI thread. Calls are serialized; another Codex CAD turn cannot overlap one that is active or stopping. Switching documents during a turn rejects calls until the original document is selected again. A new conversation clears the namespace. The existing process layer owns native children and Docker invocation supervisors, including MCP descendants.

## Tools and safety

The canonical tools are `run_python`, `get_document`, `set_parameter` and `view_screenshot`. Compatibility names `execute_code`, `get_objects`, `get_document_info` and `get_view` map to those tools. These aliases support common older conversation patterns, not the entire upstream freecad-mcp catalogue or every upstream argument/result shape. `get_view` supports Isometric, Front, Top and Right. Existing parameter names and helper identifiers such as `nome`, `valor`, `vista`, `param()`, `liga()` and `arestas()` stay unchanged to preserve compatibility; descriptions and instructions are English.

Codex receives instructions describing the built-in helpers and transaction ownership. Python/parameter changes use the existing transaction/rollback machinery. Backup and autosave preferences come from **Local AI → Safety** and apply to Codex too. Backups occur on the first modifying action when enabled. Autosave runs on successful turn completion when enabled; failure/cancellation does not autosave. Earlier completed steps remain undoable rather than being rolled back as a whole conversation.

**Plan mode is enforced by the bridge:** mutating tools are omitted from discovery and forged Python/parameter calls are rejected. It can inspect the document and take screenshots; changing the camera for a screenshot is allowed. Read-only Codex sandboxing remains configured on every turn, including session resumption. It does not constrain code run by FreeCAD's MCP tools: Agent-mode Python has the desktop user's permissions and can have filesystem/network effects outside a document transaction.

Queued cancelled calls are rejected. Active Python tool execution checks cancellation through the existing deadline tracer and transaction rollback; parameter edits check before committing. A native/OpenCascade operation cannot be interrupted until it returns. Timeouts never automatically replay tool calls, since a call may already have started. Inspect document state before retrying. Work delegated by arbitrary Python to independent threads/services is outside these transaction/cancellation guarantees.

## Connection and security

Chat CAD binds only `127.0.0.1` on an ephemeral port. It accepts per-turn random bearer capabilities, validates Host/content type/body size, rejects browser Origin headers and bounds concurrency, queues and response sizes. A capability identifies one conversation turn and its Plan policy. Replayed request IDs are rejected, cancellation-before-registration is retained, and capabilities are revoked when the invocation ends or is cancelled. No listener is bound to an external interface.

Capabilities are stored in unique private descriptor files, never in process command arguments, provider config files or diagnostic output. Native descriptors use the FreeCAD user data directory; Docker descriptors and attachments use an addon-owned private workspace subdirectory. Only owned files are removed. Capability files can remain after a crash, but their listener/lease has expired; remove stale addon-owned files only while no request is using them. Do not delete provider profiles or the shared workspace as a cleanup step.

Host-network Docker and FreeCAD Flatpak must share loopback networking. Flatpak host spawning additionally requires explicit addon consent and the OS D-Bus permission described in the [Docker guide](docker-codex.md#flatpak-setup). Host execution and Docker daemon access substantially expand access beyond FreeCAD's sandbox. Permissions are never granted automatically; no broad home/filesystem grant, container Docker-socket mount, privileged mode, public RPC port, X11 or device forwarding is needed by the supplied example. Strict Snap host execution remains unavailable; local execution additionally needs permission to bind loopback.

## Modified and added files

| Files | Change |
| --- | --- |
| `chatcad_bridge.py` (new) | Authenticated broker, tool schemas/aliases, validation, capabilities, bounded queues and cancellation. |
| `chatcad_bridge_gui.py` (new) | GUI-thread dispatch, conversation context, document checks and turn finalization. |
| `chatcad_mcp.py` (new) | Standalone stdlib stdio MCP adapter and health probe. |
| `chatcad_fctools.py` | Cooperative cancellation using existing deadlines/transaction rollback. |
| `chatcad_backend.py` | Per-turn bridge lifecycle and Codex-specific tool instructions. |
| `chatcad_panel.py` | Keep missing-native Codex selectable to reach Docker settings; show setup guidance. |
| `chatcad_llm.py`, `chatcad_widgets.py`, `tests/qt_test_ui.py` | English Parameters spreadsheet instructions, descriptions, tooltip and UI scenarios (2026-12-01). |
| `chatcad_execution.py`, `chatcad_platform.py` | Environment-specific Python resolution, descriptor staging/cleanup, bridge probes and Docker dependency changes. |
| `chatcad_execution_ui.py`, `chatcad_diagnostics.py` | Python setting, built-in bridge status/tests and safety-preference explanation. |
| `tests/test_bridge.py` (new) | Protocol, authentication, dispatch, safety, cancellation and adapter tests. |
| `tests/test_model_menu.py` (new, 2026-12-01) | Actual menu-builder behavior with fake Qt actions: missing-native selection, available Codex and other missing providers. |
| `tests/test_english_display.py` (new, 2026-12-01) | English spreadsheet label/readout and preservation of existing names, labels and contents with mock documents. |
| `tests/test_execution.py`, `tests/test_provider_contracts.py`, `tests/test_qt_adapter_mock.py`, `tests/qt_test_backend.py` | Updated dependency, command, session and lifecycle contracts. |
| `examples/docker/Dockerfile` | Python-based adapter, removed uv/uvx/external MCP package installation. |
| `README.md`, `docs/docker-codex.md`, `docs/platform-support.md`, this report | Updated setup, architecture, security and limitations. |
| `docs/docker-development.md`, `docs/platform-development.md`, `docs/english-first.md` | Mark earlier phase requirements/results as historical. |

Original LGPL text, author attribution, project name, metadata and existing configuration keys are retained. No Python package dependency was added. Codex gets an additional bridge-specific instruction block. Local/provider prompts now explicitly use English spreadsheet display terminology while retaining existing modeling rules, Plan restrictions and internal expression names.

## Verification

On 2026-12-01, the stdlib suite discovers **145 tests: all pass, no skips**. Tests cover existing parser/platform/native/Docker behavior plus MCP handshake, tool discovery/images, invalid/oversized JSON, GUI dispatch using fake Qt/tools, capability rejection/expiry, Plan restrictions, replay rejection, cancellation races with saturated workers, document switching, timeout behavior, descriptor privacy/cleanup, native preparation without uvx, unsupported Python rejection, Docker/Flatpak command construction, selecting Codex before native installation and English spreadsheet display/legacy document compatibility.

The HTTP handler, adapter and dispatcher are exercised together through an in-memory HTTP transport and through **three actual loopback/adapter subprocess integration tests**, with fake FreeCAD tools and Qt dispatch. Disposable Linux process/supervisor tests use actual child processes. The previous 2026-11-30 environment denied socket creation and skipped those three tests; loopback is now available and all three pass. The configured GitHub Actions OS matrix was not run here.

Actual Qt/PySide, FreeCAD, Docker, Flatpak and authenticated Codex are unavailable. No FreeCAD session, real CAD operation, Docker image build, sandbox permission change or live provider request was tested. Python syntax checks and automated contracts do not establish runtime platform compatibility. The [platform matrix](platform-support.md#compatibility-matrix) remains unchanged: Linux native partially supported; Flatpak/AppImage and Linux Docker experimental; Windows/macOS unverified; strict Snap limited.

All 34 Python files compile and parse with Python 3.9 grammar; patch whitespace and updated local documentation links pass checks. Plan instructions, tool identifiers/argument keys/view values, local model settings, metadata and LGPL license remain unchanged. The system prompts and a tool description were intentionally corrected to use English spreadsheet display terminology. The existing `qt_test_agent.py`, `qt_test_backend.py` and `qt_test_ui.py` scripts were attempted in the preceding phase and stop at missing PySide6; `fc_test_tools.py` and `live_e2e.py` stop at missing FreeCAD. Those modules remain unavailable in this session. These are unavailable runtime checks, not passing tests.

Before declaring this feature runtime-verified, use a disposable document/profile and:

1. Confirm native and Docker Codex work with uvx absent and the external MCP addon disabled. Run connection tests, then ask for document inspection, a simple part, screenshot, parameter change and an undo.
2. Resume a session, preserve Python helpers/objects across turns, attach images with spaces/Unicode/commas, and work on a document outside the shared workspace. Verify model-cache discovery and existing provider/MCP configuration files remain intact.
3. Test Plan inspection and attempted mutation, backup/autosave preferences, document switching, two simultaneous conversations, startup failure, tool timeout and Cancel during Python/native operations. Inspect both document state and process trees. Verify unrelated sessions remain alive.
4. Quit FreeCAD during a request; confirm the capability expires, owned processes stop and staged files are cleaned up normally. Exercise daemon outage/heartbeat fallback and remove only stale addon-owned crash files afterward.
5. On Flatpak, test missing host consent, missing D-Bus/shared-directory/shared-network permission, permission granted and consent revoked during a request. Confirm actionable diagnostics without expanding permissions automatically.
6. Run real Qt and FreeCAD test scripts with the target FreeCAD Python, and verify Windows/macOS native Python discovery/process cleanup separately. Recheck Claude/Antigravity with their external MCP addon and the local-model workflow.

Remaining work is runtime validation and any tool compatibility gaps found by real resumed conversations. The bundled adapter intentionally covers Chat CAD's existing local tool set; additional upstream-only tools would require a separate scoped change.
