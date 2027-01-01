"""`irona sim current`: is the copper on each current path of sim.toml wide enough? No simulator needed.

Judged: tracks and vias that carry a path's whole current (every route from source to load runs through them), and,
where the net has a filled zone, whether a wide enough path of copper joins the two pads on one layer (pour.py).
Both outer layers are counted when each alone has a path for half the current. Other parallel copper and groups of
vias share the current in a way not modelled here, so they are not judged."""

import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from irona import rules
from irona.board import Board
from irona.contract import MissingInput, finding
from irona.route import select
from irona.sim import copper, pour, settings
from irona.sim.commands import _open

Findings = List[Dict[str, Any]]
PLATING_MM = 0.020  # via barrel copper: the usual IPC Class 2 average; thinner plating carries less
INNER_OZ = 0.5      # inner layers of a standard stack-up, unless rules/project.toml says `inner_copper_oz`
ROUNDING_MM = 0.001


def via_current(drill_mm: float, rise_c: float, plating_mm: float = PLATING_MM) -> float:
    """Current in A that heats one via barrel by `rise_c`, by the IPC-2221 inner-layer formula on its cross-section."""
    area_mil2 = math.pi * (drill_mm + plating_mm) * plating_mm / 0.0254 ** 2
    return 0.024 * rise_c ** 0.44 * area_mil2 ** 0.725


def crossing(board, x: Dict[str, Any], rise_c: float, outer_oz: float) -> Optional[Dict[str, Any]]:
    """For pads on two different outer layers with pours on both: the via array that joins them, judged. None when
    this does not apply."""
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    ends = [pads.get(x["from"]), pads.get(x["to"])]
    if not all(ends) or set(ends[0]["copper_layers"]) & set(ends[1]["copper_layers"]):
        return None
    layers = [next((n for n in ("F.Cu", "B.Cu") if n in p["copper_layers"]), None) for p in ends]
    poured = {z["layer"] for z in board.zones if z["net_name"] == x["net"] and z["filled"]}
    if not all(n in poured for n in layers):
        return None
    need = select.width_for(x["current_a"], rise_c, outer_oz)
    vias = holes(board, x["net"])
    best = {"need_mm": need, "count": 0, "enough": False, "wide": False}
    for group in pour.via_groups(vias):
        box = (min(v["at"][0] - v["size"] / 2 for v in group), min(v["at"][1] - v["size"] / 2 for v in group),
               max(v["at"][0] + v["size"] / 2 for v in group), max(v["at"][1] + v["size"] / 2 for v in group))
        array = {"box": box, "net_name": x["net"], "copper_layers": layers}
        if not (pour.wide_path(board, x["from"], array, need, layers[0])
                and pour.wide_path(board, array, x["to"], need, layers[1])):
            continue
        each = via_current(min(v["drill"] for v in group), rise_c)
        found = {"need_mm": need, "count": len(group), "needed": math.ceil(x["current_a"] / each),
                 "enough": len(group) * each >= x["current_a"], "wide": True}
        if found["enough"] or found["count"] > best["count"]:
            best = found
        if found["enough"]:
            break
    return best


def holes(board, net: str) -> List[Dict[str, Any]]:
    """What takes a net's current from one outer layer to the other: its vias and its plated through pads."""
    outer = {"F.Cu", "B.Cu"}
    found = [v for v in board.vias if v["net_name"] == net and outer <= set(v["copper_layers"])]
    found += [{"at": p["at"], "size": min(p["box"][2] - p["box"][0], p["box"][3] - p["box"][1]), "drill": p["drill"],
               "copper_layers": p["copper_layers"]} for p in board.pads
              if p["net_name"] == net and p.get("drill", 0) > 0 and outer <= set(p["copper_layers"])]
    return found


