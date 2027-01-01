"""`irona search`: try many placements of a board, route the most promising ones with the usual routers, and rank
what came out. The project's board is only read; every layout is a full project copy under the output folder."""

import json
import math
import os
import random
import re
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from irona import kicad_cli, rules
from irona.board import Board
from irona.contract import MissingInput, finding, scratch_dir
from irona.layout import place, search
from irona.layout.commands import Findings, _project, _run_script, scene
from irona.route import commands as route, fanout, heavy, pours, select
from irona.sim import copper, current, loop, settings as sim_settings
from irona.sim.paths import COPPER_OHM_MM, path_ohms, poured_ohms

MARKER = ".irona-search"
# What the ranking is made of: each measure is compared with Irona's own placement, routed the same way.
WEIGHTS = {"loop_mm": 0.15, "loop_nh": 0.15, "switch_mm": 0.15, "cap_mm": 0.15, "area_mm2": 0.10, "critical_mm": 0.10, "drop_mv": 0.10,
           "total_mm": 0.05, "vias": 0.05}
SWITCH_ROUTED_MM = 14.0  # routed switch-node copper no layout may exceed
HEAVY_MM = 0.25          # a current path that needs more than this is laid before the routers run
WIDEST_MM = 1.5          # the most a track is widened to meet a voltage-drop limit
ROUTE_PASSES = 100       # Freerouting stops at 20 by default, which leaves STM32 signal lines open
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
    """Nets between an inductor and a chip that have no capacitor to ground: the ones that switch."""
    return sorted(search.switching([place.Item(c["ref"], (0, 0, 0, 0), {p: (0.0, 0.0) for p in c["pins"]},
                                               dict(c["pins"])) for c in components]))


def _length(tracks) -> float:
    return sum(math.dist(t["start"], t["end"]) for t in tracks)


def warming(watts: float, area_mm2: float, convection: float = 15.0) -> float:
    return watts / (convection * 2 * area_mm2 * 1e-6)


def heat(project: Path, board) -> Tuple[float, float]:
    """(the parts' power in watts, the convection figure) from sim.toml; no power when there is no such file."""
    try:
        cfg = sim_settings.load(project, board)
    except (MissingInput, sim_settings.SettingsError):
        return 0.0, 15.0
    return sum(float(p.get("power_w", 0)) for p in cfg["parts"].values()), float(cfg["convection_w_m2k"])


def rise_c(project: Path, board) -> Optional[float]:
    """A rough figure for how much warmer than the air the board runs: the parts' power leaving evenly from both
    faces. It says how a smaller board compares, not what the chip will reach."""
    watts, convection = heat(project, board)
    x0, y0, x1, y1 = board.board_rect
    return warming(watts, (x1 - x0) * (y1 - y0), convection) if watts else None


def widths_for_drop(board, loads: List[Dict[str, Any]]) -> Dict[str, float]:
    """net -> the track width, mm, that keeps each of its current paths inside the path's voltage-drop limit, taking a
    route a quarter longer than the straight horizontal and vertical distance between the two pads."""
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    out: Dict[str, float] = {}
    for load in loads:
        a, b = pads[load["from"]], pads[load["to"]]
        length = 1.25 * (abs(a["at"][0] - b["at"][0]) + abs(a["at"][1] - b["at"][1]))
        width = COPPER_OHM_MM * length * load["current_a"] / (copper.COPPER_MM * 0.8 * load["max_drop_mv"] / 1000)  # aim a fifth inside the limit
        out[a["net_name"]] = max(out.get(a["net_name"], 0.0), min(WIDEST_MM, math.ceil(width * 20) / 20))
    return out


def _loads(project: Path, board) -> List[Dict[str, Any]]:
    try:
        return sim_settings.load(project, board)["loads"]
    except (MissingInput, sim_settings.SettingsError):
        return []


def _copper(project: Path, board) -> Tuple[float, float, float]:
    """(allowed temperature rise, outer copper oz, inner copper oz) for the current check."""
    rs = rules.load(project, layers=len(board.copper_layers))
    return (select.load_settings(project)["temp_rise_c"], float(rs.copper_oz),
            float(rs.config.get("inner_copper_oz", current.INNER_OZ)))


