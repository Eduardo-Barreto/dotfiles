"""Read Group Link Altium boards from the terminal and draw them for the chat.

  placa abrir   <placa>                      nets, pins, schematic x board check and open copper, cached
  placa diff    <placa@a> <placa@b>          parts and nets that changed between two revisions
  placa esquema <placa> [marcas] [--folha F] the real schematic sheet, cropped around what is marked
  placa layout  <placa> [marcas] [--lado L]  the copper, with marked nets and parts lit and the rest dimmed
  placa foto    <placa> [--lado L]           3D render of the assembled board
  placa rabisco <script.py>                  a schemdraw sketch, for explaining a sub-circuit
  placa explica <roteiro.json>               step-by-step HTML explanation for the chat (see explica.py)

<placa> is a project folder or git repo, optionally `@commit` (default HEAD; working-tree edits are ignored).
Marks: --net NAME, --comp REF, --nota "REF=text" or --nota "net:NAME=text". Every image path is printed.
"""
import argparse
import functools
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import textwrap
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

import cairosvg
import olefile
import svgelements
from altium_monkey import AltiumDesign, AltiumSchDoc

TOOLS = Path(__file__).resolve().parent
CACHE = Path.home() / ".cache" / "placa"
SHOTS = CACHE / "shots"
SVG_NS = "http://www.w3.org/2000/svg"
KICAD_FLATPAK = "org.kicad.KiCad"
PNG_WIDTH = 1600
HOT_NET = "#f76707"
HOT_COMP = "#fab005"
BADGE = "#e03131"

CHECK = {}

ET.register_namespace("", SVG_NS)


@functools.cache
def native_kicad(command):
    """Return the system binary for a KiCad command when it can do the job, else None.

    The uv venv puts its own python3 first on PATH, so the system interpreter is looked up by absolute path.
    """
    if command == "kicad-cli":
        return shutil.which("kicad-cli")
    python = Path("/usr/bin/python3")
    probe = subprocess.run([python, "-c", "import pcbnew"], capture_output=True) if python.exists() else None
    return str(python) if probe and probe.returncode == 0 else None


def kicad(command, *args, timeout=None):
    """Run a KiCad binary, the system one when installed or else the one inside the user flatpak, and return its stdout."""
    native = native_kicad(command)
    argv = [native, *args] if native else ["flatpak", "run", "--user", f"--command={command}", KICAD_FLATPAK, *args]
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=timeout).stdout


def unembed_repeated_models(pcbdoc):
    """Mark every repeated embedded 3D model of a component as not embedded, in place.

    KiCad's Altium importer hangs on a component that embeds the same model twice (found by santi on a 2x16 header
    built from 8 copies of one STEP). Flipping MODEL.EMBED=TRUE to FALS keeps the record length, so the stream size holds.
    """
    ole = olefile.OleFileIO(str(pcbdoc), write_mode=True)
    stream = "ComponentBodies6/Data"
    body_records = bytearray(ole.openstream(stream).read())
    offset, seen, patched = 0, set(), 0
    while offset < len(body_records):
        length = int.from_bytes(body_records[offset + 1:offset + 5], "little")
        body = bytes(body_records[offset + 5:offset + 5 + length])
        component = int.from_bytes(body[7:9], "little")
        model = re.search(rb"MODEL\.NAME=([^|\x00]*)", body)
        key = (component, model.group(1) if model else b"")
        if b"MODEL.EMBED=TRUE" in body:
            if key in seen:
                start = offset + 5 + body.index(b"MODEL.EMBED=TRUE")
                body_records[start:start + 16] = b"MODEL.EMBED=FALS"
                patched += 1
            seen.add(key)
        offset += 5 + length
    ole.write_stream(stream, bytes(body_records))
    ole.close()
    return patched


def import_board(pcbdoc, board):
    """Convert a PcbDoc with kicad-cli, retrying on a patched copy if the importer hangs on repeated 3D models."""
    command = ["kicad-cli", "pcb", "import", "-o", str(board), str(pcbdoc)]
    try:
        kicad(*command, timeout=180)
        return
    except subprocess.TimeoutExpired:
        patched_copy = board.with_suffix(".PcbDoc")
        shutil.copy(pcbdoc, patched_copy)
        print(f"kicad-cli import hung; unembedded {unembed_repeated_models(patched_copy)} repeated 3D models and retried")
        command[-1] = str(patched_copy)
    except subprocess.CalledProcessError:
        if board.exists() and board.stat().st_size > 0:
            print("kicad-cli import exited with an error after saving the board; using the saved board")
            return
        raise
    kicad(*command, timeout=600)


