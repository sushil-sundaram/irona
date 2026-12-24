"""
Wires for one placed sheet. Signal nets inside a group are routed on the grid (A*); supplies, nets between groups
or sheets, and nets that cannot be routed get a short stub and a label on each pin. Two nets may cross at right
angles in open space and nowhere else.
"""

import heapq
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

from irona.schgen.place import OUT, PAPERS, PlacedInput, Sheet, body, pin_position

Point = Tuple[int, int]
_STEPS = ((1, 0), (-1, 0), (0, 1), (0, -1))
BEND, CROSS = 3, 2


@dataclass(frozen=True)
class Label:
    at: Point
    net: str
    kind: str  # local | global | power
    side: str  # which way it points


@dataclass
class Routing:
    wires: List[Tuple[Point, Point, str]]
    junctions: List[Point]
    labels: List[Label]
    nc: List[Point]
    fallbacks: List[str]


def _axis(step: Point) -> str:
    return "h" if step[0] else "v"


def _edge(a: Point, b: Point) -> Tuple[Point, Point]:
    return (a, b) if a <= b else (b, a)


class _Grid:
    def __init__(self, size: Point, blocked: Set[Point], pins: Dict[Point, str]):
        self.size, self.blocked, self.pins = size, blocked, pins
        self.use: Dict[Point, str] = {}  # "h"/"v": a straight wire, may be crossed; "x": may not
        self.crossed: Set[Point] = set()
        self.edges: Dict[str, Set[Tuple[Point, Point]]] = {}

    def inside(self, p: Point) -> bool:
        return 0 <= p[0] <= self.size[0] and 0 <= p[1] <= self.size[1]

    def free(self, p: Point) -> bool:
        return self.inside(p) and p not in self.blocked and p not in self.pins and p not in self.use

    def add(self, net: str, path: List[Point]) -> None:
        for i, p in enumerate(path):
            if i:
                self.edges.setdefault(net, set()).add(_edge(path[i - 1], p))
            straight = None
            if 0 < i < len(path) - 1:
                a = (p[0] - path[i - 1][0], p[1] - path[i - 1][1])
                if a == (path[i + 1][0] - p[0], path[i + 1][1] - p[1]):
                    straight = _axis(a)
            if p in self.use:
                if straight and self.use[p] not in ("x", straight):
                    self.crossed.add(p)
                self.use[p] = "x"
            else:
                self.use[p] = straight or "x"

    def stub(self, net: str, at: Point, side: str, marker: int) -> Point:
        """A short wire out of a pin; the label goes at its far end. `marker` is the room the label or power
        symbol wants beyond it, kept clear of later wires when there is space."""
        dx, dy = OUT[side]
        for reserve in (marker, 0):
            for length in (2, 1, 3, 4):
                path = [(at[0] + dx * i, at[1] + dy * i) for i in range(length + 1 + reserve)]
                if all(self.free(p) for p in path[1:]):
                    self.add(net, path[:length + 1])
                    for p in path:
                        self.use[p] = "x"
                    return path[length]
        return at

    def spur(self, net: str, room: int, text: Set[Point]) -> Optional[Tuple[Point, str]]:
        """A short branch off a straight stretch of the net's wire with `room` clear cells beyond it."""
        own = {p for edge in self.edges.get(net, ()) for p in edge}
        straight = sorted(p for p in own if self.use.get(p) in ("h", "v") and p not in self.crossed)
        for stem, at in ((stem, at) for stem in (2, 3, 4, 5) for at in straight):
            for side in (("top", "bottom") if self.use[at] == "h" else ("right", "left")):
                dx, dy = OUT[side]
                cells = [(at[0] + dx * i, at[1] + dy * i) for i in range(1, stem + 1 + room)]
                beside = [(x + abs(dy) * k, y + abs(dx) * k) for x, y in cells[stem - 1:] for k in (-1, 1)]
                if all(self.free(p) for p in cells + beside) and not text.intersection(cells[stem - 1:] + beside):
                    self.add(net, [at] + cells[:stem])
                    for p in [at] + cells + beside:
                        self.use[p] = "x"
                    return cells[stem - 1], side
        return None

    def path(self, start: Point, goals: Set[Point], limit: int) -> Optional[List[Point]]:
        def estimate(p):
            return min(abs(p[0] - g[0]) + abs(p[1] - g[1]) for g in goals)

        queue = [(estimate(start), 0, start, (0, 0))]
        best = {(start, (0, 0)): 0}
        came: Dict[tuple, tuple] = {}
        expanded = 0
        while queue:
            _, cost, p, step = heapq.heappop(queue)
            if p in goals:
                state, out = (p, step), [p]
                while state in came:
                    state = came[state]
                    out.append(state[0])
                return out[::-1]
            if cost > best[(p, step)]:
                continue
            expanded += 1
            if expanded > limit:
                return None
            crossing = p != start and p in self.use
            for nxt in _STEPS:
                if nxt == (-step[0], -step[1]) and step != (0, 0):
                    continue
                if crossing and nxt != step:
                    continue
                q = (p[0] + nxt[0], p[1] + nxt[1])
                extra = 0
                if q not in goals:
                    if not self.inside(q) or q in self.blocked or q in self.pins:
                        continue
                    if q in self.use:
                        if self.use[q] == "x" or self.use[q] == _axis(nxt):
                            continue
                        extra = CROSS
                total = cost + 1 + extra + (BEND if step not in ((0, 0), nxt) else 0)
                if total < best.get((q, nxt), 1 << 30):
                    best[(q, nxt)] = total
                    came[(q, nxt)] = (p, step)
                    heapq.heappush(queue, (total + estimate(q), total, q, nxt))
        return None


