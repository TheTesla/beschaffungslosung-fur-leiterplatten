"""Lokale Webseite mit dem Preisvergleich. Der Server ist nur vom eigenen Rechner aus erreichbar (127.0.0.1),
und jede Adresse enthält eine zufällige Kennung, damit fremde Webseiten nicht darauf zugreifen können."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import secrets
import shutil
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

import yaml

from . import cli, kicad
from .anbieter import AnbieterFehler
from .modell import EingabeFehler, euro, lade_yaml, pruefe_bedarf, pruefe_konfig
from .staffel import Matrix, berechne, excel_matrix

HEIM = Path(os.environ.get("BESCHAFFUNG_HOME") or Path.home() / ".beschaffung")
AUSWAHL = {"oberflaeche": {"hasl_bleifrei": "HASL bleifrei", "enig": "ENIG (chemisch Gold)", "osp": "OSP", "hasl_bleihaltig": "HASL bleihaltig"},
           "loetstopplack": {"gruen": "grün", "rot": "rot", "gelb": "gelb", "blau": "blau", "weiss": "weiß", "schwarz": "schwarz"},
           "tg": {"TG130": "130 °C", "TG150": "150 °C", "TG170": "170 °C"}}
BRAUCHT_ORT = ("pcbway", "jlcpcb")


def einstellungen(vorlage: Path) -> Path:
    """Legt beim ersten Start ~/.beschaffung/konfig.yaml an und lädt Zugangsdaten aus zugang.env."""
    HEIM.mkdir(parents=True, exist_ok=True)
    ziel = HEIM / "konfig.yaml"
    if not ziel.exists():
        shutil.copy(vorlage, ziel)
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
    """Eine Platine zum Zeitpunkt des Klicks. Greift danach nicht mehr auf KiCad zu."""

    def __init__(self, name: str, ordner: Path, spez: dict, hinweise: list[str], konfig_pfad: Path,
                 gerber: Path | None = None, aisler_projekt: str = ""):
        self.name, self.ordner, self.konfig_pfad, self.gerber = name, ordner, konfig_pfad, gerber
        self.konfig = pruefe_konfig(lade_yaml(konfig_pfad))
        self.spez, self.hinweise, self.projekt = dict(spez), list(hinweise), aisler_projekt
        l = self.konfig.get("lieferung") or {}
        self.plz, self.ort = str(l.get("plz") or ""), str(l.get("ort") or "")
        self.mengen = list(self.konfig.get("mengen") or [5, 10, 25, 50, 100])
        self.m: Matrix | None = None
        self.dateien: dict[str, Path] = {}
        self.sperre = threading.Lock()
        self.ordner.mkdir(parents=True, exist_ok=True)
        # frühere Bestätigung gilt nur für Angaben, die nicht in der Platine festgelegt sind
        self.merker = ordner / "ausfuehrung.yaml"
        alt = lade_yaml(self.merker) if self.merker.exists() else {}
        for k, w in (alt.get("auswahl") or {}).items():
            if k in AUSWAHL and w in AUSWAHL[k] and (k == "tg" or any(self._betrifft(h, k) for h in hinweise)):
                self.spez[k] = w
        if alt.get("mengen"):
            self.mengen = alt["mengen"]
        self.plz, self.ort = alt.get("plz") or self.plz, alt.get("ort") or self.ort
        self.bestaetigt = not hinweise or alt.get("hinweise") == self.hinweise

    @staticmethod
    def _betrifft(hinweis: str, feld: str) -> bool:
        return hinweis.startswith({"oberflaeche": "Oberfläche", "loetstopplack": "Farbe des Lötstopplacks"}.get(feld, "\0"))

    def bedarf(self) -> dict:
        l = self.konfig.get("lieferung") or {}
        return {"art": "leiterplatte", "titel": f"Leiterplatte {self.name}", "spezifikation": dict(self.spez),
                "lieferung": {"land_iso": l.get("land_iso") or "DE", "land_name": l.get("land_name") or "Germany",
                              "plz": self.plz or "00000", "ort": self.ort or "nicht angegeben"}}

    # --- Aktionen der Seite ---
    def abrufen(self, d: dict) -> None:
        for k, werte in AUSWAHL.items():
            if d.get(k) not in werte:
                raise EingabeFehler(f"Unbekannte Auswahl für {k}")
        try:
            mengen = sorted({int(t) for t in re.split(r"[,;\s]+", str(d.get("mengen", "")).strip()) if t})
        except ValueError:
            mengen = []
        if not mengen or mengen[0] < 1 or len(mengen) > 12:
            raise EingabeFehler("Bitte 1 bis 12 Stückzahlen angeben, z. B. 5, 10, 25")
        self.spez.update({k: d[k] for k in AUSWAHL})
        self.mengen, self.plz, self.ort = mengen, str(d.get("plz", "")).strip(), str(d.get("ort", "")).strip()
        self.bestaetigt = True
        self.merker.write_text(yaml.safe_dump({"hinweise": self.hinweise, "auswahl": {k: d[k] for k in AUSWAHL}, "mengen": mengen,
                                               "plz": self.plz, "ort": self.ort}, allow_unicode=True), encoding="utf-8")
        self.rechne()

    def rechne(self) -> None:
        self.konfig = pruefe_konfig(lade_yaml(self.konfig_pfad))
        konfig, anbieter = dict(self.konfig), dict(self.konfig.get("anbieter") or {})
        ohne_ort = {}
        if not (self.plz and self.ort):          # keine Platzhalteradresse nach außen geben
            for k in BRAUCHT_ORT:
                if (anbieter.get(k) or {}).get("aktiv"):
                    ohne_ort[anbieter.pop(k).get("name", k)] = "nicht abgefragt: PLZ und Ort fehlen"
        konfig["anbieter"] = anbieter
        aus = self.ordner / "ausgabe"
        aus.mkdir(parents=True, exist_ok=True)
        m = berechne(pruefe_bedarf(self.bedarf(), nur_technik=True), konfig, self.mengen, self.ordner / "angebote", aus, melde=lambda *_: None)
        for n, grund in ohne_ort.items():
            m.anbieter.append(n)
            m.fehler.update({(q, n): grund for q in self.mengen})
        self.m = m

    def _angebotsdatei(self, name: str) -> Path:
        ordner = self.ordner / "angebote"
        gleich = next((p for p in sorted(ordner.glob("*.yaml")) if lade_yaml(p).get("anbieter") == name), None)
        return gleich or ordner / ((re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "anbieter") + ".yaml")

    def preis(self, d: dict) -> None:
        name = str(d.get("anbieter", "")).strip()
        if not name:
            raise EingabeFehler("Bitte den Anbieter angeben")
        if any((a or {}).get("aktiv") and a.get("name", k) == name for k, a in (self.konfig.get("anbieter") or {}).items()):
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

    def datei(self, name: str) -> Path | None:
        if name == "Preistabelle.xlsx" and self.m:
            p = self.ordner / "ausgabe" / name
            excel_matrix(p, self.m)
            return p
        return self.dateien.get(name)

    def zustand(self) -> dict:
        k, m = self.konfig, self.m
        manuell = {a["name"]: a for a in k.get("manuelle_anbieter") or []}
        auto = {a.get("name", s) for s, a in (k.get("anbieter") or {}).items() if (a or {}).get("aktiv")}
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
        return {"name": self.name, "spez": self.spez, "auswahl": AUSWAHL, "hinweise": self.hinweise, "bestaetigt": self.bestaetigt,
                "mengen": self.mengen, "plz": self.plz, "ort": self.ort, "spalten": spalten, "zeilen": zeilen, "demo": bool(m and m.demo),
                "min_angebote": int(k["vergabe"]["min_angebote"]), "nur_eu": bool(k["vergabe"].get("nur_eu")), "aisler": bool(self.gerber),
                "konfig": str(self.konfig_pfad), "jahr": date.today().year,
                "kurse": f"{m.kurse.quelle}, {m.kurse.stand}" if m and m.kurse.stand != "-" else ""}


# --- Server -----------------------------------------------------------------------------------------
VORGAENGE: dict[str, Vorgang] = {}
_server: ThreadingHTTPServer | None = None
TYPEN = {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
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

    def _vorgang(self) -> tuple[Vorgang | None, str]:
        # Host prüfen schützt vor umgebogenen Namen (DNS-Rebinding)
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_address[1]}":
            return None, ""
        teile = self.path.split("?")[0].split("/", 2)
        return (VORGAENGE.get(teile[1]), unquote(teile[2])) if len(teile) == 3 else (None, "")

    def do_GET(self):
        v, was = self._vorgang()
        if not v:
            return self._antwort(404, "Seite nicht gefunden. Bitte in KiCad erneut senden.".encode(), "text/plain; charset=utf-8")
        if was == "":
            return self._antwort(200, SEITE.encode(), "text/html; charset=utf-8")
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
        if not v or was not in ("abrufen", "preis", "aisler", "antrag") or herkunft != f"http://{self.headers.get('Host')}":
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


def starte(v: Vorgang) -> str:
    """Startet bei Bedarf den lokalen Server und gibt die Adresse des Vorgangs zurück."""
    global _server
    if _server is None:
        _server = ThreadingHTTPServer(("127.0.0.1", 0), Anfrage)
        _server.daemon_threads = True
        threading.Thread(target=_server.serve_forever, daemon=True).start()
    kennung = secrets.token_urlsafe(24)
    VORGAENGE[kennung] = v
    return f"http://127.0.0.1:{_server.server_address[1]}/{kennung}/"


SEITE = (Path(__file__).with_name("seite.html")).read_text(encoding="utf-8")
