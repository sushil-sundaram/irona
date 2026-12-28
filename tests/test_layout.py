import json
import math
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.helpers import SAMPLES

from irona import sexpr
from irona.contract import MissingInput
from irona.docs import find_kicad_cli
from irona.layout import commands, footprints, place, settings


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="irona_layout_"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def write(self, name, text):
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p


class TestSettings(Tmp):
    def test_defaults_when_absent(self):
        b = settings.load_board(self.dir / "board.toml")
        self.assertEqual((b.size, b.layers, b.thickness, b.zones, b.keepouts), (None, 2, 1.6, [], []))
        self.assertEqual(settings.load_placement(self.dir / "placement.toml", {"U1"}).fixed, {})

    def test_all_problems_reported(self):
        for name, text, words, load in (
                ("board.toml", 'size=[1]\nlayers=3\ncolour=1\n[[zone]]\nlayers=["F.Cu"]', ("size", "layers", "colour", "net"),
                 lambda p: settings.load_board(p)),
                ("placement.toml", 'fixed={X9=[0,0,0]}\nedge={U1="middle"}\nanchors={U1=["U1"]}\nhalo=1', ("X9", "middle", "anchors", "halo"),
                 lambda p: settings.load_placement(p, {"U1"}))):
            with self.assertRaises(settings.SettingsError) as cm:
                load(self.write(name, text))
            for word in words:
                self.assertIn(word, "\n".join(cm.exception.problems))


MOD = '''(footprint "X" (layer "F.Cu")
  (fp_line (start -3 -1) (end 3 -1) (layer "F.CrtYd"))
  (fp_circle (center 0 0) (end 2 0) (layer "F.CrtYd"))
  (pad "1" smd rect (at -1 0) (size 1 2) (layers "F.Cu"))
  (pad "2" smd rect (at 1 0 90) (size 1 2) (layers "F.Cu")))'''


class TestFootprints(Tmp):
    def test_geometry(self):
        g = footprints.read(sexpr.parse(MOD))
        self.assertEqual(g.box, (-3, -2, 3, 2))
        self.assertEqual(g.pads, {"1": (-1, 0), "2": (1, 0)})
        bare = footprints.read(sexpr.parse('(footprint "Y" (pad "1" smd rect (at 0 0) (size 2 1)))'))
        self.assertEqual(bare.box, (-1.25, -0.75, 1.25, 0.75))

    def test_find_through_project_table(self):
        self.write("lib.pretty/X.kicad_mod", MOD)
        self.write("fp-lib-table", '(fp_lib_table (lib (name "L")(uri "${KIPRJMOD}/lib.pretty")))')
        self.assertTrue(footprints.find("L:X", self.dir).is_file())
        for fpid in ("L:Nope", "NoSuchLibrary:X", ""):
            with self.assertRaises(footprints.FootprintMissing):
                footprints.find(fpid, self.dir)


def two_pad(ref, a, b):
    return place.Item(ref, (-1.6, -0.9, 1.6, 0.9), {"1": (-0.9, 0), "2": (0.9, 0)}, {"1": a, "2": b})


def parts():
    ic = place.Item("U1", (-2.5, -2, 2.5, 2), {"1": (-2, -1), "2": (-2, 1), "3": (2, -1), "4": (2, 1)},
                    {"1": "VIN", "2": "GND", "3": "SW", "4": "FB"})
    j = place.Item("J1", (-2, -3, 2, 3), {"1": (0, -1), "2": (0, 1)}, {"1": "VIN", "2": "GND"})
    return [ic, j, two_pad("C1", "VIN", "GND"), two_pad("L1", "SW", "VOUT"), two_pad("C2", "VOUT", "GND"),
            two_pad("R1", "VOUT", "FB")]


SUPPLIES = {"VIN", "GND"}


def overlaps(a, b):
    return a[0] < b[2] - 1e-6 and b[0] < a[2] - 1e-6 and a[1] < b[3] - 1e-6 and b[1] < a[3] - 1e-6


