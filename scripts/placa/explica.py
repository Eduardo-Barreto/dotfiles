"""Build a step-by-step HTML explanation of a board from a JSON script, for html_render in the T3 chat.

Script (JSON):
  {"placa": "~/hardwares/gl_utilities_water_hw@cc95eed", "nome": "Water & Gas XL · Rev14",
   "pergunta": "De onde vem a energia do EFR32?",
   "resposta": "one or two sentences with the answer",
   "passos": [{"rotulo": "Bateria", "titulo": "...", "texto": "... {U2} ... {net:VEFP} ...",
               "nets": ["+3.65V"], "comps": ["U2"], "notas": {"U2": "entra 3,65 V", "net:VEFP": "..."},
               "folha": "PMIC", "trilha": ["VEFP"]}],
   "fazer": ["optional checklist of what to do, measure or check"]}

Each step shows the real schematic cropped and recoloured to the chat theme, with the marks lit, next to the 3D render
of the board with the same parts lit and the rest dimmed. "trilha" (optional) also lights the tracks, pads and vias of
those nets on the photo and widens the crop to fit the whole route; leave it out unless the route itself is the point.
"""
import base64
import html
import io
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import svgelements

SVG_NS = "http://www.w3.org/2000/svg"
SCH_ASPECT = 1.25
PHOTO_ASPECT = 0.8
PHOTO_PX_PER_MM = 24

