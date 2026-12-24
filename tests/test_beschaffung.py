import json
import urllib.error
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from beschaffung import anbieter as A
from beschaffung.cli import main
from beschaffung.modell import Angebot, EingabeFehler, dezimal, lade_yaml, pruefe_bedarf, pruefe_konfig
from beschaffung.wertung import Kurse, ezb_auswerten, ordne_ein, werte

W = Path(__file__).parent.parent
KURSE = Kurse({"EUR": D(1), "USD": D("1.25")}, "2026-12-23", "Test")


@pytest.fixture
def bedarf():
    return pruefe_bedarf(lade_yaml(W / "beispiel/bedarf.yaml"))


@pytest.fixture
def konfig():
    k = pruefe_konfig(lade_yaml(W / "beispiel/konfig.yaml"))
    k["vergabe"]["nur_eu"] = False
    return k


def ang(name="X", ware="100", versand="10", **k):
    return Angebot(name, k.pop("land", "DE"), k.pop("waehrung", "EUR"), D(ware), None if versand is None else D(versand),
                   k.pop("menge", 50), k.pop("liefertage", 10), "test", "", **k)


def rechne(bedarf, konfig, *a):
    return werte(list(a), bedarf, konfig, KURSE, date(2026, 12, 24))


def test_einstandspreis_drittland(bedarf, konfig):
    konfig["abgaben"]["zollsatz"] = 5
    [z] = rechne(bedarf, konfig, ang(land="CN", waehrung="USD", ware="100", versand="25"))
    assert (z.ware, z.versand, z.zoll, z.neben, z.netto, z.ust, z.brutto) == tuple(map(D, "80 20 5 20 125 23.75 148.75".split()))


def test_eu_ohne_zoll(bedarf, konfig):
    [z] = rechne(bedarf, konfig, ang(land="NL"))
    assert z.netto == 110 and z.brutto == D("130.90")


@pytest.mark.parametrize("a,grund", [
    (dict(versand=None), "Versandkosten"), (dict(menge=49), "49 statt 50"), (dict(liefertage=22), "Lieferzeit 22"),
    (dict(liefertage=None), "Lieferzeit nicht"), (dict(abweichungen=["2 Lagen"]), "Abweichung"),
    (dict(gueltig_bis=date(2026, 12, 23)), "Bindefrist"), (dict(waehrung="CHF"), "Wechselkurs"), (dict(ware="0"), "kein Preis")])
def test_ausschluss(bedarf, konfig, a, grund):
    [z] = rechne(bedarf, konfig, ang(**a))
    assert z.rang is None and grund in "; ".join(z.ausschluss)


@pytest.mark.parametrize("land,fertigung,ok", [("DE", "HU", True), ("DE", "CN", False), ("CN", "CN", False), ("DE", "", False)])
def test_nur_eu(bedarf, konfig, land, fertigung, ok):
    konfig["vergabe"]["nur_eu"] = True
    [z] = rechne(bedarf, konfig, ang(land=land, fertigungsland=fertigung))
    assert (z.rang == 1) is ok


def test_erfassungsboegen(tmp_path, capsys):
    basis = [str(W / "beispiel/bedarf.yaml"), "--konfig", str(tmp_path / "k.yaml"), "--ausgabe", str(tmp_path), "--angebote", str(tmp_path / "a")]
    (tmp_path / "k.yaml").write_text((W / "konfig.yaml").read_text().replace("quelle: ezb", "quelle: manuell\n  stand: 2026-01-01").replace("aktiv: true", "aktiv: false"))
    assert main(["anfragen", *basis, "--frist", "x"]) == 0
    p = tmp_path / "a/aisler.yaml"
    p.write_text(p.read_text().replace("warenwert_netto: ", "warenwert_netto: 5 "))
    assert main(["anfragen", *basis, "--frist", "x"]) == 0 and "warenwert_netto: 5" in p.read_text()
    assert main(["vergleich", *basis]) == 2 and "Eurocircuits: Preis noch nicht" in capsys.readouterr().out


def test_doppelter_anbieter_zaehlt_einmal(bedarf, konfig):
    z = rechne(bedarf, konfig, ang("Alpha", "100"), ang(" alpha ", "90"), ang("Beta", "95"))
    assert [(x.rang, x.angebot.warenwert) for x in z] == [(1, 90), (2, 95), (None, 100)]


