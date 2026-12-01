# Codex in an existing Docker container

Created 2026-11-30; modified 2026-11-30 for the bundled Chat CAD MCP bridge. Original Chat CAD by Vittuu; LGPL-2.1 and original attribution retained.

Modified 2026-12-01: Codex remains selectable before native installation so Docker setup is accessible.

Codex can run natively or inside Docker. **Native remains the default.** Docker mode uses the same Codex provider, JSON parser, prompts, model choices, sessions and read-only sandbox. FreeCAD and Chat CAD remain on the desktop. Codex and Chat CAD's bundled stdio MCP adapter run in the container. **No separate FreeCAD MCP addon, uv/uvx, or native Codex is required.** The adapter uses Python 3.9+ and the standard library; it is supplied at launch without installing a package in your container.

The target is Linux Docker Engine on the same Ubuntu 24.04 host as FreeCAD 1.1.x, with `--network host`. Native FreeCAD, AppImage and Flatpak use the same environment interface. Docker Desktop on Windows/macOS, remote Docker daemons and strict Snap host execution are outside the implemented Docker target; native execution remains available as documented in the [platform guide](platform-support.md). **Actual Docker/FreeCAD/Flatpak integration is unverified here.** Tests cover mocked commands and real Linux helper processes, not an authenticated Codex container.

## Configure an existing container

The container must already be running. Chat CAD never creates, starts, stops, updates, installs packages into or removes containers. It only inspects the selected container and runs invocation-specific processes through `docker exec`.

1. Update Chat CAD in the FreeCAD profile reported by `FreeCAD.getUserAppDataDir()` and restart FreeCAD. Chat CAD provides its own CAD tools and private bridge; no other FreeCAD addon needs to be installed or started for Codex.
2. Provide a running Linux container containing **Codex CLI and Python 3.9+**. Mount a dedicated host directory read/write at the container workspace, and mount your existing Codex and agent profiles at `/root/.codex` and `/root/.agents`. Use `--network host`. Git, CA certificates and Bubblewrap are included in the example below. No Docker socket belongs inside the container.
3. Check the existing container manually:

   ```bash
   docker exec freecad_codex codex --version
   docker exec freecad_codex python3 --version
   docker exec freecad_codex codex login status
   ```

   No `freecad-mcp` package download or uvx cache preparation is needed.
4. Select **Codex → Default** in Chat CAD's model menu, even if it says **setup required**. Native Codex is not needed to select it. Open the gear button → **System diagnostics → Codex execution**. Select **Docker** and configure:

   | Setting | Default |
   | --- | --- |
   | Container name | `freecad_codex` |
   | Container workspace | `/workspace` |
   | Host shared workspace | `~/freecad_codex_workspace` |
   | Codex executable in container | `codex` |
   | Python executable in container | `python3` |

   The executable fields accept names or absolute **container** paths, not commands with arguments. Native executable overrides are separate; only Docker needs a host executable in this mode. Docker-specific fields are hidden while Native is selected. **Refresh containers** lists running containers; an editable name also supports manually selected containers. Changes persist after **Save** and FreeCAD restart.
5. Use **Test connection** before sending a request. It separately reports Docker access, container existence/running state, Python supervisor availability, host networking, Codex and Python versions, container Codex authentication, two-way shared-workspace identity/access and a read-only **bundled bridge health check from inside the container**. Missing workspace access does not prevent the executable/authentication probes from reporting their own results. Success does not prove a real model request or Codex sandbox initialization.

Versions, checks and errors are redacted in the diagnostic report. Authentication files, complete container environments and prompts are not included. Login status reports expose authentication state rather than the CLI's raw successful output. Review filenames/paths before sharing a report.

## Build an example Ubuntu 24.04 image

The [example Dockerfile](../examples/docker/Dockerfile) uses Ubuntu 24.04, Node 22, Codex, Python 3.12, Git, CA certificates, Bubblewrap and util-linux. It does not install uv/uvx or an external MCP package. It runs as the configured host UID/GID while keeping `HOME=/root`, so the requested profile mounts work without creating root-owned files in an ordinary host user's profile. Existing root-run containers are also supported if they can access the shared directory.

