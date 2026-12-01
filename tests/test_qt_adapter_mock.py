# Created 2026-11-30: mocked Qt lifecycle tests. Original Chat CAD by Vittuu; LGPL-2.1.
# Modified 2026-11-30: execution preparation failure and simulated Docker runner workflows.
# Modified 2026-11-30: exercise bundled GUI bridge lifecycle with simulated Docker requests.
"""Test the real adapter with a small queued-signal stand-in, not a Qt/FreeCAD runtime test."""
import importlib.util
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).absolute().parent.parent))
import chatcad_platform as P


def fake_qt():
    events = queue.Queue()
    main = threading.get_ident()

    class BoundSignal:
        def __init__(self): self.slots = []
        def connect(self, slot): self.slots.append(slot)
        def disconnect(self, slot=None):
            self.slots = [s for s in self.slots if s != slot] if slot else []
        def emit(self, *args):
            for slot in list(self.slots):
                if threading.get_ident() == main:
                    slot(*args)
                else:
                    events.put((slot, args))

    class Signal:
        def __init__(self, *_): pass
        def __set_name__(self, _owner, name): self.name = "_signal_" + name
        def __get__(self, obj, _owner):
            if obj is None: return self
            return obj.__dict__.setdefault(self.name, BoundSignal())

    class Object:
        destroyed = Signal()
        def __init__(self, *_): self.deleted = False
        def deleteLater(self, *_):
            if not self.deleted:
                self.deleted = True
                self.destroyed.emit()

    app = types.SimpleNamespace(aboutToQuit=BoundSignal())
    core = types.SimpleNamespace(QObject=Object, Signal=Signal, Slot=lambda *_: lambda f: f,
          QCoreApplication=types.SimpleNamespace(instance=lambda: app),
          QProcess=types.SimpleNamespace(NotRunning=0, Starting=1, Running=2, FailedToStart=1,
                                        NormalExit=0, CrashExit=1))
    return core, events


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.svc = P.RuntimeService()
        self.addCleanup(self.svc.shutdown)
        self.core, self.events = fake_qt()
        self.patch = patch.dict(sys.modules, {"PySide": types.SimpleNamespace(QtCore=self.core)})
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.services = patch.object(P, "service", return_value=self.svc)
        self.services.start()
        self.addCleanup(self.services.stop)
        self.adapter = self.load("chatcad_process_mock", "chatcad_process.py")

    def load(self, name, file):
        spec = importlib.util.spec_from_file_location(name, Path(__file__).absolute().parent.parent / file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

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

    def test_adapter_streams_input_and_finishes_on_main_thread(self):
        proc = self.adapter.ManagedProcess()
        finished, output = [], []
        proc.readyReadStandardOutput.connect(lambda: output.append(proc.readAllStandardOutput()))
        proc.finished.connect(lambda *args: finished.append((threading.get_ident(), args)))
        proc.start(sys.executable, ["-u", "-c", "import sys; print(sys.stdin.read())"])
        proc.write("message ü\n".encode())
        proc.closeWriteChannel()
        self.assertTrue(self.pump(lambda: finished))
        self.assertEqual(finished[0], (threading.get_ident(), (0, self.core.QProcess.NormalExit)))
        self.assertIn("message ü", b"".join(output).decode())
        self.assertEqual(proc.state(), self.core.QProcess.NotRunning)

    def test_failed_start_uses_error_signal_without_hanging(self):
        proc = self.adapter.ManagedProcess()
        errors, finished = [], []
        proc.errorOccurred.connect(errors.append)
        proc.finished.connect(lambda *args: finished.append(args))
        proc.start(str(Path(self.temp.name) / "missing"), [])
        self.assertTrue(self.pump(lambda: errors))
        self.assertEqual(proc.state(), self.core.QProcess.NotRunning)
        self.assertFalse(finished)
        self.assertTrue(proc.errorString())
        # Windows may create the child but refuse assigning its Job Object. It is still
        # a startup failure, and must not be mistaken for an authenticated provider.
        def refuse_ownership(owned):
            owned.proc = types.SimpleNamespace()
            raise P.PlatformError("Process-tree ownership denied")
        with patch.object(P.OwnedProcess, "start", refuse_ownership):
            refused = self.adapter.ManagedProcess()
            failures = []
            refused.errorOccurred.connect(failures.append)
            refused.start(sys.executable, ["--version"])
            self.assertTrue(self.pump(lambda: failures))
            self.assertIn("ownership denied", refused.errorString())

    def test_preparation_failure_reports_error_without_a_started_process(self):
        proc = self.adapter.ManagedProcess()
        errors = []
        proc.errorOccurred.connect(errors.append)
        with patch.object(proc.execution, 'prepare', side_effect=P.PlatformError('Docker permission denied')):
            proc.start('codex', ['login', 'status'])
            self.assertTrue(self.pump(lambda: errors))
        self.assertIn('Docker permission denied', proc.errorString())
        self.assertEqual(proc.state(), self.core.QProcess.NotRunning)

    def test_large_input_never_blocks_caller_when_child_does_not_read(self):
        proc = self.adapter.ManagedProcess()
        done = []
        proc.finished.connect(lambda *_: done.append(True))
        proc.start(sys.executable, ["-u", "-c", "import time; time.sleep(60)"])
        self.assertTrue(self.pump(lambda: proc.state() == self.core.QProcess.Running))
        started = time.monotonic()
        proc.write(b"x" * 2_000_000)
        proc.closeWriteChannel()
        self.assertLess(time.monotonic() - started, 0.5)
        proc.kill()
        self.assertTrue(self.pump(lambda: done))
        self.assertFalse(self.svc._owned)

    def test_cancel_and_destroy_clean_owned_processes(self):
        proc = self.adapter.ManagedProcess()
        done = []
        proc.finished.connect(lambda *_: done.append(True))
        proc.start(sys.executable, ["-u", "-c", "import time; time.sleep(60)"])
        self.assertTrue(self.pump(lambda: proc.state() == self.core.QProcess.Running))
        proc.deleteLater()
        self.assertTrue(self.pump(lambda: done))
        self.assertTrue(proc.result.cancelled)
        self.assertFalse(self.svc._owned)

    def test_timeout_reaches_adapter_result_and_stderr(self):
        proc = self.adapter.ManagedProcess(timeout=0.1)
        done = []
        proc.finished.connect(lambda *_: done.append(True))
        proc.start(sys.executable, ["-u", "-c", "import time; time.sleep(60)"])
        self.assertTrue(self.pump(lambda: done))
        self.assertTrue(proc.result.timed_out)
        self.assertIn("timed out", proc.readAllStandardError().decode())

    def backend(self):
        with patch.dict(sys.modules, {"chatcad_process": self.adapter}):
            return self.load("chatcad_backend_mock", "chatcad_backend.py")

    def test_runner_preserves_result_then_idle_and_reset_cancellation(self):
        backend = self.backend()
        class Provider(backend.Provider):
            key, name = "test", "Fake provider"
            def exe(self): return sys.executable
            def build(self, *_):
                return ["-u", "-c", "import time; print('{\"type\":\"result\"}',flush=True); time.sleep(0.15)"], {}, ""
            def handle(self, event, sink):
                if event["type"] == "result": sink.done(False, "done")
        runner = backend.ClaudeRunner()
        runner.set_provider(Provider())
        events = []
        runner.finished.connect(lambda _: events.append("result"))
        runner.idle.connect(lambda: events.append("idle"))
        runner.send("test")
        self.assertTrue(self.pump(lambda: events == ["result", "idle"]))
        runner.send("again")
        runner.reset()
        self.assertFalse(runner.busy())
        self.assertTrue(self.pump(lambda: not self.svc._owned))

    def test_auth_generation_ignores_stale_process(self):
        backend = self.backend()
        class Provider(backend.Provider):
            key = name = "fake"
            def __init__(self, delay, value): self.delay, self.value = delay, value
            def exe(self): return sys.executable
            def auth_args(self):
                return ["-u", "-c", "import time; time.sleep(" + str(self.delay) + "); print(" + repr(self.value) + ")"]
            def auth_ok(self, value): return value.strip() == "yes"
        check = backend.AuthCheck()
        result = []
        check.finished.connect(lambda *args: result.append(args))
        check.run(Provider(0.5, "no"))
        check.run(Provider(0, "yes"))
        self.assertTrue(self.pump(lambda: result))
        self.assertEqual(result, [(True, "")])
        self.pump(lambda: not self.svc._owned)
        self.assertEqual(result, [(True, "")])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux helper simulation; not actual Docker/Qt')
    def test_docker_runner_streams_tools_images_plan_and_resumes_same_provider(self):
        import json
        from test_bridge import FakeTools, MemoryServer, load_gui
        from chatcad_bridge import Broker
        root = Path(self.temp.name)
        shared = root / 'shared ü, files'
        shared.mkdir()
        fake = root / 'codex'
        record = root / 'invocations.jsonl'
        script = ("import json,sys,pathlib\n"
            "prompt=sys.stdin.read()\n"
            "with pathlib.Path(" + repr(str(record)) + ").open('a') as f: f.write(json.dumps({'args':sys.argv[1:],'prompt':prompt})+'\\n')\n"
            "for event in [{'type':'thread.started','thread_id':'thread-1'},"
            "{'type':'item.started','item':{'id':'t1','type':'mcp_tool_call','tool':'get_document_info','arguments':{}}},"
            "{'type':'item.completed','item':{'id':'t1','type':'mcp_tool_call','result':{'content':[{'type':'text','text':'document'}]}}},"
            "{'type':'item.completed','item':{'type':'agent_message','text':'Done'}}, {'type':'turn.completed'}]: print(json.dumps(event),flush=True)\n")
        fake.write_text('#!' + sys.executable + '\n' + script)
        fake.chmod(0o755)
        self.svc.preferences['codex_execution'] = {'environment':'docker', 'codex':str(fake), 'shared_workspace':str(shared)}
        self.svc.invalidate()
        env = self.svc.execution('codex')
        env.container_id = 'a' * 64
        def mapped(path): return str(shared) + path[len('/workspace'):] if path.startswith('/workspace') else path
        def transport(args, cancelled=None, supervise=True):
            index, cwd = 1, None
            while args[index].startswith('-'):
                option = args[index]
                index += 1
                if option == '--workdir': cwd, index = mapped(args[index]), index + 1
            rest = list(args[index + 2:])  # Skip pinned container ID and python3.
            if len(rest) > 5 and rest[2] == 'run':
                rest[4] = mapped(rest[4])
                rest[5] = json.dumps([(name, mapped(source)) for name, source in json.loads(rest[5])])
            return self.svc.command(P.Executable(sys.executable), rest, cwd=cwd)
        backend = self.backend()
        gui = load_gui(self.core)
        manager = gui.BridgeManager(tools_factory=FakeTools, active_document=lambda: 'Doc',
                                   broker_factory=lambda wake: Broker(wake, server_factory=MemoryServer))
        self.addCleanup(manager.shutdown)
        def ensure(service):
            service.bridge_broker = manager.broker
            return manager
        freecad = types.SimpleNamespace(ParamGet=lambda _: types.SimpleNamespace(GetBool=lambda _key, default: default))
        runner = backend.ClaudeRunner()
        runner.set_provider(backend.CodexProvider())
        events, tools, text = [], [], []
        runner.idle.connect(lambda: events.append('idle'))
        runner.toolStarted.connect(lambda *args: tools.append(args))
        runner.textDelta.connect(text.append)
        image = root / 'outside, screenshot ü.png'
        image.write_bytes(b'image')
        with patch.object(env, 'prepare', return_value=env.candidate()), patch.object(env, 'docker_command', side_effect=transport), \
                patch.dict(sys.modules, {'chatcad_bridge_gui': types.SimpleNamespace(ensure=ensure), 'FreeCAD': freecad}):
            runner.send('make a box', model='chosen-model', plan=True, cwd='/outside/document', images=[str(image)])
            self.assertTrue(self.pump(lambda: len(events) == 1, timeout=10))
            self.assertEqual(runner.session_id, 'thread-1')
            runner.send('continue')
            self.assertTrue(self.pump(lambda: len(events) == 2, timeout=10))
        records = [json.loads(line) for line in record.read_text().splitlines()]
        self.assertTrue(records[0]['prompt'].startswith('[Plan mode]'))
        self.assertEqual(records[0]['args'][records[0]['args'].index('-C') + 1], '/workspace')
        self.assertEqual(records[1]['args'][:2], ['exec', 'resume'])
        self.assertEqual(records[1]['args'][-2:], ['thread-1', '-'])
        self.assertTrue(tools)
        self.assertEqual(text, ['Done', 'Done'])
        self.assertFalse(any((shared / '.chatcad').iterdir()))
        self.assertFalse(manager.turns)
        self.assertFalse(manager.broker.leases)


if __name__ == "__main__":
    unittest.main()
