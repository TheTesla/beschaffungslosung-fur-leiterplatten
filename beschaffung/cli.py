"""Befehle: vergleich, antrag, anfragen, mcp-werkzeuge."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from . import anbieter as A
from . import bauteile as B
from .ausgabe import DEMO, excel, spezifikation, word
from .modell import LAENDER, EingabeFehler, euro, lade_yaml, pruefe_bedarf, pruefe_konfig, quellen
from .staffel import berechne, excel_matrix, text_matrix
from .wertung import lade_kurse, ordne_ein, werte


def sammle(bedarf: dict, konfig: dict, ordner: Path, ziel: Path, matrix: bool = False, melde=print):
    """Fragt alle aktiven Anbieter ab. Ein Ausfall stoppt die übrigen nicht."""
    angebote, fehler = [], {}
    roh = ziel / "rohdaten"
    art = bedarf.get("art")
    for schluessel, ein in quellen(konfig, art)[0].items():
        name = ein.get("name", schluessel)
        summe: dict[str, str] = {}

        def speichern(art: str, inhalt: Any, schluessel=schluessel) -> str:
            roh.mkdir(parents=True, exist_ok=True)
            text = inhalt if isinstance(inhalt, str) else json.dumps(inhalt, ensure_ascii=False, indent=2, default=str)
            p = roh / f"{schluessel}_{bedarf['menge']}_{art}.json"
            p.write_text(text, encoding="utf-8")
            summe[art] = hashlib.sha256(p.read_bytes()).hexdigest()
            return f"rohdaten/{p.name}"

        try:
            if art not in ("leiterplatte", "bauteile", "bestueckung"):
                raise A.AnbieterFehler("Schnittstelle nur für Leiterplatten")
            if art == "bauteile":
                funktion = lambda b, e, sp, k=schluessel: B.angebot(k, b, e, sp)
            else:
                funktion = A.mcp if ein.get("typ") == "mcp" else (A.API if art == "leiterplatte" else {"pcbway": B.pcbway_bestueckung}).get(schluessel)
            if funktion is None:
                raise A.AnbieterFehler("unbekannter Anbieter; für MCP-Dienste typ: mcp setzen")
            a = funktion(bedarf, ein, speichern)
            a.beleg_sha256 = summe.get("antwort", "")
            angebote.append(a)
            melde(f"  ✓ {name}")
        except (A.AnbieterFehler, EingabeFehler) as e:
            fehler[name] = str(e)
            melde(f"  ✗ {name}: {e}")
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            fehler[name] = f"unerwartetes Antwortformat ({type(e).__name__}: {e})"
            melde(f"  ✗ {name}: {fehler[name]}")
    for p in sorted(ordner.glob("*.yaml")) if ordner.is_dir() else []:
        try:
            angebote.append(A.aus_datei(p, bedarf["menge"], matrix, bedarf["spezifikation"]))
        except A.AnbieterFehler as e:
            name, grund = str(e).split(": ", 1)
            fehler[name] = grund
            melde(f"  … {e}")
            continue
        melde(f"  ✓ {angebote[-1].anbieter} (aus {p.name})")
    return angebote, fehler


def lauf(args, mit_antrag: bool) -> int:
    bedarf, konfig = pruefe_bedarf(lade_yaml(args.bedarf)), pruefe_konfig(lade_yaml(args.konfig))
    ziel = Path(args.ausgabe) / str(bedarf["vorgangsnummer"])
    ziel.mkdir(parents=True, exist_ok=True)
    antrag = ziel / "Beschaffungsantrag.docx"
    antrag.unlink(missing_ok=True)   # kein veralteter Antrag neben neuem Vergleich
    print("Angebote einholen")
    angebote, fehler = sammle(bedarf, konfig, Path(args.angebote or Path(args.bedarf).parent / "angebote"), ziel)
    kurse = lade_kurse(konfig)
    zeilen = werte(angebote, bedarf, konfig, kurse, date.today())
    gueltig = [z for z in zeilen if z.rang]
    demo = any(a.demo for a in angebote)
    sieger = gueltig[0] if gueltig else None
    einordnung = ordne_ein(bedarf, konfig, sieger)
    excel(ziel / "Preisvergleich.xlsx", bedarf, konfig, kurse, zeilen, fehler, demo)
    (ziel / "protokoll.json").write_text(json.dumps({
        "erstellt": A.jetzt(), "demo": demo, "bedarf": bedarf, "konfiguration": konfig, "kurse": asdict(kurse),
        "angebote": [asdict(z) for z in zeilen], "ohne_angebot": fehler, "einordnung": asdict(einordnung),
        "begruendung_weniger_angebote": getattr(args, "begruendung_weniger", "")}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    print("\nErgebnis (brutto, frei Haus)")
    for z in zeilen:
        print(f"  {z.rang or '–':>2}  {z.angebot.anbieter:<28} {euro(z.brutto):>14}  " + ("; ".join(z.ausschluss)))
    print(f"\nVerfahren: {einordnung.verfahren}. {einordnung.text}")
    if demo:
        print(DEMO)
    print(f"Preisvergleich: {ziel / 'Preisvergleich.xlsx'}")
    soll = int(konfig["vergabe"]["min_angebote"])
    zu_wenig = len(gueltig) < soll
    if zu_wenig:
        print(f"ACHTUNG: nur {len(gueltig)} von mindestens {soll} gültigen Angeboten.")
    if not mit_antrag:
        return 2 if zu_wenig else 0
    if not sieger:
        print("Kein Antrag erzeugt: kein gültiges Angebot.")
        return 2
    if zu_wenig and not args.begruendung_weniger.strip():
        print('Kein Antrag erzeugt. Weitere Angebote einholen oder --begruendung-weniger "..." angeben.')
        return 2
    word(antrag, bedarf, konfig, kurse, zeilen, fehler, einordnung, demo, args.begruendung_weniger.strip())
    print(f"Beschaffungsantrag: {antrag}")
    return 0


BOGEN = """# Preis im Kalkulator oder aus dem Angebot übernehmen: {url}
anbieter: {name}
land: {land}                    # Land, aus dem geliefert wird
fertigungsland:             # z. B. DE; manche EU-Anbieter lassen in Asien fertigen
waehrung: EUR
warenwert_netto:            # Gesamtpreis aller Stücke, netto, Dezimalpunkt; leer = noch offen
versand_netto:              # 0 = versandkostenfrei
menge: {menge}
staffel: {{}}                 # optional mehrere Mengen, Gesamtpreise netto: {{5: 30.00, 10: 42.50}}
liefertage:                 # Kalendertage, Fertigung und Versand
eingegangen_am:             # JJJJ-MM-TT
angebotsnummer:
gueltig_bis:                # JJJJ-MM-TT
bindend: false              # true bei verbindlichem Angebot
abweichungen: []            # jeder Eintrag schließt das Angebot aus
beleg:                      # PDF oder Bildschirmfoto im selben Ordner
"""


def anfragetext(bedarf: dict, konfig: dict, frist: str) -> str:
    l, art = bedarf["lieferung"], bedarf.get("art")
    was = {"bauteile": [f"Bauteile für {bedarf['menge']} Platinen nach beiliegender Stückliste (Stueckliste.xlsx).",
                        "Bitte tragen Sie die Einzelpreise in die Stückliste ein. Angefragt sind die genannten Herstellernummern;",
                        "gleichwertige Alternativen kennzeichnen Sie bitte als solche."],
           "bestueckung": [f"Menge: {bedarf['menge']} Stück", "Fertigungsdaten, Stückliste und Bestückungskoordinaten liegen bei."]}.get(
               art, [f"Menge: {bedarf['menge']} Stück"])
    spez = [] if art == "bauteile" else [f"{n}: {w}" for n, w in spezifikation(bedarf)]
    return "\n".join([
        f"Betreff: Angebotsanfrage {bedarf['vorgangsnummer']}: {bedarf['titel']}", "", "Sehr geehrte Damen und Herren,", "",
        f"wir bitten um Ihr verbindliches Angebot bis {frist}.", "", *was, *spez,
        f"Lieferort: {l['plz']} {l['ort']}, {LAENDER.get(l['land_iso'], l['land_name'])}",
        *([f"Lieferzeit: höchstens {bedarf['max_liefertage']} Kalendertage"] if bedarf.get("max_liefertage") else []), "",
        "Bitte geben Sie an:", "- Gesamtpreis netto und Umsatzsteuersatz", "- Versandkosten", "- Lieferzeit einschließlich Versand",
        "- Bindefrist des Angebots", "- Abweichungen von den genannten Anforderungen",
        "- Land, aus dem geliefert wird" + ("" if art == "bauteile" else ", und Fertigungsland"), "",
        "Mit freundlichen Grüßen", str(bedarf.get("ansprechperson") or "[Name]"), str(konfig["dienststelle"].get("name", ""))]) + "\n"


def anfragen(args) -> int:
    """Schreibt gleichlautende Anfragetexte für Anbieter ohne Schnittstelle. Versendet nichts."""
    bedarf, konfig = pruefe_bedarf(lade_yaml(args.bedarf)), pruefe_konfig(lade_yaml(args.konfig))
    ziel = Path(args.ausgabe) / str(bedarf["vorgangsnummer"])
    ziel.mkdir(parents=True, exist_ok=True)
    p = ziel / "Angebotsanfrage.txt"
    p.write_text(anfragetext(bedarf, konfig, args.frist), encoding="utf-8")
    if bedarf.get("stueckliste"):
        B.excel_stueckliste(ziel / "Stueckliste.xlsx", bedarf)
    print(f"Anfragetext (bitte unverändert an alle Anbieter senden): {p}")
    ordner = Path(args.angebote or args.bedarf.parent / "angebote")
    ordner.mkdir(parents=True, exist_ok=True)
    for a in quellen(konfig, bedarf.get("art"))[1]:
        bogen = ordner / (re.sub(r"[^a-z0-9]+", "-", a["name"].lower()).strip("-") + ".yaml")
        if bogen.exists():
            print(f"  vorhanden, nicht überschrieben: {bogen}")
            continue
        bogen.write_text(BOGEN.format(name=json.dumps(a["name"], ensure_ascii=False), land=a.get("land", ""), url=a.get("url", ""),
                                      menge=bedarf["menge"]), encoding="utf-8")
        print(f"  Erfassungsbogen: {bogen}   Kalkulator: {a.get('url', '')}")
    return 0


def staffel(args) -> int:
    bedarf, konfig = pruefe_bedarf(lade_yaml(args.bedarf), nur_technik=True), pruefe_konfig(lade_yaml(args.konfig))
    try:
        mengen = sorted({int(m) for m in args.mengen.split(",")})
    except ValueError:
        raise EingabeFehler("--mengen bitte als Liste ganzer Zahlen, z. B. 5,10,25") from None
    ziel = Path(args.ausgabe) / str(bedarf["vorgangsnummer"])
    ziel.mkdir(parents=True, exist_ok=True)
    m = berechne(bedarf, konfig, mengen, Path(args.angebote or args.bedarf.parent / "angebote"), ziel)
    print(text_matrix(m))
    excel_matrix(ziel / "Preistabelle.xlsx", m)
    print(f"\nPreistabelle: {ziel / 'Preistabelle.xlsx'}")
    return 0


def mcp_werkzeuge(args) -> int:
    token = A.umgebung(args.token_umgebung)[0] if args.token_umgebung else ""
    print(json.dumps(A.McpSitzung(args.url, token=token).werkzeuge(), ensure_ascii=False, indent=2, default=str))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="beschaffung", description="Angebote einholen, vergleichen, Beschaffungsantrag erzeugen. Löst keine Bestellung aus.")
    sub = p.add_subparsers(dest="befehl", required=True)
    for name, hilfe in (("vergleich", "Angebote einholen und Preisvergleich erstellen"),
                        ("antrag", "wie vergleich, zusätzlich Beschaffungsantrag"), ("anfragen", "Anfragetext für Anbieter ohne API"),
                        ("staffel", "Stückpreise als Tabelle: Stückzahl × Anbieter")):
        s = sub.add_parser(name, help=hilfe)
        s.add_argument("bedarf", type=Path)
        s.add_argument("--konfig", type=Path, default=Path("konfig.yaml"))
        s.add_argument("--ausgabe", default="ausgabe")
        if name == "anfragen":
            s.add_argument("--frist", required=True, help="Angebotsfrist, z. B. 15.01.2027")
        if name == "staffel":
            s.add_argument("--mengen", default="5,10,25,50,100", help="Stückzahlen, durch Komma getrennt")
        s.add_argument("--angebote", help="Ordner mit erfassten Angeboten (Standard: angebote/ neben der Bedarfsdatei)")
        if name == "antrag":
            s.add_argument("--begruendung-weniger", default="", help="Begründung, falls weniger als die Mindestzahl vorliegt")
    s = sub.add_parser("mcp-werkzeuge", help="Werkzeuge eines MCP-Preisdienstes anzeigen (z. B. LeitOn)")
    s.add_argument("url")
    s.add_argument("--token-umgebung", default="", help="Name der Umgebungsvariable mit dem Zugriffstoken")
    args = p.parse_args(argv)
    try:
        if args.befehl in ("vergleich", "antrag"):
            return lauf(args, args.befehl == "antrag")
        return {"anfragen": anfragen, "staffel": staffel, "mcp-werkzeuge": mcp_werkzeuge}[args.befehl](args)
    except (EingabeFehler, A.AnbieterFehler) as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 1
