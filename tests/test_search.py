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


class TestWorthRouting(unittest.TestCase):
    ITEMS = [place.Item("U1", (-1, -1, 1, 1), {"1": (1, 0), "2": (-1, 0), "3": (0, 1)}, {"1": "SW", "2": "A", "3": "B"}),
             place.Item("L1", (-1, -1, 1, 1), {"1": (-1, 0)}, {"1": "SW"})]
    NEAR = {"U1": (5, 5, 0), "L1": (9, 5, 0)}
    FAR = {"U1": (5, 5, 0), "L1": (25, 5, 0)}

    def test_a_placement_beyond_the_converter_limits_is_left_out_while_another_meets_them(self):
        found = [(1.0, self.FAR), (2.0, self.NEAR)]
        self.assertEqual(search.worth_routing(self.ITEMS, found, [], 5), [(2.0, self.NEAR)])

    def test_placements_are_still_routed_when_none_meets_them(self):
        self.assertEqual(search.worth_routing(self.ITEMS, [(1.0, self.FAR)], [], 5), [(1.0, self.FAR)])


class TestCapacitors(unittest.TestCase):
    CHIP = place.Item("U1", (-2, -2, 2, 2), {"1": (-2, -1), "2": (-2, 1), "3": (2, 0)}, {"1": "V", "2": "V", "3": "S"})
    COIL = part("L1", {"1": "S", "2": "OUT"})

    def test_two_capacitors_take_a_pin_each(self):
        caps = [part("C1", {"1": "V", "2": "GND"}), part("C2", {"1": "V", "2": "GND"})]
        positions = {"U1": (0, 0, 0), "C1": (-1.5, -1, 0), "C2": (-1.5, -1, 0)}
        self.assertAlmostEqual(search.cap_length([self.CHIP] + caps, positions, []), 0 + 2.0)

    def test_an_output_capacitor_is_measured_to_the_inductor(self):
        items = [self.CHIP, self.COIL, part("C3", {"1": "OUT", "2": "GND"})]
        positions = {"U1": (0, 0, 0), "L1": (10, 0, 0), "C3": (15, 0, 0)}
        self.assertAlmostEqual(search.cap_length(items, positions, []), 4.0)
        self.assertEqual(search.cap_length(items, positions, ["C3"]), 0.0)


class TestLimits(unittest.TestCase):
    CHIP = place.Item("U1", (-2, -2, 2, 2), {"1": (-2, 0), "2": (2, 0), "3": (0, 2)}, {"1": "VIN", "2": "SW", "3": "G"})
    MCU = place.Item("U2", (-2, -2, 2, 2), {"1": (-2, 0), "2": (2, 0), "3": (0, 2)}, {"1": "VIN", "2": "X", "3": "Y"})
    COIL = part("L1", {"1": "SW", "2": "OUT"})

    def test_a_spread_out_supply_is_over_and_a_tight_one_is_not(self):
        items = [self.CHIP, self.COIL]
        self.assertEqual(search.over_limits(items, {"U1": (0, 0, 0), "L1": (5, 0, 0)}, []), 0.0)
        self.assertGreater(search.over_limits(items, {"U1": (0, 0, 0), "L1": (30, 0, 0)}, []), 15)

    def test_the_power_loop_is_measured_to_the_converter_not_any_chip_on_the_supply(self):
        items = [self.CHIP, self.MCU, self.COIL, part("C1", {"1": "VIN", "2": "G"})]
        positions = {"U1": (0, 0, 0), "U2": (20, 0, 0), "L1": (5, 0, 0), "C1": (17, 0, 0)}
        self.assertGreater(search.loop_length(items, positions, ["C1"]), 30)

    def test_a_supply_output_that_powers_a_chip_is_not_a_switch_node(self):
        mcu = place.Item("U2", (-2, -2, 2, 2), {"1": (-2, 0), "2": (2, 0), "3": (0, 2)}, {"1": "OUT", "2": "X", "3": "Y"})
        items = [self.CHIP, mcu, self.COIL, part("C1", {"1": "OUT", "2": "GND"})]
        self.assertEqual(search.switching(items), {"SW"})

    def test_widths_follow_the_drop_limit(self):
        board = SimpleNamespace(pads=[{"fp_ref": "A", "num": "1", "net_name": "V", "at": (0, 0)},
                                      {"fp_ref": "B", "num": "1", "net_name": "V", "at": (40, 0)}])
        load = {"from": "A.1", "to": "B.1", "current_a": 1.0, "max_drop_mv": 50.0}
        width = explore.widths_for_drop(board, [load])["V"]
        self.assertGreaterEqual(width, 1.72e-5 * 50 * 1.0 / (0.035 * 0.05))
        self.assertEqual(explore.widths_for_drop(board, [dict(load, current_a=99)])["V"], explore.WIDEST_MM)


