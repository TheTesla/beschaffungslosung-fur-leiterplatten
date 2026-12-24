"""Angebotsquellen. Alle Funktionen fragen nur Preise ab; Bestell-Endpunkte sind bewusst nicht enthalten.

Zugangsdaten kommen ausschließlich aus Umgebungsvariablen und gelangen nie in Protokolle.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from .modell import Angebot, EingabeFehler, datum, dezimal, lade_yaml, pflicht


class AnbieterFehler(Exception):
    """Anbieter konnte kein verwertbares Angebot liefern."""


def jetzt() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def http_post(url: str, body: bytes | None, kopf: dict, timeout: float = 45) -> tuple[str, dict]:
    if not url.startswith("https://"):
        raise AnbieterFehler("Nur HTTPS-Adressen sind zulässig")
    req = urllib.request.Request(url, data=body, method="GET" if body is None else "POST", headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "beschaffung/1.0", **kopf})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace"), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        raise AnbieterFehler(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AnbieterFehler(f"keine Verbindung: {getattr(e, 'reason', e)}") from None


def _json(text: str) -> Any:
    try:
        return json.loads(text, parse_float=Decimal)
    except ValueError:
        raise AnbieterFehler("Antwort ist kein gültiges JSON") from None


def umgebung(*namen: str) -> list[str]:
    fehlt = [n for n in namen if not os.environ.get(n)]
    if fehlt:
        raise AnbieterFehler(f"Zugangsdaten fehlen (Umgebungsvariable {', '.join(fehlt)})")
    return [os.environ[n] for n in namen]


def feld(daten: Any, pfad: str) -> Any:
    """Liest z. B. 'preise.0.betrag' aus verschachtelten Daten."""
    for teil in pfad.split("."):
        try:
            daten = daten[int(teil)] if isinstance(daten, list) else daten[teil]
        except (KeyError, IndexError, ValueError, TypeError):
            raise AnbieterFehler(f"Feld '{pfad}' fehlt in der Antwort; Feldzuordnung in der Konfiguration prüfen "
                                 "(Rohantwort ist gespeichert)") from None
    return daten


def _tage(wert: Any) -> int | None:
    zahlen = re.findall(r"\d+", str(wert or ""))
    return max(map(int, zahlen)) if zahlen else None


Speichern = Callable[[str, Any], str]


# --- PCBWay -----------------------------------------------------------------------------------------
PCBWAY_MENGEN = [5, 10, 15, 20, 25, 30, 40, 50, 75, 100, 125, 150, 200, 250, 300, 350, 400, 450, 500, 600, 700, 800,
                 900, 1000, 1500, 2000, 2500, 3000, 3500, 4000, 4500, 5000, 5500, 6000, 6500, 7000, 7500, 8000,
                 9000, 10000]
PCBWAY_OBERFLAECHE = {"hasl_bleifrei": "HASL lead free", "hasl_bleihaltig": "HASL with lead",
                      "enig": "Immersion gold", "osp": "OSP"}
FARBEN = {"gruen": "Green", "rot": "Red", "gelb": "Yellow", "blau": "Blue", "weiss": "White", "schwarz": "Black"}


def _uebersetze(tabelle: dict, wert: str, name: str) -> str:
    if wert not in tabelle:
        raise AnbieterFehler(f"{name} '{wert}' wird nicht unterstützt (möglich: {', '.join(tabelle)})")
    return tabelle[wert]


def pcbway_anfrage(bedarf: dict, ein: dict) -> dict:
    s, l = bedarf["spezifikation"], bedarf["lieferung"]
    menge = next((q for q in PCBWAY_MENGEN if q >= bedarf["menge"]), None)
    if menge is None:
        raise AnbieterFehler("Menge über 10.000 Stück: bitte individuell anfragen")
    if s["lagen"] not in (1, 2, 4, 6, 8, 10, 12, 14):
        raise AnbieterFehler(f"{s['lagen']} Lagen werden nicht unterstützt")
    mil = f"{s['min_bahn_abstand_mil']}/{s['min_bahn_abstand_mil']}mil"
    if mil not in ("3/3mil", "4/4mil", "5/5mil", "6/6mil", "8/8mil"):
        raise AnbieterFehler("min_bahn_abstand_mil muss 3, 4, 5, 6 oder 8 sein")
    a = {"Country": l["land_name"], "CountryCode": l["land_iso"], "City": l["ort"], "Postalcode": str(l["plz"]),
         "ShipType": ein.get("versandart", 1), "BoardType": "Single PCB", "DesignInPanel": 1,
         "Length": float(s["laenge_mm"]), "Width": float(s["breite_mm"]), "Qty": menge, "Layers": s["lagen"],
         "Material": "FR-4", "FR4Tg": s.get("tg", "TG150"), "Thickness": float(s["dicke_mm"]),
         "MinTrackSpacing": mil, "MinHoleSize": float(s["min_bohrung_mm"]),
         "SolderMask": _uebersetze(FARBEN, s["loetstopplack"], "Lötstopplack"),
         "Silkscreen": _uebersetze(FARBEN, s["bestueckungsdruck"], "Bestückungsdruck"), "SilkSides": 0,
         "Goldfingers": "No", "SurfaceFinish": _uebersetze(PCBWAY_OBERFLAECHE, s["oberflaeche"], "Oberfläche"),
         "ViaProcess": "Tenting vias", "FinishedCopper": f"{s['kupfer_oz']} oz Cu", "RemoveProductNo": "No"}
    if s["lagen"] >= 4:
        a["InsideThickness"] = str(s.get("kupfer_innen_oz", 1))
    a.update(ein.get("zusatzfelder") or {})
    return a


def pcbway(bedarf: dict, ein: dict, speichern: Speichern, post=http_post) -> Angebot:
    [schluessel] = umgebung("PCBWAY_API_KEY")
    a = pcbway_anfrage(bedarf, ein)
    speichern("anfrage", a)
    text, _ = post("https://api-partner.pcbway.com/api/Pcb/PcbQuotation", json.dumps(a).encode(), {"api-key": schluessel})
    return pcbway_antwort(text, speichern("antwort", text), bedarf, ein, a["Qty"])


def pcbway_antwort(text: str, beleg: str, bedarf: dict, ein: dict, menge: int) -> Angebot:
    r = _json(text)
    if str(r.get("Status", "")).lower() != "ok":
        raise AnbieterFehler(f"{r.get('ErrorText') or 'Anfrage abgelehnt'}")
    versand = r.get("Shipping") or {}
    vtage = _tage(versand.get("ShipDays"))
    optionen = [(dezimal(p["Price"]), int(p["BuildDays"])) for p in r.get("priceList") or [] if p.get("Price")]
    if not optionen:
        raise AnbieterFehler("PCBWay hat keinen Preis geliefert")
    frist = bedarf.get("max_liefertage")
    passend = [o for o in optionen if frist and vtage is not None and o[1] + vtage <= frist]
    # günstigste Variante, die die Frist hält; hält keine die Frist, die schnellste
    preis, bau = min(passend) if passend else (min(optionen) if not frist else min(optionen, key=lambda o: o[1]))
    hinweise = ["Online-Preisauskunft, kein bindendes Angebot"]
    if menge != bedarf["menge"]:
        hinweise.append(f"Staffelmenge {menge} statt {bedarf['menge']} Stück")
    if versand.get("IsRas"):
        hinweise.append("Zuschlag für abgelegene Zustellgebiete möglich")
    return Angebot("PCBWay", ein.get("land", "CN"), ein.get("waehrung", "USD"), preis,
                   dezimal(versand["ShipCost"]) if versand.get("ShipCost") is not None else None,
                   menge, None if vtage is None else bau + vtage, "api:pcbway", jetzt(), hinweise=hinweise, beleg=beleg,
                   fertigungsland=ein.get("fertigungsland", "CN"))


# --- JLCPCB -----------------------------------------------------------------------------------------
JLC_PFAD = "/overseas/openapi/pcb/calculate"


def jlc_signatur(geheim: str, pfad: str, ts: str, nonce: str, body: str) -> str:
    return base64.b64encode(hmac.new(geheim.encode(), f"POST\n{pfad}\n{ts}\n{nonce}\n{body}\n".encode(),
                                     hashlib.sha256).digest()).decode()


def jlcpcb(bedarf: dict, ein: dict, speichern: Speichern, post=http_post) -> Angebot:
    app, zugang, geheim = umgebung("JLCPCB_APP_ID", "JLCPCB_ACCESS_KEY", "JLCPCB_SECRET_KEY")
    s, l = bedarf["spezifikation"], bedarf["lieferung"]
    codes = ein.get("codes") or {}
    try:
        farbe, oberfl = codes["loetstopplack"][s["loetstopplack"]], codes["oberflaeche"][s["oberflaeche"]]
        auftragsart = codes["orderType"]
    except (KeyError, TypeError):
        raise AnbieterFehler("Zahlencodes für orderType, Lötstopplack oder Oberfläche fehlen in der Konfiguration "
                             "(anbieter/jlcpcb/codes); Werte stehen in der API-Dokumentation im JLCPCB-Portal") from None
    anfrage = {"orderType": auftragsart, "pcbParam": {
        "layer": s["lagen"], "width": float(s["breite_mm"]), "length": float(s["laenge_mm"]), "qty": bedarf["menge"],
        "thickness": float(s["dicke_mm"]), "pcbColor": farbe, "surfaceFinish": oberfl,
        "copperWeight": float(s["kupfer_oz"]), **(ein.get("zusatzfelder") or {})},
        "country": l["land_iso"], "postCode": str(l["plz"]), "city": l["ort"]}
    if ein.get("versandart"):
        anfrage["shippingMethod"] = ein["versandart"]
    speichern("anfrage", anfrage)
    body = json.dumps(anfrage, separators=(",", ":"), ensure_ascii=False)
    ts, nonce = str(int(time.time())), secrets.token_hex(16)
    kopf = {"Authorization": f'JOP appid="{app}",accesskey="{zugang}",nonce="{nonce}",timestamp="{ts}",'
                             f'signature="{jlc_signatur(geheim, JLC_PFAD, ts, nonce, body)}"'}
    text, _ = post("https://open.jlcpcb.com" + JLC_PFAD, body.encode(), kopf)
    beleg = speichern("antwort", text)
    r = _json(text)
    if r.get("code") != 200:
        raise AnbieterFehler(f"{r.get('message') or 'Anfrage abgelehnt'}")
    return _aus_feldern("JLCPCB", "api:jlcpcb", r.get("data"), bedarf, ein, beleg)


def _aus_feldern(name: str, quelle: str, daten: Any, bedarf: dict, ein: dict, beleg: str) -> Angebot:
    """Preis nur aus ausdrücklich konfigurierten Feldern lesen, nie raten."""
    f = ein.get("felder") or {}
    if not f.get("warenwert"):
        raise AnbieterFehler("Antwort erhalten, aber felder/warenwert ist nicht konfiguriert. Rohantwort ansehen und "
                             "Preisfeld (netto!) eintragen")
    for k in ("land", "waehrung"):
        if not ein.get(k):
            raise AnbieterFehler(f"Konfiguration: {k} fehlt")
    versand = dezimal(feld(daten, f["versand"]), "Versand") if f.get("versand") else (
        dezimal(ein["versand_fest"], "versand_fest") if ein.get("versand_fest") is not None else None)
    tage = _tage(feld(daten, f["liefertage"])) if f.get("liefertage") else None
    if tage is not None:
        tage += int(ein.get("versandtage", 0))
    menge = int(feld(daten, f["menge"])) if f.get("menge") else bedarf["menge"]
    return Angebot(name, ein["land"], ein["waehrung"], dezimal(feld(daten, f["warenwert"]), "Warenwert"), versand,
                   menge, tage, quelle, jetzt(), hinweise=["Online-Preisauskunft, kein bindendes Angebot"], beleg=beleg,
                   fertigungsland=ein.get("fertigungsland", ""))


# --- MCP (z. B. LeitOn) -----------------------------------------------------------------------------
class McpSitzung:
    """Schlanker MCP-Client (Streamable HTTP)."""

    def __init__(self, url: str, post=http_post, token: str = ""):
        self.url, self.post, self.nr = url, post, 0
        self.kopf = {"Authorization": f"Bearer {token}"} if token else {}
        self.version = self._ruf("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "beschaffung", "version": "1.0"}})["protocolVersion"]
        self.kopf["MCP-Protocol-Version"] = self.version
        self._sende({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _sende(self, nachricht: dict) -> str:
        text, kopf = self.post(self.url, json.dumps(nachricht).encode(),
                               {"Accept": "application/json, text/event-stream", **self.kopf})
        if kopf.get("mcp-session-id"):
            self.kopf["Mcp-Session-Id"] = kopf["mcp-session-id"]
        return text

    def _ruf(self, methode: str, parameter: dict) -> dict:
        self.nr += 1
        text = self._sende({"jsonrpc": "2.0", "id": self.nr, "method": methode, "params": parameter})
        nachrichten = []
        if text.lstrip().startswith("{"):
            nachrichten = [_json(text)]
        else:
            for block in re.split(r"\r?\n\r?\n", text):
                teile = [z[5:].lstrip() for z in block.splitlines() if z.startswith("data:")]
                if any(teile):
                    nachrichten.append(_json("\n".join(teile)))
        for n in nachrichten:
            if n.get("id") == self.nr:
                if "error" in n:
                    raise AnbieterFehler(f"MCP: {n['error'].get('message')}")
                return n["result"]
        raise AnbieterFehler("MCP: keine passende Antwort")

    def werkzeuge(self) -> list[dict]:
        return self._ruf("tools/list", {}).get("tools", [])

    def aufruf(self, name: str, argumente: dict) -> dict:
        return self._ruf("tools/call", {"name": name, "arguments": argumente})


def _einsetzen(vorlage: Any, werte: dict) -> Any:
    """Ersetzt '{laenge_mm}' durch den Wert aus dem Bedarf; der Datentyp bleibt erhalten."""
    if isinstance(vorlage, dict):
        return {k: _einsetzen(v, werte) for k, v in vorlage.items()}
    if isinstance(vorlage, list):
        return [_einsetzen(v, werte) for v in vorlage]
    if isinstance(vorlage, str) and (m := re.fullmatch(r"\{(\w+)\}", vorlage)):
        if m[1] not in werte:
            raise AnbieterFehler(f"Platzhalter {vorlage} ist im Bedarf nicht vorhanden")
        return werte[m[1]]
    return vorlage


def mcp(bedarf: dict, ein: dict, speichern: Speichern, post=http_post) -> Angebot:
    name = ein.get("name", "MCP-Anbieter")
    if not ein.get("werkzeug"):
        raise AnbieterFehler("werkzeug und argumente sind nicht konfiguriert; Schema mit dem Befehl 'mcp-werkzeuge' anzeigen")
    werte = {"menge": bedarf["menge"], **bedarf["lieferung"], **bedarf["spezifikation"]}
    argumente = _einsetzen(ein.get("argumente") or {}, werte)
    speichern("anfrage", {"werkzeug": ein["werkzeug"], "argumente": argumente})
    token = umgebung(ein["token_umgebung"])[0] if ein.get("token_umgebung") else ""
    r = McpSitzung(ein["url"], post, token).aufruf(ein["werkzeug"], argumente)
    beleg = speichern("antwort", r)
    if r.get("isError"):
        raise AnbieterFehler(f"{name}: " + " ".join(c.get("text", "") for c in r.get("content", []))[:300])
    daten = r.get("structuredContent")
    if daten is None:
        daten = _json(next((c["text"] for c in r.get("content", []) if c.get("type") == "text"), ""))
    return _aus_feldern(name, f"mcp:{ein['url']}", daten, bedarf, ein, beleg)


# --- Angebote per E-Mail, PDF oder Webshop ----------------------------------------------------------
def aus_datei(pfad: Path, menge: int | None = None, exakt: bool = False, spez: dict | None = None) -> Angebot:
    """Liest ein erfasstes Angebot. Bei 'staffel' (Stückzahl: Gesamtpreis netto) wird die passende Stufe gewählt:
    genau die Menge, sonst die nächstgrößere, sonst die größte. exakt=True lässt nur die genaue Menge zu."""
    d = lade_yaml(pfad)
    staffel = {int(k): v for k, v in (d.get("staffel") or {}).items() if v not in (None, "")}
    if staffel and menge is not None:
        stufe = menge if menge in staffel else min((m for m in staffel if m > menge), default=max(staffel))
        d["menge"], d["warenwert_netto"] = stufe, staffel[stufe]
    if exakt and d.get("warenwert_netto") is not None and d.get("menge") != menge:
        raise AnbieterFehler(f"{d.get('anbieter')}: kein Preis für {menge} Stück")
    if d.get("anbieter") and d.get("warenwert_netto") is None:
        raise AnbieterFehler(f"{d['anbieter']}: Preis noch nicht eingetragen ({pfad.name})")
    pflicht(d, "anbieter land waehrung warenwert_netto menge", str(pfad))
    alt = d.get("fuer_spezifikation")
    if alt and spez:             # Platine oder Ausführung seit der Preiserfassung geändert
        if anders := sorted(k for k in alt.keys() | spez.keys() if alt.get(k) != spez.get(k)):
            d["abweichungen"] = [*(d.get("abweichungen") or []), "Preis wurde für andere Ausführung erfasst (" + ", ".join(anders) + ")"]
    beleg, summe = "", ""
    if d.get("beleg"):
        p = (pfad.parent / d["beleg"]).resolve()
        if not p.is_file():
            raise EingabeFehler(f"{pfad}: Beleg nicht gefunden: {d['beleg']}")
        beleg, summe = str(d["beleg"]), hashlib.sha256(p.read_bytes()).hexdigest()
    return Angebot(
        str(d["anbieter"]), str(d["land"]).upper(), str(d["waehrung"]).upper(), dezimal(d["warenwert_netto"], "warenwert_netto"),
        None if d.get("versand_netto") is None else dezimal(d["versand_netto"], "versand_netto"), int(d["menge"]),
        None if d.get("liefertage") is None else int(d["liefertage"]), f"datei:{pfad.name}",
        str(d.get("eingegangen_am") or ""), str(d.get("angebotsnummer") or ""), datum(d.get("gueltig_bis"), "gueltig_bis"),
        bool(d.get("bindend", False)), list(d.get("abweichungen") or []), list(d.get("hinweise") or []), beleg, summe,
        bool(d.get("demo", False)), str(d.get("fertigungsland") or "").upper(), None if d.get("mwst_satz") is None else dezimal(d["mwst_satz"], "mwst_satz"))


# --- LeitOn -----------------------------------------------------------------------------------------
LEITON_WERTE = {
    "db:360": {"hasl_bleifrei": "finish-hal-pb-free", "enig": "finish-enig"},
    "db:370": {"gruen": "solder-mask-color-green", "schwarz": "solder-mask-color-black", "weiss": "solder-mask-color-white",
               "rot": "solder-mask-color-red", "blau": "solder-mask-color-blue"},
    "db:385": {"weiss": "legend-print-white", "schwarz": "legend-print-black"}}


def _leiton_felder(antwort: dict) -> dict[str, dict]:
    return {f["id"]: f for f in antwort.get("visibleFields") or []}


def _groesste(optionen: list[dict], grenze: float, name: str) -> Any:
    """Gröbste angebotene Klasse, die noch ausreicht."""
    passend = [o["value"] for o in optionen if o["value"] <= grenze and not o.get("disabled")]
    if not passend:
        raise AnbieterFehler(f"{name} zu fein für den Online-Kalkulator, bitte individuell anfragen")
    return max(passend)


def leiton(bedarf: dict, ein: dict, speichern: Speichern, post=http_post) -> Angebot:
    """Preis aus dem LeitOn-Prototypenkalkulator (MCP). Feldkennungen und Optionen stammen aus dem Kalkulator selbst;
    es wird nur gesendet, was dort angeboten wird, und anschließend geprüft, ob alles unverändert übernommen wurde."""
    s, m = bedarf["spezifikation"], McpSitzung(ein.get("url", "https://mcp.leiton.de/mcp"), post)

    def ruf(werkzeug: str, **argumente) -> dict:
        r = m.aufruf(werkzeug, argumente)
        d = r.get("structuredContent")
        if r.get("isError") or d is None:
            raise AnbieterFehler((" ".join(c.get("text", "") for c in r.get("content", []))[:300] or "keine Daten"))
        return d

    sitzung = ruf("start_calculator_session")["session"]["sessionId"]
    pruefe = lambda w: ruf("inspect_calculator_capabilities", sessionId=sitzung, values=json.dumps(w))
    masse = [math.ceil(float(s["laenge_mm"])), math.ceil(float(s["breite_mm"]))]
    w = {"frontend:1": "Preisanfrage", "db:301": s["lagen"], "db:104": bedarf["menge"], "BoardDimensions": masse}
    f = _leiton_felder(pruefe(w))
    if s["lagen"] not in [o["value"] for o in f["db:301"]["options"]]:
        raise AnbieterFehler(f"{s['lagen']} Lagen nicht im Online-Kalkulator")
    hinweise = ["Online-Preisauskunft, kein bindendes Angebot"]

    dicken = {o["value"]: int(t[1]) for o in f["combinedBaseMaterial"]["options"]
              if (t := re.fullmatch(r"base-material-fr4_false_(\d+)", o["value"]))}
    soll = float(s["dicke_mm"]) * 1000
    material = min(dicken, key=lambda k: abs(dicken[k] - soll), default=None)
    if material is None or abs(dicken[material] - soll) > 50:
        raise AnbieterFehler(f"FR-4 mit {s['dicke_mm']} mm nicht im Online-Kalkulator")
    w["combinedBaseMaterial"] = material
    if dicken[material] != soll:
        hinweise.append(f"Dicke {dicken[material] / 1000:g} mm statt {s['dicke_mm']} mm".replace(".", ","))
    if masse != [float(s["laenge_mm"]), float(s["breite_mm"])]:
        hinweise.append(f"mit aufgerundeten Maßen {masse[0]} × {masse[1]} mm gerechnet")

    w["db:351"] = 35 * s["kupfer_oz"]
    w["db:408"] = int(re.sub(r"\D", "", str(s.get("tg", "TG150"))))
    for feldnr, schluessel, name in (("db:360", "oberflaeche", "Oberfläche"), ("db:370", "loetstopplack", "Lötstopplack")):
        w[feldnr] = _uebersetze(LEITON_WERTE[feldnr], s[schluessel], name)
    w["db:386"] = "side-top-and-bottom"
    struktur = s["min_bahn_abstand_mil"] * 25.4 + 0.5       # 6 mil gelten als 150 µm, 5 mil als 125 µm, 4 mil als 100 µm
    w["db:353"] = _groesste(f["db:353"]["options"], struktur, "Leiterbahn/Abstand")
    w["db:392"] = _groesste(f["db:392"]["options"], float(s["min_bohrung_mm"]) * 1000 + 0.5, "Bohrung")
    if s["lagen"] > 2:
        w["db:352"] = 35 * s.get("kupfer_innen_oz", 1)
        if "db:354" in f:
            w["db:354"] = _groesste(f["db:354"]["options"], struktur, "Innenlagenstruktur")

    # Fertigungszeiten hängen von der Ausführung ab: Optionen für die vollständige Ausführung lesen
    f = _leiton_felder(pruefe(w))
    if "db:385" in f:
        w["db:385"] = _uebersetze(LEITON_WERTE["db:385"], s["bestueckungsdruck"], "Bestückungsdruck")
    transport = int(ein.get("versandtage", 3))
    kalender = lambda t: math.ceil(t * 7 / 5) + transport   # Arbeitstage in Kalendertage, ohne Feiertage
    tage = [o["value"] for o in f["db:102"]["options"] if not o.get("disabled")]
    frist = bedarf.get("max_liefertage")
    w["db:102"] = max([t for t in tage if not frist or kalender(t) <= frist], default=min(tage))

    speichern("anfrage", w)
    d = ruf("calculate_price_from_calculator_values", sessionId=sitzung, values=json.dumps(w))
    d.pop("session", None)                                   # Sitzungskennung nicht protokollieren
    beleg = speichern("antwort", d)
    if d.get("status") != "priced" or not d.get("priceInfo"):
        gruende = "; ".join(re.sub("<[^>]+>", "", str(x.get("text"))) for x in d.get("messages") or [])
        raise AnbieterFehler(f"kein Online-Preis ({gruende or d.get('status')})")
    f = _leiton_felder(d)
    anders = [k for k, v in w.items() if k not in f or f[k].get("value") != v]
    if anders:
        namen = [re.sub("<[^>]+>", "", f.get(k, {}).get("label", k)) for k in anders]
        raise AnbieterFehler("LeitOn hat Vorgaben nicht übernommen: " + ", ".join(namen))
    p = d["priceInfo"]
    netto = p["priceTotalNet"]
    menge = int(p["orderUnitQuantity"])
    if p.get("orderUnitKind") != "SinglePCB" or menge != bedarf["menge"]:
        raise AnbieterFehler("Preis bezieht sich nicht auf die angefragte Stückzahl")
    hinweise.append(f"{w['db:102']} Arbeitstage Fertigung")
    if ein.get("versand_fest") is not None:
        hinweise.append("Versand laut Konfiguration, nicht im Onlinepreis enthalten")
    return Angebot(ein.get("name", "LeitOn"), ein.get("land", "DE"), netto["currency"], dezimal(netto["amount"]),
                   None if ein.get("versand_fest") is None else dezimal(ein["versand_fest"], "versand_fest"), menge,
                   kalender(w["db:102"]), "mcp:leiton", jetzt(), hinweise=hinweise, beleg=beleg, fertigungsland=ein.get("fertigungsland", ""))


API = {"pcbway": pcbway, "jlcpcb": jlcpcb, "leiton": leiton}
