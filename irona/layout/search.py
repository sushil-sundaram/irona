"""
Layout search, the geometry half: many different legal placements of one board, each improved by simulated
annealing against a cheap estimate of how good it will be once routed. Nothing here needs KiCad or a router.

The estimate is in millimetres: weighted length of the shortest tree joining each net's pads, the distance from
each power-loop pad to the chip it serves, and a charge for every pair of nets whose trees cross.
"""

import math
import random
from typing import Dict, List, Optional, Set, Tuple

from irona.layout import place

Positions = Dict[str, place.Position]
LOOP_WEIGHT, CAP_WEIGHT, CRITICAL_WEIGHT, CROSSING_MM = 4.0, 3.0, 3.0, 2.0
# Limits a step-down supply's layout must meet, mm. Placements are charged heavily for every mm beyond them.
SWITCH_PADS_MM, LOOP_MM, OUTPUT_CAP_MM, OVER_WEIGHT = 9.0, 22.0, 8.0, 25.0
BULK_F = 4.7e-6  # a capacitor this large on an inductor's output is the supply's output capacitor


def pads_by_net(items: List[place.Item], positions: Positions) -> Dict[str, List[Tuple[str, str, float, float]]]:
    nets: Dict[str, List[Tuple[str, str, float, float]]] = {}
    for item in items:
        for number, net in item.nets.items():
            if number in item.pads and item.ref in positions:
                x, y = place.pad_at(item, positions[item.ref], number)
                nets.setdefault(net, []).append((item.ref, number, x, y))
    return nets


def tree(points: List[Tuple[float, float]]) -> List[Tuple[Tuple[float, float], Tuple[float, float]]]:
    """A minimum spanning tree (Prim), as segments."""
    if len(points) < 2:
        return []
    best = {p: (math.dist(points[0], p), points[0]) for p in points[1:]}
    edges = []
    while best:
        p = min(best, key=lambda k: best[k][0])
        _, parent = best.pop(p)
        edges.append((parent, p))
        for q in best:
            d = math.dist(p, q)
            if d < best[q][0]:
                best[q] = (d, p)
    return edges


def switching(items: List[place.Item]) -> Set[str]:
    """Nets that join an inductor to a chip and have no capacitor to ground: a converter's switch nodes. (The
    converter's output also reaches chips, the ones it powers, but it has capacitors to ground.)"""
    inductors = {n for i in items if i.ref.startswith("L") for n in i.nets.values()}
    held = {n for i in items if i.ref.startswith("C") and any(place._GROUND.search(g) for g in i.nets.values())
            for n in i.nets.values()}
    chips = {n for i in items if i.ref.startswith("U") and len(i.pads) > 2 for n in i.nets.values()}
    return (inductors & chips) - held


def loop_length(items: List[place.Item], positions: Positions, hot_loop: List[str]) -> float:
    """Sum, over the pads of the power-loop parts, of the distance to the nearest pad on the same net of the chip:
    the part with more than two pads. The first part listed (the smallest capacitor) counts twice."""
    by_ref = {i.ref: i for i in items}
    hubs = [i for i in items if len(i.pads) > 2 and i.ref in positions]
    switch = switching(items)
    # where there is a converter chip, the loop is measured to it and to nothing else that shares a supply
    hubs = [h for h in hubs if switch & set(h.nets.values())] or hubs
    total = 0.0
    for rank, ref in enumerate(hot_loop):
        item = by_ref.get(ref)
        if item is None or ref not in positions:
            continue
        for number, net in item.nets.items():
            if number not in item.pads:
                continue
            here = place.pad_at(item, positions[ref], number)
            near = [math.dist(here, place.pad_at(h, positions[h.ref], n))
                    for h in hubs if h.ref != ref for n, v in h.nets.items() if v == net and n in h.pads]
            if near:
                total += min(near) * (2 if rank == 0 else 1)
    return total