def widths_for_current(project: Path, board, loads: List[Dict[str, Any]]) -> Dict[str, float]:
    """net -> the track width its load current needs, up to the widest a track is made here."""
    rise, oz, _ = _copper(project, board)
    pads = {f"{p['fp_ref']}.{p['num']}": p for p in board.pads}
    out: Dict[str, float] = {}
    for load in loads:
        net = pads[load["from"]]["net_name"]
        width = min(WIDEST_MM, math.ceil(select.width_for(load["current_a"], rise, oz) * 20) / 20)
        out[net] = max(out.get(net, 0.0), width)
    return out


def _widen(folder: Path, pcb: Path) -> None:
    """Gives the copy's nets the widths their drop limits and currents need, as net classes in its project file,
    before it is routed."""
    board = Board(pcb)
    loads = _loads(folder, board)
    need = widths_for_drop(board, loads)
    for net, width in widths_for_current(folder, board, loads).items():
        need[net] = max(need.get(net, 0.0), width)
    pro = pcb.with_suffix(".kicad_pro")
    data = json.loads(pro.read_text(encoding="utf-8")) if pro.exists() else {}
    nets = data.setdefault("net_settings", {})
    classes = nets.setdefault("classes", [])
    default = next((c for c in classes if c.get("name") == "Default"), {})
    assigned = nets.get("netclass_assignments") or {}
    for net, width in need.items():
        if width > float(default.get("track_width") or 0.25):
            name = f"drop_{net}"
            classes[:] = [c for c in classes if c.get("name") != name]  # a board built before has it already
            classes.append(dict(default, name=name, track_width=width))
            had = assigned.get(net) or []
            had = [had] if isinstance(had, str) else list(had)
            assigned[net] = [n for n in had if n != name] + [name]
    nets["netclass_assignments"] = assigned
    pro.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def load_ohms(project: Path, board, load: Dict[str, Any]) -> Optional[float]:
    """The resistance of one current path: through its tracks, else through the pour that carries it."""
    ohms = path_ohms(board, load["from"], load["to"])
    if ohms is None and any(z["filled"] for z in board.zones):
        rise, oz, _ = _copper(project, board)
        width = select.width_for(load["current_a"], rise, oz)
        ohms = poured_ohms(board, load["from"], load["to"], width)
    return ohms


def over(project: Path, pcb: Path, switch_mm: float, converter_mm: float) -> List[str]:
    """The hard limits a routed layout breaks, in words; empty when it meets them all."""
    board = Board(pcb)
    out = []
    for load in _loads(project, board):
        ohms = load_ohms(project, board, load)
        drop = None if ohms is None else ohms * load["current_a"] * 1000
        if drop is None:
            out.append(f"drop {load['from']}-{load['to']} unknown")
        elif drop > load["max_drop_mv"]:
            out.append(f"drop {load['from']}-{load['to']} {drop:.0f} > {load['max_drop_mv']:g} mV")
    loads = _loads(project, board)
    if loads:
        rise, outer, inner = _copper(project, board)
        for f in current.check(board, loads, rise, outer, inner)[0]:
            if f["bucket"] == "your_call":
                out.append(f"current on {f['ref']} ({f['code'][len('CURRENT_'):].lower().replace('_', ' ')})")
    if switch_mm > SWITCH_ROUTED_MM:
        out.append(f"switch node {switch_mm:g} > {SWITCH_ROUTED_MM:g} mm")
    if converter_mm > 0.05:
        out.append(f"supply parts {converter_mm:.1f} mm too far apart")
    return out


