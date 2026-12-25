# What `irona sim emi` needs from SimCraft

Checked on 2026-12-25 by reading SimCraft's source (nothing was run or changed).

## Already there, on branch `p2-6-broadband-fdtd` (commit d0a6fc3)

`broadband_em` with lumped ports, a ground plane with 1–4 m height scan, E field at 3 m and 10 m over a band, and the
FCC and CISPR 32 class B limits.

## Needed

1.  **That branch merged and in the built binary.** It is not on `main` or the branch checked out now.
2.  **Board copper in the EM solve.** `material_at` (`src/kicad.rs`) turns the board into an FR-4 block whose
    copper only changes thermal properties, so tracks, planes and pads do not exist for the fields. For EMI each
    copper layer's tracks, zones, pads and vias need to be conductors (zero-thickness PEC on the Yee edges is
    enough) at their layer heights, with FR-4 between. This is the blocker.
3.  **Cells thin enough through the board** without filling the air box with them (graded or refined mesh in z), so
    a lumped port can span the gap from a top-layer pad to an inner or bottom ground plane.

## Not needed

Irona will place the ports from pad positions (`add_lumped_port` `from`/`to`), and will scale the 1 V result by the
switching node's own spectrum (the solve is linear), so no special source or limit input is required.

## Useful to know from you

Whether the result series can be read back over `pysimcraft` (`get_results`), and roughly how long a
100 × 60 × 1.6 mm board takes at your finest practical cell.