From this repository, **run these commands yourself** after reviewing the image/packages and mounts:

```bash
docker build -t freecad-codex:local \
  --build-arg CODEX_UID="$(id -u)" \
  --build-arg CODEX_GID="$(id -g)" \
  -f examples/docker/Dockerfile .

mkdir -p "$HOME/.codex" "$HOME/.agents" "$HOME/freecad_codex_workspace"

docker run -d --init --name freecad_codex --network host \
  --mount "type=bind,src=$HOME/.codex,dst=/root/.codex" \
  --mount "type=bind,src=$HOME/.agents,dst=/root/.agents" \
  --mount "type=bind,src=$HOME/freecad_codex_workspace,dst=/workspace" \
  freecad-codex:local
```

If `freecad_codex` already exists, inspect/reuse it instead of issuing another `docker run`. The image remains idle with `sleep infinity`; Chat CAD invokes it when needed. The Dockerfile uses moving upstream image/package versions; pin reviewed versions for reproducible deployments and verify the generated CLI contracts after updates. `CODEX_VERSION` is an optional build argument. This image has **not been built in the development environment**.

These commands mount the existing profiles without copying or rewriting them. Codex itself may update its profile/session files during ordinary use. Do not run independent clients against the same conversation simultaneously. If you prefer separate container profiles, substitute dedicated host directories for `.codex`/`.agents` and authenticate there. Do not mount your entire home directory. User-namespace remapping/rootless Engine can change bind-mount UID mappings; verify actual ownership and the two-way workspace test before using private files. Do not solve permission problems by running FreeCAD as root or making credentials world-readable.

Start/stop the container yourself when convenient:

```bash
docker stop freecad_codex
docker start freecad_codex
```

