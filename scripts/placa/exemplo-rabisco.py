"""Power path of the Water & Gas XL Rev14, from the battery to the EFR32 supplies."""
import sys
import schemdraw
import schemdraw.elements as elm

schemdraw.use("svg")
with schemdraw.Drawing(show=False) as drawing:
    drawing.config(fontsize=13)
    elm.Ground()
    elm.BatteryCell().up().label("bateria\n+3.65V", loc="bottom")
    elm.Line().right(1)
    efp = elm.Ic(pins=[elm.IcPin(name="VDDB", side="left"), elm.IcPin(name="VOA", side="right")],
                 size=(2.4, 1.6)).anchor("inL1").label("U2 EFP0104", loc="top")
    elm.Line().at(efp.inR1).right(1).label("1,8 V")
    elm.Inductor2(loops=3).right().label("BD1 (ferrite)", loc="bottom")
    elm.Dot().label("VEFP")
    elm.Line().right(1)
    elm.Ic(pins=[elm.IcPin(name="DVDD AVDD IOVDD", side="left")], size=(4.4, 1.6)).anchor("inL1").label("BLE1 EFR32BG21", loc="top")
    drawing.save(sys.argv[1])
