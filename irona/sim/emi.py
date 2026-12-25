"""`irona sim emi`: the field a switching node's voltage radiates through the board copper, against the limit line.

SimCraft solves the board once per node with a 1 V source (the solve is linear), and the result is scaled by the node's
own trapezoidal spectrum. It sees the node's voltage against its ground plane only: not the current loop through the
switch and its input capacitor, and not cables.
"""

import math
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

from irona import rules
from irona.board import Board
from irona.contract import MissingInput, finding
from irona.sim import settings, simcraft
from irona.sim.commands import Findings, _digest, _nothing, _open, _prepare, _save, _settings_findings, _warnings

BAND_HZ = (30e6, 1e9)
PORT_OHM = 50.0
PADDING_MM = 300  # air around the board: a quarter wave from about 250 MHz up
# Below this the absorbing boundary sits in the near field and the solved values change with the padding (tens of dB at
# 30 MHz); above it they do not. A small capacitive node's field rises as frequency squared, so that law fills the gap.
SOLVED_FROM_HZ = 250e6
DISTANCE_M = 10
RECEIVER_HZ = 120e3  # CISPR bandwidth: harmonics closer together than this are read as one


def envelope_v(n: int, node: Dict[str, Any]) -> float:
    """Peak amplitude (V) of harmonic `n`, never below the trapezoid's own (no nulls: real duty cycles move them)."""
    volts, duty, f, rise = node["volts"], node["duty"], node["freq_hz"], node["rise_ns"] * 1e-9
    return (2 * volts * duty * min(1.0, 1 / (n * math.pi * duty)) * min(1.0, 1 / (n * math.pi * rise * f)))


def _interpolate(points: List[Tuple[float, float]], x: float) -> float:
    """Value at `x` on a curve sampled along a logarithmic axis; the ends are held."""
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * math.log(x / x0) / math.log(x1 / x0)
    return points[-1][1]


def _per_node_volt(results: Dict[str, Any]) -> List[Tuple[float, float]]:
    """(Hz, dBµV/m at 10 m for 1 V peak *on the node*) from SimCraft's curve for 1 V behind the port resistor."""
    name = next((n for n in results["curves"]["series"] if n.startswith(f"E at {DISTANCE_M} m")), None)
    if not name:
        raise RuntimeError("SimCraft returned no field at 10 m")
    s = results["s_parameters"]
    z = [(f, complex(*v)) for f, v in zip(s["freq_hz"], s["Zin1"])]
    out = []
    for ghz, db in results["curves"]["series"][name]:
        f = ghz * 1e9
        zin = min(z, key=lambda p: abs(p[0] - f))[1]
        out.append((f, db + 20 * math.log10(abs(zin + PORT_OHM) / max(abs(zin), 1e-9))))
    return out