STYLE = """
.px{--ink:var(--foreground,#f5f5f2);--soft:var(--muted-foreground,#a2a299);--line:color-mix(in oklab,var(--foreground,#f5f5f2) 34%,transparent);
--faint:color-mix(in oklab,var(--foreground,#f5f5f2) 10%,transparent);--surface:var(--card,#262625);--edge:var(--border,#383836);
--hot:var(--primary,#df7e5a);--hot-ink:var(--primary-foreground,#1f1f1e);--hot-soft:color-mix(in oklab,var(--hot) 20%,transparent);
--r:var(--radius,10px);--ease:cubic-bezier(.23,1,.32,1);font-family:var(--font-sans,"Geist","Inter",system-ui,sans-serif);color:var(--ink);
-webkit-font-smoothing:antialiased;display:flex;flex-direction:column;gap:28px;padding:4px 0 8px}
.px *{box-sizing:border-box}
.px .mono{font-family:var(--font-mono,"Geist Mono","JetBrains Mono",monospace)}
.px header{display:flex;flex-direction:column;gap:10px}
.px .eyebrow{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--soft);margin:0}
.px h1{font-size:26px;line-height:1.15;letter-spacing:-.02em;font-weight:600;margin:0;text-wrap:balance}
.px .answer{font-size:16px;line-height:1.55;margin:0;color:var(--ink);max-width:62ch}
.px .flow{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:4px 0 0;padding:0;list-style:none}
.px .flow li{display:flex;align-items:center;gap:6px;font-size:13px;color:var(--soft)}
.px .flow li+li::before{content:"";width:18px;height:1px;background:var(--line)}
.px .flow a{display:inline-flex;align-items:center;gap:6px;padding:5px 10px 5px 6px;border:1px solid var(--edge);border-radius:999px;
color:var(--ink);text-decoration:none;transition:border-color .2s var(--ease),background .2s var(--ease)}
.px .flow a:hover{border-color:var(--hot);background:var(--hot-soft)}
.px .n{display:inline-grid;place-items:center;width:20px;height:20px;border-radius:999px;background:var(--faint);
font-size:11px;font-weight:600;color:var(--ink);flex:none}
.px .step{display:flex;flex-direction:column;gap:12px;scroll-margin-top:12px}
.px .step-head{display:flex;align-items:center;gap:10px}
.px .step-head .n{width:24px;height:24px;font-size:12px;background:var(--hot);color:var(--hot-ink)}
.px h2{font-size:18px;line-height:1.25;letter-spacing:-.01em;font-weight:600;margin:0}
.px .step p{font-size:15px;line-height:1.55;margin:0;max-width:66ch;color:var(--ink)}
.px .chip{font:inherit;font-family:var(--font-mono,"Geist Mono",monospace);font-size:.86em;padding:1px 7px;border-radius:6px;
border:1px solid var(--edge);background:var(--surface);color:var(--ink);cursor:default;white-space:nowrap;
transition:border-color .2s var(--ease),background .2s var(--ease)}
.px .chip.net{color:var(--hot);border-color:color-mix(in oklab,var(--hot) 45%,transparent);background:var(--hot-soft)}
.px .chip:hover{border-color:var(--hot)}
.px .views{display:grid;grid-template-columns:1.55fr 1fr;gap:8px}
@media (max-width:560px){.px .views{grid-template-columns:1fr}}
.px figure{margin:0;border:1px solid var(--edge);border-radius:var(--r);overflow:hidden;background:var(--surface);
display:flex;flex-direction:column}
.px figure svg{display:block;width:100%;height:auto;flex:1}
.px figcaption{font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--soft);padding:8px 12px;border-top:1px solid var(--edge)}
.px .sch text{fill:var(--soft)}
.px .sch [stroke]:not([stroke=none]){stroke:var(--line)}
.px .sch [fill="#000080"]:not(text),.px .sch [fill="#000000"]:not(text),.px .sch [fill="#800000"]:not(text),.px .sch [fill="#0000ff"]:not(text){fill:var(--line)}
.px .sch [fill="#ffffb0"],.px .sch [fill="#ffff80"],.px .sch [fill="#ffff96"],.px .sch [fill="#ffcc78"],.px .sch [fill="#80ff80"],.px .sch [fill="#f2f0d8"]{fill:var(--faint)}
.px .sch [fill="#fffcf8"],.px .sch [fill="#f8fcff"],.px .sch [fill="#e0ddd7"]{fill:none}
.px .sch .dim{opacity:.38}
.px .sch .part [stroke]:not([stroke=none]){stroke:var(--ink)}
.px .sch .part text{fill:var(--ink)}
.px .sch .part [fill="#ffffb0"],.px .sch .part [fill="#ffff80"]{fill:var(--hot-soft)}
.px .sch .hot [stroke]:not([stroke=none]),.px .sch [stroke].hot{stroke:var(--hot);stroke-width:22px}
.px .sch .hot text,.px .sch text.hot{fill:var(--hot);font-weight:700}
.px .sch .hot [fill="#000080"]:not(text),.px .sch .hot [fill="#000000"]:not(text){fill:var(--hot)}
.px .tag rect{fill:var(--hot)}
.px .tag text{fill:var(--hot-ink);font-weight:600;font-family:var(--font-sans,"Geist",system-ui,sans-serif)}
.px .shade{fill:#000;opacity:.62}
.px .ring{fill:none;stroke:var(--hot)}
.px .cu{fill:var(--hot);fill-opacity:.5;stroke:var(--hot);stroke-linejoin:round}
.px .cu-in{fill:none;stroke:var(--hot);stroke-linecap:round}
.px [data-ref]{transition:opacity .2s var(--ease),filter .2s var(--ease)}
.px .step.ping [data-ref]:not(.lit){opacity:.25}
.px .todo{border:1px solid var(--edge);border-radius:var(--r);padding:16px;display:flex;flex-direction:column;gap:10px}
.px .todo h2{font-size:15px}
.px .todo ol{margin:0;padding:0;list-style:none;display:flex;flex-direction:column;gap:8px;counter-reset:t}
.px .todo li{display:flex;gap:10px;font-size:15px;line-height:1.5;counter-increment:t}
.px .todo li::before{content:counter(t);flex:none;display:inline-grid;place-items:center;width:20px;height:20px;margin-top:2px;
border-radius:6px;border:1px solid var(--edge);font-size:11px;font-weight:600;color:var(--soft)}
.px .proof{font-size:12px;color:var(--soft);display:flex;flex-wrap:wrap;gap:6px 14px;margin:0}
.px .proof span{display:inline-flex;align-items:center;gap:6px}
.px .proof span::before{content:"";width:6px;height:6px;border-radius:999px;background:var(--success,#7fb890)}
.px .proof span.bad::before{background:var(--destructive,#de6f62)}
@media (prefers-reduced-motion:reduce){.px *{transition:none!important}}
"""

