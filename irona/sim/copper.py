"""Which tracks must carry a path's whole current, worked out from the board's copper.

SimCraft reports only the tracks with the most current (ten of them), so a short neck in a long path can be missing
from its list. A track is checked here when removing it would separate the source pad from the load pad: then all
of the current flows through it. A zone counts as one piece of copper, so a track beside a zone is never claimed."""

import math
from typing import Any, Dict, List

from irona.board import point_in_polygon

COPPER_MM = 0.035       # 1 oz
TOUCH_MM = 0.01


def series_tracks(board, source: str, load: str) -> List[Dict[str, Any]]:
    """The tracks every route from pad `source` to pad `load` (REF.PAD) runs through."""
    net, tracks, edges, start, goal = _graph(board, source, load)
    if not tracks or not _reaches(edges, start, goal):  # joined some way not modelled here: claim nothing
        return []
    pads = [p for p in board.pads if p["net_name"] == net]
    return [dict(t, exposed_mm=_exposed(t, pads, tracks)) for i, t in enumerate(tracks)
            if not _reaches(edges, start, goal, without=i)]


def series_vias(board, source: str, load: str) -> List[Dict[str, Any]]:
    """The vias every route from pad `source` to pad `load` runs through: each carries the whole current alone."""
    net, _, edges, start, goal = _graph(board, source, load)
    if net is None or not _reaches(edges, start, goal):
        return []
    found = []
    for i, v in enumerate(v for v in board.vias if v["net_name"] == net):
        _, _, edges, start, goal = _graph(board, source, load, without_via=i)
        if not _reaches(edges, start, goal):
            found.append(v)
    return found


def _graph(board, source: str, load: str, without_via: int = -1):
    """(net, its tracks, one edge per track between joined copper, the source's node, the load's node)."""
    pads = [p for p in board.pads if f"{p['fp_ref']}.{p['num']}" in (source, load)]
    if not pads:
        return None, [], [], None, None
    net = pads[0]["net_name"]
    parent: Dict[Any, Any] = {}

    def find(a):
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def join(a, b):
        parent[find(a)] = find(b)

    tracks = [t for t in board.tracks if t["net_name"] == net]
    points = []  # (layer, x, y, node)
    for n, t in enumerate(tracks):
        for end in ("start", "end"):
            points.append((t["layer"], t[end][0], t[end][1], ("end", n, end)))
    for n, v in enumerate(v for v in board.vias if v["net_name"] == net):
        for layer in v["copper_layers"] if n != without_via else ():
            points.append((layer, v["at"][0], v["at"][1], ("via", n)))
    seen: Dict[Any, Any] = {}
    for layer, x, y, node in points:
        join(node, seen.setdefault((layer, round(x / TOUCH_MM), round(y / TOUCH_MM)), node))
    for n, v in enumerate(v for v in board.vias if v["net_name"] == net):
        for layer, x, y, node in points:  # a track that stops on a via's copper, short of its centre, is joined to it
            if n != without_via and layer in v["copper_layers"] and math.dist((x, y), v["at"]) <= v["size"] / 2:
                join(node, ("via", n))
    for p in board.pads:
        if p["net_name"] != net:
            continue
        node = ("pad", f"{p['fp_ref']}.{p['num']}")
        x0, y0, x1, y1 = p["box"]
        for layer, x, y, other in points:
            if layer in p["copper_layers"] and x0 <= x <= x1 and y0 <= y <= y1:
                join(other, node)
    for n, z in enumerate(z for z in board.zones if z["net_name"] == net):
        for layer, x, y, node in points:
            if layer == z["layer"] and point_in_polygon((x, y), z["polygon"]):
                join(node, ("zone", n))
        for p in board.pads:
            if p["net_name"] == net and z["layer"] in p["copper_layers"] and point_in_polygon(p["at"], z["polygon"]):
                join(("pad", f"{p['fp_ref']}.{p['num']}"), ("zone", n))

    edges = [(find(("end", n, "start")), find(("end", n, "end"))) for n in range(len(tracks))]
    return net, tracks, edges, find(("pad", source)), find(("pad", load))


def _reaches(edges, start, goal, without: int = -1) -> bool:
    near: Dict[Any, List[Any]] = {}
    for i, (a, b) in enumerate(edges):
        if i != without:
            near.setdefault(a, []).append(b)
            near.setdefault(b, []).append(a)
    todo, done = [start], {start}
    while todo:
        node = todo.pop()
        for other in near.get(node, []):
            if other not in done:
                done.add(other)
                todo.append(other)
    return goal in done


def _exposed(track, pads, tracks, step: float = 0.05) -> float:
    """The length of a track that is not buried in a pad or under a wider track: only that part is a neck."""
    (ax, ay), (bx, by) = track["start"], track["end"]
    length = math.hypot(bx - ax, by - ay)
    wider = [t for t in tracks if t["layer"] == track["layer"] and t["width_mm"] > track["width_mm"] + 1e-6]
    count = max(1, math.ceil(length / step))
    free = 0
    for k in range(count):
        x, y = ax + (bx - ax) * (k + 0.5) / count, ay + (by - ay) * (k + 0.5) / count
        free += not (any(track["layer"] in p["copper_layers"] and p["box"][0] <= x <= p["box"][2]
                         and p["box"][1] <= y <= p["box"][3] for p in pads)
                     or any(_distance((x, y), t["start"], t["end"]) <= t["width_mm"] / 2 for t in wider))
    return length * free / count


def _distance(p, a, b) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    f = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ((dx * dx + dy * dy) or 1.0)))
    return math.hypot(p[0] - a[0] - f * dx, p[1] - a[1] - f * dy)


def ipc2221_rise(current_a: float, width_mm: float, outer: bool) -> float:
    """IPC-2221 temperature rise of a long 1 oz track, K."""
    area_mil2 = width_mm * COPPER_MM / 0.0254 ** 2
    return (current_a / ((0.048 if outer else 0.024) * area_mil2 ** 0.725)) ** (1 / 0.44)
