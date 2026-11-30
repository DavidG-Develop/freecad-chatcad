# Created 2026-11-30: real stdlib subprocess tests. Original Chat CAD by Vittuu; LGPL-2.1.
"""Launch only disposable Python helpers, never FreeCAD, providers or an MCP server."""
import dataclasses
import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).absolute().parent.parent))
import chatcad_platform as P


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="chatcad process ü ")
        self.addCleanup(self.temp.cleanup)
        self.info = P.detect_runtime()
        self.svc = P.RuntimeService(self.info)
        self.addCleanup(self.svc.shutdown)

    def python(self, code, *args, cwd=None, env=None):
        return self.svc.command(P.Executable(sys.executable), ["-u", "-c", code, *args], cwd=cwd, overrides=env)

    def test_real_streams_unicode_spaces_cwd_environment(self):
        out, err = [], []
        code = "import os,sys; print(os.getcwd()); print(os.environ['CHATCAD_TEST_VALUE']); print(sys.argv[1]); print('error text',file=sys.stderr)"
        command = self.python(code, "ü path & literal $(no shell)", cwd=self.temp.name, env={"CHATCAD_TEST_VALUE": "custom ü"})
        owned = P.OwnedProcess(self.svc, command, out.append, err.append).start()
        result = owned.wait(5)
        self.assertEqual(result.code, 0, result)
        self.assertIn(self.temp.name, result.stdout)
        self.assertIn("custom ü", result.stdout)
        self.assertIn("$(no shell)", result.stdout)
        self.assertIn("error text", b"".join(err).decode())
        self.assertTrue(out)

    def test_interactive_stdin_without_shell(self):
        owned = P.OwnedProcess(self.svc, self.python("import sys; print(sys.stdin.readline().strip()); print(sys.stdin.read())")).start()
        owned.write("first ü\n".encode())
        owned.write(b"second")
        result = owned.wait(5)
        self.assertEqual(result.code, 0)
        self.assertIn("first ü\nsecond", result.stdout)

    def test_timeout(self):
        result = self.svc.run_command(self.python("import time; time.sleep(60)"), timeout=0.15)
        self.assertTrue(result.timed_out)
        self.assertNotEqual(result.code, 0)
        self.assertIn("timed out", result.error)

    def test_cancellation_is_nonblocking(self):
        owned = P.OwnedProcess(self.svc, self.python("import time; time.sleep(60)")).start()
        start = time.monotonic()
        owned.cancel()
        self.assertLess(time.monotonic() - start, 0.1)
        self.assertTrue(owned.wait(5).cancelled)
        self.assertEqual(len(self.svc._owned), 0)

    def test_pending_cancellation_does_not_start_process(self):
        event = threading.Event()
        event.set()
        with patch("chatcad_platform.subprocess.Popen") as popen:
            result = self.svc.run_command(self.python("raise Exception()"), cancelled=event)
        self.assertFalse(popen.called)
        self.assertTrue(result.cancelled)

    def test_missing_executable_and_permission_error(self):
        result = self.svc.run_command(P.Command([str(Path(self.temp.name) / "missing")], dict(os.environ)))
        self.assertNotEqual(result.code, 0)
        self.assertTrue(result.error)
        with patch("chatcad_platform.subprocess.Popen", side_effect=PermissionError("denied")):
            result = self.svc.run_command(self.python("print(1)"))
        self.assertIn("denied", result.error)

    def test_version_validation_runs_real_executable(self):
        exe = P.Executable(sys.executable, tool="python-test")
        version = self.svc.validate(exe)
        self.assertIn("Python", version)
        with patch.object(self.svc, "run_command") as run:
            self.assertEqual(self.svc.validate(exe), version)
            self.assertFalse(run.called)

    def test_broken_discovered_executable_is_not_accepted(self):
        path = Path(self.temp.name) / "broken"
        path.write_text("not an executable format")
        path.chmod(0o755)
        with self.assertRaises(P.PlatformError):
            self.svc.validate(P.Executable(str(path), tool="test"))

    def test_cancellation_and_natural_exit_cleanup_descendants(self):
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                marker = Path(self.temp.name) / ("orphan-" + str(cancel))
                child = "import time,pathlib; time.sleep(1.5); pathlib.Path(" + repr(str(marker)) + ").write_text('orphan')"
                parent = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); print('started',flush=True); " + ("time.sleep(60)" if cancel else "time.sleep(0.15)")
                ready = threading.Event()
                owned = P.OwnedProcess(self.svc, self.python(parent), lambda _b: ready.set()).start()
                self.assertTrue(ready.wait(5))
                if cancel:
                    owned.cancel()
                result = owned.wait(5)
                time.sleep(1.6)
                self.assertFalse(marker.exists(), "A descendant survived the owned group/job.")
                self.assertEqual(result.cancelled, cancel)

    def test_shutdown_cleans_active_process(self):
        owned = P.OwnedProcess(self.svc, self.python("import time; time.sleep(60)")).start()
        self.svc.shutdown()
        result = owned.wait(5)
        self.assertNotEqual(result.code, 0)
        self.assertEqual(len(self.svc._owned), 0)

    def test_host_control_header_is_removed_from_stderr(self):
        command = self.python("import sys; print('spawn warning',file=sys.stderr); print('NONCE=2345',file=sys.stderr); print('real stderr',file=sys.stderr)")
        command.host = True
        command.marker = "NONCE="
        with patch.object(self.svc, "signal_host_group") as cleanup:
            owned = P.OwnedProcess(self.svc, command).start()
            result = owned.wait(5)
        self.assertEqual(owned.host_pid, 2345)
        self.assertNotIn("NONCE", result.stderr)
        self.assertIn("real stderr", result.stderr)
        self.assertIn("spawn warning", result.stderr)
        self.assertTrue(cleanup.called)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux setsid/shell simulation, not real Flatpak")
    def test_host_launch_chain_cleanup_simulated_transport(self):
        fake = Path(self.temp.name) / "flatpak-spawn"
        fake.write_text('#!/bin/sh\nwhile [ "$#" -gt 0 ]; do\n case "$1" in\n --host|--watch-bus|--env=*) shift ;;\n --directory=*) cd "${1#--directory=}" || exit 2; shift ;;\n *) break ;;\n esac\ndone\nexec "$@"\n')
        fake.chmod(0o755)
        self.svc.info = dataclasses.replace(self.svc.info, sandbox="flatpak")
        self.svc.preferences["allow_host"] = True
        self.svc._host_env = {"HOME": "/", "PATH": os.environ.get("PATH", "")}
        marker = Path(self.temp.name) / "host-orphan"
        child = "import time,pathlib; time.sleep(1.5); pathlib.Path(" + repr(str(marker)) + ").write_text('bad')"
        code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); print('ready',flush=True); time.sleep(60)"
        with patch.object(self.svc, "_spawn_path", return_value=str(fake)):
            command = self.svc.command(P.Executable(sys.executable, "host"), ["-u", "-c", code])
            ready = threading.Event()
            owned = P.OwnedProcess(self.svc, command, lambda _b: ready.set()).start()
            self.assertTrue(ready.wait(5))
            self.assertIsNotNone(owned.host_pid)
            self.svc.preferences["allow_host"] = False
            owned.cancel()
            result = owned.wait(5)
        self.assertTrue(result.cancelled)
        time.sleep(1.6)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
