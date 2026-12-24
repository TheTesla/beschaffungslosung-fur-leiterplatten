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


def bauteil(ref, wert, gehaeuse, x, y, polster=2, tht=False, unten=False, **felder):
    f = p.FOOTPRINT(b)
    f.SetReference(ref); f.SetValue(wert); f.SetFPID(p.LIB_ID("Beispiel", gehaeuse))
    f.SetAttributes(p.FP_THROUGH_HOLE if tht else p.FP_SMD)
    for i in range(polster):
        a = p.PAD(f)
        a.SetNumber(str(i + 1)); a.SetShape(p.PAD_SHAPE_RECT); a.SetSize(p.VECTOR2I(p.FromMM(1), p.FromMM(1)))
        a.SetAttribute(p.PAD_ATTRIB_PTH if tht else p.PAD_ATTRIB_SMD)
        a.SetLayerSet(a.PTHMask() if tht else a.SMDMask())
        a.SetDrillSize(p.VECTOR2I(p.FromMM(0.8), p.FromMM(0.8)) if tht else p.VECTOR2I(0, 0))
        a.SetPos0(mm(i * 2, 0)); f.Add(a)
    for k, w in felder.items():
        f.SetProperty(k, w)
    b.Add(f)
    f.SetPosition(mm(x, y))
    if unten:
        f.Flip(f.GetPosition(), False)


for i in range(4):
    bauteil(f"C{i + 1}", "100n", "C_0402", 30 + 8 * i, 75, MPN="GRM155R71C104KA88D", Manufacturer="Murata", unten=i == 3)
bauteil("R1", "10k", "R_0402", 70, 75)            # bewusst ohne Herstellernummer
bauteil("R2", "10k", "R_0402", 78, 75)
bauteil("U1", "STM32G030F6P6", "TSSOP-20", 30, 85, 8, MPN="STM32G030F6P6", Manufacturer="STMicroelectronics")
bauteil("J1", "Conn_1x04", "PinHeader_1x04", 60, 85, 4, tht=True, MPN="61300411121", Manufacturer="Würth Elektronik")
p.SaveBoard(str(Path(__file__).with_name("platine.kicad_pcb")), b)
