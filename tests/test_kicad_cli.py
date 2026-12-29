import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from irona import kicad_cli


class TestDrcAcrossVersions(unittest.TestCase):
    """KiCad 9's `pcb drc` has no --refill-zones and refuses the whole command when given it."""

    def drc(self, has_flag, board="(kicad_pcb (zone))", refills=True):
        d = Path(tempfile.mkdtemp(prefix="irona_cli_"))
        pcb = d / "b.kicad_pcb"
        pcb.write_text(board)
        calls = []

        def run(args, **kw):
            calls.append(args)
            if "--help" in args:
                return SimpleNamespace(returncode=0, stdout="--refill-zones" if has_flag else "--units", stderr="")
            if "--refill-zones" in args and not has_flag:
                return SimpleNamespace(returncode=1, stdout="Unknown argument", stderr="")
            Path(args[args.index("-o") + 1]).write_text(json.dumps({"violations": []}))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        kicad_cli._has_refill.cache_clear()
        self.addCleanup(kicad_cli._has_refill.cache_clear)
        filled = d / "filled.kicad_pcb"
        with mock.patch.object(kicad_cli, "_cli", lambda paths: ["kicad-cli"]), \
                mock.patch.object(kicad_cli, "_refilled", lambda p: (filled, False) if refills else (p, True)), \
                mock.patch.object(kicad_cli.subprocess, "run", run):
            findings, data = kicad_cli.drc(pcb)
        return calls[-1], findings, data

    def test_zones_are_refilled_where_kicad_can(self):
        args, findings, data = self.drc(True)
        self.assertIn("--refill-zones", args)
        self.assertEqual(findings, [])

    def test_older_kicad_checks_a_copy_refilled_by_its_python(self):
        args, findings, data = self.drc(False)
        self.assertNotIn("--refill-zones", args)
        self.assertTrue(args[-1].endswith("filled.kicad_pcb"))
        self.assertEqual(findings, [])

    def test_older_kicad_says_so_when_the_zones_could_not_be_refilled(self):
        args, findings, data = self.drc(False, refills=False)
        self.assertTrue(args[-1].endswith("b.kicad_pcb"))
        self.assertEqual([(f["code"], f["bucket"]) for f in findings], [("KICAD_ZONES_NOT_REFILLED", "suggested")])

    def test_no_note_for_a_board_without_zones(self):
        self.assertEqual(self.drc(False, board="(kicad_pcb)")[1], [])
