# Modified 2026-11-30: English-first translation and compatibility updates; original project by Vittuu.
# Modified 2026-11-30: cooperative cancellation for bundled MCP tool transactions.
# Modified 2026-12-01: English spreadsheet status text; preserve document identifiers.
"""Local provider tools, executed directly inside FreeCAD (UI thread).
No MCP: the model calls run_python / get_document / set_parameter / view_screenshot and the
panel executes them here. Also works in freecadcmd (headless) for tests."""

import contextlib
import io
import itertools
import linecache
import math
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
import unicodedata

import FreeCAD as App

try:
    import FreeCADGui as Gui
    if not App.GuiUp:
        Gui = None
except ImportError:
    Gui = None

import chatcad_llm as L

SHEET = "Parametros"  # Stable internal Name for existing expressions; new display Label is Parameters.
CODE_TIMEOUT = 120         # Seconds; applies to Python loops only, cannot interrupt a long OCC operation.
MAX_LINES = 3_000_000      # Agent Python lines per step (~2-5 seconds in a pure loop).
DIM_PROPS = ("Length", "Width", "Height", "Radius", "Radius1", "Radius2", "Angle", "Size",
             "Thickness", "Value")
PLACEMENT_KEYS = {"x": "Placement.Base.x", "y": "Placement.Base.y", "z": "Placement.Base.z",
                  "angulo": "Placement.Rotation.Angle"}
EXPR_WORDS = {"mm", "cm", "m", "km", "um", "in", "ft", "deg", "rad", "gon", "pi", "e", "abs", "sin",
              "cos", "tan", "asin", "acos", "atan", "atan2", "sqrt", "pow", "min", "max", "round",
              "trunc", "floor", "ceil", "mod", "hypot", "exp", "log", "log10", "cath", "sum", "average"}
NO_HIDE_LINKS = {"AttachmentSupport", "Support", "ExpressionEngine", "Group", "Origin"}
PROTECTED = {"App", "FreeCAD", "Gui", "FreeCADGui", "Part", "Vector", "math", "doc", "param", "liga", "sel",
             "arestas", "arredonda"}
AGENT_PREFIX = "<agente-"  # Code "filename" for each step: <agente-1>, <agente-2>...
ANGLE_WORDS = r"(^|_)(ang|angulo|angle|grau|graus|inclinacao|rotacao|degree|degrees|inclination|rotation)\d*(_|$)"
_runs = itertools.count(1)


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def make_alias(nome):
    s = unicodedata.normalize("NFKD", str(nome)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9_]+", "_", s).strip("_") or "p"
    if s[0].isdigit():
        s = "p_" + s
    return s[:40]


def default_unit(alias):
    if re.match(r"^(n|num|numero|qtd|quant|quantidade|number|qty|quantity|count)(_|$)", alias):
        return ""
    if re.search(ANGLE_WORDS, alias):         # Whole word: "flange_thickness" is not an angle.
        return "deg"
    return "mm"


def _num_text(v):
    """Full-precision number (":g" truncates to 6 digits: 1250.125 became 1250.12)."""
    if isinstance(v, bool):
        v = int(v)
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        v = int(v)                           # 60.0 -> "60"
    return repr(v)


def cell_text(valor, alias, unidade=None):
    """Cell content for param()/set_parameter: always an expression ("=40 mm")."""
    if isinstance(valor, bool):
        valor = int(valor)
    if isinstance(valor, (int, float)):
        unit = default_unit(alias) if unidade is None else unidade
        return f"={_num_text(valor)} {unit}".rstrip()
    s = str(valor).strip().replace("°", " deg")
    if not s:
        raise ValueError("empty value")
    if s.startswith("="):
        return s
    if re.fullmatch(r"-?\d+(?:[.,]\d+)?", s):
        return cell_text(float(s.replace(",", ".")), alias, unidade)
    return "=" + re.sub(r"(\d),(\d)", r"\1.\2", s)    # "45 mm", "30 deg", "width / 2"


def _num(v):
    return float(getattr(v, "Value", v))


def _fmt_q(v):
    """Avoid locale decimal commas ("60,00 mm" confuses the model): 60 mm, 30 deg, 6."""
    if hasattr(v, "Value") and hasattr(v, "Unit"):
        try:
            units = App.Units
            suffix = {str(units.Length): " mm", str(units.Angle): " deg"}.get(str(v.Unit), "")
            if suffix or str(v.Unit) == str(units.Unit()):
                return f"{v.Value:.6g}{suffix}"
        except Exception:
            pass
        return v.UserString
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v)


def _err_text(e):
    """FreeCADError sometimes contains a dict in args[0]."""
    if e.args and isinstance(e.args[0], dict):
        return e.args[0].get("sErrMsg") or str(e.args[0])
    return str(e) or type(e).__name__


_PLACEMENT_HINT = ("Placement requires App.Placement(App.Vector(x, y, z), App.Rotation()); to move only, use "
                   "obj.Placement.Base = App.Vector(x, y, z) (numbers) or liga(obj, x=\"...\", y=\"...\", z=\"...\") "
                   "to follow parameters")

