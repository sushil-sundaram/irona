"""Route benchmark boards with Freerouting and score each run.

The paper runs Freerouting 2.1.0 with `-mp 10` and a 4 GB heap, five times per board, and keeps the best run.
"""

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List

from irona.bench import score
from irona.bench.corpus import Entry
from irona.contract import MissingInput, scratch_dir
from irona.route.commands import _kicad_python

PASSES = 10
TIMEOUT_S = 1800
SCRIPT = Path(__file__).with_name("kicad_exchange.py")


def _exchange(work: Path, *args: str) -> None:
    script = work / SCRIPT.name
    shutil.copy2(SCRIPT, script)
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


def route_board(entry: Entry, jar: Path, runs: int = 5, timeout_s: int = TIMEOUT_S,
                keep: Path = None) -> Dict[str, Any]:
    """Best of `runs` Freerouting runs on one board. A run that gives nothing scores as the bare board."""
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
    else:
        pro = entry.board.with_suffix(".kicad_pro")
        _exchange(work, "strip", str(entry.board), str(bare), str(dsn))
    shutil.copy2(pro, bare.with_suffix(".kicad_pro"))  # after any save, which rewrites the project file
    before = score.drc_counts(bare)["unconnected"]

    tried: List[Dict[str, Any]] = []
    for n in range(runs):
        ses, routed = work / f"run{n}.ses", work / f"run{n}.kicad_pcb"
        start = time.monotonic()
        status = _freerouting(jar, dsn, ses, timeout_s)
        seconds = round(time.monotonic() - start, 2)
        if status == "ok":
            _exchange(work, "import", str(bare), str(ses), str(routed))
        else:
            shutil.copy2(bare, routed)
        shutil.copy2(pro, routed.with_suffix(".kicad_pro"))
        tried.append({**score.score(routed, before), "seconds": seconds, "status": status})

    at = max(range(len(tried)), key=lambda i: score.rank(tried[i]))
    if keep:  # the winning board and its rules, to open in KiCad
        Path(keep).mkdir(parents=True, exist_ok=True)
        for ext in (".kicad_pcb", ".kicad_pro"):
            shutil.copy2(work / f"run{at}{ext}", Path(keep) / f"{entry.folder.name}{ext}")
    shutil.rmtree(work, ignore_errors=True)
    best = dict(tried[at])
    best["seconds"] = round(sum(t["seconds"] for t in tried) / len(tried), 2)  # the paper averages time
    return {"board": entry.folder.name, "tier": entry.tier, "pads": entry.pads, "runs": len(tried), **best}
