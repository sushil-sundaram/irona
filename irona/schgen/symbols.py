"""
KiCad symbols for the generator: find a library, copy a symbol (flattening `extends`), and reduce it to integer
grid geometry (1.27 mm units, y down). Library coordinates are y up; they are flipped here and nowhere else.
"""

import difflib
import math
import os
import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona import sexpr
from irona.contract import MissingInput

GRID = 1.27
GENERATED = "irona_generated"
Box = Tuple[int, int, int, int]
_SIDE_OF_ANGLE = {0: "left", 180: "right", 270: "top", 90: "bottom"}


class SymbolError(Exception):
    pass


class SymbolMissing(SymbolError):
    def __init__(self, lib_id: str, close: List[str]):
        super().__init__(f"symbol {lib_id} is not in its library" + (f" (close: {', '.join(close)})" if close else ""))
        self.lib_id, self.close = lib_id, close


@dataclass(frozen=True)
class Pin:
    number: str
    name: str
    type: str
    at: Tuple[int, int]
    side: str
    hidden: bool = False


@dataclass(frozen=True)
class Symbol:
    lib_id: str
    sexpr: list  # atoms keep their quotes; the name is the bare part name
    pins: Tuple[Pin, ...]
    body: Box
    footprint: str

    def __hash__(self):
        return hash(self.lib_id)


