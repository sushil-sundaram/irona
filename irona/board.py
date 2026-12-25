"""
A parsed .kicad_pcb (KiCad 6–10): nets, tracks, vias, footprints with pads and courtyards, board
outline and filled zones, in board coordinates (mm). Shared by the DRC engine, the simulator and the
SI/PI review so the board is read one way.

Built on `irona.sexpr`, so it does not depend on how KiCad indents or orders its files.
"""

import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from irona import sexpr

Point = Tuple[float, float]


# --------------------------------------------------------------------------- geometry helpers
def _num(node, index: int = 1, default: float = 0.0) -> float:
    v = sexpr.value(node, index)
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _xy(node) -> Optional[Point]:
    """`(start x y)` / `(at x y …)` / `(xy x y)` -> (x, y)."""
    if node is None:
        return None
    return (_num(node, 1), _num(node, 2))


def transform(local: Point, origin: Point, angle_deg: float) -> Point:
    """Footprint-local point -> board point. KiCad angles are counter-clockwise on screen (y down)."""
    a = math.radians(angle_deg)
    x, y = local
    return (origin[0] + x * math.cos(a) + y * math.sin(a), origin[1] - x * math.sin(a) + y * math.cos(a))


def arc_points(start: Point, mid: Point, end: Point, steps: int = 8) -> List[Point]:
    """Polyline through a three-point arc (falls back to the chord when the points are collinear)."""
    (x1, y1), (x2, y2), (x3, y3) = start, mid, end
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [start, end]
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a1, a2, a3 = (math.atan2(p[1] - uy, p[0] - ux) for p in (start, mid, end))

    def ccw(a, b):  # angle from a to b, counter-clockwise, in [0, 2pi)
        return (b - a) % (2 * math.pi)

    sweep = ccw(a1, a3)
    if ccw(a1, a2) > sweep:  # mid not on the ccw path: go the other way
        sweep -= 2 * math.pi
    return [(ux + r * math.cos(a1 + sweep * i / steps), uy + r * math.sin(a1 + sweep * i / steps)) for i in range(steps + 1)]


def circle_points(center: Point, radius: float, steps: int = 16) -> List[Point]:
    return [(center[0] + radius * math.cos(2 * math.pi * i / steps), center[1] + radius * math.sin(2 * math.pi * i / steps))
            for i in range(steps)]


