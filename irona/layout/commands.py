"""`irona board init` and `irona place`: read the project, decide the geometry, have KiCad write the board,
check what it wrote, then copy it into the project (keeping a copy of what was there)."""

import json
import math
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from irona import circuit, sexpr
from irona.board import Board
from irona.contract import MissingInput, finding, scratch_dir
from irona.layout import footprints, place, settings
from irona.schgen.build import project_name
from irona import rules
from irona.rules.kicad_files import netclass_values

ORIGIN = (50.0, 50.0)  # where a new board's top-left corner sits on the sheet
_SUPPLY = re.compile(r"^\+|GND|VSS|VCC|VDD|VIN|VBUS", re.I)
Findings = List[Dict[str, Any]]


def _kicad_python(paths: List[Path]) -> List[str]:
    if shutil.which("python3") and subprocess.run(["python3", "-c", "import pcbnew"], capture_output=True).returncode == 0:
        return ["python3"]
    if shutil.which("flatpak"):
        probe = subprocess.run(["flatpak", "info", "org.kicad.KiCad"], capture_output=True)
        if probe.returncode == 0:
            return (["flatpak", "run", "--command=python3"] + [f"--filesystem={p}" for p in paths]
                    + ["org.kicad.KiCad"])
    raise MissingInput("KiCad's Python (pcbnew) was not found: install KiCad natively or as a Flatpak")


def _run_script(spec: Dict[str, Any], work: Path) -> None:
    script = work / "kicad_script.py"
    shutil.copy2(Path(__file__).with_name("kicad_script.py"), script)
    (work / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    r = subprocess.run(_kicad_python([work]) + [str(script), str(work / "spec.json")],
                       capture_output=True, text=True, timeout=900)
    if r.returncode != 0 or not Path(spec["out"]).exists():
        msg = "\n".join(l for l in (r.stderr + r.stdout).splitlines() if "Gtk" not in l).strip()
        raise RuntimeError(f"KiCad could not write the board (exit {r.returncode}): {msg[-600:]}")


def _project(project_dir: Path) -> Tuple[Path, str, Dict[str, Any]]:
    project_dir = Path(project_dir).resolve()
    if not project_dir.is_dir():
        raise MissingInput(f"Project folder not found: {project_dir}")
    path = project_dir / circuit.CIRCUIT_FILE
    if not path.exists():
        raise MissingInput(f"{path} not found: run `irona circuit export` first")
    return project_dir, project_name(project_dir), circuit.load(path)


def _backup(project_dir: Path, *files: Path) -> None:
    base = project_dir / "irona-out" / "board-backup" / time.strftime("%Y%m%d-%H%M%S")
    folder, n = base, 1
    while folder.exists():  # two runs in one second must not overwrite the earlier copy
        n += 1
        folder = base.with_name(f"{base.name}-{n}")
    for f in files:
        if f.exists():
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, folder / f.name)


def _invalid(e: settings.SettingsError) -> Findings:
    return [finding("", "BOARD_SETTINGS_INVALID", "your_call", p) for p in e.problems]


