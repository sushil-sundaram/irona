# Irona: next project

*   **Written:** 2026-12-09
*   **Origin:** the spec-to-board flow design (Hardware Studio + Irona + SimCraft + KiBot) and its EGM review,
    2026-12-08. That work was stopped; this file keeps only what Irona itself has to do, so it can be taken up as a
    separate project. Nothing here depends on Hardware Studio. Every command must be usable by hand.

## Status

*Checked against the code on 2026-12-28. §2–§11 began as the plan; where the build differs, the text now says so.
The spike results in §12 are left as written on 2026-12-09.*

| Section | State |
|---|---|
| §1 fixes | **Done** (redone 2026-12-09; the saved patch was no longer in the trash). See notes under §1. |
| §2.1 command contract | **Done** (`irona/contract.py`): `drc`, `erc` and the other engine commands use it. `check` keeps its old JSON report and `--check` exit 1 for CI. Result files list the packs used. |
| §2.2 `rules build` / `rules check`, `drc --kicad`, `erc --kicad` | **Done** (2026-12-09). `irona/rules/`, `irona/kicad_cli.py`. |
| §2.3 Assistant removal | **Done**. |
| §3 rule packs | **Done** (2026-12-09), in TOML rather than YAML (KiCad's Python has `tomllib` but no PyYAML). See notes under §3. |
| §4 `circuit.json` | **Done** (2026-12-09): `irona circuit export`, every reader switched, samples converted. Model format decided: TOML. Generator `irona sch build` built 2026-12-24; `sch edit` and `sch sync` 2026-12-25. |
| §11 step 5 spikes | **Mostly done** (2026-12-09): schematic round trip passed, SimCraft thermal comparison failed its criterion, SimCraft EMI sized from its guide (not run). Freerouting and KiBot ran; kipy connected but its board edits were not reached. See "Spike results" at the end. |
| §5 board and placement | **Done** (2026-12-24): `irona board init`, `irona place`, `irona/layout/`. Settings are TOML. Tried on the buck sample only. |
| §6 routing | **Done** (2026-12-24): `irona route critical` (KiCadRoutingTools), `route auto` (Freerouting; OrthoRoute on large boards), `route install`. Tried on the buck sample and on copies of real boards (2026-12-25): three routed fully, one of them with a starved-thermal error, and one that broke its own custom rules is now refused. Four layers (2026-12-26): given ground and power planes and 0.127 mm rules, one board that had stalled routes fully and one that had timed out is left with 3 broken connections, at vias inside areas that forbid a copper pour (Freerouting is not told about those); a large BGA board (ulx3s) still timed out at 600 s, with 112 nets left once the planes were kept whole (157 before). Irona keeps signals off inner plane layers, and the planes `board init` makes use the project's clearance, not KiCad's 0.5 mm. The routers are given the copper-to-edge clearance (2026-12-26). Freerouting is not told footprint copper shapes, so KiCad's DRC can fail there. System Java, no pinned JRE. |
| §7 simulation | **Done** (2026-12-24, `sim emi` 2026-12-25): `irona sim dc` / `sim thermal` / `sim emi` through SimCraft. `sim emi` needs a SimCraft with P4.8a (board copper in the field solver), not yet on its main branch. It compares with the rule pack's limit itself. |
| §8 documentation | **Done** (2026-12-24): `irona docs` runs KiBot with `irona/kibot.yaml`; the KDT templates were not taken. |
| §9 KiCad plugin | **Built** (2026-12-25): `plugins/irona_plugin/`, preview and Accept. Its six tabs opened and worked in a browser-based display (GTK Broadway, 2026-12-25). The toolbar button and on-board previews are not yet tried in the PCB editor. |
| §10 packaging | **Done** (2026-12-25). |
| §2.2 `spice`, `bom`, `review --summary` / `--check` | **Done** (2026-12-25). |

## 1. Fixes made earlier and then reverted

These were made while building the motion-controller board and fixed real bugs. They were reverted on
2026-12-09 and redone the same day from this table (the saved patch had been emptied from the trash).

| File | Change | Why |
|---|---|---|
| `irona/drc.py` | New S-expression parser for the board (`irona/sexpr.py`) instead of regexes; real courtyard outlines for the overlap rule | The old regex stalled on KiCad 10's tab-indented files (`irona check` hung); courtyards from pad boxes gave false overlaps |
| `irona/erc.py` | Reads symbols and `power_flags` from the netlist JSON; skips `unconnected-` nets; new input-only-net rule | ERC saw only the root sheet of a hierarchical design; missing PWR_FLAG gave false "no driver" errors |
| `irona/simulation.py` | `_parse_board` goes through `DRCEngine` | One board parser instead of two |
| `irona/happy/analyze_pcb.py`, `irona/happy/emc_rules.py` (and the copy in `.agents/skills/emc/scripts/emc_rules.py`) | Hot-loop rule measures to the nearest input capacitor | It measured to the bulk capacitor (C1) and flagged every regulator |
| `irona/sipi_review.py` | `evaluate_smps_hot_loop` generalised | It hard-coded C1, C2 and U1 |
| `irona/project.py` | `_find` prefers `<dir>.<ext>`, then the file named after the `.kicad_pro`, then the first match | Hierarchical projects whose root sheet is not named after the folder |

Notes on the redo:

*   The board parser is `irona/board.py` (on `irona/sexpr.py`); DRC, the simulator and the SI/PI review share it.
    Pads are rotated the way pcbnew does (checked against pcbnew on the samples); unfilled zones count as their
    outline, as KiCad refills before DRC; unconnected items are counted per net as copper islands minus one.
    DRC also gained pad-to-pad and track-to-via clearance.
*   The sample boards had wrong data that the old parser hid: every 90° part had its pads swapped (VIN shorted
    to GND at C1/C2), U1's pads were 0.07 mm apart, and the GND vias did not touch their pads. The samples were
    fixed (90° → 270°, U1 pads 1.5 × 0.6 mm, GND stubs to the vias); `kicad-cli pcb drc` on `buck_12v_3v3` now
    reports no copper errors and no unconnected items, matching Irona.
*   ERC reads symbols through `DesignContext` (every sheet, pin types from library symbols) and `power_flags`
    from the netlist JSON. The input-only-net rule (`INPUT_NOT_DRIVEN`) fires only when every pin's type is known.
*   The hot-loop review finds regulators from connectivity (an IC sharing a net with an inductor).
*   The library footprint `TPS54202.kicad_mod` in the samples does not match the board's copy (different pin
    positions); this predates the redo and was left as is.

