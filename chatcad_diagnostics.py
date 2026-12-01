# Created 2026-11-30: system diagnostics UI. Original Chat CAD by Vittuu; LGPL-2.1.
# Modified 2026-11-30: Codex execution selection and Docker diagnostics.
# Modified 2026-11-30: test and describe the bundled Codex bridge.
"""Diagnostics tab for the existing settings dialog, using the existing widget styling."""
import json
import threading

try:
    from PySide import QtCore, QtWidgets
except ImportError:
    from PySide6 import QtCore, QtWidgets

import chatcad_platform as P
import chatcad_theme as TH
from chatcad_process import BackgroundTask
from chatcad_execution_ui import CodexExecutionWidget


class DiagnosticsWidget(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        svc = P.service()
        self.original = svc
        self.provider_key = 'claude'
        self.preferences = dict(svc.preferences)
        self.paths, self.scopes, self.test_buttons = {}, {}, []
        self._worker = self._service = None
        self._report = {}
        root = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel("Detected paths are candidates until tested. Tests and refresh run in background "
                                "workers. No software or permissions are installed automatically.")
        intro.setWordWrap(True)
        root.addWidget(intro)
        self.host = QtWidgets.QCheckBox("Allow commands to run outside the FreeCAD Flatpak sandbox on the host")
        self.host.setChecked(bool(svc.preferences.get("allow_host")))
        self.host.setEnabled(svc.info.sandbox == "flatpak")
        root.addWidget(self.host)
        security = QtWidgets.QLabel(
            "Host tools run with your normal host account permissions, including access to host files, "
            "network and provider credentials. This removes the protection of FreeCAD's sandbox for those "
            "commands. Checking the box explicitly authorizes host tests in this dialog; Save stores consent. "
            "The OS must also permit org.freedesktop.Flatpak D-Bus access. Chat CAD never grants it.")
        security.setWordWrap(True)
        security.setObjectName("ccHint")
        root.addWidget(security)
        self.execution = CodexExecutionWidget(svc.preferences.get('codex_execution'), self)
        self.execution.requested.connect(self._run)
        root.addWidget(self.execution)
        try:
            import FreeCAD
            selected = FreeCAD.ParamGet('User parameter:Plugins/ChatCAD').GetString('Provider', 'claude')
        except ImportError:
            selected = 'claude'
        self.set_provider(selected)
        grid = QtWidgets.QGridLayout()
        for col, label in enumerate(("Tool", "Executable override (blank = automatic)", "Run in", "")):
            grid.addWidget(QtWidgets.QLabel(label), 0, col)
        for row, tool in enumerate(P.TOOLS, 1):
            grid.addWidget(QtWidgets.QLabel(tool), row, 0)
            path = QtWidgets.QLineEdit(svc.preferences.get("overrides", {}).get(tool, ""))
            path.setPlaceholderText("Automatic discovery")
            self.paths[tool] = path
            grid.addWidget(path, row, 1)
            scope = TH.SettingsCombo()
            for label, key in (("Automatic", "auto"), ("Inside FreeCAD environment", "local"), ("Flatpak host", "host")):
                scope.addItem(label, key)
            scope.setCurrentIndex(max(0, scope.findData(svc.preferences.get("scopes", {}).get(tool, "auto"))))
            self.scopes[tool] = scope
            grid.addWidget(scope, row, 2)
            test = QtWidgets.QPushButton("Test")
            test.setObjectName("ccBtn")
            test.setAutoDefault(False)
            test.clicked.connect(lambda _=False, t=tool: self._run("tool", t))
            self.test_buttons.append(test)
            grid.addWidget(test, row, 3)
        root.addLayout(grid)
        timeout_row = QtWidgets.QHBoxLayout()
        timeout_row.addWidget(QtWidgets.QLabel("CLI request timeout (seconds)"))
        self.timeout = QtWidgets.QSpinBox()
        self.timeout.setRange(30, 86400)
        self.timeout.setValue(int(svc.preferences.get("request_timeout", 1800)))
        timeout_row.addWidget(self.timeout)
        timeout_row.addStretch()
        root.addLayout(timeout_row)
        row = QtWidgets.QHBoxLayout()
        self.refresh = QtWidgets.QPushButton("Refresh diagnostics")
        self.mcp = QtWidgets.QPushButton("Test MCP connectivity")
        self.copy = QtWidgets.QPushButton("Copy report")
        for b in (self.refresh, self.mcp, self.copy):
            b.setObjectName("ccBtn")
            b.setAutoDefault(False)
            row.addWidget(b)
        self.refresh.clicked.connect(lambda: self._run("refresh"))
        self.mcp.clicked.connect(lambda: self._run("mcp"))
        self.copy.clicked.connect(self._copy)
        root.addLayout(row)
        self.output = QtWidgets.QPlainTextEdit()
        self.output.setObjectName("ccCode")
        self.output.setReadOnly(True)
        self.output.setMinimumHeight(160)
        root.addWidget(self.output)
        # Show a cheap snapshot first; never execute a process just by opening settings.
        self._report = svc.diagnostics(probe=False)
        self._render()
        parent.finished.connect(self._close_workers)
        self.destroyed.connect(self._close_workers)
        TH.style_settings(self)

    def values(self):
        return {"allow_host": self.host.isChecked(), "request_timeout": self.timeout.value(),
                'codex_execution': self.execution.values(),
                "overrides": {t: w.text().strip() for t, w in self.paths.items()},
                "scopes": {t: w.currentData() for t, w in self.scopes.items()}}

    def set_provider(self, key):
        self.provider_key = key
        self.execution.setVisible(key == 'codex')

    def save(self):
        import FreeCAD
        P.save_preferences(FreeCAD, self.values())

    def _run(self, kind, tool=None):
        if self._worker:
            return
        svc = self._service = P.RuntimeService(self.original.info, self.values(), self.original.env)
        if self.provider_key == 'codex':
            try:
                from chatcad_bridge_gui import ensure
                ensure(svc)
            except Exception as exc:
                self._report['bridge_issue'] = self.original.redact(str(exc))
        svc.errors.update({key: value for key, value in self.original.errors.items() if key.startswith('docker_')})
        self.output.setPlainText("Testing…")
        for b in (*self.test_buttons, self.refresh, self.mcp):
            b.setEnabled(False)
        self.execution.set_busy(True)

        def work():
            execution = svc.execution('codex')
            if kind == 'containers':
                return {'docker_containers': execution.list_containers(worker.cancelled)}
            if kind == 'docker' or (kind == 'tool' and tool in ('codex', 'docker') and execution.kind == 'docker'):
                return {'docker': execution.connection_test(worker.cancelled)}
            if kind == "mcp":
                if self.provider_key == 'codex':
                    return {'mcp': execution.probe_bundled(worker.cancelled)}
                return {"mcp": svc.test_mcp()}
            return svc.diagnostics(tools=[tool] if tool else None, probe=True)

        worker = self._worker = BackgroundTask(work, self)
        worker.finished.connect(self._done)
        worker.start()

    @QtCore.Slot(object)
    def _done(self, report):
        if "executables" in report:
            old = self._report.get("executables", {})
            old.update(report["executables"])
            report["executables"] = old
        self._report.update(report)
        worker, self._worker = self._worker, None
        if worker:
            worker.deleteLater()
        for b in (*self.test_buttons, self.refresh, self.mcp):
            b.setEnabled(True)
        self.execution.set_busy(False)
        if 'docker_containers' in report:
            self.execution.set_containers(report['docker_containers'])
        self._render()

    def _render(self):
        svc = self._service or self.original
        if self.provider_key == 'codex' and self._report.get('mcp', '').startswith('Not tested.'):
            self._report['mcp'] = 'Not tested. Test MCP connectivity checks the Chat CAD built-in bridge; no separate MCP addon is required for Codex.'
        self.output.setPlainText(json.dumps(svc.redact(self._report), ensure_ascii=False, indent=2))

    def _copy(self):
        self._render()
        QtWidgets.QApplication.clipboard().setText(self.output.toPlainText())

    def _close_workers(self, *_):
        if self._worker:
            self._worker.cancel()
        if self._service:
            # Host process cleanup may require a D-Bus round trip.
            threading.Thread(target=self._service.shutdown, daemon=True).start()


class DiagnosticsDialog(QtWidgets.QDialog):
    """Keep diagnostics reachable even if the optional local HTTP provider failed to load."""
    def __init__(self, parent=None):
        super().__init__(parent)
        import chatcad_theme as TH
        self.setObjectName("ccSettings")
        self.setStyleSheet(TH.load_qss())
        self.setWindowTitle("Chat CAD — System diagnostics")
        self.setMinimumWidth(720)
        layout = QtWidgets.QVBoxLayout(self)
        self.diagnostics = DiagnosticsWidget(self)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidget(self.diagnostics)
        layout.addWidget(scroll)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(lambda: (self.diagnostics.save(), self.accept()))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(840, 680)
        TH.style_settings(self)
