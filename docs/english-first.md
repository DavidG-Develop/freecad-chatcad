# English-first translation and verification

Created 2026-11-30 for the English-first development phase. Original Chat CAD project by Vittuu; the original LGPL-2.1 license and all attribution remain intact. Every modified source, test, stylesheet, metadata and README file carries a dated modification notice. LICENSE itself is unchanged.

Modified 2026-11-30: this is the historical translation-phase report. The later [cross-platform development report](platform-development.md) records current process architecture, test counts and the fix for the Codex cache-path issue below. Current minimum FreeCAD is 1.1.4. Statements about unchanged architecture/metadata and issues left unchanged below describe the translation phase only.

Modified 2026-11-30: see the [bundled bridge report](bundled-mcp.md) for the current Codex architecture and dependencies. Codex no longer requires the separate FreeCAD MCP addon or uvx.

Modified 2026-12-01: corrected prompts that still instructed models to call the spreadsheet `Parametros` in explanations. New sheets keep the English **Parameters** display label; the stable internal `Parametros` name remains for expressions. The spreadsheet tooltip, missing-sheet status, README and UI examples now use English terminology. Existing documents and historical chat replies are not renamed or rewritten. Regression tests in `tests/test_english_display.py` check English defaults, legacy name/label/content preservation and English readout text with mock FreeCAD objects. Runtime FreeCAD testing remains unavailable to the agent.

## Scope

Translated addon-owned UI labels, accessibility names, dialogs, tooltips, settings, notifications, console/log output, CLI and local-agent instructions, vision instructions, error hints, Python comments/docstrings, test prose and installation/documentation text. New parameter names and example prompts use English. No localization framework, provider, dependency or architectural change was introduced.

Language-dependent checks were updated alongside their messages: Plan-mode errors, connection errors, save failures, warning continuation lines, requests to see code, action promises, completion claims and intentional multi-part explanations. Existing safety gates, step limits, rollback behavior and provider workflows remain in place. Unit inference now recognizes English equivalents of its existing angle/count words while retaining the original names.

New default document, spreadsheet and fillet display labels use Part, Parameters and Fillet. Their internal names remain Peca, Parametros and Arredondado. Existing documents, aliases, labels and spreadsheet contents are not migrated or rewritten. The throughput display uses an English decimal point.

## Modified files

All changes are dated **2026-11-30**.

| File | Changes |
| --- | --- |
| InitGui.py | Startup comments and errors |
| chatcad_backend.py | CLI system/Plan prompts, model labels, login guidance, errors, logs and comments |
| chatcad_fctools.py | Tool output, verification, hints, comments, new-object display labels and English unit-name recognition |
| chatcad_icons.py | Documentation/comments; Lucide attribution retained |
| chatcad_llm.py | Local system/Plan prompts, tool descriptions/examples, errors, comments and English intent checks |
| chatcad_local.py | Vision prompt, agent notices, provider errors and matching checks, comments/docstrings |
| chatcad_panel.py | Panel UI, menus, attachment dialogs, context, status, logs and comments |
| chatcad_settings.py | Settings UI, tooltips, privacy/error descriptions and comments |
| chatcad_sketch.py | Drawing tools, dialogs, colors, stroke widths, accessibility text and comments |
| chatcad_theme.py | Documentation/comments and QSS warnings |
| chatcad_widgets.py | Workflow cards, quick actions, placeholders, step labels, tooltips and comments |
| chatcad.qss | Stylesheet comments |
| package.xml | Workbench declaration comments; all metadata fields preserved |
| README.md | English quick start, examples, status, attribution and historical-results context |
| tests/test_llm.py | English prose/assertions; language guard and tool-contract regression coverage |
| tests/qt_test_agent.py | English simulated conversations, descriptions and matching assertions |
| tests/qt_test_backend.py | English fake-CLI messages, descriptions and matching assertions |
| tests/qt_test_ui.py | English UI scenarios, descriptions and matching assertions |
| tests/fc_test_tools.py | English descriptions/output assertions; English unit-inference cases |
| tests/live_e2e.py | English instructions, default prompt and logs |
| docs/english-first.md | This modification inventory, retained-text record and verification report |

