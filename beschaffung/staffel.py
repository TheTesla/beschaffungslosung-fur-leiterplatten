"""Stückpreise als Matrix: Stückzahlen untereinander, Anbieter nebeneinander."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .modell import EingabeFehler, euro, quellen
from .wertung import Kurse, Zeile, lade_kurse, werte


@dataclass
class Matrix:
    titel: str
    mengen: list[int]
    anbieter: list[str]
    kurse: Kurse
    zellen: dict[tuple[int, str], Zeile] = field(default_factory=dict)
    fehler: dict[tuple[int, str], str] = field(default_factory=dict)
    demo: bool = False

    def stueckpreis(self, menge: int, name: str) -> Decimal | None:
        """Brutto frei Haus, bezogen auf die benötigte (nicht die gelieferte) Menge."""
        z = self.zellen.get((menge, name))
        return z.brutto / menge if z and z.brutto else None

    def bester(self, menge: int) -> str | None:
        return next((n for n in self.anbieter if (z := self.zellen.get((menge, n))) and z.rang == 1), None)

    def grund(self, menge: int, name: str) -> str:
        z = self.zellen.get((menge, name))
        return "; ".join(z.ausschluss + z.angebot.hinweise) if z else self.fehler.get((menge, name), "kein Angebot")


def berechne(bedarf: dict, konfig: dict, mengen: list[int], ordner: Path, ziel: Path, melde=print) -> Matrix:
    from .cli import sammle
    if not mengen or min(mengen) < 1:
        raise EingabeFehler("Mindestens eine Stückzahl ab 1 angeben")
    # ohne Tageskurs weiterrechnen: Angebote in EUR bleiben vergleichbar, Fremdwährung wird ausgeschlossen
    try:
        kurse = lade_kurse(konfig)
    except EingabeFehler as e:
        melde(f"  ! {e}")
        kurse = Kurse({"EUR": Decimal(1)}, "-", "nur EUR")
    m = Matrix(str(bedarf["titel"]), mengen, [], kurse)
    for menge in mengen:
        melde(f"{menge} Stück")
        angebote, fehler = sammle({**bedarf, "menge": menge}, konfig, ordner, ziel, matrix=True, melde=melde)
        m.demo |= any(a.demo for a in angebote)
        for z in werte(angebote, {**bedarf, "menge": menge}, konfig, kurse, date.today()):
            m.zellen.setdefault((menge, z.angebot.anbieter), z)     # bestes Angebot steht zuerst
        for name, grund in fehler.items():
            m.fehler[menge, name] = grund
    namen = {n for _, n in [*m.zellen, *m.fehler]} | {a["name"] for a in quellen(konfig, bedarf.get("art"))[1]}
    # Anbieter mit Preisen zuerst, sonst alphabetisch
    m.anbieter = sorted(namen, key=lambda n: (not any((q, n) in m.zellen for q in mengen), n.casefold()))
    return m


def text_matrix(m: Matrix) -> str:
    kopf = ["Stück", *m.anbieter]
    reihen = [[str(q), *[(euro(p) + ("*" if m.bester(q) == n else " " if m.zellen[q, n].rang else "x")) if (p := m.stueckpreis(q, n))
                         else "–" for n in m.anbieter]] for q in m.mengen]
    b = [max(len(r[i]) for r in [kopf, *reihen]) for i in range(len(kopf))]
    zeile = lambda r: "  ".join(t.rjust(w) for t, w in zip(r, b))
    gruende = sorted({f"{n}: {m.grund(q, n)}" for q in m.mengen for n in m.anbieter
                      if not (z := m.zellen.get((q, n))) or not z.rang})
    return "\n".join(["", "Preis je Stück, brutto frei Haus (* günstigster gültiger Preis, x nicht wertbar)", zeile(kopf),
                      *map(zeile, reihen), "", *gruende])


def excel_matrix(pfad: Path, m: Matrix, titel: str = "Preis je Stück") -> None:
    from .ausgabe import DEMO, _sicher
    wb = Workbook()
    ws = wb.active
    ws.title = "Preis je Stück"
    grund = dict(name="Arial", size=10)
    linie = Border(*[Side(style="thin", color="BFBFBF")] * 4)
    ws["A1"], ws["A2"] = _sicher(f"{titel.split(',')[0]}: {m.titel}"), "EUR brutto, einschließlich Versand, Zoll und Umsatzsteuer"
    ws["A1"].font, ws["A2"].font = Font(name="Arial", size=14, bold=True), Font(**grund)
    if m.demo:
        ws["A3"] = DEMO
        ws["A3"].font = Font(**grund, bold=True, color="C00000")
    for c, t in enumerate(["Stückzahl", *m.anbieter], 1):
        f = ws.cell(5, c, _sicher(t))
        f.font, f.fill = Font(**grund, bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F")
        f.alignment, f.border = Alignment(horizontal="center", vertical="center", wrap_text=True), linie
        ws.column_dimensions[get_column_letter(c)].width = 18 if c > 1 else 12
    ws.row_dimensions[5].height = 32
    for r, q in enumerate(m.mengen, 6):
        ws.cell(r, 1, q).font = Font(**grund, bold=True)
        ws.cell(r, 1).border = linie
        for c, n in enumerate(m.anbieter, 2):
            p, z = m.stueckpreis(q, n), m.zellen.get((q, n))
            f = ws.cell(r, c, float(p) if p else "–")
            f.number_format, f.border, f.alignment = "#,##0.00", linie, Alignment(horizontal="right")
            f.font = Font(**grund, bold=m.bester(q) == n, color=None if z and z.rang else "7F7F7F", strike=bool(p and not z.rang))
            if m.bester(q) == n:
                f.fill = PatternFill("solid", fgColor="C6E0B4")
            if m.grund(q, n):
                f.comment = Comment(m.grund(q, n)[:500], "Beschaffung")
    r = len(m.mengen) + 7
    for t in ("Grün: günstigster gültiger Preis. Durchgestrichen: nicht wertbar, Grund im Zellkommentar.",
              f"Stand {date.today():%d.%m.%Y}. Wechselkurse: {m.kurse.quelle}, {m.kurse.stand}."):
        ws.cell(r, 1, t).font = Font(**grund)
        r += 1
    ws.freeze_panes = "B6"
    ws.page_setup.orientation, ws.page_setup.fitToHeight = "landscape", 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    wb.save(pfad)