def open_copper(board, output):
    """Run KiCad DRC and report only copper that should join but does not; the clearance rules are KiCad defaults."""
    report = output / "drc.json"
    kicad("kicad-cli", "pcb", "drc", "--format", "json", "--refill-zones", "-o", str(report), str(board))
    unconnected = json.loads(report.read_text())["unconnected_items"]
    CHECK["open_connections"] = len(unconnected)
    print(f"copper: {len(unconnected)} open connections")
    for item in unconnected:
        print(f"  open: {' <-> '.join(part['description'] for part in item['items'])}")


def records(schematic):
    """Yield every `|KEY=VALUE|...` record of a SchDoc FileHeader stream as a dict with upper-case keys."""
    raw = olefile.OleFileIO(schematic).openstream("FileHeader").read()
    offset = 0
    while offset + 4 <= len(raw):
        length = int.from_bytes(raw[offset:offset + 3], "little")
        offset += 4
        text = raw[offset:offset + length].rstrip(b"\0").decode("latin-1")
        offset += length
        yield {pair.split("=", 1)[0].upper(): pair.split("=", 1)[1] for pair in text.split("|") if "=" in pair}


def sheet_components(schematic):
    """Return {index: component} for a SchDoc, each with designator, active part, svg id, params and pins."""
    sheet = list(records(schematic))[1:]
    components = {index: {"part": r.get("CURRENTPARTID", "1"), "svg_id": r.get("UNIQUEID", ""), "params": {}, "pins": []}
                  for index, r in enumerate(sheet) if r.get("RECORD") == "1"}
    for r in sheet:
        owner = components.get(int(r.get("OWNERINDEX", -1)))
        if owner is None:
            continue
        if r.get("RECORD") == "34":
            owner["designator"] = r.get("TEXT", "?")
        if r.get("RECORD") == "41":
            owner["params"][r.get("NAME", "").upper()] = r.get("TEXT", "")
        if r.get("RECORD") == "2" and r.get("OWNERPARTID", "1") in ("-1", owner["part"]):
            owner["pins"].append((r.get("DESIGNATOR", "?"), r.get("NAME", "")))
    return components


def compare(prjpcb, board_nets):
    """Print how many schematic nets have exactly the same pins on the board, and list the ones that differ."""
    pin_key = lambda ref, pin: f"{ref.upper()}.{pin.upper()}"
    board = {frozenset(pin_key(*p) for p in pins): net for net, pins in board_nets.items() if net != "(unconnected)"}
    board_pins = set().union(*board)
    netlist = AltiumDesign.from_prjpcb(str(prjpcb)).to_netlist()
    schematic = {}
    for net in netlist.nets:
        pins = frozenset(pin_key(t.designator, t.pin) for t in net.terminals) & board_pins
        if pins:
            schematic[pins] = net.name
    same = set(schematic) & set(board)
    CHECK["schematic_nets"], CHECK["same_on_board"] = len(schematic), len(same)
    print(f"schematic vs board: {len(same)} of {len(schematic)} schematic nets have the same pins on the board")
    for pins in set(schematic) - same:
        print(f"  differs: schematic {schematic[pins]} {sorted(pins)}")
    for pins in set(board) - same:
        print(f"  differs: board {board[pins]} {sorted(pins)}")
    return {net.name: net.graphical.wires + net.graphical.labels + net.graphical.power_ports + net.graphical.ports
            + net.graphical.junctions + net.graphical.sheet_entries + [p.svg_id for p in net.graphical.pins]
            for net in netlist.nets}


