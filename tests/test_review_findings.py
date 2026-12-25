"""The design review's findings on small circuits: what must be reported, and what must not."""

import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from irona.circuit_review import CircuitReviewer
from irona.docs import find_kicad_cli
from irona.schgen.build import build
from irona import stage
from irona.suppress import Suppressions


def pins(*spec):
    return "[" + ", ".join(f'{{number = "{n}", name = "{name}", type = "{kind}"}}' for n, name, kind in spec) + "]"


class ReviewCase(unittest.TestCase):
    def analyse(self, model: str):
        if not find_kicad_cli():
            self.skipTest("kicad-cli is not available")
        project = Path(tempfile.mkdtemp(prefix="irona_review_"))
        self.addCleanup(shutil.rmtree, project, True)
        (project / "circuit.toml").write_text("schema = 1\n" + model)
        findings, data = build(project)
        self.assertTrue(data.get("written"), findings)
        got = CircuitReviewer().analyze_schematic(next(project.glob("*.kicad_sch")), project / "a.json")
        return project, got


def part(ref, symbol, value, nets):
    table = ", ".join(f'"{k}" = "{v}"' for k, v in nets.items())
    return f'[[part]]\nref = "{ref}"\nsymbol = "{symbol}"\nvalue = "{value}"\npins = {{ {table} }}\n'


def shifter(buffer_value, on_net="input"):
    """A 3.3 V microcontroller and a 5 V buffer; `on_net` is the buffer pin that meets the microcontroller."""
    a, y = ("DATA", "DATA_5V") if on_net == "input" else ("DATA_5V", "DATA")
    return f'''power = ["+5V", "+3V3", "GND"]
[symbol.MCU]
pins = {pins(("1", "VDD", "power_in"), ("2", "GND", "power_in"), ("3", "IO", "bidirectional" if on_net == "input" else "input"))}
[symbol.BUF]
pins = {pins(("1", "VCC", "power_in"), ("2", "GND", "power_in"), ("3", "A", "input"), ("4", "Y", "output"))}
''' + part("U1", "MCU", "ESP32-S3", {"1": "+3V3", "2": "GND", "3": "DATA"}) \
        + part("U3", "BUF", buffer_value, {"1": "+5V", "2": "GND", "3": a, "4": y}) \
        + part("R1", "Device:R", "330", {"1": "DATA_5V", "2": "GND"}) \
        + part("C1", "Device:C", "100n", {"1": "+5V", "2": "GND"}) \
        + part("C2", "Device:C", "100n", {"1": "+3V3", "2": "GND"})


def vm001(got):
    return [(f["severity"], f["summary"]) for f in got["findings"] if f.get("rule_id") == "VM-001"]


class TestLevelShifting(ReviewCase):
    def test_a_ttl_input_buffer_is_a_level_shifter(self):
        _, got = self.analyse(shifter("SN74AHCT1G125"))
        self.assertEqual(vm001(got), [])

    def test_a_plain_5v_input_is_only_a_logic_level_warning(self):
        _, got = self.analyse(shifter("SN74AHC1G125"))
        self.assertEqual([s for s, _ in vm001(got)], ["warning"])

    def test_a_5v_output_into_a_3v3_input_is_still_an_error(self):
        _, got = self.analyse(shifter("SN74AHCT1G125", on_net="output"))
        self.assertEqual([s for s, _ in vm001(got)], ["error"])


BOOST = f'''power = ["VBUS_SW", "GND"]
[symbol.BOOST]
pins = {pins(("1", "SW", "power_out"), ("2", "GND", "power_in"), ("3", "FB", "input"), ("4", "EN", "input"), ("5", "IN", "power_in"))}
''' + part("U1", "BOOST", "MT3608", {"1": "SW", "2": "GND", "3": "FB", "4": "VBUS_SW", "5": "VBUS_SW"}) \
    + part("L1", "Device:L", "22uH", {"1": "VBUS_SW", "2": "SW"}) \
    + part("D3", "Device:D_Schottky", "SS34", {"1": "VBOOST", "2": "SW"}) \
    + part("R1", "Device:R", "110k", {"1": "VBOOST", "2": "FB"}) + part("R2", "Device:R", "10k", {"1": "FB", "2": "GND"}) \
    + part("C1", "Device:C", "22u", {"1": "VBUS_SW", "2": "GND"}) + part("C2", "Device:C", "22u", {"1": "VBOOST", "2": "GND"})


class TestBoost(ReviewCase):
    def test_a_boost_with_enable_tied_to_its_input_is_not_a_circular_dependency(self):
        _, got = self.analyse(BOOST)
        self.assertEqual([f["summary"] for f in got["findings"] if "Circular" in f.get("summary", "")], [])
        regulator = next(f for f in got["findings"] if f.get("ref") == "U1" and f.get("topology"))
        self.assertEqual(regulator["output_rail"].strip("/"), "VBOOST")


if __name__ == "__main__":
    unittest.main()


