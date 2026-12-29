import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from irona.bench import corpus, run, score
from irona.contract import MissingInput

BOARD = """(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
 (net 0 "") (net 1 "A")
 (segment (start 0 0) (end 3 4) (width 0.25) (layer "F.Cu") (net 1))
 (segment (start 3 4) (end 3 10) (width 0.25) (layer "B.Cu") (net 1))
 (via (at 3 4) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1)))"""


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)


class TestScore(Tmp):
    def board(self):
        path = self.dir / "b.kicad_pcb"
        path.write_text(BOARD)
        return path

    def test_a_routed_board_with_no_errors_is_clean(self):
        with mock.patch.object(score, "drc_counts", return_value={"errors": 0, "unconnected": 0}):
            got = score.score(self.board(), 4)
        self.assertTrue(got["clean"])
        self.assertEqual((got["routability"], got["drv"], got["wirelength_mm"], got["vias"]), (1.0, 0, 11.0, 1))

    def test_open_connections_count_against_routability_and_drv(self):
        with mock.patch.object(score, "drc_counts", return_value={"errors": 2, "unconnected": 1}):
            got = score.score(self.board(), 4)
        self.assertFalse(got["clean"])
        self.assertEqual((got["routability"], got["drv"]), (0.75, 3))

    def test_drc_needs_the_project_file(self):
        with self.assertRaises(MissingInput):
            score.drc_counts(self.board())

    def test_a_clean_run_outranks_a_shorter_unfinished_one(self):
        done = {"clean": True, "routability": 1.0, "errors": 0, "vias": 9, "wirelength_mm": 90}
        short = {"clean": False, "routability": 0.9, "errors": 0, "vias": 0, "wirelength_mm": 10}
        self.assertEqual(max([short, done], key=score.rank), done)

    def test_summary_averages_over_boards(self):
        rows = [{"clean": True, "routability": 1, "drv": 0}, {"clean": False, "routability": 0.5, "drv": 4}]
        got = score.summary(rows)
        self.assertEqual((got["boards"], got["clean"], got["routability"], got["drv"]), (2, 0.5, 0.75, 2.0))


class TestCorpus(Tmp):
    def make(self, rows):
        lines = ["sample,nets,components,pins,layers"]
        for folder, pads in rows:
            (self.dir / folder).mkdir()
            lines.append(f"{folder},2,2,{pads},2")
        (self.dir / corpus.CSV_FILE).write_text("\n".join(lines))

    def test_tiers_and_families_follow_index_pads_and_name(self):
        self.make([("0001_x_led", 6), ("0096_karabas-nano_wifi_revA", 30), ("0101_BLDC-controller_x", 80),
                   ("0400_C-BISCUIT_buck-reg-5v", 140), ("0500_stm32-lpc_stm32-lpc", 300)])
        self.assertEqual([(e.index, e.tier) for e in corpus.load(self.dir)],
                         [(1, "A"), (101, "B"), (400, "C"), (500, "C")])
        self.assertEqual([e.index for e in corpus.load(self.dir, family="motor")], [101])
        self.assertEqual([e.index for e in corpus.load(self.dir, family="power")], [400])
        self.assertEqual([e.index for e in corpus.load(self.dir, tier="C", family="mcu")], [500])

    def test_a_missing_set_says_how_to_build_it(self):
        with self.assertRaisesRegex(MissingInput, "tools/bench"):
            corpus.load(self.dir)


class TestRunNeedsItsTools(Tmp):
    def test_a_missing_jar_is_missing_input(self):
        entry = corpus.Entry(1, "x", self.dir, 6, "A")
        with self.assertRaises(MissingInput):
            run.route_board(entry, self.dir / "no.jar")


if __name__ == "__main__":
    unittest.main()
