"""Placed and routed sheets to `.kicad_sch` text. UUIDs are derived from names, so the same model gives the same
bytes; `kicad-cli sch upgrade` then rewrites the files in KiCad's own layout."""

import uuid
from pathlib import Path
from typing import Callable, Dict, List, Optional

from irona import sexpr
from irona.schgen.model import Model
from irona.schgen.place import BOTTOM, MARGIN, PAPERS, OUT, Placed, body, pin_position, rotate
from irona.schgen.symbols import GRID, Symbol, from_sexpr, quote, text

VERSION = "20250114"
_ANGLE = {"right": (0, "left"), "left": (180, "right"), "top": (90, "left"), "bottom": (270, "right")}
_FLAG = ["symbol", '"PWR_FLAG"', ["power"], ["pin_numbers", ["hide", "yes"]],
         ["property", '"Reference"', '"#FLG"', ["at", "0", "1.905", "0"]],
         ["property", '"Value"', '"PWR_FLAG"', ["at", "0", "3.81", "0"]],
         ["symbol", '"PWR_FLAG_0_0"',
          ["pin", "power_out", "line", ["at", "0", "0", "90"], ["length", "0"], ["name", '"~"'], ["number", '"1"']]],
         ["symbol", '"PWR_FLAG_0_1"',
          ["polyline", ["pts", ["xy", "0", "0"], ["xy", "0", "1.27"], ["xy", "-1.016", "1.905"], ["xy", "0", "2.54"],
                        ["xy", "1.016", "1.905"], ["xy", "0", "1.27"]]]]]

Lookup = Callable[[str], Optional[Symbol]]  # a stock symbol by lib_id, or None when it is not available


def dump(node, depth: int = 0) -> str:
    if not isinstance(node, list):
        return node
    if not any(isinstance(c, list) for c in node):
        return "(" + " ".join(node) + ")"
    pad = "\t" * (depth + 1)
    head = [c for c in node if not isinstance(c, list)]
    rest = [pad + dump(c, depth + 1) for c in node if isinstance(c, list)]
    return "(" + " ".join(head) + "\n" + "\n".join(rest) + "\n" + "\t" * depth + ")"


def _mm(units: int) -> str:
    return f"{units * GRID:.4f}".rstrip("0").rstrip(".")


def _at(p, angle: Optional[int] = None) -> list:
    return ["at", _mm(p[0]), _mm(p[1])] + ([] if angle is None else [str(angle)])


def _effects(justify: str = "", hide: bool = False) -> list:
    out = ["effects", ["font", ["size", "1.27", "1.27"]]]
    if justify:
        out.append(["justify"] + justify.split())
    if hide:
        out.append(["hide", "yes"])
    return out


def _property(key: str, value: str, at, angle: int = 0, hide: bool = False) -> list:
    return ["property", quote(key), quote(value), _at(at, angle), _effects(hide=hide)]


class _Project:
    def __init__(self, name: str):
        self.name, self.counts = name, {}

    def uuid(self, *key) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, "irona/" + "/".join([self.name, *map(str, key)])))

    def number(self, prefix: str) -> str:
        self.counts[prefix] = self.counts.get(prefix, 0) + 1
        return f"{prefix}{self.counts[prefix]:02d}"


