import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from irona.board import Board
from irona.contract import MissingInput
from irona.route import commands, pours

SAMPLE = Path(__file__).resolve().parent.parent / "projects" / "buck_12v_3v3"


class Sample(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="irona_pours_")) / "with space" / "buck_12v_3v3"
        shutil.copytree(SAMPLE, self.dir, ignore=shutil.ignore_patterns("irona-out"))
        self.addCleanup(shutil.rmtree, self.dir.parent.parent, True)
        self.pcb = self.dir / "buck_12v_3v3.kicad_pcb"

    def amps(self, value):
        toml = self.dir / "sim.toml"
        toml.write_text(toml.read_text().replace("current_a = 2.0", f"current_a = {value}"))

    def codes(self, findings):
        return [f["code"] for f in findings]


class TestPlan(Sample):
    def test_only_paths_too_heavy_for_a_track_get_a_pour(self):
        loads = [{"from": "J1.1", "to": "U1.3", "net": "VIN", "current_a": 0.6},
                 {"from": "L1.2", "to": "J2.1", "net": "VOUT_3V3", "current_a": 5.0}]
        wanted, findings = pours.plan(Board(self.pcb), loads, 10.0, 1.0, 1.0)
        self.assertEqual([(w["net"], w["layers"]) for w in wanted], [("VOUT_3V3", ["F.Cu"])])
        self.assertEqual(wanted[0]["name"], "irona-pour L1.2 J2.1")
        self.assertEqual(findings, [])

    def test_outline_surrounds_both_pads(self):
        a, b = {"box": (0, 0, 1, 1)}, {"box": (9, 4, 10, 5)}
        points = pours.outline(a, b, 2.0)
        self.assertEqual((min(x for x, _ in points), max(x for x, _ in points)), (-2.0, 12.0))
        self.assertEqual((min(y for _, y in points), max(y for _, y in points)), (-2.0, 7.0))

    def test_via_array_keeps_clear_of_pads_and_the_edge(self):
        a, b = {"box": (20, 4, 21, 5)}, {"box": (2, 4, 3, 5)}
        board = SimpleNamespace(pads=[a, b], board_rect=(0, 0, 30, 10))
        points = pours.via_array(board, a, b, 7, 0.6, 0.2, 0.0)
        self.assertEqual(len(points), 7)
        self.assertTrue(all(3.5 <= x <= 19.5 for x, _ in points))
        blocked = SimpleNamespace(pads=[a, b, {"box": (0, 0, 30, 10)}], board_rect=(0, 0, 30, 10))
        self.assertEqual(pours.via_array(blocked, a, b, 7, 0.6, 0.2, 0.0), [])
        narrow = SimpleNamespace(pads=[a, b], board_rect=(0, 4, 30, 5))
        self.assertEqual(pours.via_array(narrow, a, b, 7, 0.6, 0.2, 0.5), [])

    def test_nothing_heavy_means_no_kicad_is_needed(self):
        with mock.patch.object(commands.Job, "edit", side_effect=AssertionError("must not edit")):
            findings, data = pours.add(self.dir, min_width_mm=50.0)
        self.assertEqual(self.codes(findings), ["NO_POURS_NEEDED"])
        self.assertFalse(data["written"])


