"""Runs inside KiCad's Python (`python3 kicad_script.py spec.json`): the only part of Irona that writes boards.
The geometry is already decided; this creates or moves what the spec says and fills the zones."""

import json
import sys

import pcbnew

mm = pcbnew.FromMM


def point(x, y):
    return pcbnew.VECTOR2I(mm(x), mm(y))


def fill(board):
    if len(board.Zones()):
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())


def area_zone(board, rect):
    zone = pcbnew.ZONE(board)
    outline = zone.Outline()
    outline.NewOutline()
    x0, y0, x1, y1 = rect
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        outline.Append(mm(x), mm(y))
    return zone


def outline(board, rect):
    x0, y0, x1, y1 = rect
    for start, end in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
        line = pcbnew.PCB_SHAPE(board)
        line.SetShape(pcbnew.SHAPE_T_SEGMENT)
        line.SetStart(point(*start))
        line.SetEnd(point(*end))
        line.SetLayer(pcbnew.Edge_Cuts)
        line.SetWidth(mm(0.1))
        board.Add(line)


def init(spec):
    board = pcbnew.CreateEmptyBoard()
    board.SetCopperLayerCount(spec["layers"])
    board.GetDesignSettings().SetBoardThickness(mm(spec["thickness"]))

    nets = {}
    for name in spec["nets"]:
        nets[name] = pcbnew.NETINFO_ITEM(board, name)
        board.Add(nets[name])

    for part in spec["parts"]:
        fp = pcbnew.FootprintLoad(part["library"], part["name"])
        if fp is None:
            raise SystemExit(f"KiCad could not load footprint {part['nick']}:{part['name']}")
        fp.SetFPID(pcbnew.LIB_ID(part["nick"], part["name"]))
        fp.SetReference(part["ref"])
        fp.SetValue(part["value"])
        fp.SetPosition(point(*part["at"]))
        if part.get("board_only"):  # mounting holes: not in the schematic, nothing to buy or place
            fp.SetAttributes(fp.GetAttributes() | pcbnew.FP_BOARD_ONLY | pcbnew.FP_EXCLUDE_FROM_BOM
                             | pcbnew.FP_EXCLUDE_FROM_POS_FILES)
        board.Add(fp)
        for pad in fp.Pads():
            net = part["pads"].get(pad.GetNumber())
            if net:
                pad.SetNet(nets[net])

    outline(board, spec["outline"])

    for zone_spec in spec["zones"]:
        for layer in zone_spec["layers"]:
            zone = area_zone(board, spec["outline"])
            zone.SetLayer(board.GetLayerID(layer))
            zone.SetNet(nets[zone_spec["net"]])
            # KiCad's 0.5 mm cuts a plane to pieces between fine vias; at 0 the net class clearance applies
            zone.SetLocalClearance(0)
            zone.SetMinThickness(mm(spec["zone_min_thickness"]))
            board.Add(zone)
    for rect in spec["keepouts"]:
        zone = area_zone(board, rect)
        zone.SetIsRuleArea(True)
        zone.SetLayerSet(pcbnew.LSET.AllCuMask(spec["layers"]))
        zone.SetDoNotAllowFootprints(True)
        zone.SetDoNotAllowTracks(False)
        zone.SetDoNotAllowVias(False)
        zone.SetDoNotAllowPads(False)
        zone.SetDoNotAllowZoneFills(False)
        board.Add(zone)
    fill(board)
    pcbnew.SaveBoard(spec["out"], board)


def resize(spec):
    """A new rectangular outline, and every copper pour redrawn to it."""
    board = pcbnew.LoadBoard(spec["board"])
    for item in list(board.GetDrawings()):
        if item.GetLayer() == pcbnew.Edge_Cuts:
            board.RemoveNative(item)
    outline(board, spec["outline"])
    x0, y0, x1, y1 = spec["outline"]
    for zone in board.Zones():
        if not zone.GetIsRuleArea():
            shape = zone.Outline()
            shape.RemoveAllContours()
            shape.NewOutline()
            for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
                shape.Append(mm(x), mm(y))
            zone.UnFill()
    fill(board)
    pcbnew.SaveBoard(spec["out"], board)


def move(spec):
    board = pcbnew.LoadBoard(spec["board"])
    for fp in board.GetFootprints():
        at = spec["moves"].get(fp.GetReference())
        if at:
            fp.SetPosition(point(at[0], at[1]))
            fp.SetOrientationDegrees(at[2])
    fill(board)
    pcbnew.SaveBoard(spec["out"], board)


def _box(item, grow=0.0):
    b = item.GetBoundingBox()
    g = mm(grow)
    return (b.GetLeft() - g, b.GetTop() - g, b.GetRight() + g, b.GetBottom() + g)


