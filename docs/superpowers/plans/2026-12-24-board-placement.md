# Board creation and placement: implementation plan

Spec: `docs/superpowers/specs/2026-12-24-board-placement-design.md`. Built in one session, tests first, no commits
until asked, one fresh review at the end.

## Constraints
Standard library only. §2.1 command contract. `place.py` needs no KiCad. Settings coordinates are mm from the
outline's top-left, x right, y down. Same input gives the same placement.

## Tasks
1. `layout/settings.py`: `load_board(path) -> BoardSettings`, `load_placement(path, refs) -> Placement`;
   `SettingsError(problems)`. Tests: defaults when absent; unknown keys, wrong types and unknown refs all reported.
2. `layout/footprints.py`: `find(fpid, project_dir) -> Path`, `read(node) -> Geometry(box, pads)`. Tests: rect,
   line and circle courtyards; pad-box fallback; `fp-lib-table` with `${KIPRJMOD}`; missing footprint.
3. `layout/place.py`: `place(items, area, nets_info, settings) -> (positions, reasons, unplaced)`. Tests: no
   overlaps, inside area and outside keep-outs, fixed and edge honoured, decoupler within 3 mm of its pin,
   no room reported, deterministic.
4. `layout/kicad_script.py` + `layout/commands.py` + CLI `board init` / `place`. Tests: missing footprint writes
   nothing; existing board and tracked board refused; KiCad tests for init then place (DRC courtyard, clearance,
   parity).
5. Sample: footprints under the circuit's names, `board.toml`, `placement.toml`; README and plan status.

## Review focus
Pad nets differing from `circuit.json`; a part moved under tracks or overwritten; locked, bottom-side or
non-circuit footprints (holes) being moved; a footprint with repeated or unnumbered pads; boards whose outline is
not at the origin.
