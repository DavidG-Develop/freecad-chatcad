# Platform support and installation

Created 2026-11-30. Original Chat CAD by Vittuu; LGPL-2.1. See the [development and verification report](platform-development.md) for the audit, file inventory and test evidence.

Modified 2026-11-30: Codex supports Docker on Linux and uses Chat CAD's bundled MCP bridge. See the [Docker setup/security guide](docker-codex.md) and [current bridge report](bundled-mcp.md). The native/distribution statuses below are unchanged; Docker and actual FreeCAD runtime integration remain unverified.

Chat CAD targets **FreeCAD 1.1.4 and newer compatible versions**. It adds no Python package dependencies. Codex needs its CLI and a runnable Python 3.9+ for the bundled adapter; uv/uvx and the separate FreeCAD MCP addon are needed only for Claude/Antigravity. The addon never installs software, edits provider credentials or grants operating system permissions automatically.

## Compatibility matrix

These statuses describe this revision, not historical upstream results. **Verified** means an actual FreeCAD session on that installation passed the manual procedure below. No installation currently meets that standard in this development environment.

| Environment | Status | Evidence and limits |
| --- | --- | --- |
| Linux native: APT/distribution packages/source | Partially supported | Real disposable processes tested on Ubuntu 24.04.4, including Unicode, stdin, streaming, timeouts and descendant cleanup. FreeCAD itself was unavailable. Package vs source is intentionally reported as native-or-source. |
| Ubuntu 24.04, FreeCAD Flatpak | Experimental; primary manual test target | Detection, consent, permission failures and command construction mocked; Linux host supervision exercised through a simulated transport. No actual Flatpak session or permission probe was run. |
| Linux AppImage | Experimental | Bundled environment cleanup tested with synthetic paths. No actual AppImage or FreeCAD session was launched. |
| Snap, strict/unknown confinement | Experimental, limited | Confined tools may work if allowed by the package. Host CLI execution is unavailable. HTTP AI depends on connected network interfaces. Detection/denial paths mocked only. |
| Snap, classic/devmode | Untested | Direct execution is attempted within actual permissions. No Snap installation was available. |
| Windows standard installer | Untested in this phase | Native, npm/WinGet discovery and wrapper contracts mocked on Linux. Actual Job Objects, login windows and FreeCAD need Windows tests. Upstream Windows 11 results predate these changes. |
| Windows portable | Untested | Portable markers and user-directory APIs covered by synthetic tests; actual portable layout still needs verification. |
| macOS application bundle, Intel | Untested | Bundle/Homebrew/environment contracts mocked; no macOS session run. |
| macOS application bundle, Apple Silicon | Untested | arm64 detection and Homebrew paths mocked; no architecture-specific executable or FreeCAD session run. |
| Other/unknown installations | Untested | Runtime information and manual paths remain available; no unsupported host bypass is attempted. |

The GitHub Actions matrix covers Linux, Windows, Intel macOS and Apple Silicon macOS with Python 3.11–3.13. It runs stdlib tests and disposable child processes, without FreeCAD, real Qt, providers or sandbox distributions. It has been configured, **not executed here**; even a passing run would not verify the corresponding FreeCAD package.

## Install the addon in the correct profile

Open FreeCAD's **View → Panels → Python console** and inspect the actual directory:

```python
import FreeCAD
print(FreeCAD.Version())
print(FreeCAD.getUserAppDataDir())
print(FreeCAD.getHomePath())
```

Place the repository folder, containing `InitGui.py` and `package.xml`, inside **`Mod` beneath that user data directory**. Use your English-first fork's clone URL; `https://github.com/Vittuu/freecad-chatcad` is the original upstream repository. The same rule applies to portable, sandboxed and versioned profiles. A terminal's home directory may refer to a different profile. Restart FreeCAD; toggle the panel with `Ctrl+Shift+Space`.

Alternatively, add your fork's URL and branch under **Edit → Preferences → Addon Manager → Custom repositories**, then install Chat CAD. macOS may place Preferences in the application menu. Keep the original project name and LGPL notices.

Use FreeCAD's user directory APIs rather than assuming `%APPDATA%`, `~/.local/share`, an AppImage mount or a Flatpak app ID. User configuration/data paths and addon location appear in **Settings → System diagnostics**. Existing local AI, provider and model preferences are retained; new execution preferences use a separate `Plugins/ChatCAD/Platform` group.

## External dependencies

