"""Fenster mit Preistabelle: Stückzahlen untereinander, Anbieter nebeneinander."""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import re
import shutil
import threading
import webbrowser
from datetime import date
from pathlib import Path

import wx
import wx.grid
import yaml

try:                                     # im installierten Paket liegt die Bibliothek neben dieser Datei
    from .beschaffung import cli, kicad
    from .beschaffung.modell import EingabeFehler, euro, lade_yaml, pruefe_bedarf, pruefe_konfig
    from .beschaffung.anbieter import AnbieterFehler
    from .beschaffung.staffel import berechne, excel_matrix
    VORLAGE = Path(__file__).parent / "konfig.yaml"
except ImportError as e:
    if e.name in ("yaml", "openpyxl", "docx"):
        raise
    from beschaffung import cli, kicad
    from beschaffung.modell import EingabeFehler, euro, lade_yaml, pruefe_bedarf, pruefe_konfig
    from beschaffung.anbieter import AnbieterFehler
    from beschaffung.staffel import berechne, excel_matrix
    VORLAGE = Path(__file__).parent.parent / "konfig.yaml"

HEIM = Path(os.environ.get("BESCHAFFUNG_HOME") or Path.home() / ".beschaffung")
OBERFL = {"HASL bleifrei": "hasl_bleifrei", "ENIG (chemisch Gold)": "enig", "OSP": "osp", "HASL bleihaltig": "hasl_bleihaltig"}
FARBEN = {"grün": "gruen", "rot": "rot", "gelb": "gelb", "blau": "blau", "weiß": "weiss", "schwarz": "schwarz"}


def einstellungen() -> Path:
    """Legt beim ersten Start ~/.beschaffung/konfig.yaml an und lädt Zugangsdaten aus zugang.env."""
    HEIM.mkdir(parents=True, exist_ok=True)
    ziel = HEIM / "konfig.yaml"
    if not ziel.exists():
        shutil.copy(VORLAGE, ziel)
    zugang = HEIM / "zugang.env"
    if zugang.exists():
        for z in zugang.read_text(encoding="utf-8").splitlines():
            if "=" in z and not z.lstrip().startswith("#"):
                k, v = z.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
    return ziel


def oeffne(pfad: Path) -> None:
    wx.LaunchDefaultApplication(str(pfad))


def dateiname(name: str) -> str:
    return (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "anbieter") + ".yaml"


