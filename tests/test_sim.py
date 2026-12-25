import contextlib
import io
import json
import math
import os
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

from irona import contract
from irona.board import Board
from irona.contract import MissingInput
from irona.sim import commands, copper, emi, settings, simcraft

SAMPLE = Path(__file__).resolve().parent.parent / "projects" / "buck_12v_3v3"


class Project(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="irona_sim_")) / "with space"
        shutil.copytree(SAMPLE, self.dir, ignore=shutil.ignore_patterns("irona-out"))
        self.addCleanup(shutil.rmtree, self.dir.parent, True)
        self.pcb = self.dir / "buck_12v_3v3.kicad_pcb"

    def toml(self, text):
        (self.dir / "sim.toml").write_text(text)


class TestOldPython(unittest.TestCase):
    def test_docs_load_without_tomllib(self):
        # CI's fabrication job runs `irona docs` in KiCad's image, whose Python 3.9 has no tomllib
        code = "import sys; sys.modules['tomllib'] = None; import irona.cli, irona.docs, irona.report_pdf"
        r = subprocess.run([sys.executable, "-c", code], cwd=SAMPLE.parent.parent, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])


class TestKilled(unittest.TestCase):
    def test_being_killed_closes_the_simcraft_session(self):
        closed = []

        class Client:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                closed.append(True)

        module = mock.Mock(SimCraftError=RuntimeError, connect=lambda **kw: Client())
        with mock.patch.object(simcraft, "_module", lambda: module), \
                mock.patch.object(simcraft, "find_binary", lambda: "simcraft"):
            before = signal.getsignal(signal.SIGTERM)
            with self.assertRaises(SystemExit):
                with simcraft.session():
                    os.kill(os.getpid(), signal.SIGTERM)
                    time.sleep(1)
        self.assertEqual((closed, signal.getsignal(signal.SIGTERM)), ([True], before))


class TestSettings(Project):
    def load(self):
        return settings.load(self.dir, Board(self.pcb))

    def test_sample_loads_with_defaults_and_nets(self):
        cfg = self.load()
        self.assertEqual([x["net"] for x in cfg["loads"]], ["VIN", "SW_NODE", "VOUT_3V3"])
        self.assertEqual(cfg["loads"][0]["max_drop_mv"], 50.0)
        self.assertEqual(cfg["parts"]["U1"], {"power_w": 0.35, "max_temp_c": 85.0})

    def problems(self, text):
        self.toml(text)
        with self.assertRaises(settings.SettingsError) as e:
            self.load()
        return " | ".join(e.exception.problems)

    def test_bad_pads_and_parts_are_reported(self):
        got = self.problems('[[load]]\nfrom="J1.1"\nto="J2.1"\ncurrent_a=1\n'
                            '[[load]]\nfrom="J9.1"\nto="J2.1"\ncurrent_a=1\n[part.U7]\npower_w=1\n')
        for part in ("different nets", "J9.1", "U7"):
            self.assertIn(part, got)

    def test_a_reference_used_twice_on_the_board_is_refused(self):
        text = self.pcb.read_text()
        self.assertIn('"C1"', text)
        self.pcb.write_text(text.replace('"C1"', '"U1"'))
        self.assertIn("2 parts called U1", self.problems((SAMPLE / "sim.toml").read_text()))

    def test_wrong_shapes_are_reported_not_crashes(self):
        for text in ('[load]\nfrom="J1.1"\n', 'load = 3\n', 'part = 3\n', '[part]\nU1 = 3\n',
                     '[[load]]\nfrom="J1.1"\nto="U1.3"\ncurrent_a="2"\n', '[[load]]\nfrom=1\nto="U1.3"\ncurrent_a=1\n',
                     '[part.U1]\npower_w=true\n', 'ambient_c="hot"\n', 'convection_w_m2k=0\n', 'speed=1\n', '[part\n'):
            with self.subTest(text=text):
                self.problems(text)

    def test_missing_file_is_missing_input_and_part_of_the_digest(self):
        before = contract.input_digest(self.dir)
        self.toml("ambient_c = 30\n")
        self.assertNotEqual(contract.input_digest(self.dir), before)
        (self.dir / "sim.toml").unlink()
        with self.assertRaises(MissingInput):
            self.load()