Still untracked: `.agents/` (skills and MCP config). Its `skills/emc/scripts/emc_rules.py` now matches
`irona/happy/emc_rules.py`. Decide whether it belongs in the repo.

## 2. What Irona should become

(Built. Kept as the statement of intent.) A set of `irona` commands, one per engine, that read and write KiCad project files and can be run by hand, by a
pipeline, or by an MCP client. The KiCad plugin is a thin front end over the same code.

### 2.1 Command contract (every engine)

*   Arguments: the project folder, then options. No prompts, nothing read from standard input.
*   Standard output: one JSON finding per line: `ref`, `code`, `bucket` (`your_call` = blocks approval and can be
    waived with a reason; `suggested` = advisory; `needs_a_look` = crash or scope error), `message`, `fixable`
    (true if an engine can fix it without a person).
*   Exit codes: **0** the engine ran (even if it found errors; errors are findings), **1** the tool crashed,
    **10** a required tool or input is missing (for example ngspice not installed).
*   `--out FILE` writes a result file:
    `{"schema": 1, "command", "irona", "versions": {tool: version|null}, "packs": ["id@version"],
    "input_digest", "status": "pass"|"fail"|"skipped", "counts": {"error", "warning"}, "findings": […],
    "data": {…}}`.
*   Scratch files (DSN, SES, solver work files) go under `$TMPDIR`, never in the project folder.
*   `irona versions` prints the versions of KiCad, Freerouting, KiBot, SimCraft, ngspice, Java and Irona.

### 2.2 Commands (all built)