def main_board(prjpcb):
    """Return the PcbDoc named like the project, or else the first one the project file lists."""
    same_name = prjpcb.with_suffix(".PcbDoc")
    if same_name.exists():
        return same_name
    listed = re.findall(r"^DocumentPath=(.+\.PcbDoc)\s*$", prjpcb.read_text(errors="replace"), re.MULTILINE)
    boards = [board for board in (prjpcb.parent / name.replace("\\", "/") for name in listed) if board.exists()]
    if not boards:
        sys.exit(f"placa: {prjpcb.name} has no PcbDoc next to it")
    if len(boards) > 1:
        print(f"{prjpcb.name} lists {len(boards)} boards; using {boards[0].name}")
    return boards[0]


def prepare(source, commit, output):
    """Extract the project, convert the board, write pins.tsv, nets.txt, svg-ids.json and the sheet SVGs."""
    if output.exists():
        shutil.rmtree(output)
    project = output / "src"
    if commit:
        archive = subprocess.run(["git", "-C", str(source), "archive", commit], check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(project, filter="data")
    else:
        shutil.copytree(source, project, ignore=shutil.ignore_patterns(".git"))
    prjpcb = next(project.glob("*.PrjPcb"))
    board = output / "board.kicad_pcb"
    import_board(main_board(prjpcb), board)
    pads = [line.split("\t") for line in kicad("python3", str(TOOLS / "pcbnets.py"), str(board)).splitlines()]

    symbols = {}
    components = defaultdict(list)
    (output / "sheets").mkdir()
    for schematic in sorted(project.glob("*.SchDoc")):
        (output / "sheets" / f"{schematic.stem}.svg").write_text(AltiumSchDoc(schematic).to_svg())
        for component in sheet_components(schematic).values():
            designator = component.get("designator", "?")
            components[designator].append([schematic.stem, component["svg_id"]])
            for number, name in component["pins"]:
                symbols[(designator, number.upper())] = (name, component["params"].get("COMMENT", ""),
                                                         component["params"].get("VALUE", ""), schematic.name)

    nets = defaultdict(list)
    board_nets = defaultdict(set)
    seen = set()
    with open(output / "pins.tsv", "w") as pins:
        pins.write("ref\tpin\tpin_name\tnet\tcomment\tvalue\tfootprint\tsheet\n")
        for ref, number, net, footprint in sorted(pads):
            if (ref, number, net) in seen:
                continue
            seen.add((ref, number, net))
            name, comment, value, sheet = symbols.get((ref, number.upper()), ("?", "", "", "only on board"))
            pins.write(f"{ref}\t{number}\t{name}\t{net}\t{comment}\t{value}\t{footprint}\t{sheet}\n")
            nets[net].append(f"{ref}.{number}({name})")
            if not ref.startswith("pad@"):
                board_nets[net].add((ref, number))
    with open(output / "nets.txt", "w") as net_index:
        for net in sorted(nets):
            net_index.write(f"{net}: {' '.join(nets[net])}\n")
    print(f"{prjpcb.name}: {len(seen)} pads, {len(nets)} nets")
    net_ids = compare(prjpcb, board_nets)
    open_copper(board, output)
    (output / "check.json").write_text(json.dumps(CHECK))
    (output / "svg-ids.json").write_text(json.dumps({"components": components, "nets": net_ids}))


def open_board(target):
    """Resolve `<path>[@commit]` to a prepared cache folder, preparing it on first use."""
    path, _, commit = target.partition("@")
    source = Path(path).expanduser().resolve()
    is_git = subprocess.run(["git", "-C", str(source), "rev-parse"], capture_output=True).returncode == 0
    if is_git:
        commit = subprocess.run(["git", "-C", str(source), "rev-parse", "--short", commit or "HEAD"],
                                check=True, capture_output=True, text=True).stdout.strip()
    output = CACHE / f"{source.name}@{commit or 'local'}"
    prepared = output / "svg-ids.json"
    outdated = prepared.exists() and not is_git and any(
        file.stat().st_mtime > prepared.stat().st_mtime for file in source.rglob("*") if file.is_file())
    if not prepared.exists() or outdated:
        prepare(source, commit if is_git else None, output)
    return output


def read_pins(cache):
    """Return (pin groups by net, parts by ref) from a prepared pins.tsv, skipping free pads."""
    nets, parts = defaultdict(set), {}
    with open(cache / "pins.tsv") as pins:
        next(pins)
        for line in pins:
            ref, pin, _name, net, comment, value, footprint, _sheet = line.rstrip("\n").split("\t")
            if ref.startswith("pad@"):
                continue
            if net != "(unconnected)":
                nets[net].add(f"{ref}.{pin}")
            parts[ref] = f"{comment} {value} [{footprint}]".strip()
    return nets, parts


def rename_pin(pin, renamed):
    """Return "REF.pin" with REF swapped for its new designator when it was renamed."""
    ref, number = pin.rsplit(".", 1)
    return f"{renamed.get(ref, ref)}.{number}"


def renamed_refs(old_nets, old_parts, new_nets, new_parts):
    """Pair parts that left and arrived with the same part, pins and nets, so a designator change reads as a rename.

    Only one-to-one matches count; two identical parts swapping places stay as removed and added.
    """
    def signatures(nets, parts, refs):
        pins = defaultdict(set)
        for net, members in nets.items():
            for pin in members:
                ref, number = pin.rsplit(".", 1)
                if ref in refs:
                    pins[ref].add((number, net))
        found = defaultdict(list)
        for ref in refs:
            found[(parts[ref], frozenset(pins[ref]))].append(ref)
        return found

    removed = signatures(old_nets, old_parts, set(old_parts) - set(new_parts))
    added = signatures(new_nets, new_parts, set(new_parts) - set(old_parts))
    return {removed[key][0]: added[key][0] for key in removed.keys() & added.keys()
            if len(removed[key]) == 1 and len(added[key]) == 1}


def diff_boards(old, new):
    """Print parts and nets that differ between two prepared revisions, net by pin group so renames show as renames."""
    old_nets, old_parts = read_pins(old)
    new_nets, new_parts = read_pins(new)
    print(f"{old.name} -> {new.name}")
    renamed = renamed_refs(old_nets, old_parts, new_nets, new_parts)
    for before, after in sorted(renamed.items()):
        print(f"  ~ part renamed {before} -> {after}: {new_parts[after]}")
        old_parts[after] = old_parts.pop(before)
    old_nets = {net: {rename_pin(pin, renamed) for pin in pins} for net, pins in old_nets.items()}
    for ref in sorted(set(old_parts) - set(new_parts)):
        print(f"  - part {ref}: {old_parts[ref]}")
    for ref in sorted(set(new_parts) - set(old_parts)):
        print(f"  + part {ref}: {new_parts[ref]}")
    for ref in sorted(set(old_parts) & set(new_parts)):
        if old_parts[ref] != new_parts[ref]:
            print(f"  ~ part {ref}: {old_parts[ref]} -> {new_parts[ref]}")
    old_groups = {frozenset(pins): net for net, pins in old_nets.items()}
    new_groups = {frozenset(pins): net for net, pins in new_nets.items()}
    for pins in set(old_groups) & set(new_groups):
        if old_groups[pins] != new_groups[pins]:
            print(f"  ~ net renamed {old_groups[pins]} -> {new_groups[pins]}")
    for net in sorted(set(old_nets) | set(new_nets)):
        before, after = old_nets.get(net, set()), new_nets.get(net, set())
        if before == after or frozenset(before) in new_groups or frozenset(after) in old_groups:
            continue
        lost, gained = sorted(before - after), sorted(after - before)
        print(f"  ~ net {net}: " + " ".join([*(f"-{pin}" for pin in lost), *(f"+{pin}" for pin in gained)]))


def parse_notes(notes):
    """Turn ["R16=text", "net:VEFP=text"] into [("R16", "text"), ("net:VEFP", "text")]."""
    return [tuple(note.split("=", 1)) for note in notes]


def finish(root, boxes, hot, notes, whole, dark, png):
    """Crop the SVG around the hot boxes, add numbered note badges and a legend, and render it to PNG."""
    view = [float(v) for v in root.get("viewBox").split()]
    x0, y0, width, height = view
    marked = [boxes[key] for key in hot if key in boxes]
    if marked and not whole:
        left, top = min(b[0] for b in marked), min(b[1] for b in marked)
        right, bottom = max(b[2] for b in marked), max(b[3] for b in marked)
        margin = max(right - left, bottom - top) * 0.25 + width * 0.03
        left, top, right, bottom = left - margin, top - margin, right + margin, bottom + margin
        grow_x = max(0, width * 0.3 - (right - left)) / 2
        grow_y = max(0, height * 0.22 - (bottom - top)) / 2
        left, right = max(x0, left - grow_x), min(x0 + width, right + grow_x)
        top, bottom = max(y0, top - grow_y), min(y0 + height, bottom + grow_y)
        x0, y0, width, height = left, top, right - left, bottom - top

    radius = width * 0.018
    for number, (target, _text) in enumerate(notes, 1):
        box = boxes.get(target)
        if box is None:
            sys.exit(f"placa: no drawing found for note target {target}")
        cx, cy = box[2] + radius * 0.6, box[1] - radius * 0.6
        badge = ET.SubElement(root, f"{{{SVG_NS}}}g")
        ET.SubElement(badge, f"{{{SVG_NS}}}circle", cx=f"{cx}", cy=f"{cy}", r=f"{radius}", fill=BADGE,
                      stroke="#fff", **{"stroke-width": f"{radius * 0.15}"})
        label = ET.SubElement(badge, f"{{{SVG_NS}}}text", x=f"{cx}", y=f"{cy + radius * 0.4}", fill="#fff",
                              **{"font-size": f"{radius * 1.15}", "font-family": "DejaVu Sans", "font-weight": "bold",
                                 "text-anchor": "middle"})
        label.text = str(number)

    if notes:
        font = width * 0.022
        lines = []
        for number, (_target, text) in enumerate(notes, 1):
            wrapped = textwrap.wrap(text, max(20, int(width / (font * 0.56))) - 4)
            lines += [(number if index == 0 else None, line) for index, line in enumerate(wrapped)]
        legend_top = y0 + height
        legend_height = font * 1.45 * len(lines) + font * 1.2
        ET.SubElement(root, f"{{{SVG_NS}}}rect", x=f"{x0}", y=f"{legend_top}", width=f"{width}",
                      height=f"{legend_height}", fill="#1b1f1d" if dark else "#ffffff")
        for row, (number, line) in enumerate(lines):
            y = legend_top + font * 1.3 + row * font * 1.45
            if number is not None:
                ET.SubElement(root, f"{{{SVG_NS}}}circle", cx=f"{x0 + font * 1.1}", cy=f"{y - font * 0.35}",
                              r=f"{font * 0.62}", fill=BADGE)
                tag = ET.SubElement(root, f"{{{SVG_NS}}}text", x=f"{x0 + font * 1.1}", y=f"{y}", fill="#fff",
                                    **{"font-size": f"{font * 0.8}", "font-family": "DejaVu Sans",
                                       "font-weight": "bold", "text-anchor": "middle"})
                tag.text = str(number)
            body = ET.SubElement(root, f"{{{SVG_NS}}}text", x=f"{x0 + font * 2.3}", y=f"{y}",
                                 fill="#e9ecef" if dark else "#212529",
                                 **{"font-size": f"{font}", "font-family": "DejaVu Sans"})
            body.text = line
        height += legend_height

    root.set("viewBox", f"{x0} {y0} {width} {height}")
    root.set("width", f"{PNG_WIDTH}")
    root.set("height", f"{PNG_WIDTH * height / width:.0f}")
    svg_path = png.with_suffix(".svg")
    ET.ElementTree(root).write(svg_path, xml_declaration=True, encoding="utf-8")
    cairosvg.svg2png(url=str(svg_path), write_to=str(png), output_width=PNG_WIDTH,
                     background_color="#1b1f1d" if dark else "#ffffff")
    svg_path.unlink()
    print(png)


def shot_path(kind, cache, suffix=""):
    SHOTS.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9@._-]+", "-", f"{cache.name}-{kind}{suffix}")
    return SHOTS / f"{slug}-{time.strftime('%H%M%S')}.png"


