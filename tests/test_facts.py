"""Stored datasheet facts: only sourced ones are used, and no facts is "unknown", never a pass."""

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from irona import facts
from irona.cli import main

PART = '''mpn = "DRV5032FB"
aliases = ["DRV5032FBDBZR"]
source = "drv5032.pdf"
revision = "G"

[[pin]]
number = "1"
name = "VCC"
type = "power_in"
page = 3

[[pin]]
number = "2"
name = "OUT"
type = "output"
page = 3

[[fact]]
field = "operate_point"
max = 4.8
unit = "mT"
conditions = "VCC 1.65 to 5.5 V"
page = 6

[[fact]]
field = "release_point"
min = 0.5
unit = "mT"
'''


class Facts(unittest.TestCase):
    def setUp(self):
        self.project = Path(tempfile.mkdtemp(prefix="irona_facts_"))
        self.addCleanup(shutil.rmtree, self.project, True)
        (self.project / "facts").mkdir()
        (self.project / "facts" / "drv5032.toml").write_text(PART)

    def test_get_gives_the_value_with_its_source_and_page(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["facts", "get", "drv5032fbdbzr", "operate_point", "--project", str(self.project)])
        data = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        fact = data["facts"]["operate_point"]
        self.assertEqual((fact["max"], fact["unit"], fact["source"], fact["revision"], fact["page"]),
                         (4.8, "mT", "drv5032.pdf", "G", 6))

    def test_a_fact_without_a_page_is_not_used(self):
        part = facts.get("DRV5032FB", self.project)
        self.assertNotIn("release_point", part["facts"])
        self.assertEqual(part["ignored"], ["release_point: no page"])

    def test_an_unknown_part_or_field_is_unknown(self):
        self.assertEqual(facts.get("LM358", self.project)["status"], "unknown")
        self.assertEqual(facts.get("DRV5032FB", self.project, "release_point")["status"], "unknown")

    def test_symbol_pins_are_compared_with_the_stored_table(self):
        parts = [{"ref": "U1", "mpn": "DRV5032FB", "pins": {"1": ("VCC", "power_in"), "2": ("GND", "passive"),
                                                           "4": ("X", "passive")}},
                 {"ref": "U2", "mpn": "LM358", "pins": {"1": ("OUT", "output")}}]
        found = facts.compare(parts, self.project)
        by_code = {f["code"]: f for f in found}
        self.assertIn("pin 2 is GND here and OUT in the datasheet", by_code["PIN_NAME_MISMATCH"]["message"])
        self.assertIn("4", by_code["PIN_NOT_IN_DATASHEET"]["message"])
        self.assertEqual(by_code["FACTS_UNKNOWN"]["ref"], "U2")
        self.assertNotIn("PINS_MATCH", by_code)


if __name__ == "__main__":
    unittest.main()


BUF = '''mpn = "BUF1"
source = "buf.pdf"
revision = "1"
[[pin]]
number = "1"
name = "VCC"
type = "power_in"
page = 2
[[pin]]
number = "5"
name = "EN"
page = 2
[[fact]]
field = "supply_voltage"
min = 1.65
max = 3.6
unit = "V"
page = 4
[[fact]]
field = "supply_abs_max"
max = 4.6
unit = "V"
page = 3
[[fact]]
field = "en_v_ih"
max = 1.2
unit = "V"
page = 4
'''


class FactsInReview(unittest.TestCase):
    def setUp(self):
        self.project = Path(tempfile.mkdtemp(prefix="irona_facts_"))
        self.addCleanup(shutil.rmtree, self.project, True)
        (self.project / "facts").mkdir()
        (self.project / "facts" / "buf.toml").write_text(BUF)

    def schematic(self, rail):
        return {"components": [{"reference": "U1", "mpn": "", "value": "BUF1", "type": "ic"}],
                "nets": {rail: {"pins": [{"component": "U1", "pin_number": "1", "pin_type": "power_in"}]}}}

    def test_a_supply_outside_the_datasheet_is_found_with_its_page(self):
        (above,) = facts.supply_findings(self.schematic("+5V"), self.project)
        self.assertEqual((above["rule_id"], above["severity"]), ("DS-SUPPLY", "error"))
        self.assertIn("buf.pdf rev 1, page 3", above["summary"])
        (outside,) = facts.supply_findings(self.schematic("+1V2"), self.project)
        self.assertEqual(outside["severity"], "warning")
        self.assertEqual(facts.supply_findings(self.schematic("+3V3"), self.project), [])

    def test_the_analyzers_get_the_regulator_pins_and_threshold(self):
        sys.path.insert(0, str(Path(facts.__file__).parent / "happy"))
        self.addCleanup(sys.path.pop, 0)
        from datasheet_features import get_regulator_features

        got = get_regulator_features("BUF1", project_dir=str(self.project))
        self.assertEqual((got["vin_pin"], got["en_pin"], got["en_v_ih_max"], got["has_pg"]), ("1", "5", 1.2, False))
        self.assertIsNone(get_regulator_features("UNKNOWN", project_dir=str(self.project)))
