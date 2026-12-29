#!/usr/bin/env python3
"""Adds the high-current pours and via arrays round the hand-placed power stage. Run with KiCad's Python on a
routed board: python3 power_copper.py BOARD.kicad_pcb. The coordinates match the fixed parts in placement.toml."""
import sys

import pcbnew

PREFIX = "bldc-power "
VIA, DRILL, CLEAR = 0.8, 0.4, 0.25
board = pcbnew.LoadBoard(sys.argv[1])
edges = board.GetBoardEdgesBoundingBox()
X0, Y0 = edges.GetLeft() + pcbnew.FromMM(0.05), edges.GetTop() + pcbnew.FromMM(0.05)


def at(x, y):
    return pcbnew.VECTOR2I(int(X0 + pcbnew.FromMM(x)), int(Y0 + pcbnew.FromMM(y)))


def box(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def pour(net, layer, points, tag, priority=2):
    zone = pcbnew.ZONE(board)
    zone.SetLayer(layer)
    zone.SetNet(board.FindNet(net))
    zone.SetZoneName(f"{PREFIX}{net} {tag}")
    zone.SetAssignedPriority(priority)
    zone.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
    zone.SetMinThickness(pcbnew.FromMM(0.25))
    zone.SetLocalClearance(pcbnew.FromMM(0.3))
    outline = zone.Outline()
    outline.NewOutline()
    for x, y in points:
        p = at(x, y)
        outline.Append(p.x, p.y)
    board.Add(zone)


def clear_of_others(point, net):
    """No pad, and no track or via of another net, within reach of a via at this point."""
    reach = pcbnew.FromMM(VIA / 2 + CLEAR)
    for footprint in board.GetFootprints():
        for pad in footprint.Pads():
            if pad.HitTest(point, reach):
                return False
    for track in board.GetTracks():
        extra = pcbnew.FromMM(0.0 if track.GetNetname() == net else CLEAR)
        if track.HitTest(point, int(pcbnew.FromMM(VIA / 2) + extra)):
            return False
    return True


def vias(net, x0, y0, x1, y1, pitch=1.3):
    count = 0
    y = y0
    while y <= y1 + 1e-6:
        x = x0
        while x <= x1 + 1e-6:
            point = at(x, y)
            if clear_of_others(point, net):
                via = pcbnew.PCB_VIA(board)
                via.SetPosition(point)
                via.SetWidth(pcbnew.FromMM(VIA))
                via.SetDrill(pcbnew.FromMM(DRILL))
                via.SetNet(board.FindNet(net))
                board.Add(via)
                count += 1
            x += pitch
        y += pitch
    print(f"{net}: {count} vias at x {x0}..{x1}, y {y0}..{y1}")


pour("VBUS", pcbnew.F_Cu, [(4, 9.5), (96, 9.5), (96, 21.6), (20.5, 21.6), (20.5, 62), (9, 62), (9, 18.5), (4, 18.5)], "input")
# Motor phases: the switch node on top, then the back layer up to the motor terminal.
BACK = {"A": [(62.8, 4.5), (68.5, 4.5), (84, 21), (84, 31), (76, 31), (62.8, 9.5)],
        "B": [(57.6, 4.5), (62.4, 4.5), (64, 20), (64, 31), (56, 31), (56, 20)],
        "C": [(51.5, 4.5), (57.2, 4.5), (57.2, 9.5), (44, 31), (36, 31), (36, 21)]}


for ph, col in (("A", 80.0), ("B", 60.0), ("C", 40.0)):
    pour(f"PHASE_{ph}", pcbnew.F_Cu, box(col - 4, 22.0, col + 4, 30.6), "node")
    pour(f"PHASE_{ph}", pcbnew.B_Cu, BACK[ph], "to motor")
    pour(f"SL_{ph}", pcbnew.F_Cu, box(col - 4, 31.2, col + 3, 37.2), "shunt")
    vias(f"PHASE_{ph}", col - 3.9, 24.1, col + 3.9, 25.2, 1.1)
    vias(f"PHASE_{ph}", col - 3.9, 26.3, col - 2.8, 30.3, 1.1)
    vias("VBUS", col - 3.9, 11.0, col + 3.9, 15.8)
    vias("GND", col - 3.9, 43.4, col + 3.9, 46.0)
vias("VBUS", 9.6, 10.2, 18, 13.5)

pcbnew.ZONE_FILLER(board).Fill(board.Zones())
board.Save(sys.argv[1])
