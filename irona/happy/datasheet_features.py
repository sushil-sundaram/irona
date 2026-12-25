"""Irona: the datasheet lookups the analyzers ask for, answered from the project's stored facts (irona/facts.py)."""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2]))  # the analyzers run as scripts

from irona import facts  # noqa: E402

_VIN = {"VIN", "IN", "VI", "INPUT", "VCC", "VDD"}
_EN = {"EN", "ENABLE", "SHDN", "NSHDN", "CE", "RUN", "ON"}
_PG = {"PG", "PGOOD", "POWERGOOD"}


def get_regulator_features(mpn, project_dir=None, **_):
    """vin_pin, en_pin, en_v_ih_max and has_pg as far as the stored table says; None for an unknown part."""
    part = facts.lookup(mpn, project_dir)
    if not part or not part["pins"]:
        return None
    pin = lambda names: next((str(p["number"]) for p in part["pins"] if facts.pin_names(p.get("name", "")) & names), None)
    return {"vin_pin": pin(_VIN), "en_pin": pin(_EN), "en_v_ih_max": facts.value(part, "en_v_ih", "max"),
            "has_pg": pin(_PG) is not None, "quality": {"trusted": True}}


def get_mcu_features(mpn, **_):
    return None  # no stored fact field carries the USB features these ask for
