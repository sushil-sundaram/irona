import json
import tempfile
import unittest
from pathlib import Path

from irona.erc import ERCEngine
from irona.project import Project

LIB = """  (lib_symbols
    (symbol "T:MCU"
      (symbol "MCU_1_1"
        (pin power_in line (at 0 0 0) (length 2.54) (name "VDD") (number "1"))
        (pin input line (at 0 0 0) (length 2.54) (name "EN") (number "2"))
        (pin output line (at 0 0 0) (length 2.54) (name "TX") (number "3"))
      )
    )
    (symbol "T:BUF"
      (symbol "BUF_1_1"
        (pin input line (at 0 0 0) (length 2.54) (name "A") (number "1"))
      )
    )
  )
"""


def _symbol(lib_id: str, ref: str, fp: str = "T:FP") -> str:
    return f"""  (symbol (lib_id "{lib_id}") (at 0 0 0) (unit 1)
    (property "Reference" "{ref}" (at 0 0 0))
    (property "Value" "{lib_id}" (at 0 0 0))
    (property "Footprint" "{fp}" (at 0 0 0))
  )
"""


def _project(power_flags=(), extra_nets=None, root_name="main") -> Path:
    """Two-sheet design: U1 on the root sheet, U2 on a sub-sheet. Folder name differs from the root sheet."""
    d = Path(tempfile.mkdtemp(prefix="irona_erc_")) / "board_folder"
    d.mkdir()
    (d / f"{root_name}.kicad_pro").write_text("{}")
    (d / f"{root_name}.kicad_sch").write_text(
        "(kicad_sch (version 20250114)\n" + LIB + _symbol("T:MCU", "U1") +
        '  (sheet (at 0 0) (size 10 10)\n    (property "Sheetname" "io" (at 0 0 0))\n'
        '    (property "Sheetfile" "io.kicad_sch" (at 0 0 0))\n  )\n)\n')
    (d / "io.kicad_sch").write_text("(kicad_sch (version 20250114)\n" + LIB + _symbol("T:BUF", "U2") + ")\n")
    nets = {"+3V3": ["U1.1"], "EN": ["U1.2", "U2.1"], "unconnected-(U1-TX-Pad3)": ["U1.3"]}
    nets.update(extra_nets or {})
    (d / "circuit.json").write_text(json.dumps({
        "schema": 1, "components": [{"ref": "U1", "pins": {}}, {"ref": "U2", "pins": {}}],
        "nets": [{"name": n, "pins": p} for n, p in nets.items()], "power_flags": list(power_flags)}))
    return d


def _rules(report):
    return sorted(v["rule"] for v in report["violations"] + report["warnings"])


class TestERC(unittest.TestCase):
    def test_reads_symbols_from_every_sheet(self):
        d = _project()
        e = ERCEngine(Project(d).sch)
        self.assertEqual(sorted(s["ref"] for s in e.symbols), ["U1", "U2"])

    def test_inputs_with_no_driver_and_unflagged_power(self):
        r = ERCEngine(Project(_project()).sch).run_erc()
        self.assertEqual(r["status"], "FAIL")
        self.assertIn("INPUT_NOT_DRIVEN", _rules(r))
        self.assertIn("POWER_PIN_NOT_DRIVEN", _rules(r))
        self.assertIn("SINGLE_PIN_NET", _rules(r))  # +3V3 has one pin
        self.assertNotIn("unconnected-(U1-TX-Pad3)", [v["item"] for v in r["violations"]])

    def test_power_flags_mark_nets_as_driven(self):
        r = ERCEngine(Project(_project(power_flags=["+3V3", "EN"])).sch).run_erc()
        self.assertNotIn("INPUT_NOT_DRIVEN", _rules(r))
        self.assertNotIn("POWER_PIN_NOT_DRIVEN", _rules(r))

    def test_output_drives_input(self):
        nets = {"EN": ["U1.2", "U2.1", "U1.3"]}
        r = ERCEngine(Project(_project(extra_nets=nets)).sch).run_erc()
        self.assertNotIn("INPUT_NOT_DRIVEN", _rules(r))


class TestProjectLookup(unittest.TestCase):
    def test_root_sheet_named_after_kicad_pro(self):
        d = _project(root_name="main")
        (d / "aaa_scratch.kicad_sch").write_text("(kicad_sch)")  # sorts first; must not be picked
        pr = Project(d)
        self.assertEqual(pr.sch.name, "main.kicad_sch")
        self.assertEqual(pr.circuit.name, "circuit.json")

    def test_legacy_netlist_is_still_read(self):
        d = _project(power_flags=["+3V3", "EN"])
        (d / "circuit.json").unlink()
        (d / "main_netlist.json").write_text(json.dumps({
            "nets": {"+3V3": [{"ref": "U1", "pin": "1"}], "EN": [{"ref": "U1", "pin": "2"}, {"ref": "U2", "pin": "1"}]},
            "power_flags": ["+3V3", "EN"]}))
        pr = Project(d)
        self.assertEqual(pr.circuit.name, "main_netlist.json")
        r = ERCEngine(pr.sch).run_erc()
        self.assertNotIn("POWER_PIN_NOT_DRIVEN", _rules(r))


if __name__ == "__main__":
    unittest.main()