def measure(project: Path, pcb: Path, data: Dict[str, Any], critical: List[str], items: List[place.Item],
            hot_loop: List[str], positions: Optional[search.Positions] = None) -> Dict[str, Any]:
    board = Board(pcb)
    if positions is None:  # the board as it stands
        positions = {fp["ref"]: (fp["at"][0], fp["at"][1], fp["angle"]) for fp in board.footprints}
    x0, y0, x1, y1 = board.board_rect
    rise = rise_c(project, board)
    try:
        loads = sim_settings.load(project, board)["loads"]
    except (MissingInput, sim_settings.SettingsError):
        loads = []
    drops = [(load_ohms(project, board, x), x["current_a"]) for x in loads]
    # all of them or none: a worst case taken over only some paths would flatter the layout
    drop = max(r * amps * 1000 for r, amps in drops) if drops and all(r is not None for r, _ in drops) else None
    switching = switch_nets(data["components"])
    nh = loop.loop_nh(board, hot_loop[0]) if hot_loop else None  # the smallest capacitor is listed first
    return {"loop_nh": None if nh is None else round(nh, 2), "size_mm": [round(x1 - x0, 1), round(y1 - y0, 1)], "area_mm2": round((x1 - x0) * (y1 - y0), 1),
            "rise_c": None if rise is None else round(rise, 1),
            "loop_mm": round(search.loop_length(items, positions, hot_loop), 2),
            "cap_mm": round(search.cap_length(items, positions, hot_loop), 2),
            "switch_mm": round(_length(t for t in board.tracks if t["net_name"] in switching), 2),
            "critical_mm": round(_length(t for t in board.tracks if t["net_name"] in critical), 2),
            "drop_mv": None if drop is None else round(drop, 2),
            "total_mm": round(_length(board.tracks), 2), "vias": len(board.vias)}


def _one(task) -> Optional[Tuple[float, search.Positions]]:
    """One restart of the search (runs in a worker process)."""
    number, seed, sc, baseline, zone_nets, critical, steps = task
    rng = random.Random(f"{seed}:{number}")
    ax0, ay0 = sc.area[0], sc.area[1]
    fixed = {r: (x + ax0, y + ay0, a) for r, (x, y, a) in sc.where.fixed.items()}
    keep = [(k[0] + ax0, k[1] + ay0, k[2] + ax0, k[3] + ay0) for k in sc.cfg.keepouts]
    spacing = rng.choice(SPACINGS)
    space = search.Space(sc.items, sc.area, keep + sc.obstacles, sc.edges, sc.where.halo_mm, sc.where.edge, fixed,
                         spacing, sc.apart)
    usable = not number % 4 and all(space.fits(r, p, baseline) for r, p in baseline.items() if r not in space.fixed)
    start = dict(baseline) if usable else None
    for _ in range(25):  # on a tight board most random throws leave some part without room
        start = start or space.scatter(baseline, rng)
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
        _widen(folder, pcb)
        planes = route.Job(folder).zone_nets  # ground vias are for these, not for the supply pours added next
        left = _heavy_paths(folder)
        if left:  # no room for a track that wide: a pour may still do
            pours.add(folder, min_width_mm=WIDEST_MM)
            stuck = _beyond_routers(folder, left)
            if stuck:  # routing the rest would be time spent on a layout that already fails
                result["why"] = f"no room for the wide copper of {', '.join(stuck)}"
                return result
        # ground vias go in first, while there is still room beside every pad; the routers then go round them
        for name, step in (("ground vias", lambda f: _ground_vias(f, planes)),
                           ("route critical", lambda f: route.route_critical(f, keep_locked=True)),
                           ("route auto", lambda f: route.route_auto(f, passes=ROUTE_PASSES))):
            _, info = step(folder)
            if not info.get("written") and info.get("nets") != []:
                result["why"] = f"{name} did not write a board"
                return result
        _join_tees(folder)
        _share_vias(folder)
        result["solid_pads"] = _solid_starved(folder)
        errors, unrouted = route.Job(folder).check()
        result.update(measure(folder, pcb, data, critical, sc.items, sc.where.hot_loop, positions))
        broken = over(folder, pcb, result["switch_mm"], search.over_limits(sc.items, positions, sc.where.hot_loop))
        result.update(errors=len(errors), unrouted=len(unrouted), over=broken,
                      ok=not errors and not unrouted and not broken)
        shutil.rmtree(folder / "irona-out", ignore_errors=True)  # the routers' backups of the copy
        (folder / "layout.svg").write_text(picture(pcb), encoding="utf-8")
    except Exception as e:  # one layout that breaks a tool must not lose the others
        result["why"] = f"{type(e).__name__}: {e}"[:300]
    return result


