"""`irona route pours`: a copper pour for each current path of sim.toml that is too heavy for a track.

Each pour is a convex outline round the path's two pads on one outer layer, filled by KiCad, and kept only if
`sim current`'s own test finds a wide enough path through the fill. Run it before routing: the routers then treat the
net as a plane."""

from pathlib import Path
from typing import Any, Dict, List, Tuple

from irona import rules
from irona.board import Board, convex_hull
from irona.contract import MissingInput, finding
from irona.route import commands, select
from irona.sim import pour, settings

Findings = List[Dict[str, Any]]
TRACK_UP_TO_MM = 1.0  # narrower than this, a track does the job
MARGINS = (0.75, 1.25, 2.0)  # outline margin round the pads, as a share of the width needed; tried in turn
PREFIX = "irona-pour "


def outline(a: Dict[str, Any], b: Dict[str, Any], margin: float) -> List[Tuple[float, float]]:
    """The convex outline of two pads' boxes, each grown by `margin`."""
    points = []
    for p in (a, b):
        x0, y0, x1, y1 = p["box"]
        points += [(x, y) for x in (x0 - margin, x1 + margin) for y in (y0 - margin, y1 + margin)]
    return convex_hull(points)


def plan(board, loads: List[Dict[str, Any]], rise_c: float, outer_oz: float,
         min_width_mm: float) -> Tuple[List[Dict[str, Any]], Findings]:
    """The pours wanted, before their size is known to be enough."""
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    wanted, findings = [], []
    for x in loads:
        need = select.width_for(x["current_a"], rise_c, outer_oz)
        if need <= min_width_mm:
            continue
        ends = [pads[x["from"]], pads[x["to"]]]
        layer = next((name for name in ("F.Cu", "B.Cu") if all(name in p["copper_layers"] for p in ends)), None)
        if layer is None:
            findings.append(finding(x["net"], "POUR_TWO_LAYERS", "your_call",
                                    f"{x['from']} and {x['to']} are on different layers and need {need:.2f} mm: "
                                    f"draw this copper and its vias by hand."))
            continue
        wanted.append(dict(x, layer=layer, width_mm=need, name=f"{PREFIX}{x['from']} {x['to']}"))
    return wanted, findings


def _spec(board, wanted, factors) -> List[Dict[str, Any]]:
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    return [{"name": w["name"], "net": w["net"], "layer": w["layer"],
             "polygon": outline(pads[w["from"]], pads[w["to"]], w["width_mm"] * factor)}
            for w, factor in zip(wanted, factors)]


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
    factors = [MARGINS[0]] * len(wanted)

    def fill():
        job.edit("pours", pours=_spec(job.board, wanted, factors))
        filled = Board(job.copy)
        return [bool(pour.wide_path(filled, w["from"], w["to"], w["width_mm"], w["layer"])) for w in wanted]

    good = fill()
    for margin in MARGINS[1:]:
        if all(good):
            break
        factors = [f if ok else margin for f, ok in zip(factors, good)]
        good = fill()
    failed = [w for w, ok in zip(wanted, good) if not ok]
    if failed:  # take the useless pours out again, then judge the rest without them
        factors = [f for f, ok in zip(factors, good) if ok]
        wanted = [w for w, ok in zip(wanted, good) if ok]
        good = fill()
        failed += [w for w, ok in zip(wanted, good) if not ok]
    for w in failed:
        findings.append(finding(w["net"], "POUR_NOT_ENOUGH", "your_call",
                                f"No pour found that gives {w['from']} -> {w['to']} its {w['width_mm']:.2f} mm: move "
                                f"the parts closer or draw the copper by hand."))

    new_errors = [e for e in job.check()[0] if e["message"] not in before]
    done = [w for w, ok in zip(wanted, good) if ok]
    info["pours"] = [{k: w[k] for k in ("from", "to", "net", "layer", "width_mm")} for w in done]
    for w in done:
        findings.append(finding(w["net"], "POUR_ADDED", "suggested",
                                f"{'Would add' if dry_run else 'Added'} a pour on {w['layer']} for {w['from']} -> "
                                f"{w['to']} at {w['current_a']:g} A, at least {w['width_mm']:.2f} mm wide. Pads "
                                f"join it solid, so they need more heat to solder."))
    findings += new_errors
    if done and not (new_errors or dry_run):
        job.write()
        info["written"] = True
    return findings, info
