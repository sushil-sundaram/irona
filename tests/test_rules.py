import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ProjectTestCase
from tests.test_board import _board, _part

from irona import rules
from irona.drc import DRCEngine
from irona.layout import place, search
from irona.route.commands import isolate
from irona.rules import kicad_files


def _project_with(packs_toml: str = "", extra_packs: dict = None) -> Path:
    d = Path(tempfile.mkdtemp(prefix="irona_rules_"))
    (d / "rules" / "packs").mkdir(parents=True)
    if packs_toml:
        (d / "rules" / "project.toml").write_text(packs_toml)
    for name, text in (extra_packs or {}).items():
        (d / "rules" / "packs" / f"{name}.toml").write_text(text)
    return d


TIGHT_FAB = '''id = "tight-fab"
version = "1"
kind = "fab"
source = "test"
read = 2026-12-09
[values.min_clearance_outer_mm]
rule = "min"
value = 0.25
[values.max_copper_layers]
rule = "max"
value = 4
[values.copper_oz]
rule = "set"
value = [1]
'''


class TestPacks(unittest.TestCase):
    def test_builtin_packs_load_with_provenance(self):
        for pack_id in rules.DEFAULT_PACKS:
            p = rules.load_pack(pack_id)
            self.assertTrue(p["source"] and p["read"], pack_id)
            self.assertIn(p["kind"], rules.KINDS)

    def test_ipc_pack_is_marked_unverified(self):
        self.assertIs(rules.load_pack("ipc2221-class2")["verified"], False)

    def test_merge_min_max_set(self):
        d = _project_with('packs = ["pcbpower-india-standard", "tight-fab"]\n', {"tight-fab": TIGHT_FAB})
        rs = rules.load(d)
        self.assertEqual(rs.get("min_clearance_outer_mm"), 0.25)   # min: larger wins
        self.assertEqual(rs.origin["min_clearance_outer_mm"], ["tight-fab"])
        self.assertEqual(rs.get("max_copper_layers"), 4)           # max: smaller wins
        self.assertEqual(rs.get("copper_oz"), [1])                 # set: intersection
        self.assertEqual(rs.get("min_via_drill_mm"), 0.20)         # only one pack sets it

    def test_copper_weight_and_layer_count_pick_values(self):
        d = _project_with('packs = ["pcbpower-india-standard"]\ncopper_oz = 0.5\n')
        self.assertEqual(rules.load(d).get("min_clearance_outer_mm"), 0.09)
        self.assertEqual(rules.load(d).get("min_clearance_inner_mm"), 0.125)
        self.assertEqual(rules.load(d, layers=8).get("min_hole_clearance_mm"), 0.25)
        with self.assertRaises(rules.PackError):
            rules.load(_project_with('packs = ["pcbpower-india-standard"]\ncopper_oz = 3\n'))

    def test_unknown_pack(self):
        with self.assertRaises(rules.PackError):
            rules.load(_project_with('packs = ["no-such-pack"]\n'))

    def test_ipc_spacing_by_voltage(self):
        rs = rules.load()
        self.assertEqual(rs.ipc_spacing(12, "B4"), 0.05)
        self.assertEqual(rs.ipc_spacing(48, "B4"), 0.13)
        self.assertEqual(rs.ipc_spacing(120, "B4"), 0.4)
        self.assertAlmostEqual(rs.ipc_spacing(600, "B4"), 0.8 + 100 * 0.00305)
        self.assertEqual(rs.clearance(True, 12), 0.15)   # fab minimum is larger at low voltage
        self.assertEqual(rs.clearance(True, 120), 0.4)   # IPC is larger at 120 V

    def test_voltage_between_opposite_rails(self):
        d = _project_with('[net_voltage]\n"+15V" = 15\n"-15V" = -15\n"HV*" = 400\n')
        rs = rules.load(d)
        self.assertEqual(rs.voltage_between("+15V", "-15V"), 30)
        self.assertEqual(rs.voltage_between("HV_BUS", "GND"), 400)
        self.assertEqual(rs.voltage_between("SIG", "GND"), 0)

    def test_emission_limits_come_from_emc_formulas(self):
        emc = rules._emc_formulas()
        rs = rules.load()
        self.assertEqual(rs.emission_standard(), "cispr-class-b")
        table = [(r["f_min_mhz"], r["f_max_mhz"], r["limit_dbuv_m"], r["distance_m"]) for r in rs.emission_table()]
        self.assertEqual(table, [tuple(x) for x in emc.STANDARDS["cispr-class-b"]])
        self.assertEqual(rs.emission_limit(100e6), 30.0)
        self.assertAlmostEqual(rs.emission_limit(100e6, distance_m=3), 30.0 + 20 * 0.5228787, places=3)
        self.assertIsNone(rs.emission_limit(7e9))  # past the last band


