# Modified 2026-11-30: English-first translation and compatibility updates; original project by Vittuu.
"""End-to-end: real Ollama + real tools + Qt loop, in freecadcmd (without a window).
  Set FREECAD_USER_HOME=<temporary folder> and CHATCAD_TESTS=<repo>/tests.
  Set CHATCAD_MODEL=qwen3:8b and optionally CHATCAD_PROMPT=...
  freecadcmd -c "exec(open(r\'<repo>/tests/live_e2e.py\', encoding=\'utf-8\').read())"
Deliberately slow on CPU: 3-10 min. Writes tests/live_result_<model>.txt for the README."""
import json
import os
import sys
import time
import traceback

HERE = os.environ["CHATCAD_TESTS"]
sys.path.insert(0, os.path.dirname(HERE))

import FreeCAD as App  # noqa: E402
from PySide import QtCore  # noqa: E402

import chatcad_fctools as T  # noqa: E402
import chatcad_local as LC  # noqa: E402

MODEL = os.environ.get("CHATCAD_MODEL", "qwen3:8b")
PROMPT = os.environ.get("CHATCAD_PROMPT",
                        "Create a cylinder 40 mm in diameter and 15 mm high with a central 10 mm hole.")
OUT = os.path.join(HERE, f"live_result_{MODEL.replace(':', '_')}.txt")
app = QtCore.QCoreApplication.instance() or QtCore.QCoreApplication([])
lines = []


def log(*a):
    lines.append(" ".join(str(x) for x in a))


def pump(cond, timeout):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        app.processEvents(QtCore.QEventLoop.AllEvents, 100)
        time.sleep(0.01)
    return cond()


try:
    doc = App.newDocument("Peca")
    doc.UndoMode = 1
    prov = LC.LocalProvider(LC.Settings(store={"model": MODEL, "think": "off"}))
    cat = LC.Catalog(prov)
    got = []
    cat.ready.connect(lambda ok, msg: got.append((ok, msg)))
    cat.refresh()
    pump(lambda: got, 30)
    log("catalog:", got, [v for _, v in prov.models()])
    agent = LC.LocalAgent(prov, tools=T.FreeCADTools())
    t0 = time.monotonic()
    events = []
    agent.textDelta.connect(lambda s: events.append(("text", s)))
    agent.toolStarted.connect(lambda i, n, a: events.append(("start", round(time.monotonic() - t0), n,
                                                             (a.get("code") or "")[:2000])))
    agent.toolFinished.connect(lambda i, e, im: events.append(("end", round(time.monotonic() - t0), i, e)))
    agent.finished.connect(lambda r: events.append(("finished", round(time.monotonic() - t0))))
    agent.failed.connect(lambda m: events.append(("failed", m)))
    agent.prewarm(MODEL)
    pump(lambda: not agent.warm.busy(), 600)
    log(f"prewarm: {time.monotonic() - t0:.0f}s")
    t0 = time.monotonic()
    agent.send(PROMPT, model=MODEL)
    pump(lambda: any(e[0] in ("finished", "failed") for e in events), 1500)
    log(f"turn: {time.monotonic() - t0:.0f}s, steps: {agent._steps}")
    for step, info in agent.stats:
        log(f"  step {step}: prompt {info['prompt_tokens']} tok (cache {info['cached_tokens']}) "
            f"{info.get('prompt_s', 0):.0f}s, output {info['output_tokens']} tok {info.get('output_s', 0):.0f}s, "
            f"load {info.get('load_s', 0):.0f}s")
    text = "".join(e[1] for e in events if e[0] == "text")
    for e in events:
        if e[0] != "text":
            log("  ", e)
    log("answer:", text)
    for m in agent.messages:
        if m["role"] == "tool":
            log("tool result:", m["content"][:700].replace("\n", " | "))
    finals = T.FreeCADTools().final_parts(doc)
    log("final parts:", [(o.Name, o.Shape.isValid(), len(o.Shape.Solids),
                           round(o.Shape.BoundBox.XLength, 2), round(o.Shape.Volume)) for o in finals])
    log("parameters:", T.FreeCADTools().params_text(doc))
    log("undo:", doc.UndoNames)
except Exception:
    log(traceback.format_exc())

with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
