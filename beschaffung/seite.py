"""Lokale Webseite mit dem Preisvergleich. Der Server ist nur vom eigenen Rechner aus erreichbar (127.0.0.1),
und jede Adresse enthält eine zufällige Kennung, damit fremde Webseiten nicht darauf zugreifen können."""
from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import os
import re
import secrets
import shutil
import threading
import zipfile
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

import yaml

from . import bauteile as B
from . import cli, kicad
from .anbieter import AnbieterFehler
from .modell import ABSCHNITT, ZUGANG, EingabeFehler, euro, lade_yaml, nur_eu, pruefe_bedarf, pruefe_konfig, quellen
from .staffel import Matrix, berechne, excel_matrix

HEIM = Path(os.environ.get("BESCHAFFUNG_HOME") or Path.home() / ".beschaffung")
AUSWAHL = {"oberflaeche": {"hasl_bleifrei": "HASL bleifrei", "enig": "ENIG (chemisch Gold)", "osp": "OSP", "hasl_bleihaltig": "HASL bleihaltig"},
           "loetstopplack": {"gruen": "grün", "rot": "rot", "gelb": "gelb", "blau": "blau", "weiss": "weiß", "schwarz": "schwarz"},
           "tg": {"TG130": "130 °C", "TG150": "150 °C", "TG170": "170 °C"}}
UMFANG = {"komplett": "komplett mit Leiterplatten und Bauteilen", "beistellung": "nur Bestückung, Material beigestellt"}
BRAUCHT_ORT = ("pcbway", "jlcpcb")


def einstellungen(vorlage: Path) -> Path:
    """Legt beim ersten Start ~/.beschaffung/konfig.yaml an und lädt Zugangsdaten aus zugang.env."""
    HEIM.mkdir(parents=True, exist_ok=True)
    ziel = HEIM / "konfig.yaml"
    if not ziel.exists():
        shutil.copy(vorlage, ziel)
    else:                                    # neue Abschnitte ergänzen, vorhandene Einstellungen nicht anfassen
        vorhanden, neu = lade_yaml(ziel), lade_yaml(vorlage)
        fehlt = {k: v for k, v in neu.items() if k not in vorhanden}
        if fehlt:
            with ziel.open("a", encoding="utf-8") as f:
                f.write("\n# ergänzt durch neue Programmversion\n" + yaml.safe_dump(fehlt, allow_unicode=True, sort_keys=False))
    zugang = HEIM / "zugang.env"
    if zugang.exists():
        for z in zugang.read_text(encoding="utf-8").splitlines():
            if "=" in z and not z.lstrip().startswith("#"):
                k, v = z.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
    return ziel


def zahl(text, name: str, typ=float):
    """Liest deutsche Schreibweise (1.234,50). Mehrdeutiges wie 1.234 wird abgelehnt."""
    t = str(text or "").strip().replace(" ", "")
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        raise EingabeFehler(f"{name}: „{t}“ ist mehrdeutig, bitte mit Komma schreiben (z. B. 1234,00)")
    try:
        w = typ(t)
    except ValueError:
        raise EingabeFehler(f"{name}: „{t}“ ist keine gültige Zahl") from None
    if not 0 <= w < 1e9:
        raise EingabeFehler(f"{name}: „{t}“ ist nicht zulässig")
    return w


