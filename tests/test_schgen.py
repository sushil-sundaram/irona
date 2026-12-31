import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.helpers import REPO

from irona import circuit, sexpr
from irona.contract import MissingInput
from irona.docs import find_kicad_cli
from irona.schgen import build, model, place, route, symbols

FIXTURE = REPO / "tests" / "data" / "schgen" / "fixture.kicad_sym"

# A two-pin vertical part, a power pair and an IC, drawn as box symbols so no KiCad library is needed.
BASIC = '''
schema = 1
power = ["VIN", "GND"]
notes.main = "Vout = 0.596 * (1 + R1/R2)"

[symbol.REG]
pins = [
  {number="1", name="VIN", type="power_in", side="left"},
  {number="2", name="SW", type="output", side="right"},
  {number="3", name="FB", type="input", side="right"},
  {number="4", name="GND", type="power_in", side="bottom"},
  {number="5", name="EN", type="input", side="left"},
  {number="6", name="NC", type="no_connect", side="left"},
]
[symbol.TWO]
pins = [{number="1", side="top"}, {number="2", side="bottom"}]

[[part]]
ref = "U1"
symbol = "REG"
pins = {VIN="VIN", SW="SW", FB="FB", GND="GND", EN="VIN", NC="NC"}
[[part]]
ref = "L1"
symbol = "TWO"
pins = {1="SW", 2="VOUT"}
[[part]]
ref = "R1"
symbol = "TWO"
pins = {1="VOUT", 2="FB"}
[[part]]
ref = "R2"
symbol = "TWO"
pins = {1="FB", 2="GND"}
[[part]]
ref = "C1"
symbol = "TWO"
pins = {1="VIN", 2="GND"}
'''


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="irona_schgen_"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def write(self, text, name="circuit.toml"):
        p = self.dir / name
        p.write_text(text)
        return p


class TestModel(Tmp):
    def test_loads_with_defaults(self):
        m = model.load(self.write(BASIC))
        self.assertEqual(m.power, ["VIN", "GND"])
        self.assertEqual(m.parts[0].sheet, "main")
        self.assertEqual(m.symbols["TWO"][0].type, "passive")

    def test_all_problems_reported_together(self):
        bad = '''
schema = 2
power = ["UNUSED"]
[symbol.S]
pins = [{number="1", type="wrong", side="up"}, {number="1"}]
[[part]]
ref = "C_BOOT"
symbol = "S"
pins = {1='A"B'}
[[part]]
ref = "R1"
symbol = "NOCOLON"
colour = "red"
pins = {1="N"}
[[part]]
ref = "R1"
symbol = "S"
pins = {1="N"}
'''
        with self.assertRaises(model.ModelError) as cm:
            model.load(self.write(bad))
        text = "\n".join(cm.exception.problems)
        for word in ("schema", "UNUSED", "wrong", "up", "repeated", "C_BOOT", "NOCOLON", "colour", "duplicate", 'A"B'):
            self.assertIn(word, text)


class TestMechanical(Tmp):
    def test_a_mounting_hole_needs_no_pins(self):
        path = self.dir / "circuit.toml"
        path.write_text('schema = 1\n[[part]]\nref = "H1"\nsymbol = "Mechanical:MountingHole"\n'
                        'footprint = "MountingHole:MountingHole_3.2mm_M3"\n')
        self.assertEqual(model.load(path).parts[0].pins, {})
        data = {"components": [{"ref": "H1", "pins": {}, "footprint": "MountingHole:MountingHole_3.2mm_M3"}],
                "nets": []}
        self.assertEqual(circuit.check(data), [])