def cap_length(items: List[place.Item], positions: Positions, hot_loop: List[str]) -> float:
    """How far the capacitors outside the power loop sit from what they serve: the chip pin on their net (one pin per
    capacitor while there are enough, smallest capacitor first), else the inductor's pad (an output capacitor)."""
    placed = [i for i in items if i.ref in positions]
    caps = sorted((i for i in placed if i.ref.startswith("C") and len(i.pads) == 2 and i.ref not in hot_loop),
                  key=lambda i: (place._capacitance(i.value), i.ref))
    used: Set[Tuple[str, str]] = set()
    total = 0.0
    for cap in caps:
        for number, net in cap.nets.items():
            if number not in cap.pads or place._GROUND.search(net):
                continue
            on_net = [(h, n) for h in placed for n, v in h.nets.items() if v == net and n in h.pads and h is not cap]
            coil = [(h, n) for h, n in on_net if h.ref.startswith("L")]
            chips = [(h, n) for h, n in on_net if h.ref.startswith("U") and len(h.pads) > 2]
            targets = coil if coil and place._capacitance(cap.value) >= BULK_F else chips or coil
            if not targets:
                continue
            here = place.pad_at(cap, positions[cap.ref], number)
            free = [(h, n) for h, n in targets if (h.ref, n) not in used] or targets
            gap, key = min((math.dist(here, place.pad_at(h, positions[h.ref], n)), (h.ref, n)) for h, n in free)
            used.add(key)
            total += gap
    return total


def over_limits(items: List[place.Item], positions: Positions, hot_loop: List[str]) -> float:
    """How many mm a placement is beyond the converter limits, all told; 0 for a board with no converter."""
    switch = switching(items)
    if not switch:
        return 0.0
    pads = pads_by_net(items, positions)
    over = sum(max(0.0, sum(math.dist(a, b) for a, b in tree([(x, y) for _, _, x, y in pads[net]]))
                   - SWITCH_PADS_MM) for net in switch if net in pads)
    over += max(0.0, loop_length(items, positions, hot_loop) - LOOP_MM)
    by_ref = {i.ref: i for i in items}
    for item in items:
        if not (item.ref.startswith("C") and item.ref in positions and place._capacitance(item.value) >= BULK_F):
            continue
        for number, net in item.nets.items():
            coil = [(ref, n) for ref, n, _, _ in pads.get(net, []) if ref.startswith("L")]
            if coil and number in item.pads and not place._GROUND.search(net):
                here = place.pad_at(item, positions[item.ref], number)
                gap = min(math.dist(here, place.pad_at(by_ref[r], positions[r], n)) for r, n in coil)
                over += max(0.0, gap - OUTPUT_CAP_MM)
    return over


def _crossing(a, b, c, d) -> bool:
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def estimate(items: List[place.Item], positions: Positions, hot_loop: List[str], zone_nets: Set[str],
             weights: Dict[str, float]) -> float:
    """Lower is better. Nets with a copper zone need only a via to it, so their length is not counted."""
    total, edges = 0.0, []
    for net, pads in pads_by_net(items, positions).items():
        if net in zone_nets:
            continue
        links = tree([(x, y) for _, _, x, y in pads])
        total += weights.get(net, 1.0) * sum(math.dist(a, b) for a, b in links)
        edges += [(net, a, b) for a, b in links]
    crossings = sum(1 for i, (n, a, b) in enumerate(edges) for m, c, d in edges[i + 1:]
                    if n != m and _crossing(a, b, c, d))
    return (total + LOOP_WEIGHT * loop_length(items, positions, hot_loop)
            + CAP_WEIGHT * cap_length(items, positions, hot_loop) + CROSSING_MM * crossings
            + OVER_WEIGHT * over_limits(items, positions, hot_loop))