# ---------------------------------------------------------------------- board init
def board_init(project_dir: Path, force: bool = False, dry_run: bool = False) -> Tuple[Findings, Dict[str, Any]]:
    project_dir, name, data = _project(project_dir)
    pcb = project_dir / f"{name}.kicad_pcb"
    try:
        cfg = settings.load_board(project_dir / settings.BOARD_FILE)
    except settings.SettingsError as e:
        return _invalid(e), {}
    if pcb.exists() and not force:
        return [finding(pcb.name, "BOARD_EXISTS", "your_call",
                        f"{pcb.name} exists and was left alone; --force replaces it (a copy is kept).")], {}

    work = scratch_dir("irona-board-")
    findings: Findings = []
    geometry: Dict[str, footprints.Geometry] = {}

    def resolve(ref: str, fpid: str) -> Optional[Dict[str, str]]:
        try:
            source = footprints.find(fpid, project_dir)
        except footprints.FootprintMissing as e:
            findings.append(finding(ref, "FOOTPRINT_MISSING", "your_call", str(e)))
            return None
        nick, _, fp_name = fpid.partition(":")
        library = work / "libs" / f"{nick}.pretty"  # KiCad's sandbox only sees the scratch folder
        library.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, library / source.name)
        geometry[ref] = footprints.read(sexpr.parse(source.read_text(encoding="utf-8")))
        return {"library": str(library), "nick": nick, "name": fp_name}

    parts = []
    for c in data["components"]:
        found = resolve(c["ref"], c.get("footprint", ""))
        if not found:
            continue
        absent = sorted(set(c["pins"]) - set(geometry[c["ref"]].pads))
        if absent:
            findings.append(finding(c["ref"], "FOOTPRINT_PAD_MISSING", "your_call",
                                    f"{c['footprint']} has no pad {', '.join(absent)}"))
        parts.append({**found, "ref": c["ref"], "value": c.get("value", ""), "pads": c["pins"]})
    holes = [resolve(f"H{i}", cfg.hole_footprint) for i in range(1, 5)] if cfg.hole_footprint else []
    nets = sorted({n for c in data["components"] for n in c["pins"].values()})
    findings += [finding("", "BOARD_SETTINGS_INVALID", "your_call", f"zone: there is no net {z}")
                 for z, _ in cfg.zones if z not in nets]
    if findings:
        return list({(f["code"], f["message"]): f for f in findings}.values()), {}

    boxes = [geometry[p["ref"]].box for p in parts]
    if cfg.size:
        width, height = cfg.size
    else:
        room = 3 * sum((b[2] - b[0] + 1) * (b[3] - b[1] + 1) for b in boxes)
        widest = max(max(b[2] - b[0], b[3] - b[1]) for b in boxes) + 2
        width = float(math.ceil(max(math.sqrt(room * 1.3), widest)))
        height = float(math.ceil(max(width / 1.3, widest)))
    ox, oy = ORIGIN

    x, y, row = ox + width + 5, oy, 0.0  # staging rows to the right of the outline
    for part, box in zip(parts, boxes):
        w, h = box[2] - box[0], box[3] - box[1]
        if x + w > ox + width + 60:
            x, y, row = ox + width + 5, y + row + 1, 0.0
        part["at"] = [x - box[0], y - box[1]]
        x, row = x + w + 1, max(row, h)

    inset = cfg.hole_inset
    corners = ((inset, inset), (width - inset, inset), (inset, height - inset), (width - inset, height - inset))
    for i, (hole, (hx, hy)) in enumerate(zip(holes, corners), 1):
        parts.append({**hole, "ref": f"H{i}", "value": "MountingHole", "pads": {}, "board_only": True, "at": [ox + hx, oy + hy]})

    out = work / pcb.name
    pro = project_dir / f"{name}.kicad_pro"
    default = netclass_values(pro)[0].get("Default", {})
    _run_script({"mode": "init", "out": str(out), "layers": cfg.layers, "thickness": cfg.thickness, "nets": nets,
                 "parts": parts, "outline": [ox, oy, ox + width, oy + height],
                 "zones": [{"net": n, "layers": l} for n, l in cfg.zones],
                 # no thinner than the project's tracks; KiCad's own 0.25 mm when those are wider
                 "zone_min_thickness": min(0.25, float(default.get("track_width") or 0.25)),
                 "keepouts": [[k[0] + ox, k[1] + oy, k[2] + ox, k[3] + oy] for k in cfg.keepouts]}, work)

    got = {(p["fp_ref"], p["num"]): p["net_name"] for p in Board(out).pads if p["num"]}
    want = {(c["ref"], n): net for c in data["components"] for n, net in c["pins"].items()}
    wrong = sorted(k for k in set(want) | {k for k, v in got.items() if v} if want.get(k, "") != got.get(k, ""))
    if wrong:
        return [finding(f"{r}.{n}", "BOARD_NET_MISMATCH", "needs_a_look",
                        f"pad net is '{got.get((r, n), '')}', circuit.json has '{want.get((r, n), '')}'")
                for r, n in wrong], {"scratch": str(work)}

    info = {"parts": len(parts), "nets": len(nets), "size_mm": [width, height], "layers": cfg.layers,
            "written": not dry_run}
    if dry_run:
        return findings, info
    _backup(project_dir, pcb, pro)
    shutil.copy2(out, pcb)
    if not pro.exists() and (work / f"{name}.kicad_pro").exists():
        shutil.copy2(work / f"{name}.kicad_pro", pro)
    if not pro.exists():  # KiCad's Python writes none; without it the rule files are ignored
        write_project_file(pro)
    findings += _build_rules(project_dir, cfg.layers)
    findings.append(finding(pcb.name, "BOARD_WRITTEN", "suggested",
                            f"Wrote a {width:g} x {height:g} mm, {cfg.layers}-layer board with {len(parts)} "
                            f"footprints. Run `irona place` next."))
    return findings, info


