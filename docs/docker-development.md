# Docker execution development report

Created 2026-11-30. Original Chat CAD by Vittuu; LGPL-2.1, copyright and attribution preserved. Setup and manual runtime procedures are in the [Docker Codex guide](docker-codex.md).

Modified 2026-11-30: historical report for the initial Docker phase. The later [bundled bridge report](bundled-mcp.md) supersedes its Codex uvx/external MCP requirements and test counts. Codex now uses Chat CAD's own tools with Python 3.9+; Claude/Antigravity retain external MCP.

## Audit and architecture

The repository already had one Codex provider, per-invocation MCP command overrides, stdin prompts, JSON event parsing, in-memory conversation/resumption state, asynchronous Qt process signals and a centralized native/Flatpak process owner. However, discovery/authentication still assumed a native CLI; model discovery read a host cache; image paths and active-document working directories referred to the desktop; and killing a Docker client would not establish ownership of the processes created by Docker Engine.

The implementation reuses the provider and process layer:

- **Execution boundary:** `NativeEnvironment` and `DockerEnvironment`, selected through `RuntimeService.execution(tool)`, supply candidates, preparation, commands, paths, invocation resources, model metadata, login instructions and diagnostics. Native remains the default. Only Codex exposes Docker selection. A future environment can implement this interface without duplicating Codex's event parser or argument protocol.
- **Provider behavior:** Codex retains stdin prompts, first/resumed session arguments, model selection, Plan mode, developer instructions, per-invocation MCP overrides and `sandbox_mode="read-only"`. Docker uses the configured container Codex/uvx names or paths; native executable overrides remain separate. Existing provider config/auth files and MCP entries are never rewritten.
- **Process ownership:** the Qt adapter still validates/prepares and waits on workers, with independent streaming readers and queued stdin. Generic lifecycle hooks attach invocation ownership to the existing process manager. Normal completion, startup failure, cancellation, timeout and shutdown close resources. Linux Docker has its own container-side stdlib supervisor, random identity, start-time-checked process records, descendant scanning and child subreaping. This covers MCP/sandbox descendants that create new process groups. Targeted cancellation uses a second Docker exec; host client termination alone is not treated as sufficient.
- **Fallback lifetime:** an addon-owned shared-workspace heartbeat provides an independent stop path; cancellation removes the lease immediately where possible, while a lost host/mount stops refreshing it and expires within 12 seconds. Short checks use internal deadlines. Cleanup uses a captured, previously approved bridge even after addon consent revocation. Active conversation IDs are guarded across requests in the addon process, including cleanup grace periods; independent external clients/FreeCAD instances must not resume the same conversation concurrently.
- **Linux/Flatpak:** existing AppImage child-environment cleanup and executable discovery are reused. Flatpak Docker always goes through the explicit host bridge for discovery, checks, model cache, execution and cleanup. A local Linux Engine Unix socket and inspected container ID are pinned; remote Docker contexts are rejected because their loopback would target another desktop. No permissions or containers are changed automatically.
- **Filesystem boundary:** only addon-owned files are staged under a dedicated shared directory. Translation resolves containment and rejects traversal/symlink escape. A two-way nonce marker verifies the actual mounted directory, including Flatpak aliases. Container-private image aliases avoid comma splitting. Docker's cwd is always the configured container workspace; desktop document operations stay with FreeCAD MCP. Normal cleanup removes only known addon-created files/links, preserving unexpected files.
- **Diagnostics/settings:** Codex has Native/Docker selection, editable running-container list, workspace/tool fields and independent connection tests. Docker fields are hidden in Native mode. The tests distinguish Engine/container state, dependencies, authentication, shared access and XML-RPC connectivity. Reports exclude provider auth/config/environment dumps; successful authentication output is replaced with a state-only message. Last cleanup issues remain available in diagnostics.

The existing platform preference group gains only new fields (`CodexExecution`, `DockerContainer`, `DockerWorkspace`, `DockerSharedWorkspace`, `DockerCodexExecutable`, `DockerUVXExecutable`) and an optional Docker executable override. Existing settings, provider keys, document/tool identifiers and stream schemas remain unchanged. No Python dependency is added. FreeCAD's existing modeling/local-agent modules and package metadata are unchanged.