def _meet(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _set_fields(fp, fields):
    for name, value in fields.items():
        new = not fp.HasField(name)
        fp.SetField(name, value)
        if new:  # KiCad 10 has no GetFieldByName
            next(f for f in fp.GetFields() if f.GetName() == name).SetVisible(False)


def _spots(body, width, height):
    """Where a label of this size can sit beside a part: the four sides, then the corners, nearest first."""
    x0, y0, x1, y1 = body
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    for gap in (mm(0.15), mm(0.6), mm(1.2), mm(2.0)):
        up, down = y0 - gap - height / 2, y1 + gap + height / 2
        left, right = x0 - gap - width / 2, x1 + gap + width / 2
        yield from ((cx, up), (cx, down), (left, cy), (right, cy), (left, up), (right, up), (left, down),
                    (right, down))


def labels(board, hide, min_height):
    """Puts each reference label clear of pads, the board edge, other silkscreen and the other labels. A part with
    no such place has its label taken off the silkscreen. Returns those parts."""
    edge = board.GetBoardEdgesBoundingBox()
    inset = mm(0.25)
    inside = (edge.GetLeft() + inset, edge.GetTop() + inset, edge.GetRight() - inset, edge.GetBottom() - inset)
    silk = {pcbnew.F_SilkS: pcbnew.F_Mask, pcbnew.B_SilkS: pcbnew.B_Mask}
    taken = {layer: [] for layer in silk}
    footprints = sorted(board.GetFootprints(), key=lambda f: f.GetReference())
    for fp in footprints:
        for pad in fp.Pads():
            for layer, mask in silk.items():
                if pad.IsOnLayer(mask):
                    taken[layer].append(_box(pad, 0.15))
        others = [f for f in fp.GetFields() if f.GetName() != "Reference" and f.IsVisible()]
        for item in list(fp.GraphicalItems()) + others:
            if item.GetLayer() in taken:
                taken[item.GetLayer()].append(_box(item, 0.1))
    for item in board.GetDrawings():
        if item.GetLayer() in taken:
            taken[item.GetLayer()].append(_box(item, 0.1))

    sizes = sorted({max(1.0, min_height), max(0.8, min_height)}, reverse=True)
    hidden = []
    for fp in footprints:
        text = fp.Reference()
        if not text.IsVisible() or text.GetLayer() not in taken:
            continue
        body = fp.GetBoundingBox(False)
        body = (body.GetLeft(), body.GetTop(), body.GetRight(), body.GetBottom())
        found = None
        if fp.GetReference() not in hide:
            found = _clear_spot(fp, text, body, sizes, inside, taken[text.GetLayer()])
        if found:
            taken[text.GetLayer()].append(found)
        else:
            text.SetVisible(False)
            hidden.append(fp.GetReference())
    return hidden


def _clear_spot(fp, text, body, sizes, inside, taken):
    """Moves the label to the first clear place and returns its box; None when there is no such place."""
    for size in sizes:
        text.SetTextSize(pcbnew.VECTOR2I(mm(size), mm(size)))
        text.SetTextThickness(mm(round(size * 0.15, 3)))
        text.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_CENTER)
        text.SetVertJustify(pcbnew.GR_TEXT_V_ALIGN_CENTER)
        text.SetKeepUpright(True)
        for angle in (0, 90):
            text.SetTextAngle(pcbnew.EDA_ANGLE(angle, pcbnew.DEGREES_T))
            text.SetPosition(fp.GetPosition())
            now = _box(text)
            for x, y in _spots(body, now[2] - now[0], now[3] - now[1]):
                text.SetPosition(pcbnew.VECTOR2I(int(x), int(y)))
                box = _box(text, 0.05)
                if (box[0] >= inside[0] and box[1] >= inside[1] and box[2] <= inside[2] and box[3] <= inside[3]
                        and not any(_meet(box, other) for other in taken)):
                    return box
    return None


def finish(spec):
    """The schematic's fields on every footprint, and the reference labels moved clear."""
    board = pcbnew.LoadBoard(spec["board"])
    for fp in board.GetFootprints():
        _set_fields(fp, spec["fields"].get(fp.GetReference(), {}))
    hidden = labels(board, set(spec["hide"]), spec["min_height"])
    with open(spec["report"], "w", encoding="utf-8") as f:
        json.dump(hidden, f)
    fill(board)
    pcbnew.SaveBoard(spec["out"], board)


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as f:
        spec = json.load(f)
    {"init": init, "place": move, "resize": resize, "finish": finish}[spec["mode"]](spec)
