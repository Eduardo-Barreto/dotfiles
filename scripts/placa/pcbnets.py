"""Print every pad of a KiCad board as `ref<TAB>pad<TAB>net<TAB>footprint`, one line per pad.

Runs inside the KiCad flatpak, which ships pcbnew. Pads outside any component (Altium free pads) get `pad@x,y` in mm as their ref.
"""
import sys

import pcbnew

board = pcbnew.LoadBoard(sys.argv[1])
for footprint in board.GetFootprints():
    for pad in footprint.Pads():
        position = pad.GetPosition()
        free_pad = f"pad@{pcbnew.ToMM(position.x):.2f},{pcbnew.ToMM(position.y):.2f}"
        print("\t".join([
            footprint.GetReference() or free_pad,
            pad.GetNumber() or "-",
            pad.GetNetname() or "(unconnected)",
            str(footprint.GetFPID().GetLibItemName()),
        ]))
