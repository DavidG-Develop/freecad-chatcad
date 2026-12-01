# Cross-platform development and verification

Created 2026-11-30. Original Chat CAD by Vittuu; original LGPL-2.1 license and attribution retained. This report supersedes the platform findings in the historical [English-first report](english-first.md); translation decisions and retained compatibility identifiers still apply.

Modified 2026-11-30: this records the earlier platform phase. The later [Docker execution report](docker-development.md) documents current architecture, files, test counts and remaining integration checks.

Modified 2026-11-30: the [bundled bridge report](bundled-mcp.md) is now current for Codex architecture, dependencies and verification. Earlier MCP requirements below describe the original platform phase.

## Audit and original problems

The audit covered every Python module, metadata, stylesheet, documentation, fixtures and test script, including subprocess/shell calls, provider configuration, environment mutation, paths and existing FreeCAD APIs.

| Area | Original behavior | Result in this revision |
| --- | --- | --- |
| Provider discovery | Repeated PATH/WinGet/npm lookups with Windows-specific fallback patterns; file existence accepted as success | Shared runtime service searches platform directories, preserves explicit overrides, and validates before managed provider execution |
| GUI environment | FreeCAD's PATH prefix removed, while AppImage/Python/Qt/library variables could remain | Child-only environment copy removes bundled paths and preserves independent user paths |
| Processes | Independent QProcess/subprocess code; direct-child kill; no shared request deadline; detached Ollama | One process owner and Qt worker adapter, streaming, stdin, deadlines, process groups/Windows Jobs, shutdown ownership |
| GUI blocking | Antigravity synchronous model listing could block for 20 seconds | Cached menu data and managed asynchronous catalog fetch |
| Login | Separate cmd, shell and AppleScript snippets; quoting differed by platform | Fixed platform launchers with arguments as data; manual-login diagnostic when terminal execution is unavailable |
| Codex cache | Literal `~\\.codex\\models_cache.json` failed to expand on POSIX | pathlib-based local cache with CODEX_HOME; explicit host-only cache limitation |
| MCP | Windows freecadcmd.exe assumption, common overwritten addon JSON file, no namespace checks, implicit uvx downloads | Resolved paths, private unique session files, explicit offline dependency preparation, loopback target, host visibility/network checks |
| Flatpak/Snap | No explicit sandbox detection, consent, host environment or confinement diagnostics | Marker/API-based runtime detection, opt-in Flatpak host probe/execution, explicit Snap restrictions |
| Troubleshooting | Missing executables commonly presented as installation/login failures; no system report | Settings diagnostics with paths/versions, individual tests, redacted copy, actionable permission/dependency errors |

Existing FreeCAD user-directory APIs, Qt asynchronous HTTP provider, local modeling helpers, transactions/rollback, parsers, provider protocol flags and saved preferences were reused. There is no new chat provider, localization framework or dependency. Gemini CLI is an executable diagnostic target only.

## Architecture and compatibility

`chatcad_platform.py` isolates stdlib runtime detection, directories, executable candidates/validation, preferences, environment copies, command construction, MCP config and process ownership. Runtime information comes from FreeCAD APIs, environment and filesystem markers. Unknown cases remain explicit; package and source Linux builds are not guessed from executable names. User config/data/cache/temp, addon and provider working directories are separate values.

`chatcad_process.py` adapts that owner to the existing runner's signals and QProcess-shaped methods. Discovery validation and process waits execute on workers; stdout/stderr readers stream independently; queued stdin writes cannot block the GUI even if a child stops reading. Cancellation is nonblocking at the GUI call site. POSIX groups get TERM then KILL; Windows uses a kill-on-close Job Object and control-break/termination. Descendants are cleaned up on normal parent exit as well. All addon external execution, including login/Ollama/model discovery, routes through these shared modules. A global service registry participates in Qt aboutToQuit and Python atexit cleanup.

Flatpak requires both explicit addon consent and a successful OS permission probe. Host environment/public tool directories are discovered independently. A fixed setsid shell launcher passes all paths/prompts positionally, reports a nonce-tagged group PID and preserves streaming/interactive pipes. Watch-bus and group termination cover normal cancellation/shutdown; cleanup remains possible after preference revocation. No shell=True or interpolated user command is used. Generic Windows batch wrappers reject unsafe expansion characters; known npm layouts use Node directly. Terminal login remains an interactive user session on platforms whose terminal daemon owns its descendants.

