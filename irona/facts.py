"""Datasheet facts per part number, each with the file, revision and page it came from.

One TOML file per part in `<project>/facts/`, `$IRONA_FACTS`, or `~/.local/share/irona/facts`:

    mpn = "DRV5032FB"            # aliases = [...] for orderable numbers
    source = "drv5032.pdf"       # source and revision may be set here once, or on each entry
    revision = "G"
    [[pin]]   number = "1", name = "VCC", type = "power_in", page = 3
    [[fact]]  field = "operate_point", min / typ / max, unit = "mT", conditions = "...", page = 6

An entry without a source, revision and page is not used. Irona downloads nothing and writes none of these itself.
"""

import os
import re
import tomllib
from pathlib import Path
from typing import Any, Dict, List, Optional

from irona import contract

SOURCE_KEYS = ("source", "revision", "page")


def folders(project: Path) -> List[Path]:
    given = os.environ.get("IRONA_FACTS")
    return [Path(project) / "facts"] + ([Path(given)] if given else []) + [Path.home() / ".local/share/irona/facts"]


def _find(mpn: str, project: Path) -> Optional[Dict[str, Any]]:
    wanted = mpn.strip().upper()
    for folder in folders(project):
        for path in sorted(folder.glob("*.toml")):
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
                raise contract.MissingInput(f"{path}: {e}")
            names = [data.get("mpn", "")] + list(data.get("aliases") or [])
            if wanted and wanted in (str(n).strip().upper() for n in names):
                return dict(data, file=str(path))
    return None


def _sourced(entry: Dict[str, Any], defaults: Dict[str, Any], label: str, ignored: List[str]):
    full = {**{k: defaults[k] for k in ("source", "revision") if k in defaults}, **entry}
    missing = [k for k in SOURCE_KEYS if full.get(k) in (None, "")]
    if missing:
        ignored.append(f"{label}: no {', '.join(missing)}")
        return None
    return full


def get(mpn: str, project: Path, field: Optional[str] = None) -> Dict[str, Any]:
    """The part's usable facts; `status` is "unknown" when there is nothing (sourced) to say."""
    data = _find(mpn, project)
    if not data:
        return {"mpn": mpn, "status": "unknown", "facts": {}, "pins": [], "ignored": []}
    ignored: List[str] = []
    facts: Dict[str, Any] = {}
    for entry in data.get("fact") or []:
        name = str(entry.get("field", ""))
        full = _sourced(entry, data, name or "unnamed fact", ignored)
        if not full:
            continue
        if not name or not full.get("unit") or not any(k in full for k in ("min", "typ", "max")):
            ignored.append(f"{name or 'unnamed fact'}: needs a field, a unit and min, typ or max")
            continue
        facts[name] = {k: v for k, v in full.items() if k != "field"}
    pins = [p for p in (_sourced(e, data, f"pin {e.get('number', '?')}", ignored) for e in data.get("pin") or []) if p]
    if field:
        facts = {field: facts[field]} if field in facts else {}
        pins = pins if field == "pins" else []
    known = bool(pins) if field == "pins" else bool(facts) or (not field and bool(pins))
    return {"mpn": data.get("mpn", mpn), "status": "known" if known else "unknown", "facts": facts, "pins": pins,
            "ignored": ignored, "file": data["file"]}


def pin_names(text: str) -> set:
    """`~{RESET}/IO3` -> {"RESET", "IO3"}: a pin may go by any of its names."""
    return {n for n in re.split(r"[/|,]", re.sub(r"~\{([^}]*)\}", r"\1", str(text)).upper().replace(" ", "")) if n}


def lookup(mpn: str, project: Optional[str]) -> Optional[Dict[str, Any]]:
    """`get` for the review: None when nothing is known, or a facts file cannot be read."""
    try:
        part = get(mpn, Path(project or "."))
    except contract.MissingInput:
        return None
    return part if part["status"] == "known" else None


def value(part: Dict[str, Any], field: str, bound: str) -> Optional[float]:
    found = part["facts"].get(field, {}).get(bound)
    return float(found) if isinstance(found, (int, float)) else None


def where(entry: Dict[str, Any]) -> str:
    return f"{Path(str(entry['source'])).name} rev {entry['revision']}, page {entry['page']}"