def test_lieferzeit_gewichtet_und_gleichstand(bedarf, konfig):
    konfig["wertung"] = {"preis": 50, "lieferzeit": 50}
    z = rechne(bedarf, konfig, ang("A", "100", "0", liefertage=20), ang("B", "125", "0", liefertage=5))
    assert [(x.angebot.anbieter, x.punkte) for x in z] == [("B", D(90)), ("A", D("62.5"))]
    assert [x.rang for x in rechne(bedarf, konfig, ang("A"), ang("B"))] == [1, 1]


@pytest.mark.parametrize("wert,zulaessig,verfahren", [("50000", True, "Direkt"), ("50000.01", False, "Vergabe"), ("140000", False, "EU")])
def test_wertgrenzen(bedarf, konfig, wert, zulaessig, verfahren):
    bedarf["geschaetzter_auftragswert_netto"] = D(wert)
    e = ordne_ein(bedarf, konfig, None)
    assert e.zulaessig is zulaessig and e.verfahren.startswith(verfahren)


def test_pcbway(bedarf, monkeypatch):
    monkeypatch.setenv("PCBWAY_API_KEY", "GEHEIM")
    bedarf["menge"], gespeichert = 45, {}

    def post(url, body, kopf):
        b = json.loads(body)
        assert kopf["api-key"] == "GEHEIM" and url.endswith("/api/Pcb/PcbQuotation")
        assert (b["Qty"], b["Layers"], b["SurfaceFinish"], b["SolderMask"]) == (50, 4, "Immersion gold", "Green")
        return json.dumps({"Status": "ok", "Shipping": {"ShipCost": 30.1, "ShipDays": "3-5"}, "priceList": [
            {"BuildDays": 20, "Price": 50}, {"BuildDays": 8, "Price": 70.35}, {"BuildDays": 3, "Price": 120}]}), {}

    def speichern(art, inhalt):
        gespeichert[art] = str(inhalt)
        return art
    a = A.pcbway(bedarf, {}, speichern, post)
    assert (a.warenwert, a.versand, a.menge, a.liefertage) == (D("70.35"), D("30.1"), 50, 13)
    assert "GEHEIM" not in str(gespeichert)
    with pytest.raises(A.AnbieterFehler, match="falsch"):
        A.pcbway(bedarf, {}, speichern, lambda *x: ('{"Status":"error","ErrorText":"falsch"}', {}))


def test_jlc_signatur_referenzwert():
    # Referenzwert aus der JLCPCB-Dokumentation, übernommen aus github.com/shanedertrain/jlcpcb-openapi-py
    assert A.jlc_signatur("z0BWlikshimuyiwBsH1i2qwnzMb3j3kA", "/order/v1/createOrder", "1625208260",
                          "IZHEJYNIHYZIE8S0LLC0VWTPJVRRTO50",
                          '{"goodsId":100,"quantity":52,"createdTime":"2024-03-21 10:03:20"}') == "sygwKhKBkLwHVv0c7D+a/A7JTEJjGH/kLugFKh16918="


def test_jlcpcb_raet_keinen_preis(bedarf, monkeypatch):
    for n in ("APP_ID", "ACCESS_KEY", "SECRET_KEY"):
        monkeypatch.setenv("JLCPCB_" + n, "x")
    ein = {"land": "CN", "waehrung": "USD", "codes": {"orderType": 1, "loetstopplack": {"gruen": 7}, "oberflaeche": {"enig": 9}}}
    post = lambda *x: ('{"code":200,"data":{"p":{"preis":12.5},"v":3}}', {})
    with pytest.raises(A.AnbieterFehler, match="nicht konfiguriert"):
        A.jlcpcb(bedarf, ein, lambda *x: "", post)
    ein["felder"] = {"warenwert": "p.preis", "versand": "v"}
    a = A.jlcpcb(bedarf, ein, lambda *x: "", post)
    assert (a.warenwert, a.versand) == (D("12.5"), 3)


def test_mcp_sse(bedarf):
    def post(url, body, kopf):
        n = json.loads(body)
        if n["method"] == "initialize":
            return json.dumps({"jsonrpc": "2.0", "id": n["id"], "result": {"protocolVersion": "2025-06-18"}}), {"mcp-session-id": "S"}
        assert kopf["Mcp-Session-Id"] == "S"
        if "id" not in n:
            return "", {}
        assert n["params"]["arguments"] == {"len": 100, "q": 50}
        r = {"content": [{"type": "text", "text": '{"total": 99.9, "days": "8"}'}]}
        return "event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": n["id"], "result": r}) + "\n\n", {}
    ein = dict(name="M", url="https://x/mcp", werkzeug="preis", argumente={"len": "{laenge_mm}", "q": "{menge}"}, land="DE",
               waehrung="EUR", felder={"warenwert": "total", "liefertage": "days"}, versandtage=2, versand_fest=5)
    a = A.mcp(bedarf, ein, lambda *x: "", post)
    assert (a.warenwert, a.versand, a.liefertage) == (D("99.9"), 5, 10)


