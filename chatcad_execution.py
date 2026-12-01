# Created 2026-11-30: native and Docker execution environments. Original Chat CAD by Vittuu; LGPL-2.1.
# Modified 2026-11-30: bundled Codex MCP adapter, private per-turn descriptors and Python checks.
"""Provider-independent execution boundary. Blocking operations belong in workers."""
import json
import os
from pathlib import Path, PurePosixPath
import re
import threading
import uuid

import chatcad_platform as P

DEFAULTS = {'environment': 'native', 'container': 'freecad_codex', 'workspace': '/workspace',
            'shared_workspace': '~/freecad_codex_workspace', 'codex': 'codex', 'uvx': 'uvx', 'python': 'python3'}
PARAMETERS = {'environment': 'CodexExecution', 'container': 'DockerContainer',
              'workspace': 'DockerWorkspace', 'shared_workspace': 'DockerSharedWorkspace',
              'codex': 'DockerCodexExecutable', 'uvx': 'DockerUVXExecutable', 'python': 'DockerPythonExecutable'}
_SESSIONS = set()
_SESSION_LOCK = threading.Lock()


def require_python(version):
    match = re.search(r'Python\s+(\d+)\.(\d+)', version)
    if not match or tuple(map(int, match.groups())) < (3, 9):
        raise P.PlatformError('The bundled Chat CAD adapter requires Python 3.9 or newer.')
    return version


def settings(service):
    return dict(DEFAULTS, **service.preferences.get('codex_execution', {}))


def environment(service, tool):
    kind = settings(service)['environment'] if tool == 'codex' else 'native'
    if kind not in ('native', 'docker'):
        raise P.PlatformError('Unknown execution environment. Select Native or Docker in Settings.')
    return DockerEnvironment(service, tool) if kind == 'docker' else NativeEnvironment(service, tool)


class Invocation:
    def __init__(self, cwd=None, images=(), environment=None):
        self.cwd, self.images = cwd, list(images)
        self.environment = environment
        self.bridge_lease = None
        self.bridge_files = []

    def attach_bridge(self, lease):
        self.bridge_lease = lease
        self.environment.service._secrets.append(lease.token)
        path = self.bridge_file(lease.descriptor())
        return self.environment.bundled_mcp(path)

    def bridge_file(self, data):
        folder = self.environment.service.info.data_dir / 'chatcad_bridge'
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / (uuid.uuid4().hex + '.json')
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w', encoding='utf-8') as stream:
            json.dump(data, stream)
        self.bridge_files.append(path)
        self.environment.service._runtime_files.add(str(path))
        candidate = self.environment.candidate()
        return self.environment.service.host_path(path) if candidate and candidate.scope == 'host' else str(path)

    def revoke_bridge(self):
        if self.bridge_lease:
            self.bridge_lease.revoke()

    def started(self):
        return

    def terminate(self, force=False):
        self.revoke_bridge()

    def close(self):
        self.revoke_bridge()
        for path in self.bridge_files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue
            self.environment.service._runtime_files.discard(str(path))

    def bind_session(self, session):
        return True


