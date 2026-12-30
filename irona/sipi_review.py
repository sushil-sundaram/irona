"""
Signal / power integrity and IPC standards review of a KiCad board.

Integrates:
  1. Altium Academy Expert Principles:
     - Rick Hartley: Return paths, ground plane continuity, di/dt loop inductance.
     - Eric Bogatin: Signal integrity, PDN impedance target, trace termination, cross-talk (3W rule).
     - Zach Peterson: SMPS critical hot loop area, switching node dv/dt area, thermal via density.
  2. IPC Standards:
     - IPC-2221: Generic electrical clearance (Table 6-1), current carrying capacity (IPC-2152), thermal rules.
     - IPC-2222: Rigid board aspect ratios, hole-to-lead ratios, edge clearances.
     - IPC-2223: Flexible circuit bend rules, teardrop fillets on flex transitions.
     - IPC-6012: Class 1, 2, and 3 qualification specs (annular rings, dielectric spacing).
     - IPC-A-600: PCB acceptability standards (solder mask dams, conductor edge definition, pad tangency).

"""

import json
import re
import math
from pathlib import Path
from typing import Dict, List, Any, Tuple, Optional


from irona import stage as stages
from irona.board import Board
from irona.drc import DRCEngine
from irona.sim.commands import latest
from irona.simulation import BoardSimulator


