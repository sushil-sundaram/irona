"""`irona routable`: can this placed board be routed at all? No router runs.

A grid cell is closed to a net only when *every* point of it breaks a rule, so the free space is never smaller than the
real one: "these pads cannot be joined" is certain at the widths and clearances used, while passing is no promise.
Errors use the smallest the board allows; what only fails at the net classes' own values is a warning. Existing tracks
are ignored (a router may move them), and a net with a copper zone is only ever a warning (the zone may join it).
"""

import fnmatch
import json
import math
import re
from array import array
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona import contract, sexpr, stage
from irona.board import Board, transform
from irona.rules.kicad_files import netclass_values

# KiCad 10 loads a rule area with no entry for these as *not allowed* (checked with pcbnew 10.0.9).
BANNED_IF_MISSING = ("tracks", "vias", "footprints")
RESTRICTIONS = ("tracks", "vias", "pads", "copperpour", "footprints")
FREE, HARD = 0, -1
MAX_CELLS = 200_000


# --------------------------------------------------------------------------- rule areas
def rule_areas(path: Path, board: Board) -> List[Dict[str, Any]]:
    root = sexpr.parse(path.read_text(encoding="utf-8"))
    zones = list(sexpr.children(root, "zone"))
    for footprint in sexpr.children(root, "footprint"):
        zones += sexpr.children(footprint, "zone")
    areas = []
    for n, zone in enumerate(zones, 1):
        keepout = sexpr.child(zone, "keepout")
        if keepout is None:
            continue
        written = {k: sexpr.value(sexpr.child(keepout, k)) for k in RESTRICTIONS}
        banned = [k for k in RESTRICTIONS
                  if written[k] == "not_allowed" or (written[k] is None and k in BANNED_IF_MISSING)]
        layers_node = sexpr.child(zone, "layers") or sexpr.child(zone, "layer")
        layers = board._expand_layers([x for x in (layers_node or [])[1:] if isinstance(x, str)])
        polygons = [[(float(p[1]), float(p[2])) for p in sexpr.children(sexpr.child(poly, "pts"), "xy")]
                    for poly in sexpr.children(zone, "polygon")]
        areas.append({"name": sexpr.value(sexpr.child(zone, "name"), default="") or f"#{n}", "banned": banned,
                      "missing": [k for k in ("tracks", "vias") if written[k] is None], "layers": layers,
                      "polygons": [p for p in polygons if len(p) >= 3]})
    return areas


def _area_findings(areas) -> list:
    groups: Dict[Tuple, List[str]] = {}
    for a in areas:
        groups.setdefault((tuple(a["banned"]), tuple(a["missing"])), []).append(a["name"])
    out = []
    for (banned, missing), names in groups.items():
        counts = Counter(names)
        names = [f"{n} (×{c})" if c > 1 else n for n, c in counts.items()]
        total = sum(counts.values())
        what = f"{total} rule area(s) keep out {', '.join(banned) or 'nothing'}: {', '.join(names)}."
        if missing:
            out.append(contract.finding(
                "", "RULE_AREA_DEFAULTS", "suggested",
                f"{what} The file says nothing about {' or '.join(missing)}, and KiCad takes that as not allowed. "
                f"If only parts should be kept away, allow them in the area's properties."))
        else:
            out.append(contract.finding("", "RULE_AREA", "suggested", what))
    return out


# --------------------------------------------------------------------------- limits
def _limits(path: Path):
    """(the smallest the board allows, net -> its class's values, edge clearance)."""
    from irona import rules

    pro_path = path.with_suffix(".kicad_pro")
    pro = json.loads(pro_path.read_text(encoding="utf-8")) if pro_path.exists() else {}
    mins = ((pro.get("board") or {}).get("design_settings") or {}).get("rules") or {}
    packs = rules.load_for_board(path)

    def smallest(*values, default):
        given = [float(v) for v in values if v]
        return min(given) if given else default

    dru = path.with_suffix(".kicad_dru")
    custom = re.findall(r"\(constraint clearance \(min ([\d.]+)mm\)", dru.read_text(encoding="utf-8")) if dru.exists() else []
    least = {"clearance": smallest(mins.get("min_clearance"), packs.get("min_clearance_outer_mm"), *custom, default=0.09),
             "width": smallest(mins.get("min_track_width"), packs.get("min_track_width_outer_mm"), default=0.09),
             "via": smallest(mins.get("min_via_diameter"), packs.get("min_via_diameter_outer_mm"), default=0.25)}

    classes, patterns = netclass_values(pro_path)
    assignments = (pro.get("net_settings") or {}).get("netclass_assignments") or {}

    def of_net(net: str) -> Dict[str, float]:
        assigned = assignments.get(net) or []
        names = [assigned] if isinstance(assigned, str) else list(assigned)
        names += [cls for pattern, cls in patterns if fnmatch.fnmatchcase(net, pattern)]
        picked = [classes[n] for n in names if n in classes] or [classes.get("Default", {})]
        values = {}
        for key, field, floor in (("clearance", "clearance", least["clearance"]),
                                  ("width", "track_width", least["width"]), ("via", "via_diameter", least["via"])):
            values[key] = max([floor] + [float(c.get(field) or 0) for c in picked])
        return values

    return least, of_net, float(mins.get("min_copper_edge_clearance") or 0.0)