class TestKiCadFiles(unittest.TestCase):
    def setUp(self):
        self.dir = _project_with('[net_voltage]\n"A" = 120\n')
        shutil.copy(_board(_part("R1", 10, 10)), self.dir / "demo.kicad_pcb")
        self.pro = self.dir / "demo.kicad_pro"
        self.pro.write_text(json.dumps({
            "board": {"design_settings": {"rules": {"min_clearance": 0.0, "min_hole_to_hole": 0.3}}},
            "net_settings": {"classes": [{"name": "Default", "clearance": 0.1, "track_width": 0.2,
                                          "via_diameter": 0.6, "via_drill": 0.3}],
                             "netclass_patterns": []}}))

    def test_dru_has_layer_and_voltage_rules(self):
        text = kicad_files.render_dru(rules.load(self.dir))
        self.assertIn('(rule "irona: copper clearance, outer"', text)
        self.assertIn("(constraint clearance (min 0.15mm))", text)
        self.assertIn("A.NetName == 'A' || B.NetName == 'A'", text)
        self.assertIn("(constraint clearance (min 0.4mm))", text)
        self.assertNotIn(", inner", text)  # two-layer board

    def test_build_tightens_but_never_loosens(self):
        rs = rules.load(self.dir)
        info = kicad_files.build(self.dir, rs)
        data = json.loads(self.pro.read_text())
        r = data["board"]["design_settings"]["rules"]
        self.assertEqual(r["min_clearance"], 0.15)          # raised from 0
        self.assertEqual(r["min_hole_to_hole"], 0.3)        # stricter than the pack's 0.15: kept
        cls = data["net_settings"]["classes"][0]
        self.assertEqual((cls["clearance"], cls["track_width"]), (0.15, 0.2))
        self.assertTrue((self.dir / "demo.kicad_pro.bak").exists())
        self.assertTrue(Path(info["dru"]).exists())

    def test_check_finds_missing_then_stale_rules(self):
        codes = lambda: {f["code"] for f in kicad_files.check(self.dir, rules.load(self.dir))}  # noqa: E731
        self.assertIn("RULES_NOT_BUILT", codes())
        self.assertIn("PROJECT_LOOSER_THAN_PACK", codes())
        kicad_files.build(self.dir, rules.load(self.dir))
        self.assertFalse(codes() & {"RULES_NOT_BUILT", "RULES_STALE", "PROJECT_LOOSER_THAN_PACK"})
        (self.dir / "rules" / "project.toml").write_text('[net_voltage]\n"A" = 400\n')
        self.assertIn("RULES_STALE", codes())


