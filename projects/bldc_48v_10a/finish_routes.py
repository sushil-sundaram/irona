#!/usr/bin/env python3
"""Closes the few connections the autorouter leaves open: a plain grid search on F.Cu, B.Cu and, where it must,
In2.Cu (the 48 V plane), around every other net's copper.
Where a connection is walled in, it pulls up the signal tracks in the way and routes those again. Run with KiCad's Python: python3 finish_routes.py BOARD.kicad_pcb. KiCad's DRC is the judge."""
import heapq
import math
import sys

import pcbnew

STEP, WIDTH, CLEAR, VIA, DRILL, EDGE = 0.05, 0.18, 0.205, 0.6, 0.3, 0.3
LAYERS = (pcbnew.F_Cu, pcbnew.B_Cu, pcbnew.In2_Cu)
ALL = [0, 1, 2]  # what a drilled pad or a via is on
PENALTY, ROUNDS = 30.0, 200
POURED = {"GND", "VBUS"}  # joined by their planes, not by tracks
board = pcbnew.LoadBoard(sys.argv[1])
box = board.GetBoardEdgesBoundingBox()
X0, Y0 = pcbnew.ToMM(box.GetLeft()), pcbnew.ToMM(box.GetTop())
NX, NY = int(pcbnew.ToMM(box.GetWidth()) / STEP) + 1, int(pcbnew.ToMM(box.GetHeight()) / STEP) + 1
mm = pcbnew.ToMM


removed = []  # KiCad's Python crashes if a removed track is freed while the board is in use


def remove(obj):
    board.Remove(obj)
    removed.append(obj)


def items():
    """(net, layers, kind, geometry, object) for every pad, track and via."""
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            bb = pad.GetBoundingBox()
            layers = [n for n, l in enumerate(LAYERS) if pad.IsOnLayer(l)] or []
            if pad.HasHole():
                layers = ALL
            if layers:
                rect = (mm(bb.GetLeft()) - X0, mm(bb.GetTop()) - Y0, mm(bb.GetRight()) - X0, mm(bb.GetBottom()) - Y0)
                yield pad.GetNetname(), layers, "rect", rect, pad
    for t in board.GetTracks():
        a, b = t.GetStart(), t.GetEnd()
        if t.GetClass() == "PCB_VIA":
            p = (mm(a.x) - X0, mm(a.y) - Y0)
            yield t.GetNetname(), ALL, "seg", (p, p, mm(t.GetWidth(pcbnew.F_Cu)) / 2), t
        elif t.GetLayer() in LAYERS:
            yield (t.GetNetname(), [LAYERS.index(t.GetLayer())], "seg",
                   ((mm(a.x) - X0, mm(a.y) - Y0), (mm(b.x) - X0, mm(b.y) - Y0), mm(t.GetWidth()) / 2), t)


def distance(kind, g, x, y):
    if kind == "rect":
        return math.hypot(max(g[0] - x, 0, x - g[2]), max(g[1] - y, 0, y - g[3]))
    (ax, ay), (bx, by), half = g
    dx, dy = bx - ax, by - ay
    t = 0 if not dx and not dy else max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(x - ax - t * dx, y - ay - t * dy) - half


def cells(kind, g, grow):
    if kind == "rect":
        x0, y0, x1, y1 = g
    else:
        (ax, ay), (bx, by), half = g
        x0, y0, x1, y1 = min(ax, bx) - half, min(ay, by) - half, max(ax, bx) + half, max(ay, by) + half
    for i in range(max(0, int((x0 - grow) / STEP)), min(NX, int((x1 + grow) / STEP) + 2)):
        for j in range(max(0, int((y0 - grow) / STEP)), min(NY, int((y1 + grow) / STEP) + 2)):
            if distance(kind, g, i * STEP, j * STEP) <= grow:
                yield i, j


