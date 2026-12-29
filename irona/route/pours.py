"""`irona route pours`: a copper pour for each current path of sim.toml that is too heavy for a track.

Each pour is a convex outline round the path's two pads on one outer layer, filled by KiCad. Pads on different outer
layers get a pour on each and an array of vias between them. Either is kept only if `sim current`'s own test passes it
on the filled board. Run it before routing: the routers then treat the net as a plane."""

import math
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

from irona import rules
from irona.board import Board, convex_hull
from irona.contract import MissingInput, finding
from irona.route import commands, select
from irona.sim import current, pour, settings

Findings = List[Dict[str, Any]]
TRACK_UP_TO_MM = 1.0  # narrower than this, a track does the job
MARGINS = (0.75, 1.25, 2.0)  # outline margin round the pads, as a share of the width needed; tried in turn
PREFIX = "irona-pour "
ALONG = (0.0, 0.25, 0.5, 0.75)  # where to try a via array, from beside the load pad (0) towards the source
VIA_GAP_MM = 0.4  # between the vias of an array


def outline(a: Dict[str, Any], b: Dict[str, Any], margin: float) -> List[Tuple[float, float]]:
    """The convex outline of two pads' boxes, each grown by `margin`."""
    points = []
    for p in (a, b):
        x0, y0, x1, y1 = p["box"]
        points += [(x, y) for x in (x0 - margin, x1 + margin) for y in (y0 - margin, y1 + margin)]
    return convex_hull(points)


def plan(board, loads: List[Dict[str, Any]], rise_c: float, outer_oz: float,
         min_width_mm: float) -> Tuple[List[Dict[str, Any]], Findings]:
    """The pours wanted, before their size and any vias' place are known."""
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    wanted, findings = [], []
    for x in loads:
        need = select.width_for(x["current_a"], rise_c, outer_oz)
        if need <= min_width_mm:
            continue
        ends = [pads[x["from"]], pads[x["to"]]]
        both = next((name for name in ("F.Cu", "B.Cu") if all(name in p["copper_layers"] for p in ends)), None)
        layers = [both] if both else [next((n for n in ("F.Cu", "B.Cu") if n in p["copper_layers"]), None)
                                      for p in ends]
        if None in layers:
            findings.append(finding(x["net"], "POUR_INNER_PAD", "your_call",
                                    f"{x['from']} -> {x['to']} has a pad on no outer layer: draw this copper by hand."))
            continue
        wanted.append(dict(x, layers=layers, width_mm=need, name=f"{PREFIX}{x['from']} {x['to']}"))
    return wanted, findings