class TestAdd(Sample):
    """KiCad's fill and DRC are stood in for: the fill is the outline itself, or nothing when `empty`."""

    def fake(self, empty=False, errors=()):
        def edit(job, out, pours, vias=(), lock=False):
            zones = "".join(
                f'(zone (net "{p["net"]}") (layer "{p["layer"]}") (filled_polygon (layer "{p["layer"]}") (pts '
                + " ".join(f"(xy {x} {y})" for x, y in p["polygon"]) + ")))"
                for p in pours if not empty)
            zones += "".join(f'(via (at {v["at"][0]} {v["at"][1]}) (size {v["size"]}) (drill {v["drill"]}) '
                             f'(layers "F.Cu" "B.Cu") (net "{v["net"]}"))' for v in vias)
            job.copy.write_text(job.pcb.read_text().rstrip()[:-1] + zones + ")\n")

        found = [[], list(errors)]
        for name, new in (("edit", edit), ("check", lambda job: (found.pop(0), {}))):
            patch = mock.patch.object(commands.Job, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_pour_that_carries_the_current_is_written(self):
        self.amps(5.0)
        self.fake()
        before = self.pcb.read_bytes()
        findings, data = pours.add(self.dir)
        self.assertEqual(self.codes(findings), ["POUR_ADDED", "POUR_ADDED"])
        self.assertTrue(data["written"])
        self.assertNotEqual(self.pcb.read_bytes(), before)

    def test_dry_run_writes_nothing(self):
        self.amps(5.0)
        self.fake()
        before = self.pcb.read_bytes()
        self.assertFalse(pours.add(self.dir, dry_run=True)[1]["written"])
        self.assertEqual(self.pcb.read_bytes(), before)

    def test_a_pour_that_does_not_carry_it_is_reported_and_not_written(self):
        self.amps(5.0)
        self.fake(empty=True)
        before = self.pcb.read_bytes()
        findings, data = pours.add(self.dir)
        self.assertEqual(self.codes(findings), ["POUR_NOT_ENOUGH", "POUR_NOT_ENOUGH"])
        self.assertEqual(self.pcb.read_bytes(), before)

    def test_a_new_drc_error_stops_the_write(self):
        self.amps(5.0)
        self.fake(errors=[{"code": "KICAD_CLEARANCE", "message": "new", "bucket": "your_call"}])
        before = self.pcb.read_bytes()
        findings, data = pours.add(self.dir)
        self.assertIn("KICAD_CLEARANCE", self.codes(findings))
        self.assertFalse(data["written"])
        self.assertEqual(self.pcb.read_bytes(), before)


class TestAcrossLayersWithKiCad(Sample):
    def test_pads_on_two_layers_get_pours_and_vias_that_pass(self):
        # the sample's output connector pad moved to the back of the board
        self.amps(5.0)
        try:
            from irona.layout.commands import _kicad_python
            import subprocess
            script = self.dir / "flip.py"
            script.write_text(
                "import pcbnew, sys\n"
                "b = pcbnew.LoadBoard(sys.argv[1])\n"
                "f = b.FindFootprintByReference('J2')\n"
                "s = pcbnew.LSET(); s.AddLayer(pcbnew.B_Cu)\n"
                "[p.SetLayerSet(s) for p in f.Pads() if p.GetNumber() == '1']\n"
                "pcbnew.SaveBoard(sys.argv[1], b)\n")
            r = subprocess.run(_kicad_python([self.dir]) + [str(script), str(self.pcb)], capture_output=True,
                               text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            findings, data = pours.add(self.dir)
        except MissingInput as e:
            self.skipTest(str(e))
        row = next((p for p in data["pours"] if p["to"] == "J2.1"), None)
        self.assertIsNotNone(row, [f["message"] for f in findings])
        self.assertEqual((row["layer"], row["vias"]), ("F.Cu and B.Cu", 7))
        from irona.sim import current
        codes = {f["ref"]: f["code"] for f in current.run(self.dir)[0]}
        self.assertEqual(codes["VOUT_3V3"], "CURRENT_OK")
        vias = self.pcb.read_text().count("(via")
        pours.add(self.dir)  # the same holes are not drilled twice
        self.assertEqual(self.pcb.read_text().count("(via"), vias)


class TestWithKiCad(Sample):
    def test_kicad_fills_a_pour_that_passes_the_current_check(self):
        self.amps(5.0)
        try:
            findings, data = pours.add(self.dir)
        except MissingInput as e:
            self.skipTest(str(e))
        self.assertIn("POUR_ADDED", self.codes(findings))
        self.assertEqual([f for f in findings if f["code"].startswith("KICAD_")], [])
        from irona.sim import current
        again = self.codes(current.run(self.dir)[0])
        self.assertNotIn("CURRENT_COPPER_NARROW", again)
        self.assertEqual(self.pcb.read_text().count('(name "irona-pour '), len(data["pours"]))
        pours.add(self.dir)  # a second run replaces the pours instead of stacking them
        self.assertEqual(self.pcb.read_text().count('(name "irona-pour '), len(data["pours"]))


if __name__ == "__main__":
    unittest.main()
