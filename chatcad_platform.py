# Created 2026-11-30: cross-platform runtime support. Original Chat CAD by Vittuu; LGPL-2.1.
# Modified 2026-11-30: execution environments and invocation lifecycle hooks.
# Modified 2026-11-30: adapter Python discovery and bundled Codex bridge diagnostics.
"""Platform, paths, executable discovery and owned processes, without Qt dependencies.

Blocking methods belong in workers. Discovery is separate from validation so menus never
run a CLI. Host execution is opt-in and never changes sandbox or provider permissions.
"""
import atexit
import configparser
import ctypes
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import weakref
from dataclasses import dataclass
from xml.etree import ElementTree

PREFS = "User parameter:Plugins/ChatCAD/Platform"
TOOLS = {"claude": ("claude",), "codex": ("codex",), "agy": ("agy",),
         "gemini": ("gemini",), "uv": ("uv",), "uvx": ("uvx",),
         "ollama": ("ollama",), "node": ("node",), "freecadcmd": ("FreeCADCmd", "freecadcmd"),
         "docker": ("docker",), "python": ("python3", "python")}
NPM_ENTRIES = {"codex": "@openai/codex/bin/codex.js",
               "claude": "@anthropic-ai/claude-code/cli.js",
               "gemini": "@google/gemini-cli/dist/index.js"}
_SECRET = re.compile(r"token|secret|password|passwd|api.?key|credential|authorization", re.I)
_SERVICES = weakref.WeakSet()


class PlatformError(RuntimeError):
    """Actionable discovery, permission or execution error."""


@dataclass(frozen=True)
class RuntimeInfo:
    os: str
    architecture: str
    freecad_version: str
    installation: str
    sandbox: str
    confinement: str
    app_id: str
    home: Path
    freecad_home: Path
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    temp_dir: Path
    addon_dir: Path
    mechanisms: tuple
    network_shared: bool = True


def detect_runtime(freecad=None, env=None, system=None, machine=None, exists=None, read_text=None):
    """Use runtime markers and FreeCAD APIs; keep ambiguous installs explicitly unknown."""
    env = dict(os.environ if env is None else env)
    system = system or platform.system()
    arch = (machine or platform.machine()).lower()
    arch = {"amd64": "x86_64", "x64": "x86_64", "aarch64": "arm64"}.get(arch, arch)
    exists = exists or (lambda p: Path(p).exists())
    read_text = read_text or (lambda p: Path(p).read_text(encoding="utf-8"))
    home = Path(env.get("USERPROFILE" if system == "Windows" else "HOME") or str(Path.home()))
    addon = Path(__file__).absolute().parent

    def api(name, default):
        try:
            value = getattr(freecad, name)()
            return value or default
        except (AttributeError, TypeError, RuntimeError):
            return default

    version = ".".join(str(v) for v in api("Version", ())[:3]) or "unavailable"
    fc_home = Path(api("getHomePath", ""))
    if system == "Windows":
        config = Path(env.get("APPDATA", str(home / "AppData" / "Roaming"))) / "FreeCAD"
        data = config
        cache = Path(env.get("LOCALAPPDATA", str(home / "AppData" / "Local"))) / "ChatCAD" / "Cache"
    elif system == "Darwin":
        config = data = home / "Library" / "Application Support" / "FreeCAD"
        cache = home / "Library" / "Caches" / "ChatCAD"
    else:
        config = Path(env.get("XDG_CONFIG_HOME", str(home / ".config"))) / "FreeCAD"
        data = Path(env.get("XDG_DATA_HOME", str(home / ".local" / "share"))) / "FreeCAD"
        cache = Path(env.get("XDG_CACHE_HOME", str(home / ".cache"))) / "chatcad"
    try:
        configured = freecad.ConfigGet("UserParameter") or freecad.ConfigGet("UserConfigPath")
        if configured:
            config = Path(configured)
            if config.suffix.lower() == ".cfg":
                config = config.parent
    except (AttributeError, RuntimeError):
        pass
    config = Path(api("getUserConfigDir", str(config)))
    data = Path(api("getUserAppDataDir", str(data)))
    install, sandbox, confinement, app_id, shared = "unknown", "none", "none", "", True
    if env.get("FLATPAK_ID") or exists("/.flatpak-info"):
        install = sandbox = "flatpak"
        confinement = "sandboxed"
        app_id = env.get("FLATPAK_ID", "")
        try:
            meta = configparser.ConfigParser(interpolation=None)
            meta.read_string(read_text("/.flatpak-info"))
            app_id = app_id or meta.get("Application", "name", fallback="")
            shared = "network" in meta.get("Context", "shared", fallback="").split(";")
        except (OSError, configparser.Error):
            # No marker details: do not promise a shared network namespace.
            shared = False
    elif env.get("SNAP"):
        install = sandbox = "snap"
        confinement = env.get("SNAP_CONFINEMENT", "")
        if not confinement:
            try:
                match = re.search(r"(?m)^confinement:\s*(\w+)", read_text(Path(env["SNAP"]) / "meta/snap.yaml"))
                confinement = match.group(1) if match else "unknown"
            except OSError:
                confinement = "unknown"
    elif env.get("APPIMAGE") and env.get("APPDIR") and exists(env["APPDIR"]):
        install = "appimage"
    elif system == "Darwin" and any(p.endswith(".app") for p in fc_home.parts):
        install = "app-bundle"
    elif system == "Windows":
        # FreeCAD's configuration, not an executable filename, distinguishes portable mode.
        try:
            portable = freecad.ConfigGet("AppData") == "User" or freecad.ConfigGet("Portable") in ("1", "true")
        except (AttributeError, RuntimeError):
            portable = False
        portable = portable or exists(fc_home / "portable") or exists(fc_home / "portable.ini")
        portable = portable or any(exists(p / "App/AppInfo/appinfo.ini") and exists(p / "Data")
                                   for p in (fc_home, *list(fc_home.parents)[:3]))
        install = "portable" if portable else "windows-native"
    elif system == "Linux" and freecad is not None:
        # Do not infer a package manager from a path: packages and source builds share APIs.
        install = "native-or-source"
    mechanisms = ["direct"]
    if sandbox == "flatpak":
        mechanisms.append("flatpak-spawn (requires consent and D-Bus permission)")
    if sandbox == "snap" and confinement not in ("classic", "devmode"):
        mechanisms = ["confined direct execution; host CLI execution unavailable"]
    return RuntimeInfo(system, arch, version, install, sandbox, confinement, app_id, home, fc_home,
                       config, data, cache, Path(api("getTempPath", tempfile.gettempdir())), addon,
                       tuple(mechanisms), shared)


