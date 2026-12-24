"""
Where each part goes. Geometry is integer grid units, y down. Parts are grouped (the model's `group`, else by
connectivity); in a group the part with most pins sits still and the others go beside the pin they connect to,
turned to face it. Groups are packed in rows on the smallest paper that holds them.
"""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from irona.schgen.symbols import Symbol

PAPERS = {"A4": (233, 165), "A3": (330, 233), "A2": (467, 330)}
MARGIN, BOTTOM, GAP, CLEAR, REACH = 10, 30, 6, 2, 5
MEMBERS = 12  # an automatic group larger than this is split, so it can wrap on the page
_GROUND = re.compile(r"GND|VSS", re.I)
_CCW = {"left": "bottom", "bottom": "right", "right": "top", "top": "left"}
OUT = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}
_OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
Box = Tuple[int, int, int, int]


class PlacementError(Exception):
    pass


@dataclass(frozen=True)
class PlacedInput:
    ref: str
    symbol: Symbol
    nets: Dict[str, str]
    group: Optional[str]


@dataclass(frozen=True)
class Placed:
    at: Tuple[int, int]
    rotation: int


@dataclass
class Sheet:
    paper: str
    parts: Dict[str, Placed]
    groups: Dict[str, str] = field(default_factory=dict)


def rotate(point: Tuple[int, int], rotation: int) -> Tuple[int, int]:
    """Counter-clockwise on screen (y down), as KiCad turns a symbol."""
    x, y = point
    for _ in range(rotation // 90 % 4):
        x, y = y, -x
    return x, y


def pin_position(symbol: Symbol, placed: Placed, number: str) -> Tuple[Tuple[int, int], str]:
    pin = next(p for p in symbol.pins if p.number == number)
    x, y = rotate(pin.at, placed.rotation)
    side = pin.side
    for _ in range(placed.rotation // 90 % 4):
        side = _CCW[side]
    return (placed.at[0] + x, placed.at[1] + y), side


def _turned(box: Box, placed: Placed) -> Box:
    a, b = rotate((box[0], box[1]), placed.rotation), rotate((box[2], box[3]), placed.rotation)
    return (placed.at[0] + min(a[0], b[0]), placed.at[1] + min(a[1], b[1]),
            placed.at[0] + max(a[0], b[0]), placed.at[1] + max(a[1], b[1]))


def body(symbol: Symbol, placed: Placed) -> Box:
    return _turned(symbol.body, placed)


def outline(symbol: Symbol, placed: Placed) -> Box:
    """Body and pin ends."""
    xs = [symbol.body[0], symbol.body[2]] + [p.at[0] for p in symbol.pins]
    ys = [symbol.body[1], symbol.body[3]] + [p.at[1] for p in symbol.pins]
    return _turned((min(xs), min(ys), max(xs), max(ys)), placed)


def _room(part: PlacedInput, placed: Placed, power: Set[str]) -> Box:
    """The space a part takes: its outline, and beyond each supply pin the stub and power symbol."""
    x0, y0, x1, y1 = outline(part.symbol, placed)
    x0, y0, x1, y1 = x0 - CLEAR, y0 - CLEAR, x1 + CLEAR, y1 + CLEAR
    for pin in part.symbol.pins:
        if part.nets[pin.number] in power:
            (x, y), side = pin_position(part.symbol, placed, pin.number)
            x, y = x + OUT[side][0] * REACH, y + OUT[side][1] * REACH
            x0, y0, x1, y1 = min(x0, x - 1), min(y0, y - 1), max(x1, x + 1), max(y1, y + 1)
    return x0, y0, x1, y1


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _points(part: PlacedInput) -> int:
    return len({p.at for p in part.symbol.pins})


def _nets(part: PlacedInput) -> Set[str]:
    return {n for n in part.nets.values() if n != "NC"}


def _groups(parts: List[PlacedInput], power: Set[str]) -> Dict[str, List[PlacedInput]]:
    groups: Dict[str, List[PlacedInput]] = {}
    loose = []
    for p in parts:
        if p.group:
            groups.setdefault(f"named:{p.group}", []).append(p)
        elif _points(p) > 2:
            groups[f"part:{p.ref}"] = [p]
        else:
            loose.append(p)
    # parts sharing a signal net join that net's group as the group grows from its first member
    by_net: Dict[str, List[PlacedInput]] = {}
    for p in loose:
        for net in _nets(p) - power:
            by_net.setdefault(net, []).append(p)
    waiting = {p.ref: p for p in loose}

    def open_to(key: str) -> bool:
        return key.startswith("named:") or len(groups[key]) < MEMBERS

    def grow(key: str) -> None:
        queue = list(groups[key])
        for member in queue:  # the list grows as parts join
            for net in sorted(_nets(member) - power):
                for p in by_net.get(net, []):
                    if p.ref in waiting and open_to(key):
                        groups[key].append(waiting.pop(p.ref))
                        queue.append(p)

    for key in list(groups):
        grow(key)

    supplied: Dict[str, List[str]] = {}  # supply net -> groups that use it
    for key, members in groups.items():
        for net in set().union(*(_nets(m) for m in members)) & power:
            supplied.setdefault(net, []).append(key)
    for p in sorted(loose, key=_points, reverse=True):
        if p.ref not in waiting:
            continue
        # one with only supplies (a decoupling capacitor) goes to a group that uses them
        key = next((k for net in sorted(_nets(p)) for k in supplied.get(net, []) if open_to(k)), None)
        signals = [o for net in _nets(p) - power for o in by_net[net] if o is not p and o.ref in waiting]
        if signals or not key:
            key = f"part:{p.ref}"
            groups[key] = [waiting.pop(p.ref)]
            for net in _nets(p) & power:
                supplied.setdefault(net, []).append(key)
            grow(key)
        else:
            groups[key].append(waiting.pop(p.ref))
    return groups


def _beside(part: PlacedInput, number: str, target: Tuple[int, int], side: str, taken: List[Box],
            power: Set[str]) -> Placed:
    """Turns `part` so pin `number` faces `side` and moves it out from `target` until it has room."""
    want = _OPPOSITE[side]
    rotation = next(r for r in (0, 90, 180, 270)
                    if pin_position(part.symbol, Placed((0, 0), r), number)[1] == want)
    offset = pin_position(part.symbol, Placed((0, 0), rotation), number)[0]
    dx, dy = OUT[side]
    shifts = [0] + [s * k for k in range(1, 14) for s in (6, -6)]
    spots = sorted(((d, s) for d in range(6, 90, 3) for s in shifts), key=lambda t: (t[0] + abs(t[1]), abs(t[1])))
    for dist, shift in spots:
        x = target[0] + dx * dist + abs(dy) * shift - offset[0]
        y = target[1] + dy * dist + abs(dx) * shift - offset[1]
        placed = Placed((x, y), rotation)
        room = _room(part, placed, power)
        if not any(_overlaps(room, b) for b in taken):
            return placed
    raise PlacementError(f"no room beside its neighbour for {part.ref}; split its group")


def _decoupler(part: PlacedInput, power: Set[str]) -> Optional[int]:
    """For a two-ended part between two supplies, the turn that puts ground at the bottom; else None."""
    if len(part.symbol.pins) != 2 or not _nets(part) <= power or len(_nets(part)) != 2:
        return None
    ground = [n for n, net in part.nets.items() if _GROUND.search(net)]
    if len(ground) != 1:
        return None
    return next((r for r in (0, 90, 180, 270)
                 if pin_position(part.symbol, Placed((0, 0), r), ground[0])[1] == "bottom"), None)


def _arrange(members: List[PlacedInput], power: Set[str]) -> Dict[str, Placed]:
    anchor = max(members, key=_points)
    done = [anchor]
    placed = {anchor.ref: Placed((0, 0), 0)}
    taken = [_room(anchor, placed[anchor.ref], power)]
    row = [p for p in members if p is not anchor and _decoupler(p, power) is not None]
    todo = [p for p in members if p is not anchor and p not in row]
    while todo:
        link = None
        for nets_of in (lambda p: _nets(p) - power, _nets):
            link = next(((p, o, n) for o in done for p in todo
                         for n in sorted(nets_of(p) & _nets(o))), None)
            if link:
                break
        part, other, net = link or (todo[0], anchor, None)
        number = next((n for n, v in part.nets.items() if v == net), part.symbol.pins[0].number)
        other_number = next((n for n, v in other.nets.items() if v == net), None)
        if other_number is None:
            target, side = (outline(anchor.symbol, placed[anchor.ref])[2], 0), "right"
        else:
            target, side = pin_position(other.symbol, placed[other.ref], other_number)
        placed[part.ref] = _beside(part, number, target, side, taken, power)
        taken.append(_room(part, placed[part.ref], power))
        done.append(part)
        todo.remove(part)
    # capacitors and the like between supplies stand in a row under the rest
    x, top = min(b[0] for b in taken), max(b[3] for b in taken) + GAP
    for part in sorted(row, key=lambda p: sorted(_nets(p))):
        rotation = _decoupler(part, power)
        room = _room(part, Placed((0, 0), rotation), power)
        placed[part.ref] = Placed((x - room[0], top - room[1]), rotation)
        x += room[2] - room[0] + 4
    return placed


def place(parts: List[PlacedInput], power: Set[str]) -> Sheet:
    blocks, group_of = [], {}
    by_ref = {p.ref: p for p in parts}
    for key, members in _groups(parts, power).items():
        placed = _arrange(members, power)
        boxes = [_room(by_ref[r], at, power) for r, at in placed.items()]
        box = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
        blocks.append((placed, box))
        group_of.update({r: key for r in placed})
    for paper, (width, height) in PAPERS.items():
        out: Dict[str, Placed] = {}
        x, y, row = MARGIN, MARGIN, 0
        for placed, box in blocks:
            w, h = box[2] - box[0], box[3] - box[1]
            if x + w > width - MARGIN and x > MARGIN:
                x, y, row = MARGIN, y + row + GAP, 0
            if x + w > width - MARGIN or y + h > height - BOTTOM:
                break
            for ref, at in placed.items():
                out[ref] = Placed((at.at[0] - box[0] + x, at.at[1] - box[1] + y), at.rotation)
            x, row = x + w + GAP, max(row, h)
        else:
            return Sheet(paper, out, group_of)
    raise PlacementError("the sheet does not fit on A2; put some parts on another sheet")