class Erfassen(wx.Dialog):
    """Preise eines Anbieters aus Online-Kalkulator oder Angebot eintragen."""

    def __init__(self, eltern, name: str, mengen: list[int], daten: dict, url: str):
        super().__init__(eltern, title=f"Preise erfassen: {name}")
        self.felder, self.mengen, self.alt = {}, mengen, daten
        s = wx.BoxSizer(wx.VERTICAL)
        if url:
            k = wx.Button(self, label="Kalkulator des Anbieters öffnen")
            k.Bind(wx.EVT_BUTTON, lambda _: webbrowser.open(url))
            s.Add(k, 0, wx.ALL, 10)
        g = wx.FlexGridSizer(2, 6, 12)
        staffel = {int(a): b for a, b in (daten.get("staffel") or {}).items()}
        for q in mengen:
            self._feld(g, f"p{q}", f"Gesamtpreis netto für {q} Stück (EUR)", staffel.get(q))
        self._feld(g, "versand_netto", "Versand netto (EUR)", daten.get("versand_netto"))
        self._feld(g, "liefertage", "Lieferzeit mit Versand (Kalendertage)", daten.get("liefertage"))
        self._feld(g, "land", "Lieferung aus (z. B. DE)", daten.get("land"))
        self._feld(g, "fertigungsland", "Fertigung in (z. B. DE)", daten.get("fertigungsland"))
        s.Add(g, 0, wx.ALL, 10)
        self.bindend = wx.CheckBox(self, label="Verbindliches Angebot (nicht nur Preisauskunft)")
        self.bindend.SetValue(bool(daten.get("bindend")))
        s.Add(self.bindend, 0, wx.LEFT | wx.BOTTOM, 10)
        s.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.ALL | wx.EXPAND, 10)
        self.SetSizerAndFit(s)

    def _feld(self, g, k, text, wert):
        g.Add(wx.StaticText(self, label=text), 0, wx.ALIGN_CENTER_VERTICAL)
        self.felder[k] = wx.TextCtrl(self, value="" if wert is None else str(wert).replace(".", ","), size=(120, -1))
        g.Add(self.felder[k])

    def ergebnis(self) -> dict:
        def zahl(k, name, typ=float):
            t = self.felder[k].GetValue().strip().replace(" ", "")
            if not t:
                return None
            if "," in t:                       # deutsche Schreibweise 1.234,50
                t = t.replace(".", "").replace(",", ".")
            elif re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
                raise EingabeFehler(f"{name}: '{t}' ist mehrdeutig, bitte mit Komma schreiben (z. B. 1234,00)")
            try:
                w = typ(t)
            except ValueError:
                raise EingabeFehler(f"{name}: '{t}' ist keine gültige Zahl") from None
            if not 0 <= w < 1e9:
                raise EingabeFehler(f"{name}: '{t}' ist nicht zulässig")
            return w
        d = dict(self.alt)
        # Stufen, die gerade nicht angezeigt werden, bleiben erhalten
        rest = {int(k): v for k, v in (d.get("staffel") or {}).items() if int(k) not in self.mengen}
        neu = {q: p for q in self.mengen if (p := zahl(f"p{q}", f"{q} Stück")) is not None}
        d["staffel"] = dict(sorted({**rest, **neu}.items()))
        d["versand_netto"], d["liefertage"] = zahl("versand_netto", "Versand"), zahl("liefertage", "Lieferzeit", int)
        for k in ("land", "fertigungsland"):
            d[k] = self.felder[k].GetValue().strip().upper()
            if d[k] and not re.fullmatch("[A-Z]{2}", d[k]):
                raise EingabeFehler("Länder bitte als zwei Buchstaben, z. B. DE")
        if not d["land"]:
            raise EingabeFehler("Bitte das Land angeben, aus dem geliefert wird")
        d["bindend"] = self.bindend.GetValue()
        d.pop("menge", None), d.pop("warenwert_netto", None)
        return d


class Antrag(wx.Dialog):
    def __init__(self, eltern, mengen, titel):
        super().__init__(eltern, title="Beschaffungsantrag erstellen")
        g = wx.FlexGridSizer(2, 6, 12)
        self.f = {}
        for k, t, w, h in (("vorgangsnummer", "Vorgangsnummer", f"{date.today():%Y}-", 1), ("titel", "Gegenstand", titel, 1),
                           ("wert", "Geschätzter Auftragswert netto (EUR)", "", 1), ("begruendung", "Begründung des Bedarfs", "", 4),
                           ("bedarfsstelle", "Bedarfsstelle", "", 1), ("haushaltsstelle", "Haushaltsstelle", "", 1),
                           ("weniger", "Falls unter 3 Angebote: Begründung", "", 2)):
            g.Add(wx.StaticText(self, label=t))
            self.f[k] = wx.TextCtrl(self, value=w, size=(330, 26 * h if h == 1 else 22 * h), style=wx.TE_MULTILINE if h > 1 else 0)
            g.Add(self.f[k])
        g.Insert(0, wx.StaticText(self, label="Stückzahl"))
        self.menge = wx.Choice(self, choices=[str(q) for q in mengen])
        self.menge.SetSelection(0)
        g.Insert(1, self.menge)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(g, 0, wx.ALL, 12)
        s.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.ALL | wx.EXPAND, 10)
        self.SetSizerAndFit(s)

    def w(self, k):
        return self.f[k].GetValue().strip()


