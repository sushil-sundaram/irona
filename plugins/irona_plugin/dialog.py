"""The Irona window: one tab per job, with a shared status line."""

from irona.kicad_ui import IronaDialog, style_tree

from . import changes, checks, docs_tab, power, review, search_tab, simulator

TABS = [("Checks", checks.Dialog), ("Place", changes.Place), ("Route critical", changes.Route),
        ("Power copper", power.Dialog), ("Layout search", search_tab.Dialog), ("Simulator", simulator.Dialog), ("Review", review.Dialog), ("Docs", docs_tab.Dialog)]


class Dialog(IronaDialog):
    title = "Irona"
    size = (920, 700)

    def build_body(self, panel, sizer):
        wx = self.wx
        book = wx.Notebook(panel)
        self.tabs = []
        for label, cls in TABS:
            page = wx.Panel(book)
            self.tabs.append(cls.tab(self, page))
            book.AddPage(page, label)
        style_tree(book)
        sizer.Add(book, 1, wx.EXPAND)
        for tab in self.tabs:
            tab.busy = book  # one job at a time: they share the status line and the board

    def on_close(self):
        for tab in self.tabs:
            tab.on_close()
