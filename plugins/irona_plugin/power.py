"""Power copper tab: are the current paths of sim.toml wide enough, and the copper pours that would make them so."""

from irona import preview
from irona.kicad_ui import open_path
from irona.sim import current
from irona.sim.settings import SIM_FILE

from .changes import _Change

TEMPLATE = """# The current paths of this board, one [[load]] each: from the pad that supplies to the pad that draws.
# Write pads as REFERENCE.PAD (J1.1 is pad 1 of J1). Remove the leading # and set your own values.
#
# [[load]]
# from = "J1.1"
# to = "U1.3"
# current_a = 2.0
"""


class Dialog(_Change):
    what = "Current paths from sim.toml."
    work = staticmethod(preview.pours)

    def extra_buttons(self, row):
        wx = self.wx
        row.Add(self.button("Edit sim.toml", self.on_edit), 0, wx.RIGHT, 8)
        row.Add(self.button("Check widths", self.on_check), 0, wx.RIGHT, 8)

    def on_edit(self):
        if not self.require_project():
            return
        path = self.project.dir / SIM_FILE
        if not path.exists():
            path.write_text(TEMPLATE, encoding="utf-8")
        open_path(path)
        self.set_status(f"Opened {path}. Save it, then check.")

    def on_check(self):
        if not self.require_project():
            return
        directory = self.project.dir
        self.run_async(lambda: current.run(directory), self.show_check, "Checking the saved board…")

    def show_check(self, result):
        findings = result[0]
        self.show_findings(findings)
        bad = sum(f["bucket"] == "your_call" for f in findings)
        self.set_status(f"{bad} path problem(s) on the saved board." if bad else "No current path is too narrow.",
                        "fail" if bad else "pass")
