"""Print board geometry as JSON, in mm with y down, for overlaying marks on the 3D photo.

Runs inside the KiCad flatpak (needs pcbnew). Usage: board_geometry.py <board.kicad_pcb> [net ...]
Output: {"board": [x0, y0, x1, y1], "parts": {ref: [x0, y0, x1, y1, "top"|"bottom"]},
         "nets": {name: {"top": [svg path d, ...], "bottom": [...], "top-zone": [...], "bottom-zone": [...]}}}
for the nets asked for. Copper pours go to the -zone lists so they can be drawn fainter than tracks and pads.
"""
import json
import sys

import pcbnew

board = pcbnew.LoadBoard(sys.argv[1])
wanted = set(sys.argv[2:])
SIDES = {pcbnew.F_Cu: "top", pcbnew.B_Cu: "bottom"}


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


outline = pcbnew.SHAPE_POLY_SET()
board.GetBoardPolygonOutlines(outline, True)
box = outline.BBox()
geometry = {"board": [mm(box.GetLeft()), mm(box.GetTop()), mm(box.GetRight()), mm(box.GetBottom())],
            "parts": {}, "nets": {net: {"top": [], "bottom": [], "top-zone": [], "bottom-zone": []} for net in wanted}}

for footprint in board.GetFootprints():
    corners = []
    for pad in footprint.Pads():
        pad_box = pad.GetBoundingBox()
        corners += [(mm(pad_box.GetLeft()), mm(pad_box.GetTop())), (mm(pad_box.GetRight()), mm(pad_box.GetBottom()))]
        if pad.GetNetname() not in wanted:
            continue
        for layer, side in SIDES.items():
            if pad.IsOnLayer(layer):
                shape = pcbnew.SHAPE_POLY_SET()
                pad.TransformShapeToPolygon(shape, layer, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
                geometry["nets"][pad.GetNetname()][side].append(poly_path(shape))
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
        x, y, radius = mm(track.GetPosition().x), mm(track.GetPosition().y), mm(track.GetWidth(pcbnew.F_Cu)) / 2
        circle = f"M{x - radius:.3f},{y:.3f} a{radius:.3f},{radius:.3f} 0 1,0 {2 * radius:.3f},0 a{radius:.3f},{radius:.3f} 0 1,0 {-2 * radius:.3f},0Z"
        geometry["nets"][net]["top"].append(circle)
        geometry["nets"][net]["bottom"].append(circle)
        continue
    side = SIDES.get(track.GetLayer())
    if side is None:
        continue
    shape = pcbnew.SHAPE_POLY_SET()
    track.TransformShapeToPolygon(shape, track.GetLayer(), 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
    geometry["nets"][net][side].append(poly_path(shape))

for zone in board.Zones():
    if zone.GetNetname() not in wanted:
        continue
    for layer, side in SIDES.items():
        if zone.IsOnLayer(layer):
            geometry["nets"][zone.GetNetname()][f"{side}-zone"].append(poly_path(zone.GetFilledPolysList(layer)))

print(json.dumps(geometry))
