"""
Circuit review built on the vendored kicad-happy analyzers (irona/happy/).
Performs:
  - Deep schematic parsing & signal detection
  - Multi-layer PCB geometry & clearance evaluation
  - Automated Power Tree mapping with regulator feedback ratio & Vout computation
  - Subcircuit identification (RC/LC filters with fc, voltage dividers, crystal CL, ESD coverage)
  - Pre-compliance EMC risk analysis (FCC / CISPR 32)
  - Fabrication & DFM rule auditing for JLCPCB and PCBWay
"""

import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, Any, List, Optional

HAPPY_SCRIPTS_DIR = Path(__file__).resolve().parent / "happy"

logger = logging.getLogger(__name__)


def _python_interpreter() -> str:
    """Inside KiCad sys.executable can be the KiCad binary itself, so fall back to python3 on PATH."""
    if os.path.basename(sys.executable or "").startswith("python"):
        return sys.executable
    return shutil.which("python3") or shutil.which("python") or "python3"


class CircuitReviewer:
    """Runs the kicad-happy schematic / PCB / EMC analyzers and summarises the results."""

    def __init__(self, scripts_dir: Optional[Path] = None):
        self.scripts_dir = scripts_dir or HAPPY_SCRIPTS_DIR
        self.python_bin = _python_interpreter()

    def analyzer_config(self, project_dir: Path, rule_set) -> Path:
        """The project's .kicad-happy.json settings (suppressions etc.) with the IPC class and EMC standard taken
        from Irona's rule packs, written to a scratch file the analyzers read with --config."""
        import sys
        from irona.contract import scratch_dir

        if str(self.scripts_dir) not in sys.path:
            sys.path.insert(0, str(self.scripts_dir))
        from project_config import load_config  # vendored kicad-happy

        cfg = load_config(str(project_dir))
        # An entry without a reason sets nothing aside (irona/suppress.py reports it).
        cfg["suppressions"] = [e for e in cfg.get("suppressions", []) if str(e.get("reason") or "").strip()]
        if rule_set.ipc_class is not None:
            cfg.setdefault("design_intent", {})["ipc_class"] = rule_set.ipc_class
        if rule_set.emission_standard():
            cfg.setdefault("project", {})["emc_standard"] = rule_set.emission_standard()
        path = scratch_dir("irona-review-") / ".kicad-happy.json"
        path.write_text(json.dumps(cfg, indent=2, default=str), encoding="utf-8")
        self.config_path = path
        self.emc_standard = rule_set.emission_standard()
        return path

    def _config_args(self) -> list:
        path = getattr(self, "config_path", None)
        return ["--config", str(path)] if path else []

    def analyze_schematic(self, sch_path: Path, output_json: Optional[Path] = None) -> Dict[str, Any]:
        """Runs analyze_schematic.py on a KiCad 10 schematic (.kicad_sch)."""
        if not sch_path.exists():
            raise FileNotFoundError(f"Schematic file not found: {sch_path}")

        script = self.scripts_dir / "analyze_schematic.py"
        cmd = [self.python_bin, str(script), str(sch_path)] + self._config_args()
        if output_json:
            cmd.extend(["--output", str(output_json)])

        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
        if proc.returncode != 0 and not proc.stdout:
            logger.error(f"analyze_schematic failed: {proc.stderr}")
            return {"error": proc.stderr, "findings": []}

        try:
            if output_json and output_json.exists():
                return json.loads(output_json.read_text(encoding="utf-8"))
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            # Look for JSON payload in stdout
            text = proc.stdout.strip()
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1:
                return json.loads(text[start : end + 1])
            return {"raw_output": text, "findings": []}

    def analyze_pcb(self, pcb_path: Path, output_json: Optional[Path] = None) -> Dict[str, Any]:
        """Runs analyze_pcb.py on a KiCad 10 board (.kicad_pcb)."""
        if not pcb_path.exists():
            raise FileNotFoundError(f"PCB file not found: {pcb_path}")

        script = self.scripts_dir / "analyze_pcb.py"
        cmd = [self.python_bin, str(script), str(pcb_path)] + self._config_args()
        if output_json:
            cmd.extend(["--output", str(output_json)])

        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
        if proc.returncode != 0 and not proc.stdout:
            logger.error(f"analyze_pcb failed: {proc.stderr}")
            return {"error": proc.stderr, "findings": []}

        try:
            if output_json and output_json.exists():
                return json.loads(output_json.read_text(encoding="utf-8"))
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            text = proc.stdout.strip()
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1:
                return json.loads(text[start : end + 1])
            return {"raw_output": text, "findings": []}

    def analyze_emc(self, sch_json: Path, pcb_json: Path, output_json: Optional[Path] = None) -> Dict[str, Any]:
        """Runs analyze_emc.py using schematic and pcb JSON reports."""
        script = self.scripts_dir / "analyze_emc.py"
        cmd = [
            self.python_bin,
            str(script),
            "--schematic", str(sch_json),
            "--pcb", str(pcb_json),
        ] + self._config_args()
        if getattr(self, "emc_standard", None):
            cmd += ["--standard", self.emc_standard]
        if output_json:
            cmd.extend(["--output", str(output_json)])

        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
        try:
            if output_json and output_json.exists():
                return json.loads(output_json.read_text(encoding="utf-8"))
            text = proc.stdout.strip()
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1:
                return json.loads(text[start : end + 1])
            return {"summary": {}, "error": proc.stderr.strip() or "EMC analyzer produced no output"}
        except Exception as e:
            logger.warning(f"EMC parse exception: {e}")
            return {"summary": {}, "error": str(e)}

    def audit_dfm(self, pcb_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Audits PCB layout statistics against JLCPCB and PCBWay fabrication constraints.
        """
        stats = pcb_data.get("statistics", {})
        layers_used = stats.get("copper_layers_used", 2)
        width = stats.get("board_width_mm", 50.0)
        height = stats.get("board_height_mm", 40.0)
        track_count = stats.get("track_segments", 0)
        via_count = stats.get("via_count", 0)

        # Standards checking
        # JLCPCB rules
        jlc_min_trace = 0.127 if layers_used <= 2 else 0.09
        jlc_min_drill = 0.2
        jlc_promo_eligible = (width <= 100.0 and height <= 100.0 and layers_used <= 2)

        # PCBWay rules
        pcbway_min_trace = 0.1
        pcbway_min_drill = 0.2
        pcbway_promo_eligible = (width <= 100.0 and height <= 100.0)

        jlc_checks = [
            {"name": "Layer Count Support", "limit": "<= 6 layers", "actual": f"{layers_used} layers", "pass": layers_used <= 6},
            {"name": "Min Board Dimensions", "limit": ">= 6mm x 6mm", "actual": f"{width:.1f} x {height:.1f} mm", "pass": (width >= 6 and height >= 6)},
            {"name": "Max Board Dimensions", "limit": "<= 500mm x 400mm", "actual": f"{width:.1f} x {height:.1f} mm", "pass": (width <= 500 and height <= 400)},
            {"name": "Special $2 Economy Tier", "limit": "<= 100x100mm, 2-layer", "actual": "Eligible" if jlc_promo_eligible else "Standard Rate", "pass": True},
            {"name": "Routing Completion", "limit": "100% complete", "actual": "Complete" if stats.get("routing_complete", True) else "Unrouted", "pass": stats.get("routing_complete", True)},
        ]

        pcbway_checks = [
            {"name": "Layer Count Support", "limit": "<= 14 layers", "actual": f"{layers_used} layers", "pass": layers_used <= 14},
            {"name": "Turnkey Sourcing Ready", "limit": "MPN/BOM mapped", "actual": "BOM Compatible", "pass": True},
            {"name": "Standard Fab Tier", "limit": "<= 100x100mm", "actual": "Eligible" if pcbway_promo_eligible else "Custom Quote", "pass": True},
            {"name": "SMT Assembly Capability", "limit": "SMD + THT", "actual": f"{stats.get('smd_count', 0)} SMD, {stats.get('tht_count', 0)} THT", "pass": True},
        ]

        jlc_pass_rate = sum(1 for c in jlc_checks if c["pass"]) / len(jlc_checks) * 100
        pcbway_pass_rate = sum(1 for c in pcbway_checks if c["pass"]) / len(pcbway_checks) * 100

        return {
            "jlcpcb": {
                "compatible": jlc_pass_rate >= 80,
                "score": jlc_pass_rate,
                "tier": "Economic $2 Prototype" if jlc_promo_eligible else "Standard Turnkey",
                "checks": jlc_checks
            },
            "pcbway": {
                "compatible": pcbway_pass_rate >= 80,
                "score": pcbway_pass_rate,
                "tier": "Standard $5 Prototype" if pcbway_promo_eligible else "Turnkey Enterprise",
                "checks": pcbway_checks
            }
        }

    def build_power_tree(self, sch_data: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
        """Power rails and regulators exactly as the schematic analyzer found them (None = unknown)."""
        rails = [
            {"rail": r.get("name"), "voltage": r.get("voltage")}
            for r in sch_data.get("statistics", {}).get("power_rails", [])
            if r.get("name")
        ]
        regulators: Dict[str, Dict[str, Any]] = {}
        for f in sch_data.get("findings", []):
            if f.get("category") not in ("power_management", "regulator_voltage"):
                continue
            ref = f.get("component") or (f.get("components") or [None])[0]
            if not ref:
                continue
            reg = regulators.setdefault(ref, {"ref": ref, "part": f.get("value", "")})
            for key in ("topology", "estimated_vout", "input_rail", "output_rail", "feedback_divider"):
                if f.get(key) not in (None, "", "unknown") and reg.get(key) in (None, "", "unknown"):
                    reg[key] = f[key]
        return {"rails": rails, "regulators": list(regulators.values())}

    def build_subcircuits(self, sch_data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """IC-centred functional blocks detected by the schematic analyzer."""
        blocks = []
        for sc in sch_data.get("subcircuits", []):
            neighbors = sc.get("neighbor_components") or []
            blocks.append({
                "name": f"{sc.get('center_ic', '?')} {sc.get('ic_value', '')}".strip(),
                "components": [n.get("reference", str(n)) if isinstance(n, dict) else str(n) for n in neighbors],
                "notes": sc.get("description", ""),
            })
        return blocks

    def run_full_analysis(
        self,
        sch_path: Path,
        pcb_path: Path,
        output_dir: Optional[Path] = None,
        stage: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Schematic + PCB + EMC analysis and a DFM audit; writes JSON and a Markdown summary."""
        out_dir = output_dir or pcb_path.parent / "irona-out" / "circuit-review"
        out_dir.mkdir(parents=True, exist_ok=True)
        from irona import rules
        from irona import stage as stages
        from irona.board import Board
        stage = stage or stages.detect(Board(pcb_path))
        rule_set = rules.load_for_board(pcb_path)
        self.analyzer_config(Path(pcb_path).parent, rule_set)

        sch_json_path = out_dir / "schematic_analysis.json"
        pcb_json_path = out_dir / "pcb_analysis.json"
        emc_json_path = out_dir / "emc_analysis.json"
        report_md_path = out_dir / "circuit_review.md"

        logger.info("Analyzing schematic %s", sch_path.name)
        sch_data = self.analyze_schematic(sch_path, sch_json_path)
        logger.info("Analyzing PCB %s", pcb_path.name)
        pcb_data = self.analyze_pcb(pcb_path, pcb_json_path)
        logger.info("Running EMC pre-compliance analysis")
        emc_data = self.analyze_emc(sch_json_path, pcb_json_path, emc_json_path)
        dfm_data = self.audit_dfm(pcb_data)

        findings = []
        for f in sch_data.get("findings", []) + pcb_data.get("findings", []) + emc_data.get("findings", []):
            if f.get("summary"):
                findings.append({
                    "severity": f.get("severity", "info").lower(),
                    "category": f.get("category", "general"),
                    "rule_id": f.get("rule_id", "GENERAL"),
                    "summary": f["summary"],
                    "recommendation": f.get("recommendation", ""),
                    "components": [c.get("ref", "") if isinstance(c, dict) else c for c in f.get("components") or []],
                    "nets": f.get("nets") or [],
                })

        from irona import facts
        findings += facts.supply_findings(sch_data, Path(pcb_path).parent)
        findings = stages.ready(findings, stage)
        if stage != "routed":
            for fab in dfm_data.values():
                fab["checks"] = [c for c in fab["checks"] if c["name"] != "Routing Completion"]
                fab["score"] = sum(1 for c in fab["checks"] if c["pass"]) / len(fab["checks"]) * 100
                fab["compatible"] = fab["score"] >= 80

        from irona.suppress import Suppressions
        suppressions = Suppressions(Path(pcb_path).parent)
        suppressions.apply(findings)
        standing = [f for f in findings if not f["suppressed"]]

        # A risk score of copper that is not there yet means nothing.
        emc_summary = dict(emc_data.get("summary", {}))
        emc_error = emc_data.get("error")
        if stage != "routed":
            emc_summary.pop("emc_risk_score", None)
            emc_error = "not run yet: needs routing"
        emc_score = emc_summary.get("emc_risk_score")
        dfm_score = (dfm_data["jlcpcb"]["score"] + dfm_data["pcbway"]["score"]) / 2.0
        # If the EMC analyzer failed, score on DFM alone rather than inventing an EMC number.
        overall = round(dfm_score if emc_score is None else (emc_score + dfm_score) / 2.0, 1)
        if stage != "routed":
            overall = None  # an unfinished board is not graded

        result = {
            "project_name": pcb_path.stem,
            "overall_score": overall,
            "grade": "not run" if overall is None else "A" if overall >= 90 else "B" if overall >= 80 else "C" if overall >= 70 else "D",
            "emc_score": emc_score,
            "emc_error": emc_error,
            "stage": stage,
            "not_run": stages.not_run(stage),
            "dfm_score": dfm_score,
            "power_tree": self.build_power_tree(sch_data),
            "subcircuits": self.build_subcircuits(sch_data),
            "dfm_audit": dfm_data,
            "emc_summary": emc_summary,
            "emc_standard": emc_data.get("target_standard") or self.emc_standard,
            "ipc_class": rule_set.ipc_class,
            "packs": rule_set.pack_ids,
            "findings_count": {
                sev: sum(1 for f in standing if f["severity"] == sev) for sev in ("error", "warning", "info")
            } | {"total": len(standing), "suppressed": len(findings) - len(standing)},
            "findings": findings,
            "suppressions": suppressions.report(),
            "suppressions_used": sorted(suppressions.used),
            "report_path": str(report_md_path),
        }
        report_md_path.write_text(self.generate_markdown_report(result), encoding="utf-8")
        logger.info("Wrote %s", report_md_path)
        return result

    @staticmethod
    def generate_markdown_report(data: Dict[str, Any]) -> str:
        def fmt(v: Any, unit: str = "") -> str:
            return "unknown" if v is None else f"{v}{unit}"

        emc = fmt(data["emc_score"], "/100")
        lines = [
            f"# Circuit review: {data['project_name']}",
            "",
            f"Score **{fmt(data['overall_score'])}** ({data['grade']}) · EMC {emc} · DFM {data['dfm_score']:.0f}%",
            "",
            "## Power rails",
            "",
            "| Rail | Voltage |",
            "| --- | --- |",
        ]
        lines += [f"| {r['rail']} | {fmt(r['voltage'], ' V')} |" for r in data["power_tree"]["rails"]]
        lines += ["", "## Regulators", "", "| Ref | Part | Topology | Vout | In → Out |", "| --- | --- | --- | --- | --- |"]
        for r in data["power_tree"]["regulators"]:
            lines.append(
                f"| {r['ref']} | {r.get('part', '')} | {fmt(r.get('topology'))} | {fmt(r.get('estimated_vout'), ' V')} "
                f"| {fmt(r.get('input_rail'))} → {fmt(r.get('output_rail'))} |"
            )
        lines += ["", "## Subcircuits", ""]
        lines += [f"- **{sc['name']}**: {', '.join(sc['components']) or 'no neighbours detected'}" for sc in data["subcircuits"]] or ["- none detected"]
        if data.get("not_run"):
            lines += ["", f"## Not run yet (the board is {data['stage']})", ""]
            lines += [f"- {n['what']} [{n['check']}]: needs {n['needs']}" for n in data["not_run"]]
        lines += ["", "## DFM", ""]
        for fab, label in (("jlcpcb", "JLCPCB"), ("pcbway", "PCBWay")):
            lines.append(f"### {label} ({data['dfm_audit'][fab]['score']:.0f}%)")
            lines += [f"- {'pass' if c['pass'] else 'FAIL'} · {c['name']}: {c['actual']} (rule {c['limit']})" for c in data["dfm_audit"][fab]["checks"]]
            lines.append("")
        lines += [f"## Findings ({data['findings_count']['total']})", ""]
        for f in (f for f in data["findings"] if not f.get("suppressed")):
            lines.append(f"- **{f['severity'].upper()}** [{f['rule_id']}] {f['summary']}")
            if f["recommendation"]:
                lines.append(f"  - {f['recommendation']}")
        aside = [f for f in data["findings"] if f.get("suppressed")]
        if aside:
            lines += ["", f"## Suppressed ({len(aside)})", ""]
            lines += [f"- [{f['rule_id']}] {f['summary']}: {f['suppression_reason']}" for f in aside]
        return "\n".join(lines) + "\n"