SCRIPT = """
document.querySelectorAll('.px .chip[data-ref]').forEach(chip=>{
  const step=chip.closest('.step');const ref=chip.dataset.ref;
  if(!step)return;
  const marks=[...step.querySelectorAll('svg [data-ref]')].filter(m=>m.dataset.ref===ref);
  if(!marks.length)return;
  chip.addEventListener('mouseenter',()=>{marks.forEach(m=>m.classList.add('lit'));step.classList.add('ping')});
  chip.addEventListener('mouseleave',()=>{marks.forEach(m=>m.classList.remove('lit'));step.classList.remove('ping')});
});
"""


def esc(text):
    return html.escape(str(text), quote=True)


def fit(box, aspect, minimum, limit):
    """Grow a box to the given width/height aspect and minimum size, then shift it inside limit."""
    x0, y0, x1, y1 = box
    width, height = max(x1 - x0, minimum), max(y1 - y0, minimum / aspect)
    if width / height < aspect:
        width = height * aspect
    else:
        height = width / aspect
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    lx0, ly0, lx1, ly1 = limit
    width, height = min(width, lx1 - lx0), min(height, ly1 - ly0)
    x0 = min(max(cx - width / 2, lx0), lx1 - width)
    y0 = min(max(cy - height / 2, ly0), ly1 - height)
    return [x0, y0, x0 + width, y0 + height]


def union(boxes, margin):
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [min(b[0] for b in boxes) - margin, min(b[1] for b in boxes) - margin,
            max(b[2] for b in boxes) + margin, max(b[3] for b in boxes) + margin]


def tag(x, y, text, size):
    """A filled label pill whose left edge sits at (x, y - size)."""
    width = size * (0.58 * len(text) + 1.1)
    return (f'<g class="tag"><rect x="{x:.2f}" y="{y - size * 1.6:.2f}" width="{width:.2f}" height="{size * 1.6:.2f}" '
            f'rx="{size * 0.5:.2f}"/><text x="{x + size * 0.55:.2f}" y="{y - size * 0.45:.2f}" '
            f'font-size="{size:.2f}">{esc(text)}</text></g>')


def chips(text):
    """Turn {REF} and {net:NAME} in step text into chips that light the matching marks."""
    def chip(match):
        ref = match.group(1)
        is_net = ref.startswith("net:")
        return f'<span class="chip{" net" if is_net else ""}" data-ref="{esc(ref)}">{esc(ref[4:] if is_net else ref)}</span>'
    return re.sub(r"\{([^{}]+)\}", chip, esc(text).replace("&#x27;", "'"))