# --------------------------------------------------------------------------- geometry: signed distance, < 0 inside
def _segment(p, a, b) -> float:
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length)) if length else 0.0
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def _inside(p, segments) -> bool:
    x, y = p
    odd = False
    for (ax, ay), (bx, by) in segments:
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            odd = not odd
    return odd


def _polygon(points):
    segments = list(zip(points, points[1:] + points[:1]))

    def distance(p):
        d = min(_segment(p, a, b) for a, b in segments)
        return -d if _inside(p, segments) else d

    xs, ys = [x for x, _ in points], [y for _, y in points]
    return distance, (min(xs), min(ys), max(xs), max(ys))


def _pad_shape(pad):
    """Never bigger than the real pad: rounded corners are cut at least as much as KiCad cuts them."""
    (cx, cy), (w, h), a = pad["at"], pad["size"], math.radians(pad["angle"])
    if pad.get("offset"):  # the copper sits off the drill
        cx, cy = transform(pad["offset"], (cx, cy), pad["angle"])
    short = min(w, h)
    radius = {"circle": short / 2, "oval": short / 2, "rect": 0.0}.get(pad["shape"])
    if radius is None:
        radius = short * (pad["rratio"] if pad["shape"] == "roundrect" and pad["rratio"] else 0.5)
    ix, iy = w / 2 - radius, h / 2 - radius

    def distance(p):
        dx, dy = p[0] - cx, p[1] - cy
        u, v = dx * math.cos(a) - dy * math.sin(a), dx * math.sin(a) + dy * math.cos(a)
        qx, qy = abs(u) - ix, abs(v) - iy
        return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - radius

    reach = math.hypot(w, h) / 2
    return distance, (cx - reach, cy - reach, cx + reach, cy + reach)


# --------------------------------------------------------------------------- the grid
class Grid:
    def __init__(self, board: Board):
        x0, y0, x1, y1 = board.board_rect
        self.cell = max(0.1, math.sqrt((x1 - x0) * (y1 - y0) / MAX_CELLS))
        self.x0, self.y0 = x0, y0
        self.nx, self.ny = max(1, math.ceil((x1 - x0) / self.cell)), max(1, math.ceil((y1 - y0) / self.cell))
        self.hd = self.cell * math.sqrt(2) / 2
        self.size = self.nx * self.ny

    def centre(self, i: int, j: int):
        return (self.x0 + (i + 0.5) * self.cell, self.y0 + (j + 0.5) * self.cell)

    def near(self, shape, within: float):
        """Cells whose centre is at signed distance <= `within` of the shape."""
        distance, (ax, ay, bx, by) = shape
        pad = max(within, 0.0)
        for j in range(max(0, int((ay - pad - self.y0) / self.cell)), min(self.ny, int((by + pad - self.y0) / self.cell) + 1)):
            for i in range(max(0, int((ax - pad - self.x0) / self.cell)), min(self.nx, int((bx + pad - self.x0) / self.cell) + 1)):
                if distance(self.centre(i, j)) <= within:
                    yield j * self.nx + i

    def neighbours(self, k: int):
        j, i = divmod(k, self.nx)
        for dj in (-1, 0, 1):
            for di in (-1, 0, 1):
                if (di or dj) and 0 <= i + di < self.nx and 0 <= j + dj < self.ny:
                    yield k + dj * self.nx + di


