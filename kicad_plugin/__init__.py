"""KiCad-Schaltfläche 'Preise vergleichen'."""
import os
import traceback

import pcbnew


class PreisePlugin(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "Preise vergleichen"
        self.category = "Beschaffung"
        self.description = "Stückpreise je Anbieter und Stückzahl, Beschaffungsantrag"
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(os.path.dirname(__file__), "icon.png")

    def Run(self):
        import wx
        try:
            from .fenster import starte
        except ImportError as e:
            import sys
            basis = sys.executable if "python" in os.path.basename(sys.executable).lower() else "python3"
            wx.MessageBox(f"Es fehlt ein Python-Paket: {e.name}\n\nBitte in der KiCad-Eingabeaufforderung ausführen:\n"
                          f"{basis} -m pip install pyyaml openpyxl python-docx", "Preise vergleichen", wx.ICON_ERROR)
            return
        try:
            starte(pcbnew.GetBoard())
        except Exception as e:
            traceback.print_exc()
            wx.MessageBox(str(e) or type(e).__name__, "Preise vergleichen", wx.ICON_ERROR)


PreisePlugin().register()
