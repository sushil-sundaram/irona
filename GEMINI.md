# Irona for KiCad — project notes

Irona is one KiCad plugin plus a CLI. From a circuit model (`circuit.toml`) it writes the schematic, makes and places the
board, routes it, checks, simulates, reviews and documents it; a person approves each change. It has no LLM component of
its own: the MCP server (`irona/mcp_server.py`, tools in `irona/mcp_tools.py`) lets an MCP client ask about a design.
The plan and its status are in `docs/IRONA_NEXT.md`.

- Core library: `irona/` (standard library only, Python 3.11+). Design limits come from TOML rule packs in `irona/rules/packs/`, chosen per project in `rules/project.toml`; `irona rules build` writes the `.kicad_dru`. Do not hard-code clearances. Parts and nets come from `circuit.json` (`irona circuit export`), not `_netlist.json`. The plugin is `plugins/irona_plugin/`.
- Boards are read once by `irona/board.py` (S-expression parser); DRC, simulator and SI/PI review share it.
- The plugin is a thin `__init__.py` (finds `irona/`, registers via `irona.kicad_ui.register_plugin`) and a `dialog.py`
  built on `irona.kicad_ui.IronaDialog` (Dracula palette from `irona/theme.py`).
- Output goes to `<project>/irona-out/`; simulator inputs persist in `<project>/irona-sim.json`.
- Never fabricate results: when an input or tool (e.g. kicad-cli) is missing, report the item as skipped.
- `irona/happy/` is vendored kicad-happy; avoid editing it, wrap it in `irona/circuit_review.py`.
- Tests: `python3 -m unittest discover -s tests -t .` (they copy `projects/*` into a temp dir).
- Dialogs can be exercised in KiCad's own Python: `flatpak run --command=python3 org.kicad.KiCad …`
  (stub `pcbnew.ActionPlugin.register`, which needs a running KiCad).

See README.md for usage.
