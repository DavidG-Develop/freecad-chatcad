# Modified 2026-11-30: system diagnostics tab; English-first translation; original project by Vittuu.
# Modified 2026-11-30: expose the appropriate settings tab for CLI execution environments.
# Modified 2026-11-30: readable settings controls/popups and compact form layout.
"""Settings dialog for local AI, executable paths and system diagnostics."""

try:
    from PySide import QtCore, QtGui, QtWidgets
except ImportError:                       # Tests outside FreeCAD.
    from PySide6 import QtCore, QtGui, QtWidgets

import chatcad_icons as I
import chatcad_llm as L
import chatcad_theme as TH
from chatcad_diagnostics import DiagnosticsWidget
from chatcad_local import Catalog, _base, _is_loopback
from chatcad_theme import T, set_prop

BACKENDS = [("Ollama", "ollama"), ("OpenAI-compatible (LM Studio, llama.cpp…)", "openai")]
DEFAULT_URLS = {"ollama": "http://127.0.0.1:11434", "openai": "http://127.0.0.1:1234/v1"}
THINK = [("Off (faster)", "off"), ("Plan mode only", "auto"), ("Always", "on")]
KEEP = [("30 minutes (faster subsequent responses)", "30m"), ("5 minutes", "5m"),
        ("1 hour", "1h")]


