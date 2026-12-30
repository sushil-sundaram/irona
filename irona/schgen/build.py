"""`irona sch build`: model -> symbols -> placement -> wires -> files, then KiCad proves the netlist before
anything reaches the project."""

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from irona import circuit, sexpr
from irona.layout import footprints
from irona.contract import MissingInput, finding, scratch_dir
from irona.kicad_cli import _cli
from irona.schgen import model as model_mod
from irona.schgen import symbols
from irona.schgen.place import PlacedInput, PlacementError, place
from irona.schgen.route import route
from irona.schgen.write import dump, write_project

LIB_FILE = f"libraries/symbols/{symbols.GENERATED}.kicad_sym"


def project_name(project_dir: Path) -> str:
    for pattern in ("*.kicad_pro", "*.kicad_pcb", "*.kicad_sch"):
        found = sorted(project_dir.glob(pattern), key=lambda p: (p.stem != project_dir.name, len(p.stem), p.stem))
        if found:
            return found[0].stem
    return project_dir.name


def upgrade(files: List[Path], folder: Path) -> None:
    """Rewrites the sheets in KiCad's own layout."""
    for f in files:
        args = _cli([folder]) + ["sch", "upgrade", "--force", str(f)]
        r = subprocess.run(args, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            msg = "\n".join(l for l in (r.stderr + r.stdout).splitlines() if "Gtk" not in l).strip()
            raise RuntimeError(f"kicad-cli could not rewrite {f.name}: {msg[-400:]}")


def mismatches(want: Dict[str, Set[str]], data: Dict[str, Any]) -> List[str]:
    """How KiCad's netlist differs from the model's {net: {"REF.PIN"}}."""
    got = {n["name"].rsplit("/", 1)[-1]: set(n["pins"]) for n in data["nets"]
           if not n["name"].startswith("unconnected-")}
    problems = []
    refs = {node.split(".")[0] for pins in want.values() for node in pins}
    absent = refs - {c["ref"] for c in data["components"]}
    if absent:
        problems.append(f"parts missing from the netlist: {', '.join(sorted(absent))}")
    for name in sorted(set(want) | set(got)):
        a, b = want.get(name, set()), got.get(name, set())
        if a != b:
            problems.append(f"net {name}: model has {sorted(a) or 'nothing'}, KiCad reads {sorted(b) or 'nothing'}")
    return problems


def _load_symbols(model, project_dir: Path) -> Tuple[Dict[str, symbols.Symbol], Dict[str, Dict[str, str]], list]:
    found, nets, findings = {}, {}, []
    for part in model.parts:
        try:
            if part.symbol in model.symbols:
                sym = symbols.from_sexpr(f"{symbols.GENERATED}:{part.symbol}",
                                         symbols.box_symbol(part.symbol, model.symbols[part.symbol]))
            else:
                sym = symbols.load(part.symbol, project_dir)
            found[part.ref] = sym
            nets[part.ref] = symbols.resolve(sym, part.pins)
            if part.footprint:
                findings += _footprint_findings(part, sym, project_dir)
        except symbols.SymbolMissing as e:
            findings.append(finding(part.ref, "SCH_SYMBOL_MISSING", "your_call",
                                    f"{e}. Fix the name, or add a [symbol.NAME] pin table."))
        except symbols.SymbolError as e:
            findings.append(finding(part.ref, "SCH_SYMBOL_INVALID", "your_call", str(e)))
    return found, nets, findings


def _footprint_findings(part, sym, project_dir: Path) -> list:
    """A footprint that does not exist, or lacks a pad for one of the symbol's pins: said now, not at board time."""
    try:
        source = footprints.find(part.footprint, project_dir)
    except footprints.FootprintMissing as e:
        return [finding(part.ref, "FOOTPRINT_MISSING", "your_call", str(e))]
    pads = footprints.read(sexpr.parse(source.read_text(encoding="utf-8"))).pads
    absent = sorted({p.number for p in sym.pins} - set(pads))
    if not absent:
        return []
    return [finding(part.ref, "FOOTPRINT_PAD_MISSING", "your_call",
                    f"{part.footprint} has no pad {', '.join(absent)}, which {sym.lib_id} has as a pin")]


def _stock(project_dir: Path):
    def lookup(lib_id: str):
        try:
            return symbols.load(lib_id, project_dir)
        except (MissingInput, symbols.SymbolError):
            return None
    return lookup


def _register_library(model, project_dir: Path, backup: Path) -> None:
    lib = project_dir / LIB_FILE
    lib.parent.mkdir(parents=True, exist_ok=True)
    if lib.exists():
        backup.mkdir(parents=True, exist_ok=True)
        shutil.copy2(lib, backup / lib.name)
    lib.write_text(dump(["kicad_symbol_lib", ["version", "20231120"], ["generator", '"irona"']] +
                        [symbols.box_symbol(n, model.symbols[n]) for n in sorted(model.symbols)]) + "\n",
                   encoding="utf-8")
    table = project_dir / "sym-lib-table"
    text = table.read_text(encoding="utf-8") if table.exists() else "(sym_lib_table\n  (version 7)\n)\n"
    names = [sexpr.value(sexpr.child(l, "name")) for l in sexpr.children(sexpr.parse(text), "lib")]
    if symbols.GENERATED in names:
        return
    if table.exists():
        backup.mkdir(parents=True, exist_ok=True)
        shutil.copy2(table, backup / table.name)
    row = (f'  (lib (name "{symbols.GENERATED}")(type "KiCad")(uri "${{KIPRJMOD}}/{LIB_FILE}")'
           '(options "")(descr "Generated from circuit.toml"))\n')
    end = text.rstrip().rfind(")")
    table.write_text(text[:end] + row + ")\n", encoding="utf-8")


def build(project_dir: Path, model_path: Optional[Path] = None, force: bool = False,
          dry_run: bool = False) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    project_dir = Path(project_dir).resolve()
    if not project_dir.is_dir():
        raise MissingInput(f"Project folder not found: {project_dir}")
    model_path = Path(model_path) if model_path else project_dir / model_mod.MODEL_FILE
    if not model_path.is_file():
        raise MissingInput(f"Circuit model not found: {model_path}")
    try:
        model = model_mod.load(model_path)
    except model_mod.ModelError as e:
        return [finding(model_path.name, "SCH_MODEL_INVALID", "your_call", p) for p in e.problems], {}

    name = project_name(project_dir)
    sheets = sorted({p.sheet for p in model.parts})
    targets = [f"{name}.kicad_sch"] + ([f"{name}-{s}.kicad_sch" for s in sheets] if len(sheets) > 1 else [])
    existing = [t for t in targets if (project_dir / t).exists()]
    if existing and not force:
        return [finding(existing[0], "SCH_EXISTS", "your_call",
                        f"{', '.join(existing)} exists and was left alone; --force replaces it (a copy is kept).")], {}

    syms, nets, findings = _load_symbols(model, project_dir)
    if findings:
        return findings, {}

    supplies = set(model.power)
    want: Dict[str, Set[str]] = {}
    on_sheets: Dict[str, Set[str]] = {}
    for part in model.parts:
        for pin in syms[part.ref].pins:
            net = nets[part.ref][pin.number]
            if net == "NC":
                continue
            want.setdefault(net, set()).add(f"{part.ref}.{pin.number}")
            on_sheets.setdefault(net, set()).add(part.sheet)
            if pin.type == "power_in":
                supplies.add(net)
    lone = [n for n, pins in want.items() if len(pins) == 1 and n not in model.power]
    if lone:
        return [finding(model_path.name, "SCH_MODEL_INVALID", "your_call",
                        f'net \'{n}\' has only one pin (use "NC" for an unused pin)') for n in sorted(lone)], {}
    shared = {n for n, s in on_sheets.items() if len(s) > 1}

    layouts = {}
    for sheet_name in sheets:
        parts = [PlacedInput(p.ref, syms[p.ref], nets[p.ref], p.group) for p in model.parts if p.sheet == sheet_name]
        try:
            sheet = place(parts, supplies)
            layouts[sheet_name] = (parts, sheet, route(sheet, parts, supplies, shared))
        except (PlacementError, ValueError) as e:
            return [finding(sheet_name, "SCH_PLACEMENT", "needs_a_look", str(e))], {}

    work = scratch_dir("irona-sch-")
    files = write_project(model, layouts, work, name, _stock(project_dir))
    upgrade(files, work)
    problems = mismatches(want, circuit.export(files[0]))
    if problems:
        return [finding(name, "SCH_NETLIST_MISMATCH", "needs_a_look", p) for p in problems], {"scratch": str(work)}

    for sheet_name, (_, _, routing) in layouts.items():
        findings += [finding(n, "SCH_LABELLED", "suggested",
                             f"Net {n} on sheet {sheet_name} has labels: no clean wire path was found.")
                     for n in sorted(routing.fallbacks)]
    findings += [finding(n, "SCH_GENERATED_SYMBOL", "suggested",
                         f"Symbol {n} was drawn from its pin table; check the pin numbers against the datasheet.")
                 for n in sorted(model.symbols)]
    data = {"files": [f.name for f in files], "parts": len(model.parts), "nets": len(want),
            "papers": {s: layouts[s][1].paper for s in sheets}, "written": not dry_run}
    if dry_run:
        return findings, data

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup, n = project_dir / "irona-out" / "sch-backup" / stamp, 1
    while backup.exists():  # two runs in one second must not overwrite the earlier copy
        n += 1
        backup = backup.with_name(f"{stamp}-{n}")
    for t in existing:
        backup.mkdir(parents=True, exist_ok=True)
        shutil.copy2(project_dir / t, backup / t)
    for f in files:
        shutil.copy2(f, project_dir / f.name)
    if model.symbols:
        _register_library(model, project_dir, backup)
    findings += [finding(p.name, "SCH_STALE_SHEET", "suggested",
                         f"{p.name} is not part of this model; delete it if nothing else uses it.")
                 for p in sorted(project_dir.glob(f"{name}-*.kicad_sch")) if p.name not in data["files"]]
    findings.append(finding(files[0].name, "SCH_WRITTEN", "suggested",
                            f"Wrote {len(files)} sheet file(s): {data['parts']} parts, {data['nets']} nets."))
    return findings, data
