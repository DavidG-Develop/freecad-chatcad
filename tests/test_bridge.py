# Created 2026-11-30: bundled MCP/GUI bridge tests. Original Chat CAD by Vittuu; LGPL-2.1.
"""Memory HTTP and optional real loopback/stdio; mocked CAD/Qt. No FreeCAD or model login."""
import ast
import base64
import contextlib
import dataclasses
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import queue
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).absolute().parent.parent))
import chatcad_bridge as B
import chatcad_execution as E
import chatcad_mcp as M
import chatcad_platform as P
from test_qt_adapter_mock import fake_qt


class FakeTools:
    def __init__(self):
        self.calls, self.saved, self.resets = [], [], 0
        self.cancel_event = None
        self.started = threading.Event()
        self.turn = None
        self.owner = threading.get_ident()

    def reset(self):
        self.resets += 1

    def begin_turn(self, prompt, backup=True, selection=True):
        self.turn = {'doc': 'Doc', 'prompt': prompt, 'backup': backup, 'selection': selection}

    def end_turn(self, save=True):
        self.saved.append(save)
        return ''

    def dispatch(self, name, args):
        assert threading.get_ident() == self.owner, 'CAD was called off the GUI thread'
        self.calls.append((name, args))
        if args.get('code') == 'wait_for_cancel':
            self.started.set()
            until = time.monotonic() + 3
            while not self.cancel_event.is_set() and time.monotonic() < until:
                time.sleep(0.01)
            return False, 'Cancelled', []
        if name == 'view_screenshot':
            return True, 'image', [b'\x89PNG\r\ntransport-test']
        return True, 'Document inspected', []


