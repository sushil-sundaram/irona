"""The PCBWorld real-board set (D3), as its preparation scripts lay it out on disk.

Irona ships none of the boards: `tools/bench/README.md` says how to build the set from the public PCBench repository.
Tiers follow the paper: D3-A is the first 100 boards by pad count (one of which KiCad's engine cannot load), D3-B
the rest up to 100 pads, D3-C those above 100.
"""

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from irona.contract import MissingInput

BOARD_FILE = "processed_v9_guide_v3.kicad_pcb"
CSV_FILE = "pcb_characteristics_exacad_sorted.csv"
NOT_LOADABLE = "karabas-nano_wifi_revA"  # left out of D3-A by the paper

# Picked by folder name, so a family is a first guess, not a reading of the schematic.
FAMILIES = {
    "motor": r"bldc|brushless|motor|stepper|vesc|tmc\d|drv8|inverter|(^|[_-])esc([_-]|$)|(^|[_-])foc([_-]|$)",
    "power": r"buck|step.?down|dc.?dc|regulator|smps|psu|power|charger",
    "mcu": r"stm32|esp.?32|bluepill|nucleo",
}


@dataclass
class Entry:
    index: int
    name: str
    folder: Path
    pads: int
    tier: str

    @property
    def board(self) -> Path:
        return self.folder / BOARD_FILE

    @property
    def router_input(self) -> Optional[Path]:
        """PCBWorld's own unrouted board for the rule-based routers, with its .dsn and .kicad_pro beside it."""
        stem = BOARD_FILE.replace(".kicad_pcb", "_unrouted")
        board = self.folder.parent.with_name(self.folder.parent.name + "_dsn") / self.folder.name / (stem + ".kicad_pcb")
        return board if all(board.with_suffix(x).exists() for x in (".kicad_pcb", ".dsn", ".kicad_pro")) else None

    def families(self) -> List[str]:
        return [f for f, pattern in FAMILIES.items() if re.search(pattern, self.name, re.IGNORECASE)]


def load(root: Path, tier: Optional[str] = None, family: Optional[str] = None) -> List[Entry]:
    """Boards under `root` (the folder holding the <NNNN>_<name> directories), smallest first."""
    root = Path(root)
    table = root / CSV_FILE
    if not table.exists():
        raise MissingInput(f"{table} not found: build the board set first (tools/bench/README.md)")
    with table.open(encoding="utf-8") as f:
        pads = {row["sample"]: int(row["pins"]) for row in csv.DictReader(f)}
    out = []
    for folder in sorted(root.glob("[0-9][0-9][0-9][0-9]_*")):
        index, name = int(folder.name[:4]), folder.name[5:]
        count = pads.get(folder.name, pads.get(name))
        if count is None:
            raise MissingInput(f"{CSV_FILE} has no row for {folder.name}")
        where = "A" if index <= 100 else "B" if count <= 100 else "C"
        if where == "A" and name.endswith(NOT_LOADABLE):
            continue
        entry = Entry(index, name, folder, count, where)
        if (tier is None or where == tier) and (family is None or family in entry.families()):
            out.append(entry)
    return out