def test_ezb():
    k = ezb_auswerten(b'<E xmlns="u"><Cube><Cube time="2026-12-23"><Cube currency="USD" rate="1.1"/></Cube></Cube></E>')
    assert k.werte["USD"] == D("1.1") and k.stand == "2026-12-23"


@pytest.mark.parametrize("w", ["1.234,50", "-1", "NaN", None, True])
def test_dezimal_lehnt_ab(w):
    with pytest.raises(EingabeFehler):
        dezimal(w)


def test_antrag_nur_mit_drei_oder_begruendung(tmp_path):
    ordner = tmp_path / "angebote"
    ordner.mkdir()
    for n in "ab":
        (ordner / f"{n}.yaml").write_text((W / f"beispiel/angebote/{n}.yaml").read_text())
    args = ["antrag", str(W / "beispiel/bedarf.yaml"), "--konfig", str(W / "beispiel/konfig.yaml"),
            "--ausgabe", str(tmp_path / "o"), "--angebote", str(ordner)]
    antrag = tmp_path / "o/DEMO-2026-001/Beschaffungsantrag.docx"
    assert main(args) == 2 and not antrag.exists()
    assert main([*args, "--begruendung-weniger", "Nur zwei Fertiger am Markt"]) == 0 and antrag.exists()
    assert main(args) == 2 and not antrag.exists()   # veralteter Antrag wird entfernt


def test_staffel(tmp_path, bedarf, konfig):
    from beschaffung.staffel import berechne, excel_matrix
    m = berechne(bedarf, konfig, [5, 50], W / "beispiel/angebote", tmp_path, melde=lambda *_: None)
    assert m.bester(50) == "Fiktiv Circuits Ltd." and m.stueckpreis(50, "Fiktiv Circuits Ltd.") == D("7.919")
    assert (5, "Musterfertiger Nord GmbH") not in m.zellen      # keine Stufe für 5: kein geschätzter Preis
    assert m.zellen[5, "Schnellplatine Muster AG"].rang is None
    excel_matrix(tmp_path / "m.xlsx", m)


def test_staffel_naechste_stufe_und_geaenderte_platine(tmp_path):
    p = tmp_path / "x.yaml"
    p.write_text("anbieter: X\nland: DE\nwaehrung: EUR\nstaffel: {10: 50, 25: 90}\nfuer_spezifikation: {lagen: 2}\n")
    assert (A.aus_datei(p, 12).menge, A.aus_datei(p, 30).menge) == (25, 25)
    with pytest.raises(A.AnbieterFehler):
        A.aus_datei(p, 12, exakt=True)
    assert not A.aus_datei(p, 10, spez={"lagen": 2}).abweichungen
    assert "lagen" in A.aus_datei(p, 10, spez={"lagen": 4}).abweichungen[0]


def test_aisler_upload(tmp_path):
    from beschaffung.kicad import _hole, aisler_hochladen
    z, rufe = tmp_path / "g.zip", []
    z.write_bytes(b"ZIP")

    def hole(url, body=None, kopf=None):
        rufe.append(url)
        if body:
            assert b"ZIP" in body and b"Platine X" in body
            return {"callback": "https://aisler.net/c", "redirect": "https://aisler.net/p/ABCDEFGH"}
        return {"progress": 100}
    assert aisler_hochladen(z, "Platine\r\nX", "ABCDEFGH", hole, 0) == ("ABCDEFGH", "https://aisler.net/p/ABCDEFGH")
    assert rufe[0] == "https://aisler.net/p/ABCDEFGH/uploads.json"
    with pytest.raises(A.AnbieterFehler):
        _hole("https://aisler.net.example.com/")