class Sheets:
    """Schematic sheets of one prepared board, with each item's box in sheet units, parsed once."""

    def __init__(self, cache):
        self.ids = json.loads((cache / "svg-ids.json").read_text())
        self.paths = sorted((cache / "sheets").glob("*.svg"))
        self.parsed = {}

    def load(self, sheet):
        if sheet not in self.parsed:
            text = sheet.read_text()
            root = ET.fromstring(text)
            drawing = svgelements.SVG.parse(io.StringIO(text), reify=True)
            scale = float(root.get("viewBox").split()[2]) / float(drawing.width)
            boxes = {}
            for element in drawing.elements():
                element_id = getattr(element, "id", None)
                box = element.bbox() if element_id and hasattr(element, "bbox") else None
                if box:
                    boxes[element_id] = [v * scale for v in box]
            self.parsed[sheet] = (root, boxes)
        return self.parsed[sheet]

    def pick(self, nets, comps, wanted):
        """The sheet named by `wanted`, else the one holding most of the marked parts and nets."""
        if wanted:
            return next(s for s in self.paths if wanted.lower() in s.stem.lower())
        def score(sheet):
            text = sheet.read_text()
            parts = sum(1 for c in comps for s, _ in self.ids["components"].get(c, []) if s == sheet.stem)
            wires = sum(1 for n in nets for i in self.ids["nets"].get(n, []) if f'id="{i}"' in text)
            return parts * 100 + wires
        return max(self.paths, key=score)

    def render(self, step):
        """Crop, recolour and mark one sheet for a step. Returns (svg markup, sheet name)."""
        nets, comps, notes = step.get("nets", []), step.get("comps", []), step.get("notas", {})
        comps = list(dict.fromkeys([*comps, *(k for k in notes if not k.startswith("net:"))]))
        nets = list(dict.fromkeys([*nets, *(k[4:] for k in notes if k.startswith("net:"))]))
        sheet = self.pick(nets, comps, step.get("folha"))
        root, boxes = self.load(sheet)
        part_ids = {c: [i for s, i in self.ids["components"].get(c, []) if s == sheet.stem] for c in comps}
        net_ids = {n: [i for i in self.ids["nets"].get(n, []) if i in boxes] for n in nets}
        marks = {c: union([boxes.get(i) for i in ids], 0) for c, ids in part_ids.items()}
        marks.update({f"net:{n}": union([boxes.get(i) for i in ids], 0) for n, ids in net_ids.items()})
        view_width, view_height = [float(v) for v in root.get("viewBox").split()[2:]]
        part_marks = [marks[c] for c in comps if marks.get(c)]
        net_marks = [m for key, m in marks.items() if key.startswith("net:") and m]
        focus = union(part_marks or net_marks, view_width * 0.02) or [0, 0, view_width, view_height]
        crop = fit(focus, SCH_ASPECT, view_width * 0.26, [0, 0, view_width, view_height])

        scene = root.find(f".//{{{SVG_NS}}}g[@id='scene']")
        items = root.find(f".//{{{SVG_NS}}}g[@id='DocumentItemsGroup']")
        lit = {i for ids in [*part_ids.values(), *net_ids.values()] for i in ids}
        ref_of = {i: c for c, ids in part_ids.items() for i in ids}
        ref_of.update({i: f"net:{n}" for n, ids in net_ids.items() for i in ids})
        kept = []
        for group in items:
            box = boxes.get(group.get("id"))
            if box and (box[2] < crop[0] or box[0] > crop[2] or box[3] < crop[1] or box[1] > crop[3]):
                continue
            group = ET.fromstring(ET.tostring(group))
            inner_ids = {node.get("id") for node in group.iter()}
            if not inner_ids & lit:
                group.set("class", "dim")
            for node in group.iter():
                node_id = node.get("id")
                if node_id in ref_of:
                    is_net = ref_of[node_id].startswith("net:")
                    node.set("class", "hot" if is_net else "part")
                    node.set("data-ref", ref_of[node_id])
                node.attrib.pop("id", None)
            kept.append(ET.tostring(group, encoding="unicode").replace(f' xmlns="{SVG_NS}"', ""))

        scene_attributes = " ".join(f'{key}="{esc(value)}"' for key, value in scene.attrib.items() if key != "id")
        size = crop[2] - crop[0]
        labels = []
        for target, text in notes.items():
            box = marks.get(target)
            if box:
                labels.append(tag(box[0], box[1] - size * 0.012, text, size * 0.028))
        markup = (f'<svg class="sch" viewBox="{crop[0]:.1f} {crop[1]:.1f} {size:.1f} {crop[3] - crop[1]:.1f}" '
                  f'role="img" aria-label="esquema"><g {scene_attributes}>{"".join(kept)}</g>'
                  f'{"".join(labels)}</svg>')
        return markup, re.sub(r"^\[\d+\]\s*", "", sheet.stem).split("_")[-1]


class Photo:
    """3D renders of one prepared board, top and bottom, with mm <-> image mapping."""

    def __init__(self, cache, kicad):
        self.cache, self.kicad = cache, kicad
        self.renders = {}

    def image(self, side):
        if side not in self.renders:
            png = self.cache / f"render-{side}.png"
            webp = self.cache / f"render-{side}.webp"
            if not webp.exists():
                self.kicad("kicad-cli", "pcb", "render", "-o", str(png), "-w", "1400", "-h", "2000", "--side", side,
                           "--quality", "high", "--background", "transparent", str(self.cache / "board.kicad_pcb"))
                bounds = subprocess.run(["magick", str(png), "-alpha", "extract", "-threshold", "50%", "-format", "%@", "info:"],
                                        check=True, capture_output=True, text=True).stdout
                subprocess.run(["magick", str(png), "-crop", bounds, "+repage", "-quality", "82", str(webp)], check=True)
                png.unlink()
            self.renders[side] = base64.b64encode(webp.read_bytes()).decode()
        return self.renders[side]

    def defs(self, board):
        x0, y0, x1, y1 = board
        return "".join(f'<image id="photo-{side}" href="data:image/webp;base64,{data}" x="{x0}" y="{y0}" '
                       f'width="{x1 - x0}" height="{y1 - y0}" preserveAspectRatio="none"/>'
                       for side, data in self.renders.items())