def _heavy_paths(folder: Path) -> List[str]:
    """Lays the current paths that need a wide track before anything else is routed; returns those it could not."""
    job = route.Job(folder)
    board = Board(job.copy)
    loads = _loads(folder, board)
    if not loads:
        return []
    rise, oz, _ = _copper(folder, board)
    widths, counts = {}, {}
    each = current.via_current(job.rules["via_drill"], rise)
    for load in loads:
        counts[load["from"], load["to"]] = math.ceil(load["current_a"] / each)
        need = math.ceil(select.width_for(load["current_a"], rise, oz) * 20) / 20
        if need > HEAVY_MM:
            widths[load["from"], load["to"]] = need
    via = {"size": job.rules["via_diameter"], "drill": job.rules["via_drill"], "count": counts}
    copper_to_add, failed = heavy.plan(board, loads, widths, _spacing(job), job.rules["edge_clearance"], via)
    if copper_to_add["tracks"]:
        job.edit("heavy", lock=True, **copper_to_add)
        job.write()
    return failed


def _beyond_routers(folder: Path, left: List[str]) -> List[str]:
    """Of the paths left without copper, those no router can finish: they need more than the widest track one lays,
    and no pour carries them."""
    board = Board(route.Job(folder).copy)
    rise, outer, inner = _copper(folder, board)
    return [name for load in _loads(folder, board)
            for name in [f"{load['from']} -> {load['to']}"]
            if name in left and select.width_for(load["current_a"], rise, outer) > WIDEST_MM
            and any(f["code"] != "CURRENT_OK" for f in current.check(board, [load], rise, outer, inner)[0])]


def _spacing(job):
    """The mm two nets must stay apart under the project's net classes, voltage and [[isolation]] rules."""
    return lambda a, b: max(job.ruleset.clearance_between(a, b, True), job.class_clearance(a), job.class_clearance(b))


def _ground_vias(folder: Path, nets: Optional[set] = None) -> Tuple[Findings, Dict[str, Any]]:
    """Locked vias from the pads of poured nets, before any net is routed."""
    job = route.Job(folder)
    copper, missed = fanout.fanout(Board(job.copy), job.zone_nets if nets is None else nets, job.rules,
                                   _spacing(job))
    if copper["vias"]:
        job.edit("fanout", lock=True, **copper)
        job.write()
    return [], {"written": True, "vias": len(copper["vias"]), "missed": missed}


def starved_pads(errors: Findings) -> List[Tuple[str, str]]:
    """(part, pad) for each pad KiCad says its pour reaches with too few thermal spokes."""
    # KiCad writes "Pad 4 [GND] of Y1 on F.Cu" for a surface pad and "PTH pad 4 [GND] of J4" for a through-hole one
    found = (re.search(r"[Pp]ad (\S+) \[[^\]]*\] of (\S+)", e["ref"]) for e in errors
             if e["code"] == "KICAD_STARVED_THERMAL")
    return sorted({(m.group(2), m.group(1)) for m in found if m})


def _join_tees(folder: Path) -> None:
    """A router may end a track on the middle of a long one, which KiCad reports as a loose end."""
    job = route.Job(folder)
    job.edit("tees", split_junctions=True)
    job.write()


def _share_vias(folder: Path) -> None:
    """Adds vias beside each one that would carry more of a load's current than it can by itself. The routers
    change layers with one via."""
    job = route.Job(folder)
    board = Board(job.copy)
    loads = _loads(folder, board)
    if not loads:
        return
    rise, _, _ = _copper(folder, board)
    added = False
    for load in loads:
        board = Board(job.copy)
        for via in copper.series_vias(board, load["from"], load["to"]):
            count = math.ceil(load["current_a"] / current.via_current(via["drill"], rise)) - 1
            if count < 1:
                continue
            found = fanout.beside(Board(job.copy), via, count, job.rules, _spacing(job))
            if found["vias"]:
                job.edit("shared", lock=True, **found)
                added = True
    if added:
        job.write()