class Vorgang:
    """Leiterplatte zum Zeitpunkt des Klicks. Greift danach nicht mehr auf KiCad zu."""
    art, reiter, ueberschrift = "leiterplatte", "Leiterplatte", "Preis je Stück, brutto einschließlich Versand"
    auswahl = AUSWAHL

    def __init__(self, name: str, ordner: Path, spez: dict, hinweise: list[str], konfig_pfad: Path,
                 gerber: Path | None = None, aisler_projekt: str = ""):
        self.name, self.ordner, self.konfig_pfad, self.gerber = name, ordner, konfig_pfad, gerber
        self.konfig = pruefe_konfig(lade_yaml(konfig_pfad))
        self.spez, self.hinweise, self.projekt = dict(spez), list(hinweise), aisler_projekt
        l = self.konfig.get("lieferung") or {}
        self.plz, self.ort = str(l.get("plz") or ""), str(l.get("ort") or "")
        self.mengen = list(self.konfig.get("mengen") or [5, 10, 25, 50, 100])
        self.m: Matrix | None = None
        self.m_spez: dict = {}
        self.dateien: dict[str, Path] = {}
        self.sperre = threading.RLock()
        self.gruppe: tuple[Vorgang, ...] = ()
        self.ordner.mkdir(parents=True, exist_ok=True)
        # frühere Bestätigung gilt nur für Angaben, die nicht in der Platine festgelegt sind
        self.merker = ordner / "ausfuehrung.yaml"
        alt = lade_yaml(self.merker) if self.merker.exists() else {}
        for k, w in (alt.get("auswahl") or {}).items():
            if k in self.auswahl and k in AUSWAHL and w in AUSWAHL[k] and (k == "tg" or any(self._betrifft(h, k) for h in hinweise)):
                self.spez[k] = w
        if alt.get("mengen"):
            self.mengen = alt["mengen"]
        self.plz, self.ort = alt.get("plz") or self.plz, alt.get("ort") or self.ort
        self.bestaetigt = not hinweise or alt.get("hinweise") == self.hinweise

    @staticmethod
    def _betrifft(hinweis: str, feld: str) -> bool:
        return hinweis.startswith({"oberflaeche": "Oberfläche", "loetstopplack": "Farbe des Lötstopplacks"}.get(feld, "\0"))

    def spezifikation(self) -> dict:
        return dict(self.spez)

    def _zusatz(self) -> dict:
        return {}

    def beschreibung(self) -> str:
        s, de = self.spez, lambda w: f"{w:g}".replace(".", ",")
        return (f"{s['lagen']} Lagen, {de(s['laenge_mm'])} × {de(s['breite_mm'])} mm, {de(s['dicke_mm'])} mm dick, FR-4, Leiterbahn/Abstand "
                f"{s['min_bahn_abstand_mil']} mil, Bohrung ab {de(s['min_bohrung_mm'])} mm, Kupfer außen {s['kupfer_oz'] * 35} µm"
                + (f", innen {s.get('kupfer_innen_oz', 1) * 35} µm" if s["lagen"] > 2 else ""))

    def bedarf(self) -> dict:
        l = self.konfig.get("lieferung") or {}
        return {"art": self.art, "titel": f"{self.reiter} {self.name}", "spezifikation": self.spezifikation(),
                **self._zusatz(), "lieferung": {"land_iso": l.get("land_iso") or "DE", "land_name": l.get("land_name") or "Germany",
                              "plz": self.plz or "00000", "ort": self.ort or "nicht angegeben"}}

    # --- Aktionen der Seite ---
    def abrufen(self, d: dict) -> None:
        try:
            mengen = sorted({int(t) for t in re.split(r"[,;\s]+", str(d.get("mengen", "")).strip()) if t})
        except ValueError:
            mengen = []
        if not mengen or mengen[0] < 1 or len(mengen) > 12:
            raise EingabeFehler("Bitte 1 bis 12 Stückzahlen angeben, z. B. 5, 10, 25")
        gemerkt = self._uebernimm(d)
        self.mengen, self.plz, self.ort = mengen, str(d.get("plz", "")).strip(), str(d.get("ort", "")).strip()
        self.bestaetigt = True
        for v in self.gruppe:                  # Lieferort nur einmal eingeben
            if not (v.plz or v.ort):
                v.plz, v.ort = self.plz, self.ort
        self.merker.write_text(yaml.safe_dump({**gemerkt, "mengen": mengen,
                                               "plz": self.plz, "ort": self.ort}, allow_unicode=True), encoding="utf-8")
        self.rechne()

    def _uebernimm(self, d: dict) -> dict:
        for k, werte in self.auswahl.items():
            if d.get(k) not in werte:
                raise EingabeFehler(f"Unbekannte Auswahl für {k}")
        wahl = {k: d[k] for k in self.auswahl}
        self.spez.update(wahl)
        return {"hinweise": self.hinweise, "auswahl": wahl}

    def rechne(self) -> None:
        self.konfig = pruefe_konfig(lade_yaml(self.konfig_pfad))
        konfig, anbieter = dict(self.konfig), dict(self.konfig.get(ABSCHNITT.get(self.art, ("anbieter",))[0]) or {})
        ohne_ort = {}
        if not (self.plz and self.ort):          # keine Platzhalteradresse nach außen geben
            for k in BRAUCHT_ORT:
                if (anbieter.get(k) or {}).get("aktiv"):
                    ohne_ort[anbieter.pop(k).get("name", k)] = "nicht abgefragt: PLZ und Ort fehlen"
        konfig[ABSCHNITT.get(self.art, ("anbieter",))[0]] = anbieter
        aus = self.ordner / "ausgabe"
        aus.mkdir(parents=True, exist_ok=True)
        m = berechne(pruefe_bedarf(self.bedarf(), nur_technik=True), konfig, self.mengen, self.ordner / "angebote", aus, melde=lambda *_: None)
        for n, grund in ohne_ort.items():
            m.anbieter.append(n)
            m.fehler.update({(q, n): grund for q in self.mengen})
        self.m, self.m_spez = m, self.spezifikation()

    def _angebotsdatei(self, name: str) -> Path:
        ordner = self.ordner / "angebote"
        gleich = next((p for p in sorted(ordner.glob("*.yaml")) if lade_yaml(p).get("anbieter") == name), None)
        return gleich or ordner / ((re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "anbieter") + ".yaml")

    def preis(self, d: dict) -> None:
        name = str(d.get("anbieter", "")).strip()
        if not name:
            raise EingabeFehler("Bitte den Anbieter angeben")
        if any(a.get("name", k) == name for k, a in quellen(self.konfig, self.art)[0].items()):
            raise EingabeFehler(f"{name} wird automatisch abgefragt")
        pfad = self._angebotsdatei(name)
        if pfad.exists() and lade_yaml(pfad).get("anbieter") != name:
            raise EingabeFehler(f"Ein Anbieter mit ähnlichem Namen ist schon erfasst ({pfad.name})")
        alt = lade_yaml(pfad) if pfad.exists() else {"anbieter": name, "waehrung": "EUR"}
        if alt.get("waehrung", "EUR") != "EUR":
            raise EingabeFehler(f"Angebot in {alt['waehrung']}: bitte direkt in {pfad} bearbeiten")
        spez = self.bedarf()["spezifikation"]
        # alte, nicht angezeigte Stufen nur behalten, wenn sie für dieselbe Ausführung gelten
        gleich = alt.get("fuer_spezifikation") in (None, spez)
        staffel = {int(k): v for k, v in (alt.get("staffel") or {}).items() if gleich and int(k) not in self.mengen}
        for q in self.mengen:
            if (p := zahl((d.get("preise") or {}).get(str(q)), f"{q} Stück")) is not None:
                staffel[q] = p
        neu = {**alt, "staffel": dict(sorted(staffel.items())), "versand_netto": zahl(d.get("versand"), "Versand"),
               "liefertage": zahl(d.get("liefertage"), "Lieferzeit", int), "bindend": bool(d.get("bindend")),
               "eingegangen_am": date.today(), "fuer_spezifikation": spez}
        for k, t in (("land", "Lieferland"), ("fertigungsland", "Fertigungsland")):
            neu[k] = str(d.get(k, "")).strip().upper()
            if k == "fertigungsland" and self.art == "bauteile" and not neu[k]:
                continue
            if not re.fullmatch("[A-Z]{2}", neu[k]):
                raise EingabeFehler(f"{t} bitte als zwei Buchstaben angeben, z. B. DE")
        neu.pop("menge", None), neu.pop("warenwert_netto", None)
        pfad.parent.mkdir(parents=True, exist_ok=True)
        pfad.write_text(yaml.safe_dump(neu, allow_unicode=True, sort_keys=False), encoding="utf-8")
        self.rechne()

    def aisler(self, _: dict) -> dict:
        if not self.gerber or not self.gerber.is_file():
            raise EingabeFehler("Gerberdaten fehlen: bitte aus KiCad heraus erneut senden")
        merker = self.ordner / "aisler_projekt.txt"
        projekt = self.projekt or (merker.read_text().strip() if merker.exists() else "")
        projekt, adresse = kicad.aisler_hochladen(self.gerber, self.name, projekt)
        if not adresse.startswith(kicad.AISLER + "/"):
            raise AnbieterFehler("AISLER: unerwartete Adresse in der Antwort")
        merker.write_text(projekt)
        return {"adresse": adresse}

    def _anfragedateien(self, z: zipfile.ZipFile, bedarf: dict, tmp: Path) -> None:
        if not self.gerber or not self.gerber.is_file():
            raise EingabeFehler("Gerberdaten fehlen: bitte aus KiCad heraus erneut senden")
        z.write(self.gerber, "gerber.zip")

    def anfrage(self, d: dict) -> dict:
        """Stellt Anfragetext und Anlagen zusammen. Versendet nichts."""
        if d.get("menge") not in self.mengen:
            raise EingabeFehler("Bitte eine Stückzahl aus der Tabelle wählen")
        if not (self.plz and self.ort):
            raise EingabeFehler("Bitte zuerst PLZ und Ort der Lieferung eintragen und Preise abrufen")
        try:
            frist = date.fromisoformat(str(d.get("frist")))
        except ValueError:
            raise EingabeFehler("Bitte eine Angebotsfrist wählen") from None
        nr = str(d.get("vorgangsnummer", "")).strip()
        if not nr:
            raise EingabeFehler("Bitte die Vorgangsnummer angeben")
        b = pruefe_bedarf({**self.bedarf(), "menge": d["menge"], "vorgangsnummer": nr}, nur_technik=True)
        aus = self.ordner / "ausgabe"
        aus.mkdir(parents=True, exist_ok=True)
        ziel = aus / f"Angebotsanfrage_{self.reiter}.zip"
        with zipfile.ZipFile(ziel, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("Angebotsanfrage.txt", cli.anfragetext(b, self.konfig, f"{frist:%d.%m.%Y}").replace("\n", "\r\n").encode("utf-8-sig"))
            self._anfragedateien(z, b, aus)
        self.dateien[ziel.name] = ziel
        return {"dateien": [ziel.name], "ordner": str(aus)}

    def antrag(self, d: dict) -> dict:
        if not (self.plz and self.ort):
            raise EingabeFehler("Bitte zuerst PLZ und Ort der Lieferung eintragen und Preise abrufen")
        if d.get("menge") not in self.mengen:
            raise EingabeFehler("Bitte eine Stückzahl aus der Tabelle wählen")
        t = lambda k: str(d.get(k, "")).strip()
        b = {**self.bedarf(), **{k: t(k) for k in ("vorgangsnummer", "titel", "begruendung", "bedarfsstelle", "haushaltsstelle")},
             "menge": d["menge"], "geschaetzter_auftragswert_netto": zahl(d.get("wert"), "Geschätzter Auftragswert")}
        if not re.fullmatch(r"[\w-][\w .-]{0,59}", b["vorgangsnummer"]):
            raise EingabeFehler("Vorgangsnummer: nur Buchstaben, Ziffern, Punkt, Bindestrich und Leerzeichen")
        pruefe_bedarf(dict(b))
        pfad = self.ordner / f"bedarf_{b['vorgangsnummer']}.yaml"
        pfad.write_text(yaml.safe_dump(b, allow_unicode=True, sort_keys=False), encoding="utf-8")
        a = argparse.Namespace(bedarf=pfad, konfig=self.konfig_pfad, ausgabe=str(self.ordner / "ausgabe"),
                               angebote=str(self.ordner / "angebote"), begruendung_weniger=t("weniger"))
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            code = cli.lauf(a, True)
        if code:
            raise EingabeFehler(" ".join(z for z in text.getvalue().splitlines() if z.startswith("ACHTUNG"))
                                + " Bitte weitere Preise eintragen oder unten eine Begründung angeben.")
        ziel = self.ordner / "ausgabe" / b["vorgangsnummer"]
        for n in ("Beschaffungsantrag.docx", "Preisvergleich.xlsx"):
            self.dateien[n] = ziel / n
        return {"dateien": ["Beschaffungsantrag.docx", "Preisvergleich.xlsx"], "ordner": str(ziel)}

    def _zustand(self) -> dict:
        return {}

    def datei(self, name: str) -> Path | None:
        if name == "Preistabelle.xlsx" and self.m:
            p = self.ordner / "ausgabe" / name
            excel_matrix(p, self.m, self.ueberschrift)
            return p
        return self.dateien.get(name)

    def zustand(self) -> dict:
        if self.m and self.m_spez != self.spezifikation():      # z. B. Oberfläche oder Stückliste inzwischen geändert
            self.m = None
        k, m = self.konfig, self.m
        autom, hand = quellen(k, self.art)
        manuell = {a["name"]: a for a in hand}
        auto = {a.get("name", s) for s, a in autom.items()}
        spalten = []
        for n in m.anbieter if m else []:
            p = self._angebotsdatei(n)
            alt = lade_yaml(p) if n not in auto and p.exists() else {}
            spalten.append({"name": n, "automatisch": n in auto, "url": manuell.get(n, {}).get("url", ""), "erfasst": {
                "preise": {str(q): v for q, v in (alt.get("staffel") or {}).items()}, "versand": alt.get("versand_netto"),
                "liefertage": alt.get("liefertage"), "land": alt.get("land") or manuell.get(n, {}).get("land", ""),
                "fertigungsland": alt.get("fertigungsland") or "", "bindend": bool(alt.get("bindend"))}})
        zeilen = []
        for q in self.mengen if m else []:
            zellen = []
            for n in m.anbieter:
                z, p = m.zellen.get((q, n)), m.stueckpreis(q, n)
                zellen.append({"preis": euro(p) if p else None, "gueltig": bool(z and z.rang), "bester": m.bester(q) == n, "grund": m.grund(q, n),
                               "gesamt": euro(z.brutto) if p else None, "tage": z.angebot.liefertage if z else None})
            zeilen.append({"menge": q, "zellen": zellen, "gueltig": sum(z["gueltig"] for z in zellen)})
        return {"name": self.name, "art": self.art, "hinweise": self.hinweise, "ueberschrift": self.ueberschrift, "beschreibung": self.beschreibung(),
                "felder": {n: {"wert": self.spez.get(n), "auswahl": w} for n, w in self.auswahl.items()}, **self._zustand(), "bestaetigt": self.bestaetigt,
                "mengen": self.mengen, "plz": self.plz, "ort": self.ort, "spalten": spalten, "zeilen": zeilen, "demo": bool(m and m.demo),
                "min_angebote": int(k["vergabe"]["min_angebote"]), "nur_eu": nur_eu(k, self.art), "aisler": self.art == "leiterplatte" and bool(self.gerber),
                "konfig": str(self.konfig_pfad), "jahr": date.today().year,
                "kurse": f"{m.kurse.quelle}, {m.kurse.stand}" if m and m.kurse.stand != "-" else ""}


class Bauteile(Vorgang):
    """Stückliste mit Preisen der Distributoren."""
    art, reiter, ueberschrift = "bauteile", "Bauteile", "Bauteilkosten je Platine, brutto einschließlich Versand"
    auswahl: dict = {}

    def __init__(self, name: str, ordner: Path, teile: list[dict], konfig_pfad: Path, platine: Vorgang | None = None):
        self.teile, self.nummern_datei = teile, ordner / "herstellernummern.yaml"
        super().__init__(name, ordner, {"reserve_prozent": 0}, [], konfig_pfad)
        alt = lade_yaml(self.merker) if self.merker.exists() else {}
        self.spez["reserve_prozent"] = alt.get("reserve_prozent", 0)
        if platine and not alt:
            self.plz, self.ort, self.mengen = platine.plz, platine.ort, platine.mengen
        self.ergaenzt = {k: str(w) for k, w in (lade_yaml(self.nummern_datei) if self.nummern_datei.exists() else {}).items()}
        self._ordne()

    def _ordne(self) -> None:
        self.liste = B.gruppiere(self.teile, self.ergaenzt)
        self.kauf = [{k: w for k, w in p.items() if k not in ("fest", "aus")} for p in self.liste if not p["aus"]]
        self.bestaetigt = bool(self.kauf) and (all(p["mpn"] or p["nr"] for p in self.kauf) or not quellen(self.konfig, self.art)[0])

    def spezifikation(self) -> dict:
        return {"positionen": len(self.kauf), "bauteile_je_platine": sum(p["je_platine"] for p in self.kauf), **self.spez,
                "stueckliste": B.pruefsumme(self.kauf)}

    def _zusatz(self) -> dict:
        return {"stueckliste": self.kauf}

    def beschreibung(self) -> str:
        s = self.spezifikation()
        return f"{s['positionen']} verschiedene Bauteile, {s['bauteile_je_platine']} Stück je Platine"

    def _uebernimm(self, d: dict) -> dict:
        reserve = zahl(d.get("reserve"), "Reserve") or 0
        if reserve > 100:
            raise EingabeFehler("Reserve: höchstens 100 %")
        nummern = d.get("nummern") or {}
        if not isinstance(nummern, dict):
            raise EingabeFehler("ungültige Herstellernummern")
        self.spez["reserve_prozent"] = int(reserve) if reserve == int(reserve) else reserve
        offen = {p["id"] for p in self.liste if not p["fest"]}
        self.ergaenzt.update({k: str(w).strip()[:80] for k, w in nummern.items() if k in offen})
        self.nummern_datei.write_text(yaml.safe_dump(self.ergaenzt, allow_unicode=True), encoding="utf-8")
        self._ordne()
        return {"reserve_prozent": self.spez["reserve_prozent"]}

    def _anfragedateien(self, z, bedarf, tmp) -> None:
        B.excel_stueckliste(tmp / "Stueckliste.xlsx", bedarf)
        z.write(tmp / "Stueckliste.xlsx", "Stueckliste.xlsx")

    def _zustand(self) -> dict:
        m, vergleich = self.m, {}
        for q in self.mengen if m and self.m_spez == self.spezifikation() else []:
            zellen: dict[str, dict] = {}
            for n in m.anbieter:
                z = m.zellen.get((q, n))
                if not z or not z.angebot.positionen or z.kurs == 0 or any(a.startswith(("nicht aus der EU", "kein Wechselkurs")) for a in z.ausschluss):
                    continue
                for p in z.angebot.positionen:
                    zellen.setdefault(p["id"], {})[n] = ({"_": p["summe"] / z.kurs, "summe": euro(p["summe"] / z.kurs), "nr": p["nr"], "stueck": p["stueck"],
                                                          "bestand": p["bestand"]} if "summe" in p else {"grund": p["grund"]})
            summe, wer = 0, set()
            for je in zellen.values():
                mit = {n: c.pop("_") for n, c in je.items() if "_" in c}
                if mit:
                    bester = min(mit, key=mit.get)
                    je[bester]["bester"], summe = True, summe + mit[bester]
                    wer.add(bester)
            voll = bool(zellen) and all(any(c.get("bester") for c in je.values()) for je in zellen.values())
            vergleich[str(q)] = {"zellen": zellen, "aufteilung": f"{euro(summe)} netto ohne Versand bei " + ", ".join(sorted(wer)) if voll else ""}
        b = {**self.bedarf(), "menge": 1}
        return {"reserve": self.spez["reserve_prozent"], "vergleich": vergleich, "ohne_zugang": [a.get("name", k) for k, a in (self.konfig.get("distributoren") or {}).items()
                                if k in ZUGANG and a.get("aktiv") and k not in quellen(self.konfig, self.art)[0]],
                "stueckliste": [{**{k: p[k] for k in ("id", "wert", "gehaeuse", "mpn", "fest", "aus", "je_platine")}, "refs": ", ".join(p["refs"]),
                                 "bedarf": {str(q): B.benoetigt(p, {**b, "menge": q}) for q in self.mengen}} for p in self.liste]}


class Bestueckung(Vorgang):
    """Bestückung (PCBA); übernimmt die Ausführung der Leiterplatte und die Stückliste aus den anderen Reitern."""
    art, reiter, ueberschrift = "bestueckung", "Bestückung", "Preis je bestückter Platine, brutto einschließlich Versand"
    auswahl = {"umfang": UMFANG}

    def __init__(self, platine: Vorgang, bauteile: Bauteile, orte: list[dict], ordner: Path):
        self.platine, self.bauteile, self.orte = platine, bauteile, orte
        super().__init__(platine.name, ordner, {"umfang": "komplett"}, [], platine.konfig_pfad, platine.gerber)
        alt = lade_yaml(self.merker) if self.merker.exists() else {}
        if (alt.get("auswahl") or {}).get("umfang") in UMFANG:
            self.spez["umfang"] = alt["auswahl"]["umfang"]
        if not alt:
            self.plz, self.ort, self.mengen = platine.plz, platine.ort, platine.mengen

    def spezifikation(self) -> dict:
        aus = {r for p in self.bauteile.liste if p["aus"] for r in p["refs"]}
        o = [t for t in self.orte if t["ref"] not in aus]
        seiten = {t["unten"] for t in o}
        return {**self.spez, "verschiedene_bauteile": len({(t["mpn"] or t["wert"], t["gehaeuse"]) for t in o}), "smd_bauteile": sum(not t["tht"] for t in o),
                "tht_bauteile": sum(t["tht"] for t in o), "seiten": max(1, len(seiten)), **({"nur_unterseite": True} if seiten == {True} else {}),
                "stueckliste": B.pruefsumme(self.bauteile.kauf), **self.platine.spez}

    def _zusatz(self) -> dict:
        return {"stueckliste": self.bauteile.kauf}

    def beschreibung(self) -> str:
        s = self.spezifikation()
        return (f"{s['smd_bauteile']} SMD- und {s['tht_bauteile']} bedrahtete Bauteile je Platine, {s['verschiedene_bauteile']} verschiedene, "
                + ("beidseitig" if s["seiten"] == 2 else "einseitig") + " bestückt. Leiterplatte: " + self.platine.beschreibung())

    def _anfragedateien(self, z, bedarf, tmp) -> None:
        super()._anfragedateien(z, bedarf, tmp)
        B.excel_stueckliste(tmp / "Stueckliste.xlsx", bedarf, anfrage=False)
        z.write(tmp / "Stueckliste.xlsx", "Stueckliste.xlsx")
        aus = {r for p in self.bauteile.liste if p["aus"] for r in p["refs"]}
        text = io.StringIO()
        w = csv.writer(text, lineterminator="\r\n")
        w.writerow(["Designator", "Value", "Package", "Mid X (mm)", "Mid Y (mm)", "Rotation", "Layer"])
        for t in self.orte:
            if t["ref"] not in aus:
                w.writerow([t["ref"], t["wert"], t["gehaeuse"], t["x"], t["y"], t["winkel"], "bottom" if t["unten"] else "top"])
        z.writestr("Bestueckungskoordinaten.csv", text.getvalue().encode("utf-8-sig"))

    def _zustand(self) -> dict:
        offen = [p for p in self.bauteile.kauf if not p["mpn"]]
        return {"hinweise": ([] if self.platine.bestaetigt else ["Oberfläche und Lack im Reiter Leiterplatte prüfen"])
                + ([f"{len(offen)} Bauteile ohne Herstellernummer, bitte im Reiter Bauteile ergänzen"] if offen else [])}


# --- Server -----------------------------------------------------------------------------------------
VORGAENGE: dict[str, dict[str, Vorgang]] = {}
_server: ThreadingHTTPServer | None = None
TYPEN = {".zip": "application/zip", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


class Anfrage(BaseHTTPRequestHandler):
    server_version, sys_version = "Beschaffung", ""

    def log_message(self, *_):
        pass

    def _antwort(self, code: int, inhalt: bytes, typ: str, **kopf) -> None:
        self.send_response(code)
        for k, v in {"Content-Type": typ, "Content-Length": str(len(inhalt)), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Content-Security-Policy":
                     "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'none'; base-uri 'none'",
                     **kopf}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(inhalt)

    def _json(self, code: int, d: dict) -> None:
        self._antwort(code, json.dumps(d, ensure_ascii=False, default=str).encode(), "application/json; charset=utf-8")

    def _vorgang(self) -> tuple[Vorgang | dict | None, str]:
        # Host prüfen schützt vor umgebogenen Namen (DNS-Rebinding)
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_address[1]}":
            return None, ""
        teile = self.path.split("?")[0].split("/", 2)
        gruppe = VORGAENGE.get(teile[1]) if len(teile) == 3 else None
        if not gruppe or not teile[2]:
            return gruppe, ""
        art, _, was = teile[2].partition("/")
        return gruppe.get(art), unquote(was)

    def do_GET(self):
        v, was = self._vorgang()
        if not v:
            return self._antwort(404, "Seite nicht gefunden. Bitte in KiCad erneut senden.".encode(), "text/plain; charset=utf-8")
        if was == "":
            if not isinstance(v, dict):
                return self._json(404, {"fehler": "nicht gefunden"})
            reiter = json.dumps([[a, x.reiter] for a, x in v.items()], ensure_ascii=False)
            return self._antwort(200, SEITE.replace("/*REITER*/[]", reiter).encode(), "text/html; charset=utf-8")
        with v.sperre:
            try:
                if was == "daten":
                    return self._json(200, v.zustand())
                if was.startswith("datei/") and (p := v.datei(was[6:])) and p.is_file():
                    return self._antwort(200, p.read_bytes(), TYPEN[p.suffix], **{"Content-Disposition": f"attachment; filename*=UTF-8''{quote(p.name)}"})
            except (EingabeFehler, OSError) as e:
                return self._json(400, {"fehler": str(e)})
        self._json(404, {"fehler": "nicht gefunden"})

    def do_POST(self):
        v, was = self._vorgang()
        herkunft = self.headers.get("Origin")
        if not v or was not in ("abrufen", "preis", "aisler", "antrag", "anfrage") or herkunft != f"http://{self.headers.get('Host')}":
            return self._json(404, {"fehler": "nicht gefunden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 100_000:
                raise ValueError
            d = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(d, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"fehler": "ungültige Eingabe"})
        with v.sperre:
            try:
                erg = getattr(v, was)(d) or {}
                self._json(200, {**erg, "zustand": v.zustand()})
            except (EingabeFehler, AnbieterFehler) as e:
                self._json(400, {"fehler": str(e)})
            except PermissionError as e:
                self._json(400, {"fehler": f"Datei ist noch geöffnet, bitte schließen: {e.filename}"})
            except Exception as e:
                self._json(500, {"fehler": f"Unerwarteter Fehler ({type(e).__name__}): {e}"})


def starte(*vorgaenge: Vorgang) -> str:
    """Startet bei Bedarf den lokalen Server und gibt die Adresse zurück; je Vorgang ein Reiter."""
    sperre = threading.RLock()             # gemeinsam, weil die Bestückung die anderen Reiter liest
    for v in vorgaenge:
        v.sperre, v.gruppe = sperre, vorgaenge
    global _server
    if _server is None:
        _server = ThreadingHTTPServer(("127.0.0.1", 0), Anfrage)
        _server.daemon_threads = True
        threading.Thread(target=_server.serve_forever, daemon=True).start()
    kennung = secrets.token_urlsafe(24)
    VORGAENGE[kennung] = {v.art: v for v in vorgaenge}
    return f"http://127.0.0.1:{_server.server_address[1]}/{kennung}/"


SEITE = (Path(__file__).with_name("seite.html")).read_text(encoding="utf-8")