def path_box(d, flip):
    """Bounding box [x0, y0, x1, y1] of an SVG path made of absolute M/L points, with x passed through flip."""
    xs, ys = zip(*((flip(float(x)), float(y)) for x, y in re.findall(r"(-?[\d.]+),(-?[\d.]+)", d)))
    return [min(xs), min(ys), max(xs), max(ys)]


def board_view(step, geometry, photo):
    """3D render cropped around the step's parts and "trilha" routes, everything dimmed except what is lit."""
    notes = step.get("notas", {})
    comps = [c for c in dict.fromkeys([*step.get("comps", []), *(k for k in notes if not k.startswith("net:"))])
             if c in geometry["parts"]]
    routes = [n for n in step.get("trilha", []) if n in geometry["nets"]]
    sides = [geometry["parts"][c][4] for c in comps]
    if sides:
        side = "bottom" if all(s == "bottom" for s in sides) else "top"
    else:
        copper_count = {s: sum(len(geometry["nets"][n][s]) for n in routes) for s in ("top", "bottom")}
        side = "bottom" if copper_count["bottom"] > copper_count["top"] else "top"
    photo.image(side)
    x0, y0, x1, y1 = geometry["board"]
    flip = (lambda x: x0 + x1 - x) if side == "bottom" else (lambda x: x)
    part_boxes = {c: [min(flip(b[0]), flip(b[2])), b[1], max(flip(b[0]), flip(b[2])), b[3]]
                  for c in comps for b in [geometry["parts"][c]]}
    copper = [(n, d) for n in routes for d in geometry["nets"][n][side]]
    inner = [(n, d) for n in routes for d in geometry["nets"][n]["inner"]]
    copper_boxes = [path_box(d, flip) for _, d in [*copper, *inner]]
    focus = union([*part_boxes.values(), *copper_boxes], 2.5) or [x0, y0, x1, y1]
    crop = fit(focus, PHOTO_ASPECT, 14, [x0, y0, x1, y1])
    size = crop[2] - crop[0]

    holes = "".join(f'<rect x="{b[0] - 0.6:.2f}" y="{b[1] - 0.6:.2f}" width="{b[2] - b[0] + 1.2:.2f}" '
                    f'height="{b[3] - b[1] + 1.2:.2f}" rx="0.8" fill="#000"/>' for b in part_boxes.values())
    rings = "".join(f'<rect class="ring" data-ref="{esc(c)}" x="{b[0] - 0.6:.2f}" y="{b[1] - 0.6:.2f}" '
                    f'width="{b[2] - b[0] + 1.2:.2f}" height="{b[3] - b[1] + 1.2:.2f}" rx="0.8" '
                    f'stroke-width="{size * 0.008:.3f}"/>' for c, b in part_boxes.items())
    labels = "".join(tag(b[0] - 0.6, b[1] - 0.9, f"{c} · {notes[c]}" if c in notes else c, size * 0.032)
                     for c, b in part_boxes.items())
    mirror = f' transform="translate({x0 + x1} 0) scale(-1 1)"' if side == "bottom" else ""
    copper_holes = "".join([*(f'<path d="{d}" fill="#000" stroke="#000" stroke-width="0.4"/>' for _, d in copper),
                            *(f'<path d="{d}" fill="none" stroke="#000" stroke-width="0.9" stroke-linecap="round"/>'
                              for _, d in inner)])
    copper_lit = "".join(f'<path class="cu" data-ref="net:{esc(n)}" d="{d}" stroke-width="{size * 0.003:.3f}"/>'
                         for n, d in copper)
    copper_lit += "".join(f'<path class="cu-in" data-ref="net:{esc(n)}" d="{d}" stroke-width="{size * 0.009:.3f}" '
                          f'stroke-dasharray="{size * 0.018:.3f} {size * 0.012:.3f}"/>' for n, d in inner)
    caption = f'placa · lado {"de baixo" if side == "bottom" else "de cima"}' + (" · tracejado = camada interna" if inner else "")
    mask_id = f"spot-{id(step)}"
    return (f'<svg class="pcb" viewBox="{crop[0]:.2f} {crop[1]:.2f} {size:.2f} {crop[3] - crop[1]:.2f}" role="img" '
            f'aria-label="placa, lado {"de baixo" if side == "bottom" else "de cima"}">'
            f'<defs><mask id="{mask_id}"><rect x="{x0 - 5}" y="{y0 - 5}" width="{x1 - x0 + 10}" height="{y1 - y0 + 10}" fill="#fff"/>'
            f'{holes}<g{mirror}>{copper_holes}</g></mask></defs><use href="#photo-{side}"/>'
            f'<rect class="shade" x="{x0 - 5}" y="{y0 - 5}" width="{x1 - x0 + 10}" height="{y1 - y0 + 10}" mask="url(#{mask_id})"/>'
            f'<g{mirror}>{copper_lit}</g>{rings}{labels}</svg>'), caption


