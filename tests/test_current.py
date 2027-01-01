import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from irona.route import select
from irona.sim import copper, current

SAMPLE = Path(__file__).resolve().parent.parent / "projects" / "buck_12v_3v3"
LOAD = {"from": "J1.1", "to": "J2.1", "net": "VM", "current_a": 5.0}


def pad(ref, at, layers=("F.Cu",)):
    return {"fp_ref": ref, "num": "1", "net_name": "VM", "at": at, "copper_layers": list(layers),
            "box": (at[0] - 0.5, at[1] - 0.5, at[0] + 0.5, at[1] + 0.5)}


def track(x0, x1, width, layer="F.Cu"):
    return {"start": (x0, 0.0), "end": (x1, 0.0), "width_mm": width, "layer": layer, "net_name": "VM"}


def via(x, y=0.0, drill=0.3):
    return {"at": (x, y), "drill": drill, "size": 0.6, "net_name": "VM", "copper_layers": ["F.Cu", "B.Cu"]}


def board(tracks, vias=(), load_layers=("F.Cu",), zones=()):
    return SimpleNamespace(tracks=list(tracks), vias=list(vias), zones=list(zones),
                           pads=[pad("J1", (0.0, 0.0)), pad("J2", (20.0, 0.0), load_layers)])


def check(b, rise=10.0, outer_oz=1.0, inner_oz=0.5, load=LOAD):
    return current.check(b, [load], rise, outer_oz, inner_oz)


def codes(findings):
    return [f["code"] for f in findings]


class TestTracks(unittest.TestCase):
    def test_narrow_series_track_is_named_with_the_width_it_needs(self):
        found, rows = check(board([track(0, 10, 5.0), track(10, 20, 0.5)]))
        self.assertEqual(codes(found), ["CURRENT_TRACK_NARROW"])
        self.assertEqual(found[0]["bucket"], "your_call")
        need = select.width_for(5.0, 10.0, 1.0)
        self.assertIn(f"{need:.2f} mm", found[0]["message"])
        self.assertEqual(rows[0]["narrowest_mm"], 0.5)
        self.assertEqual(rows[0]["needed_mm"], need)

    def test_wide_enough_track_passes(self):
        found, _ = check(board([track(0, 20, 5.0)]))
        self.assertEqual(codes(found), ["CURRENT_OK"])

    def test_two_ounce_copper_needs_half_the_width(self):
        b = board([track(0, 20, 1.6)])
        self.assertEqual(codes(check(b)[0]), ["CURRENT_TRACK_NARROW"])
        self.assertEqual(codes(check(b, outer_oz=2.0)[0]), ["CURRENT_OK"])

    def test_inner_layers_need_more_copper(self):
        need = select.width_for(5.0, 10.0, 1.0)
        self.assertGreater(select.width_for(5.0, 10.0, 1.0, outer=False), 2 * need)
        b = board([track(0, 20, need + 0.1, layer="In1.Cu")])
        for p in b.pads:
            p["copper_layers"] = ["In1.Cu"]
        self.assertEqual(codes(check(b, inner_oz=1.0)[0]), ["CURRENT_TRACK_NARROW"])

    def test_parallel_tracks_are_not_judged(self):
        found, _ = check(board([track(0, 20, 0.5), track(0, 20, 0.5)]))
        self.assertEqual(codes(found), ["CURRENT_NOT_JUDGED"])
        self.assertEqual(found[0]["bucket"], "suggested")


class TestJoins(unittest.TestCase):
    def test_a_neck_is_seen_when_a_track_stops_on_a_via_short_of_its_centre(self):
        b = board([track(0, 9.8, 5.0), track(10, 20, 0.5, layer="B.Cu")],
                  [via(10.0, drill=3.0)], load_layers=("B.Cu",))
        self.assertIn("CURRENT_TRACK_NARROW", codes(check(b)[0]))


