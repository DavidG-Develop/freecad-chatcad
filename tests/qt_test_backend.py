# Modified 2026-11-30: managed-process test isolation; English-first translation; original project by Vittuu.
# Modified 2026-11-30: stub the bundled Codex adapter in command tests.
"""Test chatcad_backend (AuthCheck, ClaudeRunner, CLI arguments) with fake executables
(a Python script that prints JSON lines), without any real CLI.
Run with FreeCAD Python (includes PySide6), without launching FreeCAD:
  QT_QPA_PLATFORM=offscreen "<FreeCAD Python>" -I tests/qt_test_backend.py
"""
import os
import shutil
import sys
import tempfile
import time
import traceback
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore  # noqa: E402

import chatcad_backend as B  # noqa: E402

APP = QtCore.QCoreApplication(sys.argv)
RESULTS = []
TMP = tempfile.mkdtemp(prefix="chatcad_backend_test_")
MISSING_EXE = os.path.join(TMP, "nao_existe", "cli_inexistente.exe")

# Outside FreeCAD: do not import FreeCAD.
B.clean_path = lambda path: path
B.mcp_server_cmd = lambda *_: ("python3", ["-c", "# Test adapter argument only", "private-bridge.json"])
B.attachments_dir = lambda: os.path.join(TMP, "anexos")
os.makedirs(os.path.join(TMP, "anexos"), exist_ok=True)

FAKE = os.path.join(TMP, "fake_cli.py")
with open(FAKE, "w", encoding="utf-8") as f:
    f.write(r'''
import json, sys, time
mode = sys.argv[1]
if mode.startswith("auth"):                 # auth <delay> <logged-in 0/1>
    time.sleep(float(sys.argv[2]))
    print(json.dumps({"loggedIn": sys.argv[3] == "1"}))
elif mode == "turn":                        # Turn returning a session.
    print(json.dumps({"type": "init", "session": "sess-1"}))
    print(json.dumps({"type": "result", "text": "ok"}))
elif mode == "fail":                        # Exit with an error before receiving a session.
    sys.stderr.write("not logged in\n")
    sys.exit(1)
''')


def check(name, cond, info=""):
    RESULTS.append((name, bool(cond), info))


