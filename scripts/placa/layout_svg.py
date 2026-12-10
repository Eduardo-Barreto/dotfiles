"""Draw a KiCad board as SVG with chosen nets and components highlighted and everything else dimmed.

Runs inside the KiCad flatpak (needs pcbnew). Usage:
  layout_svg.py <board.kicad_pcb> <out.svg> <top|bottom> <json list of nets> <json list of refs>
Prints a JSON map {ref: [x0, y0, x1, y1]} and {"net:<name>": [...]} with boxes in SVG units (mm), for cropping and notes.
"""
import json
import sys

import pcbnew

COLORS = {
    "board": "#0f2a1d", "outline": "#9fb8a8",
    "near": "#c8a24a", "far": "#4f6fa8", "via": "#c9c9c9",
    "body": "#d9e2dc", "label": "#e8efe9",
    "hot": "#ff7a1a", "hot_comp": "#ffd43b",
}

board_path, out_path, side, nets_arg, refs_arg = sys.argv[1:6]
hot_nets = set(json.loads(nets_arg))
hot_refs = set(json.loads(refs_arg))
board = pcbnew.LoadBoard(board_path)
near_layer, far_layer = (pcbnew.F_Cu, pcbnew.B_Cu) if side == "top" else (pcbnew.B_Cu, pcbnew.F_Cu)
mirror = -1 if side == "bottom" else 1
boxes = {}


def mm(value):
    return pcbnew.ToMM(value)


def point(vector):
    return mirror * mm(vector.x), mm(vector.y)


def grow(key, x, y):
    box = boxes.setdefault(key, [x, y, x, y])
    box[0], box[1], box[2], box[3] = min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y)


def poly_path(poly_set, key=None):
    """SVG path data for every outline and hole of a SHAPE_POLY_SET."""
    parts = []
    for index in range(poly_set.OutlineCount()):
        chains = [poly_set.Outline(index)] + [poly_set.Hole(index, h) for h in range(poly_set.HoleCount(index))]
        for chain in chains:
            points = [point(chain.CPoint(i)) for i in range(chain.PointCount())]
            if key:
                for x, y in points:
                    grow(key, x, y)
            parts.append("M" + " L".join(f"{x:.3f},{y:.3f}" for x, y in points) + "Z")
    return " ".join(parts)


def copper_style(net, layer):
    if net in hot_nets:
        return f'fill="{COLORS["hot"]}" stroke="{COLORS["hot"]}"', "hot"
    colour = COLORS["near"] if layer == near_layer else COLORS["far"]
    opacity = 0.2 if hot_nets or hot_refs else (0.9 if layer == near_layer else 0.45)
    return f'fill="{colour}" stroke="{colour}" opacity="{opacity}"', "cold"


layers = {"far": [], "near": [], "hot": [], "bodies": [], "labels": []}
outline = pcbnew.SHAPE_POLY_SET()
board.GetBoardPolygonOutlines(outline, True)
edge = poly_path(outline, "board")

for zone in board.Zones():
    for layer in (far_layer, near_layer):
        if not zone.IsOnLayer(layer):
            continue
        style, heat = copper_style(zone.GetNetname(), layer)
        key = f"net:{zone.GetNetname()}" if heat == "hot" else None
        path = poly_path(zone.GetFilledPolysList(layer), key)
        bucket = "hot" if heat == "hot" else ("near" if layer == near_layer else "far")
        layers[bucket].append(f'<path d="{path}" {style} stroke-width="0" fill-rule="evenodd"/>')

for track in board.GetTracks():
    net = track.GetNetname()
    if track.GetClass() == "PCB_VIA":
        x, y = point(track.GetPosition())
        style, heat = copper_style(net, near_layer)
        radius = mm(track.GetWidth(near_layer)) / 2
        if heat == "hot":
            grow(f"net:{net}", x, y)
        layers["hot" if heat == "hot" else "near"].append(f'<circle cx="{x:.3f}" cy="{y:.3f}" r="{radius:.3f}" {style} stroke-width="0"/>')
        continue
    layer = track.GetLayer()
    if layer not in (near_layer, far_layer):
        continue
    style, heat = copper_style(net, layer)
    (x0, y0), (x1, y1) = point(track.GetStart()), point(track.GetEnd())
    if heat == "hot":
        grow(f"net:{net}", x0, y0)
        grow(f"net:{net}", x1, y1)
    if track.GetClass() == "PCB_ARC":
        xm, ym = point(track.GetMid())
        shape = f'<path d="M{x0:.3f},{y0:.3f} Q{2 * xm - (x0 + x1) / 2:.3f},{2 * ym - (y0 + y1) / 2:.3f} {x1:.3f},{y1:.3f}" fill="none"'
    else:
        shape = f'<line x1="{x0:.3f}" y1="{y0:.3f}" x2="{x1:.3f}" y2="{y1:.3f}"'
    style = style.replace('fill="', 'data-fill="')
    bucket = "hot" if heat == "hot" else ("near" if layer == near_layer else "far")
    layers[bucket].append(f'{shape} {style} stroke-width="{mm(track.GetWidth()):.3f}" stroke-linecap="round"/>')

