import unittest
from types import SimpleNamespace

from irona.sim import loop, paths


def pad(ref, num, net, x, y):
    return {"fp_ref": ref, "num": num, "net_name": net, "at": (x, y), "copper_layers": ["F.Cu"],
            "box": (x - 0.3, y - 0.3, x + 0.3, y + 0.3)}


def board(length=4.0, width=1.0, plane=False, layers=2):
    pads = [pad("C1", "1", "VIN", 0, 0), pad("C1", "2", "GND", 0, 2), pad("U1", "1", "VIN", length, 0),
            pad("U1", "2", "GND", length, 2), pad("U1", "3", "SW", length, 4)]
    track = {"start": (0, 0), "end": (length, 0), "width_mm": width, "layer": "F.Cu", "net_name": "VIN"}
    zones = [{"net_name": "GND", "layer": "B.Cu", "filled": True,
              "polygon": [(-5, -5), (20, -5), (20, 10), (-5, 10)]}] if plane else []
    return SimpleNamespace(pads=pads, tracks=[track], vias=[], zones=zones, thickness_mm=1.6,
                           copper_layers=["F.Cu", "B.Cu"] if layers == 2 else ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])


class TestLoop(unittest.TestCase):
    def test_a_longer_or_thinner_supply_leg_has_more_inductance(self):
        base = loop.loop_nh(board(), "C1")
        self.assertGreater(loop.loop_nh(board(length=8.0), "C1"), base)
        self.assertGreater(loop.loop_nh(board(width=0.3), "C1"), base)

    def test_a_plane_close_underneath_lowers_it(self):
        self.assertLess(loop.loop_nh(board(plane=True, layers=4), "C1"), loop.loop_nh(board(), "C1"))

    def test_the_figure_is_of_a_plausible_size(self):
        self.assertTrue(0.3 < loop.loop_nh(board(), "C1") < 10)

    def test_no_chip_or_no_copper_gives_no_figure(self):
        self.assertIsNone(loop.loop_nh(board(), "R9"))
        bare = board()
        bare.tracks = []
        self.assertIsNone(loop.loop_nh(bare, "C1"))


class TestPouredDrop(unittest.TestCase):
    def test_a_pour_path_gets_a_resistance_and_a_gap_gets_none(self):
        b = board()
        b.tracks = []
        self.assertIsNone(paths.poured_ohms(b, "C1.1", "U1.1", 1.0))
        b.zones = [{"net_name": "VIN", "layer": "F.Cu", "filled": True, "box": (-2, -2, 6, 1),
                    "polygon": [(-2, -2), (6, -2), (6, 1), (-2, 1)]}]
        self.assertAlmostEqual(paths.poured_ohms(b, "C1.1", "U1.1", 1.0), 1.72e-5 * 4 / 0.035, places=5)


if __name__ == "__main__":
    unittest.main()