def _solid_starved(folder: Path) -> List[str]:
    """Where a pour cannot reach a pad with two thermal spokes, join that pad to it solidly. The connection is
    better for current and heat, and harder to solder by hand, so the pads are named in the results."""
    job = route.Job(folder)
    joined: List[Tuple[str, str]] = []
    for _ in range(3):  # refilling the pour can leave another pad short
        pads = [p for p in starved_pads(job.check()[0]) if p not in joined]
        if not pads:
            break
        joined += pads
        job.edit("solid", solid_pads=joined)
    if joined:
        job.write()
    return [f"{ref}.{number}" for ref, number in sorted(joined)]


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


def _fixed_outline(sc) -> Optional[str]:
    """Why this board's outline cannot be redrawn smaller, if it cannot."""
    corners = {p for edge in sc.edges for p in edge}
    if len(sc.edges) != 4 or len(corners) != 4 or len({x for x, _ in corners}) != 2 or len({y for _, y in corners}) != 2:
        return "the outline is not a plain rectangle"
    if sc.obstacles or sc.cfg.keepouts:
        return "it has holes, keep-outs or parts that do not move"
    if sc.where.fixed:
        return "some parts are fixed in place"
    return None


def smallest_size(width: int, height: int, fits) -> Tuple[int, int]:
    """The smallest (width, height) in whole mm that `fits`, starting from one that does: the same shape as small as
    it will go, then each side on its own."""
    low, high = 0.0, 1.0
    while (high - low) * max(width, height) > 1:
        mid = (low + high) / 2
        low, high = (low, mid) if fits(round(width * mid), round(height * mid)) else (mid, high)
    w, h = round(width * high), round(height * high)
    trimmed = True
    while trimmed:
        trimmed = False
        if w > 1 and fits(w - 1, h):
            w, trimmed = w - 1, True
        if h > 1 and fits(w, h - 1):
            h, trimmed = h - 1, True
    return w, h


def _resized(bare: Path, sc, width: float, height: float) -> Path:
    """A copy of the stripped board with a `width` x `height` outline, its copper pours drawn to match."""
    work = scratch_dir("irona-size-")
    for f in bare.parent.glob("*.kicad_*"):
        shutil.copy2(f, work / f.name)
    out = work / "resized" / bare.name
    out.parent.mkdir()
    x0, y0 = sc.area[0], sc.area[1]
    _run_script({"mode": "resize", "board": str(work / bare.name), "out": str(out),
                 "outline": [x0, y0, x0 + width, y0 + height]}, work)
    shutil.copy2(out, work / bare.name)
    return work / bare.name


def _search(workers, sc, baseline, zone_nets, critical, pool: int, seed: int, steps: int):
    tasks = [(i, seed, sc, baseline, zone_nets, critical, steps) for i in range(pool)]
    return [f for f in workers.map(_one, tasks) if f]


def _shrink(project: Path, bare: Path, out: Path, data, sc, baseline, zone_nets, critical, seed: int, steps: int,
            jobs: int, watts: float, max_rise: float) -> Tuple[Tuple[int, int], List[Dict[str, Any]]]:
    """The smallest outline on which some layout routes completely, and what was tried on the way."""
    tried: Dict[Tuple[int, int], bool] = {}

    def fits(width: int, height: int) -> bool:
        if watts and warming(watts, width * height) > max_rise:
            return False  # it might route, but the parts' heat would have too little board to leave from
        if (width, height) not in tried:
            board = _resized(bare, sc, width, height)
            smaller = scene(project, board, data)
            with ProcessPoolExecutor(max_workers=jobs) as workers:
                found = _search(workers, smaller, baseline, zone_nets, critical, 48, seed, steps)
            chosen = [p for _, p in search.pick(found, 8)]
            folder = out / "sizes" / f"{width}x{height}"
            folder.mkdir(parents=True)
            ok = False
            with ThreadPoolExecutor(max_workers=jobs) as runners:
                for at in range(0, len(chosen), jobs):  # stop routing as soon as one layout is complete
                    batch = runners.map(lambda np: _layout(np[0], np[1], project, board, folder, data, critical,
                                                           smaller), list(enumerate(chosen))[at:at + jobs])
                    if any([r["ok"] for r in batch]):
                        ok = True
                        break
            shutil.rmtree(folder)
            tried[(width, height)] = ok
        return tried[(width, height)]

    width, height = int(sc.area[2] - sc.area[0]), int(sc.area[3] - sc.area[1])
    size = smallest_size(width, height, fits)
    shutil.rmtree(out / "sizes", ignore_errors=True)
    return size, [{"size_mm": list(s), "routed": ok} for s, ok in tried.items()]


