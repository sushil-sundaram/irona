# Irona

Design, analysis and documentation tools for KiCad 9 and 10. Irona writes a schematic from a circuit model, makes, places and routes the board, and checks, simulates, reviews and documents it. It is one PCB Editor action plugin and a command-line interface that share one Python core with no third-party dependencies, plus an MCP server that connects the design to Claude Code, Claude Desktop and Antigravity.

The plugin's window has one tab per job:

| Tab | Purpose |
| --- | --- |
| **Checks** | Design-rule check of the board (track, pad and via clearance, drill, annular ring, courtyard overlap, edge clearance, unconnected items) and electrical-rule check of every schematic sheet. |
| **Place** | Preview where `irona place` would put the parts, then accept or clear. |
| **Route critical** | Preview the tracks `irona route critical` would add, then accept or clear. |
| **Power copper** | Check that each current path in `sim.toml` is wide enough; preview and accept the copper pours it needs. |
| **Layout search** | Try many placements, route each and list the best. |
| **Simulator** | DC IR drop and current density per net, a lumped thermal hotspot estimate, and microstrip impedance per routed trace. |
| **Review** | SI/PI review against IPC-2221/2222/2223/6012, plus a circuit review covering power rails, regulators, EMC pre-compliance and JLCPCB/PCBWay DFM. |
| **Docs** | Design report PDF, schematic PDF, Gerbers and drill files, BOM and placement CSVs, a fabrication ZIP and an index page. |

