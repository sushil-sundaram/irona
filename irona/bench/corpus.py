"""The board sets the benchmark routes: PCBWorld's real boards (D3) and punkfab's pcb-corpus.

Irona ships none of the boards: `tools/bench/README.md` says where to get each set. pcb-corpus boards are current KiCad
designs with their own rules; their families come from the corpus's own reading of each board, which it calls a guess.
PCBWorld's tiers follow the paper: D3-A is the first 100 boards by pad count (one of which KiCad's engine cannot load), D3-B
the rest up to 100 pads, D3-C those above 100.
"""

import csv
import json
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
    tags: Optional[List[str]] = None  # families, where the set says what is on a board
    file: str = BOARD_FILE

    @property
    def board(self) -> Path:
        return self.folder / self.file

    @property
    def router_input(self) -> Optional[Path]:
        """PCBWorld's own unrouted board for the rule-based routers, with its .dsn and .kicad_pro beside it."""
        if self.file != BOARD_FILE:
            return None
        stem = BOARD_FILE.replace(".kicad_pcb", "_unrouted")
        board = self.folder.parent.with_name(self.folder.parent.name + "_dsn") / self.folder.name / (stem + ".kicad_pcb")
        return board if all(board.with_suffix(x).exists() for x in (".kicad_pcb", ".dsn", ".kicad_pro")) else None

    def families(self) -> List[str]:
        if self.tags is not None:
            return self.tags
        return [f for f, pattern in FAMILIES.items() if re.search(pattern, self.name, re.IGNORECASE)]


def _load_pcb_corpus(root: Path, family: Optional[str]) -> List[Entry]:
    features = json.loads((root / "features.json").read_text(encoding="utf-8"))
    rows = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    out = []
    for index, row in enumerate(sorted(rows, key=lambda r: (r["pads"], r["id"])), 1):
        about = features[row["id"]]
        tags = [name for name, found in (("motor", "motor-power" in about["tags"]),
                                         ("power", "switching-regulator" in about["tags"]),
                                         ("mcu", {"stm32", "esp32"} & set(about["mcu"]))) if found]
        entry = Entry(index, row["id"], root / "boards" / row["id"], row["pads"], "corpus", tags, "unrouted.kicad_pcb")
        if family is None or family in tags:
            out.append(entry)
    return out


def load(root: Path, tier: Optional[str] = None, family: Optional[str] = None) -> List[Entry]:
    """Boards under `root` (PCBWorld's <NNNN>_<name> directories, or a pcb-corpus clone), smallest first."""
    root = Path(root)
    if (root / "manifest.json").exists():
        return [] if tier else _load_pcb_corpus(root, family)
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
