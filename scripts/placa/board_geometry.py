"""Print board geometry as JSON, in mm with y down, for placing marks on the 3D photo.

Runs with KiCad's Python (needs pcbnew). Usage: board_geometry.py <board.kicad_pcb> [net ...]
Output: {"board": [x0, y0, x1, y1], "parts": {ref: [x0, y0, x1, y1, "top"|"bottom"]},
         "nets": {name: {"top": [svg path d, ...], "bottom": [...], "inner": [...]}}}
Part boxes come from the pads. Net shapes are the pads, tracks and vias of the nets asked for; copper pours are left
out, since a pour covers half the board and hides the route. Inner-layer tracks are centerlines, drawn dashed over the
photo because they cannot be seen on it.
"""
import json
import sys

import pcbnew

board = pcbnew.LoadBoard(sys.argv[1])
wanted = set(sys.argv[2:])
SIDES = {pcbnew.F_Cu: "top", pcbnew.B_Cu: "bottom"}
MAX_ERROR = pcbnew.FromMM(0.005)


def mm(value):
    return pcbnew.ToMM(value)


def poly_path(poly_set):
    """SVG path data for every outline and hole of a SHAPE_POLY_SET."""
    parts = []
    for index in range(poly_set.OutlineCount()):
        chains = [poly_set.Outline(index)] + [poly_set.Hole(index, h) for h in range(poly_set.HoleCount(index))]
        for chain in chains:
            points = [chain.CPoint(i) for i in range(chain.PointCount())]
            parts.append("M" + " L".join(f"{mm(p.x):.3f},{mm(p.y):.3f}" for p in points) + "Z")
    return " ".join(parts)


def outline_of(item, layer):
    shape = pcbnew.SHAPE_POLY_SET()
    item.TransformShapeToPolygon(shape, layer, 0, MAX_ERROR, pcbnew.ERROR_INSIDE)
    return poly_path(shape)


outline = pcbnew.SHAPE_POLY_SET()
board.GetBoardPolygonOutlines(outline, True)
box = outline.BBox()
geometry = {"board": [mm(box.GetLeft()), mm(box.GetTop()), mm(box.GetRight()), mm(box.GetBottom())],
            "parts": {}, "nets": {net: {"top": [], "bottom": [], "inner": []} for net in wanted}}

for footprint in board.GetFootprints():
    corners = []
    for pad in footprint.Pads():
        pad_box = pad.GetBoundingBox()
        corners += [(mm(pad_box.GetLeft()), mm(pad_box.GetTop())), (mm(pad_box.GetRight()), mm(pad_box.GetBottom()))]
        if pad.GetNetname() in wanted:
            for layer, side in SIDES.items():
                if pad.IsOnLayer(layer):
                    geometry["nets"][pad.GetNetname()][side].append(outline_of(pad, layer))
    if footprint.GetReference() and corners:
        geometry["parts"][footprint.GetReference()] = [
            min(x for x, _ in corners), min(y for _, y in corners),
            max(x for x, _ in corners), max(y for _, y in corners),
            SIDES.get(footprint.GetLayer(), "top")]

for track in board.GetTracks():
    net = track.GetNetname()
    if net not in wanted:
        continue
    if track.GetClass() == "PCB_VIA":
        for side in SIDES.values():
            geometry["nets"][net][side].append(outline_of(track, pcbnew.F_Cu))
        continue
    side = SIDES.get(track.GetLayer())
    if side:
        geometry["nets"][net][side].append(outline_of(track, track.GetLayer()))
        continue
    start, end = track.GetStart(), track.GetEnd()
    geometry["nets"][net]["inner"].append(f"M{mm(start.x):.3f},{mm(start.y):.3f} L{mm(end.x):.3f},{mm(end.y):.3f}")

print(json.dumps(geometry))
