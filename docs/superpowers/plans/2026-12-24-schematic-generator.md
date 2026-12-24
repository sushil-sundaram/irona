# Schematic Generator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `irona sch build PROJECT` writes a wired KiCad schematic from `circuit.toml`.

**Architecture:** A new package `irona/schgen/`: read the model, load symbols, place, route (both on plain integer
grid geometry, no KiCad needed), write S-expressions, then let `kicad-cli` normalise the files and prove the netlist.

**Tech Stack:** Python 3.11 standard library (`tomllib`, `uuid`), `kicad-cli` 10, `unittest` as in `tests/`.

**Spec:** `docs/superpowers/specs/2026-12-24-schematic-generator-design.md`

## Global Constraints
* No new dependencies. Model files are data; no user code runs.
* Grid unit 1.27 mm. All geometry in `place`/`route` is `(int, int)` grid units, x right, y **down**.
  Symbol-library coordinates are y **up**; `symbols.py` flips them once, nowhere else.
* Same model gives byte-identical files (UUIDs are `uuid5` of project, sheet and item key).
* Command contract of plan §2.1: exit 0 ran, 1 crashed, 10 missing tool or input; findings through `irona.contract`.
* Run tests with `python3 -m unittest discover -s tests`; KiCad tests skip when `kicad-cli` is absent.
* Commit only when the user asks; "checkpoint" below means the full test run is green.

## Review Focus
* A wire passing over another net's pin, or ending on another net's wire: must never happen (Task 4 property test,
  Task 6 netlist check).
* A net name with `/`, a space, quotes or `{}`: written escaped and read back equal, or rejected by `model.load` (Task 1).
* A symbol with hidden power-input pins: they must appear in `pins` like any other, or KiCad joins them silently (Task 2).
* Stacked pins (same position, e.g. several GND pads) on different nets: an error naming the pins (Task 2).
* `--force` on a project whose schematic is open or has sub-sheets the new model lacks: replaced files are
  backed up to `irona-out/sch-backup/`, stale sub-sheets are reported, not deleted (Task 6).

## Files
| File | Holds |
|---|---|
| `irona/schgen/model.py` | TOML to `Model` |
| `irona/schgen/symbols.py` | symbol lookup, flattening, pin geometry |
| `irona/schgen/place.py` | positions, rotations, paper size |
| `irona/schgen/route.py` | wires, junctions, fallbacks |
| `irona/schgen/write.py` | `.kicad_sch` text |
| `irona/schgen/build.py` | orchestration, verification, safety |
| `irona/cli.py` | `sch build` |
| `tests/test_schgen.py`, `tests/data/schgen/` | tests and fixtures (small `.kicad_sym`, one- and two-sheet models) |

### Task 1: Model
**Produces:** `load(path: Path) -> Model`; `ModelError(problems: list[str])`.
`Model(power: list[str], notes: dict[str,str], parts: list[Part], symbols: dict[str, list[PinDef]])`;
`PinDef(number, name, type="passive", side="left")`; a `symbol` without `:` names a `[symbol.X]` table;
`Part(ref, symbol, value|None, footprint|None, sheet="main", group|None, pins: dict[str,str])`.
- [ ] Failing tests in `tests/test_schgen.py`: a valid file loads with defaults; each of these yields its own problem,
  all reported together: ref without trailing digits (`C_BOOT`), duplicate ref, unknown key, `symbol` without `:` and no matching table, a bad pin type or side, a repeated pin number,
  `schema = 2`, net name containing `"` or a newline, a `power` net no pin uses.
- [ ] Implement; tests pass.

### Task 2: Symbols
**Consumes:** `Part`. **Produces:** `find_library(nick: str, project_dir: Path) -> Path` (project `sym-lib-table`
with `${KIPRJMOD}`, then `$KICAD*_SYMBOL_DIR`, `/usr/share/kicad/symbols`, the Flatpak Symbols runtime from
`flatpak info --show-location`); `load(lib_id, project_dir) -> Symbol`; raises `MissingInput` for an absent library.
`Symbol(lib_id, sexpr: list, pins: list[Pin], body: Box, footprint: str)`; `Pin(number, name, type, at: (x,y), side, hidden)`;
`resolve(symbol, pins: dict[str,str]) -> dict[number, net|"NC"]`.
- [ ] Failing tests on a fixture library: `extends` is flattened (child properties win, parent's graphics and pins,
  unit names renamed to the child); y is flipped; `resolve` by number and by shared name; errors for an unlisted
  pin, unknown key, one pin given two nets, stacked pins on different nets; a symbol with more than one unit is an error.
- [ ] Implement, reading with `irona.sexpr`. Keep atoms' quoting so `write` can re-emit the symbol: extend
  `sexpr.parse(text, keep_quotes=False)`.