The plugin window uses the [Dracula](https://draculatheme.com) colour palette.

The screenshots below show the earlier separate windows; the same controls are now tabs of one window, and the Checks tab also names the rule packs in use.

| Simulator | Design Review |
| --- | --- |
| ![Simulator dialog](docs/screenshots/simulator.png) | ![Design Review dialog](docs/screenshots/design_review.png) |
| **Rule Check** | **Docs** |
| ![Rule Check dialog](docs/screenshots/rule_check.png) | ![Docs dialog](docs/screenshots/docs.png) |

## Requirements

- KiCad 9.0 or 10.0 (native or Flatpak) for the plugins
- Python 3.11 or later for the CLI; no third-party packages are required
- `kicad-cli` for Gerber, drill and schematic PDF export, `circuit export`, `sch`, `bom`, `drc --kicad`, `erc --kicad` and routing. It is found on `PATH`, inside the KiCad Flatpak, or via `flatpak run`. Without it `docs` reports those outputs as skipped, and the other commands say it is missing.
- KiCad's Python (`pcbnew`, native or Flatpak) for `board init`, `place` and `route`
- Only for the commands that use them: [SimCraft](https://github.com/sushil-sundaram/simcraft) (`sim dc|thermal|emi`), ngspice (`spice`), the routers and Java runtime from `route install` (`route`, `search`), and KiBot, Docker or Podman (the extra `docs` outputs)

## Installation

```bash
git clone https://github.com/sushil-sundaram/irona.git
cd irona
python3 install_kicad_plugins.py
```

The installer copies the Irona plugin into the user plugin folder of every KiCad 9/10 installation it finds and points them at the cloned repository, so updating the repository updates the plugin after a KiCad restart. It also removes retired Irona plugins (including the four separate ones) if present.

| Option | Effect |
| --- | --- |
| `--dry-run` | Print the changes without making them |
| `--register-mcp` | Add the Irona MCP server to Antigravity, Claude Desktop and Claude Code (user scope). Existing config files are backed up as `*.bak` |
| `--uninstall` | Remove all Irona plugins (with `--register-mcp`, also the MCP registrations) |

Restart the PCB Editor, or choose **Tools → External Plugins → Refresh Plugins**. The plugin appears on the toolbar and under **Tools → External Plugins**.

## Using the plugin

The **Irona** button opens one window with a tab for each job. It works from the files on disk, so save the board and schematic first. Outputs are written to `<project>/irona-out/`.

- **Checks** — the minimum clearance and drill size start at the project's rule packs' values; change one to override it, then select **Run** (DRC and ERC).
- **Place** and **Route critical** — **Preview** draws the proposal on `User.9` (the comments layer where the board has `User.9` switched off) without changing anything. **Accept** applies it to the open board, which you then check and save; an accepted placement is also written to an `[accepted]` table in `placement.toml`, which `irona place` holds to until you delete it (Ctrl+Z in KiCad takes the table back with the parts, while KiCad stays open). **Clear preview** removes the drawing. These need `circuit.json`, and routing needs `irona route install`.
- **Simulator** — enter the load current for each supply net and the dissipation of each power component, set the ambient temperature and limits, then select **Run**. Inputs are saved to `<project>/irona-sim.json` and reused by the CLI and the design report.
- **Review** — runs the SI/PI and circuit reviews; results can be filtered by severity, and the circuit review's Markdown report is available from **Open report**.
- **Docs** — select **Generate**. Double-click a result row to open that file. KiBot's outputs need `irona docs` in a terminal when KiCad runs as a Flatpak.
- **Power copper** — **Check widths** judges each current path of `sim.toml` on the saved board (`irona sim current`). **Preview** and **Accept** work out and add the copper pours heavy paths need (`irona route pours`). **Edit sim.toml** opens the file, writing a commented example first if there is none.
- **Layout search** — runs `irona search` beside KiCad: many placements, each routed and scored, listed best first. It can take an hour, carries on if the window is closed and stops when KiCad quits (Flatpak). Double-click a layout to open its folder; the open board is never changed. **Install routing tools** appears when something is missing.

## MCP server

`python3 -m irona mcp` serves the design over stdio to any MCP client (Claude Code, Claude Desktop, Antigravity), which brings its own model and web search; no API key is needed. The tools are a project overview (every part with value, footprint, MPN, manufacturer and datasheet link), per-part pin detail (pin name, electrical type, net and the pins it connects to), net listings, and Irona's rule check, design review and simulation. Connectivity comes from the saved board (from `circuit.json` when there is no board), pin names from the schematic's symbols, and part fields from the schematic.

Register it with `install_kicad_plugins.py --register-mcp`, or add it by hand:

```json
{
  "mcpServers": {
    "irona": {
      "command": "python3",
      "args": ["-m", "irona", "mcp", "--project", "/path/to/kicad/project"],
      "env": { "PYTHONPATH": "/path/to/irona" }
    }
  }
}
```

`--project` is optional: the design tools also take a `project` argument, and `find_projects` lists the KiCad projects under a `root` folder.

Availability, pricing and datasheet details come from the client's web search at the time of the question and can change; treat the answers as a starting point for review, not a substitute for checking the datasheet.

## Command-line interface

```bash
python3 -m irona sim    dc PROJECT [--out FILE]              # SimCraft, inputs from sim.toml
python3 -m irona sim    thermal PROJECT [--quick] [--mesh MM] [--out FILE]
python3 -m irona sim    emi PROJECT [--mesh MM] [--out FILE]
python3 -m irona sim    PROJECT [--current NET=A ...] [--power REF=W ...] [--ambient C] [--save] [--check]
python3 -m irona check  PROJECT [--check]
python3 -m irona drc    PROJECT [--kicad] [--clearance MM] [--drill MM] [--out FILE]
python3 -m irona erc    PROJECT [--kicad] [--out FILE]
python3 -m irona rules  build|check|list PROJECT [--dry-run] [--out FILE]
python3 -m irona circuit export PROJECT [--dry-run] [--force] [--out FILE]
python3 -m irona ato ATO_PROJECT PROJECT [--build NAME] [--no-build] [--force] [--dry-run]
python3 -m irona sch build PROJECT [--model FILE] [--dry-run] [--force] [--out FILE]
python3 -m irona sch sync  PROJECT [--model FILE] [--dry-run] [--out FILE]
python3 -m irona sch edit  PROJECT set-value|set-footprint REF TEXT [--dry-run] [--out FILE]
python3 -m irona sch edit  PROJECT set-field REF NAME TEXT
python3 -m irona sch edit  PROJECT add-part REF SYMBOL --pin PIN=NET ... [--value V] [--footprint F] [--sheet NAME]
python3 -m irona sch edit  PROJECT connect REF PIN NET
python3 -m irona board init PROJECT [--dry-run] [--force] [--out FILE]
python3 -m irona place PROJECT [--dry-run] [--force] [--out FILE]
python3 -m irona route install [--orthoroute]
python3 -m irona route critical PROJECT [--dry-run] [--force] [--out FILE]
python3 -m irona route auto PROJECT [--router auto|freerouting|orthoroute] [--dry-run] [--force] [--out FILE]
python3 -m irona versions
python3 -m irona routable PROJECT
python3 -m irona facts get MPN [FIELD] | facts check PROJECT
python3 -m irona parts update --url URL                      # make a database the parts library
python3 -m irona parts search WORD ... [--package P] [--min-stock N] [--basic] [--attr NAME=TEXT]
python3 -m irona parts get C12345|MPN [--online] | parts datasheet C12345|MPN
python3 -m irona review PROJECT [--summary | --check NAME] [--stage unplaced|placed|routed]
python3 -m irona bom    PROJECT [--fab auto|jlcpcb|pcbway|generic] [--dry-run] [--out FILE]
python3 -m irona spice  PROJECT [--out FILE]                 # needs ngspice
python3 -m irona docs   PROJECT [--out DIR] [--check]
python3 -m irona mcp    [--project PROJECT]
```

`sim PROJECT`, `check`, `review` and `docs` print JSON. With `--check`, `sim PROJECT`, `check` and `docs` exit with status 1 when a limit is exceeded, an error is found or (for `docs`) an output could not be made, which makes them suitable as CI gates. (`review --check NAME` is different: it runs one review check.) When `sim PROJECT` is run without inputs it uses those saved in `irona-sim.json`.

`drc`, `erc` and the other engine commands (`sim dc|thermal|emi`, `rules build|check`, `circuit export`, `sch`, `board init`, `place`, `route`, `routable`, `facts check`, `bom`, `spice`) follow Irona's command contract: one JSON finding per line (`ref`, `code`, `bucket`, `message`, `fixable`), where `bucket` is `your_call` (blocks approval), `suggested` (advisory) or `needs_a_look` (crash or out of scope). They exit 0 when the check ran, even if it found errors; 1 when it crashed; 10 when a required input or tool is missing. `--out FILE` also writes a result file with the counts, a digest of the project's input files and the engine's report. `versions` prints the versions of KiCad, KiBot, SimCraft, ngspice, Java, Freerouting and Irona (`null` when not found).

`drc --kicad` and `erc --kicad` run KiCad's own checks (`kicad-cli`, native or the `org.kicad.KiCad` Flatpak) and report them in the same format; `drc --kicad` also says when the generated rules file is missing or out of date.

`review --summary` says what the board is (size, layers, part counts, ICs, supply nets) in a few lines. `review --check` runs one of `hot-loop`, `return-paths`, `ipc2221`, `ipc2222`, `teardrops`, `ipc6012`, `emc` or `dfm`.

The review reads how far along the board is: `unplaced` (no part inside the outline), `placed`, or `routed` (it has tracks). A check that needs a later stage is listed under `not_run` with what it needs, and is neither a pass nor a finding; the EMC risk score and the overall grades wait for routing. `--stage` overrides what was read.

A review finding you have judged and accept is set aside in `.kicad-happy.json` in the project (or a folder above it), and the reason is required:

```json
{"suppressions": [{"rule_id": "VM-001", "nets": ["LED_DATA"], "reason": "U3 shifts it"}]}
```

`components` and `nets` (globs) narrow an entry to the part or net it was judged for. A suppressed finding is still shown, with its reason, and is left out of the error and warning counts; SI/PI and section scores do not change. The SI/PI sections go by `SI-HOTLOOP`, `SI-RETURN`, `IPC-2221`, `IPC-2222`, `IPC-2223` and `IPC-6012`. A full `review` lists under `suppressions` the entries that no longer match anything and those ignored for having no reason.

`bom` writes `irona-out/bom/` in the chosen fab's columns from the schematic, leaving out parts marked "do not populate". Part numbers come from the `LCSC`, `MPN` and `Manufacturer` symbol fields, and parts without one are listed. `spice` solves the dividers, filters, decoupling and similar blocks found in the schematic in ngspice and reports the ones that fail or could not be simulated.

### Parts and datasheet library

`parts update --url URL` copies a JLCPCB/LCSC parts database in the [jlcparts](https://github.com/yaqwsx/jlcparts) SQLite format to `~/.local/share/irona/parts` (or `$IRONA_PARTS`); a local file is given as a `file://` URL. Irona does not come with a source. `search` and `get` then work offline and print the datasheet link with each part. Stock and prices are as old as the database (`library_age_days`). `datasheet` saves one part's PDF under the library folder. The MCP server offers the same library as `search_parts` and `get_part`.

`get --online` also asks DigiKey and Mouser, with your own keys: `DIGIKEY_CLIENT_ID` and `DIGIKEY_CLIENT_SECRET`, and `MOUSER_SEARCH_API_KEY`. Their answers are shown under each supplier's name and are not saved, because Mouser's API terms do not allow storing them.

### Designs written in atopile

[atopile](https://atopile.io) describes a circuit as code. It is a separate install that needs Python 3.14 (`uv tool install atopile --python 3.14`); set `IRONA_ATO` if `ato` is not on PATH. `irona ato ATO_PROJECT PROJECT` runs `ato build` and writes `PROJECT/circuit.json` from the parts and nets of the board atopile wrote, and names its footprint libraries in `PROJECT/fp-lib-table`. `board init`, `place` and `route` then work as for a schematic. There is no KiCad schematic on this path, so the commands that read one (`erc`, `bom`, `spice`, `sch`) do not apply.

### Changing an approved schematic

`sch edit` makes one small change and `sch sync` carries the changes in `circuit.toml` into the existing schematic; neither redraws it, and `sync` removes nothing. Each run is tried on a copy first: KiCad's netlist there must equal the old one plus exactly the asked changes, or nothing is written. The old sheets are kept in `irona-out/sch-backup/`. A new part is placed below the sheet's contents with a global label on each pin. A pin with wires or a power symbol on it is not reconnected (do that in KiCad), and nothing is changed while the schematic is open in KiCad.

### circuit.json

`circuit export` writes `circuit.json` next to the schematic from KiCad's own netlist: every part (reference, value, footprint, symbol, pins and their nets, pin names and types), every net with its pins, the nets that carry a PWR_FLAG, and the free text on each sheet. ERC, the SI/PI review, the PDF report's BOM, `board init`, `place`, `route` and `facts check` read it; the MCP design tools take connectivity from the board and fall back to this file when there is none. It needs `kicad-cli`, and it refuses to write when the export looks broken (for example when the schematic's symbols are missing and pins come out as `Pad??`). An older `<project>_netlist.json` is still read when there is no `circuit.json`.

### Building a schematic from circuit.toml

`sch build` writes a wired KiCad schematic from `circuit.toml` in the project folder. See `projects/buck_12v_3v3/circuit.toml` for an example.

```toml
schema = 1
power = ["VIN", "GND"]                 # driven from outside: each gets a PWR_FLAG

[[part]]
ref = "U1"                             # letters then a number
symbol = "Regulator_Switching:TPS54202DDC"
value = "TPS54202"                     # optional
footprint = "Irona_Footprints:TPS54202" # optional
sheet = "main"                         # optional: several names give several sheets
fields = { MPN = "TPS54202DDCR" }      # optional
pins = { VIN = "VIN", SW = "SW_NODE", FB = "FB", BOOT = "BOOT", GND = "GND", EN = "VIN" }
```

Every pin must be listed, by number or name; use `"NC"` for an unused one. For a part no library has, add a pin table and use its name as the symbol:

```toml
[symbol.MYPART]
pins = [
  { number = "1", name = "VIN", type = "power_in", side = "left" },
  { number = "2", name = "SW", type = "output", side = "right" },
]
```

Irona draws it as a box, saves it in `libraries/symbols/irona_generated.kicad_sym`, and asks you to check its pin numbers. Before writing anything it has KiCad read the netlist back and compares it with the model. An existing schematic is replaced only with `--force`, which keeps a copy in `irona-out/sch-backup/`. It needs `kicad-cli` and KiCad's symbol libraries.

### Making and placing a board

`board init` makes `<project>.kicad_pcb` from `circuit.json` and `board.toml`: outline, layers, every footprint with its nets, mounting holes, zones and the rule files. `place` then moves the parts: fixed parts, edge connectors, the main ICs with their power loops and decoupling, then the rest. Both settings files are optional; coordinates are mm from the outline's top-left corner.

```toml
# board.toml
size = [40.0, 30.0]          # omit to size from the parts
layers = 2                   # 2 or 4
[holes]
footprint = "MountingHole:MountingHole_3.2mm_M3"
inset = 4.0
[[zone]]
net = "GND"
layers = ["F.Cu", "B.Cu"]
[[keepout]]
rect = [30.0, 0.0, 40.0, 8.0]
```

```toml
# placement.toml
fixed = { J1 = [3.0, 15.0, 90] }    # x, y, rotation
edge = { J2 = "right" }
anchors = { C1 = ["U1", "VIN"] }    # next to U1's pin on VIN
hot_loop = ["C2", "L1"]
halo_mm = { L1 = 1.0 }
groups = { input = ["J1", "C1"] }
group_order = ["input"]
```

An existing board is replaced only with `--force`, and a board with tracks is placed only with `--force`; a copy is kept in `irona-out/board-backup/`. Both commands need KiCad (they write the board with its `pcbnew`). Nothing is routed.

### Simulation with SimCraft

`irona sim dc` and `irona sim thermal` solve the board with [SimCraft](https://github.com/sushil-sundaram/simcraft) on a private, windowless server. Irona needs the `simcraft` program (on `PATH` or `SIMCRAFT_BIN`) and its `pysimcraft` module (installed, or `SIMCRAFT_PYTHON`). Zones are refilled on a copy of the board first. List what to simulate in `sim.toml`:

```toml
ambient_c = 25.0          # default 25
convection_w_m2k = 15.0   # default 15, all faces

[[load]]                  # one per current path (sim dc)
from = "L1.2"             # source pad
to = "J2.1"               # load pad on the same net
current_a = 2.0
max_drop_mv = 50.0        # default 50

[part.U1]                 # sim thermal
power_w = 0.35
max_temp_c = 85.0         # default 85
```

`sim dc` blocks on a drop over its limit, or a track that would heat by more than 20 K (IPC-2221). Where current runs through zones or pads no track heating is judged; check the reported peak density. Results are kept in `irona-out/sim/`; the review uses the DC result, and the design report the DC and thermal results, until the board or `sim.toml` changes. On the sample board a temperature moves by about ±5 °C with the mesh size (`--mesh`), so treat a part close to its limit with care. `irona sim thermal --quick` gives the lumped estimate, which ignores conduction.

`irona sim current` needs no SimCraft. For each `[[load]]` it checks the tracks and vias that carry the whole current against the IPC-2221 width for a `temp_rise_c` rise (from `routing.toml`, default 10 K) and the copper weight in `rules/project.toml` (`copper_oz` outer, `inner_copper_oz` inner, default 0.5). A via is rated on its barrel with 20 µm of plating. Where the net has a filled zone, it also checks that a wide enough path of copper joins the two pads on one layer (fill zones in KiCad first). A path split between the two outer layers passes when each has copper for half of it. Other parallel copper is not added up.

`irona search` ranks layouts partly by an estimate of the switching loop inductance (`sim/loop.py`: strip formulas, good for comparing layouts of one board, not an absolute figure), and breaks a layout that fails `sim current`.

`irona sim emi` estimates what a switching node radiates, against the selected emissions pack's limit at 10 m, from 30 MHz to 1 GHz. State each node; nothing is guessed:

```toml
[[emi]]
node = "U1.2"      # a pad on the switching net
ground = "GND"     # the plane under it, on another layer
volts = 12         # swing
freq_hz = 500e3
duty = 0.28
rise_ns = 10
```

It needs a SimCraft with board copper in its field solver (P4.8a). Below 250 MHz the solver's values depend on the size of the modelled air, so they are extrapolated from 250 MHz at 40 dB per decade (a small capacitive node). The result covers the node's voltage against its plane only: not the current loop through the switch and input capacitor, and not cables, which often dominate. Treat it as a comparison between layouts, with ±6 dB at best, and never as a pass of an EMC test.

### Documentation

`irona docs` writes to `irona-out/docs/`: an index page, the design report, the schematic PDF, BOM and position CSVs, Gerbers and drill files, the fab ZIP and `design_notes.md` (sheet notes and SimCraft results, when there are any). The fab ZIP is what goes to the fab.

KiBot adds, under `kibot/`: an interactive HTML BOM, top and bottom 3D renders and a STEP model. Irona uses a `kibot` on `PATH`, or Docker or Podman with the pinned image, which it never downloads by itself:

```bash
docker pull ghcr.io/inti-cmnb/kicad10_auto_full@sha256:96e75f885b15617c6b38aef11db7856a93f4367cab7a0b6c2b30465557619330
```

For the sample the KiBot files are `ibom/buck_12v_3v3-ibom.html`, `renders/buck_12v_3v3_top.png`, `renders/buck_12v_3v3_bottom.png` and `3d/buck_12v_3v3.step`. With `--check`, `irona docs` exits 1 when `kicad-cli` or KiBot fails, or when either is not there to make its outputs.

### Routability, before routing

`irona routable PROJECT` needs a placed board and no router. It lists each rule area's restrictions as KiCad loads them (KiCad takes a missing `tracks` or `vias` entry as *not allowed*), pads that no track can leave, nets whose pads are cut off from each other on every layer, and straight cuts across the board that more nets must cross than tracks fit, naming the rule area, pad or edge in the way. An error holds even at the narrowest track and clearance the board allows; what only fails at a net class's own width is a warning, as is anything a copper zone might join. Existing tracks are ignored, and vias are taken to go through the whole board. Finding nothing is not a promise that a router will finish.

### Circuit to factory files

```bash
irona build PROJECT --out result.json
```

`PROJECT` holds `circuit.toml`, `board.toml` and, if wanted, `placement.toml`, `routing.toml`, `sim.toml` and `rules/project.toml`. The command draws the schematic (or carries the model's changes into the one there), makes the board (or keeps the one there, with its outline, areas and fixed parts), routes many layouts, gives the footprints the schematic's fields, moves the reference labels clear of pads and edges (hiding one that has no clear place), and takes the best layout on which KiCad's ERC and DRC, compared with the schematic and with every rule at least at its default, report nothing, warnings included. It then runs the current check (and the SimCraft DC and thermal runs when SimCraft is installed; the result says which ran) and writes Gerbers, drill, positions, BOM and schematic PDF to `irona-out/build/factory/`.

Where two circuits must stay a set distance apart (mains and low voltage, say), list them in `rules/project.toml`. Irona writes the distance into the KiCad rules, keeps the parts' pads that far apart, and gives it to Freerouting. A mounting hole or fiducial is a part with a `Mechanical:` symbol and no `pins`.

```toml
[[isolation]]
between = [["AC_*"], ["+5V", "GND"]]
mm = 8.0
why = "reinforced insulation"
```

A symbol, pin or footprint that does not exist is reported with the close names, or the pins the symbol has. Pins are compared with the stored datasheet facts (`facts/`) where there are any, and parts with no `MPN` are listed.

The project's files change only when all of that passes; what they replace is kept in `irona-out/build-backup/`. Otherwise they are left as they were, the findings say why, and `data.finished` in the result file is false (exit code 0 only means the command ran). `--fresh` draws the schematic and board again from the input files. While it runs, `irona-out/build/progress.json` (or `--progress FILE`) is replaced after each step and each layout: step, layouts routed and passed, the best board so far, seconds, and `running`, `finished`, `failed` or `stopped`. Interrupting or terminating the command ends the routers too.

### Layout search

`irona search PROJECT` tries many placements (simulated annealing against a quick wire-length, power-loop and crossing estimate), routes the best different ones with the same routers as `route critical` and `route auto` (after adding a via at each surface pad of a poured net), joins solidly to its pour any pad the pour reaches with only one thermal spoke (named in the report), checks each with KiCad's DRC and ranks them against `irona place`'s own placement. The board is not changed: every layout is a project copy under `irona-out/layout-search/`, with `report.md` and a picture of each. `--candidates` sets how many are routed (default 40). `--shrink` first looks for the smallest rectangular outline on which a layout still routes with no DRC errors, then searches on that size; it will not go so small that the part powers in `sim.toml` would warm the board by more than `--max-rise` (a rough figure, not a thermal simulation). Parts in `placement.toml` stay where it puts them: fixed parts do not move and edge parts only slide along their edge. It suits small two and four layer boards. A layout only counts if every current path in `sim.toml` stays inside its `max_drop_mv` (a current path that needs more than 0.25 mm is laid first, as a locked track of the full width that is narrowed only to leave a pad too small for it, with a pour over that end; the other tracks are widened to suit, up to 1.5 mm) and a step-down supply is kept together: a short switch node, a tight power loop and output capacitors beside the inductor. The score weights power-loop, switch-node and critical-net length, voltage drop, total track and vias; it does not simulate EMI or heat, so look over a layout before you use it.

### Routing

`route critical` routes the switching, high-current and listed nets with [KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools) and locks them. `route auto` routes the rest with [Freerouting](https://github.com/freerouting/freerouting); on boards with 4 or more layers and more than 500 remaining nets, [OrthoRoute](https://github.com/bbenchoff/OrthoRoute) (GPU) goes first and Freerouting finishes. Both are given the project's copper-to-edge clearance. Freerouting is also given the clearances of the voltage and `[[isolation]]` rules in `rules/project.toml`; nets that need them are left to it. Both end with KiCad's DRC and report what is unrouted. On 4 or more layers, add ground and power planes first (`[[zone]]` in `board.toml`), and give the project design rules fine enough for its parts. Signal tracks are kept off inner layers that are mostly plane. Freerouting is not told where a zone may not fill, so in a rule area that forbids the pour on every plane layer of a net, Irona tells it to place no vias at all (signal vias included). Planes made by `board init` use your project's clearance; in zones you drew yourself, KiCad's 0.5 mm default can cut a plane apart between fine vias, so set the zone clearance to 0 (the net class rule then applies).

`route pours` (run it first) adds a filled pour for each `[[load]]` in `sim.toml` that needs more than 1 mm of copper (`--min-width`), and keeps it only if a wide enough path runs through the fill and KiCad finds no new error. Pads join these pours solid. Pads on different outer layers get a pour on each and an array of vias between them, sized from the current.

`route install` downloads the pinned versions, with a Java runtime for Freerouting, to `~/.local/share/irona` (`IRONA_HOME`); `--orthoroute` adds CUDA libraries for an NVIDIA GPU. Routers only see a copy of the board: tracks and vias are all that come back. The routers get the net classes but not `.kicad_dru` rules (a mains clearance, say): when the result breaks more of those than the board did before, nothing is written. Route such nets by hand first and lock them.

OrthoRoute is made for very large backplanes; its author advises against ordinary boards. It does not see existing copper (clashing nets are given to Freerouting) and uses blind or buried vias, which not every fab makes.

```toml
# routing.toml (optional)
critical = ["ISENSE"]     # in addition to nets with >= 1 A and the hot-loop parts' nets
min_current_a = 1.0
temp_rise_c = 10          # IPC-2221 width for the currents in irona-sim.json
orthoroute_above = 500
time_limit_s = 600
optimize = false          # true: Freerouting also tidies the copper afterwards, which can take minutes
```

### Datasheet facts

Facts you have taken from datasheets are kept one TOML file per part, in `facts/` in the project (or `$IRONA_FACTS`, or `~/.local/share/irona/facts`). Every entry needs its source file, revision and page, or it is not used.

```toml
mpn = "DRV5032FB"          # aliases = [...] for orderable part numbers
source = "drv5032.pdf"     # source and revision may be set once here, or per entry
revision = "G"

[[pin]]
number = "1"
name = "VCC"
type = "power_in"
page = 3

[[fact]]
field = "operate_point"
max = 4.8                  # min / typ / max
unit = "mT"
conditions = "VCC 1.65 to 5.5 V"
page = 6
```

`irona facts get MPN [FIELD]` prints what is stored. `irona facts check PROJECT` compares each symbol's pins (from `circuit.json`; the MPN field, else the value) with the stored table. A part with no facts is reported as unknown. Irona downloads nothing and reads no PDF itself, and these are the fields the review reads: `supply_voltage` (min, max) and `supply_abs_max` for parts powered from a named rail (`DS-SUPPLY`), `en_v_ih` (max) with the pin table for regulator enable pins, and `io_abs_max` (max) with `v_ih` (min) where two voltage domains meet. Other fields are stored for you and your tools.

### Rule packs

Design limits come from rule packs: TOML files in `irona/rules/packs/`, each with its source document, the date it was read, and a reference per value. These ship with Irona; the first three are the defaults:

| Pack | Kind | Source |
|---|---|---|
| `pcbpower-india-standard` | fab | PCB Power technical capabilities page (read 2026-12-09) |
| `ipc2221-class2` | ipc | IPC-2221B Table 6-1 conductor spacing by voltage, from a published reproduction; marked unverified until checked against the standard |
| `cispr32-class-b` | emissions | CISPR 32 Class B limits, radiated 30 MHz–6 GHz and AC mains conducted, read from `irona/happy/emc_formulas.py`; nothing simulates conducted emissions yet |
| `jlcpcb-standard` | fab | JLCPCB rigid FR-4 limits, from their capabilities page (use instead of the PCB Power pack) |
| `ipc2221-class3` | ipc | As the class 2 pack, judged as class 3 (use instead of it) |
| `cispr32-class-a` | emissions | CISPR 32 Class A limits (use instead of class B) |

A project chooses packs and sets its own facts in `rules/project.toml`:

```toml
packs = ["pcbpower-india-standard", "ipc2221-class2", "cispr32-class-b"]
copper_oz = 1               # picks the fab's values for this copper weight
outer_column = "B4"         # IPC-2221 column for outer layers (B4: coated); inner layers use B1
[net_voltage]
VIN = 48
"HV*" = 400                 # wildcards allowed; nets not listed count as 0 V
```

Packs in `<project>/rules/packs/` override built-in ones of the same name. When packs are combined, a minimum takes the larger value, a maximum the smaller, and a set the intersection. Copper clearance between two nets is the largest of the fab minimum, the IPC spacing for the voltage between them, and the net class in the `.kicad_pro`.

`rules build` writes `<project>.kicad_dru` (layer minimums plus a clearance rule for each voltage band) and raises, never lowers, the board minimums and net classes in the `.kicad_pro`; it keeps `.bak` copies of files it replaces. `rules check` reports when the rules file is missing or stale, when the `.kicad_pro` is looser than the packs, and when the board breaks a fab limit such as layer count or thickness. Irona's `drc`, the plugin's Checks tab, the design review and the EMC analysis all use the same packs; a clearance or drill typed into the plugin, or passed with `--clearance` / `--drill`, is reported as an override.

Example using the bundled sample project:

```bash
python3 -m irona sim projects/buck_12v_3v3 --current VOUT_3V3=2 --power U1=0.35 --save --check
python3 -m irona docs projects/buck_12v_3v3
```

`pip install .` additionally provides an `irona` executable.

## Methodology and limitations

Results from the built-in models below (`irona sim PROJECT`, the Simulator tab, `sim thermal --quick` and the design review) are first-order engineering estimates intended to catch problems early. They do not replace field-solver or FEM analysis; `sim dc`, `sim thermal` and `sim emi` use SimCraft for that, with the limits described above.

- **IR drop and current density** — R = ρL/(W·t) and J = I/(W·t), evaluated over power-width track segments (≥ 0.5 mm) of each net, assuming 1 oz copper. A loaded net without such a track is "not judged" and the result is `INCOMPLETE`, which `--check` does not accept; `irona sim dc` also solves zones.
- **Thermal** — natural-convection lumped model over the board outline (Edge.Cuts), with a 1.35 hotspot factor.
- **Impedance** — IPC-2141 surface microstrip formula, assuming 1.5 mm FR-4 and 1 oz copper.
- **Design review** — switching regulators are found from board connectivity (an IC sharing a net with an inductor); the hot loop is measured to the input capacitor nearest the IC's supply pin. Boards without one skip those checks.

## Development

```bash
python3 -m unittest discover -s tests -t .
```

The tests run against the sample projects in `projects/`. `buck_12v_3v3` is a clean reference design; `test_proj` contains deliberate DRC violations. GitHub Actions runs the tests and the simulation and rule-check gates on every push, and builds the documentation with `irona docs --check` in a pinned KiBot image.

### Repository layout

```
irona/                  core library (standard library only)
  sexpr.py, board.py    KiCad S-expression reader; .kicad_pcb model shared by DRC, simulator and review
  contract.py           command contract: findings, exit codes, result files, tool versions
  rules/                rule packs and the .kicad_dru / .kicad_pro they generate
  circuit.py            circuit.json
  schgen/, schedit.py   schematic from circuit.toml; edits to an existing one
  layout/               board init and placement
  route/                critical and auto routing, pinned routers
  routability.py        can the placed board be routed at all
  sim/                  SimCraft DC, thermal and EMI runs
  simulation.py         built-in estimates
  drc.py, erc.py        rule checks
  kicad_cli.py          KiCad's own DRC and ERC
  bom.py, spice.py      fab BOM; ngspice subcircuit checks
  facts.py              datasheet facts
  sipi_review.py        SI/PI and IPC review
  circuit_review.py     circuit review (wraps the vendored analyzers in happy/)
  report_pdf.py         PDF design report
  docs.py               kicad-cli exports, BOM, placement, fab package
  kibot.py              KiBot outputs (kibot.yaml)
  preview.py, kicad_board.py  the plugin's preview and Accept
  design_context.py     parts, fields and pin-to-net connectivity of a project
  mcp_tools.py          design tools served by the MCP server
  mcp_server.py         MCP server (stdio)
  kicad_ui.py           shared plugin registration and dialog base
  theme.py              colour palette
  cli.py                command-line interface
plugins/irona_plugin/   KiCad action plugin, one window with a tab per job
projects/               sample projects used by the tests
tests/                  unit tests
graphify-out/           generated code knowledge graph
install_kicad_plugins.py
```

## Acknowledgements

- [kicad-happy](https://github.com/aklofas/kicad-happy) by aklofas: the circuit review uses its analyzers, vendored in `irona/happy/`. See that project for its licence terms.
- [KDT_Hierarchical_KiBot](https://github.com/nguyen-v/KDT_Hierarchical_KiBot) by nguyen-v: an inspiration for how Irona uses KiBot; its drawing templates are not included.

## License

Irona is released under the [MIT License](LICENSE). The vendored code in `irona/happy/` remains under the licence of the kicad-happy project.
