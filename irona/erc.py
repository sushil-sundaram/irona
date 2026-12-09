"""
Electrical Rule Checker (ERC) for KiCad schematics (Irona EDA).

Symbols and pin types come from every sheet of a hierarchical design (`irona.design_context`). Nets come from
the project's netlist JSON when there is one (it also carries the nets that have a PWR_FLAG), otherwise from the
board's pads. Checks:
- duplicate reference designators and missing footprints
- single-pin nets (KiCad's own `unconnected-…` nets are skipped: they are deliberately single)
- input pins on a net with nothing that can drive it
- power input pins on a net with no power output, no PWR_FLAG and no connector
- pin-type conflicts (output to output, …)
"""

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("ERCValidator")

PIN_TYPES = ["input", "output", "bidirectional", "tri_state", "passive", "power_in", "power_out", "open_collector",
             "open_emitter", "unspecified", "free", "no_connect"]

# (type1, type2) -> (severity, description); looked up in both orders
PIN_CONFLICT_RULES = {
    ("output", "output"): ("ERROR", "Conflict between output pins (short circuit risk)"),
    ("output", "power_out"): ("ERROR", "Output pin connected to power output"),
    ("power_out", "power_out"): ("WARNING", "Two power output pins connected together"),
    ("open_collector", "output"): ("ERROR", "Open collector connected to standard output"),
}

# Pin types that can set the level of a net an input pin listens to (KiCad treats passive as a driver).
DRIVER_TYPES = {"output", "bidirectional", "tri_state", "passive", "power_out", "open_collector", "open_emitter",
                "unspecified"}


class ERCEngine:
    """Schematic electrical rule checker."""

    def __init__(self, schematic_path: Path, circuit_path: Optional[Path] = None):
        from irona.design_context import DesignContext
        from irona.project import Project

        self.schematic_path = Path(schematic_path).resolve()
        if not self.schematic_path.exists():
            raise FileNotFoundError(f"Schematic file not found: {self.schematic_path}")
        project = Project(self.schematic_path.parent)
        project.sch = self.schematic_path
        if circuit_path:
            project.circuit = Path(circuit_path).resolve()
        self.circuit_path = project.circuit if project.circuit and project.circuit.exists() else None

        ctx = DesignContext(project)
        self.ref_counts = ctx.ref_counts
        self.symbols: List[Dict[str, Any]] = [
            {"ref": c["ref"], "value": c["value"], "footprint": c["footprint"],
             "pins": [{"num": p["pad"], "name": p["name"], "type": p["type"]} for p in c["pins"].values()]}
            for c in ctx.components.values()
        ]
        self._pin_types = {(s["ref"], str(p["num"])): (p["type"] or "").lower() for s in self.symbols for p in s["pins"]}
        self.nets: Dict[str, List[Dict[str, Any]]] = {}
        self.power_flags: set = set()
        if self.circuit_path:
            from irona import circuit
            try:
                data = circuit.read(self.circuit_path)
                self.nets = circuit.net_nodes(data)
                self.power_flags = set(data.get("power_flags", []))
                for c in data.get("components", []):  # KiCad-resolved pin types fill gaps the libraries left
                    for num, info in c.get("pin_info", {}).items():
                        if info.get("type") and not self._pin_types.get((c["ref"], str(num))):
                            self._pin_types[(c["ref"], str(num))] = info["type"].lower()
            except (OSError, ValueError, circuit.CircuitError) as e:
                logger.warning("Error reading circuit for ERC: %s", e)
        if not self.nets:  # fall back to the board's pad nets
            self.nets = {net: [{"ref": n["ref"], "pin": n["pad"]} for n in nodes] for net, nodes in ctx.nets.items()}


    def _types_on(self, pins: List[Dict[str, Any]]) -> List[tuple]:
        out = []
        for p in pins:
            t = self._pin_types.get((p.get("ref", ""), str(p.get("pin"))))
            if t:
                out.append((p["ref"], str(p["pin"]), t))
        return out

    def run_erc(self) -> Dict[str, Any]:
        violations: List[Dict[str, Any]] = []
        warnings: List[Dict[str, Any]] = []

        for ref, count in sorted(self.ref_counts.items()):
            if count > 1:
                violations.append(_item("DUPLICATE_REFERENCE", "ERROR",
                                        f"Duplicate reference designator '{ref}' found {count} times.", ref))

        for s in self.symbols:
            if not s.get("footprint") or s["footprint"].strip() in ("", "Irona_Footprints:", "~"):
                violations.append(_item("MISSING_FOOTPRINT", "ERROR",
                                        f"Component '{s['ref']}' ({s['value']}) has no footprint assigned.", s["ref"]))

        for net_name, pins in self.nets.items():
            if net_name.startswith("unconnected-"):
                continue
            typed = self._types_on(pins)
            types = {t for _, _, t in typed}

            if len(pins) < 2:
                violations.append(_item("SINGLE_PIN_NET", "WARNING",
                                        f"Net '{net_name}' is connected to only {len(pins)} pin(s) (dangling net).", net_name))

            # Only when every pin's type is known: an untyped pin (missing library symbol) may well drive the net.
            if ("input" in types and len(typed) == len(pins) and not (types & DRIVER_TYPES)
                    and net_name not in self.power_flags):
                inputs = ", ".join(f"{r}.{n}" for r, n, t in typed if t == "input")
                violations.append(_item("INPUT_NOT_DRIVEN", "ERROR",
                                        f"Net '{net_name}' has only input pins ({inputs}); nothing drives it.", net_name))

            if "power_in" in types and "power_out" not in types and net_name not in self.power_flags:
                from_connector = any(p.get("ref", "").startswith(("J", "P", "CN", "BT")) for p in pins)
                if not from_connector and not net_name.upper().startswith(("GND", "VSS", "AGND", "DGND", "PGND")):
                    warnings.append(_item("POWER_PIN_NOT_DRIVEN", "WARNING",
                                          f"Power input pin on net '{net_name}' is not driven by any power output or PWR_FLAG.",
                                          net_name))

            for i in range(len(typed)):
                for j in range(i + 1, len(typed)):
                    r1, p1, t1 = typed[i]
                    r2, p2, t2 = typed[j]
                    rule = PIN_CONFLICT_RULES.get((t1, t2)) or PIN_CONFLICT_RULES.get((t2, t1))
                    if rule:
                        sev, descr = rule
                        msg = _item("PIN_TYPE_CONFLICT", sev,
                                    f"{descr} on net '{net_name}' between {r1}.{p1} ({t1}) and {r2}.{p2} ({t2}).", net_name)
                        (violations if sev == "ERROR" else warnings).append(msg)

        error_count = len([v for v in violations if v["severity"] == "ERROR"])
        warning_count = len(warnings) + len([v for v in violations if v["severity"] == "WARNING"])
        return {
            "status": "PASS" if error_count == 0 else "FAIL",
            "error_count": error_count,
            "warning_count": warning_count,
            "total_symbols": len(self.symbols),
            "total_nets": len(self.nets),
            "violations": violations,
            "warnings": warnings,
        }


def _item(rule: str, severity: str, description: str, item: str) -> Dict[str, Any]:
    return {"rule": rule, "severity": severity, "description": description, "item": item}