class Combo(QtWidgets.QComboBox):
    """QComboBox with a painted arrow (QSS hides ::down-arrow; without FreeCAD's stylesheet there would be no arrow)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty('ccPaintedArrow', True)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QtGui.QPainter(self)
        p.drawPixmap(self.width() - 20, (self.height() - 12) // 2,
                     I.pixmap("chevron-down", T["text3"] if self.isEnabled() else T["text4"], 12))
        p.end()


def privacy_note(base_url):
    """Promise "nothing leaves this computer" only for a server on this computer (loopback)."""
    url = _base({"base_url": base_url or ""})
    if _is_loopback(url):
        return ("Models run on your computer: nothing leaves this computer. On a CPU (without a "
                "GPU), allow 1 to 2 minutes per step.")
    host = QtCore.QUrl(url).host() or url
    return (f"Notice: server {host} is not this computer. Requests, document data "
            "(names, parameters) and images are sent to it.")


def _section(text):
    lab = QtWidgets.QLabel(text.upper())
    lab.setObjectName("ccSection")
    return lab


def _hair():
    f = QtWidgets.QFrame()
    f.setObjectName("ccHair")
    return f


def _form():
    form = QtWidgets.QFormLayout()
    form.setLabelAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
    form.setFormAlignment(QtCore.Qt.AlignTop)
    form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
    form.setHorizontalSpacing(14)
    form.setVerticalSpacing(8)
    return form


class LocalSettingsDialog(QtWidgets.QDialog):
    """Edit preferences in User parameter:Plugins/ChatCAD/Local. "Test connection" runs the
    same Catalog as the panel and displays the result in this dialog."""

    LABEL_W = 132

    def __init__(self, prov, parent=None):
        super().__init__(parent)
        TH.ensure()
        self.prov = prov
        self.setObjectName("ccSettings")
        self.setAttribute(QtCore.Qt.WA_StyledBackground)
        self.setStyleSheet(TH.load_qss())          # Child of the main window: does not inherit the dock stylesheet.
        self.setFont(TH.ui_font(13))
        self.setWindowTitle("Chat CAD — Settings")
        self.setMinimumWidth(720)
        cfg = prov.settings()

        # Header
        head = QtWidgets.QHBoxLayout()
        head.setSpacing(10)
        tile = QtWidgets.QLabel()
        tile.setObjectName("ccTile")
        tile.setAlignment(QtCore.Qt.AlignCenter)
        tile.setPixmap(I.pixmap("cpu", T["brand"], 16))
        col = QtWidgets.QVBoxLayout()
        col.setSpacing(2)
        title = QtWidgets.QLabel("Local AI")
        title.setObjectName("ccDlgTitle")
        self.privacy = hint = QtWidgets.QLabel(privacy_note(cfg["base_url"]))
        hint.setObjectName("ccHint")
        hint.setWordWrap(True)
        col.addWidget(title)
        col.addWidget(hint)
        head.addWidget(tile, 0, QtCore.Qt.AlignTop)
        head.addLayout(col, 1)

        # Server
        server = _form()
        self.backend = Combo()
        for label, key in BACKENDS:
            self.backend.addItem(label, key)
        self.backend.setCurrentIndex(max(0, self.backend.findData(cfg["backend"])))
        self.backend.currentIndexChanged.connect(self._backend_changed)
        server.addRow(self._label("Server"), self.backend)

        self.url = QtWidgets.QLineEdit(cfg["base_url"])
        self.url.setPlaceholderText(DEFAULT_URLS["ollama"])
        self.url.textChanged.connect(self._sync_privacy)
        server.addRow(self._label("Address"), self.url)

        self.key = QtWidgets.QLineEdit(cfg["api_key"])
        self.key.setEchoMode(QtWidgets.QLineEdit.Password)
        self.key.setPlaceholderText("optional (only if required by the server)")
        self.key_label = self._label("API key")
        server.addRow(self.key_label, self.key)

        self.test_btn = QtWidgets.QPushButton("Test connection")
        self.test_btn.setObjectName("ccBtn")
        self.test_btn.setCursor(QtCore.Qt.PointingHandCursor)
        self.test_btn.setIcon(I.icon("refresh", T["text2"], 14))
        self.test_btn.setIconSize(QtCore.QSize(14, 14))
        self.test_btn.setAutoDefault(False)
        self.test_btn.clicked.connect(self._test)
        self.test_icon = QtWidgets.QLabel()
        self.test_icon.setFixedSize(14, 14)
        self.test_icon.hide()
        self.test_out = QtWidgets.QLabel("")
        self.test_out.setObjectName("ccTestOut")
        self.test_out.setWordWrap(True)
        test_row = QtWidgets.QHBoxLayout()
        test_row.setSpacing(8)
        test_row.addWidget(self.test_btn, 0, QtCore.Qt.AlignTop)
        test_row.addWidget(self.test_icon, 0, QtCore.Qt.AlignVCenter)
        test_row.addWidget(self.test_out, 1)
        server.addRow(self._label(""), test_row)

        # Model
        model = _form()
        self.vision = Combo()
        self.vision.setToolTip("When the main model cannot see images, this model first describes attached images "
                               "as text (e.g. gemma3:4b).")
        model.addRow(self._label("Vision model"), self.vision)

        self.openai_vision = QtWidgets.QCheckBox("The selected model supports images")
        self.openai_vision.setChecked(bool(cfg["openai_vision"]))
        model.addRow(self._label(""), self.openai_vision)

        self.think = Combo()
        for label, key in THINK:
            self.think.addItem(label, key)
        self.think.setCurrentIndex(max(0, self.think.findData(cfg["think"])))
        self.think.setToolTip("Reasoning makes the model more careful, but on a laptop CPU "
                              "it may take minutes per step.")
        model.addRow(self._label("Reasoning"), self.think)

        self.ctx = Combo()
        for n in (4096, 8192, 16384, 32768):
            self.ctx.addItem(f"{n // 1024}k tokens", n)
        self.ctx.setCurrentIndex(max(0, self.ctx.findData(int(cfg["num_ctx"]))))
        self.ctx.setToolTip("Model conversation memory. 8k is a good balance on CPU; more context uses more RAM.")
        model.addRow(self._label("Context"), self.ctx)

        self.steps = QtWidgets.QSpinBox()
        self.steps.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)    # Native arrows do not match the theme.
        self.steps.setToolTip("Enter 2 to 30 (or use the mouse wheel / arrow keys).")
        self.steps.setRange(2, 30)
        self.steps.setValue(int(cfg["max_steps"]))
        self.steps.setSuffix(" steps per request")
        model.addRow(self._label("Limit"), self.steps)

        # Memory and safety
        mem = _form()
        self.keep = Combo()
        for label, key in KEEP:
            self.keep.addItem(label, key)
        idx = self.keep.findData(cfg["keep_alive"])
        if idx < 0:
            self.keep.addItem(str(cfg["keep_alive"]), cfg["keep_alive"])
            idx = self.keep.count() - 1
        self.keep.setCurrentIndex(idx)
        mem.addRow(self._label("Keep in memory"), self.keep)

        self.unload = QtWidgets.QCheckBox("Free memory after each response")
        self.unload.setChecked(bool(cfg["unload_after"]))
        self.unload.setToolTip("Return RAM to the system between responses. The next request takes longer "
                               "to start (the model is loaded again).")
        mem.addRow(self._label(""), self.unload)

        self.backup = QtWidgets.QCheckBox("Back up the file before each change")
        self.backup.setChecked(bool(cfg["backup"]))
        self.autosave = QtWidgets.QCheckBox("Save the document after each response")
        self.autosave.setChecked(bool(cfg["autosave"]))
        mem.addRow(self._label("Safety"), self.backup)
        mem.addRow(self._label(""), self.autosave)

        # Buttons
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel)
        save = buttons.button(QtWidgets.QDialogButtonBox.Save)
        save.setText("Save")
        save.setObjectName("ccPrimary")
        save.setCursor(QtCore.Qt.PointingHandCursor)
        cancel = buttons.button(QtWidgets.QDialogButtonBox.Cancel)
        cancel.setText("Cancel")
        cancel.setObjectName("ccSecondary")
        cancel.setCursor(QtCore.Qt.PointingHandCursor)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        settings_page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(settings_page)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addLayout(head)
        lay.addSpacing(4)
        for name, form in (("Server", server), ("Model", model), ("Memory and safety", mem)):
            lay.addWidget(_hair())
            lay.addWidget(_section(name))
            lay.addLayout(form)
        lay.addSpacing(6)
        lay.addWidget(_hair())
        lay.addStretch(1)
        tabs = QtWidgets.QTabWidget()
        self.tabs = tabs
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidget(settings_page)
        tabs.addTab(scroll, "Local AI")
        self.diagnostics = DiagnosticsWidget(self)
        diagnostics_scroll = QtWidgets.QScrollArea()
        diagnostics_scroll.setWidgetResizable(True)
        diagnostics_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        diagnostics_scroll.setWidget(self.diagnostics)
        tabs.addTab(diagnostics_scroll, "System diagnostics")
        root = QtWidgets.QVBoxLayout(self)
        root.addWidget(tabs)
        root.addWidget(buttons)
        self.resize(840, 680)
        self._server_form, self._model_form = server, model

        self._catalog = None
        self._fill_vision(cfg)
        self._backend_changed(initial=True)
        TH.style_settings(self)
        TH.style_settings(settings_page)
        TH.style_settings(self.diagnostics)
        # Initially focus the dialog (focus rings appear only when navigating with Tab).
        self.setFocusPolicy(QtCore.Qt.StrongFocus)

    def showEvent(self, e):
        super().showEvent(e)
        QtCore.QTimer.singleShot(0, self, lambda: self.setFocus(QtCore.Qt.OtherFocusReason))

    def _label(self, text):
        lab = QtWidgets.QLabel(text)
        lab.setMinimumWidth(self.LABEL_W)
        lab.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        return lab

    # ----------------------------------------------------------------------------
    def _fill_vision(self, cfg, catalog=None):
        self.vision.clear()
        self.vision.addItem("Automatic (use an installed vision model)", "auto")
        self.vision.addItem("None", "")
        for info in (self.prov.catalog() if catalog is None else catalog):
            if info.get("vision"):
                self.vision.addItem(info["name"], info["name"])
        idx = self.vision.findData(cfg["vision_model"])
        if idx < 0 and cfg["vision_model"]:
            self.vision.addItem(cfg["vision_model"], cfg["vision_model"])
            idx = self.vision.count() - 1
        self.vision.setCurrentIndex(max(0, idx))

    def _sync_privacy(self, *_):
        self.privacy.setText(privacy_note(self.url.text().strip() or DEFAULT_URLS[self.backend.currentData()]))

    def _backend_changed(self, *_, initial=False):
        key = self.backend.currentData()
        ollama = key == "ollama"
        if not initial:
            self.url.setText(DEFAULT_URLS[key])
        self.url.setPlaceholderText(DEFAULT_URLS[key])
        self._server_form.setRowVisible(self.key, not ollama)          # Hide the entire row without leaving a gap.
        self._model_form.setRowVisible(self.openai_vision, not ollama)
        for w in (self.vision, self.keep, self.unload):
            w.setEnabled(ollama)

    def _values(self):
        return {
            "backend": self.backend.currentData(),
            "base_url": self.url.text().strip() or DEFAULT_URLS[self.backend.currentData()],
            "api_key": self.key.text().strip(),
            "vision_model": self.vision.currentData(),
            "openai_vision": self.openai_vision.isChecked(),
            "think": self.think.currentData(),
            "num_ctx": int(self.ctx.currentData()),
            "max_steps": int(self.steps.value()),
            "keep_alive": self.keep.currentData(),
            "unload_after": self.unload.isChecked(),
            "backup": self.backup.isChecked(),
            "autosave": self.autosave.isChecked(),
        }

    def _test(self):
        """Test the current values (without saving), using a temporary in-memory provider."""
        from chatcad_local import LocalProvider, Settings
        tmp = LocalProvider(Settings(dict(self.prov.settings(), **self._values())))
        self._catalog = Catalog(tmp, self)
        self._catalog.ready.connect(self._tested)
        self.test_btn.setEnabled(False)
        self.show_result("", "Testing…")
        self._tmp = tmp
        self._catalog.refresh()

    def show_result(self, state, msg):
        """state: "" (neutral) | ok | error."""
        set_prop(self.test_out, "state", state)
        self.test_out.setText(msg)
        if state:
            ok = state == "ok"
            self.test_icon.setPixmap(I.pixmap("check-circle" if ok else "x-circle",
                                              T["success"] if ok else T["danger"], 14))
        self.test_icon.setVisible(bool(state))
        QtCore.QTimer.singleShot(0, self._grow)

    def _grow(self):
        lay = self.layout()
        need = lay.totalHeightForWidth(self.width()) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        if self.isVisible() and self.height() < need:
            self.resize(self.width(), need)

    def _tested(self, ok, msg):
        self.test_btn.setEnabled(True)
        self.test_out.setToolTip("" if ok else msg)              # Technical errors appear in the tooltip.
        if ok:
            names = [i["name"] for i in L.rank_models(self._tmp.catalog())][:4]
            msg += (": " + ", ".join(names)) if names else ""
        elif "did not respond" in msg:
            msg = (f"Could not connect to {self._tmp.settings()['base_url']}. Check that the server "
                   "is running and the address is correct.")
        self.show_result("ok" if ok else "error", msg)
        if ok:                                                   # Vision models on the tested server.
            vision = self.vision.currentData()
            self._fill_vision(dict(self._tmp.settings(), vision_model=vision), self._tmp.catalog())

    def _save(self):
        self.diagnostics.save()
        values = self._values()
        if self._catalog is not None and getattr(self, "_tmp", None) is not None:
            values["catalog"] = self._tmp.settings()["catalog"]     # Reuse the tested list.
        self.prov.store.save(**values)
        self.accept()