## Retained Portuguese

Repository-wide scans covered every tracked text file, including hidden files, tests and recorded NDJSON/SSE fixtures. Accented-text searches and broader Portuguese vocabulary searches were followed by review of string literals, comments, prompts and their consumers. Non-ASCII characters alone are not evidence of untranslated prose: symbols, units and Unicode test payloads are intentional.

| Retained content | Location and reason |
| --- | --- |
| Parametros, Peca, Arredondado; legacy parameter aliases such as largura, espessura and diametro | Stable document/object names and existing-model regression data. Renaming would break expressions, lookups or saved documents. New labels and example aliases are English. |
| param, liga, arestas, arredonda; nome, valor, descricao, unidade, eixo, angulo, raio and other Python argument/local names | Existing callable helper interfaces and identifiers. Their explanations are English. |
| resumo, objeto, nome, valor, descricao, vista; isometrica, frente, topo, direita | Existing tool argument keys and view enum values; unchanged external contracts. Tool descriptions explain their meaning in English. |
| codigo/código, parametro/parâmetro, descrição, executar_python, ver_documento, definir_parametro and other aliases | Existing argument/tool repair aliases in chatcad_llm.py, retained for compatibility. |
| Portuguese alternatives in promise, offer, completion, code-request and intent regexes; se in warning continuation detection; nenhuma peça visível as a legacy warning sentinel; Portuguese angle/count alternatives | Existing recognition behavior retained alongside English equivalents and explicitly checked with legacy inputs in tests/test_llm.py. These patterns do not select a UI language or generate Portuguese output. |
| problemas, erro, exemplo format placeholders; ERRORS_PT identifier | Existing internal references retained; formatted output and error-map values are English. |
| chatcad_anexos, .antes-, mudanca and <agente- | Existing attachment paths, backup naming/fallback and tracing identifiers. Backups and timeout tracking keep their established conventions. |
| Portuguese variables, object names, aliases, filenames and markers in test code | Existing regression identities and captured generated code, especially QWEN3_8B and QWEN25_7B in tests/fc_test_tools.py. These are data/identifiers, rather than new examples offered by the addon. Test descriptions and ordinary conversation prose are English. |
| Diâmetro do pino, diâmetro, diametro_do_pino and á | Deliberate accent-normalization and Unicode transport tests; translating them would remove the tested cases. |
| Original Portuguese model reasoning, tool summaries and code | Unmodified recorded fixtures in tests/fixtures/ollama_qwen3_8b_toolcall.ndjson and tests/fixtures/ollama_qwen3_4b_thinking_partial.ndjson. Stream bytes/chunk behavior and provenance are preserved; the OpenAI SSE fixture is also unchanged. |
| Original UI text, conversation text, document names and engraved CONTROLE TV text in PNGs | All 22 historical PNG artifacts under docs/ and docs/results/ are unchanged. They preserve original experiment/screenshot evidence and have not been fabricated or presented as English runtime captures. Replacing them requires genuine new captures. README identifies them as historical. |

Existing user-entered text, document labels/aliases and messages received from an external model, FreeCAD, Qt or a CLI remain verbatim. The addon requests English from models; it cannot guarantee that an external service follows the instruction or that a host application uses English.

## Compatibility checks

Target: **FreeCAD 1.1.4 on Ubuntu 24.04**. No claim of FreeCAD runtime validation is made.

Static comparisons against the repository's original revision confirmed:

- All 11 addon modules retain their imports, Python identifier names, function names/arguments and dictionary keys.
- FreeCAD settings groups/keys and every local-provider setting default are unchanged.
- All four local tool schemas are identical after excluding translated descriptions, including required fields and view enum values.
- Tool/argument aliases, mutating-tool definitions, model preferences, placement keys, protected helpers, document identifiers and timeout prefix are unchanged.
- Provider commands, CLI flags, HTTP endpoints, authentication fields, signal contracts and FreeCAD operations are preserved. Added Label assignments affect only newly created default objects.
- package.xml parses and all original metadata fields match, including project name, maintainer, version, license, URLs and minimum FreeCAD version.
- LICENSE, all recorded fixtures and all 22 PNG artifacts match the original bytes.
- The translated modeling example compiles and retains the same dimensions, geometry operations and helper APIs.