def draw_schematic(cache, nets, comps, notes, sheet_filter, whole):
    """Render each sheet holding a marked net or part, with the marks lit and the rest faded."""
    ids = json.loads((cache / "svg-ids.json").read_text())
    notes = parse_notes(notes)
    nets = set(nets) | {t[4:] for t, _ in notes if t.startswith("net:")}
    comps = set(comps) | {t for t, _ in notes if not t.startswith("net:")}
    for comp in comps:
        if comp not in ids["components"]:
            sys.exit(f"placa: no part {comp} in the schematic")
    for net in nets:
        if net not in ids["nets"]:
            sys.exit(f"placa: no net {net} in the schematic (see nets.txt for names)")
    sheets = sorted((cache / "sheets").glob("*.svg"))
    if sheet_filter:
        sheets = [s for s in sheets if sheet_filter.lower() in s.stem.lower()]
    for sheet in sheets:
        text = sheet.read_text()
        comp_ids = {comp: [i for s, i in ids["components"][comp] if s == sheet.stem] for comp in comps}
        net_ids = {net: [i for i in ids["nets"][net] if f'id="{i}"' in text] for net in nets}
        if (nets or comps) and not sheet_filter and not any(comp_ids.values()) and not any(net_ids.values()):
            continue
        root = ET.fromstring(text)
        items = root.find(f".//{{{SVG_NS}}}g[@id='DocumentItemsGroup']")
        top_of = {node.get("id"): child.get("id") for child in items for node in child.iter() if node.get("id")}
        lit = {i for group in [*comp_ids.values(), *net_ids.values()] for i in group}
        lit_top = {top_of[i] for i in lit if i in top_of}
        net_ids_flat = [i for group in net_ids.values() for i in group]
        net_selector = ",".join(f"#{i} {shape}" for i in net_ids_flat for shape in ("path", "line", "polyline"))
        net_text = ",".join(f"text#{i},#{i} text" for i in net_ids_flat)
        css = ""
        if lit:
            css += "#DocumentItemsGroup > g{opacity:.22}" + "".join(f"#DocumentItemsGroup > g#{i}{{opacity:1}}" for i in lit_top)
        if net_selector:
            css += f"{net_selector}{{stroke:{HOT_NET} !important;stroke-width:16px !important}}"
            css += f"{net_text}{{fill:{HOT_NET} !important;font-weight:bold}}"
        style = ET.Element(f"{{{SVG_NS}}}style")
        style.text = css
        root.insert(0, style)

        parsed = svgelements.SVG.parse(io.StringIO(text), reify=True)
        view_width = float(root.get("viewBox").split()[2])
        scale = view_width / float(parsed.width)
        boxes = {}

        def box_of(id_list):
            found = [parsed.get_element_by_id(i) for i in id_list]
            corners = [b for b in (e.bbox() for e in found if e is not None) if b]
            if not corners:
                return None
            return [min(c[0] for c in corners) * scale, min(c[1] for c in corners) * scale,
                    max(c[2] for c in corners) * scale, max(c[3] for c in corners) * scale]

        for comp, id_list in comp_ids.items():
            if (box := box_of(id_list)) is not None:
                boxes[comp] = box
                ET.SubElement(root, f"{{{SVG_NS}}}rect", x=f"{box[0] - 30}", y=f"{box[1] - 30}",
                              width=f"{box[2] - box[0] + 60}", height=f"{box[3] - box[1] + 60}", rx="30",
                              fill="none", stroke=HOT_COMP, **{"stroke-width": "18"})
        for net, id_list in net_ids.items():
            if (box := box_of(id_list)) is not None:
                boxes[f"net:{net}"] = box
        sheet_notes = [(t, n) for t, n in notes if t in boxes]
        finish(root, boxes, list(boxes), sheet_notes, whole, False, shot_path("esquema", cache, f"-{sheet.stem}"))