def load_preferences(freecad=None):
    from chatcad_execution import DEFAULTS, PARAMETERS
    values = {"allow_host": False, "overrides": {}, "scopes": {}, "request_timeout": 1800}
    values['codex_execution'] = dict(DEFAULTS)
    if freecad is None:
        return values
    group = freecad.ParamGet(PREFS)
    values["allow_host"] = group.GetBool("AllowHostExecution", False)
    values["request_timeout"] = max(30, group.GetInt("RequestTimeout", 1800))
    values['codex_execution'] = {key: group.GetString(parameter, DEFAULTS[key]) for key, parameter in PARAMETERS.items()}
    for tool in TOOLS:
        values["overrides"][tool] = group.GetString("Executable_" + tool, "")
        values["scopes"][tool] = group.GetString("Scope_" + tool, "auto")
    return values


def save_preferences(freecad, values):
    from chatcad_execution import PARAMETERS
    group = freecad.ParamGet(PREFS)
    group.SetBool("AllowHostExecution", bool(values.get("allow_host")))
    group.SetInt("RequestTimeout", max(30, int(values.get("request_timeout", 1800))))
    for key, value in values.get('codex_execution', {}).items():
        if key in PARAMETERS:
            group.SetString(PARAMETERS[key], str(value).strip())
    for tool, value in values.get("overrides", {}).items():
        if tool in TOOLS:
            group.SetString("Executable_" + tool, str(value).strip())
    for tool, value in values.get("scopes", {}).items():
        if tool in TOOLS and value in ("auto", "local", "host"):
            group.SetString("Scope_" + tool, value)


def _inside(path, directory):
    try:
        if re.match(r"^[A-Za-z]:[\\/]|^\\\\", str(directory)):
            PureWindowsPath(path).relative_to(PureWindowsPath(directory))
        else:
            Path(path).absolute().relative_to(Path(directory).absolute())
        return True
    except ValueError:
        return False


