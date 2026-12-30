import tempfile
import textwrap
import unittest
from pathlib import Path

from tests.helpers import ProjectTestCase

from irona.board import Board
from irona.drc import DRCEngine


def _board(body: str) -> Path:
    """A KiCad 10 style (tab-indented) board with the given items."""
    text = textwrap.dedent("""\
        (kicad_pcb
        \t(version 20260206)
        \t(generator "pcbnew")
        \t(general
        \t\t(thickness 1.6)
        \t)
        \t(layers
        \t\t(0 "F.Cu" signal)
        \t\t(2 "B.Cu" signal)
        \t\t(25 "Edge.Cuts" user)
        \t)
        \t(net 0 "")
        \t(net 1 "A")
        \t(net 2 "B")
        \t(gr_rect
        \t\t(start 0 0)
        \t\t(end 30 20)
        \t\t(layer "Edge.Cuts")
        \t)
        """) + body + ")\n"
    d = Path(tempfile.mkdtemp(prefix="irona_board_"))
    p = d / "b.kicad_pcb"
    p.write_text(text)
    return p


def _part(ref: str, x: float, y: float, angle: float = 0, court: float = 1.0, nets=("A", "B")) -> str:
    return f"""\t(footprint "Test:R"
\t\t(layer "F.Cu")
\t\t(at {x} {y} {angle})
\t\t(property "Reference" "{ref}"
\t\t\t(at 0 -2 0)
\t\t\t(layer "F.SilkS")
\t\t)
\t\t(fp_rect
\t\t\t(start -{court + 1} -{court})
\t\t\t(end {court + 1} {court})
\t\t\t(stroke (width 0.05) (type solid))
\t\t\t(layer "F.CrtYd")
\t\t)
\t\t(pad "1" smd rect
\t\t\t(at -1 0 {angle})
\t\t\t(size 0.8 0.9)
\t\t\t(layers "F.Cu" "F.Paste" "F.Mask")
\t\t\t(net "{nets[0]}")
\t\t)
\t\t(pad "2" smd rect
\t\t\t(at 1 0 {angle})
\t\t\t(size 0.8 0.9)
\t\t\t(layers "F.Cu" "F.Paste" "F.Mask")
\t\t\t(net "{nets[1]}")
\t\t)
\t)
"""


class TestBoardParser(unittest.TestCase):
    def test_reads_kicad10_tab_indented_file(self):
        b = Board(_board(_part("R1", 10, 10) + '\t(segment\n\t\t(start 9 10)\n\t\t(end 9 15)\n\t\t(width 0.25)\n'
                         '\t\t(layer "F.Cu")\n\t\t(net "A")\n\t)\n'))
        self.assertEqual([f["ref"] for f in b.footprints], ["R1"])
        self.assertEqual(len(b.pads), 2)
        self.assertEqual(b.tracks[0]["net_name"], "A")
        self.assertEqual(b.board_rect, (0, 0, 30, 20))
        self.assertEqual(len(b.footprints[0]["courtyard"]), 4)

    def test_rotation_matches_kicad(self):
        # KiCad (pcbnew) puts pad (-1, 0) of a part at 90 degrees, placed at (14, 16), on (14, 17).
        b = Board(_board(_part("C1", 14, 16, 90)))
        pad1 = next(p for p in b.pads if p["num"] == "1")
        self.assertAlmostEqual(pad1["at"][0], 14.0)
        self.assertAlmostEqual(pad1["at"][1], 17.0)