class TestPlace(unittest.TestCase):
    def run_place(self, size=(30, 20), keepouts=(), **kw):
        cfg = settings.Placement(**kw)
        return place.place(parts(), (0, 0, *size), SUPPLIES, cfg, keepouts=list(keepouts))

    def check(self, result, size=(30, 20), keepouts=()):
        boxes = [place.box_at(p, result.positions[p.ref]) for p in parts() if p.ref in result.positions]
        for i, a in enumerate(boxes):
            self.assertTrue(a[0] >= 0 and a[1] >= 0 and a[2] <= size[0] and a[3] <= size[1], a)
            for b in boxes[i + 1:] + list(keepouts):
                self.assertFalse(overlaps(a, b), (a, b))

    def test_legal_close_and_deterministic(self):
        r = self.run_place(edge={"J1": "left"}, keepouts=[(20, 0, 30, 5)])
        self.assertEqual(r.unplaced, [])
        self.check(r, keepouts=[(20, 0, 30, 5)])
        items = {p.ref: p for p in parts()}

        def pad(ref, num):
            x, y = place.pad_at(items[ref], r.positions[ref], num)
            return x, y

        (ax, ay), (bx, by) = pad("U1", "1"), pad("C1", "1")
        self.assertLess(((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5, 3.0)
        self.assertIn("U1", r.reasons["C1"])
        self.assertLess(place.box_at(items["J1"], r.positions["J1"])[0], 1.0)
        again = self.run_place(edge={"J1": "left"}, keepouts=[(20, 0, 30, 5)])
        self.assertEqual(r.positions, again.positions)

    def test_the_inductor_stays_with_its_regulator_not_the_largest_chip(self):
        nets = {str(i): "VOUT" if i < 5 else "GND" if i < 9 else f"IO{i}" for i in range(1, 33)}
        big = place.Item("U2", (-5, -5, 5, 5), {n: (-4 + int(n) % 16 / 2, -4 if int(n) < 17 else 4) for n in nets}, nets)
        for hot in ([], ["C1", "L1"]):
            r = place.place(parts() + [big], (0, 0, 40, 30), SUPPLIES | {"VOUT"}, settings.Placement(hot_loop=hot))
            self.assertEqual(r.unplaced, [])
            self.assertIn("U1", r.reasons["L1"])
            self.assertIn("SW", r.reasons["L1"])

    def test_fixed_is_honoured(self):
        r = self.run_place(fixed={"U1": (8.0, 9.0, 90)})
        self.assertEqual(r.positions["U1"], (8.0, 9.0, 90))
        self.check(r)

    def test_no_room_is_reported(self):
        r = self.run_place(size=(7, 6))
        self.assertTrue(r.unplaced)
        self.check(r, size=(7, 6))


class TestCommands(Tmp):
    def project(self):
        d = self.dir / "buck_12v_3v3"
        src = SAMPLES / "buck_12v_3v3"
        shutil.copytree(src, d, ignore=shutil.ignore_patterns("irona-out"))
        return d

    def test_missing_footprint_writes_nothing(self):
        d = self.project()
        data = json.loads((d / "circuit.json").read_text())
        data["components"][0]["footprint"] = "Irona_Footprints:Nope"
        data["components"][1]["footprint"] = ""
        (d / "circuit.json").write_text(json.dumps(data))
        (d / "buck_12v_3v3.kicad_pcb").unlink()
        findings, _ = commands.board_init(d)
        self.assertEqual([f["code"] for f in findings], ["FOOTPRINT_MISSING", "FOOTPRINT_MISSING"])
        self.assertFalse(list(d.glob("*.kicad_pcb")))

    def test_existing_and_routed_boards_are_left_alone(self):
        d = self.project()
        pcb = d / "buck_12v_3v3.kicad_pcb"
        before = pcb.read_bytes()
        self.assertEqual([f["code"] for f in commands.board_init(d)[0]], ["BOARD_EXISTS"])
        self.assertEqual([f["code"] for f in commands.place_board(d)[0]], ["BOARD_HAS_TRACKS"])
        self.assertEqual(pcb.read_bytes(), before)

    def test_cli_missing_inputs(self):
        from irona.cli import main
        self.assertEqual(main(["board", "init", str(self.dir)]), 10)
        self.assertEqual(main(["place", str(self.dir)]), 10)

    @unittest.skipUnless(find_kicad_cli(), "kicad-cli not found")
    def test_init_then_place(self):
        from irona import kicad_cli
        from irona.board import Board
        d = self.project()
        with (d / "board.toml").open("a") as f:
            f.write('\n[holes]\nfootprint = "MountingHole:MountingHole_3.2mm_M3"\n')
        findings, _ = commands.board_init(d, force=True)
        pro = json.loads((d / "buck_12v_3v3.kicad_pro").read_text())
        self.assertEqual(pro["net_settings"]["classes"][0]["name"], "Default")
        self.assertIn("BOARD_WRITTEN", [f["code"] for f in findings], findings)
        self.assertTrue(list((d / "irona-out" / "board-backup").rglob("*.kicad_pcb")))
        findings, data = commands.place_board(d)
        codes = [f["code"] for f in findings]
        self.assertIn("BOARD_PLACED", codes, findings)
        self.assertNotIn("PLACE_NO_ROOM", codes, findings)
        board = Board(d / "buck_12v_3v3.kicad_pcb")
        want = {(c["ref"], p): n for c in json.loads((d / "circuit.json").read_text())["components"]
                for p, n in c["pins"].items()}
        self.assertEqual({(p["fp_ref"], p["num"]): p["net_name"] for p in board.pads if p["num"]}, want)
        u1 = [p["at"] for p in board.footprint("U1")["pads"] if p["net_name"] == "VIN"]
        for pad in board.footprint("C2")["pads"]:
            if pad["net_name"] == "VIN":
                self.assertLess(min(((pad["at"][0] - x) ** 2 + (pad["at"][1] - y) ** 2) ** 0.5 for x, y in u1), 4.0)
        report = kicad_cli.drc(d / "buck_12v_3v3.kicad_pcb")[0]
        bad = [f for f in report if f["code"] in ("KICAD_COURTYARDS_OVERLAP", "KICAD_CLEARANCE", "KICAD_SHORTING_ITEMS",
                                                  "KICAD_COPPER_EDGE_CLEARANCE", "KICAD_PTH_INSIDE_COURTYARD")]
        self.assertEqual(bad, [])
        work = self.dir / "parity"
        work.mkdir()
        args = kicad_cli._cli([d, work]) + ["pcb", "drc", "--schematic-parity", "--format", "json", "-o",
                                            str(work / "drc.json"), str(d / "buck_12v_3v3.kicad_pcb")]
        subprocess.run(args, capture_output=True, timeout=600)
        parity = {v["type"] for v in json.loads((work / "drc.json").read_text())["schematic_parity"]}
        self.assertEqual(parity - {"footprint_symbol_field_mismatch"}, set())  # U1's datasheet link only


class TestPlaneZones(Tmp):
    @unittest.skipUnless(find_kicad_cli(), "kicad-cli not found")
    def test_a_plane_follows_the_project_rules_not_kicads_loose_defaults(self):
        from irona import sexpr
        d = self.dir / "buck"
        shutil.copytree(SAMPLES / "buck_12v_3v3", d, ignore=shutil.ignore_patterns("irona-out", "*.kicad_pcb"))
        (d / "board.toml").write_text('size = [40, 30]\n[[zone]]\nnet = "GND"\nlayers = ["B.Cu"]\n')
        pro = d / "buck_12v_3v3.kicad_pro"
        pro.write_text(json.dumps({"net_settings": {"classes": [{"name": "Default", "track_width": 0.15,
                                                                "clearance": 0.127}]}}))
        findings, _ = commands.board_init(d, force=True)
        root = sexpr.parse((d / "buck_12v_3v3.kicad_pcb").read_text())
        zone, = sexpr.children(root, "zone")
        # a zone's own clearance is a floor on the net class rule: 0 lets the project's rules decide
        self.assertEqual(float(sexpr.value(sexpr.child(sexpr.child(zone, "connect_pads"), "clearance"))), 0)
        self.assertEqual(float(sexpr.value(sexpr.child(zone, "min_thickness"))), 0.15)


class TestReviewFindings(Tmp):
    def sample(self, extra=""):
        d = self.dir / "buck_12v_3v3"
        shutil.copytree(SAMPLES / "buck_12v_3v3", d, ignore=shutil.ignore_patterns("irona-out"))
        pcb = d / "buck_12v_3v3.kicad_pcb"
        text = pcb.read_text().rstrip()
        pcb.write_text(text[:-1] + extra + ")\n")
        return d

    def test_holes_and_locked_parts_do_not_crash(self):
        hole = ('(footprint "M:H" (layer "F.Cu") (at 15 15) (property "Reference" "H1")'
                ' (pad "" np_thru_hole circle (at 0 0) (size 3 3) (drill 3) (layers "*.Cu")))')
        d = self.sample(hole)
        pcb = d / "buck_12v_3v3.kicad_pcb"
        pcb.write_text(pcb.read_text().replace('(at 14.00 16.00 270.0)', '(at 14.00 16.00 270.0) (locked yes)'))
        findings, data = commands.place_board(d, force=True, dry_run=True)
        self.assertEqual(data["reasons"]["C1"], "fixed in placement.toml")

    def test_backups_are_never_overwritten(self):
        from irona.layout.commands import _backup
        f = self.write("a.kicad_pcb", "one")
        _backup(self.dir, f)
        f.write_text("two")
        _backup(self.dir, f)
        self.assertEqual(sorted(p.read_text() for p in (self.dir / "irona-out").rglob("a.kicad_pcb")), ["one", "two"])

    def test_outline_cut_out_and_round_board(self):
        ring = [((10 + 10 * math.cos(a / 16 * math.tau), 10 + 10 * math.sin(a / 16 * math.tau))) for a in range(17)]
        hole = [(8, 8), (12, 8), (12, 12), (8, 12), (8, 8)]
        edges = [(a, b) for poly in (ring, hole) for a, b in zip(poly, poly[1:])]
        items = [two_pad(f"C{i}", "VIN", "GND") for i in range(1, 7)]
        r = place.place(items, (0, 0, 20, 20), SUPPLIES, settings.Placement(edge={"C1": "left"}), edges=edges)
        self.assertEqual(r.unplaced, [])
        for item in items:
            x0, y0, x1, y1 = place.box_at(item, r.positions[item.ref])
            self.assertFalse(overlaps((x0, y0, x1, y1), (8, 8, 12, 12)), item.ref)
            for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
                self.assertLess(math.dist((x, y), (10, 10)), 10, item.ref)

    def test_bad_fixed_positions_are_reported(self):
        r = place.place(parts(), (0, 0, 30, 20), SUPPLIES,
                        settings.Placement(fixed={"J1": (100, 100, 0), "U1": (10, 10, 0), "C1": (10, 10, 0)}))
        self.assertEqual(sorted(ref for ref, _ in r.conflicts), ["C1", "J1"])

    def test_rule_areas_on_the_board_are_kept_clear(self):
        area = ('(zone (net 0) (layers "F&B.Cu") (keepout (footprints not_allowed))'
                ' (polygon (pts (xy 0 0) (xy 200 0) (xy 200 200) (xy 0 200))))')
        findings, data = commands.place_board(self.sample(area), force=True, dry_run=True)
        self.assertEqual(data["placed"], 0)
        self.assertEqual(len(data["unplaced"]), 11)

    def test_board_nets_that_differ_are_out_of_sync(self):
        d = self.sample()
        pcb = d / "buck_12v_3v3.kicad_pcb"
        pcb.write_text(pcb.read_text().replace('(net 5 "FB"))', '(net 6 "GND"))'))
        findings, _ = commands.place_board(d, force=True, dry_run=True)
        self.assertEqual([f["code"] for f in findings], ["BOARD_OUT_OF_SYNC"])

    def test_single_bracket_tables(self):
        for text in ('[zone]\nnet="GND"', '[keepout]\nrect=[0,0,1,1]', 'holes="x"'):
            with self.assertRaises(settings.SettingsError):
                settings.load_board(self.write("board.toml", text))

    def test_eighty_parts_that_do_not_all_fit_finish_quickly(self):
        items = [two_pad(f"R{i}", f"N{i}", f"N{i + 1}") for i in range(1, 81)]
        start = time.monotonic()
        r = place.place(items, (0, 0, 25, 20), set(), settings.Placement())
        self.assertLess(time.monotonic() - start, 10)
        self.assertTrue(r.unplaced)


if __name__ == "__main__":
    unittest.main()