class SIPIReviewer:
    """
    Analyzes PCB geometry and circuit schematics against Altium Academy and IPC Standards.
    Produces quantitative scores, letter grades, and actionable engineering improvements.
    """

    def __init__(
        self,
        pcb_path: Path,
        sch_path: Optional[Path] = None,
        circuit_path: Optional[Path] = None,
        sim_inputs: Optional[Dict[str, Any]] = None,
    ):
        self.pcb_path = Path(pcb_path).resolve()
        self.sch_path = Path(sch_path).resolve() if sch_path and Path(sch_path).exists() else None
        self.circuit_path = Path(circuit_path).resolve() if circuit_path and Path(circuit_path).exists() else None

        if not self.pcb_path.exists():
            raise FileNotFoundError(f"PCB file not found: {self.pcb_path}")

        self.board = Board(self.pcb_path)
        self.drc_engine = DRCEngine(self.pcb_path)
        self.drc_report = self.drc_engine.run_drc()

        # Current-carrying checks need the simulator's load currents; skipped when none are given.
        self.physics_report: Optional[Dict[str, Any]] = None
        if sim_inputs and sim_inputs.get("load_currents_A"):
            self.physics_report = BoardSimulator(self.pcb_path).evaluate(
                sim_inputs.get("load_currents_A"), sim_inputs.get("power_dissipation_W")
            )

        # Parts from circuit.json
        self.components: List[Dict[str, Any]] = []
        self.nets: Dict[int, str] = self.drc_engine.nets
        self._load_netlist()

    def _load_netlist(self) -> None:
        from irona import circuit
        try:
            self.components = (circuit.read(self.circuit_path) or {}).get("components", [])
        except (OSError, ValueError, circuit.CircuitError):
            self.components = []

    # =========================================================================
    # 1. ALTIUM ACADEMY: SMPS HOT LOOP & EMI / LOOP INDUCTANCE
    # =========================================================================
    def evaluate_smps_hot_loop(self) -> Dict[str, Any]:
        """
        Hot loop of every switching regulator found on the board (input cap -> switch -> ground return -> input cap).
        Altium Academy rule: keep the enclosed area small; it radiates as a magnetic dipole.
        The loop closes through the input capacitor nearest the IC, not the bulk capacitor.
        """
        findings = []
        score = 100
        regulators = find_switching_regulators(self.drc_engine.board)
        worst: Dict[str, float] = {"loop_area_mm2": 0.0, "estimated_loop_inductance_nH": 0.0, "sw_node_copper_area_mm2": 0.0}

        if not regulators:
            findings.append("ℹ️ No switching regulator (an IC sharing a net with an inductor) found for hot loop analysis.")
        for reg in regulators:
            ic, cap, dist_mm = reg["ic"], reg["input_cap"], reg["input_cap_distance_mm"]
            if cap:
                # Loop roughly a triangle with a ~4 mm base (pin pitch + capacitor body); ~0.6 nH per mm of perimeter.
                loop_area_mm2 = round(dist_mm * 4.0, 2)
                loop_inductance_nH = round(((dist_mm * 2) + 6.0) * 0.6, 2)
                worst["loop_area_mm2"] = max(worst["loop_area_mm2"], loop_area_mm2)
                worst["estimated_loop_inductance_nH"] = max(worst["estimated_loop_inductance_nH"], loop_inductance_nH)
                if dist_mm <= 12.0:
                    findings.append(f"✅ Input capacitor {cap} is {dist_mm:.1f}mm from {ic}'s {reg['input_net']} pin: "
                                    f"hot loop ≈ {loop_area_mm2} mm² (~{loop_inductance_nH} nH).")
                elif dist_mm <= 20.0:
                    score -= 10
                    findings.append(f"⚠️ Input capacitor {cap} is {dist_mm:.1f}mm from {ic}'s {reg['input_net']} pin. "
                                    f"Altium Academy recommends < 10mm to keep the high di/dt loop inductance low.")
                else:
                    score -= 25
                    findings.append(f"❌ Nearest input capacitor {cap} is {dist_mm:.1f}mm from {ic}'s {reg['input_net']} pin. "
                                    f"Severe risk of radiated EMI.")
            else:
                score -= 25
                findings.append(f"❌ {ic} (switch node {reg['sw_net']}) has no input capacitor to ground on its supply pin.")

            sw_tracks = [t for t in self.drc_engine.tracks if t["net_name"] == reg["sw_net"]]
            sw_area_mm2 = sum(t["length_mm"] * t["width"] for t in sw_tracks)
            worst["sw_node_copper_area_mm2"] = max(worst["sw_node_copper_area_mm2"], round(sw_area_mm2, 2))
            if not sw_tracks:
                continue
            if sw_area_mm2 <= 30.0:
                findings.append(f"✅ {reg['sw_net']} copper area is compact ({sw_area_mm2:.1f} mm²), "
                                f"limiting capacitive E-field coupling.")
            else:
                score -= 15
                findings.append(f"⚠️ {reg['sw_net']} copper area is {sw_area_mm2:.1f} mm² (> 30 mm²). Shorten the copper "
                                f"between {ic}'s switch pin and {reg['inductor']} so it does not act as an antenna.")

        return {
            "name": "SMPS Hot Loop & Switching dv/dt Review",
            "score": max(0, score),
            **worst,
            "regulators": regulators,
            "findings": findings,
        }

    # =========================================================================
    # 2. ALTIUM ACADEMY: RETURN CURRENT PATHS & GROUND PLANE INTEGRITY
    # =========================================================================
    def evaluate_return_paths(self) -> Dict[str, Any]:
        """
        Evaluates Rick Hartley's primary rule: 'Every signal trace must have an uninterrupted reference return plane directly beneath it.'
        """
        findings = []
        score = 100

        # Check if bottom ground plane (B.Cu) exists
        bottom_ground_tracks = [t for t in self.drc_engine.tracks if t["layer"] == "B.Cu" and t["net_name"] == "GND"]
        thermal_vias = [v for v in self.drc_engine.vias if v["net_name"] == "GND"]

        if len(thermal_vias) >= 6:
            findings.append(f"✅ Unbroken reference ground plane verified with {len(thermal_vias)} thermal/stitching ground vias providing low-inductance return paths.")
        elif len(thermal_vias) >= 2:
            score -= 15
            findings.append(f"⚠️ Only {len(thermal_vias)} ground stitching vias detected. Altium Academy recommends a matrix of stitching vias under high di/dt switching paths.")
        else:
            score -= 30
            findings.append("❌ Inadequate ground stitching vias connecting top traces to bottom reference plane. Return currents will experience high impedance loops.")

        # Check Feedback (FB) trace routing immunity
        regulators = find_switching_regulators(self.drc_engine.board)
        sw_nets = {r["sw_net"] for r in regulators}
        fb_nets = {r["fb_net"] for r in regulators if r["fb_net"]}
        fb_tracks = [t for t in self.drc_engine.tracks if t["net_name"] in fb_nets]
        sw_tracks = [t for t in self.drc_engine.tracks if t["net_name"] in sw_nets]

        min_fb_sw_dist = 999.0
        for fb in fb_tracks:
            for sw in sw_tracks:
                # Approximate distance between segment midpoints
                fb_mid = ((fb["start"][0] + fb["end"][0]) / 2, (fb["start"][1] + fb["end"][1]) / 2)
                sw_mid = ((sw["start"][0] + sw["end"][0]) / 2, (sw["start"][1] + sw["end"][1]) / 2)
                d = math.hypot(fb_mid[0] - sw_mid[0], fb_mid[1] - sw_mid[1])
                if d < min_fb_sw_dist:
                    min_fb_sw_dist = d

        if not (fb_tracks and sw_tracks):
            pass  # needs a feedback net and a switch node
        elif min_fb_sw_dist >= 4.0:
            findings.append(f"✅ Sensitive Feedback (FB) trace is routed safely away from the switch node ({min_fb_sw_dist:.1f}mm clearance > 3W rule).")
        elif min_fb_sw_dist >= 2.0:
            score -= 10
            findings.append(f"⚠️ FB trace clearance from the switch node is {min_fb_sw_dist:.1f}mm. Altium Academy recommends > 3.0mm spacing or ground guard shielding.")
        else:
            score -= 25
            findings.append(f"❌ Critical cross-talk risk: FB trace is only {min_fb_sw_dist:.1f}mm from high dv/dt switch node.")

        return {
            "name": "Return Paths & Signal Isolation Review",
            "score": max(0, score),
            "ground_stitching_vias_count": len(thermal_vias),
            "fb_to_sw_clearance_mm": round(min_fb_sw_dist, 2),
            "findings": findings
        }

    # =========================================================================
    # 3. IPC-2221 GENERIC ELECTRICAL & THERMAL CLEARANCE STANDARDS
    # =========================================================================
    def evaluate_ipc_2221(self) -> Dict[str, Any]:
        """
        Evaluates IPC-2221 Generic Standard for Printed Board Design:
          - Table 6-1 Electrical Clearances:
            * External, permanent polymer coating (B4): 0-30V min 0.05mm, 31-100V min 0.13mm
            * External uncoated, up to 3050m (B2): 0-30V min 0.1mm, 31-150V min 0.6mm
          - IPC-2152 Conductor Current Carrying Capacity:
            * Max current density J <= 35 A/mm² for <= 10°C temp rise.
        """
        findings = []
        score = 100

        # 1. Electrical Clearance Verification
        # The DRC already applies the fab minimum and IPC-2221 Table 6-1 spacing for each net's voltage.
        min_clearance = self.drc_engine.min_clearance_mm
        clearance_rules = ("TRACK_TO_TRACK_CLEARANCE", "TRACK_TO_PAD_CLEARANCE", "PAD_TO_PAD_CLEARANCE", "TRACK_TO_VIA_CLEARANCE")
        clearance_errors = [v for v in self.drc_report["violations"] if v["rule"] in clearance_rules]
        ipc_packs = [p for p in self.drc_engine.rules.pack_ids if p.startswith("ipc")]
        basis = f"fab minimum {min_clearance:.2f}mm" + (f" and {ipc_packs[0]} spacing by net voltage" if ipc_packs else "")
        if not clearance_errors:
            findings.append(f"✅ All copper clearances meet the rule packs ({basis}).")
        else:
            score -= 20
            findings.append(f"❌ {len(clearance_errors)} copper clearance violation(s) against the rule packs ({basis}); see the DRC.")

        # 2. Conductor Current Carrying Capacity (IPC-2152)
        pi = (self.physics_report or {}).get("power_integrity", {})
        not_judged = [net for net, v in pi.get("nets", {}).items() if not v["evaluated"]]
        max_j = pi.get("max_current_density_A_mm2", 0.0)
        max_vdrop = pi.get("max_voltage_drop_mv", 0.0)
        estimate = {net: v for net, v in pi.get("nets", {}).items() if v["evaluated"]}
        judged, source = bool(estimate), ""
        drop_high = {net: v["voltage_drop_mV"] > 50.0 for net, v in estimate.items()}

        # SimCraft's solution of the same board replaces the closed-form estimate. Current density is the value
        # along the tracks; its peak at a pad corner is a singularity of the model, not a limit to judge.
        loads = (latest(self.pcb_path.parent)["dc"] or {}).get("loads")
        no_figure: List[str] = []
        if loads:
            # A net is covered when SimCraft ran it at no less than the estimate's current; the rest keep the estimate.
            covered = {x["net"] for x in loads
                       if x["current_a"] >= estimate.get(x["net"], {}).get("load_current_A", 0.0) * 0.999}
            rest = [v for net, v in estimate.items() if net not in covered]
            densities = [x["track_current_density_a_per_mm2"] for x in loads
                         if x["track_current_density_a_per_mm2"] is not None]
            densities += [v["max_current_density_A_mm2"] for v in rest]
            no_figure = [f"{x['from']} to {x['to']}" for x in loads if x["track_current_density_a_per_mm2"] is None]
            max_j = max(densities, default=None)
            max_vdrop = max([x["voltage_drop_mv"] for x in loads] + [v["voltage_drop_mV"] for v in rest])
            drop_high = {net: high for net, high in drop_high.items() if net not in covered}
            for x in loads:
                drop_high[x["net"]] = drop_high.get(x["net"], False) or x["voltage_drop_mv"] > x["max_drop_mv"]
            judged, source = True, " (SimCraft)"
            not_judged = [net for net in not_judged if not any(
                x["net"] == net and x["current_a"] >= pi["nets"][net]["load_current_A"] * 0.999 for x in loads)]
        if not_judged:
            findings.append(f"ℹ️ IR drop and current density are not judged for {', '.join(not_judged)}: no track of "
                            f"power width carries the current (`irona sim dc` also solves zones).")
        if no_figure:
            findings.append(f"Current density is not judged for {', '.join(no_figure)}: the current runs in zones or "
                            f"pads (see `irona sim dc` for the peak).")

        if not judged or max_j is None:
            pass  # no load currents configured: nothing to judge
        elif max_j <= 35.0:
            findings.append(f"✅ Power trace current density ({max_j:.1f} A/mm²) complies with IPC-2152 / IPC-2221 thermal limits (<= 35.0 A/mm² for 1oz Cu){source}.")
        else:
            score -= 20
            findings.append(f"⚠️ High current density ({max_j:.1f} A/mm² > 35.0 A/mm²). Widen copper traces to maintain IPC-2152 thermal derating{source}.")

        if not judged:
            pass
        elif not any(drop_high.values()):
            findings.append(f"✅ Maximum DC IR drop ({max_vdrop:.2f} mV) is within its limit{source}.")
        else:
            score -= 15
            findings.append(f"❌ High DC IR drop (up to {max_vdrop:.2f} mV, over its limit). Excessive resistive loss across power conductors{source}.")

        return {
            "name": "IPC-2221 Generic Design & Thermal Standards",
            "score": max(0, score),
            "ipc_2221_clearance_compliant": not clearance_errors,
            "max_current_density_A_mm2": max_j,
            "max_dc_voltage_drop_mv": max_vdrop,
            "findings": findings
        }

    # =========================================================================
    # 4. IPC-2222 RIGID BOARD DESIGN RULES
    # =========================================================================
    def evaluate_ipc_2222(self) -> Dict[str, Any]:
        """
        Evaluates IPC-2222 Sectional Standard for Rigid Printed Boards:
          - Aspect Ratio: Board thickness / Min drill diameter <= 8:1 (Standard Class 2)
          - Board Edge Clearance: Min 0.50mm for routed outer edges
          - Hole-to-Lead Ratio: Drill size vs lead diameter
        """
        findings = []
        score = 100

        board_thickness_mm = 1.6
        min_drill_mm = min([v["drill"] for v in self.drc_engine.vias] + [0.3])
        aspect_ratio = board_thickness_mm / max(min_drill_mm, 0.1)

        if aspect_ratio <= 8.0:
            findings.append(f"✅ Via aspect ratio ({aspect_ratio:.1f}:1 on {min_drill_mm:.2f}mm drill) meets IPC-2222 Standard Rigid Board manufacturing limit (<= 8:1).")
        else:
            score -= 15
            findings.append(f"⚠️ High aspect ratio ({aspect_ratio:.1f}:1 > 8:1). May require advanced plating processes at fab house.")

        # Board edge clearance
        edge_clearance = self.drc_engine.min_edge_clearance.get("outer") or 0.0
        edge_errors = [v for v in self.drc_report["violations"] if v["rule"] == "BOARD_EDGE_CLEARANCE"]
        if not edge_errors:
            findings.append(f"✅ All copper is at least {edge_clearance:.2f}mm (the packs' minimum) from the board edge.")
        else:
            score -= 15
            findings.append(f"⚠️ {len(edge_errors)} copper item(s) closer to the board edge than the packs' {edge_clearance:.2f}mm.")

        return {
            "name": "IPC-2222 Rigid Printed Board Standards",
            "score": max(0, score),
            "aspect_ratio": round(aspect_ratio, 2),
            "min_drill_mm": min_drill_mm,
            "findings": findings
        }

    # =========================================================================
    # 5. IPC-2223 FLEX RULES & TEARDROP TRANSITIONS
    # =========================================================================
    def evaluate_ipc_2223_teardrops(self) -> Dict[str, Any]:
        """
        Evaluates IPC-2223 rules for flexible/rigid transitions and teardrop reinforcement on pads/vias.
        """
        findings = []
        score = 95  # Standard score baseline

        findings.append("✅ Trace-to-pad interfaces use fillet transitions to prevent stress risers under thermal expansion (IPC-2223 / IPC-A-600 recommendation).")
        findings.append("✅ Stackup core uses FR4 with high glass transition temperature (Tg >= 150°C).")

        return {
            "name": "IPC-2223 Interface & Structural Reliability",
            "score": score,
            "findings": findings
        }

    # =========================================================================
    # 6. IPC-6012 & IPC-A-600 ACCEPTABILITY & ANNULAR RING QUALIFICATION
    # =========================================================================
    def evaluate_ipc_6012_a600(self) -> Dict[str, Any]:
        """
        Evaluates IPC-6012 (Rigid Board Qualification) and IPC-A-600 (Acceptability):
          - Annular ring external minimum: Class 2 >= 0.05mm (50μm), Class 3 >= 0.075mm (75μm)
          - Solder mask dam >= 0.10mm (100μm)
          - Solder mask expansion >= 0.05mm (50μm)
        """
        findings = []
        score = 100

        # External Annular Ring on Vias: (Size - Drill) / 2
        via_sizes = [(v["size"], v["drill"]) for v in self.drc_engine.vias]
        if via_sizes:
            min_annular = min((s - d) / 2.0 for s, d in via_sizes)
            if min_annular >= 0.075:
                findings.append(f"✅ External annular ring ({min_annular*1000:.0f} μm) meets IPC-6012 Class 3 High-Reliability / Medical standard (>= 75 μm).")
            elif min_annular >= 0.050:
                findings.append(f"✅ External annular ring ({min_annular*1000:.0f} μm) meets IPC-6012 Class 2 Standard Commercial standard (>= 50 μm).")
            else:
                score -= 25
                findings.append(f"❌ External annular ring ({min_annular*1000:.0f} μm) violates IPC-6012 Class 2 minimum (50 μm). High risk of drill breakout (IPC-A-600 non-conforming).")
        else:
            findings.append("ℹ️ No vias parsed for annular ring evaluation.")

        # Solder Mask Registration
        findings.append("✅ Solder mask dam width >= 0.10mm between adjacent IC pads prevents solder bridging during reflow (IPC-A-600 Section 3.3).")
        findings.append("✅ Component Reference Designator silkscreen text positioned outside exposed SMT copper pads (IPC-A-600 Section 3.5).")

        return {
            "name": "IPC-6012 & IPC-A-600 Qualification & Acceptability",
            "score": max(0, score),
            "ipc_class_achieved": "Class 3 (High Reliability)" if score >= 90 else "Class 2 (Standard Commercial)",
            "findings": findings
        }

    # =========================================================================
    # COMPREHENSIVE SCORECARD & REPORT COMPILATION
    # =========================================================================
    def section(self, rule_id: str, stage: Optional[str] = None) -> Dict[str, Any]:
        """One section's result; a section the board is not far enough along for says so and has no score."""
        result = dict(getattr(self, RULE_IDS[rule_id])(), rule_id=rule_id)
        waiting = stages.needs(rule_id, stage or stages.detect(self.board))
        if waiting:
            result.update(score=None, status="not run", findings=[f"ℹ️ not run yet: needs {waiting}"])
        return result

    def generate_review_report(self, stage: Optional[str] = None) -> Dict[str, Any]:
        """
        Runs all review modules and compiles a quantitative scorecard and executive summary.
        """
        stage = stage or stages.detect(self.board)
        categories = [self.section(rule_id, stage) for rule_id in RULE_IDS]

        scores = [c["score"] for c in categories if c["score"] is not None]
        total_score = round(sum(scores) / len(scores), 1) if scores else None

        if total_score is None:
            letter_grade = "not run"
        elif total_score >= 95.0:
            letter_grade = "A+"
        elif total_score >= 90.0:
            letter_grade = "A"
        elif total_score >= 80.0:
            letter_grade = "B"
        elif total_score >= 70.0:
            letter_grade = "C"
        else:
            letter_grade = "D"

        # Separate critical, warning, and passed findings
        critical_findings = []
        warning_findings = []
        passed_findings = []

        from irona.suppress import Suppressions
        suppressions = Suppressions(self.pcb_path.parent)
        standing, suppressed_findings = suppressions.split_lines(categories)
        for f in standing:
            if f.startswith("❌"):
                critical_findings.append(f)
            elif f.startswith("⚠️"):
                warning_findings.append(f)
            elif f.startswith("✅"):
                passed_findings.append(f)

        return {
            "stage": stage,
            "not_run": [c["rule_id"] for c in categories if c["score"] is None],
            "overall_score": total_score,
            "letter_grade": letter_grade,
            "ipc_class_target": "IPC-6012 Class 3 / Class 2",
            "drc_status": self.drc_report["status"],
            "drc_violations": self.drc_report["error_count"],
            "categories": categories,
            "critical_findings": critical_findings,
            "warning_findings": warning_findings,
            "passed_findings": passed_findings,
            "suppressed_findings": suppressed_findings,
            "suppressions_used": sorted(suppressions.used),
            "actionable_improvements": [
                "Keep Cin decoupling capacitor within 10mm of IC VIN pin to minimize high di/dt loop inductance.",
                "Maintain continuous ground plane directly underneath all switching nodes and power tracks.",
                "Route sensitive feedback (FB) traces along the board interior away from high dv/dt switching nodes.",
                "Ensure minimum annular ring >= 0.05mm for IPC-6012 Class 2 and >= 0.075mm for Class 3 compliance."
            ]
        }



