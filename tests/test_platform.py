# Created 2026-11-30: mocked platform/contract tests. Original Chat CAD by Vittuu; LGPL-2.1.
"""Pure tests with synthetic platform environments; these do not launch FreeCAD."""
import dataclasses
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).absolute().parent.parent))
import chatcad_platform as P


class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="chatcad platform ü ")
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.fc = types.SimpleNamespace(
            Version=lambda: ("1", "1", "4", "build"), getHomePath=lambda: str(self.home / "freecad"),
            getUserAppDataDir=lambda: str(self.home / "profile/data"),
            getUserConfigDir=lambda: str(self.home / "profile/config"),
            getTempPath=lambda: str(self.home / "temp"), ConfigGet=lambda _k: "")
        self.env = {"HOME": str(self.home), "USERPROFILE": str(self.home), "PATH": ""}
        self.info = P.detect_runtime(self.fc, self.env, "Linux", "x86_64", exists=lambda _p: False)

    def executable(self, path, content="#!/bin/sh\necho test-version\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)
        return path

    def service(self, prefs=None, env=None, info=None):
        svc = P.RuntimeService(info or self.info, prefs or {"overrides": {}, "scopes": {}}, env or self.env)
        self.addCleanup(svc.shutdown)
        return svc

    def test_freecad_api_paths_and_version(self):
        self.assertEqual(self.info.freecad_version, "1.1.4")
        self.assertEqual(self.info.installation, "native-or-source")
        self.assertEqual(self.info.data_dir, self.home / "profile/data")
        self.assertEqual(self.info.config_dir, self.home / "profile/config")

    def test_unknown_runtime(self):
        info = P.detect_runtime(None, self.env, "OtherOS", "mystery", exists=lambda _p: False)
        self.assertEqual((info.installation, info.architecture), ("unknown", "mystery"))

    def test_configuration_fallback_respects_freecad_and_redirected_roaming_profile(self):
        roaming = self.home / "Redirected Roaming"
        info = P.detect_runtime(None, dict(self.env, APPDATA=str(roaming)), "Windows", exists=lambda _p: False)
        self.assertEqual(info.config_dir, roaming / "FreeCAD")
        fc = types.SimpleNamespace(ConfigGet=lambda key: str(self.home / "User Settings/user.cfg")
                                   if key == "UserParameter" else "")
        info = P.detect_runtime(fc, self.env, "Linux", exists=lambda _p: False)
        self.assertEqual(info.config_dir, self.home / "User Settings")

    def test_flatpak_marker_without_environment_variable(self):
        info = P.detect_runtime(self.fc, self.env, "Linux", "aarch64",
                                exists=lambda p: str(p) == "/.flatpak-info",
                                read_text=lambda _p: "[Application]\nname=org.freecad.FreeCAD\n[Context]\nshared=network;ipc;\n")
        self.assertEqual((info.installation, info.sandbox, info.app_id, info.architecture),
                         ("flatpak", "flatpak", "org.freecad.FreeCAD", "arm64"))
        self.assertTrue(info.network_shared)

    def test_flatpak_unknown_network_is_not_promised(self):
        info = P.detect_runtime(self.fc, dict(self.env, FLATPAK_ID="org.freecad.FreeCAD"), "Linux",
                                exists=lambda _p: False, read_text=lambda _p: "[Context]\nshared=ipc;\n")
        self.assertFalse(info.network_shared)

    def test_snap_metadata_and_unknown_confinement(self):
        env = dict(self.env, SNAP="/snap/freecad/99")
        info = P.detect_runtime(self.fc, env, "Linux", exists=lambda _p: False,
                                read_text=lambda _p: "name: freecad\nconfinement: strict\n")
        self.assertEqual((info.installation, info.confinement), ("snap", "strict"))
        self.assertIn("unavailable", info.mechanisms[0])
        classic = P.detect_runtime(self.fc, dict(env, SNAP_CONFINEMENT="classic"), "Linux", exists=lambda _p: False)
        self.assertEqual(classic.confinement, "classic")

    def test_appimage_requires_runtime_indicators(self):
        env = dict(self.env, APPIMAGE="/opt/FreeCAD.AppImage", APPDIR="/tmp/.mount_freecad")
        info = P.detect_runtime(self.fc, env, "Linux", exists=lambda p: str(p) == env["APPDIR"])
        self.assertEqual(info.installation, "appimage")
        other = P.detect_runtime(self.fc, env, "Linux", exists=lambda _p: False)
        self.assertNotEqual(other.installation, "appimage")

    def test_macos_bundle_intel_and_apple_silicon(self):
        self.fc.getHomePath = lambda: "/Applications/FreeCAD.app/Contents/Resources"
        for machine, expected in (("x86_64", "x86_64"), ("arm64", "arm64")):
            info = P.detect_runtime(self.fc, self.env, "Darwin", machine, exists=lambda _p: False)
            self.assertEqual((info.installation, info.architecture), ("app-bundle", expected))

    def test_windows_portable_and_standard(self):
        standard = P.detect_runtime(self.fc, self.env, "Windows", "AMD64", exists=lambda _p: False)
        self.assertEqual((standard.installation, standard.architecture), ("windows-native", "x86_64"))
        portable = P.detect_runtime(self.fc, self.env, "Windows", "AMD64",
                                   exists=lambda p: str(p).endswith("portable.ini"))
        self.assertEqual(portable.installation, "portable")

    def test_gui_path_user_local_npm_node_managers(self):
        for relative in (".local/bin", ".npm-global/bin", ".nvm/versions/node/v22.1.0/bin",
                         ".local/share/fnm/node-versions/v22.1.0/installation/bin", ".volta/bin"):
            with self.subTest(relative=relative):
                path = self.executable(self.home / relative / "claude")
                svc = self.service()
                self.assertEqual(svc.discover("claude").path, str(path))
                path.unlink()

    def test_node_version_order_is_numeric_when_no_shell_default_exists(self):
        old = self.executable(self.home / ".nvm/versions/node/v9.0.0/bin/codex")
        new = self.executable(self.home / ".nvm/versions/node/v22.1.0/bin/codex")
        self.assertEqual(self.service().discover("codex").path, str(new))

    def test_host_access_preflight_reports_private_profile_aliases(self):
        svc = self.service({"allow_host": True}, info=dataclasses.replace(self.info, sandbox="flatpak"))
        svc._host_env = {"HOME": "/home/host", "PATH": "/usr/bin"}
        with patch.object(svc, "_spawn_path", return_value="flatpak-spawn"), \
                patch.object(svc, "run_command", return_value=P.Result(3, stderr="Unreadable host path")) as run:
            with self.assertRaisesRegex(P.PlatformError, "shared document/profile"):
                svc.verify_host_access(P.Executable("/host/codex", "host"), "/home/host/Parts")
            self.assertIn("--directory=/", run.call_args.args[0].argv)

    def test_path_and_override_precedence_no_hidden_fallback(self):
        first = self.executable(self.home / "path/claude")
        override = self.executable(self.home / "custom/provider")
        env = dict(self.env, PATH=str(first.parent))
        svc = self.service({"overrides": {"claude": str(override)}, "scopes": {}}, env)
        self.assertEqual(svc.discover("claude").path, str(override))
        override.unlink()
        svc.invalidate()
        self.assertIsNone(svc.discover("claude"))
        self.assertIn("no fallback", svc.errors["claude"])

    def test_common_macos_and_windows_directories(self):
        mac = dataclasses.replace(self.info, os="Darwin")
        self.assertIn(str(Path("/opt/homebrew/bin")), P.search_directories(mac, self.env))
        self.assertIn(str(Path("/usr/local/bin")), P.search_directories(mac, self.env))
        win = dataclasses.replace(self.info, os="Windows")
        dirs = P.search_directories(win, dict(self.env, APPDATA=str(self.home / "roaming")))
        self.assertIn(str(self.home / "roaming/npm"), dirs)
        exe = self.executable(self.home / "roaming/npm/codex.cmd", "@echo off\n")
        svc = self.service(env=dict(self.env, APPDATA=str(self.home / "roaming")), info=win)
        self.assertEqual(svc.discover("codex").path, str(exe))

    def test_appimage_child_environment_only(self):
        info = dataclasses.replace(self.info, installation="appimage", freecad_home=Path("/tmp/fc"))
        env = {"PATH": "/tmp/fc/bin:/usr/bin", "APPDIR": "/tmp/fc", "APPIMAGE": "/opt/fc.AppImage",
               "LD_LIBRARY_PATH": "/tmp/fc/lib:/opt/user/lib", "PYTHONPATH": "/tmp/fc/python:/opt/user/python",
               "PYTHONHOME": "/tmp/fc", "QT_PLUGIN_PATH": "/tmp/fc/plugins",
               "QML2_IMPORT_PATH": "/tmp/fc/qml", "KEEP": "yes"}
        before = dict(env)
        child = P.external_environment(info, env, {"CUSTOM": "value"})
        self.assertEqual(env, before)
        self.assertEqual(child["PATH"], "/usr/bin")
        self.assertEqual(child["LD_LIBRARY_PATH"], "/opt/user/lib")
        self.assertEqual(child["PYTHONPATH"], "/opt/user/python")
        for key in ("PYTHONHOME", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "APPDIR", "APPIMAGE"):
            self.assertNotIn(key, child)
        self.assertEqual(child["CUSTOM"], "value")

    def test_prefix_boundary_not_similarly_named_directory(self):
        info = dataclasses.replace(self.info, installation="appimage", freecad_home=Path("/opt/freecad"))
        env = {"APPDIR": "/opt/freecad", "PATH": "/opt/freecad-other/bin:/opt/freecad/bin"}
        self.assertEqual(P.external_environment(info, env)["PATH"], "/opt/freecad-other/bin")

    def test_native_system_prefix_is_not_removed(self):
        info = dataclasses.replace(self.info, freecad_home=Path("/usr"))
        self.assertEqual(P.external_environment(info, {"PATH": "/usr/bin:/bin"})["PATH"], "/usr/bin:/bin")

    def test_macos_frameworks_outside_resources_are_removed_from_child(self):
        info = dataclasses.replace(self.info, os="Darwin", installation="app-bundle",
                                   freecad_home=Path("/Applications/FreeCAD.app/Contents/Resources"))
        env = {"DYLD_LIBRARY_PATH": "/Applications/FreeCAD.app/Contents/Frameworks:/usr/local/lib"}
        self.assertEqual(P.external_environment(info, env)["DYLD_LIBRARY_PATH"], "/usr/local/lib")

    def test_expansion_uses_selected_namespace_and_windows_variables(self):
        env = {"HOME": "/home/host", "BIN": "/host/bin", "LOCALAPPDATA": "C:/User/Local"}
        self.assertEqual(P.expand_path("~/bin/codex", env), "/home/host/bin/codex")
        self.assertEqual(P.expand_path("${BIN}/claude", env), "/host/bin/claude")
        self.assertEqual(P.expand_path("%LOCALAPPDATA%/codex.exe", env), "C:/User/Local/codex.exe")
        self.assertTrue(P._inside(r"C:\FreeCAD\bin", r"c:\freecad"))
        self.assertFalse(P._inside(r"C:\FreeCAD-other\bin", r"C:\FreeCAD"))

    def test_mcp_probe_is_bounded_authenticated_and_read_only(self):
        svc = self.service(env=dict(self.env, FREECAD_MCP_TOKEN="diagnostic-secret"))
        with patch("xmlrpc.client.ServerProxy") as proxy:
            proxy.return_value.__enter__.return_value.ping.return_value = True
            report = svc.test_mcp()
        self.assertIn("ping succeeded", report)
        self.assertNotIn("diagnostic-secret", report)
        self.assertIn("127.0.0.1:9875", proxy.call_args.args[0])
        self.assertEqual(proxy.call_args.kwargs["transport"]._headers,
                         [("Authorization", "Bearer diagnostic-secret")])

    def test_no_host_probe_or_permission_change_without_consent(self):
        svc = self.service(info=dataclasses.replace(self.info, installation="flatpak", sandbox="flatpak"))
        with patch.object(svc, "run_command") as run:
            with self.assertRaisesRegex(P.PlatformError, "disabled"):
                svc.probe_host()
            self.assertFalse(run.called)
            self.assertNotIn("Permitted", svc.host_status)
            self.assertIsNone(svc.discover("codex", "host"))
            self.assertIn("disabled", svc.errors["codex"])

    def test_flatpak_permission_denied_actionable(self):
        svc = self.service({"allow_host": True}, info=dataclasses.replace(self.info, sandbox="flatpak"))
        with patch.object(svc, "_spawn_path", return_value="/usr/bin/flatpak-spawn"), \
                patch.object(svc, "run_command", return_value=P.Result(1, stderr="AccessDenied")):
            with self.assertRaisesRegex(P.PlatformError, "D-Bus"):
                svc.probe_host()

    def test_flatpak_host_environment_and_command_arguments(self):
        svc = self.service({"allow_host": True}, info=dataclasses.replace(self.info, sandbox="flatpak"))
        raw = "HOME=/home/host\0PATH=/host/bin:/usr/bin\0API_KEY=secret-value\0"
        with patch.object(svc, "_spawn_path", return_value="/usr/bin/flatpak-spawn"), \
                patch.object(svc, "run_command", return_value=P.Result(0, stdout=raw)):
            svc.probe_host()
            self.assertNotIn("API_KEY", svc._host_env)
            cmd = svc.command(P.Executable("/host/bin/codex", "host", "codex"),
                              ["exec", "text; $(touch BAD)\nwith ü"], cwd="/home/host/My Parts")
        self.assertIn("--host", cmd.argv)
        self.assertIn("--watch-bus", cmd.argv)
        self.assertIn("--directory=/home/host/My Parts", cmd.argv)
        self.assertEqual(cmd.argv[-1], "text; $(touch BAD)\nwith ü")
        self.assertTrue(cmd.host)
        self.assertIn("/usr/bin/setsid", cmd.argv)
        path_flag = next(arg for arg in cmd.argv if arg.startswith("--env=PATH="))
        self.assertTrue(path_flag.startswith("--env=PATH=/host/bin:"))
        self.assertNotIn("secret-value", json.dumps(cmd.argv))

    def test_host_filesystem_mapping_and_private_path_rejection(self):
        svc = self.service()
        self.assertEqual(svc.host_path("/run/host/usr/bin/codex"), "/usr/bin/codex")
        if os.name != "nt":
            for path in ("/tmp/doc.FCStd", "/app/file", "/usr/bin/tool"):
                with self.assertRaises(P.PlatformError):
                    svc.host_path(path)
            self.assertEqual(svc.host_path("/home/user/Part ü.FCStd"), "/home/user/Part ü.FCStd")

    def test_no_secret_forwarding_in_host_command_line(self):
        svc = self.service({"allow_host": True}, info=dataclasses.replace(self.info, sandbox="flatpak"))
        svc._host_env = {"HOME": "/home/host", "PATH": "/usr/bin"}
        with patch.object(svc, "_spawn_path", return_value="flatpak-spawn"):
            with self.assertRaisesRegex(P.PlatformError, "secrets"):
                svc.command(P.Executable("/home/host/codex", "host"), overrides={"API_KEY": "dont-leak"})

    def test_windows_native_arguments_do_not_use_shell(self):
        args = ["exec", "a & b\n%PATH%", "C:\\My Parts\\ü.FCStd"]
        command = P.windows_invocation(P.Executable(r"C:\Tools\codex.exe"), args)
        self.assertEqual(command[1:], args)
        self.assertNotIn("/c", command)

    def test_windows_batch_rejects_injection_and_preserves_spaces(self):
        exe = P.Executable(r"C:\My Tools\custom.cmd")
        cmd = P.windows_invocation(exe, ["--version"])
        self.assertEqual(cmd[1:4], ["/d", "/s", "/c"])
        self.assertIn('"C:\\My Tools\\custom.cmd"', cmd[-1])
        for text in ("x&whoami", "%TOKEN%", "line\nnext", 'a"b'):
            with self.assertRaises(P.PlatformError):
                P.windows_invocation(exe, [text])

    def test_windows_npm_known_entry_bypasses_cmd(self):
        exe = P.Executable(str(self.home / "npm/codex.cmd"), tool="codex")
        entry = self.home / "npm/node_modules" / P.NPM_ENTRIES["codex"]
        entry.parent.mkdir(parents=True)
        entry.write_text("// test")
        command = P.windows_invocation(exe, ["exec", "line\n& %TOKEN%"], node="node.exe")
        self.assertEqual(command[:2], ["node.exe", str(entry)])
        self.assertEqual(command[-1], "line\n& %TOKEN%")

    def test_mcp_configuration_is_addon_owned_and_preserves_user_files(self):
        svc = self.service()
        uvx = self.executable(self.home / ".local/bin/uvx")
        user = self.home / ".claude.json"
        user.write_text('{"mcpServers":{"my-server":{}}}')
        path = Path(svc.write_mcp_config())
        config = json.loads(path.read_text())
        self.assertEqual(config["mcpServers"]["freecad"]["command"], str(uvx))
        args = config["mcpServers"]["freecad"]["args"]
        self.assertIn("freecad-mcp", args)
        self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
        self.assertEqual(user.read_text(), '{"mcpServers":{"my-server":{}}}')
        self.assertNotEqual(path, Path(svc.write_mcp_config()))

    def test_mcp_missing_uvx_is_explicit(self):
        svc = self.service()
        with patch.object(svc, "discover", return_value=None), self.assertRaisesRegex(P.PlatformError, "uvx"):
            svc.mcp_command()

    def test_codex_cache_uses_platform_path_and_override(self):
        svc = self.service()
        self.assertEqual(svc.codex_cache(), self.home / ".codex/models_cache.json")
        svc.env["CODEX_HOME"] = str(self.home / "custom codex")
        self.assertEqual(svc.codex_cache(), self.home / "custom codex/models_cache.json")

    def test_redaction_report_secrets_urls_and_nested_keys(self):
        svc = self.service(env=dict(self.env, API_KEY="known-secret", PASSWORD="pwd"))
        data = {"token": "x", "nested": {"version": "api_key=printed-secret Bearer abcde known-secret"},
                "url": "https://user:password@example.org?token=query-secret", "short_secret": "version printed pwd"}
        report = json.dumps(svc.redact(data))
        for secret in ("known-secret", "printed-secret", "abcde", "query-secret", "user:password", "pwd"):
            self.assertNotIn(secret, report)
        self.assertIn("REDACTED", report)

    def test_diagnostics_is_read_only_without_probe(self):
        svc = self.service()
        with patch.object(svc, "run_command") as run:
            report = svc.diagnostics(probe=False)
            self.assertFalse(run.called)
        self.assertEqual(report["configuration_directory"], str(self.info.config_dir))
        self.assertIn("gemini", report["executables"])
        self.assertIn("mcp", report)

    def test_preferences_preserve_existing_groups(self):
        class Group:
            def __init__(self): self.values = {}
            def GetBool(self, k, d): return self.values.get(k, d)
            GetInt = GetString = GetBool
            def SetBool(self, k, v): self.values[k] = v
            SetInt = SetString = SetBool
        groups = {}
        fc = types.SimpleNamespace(ParamGet=lambda k: groups.setdefault(k, Group()))
        groups["User parameter:Plugins/ChatCAD/Local"] = Group()
        groups["User parameter:Plugins/ChatCAD/Local"].values["api_key"] = "original"
        P.save_preferences(fc, {"allow_host": True, "overrides": {"codex": "/path/codex"}, "scopes": {"codex": "host"}})
        self.assertTrue(P.load_preferences(fc)["allow_host"])
        self.assertEqual(P.load_preferences(fc)["overrides"]["codex"], "/path/codex")
        self.assertEqual(groups["User parameter:Plugins/ChatCAD/Local"].values["api_key"], "original")


if __name__ == "__main__":
    unittest.main()