class LeitonAttrappe:
    """Bildet Ablauf und Feldkennungen des Kalkulators nach (Stand der echten Antworten: 24.12.2026)."""

    def __init__(self, verstellt=None, status="priced", menge=50):
        self.verstellt, self.status, self.menge, self.werte = verstellt or {}, status, menge, {}

    def __call__(self, url, body, kopf):
        n = json.loads(body)
        if "id" not in n:
            return "", {}
        if n["method"] == "initialize":
            return json.dumps({"id": n["id"], "result": {"protocolVersion": "2025-06-18"}}), {}
        name, arg = n["params"]["name"], n["params"]["arguments"]
        if name == "start_calculator_session":
            d = {"session": {"sessionId": "GEHEIM"}}
        else:
            self.werte = json.loads(arg["values"])
            o = {"db:301": [2, 4, 6], "db:102": list(range(4, 12)), "db:353": [150, 125, 100], "db:354": [150, 125, 100], "db:392": [250, 200, 150],
                 "combinedBaseMaterial": ["base-material-fr4_false_1600", "base-material-fr4_false_800", "base-material-fr4_true"]}
            ids = {"frontend:1", "db:104", "BoardDimensions", "db:351", "db:352", "db:360", "db:370", "db:385", "db:386", "db:408", *o}
            d = {"visibleFields": [{"id": i, "label": i, "value": self.verstellt.get(i, self.werte.get(i)), "options": [{"value": v} for v in o.get(i, [])]} for i in ids],
                 "status": self.status, "messages": [{"text": "<p>zu groß</p>"}], "session": {"sessionId": "GEHEIM"},
                 "priceInfo": {"orderUnitQuantity": self.menge, "orderUnitKind": "SinglePCB", "priceTotalNet": {"amount": 567.21, "currency": "EUR"}}}
        return json.dumps({"id": n["id"], "result": {"structuredContent": d}}), {}


def test_leiton(bedarf):
    post, log = LeitonAttrappe(), []
    a = A.leiton(bedarf, {"versand_fest": 8, "versandtage": 3, "fertigungsland": "DE"}, lambda *x: log.append(x) or "", post)
    assert (a.warenwert, a.versand, a.menge, a.liefertage) == (D("567.21"), 8, 50, 19)      # 11 Arbeitstage = 16 + 3 Kalendertage
    w = post.werte
    assert (w["db:360"], w["db:353"], w["db:392"], w["db:102"], w["BoardDimensions"]) == ("finish-enig", 150, 250, 11, [100, 80])
    assert w["combinedBaseMaterial"] == "base-material-fr4_false_1600" and w["db:385"] == "legend-print-white"
    assert "GEHEIM" not in str(log)


@pytest.mark.parametrize("attrappe,spez,text", [
    (dict(status="enquiry"), {}, "zu groß"), (dict(verstellt={"db:408": 130}), {}, "nicht übernommen: db:408"), (dict(menge=10), {}, "Stückzahl"),
    ({}, {"oberflaeche": "osp"}, "Oberfläche"), ({}, {"lagen": 16}, "16 Lagen"), ({}, {"dicke_mm": 1.4}, "1.4 mm"), ({}, {"min_bahn_abstand_mil": 3}, "zu fein")])
def test_leiton_lehnt_ab(bedarf, attrappe, spez, text):
    bedarf["spezifikation"].update(spez)
    with pytest.raises(A.AnbieterFehler, match=text):
        A.leiton(bedarf, {}, lambda *x: "", LeitonAttrappe(**attrappe))


@pytest.fixture
def seite(tmp_path):
    import urllib.request
    from beschaffung import seite as S
    k = tmp_path / "konfig.yaml"
    k.write_text((W / "konfig.yaml").read_text().replace("quelle: ezb", "quelle: manuell\n  stand: 2026-01-01").replace("aktiv: true", "aktiv: false"))
    spez = lade_yaml(W / "beispiel/bedarf.yaml")["spezifikation"]
    neu = lambda hinweise=(), **s: S.Vorgang("Test", tmp_path / "v", {**spez, **s}, list(hinweise), k)
    adresse = S.starte(neu())
    host = adresse.split("/")[2]

    def ruf(was, d=None, basis=adresse, **kopf):
        kopf = {"Origin": f"http://{host}", **kopf} if d is not None else kopf
        r = urllib.request.Request(basis + was, None if d is None else json.dumps(d).encode(), kopf)
        try:
            with urllib.request.urlopen(r, timeout=20) as a:
                return a.status, a.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    ruf.neu, ruf.adresse, ruf.starte = neu, adresse, S.starte
    return ruf


EIN = {"oberflaeche": "enig", "loetstopplack": "gruen", "tg": "TG150", "mengen": "10, 50", "plz": "12345", "ort": "Musterstadt"}
PREIS = {"preise": {"10": "142,00", "50": "1.410,00"}, "versand": "0", "liefertage": "9", "land": "de", "fertigungsland": "DE"}


