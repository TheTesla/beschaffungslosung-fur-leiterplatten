"""Erzeugt Preisvergleichstabelle (Excel) und Beschaffungsantrag (Word)."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .modell import LAENDER, dezimal, euro, nur_eu
from .wertung import Einordnung, Kurse, Zeile

DEMO = "DEMO: erfundene Anbieter und Preise, nicht für echte Beschaffungen verwenden"
NAMEN = {"lagen": "Lagen", "laenge_mm": "Länge (mm)", "breite_mm": "Breite (mm)", "dicke_mm": "Dicke (mm)",
         "oberflaeche": "Oberfläche", "kupfer_oz": "Kupfer (oz)", "loetstopplack": "Lötstopplack",
         "bestueckungsdruck": "Bestückungsdruck", "min_bahn_abstand_mil": "Min. Leiterbahn/Abstand (mil)",
         "min_bohrung_mm": "Min. Bohrung (mm)", "tg": "Tg-Klasse", "kupfer_innen_oz": "Kupfer innen (oz)",
         "positionen": "Verschiedene Bauteile", "bauteile_je_platine": "Bauteile je Platine", "reserve_prozent": "Reserve (%)",
         "stueckliste": "Kennung der Stückliste", "umfang": "Leistungsumfang", "verschiedene_bauteile": "Verschiedene Bauteile",
         "smd_bauteile": "SMD-Bauteile je Platine", "tht_bauteile": "Bedrahtete Bauteile je Platine", "seiten": "Bestückte Seiten"}
WERTE = {"hasl_bleifrei": "HASL bleifrei", "hasl_bleihaltig": "HASL bleihaltig", "enig": "ENIG (chemisch Gold)", "osp": "OSP",
         "gruen": "grün", "weiss": "weiß", "komplett": "Leiterplatten, Bauteile und Bestückung", "beistellung": "nur Bestückung, Material wird beigestellt"}


def _de(v) -> str:
    return WERTE.get(v, v) if isinstance(v, str) else str(v).replace(".", ",")


def spezifikation(bedarf: dict) -> list[tuple[str, str]]:
    return [(NAMEN.get(k, k.replace("_", " ").capitalize()), _de(v)) for k, v in bedarf["spezifikation"].items() if k != "nur_unterseite"]


def _sicher(t) -> str:
    """Texte aus fremden Quellen dürfen in Excel nicht als Formel wirken."""
    t = str(t)
    return "'" + t if t.startswith(("=", "+", "-", "@", "\t", "\r")) else t


def excel(pfad: Path, bedarf: dict, konfig: dict, kurse: Kurse, zeilen: list[Zeile], fehler: dict[str, str], demo: bool) -> None:
    wb = Workbook()
    ws, an = wb.active, wb.create_sheet("Annahmen")
    ws.title = "Preisvergleich"
    fett, rand = Font(bold=True), Border(bottom=Side(style="thin", color="BFBFBF"))
    kopf_f, eingabe = PatternFill("solid", fgColor="1F3A5F"), Font(color="0000FF")

    an["A1"] = "Annahmen der Berechnung"
    an["A1"].font = Font(bold=True, size=14)
    annahmen = [("Gewicht Preis (Punkte)", float(konfig["wertung"]["preis"])),
                ("Gewicht Lieferzeit (Punkte)", float(konfig["wertung"].get("lieferzeit", 0)))]
    for i, (n, w) in enumerate(annahmen, 3):
        an.cell(i, 1, n)
        an.cell(i, 2, w).font = eingabe
    an.cell(6, 1, "Wechselkurse").font = fett
    an.cell(6, 2, f"Stand {kurse.stand}, {kurse.quelle}")
    kurszeile = {}
    for i, w in enumerate(sorted({z.angebot.waehrung for z in zeilen if z.angebot.waehrung in kurse.werte}), 7):
        an.cell(i, 1, f"{w} je 1 EUR")
        an.cell(i, 2, float(kurse.werte[w])).font = eingabe
        kurszeile[w] = i
    n = an.max_row + 2
    for t in ("Zoll und pauschale Einfuhrnebenkosten fallen nur bei Lieferung von außerhalb der EU an.",
              "Vergleichspreis ist der Bruttopreis (keine Vorsteuerabzugsberechtigung unterstellt).",
              "Die Umsatzsteuer wird vereinfachend auf alle Kostenbestandteile gerechnet.",
              "Zolltarifnummer und Zollsatz vor der Bestellung mit TARIC abgleichen.",
              "Rangfolge und Ausschlussgründe setzt das Programm; Beträge und Punkte rechnet Excel nach."):
        an.cell(n, 1, t)
        n += 1
    an.column_dimensions["A"].width, an.column_dimensions["B"].width = 34, 44

    ws["A1"] = f"Preisvergleich: {bedarf['titel']}"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Vorgang {bedarf['vorgangsnummer']}, {bedarf['menge']} Stück, Stand {date.today():%d.%m.%Y}"
    if demo:
        ws["A3"] = DEMO
        ws["A3"].font = Font(bold=True, color="C00000")
    kopf = ["Rang", "Anbieter", "Lieferland", "Menge", "Währung", "Warenwert (Währung)", "Versand (Währung)", "Ware EUR",
            "Versand EUR", "Zollsatz", "Zoll EUR", "Einfuhr-nebenkosten EUR", "Summe netto EUR", "USt-Satz", "USt EUR",
            "Gesamt brutto EUR", "Brutto je Stück", "Lieferzeit (Tage)", "Punkte", "Bindend", "Gültig bis",
            "Angebotsnr.", "Quelle", "Ausschlussgrund", "Hinweise"]
    k = 5
    for c, t in enumerate(kopf, 1):
        z = ws.cell(k, c, t)
        z.font, z.fill = Font(bold=True, color="FFFFFF"), kopf_f
        z.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    ws.row_dimensions[k].height = 48
    gueltig = [k + 1 + i for i, z in enumerate(zeilen) if z.rang]
    for i, z in enumerate(zeilen):
        r, a = k + 1 + i, z.angebot
        kz = kurszeile.get(a.waehrung)
        rechnen = kz is not None
        punkte = None
        if z.rang:
            brutto = f"$P${gueltig[0]}:$P${gueltig[-1]}"
            punkte = f"=ROUND(Annahmen!$B$3*MIN({brutto})/P{r}"
            if annahmen[1][1]:
                punkte += f"+Annahmen!$B$4*MAX(1,MIN($R${gueltig[0]}:$R${gueltig[-1]}))/MAX(1,R{r})"
            punkte += ",2)"
        werte = [z.rang or "–", _sicher(a.anbieter), _sicher(a.land), a.menge, _sicher(a.waehrung), float(a.warenwert),
                 None if a.versand is None else float(a.versand),
                 f"=ROUND(F{r}/Annahmen!$B${kz},2)" if rechnen else None, f"=ROUND(G{r}/Annahmen!$B${kz},2)" if rechnen else None,
                 float(z.zollsatz / 100), f"=ROUND((H{r}+I{r})*J{r},2)" if rechnen else None, float(z.neben),
                 f"=H{r}+I{r}+K{r}+L{r}" if rechnen else None, float(z.ust_satz / 100),
                 f"=ROUND(M{r}*N{r},2)" if rechnen else None, f"=M{r}+O{r}" if rechnen else None,
                 f"=P{r}/D{r}" if rechnen and a.menge else None, a.liefertage, punkte, "ja" if a.bindend else "nein", a.gueltig_bis,
                 _sicher(a.angebotsnummer), _sicher(a.quelle), _sicher("; ".join(z.ausschluss)), _sicher("; ".join(a.hinweise))]
        for c, w in enumerate(werte, 1):
            f = ws.cell(r, c, w)
            f.border = rand
            f.alignment = Alignment(vertical="top", wrap_text=c >= 24, horizontal="center" if c == 1 else None)
            if c in (6, 7, 8, 9, 11, 12, 13, 15, 16, 17, 19):
                f.number_format = "#,##0.00"
            if c in (10, 14):
                f.number_format = "0.0%"
            if c == 21:
                f.number_format = "DD.MM.YYYY"
            if c in (6, 7, 10, 12, 14):
                f.font = eingabe
            if z.ausschluss:
                f.font = Font(color="7F7F7F")
            elif z.rang == 1:
                f.fill = PatternFill("solid", fgColor="E2EFDA")
        ws.cell(r, 16).font = Font(bold=not z.ausschluss, color="7F7F7F" if z.ausschluss else "000000")
    r = k + len(zeilen) + 2
    if fehler:
        ws.cell(r, 1, "Angefragt, aber kein Angebot erhalten").font = fett
        for name, grund in fehler.items():
            r += 1
            ws.cell(r, 2, _sicher(name))
            ws.cell(r, 3, _sicher(grund))
    for c, b in enumerate([6, 26, 10, 8, 9, 12, 12, 11, 11, 9, 10, 12, 12, 8, 11, 13, 11, 10, 8, 9, 12, 16, 24, 44, 44], 1):
        ws.column_dimensions[get_column_letter(c)].width = b
    ws.freeze_panes = ws.cell(k + 1, 3)
    ws.page_setup.orientation, ws.page_setup.paperSize = "landscape", 8
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f"{k}:{k}"
    for blatt in (ws, an):       # einheitliche Schrift
        for reihe in blatt.iter_rows():
            for f in reihe:
                f.font = Font(name="Arial", size=14 if f.font.size == 14 else 10, bold=f.font.bold, color=f.font.color)
    wb.save(pfad)


# --- Word -------------------------------------------------------------------------------------------
def _farbe(zelle, hexwert: str) -> None:
    s = OxmlElement("w:shd")
    for a, w in (("val", "clear"), ("color", "auto"), ("fill", hexwert)):
        s.set(qn(f"w:{a}"), w)
    zelle._tc.get_or_add_tcPr().append(s)


def _tabelle(doc, zeilen, breiten, kopf=False, rechts=(), groesse=9.5):
    t = doc.add_table(rows=0, cols=len(breiten))
    t.style, t.autofit = "Table Grid", False
    for spalte, b in zip(t.columns, breiten):
        spalte.width = Cm(b)
    for i, z in enumerate(zeilen):
        reihe = t.add_row()
        nicht_teilen = OxmlElement("w:cantSplit")
        reihe._tr.get_or_add_trPr().append(nicht_teilen)
        if kopf and i == 0:
            reihe._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for c, (w, b) in enumerate(zip(z, breiten)):
            zelle = reihe.cells[c]
            zelle.width = Cm(b)
            p = zelle.paragraphs[0]
            p.paragraph_format.space_after = p.paragraph_format.space_before = Pt(2)
            lauf = p.add_run(str(w))
            lauf.font.size = Pt(groesse)
            if (kopf and i == 0) or (not kopf and c == 0):
                lauf.bold = True
                _farbe(zelle, "DCE6F1")
            if c in rechts:
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return t


def _stueck(n: int) -> str:
    return "1 gültiges Angebot" if n == 1 else f"{n} gültige Angebote"


def word(pfad: Path, bedarf: dict, konfig: dict, kurse: Kurse, zeilen: list[Zeile], fehler: dict[str, str],
         einordnung: Einordnung, demo: bool, ausnahme: str = "") -> None:
    doc = Document()
    st = doc.styles["Normal"]
    st.font.name, st.font.size = "Arial", Pt(10)
    st.paragraph_format.space_after = Pt(6)
    for h, g in (("Title", 18), ("Heading 1", 12)):
        s = doc.styles[h]
        s.font.name, s.font.size, s.font.color.rgb = "Arial", Pt(g), RGBColor(0x1F, 0x3A, 0x5F)
        for att in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            s.element.rPr.rFonts.attrib.pop(qn(f"w:{att}"), None)
        s.element.rPr.rFonts.set(qn("w:hAnsi"), "Arial")
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2)
    sec.top_margin = sec.bottom_margin = Cm(2)
    fuss = sec.footer.paragraphs[0]
    fuss.text = f"Vorgang {bedarf['vorgangsnummer']}" + (f"   |   {DEMO}" if demo else "")
    fuss.runs[0].font.size = Pt(8)

    ds = konfig["dienststelle"]
    doc.add_paragraph("\n".join(str(ds[f]) for f in ("name", "organisationseinheit") if ds.get(f)))
    doc.add_paragraph("Beschaffungsantrag", style="Title")
    if demo:
        l = doc.add_paragraph().add_run(DEMO)
        l.bold, l.font.color.rgb = True, RGBColor(0xC0, 0, 0)
    sieger = next(z for z in zeilen if z.rang == 1)
    gueltig = [z for z in zeilen if z.rang]
    a = sieger.angebot
    offen = "________________"
    _tabelle(doc, [
        ("Gegenstand", bedarf["titel"]), ("Vorgangsnummer", bedarf["vorgangsnummer"]), ("Datum", f"{date.today():%d.%m.%Y}"),
        ("Bedarfsstelle", bedarf.get("bedarfsstelle") or offen), ("Ansprechperson", bedarf.get("ansprechperson") or offen),
        ("Haushaltsstelle / Titel", bedarf.get("haushaltsstelle") or offen),
        ("Kostenstelle / Projekt", bedarf.get("kostenstelle") or offen),
        ("Vorgesehener Auftragnehmer", a.anbieter),
        ("Beantragte Summe", f"{euro(sieger.brutto)} brutto ({euro(sieger.netto)} netto)")], (5, 12))

    doc.add_heading("1. Bedarf und Begründung", 1)
    doc.add_paragraph(str(bedarf["begruendung"]).strip())
    doc.add_heading("2. Leistungsbeschreibung", 1)
    l = bedarf["lieferung"]
    spez = [("Menge", f"Bauteile für {bedarf['menge']} Platinen" if bedarf.get("art") == "bauteile" else f"{bedarf['menge']} Stück"), *spezifikation(bedarf), ("Lieferort", f"{l['plz']} {l['ort']}, {LAENDER.get(l['land_iso'], l['land_name'])}")]
    if bedarf.get("max_liefertage"):
        spez.append(("Lieferzeit", f"höchstens {bedarf['max_liefertage']} Kalendertage"))
    _tabelle(doc, spez, (6, 11))

    if bedarf.get("art") == "bauteile":
        from .bauteile import benoetigt
        nr = {p["id"]: p.get("nr", "–") for p in a.positionen}
        doc.add_paragraph("Stückliste:").paragraph_format.keep_with_next = True
        _tabelle(doc, [("Referenzen", "Wert", "Herstellernummer", "Bedarf", f"Artikelnr. {a.anbieter}"),
                       *[(", ".join(p["refs"]), p["wert"], p["mpn"] or "–", benoetigt(p, bedarf), nr.get(p["id"], "–")) for p in bedarf["stueckliste"]]],
                 (4.5, 2.7, 4.3, 1.5, 4.0), kopf=True, rechts=(3,), groesse=8.5)

    doc.add_heading("3. Auftragswert und Verfahren", 1)
    v = konfig["vergabe"]
    _tabelle(doc, [("Geschätzter Auftragswert vor Preisabfrage", euro(bedarf["geschaetzter_auftragswert_netto"]) + " netto"),
                   ("Maßgeblicher Auftragswert", euro(einordnung.wert) + " netto"),
                   ("Wertgrenze Direktauftrag", euro(dezimal(v["direktauftrag_bis_netto"])) + " netto"),
                   ("Rechtsgrundlage", v["rechtsgrundlage"]), ("Verfahren", einordnung.verfahren)], (6, 11))
    p = doc.add_paragraph()
    p.add_run(einordnung.text).bold = not einordnung.zulaessig

    doc.add_heading("4. Preisvergleich", 1)
    doc.add_paragraph(f"Es liegen {_stueck(len(gueltig))} vor. Die Preise enthalten Versand, Zoll, Einfuhrnebenkosten und Umsatzsteuer. "
                      + (f"Wechselkurse: {kurse.quelle}, Stand {kurse.stand}." if any(z.angebot.waehrung != "EUR" for z in zeilen) else ""))
    tab = [("Rang", "Anbieter", "Land", "Netto", "Brutto", "Lieferzeit", "Punkte", "Angebotsart")]
    for z in gueltig:
        tab.append((z.rang, z.angebot.anbieter, z.angebot.land, euro(z.netto), euro(z.brutto),
                    f"{z.angebot.liefertage} Tage" if z.angebot.liefertage is not None else "–", _de(z.punkte),
                    "bindend" if z.angebot.bindend else "Preisauskunft"))
    _tabelle(doc, tab, (1.2, 4.0, 1.2, 2.2, 2.2, 1.9, 1.7, 2.6), kopf=True, rechts=(3, 4, 5, 6), groesse=8.5)
    raus = [(z.angebot.anbieter, "; ".join(z.ausschluss)) for z in zeilen if z.ausschluss]
    raus += [(n, "Kein Angebot erhalten: " + g) for n, g in fehler.items()]
    if raus:
        doc.add_paragraph("Nicht berücksichtigt:").paragraph_format.keep_with_next = True
        _tabelle(doc, [("Anbieter", "Grund"), *raus], (5, 12), kopf=True)
    if len(gueltig) < int(v["min_angebote"]):
        doc.add_paragraph().add_run(f"Begründung für weniger als {v['min_angebote']} Angebote: ").bold = True
        doc.paragraphs[-1].add_run(ausnahme)

    doc.add_heading("5. Auswahlentscheidung", 1)
    g = konfig["wertung"]
    krit = "alleiniges Kriterium ist der Bruttogesamtpreis" if not dezimal(g.get("lieferzeit", 0)) else f"Preis {g['preis']} %, Lieferzeit {g['lieferzeit']} %"
    if nur_eu(konfig, bedarf.get("art")):
        doc.add_paragraph("Berücksichtigt werden nur Angebote mit " + ("" if bedarf.get("art") == "bauteile" else "Fertigung und ") + "Lieferung in der EU. Begründung: "
                          + str(v.get("nur_eu_begruendung") or "________________"))
    text = f"Vorgeschlagen wird {a.anbieter} mit {euro(sieger.brutto)} brutto. Wertung: {krit}."
    if len(gueltig) > 1:
        zweiter = gueltig[1]
        diff = zweiter.brutto - sieger.brutto
        if zweiter.rang == 1:
            text += f" Achtung: Gleichstand mit {zweiter.angebot.anbieter}. Die Auswahl ist gesondert zu begründen."
        elif diff >= 0:
            text += f" Das zweitplatzierte Angebot ({zweiter.angebot.anbieter}) ist {euro(diff)} teurer."
        else:
            text += f" Das zweitplatzierte Angebot ({zweiter.angebot.anbieter}) ist {euro(-diff)} günstiger, liegt aber wegen der Lieferzeit zurück."
    doc.add_paragraph(text)
    if not a.bindend:
        doc.add_paragraph("Der Preis beruht auf einer unverbindlichen Preisauskunft. Vor der Bestellung ist ein verbindliches Angebot einzuholen.")
    if a.abgaben_inklusive:
        doc.add_paragraph("Geliefert wird aus einem Land außerhalb der EU. Zoll und Einfuhrabwicklung trägt laut Konfiguration der Anbieter (DDP); vor der Bestellung bestätigen lassen.")
    if sieger.neben or sieger.zollsatz:
        doc.add_paragraph("Der Anbieter liefert von außerhalb der EU. Zoll, Einfuhrumsatzsteuer, Datenabfluss mit den Fertigungsdaten und mögliche Exportkontrolle sind vor der Bestellung zu prüfen.")

    doc.add_heading("6. Prüfung vor Freigabe", 1)
    for punkt in ("Gleichartige Bedarfe sind zusammengerechnet, der Auftrag ist nicht aufgeteilt.",
                  "Kein Rahmenvertrag und kein Lagerbestand deckt den Bedarf.", "Haushaltsmittel sind verfügbar.",
                  "Eignung des Anbieters ist geprüft, Interessenkonflikte bestehen nicht.",
                  "Umwelt- und Sozialanforderungen (z. B. RoHS, Landesvorgaben) sind geprüft.",
                  "Fertigungsdaten dürfen an den Anbieter weitergegeben werden."):
        p = doc.add_paragraph(f"☐  {punkt}")
        p.paragraph_format.space_after, p.paragraph_format.keep_with_next = Pt(3), True

    doc.add_heading("7. Freigabe", 1)
    _tabelle(doc, [("Rolle", "Name", "Datum", "Unterschrift"), *[(r, "\n", "", "") for r in
                   ("Antragstellung", "Sachliche und rechnerische Richtigkeit", "Haushalt", "Vergabestelle / Beschaffung", "Genehmigung")]],
             (5, 4.5, 2.5, 5), kopf=True)
    doc.add_paragraph("Anlagen: Preisvergleich.xlsx, protokoll.json, gespeicherte Anbieterantworten und Angebote")
    doc.save(pfad)
