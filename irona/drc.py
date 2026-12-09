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

import math
import logging
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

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


class DRCEngine:
    """KiCad PCB design rule checker."""

    def __init__(
        self,
        board_path: Path,
        min_clearance_mm: float = 0.2,
        min_drill_mm: float = 0.3,
        min_annular_ring_mm: float = 0.15,
        min_edge_clearance_mm: float = 0.3
    ):
        self.board_path = Path(board_path).resolve()
        self.min_clearance_mm = min_clearance_mm
        self.min_drill_mm = min_drill_mm
        self.min_annular_ring_mm = min_annular_ring_mm
        self.min_edge_clearance_mm = min_edge_clearance_mm

        self.board = Board(self.board_path)
        self.nets: Dict[int, str] = self.board.nets
        self.tracks = self.board.tracks
        self.vias = self.board.vias
        self.footprints = self.board.footprints
        self.pads = self.board.pads
        self.zones = self.board.zones
        self.board_rect: Tuple[float, float, float, float] = self.board.board_rect

    @property
    def board_width_mm(self) -> float:
        return self.board.width_mm

    @property
    def board_height_mm(self) -> float:
        return self.board.height_mm

    # ------------------------------------------------------------------ rules
    def _check_vias(self, out: List[Dict[str, Any]]) -> None:
        for via in self.vias:
            annular_ring = (via["size"] - via["drill"]) / 2.0
            if via["drill"] < self.min_drill_mm - EPS:
                out.append(_violation("VIA_DRILL_TOO_SMALL",
                                      f"Via drill diameter ({via['drill']:.2f}mm) is smaller than minimum ({self.min_drill_mm:.2f}mm).",
                                      via["at"], via["net_name"]))
            if annular_ring < self.min_annular_ring_mm - EPS:
                out.append(_violation("VIA_ANNULAR_RING_TOO_SMALL",
                                      f"Via annular ring ({annular_ring:.2f}mm) is smaller than minimum ({self.min_annular_ring_mm:.2f}mm).",
                                      via["at"], via["net_name"]))

    def _check_track_clearance(self, out: List[Dict[str, Any]]) -> None:
        clr = self.min_clearance_mm
        grid = Grid(max(1.0, clr * 10))
        for i, t in enumerate(self.tracks):
            grid.add(i, _track_box(t))
        for i, t1 in enumerate(self.tracks):
            for j in sorted(grid.near(_grow(_track_box(t1), clr))):
                if j <= i:
                    continue
                t2 = self.tracks[j]
                if t1["layer"] != t2["layer"] or t1["net_id"] == t2["net_id"]:
                    continue
                gap = segment_segment_distance(t1["start"], t1["end"], t2["start"], t2["end"]) - (t1["width"] + t2["width"]) / 2
                if gap < clr - EPS:
                    out.append(_violation("TRACK_TO_TRACK_CLEARANCE",
                                          f"Clearance between track '{t1['net_name']}' and track '{t2['net_name']}' ({gap:.3f}mm) violates minimum ({clr:.2f}mm).",
                                          t1["start"], f"{t1['net_name']}/{t2['net_name']}"))

        pad_grid = Grid(max(1.0, clr * 10))
        polys = [_pad_polygon(p) for p in self.pads]
        for k, p in enumerate(self.pads):
            pad_grid.add(k, p["box"])
        for t in self.tracks:
            for k in sorted(pad_grid.near(_grow(_track_box(t), clr))):
                p = self.pads[k]
                if t["layer"] not in p["copper_layers"] or t["net_id"] == p["net_id"]:
                    continue
                gap = _segment_polygon_distance(t["start"], t["end"], polys[k]) - t["width"] / 2
                if gap < clr - EPS:
                    out.append(_violation("TRACK_TO_PAD_CLEARANCE",
                                          f"Clearance between track '{t['net_name']}' and pad {p['fp_ref']}.{p['num']} '{p['net_name']}' ({gap:.3f}mm) violates minimum ({clr:.2f}mm).",
                                          p["at"], f"{p['fp_ref']}.{p['num']}"))

        for k, p in enumerate(self.pads):
            for m in sorted(pad_grid.near(_grow(p["box"], clr))):
                if m <= k:
                    continue
                q = self.pads[m]
                if p["net_id"] == q["net_id"] and p["net_id"] > 0:
                    continue
                if not set(p["copper_layers"]) & set(q["copper_layers"]):
                    continue
                gap = _polygon_distance(polys[k], polys[m])
                if gap < clr - EPS:
                    out.append(_violation("PAD_TO_PAD_CLEARANCE",
                                          f"Clearance between pad {p['fp_ref']}.{p['num']} '{p['net_name']}' and pad {q['fp_ref']}.{q['num']} '{q['net_name']}' ({gap:.3f}mm) violates minimum ({clr:.2f}mm).",
                                          p["at"], f"{p['fp_ref']}.{p['num']}/{q['fp_ref']}.{q['num']}"))

        via_grid = Grid(max(1.0, clr * 10))
        for k, v in enumerate(self.vias):
            via_grid.add(k, _grow(bbox([v["at"]]), v["size"] / 2))
        for t in self.tracks:
            for k in sorted(via_grid.near(_grow(_track_box(t), clr))):
                v = self.vias[k]
                if t["net_id"] == v["net_id"] or t["layer"] not in v["copper_layers"]:
                    continue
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
        clr = self.min_edge_clearance_mm
        for t in self.tracks:
            gap = min(segment_segment_distance(t["start"], t["end"], a, b) for a, b in edges) - t["width"] / 2
            if gap < clr - EPS:
                out.append(_violation("BOARD_EDGE_CLEARANCE",
                                      f"Track on net '{t['net_name']}' is {gap:.2f}mm from the board edge (Min: {clr:.2f}mm).",
                                      t["start"], t["net_name"]))
        for p in self.pads:
            if p["drill"] > 0 and p["type"] == "np_thru_hole":
                continue
            gap = min(_segment_polygon_distance(a, b, _pad_polygon(p)) for a, b in edges)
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
            "violations": violations,
        }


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
        return any(point_in_polygon(p, vb[0]) for p in va[0] + [_centre(va[0])])
    if ka == "seg":
        if kb == "seg":
            return segment_segment_distance(va[0], va[1], vb[0], vb[1]) <= va[2] + vb[2] + tol
        return point_in_polygon(va[0], vb[0]) or point_in_polygon(va[1], vb[0])
    return _polygon_distance(va[0], vb[0]) <= tol  # zone-zone


def _centre(poly: Sequence[Point]) -> Point:
    return (sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly))
