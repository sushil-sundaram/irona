"""Ground vias before routing: a short stub and a via at each surface pad of a net that has a copper pour, so that
the pad reaches the pour on the other layers even where the pour beside it is cut up by tracks. Pure geometry."""

import math
from typing import Any, Callable, Dict, List, Set, Tuple

from irona.board import Board, segment_box_distance, segment_segment_distance

Copper = Dict[str, List[Dict[str, Any]]]
DIRECTIONS = [(math.cos(math.radians(a)), math.sin(math.radians(a))) for a in range(0, 360, 15)]
REACH_MM = (0.1, 0.25, 0.4, 0.7, 1.1, 1.6, 2.3, 3.0)  # gap between pad and via, nearest first


def _box_point(box, p) -> float:
    return math.hypot(max(box[0] - p[0], 0.0, p[0] - box[2]), max(box[1] - p[1], 0.0, p[1] - box[3]))


def _stub(net: str, layer: str, width: float, start, end) -> Dict[str, Any]:
    return {"net": net, "layer": layer, "width": width, "start": [round(v, 4) for v in start],
            "end": [round(v, 4) for v in end]}


def _exposed_pad(board: Board, pad):
    """A much larger pad of the same part on the same net, if `pad` is not that pad itself."""
    def area(p):
        return (p["box"][2] - p["box"][0]) * (p["box"][3] - p["box"][1])

    larger = [p for p in board.pads if p["fp_ref"] == pad["fp_ref"] and p["net_name"] == pad["net_name"]
              and pad["copper_layers"][0] in p["copper_layers"] and area(p) > 6 * area(pad)]
    return max(larger, key=area) if larger else None


def _stub_clear(board, pad, start, end, width, keep, tracks, vias) -> bool:
    layer, net = pad["copper_layers"][0], pad["net_name"]
    return (all(p["net_name"] == net or layer not in p["copper_layers"]
                or segment_box_distance(start, end, p["box"]) >= keep(net, p["net_name"]) + width / 2
                for p in board.pads)
            and all(name == net or on != layer
                    or segment_segment_distance(start, end, a, b) >= (width + w) / 2 + keep(net, name)
                    for a, b, w, on, name in tracks)
            and all(name == net or segment_segment_distance(start, end, c, c) >= width / 2 + r + keep(net, name)
                    for c, r, name in vias))


def _keeper(clearance: float, apart) -> Callable[[str, str], float]:
    """The clearance between two nets: the board's, or what an [[isolation]] rule asks when that is more."""
    return lambda a, b: max(clearance, apart(a, b)) if apart else clearance


def fanout(board: Board, nets: Set[str], rules: Dict[str, float], apart=None) -> Tuple[Copper, List[str]]:
    """(tracks and vias to add, the pads no via could be placed for, as REF.PAD). `apart(net, net)` gives the mm
    two nets must stay from each other."""
    radius, keep = rules["via_diameter"] / 2, _keeper(rules["clearance"], apart)
    x0, y0, x1, y1 = board.board_rect
    inset = rules.get("edge_clearance", 0.5) + radius  # KiCad's own default is 0.5
    centres = {f["ref"]: f["at"] for f in board.footprints}
    tracks = [(t["start"], t["end"], t["width_mm"], t["layer"], t["net_name"]) for t in board.tracks]
    vias = [(v["at"], v["size"] / 2, v["net_name"]) for v in board.vias]
    out: Copper = {"tracks": [], "vias": []}
    missed: List[str] = []

    # the narrowest pads have the fewest places to go, so they choose first
    for pad in sorted(board.pads, key=lambda p: min(p["box"][2] - p["box"][0], p["box"][3] - p["box"][1])):
        net = pad["net_name"]
        if net not in nets or pad["drill"] or not pad["copper_layers"]:
            continue
        layer, box, at = pad["copper_layers"][0], pad["box"], pad["at"]
        if any(p["drill"] and p["net_name"] == net and _box_point(box, p["at"]) == 0 for p in board.pads):
            continue  # it already has a hole through it (a thermal pad with its own vias)
        width = min(rules["track_width"], box[2] - box[0], box[3] - box[1])
        away = math.atan2(at[1] - centres[pad["fp_ref"]][1], at[0] - centres[pad["fp_ref"]][0])
        # a pin beside its part's own exposed pad on the same net (a driver's ground pins) goes straight into it
        inner = _exposed_pad(board, pad)
        if inner is not None:
            x, y = (min(max(at[i], inner["box"][i] + width / 2), inner["box"][i + 2] - width / 2) for i in (0, 1))
            if math.dist(at, (x, y)) <= 2.5 and _stub_clear(board, pad, at, (x, y), width, keep, tracks, vias):
                out["tracks"].append(_stub(net, layer, width, at, (x, y)))
                tracks.append((at, (x, y), width, layer, net))
                continue
        order = sorted(DIRECTIONS, key=lambda d: -math.cos(math.atan2(d[1], d[0]) - away))  # away from the part first

        def clear(via) -> bool:
            if not (x0 + inset <= via[0] <= x1 - inset and y0 + inset <= via[1] <= y1 - inset):
                return False
            for other in board.pads:
                if other is pad:
                    gap = 0.05  # not in its own pad, where solder would drain into the hole
                elif other["net_name"] == net:
                    gap = 0.05
                else:
                    gap = keep(net, other["net_name"])
                    if layer in other["copper_layers"] \
                            and segment_box_distance(at, via, other["box"]) < gap + width / 2:
                        return False
                if _box_point(other["box"], via) < radius + gap:
                    return False
            for start, end, w, on, name in tracks:
                if name != net:
                    if segment_segment_distance(via, via, start, end) < radius + w / 2 + keep(net, name):
                        return False
                    if on == layer and segment_segment_distance(at, via, start, end) < (width + w) / 2 + keep(net, name):
                        return False
            for centre, r, name in vias:
                if math.dist(via, centre) < radius + r + (0.1 if name == net else keep(net, name)):
                    return False
                if name != net and segment_segment_distance(at, via, centre, centre) < width / 2 + r + keep(net, name):
                    return False
            return True

        for reach in REACH_MM:
            spot = None
            for dx, dy in order:
                # from the centre to the pad's side in this direction, then the gap and the via
                half = min((box[2] - box[0]) / 2 / abs(dx) if abs(dx) > 1e-9 else math.inf,
                           (box[3] - box[1]) / 2 / abs(dy) if abs(dy) > 1e-9 else math.inf)
                far = half + radius + reach
                via = (round(at[0] + dx * far, 3), round(at[1] + dy * far, 3))
                if clear(via):
                    spot = via
                    break
            if spot:
                out["tracks"].append(_stub(net, layer, width, at, spot))
                out["vias"].append({"net": net, "at": list(spot), "size": rules["via_diameter"],
                                    "drill": rules["via_drill"], "layers": ["F.Cu", "B.Cu"]})
                tracks.append((at, spot, width, layer, net))
                vias.append((spot, radius, net))
                break
        else:
            missed.append(f"{pad['fp_ref']}.{pad['num']}")
    return out, missed


