"""`irona sch edit` and `irona sch sync`: small changes to a schematic a person has approved.

Only the text that has to change is touched; the rest of the file stays byte for byte. Every run is tried on a
scratch copy first, where KiCad's netlist must equal the old one plus exactly the asked changes. Only then are the
sheets copied back (the old ones are kept in irona-out/sch-backup) and circuit.json derived again.

A pin that has wires or a power symbol on it is not reconnected: that is a drawing change, to be made in KiCad.
"""

import copy
import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona import circuit, sexpr
from irona.contract import MissingInput, finding, scratch_dir
from irona.project import Project
from irona.schgen import build as build_mod
from irona.schgen import model as model_mod
from irona.schgen import symbols
from irona.schgen.place import MARGIN, Placed, body, pin_position, rotate
from irona.schgen.write import _Page, _Project, dump

GRID = symbols.GRID


class Refused(Exception):
    def __init__(self, ref: str, code: str, message: str):
        super().__init__(message)
        self.finding = finding(ref, code, "your_call", message)


# ------------------------------------------------------------------ text with positions
class _Node(list):
    start = end = 0


class _Atom(str):
    start = end = 0


def _parse(text: str) -> _Node:
    """Like sexpr.parse (quotes kept), with the position of every list and atom."""
    stack: List[_Node] = [_Node()]
    for m in sexpr._TOKEN.finditer(text):
        tok = m.group(0)
        if tok == "(":
            node = _Node()
            node.start = m.start()
            stack.append(node)
        elif tok == ")":
            done = stack.pop()
            done.end = m.end()
            stack[-1].append(done)
        else:
            atom = _Atom(tok)
            atom.start, atom.end = m.start(), m.end()
            stack[-1].append(atom)
    return stack[0][0]


def _close(text: str, node: _Node) -> int:
    """Where a new child of `node` goes: the start of its closing line."""
    at = text.rfind("\n", node.start, node.end)
    return at + 1 if at >= 0 else node.end - 1


def _mm(node: list) -> Tuple[float, float]:
    return round(float(node[1]), 3), round(float(node[2]), 3)


def _props(node: list) -> Dict[str, _Node]:
    return {symbols.text(p[1]): p for p in sexpr.children(node, "property")}


def _read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as f:  # line endings as they are
        return f.read()