- [ ] `box_symbol(name, pins: list[PinDef]) -> list` builds the KiCad S-expression; test its pins load back with the
  given numbers, names, types and sides. `load` of an absent symbol raises `SymbolMissing(lib_id, close: list[str])`
  (`difflib.get_close_matches`); `build` collects all of them, and writes `irona_generated.kicad_sym` plus its
  `sym-lib-table` row for box symbols.
- [ ] Tests pass, plus one skipped-without-KiCad test loading `Regulator_Switching:TPS54202DDC` (6 pins).

### Task 3: Placement
**Produces:** `place(parts: list[PlacedInput], power: set[str]) -> Sheet` where
`PlacedInput(ref, symbol, nets: dict[number,net], group)`; `Sheet(paper: str, parts: dict[ref, Placed(at, rotation)])`
and `pin_position(symbol, placed, number) -> ((x,y), side)`.
Groups: explicit `group`; otherwise non-anchor parts join the part with the most pins that they share a signal net
with. Anchor = most pins. A satellite goes outward from the anchor pin it shares a net with, rotated so that pin faces back.
- [ ] Failing tests: `pin_position` for rotations 0/90/180/270; no two bodies (with 2-unit margin) overlap; a
  two-pin part on an anchor pin's net ends up on that pin's side and faces it; all coordinates inside the paper;
  A4 then A3 then A2, then an error; same input, same output.
- [ ] Implement; tests pass.

### Task 4: Routing
**Produces:** `route(sheet, parts, power) -> Routing(wires: list[(a,b)], junctions: list[(x,y)], labels: list[Label(at, net, kind, side)], nc: list[(x,y)], fallbacks: list[str])`,
`kind` in `local|global|power`.
A* per net (shortest first) over the grid, cost = length + 3 per bend + 2 per crossing; multi-pin nets grow a tree.
Blocked: bodies, other nets' pins, running along or turning/ending on another net's wire. Power nets (in `power`, or
with a `power_in` pin) and nets spanning groups get a short stub and label or power symbol on each pin; a net on
several sheets gets `global`. A net that finds no path within a bounded search gets labels and joins `fallbacks`.
- [ ] Failing tests: two facing pins give one straight wire; three pins give a tree with one junction; a body in
  between is routed round; a walled-in pin falls back; property test over 50 seeded random sheets: every pin of every
  net is wired or labelled, and no two nets share a segment, endpoint, corner or pin.
- [ ] Implement; tests pass.

### Task 5: Writing
**Produces:** `sheet_text(...) -> str` and `write_project(model, symbols, layouts, out_dir: Path, name: str) -> list[Path]`
(root `<name>.kicad_sch`; with several sheets, `<name>-<sheet>.kicad_sch` and sheet boxes in the root; `lib_symbols`,
instances, labels, `no_connect`, notes as text, one `PWR_FLAG` per `power` net, power symbols from `power:` library
when the net has one, else a global label).
- [ ] Failing tests: output parses with `sexpr.parse`; every placed part has Reference, Value, Footprint and an
  instance path; two calls give identical bytes; quotes in a value are escaped.
- [ ] Implement; tests pass.

### Task 6: Build, verify, CLI
**Produces:** `build(project_dir, model_path=None, force=False, dry_run=False) -> (findings, data)`;
`mismatches(model_nets, circuit: dict) -> list[str]` comparing pin groups and names (ignoring the sheet prefix on
local labels). Steps: write to `scratch_dir`, `kicad-cli sch upgrade --force` each file, `circuit.export`, compare,
then copy into the project. Codes: `SCH_WRITTEN`, `SCH_LABELLED` (suggested), `SCH_NETLIST_MISMATCH`, `SCH_EXISTS`,
`SCH_MODEL_INVALID`, `SCH_STALE_SHEET`.
- [ ] Failing tests: `mismatches` catches a merged net, a split net and a renamed net; `irona sch build` exits 10
  without a model, reports `SCH_EXISTS` and leaves the file unchanged; KiCad tests on both fixtures: netlist equals
  model, ERC has no errors, a second resave is byte-identical, `--force` backs up the old file.
- [ ] Implement `build.py` and the `cmd_sch` parser in `irona/cli.py`; checkpoint.

### Task 7: Sample and docs
- [ ] Write `projects/buck_12v_3v3/circuit.toml` (refs, footprints and nets as its `circuit.json`; `C_BOOT` to `C5`,
  also in the `.kicad_pcb` and `irona-sim.json`), build with `--force`, re-export `circuit.json`.
- [ ] Verify: `irona drc` and `drc --kicad` on the sample give no new findings, schematic parity included.
- [ ] Render the sheet with `kicad-cli sch export svg`, send it to the user to judge readability.
- [ ] Update `README.md`, `docs/IRONA_NEXT.md` (status table, §4 notes); add `irona.schgen` to `pyproject.toml`
  packages if it lists them; checkpoint.
