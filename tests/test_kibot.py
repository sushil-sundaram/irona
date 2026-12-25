import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from irona import kibot
from irona.cli import main
from irona.cli import main
from irona.docs import DocumentationGenerator
from tests.helpers import ProjectTestCase


def fake_run(returncode=0, stderr="", seen=None):
    """Stands in for subprocess.run: writes one output into the work folder, as KiBot would."""
    def run(cmd, **kw):
        if "inspect" in cmd or "info" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if seen is not None:
            seen.append(cmd)
        mount = next((c for c in cmd if c.endswith(":/work:Z")), None)
        work = Path(mount[: -len(":/work:Z")]) if mount else Path(kw["cwd"])
        if not mount:
            work = Path(kw["cwd"])
        else:
            work = work / Path(cmd[cmd.index("-w") + 1]).relative_to("/work")
        out = work / cmd[cmd.index("-d") + 1]
        (out / "ibom").mkdir(parents=True, exist_ok=True)
        (out / "ibom" / "x-ibom.html").write_text("<html>")
        return subprocess.CompletedProcess(cmd, returncode, "", stderr)
    return run


def which(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


class TestRunner(ProjectTestCase):
    def run_with(self, tools, run):
        out = self.project_dir / "irona-out" / "docs"
        out.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(kibot.shutil, "which", which(*tools)), mock.patch.object(kibot.subprocess, "run", run):
            return kibot.run(self.project_dir, out)

    def test_local_kibot_is_used_when_on_path(self):
        seen = []
        got = self.run_with(["kibot", "docker"], fake_run(seen=seen))
        self.assertEqual([p.name for p in got.files], ["x-ibom.html"])
        self.assertEqual((got.skipped, got.failed), (None, None))
        self.assertEqual(seen[0][0], "/usr/bin/kibot")

    def test_container_never_pulls_and_has_no_network(self):
        seen = []
        self.run_with(["docker"], fake_run(seen=seen))
        for flag in ("--pull=never", "--network=none", kibot.IMAGE):
            self.assertIn(flag, seen[0])

    def test_rootless_docker_is_not_given_a_user_that_cannot_write(self):
        for options, expected in ((b"[name=seccomp name=rootless]", False), (b"[name=seccomp]", True)):
            seen = []
            inner = fake_run(seen=seen)

            def run(cmd, **kw):
                if "info" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, options, b"")
                return inner(cmd, **kw)

            self.run_with(["docker"], run)
            self.assertEqual("-u" in seen[-1], expected)

    def test_no_tool_is_a_skip_with_the_pull_command(self):
        got = self.run_with([], fake_run())
        self.assertIn("pull " + kibot.IMAGE, got.skipped)

    def test_a_stopped_docker_is_not_reported_as_a_missing_image(self):
        def run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 1, "", "Cannot connect to the Docker daemon. Is it running?")

        got = self.run_with(["docker"], run)
        self.assertIn("docker is installed but not running", got.skipped)
        self.assertNotIn("pull", got.skipped)

    def test_check_fails_when_an_output_was_not_made(self):
        out = self.project_dir / "out"
        for result, code in ((kibot.Result(), 0), (kibot.Result(skipped="KiBot was not found"), 1)):
            with mock.patch.object(kibot, "run", lambda *a: result), \
                    mock.patch.object(DocumentationGenerator, "_run_cli", lambda *a: True), \
                    mock.patch.object(DocumentationGenerator, "export_gerbers", lambda self: []), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["docs", str(self.project_dir), "--out", str(out), "--check"]), code)

    def test_check_fails_when_kicad_cli_fails(self):
        with mock.patch.object(kibot, "run", lambda *a: kibot.Result()), \
                mock.patch("irona.docs.find_kicad_cli", lambda: ["false"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["docs", str(self.project_dir), "--check"]), 1)

    def test_a_stopped_docker_is_not_reported_as_a_missing_image(self):
        def run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 1, "", "Cannot connect to the Docker daemon. Is it running?")

        got = self.run_with(["docker"], run)
        self.assertIn("docker is installed but not running", got.skipped)
        self.assertNotIn("pull", got.skipped)

    def test_check_fails_when_an_output_was_not_made(self):
        out = self.project_dir / "out"
        for result, code in ((kibot.Result(), 0), (kibot.Result(skipped="KiBot was not found"), 1)):
            with mock.patch.object(kibot, "run", lambda *a: result), \
                    mock.patch.object(DocumentationGenerator, "_run_cli", lambda *a: True), \
                    mock.patch.object(DocumentationGenerator, "export_gerbers", lambda self: []), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["docs", str(self.project_dir), "--out", str(out), "--check"]), code)

    def test_check_fails_when_kicad_cli_fails(self):
        with mock.patch.object(kibot, "run", lambda *a: kibot.Result()), \
                mock.patch("irona.docs.find_kicad_cli", lambda: ["false"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["docs", str(self.project_dir), "--check"]), 1)

    def test_missing_image_is_a_skip_and_nothing_else_runs(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, int("info" not in cmd), "", "no such image")

        got = self.run_with(["docker"], run)
        self.assertIn("docker pull", got.skipped)
        self.assertTrue(all("inspect" in c or "info" in c for c in calls))

    def test_a_failure_removes_older_outputs_and_says_why(self):
        self.run_with(["kibot"], fake_run())
        got = self.run_with(["kibot"], fake_run(returncode=7, stderr="INFO x\nERROR:Unknown import entry\n"))
        self.assertIn("Unknown import entry", got.failed)
        self.assertEqual(got.files, [])
        self.assertFalse((self.project_dir / "irona-out" / "docs" / "kibot").exists())


