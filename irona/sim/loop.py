"""A comparative estimate of the switching loop's inductance: the input capacitor, the converter chip and back.

It is for ranking layouts of one board against each other. It uses closed-form strip formulas on the routed length and
width of the supply leg, and the plane under it when there is one; it is no field solution, and the absolute figure may
be out by a factor of two."""

import math
from typing import Optional

from irona.board import point_in_polygon
from irona.sim.paths import COPPER_OHM_MM, path_ohms
from irona.sim import copper

MU0_NH_PER_MM = 0.4 * math.pi  # µ0: 1.257 nH per mm
PLANE_GAP_MM = 0.2              # outer layer to the next one on a standard 4-layer stack-up
POUR_WIDTH_MM = 2.0             # assumed for a leg joined by a pour and no track
PLATED_VIA_DRILL_MM = 0.3


def via_nh(height_mm: float, drill_mm: float = PLATED_VIA_DRILL_MM) -> float:
    """Inductance of one via barrel."""
    return 0.2 * height_mm * (math.log(4 * height_mm / drill_mm) + 1)


def loop_nh(board, cap_ref: str) -> Optional[float]:
    """nH for the loop of capacitor `cap_ref` and the chip that shares both its nets; None when there is no such chip
    or the supply leg is neither routed nor poured."""
    cap = [p for p in board.pads if p["fp_ref"] == cap_ref and p["net_name"]]
    nets = {p["net_name"] for p in cap}
    if len(nets) != 2:
        return None
    by_ref = {}
    for p in board.pads:
        by_ref.setdefault(p["fp_ref"], []).append(p)
    chips = [ref for ref, pads in by_ref.items()
             if ref != cap_ref and len(pads) > 2 and nets <= {p["net_name"] for p in pads}]
    if not chips:
        return None
    chip = sorted(chips, key=lambda r: (not r.startswith("U"), r))[0]
    ground = next((n for n in sorted(nets) if "GND" in n.upper()), None)
    if ground is None:
        return None
    supply = next(n for n in nets if n != ground)

    def nearest(net):  # the cap's pad on `net` and the chip's closest pad on it
        a = next(p for p in cap if p["net_name"] == net)
        b = min((p for p in by_ref[chip] if p["net_name"] == net), key=lambda p: math.dist(p["at"], a["at"]))
        return a, b

    (a, b), (ga, gb) = nearest(supply), nearest(ground)
    names = f"{a['fp_ref']}.{a['num']}", f"{b['fp_ref']}.{b['num']}"
    length = path_ohms(board, *names, by_length=True)
    if length is None:
        if not any(z["net_name"] == supply and z["filled"] for z in board.zones):
            return None
        length, width = math.dist(a["at"], b["at"]), POUR_WIDTH_MM
    else:
        ohms = path_ohms(board, *names)
        width = COPPER_OHM_MM * length / (ohms * copper.COPPER_MM) if ohms else POUR_WIDTH_MM
    mid = ((a["at"][0] + b["at"][0]) / 2, (a["at"][1] + b["at"][1]) / 2)
    top = next((layer for layer in ("F.Cu", "B.Cu") if layer in a["copper_layers"]), "F.Cu")
    under = [z["layer"] for z in board.zones
             if z["net_name"] == ground and z["filled"] and z["layer"] != top and point_in_polygon(mid, z["polygon"])]
    if under:  # the return runs under the supply leg; it gets there through a via at each ground pad
        height = PLANE_GAP_MM if len(board.copper_layers) > 2 else board.thickness_mm
        through = 0 if "B.Cu" in ga["copper_layers"] and top == "F.Cu" else 2
        return MU0_NH_PER_MM * length * height / (width + height) + through * via_nh(height) / 2
    # no plane: two strips side by side, as far apart as the ground pads sit from the supply pads
    apart = (math.dist(a["at"], ga["at"]) + math.dist(b["at"], gb["at"])) / 2
    return MU0_NH_PER_MM / math.pi * max(length, math.dist(ga["at"], gb["at"])) * math.log(1 + apart / width)
