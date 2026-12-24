"""Einstandspreis, Eignung, Rangfolge und Einordnung in die Wertgrenzen."""
from __future__ import annotations

import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .modell import EU, Angebot, EingabeFehler, cent, dezimal, nur_eu

EZB = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"


@dataclass
class Kurse:
    werte: dict[str, Decimal]      # Fremdwährung je 1 EUR
    stand: str
    quelle: str


def ezb_auswerten(xml: bytes) -> Kurse:
    tag = next(e for e in ET.fromstring(xml).iter() if e.get("time"))
    return Kurse({"EUR": Decimal(1), **{e.get("currency"): Decimal(e.get("rate")) for e in tag}}, tag.get("time"), "EZB-Referenzkurs")


def lade_kurse(konfig: dict) -> Kurse:
    k = konfig.get("wechselkurse") or {}
    if k.get("quelle", "ezb") == "ezb":
        try:
            with urllib.request.urlopen(EZB, timeout=20) as r:
                return ezb_auswerten(r.read())
        except Exception as e:
            raise EingabeFehler(f"EZB-Kurse nicht abrufbar ({e}). In der Konfiguration wechselkurse/quelle: manuell "
                                "setzen und Kurs mit Stand eintragen") from None
    if not k.get("stand"):
        raise EingabeFehler("wechselkurse/stand fehlt (Datum der manuellen Kurse)")
    werte = {w: dezimal(v, f"Kurs {w}") for w, v in (k.get("je_euro") or {}).items()}
    if any(v == 0 for v in werte.values()):
        raise EingabeFehler("Wechselkurs darf nicht 0 sein")
    return Kurse({"EUR": Decimal(1), **werte}, str(k["stand"]), str(k.get("beleg", "manuell erfasst")))


@dataclass
class Zeile:
    angebot: Angebot
    kurs: Decimal = Decimal(1)
    ware: Decimal = Decimal(0)
    versand: Decimal = Decimal(0)
    zollsatz: Decimal = Decimal(0)
    zoll: Decimal = Decimal(0)
    neben: Decimal = Decimal(0)
    ust_satz: Decimal = Decimal(0)
    ust: Decimal = Decimal(0)
    netto: Decimal = Decimal(0)      # ohne Umsatzsteuer, maßgeblich für Wertgrenzen
    brutto: Decimal = Decimal(0)     # maßgeblich für den Vergleich
    ausschluss: list[str] = field(default_factory=list)
    punkte: Decimal | None = None
    rang: int | None = None


def rechne(a: Angebot, bedarf: dict, konfig: dict, kurse: Kurse, heute: date) -> Zeile:
    z, ab = Zeile(a), konfig["abgaben"]
    if a.waehrung not in kurse.werte:
        z.ausschluss.append(f"kein Wechselkurs für {a.waehrung}")
        return z
    z.kurs = kurse.werte[a.waehrung]
    z.ware, z.versand = cent(a.warenwert / z.kurs), cent((a.versand or Decimal(0)) / z.kurs)
    z.ust_satz = a.mwst_satz if a.mwst_satz is not None else dezimal(ab["ust_satz"])
    if a.land not in EU and not a.abgaben_inklusive:
        z.zollsatz = dezimal(ab["zollsatz"])
        z.zoll = cent((z.ware + z.versand) * z.zollsatz / 100)
        z.neben = cent(dezimal(ab["einfuhr_nebenkosten_eur"]))
    z.netto = z.ware + z.versand + z.zoll + z.neben
    # vereinfachend auch auf Nebenkosten; Einfuhrumsatzsteuer bzw. Erwerbsteuer belastet nicht vorsteuerabzugsberechtigte Stellen
    z.ust = cent(z.netto * z.ust_satz / 100)
    z.brutto = z.netto + z.ust

    if nur_eu(konfig, bedarf.get("art")):
        ausserhalb = [f"{n} {w}" for n, w in (("Lieferung aus", a.land), ("Fertigung in", a.fertigungsland)) if w and w not in EU]
        if ausserhalb:
            z.ausschluss.append("nicht aus der EU: " + ", ".join(ausserhalb))
        elif not a.fertigungsland and bedarf.get("art") != "bauteile":
            z.ausschluss.append("Fertigungsland nicht genannt")
    if a.warenwert == 0:
        z.ausschluss.append("kein Preis")
    if a.versand is None:
        z.ausschluss.append("Versandkosten nicht genannt")
    if a.menge < bedarf["menge"]:
        z.ausschluss.append(f"nur {a.menge} statt {bedarf['menge']} Stück")
    if a.gueltig_bis and a.gueltig_bis < heute:
        z.ausschluss.append(f"Bindefrist abgelaufen am {a.gueltig_bis:%d.%m.%Y}")
    if a.abweichungen:
        z.ausschluss.append("Abweichung von der Leistungsbeschreibung: " + "; ".join(a.abweichungen))
    if bedarf.get("max_liefertage"):
        if a.liefertage is None:
            z.ausschluss.append("Lieferzeit nicht genannt")
        elif a.liefertage > bedarf["max_liefertage"]:
            z.ausschluss.append(f"Lieferzeit {a.liefertage} statt höchstens {bedarf['max_liefertage']} Tage")
    return z


