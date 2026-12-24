# Simulation through SimCraft (plan §7): `sim dc` and `sim thermal`

## Intent

Irona's DC drop and thermal numbers are rough estimates: the thermal one ignores how copper conducts heat.
SimCraft already solves both properly from a KiCad board. Irona drives it and reports findings.

## Goals, non-goals

*   `irona sim dc <project>` and `irona sim thermal <project>`, following the command contract.
*   Inputs are stated by the user in `sim.toml`. Nothing is guessed.
*   The design review and PDF report use SimCraft results when present, the quick estimate otherwise.
*   Not now: `sim emi` (see the end), solving fields in Irona, airflow or enclosures.
*   Would count as failure: overwriting a model open in the user's SimCraft window; reporting a number for a board
    whose copper was silently missing.

## Approaches

1.  **Pads named in `sim.toml`** (picked). A few lines per board; every number traces to something the user wrote.
2.  **Guess source and load from the schematic, with overrides.** Less typing, but passive connectors do not say
    which way current flows, so some guesses would be wrong.

## Decided with the user

*   `dc` and `thermal` now, `emi` later.
*   The plan's "SimCraft within ±10 % of Irona's estimate" condition is dropped: the spike gave 76 K against 6.6 K.
    The estimate stays only as the quick mode, and says that it ignores conduction.
*   Irona runs its own windowless SimCraft, never the user's window.

## `sim.toml`

```toml
ambient_c = 25.0            # default 25
convection_w_m2k = 15.0     # default 15, all faces

[[load]]                    # one per current path; used by `sim dc`
from = "L1.2"               # source pad
to = "J2.1"                 # load pad, on the same net
current_a = 2.0
max_drop_mv = 50.0          # default 50

[part.U1]                   # used by `sim thermal`
power_w = 0.35
max_temp_c = 85.0           # default 85
height_mm = 1.0             # optional
```

Unknown keys, pads that do not exist, and `from`/`to` on different nets are findings, and nothing is run.
`projects/buck_12v_3v3/sim.toml` is added with the values from its `irona-sim.json`.

## Behaviour

*   **Board copy.** Zones are refilled on a scratch copy with KiCad's Python before import. If that is not possible
    and a zone has no fill, the result is a `needs_a_look` finding and status `fail`, not a number presented as good.
*   **SimCraft.** `pysimcraft` is imported if installed, else from `$SIMCRAFT_PYTHON`, else `~/simcraft/python`.
    Irona starts `simcraft serve` on a free port and stops it afterwards. Missing binary, module or token is exit 10
    with what to do.
*   **`dc`.** Per load: resistance, voltage drop, peak current density, track temperature rise (`pcb_dc`, copper at
    ambient). Drop over the limit is a `your_call` finding, and so is a track that would
    heat by more than 20 K (added after review). Tracks that must carry the whole current are worked out by Irona
    from the board, because SimCraft lists only ten tracks; SimCraft's warnings are passed on as findings.
*   **`thermal`.** Steady state, FR-4 with homogenised copper, convection on all faces, element size 0.5 mm
    (`--mesh MM`). Per part: temperature at the top centre of its box; over its limit is `your_call`. Board maximum
    is reported. A trial without the ground pour filled moved
    under 1 % between 0.8, 0.5 and 0.3 mm. (Correction while building: that trial's 106 °C was for missing copper;
    with the zone filled the sample peaks between 58 and 68 °C for meshes from 0.8 to 0.2 mm, with no trend,
    so treat a temperature as good to about ±5 °C.)
*   **Results.** `irona-out/sim/{dc,thermal}.json` in the contract's result format, with the SimCraft version and a
    digest of the board and `sim.toml`. A result whose digest no longer matches is stale and is not used by the
    review or report.
*   **Quick mode.** `sim thermal --quick` is today's lumped estimate. The old form `irona sim <project>` keeps
    working unchanged, so CI and the plugin are not affected.

## Testing

Input checks and finding logic run everywhere, against a stand-in for SimCraft. End-to-end tests on the sample run
only where SimCraft is installed, so CI skips them.

## `sim emi`, later

The 2026-12-09 spike said SimCraft had no broadband source or ground plane. Its current tool list has a
`broadband_em` analysis with a ground plane (not tried). Board copper as conductors may still be missing. It needs
its own spike and design.

## Left to the builder

Module layout, finding codes, how the free port is chosen, and the wording of messages.
