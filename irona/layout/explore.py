"""`irona search`: try many placements of a board, route the most promising ones with the usual routers, and rank
what came out. The project's board is only read; every layout is a full project copy under the output folder."""

import heapq
import json
import math
import os
import random
import shutil
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona import kicad_cli
from irona.board import Board
from irona.contract import MissingInput, finding, scratch_dir
from irona.layout import place, search
from irona.layout.commands import Findings, _project, _run_script, scene
from irona.route import commands as route, select
from irona.sim import copper, settings as sim_settings

COPPER_OHM_MM = 1.72e-5
MARKER = ".irona-search"
# What the ranking is made of: each measure is compared with Irona's own placement, routed the same way.
WEIGHTS = {"loop_mm": 0.35, "switch_mm": 0.20, "critical_mm": 0.15, "drop_mv": 0.15, "total_mm": 0.10, "vias": 0.05}
SPACINGS = (0.0, 0.2, 0.4, 0.8)  # extra room around each part, mm


def score(measures: Dict[str, Any], base: Dict[str, Any]) -> float:
    """1.00 is as good as the baseline, lower is better. A measure that either side lacks counts as equal."""
    total = 0.0
    for key, weight in WEIGHTS.items():
        value, ref = measures.get(key), base.get(key)
        floor = 2.0 if key == "vias" else 0.5  # so that nought against nearly nought is not a huge ratio
        total += weight * ((value + floor) / (ref + floor) if value is not None and ref is not None else 1.0)
    return round(total, 3)


def switch_nets(components: List[dict]) -> List[str]:
    """Nets between an inductor and a chip (more than two pins): the ones that switch."""
    on_inductor = {n for c in components if c["ref"].startswith("L") for n in c["pins"].values()}
    on_chip = {n for c in components if len(c["pins"]) > 2 for n in c["pins"].values()}
    return sorted(on_inductor & on_chip)


def _length(tracks) -> float:
    return sum(math.dist(t["start"], t["end"]) for t in tracks)


def path_ohms(board, source: str, load: str) -> Optional[float]:
    """Resistance of the easiest way through the tracks from pad `source` to pad `load` (REF.PAD), 1 oz copper.
    Pours and parallel routes are ignored, so the real resistance is no higher. None when the tracks do not join."""
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    if source not in pads or load not in pads:
        return None
    net = pads[source]["net_name"]
    tracks = [t for t in board.tracks if t["net_name"] == net]
    links: Dict[Any, List[Tuple[float, Any]]] = {}

    def join(a, b, ohms: float = 0.0) -> None:
        links.setdefault(a, []).append((ohms, b))
        links.setdefault(b, []).append((ohms, a))

    def point(layer, xy):
        return layer, round(xy[0], 3), round(xy[1], 3)

    ends = [point(t["layer"], t[e]) for t in tracks for e in ("start", "end")]
    for via in (v for v in board.vias if v["net_name"] == net):
        hole = ("via", via["at"])
        for layer in via["copper_layers"]:
            join(hole, point(layer, via["at"]))
            ends.append(point(layer, via["at"]))
    for t in tracks:  # a track may be joined part way along, so cut it at every end that lies on it
        (ax, ay), (bx, by) = t["start"], t["end"]
        length = math.dist(t["start"], t["end"])
        cuts = [(0.0, point(t["layer"], t["start"])), (length, point(t["layer"], t["end"]))]
        for end in ends:
            layer, x, y = end
            along = ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / (length or 1.0)
            if layer == t["layer"] and 0 < along < length \
                    and abs((x - ax) * (by - ay) - (y - ay) * (bx - ax)) / length < 0.002:
                cuts.append((along, end))
        cuts.sort(key=lambda c: c[0])
        for (d0, a), (d1, b) in zip(cuts, cuts[1:]):
            join(a, b, COPPER_OHM_MM * (d1 - d0) / (t["width_mm"] * copper.COPPER_MM))
    for name, pad in pads.items():
        if pad["net_name"] == net:
            x0, y0, x1, y1 = pad["box"]
            for end in ends:
                if end[0] in pad["copper_layers"] and x0 <= end[1] <= x1 and y0 <= end[2] <= y1:
                    join(("pad", name), end)

    best = {("pad", source): 0.0}
    queue = [(0.0, 0, ("pad", source))]
    count = 0
    while queue:
        ohms, _, node = heapq.heappop(queue)
        if node == ("pad", load):
            return ohms
        if ohms > best[node]:
            continue
        for step, other in links.get(node, []):
            if ohms + step < best.get(other, math.inf):
                best[other] = ohms + step
                count += 1
                heapq.heappush(queue, (ohms + step, count, other))
    return None