The separate upstream MCP addon uses desktop XML-RPC, default loopback port 9875, while Codex speaks stdio MCP to its own child in the container. A loaded listener's actual port is observed when available; custom ports are reported incompatible with the currently fixed upstream MCP client port. No fictitious HTTP MCP URL or unsupported CLI port flag is generated. Authentication comes from the container's existing environment/profile; no Docker socket is mounted into the container.

## File inventory

Every change/addition below is dated **2026-11-30**, with source modification/creation notices. LICENSE, original author/copyright, project name, package version and metadata remain unchanged.

| File | Change |
| --- | --- |
| chatcad_execution.py (new) | Execution environments, Docker discovery/checks, local socket/container pinning, path translation, staging, invocation/session ownership, model cache, manual login and errors |
| chatcad_container.py (new) | Container-side stdlib supervisor, control records, subreaping/descendant cleanup, lease/deadline enforcement and owned-link cleanup |
| chatcad_execution_ui.py (new) | Native/Docker settings group, editable container list, workspace/tool fields and test actions |
| chatcad_backend.py | Reuse Codex through the execution interface; asynchronous container catalog; invocation-aware builder/runner and conversation guards |
| chatcad_process.py | Execution preparation/commands and guaranteed invocation cleanup in the existing Qt adapter |
| chatcad_platform.py | New preferences, Docker executable support, lifecycle hooks, bounded cleanup, loaded XML-RPC port and environment-aware diagnostics |
| chatcad_diagnostics.py | Execution settings integration, container refresh/connection tests, host Docker routing and last cleanup issues |
| chatcad_panel.py | Appropriate settings tab, Codex execution visibility and manual container login command |
| chatcad_settings.py | Expose the existing tab selector for provider-appropriate opening |
| chatcad_theme.py | Follow-up settings palette isolation, explicit themed popup lists and visible diagnostic dropdown chevrons |
| chatcad.qss | Follow-up page-scoped settings colors, tab/scroll/group styling and editable dropdown contrast |
| tests/test_execution.py (new) | Docker/native/Flatpak contracts, settings, paths/staging, dependency/auth failures, engine/container state and real Linux helper lifetime tests |
| tests/test_provider_contracts.py | Same Codex builder in Docker, first/resumed sessions, images, Plan mode and read-only sandbox |
| tests/test_qt_adapter_mock.py | Preparation failure and simulated Docker Codex streaming/resumption through the actual adapter/backend |
| tests/qt_test_ui.py | Native/Docker field visibility, values and container selection assertions |
| examples/docker/Dockerfile (new) | Explicit-build Ubuntu 24.04 example with Codex, uv/uvx, Python, Git, certificates, Bubblewrap, persistent-profile/workspace layout and matched UID/GID |
| README.md | Fork installation URL, execution setup, security, diagnostics and current report links |
| docs/docker-codex.md (new) | Docker/native setup, mounts, host networking, Flatpak permissions, login, paths, cancellation, sandbox diagnostics and manual verification |
| docs/docker-development.md (new) | This audit, architecture, inventory, evidence and remaining limits |
| docs/platform-support.md | Link to Docker environment guidance without promoting unverified distribution status |
| docs/platform-development.md | Identify the earlier report as historical and link this revision |

The existing GitHub Actions Linux/Windows/macOS matrix automatically discovers the new `test_*.py` suites. No workflow or dependency change is needed. CI was not run from this environment.

A user screenshot exposed mixed light native controls/dark backgrounds, low-contrast labels and vertically stretched forms. The follow-up applies explicit palettes and page-scoped styling, forces themed list-view popups, preserves visible chevrons, and keeps forms top-aligned. The existing Qt UI suite now checks these properties; actual rendering of the fix still requires FreeCAD/PySide, unavailable here.

## Automated and runtime verification

Environment: Ubuntu 24.04.4 container, x86_64, Python 3.12.3. As in the earlier phase, a temporary launcher outside the repository uses the already installed Python shared library. No system software or addon dependency was installed. Docker Engine/CLI, Flatpak, Snap, FreeCAD and PySide are unavailable.

```bash
python3 -W error::ResourceWarning -m unittest discover -s tests -p 'test_*.py' -v
python3 -m compileall -q .
git diff --check
```

