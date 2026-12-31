"""
Rule packs: manufacturing, IPC and emissions limits as data (docs/IRONA_NEXT.md §3).

A pack is a TOML file (`irona/rules/packs/<id>.toml`, or `<project>/rules/packs/<id>.toml` for a project's own
packs) with an id, version, kind (`fab`, `ipc`, `emissions`), the source it was read from and when, and
`[values.<key>]` entries. Each value says how packs merge:

    min  the larger value wins (minimum spacing, widths, drills, ...)
    max  the smaller value wins (maximum layers, thickness, emission limits)
    set  only items every pack allows are kept

A project selects packs and gives its own inputs in `<project>/rules/project.toml`:

    packs = ["pcbpower-india-standard", "ipc2221-class2", "cispr32-class-b"]
    copper_oz = 1            # starting copper weight, picks `by_copper_oz` values
    outer_column = "B4"      # IPC-2221 Table 6-1 column for outer layers (B4: under solder mask)
    inner_column = "B1"
    [net_voltage]            # peak volts per net (fnmatch patterns); nets not listed count as 0 V
    "VIN" = 12
    "+48V*" = 48
    [[isolation]]            # copper of the first nets stays this far from copper of the second, whatever the
    between = [["AC_*"], ["+5V", "GND"]]   # IPC table says: what a safety standard asks between two circuits
    mm = 8.0

Without a project.toml, DEFAULT_PACKS are used with the defaults above.

The module only reads TOML (`tomllib`), so it works in KiCad's own Python without extra packages.
"""

import fnmatch
import math
import tomllib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

PACK_DIR = Path(__file__).resolve().parent / "packs"
DEFAULT_PACKS = ["pcbpower-india-standard", "ipc2221-class2", "cispr32-class-b"]
PROJECT_FILE = Path("rules") / "project.toml"
KINDS = ("fab", "ipc", "emissions")
RULES = ("min", "max", "set")
REFERENCE_DISTANCE_M = 10.0


class PackError(ValueError):
    """A pack or rules/project.toml is missing, malformed, or has no value for this project."""


def _emc_formulas():
    """irona/happy/emc_formulas.py; the vendored analyzers import each other as top-level modules."""
    import importlib
    import sys
    happy = str(Path(__file__).resolve().parent.parent / "happy")
    if happy not in sys.path:
        sys.path.insert(0, happy)
    return importlib.import_module("emc_formulas")


# --------------------------------------------------------------------------- loading
def available_packs(project_dir: Optional[Path] = None) -> Dict[str, Path]:
    """pack id -> file; a project's own packs shadow the built-in ones."""
    found = {p.stem: p for p in sorted(PACK_DIR.glob("*.toml"))}
    if project_dir:
        found.update({p.stem: p for p in sorted((Path(project_dir) / "rules" / "packs").glob("*.toml"))})
    return found


def load_pack(pack_id: str, project_dir: Optional[Path] = None) -> Dict[str, Any]:
    path = available_packs(project_dir).get(pack_id)
    if path is None:
        raise PackError(f"Unknown rule pack {pack_id!r}. Available: {', '.join(sorted(available_packs(project_dir)))}")
    try:
        pack = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise PackError(f"{path}: {e}") from e
    for field in ("id", "version", "kind", "source", "read", "values"):
        if field not in pack:
            raise PackError(f"{path}: missing `{field}`")
    if pack["id"] != pack_id:
        raise PackError(f"{path}: id {pack['id']!r} does not match the file name")
    if pack["kind"] not in KINDS:
        raise PackError(f"{path}: kind must be one of {KINDS}")
    for key, entry in pack["values"].items():
        if entry.get("rule") not in RULES:
            raise PackError(f"{path}: values.{key}.rule must be one of {RULES}")
    pack["path"] = str(path)
    return pack