def _write(path: Path, text: str) -> None:
    """All or nothing."""
    tmp = path.with_name(f".{path.name}.irona-tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        f.write(text)
    shutil.copymode(path, tmp)
    os.replace(tmp, path)


def _hierarchy(root: Path) -> Dict[Path, List[Tuple[str, str]]]:
    """{file: [(net prefix, instance path), one for each place the file is used]}."""
    out: Dict[Path, List[Tuple[str, str]]] = {}

    def walk(f: Path, prefix: str, path: str, above: tuple) -> None:
        out.setdefault(f, []).append((prefix, path))
        for sheet in sexpr.children(sexpr.parse(f.read_text(encoding="utf-8")), "sheet"):
            props = sexpr.properties(sheet)
            name = props.get("Sheetname") or props.get("Sheet name") or ""
            child = props.get("Sheetfile") or props.get("Sheet file")
            target = (f.parent / child).resolve() if child else None
            if target and target.exists() and target not in above:
                walk(target, f"{prefix}{name}/", f"{path}/{sexpr.value(sexpr.child(sheet, 'uuid'))}", above + (f,))

    top = sexpr.value(sexpr.child(sexpr.parse(root.read_text(encoding="utf-8")), "uuid"), default="")
    walk(root, "/", f"/{top}", ())
    return out


class Sheets:
    """The project's schematic files, edited in memory."""

    def __init__(self, folder: Path, root: Path):
        self.folder, self.root = folder, root
        self.uses = _hierarchy(root)
        self.files = list(self.uses)
        self.text = {f: _read(f) for f in self.files}
        self.changed: set = set()

    def parsed(self, f: Path) -> _Node:
        return _parse(self.text[f])

    def replace(self, f: Path, start: int, end: int, new: str) -> None:
        if "\r\n" in self.text[f]:
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        self.text[f] = self.text[f][:start] + new + self.text[f][end:]
        self.changed.add(f)

    def insert(self, f: Path, at: int, nodes: List[list], depth: int) -> None:
        pad = "\t" * depth
        self.replace(f, at, at, "".join(pad + dump(n, depth) + "\n" for n in nodes))

    def add_items(self, f: Path, nodes: List[list]) -> None:
        """New top-level items, before the sheet_instances block or the last bracket."""
        tree = self.parsed(f)
        tail = sexpr.child(tree, "sheet_instances")
        at = self.text[f].rfind("\n", 0, tail.start) + 1 if tail is not None else _close(self.text[f], tree)
        self.insert(f, at, nodes, 1)

    def find(self, ref: str) -> Tuple[Path, _Node]:
        hits = [(f, s) for f in self.files for s in sexpr.children(self.parsed(f), "symbol")
                if ref in _references(s)]
        if not hits:
            raise Refused(ref, "SCH_NO_SUCH_PART", f"There is no part {ref} in the schematic.")
        if len(hits) > 1:
            raise Refused(ref, "SCH_SEVERAL_UNITS", f"{ref} is drawn more than once (several units); edit it in KiCad.")
        self.single_use(ref, hits[0][0])
        return hits[0]

    def single_use(self, ref: str, f: Path) -> None:
        if len(self.uses[f]) > 1:
            raise Refused(ref, "SCH_SHARED_SHEET",
                          f"{f.name} is used {len(self.uses[f])} times, so a change would hit every copy: make it in KiCad.")


def _references(symbol: list) -> set:
    """Every reference a placed symbol goes by: its field and each sheet instance's."""
    out = {symbols.text(_value(_props(symbol).get("Reference")))}
    inst = sexpr.child(symbol, "instances")
    for project in sexpr.children(inst, "project") if inst is not None else []:
        for path in sexpr.children(project, "path"):
            out.add(symbols.text(sexpr.value(sexpr.child(path, "reference"), default='""')))
    return out


def _value(prop: Optional[list]) -> str:
    return prop[2] if prop is not None else '""'


# ------------------------------------------------------------------ the changes
def set_property(sheets: Sheets, ref: str, name: str, value: str) -> None:
    f, sym = sheets.find(ref)
    prop = _props(sym).get(name)
    if prop is not None:
        sheets.replace(f, prop[2].start, prop[2].end, symbols.quote(value))
        return
    x, y = _mm(sexpr.child(sym, "at"))
    node = ["property", symbols.quote(name), symbols.quote(value), ["at", f"{x:g}", f"{y:g}", "0"],
            ["effects", ["font", ["size", "1.27", "1.27"]], ["hide", "yes"]]]
    last = list(sexpr.children(sym, "property"))[-1]
    sheets.insert(f, sheets.text[f].find("\n", last.end) + 1, [node], 2)


def _lib_pins(tree: list, instance: list) -> List[Tuple[str, str, float, float, str]]:
    """(number, name, x, y down, side) of the placed unit's pins, in the drawing's own mm. Unlike the generator's
    reader this accepts anything KiCad draws: several units, no pins at all, pins off the grid."""
    name = sexpr.value(sexpr.child(instance, "lib_name")) or sexpr.value(sexpr.child(instance, "lib_id"))
    drawing = next((s for s in sexpr.children(sexpr.child(tree, "lib_symbols"), "symbol") if s[1] == name), None)
    if drawing is None:
        raise Refused("", "SCH_SYMBOL_MISSING", f"The sheet holds no drawing for symbol {symbols.text(name)}.")
    placed = int(sexpr.value(sexpr.child(instance, "unit"), default="1"))
    out = []
    for unit in sexpr.children(drawing, "symbol"):
        parts = symbols.text(unit[1]).rsplit("_", 2)
        number, style = (int(parts[1]), int(parts[2])) if len(parts) == 3 else (1, 1)
        if number not in (0, placed) or style > 1:
            continue
        for pin in sexpr.children(unit, "pin"):
            at = sexpr.child(pin, "at")
            angle = int(float(at[3])) % 360 if len(at) > 3 else 0
            out.append((symbols.text(sexpr.value(sexpr.child(pin, "number"), default='""')),
                        symbols.text(sexpr.value(sexpr.child(pin, "name"), default='""')),
                        float(at[1]), -float(at[2]), symbols._SIDE_OF_ANGLE[angle]))
    return out


_TURN = {"left": "bottom", "bottom": "right", "right": "top", "top": "left"}  # a quarter turn counter-clockwise


def _pin_point(pin: tuple, instance: list) -> Tuple[Tuple[float, float], str]:
    """Where a placed pin ends, in mm, and the side it points to."""
    at = sexpr.child(instance, "at")
    angle = int(float(at[3])) % 360 if len(at) > 3 else 0
    dx, dy = rotate((pin[2], pin[3]), angle)
    side = pin[4]
    for _ in range(angle // 90):
        side = _TURN[side]
    mirror = sexpr.value(sexpr.child(instance, "mirror"))
    if mirror == "x":
        dy, side = -dy, {"top": "bottom", "bottom": "top"}.get(side, side)
    elif mirror == "y":
        dx, side = -dx, {"left": "right", "right": "left"}.get(side, side)
    x, y = _mm(at)
    return (round(x + dx, 3), round(y + dy, 3)), side


def _page(sheets: Sheets, f: Path) -> _Page:
    """A generator page for making new items on a sheet that already exists."""
    project = next((symbols.text(p[1]) for g in sheets.files for s in sexpr.children(sheets.parsed(g), "symbol")
                    for i in sexpr.children(s, "instances") for p in sexpr.children(i, "project")), sheets.root.stem)
    return _Page(_Project(project), f"edit-{f.name}", sheets.uses[f][0][1])


def _label_kind(sheets: Sheets, f: Path, net: str) -> str:
    """A local label where the sheet already names that net with one, else a global label."""
    local = any(symbols.text(n[1]) == net for n in sexpr.children(sheets.parsed(f), "label"))
    return "label" if local else "global_label"


def _net_key(sheets: Sheets, f: Path, net: str, have: set) -> str:
    """The name KiCad must report for `net` once a label for it is on sheet `f`."""
    if _label_kind(sheets, f, net) == "label":
        return sheets.uses[f][0][0] + net
    local = sorted(n for n in have if n.startswith("/") and n.rsplit("/", 1)[-1] == net)
    if net not in have and local:
        raise Refused(net, "SCH_NET_LOCAL", f"Net {net} is {', '.join(local)}, named by a label that does not reach "
                      "this sheet: a label here would start a second net. Connect it in KiCad.")
    return net


def _check_net(ref: str, net: str) -> None:
    if not net or model_mod._BAD_NET.search(net) or (net.upper() == "NC" and net != "NC"):
        raise Refused(ref, "SCH_BAD_NET", f"'{net}' is not a net name (write NC in capitals for an unused pin).")


def _label(page: _Page, kind: str, net: str, at, side: str) -> None:
    page.label(net, at, side)
    if kind == "label":
        node = page.items[-1]
        page.items[-1] = ["label"] + [c for c in node[1:] if not (isinstance(c, list) and c[0] == "shape")]


def _units(mm: float) -> float:
    return mm / GRID


def add_part(sheets: Sheets, ref: str, symbol: symbols.Symbol, value: str, footprint: str,
             nets: Dict[str, str], sheet: Optional[str] = None, fields: Optional[Dict[str, str]] = None) -> Path:
    """A new part below everything on the sheet, with a label (or no-connect) on each pin. Returns the file."""
    try:
        sheets.find(ref)
    except Refused as e:
        if e.finding["code"] != "SCH_NO_SUCH_PART":
            raise
    else:
        raise Refused(ref, "SCH_REF_TAKEN", f"{ref} is already in the schematic.")
    f = sheets.root
    if sheet:
        f = next((p for p in sheets.files if p.stem in (sheet, f"{sheets.root.stem}-{sheet}")), None)
        if f is None:
            raise Refused(ref, "SCH_NO_SUCH_SHEET", f"There is no sheet '{sheet}'.")
    sheets.single_use(ref, f)
    tree = sheets.parsed(f)

    ys, xs = [], []
    todo = [c for c in tree[1:] if isinstance(c, list) and c[0] not in ("lib_symbols", "sheet_instances")]
    while todo:
        node = todo.pop()
        if node[0] in ("at", "xy") and len(node) > 2:
            x, y = _mm(node)
            xs.append(x)
            ys.append(y)
        todo += [c for c in node[1:] if isinstance(c, list)]
    bx0, by0, bx1, by1 = body(symbol, Placed((0, 0), 0))
    left = round(_units(min(xs))) if xs else MARGIN
    top = round(_units(max(ys))) if ys else MARGIN
    at = (left - bx0 + 8, top - by0 + 10)

    page = _page(sheets, f)
    placed = Placed(at, 0)
    page.part(symbol, ref, value, footprint, placed, fields or {})
    for pin in symbol.pins:
        point, side = pin_position(symbol, placed, pin.number)
        if nets[pin.number] == "NC":
            page.items.append(["no_connect", ["at", f"{point[0] * GRID:g}", f"{point[1] * GRID:g}"],
                               page.uid("nc", ref, pin.number)])
        else:
            _label(page, _label_kind(sheets, f, nets[pin.number]), nets[pin.number], point, side)

    libs = sexpr.child(tree, "lib_symbols")
    if not any(symbols.text(s[1]) == symbol.lib_id for s in sexpr.children(libs, "symbol")):
        if "\n" in sheets.text[f][libs.start:libs.end]:
            sheets.insert(f, _close(sheets.text[f], libs), [page.libs[symbol.lib_id]], 2)
        else:  # written as an empty `(lib_symbols)`
            sheets.replace(f, libs.start, libs.end, dump(["lib_symbols", page.libs[symbol.lib_id]], 1))
    sheets.add_items(f, page.items)
    return f


def connect(sheets: Sheets, ref: str, pin: str, net: str) -> Tuple[str, Path]:
    """Moves one pin to `net`. Returns the pin number and the file."""
    f, instance = sheets.find(ref)
    tree = sheets.parsed(f)
    pins = _lib_pins(tree, instance)
    hits = [p for p in pins if p[0] == pin] or [p for p in pins if p[1] == pin]
    if len(hits) != 1:
        raise Refused(ref, "SCH_NO_SUCH_PIN", f"{ref} has {'no' if not hits else 'several'} pin(s) '{pin}'.")
    number = hits[0][0]
    point, side = _pin_point(hits[0], instance)

    wired = any(_mm(p) == point for w in sexpr.children(tree, "wire") for p in sexpr.children(sexpr.child(w, "pts"), "xy"))
    wired = wired or any(_mm(sexpr.child(p, "at")) == point for s in sexpr.children(tree, "sheet")
                         for p in sexpr.children(s, "pin"))
    wired = wired or any(_pin_point(p, other)[0] == point for other in sexpr.children(tree, "symbol")
                         if other.start != instance.start for p in _lib_pins(tree, other))
    labels = [n for kind in ("label", "global_label", "hierarchical_label") for n in sexpr.children(tree, kind)
              if _mm(sexpr.child(n, "at")) == point]
    if wired or len(labels) > 1 or any(n[0] == "hierarchical_label" for n in labels):
        raise Refused(ref, "SCH_PIN_WIRED",
                      f"{ref} pin {number} has wires, a power symbol or a sheet connection on it: change it in KiCad.")
    kind = None if net == "NC" else _label_kind(sheets, f, net)
    if labels:
        if kind == labels[0][0]:
            sheets.replace(f, labels[0][1].start, labels[0][1].end, symbols.quote(net))
            return number, f
        sheets.replace(f, labels[0].start, labels[0].end, "")
    markers = [n for n in sexpr.children(sheets.parsed(f), "no_connect") if _mm(sexpr.child(n, "at")) == point]
    for marker in reversed(markers):
        sheets.replace(f, marker.start, marker.end, "")
    page = _page(sheets, f)
    if net == "NC":
        page.items.append(["no_connect", ["at", f"{point[0]:g}", f"{point[1]:g}"], page.uid("nc", ref, number)])
    else:
        _label(page, kind, net, (_units(point[0]), _units(point[1])), side)
    sheets.add_items(f, page.items)
    return number, f


# ------------------------------------------------------------------ trying, checking, writing
def _state(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Each part's value and footprint, and each pin's net by KiCad's full name."""
    return {"parts": {c["ref"]: {"value": c["value"], "footprint": c["footprint"]} for c in data["components"]},
            "pins": {f"{c['ref']}.{k}": v for c in data["components"] for k, v in c["pins"].items()}}


def _name(net: str) -> str:
    """A net's name if a person gave it one; KiCad's own names change with the pins on the net."""
    return "" if net.startswith(("unconnected-", "Net-(", "nc:")) else net


def _nets_of(data: Dict[str, Any]) -> set:
    return {n["name"] for n in data["nets"]}


def _apply(sheets: Sheets, want: Dict[str, Dict[str, Any]], have: set, op: Dict[str, Any]) -> str:
    """One change to the sheets and the same change to the expected netlist."""
    ref = op["ref"]
    if op["op"] in ("set-value", "set-footprint"):
        key = op["op"][4:]
        set_property(sheets, ref, key.title(), op["text"])
        want["parts"][ref][key] = op["text"]
        return f"{ref}: {key} set to {op['text']}"
    if op["op"] == "set-field":
        if op["name"] in ("Reference", "Value", "Footprint"):
            raise Refused(ref, "SCH_RESERVED_FIELD",
                          f"'{op['name']}' is not set as a field (use set-value or set-footprint; renumber in KiCad).")
        set_property(sheets, ref, op["name"], op["text"])
        return f"{ref}: {op['name']} set to {op['text']}"
    if op["op"] == "connect":
        net = op["net"]
        _check_net(ref, net)
        number, f = connect(sheets, ref, op["pin"], net)
        pin = f"{ref}.{number}"
        want["pins"][pin] = f"nc:{pin}" if net == "NC" else _net_key(sheets, f, net, have)
        have.add(want["pins"][pin])
        return f"{ref} pin {number} connected to {net}"
    try:
        symbol = op.get("symbol_object") or symbols.load(op["symbol"], sheets.folder)
        nets = symbols.resolve(symbol, op["pins"])
    except symbols.SymbolError as e:
        raise Refused(ref, "SCH_SYMBOL_INVALID", str(e))
    for net in nets.values():
        _check_net(ref, net)
    value = op["value"] or symbol.lib_id.split(":")[-1]
    footprint = op["footprint"] or symbol.footprint
    f = add_part(sheets, ref, symbol, value, footprint, nets, op.get("sheet"), op.get("fields"))
    want["parts"][ref] = {"value": value, "footprint": footprint}
    for number, net in nets.items():
        pin = f"{ref}.{number}"
        want["pins"][pin] = f"nc:{pin}" if net == "NC" else _net_key(sheets, f, net, have)
        have.add(want["pins"][pin])
    return f"{ref} added ({symbol.lib_id}, {value})"


def _differences(want: Dict[str, Dict[str, Any]], got: Dict[str, Dict[str, Any]]) -> List[str]:
    out = []
    a, b = want["parts"], got["parts"]
    for ref in sorted(set(a) | set(b)):
        if ref not in a or ref not in b:
            out.append(f"{ref}: {'appeared' if ref not in a else 'is missing'}")
            continue
        out += [f"{ref}: {k} expected {a[ref][k]!r}, KiCad reads {b[ref][k]!r}"
                for k in ("value", "footprint") if a[ref][k] != b[ref][k]]

    # a pin with nothing on it may be absent from the netlist
    pins = sorted(set(want["pins"]) | set(got["pins"]))
    before = {p: want["pins"].get(p, f"nc:{p}") for p in pins}
    after = {p: got["pins"].get(p, f"nc:{p}") for p in pins}

    def mates(state: Dict[str, str]) -> Dict[str, frozenset]:
        groups: Dict[str, set] = {}
        for pin, net in state.items():
            groups.setdefault(net, set()).add(pin)
        return {pin: frozenset(groups[net]) for pin, net in state.items()}

    x, y = mates(before), mates(after)
    for p in pins:
        if _name(before[p]) != _name(after[p]):
            out.append(f"{p}: expected net {_name(before[p]) or '(none)'}, KiCad reads {_name(after[p]) or '(none)'}")
        elif x[p] != y[p]:
            out.append(f"{p}: the pins sharing its net would change ({', '.join(sorted(x[p] ^ y[p]))})")
    return out


def _backup(project_dir: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup, n = project_dir / "irona-out" / "sch-backup" / stamp, 1
    while backup.exists():
        n += 1
        backup = backup.with_name(f"{stamp}-{n}")
    backup.mkdir(parents=True)
    return backup


def _root_of(project_dir: Path) -> Tuple[Project, Sheets]:
    pr = Project(project_dir)
    if not pr.sch:
        raise MissingInput("no .kicad_sch in the project")
    return pr, Sheets(pr.dir, pr.sch.resolve())


def unreadable(pr: Project, data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A finding when KiCad cannot read the schematic's parts, so there is nothing to compare a change against."""
    # parts without pins (mounting holes, logos) are normal; unresolved pins or no parts at all are not
    problems = [p for p in circuit.check(data) if "have no pins" not in p]
    if not problems and not any(c["pins"] for c in data["components"]):
        problems = ["no part has any pins"]
    if not problems:
        return []
    return [finding(pr.sch.name, "SCH_UNREADABLE", "your_call",
                    f"KiCad cannot read this schematic: {'; '.join(problems)}.")]


def apply(project_dir: Path, ops: List[Dict[str, Any]], dry_run: bool = False):
    """Applies the changes that can be made. Returns (findings, data); refused ones are findings."""
    pr, sheets = _root_of(project_dir)
    open_files = [f.name for f in sheets.files if (f.parent / f"~{f.name}.lck").exists()]
    if open_files:
        return [finding(open_files[0], "SCH_OPEN_IN_KICAD", "your_call",
                        "The schematic is open in KiCad: close it first, or its next save would undo this.")], {}
    data = circuit.export(sheets.root)
    broken = unreadable(pr, data)
    if broken:
        return broken, {}
    want, have = _state(data), _nets_of(data)
    findings, done = [], []
    for op in ops:
        before_text, before_changed = dict(sheets.text), set(sheets.changed)
        before_want, before_have = copy.deepcopy(want), set(have)
        try:
            done.append(_apply(sheets, want, have, op))
        except (Refused, symbols.SymbolError) as e:
            sheets.text, sheets.changed, want, have = before_text, before_changed, before_want, before_have
            findings.append(e.finding if isinstance(e, Refused)
                            else finding(op["ref"], "SCH_SYMBOL_INVALID", "your_call", str(e)))
    data = {"changes": done, "files": sorted(f.name for f in sheets.changed), "written": False}
    if not done:
        return findings, data

    work = scratch_dir("irona-schedit-") / "project"
    shutil.copytree(pr.dir, work, ignore=shutil.ignore_patterns("irona-out", ".git", "*.bak", "*-backups", "*.lck"))
    for f in sheets.changed:
        _write(work / f.relative_to(pr.dir), sheets.text[f])
    result = circuit.export(work / sheets.root.relative_to(pr.dir))
    problems = _differences(want, _state(result))
    if problems:
        findings += [finding("", "SCH_NETLIST_MISMATCH", "needs_a_look", p) for p in problems]
        return findings, data
    findings += [finding("", "SCH_CHANGE", "suggested", line) for line in done]
    if dry_run:
        return findings, data

    backup = _backup(pr.dir)
    kept = {}
    for f in sheets.changed:
        kept[f] = backup / f.relative_to(pr.dir)
        kept[f].parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, kept[f])
    try:
        for f in sheets.changed:
            _write(f, sheets.text[f])
    except OSError:
        for f, old in kept.items():  # all sheets or none
            shutil.copy2(old, f)
        raise
    data["written"] = True
    try:
        circuit.write(circuit.export(sheets.root), pr.dir / circuit.CIRCUIT_FILE)
    except Exception as e:  # the sheets are right; only the derived file is stale
        findings.append(finding(circuit.CIRCUIT_FILE, "SCH_CIRCUIT_STALE", "needs_a_look",
                                f"The schematic was changed, but circuit.json could not be derived again: {e}"))
    return findings, data


def edit(project_dir: Path, op: Dict[str, Any], dry_run: bool = False):
    return apply(project_dir, [op], dry_run)


def sync(project_dir: Path, model_path: Optional[Path] = None, dry_run: bool = False):
    """Carries circuit.toml's changes into the schematic. Nothing is removed."""
    project_dir = Path(project_dir).resolve()
    path = Path(model_path) if model_path else project_dir / model_mod.MODEL_FILE
    if not path.is_file():
        raise MissingInput(f"Circuit model not found: {path}")
    try:
        model = model_mod.load(path)
    except model_mod.ModelError as e:
        return [finding(path.name, "SCH_MODEL_INVALID", "your_call", p) for p in e.problems], {}
    pr, sheets = _root_of(project_dir)
    data = circuit.export(sheets.root)
    broken = unreadable(pr, data)
    if broken:
        return broken, {}
    have = _state(data)
    lib_ids = {c["ref"]: c["lib_id"] for c in data["components"]}
    syms, nets, findings = build_mod._load_symbols(model, pr.dir)
    ops: List[Dict[str, Any]] = []
    several = len({p.sheet for p in model.parts}) > 1
    for part in model.parts:
        ref = part.ref
        if ref not in syms:
            continue
        sym = syms[ref]
        if ref not in have["parts"]:
            ops.append({"op": "add-part", "ref": ref, "symbol": sym.lib_id, "symbol_object": sym,
                        "value": part.value, "footprint": part.footprint, "pins": dict(part.pins),
                        "sheet": part.sheet if several else None, "fields": part.fields})
            continue
        if lib_ids[ref].split(":")[-1] != sym.lib_id.split(":")[-1]:
            findings.append(finding(ref, "SCH_SYNC_SYMBOL", "your_call",
                                    f"The model says {sym.lib_id}, the schematic has {lib_ids[ref]}: swap it in KiCad."))
            continue
        now = have["parts"][ref]
        for key in ("value", "footprint"):
            new = getattr(part, key)
            if new is not None and new != now[key]:
                ops.append({"op": f"set-{key}", "ref": ref, "text": new})
        if part.fields:
            try:
                _, instance = sheets.find(ref)
            except Refused as e:
                findings.append(e.finding)
            else:
                old = {k: _value(v) for k, v in _props(instance).items()}
                ops += [{"op": "set-field", "ref": ref, "name": k, "text": v}
                        for k, v in part.fields.items() if old.get(k) != symbols.quote(v)]
        for number, net in sorted(nets[ref].items()):
            now_net = _name(have["pins"].get(f"{ref}.{number}", ""))
            if (now_net.rsplit("/", 1)[-1] or "NC") != net:
                ops.append({"op": "connect", "ref": ref, "pin": number, "net": net})
    extra = sorted(set(have["parts"]) - {p.ref for p in model.parts})
    findings += [finding(r, "SCH_SYNC_EXTRA", "suggested",
                         f"{r} is in the schematic but not the model; it was left alone.") for r in extra]
    if not ops:
        if not findings:
            findings = [finding(pr.sch.name, "SCH_IN_SYNC", "suggested", "The schematic already matches the model.")]
        return findings, {"changes": [], "written": False}
    more, result = apply(project_dir, ops, dry_run)
    if result.get("written") and any(o.get("symbol", "").startswith(symbols.GENERATED + ":") for o in ops):
        build_mod._register_library(model, pr.dir, _backup(pr.dir))
    return findings + more, result
