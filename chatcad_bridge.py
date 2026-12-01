# Created 2026-11-30: private built-in tool bridge. Original Chat CAD by Vittuu; LGPL-2.1.
"""Authenticated loopback RPC for the bundled stdio MCP adapter; no FreeCAD/Qt imports.

Only the dispatcher executes tools. HTTP threads enqueue bounded jobs and wait; they
never access FreeCAD. Capabilities are random, per turn, revocable and never logged.
"""
import base64
import hmac
import json
import queue
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import chatcad_llm as L

MAX_BODY = 1_048_576
MAX_REPLY = 8_388_608
SUPPORTED_VIEWS = {'Isometric': 'isometrica', 'Front': 'frente', 'Top': 'topo', 'Right': 'direita'}
ALIASES = {'execute_code': 'run_python', 'get_objects': 'get_document',
           'get_document_info': 'get_document', 'get_view': 'view_screenshot'}


def schemas(plan=False):
    tools = []
    for item in L.tool_schemas(True):
        f = item['function']
        if plan and f['name'] in L.MUTATING:
            continue
        tools.append({'name': f['name'], 'description': f['description'],
                      'inputSchema': dict(f['parameters'], additionalProperties=False),
                      'annotations': {'readOnlyHint': f['name'] not in L.MUTATING,
                                      'destructiveHint': f['name'] in L.MUTATING}})
    for alias, canonical in ALIASES.items():
        source = next((t for t in tools if t['name'] == canonical), None)
        if source:
            tool = dict(source, name=alias)
            if alias == 'get_view':
                tool['inputSchema'] = {'type': 'object', 'properties': {
                    'view': {'type': 'string', 'enum': list(SUPPORTED_VIEWS)}}, 'additionalProperties': False}
            tools.append(tool)
    return tools


def validate_call(name, args, plan=False):
    canonical = ALIASES.get(name, name)
    if canonical not in L.REQUIRED:
        raise ValueError('Unknown Chat CAD tool: ' + str(name))
    if plan and canonical in L.MUTATING:
        raise ValueError('Plan mode: document changes and Python execution are disabled.')
    if not isinstance(args, dict):
        raise ValueError('Tool arguments must be an object.')
    args = dict(args)
    if name == 'get_view':
        if set(args) - {'view'} or args.get('view', 'Isometric') not in SUPPORTED_VIEWS:
            raise ValueError('Choose Isometric, Front, Top or Right for get_view.')
        args = {'vista': SUPPORTED_VIEWS[args.get('view', 'Isometric')]}
    schema = next(t['inputSchema'] for t in schemas(False) if t['name'] == canonical)
    if set(args) - set(schema['properties']):
        raise ValueError('Unexpected tool argument.')
    for field in schema.get('required', []):
        if field not in args:
            raise ValueError('Missing argument: ' + field)
    for key, value in args.items():
        if not isinstance(value, str):
            raise ValueError('Argument ' + key + ' must be a string.')
        if len(value) > (200_000 if key == 'code' else 10_000):
            raise ValueError('Tool argument is too large.')
        choices = schema['properties'][key].get('enum')
        if choices and value not in choices:
            raise ValueError('Unsupported value for ' + key)
    return canonical, args


def tool_result(ok, text, images=()):
    content = [{'type': 'text', 'text': str(text)}]
    for data in images:
        content.append({'type': 'image', 'mimeType': 'image/png',
                        'data': base64.b64encode(bytes(data)).decode('ascii')})
    return {'content': content, 'isError': not ok}


class Job:
    def __init__(self, lease, request_id, name='', arguments=None, finish=False):
        self.lease, self.request_id = lease, request_id
        self.name, self.arguments, self.finish = name, arguments or {}, finish
        self.cancelled = threading.Event()
        self.done = threading.Event()
        self.result = None
        self.running = False

    def complete(self, result):
        self.result = result
        self.done.set()


class Lease:
    def __init__(self, broker, context=None, plan=False):
        self.broker, self.context, self.plan = broker, context, plan
        self.token = secrets.token_urlsafe(32)
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.jobs = {}
        self.seen = set()
        self.cancelled_ids = set()
        self.finish_requested = False
        self.save = False
        self.failed = False

    def descriptor(self):
        return {'version': 1, 'endpoint': self.broker.endpoint, 'token': self.token}

    def revoke(self):
        self.cancelled.set()
        with self.broker.lock:
            for job in self.jobs.values():
                job.cancelled.set()

    def close(self, save=False):
        with self.broker.lock:
            if self.finish_requested:
                return
            self.finish_requested, self.save = True, bool(save)
            self.revoke()
            self.broker.leases.pop(self.token, None)
        if self.context is None:
            self.finished.set()
        else:
            # Finish runs after current/pending tool work on the GUI thread.
            self.broker.finishing.put(Job(self, '', finish=True))
            self.broker.wake()


