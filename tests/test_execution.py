# Created 2026-11-30: execution environment contracts. Original Chat CAD by Vittuu; LGPL-2.1.
# Modified 2026-11-30: bundled Python adapter dependency and configuration contracts.
"""Mock Docker/Flatpak; real helper tests run only disposable Linux processes, not containers."""
import dataclasses
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).absolute().parent.parent))
import chatcad_execution as E
import chatcad_platform as P


class ExecutionFixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='chatcad docker ü, ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.shared = self.root / 'Shared Workspace, ü'
        self.shared.mkdir()
        self.info = dataclasses.replace(P.detect_runtime(env={'HOME': str(self.root)}, system='Linux',
            exists=lambda _p: False), home=self.root, data_dir=self.root / 'data')
        self.cfg = dict(E.DEFAULTS, environment='docker', shared_workspace=str(self.shared))
        self.svc = P.RuntimeService(self.info, {'codex_execution': self.cfg}, env={'HOME': str(self.root), 'PATH': '/usr/bin'})
        self.addCleanup(self.svc.shutdown)
        self.env = self.svc.execution('codex')
        self.env._docker = P.Executable('/usr/bin/docker', tool='docker')
        self.env.container_id = 'a' * 64

    def invocation(self, *args, **kwargs):
        obj = self.env.new_invocation(*args, **kwargs)
        self.addCleanup(obj.close)
        return obj

    def inspected(self, **kwargs):
        return dict(id='a' * 64, running=True, paused=False, network='host',
                    mounts=[{'Destination': '/workspace', 'Type': 'bind', 'RW': True, 'Source': str(self.shared)}], **kwargs)