class TestReviewFindings(TestRunner):
    def test_a_projects_own_out_folder_is_not_published(self):
        (self.project_dir / "out").mkdir()
        (self.project_dir / "out" / "old-ibom.html").write_text("old")
        got = self.run_with(["kibot"], fake_run())
        self.assertEqual([p.name for p in got.files], ["x-ibom.html"])

    def test_a_kibot_folder_irona_did_not_make_is_left_alone(self):
        mine = self.project_dir / "kibot" / "my.kibot.yaml"
        mine.parent.mkdir()
        mine.write_text("mine")
        with mock.patch.object(kibot.shutil, "which", which("kibot")), \
                mock.patch.object(kibot.subprocess, "run", fake_run()):
            got = kibot.run(self.project_dir, self.project_dir)
        self.assertEqual(mine.read_text(), "mine")
        self.assertIn("not made by Irona", got.failed)

    def test_timeout_and_interrupt_remove_the_container(self):
        for error in (subprocess.TimeoutExpired("docker", 1), KeyboardInterrupt()):
            calls = []

            def run(cmd, **kw):
                calls.append(cmd)
                if "run" in cmd:
                    raise error
                return subprocess.CompletedProcess(cmd, 0, "", "")

            try:
                self.run_with(["docker"], run)
            except KeyboardInterrupt:
                pass
            name = next(c for c in calls if "run" in c)
            name = name[name.index("--name") + 1]
            self.assertEqual(calls[-1][1:], ["rm", "-f", name])

    def test_dangling_link_and_read_only_project_still_run(self):
        (self.project_dir / "gone").symlink_to("/nowhere/at/all")
        out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, out, True)
        os.chmod(self.project_dir, 0o555)
        try:  # restored before tearDown removes the folder
            with mock.patch.object(kibot.shutil, "which", which("kibot")), \
                    mock.patch.object(kibot.subprocess, "run", fake_run()):
                got = kibot.run(self.project_dir, out)
        finally:
            os.chmod(self.project_dir, 0o755)
        self.assertIsNone(got.failed, got.failed)

    def test_a_copy_error_is_a_failure_not_a_crash(self):
        with mock.patch.object(kibot.shutil, "copytree", side_effect=OSError("disk full")):
            got = self.run_with(["kibot"], fake_run())
        self.assertIn("disk full", got.failed)

    def test_sheets_and_models_outside_the_project_are_copied_along(self):
        (self.project_dir.parent / "shared").mkdir()
        (self.project_dir.parent / "shared" / "sub.kicad_sch").write_text("(kicad_sch)")
        (self.project_dir.parent / "shared" / "part.step").write_text("step")
        sch = next(self.project_dir.glob("*.kicad_sch"))
        sch.write_text(sch.read_text() + '(property "Sheetfile" "../shared/sub.kicad_sch")')
        pcb = next(self.project_dir.glob("*.kicad_pcb"))
        pcb.write_text(pcb.read_text() + '(model "${KIPRJMOD}/../shared/part.step")')
        found = []

        def run(cmd, **kw):
            here = Path(kw["cwd"])
            found.extend([(here / "../shared/sub.kicad_sch").is_file(), (here / "../shared/part.step").is_file()])
            return fake_run()(cmd, **kw)

        self.run_with(["kibot"], run)
        self.assertEqual(found, [True, True])

    def test_missing_models_are_reported(self):
        got = self.run_with(["kibot"], fake_run(stderr="WARNING:(W050) Missing 3D model for R1: x.step (kibot)\n"))
        self.assertIn("Missing 3D model for R1", " ".join(got.warnings))


class TestDocs(ProjectTestCase):
    def build(self, result):
        with mock.patch.object(kibot, "run", lambda project, out: result):
            return DocumentationGenerator(self.project_dir).build_all()

    def test_failure_is_listed_and_fails_the_check(self):
        out = self.build(kibot.Result(failed="boom"))
        self.assertEqual(out["failed"], ["KiBot: boom"])
        self.assertIn("boom", out["index"].read_text())
        from irona.cli import main
        with mock.patch.object(kibot, "run", lambda project, o: kibot.Result(failed="boom")):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["docs", str(self.project_dir), "--check"]), 1)
                self.assertEqual(main(["docs", str(self.project_dir)]), 0)

    def test_skip_is_not_a_failure(self):
        out = self.build(kibot.Result(skipped="no docker"))
        self.assertEqual(out["failed"], [])
        self.assertIn("KiBot outputs: no docker", out["skipped"])

    def test_design_notes_hold_the_sheet_notes(self):
        path = self.project_dir / "circuit.json"
        data = json.loads(path.read_text())
        data["notes"] = {"/": "Keep the hot loop short."}
        path.write_text(json.dumps(data))
        out = self.build(kibot.Result(skipped="x"))
        self.assertIn("Keep the hot loop short.", out["design_notes"].read_text())


class TestRealKiBot(ProjectTestCase):
    def test_sample_outputs(self):
        if not kibot.available():
            self.skipTest("neither KiBot nor its image is present")
        got = kibot.run(self.project_dir, self.project_dir / "irona-out")
        self.assertIsNone(got.failed, got.failed)
        self.assertEqual(sorted(p.suffix for p in got.files), [".html", ".png", ".png", ".step"])


if __name__ == "__main__":
    unittest.main()
