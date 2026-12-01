# Created 2026-11-30: pure command-contract tests. Original Chat CAD by Vittuu; LGPL-2.1.
# Modified 2026-11-30: Docker Codex uses the same provider and safety/session protocol.
# Modified 2026-11-30: bundled adapter commands in native, Docker and host scopes.
"""Inspect actual provider builders without importing Qt or contacting an AI service."""
import ast
import base64
import dataclasses
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(Path(__file__).absolute().parent.parent))
import chatcad_platform as P


class ProviderContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="chatcad providers ü ")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        info = dataclasses.replace(P.detect_runtime(env={"HOME": str(self.home)}, system="Linux",
                                                  exists=lambda _p: False),
                                   home=self.home, data_dir=self.home / "data")
        self.svc = P.RuntimeService(info, env={"HOME": str(self.home), "PATH": ""})
        uvx = self.home / ".local/bin/uvx"
        uvx.parent.mkdir(parents=True)
        uvx.write_text("#!/bin/sh\necho uvx\n")
        uvx.chmod(0o755)
        source = (info.addon_dir / "chatcad_backend.py").read_text()
        tree = ast.parse(source)
        classes = {"Provider", "ClaudeProvider", "CodexProvider", "AntigravityProvider"}
        functions = {"_mime", "_failed", "_text_of", "_args_of", "_images", "_comma_free"}
        nodes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name in classes
                 or isinstance(n, ast.FunctionDef) and n.name in functions
                 or isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in
                    ("SYSTEM_PROMPT", "PLAN_NOTE", "CODEX_BRIDGE_NOTE") for t in n.targets)]
        self.mcp = ('python3', ['-c', (info.addon_dir / 'chatcad_mcp.py').read_text(), '/private/bridge.json'])
        self.ns = {"os": os, "json": json, "base64": base64, "shutil": shutil,
                   "Platform": types.SimpleNamespace(service=lambda: self.svc),
                   "mcp_server_cmd": lambda key='claude': self.mcp if key == 'codex' else self.svc.mcp_command(key),
                   "attachments_dir": lambda: str(self.home)}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "<actual provider definitions>", "exec"), self.ns)

    def test_codex_first_and_resumed_commands_keep_safety_and_mcp(self):
        provider = self.ns["CodexProvider"]()
        first, extra, stdin = provider.build("make a box", "model-id", False, None, True, str(self.home))
        resumed, _, _ = provider.build("continue", "", False, "thread-1", False, str(self.home))
        self.assertEqual(first[0], "exec")
        self.assertEqual(resumed[:2], ["exec", "resume"])
        self.assertEqual(resumed[-2:], ["thread-1", "-"])
        self.assertIn('sandbox_mode="read-only"', first)
        self.assertIn('sandbox_mode="read-only"', resumed)
        self.assertIn('mcp_servers.freecad.default_tools_approval_mode="approve"', first)
        self.assertTrue(any("127.0.0.1" in arg for arg in first))
        self.assertFalse(any("--offline" in arg for arg in first))
        self.assertIn('mcp_servers.freecad.command="python3"', first)
        self.assertEqual((stdin, extra), ("make a box", {}))

    def test_claude_unique_config_and_stdin_preserve_permissions(self):
        provider = self.ns["ClaudeProvider"]()
        args, env, stdin = provider.build("make a box", "", True, None, True, str(self.home))
        self.assertIn("--strict-mcp-config", args)
        self.assertIn("--disallowedTools", args)
        self.assertIn("plan", args)
        path = Path(args[args.index("--mcp-config") + 1])
        self.assertIn("freecad", json.loads(path.read_text())["mcpServers"])
        self.assertEqual(env, {"MCP_CONNECTION_NONBLOCKING": "false"})
        self.assertEqual(stdin, "make a box")

    def test_antigravity_existing_protocol_and_no_global_config_writes(self):
        provider = self.ns["AntigravityProvider"]()
        args, env, stdin = provider.build("part", "model", True, "conversation", False, str(self.home))
        self.assertEqual(args[0], "-p")
        self.assertTrue(args[1].startswith("[Plan mode]"))
        self.assertIn("--conversation", args)
        self.assertIn("conversation", args)
        self.assertEqual((env, stdin), ({}, None))
        self.assertFalse((self.home / ".gemini").exists())
        self.assertEqual(provider.models(), [("Default", "")])

    def test_host_provider_and_mcp_use_same_namespace(self):
        self.svc.info = dataclasses.replace(self.svc.info, sandbox="flatpak", network_shared=True)
        self.svc.preferences["allow_host"] = True
        self.svc._host_env = {"HOME": "/home/host", "PATH": "/usr/bin"}
        codex = P.Executable("/home/host/bin/codex", "host", "codex")
        python = P.Executable("/home/host/bin/python3", "host", "python")
        self.svc._resolved[("codex", "auto")] = codex
        self.svc._resolved[("python", "host")] = python
        cmd, args = self.svc.execution('codex').bundled_mcp('/home/host/private/bridge.json')
        self.assertEqual(cmd, python.path)
        self.assertNotIn("flatpak-spawn", cmd)
        self.assertNotIn("--freecadcmd", args)
        self.svc.info = dataclasses.replace(self.svc.info, network_shared=False)
        with self.assertRaisesRegex(P.PlatformError, "shared loopback"):
            self.svc.execution('codex').bundled_mcp('/home/host/private/bridge.json')

    def test_cached_models_load_from_codex_home(self):
        self.svc.env["CODEX_HOME"] = str(self.home / "Codex Profile")
        cache = self.svc.codex_cache()
        cache.parent.mkdir()
        cache.write_text(json.dumps({"models": [{"slug": "my-model", "display_name": "My Model"}]}))
        self.assertEqual(self.ns["CodexProvider"]().models(), [("Default", ""), ("My Model", "my-model")])

    def test_host_ollama_start_defers_discovery_to_managed_worker(self):
        tree = ast.parse((self.svc.info.addon_dir / "chatcad_local.py").read_text())
        provider_class = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "LocalProvider")
        starts = []
        ns = {"Platform": types.SimpleNamespace(service=lambda: self.svc),
              "launch_background": lambda *args: starts.append(args)}
        exec(compile(ast.Module(body=[provider_class], type_ignores=[]), "<actual local provider>", "exec"), ns)
        provider = ns["LocalProvider"](types.SimpleNamespace(load=lambda: {"backend": "ollama"}))
        self.svc.info = dataclasses.replace(self.svc.info, sandbox="flatpak")
        self.svc.preferences.update(allow_host=True, scopes={"ollama": "host"})
        self.assertEqual(provider.connect_label, "Start Ollama")
        self.assertTrue(provider.start_server())
        self.assertEqual(starts, [("ollama", ["serve"])])
        self.svc.preferences["allow_host"] = False
        self.svc.preferences["scopes"]["ollama"] = "auto"
        self.assertEqual(provider.connect_label, "Configure")

    def test_docker_codex_preserves_build_sessions_plan_and_sandbox(self):
        shared = self.home / 'Docker shared, ü'
        shared.mkdir()
        self.svc.preferences['codex_execution'] = {'environment': 'docker', 'shared_workspace': str(shared),
                                                 'codex': 'container-codex', 'python': 'container-python', 'uvx': 'unused-legacy-uvx'}
        self.svc.invalidate()
        env = self.svc.execution('codex')
        source = self.home / 'outside, image ü.png'
        source.write_bytes(b'image')
        inv = env.new_invocation('/outside/document folder', [source])
        self.addCleanup(inv.close)
        codex = self.ns['CodexProvider']()
        mcp = env.bundled_mcp('/workspace/private/bridge.json')
        first, extra, prompt = codex.build('part', 'chosen-model', True, None, True, inv.cwd, inv.images, mcp=mcp)
        resumed, _, _ = codex.build('continue', '', False, 'thread-id', False, inv.cwd, mcp=mcp)
        self.assertEqual(codex.exe(), 'container-codex')
        self.assertEqual(first[first.index('-C') + 1], '/workspace')
        self.assertEqual(first[first.index('-i') + 1], inv.images[0])
        self.assertIn('mcp_servers.freecad.command="container-python"', first)
        self.assertIn('sandbox_mode="read-only"', first)
        self.assertIn('sandbox_mode="read-only"', resumed)
        self.assertEqual(resumed[:2], ['exec', 'resume'])
        self.assertEqual(resumed[-2:], ['thread-id', '-'])
        self.assertTrue(prompt.startswith(self.ns['PLAN_NOTE']))
        self.assertEqual(extra, {})
        self.assertNotIn(str(self.home), json.dumps(first))


if __name__ == "__main__":
    unittest.main()