def measure(project: Path, pcb: Path, data: Dict[str, Any], critical: List[str], loop_mm: float) -> Dict[str, Any]:
    board = Board(pcb)
    try:
        loads = sim_settings.load(project, board)["loads"]
    except (MissingInput, sim_settings.SettingsError):
        loads = []
    drops = [(path_ohms(board, x["from"], x["to"]), x["current_a"]) for x in loads]
    # all of them or none: a worst case taken over only some paths would flatter the layout
    drop = max(r * amps * 1000 for r, amps in drops) if drops and all(r is not None for r, _ in drops) else None
    switching = switch_nets(data["components"])
    return {"loop_mm": round(loop_mm, 2),
            "switch_mm": round(_length(t for t in board.tracks if t["net_name"] in switching), 2),
            "critical_mm": round(_length(t for t in board.tracks if t["net_name"] in critical), 2),
            "drop_mv": None if drop is None else round(drop, 2),
            "total_mm": round(_length(board.tracks), 2), "vias": len(board.vias)}


def current_loop(items: List[place.Item], pcb: Path, hot_loop: List[str]) -> float:
    """The power-loop measure for a board as it stands."""
    positions = {fp["ref"]: (fp["at"][0], fp["at"][1], fp["angle"]) for fp in Board(pcb).footprints}
    return search.loop_length(items, positions, hot_loop)


def _one(task) -> Optional[Tuple[float, search.Positions]]:
    """One restart of the search (runs in a worker process)."""
    number, seed, sc, baseline, zone_nets, critical, steps = task
    rng = random.Random(f"{seed}:{number}")
    ax0, ay0 = sc.area[0], sc.area[1]
    fixed = {r: (x + ax0, y + ay0, a) for r, (x, y, a) in sc.where.fixed.items()}
    keep = [(k[0] + ax0, k[1] + ay0, k[2] + ax0, k[3] + ay0) for k in sc.cfg.keepouts]
    spacing = rng.choice(SPACINGS)
    space = search.Space(sc.items, sc.area, keep + sc.obstacles, sc.edges, sc.where.halo_mm, sc.where.edge, fixed,
                         spacing)
    start = space.scatter(baseline, rng) if number % 4 else dict(baseline)
    if start is None:
        return None
    nets = {n for i in sc.items for n in i.nets.values()}
    plain = {n: search.CRITICAL_WEIGHT if n in critical else 1.0 for n in nets}
    jittered = {n: w * rng.uniform(0.5, 2.0) for n, w in plain.items()}
    hot = sc.where.hot_loop
    _, found = search.anneal(space, start, lambda p: search.estimate(sc.items, p, hot, zone_nets, jittered), rng, steps)
    return search.estimate(sc.items, found, hot, zone_nets, plain), found


def _copy_project(project: Path, dest: Path) -> None:
    """The project without its output folder; only ever into a folder this run makes."""
    shutil.copytree(project, dest, ignore=shutil.ignore_patterns("irona-out", "*.lck", "*-backups"))


