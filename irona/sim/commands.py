"""`irona sim dc` and `irona sim thermal`: run SimCraft on a copy of the board and report findings."""

import hashlib
import json
import math
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from irona import contract
from irona.board import Board
from irona.contract import MissingInput, finding, scratch_dir
from irona.project import Project
from irona.sim import copper, settings, simcraft

Findings = List[Dict[str, Any]]
HOT_K = 20.0       # the track heating SimCraft itself warns about
SHORT_MM = 2.0     # shorter necks are cooled by the copper around them


def _open(project_dir: Path) -> Tuple[Path, Path]:
    project_dir = Path(project_dir).resolve()
    if not project_dir.is_dir():
        raise MissingInput(f"Project folder not found: {project_dir}")
    pcb = Project(project_dir).pcb
    if not pcb:
        raise MissingInput(f"No .kicad_pcb in {project_dir}")
    return project_dir, Path(pcb)


def _digest(project_dir: Path, pcb: Path) -> str:
    h = hashlib.sha256(pcb.read_bytes() + b"\0")
    toml = project_dir / settings.SIM_FILE
    h.update(toml.read_bytes() if toml.exists() else b"")
    return "sha256:" + h.hexdigest()


def _settings_findings(e: settings.SettingsError) -> Findings:
    return [finding(settings.SIM_FILE, "SIM_SETTINGS_INVALID", "your_call", p) for p in e.problems]


def _nothing(what: str) -> Findings:
    return [finding(settings.SIM_FILE, "NOTHING_TO_SIMULATE", "needs_a_look", f"{settings.SIM_FILE} has no {what}.")]


def _warnings(reply: Dict[str, Any]) -> Findings:
    """SimCraft's warnings; one about the board outline means the size it simulated is made up."""
    return [finding("", "SIMCRAFT_WARNING",
                    "needs_a_look" if "outline" in w or "Edge.Cuts" in w else "suggested", w)
            for w in reply.get("warnings") or []]


def _prepare(pcb: Path) -> Tuple[Path, Path, Findings]:
    """(scratch folder, board copy for SimCraft, findings about that copy)."""
    work = scratch_dir("irona-sim-")
    copy, unfilled = simcraft.refill(pcb, work)
    board = Board(copy)
    problems: Findings = []
    if unfilled and board.zones:
        absent = unfilled == simcraft.NO_KICAD
        problems.append(finding(pcb.name, "ZONES_NOT_REFILLED", "suggested" if absent else "needs_a_look",
                                f"The zones were not refilled, so the fill saved in the board was used, which may "
                                f"be out of date ({unfilled})."))
    if not board.edges:
        problems.append(finding(pcb.name, "NO_BOARD_OUTLINE", "needs_a_look",
                                "The board has no Edge.Cuts outline, so its size is unknown: draw the outline."))
    if any(not z["filled"] for z in board.zones):
        problems.append(finding(pcb.name, "ZONES_NOT_FILLED", "needs_a_look",
                                "A copper zone has no fill, so its copper is missing from the simulation: fill all "
                                "zones in KiCad (B) and save, or install KiCad so Irona can fill them."))
    return work, copy, problems


