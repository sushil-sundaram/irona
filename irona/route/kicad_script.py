"""Runs inside KiCad's Python (`python3 kicad_script.py spec.json`): changes the copper of a scratch board copy."""

import json
import sys

import pcbnew

mm = pcbnew.FromMM


def point(xy):
    return pcbnew.VECTOR2I(mm(xy[0]), mm(xy[1]))


def net(board, name):
    found = board.FindNet(name)
    if found is None:
        raise SystemExit(f"the board has no net named {name}")
    return found


def add_copper(board, spec):
    for t in spec.get("tracks", []):
        track = pcbnew.PCB_TRACK(board)
        track.SetStart(point(t["start"]))
        track.SetEnd(point(t["end"]))
        track.SetWidth(mm(t["width"]))
        track.SetLayer(board.GetLayerID(t["layer"]))
        track.SetNet(net(board, t["net"]))
        track.SetLocked(spec.get("lock", False))
        board.Add(track)
    for v in spec.get("vias", []):
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(point(v["at"]))
        top, bottom = (board.GetLayerID(name) for name in v["layers"])
        if {v["layers"][0], v["layers"][1]} != {"F.Cu", "B.Cu"}:
            outer = set(v["layers"]) & {"F.Cu", "B.Cu"}  # KiCad 10 splits what KiCad 9 called blind/buried
            via.SetViaType(getattr(pcbnew, "VIATYPE_BLIND" if outer else "VIATYPE_BURIED",
                                   getattr(pcbnew, "VIATYPE_BLIND_BURIED", None)))
        via.SetLayerPair(top, bottom)
        via.SetWidth(mm(v["size"]))
        via.SetDrill(mm(v["drill"]))
        via.SetNet(net(board, v["net"]))
        via.SetLocked(spec.get("lock", False))
        board.Add(via)


def add_pours(board, pours):
    """Replaces Irona's earlier pours. A higher priority than the board's planes; pads join solid to carry current."""
    for zone in list(board.Zones()):
        if zone.GetZoneName().startswith("irona-pour "):
            board.RemoveNative(zone)
    top = max([z.GetAssignedPriority() for z in board.Zones()], default=0)
    for i, p in enumerate(pours):
        zone = pcbnew.ZONE(board)
        outline = zone.Outline()
        outline.NewOutline()
        for x, y in p["polygon"]:
            outline.Append(mm(x), mm(y))
        zone.SetLayer(board.GetLayerID(p["layer"]))
        zone.SetNet(net(board, p["net"]))
        zone.SetZoneName(p["name"])
        zone.SetAssignedPriority(top + 1 + i)
        zone.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
        zone.SetLocalClearance(0)  # the net class rule then applies
        board.Add(zone)


def split_points(start, end, points, within=1000):
    """The `points` lying on the segment from `start` to `end` but at neither end, in order along it (all in nm)."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = (dx * dx + dy * dy) ** 0.5
    found = {}
    for x, y in points:
        along = ((x - start[0]) * dx + (y - start[1]) * dy) / length if length else 0
        across = abs((x - start[0]) * dy - (y - start[1]) * dx) / length if length else 0
        if within < along < length - within and across <= within:
            found[along] = (x, y)
    return [found[k] for k in sorted(found)]


def split_junctions(board):
    """Cuts each track where another of its net ends on its middle, which KiCad reports as an unconnected end."""
    tracks = [t for t in board.GetTracks() if t.GetClass() == "PCB_TRACK"]
    ends = {}
    for t in tracks:
        for p in (t.GetStart(), t.GetEnd()):
            ends.setdefault((t.GetNetname(), t.GetLayer()), []).append((p.x, p.y))
    for t in tracks:
        start, end = t.GetStart(), t.GetEnd()
        cuts = split_points((start.x, start.y), (end.x, end.y), ends[t.GetNetname(), t.GetLayer()])
        if not cuts:
            continue
        last = pcbnew.VECTOR2I(*cuts[0])
        rest = cuts[1:] + [(end.x, end.y)]
        for x, y in rest:
            piece = pcbnew.PCB_TRACK(board)
            piece.SetStart(last)
            last = pcbnew.VECTOR2I(x, y)
            piece.SetEnd(last)
            piece.SetWidth(t.GetWidth())
            piece.SetLayer(t.GetLayer())
            piece.SetNet(t.GetNet())
            piece.SetLocked(t.IsLocked())
            board.Add(piece)
        t.SetEnd(pcbnew.VECTOR2I(*cuts[0]))


def nets_cut_off(area, layers, planes):
    """The nets that a via inside a no-pour area could not join to any of their planes. `area` is its box, `layers`
    the layers it keeps copper off, and `planes` the board's zones as (net, layers, box)."""
    x0, y0, x1, y1 = area
    left = {}  # net with a plane here -> whether one of its planes survives the area
    for name, plane_layers, (a0, b0, a1, b1) in planes:
        if a0 < x1 and x0 < a1 and b0 < y1 and y0 < b1:
            left[name] = left.get(name, False) or bool(plane_layers - layers)
    return {name for name, survives in left.items() if not survives}


def bar_vias(board):
    """Forbids vias, for the router only, in no-pour areas where they would not reach their plane: Freerouting is not
    told where zones may not fill. Signal vias are kept out of those areas too."""
    def box(zone):
        r = zone.GetBoundingBox()
        return r.GetLeft(), r.GetTop(), r.GetRight(), r.GetBottom()

    def layers(zone):
        return set(zone.GetLayerSet().Seq())

    zones = list(board.Zones())
    planes = [(z.GetNetname(), layers(z), box(z)) for z in zones if not z.GetIsRuleArea() and z.GetNetname()]
    for z in zones:
        if z.GetIsRuleArea() and z.GetDoNotAllowZoneFills() and nets_cut_off(box(z), layers(z), planes):
            z.SetDoNotAllowVias(True)


def run(spec):
    board = pcbnew.LoadBoard(spec["board"])
    remove, nets = spec.get("remove"), set(spec.get("remove_nets", []))
    for item in list(board.GetTracks()):
        if remove == "all" or (not item.IsLocked() and (remove == "unlocked" or item.GetNetname() in nets)):
            board.RemoveNative(item)  # Remove() hands the item to Python, whose cleanup can segfault
    if spec.get("ses") and not pcbnew.ImportSpecctraSES(board, spec["ses"]):
        raise SystemExit("KiCad could not import the Freerouting session file")

    add_copper(board, spec)
    if spec.get("split_junctions"):
        split_junctions(board)
    if "pours" in spec:
        add_pours(board, spec["pours"])
    solid = {tuple(p) for p in spec.get("solid_pads", [])}
    for footprint in board.GetFootprints() if solid else []:
        for pad in footprint.Pads():
            if (footprint.GetReference(), pad.GetNumber()) in solid:
                pad.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
    if len(board.Zones()):
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    pcbnew.SaveBoard(spec["out"], board)
    if spec.get("dsn"):
        router_view = pcbnew.LoadBoard(spec["out"])  # changed in memory only, never saved
        bar_vias(router_view)
        if not pcbnew.ExportSpecctraDSN(router_view, spec["dsn"]):
            raise SystemExit("KiCad could not export the board for Freerouting")


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as f:
        run(json.load(f))