def write_project_file(pro: Path) -> None:
    default = {"name": "Default", "clearance": 0.2, "track_width": 0.25, "via_diameter": 0.6, "via_drill": 0.3}
    pro.write_text(json.dumps({"meta": {"filename": pro.name, "version": 3},
                               "net_settings": {"classes": [default]}}, indent=2) + "\n", encoding="utf-8")


def _build_rules(project_dir: Path, layers: int) -> Findings:
    from irona import rules
    from irona.rules import kicad_files
    try:
        kicad_files.build(project_dir, rules.load(project_dir, layers=layers))
    except rules.PackError as e:
        return [finding("", "RULES_NOT_BUILT", "suggested", str(e))]
    return []


# ---------------------------------------------------------------------- place
@dataclass
class Scene:
    """What placing a board starts from: the parts that may move, and everything they must stay clear of."""
    pcb: Path
    data: Dict[str, Any]
    cfg: "settings.BoardSettings"
    where: "settings.Placement"
    area: place.Box
    edges: list
    items: List["place.Item"]
    obstacles: List[place.Box]
    supplies: Set[str]
    apart: Optional["place.Apart"] = None


def scene(project_dir: Path, pcb: Path, data: Dict[str, Any]) -> Union[Scene, Findings]:
    """The board as the placer sees it, or the findings that say why it cannot be placed."""
    name = pcb.stem
    root = sexpr.parse(pcb.read_text(encoding="utf-8"))
    components = {c["ref"]: c for c in data["components"]}
    try:
        cfg = settings.load_board(project_dir / settings.BOARD_FILE)
        where = settings.load_placement(project_dir / settings.PLACEMENT_FILE, components)
    except settings.SettingsError as e:
        return _invalid(e)
    board = Board(pcb)
    if not board.edges:
        return [finding(pcb.name, "BOARD_NO_OUTLINE", "your_call", "The board has nothing on Edge.Cuts.")]
    area = tuple(board.board_rect)
    edges = [segment for node in root[1:]
             if isinstance(node, list) and node and str(node[0]).startswith("gr_")
             and sexpr.value(sexpr.child(node, "layer")) == "Edge.Cuts"
             for segment in board._shape_segments(node, (0.0, 0.0), 0.0)]
    got = {(p["fp_ref"], p["num"]): p["net_name"] for p in board.pads if p["num"]}
    stale = sorted(f"{c['ref']}.{n}" for c in data["components"] for n, net in c["pins"].items()
                   if (c["ref"], n) in got and got[(c["ref"], n)] != net)
    if stale:
        return [finding(pcb.name, "BOARD_OUT_OF_SYNC", "your_call",
                        f"pad nets differ from circuit.json: {', '.join(stale[:8])}. Update the board first.")]

    supplies = set(data.get("power_flags", [])) | {
        net for c in data["components"] for pin, net in c["pins"].items()
        if c.get("pin_info", {}).get(pin, {}).get("type") in ("power_in", "power_out") or _SUPPLY.search(net)}
    items: List[place.Item] = []
    obstacles: List[place.Box] = []
    seen: Set[str] = set()
    for node in sexpr.children(root, "footprint"):
        ref = sexpr.properties(node).get("Reference", "")
        geo = footprints.read(node)
        at = sexpr.child(node, "at")
        x, y = float(at[1]), float(at[2])
        angle = float(at[3]) if len(at) > 3 else 0.0
        bottom = sexpr.value(sexpr.child(node, "layer"), default="F.Cu").startswith("B.")
        locked = "locked" in node or sexpr.value(sexpr.child(node, "locked")) == "yes"
        item = place.Item(ref, geo.box, geo.pads,
                          {p: n for p, n in components.get(ref, {}).get("pins", {}).items()
                           if not n.startswith("unconnected-")}, components.get(ref, {}).get("value", ""))
        item.copper = tuple((item.nets.get(number, ""), box) for number, box in geo.copper)
        seen.add(ref)
        if ref not in components or bottom:  # holes, logos, the other side: never moved
            if not bottom or geo.through_hole:
                obstacles.append(place.box_at(item, (x, y, angle)))
            where.fixed.pop(ref, None)
            continue
        if locked:
            where.fixed[ref] = (x - area[0], y - area[1], angle)
        items.append(item)
    for zone in sexpr.children(root, "zone"):  # rule areas drawn in KiCad, by their bounding box
        keep = sexpr.child(zone, "keepout")
        if not keep or sexpr.value(sexpr.child(keep, "footprints")) != "not_allowed":
            continue
        points = [(float(p[1]), float(p[2])) for polygon in sexpr.children(zone, "polygon")
                  for p in sexpr.children(sexpr.child(polygon, "pts") or [""], "xy")]
        if points:
            xs, ys = zip(*points)
            obstacles.append((min(xs), min(ys), max(xs), max(ys)))
    absent = sorted(set(components) - seen)
    if absent:
        return [finding(pcb.name, "BOARD_OUT_OF_SYNC", "your_call",
                        f"circuit.json has parts the board lacks: {', '.join(absent)}. Run `irona board init`.")]

    placed = {i.ref for i in items}  # settings may name parts that are not moved here
    where.edge = {r: s for r, s in where.edge.items() if r in placed}
    where.anchors = {r: a for r, a in where.anchors.items() if r in placed}
    try:
        apart = place.Apart(rules.load(project_dir).isolation())
    except rules.PackError as e:
        return [finding("rules/project.toml", "BOARD_SETTINGS_INVALID", "your_call", str(e))]
    return Scene(pcb, data, cfg, where, area, edges, items, obstacles, supplies, apart)


