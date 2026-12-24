"""`sim.toml`: the current paths and part powers to simulate. Everything is stated by the user; nothing is guessed."""

import math
from pathlib import Path
from typing import Any, Dict, List

from irona.contract import MissingInput

SIM_FILE = "sim.toml"


class SettingsError(Exception):
    def __init__(self, problems: List[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def _number(value: Any, above: float) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            and value > above)


def load(project_dir: Path, board) -> Dict[str, Any]:
    import tomllib  # Python 3.11+; `irona docs` imports this module in KiCad images that have 3.9

    path = Path(project_dir) / SIM_FILE
    if not path.exists():
        raise MissingInput(f"{path} not found: list the current paths ([[load]]) and part powers ([part.REF]) in it")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise SettingsError([f"{SIM_FILE} is not valid TOML: {e}"])

    problems: List[str] = []
    unknown = lambda table, known, where: problems.extend(  # noqa: E731
        f"unknown key '{k}' in {where}" for k in sorted(set(table) - set(known)))
    unknown(data, ("ambient_c", "convection_w_m2k", "load", "part"), SIM_FILE)
    cfg: Dict[str, Any] = {"ambient_c": data.get("ambient_c", 25.0),
                           "convection_w_m2k": data.get("convection_w_m2k", 15.0), "loads": [], "parts": {}}
    if not _number(cfg["ambient_c"], -273.15):
        problems.append("ambient_c must be a temperature in °C")
    if not _number(cfg["convection_w_m2k"], 0):
        problems.append("convection_w_m2k must be a number above 0")

    pads: Dict[str, str] = {f"{p['fp_ref']}.{p['num']}": p["net_name"] for p in board.pads}
    loads = data.get("load", [])
    if not (isinstance(loads, list) and all(isinstance(x, dict) for x in loads)):
        problems.append("write each current path as a [[load]] table")
        loads = []
    for i, load_ in enumerate(loads, 1):
        where = f"load {i}"
        unknown(load_, ("from", "to", "current_a", "max_drop_mv"), where)
        entry = {"from": load_.get("from"), "to": load_.get("to"), "current_a": load_.get("current_a"),
                 "max_drop_mv": load_.get("max_drop_mv", 50.0)}
        for key in ("current_a", "max_drop_mv"):
            if not _number(entry[key], 0):
                problems.append(f"{where}: {key} must be a number above 0")
        nets = []
        for key in ("from", "to"):
            pad = entry[key]
            if not isinstance(pad, str) or pad not in pads:
                problems.append(f"{where}: {key} = {pad!r} is not a pad on the board (write REF.PAD, like L1.2)")
            else:
                nets.append(pads[pad])
        if len(nets) == 2 and entry["from"] == entry["to"]:
            problems.append(f"{where}: from and to are the same pad")
        elif len(nets) == 2:
            if nets[0] != nets[1] or not nets[0]:
                problems.append(f"{where}: {entry['from']} and {entry['to']} are on different nets "
                                f"({nets[0] or 'none'}, {nets[1] or 'none'})")
            else:
                cfg["loads"].append(dict(entry, net=nets[0]))

    refs = {f["ref"] for f in board.footprints}
    parts = data.get("part", {})
    if not (isinstance(parts, dict) and all(isinstance(x, dict) for x in parts.values())):
        problems.append("write each part as a [part.REF] table")
        parts = {}
    for ref, part in parts.items():
        where = f"part.{ref}"
        unknown(part, ("power_w", "max_temp_c", "height_mm"), where)
        entry = {"max_temp_c": 85.0, **part}
        if ref not in refs:
            problems.append(f"{where}: the board has no part {ref}")
        if not _number(entry.get("power_w", 0), -1e-12):
            problems.append(f"{where}: power_w must be 0 or more")
        for key, above in (("max_temp_c", -273.15), ("height_mm", 0)):
            if key in entry and not _number(entry[key], above):
                problems.append(f"{where}: {key} is not a usable number")
        cfg["parts"][ref] = {"power_w": 0.0, **entry}

    if problems:
        raise SettingsError(problems)
    return cfg