class TestSymbols(Tmp):
    def setUp(self):
        super().setUp()
        shutil.copy(FIXTURE, self.dir / "fix.kicad_sym")
        self.write('(sym_lib_table (lib (name "fix")(type "KiCad")(uri "${KIPRJMOD}/fix.kicad_sym")))', "sym-lib-table")

    def test_extends_is_flattened_and_y_flipped(self):
        s = symbols.load("fix:CHILD", self.dir)
        self.assertEqual(s.footprint, "Lib:Base")
        self.assertEqual({p.number: (p.at, p.side) for p in s.pins}["1"], ((-6, -2), "left"))
        self.assertEqual({p.number: (p.at, p.side) for p in s.pins}["3"], ((0, 6), "bottom"))
        names = [symbols.text(n[1]) for n in sexpr.children(s.sexpr, "symbol")]
        self.assertEqual(sorted(names), ["CHILD_0_1", "CHILD_1_1"])
        self.assertIsNone(sexpr.child(s.sexpr, "extends"))

    def test_resolve(self):
        s = symbols.load("fix:BASE", self.dir)
        self.assertEqual(symbols.resolve(s, {"IN": "A", "2": "B", "GND": "GND"}),
                         {"1": "A", "2": "B", "3": "GND", "4": "GND"})
        for pins, word in (({"IN": "A", "OUT": "B"}, "not listed"),
                           ({"IN": "A", "OUT": "B", "GND": "G", "X": "Y"}, "no pin"),
                           ({"IN": "A", "1": "C", "OUT": "B", "GND": "G"}, "two nets"),
                           ({"IN": "A", "OUT": "B", "3": "G", "4": "H"}, "stacked")):
            with self.assertRaises(symbols.SymbolError) as cm:
                symbols.resolve(s, pins)
            self.assertIn(word, str(cm.exception))

    def test_multi_unit_is_an_error(self):
        with self.assertRaises(symbols.SymbolError):
            symbols.load("fix:DUAL", self.dir)

    def test_missing_symbol_lists_close_names(self):
        with self.assertRaises(symbols.SymbolMissing) as cm:
            symbols.load("fix:CHILDS", self.dir)
        self.assertIn("CHILD", cm.exception.close)
        with self.assertRaises(MissingInput):
            symbols.load("nosuchlibrary:X", self.dir)

    def test_box_symbol_pins_load_back(self):
        defs = [model.PinDef("1", "VIN", "power_in", "left"), model.PinDef("2", "SW", "output", "right"),
                model.PinDef("3", "T", "passive", "top"), model.PinDef("4", "G", "power_in", "bottom")]
        s = symbols.from_sexpr("irona_generated:P", symbols.box_symbol("P", defs))
        self.assertEqual([(p.number, p.name, p.type, p.side) for p in s.pins],
                         [("1", "VIN", "power_in", "left"), ("2", "SW", "output", "right"),
                          ("3", "T", "passive", "top"), ("4", "G", "power_in", "bottom")])
        self.assertEqual(len({p.at for p in s.pins}), 4)

    @unittest.skipUnless(find_kicad_cli(), "kicad-cli not found")
    def test_stock_derived_symbol(self):
        s = symbols.load("Regulator_Switching:TPS54202DDC", self.dir)
        self.assertEqual(len(s.pins), 6)


def basic_inputs(tmp):
    m = model.load(tmp.write(BASIC))
    syms = {p.ref: symbols.from_sexpr("irona_generated:" + p.symbol, symbols.box_symbol(p.symbol, m.symbols[p.symbol]))
            for p in m.parts}
    nets = {p.ref: symbols.resolve(syms[p.ref], p.pins) for p in m.parts}
    return m, syms, [place.PlacedInput(p.ref, syms[p.ref], nets[p.ref], p.group) for p in m.parts]


