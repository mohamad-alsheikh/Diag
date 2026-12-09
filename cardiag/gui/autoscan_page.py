"""The Auto scan page of step 3: two views of the same list of control units.

  * Topology: every control unit as a coloured box under the OBD box.
  * List: one row per control unit (name, result, codes, address), large
    and easy to read. A click opens the unit's fault codes.

There is ONE list: a unit that answers OBD2 and the module scan (e.g. the
engine ECU) is one row with its codes merged (quickscan.build_summary). The
report uses the same rows, so the counts always match.

When the engine unit's check-engine light is on, a yellow engine symbol
sits next to its name in both views (gui/mil_icon.py).

Top right: the total number of fault codes and the scan progress. In
Topology a click selects a box and a double-click (or Enter System) opens
it; in the List one click opens it. A unit opens on the Control units page
(gui/units_page.py), on its Fault codes; its Back returns here.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from ..quickscan import SYS_ERROR, SYS_FAULTS, SYS_OK, ScanSummary, SystemRow
from . import mil_icon
from .topology_view import TopologyView
from .widgets import MUTED

TOPOLOGY, LIST = "topology", "list"
FONT = ("Segoe UI", 10)
FONT_BOLD = ("Segoe UI", 10, "bold")
ROW_FONT = ("Segoe UI", 13)
ROW_FONT_BOLD = ("Segoe UI", 13, "bold")
WARNING_RED = "#b71c1c"
RESULT_MARKS = {SYS_OK: "✔", SYS_FAULTS: "✖", SYS_ERROR: "!"}
RESULT_FG = {SYS_OK: "#15803d", SYS_FAULTS: WARNING_RED, SYS_ERROR: "#b45309"}


class AutoScanPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=(8, 6))
        self.app = app
        tr = self.tr = app.tr
        s, e = app.start, app.end
        self.rows: dict[str, SystemRow] = {}
        self.view = tk.StringVar(value=TOPOLOGY)

        self.views = ttk.Frame(self)
        self.views.pack(fill="both", expand=True)
        head = ttk.Frame(self.views)
        head.pack(fill="x")
        style = ttk.Style()
        style.configure("View.Toolbutton", font=FONT_BOLD, padding=(16, 5))
        style.configure("Units.Treeview", font=ROW_FONT, rowheight=40)
        style.configure("Units.Treeview.Heading", font=("Segoe UI", 11, "bold"), padding=(6, 6))
        for key in (TOPOLOGY, LIST):
            ttk.Radiobutton(head, text=tr.ui(tr(f"autoscan.{key}")), value=key,
                            variable=self.view, style="View.Toolbutton",
                            command=self._switch).pack(side=s, padx=(0, 2))
        self.progress = ttk.Progressbar(head, length=150, maximum=1.0, mode="determinate")
        self.progress.pack(side=e, padx=(8, 0) if not tr.rtl else (0, 8))
        self.percent = tk.StringVar(value="")
        # shown only while there is a number, so "Not scanned yet" sits by the bar
        self.percent_label = ttk.Label(head, textvariable=self.percent, font=FONT, width=5,
                                       anchor="center")      # packed by set_progress
        self.total_var = tk.StringVar(value="")
        self.total_label = ttk.Label(head, textvariable=self.total_var, font=FONT_BOLD)
        self.total_label.pack(side=e, padx=(10, 4) if not tr.rtl else (4, 10))

        # the hint shares the row with the view buttons: the units get the height
        self.hint_var = tk.StringVar()
        self.hint = ttk.Label(head, textvariable=self.hint_var, font=("Segoe UI", 9),
                              foreground=MUTED)
        self.hint.pack(side=s, padx=12)
        self.head = head
        self.hint_text = ""
        head.bind("<Configure>", lambda e: self._fit_hint())

        body = ttk.Frame(self.views)
        body.pack(fill="both", expand=True, pady=(6, 0))
        self.topology_frame = ttk.Frame(body)
        self.topology = TopologyView(self.topology_frame, tr, on_select=self._picked,
                                     on_open=self.open_unit)
        # the legend first, at the bottom: on a short window the picture shrinks, not it
        self.topology.legend.pack(side="bottom", anchor=app.anchor, pady=(4, 0))
        self.topology.pack(fill="both", expand=True)

        self.list_frame = ttk.Frame(body)
        self.tree = app._make_tree(self.list_frame, [
            # widths for the smallest window; the name column takes any extra room
            ("name", "autoscan.col_unit", 330, "text", True),
            ("result", "summary.col_result", 165, "text", False),
            ("codes", "summary.col_codes", 70, "center", False),
            ("address", "summary.col_address", 170, "text", False)], style="Units.Treeview")
        t = self.tree
        for result, color in RESULT_FG.items():
            t.tag_configure(result, foreground=color)
        t.tag_configure(SYS_FAULTS, font=ROW_FONT_BOLD)
        t.tag_configure("silent", foreground=MUTED)
        t.tag_configure("odd", background="#f8fafc")
        t.pack(fill="both", expand=True)
        t.bind("<<TreeviewSelect>>", lambda e: self._tree_selected())
        t.bind("<ButtonRelease-1>", self._tree_click)
        t.bind("<Return>", lambda e: self.open_unit(self.selected()))

        # the check-engine symbol: a table row cannot hold a picture, so a
        # small label sits on the row, next to the unit's name
        self.mil_key: str | None = None
        self.mil_image = mil_icon.photo(t)
        self.mil_label = tk.Label(t, image=self.mil_image, bd=0, cursor="hand2")
        self.mil_label.bind("<Button-1>", lambda e: self.open_unit(self.mil_key))
        t.bind("<Configure>", lambda e: self._place_mil(), add="+")
        t.bind("<ButtonRelease-1>", lambda e: self.after_idle(self._place_mil), add="+")

        self._switch()

    # ------------------------------------------------------------------ views
    def show_view(self, key: str):
        self.view.set(key)
        self._switch()

    def _switch(self):
        tr = self.tr
        if self.view.get() == LIST:
            self.topology_frame.pack_forget()
            self.list_frame.pack(fill="both", expand=True)
            self._set_hint(tr.ui(tr("autoscan.hint_list")))
            # the rows have their places only once the list is drawn
            self.after(50, self._place_mil)
        else:
            self.list_frame.pack_forget()
            self.topology_frame.pack(fill="both", expand=True)
            self._set_hint(tr.ui(tr("autoscan.hint")))

    def _set_hint(self, text: str):
        self.hint_text = text
        self.hint_var.set(text)
        self._fit_hint()

    def _fit_hint(self):
        """The hint is only a help line: hide it rather than show it cut."""
        width = self.head.winfo_width()
        if width <= 1:
            return
        others = sum(w.winfo_reqwidth() + 16 for w in self.head.winfo_children()
                     if w is not self.hint)
        fits = tkfont.Font(font=self.hint.cget("font")).measure(self.hint_text) + 24
        self.hint_var.set(self.hint_text if others + fits <= width else "")

    # ------------------------------------------------------------------ data
    def show(self, summary: ScanSummary, scanned: bool):
        app, tr, tree = self.app, self.tr, self.tree
        keep = app.selected_system          # kept by the window, also across rebuilds
        tree.delete(*tree.get_children())
        self.rows = {}
        if not summary.rows:
            tree.insert("", "end", iid="empty", tags=("silent",),
                        values=app._row(tr("summary.no_systems"), "", "", ""))
        for i, r in enumerate(summary.rows):
            mark = RESULT_MARKS.get(r.result, "—")
            text = tr(f"summary.result.{r.result}")
            count = "-" if r.count is None else str(r.count)
            tags = [r.result if r.result in RESULT_FG else "silent"]
            if i % 2:
                tags.append("odd")
            tree.insert("", "end", iid=r.key, tags=tuple(tags),
                        values=app._row(r.name, f"{mark}  {text}", count, r.address))
            self.rows[r.key] = r
        self.mil_key = next((r.key for r in summary.rows if r.mil_on), None)
        self.after_idle(self._place_mil)
        self.topology.show(summary, {})
        self.total_var.set(tr.ui(tr("autoscan.dtcs", count=summary.total())) if scanned
                           else tr.ui(tr("summary.not_scanned_yet")))
        self.total_label.configure(foreground=WARNING_RED if summary.total() else "")
        self.select(keep if keep in self.rows else None)

    def _place_mil(self):
        """Put the check-engine symbol just after the engine unit's name
        (before it, on the left of the text, in Arabic)."""
        tree, key = self.tree, self.mil_key
        box = tree.bbox(key, "name") if key and tree.exists(key) else ""
        if not box:
            self.mil_label.place_forget()
            return
        x, y, w, h = box
        bold = SYS_FAULTS in tree.item(key, "tags")
        text = tkfont.Font(font=ROW_FONT_BOLD if bold else ROW_FONT).measure(
            tree.set(key, "name"))
        gap = 12
        if self.tr.rtl:
            left = max(x + 2, x + w - 6 - text - gap - mil_icon.BADGE_W)
        else:
            left = min(x + w - mil_icon.BADGE_W - 2, x + 6 + text + gap)
        self.mil_label.place(x=left, y=y + (h - mil_icon.BADGE_H) // 2)
        self.mil_label.lift()

    def set_progress(self, fraction: float | None):
        """0..1 while scanning; None hides the number (nothing scanned yet)."""
        self.progress["value"] = fraction or 0.0
        self.percent.set("" if fraction is None else f"{round(fraction * 100)}%")
        if fraction is None:
            self.percent_label.pack_forget()
        elif not self.percent_label.winfo_manager():
            self.percent_label.pack(side=self.app.end, before=self.total_label)

    # ------------------------------------------------------------------ one unit
    def open_unit(self, key: str | None):
        """Open one control unit on the Control units page (its Fault codes)."""
        if key in self.rows:
            self.select(key)
            self.app.open_unit_page(key, "codes", "auto_scan")

    # ------------------------------------------------------------------ selection
    def selected(self) -> str | None:
        return self.topology.selected

    def select(self, key: str | None):
        """Select a unit in both views (no opening)."""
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

    def _tree_selected(self):
        sel = self.tree.selection()
        key = sel[0] if sel else None
        if key is not None and key not in self.rows:      # the "no systems" line
            self.tree.selection_remove(key)
            return
        if key != self.topology.selected:
            self.topology.select(key)
            self.app.system_selected(key)

    def _tree_click(self, event):
        """In the List, one click opens the unit's codes."""
        if self.tree.identify_region(event.x, event.y) == "heading":
            return
        key = self.tree.identify_row(event.y)
        if key in self.rows:
            self.open_unit(key)
