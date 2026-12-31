import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from irona.board import segment_box_distance
from irona.route import heavy

KEEP = 0.2


def pad(ref, net, x, y, w, h):
    return {"fp_ref": ref, "num": "1", "net_name": net, "at": (x, y), "copper_layers": ["F.Cu"],
            "box": (x - w / 2, y - h / 2, x + w / 2, y + h / 2)}


class HeavyPaths(unittest.TestCase):
    def plan(self, pads):
        board = SimpleNamespace(board_rect=(0.0, 0.0, 20.0, 10.0), pads=pads, tracks=[], vias=[])
        loads = [{"from": "A.1", "to": "B.1", "current_a": 3.0}]
        return heavy.plan(board, loads, {("A.1", "B.1"): 1.4}, lambda a, b: KEEP, 0.2)

    def test_a_wide_track_necks_down_to_leave_a_fine_pitch_pin_and_keeps_its_clearance(self):
        pin = pad("A", "SW", 5.065, 4.935, 0.67, 0.3)  # off any grid a board corner would give
        pins = [pad("N1", "BST", 5.065, 5.435, 0.67, 0.3), pad("N2", "VIN", 5.065, 4.435, 0.67, 0.3)]
        copper, failed = self.plan([pin, pad("B", "SW", 14.0, 5.0, 2.0, 2.5)] + pins)

        self.assertEqual(failed, [])
        widths = {t["width"] for t in copper["tracks"]}
        self.assertEqual(widths, {0.3, 1.4})
        for t in copper["tracks"]:
            for other in pins:
                gap = segment_box_distance(tuple(t["start"]), tuple(t["end"]), other["box"]) - t["width"] / 2
                self.assertGreaterEqual(gap, KEEP - 1e-3, t)
        self.assertTrue(copper["pours"])

    def test_a_path_shut_out_by_a_heavier_one_is_laid_first_on_the_next_try(self):
        # C-D is the heavier path and, laid first, stands in the way of A-B; A-B first leaves room for both
        pads = [pad("A", "P1", 4.0, 5.0, 1.0, 1.0), pad("B", "P1", 16.0, 5.0, 1.0, 1.0),
                pad("C", "P2", 10.0, 8.5, 1.0, 1.0), pad("D", "P2", 10.0, 1.5, 1.0, 1.0),
                pad("W", "GND", 0.9, 5.0, 1.8, 10.0), pad("X", "GND", 19.1, 5.0, 1.8, 10.0)]
        board = SimpleNamespace(board_rect=(0.0, 0.0, 20.0, 10.0), pads=pads, tracks=[], vias=[])
        loads = [{"from": "C.1", "to": "D.1", "current_a": 3.0}, {"from": "A.1", "to": "B.1", "current_a": 2.0}]
        widths = {("A.1", "B.1"): 1.0, ("C.1", "D.1"): 1.0}

        self.assertEqual(heavy._lay(board, loads, widths, lambda a, b: KEEP, 0.2)[1], ["A.1 -> B.1"])
        self.assertEqual(heavy.plan(board, loads, widths, lambda a, b: KEEP, 0.2)[1], [])

    def test_a_path_walled_in_on_one_side_changes_layer_through_enough_vias(self):
        wall = pad("W", "GND", 10.0, 5.0, 1.0, 10.0)  # front copper only
        pads = [pad("A", "SW", 4.0, 5.0, 2.0, 2.0), pad("B", "SW", 16.0, 5.0, 2.0, 2.0), wall]
        board = SimpleNamespace(board_rect=(0.0, 0.0, 20.0, 10.0), pads=pads, tracks=[], vias=[])
        loads = [{"from": "A.1", "to": "B.1", "current_a": 2.0}]
        via = {"size": 0.6, "drill": 0.3, "count": {("A.1", "B.1"): 3}}

        copper, failed = heavy.plan(board, loads, {("A.1", "B.1"): 1.0}, lambda a, b: KEEP, 0.2, via)

        self.assertEqual(failed, [])
        self.assertEqual(len(copper["vias"]), 6)  # down and up again
        self.assertEqual({t["layer"] for t in copper["tracks"]}, {"F.Cu", "B.Cu"})
        for v in copper["vias"]:
            for p in pads:
                self.assertGreater(segment_box_distance(tuple(v["at"]), tuple(v["at"]), p["box"]), v["size"] / 2)

    def test_a_path_with_no_room_is_reported(self):
        wall = pad("W", "GND", 10.0, 5.0, 1.0, 10.0)
        copper, failed = self.plan([pad("A", "SW", 4.0, 5.0, 2.0, 2.0), pad("B", "SW", 16.0, 5.0, 2.0, 2.0), wall])

        self.assertEqual(failed, ["A.1 -> B.1"])
        self.assertEqual(copper["tracks"], [])


class Tees(unittest.TestCase):
    def test_a_track_is_cut_only_where_another_ends_on_its_middle(self):
        ends = [(500, 0), (0, 0), (30000, 0), (20000, 0), (10000, 0), (10000, 9000), (20000, 0)]
        with mock.patch.dict(sys.modules, {"pcbnew": mock.MagicMock()}):
            from irona.route import kicad_script
        self.assertEqual(kicad_script.split_points((0, 0), (30000, 0), ends), [(10000, 0), (20000, 0)])


if __name__ == "__main__":
    unittest.main()