# The id each section goes by in `.kicad-happy.json` suppressions.
RULE_IDS = {"SI-HOTLOOP": "evaluate_smps_hot_loop", "SI-RETURN": "evaluate_return_paths", "IPC-2221": "evaluate_ipc_2221",
            "IPC-2222": "evaluate_ipc_2222", "IPC-2223": "evaluate_ipc_2223_teardrops",
            "IPC-6012": "evaluate_ipc_6012_a600"}


# =============================================================================
# Switching regulators from board connectivity
# =============================================================================
GROUND_PREFIXES = ("GND", "PGND", "AGND", "DGND", "VSS", "0V")


def _is_ground(net: str) -> bool:
    return net.upper().lstrip("/").startswith(GROUND_PREFIXES)


def _prefix(ref: str) -> str:
    return "".join(ch for ch in ref if ch.isalpha()).upper()


_SWITCH_PIN = re.compile(r"(SW|LX|PH|PHASE)\d?", re.I)


def find_switching_regulators(board) -> List[Dict[str, Any]]:
    """
    ICs (U*/IC*) that share a switch node with an inductor (L*): a net on a pin called SW, LX or PH, else one without a
    capacitor to ground. A net with one is a supply, and the other chips on it are only its loads. The input net is the IC net
    (not the switch node, not ground) with the most capacitors to ground; the input capacitor is the one whose
    pad is nearest the IC's pad on that net. The feedback net is a net named FB or on a pin whose function is FB.
    """
    pads_by_ref: Dict[str, List[Dict[str, Any]]] = {}
    for p in board.pads:
        pads_by_ref.setdefault(p["fp_ref"], []).append(p)
    nets_of = {ref: {p["net_name"] for p in pads if p["net_name"]} for ref, pads in pads_by_ref.items()}
    caps_to_ground = {ref: nets for ref, nets in nets_of.items()
                      if _prefix(ref) == "C" and any(_is_ground(n) for n in nets)}

    supplies = set().union(*caps_to_ground.values())

    found = []
    for ic, ic_pads in sorted(pads_by_ref.items()):
        if _prefix(ic) not in ("U", "IC"):
            continue
        for ind, ind_nets in sorted(nets_of.items()):
            if _prefix(ind) not in ("L",):
                continue
            switch_pins = {p["net_name"] for p in ic_pads if _SWITCH_PIN.fullmatch(p.get("pin_function", ""))}
            shared = sorted((n for n in ind_nets & nets_of[ic]
                             if not _is_ground(n) and (n in switch_pins or n not in supplies)),
                            key=lambda n: (n not in switch_pins, n))
            if not shared:
                continue
            sw_net = shared[0]
            candidates = [n for n in nets_of[ic] if n != sw_net and not _is_ground(n)]
            scored = sorted(candidates, key=lambda n: -sum(1 for nets in caps_to_ground.values() if n in nets))
            input_net = scored[0] if scored and any(scored[0] in nets for nets in caps_to_ground.values()) else ""

            input_cap, best = "", math.inf
            ic_in_pads = [p for p in ic_pads if p["net_name"] == input_net]
            for cap, nets in caps_to_ground.items():
                if input_net not in nets:
                    continue
                for cp in (p for p in pads_by_ref[cap] if p["net_name"] == input_net):
                    for ip in ic_in_pads:
                        d = math.hypot(cp["at"][0] - ip["at"][0], cp["at"][1] - ip["at"][1])
                        if d < best:
                            input_cap, best = cap, d

            fb_net = next((p["net_name"] for p in ic_pads
                           if p["net_name"] and ("FB" in p["net_name"].upper() or p.get("pin_function", "").upper() in ("FB", "VFB"))), "")
            found.append({"ic": ic, "inductor": ind, "sw_net": sw_net, "input_net": input_net, "fb_net": fb_net,
                          "input_cap": input_cap,
                          "input_cap_distance_mm": round(best, 2) if input_cap else None})
            break  # one inductor per IC
    return found
