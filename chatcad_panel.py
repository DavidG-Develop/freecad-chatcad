# Modified 2026-11-30: shared platform execution and diagnostics entry point; English-first translation and compatibility updates; original project by Vittuu.
# Modified 2026-11-30: Codex execution settings and container login guidance.
# Modified 2026-12-01: allow selecting Codex before native installation to configure Docker.
"""Chat CAD side panel (docked on the left in FreeCAD).

Visual components live in chatcad_widgets, colors in chatcad_theme (tokens) + chatcad.qss,
icons in chatcad_icons. Apply the stylesheet once to the QDockWidget (see install())."""

import html
import os
import sys
import time

import chatcad_platform as Platform
from chatcad_process import launch_login

import FreeCAD as App
import FreeCADGui as Gui

try:
    from PySide import QtCore, QtGui, QtWidgets          # FreeCAD shim.
except ImportError:                                       # Offscreen tests outside FreeCAD.
    from PySide6 import QtCore, QtGui, QtWidgets

import chatcad_icons as I
import chatcad_theme as TH
from chatcad_backend import (PROVIDERS, AntigravityProvider, AuthCheck, ClaudeRunner,
                             attachments_dir, provider)
from chatcad_sketch import SketchDialog, blank_sheet
from chatcad_theme import T, fmt_secs, set_prop
from chatcad_widgets import (IMG_EXT, PLACEHOLDER, QUICK_ACTIONS, TOOL_META, WORKFLOWS, AnswerView,
                             AttachThumb, Banner, Callout, ContextChip, DockTitleBar, ImageThumb,
                             MenuButton, PillButton, Prompt, SendButton, StepsGroup, TurnFooter,
                             TurnHeader, UserBubble, WorkflowCard, describe_tool, menu_section)

PREFS = "User parameter:Plugins/ChatCAD"
DOCK_NAME = "ChatCAD"
NARROW = 360            # Below this width (px), selectors shrink.

# Step labels (FreeCAD MCP + local AI); icons and titles live in chatcad_widgets.TOOL_META.
TOOL_LABELS = {k: v[1] for k, v in TOOL_META.items()}

# Internal agent steps (finding/reading tool definitions) do not clutter the chat.
HIDDEN_TOOLS = {"ToolSearch", "view_file", "list_mcp_resources", "list_mcp_resource_templates"}

__all__ = ["ChatPanel", "install", "IMG_EXT", "TOOL_LABELS", "HIDDEN_TOOLS"]


def _tool_label(name):
    short = name.split("__")[-1]
    return TOOL_LABELS.get(short, short.replace("_", " "))


def _is_local(prov):
    return bool(getattr(prov, "in_process", False))


def _local_host(prov):
    """None if the local AI server is on this computer (loopback); otherwise the receiving host.
    If the configuration cannot be read, make no promises: return "?"."""
    from chatcad_local import _base, _is_loopback
    try:
        url = _base(prov.settings())
    except Exception:
        return "?"
    return None if _is_loopback(url) else (QtCore.QUrl(url).host() or url)


# ---------------------------------------------------------------------------
# Main panel
# ---------------------------------------------------------------------------

