"""
Placement as pure geometry. Fixed parts go down first, then edge parts, then each large part followed by the
parts that belong to it (nearest pad first), then whatever is left. A part takes the free position in growing
rings around its anchor pad that gives the shortest connection to it.
"""

import fnmatch
import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from irona.layout.settings import Placement

Box = Tuple[float, float, float, float]
Position = Tuple[float, float, int]
STEP = 0.25
GAP = 0.2       # between courtyards
INSIDE = 0.5    # courtyard to board edge
_GROUND = re.compile(r"GND|VSS", re.I)


@dataclass
class Item:
    ref: str
    box: Box
    pads: Dict[str, Tuple[float, float]]
    nets: Dict[str, str]
    value: str = ""
    copper: Tuple[Tuple[str, Box], ...] = ()  # (net, pad box in the footprint's own coordinates)


class Apart:
    """The mm two nets must stay from each other, from the [[isolation]] rules of rules/project.toml."""

    def __init__(self, groups):
        self.groups, self.known = list(groups), {}

    def __bool__(self) -> bool:
        return bool(self.groups)

    def __call__(self, a: str, b: str) -> float:
        if (a, b) not in self.known:
            def among(net, patterns):
                return any(net == p or fnmatch.fnmatchcase(net, p) for p in patterns)
            self.known[a, b] = max([mm for x, y, mm in self.groups
                                    if (among(a, x) and among(b, y)) or (among(a, y) and among(b, x))], default=0.0)
        return self.known[a, b]


@dataclass
class Result:
    positions: Dict[str, Position] = field(default_factory=dict)
    reasons: Dict[str, str] = field(default_factory=dict)
    unplaced: List[str] = field(default_factory=list)
    conflicts: List[Tuple[str, str]] = field(default_factory=list)  # fixed parts that are not legal where they are