class Space:
    """Per copper layer and for through vias: FREE, HARD, or the one net that may still use a cell."""

    def __init__(self, grid: Grid, board: Board, areas, values, edge: float):
        self.grid, self.board = grid, board
        self.layers = board.copper_layers or ["F.Cu"]
        self.net_id = {n: i + 1 for i, n in enumerate(sorted({p["net_name"] for p in board.pads if p["net_name"]}))}
        self.state = {layer: array("i", [FREE]) * grid.size for layer in self.layers}
        self.via = array("i", [FREE]) * grid.size
        self.who: Dict[str, array] = {layer: array("i", [0]) * grid.size for layer in self.layers}
        self.names = [""]
        half, via_r = values["width"] / 2, values["via"] / 2
        clearance = values["clearance"]

        for a in areas:
            for polygon in a["polygons"]:
                shape = _polygon(polygon)
                if "tracks" in a["banned"]:
                    self._block([l for l in a["layers"] if l in self.state], shape, half, HARD, f"rule area {a['name']}")
                if "vias" in a["banned"]:
                    self._block_via(shape, via_r, HARD)
        for p in board.pads:
            layers = [l for l in p["copper_layers"] if l in self.state]
            owner = self.net_id.get(p["net_name"], HARD)
            shape = _pad_shape(p)
            if layers:
                self._block(layers, shape, clearance + half, owner, f"pad {p['fp_ref']}.{p['num']}")
                self._block_via(shape, clearance + via_r, owner)
        if board.edges:
            self._outline(board.edges, edge + half, edge + via_r)

    def _mark(self, grid_state, k, owner) -> None:
        if grid_state[k] == FREE:
            grid_state[k] = owner
        elif grid_state[k] != owner:
            grid_state[k] = HARD

    def _block(self, layers, shape, reach, owner, name) -> None:
        self.names.append(name)
        for k in self.grid.near(shape, reach - self.grid.hd - 1e-6):
            for layer in layers:
                self._mark(self.state[layer], k, owner)
                self.who[layer][k] = len(self.names) - 1

    def _block_via(self, shape, reach, owner) -> None:
        for k in self.grid.near(shape, reach - self.grid.hd - 1e-6):
            self._mark(self.via, k, owner)

    def _outline(self, edges, track_reach, via_reach) -> None:
        self.names.append("the board edge")
        g, mark = self.grid, len(self.names) - 1
        near: Dict[int, float] = {}
        for a, b in edges:
            box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
            distance = lambda p, a=a, b=b: _segment(p, a, b)
            for k in g.near((distance, box), max(track_reach, via_reach, g.hd)):
                d = distance(g.centre(k % g.nx, k // g.nx))
                near[k] = min(near.get(k, d), d)
        for k in range(g.size):
            out = not _inside(g.centre(k % g.nx, k // g.nx), edges)
            d = near.get(k, math.inf)
            if (out and d >= g.hd) or d + g.hd < track_reach:
                for layer in self.layers:
                    self.state[layer][k] = HARD
                    self.who[layer][k] = mark
            if (out and d >= g.hd) or d + g.hd < via_reach:
                self.via[k] = HARD


class _Sets(dict):
    def find(self, a):
        root = a
        while self.setdefault(root, root) != root:
            root = self[root]
        while a != root:
            self[a], a = root, self[a]
        return root

    def join(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self[a] = b


class Regions:
    """Connected free space, shared by every net; a net then adds only the cells that are its alone."""

    def __init__(self, space: Space):
        self.space, g = space, space.grid
        self.label = {layer: array("i", [0]) * g.size for layer in space.layers}
        self.cells: List[Tuple[str, List[int]]] = [("", [])]
        for layer in space.layers:
            state, label = space.state[layer], self.label[layer]
            for start in range(g.size):
                if state[start] != FREE or label[start]:
                    continue
                n = len(self.cells)
                label[start] = n
                queue = [start]
                for k in queue:
                    for m in g.neighbours(k):
                        if state[m] == FREE and not label[m]:
                            label[m] = n
                            queue.append(m)
                self.cells.append((layer, queue))
        self.base = _Sets()
        for k in range(g.size):
            if space.via[k] == FREE:
                ids = [self.label[l][k] for l in space.layers if self.label[l][k]]
                for other in ids[1:]:
                    self.base.join(ids[0], other)

    def groups(self, net: str, pads) -> Tuple[List[List[Dict[str, Any]]], _Sets, dict]:
        """The net's pads, grouped by which can be joined by its tracks and vias."""
        space, g = self.space, self.space.grid
        mine = space.net_id[net]
        sets = _Sets(self.base)

        def node(layer, k):
            if space.state[layer][k] == mine:
                return (layer, k)
            return self.label[layer][k] or None

        own = {l: [k for k, v in enumerate(space.state[l]) if v == mine] for l in space.layers}
        for layer, cells in own.items():
            for k in cells:
                for m in g.neighbours(k):
                    other = node(layer, m)
                    if other is not None:
                        sets.join((layer, k), other)
        for k in {k for cells in own.values() for k in cells} | {k for k, v in enumerate(space.via) if v == mine}:
            if space.via[k] in (FREE, mine):
                ids = [n for n in (node(l, k) for l in space.layers) if n is not None]
                for other in ids[1:]:
                    sets.join(ids[0], other)

        touched = {}
        for i, p in enumerate(pads):
            sets.find(("pad", i))
            shape = _pad_shape(p)
            cells = list(g.near(shape, g.hd))
            for layer in [l for l in p["copper_layers"] if l in space.state]:
                for k in cells:
                    n = node(layer, k)
                    if n is not None:
                        sets.join(("pad", i), n)
                        touched.setdefault(i, []).append((layer, k))
        grouped: Dict[Any, list] = {}
        for i, p in enumerate(pads):
            grouped.setdefault(sets.find(("pad", i)), []).append(p)
        return list(grouped.values()), sets, {id(pads[i]): v for i, v in touched.items()}

    def blame(self, sets: _Sets, start: List[Tuple[str, int]], pad) -> str:
        """What closes off the region around `start`: the obstacles along its border."""
        space, g = self.space, self.space.grid
        seen: Counter = Counter()
        roots = {sets.find(("pad", 0))} if not start else set()
        visited, queue = set(start), list(start)
        for layer, k in queue:
            state = space.state[layer]
            for m in g.neighbours(k):
                if state[m] not in (FREE, space.net_id[pad["net_name"]]):
                    name = space.names[space.who[layer][m]]
                    if name and name.split(".")[0] != f"pad {pad['fp_ref']}":
                        seen[name] += 1
                elif (layer, m) not in visited:
                    visited.add((layer, m))
                    queue.append((layer, m))
        if not seen:  # the pad has no open cell at all: what covers it
            for layer in pad["copper_layers"]:
                for k in g.near(_pad_shape(pad), g.hd):
                    if layer in space.who and space.names[space.who[layer][k]]:
                        seen[space.names[space.who[layer][k]]] += 1
        return ", ".join(name for name, _ in seen.most_common(3)) or "other copper"


# --------------------------------------------------------------------------- checks
def _reach(space: Space, net: str, cells, enough: float) -> float:
    """Board area (mm²) a track from `cells` can get to, counted up to just past `enough`."""
    reach, queue = set(cells), list(cells)
    flat = {k for _, k in cells}
    for layer, k in queue:
        if len(flat) * space.grid.cell ** 2 > enough:
            break
        for m in space.grid.neighbours(k):
            if space.state[layer][m] in (FREE, space.net_id[net]) and (layer, m) not in reach:
                reach.add((layer, m))
                flat.add(m)
                queue.append((layer, m))
    return len(flat) * space.grid.cell ** 2
def _connections(space: Space, regions: Regions, nets: Dict[str, list], planes) -> Dict[str, Dict[str, Any]]:
    out = {}
    for net, pads in nets.items():
        groups, sets, touched = regions.groups(net, pads)
        if len(groups) < 2:
            continue
        # A single pad that reaches under 10 mm² of board (on all layers together) is closed in.
        sizes = [(_reach(space, net, touched.get(id(group[0]), []), 10.0), group) for group in groups if len(group) == 1]
        area, lone = min(sizes, key=lambda s: s[0]) if sizes else (math.inf, min(groups, key=len))
        cells = touched.get(id(lone[0]), [])
        stuck = area <= 10.0
        blame = regions.blame(sets, cells, lone[0])
        if stuck:
            message = f"No track can leave pad {lone[0]['fp_ref']}.{lone[0]['num']} (net {net}): closed in by {blame}."
        else:
            sides = " | ".join(", ".join(sorted(f"{p['fp_ref']}.{p['num']}" for p in group)[:6]) for group in groups[:4])
            message = f"Net {net} cannot be joined on any layer: {sides} are cut off from each other by {blame}."
        out[net] = {"code": "PAD_CANNOT_LEAVE" if stuck else "NET_CUT", "ref": lone[0]["fp_ref"],
                    "at": lone[0]["at"], "message": message, "plane": net in planes}
    return out


def _gaps(space: Space, values, nets: Dict[str, list], planes) -> Optional[Dict[str, Any]]:
    """The straight cut across the board that more nets must cross than it can hold, if any."""
    g = space.grid
    spans = {}
    for net, pads in nets.items():
        if net not in planes:
            spans[space.net_id[net]] = [(min(p["at"][a] for p in pads), max(p["at"][a] for p in pads)) for a in (0, 1)]
    pitch = values["width"] + values["clearance"]
    worst = None
    for axis, count in ((0, g.nx), (1, g.ny)):
        for line in range(count):
            at = (g.x0, g.y0)[axis] + (line + 0.5) * g.cell
            crossing = {n for n, span in spans.items() if span[axis][0] < at - g.cell and span[axis][1] > at + g.cell}
            if not crossing or (worst and len(crossing) <= worst["short"]):
                continue
            cells = range(line, g.size, g.nx) if axis == 0 else range(line * g.nx, (line + 1) * g.nx)
            room = 0
            for layer in space.layers:
                run = 0
                state = space.state[layer]
                for k in list(cells) + [None]:
                    if k is not None and (state[k] == FREE or state[k] in crossing):
                        run += 1
                    elif run:
                        room += int(run * g.cell / pitch) + 1
                        run = 0
            short = len(crossing) - room
            if short > 0 and (not worst or short > worst["short"]):
                seen: Counter = Counter()
                for layer in space.layers:
                    seen.update(space.names[space.who[layer][k]] for k in cells
                                if space.state[layer][k] != FREE and space.names[space.who[layer][k]])
                worst = {"short": short, "nets": len(crossing), "room": room, "axis": "x" if axis == 0 else "y",
                         "at": at, "blame": ", ".join(name for name, _ in seen.most_common(3)) or "other copper"}
    return worst


def check(path: Path) -> list:
    path = Path(path)
    board = Board(path)
    areas = rule_areas(path, board)
    findings = _area_findings(areas)
    if stage.detect(board) == "unplaced":
        return findings + [contract.finding("", "NOT_PLACED", "needs_a_look",
                                            "Routability not checked: no part is inside the board outline yet.")]
    if not board.edges:
        findings.append(contract.finding("", "NO_OUTLINE", "needs_a_look",
                                         "No board outline on Edge.Cuts: the board edge was not taken into account."))
    least, of_net, edge = _limits(path)
    nets: Dict[str, list] = {}
    for p in board.pads:
        if p["net_name"] and p["copper_layers"]:
            nets.setdefault(p["net_name"], []).append(p)
    nets = {n: pads for n, pads in nets.items() if len(pads) > 1 and not n.startswith("unconnected-")}
    planes = {z["net_name"] for z in board.zones if z["net_name"]}
    grid = Grid(board)

    def run(values, chosen):
        space = Space(grid, board, areas, values, edge)
        return (_connections(space, Regions(space), chosen, planes) if chosen else {}), _gaps(space, values, chosen, planes)

    cut, gap = run(least, nets)
    at_least = f"even at {least['width']:g} mm track and {least['clearance']:g} mm clearance"
    for net, c in cut.items():
        findings.append(contract.finding(
            c["ref"], c["code"], "needs_a_look" if c["plane"] else "your_call",
            f"{c['message']} ({at_least}{'; its copper zone may still join it' if c['plane'] else ''})", at=c["at"]))

    # The classes' own values: one pass for each distinct set of them.
    by_class: Dict[Tuple, Dict[str, list]] = {}
    for net, pads in nets.items():
        v = of_net(net)
        if (v["width"], v["clearance"], v["via"]) != (least["width"], least["clearance"], least["via"]):
            by_class.setdefault((v["width"], v["clearance"], v["via"]), {})[net] = pads
    soft_gap = None
    for (width, clearance, via), chosen in by_class.items():
        soft, found_gap = run({"width": width, "clearance": clearance, "via": via}, chosen)
        soft_gap = soft_gap or found_gap
        for net, c in soft.items():
            if net not in cut:
                findings.append(contract.finding(
                    c["ref"], c["code"], "suggested", f"{c['message']} (at its net class's {width:g} mm track and "
                    f"{clearance:g} mm clearance; it fits when narrowed)", at=c["at"]))

    for found, bucket, rule in ((gap, "your_call", at_least), (None if gap else soft_gap, "suggested",
                                                             "at the net classes' widths and clearances")):
        if found:
            findings.append(contract.finding(
                "", "GAP_TOO_NARROW", bucket,
                f"At {found['axis']} = {found['at']:.1f} mm, {found['nets']} nets have pads on both sides but at most "
                f"{found['room']} tracks fit across ({rule}). In the way: {found['blame']}."))
    if not [f for f in findings if f["code"] in ("NET_CUT", "PAD_CANNOT_LEAVE", "GAP_TOO_NARROW")]:
        findings.append(contract.finding("", "ROUTABLE", "suggested",
                                         f"Nothing found that stops routing: {len(nets)} nets checked. This is not a "
                                         f"promise that a router will finish."))
    return findings
