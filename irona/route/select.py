"""Which nets are critical, how wide their tracks are, and the settings file (`routing.toml`)."""

import tomllib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set

DEFAULTS: Dict[str, Any] = {"critical": [], "min_current_a": 1.0, "temp_rise_c": 10.0, "orthoroute_above": 500,
                            "time_limit_s": 600, "optimize": False}


class SettingsError(Exception):
    def __init__(self, problems: List[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def load_settings(project_dir: Path) -> Dict[str, Any]:
    path = Path(project_dir) / "routing.toml"
    if not path.exists():
        return dict(DEFAULTS)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise SettingsError([f"routing.toml is not valid TOML: {e}"])
    problems = [f"unknown key '{k}'" for k in sorted(set(data) - set(DEFAULTS))]
    critical = data.get("critical", [])
    if not (isinstance(critical, list) and all(isinstance(n, str) for n in critical)):
        problems.append("critical must be a list of net names")
    if not isinstance(data.get("optimize", False), bool):
        problems.append("optimize must be true or false")
    for key in ("min_current_a", "temp_rise_c", "orthoroute_above", "time_limit_s"):
        value = data.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            problems.append(f"{key} must be a number above 0")
    if problems:
        raise SettingsError(problems)
    return {**DEFAULTS, **data}


def critical_nets(components: Iterable[dict], currents: Dict[str, float], hot_loop: Iterable[str],
                  zone_nets: Set[str], listed: Iterable[str], min_current: float = 1.0) -> List[str]:
    """Nets with a large load current, nets on the power-loop parts and the listed ones; never zone nets."""
    hot = set(hot_loop)
    nets, chosen = set(), set(listed)
    for c in components:
        nets.update(c["pins"].values())
        if c["ref"] in hot:
            chosen.update(c["pins"].values())
    chosen.update(n for n, amps in currents.items() if amps >= min_current)
    return sorted((chosen & nets) - set(zone_nets))


def width_for(current_a: float, temp_rise_c: float, copper_oz: float, outer: bool = True) -> float:
    """IPC-2221 track width in mm for a current, on an outer or inner layer."""
    if current_a <= 0:
        return 0.0
    area_mil2 = (current_a / ((0.048 if outer else 0.024) * temp_rise_c ** 0.44)) ** (1 / 0.725)
    return round(area_mil2 / (1.378 * copper_oz) * 0.0254, 3)
