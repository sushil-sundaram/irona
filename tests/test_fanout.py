import math
import unittest
from types import SimpleNamespace

from irona.route import fanout

RULES = {"via_diameter": 0.6, "via_drill": 0.3, "clearance": 0.2, "track_width": 0.25}


def pad(ref, num, net, x, y, drill=0.0):
    return {"fp_ref": ref, "num": num, "net_name": net, "at": (x, y), "drill": drill, "copper_layers": ["F.Cu"],
            "box": (x - 0.5, y - 0.5, x + 0.5, y + 0.5)}


def board(*pads, tracks=()):
    return SimpleNamespace(pads=list(pads), vias=[], tracks=list(tracks), board_rect=(0.0, 0.0, 20.0, 20.0),
                           footprints=[{"ref": "R1", "at": (10.0, 10.0)}])


class TestFanout(unittest.TestCase):
    def test_a_ground_pad_gets_a_via_on_the_side_away_from_its_part(self):
        copper, missed = fanout.fanout(board(pad("R1", "1", "GND", 11.0, 10.0)), {"GND"}, RULES)
        self.assertEqual((missed, len(copper["vias"]), len(copper["tracks"])), ([], 1, 1))
        self.assertGreater(copper["vias"][0]["at"][0], 11.5 + 0.3)

    def test_the_via_keeps_clear_of_another_net(self):
        other = pad("R1", "2", "A", 12.3, 10.0)
        copper, _ = fanout.fanout(board(pad("R1", "1", "GND", 11.0, 10.0), other), {"GND"}, RULES)
        x, y = copper["vias"][0]["at"]
        gap = math.hypot(max(11.8 - x, 0, x - 12.8), max(9.5 - y, 0, y - 10.5))
        self.assertGreaterEqual(gap, 0.3 + 0.2 - 1e-6)

    def test_pads_of_other_nets_and_through_holes_are_left_alone(self):
        copper, missed = fanout.fanout(board(pad("R1", "1", "A", 5, 5), pad("R1", "2", "GND", 15, 15, drill=1.0)),
                                       {"GND"}, RULES)
        self.assertEqual((copper["vias"], missed), ([], []))

    def test_a_pin_beside_its_exposed_pad_is_joined_to_it_without_a_via(self):
        ep = dict(pad("R1", "29", "GND", 10.0, 10.0, drill=0.3), box=(8.0, 8.0, 12.0, 12.0))
        pin = dict(pad("R1", "3", "GND", 13.0, 10.0), box=(12.5, 9.8, 13.5, 10.2))
        copper, missed = fanout.fanout(board(pin, ep), {"GND"}, RULES)
        self.assertEqual((copper["vias"], missed, len(copper["tracks"])), ([], [], 1))
        self.assertLess(copper["tracks"][0]["end"][0], 12.0)

    def test_a_pad_with_no_room_is_reported(self):
        wall = {"start": (9.0, 10.0), "end": (13.0, 10.0), "width_mm": 6.0, "layer": "F.Cu", "net_name": "A"}
        copper, missed = fanout.fanout(board(pad("R1", "1", "GND", 11.0, 10.0), tracks=[wall]), {"GND"}, RULES)
        self.assertEqual((copper["vias"], missed), ([], ["R1.1"]))


if __name__ == "__main__":
    unittest.main()
