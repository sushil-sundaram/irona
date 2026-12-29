"""Is there a path of copper at least so wide between two pads on one layer? For pours, where no track says how wide.

The net's copper on the layer (filled zones, tracks, pads, vias) is rasterised, and a path must keep half the width
clear on both sides. A neck next to a pad that is shorter than half the width (thermal spokes) is allowed, the same
allowance the track check gives to stubs. Parallel
paths are not added up, so two narrow halves do not count as one wide path."""

import math
from typing import Any, Dict, List, Optional, Union

End = Union[str, Dict[str, Any]]  # a pad as REF.PAD, or any box with net_name and copper_layers (a via array)

MAX_CELLS = 1_000_000


def via_groups(vias) -> List[List[Dict[str, Any]]]:
    """Vias close enough to share a current: each within three of its diameters of another in the group."""
    groups: List[List[Dict[str, Any]]] = []
    for v in vias:
        near = [g for g in groups
                if any(math.dist(v["at"], o["at"]) <= 3 * max(v.get("size", 0.6), o.get("size", 0.6)) for o in g)]
        groups = [g for g in groups if g not in near] + [[v] + [o for g in near for o in g]]
    return groups


def wide_path(board, source: End, load: End, width_mm: float, layer: str) -> Optional[bool]:
    """None when this cannot be judged: an end is not on `layer`, or the net has no filled zone there."""
    def shapes(end):  # a footprint may split one pad number into several pieces of copper
        if isinstance(end, dict):
            return [end]
        return [p for p in board.pads if f"{p['fp_ref']}.{p['num']}" == end]

    ends = [[p for p in shapes(end) if layer in p["copper_layers"]] for end in (source, load)]
    if not all(ends):
        return None
    net = ends[0][0]["net_name"]
    zones = [z for z in board.zones if z["net_name"] == net and z["layer"] == layer and z["filled"]]
    if not zones:
        return None
    tracks = [t for t in board.tracks if t["net_name"] == net and t["layer"] == layer]
    net_pads = [p for p in board.pads if p["net_name"] == net and layer in p["copper_layers"]]
    vias = [v for v in board.vias if v["net_name"] == net and layer in v["copper_layers"]]

    xs = [x for z in zones for x, _ in z["polygon"]] + [x for end in ends for p in end for x in p["box"][0::2]]
    ys = [y for z in zones for _, y in z["polygon"]] + [y for end in ends for p in end for y in p["box"][1::2]]
    left, top = min(xs) - 0.5, min(ys) - 0.5
    w_mm, h_mm = max(xs) + 0.5 - left, max(ys) + 0.5 - top
    step = max(min(width_mm / 20, 0.2), 0.05, math.sqrt(w_mm * h_mm / MAX_CELLS))
    w, h = int(w_mm / step) + 1, int(h_mm / step) + 1
    copper = bytearray(w * h)

    def span(x0, x1, origin, size):  # cells whose centre lies in [x0, x1]
        return range(max(0, math.ceil((x0 - origin) / step - 0.5)),
                     min(size, math.floor((x1 - origin) / step - 0.5) + 1))

    def fill_row(j, x0, x1):
        r = span(x0, x1, left, w)
        if len(r):
            copper[j * w + r.start:j * w + r.stop] = b"\1" * len(r)

    for z in zones:  # even-odd scanlines: KiCad cuts holes into its filled outlines with slits
        poly = z["polygon"]
        for j in span(z["box"][1], z["box"][3], top, h):
            y = top + (j + 0.5) * step
            cross = sorted(a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
                           for a, b in zip(poly, poly[1:] + poly[:1]) if (a[1] > y) != (b[1] > y))
            for x0, x1 in zip(cross[::2], cross[1::2]):
                fill_row(j, x0, x1)
    for p in net_pads:
        for j in span(p["box"][1], p["box"][3], top, h):
            fill_row(j, p["box"][0], p["box"][2])
    round_shapes = [(t["start"], t["end"], t["width_mm"] / 2) for t in tracks]
    round_shapes += [(v["at"], v["at"], v.get("size", 0.6) / 2) for v in vias]
    for a, b, r in round_shapes:
        dx, dy = b[0] - a[0], b[1] - a[1]
        for j in span(min(a[1], b[1]) - r, max(a[1], b[1]) + r, top, h):
            y = top + (j + 0.5) * step
            for i in span(min(a[0], b[0]) - r, max(a[0], b[0]) + r, left, w):
                x = left + (i + 0.5) * step
                f = max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / ((dx * dx + dy * dy) or 1.0)))
                if math.hypot(x - a[0] - f * dx, y - a[1] - f * dy) <= r:
                    copper[j * w + i] = 1

    clear = _distance_to_bare(copper, w, h)
    core = width_mm / 2 / step
    reach = width_mm  # half the width to get clear of the pad's neck, plus that neck's own length

    def near(pad):  # core cells joined to the pad by copper that stays within `reach` of it
        x0, y0, x1, y1 = pad["box"]
        start = [j * w + i for j in span(y0, y1, top, h) for i in span(x0, x1, left, w)]

        def close(c):
            x, y = left + (c % w + 0.5) * step, top + (c // w + 0.5) * step
            return math.hypot(max(x0 - x, 0, x - x1), max(y0 - y, 0, y - y1)) <= reach

        return [c for c in _flood(start, w, h, lambda c: copper[c] and close(c)) if clear[c] >= core]

    goal = {c for p in ends[1] for c in near(p)}
    reached = _flood([c for p in ends[0] for c in near(p)], w, h, lambda c: clear[c] >= core)
    return not goal.isdisjoint(reached)


def _flood(start, w, h, allowed):
    done = set(start)
    todo = list(done)
    while todo:
        c = todo.pop()
        i = c % w
        for n in (c - 1 if i else -1, c + 1 if i < w - 1 else -1, c - w, c + w):
            if 0 <= n < w * h and n not in done and allowed(n):
                done.add(n)
                todo.append(n)
    return done


def _distance_to_bare(copper, w, h):
    """Distance in cells from each cell to the nearest bare one (two-pass chamfer)."""
    far, diag = float(w + h), math.sqrt(2)
    d = [far if c else 0.0 for c in copper]
    for rows, cols, back in ((range(h), range(w), -1), (range(h - 1, -1, -1), range(w - 1, -1, -1), 1)):
        for j in rows:
            for i in cols:
                c = j * w + i
                if not d[c]:
                    continue
                best = d[c]
                if 0 <= i + back < w:
                    best = min(best, d[c + back] + 1)
                else:
                    best = 1.0
                if 0 <= j + back < h:
                    o = c + back * w
                    best = min(best, d[o] + 1)
                    if i:
                        best = min(best, d[o - 1] + diag)
                    if i < w - 1:
                        best = min(best, d[o + 1] + diag)
                else:
                    best = 1.0
                d[c] = best
    return d
