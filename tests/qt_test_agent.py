# Modified 2026-11-30: English-first translation and compatibility updates; original project by Vittuu.
"""Test the agent loop (real Qt + HTTP) against a fake server that mimics Ollama.
Run with FreeCAD Python (includes PySide6), without launching FreeCAD:
  QT_QPA_PLATFORM=offscreen "<FreeCAD Python>" -I tests/qt_test_agent.py
"""
import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtGui  # noqa: E402

import chatcad_llm as L  # noqa: E402
import chatcad_local as LC  # noqa: E402

APP = QtGui.QGuiApplication(sys.argv)
RESULTS = []


def check(name, cond, info=""):
    RESULTS.append((name, bool(cond), info))


# ---------------------------------------------------------------------------
# Fake server
# ---------------------------------------------------------------------------

class Script:
    responses = []      # [(status, [JSON lines], delay_per_line)]
    requests = []
    disconnects = 0


def line(msg=None, done=False, **extra):
    ev = {"model": "m", "message": {"role": "assistant", "content": "", **(msg or {})}, "done": done}
    if done:
        ev.update(done_reason="stop", prompt_eval_count=10, eval_count=5)
    ev.update(extra)
    return ev


def text_reply(text):
    words = text.split(" ")
    pieces = [w + " " for w in words[:-1]] + words[-1:]
    return (200, [line({"content": w}) for w in pieces] + [line(done=True)], 0.01)


def tool_reply(name, args, cid="call_1"):
    return (200, [line({"tool_calls": [{"id": cid, "function": {"name": name, "arguments": args}}]}),
                  line(done=True)], 0.01)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, status=200):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/version":
            return self._json({"version": "0.40.2"})
        if self.path == "/api/tags":
            return self._json({"models": [{"name": "qwen3:8b"}, {"name": "gemma3:4b"}, {"name": "qwen2.5:7b"}]})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path == "/api/show":
            caps = {"qwen3:8b": (["completion", "tools", "thinking"], {"values": [False, True]}),
                    "gemma3:4b": (["completion", "vision"], None),
                    "qwen2.5:7b": (["completion", "tools"], None)}[body["model"]]
            return self._json({"capabilities": caps[0], "thinking": caps[1], "details": {"parameter_size": "8B"},
                               "model_info": {"x.context_length": 40960}})
        Script.requests.append(body)
        if not Script.responses:
            return self._json({"error": "no scripted response"}, 500)
        status, lines, delay = Script.responses.pop(0)
        if body.get("stream") is False:
            time.sleep(delay)
            try:
                return self._json(lines[0], status)
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                Script.disconnects += 1
                return
        self.send_response(status)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        try:
            for ev in lines:
                self.wfile.write((json.dumps(ev) + "\n").encode())
                self.wfile.flush()
                time.sleep(delay)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            Script.disconnects += 1


SERVER = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"


# ---------------------------------------------------------------------------
# Fake tools (real FreeCAD is tested in fc_test_tools.py)
# ---------------------------------------------------------------------------

class FakeTools:
    def __init__(self):
        self.calls = []
        self.turn = None

    def reset(self):
        self.calls = []

    def begin_turn(self, text, backup=True, selection=True):
        self.turn = {"changed": False, "selection": selection}

    def end_turn(self, save=True):
        return "Document saved."

    selected = ""         # The "user" selection in FreeCAD (included in context unless ignored).

    def context_text(self):
        ctx = "Active document: Teste (unsaved)\nEmpty document."
        if FakeTools.selected and (self.turn or {}).get("selection", True):
            ctx += "\nUser selection:\n- " + FakeTools.selected
        return ctx

    problems = ""         # Current "document" problems (same format as final_warnings).
    effects = {}          # run_python code -> new value of problems.
    during = None         # Called inside a tool (simulates Gui.updateGui pumping events).

    def final_warnings(self):
        if not (self.turn and self.turn.get("changed")):
            return ""
        return FakeTools.problems

    def screenshot(self, vista="isometrica"):
        return b"\x89PNG fake", ""

    def dispatch(self, name, args):
        self.calls.append((name, args))
        if name == "run_python" and args.get("code") == "reenter" and FakeTools.during:
            hook, FakeTools.during = FakeTools.during, None
            hook()
        if name == "run_python" and args.get("code") == "failure":
            return False, "ERROR: NameError: 'x' is not a parameter", []
        if name == "run_python" and args.get("code") == "failure2":
            return False, "ERROR: TypeError: another error", []
        if name in ("run_python", "set_parameter"):
            self.turn["changed"] = True
            if args.get("code") in FakeTools.effects:
                FakeTools.problems = FakeTools.effects[args["code"]]
            return True, "OK (0.1 s).\nVerification: Peca: single valid solid", []
        return True, f"result of {name}", []