def build(script, cache, kicad, out):
    sheets = Sheets(cache)
    photo = Photo(cache, kicad)
    steps = script["passos"]
    routes = sorted({n for step in steps for n in step.get("trilha", [])})
    geometry = json.loads(kicad("python3", str(Path(__file__).parent / "board_geometry.py"), str(cache / "board.kicad_pcb"),
                                *routes))
    check = json.loads((cache / "check.json").read_text()) if (cache / "check.json").exists() else {}

    sections = []
    for number, step in enumerate(steps, 1):
        schematic, sheet_name = sheets.render(step)
        board, board_caption = board_view(step, geometry, photo)
        sections.append(
            f'<section class="step" id="passo-{number}"><div class="step-head"><span class="n">{number}</span>'
            f'<h2>{esc(step["titulo"])}</h2></div><p>{chips(step.get("texto", ""))}</p>'
            f'<div class="views"><figure>{schematic}<figcaption>esquema · {esc(sheet_name)}</figcaption></figure>'
            f'<figure>{board}<figcaption>{board_caption}</figcaption></figure></div></section>')

    flow = "".join(f'<li><a href="#passo-{n}"><span class="n">{n}</span>{esc(s.get("rotulo", s["titulo"]))}</a></li>'
                   for n, s in enumerate(steps, 1))
    todo = ""
    if script.get("fazer"):
        todo = ('<section class="todo"><h2>o que fazer</h2><ol>'
                + "".join(f"<li><span>{chips(item)}</span></li>" for item in script["fazer"]) + "</ol></section>")
    proof = ""
    if check:
        same_ok = check["same_on_board"] == check["schematic_nets"]
        open_ok = check["open_connections"] == 0
        proof = (f'<p class="proof mono"><span class="{"" if same_ok else "bad"}">esquema × placa: '
                 f'{check["same_on_board"]} de {check["schematic_nets"]} nets iguais</span>'
                 f'<span class="{"" if open_ok else "bad"}">cobre: {check["open_connections"]} ligações abertas</span>'
                 f'<span>{esc(cache.name)}</span></p>')
    page = (f"<!doctype html><html lang=\"pt-BR\"><head><meta charset=\"utf-8\"></head><body>"
            f'<div class="px"><style>{STYLE}</style><header><p class="eyebrow mono">{esc(script.get("nome", cache.name))}</p>'
            f'<h1>{esc(script["pergunta"])}</h1><p class="answer">{chips(script["resposta"])}</p>'
            f'<ol class="flow">{flow}</ol></header>{"".join(sections)}{todo}{proof}'
            f'<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>{photo.defs(geometry["board"])}</defs></svg>'
            f'<script>{SCRIPT}</script></div></body></html>')
    out.write_text(page)
    return out
