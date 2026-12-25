"""How far along a board is, and which review checks have something to look at yet.

A check that needs a later stage is reported as "not run", never as a pass or a finding.
"""

from typing import Any, Dict, List

STAGES = ("unplaced", "placed", "routed")
_NEEDS_NAME = {"placed": "placement", "routed": "routing"}

# check id (or the family before its number) -> (stage it needs, what it looks at). Ids not listed need only the
# schematic or the board outline.
CHECKS = {
    "GP": ("routed", "ground planes"), "VS": ("routed", "via stitching"), "RP": ("routed", "layer-change return vias"),
    "DP": ("routed", "differential pairs"), "XT": ("routed", "crosstalk"), "BE": ("routed", "board-edge copper"),
    "CK-001": ("routed", "clock routing"), "CK-002": ("routed", "clock routing"),
    "SI-RETURN": ("routed", "return paths"), "IPC-2221": ("routed", "clearance and current density"),
    "IPC-2222": ("routed", "via aspect ratio and copper to edge"), "IPC-2223": ("routed", "teardrops"),
    "DFM-ROUTING": ("routed", "routing completion"),
    "DC": ("placed", "decoupling"), "IO": ("placed", "connector filtering"), "EF": ("placed", "EMI filters"),
    "ES": ("placed", "ESD protection paths"), "TH": ("placed", "thermal"), "SH": ("placed", "shielding"),
    "ML": ("placed", "inductor leakage"), "PD": ("placed", "power delivery impedance"),
    "SW-002": ("placed", "switch-node area"), "SW-003": ("placed", "input capacitor loop"),
    "CK-003": ("placed", "clock near connector"), "CK-004": ("placed", "crystal guard ring"),
    "TE": ("placed", "test points"), "SI-HOTLOOP": ("placed", "hot loop"), "IPC-6012": ("placed", "annular ring, mask, silk"),
}


def detect(board) -> str:
    """"unplaced" until a part has a pad inside the outline; "routed" once there are tracks as well."""
    x0, y0, x1, y1 = board.board_rect
    placed = any(x0 <= p["at"][0] <= x1 and y0 <= p["at"][1] <= y1 for f in board.footprints for p in f["pads"])
    if not placed:
        return "unplaced"
    return "routed" if board.tracks else "placed"


def needs(rule_id: str, stage: str) -> str:
    """"" when the check can run at `stage`, else what it is waiting for."""
    wanted = CHECKS.get(rule_id) or CHECKS.get(rule_id.rsplit("-", 1)[0])
    if not wanted or STAGES.index(wanted[0]) <= STAGES.index(stage):
        return ""
    return _NEEDS_NAME[wanted[0]]


def ready(findings: List[Dict[str, Any]], stage: str) -> List[Dict[str, Any]]:
    return [f for f in findings if not needs(f.get("rule_id", ""), stage)]


def not_run(stage: str) -> List[Dict[str, str]]:
    return [{"check": check, "what": what, "needs": needs(check, stage)}
            for check, (_, what) in CHECKS.items() if needs(check, stage)]