def make_agent(**cfg):
    prov = LC.LocalProvider(LC.Settings(store=dict(base_url=BASE, **cfg)))
    cat = LC.Catalog(prov)
    got = []
    cat.ready.connect(lambda ok, msg: got.append((ok, msg)))
    cat.refresh()
    wait(lambda: got)
    agent = LC.LocalAgent(prov, tools=FakeTools())
    log = []
    agent.textDelta.connect(lambda s: log.append(("text", s)))
    agent.toolStarted.connect(lambda i, n, a: log.append(("start", i, n, a)))
    agent.toolFinished.connect(lambda i, e, imgs: log.append(("end", i, e, len(imgs))))
    agent.turnBreak.connect(lambda: log.append(("break",)))
    agent.finished.connect(lambda r: log.append(("finished", r)))
    agent.failed.connect(lambda m: log.append(("failed", m)))
    return prov, agent, log, got


def wait(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        APP.processEvents(QtCore.QEventLoop.AllEvents, 50)
        time.sleep(0.005)
    return cond()


def ended(log):
    return lambda: any(e[0] in ("finished", "failed") for e in log)


def text_of(log):
    return "".join(e[1] for e in log if e[0] == "text")


def turn_nudges(agent):
    """Nudges from the last turn only (after the last real user request)."""
    start = max(i for i, m in enumerate(agent.messages) if m["role"] == "user" and not m.get("_nudge"))
    return [m["content"] for m in agent.messages[start:] if m.get("_nudge")]


def history_ok(messages):
    """A tool message follows assistant tool_calls (or another tool); every call has a result."""
    for prev, m in zip(messages, messages[1:]):
        if m["role"] == "tool" and not (prev["role"] == "tool" or prev.get("tool_calls")):
            return False
    called = {c["id"] for m in messages for c in m.get("tool_calls") or []}
    answered = {m.get("tool_call_id") for m in messages if m["role"] == "tool"}
    return called <= answered


def run_all():
    # Catalog: version, models with tool support, vision flag.
    prov, agent, log, got = make_agent()
    check("catalog_ok", got and got[0][0] and "Ollama 0.40.2" in got[0][1], got)
    check("catalog_rank", [v for _, v in prov.models()] == ["qwen3:8b", "qwen2.5:7b"], prov.models())
    check("vision_auto", prov.vision_model("qwen3:8b") == "gemma3:4b", prov.vision_model("qwen3:8b"))

    # 1. Tool -> final answer; signals in order and valid history.
    Script.requests.clear()
    Script.responses[:] = [tool_reply("run_python", {"code": "x = 1", "resumo": "test"}),
                           text_reply("Done: I created the part.")]
    agent.send("create a cube", model="qwen3:8b")
    check("basic_ended", wait(ended(log)), log)
    kinds = [e[0] if e[0] != "start" else ("start:" + e[2]) for e in log]
    check("basic_sequence",
          kinds[:2] == ["start:run_python", "end"] and "break" in kinds and kinds[-3:] == ["start:view_screenshot", "end", "finished"],
          kinds)
    check("basic_text", text_of(log) == "Done: I created the part.", text_of(log))
    roles = [m["role"] for m in agent.messages]
    check("basic_history", roles == ["system", "user", "assistant", "tool", "assistant"], roles)
    second = Script.requests[1]["messages"]
    check("tool_msg_sent", second[3]["role"] == "tool" and second[3]["tool_name"] == "run_python", second[3])
    check("context_injected", L.CONTEXT_MARK in Script.requests[0]["messages"][1]["content"],
          Script.requests[0]["messages"][1]["content"])
    check("options_fixed", Script.requests[0]["options"] == Script.requests[1]["options"]
          and Script.requests[0]["think"] is False, Script.requests[0].get("options"))
    check("prefix_stable", Script.requests[0]["messages"][:2] == Script.requests[1]["messages"][:2])

    # 2. Malformed call JSON (server error) -> request again and continue.
    log.clear()
    Script.responses[:] = [(500, [{"error": "error parsing tool call: raw='{\"code\": \"x'"}], 0),
                           tool_reply("run_python", {"code": "y = 2"}, "call_2"),
                           text_reply("Done.")]
    agent.send("one more", model="qwen3:8b")
    wait(ended(log))
    check("badjson_retry", log[-1][0] == "finished" and agent.tools().calls[-1] == ("run_python", {"code": "y = 2"}), log)
    check("badjson_nudge", any(m.get("_nudge") for m in agent.messages))

    # 3. Tool call written as text: execute without displaying it in chat.
    log.clear()
    Script.responses[:] = [text_reply('<tool_call> {"name": "get_document", "arguments": {}} </tool_call>'),
                           text_reply("The document is empty.")]
    agent.send("what is here?", model="qwen3:8b")
    wait(ended(log))
    check("textcall_exec", agent.tools().calls[-1][0] == "get_document", agent.tools().calls[-1])
    check("textcall_hidden", "tool_call" not in text_of(log), text_of(log))

    # 4. Model shows code instead of calling a tool (actual qwen2.5:7b case): execute as run_python;
    # Hide the code block in chat, even when it arrives in chunks.
    log.clear()
    shown = "I will create:\n```python\ncaixa = doc.addObject('Part::Box', 'Caixa')\n```\nDone."
    Script.responses[:] = [(200, [line({"content": shown[i:i + 4]}) for i in range(0, len(shown), 4)]
                            + [line(done=True)], 0),
                           text_reply("I created the box.")]
    agent.send("a box", model="qwen3:8b")
    wait(ended(log))
    last = agent.tools().calls[-1]
    check("code_block_autorun", last[0] == "run_python" and last[1]["code"] == "caixa = doc.addObject('Part::Box', 'Caixa')",
          last)
    check("code_block_hidden", "addObject" not in text_of(log) and "```" not in text_of(log)
          and "I will create:" in text_of(log), text_of(log))

    # 5. Plan mode blocks mutating tools.
    log.clear()
    Script.responses[:] = [tool_reply("run_python", {"code": "z = 3"}, "call_5"), text_reply("Proposta: ...")]
    n_calls = len(agent.tools().calls)
    agent.send("plan it", model="qwen3:8b", plan=True)
    wait(ended(log))
    ends = [e for e in log if e[0] == "end"]
    check("plan_blocked", len(agent.tools().calls) == n_calls and ends and ends[0][2] is True, log)
    check("plan_prompt", Script.requests[-2]["messages"][-1]["content"].startswith("[Plan mode]")
          or any(m["content"].startswith("[Plan mode]") for m in Script.requests[-2]["messages"] if m["role"] == "user"))

    # 6. Step limit.
    prov2, agent2, log2, _ = make_agent(max_steps=2)
    Script.responses[:] = [tool_reply("get_document", {}, f"c{i}") for i in range(2)]
    agent2.send("loop", model="qwen3:8b")
    wait(ended(log2))
    check("max_steps", "Stopped after 2 steps" in text_of(log2) and log2[-1][0] == "finished", log2)

    # 7. Reasoning becomes a "Thinking" row before the text.
    log.clear()
    Script.responses[:] = [(200, [line({"thinking": "hmm "}), line({"thinking": "ok"}), line({"content": "Hello"}),
                                  line(done=True)], 0.01)]
    agent.send("hello", model="qwen3:8b")
    wait(ended(log))
    names = [e[2] for e in log if e[0] == "start"]
    check("thinking_row", names[:1] == ["thinking"] and agent.messages[-1].get("thinking") is None, log)

    # 8. Stop mid-stream: no "finished", server sees disconnection, history sealed.
    log.clear()
    Script.disconnects = 0
    Script.responses[:] = [(200, [line({"content":  "word "})] * 200 + [line(done=True)], 0.05)]
    agent.send("long text", model="qwen3:8b")
    wait(lambda: any(e[0] == "text" for e in log))
    agent.stop()
    wait(lambda: Script.disconnects > 0, 5)
    APP.processEvents()
    check("stop_no_finished", not any(e[0] in ("finished", "failed") for e in log) and not agent.busy(), log[-3:])
    check("stop_server_disconnect", Script.disconnects > 0, Script.disconnects)
    check("stop_history", agent.messages[-1]["role"] == "assistant" and "interrupted" in agent.messages[-1]["content"],
          agent.messages[-1])

    # 9. Stop with pending tool_calls: add "not executed" results.
    log.clear()
    Script.responses[:] = [(200, [line({"tool_calls": [
        {"id": "a", "function": {"name": "get_document", "arguments": {}}},
        {"id": "b", "function": {"name": "get_document", "arguments": {}}}]}), line(done=True)], 0)]
    agent.send("two", model="qwen3:8b")
    wait(lambda: any(e[0] == "start" for e in log))
    agent.stop()
    called = {c["id"] for m in agent.messages for c in m.get("tool_calls") or []}
    answered = {m["tool_call_id"] for m in agent.messages if m["role"] == "tool"}
    check("stop_pairs", called <= answered, (called, answered))

    # 10. Vision bridge: gemma describes the image; include the description in the tool model request.
    log.clear()
    img_path = os.path.join(HERE, "_tmp_img.png")
    img = QtGui.QImage(64, 48, QtGui.QImage.Format_RGB32)
    img.fill(QtGui.QColor("red"))
    img.save(img_path)
    Script.requests.clear()
    Script.responses[:] = [(200, [{"message": {"role": "assistant", "content": "A red rectangle, 60 mm."}}], 0),
                           text_reply("Entendi a imagem.")]
    agent.send("look", model="qwen3:8b", images=[img_path])
    wait(ended(log))
    os.remove(img_path)
    check("vision_first_call", Script.requests[0]["model"] == "gemma3:4b" and Script.requests[0]["messages"][0]["images"],
          Script.requests[0].get("model"))
    check("vision_injected", "red rectangle" in Script.requests[1]["messages"][-1]["content"],
          Script.requests[1]["messages"][-1]["content"][-200:])
    check("vision_row", any(e[0] == "start" and e[2] == "describe_image" for e in log), log)

    # 11. Server offline.
    prov3 = LC.LocalProvider(LC.Settings(store=dict(base_url="http://127.0.0.1:9", catalog=prov.settings()["catalog"])))
    agent3 = LC.LocalAgent(prov3, tools=FakeTools())
    fails = []
    agent3.failed.connect(fails.append)
    agent3.send("hello", model="qwen3:8b")
    wait(lambda: fails)
    check("server_down", fails and "did not respond" in fails[0] and not agent3.busy(), fails)
    cat3 = LC.Catalog(prov3)
    got3 = []
    cat3.ready.connect(lambda ok, msg: got3.append((ok, msg)))
    cat3.refresh()
    wait(lambda: got3)
    check("catalog_down", got3 and got3[0][0] is False, got3)

    # 12. Repeat identical failed code: execute once, warn on the second attempt, stop on the third.
    log.clear()
    Script.responses[:] = [tool_reply("run_python", {"code": "failure"}, f"r{i}") for i in range(3)]
    before = len(agent.tools().calls)
    agent.send("repeat", model="qwen3:8b")
    wait(ended(log))
    executed = [c for c in agent.tools().calls[before:] if c[1].get("code") == "failure"]
    check("repeat_guard", len(executed) == 1 and log[-1][0] == "failed" and "repeated" in log[-1][1], log[-2:])
    sent_tool_msgs = [m["content"] for m in agent.messages if m["role"] == "tool"][-3:]
    check("repeat_warning", "exactly the same code" in sent_tool_msgs[1], sent_tool_msgs)

    # 13. Final gate: "done" with a broken part -> nudge; the model fixes it and finishes.
    log.clear()
    FakeTools.problems = ""
    FakeTools.effects = {"a = 1": "2 separate visible parts (Cilindro, Furo)", "corte = 1": ""}
    Script.responses[:] = [tool_reply("run_python", {"code": "a = 1"}, "g1"), text_reply("Done."),
                           tool_reply("run_python", {"code": "corte = 1"}, "g2"), text_reply("Now it is correct.")]
    agent.send("cylinder with a hole", model="qwen3:8b")
    wait(ended(log))
    nudges = [m["content"] for m in agent.messages if m.get("_nudge")]
    check("final_gate", log[-1][0] == "finished" and agent.tools().calls[-1][1] == {"code": "corte = 1"}
          and any("2 separate visible parts" in n for n in nudges) and "Done." not in text_of(log), text_of(log))

    # 14. Model claims "fixed" without execution (actual qwen2.5:7b case): stronger second warning;
    # If the part remains broken, the panel warns the user.
    log.clear()
    FakeTools.problems = ""
    FakeTools.effects = {"b = 1": "2 separate visible parts (Cilindro, Furo)"}
    Script.responses[:] = [tool_reply("run_python", {"code": "b = 1"}, "h1"), text_reply("Done."),
                           text_reply("Fixed."), text_reply("Fixed it again.")]
    agent.send("cylinder with a hole", model="qwen3:8b")
    wait(ended(log))
    nudges = turn_nudges(agent)
    check("gate_again", any(n.startswith("Nothing changed") for n in nudges), nudges[-2:])
    check("honest_note", "automatic check" in text_of(log) and "2 separate visible parts" in text_of(log)
          and log[-1][0] == "finished", text_of(log))

    # 14b. C1: the model explains intentionally separate parts: accept without ordering a fix.
    log.clear()
    FakeTools.problems = ""
    FakeTools.effects = {"tampa = 1": "2 separate visible parts (Caixa, Tampa)"}
    Script.requests.clear()
    Script.responses[:] = [tool_reply("run_python", {"code": "tampa = 1"}, "t1"), text_reply("Done."),
                           text_reply("The box and lid are intentionally separate for printing.")]
    agent.send("a separate box and lid for printing", model="qwen3:8b")
    wait(ended(log))
    nudges = turn_nudges(agent)
    check("gate_accepts_intentional", log[-1][0] == "finished" and len(Script.requests) == 3
          and len(nudges) == 1 and not any(n.startswith("Nothing changed") for n in nudges)
          and "intentionally" in text_of(log), (nudges, len(Script.requests), text_of(log)))

    # 14c. C1: pre-existing problems are not the model's responsibility.
    log.clear()
    FakeTools.problems = "Old: invalid shape"
    FakeTools.effects = {}
    Script.requests.clear()
    Script.responses[:] = [tool_reply("run_python", {"code": "furo = 1"}, "v1"), text_reply("Hole created.")]
    agent.send("make a hole", model="qwen3:8b")
    wait(ended(log))
    check("gate_ignores_old_problems", log[-1][0] == "finished" and not turn_nudges(agent)
          and len(Script.requests) == 2 and "Hole created." in text_of(log), (turn_nudges(agent), text_of(log)))
    # But a new problem in the same document still triggers the gate.
    log.clear()
    FakeTools.effects = {"quebra = 1": "Old: invalid shape; New: invalid shape"}
    Script.responses[:] = [tool_reply("run_python", {"code": "quebra = 1"}, "v2"), text_reply("Done."),
                           tool_reply("run_python", {"code": "conserta = 1"}, "v3"), text_reply("Consertei.")]
    FakeTools.effects["conserta = 1"] = "Old: invalid shape"
    agent.send("change the hole", model="qwen3:8b")
    wait(ended(log))
    nudges = turn_nudges(agent)
    check("gate_new_problem_only", log[-1][0] == "finished" and len(nudges) == 1 and "New:" in nudges[0]
          and "Old:" not in nudges[0], nudges)
    FakeTools.problems, FakeTools.effects = "", {}

    # 15. Response cut off mid-call by the length limit (actual qwen3:8b case with a large part):
    # Nothing executed -> request smaller steps; the model follows the instruction and finishes.
    log.clear()
    cut_reply = (200, [line({"content": ""}), line(done=True, done_reason="length")], 0.01)
    Script.requests.clear()
    Script.responses[:] = [cut_reply, tool_reply("run_python", {"code": "etapa1 = 1"}, "k1"),
                           text_reply("Done, in steps.")]
    agent.send("large bracket with many features", model="qwen3:8b")
    wait(ended(log))
    nudges = [m["content"] for m in agent.messages if m.get("_nudge")]
    check("too_long_nudge", log[-1][0] == "finished" and nudges and nudges[-1] == L.NUDGE_TOO_LONG
          and agent.tools().calls[-1][1] == {"code": "etapa1 = 1"} and "smaller steps" in text_of(log),
          (log[-3:], nudges[-1:]))
    check("too_long_sent", any(m.get("content") == L.NUDGE_TOO_LONG for m in Script.requests[1]["messages"]),
          [m["role"] for m in Script.requests[1]["messages"]])

    # 15b. qwen3.5 XML tool call leaked as text after text already displayed:
    # Execute it and never display the XML in chat.
    log.clear()
    xml = ("I will create the plate.\n<tool_call>\n<function=run_python>\n<parameter=code>\nxml_placa = 2\n"
           "</parameter>\n</function>\n</tool_call>")
    pieces = [xml[i:i + 7] for i in range(0, len(xml), 7)]
    Script.responses[:] = [(200, [line({"content": c}) for c in pieces] + [line(done=True)], 0.005),
                           text_reply("Plate created.")]
    agent.send("placa", model="qwen3:8b")
    wait(ended(log))
    check("xml_text_call_runs", log[-1][0] == "finished" and agent.tools().calls[-1][1].get("code") == "xml_placa = 2",
          agent.tools().calls[-1:])
    check("xml_text_hidden", "<function" not in text_of(log) and "<tool_call>" not in text_of(log)
          and "I will create the plate." in text_of(log), text_of(log))

    # 16. Three successive cutoffs: stop with a warning (do not loop).
    log.clear()
    Script.responses[:] = [cut_reply, cut_reply, cut_reply]
    agent.send("another huge part", model="qwen3:8b")
    wait(ended(log))
    check("too_long_gives_up", log[-1][0] == "finished" and "cut off" in text_of(log), text_of(log))

    # 18. C3: accept a previously failed call after the document changes (e.g. a missing parameter
    # was created); the repeated-call warning must quote THAT call's error.
    log.clear()
    before = len(agent.tools().calls)
    Script.responses[:] = [tool_reply("run_python", {"code": "failure"}, "f1"),
                           tool_reply("set_parameter", {"nome": "furo_d", "valor": "4"}, "f2"),
                           tool_reply("run_python", {"code": "failure"}, "f3"),
                           text_reply("Desisti.")]
    agent.send("furo", model="qwen3:8b")
    wait(ended(log))
    executed = [c for c in agent.tools().calls[before:] if c[1].get("code") == "failure"]
    check("retry_after_change", len(executed) == 2 and log[-1][0] == "finished", (executed, log[-2:]))
    log.clear()
    Script.responses[:] = [tool_reply("run_python", {"code": "failure"}, "e1"),
                           tool_reply("run_python", {"code": "failure2"}, "e2"),
                           tool_reply("run_python", {"code": "failure"}, "e3"),
                           text_reply("End.")]
    agent.send("errors", model="qwen3:8b")
    wait(ended(log))
    tool_msgs = [m["content"] for m in agent.messages if m["role"] == "tool"][-3:]
    check("repeat_quotes_own_error", "exactly the same code" in tool_msgs[2] and "NameError" in tool_msgs[2]
          and "TypeError" not in tool_msgs[2], tool_msgs)

    # 19. D1: ordinary text cut off midway does not request smaller steps (finish with a warning).
    log.clear()
    Script.requests.clear()
    prose = (200, [line({"content": "The part has a base "}), line({"content": "wide and"}),
                   line(done=True, done_reason="length")], 0.01)
    Script.responses[:] = [prose]
    agent.send("explain the part", model="qwen3:8b")
    wait(ended(log))
    check("cut_prose_no_nudge", log[-1][0] == "finished" and len(Script.requests) == 1 and not turn_nudges(agent)
          and "cut off" in text_of(log), (turn_nudges(agent), text_of(log)))

    # 20. D1: reasoning-only cutoff -> request less reasoning and disable it for the rest of the turn.
    log.clear()
    Script.requests.clear()
    prov.store.save(think="on")
    thinking_cut = (200, [line({"thinking": "hmm " * 50}), line(done=True, done_reason="length")], 0.01)
    Script.responses[:] = [thinking_cut, text_reply("Direct answer.")]
    agent.send("think carefully", model="qwen3:8b")
    wait(ended(log))
    prov.store.save(think="off")
    nudges = turn_nudges(agent)
    check("cut_thinking_think_less", log[-1][0] == "finished" and nudges == [L.NUDGE_THINK_LESS]
          and Script.requests[0].get("think") is True and Script.requests[1].get("think") is False,
          (nudges, [r.get("think") for r in Script.requests]))

    # 21. D5: user asked to SEE code: display the block in chat without executing it.
    log.clear()
    before = len(agent.tools().calls)
    code = "Here it is:\n```python\nfor o in doc.Objects:\n    doc.removeObject(o.Name)\n```"
    Script.requests.clear()
    Script.responses[:] = [text_reply(code)]
    agent.send("show the Python code to delete all objects", model="qwen3:8b")
    wait(ended(log))
    check("see_code_not_run", log[-1][0] == "finished" and len(agent.tools().calls) == before
          and "removeObject" in text_of(log) and len(Script.requests) == 1, (agent.tools().calls[before:], text_of(log)))

    # 22. C22: Llama 3.x format (<function=name>{json}</function>) executes with arguments.
    log.clear()
    Script.responses[:] = [text_reply('<function=run_python>{"code": "llama = 1"}</function>'),
                           text_reply("Done with llama.")]
    agent.send("llama plate", model="qwen3:8b")
    wait(ended(log))
    check("llama_text_call", agent.tools().calls[-1] == ("run_python", {"code": "llama = 1"})
          and "<function" not in text_of(log), agent.tools().calls[-1:])

    # 23. C21: stop during a tool and send a new request before it returns: defer the request,
    # skip the stopped turn's remaining queue and keep history valid.
    log.clear()
    Script.requests.clear()
    before = len(agent.tools().calls)
    seen = {}

    def reentrant():
        agent.stop()
        seen["busy_after_stop"] = agent.busy()
        agent.send("new request", model="qwen3:8b")
        seen["busy_after_send"] = agent.busy()
        seen["requests_during_tool"] = len(Script.requests)
    FakeTools.during = reentrant
    Script.responses[:] = [(200, [line({"tool_calls": [
        {"id": "q1", "function": {"name": "run_python", "arguments": {"code": "reenter"}}},
        {"id": "q2", "function": {"name": "run_python", "arguments": {"code": "nao_roda = 1"}}}]}),
        line(done=True)], 0.01), text_reply("New turn OK.")]
    agent.send("turn to be stopped", model="qwen3:8b")
    wait(lambda: any(e[0] == "finished" for e in log))
    wait(lambda: False, 0.3)
    codes = [c[1].get("code") for c in agent.tools().calls[before:]]
    users = [m["content"].split(L.CONTEXT_MARK)[-1] for m in agent.messages
             if m["role"] == "user" and not m.get("_nudge")]
    check("stop_in_tool_defers_send", seen.get("busy_after_send") is True and seen.get("requests_during_tool") == 1
          and codes == ["reenter"] and users[-1] == "new request" and len(Script.requests) == 2
          and sum(e[0] == "finished" for e in log) == 1 and text_of(log).endswith("New turn OK."),
          (seen, codes, len(Script.requests), text_of(log)))
    check("stop_in_tool_history", history_ok(agent.messages)
          and agent.messages[-1] == {"role": "assistant", "content": "New turn OK."},
          [(m["role"], (m.get("content") or "")[:30]) for m in agent.messages[-6:]])

    # 23b. C17: "Ignoring" chip: omit selection from local AI context (including a deferred send).
    FakeTools.selected = 'Pad "Pad" Face6'
    log.clear()
    Script.requests.clear()
    Script.responses[:] = [text_reply("With selection."), text_reply("Without selection.")]
    agent.send("use a face", model="qwen3:8b")
    wait(ended(log))
    with_sel = Script.requests[-1]["messages"][-1]["content"]
    log.clear()
    agent.send("ignore a face", model="qwen3:8b", use_selection=False)
    wait(ended(log))
    without = Script.requests[-1]["messages"][-1]["content"]
    check("selection_kept_by_default", "Face6" in with_sel, with_sel)
    check("selection_ignored_local", "Face6" not in without and "ignore a face" in without
          and agent.tools().turn["selection"] is False, without)
    log.clear()
    Script.requests.clear()

    def reentrant_ignored():
        agent.stop()
        agent.send("deferred request", model="qwen3:8b", use_selection=False)
    FakeTools.during = reentrant_ignored
    Script.responses[:] = [tool_reply("run_python", {"code": "reenter"}, "q3"), text_reply("Deferred request OK.")]
    agent.send("turn with selection", model="qwen3:8b")
    wait(lambda: any(e[0] == "finished" for e in log))
    wait(lambda: False, 0.3)
    last = Script.requests[-1]["messages"][-1]["content"] if Script.requests else ""
    check("selection_ignored_deferred", "deferred request" in last and "Face6" not in last
          and "Face6" in Script.requests[0]["messages"][-1]["content"], last)
    FakeTools.selected = ""

    # 24. C24: "Free memory" enabled: prewarm does not reload the model.
    prov5, agent5, log5, _ = make_agent(unload_after=True)
    Script.requests.clear()
    agent5.prewarm("qwen3:8b")
    check("prewarm_respects_unload", not agent5.warm.busy() and not Script.requests, Script.requests)

    # 25. C23: prewarming ANOTHER model does not delay sending (abort prewarm).
    prov6, agent6, log6, _ = make_agent()
    Script.requests.clear()
    Script.responses[:] = [(200, [{"message": {"role": "assistant", "content": ""}, "done": True}], 3.0),
                           text_reply("Hello from qwen2.5.")]
    agent6.prewarm("qwen3:8b")
    wait(lambda: len(Script.requests) == 1, 3)
    t0 = time.monotonic()
    agent6.send("hello", model="qwen2.5:7b")
    wait(ended(log6))
    check("other_model_prewarm_aborted", log6[-1][0] == "finished" and time.monotonic() - t0 < 2.0
          and Script.requests[-1]["model"] == "qwen2.5:7b" and not agent6.warm.busy(),
          (time.monotonic() - t0, [r["model"] for r in Script.requests]))

    # 26. C23: stopping while waiting for this model's prewarm aborts prewarm.
    wait(lambda: False, 3.2)                       # The server finishes the previous test's delay.
    log6.clear()
    Script.requests.clear()
    Script.responses[:] = [(200, [{"message": {"role": "assistant", "content": ""}, "done": True}], 3.0),
                           text_reply("Depois do stop.")]
    agent6.prewarm("qwen3:8b")
    wait(lambda: len(Script.requests) == 1, 3)
    agent6.send("hello", model="qwen3:8b")
    waited = agent6._after_warm is not None
    agent6.stop()
    check("stop_aborts_prewarm", waited and not agent6.warm.busy() and agent6._after_warm is None
          and not agent6.busy(), (waited, agent6.warm.busy()))
    t0 = time.monotonic()
    agent6.send("again", model="qwen3:8b")
    wait(ended(log6))
    check("send_after_stop_no_wait", log6 and log6[-1][0] == "finished" and time.monotonic() - t0 < 2.0,
          (time.monotonic() - t0, log6[-2:]))
    wait(lambda: False, 3.2)

    # 16b. "Promised but did not act" (actual qwen3.5:9b case): ends with "Now I will create..."
    # without calling a tool -> one nudge; the model executes and finishes.
    log.clear()
    Script.responses[:] = [text_reply("Box created. Now I will create the top opening."),
                           tool_reply("run_python", {"code": "abertura = 1"}, "p1"),
                           text_reply("Abertura feita.")]
    agent.send("hollow basket", model="qwen3:8b")
    wait(ended(log))
    nudges = [m["content"] for m in agent.messages if m.get("_nudge")]
    check("promise_nudge", log[-1][0] == "finished" and L.NUDGE_DO_IT in nudges
          and agent.tools().calls[-1][1].get("code") == "abertura = 1", (log[-2:], nudges[-1:]))
    # Another promise after the nudge must not loop (only one nudge per request).
    log.clear()
    Script.responses[:] = [text_reply("Now I will create the plate."), text_reply("Now I will create the plate.")]
    agent.send("placa", model="qwen3:8b")
    wait(ended(log))
    nudges = [m["content"] for m in agent.messages if m.get("_nudge")]
    check("promise_once", log[-1][0] == "finished" and nudges.count(L.NUDGE_DO_IT) == 2, nudges)

    # 17. reset clears history.
    agent.reset()
    check("reset", agent.messages == [] and not agent.busy())


try:
    run_all()
except Exception:
    RESULTS.append(("crash", False, traceback.format_exc()))

for name, ok, info in RESULTS:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "\n    " + str(info)[:1500]))
print(f"\n{sum(ok for _, ok, _ in RESULTS)}/{len(RESULTS)} ok")
SERVER.shutdown()