def rank(results: List[Dict[str, Any]], base: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Fully routed layouts without DRC errors first, best score first; the rest after them."""
    for r in results:
        if "total_mm" in r:
            r["score"] = score(r, base)
    return sorted(results, key=lambda r: (not r["ok"], r.get("score", math.inf), r["layout"]))


def _report(ranked, current, keep, tried, routed) -> str:
    head = ("| Layout | Score | Board mm | Loop nH (est.) | Power loop mm | Other capacitors mm | Switch node mm | Critical copper mm "
            "| Worst drop mV | All copper mm | Vias | Rough warming °C | DRC errors | Unrouted | Pads joined solid | Limits broken |\n|" + " --- |" * 16)
    def row(name, r):
        size = "x".join(f"{v:g}" for v in r["size_mm"]) if "size_mm" in r else None
        cells = [name, r.get("score"), size, r.get("loop_nh"), r.get("loop_mm"), r.get("cap_mm"), r.get("switch_mm"),
                 r.get("critical_mm"), r.get("drop_mv"), r.get("total_mm"), r.get("vias"), r.get("rise_c"),
                 r.get("errors"), r.get("unrouted"), ", ".join(r.get("solid_pads", [])) or None,
                 "; ".join(r.get("over", [])) or None]
        return "| " + " | ".join("-" if c is None else str(c) for c in cells) + " |"
    lines = ["# Layout search", "",
             f"{tried} placements searched, {routed} routed, {sum(r['ok'] for r in ranked)} of those complete, with no "
             "DRC errors and inside the limits. Score 1.00 is Irona's own placement (layout 00); lower is better.", "", head]
    if current:
        lines.append(row("current board", current))
    shown = ranked[:keep] + [r for r in ranked[keep:] if r["layout"] == 0]
    lines += [row(f"{r['layout']:02d}" + (" (Irona)" if r["layout"] == 0 else ""), r) for r in shown]
    weights = ", ".join(f"{k} {v:.0%}" for k, v in WEIGHTS.items())
    return "\n".join(lines + ["", f"Score weights: {weights}.", "",
                              "Open `NN/*.kicad_pcb` for any layout, or `NN/layout.svg` to look at it."]) + "\n"


def _progress(text: str) -> None:
    """One line on standard error for whoever is waiting; standard output carries only findings."""
    print(f"PROGRESS {text}", file=sys.stderr, flush=True)


def run(project_dir: Path, candidates: int = 40, pool: int = 0, keep: int = 5, jobs: int = 0, seed: int = 1,
        steps: int = 6000, out: Optional[Path] = None, shrink: bool = False,
        max_rise: float = 40.0,
        on_layout: Optional[Callable[[Dict[str, Any], int], None]] = None) -> Tuple[Findings, Dict[str, Any]]:
    project, name, data = _project(project_dir)
    pcb = project / f"{name}.kicad_pcb"
    if not pcb.exists():
        raise MissingInput(f"{pcb} not found: run `irona board init` first")
    if min(candidates, keep, steps) < 1 or pool < 0 or jobs < 0:
        raise MissingInput("--candidates, --keep and --steps must be 1 or more")
    jobs = jobs or os.cpu_count() or 1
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
                        edges=sc.edges, apart=sc.apart)
    if shrink and _fixed_outline(sc):
        return [finding(pcb.name, "OUTLINE_FIXED", "your_call", f"--shrink cannot be used: {_fixed_outline(sc)}.")], {}
    no_room = [finding(r, "PLACE_NO_ROOM", "your_call", "No free position inside the outline.")
               for r in first.unplaced]
    if no_room and shrink:
        return no_room, {}
    # Irona's own placer goes part by part and can give up on a board that does have a layout: the search then
    # starts from random throws, with the parts it left over somewhere in the middle.
    start = dict(first.positions)
    for r in first.unplaced:
        start[r] = ((sc.area[0] + sc.area[2]) / 2, (sc.area[1] + sc.area[3]) / 2, 0)

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / MARKER).write_text("made by `irona search`; a later search replaces this folder\n", encoding="utf-8")

    target, board, sizes = sc, bare, []
    if shrink:
        _progress("finding the smallest board")
        watts, _ = heat(project, job.board)
        size, sizes = _shrink(project, bare, out, data, sc, start, job.zone_nets, critical, seed, steps, jobs,
                              watts, max_rise)
        board = _resized(bare, sc, *size)
        target = scene(project, board, data)
    # few placements of a converter meet its limits, so more are looked for; placing costs little beside routing
    pool = max(pool or (16 if search.switching(sc.items) else 4) * candidates, candidates)
    _progress("placing parts")
    with ProcessPoolExecutor(max_workers=jobs) as workers:
        found = _search(workers, target, start, job.zone_nets, critical, pool, seed, steps)
    chosen = [p for _, p in search.worth_routing(target.items, found, target.where.hot_loop, candidates)]
    # layout 00 is Irona's own placement on the board's own outline: what every score is measured against
    todo = [(i, p, board, target) for i, p in enumerate(chosen, 1)]
    if not first.unplaced:
        todo.insert(0, (0, first.positions, bare, sc))
    if not todo:
        return no_room, {}

    with ThreadPoolExecutor(max_workers=jobs) as workers:  # the work is in KiCad and router processes
        results = []
        _progress(f"routed 0 of {len(todo)} layouts")
        routing = [workers.submit(_layout, t[0], t[1], project, t[2], out, data, critical, t[3]) for t in todo]
        for done in as_completed(routing):
            results.append(done.result())
            _progress(f"routed {len(results)} of {len(todo)} layouts")
            if on_layout:
                on_layout(done.result(), len(todo))
        results.sort(key=lambda r: r["layout"])

    base = next((r for r in results if r["layout"] == 0 and "total_mm" in r),
                next((r for r in results if r["ok"]), {}))
    ranked = rank(results, base)
    current = None
    if Board(pcb).tracks:
        current = measure(project, pcb, data, critical, sc.items, sc.where.hot_loop)
        errors, unrouted = route.Job(project).check()
        current.update(errors=len(errors), unrouted=len(unrouted), score=score(current, base))
        (out / "current.svg").write_text(picture(pcb), encoding="utf-8")

    (out / "results.json").write_text(json.dumps(
        {"seed": seed, "searched": len(found), "current": current, "sizes": sizes, "layouts": ranked}, indent=1), encoding="utf-8")
    (out / "report.md").write_text(_report(ranked, current, keep, len(found), len(results)), encoding="utf-8")
    good = [r for r in ranked if r["ok"]]
    findings = [finding(r["folder"], "LAYOUT_FOUND", "suggested",
                        f"score {r['score']}: power loop {r['loop_mm']} mm, {r['total_mm']} mm of track, "
                        f"{r['vias']} vias") for r in good[:keep]]
    if not good:
        findings = [finding("", "NO_LAYOUT", "your_call",
                            f"None of the {len(results)} layouts routed completely, without DRC errors and inside "
                            f"the limits; see {out}.")]
    return findings, {"searched": len(found), "routed": len(results), "complete": len(good),
                      "report": str(out / "report.md")}
