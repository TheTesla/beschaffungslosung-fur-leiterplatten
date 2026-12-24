"""Liest Fertigungsdaten aus einer KiCad-Platine, exportiert Gerber und lädt sie auf Wunsch zu AISLER hoch."""
from __future__ import annotations

import json
import re
import secrets
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from .anbieter import AnbieterFehler

OBERFLAECHE = [("lead-free", "hasl_bleifrei"), ("lead free", "hasl_bleifrei"), ("hal snpb", "hasl_bleihaltig"), ("hasl", "hasl_bleihaltig"),
               ("enig", "enig"), ("immersion gold", "enig"), ("osp", "osp")]
FARBE = {"green": "gruen", "red": "rot", "yellow": "gelb", "blue": "blau", "white": "weiss", "black": "schwarz"}


def spezifikation(board) -> tuple[dict, list[str]]:
    """Gibt Spezifikation und Hinweise zurück. Nicht Ermittelbares wird mit Standardwert belegt und gemeldet."""
    import pcbnew
    mm, hinweise = pcbnew.ToMM, []
    umriss = pcbnew.SHAPE_POLY_SET()
    if not board.GetBoardPolygonOutlines(umriss) or not umriss.OutlineCount():
        raise AnbieterFehler("Platinenumriss (Edge.Cuts) fehlt oder ist nicht geschlossen")
    kasten = umriss.BBox()
    ds = board.GetDesignSettings()
    spuren, bohrungen = [], []
    for t in board.GetTracks():
        if t.GetClass() == "PCB_VIA":
            bohrungen.append(t.GetDrillValue())
        else:
            spuren.append(t.GetWidth())
    for p in board.GetPads():
        loch = p.GetDrillSize()
        if loch.x and loch.y:
            bohrungen.append(min(loch.x, loch.y))
    abstaende = [ds.m_MinClearance]
    try:
        abstaende.append(ds.m_NetSettings.m_DefaultNetClass.GetClearance())
    except AttributeError:
        hinweise.append("Abstand der Standard-Netzklasse nicht lesbar")
    fein = min([w for w in (*spuren, *abstaende) if w > 0], default=pcbnew.FromMM(0.2))
    mil = mm(fein) / 0.0254
    klasse = next((k for k in (8, 6, 5, 4, 3) if mil >= k - 0.1), None)
    if klasse is None:
        klasse = 3
        hinweise.append(f"Leiterbahn/Abstand {mil:.1f} mil ist feiner als 3 mil: individuell anfragen")
    spez = {"lagen": board.GetCopperLayerCount(), "laenge_mm": round(mm(kasten.GetWidth()), 2),
            "breite_mm": round(mm(kasten.GetHeight()), 2), "dicke_mm": round(mm(ds.GetBoardThickness()), 2),
            "oberflaeche": "hasl_bleifrei", "kupfer_oz": 1, "kupfer_innen_oz": 1, "tg": "TG150", "loetstopplack": "gruen", "bestueckungsdruck": "weiss",
            "min_bahn_abstand_mil": klasse, "min_bohrung_mm": round(mm(min(bohrungen)), 2) if bohrungen else 0.3}
    aufbau = _lagenaufbau(Path(board.GetFileName()))
    hinweise += [f"{t} nicht im Lagenaufbau festgelegt, Standardwert angenommen" for k, t in
                 (("oberflaeche", "Oberfläche"), ("loetstopplack", "Farbe des Lötstopplacks")) if k not in aufbau]
    spez.update(aufbau)
    return spez, hinweise