class Reply:
    def __init__(self, data):
        self.data = data


class FakeSimCraft:
    """Stands in for a SimCraft session: fixed drops and temperatures, records the calls."""

    def __init__(self, drop_mv=10.0, temp_c=60.0):
        self.drop_mv, self.temp_c, self.calls, self.boxes = drop_mv, temp_c, [], []
        self.tracks = [{"current_density_a_per_mm2": 30.0, "ipc2221_temperature_rise_c": 2.5, "current_a": 100.0,
                        "length_mm": 5.0}]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def pcb_dc(self, **kw):
        self.calls.append(("pcb_dc", kw))
        return Reply({"voltage_drop_mv": self.drop_mv, "resistance_mohm": 5.0, "power_w": 0.02,
                      "max_current_density_a_per_mm2": 80.0, "warnings": ["a note from SimCraft"],
                      "tracks_by_current": self.tracks})

    def import_kicad(self, **kw):
        self.calls.append(("import_kicad", kw))
        self.boxes = [{"name": "Board", "shape": {"type": "pcb"}}] + [
            {"name": ref, "shape": {"type": "box", "min": [1.0, 2.0, 1.6], "size": [2.0, 4.0, 1.0]}}
            for ref in kw["power"]]
        return Reply({"warnings": []})

    def set_analysis(self, **kw):
        self.calls.append(("set_analysis", kw))

    def add_convection(self, **kw):
        self.calls.append(("add_convection", kw))

    def set_mesh(self, **kw):
        self.calls.append(("set_mesh", kw))

    def solve(self):
        return Reply({"fields": {"temperature": {"max": self.temp_c + 1, "max_at_mm": [1, 2, 3]}}, "warnings": []})

    def get_model(self):
        return Reply({"bodies": self.boxes})

    def probe(self, point):
        self.calls.append(("probe", point))
        return Reply({"values": {"temperature": self.temp_c}})

    def new_model(self):
        pass


EMI = '\n[[emi]]\nnode = "U1.2"\nground = "GND"\nvolts = 12\nfreq_hz = 500000\nduty = 0.28\nrise_ns = 10\n'


class FakeEmiSimCraft(FakeSimCraft):
    """A solve whose field for 1 V behind the port is flat, with a port that draws nothing."""

    def __init__(self, level_db=20.0, copper=True):
        super().__init__()
        self.level, self.copper = level_db, copper

    def import_kicad(self, **kw):
        self.calls.append(("import_kicad", kw))
        layers = [{"layer": "F.Cu", "height_mm": 1.555}, {"layer": "B.Cu", "height_mm": 0.045}]
        return Reply({"warnings": [], **({"copper_layers": layers} if self.copper else {})})

    def add_enclosure(self, **kw):
        pass

    def add_lumped_port(self, **kw):
        self.calls.append(("port", kw))

    def get_results(self):
        return Reply({"curves": {"series": {"E at 10 m [dBµV/m] (x)": [[0.03, self.level], [0.25, self.level], [1.0, self.level]]}},
                      "s_parameters": {"freq_hz": [30e6, 1e9], "Zin1": [[1e9, -1.0], [1e9, -1.0]]}})


