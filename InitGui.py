# Modified 2026-11-30: English-first translation and compatibility updates; original project by Vittuu.
# Chat CAD: FreeCAD agent side panel. Toggle with Ctrl+Shift+Space.
# FreeCAD runs this file with exec() and local variables: functions cannot rely on this file's
# global names (so retry logic lives in chatcad_panel.autostart).


def _chatcad_start():
    import glob
    import os
    import sys
    import traceback

    import FreeCAD

    # FreeCAD already adds the addon folder to sys.path; this fallback does not depend
    # on the folder name (ChatCAD, freecad-chatcad, installed by the Addon Manager...).
    for root in (os.path.join(FreeCAD.getUserAppDataDir(), "Mod"), os.path.join(FreeCAD.getHomePath(), "Mod")):
        for hit in glob.glob(os.path.join(root, "*", "chatcad_panel.py")):
            folder = os.path.dirname(hit)
            if folder not in sys.path:
                sys.path.append(folder)
    try:
        import chatcad_panel
        chatcad_panel.autostart()
    except Exception as e:  # Never let the panel crash FreeCAD.
        log = os.path.join(FreeCAD.getUserAppDataDir(), "chatcad_startup.log")
        try:
            with open(log, "a", encoding="utf-8") as f:
                f.write(traceback.format_exc() + "\n")
        except OSError:
            pass
        FreeCAD.Console.PrintError(f"Chat CAD: failed to open the panel: {e} (details in {log})\n")


from PySide import QtCore  # noqa: E402

QtCore.QTimer.singleShot(1500, _chatcad_start)
