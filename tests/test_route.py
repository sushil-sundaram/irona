import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from irona.contract import MissingInput
from irona.route import commands, exchange, select, tools

SAMPLES = Path(__file__).resolve().parent.parent / "projects"

BOARD = """(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
 (footprint "R" (layer "F.Cu") (at 10 10) (property "Reference" "R1")
  (pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu") (net "A"))
  (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu") (net "GND")))
 (footprint "R" (layer "F.Cu") (at 20 10) (property "Reference" "R2")
  (pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu") (net "A"))
  (pad "2" thru_hole circle (at 1 0) (size 1 1) (drill 0.6) (layers "*.Cu") (net "GND")))
 (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
%s)"""


class RouterEnv(unittest.TestCase):
    def test_callers_python_settings_do_not_reach_the_routers(self):
        """KiCad's Flatpak sets PYTHONPATH to its own packages, which the routers' Python cannot import."""
        with tempfile.TemporaryDirectory() as other:
            (Path(other) / "numpy.py").write_text("raise ImportError('built for another Python')")
            with mock.patch.dict(os.environ, {"PYTHONPATH": other, "PYTHONHOME": other, "KEPT": "1"}):
                r = subprocess.run([sys.executable, "-c",
                                    "import os, sys; "
                                    "print(sys.argv[1] in sys.path, os.environ['KEPT'])", other],
                                   env=tools.env(), capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "False 1"), r.stderr)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def board(self, extra="", name="b.kicad_pcb"):
        path = self.dir / name
        path.write_text(BOARD % extra)
        return path


