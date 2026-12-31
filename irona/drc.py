"""
Design Rule Checker (DRC) for KiCad boards (Irona EDA).

Checks a .kicad_pcb against manufacturing limits:
- track-to-track and track-to-pad clearance (different nets, same copper layer)
- via drill size and annular ring
- courtyard overlaps (real F/B.CrtYd outlines; pad outline when a footprint has none)
- copper-to-board-edge clearance (against the actual Edge.Cuts outline)
- unconnected items: pads, tracks, vias and filled zones of a net that are not joined by copper

The board is read by `irona.board.Board` (an S-expression parser), so KiCad 10's tab-indented files work.
"""

import json
import math
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from irona.board import (Board, Grid, Point, bbox, convex_hull, convex_overlap_depth, point_in_polygon,
                         point_segment_distance, segment_segment_distance)

logger = logging.getLogger("DRCValidator")

EPS = 1e-4


def point_to_segment_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """Minimum distance from point (px, py) to segment (x1, y1)-(x2, y2)."""
    return point_segment_distance((px, py), (x1, y1), (x2, y2))


def segment_to_segment_dist(x1: float, y1: float, x2: float, y2: float,
                            x3: float, y3: float, x4: float, y4: float) -> float:
    """Minimum distance between two segments (0 when they cross)."""
    return segment_segment_distance((x1, y1), (x2, y2), (x3, y3), (x4, y4))


def _pad_polygon(pad: Dict[str, Any]) -> List[Point]:
    from irona.board import transform
    w, h = pad["size"]
    return [transform((sx * w / 2, sy * h / 2), pad["at"], pad["angle"]) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def _pad_outline(pad: Dict[str, Any]) -> Tuple[List[Point], float]:
    """(polygon, r): the pad's copper is everything within r of the polygon. Round, oval and rounded pads get their
    true outline; any other shape counts as its full rectangle."""
    w, h = pad["size"]
    ratio = {"circle": 0.5, "oval": 0.5, "roundrect": min(pad["rratio"], 0.5)}.get(pad["shape"], 0.0)
    r = ratio * min(w, h)
    return _pad_polygon({**pad, "size": (w - 2 * r, h - 2 * r)}), r


def _segment_polygon_distance(a: Point, b: Point, poly: Sequence[Point]) -> float:
    if point_in_polygon(a, poly) or point_in_polygon(b, poly):
        return 0.0
    return min(segment_segment_distance(a, b, poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)))


def _polygon_distance(p1: Sequence[Point], p2: Sequence[Point]) -> float:
    if any(point_in_polygon(p, p2) for p in p1) or any(point_in_polygon(p, p1) for p in p2):
        return 0.0
    return min(segment_segment_distance(p1[i], p1[(i + 1) % len(p1)], p2[j], p2[(j + 1) % len(p2)])
               for i in range(len(p1)) for j in range(len(p2)))


def _grow(box, d):
    return (box[0] - d, box[1] - d, box[2] + d, box[3] + d)


def _track_box(t):
    return _grow(bbox((t["start"], t["end"])), t["width"] / 2)


OUTER_LAYERS = ("F.Cu", "B.Cu")


