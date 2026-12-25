# What robot-studio needs from Irona

Checked on 2026-12-25 at `acf53bf` plus the uncommitted work on `irona-next/rough-edges`, by reading the source and
running `irona review` on a copy of a real board: `sound-turner`, a small USB-powered desk robot (ESP32-S3, four
microphones, a stepper driver module, eight LEDs). Its schematic is drawn and its board has an outline and zones, but no
parts or tracks yet (electronics repo, commit `ff75fdf`, `pcb/main/`). Nothing in Irona was changed.

robot-studio runs Irona's review in its gate on every task, so a false alarm comes back many times a day, and an agent
spends a round on it each time.

Smallest first. 1 to 3 are fixes; 4 and 5 are new.

## 1. Two false errors

**`VM-001` "Net LED_DATA: 5.0V / 3.3V domain crossing without level shifter".** The shifter is there: U3, an
SN74AHCT1G125 on 5 V, with the 3.3 V microcontroller on its input (`LED_DATA`) and the LEDs on its output (`LED_DATA_5V`).

- Cause: `detect_level_shifters` (`irona/happy/domain_detectors.py`) goes by name, and `_LEVEL_SHIFTER_KEYWORDS` has
  no HCT or AHCT part. `validate_voltage_levels` then compares supply voltages only, not which pin drives.
- Wanted: a buffer from an HCT/AHCT/ACT/VHCT family on the higher supply, whose *input* is on the net, counts as a
  shifter (its inputs accept 3.3 V logic). More generally, warn that a 5 V part may damage a 3.3 V one only when the
  5 V pin is an output or bidirectional.
- Keep: the same part with its *output* on a net that a 3.3 V input reads is still an error.

**`PS-001` "Circular enable dependency: U1 -> U1".** U1 is an MT3608 boost converter with EN tied to its own input,
`VBUS_SW`, which is normal.

- Cause: the analyzer gives U1 the same net, `VBUS_SW`, as `input_rail` and `output_rail`. In a boost the inductor
  sits between the input and SW, so following SW through the inductor leads back to the input. The output is on the far
  side of the diode (D3).
- Wanted: when the inductor leads from SW to the regulator's own input net, treat it as a boost and follow the diode.
  Whatever the topology, the output should never be the input net. Other checks that use `output_rail` gain from this too.

## 2. Suppressions that work everywhere

`.kicad-happy.json` can already hold `suppressions` with a reason, but only the EMC and thermal analyzers apply them.
With `VM-001` and `GP-002` both suppressed, `irona review` marked one finding as suppressed (EMC) and left `VM-001`
as an error: `analyze_schematic.py` loads the file but never calls `apply_suppressions`.

Wanted:

- The schematic, board and SI/PI findings honour the same list, and a suppressed one doesn't count towards `--check`.
- The reason is required, and is shown with the finding in the output, so nothing disappears silently.
- An entry can name the net or part, so accepting one `VM-001` doesn't hide the next one.
- An entry that matches nothing any more is reported, so old ones get cleaned up.
- It is in the README; today only the code mentions it.

## 3. Know what stage the board is at

The board has no footprints and no tracks, yet the review reports:

- `GP-002` "No ground plane zones detected" (error)
- `VS-001` "Via stitching may be insufficient" (warning)

Wanted: work out the stage from the file (no parts placed, placed, routed) and put it in the output. A check that needs
a later stage is listed as "not run yet: needs routing", not as a pass and not as a finding. `--stage` could override it.
The checks must come back by themselves once the board is routed.

## 4. "Can this board be routed?", before routing

The board has 44 rule areas. Forty are for ribs of the plastic cover and should keep only *parts* away; copper and vias
are allowed there. Their file entries list only `(footprints not_allowed)`, and KiCad takes a missing entry as *not
allowed*: `pcbnew` 10.0.9 reports tracks and vias banned in all 44. Our own check read the text and missed it too.

Wanted: a quick check to run after placement, with no router, that reports:

- each rule area's real restrictions as KiCad loads them, and any that rely on a missing entry;
- pads and parts that no track can leave, and nets whose pads are cut off from each other on every layer;
- narrow gaps where more nets must pass than fit, at the net classes' widths and clearances.

It should name the zone or part to blame. A "no" must be certain; anything unsure is a warning.

## 5. Datasheet facts with a source

Two examples from this board, both written from memory by the agent that drew it: the switching limits of the DRV5032FB
magnet sensor, and the ESP32-S3 module's pin table. A reviewer had to send the work back.

The analyzers already ask for such facts (`get_facts`, `get_regulator_features`), but the `datasheet_types` module
they import isn't in the repository, so the answer is always "none" and they fall back to guesses.

Wanted:

- A store of facts per part number: pins (number, name, type), absolute maximums, recommended range, logic thresholds,
  and a few per kind of part (a regulator's enable threshold, a magnet sensor's operate and release points).
- Each fact with min/typ/max, unit, conditions, and its source: file, page and revision. A fact without one isn't used.
- `irona facts get MPN [FIELD]` for a script or agent, and `irona facts check PROJECT` to compare the schematic's
  symbols with the stored pin tables. A part with no facts is "unknown", never a pass.
- Facts come from PDFs the user already has. Irona downloads nothing by itself and needs no paid service.

This is the biggest item. The pin table alone would already be useful.

## Already planned

`irona sim emi`, which waits for SimCraft (`2026-12-25-simcraft-emi-request.md`).

## How robot-studio will check it

On the same board: 1 gives neither error; 2 removes a finding only with a reason, and shows it; 3 lists the two checks as
not run yet; 4 names the forty cover zones; 5 answers the magnet sensor's limits with a page number.
