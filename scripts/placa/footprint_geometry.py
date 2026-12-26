"""Print every pad of one part as JSON, in mm, in the footprint's own frame seen from the component side.

Runs with KiCad's Python (needs pcbnew). Usage: footprint_geometry.py <board.kicad_pcb> <ref>
Output: [{"number": "1", "x": -1.2, "y": 1.2, "w": 0.3, "h": 0.8}, ...] with y down and w/h already turned with the pad.
"""
import json
import sys

import pcbnew

board = pcbnew.LoadBoard(sys.argv[1])
footprint = board.FindFootprintByReference(sys.argv[2])
if footprint is None:
    sys.exit(f"placa: no part {sys.argv[2]} on the board")
mirror = -1 if footprint.GetLayer() == pcbnew.B_Cu else 1

pads = []
for pad in footprint.Pads():
    position, size = pad.GetFPRelativePosition(), pad.GetSize()
    width, height = pcbnew.ToMM(size.x), pcbnew.ToMM(size.y)
    if round(pad.GetFPRelativeOrientation().AsDegrees()) % 180 == 90:
        width, height = height, width
    pads.append({"number": pad.GetNumber(), "x": pcbnew.ToMM(position.x), "y": mirror * pcbnew.ToMM(position.y),
                 "w": width, "h": height})
print(json.dumps(pads))