class _Page:
    def __init__(self, project: _Project, key: str, path: str):
        self.project, self.key, self.path = project, key, path
        self.libs: Dict[str, list] = {}
        self.items: List[list] = []

    def uid(self, *key) -> list:
        return ["uuid", quote(self.project.uuid(self.key, *key))]

    def symbol(self, symbol: Symbol, ref: str, value: str, footprint: str, placed: Placed, ref_at, value_at,
               hide_ref: bool = False, hide_value: bool = False, fields: Optional[Dict[str, str]] = None) -> None:
        self.libs[symbol.lib_id] = ["symbol", quote(symbol.lib_id)] + symbol.sexpr[2:]
        turn = 90 if placed.rotation in (90, 270) else 0  # keeps the fields horizontal
        # a mounting hole is not bought: KiCad's parity check wants the symbol to say what its footprint says
        in_bom = text(sexpr.value(sexpr.child(symbol.sexpr, "in_bom"), default="yes"))
        node = ["symbol", ["lib_id", quote(symbol.lib_id)], _at(placed.at, placed.rotation), ["unit", "1"],
                ["exclude_from_sim", "no"], ["in_bom", in_bom], ["on_board", "yes"], ["dnp", "no"], self.uid(ref),
                _property("Reference", ref, ref_at, turn, hide_ref),
                _property("Value", value, value_at, turn, hide_value),
                _property("Footprint", footprint, placed.at, hide=True)]
        stock = {text(p[1]): text(p[2]) for p in sexpr.children(symbol.sexpr, "property")}
        extra = {"Datasheet": stock.get("Datasheet") or "~", **(fields or {})}
        node += [_property(k, v, placed.at, hide=True) for k, v in extra.items()]
        node += [["pin", quote(p.number), self.uid(ref, "pin", p.number)] for p in symbol.pins]
        node.append(["instances", ["project", quote(self.project.name),
                                   ["path", quote(self.path), ["reference", quote(ref)], ["unit", "1"]]]])
        self.items.append(node)

    def part(self, symbol: Symbol, ref: str, value: str, footprint: str, placed: Placed,
             fields: Dict[str, str]) -> None:
        x0, y0, x1, y1 = body(symbol, placed)
        middle = (y0 + y1) // 2
        ends = {pin_position(symbol, placed, p.number)[0][0] for p in symbol.pins}
        if len(symbol.pins) == 2 and len(ends) == 1:  # upright two-pin part: text beside it
            ref_at, value_at = (x1 + 4, middle - 1), (x1 + 4, middle + 1)
        else:
            centre = (x0 + x1) // 2
            ref_at, value_at = (centre, y0 - 1), (centre, y1 + 2)
        self.symbol(symbol, ref, value, footprint, placed, ref_at, value_at, fields=fields)

    def label(self, name: str, at, side: str) -> None:
        """Always a global label: KiCad prefixes a local label's net with the sheet path, and the net must be
        named as the model names it."""
        angle, justify = _ANGLE[side]
        self.items.append(["global_label", quote(name), ["shape", "passive"], _at(at, angle), _effects(justify),
                           self.uid("label", name, *at)])

    def net_marker(self, net: str, at, side: str, lookup: Lookup) -> None:
        """A supply: the KiCad power symbol of that name if there is one, else a global label."""
        power = lookup(f"power:{net}")
        if not power or len(power.pins) != 1 or power.pins[0].at != (0, 0):
            self.label(net, at, side)
            return
        points_down = power.body[1] + power.body[3] > 0
        drawn = (0, 1) if points_down else (0, -1)
        rotation = next(r for r in (0, 90, 180, 270) if rotate(drawn, r) == OUT[side])
        tip = (at[0] + OUT[side][0] * 3, at[1] + OUT[side][1] * 3)
        self.symbol(power, self.project.number("#PWR"), net, "", Placed(at, rotation), at, tip, hide_ref=True)

    def text(self) -> str:
        return dump(["kicad_sch", ["version", VERSION], ["generator", '"irona"'], ["generator_version", '"10.0"'],
                     ["uuid", quote(self.project.uuid(self.key))]] + self.header +
                    [["lib_symbols"] + [self.libs[k] for k in sorted(self.libs)]] + self.items + self.footer) + "\n"


def _flag_symbol(lookup: Lookup) -> Symbol:
    return lookup("power:PWR_FLAG") or from_sexpr("power:PWR_FLAG", _FLAG)