ERROR_HINTS = (   # OCC/FreeCAD messages -> short English hints for small models.
    ("Not enough shape objects linked", "Part::MultiFuse requires 2 or more shapes in Shapes; "
                                        "for one shape, link directly to Tool (part.Tool = hole)"),
    ("graph must be a DAG", "circular dependency: an object references itself (Base/Tool)"),
    ("Base shape is null", "Base is empty or references the object itself"),
    ("Tool shape is null", "Tool is empty or references the object itself"),
    ("command not done", "the Boolean operation failed: the tool must pass through the part; make it 1 mm "
                         "taller/longer than the part and check its position"),
    ("Resulting shape is null", "the operation left nothing: check dimensions and positions"),
    ("Linked shape object is empty", "a linked object is empty; check Base/Tool/Shapes"),
    # Python errors small models repeat (observed with qwen3:8b building a bracket).
    ("three floats, tuple or Vector expected", "Vector/Placement accept only numbers, never text. Use "
                                               "numbers directly (App.Vector(0, 37, 0)) or, to follow "
                                               "parameters, liga(obj, x=\"width - margin\", y=\"...\", z=\"...\")"),
    ("matrix or placement expected", _PLACEMENT_HINT),          # App.Placement(...) with incorrect arguments.
    ("must be 'matrix' or 'placement'", _PLACEMENT_HINT),       # obj.Placement = App.Vector(...)
    ("has no attribute 'Radius'", "for fillets: Part::Fillet has no Radius property; set the radius in Edges: "
                                  "f.Base = obj; f.Edges = [(edge_number, radius, radius), ...] (edge "
                                  "numbers: get_document with objeto=\"Name\")"),
)


def error_hint(msg):
    for key, hint in ERROR_HINTS:
        if key.lower() in (msg or "").lower():
            return f" -> Hint: {hint}"
    return ""


def object_error(o):
    try:
        states = [str(s) for s in (o.State or [])]
    except Exception:
        states = []
    bad = [s for s in states if s.lower() in ("invalid", "error")]
    try:
        valid = o.isValid()
    except Exception:
        valid = True
    if valid and not bad:
        return ""
    try:
        reason = o.getStatusString()
    except Exception:
        reason = ""
    return reason or ", ".join(states) or "error"


class AgentTimeout(BaseException):
    """Line/time limit exceeded. Intentionally inherits BaseException: agent code's `except Exception`
    (a common small-model retry pattern) must not swallow the limit. Python disables tracing after
    the tracer raises; a bare `except:` can still swallow it, so deadline also sets `fired` to let
    run_python reject the step."""


@contextlib.contextmanager
def deadline(seconds, max_lines=3_000_000, prefix=AGENT_PREFIX, cancelled=None):
    """Interrupt infinite loops in agent code. Trace only agent frames (almost no overhead elsewhere),
    including functions defined in previous steps (<agente-1> called from <agente-2>) and agent
    FeaturePython.execute() during recompute. Count executed lines AND time: a slow OCC operation
    (or first module import) does not trigger the line limit; `while True` triggers it in seconds.
    Return {"fired": bool}."""
    end = time.monotonic() + seconds
    count = [0]
    state = {"fired": False}

    def local(frame, event, arg):
        if event == "line":
            count[0] += 1
            if cancelled is not None and cancelled.is_set():
                state['fired'] = True
                raise AgentTimeout('tool call cancelled')
            if count[0] > max_lines or (count[0] % 1000 == 0 and time.monotonic() > end):
                state["fired"] = True
                raise AgentTimeout(f"code exceeded the limit ({count[0]} lines; infinite loop?)")
        return local

    def tracer(frame, event, arg):
        return local if frame.f_code.co_filename.startswith(prefix) else None

    old = sys.gettrace()
    sys.settrace(tracer)
    try:
        yield state
    finally:
        sys.settrace(old)


def short_traceback(e, filename):
    frames = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == filename]
    where = ""
    if frames:
        f = frames[-1]
        where = f" (line {f.lineno}: {(f.line or '').strip()[:140]})"
    name = "TimeoutError" if isinstance(e, AgentTimeout) else type(e).__name__
    return f"{name}: {_err_text(e)}{where}"


def find_alias(sh, nome):
    """Existing spreadsheet alias for `nome` (in any column). param() stores
    "<alias>_p" when FreeCAD rejects the name (units: h, l, t, s, g, m, min...)."""
    if sh is None:
        return None
    base = make_alias(nome)
    for a in dict.fromkeys((str(nome), base, base + "_p")):
        try:
            if sh.getCellFromAlias(a):
                return a
        except Exception:
            pass
    return None


def _cell_col_row(cell):
    m = re.fullmatch(r"([A-Z]+)(\d+)", cell or "")
    return (m.group(1), int(m.group(2))) if m else (None, None)


def _cell_unit(sh, alias):
    """Current cell value unit: "mm", "deg", "" (unitless) or None (other: use the default)."""
    try:
        v = getattr(sh, alias)
    except Exception:
        return None
    if isinstance(v, (int, float)):
        return ""
    unit = getattr(v, "Unit", None)
    if unit is None:
        return None
    units = App.Units
    return {str(units.Length): "mm", str(units.Angle): "deg", str(units.Unit()): ""}.get(str(unit))


def _object_names(d):
    try:
        return frozenset(o.Name for o in d.Objects)
    except Exception:
        return None


def _undo_state(d):
    try:
        return d.UndoCount, tuple(d.UndoNames)
    except Exception:
        return None


def _mtime(path):
    try:
        return os.path.getmtime(path) if path else None
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