class TestDRCUsesPacks(unittest.TestCase):
    def _two_nets(self, gap_mm: float) -> Path:
        # Two parallel tracks on nets A and B, `gap_mm` apart edge to edge (0.2 mm wide).
        y2 = 5 + 0.2 + gap_mm
        body = (f'\t(segment (start 2 5) (end 20 5) (width 0.2) (layer "F.Cu") (net "A"))\n'
                f'\t(segment (start 2 {y2}) (end 20 {y2}) (width 0.2) (layer "F.Cu") (net "B"))\n')
        return _board(body)

    def test_net_voltage_raises_clearance(self):
        board = self._two_nets(0.3)
        self.assertEqual(DRCEngine(board).run_drc()["error_count"], 0)
        (board.parent / "rules").mkdir()
        (board.parent / "rules" / "project.toml").write_text('[net_voltage]\n"A" = 120\n')
        r = DRCEngine(board).run_drc()
        self.assertEqual([v["rule"] for v in r["violations"]], ["TRACK_TO_TRACK_CLEARANCE"])
        self.assertIn("0.40mm", r["violations"][0]["description"])

    def test_a_rules_file_replaces_the_default_class_clearance(self):
        # 0.199 mm: under the Default class's 0.2, over the rules file's 0.15. KiCad passes it.
        board = self._two_nets(0.199)
        pro = board.parent / "b.kicad_pro"
        pro.write_text(json.dumps({"net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]}}))
        self.assertEqual(DRCEngine(board).run_drc()["error_count"], 1)  # no rules file: the class holds
        kicad_files.build(board.parent, rules.load(board.parent))
        self.assertEqual(DRCEngine(board).run_drc()["error_count"], 0)

    def test_a_wider_class_still_holds_beside_a_rules_file(self):
        board = self._two_nets(0.3)
        (board.parent / "b.kicad_pro").write_text(json.dumps({"net_settings": {
            "classes": [{"name": "Default", "clearance": 0.2}, {"name": "Mains", "clearance": 4.0}],
            "netclass_assignments": {"B": ["Mains"]}}}))
        kicad_files.build(board.parent, rules.load(board.parent))
        dru = (board.parent / "b.kicad_dru").read_text()
        self.assertIn("A.hasNetclass('Mains') || B.hasNetclass('Mains')", dru)
        self.assertIn("(constraint clearance (min 4mm))", dru)
        self.assertEqual(DRCEngine(board).run_drc()["error_count"], 1)

    def test_a_thermal_spoke_that_reaches_only_a_pads_side_connects_it(self):
        def pad(ref, x):
            return (f'\t(footprint "R" (layer "F.Cu") (at {x} 5) (property "Reference" "{ref}")\n'
                    f'\t\t(pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net "GND")))\n')

        # a zone outline of two thin spokes' worth of copper: it enters each pad's side, covering no corner or centre
        points = "".join(f"(xy {x} {y})" for x, y in ((5.8, 4.9), (14.2, 4.9), (14.2, 5.1), (5.8, 5.1)))
        zone = (f'\t(zone (net "GND") (layer "F.Cu") (polygon (pts {points}))\n'
                f'\t\t(filled_polygon (layer "F.Cu") (pts {points})))\n')
        board = _board(pad("R1", 5) + pad("R2", 15) + zone)
        self.assertEqual(DRCEngine(board).unconnected(), {})

    def test_override_is_reported(self):
        r = DRCEngine(self._two_nets(0.3), min_clearance_mm=0.5).run_drc()
        self.assertEqual(r["overrides"], {"min_clearance_mm": 0.5})
        self.assertEqual(r["error_count"], 1)

    def test_stricter_net_class_wins(self):
        board = self._two_nets(0.3)
        (board.parent / "b.kicad_pro").write_text(json.dumps({"net_settings": {
            "classes": [{"name": "Default", "clearance": 0.15}, {"name": "Wide", "clearance": 0.5}],
            "netclass_patterns": [{"netclass": "Wide", "pattern": "B"}]}}))
        self.assertEqual(DRCEngine(board).run_drc()["error_count"], 1)


@unittest.skipUnless(__import__("irona.docs", fromlist=["find_kicad_cli"]).find_kicad_cli(), "kicad-cli not installed")
class TestKiCadAppliesInnerRules(unittest.TestCase):
    def _drc(self, items: str, board_minimums: dict = None) -> list:
        """KiCad DRC findings for copper `items` on an empty 4-layer board with the generated rules."""
        from irona import kicad_cli
        d = _project_with()
        self.addCleanup(shutil.rmtree, d, True)
        (d / "b.kicad_pcb").write_text(
            '(kicad_pcb (version 20241229) (generator "pcbnew") (generator_version "9.0")'
            ' (layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal)'
            ' (25 "Edge.Cuts" user)) (net 0 "") (net 1 "A")'
            ' (gr_rect (start 0 0) (end 30 20) (stroke (width 0.05) (type default)) (fill no) (layer "Edge.Cuts"))'
            + items + ")")
        (d / "b.kicad_pro").write_text(json.dumps({"board": {"design_settings": {"rules": board_minimums or {}}}}))
        (d / "b.kicad_dru").write_text(kicad_files.render_dru(rules.load(d, layers=4)))
        return kicad_cli.drc(d / "b.kicad_pcb")[0]

    def test_kicad_and_irona_agree_on_class_clearances(self):
        from irona import kicad_cli
        d = _project_with()
        self.addCleanup(shutil.rmtree, d, True)
        tracks = "".join(f'(segment (start 5 {y}) (end 25 {y}) (width 0.2) (layer "F.Cu") (net {n}))'
                         for n, y in ((1, 5), (2, 5.399), (3, 10), (4, 11)))  # gaps of 0.199 and 0.8 mm
        (d / "b.kicad_pcb").write_text(
            '(kicad_pcb (version 20241229) (generator "pcbnew") (generator_version "9.0")'
            ' (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'
            ' (net 0 "") (net 1 "A") (net 2 "B") (net 3 "L") (net 4 "N")'
            ' (gr_rect (start 0 0) (end 30 20) (stroke (width 0.05) (type default)) (fill no) (layer "Edge.Cuts"))'
            + tracks + ")")
        (d / "b.kicad_pro").write_text(json.dumps({"net_settings": {
            "classes": [{"name": "Default", "clearance": 0.2}, {"name": "Mains", "clearance": 4.0}],
            "netclass_patterns": [{"netclass": "Mains", "pattern": "L"}]}}))
        kicad_files.build(d, rules.load(d))
        theirs = [f["ref"] for f in kicad_cli.drc(d / "b.kicad_pcb")[0] if f["code"] == "KICAD_CLEARANCE"]
        ours = [v["item"] for v in DRCEngine(d / "b.kicad_pcb").run_drc()["violations"] if "CLEARANCE" in v["rule"]]
        self.assertEqual(len(theirs), 1, theirs)
        self.assertIn("[L]", theirs[0])
        self.assertEqual(ours, ["L/N"])

    def test_inner_edge_clearance_only_applies_to_inner_copper(self):
        # one track per layer, 0.22 mm from the board edge: enough on outer layers (0.20), not on inner (0.25)
        tracks = "".join(f'(segment (start 5 {y}) (end 25 {y}) (width 0.2) (layer "{layer}") (net 1))'
                         for layer, y in (("F.Cu", 0.32), ("B.Cu", 19.68), ("In1.Cu", 0.32)))
        edge = [f["ref"] for f in self._drc(tracks) if "EDGE" in f["code"]]
        self.assertEqual(len(edge), 1, edge)
        self.assertIn("In1.Cu", edge[0])

    def test_inner_via_sizes_apply_to_through_vias(self):
        # 0.42 mm via, 0.11 mm ring: enough for outer layers (0.40, 0.10), not for inner (0.45, 0.125)
        via = '(via (at 10 10) (size 0.42) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1))'
        findings = self._drc(via, {"min_via_diameter": 0.4, "min_via_annular_width": 0.1,
                                   "min_through_hole_diameter": 0.2})
        messages = " | ".join(f["message"] for f in findings)
        for limit in ("0.4500 mm", "0.1250 mm"):
            self.assertIn(limit, messages)


class TestRulesCommand(ProjectTestCase):
    def _run(self, *argv):
        from irona.cli import main
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(list(argv))
        return code, [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]

    def test_build_then_check(self):
        code, findings = self._run("rules", "check", str(self.project_dir))
        self.assertEqual(code, 0)
        self.assertIn("RULES_NOT_BUILT", {f["code"] for f in findings})
        code, findings = self._run("rules", "build", str(self.project_dir))
        self.assertEqual(code, 0)
        self.assertTrue(any(f["code"] == "RULES_WRITTEN" for f in findings))
        self.assertTrue(list(self.project_dir.glob("*.kicad_dru")))
        code, findings = self._run("rules", "check", str(self.project_dir))
        self.assertNotIn("RULES_NOT_BUILT", {f["code"] for f in findings})


@unittest.skipUnless(__import__("irona.docs", fromlist=["find_kicad_cli"]).find_kicad_cli(), "kicad-cli not installed")
class TestKiCadDRC(ProjectTestCase):
    def test_kicad_drc_findings(self):
        from irona import kicad_cli
        findings, data = kicad_cli.drc(self.pcb)
        self.assertEqual(data["unconnected_items"], 0)
        self.assertFalse([f for f in findings if f["code"] == "KICAD_CLEARANCE"])
        for f in findings:
            self.assertTrue(f["code"].startswith("KICAD_"))


if __name__ == "__main__":
    unittest.main()


ISOLATION = '[[isolation]]\nbetween = [["AC_*"], ["+5V", "GND"]]\nmm = 8.0\n'


class TestIsolation(unittest.TestCase):
    def setUp(self):
        self.project = _project_with(ISOLATION)
        self.addCleanup(shutil.rmtree, self.project)
        self.rules = rules.load(self.project)

    def test_the_two_sides_are_kept_apart_and_nothing_else_is(self):
        self.assertEqual(self.rules.isolation_mm("AC_L", "GND"), 8.0)
        self.assertEqual(self.rules.isolation_mm("GND", "AC_N"), 8.0)
        self.assertEqual(self.rules.isolation_mm("AC_L", "AC_N"), 0.0)
        self.assertEqual(self.rules.clearance_between("+5V", "AC_L", True), 8.0)

    def test_the_rules_file_says_so_last(self):
        text = kicad_files.render_dru(self.rules)
        rule = text[text.rindex("(rule "):]
        self.assertIn("isolation 8 mm", rule)
        self.assertIn("A.NetName == 'AC_*'", rule)
        self.assertIn("(min 8mm)", rule)

    def test_a_distance_without_two_sides_is_refused(self):
        (self.project / "rules" / "project.toml").write_text('[[isolation]]\nbetween = [["AC_*"]]\nmm = 8\n')
        with self.assertRaises(rules.PackError):
            rules.load(self.project)

    def test_the_router_gets_classes_and_the_distance_between_them(self):
        dsn = ('(pcb x\n (network\n    (net AC_L (pins J1-1))\n    (class kicad_default AC_L GND +5V SIG "a-(1)"\n'
               '      (circuit (use_via V))\n      (rule (width 200) (clearance 200))\n    )\n  )\n (wiring)\n)')
        out = isolate(dsn, self.rules)
        self.assertIn('(class kicad_default SIG "a-(1)"', out)
        self.assertIn('"kicad_default~1" GND +5V', out)
        self.assertIn('"kicad_default~2" AC_L', out)
        self.assertIn('(class_class (classes "kicad_default~1" "kicad_default~2") (rule (clearance 8000)))', out)
        self.assertEqual(out.count("("), out.count(")"))
        self.assertEqual(isolate(dsn, rules.load(None)), dsn)

    def test_the_placer_keeps_the_pads_apart(self):
        def part(ref, net):
            return place.Item(ref, (-1.0, -1.0, 1.0, 1.0), {"1": (0.0, 0.0)}, {"1": net},
                              copper=((net, (-0.5, -0.5, 0.5, 0.5)),))

        items = [part("J1", "AC_L"), part("R1", "GND")]
        space = search.Space(items, (0.0, 0.0, 30.0, 20.0), [], [], {}, {}, {}, apart=place.Apart(self.rules.isolation()))
        down = {"J1": (5.0, 10.0, 0)}
        self.assertFalse(space.fits("R1", (13.0, 10.0, 0), down))
        self.assertTrue(space.fits("R1", (15.0, 10.0, 0), down))