def werte(angebote: list[Angebot], bedarf: dict, konfig: dict, kurse: Kurse, heute: date) -> list[Zeile]:
    zeilen = [rechne(a, bedarf, konfig, kurse, heute) for a in angebote]
    gp, gl = dezimal(konfig["wertung"]["preis"]), dezimal(konfig["wertung"].get("lieferzeit", 0))
    if gl and not bedarf.get("max_liefertage"):
        for z in zeilen:
            if z.angebot.liefertage is None:
                z.ausschluss.append("Lieferzeit nicht genannt")
    # je Anbieter zählt nur das günstigste gültige Angebot
    bestes: dict[str, Zeile] = {}
    for z in sorted((z for z in zeilen if not z.ausschluss), key=lambda z: z.brutto):
        name = " ".join(z.angebot.anbieter.casefold().split())
        if name in bestes:
            z.ausschluss.append("weiteres Angebot desselben Anbieters")
        else:
            bestes[name] = z
    gueltig = list(bestes.values())
    if gueltig:
        p_min = min(z.brutto for z in gueltig)
        t_min = min((max(z.angebot.liefertage, 1) for z in gueltig), default=1) if gl else 1
        for z in gueltig:
            z.punkte = cent(gp * p_min / z.brutto + (gl * t_min / max(z.angebot.liefertage, 1) if gl else 0))
        gueltig.sort(key=lambda z: (-z.punkte, z.brutto))
        for z in gueltig:
            z.rang = 1 + sum((o.punkte, -o.brutto) > (z.punkte, -z.brutto) for o in gueltig)
    return sorted(zeilen, key=lambda z: (z.rang is None, z.rang or 0, z.brutto))


@dataclass
class Einordnung:
    wert: Decimal
    verfahren: str
    text: str
    zulaessig: bool    # darf auf Basis dieses Preisvergleichs beauftragt werden?


def ordne_ein(bedarf: dict, konfig: dict, sieger: Zeile | None) -> Einordnung:
    v = konfig["vergabe"]
    wert = max(bedarf["geschaetzter_auftragswert_netto"], sieger.netto if sieger else Decimal(0))
    direkt, eu = dezimal(v["direktauftrag_bis_netto"]), dezimal(v["eu_schwelle_netto"])
    if wert <= direkt:
        return Einordnung(wert, "Direktauftrag", f"Der Auftragswert liegt innerhalb der Wertgrenze für Direktaufträge "
                          f"({v['rechtsgrundlage']}). Der Preisvergleich dient dem Nachweis der Wirtschaftlichkeit.", True)
    if wert < eu:
        return Einordnung(wert, "Vergabeverfahren erforderlich", "Der Auftragswert überschreitet die Wertgrenze für "
                          "Direktaufträge. Dieser Preisvergleich ist nur Markterkundung und ersetzt kein "
                          "Vergabeverfahren. Bitte die Vergabestelle beteiligen.", False)
    return Einordnung(wert, "EU-weites Vergabeverfahren", "Der EU-Schwellenwert ist erreicht oder überschritten. Dieser "
                      "Preisvergleich ist nur Markterkundung. Bitte die Vergabestelle beteiligen.", False)