def route(sheet: Sheet, parts: List[PlacedInput], power: Set[str], shared: Set[str] = frozenset(),
          limit: int = 20000) -> Routing:
    pins: Dict[Point, str] = {}
    nets: Dict[str, Dict[Point, Tuple[str, str]]] = {}  # net -> {point: (side, group)}
    blocked: Set[Point] = set()
    nc: List[Point] = []
    supplies = set(power)
    for part in parts:
        placed = sheet.parts[part.ref]
        x0, y0, x1, y1 = body(part.symbol, placed)
        blocked |= {(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)}
        for pin in part.symbol.pins:
            at, side = pin_position(part.symbol, placed, pin.number)
            net = part.nets[pin.number]
            if net == "NC":
                if at not in pins:
                    nc.append(at)
                pins[at] = f" nc {at}"
                continue
            if pins.setdefault(at, net) != net:
                raise ValueError(f"pins of different nets meet at {at}")
            nets.setdefault(net, {})[at] = (side, sheet.groups.get(part.ref, ""))
            if pin.type == "power_in":
                supplies.add(net)

    grid = _Grid(PAPERS[sheet.paper], blocked, pins)
    labels: List[Label] = []
    fallbacks: List[str] = []

    def kind(net: str) -> str:
        return "power" if net in supplies else "global" if net in shared else "local"

    def label_every_pin(net: str) -> None:
        for at, (side, _) in nets[net].items():
            labels.append(Label(grid.stub(net, at, side, 3), net, kind(net), side))

    wired = [n for n in nets if kind(n) == "local" and len(nets[n]) > 1 and len({g for _, g in nets[n].values()}) == 1]
    for net in nets:
        if net not in wired:
            label_every_pin(net)

    def span(net: str) -> int:
        xs, ys = zip(*nets[net])
        return max(xs) - min(xs) + max(ys) - min(ys)

    named: List[Tuple[str, Point]] = []
    for net in sorted(wired, key=lambda n: (span(n), n)):
        saved = dict(grid.use), set(grid.crossed)
        points = list(nets[net])
        first = points.pop(0)
        tree = {first}
        while points:
            start = min(points, key=lambda p: min(abs(p[0] - t[0]) + abs(p[1] - t[1]) for t in tree))
            path = grid.path(start, tree - grid.crossed, limit)
            if path is None:
                grid.use, grid.crossed = saved
                grid.edges.pop(net, None)
                fallbacks.append(net)
                label_every_pin(net)
                break
            grid.add(net, path)
            tree |= set(path)
            points.remove(start)
        else:
            named.append((net, first))
    text: Set[Point] = set()  # where part references and values are written
    for part in parts:
        x0, y0, x1, y1 = body(part.symbol, sheet.parts[part.ref])
        text |= {(x, y) for x in range(x0 - 2, x1 + 3) for y in range(y0 - 2, y1 + 4)}
    for net, first in named:  # after all wires, so a name box lands in space nothing else wants
        spot = grid.spur(net, len(net) + 2, text)
        labels.append(Label(spot[0], net, "local", spot[1]) if spot else Label(first, net, "local", nets[net][first][0]))

    wires, junctions = _segments(grid, labels)
    return Routing(wires, junctions, labels, nc, fallbacks)


def _segments(grid: _Grid, labels: List[Label]) -> Tuple[List[Tuple[Point, Point, str]], List[Point]]:
    """Unit edges joined into straight wires, broken at corners, junctions, pins and labels."""
    wires, junctions = [], []
    stops = set(grid.pins) | {label.at for label in labels}
    for net, edges in grid.edges.items():
        near: Dict[Point, List[Point]] = {}
        for a, b in edges:
            near.setdefault(a, []).append(b)
            near.setdefault(b, []).append(a)
        junctions += [p for p, n in near.items() if len(n) + (p in grid.pins) >= 3]

        def breaks(p: Point) -> bool:
            n = near[p]
            return p in stops or len(n) != 2 or (n[0][0] != n[1][0] and n[0][1] != n[1][1])

        seen: Set[Tuple[Point, Point]] = set()
        for p in sorted(near):
            if not breaks(p):
                continue
            for q in sorted(near[p]):
                if _edge(p, q) in seen:
                    continue
                prev, cur = p, q
                seen.add(_edge(prev, cur))
                while not breaks(cur):
                    prev, cur = cur, next(n for n in near[cur] if n != prev)
                    seen.add(_edge(prev, cur))
                wires.append((p, cur, net))
    return wires, sorted(junctions)
