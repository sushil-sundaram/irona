import re

from tests.helpers import ProjectTestCase

from irona.simulation import BoardSimulator

CURRENTS = {"VIN": 0.61, "SW_NODE": 2.0, "VOUT_3V3": 2.0}
POWER = {"U1": 0.35, "L1": 0.15}


class TestSimulation(ProjectTestCase):
    def test_parses_board(self):
        sim = BoardSimulator(self.pcb)
        self.assertGreater(len(sim.tracks), 0)
        self.assertEqual((sim.board_width_mm, sim.board_height_mm), (60.0, 40.0))
        self.assertIn("VOUT_3V3", sim.suggested_power_nets())
        self.assertNotIn("GND", sim.suggested_power_nets())

    def test_evaluate_within_limits(self):
        r = BoardSimulator(self.pcb).evaluate(CURRENTS, POWER)
        self.assertEqual(r["status"], "PASS")
        pi = r["power_integrity"]
        self.assertAlmostEqual(pi["nets"]["VOUT_3V3"]["voltage_drop_mV"], 14.13, places=1)
        self.assertEqual(pi["hotspot_net"], "VOUT_3V3")
        self.assertAlmostEqual(r["thermal"]["total_power_dissipation_w"], 0.5)
        self.assertIn("VIN", r["signal_integrity"]["trace_impedances_ohm"])

    def test_limits_trip(self):
        r = BoardSimulator(self.pcb, max_vdrop_mv=1.0, max_temp_c=26.0).evaluate(CURRENTS, POWER)
        self.assertEqual(r["status"], "FAIL")
        self.assertEqual(len(r["layout_feedback"]), 2)

    def test_a_net_without_a_power_track_is_not_judged(self):
        with_all = BoardSimulator(self.pcb)
        with_all.tracks = [t for t in with_all.tracks if t["net_name"] != "VIN"]
        r = with_all.evaluate(CURRENTS, POWER)
        self.assertEqual(r["status"], "INCOMPLETE")
        self.assertFalse(r["power_integrity"]["nets"]["VIN"]["evaluated"])
        self.assertIsNone(r["power_integrity"]["nets"]["VIN"]["voltage_drop_mV"])
        self.assertIn("VIN", r["layout_feedback"][0])
        with_all.max_vdrop_mv = 1.0
        self.assertEqual(with_all.evaluate(CURRENTS, POWER)["status"], "FAIL")  # a broken limit still wins

        thin = BoardSimulator(self.pcb)
        thin.tracks = [dict(t, width_mm=0.2) for t in thin.tracks]
        self.assertEqual(thin.evaluate({"VIN": 0.6})["status"], "INCOMPLETE")
        self.assertEqual(thin.evaluate({"VIN": 0.0})["status"], "PASS")

    def test_review_and_report_say_what_was_not_judged(self):
        from irona.project import Project
        from irona.report_pdf import DesignReportPDF
        from irona.sipi_review import SIPIReviewer
        text = self.pcb.read_text()
        self.pcb.write_text(re.sub(r"\(segment\b(?:[^()]|\([^()]*\))*\)", "", text))
        self.assertEqual(BoardSimulator(self.pcb).tracks, [])
        found = SIPIReviewer(self.pcb, self.sch, self.circuit, {"load_currents_A": CURRENTS}).evaluate_ipc_2221()["findings"]
        self.assertTrue(any("not judged for VIN" in f for f in found), found)
        self.assertFalse(any("IR drop (" in f for f in found), found)
        Project(self.project_dir).save_sim_inputs({"load_currents_A": CURRENTS, "power_dissipation_W": POWER})
        self.assertTrue(b"not judged" in DesignReportPDF(self.project_dir).generate_pdf().read_bytes())

    def test_no_inputs_means_no_load(self):
        r = BoardSimulator(self.pcb).evaluate()
        self.assertEqual(r["power_integrity"]["nets"], {})
        self.assertEqual(r["thermal"]["delta_temp_c"], 0.0)
