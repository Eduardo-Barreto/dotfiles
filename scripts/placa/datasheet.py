"""Check one part of a prepared board against its datasheet: pin names, land pattern and the circuit around each pin.

The datasheet side is a JSON written while reading the PDF, with the page of every fact:
  {"mpn": "EFP0104GM20", "pdf": "efp01.pdf", "revisao": "Rev. 1.3",
   "pinos": {"pagina": "148-149", "nomes": {"1": "GND", "3": "VDDA", ...}},
   "footprint": {"pagina": "152-153", "pads": 21, "passo": 0.5, "pad": [0.3, 0.8], "central": [1.8, 1.8], "vao": [3.21, 3.21],
                 "lados": [[2, 5], [7, 10], [12, 15], [17, 20]], "outros": {"1": [0.3, 0.3]}}}
"lados" gives the first and last pin of each straight row, "pad" is [along the row, across the row], "vao" is the gap between
the inner edges of each pair of opposite rows, and "outros" sizes the pads outside the rows. Leave out what the datasheet
does not give: the check lists it as not verified instead of passing it.
"""
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

DATASHEETS = Path(__file__).resolve().parent / "datasheets"
LAND_TOLERANCE_MM = 0.05
GROUND_NAMES = {"GND", "VSS", "EP", "PAD"}
CROWDED_NET = 12
CENTER_RADIUS_MM = 0.1
LAND_KEYS = ("pads", "passo", "pad", "vao", "lados")


def load_datasheet(name):
    """Read a datasheet JSON given its path or the name of a saved part."""
    for path in (Path(name).expanduser(), DATASHEETS / f"{name}.json"):
        if path.is_file():
            return json.loads(path.read_text())
    sys.exit(f"placa: no datasheet {name}; saved: {', '.join(sorted(p.stem for p in DATASHEETS.glob('*.json')))}")


def pin_aliases(name):
    """Comparable spellings of a pin name: "PA00/VREFP" and "PA0" share "PA0", and every ground name is "GND"."""
    aliases = {re.sub(r"(?<=[A-Z])0+(?=\d)", "", part.strip()) for part in name.upper().split("/")}
    return {"GND" if alias in GROUND_NAMES else alias for alias in aliases}


def centered(pads):
    """Move the origin to the middle of the pads, because some footprints put it on pin 1."""
    left, right = min(p["x"] - p["w"] / 2 for p in pads), max(p["x"] + p["w"] / 2 for p in pads)
    top, bottom = min(p["y"] - p["h"] / 2 for p in pads), max(p["y"] + p["h"] / 2 for p in pads)
    return [{**p, "x": p["x"] - (left + right) / 2, "y": p["y"] - (top + bottom) / 2} for p in pads]


def pad_order(pads):
    """Return "anti-horário" or "horário" for pads numbered around the part, seen from the component side, or None."""
    ring = sorted((int(p["number"]), p["x"], p["y"]) for p in pads if p["number"].isdigit())
    ring = [(x, y) for _number, x, y in ring if math.hypot(x, y) > CENTER_RADIUS_MM]
    if len(ring) < 3:
        return None
    twice_area = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]))
    return "anti-horário" if twice_area < 0 else "horário"


def differs(measured, wanted):
    """Tell whether any dimension is further from the datasheet than the tolerance."""
    return any(abs(a - b) > LAND_TOLERANCE_MM + 1e-6 for a, b in zip(measured, wanted, strict=True))


def check_row(row, land):
    """Check that one row is straight, evenly pitched, in order and made of the right pads; return (mismatches, axis, gap reach)."""
    name = f"fileira {row[0]['number']}-{row[-1]['number']}"
    along, across = ("x", "y") if abs(row[0]["x"] - row[-1]["x"]) > abs(row[0]["y"] - row[-1]["y"]) else ("y", "x")
    along_size, across_size = ("w", "h") if along == "x" else ("h", "w")
    mismatches = []
    offsets = [p[across] for p in row]
    if max(offsets) - min(offsets) > LAND_TOLERANCE_MM:
        mismatches.append(f"{name}: pads desalinhados")
    steps = [b[along] - a[along] for a, b in zip(row, row[1:])]
    direction = 1 if row[-1][along] > row[0][along] else -1
    if "passo" in land and any(differs([step * direction], [land["passo"]]) for step in steps):
        mismatches.append(f"{name}: passo ou ordem {[round(s * direction, 2) for s in steps]}, datasheet {land['passo']}")
    for pad in row if "pad" in land else []:
        size = [pad[along_size], pad[across_size]]
        if differs(size, land["pad"]):
            mismatches.append(f"pad {pad['number']}: placa {[round(v, 2) for v in size]}, datasheet {land['pad']}")
    return mismatches, across, min(abs(p[across]) - p[across_size] / 2 for p in row)


