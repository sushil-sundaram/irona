import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from irona import preview
from irona.layout import background
from irona.route import tools
from tests.helpers import ProjectTestCase


class TestAcceptedFollowsUndo(ProjectTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.project_dir / "placement.toml"
        self.path.write_text("new\n")
        self.was, self.now = {"R1": (1.0, 2.0, 0)}, {"R1": (5.0, 2.0, 90)}

    def record(self, old="old\n"):
        return preview.Accepted(self.path, old, "new\n", self.was, self.now)

    def test_undo_restores_the_file_and_redo_brings_it_back(self):
        record = self.record()
        record.follow(self.now)
        self.assertEqual(self.path.read_text(), "new\n")
        record.follow(self.was)
        self.assertEqual(self.path.read_text(), "old\n")
        record.follow(self.now)
        self.assertEqual(self.path.read_text(), "new\n")

    def test_undo_removes_a_file_that_accept_made(self):
        record = self.record(old=None)
        record.follow(self.was)
        self.assertFalse(self.path.exists())
        record.follow(self.now)
        self.assertEqual(self.path.read_text(), "new\n")

    def test_a_file_edited_since_or_a_part_moved_elsewhere_is_left_alone(self):
        self.record().follow({"R1": (9.0, 9.0, 0)})
        self.assertEqual(self.path.read_text(), "new\n")
        self.path.write_text("mine\n")
        self.record().follow(self.was)
        self.assertEqual(self.path.read_text(), "mine\n")


class TestBackgroundSearch(ProjectTestCase):
    def wait(self):
        for _ in range(200):
            status = background.status(self.project_dir)
            if status.state != "running":
                return status
            time.sleep(0.05)
        self.fail("still running")

    def start(self, script):
        real = background.subprocess.Popen
        with mock.patch.object(background.subprocess, "Popen",
                               lambda command, **kw: real([sys.executable, "-c", script, "search"], **kw)):
            background.start(self.project_dir, 3, False)

    def test_nothing_started(self):
        self.assertEqual(background.status(self.project_dir).state, "none")

    def test_progress_then_stop(self):
        self.start("import time; print('PROGRESS routed 1 of 4 layouts', flush=True); time.sleep(60)")
        for _ in range(200):
            status = background.status(self.project_dir)
            if status.progress != "starting":
                break
            time.sleep(0.05)
        self.assertEqual((status.state, status.progress), ("running", "routed 1 of 4 layouts"))
        with self.assertRaises(RuntimeError):
            background.start(self.project_dir, 3, False)
        background.stop(self.project_dir)
        self.assertEqual(background.status(self.project_dir).state, "stopped")

    def test_a_crash_shows_its_last_line(self):
        self.start("raise SystemExit('no router here')")
        status = self.wait()
        self.assertEqual((status.state, status.progress), ("failed", "no router here"))

    def test_the_real_command_reports_what_is_missing(self):
        with mock.patch.dict(os.environ, {"IRONA_HOME": str(self.project_dir / "nothing")}):
            background.start(self.project_dir, 1, False)
        status = self.wait()
        self.assertEqual(status.state, "done", status.progress)
        self.assertTrue(status.findings)


class TestJava(ProjectTestCase):
    def test_the_runtime_beside_the_routers_comes_first(self):
        own = self.project_dir / "venv/lib/python3.13/site-packages/jdk4py/java-runtime/bin/java"
        own.parent.mkdir(parents=True)
        own.write_text("")
        with mock.patch.dict(os.environ, {"IRONA_HOME": str(self.project_dir)}), \
                mock.patch.object(tools.shutil, "which", return_value="/usr/bin/java"):
            self.assertEqual(tools.java(), str(own))
            own.unlink()
            self.assertEqual(tools.java(), "/usr/bin/java")


if __name__ == "__main__":
    unittest.main()