def text(atom: str) -> str:
    """The value of an atom that may be quoted."""
    if len(atom) >= 2 and atom[0] == '"':
        return atom[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return atom


def quote(value: str) -> str:
    return '"%s"' % value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


# ---------------------------------------------------------------------- finding libraries
def _symbol_dirs() -> List[Path]:
    dirs = [Path(v) for k, v in sorted(os.environ.items(), reverse=True)
            if re.fullmatch(r"KICAD\d*_SYMBOL_DIR", k)]
    dirs.append(Path("/usr/share/kicad/symbols"))
    try:
        r = subprocess.run(["flatpak", "info", "--show-location", "org.kicad.KiCad.Library.Symbols"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            dirs.append(Path(r.stdout.strip()) / "files" / "symbols")
    except (OSError, subprocess.TimeoutExpired):
        pass
    return dirs


def _expand(uri: str, project_dir: Path) -> Path:
    """A library path with KiCad's ${...} variables filled in."""
    def value(m):
        name = m.group(1)
        if name == "KIPRJMOD":
            return str(project_dir)
        if name in os.environ:
            return os.environ[name]
        if re.fullmatch(r"KICAD\d*_SYMBOL_DIR", name):
            return str(next((d for d in _symbol_dirs() if d.is_dir()), m.group(0)))
        return m.group(0)
    return Path(re.sub(r"\$\{(\w+)\}", value, uri))


def find_library(nick: str, project_dir: Path) -> Path:
    table = Path(project_dir) / "sym-lib-table"
    if table.exists():
        for lib in sexpr.children(sexpr.parse(table.read_text(encoding="utf-8")), "lib"):
            if sexpr.value(sexpr.child(lib, "name")) == nick:
                uri = sexpr.value(sexpr.child(lib, "uri"), default="")
                path = _expand(uri, project_dir)
                if path.is_file():
                    return path
                raise MissingInput(f"sym-lib-table points {nick} at {path}, which does not exist")
    for d in _symbol_dirs():
        if (d / f"{nick}.kicad_sym").is_file():
            return d / f"{nick}.kicad_sym"
    raise MissingInput(f"Symbol library '{nick}' is neither in the project's sym-lib-table nor installed with KiCad")


@lru_cache(maxsize=16)
def _library(path: str, mtime: float) -> Dict[str, list]:
    root = sexpr.parse(Path(path).read_text(encoding="utf-8"), keep_quotes=True)
    return {text(s[1]).split(":")[-1]: s for s in sexpr.children(root, "symbol")}


# ---------------------------------------------------------------------- geometry
def _units(v: float, what: str) -> int:
    n = round(v / GRID)
    if abs(n * GRID - v) > 0.01:
        raise SymbolError(f"{what} is at {v} mm, off the 1.27 mm grid")
    return n


def _xy(node: list) -> Tuple[float, float]:
    return float(node[1]), -float(node[2])


def _graphic_points(node: list) -> List[Tuple[float, float]]:
    head = node[0]
    if head == "rectangle":
        return [_xy(sexpr.child(node, "start")), _xy(sexpr.child(node, "end"))]
    if head == "circle":
        (x, y), r = _xy(sexpr.child(node, "center")), float(sexpr.child(node, "radius")[1])
        return [(x - r, y - r), (x + r, y + r)]
    if head == "arc":
        return [_xy(sexpr.child(node, k)) for k in ("start", "mid", "end") if sexpr.child(node, k)]
    if head in ("polyline", "bezier"):
        return [_xy(p) for p in sexpr.children(sexpr.child(node, "pts"), "xy")]
    return []


def from_sexpr(lib_id: str, node: list) -> Symbol:
    """A flattened symbol expression (atoms with quotes) to a Symbol."""
    pins: List[Pin] = []
    points: List[Tuple[float, float]] = []
    for unit in sexpr.children(node, "symbol"):
        m = re.search(r"_(\d+)_(\d+)$", text(unit[1]))
        number, style = (int(m.group(1)), int(m.group(2))) if m else (1, 1)
        if style > 1:  # alternate (De Morgan) drawing
            continue
        if number > 1:
            raise SymbolError(f"{lib_id} has several units; multi-unit symbols are not supported")
        for item in unit[2:]:
            if not isinstance(item, list):
                continue
            points += _graphic_points(item)
            if item[0] != "pin":
                continue
            at = sexpr.child(item, "at")
            num = text(sexpr.value(sexpr.child(item, "number"), default=""))
            angle = int(float(at[3])) % 360 if len(at) > 3 else 0
            hide = sexpr.child(item, "hide")
            pins.append(Pin(num, text(sexpr.value(sexpr.child(item, "name"), default="")), item[1],
                            (_units(float(at[1]), f"{lib_id} pin {num}"),
                             _units(-float(at[2]), f"{lib_id} pin {num}")),
                            _SIDE_OF_ANGLE[angle], "hide" in item or bool(hide and "yes" in hide)))
    if not pins and not lib_id.startswith("Mechanical:"):  # mounting holes and fiducials
        raise SymbolError(f"{lib_id} has no pins")
    if not points:
        points = [(p.at[0] * GRID, p.at[1] * GRID) for p in pins]
    xs, ys = [p[0] / GRID for p in points], [p[1] / GRID for p in points]
    body = (math.floor(min(xs) + 0.01), math.floor(min(ys) + 0.01), math.ceil(max(xs) - 0.01),
            math.ceil(max(ys) - 0.01))
    props = {text(p[1]): text(p[2]) for p in sexpr.children(node, "property")}
    return Symbol(lib_id, node, tuple(pins), body, props.get("Footprint", ""))


def _flatten(library: Dict[str, list], name: str, seen: Tuple[str, ...] = ()) -> list:
    node = library[name]
    parent = sexpr.value(sexpr.child(node, "extends"))
    if parent is None:
        return node
    parent = text(parent)
    if parent not in library or parent in seen:
        raise SymbolError(f"symbol {name} extends {parent}, which cannot be resolved")
    base = _flatten(library, parent, seen + (name,))
    own = {text(p[1]): p for p in sexpr.children(node, "property")}
    out: list = ["symbol", node[1]]
    for item in base[2:]:
        if isinstance(item, list) and item[0] == "property":
            out.append(own.pop(text(item[1]), item))
        elif isinstance(item, list) and item[0] == "symbol":
            suffix = re.search(r"_\d+_\d+$", text(item[1])).group(0)
            out.append(["symbol", quote(name + suffix)] + item[2:])
        else:
            out.append(item)
    first_unit = next((i for i, x in enumerate(out) if isinstance(x, list) and x[0] == "symbol"), len(out))
    out[first_unit:first_unit] = own.values()
    return out


def load(lib_id: str, project_dir: Path) -> Symbol:
    nick, _, name = lib_id.partition(":")
    path = find_library(nick, project_dir)
    library = _library(str(path), path.stat().st_mtime)
    if name not in library:
        raise SymbolMissing(lib_id, difflib.get_close_matches(name, library, n=5, cutoff=0.5))
    return from_sexpr(lib_id, _flatten(library, name))


# ---------------------------------------------------------------------- pins to nets
def resolve(symbol: Symbol, pins: Dict[str, str]) -> Dict[str, str]:
    """{pin number: net or "NC"} from a model part's `pins`, keyed by pin number or name."""
    out: Dict[str, str] = {}
    problems: List[str] = []
    numbers = {p.number for p in symbol.pins}
    for key, net in pins.items():
        hits = [key] if key in numbers else [p.number for p in symbol.pins if p.name == key]
        if not hits:
            have = ", ".join(f"{p.number} {p.name}".rstrip(" ~") for p in symbol.pins)
            problems.append(f"there is no pin '{key}' (the pins are {have})")
        for n in hits:
            if out.get(n, net) != net:
                problems.append(f"pin {n} is given two nets")
            out[n] = net
    missing = sorted(numbers - set(out))
    if missing:
        problems.append(f"pin(s) {', '.join(missing)} not listed (give a net or \"NC\")")
    stacked: Dict[Tuple[int, int], set] = {}
    for p in symbol.pins:
        stacked.setdefault(p.at, set()).add(out.get(p.number))
    for at, nets in stacked.items():
        if len(nets) > 1:
            where = ", ".join(p.number for p in symbol.pins if p.at == at)
            problems.append(f"pins {where} are stacked on one point and must share a net")
    if problems:
        raise SymbolError(f"{symbol.lib_id}: " + "; ".join(problems))
    return out


# ---------------------------------------------------------------------- box symbols
def box_symbol(name: str, pins: list) -> list:
    """A rectangle symbol from a pin table (model.PinDef), in KiCad's library format."""
    by_side = {s: [p for p in pins if p.side == s] for s in ("left", "right", "top", "bottom")}
    rows = max(len(by_side["left"]), len(by_side["right"]), 1)
    cols = max(len(by_side["top"]), len(by_side["bottom"]), 1)
    # half sizes in grid units; pins are 2 units (2.54 mm) apart
    half_h = rows + 1
    half_w = max(cols + 1, 4 if (by_side["left"] or by_side["right"]) else 2)
    length = 2

    def mm(units: int) -> str:
        return f"{units * GRID:g}"

    def font():
        return ["effects", ["font", ["size", "1.27", "1.27"]]]

    drawn = []
    for side, group in by_side.items():
        for i, p in enumerate(group):
            offset = -(len(group) - 1) + 2 * i  # centred, 2 units apart
            if side in ("left", "right"):
                x = -(half_w + length) if side == "left" else half_w + length
                y, angle = -offset, 0 if side == "left" else 180  # library y is up
            else:
                y = half_h + length if side == "top" else -(half_h + length)
                x, angle = offset, 270 if side == "top" else 90
            drawn.append(["pin", p.type, "line", ["at", mm(x), mm(y), str(angle)], ["length", mm(length)],
                          ["name", quote(p.name or "~"), font()], ["number", quote(p.number), font()]])
    order = {p.number: i for i, p in enumerate(pins)}
    drawn.sort(key=lambda d: order[text(d[6][1])])

    def prop(key, value, y, hide=False):
        effects = font() + ([["hide", "yes"]] if hide else [])
        return ["property", quote(key), quote(value), ["at", "0", mm(y), "0"], effects]

    return ["symbol", quote(name),
            prop("Reference", "U", half_h + 3), prop("Value", name, -(half_h + 3)),
            prop("Footprint", "", 0, True), prop("Datasheet", "", 0, True),
            ["symbol", quote(f"{name}_0_1"),
             ["rectangle", ["start", mm(-half_w), mm(half_h)], ["end", mm(half_w), mm(-half_h)],
              ["stroke", ["width", "0.254"], ["type", "default"]], ["fill", ["type", "background"]]]],
            ["symbol", quote(f"{name}_1_1")] + drawn]
