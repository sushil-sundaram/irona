# Board creation and placement: design

Covers `docs/IRONA_NEXT.md` §5. Status: approved 2026-12-24.

## Intent
From `circuit.json` and two small settings files, make a board that is ready to route: outline, layers, every
footprint with its nets, holes and zones, and parts placed so power loops are tight. Routing is §6.

## Goals
* Pads carry the same net names as `circuit.json`; KiCad's schematic parity reports no net or part differences.
* No courtyard overlaps, everything inside the outline and outside keep-outs.
* Each decoupling capacitor and power-loop part sits next to the pin it serves, on the same side.
* Every placement says why, so a person can fix a bad one through `placement.toml`.

## Non-goals
Routing, silkscreen tidying, placing on the bottom side automatically, differential pairs, thermal placement.

## Anti-goals
Moving parts under existing tracks, overwriting a board a person has worked on, or placing something and
reporting success when it overlaps.

## Approaches
| Approach | Trade-off |
|---|---|
| **Split (chosen):** Irona decides geometry, a small script in KiCad's Python writes the board | Placement is testable without KiCad; needs a handover file |
| Everything in KiCad's Python | No handover; every test needs KiCad |
| Write `.kicad_pcb` text directly | No KiCad needed; no zone filling, and we would chase the file format |

## Commands
* `irona board init PROJECT [--force] [--dry-run]`: new `<name>.kicad_pcb` from `circuit.json` + `board.toml`,
  footprints in a staging grid, zones added, `.kicad_pro` created if missing and `rules build` applied.
  An existing board is left alone without `--force`; a copy goes to `irona-out/board-backup/`.
* `irona place PROJECT [--force] [--dry-run]`: moves footprints on the board, refills zones, changes nothing else.
  A board with tracks is refused without `--force`. A copy is kept.

Both follow the §2.1 contract; exit 10 if KiCad's Python or a footprint library is missing.

## Settings (TOML, not YAML: KiCad's Python cannot read YAML)
```toml
# board.toml
size = [40.0, 30.0]          # mm; omit to size from the parts (with margin)
layers = 2                   # 2 or 4
thickness = 1.6
[holes]                      # optional
footprint = "MountingHole:MountingHole_3.2mm_M3"
inset = 4.0                  # from each corner
[[zone]]
net = "GND"
layers = ["F.Cu", "B.Cu"]
[[keepout]]
rect = [30.0, 0.0, 40.0, 8.0]
```
```toml
# placement.toml, all optional
fixed = { J1 = [3.0, 15.0, 90] }       # x, y, rotation
edge = { J2 = "right" }
anchors = { C1 = ["U1", "VIN"] }       # part next to that part's pin on that net
hot_loop = ["C2", "U1", "L1"]
halo_mm = { L1 = 1.0 }
groups = { input = ["J1", "C1", "C2"] }
group_order = ["buck", "input"]
```
Without a setting, anchors come from connectivity: a capacitor between a supply and ground belongs to the IC pin
on that supply; a part sharing a non-supply net belongs to the part with most pins on it.

## Order of placement
Fixed parts; edge parts; each part with power loops, at once followed by its decoupling and output parts; then the
rest by group and courtyard area. A position is the first free one in growing rings around the anchor pad, on a
0.25 mm grid, trying the four rotations and taking the one with the shortest connection to the anchor. A part with
no free position stays in the staging area and is reported (`PLACE_NO_ROOM`).

## Footprints
Resolved through the project's `fp-lib-table`, then KiCad's installed libraries. All missing or unnamed ones are
reported in one run, and nothing is written.

## Parts of the code
`irona/layout/`: `settings.py` (both TOML files), `footprints.py` (find and read courtyard and pads, using
`irona.sexpr`), `place.py` (pure geometry), `kicad_script.py` (runs inside KiCad: create, move, zones, fill,
save), `commands.py` (orchestrate, verify, safety).

## Tests and acceptance
Unit tests for settings, footprint reading and placement (no overlaps, inside outline, fixed honoured, same input
same output). KiCad tests on a scratch copy of the sample: `board init` then `place`, then KiCad DRC shows no
courtyard or clearance errors and no parity differences in nets or parts, and C2's pads are within 4 mm of the
U1 pins they serve.

## Calls I made (change any)
* The sample's committed board is not regenerated. Its library gets footprints under the names the circuit uses
  (`C_0805`, `R_0805`, ...), copied from the board.
* `board init` builds the rule files too, so the new board is checked against them from the start.
* Unconnected items are expected after `place`; only routing clears them.