def external_environment(info, env=None, overrides=None):
    """Clean only child copies. Preserve unrelated user paths and the parent environment."""
    out = dict(os.environ if env is None else env)
    roots = [out.get("APPDIR", ""), info.freecad_home.as_posix() if str(info.freecad_home) != "." else ""]
    if info.os == "Darwin":
        for parent in (info.freecad_home, *info.freecad_home.parents):
            if parent.name.endswith(".app"):
                roots.append(str(parent))
                break
    roots = [r for r in roots if r and r not in ("/", "/usr", "/usr/local")]
    bundled = bool(roots) or info.installation in ("appimage", "app-bundle", "windows-native", "portable")
    for key in ("PATH", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH",
                "PYTHONPATH", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
        if key not in out:
            continue
        parts = out[key].split(";" if info.os == "Windows" else ":")
        kept = [p for p in parts if p and not (bundled and any(_inside(p, r) for r in roots))]
        if kept:
            out[key] = (";" if info.os == "Windows" else ":").join(kept)
        else:
            out.pop(key, None)
    if bundled and out.get("PYTHONHOME") and any(_inside(out["PYTHONHOME"], r) for r in roots):
        out.pop("PYTHONHOME", None)
    if info.installation == "appimage":
        for key in ("APPIMAGE", "APPDIR", "LD_PRELOAD"):
            out.pop(key, None)
    out.setdefault("PYTHONIOENCODING", "utf-8")
    out.update({str(k): str(v) for k, v in (overrides or {}).items()})
    return out


def search_directories(info, env, filesystem=True):
    """GUI-safe discovery: no shell startup scripts, package-manager queries or child processes."""
    path_type = Path if filesystem else PurePosixPath
    home = path_type(env.get("HOME") or env.get("USERPROFILE") or info.home)
    sep = ";" if info.os == "Windows" else ":"
    dirs = [path_type(p) for p in env.get("PATH", "").split(sep) if p and p != "."]
    dirs += [home / ".local/bin", home / ".cargo/bin", home / "bin",
             home / ".npm-global/bin", home / ".npm/bin"]
    if env.get("NPM_CONFIG_PREFIX"):
        dirs += [path_type(env["NPM_CONFIG_PREFIX"]), path_type(env["NPM_CONFIG_PREFIX"]) / "bin"]
    if env.get("VOLTA_HOME"):
        dirs.append(path_type(env["VOLTA_HOME"]) / "bin")
    dirs += [home / ".volta/bin", home / ".asdf/shims", home / ".local/share/mise/shims",
             home / ".local/share/fnm/aliases/default/bin"]
    for key in ("NVM_BIN", "FNM_MULTISHELL_PATH"):
        if env.get(key):
            dirs += [path_type(env[key]), path_type(env[key]) / "bin"]
    patterns = [home / ".nvm/versions/node/*/bin", home / ".local/share/fnm/node-versions/*/installation/bin",
                home / ".fnm/node-versions/*/installation/bin", home / ".nodenv/versions/*/bin"]
    if env.get("NVM_DIR"):
        patterns.append(path_type(env["NVM_DIR"]) / "versions/node/*/bin")
    if env.get("FNM_DIR"):
        patterns.append(path_type(env["FNM_DIR"]) / "node-versions/*/installation/bin")
    if info.os == "Darwin":
        dirs += [path_type("/opt/homebrew/bin"), path_type("/usr/local/bin"), path_type("/usr/bin"), path_type("/bin")]
    elif info.os == "Linux":
        dirs += [path_type(p) for p in ("/usr/local/bin", "/usr/bin", "/bin", "/snap/bin")]
    if info.os == "Windows":
        local = path_type(env.get("LOCALAPPDATA", str(home / "AppData/Local")))
        dirs += [path_type(env.get("APPDATA", str(home / "AppData/Roaming"))) / "npm",
                 local / "Microsoft/WinGet/Links", local / "Programs/Ollama",
                 home / "scoop/shims", path_type(env.get("ProgramFiles", "C:/Program Files")) / "nodejs"]
        if env.get("NVM_HOME"):
            patterns.append(path_type(env["NVM_HOME"]) / "v*")
        if env.get("NVM_SYMLINK"):
            dirs.append(path_type(env["NVM_SYMLINK"]))
        patterns += [local / "Microsoft/WinGet/Packages/*/*", local / "Microsoft/WinGet/Packages/*"]
    for pattern in patterns if filesystem else ():
        # pathlib has no absolute glob; split at the first wildcard.
        parts = pattern.parts
        index = next((i for i, p in enumerate(parts) if "*" in p), len(parts))
        if index < len(parts):
            base = Path(*parts[:index])
            def version_key(path):
                version = next((p for p in reversed(path.parts) if re.fullmatch(r"v?\d+(?:\.\d+)+", p)), "")
                return tuple(int(n) for n in re.findall(r"\d+", version)), str(path)
            dirs.extend(sorted(base.glob(str(Path(*parts[index:]))), key=version_key, reverse=True))
    return list(dict.fromkeys(str(p) for p in dirs))


@dataclass(frozen=True)
class Executable:
    path: str
    scope: str = "local"
    tool: str = ""


@dataclass
class Command:
    argv: list
    env: dict
    cwd: str = None
    host: bool = False
    marker: str = ""
    console: bool = False
    cleanup_prefix: tuple = ()
    lifecycle: object = None


@dataclass
class Result:
    code: int
    stdout: str = ""
    stderr: str = ""
    error: str = ""
    timed_out: bool = False
    cancelled: bool = False


def windows_invocation(exe, args, node=None):
    """Prefer direct Node entry points; reject unsafe generic cmd-wrapper arguments."""
    path = PureWindowsPath(exe.path)
    if path.suffix.lower() not in (".cmd", ".bat"):
        return [exe.path, *map(str, args)]
    if exe.tool in NPM_ENTRIES and node:
        for base in (Path(exe.path).parent, Path(exe.path).parent.parent / "lib"):
            entry = base / "node_modules" / NPM_ENTRIES[exe.tool]
            if entry.is_file():
                return [node, str(entry), *map(str, args)]
    # cmd.exe expands metacharacters even within some quoted arguments. Never put a prompt
    # through a generic batch wrapper; known npm providers above support arbitrary text.
    values = [exe.path, *map(str, args)]
    if any(re.search(r'[%!^&|<>\r\n"]', v) for v in values):
        raise PlatformError("This batch wrapper cannot safely accept these arguments. Select the native "
                            "provider executable or its standard npm installation in System diagnostics.")
    comspec = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
    return [comspec, "/d", "/s", "/c", '"' + subprocess.list2cmdline(values) + '"']


class _WindowsJob:
    """Kill-on-close Job Object; fail closed if Windows refuses process ownership."""
    def __init__(self, proc):
        from ctypes import wintypes as W
        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]
        class BASIC(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                        ("flags", W.DWORD), ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t),
                        ("active", W.DWORD), ("affinity", ctypes.c_size_t),
                        ("priority", W.DWORD), ("scheduling", W.DWORD)]
        class EXT(ctypes.Structure):
            _fields_ = [("basic", BASIC), ("io", IO), ("process_memory", ctypes.c_size_t),
                        ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t),
                        ("peak_job", ctypes.c_size_t)]
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.restype = W.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes = [W.HANDLE, W.HANDLE]
        self.kernel.CloseHandle.argtypes = [W.HANDLE]
        self.handle = self.kernel.CreateJobObjectW(None, None)
        limits = EXT()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.handle or not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)) \
                or not self.kernel.AssignProcessToJobObject(self.handle, W.HANDLE(int(proc._handle))):
            self.close()
            raise PlatformError("Windows refused process-tree ownership. Check security software or "
                                "nested Job Object restrictions; the CLI was not left running.")

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class OwnedProcess:
    """One owned process group/job. Readers stream independently; the caller controls lifetime."""
    def __init__(self, service, command, stdout=None, stderr=None):
        self.service, self.command = service, command
        self.on_stdout, self.on_stderr = stdout, stderr
        self.proc = None
        self.job = None
        self.host_pid = None
        self.stop_event = threading.Event()
        self._lock = threading.RLock()
        self._buffers = [bytearray(), bytearray()]
        self._readers = []
        self._host_stderr = b""
        self._host_header_done = False
        self._deadline = None

    def start(self):
        with self._lock:
            if self.stop_event.is_set():
                raise PlatformError("Request cancelled before process startup.")
            kwargs = dict(stdin=None if self.command.console else subprocess.PIPE,
                          stdout=None if self.command.console else subprocess.PIPE,
                          stderr=None if self.command.console else subprocess.PIPE,
                          cwd=self.command.cwd, env=self.command.env, shell=False)
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | (
                    subprocess.CREATE_NEW_CONSOLE if self.command.console else subprocess.CREATE_NO_WINDOW)
            else:
                kwargs["start_new_session"] = True
            self.proc = subprocess.Popen(self.command.argv, **kwargs)
            if os.name == "nt":
                try:
                    self.job = _WindowsJob(self.proc)
                except Exception:
                    self.proc.kill()
                    self.proc.wait()
                    for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                        if pipe:
                            pipe.close()
                    raise
            self.service._register(self)
            if self.command.lifecycle:
                try:
                    self.command.lifecycle.started()
                except Exception:
                    self._signal_tree(force=True)
                    self.proc.wait(timeout=3)
                    self.service._unregister(self)
                    for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                        if pipe:
                            pipe.close()
                    raise
            for index, pipe in enumerate((self.proc.stdout, self.proc.stderr)):
                if pipe is None:
                    continue
                thread = threading.Thread(target=self._read, args=(index, pipe), daemon=True)
                thread.start()
                self._readers.append(thread)
        return self

    def _emit(self, index, chunk):
        self._buffers[index].extend(chunk)
        del self._buffers[index][:-2_000_000]
        callback = self.on_stdout if index == 0 else self.on_stderr
        if callback:
            callback(chunk)

    def _read(self, index, pipe):
        try:
            while True:
                chunk = pipe.read1(4096)
                if not chunk:
                    break
                if index == 1 and self.command.host and not self._host_header_done:
                    self._host_stderr += chunk
                    marker = self.command.marker.encode()
                    # flatpak-spawn can write warnings before our shell's control header.
                    while b"\n" in self._host_stderr:
                        line, _, self._host_stderr = self._host_stderr.partition(b"\n")
                        if line.startswith(marker) and line[len(marker):].isdigit():
                            self.host_pid = int(line[len(marker):])
                            self._host_header_done = True
                            break
                        self._emit(index, line + b"\n")
                    if not self._host_header_done:
                        if len(self._host_stderr) > 4096:
                            self._emit(index, self._host_stderr)
                            self._host_stderr = b""
                        continue
                    chunk, self._host_stderr = self._host_stderr, b""
                if chunk:
                    self._emit(index, chunk)
            if index == 1 and self._host_stderr and not self._host_header_done:
                self._emit(index, self._host_stderr)
        except (OSError, ValueError):
            pass
        finally:
            pipe.close()

    def write(self, data):
        with self._lock:
            if self.proc and self.proc.stdin and not self.proc.stdin.closed:
                try:
                    self.proc.stdin.write(data)
                    self.proc.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass

    def close_input(self):
        with self._lock:
            if self.proc and self.proc.stdin and not self.proc.stdin.closed:
                try:
                    self.proc.stdin.close()
                except OSError:
                    pass

    def _signal_tree(self, force=False):
        if self.command.lifecycle:
            self.command.lifecycle.terminate(force)
        if self.command.host and self.host_pid and self.host_pid > 1:
            self.service.signal_host_group(self.host_pid, force, self.command.cleanup_prefix)
        if self.proc:
            if os.name == "nt":
                if force and self.job:
                    self.job.close()
                elif self.proc.poll() is None:
                    try:
                        self.proc.send_signal(signal.CTRL_BREAK_EVENT)
                    except (OSError, ValueError):
                        self.proc.terminate()
            else:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL if force else signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def cancel(self):
        self.stop_event.set()
        # The wait worker performs bounded escalation; GUI callers never wait for it.

    def wait(self, timeout=1800, input_data=None, close_input=True):
        started = time.monotonic()
        timed_out = False
        if input_data:
            self.write(input_data)
        if close_input:
            self.close_input()
        try:
            while self.proc.poll() is None:
                if self.stop_event.is_set() or (timeout and time.monotonic() - started >= timeout):
                    timed_out = not self.stop_event.is_set()
                    self._signal_tree()
                    try:
                        self.proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        pass
                    self._signal_tree(force=True)
                    self.proc.wait(timeout=3)
                    break
                time.sleep(0.02)
            # Reap descendants even when the launcher exits before them.
            self._signal_tree()
            time.sleep(0.03)
            self._signal_tree(force=True)
            for reader in self._readers:
                reader.join(timeout=2)
            error = "Execution timed out." if timed_out else "Request cancelled." if self.stop_event.is_set() else ""
            return Result(self.proc.returncode, *(b.decode("utf-8", "replace") for b in self._buffers),
                          error=error, timed_out=timed_out, cancelled=self.stop_event.is_set())
        finally:
            self.close_input()
            if self.job:
                self.job.close()
            self.service._unregister(self)
            if self.command.lifecycle:
                self.command.lifecycle.close()