class Space:
    """Which positions are allowed: inside the outline, clear of keep-outs, holes and the other parts."""

    def __init__(self, items: List[place.Item], area: place.Box, obstacles: List[place.Box], edges: list,
                 halo_mm: Dict[str, float], edge_side: Dict[str, str], fixed: Positions, spacing: float = 0.0,
                 apart: Optional[place.Apart] = None):
        self.items = {i.ref: i for i in items}
        self.area, self.fixed, self.sides = area, fixed, edge_side
        halo = {r: max(halo_mm.get(r, 0.0), spacing) for r in self.items}
        self.board = place._Board(area, list(obstacles), self.items, halo, edges, apart)
        self.base = list(self.board.taken)

    def box(self, ref: str, position: place.Position) -> place.Box:
        h = self.board.halo.get(ref, 0.0)
        x0, y0, x1, y1 = place.box_at(self.items[ref], position)
        return x0 - h, y0 - h, x1 + h, y1 + h

    def fits(self, ref: str, position: place.Position, positions: Positions) -> bool:
        self.board.taken = self.base + [self.box(r, p) for r, p in positions.items() if r != ref]
        self.board.blocker = 0
        if self.board.apart:
            self.board.copper = {r: place.copper_at(self.items[r], p) for r, p in positions.items() if r != ref}
        return self.board.legal(self.items[ref], position)

    def on_edge(self, ref: str, position: place.Position) -> place.Position:
        """An edge part stays against its edge: only the coordinate along it is free."""
        side = self.sides.get(ref)
        if not side:
            return position
        x, y, rotation = position
        x0, y0, x1, y1 = place.box_at(self.items[ref], (0, 0, rotation))
        ax0, ay0, ax1, ay1 = self.area
        if side == "left":
            x = ax0 + place.INSIDE - x0 + 1e-6
        elif side == "right":
            x = ax1 - place.INSIDE - x1 - 1e-6
        elif side == "top":
            y = ay0 + place.INSIDE - y0 + 1e-6
        else:
            y = ay1 - place.INSIDE - y1 - 1e-6
        return x, y, rotation

    def scatter(self, start: Positions, rng: random.Random) -> Optional[Positions]:
        """Every movable part somewhere random, biggest first; None when they cannot all be fitted."""
        done = {r: p for r, p in self.fixed.items() if r in self.items}
        ax0, ay0, ax1, ay1 = self.area
        def area(ref: str) -> float:
            x0, y0, x1, y1 = self.items[ref].box
            return (x1 - x0) * (y1 - y0)

        order = sorted((r for r in start if r not in done), key=lambda r: (r not in self.sides, -area(r), r))
        for ref in order:
            for _ in range(400):
                rotation = start[ref][2] if ref in self.sides else rng.choice((0, 90, 180, 270))
                position = self.on_edge(ref, (rng.uniform(ax0, ax1), rng.uniform(ay0, ay1), rotation))
                if self.fits(ref, position, done):
                    done[ref] = position
                    break
            else:
                return None
        return done


def anneal(space: Space, start: Positions, cost, rng: random.Random, steps: int = 6000,
           hot: float = 20.0, cold: float = 0.05) -> Tuple[float, Positions]:
    """Moves, turns and swaps one part at a time, accepting worse layouts less and less often."""
    now = dict(start)
    value = cost(now)
    best, best_positions = value, dict(now)
    movable = [r for r in now if r not in space.fixed]
    if not movable:
        return best, best_positions
    for k in range(steps):
        heat = hot * (cold / hot) ** (k / max(1, steps - 1))
        ref = rng.choice(movable)
        x, y, rotation = now[ref]
        trial = dict(now)
        kind = rng.random()
        if kind < 0.65:
            reach = 0.3 + 8.0 * (1 - k / steps)
            trial[ref] = space.on_edge(ref, (x + rng.gauss(0, reach), y + rng.gauss(0, reach), rotation))
        elif kind < 0.85 and ref not in space.sides:
            trial[ref] = (x, y, (rotation + rng.choice((90, 180, 270))) % 360)
        else:
            other = rng.choice(movable)
            if other == ref or ref in space.sides or other in space.sides:
                continue
            trial[ref], trial[other] = (now[other][0], now[other][1], rotation), (x, y, now[other][2])
        changed = [r for r in trial if trial[r] != now[r]]
        if not changed or not all(space.fits(r, trial[r], trial) for r in changed):
            continue
        new = cost(trial)
        if new < value or rng.random() < math.exp((value - new) / heat):
            now, value = trial, new
            if value < best:
                best, best_positions = value, dict(now)
    return best, best_positions


def difference(a: Positions, b: Positions) -> float:
    """Mean distance a part moved between two layouts, mm; a turned part counts as moved by at least 1 mm."""
    shared = [r for r in a if r in b]
    return sum(max(math.dist(a[r][:2], b[r][:2]), 1.0 if a[r][2] != b[r][2] else 0.0)
               for r in shared) / max(1, len(shared))


def pick(found: List[Tuple[float, Positions]], count: int, apart: float = 1.0) -> List[Tuple[float, Positions]]:
    """The best `count` layouts that differ from each other by `apart` mm or more on average."""
    chosen: List[Tuple[float, Positions]] = []
    for value, positions in sorted(found, key=lambda f: f[0]):
        if all(difference(positions, p) >= apart for _, p in chosen):
            chosen.append((value, positions))
            if len(chosen) == count:
                break
    return chosen


def worth_routing(items: List[place.Item], found: List[Tuple[float, Positions]], hot_loop: List[str],
                  count: int) -> List[Tuple[float, Positions]]:
    """The placements to route. One that is beyond the converter limits fails them however it is routed, so those
    are left out whenever any placement meets them."""
    met = [f for f in found if over_limits(items, f[1], hot_loop) <= 0.05]
    return pick(met or found, count)
