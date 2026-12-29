"""Layout search tab: many placements, each routed and scored, in a program that runs beside KiCad."""

from irona.kicad_ui import IronaDialog, ResultList, open_path
from irona.layout import background
from irona.route import tools


class Dialog(IronaDialog):
    title = "Layout search"

    def build_body(self, panel, sizer):
        wx = self.wx
        note = wx.StaticText(panel, label="Tries many placements of the saved board and routes each. It can take an "
                                          "hour; keep KiCad open. Your board is not changed.")
        sizer.Add(note, 0, wx.BOTTOM, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.candidates = wx.SpinCtrl(panel, min=1, max=200, initial=40, size=(90, -1))
        self.labelled(row, "Layouts to route", self.candidates)
        self.shrink = wx.CheckBox(panel, label="Also shrink the board")
        row.Add(self.shrink, 0, wx.ALIGN_CENTER_VERTICAL)
        row.AddStretchSpacer()
        self.install_btn = self.button("Install routing tools", self.on_install)
        row.Add(self.install_btn, 0, wx.RIGHT, 8)
        self.start_btn = self.button("Start", self.on_start, primary=True)
        row.Add(self.start_btn, 0, wx.RIGHT, 8)
        self.stop_btn = self.button("Stop", self.on_stop)
        row.Add(self.stop_btn, 0, wx.RIGHT, 8)
        self.report_btn = self.button("Open report", self.on_report)
        row.Add(self.report_btn, 0)
        sizer.Add(row, 0, wx.EXPAND | wx.BOTTOM, 12)

        self.results = ResultList(self, [("Result", 80), ("Layout", 70), ("Score", 70), ("Detail", 600)])
        self.results.ctrl.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self.on_activate)
        sizer.Add(self.results.ctrl, 1, wx.EXPAND)
        self.folders, self.folder, self.shown = [], None, None

        class Poll(wx.Timer):
            def Notify(timer):
                self.refresh()

        self.timer = Poll()
        self.install_btn.Show(bool(tools.missing()))
        self.stop_btn.Disable()
        self.report_btn.Disable()
        if self.project and self.project.pcb:
            self.timer.Start(2000)
            wx.CallAfter(self.refresh, False)

    def on_close(self):
        self.timer.Stop()  # the search itself carries on

    def on_install(self):
        def done(result):
            findings = result[0]
            bad = [f["message"] for f in findings if f["bucket"] != "suggested"]
            missing = bad or tools.missing()
            self.install_btn.Show(bool(missing))
            self.set_status(missing[0] if missing else "Routing tools installed.", "error" if missing else "pass")

        from irona.route import commands
        self.run_async(commands.install, done, "Downloading the routers and Java; this takes a few minutes…")

    def on_start(self):
        if not self.require_project():
            return
        missing = tools.missing()
        if missing:
            self.install_btn.Show()
            self.panel.Layout()
            self.set_status(f"{missing[0]} (press Install routing tools)", "error")
            return
        try:
            background.start(self.project.dir, self.candidates.GetValue(), self.shrink.GetValue())
        except (OSError, RuntimeError) as e:
            self.set_status(str(e), "error")
            return
        self.results.clear()
        self.shown = None
        self.refresh()

    def on_stop(self):
        background.stop(self.project.dir)
        self.refresh()

    def refresh(self, announce=True):
        if not self.dialog or not self.project:
            return
        status = background.status(self.project.dir)
        running = status.state == "running"
        self.start_btn.Enable(not running)
        self.stop_btn.Enable(running)
        self.folder = status.folder
        self.report_btn.Enable(bool(status.state == "done" and (status.folder / "report.md").exists()))
        if (status.state, status.progress) == self.shown:
            return  # leave the status line to the other tabs until something changes here
        self.shown = (status.state, status.progress)
        if status.state == "done":
            self.show_layouts(status)
        if not announce and status.state != "running":
            return
        if running:
            self.set_status(f"Layout search: {status.progress}…")
        elif status.state == "done":
            good = sum(r.get("ok", False) for r in status.layouts)
            text = (f"Layout search done: {good} complete layout(s). Double-click one to open its folder."
                    if good else "Layout search done: no layout passed. See the list or the report.")
            self.set_status(text, "pass" if good else "warning")
        elif status.state == "failed":
            self.set_status(f"Layout search failed: {status.progress}", "error")
        elif status.state == "stopped":
            self.set_status("Layout search stopped.", "warning")

    def show_layouts(self, status):
        rl = self.results
        rl.clear()
        self.folders = []
        if not status.layouts:
            for f in status.findings:
                rl.add("warning", f["ref"], "", f["message"])
                self.folders.append(None)
        for r in status.layouts:
            if "score" in r:
                detail = (f"power loop {r['loop_mm']} mm, {r['total_mm']} mm of track, {r['vias']} vias, "
                          f"{r.get('errors', 0)} DRC errors, {r.get('unrouted', 0)} unrouted")
                detail += "".join(f"; {o}" for o in r.get("over", []))
            else:
                detail = r.get("why", "")
            name = r["folder"] + (" (Irona)" if r["layout"] == 0 else "")
            rl.add("pass" if r.get("ok") else "warning", name, r.get("score"), detail)
            self.folders.append(status.folder / r["folder"])
        rl.fit_last_column()

    def on_activate(self, event):
        i = event.GetIndex()
        if 0 <= i < len(self.folders) and self.folders[i]:
            open_path(self.folders[i])

    def on_report(self):
        if self.folder:
            open_path(self.folder / "report.md")