class TestSuppressions(unittest.TestCase):
    """.kicad-happy.json: a finding is set aside only with a reason, and is still shown."""

    ENTRIES = [{"rule_id": "VM-001", "nets": ["LED_DATA"], "reason": "shifted by U3"},
               {"rule_id": "GP-002", "components": ["U9"], "reason": "gone"},
               {"rule_id": "PS-001"}]

    def setUp(self):
        project = Path(tempfile.mkdtemp(prefix="irona_supp_"))
        self.addCleanup(shutil.rmtree, project, True)
        (project / ".kicad-happy.json").write_text(json.dumps({"suppressions": self.ENTRIES}))
        self.supp = Suppressions(project)

    def test_only_the_named_net_is_set_aside_and_the_reason_is_kept(self):
        findings = [{"rule_id": "VM-001", "nets": ["/LED_DATA"]}, {"rule_id": "VM-001", "nets": ["/OTHER"]}]
        self.supp.apply(findings)
        self.assertEqual([(f["suppressed"], f["suppression_reason"]) for f in findings],
                         [(True, "shifted by U3"), (False, "")])

    def test_an_entry_without_a_reason_does_nothing_and_stale_ones_are_named(self):
        findings = [{"rule_id": "PS-001", "components": ["U1"]}, {"rule_id": "VM-001", "nets": ["LED_DATA"]}]
        self.supp.apply(findings)
        self.assertFalse(findings[0]["suppressed"])
        report = self.supp.report()
        self.assertEqual([e["rule_id"] for e in report["matches_nothing"]], ["GP-002"])
        self.assertEqual([e["rule_id"] for e in report["ignored_no_reason"]], ["PS-001"])

    def test_si_pi_lines_match_by_rule_and_by_the_name_in_the_line(self):
        cats = [{"rule_id": "SI-HOTLOOP", "findings": ["❌ U1 (switch node /SW) has no input capacitor.",
                                                       "❌ U2 (switch node /SW2) has no input capacitor."]}]
        supp = self.supp
        supp.entries = [{"rule_id": "SI-HOTLOOP", "components": ["U1"], "reason": "module"}]
        kept, aside = supp.split_lines(cats)
        self.assertEqual(len(kept), 1)
        self.assertEqual([(s["rule_id"], s["reason"]) for s in aside], [("SI-HOTLOOP", "module")])


class TestBoardStage(unittest.TestCase):
    def board(self, **over):
        fields = {"board_rect": (0, 0, 50, 50), "footprints": [], "tracks": []}
        return SimpleNamespace(**{**fields, **over})

    def test_stage_is_read_from_the_board(self):
        inside = [{"ref": "R1", "pads": [{"at": (10, 10)}]}]
        outside = [{"ref": "R1", "pads": [{"at": (90, 10)}]}]
        self.assertEqual(stage.detect(self.board()), "unplaced")
        self.assertEqual(stage.detect(self.board(footprints=outside)), "unplaced")
        self.assertEqual(stage.detect(self.board(footprints=inside)), "placed")
        self.assertEqual(stage.detect(self.board(footprints=inside, tracks=[{}])), "routed")

    def test_findings_that_need_a_later_stage_are_set_apart_and_come_back(self):
        found = [{"rule_id": "GP-002"}, {"rule_id": "DC-001"}, {"rule_id": "PS-001"}]
        self.assertEqual([f["rule_id"] for f in stage.ready(found, "unplaced")], ["PS-001"])
        self.assertEqual([f["rule_id"] for f in stage.ready(found, "placed")], ["DC-001", "PS-001"])
        self.assertEqual(stage.ready(found, "routed"), found)
        needs = {n["check"]: n["needs"] for n in stage.not_run("unplaced")}
        self.assertEqual((needs["GP"], needs["DC"]), ("routing", "placement"))
        self.assertEqual(stage.not_run("routed"), [])


class TestExtraPacks(unittest.TestCase):
    def test_the_added_packs_load_and_merge(self):
        from irona import rules

        packs = [rules.load_pack(i) for i in ("jlcpcb-standard", "ipc2221-class3", "cispr32-class-a")]
        merged = rules.RuleSet(packs, {"copper_oz": 1, "outer_column": "B4", "inner_column": "B1", "net_voltage": {}})
        self.assertEqual(merged.ipc_class, 3)
        self.assertEqual(merged.emission_standard(), "cispr-class-a")
        self.assertEqual(merged.get("min_track_width_outer_mm"), 0.10)
        self.assertEqual(merged.emission_limit(100e6, 10), 40.0)


class TestMoreLimits(unittest.TestCase):
    def rules(self, pack):
        from irona import rules

        return rules.RuleSet([rules.load_pack(pack)], {"copper_oz": 1, "net_voltage": {}})

    def test_radiated_limits_above_1_ghz_are_at_3_m(self):
        b = self.rules("cispr32-class-b")
        self.assertEqual((b.emission_limit(2e9, 3), b.emission_limit(4e9, 3)), (50.0, 54.0))
        self.assertEqual(self.rules("cispr32-class-a").emission_limit(2e9, 3), 56.0)

    def test_mains_conducted_limits_slope_with_the_log_of_frequency(self):
        b = self.rules("cispr32-class-b")
        self.assertEqual(b.conducted_limit(150e3), (66.0, 56.0))
        self.assertAlmostEqual(b.conducted_limit(math.sqrt(150e3 * 500e3))[0], 61.0)
        self.assertEqual(b.conducted_limit(10e6), (60.0, 50.0))
        self.assertEqual(self.rules("cispr32-class-a").conducted_limit(1e6), (73.0, 60.0))
        self.assertIsNone(b.conducted_limit(50e6))