def test_seite_ablauf(seite):
    assert b"Preisvergleich" in seite("")[1]
    assert seite("leiterplatte/abrufen", EIN)[0] == 200
    for n in ("AISLER", "Eurocircuits", "Neuer Fertiger"):
        code, r = seite("leiterplatte/preis", {**PREIS, "anbieter": n})
        assert code == 200, r
    z = json.loads(r)["zustand"]
    assert [s["name"] for s in z["spalten"]][:3] == ["AISLER", "Eurocircuits", "Neuer Fertiger"]
    assert z["zeilen"][1]["zellen"][0]["preis"] == "33,56 €" and z["zeilen"][1]["gueltig"] == 3
    antrag = {"menge": 50, "vorgangsnummer": "2026-1", "titel": "T", "begruendung": "B", "wert": "1.500,00"}
    assert seite("leiterplatte/antrag", {**antrag, "vorgangsnummer": "../x"})[0] == 400
    assert seite("leiterplatte/antrag", antrag)[0] == 200
    for d in ("Beschaffungsantrag.docx", "Preisvergleich.xlsx", "Preistabelle.xlsx"):
        assert seite("leiterplatte/datei/" + d)[1][:2] == b"PK"
    # gleiche Platine: Preise gelten weiter; geänderte Platine: nicht mehr
    for lagen, gueltig in ((4, 3), (6, 0)):
        v = seite.neu(lagen=lagen)
        v.rechne()
        assert v.zustand()["zeilen"][1]["gueltig"] == gueltig


def test_seite_weniger_als_drei(seite):
    seite("leiterplatte/abrufen", EIN)
    seite("leiterplatte/preis", {**PREIS, "anbieter": "AISLER"})
    a = {"menge": 50, "vorgangsnummer": "2026-1", "titel": "T", "begruendung": "B", "wert": "1500"}
    code, r = seite("leiterplatte/antrag", a)
    assert code == 400 and "nur 1 von mindestens 3" in json.loads(r)["fehler"]
    assert seite("leiterplatte/antrag", {**a, "weniger": "Eilbedarf"})[0] == 200


def test_seite_bestaetigung_wird_gemerkt(seite):
    h = ["Oberfläche nicht im Lagenaufbau festgelegt, Standardwert angenommen"]
    v = seite.neu(h, oberflaeche="hasl_bleifrei")
    assert not v.bestaetigt
    v.abrufen(EIN)
    v = seite.neu(h, oberflaeche="hasl_bleifrei")
    assert v.bestaetigt and v.spez["oberflaeche"] == "enig" and v.mengen == [10, 50]
    v = seite.neu(oberflaeche="osp")       # jetzt in der Platine festgelegt: Platine hat Vorrang
    assert v.spez["oberflaeche"] == "osp"


def test_seite_schutz(seite):
    assert seite("leiterplatte/daten", Host="boese.example")[0] == 404
    assert seite("leiterplatte/abrufen", EIN, Origin="https://boese.example")[0] == 404
    assert seite("leiterplatte/daten", basis=seite.adresse.rsplit("/", 2)[0] + "/falsch/")[0] == 404
    assert seite("leiterplatte/datei/..%2f..%2fkonfig.yaml")[0] == 404
    assert seite("leiterplatte/sperre", {})[0] == 404


@pytest.mark.parametrize("t,w", [("1.234,50", 1234.5), ("80", 80), ("12.5", 12.5), ("", None), ("1.234", EingabeFehler), ("-1", EingabeFehler), ("nan", EingabeFehler)])
def test_deutsche_zahl(t, w):
    from beschaffung.seite import zahl
    if w is EingabeFehler:
        with pytest.raises(EingabeFehler):
            zahl(t, "x")
    else:
        assert zahl(t, "x") == w


# --- Bauteile und Bestückung ------------------------------------------------------------------------
def teil(ref, wert="100n", gehaeuse="C_0402", mpn="", **k):
    return {"ref": ref, "wert": wert, "gehaeuse": gehaeuse, "mpn": mpn, "hersteller": "", "nr": {}, "tht": False, "unten": False, **k}


TEILE = [teil("C10", mpn="GRM1"), teil("C2", mpn="grm1"), teil("R1", "10k", "R_0402"), teil("TP1", "TP", "Punkt")]


