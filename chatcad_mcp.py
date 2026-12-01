# Created 2026-11-30: bundled stdio MCP adapter. Original Chat CAD by Vittuu; LGPL-2.1.
"""Standalone Python 3.9+ adapter, also passed with python -c inside Docker.

Only stdlib imports. Stdout contains newline-delimited MCP JSON-RPC exclusively.
The private descriptor supplies a per-turn capability; it is never printed.
"""
import concurrent.futures
import http.client
import json
from pathlib import Path
import sys
import threading
from urllib.parse import urlsplit
import uuid

MAX_LINE = 1_048_576
MAX_REPLY = 8_388_608
VERSIONS = ('2024-11-05', '2025-03-26', '2025-06-18')


class BridgeClient:
    def __init__(self, filename):
        path = Path(filename)
        if path.stat().st_size > 4096:
            raise ValueError('Invalid bridge descriptor.')
        data = json.loads(path.read_text(encoding='utf-8'))
        endpoint = urlsplit(data['endpoint'])
        if data.get('version') != 1 or endpoint.scheme != 'http' or endpoint.hostname != '127.0.0.1' \
                or endpoint.path != '/chatcad/v1' or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment \
                or not endpoint.port or not isinstance(data.get('token'), str) or not 32 <= len(data['token']) <= 128 \
                or not data['token'].isascii() or any(c.isspace() for c in data['token']):
            raise ValueError('Invalid bridge descriptor.')
        self.port, self.token = endpoint.port, data['token']

    def request(self, message, timeout=155):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=timeout)
        try:
            body = json.dumps(message).encode('utf-8')
            connection.request('POST', '/chatcad/v1', body=body, headers={
                'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'})
            response = connection.getresponse()
            raw = response.read(MAX_REPLY + 1)
            if response.status != 200 or len(raw) > MAX_REPLY:
                raise RuntimeError('Chat CAD bridge is unavailable or this turn has ended.')
            data = json.loads(raw)
            if 'error' in data:
                raise RuntimeError('Chat CAD rejected the bridge request.')
            return data
        except (OSError, ValueError, http.client.HTTPException):
            raise RuntimeError('Cannot reach the Chat CAD built-in bridge. Keep FreeCAD open; check shared loopback networking and the configured workspace.') from None
        finally:
            connection.close()  # Never retry a modifying request automatically.


