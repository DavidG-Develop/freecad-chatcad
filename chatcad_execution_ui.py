# Created 2026-11-30: Codex execution settings. Original Chat CAD by Vittuu; LGPL-2.1.
# Modified 2026-11-30: container Python setting for the bundled MCP adapter.
"""Small settings group; process work remains in the diagnostics worker."""
try:
    from PySide import QtCore, QtWidgets
except ImportError:
    from PySide6 import QtCore, QtWidgets

from chatcad_execution import DEFAULTS
import chatcad_theme as TH


class CodexExecutionWidget(QtWidgets.QGroupBox):
    requested = QtCore.Signal(str)

    def __init__(self, values=None, parent=None):
        super().__init__('Codex execution', parent)
        cfg = dict(DEFAULTS, **(values or {}))
        layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.environment = TH.SettingsCombo()
        self.environment.addItem('Native', 'native')
        self.environment.addItem('Docker', 'docker')
        self.environment.setCurrentIndex(max(0, self.environment.findData(cfg['environment'])))
        form.addRow('Execution environment', self.environment)
        layout.addLayout(form)
        note = QtWidgets.QLabel('Codex uses Chat CAD\'s built-in CAD tools. No separate MCP addon or uvx is required. '
            'Backup and autosave follow the Safety options on the Local AI tab.')
        note.setWordWrap(True)
        note.setObjectName('ccHint')
        layout.addWidget(note)
        self.docker = QtWidgets.QWidget()
        fields = QtWidgets.QFormLayout(self.docker)
        self.container = TH.SettingsCombo()
        self.container.setEditable(True)
        self.container.addItem(cfg['container'])
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.container, 1)
        self.refresh = QtWidgets.QPushButton('Refresh containers')
        self.refresh.setObjectName('ccBtn')
        self.refresh.setAutoDefault(False)
        self.refresh.clicked.connect(lambda: self.requested.emit('containers'))
        row.addWidget(self.refresh)
        fields.addRow('Container name', row)
        self.paths = {}
        self._legacy_uvx = cfg['uvx']  # Preserve existing settings while removing the dependency.
        for key, label in (('workspace', 'Container workspace'), ('shared_workspace', 'Host shared workspace'),
                           ('codex', 'Codex executable in container'), ('python', 'Python executable in container')):
            widget = self.paths[key] = QtWidgets.QLineEdit(cfg[key])
            fields.addRow(label, widget)
        hint = QtWidgets.QLabel('Use an existing Linux container with host networking and a dedicated read/write '
            'workspace mount. Chat CAD provides its own CAD bridge; no separate MCP addon or uvx is needed. '
            'Codex credentials, configuration and sessions stay in the container. '
            'Docker access can grant host administrator privileges. Containers and permissions are never changed automatically.')
        hint.setWordWrap(True)
        hint.setObjectName('ccHint')
        fields.addRow(hint)
        self.test = QtWidgets.QPushButton('Test connection')
        self.test.setObjectName('ccBtn')
        self.test.setAutoDefault(False)
        self.test.clicked.connect(lambda: self.requested.emit('docker'))
        fields.addRow(self.test)
        layout.addWidget(self.docker)
        self.environment.currentIndexChanged.connect(self._changed)
        self._changed()

    def _changed(self, *_):
        self.docker.setVisible(self.environment.currentData() == 'docker')

    def values(self):
        return dict(environment=self.environment.currentData(), container=self.container.currentText().strip(), uvx=self._legacy_uvx,
                    **{key: field.text().strip() for key, field in self.paths.items()})

    def set_containers(self, names):
        selected = self.container.currentText()
        self.container.clear()
        self.container.addItems(list(dict.fromkeys([selected, *names])))
        self.container.setCurrentText(selected)

    def set_busy(self, busy):
        self.refresh.setEnabled(not busy)
        self.test.setEnabled(not busy)