def place_board(project_dir: Path, force: bool = False, dry_run: bool = False) -> Tuple[Findings, Dict[str, Any]]:
    project_dir, name, data = _project(project_dir)
    pcb = project_dir / f"{name}.kicad_pcb"
    if not pcb.exists():
        raise MissingInput(f"{pcb} not found: run `irona board init` first")
    root = sexpr.parse(pcb.read_text(encoding="utf-8"))
    if not force and any(sexpr.child(root, kind) for kind in ("segment", "arc", "via")):
        return [finding(pcb.name, "BOARD_HAS_TRACKS", "your_call",
                        "The board has tracks, which moving parts would break; `irona place --force` places anyway.")], {}

    found = scene(project_dir, pcb, data)
    if isinstance(found, list):
        return found, {}
    cfg, where, area, edges = found.cfg, found.where, found.area, found.edges
    items, obstacles, supplies = found.items, found.obstacles, found.supplies
    result = place.place(items, area, supplies, where, keepouts=cfg.keepouts, obstacles=obstacles, edges=edges,
                         apart=found.apart)

    moves = {r: list(p) for r, p in result.positions.items()}
    x = area[2] + 5
    for item in items:
        if item.ref in result.unplaced:
            box = place.box_at(item, (0, 0, 0))
            moves[item.ref] = [round(x - box[0], 3), round(area[1] - box[1], 3), 0]
            x += box[2] - box[0] + 1
    findings = [finding(r, "PLACE_NO_ROOM", "your_call",
                        "No free position inside the outline; it was left beside the board.")
                for r in sorted(result.unplaced)]
    findings += [finding(r, "PLACE_FIXED_CONFLICT", "your_call", f"Held where it was told to be, but {why}.")
                 for r, why in result.conflicts]
    info = {"placed": len(result.positions), "unplaced": sorted(result.unplaced),
            "reasons": result.reasons, "written": not dry_run}
    if dry_run:  # what a preview draws and what accepting it would pin
        info["moves"] = moves
        info["boxes"] = {i.ref: list(place.box_at(i, tuple(moves[i.ref]))) for i in items if i.ref in moves}
        info["fixed"] = {r: [round(p[0] - area[0], 4), round(p[1] - area[1], 4), p[2]]
                         for r, p in result.positions.items()}
        return findings, info

    work = scratch_dir("irona-place-")
    shutil.copy2(pcb, work / pcb.name)
    for extra in (f"{name}.kicad_pro", f"{name}.kicad_dru"):
        if (project_dir / extra).exists():
            shutil.copy2(project_dir / extra, work / extra)
    out = work / "placed" / pcb.name
    out.parent.mkdir()
    _run_script({"mode": "place", "board": str(work / pcb.name), "out": str(out), "moves": moves}, work)
    _backup(project_dir, pcb)
    shutil.copy2(out, pcb)
    findings.append(finding(pcb.name, "BOARD_PLACED", "suggested",
                            f"Placed {len(result.positions)} of {len(items)} parts."))
    return findings, info
