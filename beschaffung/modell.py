"""Datenmodell und Prüfung der Eingabedateien. Geldbeträge sind immer Decimal."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

import yaml

EU = set("AT BE BG CY CZ DE DK EE ES FI FR GR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())


class EingabeFehler(Exception):
    """Fehler, den die Anwenderin oder der Anwender beheben kann."""


def dezimal(wert: Any, name: str = "Wert") -> Decimal:
    if isinstance(wert, bool) or wert is None:
        raise EingabeFehler(f"{name}: Zahl fehlt")
    try:
        d = Decimal(str(wert).strip())
    except InvalidOperation:
        raise EingabeFehler(f"{name}: '{wert}' ist keine Zahl (Dezimalpunkt verwenden, z. B. 1234.50)") from None
    if not d.is_finite() or d < 0:
        raise EingabeFehler(f"{name}: '{wert}' ist nicht zulässig")
    return d


def cent(d: Decimal) -> Decimal:
    return d.quantize(Decimal("0.01"), ROUND_HALF_UP)


def euro(d: Decimal) -> str:
    return f"{cent(d):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def datum(wert: Any, name: str) -> date | None:
    if wert in (None, ""):
        return None
    if isinstance(wert, date):
        return wert
    try:
        return date.fromisoformat(str(wert))
    except ValueError:
        raise EingabeFehler(f"{name}: Datum bitte als JJJJ-MM-TT") from None


def lade_yaml(pfad: Path) -> dict:
    try:
        daten = yaml.safe_load(Path(pfad).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise EingabeFehler(f"Datei nicht gefunden: {pfad}") from None
    except yaml.YAMLError as e:
        raise EingabeFehler(f"{pfad}: kein gültiges YAML: {e}") from None
    if not isinstance(daten, dict):
        raise EingabeFehler(f"{pfad}: Inhalt fehlt oder hat das falsche Format")
    return daten


def pflicht(d: dict, felder: str, wo: str) -> None:
    fehlt = [f for f in felder.split() if d.get(f) in (None, "")]
    if fehlt:
        raise EingabeFehler(f"{wo}: Pflichtangaben fehlen: {', '.join(fehlt)}")


LAENDER = {"DE": "Deutschland", "AT": "Österreich", "CH": "Schweiz"}


@dataclass
class Angebot:
    anbieter: str
    land: str                       # Land, aus dem geliefert wird (ISO, z. B. DE, CN)
    waehrung: str
    warenwert: Decimal              # netto, Gesamtmenge
    versand: Decimal | None         # netto; None = nicht genannt
    menge: int
    liefertage: int | None          # Fertigung + Versand, Kalendertage
    quelle: str                     # api:<name> | datei:<pfad>
    abgerufen: str
    angebotsnummer: str = ""
    gueltig_bis: date | None = None
    bindend: bool = False
    abweichungen: list[str] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)
    beleg: str = ""
    beleg_sha256: str = ""
    demo: bool = False
    fertigungsland: str = ""        # ISO, leer = nicht angegeben
    mwst_satz: Decimal | None = None  # nur falls abweichend vom Regelsatz


def pruefe_bedarf(b: dict, nur_technik: bool = False) -> dict:
    """nur_technik: für die Preistabelle genügen Spezifikation und Lieferort."""
    if nur_technik:
        b = {"vorgangsnummer": "Preistabelle", "titel": "Leiterplatte", "begruendung": "-", "geschaetzter_auftragswert_netto": 0,
             "menge": 1, **{k: v for k, v in b.items() if v not in (None, "")}}
    pflicht(b, "vorgangsnummer titel begruendung menge geschaetzter_auftragswert_netto spezifikation lieferung", "Bedarf")
    if not isinstance(b["menge"], int) or isinstance(b["menge"], bool) or b["menge"] < 1:
        raise EingabeFehler("Bedarf: menge muss eine ganze Zahl ab 1 sein")
    if any(z in str(b["vorgangsnummer"]) for z in "/\\") or str(b["vorgangsnummer"]).startswith("."):
        raise EingabeFehler("Bedarf: vorgangsnummer darf keinen Schrägstrich enthalten und nicht mit Punkt beginnen")
    b["geschaetzter_auftragswert_netto"] = dezimal(b["geschaetzter_auftragswert_netto"], "geschaetzter_auftragswert_netto")
    if not isinstance(b["spezifikation"], dict) or not isinstance(b["lieferung"], dict):
        raise EingabeFehler("Bedarf: spezifikation und lieferung müssen Abschnitte mit Unterpunkten sein")
    pflicht(b["lieferung"], "ort plz land_iso land_name", "Bedarf/lieferung")
    if b.get("art") == "leiterplatte":
        pflicht(b["spezifikation"], "lagen laenge_mm breite_mm dicke_mm oberflaeche kupfer_oz loetstopplack "
                "bestueckungsdruck min_bahn_abstand_mil min_bohrung_mm", "Bedarf/spezifikation (Leiterplatte)")
    return b


def pruefe_konfig(k: dict) -> dict:
    pflicht(k, "dienststelle vergabe abgaben wertung", "Konfiguration")
    pflicht(k["vergabe"], "direktauftrag_bis_netto rechtsgrundlage eu_schwelle_netto min_angebote", "Konfiguration/vergabe")
    pflicht(k["abgaben"], "ust_satz zollsatz einfuhr_nebenkosten_eur", "Konfiguration/abgaben")
    if dezimal(k["wertung"].get("preis", 0), "wertung/preis") + dezimal(k["wertung"].get("lieferzeit", 0), "wertung/lieferzeit") != 100:
        raise EingabeFehler("Konfiguration/wertung: preis und lieferzeit müssen zusammen 100 ergeben")
    return k
