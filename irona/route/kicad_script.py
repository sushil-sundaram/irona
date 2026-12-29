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


def run(spec):
    board = pcbnew.LoadBoard(spec["board"])
    remove, nets = spec.get("remove"), set(spec.get("remove_nets", []))
    for item in list(board.GetTracks()):
        if remove == "all" or (not item.IsLocked() and (remove == "unlocked" or item.GetNetname() in nets)):
            board.RemoveNative(item)  # Remove() hands the item to Python, whose cleanup can segfault
    if spec.get("ses") and not pcbnew.ImportSpecctraSES(board, spec["ses"]):
        raise SystemExit("KiCad could not import the Freerouting session file")

    add_copper(board, spec)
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
    if spec.get("dsn") and not pcbnew.ExportSpecctraDSN(pcbnew.LoadBoard(spec["out"]), spec["dsn"]):
        raise SystemExit("KiCad could not export the board for Freerouting")


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as f:
        run(json.load(f))