`chatcad_diagnostics.py` adds a tab to the existing settings UI, with a fallback dialog if the optional local HTTP provider cannot load. Merely opening it does not execute tools. Tests/refresh run in workers. Reports use selected metadata rather than environment/auth dumps and redact secrets. Permission changes, software installation and authentication stay under the user's control.

All existing provider identifiers, stream parsers, model setting keys, local HTTP endpoints, MCP tool identifiers, document/helper names and local-agent instructions remain. FreeCAD API calls used for modeling are unchanged. New execution preferences use their own group; no existing preferences or provider configuration files are migrated. Generated Claude JSON and Codex command overrides do not overwrite user-defined MCP servers. Antigravity's existing user registration remains user-managed. The minimum declared FreeCAD version is now 1.1.4; later releases still require verification.

See the [installation guide](platform-support.md) for the compatibility matrix, platform setup, security implications and manual test procedure. No FreeCAD installation type is labeled runtime verified.

## File inventory

All modifications/additions below are dated **2026-11-30**. Existing files carry modification notices; new files carry creation/attribution notices. LICENSE, original copyright/author metadata, project name/version, fixtures and historical PNGs are unchanged.

| File | Change |
| --- | --- |
| chatcad_platform.py (new) | Detection, directory/settings service, executable discovery/validation, environment handling, host commands, process ownership, MCP, redaction |
| chatcad_process.py (new) | Qt worker/managed-process adapter, asynchronous stdin/streams, shutdown, login/background startup |
| chatcad_diagnostics.py (new) | Diagnostics UI, path/scope overrides, consent explanation, refresh/test/copy |
| chatcad_backend.py | Shared discovery/process/MCP integration, Codex cache path, async catalog, actionable failures and log redaction |
| chatcad_local.py | Shared Ollama discovery and owned startup; existing HTTP agent unchanged |
| chatcad_panel.py | Settings reachable for all providers, consent/settings refresh, shared login, visible connection diagnostics |
| chatcad_settings.py | Existing local controls in a tab plus system diagnostics; existing settings preserved |
| chatcad_widgets.py | Settings/diagnostics tooltip |
| package.xml | FreeCAD minimum 1.1.4 and dated notice; identity/license/authorship retained |
| tests/test_platform.py (new) | Synthetic OS/install/namespace/path/environment/permissions/discovery/MCP/redaction/settings tests |
| tests/test_process.py (new) | Real disposable child-process validation, streams/stdin, timeout/cancellation/descendants; simulated host transport |
| tests/test_provider_contracts.py (new) | Actual provider builders extracted without Qt; safety/session/MCP/cache contracts |
| tests/test_qt_adapter_mock.py (new) | Real adapter/backend with a queued-signal Qt stand-in; input, lifecycle and stale auth tests |
| tests/qt_test_backend.py | Fake-provider isolation for shared resolver and MCP helper signature |
| tests/qt_test_ui.py | Diagnostics/settings assertions and managed-process cleanup checks |
| .github/workflows/tests.yml (new) | Linux/Windows/Intel and arm64 macOS, Python 3.11–3.13; no FreeCAD support claim |
| README.md | Current target, installation/dependency behavior, diagnostics, status and documentation links |
| docs/platform-support.md (new) | Platform matrix, installation, troubleshooting, Flatpak security, Snap limits, manual runtime tests |
| docs/platform-development.md (new) | This audit, architecture, inventory, evidence and follow-up report |
| docs/english-first.md | Historical phase annotation pointing to current platform results |

## Verification evidence

Development host: **Ubuntu 24.04.4 container**, x86_64, Python 3.12.3 shared library. A temporary launcher outside the repository uses that already installed library; no dependency was installed into the addon or system. FreeCAD, PySide/Qt, Flatpak, Snap and AI providers are unavailable.

Run the available automated tests with a regular Python installation:

```bash
python3 -W error::ResourceWarning -m unittest discover -s tests -p 'test_*.py' -v
python3 -m compileall -q .
git diff --check
```

The stdlib suite passes **92 tests**: 33 existing language/parser tests, 34 synthetic platform tests, 12 real disposable Python subprocess tests, six extracted provider command-contract tests and seven adapter/backend tests using a mocked Qt signal loop. The host-transport test runs real Linux setsid/shell/child cleanup through a simulated flatpak-spawn script; it does **not** exercise Flatpak, D-Bus or sandbox permissions. Fake-provider tests never authenticate or send a model request. The GitHub Actions matrix is configured but was not run here.

