"""Route benchmark boards with Freerouting and score each run.

The paper runs Freerouting 2.1.0 with `-mp 10` and a 4 GB heap, five times per board, and keeps the best run.
"""

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List

from irona.bench import score
from irona.board import Board, point_in_polygon
from irona.bench.corpus import Entry
from irona.contract import MissingInput, scratch_dir
from irona.route import fanout
from irona.route.commands import _kicad_python, board_rules

PASSES = 10
TIMEOUT_S = 1800
SCRIPT = Path(__file__).with_name("kicad_exchange.py")
COPPER = Path(fanout.__file__).with_name("kicad_script.py")  # its add_copper is what kicad_exchange uses


def _exchange(work: Path, *args: str) -> None:
    script = work / SCRIPT.name
    shutil.copy2(SCRIPT, script)
    shutil.copy2(COPPER, work / COPPER.name)
    proc = subprocess.run(_kicad_python([work]) + [str(script), *args], capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(f"KiCad could not {args[0]} the board: {(proc.stderr or proc.stdout)[-400:]}")


def _freerouting(jar: Path, dsn: Path, ses: Path, timeout_s: int) -> str:
    java = shutil.which("java")
    if not java:
        raise MissingInput("java not found: Freerouting needs Java 21 or newer")
    cmd = [java, "-Djava.awt.headless=true", "-Xmx4g", "-jar", str(jar), "-de", str(dsn), "-do", str(ses),
           "-mp", str(PASSES)]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, cwd=dsn.parent)
    except subprocess.TimeoutExpired:
        return "timeout"
    return "ok" if ses.exists() and ses.stat().st_size else "no_output"


def _reaching_a_pour(board: Board, copper: Dict[str, Any]) -> Dict[str, Any]:
    """Without the vias (and their stubs) that no pour of their net meets on another layer: those would dangle."""
    stubs = {tuple(t["end"]): t["layer"] for t in copper["tracks"]}
    dead = {tuple(v["at"]) for v in copper["vias"]
            if not any(z["net_name"] == v["net"] and z["layer"] != stubs.get(tuple(v["at"]))
                       and point_in_polygon(tuple(v["at"]), z["polygon"]) for z in board.zones)}
    return {"vias": [v for v in copper["vias"] if tuple(v["at"]) not in dead],
            "tracks": [t for t in copper["tracks"] if tuple(t["end"]) not in dead]}


def _for_holes(rules: Dict[str, float], hole_clearance: float) -> Dict[str, float]:
    """A wider ground via where its ring is too thin: the router keeps only the copper clearance from a via's pad,
    so the pad has to hold other nets far enough from the hole."""
    need = rules["via_drill"] + 2 * (hole_clearance - rules["clearance"])
    return {**rules, "via_diameter": round(max(rules["via_diameter"], need), 3)}


def route_board(entry: Entry, jar: Path, runs: int = 5, timeout_s: int = TIMEOUT_S,
                keep: Path = None, ground_vias: bool = False) -> Dict[str, Any]:
    """Best of `runs` Freerouting runs on one board. A run that gives nothing scores as the bare board.

    `ground_vias` gives each surface pad of a net with a pour a locked via before routing (irona/route/fanout.py)."""
    jar = Path(jar).resolve()
    if not jar.exists():
        raise MissingInput(f"{jar} not found")
    work = scratch_dir("irona-bench-")
    bare, dsn = work / "bare.kicad_pcb", work / "board.dsn"
    ready = entry.router_input
    if ready:  # the files the paper's Freerouting runs read
        pro = ready.with_suffix(".kicad_pro")
        shutil.copy2(ready, bare)
        shutil.copy2(ready.with_suffix(".dsn"), dsn)
        rules = {".kicad_pro": pro}
    else:  # the board and its rules side by side, so that KiCad exports the rules to the router
        src = work / "source.kicad_pcb"
        shutil.copy2(entry.board, src)
        beside = entry.board.with_name("board") if entry.tags is not None else entry.board.with_suffix("")
        rules = {x: Path(f"{beside}{x}") for x in (".kicad_pro", ".kicad_dru") if Path(f"{beside}{x}").exists()}
        for ext, path in rules.items():
            shutil.copy2(path, src.with_suffix(ext))
        pro = rules[".kicad_pro"]
        _exchange(work, "strip", str(src), str(bare), str(dsn))

    def put_rules(board: Path) -> None:  # after any save, which rewrites the project file
        for ext, path in rules.items():
            shutil.copy2(path, board.with_suffix(ext))

    put_rules(bare)
    before = score.drc_counts(bare)["unconnected"]

    fill = ("fill",) if entry.tags is not None else ()  # the paper does not refill; pcb-corpus does
    start_from, seeded_counts = bare, {}
    if ground_vias and not ready:
        board = Board(bare)
        nets = {z["net_name"] for z in board.zones if z["net_name"]}
        project = bare.with_suffix(".kicad_pro")
        mins = json.loads(project.read_text(encoding="utf-8")).get("board", {}).get("design_settings", {})
        rules_mm = _for_holes(board_rules(project), float(mins.get("rules", {}).get("min_hole_clearance", 0.25)))
        copper, missed = fanout.fanout(board, nets, rules_mm)
        copper = _reaching_a_pour(board, copper)
        seeded_counts = {"ground_vias": len(copper["vias"]), "pads_without_via": len(missed)}
        if copper["tracks"] or copper["vias"]:
            start_from = work / "seeded.kicad_pcb"
            spec = work / "copper.json"
            spec.write_text(json.dumps(copper), encoding="utf-8")
            put_rules(start_from)  # for a KiCad that keeps the project file already there
            _exchange(work, "vias", str(bare), str(spec), str(start_from), str(dsn))
            put_rules(start_from)
    tried: List[Dict[str, Any]] = []
    for n in range(runs):
        ses, routed = work / f"run{n}.ses", work / f"run{n}.kicad_pcb"
        start = time.monotonic()
        status = _freerouting(jar, dsn, ses, timeout_s)
        seconds = round(time.monotonic() - start, 2)
        if status == "ok":
            _exchange(work, "import", str(start_from), str(ses), str(routed), *fill)
        else:
            shutil.copy2(bare, routed)
        put_rules(routed)
        tried.append({**score.score(routed, before), "seconds": seconds, "status": status})

    at = max(range(len(tried)), key=lambda i: score.rank(tried[i]))
    if keep:  # the winning board and its rules, to open in KiCad
        Path(keep).mkdir(parents=True, exist_ok=True)
        for ext in (".kicad_pcb", *rules):
            shutil.copy2(work / f"run{at}{ext}", Path(keep) / f"{entry.folder.name}{ext}")
    shutil.rmtree(work, ignore_errors=True)
    best = dict(tried[at])
    best["seconds"] = round(sum(t["seconds"] for t in tried) / len(tried), 2)  # the paper averages time
    return {"board": entry.folder.name, "tier": entry.tier, "pads": entry.pads, "runs": len(tried), **seeded_counts, **best}