def wait(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        APP.processEvents(QtCore.QEventLoop.AllEvents, 50)
        time.sleep(0.005)
    return cond()


def pump(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        APP.processEvents(QtCore.QEventLoop.AllEvents, 50)
        time.sleep(0.005)


class FakeCli(B.Provider):
    """Fake CLI provider: the "executable" is Python running fake_cli.py."""

    def __init__(self, key, delay=0.0, logged=True, exe=None):
        self.key, self.name = "fake_" + key, key  # Never resolve or launch a real installed provider.
        self.delay, self.logged = delay, logged
        self._exe = exe or sys.executable
        self.auth_calls = 0
        self.mode = "turn"
        self.first_turns = []

    def exe(self):
        return self._exe

    def auth_args(self):
        return ["-I", FAKE, "auth", str(self.delay), "1" if self.logged else "0"]

    def auth_ok(self, out):
        self.auth_calls += 1
        return B.ClaudeProvider().auth_ok(out)

    def build(self, prompt, model, plan, session, first_turn, cwd, images=()):
        self.first_turns.append(first_turn)
        return ["-I", FAKE, self.mode], {}, prompt

    def handle(self, ev, sink):
        if ev.get("type") == "init":
            sink.session(ev.get("session"))
        elif ev.get("type") == "result":
            sink.done(False, ev.get("text", ""))


class NoAuth:
    """Provider without auth_ok (like local AI): must never receive another provider's result."""
    key = name = "noauth"

    def exe(self):
        return sys.executable

    def auth_args(self):
        return None


def auth_log():
    auth = B.AuthCheck()
    log = []
    auth.finished.connect(lambda ok, msg: log.append((ok, msg)))
    return auth, log


# ---------------------------------------------------------------------------

def test_auth_overlap():
    # C13/C18: replace a slow check with a fast one; the slow one must emit nothing.
    slow = FakeCli("slow", delay=1.5, logged=False)
    fast = FakeCli("fast", delay=0.0, logged=True)
    auth, log = auth_log()
    auth.run(slow)
    first_proc = auth.proc
    auth.run(fast)
    check("auth: only the current check responds", wait(lambda: log) and log == [(True, "")], log)
    pump(2.5)
    check("auth: the old check does not emit later", log == [(True, "")], log)
    check("auth: the old provider is never queried", slow.auth_calls == 0, slow.auth_calls)
    check("auth: old process detached", auth.proc is None and first_proc is not auth.proc)


def test_auth_switch_to_provider_without_auth_ok():
    # C18 (a): CLI check in progress, then switch to a provider without auth_ok.
    slow = FakeCli("slow", delay=1.0)
    auth, log = auth_log()
    auth.run(slow)
    auth.run(NoAuth())
    pump(2.0)
    check("auth: switching to a provider without auth_ok does not fail or mix results", log == [(True, "")], log)
    check("auth: replaced provider auth_ok is not called", slow.auth_calls == 0, slow.auth_calls)


def test_auth_stale_catalog():
    # C13/C18 (b): local AI catalog completes after switching to a CLI.
    class FakeCatalog(QtCore.QObject):
        ready = QtCore.Signal(bool, str)

        def __init__(self, prov, parent=None):
            super().__init__(parent)
            self.prov = prov

        def refresh(self):
            QtCore.QTimer.singleShot(400, self, lambda: self.ready.emit(True, "Fake Ollama"))

    class FakeLocal:
        key, name, in_process = "local", "Local AI", True

    real = sys.modules.get("chatcad_local")
    sys.modules["chatcad_local"] = types.SimpleNamespace(Catalog=FakeCatalog)
    try:
        local = FakeLocal()
        auth, log = auth_log()
        auth.run(local)
        check("auth: local catalog responds normally", wait(lambda: log) and log == [(True, "Fake Ollama")], log)
        log.clear()
        auth.run(local)
        auth.run(FakeCli("claude", delay=0.0, logged=False))
        wait(lambda: log)
        pump(1.0)
        check("auth: old catalog is not reported as a CLI result",
              log == [(False, "claude is not logged in.")], log)
        log.clear()
        auth.run(local)                       # Back to local AI: the same catalog is valid again.
        check("auth: catalog becomes valid again after returning to local AI",
              wait(lambda: log) and log == [(True, "Fake Ollama")], log)
    finally:
        if real is not None:
            sys.modules["chatcad_local"] = real
        else:
            sys.modules.pop("chatcad_local", None)


def test_auth_failed_to_start():
    # C15: FailedToStart during checking must not leave "checking…" forever.
    auth, log = auth_log()
    auth.run(FakeCli("broken", exe=MISSING_EXE))
    ok = wait(lambda: log, 5.0)
    check("auth: startup failure emits finished(False, ...)",
          ok and log[0][0] is False and log[0][1].startswith("Could not start broken"), log)
    check("auth: failed process is released", auth.proc is None)


def runner_log(prov):
    runner = B.ClaudeRunner()
    runner.prov = prov
    log = []
    runner.finished.connect(lambda d: log.append(("finished", d)))
    runner.failed.connect(lambda m: log.append(("failed", m)))
    runner.idle.connect(lambda: log.append(("idle",)))
    return runner, log


def test_runner_failed_to_start():
    # C15: a turn process fails to start => failed() in English, no hanging request.
    prov = FakeCli("broken", exe=MISSING_EXE)
    runner, log = runner_log(prov)
    runner.send("hello")
    ok = wait(lambda: log, 5.0)
    check("runner: startup failure emits failed",
          ok and log[0][0] == "failed" and log[0][1].startswith("Could not start broken"), log)
    check("runner: does not stay busy", not runner.busy())
    check("runner: failed startup does not count as a turn", runner.turns == 0, runner.turns)
    pump(0.5)
    check("runner: no extra events after failure", len(log) == 1, log)


def test_runner_normal_turn_and_first_turn():
    # Check send() + C14: first_turn depends on the absence of a session, not the turn counter.
    prov = FakeCli("fake")
    runner, log = runner_log(prov)
    prov.mode = "fail"
    runner.send("hello")
    wait(lambda: any(e[0] == "failed" for e in log))
    runner.send("again")
    wait(lambda: sum(e[0] == "failed" for e in log) >= 2)
    check("runner: failure without a session => next turn is still the first",
          prov.first_turns == [True, True], prov.first_turns)
    prov.mode = "turn"
    log.clear()
    runner.send("try again now")
    ok = wait(lambda: any(e[0] == "idle" for e in log))
    check("runner: normal turn ends with finished + idle",
          ok and log[0] == ("finished", {"is_error": False, "result": "ok"}), log)
    check("runner: session captured", runner.session_id == "sess-1", runner.session_id)
    runner.send("continue")
    wait(lambda: sum(e[0] == "idle" for e in log) >= 2)
    check("runner: with a session this is no longer the first turn",
          prov.first_turns == [True, True, True, False], prov.first_turns)


def test_agy_session_from_step_update():
    # C14: the conversation ID also arrives in step_update.
    runner = B.ClaudeRunner()
    B.AntigravityProvider().handle({"event": "step_update", "step_update": {
        "conversation_id": "conv-9", "step_index": 0, "step_type": "agent_response", "text_delta": "Hello"}}, runner)
    check("agy: step_update stores conversation_id", runner.session_id == "conv-9", runner.session_id)
    args, _, _ = B.AntigravityProvider().build("do it", "", False, None, True, None)
    check("agy: first turn includes SYSTEM_PROMPT", args[1].startswith(B.SYSTEM_PROMPT))
    args, _, _ = B.AntigravityProvider().build("do it", "", False, "conv-9", False, None)
    check("agy: resumed turn does not repeat SYSTEM_PROMPT", not args[1].startswith(B.SYSTEM_PROMPT))


def test_codex_sandbox_every_turn():
    # C32: read-only sandbox also for "exec resume".
    codex = B.CodexProvider()
    first, _, _ = codex.build("hello", "", False, None, True, TMP)
    resumed, _, _ = codex.build("hello", "", False, "thread-1", False, TMP)
    for label, args in (("first turn", first), ("resumed", resumed)):
        pairs = list(zip(args, args[1:]))
        check(f"codex: sandbox read-only no {label}", ("-c", 'sandbox_mode="read-only"') in pairs, args)
        check(f"codex: no -s in {label}", "-s" not in args, args)
    check("codex: resumed turn ends with <session> -", resumed[-2:] == ["thread-1", "-"], resumed[-3:])
    check("codex: -C only on the first turn", "-C" in first and "-C" not in resumed)


def test_codex_images_with_commas():
    # C33: one -i pair per image; a path with commas becomes a copy without commas.
    folder = os.path.join(TMP, "fotos, junho")
    os.makedirs(folder, exist_ok=True)
    a = os.path.join(folder, "vista frontal, v2.png")
    b = os.path.join(TMP, "simples.png")
    for path, data in ((a, b"PNG-A"), (b, b"PNG-B")):
        with open(path, "wb") as f:
            f.write(data)
    args, _, _ = B.CodexProvider().build("hello", "", False, None, True, None, [a, b])
    values = [args[i + 1] for i, v in enumerate(args) if v == "-i"]
    check("codex: one -i per image", len(values) == 2, values)
    check("codex: no -i values contain commas", all("," not in v for v in values), values)
    check("codex: path without commas is unchanged", values[1] == b, values)
    try:
        with open(values[0], "rb") as f:
            same = f.read() == b"PNG-A"
    except OSError:
        same = False
    check("codex: copy has the same content", same, values[0])
    check("codex: copy goes to the attachments folder",
          os.path.dirname(values[0]) == B.attachments_dir(), values[0])
    again = B._comma_free(a)
    check("codex: two copies in the same second do not overwrite each other", again != values[0], (again, values[0]))
    check("codex: -i immediately follows exec", args[:2] == ["exec", "-i"], args[:3])


def test_local_selection_flag():
    # C17: the runner forwards the "Ignoring" chip choice to the local agent (local AI builds context).
    class FakeLocal:
        key, name, in_process = "local", "Local AI", True

    calls = []

    class FakeAgent:
        def send(self, prompt, **kw):
            calls.append((prompt, kw))

    runner = B.ClaudeRunner()
    runner.prov = FakeLocal()
    runner._local = lambda: FakeAgent()
    runner.send("hello", model="m", use_selection=False)
    runner.send("again", model="m")
    check("runner: use_selection=False reaches the local agent",
          [kw.get("use_selection") for _, kw in calls] == [False, True], calls)


def run_all():
    for test in (test_auth_overlap, test_auth_switch_to_provider_without_auth_ok, test_auth_stale_catalog,
                 test_auth_failed_to_start, test_runner_failed_to_start,
                 test_runner_normal_turn_and_first_turn, test_agy_session_from_step_update,
                 test_codex_sandbox_every_turn, test_codex_images_with_commas, test_local_selection_flag):
        try:
            test()
        except Exception:
            RESULTS.append((test.__name__ + " (crash)", False, traceback.format_exc()))


try:
    run_all()
finally:
    pump(0.2)
    shutil.rmtree(TMP, ignore_errors=True)

for name, ok, info in RESULTS:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "\n    " + str(info)[:1500]))
print(f"\n{sum(ok for _, ok, _ in RESULTS)}/{len(RESULTS)} ok")
sys.exit(0 if all(ok for _, ok, _ in RESULTS) else 1)