class TestScatter(unittest.TestCase):
    def test_the_largest_part_goes_down_first_however_few_pads_it_has(self):
        # the coil fits only while the board is empty; the chips, with more pads, fit around it
        coil = part("L1", {"1": "S", "2": "OUT"}, 12.0)
        coil.box = (-6.0, -6.0, 6.0, 6.0)
        chips = [place.Item(f"U{n}", (-1, -1, 1, 1), {"1": (-1, 0), "2": (1, 0), "3": (0, 1)}, {}) for n in range(10)]
        items = [coil] + chips
        space = search.Space(items, (0.0, 0.0, 20.0, 20.0), [], [], {}, {}, {})
        start = {i.ref: (8.0, 8.0, 0) for i in items}
        rng = random.Random(1)
        self.assertGreaterEqual(sum(space.scatter(start, rng) is not None for _ in range(10)), 8)


class TestShrink(unittest.TestCase):
    def test_both_sides_end_as_small_as_still_fits(self):
        fits = lambda w, h: w >= 23 and h >= 14 and w * h >= 400  # noqa: E731
        w, h = explore.smallest_size(60, 40, fits)
        self.assertTrue(fits(w, h))
        self.assertFalse(fits(w - 1, h) or fits(w, h - 1))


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
    BASE = {"cap_mm": 5.0, "area_mm2": 2400.0, "loop_mm": 10.0, "switch_mm": 5.0, "critical_mm": 30.0, "drop_mv": 20.0, "total_mm": 100.0, "vias": 8}

    def test_the_baseline_scores_one_and_shorter_is_lower(self):
        self.assertEqual(explore.score(self.BASE, self.BASE), 1.0)
        self.assertLess(explore.score(dict(self.BASE, loop_mm=5.0), self.BASE), 1.0)

    def test_a_missing_measure_counts_as_equal(self):
        self.assertEqual(explore.score(dict(self.BASE, drop_mv=None), self.BASE), 1.0)

    def test_complete_layouts_rank_above_better_scoring_broken_ones(self):
        ranked = explore.rank([dict(self.BASE, layout=1, ok=False, loop_mm=1.0),
                               dict(self.BASE, layout=2, ok=True)], self.BASE)
        self.assertEqual([r["layout"] for r in ranked], [2, 1])

    def test_starved_pads_are_read_from_the_check(self):
        ref = "Zone [GND] on F.Cu, priority 0 / Pad 4 [GND] of Y1 on F.Cu"
        errors = [{"code": "KICAD_STARVED_THERMAL", "ref": ref}, {"code": "KICAD_CLEARANCE", "ref": ref}]
        self.assertEqual(explore.starved_pads(errors), [("Y1", "4")])

    def test_starved_through_hole_pads_are_read_too(self):
        errors = [{"code": "KICAD_STARVED_THERMAL", "ref": "Zone [GND] on F.Cu, priority 0 / PTH pad 4 [GND] of J4"}]
        self.assertEqual(explore.starved_pads(errors), [("J4", "4")])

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

    def test_a_track_that_stops_just_short_of_the_pads_edge_still_joins_it(self):
        ohms = explore.path_ohms(self.board(((0, 0.6), (10, 0.6), 0.5)), "A.1", "B.1")
        self.assertAlmostEqual(ohms, 1.72e-5 * 10 / (0.5 * 0.035))

    def test_pads_that_no_track_joins(self):
        self.assertIsNone(explore.path_ohms(self.board(((0, 0), (5, 0), 0.5)), "A.1", "B.1"))


if __name__ == "__main__":
    unittest.main()
