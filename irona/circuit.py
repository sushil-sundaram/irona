"""
`circuit.json`: the project's circuit as data, the one file every Irona reader takes parts and nets from.

    {"schema": 1,
     "source": {"tool": "...", "schematic": "...", "date": "..."},
     "components": [{"ref", "value", "footprint", "lib_id", "pins": {pin: net},
                     "pin_info": {pin: {"name", "type"}}, "fields": {name: text}}],
     "nets": [{"name", "pins": ["REF.PIN", ...]}],
     "power_flags": [net, ...],
     "notes": {sheet: text}}

`export` builds it from KiCad's own netlist (`kicad-cli sch export netlist`), so connectivity is KiCad's.
KiCad leaves power symbols out of its netlist; to learn which nets carry a PWR_FLAG, a scratch copy of the
schematic has its `#FLG` references renamed so the flags are exported like parts, then they are taken out again.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from irona import sexpr

CIRCUIT_FILE = "circuit.json"
SCHEMA = 1
FLAG_PREFIX = "IRONAFLG"
_FLAG_REF = re.compile(r'"#FLG(\w*)"')


class CircuitError(Exception):
    pass


# ---------------------------------------------------------------------- reading
def load(path: Path) -> Dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "components" not in data or "nets" not in data:
        raise CircuitError(f"{path} is not a circuit.json (needs 'components' and 'nets')")
    if data.get("schema", SCHEMA) > SCHEMA:
        raise CircuitError(f"{path} has schema {data['schema']}; this Irona reads up to {SCHEMA}")
    data.setdefault("power_flags", [])
    data.setdefault("notes", {})
    return data


def read(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    """A circuit.json, or an old `<project>_netlist.json` converted on the fly; None when there is no file."""
    if not path or not Path(path).exists():
        return None
    if Path(path).name.endswith("_netlist.json"):
        return from_legacy_netlist(path)
    return load(path)


def split_pin(node: str) -> Tuple[str, str]:
    """'U1.3' -> ('U1', '3'). Pin numbers may contain dots ('A1.2' is not split on the last dot of a ref)."""
    ref, _, pin = node.partition(".")
    return ref, pin


def net_nodes(circuit: Dict[str, Any]) -> Dict[str, List[Dict[str, str]]]:
    """{net: [{"ref", "pin"}]} for readers that want nets keyed by name."""
    out: Dict[str, List[Dict[str, str]]] = {}
    for n in circuit.get("nets", []):
        out[n["name"]] = [dict(zip(("ref", "pin"), split_pin(p))) for p in n.get("pins", [])]
    return out


# ---------------------------------------------------------------------- building
def from_kicad_netlist(text: str, flag_refs: Iterable[str] = (), notes: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """circuit.json data from a KiCad netlist in kicadsexpr format. `flag_refs` are PWR_FLAG references."""
    root = sexpr.parse(text)
    flags = set(flag_refs)
    design = sexpr.child(root, "design")
    source = {"tool": sexpr.value(sexpr.child(design, "tool"), default="") if design else "",
              "schematic": Path(sexpr.value(sexpr.child(design, "source"), default="")).name if design else "",
              "date": sexpr.value(sexpr.child(design, "date"), default="") if design else ""}

    comps: Dict[str, Dict[str, Any]] = {}
    comp_block = sexpr.child(root, "components")
    for c in sexpr.children(comp_block, "comp") if comp_block else []:
        ref = sexpr.value(sexpr.child(c, "ref"), default="")
        if not ref or ref in flags:
            continue
        lib = sexpr.child(c, "libsource")
        lib_id = ""
        if lib:
            parts = {k[0]: k[1] for k in lib[1:] if isinstance(k, list) and len(k) > 1}
            lib_id = f"{parts.get('lib', '')}:{parts.get('part', '')}".strip(":")
        comps[ref] = {"ref": ref, "value": sexpr.value(sexpr.child(c, "value"), default=""),
                      "footprint": sexpr.value(sexpr.child(c, "footprint"), default=""),
                      "lib_id": lib_id, "pins": {}, "pin_info": {}, "fields": _fields(c)}

    nets: List[Dict[str, Any]] = []
    power_flags: List[str] = []
    net_block = sexpr.child(root, "nets")
    for n in sexpr.children(net_block, "net") if net_block else []:
        name = sexpr.value(sexpr.child(n, "name"), default="")
        pins: List[str] = []
        flagged = False
        for node in sexpr.children(n, "node"):
            ref = sexpr.value(sexpr.child(node, "ref"), default="")
            pin = sexpr.value(sexpr.child(node, "pin"), default="")
            if ref in flags:
                flagged = True
                continue
            pins.append(f"{ref}.{pin}")
            comp = comps.setdefault(ref, {"ref": ref, "value": "", "footprint": "", "lib_id": "", "pins": {}, "pin_info": {}})
            comp["pins"][pin] = name
            info = {"name": sexpr.value(sexpr.child(node, "pinfunction"), default=""),
                    "type": sexpr.value(sexpr.child(node, "pintype"), default="")}
            if info["name"] or info["type"]:
                comp["pin_info"][pin] = info
        if pins:
            nets.append({"name": name, "pins": pins})
        if flagged:
            power_flags.append(name)

    return {"schema": SCHEMA, "source": source, "components": [comps[r] for r in sorted(comps, key=_ref_key)],
            "nets": nets, "power_flags": sorted(power_flags), "notes": notes or {}}


def _fields(comp) -> Dict[str, str]:
    """A part's symbol fields (datasheet, part number, ...), which the footprint must carry too."""
    out: Dict[str, str] = {}
    block = sexpr.child(comp, "fields")
    for f in sexpr.children(block, "field") if block else []:
        name = sexpr.value(sexpr.child(f, "name"), default="")
        if name and name not in ("Reference", "Value", "Footprint"):
            out[name] = str(f[2]) if len(f) > 2 else ""
    return out


