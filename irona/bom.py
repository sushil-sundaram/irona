"""`irona bom`: the parts to buy and place, in the columns the chosen fab asks for.

KiCad's own BOM export reads the schematic (every sheet instance, DNP and "exclude from BOM" honoured). Part numbers
come from symbol fields."""

import csv
import io
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Tuple

from irona.contract import MissingInput, finding, scratch_dir
from irona.project import Project

FABS = ("auto", "jlcpcb", "pcbway", "generic")
FIELDS = {"LCSC": ("LCSC", "LCSC Part", "LCSC Part #", "JLCPCB Part", "JLC Part"),
          "MPN": ("MPN", "Mfg Part #", "Manufacturer_Part_Number", "Part Number", "PartNumber"),
          "Manufacturer": ("Manufacturer", "MFR", "Manufacturer_Name")}


def read_parts(project_dir: Path) -> List[Dict[str, str]]:
    """One row per fitted part: Reference, Value, Footprint, LCSC, MPN, Manufacturer."""
    from irona.kicad_cli import TIMEOUT_S, _cli

    pr = Project(project_dir)
    if not pr.sch:
        raise MissingInput("no .kicad_sch in the project")
    wanted = ["Reference", "Value", "Footprint"] + [n for names in FIELDS.values() for n in names]
    work = scratch_dir("irona-bom-")
    out = work / "bom.csv"
    args = _cli([pr.dir, work]) + ["sch", "export", "bom", "--exclude-dnp", "--fields", ",".join(wanted),
                                   "--labels", ",".join(wanted), "-o", str(out), str(pr.sch)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT_S)
    if not out.exists():
        raise RuntimeError(f"kicad-cli wrote no BOM: {(proc.stderr + proc.stdout)[-400:]}")
    rows = []
    for raw in csv.DictReader(io.StringIO(out.read_text(encoding="utf-8"))):
        row = {k: (raw.get(k) or "").strip() for k in ("Reference", "Value", "Footprint")}
        for field, names in FIELDS.items():
            row[field] = next((raw[n].strip() for n in names if (raw.get(n) or "").strip()), "")
        if row["Reference"] and not row["Reference"].startswith("#"):
            rows.append(row)
    return rows


def _order(ref: str):
    m = re.match(r"(\D*)(\d*)", ref)
    return m.group(1), int(m.group(2) or 0), ref


def group(rows: List[Dict[str, str]]) -> List[Tuple[List[str], Dict[str, str]]]:
    groups: Dict[tuple, List[str]] = {}
    for row in rows:
        key = tuple(row[k] for k in ("Value", "Footprint", "Manufacturer", "MPN", "LCSC"))
        groups.setdefault(key, []).append(row["Reference"])
    out = [(sorted(refs, key=_order), dict(zip(("Value", "Footprint", "Manufacturer", "MPN", "LCSC"), key)))
           for key, refs in groups.items()]
    return sorted(out, key=lambda g: _order(g[0][0]))


def table(fab: str, rows: List[Dict[str, str]]) -> List[List[Any]]:
    groups = group(rows)
    short = lambda p: p["Footprint"].split(":")[-1]  # noqa: E731
    if fab == "jlcpcb":
        return [["Comment", "Designator", "Footprint", "LCSC Part #"]] + [
            [p["Value"], ",".join(refs), short(p), p["LCSC"]] for refs, p in groups]
    if fab == "pcbway":
        return [["Item #", "Designator", "Qty", "Manufacturer", "Mfg Part #", "Description / Value",
                 "Package/Footprint"]] + [
            [n, ",".join(refs), len(refs), p["Manufacturer"], p["MPN"], p["Value"], short(p)]
            for n, (refs, p) in enumerate(groups, 1)]
    return [["Designator", "Qty", "Value", "Footprint", "Manufacturer", "MPN", "LCSC"]] + [
        [",".join(refs), len(refs), p["Value"], p["Footprint"], p["Manufacturer"], p["MPN"], p["LCSC"]]
        for refs, p in groups]


def fab_of(project_dir: Path) -> str:
    """The format named by the project's fab rule pack, else generic."""
    from irona import rules

    pr = Project(project_dir)
    ids = " ".join((rules.load_for_board(pr.pcb) if pr.pcb else rules.load()).pack_ids)
    return next((fab for fab in ("jlcpcb", "pcbway") if fab in ids), "generic")


def build(project_dir: Path, fab: str = "auto", dry_run: bool = False):
    pr = Project(project_dir)
    fab = fab_of(project_dir) if fab == "auto" else fab
    rows = read_parts(project_dir)
    if not rows:
        from irona import circuit, schedit

        broken = schedit.unreadable(pr, circuit.export(pr.sch))
        if broken:
            return broken, {"fab": fab}
        return [finding("", "BOM_EMPTY", "your_call", "The schematic has no parts to buy.")], {"fab": fab}
    needs = ("LCSC",) if fab == "jlcpcb" else ("MPN",) if fab == "pcbway" else ("MPN", "LCSC")
    findings = [finding(r["Reference"], "BOM_NO_PART_NUMBER", "suggested",
                        f"{r['Value']} has no {' or '.join(needs)} field.")
                for r in sorted(rows, key=lambda r: _order(r["Reference"])) if not any(r[n] for n in needs)]
    lines = table(fab, rows)
    data = {"fab": fab, "parts": len(rows), "lines": len(lines) - 1, "file": None}
    if not dry_run:
        path = pr.output_dir / "bom" / f"{pr.name}_bom_{fab}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(lines)
        data["file"] = str(path)
    return findings, data