class Adapter:
    def __init__(self, client, output=None):
        self.client, self.output = client, output or sys.stdout
        self.initialized = False
        self.negotiated = False
        self.lock = threading.RLock()
        self.calls = {}
        self.workers = concurrent.futures.ThreadPoolExecutor(max_workers=4)

    def send(self, response):
        with self.lock:
            self.output.write(json.dumps(response, ensure_ascii=True) + '\n')
            self.output.flush()

    def error(self, request_id, code, message):
        self.send({'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': message}})

    def receive(self, message):
        if not isinstance(message, dict) or message.get('jsonrpc') != '2.0' or not isinstance(message.get('method'), str):
            self.error(None, -32600, 'Invalid JSON-RPC request.')
            return
        method, params = message['method'], message.get('params', {})
        if not isinstance(params, dict):
            self.error(message.get('id'), -32602, 'Parameters must be an object.')
            return
        if 'id' not in message:
            if method == 'notifications/initialized' and self.negotiated:
                self.initialized = True
            elif method == 'notifications/cancelled':
                if not isinstance(params.get('requestId'), (str, int)) or isinstance(params.get('requestId'), bool):
                    return
                with self.lock:
                    call = self.calls.get(params.get('requestId'))
                if call:
                    call[1].set()
                    self._cancel(call[0])  # Cancellation must not wait behind running tool workers.
            return
        request_id = message['id']
        if not isinstance(request_id, (int, str)) or isinstance(request_id, bool):
            self.error(None, -32600, 'Invalid request ID.')
            return
        if method == 'initialize':
            if self.negotiated:
                self.error(request_id, -32600, 'Already initialized.')
                return
            if not isinstance(params.get('protocolVersion'), str) or not isinstance(params.get('capabilities'), dict) \
                    or not isinstance(params.get('clientInfo'), dict):
                self.error(request_id, -32602, 'Initialize requires protocolVersion, capabilities and clientInfo.')
                return
            try:
                self.client.request({'operation': 'health'}, timeout=5)
                version = params.get('protocolVersion')
                self.negotiated = True
                self.send({'jsonrpc': '2.0', 'id': request_id, 'result': {
                    'protocolVersion': version if version in VERSIONS else VERSIONS[-1],
                    'serverInfo': {'name': 'Chat CAD', 'version': '1.0.0'},
                    'capabilities': {'tools': {}},
                    'instructions': 'Use the active FreeCAD document. Execute tools sequentially. Plan mode exposes read-only tools.'}})
            except Exception:
                self.error(request_id, -32603, 'Cannot connect to the Chat CAD built-in bridge.')
            return
        if method == 'ping':
            self.send({'jsonrpc': '2.0', 'id': request_id, 'result': {}})
            return
        if not self.initialized:
            self.error(request_id, -32002, 'Complete MCP initialization first.')
            return
        if method in ('resources/list', 'resources/templates/list', 'prompts/list'):
            key = {'resources/list': 'resources', 'resources/templates/list': 'resourceTemplates', 'prompts/list': 'prompts'}[method]
            self.send({'jsonrpc': '2.0', 'id': request_id, 'result': {key: []}})
        elif method == 'tools/list':
            try:
                tools = self.client.request({'operation': 'health'}, timeout=5)['tools']
                self.send({'jsonrpc': '2.0', 'id': request_id, 'result': {'tools': tools}})
            except Exception:
                self.error(request_id, -32603, 'Chat CAD turn unavailable.')
        elif method == 'tools/call':
            with self.lock:
                if request_id in self.calls or len(self.calls) >= 8:
                    self.error(request_id, -32600, 'Duplicate request ID or too many pending calls.')
                    return
                call = (uuid.uuid4().hex, threading.Event())
                self.calls[request_id] = call
            self.workers.submit(self._call, request_id, call, params)
        else:
            self.error(request_id, -32601, 'Method not found.')

    def _cancel(self, request_id):
        try:
            self.client.request({'operation': 'cancel', 'request_id': request_id}, timeout=3)
        except Exception:
            pass

    def _call(self, request_id, call, params):
        try:
            if call[1].is_set():
                return
            result = self.client.request({'operation': 'call', 'request_id': call[0],
                'name': params.get('name'), 'arguments': params.get('arguments', {})})
            if not call[1].is_set():
                self.send({'jsonrpc': '2.0', 'id': request_id, 'result': result})
        except Exception:
            if not call[1].is_set():
                self.error(request_id, -32603, 'Chat CAD tool connection failed. The operation may have started; inspect FreeCAD before retrying.')
        finally:
            with self.lock:
                self.calls.pop(request_id, None)

    def close(self):
        with self.lock:
            calls = list(self.calls.values())
        for remote_id, cancelled in calls:
            cancelled.set()
            self._cancel(remote_id)
        self.workers.shutdown(wait=True)


def main():
    try:
        check = len(sys.argv) == 3 and sys.argv[1] == '--check'
        client = BridgeClient(sys.argv[2] if check else sys.argv[1])
        if check:
            client.request({'operation': 'health'}, timeout=5)
            print('Chat CAD bundled MCP bridge connected. No CAD tool was executed.')
            return
        adapter = Adapter(client)
        try:
            while True:
                raw = sys.stdin.buffer.readline(MAX_LINE + 1)
                if not raw:
                    break
                if len(raw) > MAX_LINE:
                    adapter.error(None, -32700, 'MCP message is too large.')
                    break
                try:
                    adapter.receive(json.loads(raw))
                except (ValueError, UnicodeError):
                    adapter.error(None, -32700, 'Invalid JSON.')
        finally:
            adapter.close()
    except Exception:
        print('Chat CAD MCP adapter could not start. Check the active turn, Python interpreter and shared workspace.', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