class NativeEnvironment:
    kind = 'native'
    async_catalog = False

    def __init__(self, service, tool):
        self.service, self.tool = service, tool

    def candidate(self):
        return self.service.discover(self.tool)

    def prepare(self, program, cancelled=None):
        exe = self.service.resolve_for_execution(self.tool, cancelled) if self.tool in P.TOOLS else P.Executable(program)
        if self.tool == 'codex':
            self.adapter_python(cancelled)
        if self.tool in ('claude', 'agy') and exe.scope == 'host':
            uvx = self.service.discover_host('uvx', cancelled)
            if not uvx:
                raise P.PlatformError(self.service.errors.get('uvx', 'Host uvx unavailable.'))
            self.service.validate(uvx, cancelled)
        return exe

    def new_invocation(self, cwd=None, images=(), session=None):
        return Invocation(cwd, images, self)

    def command(self, exe, args, cwd=None, overrides=None, invocation=None, login=False, cancelled=None):
        self.service.verify_host_access(exe, cwd, cancelled)
        command = self.service.login_command(exe, args) if login else self.service.command(exe, args, cwd, overrides)
        if invocation and invocation.bridge_lease:
            command.lifecycle = invocation
        return command

    def adapter_python(self, cancelled=None, validate=True):
        candidate = self.candidate()
        scope = 'host' if candidate and candidate.scope == 'host' else self.service.preferences.get('scopes', {}).get('codex', 'auto')
        if scope == 'host':
            if not self.service.info.network_shared:
                raise P.PlatformError('Host Codex needs shared loopback networking with FreeCAD Flatpak for its bundled bridge.')
            exe = self.service._resolved.get(('python', 'host'))
            if not exe and validate:
                exe = self.service.discover_host('python', cancelled)
        else:
            exe = self.service.discover('python', 'local')
        if not exe:
            raise P.PlatformError('Python 3.9+ is needed for the bundled Codex adapter. Configure the python executable path; uvx and the separate FreeCAD MCP addon are not needed for Codex.')
        if validate:
            require_python(self.service.validate(exe, cancelled))
        return exe

    def bundled_mcp(self, config_path):
        python = self.adapter_python(validate=False)
        source = (Path(__file__).parent / 'chatcad_mcp.py').read_text(encoding='utf-8')
        return python.path, ['-c', source, str(config_path)]

    def probe_bundled(self, cancelled=None):
        broker = self.service.bridge_broker
        if broker is None or broker.closed:
            raise P.PlatformError('Open Chat CAD inside FreeCAD to initialize its built-in bridge, then test again.')
        # Resolve the provider first: automatic Flatpak discovery may select host
        # execution, so its adapter must use host Python rather than sandbox Python.
        self.prepare(self.tool, cancelled)
        lease = broker.new_lease(plan=True)
        invocation = None
        try:
            invocation = self.new_invocation()
            invocation.attach_bridge(lease)
            path = invocation.bridge_path if isinstance(invocation, DockerInvocation) else str(invocation.bridge_files[-1])
            source = (Path(__file__).parent / 'chatcad_mcp.py').read_text(encoding='utf-8')
            if self.kind == 'docker':
                command = invocation.command([self.config['python'], '-c', source, '--check', path])
            else:
                python = self.adapter_python(cancelled)
                if python.scope == 'host':
                    path = self.service.host_path(path)
                self.service.verify_host_access(python, cancelled=cancelled)
                command = self.service.command(python, ['-c', source, '--check', path])
                command.lifecycle = invocation
            result = self.service.run_command(command, timeout=10, cancelled=cancelled)
            if result.code != 0 or result.error:
                raise P.PlatformError('Cannot connect to Chat CAD\'s bundled MCP bridge. Check Python, shared workspace visibility and Flatpak host/shared-network permissions.')
            return 'Chat CAD bundled MCP bridge connected. No CAD tool was executed.'
        finally:
            if invocation:
                invocation.close()
            lease.close(False)

    def image_argument(self, path, normalize):
        path = normalize(path)
        candidate = self.candidate()
        return self.service.stage_for_host(path) if candidate and candidate.scope == 'host' else path

    def working_directory(self, cwd):
        candidate = self.candidate()
        return self.service.host_path(cwd) if cwd and candidate and candidate.scope == 'host' else cwd

    def manual_login(self):
        return None

    def explain_error(self, message):
        return message

    def model_cache(self):
        cache = self.service.codex_cache()
        if cache is None:
            self.service.errors['codex_models'] = 'Using the account default model: host-only Codex cache is not read from the sandbox.'
            return None
        with cache.open(encoding='utf-8') as stream:
            return json.load(stream)


_WORKSPACE = """
import json, pathlib, sys
root, marker, nonce = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
if not root.is_dir() or marker.read_text() != nonce:
    raise RuntimeError('Configured shared workspace is not the same directory inside Docker')
marker.write_text(nonce + '-container')
print('Shared workspace is readable and writable in both environments.')
"""
_MODELS = """
import json, os, pathlib
path = pathlib.Path(os.environ.get('CODEX_HOME', str(pathlib.Path.home()/'.codex'))) / 'models_cache.json'
if path.stat().st_size > 2000000:
    raise RuntimeError('Model cache is too large')
data = json.loads(path.read_text())
print(json.dumps({'models': [{'slug': m.get('slug'), 'display_name': m.get('display_name')}
    for m in data.get('models', [])[:100] if isinstance(m, dict)]}))
"""