def _layout(number: int, positions: search.Positions, project: Path, bare: Path, out: Path,
            data, critical, sc) -> Dict[str, Any]:
    folder = out / f"{number:02d}"
    result: Dict[str, Any] = {"layout": number, "folder": folder.name, "ok": False}
    try:
        _copy_project(project, folder)
        work = scratch_dir("irona-search-")
        for f in bare.parent.glob("*.kicad_*"):
            shutil.copy2(f, work / f.name)
        placed = work / "placed" / bare.name
        placed.parent.mkdir()
        _run_script({"mode": "place", "board": str(work / bare.name), "out": str(placed),
                     "moves": {r: list(p) for r, p in positions.items()}}, work)
        pcb = folder / bare.name
        shutil.copy2(placed, pcb)
        for step in (route.route_critical, route.route_auto):
            _, info = step(folder)
            if not info.get("written") and info.get("nets") != []:
                result["why"] = f"{step.__name__} did not write a board"
                return result
        errors, unrouted = route.Job(folder).check()
        result.update(measure(folder, pcb, data, critical,
                              search.loop_length(sc.items, positions, sc.where.hot_loop)))
        result.update(errors=len(errors), unrouted=len(unrouted), ok=not errors and not unrouted)
        shutil.rmtree(folder / "irona-out", ignore_errors=True)  # the routers' backups of the copy
        (folder / "layout.svg").write_text(picture(pcb), encoding="utf-8")
    except Exception as e:  # one layout that breaks a tool must not lose the others
        result["why"] = f"{type(e).__name__}: {e}"[:300]
    return result


def picture(pcb: Path) -> str:
    """The board's outline, pads, tracks and vias as SVG. Copper pours are left out so that routes can be seen."""
    board = Board(pcb)
    x0, y0, x1, y1 = board.board_rect
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0 - 1} {y0 - 1} {x1 - x0 + 2} {y1 - y0 + 2}" '
           f'width="{(x1 - x0 + 2) * 12:g}" height="{(y1 - y0 + 2) * 12:g}">',
           f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="#10261c" stroke="#d8c25a" '
           f'stroke-width="0.2"/>']
    for layer, colour in (("B.Cu", "#4a7fd0"), ("F.Cu", "#d0574a")):
        out += [f'<line x1="{t["start"][0]}" y1="{t["start"][1]}" x2="{t["end"][0]}" y2="{t["end"][1]}" '
                f'stroke="{colour}" stroke-width="{t["width_mm"]}" stroke-linecap="round" opacity="0.9"/>'
                for t in board.tracks if t["layer"] == layer]
    for p in board.pads:
        a, b, c, d = p["box"]
        out.append(f'<rect x="{a}" y="{b}" width="{c - a}" height="{d - b}" fill="#c9a44c" opacity="0.85"/>')
    out += [f'<circle cx="{v["at"][0]}" cy="{v["at"][1]}" r="{v["size"] / 2}" fill="#e8e8e8"/>'
            f'<circle cx="{v["at"][0]}" cy="{v["at"][1]}" r="{v["drill"] / 2}" fill="#10261c"/>' for v in board.vias]
    out += [f'<text x="{fp["at"][0]}" y="{fp["at"][1] + 0.4}" font-size="1.2" font-family="sans-serif" '
            f'text-anchor="middle" fill="#fff">{fp["ref"]}</text>' for fp in board.footprints]
    return "\n".join(out + ["</svg>"])