def extrapolate_low(per_volt: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Replaces the values below SOLVED_FROM_HZ with 40 dB per decade down from the first solved one."""
    f_ref, db_ref = next((p for p in per_volt if p[0] >= SOLVED_FROM_HZ), per_volt[-1])
    low = [BAND_HZ[0] * (f_ref / BAND_HZ[0]) ** (i / 8) for i in range(8)]
    return ([(f, db_ref + 40 * math.log10(f / f_ref)) for f in low]
            + [p for p in per_volt if p[0] >= f_ref])


def _capacitive(results: Dict[str, Any]) -> bool:
    s = results["s_parameters"]
    return all(v[1] < 0 for f, v in zip(s["freq_hz"], s["Zin1"]) if f <= SOLVED_FROM_HZ)


def spectrum(node: Dict[str, Any], per_volt: List[Tuple[float, float]], limit) -> List[Dict[str, float]]:
    f0 = node["freq_hz"]
    together = max(1.0, RECEIVER_HZ / f0)
    rows = []
    for n in range(max(1, math.ceil(BAND_HZ[0] / f0)), int(BAND_HZ[1] // f0) + 1):
        f = n * f0
        amplitude = envelope_v(n, node) * together
        if amplitude <= 0:
            continue
        field = _interpolate(per_volt, f) + 20 * math.log10(amplitude)
        allowed = limit(f, DISTANCE_M)
        if allowed is not None:
            rows.append({"freq_mhz": f / 1e6, "field_dbuv_m": field, "limit_dbuv_m": allowed, "margin_db": allowed - field})
    return rows


def _ground_layer(board, pad, ground: str, heights: Dict[str, float]):
    """The nearest other copper layer with a filled `ground` zone under the pad."""
    x, y = pad["at"]
    own = pad["copper_layers"][0] if pad["copper_layers"] else "F.Cu"
    covering = []
    for z in board.zones:
        if z["net_name"] == ground and z["filled"] and z["layer"] != own and z["layer"] in heights:
            pts = z["polygon"]
            inside = False
            for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
                if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                    inside = not inside
            if inside:
                covering.append(z["layer"])
    return own, min(covering, key=lambda l: abs(heights[l] - heights[own]), default=None)


def run_emi(project_dir: Path, mesh_mm: float = 0.5) -> Tuple[Findings, Dict[str, Any]]:
    project_dir, pcb = _open(project_dir)
    if not (math.isfinite(mesh_mm) and mesh_mm > 0):
        return [finding("", "SIM_SETTINGS_INVALID", "your_call", "--mesh must be a size in mm above 0")], {}
    digest = _digest(project_dir, pcb)
    try:
        cfg = settings.load(project_dir, Board(pcb))
    except settings.SettingsError as e:
        return _settings_findings(e), {}
    if not cfg["emi"]:
        return _nothing("[[emi]] entries"), {}
    packs = rules.load_for_board(pcb)
    if not packs.emission_keys:
        raise MissingInput("no emissions rule pack is selected, so there is no limit to compare with")
    work, copy, findings = _prepare(pcb)
    nodes = []
    try:
        board = Board(copy)
        x0, _, _, y1 = board.board_rect
        with simcraft.session() as sc:
            for node in cfg["emi"]:
                pad = next(p for p in board.pads if f"{p['fp_ref']}.{p['num']}" == node["node"])
                sc.new_model()
                imported = sc.import_kicad(path=str(copy)).data
                if not imported.get("copper_layers"):
                    raise MissingInput("this SimCraft has no board copper in its field solver (it needs P4.8a): "
                                       "update it, or point SIMCRAFT_BIN and SIMCRAFT_PYTHON at a build that has it")
                heights = {l["layer"]: l["height_mm"] for l in imported["copper_layers"]}
                own, ground = _ground_layer(board, pad, node["ground"], heights)
                if not ground:
                    findings.append(finding(node["node"], "EMI_NO_PLANE", "needs_a_look",
                                            f"No filled {node['ground']} zone under {node['node']} on another layer, "
                                            f"so it was not simulated."))
                    continue
                x, y = pad["at"][0] - x0, y1 - pad["at"][1]  # SimCraft's frame: origin at a corner, y up
                sc.add_enclosure(padding_mm=[PADDING_MM] * 6)
                sc.set_analysis(type="broadband_em", freq_min_ghz=BAND_HZ[0] / 1e9, freq_max_ghz=BAND_HZ[1] / 1e9,
                                em_boundary="open", ground_plane=True)
                sc.set_mesh(element_size_mm=mesh_mm)
                sc.add_lumped_port(**{"from": [x, y, heights[ground]], "to": [x, y, heights[own]],
                                      "voltage": 1.0, "impedance": PORT_OHM})
                solved = sc.solve().data
                results = sc.get_results().data
                per_volt = _per_node_volt(results)
                if _capacitive(results):
                    per_volt = extrapolate_low(per_volt)
                else:  # something ties the node to the plane: the law does not hold, so only the solved part is judged
                    per_volt = [p for p in per_volt if p[0] >= SOLVED_FROM_HZ]
                    findings.append(finding(node["node"], "EMI_LOW_BAND_NOT_JUDGED", "needs_a_look",
                                            f"{node['net']} is not a capacitive node, so nothing below "
                                            f"{SOLVED_FROM_HZ / 1e6:.0f} MHz was judged."))
                rows = spectrum(node, per_volt, packs.emission_limit)
                rows = [r for r in rows if r["freq_mhz"] * 1e6 >= per_volt[0][0]]
                for w in _warnings(imported) + _warnings(solved):
                    if w not in findings:
                        findings.append(w)
                if not rows:
                    findings.append(finding(node["node"], "EMI_NO_HARMONICS", "suggested",
                                            f"{node['net']}: no harmonic between 30 MHz and 1 GHz."))
                    continue
                worst = min(rows, key=lambda r: r["margin_db"])
                margin = worst["margin_db"]
                code, bucket = (("EMI_OVER_LIMIT", "your_call") if margin < 0 else
                                ("EMI_CLOSE", "suggested") if margin < 6 else ("EMI_UNDER_LIMIT", "suggested"))
                findings.append(finding(
                    node["node"], code, bucket,
                    f"{node['net']}: {worst['field_dbuv_m']:.0f} dBµV/m at {worst['freq_mhz']:.0f} MHz, {DISTANCE_M} m, "
                    f"against a limit of {worst['limit_dbuv_m']:.0f} ({abs(margin):.0f} dB "
                    f"{'over' if margin < 0 else 'under'}; estimate ±6 dB, switch-node voltage only, no cables).",
                    at=pad["at"]))
                nodes.append(dict(node, worst=worst, per_volt=[[f / 1e6, db] for f, db in per_volt], worst_ten=sorted(rows, key=lambda r: r["margin_db"])[:10]))
    except RuntimeError as e:
        return findings + [finding(pcb.name, "SIMCRAFT_ERROR", "needs_a_look",
                                   f"SimCraft could not solve the board: {e}")], {}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    data = {"nodes": nodes, "distance_m": DISTANCE_M, "mesh_mm": mesh_mm, "padding_mm": PADDING_MM,
            "packs": packs.pack_ids}
    _save("emi", project_dir, pcb, digest, findings, data)
    return findings, data
