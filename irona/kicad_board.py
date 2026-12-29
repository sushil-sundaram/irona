"""The plugin's changes to the board that is open in KiCad: draw a preview, clear it, accept it. Nothing here saves
the board: the user looks and saves."""

from pathlib import Path

import pcbnew

from irona import preview
from irona.layout.settings import PLACEMENT_FILE
from irona.route.kicad_script import add_copper, add_pours

GROUP = "Irona preview"
file_state = preview.file_state
Stale = preview.Stale
accepted = []  # placements accepted in this KiCad session, for `follow_undo`


def _mm(value) -> float:
    return round(pcbnew.ToMM(value), 3)


def current(board, path):
    """The board now open in the editor, or an error if it is no longer the one the window was opened on."""
    now = pcbnew.GetBoard()
    if now is None:  # no editor (tests)
        return board
    if now.GetFileName() != path:
        raise Stale("another board is open now: close this window and open Irona again")
    return now


def state(board):
    """The open board's parts, tracks, vias and outline, comparable with `preview.file_state`."""
    parts, copper = [], []
    for fp in board.GetFootprints():
        at = fp.GetPosition()
        parts.append((fp.GetReference(), _mm(at.x), _mm(at.y), round(fp.GetOrientationDegrees() % 360, 2) % 360,
                      "B.Cu" if fp.IsFlipped() else "F.Cu", fp.IsLocked()))
    for t in board.GetTracks():
        if t.Type() == pcbnew.PCB_VIA_T:
            at = t.GetPosition()
            copper.append(((_mm(at.x), _mm(at.y)),) * 2)
        else:
            a, b = t.GetStart(), t.GetEnd()
            copper.append(((_mm(a.x), _mm(a.y)), (_mm(b.x), _mm(b.y))))
    kinds = {pcbnew.SHAPE_T_SEGMENT: "line", pcbnew.SHAPE_T_RECT: "rect", pcbnew.SHAPE_T_ARC: "arc",
             pcbnew.SHAPE_T_CIRCLE: "circle", pcbnew.SHAPE_T_POLY: "poly"}
    outline = []
    for d in board.GetDrawings():
        if d.GetLayer() != pcbnew.Edge_Cuts or not hasattr(d, "GetShape") or d.GetShape() not in kinds:
            continue
        kind = kinds[d.GetShape()]
        if kind == "poly":
            line = d.GetPolyShape().Outline(0)
            points = [line.CPoint(i) for i in range(line.PointCount())]
        else:
            points = [d.GetStart(), d.GetEnd()]
        outline.append(preview.outline_item(kind, *[(pcbnew.ToMM(p.x), pcbnew.ToMM(p.y)) for p in points]))
    return sorted(parts), sorted(copper), sorted(outline)


def positions(board):
    return {p[0]: (p[1], p[2], p[3]) for p in state(board)[0]}


def follow_undo(board) -> None:
    """Call now and then: an undone (or redone) placement takes placement.toml with it."""
    for record in accepted:
        if record.path.parent == Path(board.GetFileName()).parent:
            record.follow(positions(board))


def _point(x, y):
    return pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))


def _refresh():
    try:
        pcbnew.Refresh()
    except Exception:  # no editor window (tests)
        pass


def clear(board) -> None:
    """Removes what `draw` put on the board, and nothing else."""
    for group in list(board.Groups()):
        if not group.GetName().startswith(GROUP):
            continue
        for item in list(group.GetItems()):
            group.RemoveItem(item)
            board.RemoveNative(item.Cast())
        board.RemoveNative(group)
    _refresh()


def layer(board) -> int:
    """User.9, or the comments layer where the board has User.9 switched off and it could not be seen."""
    if board.IsLayerEnabled(pcbnew.User_9):
        return pcbnew.User_9
    if not board.IsLayerEnabled(pcbnew.Cmts_User):
        layers = board.GetEnabledLayers()
        layers.addLayer(pcbnew.Cmts_User)
        board.SetEnabledLayers(layers)
    return pcbnew.Cmts_User


