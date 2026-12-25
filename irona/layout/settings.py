"""`board.toml` and `placement.toml`. Both are optional data files; every problem in one is reported at once.
Coordinates are millimetres from the outline's top-left corner, x right, y down."""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

BOARD_FILE, PLACEMENT_FILE = "board.toml", "placement.toml"
EDGES = ("left", "right", "top", "bottom")
COPPER = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")


class SettingsError(Exception):
    def __init__(self, problems: List[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class BoardSettings:
    size: Optional[Tuple[float, float]] = None
    layers: int = 2
    thickness: float = 1.6
    hole_footprint: str = ""
    hole_inset: float = 4.0
    zones: List[Tuple[str, List[str]]] = field(default_factory=list)
    keepouts: List[Tuple[float, float, float, float]] = field(default_factory=list)


@dataclass
class Placement:
    fixed: Dict[str, Tuple[float, float, int]] = field(default_factory=dict)
    edge: Dict[str, str] = field(default_factory=dict)
    anchors: Dict[str, Tuple[str, str]] = field(default_factory=dict)
    hot_loop: List[str] = field(default_factory=list)
    halo_mm: Dict[str, float] = field(default_factory=dict)
    groups: Dict[str, List[str]] = field(default_factory=dict)
    group_order: List[str] = field(default_factory=list)


def _read(path: Path, allowed: Iterable[str]) -> Tuple[Dict[str, Any], List[str]]:
    path = Path(path)
    if not path.exists():
        return {}, []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise SettingsError([f"{path.name}: {e}"])
    return data, [f"{path.name}: unknown key '{k}'" for k in data if k not in allowed]


def _numbers(value: Any, count: int) -> bool:
    return (isinstance(value, list) and len(value) == count
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value))


def load_board(path: Path) -> BoardSettings:
    data, problems = _read(path, ("size", "layers", "thickness", "holes", "zone", "keepout"))
    out = BoardSettings()
    if "size" in data:
        if _numbers(data["size"], 2) and min(data["size"]) > 0:
            out.size = (float(data["size"][0]), float(data["size"][1]))
        else:
            problems.append("size must be [width, height] in mm")
    out.layers = data.get("layers", 2)
    if out.layers not in (2, 4):
        problems.append("layers must be 2 or 4")
    out.thickness = data.get("thickness", 1.6)
    if not _numbers([out.thickness], 1) or out.thickness <= 0:
        problems.append("thickness must be a number of mm")
    holes = data.get("holes", {})
    if holes != {}:
        if isinstance(holes, dict) and isinstance(holes.get("footprint"), str) and _numbers([holes.get("inset", 4.0)], 1):
            out.hole_footprint, out.hole_inset = holes["footprint"], float(holes.get("inset", 4.0))
        else:
            problems.append("holes needs a 'footprint' name and a numeric 'inset'")
    valid = COPPER if out.layers == 4 else ("F.Cu", "B.Cu")
    def tables(key: str) -> list:
        value = data.get(key, [])
        if isinstance(value, list) and all(isinstance(v, dict) for v in value):
            return value
        problems.append(f"{key} must be written [[{key}]]")
        return []

    for zone in tables("zone"):
        net, layers = zone.get("net"), zone.get("layers", ["F.Cu", "B.Cu"])
        if not isinstance(net, str) or not net:
            problems.append("each zone needs a net")
        elif not isinstance(layers, list) or not layers or any(l not in valid for l in layers):
            problems.append(f"zone {net}: layers must be from {', '.join(valid)}")
        else:
            out.zones.append((net, layers))
    for keep in tables("keepout"):
        rect = keep.get("rect")
        if _numbers(rect, 4) and rect[0] < rect[2] and rect[1] < rect[3]:
            out.keepouts.append(tuple(float(v) for v in rect))
        else:
            problems.append("each keepout needs rect = [left, top, right, bottom]")
    if problems:
        raise SettingsError(problems)
    return out


def load_placement(path: Path, refs: Iterable[str]) -> Placement:
    keys = ("fixed", "accepted", "edge", "anchors", "hot_loop", "halo_mm", "groups", "group_order")
    data, problems = _read(path, keys)
    refs, out = set(refs), Placement()

    def table(key: str) -> dict:
        value = data.get(key, {})
        if isinstance(value, dict):
            return value
        problems.append(f"{key} must be a table")
        return {}

    def names(value: Any, what: str) -> List[str]:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            problems.append(f"{what} must be a list of names")
            return []
        return value

    def known(ref: str, what: str) -> None:
        if ref not in refs:
            problems.append(f"{what}: there is no part {ref}")

    for ref, at in table("fixed").items():
        known(ref, "fixed")
        if _numbers(at, 3):
            out.fixed[ref] = (float(at[0]), float(at[1]), float(at[2]) % 360)
        else:
            problems.append(f"fixed {ref}: needs [x, y, rotation]")
    for ref, at in table("accepted").items():  # written by the KiCad plugin; parts since removed are ignored
        if not _numbers(at, 3):
            problems.append(f"accepted {ref}: needs [x, y, rotation]")
        elif ref in refs:
            out.fixed.setdefault(ref, (float(at[0]), float(at[1]), float(at[2]) % 360))
    for ref, side in table("edge").items():
        known(ref, "edge")
        if side in EDGES:
            out.edge[ref] = side
        else:
            problems.append(f"edge {ref}: '{side}' is not one of {', '.join(EDGES)}")
    for ref, anchor in table("anchors").items():
        known(ref, "anchors")
        if isinstance(anchor, list) and len(anchor) == 2 and all(isinstance(a, str) for a in anchor):
            known(anchor[0], "anchors")
            out.anchors[ref] = (anchor[0], anchor[1])
        else:
            problems.append(f"anchors {ref}: needs [part, net]")
    for ref, halo in table("halo_mm").items():
        known(ref, "halo_mm")
        if _numbers([halo], 1) and halo >= 0:
            out.halo_mm[ref] = float(halo)
        else:
            problems.append(f"halo_mm {ref}: needs a number of mm")
    out.hot_loop = names(data.get("hot_loop", []), "hot_loop")
    for ref in out.hot_loop:
        known(ref, "hot_loop")
    for group, members in table("groups").items():
        out.groups[group] = names(members, f"groups {group}")
        for ref in out.groups[group]:
            known(ref, f"groups {group}")
    out.group_order = names(data.get("group_order", []), "group_order")
    problems += [f"group_order: there is no group {g}" for g in out.group_order if g not in out.groups]
    if problems:
        raise SettingsError(problems)
    return out