def from_legacy_netlist(path: Path) -> Dict[str, Any]:
    """circuit.json data from the old `<project>_netlist.json` ({"components": [...], "nets": {net: [{ref, pin}]}})."""
    old = json.loads(Path(path).read_text(encoding="utf-8"))
    comps: Dict[str, Dict[str, Any]] = {}
    for c in old.get("components", []):
        comps[c["ref"]] = {"ref": c["ref"], "value": c.get("value", ""), "footprint": c.get("footprint", ""),
                           "lib_id": c.get("lib_id", ""), "pins": {},
                           "pin_info": {str(p["num"]): {"name": p.get("name", ""), "type": p.get("type", "")}
                                        for p in c.get("pins", []) if p.get("name") or p.get("type")}}
        for p in c.get("pins", []):
            comps[c["ref"]]["pins"][str(p["num"])] = ""
    nets = []
    for name, nodes in old.get("nets", {}).items():
        pins = []
        for n in nodes:
            pins.append(f"{n['ref']}.{n['pin']}")
            if n["ref"] in comps:
                comps[n["ref"]]["pins"][str(n["pin"])] = name
        nets.append({"name": name, "pins": pins})
    return {"schema": SCHEMA, "source": {"tool": "converted from " + Path(path).name, "schematic": "", "date": ""},
            "components": [comps[r] for r in sorted(comps, key=_ref_key)], "nets": nets,
            "power_flags": sorted(old.get("power_flags", [])), "notes": {}}


def sheet_notes(sch: Path) -> Dict[str, str]:
    """Free text (text items and text boxes) on each sheet, keyed by sheet file name."""
    notes: Dict[str, str] = {}
    seen = set()

    def walk(path: Path) -> None:
        path = path.resolve()
        if path in seen or not path.exists():
            return
        seen.add(path)
        root = sexpr.parse(path.read_text(encoding="utf-8"))
        texts = [sexpr.value(t, default="") for kind in ("text", "text_box") for t in sexpr.children(root, kind)]
        texts = [t for t in texts if t and t.strip()]
        if texts:
            notes[path.name] = "\n\n".join(texts)
        for sheet in sexpr.children(root, "sheet"):
            f = sexpr.properties(sheet).get("Sheetfile") or sexpr.properties(sheet).get("Sheet file")
            if f:
                walk(path.parent / f)

    walk(Path(sch))
    return notes


def _schematic_files(sch: Path) -> List[Path]:
    files, todo = [], [Path(sch).resolve()]
    while todo:
        p = todo.pop()
        if p in files or not p.exists():
            continue
        files.append(p)
        root = sexpr.parse(p.read_text(encoding="utf-8"))
        for sheet in sexpr.children(root, "sheet"):
            props = sexpr.properties(sheet)
            f = props.get("Sheetfile") or props.get("Sheet file")
            if f:
                todo.append((p.parent / f).resolve())
    return files


def export(sch: Path) -> Dict[str, Any]:
    """circuit.json data for a schematic, from KiCad's netlist of a scratch copy of the project."""
    from irona.contract import MissingInput, scratch_dir
    from irona.kicad_cli import _cli

    sch = Path(sch).resolve()
    if not sch.exists():
        raise MissingInput(f"Schematic not found: {sch}")
    work = scratch_dir("irona-circuit-")
    copy = work / "project"
    shutil.copytree(sch.parent, copy, ignore=shutil.ignore_patterns("irona-out", ".git", "*.bak", "*-backups"))
    flag_refs: set = set()
    for f in _schematic_files(copy / sch.name):
        text = f.read_text(encoding="utf-8")
        flag_refs |= {FLAG_PREFIX + m for m in _FLAG_REF.findall(text)}
        f.write_text(_FLAG_REF.sub(lambda m: f'"{FLAG_PREFIX}{m.group(1)}"', text), encoding="utf-8")
    out = work / "netlist.net"
    args = _cli([copy, work]) + ["sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(copy / sch.name)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=600)
    if not out.exists():
        msg = "\n".join(line for line in (proc.stderr + proc.stdout).splitlines() if "Gtk" not in line).strip()
        raise CircuitError(f"kicad-cli wrote no netlist (exit {proc.returncode}): {msg[-400:]}")
    data = from_kicad_netlist(out.read_text(encoding="utf-8"), flag_refs, sheet_notes(sch))
    data["source"]["schematic"] = sch.name
    return data


def check(data: Dict[str, Any]) -> List[str]:
    """Problems that make a circuit unusable: parts with no pins, or no parts at all."""
    problems = []
    if not data["components"]:
        problems.append("no components (are the schematic's symbols in its libraries?)")
    mechanical = ("MountingHole:", "Fiducial:")  # footprint libraries of parts that join nothing
    bare = [c["ref"] for c in data["components"]
            if not c["pins"] and not str(c.get("footprint", "")).startswith(mechanical)]
    if bare:
        problems.append(f"{len(bare)} part(s) have no pins in the netlist: {', '.join(bare[:8])}")
    pinless_nets = [n["name"] for n in data["nets"] if "??" in n["name"]]
    if pinless_nets:
        problems.append(f"{len(pinless_nets)} net(s) name unresolved pins (Pad??): the symbols' pins were not found")
    return problems


def write(data: Dict[str, Any], path: Path) -> Path:
    path = Path(path)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def _ref_key(ref: str):
    m = re.match(r"([^\d]*)(\d*)(.*)", ref)
    return (m.group(1), int(m.group(2)) if m.group(2) else -1, m.group(3))
