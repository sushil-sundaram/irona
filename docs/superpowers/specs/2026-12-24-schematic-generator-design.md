# Schematic generator: design

Covers the generator half of `docs/IRONA_NEXT.md` §4. Status: approved 2026-12-24 (pin-table symbols added the same day).

## Intent
A person or an agent describes a circuit in `circuit.toml`; `irona sch build PROJECT` writes a KiCad schematic a
person can read and approve. After approval the `.kicad_sch` files are the truth, and `irona circuit export`
derives `circuit.json` from them.

## Goals
* The netlist KiCad reads from the output is the one the model describes.
* Parts that belong together are placed together and joined by wires.
* KiCad's own file layout, and the same model gives the same files.
* The `buck_12v_3v3` sample can be generated, exported and checked against its board.

## Non-goals
`sch edit`, syncing a changed model into an approved schematic, buses, multi-unit symbols (reported as an error),
drawing symbols other than plain boxes, downloading symbols, footprints, board placement.

## Anti-goals
A schematic that looks finished but connects something wrong. Running user code. Silently overwriting hand edits.

## Approaches
| Approach | Trade-off |
|---|---|
| A net label on every pin | Small and predictable; signal flow is hard to follow |
| **Wires as well (chosen)** | Reads like a schematic; needs placement and routing code, with more ways to short a net |
| An outside schematic library | Less code; no control over KiCad's layout, so later edits show as large diffs |

## The model
```toml
schema = 1
power = ["VIN", "GND"]          # driven from outside: each gets a PWR_FLAG
notes.main = "Vout = 0.596 * (1 + R1/R2)"

[[part]]
ref = "U1"                      # letters then a number
symbol = "Regulator_Switching:TPS54202DDC"
value = "TPS54202"              # default: symbol name
footprint = "Irona_Footprints:TPS54202"   # default: the symbol's
sheet = "main"                  # default: "main"
group = "buck"                  # optional: parts to place together; default: by connectivity
fields = { MPN = "TPS54202DDCR" }        # optional: written as hidden symbol fields
pins = { VIN = "VIN", SW = "SW_NODE", FB = "FB", BOOT = "BOOT", GND = "GND", EN = "VIN" }
```
A `pins` key is a pin number or name; a name shared by several pins connects all of them. `"NC"` places a
no-connect mark. A pin that is not listed is an error. A net with one pin is an error.

## Symbols that no library has
The model can declare a box symbol from a pin table, used as `symbol = "MYPART"` (no `:`):
```toml
[symbol.MYPART]
pins = [
  { number = "1", name = "VIN", type = "power_in", side = "left" },
  { number = "2", name = "SW",  type = "output",   side = "right" },
]
```
`type` is a KiCad pin type (default `passive`), `side` is `left`, `right`, `top` or `bottom` (default `left`).
Irona writes it to `libraries/symbols/irona_generated.kicad_sym`, adds that library to `sym-lib-table`, and reports
`SCH_GENERATED_SYMBOL` (advisory): the netlist check cannot catch a pin number mistyped from the datasheet. A library
symbol that does not exist is reported per part with close names (`SCH_SYMBOL_MISSING`), all in one run.

## Behaviour
* **Symbols** come from the project's `sym-lib-table`, then KiCad's installed libraries (native or Flatpak). Each
  is copied into `lib_symbols`; derived symbols (`extends`) are flattened.
* **Placement.** Per group, the part with most pins is the anchor; the others go beside the anchor pin they connect
  to, rotated to face it. Groups are laid out left to right, then in rows, on a 1.27 mm grid. The paper size grows
  to fit (A4, A3, A2), and a sheet that does not fit A2 is an error.
* **Wires.** Signal nets within a group are routed orthogonally on the grid, avoiding bodies and other pins, with
  junctions where a net branches. Wires of different nets may cross but never share a segment, corner or end.
* **Labels.** Ground and power nets (names in `power`, or on a power-input pin) use power symbols or labels, not
  long wires. Every text label is a global label, so KiCad names each net exactly as
  the model does (a local label would add the sheet path, and the board would no longer match). A net the router cannot draw cleanly
  falls back to labels and is reported as `SCH_LABELLED` (advisory).
* **Sheets.** One `sheet` value gives one root schematic; several give a root with one subsheet each.
* **Safety.** Files are built in a scratch folder, rewritten by `kicad-cli sch upgrade --force`, and exported as a
  netlist. If its pin groups or net names differ from the model, nothing is written (`SCH_NETLIST_MISMATCH`).
* **Overwriting.** An existing schematic is left alone unless `--force` is given.
* **Command.** `irona sch build PROJECT [--model FILE] [--dry-run] [--force] [--out FILE]`, under the §2.1 contract.
  Exit 10 if `kicad-cli` or the symbol libraries are missing.

## Parts of the code
`irona/schgen/`: `model.py` (read and validate), `symbols.py` (find, flatten, pin positions), `place.py`,
`route.py`, `write.py` (S-expressions, stable UUIDs), `build.py` (orchestrate and verify). Placement and routing
take plain geometry, so they are tested without KiCad.

## Tests
Unit tests for each module; properties checked on routed output (no shared segments between nets, every pin
reached or labelled). KiCad tests, skipped without `kicad-cli`: netlist equals model, ERC has no errors, a resave
is byte-identical, for the sample and for a two-sheet fixture.

## Calls I made (change any)
* The sample's `C_BOOT` becomes `C5`, in its board too: KiCad treats a reference without a number as unannotated.
* The sample uses KiCad's stock symbols with its own footprints.
* Looking good is judged by you on a rendered page of the sample; tests only check correctness.