| Command | Does | Source / notes |
|---|---|---|
| `rules build` / `rules check` | Merge rule packs, write `.kicad_dru` and net classes in `.kicad_pro`; check the board against the merged pack | §3 |
| `erc` (`--kicad` to wrap `kicad-cli sch erc`) | Irona ERC plus KiCad ERC in the contract format | existing `erc.py` |
| `drc` (`--kicad` to wrap `kicad-cli pcb drc`) | Irona DRC, or KiCad's DRC against the generated rules | existing `drc.py`; Irona counts unconnected items per net as copper islands minus one |
| `sch build` / `sch edit` | Generate schematic sheets from a circuit model; after handoff, only sync. Small text edits (set value, set footprint, add part, connect pin to label) that keep KiCad's format | §4 |
| `spice` | Builds the input `irona/happy/simulate_subcircuits.py` expects from `circuit.json`, runs ngspice, exit 10 if ngspice is missing | new `irona/spice.py` |
| `board init` | New board from `circuit.json` + `board.toml`: outline, layers, stackup, footprints, mounting holes, keep-outs, zones | §5 |
| `place` | Places footprints from `placement.toml` | §5 |
| `route critical` / `route auto` | KiCadRoutingTools routes hot-loop, high-current and listed nets; Freerouting routes the rest (OrthoRoute first on large boards) | §6 |
| `sim thermal [--quick]` / `sim dc` / `sim emi` | SimCraft runs; `--quick` is today's lumped estimate | §7 |
| `review [--summary] [--check NAME]` | Design review (advisory); `--summary` gives a short board summary for an agent | existing `circuit_review.py`, `sipi_review.py` |
| `bom` | BOM for the selected fab | from the board's `tools/bom.py` |
| `docs` | Irona's report, design notes and `kicad-cli` exports, plus KiBot with `irona/kibot.yaml` | §8 |
| `build` | One command from the input files to a KiCad project and factory files; the project changes only when KiCad's ERC and DRC report nothing | `irona/build.py` |
| `mcp` | Keep unchanged | |

### 2.3 Remove the Irona Assistant, keep the MCP server (done)

1.  Move `TOOLS`, `Workspace`, `call`, `ToolError`, `to_json` from `irona/assistant_tools.py` to a new
    `irona/mcp_tools.py`; point `irona/mcp_server.py` at it.
2.  Move the MCP tests (`TestMCPServer`, `TestTools`, `TestDesignContext`) from `tests/test_assistant.py` to
    `tests/test_mcp.py`.
3.  Delete `irona/assistant.py`, `irona/assistant_tools.py`, `plugins/irona_assistant/`, `tests/test_assistant.py`,
    `test_ask_explains_missing_sdk` in `tests/test_cli.py`, and the `ask` subcommand.
4.  `pyproject.toml`: drop the `assistant` extra, update the description. `install_kicad_plugins.py`: drop
    `--assistant-deps`, add `irona_assistant` to `LEGACY_DIRS`. Update `README.md` and `requirements.txt`.

## 3. Rule packs (standards as data)

*   TOML files in `irona/rules/packs/`: name, version, kind (`fab`, `ipc`, `emissions`), source document and date
    read, values. First release: `pcbpower-india-standard`, `ipc2221-class2`, `cispr32-class-b`. Added later (2026-12-25):
    `jlcpcb-standard`, `ipc2221-class3`, `cispr32-class-a`.
*   Each key is marked `min` (larger wins), `max` (smaller wins) or `set` (intersection) so packs can be merged.
    IPC spacing is a table by voltage. A project net-class value is used only if stricter than the pack.
*   A project selects packs in `rules/project.toml`, with its copper weight, IPC columns and net voltages.
*   Emissions packs are generated from the CISPR tables already in `irona/happy/emc_formulas.py` (one source).
    `analyze_emc` stops defaulting to `fcc-class-b`; the IPC class comes from the pack, not `.kicad-happy.json`.
    SimCraft gets its limit line from Irona.
*   Every place that builds a `DRCEngine` takes limits from the merged pack: the CLI, `report_pdf.py`,
    `simulation.py`, the MCP tools, the Rule Check plugin dialog (a typed value becomes a visible override), tests.
    The hard-coded 0.2 mm clearance goes. `emc_rules.py`'s loop-area and stitching constants are heuristics and
    stay in code.

**Notes on what was built (2026-12-09).**

*   `pcbpower-india-standard`: values from the PCB Power rigid-PCB capabilities page. The page has no date and no
    standard/advanced tiers; it gives drill-to-copper only for inner layers, so that value is used for both.
