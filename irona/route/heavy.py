"""The heavy current paths of sim.toml, laid before any router runs. A router changes a wide track's width where it
likes and cuts pours apart, so each path gets its copper first: a locked track as wide as its current needs, found on
a grid, narrowed only beside a pad too small for it, with a pour over each narrowed end. Pure geometry."""

import heapq
import math
from typing import Any, Callable, Dict, List, Optional, Tuple

from irona.board import Board, convex_hull, segment_box_distance, segment_segment_distance

Point = Tuple[float, float]
STEP_MM = 0.2
VIA_COST = 3.0  # mm of length a change of layer is worth
VIA_GAP_MM = 0.2  # between the vias of a cluster
ORDERS = 4  # orders of laying the paths to try
TOLERANCE_MM = 1e-4  # copper exactly at its clearance is allowed
TURN_COST = 0.1  # mm of length a change of direction is worth, so paths run straight
MOVES = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))


def _box_gap(box, p: Point) -> float:
    return math.hypot(max(box[0] - p[0], 0.0, p[0] - box[2]), max(box[1] - p[1], 0.0, p[1] - box[3]))


class _Grid:
    def __init__(self, board: Board, net: str, layer: str, keep: Callable[[str, str], float], edge_mm: float,
                 through: Point):
        self.layer = layer
        x0, y0, x1, y1 = board.board_rect
        # a grid point falls on `through`, so a track leaves a fine-pitch pad from its very centre
        x0, y0 = x0 + (through[0] - x0) % STEP_MM, y0 + (through[1] - y0) % STEP_MM
        self.x0, self.y0, self.rect, self.edge = x0, y0, board.board_rect, edge_mm
        self.w, self.h = int((x1 - x0) / STEP_MM) + 1, int((y1 - y0) / STEP_MM) + 1
        # what is in the way, as (box, distance to keep) and (start, end, half width + distance to keep)
        self.boxes = [(p["box"], keep(net, p["net_name"])) for p in board.pads
                      if p["net_name"] != net and layer in p["copper_layers"]]
        self.lines = [(t["start"], t["end"], t["width_mm"] / 2 + keep(net, t["net_name"])) for t in board.tracks
                      if t["net_name"] != net and t["layer"] == layer]
        self.lines += [(v["at"], v["at"], v.get("size", 0.6) / 2 + keep(net, v["net_name"])) for v in board.vias
                       if v["net_name"] != net]

    def at(self, cell: Tuple[int, int]) -> Point:
        return self.x0 + cell[0] * STEP_MM, self.y0 + cell[1] * STEP_MM

    def blocked(self, width: float) -> bytearray:
        """The cells where the centre of a track this wide may not be."""
        half, w, h = width / 2, self.w, self.h
        out = bytearray(w * h)

        def span(a: float, b: float, origin: float, size: int):
            return range(max(0, math.ceil((a - origin) / STEP_MM)), min(size, int((b - origin) / STEP_MM) + 1))

        inset = self.edge + half
        x0, y0, x1, y1 = self.rect
        for j in range(h):
            for i in range(w):
                x, y = self.at((i, j))
                if not (x0 + inset <= x <= x1 - inset and y0 + inset <= y <= y1 - inset):
                    out[j * w + i] = 1
        for box, gap in self.boxes:
            r = gap + half - TOLERANCE_MM
            for j in span(box[1] - r, box[3] + r, self.y0, h):
                for i in span(box[0] - r, box[2] + r, self.x0, w):
                    if _box_gap(box, self.at((i, j))) < r:
                        out[j * w + i] = 1
        for a, b, gap in self.lines:
            r = gap + half - TOLERANCE_MM
            for j in span(min(a[1], b[1]) - r, max(a[1], b[1]) + r, self.y0, h):
                for i in span(min(a[0], b[0]) - r, max(a[0], b[0]) + r, self.x0, w):
                    p = self.at((i, j))
                    if segment_segment_distance(p, p, a, b) < r:
                        out[j * w + i] = 1
        return out


