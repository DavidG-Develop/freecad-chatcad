# Modified 2026-11-30: centralized platform/process/MCP support; English-first translation and compatibility updates; original project by Vittuu.
# Modified 2026-11-30: Codex execution environments, invocation resources and asynchronous container catalogs.
# Modified 2026-11-30: per-turn bundled Codex MCP bridge and built-in tool instructions.
# Modified 2026-12-01: use English spreadsheet labels in generated models and explanations.
"""Run CLI agents (Claude Code, Codex, Antigravity) headlessly and translate their
events into shared Qt signals for the panel."""

import base64
import json
import os
import shutil
from pathlib import Path

import chatcad_platform as Platform
from chatcad_process import ManagedProcess
from chatcad_process import BackgroundTask

try:
    from PySide import QtCore                       # FreeCAD shim
except ImportError:                                 # Offscreen tests outside FreeCAD
    from PySide6 import QtCore

ADDON_DIR = os.path.dirname(os.path.abspath(__file__))

SYSTEM_PROMPT = """You are the modeling agent for Chat CAD, a panel inside FreeCAD.
Always respond in English, briefly and directly: the user is new to CAD.

Tools: use only tools from the "freecad" MCP server (execute_code, get_view, get_objects...).
Do not use a terminal or edit files externally. FreeCAD is already open; the active document is
what the user is viewing.

Document: work ONLY on the active document (App.ActiveDocument, the "Active document" in the context).
- Never read, modify, close or save other open documents, even if they appear in
  list_documents; do not switch the active document.
- Do not create a new document if one is already active, unless the user asks.
- Do not save the document to a new path (saveAs, another folder, Documents...) unless the user asks.
  If the document has no file yet, leave it unsaved and tell the user they can save it whenever they like.

Modeling rules:
- ALWAYS model parametrically. Put every important dimension in a spreadsheet labeled "Parameters"
  (columns Parameter / Value / Description, with aliases in column B). When creating it, use
  internal Name "Parametros" and set Label to "Parameters". Use expressions (setExpression)
  referencing Parametros.<alias>. Use English parameter names without accents.
  Preserve existing spreadsheet names and aliases when editing a document.
- Use English labels for new objects and English descriptions. In user-facing explanations and
  step comments, call the spreadsheet "Parameters"; reserve its internal name for Python and expressions.
- Before modifying a saved document, save a backup copy alongside it:
  <name>.antes-<action>.FCStd (use shutil.copy on the saved file).
- After each change: recompute, check for objects with errors, verify that the final shape
  is a single valid solid (Shape.isValid(), len(Solids)==1), save the document (only if it already
  has a file; never to a new path) and check the result with get_view.
- Exploratory code (read/inspect only) must handle errors: wrap it in try/except
  and print the error instead of raising an exception (each exception opens an error dialog
  in front of the user). Read spreadsheet cells with sheet.getContents("B5") / sheet.getAlias("B5"),
  which return empty strings; NEVER use sheet.get() on a cell that might be empty.
- Hide auxiliary objects (cutting tools, etc.); only the final part should remain visible.
- Consider 3D printing: walls >= 1.2 mm, avoid thin slivers, warn about large overhangs.
- If a message includes "Selection context", it describes what the user clicked in FreeCAD: apply the
  action exactly there.
- Start EVERY execute_code with a short English comment describing what the step does
  (e.g. "# Create the Parameters spreadsheet"). The panel uses that line as the step title.

When finished, briefly explain what changed and which parameter the user can adjust.
"""

PLAN_NOTE = ("[Plan mode] Do not modify the part or document. Read only what you need, "
             "explain and propose the steps; wait for the user to ask you to execute them.\n\n")

CODEX_BRIDGE_NOTE = ("\nChat CAD provides this freecad MCP server itself. No other FreeCAD MCP addon is needed. "
    "execute_code/run_python execute in the active turn document with doc, App, Gui, Part, Vector, "
    "Placement, Rotation, math and the param/liga/arestas/arredonda helpers available. Variables persist "
    "between calls in this conversation. get_document/get_objects/get_document_info inspect that document; "
    "get_view/view_screenshot return PNG images. set_parameter edits spreadsheet parameters. "
    "Execute calls sequentially. Transactions, backups, recompute and validation are handled by Chat CAD; "
    "do not duplicate backups or saveAs. Plan mode disables Python execution and document mutation at the server.\n")


def find_uvx():
    candidate = Platform.service().discover("uvx")
    return candidate.path if candidate else None


def mcp_server_cmd(provider_tool="claude"):
    """Build the existing stdio MCP server command in the provider's execution namespace."""
    return Platform.service().mcp_command(provider_tool)


