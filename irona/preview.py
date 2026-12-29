"""What the KiCad plugin shows before changing anything: proposed positions or critical tracks, worked out from the
saved files, and the `placement.toml` edit that pins an accepted placement. No KiCad imports."""

import json
import re
import tomllib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona import sexpr
from irona.layout import settings
from irona.layout.commands import _backup, place_board
from irona.route import pours as route_pours
from irona.route.commands import route_critical
from irona.schgen.build import project_name


class Stale(Exception):
    """The board or its files are not what the preview was made from."""


@dataclass
class Plan:
    pcb: Path
    findings: List[Dict[str, Any]]
    state: Any                                   # the saved board the plan was worked out from
    stamp: Tuple[bytes, ...]                     # board and placement.toml as they were
    moves: Dict[str, List[float]] = field(default_factory=dict)
    fixed: Dict[str, List[float]] = field(default_factory=dict)
    boxes: Dict[str, List[float]] = field(default_factory=dict)
    copper: Optional[Dict[str, list]] = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])  # names its drawing on the board


def _xy(node) -> Tuple[float, float]:
    return round(float(node[1]), 3), round(float(node[2]), 3)


def file_state(pcb: Path):
    """The parts, tracks, vias and outline of a saved board, comparable with `kicad_board.state`."""
    root = sexpr.parse(Path(pcb).read_text(encoding="utf-8"))
    parts, copper = [], []
    for node in sexpr.children(root, "footprint"):
        at = sexpr.child(node, "at")
        angle = float(at[3]) if len(at) > 3 else 0.0
        locked = "locked" in node or sexpr.value(sexpr.child(node, "locked")) == "yes"
        parts.append((sexpr.properties(node).get("Reference", ""), *_xy(at), round(angle % 360, 2) % 360,
                      sexpr.value(sexpr.child(node, "layer"), default="F.Cu"), locked))
    for kind in ("segment", "arc"):
        copper += [(_xy(sexpr.child(n, "start")), _xy(sexpr.child(n, "end"))) for n in sexpr.children(root, kind)]
    copper += [(_xy(sexpr.child(n, "at")),) * 2 for n in sexpr.children(root, "via")]
    outline = []
    for kind, keys in (("line", ("start", "end")), ("rect", ("start", "end")), ("arc", ("start", "end")),
                       ("circle", ("center", "end")), ("poly", ())):
        for n in sexpr.children(root, f"gr_{kind}"):
            if sexpr.value(sexpr.child(n, "layer")) != "Edge.Cuts":
                continue
            points = [_xy(sexpr.child(n, k)) for k in keys]
            if kind == "poly":
                points = [_xy(p) for p in sexpr.children(sexpr.child(n, "pts"), "xy")]
            outline.append(outline_item(kind, *points))
    return sorted(parts), sorted(copper), sorted(outline)


def _files(project_dir: Path) -> Tuple[Path, Path]:
    project_dir = Path(project_dir).resolve()
    return project_dir / f"{project_name(project_dir)}.kicad_pcb", project_dir / settings.PLACEMENT_FILE


def stamp(pcb: Path) -> Tuple[bytes, ...]:
    """The contents of everything a preview is worked out from."""
    files = [*_files(Path(pcb).parent), *(Path(pcb).parent / n for n in ("routing.toml", "circuit.json", "sim.toml"))]
    return tuple(p.read_bytes() if p.exists() else b"" for p in files)


def outline_item(kind: str, *points) -> tuple:
    """One Edge.Cuts drawing, the same whether read from the file or from the open board."""
    pts = [(round(x, 3), round(y, 3)) for x, y in points]
    return (kind, tuple(pts if kind == "circle" else sorted(pts)))


def _from_saved(project_dir: Path, run) -> Tuple[Path, Any, Tuple[bytes, ...], List, Dict]:
    """Runs `run` on the saved files and refuses the result if they were saved over while it worked."""
    pcb = _files(project_dir)[0]
    state, before = file_state(pcb) if pcb.exists() else None, stamp(pcb)
    findings, info = run(project_dir, dry_run=True)
    if stamp(pcb) != before:
        raise Stale("the board or placement.toml was saved while the preview was being worked out: preview again")
    return pcb, state, before, findings, info


def place(project_dir: Path) -> Plan:
    pcb, state, before, findings, info = _from_saved(project_dir, place_board)
    return Plan(pcb, findings, state, before, info.get("moves", {}), info.get("fixed", {}), info.get("boxes", {}))


def route(project_dir: Path) -> Plan:
    pcb, state, before, findings, info = _from_saved(project_dir, route_critical)
    return Plan(pcb, findings, state, before, copper=info.get("copper"))


def pours(project_dir: Path) -> Plan:
    pcb, state, before, findings, info = _from_saved(project_dir, route_pours.add)
    return Plan(pcb, findings, state, before, copper=info.get("copper"))


@dataclass
class Accepted:
    """An accepted placement, kept so that Ctrl+Z in KiCad can take `placement.toml` back too."""
    path: Path
    old: Optional[str]                        # the file before; None when there was none
    new: str
    was: Dict[str, Tuple[float, float, float]]  # where the moved parts were
    now: Dict[str, Tuple[float, float, float]]  # and where accepting put them

    def follow(self, positions: Dict[str, Tuple[float, float, float]]) -> None:
        """Makes the file match the board after an undo or redo. A file edited since is left alone."""
        text = self.path.read_text(encoding="utf-8") if self.path.exists() else None
        here = {r: positions.get(r) for r in self.now}
        if here == self.was and text == self.new:
            if self.old is None:
                self.path.unlink()
            else:
                self.path.write_text(self.old, encoding="utf-8")
        elif here == self.now and text == self.old:
            self.path.write_text(self.new, encoding="utf-8")


_HEADER = re.compile(r"^\s*\[")


def _without_accepted(text: str) -> str:
    """`text` less the `accepted` table written before; comments that lead into the next table stay."""
    out: List[str] = []
    inside, held = False, []
    for line in text.splitlines():
        if _HEADER.match(line):
            inside = bool(re.match(r"^\s*\[\s*accepted\s*\]", line))
            out += held
            held = []
            if inside:
                continue
        elif inside:
            if not line.strip() or line.lstrip().startswith("#"):
                held.append(line)
            else:
                held = []
            continue
        out.append(line)
    return "\n".join(out + held).rstrip()


def write_accepted(path: Path, accepted: Dict[str, List[float]]) -> None:
    """Puts the accepted positions in placement.toml's own `[accepted]` table, replacing the last one. Everything
    else, `fixed` included, is left as written, and a copy of the old file is kept.

    Raises ValueError, changing nothing, when the file cannot be edited safely."""
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    before = tomllib.loads(text)
    rows = [f"{r if re.fullmatch(r'[A-Za-z0-9_-]+', r) else json.dumps(r)} = {json.dumps(list(p))}"
            for r, p in sorted(accepted.items())]
    head = _without_accepted(text)
    new = (head + "\n\n" if head else "") + "[accepted]  # positions accepted in KiCad; delete to place afresh\n"
    new += "\n".join(rows) + "\n"
    if tomllib.loads(new) != {**before, "accepted": {r: list(p) for r, p in accepted.items()}}:
        raise ValueError(f"{path.name} could not be edited safely; add the positions by hand")
    if path.exists():
        _backup(path.parent, path)
    path.write_text(new, encoding="utf-8")
