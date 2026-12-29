#!/usr/bin/env python3
"""Closes the few connections the autorouter leaves open: a plain grid search on F.Cu and B.Cu around every
other net's copper. Run with KiCad's Python: python3 finish_routes.py BOARD.kicad_pcb. KiCad's DRC is the judge."""
import heapq
import math
import sys

import pcbnew

STEP, WIDTH, CLEAR, VIA, DRILL, EDGE = 0.05, 0.16, 0.165, 0.6, 0.3, 0.3
LAYERS = (pcbnew.F_Cu, pcbnew.B_Cu)
POURED = {"GND", "VBUS"}  # joined by their planes, not by tracks
board = pcbnew.LoadBoard(sys.argv[1])
box = board.GetBoardEdgesBoundingBox()
X0, Y0 = pcbnew.ToMM(box.GetLeft()), pcbnew.ToMM(box.GetTop())
NX, NY = int(pcbnew.ToMM(box.GetWidth()) / STEP) + 1, int(pcbnew.ToMM(box.GetHeight()) / STEP) + 1
mm = pcbnew.ToMM


def items():
    """(net, layers, kind, geometry, object) for every pad, track and via."""
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            bb = pad.GetBoundingBox()
            layers = [n for n, l in enumerate(LAYERS) if pad.IsOnLayer(l)] or []
            if pad.HasHole():
                layers = [0, 1]
            if layers:
                rect = (mm(bb.GetLeft()) - X0, mm(bb.GetTop()) - Y0, mm(bb.GetRight()) - X0, mm(bb.GetBottom()) - Y0)
                yield pad.GetNetname(), layers, "rect", rect, pad
    for t in board.GetTracks():
        a, b = t.GetStart(), t.GetEnd()
        if t.GetClass() == "PCB_VIA":
            p = (mm(a.x) - X0, mm(a.y) - Y0)
            yield t.GetNetname(), [0, 1], "seg", (p, p, mm(t.GetWidth(pcbnew.F_Cu)) / 2), t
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


def join(net):
    everything = list(items())
    groups = components(net, everything)
    if len(groups) < 2:
        return False
    blocked = [set(), set()]
    no_via = set()
    areas = [z for z in board.Zones() if z.GetIsRuleArea()]
    areas += [z for fp in board.GetFootprints() for z in fp.Zones() if z.GetIsRuleArea()]
    for z in areas:  # no copper where a footprint or the board forbids it
        bb = z.GetBoundingBox()
        rect = (mm(bb.GetLeft()) - X0, mm(bb.GetTop()) - Y0, mm(bb.GetRight()) - X0, mm(bb.GetBottom()) - Y0)
        for layer in range(2):
            if z.IsOnLayer(LAYERS[layer]):
                blocked[layer].update(cells("rect", rect, WIDTH / 2))
        no_via.update(cells("rect", rect, VIA / 2))
    for other, layers, kind, g, obj in everything:
        if other != net:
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
    edge = int(EDGE / STEP)
    queue = [(0.0, s) for s in start]
    heapq.heapify(queue)
    cost, came = {s: 0.0 for s in start}, {}
    while queue:
        c, node = heapq.heappop(queue)
        if node in goal:
            break
        if c > cost[node]:
            continue
        layer, i, j = node
        moves = [((layer, i + di, j + dj), math.hypot(di, dj)) for di in (-1, 0, 1) for dj in (-1, 0, 1) if di or dj]
        if (i, j) not in no_via:
            moves.append(((1 - layer, i, j), 24.0))
        for nxt, w in moves:
            l2, a, b = nxt
            if not (edge <= a < NX - edge and edge <= b < NY - edge) or (a, b) in blocked[l2]:
                continue
            if c + w < cost.get(nxt, 1e18):
                cost[nxt], came[nxt] = c + w, node
                heapq.heappush(queue, (c + w, nxt))
    else:
        print(f"{net}: no path")
        return False
    path = [node]
    while path[-1] in came:
        path.append(came[path[-1]])
    path.reverse()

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
    print(f"{net}: joined, {len(path)} steps")
    return True


board.BuildConnectivity()
for name in sys.argv[2:] or sorted({p.GetNetname() for fp in board.GetFootprints() for p in fp.Pads()} - POURED - {""}):
    for _ in range(4):
        if len(components(name, list(items()))) < 2 or not join(name):
            break
board.Save(sys.argv[1])
