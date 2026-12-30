import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from irona import build, circuit, cli
from irona.route import tools
from tests.helpers import SAMPLES


def _can_build() -> bool:
    from irona.docs import find_kicad_cli
    from irona.layout.commands import _kicad_python
    try:
        _kicad_python([])
        tools.krt_script(), tools.python(), tools.freerouting_jar(), tools.java()
    except Exception:
        return False
    return bool(find_kicad_cli())


class Temp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="irona_build_"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class Parts(Temp):
    def test_progress_is_replaced_whole(self):
        p = build.Progress(self.dir / "out" / "progress.json")
        p.write(step="layout", tried=2)
        state = json.loads(p.path.read_text())
        self.assertEqual((state["state"], state["step"], state["tried"]), ("running", "layout", 2))
        self.assertEqual(list(p.path.parent.iterdir()), [p.path])

    def test_publish_copies_what_changed_and_keeps_the_old_file(self):
        stage, project = self.dir / "stage", self.dir / "project"
        for folder, board in ((stage, "new"), (project, "old")):
            (folder / "libraries").mkdir(parents=True)
            (folder / "a.kicad_pcb").write_text(board)
            (folder / "libraries" / "same").write_text("x")
        (stage / "irona-out").mkdir()
        (stage / "irona-out" / "scratch").write_text("not copied")
        self.assertEqual(build.publish(stage, project), ["a.kicad_pcb"])
        self.assertEqual((project / "a.kicad_pcb").read_text(), "new")
        kept = next((project / "irona-out" / "build-backup").glob("*/a.kicad_pcb"))
        self.assertEqual(kept.read_text(), "old")
        self.assertFalse((project / "irona-out" / "scratch").exists())

    def test_loose_limits_and_switched_off_rules(self):
        pro, dru = self.dir / "a.kicad_pro", self.dir / "a.kicad_dru"
        pro.write_text(json.dumps({
            "board": {"design_settings": {"rules": {"min_clearance": 0.1, "min_track_width": 0.127},
                                          "rule_severities": {"silk_overlap": "ignore"},
                                          "drc_exclusions": ["clearance|1|2"]}},
            "net_settings": {"classes": [{"name": "Default", "clearance": 0.2, "via_drill": 0.15}]}}))
        dru.write_text('(rule a (constraint track_width (min 0.1mm)))\n(rule b (severity ignore))\n')
        found = build.loose_limits(pro, dru)
        self.assertEqual(sorted(f["code"] for f in found),
                         ["LIMIT_TOO_LOOSE"] * 3 + ["RULE_SWITCHED_OFF"])
        self.assertEqual(build._without_switched_off(pro), ["clearance|1|2"])
        self.assertNotIn("rule_severities", pro.read_text())

    def test_symbol_fields_come_with_the_netlist(self):
        net = ('(export (components (comp (ref "U1") (value "x") (footprint "a:b") (fields '
               '(field (name "Footprint") "a:b") (field (name "Datasheet") "u.pdf") (field (name "MPN"))))) (nets))')
        data = circuit.from_kicad_netlist(net)
        self.assertEqual(data["components"][0]["fields"], {"Datasheet": "u.pdf", "MPN": ""})

    def test_wrong_footprints_and_pins_are_said_by_name(self):
        from irona.schgen import symbols
        from irona.layout import footprints

        lib = self.dir / "mine.pretty"
        lib.mkdir()
        (lib / "R_0603.kicad_mod").write_text('(footprint "R_0603")')
        (self.dir / "fp-lib-table").write_text(
            f'(fp_lib_table (lib (name "mine")(type "KiCad")(uri "{lib.as_posix()}")))')
        with self.assertRaisesRegex(footprints.FootprintMissing, "close names: R_0603"):
            footprints.find("mine:R_063", self.dir)
        pin = lambda n, name: SimpleNamespace(number=n, name=name, at=(0, int(n)))  # noqa: E731
        sym = SimpleNamespace(lib_id="a:b", pins=[pin("1", "VIN"), pin("2", "GND")])
        with self.assertRaisesRegex(symbols.SymbolError, "the pins are 1 VIN, 2 GND"):
            symbols.resolve(sym, {"VOUT": "X", "1": "A", "2": "B"})

    def test_a_folder_with_nothing_to_build_from(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(build.MissingInput):
                build.build(self.dir)
        state = json.loads((self.dir / "irona-out" / "build" / "progress.json").read_text())
        self.assertEqual(state["state"], "failed")


@unittest.skipUnless(_can_build(), "needs KiCad and the routers (`irona route install`)")
class WholeRun(Temp):
    def setUp(self):
        super().setUp()
        self.project = self.dir / "buck"
        self.project.mkdir()
        sample = SAMPLES / "buck_12v_3v3"
        for name in ("circuit.toml", "board.toml", "placement.toml", "sim.toml", "fp-lib-table", "sym-lib-table"):
            shutil.copy2(sample / name, self.project / name)
        shutil.copytree(sample / "libraries", self.project / "libraries")
        model = self.project / "circuit.toml"  # a field the footprint does not have yet
        model.write_text(model.read_text().replace('value = "4.7uH"', 'value = "4.7uH"\nfields = { MPN = "X1" }'))

    def _sources(self):
        return {p.relative_to(self.project): p.read_bytes() for p in self.project.rglob("*")
                if p.is_file() and "irona-out" not in p.parts}

    def _build(self, *extra):
        out = self.dir / "result.json"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["build", str(self.project), "--candidates", "4", "--out", str(out), *extra])
        return code, json.loads(out.read_text())

    def test_search_carries_on_when_the_placer_leaves_parts_out(self):
        from irona.layout import explore, place

        real = place.place

        def leaves_one_out(*args, **kwargs):
            result = real(*args, **kwargs)
            del result.positions["R1"]
            result.unplaced.append("R1")
            return result

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self._build()  # draws the schematic and board
            with mock.patch.object(explore.place, "place", leaves_one_out):
                _, info = explore.run(self.project, candidates=3, jobs=2)
        self.assertGreaterEqual(info["complete"], 1)

    def test_circuit_to_factory_files_or_nothing(self):
        code, result = self._build()
        self.assertEqual((code, result["status"], result["data"]["finished"]), (0, "pass", True), result["findings"])
        self.assertTrue(list(Path(result["data"]["factory"]).glob("*_fab.zip")))

        sim = self.project / "sim.toml"
        sim.write_text(sim.read_text().replace("current_a = 2.0", "current_a = 2.0\nmax_drop_mv = 0.1"))
        before = self._sources()
        code, result = self._build()
        self.assertEqual((code, result["status"], result["data"]["finished"]), (0, "fail", False))
        self.assertIn("NO_LAYOUT", [f["code"] for f in result["findings"]])
        self.assertEqual(self._sources(), before)
        self.assertFalse((self.project / "irona-out" / "build" / "factory").exists())


if __name__ == "__main__":
    unittest.main()
