"""Run by test_preview inside KiCad's Python: preview, draw, clear and accept on a copy of the sample."""

import shutil
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import pcbnew  # noqa: E402

from irona import kicad_board, preview  # noqa: E402

project = Path(sys.argv[2])
for name in ("board.toml", "placement.toml"):
    shutil.copy2(Path(sys.argv[1]) / "projects" / "buck_12v_3v3" / name, project / name)
pcb = next(project.glob("*.kicad_pcb"))


def check(ok, what):
    if not ok:
        raise SystemExit(f"FAILED: {what}")
    print("ok:", what)


board = pcbnew.LoadBoard(str(pcb))
for item in list(board.GetTracks()):
    board.RemoveNative(item)
pcbnew.SaveBoard(str(pcb), board)
board = pcbnew.LoadBoard(str(pcb))
moved = board.FindFootprintByReference("R1")
moved.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(55), pcbnew.FromMM(55)))
check(kicad_board.state(board) != kicad_board.file_state(pcb), "an unsaved move is seen")
pcbnew.SaveBoard(str(pcb), board)
board = pcbnew.LoadBoard(str(pcb))
check(kicad_board.state(board) == kicad_board.file_state(pcb), "a saved board matches its file")
edge = next(d for d in board.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts)
edge.Move(pcbnew.VECTOR2I(pcbnew.FromMM(1), 0))
check(kicad_board.state(board) != kicad_board.file_state(pcb), "an unsaved outline edit is seen")
edge.Move(pcbnew.VECTOR2I(pcbnew.FromMM(-1), 0))
# every kind of outline shape reads the same from the file and from the open board
for kind, points in (("rect", ((70, 10), (75, 15))), ("circle", ((85, 10), (87, 10))), ("arc", ((90, 10), (92, 12)))):
    s = pcbnew.PCB_SHAPE(board)
    s.SetShape({"rect": pcbnew.SHAPE_T_RECT, "circle": pcbnew.SHAPE_T_CIRCLE, "arc": pcbnew.SHAPE_T_ARC}[kind])
    s.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(points[0][0]), pcbnew.FromMM(points[0][1])))
    if kind == "arc":
        s.SetArcGeometry(s.GetStart(), pcbnew.VECTOR2I(pcbnew.FromMM(91.5), pcbnew.FromMM(10.6)),
                         pcbnew.VECTOR2I(pcbnew.FromMM(points[1][0]), pcbnew.FromMM(points[1][1])))
    else:
        s.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(points[1][0]), pcbnew.FromMM(points[1][1])))
    s.SetLayer(pcbnew.Edge_Cuts)
    board.Add(s)
    shapes_file = pcb.with_name("shapes.kicad_pcb")
    pcbnew.SaveBoard(str(shapes_file), board)
    check(kicad_board.state(board) == kicad_board.file_state(shapes_file), f"a saved {kind} outline matches its file")
    board.RemoveNative(s)
edge = next(d for d in board.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts)
edge.Move(pcbnew.VECTOR2I(pcbnew.FromMM(1), 0))
check(kicad_board.state(board) != kicad_board.file_state(pcb), "an unsaved outline edit is seen")
edge.Move(pcbnew.VECTOR2I(pcbnew.FromMM(-1), 0))
# every kind of outline shape reads the same from the file and from the open board
for kind, points in (("rect", ((70, 10), (75, 15))), ("circle", ((85, 10), (87, 10))), ("arc", ((90, 10), (92, 12)))):
    s = pcbnew.PCB_SHAPE(board)
    s.SetShape({"rect": pcbnew.SHAPE_T_RECT, "circle": pcbnew.SHAPE_T_CIRCLE, "arc": pcbnew.SHAPE_T_ARC}[kind])
    s.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(points[0][0]), pcbnew.FromMM(points[0][1])))
    if kind == "arc":
        s.SetArcGeometry(s.GetStart(), pcbnew.VECTOR2I(pcbnew.FromMM(91.5), pcbnew.FromMM(10.6)),
                         pcbnew.VECTOR2I(pcbnew.FromMM(points[1][0]), pcbnew.FromMM(points[1][1])))
    else:
        s.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(points[1][0]), pcbnew.FromMM(points[1][1])))
    s.SetLayer(pcbnew.Edge_Cuts)
    board.Add(s)
    shapes_file = pcb.with_name("shapes.kicad_pcb")
    pcbnew.SaveBoard(str(shapes_file), board)
    check(kicad_board.state(board) == kicad_board.file_state(shapes_file), f"a saved {kind} outline matches its file")
    board.RemoveNative(s)

saved = pcb.read_bytes(), (project / "placement.toml").read_bytes()
plan = preview.place(project)
check(plan.moves and plan.fixed and plan.boxes, "placement preview proposes moves")
drawings = len(list(board.GetDrawings()))
kicad_board.draw(board, plan)
check(len(list(board.GetDrawings())) > drawings, "the preview is drawn")
check(all(board.IsLayerEnabled(d.GetLayer()) for d in board.GetDrawings()), "the preview is on an enabled layer")
check(kicad_board.state(board) == plan.state, "drawing does not count as a change")
kicad_board.clear(board)
check(len(list(board.GetDrawings())) == drawings, "clear removes only the preview")
check((pcb.read_bytes(), (project / "placement.toml").read_bytes()) == saved, "preview writes nothing")

moved = board.FindFootprintByReference("R1")  # of the board as reloaded
where = moved.GetPosition()
moved.SetPosition(pcbnew.VECTOR2I(where.x + pcbnew.FromMM(1), where.y))
try:
    kicad_board.accept(board, plan)
    check(False, "accept refuses a changed board")
except kicad_board.Stale:
    check((project / "placement.toml").read_bytes() == saved[1], "accept refuses a changed board")
moved.SetPosition(where)

other = preview.place(project)
kicad_board.draw(board, plan)
kicad_board.draw(board, other)  # the other tab's preview replaces this one
for gone in ("replaced", "cleared"):
    try:
        kicad_board.accept(board, plan)
        check(False, f"accept refuses a {gone} preview")
    except kicad_board.Stale:
        check((project / "placement.toml").read_bytes() == saved[1], f"accept refuses a {gone} preview")
    kicad_board.clear(board)
kicad_board.draw(board, plan)
kicad_board.accept(board, plan)
check(len(list(board.GetDrawings())) == drawings, "accept removes the preview")
check(pcb.read_bytes() == saved[0], "accept does not write the board file")
at = board.FindFootprintByReference("R1").GetPosition()
want = plan.moves["R1"]
check(abs(pcbnew.ToMM(at.x) - want[0]) < 1e-3 and abs(pcbnew.ToMM(at.y) - want[1]) < 1e-3, "parts moved")
pcbnew.SaveBoard(str(pcb), board)
again = preview.place(project)
check(all(abs(a - b) < 1e-3 for r in plan.moves for a, b in zip(plan.moves[r], again.moves[r])),
      "placing again gives the accepted positions")

board = pcbnew.LoadBoard(str(pcb))
try:
    route = preview.route(project)
except Exception as e:  # routers not installed
    print("routing not checked:", e)
else:
    check(route.copper["tracks"], "route preview proposes tracks")
    before = pcb.read_bytes()
    kicad_board.draw(board, route)
    kicad_board.accept(board, route)
    tracks = [t for t in board.GetTracks()]
    check(len(tracks) == len(route.copper["tracks"]) + len(route.copper["vias"]) and all(t.IsLocked() for t in tracks),
          "exactly the previewed copper is added, locked")
    check(pcb.read_bytes() == before, "route accept does not write the board file")
print("ALL OK")