def supply_findings(schematic: Dict[str, Any], project: Path) -> List[Dict[str, Any]]:
    """Review findings for parts powered outside what their datasheet allows (voltage read from the net's name)."""
    import sys

    happy = str(Path(__file__).resolve().parent / "happy")
    if happy not in sys.path:
        sys.path.append(happy)
    from kicad_utils import parse_voltage_from_net_name  # vendored kicad-happy

    parts = {c["reference"]: c.get("mpn") or c.get("value", "") for c in schematic.get("components", [])}
    out, seen = [], set()
    for net, info in (schematic.get("nets") or {}).items():
        volts = parse_voltage_from_net_name(net)
        if volts is None:
            continue
        for pin in info.get("pins", []):
            ref = pin.get("component")
            if pin.get("pin_type") != "power_in" or (ref, net) in seen or not parts.get(ref):
                continue
            part = lookup(parts[ref], project)
            if not part:
                continue
            seen.add((ref, net))
            facts = part["facts"]
            top = value(part, "supply_abs_max", "max")
            low, high = value(part, "supply_voltage", "min"), value(part, "supply_voltage", "max")
            if top is not None and volts > top:
                severity, text = "error", (f"above its absolute maximum of {top:g} V "
                                           f"({where(facts['supply_abs_max'])})")
            elif (low is not None and volts < low) or (high is not None and volts > high):
                severity, text = "warning", (f"outside its {'' if low is None else f'{low:g} V'} to "
                                             f"{'' if high is None else f'{high:g} V'} operating range "
                                             f"({where(facts['supply_voltage'])})")
            else:
                continue
            out.append({"severity": severity, "category": "datasheet", "rule_id": "DS-SUPPLY",
                        "summary": f"{ref} ({parts[ref]}) is powered from {net}, {volts:g} V: {text}.",
                        "recommendation": "Power the part from a rail inside its datasheet range.",
                        "components": [ref], "nets": [net]})
    return out


def compare(parts: List[Dict[str, Any]], project: Path) -> list:
    """Findings from `[{ref, mpn, pins: {number: (name, type)}}]` against the stored pin tables."""
    findings, unknown = [], []
    for part in parts:
        ref = part["ref"]
        known = get(part["mpn"], project) if part["mpn"] else None
        for line in (known or {}).get("ignored", []):
            findings.append(contract.finding(ref, "FACT_IGNORED", "suggested", f"{part['mpn']}: {line}; not used."))
        if not known or not known["pins"]:
            unknown.append(ref)
            continue
        table = {str(p["number"]): p for p in known["pins"]}
        where = lambda p: f"{Path(str(p['source'])).name} rev {p['revision']}, page {p['page']}"
        bad = 0
        for number, (name, kind) in sorted(part["pins"].items()):
            stored = table.get(number)
            if not stored:
                bad += 1
                findings.append(contract.finding(ref, "PIN_NOT_IN_DATASHEET", "your_call",
                                                 f"{ref} ({part['mpn']}): the symbol has pin {number} ({name or 'unnamed'}), "
                                                 f"which the stored pin table does not."))
                continue
            if name and name != number and stored.get("name") and not pin_names(name) & pin_names(stored["name"]):
                bad += 1
                findings.append(contract.finding(ref, "PIN_NAME_MISMATCH", "your_call",
                                                 f"{ref} ({part['mpn']}): pin {number} is {name} here and {stored['name']} "
                                                 f"in the datasheet ({where(stored)})."))
            elif kind and stored.get("type") and kind != stored["type"]:
                findings.append(contract.finding(ref, "PIN_TYPE_MISMATCH", "suggested",
                                                 f"{ref} ({part['mpn']}): pin {number} is typed {kind} here and "
                                                 f"{stored['type']} from the datasheet ({where(stored)})."))
        for number in sorted(set(table) - set(part["pins"])):
            bad += 1
            findings.append(contract.finding(ref, "PIN_MISSING", "your_call",
                                             f"{ref} ({part['mpn']}): pin {number} ({table[number].get('name', '')}) is "
                                             f"in the datasheet ({where(table[number])}) but not on the symbol."))
        if not bad:
            findings.append(contract.finding(ref, "PINS_MATCH", "suggested",
                                             f"{ref} ({part['mpn']}): pin numbers and names match the stored table."))
    if unknown:
        findings.append(contract.finding(", ".join(unknown), "FACTS_UNKNOWN", "needs_a_look",
                                         f"No stored pin table, so not checked: {', '.join(unknown)}."))
    return findings


def check(project: Path) -> list:
    from irona.bom import read_parts
    from irona.project import Project

    circuit = Project(project).load_circuit()
    if not circuit:
        raise contract.MissingInput("no circuit.json: run `irona circuit export` first")
    fields = {}
    for row in read_parts(project):
        for ref in row["Reference"].split(","):
            fields[ref.strip()] = row
    parts = []
    for c in circuit["components"]:
        row = fields.get(c["ref"], {})
        info = c.get("pin_info") or {}
        parts.append({"ref": c["ref"], "mpn": row.get("MPN") or c.get("value", ""),
                      "pins": {str(n): (info.get(n, {}).get("name", ""), info.get(n, {}).get("type", ""))
                               for n in c.get("pins", {})}})
    return compare(parts, project)
