"""Copper passed between a board and a router: what a routed copy added, and OrthoRoute's file formats."""

import gzip
import json
from pathlib import Path
from typing import Any, Dict, List

from irona.board import Board

Copper = Dict[str, List[Dict[str, Any]]]


def _xy(point) -> List[float]:
    return [round(float(point[0]), 4), round(float(point[1]), 4)]


def new_copper(before: Path, after: Path) -> Copper:
    """Tracks and vias that are on `after` and not on `before`. Nothing else is taken from a router's board."""
    def tracks(board):
        return [{"net": t["net_name"], "start": _xy(t["start"]), "end": _xy(t["end"]), "layer": t["layer"],
                 "width": t["width"]} for t in board.tracks]

    def vias(board):
        return [{"net": v["net_name"], "at": _xy(v["at"]), "size": v["size"], "drill": v["drill"],
                 "layers": list(v["layers"])} for v in board.vias]

    old, new = Board(before), Board(after)
    out = {}
    for kind, read in (("tracks", tracks), ("vias", vias)):
        seen = [json.dumps(item, sort_keys=True) for item in read(old)]
        out[kind] = []
        for item in read(new):
            key = json.dumps(item, sort_keys=True)
            if key in seen:
                seen.remove(key)
            else:
                out[kind].append(item)
    return out


def write_orp(pcb: Path, nets: List[str], layers: int, rules: Dict[str, float], dest: Path) -> None:
    """OrthoRoute's board file: every pad (as obstacle), and only the nets it is to route."""
    board = Board(pcb)
    x0, y0, x1, y1 = board.board_rect
    names = ["F.Cu"] + [f"In{i}.Cu" for i in range(1, layers - 1)] + ["B.Cu"]
    pads = [{"id": f"{p['fp_ref']}@{p['num']}", "component_ref": p["fp_ref"], "net_name": p["net_name"],
             "position": {"x": p["at"][0], "y": p["at"][1]},
             "size": {"width": p["box"][2] - p["box"][0], "height": p["box"][3] - p["box"][1]},
             "drill_size": p["drill"] or 0, "layer": p["copper_layers"][0] if p["copper_layers"] else "F.Cu"}
            for p in board.pads]
    data = {"format_version": "1.0", "metadata": {"board_name": Path(pcb).stem},
            "board": {"bounds": {"x_min": x0, "y_min": y0, "x_max": x1, "y_max": y1}, "layer_count": layers},
            "pads": pads, "nets": [{"name": n, "id": n} for n in nets], "layers": [{"name": n} for n in names],
            "drc_rules": {"default": rules}, "grid_parameters": {"grid_pitch": 0.4}}
    with gzip.open(dest, "wt", encoding="utf-8") as f:
        json.dump(data, f)


def read_ors(path: Path, widths: Dict[str, float], rules: Dict[str, float]) -> Copper:
    """OrthoRoute's solution, with the board's own track widths and via size in place of the router's."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        by_net = json.load(f)["geometry"]["by_net"]
    out: Copper = {"tracks": [], "vias": []}
    for net, item in by_net.items():
        if net not in widths:
            continue
        for t in item.get("tracks", []):
            out["tracks"].append({"net": net, "layer": t["layer"], "width": widths[net],
                                  "start": _xy((t["start"]["x"], t["start"]["y"])),
                                  "end": _xy((t["end"]["x"], t["end"]["y"]))})
        for v in item.get("vias", []):
            out["vias"].append({"net": net, "at": _xy((v["position"]["x"], v["position"]["y"])),
                                "size": rules["via_diameter"], "drill": rules["via_drill"],
                                "layers": [v["from_layer"], v["to_layer"]]})
    return out