class TestDRCGeometry(unittest.TestCase):
    def test_courtyard_overlap_uses_real_outline(self):
        # Courtyards are 4 x 2 mm. 3.5 mm apart: overlapping. 4.5 mm apart: clear (pad-distance heuristics said otherwise).
        r = DRCEngine(_board(_part("R1", 10, 10) + _part("R2", 13.5, 10))).run_drc()
        self.assertIn("COURTYARD_OVERLAP", {v["rule"] for v in r["violations"]})
        r = DRCEngine(_board(_part("R1", 10, 10) + _part("R2", 14.5, 10))).run_drc()
        self.assertNotIn("COURTYARD_OVERLAP", {v["rule"] for v in r["violations"]})

    def test_round_and_rounded_pads_keep_their_corners_free(self):
        # Pad 2 of R1 is 0.8 x 0.9 mm at (11, 10). A track passes its corner diagonally.
        def rules(shape, shift, extra=""):
            part = _part("R1", 10, 10).replace('(pad "2" smd rect', f'(pad "2" smd {shape}').replace(
                '(net "B")', f'(net "B"){extra}')
            x = 11 + shift
            track = f'\t(segment (start {x} 9) (end {x + 1} 10) (width 0.1) (layer "F.Cu") (net "A"))\n'
            return [v["rule"] for v in DRCEngine(_board(part + track), min_clearance_mm=0.15).run_drc()["violations"]]

        rounded = "\n\t\t\t(roundrect_rratio 0.25)"
        near = "TRACK_TO_PAD_CLEARANCE"
        self.assertIn(near, rules("rect", 0.1))
        self.assertNotIn(near, rules("roundrect", 0.1, rounded))
        self.assertNotIn(near, rules("circle", 0.1))
        self.assertNotIn(near, rules("oval", 0.1))
        # The same pads are still caught when the copper really is too close.
        self.assertIn(near, rules("roundrect", 0.0, rounded))
        self.assertIn(near, rules("oval", -0.2))
        self.assertIn(near, rules("circle", -0.2))
        self.assertIn(near, rules("custom", 0.1))  # an unknown outline counts as its full rectangle

    def test_unconnected_counts_islands(self):
        three = _part("R1", 5, 5, nets=("A", "A")) + _part("R2", 15, 5, nets=("A", "B")) + _part("R3", 25, 5, nets=("A", "B"))
        d = DRCEngine(_board(three))
        self.assertEqual(d.unconnected(), {"A": 3, "B": 1})  # four separate A pads, two B pads
        track = '\t(segment (start 6 5) (end 14 5) (width 0.3) (layer "F.Cu") (net "A"))\n'
        self.assertEqual(DRCEngine(_board(three + track)).unconnected(), {"A": 2, "B": 1})  # R1.2-R2.1 joined

    def test_unfilled_zone_counts_as_its_outline(self):
        parts = _part("R1", 5, 5) + _part("R2", 20, 5)
        zone = ('\t(zone (net "B") (layer "F.Cu")\n\t\t(polygon (pts (xy 5.5 2) (xy 22 2) (xy 22 8) (xy 5.5 8)))\n\t)\n')
        self.assertEqual(DRCEngine(_board(parts)).unconnected(), {"A": 1, "B": 1})
        self.assertEqual(DRCEngine(_board(parts + zone)).unconnected(), {"A": 1})


class TestSampleBoards(ProjectTestCase):
    def test_clean_sample_has_no_unrouted_nets(self):
        self.assertEqual(DRCEngine(self.pcb).run_drc()["unconnected_items"], 0)

    def test_a_load_on_the_output_is_not_a_regulator(self):
        from irona.sipi_review import find_switching_regulators
        board = DRCEngine(self.pcb).board
        pad = dict(board.pads[0], fp_ref="U2", num="1", pin_function="VDD")
        board.pads += [dict(pad, net_name="VOUT_3V3"), dict(pad, num="2", net_name="GND", pin_function="VSS")]
        self.assertEqual([r["ic"] for r in find_switching_regulators(board)], ["U1"])
        # A boost's inductor joins the input and the switch node: the switch node is the one without a capacitor.
        for p in board.pads:
            if p["fp_ref"] == "L1" and p["net_name"] == "VOUT_3V3":
                p["net_name"] = "VIN"
        self.assertEqual([(r["ic"], r["sw_net"]) for r in find_switching_regulators(board)], [("U1", "SW_NODE")])
        # A snubber capacitor on the switch node does not hide it when the pin says what it is.
        for p in board.pads:
            if p["fp_ref"] == "U1" and p["net_name"] == "SW_NODE":
                p["pin_function"] = "SW"
            if p["fp_ref"] == "C4" and p["net_name"] != "GND":
                p["net_name"] = "SW_NODE"
        self.assertEqual([r["sw_net"] for r in find_switching_regulators(board)], ["SW_NODE"])

    def test_hot_loop_uses_nearest_input_capacitor(self):
        from irona.sipi_review import find_switching_regulators
        regs = find_switching_regulators(DRCEngine(self.pcb).board)
        self.assertEqual(len(regs), 1)
        r = regs[0]
        self.assertEqual((r["ic"], r["inductor"], r["sw_net"], r["input_net"], r["fb_net"]), ("U1", "L1", "SW_NODE", "VIN", "FB"))
        self.assertEqual(r["input_cap"], "C2")  # the 100 nF next to the pin, not the 10 uF bulk C1


if __name__ == "__main__":
    unittest.main()