| Check | Result |
| --- | --- |
| Full stdlib suite | **116 tests passed** |
| New execution suite | 17 mocked/native-contract tests and four real disposable Linux supervisor tests passed |
| Existing language/parser and platform suites | 33 and 34 tests passed |
| Existing shared process suite | 12 tests passed |
| Provider builders extracted without Qt | Seven tests passed, including Docker first/resumed argument contracts |
| Actual Qt adapter/backend with a mocked queued-signal loop | Nine tests passed, including simulated Docker tools/messages/images/Plan/resumption; this is not a Qt runtime test |
| Python syntax/compilation | All 28 Python files compiled; also parsed with Python 3.9 grammar |
| License/metadata/modeling/local-agent/startup comparison | Unchanged relative to the platform-phase baseline; existing CLI system/Plan instructions and safety flags preserved |
| Documentation links and patch whitespace | Passed |
| Real Qt agent/backend/UI suites | Attempted; blocked at missing PySide6 import |
| FreeCAD geometry/live-provider suites | Attempted with Python; blocked at missing FreeCAD import; no live model contacted |
| Docker image build, Docker Engine integration, actual Flatpak/FreeCAD or authenticated Codex/MCP modeling | **Not run** |

The real Linux tests run the actual supervisor and disposable Python descendants without Docker. They cover stdin/streams and staged images; cancellation with an unrelated session left alive; new process groups; normal-exit descendant cleanup; heartbeat loss; and a separate simulated remote invocation after client cancellation while cleanup commands are unavailable. The mocked Qt test exercises the actual existing Codex provider/runner with a fake CLI and a simulated Docker transport. These tests do not establish Docker Engine, PySide, FreeCAD geometry, provider auth or distribution compatibility.

## Remaining limitations and manual follow-up

- Docker mode targets local Linux Engine with host networking. Actual Ubuntu 24.04 native/Flatpak FreeCAD integration and the supplied image still require the manual procedure in the setup guide. Windows/macOS native behavior is preserved and covered by existing contracts; Docker Desktop is outside this mode's supported target.
- Existing Docker security policies may block Codex's sandbox or the supervisor's subreaper facility. Errors explain the likely denial; read-only sandboxing stays enabled. No privileged mode, device access or security-policy weakening is automatic. Review actual denial logs and narrow policies before choosing a remedy.
- A live connection test verifies tools, auth state, offline cache, shared directory and XML-RPC ping, not a real model request, full stdio MCP tool call or successful sandbox initialization. Upstream CLI/MCP versions can change; validate the installed versions and consider pinning reviewed image/package versions.
- Upstream freecad-mcp currently fixes the desktop RPC client port at 9875. Custom addon ports require a compatible bridge; the report exposes that mismatch. The optional MCP token must already match in the addon/container; it is never copied or stored by Chat CAD.
- Workspace bind-mount ownership must permit the actual container UID and FreeCAD sandbox access. Rootless/user-namespace mappings need manual verification. No host home directory/parent mount or broad Flatpak filesystem grant is added.
- Normal lifetime cleanup is tested; deliberate supervisor SIGKILL, uninterruptible processes, independently delegated services and container/host failures can defeat ownership. The heartbeat is a fallback when Docker is unavailable. External/native Codex clients and separate FreeCAD instances are outside the in-process conversation guard; do not resume one conversation concurrently from them.
- FreeCAD operations already dispatched through MCP can outlive client cancellation and are not rolled back automatically by stopping Docker. Check document state before retrying a modifying operation. Crash-left private staging files need manual cleanup while no invocation uses them.
- Existing local-model geometry/quality limitations remain unchanged. No unrelated modeling, prompt-policy, UI redesign or provider feature changes were made.

Prioritize an actual Ubuntu 24.04/FreeCAD 1.1.4 Flatpak run with default-denied permissions, explicit consent and scoped grants, followed by native Linux/AppImage. Verify two-way workspace access and ownership, container-only login/models, first/resumed requests, Plan mode, images outside the shared directory and real CAD tools. Cancel/timeout/quit at startup and during tools; inspect container process trees and verify other invocations are untouched. Record image/runtime versions and results before promoting any environment to verified.
