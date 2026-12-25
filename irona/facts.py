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


def _names(text: str) -> set:
    """`~{RESET}/IO3` -> {"RESET", "IO3"}: a pin may go by any of its names."""
    return {n for n in re.split(r"[/|,]", re.sub(r"~\{([^}]*)\}", r"\1", str(text)).upper().replace(" ", "")) if n}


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
            if name and name != number and stored.get("name") and not _names(name) & _names(stored["name"]):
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
