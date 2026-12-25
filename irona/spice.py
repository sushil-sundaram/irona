"""`irona spice`: the subcircuits found in the schematic (dividers, filters, decoupling, ...) solved in ngspice
and compared with what their values should give. The detection and the netlists are kicad-happy's."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List

from irona.contract import MissingInput, finding, scratch_dir
from irona.project import Project

TIMEOUT_S = 900
_STATUS = {"fail": ("SPICE_FAIL", "your_call"), "warn": ("SPICE_WARN", "suggested"),
           "skip": ("SPICE_SKIPPED", "suggested")}


def findings_of(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for r in report.get("simulation_results", []):
        if r.get("status") in _STATUS:
            code, bucket = _STATUS[r["status"]]
            kind = str(r.get("subcircuit_type", "subcircuit")).replace("_", " ")
            out.append(finding(str(r.get("reference", "")), code, bucket,
                               f"{kind}: {r.get('note') or r['status']}"))
    return out


def run(project_dir: Path):
    from irona.circuit_review import CircuitReviewer

    pr = Project(project_dir)
    if not pr.sch:
        raise MissingInput("no .kicad_sch in the project")
    if not shutil.which("ngspice"):
        raise MissingInput("ngspice not found: install it to run circuit simulations")
    reviewer = CircuitReviewer()
    work = scratch_dir("irona-spice-")
    analysis, report = work / "schematic.json", work / "spice.json"
    got = reviewer.analyze_schematic(pr.sch, analysis)
    if got.get("error") or not analysis.exists():
        raise RuntimeError(f"the schematic could not be analysed: {got.get('error')}")
    proc = subprocess.run([reviewer.python_bin, str(reviewer.scripts_dir / "simulate_subcircuits.py"), str(analysis),
                           "-o", str(report), "-w", str(work), "--simulator", "ngspice"],
                          capture_output=True, text=True, timeout=TIMEOUT_S)
    if not report.exists():
        raise RuntimeError(f"the simulation wrote no report (exit {proc.returncode}): {proc.stderr[-400:]}")
    data = json.loads(report.read_text(encoding="utf-8"))
    findings = findings_of(data)
    if not data.get("simulation_results"):
        findings.append(finding("", "SPICE_NOTHING", "suggested", "No subcircuit that can be simulated was found."))
    return findings, {"summary": data.get("summary"), "results": data.get("simulation_results"), "work": str(work)}