*   `ipc2221-class2`: the IPC-2221A PDF link was dead; the table comes from a published reproduction of IPC-2221B
    Table 6-1, and the pack says `verified = false` (`rules check` reports it) until checked against a copy of
    the standard. IPC-2221C changes some values (for example 0.075 mm under solder mask).
*   `cispr32-class-b` holds only the standard's key; limits are read from `emc_formulas.py`: radiated 30 MHz–1 GHz
    at 10 m (scaled 20·log10 for other distances), 1–6 GHz at 3 m, and AC mains conducted 150 kHz–30 MHz. No check
    simulates conducted emissions yet.
*   The generated `.kicad_dru` was checked with kicad-cli 10.0.8: with `VIN = 600` it reported the same clearance
    violations as Irona's DRC, citing the `irona: 600 V on VIN, outer` rule. Irona also flags a VIN track
    stub inside a VIN pad that KiCad does not report separately (KiCad reports the pad pair).
*   `analyze_emc` now needs `--standard` or a configured `emc_standard`; the circuit review passes the pack's
    standard and IPC class to the vendored analyzers through a scratch `--config` file.

## 4. Schematic: `circuit.json` and the generator

*   `circuit.json` replaces `_netlist.json` for every reader (`project.py`, `design_context.py`, `sipi_review.py`,
    `erc.py`, `tests/helpers.py`): `{"components": [{"ref", "value", "footprint", "pins": {pin: net}}], "nets":
    [{"name", "pins": ["REF.PIN"]}], "power_flags": [net], "notes": {sheet: text}}`. `power_flags` come from the
    PWR_FLAG symbols in the KiCad netlist export.

    **Built (2026-12-09).** `irona/circuit.py`, `irona circuit export PROJECT [--dry-run] [--force]`. The file also
    carries `schema`, `source`, `lib_id` and `pin_info` (pin name and type as KiCad resolved them). Findings:
    *   KiCad leaves power symbols (references starting `#`) out of its netlist, PWR_FLAG included. The export
        renames `#FLG` references in a scratch copy of the project so the flags come out like parts, then drops them
        and records their nets. Checked with kicad-cli 10.0.8 on `tests/data/flag_demo.kicad_sch`.
    *   The samples' schematics do not embed their symbols, so KiCad exports them with every pin unresolved
        (`Net-(C1-Pad??)`). `circuit export` refuses to write in that case (`CIRCUIT_NOT_WRITTEN`); the samples'
        `circuit.json` files were converted from their hand-made `_netlist.json`. Fixing the sample schematics is
        part of the generator work.
    *   An old `<project>_netlist.json` is still read (converted in memory) when there is no `circuit.json`.
    *   Net names are KiCad's: local labels carry the sheet path (`/VIN`), as on the board.
*   Generator: the motion-controller project had a working one (`gen_sch.py`, `schroute.py`, `kilib.py`, `sexp.py`,
    `symgen.py`, `fpgen.py`, `project.py`, model in `circuit.py`, calculations in `notes.py`; placement in
    `board.py`). That project was moved to the system trash on 2026-12-09 (`motion-controller`) and is no longer
    there, so the generator was written from scratch.
*   **Decided (2026-12-09): the circuit model is TOML data with a schema** (`circuit.toml`, read with `tomllib`),
    not YAML and not a Python module. Calculations are stored as numbers plus notes text, and Irona never runs
    user code.
*   **Generator built (2026-12-24).** `irona/schgen/`, `irona sch build PROJECT`; design in
    `docs/superpowers/specs/2026-12-24-schematic-generator-design.md`. `sch edit` and `sch sync` (`irona/schedit.py`, 2026-12-25)
    change an approved schematic in place; wired pins are left for KiCad. The `buck_12v_3v3` sample is generated from its `circuit.toml`; `test_proj` is
    still hand-made.
*   "Hybrid" rule: the model generates the first schematic; after the first approval the `.kicad_sch` files are the
    truth, and Irona only edits them in place and re-derives `circuit.json`. Spike: a generated sheet and an Irona
    text edit must survive `kicad-cli sch erc` and a KiCad open-and-save with an unchanged netlist.

## 5. Board creation and placement

*   `board init`: outline, layers, thickness, footprints from `circuit.json`, mounting holes, keep-outs, zones and
    rule files, from `board.toml`.
