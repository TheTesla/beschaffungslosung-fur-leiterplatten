"""KiCad-Schaltfläche 'Senden: Preise vergleichen'. Öffnet den Preisvergleich im Browser."""
import os
import sys
import traceback
import webbrowser
from pathlib import Path

import pcbnew

TITEL = "Preise vergleichen"
HIER = Path(__file__).parent


def sende(board) -> str:
    """Liest die Platine, startet die lokale Seite und gibt deren Adresse zurück."""
    try:                                 # im installierten Paket liegt die Bibliothek neben dieser Datei
        from .beschaffung import kicad, seite
        vorlage = HIER / "konfig.yaml"
    except ModuleNotFoundError as e:
        if "beschaffung" not in (e.name or ""):
            raise
        from beschaffung import kicad, seite
        vorlage = HIER.parent / "konfig.yaml"
    datei = Path(board.GetFileName())
    if not datei.name:
        raise RuntimeError("Bitte die Platine zuerst speichern.")
    ordner = datei.parent / "beschaffung" / datei.stem
    spez, hinweise = kicad.spezifikation(board)
    gerber = kicad.gerber(board, ordner / "gerber.zip")      # bleibt lokal, bis der Upload auf der Seite bestätigt wird
    v = seite.Vorgang(datei.stem, ordner, spez, hinweise, seite.einstellungen(vorlage), gerber, kicad.aisler_projekt(board))
    teile, orte = kicad.bauteile(board)
    if not teile:
        return seite.starte(v)
    b = seite.Bauteile(datei.stem, ordner / "bauteile", teile, v.konfig_pfad, v)
    return seite.starte(v, b, seite.Bestueckung(v, b, orte, ordner / "bestueckung"))


class PreisePlugin(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "Senden: Preise vergleichen"
        self.category = "Beschaffung"
        self.description = "Öffnet den Preisvergleich für diese Platine im Browser"
        self.show_toolbar_button = True
        self.icon_file_name = str(HIER / "icon.png")

    def Run(self):
        import wx
        try:
            adresse = sende(pcbnew.GetBoard())
        except ModuleNotFoundError as e:
            python = sys.executable if "python" in os.path.basename(sys.executable or "").lower() else "python"
            wx.MessageBox(f"Es fehlt ein Python-Paket: {e.name}\n\nBitte in der KiCad-Eingabeaufforderung ausführen:\n"
                          f"{python} -m pip install pyyaml openpyxl python-docx", TITEL, wx.ICON_ERROR)
        except Exception as e:
            traceback.print_exc()
            wx.MessageBox(str(e) or type(e).__name__, TITEL, wx.ICON_ERROR)
        else:
            if not webbrowser.open(adresse):
                wx.MessageBox(f"Bitte diese Adresse im Browser öffnen:\n{adresse}", TITEL)


PreisePlugin().register()