def _lagenaufbau(datei: Path) -> dict:
    """Oberfläche, Farben und Kupferdicke sind über die Python-Schnittstelle nicht lesbar, daher aus der Datei."""
    if not datei.is_file():
        return {}
    text, erg = datei.read_text(encoding="utf-8", errors="replace"), {}
    if m := re.search(r'\(copper_finish\s+"([^"]+)"', text):
        if treffer := next((w for k, w in OBERFLAECHE if k in m[1].lower()), None):
            erg["oberflaeche"] = treffer
    for lage, feld in (("F.Mask", "loetstopplack"), ("F.SilkS", "bestueckungsdruck")):
        if m := re.search(rf'\(layer\s+"{re.escape(lage)}"\s+\(type\s+"[^"]*"\)\s*\(color\s+"([^"]+)"', text):
            if m[1].lower() in FARBE:
                erg[feld] = FARBE[m[1].lower()]
    if m := re.search(r'\(layer\s+"F\.Cu"\s+\(type\s+"copper"\)\s*\(thickness\s+([\d.]+)', text):
        erg["kupfer_oz"] = max(1, round(float(m[1]) / 0.035))
    if m := re.search(r'\(layer\s+"In1\.Cu"\s+\(type\s+"copper"\)\s*\(thickness\s+([\d.]+)', text):
        erg["kupfer_innen_oz"] = max(1, round(float(m[1]) / 0.035))
    return erg


NUMMER = {"mpn", "mp", "manufacturerpartnumber", "manufacturerproductnumber", "manufacturerpartno", "mfrpartnumber", "mfrpartno", "mfrpn", "mfgpartnumber",
          "mfgpn", "partnumber", "herstellernummer", "herstellerteilenummer", "herstellerartikelnummer", "manpartno", "manufacturerpn"}
HERSTELLER = {"manufacturer", "mfr", "mf", "mfg", "hersteller", "manufacturername"}
ENDUNG = {"", "pn", "partnumber", "partno", "part", "nr", "bestellnummer", "bestellnr", "artikelnummer", "ordernumber", "stocknumber", "sku", "number"}


def _felder(fp) -> dict[str, str]:
    """Zusatzfelder eines Bauteils; KiCad 7 kennt GetProperties, ab KiCad 8 gibt es GetFields."""
    if hasattr(fp, "GetFields"):
        roh = {f.GetName(): f.GetText() for f in fp.GetFields()}
    else:
        roh = dict(fp.GetProperties())
    return {re.sub(r"[^a-z0-9]", "", k.lower()): str(v).strip() for k, v in roh.items() if str(v).strip() not in ("", "~")}


def bauteile(board) -> tuple[list[dict], list[dict]]:
    """Gibt Bauteile der Stückliste und Bestückungskoordinaten zurück (Ursprung wie in den Gerberdaten, Y nach oben)."""
    import pcbnew
    teile, orte = [], []
    for fp in board.GetFootprints():
        f = _felder(fp)
        if fp.IsBoardOnly() or "dnp" in f or (hasattr(fp, "IsDNP") and fp.IsDNP()):
            continue
        gehaeuse = str(fp.GetFPID().GetLibItemName())
        t = {"ref": fp.GetReference(), "wert": fp.GetValue(), "gehaeuse": gehaeuse, "mpn": next((f[k] for k in f if k in NUMMER), ""),
             "hersteller": next((f[k] for k in f if k in HERSTELLER), ""),
             "nr": {d: w for d in ("digikey", "tme", "farnell", "rs") if (w := next((f[k] for k in f if k.startswith(d) and k[len(d):] in ENDUNG), ""))},
             "tht": bool(fp.GetAttributes() & pcbnew.FP_THROUGH_HOLE), "unten": fp.IsFlipped()}
        if not fp.IsExcludedFromBOM():
            teile.append(t)
        if not fp.IsExcludedFromPosFiles():
            p = fp.GetPosition()
            orte.append({**t, "x": round(pcbnew.ToMM(p.x), 4), "y": round(-pcbnew.ToMM(p.y), 4), "winkel": round(fp.GetOrientationDegrees() % 360, 2)})
    return teile, orte


