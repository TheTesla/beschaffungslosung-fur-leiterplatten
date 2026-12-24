"""Bauteile: Stückliste, Preisabfrage bei Distributoren und Zusammenstellung je Distributor.

Gesucht wird nur nach exakter Herstellernummer (oder Bestellnummer). Ähnliche Teile werden nie automatisch eingesetzt.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import time
import urllib.parse
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from . import anbieter as A
from .anbieter import AnbieterFehler
from .modell import Angebot, cent, dezimal


# --- Stückliste -------------------------------------------------------------------------------------
def gruppiere(teile: list[dict], ergaenzt: dict[str, str] | None = None) -> list[dict]:
    """Fasst gleiche Bauteile zusammen. 'ergaenzt' ordnet Teilen ohne Herstellernummer (Wert|Gehäuse) eine zu; '-' = nicht beschaffen."""
    erg: dict[str, dict] = {}
    for t in teile:
        ort = f"{t['wert']}|{t['gehaeuse']}"
        nr = {k: v for k, v in (t.get("nr") or {}).items() if v}
        fest = bool(t.get("mpn") or nr)
        eintrag = "" if fest else str((ergaenzt or {}).get(ort) or "").strip()
        mpn = t.get("mpn") or eintrag.replace("–", "-")
        aus = mpn == "-"
        schluessel = f"{ort}|-" if aus else (mpn.casefold() or (json.dumps(nr, sort_keys=True) if nr else ort))
        p = erg.setdefault(schluessel, {"id": ort if not fest else schluessel, "refs": [], "wert": t["wert"], "gehaeuse": t["gehaeuse"],
                                        "mpn": "" if aus else mpn, "hersteller": t.get("hersteller", ""), "nr": nr, "fest": fest, "aus": aus})
        p["refs"].append(t["ref"])
    natuerlich = lambda r: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", r)]
    for p in erg.values():
        p["refs"].sort(key=natuerlich)
        p["je_platine"] = len(p["refs"])
    return sorted(erg.values(), key=lambda p: natuerlich(p["refs"][0]))


def pruefsumme(liste: list[dict]) -> str:
    inhalt = sorted([p["mpn"].casefold(), p["wert"], p["gehaeuse"], p["je_platine"], sorted((p.get("nr") or {}).items())] for p in liste)
    return hashlib.sha256(json.dumps(inhalt, ensure_ascii=False).encode()).hexdigest()[:12]


def bezeichnung(p: dict) -> str:
    return ", ".join(p["refs"][:3]) + (" …" if len(p["refs"]) > 3 else "")


def benoetigt(p: dict, bedarf: dict) -> int:
    reserve = dezimal(bedarf["spezifikation"].get("reserve_prozent", 0), "reserve_prozent")
    return math.ceil(p["je_platine"] * bedarf["menge"] * (1 + reserve / 100))


# --- Angebote der Distributoren ---------------------------------------------------------------------
@dataclass
class Treffer:
    nr: str
    mpn: str
    hersteller: str
    staffel: list                   # [(ab Stück, Einzelpreis netto)]
    waehrung: str
    bestand: int | None
    mindest: int = 1
    vielfaches: int = 1
    verpackung: str = ""


def kauf(t: Treffer, menge: int) -> tuple[int, Decimal, Decimal] | None:
    """Günstigste Kaufmenge: auch eine höhere Preisstufe kann insgesamt billiger sein."""
    moeglich = []
    for q in {menge, *[ab for ab, _ in t.staffel if ab > menge]}:
        q = math.ceil(max(q, t.mindest) / t.vielfaches) * t.vielfaches
        stufe = max(((ab, p) for ab, p in t.staffel if ab <= q), default=None)
        if stufe and stufe[1] > 0 and (t.bestand is None or q <= t.bestand):
            moeglich.append((cent(stufe[1] * q), q, stufe[1]))
    if not moeglich:
        return None
    summe, q, preis = min(moeglich)
    return q, preis, summe


def _gleich(a, b) -> bool:
    return str(a or "").strip().casefold() == str(b or "").strip().casefold()


def _ganz(w, ersatz):
    try:
        return max(int(Decimal(str(w))), 0)
    except ArithmeticError:
        return ersatz


def _formular(url: str, daten: dict, kopf: dict, post) -> str:
    text, _ = post(url, urllib.parse.urlencode(daten).encode(), {"Content-Type": "application/x-www-form-urlencoded", **kopf})
    token = A._json(text).get("access_token")
    if not token:
        raise AnbieterFehler("Anmeldung ohne Zugriffstoken beantwortet")
    return token


def digikey(gesucht: list[tuple[str, str]], ein: dict, melde, post, pause) -> None:
    kennung, geheim = A.umgebung("DIGIKEY_CLIENT_ID", "DIGIKEY_CLIENT_SECRET")
    basis = "https://api.digikey.com"
    token = _formular(f"{basis}/v1/oauth2/token", {"client_id": kennung, "client_secret": geheim, "grant_type": "client_credentials"}, {}, post)
    kopf = {"Authorization": f"Bearer {token}", "X-DIGIKEY-Client-Id": kennung, "X-DIGIKEY-Locale-Site": "DE",
            "X-DIGIKEY-Locale-Language": "en", "X-DIGIKEY-Locale-Currency": "EUR"}
    for i, (mpn, nr) in enumerate(gesucht):
        if i:
            pause(0.5)                                      # höchstens 120 Abfragen je Minute
        r = A._json(post(f"{basis}/products/v4/search/keyword", json.dumps({"Keywords": mpn or nr, "Limit": 50, "Offset": 0,
                    "FilterOptionsRequest": {"MarketPlaceFilter": "ExcludeMarketPlace"}}).encode(), kopf)[0])
        erg = {}
        for p in [*(r.get("ExactMatches") or []), *(r.get("Products") or [])]:
            for v in p.get("ProductVariations") or []:
                art = (v.get("PackageType") or {}).get("Name", "")
                passt = _gleich(p.get("ManufacturerProductNumber"), mpn) if mpn else _gleich(v.get("DigiKeyProductNumber"), nr)
                if not passt or "digi-reel" in art.casefold():       # Digi-Reel kostet eine zusätzliche Spulgebühr
                    continue
                bestand = v.get("QuantityAvailableforPackageType")
                erg[v["DigiKeyProductNumber"]] = Treffer(
                    v["DigiKeyProductNumber"], p["ManufacturerProductNumber"], (p.get("Manufacturer") or {}).get("Name", ""),
                    [(int(s["BreakQuantity"]), dezimal(s["UnitPrice"])) for s in v.get("StandardPricing") or []], "EUR",
                    _ganz(p.get("QuantityAvailable") if bestand is None else bestand, None), max(1, _ganz(v.get("MinimumOrderQuantity"), 1)), 1, art)
        melde((mpn, nr), list(erg.values()))


def tme(gesucht: list[tuple[str, str]], ein: dict, melde, post, pause) -> None:
    kennung, geheim = A.umgebung("TME_TOKEN", "TME_SECRET")
    basis = "https://api.tme.eu"
    token = _formular(f"{basis}/auth/token", {"grant_type": "client_credentials"},
                      {"Authorization": "Basic " + base64.b64encode(f"{kennung}:{geheim}".encode()).decode()}, post)

    def hole(pfad: str, *felder) -> list[dict]:
        text, _ = post(f"{basis}{pfad}?" + urllib.parse.urlencode([("country", "DE"), *felder]), None,
                       {"Authorization": f"Bearer {token}", "Accept-Language": "de"})
        return [e for e in A.feld(A._json(text), "data.elements") if isinstance(e, dict)]

    gesperrt = {"CANNOT_BE_ORDERED", "NOT_IN_OFFER", "PRODUCT_BLOCKED", "ONLY_FOR_SPECIAL_ORDER", "INVALID"}
    for art, index in (("mpns[]", 0), ("symbols[]", 1)):
        teil = [g for g in gesucht if bool(g[0]) == (index == 0)]
        for i in range(0, len(teil), 50):
            block = teil[i:i + 50]
            produkte = [p for p in hole("/products", *((art, g[index]) for g in block)) if not gesperrt & set(p.get("product_status") or [])]
            daten = {}
            for j in range(0, len(produkte), 50):
                pause(0.5)
                for d in hole("/products/data", *(("symbols[]", p["symbol"]) for p in produkte[j:j + 50]), ("scope[]", "prices"),
                              ("scope[]", "stock"), ("currency", "EUR")):
                    daten[d["symbol"]] = d
            for g in block:
                erg = []
                for p in produkte:
                    namen = p.get("manufacturer_symbols") or [] if index == 0 else [p["symbol"]]
                    d = daten.get(p["symbol"])
                    preise = (d or {}).get("prices") or {}
                    if any(_gleich(n, g[index]) for n in namen) and preise.get("elements"):
                        if preise.get("type") != "NET":
                            raise AnbieterFehler("TME: Preise sind nicht als Nettopreise gekennzeichnet")
                        erg.append(Treffer(p["symbol"], g[0] or (p.get("manufacturer_symbols") or [""])[0], (p.get("manufacturer") or {}).get("name", ""),
                                           [(int(s["amount"]), dezimal(s["price"])) for s in preise["elements"]], preise["currency"],
                                           _ganz(d.get("stock_quantity"), None), max(1, _ganz(p.get("minimal_amount"), 1)), max(1, _ganz(p.get("multiples"), 1))))
                melde(g, erg)


def farnell(gesucht: list[tuple[str, str]], ein: dict, melde, post, pause) -> None:
    [schluessel] = A.umgebung("FARNELL_API_KEY")
    laden = ein.get("laden", "de.farnell.com")
    for i, (mpn, nr) in enumerate(gesucht):
        if i:
            pause(0.6)
        felder = {"term": f"manuPartNum:{mpn}" if mpn else f"id:{nr}", "storeInfo.id": laden, "resultsSettings.offset": 0,
                  "resultsSettings.numberOfResults": 25, "resultsSettings.responseGroup": "large", "callInfo.responseDataFormat": "json",
                  "callInfo.apiKey": schluessel}
        try:
            text, _ = post("https://api.element14.com/catalog/products?" + urllib.parse.urlencode(felder), None, {})
        except AnbieterFehler as e:                         # der Schlüssel steht in der Adresse und darf nicht in Meldungen gelangen
            raise AnbieterFehler(str(e).replace(schluessel, "…")) from None
        antwort = next((w for w in A._json(text).values() if isinstance(w, dict)), {})
        erg = []
        for p in antwort.get("products") or []:
            if not (_gleich(p.get("translatedManufacturerPartNumber"), mpn) if mpn else _gleich(p.get("sku"), nr)):
                continue
            if (_ganz(p.get("packSize", 1), 1) or 1) > 1:     # unklar, ob der Preis je Packung oder je Stück gilt
                continue
            staffel = [(int(s["from"]), dezimal(s["cost"])) for s in p.get("prices") or []]
            erg.append(Treffer(p["sku"], p.get("translatedManufacturerPartNumber", ""), p.get("vendorName") or p.get("brandName") or "", staffel, "EUR",
                               _ganz((p.get("stock") or {}).get("level"), None), max(1, _ganz(p.get("translatedMinimumOrderQuality"), 1)),
                               max(1, _ganz(p.get("orderMultiples"), 1))))
        melde((mpn, nr), erg)


SUCHE = {"digikey": digikey, "tme": tme, "farnell": farnell}
_speicher: dict[tuple, tuple[float, str, list[Treffer]]] = {}     # Preise gelten für alle Stückzahlen, daher nur einmal abfragen
_fehler: dict[str, tuple[float, str]] = {}
GUELTIG, SPERRE = 900, 20                                    # Sekunden


def finde(schluessel: str, liste: list[dict], ein: dict, post, pause) -> dict[str, tuple[str, list[Treffer]]]:
    jetzt = time.monotonic()
    if schluessel in _fehler and jetzt - _fehler[schluessel][0] < SPERRE:
        raise AnbieterFehler(_fehler[schluessel][1])
    begriff = {p["id"]: (p["mpn"], "" if p["mpn"] else (p.get("nr") or {}).get(schluessel, "")) for p in liste}
    offen = [b for b in dict.fromkeys(begriff.values()) if any(b) and
             ((schluessel, b) not in _speicher or jetzt - _speicher[schluessel, b][0] > GUELTIG)]
    if offen:
        def melde(b, treffer):
            _speicher[schluessel, b] = (time.monotonic(), A.jetzt(), treffer)
        try:
            SUCHE[schluessel](offen, ein, melde, post, pause)
        except AnbieterFehler as e:
            _fehler[schluessel] = (time.monotonic(), str(e))
            raise
    return {i: _speicher[schluessel, b][1:] if (schluessel, b) in _speicher else ("", []) for i, b in begriff.items()}


def versand(ein: dict, ware: Decimal) -> Decimal | None:
    """versand: {ab Warenwert: Kosten}, z. B. {0: 8.95, 100: 0}. Ohne passende Stufe unbekannt."""
    stufen = [(dezimal(k), v) for k, v in (ein.get("versand") or {}).items() if v is not None]
    passend = max(((k, v) for k, v in stufen if k <= ware), default=None)
    return dezimal(passend[1], "versand") if passend else None


def angebot(schluessel: str, bedarf: dict, ein: dict, speichern, post=A.http_post, pause=time.sleep) -> Angebot:
    liste, name = bedarf["stueckliste"], ein.get("name", schluessel)
    gefunden = finde(schluessel, liste, ein, post, pause)
    positionen, ohne_nr, fehlt, knapp, waehrungen = [], [], [], [], set()
    for p in liste:
        stand, treffer = gefunden[p["id"]]
        bedarf_n = benoetigt(p, bedarf)
        moeglich = [(k[2], k[0], k[1], t) for t in treffer if (k := kauf(t, bedarf_n))]
        z = {"id": p["id"], "refs": p["refs"], "mpn": p["mpn"], "benoetigt": bedarf_n, "abgerufen": stand}
        if moeglich:
            summe, stueck, einzel, t = min(moeglich, key=lambda k: k[0])
            waehrungen.add(t.waehrung)
            z.update(nr=t.nr, hersteller=t.hersteller, stueck=stueck, einzelpreis=einzel, summe=summe, bestand=t.bestand, verpackung=t.verpackung)
        else:
            grund, ziel = (("Bestand reicht nicht", knapp) if treffer else ("nicht im Sortiment", fehlt) if p["mpn"] or (p.get("nr") or {}).get(schluessel)
                           else ("Herstellernummer fehlt", ohne_nr))
            ziel.append(bezeichnung(p))
            z["grund"] = grund
        positionen.append(z)
    beleg = speichern("antwort", {"distributor": name, "positionen": positionen, "treffer": {i: [asdict(t) for t in ts] for i, (_, ts) in gefunden.items()}})
    if not waehrungen:
        raise AnbieterFehler("Herstellernummern fehlen" if len(ohne_nr) == len(liste) else "keine Position lieferbar")
    if len(waehrungen) > 1:
        raise AnbieterFehler("Preise in unterschiedlichen Währungen")
    ware = sum(z["summe"] for z in positionen if "summe" in z)
    kosten = versand(ein, ware)
    kurz = lambda n: "; ".join(n[:4]) + (f" und {len(n) - 4} weitere" if len(n) > 4 else "")
    abweichungen = [f"{t}: {kurz(n)}" for t, n in (("Herstellernummer fehlt", ohne_nr), ("nicht im Sortiment", fehlt), ("Bestand reicht nicht", knapp)) if n]
    hinweise = ["Online-Preise, kein bindendes Angebot"]
    if kosten is None:
        hinweise.append("Versandkosten in konfig.yaml unter distributoren eintragen")
    elif kosten:
        hinweise.append(f"Versand laut Konfiguration: {kosten} {next(iter(waehrungen))}")
    return Angebot(name, ein.get("land", ""), waehrungen.pop(), ware, kosten, bedarf["menge"], ein.get("liefertage"), f"api:{schluessel}", A.jetzt(),
                   abweichungen=abweichungen, hinweise=hinweise, beleg=beleg, fertigungsland="", abgaben_inklusive=bool(ein.get("abgaben_inklusive")),
                   positionen=positionen)


# --- Bestückung -------------------------------------------------------------------------------------
def pcbway_bestueckung(bedarf: dict, ein: dict, speichern, post=A.http_post) -> Angebot:
    s, l = bedarf["spezifikation"], bedarf["lieferung"]
    if s["umfang"] != "beistellung":
        raise AnbieterFehler("Schnittstelle nennt nur die Bestückungskosten; Komplettpreis bitte anfragen")
    [schluessel] = A.umgebung("PCBWAY_API_KEY")
    a = {"Country": l["land_name"], "CountryCode": l["land_iso"], "City": l["ort"], "Postalcode": str(l["plz"]), "ShipType": ein.get("versandart", 1),
         "FlexibleOption": "Kitted or Consigned", "BoardType": "Single pieces", "AssemblySide": "Both sides" if s["seiten"] == 2 else
         "Bottom side" if s.get("nur_unterseite") else "Top side", "Qty": bedarf["menge"], "UniqueParts": s["verschiedene_bauteile"],
         "SMTParts": s["smd_bauteile"], "HoleParts": s["tht_bauteile"]}
    speichern("anfrage", a)
    text, _ = post("https://api-partner.pcbway.com/api/SMT/SMTQuotation", json.dumps(a).encode(), {"api-key": schluessel})
    return A.pcbway_antwort(text, speichern("antwort", text), bedarf, ein, bedarf["menge"])


# --- Dateien ----------------------------------------------------------------------------------------
def excel_stueckliste(pfad: Path, bedarf: dict, anfrage: bool = True) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    from .ausgabe import _sicher
    wb = Workbook()
    ws = wb.active
    ws.title = "Stückliste"
    ws["A1"] = _sicher(f"{bedarf['titel']}: Bedarf für {bedarf['menge']} Platinen")
    kopf = ["Pos.", "Referenzen", "Wert", "Gehäuse", "Hersteller", "Herstellernummer", "Je Platine", "Bedarf"]
    if anfrage:
        kopf += ["Angebotene Artikelnr.", "Einzelpreis netto EUR", "Gesamt netto EUR", "Lieferzeit (Tage)"]
    for c, t in enumerate(kopf, 1):
        ws.cell(3, c, t)
    for r, p in enumerate(bedarf["stueckliste"], 4):
        for c, w in enumerate([r - 3, ", ".join(p["refs"]), p["wert"], p["gehaeuse"], p.get("hersteller", ""), p["mpn"], p["je_platine"], benoetigt(p, bedarf)], 1):
            ws.cell(r, c, _sicher(w) if isinstance(w, str) else w)
        if anfrage:
            ws.cell(r, 11, f'=IF(J{r}="","",ROUND(H{r}*J{r},2))')
    for reihe in ws.iter_rows():
        for f in reihe:
            f.font = Font(name="Arial", size=14 if f.row == 1 else 10, bold=f.row <= 3, color="FFFFFF" if f.row == 3 else None)
            f.alignment = Alignment(vertical="top", wrap_text=f.column == 2 or f.row == 3)
            if f.row == 3 and f.column <= len(kopf):
                f.fill = PatternFill("solid", fgColor="1F3A5F")
    ws["A1"].alignment = Alignment(wrap_text=False)
    for c, b in enumerate([6, 32, 18, 30, 22, 26, 10, 10, 22, 14, 14, 12][:len(kopf)], 1):
        ws.column_dimensions[get_column_letter(c)].width = b
    ws.freeze_panes = "A4"
    ws.page_setup.orientation, ws.page_setup.fitToHeight = "landscape", 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    wb.save(pfad)
