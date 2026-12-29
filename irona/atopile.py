"""Takes a design written in atopile (atopile.io) into Irona: `ato build`, then the parts and nets of the board
atopile wrote become `circuit.json`, which `board init`, `place` and `route` read.

atopile is a separate install (`uv tool install atopile --python 3.14`); `$IRONA_ATO` names it when it is not on
PATH. Irona reads only what atopile writes in KiCad's own format: the board and its fp-lib-table.
"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from irona import circuit, sexpr
from irona.contract import MissingInput, finding
from irona.layout.footprints import _expand

TOOL = "atopile"


def command() -> str:
    found = shutil.which(os.environ.get("IRONA_ATO") or "ato")
    if not found:
        raise MissingInput("atopile is not installed. Run `uv tool install atopile --python 3.14`, or set "
                           "IRONA_ATO to the `ato` program.")
    return found


def _layout(source: Path, build: str) -> Path:
    """The board atopile writes for a build: <layout folder>/<build>/<build>.kicad_pcb."""
    for folder in ("layouts", "elec/layout"):
        board = source / folder / build / f"{build}.kicad_pcb"
        if board.exists():
            return board
    found = [p for p in sorted(source.rglob(f"{build}.kicad_pcb")) if "build" not in p.relative_to(source).parts]
    if len(found) == 1:
        return found[0]
    raise MissingInput(f"No {build}.kicad_pcb under {source}: build the project first")


def from_board(text: str) -> Dict[str, Any]:
    """circuit.json data from atopile's board."""
    root = sexpr.parse(text)
    components: List[Dict[str, Any]] = []
    nets: Dict[str, List[str]] = {}
    for node in sexpr.children(root, "footprint"):
        fields = sexpr.properties(node)
        ref = fields.get("Reference", "")
        mpn = fields.get("Partnumber", "")
        pins: Dict[str, str] = {}
        info: Dict[str, Dict[str, str]] = {}
        for pad in sexpr.children(node, "pad"):
            number = pad[1] if len(pad) > 1 and isinstance(pad[1], str) else ""
            net = sexpr.child(pad, "net")
            name = net[-1] if net and len(net) > 1 else ""
            if not number or not name or pins.get(number):
                continue
            pins[number] = name
            nets.setdefault(name, []).append(f"{ref}.{number}")
            function = sexpr.value(sexpr.child(pad, "pinfunction"), default="")
            if function:
                info[number] = {"name": function, "type": sexpr.value(sexpr.child(pad, "pintype"), default="")}
        components.append({"ref": ref, "value": fields.get("Value") or mpn, "footprint": node[1], "lib_id": "",
                           "pins": pins, "pin_info": info, "mpn": mpn, "lcsc": fields.get("LCSC", ""),
                           "manufacturer": fields.get("Manufacturer", ""),
                           "address": fields.get("atopile_address", "")})
    return {"schema": circuit.SCHEMA, "source": {"tool": TOOL, "schematic": "", "date": ""},
            "components": sorted(components, key=lambda c: circuit._ref_key(c["ref"])),
            "nets": [{"name": n, "pins": sorted(p, key=circuit._ref_key)} for n, p in sorted(nets.items())],
            "power_flags": [], "notes": {}}


def _libraries(table: Path) -> Dict[str, str]:
    """{library name: uri} from an fp-lib-table."""
    if not table.exists():
        return {}
    root = sexpr.parse(table.read_text(encoding="utf-8"))
    return {sexpr.value(sexpr.child(lib, "name")): sexpr.value(sexpr.child(lib, "uri"), default="")
            for lib in sexpr.children(root, "lib")}


def _add_libraries(target: Path, layout: Path) -> None:
    """Name atopile's footprint libraries in the board folder's fp-lib-table. Libraries already there stay."""
    table = target / "fp-lib-table"
    have = _libraries(table)
    rows = []
    for name, uri in _libraries(layout / "fp-lib-table").items():
        if name not in have:
            path = str(_expand(uri, layout).resolve()).replace("\\", "/").replace('"', '\\"')
            rows.append(f'  (lib (name "{name}") (type "KiCad") (uri "{path}") (options "") (descr "from atopile"))\n')
    if not rows:
        return
    text = table.read_text(encoding="utf-8").rstrip() if table.exists() else "(fp_lib_table\n  (version 7)\n)"
    table.write_text(text[:text.rindex(")")].rstrip() + "\n" + "".join(rows) + ")\n", encoding="utf-8")


def take(source: Path, target: Path, build: str = "default", run: bool = True, force: bool = False,
         dry_run: bool = False):
    """Build the atopile project at `source` and write `target`/circuit.json from it: (findings, data)."""
    source, target = Path(source).resolve(), Path(target).resolve()
    if not (source / "ato.yaml").exists():
        raise MissingInput(f"{source} is not an atopile project (no ato.yaml)")
    out = target / circuit.CIRCUIT_FILE
    if out.exists() and not force and circuit.load(out).get("source", {}).get("tool") != TOOL:
        return [finding("", "CIRCUIT_NOT_FROM_ATOPILE", "your_call",
                        f"{out} was not made from atopile. Pass --force to replace it.")], {}
    if run:
        proc = subprocess.run([command(), "build", "-b", build], cwd=source, capture_output=True, text=True,
                              errors="replace", env={**os.environ, "ATO_NON_INTERACTIVE": "1"}, timeout=1800)
        if proc.returncode:
            tail = (proc.stdout + proc.stderr).strip()[-1500:]
            return [finding("", "ATO_BUILD_FAILED", "your_call", f"`ato build` failed: {tail}")], {}
    board = _layout(source, build)
    data = from_board(board.read_text(encoding="utf-8"))
    findings = [finding("", "ATO_CIRCUIT_INCOMPLETE", "your_call", problem) for problem in circuit.check(data)]
    summary = {"parts": len(data["components"]), "nets": len(data["nets"]), "board": str(board), "file": None}
    if not findings and not dry_run:
        target.mkdir(parents=True, exist_ok=True)
        _add_libraries(target, board.parent)
        circuit.write(data, out)
        summary["file"] = str(out)
    return findings, summary
