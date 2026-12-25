"""`irona review --summary` (what the board is, in a few lines) and `--check NAME` (one review check on its own)."""

from collections import Counter
from pathlib import Path
from typing import Any, Dict

from irona.board import Board
from irona.contract import MissingInput
from irona.project import Project

SIPI = {"hot-loop": "evaluate_smps_hot_loop", "return-paths": "evaluate_return_paths",
        "ipc2221": "evaluate_ipc_2221", "ipc2222": "evaluate_ipc_2222",
        "teardrops": "evaluate_ipc_2223_teardrops", "ipc6012": "evaluate_ipc_6012_a600"}
CIRCUIT = ("emc", "dfm")
CHECKS = tuple(SIPI) + CIRCUIT


def summary(project_dir: Path) -> Dict[str, Any]:
    pr = Project(project_dir)
    if not pr.pcb:
        raise MissingInput("no .kicad_pcb in the project")
    board = Board(pr.pcb)
    circuit = pr.load_circuit() or {}
    refs = [c["ref"] for c in circuit.get("components", [])] or [f["ref"] for f in board.footprints]
    prefixes = Counter(r.rstrip("0123456789") for r in refs)
    nets = {p["net_name"] for p in board.pads if p["net_name"]}
    supplies = set(circuit.get("power_flags", []))
    supplies |= {n for n in nets if n.lstrip("/").upper().startswith(("+", "VCC", "VDD", "VIN", "VBUS", "VOUT"))}
    x0, y0, x1, y1 = board.board_rect
    return {"name": pr.name, "size_mm": [round(x1 - x0, 1), round(y1 - y0, 1)],
            "layers": len(board.copper_layers),
            "parts": {"total": len(refs), "by_prefix": dict(sorted(prefixes.items()))},
            "ics": [f"{c['ref']} {c.get('value', '')}".strip() for c in circuit.get("components", [])
                    if c["ref"].startswith("U")][:20],
            "nets": len(nets), "supply_nets": sorted(supplies)[:20],
            "tracks": len(board.tracks), "vias": len(board.vias)}


def check(project_dir: Path, name: str, stage: str = None) -> Dict[str, Any]:
    pr = Project(project_dir)
    if not pr.pcb:
        raise MissingInput("no .kicad_pcb in the project")
    if name in SIPI:
        from irona.sipi_review import SIPIReviewer

        from irona.sipi_review import RULE_IDS
        from irona.suppress import Suppressions

        reviewer = SIPIReviewer(pr.pcb, pr.sch, pr.circuit, pr.load_sim_inputs())
        rule_id = next(i for i, method in RULE_IDS.items() if method == SIPI[name])
        out = reviewer.section(rule_id, stage)
        _, aside = Suppressions(pr.pcb.parent).split_lines([out])
        return {"check": name, "result": out, **({"suppressed_findings": aside} if aside else {})}
    from irona.circuit_review import CircuitReviewer

    if not pr.sch:
        raise MissingInput(f"the {name} check needs a schematic")
    full = CircuitReviewer().run_full_analysis(pr.sch, pr.pcb, pr.output_dir / "circuit-review", stage)
    if name == "dfm":
        return {"check": name, "result": full["dfm_audit"]}
    return {"check": name, "result": {"score": full["emc_score"], "standard": full["emc_standard"],
                                      "error": full["emc_error"], "summary": full["emc_summary"]},
            "stage": full["stage"], "suppressed_findings": [f for f in full["findings"] if f["suppressed"]]}
