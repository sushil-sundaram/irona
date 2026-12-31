#!/usr/bin/env python3
"""Draws and locks the gate driver's pin exits before any router runs: left to the routers, one pin's track or
via closed in its neighbour (GH_B). Run with KiCad's Python: python3 fanout.py BOARD.kicad_pcb."""
import sys

import pcbnew

WIDTH, VIA, DRILL = 0.2, 0.6, 0.3
STRAIGHT, SPREAD, PITCH = 0.75, 2.0, 0.9  # mm: up from the pad, then fan out to the via pitch
SIGNALS = [str(n) for n in range(19, 11, -1)]  # U3's side facing the MOSFETs, left to right
mm, iu = pcbnew.ToMM, pcbnew.FromMM

board = pcbnew.LoadBoard(sys.argv[1])
driver = board.FindFootprintByReference("U3")
pads = {p.GetNumber(): p for p in driver.Pads() if p.GetNumber() != "41"}


def point(x, y):
    return pcbnew.VECTOR2I(iu(x), iu(y))


def track(net, a, b):
    t = pcbnew.PCB_TRACK(board)
    t.SetStart(point(*a))
    t.SetEnd(point(*b))
    t.SetWidth(iu(WIDTH))
    t.SetLayer(pcbnew.F_Cu)
    t.SetNet(net)
    t.SetLocked(True)
    board.Add(t)


at = {n: (mm(p.GetPosition().x), mm(p.GetPosition().y)) for n, p in pads.items()}
row = at[SIGNALS[0]][1]
assert all(abs(at[n][1] - row) < 0.01 for n in SIGNALS) and row < mm(driver.GetPosition().y), "U3 has moved"
middle = (at[SIGNALS[0]][0] + at[SIGNALS[-1]][0]) / 2
for i, n in enumerate(SIGNALS):
    x, y = at[n]
    end = (middle + (i - (len(SIGNALS) - 1) / 2) * PITCH, y - STRAIGHT - SPREAD)
    net = pads[n].GetNet()
    track(net, (x, y), (x, y - STRAIGHT))
    track(net, (x, y - STRAIGHT), end)
    via = pcbnew.PCB_VIA(board)
    via.SetPosition(point(*end))
    via.SetWidth(iu(VIA))
    via.SetDrill(iu(DRILL))
    via.SetNet(net)
    via.SetLocked(True)
    board.Add(via)

for n, towards in (("11", -1), ("20", 1)):  # the ground pins at both ends go inward, to the pad under the chip
    x, y = at[n]
    x += 0.06 if n == "20" else 0.0
    net = pads[n].GetNet()
    track(net, at[n], (x, y + 0.55))
    track(net, (x, y + 0.55), (x + towards * 0.75, y + 1.3))
board.Save(sys.argv[1])
