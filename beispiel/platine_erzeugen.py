"""Erzeugt beispiel/platine.kicad_pcb (4 Lagen, 100 × 80 mm). Benötigt das Python von KiCad."""
from pathlib import Path

import pcbnew as p

b = p.BOARD()
b.SetCopperLayerCount(4)
mm = lambda x, y: p.VECTOR2I(p.FromMM(x), p.FromMM(y))
ecken = [(20, 20), (120, 20), (120, 100), (20, 100)]
for a, e in zip(ecken, ecken[1:] + ecken[:1]):
    s = p.PCB_SHAPE(b, p.SHAPE_T_SEGMENT)
    s.SetStart(mm(*a)); s.SetEnd(mm(*e)); s.SetLayer(p.Edge_Cuts); s.SetWidth(p.FromMM(0.1)); b.Add(s)
for i in range(8):
    t = p.PCB_TRACK(b)
    t.SetStart(mm(30, 30 + 5 * i)); t.SetEnd(mm(90, 30 + 5 * i)); t.SetWidth(p.FromMM(0.16)); t.SetLayer(p.F_Cu); b.Add(t)
    v = p.PCB_VIA(b)
    v.SetPosition(mm(90, 30 + 5 * i)); v.SetWidth(p.FromMM(0.6)); v.SetDrill(p.FromMM(0.3)); b.Add(v)
p.SaveBoard(str(Path(__file__).with_name("platine.kicad_pcb")), b)