for footprint in board.GetFootprints():
    ref = footprint.GetReference()
    on_near = footprint.GetLayer() == near_layer
    for pad in footprint.Pads():
        for layer in (far_layer, near_layer):
            if not pad.IsOnLayer(layer):
                continue
            shape = pcbnew.SHAPE_POLY_SET()
            pad.TransformShapeToPolygon(shape, layer, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
            style, heat = copper_style(pad.GetNetname(), layer)
            key = f"net:{pad.GetNetname()}" if heat == "hot" else None
            bucket = "hot" if heat == "hot" else ("near" if layer == near_layer else "far")
            layers[bucket].append(f'<path d="{poly_path(shape, key)}" {style} stroke-width="0"/>')
    if not ref or not on_near:
        continue
    corners = []
    for pad in footprint.Pads():
        pad_box = pad.GetBoundingBox()
        corners += [(mirror * mm(pad_box.GetLeft()), mm(pad_box.GetTop())),
                    (mirror * mm(pad_box.GetRight()), mm(pad_box.GetBottom()))]
    if not corners:
        continue
    margin = 0.25
    x0, x1 = min(x for x, _ in corners) - margin, max(x for x, _ in corners) + margin
    y0, y1 = min(y for _, y in corners) - margin, max(y for _, y in corners) + margin
    grow(ref, x0, y0)
    grow(ref, x1, y1)
    hot = ref in hot_refs
    colour = COLORS["hot_comp"] if hot else COLORS["body"]
    opacity = 1 if hot or not (hot_nets or hot_refs) else 0.35
    width = 0.25 if hot else 0.08
    layers["bodies"].append(f'<rect x="{x0:.3f}" y="{y0:.3f}" width="{x1 - x0:.3f}" height="{y1 - y0:.3f}" fill="none" stroke="{colour}" stroke-width="{width}" opacity="{opacity}" rx="0.2"/>')
    size = max(0.45, min(1.0, min(x1 - x0, y1 - y0) * 0.45))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    layers["labels"].append(f'<text x="{cx:.3f}" y="{cy:.3f}" font-size="{size:.2f}" fill="{COLORS["hot_comp"] if hot else COLORS["label"]}" opacity="{opacity}" text-anchor="middle" dominant-baseline="central" font-family="DejaVu Sans" font-weight="bold" paint-order="stroke" stroke="#000" stroke-width="{size * 0.18:.3f}">{ref}</text>')

x0, y0, x1, y1 = boxes["board"]
pad_mm = 1.0
view = f"{x0 - pad_mm:.3f} {y0 - pad_mm:.3f} {x1 - x0 + 2 * pad_mm:.3f} {y1 - y0 + 2 * pad_mm:.3f}"
svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}" width="{(x1 - x0 + 2 * pad_mm) * 40:.0f}" height="{(y1 - y0 + 2 * pad_mm) * 40:.0f}">',
       f'<rect x="{x0 - pad_mm}" y="{y0 - pad_mm}" width="{x1 - x0 + 2 * pad_mm}" height="{y1 - y0 + 2 * pad_mm}" fill="#0b0f0d"/>',
       f'<path d="{edge}" fill="{COLORS["board"]}" stroke="{COLORS["outline"]}" stroke-width="0.15" fill-rule="evenodd"/>']
for bucket in ("far", "near", "hot", "bodies", "labels"):
    svg.append(f'<g id="{bucket}">' + "".join(layers[bucket]) + "</g>")
svg.append("</svg>")
with open(out_path, "w") as out:
    out.write("\n".join(svg))
print(json.dumps(boxes))
