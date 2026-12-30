"""
KiCad's own DRC and ERC (`kicad-cli pcb drc`, `kicad-cli sch erc`) as findings in Irona's command contract.

The board is checked against the project's custom rules (`<project>.kicad_dru`, from `irona rules build`), which
KiCad only loads when the board sits next to its `.kicad_pro`. Reports are written to a scratch folder, never into
the project.
"""

import functools
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona.contract import MissingInput, finding, scratch_dir

TIMEOUT_S = 600


def _is_flatpak_wrapper(exe: str) -> bool:
    """A kicad-cli on PATH that is only a script around `flatpak run` (it can't pass --filesystem)."""
    try:
        f = Path(exe).resolve()
        return f.stat().st_size < 4096 and "flatpak run" in f.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def _cli(paths: List[Path]) -> List[str]:
    from irona.docs import FLATPAK_KICAD, find_kicad_cli
    cli = find_kicad_cli()
    if not cli:
        raise MissingInput("kicad-cli not found (install KiCad 9 or 10, natively or as the org.kicad.KiCad Flatpak)")
    if len(cli) == 1 and _is_flatpak_wrapper(cli[0]):
        cli = list(FLATPAK_KICAD)
    if cli == FLATPAK_KICAD:  # the sandbox only sees folders it is given
        extra = [f"--filesystem={p}" for p in dict.fromkeys(str(Path(p).resolve()) for p in paths)]
        cli = cli[:2] + extra + cli[2:]
    return cli


def _run(args: List[str], report: Path) -> Dict[str, Any]:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"kicad-cli did not finish within {TIMEOUT_S} s")
    if not report.exists():
        msg = "\n".join(line for line in (proc.stderr + proc.stdout).splitlines() if "Gtk" not in line).strip()
        raise RuntimeError(f"kicad-cli wrote no report (exit {proc.returncode}): {msg[-400:]}")
    return json.loads(report.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=None)
def _has_refill(cli: Tuple[str, ...]) -> bool:
    """KiCad 10 can refill zones during DRC; KiCad 9 refuses the whole command when asked to."""
    proc = subprocess.run([*cli, "pcb", "drc", "--help"], capture_output=True, text=True, timeout=TIMEOUT_S)
    return "--refill-zones" in proc.stdout + proc.stderr


def _refilled(pcb: Path) -> Tuple[Path, bool]:
    """(a copy of the board with its zones filled by KiCad's Python, False), or (the board itself, True)."""
    from irona.sim.simcraft import refill

    copy, failed = refill(pcb, scratch_dir("irona-kicad-fill-"))
    if failed:
        return pcb, True
    for extra in pcb.parent.glob("*.kicad_[pd]r[ou]"):  # over what saving the filled copy wrote
        shutil.copy2(extra, copy.parent / extra.name)
    return copy, False


def _bucket(severity: str) -> str:
    return "your_call" if (severity or "").lower() == "error" else "suggested"


def _finding(v: Dict[str, Any], code_prefix: str) -> Dict[str, Any]:
    items = v.get("items") or []
    ref = " / ".join(i.get("description", "") for i in items[:2])
    pos = items[0].get("pos") if items else None
    at = (pos["x"], pos["y"]) if isinstance(pos, dict) and "x" in pos else None
    return finding(ref, f"{code_prefix}{(v.get('type') or 'violation').upper()}", _bucket(v.get("severity")),
                   v.get("description", ""), at=at)


def drc(pcb: Path, refill_zones: bool = True, parity: bool = False) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """KiCad DRC of a board: (findings, data)."""
    pcb = Path(pcb).resolve()
    work = scratch_dir("irona-kicad-drc-")
    report = work / "drc.json"
    cli = _cli([pcb.parent, work])
    args = cli + ["pcb", "drc", "--format", "json", "--units", "mm", "--severity-all", "-o", str(report)]
    if parity:
        args.append("--schematic-parity")
    checked, stale = pcb, False
    if refill_zones:
        if _has_refill(tuple(cli)):
            args.append("--refill-zones")
        elif "(zone" in pcb.read_text(encoding="utf-8", errors="replace"):
            checked, stale = _refilled(pcb)
            args = _cli([checked.parent, work]) + args[len(cli):]
    data = _run(args + [str(checked)], report)
    findings = [_finding(v, "KICAD_") for v in data.get("violations", [])]
    findings += [_finding(dict(v, type="unconnected_items"), "KICAD_") for v in data.get("unconnected_items", [])]
    findings += [_finding(dict(v, type="schematic_parity"), "KICAD_") for v in data.get("schematic_parity", [])]
    if stale:
        findings.insert(0, finding(pcb.name, "KICAD_ZONES_NOT_REFILLED", "suggested",
                                   "The zones could not be refilled, so the fill saved in the board was checked: "
                                   "press B in KiCad and save first if you have moved anything."))
    summary = {"kicad_version": data.get("kicad_version"), "violations": len(data.get("violations", [])),
               "unconnected_items": len(data.get("unconnected_items", [])),
               "schematic_parity": len(data.get("schematic_parity", [])),
               "rules_file": next((str(p) for p in pcb.parent.glob("*.kicad_dru")), None),
               "project_file": next((str(p) for p in pcb.parent.glob("*.kicad_pro")), None)}
    return findings, summary


def erc(sch: Path) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """KiCad ERC of a schematic (all sheets): (findings, data)."""
    sch = Path(sch).resolve()
    work = scratch_dir("irona-kicad-erc-")
    report = work / "erc.json"
    args = _cli([sch.parent, work]) + ["sch", "erc", "--format", "json", "--units", "mm", "--severity-all",
                                      "-o", str(report), str(sch)]
    data = _run(args, report)
    findings = []
    for sheet in data.get("sheets", []):
        for v in sheet.get("violations", []):
            f = _finding(v, "KICAD_")
            if sheet.get("path") not in (None, "/"):
                f["message"] = f"{f['message']} (sheet {sheet['path']})"
            findings.append(f)
    return findings, {"kicad_version": data.get("kicad_version"), "sheets": len(data.get("sheets", [])),
                      "violations": len(findings)}


def kicad_version() -> Optional[str]:
    from irona.contract import tool_versions
    return tool_versions().get("kicad")