class DockerEnvironment(NativeEnvironment):
    kind = 'docker'
    async_catalog = True

    def __init__(self, service, tool='codex'):
        super().__init__(service, tool)
        self.config = settings(service)
        self._docker = None
        self._endpoint = None
        self.container_id = None
        self._models = None
        self.models_loaded = False
        self.versions = {}
        self._prepare_lock = threading.RLock()

    def validate_settings(self):
        if self.service.info.os != 'Linux':
            raise P.PlatformError('Docker execution currently targets Linux Docker Engine with host networking. Use Native on Windows/macOS.')
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*', self.config['container']):
            raise P.PlatformError('Enter a container name or ID without flags, whitespace or shell syntax.')
        path = PurePosixPath(self.config['workspace'])
        if not path.is_absolute() or '..' in path.parts or str(path) in ('/', '/root', '/home', '/tmp'):
            raise P.PlatformError('Choose a dedicated absolute container workspace, for example /workspace.')
        for name in ('codex', 'python'):
            value = self.config[name]
            if not value or value.startswith('-') or '\x00' in value or '\n' in value or not (
                    PurePosixPath(value).is_absolute() or re.fullmatch(r'[a-zA-Z0-9_.-]+', value)):
                raise P.PlatformError('Configure a container executable name or absolute path, without command arguments: ' + name)

    def candidate(self):
        # GUI-safe symbolic candidate; no native Codex or uvx discovery in Docker mode.
        return P.Executable(self.config['codex'], 'docker', self.tool)

    def shared_root(self):
        path = Path(P.expand_path(self.config['shared_workspace'], self.service.env))
        if not path.is_absolute() or '..' in path.parts:
            raise P.PlatformError('The host shared workspace must be an absolute path (or start with ~/), without .. components.')
        root = path.resolve()
        home = self.service.info.home.resolve()
        if root == home or root in home.parents or root == Path(root.anchor):
            raise P.PlatformError('Choose a dedicated shared workspace; do not share your entire home directory or filesystem.')
        if not root.is_dir():
            raise P.PlatformError('Create the dedicated shared workspace and mount it in the container: ' + str(path) +
                                  '. For Flatpak, grant access only to this directory if needed; see docs/docker-codex.md.')
        return root

    def to_container(self, path):
        """Resolve symlinks before checking containment; never translate arbitrary host paths."""
        path = Path(path)
        if '..' in path.parts:
            raise P.PlatformError('Parent traversal is not allowed in shared workspace paths.')
        try:
            relative = path.resolve().relative_to(self.shared_root())
        except ValueError:
            raise P.PlatformError('This host path is outside the configured shared workspace.')
        return str(PurePosixPath(self.config['workspace']).joinpath(*relative.parts))

    def working_directory(self, cwd):
        # Active document paths stay on the FreeCAD side and are accessed through MCP.
        return str(PurePosixPath(self.config['workspace']))

    def image_argument(self, path, normalize):
        if not re.fullmatch(r'/tmp/chatcad-[a-f0-9]{32}/assets/[a-f0-9]{32}(?:\.[a-zA-Z0-9]+)?', str(path)):
            raise P.PlatformError('Docker attachments must be staged through the shared workspace before building Codex arguments.')
        return str(path)

    def docker_executable(self, cancelled=None):
        if self._docker:
            return self._docker
        if self.service.info.sandbox == 'flatpak':
            self.service.require_host()
            if self.service._host_env is None:
                self.service.probe_host(cancelled)
            exe = self.service.discover_host('docker', cancelled)
            if not exe:
                raise P.PlatformError('Docker is not installed or discoverable on the host. Install Docker Engine or set its host executable override.')
            self.service.validate(exe, cancelled)
        else:
            try:
                exe = self.service.resolve_for_execution('docker', cancelled)
            except P.PlatformError as exc:
                raise P.PlatformError('Docker is unavailable. Install Docker Engine on the host or configure its executable path. ' + str(exc))
        self._docker = exe
        return exe

    def docker_command(self, args, cancelled=None, supervise=True, pin=True):
        endpoint = self._endpoint if pin else None
        if endpoint:
            args = ['--host', endpoint, *args]
        return self.service.command(self.docker_executable(cancelled), args,
                                    cwd='/' if self.service.info.sandbox == 'flatpak' else None,
                                    overrides={'DOCKER_CONTEXT': ''} if endpoint else None, supervise=supervise)

    def run_docker(self, args, cancelled=None, timeout=10, selected_context=False):
        return self.service.run_command(self.docker_command(args, cancelled, pin=not selected_context), timeout=timeout, cancelled=cancelled)

    def require_result(self, result, action):
        if result.cancelled:
            raise P.PlatformError('Request cancelled.')
        if result.code == 0 and not result.error:
            return result.stdout.strip() or result.stderr.strip()
        text = self.service.redact(result.error or result.stderr or result.stdout)[:600]
        lower = text.lower()
        if 'permission denied' in lower or 'access is denied' in lower:
            hint = 'The current user cannot access Docker. Review Docker group/rootless socket permissions outside FreeCAD; do not run FreeCAD as root.'
        elif 'cannot connect' in lower or 'connection refused' in lower or 'daemon' in lower:
            hint = 'Docker Engine is unavailable. Start it yourself and confirm the selected Docker context/socket is local and accessible.'
        elif 'no such container' in lower or 'no such object' in lower:
            hint = 'Container not found. Select an existing running container or start freecad_codex yourself.'
        elif 'not running' in lower or 'paused' in lower:
            hint = 'The container is stopped or paused. Start/unpause it yourself, then test again.'
        else:
            hint = 'Review the Docker executable, container configuration and permissions in Settings.'
        raise P.PlatformError(action + ': ' + hint + (' ' + text if text else ''))

    def inspect_container(self, cancelled=None):
        self.validate_settings()
        self.require_local_engine(cancelled)
        engine = self.require_result(self.run_docker(['info', '--format', '{{json .OSType}}'], cancelled), 'Docker daemon check')
        if engine.strip('"') != 'linux':
            raise P.PlatformError('Use a Linux Docker Engine/container on the same host as FreeCAD.')
        template = ('{"id":{{json .Id}},"running":{{json .State.Running}},"paused":{{json .State.Paused}},'
                    '"network":{{json .HostConfig.NetworkMode}},"mounts":{{json .Mounts}}}')
        raw = self.require_result(self.run_docker(['inspect', '--type', 'container', '--format', template,
                                                 self.config['container']], cancelled), 'Container inspection')
        try:
            data = json.loads(raw)
            if not re.fullmatch(r'[a-f0-9]{64}', data['id']):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            raise P.PlatformError('Docker returned an invalid container inspection response.')
        if not data['running'] or data.get('paused'):
            raise P.PlatformError('The selected container is stopped or paused. Start/unpause it yourself, then test again.')
        if self.container_id and self.container_id != data['id']:
            self.versions.clear()
            self._models, self.models_loaded = None, False
        self.container_id = data['id']  # Pin cleanup and execution to this container, not a reusable name.
        return data

    def require_local_engine(self, cancelled=None):
        """Host networking must refer to this desktop, never an implicit remote Docker context."""
        self.docker_executable(cancelled)
        selected_env = self.service._host_env if self.service.info.sandbox == 'flatpak' else self.service.env
        override = (selected_env or {}).get('DOCKER_HOST', '')
        if override and not override.startswith('unix://'):
            raise P.PlatformError('Docker mode requires a local Linux Engine Unix socket. Select a local Docker context; remote Docker hosts do not share FreeCAD loopback.')
        raw = self.require_result(self.run_docker(['context', 'inspect', '--format', '{{json .Endpoints.docker.Host}}'],
                                  cancelled, selected_context=True), 'Local Docker context')
        try:
            endpoint = override or json.loads(raw)
        except ValueError:
            endpoint = None
        if not isinstance(endpoint, str) or not endpoint.startswith('unix://'):
            raise P.PlatformError('The selected Docker context is remote. Choose a local Linux Engine Unix socket for host-network FreeCAD integration.')
        self._endpoint = endpoint
        return 'Local Docker Engine selected.'

    def raw_exec(self, args, cancelled=None, timeout=10):
        return self.run_docker(['exec', '-i', '--workdir', '/', self.container_id, *args],
                               cancelled, timeout)

    def check_workspace(self, data, cancelled=None):
        workspace = self.working_directory(None)
        mount = next((m for m in data['mounts'] if m.get('Destination', '').rstrip('/') == workspace), None)
        if not mount or mount.get('Type') != 'bind' or not mount.get('RW'):
            raise P.PlatformError('Mount the dedicated host shared workspace read/write at ' + workspace +
                                  ' in the existing container. Parent/home mounts are not accepted as workspace substitutes.')
        # A two-way random marker proves identity across Flatpak aliases and Docker mount namespaces.
        probe = DockerInvocation(self)
        marker = probe.folder / 'workspace-check'
        probe.files.append(marker)
        marker.write_text(probe.token, encoding='utf-8')
        try:
            result = self.raw_exec([self.config['python'], '-c', _WORKSPACE, workspace, self.to_container(marker), probe.token], cancelled)
            text = self.require_result(result, 'Shared workspace check')
            if marker.read_text() != probe.token + '-container':
                raise P.PlatformError('The container workspace is not the configured host shared directory.')
            return text
        finally:
            probe.close()

    def prepare(self, program=None, cancelled=None):
        with self._prepare_lock:
            data = self.inspect_container(cancelled)
            if data['network'] != 'host':
                raise P.PlatformError('The existing container must use Docker host networking to reach Chat CAD\'s private bridge on localhost. Recreate it manually with --network host after reviewing docs/docker-codex.md.')
            if self.service.info.sandbox == 'flatpak' and not self.service.info.network_shared:
                raise P.PlatformError('FreeCAD Flatpak does not report shared networking. Host-network Docker cannot reach its private loopback. Review Flatpak networking permissions manually.')
            self.check_workspace(data, cancelled)
            for tool in ('codex', 'python'):
                if tool not in self.versions:
                    result = self.exec_owned([self.config[tool], '--version'], cancelled)
                    try:
                        version = self.require_result(result, tool + ' availability check')
                        if tool == 'python':
                            require_python(version)
                        self.versions[tool] = version
                    except P.PlatformError as exc:
                        raise P.PlatformError(str(exc) + ' Install ' + tool + ' inside the container; no native installation is required.')
            return self.candidate()

    def new_invocation(self, cwd=None, images=(), session=None):
        self.validate_settings()
        return DockerInvocation(self, images, session)

    def command(self, exe, args, cwd=None, overrides=None, invocation=None, login=False, cancelled=None):
        if login:
            raise P.PlatformError('Log in from a host terminal using the Docker login command shown by Connect.')
        invocation = invocation or self.new_invocation()
        try:
            return invocation.command([self.config['codex'], *args], overrides)
        except Exception:
            invocation.close()
            raise

    def exec_owned(self, argv, cancelled=None, timeout=10):
        invocation = DockerInvocation(self, probe_timeout=timeout)
        try:
            return self.service.run_command(invocation.command(argv), timeout=timeout, cancelled=cancelled)
        finally:
            invocation.close()

    def bundled_mcp(self, config_path):
        source = (Path(__file__).parent / 'chatcad_mcp.py').read_text(encoding='utf-8')
        return self.config['python'], ['-c', source, str(config_path)]

    def manual_login(self):
        selected = self.service._host_env or self.service.env
        docker = self._docker.path if self._docker else P.expand_path(
            self.service.preferences.get('overrides', {}).get('docker') or 'docker', selected)
        prefix = ['env', '-u', 'DOCKER_CONTEXT', docker, '--host', self._endpoint] if self._endpoint else [docker]
        return [*prefix, 'exec', '-it', '--workdir', self.working_directory(None),
                self.config['container'], self.config['codex'], 'login', '--device-auth']

    def list_containers(self, cancelled=None):
        self.require_local_engine(cancelled)
        text = self.require_result(self.run_docker(['ps', '--filter', 'status=running', '--format', '{{.Names}}'], cancelled), 'Container list')
        return [line for line in text.splitlines() if re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*', line)]

    def refresh_models(self, cancelled=None):
        try:
            self.prepare(cancelled=cancelled)
            text = self.require_result(self.exec_owned([self.config['python'], '-c', _MODELS], cancelled), 'Container model cache')
            self._models = json.loads(text)
            self.service.errors.pop('codex_models', None)
        except (P.PlatformError, ValueError) as exc:
            self.service.errors['codex_models'] = 'Using the account default model: ' + self.service.redact(str(exc))
        finally:
            self.models_loaded = True
        return self._models

    def model_cache(self):
        return self._models

    def authentication_check(self, cancelled=None):
        result = self.exec_owned([self.config['codex'], 'login', 'status'], cancelled)
        if result.cancelled:
            raise P.PlatformError('Request cancelled.')
        if result.code != 0 or result.error:
            raise P.PlatformError('Codex authentication failed inside the container. Use Connect for the Docker login command; no native login is required.')
        text = result.stdout + result.stderr
        if 'logged in' not in text.lower() or 'not logged in' in text.lower():
            raise P.PlatformError('Codex is not authenticated inside the container. Use Connect for the Docker login command.')
        # The CLI may mention an API key in its status output. Never include it in a report.
        return 'Codex is authenticated inside the container.'

    def connection_test(self, cancelled=None):
        report = {'environment': 'docker', 'container': self.config['container'], 'checks': {}}
        def check(name, function):
            try:
                text = function()
                report['checks'][name] = {'ok': True, 'detail': text}
                return True
            except Exception as exc:
                report['checks'][name] = {'ok': False, 'detail': self.service.redact(str(exc))}
                return False
        def docker_access():
            self.require_local_engine(cancelled)
            return self.require_result(self.run_docker(['version', '--format', '{{.Server.Version}}'], cancelled), 'Docker access')
        if not check('docker', docker_access):
            return report
        data = {}
        if not check('container', lambda: data.update(self.inspect_container(cancelled)) or 'Container exists and is running.'):
            return report
        if not check('supervisor', lambda: require_python(self.require_result(self.raw_exec([self.config['python'], '--version'], cancelled),
                     'Container Python 3 supervisor (install python3 inside the container)'))):
            return report
        check('host_networking', lambda: self.require_host_network(data))
        for tool in ('codex', 'python'):
            check(tool, lambda t=tool: self.require_result(self.exec_owned([self.config[t], '--version'], cancelled),
                                                         t + ' inside container (install it there if missing)'))
        check('authentication', lambda: self.authentication_check(cancelled))
        check('shared_workspace', lambda: self.check_workspace(data, cancelled))
        check('bundled_mcp', lambda: self.probe_bundled(cancelled))
        report['sandbox'] = 'Read-only Codex sandbox retained. A real request is required to verify sandbox initialization.'
        return self.service.redact(report)

    def require_host_network(self, data):
        if data['network'] != 'host' or (self.service.info.sandbox == 'flatpak' and not self.service.info.network_shared):
            raise P.PlatformError('Use Docker host networking and shared FreeCAD Flatpak networking for the private Chat CAD bridge.')
        return 'Container and FreeCAD share host loopback networking.'

    def explain_error(self, message):
        if re.search(r'bwrap|bubblewrap|landlock|unshare|sandbox.*(?:fail|denied)|operation not permitted', message, re.I):
            message += ('\nCodex sandbox initialization may be blocked by container seccomp/AppArmor or user-namespace policy. '
                        'The read-only sandbox was retained. See docs/docker-codex.md; no sandbox restrictions were disabled automatically.')
        return message


class DockerInvocation(Invocation):
    """Own only addon-created staging files and one remote process group."""
    def __init__(self, environment, images=(), session=None, probe_timeout=None):
        super().__init__(environment.working_directory(None), environment=environment)
        self.environment = environment
        self.token = uuid.uuid4().hex
        self.files, self.assets = [], []
        self._closed = False
        self._close_lock = threading.Lock()
        self._stop = threading.Event()
        self.cleanup_prefix = None
        self.probe_timeout = probe_timeout
        self.session_key = session or None
        if self.session_key:
            with _SESSION_LOCK:
                if self.session_key in _SESSIONS:
                    raise P.PlatformError('This Codex conversation is still running or stopping. Wait for cleanup before resuming it.')
                _SESSIONS.add(self.session_key)
        self.folder = None
        self._force_confirmed = False
        if probe_timeout is not None:
            self.cwd = '/'
            return
        try:
            root = environment.shared_root()
            parent = root / '.chatcad'
            if parent.is_symlink():
                raise P.PlatformError('The addon staging directory must not be a symlink.')
            parent.mkdir(mode=0o700, exist_ok=True)
            self.folder = parent / self.token
            self.folder.mkdir(mode=0o700)
            self.lease = self.folder / 'heartbeat'
            self.files.append(self.lease)
            self.lease.touch(mode=0o600)
            for source in images:
                source = Path(source)
                suffix = source.suffix if re.fullmatch(r'\.[a-zA-Z0-9]+', source.suffix) else ''
                name = uuid.uuid4().hex + suffix
                dest = self.folder / name
                self.files.append(dest)
                with source.open('rb') as src, os.fdopen(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as out:
                    import shutil
                    shutil.copyfileobj(src, out)
                self.assets.append((name, environment.to_container(dest)))
                self.images.append('/tmp/chatcad-' + self.token + '/assets/' + name)
        except Exception:
            self.close()
            raise

    def bind_session(self, session):
        with _SESSION_LOCK:
            if self.session_key == session:
                return True
            if session in _SESSIONS:
                return False
            _SESSIONS.add(session)
            self.session_key = session
        return True

    def bridge_file(self, data):
        path = self.folder / 'bridge.json'
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w', encoding='utf-8') as stream:
            json.dump(data, stream)
        self.files.append(path)
        self.bridge_path = self.environment.to_container(path)
        return self.bridge_path

    def command(self, argv, overrides=None):
        with self.environment._prepare_lock:
            return self._command(argv, overrides)

    def _command(self, argv, overrides=None):
        env = self.environment
        args = ['exec', '-i', '--workdir', self.cwd]
        for key, value in (overrides or {}).items():
            if P._SECRET.search(key):
                raise P.PlatformError('Configure secret environment variables on the container; they must not appear in docker exec arguments.')
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
                raise P.PlatformError('Invalid environment variable name.')
            args += ['--env', key + '=' + str(value)]
        if not env.container_id:
            raise P.PlatformError('Test/prepare the running Docker container before execution.')
        if self.probe_timeout is None:
            os.utime(self.lease, None)
        helper = (Path(__file__).parent / 'chatcad_container.py').read_text(encoding='utf-8')
        args += [env.container_id, env.config['python'], '-c', helper, 'run', self.token,
                 'deadline:' + str(self.probe_timeout) if self.probe_timeout is not None else env.to_container(self.lease),
                 json.dumps(self.assets), *argv]
        # Capture the authorized host bridge for narrowly scoped cleanup after consent revocation.
        prefix = env.docker_command(['exec', '-i', env.container_id, env.config['python'], '-c', helper], supervise=False)
        self.cleanup_prefix = prefix
        command = env.docker_command(args)
        command.lifecycle = self
        return command

    def started(self):
        if self.probe_timeout is not None:
            return
        def heartbeat():
            while not self._stop.wait(1):
                try:
                    os.utime(self.lease, None)
                except OSError:
                    return  # Container watchdog terminates the invocation if the shared mount disappears.
        os.utime(self.lease, None)
        threading.Thread(target=heartbeat, daemon=True).start()

    def terminate(self, force=False):
        self.revoke_bridge()
        self._stop.set()
        if self.probe_timeout is None:
            try:
                self.lease.unlink(missing_ok=True)
            except OSError:
                pass  # Without updates, the container still expires the last heartbeat.
        if self.cleanup_prefix:
            prefix = self.cleanup_prefix
            command = P.Command([*prefix.argv, 'cancel', self.token, 'kill' if force else 'term'], prefix.env, prefix.cwd)
            result = self.environment.service.run_cleanup(command, timeout=3)
            if force and result.code == 0 and not result.error:
                self._force_confirmed = True
                self.environment.service.errors.pop('docker_cleanup', None)
            if result.code != 0 or result.error:
                self.environment.service.errors['docker_cleanup'] = ('Container cleanup could not be confirmed; the heartbeat watchdog will stop the invocation. ' +
                    self.environment.service.redact(result.error or result.stderr)[:300])

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self.revoke_bridge()
        self._stop.set()
        for path in self.files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        if self.folder:
            try:
                self.folder.rmdir()
            except OSError:
                pass  # Preserve any unexpected/user-created files.
        if self.cleanup_prefix:
            prefix = self.cleanup_prefix
            self.environment.service.run_cleanup(P.Command([*prefix.argv, 'clean', self.token], prefix.env, prefix.cwd), timeout=3)
        if self.session_key:
            key = self.session_key
            def release():
                with _SESSION_LOCK:
                    _SESSIONS.discard(key)
            if self.cleanup_prefix and not self._force_confirmed:
                # If Docker/permissions disappeared, wait for the independent 12-second lease.
                timer = threading.Timer(13, release)
                timer.daemon = True
                timer.start()
            else:
                release()
