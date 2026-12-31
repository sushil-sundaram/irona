"""Finding footprints and reading what placement needs from them: the courtyard box and the pad centres."""

import difflib
import math
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

from irona import sexpr

Box = Tuple[float, float, float, float]
MARGIN = 0.25  # courtyard drawn around the pads of a footprint that has none


class FootprintMissing(Exception):
    pass


@dataclass(frozen=True)
class Geometry:
    box: Box
    pads: Dict[str, Tuple[float, float]]
    through_hole: bool = False
    copper: Tuple[Tuple[str, Box], ...] = ()  # (pad number, its box), every piece of copper


def _library_dirs() -> List[Path]:
    dirs = [Path(v) for k, v in sorted(os.environ.items(), reverse=True)
            if re.fullmatch(r"KICAD\d*_FOOTPRINT_DIR", k)]
    dirs.append(Path("/usr/share/kicad/footprints"))
    try:
        r = subprocess.run(["flatpak", "info", "--show-location", "org.kicad.KiCad.Library.Footprints"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            dirs.append(Path(r.stdout.strip()) / "files" / "footprints")
    except (OSError, subprocess.TimeoutExpired):
        pass
    return dirs


def _expand(uri: str, project_dir: Path) -> Path:
    def value(m):
        name = m.group(1)
        if name == "KIPRJMOD":
            return str(project_dir)
        if name in os.environ:
            return os.environ[name]
        if re.fullmatch(r"KICAD\d*_FOOTPRINT_DIR", name):
            return str(next((d for d in _library_dirs() if d.is_dir()), m.group(0)))
        return m.group(0)
    return Path(re.sub(r"\$\{(\w+)\}", value, uri))


def find(fpid: str, project_dir: Path) -> Path:
    """The .kicad_mod file of `Library:Name`."""
    nick, _, name = fpid.partition(":")
    if not nick or not name:
        raise FootprintMissing(f"'{fpid}' is not a footprint name (Library:Name)" if fpid else "no footprint is named")
    libraries = []
    table = Path(project_dir) / "fp-lib-table"
    if table.exists():
        for lib in sexpr.children(sexpr.parse(table.read_text(encoding="utf-8")), "lib"):
            if sexpr.value(sexpr.child(lib, "name")) == nick:
                libraries = [_expand(sexpr.value(sexpr.child(lib, "uri"), default=""), Path(project_dir))]
    libraries = libraries or [d / f"{nick}.pretty" for d in _library_dirs()]
    for folder in libraries:
        if (folder / f"{name}.kicad_mod").is_file():
            return folder / f"{name}.kicad_mod"
    if any(folder.is_dir() for folder in libraries):
        names = [p.stem for folder in libraries for p in folder.glob("*.kicad_mod")]
        close = difflib.get_close_matches(name, names, n=5, cutoff=0.5)
        raise FootprintMissing(f"footprint {fpid} is not in its library"
                               + (f"; close names: {', '.join(close)}" if close else ""))
    raise FootprintMissing(f"footprint library '{nick}' is neither in fp-lib-table nor installed with KiCad")


def _points(node: list) -> List[Tuple[float, float]]:
    def xy(name):
        c = sexpr.child(node, name)
        return (float(c[1]), float(c[2])) if c else None

    head = node[0]
    if head == "fp_circle":
        (cx, cy), (ex, ey) = xy("center"), xy("end")
        r = math.hypot(ex - cx, ey - cy)
        return [(cx - r, cy - r), (cx + r, cy + r)]
    if head == "fp_poly":
        pts = sexpr.child(node, "pts")
        return [(float(p[1]), float(p[2])) for p in sexpr.children(pts, "xy")] if pts else []
    return [p for p in (xy("start"), xy("mid"), xy("end")) if p]


def _turn(x: float, y: float, degrees: float) -> Tuple[float, float]:
    """KiCad's rotation: counter-clockwise on screen (y down)."""
    a = math.radians(degrees)
    return x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)


def read(node: list) -> Geometry:
    """Geometry in the footprint's own coordinates, from a .kicad_mod or a board's (footprint ...)."""
    court: List[Tuple[float, float]] = []
    for item in node[1:]:
        if isinstance(item, list) and item and str(item[0]).startswith("fp_"):
            if str(sexpr.value(sexpr.child(item, "layer"), default="")).endswith("CrtYd"):
                court += _points(item)
    at = sexpr.child(node, "at")
    footprint_angle = float(at[3]) if at and len(at) > 3 else 0.0  # board footprints: pad angles are absolute
    pads: Dict[str, Tuple[float, float]] = {}
    corners: List[Tuple[float, float]] = []
    copper: List[Tuple[str, Box]] = []
    through = False
    for pad in sexpr.children(node, "pad"):
        p, size = sexpr.child(pad, "at"), sexpr.child(pad, "size")
        x, y = float(p[1]), float(p[2])
        angle = (float(p[3]) if len(p) > 3 else 0.0) - footprint_angle
        w, h = (float(size[1]), float(size[2])) if size else (0.0, 0.0)
        own = []
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            dx, dy = _turn(sx * w / 2, sy * h / 2, angle)
            own.append((x + dx, y + dy))
        corners += own
        number = pad[1] if len(pad) > 1 and isinstance(pad[1], str) else ""
        if number:
            copper.append((number, (min(c[0] for c in own), min(c[1] for c in own),
                                    max(c[0] for c in own), max(c[1] for c in own))))
        if number:
            pads.setdefault(number, (x, y))
        through = through or (len(pad) > 2 and pad[2] in ("thru_hole", "np_thru_hole"))
    margin = 0.0 if court else MARGIN
    points = court + corners if court else corners
    if not points:
        points = [(0.0, 0.0)]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    box = tuple(round(v, 4) for v in (min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin))
    return Geometry(box, pads, through, tuple(copper))
