import math
import random
import unittest
from types import SimpleNamespace

from irona.layout import explore, place, search


def part(ref, nets, size=2.0):
    pads = {"1": (-size / 4, 0.0), "2": (size / 4, 0.0)}
    return place.Item(ref, (-size / 2, -size / 4, size / 2, size / 4), pads, nets)


ITEMS = [part("J1", {"1": "A", "2": "GND"}, 4.0), part("R1", {"1": "A", "2": "B"}), part("R2", {"1": "B", "2": "GND"})]
AREA = (0.0, 0.0, 30.0, 20.0)


class TestEstimate(unittest.TestCase):
    def test_tree_joins_every_point_as_shortly_as_it_can(self):
        edges = search.tree([(0, 0), (10, 0), (1, 0)])
        self.assertAlmostEqual(sum(math.dist(a, b) for a, b in edges), 10.0)

    def test_a_zone_net_costs_nothing_and_a_closer_layout_costs_less(self):
        near = {"J1": (3, 10, 0), "R1": (7, 10, 0), "R2": (10, 10, 0)}
        far = {"J1": (3, 10, 0), "R1": (25, 3, 0), "R2": (5, 18, 0)}
        cost = lambda p: search.estimate(ITEMS, p, [], {"GND"}, {})  # noqa: E731
        self.assertLess(cost(near), cost(far))
        self.assertEqual(search.estimate(ITEMS, near, [], {"A", "B", "GND"}, {}), 0.0)

    def test_crossing_nets_are_charged(self):
        self.assertTrue(search._crossing((0, 0), (10, 10), (0, 10), (10, 0)))
        self.assertFalse(search._crossing((0, 0), (10, 0), (0, 1), (10, 1)))


class TestAnneal(unittest.TestCase):
    def test_every_layout_is_legal_edge_parts_stay_put_and_the_cost_falls(self):
        rng = random.Random(1)
        space = search.Space(ITEMS, AREA, [], [], {}, {"J1": "left"}, {})
        base = {"J1": space.on_edge("J1", (0, 10, 0)), "R1": (20, 5, 0), "R2": (25, 15, 0)}
        start = space.scatter(base, rng)
        cost = lambda p: search.estimate(ITEMS, p, [], {"GND"}, {})  # noqa: E731
        value, found = search.anneal(space, start, cost, rng, 1500)
        self.assertLessEqual(value, cost(start))
        self.assertAlmostEqual(found["J1"][0], space.on_edge("J1", (9, 0, 0))[0])
        for ref, position in found.items():
            self.assertTrue(space.fits(ref, position, found), ref)

    def test_a_fixed_part_is_never_moved(self):
        fixed = {"R1": (15.0, 10.0, 0)}
        space = search.Space(ITEMS, AREA, [], [], {}, {}, fixed)
        start = {"J1": (5, 5, 0), "R1": (15.0, 10.0, 0), "R2": (25, 15, 0)}
        _, found = search.anneal(space, start, lambda p: search.estimate(ITEMS, p, [], set(), {}),
                                 random.Random(2), 500)
        self.assertEqual(found["R1"], fixed["R1"])

    def test_pick_drops_near_copies(self):
        a, b, c = {"R1": (1, 1, 0)}, {"R1": (1.1, 1, 0)}, {"R1": (9, 9, 0)}
        self.assertEqual([v for v, _ in search.pick([(3, c), (1, a), (2, b)], 5)], [1, 3])


class TestScore(unittest.TestCase):
    BASE = {"loop_mm": 10.0, "switch_mm": 5.0, "critical_mm": 30.0, "drop_mv": 20.0, "total_mm": 100.0, "vias": 8}

    def test_the_baseline_scores_one_and_shorter_is_lower(self):
        self.assertEqual(explore.score(self.BASE, self.BASE), 1.0)
        self.assertLess(explore.score(dict(self.BASE, loop_mm=5.0), self.BASE), 1.0)

    def test_a_missing_measure_counts_as_equal(self):
        self.assertEqual(explore.score(dict(self.BASE, drop_mv=None), self.BASE), 1.0)

    def test_complete_layouts_rank_above_better_scoring_broken_ones(self):
        ranked = explore.rank([dict(self.BASE, layout=1, ok=False, loop_mm=1.0),
                               dict(self.BASE, layout=2, ok=True)], self.BASE)
        self.assertEqual([r["layout"] for r in ranked], [2, 1])

    def test_switch_nets_join_an_inductor_to_a_chip(self):
        parts = [{"ref": "U1", "pins": {"1": "SW", "2": "VIN", "3": "GND"}},
                 {"ref": "L1", "pins": {"1": "SW", "2": "OUT"}}]
        self.assertEqual(explore.switch_nets(parts), ["SW"])


class TestResistance(unittest.TestCase):
    def board(self, *tracks):
        pad = lambda ref, x: {"fp_ref": ref, "num": "1", "net_name": "V", "copper_layers": ["F.Cu"],  # noqa: E731
                              "box": (x - 0.5, -0.5, x + 0.5, 0.5)}
        return SimpleNamespace(pads=[pad("A", 0), pad("B", 10)], vias=[], tracks=[
            {"net_name": "V", "layer": "F.Cu", "start": a, "end": b, "width_mm": w} for a, b, w in tracks])

    def test_a_straight_track(self):
        ohms = explore.path_ohms(self.board(((0, 0), (10, 0), 0.5)), "A.1", "B.1")
        self.assertAlmostEqual(ohms, 1.72e-5 * 10 / (0.5 * 0.035))

    def test_a_branch_taken_part_way_along_a_track(self):
        board = self.board(((0, 0), (20, 0), 0.5), ((10, 0), (10, 0.2), 0.5))
        self.assertAlmostEqual(explore.path_ohms(board, "A.1", "B.1"), 1.72e-5 * 10 / (0.5 * 0.035))

    def test_pads_that_no_track_joins(self):
        self.assertIsNone(explore.path_ohms(self.board(((0, 0), (5, 0), 0.5)), "A.1", "B.1"))


if __name__ == "__main__":
    unittest.main()
