"""`irona search`: try many placements of a board, route the most promising ones with the usual routers, and rank
what came out. The project's board is only read; every layout is a full project copy under the output folder."""

import heapq
import json
import math
import os
import random
import re
import shutil
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona import kicad_cli
from irona.board import Board
from irona.contract import MissingInput, finding, scratch_dir
from irona.layout import place, search
from irona.layout.commands import Findings, _project, _run_script, scene
from irona.route import commands as route, fanout, select
from irona.sim import copper, settings as sim_settings

COPPER_OHM_MM = 1.72e-5
MARKER = ".irona-search"
# What the ranking is made of: each measure is compared with Irona's own placement, routed the same way.
WEIGHTS = {"loop_mm": 0.30, "switch_mm": 0.15, "cap_mm": 0.15, "area_mm2": 0.10, "critical_mm": 0.10, "drop_mv": 0.10,
           "total_mm": 0.05, "vias": 0.05}
SWITCH_ROUTED_MM = 14.0  # routed switch-node copper no layout may exceed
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
    reach: Dict[Any, float] = {}  # half the widest track ending there: copper that overlaps a pad joins it
    for t in tracks:
        for e in ("start", "end"):
            key = point(t["layer"], t[e])
            reach[key] = max(reach.get(key, 0.0), t["width_mm"] / 2)
    for via in (v for v in board.vias if v["net_name"] == net):
        hole = ("via", via["at"])
        for layer in via["copper_layers"]:
            join(hole, point(layer, via["at"]))
            ends.append(point(layer, via["at"]))
    for via in (v for v in board.vias if v["net_name"] == net):  # an end anywhere on a via's copper joins it
        for end in set(ends):
            if end[0] in via["copper_layers"] and math.dist(end[1:], via["at"]) <= via["size"] / 2:
                join(("via", via["at"]), end)
    loose = sorted(reach)
    for i, a in enumerate(loose):  # as do two ends whose copper overlaps
        for b in loose[i + 1:]:
            if a[0] == b[0] and math.dist(a[1:], b[1:]) <= min(reach[a], reach[b]):
                join(a, b)
    for t in tracks:  # a track may be joined part way along, so cut it at every end that lies on it
        (ax, ay), (bx, by) = t["start"], t["end"]
        length = math.dist(t["start"], t["end"])
        cuts = [(0.0, point(t["layer"], t["start"])), (length, point(t["layer"], t["end"]))]
        for end in ends:
            layer, x, y = end
            along = ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / (length or 1.0)
            if layer == t["layer"] and 0 < along < length \
                    and abs((x - ax) * (by - ay) - (y - ay) * (bx - ax)) / length <= t["width_mm"] / 2:
                cuts.append((along, end))
        for name, pad in pads.items():  # a track may also run across a pad without ending in it
            if pad["net_name"] == net and t["layer"] in pad["copper_layers"]:
                x0, y0, x1, y1 = pad["box"]
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                f = max(0.0, min(1.0, ((cx - ax) * (bx - ax) + (cy - ay) * (by - ay)) / (length * length or 1.0)))
                x, y, r = ax + f * (bx - ax), ay + f * (by - ay), t["width_mm"] / 2
                if x0 - r <= x <= x1 + r and y0 - r <= y <= y1 + r:
                    node = point(t["layer"], (x, y))
                    cuts.append((f * length, node))
                    join(("pad", name), node)
        cuts.sort(key=lambda c: c[0])
        for (d0, a), (d1, b) in zip(cuts, cuts[1:]):
            join(a, b, COPPER_OHM_MM * (d1 - d0) / (t["width_mm"] * copper.COPPER_MM))
    for name, pad in pads.items():
        if pad["net_name"] == net:
            x0, y0, x1, y1 = pad["box"]
            for end in ends:
                r = reach.get(end, 0.0)
                if end[0] in pad["copper_layers"] and x0 - r <= end[1] <= x1 + r and y0 - r <= end[2] <= y1 + r:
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