class TestVias(unittest.TestCase):
    def layer_change(self, vias):
        return board([track(0, 10, 5.0), track(10, 20, 5.0, layer="B.Cu")], vias, load_layers=("B.Cu",))

    def test_one_via_carrying_everything_is_flagged_with_a_count(self):
        found, rows = check(self.layer_change([via(10)]))
        self.assertEqual(codes(found), ["CURRENT_VIA_SINGLE"])
        self.assertIn("at least 7 vias", found[0]["message"])  # 0.8 A each at 10 K
        self.assertEqual(rows[0]["single_vias"], 1)

    def test_a_small_current_through_one_via_passes(self):
        found, _ = check(self.layer_change([via(10)]), load=dict(LOAD, current_a=0.5))
        self.assertEqual(codes(found), ["CURRENT_OK"])

    def test_via_barrel_rating(self):
        self.assertAlmostEqual(current.via_current(0.3, 10.0), 0.80, delta=0.02)

    def test_series_vias_ignores_vias_off_the_path(self):
        b = self.layer_change([via(10), via(3, 4)])
        self.assertEqual(len(copper.series_vias(b, "J1.1", "J2.1")), 1)


class TestCli(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="irona_current_")) / "p"
        shutil.copytree(SAMPLE, self.dir, ignore=shutil.ignore_patterns("irona-out"))
        self.addCleanup(shutil.rmtree, self.dir.parent, True)

    def run_cli(self, *argv):
        from irona.cli import main
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(list(argv))
        return code, out.getvalue()

    def test_sample_board_passes_without_simcraft(self):
        code, out = self.run_cli("sim", "current", str(self.dir), "--out", str(self.dir / "r.json"))
        self.assertEqual(code, 0)
        doc = json.loads((self.dir / "r.json").read_text())
        self.assertEqual((doc["command"], doc["status"]), ("sim current", "pass"))
        self.assertEqual(len(doc["data"]["loads"]), 3)

    def test_ten_amps_fails_the_sample(self):
        toml = self.dir / "sim.toml"
        toml.write_text(toml.read_text().replace("current_a = 2.0", "current_a = 10.0"))
        code, out = self.run_cli("sim", "current", str(self.dir))
        self.assertIn("CURRENT_TRACK_NARROW", out)


def pour(*rect, layer="F.Cu", filled=True):
    x0, y0, x1, y1 = rect
    return {"net_name": "VM", "layer": layer, "filled": filled,
            "polygon": [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], "box": rect}


class TestPours(unittest.TestCase):  # 5 A on 1 oz at 10 K needs about 2.8 mm
    def test_a_wide_pour_passes(self):
        found, rows = check(board([], zones=[pour(-1, -3, 21, 3)]))
        self.assertEqual(codes(found), ["CURRENT_OK"])
        self.assertEqual(rows[0]["wide_path_layer"], "F.Cu")

    def test_a_neck_in_a_pour_is_flagged(self):
        zones = [pour(-1, -3, 8, 3), pour(8, -0.5, 13, 0.5), pour(13, -3, 21, 3)]
        found, _ = check(board([], zones=zones))
        self.assertEqual(codes(found), ["CURRENT_COPPER_NARROW"])
        self.assertEqual(found[0]["bucket"], "your_call")

    def test_a_pour_over_a_narrow_track_carries_it(self):
        found, _ = check(board([track(0, 20, 0.3)], zones=[pour(-1, -3, 21, 3)]))
        self.assertEqual(codes(found), ["CURRENT_OK"])

    def test_a_wide_track_is_not_failed_by_a_pour_that_covers_only_its_end(self):
        found, _ = check(board([track(0, 20, 5.0)], zones=[pour(-1, -3, 3, 3)]))
        self.assertEqual(codes(found), ["CURRENT_OK"])

    def test_a_narrow_track_beside_a_necked_pour_does_not_excuse_it(self):
        zones = [pour(-1, -3, 8, 3), pour(8, -0.5, 13, 0.5), pour(13, -3, 21, 3)]
        found, _ = check(board([track(0, 20, 0.5)], zones=zones))
        self.assertEqual([f["bucket"] for f in found], ["your_call"])

    def test_copper_that_does_not_touch_the_pad_is_not_counted(self):
        found, _ = check(board([], zones=[pour(1.2, -3, 21, 3)]))
        self.assertEqual(codes(found), ["CURRENT_COPPER_NARROW"])

    def test_a_short_gap_bridged_by_spokes_at_a_pad_is_allowed(self):
        zones = [pour(1.0, -3, 21, 3)]
        found, _ = check(board([track(0, 1.2, 0.5)], zones=zones))
        self.assertEqual(codes(found), ["CURRENT_OK"])

    def test_an_unfilled_zone_is_not_judged(self):
        found, _ = check(board([], zones=[pour(-1, -3, 21, 3, filled=False)]))
        self.assertEqual(codes(found), ["CURRENT_NOT_JUDGED"])
        self.assertIn("fill", found[0]["message"])

    def test_pads_on_different_layers_are_not_judged_as_a_pour(self):
        b = board([], [via(10)], load_layers=("B.Cu",), zones=[pour(-1, -3, 11, 3), pour(9, -3, 21, 3, layer="B.Cu")])
        self.assertNotIn("CURRENT_COPPER_NARROW", codes(check(b)[0]))