def assert_no_shorts(test, sheet, parts, routing):
    """Every non-NC pin is wired or labelled; no point of one net's copper is a connection point of another."""
    nets = {}
    for part in parts:
        for num, net in part.nets.items():
            at = place.pin_position(part.symbol, sheet.parts[part.ref], num)[0]
            if net != "NC":
                nets.setdefault(at, set()).add(net)
    pins = {at: next(iter(n)) for at, n in nets.items()}
    ends, along = {}, {}
    for a, b, net in routing.wires:
        test.assertTrue(a[0] == b[0] or a[1] == b[1], "wire is not orthogonal")
        steps = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
        for i in range(steps + 1):
            p = (a[0] + (b[0] - a[0]) * i // steps, a[1] + (b[1] - a[1]) * i // steps)
            (ends if i in (0, steps) else along).setdefault(p, []).append((net, "h" if a[1] == b[1] else "v"))
    for p, found in ends.items():
        others = {n for n, _ in found} | {n for n, _ in along.get(p, [])}
        if p in pins:
            others.add(pins[p])
        test.assertEqual(len(others), 1, f"nets {others} meet at {p}")
    for p, found in along.items():
        if p in pins:
            test.assertEqual({n for n, _ in found}, {pins[p]}, f"wire runs over a pin at {p}")
        if len({n for n, _ in found}) > 1:
            test.assertEqual(sorted(d for _, d in found), ["h", "v"], f"wires share a segment at {p}")
    labelled = {l.at for l in routing.labels}
    for p, net in pins.items():
        test.assertTrue(p in ends or p in along or p in labelled, f"pin at {p} ({net}) is unconnected")
    for l in routing.labels:
        if l.at in pins:
            test.assertEqual(pins[l.at], l.net)


def boxes_overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class TestPlace(Tmp):
    def test_pin_position_rotations(self):
        s = symbols.from_sexpr("x:P", symbols.box_symbol("P", [model.PinDef("1", side="left")]))
        x, y = s.pins[0].at
        for rot, expect, side in ((0, (x, y), "left"), (90, (y, -x), "bottom"), (180, (-x, -y), "right"),
                                  (270, (-y, x), "top")):
            at, got = place.pin_position(s, place.Placed((10, 20), rot), "1")
            self.assertEqual((at, got), ((10 + expect[0], 20 + expect[1]), side))

    def test_no_overlap_inside_paper_and_deterministic(self):
        _, _, parts = basic_inputs(self)
        sheet = place.place(parts, {"VIN", "GND"})
        boxes = [place.outline(p.symbol, sheet.parts[p.ref]) for p in parts]
        for i, a in enumerate(boxes):
            self.assertTrue(a[0] >= 0 and a[1] >= 0 and a[2] <= place.PAPERS[sheet.paper][0])
            for b in boxes[i + 1:]:
                self.assertFalse(boxes_overlap(a, b))
        self.assertEqual(sheet, place.place(parts, {"VIN", "GND"}))

    def test_satellite_faces_the_anchor_pin(self):
        _, syms, parts = basic_inputs(self)
        sheet = place.place(parts, {"VIN", "GND"})
        sw, side = place.pin_position(syms["U1"], sheet.parts["U1"], "2")
        at, facing = place.pin_position(syms["L1"], sheet.parts["L1"], "1")
        self.assertEqual((side, facing), ("right", "left"))
        self.assertGreater(at[0], sw[0])

    def test_too_big_for_a2(self):
        s = symbols.from_sexpr("x:P", symbols.box_symbol("P", [model.PinDef("1"), model.PinDef("2", side="right")]))
        parts = [place.PlacedInput(f"R{i}", s, {"1": f"N{i}", "2": f"M{i}"}, None) for i in range(1, 1500)]
        with self.assertRaises(place.PlacementError):
            place.place(parts, set())


class TestRoute(Tmp):
    def one_net(self, extra=()):
        s = symbols.from_sexpr("x:L", symbols.box_symbol("L", [model.PinDef("1", side="right")]))
        r = symbols.from_sexpr("x:R", symbols.box_symbol("R", [model.PinDef("1", side="left")]))
        parts = [place.PlacedInput("A1", s, {"1": "N"}, None), place.PlacedInput("B1", r, {"1": "N"}, None)]
        a, b = place.Placed((20, 40), 0), place.Placed((0, 0), 0)
        b = place.Placed((40 + s.pins[0].at[0] - r.pins[0].at[0], 40), 0)
        parts += [p for p, _ in extra]
        placed = {"A1": a, "B1": b}
        placed.update({p.ref: at for p, at in extra})
        return parts, place.Sheet("A4", placed)

    def test_straight_wire(self):
        parts, sheet = self.one_net()
        r = route.route(sheet, parts, set())
        self.assertEqual({a[1] for a, b, _ in r.wires if a[1] == b[1]}, {40})  # one straight run
        self.assertEqual(len(r.junctions), 1)  # where the branch with the net name leaves it
        self.assertEqual([l.kind for l in r.labels], ["local"])

    def test_routes_round_a_body(self):
        wall = symbols.from_sexpr("x:W", symbols.box_symbol("W", [model.PinDef("1", side="top")]))
        s = symbols.from_sexpr("x:L", symbols.box_symbol("L", [model.PinDef("1", side="right")]))
        x = 20 + s.pins[0].at[0] + 8
        parts, sheet = self.one_net([(place.PlacedInput("W1", wall, {"1": "NC"}, None), place.Placed((x, 40), 0))])
        r = route.route(sheet, parts, set())
        self.assertGreater(len(r.wires), 1)
        self.assertEqual(r.fallbacks, [])
        assert_no_shorts(self, sheet, parts, r)

    def test_unroutable_falls_back_to_labels(self):
        parts, sheet = self.one_net()
        r = route.route(sheet, parts, set(), limit=1)
        self.assertEqual(r.fallbacks, ["N"])
        self.assertEqual(len([l for l in r.labels if l.net == "N"]), 2)
        assert_no_shorts(self, sheet, parts, r)

    def test_three_pins_make_a_junction(self):
        _, _, parts = basic_inputs(self)
        sheet = place.place(parts, {"VIN", "GND"})
        r = route.route(sheet, parts, {"VIN", "GND"})
        assert_no_shorts(self, sheet, parts, r)
        self.assertEqual(len(r.nc), 1)

    def test_random_sheets_never_short(self):
        for seed in range(50):
            rng = random.Random(seed)
            parts = []
            names = [f"N{i}" for i in range(rng.randint(2, 6))]
            for n in range(rng.randint(2, 9)):
                defs = [model.PinDef(str(i + 1), side=rng.choice(["left", "right", "top", "bottom"]))
                        for i in range(rng.randint(1, 6))]
                s = symbols.from_sexpr("x:P", symbols.box_symbol(f"P{n}", defs))
                nets = {d.number: rng.choice(names + ["NC", "GND"]) for d in defs}
                parts.append(place.PlacedInput(f"U{n + 1}", s, nets, None))
            sheet = place.place(parts, {"GND"})
            with self.subTest(seed=seed):
                assert_no_shorts(self, sheet, parts, route.route(sheet, parts, {"GND"}))


class TestBuild(Tmp):
    def test_mismatches(self):
        want = {"A": {"R1.1", "R2.1"}, "B": {"R1.2", "R2.2"}}
        def circuit(nets):
            return {"components": [{"ref": "R1"}, {"ref": "R2"}],
                    "nets": [{"name": k, "pins": v} for k, v in nets.items()]}
        self.assertEqual(build.mismatches(want, circuit({"/A": ["R1.1", "R2.1"], "B": ["R1.2", "R2.2"]})), [])
        self.assertTrue(build.mismatches(want, circuit({"A": ["R1.1", "R2.1", "R1.2", "R2.2"]})))
        self.assertTrue(build.mismatches(want, circuit({"A": ["R1.1"], "C": ["R2.1"], "B": ["R1.2", "R2.2"]})))
        self.assertTrue(build.mismatches(want, circuit({"X": ["R1.1", "R2.1"], "B": ["R1.2", "R2.2"]})))

    def test_cli_missing_model_and_existing_schematic(self):
        from irona.cli import main
        self.assertEqual(main(["sch", "build", str(self.dir)]), 10)
        self.write(BASIC)
        sch = self.write("old", f"{self.dir.name}.kicad_sch")
        findings, _ = build.build(self.dir)
        self.assertEqual([f["code"] for f in findings], ["SCH_EXISTS"])
        self.assertEqual(sch.read_text(), "old")

    def test_invalid_model_is_a_finding(self):
        self.write("schema = 9")
        findings, _ = build.build(self.dir)
        self.assertTrue(findings and all(f["code"] == "SCH_MODEL_INVALID" for f in findings))


@unittest.skipUnless(find_kicad_cli(), "kicad-cli not found")
class TestKiCad(Tmp):
    def check(self, text, name):
        from irona import kicad_cli
        self.write(text)
        findings, data = build.build(self.dir)
        codes = [f["code"] for f in findings]
        self.assertIn("SCH_WRITTEN", codes, findings)
        self.assertNotIn("SCH_NETLIST_MISMATCH", codes, findings)
        sch = self.dir / f"{self.dir.name}.kicad_sch"
        errors = [f for f in kicad_cli.erc(sch)[0] if f["bucket"] == "your_call"]
        self.assertEqual(errors, [])
        before = {p: p.read_bytes() for p in self.dir.glob("*.kicad_sch")}
        build.upgrade(list(before), self.dir)
        for p, content in before.items():
            self.assertEqual(p.read_bytes(), content, f"{p.name} changed on resave")
        return findings

    def test_one_sheet_and_force_backs_up(self):
        findings = self.check(BASIC.replace('ref = "L1"', 'ref = "L1"\nfields = {MPN = "X-1"}'), "one")
        self.assertIn("SCH_GENERATED_SYMBOL", [f["code"] for f in findings])
        self.assertTrue((self.dir / "libraries/symbols/irona_generated.kicad_sym").exists())
        build.build(self.dir, force=True)
        self.assertIn('"MPN" "X-1"', (self.dir / f"{self.dir.name}.kicad_sch").read_text())
        self.assertTrue(list((self.dir / "irona-out" / "sch-backup").rglob("*.kicad_sch")))

    def test_two_sheets(self):
        two = BASIC.replace('ref = "L1"', 'ref = "L1"\nsheet = "out"').replace('ref = "R1"', 'ref = "R1"\nsheet = "out"')
        self.check(two, "two")
        self.assertTrue((self.dir / f"{self.dir.name}-out.kicad_sch").exists())



class TestReviewFindings(Tmp):
    PART = 'schema=1\n[symbol.T]\npins=[{number="1"},{number="2"}]\n'

    def problems(self, text):
        with self.assertRaises(model.ModelError) as cm:
            model.load(self.write(text))
        return "\n".join(cm.exception.problems)

    def test_wrong_types_are_model_problems(self):
        two = '[[part]]\nref="R1"\nsymbol="T"\npins={1="A",2="B"}\n'
        for bad, word in ((self.PART + two + "value=100", "value"), (self.PART + two + 'footprint=1', "footprint"),
                          (self.PART + two + 'fields="x"', "fields"), (self.PART + '[part.R1]\nsymbol="T"', "part"),
                          ('schema=1\n[symbol.T]\npins=["1","2"]\n' + two, "pin"),
                          ('schema=1\npower="AB"\n' + self.PART[9:] + two, "power")):
            self.assertIn(word, self.problems(bad))

    def test_nc_must_be_capitals(self):
        self.assertIn("NC", self.problems(self.PART + '[[part]]\nref="R1"\nsymbol="T"\npins={1="nc",2="nc"}'))

    def test_one_key_naming_two_pins_is_a_net_of_two(self):
        self.write('schema=1\n[symbol.T]\npins=[{number="1",name="S"},{number="2",name="S",side="right"}]\n'
                   '[[part]]\nref="U1"\nsymbol="T"\npins={S="SH"}')
        findings, _ = build.build(self.dir, dry_run=True) if find_kicad_cli() else ([], None)
        self.assertNotIn("SCH_MODEL_INVALID", [f["code"] for f in findings])

    def test_single_pin_net_is_reported(self):
        self.write(self.PART + '[[part]]\nref="R1"\nsymbol="T"\npins={1="A",2="NC"}')
        findings, _ = build.build(self.dir)
        self.assertEqual([f["code"] for f in findings], ["SCH_MODEL_INVALID"])

    def test_symbol_dir_variable_in_lib_table(self):
        import os
        from unittest import mock
        shutil.copy(FIXTURE, self.dir / "Device.kicad_sym")
        self.write('(sym_lib_table (lib (name "fix")(uri "${KICAD9_SYMBOL_DIR}/Device.kicad_sym")))', "sym-lib-table")
        with mock.patch.dict(os.environ, {"KICAD9_SYMBOL_DIR": str(self.dir)}):
            self.assertTrue(symbols.find_library("fix", self.dir / ".").is_file())

    def test_long_chain_fits(self):
        s = symbols.from_sexpr("x:R", symbols.box_symbol("R", [model.PinDef("1", side="top"),
                                                             model.PinDef("2", side="bottom")]))
        parts = [place.PlacedInput(f"R{i}", s, {"1": f"N{i}", "2": f"N{i + 1}"}, None) for i in range(1, 41)]
        sheet = place.place(parts, set())
        self.assertEqual(len(sheet.parts), 40)
        assert_no_shorts(self, sheet, parts, route.route(sheet, parts, set()))

    @unittest.skipUnless(find_kicad_cli(), "kicad-cli not found")
    def test_hand_edited_generated_library_is_backed_up(self):
        self.write(BASIC)
        build.build(self.dir)
        lib = self.dir / "libraries/symbols/irona_generated.kicad_sym"
        lib.write_text("hand edit")
        build.build(self.dir, force=True)
        self.assertEqual([p.read_text() for p in (self.dir / "irona-out").rglob(lib.name)], ["hand edit"])


if __name__ == "__main__":
    unittest.main()