*   `place`: fixed parts, then edge connectors, then parts with power loops each followed at once by its
    decoupling and output parts (placed next to the pads on the shared net, on the same side), then the rest by
    group and courtyard area, searching a grid inside growing rings. Per-part settings in `placement.toml`:
    `fixed`, `edge`, `anchors = {ref = [anchor_ref, net]}`, `hot_loop`, `halo_mm`, `groups`, `group_order`, and the
    `[accepted]` table the plugin writes. Keep-outs are in `board.toml`. Writes positions only; reports the reason
    for each position.
*   Both need SWIG `pcbnew`: `irona` runs on the host and calls KiCad's Python itself (native `python3` with
    `pcbnew`, else the KiCad Flatpak).
*   Reference result on the motion-controller: regulator hot loops 2–8 mm, courtyard DRC 0.

## 6. Routing

*   `route critical`: KiCadRoutingTools on the hot-loop parts' nets, nets with at least `min_current_a` and listed
    nets (never zone nets), on F.Cu and B.Cu, each at the widest of the track rule, the net class and the IPC-2221
    width for its current; tracks locked.
*   `route auto`: DSN export, headless Freerouting with a time limit, SES import, zone refill, KiCad DRC. The routers
    are pinned with SHA-256 in `irona/route/versions.toml`; `route install` downloads once. Java is the system's
    (21 or newer).
*   Unrouted nets are reported with a position, so placement can be changed by hand.

## 7. Simulation through SimCraft

*   **Done:** `sim dc` and `sim thermal` (design: `superpowers/specs/2026-12-24-sim-design.md`), and `sim emi`
    (`irona/sim/emi.py`).
*   Irona does not solve fields. It starts its own windowless SimCraft through `pysimcraft` (exit 10 with what to do
    if the program, module or token is missing).
*   `sim emi` judges one stated switching node at a time, 30 MHz–1 GHz at 10 m, against the emissions pack. It needs
    a SimCraft with board copper in its field solver (P4.8a). Results are written with a digest of the board and
    `sim.toml`; the review and report do not read them.
*   The ±10 % condition for dropping the lumped estimate was abandoned; it stays as `sim thermal --quick`.
    `report_pdf.py` uses SimCraft DC and thermal results when present, `sipi_review.py` the DC result.
*   Part powers and maximum temperatures are in `sim.toml`.

## 8. Documentation

*   **Done differently** (design: `superpowers/specs/2026-12-24-docs-design.md`): one small configuration,
    `irona/kibot.yaml`, run by `irona docs`. The KDT templates were not taken.
*   KiBot (a `kibot` on `PATH`, else Docker or Podman with the pinned image) makes the interactive HTML BOM, top and
    bottom renders and a STEP model. Design notes come from `circuit.json` notes and SimCraft results.

## 9. KiCad plugin

*   **Built** (design: `superpowers/specs/2026-12-25-plugin-design.md`): `plugins/irona_plugin/`, with Accept
    applying to the open board. The folder is not `plugins/irona/`, which would hide the `irona` package.
*   One `plugins/irona_plugin/` replaces the separate plugin folders, with tabs Checks, Place, Route critical,
    Simulator, Review and Docs. Preview is worked out from the saved files and drawn on the open board's `User.9`.
*   **Decided (2026-12-25): Accept is in**, applying to the open board; an accepted placement is kept in
    `placement.toml`'s `[accepted]` table (the design file above).
*   The plugin uses SWIG `pcbnew`; the IPC API (`kipy`) was only partly tested (§12).
*   `install_kicad_plugins.py`: `PLUGINS = ["irona_plugin"]`, old folders in `LEGACY_DIRS`.

## 10. Packaging

*   **Done.** `requires-python >= 3.11` (`tomllib`); package data for the rule packs, the router pins and the KiBot
    configuration, with a test that no data file is left out.
*   Dropped: PyYAML (all inputs are TOML), `docs_kdt/**` (the KDT templates were not taken), and a `simcraft` extra:
    `pysimcraft` comes from the SimCraft repository (`SIMCRAFT_PYTHON`), and naming it as a dependency would let pip
    fetch whatever holds that name on the public index.
*   KiBot, ngspice, Freerouting and Java are external tools reported by `irona versions`.

## 11. Suggested order