def turn(x: float, y: float, rotation: int) -> Tuple[float, float]:
    """KiCad's rotation: counter-clockwise on screen (y down)."""
    for _ in range(int(rotation // 90) % 4):
        x, y = y, -x
    if rotation % 90:
        a = math.radians(rotation % 90)
        x, y = x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)
    return x, y


def box_at(item: Item, position: Position) -> Box:
    x, y, rotation = position
    x0, y0, x1, y1 = item.box
    pts = [turn(a, b, rotation) for a, b in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    return (x + min(p[0] for p in pts), y + min(p[1] for p in pts),
            x + max(p[0] for p in pts), y + max(p[1] for p in pts))


def pad_at(item: Item, position: Position, number: str) -> Tuple[float, float]:
    dx, dy = turn(*item.pads[number], position[2])
    return position[0] + dx, position[1] + dy


def copper_at(item: Item, position: Position) -> List[Tuple[str, Box]]:
    """The item's pads, by net, where they are at `position`."""
    return [(net, box_at(Item(item.ref, box, {}, {}), position)) for net, box in item.copper]


def _capacitance(value: str) -> float:
    m = re.match(r"\s*([\d.]+)\s*([pnuµm])", value or "")
    return float(m.group(1)) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3}[m.group(2)] if m else 1.0


def _crosses(a: Tuple[float, float], b: Tuple[float, float], box: Box) -> bool:
    """Whether the segment has any point inside the box (Liang-Barsky)."""
    low, high = 0.0, 1.0
    for start, delta, lo, hi in ((a[0], b[0] - a[0], box[0], box[2]), (a[1], b[1] - a[1], box[1], box[3])):
        if abs(delta) < 1e-12:
            if not lo < start < hi:
                return False
            continue
        t0, t1 = sorted(((lo - start) / delta, (hi - start) / delta))
        low, high = max(low, t0), min(high, t1)
    return low < high


def _inside(point: Tuple[float, float], edges: list) -> bool:
    """Even-odd rule over every outline segment, so cut-outs count as outside."""
    x, y = point
    hits = 0
    for (x0, y0), (x1, y1) in edges:
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            hits += 1
    return hits % 2 == 1


def _step(r: float) -> float:
    """Fine close to the anchor, coarser far from it, where exactness no longer matters."""
    return STEP if r < 5 else 2 * STEP if r < 15 else 4 * STEP


class _Board:
    def __init__(self, area: Box, keepouts: List[Box], items: Dict[str, Item], halo: Dict[str, float],
                 edges: list, apart: Optional[Apart] = None):
        self.area, self.items, self.halo, self.edges = area, items, halo, edges
        self.apart = apart
        self.copper: Dict[str, List[Tuple[str, Box]]] = {}  # of the parts that are down
        rect = {area[0], area[2]}, {area[1], area[3]}
        # a plain rectangle needs no polygon test
        self.shaped = any(not (p[0] in rect[0] or p[1] in rect[1]) for e in edges for p in e) or len(edges) > 4
        self.taken: List[Box] = list(keepouts)
        self.blocker = 0  # the box that refused the last position usually refuses the next one too
        self.result = Result()

    def fits(self, ref: str, box: Box, inside: float = INSIDE) -> bool:
        x0, y0, x1, y1 = box
        ax0, ay0, ax1, ay1 = self.area
        if x0 < ax0 + inside or y0 < ay0 + inside or x1 > ax1 - inside or y1 > ay1 - inside:
            return False
        h = self.halo.get(ref, 0.0) + GAP
        x0, y0, x1, y1 = x0 - h, y0 - h, x1 + h, y1 + h
        if self.blocker < len(self.taken):
            t = self.taken[self.blocker]
            if x1 > t[0] and t[2] > x0 and y1 > t[1] and t[3] > y0:
                return False
        for i, t in enumerate(self.taken):
            if x1 > t[0] and t[2] > x0 and y1 > t[1] and t[3] > y0:
                self.blocker = i
                return False
        if self.shaped:
            x0, y0, x1, y1 = box[0] - inside, box[1] - inside, box[2] + inside, box[3] + inside
            if not _inside(((x0 + x1) / 2, (y0 + y1) / 2), self.edges):
                return False
            if any(_crosses(a, b, (x0, y0, x1, y1)) for a, b in self.edges):
                return False
        return True

    def isolated(self, item: Item, position: Position) -> bool:
        """Whether every pad keeps the distance its net needs from the pads already down."""
        if not self.apart:
            return True
        for net, (x0, y0, x1, y1) in copper_at(item, position):
            for ref, pads in self.copper.items():
                if ref == item.ref:
                    continue
                for other, (a0, b0, a1, b1) in pads:
                    need = self.apart(net, other)
                    if need and math.hypot(max(a0 - x1, x0 - a1, 0), max(b0 - y1, y0 - b1, 0)) < need:
                        return False
        return True

    def legal(self, item: Item, position: Position, inside: float = INSIDE) -> bool:
        return self.fits(item.ref, box_at(item, position), inside) and self.isolated(item, position)

    def put(self, item: Item, position: Position, reason: str) -> None:
        position = (round(position[0], 3), round(position[1], 3), position[2])
        self.result.positions[item.ref] = position
        self.result.reasons[item.ref] = reason
        h = self.halo.get(item.ref, 0.0)
        x0, y0, x1, y1 = box_at(item, position)
        self.taken.append((x0 - h, y0 - h, x1 + h, y1 + h))
        if self.apart:
            self.copper[item.ref] = copper_at(item, position)

    def near(self, item: Item, target: Tuple[float, float], pad: Optional[str], reason: str) -> bool:
        """The free position whose `pad` (else centre) lies closest to `target`."""
        span = max(self.area[2] - self.area[0], self.area[3] - self.area[1])
        shapes = [(rotation, box_at(item, (0, 0, rotation)),
                   pad_at(item, (0, 0, rotation), pad) if pad in item.pads else (0.0, 0.0))
                  for rotation in (0, 90, 180, 270)]
        longest = max(item.box[2] - item.box[0], item.box[3] - item.box[1])
        best: Optional[Tuple[float, Position]] = None
        limit = float("inf")
        r = 0.0
        while r <= span:
            step = _step(r)
            n = int(round(r / step))
            ring = [(0, 0)] if not n else (
                [(i, -n) for i in range(-n, n + 1)] + [(i, n) for i in range(-n, n + 1)]
                + [(-n, j) for j in range(-n + 1, n)] + [(n, j) for j in range(-n + 1, n)])
            for i, j in ring:
                x, y = target[0] + i * step, target[1] + j * step
                for rotation, box, (px, py) in shapes:
                    dx, dy = x + px - target[0], y + py - target[1]
                    distance = dx * dx + dy * dy
                    if (distance < limit and self.fits(item.ref, (x + box[0], y + box[1], x + box[2], y + box[3]))
                            and self.isolated(item, (x, y, rotation))):
                        best, limit = (math.sqrt(distance), (x, y, rotation)), distance - 1e-9
            # a later ring can still bring the pad closer, but not once it is this far beyond the best
            if best and r > best[0] + longest:
                break
            r += step
        if best:
            self.put(item, best[1], reason)
        return best is not None

    def along(self, item: Item, side: str, reason: str) -> bool:
        """Against one edge, pads turned inward, as near the middle of the edge as there is room."""
        ax0, ay0, ax1, ay1 = self.area
        centre = ((ax0 + ax1) / 2, (ay0 + ay1) / 2)
        vertical = side in ("left", "right")

        def shape(rotation):  # long side along the edge, then pads towards the board
            x0, y0, x1, y1 = box_at(item, (0, 0, rotation))
            across = x1 - x0 if vertical else y1 - y0
            pads = [turn(*p, rotation) for p in item.pads.values()] or [(0, 0)]
            lean = sum(p[0] if vertical else p[1] for p in pads) / len(pads)
            return across, -lean if side in ("left", "top") else lean

        inward = 1 if side in ("left", "top") else -1
        rotations = sorted((0, 90, 180, 270), key=shape)
        deepest = (ax1 - ax0 if vertical else ay1 - ay0) / 2
        depth = 0.0
        while depth <= deepest:  # further in only where the outline is not straight
            for rotation in rotations:
                x0, y0, x1, y1 = box_at(item, (0, 0, rotation))
                fixed = {"left": ax0 + INSIDE - x0, "right": ax1 - INSIDE - x1,
                         "top": ay0 + INSIDE - y0, "bottom": ay1 - INSIDE - y1}[side] + inward * depth
                for k in range(int((ay1 - ay0 if vertical else ax1 - ax0) / STEP) + 2):
                    slide = (centre[1] if vertical else centre[0]) + (k + 1) // 2 * STEP * (1 if k % 2 else -1)
                    position = (fixed, slide, rotation) if vertical else (slide, fixed, rotation)
                    if self.legal(item, position, INSIDE - 1e-6):
                        self.put(item, position, reason)
                        return True
            depth += 1.0
        return False


def _anchor(item: Item, items: List[Item], supplies: Set[str], cfg: Placement) -> Optional[Tuple[str, str, str]]:
    """(anchor ref, net, why) for a part, or None when it stands on its own."""
    by_ref = {p.ref: p for p in items}
    if item.ref in cfg.anchors:
        ref, net = cfg.anchors[item.ref]
        return ref, net, f"set in placement.toml, on {net}"
    if len(item.pads) > 2:
        return None
    nets = set(item.nets.values())
    ground = {n for n in nets if _GROUND.search(n)}
    links = sorted(nets - ground)
    if not links:
        return None
    if item.ref.startswith("L"):
        # An inductor belongs beside its regulator: on the switch node, which has no capacitor to ground, and not on
        # the output, where the largest chip would win.
        supplied = {n for p in items if p.ref.startswith("C") and any(_GROUND.search(v) for v in p.nets.values())
                    for n in p.nets.values()}
        links = [n for n in links if n not in supplied
                 and any(len(p.pads) > 2 and n in p.nets.values() for p in items if p is not item)] or links
    best = None
    for net in links:
        for other in items:
            pads = sum(1 for n in other.nets.values() if n == net)
            if other is item or not pads:
                continue
            rank = (len(other.pads) > 2, other.ref in cfg.hot_loop, other.ref.startswith("L"), len(other.pads), pads)
            # a part may only hang from a larger or preferred one, so anchors never form a ring
            mine = (False, item.ref in cfg.hot_loop, item.ref.startswith("L"), len(item.pads), 1)
            if (rank, other.ref) > (mine, item.ref) and (best is None or (rank, other.ref) > best[0]):
                best = ((rank, other.ref), other.ref, net)
    if not best or best[1] not in by_ref:
        return None
    what = "decoupling" if ground and net_is_supply(best[2], supplies) else "connected"
    return best[1], best[2], f"{what} on {best[2]}"


def net_is_supply(net: str, supplies: Set[str]) -> bool:
    return net in supplies


def place(items: List[Item], area: Box, supplies: Set[str], cfg: Placement,
          keepouts: Optional[List[Box]] = None, obstacles: Optional[List[Box]] = None,
          edges: Optional[list] = None, apart: Optional[Apart] = None) -> Result:
    """`area` is the outline; `cfg.fixed` and `keepouts` are relative to its top-left corner."""
    ax0, ay0 = area[0], area[1]
    by_ref = {p.ref: p for p in items}
    board = _Board(area, [(k[0] + ax0, k[1] + ay0, k[2] + ax0, k[3] + ay0) for k in keepouts or []]
                   + list(obstacles or []), by_ref, cfg.halo_mm, list(edges or []), apart)
    done: Set[str] = set()

    def finish(item: Item, ok: bool) -> None:
        done.add(item.ref)
        if not ok:
            board.result.unplaced.append(item.ref)

    for ref, (x, y, rotation) in cfg.fixed.items():
        item, at = by_ref[ref], (x + ax0, y + ay0, rotation)
        if not board.legal(item, at, 0.0):
            board.result.conflicts.append((ref, "it overlaps another part or keep-out, or leaves the outline"))
        board.put(item, at, "fixed in placement.toml")
        done.add(ref)
    for ref, side in sorted(cfg.edge.items()):
        if ref not in done:
            finish(by_ref[ref], board.along(by_ref[ref], side, f"{side} edge"))

    anchors = {p.ref: _anchor(p, items, supplies, cfg) for p in items}
    group_of = {ref: g for g, members in cfg.groups.items() for ref in members}
    order = {g: i for i, g in enumerate(cfg.group_order)}

    def size(p: Item) -> float:
        return (p.box[2] - p.box[0]) * (p.box[3] - p.box[1])

    def key(p: Item):
        return order.get(group_of.get(p.ref), len(order)), -len(p.pads), -size(p), p.ref

    def follow(parent: Item) -> None:
        """The parts anchored to `parent`: power loop, then decoupling small to large, then the rest."""
        children = [p for p in items if p.ref not in done and anchors[p.ref] and anchors[p.ref][0] == parent.ref]

        def first(p: Item):
            net = anchors[p.ref][1]
            return (p.ref not in cfg.hot_loop, not net_is_supply(net, supplies), _capacitance(p.value), p.ref)

        for child in sorted(children, key=first):
            if child.ref in done or parent.ref not in board.result.positions:
                continue
            _, net, why = anchors[child.ref]
            targets = [n for n, v in parent.nets.items() if v == net and n in parent.pads]
            mine = next((n for n, v in child.nets.items() if v == net and n in child.pads), None)
            here = board.result.positions[parent.ref]
            spot = pad_at(parent, here, targets[0]) if targets else here[:2]
            finish(child, board.near(child, spot, mine, f"next to {parent.ref}, {why}"))
            follow(child)

    def settle(item: Item) -> None:
        """A part with no anchor: beside what it connects to most, else the middle of the board."""
        links, target, pad, why = 0, ((area[0] + area[2]) / 2, (area[1] + area[3]) / 2), None, "middle of the board"
        for number, net in item.nets.items():
            if net in supplies or number not in item.pads:
                continue
            for ref, position in board.result.positions.items():
                other = by_ref[ref]
                hits = [n for n, v in other.nets.items() if v == net and n in other.pads]
                shared = len(set(item.nets.values()) & set(other.nets.values()) - supplies)
                if hits and shared > links:
                    links, target, pad, why = shared, pad_at(other, position, hits[0]), number, f"near {ref}, on {net}"
        finish(item, board.near(item, target, pad, why))
        follow(item)

    for item in items:
        if item.ref in done:
            follow(item)
    for item in sorted((p for p in items if not anchors[p.ref]), key=key):
        if item.ref not in done:
            settle(item)
    for item in sorted(items, key=key):  # anything whose anchor was never placed
        if item.ref not in done:
            settle(item)
    return board.result