def project_config(project_dir: Optional[Path]) -> Dict[str, Any]:
    cfg: Dict[str, Any] = {"packs": list(DEFAULT_PACKS), "copper_oz": 1, "outer_column": "B4", "inner_column": "B1",
                           "net_voltage": {}, "source": "defaults"}
    if project_dir:
        f = Path(project_dir) / PROJECT_FILE
        if f.exists():
            try:
                data = tomllib.loads(f.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as e:
                raise PackError(f"{f}: {e}") from e
            _check_isolation(data.get("isolation", []), f)
            cfg.update(data)
            cfg["source"] = str(f)
    return cfg


def _check_isolation(value: Any, path: Path) -> None:
    def nets(v: Any) -> bool:
        return isinstance(v, list) and bool(v) and all(isinstance(n, str) and n for n in v)

    if not (isinstance(value, list) and all(
            isinstance(x, dict) and set(x) <= {"between", "mm", "why"} and isinstance(x.get("between"), list)
            and len(x["between"]) == 2 and all(nets(side) for side in x["between"])
            and isinstance(x.get("mm"), (int, float)) and x["mm"] > 0 for x in value)):
        raise PackError(f"{path}: each [[isolation]] needs between = [[nets], [other nets]] and mm = a distance")


# --------------------------------------------------------------------------- one value of one pack
def _resolve(pack: Dict[str, Any], key: str, entry: Dict[str, Any], copper_oz: float, layers: int) -> Any:
    if "by_copper_oz" in entry:
        table = {float(k): v for k, v in entry["by_copper_oz"].items()}
        if float(copper_oz) not in table:
            raise PackError(f"Pack {pack['id']} has no {key} for {copper_oz} oz copper "
                            f"(it lists {', '.join(str(k) for k in sorted(table))} oz)")
        return table[float(copper_oz)]
    if "by_layers" in entry:
        bounds = sorted((int(k), v) for k, v in entry["by_layers"].items())
        for upto, v in bounds:
            if layers <= upto:
                return v
        raise PackError(f"Pack {pack['id']} has no {key} for {layers} copper layers")
    return entry.get("value")


# --------------------------------------------------------------------------- the merged rule set
class RuleSet:
    """The merged packs of one project, resolved for its copper weight and layer count."""

    def __init__(self, packs: Sequence[Dict[str, Any]], config: Dict[str, Any], layers: int = 2):
        self.packs = list(packs)
        self.config = config
        self.layers = layers
        self.copper_oz = config.get("copper_oz", 1)
        self.values: Dict[str, Any] = {}
        self.origin: Dict[str, List[str]] = {}       # key -> packs that set the winning value
        self.spacing_tables: List[Dict[str, Any]] = []
        self.emission_keys: List[str] = []
        rules: Dict[str, str] = {}

        for pack in self.packs:
            for key, entry in pack["values"].items():
                rule = entry["rule"]
                if key in rules and rules[key] != rule:
                    raise PackError(f"{key} is `{rules[key]}` in one pack and `{rule}` in {pack['id']}")
                rules[key] = rule
                if key == "conductor_spacing":
                    self.spacing_tables.append(dict(entry, pack=pack["id"]))
                    continue
                if key == "emissions":
                    self.emission_keys.append(entry["standard_key"])
                    continue
                v = _resolve(pack, key, entry, self.copper_oz, layers)
                if key not in self.values:
                    self.values[key], self.origin[key] = v, [pack["id"]]
                    continue
                old = self.values[key]
                if rule == "set":
                    new = [x for x in old if x in v]
                elif rule == "min":
                    new = max(old, v)
                else:
                    new = min(old, v)
                if new == v and new != old:
                    self.origin[key] = [pack["id"]]
                elif new == v == old:
                    self.origin[key].append(pack["id"])
                self.values[key] = new

        if "copper_oz" in self.values and float(self.copper_oz) not in [float(x) for x in self.values["copper_oz"]]:
            raise PackError(f"{self.copper_oz} oz copper is not offered by every selected pack "
                            f"(common: {self.values['copper_oz']})")
        if "ipc_class" in self.values and not self.values["ipc_class"]:
            raise PackError("The selected packs ask for different IPC classes")

    # ---- identity
    @property
    def pack_ids(self) -> List[str]:
        return [f"{p['id']}@{p['version']}" for p in self.packs]

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    @property
    def ipc_class(self) -> Optional[int]:
        classes = self.values.get("ipc_class")
        return int(classes[0]) if classes else None

    # ---- spacing
    def ipc_spacing(self, volts: float, column: str) -> float:
        """Largest IPC table spacing (mm) at `volts` in `column`; 0 when no IPC pack is selected."""
        best = 0.0
        for table in self.spacing_tables:
            if column not in table["columns"]:
                raise PackError(f"{table['pack']}: no column {column!r} (has {', '.join(table['columns'])})")
            i = table["columns"].index(column)
            rows = sorted(table["rows"], key=lambda r: r[0])
            v = abs(volts)
            row = next((r for r in rows if v <= r[0]), None)
            if row is not None:
                spacing = row[1 + i]
            else:
                last = rows[-1]
                spacing = last[1 + i] + (v - last[0]) * table["per_volt_above"][i]
            best = max(best, spacing)
        return best

    def net_voltage(self, net: str) -> float:
        for pattern, volts in (self.config.get("net_voltage") or {}).items():
            if net == pattern or fnmatch.fnmatchcase(net, pattern):
                return float(volts)
        return 0.0

    def voltage_between(self, net_a: str, net_b: str) -> float:
        va, vb = self.net_voltage(net_a), self.net_voltage(net_b)
        return max(abs(va), abs(vb), abs(va - vb))

    def clearance(self, outer: bool, volts: float = 0.0) -> float:
        """Minimum copper clearance (mm) on an outer or inner layer for conductors `volts` apart."""
        fab = self.get("min_clearance_outer_mm" if outer else "min_clearance_inner_mm", 0.0)
        column = self.config.get("outer_column" if outer else "inner_column")
        return max(fab, self.ipc_spacing(volts, column) if self.spacing_tables else 0.0)

    def clearance_between(self, net_a: str, net_b: str, outer: bool) -> float:
        return max(self.clearance(outer, self.voltage_between(net_a, net_b)), self.isolation_mm(net_a, net_b))

    def isolation(self) -> List[Tuple[List[str], List[str], float]]:
        """(nets, other nets, mm) for each [[isolation]] of rules/project.toml; names may be fnmatch patterns."""
        return [(list(x["between"][0]), list(x["between"][1]), float(x["mm"]))
                for x in self.config.get("isolation") or []]

    def isolation_mm(self, net_a: str, net_b: str) -> float:
        def among(net: str, patterns: List[str]) -> bool:
            return any(net == p or fnmatch.fnmatchcase(net, p) for p in patterns)

        return max([mm for a, b, mm in self.isolation()
                    if (among(net_a, a) and among(net_b, b)) or (among(net_a, b) and among(net_b, a))], default=0.0)

    def voltage_bands(self) -> List[Tuple[str, float]]:
        """(net pattern, volts) for every net with a voltage, highest first."""
        items = [(p, float(v)) for p, v in (self.config.get("net_voltage") or {}).items()]
        return sorted(items, key=lambda x: -x[1])

    # ---- emissions
    def emission_standard(self) -> Optional[str]:
        """The emc_formulas standard key to analyse against (the first emissions pack)."""
        return self.emission_keys[0] if self.emission_keys else None

    def emission_limit(self, freq_hz: float, distance_m: float = REFERENCE_DISTANCE_M) -> Optional[float]:
        """Strictest radiated limit (dBµV/m) of the selected emissions packs at `freq_hz`, scaled to `distance_m`
        with the far-field 1/r law."""
        get_emission_limit = _emc_formulas().get_emission_limit
        limits = []
        for key in self.emission_keys:
            hit = get_emission_limit(freq_hz, key)
            if hit:
                limit, at_m = hit
                limits.append(limit + 20 * math.log10(at_m / distance_m))
        return min(limits) if limits else None

    def conducted_limit(self, freq_hz: float) -> Optional[Tuple[float, float]]:
        """Strictest (quasi-peak, average) AC mains conducted limit (dBµV) of the selected emissions packs."""
        found = [hit for hit in (_emc_formulas().get_conducted_limit(freq_hz, k) for k in self.emission_keys) if hit]
        return tuple(min(column) for column in zip(*found)) if found else None

    def emission_table(self) -> List[Dict[str, Any]]:
        STANDARDS = _emc_formulas().STANDARDS
        out = []
        for key in self.emission_keys:
            if key not in STANDARDS:
                raise PackError(f"Unknown emissions standard_key {key!r}")
            out += [{"standard": key, "f_min_mhz": a, "f_max_mhz": b, "limit_dbuv_m": lim, "distance_m": d}
                    for a, b, lim, d in STANDARDS[key]]
        return out

    # ---- reporting
    def summary(self) -> Dict[str, Any]:
        return {
            "packs": self.pack_ids,
            "config": self.config.get("source"),
            "copper_oz": self.copper_oz,
            "copper_layers": self.layers,
            "values": {k: {"value": v, "from": self.origin.get(k, [])} for k, v in sorted(self.values.items())},
            "ipc_class": self.ipc_class,
            "emission_standard": self.emission_standard(),
            "net_voltage": self.config.get("net_voltage") or {},
            **({"isolation": self.config["isolation"]} if self.config.get("isolation") else {}),
            "unverified_packs": [p["id"] for p in self.packs if p.get("verified") is False],
        }


def load(project_dir: Optional[Path] = None, layers: int = 2, packs: Optional[Sequence[str]] = None) -> RuleSet:
    """The merged rule set for a project folder (or the defaults when `project_dir` is None)."""
    cfg = project_config(project_dir)
    ids = list(packs) if packs is not None else list(cfg.get("packs") or [])
    if len(set(ids)) != len(ids):
        raise PackError(f"A pack is selected twice: {ids}")
    return RuleSet([load_pack(i, project_dir) for i in ids], cfg, layers)


def load_for_board(board_path: Path, layers: Optional[int] = None) -> RuleSet:
    """Rule set for the project that holds `board_path`, resolved for the board's copper layer count."""
    board_path = Path(board_path).resolve()
    if layers is None:
        from irona.board import Board
        layers = len(Board(board_path).copper_layers)
    return load(board_path.parent, layers=layers)