1.  Restore or redo the fixes in §1.
2.  Assistant removal (§2.3) and the command contract (§2.1).
3.  Rule packs and `drc`/`erc` wrappers (§3).
4.  `circuit.json` (§4).
5.  Spikes: Freerouting round trip, schematic round trip, kipy in Flatpak, SimCraft thermal, KiBot, SimCraft EMI.
6.  Then generator, placement, routing, simulation, docs, plugin — each with tests on the samples in
    `projects/` plus one two-layer routing sample.

## 12. Spike results (2026-12-09)

**Schematic round trip: passed.** Tested with kicad-cli 10.0.8 on `tests/data/flag_demo.kicad_sch` (resave =
`kicad-cli sch upgrade --force`, which is a headless stand-in for "open and save in KiCad").
*   KiCad rewrites a hand-written sheet entirely (tabs, one element per line, `(property ...)` blocks expanded), but
    the netlist from before and after is identical. Resaving a KiCad-written file again is byte-identical, so the
    generator should write KiCad's own layout from the start; then Irona's edits show as small diffs.
*   In-place text edits (prototype: `docs/spikes/sch_edit_prototype.py`) of a KiCad-written sheet: set value, set
    footprint, add a part by cloning a placed symbol, and connect a pin by adding a label at the pin's position all
    produced the right netlist (`R2` on `/VIN` and `/SENSE`) and a 1–2 line diff for property edits.
*   For the resave to be a no-op, inserted items must go where KiCad writes them: labels come before placed
    symbols, each item type is ordered by uuid, and numbers are written as `120`, not `120.0`.
*   ERC on the generated sheet: endpoints must be on the 1.27 mm grid (my 96.19 mm label was flagged off-grid), and
    symbols must be embedded in `lib_symbols` or ERC reports `lib_symbol_mismatch`.