class RuntimeService:
    def __init__(self, info=None, preferences=None, env=None):
        self.info = info or detect_runtime()
        self.preferences = preferences or {"allow_host": False, "overrides": {}, "scopes": {}}
        self.env = dict(os.environ if env is None else env)
        self._resolved, self.versions, self.errors = {}, {}, {}
        self._environments = {}
        self.bridge_broker = None  # Attached by the GUI dispatcher, never created on a worker.
        rpc_module = sys.modules.get('rpc_server.rpc_server')
        listener = getattr(rpc_module, 'rpc_server_instance', None)
        address = getattr(listener, 'server_address', ('127.0.0.1', 9875))
        self.rpc_port = address[1] if isinstance(address, tuple) and len(address) > 1 else 9875
        self._host_env = None
        self.host_status = "Not tested (host execution disabled)." if not self.preferences.get("allow_host") else "Not tested."
        self._owned = set()
        self._runtime_files = set()
        self._lock = threading.RLock()
        self._closing = False
        self._secrets = [v for k, v in self.env.items() if _SECRET.search(k) and v]
        _SERVICES.add(self)

    def _register(self, proc):
        with self._lock:
            if self._closing:
                proc.cancel()
            self._owned.add(proc)

    def _unregister(self, proc):
        with self._lock:
            self._owned.discard(proc)

    def shutdown(self):
        self._closing = True
        with self._lock:
            processes = list(self._owned)
        for proc in processes:
            proc.cancel()
        # Used on application shutdown, never during a running GUI request.
        for proc in processes:
            proc._signal_tree(force=True)
            if proc.command.lifecycle:
                proc.command.lifecycle.close()
        for path in list(self._runtime_files):
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                continue  # Windows may still have the file open until the worker finishes.
            self._runtime_files.discard(path)

    def invalidate(self):
        self._environments.clear()
        self._resolved.clear()
        self.versions.clear()
        self.errors.clear()
        self._host_env = None
        self.host_status = "Not tested." if self.preferences.get("allow_host") else "Not tested (host execution disabled)."

    def redact(self, value):
        if isinstance(value, dict):
            return {k: "[REDACTED]" if _SECRET.search(k) else self.redact(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.redact(v) for v in value]
        if not isinstance(value, str):
            return value
        text = value
        for secret in self._secrets:
            if len(secret) >= 4:
                text = text.replace(secret, "[REDACTED]")
            else:
                text = re.sub(r"(?<!\w)" + re.escape(secret) + r"(?!\w)", "[REDACTED]", text)
        text = re.sub(r"""(?i)((?:api[_-]?key|token|password|secret|authorization)\s*["']?\s*[:=]\s*)(["'])(.*?)\2""",
                      r"\1[REDACTED]", text)
        text = re.sub(r'(?i)(bearer\s+)[^\s",;]+', r"\1[REDACTED]", text)
        text = re.sub(r'(?i)((?:api[_-]?key|token|password|secret|authorization)\s*["\x27]?\s*[:=]\s*["\x27]?)[^\s,"\x27;&]+',
                      r"\1[REDACTED]", text)
        text = re.sub(r"(https?://)[^/@\s]+:[^/@\s]+@", r"\1[REDACTED]@", text)
        text = re.sub(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,})", "[REDACTED]", text)
        return text

    def _spawn_path(self):
        return shutil.which("flatpak-spawn", path=self.env.get("PATH", "")) or \
            ("/usr/bin/flatpak-spawn" if Path("/usr/bin/flatpak-spawn").is_file() else None)

    def require_host(self):
        if self.info.sandbox != "flatpak":
            raise PlatformError("Host execution is available only through the supported Flatpak mechanism.")
        if not self.preferences.get("allow_host"):
            raise PlatformError("Host execution is disabled. Review the security explanation and explicitly "
                                "enable it in System diagnostics. No sandbox permissions have been changed.")
        spawn = self._spawn_path()
        if not spawn:
            raise PlatformError("flatpak-spawn is unavailable in this FreeCAD runtime. Use sandbox-installed "
                                "tools or a native/AppImage FreeCAD installation.")
        return spawn

    def probe_host(self, cancelled=None):
        """Worker-only permission probe. Never run before consent."""
        spawn = self.require_host()
        command = Command([spawn, "--host", "--watch-bus", "--directory=/", "/usr/bin/env", "-0"],
                          external_environment(self.info, self.env))
        result = self.run_command(command, timeout=5, cancelled=cancelled)
        if result.code != 0 or result.error:
            self.host_status = "Host execution denied or unavailable. Review the scoped org.freedesktop.Flatpak "
            self.host_status += "D-Bus permission outside FreeCAD; see docs/platform-support.md. No permissions were granted."
            raise PlatformError(self.host_status)
        raw = dict(item.split("=", 1) for item in result.stdout.split("\0") if "=" in item)
        self._secrets += [v for k, v in raw.items() if _SECRET.search(k) and v]
        self._host_env = {k: v for k, v in raw.items() if k in ("HOME", "PATH", "XDG_CONFIG_HOME",
                         "XDG_DATA_HOME", "XDG_CACHE_HOME", "NVM_DIR", "NVM_BIN", "FNM_DIR",
                         "FNM_MULTISHELL_PATH", "VOLTA_HOME", "NPM_CONFIG_PREFIX", "DOCKER_HOST")}
        self.host_status = "Permitted (explicit addon consent and OS permission both present)."
        self._resolved.clear()
        return self._host_env

    def discover(self, tool, scope=None):
        """Return an unvalidated candidate; validation always occurs before managed execution."""
        if tool not in TOOLS:
            return None
        scope = scope or self.preferences.get("scopes", {}).get(tool, "auto")
        key = (tool, scope)
        if key in self._resolved:
            return self._resolved[key]
        override = self.preferences.get("overrides", {}).get(tool, "").strip()
        if scope == "host":
            try:
                self.require_host()
            except PlatformError as e:
                self.errors[tool] = str(e)
                return None  # Menus/auth callers must not raise on the GUI thread.
            if self._host_env is None:
                self.errors[tool] = "Host discovery pending. Refresh diagnostics or check connection to probe it."
                return None
            env, where = self._host_env, "host"
        else:
            env, where = external_environment(self.info, self.env), "local"
        # Host files may not be visible in the sandbox. Worker-side host discovery handles them.
        if where == "host":
            return None
        directories = search_directories(self.info, env)
        candidates = []
        names = (override,) if override else TOOLS[tool]
        if tool in ("freecadcmd", "python") and not override and str(self.info.freecad_home) != ".":
            directories = [str(self.info.freecad_home / "bin"), str(self.info.freecad_home / "Contents/MacOS"),
                           str(self.info.freecad_home / 'Contents/Resources/bin'), *directories]
        for name in names:
            if override and ("/" in name or "\\" in name):
                candidates.append(Path(expand_path(name, env)))
            else:
                extensions = [""] if self.info.os != "Windows" else ["", ".exe", ".com", ".cmd", ".bat"]
                for directory in directories:
                    for ext in extensions:
                        candidates.append(Path(directory) / (name + ext))
        if self.info.os == "Windows" and not override:
            local = Path(self.env.get("LOCALAPPDATA", str(self.info.home / "AppData/Local")))
            if tool == "codex":
                candidates += list((local / "Microsoft/WinGet/Packages").glob("OpenAI.Codex_*/codex-*.exe"))
            if tool == "claude":
                candidates += list((local / "Microsoft/WinGet/Packages").glob("Anthropic.ClaudeCode_*/claude.exe"))
            if tool == "agy":
                candidates.append(local / "Antigravity/agy.exe")
            if tool == "ollama":
                candidates.append(local / "Programs/Ollama/ollama app.exe")
        found = next((Executable(str(p.absolute()), where, tool) for p in candidates
                      if p.is_file() and (self.info.os == "Windows" or os.access(p, os.X_OK))), None)
        if not found and override:
            self.errors[tool] = "The configured executable is missing or not executable; fix the override (no fallback was used)."
        elif not found:
            self.errors[tool] = "Not found in the application environment or common user tool directories."
        self._resolved[key] = found
        return found

    def discover_host(self, tool, cancelled=None):
        """Worker-only host search, without reading interactive shell profiles."""
        env = self._host_env or self.probe_host(cancelled)
        override = self.preferences.get("overrides", {}).get(tool, "").strip()
        dirs = search_directories(self.info, env, filesystem=False)
        # Version-manager directories hidden from the sandbox are enumerated on the host.
        homes = [env.get("HOME", str(self.info.home))]
        script = 'for d in "$1"/.nvm/versions/node/*/bin "$1"/.local/share/fnm/node-versions/*/installation/bin "$1"/.fnm/node-versions/*/installation/bin; do [ ! -d "$d" ] || printf "%s\\n" "$d"; done'
        result = self.run_command(Command([self.require_host(), "--host", "--watch-bus", "--directory=/", "/bin/sh",
                                          "-c", script, "chatcad", *homes], external_environment(self.info, self.env)), timeout=5, cancelled=cancelled)
        dirs += result.stdout.splitlines() if result.code == 0 else []
        names = [override] if override else list(TOOLS[tool])
        candidates = [expand_path(n, env) if "/" in n else str(PurePosixPath(d) / n)
                      for n in names for d in (dirs if "/" not in n else [""])]
        # One invocation rather than one D-Bus round trip per candidate. All paths are positional arguments.
        script = 'for p do if [ -f "$p" ] && [ -x "$p" ]; then printf "%s\\n" "$p"; exit 0; fi; done; exit 1'
        result = self.run_command(Command([self.require_host(), "--host", "--watch-bus", "--directory=/", "/bin/sh",
                                 "-c", script, "chatcad", *candidates], external_environment(self.info, self.env)), timeout=5, cancelled=cancelled)
        if result.code == 0 and result.stdout.strip():
            exe = Executable(result.stdout.splitlines()[0], "host", tool)
            self._resolved[(tool, "host")] = exe
            if self.preferences.get("scopes", {}).get(tool, "auto") == "auto":
                self._resolved[(tool, "auto")] = exe
            return exe
        self.errors[tool] = "Host executable not found. Install it on the host or set its host path in diagnostics."
        return None

    def resolve_for_execution(self, tool, cancelled=None):
        scope = self.preferences.get("scopes", {}).get(tool, "auto")
        exe = self.discover(tool, scope)
        if not exe and self.info.sandbox == "flatpak" and self.preferences.get("allow_host") and scope != "local":
            exe = self.discover_host(tool, cancelled)
        if not exe:
            extra = " Strict/unknown Snap confinement may hide host tools; use local HTTP AI or another FreeCAD package." \
                if self.info.sandbox == "snap" and self.info.confinement not in ("classic", "devmode") else ""
            raise PlatformError(self.errors.get(tool, "Executable unavailable.") + extra)
        self.validate(exe, cancelled)
        return exe

    def host_path(self, path):
        """Map known host mounts; reject sandbox-private files instead of guessing."""
        text = str(path)
        if not text.startswith("/"):
            raise PlatformError("A host path must be an absolute Linux path, not a sandbox-relative path.")
        if text.startswith("/run/host/"):
            return "/" + text[len("/run/host/"):]
        if any(text == p or text.startswith(p + "/") for p in ("/app", "/usr", "/tmp", "/var/tmp")):
            raise PlatformError("This path is private to the sandbox: " + text +
                                ". Save the document in a host-accessible folder or use sandbox tools.")
        return text

    def stage_for_host(self, path):
        source = Path(path)
        folder = self.info.data_dir / "chatcad_host"
        self.host_path(folder)  # Fail before writing if the profile itself is sandbox-private.
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest = folder / (uuid.uuid4().hex + source.suffix)
        with source.open("rb") as src, os.fdopen(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            shutil.copyfileobj(src, out)
        dest.chmod(0o600)
        self._runtime_files.add(str(dest))
        return self.host_path(dest)

    def command(self, exe, args=(), cwd=None, overrides=None, supervise=True):
        env = external_environment(self.info, self.env, overrides)
        if exe.scope == "host":
            spawn = self.require_host()
            host_env = self._host_env
            if host_env is None:
                raise PlatformError("Host environment has not been tested. Refresh diagnostics first.")
            directories = search_directories(self.info, host_env, filesystem=False)
            if PurePosixPath(exe.path).is_absolute():
                directories = list(dict.fromkeys([str(PurePosixPath(exe.path).parent), *directories]))
            flags = [spawn, "--host", "--watch-bus", "--env=PATH=" + ":".join(directories)]
            flags.append("--directory=" + self.host_path(cwd or host_env.get("HOME", str(self.info.home))))
            for k, v in (overrides or {}).items():
                if _SECRET.search(k):
                    raise PlatformError("Do not forward secrets in flatpak-spawn arguments; configure authentication on the host.")
                flags.append("--env=" + k + "=" + str(v))
            marker = "__CHATCAD_" + uuid.uuid4().hex + "__="
            launcher = ["/usr/bin/setsid", "--wait", "/bin/sh", "-c",
                        'printf "%s%s\\n" "$1" "$$" >&2; shift; exec "$@"', "chatcad", marker] if supervise else []
            return Command([*flags, *launcher, exe.path, *map(str, args)], env, host=supervise, marker=marker,
                           cleanup_prefix=(spawn, "--host", "--watch-bus", "--directory=/"))
        node = self.discover("node") if self.info.os == "Windows" and Path(exe.path).suffix.lower() in (".cmd", ".bat") else None
        argv = windows_invocation(exe, args, node.path if node else None) if self.info.os == "Windows" else [exe.path, *map(str, args)]
        dirs = search_directories(self.info, env)
        if Path(exe.path).is_absolute():
            dirs = list(dict.fromkeys([str(Path(exe.path).parent), *dirs]))
        env["PATH"] = (";" if self.info.os == "Windows" else ":").join(dirs)
        return Command(argv, env, str(cwd) if cwd else None)

    def run_command(self, command, timeout=10, input_data=None, cancelled=None):
        if self._closing or (cancelled and cancelled.is_set()):
            return Result(-1, error="Request cancelled.", cancelled=True)
        try:
            owned = OwnedProcess(self, command).start()
            if cancelled:
                def watch():
                    while owned.proc.poll() is None:
                        if cancelled.wait(0.05):
                            owned.cancel()
                            return
                threading.Thread(target=watch, daemon=True).start()
            return owned.wait(timeout, input_data)
        except (OSError, PlatformError) as e:
            return Result(-1, error=self.redact(str(e)))

    def validate(self, exe, cancelled=None):
        key = (exe.tool, exe.scope, exe.path)
        if key in self.versions:
            return self.versions[key]
        result = self.run_command(self.command(exe, ["--version"]), timeout=8, cancelled=cancelled)
        if result.code != 0 or result.error:
            message = "Executable validation failed: " + self.redact(result.error or result.stderr or result.stdout)[:500]
            if self.info.sandbox == "flatpak":
                message += " Select the correct Local/Flatpak host scope in diagnostics; host execution requires explicit consent."
            elif self.info.sandbox == "snap":
                message += " Snap confinement may deny host binaries. Use local HTTP AI or a native/AppImage package."
            self.errors[exe.tool] = message
            raise PlatformError(message)
        version = self.redact((result.stdout or result.stderr).strip())[:300]
        if not version:
            raise PlatformError("The executable returned no version. Check its path and runtime dependencies.")
        self.versions[key] = version
        self.errors.pop(exe.tool, None)
        return version

    def signal_host_group(self, pid, force=False, prefix=()):
        # Only a PID read from our nonce-prefixed launcher header is admitted here.
        command = Command([*(prefix or (self.require_host(), "--host", "--watch-bus", "--directory=/")), "/bin/kill",
                           "-KILL" if force else "-TERM", "--", "-" + str(int(pid))],
                          external_environment(self.info, self.env))
        # Keep cleanup independent of the shutdown flag and of the owned-process registry.
        try:
            proc = subprocess.Popen(command.argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=command.env, start_new_session=True)
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        except OSError:
            pass

    def mcp_command(self, provider_tool="claude"):
        if provider_tool == 'codex':
            raise PlatformError('Codex uses a per-turn bundled MCP bridge. Start the request from the Chat CAD panel.')
        execution = self.execution(provider_tool)
        if execution.kind != 'native':
            return execution.mcp_command()
        provider = self.discover(provider_tool)
        scope = provider.scope if provider else "local"
        if scope == "host":
            if not self.info.network_shared:
                raise PlatformError("Host MCP requires a shared loopback network with FreeCAD. Flatpak networking "
                                    "is unavailable or unknown; review the specific network permission externally.")
            uvx = self._resolved.get(("uvx", "host"))
            if not uvx:
                raise PlatformError("Host uvx is not ready. Refresh diagnostics and test uvx on the host first.")
        else:
            uvx = self.discover("uvx", "local")
        if not uvx:
            raise PlatformError("uvx was not found in the provider environment. Install uv/uvx there, then "
                                "Refresh diagnostics. Chat CAD does not install MCP dependencies automatically.")
        # Dependencies must be prepared explicitly by the user; no first-request downloads.
        args = ["--offline", "--python", ">=3.12", "freecad-mcp", "--host", "127.0.0.1"]
        headless = self.discover("freecadcmd") if scope == "local" else None
        if headless:
            args += ["--freecadcmd", headless.path]
        # The MCP subprocess is owned by the CLI's group/job. Do not start a second supervisor.
        command = Command(windows_invocation(uvx, args) if self.info.os == "Windows" else [uvx.path, *args], {})
        return command.argv[0], command.argv[1:]

    def execution(self, tool):
        """Cache execution state/catalogs independently of provider protocol state."""
        if tool not in self._environments:
            from chatcad_execution import environment
            self._environments[tool] = environment(self, tool)
        return self._environments[tool]

    def run_cleanup(self, command, timeout=3):
        """Bounded cleanup using a previously authorized command, even during shutdown.

        Only invocation owners use this path. It cannot discover tools or grant permission.
        """
        try:
            with subprocess.Popen(command.argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, cwd=command.cwd, env=command.env, start_new_session=True) as proc:
                try:
                    out, err = proc.communicate(timeout=timeout)
                    return Result(proc.returncode, out.decode('utf-8', 'replace'), err.decode('utf-8', 'replace'))
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        proc.communicate(timeout=1)
                    except subprocess.TimeoutExpired:
                        proc.stdout.close()
                        proc.stderr.close()
                    return Result(-1, error='Container cleanup timed out.', timed_out=True)
        except OSError as exc:
            return Result(-1, error=self.redact(str(exc)))

    def write_mcp_config(self, provider_tool="claude"):
        cmd, args = self.mcp_command(provider_tool)
        folder = self.info.data_dir / "chatcad_mcp"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Only addon-owned, unique files; never alter ~/.claude, ~/.codex or ~/.gemini.
        fd, path = tempfile.mkstemp(prefix="session-", suffix=".json", dir=str(folder))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"mcpServers": {"freecad": {"command": cmd, "args": args}}}, f)
        self._runtime_files.add(path)
        return self.host_path(path) if (self.discover(provider_tool) or Executable("")).scope == "host" else path

    def codex_cache(self):
        home = self._host_env.get("HOME") if (self.discover("codex") or Executable("")).scope == "host" and self._host_env else None
        # Host-only caches are deliberately not opened through a different filesystem namespace.
        if home:
            return None
        return Path(self.env.get("CODEX_HOME", str(self.info.home / ".codex"))) / "models_cache.json"

    def verify_host_access(self, exe, cwd=None, cancelled=None):
        """Worker-only preflight for host/sandbox filesystem aliases and portal paths."""
        if exe.scope != "host":
            return
        directory = self.host_path(cwd or (self._host_env or {}).get("HOME", str(self.info.home)))
        files = [self.host_path(p) for p in list(self._runtime_files)]
        script = ('directory=$1; shift; [ -d "$directory" ] || exit 2; '
                  'for p do [ -r "$p" ] || { printf "Unreadable host path: %s\\n" "$p" >&2; exit 3; }; done')
        command = Command([self.require_host(), "--host", "--watch-bus", "--directory=/", "/bin/sh",
                           "-c", script, "chatcad", directory, *files], external_environment(self.info, self.env))
        result = self.run_command(command, timeout=5, cancelled=cancelled)
        if result.code != 0 or result.error:
            raise PlatformError("The host cannot access the working directory or staged MCP/image files. "
                                "Use a shared document/profile folder or sandbox-installed tools; "
                                "Chat CAD will not grant filesystem permissions. " + self.redact(result.stderr or result.error))

    def login_command(self, exe, args):
        """Open a visible login terminal. Arguments are quoted as data, never interpolated."""
        if self.info.os == "Windows":
            command = self.command(exe, args)
            command.console = True
            return command
        command = self.command(exe, args, supervise=False)
        if self.info.os == "Darwin":
            import shlex
            script = 'on run argv\n tell application "Terminal"\n activate\n do script (item 1 of argv)\n end tell\nend run'
            return self.command(Executable("/usr/bin/osascript"), ["-e", script, shlex.join(command.argv)])
        # xterm remains in the process group; gnome-terminal --wait tracks the opened window.
        env = external_environment(self.info, self.env)
        for name, flags in (("x-terminal-emulator", ["-e"]), ("xterm", ["-e"]),
                            ("gnome-terminal", ["--wait", "--"]), ("konsole", ["--nofork", "-e"])):
            candidate = next((str(Path(d) / name) for d in search_directories(self.info, env)
                              if (Path(d) / name).is_file() and os.access(Path(d) / name, os.X_OK)), None)
            if candidate:
                return self.command(Executable(candidate), [*flags, *command.argv])
        raise PlatformError("No graphical terminal found. Run the provider's login command in your own "
                            "terminal in the same execution environment, then click Check again.")

    def test_mcp(self):
        """Bounded read-only XML-RPC ping, not a claim of a successful MCP tool invocation."""
        import http.client
        import xmlrpc.client
        class Transport(xmlrpc.client.Transport):
            def make_connection(self, host):
                return http.client.HTTPConnection(host, timeout=3)
        try:
            token = self.env.get("FREECAD_MCP_TOKEN", "")
            headers = []
            if token:
                if token.isascii():
                    headers = [("Authorization", "Bearer " + token)]
                else:
                    import base64
                    headers = [("Authorization", "Basic " + base64.b64encode((":" + token).encode()).decode())]
            with xmlrpc.client.ServerProxy("http://127.0.0.1:9875", transport=Transport(headers=headers)) as rpc:
                result = rpc.ping()
            return "FreeCAD XML-RPC ping succeeded on loopback:9875. Stdio MCP/tool execution still requires a provider test." if result else "XML-RPC answered ping but did not confirm readiness."
        except xmlrpc.client.Fault as e:
            return self.redact("XML-RPC reachable but ping was rejected (authentication or addon version): " + str(e))
        except (OSError, xmlrpc.client.ProtocolError) as e:
            return self.redact("MCP bridge unavailable on loopback:9875: " + str(e) +
                               ". Enable the FreeCAD MCP addon server. For Flatpak, check shared networking; "
                               "do not bind the server to an external interface.")

    def diagnostics(self, tools=None, probe=True):
        report = {"os": self.info.os, "architecture": self.info.architecture,
                  "freecad_version": self.info.freecad_version, "installation": self.info.installation,
                  "sandbox": self.info.sandbox, "confinement": self.info.confinement,
                  "application_id": self.info.app_id,
                  "network_shared": self.info.network_shared, "execution_mechanisms": self.info.mechanisms,
                  "configuration_directory": str(self.info.config_dir), "data_directory": str(self.info.data_dir),
                  "cache_directory": str(self.info.cache_dir), "temporary_directory": str(self.info.temp_dir),
                  "addon_directory": str(self.info.addon_dir), "executables": {}}
        report["flatpak_spawn_present"] = bool(self._spawn_path()) if self.info.sandbox == "flatpak" else False
        try:
            report["addon_version"] = ElementTree.parse(self.info.addon_dir / "package.xml").getroot().find("{*}version").text
        except (OSError, ElementTree.ParseError, AttributeError):
            report["addon_version"] = "unknown"
        if self.info.sandbox == "flatpak" and self.preferences.get("allow_host") and probe:
            try:
                self.probe_host()
            except PlatformError as e:
                report["host_issue"] = str(e)
        for tool in (tools if tools is not None else TOOLS):
            try:
                codex_execution = self.execution('codex')
                if tool == 'docker' and codex_execution.kind == 'docker':
                    exe = codex_execution.docker_executable() if probe else codex_execution._docker
                    report['executables'][tool] = {'path': exe.path if exe else self.preferences.get('overrides', {}).get('docker') or 'Automatic discovery (not tested)',
                        'scope': 'host' if self.info.sandbox == 'flatpak' else 'local',
                        'version': self.versions.get(('docker', exe.scope, exe.path), 'not tested') if exe else 'not tested'}
                    continue
                execution = self.execution(tool)
                if execution.kind != 'native':
                    report['executables'][tool] = {'path': execution.candidate().path, 'scope': execution.kind}
                    report['docker'] = execution.connection_test() if probe else {'status': 'Not tested. Use Test connection.'}
                    continue
                exe = self.resolve_for_execution(tool) if probe else self.discover(tool)
                report["executables"][tool] = {"path": exe.path, "scope": exe.scope,
                    "version": self.versions.get((tool, exe.scope, exe.path), "not tested")} if exe else {"status": self.errors.get(tool, "not found")}
            except PlatformError as e:
                report["executables"][tool] = {"status": str(e)}
                scope = self.preferences.get("scopes", {}).get(tool, "auto")
                candidate = self._resolved.get((tool, scope))
                if candidate:
                    report["executables"][tool].update(path=candidate.path, scope=candidate.scope)
        report["host_execution"] = self.host_status
        report["catalog_issues"] = {k: v for k, v in self.errors.items() if k.endswith("_models")}
        report['execution_issues'] = {k: v for k, v in self.errors.items() if k.startswith('docker_')}
        report["mcp"] = "Not tested. Use Test MCP connectivity (loopback XML-RPC ping)."
        report['codex_bridge'] = {'status': 'ready' if self.bridge_broker and not self.bridge_broker.closed else 'not initialized',
                                 'transport': 'bundled stdio MCP / authenticated private loopback',
                                 'requires_external_mcp_addon': False, 'requires_uvx': False}
        if self.info.sandbox == "snap" and self.info.confinement not in ("classic", "devmode"):
            report["permission_issue"] = "Strict/unknown Snap confinement: host CLI execution is not supported. Try local HTTP AI; network access still depends on Snap interfaces."
        return self.redact(report)


_SERVICE = None


def service():
    global _SERVICE
    if _SERVICE is None:
        try:
            import FreeCAD
        except ImportError:
            FreeCAD = None
        _SERVICE = RuntimeService(detect_runtime(FreeCAD), load_preferences(FreeCAD))
    return _SERVICE


def reload_preferences():
    import FreeCAD
    svc = service()
    svc.preferences = load_preferences(FreeCAD)
    svc.invalidate()
    return svc


def expand_path(text, env):
    """Expand only the selected namespace's variables, including Windows-style overrides."""
    home = env.get("HOME") or env.get("USERPROFILE") or str(Path.home())
    if text == "~" or text.startswith(("~/", "~\\")):
        text = home + text[1:]
    text = re.sub(r"\$(?:\{(\w+)\}|(\w+))|%(\w+)%",
                  lambda m: env.get(next(g for g in m.groups() if g), m.group(0)), text)
    return text


def shutdown_all():
    """Includes short-lived diagnostics services as well as the provider service."""
    for svc in list(_SERVICES):
        svc.shutdown()


atexit.register(shutdown_all)
