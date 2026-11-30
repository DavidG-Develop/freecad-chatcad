# Created 2026-11-30: managed Qt process adapter. Original Chat CAD by Vittuu; LGPL-2.1.
"""Nonblocking Qt adapter for the shared process owner; retains the runner's signal API."""
import queue
import threading

try:
    from PySide import QtCore
except ImportError:
    from PySide6 import QtCore

import chatcad_platform as P


def ensure_shutdown_hook():
    app = QtCore.QCoreApplication.instance()
    if app is not None and not getattr(app, "_chatcad_process_cleanup", False):
        app.aboutToQuit.connect(P.shutdown_all)
        app._chatcad_process_cleanup = True


class BackgroundTask(QtCore.QObject):
    finished = QtCore.Signal(object)

    def __init__(self, function, parent=None):
        super().__init__(parent)
        ensure_shutdown_hook()
        self.function = function
        self.cancelled = threading.Event()
        self.thread = None

    def start(self):
        def work():
            try:
                result = self.function()
            except Exception as e:
                result = {"error": P.service().redact(str(e))}
            if not self.cancelled.is_set():
                try:
                    self.finished.emit(result)
                except RuntimeError:  # Dialog was destroyed after the cancellation check.
                    pass
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def cancel(self):
        self.cancelled.set()


class ManagedProcess(QtCore.QObject):
    """QProcess-shaped interface with subprocess groups/jobs and worker-side validation."""
    readyReadStandardOutput = QtCore.Signal()
    readyReadStandardError = QtCore.Signal()
    finished = QtCore.Signal(int, object)
    errorOccurred = QtCore.Signal(object)
    _completed = QtCore.Signal(object)

    def __init__(self, parent=None, tool="", timeout=1800, validate=True):
        super().__init__(parent)
        self.service = P.service()  # Snapshot FreeCAD paths/settings on the GUI thread.
        self.tool, self.timeout, self.validate = tool, timeout, validate
        self._state = QtCore.QProcess.NotRunning
        self._out, self._err = bytearray(), bytearray()
        self._lock = threading.RLock()
        self._owned = None
        self._started = False
        self._cancelled = threading.Event()
        self._input = queue.Queue()
        self._arguments, self._error, self.cwd, self.env = [], "", None, {}
        self.login = False
        self._completed.connect(self._finish)
        self.destroyed.connect(lambda *_: self.kill())
        ensure_shutdown_hook()

    def _receive(self, index, chunk):
        with self._lock:
            buf = self._out if index == 0 else self._err
            buf.extend(chunk)
            del buf[:-2_000_000]
        try:
            (self.readyReadStandardOutput if index == 0 else self.readyReadStandardError).emit()
        except RuntimeError:  # Parent window was destroyed while a reader was delivering output.
            self.kill()

    def start(self, program, args):
        self._arguments = list(args)
        self._state = QtCore.QProcess.Starting

        def work():
            try:
                if self.tool in P.TOOLS and self.validate:
                    exe = self.service.resolve_for_execution(self.tool, self._cancelled)
                    # A host CLI must launch host MCP dependencies, never sandbox paths.
                    if self.tool in ("claude", "codex", "agy") and exe.scope == "host":
                        uvx = self.service.discover_host("uvx", self._cancelled)
                        if not uvx:
                            raise P.PlatformError(self.service.errors.get("uvx", "Host uvx unavailable."))
                        self.service.validate(uvx, self._cancelled)
                else:
                    exe = P.Executable(program)
                self.service.verify_host_access(exe, self.cwd, self._cancelled)
                command = self.service.login_command(exe, args) if self.login else \
                    self.service.command(exe, args, self.cwd, self.env)
                if self._cancelled.is_set():
                    self._completed.emit(P.Result(-1, error="Request cancelled.", cancelled=True))
                    return
                owned = P.OwnedProcess(self.service, command,
                                      lambda b: self._receive(0, b), lambda b: self._receive(1, b))
                with self._lock:
                    self._owned = owned
                    if self._cancelled.is_set():
                        owned.stop_event.set()
                    owned.start()
                    self._started = True
                    self._state = QtCore.QProcess.Running
                # A provider can stop reading its pipe. Never write/flush on the GUI thread.
                threading.Thread(target=self._write_input, args=(owned,), daemon=True).start()
                result = owned.wait(self.timeout, close_input=False)
            except Exception as e:
                result = P.Result(-1, error=self.service.redact(str(e)), cancelled=self._cancelled.is_set())
            try:
                self._completed.emit(result)
            except RuntimeError:  # QApplication/parent already destroyed; the process was reaped.
                pass

        threading.Thread(target=work, daemon=True).start()

    def _write_input(self, owned):
        while owned.proc.poll() is None and not self._cancelled.is_set():
            try:
                data = self._input.get(timeout=0.1)
            except queue.Empty:
                continue
            if data is None:
                owned.close_input()
                return
            owned.write(data)

    @QtCore.Slot(object)
    def _finish(self, result):
        self.result = result
        was_starting = not self._started
        self._state = QtCore.QProcess.NotRunning
        self._error = result.error or result.stderr
        if was_starting and not result.cancelled:
            self.errorOccurred.emit(QtCore.QProcess.FailedToStart)
            return
        if result.error and not result.cancelled:
            self._receive(1, ("\n" + result.error).encode("utf-8"))
        self.finished.emit(result.code, QtCore.QProcess.NormalExit if result.code >= 0 else QtCore.QProcess.CrashExit)

    def state(self):
        return self._state

    def readAllStandardOutput(self):
        with self._lock:
            result = bytes(self._out)
            self._out.clear()
            return result

    def readAllStandardError(self):
        with self._lock:
            result = bytes(self._err)
            self._err.clear()
            return result

    def write(self, data):
        self._input.put(bytes(data))

    def closeWriteChannel(self):
        self._input.put(None)

    def setWorkingDirectory(self, path):
        self.cwd = path

    def arguments(self):
        return self._arguments

    def errorString(self):
        return self._error

    def kill(self):
        self._cancelled.set()
        if self._owned:
            self._owned.cancel()

    terminate = kill


def launch_background(tool, args=(), parent=None):
    """Owned server process, not detached; it is stopped when FreeCAD exits."""
    svc = P.service()
    exe = svc.discover(tool)
    proc = ManagedProcess(parent, tool=tool, timeout=0)
    proc.finished.connect(proc.deleteLater)
    proc.errorOccurred.connect(lambda _e: _report_failure(proc))
    proc.start(exe.path if exe else tool, list(args))
    proc.closeWriteChannel()
    return proc


def launch_login(tool, args=(), parent=None):
    proc = ManagedProcess(parent, tool=tool, timeout=0)
    proc.login = True
    proc.finished.connect(proc.deleteLater)
    proc.errorOccurred.connect(lambda _e: _report_failure(proc))
    candidate = proc.service.discover(tool)
    proc.start(candidate.path if candidate else tool, list(args))
    return proc


def _report_failure(proc):
    try:
        import FreeCAD
        FreeCAD.Console.PrintError("Chat CAD: " + proc.errorString() + "\n")
    except ImportError:
        pass
    proc.deleteLater()