def clean_path(path):
    """Compatibility entry point; sanitize a child environment, never FreeCAD's environment."""
    return Platform.external_environment(Platform.service().info, {"PATH": path}).get("PATH", "")


def _mime(path):
    ext = os.path.splitext(path)[1].lower()
    return {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
            ".webp": "image/webp"}.get(ext, "image/png")


def attachments_dir():
    import FreeCAD
    path = os.path.join(FreeCAD.getUserAppDataDir(), "chatcad_anexos")
    os.makedirs(path, exist_ok=True)
    return path


def _comma_free(path):
    """Return an image path without commas (Codex -i splits on commas): copy to the
    attachments or temporary folder with a clean name. Return the original path on failure."""
    if "," not in path:
        return path
    import tempfile
    import time
    base = os.path.basename(path).replace(",", "_")
    for folder in (attachments_dir, tempfile.gettempdir):
        try:
            folder = folder()
            if "," in folder:
                continue
            stamp, n = time.strftime("%Y%m%d-%H%M%S"), 0
            dest = os.path.join(folder, f"{stamp}-{base}")
            while os.path.exists(dest):          # Two images with the same name in the same second.
                n += 1
                dest = os.path.join(folder, f"{stamp}-{n}-{base}")
            shutil.copyfile(path, dest)
            return dest
        except Exception:
            continue
    return path


def _failed(content):
    """freecad-mcp returns failures as plain text ("Failed to execute code: ...")."""
    if isinstance(content, str):
        texts = [content]
    elif isinstance(content, list):
        texts = [c.get("text", "") for c in content if isinstance(c, dict)]
    else:
        return False
    return any(t.lstrip().startswith(("Failed to", "Error executing")) for t in texts)


def _text_of(content, limit=4000):
    """Text from a tool result (string, MCP block list or dict), for the step details
    in the panel."""
    if content is None:
        return ""
    if isinstance(content, str):
        out = content
    elif isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict):
                if c.get("type") == "image":
                    parts.append("[image]")
                elif c.get("text") is not None:
                    parts.append(str(c.get("text")))
            elif isinstance(c, str):
                parts.append(c)
        out = "\n".join(parts)
    elif isinstance(content, dict):
        if "content" in content:
            return _text_of(content.get("content"), limit)
        out = json.dumps(content, ensure_ascii=False, indent=1)
    else:
        out = str(content)
    out = out.strip()
    return out if len(out) <= limit else out[:limit - 1] + "…"