def rank(results: List[Dict[str, Any]], base: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Fully routed layouts without DRC errors first, best score first; the rest after them."""
    for r in results:
        if "total_mm" in r:
            r["score"] = score(r, base)
    return sorted(results, key=lambda r: (not r["ok"], r.get("score", math.inf), r["layout"]))


def _report(ranked, current, keep, tried, routed) -> str:
    head = ("| Layout | Score | Power loop mm | Switch node mm | Critical copper mm | Worst drop mV | All copper mm "
            "| Vias | DRC errors | Unrouted |\n|" + " --- |" * 10)
    def row(name, r):
        cells = [name, r.get("score"), r.get("loop_mm"), r.get("switch_mm"), r.get("critical_mm"), r.get("drop_mv"),
                 r.get("total_mm"), r.get("vias"), r.get("errors"), r.get("unrouted")]
        return "| " + " | ".join("-" if c is None else str(c) for c in cells) + " |"
    lines = ["# Layout search", "",
             f"{tried} placements searched, {routed} routed, {sum(r['ok'] for r in ranked)} of those complete with no "
             "DRC errors. Score 1.00 is Irona's own placement (layout 00); lower is better.", "", head]
    if current:
        lines.append(row("current board", current))
    shown = ranked[:keep] + [r for r in ranked[keep:] if r["layout"] == 0]
    lines += [row(f"{r['layout']:02d}" + (" (Irona)" if r["layout"] == 0 else ""), r) for r in shown]
    weights = ", ".join(f"{k} {v:.0%}" for k, v in WEIGHTS.items())
    return "\n".join(lines + ["", f"Score weights: {weights}.", "",
                              "Open `NN/*.kicad_pcb` for any layout, or `NN/layout.svg` to look at it."]) + "\n"


def run(project_dir: Path, candidates: int = 40, pool: int = 0, keep: int = 5, jobs: int = 0, seed: int = 1,
        steps: int = 6000, out: Optional[Path] = None) -> Tuple[Findings, Dict[str, Any]]:
    project, name, data = _project(project_dir)
    pcb = project / f"{name}.kicad_pcb"
    if not pcb.exists():
        raise MissingInput(f"{pcb} not found: run `irona board init` first")
    if min(candidates, keep, steps) < 1 or pool < 0 or jobs < 0:
        raise MissingInput("--candidates, --keep and --steps must be 1 or more")
    jobs = jobs or os.cpu_count() or 1
    pool = max(pool or 4 * candidates, candidates)
    out = Path(out).resolve() if out else project / "irona-out" / "layout-search"
    if out.exists() and any(out.iterdir()) and not (out / MARKER).exists():
        raise MissingInput(f"{out} exists and is not an earlier search; choose another folder")
    if (out == project or out in project.parents
            or (project in out.parents and out.relative_to(project).parts[0] != "irona-out")):
        raise MissingInput("--dir must be under the project's irona-out folder or outside the project")

    job = route.Job(project)  # reads the settings and makes a scratch copy of the board
    job.edit("clean", remove="all")
    bare = job.copy
    sc = scene(project, bare, data)
    if isinstance(sc, list):
        return sc, {}
    critical = select.critical_nets(data["components"], job.currents, sc.where.hot_loop, job.zone_nets,
                                    job.cfg["critical"], job.cfg["min_current_a"])
    first = place.place(sc.items, sc.area, sc.supplies, sc.where, keepouts=sc.cfg.keepouts, obstacles=sc.obstacles,
                        edges=sc.edges)
    if first.unplaced:
        return [finding(r, "PLACE_NO_ROOM", "your_call", "No free position inside the outline.")
                for r in first.unplaced], {}

    tasks = [(i, seed, sc, first.positions, job.zone_nets, critical, steps) for i in range(pool)]
    with ProcessPoolExecutor(max_workers=jobs) as workers:
        found = [f for f in workers.map(_one, tasks) if f]
    chosen = [first.positions] + [p for _, p in search.pick(found, candidates)]

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / MARKER).write_text("made by `irona search`; a later search replaces this folder\n", encoding="utf-8")
    with ThreadPoolExecutor(max_workers=jobs) as workers:  # the work is in KiCad and router processes
        results = list(workers.map(
            lambda np: _layout(np[0], np[1], project, bare, out, data, critical, sc), enumerate(chosen)))

    base = results[0] if "total_mm" in results[0] else next((r for r in results if r["ok"]), {})
    ranked = rank(results, base)
    current = None
    if Board(pcb).tracks:
        current = measure(project, pcb, data, critical, current_loop(sc.items, pcb, sc.where.hot_loop))
        errors, unrouted = route.Job(project).check()
        current.update(errors=len(errors), unrouted=len(unrouted), score=score(current, base))
        (out / "current.svg").write_text(picture(pcb), encoding="utf-8")

    (out / "results.json").write_text(json.dumps(
        {"seed": seed, "searched": len(found), "current": current, "layouts": ranked}, indent=1), encoding="utf-8")
    (out / "report.md").write_text(_report(ranked, current, keep, len(found), len(results)), encoding="utf-8")
    good = [r for r in ranked if r["ok"]]
    findings = [finding(r["folder"], "LAYOUT_FOUND", "suggested",
                        f"score {r['score']}: power loop {r['loop_mm']} mm, {r['total_mm']} mm of track, "
                        f"{r['vias']} vias") for r in good[:keep]]
    if not good:
        findings = [finding("", "NO_LAYOUT", "your_call",
                            f"None of the {len(results)} layouts routed completely without DRC errors; see {out}.")]
    return findings, {"searched": len(found), "routed": len(results), "complete": len(good),
                      "report": str(out / "report.md")}