def check_land(pads, land):
    """Compare every pad with the datasheet's land pattern; return (mismatches, what could not be verified)."""
    mismatches, unverified = [], [key for key in LAND_KEYS if key not in land]
    if "pads" in land and len(pads) != land["pads"]:
        mismatches.append(f"placa tem {len(pads)} pads, datasheet {land['pads']}")
    by_number = {p["number"]: p for p in pads}
    if len(by_number) != len(pads):
        mismatches.append(f"pads com número repetido: {sorted(n for n, c in Counter(p['number'] for p in pads).items() if c > 1)}")
    rows, in_rows = [], set()
    for first, last in land.get("lados", []):
        numbers = [str(n) for n in range(first, last + 1)]
        missing = [n for n in numbers if n not in by_number]
        if missing:
            mismatches.append(f"fileira {first}-{last}: faltam os pads {missing}")
            continue
        in_rows.update(numbers)
        found, axis, reach = check_row([by_number[n] for n in numbers], land)
        mismatches += found
        rows.append((axis, reach))
    if "vao" in land and rows:
        gaps = [round(sum(reach for a, reach in rows if a == axis), 2) for axis in ("x", "y") if any(a == axis for a, _ in rows)]
        if len(gaps) != len(land["vao"]) or differs(sorted(gaps), sorted(land["vao"])):
            mismatches.append(f"vão entre fileiras: placa {gaps}, datasheet {land['vao']}")
    for pad in pads:
        number, size = pad["number"], sorted((pad["w"], pad["h"]))
        if number in in_rows:
            continue
        is_central = math.hypot(pad["x"], pad["y"]) < CENTER_RADIUS_MM
        wanted = land.get("central") if is_central else land.get("outros", {}).get(number)
        if wanted is None:
            unverified.append(f"pad {number}")
        elif differs(size, sorted(wanted)):
            mismatches.append(f"pad {number}: placa {[round(v, 2) for v in size]}, datasheet {wanted}")
    if "central" in land and not any(math.hypot(p["x"], p["y"]) < CENTER_RADIUS_MM for p in pads):
        mismatches.append("falta o pad central")
    return mismatches, unverified


def part_pins(cache, ref):
    """Return ({pin: (name, {net, ...})}, value, {net: {"R1 10k", ...}}) for one part, with its neighbours on each net."""
    pins, value, neighbours = {}, "", defaultdict(set)
    with open(cache / "pins.tsv") as rows:
        next(rows)
        for row in rows:
            other, number, name, net, comment, part_value, _footprint, _sheet = row.rstrip("\n").split("\t")
            if other == ref:
                pins.setdefault(number, (name, set()))[1].add(net)
                value = part_value
            elif not other.startswith("pad@"):
                neighbours[net].add(f"{other} {part_value or comment}".strip())
    return pins, value, neighbours


def check_part(cache, ref, pads, datasheet):
    """Print the part's pins, circuit and land pattern, compared with the datasheet when given; return the mismatches."""
    pins, value, neighbours = part_pins(cache, ref)
    print(f"{ref}: {value} · {cache.name}")
    expected = datasheet["pinos"]["nomes"] if datasheet else {}
    mismatches, same = [], 0
    for number in sorted(pins, key=lambda n: (not n.isdigit(), int(n) if n.isdigit() else 0, n)):
        name, nets = pins[number]
        around = sorted(set().union(*(neighbours[net] for net in nets if net != "(unconnected)")))
        circuit = f"{len(around)} peças" if len(around) > CROWDED_NET else ", ".join(around)
        verdict = ""
        if expected and number not in expected:
            verdict = "  <- pino não existe no datasheet"
        elif expected:
            placed, wanted = pin_aliases(name), pin_aliases(expected[number])
            if placed <= wanted or wanted <= placed:
                same += 1
            else:
                verdict = f"  <- datasheet: {expected[number]}"
        if len(nets) > 1:
            verdict += "  <- mesmo pino em nets diferentes"
        if verdict:
            mismatches.append(f"pino {number} ({name}){verdict}")
        print(f"  {number}\t{name}\t{' + '.join(sorted(nets))}\t{circuit}{verdict}")
    mismatches += [f"pino {number} ({expected[number]}) do datasheet falta na placa" for number in expected if number not in pins]

    pads = centered(pads)
    order = pad_order(pads)
    first = next((p for p in pads if p["number"] == "1"), None)
    print(f"  {len(pads)} pads · numeração {order}" + (f" · pino 1 em ({first['x']:.2f}, {first['y']:.2f})" if first else ""))
    if not datasheet:
        for pad in pads:
            print(f"    pad {pad['number']}\t({pad['x']:.2f}, {pad['y']:.2f})\t{pad['w']:.2f} x {pad['h']:.2f}")
        return mismatches
    if order == "horário":
        mismatches.append("numeração dos pads no sentido horário: footprint espelhado, a não ser que o datasheet desenhe assim")
    land = datasheet.get("footprint", {})
    land_mismatches, unverified = check_land(pads, land)
    mismatches += [f"{m} (p. {land.get('pagina', '?')})" for m in land_mismatches]
    if order is None:
        unverified.append("sentido da numeração")
    print(f"{datasheet['mpn']} {datasheet['revisao']}: {same} de {len(expected)} pinos iguais (p. {datasheet['pinos']['pagina']})")
    for mismatch in mismatches:
        print(f"  confira: {mismatch}")
    if unverified:
        print(f"  não conferido: {', '.join(unverified)}")
    return mismatches