def _search(grids: List[_Grid], a, b, width: float, neck: float, reach: float,
            change: Optional[bytearray] = None) -> Optional[List[Tuple[Point, bool, int]]]:
    """(point, whether the track is narrowed there, index of its grid's layer) from pad `a` to pad `b`, or None.
    `change` marks the cells with no room for the vias that would take the path to the other layer."""
    first = grids[0]
    blocked = [(g.blocked(width), g.blocked(neck)) for g in grids]

    def narrowed(cell, on: int) -> Optional[bool]:
        k = cell[1] * first.w + cell[0]
        wide, thin = blocked[on]
        if not wide[k]:
            return False
        p = first.at(cell)
        if not thin[k] and min(_box_gap(a["box"], p), _box_gap(b["box"], p)) <= reach:
            return True
        return None

    def centre_cell(pad):
        return (round((pad["at"][0] - first.x0) / STEP_MM), round((pad["at"][1] - first.y0) / STEP_MM))

    start, goal = centre_cell(a), centre_cell(b)
    queue = [(0.0, 0.0, start, n, -1) for n, g in enumerate(grids) if g.layer in a["copper_layers"]]
    best = {(start, n, -1): 0.0 for _, _, start, n, _ in queue}
    came: Dict[tuple, tuple] = {}

    def reach_from(here, state, new):
        if new < best.get(state, math.inf):
            best[state] = new
            came[state] = here
            cell, on, heading = state
            left = math.hypot(goal[0] - cell[0], goal[1] - cell[1]) * STEP_MM
            heapq.heappush(queue, (new + left, new, cell, on, heading))

    while queue:
        _, cost, cell, on, heading = heapq.heappop(queue)
        here = (cell, on, heading)
        if (grids[on].layer in b["copper_layers"] and _box_gap(b["box"], first.at(cell)) == 0
                and abs(cell[0] - goal[0]) + abs(cell[1] - goal[1]) <= 1):
            path, key = [], here
            while key:
                path.append((first.at(key[0]), narrowed(key[0], key[1]) is not False, key[1]))
                key = came.get(key)
            return path[::-1]
        if cost > best[here]:
            continue
        if change is not None and heading >= 0 and not change[cell[1] * first.w + cell[0]]:
            reach_from(here, (cell, 1 - on, -1), cost + VIA_COST)
        for d, (dx, dy) in enumerate(MOVES):
            nxt = (cell[0] + dx, cell[1] + dy)
            if not (0 <= nxt[0] < first.w and 0 <= nxt[1] < first.h):
                continue
            state = narrowed(nxt, on)
            if state is None:
                continue
            new = cost + STEP_MM * math.hypot(dx, dy) * (3.0 if state else 1.0) + (TURN_COST if d != heading else 0)
            reach_from(here, (nxt, on, d), new)
    return None