class FreeCADTools:
    def __init__(self, timeout=CODE_TIMEOUT, max_lines=MAX_LINES):
        self.timeout = timeout
        self.max_lines = max_lines
        self.cancel_event = None
        self.reset()

    def _fixed_ns(self):
        import Part
        return {"App": App, "FreeCAD": App, "Gui": Gui, "FreeCADGui": Gui, "Part": Part, "Vector": App.Vector,
                "Placement": App.Placement, "Rotation": App.Rotation, "math": math, "param": self.param,
                "liga": self.liga, "arestas": self.arestas, "arredonda": self.arredonda}

    def reset(self):
        """New conversation: clear the namespace (agent variables persist between steps in a conversation)."""
        self.ns = {"__name__": "__main__", **self._fixed_ns()}
        self.turn = None

    def _restore_ns(self, snapshot):
        """Step undone: restore the namespace too (otherwise `part`/`hole` would refer to objects deleted
        by the transaction, and a rejected param() would leave the variable with the rejected value)."""
        self.ns.clear()
        self.ns.update(snapshot)

    # --- Turn ---
    def begin_turn(self, user_text, backup=True, selection=True):
        words = [w for w in re.findall(r"[a-zA-ZÀ-ú0-9]+", user_text.split(L.CONTEXT_MARK)[-1])
                 if len(w) > 2][:4]
        active = App.ActiveDocument
        self.turn = {"slug": make_alias("-".join(words)).replace("_", "-")[:30] or "mudanca",
                     "backup": backup, "backed_up": False, "steps": [], "changed": False,
                     "doc": active.Name if active else None,     # Turn document (fixed).
                     "docs": set(),                              # Documents changed during the turn.
                     "selection": selection}                     # False: the user asked to ignore the selection.

    def end_turn(self, save=True):
        """Save only documents actually changed by the turn that already had a file. Not necessarily
        the active document: the user may have switched tabs while the model was thinking."""
        t = self.turn
        if not (t and t["changed"] and save):
            return ""
        docs = App.listDocuments()
        saved, errors = [], []
        for name in sorted(t.get("docs") or ()):
            d = docs.get(name)
            if d is None or not d.FileName:
                continue
            try:
                d.save()
                saved.append(os.path.basename(d.FileName))
            except Exception as e:
                errors.append(f"{os.path.basename(d.FileName)}: {_err_text(e)}")
        if errors:
            return "Could not save the document: " + "; ".join(errors)
        return f"Document saved ({', '.join(saved)})." if saved else ""

    def _ensure_doc(self):
        doc = App.ActiveDocument
        if doc is None:
            doc = App.newDocument("Peca")
            doc.Label = "Part"
            if Gui is not None:
                Gui.SendMsgToActiveView("ViewFit")
        return doc

    def _turn_doc(self):
        """Document the agent works on this turn: the one active at the start of the turn."""
        t = self.turn
        name = t.get("doc") if t else None
        doc = App.listDocuments().get(name) if name else None
        if doc is None:
            doc = self._ensure_doc()
            if t is not None:
                t["doc"] = doc.Name
        return doc

    def _current_doc(self):
        """For reading: the turn document if still open; otherwise the active document."""
        t = self.turn
        name = t.get("doc") if t else None
        return (App.listDocuments().get(name) if name else None) or App.ActiveDocument

    def _backup(self, doc):
        """Copy the file before the first change of the turn -> path ("" if none). A failed copy
        (read-only folder, etc.) never aborts the step: it adds a warning to the result."""
        t = self.turn
        if not t or not t["backup"] or t["backed_up"]:
            return ""
        t["backed_up"] = True
        path = doc.FileName
        if not path or not os.path.exists(path):
            return ""
        base, ext = os.path.splitext(path)
        dst = f"{base}.antes-{t['slug']}{ext}"
        n = 2
        while os.path.exists(dst):
            dst = f"{base}.antes-{t['slug']}-{n}{ext}"
            n += 1
        try:
            shutil.copy2(path, dst)
        except OSError as e:
            t["backup_note"] = f"(could not create backup: {e.strerror or e})"
            return ""
        return dst

    def _drop_backup(self, dst, path, mtime):
        """The step changed nothing: delete the backup just created (the next step that changes something
        creates another). Keep the backup if the file was saved during the step."""
        if not dst or _mtime(path) != mtime:
            return
        try:
            os.remove(dst)
        except OSError:
            return
        if self.turn:
            self.turn["backed_up"] = False

    def _mark_changed(self, names):
        t = self.turn
        if t is None or not names:
            return ""
        t["changed"] = True
        t.setdefault("docs", set()).update(names)
        return t.pop("backup_note", "")

    # --- Step transaction ---
    def _open_step(self, doc, name):
        """Application transaction: covers every document changed by the step (not just `doc`). Temporarily
        enable undo when disabled; otherwise errors could not be rolled back."""
        docs = App.listDocuments()
        step = {"doc": doc, "tid": 0, "undo_off": [], "docs": set(docs),
                "undo": {n: _undo_state(d) for n, d in docs.items()},
                "objs": {n: _object_names(d) for n, d in docs.items()}}
        for d in docs.values():
            try:
                if not d.UndoMode:
                    d.UndoMode = 1
                    step["undo_off"].append(d)
            except Exception:
                pass
        try:
            step["tid"] = App.setActiveTransaction(name[:70]) or 0
        except Exception:
            step["tid"] = 0
        if not step["tid"]:
            try:
                doc.openTransaction(name[:70])       # Without an application transaction: only the turn document.
            except Exception:
                pass
        return step

    def _close_step(self, step, abort):
        """Close (abort or commit) the step transaction -> names of documents changed."""
        docs = App.listDocuments()
        pending = {n for n, d in docs.items() if getattr(d, "HasPendingTransaction", False)}
        try:
            if step["tid"]:
                App.closeActiveTransaction(abort, step["tid"])
            elif abort:
                step["doc"].abortTransaction()
            else:
                step["doc"].commitTransaction()
        except Exception:
            pass
        changed = set()
        for n, d in App.listDocuments().items():
            if n not in step["docs"] or _object_names(d) != step["objs"].get(n):
                changed.add(n)
            elif n in pending or _undo_state(d) != step["undo"].get(n):
                # FreeCAD opens an empty "-> name" transaction in the ACTIVE document when another document
                # changes (to support Undo): that does not mean the active document changed.
                top = (d.UndoNames or [""])[0]
                if not str(top).startswith("-> "):
                    changed.add(n)
        for d in step["undo_off"]:
            try:
                d.UndoMode = 0
            except Exception:
                pass
        if abort:
            for n in set(App.listDocuments()) - step["docs"]:     # Documents created by the step.
                try:
                    App.closeDocument(n)
                except Exception:
                    pass
            return set()
        return changed

    def dispatch(self, name, args):
        """-> (ok, model_text, png_images)."""
        if name == "run_python":
            return self.run_python(args["code"], args.get("resumo", ""))
        if name == "get_document":
            return True, self.document_text(args.get("objeto", "")), []
        if name == "set_parameter":
            return self.set_parameter(args["nome"], args["valor"], args.get("descricao", ""))
        if name == "view_screenshot":
            png, err = self.screenshot(args.get("vista", "isometrica"))
            return (True, "View image attached.", [png]) if png else (False, err, [])
        return False, f"unknown tool: {name}", []

    # --- run_python --------------------------------------------------------------
    def run_python(self, code, resumo=""):
        doc = self._turn_doc()                    # Fixed for the turn: the user may switch tabs midway.
        mtime = _mtime(doc.FileName)
        backup = self._backup(doc)
        ns_before = dict(self.ns)
        self.ns.update(self._fixed_ns())          # The previous step may have overwritten math, Part, param...
        self.ns["doc"] = doc
        self.ns["sel"] = self.selection()
        before = {o.Name for o in doc.Objects}
        broken_before = {o.Name for o in doc.Objects if object_error(o)}
        docs_before = set(App.listDocuments())
        fname = f"{AGENT_PREFIX}{next(_runs)}>"
        linecache.cache[fname] = (len(code), None, code.splitlines(True), fname)   # Source lines in tracebacks.
        out = io.StringIO()
        step = self._open_step(doc, "Chat CAD: " + (resumo or "agent step"))
        t0 = time.monotonic()
        error = ""
        try:
            compiled = compile(code, fname, "exec")
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                    deadline(self.timeout, self.max_lines, cancelled=self.cancel_event) as dl:
                exec(compiled, self.ns)
                if self.cancel_event is not None and self.cancel_event.is_set():
                    raise AgentTimeout('tool call cancelled')
            if dl["fired"]:                       # Code swallowed the TimeoutError with a bare except.
                error = "TimeoutError: code exceeded the limit (infinite loop?) and an except swallowed the limit"
        except SyntaxError as e:
            error = f"SyntaxError on line {e.lineno}: {e.msg}: {(e.text or '').strip()[:140]}"
        except (Exception, SystemExit, AgentTimeout) as e:   # Never let an exception reach FreeCAD.
            error = short_traceback(e, fname)
            error += error_hint(error)
        printed = L.truncate(out.getvalue().strip(), 900)
        if not error:
            # The code ran, but the step is valid only if recompute broke nothing new; otherwise roll back.
            # Otherwise the model repeats the code and accumulates Cylinder001, Cylinder002... with errors.
            try:
                with deadline(self.timeout, self.max_lines, cancelled=self.cancel_event):
                    doc.recompute()
                    if self.cancel_event is not None and self.cancel_event.is_set():
                        raise AgentTimeout('tool call cancelled')
                broken = [o for o in doc.Objects if o.Name not in broken_before and object_error(o)]
            except (Exception, AgentTimeout) as e:
                broken, error = [], f"recompute failed: {_err_text(e)}"
            if broken:
                error = "the code ran, but recompute failed: " + "; ".join(
                    f"{o.Name} ({o.TypeId}): {object_error(o)}{error_hint(object_error(o))}" for o in broken[:3])
        if error:
            self._abort_step(step, doc, before, ns_before, backup, mtime)
            text = f"ERROR: {error}\n"
            if printed:
                text += f"Output before the error:\n{printed}\n"
            text += "Nothing changed (the step was rolled back). Fix the code and call run_python again."
            return False, text, []
        try:
            new = [o for o in doc.Objects if o.Name not in before]
            hidden = self._auto_hide(doc, new)
        except Exception as e:
            self._abort_step(step, doc, before, ns_before, backup, mtime)
            return False, f"ERROR during recompute: {_err_text(e)}. Nothing changed.", []
        changed = self._close_step(step, abort=False)
        removed = before - {o.Name for o in doc.Objects}
        if new or removed:
            changed.add(doc.Name)
        backup_note = self._mark_changed(changed)
        if not changed:                           # Read-only (print volume, etc.): no backup or autosave.
            self._drop_backup(backup, doc.FileName, mtime)
            backup = ""
        lines = [f"OK ({time.monotonic() - t0:.1f} s)."]
        if printed:
            lines.append("Output:\n" + printed)
        if new or removed:
            parts = [f"+{o.Name} ({o.TypeId})" for o in new[:12]] + [f"-{n}" for n in sorted(removed)[:6]]
            lines.append("Changes: " + ", ".join(parts))
        if hidden:
            lines.append("Hidden (auxiliary objects): " + ", ".join(hidden))
        created_docs = set(App.listDocuments()) - docs_before
        if created_docs:
            lines.append(f"Warning: you created the document {', '.join(created_docs)}. Use doc instead of App.newDocument().")
        lines.append(self.verification(doc))
        lines += self.cut_hints(doc, {o.Name for o in new})
        params = self.params_text(doc)
        if params:
            lines.append(params)
        if backup:
            lines.append(f"(backup saved: {os.path.basename(backup)})")
        if backup_note:
            lines.append(backup_note)
        return True, "\n".join(lines), []

    def _abort_step(self, step, doc, before, ns_before, backup, mtime):
        """Undo the whole step: transaction (all documents), newly created documents and namespace."""
        self._close_step(step, abort=True)
        try:
            self._remove_new(doc, before)         # Fallback if the transaction never opened (normally nothing remains).
            doc.recompute()
        except Exception:
            pass
        self._restore_ns(ns_before)
        self._drop_backup(backup, doc.FileName, mtime)

    def _remove_new(self, doc, before):
        """Without document undo: remove objects created by the step (dependents first)."""
        for o in reversed([o for o in doc.Objects if o.Name not in before]):
            try:
                doc.removeObject(o.Name)
            except Exception:
                pass

    def _auto_hide(self, doc, new):
        """Hide objects consumed by new objects (Base/Tool/Shapes...), as the UI does."""
        hidden = []
        for parent in new:
            if parent.TypeId.startswith(("Spreadsheet::", "App::", "Sketcher::")):
                continue
            for prop in parent.PropertiesList:
                if prop in NO_HIDE_LINKS:
                    continue
                try:
                    if not parent.getTypeIdOfProperty(prop).startswith("App::PropertyLink"):
                        continue
                    value = getattr(parent, prop)
                except Exception:
                    continue
                for child in _linked_objects(value):
                    if child is parent or not hasattr(child, "Shape") or not child.Visibility:
                        continue
                    if _in_body(child):
                        continue
                    child.Visibility = False
                    hidden.append(child.Name)
        return sorted(set(hidden))

    # --- Verification and reading ---
    def final_parts(self, doc):
        out = []
        for o in doc.Objects:
            if not getattr(o, "Visibility", False) or o.TypeId.startswith(("Spreadsheet::", "App::", "Sketcher::")):
                continue
            if _in_body(o):
                continue
            shape = getattr(o, "Shape", None)
            if shape is None or shape.isNull():
                continue
            out.append(o)
        return out

    def verification(self, doc):
        errors = [f"{o.Name}: {object_error(o)}" for o in doc.Objects if object_error(o)]
        lines = []
        if errors:
            lines.append("OBJECTS WITH ERRORS: " + "; ".join(errors[:5]))
        finals = self.final_parts(doc)
        if not finals:
            lines.append("Verification: no visible parts.")
        for o in finals[:4]:
            s = o.Shape
            bb = s.BoundBox
            if not s.isValid():
                state = "INVALID SHAPE"
            elif len(s.Solids) == 1:
                state = "single valid solid"
            elif not s.Solids:
                state = "NO SOLID (faces/edges only)"
            else:
                state = f"{len(s.Solids)} SEPARATE SOLIDS (expected 1)"
            lines.append(f"Verification: {o.Name} \"{o.Label}\": {state}, {bb.XLength:.1f} x {bb.YLength:.1f} x "
                         f"{bb.ZLength:.1f} mm, volume {s.Volume:.0f} mm3")
        if len(finals) > 1:
            lines.append(f"Warning: {len(finals)} visible parts ({', '.join(o.Name for o in finals[:6])}); "
                         "if a single part was intended, join with Part::Fuse or cut with Part::Cut.")
        return "\n".join(lines)

    def cut_hints(self, doc, names):
        """A cut created this step whose tool extends beyond the part in XY is usually a misplaced
        hole. Compare the tool's XY bounding box to that of the portion it actually cuts (common);
        a taller tool in Z (a clean cut) does not count."""
        out = []
        for o in doc.Objects:
            if o.Name not in names or o.TypeId != "Part::Cut" or object_error(o):
                continue
            base, tool = getattr(o, "Base", None), getattr(o, "Tool", None)
            try:
                if len(tool.Shape.Faces) > 200:          # Skip large patterns (cost).
                    continue
                t = tool.Shape.BoundBox
                c = base.Shape.common(tool.Shape).BoundBox
            except Exception:
                continue
            eps = 1e-3
            inside = (c.XMin <= t.XMin + eps and c.XMax >= t.XMax - eps and
                      c.YMin <= t.YMin + eps and c.YMax >= t.YMax - eps)
            if not inside:
                out.append(f"Warning: {tool.Name} extends beyond {base.Name} in X/Y (only partially cuts it). "
                           "If an internal hole was intended, check x and y (Part::Cylinder: x, y = base center; "
                           "Part::Box: x, y = corner).")
        return out[:3]

    def final_warnings(self):
        """Problems the model must address before saying "done" (final answer gate)."""
        doc = self._current_doc()
        if doc is None or not (self.turn and self.turn.get("changed")):
            return ""
        problems = [f"{o.Name}: {object_error(o)}" for o in doc.Objects if object_error(o)]
        finals = self.final_parts(doc)
        if not finals:
            problems.append("no visible parts")
        elif len(finals) > 1:
            problems.append(f"{len(finals)} separate visible parts ({', '.join(o.Name for o in finals[:5])}); "
                            "if the request was for a single part, cut with Part::Cut or join with Part::Fuse")
        for o in finals[:4]:
            if not o.Shape.isValid() or len(o.Shape.Solids) != 1:
                problems.append(f"{o.Name} is not a single valid solid")
        return "; ".join(problems)

    def document_text(self, objeto=""):
        doc = self._current_doc()
        if doc is None:
            return "No open document. run_python creates a new document automatically."
        if objeto:
            return self.object_detail(doc, objeto)
        lines = [f"Document: {doc.Name}" + (f" ({doc.FileName})" if doc.FileName else " (unsaved)")]
        params = self.params_text(doc)
        lines.append(params or "No parameters spreadsheet.")
        objs = [o for o in doc.Objects if not o.TypeId.startswith(("App::Origin", "App::Line", "App::Plane"))]
        lines.append(f"Objects ({len(objs)}):")
        for o in objs[:30]:
            lines.append("- " + self.object_line(o))
        if len(objs) > 30:
            lines.append(f"... and {len(objs) - 30} more objects")
        sel = self.selection_text()
        if sel:
            lines.append(sel)
        return L.truncate("\n".join(lines), 2500)

    def context_text(self):
        """Short context sent with each request (saves a get_document step; ~100 tokens)."""
        doc = self._current_doc()
        if doc is None:
            return "No open document (run_python creates one)."
        lines = [f"Active document: {doc.Name}" + (" (saved)" if doc.FileName else " (unsaved)")]
        params = self.params_text(doc)
        if params:
            lines.append(params)
        finals = self.final_parts(doc)
        if finals:
            lines.append("Visible parts: " + "; ".join(
                f'{o.Name} "{o.Label}" {o.Shape.BoundBox.XLength:.1f} x {o.Shape.BoundBox.YLength:.1f} x '
                f'{o.Shape.BoundBox.ZLength:.1f} mm' for o in finals[:4]))
        if doc.Objects:
            lines.append(f"{len(doc.Objects)} objects in total (details: get_document).")
        else:
            lines.append("Empty document.")
        sel = self.selection_text()
        if sel:
            lines.append(sel)
        return "\n".join(lines)

    def object_line(self, o):
        bits = [f'{o.Name} "{o.Label}" {o.TypeId}', "visible" if getattr(o, "Visibility", False) else "hidden"]
        exprs = dict(getattr(o, "ExpressionEngine", []) or [])
        dims = []
        for p in DIM_PROPS:
            if p in o.PropertiesList:
                try:
                    v = _fmt_q(getattr(o, p))
                except Exception:
                    continue
                dims.append(f"{p}={v}" + (f" [{exprs[p]}]" if p in exprs else ""))
        if dims:
            bits.append(", ".join(dims))
        others = [f"{k}=[{v}]" for k, v in exprs.items() if k not in DIM_PROPS][:4]
        if others:
            bits.append(", ".join(others))
        shape = getattr(o, "Shape", None)
        if shape is not None and not o.TypeId.startswith("Spreadsheet") and not shape.isNull():
            bb = shape.BoundBox
            bits.append(f"bounding box {bb.XLength:.1f} x {bb.YLength:.1f} x {bb.ZLength:.1f} mm")
        err = object_error(o)
        if err:
            bits.append("ERROR: " + err)
        return " · ".join(bits)

    def object_detail(self, doc, name):
        o = doc.getObject(name) or next(iter(doc.getObjectsByLabel(name)), None)
        if o is None:
            return f"Object '{name}' does not exist. Objects: " + ", ".join(x.Name for x in doc.Objects[:40])
        lines = [self.object_line(o)]
        shape = getattr(o, "Shape", None)
        if shape is None or shape.isNull():
            return lines[0]
        lines.append("Faces:")
        for i, f in enumerate(shape.Faces[:40], 1):
            c = f.CenterOfMass
            kind = type(f.Surface).__name__
            try:
                u, v = f.Surface.parameter(c)
                n = f.normalAt(u, v)
                normal = f", normal ({n.x:.2f}, {n.y:.2f}, {n.z:.2f})"
            except Exception:
                normal = ""
            lines.append(f"  Face{i}: {kind}, area {f.Area:.1f}, center ({c.x:.1f}, {c.y:.1f}, {c.z:.1f}){normal}")
        lines.append("Edges (use the numbers in Part::Fillet):")
        for i, e in enumerate(shape.Edges[:60], 1):
            a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
            kind = type(e.Curve).__name__
            extra = f", radius {e.Curve.Radius:.1f}" if hasattr(e.Curve, "Radius") else ""
            lines.append(f"  {i}: {kind}{extra}, {e.Length:.1f} mm, from ({a.x:.1f}, {a.y:.1f}, {a.z:.1f}) "
                         f"to ({b.x:.1f}, {b.y:.1f}, {b.z:.1f})")
        return L.truncate("\n".join(lines), 3500)

    def selection(self):
        if Gui is None or (self.turn and not self.turn.get("selection", True)):
            return []                             # "Ignoring" chip: omit from context, get_document and `sel`.
        try:
            out = []
            for s in Gui.Selection.getSelectionEx("", 0):
                subs = list(s.SubElementNames) or [""]
                pts = list(s.PickedPoints)
                for sub, pt in itertools.zip_longest(subs, pts):
                    out.append({"objeto": s.Object, "elemento": sub or "", "ponto": pt})
            return out
        except Exception:
            return []

    def selection_text(self):
        items = self.selection()
        if not items:
            return ""
        lines = ["User selection:"]
        for it in items[:6]:
            o, sub, pt = it["objeto"], it["elemento"], it["ponto"]
            line = f"- {o.Name} \"{o.Label}\" {sub or '(whole object)'}"
            try:
                el = o.getSubObject(sub) if sub else None
                if el is not None and el.ShapeType == "Face":
                    c = pt or el.CenterOfMass
                    u, v = el.Surface.parameter(c)
                    n = el.normalAt(u, v)
                    line += (f": face {type(el.Surface).__name__}, area {el.Area:.1f}, normal "
                             f"({n.x:.2f}, {n.y:.2f}, {n.z:.2f})")
                elif el is not None and el.ShapeType == "Edge":
                    line += f": edge {type(el.Curve).__name__}, {el.Length:.1f} mm"
            except Exception:
                pass
            if pt is not None:
                line += f"; picked at ({pt.x:.1f}, {pt.y:.1f}, {pt.z:.1f})"
            lines.append(line)
        return "\n".join(lines)

    # --- Parameters ---
    def sheet(self, doc, create=False):
        for o in doc.Objects:
            if o.TypeId == "Spreadsheet::Sheet" and SHEET in (o.Name, o.Label):
                return o
        if not create:
            return None
        sh = doc.addObject("Spreadsheet::Sheet", SHEET)
        sh.Label = "Parameters"
        for cell, text in (("A1", "Parameter"), ("B1", "Value"), ("C1", "Description")):
            sh.set(cell, text)
        sh.setStyle("A1:C1", "bold")
        return sh

    def params(self, doc):
        """[(alias, displayed_value, description)], reading only populated cells (never sheet.get). Chat CAD
        uses names in A, values in B and descriptions in C, but a user spreadsheet may have aliases
        in any column (read descriptions only when the alias is in B)."""
        sh = self.sheet(doc)
        if sh is None:
            return []
        try:
            cells = sh.getNonEmptyCells()
        except Exception:
            cells = [f"B{row}" for row in range(2, 400)]
        found = []
        for cell in cells:
            col, row = _cell_col_row(cell)
            alias = (sh.getAlias(cell) or "") if col else ""
            if alias:
                found.append((row, len(col), col, alias, cell))
        out = []
        for row, _, col, alias, cell in sorted(found):
            try:
                value = _fmt_q(getattr(sh, alias))
            except Exception:
                value = sh.getContents(cell)
            out.append((alias, value, sh.getContents(f"C{row}") if col == "B" else ""))
        return out

    def params_text(self, doc):
        ps = self.params(doc)
        return ("Parameters: " + "; ".join(f"{a}={v}" for a, v, _ in ps[:40])) if ps else ""

    def param(self, nome, valor, descricao="", unidade=None):
        """Used inside run_python. Create/update a parameter and return "Parametros.<alias>".
        Also create a Python variable <alias> containing the number (small models use this)."""
        doc = self.ns.get("doc") or self._ensure_doc()
        sh = self.sheet(doc, create=True)
        alias = find_alias(sh, nome)              # Also find "h_p" (second param("h") call) and user aliases.
        cell = sh.getCellFromAlias(alias) if alias else None
        if not cell:
            alias = make_alias(nome)
            row = 2
            while sh.getContents(f"A{row}") or sh.getContents(f"B{row}"):
                row += 1
            cell = f"B{row}"
            sh.set(f"A{row}", str(nome))
            if descricao:
                sh.set(f"C{row}", str(descricao))
            sh.set(cell, cell_text(valor, alias, unidade))
            try:
                sh.setAlias(cell, alias)
            except Exception:                     # FreeCAD rejects unit names (h, l, t, m, min...).
                alias = alias + "_p"
                sh.setAlias(cell, alias)
        else:
            if unidade is None:                   # Preserve the cell's existing unit (deg, unitless...).
                unidade = _cell_unit(sh, alias)
            sh.set(cell, cell_text(valor, alias, unidade))
            col, row = _cell_col_row(cell)
            if descricao and col == "B":          # Chat CAD layout; leave user spreadsheets alone.
                sh.set(f"C{row}", str(descricao))
        sh.recompute()
        try:
            number = _num(getattr(sh, alias))
            for var in {alias, str(nome)}:          # Also support "diâmetro" if it is a valid identifier.
                if var.isidentifier() and var not in PROTECTED:
                    self.ns[var] = number
        except Exception:
            pass
        return f"{sh.Name}.{alias}"

    def qualify(self, expr, doc):
        """"hole_d / 2" -> "Parametros.hole_d / 2"; report names that do not exist."""
        if isinstance(expr, (int, float)):
            return _num_text(expr)
        sh = self.sheet(doc)
        names = {o.Name for o in doc.Objects} | {o.Label for o in doc.Objects}

        def repl(m):
            word = m.group(1)
            if word in EXPR_WORDS and re.search(r"[\d.)]\s*$", m.string[:m.start()]):
                return word                        # Unit after a number: "10 m", "30 deg".
            found = find_alias(sh, word)           # "diâmetro" -> "diametro"; "h" -> "h_p" (as created by param()).
            if found:
                return f"{sh.Name}.{found}"
            if word in names or word in EXPR_WORDS or (sh is not None and word == sh.Name):
                return word
            existing = ", ".join(sorted(a for a, _, _ in self.params(doc))) or "none yet"
            raise NameError(f"'{word}' is not a parameter. Existing parameters: {existing}. Use one of these "
                            f"names (without accents) or create it first with param(\"{make_alias(word)}\", value).")

        return re.sub(r"(?<![\w.])([^\W\d]\w*)(?![\w(])", repl, str(expr))

    def liga(self, obj, prop=None, expr=None, **props):
        """liga(obj, Length="width", x="margin") or liga(obj, "Placement.Base.z", "height")."""
        doc = self.ns.get("doc") or App.ActiveDocument
        if isinstance(obj, str):
            obj = doc.getObject(obj) or next(iter(doc.getObjectsByLabel(obj)), None)
        if obj is None:
            raise ValueError("liga(): object not found")
        if prop is not None:
            props[prop] = expr
        for key, value in props.items():
            path = PLACEMENT_KEYS.get(key, key)
            root = path.split(".")[0]
            if root not in obj.PropertiesList:
                useful = [p for p in obj.PropertiesList if p in DIM_PROPS or p == "Placement"]
                raise AttributeError(f"{obj.Name} ({obj.TypeId}) has no '{root}'. Use: {', '.join(useful)}"
                                     " or x=, y=, z=, angulo=")
            obj.setExpression(path, self.qualify(value, doc))
        return obj

    def _obj(self, obj):
        doc = self.ns.get("doc") or App.ActiveDocument
        if isinstance(obj, str):
            obj = doc.getObject(obj) or next(iter(doc.getObjectsByLabel(obj)), None)
        if obj is None or not hasattr(obj, "Shape"):
            raise ValueError("object not found (pass the object or its name)")
        return obj

    def arestas(self, obj, eixo=None, x=None, y=None, z=None, tol=0.01):
        """Numbers (1, 2, ...) of straight edges of obj, filtered by direction and position, for Part::Fillet.
        arestas(plate, eixo="y", z=95) -> edges parallel to Y at z=95 (top corners).
        x/y/z: the entire edge lies at this coordinate (e.g. x=0 is the left face)."""
        obj = self._obj(obj)
        axis = {"x": App.Vector(1, 0, 0), "y": App.Vector(0, 1, 0), "z": App.Vector(0, 0, 1)}.get(str(eixo).lower()) \
            if eixo else None
        if eixo and axis is None:
            raise ValueError("eixo must be 'x', 'y' or 'z'")
        out = []
        for i, e in enumerate(obj.Shape.Edges, 1):
            if type(e.Curve).__name__ not in ("Line", "LineSegment"):
                continue
            a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
            if axis is not None:
                d = b.sub(a)
                if d.Length < 1e-9 or abs(abs(d.normalize().dot(axis)) - 1) > 1e-6:
                    continue
            ok = True
            for comp, val in (("x", x), ("y", y), ("z", z)):
                if val is not None and (abs(getattr(a, comp) - val) > tol or abs(getattr(b, comp) - val) > tol):
                    ok = False
            if ok:
                out.append(i)
        if not out:
            raise ValueError(f"no straight edges of {obj.Name} with eixo={eixo} x={x} y={y} z={z}; "
                             f"part bounding box: {obj.Shape.BoundBox}")
        return out

    def arredonda(self, obj, raio, arestas_n, nome="Arredondado"):
        """Create a fixed-radius Part::Fillet on the specified edges (numbers from arestas()). Return the object."""
        obj = self._obj(obj)
        doc = self.ns.get("doc") or App.ActiveDocument
        if isinstance(arestas_n, int):
            arestas_n = [arestas_n]
        n_edges = len(obj.Shape.Edges)
        bad = [n for n in arestas_n if not isinstance(n, int) or not 1 <= n <= n_edges]
        if bad or not arestas_n:
            raise ValueError(f"invalid edge numbers {bad or arestas_n}: {obj.Name} has edges 1 to {n_edges}; "
                             "use arestas(obj, eixo=..., x=/y=/z=...) to find the numbers")
        if isinstance(raio, str):                 # Parameter name: use the current spreadsheet value.
            sh = self.sheet(doc)
            alias = find_alias(sh, raio) if sh is not None else None
            if alias is None:
                raise ValueError(f"'{raio}' is not a parameter; pass a number (e.g. 10) or create it with param()")
            raio = getattr(sh, alias)
        f = doc.addObject("Part::Fillet", nome)
        if nome == "Arredondado":
            f.Label = "Fillet"
        f.Base = obj
        r = float(getattr(raio, "Value", raio))
        f.Edges = [(n, r, r) for n in arestas_n]
        return f

    def set_parameter(self, nome, valor, descricao=""):
        doc = self._turn_doc()
        mtime = _mtime(doc.FileName)
        backup = self._backup(doc)
        known = find_alias(self.sheet(doc), nome) is not None
        broken_before = {o.Name for o in doc.Objects if object_error(o)}
        ns_before = dict(self.ns)
        step = self._open_step(doc, f"Chat CAD: {make_alias(nome)} = {valor}")
        try:
            self.ns["doc"] = doc
            ref = self.param(nome, valor, descricao)
            doc.recompute()
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise ValueError('tool call cancelled')
            broken = [o for o in doc.Objects if o.Name not in broken_before and object_error(o)]
            if broken:                        # E.g. a hole larger than the plate: do not apply.
                raise ValueError("this value breaks the part: " + "; ".join(
                    f"{o.Name}: {object_error(o)}{error_hint(object_error(o))}" for o in broken[:3]))
        except Exception as e:
            self._close_step(step, abort=True)
            try:
                doc.recompute()
            except Exception:
                pass
            self._restore_ns(ns_before)       # param() had already stored the rejected value in the variable.
            self._drop_backup(backup, doc.FileName, mtime)
            return False, f"ERROR: {_err_text(e)}. Nothing changed.", []
        changed = self._close_step(step, abort=False)
        backup_note = self._mark_changed(changed)
        if not changed:
            self._drop_backup(backup, doc.FileName, mtime)
        alias = ref.split(".", 1)[1]          # The actual alias ("h_p", user spreadsheet alias...).
        head = f"{'Updated' if known else 'Created'} {ref} = {_fmt_q(getattr(self.sheet(doc), alias))}."
        if not known:
            head += " (New parameter: bind it to a property with liga.)"
        if backup_note:
            head += " " + backup_note
        return True, head + "\n" + self.verification(doc), []

    # --- Image ---
    def screenshot(self, vista="isometrica", size=768, keep_camera=True):
        """PNG of the 3D view (fit, capture offscreen and restore the user's camera)."""
        if Gui is None:
            return None, "no graphical interface"
        try:
            view = Gui.activeView()
        except Exception:
            view = None
        if view is None or not hasattr(view, "saveImage"):
            return None, "the front tab is not a 3D view"
        cam = view.getCamera() if keep_camera else None
        anim = False
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            if hasattr(view, "isAnimationEnabled") and hasattr(view, "setAnimationEnabled"):
                # With navigation animation enabled, viewIsometric/fitAll only start moving the camera:
                # The capture would use the user's camera, and animation would move the view after setCamera.
                anim = bool(view.isAnimationEnabled())
                if anim:
                    view.setAnimationEnabled(False)
            getattr(view, {"frente": "viewFront", "topo": "viewTop", "direita": "viewRight"}
                    .get(vista, "viewIsometric"))()
            view.fitAll()
            w, h = view.getSize()
            k = min(1.0, size / max(w, h, 1))
            if os.environ.get("WAYLAND_DISPLAY"):           # Offscreen captures are black on Wayland.
                Gui.updateGui()
                view.saveImage(path, int(w * k), int(h * k), "Current", "Framebuffer")
            else:
                view.saveImage(path, int(w * k), int(h * k), "Current")
            with open(path, "rb") as f:
                return f.read(), ""
        except Exception as e:
            return None, f"could not capture the view: {_err_text(e)}"
        finally:
            if cam:
                try:
                    view.setCamera(cam)
                except Exception:
                    pass
            if anim:
                try:
                    view.setAnimationEnabled(True)
                except Exception:
                    pass
            try:
                os.remove(path)
            except OSError:
                pass


def _linked_objects(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        out = []
        for v in value:
            out += _linked_objects(v)
        return out
    if hasattr(value, "TypeId"):
        return [value]
    return []


def _in_body(o):
    try:
        parent = o.getParentGeoFeatureGroup()
        return parent is not None and parent.TypeId == "PartDesign::Body"
    except Exception:
        return False
