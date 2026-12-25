"""`irona routable`: what a board forbids before any router runs."""

import shutil
import tempfile
import unittest
from pathlib import Path

from irona import routability

ALLOW_ALL = "(tracks allowed) (vias allowed) (pads allowed) (copperpour allowed) (footprints not_allowed)"
BAN = "(tracks not_allowed) (vias not_allowed) (pads allowed) (copperpour allowed) (footprints allowed)"


def pad(ref, x, y, net, size=1.0):
    return (f'(footprint "t:P" (layer "F.Cu") (at {x} {y}) (property "Reference" "{ref}")'
            f' (pad "1" smd rect (at 0 0) (size {size} {size}) (layers "F.Cu") (net "{net}")))')


def area(name, body, x0, y0, x1, y1, layers='"F.Cu" "B.Cu"'):
    return (f'(zone (net 0) (net_name "") (layers {layers}) (name "{name}") (keepout {body})'
            f' (polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))')


class Routability(unittest.TestCase):
    def check(self, *items, width=20, height=10):
        folder = Path(tempfile.mkdtemp(prefix="irona_routable_"))
        self.addCleanup(shutil.rmtree, folder, True)
        board = folder / "b.kicad_pcb"
        board.write_text('(kicad_pcb (version 20240108) (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))\n'
                         f'(gr_rect (start 0 0) (end {width} {height}) (layer "Edge.Cuts"))\n' + "\n".join(items) + ")")
        return routability.check(board)

    def of(self, findings, code):
        return [f for f in findings if f["code"] == code]

    def test_an_open_board_is_routable(self):
        found = self.check(pad("R1", 3, 5, "A"), pad("R2", 17, 5, "A"))
        self.assertEqual([f["code"] for f in found], ["ROUTABLE"])

    def test_a_rule_area_that_leaves_out_tracks_bans_them_and_is_named(self):
        found = self.check(pad("R1", 3, 5, "A"), pad("R2", 17, 5, "A"),
                           area("rib", "(footprints not_allowed)", 9, -1, 11, 11))
        (defaults,) = self.of(found, "RULE_AREA_DEFAULTS")
        self.assertIn("rib", defaults["message"])
        (cut,) = self.of(found, "NET_CUT")
        self.assertEqual(cut["bucket"], "your_call")
        self.assertIn("rule area rib", cut["message"])

    def test_the_same_area_with_tracks_allowed_is_no_obstacle(self):
        found = self.check(pad("R1", 3, 5, "A"), pad("R2", 17, 5, "A"), area("rib", ALLOW_ALL, 9, -1, 11, 11))
        self.assertEqual(self.of(found, "NET_CUT") + self.of(found, "RULE_AREA_DEFAULTS"), [])

    def test_a_wall_on_one_layer_is_passed_through_vias(self):
        found = self.check(pad("R1", 3, 5, "A"), pad("R2", 17, 5, "A"), area("wall", BAN, 9, -1, 11, 11, '"F.Cu"'))
        self.assertEqual(self.of(found, "NET_CUT"), [])

    def test_a_pad_fenced_in_on_every_layer_cannot_leave(self):
        fence = [area("fence", BAN, *box) for box in ((1, 3, 2, 7), (4, 3, 5, 7), (2, 3, 4, 4), (2, 6, 4, 7))]
        found = self.check(pad("R1", 3, 5, "A"), pad("R2", 17, 5, "A"), *fence)
        (stuck,) = self.of(found, "PAD_CANNOT_LEAVE")
        self.assertEqual(stuck["ref"], "R1")
        self.assertIn("fence", stuck["message"])

    def test_more_nets_than_a_gap_holds(self):
        items = [area("top", BAN, 9, -1, 11, 4.85), area("bottom", BAN, 9, 5.25, 11, 11)]
        for n, y in enumerate((1, 2, 4, 6, 8, 9)):
            items += [pad(f"R{n}", 3, y, f"N{n}"), pad(f"C{n}", 17, y, f"N{n}")]
        (gap,) = self.of(self.check(*items), "GAP_TOO_NARROW")
        self.assertIn("6 nets", gap["message"])
        self.assertIn("rule area", gap["message"])

    def test_an_unplaced_board_is_not_passed(self):
        found = self.check(area("rib", "(footprints not_allowed)", 9, 2, 11, 8))
        self.assertEqual(sorted(f["code"] for f in found), ["NOT_PLACED", "RULE_AREA_DEFAULTS"])


if __name__ == "__main__":
    unittest.main()