def load_gui(core):
    path = Path(__file__).absolute().parent.parent / 'chatcad_bridge_gui.py'
    with patch.dict(sys.modules, {'PySide': types.SimpleNamespace(QtCore=core)}):
        spec = importlib.util.spec_from_file_location('bridge_gui_test', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class MemoryServer:
    """Run the actual BaseHTTPRequestHandler against memory streams, without sockets."""
    def __init__(self, address, handler):
        self.server_address = ('127.0.0.1', 43210)
        self.handler = handler
        self.stopped = threading.Event()

    def serve_forever(self, **_): self.stopped.wait()
    def shutdown(self): self.stopped.set()
    def server_close(self): return


class MemoryConnection:
    def __init__(self, server, host, port, **_):
        self.server, self.host, self.port = server, host, port

    def request(self, method, path, body=b'', headers=None):
        body = body.encode() if isinstance(body, str) else body
        fields = {'Host': '%s:%s' % (self.host, self.port), 'Content-Length': str(len(body))}
        fields.update(headers or {})
        self.raw = ('%s %s HTTP/1.1\r\n' % (method, path) +
                    ''.join('%s: %s\r\n' % item for item in fields.items()) + '\r\n').encode('iso-8859-1') + body

    def getresponse(self):
        class Stream:
            def __init__(self, data): self.source, self.output = io.BytesIO(data), bytearray()
            def makefile(self, *_): return self.source
            def sendall(self, data): self.output.extend(data)
            def settimeout(self, _): return
        stream = Stream(self.raw)
        self.server.handler(stream, ('127.0.0.1', 12345), self.server)
        head, _, body = bytes(stream.output).partition(b'\r\n\r\n')
        reader = io.BytesIO(body)
        return types.SimpleNamespace(status=int(head.split(b' ')[1]), read=reader.read)

    def close(self): return


class BridgeFixture:
    network = False
    def setUp(self):
        if self.network:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM):
                    pass
            except PermissionError:
                self.skipTest('Runtime sandbox denies socket creation; actual loopback integration not run.')
        self.temp = tempfile.TemporaryDirectory(prefix='chatcad bridge ü ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.core, self.events = fake_qt()
        self.gui = load_gui(self.core)
        self.active = 'Doc'
        factory = None if self.network else lambda wake: B.Broker(wake, server_factory=MemoryServer)
        self.manager = self.gui.BridgeManager(tools_factory=FakeTools, active_document=lambda: self.active, broker_factory=factory)
        self.addCleanup(self.manager.shutdown)
        self.broker = self.manager.broker
        if not self.network:
            transport = patch('http.client.HTTPConnection', side_effect=lambda host, port=None, **kwargs:
                MemoryConnection(self.broker.server, host, port, **kwargs))
            transport.start()
            self.addCleanup(transport.stop)
        self.lease = self.manager.begin_turn('make a part')
        self.svc = P.RuntimeService()
        self.addCleanup(self.svc.shutdown)

    def pump(self, condition, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                callback, args = self.events.get(timeout=0.01)
                callback(*args)
            except queue.Empty:
                pass
            if condition():
                return True
        return condition()

    def descriptor(self, lease=None):
        path = self.root / ('private-' + str(time.monotonic_ns()) + '.json')
        path.write_text(json.dumps((lease or self.lease).descriptor()), encoding='utf-8')
        path.chmod(0o600)
        return path

    def http(self, data, token=None, headers=None, path='/chatcad/v1'):
        connection = http.client.HTTPConnection('127.0.0.1', self.broker.port, timeout=3)
        try:
            fields = {'Authorization': 'Bearer ' + (self.lease.token if token is None else token),
                      'Content-Type': 'application/json'}
            fields.update(headers or {})
            connection.request('POST', path, json.dumps(data).encode(), fields)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def call(self, name, arguments=None, request_id=None):
        result = []
        thread = threading.Thread(target=lambda: result.append(self.http({'operation': 'call',
            'request_id': request_id or str(time.monotonic_ns()), 'name': name, 'arguments': arguments or {}})), daemon=True)
        thread.start()
        self.assertTrue(self.pump(lambda: result))
        thread.join(timeout=1)
        return result[0]


class BridgeTests(BridgeFixture, unittest.TestCase):
    def test_adapter_protocol_over_memory_http_uses_actual_dispatcher(self):
        output = io.StringIO()
        adapter = M.Adapter(M.BridgeClient(self.descriptor()), output)
        self.addCleanup(adapter.close)
        def receive(method, number=None, params=None):
            item = {'jsonrpc': '2.0', 'method': method, 'params': params or {}}
            if number is not None: item['id'] = number
            adapter.receive(item)
        receive('tools/list', 0)
        receive('initialize', 1, {'protocolVersion': '2025-06-18', 'capabilities': {},
                                 'clientInfo': {'name': 'test', 'version': '1'}})
        receive('notifications/initialized')
        receive('tools/list', 2)
        receive('tools/call', 3, {'name': 'view_screenshot', 'arguments': {}})
        def replies(): return [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertTrue(self.pump(lambda: any(reply['id'] == 3 for reply in replies())))
        by_id = {reply['id']: reply for reply in replies()}
        self.assertEqual(by_id[0]['error']['code'], -32002)
        self.assertEqual(by_id[1]['result']['protocolVersion'], '2025-06-18')
        self.assertIn('execute_code', {tool['name'] for tool in by_id[2]['result']['tools']})
        self.assertEqual(by_id[3]['result']['content'][1]['mimeType'], 'image/png')
        receive('unknown', 4)
        self.assertEqual(replies()[-1]['error']['code'], -32601)
        self.assertNotIn(self.lease.token, output.getvalue())

    def test_main_parser_stdout_is_json_only_with_invalid_and_oversized_input(self):
        for payload in (b'{invalid json\n', b'x' * (M.MAX_LINE + 1)):
            output, errors = io.StringIO(), io.StringIO()
            with patch.object(sys, 'argv', ['adapter', str(self.descriptor())]), \
                    patch.object(sys, 'stdin', types.SimpleNamespace(buffer=io.BytesIO(payload))), \
                    patch.object(sys, 'stdout', output), patch.object(sys, 'stderr', errors):
                M.main()
            reply = json.loads(output.getvalue())
            self.assertEqual(reply['error']['code'], -32700)
            self.assertEqual(errors.getvalue(), '')


    def test_bind_auth_origin_host_and_body_validation(self):
        self.assertEqual(self.broker.server.server_address[0], '127.0.0.1')
        for token, headers in [('wrong', {}), ('', {}), ('secret', {'Origin': 'https://example.com'}),
                               (self.lease.token, {'Host': 'attacker.example'}), ('é', {})]:
            with self.subTest(token=token):
                self.assertEqual(self.http({'operation': 'health'}, token, headers)[0], 403)
        self.assertEqual(self.http({'operation': 'health'})[0], 200)
        self.assertEqual(self.http({'operation': 'health'}, path='/wrong')[0], 403)
        self.assertEqual(self.http({'operation': 'health'}, headers={'Content-Type': 'text/plain'})[0], 400)
        self.assertFalse(self.lease.context.tools.calls)

    def test_tools_execute_on_gui_thread_and_return_png(self):
        status, result = self.call('get_objects')
        self.assertEqual(status, 200)
        self.assertFalse(result['isError'])
        self.assertEqual(self.lease.context.tools.calls[-1][0], 'get_document')
        _, result = self.call('get_view', {'view': 'Top'})
        image = result['content'][1]
        self.assertEqual(image['mimeType'], 'image/png')
        self.assertEqual(base64.b64decode(image['data']), b'\x89PNG\r\ntransport-test')
        self.assertEqual(self.lease.context.tools.calls[-1][1], {'vista': 'topo'})

    def test_plan_schema_and_forged_mutation_are_blocked(self):
        self.lease.close(False)
        self.lease = self.manager.begin_turn('discuss', plan=True)
        names = {tool['name'] for tool in self.http({'operation': 'health'})[1]['tools']}
        self.assertIn('get_document', names)
        self.assertNotIn('run_python', names)
        self.assertNotIn('execute_code', names)
        self.assertNotIn('set_parameter', names)
        _, result = self.call('execute_code', {'code': 'App.newDocument()'})
        self.assertTrue(result['isError'])
        self.assertIn('Plan mode', result['content'][0]['text'])
        self.assertFalse(self.lease.context.tools.calls)
        self.assertFalse(self.lease.context.tools.turn['backup'])

    def test_revoked_capabilities_and_duplicate_calls_never_reexecute(self):
        self.call('get_document', request_id='once')
        _, result = self.call('get_document', request_id='once')
        self.assertTrue(result['isError'])
        self.assertEqual(len(self.lease.context.tools.calls), 1)
        self.lease.revoke()
        self.assertEqual(self.http({'operation': 'health'})[0], 403)
        self.assertEqual(len(self.lease.context.tools.calls), 1)

    def test_active_document_switch_rejects_calls(self):
        self.active = 'Different'
        _, result = self.call('run_python', {'code': 'change()'})
        self.assertTrue(result['isError'])
        self.assertIn('active document changed', result['content'][0]['text'])
        self.assertFalse(self.lease.context.tools.calls)

    def test_argument_validation_rejects_unknown_missing_and_wrong_types(self):
        for name, args in [('unknown', {}), ('run_python', {}), ('run_python', {'code': 9}),
                           ('run_python', {'code': 'x', 'extra': 'y'}), ('get_view', {'view': 'bad'})]:
            with self.subTest(name=name, args=args):
                _, result = self.call(name, args)
                self.assertTrue(result['isError'])
        self.assertFalse(self.lease.context.tools.calls)

    def test_namespaces_turn_serialization_finalization_and_save_policy(self):
        context = self.lease.context
        with self.assertRaisesRegex(RuntimeError, 'active or still stopping'):
            self.manager.begin_turn('other')
        self.lease.close(True)
        self.assertEqual(context.tools.saved, [True])
        second = self.manager.begin_turn('continue', context=context)
        self.assertIs(second.context, context)
        second.close(False)
        self.assertEqual(context.tools.saved, [True, False])
        self.active = 'Other'
        third = self.manager.begin_turn('new document', context=context)
        self.assertEqual(context.tools.resets, 2)
        third.close(False)

    def test_queued_timeout_does_not_execute_later(self):
        self.broker.wait_timeout = 0.05
        self.manager.busy = True
        result = self.http({'operation': 'call', 'request_id': 'timeout', 'name': 'run_python',
                            'arguments': {'code': 'change()'}})
        self.assertTrue(result[1]['isError'])
        self.manager.busy = False
        self.manager._drain()
        self.assertFalse(self.lease.context.tools.calls)

    def test_cancel_before_call_registration_cannot_execute_later(self):
        self.http({'operation': 'cancel', 'request_id': 'cancel-first'})
        _, result = self.call('run_python', {'code': 'change()'}, request_id='cancel-first')
        self.assertTrue(result['isError'])
        self.assertFalse(self.lease.context.tools.calls)

    def test_adapter_cancellation_is_not_queued_behind_saturated_workers(self):
        output = io.StringIO()
        adapter = M.Adapter(M.BridgeClient(self.descriptor()), output)
        self.addCleanup(adapter.close)
        adapter.initialized = True
        self.manager.busy = True
        for number in range(4):
            adapter.receive({'jsonrpc': '2.0', 'id': number, 'method': 'tools/call',
                             'params': {'name': 'run_python', 'arguments': {'code': 'change()'}}})
        self.assertTrue(self.pump(lambda: len(self.lease.jobs) == 4))
        adapter.receive({'jsonrpc': '2.0', 'method': 'notifications/cancelled',
                         'params': {'requestId': 0}})
        self.assertTrue(self.pump(lambda: 0 not in adapter.calls))
        adapter.close()
        self.manager.busy = False
        self.manager._drain()
        self.assertFalse(self.lease.context.tools.calls)
        self.assertFalse(output.getvalue(), 'Cancelled requests must not send stale results.')

    def test_contextless_probe_cannot_execute_tools(self):
        probe = self.broker.new_lease(plan=True)
        try:
            client = M.BridgeClient(self.descriptor(probe))
            data = client.request({'operation': 'call', 'request_id': 'x', 'name': 'get_document'})
            self.assertTrue(data['isError'])
            self.assertFalse(self.lease.context.tools.calls)
        finally:
            probe.close(False)

    def test_descriptor_rejects_remote_urls_and_secrets_never_reach_argv(self):
        path = self.descriptor()
        data = json.loads(path.read_text())
        data['endpoint'] = 'http://example.com:80/chatcad/v1'
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError): M.BridgeClient(path)
        self.svc.info = dataclasses.replace(self.svc.info, os='Linux')
        self.svc.preferences['codex_execution'] = {'environment': 'docker', 'shared_workspace': str(self.root), 'workspace': '/workspace'}
        env = self.svc.execution('codex')
        env.container_id = 'a' * 64
        env._docker = P.Executable('/usr/bin/docker', tool='docker')
        invocation = env.new_invocation()
        with patch.object(self.svc, 'run_cleanup', return_value=P.Result(0)):
            try:
                command, args = invocation.attach_bridge(self.lease)
                self.assertEqual(command, 'python3')
                self.assertNotIn(self.lease.token, json.dumps(args))
                stored = json.loads((invocation.folder / 'bridge.json').read_text())
                self.assertEqual(stored['token'], self.lease.token)
                self.assertEqual(args[-1], env.to_container(invocation.folder / 'bridge.json'))
                if os.name != 'nt':
                    self.assertEqual((invocation.folder / 'bridge.json').stat().st_mode & 0o777, 0o600)
            finally:
                invocation.close()
        self.assertFalse((invocation.folder / 'bridge.json').exists())
        self.assertTrue(self.lease.cancelled.is_set())

    def test_native_preparation_and_probe_need_python_but_never_uvx(self):
        self.svc.bridge_broker = self.broker
        self.svc.preferences['overrides'] = {'codex': sys.executable, 'python': sys.executable,
                                            'uvx': str(self.root / 'missing-uvx')}
        self.svc.info = dataclasses.replace(self.svc.info, data_dir=self.root / 'profile')
        env = self.svc.execution('codex')
        original = self.svc.discover
        def discover(tool, *args):
            self.assertNotEqual(tool, 'uvx')
            return original(tool, *args)
        with patch.object(self.svc, 'discover', side_effect=discover):
            env.prepare(sys.executable)
            with patch.object(self.svc, 'run_command', return_value=P.Result(0, stdout='connected')) as run:
                self.assertIn('bundled MCP', env.probe_bundled())
                command = run.call_args.args[0]
                self.assertEqual(command.argv[0], str(Path(sys.executable).absolute()))
                self.assertIn('--check', command.argv)
                self.assertFalse(Path(command.argv[-1]).exists())
        self.assertEqual(len(self.broker.leases), 1)  # Only the fixture's real tool capability remains.

    def test_client_never_retries_mutating_requests(self):
        client = M.BridgeClient(self.descriptor())
        with patch('http.client.HTTPConnection') as connection:
            connection.return_value.getresponse.side_effect = ConnectionResetError()
            with self.assertRaises(RuntimeError):
                client.request({'operation': 'call', 'request_id': 'x', 'name': 'run_python'})
            self.assertEqual(connection.return_value.request.call_count, 1)

    def test_gui_dispatcher_reentrant_wake_cannot_execute_another_tool(self):
        self.manager.busy = True
        self.broker.wait_timeout = 0.05
        self.http({'operation': 'call', 'request_id': 'blocked', 'name': 'get_document'})
        self.manager._drain()
        self.assertFalse(self.lease.context.tools.calls)
        self.manager.busy = False
        self.manager._drain()


class BridgeNetworkTests(BridgeFixture, unittest.TestCase):
    network = True

    def start_adapter(self):
        self.messages, self.raw = queue.Queue(), bytearray()
        def stdout(chunk):
            self.raw.extend(chunk)
            while b'\n' in self.raw:
                line, _, rest = self.raw.partition(b'\n')
                self.raw[:] = rest
                self.messages.put(json.loads(line))
        source = Path(__file__).absolute().parent.parent / 'chatcad_mcp.py'
        owned = P.OwnedProcess(self.svc, self.svc.command(P.Executable(sys.executable),
            [str(source), str(self.descriptor())]), stdout).start()
        self.addCleanup(lambda: (owned.cancel(), owned.wait(5)) if owned.proc.poll() is None else None)
        self.adapter = owned
        return owned


    def send(self, method, request_id=None, params=None):
        data = {'jsonrpc': '2.0', 'method': method, 'params': params or {}}
        if request_id is not None:
            data['id'] = request_id
        self.adapter.write((json.dumps(data) + '\n').encode())


    def response(self):
        self.assertTrue(self.pump(lambda: not self.messages.empty()))
        return self.messages.get_nowait()


    def initialize(self):
        self.send('initialize', 1, {'protocolVersion': '2025-06-18', 'capabilities': {},
                                  'clientInfo': {'name': 'test', 'version': '1'}})
        reply = self.response()
        self.assertEqual(reply['result']['protocolVersion'], '2025-06-18')
        self.send('notifications/initialized')


    def test_real_stdio_initialize_list_call_images_and_shutdown(self):
        owned = self.start_adapter()
        self.send('tools/list', 0)
        self.assertEqual(self.response()['error']['code'], -32002)
        self.initialize()
        self.send('tools/list', 2)
        self.assertIn('execute_code', {tool['name'] for tool in self.response()['result']['tools']})
        self.send('tools/call', 3, {'name': 'execute_code', 'arguments': {'code': 'create a part'}})
        self.assertFalse(self.response()['result']['isError'])
        self.send('tools/call', 4, {'name': 'view_screenshot', 'arguments': {}})
        self.assertEqual(self.response()['result']['content'][1]['type'], 'image')
        self.send('not-a-method', 5)
        self.assertEqual(self.response()['error']['code'], -32601)
        self.adapter.write(b'{invalid json\n')
        self.assertEqual(self.response()['error']['code'], -32700)
        owned.close_input()
        result = owned.wait(5, close_input=False)
        self.assertEqual(result.code, 0, result)
        self.assertNotIn(self.lease.token, result.stdout + result.stderr)


    def test_stdio_cancel_while_gui_tool_running(self):
        owned = self.start_adapter()
        self.initialize()
        tools = self.lease.context.tools
        def cancel():
            if tools.started.wait(3):
                self.send('notifications/cancelled', params={'requestId': 4, 'reason': 'user stopped'})
        thread = threading.Thread(target=cancel, daemon=True)
        thread.start()
        self.send('tools/call', 4, {'name': 'run_python', 'arguments': {'code': 'wait_for_cancel'}})
        self.assertTrue(self.pump(lambda: tools.started.is_set()))
        thread.join(timeout=3)
        self.send('ping', 5)
        reply = self.response()
        self.assertEqual(reply['id'], 5)  # Cancelled tool must not produce a stale response.
        owned.close_input()
        self.assertEqual(owned.wait(5, close_input=False).code, 0)


    def test_stdio_check_never_executes_cad(self):
        source = Path(__file__).absolute().parent.parent / 'chatcad_mcp.py'
        result = self.svc.run_command(self.svc.command(P.Executable(sys.executable),
            [str(source), '--check', str(self.descriptor())]), timeout=5)
        self.assertEqual(result.code, 0, result)
        self.assertIn('No CAD tool', result.stdout)
        self.assertFalse(self.lease.context.tools.calls)



class CancellationTraceTests(unittest.TestCase):
    def test_denied_loopback_listener_has_actionable_error(self):
        def denied(*_):
            raise PermissionError('denied')
        with self.assertRaisesRegex(RuntimeError, 'network-bind permissions'):
            B.Broker(server_factory=denied)

    def test_existing_python_deadline_interrupts_cancelled_code(self):
        source = Path(__file__).absolute().parent.parent / 'chatcad_fctools.py'
        tree = ast.parse(source.read_text())
        nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))
                 and node.name in ('AgentTimeout', 'deadline')]
        namespace = {'contextlib': contextlib, 'sys': sys, 'time': time, 'AGENT_PREFIX': '<test-'}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<actual deadline>', 'exec'), namespace)
        event = threading.Event()
        event.set()
        with self.assertRaisesRegex(namespace['AgentTimeout'], 'cancelled'):
            with namespace['deadline'](120, cancelled=event):
                exec(compile('while True:\n pass', '<test-cancel>', 'exec'), {})


if __name__ == '__main__':
    unittest.main()