def carries(board, x: Dict[str, Any], amps: float, rise_c: float, oz: float, layer: str) -> Optional[float]:
    """The width of copper on `layer` that carries `amps` between the path's pads, if there is such a path. A pad that
    is only on the other outer layer is reached through holes that together carry `amps`. None otherwise."""
    need = select.width_for(amps, rise_c, oz)
    groups = [g for g in pour.via_groups(holes(board, x["net"]))
              if sum(via_current(v["drill"], rise_c) for v in g) >= amps]

    def reach(name):  # the pad itself on `layer`, or the nearest hole groups that bring the current there
        pads = [p for p in board.pads if f"{p['fp_ref']}.{p['num']}" == name]
        if any(layer in p["copper_layers"] for p in pads):
            return [name]
        other = next((n for n in ("F.Cu", "B.Cu") if n != layer and any(n in p["copper_layers"] for p in pads)), None)
        found = []
        if other:
            at = pads[0]["at"]
            for g in sorted(groups, key=lambda g: min(math.dist(v["at"], at) for v in g)):
                box = (min(v["at"][0] - v["size"] / 2 for v in g), min(v["at"][1] - v["size"] / 2 for v in g),
                       max(v["at"][0] + v["size"] / 2 for v in g), max(v["at"][1] + v["size"] / 2 for v in g))
                array = {"box": box, "net_name": x["net"], "copper_layers": ["F.Cu", "B.Cu"]}
                if pour.wide_path(board, name, array, need, other):
                    found.append(array)
                    if len(found) == 3:
                        break
        return found

    ends = reach(x["from"]), reach(x["to"])
    return need if any(pour.wide_path(board, a, b, need, layer) for a in ends[0] for b in ends[1]) else None


def check(board, loads: List[Dict[str, Any]], rise_c: float, outer_oz: float,
          inner_oz: float) -> Tuple[Findings, List[Dict[str, Any]]]:
    findings: Findings = []
    rows = []
    for x in loads:
        amps, path = x["current_a"], f"{x['from']} -> {x['to']} at {x['current_a']:g} A"
        tracks = [t for t in copper.series_tracks(board, x["from"], x["to"])
                  if t["exposed_mm"] >= t["width_mm"] > 0]  # shorter than it is wide: a stub, not a neck
        vias = copper.series_vias(board, x["from"], x["to"])
        narrow = []
        for t in tracks:
            outer = t["layer"] in ("F.Cu", "B.Cu")
            need = select.width_for(amps, rise_c, outer_oz if outer else inner_oz, outer)
            if t["width_mm"] < need - ROUNDING_MM:
                narrow.append((t["width_mm"] / need, t, need))
        weak = [v for v in vias if amps > via_current(v["drill"], rise_c)]
        row = dict(x, series_tracks=len(tracks), narrow_tracks=len(narrow), single_vias=len(vias))
        across = crossing(board, x, rise_c, outer_oz)
        if across:
            if across["enough"]:
                row.update(via_array=across["count"])
                code, bucket, text = "CURRENT_OK", "suggested", (
                    f"copper at least {across['need_mm']:.2f} mm wide on each layer and {across['count']} vias join "
                    f"them, taking the vias to share the current evenly.")
            elif across["wide"]:
                code, bucket, text = "CURRENT_VIAS_FEW", "your_call", (
                    f"the copper is wide enough, but {across['count']} vias join the layers and {across['needed']} "
                    f"are needed.")
            else:
                code, bucket, text = "CURRENT_COPPER_NARROW", "your_call", (
                    f"no via array is joined to both pads by copper {across['need_mm']:.2f} mm wide.")
            findings.append(finding(x["net"], code, bucket, f"{path}: {text}"))
            rows.append(row)
            continue
        judged = {}  # layer -> is there a wide enough path through the pour
        for layer in dict.fromkeys(z["layer"] for z in board.zones if z["net_name"] == x["net"]):
            outer = layer in ("F.Cu", "B.Cu")
            need = select.width_for(amps, rise_c, outer_oz if outer else inner_oz, outer)
            wide = pour.wide_path(board, x["from"], x["to"], need, layer)
            if wide is not None:
                judged[layer] = (wide, need)
        on = next((layer for layer, (wide, _) in judged.items() if wide), None)
        if on:  # copper on one layer carries it, whatever tracks and vias lie beside it
            row.update(wide_path_layer=on)
            findings.append(finding(x["net"], "CURRENT_OK", "suggested",
                                    f"{path}: a path of copper at least {judged[on][1]:.2f} mm wide joins them on {on}."))
            rows.append(row)
            continue
        text = None
        if judged or narrow:  # not on the pads' own layer alone: the other outer layer, or both together
            outer_layers = ("F.Cu", "B.Cu")
            for layer in outer_layers:
                width = carries(board, x, amps, rise_c, outer_oz, layer)
                if width:
                    text = f"copper at least {width:.2f} mm wide on {layer}, reached through holes, joins them."
                    break
            if not text:
                halves = [carries(board, x, amps / 2, rise_c, outer_oz, layer) for layer in outer_layers]
                if all(halves):
                    row.update(shared_layers=2)
                    text = (f"copper at least {halves[0]:.2f} mm wide on each outer layer joins them, taking the "
                            f"layers to carry half each.")
        if judged and not text and not (narrow or weak) and _tracks_alone(board, x, rise_c, outer_oz, inner_oz):
            text = "the tracks and vias carry it without the pour, within the allowed rise."
        if text:
            findings.append(finding(x["net"], "CURRENT_OK", "suggested", f"{path}: {text}"))
            rows.append(row)
            continue
        if narrow:
            _, worst, need = min(narrow, key=lambda n: n[0])
            row.update(narrowest_mm=worst["width_mm"], needed_mm=need)
            length = sum(t["exposed_mm"] for _, t, _ in narrow)
            findings.append(finding(
                x["net"], "CURRENT_TRACK_NARROW", "your_call",
                f"{path}: {length:.1f} mm of track is too narrow for a {rise_c:g} K rise. The worst is "
                f"{worst['width_mm']:g} mm on {worst['layer']} and needs {need:.2f} mm: widen it or use a zone.",
                at=list(worst["start"])))
        if weak:
            v = min(weak, key=lambda v: v["drill"])
            each = via_current(v["drill"], rise_c)
            findings.append(finding(
                x["net"], "CURRENT_VIA_SINGLE", "your_call",
                f"{path}: all of it goes through one {v['drill']:g} mm via, good for about {each:.1f} A at a "
                f"{rise_c:g} K rise: use at least {math.ceil(amps / each)} vias side by side.", at=list(v["at"])))
        if judged and not (narrow or weak):
            layer, (_, need) = next(iter(judged.items()))
            findings.append(finding(
                x["net"], "CURRENT_COPPER_NARROW", "your_call",
                f"{path}: no path of copper {need:.2f} mm wide joins them on {layer}: widen the pour. Parallel copper "
                f"is not added up."))
        elif not (narrow or weak):
            unfilled = any(z["net_name"] == x["net"] and not z.get("filled", True) for z in board.zones)
            if unfilled:
                findings.append(finding(x["net"], "CURRENT_NOT_JUDGED", "suggested",
                                        f"{path}: the net has a zone with no fill: fill all zones in KiCad (B), save, "
                                        f"and run this again."))
            elif tracks or vias:
                findings.append(finding(x["net"], "CURRENT_OK", "suggested",
                                        f"{path}: the tracks and vias that carry all of it are within a "
                                        f"{rise_c:g} K rise. Parallel copper is not judged."))
            else:
                findings.append(finding(x["net"], "CURRENT_NOT_JUDGED", "suggested",
                                        f"{path}: no single track or via carries all of it (zones, parallel copper "
                                        f"or no connection), so nothing is judged."))
        rows.append(row)
    return findings, rows


