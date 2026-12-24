import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.helpers import REPO, ProjectTestCase

from irona import circuit
from irona.docs import find_kicad_cli

NETLIST = '''(export (version "E")
  (design (source "/x/demo.kicad_sch") (date "2026-12-09") (tool "Eeschema 10.0.8"))
  (components
    (comp (ref "R1") (value "10k") (footprint "R:R_0603") (libsource (lib "Device") (part "R") (description "")))
    (comp (ref "IRONAFLG01") (value "PWR_FLAG") (libsource (lib "power") (part "PWR_FLAG"))))
  (nets
    (net (code "1") (name "/VIN") (node (ref "R1") (pin "1") (pintype "passive")) (node (ref "IRONAFLG01") (pin "1") (pintype "power_out")))
    (net (code "2") (name "/OUT") (node (ref "R1") (pin "2") (pinfunction "B") (pintype "passive")))))
'''


class TestCircuitData(unittest.TestCase):
    def test_from_kicad_netlist_drops_flags_and_keeps_their_nets(self):
        d = circuit.from_kicad_netlist(NETLIST, flag_refs={"IRONAFLG01"})
        self.assertEqual([c["ref"] for c in d["components"]], ["R1"])
        r1 = d["components"][0]
        self.assertEqual((r1["value"], r1["footprint"], r1["lib_id"]), ("10k", "R:R_0603", "Device:R"))
        self.assertEqual(r1["pins"], {"1": "/VIN", "2": "/OUT"})
        self.assertEqual(r1["pin_info"]["2"], {"name": "B", "type": "passive"})
        self.assertEqual(d["nets"], [{"name": "/VIN", "pins": ["R1.1"]}, {"name": "/OUT", "pins": ["R1.2"]}])
        self.assertEqual(d["power_flags"], ["/VIN"])
        self.assertEqual(circuit.net_nodes(d)["/VIN"], [{"ref": "R1", "pin": "1"}])

    def test_legacy_conversion_matches_samples(self):
        d = circuit.load(REPO / "projects" / "buck_12v_3v3" / "circuit.json")
        self.assertIn("U1", [c["ref"] for c in d["components"]])
        u1 = next(c for c in d["components"] if c["ref"] == "U1")
        self.assertEqual(u1["pins"]["3"], "VIN")

    def test_check_flags_unresolved_symbols(self):
        d = circuit.from_kicad_netlist(NETLIST.replace('(name "/OUT")', '(name "Net-(R1-Pad??)")'), {"IRONAFLG01"})
        self.assertTrue(circuit.check(d))
        self.assertFalse(circuit.check(circuit.from_kicad_netlist(NETLIST, {"IRONAFLG01"})))

    def test_newer_schema_is_refused(self):
        p = Path(tempfile.mkdtemp()) / "circuit.json"
        p.write_text(json.dumps({"schema": 99, "components": [], "nets": []}))
        with self.assertRaises(circuit.CircuitError):
            circuit.load(p)


def _run(*argv):
    from irona.cli import main
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(list(argv))
    return code, [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]


class TestCircuitCommand(unittest.TestCase):
    def test_missing_schematic_exits_10(self):
        code, findings = _run("circuit", "export", tempfile.mkdtemp())
        self.assertEqual(code, 10)
        self.assertEqual(findings[0]["code"], "MISSING_INPUT")


@unittest.skipUnless(find_kicad_cli(), "kicad-cli not installed")
class TestKiCadExport(ProjectTestCase):
    def test_power_flag_net_from_kicad(self):
        d = Path(tempfile.mkdtemp()) / "flag_demo"
        d.mkdir()
        shutil.copy(REPO / "tests" / "data" / "flag_demo.kicad_sch", d)
        code, findings = _run("circuit", "export", str(d))
        self.assertEqual(code, 0)
        self.assertIn("CIRCUIT_WRITTEN", {f["code"] for f in findings})
        data = circuit.load(d / "circuit.json")
        self.assertEqual(data["power_flags"], ["/VIN"])
        self.assertEqual([c["ref"] for c in data["components"]], ["R1"])
        self.assertIn('"#FLG01"', (d / "flag_demo.kicad_sch").read_text())

    def test_sample_with_missing_symbols_is_not_written(self):
        self.sample = "test_proj"  # its schematic does not embed its symbols
        self.tearDown()
        self.setUp()
        (self.project_dir / "circuit.json").unlink()
        code, findings = _run("circuit", "export", str(self.project_dir))
        self.assertEqual(code, 0)
        self.assertIn("CIRCUIT_NOT_WRITTEN", {f["code"] for f in findings})
        self.assertFalse((self.project_dir / "circuit.json").exists())


if __name__ == "__main__":
    unittest.main()