class TestAcrossLayers(unittest.TestCase):
    """Source pad on F.Cu, load pad on B.Cu, a pour on each and vias between them. 5 A needs seven 0.3 mm vias."""

    def two_layers(self, count, b_pour=(9, -3, 21, 3)):
        vias = [via(10 + 0.9 * (i % 3), 0.9 * (i // 3) - 0.9) for i in range(count)]
        return board([], vias, load_layers=("B.Cu",),
                     zones=[pour(-1, -3, 13, 3), pour(*b_pour, layer="B.Cu")])

    def test_enough_vias_and_wide_copper_on_both_layers_passes(self):
        found, rows = check(self.two_layers(7))
        self.assertEqual(codes(found), ["CURRENT_OK"])
        self.assertEqual(rows[0]["via_array"], 7)

    def test_too_few_vias_are_flagged_with_the_count_needed(self):
        found, _ = check(self.two_layers(4))
        self.assertEqual(codes(found), ["CURRENT_VIAS_FEW"])
        self.assertIn("4 vias", found[0]["message"])
        self.assertIn("7", found[0]["message"])

    def test_copper_that_misses_the_vias_is_flagged(self):
        found, _ = check(self.two_layers(7, b_pour=(16, -3, 21, 3)))
        self.assertEqual(codes(found), ["CURRENT_COPPER_NARROW"])


class TestSharedByTwoLayers(unittest.TestCase):
    """5 A needs 2.76 mm on one layer, and 2.5 A needs 1.06 mm on each of two."""

    def parallel(self, width=1.6, vias=4, back=True):
        def strip(layer):  # widens round each pad so that the vias beside it sit in copper
            return [pour(-1, -width / 2, 21, width / 2, layer=layer), pour(-1, -1.5, 3, 1.5, layer=layer),
                    pour(17, -1.5, 21, 1.5, layer=layer)]
        holes = [via(x + 0.9 * (i % 2), 0.9 * (i // 2) - 0.45) for x in (1.2, 18.0) for i in range(vias)]
        b = board([], holes, zones=strip("F.Cu") + (strip("B.Cu") if back else []))
        return b

    def test_two_layers_together_carry_what_neither_does_alone(self):
        found, rows = check(self.parallel(), inner_oz=1.0)
        self.assertEqual(codes(found), ["CURRENT_OK"])
        self.assertEqual(rows[0]["shared_layers"], 2)

    def test_one_narrow_layer_is_still_flagged(self):
        self.assertEqual(codes(check(self.parallel(back=False))[0]), ["CURRENT_COPPER_NARROW"])

    def test_too_few_vias_to_reach_the_other_layer_do_not_count(self):
        self.assertEqual(codes(check(self.parallel(vias=2))[0]), ["CURRENT_COPPER_NARROW"])

    def test_plated_through_pads_take_the_current_across_like_vias(self):
        b = self.parallel()
        b.pads += [dict(pad("Q9", (v["at"][0], v["at"][1]), ("F.Cu", "B.Cu")), drill=v["drill"],
                        box=(v["at"][0] - 0.3, v["at"][1] - 0.3, v["at"][0] + 0.3, v["at"][1] + 0.3)) for v in b.vias]
        b.vias = []
        self.assertEqual(codes(check(b)[0]), ["CURRENT_OK"])

    def test_the_back_layer_can_carry_a_path_between_front_pads(self):
        b = self.parallel(width=4.0, vias=8)
        b.zones = [z for z in b.zones if z["layer"] == "B.Cu" or z["box"][2] - z["box"][0] < 5]
        found, _ = check(b)
        self.assertEqual(codes(found), ["CURRENT_OK"])
        self.assertIn("B.Cu", found[0]["message"])


class TestSplitPads(unittest.TestCase):
    def test_every_piece_of_a_pad_number_counts(self):
        b = board([], zones=[pour(-1, -3, 21, 3)])
        b.pads.append(pad("J1", (-30.0, 0.0)))  # a second, far-off piece listed last
        self.assertEqual(codes(check(b)[0]), ["CURRENT_OK"])
