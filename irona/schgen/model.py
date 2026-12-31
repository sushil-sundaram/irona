"""Reads `circuit.toml`. The file is data only; every problem in it is reported at once."""

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

MODEL_FILE = "circuit.toml"
PIN_TYPES = ("input", "output", "bidirectional", "tri_state", "passive", "free", "unspecified", "power_in",
             "power_out", "open_collector", "open_emitter", "no_connect")
SIDES = ("left", "right", "top", "bottom")
_REF = re.compile(r"^[A-Za-z]+[0-9]+$")
_BAD_NET = re.compile(r'[\x00-\x1f"\\/{}\s]')
_SHEET = re.compile(r"^[A-Za-z0-9_-]+$")


class ModelError(Exception):
    def __init__(self, problems: List[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class PinDef:
    number: str
    name: str = ""
    type: str = "passive"
    side: str = "left"


@dataclass(frozen=True)
class Part:
    ref: str
    symbol: str
    value: Optional[str]
    footprint: Optional[str]
    sheet: str
    group: Optional[str]
    pins: Dict[str, str]
    fields: Dict[str, str] = field(default_factory=dict)  # MPN, Manufacturer, Datasheet, ...


@dataclass(frozen=True)
class Model:
    power: List[str]
    notes: Dict[str, str]
    parts: List[Part]
    symbols: Dict[str, List[PinDef]]


def _unknown(table: dict, allowed: tuple, where: str, problems: List[str]) -> None:
    for key in table:
        if key not in allowed:
            problems.append(f"{where}: unknown key '{key}'")


def _table(value, what: str, problems: List[str]) -> dict:
    if isinstance(value, dict):
        return value
    problems.append(f"{what} must be a table")
    return {}


def _tables(value, what: str, problems: List[str]) -> List[dict]:
    if isinstance(value, list) and all(isinstance(v, dict) for v in value):
        return value
    problems.append(f"{what} must be a list of tables")
    return []


def _symbols(data: dict, problems: List[str]) -> Dict[str, List[PinDef]]:
    out = {}
    for name, table in data.items():
        where = f"symbol {name}"
        if not _SHEET.match(name) or not isinstance(table, dict) or not isinstance(table.get("pins"), list):
            problems.append(f"{where}: needs a plain name and a 'pins' list")
            continue
        _unknown(table, ("pins",), where, problems)
        pins, seen = [], set()
        for raw in _tables(table["pins"], f"{where}: pins", problems):
            _unknown(raw, ("number", "name", "type", "side"), where, problems)
            pin = PinDef(str(raw.get("number", "")), str(raw.get("name", "")), raw.get("type", "passive"),
                         raw.get("side", "left"))
            if not pin.number:
                problems.append(f"{where}: a pin has no number")
            if pin.number in seen:
                problems.append(f"{where}: pin number {pin.number} is repeated")
            if pin.type not in PIN_TYPES:
                problems.append(f"{where}: unknown pin type '{pin.type}'")
            if pin.side not in SIDES:
                problems.append(f"{where}: unknown side '{pin.side}'")
            seen.add(pin.number)
            pins.append(pin)
        out[name] = pins
    return out


def load(path: Path) -> Model:
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ModelError([f"{Path(path).name}: {e}"])
    problems: List[str] = []
    _unknown(data, ("schema", "power", "notes", "symbol", "part"), "model", problems)
    if data.get("schema") != 1:
        problems.append(f"schema must be 1, not {data.get('schema')!r}")
    syms = _symbols(_table(data.get("symbol", {}), "symbol", problems), problems)
    parts, refs = [], set()
    for raw in _tables(data.get("part", []), "part (written [[part]])", problems):
        ref = str(raw.get("ref", ""))
        where = f"part {ref or '?'}"
        _unknown(raw, ("ref", "symbol", "value", "footprint", "sheet", "group", "pins", "fields"), where, problems)
        if not _REF.match(ref):
            problems.append(f"{where}: a reference is letters then a number, such as R1")
        if ref in refs:
            problems.append(f"{where}: duplicate reference")
        refs.add(ref)
        symbol = str(raw.get("symbol", ""))
        if ":" not in symbol and symbol not in syms:
            problems.append(f"{where}: symbol '{symbol}' is neither 'Library:Name' nor a [symbol.{symbol}] table")
        for key in ("symbol", "value", "footprint", "sheet", "group"):
            if key in raw and not isinstance(raw[key], str):
                problems.append(f"{where}: {key} must be a string in quotes")
        sheet = str(raw.get("sheet", "main"))
        if not _SHEET.match(sheet):
            problems.append(f"{where}: sheet '{sheet}' may hold only letters, digits, - and _")
        pins = raw.get("pins")
        if pins is None and symbol.startswith("Mechanical:"):  # a mounting hole or fiducial has nothing to join
            pins = {}
        elif not isinstance(pins, dict) or (not pins and not symbol.startswith("Mechanical:")):
            problems.append(f"{where}: needs a 'pins' table")
            pins = {}
        for key, net in pins.items():
            if not isinstance(net, str) or not net or _BAD_NET.search(net):
                problems.append(f"{where}: pin {key} net {net!r} may not be empty or hold spaces, quotes, /, \\ or braces")
            elif net.upper() == "NC" and net != "NC":
                problems.append(f"{where}: pin {key}: write \"NC\" in capitals for an unused pin")
        extra = _table(raw.get("fields", {}), f"{where}: fields", problems)
        reserved = [k for k in extra if k in ("Reference", "Value", "Footprint")]
        problems += [f"{where}: set '{k}' outside 'fields'" for k in reserved]
        parts.append(Part(ref, symbol, raw.get("value"), raw.get("footprint"), sheet, raw.get("group"),
                          {str(k): str(v) for k, v in pins.items()}, {str(k): str(v) for k, v in extra.items()}))
    if not parts:
        problems.append("the model has no parts")
    used = {net for p in parts for net in p.pins.values()}
    power = data.get("power", [])
    if not isinstance(power, list) or not all(isinstance(n, str) for n in power):
        problems.append("power must be a list of net names")
        power = []
    problems += [f"power net '{n}' is not used by any pin" for n in power if n not in used]
    notes = {str(k): str(v) for k, v in _table(data.get("notes", {}), "notes", problems).items()}
    sheets = {p.sheet for p in parts}
    problems += [f"notes.{k}: there is no sheet '{k}'" for k in notes if k not in sheets]
    if problems:
        raise ModelError(problems)
    return Model(power, notes, parts, syms)