def _args_of(value):
    """Tool input as a dict (some CLIs send a JSON string)."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            j = json.loads(value)
            return j if isinstance(j, dict) else {"entrada": j}
        except ValueError:
            return {"entrada": value}
    return {}


def _images(content):
    """Extract images (bytes) from MCP tool result content."""
    out = []
    if not isinstance(content, list):
        return out
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "image":
            continue
        data = item.get("data") or item.get("source", {}).get("data")
        if data:
            try:
                out.append(base64.b64decode(data))
            except Exception:
                pass
    return out


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

class Provider:
    key = ""
    name = ""
    login_hint = ""

    def exe(self):
        raise NotImplementedError

    def models(self):
        """[(label, value)]; an empty value uses the CLI default."""
        return [("Default", "")]

    def cached_models(self):
        """Like models(), without slow operations (menus are built when opened)."""
        return self.models()

    def auth_args(self):
        """Arguments for a quick login status command (or None)."""
        return None

    def auth_ok(self, out):
        return True

    def login_cmd(self):
        return [self.exe()]

    def build(self, prompt, model, plan, session, first_turn, cwd, images=()):
        """Return (args, env_extra, stdin_text)."""
        raise NotImplementedError

    def handle(self, ev, sink):
        """Translate a JSON event into sink calls (see Runner)."""
        raise NotImplementedError


class ClaudeProvider(Provider):
    key = "claude"
    name = "Claude Code"
    login_hint = "In the terminal that opens, type /login and sign in with your Claude account."

    def exe(self):
        candidate = Platform.service().discover(self.key)
        return candidate.path if candidate else None

    def models(self):
        return [("Opus", "opus"), ("Sonnet", "sonnet"), ("Haiku", "haiku")]

    def auth_args(self):
        return ["auth", "status"]

    def auth_ok(self, out):
        try:
            return bool(json.loads(out).get("loggedIn"))
        except ValueError:
            return False

    def _mcp_config(self):
        return Platform.service().write_mcp_config(self.key)

    def build(self, prompt, model, plan, session, first_turn, cwd, images=()):
        args = ["-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                "--strict-mcp-config", "--mcp-config", self._mcp_config(),
                "--allowedTools", "mcp__freecad",
                # QProcess drops empty arguments, so --tools "" cannot be used.
                "--disallowedTools", "Bash,PowerShell,Edit,Write,NotebookEdit,WebFetch,WebSearch,Task",
                "--append-system-prompt", SYSTEM_PROMPT]
        if model:
            args += ["--model", model]
        if plan:
            args += ["--permission-mode", "plan"]
        if session:
            args += ["--resume", session]
        # Without this, -p starts before MCP connects and the model has no FreeCAD tools.
        stdin = prompt
        if images:
            content = [{"type": "text", "text": prompt}]
            for path in images:
                with open(path, "rb") as f:
                    data = base64.b64encode(f.read()).decode()
                content.append({"type": "image", "source": {
                    "type": "base64", "media_type": _mime(path), "data": data}})
            args += ["--input-format", "stream-json"]
            stdin = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
        return args, {"MCP_CONNECTION_NONBLOCKING": "false"}, stdin

    def handle(self, ev, sink):
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init":
            sink.session(ev.get("session_id"))
        elif kind == "stream_event":
            inner = ev.get("event", {})
            if inner.get("type") == "content_block_start" and \
                    inner.get("content_block", {}).get("type") == "text":
                sink.text_break()
            elif inner.get("type") == "content_block_delta":
                delta = inner.get("delta", {})
                if delta.get("type") == "text_delta":
                    sink.streamed = True
                    sink.text(delta.get("text", ""))
        elif kind == "assistant":
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    sink.tool_start(block.get("id", ""), block.get("name", ""), _args_of(block.get("input")))
                elif block.get("type") == "text" and not sink.streamed:
                    sink.text_break()
                    sink.text(block.get("text", ""))
        elif kind == "user":
            content = ev.get("message", {}).get("content", [])
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_result":
                    sink.tool_end(block.get("tool_use_id", ""),
                                  bool(block.get("is_error")) or _failed(block.get("content")),
                                  _images(block.get("content")), _text_of(block.get("content")))
        elif kind == "result":
            sink.session(ev.get("session_id"))
            sink.done(bool(ev.get("is_error")), ev.get("result") or "")


class CodexProvider(Provider):
    key = "codex"
    name = "Codex"
    login_hint = "In the terminal that opens, sign in with your ChatGPT account."

    def exe(self):
        candidate = Platform.service().execution(self.key).candidate()
        return candidate.path if candidate else None

    def models(self):
        out = [("Default", "")]
        try:
            execution = Platform.service().execution(self.key)
            data = execution.model_cache()
            if data is None:
                return out
            for m in data.get("models", [])[:6]:
                if m.get("slug") and "review" not in m["slug"]:
                    out.append((m.get("display_name") or m["slug"], m["slug"]))
            Platform.service().errors.pop("codex_models", None)
        except (OSError, ValueError, TypeError, AttributeError) as e:
            Platform.service().errors["codex_models"] = "Using the account default model: could not read the Codex model cache (" + str(e) + ")."
        return out

    def fetch_models(self, parent, done):
        execution = Platform.service().execution(self.key)
        if not execution.async_catalog or execution.models_loaded:
            return False
        old = getattr(self, '_model_task', None)
        if old:
            if getattr(old, 'execution', None) is execution:
                return True
            old.cancel()
            old.deleteLater()
        task = self._model_task = BackgroundTask(lambda: execution.refresh_models(task.cancelled), parent)
        task.execution = execution
        def destroyed(*_):
            if self._model_task is task:
                task.cancel()
                self._model_task = None
        parent.destroyed.connect(destroyed)
        def finished(_report):
            if self._model_task is not task:
                return
            self._model_task = None
            task.deleteLater()
            done()
        task.finished.connect(finished)
        task.start()
        return True

    def auth_args(self):
        return ["login", "status"]

    def auth_ok(self, out):
        return "logged in" in out.lower()

    def login_cmd(self):
        return [self.exe(), "login"]

    def build(self, prompt, model, plan, session, first_turn, cwd, images=(), mcp=None):
        execution = Platform.service().execution(self.key)
        cmd, mcp_args = mcp if mcp is not None else mcp_server_cmd(self.key)
        args = ["exec"]
        if session:
            args += ["resume"]
        # Put -i immediately after the subcommand: it accepts multiple values and would consume stdin's "-".
        # Use one "-i <path>" per image; Codex also splits each value on commas
        # (value_delimiter=','), so paths containing commas are copied to paths without them.
        for path in images:
            args += ["-i", execution.image_argument(path, _comma_free)]
        args += ["--json", "--skip-git-repo-check",
                 # FreeCAD MCP: always loaded, with tools visible and approved.
                 "--disable", "tool_search_always_defer_mcp_tools",
                 "-c", "mcp_servers.freecad.command=" + json.dumps(cmd),
                 "-c", "mcp_servers.freecad.args=" + json.dumps(mcp_args),
                 "-c", "mcp_servers.freecad.startup_timeout_sec=60",
                 "-c", "mcp_servers.freecad.tool_timeout_sec=300",
                 "-c", 'mcp_servers.freecad.default_tools_approval_mode="approve"',
                 "-c", "developer_instructions=" + json.dumps(SYSTEM_PROMPT + CODEX_BRIDGE_NOTE),
                 # Read-only sandbox on EVERY turn: "exec resume" does not accept -s; without this,
                 # the second turn onward would use the config (a "trusted" folder means workspace-write).
                 "-c", 'sandbox_mode="read-only"']
        if not session and cwd:
            args += ["-C", execution.working_directory(cwd)]
        if model:
            args += ["-m", model]
        if session:
            args += [session]
        args += ["-"]
        return args, {}, (PLAN_NOTE if plan else "") + prompt

    def handle(self, ev, sink):
        kind = ev.get("type")
        item = ev.get("item") or {}
        itype = item.get("type")
        if kind == "thread.started":
            sink.session(ev.get("thread_id"))
        elif kind == "item.started" and itype in ("mcp_tool_call", "command_execution"):
            name = item.get("tool") or "terminal"
            inp = _args_of(item.get("arguments")) if itype == "mcp_tool_call" else \
                ({"comando": item["command"]} if item.get("command") else {})
            sink.tool_start(item.get("id", ""), name, inp)
        elif kind == "item.completed":
            if itype == "agent_message":
                sink.text_break()
                sink.text(item.get("text", ""))
            elif itype in ("mcp_tool_call", "command_execution"):
                result = item.get("result") or {}
                content = result.get("content") if isinstance(result, dict) else None
                err = item.get("error")
                if err:
                    output = err.get("message", "") if isinstance(err, dict) else str(err)
                elif itype == "command_execution":
                    output = _text_of(item.get("aggregated_output"))
                else:
                    output = _text_of(content)
                sink.tool_end(item.get("id", ""), bool(err) or _failed(content), _images(content), output)
        elif kind == "turn.completed":
            sink.done(False, "")
        elif kind in ("turn.failed", "error"):
            err = ev.get("error") or {}
            msg = err.get("message") if isinstance(err, dict) else str(err)
            sink.done(True, msg or ev.get("message") or "Codex failed.")


class AntigravityProvider(Provider):
    key = "agy"
    name = "Antigravity"
    login_hint = "In the terminal that opens, sign in with your Google account."

    _models = None

    def exe(self):
        candidate = Platform.service().discover(self.key)
        return candidate.path if candidate else None

    _fetch = None                              # Running "agy models" QProcess.

    @classmethod
    def invalidate_models(cls):
        proc, cls._fetch = cls._fetch, None
        cls._models = None
        if proc is not None:
            proc.finished.connect(proc.deleteLater)
            proc.kill()

    @staticmethod
    def _parse_models(out):
        models = [("Default", "")]
        for line in out.splitlines():
            if "\t" in line:
                slug, label = line.split("\t", 1)
                models.append((label.strip(), slug.strip()))
        return models

    def models(self):
        """Never run a synchronous catalog lookup on the GUI thread; fetch_models fills this cache."""
        return self.cached_models()

    def cached_models(self):
        return AntigravityProvider._models or [("Default", "")]

    def fetch_models(self, parent, done):
        """List models without blocking the UI; call done() when the list arrives.
        Return False if there is nothing to fetch (list cached or CLI missing)."""
        if AntigravityProvider._models is not None:
            return False
        if AntigravityProvider._fetch is not None:
            return True
        exe = self.exe()
        if not exe:
            return False
        proc = ManagedProcess(parent, tool=self.key, timeout=20)
        AntigravityProvider._fetch = proc

        def finish(*_):
            if AntigravityProvider._fetch is not proc:
                return
            AntigravityProvider._fetch = None
            out = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
            if not out.strip():
                detail = proc.errorString() or bytes(proc.readAllStandardError()).decode("utf-8", "replace")
                Platform.service().errors["agy_models"] = "Using the account default model: " + (detail or "agy models returned no catalog.")
            AntigravityProvider._models = self._parse_models(out)
            proc.deleteLater()
            done()

        proc.finished.connect(finish)
        proc.errorOccurred.connect(lambda err: finish() if err == QtCore.QProcess.FailedToStart else None)
        QtCore.QTimer.singleShot(20000, proc, lambda: proc.kill()
                                 if proc.state() != QtCore.QProcess.NotRunning else None)
        proc.start(exe, ["models"])
        proc.closeWriteChannel()
        return True

    def build(self, prompt, model, plan, session, first_turn, cwd, images=()):
        text = (SYSTEM_PROMPT + "\n---\n\n" if first_turn else "") + (PLAN_NOTE if plan else "") + prompt
        candidate = Platform.service().discover(self.key)
        if images and candidate and candidate.scope == "host":
            images = [Platform.service().stage_for_host(path) for path in images]
        if images:
            text += ("\n\nImages attached by the user (open each with view_file before acting; "
                     "colored annotations mark where changes are needed):\n"
                     + "\n".join(f"- {p}" for p in images))
        args = ["-p", text, "--output-format", "stream-json"]
        for folder in sorted({os.path.dirname(p) for p in images}):
            args += ["--add-dir", folder]
        if model:
            args += ["--model", model]
        if plan:
            args += ["--mode", "plan"]
        if session:
            args += ["--conversation", session]
        return args, {}, None

    def handle(self, ev, sink):
        kind = ev.get("event")
        if kind == "init":
            sink.session(ev.get("conversation_id"))
        elif kind == "step_update":
            step = ev.get("step_update", {})
            # The ID also arrives here: a turn interrupted before "result" can still be resumed.
            sink.session(step.get("conversation_id"))
            idx = str(step.get("step_index"))
            stype = step.get("step_type")
            if stype == "agent_response":
                if sink.last_step != idx:
                    sink.last_step = idx
                    sink.text_break()
                if step.get("text_delta"):
                    sink.text(step["text_delta"])
            elif stype == "tool":
                info = step.get("tool_info") or {}
                params = info.get("parameters") or {}
                name = params.get("ToolName") or step.get("tool_name") or info.get("name") or "tool"
                if idx not in sink.tools_seen:
                    sink.tools_seen.add(idx)
                    sink.tool_start(idx, name, {k: v for k, v in params.items() if k != "ToolName"})
                if step.get("state") == "DONE":
                    out = _text_of(info.get("output"))
                    sink.tool_end(idx, _failed(out), [], out)
        elif kind == "result":
            res = ev.get("result", {})
            sink.session(res.get("conversation_id"))
            denied = res.get("denied_actions")
            failed = res.get("status") != "SUCCESS"
            msg = res.get("response") or ""
            if denied:
                msg = "Antigravity blocked an action because permission was not granted: " + \
                      ", ".join(d.get("display_name", "?") for d in denied)
            elif failed and not msg.strip():
                msg = self.error_message(res)
            sink.done(failed or bool(denied), msg)

    ERRORS_PT = {
        "there was a network issue connecting to the server, please try again.":
            "a network error occurred while connecting to the server. Try again.",
    }

    def error_message(self, res):
        """English message for a "result" without a response (never just "Something went wrong")."""
        err = res.get("error")
        if isinstance(err, dict):
            err = err.get("message") or err.get("detail") or json.dumps(err, ensure_ascii=False)
        err = str(err or "").strip()
        if not err:
            status = res.get("status") or "no status"
            return f"Antigravity failed ({status}) without a reason. See the log for the last request."
        return "Antigravity failed: " + self.ERRORS_PT.get(err.lower(), err)


PROVIDERS = [ClaudeProvider(), CodexProvider(), AntigravityProvider()]

try:  # Local AI (Ollama / OpenAI-compatible server), running inside FreeCAD.
    from chatcad_local import LocalProvider
    PROVIDERS.append(LocalProvider())
except Exception as _e:  # Never let it break the other providers.
    try:
        import FreeCAD
        FreeCAD.Console.PrintWarning(f"Chat CAD: local AI unavailable: {_e}\n")
    except Exception:
        pass


def provider(key):
    return next((p for p in PROVIDERS if p.key == key), PROVIDERS[0])


# ---------------------------------------------------------------------------
# Processes
# ---------------------------------------------------------------------------

class AuthCheck(QtCore.QObject):
    """Check that the selected CLI is installed and logged in, without blocking the UI."""

    finished = QtCore.Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.prov = None
        self.proc = None
        self._catalog = None
        self._gen = 0                  # Each run() is a generation; results from older generations are ignored.
        self._catalog_gen = -1

    def run(self, prov):
        self._gen += 1
        gen = self._gen
        self.prov = prov
        self._drop_proc()                        # One process at a time; the previous one can no longer emit results.
        if prov.key == 'codex':
            try:
                from chatcad_bridge_gui import ensure
                ensure(Platform.service())
            except Exception as exc:
                self.finished.emit(False, 'Could not initialize the built-in Chat CAD bridge: ' + str(exc))
                return
        if getattr(prov, "in_process", False):   # Local AI: check the server and list models.
            from chatcad_local import Catalog
            if self._catalog is None or self._catalog.prov is not prov:
                self._catalog = Catalog(prov, self)
                self._catalog.ready.connect(lambda ok, msg, c=self._catalog: self._catalog_done(c, ok, msg))
            self._catalog_gen = gen
            self._catalog.refresh()
            return
        exe = prov.exe()
        if not exe and prov.key not in Platform.TOOLS:
            self.finished.emit(False, f"{prov.name} is not installed on this computer.")
            return
        if prov.auth_args() is None and prov.key not in Platform.TOOLS:
            self.finished.emit(True, "")
            return
        proc = self.proc = ManagedProcess(self, tool=prov.key, timeout=30)
        # Capture the provider and process in the slot: never read self.prov/self.proc from another generation.
        proc.finished.connect(lambda *_, p=proc, pv=prov, g=gen: self._done(p, pv, g))
        proc.errorOccurred.connect(lambda err, p=proc, pv=prov, g=gen: self._error(p, pv, g, err))
        proc.start(exe or prov.key, prov.auth_args() or ["--version"])
        proc.closeWriteChannel()

    def _catalog_done(self, catalog, ok, msg):
        # A catalog result from before switching providers does not belong to this provider.
        if catalog is self._catalog and self._catalog_gen == self._gen and self.prov is catalog.prov:
            self.finished.emit(ok, msg)

    def _drop_proc(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        for sig in (proc.finished, proc.errorOccurred):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        if proc.state() != QtCore.QProcess.NotRunning:
            proc.finished.connect(proc.deleteLater)
            proc.kill()
        else:
            proc.deleteLater()

    def _release(self, proc):
        if proc is self.proc:
            self.proc = None
        proc.deleteLater()

    def _done(self, proc, prov, gen):
        out = bytes(proc.readAllStandardOutput() + proc.readAllStandardError()).decode(
            "utf-8", "replace")
        self._release(proc)
        if gen != self._gen:
            return
        ok = prov.auth_ok(out)
        result = getattr(proc, "result", None)
        if result and result.timed_out:
            self.finished.emit(False, f"{prov.name}: authentication check timed out. Test the executable in System diagnostics.")
        elif result and (result.error or result.code != 0):
            detail = Platform.service().redact(result.error or out.strip())[:500]
            self.finished.emit(False, f"{prov.name}: connection check failed. {detail} Test the executable in System diagnostics.")
        else:
            self.finished.emit(ok, "" if ok else f"{prov.name} is not logged in.")

    def _error(self, proc, prov, gen, err):
        # FailedToStart is not followed by finished: otherwise the status would stay "checking…" forever.
        if err != QtCore.QProcess.FailedToStart:
            return
        msg = f"Could not start {prov.name}: {proc.errorString()}"
        self._release(proc)
        if gen == self._gen:
            self.finished.emit(False, msg)


class ClaudeRunner(QtCore.QObject):
    """One conversation; each send launches a headless process that resumes the previous session."""

    textDelta = QtCore.Signal(str)
    toolStarted = QtCore.Signal(str, str, dict)   # id, name, input
    toolFinished = QtCore.Signal(str, bool, list, str)  # id, error?, images, output (text, up to 4000 characters)
    thinkingDelta = QtCore.Signal(str)             # Streamed reasoning (if supplied by the agent).
    turnBreak = QtCore.Signal()
    finished = QtCore.Signal(dict)                 # {"is_error": bool, "result": str}
    failed = QtCore.Signal(str)
    idle = QtCore.Signal()                         # The CLI process has exited completely (busy() is now False).

    def __init__(self, parent=None):
        super().__init__(parent)
        self.prov = PROVIDERS[0]
        self.session_id = None
        self.turns = 0
        self.proc = None
        self._buf = b""
        self._stderr = b""
        self._done = False
        # State used by providers during a turn.
        self.streamed = False
        self.last_step = None
        self.tools_seen = set()
        self._agent = None
        self._cad_context = None
        self._cad_lease = None
        self._turn_error = False
        self.destroyed.connect(lambda *_: self._finish_bridge(False))

    def _local(self):
        """Local AI agent (created on first use), with the same signals as this runner."""
        if self._agent is None or self._agent.prov is not self.prov:
            from chatcad_local import LocalAgent
            self._agent = LocalAgent(self.prov, parent=self)
            for name in ("textDelta", "toolStarted", "turnBreak", "finished", "failed", "thinkingDelta"):
                if hasattr(self._agent, name):
                    getattr(self._agent, name).connect(getattr(self, name).emit)
            # The local agent sends (id, error, images); text output is optional.
            self._agent.toolFinished.connect(
                lambda tid, err, imgs, out="": self.toolFinished.emit(tid, bool(err), list(imgs or []), out or ""))
        return self._agent

    def turn_stats(self):
        """Local agent statistics: [(step, {"output_tokens", "output_s", "prompt_tokens", ...})]."""
        return list(getattr(self._agent, "stats", None) or []) if self._in_process() and self._agent else []

    def _in_process(self):
        return getattr(self.prov, "in_process", False)

    def prewarm(self, model=""):
        if self._in_process():
            self._local().prewarm(model)

    # Calls used by providers ------------------------------------------------
    def session(self, sid):
        if sid:
            invocation = getattr(self.proc, 'invocation', None)
            if invocation and not invocation.bind_session(sid):
                self.stop()
                self.failed.emit('This Codex conversation is already active in another request. Wait for it to finish before resuming.')
                return
            self.session_id = sid

    def text_break(self):
        self.turnBreak.emit()

    def text(self, chunk):
        self.textDelta.emit(chunk)

    def tool_start(self, tid, name, inp=None):
        self.toolStarted.emit(str(tid), name, dict(inp) if isinstance(inp, dict) else {})

    def tool_end(self, tid, error, images, output=""):
        self.toolFinished.emit(str(tid), bool(error), list(images or []), str(output or "")[:4000])

    def done(self, error, msg):
        if not self._done:
            self._done = True
            self._turn_error = bool(error)
            if error:
                msg = Platform.service().execution(self.prov.key).explain_error(msg)
            self.finished.emit({"is_error": error, "result": msg})

    # Control --------------------------------------------------------------------
    def set_provider(self, prov):
        if prov is not self.prov:
            self.reset()
            self.prov = prov

    def busy(self):
        if self._in_process():
            return self._local().busy()
        return self.proc is not None and self.proc.state() != QtCore.QProcess.NotRunning

    def reset(self):
        if self._agent is not None:
            self._agent.reset()
        self.stop()
        self._detach()
        self.session_id = None
        self.turns = 0
        self._cad_context = None

    def stop(self):
        self._finish_bridge(False)
        if self._in_process():
            self._local().stop()
        elif self.busy():
            self._done = True               # The caller already reported the stop: process exit should not emit "Interrupted."
            self._detach()

    def _detach(self):
        """Detach the current process: kill it if still running and ignore subsequent output.
        busy() becomes False immediately (QProcess.kill() completes on the next event loop iteration)."""
        proc, self.proc = self.proc, None
        if proc is None:
            return
        for sig in (proc.readyReadStandardOutput, proc.readyReadStandardError, proc.finished):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        if proc.state() != QtCore.QProcess.NotRunning:
            proc.finished.connect(proc.deleteLater)
            proc.kill()
        else:
            proc.deleteLater()

    def _finish_bridge(self, save=False):
        lease, self._cad_lease = self._cad_lease, None
        if lease:
            lease.close(save)
            message = getattr(lease, 'finish_message', '')
            if message.startswith('Could not'):
                self.textDelta.emit('\n\n' + message)

    def send(self, prompt, model="", plan=False, cwd=None, images=(), use_selection=True):
        if self._in_process():
            # Local AI builds its own context: it needs to know if the user ignored the selection.
            self._local().send(prompt, model=model, plan=plan, cwd=cwd, images=images,
                               use_selection=use_selection)
            return
        if self.busy():
            self.failed.emit('This conversation is already running. Wait for completion or stop it before sending another request.')
            return
        exe = self.prov.exe()
        if not exe:
            detail = Platform.service().errors.get(self.prov.key, "Executable not found.")
            self.failed.emit(f"{self.prov.name}: {detail} Open System diagnostics to configure or test its path.")
            return
        # "First turn" means no conversation to resume (a turn that failed before receiving an
        # ID does not count: the next one starts a new conversation and needs SYSTEM_PROMPT again).
        invocation = None
        try:
            execution = Platform.service().execution(self.prov.key)
            invocation = execution.new_invocation(cwd, images, self.session_id)
            extra = {}
            if self.prov.key == 'codex':
                from chatcad_bridge_gui import ensure
                import FreeCAD
                prefs = FreeCAD.ParamGet('User parameter:Plugins/ChatCAD/Local')
                manager = ensure(Platform.service())
                lease = self._cad_lease = manager.begin_turn(prompt, plan, self._cad_context, use_selection,
                    prefs.GetBool('backup', True), prefs.GetBool('autosave', True))
                self._cad_context = lease.context
                extra['mcp'] = invocation.attach_bridge(lease)
            args, env_extra, stdin_text = self.prov.build(
                prompt, model, plan, self.session_id, not self.session_id, invocation.cwd, invocation.images, **extra)
        except (Platform.PlatformError, OSError, RuntimeError) as e:
            if invocation:
                invocation.close()
            self._finish_bridge(False)
            self.failed.emit(Platform.service().redact(str(e)))
            return
        self.turns += 1
        self._buf = b""
        self._stderr = b""
        self._raw = []
        self._done = False
        self._turn_error = False
        self.streamed = False
        self.last_step = None
        self.tools_seen = set()

        self._detach()                      # Never run two processes in the same conversation.
        proc = self.proc = ManagedProcess(self, tool=self.prov.key,
                                         timeout=Platform.service().preferences.get("request_timeout", 1800), invocation=invocation)
        proc.env = env_extra
        if invocation.cwd:
            proc.setWorkingDirectory(invocation.cwd)
        proc.readyReadStandardOutput.connect(self._read)
        proc.readyReadStandardError.connect(self._read_err)
        proc.finished.connect(self._exited)
        proc.errorOccurred.connect(lambda err, p=proc: self._start_error(p, err))
        proc.start(exe, args)
        if self.proc is not proc:           # Failed to start (_start_error has already reported it and released the process).
            return
        if stdin_text is not None:
            proc.write(stdin_text.encode("utf-8"))
        proc.closeWriteChannel()

    def _start_error(self, proc, err):
        """FailedToStart (missing executable, command line too long...) does not emit finished:
        otherwise the turn would hang without a response or error."""
        if err != QtCore.QProcess.FailedToStart or proc is not self.proc:
            return
        self._finish_bridge(False)
        msg = f"Could not start {self.prov.name}: {proc.errorString()}"
        self.turns = max(0, self.turns - 1)
        self._done = True
        for sig in (proc.readyReadStandardOutput, proc.readyReadStandardError, proc.finished,
                    proc.errorOccurred):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        self.proc = None
        proc.deleteLater()
        self.failed.emit(msg)

    def _read_err(self):
        if self.proc is not None:
            self._stderr = (self._stderr + bytes(self.proc.readAllStandardError()))[-20000:]

    def _read(self):
        if self.proc is None:
            return
        self._buf += bytes(self.proc.readAllStandardOutput())
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            line = line.strip()
            if line:
                self._raw = (self._raw + [line[:400]])[-40:]   # Last lines for the log.
            if not line.startswith(b"{"):
                continue
            try:
                event = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            try:
                self.prov.handle(event, self)
            except Exception as e:  # An unexpected event must not crash the conversation.
                self._stderr += f"\n[chatcad] event ignored: {e}".encode()

    def _exited(self, code, status):
        self._read()
        self._finish_bridge(code == 0 and self._done and not self._turn_error)
        try:  # Log the last turn for debugging.
            import FreeCAD
            with open(os.path.join(FreeCAD.getUserAppDataDir(), "chatcad_last.log"), "w",
                      encoding="utf-8") as f:
                f.write(f"{self.prov.name} exit={code}\n\n")
                f.write(Platform.service().redact(self._stderr.decode("utf-8", "replace")))
                f.write("\n\n--- last output lines ---\n")
                f.write(Platform.service().redact("\n".join(r.decode("utf-8", "replace") for r in getattr(self, "_raw", []))))
        except Exception:
            pass
        if self._done:                      # "result" arrived before process exit.
            self.idle.emit()
            return
        result = getattr(self.proc, "result", None)
        if result and result.timed_out:
            self.done(True, "The CLI request timed out. Increase the CLI request timeout in System diagnostics or simplify the request.")
            return
        if status != QtCore.QProcess.NormalExit:
            detail = self._stderr.decode("utf-8", "replace").strip()[-400:]
            self.done(True, f"{self.prov.name} terminated unexpectedly." + (f" {detail}" if detail else " Check System diagnostics."))
            return
        err = self._stderr.decode("utf-8", "replace").strip()
        if code != 0:
            self.failed.emit(err[-600:] or f"{self.prov.name} exited with an error ({code}).")
            self._done = True
        else:
            # Exited "successfully" without a final event (e.g. no internet, outdated CLI):
            # never show an empty "done"; report the last CLI output.
            last = next((r.decode("utf-8", "replace") for r in reversed(getattr(self, "_raw", []))
                         if not r.startswith(b"{")), "")
            detail = (err or last)[-400:]
            self.done(True, f"{self.prov.name} exited without a response."
                            + (f" Message: {detail}" if detail else " Check your internet connection and login, then try again."))