**SimCraft thermal vs Irona's lumped estimate: failed the ±10 % criterion.** `buck_12v_3v3`, U1 = 0.35 W, h = 15 W/(m²·K)
on all faces (Irona's own assumption), mesh 0.8 mm, solve 0.2 s.
*   Irona: 6.6 K rise (31.6 °C at 25 °C ambient). SimCraft: 76.3 K rise (101.3 °C at 25 °C, 141.3 °C at 65 °C; the
    rise does not change with ambient, as expected for a linear model). With h = 10: 86 K.
*   Cause: the sample has 5.5 % top copper and no plane, so heat cannot spread. Irona's model spreads the power over
    the whole board area and multiplies by a hotspot factor of 1.35; it has no conduction at all.
*   Consequence: Irona's `thermal` number is only meaningful for boards with planes. The acceptance test needs a
    reference board with real copper (planes under the hot part), and the quick estimate should say it ignores
    conduction. Not decided: whether to keep the estimate or move straight to SimCraft when it is reachable.

**SimCraft EMI: sized from its guide, not run.** SimCraft already has full-wave FDTD with an absorbing boundary, a
near-to-far-field transform, and field strength at 3 m and 10 m with the margin to FCC Part 15 class B and CISPR 32
class B. Limits that shape `sim emi`: one frequency per run (a sweep needs many runs); free-space result, no ground
plane or antenna-height scan (about ±6 dB against a test site); the excitation is an RF port, not a broadband source;
`import_kicad` homogenises copper into thermal conductivity, so board copper as conductors for FDTD is new work.
Cell count is fine at 0.5 mm (a 100 × 100 × 50 mm box is 4 M cells; the limit is 12 M).

**Freerouting round trip: passed on easy boards, not yet on a real 4-layer board.** Freerouting 2.6.0 (jar, 66 MB, from
the GitHub release; the release's checksums file does not list the jar, so `route --install` must pin a SHA-256 that
Irona computes itself: `a2929fe37767a71d119f52ac99a1615a9aa2b0538742fa514ddafd72a7785729`), Java 25, KiCad 10.0.8.
Scripts: `docs/spikes/freerouting_*.py` (run with `flatpak run --command=python3 --filesystem=<dir> org.kicad.KiCad`).
*   `pcbnew.ExportSpecctraDSN` and `ImportSpecctraSES` both exist in KiCad 10's Python; `kicad-cli` has no DSN export.
*   Headless run: `java -Dgui.enabled=false -jar freerouting-2.6.0.jar -de in.dsn -do out.ses -mp 20` (without the
    property it warns about a missing screen but still runs). 1.4–1.8 s of routing, about 5 s wall with JVM start, on
    `buck_12v_3v3` with all tracks removed, as 2 layers and as 4 layers (layer count raised; the router used only F.Cu
    and vias into the GND zone).
*   After SES import and zone refill: KiCad DRC found no violations except the 11 library-footprint warnings the
    sample always has, no unconnected items; Irona's DRC agreed (PASS, 0 unconnected).
*   Pre-routes: with the 5 SW_NODE tracks locked and the other tracks removed, all 5 survived unchanged and the board
    came out clean (45 tracks, 6 vias, DRC PASS).
*   Not tested: a real 4-layer board with inner layers in use, differential pairs, net-class rules passed to the
    router, time on a crowded board. None of the samples is such a board; that test needs one.

**KiBot: runs, but `config/kibot.yaml` does not run on the current image.** Image
`ghcr.io/inti-cmnb/kicad10_auto_full:latest`, digest
`sha256:96e75f885b15617c6b38aef11db7856a93f4367cab7a0b6c2b30465557619330` (5.39 GB, KiBot 1.9.1, amd64). CI still
uses `kicad_auto_test:dev`, which is why the problems have not shown. Against 1.9.1 the repo config fails, one error at
a time, on:
*   `import: ... optional: true` (not a valid import key; `definitions.yaml` does not exist anyway);
*   `global.kiauto_wait` and `kiauto_time_out` (now `kiauto_wait_start`, `kiauto_time_out_scale`);
*   the `drc` filter type (there is none; DRC filters are not needed because the config runs no DRC preflight, so the
    courtyard filter the plan wanted removed does nothing);
*   output type `render_2d` (does not exist; `pcbdraw` or `render_3d` do).
With those four fixed in a scratch copy, KiBot exits 0 on `buck_12v_3v3` in a few seconds and writes 20 files: iBoM
HTML, Gerbers (F/B Cu, mask, silk, edge) plus job file, PTH and NPTH drill files with PDF maps, pick-and-place CSV,
top and bottom renders, a STEP file (KiBot says to use `export_3d` on KiCad 9+), the KDT text report, and two PDFs.
Warnings: `pdf_sch_print` has no `title_block` option; no `.kicad_pro` next to the sample; paste layers unused.
Findings for §8: the "Engineering report" output is the same `pdf_sch_print` as the schematic PDF (identical size,
38934 bytes), so it is a duplicate, not a report; the KDT output is a plain `report`, not the stackup/drill schedule
its comment claims. §8 must therefore replace the config, not just copy it, and pin the image digest above.

**kipy (IPC API) in the Flatpak: partly tested; the board edits were not reached.** `kicad-python` 0.9.3 from PyPI.
*   Does not install on the host: Python 3.15 has no `pynng` wheel and building it needs cmake. It installs from
    binary wheels into KiCad's own Python 3.14 (`flatpak run --command=python3 org.kicad.KiCad -m pip install
    --only-binary :all: --target <dir> kicad-python==0.9.3`).
*   The API is already on in this KiCad 10 profile (`api.enable_server: true`). The socket is inside the sandbox, at
    `/var/tmp/kicad/api.sock`, so a client has to run inside the same Flatpak instance (`flatpak enter <instance>
    python3 client.py`); a second `flatpak run` has its own sandbox and cannot reach it.
*   With the project manager running, `KiCad(socket_path="ipc:///var/tmp/kicad/api.sock").get_version()` returned
    `10.0.8`. `get_board()` failed there ("no handler ... GetOpenDocuments") because no PCB editor was open.
*   With the PCB editor started on its own, every call returned "KiCad is not ready to reply" for over a minute
    (probably a dialog waiting on the screen; I could not see the desktop). Move footprint / add track / save /
    unsaved-changes were therefore not tested.
*   Consequence: kipy inside the Flatpak needs a visible, interactive KiCad session and a client placed inside its
    sandbox, so it can only serve the plugin's live preview. Everything headless (`place`, `route`) stays on SWIG
    `pcbnew` run as `flatpak run --command=python3`, which the Freerouting spike showed works.