class DRCEngine:
    """KiCad PCB design rule checker.

    Limits come from the project's rule packs (`irona.rules`): fab minimums per outer/inner layer, IPC spacing by
    the voltage between two nets, and a net class in the .kicad_pro when it asks for more. A `min_*` argument is
    an explicit override of the pack's base value (reported under `overrides`); IPC voltage spacing still applies.
    """

    def __init__(
        self,
        board_path: Path,
        min_clearance_mm: Optional[float] = None,
        min_drill_mm: Optional[float] = None,
        min_annular_ring_mm: Optional[float] = None,
        min_edge_clearance_mm: Optional[float] = None,
        rules=None,
    ):
        from irona import rules as rules_mod
        from irona.rules.kicad_files import netclass_values, project_files

        self.board_path = Path(board_path).resolve()
        self.board = Board(self.board_path)
        self.rules = rules if rules is not None else rules_mod.load(self.board_path.parent,
                                                                    layers=len(self.board.copper_layers))
        self.overrides = {k: v for k, v in (("min_clearance_mm", min_clearance_mm), ("min_drill_mm", min_drill_mm),
                                            ("min_annular_ring_mm", min_annular_ring_mm),
                                            ("min_edge_clearance_mm", min_edge_clearance_mm)) if v is not None}
        r = self.rules
        inner = len(self.board.copper_layers) > 2
        self.min_drill_mm = _pick(min_drill_mm, r.get("min_via_drill_mm"))
        rings = [r.get("min_annular_ring_outer_mm")] + ([r.get("min_annular_ring_inner_mm")] if inner else [])
        self.min_annular_ring_mm = _pick(min_annular_ring_mm, max((x for x in rings if x is not None), default=None))
        diams = [r.get("min_via_diameter_outer_mm")] + ([r.get("min_via_diameter_inner_mm")] if inner else [])
        self.min_via_diameter_mm = max((x for x in diams if x is not None), default=None)
        self.min_track_width = {"outer": r.get("min_track_width_outer_mm"), "inner": r.get("min_track_width_inner_mm")}
        self.min_edge_clearance = {"outer": _pick(min_edge_clearance_mm, r.get("min_edge_clearance_outer_mm")),
                                   "inner": _pick(min_edge_clearance_mm, r.get("min_edge_clearance_inner_mm"))}
        self.min_hole_to_hole_mm = r.get("min_hole_to_hole_mm")
        self.base_clearance = {"outer": _pick(min_clearance_mm, r.get("min_clearance_outer_mm"), 0.0),
                               "inner": _pick(min_clearance_mm, r.get("min_clearance_inner_mm"), 0.0)}
        self.min_clearance_mm = self.base_clearance["outer"]  # kept for callers that read one number

        pro, _ = project_files(self.board_path.parent) if any(self.board_path.parent.glob("*.kicad_pro")) else (None, None)
        self._classes, self._class_patterns = netclass_values(pro)
        self._assigned: Dict[str, List[str]] = {}
        if pro and pro.exists():
            try:
                nets = json.loads(pro.read_text(encoding="utf-8")).get("net_settings") or {}
            except ValueError:
                nets = {}
            for net, names in (nets.get("netclass_assignments") or {}).items():
                self._assigned[net] = [names] if isinstance(names, str) else list(names or [])
        # KiCad lets a custom clearance rule replace net class clearances. Irona's rules file has one for every
        # net, and a second one for each class that asks for more than the Default class.
        dru = project_files(self.board_path.parent)[1]
        governed = dru.exists() and 'rule "irona: copper clearance' in dru.read_text(encoding="utf-8")
        self._usual_clearance = (float(self._classes.get("Default", {}).get("clearance") or 0.0)
                                 if governed else 0.0)
        self._clr_cache: Dict[Tuple[str, str, bool], float] = {}

        self.nets: Dict[int, str] = self.board.nets
        self.tracks = self.board.tracks
        self.vias = self.board.vias
        self.footprints = self.board.footprints
        self.pads = self.board.pads
        self.zones = self.board.zones
        self.board_rect: Tuple[float, float, float, float] = self.board.board_rect
        names = sorted({x["net_name"] for x in self.tracks + self.pads + self.vias})
        self.max_clearance_mm = max([self.clearance(a, "", True) for a in names] +
                                    [self.clearance(a, "", False) for a in names] +
                                    list(self.base_clearance.values()) + [0.1])
        self.max_clearance_mm = max([self.max_clearance_mm] + [mm for _, _, mm in self.rules.isolation()])
        if len(names) <= 200:  # opposite-polarity pairs can need more than either net against ground
            self.max_clearance_mm = max([self.max_clearance_mm] + [self.clearance(a, b, True) for a in names for b in names])

    @property
    def board_width_mm(self) -> float:
        return self.board.width_mm

    @property
    def board_height_mm(self) -> float:
        return self.board.height_mm

    # ------------------------------------------------------------------ limits
    def netclass(self, net: str) -> str:
        import fnmatch
        for pattern, cls in self._class_patterns:
            if net == pattern or fnmatch.fnmatchcase(net, pattern):
                return cls
        return "Default"

    def clearance(self, net_a: str, net_b: str, outer: bool) -> float:
        """Required copper clearance between two nets on an outer or inner layer."""
        key = (min(net_a, net_b), max(net_a, net_b), outer)
        if key not in self._clr_cache:
            side = "outer" if outer else "inner"
            volts = self.rules.voltage_between(net_a, net_b)
            ipc = 0.0
            if self.rules.spacing_tables:
                ipc = self.rules.ipc_spacing(volts, self.rules.config.get("outer_column" if outer else "inner_column"))
            classes = [self._classes.get(c, {}).get("clearance") or 0.0
                       for n in (net_a, net_b) if n for c in [self.netclass(n), *self._assigned.get(n, [])]]
            classes = [c for c in classes if c > self._usual_clearance + 1e-9]
            self._clr_cache[key] = max([self.base_clearance[side], ipc, self.rules.isolation_mm(net_a, net_b)]
                                       + classes)
        return self._clr_cache[key]

    @staticmethod
    def _outer(layer: str) -> bool:
        return layer in OUTER_LAYERS

    # ------------------------------------------------------------------ rules
    def _check_vias(self, out: List[Dict[str, Any]]) -> None:
        for via in self.vias:
            annular_ring = (via["size"] - via["drill"]) / 2.0
            if self.min_drill_mm is not None and via["drill"] < self.min_drill_mm - EPS:
                out.append(_violation("VIA_DRILL_TOO_SMALL",
                                      f"Via drill diameter ({via['drill']:.2f}mm) is smaller than minimum ({self.min_drill_mm:.2f}mm).",
                                      via["at"], via["net_name"]))
            if self.min_annular_ring_mm is not None and annular_ring < self.min_annular_ring_mm - EPS:
                out.append(_violation("VIA_ANNULAR_RING_TOO_SMALL",
                                      f"Via annular ring ({annular_ring:.3f}mm) is smaller than minimum ({self.min_annular_ring_mm:.3f}mm).",
                                      via["at"], via["net_name"]))
            if self.min_via_diameter_mm is not None and via["size"] < self.min_via_diameter_mm - EPS:
                out.append(_violation("VIA_DIAMETER_TOO_SMALL",
                                      f"Via diameter ({via['size']:.2f}mm) is smaller than minimum ({self.min_via_diameter_mm:.2f}mm).",
                                      via["at"], via["net_name"]))

    def _check_track_widths(self, out: List[Dict[str, Any]]) -> None:
        for t in self.tracks:
            side = "outer" if self._outer(t["layer"]) else "inner"
            w = self.min_track_width.get(side)
            if w is not None and t["width"] < w - EPS:
                out.append(_violation("TRACK_TOO_NARROW",
                                      f"Track on net '{t['net_name']}' ({t['layer']}) is {t['width']:.3f}mm wide; minimum {w:.3f}mm.",
                                      t["start"], t["net_name"]))

    def _check_holes(self, out: List[Dict[str, Any]]) -> None:
        if self.min_hole_to_hole_mm is None:
            return
        holes = [(v["at"], v["drill"], f"via '{v['net_name']}'") for v in self.vias]
        holes += [(p["at"], p["drill"], f"pad {p['fp_ref']}.{p['num']}") for p in self.pads if p["drill"] > 0]
        grid = Grid(2.0)
        for i, (at, d, _) in enumerate(holes):
            grid.add(i, _grow(bbox([at]), d / 2))
        for i, (a, da, na) in enumerate(holes):
            for j in sorted(grid.near(_grow(bbox([a]), da / 2 + self.min_hole_to_hole_mm))):
                if j <= i:
                    continue
                b, db, nb = holes[j]
                gap = math.hypot(a[0] - b[0], a[1] - b[1]) - (da + db) / 2
                if gap < self.min_hole_to_hole_mm - EPS:
                    out.append(_violation("HOLE_TO_HOLE",
                                          f"Holes of {na} and {nb} are {gap:.3f}mm apart; minimum {self.min_hole_to_hole_mm:.3f}mm.",
                                          a, f"{na}/{nb}"))

    def _check_track_clearance(self, out: List[Dict[str, Any]]) -> None:
        reach = self.max_clearance_mm
        grid = Grid(max(1.0, reach * 10))
        for i, t in enumerate(self.tracks):
            grid.add(i, _track_box(t))
        for i, t1 in enumerate(self.tracks):
            for j in sorted(grid.near(_grow(_track_box(t1), reach))):
                if j <= i:
                    continue
                t2 = self.tracks[j]
                if t1["layer"] != t2["layer"] or t1["net_id"] == t2["net_id"]:
                    continue
                clr = self.clearance(t1["net_name"], t2["net_name"], self._outer(t1["layer"]))
                gap = segment_segment_distance(t1["start"], t1["end"], t2["start"], t2["end"]) - (t1["width"] + t2["width"]) / 2
                if gap < clr - EPS:
                    out.append(_violation("TRACK_TO_TRACK_CLEARANCE",
                                          f"Clearance between track '{t1['net_name']}' and track '{t2['net_name']}' ({gap:.3f}mm) violates minimum ({clr:.2f}mm).",
                                          t1["start"], f"{t1['net_name']}/{t2['net_name']}"))

        pad_grid = Grid(max(1.0, reach * 10))
        outlines = [_pad_outline(p) for p in self.pads]
        for k, p in enumerate(self.pads):
            pad_grid.add(k, p["box"])
        for t in self.tracks:
            for k in sorted(pad_grid.near(_grow(_track_box(t), reach))):
                p = self.pads[k]
                if t["layer"] not in p["copper_layers"] or t["net_id"] == p["net_id"]:
                    continue
                clr = self.clearance(t["net_name"], p["net_name"], self._outer(t["layer"]))
                poly, r = outlines[k]
                gap = _segment_polygon_distance(t["start"], t["end"], poly) - r - t["width"] / 2
                if gap < clr - EPS:
                    out.append(_violation("TRACK_TO_PAD_CLEARANCE",
                                          f"Clearance between track '{t['net_name']}' and pad {p['fp_ref']}.{p['num']} '{p['net_name']}' ({gap:.3f}mm) violates minimum ({clr:.2f}mm).",
                                          p["at"], f"{p['fp_ref']}.{p['num']}"))

        for k, p in enumerate(self.pads):
            for m in sorted(pad_grid.near(_grow(p["box"], reach))):
                if m <= k:
                    continue
                q = self.pads[m]
                if p["net_id"] == q["net_id"] and p["net_id"] > 0:
                    continue
                common = set(p["copper_layers"]) & set(q["copper_layers"])
                if not common:
                    continue
                clr = self.clearance(p["net_name"], q["net_name"], any(self._outer(layer) for layer in common))
                gap = _polygon_distance(outlines[k][0], outlines[m][0]) - outlines[k][1] - outlines[m][1]
                if gap < clr - EPS:
                    out.append(_violation("PAD_TO_PAD_CLEARANCE",
                                          f"Clearance between pad {p['fp_ref']}.{p['num']} '{p['net_name']}' and pad {q['fp_ref']}.{q['num']} '{q['net_name']}' ({gap:.3f}mm) violates minimum ({clr:.2f}mm).",
                                          p["at"], f"{p['fp_ref']}.{p['num']}/{q['fp_ref']}.{q['num']}"))

        via_grid = Grid(max(1.0, reach * 10))
        for k, v in enumerate(self.vias):
            via_grid.add(k, _grow(bbox([v["at"]]), v["size"] / 2))
        for t in self.tracks:
            for k in sorted(via_grid.near(_grow(_track_box(t), reach))):
                v = self.vias[k]
                if t["net_id"] == v["net_id"] or t["layer"] not in v["copper_layers"]:
                    continue
                clr = self.clearance(t["net_name"], v["net_name"], self._outer(t["layer"]))
                gap = point_segment_distance(v["at"], t["start"], t["end"]) - t["width"] / 2 - v["size"] / 2
                if gap < clr - EPS:
                    out.append(_violation("TRACK_TO_VIA_CLEARANCE",
                                          f"Clearance between track '{t['net_name']}' and via '{v['net_name']}' ({gap:.3f}mm) violates minimum ({clr:.2f}mm).",
                                          v["at"], f"{t['net_name']}/{v['net_name']}"))

    def _check_courtyards(self, out: List[Dict[str, Any]]) -> None:
        shapes = []
        for fp in self.footprints:
            outline = fp["courtyard"]
            if not outline and fp["pads"]:
                outline = convex_hull(pt for p in fp["pads"] for pt in _pad_polygon(p))
            shapes.append(outline)
        for i in range(len(self.footprints)):
            for j in range(i + 1, len(self.footprints)):
                f1, f2 = self.footprints[i], self.footprints[j]
                if f1["side"] != f2["side"] or len(shapes[i]) < 3 or len(shapes[j]) < 3:
                    continue
                depth = convex_overlap_depth(shapes[i], shapes[j])
                if depth > 0.01:
                    out.append(_violation("COURTYARD_OVERLAP",
                                          f"Courtyards of '{f1['ref']}' and '{f2['ref']}' overlap by {depth:.2f}mm.",
                                          f1["at"], f"{f1['ref']}/{f2['ref']}"))

    def _check_edge_clearance(self, out: List[Dict[str, Any]]) -> None:
        edges = self.board.edges
        if not edges:
            return
        for t in self.tracks:
            clr = self.min_edge_clearance["outer" if self._outer(t["layer"]) else "inner"]
            if clr is None:
                continue
            gap = min(segment_segment_distance(t["start"], t["end"], a, b) for a, b in edges) - t["width"] / 2
            if gap < clr - EPS:
                out.append(_violation("BOARD_EDGE_CLEARANCE",
                                      f"Track on net '{t['net_name']}' is {gap:.2f}mm from the board edge (Min: {clr:.2f}mm).",
                                      t["start"], t["net_name"]))
        for p in self.pads:
            if p["drill"] > 0 and p["type"] == "np_thru_hole":
                continue
            clr = self.min_edge_clearance["outer" if any(self._outer(x) for x in p["copper_layers"]) else "inner"]
            if clr is None:
                continue
            poly, r = _pad_outline(p)
            gap = min(_segment_polygon_distance(a, b, poly) for a, b in edges) - r
            if gap < clr - EPS:
                out.append(_violation("BOARD_EDGE_CLEARANCE",
                                      f"Pad {p['fp_ref']}.{p['num']} is {gap:.2f}mm from the board edge (Min: {clr:.2f}mm).",
                                      p["at"], f"{p['fp_ref']}.{p['num']}"))

    def unconnected(self) -> Dict[str, int]:
        """Per net: number of copper islands minus one (KiCad's 'unconnected items' count for that net)."""
        items: Dict[int, List[Tuple[str, Any]]] = {}
        for p in self.pads:
            if p["net_id"] > 0:
                items.setdefault(p["net_id"], []).append(("pad", p))
        for t in self.tracks:
            if t["net_id"] > 0:
                items.setdefault(t["net_id"], []).append(("track", t))
        for v in self.vias:
            if v["net_id"] > 0:
                items.setdefault(v["net_id"], []).append(("via", v))
        for z in self.zones:
            if z["net_id"] > 0:
                items.setdefault(z["net_id"], []).append(("zone", z))

        result: Dict[str, int] = {}
        for net_id, group in items.items():
            pads = [g for g in group if g[0] == "pad"]
            if len(pads) < 2:
                continue
            parent = list(range(len(group)))

            def find(a):
                while parent[a] != a:
                    parent[a] = parent[parent[a]]
                    a = parent[a]
                return a

            for a in range(len(group)):
                for b in range(a + 1, len(group)):
                    if find(a) != find(b) and _touch(group[a], group[b]):
                        parent[find(a)] = find(b)
            # islands that contain at least one pad; copper islands with no pad don't count as unconnected items
            roots = {find(i) for i, g in enumerate(group) if g[0] == "pad"}
            if len(roots) > 1:
                result[self.nets.get(net_id, f"Net-{net_id}")] = len(roots) - 1
        return result

    # ------------------------------------------------------------------ run
    def run_drc(self) -> Dict[str, Any]:
        """Runs every rule and returns the report."""
        violations: List[Dict[str, Any]] = []
        self._check_vias(violations)
        self._check_track_widths(violations)
        self._check_holes(violations)
        self._check_track_clearance(violations)
        self._check_courtyards(violations)
        self._check_edge_clearance(violations)

        unconnected = self.unconnected()
        for net, count in sorted(unconnected.items()):
            first = next(p for p in self.pads if p["net_name"] == net)
            violations.append(_violation("UNCONNECTED_NET",
                                         f"Net '{net}' has {count} unconnected item(s) (airwires left to route).",
                                         first["at"], net))

        error_count = len([v for v in violations if v["severity"] == "ERROR"])
        return {
            "status": "PASS" if error_count == 0 else "FAIL",
            "error_count": error_count,
            "total_tracks": len(self.tracks),
            "total_vias": len(self.vias),
            "total_footprints": len(self.footprints),
            "total_pads": len(self.pads),
            "unconnected_items": sum(unconnected.values()),
            "packs": self.rules.pack_ids,
            "limits": self.limits(),
            "overrides": self.overrides,
            "violations": violations,
        }

    def limits(self) -> Dict[str, Any]:
        return {"clearance_mm": self.base_clearance, "track_width_mm": self.min_track_width,
                "via_drill_mm": self.min_drill_mm, "annular_ring_mm": self.min_annular_ring_mm,
                "via_diameter_mm": self.min_via_diameter_mm, "hole_to_hole_mm": self.min_hole_to_hole_mm,
                "edge_clearance_mm": self.min_edge_clearance,
                "net_voltage": self.rules.config.get("net_voltage") or {}}


