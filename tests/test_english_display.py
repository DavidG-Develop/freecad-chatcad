# Created 2026-12-01: English display/legacy name contracts. Original Chat CAD by Vittuu; LGPL-2.1.
"""Run actual spreadsheet/readout methods with mock documents, without FreeCAD or Qt."""
import ast
from pathlib import Path
import sys
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import chatcad_llm as L


class Sheet:
    TypeId = 'Spreadsheet::Sheet'

    def __init__(self, name, label=None):
        self.Name, self.Label = name, label or name
        self.cells, self.styles = {}, []

    def set(self, cell, text): self.cells[cell] = text
    def setStyle(self, cells, style): self.styles.append((cells, style))


class Document:
    Name, FileName = 'Unnamed', ''

    def __init__(self, objects=()):
        self.Objects, self.added = list(objects), []

    def addObject(self, type_id, name):
        obj = Sheet(name)
        self.Objects.append(obj)
        self.added.append((type_id, name))
        return obj


class EnglishDisplayTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parent.parent / 'chatcad_fctools.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'FreeCADTools')
        methods = [node for node in cls.body if isinstance(node, ast.FunctionDef)
                   and node.name in ('sheet', 'document_text')]
        sheet_name = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == 'SHEET' for target in node.targets))
        namespace = {'L': L}
        exec(compile(ast.Module(body=[sheet_name, *methods], type_ignores=[]), str(path), 'exec'), namespace)
        self.tools = types.SimpleNamespace()
        for node in methods:
            setattr(self.tools, node.name, types.MethodType(namespace[node.name], self.tools))

    def test_new_spreadsheet_has_english_label_and_stable_expression_name(self):
        doc = Document()
        sheet = self.tools.sheet(doc, create=True)
        self.assertEqual(doc.added, [('Spreadsheet::Sheet', 'Parametros')])
        self.assertEqual(sheet.Name, 'Parametros')
        self.assertEqual(sheet.Label, 'Parameters')
        self.assertEqual(sheet.cells, {'A1': 'Parameter', 'B1': 'Value', 'C1': 'Description'})
        self.assertIs(self.tools.sheet(doc, create=True), sheet)
        self.assertEqual(len(doc.Objects), 1)

    def test_existing_names_labels_and_contents_are_never_migrated(self):
        for name, label in (('Parametros', 'Parametros'), ('Parametros', 'Controller dimensions'),
                            ('UserSheet', 'Parametros')):
            with self.subTest(name=name, label=label):
                sheet = Sheet(name, label)
                sheet.cells['B2'] = '=60 mm'
                doc = Document([sheet])
                self.assertIs(self.tools.sheet(doc, create=True), sheet)
                self.assertEqual((sheet.Name, sheet.Label), (name, label))
                self.assertEqual(sheet.cells, {'B2': '=60 mm'})
                self.assertFalse(doc.added)

    def test_document_readout_uses_english_spreadsheet_status(self):
        doc = Document()
        self.tools._current_doc = lambda: doc
        self.tools.params_text = lambda _: ''
        self.tools.selection_text = lambda: ''
        text = self.tools.document_text()
        self.assertIn('No parameters spreadsheet.', text)
        self.assertNotIn('Parametros', text)
        self.assertIn('Document: Unnamed (unsaved)', text)


if __name__ == '__main__':
    unittest.main()