class Fenster(wx.Dialog):
    def __init__(self, eltern, board):
        super().__init__(eltern, title="Preise vergleichen", style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.board, self.m, self.laeuft, self.online = board, None, False, False
        self.konfig_pfad = einstellungen()
        self.konfig = pruefe_konfig(lade_yaml(self.konfig_pfad))
        datei = Path(board.GetFileName())
        if not datei.name:
            raise EingabeFehler("Bitte die Platine zuerst speichern")
        self.name, self.ordner = datei.stem, datei.parent / "beschaffung" / datei.stem
        spez, hinweise = kicad.spezifikation(board)
        self.spez = spez

        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(wx.StaticText(self, label=f"{self.name}: " + (f"{spez['lagen']} Lagen, {spez['laenge_mm']:g} × {spez['breite_mm']:g} mm, "
              f"{spez['dicke_mm']:g} mm dick, {spez['min_bahn_abstand_mil']} mil, Bohrung ab {spez['min_bohrung_mm']:g} mm, FR-4, Kupfer außen {spez['kupfer_oz'] * 35} µm"
              + (f", innen {spez['kupfer_innen_oz'] * 35} µm" if spez["lagen"] > 2 else "")).replace(".", ",")),
              0, wx.ALL, 10)
        z = wx.BoxSizer(wx.HORIZONTAL)
        self.oberfl = self._wahl(z, "Oberfläche", OBERFL, spez["oberflaeche"])
        self.lack = self._wahl(z, "Lötstopplack", FARBEN, spez["loetstopplack"])
        self.tg = self._wahl(z, "Tg", {"130 °C": "TG130", "150 °C": "TG150", "170 °C": "TG170"}, spez["tg"])
        s.Add(z, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        z = wx.BoxSizer(wx.HORIZONTAL)
        self.mengen = self._text(z, "Stückzahlen", ", ".join(map(str, self.konfig.get("mengen") or [5, 10, 25, 50, 100])), 150)
        l = self.konfig.get("lieferung") or {}
        self.plz, self.ort = self._text(z, "PLZ", str(l.get("plz") or ""), 60), self._text(z, "Ort", str(l.get("ort") or ""), 120)
        s.Add(z, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        if hinweise:
            h = wx.StaticText(self, label="Bitte prüfen: " + "\n".join(hinweise))
            h.SetForegroundColour(wx.Colour(156, 87, 0))
            s.Add(h, 0, wx.LEFT | wx.BOTTOM, 10)
        self.tab = wx.grid.Grid(self)
        self.tab.CreateGrid(0, 0)
        self.tab.EnableEditing(False)
        self.tab.DisableDragRowSize()
        self.tab.Bind(wx.grid.EVT_GRID_CELL_LEFT_DCLICK, lambda e: self.erfasse(e.GetCol()))
        self.tab.Bind(wx.grid.EVT_GRID_LABEL_LEFT_DCLICK, lambda e: self.erfasse(e.GetCol()))
        self.tab.Bind(wx.grid.EVT_GRID_SELECT_CELL, self.zeige_grund)
        s.Add(self.tab, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        self.status = wx.StaticText(self, label="", style=wx.ST_NO_AUTORESIZE, size=(-1, 40))
        s.Add(self.status, 0, wx.EXPAND | wx.ALL, 10)
        k = wx.WrapSizer(wx.HORIZONTAL)
        self.knoepfe = []
        for t, f in (("Preise abrufen", self.abrufen), ("Design zu AISLER hochladen", self.aisler), ("Preise erfassen", self.erfasse_auswahl),
                     ("Excel öffnen", self.excel), ("Beschaffungsantrag…", self.antrag), ("Einstellungen", lambda _: oeffne(self.konfig_pfad))):
            b = wx.Button(self, label=t)
            b.Bind(wx.EVT_BUTTON, f)
            k.Add(b, 0, wx.RIGHT | wx.BOTTOM, 8)
            self.knoepfe.append(b)
        s.Add(k, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
        self.SetSizer(s)
        self.SetSize((980, 520))
        self.Bind(wx.EVT_CLOSE, self.schliessen)
        wx.CallAfter(self.abrufen, None, False)   # beim Öffnen nur erfasste Preise, Abfrage erst nach Prüfung der Angaben

    def _wahl(self, z, t, werte, aktuell):
        z.Add(wx.StaticText(self, label=t), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        c = wx.Choice(self, choices=list(werte))
        c.SetSelection(list(werte.values()).index(aktuell))
        z.Add(c, 0, wx.RIGHT, 12)
        return c

    def _text(self, z, t, w, b):
        z.Add(wx.StaticText(self, label=t), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        c = wx.TextCtrl(self, value=w, size=(b, -1))
        z.Add(c, 0, wx.RIGHT, 12)
        return c

    def melde(self, t):
        wx.MessageBox(str(t), "Preise vergleichen", wx.ICON_WARNING, self)

    def bedarf(self) -> dict:
        l = self.konfig.get("lieferung") or {}
        # fehlender Ort verhindert nur Schnittstellen, die ihn brauchen; erfasste Preise bleiben vergleichbar
        return {"art": "leiterplatte", "titel": f"Leiterplatte {self.name}",
                "spezifikation": {**self.spez, "oberflaeche": OBERFL[self.oberfl.GetStringSelection()], "loetstopplack": FARBEN[self.lack.GetStringSelection()],
                                  "tg": "TG" + self.tg.GetStringSelection()[:3]},
                "lieferung": {"land_iso": l.get("land_iso") or "DE", "land_name": l.get("land_name") or "Germany",
                              "plz": self.plz.GetValue().strip() or "00000", "ort": self.ort.GetValue().strip() or "nicht angegeben"}}

    def lese_mengen(self) -> list[int]:
        try:
            q = sorted({int(t) for t in re.split(r"[,;\s]+", self.mengen.GetValue().strip()) if t})
        except ValueError:
            q = []
        if not q or q[0] < 1 or len(q) > 12:
            raise EingabeFehler("Bitte 1 bis 12 Stückzahlen angeben, z. B. 5, 10, 25")
        return q

    # Netzwerkarbeit läuft im Hintergrund, Zugriffe auf KiCad und Fenster nur im Hauptthread
    def hintergrund(self, text, arbeit, fertig):
        if self.laeuft:
            return
        self.laeuft = True
        self.status.SetLabel(text)
        for b in self.knoepfe:
            b.Disable()

        def lauf():
            try:
                erg, fehler = arbeit(), None
            except (EingabeFehler, AnbieterFehler) as e:
                erg, fehler = None, str(e)
            except Exception as e:
                erg, fehler = None, f"Unerwarteter Fehler ({type(e).__name__}): {e}"
            wx.CallAfter(ende, erg, fehler)

        def ende(erg, fehler):
            if not self:
                return
            self.laeuft = False
            for b in self.knoepfe:
                b.Enable()
            self.status.SetLabel("")
            if fehler:
                self.status.SetLabel(fehler)
                self.melde(fehler)
            else:
                fertig(erg)
        threading.Thread(target=lauf, daemon=True).start()

    def schliessen(self, e):
        if self.laeuft and e.CanVeto():
            e.Veto()
            self.status.SetLabel("Abruf läuft noch, bitte kurz warten.")
        else:
            self.Destroy()

    def abrufen(self, _=None, online=True):
        try:
            self.konfig = pruefe_konfig(lade_yaml(self.konfig_pfad))
            mengen, bedarf = self.lese_mengen(), pruefe_bedarf(self.bedarf(), nur_technik=True)
        except EingabeFehler as e:
            return self.melde(e)
        # eigene Kopie der offenen Schnittstellen: ohne Lieferort keine Abfrage mit Platzhaltern nach außen
        konfig = dict(self.konfig)
        ohne_ort = not (self.plz.GetValue().strip() and self.ort.GetValue().strip())
        if ohne_ort or not online:
            konfig["anbieter"] = {}
        self.online = online
        aus = self.ordner / "ausgabe"
        aus.mkdir(parents=True, exist_ok=True)

        def fertig(m):
            self.m = m
            self.zeichne()
            aktiv = any((a or {}).get("aktiv") for a in (self.konfig.get("anbieter") or {}).values())
            t = "Preise je Stück, brutto frei Haus. Doppelklick auf eine Spalte: Preise erfassen."
            if not online and aktiv:
                t = "Bitte Angaben prüfen, dann „Preise abrufen“ klicken. " + t
            elif ohne_ort and aktiv:
                t = "Schnittstellen nicht abgefragt: bitte PLZ und Ort eintragen. " + t
            self.status.SetLabel(t)
        self.hintergrund("Preise werden abgerufen …", lambda: berechne(bedarf, konfig, mengen, self.ordner / "angebote", aus, melde=lambda *_: None), fertig)

    def zeichne(self):
        m, g = self.m, self.tab
        g.BeginBatch()
        if g.GetNumberRows():
            g.DeleteRows(0, g.GetNumberRows())
        if g.GetNumberCols():
            g.DeleteCols(0, g.GetNumberCols())
        g.AppendRows(len(m.mengen))
        g.AppendCols(len(m.anbieter))
        for c, n in enumerate(m.anbieter):
            g.SetColLabelValue(c, n)
        for r, q in enumerate(m.mengen):
            g.SetRowLabelValue(r, f"{q} St.")
            for c, n in enumerate(m.anbieter):
                p, z = m.stueckpreis(q, n), m.zellen.get((q, n))
                g.SetCellValue(r, c, euro(p) if p else "–")
                g.SetCellAlignment(r, c, wx.ALIGN_RIGHT, wx.ALIGN_CENTER)
                schrift = g.GetDefaultCellFont()
                if m.bester(q) == n:
                    g.SetCellBackgroundColour(r, c, wx.Colour(198, 224, 180))
                    g.SetCellTextColour(r, c, wx.BLACK)
                    schrift = schrift.Bold()
                elif not (z and z.rang):
                    g.SetCellTextColour(r, c, wx.Colour(128, 128, 128))
                    schrift = schrift.Strikethrough() if p else schrift
                g.SetCellFont(r, c, schrift)
        g.AutoSizeColumns()
        for c in range(len(m.anbieter)):
            g.SetColSize(c, max(g.GetColSize(c), 110))
        g.EndBatch()

    def zeige_grund(self, e):
        if self.m and not self.laeuft and e.GetRow() < len(self.m.mengen) and e.GetCol() < len(self.m.anbieter):
            q, n = self.m.mengen[e.GetRow()], self.m.anbieter[e.GetCol()]
            self.status.SetLabel(f"{n}, {q} Stück: {self.m.grund(q, n) or 'wertbar'}")
        e.Skip()

    def erfasse_auswahl(self, _):
        self.erfasse(self.tab.GetGridCursorCol())

    def erfasse(self, spalte):
        if self.laeuft or not self.m or not 0 <= spalte < len(self.m.anbieter):
            return
        name = self.m.anbieter[spalte]
        pfad = next((p for p in sorted((self.ordner / "angebote").glob("*.yaml")) if lade_yaml(p).get("anbieter") == name),
                    self.ordner / "angebote" / dateiname(name))
        eintrag = next((a for a in self.konfig.get("manuelle_anbieter") or [] if a["name"] == name), {})
        daten = lade_yaml(pfad) if pfad.exists() else {"anbieter": name, "land": eintrag.get("land"), "waehrung": "EUR"}
        if daten.get("waehrung", "EUR") != "EUR":
            return self.melde(f"Angebot in {daten['waehrung']}: bitte direkt in {pfad} bearbeiten")
        with Erfassen(self, name, self.m.mengen, daten, eintrag.get("url", "")) as d:
            while d.ShowModal() == wx.ID_OK:
                try:
                    neu = d.ergebnis()
                except EingabeFehler as e:
                    self.melde(e)
                    continue
                neu["eingegangen_am"], neu["fuer_spezifikation"] = date.today(), self.bedarf()["spezifikation"]
                pfad.parent.mkdir(parents=True, exist_ok=True)
                pfad.write_text(yaml.safe_dump(neu, allow_unicode=True, sort_keys=False), encoding="utf-8")
                return self.abrufen(online=self.online)

    def aisler(self, _):
        if wx.MessageBox("Die Gerber- und Bohrdaten dieser Platine werden an AISLER (aisler.net) übertragen.\n"
                         "Danach öffnet sich die Projektseite mit dem Preis. Bestellt wird nichts.\n\nHochladen?",
                         "Design zu AISLER hochladen", wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION, self) != wx.YES:
            return
        merker = self.ordner / "aisler_projekt.txt"
        try:
            projekt = kicad.aisler_projekt(self.board) or (merker.read_text().strip() if merker.exists() else "")
            z = kicad.gerber(self.board, self.ordner / "gerber.zip")
        except (AnbieterFehler, OSError) as e:
            return self.melde(e)

        def fertig(erg):
            merker.write_text(erg[0])
            webbrowser.open(erg[1])
            self.status.SetLabel("AISLER-Projekt im Browser geöffnet. Preise ablesen und per Doppelklick auf die Spalte AISLER eintragen.")
        self.hintergrund("Design wird zu AISLER hochgeladen …", lambda: kicad.aisler_hochladen(z, self.name, projekt), fertig)

    def excel(self, _):
        if self.m:
            p = self.ordner / "Preistabelle.xlsx"
            try:
                excel_matrix(p, self.m)
            except PermissionError:
                return self.melde("Bitte die geöffnete Preistabelle.xlsx zuerst schließen")
            oeffne(p)

    def antrag(self, _):
        if not self.m:
            return
        with Antrag(self, self.m.mengen, f"Leiterplatte {self.name}") as d:
            while d.ShowModal() == wx.ID_OK:
                b = {**self.bedarf(), "vorgangsnummer": d.w("vorgangsnummer"), "titel": d.w("titel"), "begruendung": d.w("begruendung"),
                     "menge": self.m.mengen[d.menge.GetSelection()], "bedarfsstelle": d.w("bedarfsstelle"), "haushaltsstelle": d.w("haushaltsstelle"),
                     "geschaetzter_auftragswert_netto": d.w("wert").replace(".", "").replace(",", ".")}
                try:
                    if not (self.plz.GetValue().strip() and self.ort.GetValue().strip()):
                        raise EingabeFehler("Bitte im Hauptfenster PLZ und Ort der Lieferung eintragen")
                    pruefe_bedarf(dict(b))
                except EingabeFehler as e:
                    self.melde(e)
                    continue
                return self._antrag(b, d.w("weniger"))

    def _antrag(self, b, weniger):
        pfad = self.ordner / f"bedarf_{b['vorgangsnummer']}.yaml"
        pfad.write_text(yaml.safe_dump(b, allow_unicode=True, sort_keys=False), encoding="utf-8")
        a = argparse.Namespace(bedarf=pfad, konfig=self.konfig_pfad, ausgabe=str(self.ordner / "ausgabe"),
                               angebote=str(self.ordner / "angebote"), begruendung_weniger=weniger)
        datei = self.ordner / "ausgabe" / b["vorgangsnummer"] / "Beschaffungsantrag.docx"

        def arbeit():
            text = io.StringIO()
            with contextlib.redirect_stdout(text):
                code = cli.lauf(a, True)
            if code:
                raise EingabeFehler("\n".join(z for z in text.getvalue().splitlines() if z.startswith(("ACHTUNG", "Kein Antrag"))))
            return datei

        def fertig(p):
            self.status.SetLabel(f"Antrag und Preisvergleich gespeichert: {p.parent}")
            oeffne(p)
        self.hintergrund("Antrag wird erstellt …", arbeit, fertig)


def starte(board):
    eltern = next((f for f in wx.GetTopLevelWindows() if f.GetName() == "PcbFrame"), None)
    f = Fenster(eltern, board)
    f.Show()
    return f