| Check | Result on the development host |
| --- | --- |
| Stdlib automated suite, ResourceWarning treated as an error | 92 passed |
| Python syntax/compilation | All 24 Python files passed; also parsed with Python 3.9 grammar |
| Prompt/settings/metadata/artifact comparison with the English-first baseline | Existing CLI system/Plan prompts and preference groups unchanged; modeling/local-agent modules, license, fixtures and images unchanged; metadata changes limited to minimum FreeCAD 1.1.4 |
| Repository language scan | No new Portuguese prose; retained aliases/identifiers, legacy recognition patterns, fixtures and historical images remain as documented in the English-first report |
| Local documentation links and git diff --check | Passed |
| tests/qt_test_agent.py, tests/qt_test_backend.py | Attempted; missing PySide6 at import |
| tests/qt_test_ui.py, dark and light | Both attempted; missing PySide6 at import |
| tests/fc_test_tools.py, tests/live_e2e.py | Attempted with Python; missing FreeCAD at import; freecadcmd unavailable, no live model contacted |
| GitHub Actions / actual FreeCAD / sandbox distributions / real providers | Not run |

Actual FreeCAD GUI, geometry, undo/rollback, real PySide event delivery, provider authentication/model execution, real MCP stdio/tool invocation and distribution sandbox integration are **not runtime tested**. Use the manual procedure in the guide and the existing Qt/FreeCAD test scripts on machines with those runtimes. Their previous upstream pass counts in the README are historical, not current results.

## Remaining limitations and existing issues

- Strict Snap cannot launch arbitrary host tools through this addon. Local HTTP AI or an external manually configured MCP client may be feasible within connected interfaces; full Snap support is not claimed.
- Actual Windows Job Object behavior, portable layouts, npm wrappers, macOS Terminal permissions and both Mac CPU architectures require runtime tests. There is a short Windows creation-to-Job-assignment interval; deliberate immediately detached processes cannot be guaranteed owned by this implementation.
- POSIX process groups and Flatpak watch-bus/group supervision cover ordinary CLI/uvx/MCP lifetimes. Deliberately daemonized/setsid descendants, host permission revocation outside the addon, OS crashes or SIGKILL of FreeCAD can defeat cleanup. External terminals owned by a terminal daemon, especially macOS login windows, may need to be closed manually. Test actual provider behavior before promoting support status.
- Flatpak host integration requires host setsid/sh/env/kill, actual D-Bus permission, shared networking and accessible profile/document paths. It cannot make private sandbox paths host-visible. Unknown network metadata fails explicitly.
- Host-only Codex model caches are not read from the sandbox. The provider uses its account default with a diagnostic explanation. Custom shell functions and unusual manager layouts require explicit executable overrides; shell profiles are not sourced.
- MCP currently follows the existing upstream bridge at loopback port 9875. Diagnostic ping checks XML-RPC only, with optional FREECAD_MCP_TOKEN from FreeCAD's environment; it does not prove host MCP authentication or full provider tool compatibility. Ports/transports and upstream CLI contracts are not redesigned here.
- Session MCP/image files are private and removed on normal shutdown. Crashes can leave stale files, and Windows may temporarily retain open files. No credentials are written there; clear stale addon-owned files while FreeCAD is closed.
- The original complex-part failures from local models remain (historical incorrect geometry, self-referencing cut/tool links). No unrelated geometry, modeling-policy or agent-quality changes were made. The earlier Windows-only Codex cache bug and orphan-prone platform process behavior were addressed because they fall within this phase.
- Antigravity's existing version-based availability check does not prove that its account is authenticated; a real request is still required. Its MCP server registration remains manual and provider-owned.

Recommended next work: execute the documented primary Flatpak/FreeCAD 1.1.4 workflow first, then native Linux and AppImage; run Windows installer/portable and Intel/arm64 macOS sessions and publish actual reports. After that evidence, consider eliminating the Windows Job assignment race, crash-resistant host supervision, a deliberate host model-catalog interface, stale-file recovery and explicit version pinning for supported upstream MCP/provider contracts. Keep unrelated local-model quality fixes in a separate development phase.
