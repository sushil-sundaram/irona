import json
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


class TestPcbCorpus(Tmp):
    """github.com/punkfab/pcb-corpus: manifest.json, features.json and one folder per board."""

    def make(self, boards):
        rows, features = [], {}
        for name, layers, pads, mcu, tags in boards:
            folder = self.dir / "boards" / name
            folder.mkdir(parents=True)
            for f in ("unrouted.kicad_pcb", "board.kicad_pcb", "board.kicad_pro", "board.kicad_dru"):
                (folder / f).write_text(BOARD)
            rows.append({"id": name, "copper_layers": layers, "pads": pads})
            features[name] = {"mcu": mcu, "tags": tags}
        (self.dir / "manifest.json").write_text(json.dumps(rows))
        (self.dir / "features.json").write_text(json.dumps(features))

    def test_families_come_from_the_corpus_description_of_the_board(self):
        self.make([("a", 2, 80, ["stm32"], []), ("b", 4, 40, [], ["switching-regulator"]),
                   ("c", 2, 60, ["rp2040"], ["motor-power"])])
        self.assertEqual([e.name for e in corpus.load(self.dir)], ["b", "c", "a"])  # smallest first
        for family, name in (("mcu", "a"), ("power", "b"), ("motor", "c")):
            self.assertEqual([e.name for e in corpus.load(self.dir, family=family)], [name])

    def test_the_unrouted_board_is_the_input_and_tiers_do_not_apply(self):
        self.make([("a", 2, 80, [], [])])
        entry = corpus.load(self.dir)[0]
        self.assertEqual(entry.board.name, "unrouted.kicad_pcb")
        self.assertIsNone(entry.router_input)
        self.assertEqual(corpus.load(self.dir, tier="A"), [])

    def test_routing_sees_the_boards_own_rules_and_refills_zones(self):
        self.make([("a", 2, 80, [], [])])
        entry, jar, calls = corpus.load(self.dir)[0], self.dir / "f.jar", []
        jar.write_text("")

        def exchange(work, *args):
            src = Path(args[1])
            calls.append((args[0], src.with_suffix(".kicad_pro").exists(), src.with_suffix(".kicad_dru").exists(),
                          args[4:]))
            Path(args[2] if args[0] == "strip" else args[3]).write_text(BOARD)

        def freerouting(jar, dsn, ses, timeout):
            ses.write_text("x")
            return "ok"

        with mock.patch.object(run, "_exchange", exchange), mock.patch.object(run, "_freerouting", freerouting), \
                mock.patch.object(score, "drc_counts", return_value={"errors": 0, "unconnected": 0}):
            got = run.route_board(entry, jar, runs=1, keep=self.dir / "kept")
        self.assertEqual(got["board"], "a")
        self.assertEqual(calls, [("strip", True, True, ()), ("import", True, True, ("fill",))])
        self.assertTrue((self.dir / "kept" / "a.kicad_dru").exists())

    def test_ground_vias_go_on_the_bare_board_before_it_is_routed(self):
        self.make([("a", 2, 80, [], [])])
        entry, jar, calls = corpus.load(self.dir)[0], self.dir / "f.jar", []
        jar.write_text("")
        (entry.folder / "board.kicad_pro").write_text("{}")

        def exchange(work, *args):
            calls.append((args[0], Path(args[1]).name))
            Path(args[{"strip": 2, "vias": 3, "import": 3}[args[0]]]).write_text(BOARD)

        def freerouting(jar, dsn, ses, timeout):
            ses.write_text("x")
            return "ok"

        copper = {"tracks": [], "vias": [{"net": "GND", "at": [1, 1]}]}
        reached = mock.patch.object(run, "_reaching_a_pour", lambda board, found: found)
        with mock.patch.object(run, "_exchange", exchange), mock.patch.object(run, "_freerouting", freerouting), \
                mock.patch.object(run.fanout, "fanout", return_value=(copper, ["U1.2"])), reached, \
                mock.patch.object(score, "drc_counts", return_value={"errors": 0, "unconnected": 0}):
            got = run.route_board(entry, jar, runs=1, ground_vias=True)
        self.assertEqual(calls, [("strip", "source.kicad_pcb"), ("vias", "bare.kicad_pcb"),
                                 ("import", "seeded.kicad_pcb")])
        self.assertEqual((got["ground_vias"], got["pads_without_via"]), (1, 1))

class TestGroundViaChoice(unittest.TestCase):
    def test_only_vias_that_reach_a_pour_on_another_layer_are_kept(self):
        def zone(net, layer, x):
            square = [(x, 0), (x + 10, 0), (x + 10, 10), (x, 10)]
            return {"net_name": net, "layer": layer, "polygon": square}

        board = mock.Mock(zones=[zone("GND", "F.Cu", 0), zone("GND", "B.Cu", 0), zone("VCC", "F.Cu", 20)])
        found = {"vias": [{"net": "GND", "at": [5, 5]}, {"net": "GND", "at": [50, 5]}, {"net": "VCC", "at": [25, 5]}],
                 "tracks": [{"net": n, "layer": "F.Cu", "start": [0, 0], "end": e}
                            for n, e in (("GND", [5, 5]), ("GND", [50, 5]), ("VCC", [25, 5]), ("GND", [8, 8]))]}
        got = run._reaching_a_pour(board, found)
        self.assertEqual([v["at"] for v in got["vias"]], [[5, 5]])
        self.assertEqual([t["end"] for t in got["tracks"]], [[5, 5], [8, 8]])  # a stub into an exposed pad stays

    def test_a_thin_ringed_via_is_widened_to_keep_copper_off_its_hole(self):
        rules = {"clearance": 0.12, "via_diameter": 0.45, "via_drill": 0.3}
        self.assertAlmostEqual(run._for_holes(rules, 0.25)["via_diameter"], 0.56)  # the router only keeps clearance
        self.assertEqual(run._for_holes(dict(rules, clearance=0.2), 0.25)["via_diameter"], 0.45)


class TestExchange(unittest.TestCase):
    def test_repeated_reference_designators_are_made_unique_for_the_router(self):
        class Footprint:  # KiCad will not write a Specctra file when two footprints share a reference
            def __init__(self, ref):
                self.ref = ref

            def GetReference(self):
                return self.ref

            def SetReference(self, ref):
                self.ref = ref

        with mock.patch.dict("sys.modules", {"pcbnew": mock.MagicMock()}):
            from irona.bench import kicad_exchange
        parts = [Footprint(r) for r in ("R1", "G***", "G***", "", "R1_2", "R1")]
        kicad_exchange.unique_references(parts)
        self.assertEqual([p.ref for p in parts], ["R1", "G***", "G***_2", "X", "R1_2", "R1_3"])
