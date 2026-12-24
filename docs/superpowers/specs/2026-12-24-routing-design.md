# Routing: `irona route critical` and `irona route auto` (IRONA_NEXT §6)

Status: approved 2026-12-24 ("Approve both": this design and its downloads).

## What it does
- `irona route critical PROJECT [--dry-run] [--force]`: KiCadRoutingTools routes the critical nets on the outer
  layers; Irona adds those tracks to the board and locks them.
- `irona route auto PROJECT [--router auto|freerouting|orthoroute] [--dry-run] [--force]`: the rest. Freerouting,
  or, above `orthoroute_above` remaining nets on 4+ layers, OrthoRoute first and Freerouting to finish.
  Then KiCad's DRC: unrouted connections and clashes are reported with positions.
- `irona route install [--orthoroute]`: downloads the pinned routers, checking SHA-256.

## Rules
- Critical nets: load current >= 1 A in `irona-sim.json`, every net on a `placement.toml` hot_loop part, and
  `routing.toml` `critical`. Nets with a zone are never critical.
- Width: the wider of the net class width and the IPC-2221 width for the current (10 C rise).
- A router never writes the project's board. It works on a copy in a scratch folder; Irona takes only tracks
  and vias from it, so a router cannot loosen design rules or move parts.
- A board with tracks is refused without `--force`; a copy goes to `irona-out/board-backup/`. `route auto` always
  keeps locked tracks; `route critical --force` removes all tracks.
- OrthoRoute does not see existing copper and uses blind/buried vias. Its nets that clash in DRC are removed and
  given to Freerouting; blind vias are reported.

## Settings (`routing.toml`, optional)
`critical = ["ISENSE"]`, `min_current_a = 1.0`, `temp_rise_c = 10`, `orthoroute_above = 500`, `time_limit_s = 600`.

## Approaches
1. Two Freerouting passes: least code, little say over critical paths.
2. Irona's own router: most control, a second router to debug.
3. KiCadRoutingTools for critical nets, then Freerouting / OrthoRoute. **Chosen by the user.**

## Not in this step
Differential pairs, length matching, a pinned JRE (the system `java` is used), OrthoRoute on a real large board.