def beside(board: Board, via: Dict[str, Any], count: int, rules: Dict[str, float], apart=None) -> Copper:
    """Up to `count` vias next to `via`, joined to it on both outer layers, so that a current too large for one
    barrel is shared. Each is clear of everything on other nets, on both layers, and outside every pad."""
    net, at = via["net_name"], via["at"]
    size, drill, keep = via["size"], via.get("drill", rules["via_drill"]), _keeper(rules["clearance"], apart)
    radius = size / 2
    x0, y0, x1, y1 = board.board_rect
    inset = rules.get("edge_clearance", 0.5) + radius
    tracks = [(t["start"], t["end"], t["width_mm"], t["layer"], t["net_name"]) for t in board.tracks]
    vias = [(v["at"], v["size"] / 2, v["net_name"]) for v in board.vias]
    widths = {layer: max([w for a, b, w, on, name in tracks if name == net and on == layer
                          and segment_segment_distance(a, b, at, at) < radius], default=size)
              for layer in ("F.Cu", "B.Cu")}
    out: Copper = {"tracks": [], "vias": []}

    def clear(spot, start) -> bool:
        if not (x0 + inset <= spot[0] <= x1 - inset and y0 + inset <= spot[1] <= y1 - inset):
            return False
        for pad in board.pads:
            own = pad["net_name"] == net
            if _box_point(pad["box"], spot) < radius + (0.05 if own else keep(net, pad["net_name"])):
                return False
            if not own and any(layer in pad["copper_layers"]
                               and segment_box_distance(start, spot, pad["box"]) < keep(net, pad["net_name"]) + w / 2
                               for layer, w in widths.items()):
                return False
        for a, b, w, on, name in tracks:
            if name != net and (segment_segment_distance(spot, spot, a, b) < radius + w / 2 + keep(net, name)
                                or segment_segment_distance(start, spot, a, b) < (widths.get(on, 0) + w) / 2 + keep(net, name)):
                return False
        for centre, r, name in vias:
            # holes keep their distance from each other whichever net they are on
            if math.dist(spot, centre) < radius + r + (0.1 if name == net else keep(net, name)):
                return False
            if name != net and segment_segment_distance(start, spot, centre, centre) < max(widths.values()) / 2 + r + keep(net, name):
                return False
        return True

    placed = [list(at)]
    while len(out["vias"]) < count:
        spot = None
        for reach in (0.1, 0.25, 0.4, 0.7):
            for start in placed:
                for dx, dy in DIRECTIONS:
                    far = size + reach
                    p = (round(start[0] + dx * far, 3), round(start[1] + dy * far, 3))
                    if clear(p, start):
                        spot = p
                        break
                if spot:
                    break
            if spot:
                break
        if not spot:
            break
        for layer, w in widths.items():
            out["tracks"].append(_stub(net, layer, w, start, spot))
            tracks.append((start, spot, w, layer, net))
        out["vias"].append({"net": net, "at": list(spot), "size": size, "drill": drill, "layers": ["F.Cu", "B.Cu"]})
        vias.append((spot, radius, net))
        placed.append(list(spot))
    return out