class ChatPanel(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        TH.ensure()
        self.setObjectName("ccPanel")
        self.setAttribute(QtCore.Qt.WA_StyledBackground)

        self.runner = ClaudeRunner(self)
        self.runner.textDelta.connect(self._on_text)
        self.runner.turnBreak.connect(self._on_break)
        self.runner.toolStarted.connect(self._on_tool)
        self.runner.toolFinished.connect(self._on_tool_done)
        self.runner.thinkingDelta.connect(self._on_thinking)
        self.runner.finished.connect(self._on_finished)
        self.runner.failed.connect(self._on_failed)
        self.runner.idle.connect(self._on_idle)
        self.auth = AuthCheck(self)
        self.auth.finished.connect(self._on_auth)

        # Conversation state
        self._answer = self._group = self._thumb = self._think = None
        self._answers, self._bubbles = [], []
        self._turns = 0
        self._turn_started = 0.0
        self._stopping = False
        self._use_selection = True
        self._attachments = []
        self._last_request = None
        self._stats_mark = 0
        self._model = ""
        self._labels = {}
        self._online = None              # None = checking.
        self._auth_msg = ""
        self._local_catalog = None
        self._exe_cache = {}             # Provider -> CLI path (the model menu does not search again).
        self._busy_state = False
        self._send_when_idle = False     # Enter (True) or "Try again" (the request) while the CLI exits.
        self.mode = "agent"

        # Title bar: install() sets it as the dock titleBarWidget.
        self.title = DockTitleBar()
        self.title.newChat.connect(self.new_chat)
        self.title.gear_btn.clicked.connect(self._open_settings)
        self.title.more_btn.setMenu(self.build_more_menu())

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.banner = Banner()
        self.banner.action.clicked.connect(self._open_login)
        self.banner.recheck.clicked.connect(self._recheck)
        root.addWidget(self.banner)

        self.stack = QtWidgets.QStackedWidget()
        self.stack.setObjectName("ccPages")
        self.stack.addWidget(self._build_empty())
        self.stack.addWidget(self._build_chat())
        root.addWidget(self.stack, 1)
        root.addWidget(self._build_composer())

        self.sel_timer = QtCore.QTimer(self)
        self.sel_timer.timeout.connect(self._refresh_selection)
        self.sel_timer.start(400)
        self._apply_provider(App.ParamGet(PREFS).GetString("Provider", "claude"), initial=True)

    # --- Construction ---

    def build_more_menu(self):
        m = TH.popup_menu(self.title.more_btn)
        m.aboutToShow.connect(lambda: self._fill_more_menu(m))
        return m

    def _fill_more_menu(self, m):
        m.clear()

        def add(ic, text, slot, enabled=True):
            a = m.addAction(I.icon(ic, T["text2"], 14, hover=T["text"]), text)
            a.setEnabled(enabled)
            a.triggered.connect(slot)
            return a

        add("new-chat", "New conversation", self.new_chat)
        add("refresh", "Check connection", self._recheck)
        if any(_is_local(p) for p in PROVIDERS):
            add("cpu", "Refresh local models", self._refresh_local_models)
        add("settings", "Settings and system diagnostics…", self._open_settings)
        m.addSeparator()
        add("folder", "Open attachments folder", self._open_attachments_dir)
        add("file-text", "Open last request log", self._open_log, os.path.exists(self._log_path()))
        dock = self.title.dock
        if dock is not None:
            m.addSeparator()
            add("undock", "Dock panel" if dock.isFloating() else "Undock panel",
                lambda: dock.setFloating(not dock.isFloating()))

    def _build_empty(self):
        page = QtWidgets.QWidget()
        page.setObjectName("ccEmpty")
        page.setAttribute(QtCore.Qt.WA_StyledBackground)
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(0)
        lay.addStretch(1)
        kicker = QtWidgets.QLabel("START HERE")
        kicker.setObjectName("ccKicker")
        f = kicker.font()
        f.setLetterSpacing(QtGui.QFont.AbsoluteSpacing, 0.6)
        kicker.setFont(f)
        lay.addWidget(kicker)
        lay.addSpacing(4)
        for text, obj, gap in (("What would you like to model?", "ccHeadline", 6),
                               ("Choose a starting point or describe your part. Everything has parameters "
                                "you can adjust later.", "ccLead", 16)):
            lab = QtWidgets.QLabel(text)
            lab.setObjectName(obj)
            lab.setWordWrap(True)
            lay.addWidget(lab)
            lay.addSpacing(gap)
        self.cards = []
        for i, (ic, t, s, prompt) in enumerate(WORKFLOWS):
            card = WorkflowCard(ic, t, s, last=i == len(WORKFLOWS) - 1)
            card.clicked.connect(lambda p=prompt: self._prefill(p))
            lay.addWidget(card)
            self.cards.append(card)
        lay.addSpacing(14)
        tip = QtWidgets.QHBoxLayout()
        tip.setSpacing(8)
        tip.addWidget(I.icon_label("crosshair", T["text3"], 14), 0, QtCore.Qt.AlignTop)
        t = QtWidgets.QLabel("Tip: select a face before asking — your selection is included with the message.")
        t.setObjectName("ccTip")
        t.setWordWrap(True)
        tip.addWidget(t, 1)
        lay.addLayout(tip)
        lay.addSpacing(8)
        self.footnote = QtWidgets.QLabel()
        self.footnote.setObjectName("ccFootnote")
        self.footnote.setWordWrap(True)
        lay.addWidget(self.footnote)
        lay.addStretch(2)
        scroll = QtWidgets.QScrollArea()            # Scroll the start screen in short panels.
        scroll.setObjectName("ccScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        return scroll

    def _build_chat(self):
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setObjectName("ccScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        holder = QtWidgets.QWidget()
        holder.setObjectName("ccChatHolder")
        holder.setAttribute(QtCore.Qt.WA_StyledBackground)
        self.chat = QtWidgets.QVBoxLayout(holder)
        self.chat.setContentsMargins(16, 12, 16, 16)
        self.chat.setSpacing(0)
        self.chat.addStretch(1)
        self.scroll.setWidget(holder)
        # Stick to the bottom only if the user was already there.
        bar = self.scroll.verticalScrollBar()
        self._stick = True
        bar.valueChanged.connect(lambda v: setattr(self, "_stick", v >= bar.maximum() - 24))
        bar.rangeChanged.connect(lambda _a, mx: bar.setValue(mx) if self._stick else None)
        return self.scroll

    def _build_composer(self):
        area = QtWidgets.QFrame()
        area.setObjectName("ccComposerArea")
        area.setAttribute(QtCore.Qt.WA_StyledBackground)
        lay = QtWidgets.QVBoxLayout(area)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)

        self.quick = MenuButton("Quick actions")
        self.quick.setObjectName("ccQuick")
        self.quick.setIcon(I.icon("zap", T["text2"], 14))
        self.quick.setIconSize(QtCore.QSize(14, 14))
        self.quick.setCursor(QtCore.Qt.PointingHandCursor)
        self.quick.setFocusPolicy(QtCore.Qt.TabFocus)
        qm = TH.popup_menu(self.quick)
        qm.aboutToShow.connect(lambda: self._build_quick_menu(qm))
        self.quick.setMenu(qm)
        lay.addWidget(self.quick)

        self.composer = QtWidgets.QFrame()
        self.composer.setObjectName("ccComposer")
        self.composer.setAttribute(QtCore.Qt.WA_StyledBackground)
        fl = QtWidgets.QVBoxLayout(self.composer)
        fl.setContentsMargins(10, 8, 8, 8)
        fl.setSpacing(6)
        self.sel_chip = ContextChip()
        self.sel_chip.clicked.connect(self._toggle_selection)
        self.sel_chip.hide()
        fl.addWidget(self.sel_chip, 0, QtCore.Qt.AlignLeft)
        self.attach_box = QtWidgets.QWidget()
        self.attach_row = QtWidgets.QHBoxLayout(self.attach_box)
        self.attach_row.setContentsMargins(0, 0, 0, 0)
        self.attach_row.setSpacing(6)
        self.attach_row.addStretch()
        self.attach_box.hide()
        fl.addWidget(self.attach_box)
        self.vision_warn = QtWidgets.QLabel()
        self.vision_warn.setObjectName("ccWarnLine")
        self.vision_warn.setWordWrap(True)
        self.vision_warn.hide()
        fl.addWidget(self.vision_warn)
        self.input = Prompt()
        self.input.setPlaceholderText(PLACEHOLDER["agent"])
        self.input.submitted.connect(self.send)
        # Esc stops only what the UI shows as running (the CLI may still be exiting after "result").
        self.input.stopRequested.connect(lambda: self._busy_state and self._send_or_stop())
        self.input.textChanged.connect(self._sync_send)
        self.input.focusChanged.connect(lambda on: set_prop(self.composer, "focus", on))
        self.input.dragActive.connect(lambda on: set_prop(self.composer, "drop", on))
        self.input.imagePasted.connect(lambda img: self._attach_qimage(img, "colado"))
        self.input.filesDropped.connect(self._attach_files)
        fl.addWidget(self.input)

        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.plus = plus = QtWidgets.QToolButton()
        plus.setObjectName("ccRound")
        plus.setAutoRaise(True)
        plus.setIcon(I.icon("plus", T["text2"], 14, hover=T["text"]))
        plus.setIconSize(QtCore.QSize(14, 14))
        plus.setToolTip("Attach an image or draw")
        plus.setAccessibleName("Attach")
        plus.setCursor(QtCore.Qt.PointingHandCursor)
        plus.setFocusPolicy(QtCore.Qt.TabFocus)
        plus.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        pm = TH.popup_menu(plus)
        for ic, label, slot in (("pencil", "Draw on the 3D view", self._draw_on_view),
                                ("sheet", "Blank drawing sheet", self._draw_blank), (None, None, None),
                                ("image", "Attach image…", self._pick_files),
                                ("clipboard", "Paste screenshot\tCtrl+V", self._paste_clipboard)):
            if ic is None:
                pm.addSeparator()
                continue
            pm.addAction(I.icon(ic, T["text2"], 14, hover=T["text"]), label).triggered.connect(slot)
        plus.setMenu(pm)
        self.mode_pill = PillButton()
        self.model_pill = PillButton()
        self.model_pill.menu().aboutToShow.connect(self._build_model_menu)
        self.send_btn = SendButton()
        self.send_btn.clicked.connect(self._send_or_stop)
        row.addWidget(plus)
        row.addWidget(self.mode_pill)
        row.addWidget(self.model_pill, 0)
        row.addStretch(1)
        row.addWidget(self.send_btn)
        fl.addLayout(row)
        lay.addWidget(self.composer)
        self._set_mode("agent")
        return area

    # --- Composer menus ---

    def _build_quick_menu(self, m):
        m.clear()
        has_sel = bool(self._selection())
        section = None
        for sec, ic, label, prompt, needs in QUICK_ACTIONS:
            if sec != section:
                section = sec
                menu_section(m, sec if (sec != "On selection" or has_sel) else "On selection · select a face first")
            a = m.addAction(I.icon(ic, T["text2"], 14, hover=T["text"]), label)
            a.setEnabled(has_sel or not needs)
            a.triggered.connect(lambda _=False, p=prompt: self._prefill(p))

    def _build_mode_menu(self):
        m = self.mode_pill.menu()
        m.clear()
        g = QtGui.QActionGroup(m)
        for key, ic, label, hint in (("agent", "sparkle", "Agent", "edit the part directly"),
                                     ("plan", "plan", "Plan", "discuss without changing the part")):
            a = m.addAction(I.icon(ic, T["text2"], 14, hover=T["text"], on="check", on_color=T["text"]),
                            f"{label}\t{hint}")
            a.setCheckable(True)
            a.setChecked(key == self.mode)
            g.addAction(a)
            a.triggered.connect(lambda _=False, k=key: self._set_mode(k))

    def _set_mode(self, key):
        self.mode = key
        plan = key == "plan"
        self.mode_pill.set_value("plan" if plan else "sparkle", "Plan" if plan else "Agent",
                                 tip="Agent: edit directly. Plan: discuss and propose without changing the part.")
        set_prop(self.composer, "plan", plan)
        self.input.setPlaceholderText(PLACEHOLDER[key])
        self._build_mode_menu()

    def _model_options(self, prov, cached=False):
        """Provider [(label, value)]. cached=True never performs slow operations (menus)."""
        if cached and hasattr(prov, "cached_models"):
            return prov.cached_models()
        return prov.models()

    def _local_infos(self, prov):
        """Cached local models and capabilities (never access the network here)."""
        try:
            infos = prov.catalog() if hasattr(prov, "catalog") else []
        except Exception:
            infos = []
        ranked = []
        try:
            import chatcad_llm as L
            ranked = L.rank_models(infos)
        except Exception:
            pass
        names = {i["name"] for i in ranked}
        return ranked + sorted((i for i in infos if i.get("name") not in names), key=lambda i: i.get("name", ""))

    def _build_model_menu(self):
        m = self.model_pill.menu()
        m.clear()
        g = QtGui.QActionGroup(m)
        cur = (self.runner.prov.key, self._model_value())

        def add(prov, value, text, ic, hint="", enabled=True, tip=""):
            a = m.addAction(I.icon(ic, T["text2"], 14, hover=T["text"], on="check", on_color=T["text"]),
                            text + (f"\t{hint}" if hint else ""))
            a.setCheckable(True)
            a.setEnabled(enabled)
            if tip:
                a.setToolTip(tip)
            g.addAction(a)
            a.setChecked((prov.key, value) == cur)
            a.triggered.connect(lambda _=False, p=prov, v=value: self._choose_model(p, v))
            return a

        local = [p for p in PROVIDERS if _is_local(p)]
        if local:
            menu_section(m, "On your computer · offline")
            for p in local:
                infos = self._local_infos(p)
                if not any(md.get("tools") for md in infos):
                    # Keep local AI selectable without a usable model: the banner explains what to do.
                    try:
                        ollama = p.settings()["backend"] == "ollama"
                    except Exception:
                        ollama = True
                    add(p, "", f"{p.name} · connect to {'Ollama' if ollama else 'server'}", "cpu",
                        "no models with tool support" if infos else "no models found",
                        tip="Select to see how to start the server or install a model.")
                for md in infos:
                    tools = bool(md.get("tools"))
                    hint = " · ".join(filter(None, [
                        "tools" if tools else "no tools",
                        "vision" if md.get("vision") else "",
                        f'{md["ctx"] // 1000}k' if md.get("ctx") else ""]))
                    # The local agent always sends tools: models without tool support cannot work even in Plan mode.
                    add(p, md["name"], md["name"], "cpu", hint, tools,
                        "" if tools else "This model does not support tools; Chat CAD requires them.")
        menu_section(m, "In the cloud · account required")
        for p in (p for p in PROVIDERS if not _is_local(p)):
            ok = self._exe(p) is not None
            # Docker setup must be reachable before native Codex discovery succeeds.
            setup = p.key == 'codex' and not ok
            hint = 'setup required' if setup else ('' if ok else 'not installed')
            tip = ('Select Codex, then open Settings → System diagnostics to choose Native or Docker.'
                   if setup else '')
            for label, value in self._model_options(p, cached=True):
                add(p, value, f"{p.name} · {label}", "cloud", hint, ok or setup, tip)
        m.addSeparator()
        m.addAction(I.icon("refresh", T["text2"], 14, hover=T["text"]),
                    "Refresh model list").triggered.connect(self._refresh_local_models)

    def _exe(self, prov):
        """Cache prov.exe() (which + WinGet glob each take ~50 ms whenever the menu opens)."""
        if prov.key not in self._exe_cache:
            self._exe_cache[prov.key] = prov.exe()
        return self._exe_cache[prov.key]

    def _choose_model(self, prov, value):
        if prov is not self.runner.prov:
            App.ParamGet(PREFS).SetString("Model_" + prov.key, value or "")
            self._apply_provider(prov.key)
        self._model = value or ""
        App.ParamGet(PREFS).SetString("Model_" + prov.key, self._model)
        self.runner.prewarm(self._model)
        self._update_model_pill()
        self._set_busy(self.runner.busy())
        self._refresh_attachments()

    def _model_value(self):
        return self._model

    def _model_title(self):
        if _is_local(self.runner.prov):
            return self._model or "no model"
        return self._labels.get(self._model) or self._model or "Default"

    def _update_model_pill(self):
        prov, local = self.runner.prov, _is_local(self.runner.prov)
        label = self._model_title()
        narrow = self.width() < NARROW
        text = label if (narrow or local) else f"{prov.name} · {label}"
        self.model_pill.set_value("cpu" if local else "cloud", text,
                                  T["brand"] if local else None, max_chars=18 if narrow else 26,
                                  tip=f"{prov.name}{' (on your computer)' if local else ''} · {label}\n"
                                      "Click to change AI provider or model")

    def _local_info(self):
        prov = self.runner.prov
        if not _is_local(prov) or not self._model:
            return None
        try:
            return prov.info(self._model)
        except Exception:
            return None

    def _sync_send(self):
        busy = self._busy_state
        self.send_btn.set_busy(busy)
        self.send_btn.setEnabled(busy or bool(self.input.toPlainText().strip() or self._attachments))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        narrow = self.width() < NARROW
        self.mode_pill.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly if narrow
                                          else QtCore.Qt.ToolButtonTextBesideIcon)
        self._update_model_pill()
        self._sync_gear()
        self._set_busy(getattr(self, "_busy_state", False))
        max_w = self._bubble_max()
        for b in self._bubbles:
            b.fit(max_w)

    def _sync_gear(self):
        # Settings remain available for every provider; narrow panels use the More options menu.
        self.title.gear_btn.setVisible(self.width() >= NARROW)

    # --- Actions ---

    def _prefill(self, text):
        self.input.setPlainText(text)
        self.input.setFocus()
        self.input.moveCursor(QtGui.QTextCursor.End)

    def _recheck(self):
        self._exe_cache.clear()                 # The user may have just installed the CLI.
        self._online = None
        self._set_busy(self.runner.busy())
        self.auth.run(self.runner.prov)

    def _refresh_local_models(self):
        self._exe_cache.clear()
        local = next((p for p in PROVIDERS if _is_local(p)), None)
        if local is None:
            return
        if self.runner.prov is local:
            self._recheck()
            return
        from chatcad_local import Catalog                 # Asynchronous; leave the current status alone.
        if self._local_catalog is None or self._local_catalog.prov is not local:
            self._local_catalog = Catalog(local, self)
            self._local_catalog.ready.connect(self._on_local_catalog)
        self._local_catalog.refresh()

    def _on_local_catalog(self, ok, msg):
        if _is_local(self.runner.prov):         # Switched to local AI mid-request: its banner handles this.
            return
        if ok:
            self.banner.show_message("info", "Local models refreshed", html.escape(msg), recheck=False)
            QtCore.QTimer.singleShot(4000, self, lambda: self.banner.kind == "info" and self.banner.hide())
        else:
            self.banner.show_message("warn", "Could not refresh local models",
                                     self._local_problem(msg)[1], recheck=False)

    def _log_path(self):
        try:
            return os.path.join(App.getUserAppDataDir(), "chatcad_last.log")
        except Exception:
            return ""

    def _open_log(self):
        path = self._log_path()
        if path and os.path.exists(path):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

    def _open_attachments_dir(self):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(attachments_dir()))

    # --- Attachments ---

    def _attach_qimage(self, img, tag):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(attachments_dir(), f"{stamp}-{tag}.png")
        n = 1
        while os.path.exists(path):
            path = os.path.join(attachments_dir(), f"{stamp}-{tag}-{n}.png")
            n += 1
        if img.isNull() or not img.save(path, "PNG"):    # Without a file, there must be no phantom attachment.
            self._notice("Could not save the image to the attachments folder.")
            return
        self._add_attachment(path)

    def _notice(self, msg):
        self.vision_warn.setText(msg)
        self.vision_warn.show()

    def _attach_files(self, paths):
        for p in paths:
            if p and os.path.isfile(p) and p.lower().endswith(IMG_EXT):
                self._add_attachment(os.path.normpath(p))

    def _add_attachment(self, path):
        if path not in self._attachments:
            self._attachments.append(path)
            self._refresh_attachments()

    def _refresh_attachments(self):
        while self.attach_row.count() > 1:
            w = self.attach_row.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        for path in self._attachments:
            t = AttachThumb(path)
            t.removed.connect(self._remove_attachment)
            t.opened.connect(self._edit_attachment)
            self.attach_row.insertWidget(self.attach_row.count() - 1, t)
        self.attach_box.setVisible(bool(self._attachments))
        warn = ""
        info = self._local_info()
        if self._attachments and info is not None and not info.get("vision"):
            try:
                bridge = self.runner.prov.vision_model(self._model)
            except Exception:
                bridge = None
            if not bridge:
                warn = (f"{self._model} cannot see images and no vision model is installed — "
                        "use a cloud model or describe the image in text.")
        self.vision_warn.setText(warn)
        self.vision_warn.setVisible(bool(warn))
        self._sync_send()

    def _remove_attachment(self, path):
        if path in self._attachments:
            self._attachments.remove(path)
        self._refresh_attachments()

    def _sketch(self, image, title):
        if image is None or image.isNull():     # Deleted file, unsupported format or failed capture.
            self._notice("Could not open the image for drawing (the file is missing or the format "
                         "is unsupported).")
            return None
        dlg = SketchDialog(image, title, Gui.getMainWindow())
        try:                                    # Child of the main window: otherwise it survives until FreeCAD exits.
            return dlg.image() if dlg.exec() == QtWidgets.QDialog.Accepted else None
        finally:
            dlg.deleteLater()

    def _edit_attachment(self, path):
        img = self._sketch(QtGui.QImage(path), "Annotate image")
        if img is not None and path in self._attachments:
            i = self._attachments.index(path)
            new = os.path.join(attachments_dir(), time.strftime("%Y%m%d-%H%M%S-rabisco.png"))
            if not img.save(new, "PNG"):
                self._notice("Could not save the image to the attachments folder.")
                return
            self._attachments[i] = new
            self._refresh_attachments()

    def _draw_on_view(self):
        doc = Gui.ActiveDocument
        view = doc.ActiveView if doc else None
        if view is None or not hasattr(view, "saveImage"):
            self._draw_blank()
            return
        tmp = os.path.join(attachments_dir(), "_vista.png")
        try:
            w, h = view.getSize()
        except Exception:
            w, h = 1200, 900
        scale = min(1.5, 1600.0 / max(w, h, 1))
        view.saveImage(tmp, int(w * scale), int(h * scale), "Current")
        img = self._sketch(QtGui.QImage(tmp), "Draw on the view")
        if img is not None:
            self._attach_qimage(img, "vista")

    def _draw_blank(self):
        img = self._sketch(blank_sheet(), "Blank drawing sheet")
        if img is not None:
            self._attach_qimage(img, "croqui")

    def _pick_files(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "Attach images", os.path.expanduser("~"),
            "Images (*.png *.jpg *.jpeg *.webp *.gif *.bmp)")
        self._attach_files(paths)

    def _paste_clipboard(self):
        md = QtWidgets.QApplication.clipboard().mimeData()
        img = QtGui.QImage(md.imageData()) if md is not None and md.hasImage() else QtGui.QImage()
        if not img.isNull():                    # "Paste screenshot" button: use the image even if text is also present (Office).
            self._attach_qimage(img, "colado")
        elif md is not None and md.hasUrls():
            self.input.insertFromMimeData(md)
        else:
            self._notice("There is no image on the clipboard. Take a screenshot "
                         "and try again.")

    # --- Conversation ---

    def new_chat(self):
        # Stop the current turn here; output arriving before the next send is stale.
        # send() resets _stopping.
        self._stopping = True
        self._send_when_idle = False
        self.runner.reset()
        while self.chat.count() > 1:
            item = self.chat.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self._answer = self._group = self._thumb = self._think = None
        self._answers, self._bubbles = [], []
        self._turns = 0
        self.stack.setCurrentIndex(0)
        self._set_busy(False)

    def _send_or_stop(self):
        # Use the UI state: once the answer is ready and the CLI is exiting, the button already says
        # "Send", so queue the click (send()); never stop a completed turn.
        if self._busy_state:
            if self._stopping:                  # Second click / repeated Esc: already stopped.
                return
            self._stopping = True
            self.runner.stop()
            self._flush()
            if self._group is not None:
                self._think = None
                self._group.close_group(interrupted=True)
                self._group = None
            self._add(TurnFooter(f"Interrupted · {fmt_secs(time.time() - self._turn_started)}", ok=False),
                      space=6)
            self._set_busy(False)
        else:
            self.send()

    def _bubble_max(self):
        return max(160, int((self.width() - 32 - 10) * 0.85))     # Conversation margins + scrolling.

    def send(self):
        text = self.input.toPlainText().strip()
        images = [p for p in self._attachments if os.path.isfile(p)]
        if not text and not images:
            return
        if self.runner.busy():
            if not self._busy_state:            # Answer ready, CLI still exiting: send when it exits.
                self._send_when_idle = True
                self.title.set_status("busy", "sending when the previous process exits…")
            return
        self._send_when_idle = False
        if not text:
            text = "Look at the attached image and make the changes marked on it."
        self.input.clear()
        self._attachments = []
        self._refresh_attachments()
        self._dispatch(text, images)

    def _dispatch(self, text, images):
        """Send a prepared request (from the input or "Try again"); leave the draft unchanged."""
        self._last_request = (text, list(images))
        self.stack.setCurrentIndex(1)

        tags = [self._selection_label()] if (self._use_selection and self._selection()) else []
        bubble = UserBubble(text, tags, [QtGui.QPixmap(p) for p in images], self._bubble_max())
        self._bubbles.append(bubble)
        self._stick = True
        self._add(bubble, space=16 if self._turns else 0, align=QtCore.Qt.AlignRight)
        self._add(TurnHeader(self._turn_meta(), plan=self.mode == "plan"), space=10)
        self._turns += 1
        self._answer = self._group = self._thumb = self._think = None
        self._answers = []

        context = "" if _is_local(self.runner.prov) else self._context_text()
        self._stopping = False
        prompt = f"{context}\n\n{text}" if context else text
        doc = App.ActiveDocument
        cwd = os.path.dirname(doc.FileName) if doc and doc.FileName else os.path.expanduser("~")
        self._turn_started = time.time()
        self._stats_mark = len(self.runner.turn_stats())
        self.runner.send(prompt, model=self._model, plan=self.mode == "plan", cwd=cwd, images=images,
                         use_selection=self._use_selection)        # Local AI builds its own context.
        self._set_busy(self.runner.busy())

    def _retry(self, request):
        """Resend the failed request (stored in the callout), leaving the draft and attachments unchanged."""
        if not request or self._busy_state:
            return
        text, images = request
        images = [p for p in images if os.path.isfile(p)]
        if self.runner.busy():                  # Answer ready, CLI still exiting: queue the request.
            self._send_when_idle = (text, images)
            self.title.set_status("busy", "sending when the previous process exits…")
            return
        self._send_when_idle = False
        self._dispatch(text, images)

    def _turn_meta(self):
        return f"{self.runner.prov.name} · {self._model_title()}"

    def _set_busy(self, busy):
        prov, local = self.runner.prov, _is_local(self.runner.prov)
        if busy:
            state, word = "busy", "working…"
        elif self._online is None:
            state, word = "idle", "checking…"
        elif not self._online:
            state, word = "off", "offline" if local else "disconnected"
        else:
            state, word = "ok", "ready"
        tip = self._auth_msg if (self._auth_msg and not busy) else None
        full = f"{prov.name} · {self._model_title()} · {word}"
        short = f"{word} · {self._model_title()}"            # Narrow panel: show status first so it remains visible.
        self.title.set_status(state, short if self.width() < NARROW else full, tip or full)
        self._busy_state = bool(busy)
        self._sync_send()

    def _on_idle(self):
        """The CLI process exited after the answer: restore Send and dispatch any queued request."""
        self._set_busy(self.runner.busy())
        if self._send_when_idle and not self.runner.busy():
            queued, self._send_when_idle = self._send_when_idle, False
            if isinstance(queued, tuple):       # Queued "Try again": the stored request.
                self._retry(queued)
            else:
                self.send()

    # --- FreeCAD selection ---

    def _selection(self):
        try:
            return Gui.Selection.getSelectionEx("", 0)
        except Exception:
            return []

    def _selection_text(self, sel=None):
        parts = []
        for s in (sel if sel is not None else self._selection()):
            subs = [n.split(".")[-1] for n in s.SubElementNames if n]
            label = s.Object.Label
            parts.append(f"{label} › {', '.join(subs[:3])}" if subs else label)
        txt = " · ".join(parts)
        return txt if len(txt) <= 44 else txt[:43] + "…"

    def _selection_label(self):
        return self._selection_text()

    def _refresh_selection(self):
        sel = self._selection()
        if not sel:
            self.sel_chip.hide()
            self._use_selection = True
            return
        self.sel_chip.set_selection(self._selection_text(sel), self._use_selection)
        self.sel_chip.show()

    def _toggle_selection(self):
        self._use_selection = not self._use_selection
        self._refresh_selection()

    def _context_text(self):
        doc = App.ActiveDocument
        lines = []
        if doc:
            lines.append(f"Active document: {doc.Name}" + (f" ({doc.FileName})" if doc.FileName else " (unsaved)"))
        sel = self._selection() if self._use_selection else []
        if sel:
            lines.append("Selection context (what the user clicked in FreeCAD):")
            for s in sel:
                subs = [n for n in s.SubElementNames if n] or ["(whole object)"]
                pts = [f"({p.x:.2f}, {p.y:.2f}, {p.z:.2f})" for p in s.PickedPoints]
                line = f"- object {s.ObjectName} (\"{s.Object.Label}\"), elements: {', '.join(subs)}"
                if pts:
                    line += f"; picked points: {', '.join(pts)}"
                lines.append(line)
        return "\n".join(lines)

    # --- Messages ---

    def _add(self, w, space=0, align=None):
        if space:
            self.chat.insertSpacing(self.chat.count() - 1, space)
        if align is not None:
            self.chat.insertWidget(self.chat.count() - 1, w, 0, align)
        else:
            self.chat.insertWidget(self.chat.count() - 1, w)
        return w

    def _ensure_group(self):
        if self._group is None:
            self._flush()
            self._answer = None
            self._group = self._add(StepsGroup(), space=6)
            self._thumb = None
        return self._group

    def _close_group(self):
        if self._group is not None:
            self._end_thinking()
            self._group.close_group()
            self._group = None

    def _flush(self):
        if self._answer is not None:
            self._answer.render()

    def _on_thinking(self, chunk):
        if self._stopping:
            return
        if self._think is None:
            self._think = self._ensure_group().add(f"__think{time.time()}", "bulb", "Reasoning",
                                                   "The model's reasoning before acting", kind="thinking")
        self._think.append_detail(chunk)

    def _end_thinking(self):
        if self._think is not None:
            if self._think.state == "run":
                self._think.finish(title=f"Thought for {fmt_secs(time.time() - self._think.t0)}")
            self._think = None

    def _on_break(self):
        self._flush()
        self._answer = None

    def _on_text(self, chunk):
        if self._stopping or not chunk:
            return
        self._close_group()                            # Keep chronological order: text closes the group.
        if self._answer is None:
            self._answer = self._add(AnswerView(), space=6)
            self._answers.append(self._answer)
        self._answer.add_text(chunk)

    def _on_tool(self, tool_id, name, inp):
        if self._stopping or name.split("__")[-1] in HIDDEN_TOOLS:
            return
        self._end_thinking()
        ic, title, tip, hint, detail = describe_tool(name, inp)
        short = name.split("__")[-1]
        kind = "thinking" if short == "thinking" else "tool"
        row = self._ensure_group().add(tool_id, ic, title, tip, hint, detail, kind)
        if short == "thinking":
            row.setToolTip("The model is thinking before responding")

    def _on_tool_done(self, tool_id, error, images, output=""):
        if self._stopping:
            return
        if self._group is not None:
            row = self._group.rows.get(tool_id)
            title = None
            if row is not None and row.kind == "thinking" and not error:
                title = f"Thought for {fmt_secs(time.time() - row.t0)}"
            self._group.finish_step(tool_id, error, output, title)
        if images:                                     # One thumbnail per group, updated in place.
            if self._thumb is None:
                self._thumb = self._add(ImageThumb(images[-1]), space=6)
            else:
                self._thumb.set_image(images[-1])

    def _turn_stats(self):
        stats = self.runner.turn_stats()[self._stats_mark:]
        tok = sum(int((s[1] or {}).get("output_tokens") or 0) for s in stats)
        secs = sum(float((s[1] or {}).get("output_s") or 0) for s in stats)
        last = stats[-1][1] if stats else {}
        used = int(last.get("prompt_tokens") or 0) + int(last.get("output_tokens") or 0)
        return (tok / secs if tok and secs > 0 else None), used

    def _on_finished(self, result):
        if self._stopping:              # Turn stopped: "Interrupted" is already displayed; further output until the
            self._set_busy(self.runner.busy())          # next send is stale output from the killed process.
            return
        self._flush()
        self._close_group()
        self._set_busy(False)
        secs = time.time() - self._turn_started
        if result.get("is_error"):
            msg = (result.get("result") or "").strip() or \
                f"{self.runner.prov.name} failed without details. See the last request log."
            self._error_callout(msg)
            if "login" in msg.lower():
                self.auth.run(self.runner.prov)
            return
        md = "\n\n".join(a.source_md for a in self._answers if a.source_md.strip())
        tok_s, used = self._turn_stats()
        extra = (" · " + f"{tok_s:.1f}" + " tok/s") if tok_s else ""
        doc = App.ActiveDocument
        has_params = False
        try:
            has_params = bool(doc and doc.getObject("Parametros"))
        except Exception:
            pass
        self._add(TurnFooter(f"Completed in {fmt_secs(secs)} · {self._model_title()}{extra}",
                             on_copy=(lambda: QtWidgets.QApplication.clipboard().setText(md)) if md else None,
                             on_params=self._open_params if has_params else None), space=8)
        if _is_local(self.runner.prov) and used:
            try:
                ctx = int(self.runner.prov.settings().get("num_ctx") or 0)
            except Exception:
                ctx = 0
            if ctx and used >= 0.8 * ctx:
                self._add(Callout("info", "Long conversation — start a new one to help the local model stay on track.",
                                  [("New conversation", self.new_chat)]), space=8)
        try:
            if doc:
                doc.recompute()
                Gui.updateGui()
        except Exception:
            pass

    def _open_params(self):
        try:
            Gui.ActiveDocument.setEdit("Parametros")
        except Exception:
            pass

    def _error_callout(self, msg):
        # Each callout stores its failed request: "Try again" on an older callout must not send the latest request.
        actions = [("Try again", lambda _=False, r=self._last_request: self._retry(r))]
        if not _is_local(self.runner.prov) and os.path.exists(self._log_path()):
            actions.append(("View log", self._open_log))
        self._add(Callout("error", msg, actions), space=8)

    def _on_failed(self, msg):
        if self._stopping:
            self._set_busy(self.runner.busy())
            return
        self._flush()
        self._close_group()
        self._set_busy(False)
        if self.stack.currentIndex() != 1:
            self.stack.setCurrentIndex(1)
        self._error_callout(msg)
        if _is_local(self.runner.prov):
            self.auth.run(self.runner.prov)

    # --- Provider connection ---

    def _on_auth(self, ok, msg):
        prov = self.runner.prov
        self._exe_cache.pop(prov.key, None)  # Host discovery may have completed in the auth worker.
        local = _is_local(prov)
        if local or (ok and hasattr(prov, "fetch_models")):
            self._fill_models(prov)
        self._online = bool(ok)
        self._auth_msg = msg or ""
        if ok:
            self.banner.hide()
            if local:
                self.runner.prewarm(self._model)
        elif local:
            title, body = self._local_problem(msg)
            self.banner.show_message("warn", title, body, prov.connect_label)
        else:
            self.banner.show_message("warn", f"{prov.name} is unavailable",
                                     html.escape(msg or "Connection check failed.") + " " +
                                     html.escape("Open System diagnostics to test the executable and permissions. "
                                                 f"For login issues, click Connect. {prov.login_hint} Then click Check again."),
                                     getattr(prov, "login_label", "Connect"))
        self._set_busy(self.runner.busy())

    def _local_problem(self, msg):
        """(title, html) for the local AI banner; technical errors appear in the status dot tooltip."""
        local = next((p for p in PROVIDERS if _is_local(p)), None)
        try:
            ollama = local.settings()["backend"] == "ollama"
        except Exception:
            ollama = True
        if "did not respond" in (msg or ""):
            if ollama:
                private = local is not None and _local_host(local) is None
                return ("Ollama is not responding",
                        "Open the Ollama app or run <code>ollama serve</code>."
                        + (" Nothing leaves this computer." if private else ""))
            return ("The local AI server is not responding",
                    "Start the server (LM Studio, llama.cpp…) and check the address in Configure.")
        return "Local AI is not ready", html.escape(msg or "")

    def _open_settings(self):
        prov = self.runner.prov if _is_local(self.runner.prov) else next(
            (p for p in PROVIDERS if _is_local(p)), None)
        if prov is None:
            from chatcad_diagnostics import DiagnosticsDialog
            dlg = DiagnosticsDialog(Gui.getMainWindow())
        else:
            from chatcad_settings import LocalSettingsDialog
            dlg = LocalSettingsDialog(prov, Gui.getMainWindow())
        dlg.diagnostics.set_provider(self.runner.prov.key)
        if not _is_local(self.runner.prov) and hasattr(dlg, 'tabs'):
            dlg.tabs.setCurrentIndex(1)
        try:
            accepted = dlg.exec() == QtWidgets.QDialog.Accepted
        finally:
            dlg.deleteLater()
        if accepted:
            if self._busy_state:
                self._send_or_stop()
            self._exe_cache.clear()
            Platform.reload_preferences()
            AntigravityProvider.invalidate_models()
            self._sync_footnote()        # The address may now refer to a different computer (or to this one again).
            self.new_chat()              # Execution paths/scopes or server/model may have changed.
            self._recheck()

    def _open_login(self):
        prov = self.runner.prov
        if _is_local(prov):
            if prov.connect_label == "Configure":
                self._open_settings()
                return
            prov.start_server()          # Start Ollama and check again in a few seconds.
            for ms in (3000, 8000, 15000):
                QtCore.QTimer.singleShot(ms, lambda p=prov: self.auth.run(p) if self.runner.prov is p else None)
            self.banner.show_message("info", "Starting Ollama…",
                                     "I will check again in a few seconds."
                                     + (" Nothing leaves this computer." if _local_host(prov) is None else ""))
            return
        manual = Platform.service().execution(prov.key).manual_login()
        if manual:
            import shlex
            QtWidgets.QMessageBox.information(self, 'Codex Docker login',
                'Run this command in a host terminal, then click Check again:\n\n' + shlex.join(manual) +
                '\n\nAuthentication stays in the container-mounted Codex profile. '
                'Device login may need to be enabled for your account. See docs/docker-codex.md.')
            return
        cmd = prov.login_cmd()
        if not (cmd and cmd[0]):
            return
        self._login_process = launch_login(prov.key, cmd[1:], self)

    def _apply_provider(self, key, initial=False):
        prov = provider(key)
        if not initial and prov is self.runner.prov:
            return
        if not initial:
            self.new_chat()
        self.runner.set_provider(prov)
        App.ParamGet(PREFS).SetString("Provider", prov.key)
        self._sync_gear()
        self._sync_footnote()
        self._fill_models(prov)
        self._online, self._auth_msg = None, ""
        self.banner.hide()
        self._set_busy(False)
        self._refresh_attachments()
        self.auth.run(prov)

    def _sync_footnote(self):
        prov = self.runner.prov
        if not _is_local(prov):
            text = "Enter sends · Shift+Enter adds a line · Ctrl+V pastes a screenshot"
        else:
            host = _local_host(prov)
            text = ("Local model: nothing leaves this computer. It may be slower on a laptop." if host is None
                    else f"AI on {host}: requests, document data and images are sent to that server.")
        self.footnote.setText(text)

    def _fill_models(self, prov):
        fetch = getattr(prov, "fetch_models", None)     # Antigravity: "agy models" takes up to 20 s.
        if fetch is not None:
            fetch(self, lambda p=prov: self._fill_models(p) if self.runner.prov is p else None)
        opts = self._model_options(prov, cached=True)
        self._labels = {v: label for label, v in opts}        # Avoid reading files on every resize.
        values = [v for _l, v in opts]
        saved = App.ParamGet(PREFS).GetString("Model_" + prov.key, "")
        if saved in values:
            self._model = saved
        elif self._model in values and prov is self.runner.prov:
            pass
        else:
            self._model = values[0] if values else ""
        self._update_model_pill()