def _save(command: str, project_dir: Path, pcb: Path, digest: str, findings: Findings, data: Dict[str, Any]) -> None:
    from irona.contract import tool_versions

    data["digest"] = digest  # of the files as they were before the run
    data["complete"] = not any(f["bucket"] == "needs_a_look" for f in findings)
    status = "fail" if any(f["bucket"] != "suggested" for f in findings) else "pass"
    doc = contract.result(f"sim {command}", project_dir, status, findings, data,
                          versions={"simcraft": tool_versions()["simcraft"]})
    out = Project(project_dir).output_dir / "sim" / f"{command}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def latest(project_dir: Path) -> Dict[str, Optional[Dict[str, Any]]]:
    """The data of the last dc and thermal runs; None when there is none, the run was incomplete, or the board or
    sim.toml changed since."""
    out: Dict[str, Optional[Dict[str, Any]]] = {"dc": None, "thermal": None}
    try:
        project_dir, pcb = _open(project_dir)
        digest = _digest(project_dir, pcb)
    except (MissingInput, OSError):
        return out
    for command in out:
        path = Project(project_dir).output_dir / "sim" / f"{command}.json"
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if doc["data"]["digest"] == digest and doc["data"]["complete"]:
                out[command] = dict(doc["data"], status=doc["status"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return out


def _dc_row(board, x: Dict[str, Any], r: Dict[str, Any]) -> Tuple[Dict[str, Any], Findings]:
    """One path's figures and findings from SimCraft's reply and the tracks that carry the whole current."""
    amps = x["current_a"]
    listed = r.get("tracks_by_current") or []
    # the same stub rule SimCraft uses: a stretch shorter than the track is wide is no "track"
    series = [t for t in copper.series_tracks(board, x["from"], x["to"]) if t["exposed_mm"] >= t["width_mm"] > 0]
    # tracks that carry most of the current; side branches in SimCraft's list say nothing about this path
    main = [t for t in listed if t.get("current_a", 0.0) >= amps / 2]
    density = [t["current_density_a_per_mm2"] for t in main]
    density += [amps / (t["width_mm"] * copper.COPPER_MM) for t in series]
    rise = [t["ipc2221_temperature_rise_c"] for t in main if t.get("length_mm", SHORT_MM) >= SHORT_MM]
    rise += [copper.ipc2221_rise(amps, t["width_mm"], t["layer"] in ("F.Cu", "B.Cu"))
             for t in series if t["exposed_mm"] >= SHORT_MM]
    row = dict(x, voltage_drop_mv=r["voltage_drop_mv"], resistance_mohm=r["resistance_mohm"], power_w=r["power_w"],
               peak_current_density_a_per_mm2=r["max_current_density_a_per_mm2"],
               track_current_density_a_per_mm2=max(density) if density else None,
               track_temperature_rise_c=max(rise, default=0.0) if density else None)

    over = row["voltage_drop_mv"] > x["max_drop_mv"]
    peak = f"peak {row['peak_current_density_a_per_mm2']:.0f} A/mm²"
    tracks = (f"tracks up to {row['track_current_density_a_per_mm2']:.0f} A/mm², "
              f"+{row['track_temperature_rise_c']:.1f} K, {peak}" if density else peak)
    found = [finding(x["net"], "DC_DROP_HIGH" if over else "DC_DROP", "your_call" if over else "suggested",
                     f"{x['from']} -> {x['to']} at {amps:g} A: {row['voltage_drop_mv']:.1f} mV drop "
                     f"(limit {x['max_drop_mv']:g} mV), {tracks}.")]
    if not density:
        found.append(finding(x["net"], "DC_NO_TRACK_FIGURE", "suggested",
                             f"{x['from']} -> {x['to']} runs through zones or pads, so no track heating is judged; "
                             f"check the {peak} where the copper narrows."))
    elif row["track_temperature_rise_c"] > HOT_K:
        found.append(finding(x["net"], "DC_TRACK_HOT", "your_call",
                             f"{x['from']} -> {x['to']}: a track would heat by about "
                             f"{row['track_temperature_rise_c']:.0f} K (IPC-2221, over {HOT_K:g} K): widen it."))
    return row, found


def run_dc(project_dir: Path) -> Tuple[Findings, Dict[str, Any]]:
    project_dir, pcb = _open(project_dir)
    digest = _digest(project_dir, pcb)
    try:
        cfg = settings.load(project_dir, Board(pcb))
    except settings.SettingsError as e:
        return _settings_findings(e), {}
    if not cfg["loads"]:
        return _nothing("[[load]] entries"), {}
    work, copy, findings = _prepare(pcb)
    loads = []
    try:
        board = Board(copy)
        with simcraft.session() as sc:
            for x in cfg["loads"]:
                try:
                    r = sc.pcb_dc(path=str(copy), current=x["current_a"], temperature_c=cfg["ambient_c"],
                                  **{"from": x["from"], "to": x["to"]}).data
                except RuntimeError as e:  # SimCraft refused this path: the others are still worth having
                    findings.append(finding(x["net"], "DC_PATH_FAILED", "needs_a_look",
                                            f"{x['from']} -> {x['to']} was not simulated: {e}"))
                    continue
                row, found = _dc_row(board, x, r)
                loads.append(row)
                findings += found
                findings += [f for f in _warnings(r) if f not in findings]
    finally:
        shutil.rmtree(work, ignore_errors=True)
    data = {"loads": loads}
    _save("dc", project_dir, pcb, digest, findings, data)
    return findings, data


def run_thermal(project_dir: Path, mesh_mm: float = 0.5) -> Tuple[Findings, Dict[str, Any]]:
    project_dir, pcb = _open(project_dir)
    if not (math.isfinite(mesh_mm) and mesh_mm > 0):
        return [finding("", "SIM_SETTINGS_INVALID", "your_call", "--mesh must be a size in mm above 0")], {}
    digest = _digest(project_dir, pcb)
    try:
        cfg = settings.load(project_dir, Board(pcb))
    except settings.SettingsError as e:
        return _settings_findings(e), {}
    parts = cfg["parts"]
    if not sum(p["power_w"] for p in parts.values()) > 0:
        return _nothing("part with power_w above 0"), {}
    work, copy, findings = _prepare(pcb)
    try:
        with simcraft.session() as sc:
            sc.new_model()
            imported = sc.import_kicad(path=str(copy), power={r: p["power_w"] for r, p in parts.items()},
                                       heights={r: p.get("height_mm", 1.0) for r, p in parts.items()}).data
            sc.set_analysis(type="steady_thermal")
            sc.add_convection(faces="all", coefficient=cfg["convection_w_m2k"], ambient=cfg["ambient_c"])
            sc.set_mesh(element_size_mm=mesh_mm)
            solved = sc.solve().data
            boxes = {b["name"]: b["shape"] for b in sc.get_model().data["bodies"] if b["shape"]["type"] == "box"}
            temps = {}
            for ref in parts:
                if ref not in boxes:
                    continue
                low, size = boxes[ref]["min"], boxes[ref]["size"]
                # top parts sit above the board (z from 0), bottom parts below it: probe the face away from it
                z = low[2] if low[2] < 0 else low[2] + size[2]
                point = [low[0] + size[0] / 2, low[1] + size[1] / 2, z]
                temps[ref] = sc.probe(point=point).data["values"]["temperature"]
    except RuntimeError as e:  # SimCraft's refusal (an empty body, a mesh too coarse): report it, keep the rest
        return findings + [finding(pcb.name, "SIMCRAFT_ERROR", "needs_a_look",
                                   f"SimCraft could not solve the board: {e}")], {}
    finally:
        shutil.rmtree(work, ignore_errors=True)

    rows = {}
    for ref, p in parts.items():
        if ref not in temps:
            findings.append(finding(ref, "PART_NOT_SIMULATED", "needs_a_look",
                                    f"SimCraft made no body for {ref}, so it has no temperature."))
            continue
        rows[ref] = {"temp_c": round(temps[ref], 1), "power_w": p["power_w"], "max_temp_c": p["max_temp_c"]}
        over = temps[ref] > p["max_temp_c"]
        findings.append(finding(ref, "PART_TOO_HOT" if over else "PART_TEMP", "your_call" if over else "suggested",
                                f"{ref}: {temps[ref]:.1f} °C at {p['power_w']:g} W (limit {p['max_temp_c']:g} °C)."))
    peak = solved["fields"]["temperature"]["max"]
    findings.append(finding(pcb.name, "BOARD_TEMP", "suggested",
                            f"Hottest point {peak:.1f} °C at {cfg['ambient_c']:g} °C ambient, "
                            f"{cfg['convection_w_m2k']:g} W/(m²·K) on all faces."))
    findings += _warnings(imported) + [f for f in _warnings(solved) if f not in _warnings(imported)]
    data = {"parts": rows, "board_max_c": round(peak, 1), "ambient_c": cfg["ambient_c"],
            "convection_w_m2k": cfg["convection_w_m2k"], "mesh_mm": mesh_mm}
    _save("thermal", project_dir, pcb, digest, findings, data)
    return findings, data


def run_quick(project_dir: Path) -> Tuple[Findings, Dict[str, Any]]:
    """The lumped estimate: one temperature for the whole board, no conduction."""
    from irona.simulation import BoardSimulator

    project_dir, pcb = _open(project_dir)
    try:
        cfg = settings.load(project_dir, Board(pcb))
    except settings.SettingsError as e:
        return _settings_findings(e), {}
    power = {r: p["power_w"] for r, p in cfg["parts"].items()}
    if not sum(power.values()) > 0:
        return _nothing("part with power_w above 0"), {}
    est = BoardSimulator(pcb, ambient_temp_c=cfg["ambient_c"]).run_thermal_sim(power)
    peak = est["max_junction_temp_c"]
    findings = [finding(pcb.name, "QUICK_ESTIMATE", "suggested",
                        f"Rough estimate {peak} °C. It ignores conduction in the board and copper; "
                        f"run `irona sim thermal` for SimCraft's result.")]
    findings += [finding(ref, "PART_TOO_HOT", "your_call",
                         f"{ref}: the estimate {peak} °C is over its limit of {p['max_temp_c']:g} °C.")
                 for ref, p in cfg["parts"].items() if p["power_w"] > 0 and peak > p["max_temp_c"]]
    return findings, {"board_max_c": peak, "ambient_c": cfg["ambient_c"]}