def gerber(board, ziel: Path) -> Path:
    """Schreibt Gerber- und Bohrdaten als ZIP."""
    import pcbnew
    with tempfile.TemporaryDirectory() as tmp:
        plot = pcbnew.PLOT_CONTROLLER(board)
        o = plot.GetPlotOptions()
        o.SetOutputDirectory(tmp)
        o.SetPlotFrameRef(False)
        o.SetScale(1)
        o.SetMirror(False)
        o.SetUseGerberAttributes(True)
        o.SetUseGerberProtelExtensions(False)
        o.SetDrillMarksType(pcbnew.DRILL_MARKS_NO_DRILL_SHAPE)
        lagen = [l for l in board.GetEnabledLayers().CuStack()]
        lagen += [getattr(pcbnew, n) for n in ("F_SilkS", "B_SilkS", "F_Mask", "B_Mask", "F_Paste", "B_Paste", "Edge_Cuts")]
        for l in lagen:
            if board.IsLayerEnabled(l):
                plot.SetLayer(l)
                plot.OpenPlotfile(pcbnew.LayerName(l).replace(".", "_"), pcbnew.PLOT_FORMAT_GERBER, "")
                plot.PlotLayer()
        plot.ClosePlot()
        b = pcbnew.EXCELLON_WRITER(board)
        b.SetOptions(False, True, pcbnew.VECTOR2I(0, 0), False)
        b.SetFormat(True)
        b.CreateDrillandMapFilesSet(tmp, True, False)
        ziel.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(ziel, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(Path(tmp).iterdir()):
                z.write(f, f.name)
    return ziel


# --- AISLER -----------------------------------------------------------------------------------------
AISLER = "https://aisler.net"


def _hole(url: str, body: bytes | None = None, kopf: dict | None = None) -> dict:
    if not url.startswith(AISLER + "/"):
        raise AnbieterFehler("AISLER: unerwartete Adresse in der Antwort")
    req = urllib.request.Request(url, data=body, headers={"User-Agent": "beschaffung/1.0", **(kopf or {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise AnbieterFehler("AISLER: Projekt nicht gefunden" if e.code == 404 else f"AISLER: HTTP {e.code}") from None
    except (OSError, ValueError) as e:
        raise AnbieterFehler(f"AISLER nicht erreichbar oder Antwort unlesbar: {e}") from None


def aisler_projekt(board) -> str:
    m = re.match(r"^AISLER Project ID: ([A-Z]{8})$", board.GetTitleBlock().GetComment(3))
    return m[1] if m else ""


def aisler_hochladen(zip_datei: Path, titel: str, projekt: str = "", hole=_hole, pause: float = 0.7) -> tuple[str, str]:
    """Gleicher Ablauf wie das offizielle Plugin (github.com/AislerHQ/PushForKiCad, MIT).
    Gibt Projektkennung und Adresse der Projektseite zurück. Der Preis steht nur auf dieser Seite."""
    if projekt:
        url = f"{AISLER}/p/{projekt}/uploads.json"
    else:
        neu = hole(f"{AISLER}/p/new.json?ref=KiCadPush")
        projekt, url = neu["project_id"], neu["upload_url"]
    g = secrets.token_hex(16)
    titel = re.sub(r"[\r\n]+", " ", titel)
    body = (f'--{g}\r\nContent-Disposition: form-data; name="upload[title]"\r\n\r\n{titel}\r\n--{g}\r\nContent-Disposition: '
            f'form-data; name="upload[file]"; filename="gerber.zip"\r\nContent-Type: application/zip\r\n\r\n').encode() \
        + Path(zip_datei).read_bytes() + f"\r\n--{g}--\r\n".encode()
    antwort = hole(url, body, {"Content-Type": f"multipart/form-data; boundary={g}"})
    for _ in range(170):
        stand = hole(antwort["callback"])
        if stand["progress"] == -1:
            raise AnbieterFehler(f"AISLER: {stand.get('message')}")
        if stand["progress"] >= 100:
            return projekt, antwort["redirect"]
        time.sleep(pause)
    raise AnbieterFehler("AISLER: Zeitüberschreitung bei der Verarbeitung")
