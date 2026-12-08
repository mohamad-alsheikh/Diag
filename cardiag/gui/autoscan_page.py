"""The Auto scan page of step 3: two views of the same Quick Scan summary.

  * Topology: every system as a coloured box under the OBD box.
  * List: the systems table (result, system, address, codes).

Top right: the total number of fault codes and the scan progress. A click
selects a system in either view (the other view follows); a double-click
opens it. What "open" does is the window's job (App.enter_system).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..quickscan import SYS_ERROR, SYS_FAULTS, SYS_OK, ScanSummary
from .topology_view import TopologyView
from .widgets import MUTED

TOPOLOGY, LIST = "topology", "list"
FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
WARNING_RED = "#b71c1c"
RESULT_MARKS = {SYS_OK: "✔", SYS_FAULTS: "✖", SYS_ERROR: "!"}


class AutoScanPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(10, 8))
        self.app = app
        tr = self.tr = app.tr
        s, e = app.start, app.end
        self.rows: dict[str, object] = {}
        self.view = tk.StringVar(value=TOPOLOGY)

        head = ttk.Frame(self)
        head.pack(fill="x")
        style = ttk.Style()
        style.configure("View.Toolbutton", font=FONT_BOLD, padding=(16, 5))
        for key in (TOPOLOGY, LIST):
            ttk.Radiobutton(head, text=tr.ui(tr(f"autoscan.{key}")), value=key,
                            variable=self.view, style="View.Toolbutton",
                            command=self._switch).pack(side=s, padx=(0, 2))
        self.progress = ttk.Progressbar(head, length=150, maximum=1.0, mode="determinate")
        self.progress.pack(side=e, padx=(8, 0) if not tr.rtl else (0, 8))
        self.percent = tk.StringVar(value="")
        ttk.Label(head, textvariable=self.percent, font=FONT, width=5,
                  anchor="center").pack(side=e)
        self.total_var = tk.StringVar(value="")
        self.total_label = ttk.Label(head, textvariable=self.total_var, font=FONT_BOLD)
        self.total_label.pack(side=e, padx=10)

        self.hint = ttk.Label(self, text=tr.ui(tr("autoscan.hint"), 150), font=("Segoe UI", 9),
                              foreground=MUTED, justify="right" if tr.rtl else "left")
        self.hint.pack(anchor=app.anchor, pady=(6, 4))

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.topology_frame = ttk.Frame(body)
        self.topology = TopologyView(self.topology_frame, tr, on_select=self._picked,
                                     on_open=self._opened)
        self.topology.pack(fill="both", expand=True)
        self.topology.legend.pack(anchor=app.anchor, pady=(6, 0))

        self.list_frame = ttk.Frame(body)
        self.tree = app._make_tree(self.list_frame, [
            ("result", "summary.col_result", 210, "text", False),
            ("name", "summary.col_system", 360, "text", True),
            ("address", "summary.col_address", 130, "text", False),
            ("codes", "summary.col_codes", 90, "num", False)])
        t = self.tree
        t.tag_configure("section", background="#eef2f7", font=FONT_BOLD)
        t.tag_configure(SYS_OK, foreground="#15803d")
        t.tag_configure(SYS_FAULTS, foreground=WARNING_RED, font=FONT_BOLD)
        t.tag_configure(SYS_ERROR, foreground="#b45309")
        t.tag_configure("silent", foreground=MUTED)
        t.pack(fill="both", expand=True)
        t.bind("<<TreeviewSelect>>", lambda e: self._tree_selected())
        t.bind("<Double-1>", lambda e: self._tree_double(e))
        t.bind("<Return>", lambda e: self._opened(self.selected()))
        self._switch()

    # ------------------------------------------------------------------ views
    def show_view(self, key: str):
        self.view.set(key)
        self._switch()

    def _switch(self):
        if self.view.get() == LIST:
            self.topology_frame.pack_forget()
            self.list_frame.pack(fill="both", expand=True)
        else:
            self.list_frame.pack_forget()
            self.topology_frame.pack(fill="both", expand=True)

    # ------------------------------------------------------------------ data
    def show(self, summary: ScanSummary, sections: list[tuple[str, str]], scanned: bool):
        """sections: (section key, translated title) in the order to show."""
        app, tr, tree = self.app, self.tr, self.tree
        keep = app.selected_system          # kept by the window, also across rebuilds
        tree.delete(*tree.get_children())
        self.rows = {}
        for section, title in sections:
            rows = summary.section(section)
            tree.insert("", "end", iid=f"section:{section}", tags=("section",),
                        values=app._row("", title, "", ""))
            if not rows:
                tree.insert("", "end", iid=f"empty:{section}", tags=("silent",),
                            values=app._row("", tr("summary.no_systems"), "", ""))
            for r in rows:
                mark = RESULT_MARKS.get(r.result, "—")
                text = tr(f"summary.result.{r.result}")
                count = "-" if r.count is None else str(r.count)
                tag = r.result if r.result in (SYS_OK, SYS_FAULTS, SYS_ERROR) else "silent"
                tree.insert("", "end", iid=r.key, tags=(tag,),
                            values=app._row(f"{mark}  {text}", r.name, r.address, count))
                self.rows[r.key] = r
        self.topology.show(summary, dict(sections))
        self.total_var.set(tr.ui(tr("autoscan.dtcs", count=summary.total())) if scanned
                           else tr.ui(tr("summary.not_scanned_yet")))
        self.total_label.configure(foreground=WARNING_RED if summary.total() else "")
        self.select(keep if keep in self.rows else None)

    def set_progress(self, fraction: float | None):
        """0..1 while scanning; None hides the number (nothing scanned yet)."""
        self.progress["value"] = fraction or 0.0
        self.percent.set("" if fraction is None else f"{round(fraction * 100)}%")

    # ------------------------------------------------------------------ selection
    def selected(self) -> str | None:
        return self.topology.selected

    def select(self, key: str | None):
        """Select a system in both views (no opening)."""
        if key is not None and key not in self.rows:
            key = None
        self.topology.select(key)
        current = self.tree.selection()
        if key is None:
            if current:
                self.tree.selection_remove(*current)
        elif tuple(current) != (key,):
            self.tree.selection_set(key)
            self.tree.see(key)
        self.app.system_selected(key)

    def _picked(self, key: str):
        self.select(key)

    def _opened(self, key: str | None):
        if key:
            self.select(key)
            self.app.enter_system()

    def _tree_selected(self):
        sel = self.tree.selection()
        key = sel[0] if sel else None
        if key is not None and key not in self.rows:      # a section heading
            self.tree.selection_remove(key)
            return
        if key != self.topology.selected:
            self.topology.select(key)
            self.app.system_selected(key)

    def _tree_double(self, event):
        key = self.tree.identify_row(event.y)
        if key in self.rows:
            self._opened(key)