Install and authenticate the tools you choose using their own instructions: [Claude Code](https://docs.claude.com/en/docs/claude-code), [Codex](https://github.com/openai/codex), [Antigravity CLI](https://antigravity.google/docs/cli), [uv](https://docs.astral.sh/uv/getting-started/installation/) or [Ollama](https://ollama.com). Use packages appropriate to your operating system and CPU. Chat CAD does not install or update them. Gemini CLI is discoverable/testable for diagnostics; it is not an additional chat provider.

**Codex:** authenticate with `codex login` and make Python 3.9+ runnable alongside it. Configure the **python** executable override if automatic discovery fails. Docker uses its own Python executable setting. The bundled adapter needs no pip/uv install or separate FreeCAD addon. Test MCP connectivity inside Chat CAD after restarting FreeCAD.

**Claude Code and Antigravity:** install `addon/FreeCADMCP` from [freecad-mcp](https://github.com/neka-nat/freecad-mcp) into the **same FreeCAD profile's `Mod` folder**. Restart, switch to **MCP Addon**, and enable **FreeCAD MCP → Auto-Start Server**. Prepare its Python environment explicitly in a terminal in the **same execution environment as the AI CLI**:

```bash
uvx --python ">=3.12" freecad-mcp --help
```

That manual command may download the MCP package and a compatible Python. Review it before running it. Claude/Antigravity requests generated by Chat CAD use `uvx --offline --python ">=3.12" freecad-mcp --host 127.0.0.1`, so missing cached dependencies fail rather than triggering installation. After uv, Python or MCP updates, repeat preparation yourself. Codex does not use this external package or cache.

Claude and Codex receive addon-owned per-request MCP configuration. Existing provider configuration and user-defined servers are never rewritten. Claude retains its existing strict per-request server isolation. Antigravity retains its existing **user-managed MCP registration**; in the provider's environment, register the resolved uvx path, for example:

```bash
agy mcp add freecad -- /absolute/path/to/uvx --offline --python ">=3.12" freecad-mcp --host 127.0.0.1
```

Replace the example path. Inspect existing registrations first to avoid replacing your own `freecad` entry. Keep existing servers and credentials. Antigravity's headless permissions must allow `mcp(freecad/*)` as described in the README; merge that entry into existing settings rather than replacing the file.

The local HTTP provider needs neither uvx nor MCP. Start Ollama or another OpenAI-compatible server yourself, configure its address on the **Local AI** tab, and test the connection. **Start Ollama** uses a managed child when a runnable Ollama executable is available; an already running server is left alone. Sandboxed installations can instead connect to a separately started host service when permitted.

### Native Linux and AppImage

Install dependencies for your normal user, authenticate in a terminal, then open FreeCAD from the desktop and test discovery. Common user-local and Node version-manager directories are searched even when the desktop PATH is sparse. No interactive shell profiles are executed.

AppImage child processes receive a copy of the environment with FreeCAD/AppDir entries removed from PATH, library, Python, Qt and QML paths. AppImage markers and LD_PRELOAD are removed for children. Unrelated user paths are preserved. FreeCAD's own environment is never changed. If a provider still reports missing/incompatible libraries, inspect its standalone installation and report the diagnostics; do not delete FreeCAD's libraries.

### Windows, including portable installations

Use the standard provider installers or npm global packages for your Windows user. The resolver searches PATH, user-local binaries, npm prefixes, WinGet, Scoop and common Node manager directories. Paths containing spaces and Unicode are supported. Standard Codex/Claude/Gemini npm wrappers are invoked through their Node entry points when available, avoiding cmd expansion of prompt text.

Generic `.cmd`/`.bat` wrappers accept only safe arguments. A wrapper that requires shell metacharacters produces an explicit error; select a native executable or standard npm installation. Do not paste a full command with flags into the executable field. Use FreeCAD's reported user data directory for portable installations instead of writing into the application bundle.

### macOS, Intel and Apple Silicon

Use a provider build matching the Mac's architecture. GUI-launched FreeCAD may lack terminal PATH changes; the resolver also searches `/opt/homebrew/bin`, `/usr/local/bin`, user-local bins and Node manager directories. Use a manual override for custom prefixes. Bundled FreeCAD Python/Qt/framework library paths are removed only from child environment copies. Login can open Terminal through a fixed AppleScript with quoted arguments; if terminal automation is denied, log in manually and click **Check again**. Both CPU architectures require actual FreeCAD tests.

## Flatpak: choose the execution environment explicitly

Two arrangements are possible:

1. Install runnable provider tools and their dependencies inside the sandbox, and use **Inside FreeCAD environment**. Host execution consent is unnecessary.
2. Install and authenticate the provider and its dependencies on the host, enable host execution explicitly, and select **Flatpak host** for the provider. Codex needs host Python 3.9+ for Chat CAD's bundled adapter; Claude/Antigravity need host uvx/MCP. Their children connect to the corresponding desktop bridge through shared loopback.

Docker Codex is another explicit execution environment: see [Docker Flatpak setup](docker-codex.md#flatpak-setup). It uses host Docker and container Codex/Python, rather than host Codex/Python.

**Security:** host commands run with your ordinary host account's access to files, network and provider credentials. FreeCAD's filesystem sandbox does not constrain those commands. The `org.freedesktop.Flatpak` D-Bus permission allows powerful host execution beyond this addon. Review the [official flatpak-spawn documentation](https://docs.flatpak.org/en/latest/flatpak-command-reference.html#flatpak-spawn) before granting it. The addon never adds D-Bus, filesystem, network or elevated permissions.

Open **Settings → System diagnostics**, read the security explanation, and check **Allow commands to run outside the FreeCAD Flatpak sandbox on the host** only if you choose that capability. Checking it authorizes host tests within the dialog; **Save** persists consent. The OS permission must independently permit host execution. Refresh performs a bounded `flatpak-spawn --host --watch-bus` probe. Turning consent off and saving stops the active request and prevents future host commands; already owned groups may still receive cleanup signals to avoid orphans.

From your **host terminal**, inspect permissions using the actual app ID shown by diagnostics (this is an example):

```bash
flatpak info --show-permissions org.freecad.FreeCAD
```

If you explicitly choose to permit host execution after reviewing the implications, the narrowly named D-Bus override is:

```bash
flatpak override --user --talk-name=org.freedesktop.Flatpak org.freecad.FreeCAD
```

This is a manual, optional administrator/user decision, not an addon installation step performed automatically. Restart FreeCAD and refresh diagnostics. If policy still denies the probe, use sandbox tools or native/AppImage FreeCAD. Do not grant broad `--filesystem=host` or `--filesystem=home` permissions as a workaround. Review existing permission records before altering or removing them.

Host CLI and sandbox CLI authentication are separate. Authenticate on the host for host execution; no credential files are copied across. Host PATH is probed separately, expanded with common tool directories and the selected executable's directory. Secret environment overrides are never put into flatpak-spawn arguments; configure host authentication in the host environment instead.

The host must provide `/usr/bin/env`, `/bin/sh`, util-linux `/usr/bin/setsid`, and `/bin/kill`, in addition to the provider dependencies. A random control header identifies the process group for cancellation; provider stdin/stdout/stderr remain available. `--watch-bus` adds cleanup when the proxy disappears, and normal cancellation/shutdown terminates the host group.

### Flatpak paths and MCP

Host processes cannot use sandbox `/app`, `/usr`, `/tmp` or `/var/tmp` paths. Save documents into a host-visible user directory or a portal-exported location and test it; do not use sandbox-private temporary document directories as the provider working directory. `/run/host/...` aliases are mapped explicitly where applicable. No other path visibility is assumed.

Chat CAD writes unique MCP JSON files and stages host image attachments under the FreeCAD **user data** directory, in private addon-owned folders. Host readability and the working directory are checked before launch. If the profile uses an alias that the host cannot read, the error explains the failure; use an accessible profile/document location or sandbox tools. It never copies authentication settings or grants filesystem access. Addon-created session/staging files are removed on normal shutdown; after a crash, remove stale files only while FreeCAD is closed.

Codex and its adapter Python must run in the same namespace. Its per-turn descriptor is private and host-visible, and its connection reaches Chat CAD's authenticated ephemeral loopback listener. Shared networking is required for host execution. No XML-RPC addon or port 9875 is involved. Docker uses the dedicated shared workspace for descriptor/attachment staging.

For Claude/Antigravity, the provider and uvx must run in the same namespace. The separate FreeCAD MCP addon remains inside FreeCAD. Host MCP requires a shared network namespace so that `127.0.0.1:9875` reaches FreeCAD; the runtime checks Flatpak metadata and fails if this is unavailable/unknown. Review networking permissions externally if needed. Keep the listener on loopback; do not expose port 9875 to an external interface. In the freecad-mcp CLI, `--host 127.0.0.1` selects its RPC target, not a public listener. See [upstream MCP implementation](https://github.com/neka-nat/freecad-mcp/tree/main/src/freecad_mcp).

If Claude/Antigravity use upstream `FREECAD_MCP_TOKEN` authentication, configure matching credentials for FreeCAD's MCP addon and the provider/MCP environment yourself. Codex's bundled bridge uses an independent per-turn capability. Diagnostic reports omit tokens.

## Snap confinement

Runtime detection reads Snap markers and confinement metadata. Strict/unknown confinement permits only actions allowed by the Snap; seeing a host path does not imply execution permission. There is no supported flatpak-spawn equivalent used for Snap and no escape mechanism is implemented. See [Snap's confinement model](https://snapcraft.io/docs/explanation/security/snap-confinement/).

The existing MCP architecture could connect a separately configured host CLI/MCP client to a running FreeCAD RPC addon over loopback, if Snap network interfaces and the addon permit it. That is an external/manual integration; it does not let Chat CAD spawn a host CLI from strict confinement. Use the local HTTP provider with a permitted host server, or native/AppImage FreeCAD for panel-driven host CLI requests. Do not disable confinement or expose MCP publicly to make the panel work. Classic/devmode installs still need direct execution tests; full Snap compatibility is not claimed.

## Diagnostics and troubleshooting

The gear button is available for every provider; narrow panels have **Settings and system diagnostics…** under **More options**. The **System diagnostics** tab shows OS/architecture, FreeCAD/addon versions, installation/sandbox status, execution mechanisms, directories, executable paths/scopes, versions and permission problems.

- **Refresh diagnostics** probes executable versions in background workers; allow it to finish. It never installs missing tools.
- **Test** checks one executable with `--version`. An existing file alone is a candidate, not a validated installation.
- **Test MCP connectivity** for Codex runs the bundled Python adapter's read-only health check in its execution environment. Other providers retain the read-only XML-RPC `ping` to loopback:9875. Neither test makes an authenticated model request or executes CAD tools; verify those with a real request.
- **Copy report** copies redacted JSON. Reports exclude full environments, auth files and prompts; known secret values, secret-shaped fields, bearer tokens and credential URLs are redacted. Review paths and any externally printed version text before sharing.
- Enter an executable **path only** to override discovery. Blank means automatic. PATH, user-local, npm, Node managers and Homebrew are searched; custom shell functions/aliases are not executables. Select the correct local/host scope. A broken explicit override fails without silently selecting another tool.
- **File exists, cannot start:** test the dependency's own runtime, executable bit, architecture, sandbox scope and permissions. GUI environments differ from terminal environments. Automatic scope tries a host candidate only when no local candidate exists and host consent is present; validation failures remain visible. Choose host scope explicitly if needed.
- **Codex MCP cannot start:** restart FreeCAD after updating; test Python 3.9+, descriptor/workspace access and shared loopback connectivity. Docker has a separate Python setting. No uvx cache or external MCP addon is needed.
- **Claude/Antigravity MCP cannot start:** prepare the offline uvx cache in the provider's environment, confirm the separate MCP addon is enabled in the active profile, and run both the ping and a real tool request. Existing user-defined MCP entries remain intact.
- **Codex model list shows Default:** initialize Codex's model cache; `CODEX_HOME` is honored locally. Host-only caches are not read through the sandbox, so the account default is used with a diagnostic explanation.
- **A request times out:** adjust the CLI timeout (default 1,800 seconds) in diagnostics. Discovery/version/auth checks have separate short deadlines. Cancel remains available during discovery and execution.

## Required manual runtime verification

For **each installation and architecture** in the matrix, record FreeCAD/provider versions, packaging, permissions, report and results. Test on copies of documents using an isolated user profile and non-sensitive prompts.

1. Launch FreeCAD 1.1.4 from the desktop, not an already configured shell. Confirm detected OS, CPU, package, directories and executable scopes. Repeat with a sparse PATH, a manual path, spaces/Unicode, and a missing/unrunnable tool.
2. Refresh, test each selected executable, copy a report, and confirm no tokens/credentials appear. Verify original provider settings, auth files and user-defined MCP entries are byte-for-byte unchanged.
3. Authenticate each existing CLI provider. Test the login window or manual terminal fallback. For Codex, test the bundled bridge and a real `get_document`/modeling request. For Claude/Antigravity, initialize the external MCP addon and test ping plus a real tool request. Confirm streamed steps/results, follow-up sessions, Plan mode and image attachments.
4. Create a simple parametric part, adjust a parameter, undo/redo, and reopen a saved document. Exercise the existing local Ollama/OpenAI-compatible workflow, selection and vision. Model quality requires separate evaluation from transport compatibility.
5. Cancel during executable validation, MCP startup, active generation and a tool request. Start another conversation immediately, close the panel, and quit FreeCAD during a request. Inspect the OS process tree for leftover provider, uvx, Python and MCP processes. Repeat after normal completion and timeout.
6. For Flatpak, test consent off, consent on with D-Bus denied, consent on with permission allowed, and revocation during a request. Confirm host vs sandbox PATH/auth separation, shared-loopback behavior and rejection of private paths. Test real attachments, a portal document, and a host-inaccessible profile. Do not broaden permissions to hide failures.
7. For AppImage, test a provider requiring its own Python/Node/native libraries while FreeCAD still runs normally. For strict Snap, confirm blocked operations give diagnostics and local HTTP works only with permitted interfaces. Record unsupported actions.
8. On Windows test native and npm providers, portable profiles, cancellation/quit Job Object cleanup and login consoles. On both macOS CPUs test Finder launch, Homebrew/custom prefix, bundle library isolation and Terminal automation denial.

Only promote an environment to verified after these checks pass on that actual distribution. Record failures and required permissions alongside successes.