def test_stueckliste():
    from beschaffung import bauteile as B
    l = B.gruppiere(TEILE, {"R|x": "falsch", "TP|Punkt": "-"})
    assert [(p["refs"], p["mpn"], p["fest"], p["aus"]) for p in l] == [(["C2", "C10"], "GRM1", True, False), (["R1"], "", False, False), (["TP1"], "", False, True)]
    assert B.gruppiere(TEILE, {"10k|R_0402": "RC1"})[1]["mpn"] == "RC1"


def test_kaufmenge():
    from beschaffung.bauteile import Treffer, kauf
    s = [(1, D("0.10")), (100, D("0.02"))]
    t = lambda **k: Treffer("x", "m", "h", s, "EUR", k.pop("bestand", 1000), **k)
    assert kauf(t(), 50) == (100, D("0.02"), D("2.00"))       # 100 Stück sind billiger als 50
    assert kauf(t(bestand=60), 50) == (50, D("0.10"), D("5.00"))
    assert kauf(t(bestand=40), 50) is None
    assert kauf(t(mindest=10, vielfaches=30, bestand=100), 5)[0] == 30
    assert kauf(Treffer("x", "m", "h", [(4000, D("0.01"))], "EUR", None), 5) == (4000, D("0.01"), D("40.00"))


def dk(mpn, *stufen, bestand=1000, verpackung="Cut Tape"):
    return {"ManufacturerProductNumber": mpn, "Manufacturer": {"Name": "M"}, "QuantityAvailable": bestand, "ProductVariations": [
        {"DigiKeyProductNumber": mpn + "-ND", "PackageType": {"Name": verpackung}, "QuantityAvailableforPackageType": bestand, "MinimumOrderQuantity": 1,
         "StandardPricing": [{"BreakQuantity": a, "UnitPrice": p} for a, p in stufen]}]}


def distributoren(url, body=None, kopf=None, timeout=0):
    """Nachgestellte Antworten im belegten Format der drei Schnittstellen."""
    from urllib.parse import parse_qs, urlsplit
    q = parse_qs(urlsplit(url).query)
    if url.endswith("/token"):
        r = {"access_token": "T"}
    elif "digikey" in url:
        w = json.loads(body)["Keywords"]
        assert kopf["Authorization"] == "Bearer T" and kopf["X-DIGIKEY-Locale-Currency"] == "EUR"
        r = {"Products": [dk("GRM1", (1, 0.1), (100, 0.02)), dk("GRM1-ÄHNLICH", (1, 0.001)), dk("GRM1", (1, 0.0001), verpackung="Digi-Reel®"),
                          dk("RC1", (1, 0.05))]} if w in ("GRM1", "RC1") else {"Products": []}
    elif "/products/data" in url:
        r = {"data": {"elements": [{"symbol": s, "stock_quantity": 5000, "prices": {"currency": "EUR", "type": "NET", "elements": [{"amount": 10, "price": 0.03}]}}
                                   for s in q["symbols[]"]]}}
    elif "tme.eu" in url:
        r = {"data": {"elements": [{"symbol": "T-" + m, "manufacturer_symbols": [m], "manufacturer": {"name": "M"}, "minimal_amount": 10, "multiples": 10,
                                    "product_status": []} for m in q["mpns[]"] if m == "GRM1"]}}
    else:
        assert "term=manuPartNum" in url and body is None
        m = q["term"][0].split(":")[1]
        r = {"manufacturerPartNumberSearchReturn": {"products": [{"sku": "F" + m, "translatedManufacturerPartNumber": m, "packSize": 1, "vendorName": "M",
             "translatedMinimumOrderQuality": 5, "stock": {"level": 30 if m == "RC1" else 9000}, "prices": [{"from": 5, "to": 999, "cost": 0.04}]}]}}
    return json.dumps(r), {}


@pytest.fixture
def dist(monkeypatch):
    from beschaffung import bauteile as B
    B._speicher.clear(), B._fehler.clear()
    for n in ("DIGIKEY_CLIENT_ID", "DIGIKEY_CLIENT_SECRET", "TME_TOKEN", "TME_SECRET", "FARNELL_API_KEY"):
        monkeypatch.setenv(n, "GEHEIM-" + n)
    return B


def bauteilbedarf(B, menge, **nr):
    liste = B.gruppiere(TEILE[:3], nr or {"10k|R_0402": "RC1"})
    return pruefe_bedarf({"art": "bauteile", "vorgangsnummer": "1", "titel": "T", "begruendung": "B", "geschaetzter_auftragswert_netto": 1, "menge": menge,
                          "spezifikation": {"reserve_prozent": 0}, "stueckliste": liste, "lieferung": {"ort": "O", "plz": "1", "land_iso": "DE", "land_name": "Germany"}})