def _pick(override: Optional[float], *values: Optional[float]) -> Optional[float]:
    """The override when given, else the first value that is set."""
    if override is not None:
        return override
    return next((v for v in values if v is not None), None)


def _violation(rule: str, description: str, at: Point, item: str = "", severity: str = "ERROR") -> Dict[str, Any]:
    return {"rule": rule, "severity": severity, "description": description, "item": item,
            "location": [round(at[0], 4), round(at[1], 4)]}


# --------------------------------------------------------------------------- connectivity
def _shape(item) -> Tuple[str, Any]:
    kind, it = item
    if kind == "pad":
        return "poly", (_pad_polygon(it), set(it["copper_layers"]))
    if kind == "track":
        return "seg", (it["start"], it["end"], it["width"] / 2, {it["layer"]})
    if kind == "via":
        return "circle", (it["at"], it["size"] / 2, set(it["copper_layers"]))
    return "zone", (it["polygon"], {it["layer"]})


def _layers(shape) -> set:
    return shape[1][-1]


def _touch(a, b) -> bool:
    sa, sb = _shape(a), _shape(b)
    if not (_layers(sa) & _layers(sb)):
        return False
    if sa[0] > sb[0]:
        sa, sb = sb, sa
    ka, kb = sa[0], sb[0]
    va, vb = sa[1], sb[1]
    tol = 1e-3
    if ka == "circle":
        c, r = va[0], va[1]
        if kb == "circle":
            return math.hypot(c[0] - vb[0][0], c[1] - vb[0][1]) <= r + vb[1] + tol
        if kb == "poly":
            return point_in_polygon(c, vb[0]) or min(point_segment_distance(c, vb[0][i], vb[0][(i + 1) % len(vb[0])])
                                                     for i in range(len(vb[0]))) <= r + tol
        if kb == "seg":
            return point_segment_distance(c, vb[0], vb[1]) <= r + vb[2] + tol
        return point_in_polygon(c, vb[0])  # via inside a filled zone
    if ka == "poly":
        if kb == "poly":
            return _polygon_distance(va[0], vb[0]) <= tol
        if kb == "seg":
            return _segment_polygon_distance(vb[0], vb[1], va[0]) <= vb[2] + tol
        return _polygon_distance(va[0], vb[0]) <= tol  # a thermal spoke may reach a pad's side and no corner
    if ka == "seg":
        if kb == "seg":
            return segment_segment_distance(va[0], va[1], vb[0], vb[1]) <= va[2] + vb[2] + tol
        return point_in_polygon(va[0], vb[0]) or point_in_polygon(va[1], vb[0])
    return _polygon_distance(va[0], vb[0]) <= tol  # zone-zone



