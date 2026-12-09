"""Rule Check dialog: DRC on the board and ERC on its schematic.

Limits come from the project's rule packs (rules/project.toml, else Irona's defaults). The clearance and drill
fields start at the packs' values; a different value is an override and is reported as one.
"""

from irona import rules as rule_packs
from irona.drc import DRCEngine
from irona.erc import ERCEngine
from irona.kicad_ui import IronaDialog, ResultList


class Dialog(IronaDialog):
    title = "Rule Check"

    def build_body(self, panel, sizer):
        wx = self.wx
        self.pack_clearance, self.pack_drill, packs_text = 0.15, 0.2, "Rule packs: not loaded"
        try:
            pcb = self.project.pcb if self.project else None
            rs = rule_packs.load_for_board(pcb) if pcb else rule_packs.load()
            self.pack_clearance = rs.get("min_clearance_outer_mm", self.pack_clearance)
            self.pack_drill = rs.get("min_via_drill_mm", self.pack_drill)
            packs_text = "Rule packs: " + ", ".join(rs.pack_ids)
        except (rule_packs.PackError, OSError, ValueError) as e:
            packs_text = f"Rule packs: {e}"
        sizer.Add(wx.StaticText(panel, label=packs_text), 0, wx.BOTTOM, 8)

        row = wx.BoxSizer(wx.HORIZONTAL)
        self.clearance = wx.SpinCtrlDouble(panel, min=0.01, max=5, initial=self.pack_clearance, inc=0.01, size=(90, -1))
        self.clearance.SetDigits(3)
        self.drill = wx.SpinCtrlDouble(panel, min=0.05, max=5, initial=self.pack_drill, inc=0.01, size=(90, -1))
        self.drill.SetDigits(3)
        self.labelled(row, "Clearance mm", self.clearance)
        self.labelled(row, "Min drill mm", self.drill)
        row.AddStretchSpacer()
        row.Add(self.button("Run", self.on_run, primary=True))
        sizer.Add(row, 0, wx.EXPAND | wx.BOTTOM, 12)

        self.results = ResultList(self, [("Severity", 80), ("Check", 60), ("Rule", 200), ("Detail", 420)])
        sizer.Add(self.results.ctrl, 1, wx.EXPAND)

    def on_run(self):
        if not self.require_project():
            return
        pr = self.project
        clearance, drill = self.clearance.GetValue(), self.drill.GetValue()
        clearance = None if abs(clearance - self.pack_clearance) < 1e-6 else clearance
        drill = None if abs(drill - self.pack_drill) < 1e-6 else drill

        def work():
            drc = DRCEngine(pr.pcb, min_clearance_mm=clearance, min_drill_mm=drill).run_drc()
            erc = ERCEngine(pr.sch, pr.netlist).run_erc() if pr.sch else None
            return drc, erc

        self.run_async(work, self.show_results, "Checking…")

    def show_results(self, result):
        drc, erc = result
        rl = self.results
        rl.clear()
        for v in drc["violations"]:
            loc = v.get("location")
            where = f"  @ ({loc[0]:.2f}, {loc[1]:.2f}) mm" if isinstance(loc, (list, tuple)) and len(loc) == 2 else ""
            rl.add(str(v.get("severity", "error")).lower(), "DRC", v.get("rule", ""), v.get("description", "") + where)
        if erc:
            for v in erc.get("violations", []) + erc.get("warnings", []):
                if isinstance(v, dict):
                    rl.add(str(v.get("severity", "warning")).lower(), "ERC", v.get("rule", ""), v.get("description", ""))
                else:
                    rl.add("warning", "ERC", "", str(v))
        rl.fit_last_column()

        parts = [f"DRC {drc['error_count']} errors"]
        if drc.get("overrides"):
            parts.append("override " + ", ".join(f"{k.replace('min_', '').replace('_mm', '')} {v:g} mm"
                                                  for k, v in drc["overrides"].items()))
        parts.append(f"ERC {erc['error_count']} errors, {erc['warning_count']} warnings" if erc else "ERC skipped (no schematic)")
        failed = drc["error_count"] or (erc and erc["error_count"])
        if not rl.rows:
            rl.add("pass", "DRC/ERC", "", "No violations.")
        self.set_status("  ·  ".join(parts), "fail" if failed else "pass")