def draw_layout(cache, nets, comps, notes, side, whole):
    """Render the copper of one side with the marked nets and parts lit."""
    notes = parse_notes(notes)
    nets = set(nets) | {t[4:] for t, _ in notes if t.startswith("net:")}
    comps = set(comps) | {t for t, _ in notes if not t.startswith("net:")}
    svg_path = cache / "layout.svg"
    boxes = json.loads(kicad("python3", str(TOOLS / "layout_svg.py"), str(cache / "board.kicad_pcb"), str(svg_path),
                             side, json.dumps(sorted(nets)), json.dumps(sorted(comps))))
    for target in [*comps, *(f"net:{n}" for n in nets)]:
        if target not in boxes:
            sys.exit(f"placa: {target} has nothing on the {side} side of the board")
    root = ET.parse(svg_path).getroot()
    hot = [*comps, *(f"net:{n}" for n in nets)]
    finish(root, boxes, hot, notes, whole, True, shot_path("layout", cache, f"-{side}"))


def draw_photo(cache, side, zoom):
    png = shot_path("foto", cache, f"-{side}")
    kicad("kicad-cli", "pcb", "render", "-o", str(png), "-w", "1600", "-h", "1000", "--side", side,
          "--quality", "high", "--background", "opaque", "--zoom", str(zoom), str(cache / "board.kicad_pcb"))
    print(png)