# ---------------------------------------------------------------------------

def autostart(attempt=1):
    """Called by InitGui when FreeCAD starts. Retry a few times if the main window is not ready;
    log any failures in chatcad_startup.log (never silently ignore them)."""
    import traceback
    log = os.path.join(App.getUserAppDataDir(), "chatcad_startup.log")
    try:
        mw = Gui.getMainWindow()
        if mw is None or not mw.isVisible():
            raise RuntimeError("the FreeCAD main window is not ready yet")
        install(mw)
        if mw.findChild(QtWidgets.QDockWidget, DOCK_NAME) is None:
            raise RuntimeError("the panel was not attached to the main window")
    except Exception as e:
        try:
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"attempt {attempt}: {e}\n{traceback.format_exc()}\n")
        except OSError:
            pass
        if attempt < 5:
            QtCore.QTimer.singleShot(2000 * attempt, lambda: autostart(attempt + 1))
        else:
            App.Console.PrintError(f"Chat CAD: failed to open the panel: {e} (details in {log})\n")


def install(mw=None):
    mw = mw or Gui.getMainWindow()
    old = mw.findChild(QtWidgets.QDockWidget, DOCK_NAME)
    if old:
        return old
    TH.tokens()
    dock = QtWidgets.QDockWidget("Chat CAD", mw)            # windowTitle also labels the item in View > Panels.
    dock.setObjectName(DOCK_NAME)
    dock.setFeatures(QtWidgets.QDockWidget.DockWidgetClosable | QtWidgets.QDockWidget.DockWidgetMovable
                     | QtWidgets.QDockWidget.DockWidgetFloatable)
    dock.setStyleSheet(TH.load_qss())                       # One stylesheet: title bar + panel + menus + tooltips.
    dock.setFont(TH.ui_font(13))
    panel = ChatPanel(dock)
    dock.setWidget(panel)
    title = panel.title
    if App.ParamGet(PREFS).GetBool("NativeTitleBar", False):   # Fallback if FreeCAD Overlay conflicts.
        title.set_native(True)
        panel.layout().insertWidget(0, title)
    else:
        title.bind(dock)
        dock.setTitleBarWidget(title)

        def keep(*_):
            if dock.titleBarWidget() is not title:
                dock.setTitleBarWidget(title)
        dock.topLevelChanged.connect(keep)
        dock.dockLocationChanged.connect(keep)
        QtCore.QTimer.singleShot(0, keep)
        QtCore.QTimer.singleShot(2000, keep)
    dock.setMinimumWidth(300)
    mw.addDockWidget(QtCore.Qt.LeftDockWidgetArea, dock)
    others = [d for d in mw.findChildren(QtWidgets.QDockWidget)
              if d is not dock and mw.dockWidgetArea(d) == QtCore.Qt.LeftDockWidgetArea and d.isVisible()]
    if others:
        mw.splitDockWidget(dock, others[0], QtCore.Qt.Horizontal)
    mw.resizeDocks([dock], [360], QtCore.Qt.Horizontal)
    toggle = dock.toggleViewAction()
    toggle.setText("Chat CAD")
    toggle.setShortcut(QtGui.QKeySequence("Ctrl+Shift+Space"))
    toggle.triggered.connect(lambda on: on and QtCore.QTimer.singleShot(0, panel.input.setFocus))
    mw.addAction(toggle)
    dock.show()
    return dock