## Verification results

Environment: Ubuntu 24.04 container with Python 3.12.3 libraries. No Python executable was initially installed; a small temporary launcher linked the already installed Python shared library. That launcher and audit scripts are outside the repository and add no addon dependency. Qt, PySide and FreeCAD are absent.

| Check | Result |
| --- | --- |
| Pure-Python baseline before translation | 31 tests passed |
| python -m unittest discover -s tests -p test_llm.py -v after translation | **33 tests passed** |
| Python compilation | All 17 Python files and the translated modeling example compiled successfully |
| Syntax compatibility | All 11 addon modules parsed with Python 3.9 grammar |
| Pure extracted unit/alias helpers | 13 English/legacy unit-inference cases and accented alias normalization passed; FreeCAD was not imported |
| AST, schema, settings, metadata and unchanged-artifact checks | Passed as described above |
| git diff --check | Passed |
| tests/qt_test_agent.py | Attempted; stopped at import: missing PySide6 |
| tests/qt_test_backend.py | Attempted; stopped at import: missing PySide6 |
| tests/qt_test_ui.py, dark and light | Both attempted; stopped at import: missing PySide6 |
| tests/fc_test_tools.py | Attempted with Python only; stopped at import: missing FreeCAD. freecadcmd is unavailable |
| tests/live_e2e.py | Attempted; stopped at import: missing FreeCAD; no live model was contacted |
| FreeCAD GUI, actual geometry/undo/rollback and real provider integrations | **Not run** |

Meaning and behavior were reviewed against the original prompts: active-document restrictions, no unsolicited saveAs, backups, spreadsheet expressions, minimum wall thickness, single-solid verification, selection context, hidden auxiliaries, Plan mode, one step per tool call, the 40-line guidance, and final summaries remain. English intent detection and matching test scenarios exercise the translated guards. Model compliance, performance and geometry still require runtime checks.

To reproduce available tests on a configured system, use python3 (or FreeCAD's Python):

```bash
python3 -m compileall -q .
python3 -m unittest discover -s tests -p test_llm.py -v
QT_QPA_PLATFORM=offscreen python3 -I tests/qt_test_agent.py
QT_QPA_PLATFORM=offscreen python3 -I tests/qt_test_backend.py
QT_QPA_PLATFORM=offscreen CHATCAD_THEME=dark python3 -I tests/qt_test_ui.py
QT_QPA_PLATFORM=offscreen CHATCAD_THEME=light python3 -I tests/qt_test_ui.py
```

The Qt suites require the existing PySide6 runtime; the UI suite also requires FreeCAD's module. Run the geometry suite with freecadcmd and a temporary FREECAD_USER_HOME, following its header. The live test additionally requires Ollama and a model. No missing runtimes were installed or added to project dependencies for this phase.

## Existing issues for the next phase

1. **Codex model discovery uses a Windows-only cache path on Linux.** CodexProvider.models() in chatcad_backend.py opens the literal path ~\\.codex\\models_cache.json. On POSIX, expanduser leaves that backslash path unchanged, so the usual ~/.codex/models_cache.json is not found and the exception is silently ignored. The menu falls back to Default. Confirmed by static inspection and a pure path check; left unchanged.
2. **Existing local-model quality limitations remain.** The original recorded code includes a self-referencing Part::Cut Base and an overwritten Tool link. The original README also records failures on complex parts. These are historical generated-model failures covered by existing guards/regression fixtures, not newly observed failures of this English version. No unrelated geometry or agent-loop changes were made.

FreeCAD 1.1.4 GUI/geometry verification, actual CLI/local-provider runs and replacement English screenshots remain environment-dependent follow-up checks.
