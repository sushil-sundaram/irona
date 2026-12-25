import contextlib

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from irona import contract
from tests.helpers import REPO
import io
import json

from tests.helpers import ProjectTestCase

from irona.cli import main


def run(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(list(argv))
    return code, buf.getvalue()


class TestCLI(ProjectTestCase):
    def test_sim_requires_currents(self):
        with self.assertRaises(SystemExit) as cm:
            run("sim", str(self.project_dir))
        self.assertIn("VOUT_3V3", str(cm.exception))

    def test_sim_saves_and_checks(self):
        code, out = run("sim", str(self.project_dir), "--current", "VOUT_3V3=2", "--power", "U1=0.35", "--save", "--check")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["status"], "PASS")
        self.assertTrue((self.project_dir / "irona-sim.json").exists())
        code, out = run("sim", str(self.project_dir))  # reuses the saved inputs
        self.assertIn("VOUT_3V3", json.loads(out)["power_integrity"]["nets"])

    def test_check(self):
        code, out = run("check", str(self.project_dir), "--check")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["drc"]["status"], "PASS")


class TestCLIFailing(ProjectTestCase):
    sample = "test_proj"

    def test_check_exit_code(self):
        code, _ = run("check", str(self.project_dir), "--check")
        self.assertEqual(code, 1)


class TestCommandContract(ProjectTestCase):
    sample = "test_proj"

    def _run(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(list(argv))
        return code, [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]

    def test_findings_are_json_lines_and_errors_still_exit_0(self):
        result_file = self.project_dir / "out" / "drc.json"
        code, findings = self._run("drc", str(self.project_dir), "--out", str(result_file))
        self.assertEqual(code, 0)
        self.assertTrue(findings)
        for f in findings:
            self.assertEqual(set(f) - {"at"}, {"ref", "code", "bucket", "message", "fixable"})
            self.assertIn(f["bucket"], ("your_call", "suggested", "needs_a_look"))
        doc = json.loads(result_file.read_text())
        self.assertEqual((doc["schema"], doc["command"], doc["status"]), (1, "drc", "fail"))
        self.assertEqual(doc["counts"]["error"], sum(f["bucket"] == "your_call" for f in findings))
        self.assertTrue(doc["input_digest"].startswith("sha256:"))

    def test_digest_follows_inputs(self):
        from irona.contract import input_digest
        before = input_digest(self.project_dir)
        (self.project_dir / "irona-out").mkdir(exist_ok=True)
        (self.project_dir / "irona-out" / "x.txt").write_text("output, not input")
        self.assertEqual(input_digest(self.project_dir), before)
        self.pcb.write_text(self.pcb.read_text() + "\n")
        self.assertNotEqual(input_digest(self.project_dir), before)

    def test_missing_input_exits_10(self):
        empty = self.project_dir / "empty"
        empty.mkdir()
        for cmd in ("drc", "erc"):
            code, findings = self._run(cmd, str(empty))
            self.assertEqual(code, 10)
            self.assertEqual(findings[0]["code"], "MISSING_INPUT")
        code, _ = self._run("drc", str(self.project_dir / "no_such_folder"))
        self.assertEqual(code, 10)

    def test_crash_exits_1_with_a_finding(self):
        from unittest import mock
        with mock.patch("irona.drc.DRCEngine.run_drc", side_effect=RuntimeError("boom")):
            code, findings = self._run("drc", str(self.project_dir))
        self.assertEqual(code, 1)
        self.assertEqual((findings[0]["code"], findings[0]["bucket"]), ("CRASH", "needs_a_look"))