def components(net, everything):
    mine = [e for e in everything if e[0] == net]
    parent = list(range(len(mine)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for zone in board.Zones():  # whatever one pour touches is already joined
        if zone.GetIsRuleArea() or zone.GetNetname() != net:
            continue
        for index, layer in enumerate(LAYERS):
            if not zone.IsOnLayer(layer):
                continue
            fill = zone.GetFilledPolysList(layer)
            for island in range(fill.OutlineCount()):
                outline = fill.Outline(island)
                touched = []
                for n, (_, layers, kind, g, _o) in enumerate(mine):
                    if index not in layers:
                        continue
                    points = [((g[0] + g[2]) / 2, (g[1] + g[3]) / 2)] if kind == "rect" else [g[0], g[1]]
                    for x, y in points:
                        if outline.PointInside(pcbnew.VECTOR2I(box.GetLeft() + pcbnew.FromMM(x),
                                                               box.GetTop() + pcbnew.FromMM(y))):
                            touched.append(n)
                for n in touched[1:]:
                    parent[find(n)] = find(touched[0])
    marks = {}
    for n, (_, layers, kind, g, _o) in enumerate(mine):
        if kind == "seg":
            points = [(layer, g[0]) for layer in layers] + [(layer, g[1]) for layer in layers]
            for layer, (x, y) in points:
                for m, (_, ls, k2, g2, _o2) in enumerate(mine):
                    if m != n and layer in ls and distance(k2, g2, x, y) <= 0.02:
                        parent[find(n)] = find(m)
    for n in range(len(mine)):
        marks.setdefault(find(n), []).append(mine[n])
    return list(marks.values())


def search(start, goal, blocked, no_via, margin, soft, soft_via, history):
    """A* from start to goal, first in a window around the two, which is far quicker than the whole board."""
    edge = int(EDGE / STEP)
    lo_i, hi_i, lo_j, hi_j = edge, NX - edge, edge, NY - edge
    gx0, gx1 = min(n[1] for n in goal), max(n[1] for n in goal)
    gy0, gy1 = min(n[2] for n in goal), max(n[2] for n in goal)
    if margin is not None:
        # around the start and the goal cell nearest to it
        _, s, g = min((abs(s[1] - g[1]) + abs(s[2] - g[2]), s, g)
                      for s in list(start)[::max(1, len(start) // 40)] for g in list(goal)[::max(1, len(goal) // 400)])
        m = int(margin / STEP)
        lo_i, hi_i = max(lo_i, min(s[1], g[1]) - m), min(hi_i, max(s[1], g[1]) + m)
        lo_j, hi_j = max(lo_j, min(s[2], g[2]) - m), min(hi_j, max(s[2], g[2]) + m)

    def ahead(i, j):  # never more than the real distance: to the box around the goal
        dx, dy = max(gx0 - i, 0, i - gx1), max(gy0 - j, 0, j - gy1)
        return max(dx, dy) + 0.4142 * min(dx, dy)

    queue = [(ahead(s[1], s[2]), 0.0, s) for s in start]
    heapq.heapify(queue)
    cost, came = {s: 0.0 for s in start}, {}
    while queue:
        _, c, node = heapq.heappop(queue)
        if node in goal:
            return node, came
        if c > cost[node]:
            continue
        layer, i, j = node
        moves = [((layer, i + di, j + dj), 1.4142 if di and dj else 1.0)
                 for di in (-1, 0, 1) for dj in (-1, 0, 1) if di or dj]
        if (i, j) not in no_via:
            via = 24.0 + (PENALTY * 40 * (1 + history.get((i, j), 0)) if (i, j) in soft_via else 0)
            moves += [((other, i, j), via) for other in ALL if other != layer]
        for nxt, w in moves:
            l2, a, b = nxt
            if l2 == 2 and layer == 2:
                w *= 1.5  # leave the plane whole where an outer layer will do
            if not (lo_i <= a < hi_i and lo_j <= b < hi_j) or (a, b) in blocked[l2]:
                continue
            if (a, b) in soft[l2]:
                w += PENALTY * history.get("turn", 1) * (1 + history.get((a, b), 0))
            if c + w < cost.get(nxt, 1e18):
                cost[nxt], came[nxt] = c + w, node
                heapq.heappush(queue, (c + w + ahead(a, b), c + w, nxt))
    return None


def rippable(net, obj):
    return net not in POURED and isinstance(obj, pcbnew.PCB_TRACK) and not obj.IsLocked()


def join(net, history=None):
    """One connection of the net. With a history (rip-up mode) it may cross signal tracks: they are pulled up,
    and the nets they belonged to are returned."""
    everything = list(items())
    groups = components(net, everything)
    if len(groups) < 2:
        return None
    soft = [{} for _ in LAYERS]  # cell -> the tracks and vias that would have to go
    soft_via = {}
    blocked = [set() for _ in LAYERS]
    no_via = set()
    areas = [z for z in board.Zones() if z.GetIsRuleArea()]
    areas += [z for fp in board.GetFootprints() for z in fp.Zones() if z.GetIsRuleArea()]
    for z in areas:  # no copper where a footprint or the board forbids it
        bb = z.GetBoundingBox()
        rect = (mm(bb.GetLeft()) - X0, mm(bb.GetTop()) - Y0, mm(bb.GetRight()) - X0, mm(bb.GetBottom()) - Y0)
        for layer in ALL:
            if z.IsOnLayer(LAYERS[layer]):
                blocked[layer].update(cells("rect", rect, WIDTH / 2))
        no_via.update(cells("rect", rect, VIA / 2))
    for n, (other, layers, kind, g, obj) in enumerate(everything):
        if other != net:
            if history is not None and rippable(other, obj):
                for layer in layers:
                    for cell in cells(kind, g, CLEAR + WIDTH / 2):
                        soft[layer].setdefault(cell, []).append(n)
                for cell in cells(kind, g, CLEAR + VIA / 2):
                    soft_via.setdefault(cell, []).append(n)
                continue
            for layer in layers:
                blocked[layer].update(cells(kind, g, CLEAR + WIDTH / 2))
            no_via.update(cells(kind, g, CLEAR + VIA / 2))
        else:  # no new via on a pad or beside another via of the same net
            no_via.update(cells(kind, g, VIA / 2 + 0.05))

    def inside(group):
        out = set()
        for _, layers, kind, g, _o in group:
            for layer in layers:
                for i, j in cells(kind, g, 0.0):
                    out.add((layer, i, j))
        return out

    groups.sort(key=len)
    start = inside(groups[0])
    goal = set().union(*(inside(g) for g in groups[1:]))
    node = None
    if history is not None:  # first without disturbing anything, near by
        walls = [blocked[layer] | soft[layer].keys() for layer in ALL]
        holes = no_via | soft_via.keys()
        node = next((found for margin in (6.0, 25.0)
                     if (found := search(start, goal, walls, holes, margin, [{} for _ in LAYERS], {}, {}))), None)
    if not node:
        node = next((found for margin in (6.0, 25.0, None)
                     if (found := search(start, goal, blocked, no_via, margin, soft, soft_via, history or {}))), None)
    if not node:
        print(f"{net}: no path", flush=True)
        return None
    node, came = node
    path = [node]
    while path[-1] in came:
        path.append(came[path[-1]])
    path.reverse()
    victims = set()
    for k, (layer, i, j) in enumerate(path):
        hits = list(soft[layer].get((i, j), []))
        if k and path[k - 1][0] != layer:
            hits += soft_via.get((i, j), [])
        if hits:
            victims.update(hits)
            history[(i, j)] = history.get((i, j), 0) + 1
    ripped = {everything[n][0] for n in victims}
    for n in victims:
        remove(everything[n][4])

    def point(n):
        return pcbnew.VECTOR2I(box.GetLeft() + pcbnew.FromMM(n[1] * STEP), box.GetTop() + pcbnew.FromMM(n[2] * STEP))

    def track(a, b):
        t = pcbnew.PCB_TRACK(board)
        t.SetStart(point(a))
        t.SetEnd(point(b))
        t.SetWidth(pcbnew.FromMM(WIDTH))
        t.SetLayer(LAYERS[a[0]])
        t.SetNet(board.FindNet(net))
        board.Add(t)

    last = 0
    for k in range(1, len(path)):
        a, b = path[k - 1], path[k]
        turn = k + 1 < len(path) and (path[k + 1][0] != b[0] or a[0] != b[0] or
                                      (path[k + 1][1] - b[1], path[k + 1][2] - b[2]) != (b[1] - a[1], b[2] - a[2]))
        if a[0] != b[0]:
            via = pcbnew.PCB_VIA(board)
            via.SetPosition(point(a))
            via.SetWidth(pcbnew.FromMM(VIA))
            via.SetDrill(pcbnew.FromMM(DRILL))
            via.SetNet(board.FindNet(net))
            board.Add(via)
            last = k
        elif turn or k == len(path) - 1:
            track(path[last], b)
            last = k
    print(f"{net}: joined, {len(path)} steps" + (f", pulled up {sorted(ripped)}" if ripped else ""), flush=True)
    return ripped


def drop_stubs(net):
    """What is left of a pulled-up track and touches no pad goes too."""
    for group in components(net, list(items())):
        if not any(kind == "rect" for _, _, kind, _, _ in group):
            for _, _, _, _, obj in group:
                if not obj.IsLocked():
                    remove(obj)


def trim(nets):
    """Removes track ends that lead nowhere."""
    for net in nets:
        mine = [e for e in items() if e[0] == net]
        again = True
        while again:
            again = False
            for entry in list(mine):
                _, layers, kind, g, obj = entry
                if not isinstance(obj, pcbnew.PCB_TRACK) or obj.IsLocked():
                    continue
                others = [e for e in mine if e is not entry]
                if obj.GetClass() == "PCB_VIA":
                    loose = len({layer for layer in ALL for _, ls, k, h, _ in others
                                 if layer in ls and distance(k, h, *g[0]) <= g[2]}) < 2
                else:
                    loose = any(not any(layers[0] in ls and distance(k, h, *end) <= 0.02 for _, ls, k, h, _ in others)
                                for end in (g[0], g[1]))
                if loose:
                    remove(obj)
                    mine = others
                    again = True


def open_nets(names):
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())  # a new track may have cut a pour in two
    everything = list(items())
    return [n for n in names if len(components(n, everything)) > 1]


board.BuildConnectivity()
every = sorted({p.GetNetname() for fp in board.GetFootprints() for p in fp.Pads()} - POURED - {""})
names = sys.argv[2:] or every
for name in names:
    for _ in range(4):
        if len(components(name, list(items()))) < 2 or join(name) is None:
            break
board.Save(sys.argv[1])
queue, history, touched = open_nets(every), {}, set()
best = len(queue)
for turn in range(ROUNDS):
    if not queue:
        break
    name = queue.pop(0)
    history["turn"] = 1 + turn / 20  # crossing a track gets dearer, so two nets cannot swap a gap for ever
    ripped = join(name, history)
    if ripped is None:
        continue
    for other in ripped:
        drop_stubs(other)
        if other not in queue:
            queue.append(other)
    touched |= ripped | {name}
    if len(components(name, list(items()))) > 1 and name not in queue:
        queue.append(name)
    left = open_nets(every)
    if len(left) < best:  # keep the best board seen, trimmed at the end
        best = len(left)
        board.Save(sys.argv[1])
        print(f"saved with {best} open: {left}", flush=True)
    if not best:
        break
board = pcbnew.LoadBoard(sys.argv[1])
trim(touched)
if len(open_nets(every)) <= best:  # keep the untidy tracks rather than lose a connection
    board.Save(sys.argv[1])
board = pcbnew.LoadBoard(sys.argv[1])
print("left open:", open_nets(every), flush=True)