def write_project(model: Model, layouts: Dict[str, tuple], out_dir: Path, name: str, lookup: Lookup) -> List[Path]:
    """`layouts` is {sheet: (parts: [PlacedInput], Sheet, Routing)}. Returns the files, root first."""
    project = _Project(name)
    root_path = "/" + project.uuid("root")
    single = len(layouts) == 1
    by_ref = {p.ref: p for p in model.parts}
    root = _Page(project, "root", root_path)
    pages = {}
    flags = list(model.power)

    for sheet_name in sorted(layouts):
        parts, sheet, routing = layouts[sheet_name]
        page = root if single else _Page(project, f"sheet-{sheet_name}",
                                         f"{root_path}/{project.uuid('box', sheet_name)}")
        pages[sheet_name] = page
        page.header = [["paper", quote(sheet.paper)]]
        page.footer = []
        for p in sorted(parts, key=lambda p: p.ref):
            part = by_ref[p.ref]
            page.part(p.symbol, p.ref, part.value or p.symbol.lib_id.split(":")[-1],
                      part.footprint or p.symbol.footprint, sheet.parts[p.ref], part.fields)
        for a, b, _ in sorted(routing.wires):
            page.items.append(["wire", ["pts", ["xy", _mm(a[0]), _mm(a[1])], ["xy", _mm(b[0]), _mm(b[1])]],
                               ["stroke", ["width", "0"], ["type", "default"]], page.uid("wire", *a, *b)])
        for p in routing.junctions:
            page.items.append(["junction", _at(p), page.uid("junction", *p)])
        for p in sorted(routing.nc):
            page.items.append(["no_connect", _at(p), page.uid("nc", *p)])
        for label in sorted(routing.labels, key=lambda l: (l.at, l.net)):
            if label.kind == "power":
                page.net_marker(label.net, label.at, label.side, lookup)
            else:
                page.label(label.net, label.at, label.side)

        height = PAPERS[sheet.paper][1]
        here = {net for p in parts for net in p.nets.values()}
        x = MARGIN
        for net in [n for n in flags if n in here]:
            flags.remove(net)
            at = (x, height - BOTTOM + 8)
            page.symbol(_flag_symbol(lookup), project.number("#FLG"), "PWR_FLAG", "", Placed(at, 0), at,
                        (x, at[1] - 4), hide_ref=True)
            page.label(net, at, "right")
            x += 20
        if sheet_name in model.notes:
            page.items.append(["text", quote(model.notes[sheet_name]), ["exclude_from_sim", "no"],
                               _at((MARGIN, height - BOTTOM + 14), 0), _effects("left top"), page.uid("note")])

    if not single:
        root.header, root.footer = [["paper", '"A4"']], []
        for i, sheet_name in enumerate(sorted(layouts)):
            x, y = 16 + (i % 4) * 48, 20 + (i // 4) * 32
            file = f"{name}-{sheet_name}.kicad_sch"
            root.items.append(
                ["sheet", _at((x, y)), ["size", _mm(32), _mm(16)], ["stroke", ["width", "0.1524"], ["type", "solid"]],
                 ["fill", ["color", "0", "0", "0", "0"]], ["uuid", quote(project.uuid("box", sheet_name))],
                 ["property", '"Sheetname"', quote(sheet_name), _at((x, y - 1), 0), _effects("left bottom")],
                 ["property", '"Sheetfile"', quote(file), _at((x, y + 17), 0), _effects("left top")],
                 ["instances", ["project", quote(name), ["path", quote(root_path), ["page", quote(str(i + 2))]]]]])
    root.footer = [["sheet_instances", ["path", '"/"', ["page", '"1"']]]]

    out_dir = Path(out_dir)
    files = [(out_dir / f"{name}.kicad_sch", root)]
    if not single:
        files += [(out_dir / f"{name}-{s}.kicad_sch", pages[s]) for s in sorted(layouts)]
    for path, page in files:
        path.write_text(page.text(), encoding="utf-8")
    return [path for path, _ in files]