def test_distributoren(dist):
    hole = lambda k, menge, ein: dist.angebot(k, bauteilbedarf(dist, menge), ein, lambda *a: "", distributoren, lambda s: None)
    a = hole("digikey", 25, {"land": "US", "abgaben_inklusive": True, "versand": {0: 18, 50: 0}})
    # 50 × GRM1: 100 Stück zu 0,02 sind billiger; ähnliche Nummer und Digi-Reel werden ignoriert; 25 × RC1 zu 0,05
    assert (a.warenwert, a.versand, a.abweichungen) == (D("3.25"), D(18), [])
    a = hole("tme", 25, {"land": "PL"})
    assert a.warenwert == D("1.50") and a.versand is None and a.abweichungen == ["nicht im Sortiment: R1"]
    assert hole("farnell", 25, {}).warenwert == D("3.00") and not hole("farnell", 25, {}).abweichungen
    assert hole("farnell", 40, {}).abweichungen == ["Bestand reicht nicht: R1"]


def test_distributor_abfrage_nur_einmal_und_ohne_schluessel_in_meldungen(dist):
    anz = []
    def post(*a):
        anz.append(1)
        return distributoren(*a)
    for q in (5, 10, 25):
        dist.angebot("farnell", bauteilbedarf(dist, q), {}, lambda *a: "", post, lambda s: None)
    assert len(anz) == 2
    dist._speicher.clear()
    def kaputt(url, *a):
        raise A.AnbieterFehler("HTTP 403: " + url)
    with pytest.raises(A.AnbieterFehler) as e:
        dist.angebot("farnell", bauteilbedarf(dist, 5), {}, lambda *a: "", kaputt, lambda s: None)
    assert "GEHEIM" not in str(e.value)


def test_ddp_ohne_einfuhrkosten(bedarf, konfig):
    z, = rechne(bedarf, konfig, ang(land="US", abgaben_inklusive=True))
    assert z.neben == 0 and z.brutto == D("130.90")


def test_ohne_zugang_wird_spalte_zum_eintragen(monkeypatch):
    from beschaffung.modell import quellen
    k = lade_yaml(W / "konfig.yaml")
    monkeypatch.delenv("TME_TOKEN", raising=False)
    monkeypatch.setenv("FARNELL_API_KEY", "x")
    auto, hand = quellen(k, "bauteile")
    assert list(auto) == ["farnell"] and [a["name"] for a in hand] == ["DigiKey", "TME", "RS"]


@pytest.fixture
def reiter(seite, tmp_path, dist, monkeypatch):
    from beschaffung import seite as S
    monkeypatch.setattr(dist.angebot, "__defaults__", (distributoren, lambda s: None))
    v = seite.neu()
    v.gerber = tmp_path / "g.zip"
    v.gerber.write_bytes(b"PK")
    # die Testkonfiguration schaltet alles ab; Distributoren hier wieder einschalten
    k = lade_yaml(v.konfig_pfad)
    for n, d in k["distributoren"].items():
        d["aktiv"] = True
    k["distributoren"]["tme"]["versand"] = {0: 7}
    import yaml
    v.konfig_pfad.write_text(yaml.safe_dump(k))
    b = S.Bauteile("Test", tmp_path / "v/bauteile", TEILE, v.konfig_pfad, v)
    orte = [{**t, "x": 1.5, "y": -2.0, "winkel": 90.0, "unten": t["ref"] == "R1"} for t in TEILE]
    basis = S.starte(v, b, S.Bestueckung(v, b, orte, tmp_path / "v/bestueckung"))
    ruf = lambda was, d=None: (lambda c, r: (c, json.loads(r) if r[:1] == b"{" else r))(*seite(was, d, basis))
    ruf.b = b
    return ruf


BT = {"mengen": "5, 25", "reserve": "0", "plz": "12345", "ort": "O", "nummern": {"10k|R_0402": "RC1", "TP|Punkt": "-", "fremd": "x"}}