def draw_sketch(script):
    """Run a schemdraw script that saves to sys.argv[1] and render it to PNG."""
    SHOTS.mkdir(parents=True, exist_ok=True)
    png = SHOTS / f"rabisco-{Path(script).stem}-{time.strftime('%H%M%S')}.png"
    svg_path = png.with_suffix(".svg")
    subprocess.run([sys.executable, "-I", str(Path(script).resolve()), str(svg_path)], check=True)
    cairosvg.svg2png(url=str(svg_path), write_to=str(png), output_width=PNG_WIDTH // 2, background_color="#ffffff")
    svg_path.unlink()
    print(png)


def main():
    parser = argparse.ArgumentParser(prog="placa", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("abrir").add_argument("placa")
    diff = commands.add_parser("diff", help="what changed between two revisions")
    diff.add_argument("antes")
    diff.add_argument("depois")
    for name in ("esquema", "layout"):
        command = commands.add_parser(name)
        command.add_argument("placa")
        command.add_argument("--net", action="append", default=[])
        command.add_argument("--comp", action="append", default=[])
        command.add_argument("--nota", action="append", default=[])
        command.add_argument("--inteira", action="store_true", help="no crop")
    commands.choices["esquema"].add_argument("--folha", help="part of the sheet name, e.g. PMIC")
    commands.choices["layout"].add_argument("--lado", choices=["top", "bottom"], default="top")
    photo = commands.add_parser("foto")
    photo.add_argument("placa")
    photo.add_argument("--lado", choices=["top", "bottom"], default="top")
    photo.add_argument("--zoom", type=float, default=1.0)
    chip = commands.add_parser("ci", help="one part's pins, circuit and footprint, checked against its datasheet")
    chip.add_argument("placa")
    chip.add_argument("ref")
    chip.add_argument("--datasheet", help="saved part name (e.g. efp0104) or a JSON path (see datasheet.py)")
    commands.add_parser("rabisco").add_argument("script")
    commands.add_parser("explica").add_argument("roteiro")
    args = parser.parse_args()

    if args.command == "rabisco":
        draw_sketch(args.script)
        return
    if args.command == "explica":
        sys.path.insert(0, str(TOOLS))
        from explica import build

        script = json.loads(Path(args.roteiro).read_text())
        cache = open_board(script["placa"])
        SHOTS.mkdir(parents=True, exist_ok=True)
        print(build(script, cache, kicad, SHOTS / f"explica-{Path(args.roteiro).stem}.html"))
        return
    if args.command == "diff":
        diff_boards(open_board(args.antes), open_board(args.depois))
        return
    cache = open_board(args.placa)
    if args.command == "abrir":
        print(f"{cache}/nets.txt\n{cache}/pins.tsv")
    if args.command == "ci":
        sys.path.insert(0, str(TOOLS))
        from datasheet import check_part, load_datasheet

        if args.ref not in read_pins(cache)[1]:
            sys.exit(f"placa: no part {args.ref} on the board (see pins.tsv for names)")
        pads = json.loads(kicad("python3", str(TOOLS / "footprint_geometry.py"), str(cache / "board.kicad_pcb"), args.ref))
        check_part(cache, args.ref, pads, load_datasheet(args.datasheet) if args.datasheet else None)
    if args.command == "esquema":
        draw_schematic(cache, args.net, args.comp, args.nota, args.folha, args.inteira)
    if args.command == "layout":
        draw_layout(cache, args.net, args.comp, args.nota, args.lado, args.inteira)
    if args.command == "foto":
        draw_photo(cache, args.lado, args.zoom)


if __name__ == "__main__":
    main()