def via_array(board, a: Dict[str, Any], b: Dict[str, Any], count: int, size: float, clearance: float,
              along: float) -> List[Tuple[float, float]]:
    """A grid of `count` via positions between pad `b` (along=0) and pad `a` (along=1), clear of every pad and
    inside the board; empty when that place is not."""
    cols = math.ceil(math.sqrt(count))
    rows = math.ceil(count / cols)
    pitch = size + VIA_GAP_MM
    centre = lambda p: ((p["box"][0] + p["box"][2]) / 2, (p["box"][1] + p["box"][3]) / 2)  # noqa: E731
    (ax, ay), (bx, by) = centre(a), centre(b)
    length = math.hypot(ax - bx, ay - by) or 1.0
    reach = math.hypot(b["box"][2] - b["box"][0], b["box"][3] - b["box"][1]) / 2
    start = reach + math.hypot((cols - 1) * pitch, (rows - 1) * pitch) / 2 + size
    d = start + along * max(0.0, length - start)
    cx, cy = bx + (ax - bx) * d / length, by + (ay - by) * d / length
    points = [(round(cx + (i % cols - (cols - 1) / 2) * pitch, 3), round(cy + (i // cols - (rows - 1) / 2) * pitch, 3))
              for i in range(count)]
    keep = size / 2 + clearance
    x0, y0, x1, y1 = board.board_rect
    for x, y in points:
        if not (x0 + keep <= x <= x1 - keep and y0 + keep <= y <= y1 - keep):
            return []
        for p in board.pads:
            left, top, right, bottom = p["box"]
            if math.hypot(max(left - x, 0, x - right), max(top - y, 0, y - bottom)) < keep:
                return []
    return points


def _options(board, w: Dict[str, Any], rules_mm: Dict[str, float], rise_c: float) -> List[Dict[str, Any]]:
    """What to try for one load, smallest first: {pours, vias}."""
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    a, b = pads[w["from"]], pads[w["to"]]

    def one(layer, first, second, margin, suffix=""):
        return {"name": w["name"] + suffix, "net": w["net"], "layer": layer,
                "polygon": outline(first, second, w["width_mm"] * margin)}

    if len(w["layers"]) == 1:
        return [{"pours": [one(w["layers"][0], a, b, m)], "vias": []} for m in MARGINS]
    size, drill = rules_mm["via_diameter"], rules_mm["via_drill"]
    count = math.ceil(w["current_a"] / current.via_current(drill, rise_c))
    found = []
    for along in ALONG:
        points = via_array(board, a, b, count, size, rules_mm["clearance"], along)
        if not points:
            continue
        box = (min(x for x, _ in points) - size / 2, min(y for _, y in points) - size / 2,
               max(x for x, _ in points) + size / 2, max(y for _, y in points) + size / 2)
        array = {"box": box}
        vias = [{"net": w["net"], "at": list(at), "size": size, "drill": drill, "layers": ["F.Cu", "B.Cu"]}
                for at in points]
        found += [{"pours": [one(w["layers"][0], a, array, m), one(w["layers"][1], array, b, m, " (2)")],
                   "vias": vias} for m in MARGINS]
    return found


def add(project_dir: Path, dry_run: bool = False, min_width_mm: float = TRACK_UP_TO_MM) -> Tuple[Findings, Dict[str, Any]]:
    try:
        job = commands.Job(project_dir)
        cfg = settings.load(job.project, job.board)
        outer_oz = float(rules.load(job.project, layers=job.layers).copper_oz)
    except select.SettingsError as e:
        return commands._settings_findings(e), {}
    except settings.SettingsError as e:
        return [finding("sim.toml", "SIM_SETTINGS_INVALID", "your_call", p) for p in e.problems], {}
    except rules.PackError as e:
        raise MissingInput(str(e))
    wanted, findings = plan(job.board, cfg["loads"], job.cfg["temp_rise_c"], outer_oz, min_width_mm)
    info: Dict[str, Any] = {"pours": [], "written": False}
    if not wanted:
        return findings + [finding("", "NO_POURS_NEEDED", "suggested",
                                   f"No load in sim.toml needs more than {min_width_mm:g} mm of copper.")], info

    before = {e["message"] for e in job.check()[0]}
    options = [_options(job.board, w, job.rules, job.cfg["temp_rise_c"]) for w in wanted]
    there = [(v["net_name"], v["at"]) for v in job.board.vias]

    def new(via):  # a second run must not drill the same holes again
        return not any(net == via["net"] and math.dist(at, via["at"]) < 0.05 for net, at in there)

    def passes(filled, w):
        if len(w["layers"]) == 1:
            return bool(pour.wide_path(filled, w["from"], w["to"], w["width_mm"], w["layers"][0]))
        across = current.crossing(filled, w, job.cfg["temp_rise_c"], outer_oz)
        return bool(across and across["enough"])

    def fill(choice):  # choice[i] is the option tried for wanted[i], or None to leave it out
        chosen = [options[i][k] for i, k in enumerate(choice) if k is not None]
        shutil.copy2(job.pcb, job.copy)
        job.edit("pours", pours=[p for o in chosen for p in o["pours"]],
                 vias=[v for o in chosen for v in o["vias"] if new(v)], lock=True)
        filled = Board(job.copy)
        return [k is not None and passes(filled, w) for w, k in zip(wanted, choice)]

    choice = [0 if o else None for o in options]
    good = fill(choice)
    while True:
        retry = [i for i, ok in enumerate(good) if not ok and choice[i] is not None and choice[i] + 1 < len(options[i])]
        if not retry:
            break
        for i in retry:
            choice[i] += 1
        good = fill(choice)
    if not all(good):  # take the useless pours out again, then judge the rest without them
        choice = [k if ok else None for k, ok in zip(choice, good)]
        good = fill(choice)
    for w, ok in zip(wanted, good):
        if not ok:
            through = " and an array of vias" if len(w["layers"]) > 1 else ""
            findings.append(finding(w["net"], "POUR_NOT_ENOUGH", "your_call",
                                    f"No pour{through} found that gives {w['from']} -> {w['to']} its "
                                    f"{w['width_mm']:.2f} mm: move the parts closer or draw the copper by hand."))

    new_errors = [e for e in job.check()[0] if e["message"] not in before]
    done = [(w, options[i][choice[i]]) for i, (w, ok) in enumerate(zip(wanted, good)) if ok]
    if done and not new_errors:  # what a preview draws and accepting it adds
        info["copper"] = {"tracks": [], "pours": [p for _, o in done for p in o["pours"]],
                          "vias": [v for _, o in done for v in o["vias"] if new(v)]}
    info["pours"] = [dict({k: w[k] for k in ("from", "to", "net", "width_mm")}, layer=" and ".join(w["layers"]),
                          vias=len(o["vias"])) for w, o in done]
    for w, o in done:
        through = f" joined by {len(o['vias'])} vias" if o["vias"] else ""
        findings.append(finding(w["net"], "POUR_ADDED", "suggested",
                                f"{'Would add' if dry_run else 'Added'} a pour on {' and '.join(w['layers'])}{through} "
                                f"for {w['from']} -> {w['to']} at {w['current_a']:g} A, at least {w['width_mm']:.2f} mm "
                                f"wide. Pads join it solid, so they need more heat to solder."))
    findings += new_errors
    if done and not (new_errors or dry_run):
        job.write()
        info["written"] = True
    return findings, info
