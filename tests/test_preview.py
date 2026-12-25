import json
import subprocess
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from irona import preview
from irona.layout import settings
from irona.contract import MissingInput
from irona.layout.commands import _kicad_python, place_board
from tests.helpers import REPO, ProjectTestCase


def kicad():
    try:
        return _kicad_python([Path("/tmp")])
    except MissingInput:
        return None


class TestWriteAccepted(ProjectTestCase):
    def write(self, before, accepted):
        path = self.project_dir / "placement.toml"
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(before, encoding="utf-8")
        preview.write_accepted(path, accepted)
        return path.read_text(encoding="utf-8")

    def test_only_the_accepted_table_is_replaced(self):
        mine = '# mine\n[fixed]\n# against the enclosure\nJ1 = [1, 2, 0]\n'
        text = self.write(mine + '[accepted]\nR9 = [0, 0, 0]\n# about edges\n[edge]\nJ2 = "right"\n', {"R1": (3.5, 4.0, 90)})
        data = tomllib.loads(text)
        self.assertEqual(data["accepted"], {"R1": [3.5, 4.0, 90]})
        self.assertEqual((data["fixed"], data["edge"]), ({"J1": [1, 2, 0]}, {"J2": "right"}))
        for kept in ("# mine", "# against the enclosure", "# about edges"):
            self.assertIn(kept, text)

    def test_a_missing_file_is_created(self):
        self.assertEqual(tomllib.loads(self.write(None, {"R1": (1.0, 2.0, 0)}))["accepted"], {"R1": [1.0, 2.0, 0]})

    def test_an_unreadable_file_is_left_alone(self):
        with self.assertRaises(ValueError):
            self.write("edge = {", {"R1": (1, 2, 0)})
        self.assertEqual((self.project_dir / "placement.toml").read_text(), "edge = {")


class TestReviewFindings(ProjectTestCase):
    def test_a_save_during_the_run_is_refused(self):
        def slow_place(directory, dry_run):
            self.pcb.write_text(self.pcb.read_text() + "\n")  # the user saves while it works
            return [], {}

        with mock.patch.object(preview, "place_board", slow_place), self.assertRaises(preview.Stale):
            preview.place(self.project_dir)

    def test_an_accepted_part_that_left_the_circuit_does_not_block_placing(self):
        for name in ("board.toml", "placement.toml"):
            (self.project_dir / name).write_text((REPO / "projects" / self.sample / name).read_text())
        path = self.project_dir / "placement.toml"
        preview.write_accepted(path, {"R99": (1, 2, 22.5)})
        findings, info = place_board(self.project_dir, force=True, dry_run=True)
        self.assertIn("moves", info, findings)
        refs = [c["ref"] for c in json.loads((self.project_dir / "circuit.json").read_text())["components"]]
        self.assertEqual(settings.load_placement(path, refs + ["R99"]).fixed["R99"], (1.0, 2.0, 22.5))


class TestStamp(ProjectTestCase):
    def test_editing_any_input_after_a_preview_changes_its_stamp(self):
        for name in ("placement.toml", "routing.toml", "circuit.json"):
            before = preview.stamp(self.pcb)
            path = self.project_dir / name
            path.write_text((path.read_text() if path.exists() else "") + "\n")
            self.assertNotEqual(preview.stamp(self.pcb), before, name)


class TestStamp(ProjectTestCase):
    def test_editing_any_input_after_a_preview_changes_its_stamp(self):
        for name in ("placement.toml", "routing.toml", "circuit.json"):
            before = preview.stamp(self.pcb)
            path = self.project_dir / name
            path.write_text((path.read_text() if path.exists() else "") + "\n")
            self.assertNotEqual(preview.stamp(self.pcb), before, name)


class TestKiCadBoard(ProjectTestCase):
    def test_preview_draw_accept_on_a_real_board(self):
        command = kicad()
        if not command:
            self.skipTest("KiCad's Python is not available")
        if command[0] == "flatpak":
            command = command[:-1] + [f"--filesystem={self._tmp}", f"--filesystem={REPO}", command[-1]]
        r = subprocess.run(command + [str(REPO / "tests" / "kicad_preview_check.py"), str(REPO), str(self.project_dir)],
                           capture_output=True, text=True, timeout=900)
        self.assertIn("ALL OK", r.stdout, (r.stdout + r.stderr)[-3000:])


if __name__ == "__main__":
    unittest.main()
