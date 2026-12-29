"""The way through a board's tracks from one pad to another."""

import heapq
import math
from typing import Any, Dict, List, Optional, Tuple

from irona.sim import copper, pour

COPPER_OHM_MM = 1.72e-5


def path_ohms(board, source: str, load: str, by_length: bool = False) -> Optional[float]:
    """Resistance of the easiest way through the tracks from pad `source` to pad `load` (REF.PAD), 1 oz copper.
    Pours and parallel routes are ignored, so the real resistance is no higher. None when the tracks do not join.
    With `by_length`, the length in mm of the shortest way instead."""
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    if source not in pads or load not in pads:
        return None
    net = pads[source]["net_name"]
    tracks = [t for t in board.tracks if t["net_name"] == net]
    links: Dict[Any, List[Tuple[float, Any]]] = {}

    def join(a, b, ohms: float = 0.0) -> None:
        links.setdefault(a, []).append((ohms, b))
        links.setdefault(b, []).append((ohms, a))

    def point(layer, xy):
        return layer, round(xy[0], 3), round(xy[1], 3)

    ends = [point(t["layer"], t[e]) for t in tracks for e in ("start", "end")]
    reach: Dict[Any, float] = {}  # half the widest track ending there: copper that overlaps a pad joins it
    for t in tracks:
        for e in ("start", "end"):
            key = point(t["layer"], t[e])
            reach[key] = max(reach.get(key, 0.0), t["width_mm"] / 2)
    for via in (v for v in board.vias if v["net_name"] == net):
        hole = ("via", via["at"])
        for layer in via["copper_layers"]:
            join(hole, point(layer, via["at"]))
            ends.append(point(layer, via["at"]))
    for via in (v for v in board.vias if v["net_name"] == net):  # an end anywhere on a via's copper joins it
        for end in set(ends):
            if end[0] in via["copper_layers"] and math.dist(end[1:], via["at"]) <= via["size"] / 2:
                join(("via", via["at"]), end)
    loose = sorted(reach)
    for i, a in enumerate(loose):  # as do two ends whose copper overlaps
        for b in loose[i + 1:]:
            if a[0] == b[0] and math.dist(a[1:], b[1:]) <= min(reach[a], reach[b]):
                join(a, b)
    for t in tracks:  # a track may be joined part way along, so cut it at every end that lies on it
        (ax, ay), (bx, by) = t["start"], t["end"]
        length = math.dist(t["start"], t["end"])
        cuts = [(0.0, point(t["layer"], t["start"])), (length, point(t["layer"], t["end"]))]
        for end in ends:
            layer, x, y = end
            along = ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / (length or 1.0)
            if layer == t["layer"] and 0 < along < length \
                    and abs((x - ax) * (by - ay) - (y - ay) * (bx - ax)) / length <= t["width_mm"] / 2:
                cuts.append((along, end))
        for name, pad in pads.items():  # a track may also run across a pad without ending in it
            if pad["net_name"] == net and t["layer"] in pad["copper_layers"]:
                x0, y0, x1, y1 = pad["box"]
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                f = max(0.0, min(1.0, ((cx - ax) * (bx - ax) + (cy - ay) * (by - ay)) / (length * length or 1.0)))
                x, y, r = ax + f * (bx - ax), ay + f * (by - ay), t["width_mm"] / 2
                if x0 - r <= x <= x1 + r and y0 - r <= y <= y1 + r:
                    node = point(t["layer"], (x, y))
                    cuts.append((f * length, node))
                    join(("pad", name), node)
        cuts.sort(key=lambda c: c[0])
        for (d0, a), (d1, b) in zip(cuts, cuts[1:]):
            join(a, b, d1 - d0 if by_length else COPPER_OHM_MM * (d1 - d0) / (t["width_mm"] * copper.COPPER_MM))
    for name, pad in pads.items():
        if pad["net_name"] == net:
            x0, y0, x1, y1 = pad["box"]
            for end in ends:
                r = reach.get(end, 0.0)
                if end[0] in pad["copper_layers"] and x0 - r <= end[1] <= x1 + r and y0 - r <= end[2] <= y1 + r:
                    join(("pad", name), end)

    best = {("pad", source): 0.0}
    queue = [(0.0, 0, ("pad", source))]
    count = 0
    while queue:
        ohms, _, node = heapq.heappop(queue)
        if node == ("pad", load):
            return ohms
        if ohms > best[node]:
            continue
        for step, other in links.get(node, []):
            if ohms + step < best.get(other, math.inf):
                best[other] = ohms + step
                count += 1
                heapq.heappush(queue, (ohms + step, count, other))
    return None


def poured_ohms(board, source: str, load: str, width_mm: float) -> Optional[float]:
    """A figure for a path a pour carries, where no track says: copper `width_mm` wide (the pour is at least that)
    over the horizontal plus vertical distance between the pads. None when no such pour joins them on one layer."""
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    net = pads[source]["net_name"]
    layers = dict.fromkeys(z["layer"] for z in board.zones if z["net_name"] == net)
    if not any(pour.wide_path(board, source, load, width_mm, layer) for layer in layers):
        return None
    a, b = pads[source]["at"], pads[load]["at"]
    return COPPER_OHM_MM * (abs(a[0] - b[0]) + abs(a[1] - b[1])) / (width_mm * copper.COPPER_MM)