def _tracks_alone(board, x: Dict[str, Any], rise_c: float, outer_oz: float, inner_oz: float) -> bool:
    """Whether the path holds with every pour taken away: there are tracks it has to run through, all wide enough,
    and no via it has to cross alone. A pour only adds copper, so a narrow one beside such tracks does no harm."""
    bare = SimpleNamespace(pads=board.pads, tracks=board.tracks, vias=board.vias, zones=[])
    tracks = copper.series_tracks(bare, x["from"], x["to"])
    if not tracks:
        return False
    for t in tracks:
        outer = t["layer"] in ("F.Cu", "B.Cu")
        need = select.width_for(x["current_a"], rise_c, outer_oz if outer else inner_oz, outer)
        if t["exposed_mm"] >= t["width_mm"] and t["width_mm"] < need - ROUNDING_MM:
            return False
    return all(x["current_a"] <= via_current(v["drill"], rise_c)
               for v in copper.series_vias(bare, x["from"], x["to"]))


def run(project_dir: Path) -> Tuple[Findings, Dict[str, Any]]:
    project_dir, pcb = _open(project_dir)
    board = Board(pcb)
    try:
        cfg = settings.load(project_dir, board)
        rise_c = select.load_settings(project_dir)["temp_rise_c"]
        rs = rules.load(project_dir, layers=len(board.copper_layers))
    except (settings.SettingsError, select.SettingsError) as e:
        return [finding("", "SIM_SETTINGS_INVALID", "your_call", p) for p in e.problems], {}
    except rules.PackError as e:
        raise MissingInput(str(e))
    if not cfg["loads"]:
        raise MissingInput("sim.toml has no [[load]] entries: list each current path")
    outer_oz = float(rs.copper_oz)
    inner_oz = float(rs.config.get("inner_copper_oz", INNER_OZ))
    findings, rows = check(board, cfg["loads"], rise_c, outer_oz, inner_oz)
    return findings, {"loads": rows, "temp_rise_c": rise_c, "copper_oz": outer_oz, "inner_copper_oz": inner_oz}