def test_reiter_bauteile(reiter):
    z = reiter("bauteile/daten")[1]
    assert not z["bestaetigt"] and len(z["stueckliste"]) == 3
    gemeinsam = set(reiter("leiterplatte/daten")[1])
    assert gemeinsam <= set(z) and gemeinsam <= set(reiter("bestueckung/daten")[1])
    code, r = reiter("bauteile/abrufen", BT)
    assert code == 200, r
    z = r["zustand"]
    v = z["vergleich"]["25"]
    assert "RS" in [s["name"] for s in z["spalten"]]
    assert reiter("bestueckung/daten")[1]["plz"] == "12345"
    assert v["zellen"]["grm1"]["TME"] == {"summe": "1,50 €", "nr": "T-GRM1", "stueck": 50, "bestand": 5000, "bester": True}
    assert v["aufteilung"] == "2,50 € netto ohne Versand bei Farnell, TME"
    assert "nicht im Sortiment: R1" in z["zeilen"][1]["zellen"][[s["name"] for s in z["spalten"]].index("TME")]["grund"]
    assert reiter("bauteile/preis", {"anbieter": "RS", "preise": {"25": "9,90"}, "versand": "8,95", "land": "DE"})[0] == 200
    code, r = reiter("bauteile/antrag", {"menge": 25, "vorgangsnummer": "2026-2", "titel": "Teile", "begruendung": "B", "wert": "50", "weniger": "Eilt"})
    assert code == 200, r
    code, r = reiter("bauteile/anfrage", {"menge": 25, "vorgangsnummer": "2026-2", "frist": "2027-01-15"})
    assert code == 200, r
    import io, zipfile
    z = zipfile.ZipFile(io.BytesIO(reiter("bauteile/datei/" + r["dateien"][0])[1]))
    assert z.namelist() == ["Angebotsanfrage.txt", "Stueckliste.xlsx"] and "25 Platinen" in z.read("Angebotsanfrage.txt").decode("utf-8-sig")
    # andere Stückliste: Tabelle verfällt, erfasster Preis gilt nicht mehr
    r = reiter("bauteile/abrufen", {**BT, "nummern": {"10k|R_0402": "GRM1"}})[1]["zustand"]
    assert "andere Ausführung" in r["zeilen"][1]["zellen"][[s["name"] for s in r["spalten"]].index("RS")]["grund"]


def test_reiter_bestueckung(reiter):
    from urllib.parse import quote
    reiter("bauteile/abrufen", BT)
    code, r = reiter("bestueckung/abrufen", {"umfang": "komplett", "mengen": "25", "plz": "1", "ort": "O"})
    assert code == 200, r
    assert "3 SMD- und 0 bedrahtete" in r["zustand"]["beschreibung"] and "beidseitig" in r["zustand"]["beschreibung"]
    p = {"anbieter": "Eurocircuits", "preise": {"25": "1000"}, "versand": "0", "land": "BE", "fertigungsland": "HU"}
    r = reiter("bestueckung/preis", p)[1]["zustand"]
    assert r["zeilen"][0]["zellen"][0]["preis"] == "47,60 €"
    r = reiter("bestueckung/abrufen", {"umfang": "beistellung", "mengen": "25", "plz": "1", "ort": "O"})[1]["zustand"]
    assert "umfang" in r["zeilen"][0]["zellen"][0]["grund"]
    code, r = reiter("bestueckung/anfrage", {"menge": 25, "vorgangsnummer": "7", "frist": "2027-01-15"})
    assert code == 200, r
    import io, zipfile
    z = zipfile.ZipFile(io.BytesIO(reiter("bestueckung/datei/" + quote(r["dateien"][0]))[1]))
    csv = z.read("Bestueckungskoordinaten.csv").decode("utf-8-sig")
    assert "gerber.zip" in z.namelist() and "R1,10k,R_0402,1.5,-2.0,90.0,bottom" in csv and "TP1" not in csv


def test_pcbway_bestueckung(monkeypatch, bedarf):
    from beschaffung.bauteile import pcbway_bestueckung
    monkeypatch.setenv("PCBWAY_API_KEY", "x")
    b = {**bedarf, "art": "bestueckung", "spezifikation": {"umfang": "beistellung", "verschiedene_bauteile": 3, "smd_bauteile": 9, "tht_bauteile": 1, "seiten": 2}}
    r = {"Status": "ok", "priceList": [{"Price": 88, "BuildDays": 7}], "Shipping": {"ShipCost": 20, "ShipDays": "3-5"}}
    a = pcbway_bestueckung(b, {}, lambda *x: "", lambda *x: (json.dumps(r), {}))
    assert (a.warenwert, a.liefertage, a.menge) == (D(88), 12, bedarf["menge"])
    b["spezifikation"]["umfang"] = "komplett"
    with pytest.raises(A.AnbieterFehler):
        pcbway_bestueckung(b, {}, lambda *x: "", None)