def draw(board, plan) -> None:
    """Draws the proposal on `layer(board)`: an outline and reference per moved part, or the proposed copper."""
    clear(board)
    group = pcbnew.PCB_GROUP(board)
    group.SetName(f"{GROUP} {plan.id}")
    target = layer(board)
    board.Add(group)

    def add(item):
        item.SetLayer(target)
        board.Add(item)
        group.AddItem(item)

    def shape(kind, start, end, width):
        item = pcbnew.PCB_SHAPE(board, kind)
        item.SetStart(_point(*start))
        item.SetEnd(_point(*end))
        item.SetWidth(pcbnew.FromMM(width))
        add(item)

    now = {p[0]: (p[1], p[2], p[3]) for p in state(board)[0]}
    for ref, (x, y, angle) in plan.moves.items():
        if ref not in plan.boxes or now.get(ref) == (round(x, 3), round(y, 3), angle % 360):
            continue
        box = plan.boxes[ref]
        shape(pcbnew.SHAPE_T_RECT, box[:2], box[2:], 0.1)
        text = pcbnew.PCB_TEXT(board)
        text.SetText(ref)
        text.SetPosition(_point((box[0] + box[2]) / 2, (box[1] + box[3]) / 2))
        text.SetTextSize(_point(0.8, 0.8))
        add(text)
    for track in (plan.copper or {}).get("tracks", []):
        shape(pcbnew.SHAPE_T_SEGMENT, track["start"], track["end"], track["width"])
    for pour in (plan.copper or {}).get("pours", []):
        corners = pour["polygon"]
        for start, end in zip(corners, corners[1:] + corners[:1]):
            shape(pcbnew.SHAPE_T_SEGMENT, start, end, 0.15)
    for via in (plan.copper or {}).get("vias", []):
        at = via["at"]
        shape(pcbnew.SHAPE_T_CIRCLE, at, (at[0] + via["size"] / 2, at[1]), 0.1)
    _refresh()


def accept(board, plan) -> str:
    """Applies the proposal to the open board and, for a placement, pins it in placement.toml."""
    if preview.stamp(plan.pcb) != plan.stamp or state(board) != plan.state:
        raise Stale("the board or placement.toml changed since the preview: save and preview again")
    if not any(g.GetName() == f"{GROUP} {plan.id}" for g in board.Groups()):
        raise Stale("this preview is no longer on the board: preview again")
    if plan.copper is not None:
        for net in {item["net"] for items in plan.copper.values() for item in items}:
            if board.FindNet(net) is None:
                raise Stale(f"the board has no net named {net}")
        clear(board)
        if plan.copper.get("pours"):
            add_pours(board, plan.copper["pours"])
        add_copper(board, {**plan.copper, "lock": True})
        what = "Power pours" if plan.copper.get("pours") else "Critical tracks"
        message = f"{what} added. Press B to fill zones, check, then save (Ctrl+S)."
    else:
        path = plan.pcb.parent / PLACEMENT_FILE
        old = path.read_text(encoding="utf-8") if path.exists() else None
        preview.write_accepted(path, plan.fixed)  # first: if it fails, nothing moves
        was = positions(board)
        clear(board)
        for fp in board.GetFootprints():
            to = plan.moves.get(fp.GetReference())
            if to:
                fp.SetPosition(_point(to[0], to[1]))
                fp.SetOrientationDegrees(to[2])
        now = positions(board)
        moved = [r for r in now if now[r] != was.get(r)]
        if moved:
            accepted.append(preview.Accepted(path, old, path.read_text(encoding="utf-8"),
                                             {r: was[r] for r in moved}, {r: now[r] for r in moved}))
        message = "Parts moved and pinned in placement.toml. Check, then save the board (Ctrl+S)."
    board.BuildConnectivity()
    _refresh()
    return message