class TestEmi(Project):
    def run_emi(self, sc, extra=EMI):
        text = self.pcb.read_text()  # give the ground zone a fill: the sample is saved without one
        start = text.index("(zone")
        end = _end_of(text, start)
        zone = text[start:end]
        outline = zone[zone.index("(polygon"):_end_of(zone, zone.index("(polygon"))]
        fill = outline.replace("(polygon", '(filled_polygon (layer "B.Cu")', 1)
        self.pcb.write_text(text[:start] + zone[:zone.rindex(")")] + fill + ")" + text[end:])
        self.toml((SAMPLE / "sim.toml").read_text() + extra)
        for name, value in (("session", lambda: sc), ("refill", lambda pcb, work: (pcb, None))):
            patcher = mock.patch.object(simcraft, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return emi.run_emi(self.dir)

    def test_the_unsolvable_low_end_follows_frequency_squared(self):
        noisy = [(30e6, 36.0), (100e6, 20.0), (250e6, 25.0), (1e9, 50.0)]
        low = dict(emi.extrapolate_low(noisy))
        self.assertAlmostEqual(low[30e6], 25.0 + 40 * math.log10(30 / 250), 6)
        self.assertEqual((low[250e6], low[1e9]), (25.0, 50.0))
        self.assertNotIn(100e6, low)

    def test_the_solve_is_scaled_by_the_switching_spectrum(self):
        sc = FakeEmiSimCraft()
        findings, data = self.run_emi(sc)
        worst = data["nodes"][0]["worst"]
        node = data["nodes"][0]
        n = round(worst["freq_mhz"] / 0.5)
        solved = 20 + min(0.0, 40 * math.log10(worst["freq_mhz"] / 250))
        self.assertAlmostEqual(worst["field_dbuv_m"], solved + 20 * math.log10(emi.envelope_v(n, node)), 1)
        self.assertAlmostEqual(worst["margin_db"], worst["limit_dbuv_m"] - worst["field_dbuv_m"], 6)
        port = next(c[1] for c in sc.calls if c[0] == "port")
        self.assertEqual((port["from"][2], port["to"][2]), (0.045, 1.555))  # from the plane to the pad
        self.assertIn("EMI_UNDER_LIMIT", [f["code"] for f in findings])

    def test_a_field_over_the_limit_is_the_users_call(self):
        findings, _ = self.run_emi(FakeEmiSimCraft(level_db=90.0))
        (over,) = [f for f in findings if f["code"] == "EMI_OVER_LIMIT"]
        self.assertEqual(over["bucket"], "your_call")

    def test_a_simcraft_without_board_copper_is_refused(self):
        with self.assertRaises(MissingInput):
            self.run_emi(FakeEmiSimCraft(copper=False))

    def test_nothing_is_guessed(self):
        findings, _ = self.run_emi(FakeEmiSimCraft(), '\n[[emi]]\nnode = "U1.2"\nground = "GND"\n')
        self.assertIn("volts", " ".join(f["message"] for f in findings))


class Commands(Project):
    def fake(self, **kw):
        sc = FakeSimCraft(**kw)
        for name, value in (("session", lambda: sc), ("refill", lambda pcb, work: (pcb, None))):
            patcher = mock.patch.object(simcraft, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return sc

    def fill(self):
        """Gives the sample's zone a fill, so that a faked run counts as complete."""
        text = self.pcb.read_text()
        start = text.index("(zone")
        self.pcb.write_text(text[:start] + text[_end_of(text, start):])

    def codes(self, findings, bucket=None):
        return [f["code"] for f in findings if bucket in (None, f["bucket"])]


class TestDC(Commands):
    def test_reports_each_path_and_keeps_a_result(self):
        sc = self.fake()
        self.fill()
        findings, data = commands.run_dc(self.dir)
        self.assertEqual(self.codes(findings, "your_call"), [])
        self.assertEqual(self.codes(findings).count("DC_DROP"), 3)
        self.assertIn("SIMCRAFT_WARNING", self.codes(findings))
        self.assertAlmostEqual(data["loads"][2]["track_current_density_a_per_mm2"], 2 / (1.8 * 0.035), delta=0.1)
        self.assertEqual(sc.calls[0][1]["temperature_c"], 25.0)
        self.assertTrue((self.dir / "irona-out" / "sim" / "dc.json").exists())
        self.assertEqual(commands.latest(self.dir)["dc"]["loads"], data["loads"])

    def test_drop_over_the_limit_needs_a_decision(self):
        self.fake(drop_mv=60.0)
        self.assertIn("DC_DROP_HIGH", self.codes(commands.run_dc(self.dir)[0], "your_call"))

    def test_result_is_stale_after_the_board_or_settings_change(self):
        self.fake()
        self.fill()
        commands.run_dc(self.dir)
        self.assertIsNotNone(commands.latest(self.dir)["dc"])
        self.toml((self.dir / "sim.toml").read_text() + "\n# edited\n")
        self.assertIsNone(commands.latest(self.dir)["dc"])

    def test_bad_settings_are_findings_and_nothing_runs(self):
        sc = self.fake()
        self.toml("speed = 1\n")
        findings, _ = commands.run_dc(self.dir)
        self.assertEqual(self.codes(findings), ["SIM_SETTINGS_INVALID"])
        self.assertEqual(sc.calls, [])

    def test_no_loads_is_not_a_pass(self):
        self.fake()
        self.toml("ambient_c = 25\n")
        self.assertEqual(self.codes(commands.run_dc(self.dir)[0], "needs_a_look"), ["NOTHING_TO_SIMULATE"])

    def test_unfilled_zones_are_not_a_pass(self):
        self.fake()
        findings, _ = commands.run_dc(self.dir)  # refill is faked, so the sample's zone stays unfilled
        self.assertIn("ZONES_NOT_FILLED", self.codes(findings, "needs_a_look"))


class TestThermal(Commands):
    def test_part_temperature_is_probed_on_top_of_its_box(self):
        sc = self.fake()
        findings, data = commands.run_thermal(self.dir)
        self.assertIn(("probe", [2.0, 4.0, 2.6]), sc.calls)
        self.assertIn(("set_mesh", {"element_size_mm": 0.5}), sc.calls)
        self.assertEqual(data["parts"]["U1"]["temp_c"], 60.0)
        self.assertEqual(data["board_max_c"], 61.0)
        self.assertEqual(self.codes(findings, "your_call"), [])
        heights = dict(sc.calls)["import_kicad"]["heights"]
        self.assertEqual(heights, {"U1": 1.0, "L1": 1.0})  # listed parts always get a box

    def test_hot_part_needs_a_decision(self):
        self.fake(temp_c=90.0)
        self.assertIn("PART_TOO_HOT", self.codes(commands.run_thermal(self.dir)[0], "your_call"))

    def test_quick_is_labelled_and_needs_no_simcraft(self):
        findings, data = commands.run_quick(self.dir)
        self.assertIn("conduction", [f for f in findings if f["code"] == "QUICK_ESTIMATE"][0]["message"])
        self.assertGreater(data["board_max_c"], 25.0)


class TestCli(Commands):
    def run_cli(self, *argv):
        from irona.cli import main
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(list(argv))
        return code, out.getvalue()

    def test_new_forms(self):
        self.fake()
        code, out = self.run_cli("sim", "dc", str(self.dir), "--out", str(self.dir / "r.json"))
        self.assertEqual(code, 0)
        self.assertIn("DC_DROP", out)
        self.assertEqual(json.loads((self.dir / "r.json").read_text())["command"], "sim dc")
        self.assertEqual(self.run_cli("sim", "thermal", "--quick", str(self.dir))[0], 0)

    def test_old_form_still_works(self):
        code, out = self.run_cli("sim", str(self.dir), "--check")
        self.assertEqual(json.loads(out)["status"], "PASS")

    def test_missing_simcraft_exits_10(self):
        with mock.patch.object(simcraft, "find_binary", return_value=None):
            code, out = self.run_cli("sim", "dc", str(self.dir))
        self.assertEqual(code, 10)
        self.assertIn("SimCraft", out)


class TestSeries(Project):
    def test_stubs_inside_pads_and_under_wider_tracks_are_no_necks(self):
        board = Board(self.pcb)
        stubs = [t for a, b in (("J1.1", "U1.3"), ("U1.2", "L1.1")) for t in copper.series_tracks(board, a, b)
                 if t["exposed_mm"] < t["width_mm"]]
        self.assertEqual(sorted(t["width_mm"] for t in stubs), [0.4, 0.5, 1.8])  # 1.8: shorter than it is wide


class TestReviewAndReport(Commands):
    def review(self):
        from irona.sipi_review import SIPIReviewer
        return SIPIReviewer(self.pcb, sim_inputs={"load_currents_A": {"VOUT_3V3": 2.0}}).evaluate_ipc_2221()

    def test_review_uses_fresh_simcraft_results(self):
        self.fake(drop_mv=60.0)
        with mock.patch.object(simcraft, "refill", lambda pcb, work: (pcb, None)):
            commands.run_dc(self.dir)
        self.assertNotEqual(self.review()["max_dc_voltage_drop_mv"], 60.0)  # unfilled zones: not trusted
        self.fill()
        commands.run_dc(self.dir)
        got = self.review()
        self.assertEqual((got["max_dc_voltage_drop_mv"], round(got["max_current_density_A_mm2"], 1)), (60.0, 34.9))
        self.assertIn("SimCraft", " ".join(got["findings"]))

    def test_report_shows_simcraft_results(self):
        from irona.report_pdf import DesignReportPDF
        self.fake()
        self.fill()
        commands.run_dc(self.dir)
        commands.run_thermal(self.dir)
        out = DesignReportPDF(self.dir).generate_pdf().read_bytes()
        self.assertIn(b"SimCraft", out)
        self.assertNotIn(b"lumped thermal", out)


def narrow_board(neck_mm=0.15, neck_len=6.0, zone=False, outline=True):
    """R1.1 -> R2.1 along a 2 mm track with one neck; optionally a zone over all of it, in parallel."""
    seg = lambda a, b, w: f'(segment (start {a} 10) (end {b} 10) (width {w}) (layer "F.Cu") (net 1))'  # noqa: E731
    fp = lambda ref, x: (f'(footprint "R" (layer "F.Cu") (at {x} 10) (property "Reference" "{ref}")'  # noqa: E731
                         f' (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "A")))')
    fill = "(pts (xy 1 5) (xy 39 5) (xy 39 15) (xy 1 15))"
    return ('(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'
            ' (net 0 "") (net 1 "A")' + fp("R1", 5) + fp("R2", 35)
            + seg(5, 18, 2) + seg(18, 18 + neck_len, neck_mm) + seg(18 + neck_len, 35, 2)
            + (f'(zone (net 1) (net_name "A") (layer "F.Cu") (polygon {fill}) (filled_polygon (layer "F.Cu") {fill}))'
               if zone else "")
            + ('(gr_rect (start 0 0) (end 40 20) (layer "Edge.Cuts"))' if outline else "") + ")")


ONE_LOAD = '[[load]]\nfrom="R1.1"\nto="R2.1"\ncurrent_a=3\nmax_drop_mv=500\n'


class TestReviewFindings(Commands):
    def narrow(self, **kw):
        self.pcb.write_text(narrow_board(**kw))
        self.toml(ONE_LOAD)

    def test_a_neck_that_simcraft_leaves_out_of_its_list_is_still_checked(self):
        self.fake()  # lists only a 30 A/mm², +2.5 K track
        self.narrow()
        findings, data = commands.run_dc(self.dir)
        self.assertAlmostEqual(data["loads"][0]["track_current_density_a_per_mm2"], 3 / (0.15 * 0.035), delta=1)
        self.assertIn("DC_TRACK_HOT", self.codes(findings, "your_call"))

    def test_a_neck_with_copper_beside_it_carries_only_part_of_the_current(self):
        self.fake()
        self.narrow(zone=True)
        findings, data = commands.run_dc(self.dir)
        self.assertEqual(data["loads"][0]["track_current_density_a_per_mm2"], 30.0)
        self.assertNotIn("DC_TRACK_HOT", self.codes(findings))

    def test_a_path_without_a_track_figure_says_so(self):
        sc = self.fake()
        sc.tracks = []
        self.narrow(zone=True)
        findings, data = commands.run_dc(self.dir)
        self.assertIsNone(data["loads"][0]["track_current_density_a_per_mm2"])
        note = [f for f in findings if f["code"] == "DC_NO_TRACK_FIGURE"][0]["message"]
        self.assertIn("80 A/mm²", note)
        from irona.sipi_review import SIPIReviewer
        text = " ".join(SIPIReviewer(self.pcb).evaluate_ipc_2221()["findings"])
        self.assertNotIn("current density (0.0", text)
        self.assertIn("not judged", text)

    def test_nets_simcraft_did_not_cover_keep_the_estimate(self):
        from irona.sipi_review import SIPIReviewer
        self.fake()
        self.fill()
        self.toml('[[load]]\nfrom="U1.2"\nto="L1.1"\ncurrent_a=0.1\n')
        commands.run_dc(self.dir)
        inputs = {"load_currents_A": {"VOUT_3V3": 20.0, "SW_NODE": 2.0}}
        got = SIPIReviewer(self.pcb, sim_inputs=inputs).evaluate_ipc_2221()
        self.assertGreater(got["max_dc_voltage_drop_mv"], 100)  # VOUT_3V3 at 20 A, not dropped
        self.assertGreater(got["max_current_density_A_mm2"], 300)

    def test_review_uses_each_paths_own_drop_limit(self):
        from irona.sipi_review import SIPIReviewer
        self.fake(drop_mv=60.0)
        self.narrow(neck_mm=2)
        commands.run_dc(self.dir)
        text = " ".join(SIPIReviewer(self.pcb).evaluate_ipc_2221()["findings"])
        self.assertNotIn("High DC IR drop", text)

    def test_board_edited_during_a_run_is_not_current(self):
        sc = self.fake()
        self.narrow(neck_mm=2)
        solve = sc.pcb_dc
        sc.pcb_dc = lambda **kw: (self.pcb.write_text(self.pcb.read_text() + " "), solve(**kw))[1]
        commands.run_dc(self.dir)
        self.assertIsNone(commands.latest(self.dir)["dc"])

    def test_one_failing_path_keeps_the_others(self):
        sc = self.fake()
        self.fill()
        solve = sc.pcb_dc

        def fail_one(**kw):
            if kw["from"] == "U1.2":
                raise RuntimeError("pads U1.2 and L1.1 are not connected")
            return solve(**kw)

        sc.pcb_dc = fail_one
        findings, data = commands.run_dc(self.dir)
        self.assertEqual(len(data["loads"]), 2)
        self.assertEqual(self.codes(findings, "needs_a_look"), ["DC_PATH_FAILED"])

    def test_thermal_failure_is_a_finding_not_a_crash(self):
        sc = self.fake()

        def fail():
            raise RuntimeError("body 'U1' has no elements in this mesh")

        sc.solve = fail
        self.assertIn("SIMCRAFT_ERROR", self.codes(commands.run_thermal(self.dir)[0], "needs_a_look"))

    def test_mesh_and_same_pad_are_refused(self):
        sc = self.fake()
        self.assertEqual(self.codes(commands.run_thermal(self.dir, mesh_mm=-1)[0]), ["SIM_SETTINGS_INVALID"])
        self.toml('[[load]]\nfrom="J1.1"\nto="J1.1"\ncurrent_a=1\n')
        self.assertEqual(self.codes(commands.run_dc(self.dir)[0]), ["SIM_SETTINGS_INVALID"])
        self.assertEqual(sc.calls, [])

    def test_board_without_outline_is_not_a_pass(self):
        self.fake()
        self.narrow(neck_mm=2, outline=False)
        self.assertIn("NO_BOARD_OUTLINE", self.codes(commands.run_dc(self.dir)[0], "needs_a_look"))

    def test_failed_refill_is_reported(self):
        self.fake()
        self.narrow(zone=True)
        with mock.patch.object(simcraft, "refill", lambda pcb, work: (pcb, "KiCad crashed")):
            findings, _ = commands.run_dc(self.dir)
        self.assertIn("ZONES_NOT_REFILLED", self.codes(findings, "needs_a_look"))


def _end_of(text, start):
    depth = 0
    for i in range(start, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return i + 1


@unittest.skipUnless(simcraft.available(), "SimCraft not installed")
class TestRealSimCraft(Project):
    def test_sample_end_to_end(self):
        findings, data = commands.run_dc(self.dir)
        self.assertEqual(len(data["loads"]), 3)
        self.assertGreater(data["loads"][2]["voltage_drop_mv"], 1.0)
        self.assertNotIn("ZONES_NOT_FILLED", [f["code"] for f in findings])
        _, thermal = commands.run_thermal(self.dir, mesh_mm=0.8)
        self.assertGreater(thermal["parts"]["U1"]["temp_c"], 40.0)

    def test_small_part_still_gets_a_temperature(self):
        self.toml("[part.C2]\npower_w = 0.05\n")
        _, thermal = commands.run_thermal(self.dir, mesh_mm=0.8)
        self.assertIn("temp_c", thermal["parts"]["C2"])


if __name__ == "__main__":
    unittest.main()