def _cluster(count: int, size: float) -> List[Point]:
    """Where `count` vias sit about the point the path changes layer at."""
    cols = math.ceil(math.sqrt(count))
    rows = math.ceil(count / cols)
    pitch = size + VIA_GAP_MM
    return [((i % cols - (cols - 1) / 2) * pitch, (i // cols - (rows - 1) / 2) * pitch) for i in range(count)]


def _no_change(grids: List[_Grid], board, net: str, offsets: List[Point], size: float) -> bytearray:
    """The cells where the vias would not fit: they stay clear of other nets on both layers and outside every pad."""
    radius = max(math.hypot(*o) for o in offsets) + size / 2
    first = grids[0]
    out = bytearray(map(max, *[g.blocked(2 * radius) for g in grids]))
    near = [p["box"] for p in board.pads if p["net_name"] == net]
    near += [tuple(v["at"]) * 2 for v in board.vias if v["net_name"] == net]
    for box in near:
        for j in range(first.h):
            for i in range(first.w):
                if _box_gap(box, first.at((i, j))) < radius + 0.1:
                    out[j * first.w + i] = 1
    return out


def _segments(path: List[Tuple[Point, bool]], net: str, layer: str, width: float, neck: float) -> List[Dict[str, Any]]:
    """The path as tracks: one for each straight run of one width."""
    out: List[Dict[str, Any]] = []
    previous = None
    for (p, p_thin), (q, q_thin) in zip(path, path[1:]):
        kind = (round(math.atan2(q[1] - p[1], q[0] - p[0]), 3), p_thin or q_thin)
        if kind == previous:
            out[-1]["end"] = [round(v, 4) for v in q]
        else:
            out.append({"net": net, "layer": layer, "width": neck if kind[1] else width,
                        "start": [round(v, 4) for v in p], "end": [round(v, 4) for v in q]})
        previous = kind
    return out


def _end_pour(path, pad, net: str, layer: str, width: float, name: str) -> Optional[Dict[str, Any]]:
    """A pour from `pad` to where the track leaving it is full width again; None when it never was narrowed."""
    thin = [p for p, narrow in path if narrow]
    near = [p for p in thin if _box_gap(pad["box"], p) <= width]
    if not near:
        return None
    index = max(i for i, (p, _) in enumerate(path) if p in near)
    last = path[min(len(path) - 1, index + int(width / STEP_MM))][0]
    x0, y0, x1, y1 = pad["box"]
    half = width / 2
    points = [(x, y) for x in (x0 - half, x1 + half) for y in (y0 - half, y1 + half)]
    points += [(last[0] + dx, last[1] + dy) for dx in (-half, half) for dy in (-half, half)]
    return {"name": name, "net": net, "layer": layer, "polygon": convex_hull(points)}


def plan(board: Board, loads: List[Dict[str, Any]], widths: Dict[Tuple[str, str], float],
         keep: Callable[[str, str], float], edge_mm: float,
         via: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, List[Dict[str, Any]]], List[str]]:
    """(tracks, vias and pours to add, the loads no path was found for). `widths` is each load's (from, to) -> mm.
    `via` gives the size and drill of a via and how many each load needs, and lets a path change outer layer.
    The heaviest path goes first; one that then finds no room is moved to the front and all are laid again."""
    order = sorted((x for x in loads if widths.get((x["from"], x["to"]))), key=lambda x: -x["current_a"])
    best, tried = None, []
    while order not in tried and len(tried) < ORDERS:
        tried.append(order)
        out, failed = _lay(board, order, widths, keep, edge_mm, via)
        if best is None or len(failed) < len(best[1]):
            best = out, failed
        if not failed:
            break
        order = sorted(order, key=lambda x: f"{x['from']} -> {x['to']}" not in failed)
    return best


def _lay(board: Board, loads: List[Dict[str, Any]], widths: Dict[Tuple[str, str], float],
         keep: Callable[[str, str], float], edge_mm: float,
         via: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, List[Dict[str, Any]]], List[str]]:
    """The paths laid one after another in the order given."""
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    out: Dict[str, List[Dict[str, Any]]] = {"tracks": [], "vias": [], "pours": []}
    failed: List[str] = []
    laid, holes = list(board.tracks), list(board.vias)
    for load in loads:
        key = (load["from"], load["to"])
        width = widths[key]
        a, b = sorted((pads[load["from"]], pads[load["to"]]),  # the finer pad first: the grid is aligned to it
                      key=lambda p: min(p["box"][2] - p["box"][0], p["box"][3] - p["box"][1]))
        net = a["net_name"]
        small = min(min(p["box"][2] - p["box"][0], p["box"][3] - p["box"][1]) for p in (a, b))
        neck = round(min(width, small), 3)
        view = type("View", (), {"board_rect": board.board_rect, "pads": board.pads, "tracks": laid,
                                 "vias": holes})()
        found = None
        # one layer if it can be, then both, joined by vias
        tries = [[layer] for layer in ("F.Cu", "B.Cu") if layer in a["copper_layers"] and layer in b["copper_layers"]]
        if via:
            tries.append(["F.Cu", "B.Cu"])
        for layers in tries:
            grids = [_Grid(view, net, layer, keep, edge_mm, a["at"]) for layer in layers]
            change = offsets = None
            if len(layers) == 2:
                offsets = _cluster(via["count"][key], via["size"])
                change = _no_change(grids, view, net, offsets, via["size"])
            path = _search(grids, a, b, width, neck, width * 0.9, change)
            if path is not None and len(path) > 1:
                found = path, layers, offsets
                break
        if found is None:
            failed.append(f"{key[0]} -> {key[1]}")
            continue
        path, layers, offsets = found
        runs, begin = [], 0
        for i in range(1, len(path) + 1):
            if i == len(path) or path[i][2] != path[begin][2]:
                runs.append(([(p, thin) for p, thin, _ in path[begin:i]], layers[path[begin][2]]))
                begin = i
        tracks = []
        for way, layer in runs:
            tracks += _segments(way, net, layer, width, neck)
        for way, _ in runs[1:]:
            x, y = way[0][0]
            for dx, dy in offsets:
                at = [round(x + dx, 4), round(y + dy, 4)]
                out["vias"].append({"net": net, "at": at, "size": via["size"], "drill": via["drill"],
                                    "layers": ["F.Cu", "B.Cu"]})
                holes.append({"at": tuple(at), "size": via["size"], "net_name": net})
                if dx or dy:
                    tracks += [{"net": net, "layer": layer, "width": min(width, via["size"]),
                                "start": [round(x, 4), round(y, 4)], "end": at} for layer in ("F.Cu", "B.Cu")]
        out["tracks"] += tracks
        laid += [{"start": t["start"], "end": t["end"], "width_mm": t["width"], "layer": t["layer"], "net_name": net}
                 for t in tracks]
        first, last = runs[0], runs[-1]
        for n, (pad, way, layer) in enumerate(((a, first[0], first[1]), (b, last[0][::-1], last[1]))):
            zone = _end_pour(way, pad, net, layer, width, f"irona-pour {key[0]} {key[1]} {n}")
            if zone:
                out["pours"].append(zone)
    return out, failed
