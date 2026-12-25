import contextlib
import csv
import io
import json
import re
import shutil
import unittest
from unittest import mock

from irona import bom, circuit, spice
from irona.cli import main
from irona.contract import MissingInput
from irona.docs import find_kicad_cli
from tests.helpers import REPO, drop_symbol_drawings, ProjectTestCase


def run_cli(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main([str(a) for a in args])
    return code, out.getvalue()


def lines(text):
    return [json.loads(l) for l in text.splitlines() if l.startswith("{")]


class TestReview(ProjectTestCase):
    def test_summary_is_short_and_says_what_the_board_is(self):
        code, out = run_cli("review", self.project_dir, "--summary")
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual((data["parts"]["total"], data["parts"]["by_prefix"]["C"], data["layers"]), (11, 5, 2))
        self.assertIn("VIN", data["supply_nets"])
        self.assertLess(len(out), 3000)

    def test_one_check_runs_alone(self):
        code, out = run_cli("review", self.project_dir, "--check", "hot-loop")
        data = json.loads(out)
        self.assertEqual((code, list(data)), (0, ["check", "result"]))
        self.assertIn("findings", data["result"])

    def test_an_unknown_check_is_refused(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            main(["review", str(self.project_dir), "--check", "nonsense"])


ROWS = [{"Reference": "R1", "Value": "10k", "Footprint": "L:R_0805", "LCSC": "C123", "MPN": "RC-10K", "Manufacturer": "Yageo"},
        {"Reference": "R10", "Value": "10k", "Footprint": "L:R_0805", "LCSC": "C123", "MPN": "RC-10K", "Manufacturer": "Yageo"},
        {"Reference": "R2", "Value": "10k", "Footprint": "L:R_0805", "LCSC": "", "MPN": "", "Manufacturer": ""}]


class TestBom(ProjectTestCase):
    def write(self, *args):
        with mock.patch.object(bom, "read_parts", lambda project: [dict(r) for r in ROWS]):
            code, out = run_cli("bom", self.project_dir, *args)
        files = sorted((self.project_dir / "irona-out" / "bom").glob("*.csv"))
        return code, lines(out), list(csv.reader(files[0].read_text().splitlines())) if files else None

    def test_jlcpcb_groups_like_parts_and_names_the_ones_without_a_number(self):
        code, found, table = self.write("--fab", "jlcpcb")
        self.assertEqual(table[0], ["Comment", "Designator", "Footprint", "LCSC Part #"])
        self.assertIn(["10k", "R1,R10", "R_0805", "C123"], table)
        self.assertIn(["10k", "R2", "R_0805", ""], table)
        self.assertEqual([(f["ref"], f["code"]) for f in found if f["code"] == "BOM_NO_PART_NUMBER"],
                         [("R2", "BOM_NO_PART_NUMBER")])
        self.assertEqual(code, 0)

    def test_pcbway_and_generic_columns(self):
        _, _, table = self.write("--fab", "pcbway")
        self.assertEqual(table[0][:4], ["Item #", "Designator", "Qty", "Manufacturer"])
        shutil.rmtree(self.project_dir / "irona-out")
        _, _, table = self.write()  # the project's own fab pack names no BOM format
        self.assertEqual(table[0], ["Designator", "Qty", "Value", "Footprint", "Manufacturer", "MPN", "LCSC"])

    def test_dry_run_writes_nothing(self):
        _, _, table = self.write("--dry-run")
        self.assertIsNone(table)

    def test_real_export_leaves_out_nothing_that_is_fitted(self):
        if not find_kicad_cli():
            self.skipTest("kicad-cli is not available")
        refs = sorted(r["Reference"] for r in bom.read_parts(self.project_dir))
        self.assertEqual(refs, ["C1", "C2", "C3", "C4", "C5", "J1", "J2", "L1", "R1", "R2", "U1"])


class TestSpice(ProjectTestCase):
    def test_no_ngspice_is_exit_10(self):
        with mock.patch.object(spice.shutil, "which", lambda name: None):
            code, out = run_cli("spice", self.project_dir)
        self.assertEqual((code, lines(out)[0]["code"]), (10, "MISSING_INPUT"))

    def test_failures_and_warnings_become_findings(self):
        report = {"simulation_results": [
            {"reference": "R1/R2", "subcircuit_type": "voltage_divider", "status": "fail", "note": "ratio off"},
            {"reference": "C1", "subcircuit_type": "decoupling", "status": "warn", "note": "high Z"},
            {"reference": "L1", "subcircuit_type": "lc_filter", "status": "skip", "note": "no model"},
            {"reference": "C2", "subcircuit_type": "decoupling", "status": "pass"}], "summary": {"total": 4}}
        found = spice.findings_of(report)
        self.assertEqual([(f["ref"], f["code"], f["bucket"]) for f in found], [
            ("R1/R2", "SPICE_FAIL", "your_call"), ("C1", "SPICE_WARN", "suggested"), ("L1", "SPICE_SKIPPED", "suggested")])

    def test_sample_runs_in_ngspice(self):
        if not shutil.which("ngspice"):
            self.skipTest("ngspice is not installed")
        code, out = run_cli("spice", self.project_dir, "--out", self.project_dir / "s.json")
        data = json.loads((self.project_dir / "s.json").read_text())["data"]
        self.assertEqual(code, 0, out)
        self.assertGreaterEqual(data["summary"]["total"], 1)


class TestSchEdit(ProjectTestCase):
    def setUp(self):
        super().setUp()
        if not find_kicad_cli():
            self.skipTest("kicad-cli is not available")
        self.sch = self.project_dir / f"{self.project_dir.name}.kicad_sch"
        self.sch = self.sch if self.sch.exists() else next(self.project_dir.glob("*.kicad_sch"))
        self.before = self.sch.read_text()

    def netlist(self):
        return {c["ref"]: c for c in circuit.export(self.sch)["components"]}

    def edit(self, *args):
        code, out = run_cli("sch", "edit", self.project_dir, *args)
        return code, lines(out)

    def test_set_value_changes_one_line_and_keeps_a_copy(self):
        code, found = self.edit("set-value", "R1", "47k")
        self.assertEqual(code, 0, found)
        changed = [(a, b) for a, b in zip(self.before.splitlines(), self.sch.read_text().splitlines()) if a != b]
        self.assertEqual(len(changed), 1)
        self.assertEqual(self.netlist()["R1"]["value"], "47k")
        kept = list((self.project_dir / "irona-out" / "sch-backup").rglob("*.kicad_sch"))
        self.assertEqual(kept[0].read_text(), self.before)
        self.assertIn('"47k"', (self.project_dir / "circuit.json").read_text())

    def test_set_footprint_and_dry_run(self):
        self.edit("set-footprint", "R1", "Irona_Footprints:C_0805", "--dry-run")
        self.assertEqual(self.sch.read_text(), self.before)
        self.edit("set-footprint", "R1", "Irona_Footprints:C_0805")
        self.assertEqual(self.netlist()["R1"]["footprint"], "Irona_Footprints:C_0805")

    def test_add_a_part_then_it_is_in_the_netlist_on_its_nets(self):
        code, found = self.edit("add-part", "C9", "Device:C", "--value", "1uF",
                                "--footprint", "Irona_Footprints:C_0805", "--pin", "1=VIN", "--pin", "2=GND")
        self.assertEqual(code, 0, found)
        c9 = self.netlist()["C9"]
        self.assertEqual({k: v.rsplit("/", 1)[-1] for k, v in c9["pins"].items()}, {"1": "VIN", "2": "GND"})

    def test_a_duplicate_reference_or_unknown_part_changes_nothing(self):
        for args, code_name in ((("add-part", "R1", "Device:R", "--pin", "1=VIN", "--pin", "2=GND"), "SCH_REF_TAKEN"),
                                (("set-value", "R99", "1k"), "SCH_NO_SUCH_PART")):
            _, found = self.edit(*args)
            self.assertEqual(found[0]["code"], code_name)
        self.assertEqual(self.sch.read_text(), self.before)

    def test_a_wired_pin_is_refused_and_a_labelled_pin_moves(self):
        self.edit("add-part", "R9", "Device:R", "--value", "0R", "--pin", "1=VIN", "--pin", "2=GND")
        code, found = self.edit("connect", "R9", "2", "FB")
        self.assertEqual(code, 0, found)
        self.assertEqual(self.netlist()["R9"]["pins"]["2"].rsplit("/", 1)[-1], "FB")
        text = self.sch.read_text()
        _, found = self.edit("connect", "R1", "1", "GND")
        self.assertEqual(found[0]["code"], "SCH_PIN_WIRED")
        self.assertEqual(self.sch.read_text(), text)

    def test_an_open_schematic_is_left_alone(self):
        (self.project_dir / f"~{self.sch.name}.lck").write_text("")
        _, found = self.edit("set-value", "R1", "47k")
        self.assertEqual(found[0]["code"], "SCH_OPEN_IN_KICAD")
        self.assertEqual(self.sch.read_text(), self.before)

    def test_sync_carries_the_model_into_the_schematic(self):
        model = self.project_dir / "circuit.toml"
        shutil.copy2(REPO / "projects" / "buck_12v_3v3" / "circuit.toml", model)
        text = model.read_text().replace('value = "40.2k"', 'value = "45.3k"')
        model.write_text(text + '''
[[part]]
ref = "C9"
symbol = "Device:C"
value = "1uF"
footprint = "Irona_Footprints:C_0805"
pins = { 1 = "VIN", 2 = "GND" }
''')
        code, out = run_cli("sch", "sync", self.project_dir)
        self.assertEqual(code, 0, out)
        got = self.netlist()
        self.assertEqual((got["R1"]["value"], got["C9"]["value"]), ("45.3k", "1uF"))
        _, out = run_cli("sch", "sync", self.project_dir)
        self.assertEqual([f["code"] for f in lines(out)], ["SCH_IN_SYNC"])

    def test_parts_on_a_second_sheet_can_be_edited_and_added(self):
        model = self.project_dir / "circuit.toml"
        text = (REPO / "projects" / "buck_12v_3v3" / "circuit.toml").read_text()
        for ref in ("R1", "R2", "J2"):
            text = text.replace(f'ref = "{ref}"', f'ref = "{ref}"\nsheet = "out"')
        model.write_text(text.replace("notes.main", "notes.out"))
        code, out = run_cli("sch", "build", self.project_dir, "--force")
        self.assertEqual(code, 0, out)
        code, found = self.edit("set-value", "R1", "47k")
        self.assertEqual(code, 0, found)
        code, found = self.edit("add-part", "C9", "Device:C", "--sheet", "out", "--pin", "1=VIN", "--pin", "2=GND")
        self.assertEqual(code, 0, found)
        got = self.netlist()
        self.assertEqual((got["R1"]["value"], got["C9"]["value"]), ("47k", "C"))


class TestSchEditSafety(ProjectTestCase):
    """Ordinary hand-drawn sheets: local and hierarchical labels, odd parts, CRLF."""

    def setUp(self):
        super().setUp()
        if not find_kicad_cli():
            self.skipTest("kicad-cli is not available")
        shutil.copy2(REPO / "projects" / "buck_12v_3v3" / "circuit.toml", self.project_dir / "circuit.toml")

    def two_sheets(self):
        model = self.project_dir / "circuit.toml"
        text = model.read_text()
        for ref in ("R1", "R2", "J2"):
            text = text.replace(f'ref = "{ref}"', f'ref = "{ref}"\nsheet = "out"')
        model.write_text(text.replace("notes.main", "notes.out"))
        code, out = run_cli("sch", "build", self.project_dir, "--force")
        self.assertEqual(code, 0, out)
        return self.project_dir / f"{self.sch.stem}-main.kicad_sch", self.project_dir / f"{self.sch.stem}-out.kicad_sch"

    def localise(self, path, net, kind="label"):
        """Turns the sheet's global labels of `net` into local or hierarchical ones."""
        def swap(m):
            shape = m.group(2) if kind == "hierarchical_label" else ""
            return f'({kind} "{net}"{shape}'
        path.write_text(re.sub(rf'\(global_label "({net})"(\s*\(shape \w+\))', swap, path.read_text()))

    def codes(self, *args):
        code, out = run_cli(*args)
        return [f["code"] for f in lines(out)]

    def nets(self):
        return {f"{c['ref']}.{k}": v for c in circuit.export(self.sch)["components"] for k, v in c["pins"].items()}

    def edit(self, *args):
        return self.codes("sch", "edit", self.project_dir, *args)

    def splice(self, lib, instance):
        text = self.sch.read_text()
        text = text.replace("(lib_symbols", "(lib_symbols\n" + lib, 1)
        end = text.rfind("(sheet_instances")
        self.sch.write_text(text[:end] + instance + "\n" + text[end:])

    def test_adding_to_a_local_net_joins_that_net(self):
        self.localise(self.sch, "FB")
        self.assertEqual(self.edit("add-part", "R9", "Device:R", "--pin", "1=FB", "--pin", "2=GND"), ["SCH_CHANGE"])
        nets = self.nets()
        self.assertEqual(nets["R9.1"], nets["R1.2"])

    def test_a_net_local_to_another_sheet_is_refused_not_split(self):
        main, out = self.two_sheets()
        self.localise(out, "FB")
        self.localise(main, "FB")
        before = main.read_text()
        self.assertEqual(self.edit("add-part", "R9", "Device:R", "--sheet", "out", "--pin", "1=BOOT", "--pin", "2=GND"),
                         ["SCH_CHANGE"])
        self.assertEqual(self.edit("add-part", "R8", "Device:R", "--pin", "1=FB", "--pin", "2=GND"), ["SCH_NET_LOCAL"])
        self.assertEqual(self.edit("add-part", "R8", "Device:R", "--sheet", "main", "--pin", "1=FB", "--pin", "2=GND"),
                         ["SCH_CHANGE"])
        nets = self.nets()
        self.assertEqual(nets["R8.1"], nets["U1.4"])
        self.localise(main, "VOUT_3V3")
        self.localise(out, "VOUT_3V3")
        self.localise(main, "SW_NODE")
        self.assertEqual(self.edit("add-part", "R7", "Device:R", "--sheet", "out", "--pin", "1=SW_NODE",
                                   "--pin", "2=GND"), ["SCH_NET_LOCAL"])

    def test_a_hierarchical_label_is_not_renamed(self):
        self.edit("add-part", "R9", "Device:R", "--pin", "1=FB", "--pin", "2=GND")
        self.sch.write_text(re.sub(r'\(global_label "FB"', '(hierarchical_label "FB"', self.sch.read_text()))
        before = self.sch.read_text()
        self.assertEqual(self.edit("connect", "R9", "1", "BOOT"), ["SCH_PIN_WIRED"])
        self.assertEqual(self.sch.read_text(), before)

    def test_parts_on_a_sheet_used_twice_are_refused(self):
        _, out = self.two_sheets()
        text = self.sch.read_text()
        blocks = [m.start() for m in re.finditer(r"\(sheet\n", text)]
        start = blocks[-1]  # the sheet box of `out`, written after `main`
        depth, end = 0, start
        for end in range(start, len(text)):
            depth += {"(": 1, ")": -1}.get(text[end], 0)
            if not depth:
                break
        copy = re.sub(r'\(uuid "[^"]+"\)', '(uuid "11111111-2222-3333-4444-555555555555")', text[start:end + 1], count=1)
        copy = copy.replace('"Sheetname" "out"', '"Sheetname" "again"')
        self.sch.write_text(text[:start] + copy + "\n" + text[start:])
        for args in (("set-value", "R1", "1k"), ("set-field", "R1", "MPN", "x"),
                     ("add-part", "C9", "Device:C", "--sheet", "out", "--pin", "1=VIN", "--pin", "2=GND")):
            self.assertEqual(self.edit(*args), ["SCH_SHARED_SHEET"], args)

    def test_reference_and_bad_net_names_are_refused(self):
        before = self.sch.read_text()
        self.assertEqual(self.edit("set-field", "R1", "Reference", "R2"), ["SCH_RESERVED_FIELD"])
        self.assertEqual(self.edit("connect", "R1", "1", "nc"), ["SCH_BAD_NET"])
        self.assertEqual(self.edit("add-part", "R9", "Device:R", "--pin", "1=VIN", "--pin", "2"), ["SCH_BAD_PIN"])
        self.assertEqual(self.sch.read_text(), before)

    def test_mounting_holes_and_multi_unit_parts_do_not_block_edits(self):
        head = '(uuid "%s") (property "Reference" "%s" (at %s 0)) (property "Value" "v" (at %s 0))'
        self.splice('(symbol "t:Hole" (symbol "Hole_0_1" (circle (center 0 0) (radius 1.27) '
                    '(stroke (width 0)) (fill (type none)))))',
                    '(symbol (lib_id "t:Hole") (at 200 20 0) (unit 1) ' +
                    head % ("aaaaaaaa-0000-0000-0000-000000000001", "H1", "200 16", "200 24") + ")")
        pin = '(pin passive line (at 0 %s %s) (length 2.54) (name "~") (number "%s"))'
        self.splice('(symbol "t:Dual" (symbol "Dual_1_1" %s %s) (symbol "Dual_2_1" %s %s))' % (
                        pin % ("3.81", "270", "1"), pin % ("-3.81", "90", "2"),
                        pin % ("3.81", "270", "3"), pin % ("-3.81", "90", "4")),
                    '(symbol (lib_id "t:Dual") (at 220 20 0) (unit 1) ' +
                    head % ("aaaaaaaa-0000-0000-0000-000000000002", "U7", "220 16", "220 24") + ")")
        self.assertEqual(self.edit("add-part", "R9", "Device:R", "--pin", "1=VIN", "--pin", "2=GND"), ["SCH_CHANGE"])
        self.assertEqual(self.edit("connect", "R9", "2", "FB"), ["SCH_CHANGE"])
        self.assertEqual(self.edit("connect", "U7", "1", "FB"), ["SCH_CHANGE"])

    def test_crlf_sheets_stay_crlf(self):
        self.sch.write_bytes(self.sch.read_bytes().replace(b"\n", b"\r\n"))
        before = self.sch.read_bytes()
        self.assertEqual(self.edit("set-value", "R1", "47k"), ["SCH_CHANGE"])
        self.assertEqual(self.sch.read_bytes(), before.replace(b'"40.2k"', b'"47k"'))

    def test_sync_settles_on_a_field_with_a_line_break(self):
        model = self.project_dir / "circuit.toml"
        model.write_text(model.read_text().replace('ref = "R1"', 'ref = "R1"\nfields = { Note = "a\\nb" }'))
        self.codes("sch", "sync", self.project_dir)
        self.assertEqual(self.codes("sch", "sync", self.project_dir), ["SCH_IN_SYNC"])

    def test_review_without_a_board_is_exit_10(self):
        self.pcb.unlink()
        code, out = run_cli("review", self.project_dir, "--summary")
        self.assertEqual((code, lines(out)[0]["code"]), (10, "MISSING_INPUT"))


class TestUnreadableSchematic(ProjectTestCase):
    def setUp(self):
        super().setUp()
        drop_symbol_drawings(self.sch)  # KiCad then reads no pins from it

    def test_editing_and_the_bom_say_so_instead_of_guessing(self):
        if not find_kicad_cli():
            self.skipTest("kicad-cli is not available")
        before = self.sch.read_text()
        for args in (("sch", "edit", self.project_dir, "set-value", "R1", "12k"),
                     ("sch", "edit", self.project_dir, "add-part", "C9", "Device:C", "--pin", "1=GND", "--pin", "2=GND"),
                     ("bom", self.project_dir)):
            code, out = run_cli(*args)
            self.assertEqual([f["code"] for f in lines(out)], ["SCH_UNREADABLE"], (args, out))
            self.assertEqual(code, 0)
        self.assertEqual(self.sch.read_text(), before)


if __name__ == "__main__":
    unittest.main()
