# Created 2026-11-30: FreeCAD GUI dispatcher for the bundled bridge. Original Chat CAD by Vittuu; LGPL-2.1.
"""Every FreeCAD call, transaction and screenshot is executed on the owning GUI thread."""
import threading

try:
    from PySide import QtCore
except ImportError:
    from PySide6 import QtCore

from chatcad_bridge import Broker, tool_result


class Cancellation:
    def __init__(self, lease, job):
        self.lease, self.job = lease, job

    def is_set(self):
        return self.lease.cancelled.is_set() or self.job.cancelled.is_set()


def _active_document():
    import FreeCAD
    doc = FreeCAD.ActiveDocument
    return doc.Name if doc else None


def _tools():
    from chatcad_fctools import FreeCADTools
    return FreeCADTools()


class Context:
    def __init__(self, tools):
        self.tools, self.document = tools, None


class BridgeManager(QtCore.QObject):
    wake = QtCore.Signal()

    def __init__(self, parent=None, tools_factory=None, active_document=None, broker_factory=None):
        super().__init__(parent)
        self.owner = threading.get_ident()
        self.tools_factory = tools_factory or _tools
        self.active_document = active_document or _active_document
        self.busy = False
        self.turns = []
        self.wake.connect(self._drain)
        self.broker = (broker_factory or Broker)(self.wake.emit)

    def begin_turn(self, prompt, plan=False, context=None, selection=True, backup=True, autosave=True):
        if threading.get_ident() != self.owner:
            raise RuntimeError('Create Chat CAD turns on the FreeCAD GUI thread.')
        self._drain()
        self.turns = [turn for turn in self.turns if not turn.finished.is_set()]
        if self.busy or self.turns:
            raise RuntimeError('Another Codex CAD turn is active or still stopping. Wait for it to finish.')
        context = context or Context(self.tools_factory())
        current = self.active_document()
        if context.document != current:
            context.tools.reset()
        context.document = current
        context.tools.begin_turn(prompt, backup=backup and not plan, selection=selection)
        lease = self.broker.new_lease(context, plan)
        lease.autosave = autosave and not plan
        lease.finish_message = ''
        self.turns.append(lease)
        return lease

    @QtCore.Slot()
    def _drain(self):
        if threading.get_ident() != self.owner:
            raise RuntimeError('CAD dispatch must run on the GUI thread.')
        if self.busy:
            return  # Reentrant Gui.updateGui/processEvents must not start another CAD call.
        job = self.broker.next_job()
        if job is None:
            return
        self.busy = True
        lease, context = job.lease, job.lease.context
        try:
            if job.finish:
                try:
                    context.tools.cancel_event = None
                    lease.finish_message = context.tools.end_turn(
                        save=lease.save and lease.autosave and not lease.failed)
                finally:
                    lease.finished.set()
                    self.turns = [turn for turn in self.turns if turn is not lease]
                return
            if job.cancelled.is_set() or lease.cancelled.is_set():
                job.complete(tool_result(False, 'Tool call cancelled before execution.'))
                return
            if context.document is not None and self.active_document() != context.document:
                job.complete(tool_result(False, 'The active document changed. Select the original document before continuing, or start a new conversation.'))
                return
            job.running = True
            context.tools.cancel_event = Cancellation(lease, job)
            ok, text, images = context.tools.dispatch(job.name, job.arguments)
            if context.document is None:
                context.document = (context.tools.turn or {}).get('doc')
            job.complete(tool_result(ok, text, images))
        except Exception:
            lease.failed = True
            if job.finish:
                lease.finish_message = 'Could not finalize the CAD turn. Inspect the document and save it manually.'
            else:
                job.complete(tool_result(False, 'The FreeCAD tool failed unexpectedly. Inspect the document before retrying.'))
        finally:
            if context is not None:
                context.tools.cancel_event = None
            self.busy = False
            if not self.broker.pending.empty() or not self.broker.finishing.empty():
                self.wake.emit()

    def shutdown(self):
        self.broker.shutdown()
        self._drain()


_MANAGER = None


def ensure(service):
    global _MANAGER
    app = QtCore.QCoreApplication.instance()
    if app is None:
        raise RuntimeError('Open Chat CAD inside FreeCAD before testing its built-in bridge.')
    if _MANAGER is None or _MANAGER.broker.closed:
        _MANAGER = BridgeManager(app)
        app.aboutToQuit.connect(_MANAGER.shutdown)
    service.bridge_broker = _MANAGER.broker
    return _MANAGER