def _widen(folder: Path, pcb: Path) -> None:
    """Gives the copy's nets their drop-limit widths, as net classes in its project file, before it is routed."""
    board = Board(pcb)
    need = widths_for_drop(board, _loads(folder, board))
    pro = pcb.with_suffix(".kicad_pro")
    data = json.loads(pro.read_text(encoding="utf-8")) if pro.exists() else {}
    nets = data.setdefault("net_settings", {})
    classes = nets.setdefault("classes", [])
    default = next((c for c in classes if c.get("name") == "Default"), {})
    assigned = nets.get("netclass_assignments") or {}
    for net, width in need.items():
        if width > float(default.get("track_width") or 0.25):
            name = f"drop_{net}"
            classes.append(dict(default, name=name, track_width=width))
            had = assigned.get(net) or []
            assigned[net] = ([had] if isinstance(had, str) else list(had)) + [name]
    nets["netclass_assignments"] = assigned
    pro.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def over(project: Path, pcb: Path, switch_mm: float, converter_mm: float) -> List[str]:
    """The hard limits a routed layout breaks, in words; empty when it meets them all."""
    board = Board(pcb)
    out = []
    for load in _loads(project, board):
        ohms = path_ohms(board, load["from"], load["to"])
        drop = None if ohms is None else ohms * load["current_a"] * 1000
        if drop is None:
            out.append(f"drop {load['from']}-{load['to']} unknown")
        elif drop > load["max_drop_mv"]:
            out.append(f"drop {load['from']}-{load['to']} {drop:.0f} > {load['max_drop_mv']:g} mV")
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
    drops = [(path_ohms(board, x["from"], x["to"]), x["current_a"]) for x in loads]
    # all of them or none: a worst case taken over only some paths would flatter the layout
    drop = max(r * amps * 1000 for r, amps in drops) if drops and all(r is not None for r, _ in drops) else None
    switching = switch_nets(data["components"])
    return {"size_mm": [round(x1 - x0, 1), round(y1 - y0, 1)], "area_mm2": round((x1 - x0) * (y1 - y0), 1),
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
                         spacing)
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
        # ground vias go in first, while there is still room beside every pad; the routers then go round them
        for name, step in (("ground vias", _ground_vias),
                           ("route critical", lambda f: route.route_critical(f, keep_locked=True)),
                           ("route auto", lambda f: route.route_auto(f, passes=ROUTE_PASSES))):
            _, info = step(folder)
            if not info.get("written") and info.get("nets") != []:
                result["why"] = f"{name} did not write a board"
                return result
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


def _ground_vias(folder: Path) -> Tuple[Findings, Dict[str, Any]]:
    """Locked vias from the pads of poured nets, before any net is routed."""
    job = route.Job(folder)
    copper, missed = fanout.fanout(Board(job.copy), job.zone_nets, job.rules)
    if copper["vias"]:
        job.edit("fanout", lock=True, **copper)
        job.write()
    return [], {"written": True, "vias": len(copper["vias"]), "missed": missed}


def starved_pads(errors: Findings) -> List[Tuple[str, str]]:
    """(part, pad) for each pad KiCad says its pour reaches with too few thermal spokes."""
    found = (re.search(r"Pad (\S+) \[[^\]]*\] of (\S+) on", e["ref"]) for e in errors
             if e["code"] == "KICAD_STARVED_THERMAL")
    return sorted({(m.group(2), m.group(1)) for m in found if m})


def _solid_starved(folder: Path) -> List[str]:
    """Where a pour cannot reach a pad with two thermal spokes, join that pad to it solidly. The connection is
    better for current and heat, and harder to solder by hand, so the pads are named in the results."""
    job = route.Job(folder)
    pads = starved_pads(job.check()[0])
    if pads:
        job.edit("solid", solid_pads=pads)
        job.write()
    return [f"{ref}.{number}" for ref, number in pads]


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
    head = ("| Layout | Score | Board mm | Power loop mm | Other capacitors mm | Switch node mm | Critical copper mm "
            "| Worst drop mV | All copper mm | Vias | Rough warming °C | DRC errors | Unrouted | Pads joined solid | Limits broken |\n|" + " --- |" * 15)
    def row(name, r):
        size = "x".join(f"{v:g}" for v in r["size_mm"]) if "size_mm" in r else None
        cells = [name, r.get("score"), size, r.get("loop_mm"), r.get("cap_mm"), r.get("switch_mm"),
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


def run(project_dir: Path, candidates: int = 40, pool: int = 0, keep: int = 5, jobs: int = 0, seed: int = 1,
        steps: int = 6000, out: Optional[Path] = None, shrink: bool = False,
        max_rise: float = 40.0) -> Tuple[Findings, Dict[str, Any]]:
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
    if shrink and _fixed_outline(sc):
        return [finding(pcb.name, "OUTLINE_FIXED", "your_call", f"--shrink cannot be used: {_fixed_outline(sc)}.")], {}
    if first.unplaced:
        return [finding(r, "PLACE_NO_ROOM", "your_call", "No free position inside the outline.")
                for r in first.unplaced], {}

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / MARKER).write_text("made by `irona search`; a later search replaces this folder\n", encoding="utf-8")

    target, board, sizes = sc, bare, []
    if shrink:
        watts, _ = heat(project, job.board)
        size, sizes = _shrink(project, bare, out, data, sc, first.positions, job.zone_nets, critical, seed, steps, jobs,
                              watts, max_rise)
        board = _resized(bare, sc, *size)
        target = scene(project, board, data)
    with ProcessPoolExecutor(max_workers=jobs) as workers:
        found = _search(workers, target, first.positions, job.zone_nets, critical, pool, seed, steps)
    chosen = [p for _, p in search.pick(found, candidates)]
    # layout 00 is Irona's own placement on the board's own outline: what every score is measured against
    todo = [(0, first.positions, bare, sc)] + [(i, p, board, target) for i, p in enumerate(chosen, 1)]

    with ThreadPoolExecutor(max_workers=jobs) as workers:  # the work is in KiCad and router processes
        results = list(workers.map(lambda t: _layout(t[0], t[1], project, t[2], out, data, critical, t[3]), todo))

    base = results[0] if "total_mm" in results[0] else next((r for r in results if r["ok"]), {})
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
