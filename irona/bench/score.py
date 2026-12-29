"""One routed board's score, from KiCad's own DRC and the copper on the board.

The measures are PCBWorld's: clean pass (everything connected and no DRC error), routability (share of the bare
board's open connections that were routed), design-rule violations, wirelength and vias. The paper's potential gain
is not computed yet. The board must sit next to its .kicad_pro, or KiCad judges it by its own default rules.
"""

import json
from pathlib import Path
from typing import Any, Dict

from irona import kicad_cli
from irona.board import Board
from irona.contract import MissingInput, scratch_dir


# KiCad calls these warnings; the paper counts them with the errors (its Table 13).
PROMOTED = ("track_dangling", "via_dangling", "net_conflict")


def drc_counts(pcb: Path) -> Dict[str, int]:
    """KiCad's error count, promoted warnings and open connections. Zones are not refilled, as in the paper."""
    pcb = Path(pcb).resolve()
    if not pcb.with_suffix(".kicad_pro").exists():
        raise MissingInput(f"{pcb.name} has no .kicad_pro next to it, so its design rules are unknown")
    work = scratch_dir("irona-bench-drc-")
    report = work / "drc.json"
    args = kicad_cli._cli([pcb.parent, work]) + ["pcb", "drc", "--format", "json", "--severity-all",
                                                 "--all-track-errors", "-o", str(report), str(pcb)]
    data = kicad_cli._run(args, report)
    found = data.get("violations", [])
    promoted = [v for v in found if v.get("severity") != "error" and v.get("type") in PROMOTED]
    return {"errors": sum(v.get("severity") == "error" for v in found), "promoted": len(promoted),
            "unconnected": len(data.get("unconnected_items", []))}


def score(routed: Path, open_before: int) -> Dict[str, Any]:
    """Score `routed`; `open_before` is the bare board's count of open connections (`drc_counts`)."""
    counts = drc_counts(routed)
    board = Board(routed)
    left = counts["unconnected"]
    routability = 1.0 if open_before == 0 else max(0.0, (open_before - left) / open_before)
    errors = counts["errors"] + counts.get("promoted", 0)
    return {"clean": left == 0 and errors == 0, "clean_errors_only": left == 0 and counts["errors"] == 0,
            "routability": round(routability, 4), "drv": errors + left, "errors": errors,
            "promoted": counts.get("promoted", 0), "unconnected": left,
            "wirelength_mm": round(sum(t["length_mm"] for t in board.tracks), 2), "vias": len(board.vias)}


def rank(result: Dict[str, Any]) -> tuple:
    """Sort key for picking the best of several runs (higher is better). Stands in for potential gain."""
    return (result["clean"], result["routability"], -result["errors"], -result["vias"], -result["wirelength_mm"])


def summary(results) -> Dict[str, Any]:
    """Means over boards, as the paper's tables report them."""
    results = list(results)
    if not results:
        return {"boards": 0}
    keys = ("clean", "clean_errors_only", "routability", "drv", "wirelength_mm", "vias", "seconds")
    out = {k: round(sum(float(r.get(k, 0)) for r in results) / len(results), 3) for k in keys}
    return {"boards": len(results), **out}


def dump(data: Any, path: Path) -> None:
    Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