class ExecutionTests(ExecutionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        cleanup = patch.object(self.svc, 'run_cleanup', return_value=P.Result(0))
        cleanup.start()
        self.addCleanup(cleanup.stop)
        local = patch.object(self.env, 'require_local_engine', return_value='Local Docker')
        local.start()
        self.local_context_mock = local
        self.addCleanup(local.stop)

    def test_native_is_default_and_command_stays_native(self):
        svc = P.RuntimeService(self.info, env={'HOME': str(self.root)})
        self.addCleanup(svc.shutdown)
        env = svc.execution('codex')
        self.assertEqual(env.kind, 'native')
        exe = P.Executable('/usr/bin/codex', tool='codex')
        with patch.object(svc, 'discover', return_value=exe):
            cmd = env.command(exe, ['exec', '-', 'a & b'], cwd=str(self.shared))
        self.assertEqual(cmd.argv, ['/usr/bin/codex', 'exec', '-', 'a & b'])
        self.assertEqual(cmd.cwd, str(self.shared))
        self.assertNotIn('docker', cmd.argv)

    def test_docker_command_streaming_stdin_no_tty_no_native_codex(self):
        inv = self.invocation(cwd='/home/somewhere/part.FCStd')
        with patch.object(self.svc, 'discover', side_effect=AssertionError('Native Codex must not be discovered')):
            self.assertEqual(self.env.candidate().scope, 'docker')
            cmd = self.env.command(self.env.candidate(), ['exec', '--json', '-'], invocation=inv)
            mcp, args = self.env.bundled_mcp('/workspace/private-bridge.json')
        self.assertEqual(cmd.argv[:5], ['/usr/bin/docker', 'exec', '-i', '--workdir', '/workspace'])
        self.assertIn('a' * 64, cmd.argv)
        self.assertEqual(cmd.argv[-4:], ['codex', 'exec', '--json', '-'])
        self.assertNotIn('-t', cmd.argv)
        self.assertNotIn('/home/somewhere/part.FCStd', cmd.argv)
        self.assertIs(cmd.lifecycle, inv)
        self.assertEqual(mcp, 'python3')
        self.assertEqual(args[0], '-c')
        self.assertEqual(args[-1], '/workspace/private-bridge.json')
        self.assertNotIn('freecad-mcp', args)
        self.assertNotIn('--freecadcmd', args)

    def test_flatpak_docker_uses_host_bridge_and_consent(self):
        self.svc.info = dataclasses.replace(self.info, sandbox='flatpak', network_shared=True)
        self.env._docker = P.Executable('/host/bin/docker', 'host', 'docker')
        self.svc._host_env = {'HOME': '/home/user', 'PATH': '/usr/bin'}
        inv = self.invocation()
        with self.assertRaisesRegex(P.PlatformError, 'disabled'):
            inv.command(['codex', '--version'])
        self.svc.preferences['allow_host'] = True
        with patch.object(self.svc, '_spawn_path', return_value='/usr/bin/flatpak-spawn'):
            cmd = inv.command(['codex', '--version'])
        self.assertEqual(cmd.argv[0:3], ['/usr/bin/flatpak-spawn', '--host', '--watch-bus'])
        self.assertIn('/host/bin/docker', cmd.argv)
        self.assertIn('exec', cmd.argv)
        self.assertEqual(cmd.argv[-2:], ['codex', '--version'])
        # Cleanup has captured the specific authorized bridge; later preference revocation
        # must not strand the already running container process.
        self.svc.preferences['allow_host'] = False
        with patch.object(self.svc, 'run_cleanup', return_value=P.Result(0)) as cleanup:
            inv.terminate(True)
        self.assertIn('/host/bin/docker', cleanup.call_args.args[0].argv)
        self.assertEqual(cleanup.call_args.args[0].argv[-3:], ['cancel', inv.token, 'kill'])

    def test_host_missing_bridge_and_docker_errors_are_actionable(self):
        self.svc.info = dataclasses.replace(self.info, sandbox='flatpak')
        self.svc.preferences['allow_host'] = True
        self.env._docker = None
        with patch.object(self.svc, '_spawn_path', return_value=None):
            with self.assertRaisesRegex(P.PlatformError, 'flatpak-spawn'):
                self.env.docker_executable()
        for stderr, word in [('permission denied on docker.sock', 'rootless'),
                             ('Cannot connect to the Docker daemon', 'Engine'),
                             ('No such container: missing', 'not found'), ('container is not running', 'stopped')]:
            with self.subTest(stderr=stderr), self.assertRaisesRegex(P.PlatformError, word):
                self.env.require_result(P.Result(1, stderr=stderr), 'Connection')

    def test_missing_and_stopped_containers(self):
        with patch.object(self.env, 'run_docker', side_effect=[P.Result(0, stdout='"linux"'),
                P.Result(1, stderr='No such object: freecad_codex')]):
            with self.assertRaisesRegex(P.PlatformError, 'not found'):
                self.env.inspect_container()
        data = self.inspected()
        data['running'] = False
        with patch.object(self.env, 'run_docker', side_effect=[P.Result(0, stdout='"linux"'), P.Result(0, stdout=json.dumps(data))]):
            with self.assertRaisesRegex(P.PlatformError, 'stopped'):
                self.env.inspect_container()

    def test_container_versions_and_auth_are_independent_of_host_workspace(self):
        self.env.config['shared_workspace'] = str(self.root / 'missing workspace')
        calls = []
        def run(argv, *args, **kwargs):
            calls.append(argv)
            if argv[0] == 'info': return P.Result(0, stdout='"linux"')
            if argv[0] == 'inspect': return P.Result(0, stdout=json.dumps(self.inspected()))
            return P.Result(0, stdout='Docker version')
        def probe(argv, *args, **kwargs):
            calls.append(argv)
            return P.Result(1, stderr='not logged in') if argv[-2:] == ['login', 'status'] else P.Result(0, stdout='tool version')
        with patch.object(self.env, 'run_docker', side_effect=run), patch.object(self.env, 'raw_exec', return_value=P.Result(0, stdout='Python 3.12')), \
                patch.object(self.env, 'exec_owned', side_effect=probe):
            report = self.env.connection_test()
        checks = report['checks']
        self.assertTrue(checks['codex']['ok'])
        self.assertTrue(checks['python']['ok'])
        self.assertFalse(checks['authentication']['ok'])
        self.assertFalse(checks['shared_workspace']['ok'])
        self.assertIn(['codex', 'login', 'status'], calls)
        self.assertIn(['python3', '--version'], calls)
        self.assertNotIn('xmlrpc', checks)
        self.assertFalse(checks['bundled_mcp']['ok'])

    def test_missing_python_and_builtin_bridge_are_reported_separately(self):
        with patch.object(self.env, 'inspect_container', return_value=self.inspected()), \
                patch.object(self.env, 'run_docker', return_value=P.Result(0, stdout='Docker')), \
                patch.object(self.env, 'raw_exec', return_value=P.Result(0, stdout='Python 3.12')), \
                patch.object(self.env, 'check_workspace', return_value='shared'), \
                patch.object(self.env, 'exec_owned', side_effect=lambda args, *_: P.Result(127, stderr='python missing')
                             if args[0] == 'python3' else P.Result(0, stdout='logged in')):
            report = self.env.connection_test()
        self.assertTrue(report['checks']['authentication']['ok'])
        self.assertFalse(report['checks']['python']['ok'])
        self.assertFalse(report['checks']['bundled_mcp']['ok'])
        self.assertNotIn('uvx', report['checks'])

    def test_old_python_is_not_cached_as_a_valid_dependency(self):
        def version(argv, *_):
            return P.Result(0, stdout='Python 3.8.10' if argv[0] == 'python3' else 'codex 1.0')
        with patch.object(self.env, 'inspect_container', return_value=self.inspected()), \
                patch.object(self.env, 'check_workspace'), \
                patch.object(self.env, 'exec_owned', side_effect=version) as run:
            for _ in range(2):
                with self.assertRaisesRegex(P.PlatformError, 'Python 3.9'):
                    self.env.prepare()
                self.assertNotIn('python', self.env.versions)
        self.assertEqual(sum(call.args[0][0] == 'python3' for call in run.call_args_list), 2)

    def test_path_translation_rejects_traversal_and_symlink_escape(self):
        path = self.shared / 'folder ü' / 'image, 2.png'
        path.parent.mkdir()
        path.write_bytes(b'image')
        self.assertEqual(self.env.to_container(path), '/workspace/folder ü/image, 2.png')
        with self.assertRaises(P.PlatformError): self.env.to_container(self.shared / '..' / 'secret')
        with self.assertRaises(P.PlatformError): self.env.to_container(self.root / 'outside')
        if os.name != 'nt':
            (self.shared / 'escape').symlink_to(self.root)
            with self.assertRaises(P.PlatformError): self.env.to_container(self.shared / 'escape/secret')

    def test_attachment_staging_comma_unicode_and_only_owned_file_cleanup(self):
        source = self.root / 'outside, attachment ü.png'
        source.write_bytes(b'image contents')
        user = self.shared / 'keep.txt'
        user.write_text('user owned')
        inv = self.invocation(images=[source])
        self.assertEqual(inv.cwd, '/workspace')
        self.assertNotIn(',', inv.images[0])
        self.assertTrue(inv.images[0].startswith('/tmp/chatcad-'))
        self.assertEqual((inv.folder / inv.assets[0][0]).read_bytes(), source.read_bytes())
        unexpected = inv.folder / 'user-file'
        unexpected.write_text('preserve')
        inv.close()
        self.assertEqual(user.read_text(), 'user owned')
        self.assertEqual(source.read_bytes(), b'image contents')
        self.assertEqual(unexpected.read_text(), 'preserve')

    def test_arguments_are_data_and_credentials_are_not_forwarded(self):
        inv = self.invocation()
        prompt = 'name; $(touch BAD) & "quotes"\nUnicode ü'
        command = inv.command(['codex', 'exec', prompt])
        self.assertEqual(command.argv[-1], prompt)
        self.assertNotIn('sh', command.argv)
        self.assertNotIn('--privileged', command.argv)
        with self.assertRaisesRegex(P.PlatformError, 'secret'):
            inv.command(['codex'], {'OPENAI_API_KEY': 'keep-private'})
        self.env.config['container'] = 'name --privileged'
        with self.assertRaises(P.PlatformError): self.env.validate_settings()

    def test_session_lock_and_targeted_cleanup(self):
        inv = self.invocation(session='thread-1')
        with self.assertRaisesRegex(P.PlatformError, 'still running'):
            self.env.new_invocation(session='thread-1')
        with patch.object(self.svc, 'run_cleanup', return_value=P.Result(0)) as cleanup:
            inv.command(['codex', 'exec', 'resume', 'thread-1', '-'])
            inv.terminate(True)
            inv.close()
            cmd = cleanup.call_args_list[0].args[0].argv
        self.assertEqual(cmd[-3:], ['cancel', inv.token, 'kill'])
        self.assertNotIn('stop', cmd)
        self.assertNotIn('pkill', cmd)
        self.invocation(session='thread-1')

    def test_model_cache_and_login_use_container_environment(self):
        models = {'models': [{'slug': 'container-model', 'display_name': 'Container model'}]}
        with patch.object(self.env, 'prepare'), patch.object(self.env, 'exec_owned', return_value=P.Result(0, stdout=json.dumps(models))) as run:
            self.assertEqual(self.env.refresh_models(), models)
        self.assertIn('CODEX_HOME', run.call_args.args[0][-1])
        self.assertTrue(self.env.models_loaded)
        self.assertEqual(self.env.manual_login()[-3:], ['codex', 'login', '--device-auth'])
        self.assertIn('freecad_codex', self.env.manual_login())

    def test_existing_running_container_list(self):
        with patch.object(self.env, 'run_docker', return_value=P.Result(0, stdout='freecad_codex\nother-container\n')) as run:
            self.assertEqual(self.env.list_containers(), ['freecad_codex', 'other-container'])
        self.assertEqual(run.call_args.args[0], ['ps', '--filter', 'status=running', '--format', '{{.Names}}'])

    def test_remote_docker_context_rejected_and_local_endpoint_pinned(self):
        self.local_context_mock.stop()
        with patch.object(self.env, 'run_docker', return_value=P.Result(0, stdout='"ssh://remote"')):
            with self.assertRaisesRegex(P.PlatformError, 'remote'):
                self.env.require_local_engine()
        self.svc.env['DOCKER_HOST'] = 'tcp://remote:2375'
        with self.assertRaisesRegex(P.PlatformError, 'local Linux'):
            self.env.require_local_engine()
        self.svc.env.pop('DOCKER_HOST')
        with patch.object(self.env, 'run_docker', return_value=P.Result(0, stdout='"unix:///run/user/1000/docker.sock"')):
            self.env.require_local_engine()
        command = self.env.docker_command(['exec', '-i', 'freecad_codex', 'codex', '--version'])
        self.assertEqual(command.argv[:3], ['/usr/bin/docker', '--host', 'unix:///run/user/1000/docker.sock'])
        self.assertEqual(command.env['DOCKER_CONTEXT'], '')

    def test_settings_persistence_and_native_default(self):
        class Group:
            def __init__(self): self.values = {}
            def GetString(self, key, default): return self.values.get(key, default)
            GetBool = GetInt = GetString
            def SetString(self, key, value): self.values[key] = value
            SetBool = SetInt = SetString
        group = Group()
        fc = types.SimpleNamespace(ParamGet=lambda _key: group)
        self.assertEqual(P.load_preferences(fc)['codex_execution']['environment'], 'native')
        P.save_preferences(fc, {'codex_execution': self.cfg})
        self.assertEqual(P.load_preferences(fc)['codex_execution'], self.cfg)
        self.assertNotIn('config.toml', group.values)

    def test_bundled_bridge_does_not_use_external_xmlrpc_port(self):
        self.svc.rpc_port = 9999
        with patch.object(self.env, 'run_docker', return_value=P.Result(0, stdout='Docker')), \
                patch.object(self.env, 'inspect_container', return_value=self.inspected()), \
                patch.object(self.env, 'raw_exec', return_value=P.Result(0, stdout='Python 3.12')), \
                patch.object(self.env, 'check_workspace', return_value='shared'), \
                patch.object(self.env, 'exec_owned', return_value=P.Result(0, stdout='logged in')), \
                patch.object(self.env, 'probe_bundled', return_value='Bundled bridge connected') as probe:
            report = self.env.connection_test()
        self.assertTrue(report['checks']['bundled_mcp']['ok'])
        self.assertTrue(probe.called)
        self.assertNotIn('xmlrpc', report['checks'])
        self.assertNotIn('--port', self.env.bundled_mcp('/workspace/private.json')[1])

    def test_sandbox_error_explained_without_disabling_read_only_mode(self):
        text = self.env.explain_error('bwrap: unshare failed: Operation not permitted')
        self.assertIn('read-only sandbox was retained', text)
        self.assertNotIn('danger-full-access', text)


@unittest.skipUnless(sys.platform.startswith('linux'), 'Actual Linux helper processes; not Docker integration')
class ContainerHelperTests(ExecutionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.env.config['workspace'] = str(self.shared)
        self.ready = threading.Event()
        def transport(args, cancelled=None, supervise=True):
            self.assertEqual(args[0], 'exec')
            i, cwd = 1, None
            while args[i].startswith('-'):
                flag = args[i]
                i += 1
                if flag == '--workdir': cwd, i = args[i], i + 1
            self.assertEqual(args[i], 'a' * 64)
            self.assertEqual(args[i + 1], 'python3')
            return self.svc.command(P.Executable(sys.executable), args[i + 2:], cwd=cwd)
        self.transport = patch.object(self.env, 'docker_command', side_effect=transport)
        self.transport.start()
        self.addCleanup(self.transport.stop)

    def helper(self, code, images=()):
        inv = self.invocation(images=images)
        command = inv.command([sys.executable, '-u', '-c', code])
        owned = P.OwnedProcess(self.svc, command, lambda _chunk: self.ready.set()).start()
        return inv, owned

    def test_helper_streams_stdin_and_resolves_staged_images(self):
        source = self.root / 'image, ü.png'
        source.write_bytes(b'image-data')
        inv = self.invocation(images=[source])
        code = 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).read_bytes().decode()); print(sys.stdin.read())'
        command = inv.command([sys.executable, '-u', '-c', code, inv.images[0]])
        result = self.svc.run_command(command, input_data='prompt ü'.encode())
        self.assertEqual(result.code, 0, result)
        self.assertIn('image-data', result.stdout)
        self.assertIn('prompt ü', result.stdout)
        self.assertFalse(inv.folder.exists())

    def test_helper_cancel_cleans_descendants_without_killing_other_session(self):
        marker = self.root / 'orphan'
        child = "import pathlib,time; time.sleep(1.2); pathlib.Path(" + repr(str(marker)) + ").write_text('orphan')"
        code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) + "],start_new_session=True); print('ready',flush=True); time.sleep(60)"
        unrelated = P.OwnedProcess(self.svc, self.svc.command(P.Executable(sys.executable), ['-c', 'import time;time.sleep(60)'])).start()
        inv, owned = self.helper(code)
        try:
            self.assertTrue(self.ready.wait(5))
            owned.cancel()
            self.assertTrue(owned.wait(10).cancelled)
            self.assertIsNone(unrelated.proc.poll())
            time.sleep(1.3)
            self.assertFalse(marker.exists())
            self.assertFalse(inv.folder.exists())
        finally:
            unrelated.cancel()
            unrelated.wait(5)

    def test_helper_heartbeat_loss_and_natural_exit_clean_descendants(self):
        for natural in (False, True):
            with self.subTest(natural=natural):
                self.ready.clear()
                marker = self.root / ('orphan-' + str(natural))
                child = "import pathlib,time;time.sleep(1.2);pathlib.Path(" + repr(str(marker)) + ").write_text('orphan')"
                code = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(child) + "],start_new_session=True);print('ready',flush=True);time.sleep(" + ('0.1' if natural else '60') + ')'
                inv, owned = self.helper(code)
                self.assertTrue(self.ready.wait(5))
                if not natural:
                    inv.lease.unlink()  # Simulate a vanished shared mount/host heartbeat.
                owned.wait(10)
                time.sleep(1.3)
                self.assertFalse(marker.exists())

    def test_client_cancellation_with_unavailable_docker_still_stops_remote_invocation(self):
        marker = self.root / 'remote orphan'
        child = "import pathlib,time;time.sleep(1.2);pathlib.Path(" + repr(str(marker)) + ").write_text('orphan')"
        code = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(child) + "],start_new_session=True);print('ready',flush=True);time.sleep(60)"
        inv = self.invocation()
        remote_command = inv.command([sys.executable, '-u', '-c', code])
        remote_command.lifecycle = None  # Separate process, as with containerd's remote exec.
        remote = P.OwnedProcess(self.svc, remote_command, lambda _: self.ready.set()).start()
        proxy_command = self.svc.command(P.Executable(sys.executable), ['-c', 'import time;time.sleep(60)'])
        proxy_command.lifecycle = inv
        proxy = P.OwnedProcess(self.svc, proxy_command).start()
        try:
            self.assertTrue(self.ready.wait(5))
            with patch.object(self.svc, 'run_cleanup', return_value=P.Result(1, error='Docker unavailable')):
                proxy.cancel()
                self.assertTrue(proxy.wait(5).cancelled)
                remote.wait(5)
            time.sleep(1.3)
            self.assertFalse(marker.exists())
            self.assertIn('heartbeat', self.svc.errors['docker_cleanup'])
        finally:
            if remote.proc.poll() is None:
                remote.cancel()
                remote.wait(5)


if __name__ == '__main__':
    unittest.main()