class TestSelect(unittest.TestCase):
    components = [{"ref": "C2", "pins": {"1": "VIN", "2": "GND"}}, {"ref": "L1", "pins": {"1": "SW", "2": "VOUT"}},
                  {"ref": "U1", "pins": {"1": "VIN", "2": "SENSE", "3": "LED"}}]

    def test_current_hot_loop_and_listed_nets_but_never_zone_nets(self):
        nets = select.critical_nets(self.components, {"LED": 1.5, "SENSE": 0.1, "GND": 3.0}, ["C2"],
                                    {"GND"}, ["SENSE", "NOPE"])
        self.assertEqual(sorted(nets), ["LED", "SENSE", "VIN"])

    def test_width_follows_ipc2221(self):
        self.assertAlmostEqual(select.width_for(2.0, 10, 1.0), 0.78, delta=0.02)
        self.assertLess(select.width_for(2.0, 10, 2.0), 0.4)
        self.assertEqual(select.width_for(0, 10, 1.0), 0.0)

    def test_settings(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        self.assertEqual(select.load_settings(d)["orthoroute_above"], 500)
        (d / "routing.toml").write_text('critical = "VIN"\nspeed = 1\n')
        with self.assertRaises(select.SettingsError) as e:
            select.load_settings(d)
        self.assertEqual(len(e.exception.problems), 2)


class TestExchange(Tmp):
    def test_new_copper_is_only_what_the_router_added(self):
        old = '(segment (start 1 1) (end 2 1) (width 0.2) (layer "F.Cu") (net "A"))'
        new = old + ('(segment (start 2 1) (end 3 1) (width 0.5) (layer "F.Cu") (net "A"))'
                     '(via (at 3 1) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "A"))')
        got = exchange.new_copper(self.board(old, "a.kicad_pcb"), self.board(new, "b.kicad_pcb"))
        self.assertEqual([(t["net"], t["start"], t["width"]) for t in got["tracks"]], [("A", [2, 1], 0.5)])
        self.assertEqual([(v["net"], v["at"], v["layers"]) for v in got["vias"]], [("A", [3, 1], ["F.Cu", "B.Cu"])])

    def test_orthoroute_files(self):
        exchange.write_orp(self.board(), ["A"], 4, {"clearance": 0.2, "track_width": 0.25,
                                                     "via_diameter": 0.6, "via_drill": 0.3}, self.dir / "t.ORP")
        with gzip.open(self.dir / "t.ORP", "rt") as f:
            orp = json.load(f)
        self.assertEqual([n["name"] for n in orp["nets"]], ["A"])
        self.assertEqual(len(orp["pads"]), 4)  # other nets' pads are obstacles
        self.assertEqual(orp["board"]["layer_count"], 4)
        self.assertEqual({p["drill_size"] for p in orp["pads"]}, {0, 0.6})
        track = {"layer": "In1.Cu", "start": {"x": 1, "y": 2}, "end": {"x": 3, "y": 2}, "width": 0.24}
        via = {"position": {"x": 1, "y": 2}, "from_layer": "F.Cu", "to_layer": "In1.Cu", "diameter": 0.4,
               "drill": 0.15}
        with gzip.open(self.dir / "t.ORS", "wt") as f:
            json.dump({"geometry": {"by_net": {"A": {"tracks": [track], "vias": [via]}}}}, f)
        got = exchange.read_ors(self.dir / "t.ORS", {"A": 0.3}, {"via_diameter": 0.6, "via_drill": 0.3})
        self.assertEqual(got["tracks"][0]["width"], 0.3)  # the board's rules, not the router's
        self.assertEqual((got["vias"][0]["size"], got["vias"][0]["drill"]), (0.6, 0.3))


class TestCustomRules(unittest.TestCase):
    def test_a_result_that_breaks_more_of_the_projects_own_rules_is_refused(self):
        custom = {"message": "Clearance violation (rule 'HV_to_PE' clearance 4.0000 mm; actual 2.2 mm)"}
        usual = {"message": "Clearance violation (netclass 'Default' clearance 0.2000 mm; actual 0.1 mm)"}
        self.assertEqual(commands._rules_broken([custom], [custom, usual]), [])
        (found,) = commands._rules_broken([], [custom, custom])
        self.assertEqual((found["code"], found["bucket"]), ("CUSTOM_RULES_BROKEN", "your_call"))
        self.assertIn("2 more places", found["message"])


class TestFreerouting(Tmp):
    """The router run itself, with Java stood in for."""

    def run_router(self, output="", open_nets=None, dsn="", **cfg):
        job = SimpleNamespace(work=self.dir, cfg={**select.DEFAULTS, **cfg}, edits=[], rules={"edge_clearance": 0.4},
                              check=lambda: ([], open_nets or {}))
        def edit(out, **spec):
            job.edits.append(out)
            if "dsn" in spec:
                Path(spec["dsn"]).write_text(dsn)

        job.edit = edit
        seen = {}

        def fake(cmd, **kw):
            seen.update(cmd=cmd, timeout=kw["timeout"])
            (self.dir / "board.ses").write_text("")
            return SimpleNamespace(returncode=0, stdout=output, stderr="")

        with mock.patch.object(commands.tools, "freerouting_jar", return_value="f.jar"), \
                mock.patch.object(commands.tools, "java", return_value="java"), \
                mock.patch.object(commands.subprocess, "run", fake):
            return commands._freerouting(job), seen, job

    def test_the_optimizer_is_off_unless_asked_for(self):
        _, seen, _ = self.run_router()
        self.assertIn("--router.optimizer.enabled=false", seen["cmd"])
        _, seen, _ = self.run_router(optimize=True)
        self.assertNotIn("--router.optimizer.enabled=false", seen["cmd"])

    def test_the_router_is_given_the_time_limit_and_stops_itself_first(self):
        failed, seen, job = self.run_router(time_limit_s=3725)
        self.assertIsNone(failed)
        self.assertIn("--router.job_timeout=01:02:05", seen["cmd"])
        self.assertGreater(seen["timeout"], 3725)
        self.assertIn("routed", job.edits)

    def test_a_run_that_timed_out_says_what_was_left(self):
        failed, _, _ = self.run_router("Job 'x' finished with state: TIMED_OUT", {"SDA": [1, 2], "SCL": [3, 4]})
        self.assertEqual([f["code"] for f in failed], ["ROUTER_TIMEOUT", "UNROUTED", "UNROUTED"])
        self.assertIn("2 nets", failed[0]["message"])

    def test_the_router_is_told_how_far_to_stay_from_the_board_edge(self):
        _, seen, _ = self.run_router()
        self.assertIn("--router.copper_to_edge_clearance_um=400", seen["cmd"])

    def test_no_signals_are_routed_on_a_plane_layer(self):
        self.run_router(dsn=self.dsn(("GND", "In1.Cu", 100), ("+3V3", '"Power plane"', 100)))
        kinds = dict(re.findall(r'\(layer ("[^"]*"|\S+)\s*\(type (\w+)\)', (self.dir / "board.dsn").read_text()))
        self.assertEqual(kinds, {"F.Cu": "signal", "In1.Cu": "power", '"Power plane"': "power", "B.Cu": "signal"})

    def test_outer_pours_and_small_inner_areas_are_still_routed_on(self):
        text = self.dsn(("GND", "F.Cu", 100), ("GND", "B.Cu", 100), ('"Net-(U1-X)"', "In1.Cu", 20))
        self.assertEqual(commands.keep_planes(text), text)

    def test_an_inner_layer_split_between_two_planes_is_a_plane(self):
        text = commands.keep_planes(self.dsn(("GND", "In1.Cu", 40), ("+3V3", "In1.Cu", 40)))
        self.assertIn("(layer In1.Cu\n      (type power)", text)

    @staticmethod
    def dsn(*planes):
        """A cut-down KiCad DSN of a 100 x 100 board; each plane is (net, layer, percent of the board's width)."""
        layers = "".join(f"    (layer {n}\n      (type signal)\n    )\n"
                         for n in ("F.Cu", "In1.Cu", '"Power plane"', "B.Cu"))
        areas = "".join(f"    (plane {net} (polygon {layer} 0  0 0  {w} 0  {w} -100\n            0 -100  0 0))\n"
                        for net, layer, w in planes)
        return (f"(pcb x\n  (structure\n{layers}    (boundary\n      (path pcb 0  100 -100  0 -100  0 0  100 0\n"
                f"            100 -100)\n    )\n{areas}  )\n)\n")

    def test_four_layers_without_planes_are_pointed_out(self):
        job = SimpleNamespace(layers=4, zone_nets=set())
        self.assertEqual([f["code"] for f in commands._no_planes(job)], ["NO_PLANES"])
        self.assertEqual(commands._no_planes(SimpleNamespace(layers=4, zone_nets={"GND"})), [])
        self.assertEqual(commands._no_planes(SimpleNamespace(layers=2, zone_nets=set())), [])


class TestViasInUnpouredAreas(unittest.TestCase):
    """A via where the pour is forbidden never meets its plane, so the router must be told not to put one there."""

    def cut(self, area_layers, planes):
        with mock.patch.dict(sys.modules, {"pcbnew": mock.MagicMock()}):
            from irona.route import kicad_script
        return kicad_script.nets_cut_off((0, 0, 10, 10), set(area_layers), planes)

    def test_a_net_whose_every_plane_is_cut_out_there_is_cut_off(self):
        planes = [("GND", {1}, (-5, -5, 20, 20)), ("+3V3", {2}, (-5, -5, 20, 20))]
        self.assertEqual(self.cut({0, 1, 2, 3}, planes), {"GND", "+3V3"})

    def test_a_net_with_a_plane_left_on_another_layer_is_not(self):
        planes = [("GND", {0}, (-5, -5, 20, 20)), ("GND", {2}, (-5, -5, 20, 20))]
        self.assertEqual(self.cut({0}, planes), set())

    def test_a_plane_that_is_elsewhere_does_not_count(self):
        self.assertEqual(self.cut({1}, [("GND", {1}, (30, 30, 40, 40))]), set())


class TestEdgeClearance(Tmp):
    PRO = {"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.3}}}}
    DRU = ('(version 1)\n(rule "a"\n\t(constraint edge_clearance (min 0.2mm)))\n'
           '(rule "b"\n\t(constraint edge_clearance (min 0.4mm)))\n')

    def test_kicads_own_default_without_a_project_setting(self):
        self.assertEqual(commands.edge_clearance({}, ""), 0.5)
        self.assertEqual(commands.edge_clearance(self.PRO, ""), 0.3)

    def test_custom_rules_replace_the_project_setting_and_the_widest_counts(self):
        self.assertEqual(commands.edge_clearance(self.PRO, self.DRU), 0.4)

    def test_the_critical_router_keeps_the_same_distance(self):
        d = self.dir / "buck_12v_3v3"
        shutil.copytree(SAMPLES / "buck_12v_3v3", d, ignore=shutil.ignore_patterns("irona-out"))
        (d / "buck_12v_3v3.kicad_dru").write_text(self.DRU)
        seen = []

        def fake(cmd, **kw):
            seen.extend(cmd)
            raise commands.subprocess.TimeoutExpired(cmd, 1)

        with mock.patch.object(commands.tools, "krt_script", return_value="krt.py"), \
                mock.patch.object(commands.tools, "python", return_value="python"), \
                mock.patch.object(commands.Job, "edit"), \
                mock.patch.object(commands, "_custom_rules_before", return_value=[]), \
                mock.patch.object(commands.subprocess, "run", fake):
            commands.route_critical(d, force=True)
        self.assertEqual(seen[seen.index("--board-edge-clearance") + 1], "0.4")


class TestCommands(Tmp):
    def sample(self):
        d = self.dir / "with space" / "buck_12v_3v3"
        shutil.copytree(SAMPLES / "buck_12v_3v3", d, ignore=shutil.ignore_patterns("irona-out"))
        return d

    def test_tracks_are_not_overwritten_without_force(self):
        d = self.sample()
        pcb = d / "buck_12v_3v3.kicad_pcb"
        pcb.write_text(pcb.read_text().rstrip()[:-1]
                       + '(segment (start 1 1) (end 2 1) (width 0.2) (layer "F.Cu") (net "VIN")))\n')
        before = pcb.read_bytes()
        for run in (commands.route_critical, commands.route_auto):
            findings, _ = run(d)
            self.assertEqual([f["code"] for f in findings], ["BOARD_HAS_TRACKS"])
        self.assertEqual(pcb.read_bytes(), before)

    def test_missing_router_is_missing_input(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"IRONA_HOME": str(self.dir / "none")}):
            for find in (tools.krt_script, tools.freerouting_jar, tools.orthoroute_main):
                with self.assertRaises(MissingInput) as e:
                    find()
                self.assertIn("irona route install", str(e.exception))

    def test_orthoroute_needs_four_layers(self):
        from unittest import mock
        # refused before KiCad is needed, so it also works where KiCad is not installed
        with mock.patch.object(commands, "_kicad_python", side_effect=MissingInput("no KiCad")):
            findings, _ = commands.route_auto(self.sample(), router="orthoroute", force=True)
        self.assertEqual([f["code"] for f in findings], ["ROUTER_NEEDS_LAYERS"])

    def test_bad_download_is_refused(self):
        src = self.dir / "file"
        src.write_text("not the jar")
        with self.assertRaises(MissingInput):
            tools.download(src.as_uri(), "0" * 64, self.dir / "out" / "jar")
        self.assertFalse((self.dir / "out" / "jar").exists())

    def test_route_critical_then_auto(self):
        try:
            tools.krt_script(), tools.freerouting_jar()
        except MissingInput as e:
            self.skipTest(str(e))
        from irona.board import Board
        from irona.layout import commands as layout
        d = self.sample()
        layout.board_init(d, force=True)
        layout.place_board(d)
        pcb = d / "buck_12v_3v3.kicad_pcb"
        pro = (d / "buck_12v_3v3.kicad_pro").read_bytes()

        findings, data = commands.route_critical(d)
        self.assertEqual(data["nets"], ["SW_NODE", "VIN", "VOUT_3V3"])
        self.assertIn("ROUTED", [f["code"] for f in findings])
        critical = Board(pcb).tracks
        self.assertEqual({t["net_name"] for t in critical}, {"SW_NODE", "VIN", "VOUT_3V3"})
        self.assertGreaterEqual(max(t["width"] for t in critical if t["net_name"] == "SW_NODE"), 0.75)
        text = pcb.read_text()
        self.assertEqual(text.count("(locked yes)"), len(re.findall(r"\((?:segment|via)\s", text)))

        findings, data = commands.route_auto(d)
        self.assertEqual(data["router"], "freerouting")
        self.assertEqual([f for f in findings if f["bucket"] != "suggested"], [])
        self.assertGreaterEqual(min(t["width"] for t in Board(pcb).tracks), 0.25 - 1e-6)
        key = lambda t: (t["net_name"], t["start"], t["end"], t["width"])
        after = [key(t) for t in Board(pcb).tracks]
        for t in critical:
            self.assertIn(key(t), after)
        self.assertEqual((d / "buck_12v_3v3.kicad_pro").read_bytes(), pro)

    def test_orthoroute_then_freerouting_on_four_layers(self):
        try:
            tools.orthoroute_main(), tools.freerouting_jar()
        except MissingInput as e:
            self.skipTest(str(e))
        from irona.layout import commands as layout
        d = self.sample()
        toml = d / "board.toml"
        toml.write_text(toml.read_text().replace("layers = 2", "layers = 4"))
        layout.board_init(d, force=True)
        layout.place_board(d)
        findings, data = commands.route_auto(d, router="orthoroute")
        self.assertEqual(data["router"], "orthoroute")
        self.assertIn("ROUTED", [f["code"] for f in findings])
        self.assertTrue(data["written"])

    def test_bracketed_net_names_are_matched(self):
        ref = "Pad 1 [SW[1]] of R1 on F.Cu / Track [/BOOT[0]] on F.Cu, length 1 mm"
        self.assertEqual(commands.nets_in(ref, ["SW[1]", "/BOOT[0]", "SW", "BOOT"]), ["SW[1]", "/BOOT[0]"])

    def test_net_class_width_and_rerun_with_force(self):
        try:
            tools.krt_script(), tools.freerouting_jar()
        except MissingInput as e:
            self.skipTest(str(e))
        from irona.board import Board
        from irona.layout import commands as layout
        d = self.sample()
        layout.board_init(d, force=True)
        layout.place_board(d)
        pro = d / "buck_12v_3v3.kicad_pro"
        data = json.loads(pro.read_text())
        ns = data["net_settings"]
        ns["classes"].append({**ns["classes"][0], "name": "Power", "track_width": 1.2, "clearance": 0.4})
        ns["netclass_patterns"] = [{"netclass": "Power", "pattern": "VI*"}, {"netclass": "Power", "pattern": "FB"}]
        pro.write_text(json.dumps(data))
        self.assertEqual(commands.Job(d).width("VIN"), 1.2)
        self.assertEqual(commands.Job(d).width("BOOT"), 0.25)
        commands.route_critical(d)
        self.assertEqual(max(t["width"] for t in Board(d / "buck_12v_3v3.kicad_pcb").tracks
                             if t["net_name"] == "VIN"), 1.2)
        _, first = commands.route_auto(d)
        _, again = commands.route_auto(d, force=True)  # must not crash KiCad's Python
        self.assertEqual(again["nets"], first["nets"])


if __name__ == "__main__":
    unittest.main()