No X11 forwarding, GPU, host devices, privileged container mode, Docker socket mount or public RPC port publication is used. Host networking shares the host network namespace and changes network isolation; see [Docker's host-network documentation](https://docs.docker.com/engine/network/drivers/host/).

Select a **local Linux Engine Unix-socket context**. The addon rejects remote SSH/TCP Docker endpoints because their host loopback would reach another machine. It pins the validated socket and container ID for each invocation/cleanup instead of following later Docker context changes.

## Authentication and models

Chat CAD checks `docker exec ... codex login status`; it does not require a host Codex login. **Connect** displays a command to run in a host terminal, for example:

```bash
docker exec -it --workdir /workspace freecad_codex codex login --device-auth
```

Device login may require account enablement. If unavailable in the installed CLI/account, run `docker exec -it freecad_codex codex login` and follow its printed browser instructions; the browser remains on the host. Treat any printed login/device codes as secrets. The interactive terminal is user-owned; close it yourself after login. Headless checks/modeling requests use **`-i` without `-t`** to preserve JSON streaming and stdin prompts. See [Docker exec's argument, stdin and working-directory semantics](https://docs.docker.com/reference/cli/docker/container/exec/).

Model discovery reads only selected model metadata from **the container's** `$CODEX_HOME/models_cache.json`, falling back to `/root/.codex/models_cache.json`. It runs in a background worker. It never reads the host cache in Docker mode or opens `auth.json`/`config.toml`. If the cache is absent, the account default remains selectable and diagnostics explain the reason. Initialize the cache with the container's Codex client, then save settings/recheck to refresh. Existing Codex sessions remain in the mounted profile and use the existing `exec resume` protocol.

## Bundled MCP bridge

Codex receives per-invocation `mcp_servers.freecad.command/args` overrides pointing to the configured **container Python** and the bundled adapter source. Codex launches it as a **stdio child inside its own container**. Existing `config.toml`, authentication and user-defined MCP entries are never overwritten.

The adapter forwards tool requests over a private authenticated loopback connection to Chat CAD, which executes the existing FreeCAD tools on the GUI thread. Chat CAD chooses an ephemeral port automatically; no XML-RPC server on port 9875, HTTP MCP endpoint, manual server registration or public port publication is needed. The per-turn capability is stored in a private staged file, omitted from command arguments/logs and revoked on completion/cancellation. Host networking and Flatpak shared networking must reach the same loopback namespace.

Codex uses the same `run_python`, `get_document`, `set_parameter` and `view_screenshot` implementation as the local provider, with compatibility names for common older conversations. This is not the complete upstream freecad-mcp tool catalogue. Plan mode rejects Python and parameter changes at the bridge. Backup/autosave preferences are shared with **Local AI → Safety**. See [bridge behavior and limitations](bundled-mcp.md).

An existing external MCP addon can remain installed for Claude/Antigravity. Codex does not contact it or use `FREECAD_MCP_TOKEN`.

## Flatpak setup

FreeCAD Flatpak needs two independent approvals: **addon host-execution consent** and the OS's host-spawn permission. Docker always runs on the host in this arrangement:

```text
flatpak-spawn --host ... docker exec -i ... freecad_codex ...
```

Checks, container listing, authentication, model-cache reads, requests and targeted cleanup all use the same bridge. Flatpak-installed Codex/Python are irrelevant in Docker mode. The configured shared directory must also be writable from FreeCAD's sandbox. Files selected through a portal or generated in sandbox-private temp directories are copied into that dedicated workspace before container use.

**Security implications before changing permissions:** host spawning runs commands outside FreeCAD's sandbox, and Docker daemon access can provide host administrator authority. A dedicated filesystem grant exposes the chosen workspace to the sandbox. Shared networking exposes host loopback services to the participating environments. These permissions are never granted automatically.

Inspect the installed app's actual ID/permissions (example ID below):

```bash
flatpak info --show-permissions org.freecad.FreeCAD
```

If you explicitly choose this integration, and those permissions are absent, the specific manual overrides are:

```bash
flatpak override --user --talk-name=org.freedesktop.Flatpak org.freecad.FreeCAD
flatpak override --user --filesystem="$HOME/freecad_codex_workspace" org.freecad.FreeCAD
flatpak override --user --share=network org.freecad.FreeCAD
```

Apply only missing permissions you intend to grant, substitute the actual app ID/path, and restart FreeCAD. Then select **Allow commands to run outside the FreeCAD Flatpak sandbox on the host** in diagnostics, select Docker and **Test connection**. Checking consent authorizes tests in that dialog; Save persists it. No broad `--filesystem=host`/home grant or Docker socket access inside Flatpak is required. See the [official flatpak-spawn reference](https://docs.flatpak.org/en/latest/flatpak-command-reference.html#flatpak-spawn).

Host PATH is discovered independently of the sandbox PATH. Use the **docker** executable override with host scope for a custom host installation. A denied D-Bus probe, missing flatpak-spawn, missing Docker CLI, stopped daemon, socket permission error, stopped/absent container or invisible workspace each produces a diagnostic. Strict Snap has no equivalent supported host bridge; use native/AppImage/Flatpak FreeCAD or its existing permitted native/HTTP workflows.

## Files, working directories and cancellation

Each request stages only its needed attachments under `shared-workspace/.chatcad/<random-id>/`, with private files. Host paths are resolved and checked for traversal/symlink escape before translation. Spaces, Unicode and comma-containing source filenames work; container-private aliases avoid Codex's comma-delimited `-i` parsing, even when the configured workspace contains commas. Arbitrary host document directories are never used as Docker working directories. Documents outside the shared workspace remain accessible through FreeCAD's MCP operations.

Requests run under a small stdlib Python supervisor passed as an argument to `docker exec`; it is not installed into the container. Each request has its own random identity, process group and control file. The supervisor uses Linux's unprivileged child-subreaper facility and tracks descendant identities, including helpers that create new process groups/sessions. Cancellation targets that invocation through a second `docker exec` and then stops the local client/proxy. It never stops the container or uses broad `pkill` commands. A shared-workspace heartbeat independently expires after 12 seconds if FreeCAD disappears or the mount becomes unavailable. Short diagnostic commands have independent deadlines. Invocation cleanup is still allowed through the previously authorized bridge after addon consent is revoked. A custom seccomp policy that denies `PR_SET_CHILD_SUBREAPER` must be reviewed before this mechanism can run.

The addon rejects overlapping requests for a conversation, including resumption while its previous invocation is still stopping. Normal completion, cancellation, failed startup and timeout remove addon-owned staged files. Unexpected/user-created files are preserved. After a crash, private host staging files can remain; while FreeCAD is closed and no invocation uses them, remove stale `.chatcad/<random-id>` directories manually. Never delete the whole workspace or provider profiles as a cleanup step.

A deliberately killed container supervisor, uninterruptible kernel process, or work delegated to a separate pre-existing service can defeat cleanup. Ordinary descendants that create new sessions are covered by subreaping. If Docker becomes inaccessible, the heartbeat is the fallback; a conversation guard waits for that deadline before allowing resumption. Do not concurrently resume the same conversation from another FreeCAD instance or independent Codex client. Bridge cancellation rejects queued calls and cooperatively interrupts Python tool execution, rolling back its transaction. An ongoing OpenCascade/native operation cannot be interrupted until it returns. Completed earlier steps remain in the document; inspect it before retrying a modifying action. Arbitrary agent Python can have effects outside a document transaction.

## Sandbox troubleshooting

Read-only Codex sandboxing remains enabled on **every** turn, including resume. Chat CAD never inserts `danger-full-access`, disables the Codex sandbox or automatically adds Docker privileges/security overrides.

If Codex reports `bwrap`, `unshare`, Landlock, sandbox initialization or `Operation not permitted`, check the installed Codex version, Bubblewrap availability, kernel user-namespace policy, Docker seccomp and AppArmor denial logs. The test button deliberately does not make an authenticated model request, so it cannot certify sandbox initialization. Use a harmless sandbox probe supported by your installed CLI, for example `docker exec freecad_codex codex sandbox linux -- /bin/true`, before a real modeling request.

Available paths forward are: use native Codex where its sandbox works; use a reviewed Codex version/sandbox backend compatible with the kernel; or have an administrator supply a narrowly scoped Docker seccomp/AppArmor policy permitting the exact namespace operations demonstrated by denial logs. A custom policy changes container isolation and must be reviewed explicitly. Disabling seccomp/AppArmor wholesale or using `--privileged` is not the default solution and is not required by the supplied example. See [Codex's Linux sandbox implementation](https://github.com/openai/codex/tree/main/codex-rs/linux-sandbox), [Docker seccomp](https://docs.docker.com/engine/security/seccomp/) and [Docker AppArmor](https://docs.docker.com/engine/security/apparmor/). No universal policy is shipped without actual runtime evidence.

## Verification and remaining work

The available automated suite uses stdlib Python on Ubuntu 24.04.4. It includes mocked Docker/Flatpak, actual disposable Linux supervisor/child processes and real loopback HTTP/stdio adapter tests with mocked CAD/Qt, plus the existing provider/parser and English display tests. On 2026-12-01, all 145 tests pass with no skips; no Codex login is required. Real PySide, FreeCAD, Docker Engine/Flatpak and authenticated provider integration remain unavailable; the example image was not built. Native Windows behavior is covered by mocked contracts and the configured CI matrix, not an actual Windows session here. See the [current verification report](bundled-mcp.md#verification).

Before production use, run the example or an existing container on the target host and record: FreeCAD/Docker/Codex/Python versions, bind-mount ownership, actual Flatpak permissions, all connection checks, model-cache discovery, first/resumed requests, Plan mode, Unicode/comma attachments and a document outside the shared workspace. Test cancellation/timeout/FreeCAD quit during startup and active tools; inspect inside-container process trees and verify another session/container is untouched. Test denied permissions, daemon outage and heartbeat expiry. Confirm profile files are preserved and a real read-only sandbox initializes. Re-run the existing Qt/FreeCAD suites on that host.
