"""Place and Route critical tabs: preview on the open board, then accept or clear."""

from irona import kicad_board, preview
from irona.kicad_ui import IronaDialog, ResultList


class _Change(IronaDialog):
    what = ""
    work = None  # preview.place or preview.route

    def build_body(self, panel, sizer):
        wx = self.wx
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(panel, label=self.what), 0, wx.ALIGN_CENTER_VERTICAL)
        row.AddStretchSpacer()
        row.Add(self.button("Preview", self.on_preview, primary=True), 0, wx.RIGHT, 8)
        self.accept_btn = self.button("Accept", self.on_accept)
        self.accept_btn.Disable()
        row.Add(self.accept_btn, 0, wx.RIGHT, 8)
        row.Add(self.button("Clear preview", self.on_clear))
        sizer.Add(row, 0, wx.EXPAND | wx.BOTTOM, 12)
        self.results = ResultList(self, [("Status", 100), ("Item", 160), ("Detail", 560)])
        sizer.Add(self.results.ctrl, 1, wx.EXPAND)
        self.plan = None

    def on_preview(self):
        if not self.require_project():
            return
        self.plan = None
        self.accept_btn.Disable()
        if not self._refresh_board():
            return
        kicad_board.clear(self.board)
        if kicad_board.state(self.board) != kicad_board.file_state(self.project.pcb):
            self.set_status("The board has unsaved changes: save it, then preview.", "warning")
            return
        directory, work = self.project.dir, self.work
        self.run_async(lambda: work(directory), self.show_plan, "Working out the preview…")

    def show_plan(self, plan):
        rl = self.results
        rl.clear()
        for f in plan.findings:
            tone = {"your_call": "error", "needs_a_look": "warning"}.get(f["bucket"], "info")
            rl.add(tone, f["ref"], f["message"])
        rl.fit_last_column()
        copper = plan.copper or {}
        if not (plan.moves or copper.get("tracks") or copper.get("vias")):
            self.set_status("Nothing to preview; see the list.", "warning")
            return
        self.plan = plan
        if not self._refresh_board():
            return
        kicad_board.draw(self.board, plan)
        self.accept_btn.Enable()
        what = (f"{len(copper['tracks'])} tracks, {len(copper['vias'])} vias" if copper
                else f"{len(plan.fixed)} parts placed")
        where = self.board.GetLayerName(kicad_board.layer(self.board))
        self.set_status(f"Preview on {where}: {what}. Nothing has changed yet.", "pass")

    def on_accept(self):
        if not self.plan or not self._refresh_board():
            return
        try:
            message = kicad_board.accept(self.board, self.plan)
        except (kicad_board.Stale, ValueError, OSError) as e:
            self.set_status(str(e), "error")
            return
        self.plan = None
        self.accept_btn.Disable()
        self.set_status(message, "pass")

    def _refresh_board(self) -> bool:
        try:
            self.board = kicad_board.current(self.board, self.board_path)
        except kicad_board.Stale as e:
            self.set_status(str(e), "error")
            return False
        return self.board is not None

    def on_close(self):
        """An unaccepted preview must not stay behind to be saved with the board."""
        if self.board is not None and self._refresh_board():
            kicad_board.clear(self.board)

    def on_clear(self):
        if not self._refresh_board():
            return
        kicad_board.clear(self.board)
        self.plan = None
        self.accept_btn.Disable()
        self.set_status("Preview cleared.")


class Place(_Change):
    what = "Where `irona place` would put the parts."
    work = staticmethod(preview.place)


class Route(_Change):
    what = "The tracks `irona route critical` would add."
    work = staticmethod(preview.route)
