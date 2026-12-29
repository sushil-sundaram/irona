import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from irona import atopile, circuit, cli, contract
from irona.layout import footprints


def footprint(ref: str, address: str, nets) -> str:
    """One footprint as atopile 0.15 writes it on its board."""
    pads = "".join(f'(pad "{n}" smd rect (at {x} 0 0) (size 0.8 0.9) (layers "F.Cu") (net {code} "{net}"))'
                   for n, x, (code, net) in zip("12", (-0.8, 0.8), nets))
    return (f'(footprint "R:R0603" (layer "F.Cu") (at 0 0 0)'
            f' (property "LCSC" "C25804") (property "Manufacturer" "UNI-ROYAL")'
            f' (property "Partnumber" "0603WAF1002T5E") (property "Reference" "{ref}") (property "Value" "")'
            f' (property "atopile_address" "{address}") (attr smd) {pads})')


BOARD = ('(kicad_pcb (version 20241229) (generator "atopile") (generator_version "0.15.9")'
         ' (net 1 "gnd") (net 2 "vin") (net 3 "vout") '
         + footprint("R2", "top", [(2, "vin"), (3, "vout")])
         + footprint("R1", "bottom", [(3, "vout"), (1, "gnd")]) + ")")
TABLE = '(fp_lib_table (version 7) (lib (name "R") (type "KiCad") (uri "${KIPRJMOD}/../../parts/R")))'


class Atopile(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="irona_ato_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.source = self.tmp / "design"
        layout = self.source / "layouts" / "default"
        layout.mkdir(parents=True)
        (self.source / "ato.yaml").write_text("builds:\n  default:\n    entry: main.ato:App\n")
        (layout / "default.kicad_pcb").write_text(BOARD)
        (layout / "fp-lib-table").write_text(TABLE)
        (self.source / "parts" / "R").mkdir(parents=True)
        (self.source / "parts" / "R" / "R0603.kicad_mod").write_text('(footprint "R0603")')
        self.board = self.tmp / "board"

    def take(self, **kwargs):
        return atopile.take(self.source, self.board, run=False, **kwargs)


class TestTake(Atopile):
    def test_the_circuit_has_atopiles_parts_and_nets(self):
        findings, data = self.take()
        self.assertEqual(findings, [])
        got = circuit.load(self.board / "circuit.json")
        self.assertEqual([c["ref"] for c in got["components"]], ["R1", "R2"])
        r1 = got["components"][0]
        self.assertEqual((r1["value"], r1["footprint"], r1["pins"]),
                         ("0603WAF1002T5E", "R:R0603", {"1": "vout", "2": "gnd"}))
        self.assertEqual((r1["lcsc"], r1["mpn"], r1["address"]), ("C25804", "0603WAF1002T5E", "bottom"))
        self.assertEqual({n["name"]: n["pins"] for n in got["nets"]},
                         {"gnd": ["R1.2"], "vin": ["R2.1"], "vout": ["R1.1", "R2.2"]})
        self.assertEqual(circuit.check(got), [])
        self.assertEqual((data["parts"], data["nets"]), (2, 3))

    def test_irona_finds_atopiles_footprints_from_the_board_folder(self):
        self.take()
        self.assertEqual(footprints.find("R:R0603", self.board),
                         (self.source / "parts" / "R" / "R0603.kicad_mod").resolve())

    def test_libraries_already_in_the_board_folder_are_kept(self):
        self.board.mkdir()
        (self.board / "fp-lib-table").write_text('(fp_lib_table (version 7) (lib (name "Mine") (type "KiCad") (uri "/x")))')
        self.take()
        table = (self.board / "fp-lib-table").read_text()
        self.assertIn("Mine", table)
        self.assertEqual(table.count('(name "R")'), 1)
        self.take()
        self.assertEqual((self.board / "fp-lib-table").read_text(), table)

    def test_a_circuit_from_a_schematic_is_not_replaced_without_force(self):
        self.board.mkdir()
        circuit.write({"schema": 1, "source": {"tool": "Eeschema"}, "components": [], "nets": []},
                      self.board / "circuit.json")
        findings, _ = self.take()
        self.assertEqual([f["code"] for f in findings], ["CIRCUIT_NOT_FROM_ATOPILE"])
        self.assertEqual(circuit.load(self.board / "circuit.json")["components"], [])
        self.take(force=True)
        self.assertEqual(len(circuit.load(self.board / "circuit.json")["components"]), 2)

    def test_dry_run_writes_nothing(self):
        self.take(dry_run=True)
        self.assertFalse(self.board.exists())

    def test_not_an_atopile_project(self):
        with self.assertRaisesRegex(contract.MissingInput, "ato.yaml"):
            atopile.take(self.tmp, self.board, run=False)

    def test_not_built_yet(self):
        (self.source / "layouts" / "default" / "default.kicad_pcb").unlink()
        with self.assertRaisesRegex(contract.MissingInput, "default.kicad_pcb"):
            self.take()


class TestBuild(Atopile):
    def test_runs_ato_build_in_the_project(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch("irona.atopile.shutil.which", return_value="/bin/ato"), \
                mock.patch("irona.atopile.subprocess.run", return_value=done) as run:
            atopile.take(self.source, self.board)
        self.assertEqual(run.call_args.args[0], ["/bin/ato", "build", "-b", "default"])
        self.assertEqual(run.call_args.kwargs["cwd"], self.source.resolve())

    def test_a_failed_build_is_reported_and_nothing_is_taken(self):
        failed = subprocess.CompletedProcess([], 1, "", "Component App.top has no designator")
        with mock.patch("irona.atopile.shutil.which", return_value="/bin/ato"), \
                mock.patch("irona.atopile.subprocess.run", return_value=failed):
            findings, _ = atopile.take(self.source, self.board)
        self.assertEqual(findings[0]["code"], "ATO_BUILD_FAILED")
        self.assertIn("no designator", findings[0]["message"])
        self.assertFalse(self.board.exists())

    def test_ato_not_installed(self):
        with mock.patch("irona.atopile.shutil.which", return_value=None):
            with self.assertRaisesRegex(contract.MissingInput, "uv tool install atopile"):
                atopile.take(self.source, self.board)


class TestCli(Atopile):
    def test_ato(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["ato", str(self.source), str(self.board), "--no-build"])
        self.assertEqual(code, 0)
        self.assertTrue((self.board / "circuit.json").exists())


if __name__ == "__main__":
    unittest.main()