class Broker:
    def __init__(self, wake=lambda: None, wait_timeout=150, server_factory=None):
        self.wake, self.wait_timeout = wake, wait_timeout
        self.lock = threading.RLock()
        self.leases = {}
        self.pending = queue.Queue(maxsize=16)
        self.finishing = queue.SimpleQueue()
        self.closed = False
        broker = self

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = False
            request_queue_size = 8

            def process_request(self, request, address):
                if not broker.slots.acquire(blocking=False):
                    self.shutdown_request(request)
                    return
                try:
                    super().process_request(request, address)
                except Exception:
                    broker.slots.release()
                    raise

            def process_request_thread(self, request, address):
                try:
                    super().process_request_thread(request, address)
                finally:
                    broker.slots.release()

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(5)

            def log_message(self, *_):
                return  # Request headers/paths must never enter HTTP logs.

            def reply(self, status, data):
                body = json.dumps(data, ensure_ascii=True).encode('utf-8')
                if len(body) > MAX_REPLY:
                    status, body = 413, b'{"error":"Tool response is too large."}'
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.wfile.write(body)
                except (OSError, ValueError):
                    pass

            def do_POST(self):
                host = self.headers.get('Host', '')
                if self.path != '/chatcad/v1' or host not in ('127.0.0.1:%s' % broker.port, 'localhost:%s' % broker.port) \
                        or self.headers.get('Origin') is not None or self.headers.get('Transfer-Encoding'):
                    self.reply(403, {'error': 'Invalid bridge request origin or endpoint.'})
                    return
                auth = self.headers.get('Authorization', '')
                lease = broker.authorize(auth.removeprefix('Bearer ') if auth.startswith('Bearer ') else '')
                if lease is None:
                    self.reply(403, {'error': 'Chat CAD capability is invalid or expired.'})
                    return
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    if length <= 0 or length > MAX_BODY or self.headers.get_content_type() != 'application/json':
                        raise ValueError()
                    message = json.loads(self.rfile.read(length))
                    if not isinstance(message, dict):
                        raise ValueError()
                    result = broker.request(lease, message)
                    self.reply(200, result)
                except (ValueError, TypeError, KeyError):
                    self.reply(400, {'error': 'Invalid bridge message or arguments.'})
                except (OSError, TimeoutError):
                    self.reply(408, {'error': 'Bridge request timed out.'})
                except Exception:
                    self.reply(500, {'error': 'Chat CAD bridge failed. Inspect FreeCAD before retrying.'})

            def do_GET(self):
                self.reply(405, {'error': 'Use the bundled stdio adapter.'})

        self.slots = threading.BoundedSemaphore(8)
        try:
            self.server = (server_factory or Server)(('127.0.0.1', 0), Handler)
        except OSError as exc:
            raise RuntimeError('Cannot open Chat CAD\'s private loopback listener. Check local networking/Snap network-bind permissions; no permissions were changed.') from exc
        self.port = self.server.server_address[1]
        self.endpoint = 'http://127.0.0.1:%d/chatcad/v1' % self.port
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
        self.thread.start()

    def new_lease(self, context=None, plan=False):
        with self.lock:
            if self.closed:
                raise RuntimeError('Chat CAD bridge is shutting down.')
            if len(self.leases) >= 32:
                raise RuntimeError('Too many active Chat CAD bridge capabilities.')
            lease = Lease(self, context, plan)
            self.leases[lease.token] = lease
            return lease

    def authorize(self, token):
        if not isinstance(token, str) or len(token) > 128 or not token.isascii():
            return None
        with self.lock:
            return next((lease for key, lease in self.leases.items()
                         if hmac.compare_digest(key, token) and not lease.cancelled.is_set()), None)

    def request(self, lease, message):
        operation = message.get('operation')
        if lease.cancelled.is_set():
            return {'error': 'This Chat CAD turn has ended.'}
        if operation == 'health':
            return {'name': 'Chat CAD bundled bridge', 'version': 1, 'tools': schemas(lease.plan)}
        request_id = message.get('request_id')
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise ValueError()
        if operation == 'cancel':
            with self.lock:
                job = lease.jobs.get(request_id)
                if job:
                    job.cancelled.set()
                elif len(lease.cancelled_ids) < 4096:
                    lease.cancelled_ids.add(request_id)  # Cancellation may beat registration of the call.
            return {'cancelled': True}
        if operation != 'call' or lease.context is None:
            return tool_result(False, 'This capability cannot execute CAD tools.')
        try:
            name, arguments = validate_call(message.get('name'), message.get('arguments', {}), lease.plan)
        except (ValueError, TypeError) as exc:
            return tool_result(False, str(exc))
        job = Job(lease, request_id, name, arguments)
        with self.lock:
            if lease.cancelled.is_set():
                return tool_result(False, 'This Chat CAD turn has ended.')
            if request_id in lease.cancelled_ids:
                return tool_result(False, 'Tool call cancelled before registration.')
            if request_id in lease.seen:
                return tool_result(False, 'Duplicate request ID; calls are never replayed.')
            if len(lease.seen) >= 4096:
                return tool_result(False, 'This turn has reached its tool-call limit. Start another turn.')
            if len(lease.jobs) >= 8:
                return tool_result(False, 'Too many pending tool calls. Send them sequentially.')
            lease.jobs[request_id] = job
            lease.seen.add(request_id)
            try:
                self.pending.put_nowait(job)
            except queue.Full:
                lease.jobs.pop(request_id, None)
                return tool_result(False, 'FreeCAD tool queue is full. Wait before sending another call.')
        self.wake()
        deadline = time.monotonic() + self.wait_timeout
        try:
            while not job.done.wait(0.05):
                if lease.cancelled.is_set() or job.cancelled.is_set() or time.monotonic() >= deadline:
                    job.cancelled.set()
                    return tool_result(False, 'Tool call cancelled or timed out. It may already have started; inspect the document before retrying.')
            return job.result
        finally:
            with self.lock:
                lease.jobs.pop(request_id, None)

    def next_job(self):
        try:
            return self.pending.get_nowait()
        except queue.Empty:
            try:
                return self.finishing.get_nowait()
            except queue.Empty:
                return None

    def shutdown(self):
        with self.lock:
            self.closed = True
            leases = list(self.leases.values())
        for lease in leases:
            lease.close(False)
        self.server.shutdown()
        self.server.server_close()