def point_segment_distance(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    if dx == 0 and dy == 0:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _segments_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    return (o1 * o2 < 0) and (o3 * o4 < 0)


def segment_segment_distance(a: Point, b: Point, c: Point, d: Point) -> float:
    if _segments_intersect(a, b, c, d):
        return 0.0
    return min(point_segment_distance(a, c, d), point_segment_distance(b, c, d),
               point_segment_distance(c, a, b), point_segment_distance(d, a, b))


def box_distance(b1: Sequence[float], b2: Sequence[float]) -> float:
    """Gap between two axis-aligned boxes (x0, y0, x1, y1); 0 when they touch or overlap."""
    dx = max(0.0, b2[0] - b1[2], b1[0] - b2[2])
    dy = max(0.0, b2[1] - b1[3], b1[1] - b2[3])
    return math.hypot(dx, dy)


def segment_box_distance(a: Point, b: Point, box: Sequence[float]) -> float:
    x0, y0, x1, y1 = box
    if x0 <= a[0] <= x1 and y0 <= a[1] <= y1 or x0 <= b[0] <= x1 and y0 <= b[1] <= y1:
        return 0.0
    edges = [((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))]
    return min(segment_segment_distance(a, b, c, d) for c, d in edges)


def point_in_polygon(p: Point, poly: Sequence[Point]) -> bool:
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        (xi, yi), (xj, yj) = poly[i], poly[j]
        if (yi > p[1]) != (yj > p[1]) and p[0] < (xj - xi) * (p[1] - yi) / ((yj - yi) or 1e-30) + xi:
            inside = not inside
        j = i
    return inside


def convex_hull(points: Iterable[Point]) -> List[Point]:
    pts = sorted(set((round(x, 6), round(y, 6)) for x, y in points))
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def convex_overlap_depth(p1: Sequence[Point], p2: Sequence[Point]) -> float:
    """Separating-axis test for two convex polygons: penetration depth (> 0 overlap, <= 0 apart/touching)."""
    if len(p1) < 3 or len(p2) < 3:
        return 0.0
    depth = math.inf
    for poly in (p1, p2):
        for i in range(len(poly)):
            (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % len(poly)]
            nx, ny = y1 - y2, x2 - x1
            n = math.hypot(nx, ny)
            if n == 0:
                continue
            nx, ny = nx / n, ny / n
            a = [x * nx + y * ny for x, y in p1]
            b = [x * nx + y * ny for x, y in p2]
            overlap = min(max(a), max(b)) - max(min(a), min(b))
            if overlap <= 0:
                return overlap
            depth = min(depth, overlap)
    return depth


def bbox(points: Iterable[Point]) -> Tuple[float, float, float, float]:
    pts = list(points)
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


class Grid:
    """Spatial hash of axis-aligned boxes, for finding nearby items without comparing every pair."""

    def __init__(self, cell: float = 2.0):
        self.cell = cell
        self.cells: Dict[Tuple[int, int], List[int]] = {}

    def _keys(self, box):
        c = self.cell
        for gx in range(int(math.floor(box[0] / c)), int(math.floor(box[2] / c)) + 1):
            for gy in range(int(math.floor(box[1] / c)), int(math.floor(box[3] / c)) + 1):
                yield (gx, gy)

    def add(self, index: int, box) -> None:
        for k in self._keys(box):
            self.cells.setdefault(k, []).append(index)

    def near(self, box) -> set:
        out: set = set()
        for k in self._keys(box):
            out.update(self.cells.get(k, ()))
        return out


# --------------------------------------------------------------------------- the board
class Board:
    """Everything Irona needs from a .kicad_pcb, in board coordinates (mm)."""

    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        if not self.path.exists():
            raise FileNotFoundError(f"PCB file not found: {self.path}")
        root = sexpr.parse(self.path.read_text(encoding="utf-8"))
        if not root or root[0] != "kicad_pcb":
            raise ValueError(f"{self.path.name} is not a KiCad board file")

        self.copper_layers: List[str] = []
        self.thickness_mm = 1.6
        self.nets: Dict[int, str] = {}
        self._net_ids: Dict[str, int] = {}
        self.tracks: List[Dict[str, Any]] = []
        self.vias: List[Dict[str, Any]] = []
        self.footprints: List[Dict[str, Any]] = []
        self.pads: List[Dict[str, Any]] = []
        self.zones: List[Dict[str, Any]] = []
        self.edges: List[Tuple[Point, Point]] = []

        self._read_header(root)
        for node in root[1:]:
            if not isinstance(node, list) or not node:
                continue
            head = node[0]
            if head == "net":
                pass  # already read in the header
            elif head in ("segment", "arc"):
                self._read_track(node)
            elif head == "via":
                self._read_via(node)
            elif head in ("footprint", "module"):
                self._read_footprint(node)
            elif head == "zone":
                self._read_zone(node)
            elif head.startswith("gr_") and self._layer(node) == "Edge.Cuts":
                self.edges += self._shape_segments(node, (0.0, 0.0), 0.0)

        pts = [p for e in self.edges for p in e]
        self.board_rect = bbox(pts) if pts else self._fallback_rect()

    # ---- header
    def _read_header(self, root) -> None:
        layers = sexpr.child(root, "layers")
        if layers is not None:
            for entry in layers[1:]:
                if isinstance(entry, list) and len(entry) > 1 and str(entry[1]).endswith(".Cu"):
                    self.copper_layers.append(entry[1])
        if not self.copper_layers:
            self.copper_layers = ["F.Cu", "B.Cu"]
        general = sexpr.child(root, "general")
        if general is not None:
            self.thickness_mm = _num(sexpr.child(general, "thickness"), 1, 1.6)
        for n in sexpr.children(root, "net"):
            if len(n) > 2:
                self._register_net(n[2], int(_num(n, 1)))

    def _register_net(self, name: str, net_id: Optional[int] = None) -> int:
        if name in self._net_ids:
            return self._net_ids[name]
        if net_id is None or net_id in self.nets:
            net_id = max(self.nets, default=0) + 1
        self.nets[net_id] = name
        self._net_ids[name] = net_id
        return net_id

    def _net(self, node) -> Tuple[int, str]:
        """(net id, net name) for any element; handles `(net 3)`, `(net 3 "GND")` and `(net "GND")`."""
        n = sexpr.child(node, "net")
        if n is None:
            name = sexpr.value(sexpr.child(node, "net_name"), default="")
            return (self._register_net(name), name) if name else (0, "")
        strings = [x for x in n[1:] if isinstance(x, str)]
        if not strings:
            return (0, "")
        if len(strings) >= 2:
            return (self._register_net(strings[1], int(_num(n, 1))), strings[1])
        tok = strings[0]
        if tok.lstrip("-").isdigit() and int(tok) in self.nets:
            return (int(tok), self.nets[int(tok)])
        if tok.lstrip("-").isdigit():
            return (int(tok), "") if int(tok) == 0 else (int(tok), self.nets.get(int(tok), ""))
        return (self._register_net(tok), tok)

    @staticmethod
    def _layer(node) -> str:
        return sexpr.value(sexpr.child(node, "layer"), default="")

    def _expand_layers(self, names: Sequence[str]) -> List[str]:
        out: List[str] = []
        for name in names:
            if name in ("*.Cu", "F&B.Cu"):
                out += self.copper_layers if name == "*.Cu" else ["F.Cu", "B.Cu"]
            elif name.endswith(".Cu"):
                out.append(name)
        return list(dict.fromkeys(out))

    # ---- items
    def _read_track(self, node) -> None:
        start, end = _xy(sexpr.child(node, "start")), _xy(sexpr.child(node, "end"))
        if start is None or end is None:
            return
        width = _num(sexpr.child(node, "width"), 1, 0.25)
        net_id, net_name = self._net(node)
        layer = self._layer(node)
        mid = _xy(sexpr.child(node, "mid"))
        pts = arc_points(start, mid, end) if node[0] == "arc" and mid else [start, end]
        for a, b in zip(pts, pts[1:]):
            self.tracks.append({"start": a, "end": b, "width": width, "width_mm": width,
                                "length_mm": math.hypot(b[0] - a[0], b[1] - a[1]), "layer": layer,
                                "net_id": net_id, "net_name": net_name})

    def _read_via(self, node) -> None:
        at = _xy(sexpr.child(node, "at"))
        if at is None:
            return
        layers_node = sexpr.child(node, "layers")
        names = [x for x in (layers_node or [])[1:] if isinstance(x, str)]
        span = self.copper_layers
        if len(names) == 2 and names[0] in self.copper_layers and names[1] in self.copper_layers:
            i, j = sorted((self.copper_layers.index(names[0]), self.copper_layers.index(names[1])))
            span = self.copper_layers[i:j + 1]
        net_id, net_name = self._net(node)
        self.vias.append({"at": at, "size": _num(sexpr.child(node, "size"), 1, 0.6),
                          "drill": _num(sexpr.child(node, "drill"), 1, 0.3),
                          "layers": tuple(names[:2]) if names else ("F.Cu", "B.Cu"), "copper_layers": span,
                          "net_id": net_id, "net_name": net_name})

    def _read_footprint(self, node) -> None:
        at_node = sexpr.child(node, "at")
        origin = _xy(at_node) or (0.0, 0.0)
        angle = _num(at_node, 3, 0.0)
        side_layer = self._layer(node) or "F.Cu"
        props = sexpr.properties(node)
        ref = props.get("Reference") or next(
            (t[2] for t in sexpr.children(node, "fp_text") if len(t) > 2 and t[1] == "reference"), "?")

        courtyard: List[Point] = []
        for item in node[1:]:
            if not (isinstance(item, list) and item and str(item[0]).startswith("fp_")):
                continue
            layer = self._layer(item)
            if layer.endswith("CrtYd"):
                courtyard += [p for seg in self._shape_segments(item, origin, angle) for p in seg]
            elif layer == "Edge.Cuts":
                self.edges += self._shape_segments(item, origin, angle)

        fp = {"ref": ref, "type": node[1] if isinstance(node[1], str) else "", "layer": side_layer,
              "side": "bottom" if side_layer.startswith("B.") else "top", "at": origin, "angle": angle,
              "value": props.get("Value", ""), "courtyard": convex_hull(courtyard) if courtyard else [],
              "pads": []}
        for pad in sexpr.children(node, "pad"):
            p = self._read_pad(pad, fp, origin)
            if p:
                fp["pads"].append(p)
                self.pads.append(p)
        self.footprints.append(fp)

    def _read_pad(self, node, fp, origin: Point) -> Optional[Dict[str, Any]]:
        at_node = sexpr.child(node, "at")
        local = _xy(at_node)
        if local is None:
            return None
        pad_angle = _num(at_node, 3, 0.0)  # absolute orientation; KiCad treats a missing angle as 0
        size_node = sexpr.child(node, "size")
        w, h = _num(size_node, 1, 0.0), _num(size_node, 2, _num(size_node, 1, 0.0))
        centre = transform(local, origin, fp["angle"])
        corners = [transform((sx * w / 2, sy * h / 2), centre, pad_angle) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        layers_node = sexpr.child(node, "layers")
        copper = self._expand_layers([x for x in (layers_node or [])[1:] if isinstance(x, str)])
        drill_node = sexpr.child(node, "drill")
        net_id, net_name = self._net(node)
        return {"fp_ref": fp["ref"], "num": node[1] if len(node) > 1 and isinstance(node[1], str) else "",
                "type": node[2] if len(node) > 2 and isinstance(node[2], str) else "",
                "at": centre, "size": (w, h), "angle": pad_angle, "box": bbox(corners),
                "shape": node[3] if len(node) > 3 and isinstance(node[3], str) else "rect",
                "rratio": _num(sexpr.child(node, "roundrect_rratio"), 1, 0.0),
                "layer": copper[0] if len(copper) == 1 else fp["layer"], "copper_layers": copper,
                "drill": _num(drill_node, 1, 0.0) if drill_node is not None else 0.0,
                "offset": _xy(sexpr.child(drill_node, "offset")) if drill_node is not None else None,
                "net_id": net_id, "net_name": net_name,
                "pin_function": sexpr.value(sexpr.child(node, "pinfunction"), default="")}

    def _read_zone(self, node) -> None:
        net_id, net_name = self._net(node)
        if sexpr.child(node, "keepout") is not None:
            return
        fills = list(sexpr.children(node, "filled_polygon"))
        for fill in fills:
            pts_node = sexpr.child(fill, "pts")
            pts = [_xy(p) for p in sexpr.children(pts_node, "xy")] if pts_node is not None else []
            if len(pts) >= 3:
                self.zones.append({"net_id": net_id, "net_name": net_name, "layer": self._layer(fill),
                                   "polygon": pts, "box": bbox(pts), "filled": True})
        if fills:
            return
        # Not filled yet: KiCad refills before DRC, so stand in with the outline on each of the zone's layers.
        outline = sexpr.child(node, "polygon")
        pts_node = sexpr.child(outline, "pts") if outline is not None else None
        pts = [_xy(p) for p in sexpr.children(pts_node, "xy")] if pts_node is not None else []
        layers_node = sexpr.child(node, "layers")
        layers = [x for x in layers_node[1:] if isinstance(x, str)] if layers_node is not None else [self._layer(node)]
        if len(pts) >= 3:
            for layer in self._expand_layers(layers):
                self.zones.append({"net_id": net_id, "net_name": net_name, "layer": layer,
                                   "polygon": pts, "box": bbox(pts), "filled": False})

    # ---- graphic shapes (outline and courtyard)
    def _shape_segments(self, node, origin: Point, angle: float) -> List[Tuple[Point, Point]]:
        def t(p):
            return transform(p, origin, angle) if origin != (0.0, 0.0) or angle else p

        kind = node[0].split("_", 1)[1]
        start, end = _xy(sexpr.child(node, "start")), _xy(sexpr.child(node, "end"))
        pts: List[Point] = []
        closed = False
        if kind == "line" and start and end:
            pts = [start, end]
        elif kind == "rect" and start and end:
            pts, closed = [start, (end[0], start[1]), end, (start[0], end[1])], True
        elif kind == "arc" and start and end:
            mid = _xy(sexpr.child(node, "mid"))
            pts = arc_points(start, mid, end) if mid else [start, end]
        elif kind == "circle":
            centre = _xy(sexpr.child(node, "center"))
            if centre and end:
                pts, closed = circle_points(centre, math.hypot(end[0] - centre[0], end[1] - centre[1])), True
        elif kind == "poly":
            pts_node = sexpr.child(node, "pts")
            pts = [_xy(p) for p in sexpr.children(pts_node, "xy")] if pts_node is not None else []
            closed = True
        pts = [t(p) for p in pts]
        segs = list(zip(pts, pts[1:]))
        if closed and len(pts) > 2:
            segs.append((pts[-1], pts[0]))
        return segs

    def _fallback_rect(self) -> Tuple[float, float, float, float]:
        pts = [p for t in self.tracks for p in (t["start"], t["end"])] + [p["at"] for p in self.pads]
        return bbox(pts) if pts else (0.0, 0.0, 60.0, 40.0)

    # ---- queries
    @property
    def width_mm(self) -> float:
        return self.board_rect[2] - self.board_rect[0]

    @property
    def height_mm(self) -> float:
        return self.board_rect[3] - self.board_rect[1]

    def footprint(self, ref: str) -> Optional[Dict[str, Any]]:
        return next((f for f in self.footprints if f["ref"] == ref), None)

    def footprints_on_net(self, net_name: str) -> List[Dict[str, Any]]:
        refs = {p["fp_ref"] for p in self.pads if p["net_name"] == net_name}
        return [f for f in self.footprints if f["ref"] in refs]
