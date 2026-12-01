# Created 2026-12-01: Codex setup entry regression. Original Chat CAD by Vittuu; LGPL-2.1.
"""Exercise the actual menu builder with fake Qt actions; no FreeCAD/provider execution."""
import ast
from pathlib import Path
import types
import unittest


class Action:
    def __init__(self, text):
        self.text, self.enabled, self.checked, self.tip = text, True, False, ''
        self.callbacks = []
        self.triggered = types.SimpleNamespace(connect=self.callbacks.append)

    def setCheckable(self, value): pass
    def setEnabled(self, value): self.enabled = value
    def setChecked(self, value): self.checked = value
    def setToolTip(self, value): self.tip = value

    def trigger(self):
        if self.enabled:
            for callback in self.callbacks:
                callback(False)


class Menu:
    def __init__(self): self.actions = []
    def clear(self): self.actions.clear()
    def addSeparator(self): pass

    def addAction(self, icon, text):
        action = Action(text)
        self.actions.append(action)
        return action


class ModelMenuTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parent.parent / 'chatcad_panel.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        panel = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'ChatPanel')
        method = next(node for node in panel.body if isinstance(node, ast.FunctionDef) and node.name == '_build_model_menu')
        self.claude = types.SimpleNamespace(key='claude', name='Claude Code', models=[('Opus', 'opus')])
        self.codex = types.SimpleNamespace(key='codex', name='Codex', models=[('Default', ''), ('Cached model', 'cached')])
        self.agy = types.SimpleNamespace(key='agy', name='Antigravity', models=[('Default', '')])
        group = types.SimpleNamespace(QActionGroup=lambda _: types.SimpleNamespace(addAction=lambda _: None))
        namespace = {'QtGui': group, 'PROVIDERS': [self.claude, self.codex, self.agy],
                     '_is_local': lambda _: False, 'menu_section': lambda *_: None,
                     'I': types.SimpleNamespace(icon=lambda *_a, **_kw: None), 'T': {'text2': '', 'text': ''}}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), 'exec'), namespace)
        self.menu, self.available, self.choices, self.lookups = Menu(), {}, [], []

        def choose(provider, value):
            self.panel.runner.prov = provider
            self.choices.append((provider.key, value))

        def options(provider, cached=False):
            self.assertTrue(cached, 'Opening the menu must use cached models.')
            self.lookups.append(provider.key)
            return provider.models

        self.panel = types.SimpleNamespace(model_pill=types.SimpleNamespace(menu=lambda: self.menu),
            runner=types.SimpleNamespace(prov=self.claude), _model_value=lambda: 'opus',
            _exe=lambda provider: self.available.get(provider.key), _model_options=options,
            _choose_model=choose, _refresh_local_models=lambda: None)
        self.build = types.MethodType(namespace['_build_model_menu'], self.panel)

    def actions(self, name):
        return [action for action in self.menu.actions if action.text.startswith(name + ' · ')]

    def test_codex_can_be_selected_without_native_cli_for_docker_setup(self):
        self.build()
        actions = self.actions('Codex')
        self.assertEqual(len(actions), 2)
        for action in actions:
            self.assertTrue(action.enabled)
            self.assertTrue(action.text.endswith('\tsetup required'))
            self.assertIn('Settings → System diagnostics', action.tip)
            self.assertIn('Docker', action.tip)
        actions[0].trigger()
        self.assertIs(self.panel.runner.prov, self.codex)
        self.assertEqual(self.choices, [('codex', '')])

    def test_available_native_or_docker_codex_has_no_missing_dependency_hint(self):
        for executable in ('/home/user/.local/bin/codex', 'container-codex'):
            with self.subTest(executable=executable):
                self.available['codex'] = executable
                self.build()
                for action in self.actions('Codex'):
                    self.assertTrue(action.enabled)
                    self.assertNotIn('\t', action.text)
                    self.assertEqual(action.tip, '')
                self.actions('Codex')[1].trigger()
                self.assertEqual(self.choices[-1], ('codex', 'cached'))

    def test_other_missing_cli_providers_remain_disabled(self):
        self.build()
        for name in ('Claude Code', 'Antigravity'):
            action = self.actions(name)[0]
            self.assertFalse(action.enabled)
            self.assertTrue(action.text.endswith('\tnot installed'))
            action.trigger()
        self.assertFalse(self.choices)
        self.assertEqual(self.lookups, ['claude', 'codex', 'agy'])


if __name__ == '__main__':
    unittest.main()
